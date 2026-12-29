"""Exit pack API: resign, answer the exit interview, follow the journey."""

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

router = APIRouter(tags=["exit"])
WORKFLOW = "exit.v1"
INTERVIEW = "exit.interview.v1"
REASONS = {
    "better_offer",
    "career_change",
    "relocation",
    "personal",
    "higher_studies",
    "health",
    "manager",
    "compensation",
    "other",
}


class ResignIn(BaseModel):
    emp_id: str | None = None  # HR may file on someone's behalf; employees file their own
    resignation_date: date | None = None
    requested_last_working_day: date | None = None
    reason_category: str | None = Field(default=None, max_length=40)
    note: str = Field(default="", max_length=2000)


class InterviewIn(BaseModel):
    answers: str = Field(min_length=1, max_length=6000)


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
    # The event bus is the system: the caller is recorded on the event, the audit rows it writes
    # (workflow starts, PDP decisions) are not limited by the caller's own row visibility.
    with k.db.tx(ctx=DbContext.system()) as conn:
        return k.engine.ingest_event(conn, event_type, {"emp_id": emp_id, **payload}, principal=p)


def file_resignation(
    k: Kernel,
    p: Principal,
    emp_id: str,
    resignation_date: date | None = None,
    requested_last_working_day: date | None = None,
    reason_category: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Validate and emit `hr.resignation.submitted` (shared by the route and the chat concierge)."""
    if not emp_id:
        raise HTTPException(400, "no employee record on this account")
    if emp_id != p.emp_id and not p.has_role("hr_ops", "hr_head"):
        raise HTTPException(403, "only the employee or HR operations can file a resignation")
    if reason_category and reason_category not in REASONS:
        raise HTTPException(400, f"reason_category must be one of {sorted(REASONS)}")
    today = k.engine.clock.now().date()
    resignation_date = resignation_date or today
    if requested_last_working_day and requested_last_working_day < resignation_date:
        raise HTTPException(400, "the requested last working day is before the resignation date")
    masked_note, _ = mask_text(note)
    request = {
        "resignation_date": resignation_date.isoformat(),
        "requested_last_working_day": (
            requested_last_working_day.isoformat() if requested_last_working_day else None
        ),
        "reason_category": reason_category,
        "note": masked_note,
        "filed_by": "self" if emp_id == p.emp_id else "hr",
    }
    runs = _emit(k, p, emp_id, "hr.resignation.submitted", {"request": request})
    return {"started_runs": runs, "request": request}


@router.post("/exit/resign")
def resign(
    body: ResignIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    return file_resignation(
        k,
        p,
        body.emp_id or p.emp_id,
        body.resignation_date,
        body.requested_last_working_day,
        body.reason_category,
        body.note,
    )


@router.post("/exit/{emp_id}/interview")
def interview(
    emp_id: str, body: InterviewIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    if p.emp_id != emp_id:
        raise HTTPException(403, "only the leaver answers their own exit interview")
    masked, found = mask_text(body.answers)
    _emit(k, p, emp_id, "exit.interview.submitted", {"answers": masked})
    return {"received": True, "masked_entities": len(found)}


@router.get("/exit/journeys")
def journeys(
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    d = k.pdp.decide(
        conn,
        PolicyRequest(p, action="read:runs", resource_type="workflow_run", purpose="exit journeys"),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)
    base = """select r.run_id, r.subject_id, r.state, r.started_at, r.ended_at, r.cost_inr,
                     r.context->'vars'->'facts'->>'name_token' as name_token,
                     r.context->'vars'->'facts'->>'title' as title,
                     r.context->'vars'->>'lwd' as last_working_day,
                     r.context->'steps'->'timeline'->>'settlement_due' as settlement_due,
                     r.context->'vars'->'fnf'->'components' as fnf_components,
                     r.context->'steps'->'settlement_watch'->>'released' as released,
                     (select count(*) from step_run s where s.run_id = r.run_id and s.state = 'done') as steps_done,
                     (select count(*) from step_run s where s.run_id = r.run_id and s.human_touch and s.human_touch_kind = 'reserved') as reserved_decisions,
                     (select count(*) from step_run s where s.run_id = r.run_id and s.human_touch and coalesce(s.human_touch_kind,'') not in ('candidate','employee','manager_confirm')) as back_office_touches,
                     (select string_agg(distinct s.step_id, ',') from step_run s where s.run_id = r.run_id and s.state in ('human','waiting')) as waiting_step
                from workflow_run r where r.workflow_id = %s"""
    if p.has_role("hr_ops", "hr_head", "finance_owner"):
        rows = conn.execute(base + " order by r.started_at desc limit 100", (WORKFLOW,)).fetchall()
    else:
        rows = conn.execute(
            base + " and r.subject_id = %s order by r.started_at desc", (WORKFLOW, p.emp_id)
        ).fetchall()

    def ser(r: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, v in r.items():
            if hasattr(v, "isoformat"):
                out[key] = v.isoformat()
            elif key == "cost_inr" and v is not None:
                out[key] = float(v)
            else:
                out[key] = v
        return out

    out = [ser(dict(r)) for r in rows]
    # the named person (with their role) the journey waits on, never a step id
    for row in out:
        row["waiting_on"] = None
    live = [r for r in out if r["state"] in ("running", "waiting", "paused")]
    if live:
        with k.db.tx(ctx=DbContext.system()) as sys_conn:
            for row in live:
                row["waiting_on"] = waiting.short_text(
                    sys_conn,
                    row["run_id"],
                    registry=k.registry,
                    viewer_emp_id=p.emp_id,
                    resolver=k.tasks.resolver,
                )
    return {"runs": out}
