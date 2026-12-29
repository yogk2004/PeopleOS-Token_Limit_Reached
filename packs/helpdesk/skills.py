"""Helpdesk skills: cache and retrieval in code, delivery on the asker's channel, complaint routing."""

from __future__ import annotations

from typing import Any

from peopleos.kernel import rag
from peopleos.kernel.engine.skills import SkillError
from peopleos.kernel.notify import notify, preferred_channels

ROUTE_ROLE = {"posh": "icc_officer", "whistleblower": "compliance_lead", "grievance": "hr_head"}


def conversation_for(conn: Any, user_id: str, channel: str) -> int:
    """The conversation a helpdesk message belongs to: the person's active one on this channel,
    else a new one, so an answer that arrives after they left Chat still has a place (it is
    resumed on their next visit, or closed by the idle rule and read under History).

    The lifecycle itself (closing, idling, expiring confirmations) is the concierge pack's, in
    packs/concierge/conversations.py; the advisory-lock key is the same so the two never race
    into a second active conversation."""
    conn.execute(
        "select pg_advisory_xact_lock(hashtext(%s))", (f"chat_conversation:{user_id}:{channel}",)
    )
    row = conn.execute(
        "select id from chat_conversation where user_id = %s and channel = %s and status = 'active'",
        (user_id, channel),
    ).fetchone()
    if row is None:
        row = conn.execute(
            """insert into chat_conversation(user_id, channel, title, started_at, last_message_at, status)
               values (%s, %s, 'HR helpdesk answer', now(), now(), 'active') returning id""",
            (user_id, channel),
        ).fetchone()
    else:
        conn.execute(
            "update chat_conversation set last_message_at = now() where id = %s", (row["id"],)
        )
    assert row is not None
    return int(row["id"])


def _emp(ctx: Any) -> str:
    return str(ctx.subject.get("emp_id") or ctx.subject.get("id") or "")


def _user_of(ctx: Any, emp_id: str) -> str | None:
    row = ctx.conn.execute(
        "select user_id from user_account where emp_id = %s and kind = 'human'", (emp_id,)
    ).fetchone()
    return str(row["user_id"]) if row else None


def _role_holder_user(ctx: Any, role: str) -> str | None:
    email = ctx.company.role_holder(role)
    if not email:
        return None
    row = ctx.conn.execute(
        "select user_id from user_account where lower(email) = lower(%s)", (email,)
    ).fetchone()
    return str(row["user_id"]) if row else None


def retrieve(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    question = str(p.get("question") or "").strip()
    if not question:
        raise SkillError("empty question")
    cached = rag.cache_lookup(ctx.conn, question, run_id=ctx.run_id)
    if cached:
        return {
            "cache_hit": True,
            "answer": cached.get("answer"),
            "citations": cached.get("citations") or [],
            "cached_question": cached.get("cached_question"),
            "score": cached.get("score"),
            "passages": [],
        }
    hits = rag.search(ctx.conn, question, k=4, run_id=ctx.run_id)
    return {
        "cache_hit": False,
        "passages": [
            {"id": h["section"], "heading": h["heading"], "text": h["text"], "score": h["score"]}
            for h in hits
        ],
        "top_score": hits[0]["score"] if hits else 0.0,
        "sources": sorted({h["source"] for h in hits}),
    }


def reply(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    user_id = _user_of(ctx, emp_id)
    answer = str(p.get("answer") or "").strip()
    citations = [str(c) for c in (p.get("citations") or []) if c]
    cache_hit = bool(p.get("cache_hit"))
    human_confirmed = bool(p.get("human_confirmed"))
    if not answer:
        answer = (
            "I could not find this in the handbook. Your HR business partner has been asked and "
            "will reply to you directly."
        )
    suffix = ""
    if human_confirmed:
        suffix = " (reviewed by HR)"
    elif cache_hit:
        suffix = " (from an earlier answer)"
    text = answer + suffix
    if citations:
        text += "\n\nSources: " + ", ".join(citations)
    channel = str(p.get("channel") or "web")
    if user_id:
        ctx.conn.execute(
            "insert into chat_message(user_id, channel, direction, text, payload, conversation_id) values (%s, %s, 'out', %s, %s, %s)",
            (
                user_id,
                channel,
                text,
                __import__("json").dumps({"run_id": ctx.run_id, "citations": citations}),
                conversation_for(ctx.conn, user_id, channel),
            ),
        )
        notify(
            ctx.conn,
            user_id,
            "HR helpdesk answer",
            text,
            link=f"/chat?run={ctx.run_id}",
            card={"run_id": ctx.run_id},
            channels=(channel,) if channel != "web" else preferred_channels(ctx.conn, user_id),
        )
    remembered = False
    if answer and not cache_hit and (human_confirmed or float(p.get("confidence") or 0) >= 0.7):
        rag.cache_store(
            ctx.conn,
            str(p.get("question") or ""),
            {"answer": answer, "citations": citations, "human_confirmed": human_confirmed},
        )
        remembered = True
    return {
        "delivered": bool(user_id),
        "channel": channel,
        "remembered": remembered,
        "human_confirmed": human_confirmed,
        "cache_hit": cache_hit,
    }


def route_complaint(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    """Only ids travel: the complaint text stays in the vault, readable by the committee alone."""
    route_type = str(p.get("route_type") or "grievance")
    complaint_id = str(p.get("complaint_id") or "")
    if not complaint_id:
        raise SkillError("complaint id missing")
    role = ROUTE_ROLE.get(route_type, "hr_head")
    officer = _role_holder_user(ctx, role)
    if officer:
        notify(
            ctx.conn,
            officer,
            "A confidential complaint needs your attention",
            f"Complaint {complaint_id} ({route_type}) is waiting in the vault. Only the committee can open it.",
            link=f"/complaints/{complaint_id}",
        )
    asker = _user_of(ctx, _emp(ctx))
    if asker:
        notify(
            ctx.conn,
            asker,
            "Your message was routed confidentially",
            "What you wrote has gone directly to the responsible committee. No automated system "
            "read it. You will hear from a person within two working days.",
            card={"run_id": ctx.run_id},
        )
    return {"routed_to": role, "officer_notified": bool(officer), "asker_told": bool(asker)}
