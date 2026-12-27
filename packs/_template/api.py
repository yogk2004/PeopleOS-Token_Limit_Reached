"""__Title__ API. Mounted under /api by the kernel's app factory; the kernel is not edited.
Pattern: check the policy decision point as the caller, then do the work as the system."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from peopleos.api.deps import human, kernel
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.pii.patterns import mask_text
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["__PACK__"])


class RequestIn(BaseModel):
    amount_inr: float = Field(ge=0)
    note: str = Field(default="", max_length=500)
    emp_id: str | None = None


@router.post("/__PACK__/request")
def request(
    body: RequestIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    emp_id = body.emp_id or p.emp_id
    if not emp_id:
        raise HTTPException(400, "no employee record on this account")
    with k.db.tx(ctx=p.to_db_context()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="event.emit",
                resource_type="event",
                resource_id="__PACK__.requested",
                is_write=True,
                subject_emp_id=emp_id,
            ),
        )
    if not d.allowed:
        raise HTTPException(403, d.reason)
    note, _ = mask_text(body.note)
    with k.db.tx(ctx=DbContext.system()) as conn:
        runs = k.engine.ingest_event(
            conn,
            "__PACK__.requested",
            {"emp_id": emp_id, "request": {"amount_inr": body.amount_inr, "note": note}},
            principal=p,
        )
    return {"started_runs": runs}


@router.get("/__PACK__/requests")
def requests(p: Principal = Depends(human), k: Kernel = Depends(kernel)) -> dict[str, Any]:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        k.pdp.decide(
            conn,
            PolicyRequest(
                p, action="read:runs", resource_type="workflow_run", purpose="my requests"
            ),
        )
        rows = conn.execute(
            "select run_id, state, started_at, ended_at from workflow_run where workflow_id = '__PACK__.request.v1' and subject_id = %s order by started_at desc limit 50",
            (p.emp_id,),
        ).fetchall()
    return {
        "requests": [
            {
                **dict(r),
                "started_at": r["started_at"].isoformat(),
                "ended_at": r["ended_at"].isoformat() if r["ended_at"] else None,
            }
            for r in rows
        ]
    }
