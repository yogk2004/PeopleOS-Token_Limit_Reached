"""Append-only, hash-chained audit log.

Each row stores `prev_hash` and `hash = sha256(canonical(row) + prev_hash)`. The database
forbids UPDATE and DELETE on the table (grant + trigger). `verify()` recomputes the chain and
reports the first row that does not match: an edited row, even by a DBA, breaks the chain.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

import psycopg

CHAIN_LOCK_ID = 42001  # advisory lock that serialises appends
GENESIS = "0" * 64


@dataclass
class AuditEvent:
    actor_type: str  # human | agent | system | connector
    actor_id: str
    action: str
    decision: str = ""  # ALLOW | REQUIRE_HUMAN | DENY | APPROVED | REJECTED | INFO
    acting_for: str = ""
    run_id: str = ""
    step_run_id: int | None = None
    subject_type: str = ""
    subject_id: str = ""
    inputs_ref: str = ""
    output_summary: dict[str, Any] = field(default_factory=dict)
    policy_versions: list[str] = field(default_factory=list)
    prompt_version: str = ""
    model: str = ""
    reasoning: str = ""
    cost_inr: float = 0.0
    security: bool = False
    ts: datetime | None = None


_CHAIN_FIELDS = (
    "ts",
    "actor_type",
    "actor_id",
    "acting_for",
    "action",
    "decision",
    "run_id",
    "step_run_id",
    "subject_type",
    "subject_id",
    "inputs_ref",
    "output_summary",
    "policy_versions",
    "prompt_version",
    "model",
    "reasoning",
    "cost_inr",
    "security",
)


def _canonical(values: dict[str, Any], prev_hash: str) -> str:
    body = {k: values.get(k) for k in _CHAIN_FIELDS}
    ts = body["ts"]
    if isinstance(ts, datetime):
        body["ts"] = ts.astimezone(UTC).isoformat(timespec="microseconds")
    body["cost_inr"] = f"{float(body['cost_inr'] or 0):.6f}"
    body["prev_hash"] = prev_hash
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def compute_hash(values: dict[str, Any], prev_hash: str) -> str:
    return hashlib.sha256(_canonical(values, prev_hash).encode("utf-8")).hexdigest()


def append(conn: psycopg.Connection[Any], ev: AuditEvent) -> tuple[int, str]:
    """Append one event inside the caller's transaction. Returns (seq, hash)."""
    conn.execute("select pg_advisory_xact_lock(%s)", (CHAIN_LOCK_ID,))
    # audit_head() is SECURITY DEFINER: the head is the true head, not the last row the caller may see
    head = conn.execute("select hash from audit_head()").fetchone()
    prev_hash = head["hash"] if head else GENESIS
    values = asdict(ev)
    values["ts"] = ev.ts or datetime.now(UTC)
    digest = compute_hash(values, prev_hash)
    row = conn.execute(
        """
        insert into audit_event (ts, actor_type, actor_id, acting_for, action, decision, run_id,
            step_run_id, subject_type, subject_id, inputs_ref, output_summary, policy_versions,
            prompt_version, model, reasoning, cost_inr, security, prev_hash, hash)
        values (%(ts)s, %(actor_type)s, %(actor_id)s, %(acting_for)s, %(action)s, %(decision)s,
            %(run_id)s, %(step_run_id)s, %(subject_type)s, %(subject_id)s, %(inputs_ref)s,
            %(output_summary)s::jsonb, %(policy_versions)s::jsonb, %(prompt_version)s, %(model)s,
            %(reasoning)s, %(cost_inr)s, %(security)s, %(prev_hash)s, %(hash)s)
        returning seq
        """,
        {
            **values,
            "output_summary": json.dumps(values["output_summary"], default=str),
            "policy_versions": json.dumps(values["policy_versions"]),
            "prev_hash": prev_hash,
            "hash": digest,
        },
    ).fetchone()
    assert row is not None
    return int(row["seq"]), digest


@dataclass
class VerifyResult:
    ok: bool
    checked: int
    first_bad_seq: int | None = None
    reason: str = ""


def verify(
    conn: psycopg.Connection[Any], start_seq: int = 1, limit: int | None = None
) -> VerifyResult:
    """Recompute the chain from `start_seq`. Any edited or reordered row is reported."""
    q = "select * from audit_event where seq >= %s order by seq"
    params: tuple[Any, ...] = (start_seq,)
    if limit:
        q += " limit %s"
        params = (start_seq, limit)
    rows = conn.execute(q, params).fetchall()
    prev_hash = GENESIS
    if start_seq > 1:
        prior = conn.execute(
            "select hash from audit_event where seq < %s order by seq desc limit 1", (start_seq,)
        ).fetchone()
        prev_hash = prior["hash"] if prior else GENESIS
    for i, row in enumerate(rows):
        if row["prev_hash"] != prev_hash:
            return VerifyResult(False, i, row["seq"], "prev_hash does not match previous row")
        expected = compute_hash(dict(row), prev_hash)
        if row["hash"] != expected:
            return VerifyResult(False, i, row["seq"], "row content does not match its hash")
        prev_hash = row["hash"]
    return VerifyResult(True, len(rows))
