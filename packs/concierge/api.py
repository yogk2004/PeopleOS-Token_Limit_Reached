"""Chat concierge: one pipeline for web, Slack and Teams (brief, section 11.1).

identify (done by the channel) -> sensitive check in code -> intent (commands, embeddings, then a
small model) -> plan and confirm -> act through the engine or a named human -> answer.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import defaultdict, deque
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


def _store(
    conn: psycopg.Connection[Any],
    user_id: str,
    channel: str,
    direction: str,
    text: str,
    payload: dict[str, Any],
) -> int:
    row = conn.execute(
        "insert into chat_message(user_id, channel, direction, text, payload) values (%s,%s,%s,%s,%s) returning id",
        (user_id, channel, direction, text, json.dumps(payload, default=str)),
    ).fetchone()
    assert row is not None
    return int(row["id"])


def _pending(conn: psycopg.Connection[Any], user_id: str) -> tuple[int, dict[str, Any]] | None:
    row = conn.execute(
        """select id, payload from chat_message
            where user_id = %s and direction = 'out' and payload->>'kind' = 'confirm'
              and created_at > now() - interval '15 minutes'
            order by id desc limit 1""",
        (user_id,),
    ).fetchone()
    if row is None:
        return None
    payload = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
    pending = payload.get("pending")
    if not pending or pending.get("consumed"):
        return None
    return int(row["id"]), dict(pending)


def _consume(conn: psycopg.Connection[Any], message_id: int) -> None:
    conn.execute(
        "update chat_message set payload = jsonb_set(payload, '{pending,consumed}', 'true'::jsonb) where id = %s",
        (message_id,),
    )


def handle_message(
    k: Kernel, p: Principal, text: str, channel: str, action_value: str | None = None
) -> OutboundMessage:
    """The whole pipeline for one message. Returns the reply; everything is stored masked."""
    if not p.is_human:
        raise HTTPException(403, "chat is for people; agents act through the engine")
    raw = (action_value or text or "").strip()
    if not raw:
        return OutboundMessage("Say something like “leave balance” or “help”.", kind="answer")
    if _rate_limited(p.user_id):
        return OutboundMessage("Too many messages in a minute; please wait a moment.", kind="error")
    # a paused channel (Controls page, target type "channel") answers with the pause and nothing
    # else: no message is stored, no intent is run, the web app stays the place to look
    with k.db.tx(ctx=DbContext.system()) as conn:
        try:
            k.kill_switch.check(conn, [("channel", channel)], is_write=True)
        except KillSwitchActive as exc:
            return OutboundMessage(
                f"This channel is paused: {exc}. Nothing was changed. The Controls page in the web app says who paused it and why.",
                kind="error",
                footnote="Kill switch · channel paused · audited",
            )
    handlers = _mod(k, "handlers.py")
    nlu = _mod(k, "nlu.py")
    # 2. sensitive check, in code, before anything is stored or understood
    if not action_value:
        route = k.registry.load_module("helpdesk", "screen.py").screen(raw)
        if route:
            complaint_id = k.registry.load_module("helpdesk", "api.py").file_complaint(
                k, p, raw, route, channel
            )
            reply = handlers.complaint_reply(route, complaint_id)
            with k.db.tx(ctx=DbContext.system()) as conn:
                _store(
                    conn,
                    p.user_id,
                    channel,
                    "in",
                    "[complaint withheld from chat history]",
                    {"kind": "complaint"},
                )
                _store(
                    conn,
                    p.user_id,
                    channel,
                    "out",
                    reply.text,
                    {**reply.as_dict(), "intent": "complaint"},
                )
            return reply
    masked, _found = mask_keep_ids(raw)
    today = k.engine.clock.now().date()
    with k.db.tx(ctx=DbContext.system()) as conn:
        _store(
            conn,
            p.user_id,
            channel,
            "in",
            masked,
            {"kind": "action" if action_value else "message"},
        )
        pending = _pending(conn, p.user_id)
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
        )
    return reply


@router.post("/chat/messages")
def post_message(
    body: MessageIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    reply = handle_message(k, p, body.text, body.channel, body.action_value)
    return {"reply": reply.as_dict()}


@router.get("/chat/messages")
def thread(
    limit: int = 60,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    d = k.pdp.decide(
        conn,
        PolicyRequest(
            p,
            action="read:chat",
            resource_type="chat_message",
            subject_user_id=p.user_id,
            purpose="own chat history",
        ),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)
    rows = conn.execute(
        """select * from (
             select 'chat' as source, id, direction, text, payload, channel, created_at
               from chat_message where user_id = %s
             union all
             select 'notification', id, 'out', title || E'\n' || body,
                    jsonb_build_object('kind', 'notification', 'title', title, 'link', link, 'card', card),
                    channel, created_at
               from notification where user_id = %s
           ) m order by created_at desc, id desc limit %s""",
        (p.user_id, p.user_id, min(max(limit, 1), 200)),
    ).fetchall()
    out = []
    for r in reversed(rows):
        item = dict(r)
        item["created_at"] = item["created_at"].isoformat()
        if isinstance(item.get("payload"), str):
            item["payload"] = json.loads(item["payload"])
        out.append(item)
    return {"messages": out}
