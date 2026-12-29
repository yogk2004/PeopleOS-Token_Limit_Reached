"""Chat conversations: one per visit to Chat on the web, one per quiet stretch on Slack and Teams.

A conversation is *active* from the moment a person opens Chat (or writes on a channel) until
they leave the page, sign out, close the tab, or stay quiet for CHAT_IDLE_MINUTES (default 30).
Then it is *closed*: it appears under History as a read-only transcript, a confirmation card that
was still waiting in it has expired, and the next visit starts with an empty chat. The worker
sweeps idle conversations every minute; the API also closes an idle one the moment its owner
comes back, so nobody ever resumes a stale conversation by accident.

Everything here runs inside a transaction the caller owns; the row-level policy on both tables
limits a person to their own conversations, the system role sees all of them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

DEFAULT_IDLE_MINUTES = 30
TITLE_MAX_CHARS = 60
CHANNELS = ("web", "slack", "teams")


def idle_minutes_of(settings: Any) -> int:
    """CHAT_IDLE_MINUTES from the settings, never below one minute."""
    try:
        return max(1, int(getattr(settings, "chat_idle_minutes", DEFAULT_IDLE_MINUTES)))
    except (TypeError, ValueError):
        return DEFAULT_IDLE_MINUTES


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def _public(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    for key in ("started_at", "last_message_at", "ended_at"):
        if isinstance(out.get(key), datetime):
            out[key] = out[key].isoformat()
    if "message_count" in out and out["message_count"] is not None:
        out["message_count"] = int(out["message_count"])
    return out


def active(conn: psycopg.Connection[Any], user_id: str, channel: str) -> dict[str, Any] | None:
    """The active conversation on this channel, as stored (no idle check)."""
    row = conn.execute(
        "select * from chat_conversation where user_id = %s and channel = %s and status = 'active'",
        (user_id, channel),
    ).fetchone()
    return _public(row)


def open_or_resume(
    conn: psycopg.Connection[Any],
    user_id: str,
    channel: str,
    *,
    idle_minutes: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The conversation a new message belongs to.

    Resumes the active one unless it has been quiet longer than `idle_minutes`; that one is
    closed first and a fresh conversation starts, so a visit after a long pause is a new chat.
    """
    at = _now(now)
    # Two requests may arrive together (opening the page and sending at once, a double mount in
    # development): a row lock cannot cover a row that does not exist yet, so the pair is
    # serialised with a transaction-scoped advisory lock keyed by person and channel. The second
    # one waits for the first to commit and then resumes the conversation it created.
    conn.execute(
        "select pg_advisory_xact_lock(hashtext(%s))", (f"chat_conversation:{user_id}:{channel}",)
    )
    row = conn.execute(
        "select * from chat_conversation where user_id = %s and channel = %s and status = 'active' for update",
        (user_id, channel),
    ).fetchone()
    if row is not None and at - row["last_message_at"] > timedelta(minutes=idle_minutes):
        close(conn, int(row["id"]), now=at, reason="idle")
        row = None
    if row is None:
        row = conn.execute(
            """insert into chat_conversation(user_id, channel, started_at, last_message_at)
               values (%s, %s, %s, %s) returning *""",
            (user_id, channel, at, at),
        ).fetchone()
    assert row is not None
    out = _public(dict(row))
    assert out is not None
    return out


def touch(
    conn: psycopg.Connection[Any],
    conversation_id: int,
    *,
    now: datetime | None = None,
    title_candidate: str | None = None,
) -> None:
    """Record a message: move `last_message_at` forward and set the title from the first message
    the person wrote (already masked when stored)."""
    title = (
        (title_candidate or "").strip().splitlines()[0][:TITLE_MAX_CHARS]
        if title_candidate
        else None
    )
    conn.execute(
        """update chat_conversation
              set last_message_at = greatest(last_message_at, %s),
                  title = coalesce(title, %s)
            where id = %s""",
        (_now(now), title or None, conversation_id),
    )


def expire_pending(conn: psycopg.Connection[Any], conversation_id: int) -> int:
    """A confirmation that was still waiting when the conversation closed can no longer be used."""
    cur = conn.execute(
        """update chat_message
              set payload = jsonb_set(payload, '{pending}',
                                      (payload->'pending') || '{"consumed": true, "expired": true}'::jsonb)
            where conversation_id = %s and direction = 'out'
              and jsonb_typeof(payload->'pending') = 'object'
              and coalesce(payload->'pending'->>'consumed', 'false') <> 'true'""",
        (conversation_id,),
    )
    return int(cur.rowcount or 0)


def close(
    conn: psycopg.Connection[Any],
    conversation_id: int,
    *,
    user_id: str | None = None,
    now: datetime | None = None,
    reason: str = "left",
) -> dict[str, Any] | None:
    """Close a conversation (idempotent) and expire any confirmation still waiting in it.

    `reason` ("left", "idle", "new") only labels the caller's log line. Returns the row as it now
    stands, or None when there is no such conversation for this person."""
    params: list[Any] = [_now(now), conversation_id]
    owner = ""
    if user_id is not None:
        owner = " and user_id = %s"
        params.append(user_id)
    row = conn.execute(
        f"""update chat_conversation
               set status = 'closed', ended_at = coalesce(ended_at, %s)
             where id = %s and status = 'active'{owner}
         returning *""",
        params,
    ).fetchone()
    if row is not None:
        expire_pending(conn, conversation_id)
        return _public(dict(row))
    existing = conn.execute(
        f"select * from chat_conversation where id = %s{owner}",
        [conversation_id, *params[2:]],
    ).fetchone()
    return _public(dict(existing)) if existing is not None else None


def sweep_idle(
    conn: psycopg.Connection[Any], *, idle_minutes: int, now: datetime | None = None
) -> int:
    """Close every active conversation that has been quiet longer than `idle_minutes`."""
    at = _now(now)
    rows = conn.execute(
        """select id from chat_conversation
            where status = 'active' and last_message_at < %s
              for update skip locked""",
        (at - timedelta(minutes=idle_minutes),),
    ).fetchall()
    for r in rows:
        close(conn, int(r["id"]), now=at, reason="idle")
    return len(rows)


def list_for(
    conn: psycopg.Connection[Any], user_id: str, *, limit: int = 100
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """select c.*, (select count(*) from chat_message m where m.conversation_id = c.id) as message_count
             from chat_conversation c
            where c.user_id = %s
            order by (c.status = 'active') desc, c.last_message_at desc, c.id desc
            limit %s""",
        (user_id, max(1, min(limit, 500))),
    ).fetchall()
    return [p for p in (_public(dict(r)) for r in rows) if p is not None]


def get_for(
    conn: psycopg.Connection[Any], conversation_id: int, user_id: str
) -> dict[str, Any] | None:
    row = conn.execute(
        """select c.*, (select count(*) from chat_message m where m.conversation_id = c.id) as message_count
             from chat_conversation c where c.id = %s and c.user_id = %s""",
        (conversation_id, user_id),
    ).fetchone()
    return _public(dict(row)) if row is not None else None


def messages_of(
    conn: psycopg.Connection[Any], conversation_id: int, *, limit: int = 500
) -> list[dict[str, Any]]:
    """The stored (masked) messages of one conversation, oldest first."""
    rows = conn.execute(
        """select 'chat' as source, id, conversation_id, direction, text, payload, channel, created_at
             from chat_message where conversation_id = %s order by id desc limit %s""",
        (conversation_id, max(1, min(limit, 2000))),
    ).fetchall()
    out = []
    for r in reversed(rows):
        item = dict(r)
        item["created_at"] = item["created_at"].isoformat()
        out.append(item)
    return out
