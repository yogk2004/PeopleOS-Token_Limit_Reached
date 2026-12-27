from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from peopleos.api.deps import human, kernel
from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.controls import list_controls, set_control
from peopleos.kernel.db import DbContext
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["controls"])


class ControlIn(BaseModel):
    target_type: str = "all"
    target_id: str = "*"
    paused: bool = True
    reason: str = ""


@router.get("/controls")
def get_controls(
    p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> list[dict[str, Any]]:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        rows = list_controls(conn)
    return [{**r, "set_at": r["set_at"].isoformat()} for r in rows]


@router.post("/controls")
def set_controls(
    body: ControlIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="kill_switch" if body.target_type == "all" else "connector_kill_switch",
                resource_type="controls",
                resource_id=f"{body.target_type}:{body.target_id}",
                is_write=False,
            ),
        )
        if not d.allowed:
            raise HTTPException(403, d.reason)
        set_control(conn, body.target_type, body.target_id, body.paused, body.reason, p.user_id)
        append(
            conn,
            AuditEvent(
                actor_type="human",
                actor_id=p.user_id,
                action="controls.set",
                decision="PAUSED" if body.paused else "RESUMED",
                subject_type="controls",
                subject_id=f"{body.target_type}:{body.target_id}",
                output_summary={"reason": body.reason},
                security=True,
            ),
        )
    k.kill_switch.invalidate()
    resumed = 0
    if not body.paused:
        # parked steps go back to the queue from the same step; anything still blocked by
        # another switch parks again at dispatch
        with k.db.tx(ctx=DbContext.system()) as conn:
            resumed = k.engine.resume_all_paused(conn)
    return {"ok": True, "resumed_runs": resumed}
