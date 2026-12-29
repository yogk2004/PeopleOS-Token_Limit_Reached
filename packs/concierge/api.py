"""Chat concierge: one pipeline for web, Slack and Teams (brief, section 11.1).

identify (done by the channel) -> sensitive check in code -> intent (commands, embeddings, then a
small model) -> plan and confirm -> act through the engine or a named human -> answer.

Every message belongs to a conversation (see conversations.py): one per visit to Chat on the web,
one per quiet stretch on Slack or Teams. A confirmation only counts inside the conversation that
asked for it; once that conversation is closed the confirmation has expired.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from peopleos.api.deps import human, kernel, tx
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.channels.base import OutboundMessage
from peopleos.kernel.db import DbContext
from peopleos.kernel.errors import KillSwitchActive
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.pii.patterns import mask_text
from peopleos.kernel.principal import Principal

log = logging.getLogger(__name__)

_OPAQUE_ID = re.compile(r"\b(?:task|run|req)_[0-9a-f]{6,}\b")


def mask_keep_ids(raw: str) -> tuple[str, list[str]]:
    """Mask the text like `mask_text`, then put task, run and requisition ids back.

    They are random hex, not personal data, and a run of eight digits inside one would otherwise
    become [LONG_DIGITS] and the command (`approve task_… because …`) could not find its task."""
    masked, found = mask_text(raw)
    for ident in _OPAQUE_ID.findall(raw):
        masked_ident, _ = mask_text(ident)
        if masked_ident != ident:
            masked = masked.replace(masked_ident, ident)
    return masked, found


router = APIRouter(tags=["chat"])

RATE_LIMIT = 20  # messages per minute per person, any channel
_recent: dict[str, deque[float]] = defaultdict(deque)
_lock = threading.Lock()
_index: dict[int, Any] = {}


class MessageIn(BaseModel):
    text: str = Field(default="", max_length=2000)
    action_value: str | None = Field(default=None, max_length=200)
    channel: str = Field(default="web", pattern=r"^(web|slack|teams)$")
    conversation_id: int | None = None  # what the client shows; the server picks the active one


def _mod(k: Kernel, file: str) -> Any:
    return k.registry.load_module("concierge", file)


def _rate_limited(user_id: str) -> bool:
    now = time.monotonic()
    with _lock:
        q = _recent[user_id]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= RATE_LIMIT:
            return True
        q.append(now)
        return False


def _intents(k: Kernel) -> tuple[list[Any], Any]:
    """Intent definitions from every pack plus the shared embedding index (one per registry)."""
    key = id(k.registry)
    if key not in _index:
        nlu = _mod(k, "nlu.py")
        intents = nlu.load_intents({name: m.path for name, m in k.registry.packs.items()})
        _index[key] = (intents, nlu.IntentIndex(intents))
    return _index[key]


def _convs(k: Kernel) -> Any:
    return _mod(k, "conversations.py")


def _store(
    conn: psycopg.Connection[Any],
    user_id: str,
    channel: str,
    direction: str,
    text: str,
    payload: dict[str, Any],
    conversation_id: int | None = None,
) -> int:
    row = conn.execute(
        "insert into chat_message(user_id, channel, direction, text, payload, conversation_id) values (%s,%s,%s,%s,%s,%s) returning id",
        (user_id, channel, direction, text, json.dumps(payload, default=str), conversation_id),
    ).fetchone()
    assert row is not None
    return int(row["id"])


def _pending(
    conn: psycopg.Connection[Any], user_id: str, conversation_id: int
) -> tuple[int, dict[str, Any]] | None:
    """The confirmation still waiting in this conversation, if any (at most 15 minutes old)."""
    row = conn.execute(
        """select id, payload from chat_message
            where user_id = %s and conversation_id = %s and direction = 'out'
              and payload->>'kind' = 'confirm'
              and created_at > now() - interval '15 minutes'
            order by id desc limit 1""",
        (user_id, conversation_id),
    ).fetchone()
    if row is None:
        return None
    payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
    pending = payload.get("pending")
    if not pending or pending.get("consumed"):
        return None
    return int(row["id"]), dict(pending)


def _pending_by_token(
    conn: psycopg.Connection[Any], user_id: str, token: str
) -> dict[str, Any] | None:
    """Where a confirmation token came from, so an expired one can be named as such."""
    if not token:
        return None
    row = conn.execute(
        """select m.payload->'pending' as pending, c.status
             from chat_message m left join chat_conversation c on c.id = m.conversation_id
            where m.user_id = %s and m.direction = 'out' and m.payload->'pending'->>'token' = %s
            order by m.id desc limit 1""",
        (user_id, token),
    ).fetchone()
    if row is None:
        return None
    pending = (
        row["pending"] if isinstance(row["pending"], dict) else json.loads(row["pending"] or "{}")
    )
    return {"pending": pending, "status": row["status"]}


def _consume(conn: psycopg.Connection[Any], message_id: int) -> None:
    conn.execute(
        "update chat_message set payload = jsonb_set(payload, '{pending,consumed}', 'true'::jsonb) where id = %s",
        (message_id,),
    )


def handle_message(
    k: Kernel,
    p: Principal,
    text: str,
    channel: str,
    action_value: str | None = None,
    conversation_id: int | None = None,
) -> OutboundMessage:
    """The whole pipeline for one message. Returns the reply; everything is stored masked."""
    reply, _conversation = handle_message_in_conversation(
        k, p, text, channel, action_value, conversation_id
    )
    return reply


def handle_message_in_conversation(
    k: Kernel,
    p: Principal,
    text: str,
    channel: str,
    action_value: str | None = None,
    conversation_id: int | None = None,
) -> tuple[OutboundMessage, dict[str, Any] | None]:
    """`handle_message` plus the conversation the exchange was filed under.

    `conversation_id` is what the client believes is current; the server decides. A message
    always goes to the active conversation on this channel (a fresh one when the last went
    idle). A confirmation whose conversation has since closed is refused as expired.
    """
    if not p.is_human:
        raise HTTPException(403, "chat is for people; agents act through the engine")
    raw = (action_value or text or "").strip()
    if not raw:
        return OutboundMessage("Say something like “leave balance” or “help”.", kind="answer"), None
    if _rate_limited(p.user_id):
        return (
            OutboundMessage("Too many messages in a minute; please wait a moment.", kind="error"),
            None,
        )
    # a paused channel (Controls page, target type "channel") answers with the pause and nothing
    # else: no message is stored, no intent is run, the web app stays the place to look
    with k.db.tx(ctx=DbContext.system()) as conn:
        try:
            k.kill_switch.check(conn, [("channel", channel)], is_write=True)
        except KillSwitchActive as exc:
            return (
                OutboundMessage(
                    f"This channel is paused: {exc}. Nothing was changed. The Controls page in the web app says who paused it and why.",
                    kind="error",
                    footnote="Kill switch · channel paused · audited",
                ),
                None,
            )
    handlers = _mod(k, "handlers.py")
    nlu = _mod(k, "nlu.py")
    convs = _convs(k)

    def _file_under(conn: psycopg.Connection[Any], at: datetime) -> dict[str, Any]:
        """The conversation this message belongs to, decided in the transaction that stores it,
        so a message in flight never lands in a conversation that closed a moment earlier."""
        return dict(
            convs.open_or_resume(
                conn, p.user_id, channel, idle_minutes=convs.idle_minutes_of(k.settings), now=at
            )
        )

    # 2. sensitive check, in code, before anything is stored or understood
    if not action_value:
        route = k.registry.load_module("helpdesk", "screen.py").screen(raw)
        if route:
            complaint_id = k.registry.load_module("helpdesk", "api.py").file_complaint(
                k, p, raw, route, channel
            )
            reply = handlers.complaint_reply(route, complaint_id)
            now = datetime.now(UTC)
            with k.db.tx(ctx=DbContext.system()) as conn:
                conversation = _file_under(conn, now)
                conv_id = int(conversation["id"])
                _store(
                    conn,
                    p.user_id,
                    channel,
                    "in",
                    "[complaint withheld from chat history]",
                    {"kind": "complaint"},
                    conv_id,
                )
                _store(
                    conn,
                    p.user_id,
                    channel,
                    "out",
                    reply.text,
                    {**reply.as_dict(), "intent": "complaint"},
                    conv_id,
                )
                convs.touch(conn, conv_id, now=now)
            return reply, conversation
    masked, _found = mask_keep_ids(raw)
    today = k.engine.clock.now().date()
    now = datetime.now(UTC)
    with k.db.tx(ctx=DbContext.system()) as conn:
        conversation = _file_under(conn, now)
        conv_id = int(conversation["id"])
        _store(
            conn,
            p.user_id,
            channel,
            "in",
            masked,
            {"kind": "action" if action_value else "message"},
            conv_id,
        )
        convs.touch(conn, conv_id, now=now, title_candidate=None if action_value else masked)
        pending = _pending(conn, p.user_id, conv_id)
    # 3. intent: commands and buttons first
    intent: str | None = None
    source = "command"
    slots = nlu.extract_slots(masked, today, k.calendar)
    reply = OutboundMessage("", kind="answer")
    new_pending: dict[str, Any] | None = None
    cmd = nlu.parse_command(masked)
    if cmd is not None:
        name, args = cmd
        if name == "confirm":
            if pending is None or (args.get("token") and args["token"] != pending[1].get("token")):
                with k.db.tx(ctx=DbContext.system()) as conn:
                    origin = _pending_by_token(conn, p.user_id, str(args.get("token") or ""))
                if origin is not None and (
                    origin["status"] == "closed" or origin["pending"].get("expired")
                ):
                    reply = OutboundMessage(
                        "That confirmation expired when its chat ended. Nothing was submitted; "
                        "ask again and I will prepare it afresh.",
                        kind="error",
                        footnote="Confirmations live only in the conversation that asked for them.",
                    )
                else:
                    reply = OutboundMessage(
                        "There is nothing waiting for your confirmation.", kind="answer"
                    )
            else:
                with k.db.tx(ctx=DbContext.system()) as conn:
                    _consume(conn, pending[0])
                reply, new_pending = handlers.confirm(k, p, pending[1], channel)
            intent = "confirm"
        elif name == "cancel":
            if pending is not None:
                with k.db.tx(ctx=DbContext.system()) as conn:
                    _consume(conn, pending[0])
            reply = OutboundMessage("Cancelled. Nothing was submitted.", kind="answer")
            intent = "cancel"
        elif name == "decide":
            reply, new_pending = handlers.decide(
                k, p, args["task_id"], args["decision"], args["reason"], channel
            )
            intent = "decide"
        else:
            intent = name
    if intent is None:
        intents, index = _intents(k)
        ranked = index.rank(masked)
        intent, score = nlu.decide_from_ranking(ranked)
        source = "embedding"
        intent = nlu.refine(intent, masked, slots)
        if intent is None:
            # the model, only now
            u = nlu.classify_with_model(k, p, masked, today)
            if u.intent:
                intent, source = nlu.refine(u.intent, masked, slots), "model"
                slots = slots.merge(u.slots)
            else:
                source = "fallback"
                intent = "policy.question" if nlu.looks_like_question(masked) else "help"
    if intent not in ("confirm", "cancel", "decide"):
        intents, _ = _intents(k)
        reply, new_pending = handlers.dispatch(k, p, intent, masked, slots, channel, today, intents)
    with k.db.tx(ctx=DbContext.system()) as conn:
        _store(
            conn,
            p.user_id,
            channel,
            "out",
            reply.text,
            {**reply.as_dict(), "intent": intent, "intent_source": source, "pending": new_pending},
            conv_id,
        )
        convs.touch(conn, conv_id, now=datetime.now(UTC))
    return reply, conversation


@router.post("/chat/messages")
def post_message(
    body: MessageIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    reply, conversation = handle_message_in_conversation(
        k, p, body.text, body.channel, body.action_value, body.conversation_id
    )
    return {
        "reply": reply.as_dict(),
        "conversation_id": int(conversation["id"]) if conversation else None,
    }


def _allow_read(k: Kernel, conn: psycopg.Connection[Any], p: Principal, purpose: str) -> None:
    d = k.pdp.decide(
        conn,
        PolicyRequest(
            p,
            action="read:chat",
            resource_type="chat_message",
            subject_user_id=p.user_id,
            purpose=purpose,
        ),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)


def _allow_write(k: Kernel, conn: psycopg.Connection[Any], p: Principal, purpose: str) -> None:
    d = k.pdp.decide(
        conn,
        PolicyRequest(
            p,
            action="chat",
            resource_type="chat_conversation",
            is_write=True,
            subject_user_id=p.user_id,
            purpose=purpose,
        ),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)


class ConversationIn(BaseModel):
    channel: str = Field(default="web", pattern=r"^(web|slack|teams)$")


@router.get("/chat/conversations")
def conversations(
    limit: int = 100,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    """Every conversation of the signed-in person, the active one first, newest next."""
    _allow_read(k, conn, p, "own chat history")
    convs = _convs(k)
    return {
        "conversations": convs.list_for(conn, p.user_id, limit=limit),
        "idle_minutes": convs.idle_minutes_of(k.settings),
    }


@router.post("/chat/conversations")
def open_conversation(
    body: ConversationIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """The conversation a visit to Chat continues: the active one, or a fresh one when the last
    went idle or was closed."""
    convs = _convs(k)
    with k.db.tx(ctx=p.to_db_context()) as conn:
        _allow_write(k, conn, p, "open chat conversation")
    with k.db.tx(ctx=DbContext.system()) as conn:
        conversation = convs.open_or_resume(
            conn,
            p.user_id,
            body.channel,
            idle_minutes=convs.idle_minutes_of(k.settings),
            now=datetime.now(UTC),
        )
    return {"conversation": conversation}


@router.get("/chat/conversations/{conversation_id}/messages")
def conversation_messages(
    conversation_id: int,
    limit: int = 500,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    """The read-only transcript of one of the person's own conversations."""
    _allow_read(k, conn, p, "own chat history")
    convs = _convs(k)
    conversation = convs.get_for(conn, conversation_id, p.user_id)
    if conversation is None:
        raise HTTPException(404, "no such conversation")
    return {
        "conversation": conversation,
        "messages": convs.messages_of(conn, conversation_id, limit=limit),
    }


@router.post("/chat/conversations/{conversation_id}/close")
def close_conversation(
    conversation_id: int, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """Leaving Chat, signing out or closing the tab ends the conversation; any confirmation
    still waiting in it expires. Idempotent."""
    convs = _convs(k)
    with k.db.tx(ctx=p.to_db_context()) as conn:
        _allow_write(k, conn, p, "close chat conversation")
    with k.db.tx(ctx=DbContext.system()) as conn:
        if convs.get_for(conn, conversation_id, p.user_id) is None:
            raise HTTPException(404, "no such conversation")
        conversation = convs.close(
            conn, conversation_id, user_id=p.user_id, now=datetime.now(UTC), reason="left"
        )
    return {"conversation": conversation}


@router.get("/chat/messages")
def thread(
    limit: int = 60,
    conversation_id: int | None = None,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    """The messages of one conversation: the one named, else the active web conversation.

    Notifications addressed to the person that arrived since the conversation started are
    shown alongside, so a decision made while the chat is open lands in the same thread."""
    _allow_read(k, conn, p, "own chat history")
    convs = _convs(k)
    conversation = (
        convs.get_for(conn, conversation_id, p.user_id)
        if conversation_id is not None
        else convs.active(conn, p.user_id, "web")
    )
    if conversation_id is not None and conversation is None:
        raise HTTPException(404, "no such conversation")
    if conversation is None:
        return {"messages": [], "conversation": None}
    rows = conn.execute(
        """select * from (
             select 'chat' as source, id, conversation_id, direction, text, payload, channel, created_at
               from chat_message where user_id = %s and conversation_id = %s
             union all
             select 'notification', id, null::bigint, 'out', title || E'\n' || body,
                    jsonb_build_object('kind', 'notification', 'title', title, 'link', link, 'card', card),
                    channel, created_at
               from notification where user_id = %s and created_at >= %s
           ) m order by created_at desc, id desc limit %s""",
        (
            p.user_id,
            int(conversation["id"]),
            p.user_id,
            conversation["started_at"],
            min(max(limit, 1), 200),
        ),
    ).fetchall()
    out = []
    for r in reversed(rows):
        item = dict(r)
        item["created_at"] = item["created_at"].isoformat()
        if isinstance(item.get("payload"), str):
            item["payload"] = json.loads(item["payload"])
        out.append(item)
    return {"messages": out, "conversation": conversation}
