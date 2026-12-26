"""Channel identity: which Slack or Teams user is which account.

Linking happens once and is always anchored on something the person already proved: a code they
generated while signed in to the web app (the sign-in *is* the identity check), or the e-mail the
workspace itself vouches for. Every link is an audit event; a failed code is a security event.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from peopleos.kernel.audit import AuditEvent, append

LINK_CODE_TTL = timedelta(minutes=10)


def lookup(conn: psycopg.Connection[Any], channel: str, external_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "select channel, external_id, user_id, display, verified_by, metadata, linked_at from channel_identity where channel = %s and external_id = %s",
        (channel, external_id),
    ).fetchone()
    return dict(row) if row else None


def links_for(conn: psycopg.Connection[Any], user_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "select channel, external_id, display, verified_by, linked_at from channel_identity where user_id = %s order by linked_at",
        (user_id,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["linked_at"] = d["linked_at"].isoformat()
        out.append(d)
    return out


def link(
    conn: psycopg.Connection[Any],
    channel: str,
    external_id: str,
    user_id: str,
    *,
    display: str = "",
    verified_by: str = "code",
    metadata: dict[str, Any] | None = None,
) -> None:
    """Bind a channel user to an account (idempotent; a re-link replaces the previous account)."""
    conn.execute(
        """insert into channel_identity(channel, external_id, user_id, display, verified_by, metadata)
             values (%s,%s,%s,%s,%s,%s)
             on conflict (channel, external_id) do update
               set user_id = excluded.user_id, display = excluded.display,
                   verified_by = excluded.verified_by,
                   metadata = channel_identity.metadata || excluded.metadata, linked_at = now()""",
        (channel, external_id, user_id, display or None, verified_by, Jsonb(metadata or {})),
    )
    append(
        conn,
        AuditEvent(
            actor_type="human",
            actor_id=user_id,
            action="channel.link",
            decision="LINKED",
            subject_type="user",
            subject_id=user_id,
            output_summary={
                "channel": channel,
                "external_id": external_id,
                "verified_by": verified_by,
            },
        ),
    )


def unlink(conn: psycopg.Connection[Any], channel: str, external_id: str) -> bool:
    row = conn.execute(
        "delete from channel_identity where channel = %s and external_id = %s returning user_id",
        (channel, external_id),
    ).fetchone()
    if row is None:
        return False
    append(
        conn,
        AuditEvent(
            actor_type="human",
            actor_id=str(row["user_id"]),
            action="channel.unlink",
            decision="INFO",
            subject_type="user",
            subject_id=str(row["user_id"]),
            output_summary={"channel": channel, "external_id": external_id},
        ),
    )
    return True


def touch_metadata(
    conn: psycopg.Connection[Any], channel: str, external_id: str, metadata: dict[str, Any]
) -> None:
    """Merge a conversation reference (needed for proactive messages) into the link."""
    if not metadata:
        return
    conn.execute(
        "update channel_identity set metadata = metadata || %s where channel = %s and external_id = %s",
        (Jsonb(metadata), channel, external_id),
    )


def issue_link_code(
    conn: psycopg.Connection[Any], user_id: str, channel: str | None = None
) -> tuple[str, datetime]:
    """A six-digit code the signed-in person types in the channel within ten minutes."""
    expires = datetime.now(UTC) + LINK_CODE_TTL
    for _ in range(20):
        code = f"{secrets.randbelow(10**6):06d}"
        try:
            with conn.transaction():
                conn.execute(
                    "insert into channel_link_code(code, user_id, channel, expires_at) values (%s,%s,%s,%s)",
                    (code, user_id, channel, expires),
                )
            return code, expires
        except psycopg.errors.UniqueViolation:
            continue
    raise RuntimeError("could not allocate a link code")


def redeem_link_code(
    conn: psycopg.Connection[Any],
    code: str,
    channel: str,
    external_id: str,
    *,
    display: str = "",
    metadata: dict[str, Any] | None = None,
) -> str | None:
    """Burn a code and link the channel user to its owner. None when the code is unknown, used or stale."""
    row = conn.execute(
        "select code, user_id, channel, expires_at, used_at from channel_link_code where code = %s for update",
        (code.strip(),),
    ).fetchone()
    ok = (
        row is not None
        and row["used_at"] is None
        and row["expires_at"] > datetime.now(UTC)
        and (row["channel"] is None or row["channel"] == channel)
    )
    if not ok:
        conn.execute(
            "insert into security_event(kind, severity, principal, details) values ('channel_link_failed', 'low', %s, %s)",
            (f"{channel}:{external_id}", json.dumps({"channel": channel})),
        )
        return None
    assert row is not None
    conn.execute("update channel_link_code set used_at = now() where code = %s", (row["code"],))
    link(
        conn,
        channel,
        external_id,
        str(row["user_id"]),
        display=display,
        verified_by="code",
        metadata=metadata,
    )
    return str(row["user_id"])


def link_by_email(
    conn: psycopg.Connection[Any],
    channel: str,
    external_id: str,
    email: str,
    *,
    display: str = "",
    metadata: dict[str, Any] | None = None,
) -> str | None:
    """Link when the workspace vouches for the e-mail and exactly one active human account has it."""
    if not email or "@" not in email:
        return None
    row = conn.execute(
        "select user_id from user_account where lower(email) = lower(%s) and kind = 'human' and active",
        (email.strip(),),
    ).fetchone()
    if row is None:
        return None
    link(
        conn,
        channel,
        external_id,
        str(row["user_id"]),
        display=display,
        verified_by="email",
        metadata=metadata,
    )
    return str(row["user_id"])
