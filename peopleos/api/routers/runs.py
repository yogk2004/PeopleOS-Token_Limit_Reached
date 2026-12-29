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
from peopleos.kernel.tasks import waiting

router = APIRouter(tags=["runs"])


class StartIn(BaseModel):
    workflow: str
    subject_type: str = "employee"
    subject_id: str = ""
    inputs: dict[str, Any] = {}
    tag: str | None = None


def _ser(row: dict[str, Any]) -> dict[str, Any]:
    return {
        k: (
            v.isoformat()
            if hasattr(v, "isoformat")
            else (float(v) if type(v).__name__ == "Decimal" else v)
        )
        for k, v in row.items()
    }


@router.get("/runs")
def list_runs(
    state: str | None = None,
    workflow: str | None = None,
    limit: int = 50,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> list[dict[str, Any]]:
    d = k.pdp.decide(
        conn,
        PolicyRequest(
            p,
            action="read:runs",
            resource_type="workflow_run",
            row_count=limit,
            purpose="runs list",
        ),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)
    if p.has_role("hr_ops", "hr_head", "compliance"):
        rows = conn.execute(
            "select * from workflow_run where (%s::text is null or state = %s) and (%s::text is null or workflow_id = %s) order by started_at desc limit %s",
            (state, state, workflow, workflow, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "select * from workflow_run where (subject_id = %s or principal->>'sub' = %s) and (%s::text is null or state = %s) order by started_at desc limit %s",
            (p.emp_id, p.user_id, state, state, limit),
        ).fetchall()
    out = [_ser(dict(r)) for r in rows]
    live = [r for r in out if r["state"] in ("running", "waiting", "paused")]
    if live:
        # who each live run waits on, as a named person with their role (never a step id)
        with k.db.tx(ctx=DbContext.system()) as sys_conn:
            for r in live:
                r["waiting_on"] = waiting.short_text(
                    sys_conn,
                    r["run_id"],
                    registry=k.registry,
                    viewer_emp_id=p.emp_id,
                    resolver=k.tasks.resolver,
                )
    for r in out:
        r.setdefault("waiting_on", None)
    return out


@router.get("/runs/{run_id}")
def get_run(
    run_id: str,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    run = conn.execute("select * from workflow_run where run_id = %s", (run_id,)).fetchone()
    if run is None:
        raise HTTPException(404, "run not found")
    own = run["subject_id"] == p.emp_id or (run["principal"] or {}).get("sub") == p.user_id
    d = k.pdp.decide(
        conn,
        PolicyRequest(
            p,
            action="read:runs",
            resource_type="workflow_run",
            resource_id=run_id,
            subject_emp_id=str(run["subject_id"] or ""),
            purpose="run detail",
        ),
    )
    if not d.allowed or not (own or p.has_role("hr_ops", "hr_head", "compliance", "manager")):
        raise HTTPException(403, "not your run")
    status = k.engine.status(conn, run_id)
    audit = conn.execute(
        "select seq, ts, actor_type, actor_id, action, decision, output_summary, security from audit_event where run_id = %s order by seq",
        (run_id,),
    ).fetchall()
    with k.db.tx(ctx=DbContext.system()) as sys_conn:
        waits = waiting.for_run(
            sys_conn, run_id, registry=k.registry, viewer_emp_id=p.emp_id, resolver=k.tasks.resolver
        )
        open_tasks = []
        for t in status.open_tasks:
            w = waiting.for_task(
                sys_conn, t, workflow_id=str(run["workflow_id"]), resolver=k.tasks.resolver
            )
            open_tasks.append({**_ser(t), "waiting": w.as_dict()})
    return {
        "run": _ser(dict(run)),
        "steps": [_ser(s) for s in status.steps],
        "open_tasks": open_tasks,
        "waiting": waits.as_dict(),
        "human_touch": status.human_touch,
        "back_office_touch": status.back_office_touch,
        "audit": [_ser(dict(a)) for a in audit],
    }


@router.post("/runs")
def start_run(
    body: StartIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        run_id = k.engine.start_run(
            conn,
            body.workflow,
            principal=p,
            inputs=body.inputs,
            subject_type=body.subject_type,
            subject_id=body.subject_id or p.emp_id,
            tag=body.tag,
        )
    return {"run_id": run_id}


@router.post("/runs/{run_id}/resume")
def resume(
    run_id: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        n = k.engine.resume_paused(conn, run_id, p)
    return {"resumed_steps": n}
