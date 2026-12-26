from __future__ import annotations

from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException

from peopleos.api.deps import human, kernel, tx
from peopleos.kernel.audit import verify
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["audit"])


@router.get("/audit")
def list_audit(
    run_id: str | None = None,
    subject_id: str | None = None,
    limit: int = 100,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> list[dict[str, Any]]:
    d = k.pdp.decide(
        conn,
        PolicyRequest(
            p,
            action="read:audit",
            resource_type="audit",
            subject_emp_id=subject_id or "",
            subject_user_id=subject_id or "",
            row_count=limit,
            purpose="audit view",
        ),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)
    rows = conn.execute(
        """select seq, ts, actor_type, actor_id, acting_for, action, decision, run_id, step_run_id, subject_type, subject_id,
                  output_summary, policy_versions, model, cost_inr, security, prev_hash, hash
             from audit_event
            where (%s::text is null or run_id = %s) and (%s::text is null or subject_id = %s)
            order by seq desc limit %s""",
        (run_id, run_id, subject_id, subject_id, limit),
    ).fetchall()
    return [{**r, "ts": r["ts"].isoformat(), "cost_inr": float(r["cost_inr"])} for r in rows]


@router.get("/audit/verify")
def verify_chain(p: Principal = Depends(human), k: Kernel = Depends(kernel)) -> dict[str, Any]:
    if not p.has_role("hr_head", "compliance", "hr_ops"):
        raise HTTPException(403, "audit verification is for HR and compliance")
    with k.db.tx(ctx=p.to_db_context()) as conn:
        res = verify(conn)
    return {
        "ok": res.ok,
        "checked": res.checked,
        "first_bad_seq": res.first_bad_seq,
        "reason": res.reason,
    }
