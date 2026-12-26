from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from peopleos.api.deps import human, kernel
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["events"])


class EventIn(BaseModel):
    type: str
    payload: dict[str, Any] = {}
    event_id: str | None = None


@router.post("/events")
def emit(
    body: EventIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="event.emit",
                resource_type="event",
                resource_id=body.type,
                is_write=True,
                subject_emp_id=str(body.payload.get("emp_id", "") or ""),
            ),
        )
        if not d.allowed:
            raise HTTPException(403, d.reason)
        runs = k.engine.ingest_event(
            conn, body.type, body.payload, event_id=body.event_id, principal=p
        )
    return {"started_runs": runs}
