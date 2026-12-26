"""Notifications: a web inbox row for every message, plus an outbox row per external channel.

Channel adapters (Slack, Teams) drain the outbox; the web app reads `notification` directly.
Bodies are run through the PII masker before they are stored so a notification can never leak an
identifier into a chat tool.
"""

from __future__ import annotations

import json
from typing import Any

import psycopg

from peopleos.kernel.pii.patterns import mask_text


def notify(
    conn: psycopg.Connection[Any],
    user_id: str,
    title: str,
    body: str,
    link: str | None = None,
    card: dict[str, Any] | None = None,
    channels: tuple[str, ...] = ("web",),
) -> int:
    safe_body, _ = mask_text(body)
    safe_title, _ = mask_text(title)
    row = conn.execute(
        "insert into notification(user_id, channel, title, body, link, card) values (%s,'web',%s,%s,%s,%s) returning id",
        (user_id, safe_title, safe_body, link, json.dumps(card) if card else None),
    ).fetchone()
    assert row is not None
    for ch in channels:
        if ch == "web":
            continue
        conn.execute(
            "insert into outbox(kind, channel, recipient, payload) values ('notification', %s, %s, %s)",
            (
                ch,
                user_id,
                json.dumps({"title": safe_title, "body": safe_body, "link": link, "card": card}),
            ),
        )
    return int(row["id"])


def preferred_channels(conn: psycopg.Connection[Any], user_id: str) -> tuple[str, ...]:
    """Web plus every chat channel the person has linked (`channel_identity`)."""
    rows = conn.execute(
        "select distinct channel from channel_identity where user_id = %s order by channel",
        (user_id,),
    ).fetchall()
    return ("web", *[str(r["channel"]) for r in rows if r["channel"] != "web"])
