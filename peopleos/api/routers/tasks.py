from __future__ import annotations

from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from peopleos.api.deps import human, kernel, tx
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["tasks"])


class DecideIn(BaseModel):
    decision: str
    reason: str = ""
    step_up_token: str | None = None
    channel: str = "web"


class ResolveIn(BaseModel):
    outcome: str
    note: str = ""


class DelegateIn(BaseModel):
    to_user_id: str
    note: str = ""


def _clean(task: dict[str, Any]) -> dict[str, Any]:
    out = dict(task)
    for k in ("created_at", "updated_at", "decided_at", "sla_due"):
        if out.get(k) is not None:
            out[k] = out[k].isoformat()
    return out


@router.get("/tasks")
def inbox(
    status: str = "open",
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> list[dict[str, Any]]:
    k.pdp.decide(
        conn, PolicyRequest(p, action="read:tasks", resource_type="human_task", purpose="inbox")
    )
    return [_clean(t) for t in k.tasks.inbox(conn, p, status=status)]


@router.get("/tasks/{task_id}")
def get_task(
    task_id: str,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    k.pdp.decide(
        conn, PolicyRequest(p, action="read:tasks", resource_type="human_task", resource_id=task_id)
    )
    row = conn.execute("select * from human_task where task_id = %s", (task_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "task not found (or not visible to you)")
    approvals = conn.execute(
        "select approval_id, approver_user_id, decision, reason, step_up_verified, channel, decided_at from approval where task_id = %s order by approval_id",
        (task_id,),
    ).fetchall()
    out = _clean(dict(row))
    out["approvals"] = [{**a, "decided_at": a["decided_at"].isoformat()} for a in approvals]
    return out


@router.post("/tasks/{task_id}/decide")
def decide(
    task_id: str, body: DecideIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    with k.db.tx(ctx=DbContext.system()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="task.decide",
                resource_type="human_task",
                resource_id=task_id,
                is_write=True,
            ),
        )
        if not d.allowed:
            raise HTTPException(403, d.reason)
        task = k.tasks.decide(
            conn, task_id, p, body.decision, body.reason, body.step_up_token, channel=body.channel
        )
    return _clean(task)


@router.post("/tasks/{task_id}/resolve")
def resolve(
    task_id: str, body: ResolveIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    with k.db.tx(ctx=DbContext.system()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="task.resolve",
                resource_type="human_task",
                resource_id=task_id,
                is_write=True,
            ),
        )
        if not d.allowed:
            raise HTTPException(403, d.reason)
        task = k.tasks.resolve(conn, task_id, p, body.outcome, body.note)
    return _clean(task)


@router.post("/tasks/{task_id}/delegate")
def delegate(
    task_id: str, body: DelegateIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    with k.db.tx(ctx=DbContext.system()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="task.delegate",
                resource_type="human_task",
                resource_id=task_id,
                is_write=True,
            ),
        )
        if not d.allowed:
            raise HTTPException(403, d.reason)
        task = k.tasks.delegate(conn, task_id, p, body.to_user_id, body.note)
    return _clean(task)
