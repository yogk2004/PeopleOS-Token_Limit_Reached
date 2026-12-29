"""Leave pack API: request leave, see balances, follow requests, submit a certificate."""

from __future__ import annotations

from datetime import date
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from peopleos.api.deps import human, kernel, tx
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.pii.patterns import mask_text
from peopleos.kernel.principal import Principal
from peopleos.kernel.tasks import waiting

router = APIRouter(tags=["leave"])
WORKFLOW = "leave.v1"
TYPES = ("CL", "EL", "SL")


class LeaveIn(BaseModel):
    leave_type: str
    from_date: date
    to_date: date
    reason: str = Field(default="", max_length=500)
    emp_id: str | None = None


class CertificateIn(BaseModel):
    note: str = Field(default="", max_length=500)


def _emit(
    k: Kernel, p: Principal, emp_id: str, event_type: str, payload: dict[str, Any]
) -> list[str]:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="event.emit",
                resource_type="event",
                resource_id=event_type,
                is_write=True,
                subject_emp_id=emp_id,
            ),
        )
        if not d.allowed:
            raise HTTPException(403, d.reason)
    with k.db.tx(ctx=DbContext.system()) as conn:
        return k.engine.ingest_event(conn, event_type, {"emp_id": emp_id, **payload}, principal=p)


def request_leave_for(
    k: Kernel,
    p: Principal,
    emp_id: str,
    leave_type: str,
    from_date: date,
    to_date: date,
    reason: str = "",
) -> dict[str, Any]:
    """Validate and emit `leave.requested` (shared by the HTTP route and the chat concierge)."""
    if not emp_id:
        raise HTTPException(400, "no employee record on this account")
    if emp_id != p.emp_id and not p.has_role("hr_ops", "hr_head"):
        raise HTTPException(403, "only the employee or HR operations can request leave")
    lt = leave_type.upper()
    if lt not in TYPES:
        raise HTTPException(400, f"leave_type must be one of {TYPES}")
    if to_date < from_date:
        raise HTTPException(400, "the leave ends before it starts")
    if (to_date - from_date).days > 60:
        raise HTTPException(400, "a single request covers at most 60 days")
    masked, _ = mask_text(reason)
    request = {
        "leave_type": lt,
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "reason": masked,
    }
    runs = _emit(k, p, emp_id, "leave.requested", {"request": request})
    return {"started_runs": runs, "request": request}


def balance_for(k: Kernel, p: Principal, emp_id: str) -> dict[str, Any]:
    """Balances, entitlements and policy for one person, after the policy check."""
    with k.db.tx(ctx=p.to_db_context()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="read:leave_ledger",
                resource_type="leave_ledger",
                subject_emp_id=emp_id,
                purpose="leave balance",
            ),
        )
    if not d.allowed:
        raise HTTPException(403, d.reason)
    with k.db.tx(ctx=DbContext.system()) as sconn:
        emp = sconn.execute(
            "select band_key from employment where emp_id = %s and valid_to is null", (emp_id,)
        ).fetchone()
        rows = sconn.execute(
            "select leave_type, coalesce(sum(days),0) as balance from leave_ledger where emp_id = %s and status = 'approved' group by leave_type",
            (emp_id,),
        ).fetchall()
    if emp is None:
        raise HTTPException(404, "unknown employee")
    policy = k.company.leave_policy(emp["band_key"])
    balances = {r["leave_type"]: float(r["balance"]) for r in rows}
    return {
        "emp_id": emp_id,
        "balances": {t: balances.get(t, 0.0) for t in TYPES},
        "entitlements": {t: policy.get(t) for t in TYPES},
        "policy": {k2: v for k2, v in policy.items() if k2 not in TYPES},
        "holidays": [d.isoformat() for d in sorted(k.company.holiday_dates())],
    }


@router.post("/leave/request")
def request_leave(
    body: LeaveIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    return request_leave_for(
        k, p, body.emp_id or p.emp_id, body.leave_type, body.from_date, body.to_date, body.reason
    )


@router.get("/leave/balance")
def balance(
    emp_id: str | None = None, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    return balance_for(k, p, emp_id or p.emp_id)


@router.get("/leave/requests")
def requests(
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    d = k.pdp.decide(
        conn,
        PolicyRequest(
            p, action="read:runs", resource_type="workflow_run", purpose="leave requests"
        ),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)
    base = """select r.run_id, r.subject_id, r.state, r.started_at, r.ended_at,
                     r.context->'vars'->'plan' as plan,
                     r.context->'steps'->'check'->>'decision' as decision,
                     r.context->'steps'->'post'->>'posted' as posted,
                     (select string_agg(distinct s.step_id, ',') from step_run s where s.run_id = r.run_id and s.state in ('human','waiting')) as waiting_step,
                     (select bool_or(s.human_touch) from step_run s where s.run_id = r.run_id) as human_touch
                from workflow_run r where r.workflow_id = %s"""
    if p.has_role("hr_ops", "hr_head"):
        rows = conn.execute(base + " order by r.started_at desc limit 200", (WORKFLOW,)).fetchall()
    else:
        rows = conn.execute(
            base + " and r.subject_id = %s order by r.started_at desc", (WORKFLOW, p.emp_id)
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        for key in ("started_at", "ended_at"):
            if item.get(key) is not None:
                item[key] = item[key].isoformat()
        # the named person (with their role) the request waits on, never a step id
        item["waiting_on"] = None
        out.append(item)
    live = [i for i in out if i["state"] in ("running", "waiting", "paused")]
    if live:
        with k.db.tx(ctx=DbContext.system()) as sys_conn:
            for item in live:
                item["waiting_on"] = waiting.short_text(
                    sys_conn,
                    item["run_id"],
                    registry=k.registry,
                    viewer_emp_id=p.emp_id,
                    resolver=k.tasks.resolver,
                )
    return {"requests": out}


@router.post("/leave/{emp_id}/certificate")
def certificate(
    emp_id: str, body: CertificateIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    if p.emp_id != emp_id and not p.has_role("hr_ops", "hr_head"):
        raise HTTPException(403, "only the employee or HR operations can submit a certificate")
    masked, _ = mask_text(body.note)
    _emit(k, p, emp_id, "leave.certificate.submitted", {"note": masked})
    return {"received": True}
