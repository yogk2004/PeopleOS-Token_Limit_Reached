"""Outbox delivery: `notify()` writes one row per external channel; an adapter drains its channel.

Rows are claimed with `for update skip locked` so several drainers never send the same message;
a failed delivery is retried with an exponential back-off and gives up after eight attempts.
"""

from __future__ import annotations

from typing import Any

import psycopg

from peopleos.kernel.channels.base import ChannelAdapter, OutboundMessage

MAX_ATTEMPTS = 8


def claim(conn: psycopg.Connection[Any], channel: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = conn.execute(
        """select id, kind, channel, recipient, payload, attempts from outbox
            where channel = %s and sent_at is null and attempts < %s and available_at <= now()
            order by id for update skip locked limit %s""",
        (channel, MAX_ATTEMPTS, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def mark_sent(conn: psycopg.Connection[Any], outbox_id: int) -> None:
    conn.execute(
        "update outbox set sent_at = now(), attempts = attempts + 1, last_error = null where id = %s",
        (outbox_id,),
    )


def mark_failed(conn: psycopg.Connection[Any], outbox_id: int, error: str) -> None:
    conn.execute(
        """update outbox set attempts = attempts + 1, last_error = %s,
                  available_at = now() + make_interval(mins => least(60, power(2, attempts)::int))
            where id = %s""",
        (error[:300], outbox_id),
    )


def pending_counts(conn: psycopg.Connection[Any]) -> dict[str, int]:
    rows = conn.execute(
        "select channel, count(*) as n from outbox where sent_at is null group by channel"
    ).fetchall()
    return {str(r["channel"]): int(r["n"]) for r in rows}


def drain(
    conn: psycopg.Connection[Any], adapter: ChannelAdapter, limit: int = 20
) -> dict[str, int]:
    """Deliver up to `limit` pending rows for the adapter's channel. Returns sent/failed counts."""
    sent = failed = 0
    for row in claim(conn, adapter.name, limit):
        payload = row["payload"] if isinstance(row["payload"], dict) else {}
        try:
            rendered = adapter.render(OutboundMessage.from_notification(payload))
            adapter.deliver(conn, str(row["recipient"] or ""), rendered)
        except Exception as exc:  # noqa: BLE001 - a channel failure must never stop the drainer
            mark_failed(conn, int(row["id"]), f"{type(exc).__name__}: {exc}")
            failed += 1
            continue
        mark_sent(conn, int(row["id"]))
        sent += 1
    return {"sent": sent, "failed": failed}
