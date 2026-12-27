"""Hiring pack API: requisitions, blind rankings with reasons, logged recruiter overrides,
reserved rejections and the adverse-impact report (counted in code; never a model input)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from peopleos.api.deps import human, kernel
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.engine.skills import SkillError
from peopleos.kernel.fairness import strip_protected
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.pii.patterns import mask_text
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["hiring"])
STAFF = ("recruiter", "hr_ops", "hr_head")
REPORT_ROLES = ("compliance", "hr_head", "hr_ops", "recruiter")
OPEN_RUN_STATES = ("running", "waiting", "paused")


class OverrideIn(BaseModel):
    rank: int = Field(ge=1, le=500)
    reason: str = Field(min_length=10, max_length=500)


class RejectIn(BaseModel):
    reason: str = Field(min_length=10, max_length=500)


def _skills(k: Kernel) -> Any:
    """The pack's own module, loaded the way the engine loads it (shared code, one copy)."""
    return k.registry.load_module("hiring", "skills.py")


def _check(
    k: Kernel,
    p: Principal,
    action: str,
    *,
    resource_type: str,
    resource_id: str = "",
    is_write: bool = False,
    purpose: str = "",
    fields: tuple[str, ...] = (),
) -> None:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                is_write=is_write,
                purpose=purpose,
                fields=fields,
            ),
        )
    if not d.allowed:
        raise HTTPException(403, d.reason)


def _requisition(k: Kernel, req_id: str) -> dict[str, Any]:
    with k.db.tx(ctx=DbContext.system()) as conn:
        row = conn.execute("select * from requisition where req_id = %s", (req_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "unknown requisition")
    return dict(row)


def _may_see(p: Principal, req: dict[str, Any]) -> None:
    if p.has_role(*STAFF) or p.has_role("compliance"):
        return
    if p.emp_id and req.get("hiring_manager_emp_id") == p.emp_id:
        return
    raise HTTPException(403, "only the recruiter, HR or this requisition's hiring manager")


def _names(conn: Any, emp_ids: set[str | None]) -> dict[str, str]:
    ids = [e for e in emp_ids if e]
    if not ids:
        return {}
    rows = conn.execute(
        """select e.emp_id, p.first_name, p.last_name from employment e
             join person p on p.person_id = e.person_id
            where e.emp_id = any(%s) and e.valid_to is null""",
        (ids,),
    ).fetchall()
    return {str(r["emp_id"]): f"{r['first_name']} {r['last_name']}" for r in rows}


def _board_row(c: dict[str, Any]) -> dict[str, Any]:
    features, _ = strip_protected(dict(c.get("features") or {}))
    return {
        "cand_id": c["cand_id"],
        "token": c["name_token"],
        "stage": c["stage"],
        "features": features,
        "ranking": c.get("ranking"),
        "applied_at": c["created_at"].isoformat() if c.get("created_at") else None,
    }


@router.get("/hiring/requisitions")
def requisitions(p: Principal = Depends(human), k: Kernel = Depends(kernel)) -> dict[str, Any]:
    if not (p.has_role(*STAFF) or p.has_role("manager", "compliance")):
        raise HTTPException(403, "the hiring board is for recruiters, HR and hiring managers")
    _check(k, p, "read:requisition", resource_type="requisition", purpose="hiring board")
    with k.db.tx(ctx=DbContext.system()) as conn:
        rows = conn.execute(
            """select r.*,
                      (select count(*) from candidate c where c.req_id = r.req_id) as applicants,
                      (select count(*) from candidate c where c.req_id = r.req_id and c.ranking is not null) as ranked,
                      (select count(*) from candidate c where c.req_id = r.req_id and c.ranking->>'decision' = 'shortlist' and c.stage <> 'rejected') as shortlisted,
                      (select count(*) from candidate c where c.req_id = r.req_id and c.stage = 'rejected') as rejected,
                      (select count(*) from candidate c where c.req_id = r.req_id and c.stage = 'applied' and c.ranking is null) as awaiting
                 from requisition r order by r.req_id"""
        ).fetchall()
        names = _names(
            conn, {r["hiring_manager_emp_id"] for r in rows} | {r["recruiter_emp_id"] for r in rows}
        )
    out = []
    for r in rows:
        if (
            not (p.has_role(*STAFF) or p.has_role("compliance"))
            and r["hiring_manager_emp_id"] != p.emp_id
        ):
            continue
        out.append(
            {
                "req_id": r["req_id"],
                "title": r["title"],
                "level_key": r["level_key"],
                "status": r["status"],
                "criteria": r["criteria"],
                "hiring_manager": {
                    "emp_id": r["hiring_manager_emp_id"],
                    "name": names.get(str(r["hiring_manager_emp_id"]), ""),
                },
                "recruiter": {
                    "emp_id": r["recruiter_emp_id"],
                    "name": names.get(str(r["recruiter_emp_id"]), ""),
                },
                "counts": {
                    "applicants": int(r["applicants"]),
                    "ranked": int(r["ranked"]),
                    "shortlisted": int(r["shortlisted"]),
                    "rejected": int(r["rejected"]),
                    "awaiting": int(r["awaiting"]),
                },
            }
        )
    return {
        "requisitions": out,
        "viewer": {
            "recruiter": p.has_role("recruiter"),
            "staff": p.has_role(*STAFF),
            "can_report": p.has_role(*REPORT_ROLES),
        },
        "blind": True,
    }


@router.get("/hiring/requisitions/{req_id}/candidates")
def candidates(
    req_id: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    req = _requisition(k, req_id)
    _may_see(p, req)
    _check(
        k,
        p,
        "read:candidate",
        resource_type="candidate",
        resource_id=req_id,
        purpose="blind ranking board",
        fields=("candidate.features", "candidate.ranking", "candidate.stage"),
    )
    with k.db.tx(ctx=DbContext.system()) as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                """select cand_id, name_token, stage, features, ranking, created_at from candidate
                    where req_id = %s
                    order by (ranking->>'rank')::int nulls last, cand_id""",
                (req_id,),
            ).fetchall()
        ]
        ids = [r["cand_id"] for r in rows]
        tasks = conn.execute(
            """select task_id, kind, subject_id, assignee_user_id, context->>'title' as title,
                      context->>'step_up_required' as step_up, decision_id
                 from human_task where status = 'open' and subject_type = 'candidate' and subject_id = any(%s)
                 order by created_at""",
            (ids,),
        ).fetchall()
        runs = conn.execute(
            """select distinct on (subject_id) subject_id, run_id, state, workflow_id
                 from workflow_run where subject_type = 'candidate' and subject_id = any(%s)
                 order by subject_id, started_at desc""",
            (ids,),
        ).fetchall()
        assignees = {
            str(r["user_id"]): f"{r['first_name']} {r['last_name']}"
            for r in conn.execute(
                """select u.user_id, p.first_name, p.last_name from user_account u
                     join person p on p.person_id = u.person_id where u.user_id = any(%s)""",
                ([t["assignee_user_id"] for t in tasks if t["assignee_user_id"]],),
            ).fetchall()
        }
    task_by = {}
    for t in tasks:
        task_by.setdefault(
            t["subject_id"],
            {
                "task_id": t["task_id"],
                "kind": t["kind"],
                "title": t["title"],
                "assignee": assignees.get(str(t["assignee_user_id"]), ""),
                "reserved": bool(t["decision_id"]),
            },
        )
    run_by = {r["subject_id"]: dict(r) for r in runs}
    return {
        "requisition": {
            "req_id": req["req_id"],
            "title": req["title"],
            "criteria": req["criteria"],
            "status": req["status"],
        },
        "candidates": [
            {
                **_board_row(c),
                "open_task": task_by.get(c["cand_id"]),
                "run": run_by.get(c["cand_id"]),
            }
            for c in rows
        ],
        "blind": True,
        "viewer": {"recruiter": p.has_role("recruiter"), "staff": p.has_role(*STAFF)},
    }


@router.post("/hiring/requisitions/{req_id}/applications/import")
def import_applications(
    req_id: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    if not p.has_role(*STAFF):
        raise HTTPException(403, "only the recruiter or HR start the ranking")
    _requisition(k, req_id)
    _check(
        k,
        p,
        "event.emit",
        resource_type="event",
        resource_id="candidate.applied",
        is_write=True,
        purpose="rank new applications",
    )
    with k.db.tx(ctx=DbContext.system()) as conn:
        # `attempt` counts the candidate's earlier runs. The engine derives the event id from the
        # payload, so a second click starts nothing (one run per event), while an application
        # whose run was cancelled can be imported again with a new id.
        cands = [
            (str(r["cand_id"]), int(r["earlier_runs"]))
            for r in conn.execute(
                """select c.cand_id,
                          (select count(*) from workflow_run w where w.subject_type = 'candidate'
                              and w.subject_id = c.cand_id) as earlier_runs
                     from candidate c
                    where c.req_id = %s and c.stage = 'applied' and c.ranking is null
                      and not exists (select 1 from workflow_run w where w.subject_type = 'candidate'
                                        and w.subject_id = c.cand_id and w.state = any(%s))
                    order by c.cand_id""",
                (req_id, list(OPEN_RUN_STATES)),
            ).fetchall()
        ]
        runs: list[str] = []
        for cand_id, earlier in cands:
            runs += k.engine.ingest_event(
                conn,
                "candidate.applied",
                {
                    "cand_id": cand_id,
                    "req_id": req_id,
                    "subject_id": cand_id,
                    "source": "careers_portal",
                    "attempt": earlier + 1,
                },
                principal=Principal.system("careers-portal"),
            )
    return {"started_runs": runs, "applications": len(cands), "requested_by": p.user_id}


@router.get("/hiring/candidates/{cand_id}")
def candidate_detail(
    cand_id: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    with k.db.tx(ctx=DbContext.system()) as conn:
        c = conn.execute(
            "select cand_id, req_id, name_token, stage, features, ranking, created_at from candidate where cand_id = %s",
            (cand_id,),
        ).fetchone()
    if c is None:
        raise HTTPException(404, "unknown candidate")
    req = _requisition(k, str(c["req_id"]))
    _may_see(p, req)
    _check(
        k,
        p,
        "read:candidate",
        resource_type="candidate",
        resource_id=cand_id,
        purpose="ranking explanation",
        fields=("candidate.features", "candidate.ranking", "candidate.stage"),
    )
    with k.db.tx(ctx=DbContext.system()) as conn:
        tasks = [
            dict(r)
            for r in conn.execute(
                """select task_id, kind, status, decision_id, assignee_user_id, decided_by_user_id,
                          context->>'title' as title, created_at, decided_at
                     from human_task where subject_type = 'candidate' and subject_id = %s
                     order by created_at desc limit 20""",
                (cand_id,),
            ).fetchall()
        ]
        trail = [
            dict(r)
            for r in conn.execute(
                """select seq, ts, actor_type, actor_id, action, decision, output_summary
                     from audit_event where subject_type = 'candidate' and subject_id = %s
                      and (action like 'hiring.%%' or action like 'pdp:hiring.%%')
                     order by seq desc limit 50""",
                (cand_id,),
            ).fetchall()
        ]
    for t in tasks:
        for key in ("created_at", "decided_at"):
            if t.get(key) is not None:
                t[key] = t[key].isoformat()
    for e in trail:
        e["ts"] = e["ts"].isoformat()
    return {
        **_board_row(dict(c)),
        "requisition": {
            "req_id": req["req_id"],
            "title": req["title"],
            "criteria": req["criteria"],
        },
        "tasks": tasks,
        "audit": trail,
        "blind": True,
    }


@router.post("/hiring/candidates/{cand_id}/override")
def override_rank(
    cand_id: str, body: OverrideIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    if not p.has_role("recruiter"):
        raise HTTPException(403, "only a recruiter may override a rank, and only with a reason")
    _check(
        k,
        p,
        "override_ranking_with_reason",
        resource_type="candidate",
        resource_id=cand_id,
        is_write=True,
        purpose="recruiter override",
    )
    try:
        with k.db.tx(ctx=DbContext.system()) as conn:
            result = _skills(k).override(conn, cand_id, body.rank, body.reason, p)
    except SkillError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {**result, "logged": True}


@router.post("/hiring/candidates/{cand_id}/reject")
def request_rejection(
    cand_id: str, body: RejectIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    if not p.has_role(*STAFF):
        raise HTTPException(403, "only the recruiter or HR may ask for a rejection")
    _check(
        k,
        p,
        "request_hiring_decision",
        resource_type="candidate",
        resource_id=cand_id,
        is_write=True,
        purpose="reserved rejection",
    )
    reason, _ = mask_text(body.reason.strip())
    with k.db.tx(ctx=DbContext.system()) as conn:
        c = conn.execute(
            "select cand_id, req_id, stage from candidate where cand_id = %s", (cand_id,)
        ).fetchone()
        if c is None:
            raise HTTPException(404, "unknown candidate")
        if c["stage"] in ("rejected", "withdrawn", "hired"):
            raise HTTPException(409, f"the application is already {c['stage']}")
        if conn.execute(
            "select 1 from workflow_run where workflow_id like 'hiring.reject.%%' and subject_id = %s and state = any(%s)",
            (cand_id, list(OPEN_RUN_STATES)),
        ).fetchone():
            raise HTTPException(409, "a rejection is already waiting for its decision")
        earlier = conn.execute(
            "select count(*) as n from workflow_run where workflow_id like 'hiring.reject.%%' and subject_id = %s",
            (cand_id,),
        ).fetchone()["n"]
        # the engine derives the event id from the payload: the attempt number lets a request be
        # made again after a cancelled run, while a double click still starts one run
        runs = k.engine.ingest_event(
            conn,
            "candidate.reject_requested",
            {
                "cand_id": cand_id,
                "req_id": c["req_id"],
                "reason": reason,
                "subject_id": cand_id,
                "attempt": int(earlier) + 1,
            },
            principal=p,
        )
    return {
        "started_runs": runs,
        "reserved": True,
        "decision": "hiring.final",
        "note": "the hiring manager and then the Head of HR decide, each with step-up; nothing changed yet",
    }


@router.get("/hiring/requisitions/{req_id}/adverse-impact")
def adverse_impact_report(
    req_id: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    if not p.has_role(*REPORT_ROLES):
        raise HTTPException(403, "the adverse-impact report is for compliance and HR")
    _requisition(k, req_id)
    _check(
        k,
        p,
        "read:adverse_impact",
        resource_type="ranking_report",
        resource_id=req_id,
        purpose="four-fifths review",
    )
    with k.db.tx(ctx=DbContext.system()) as conn:
        return dict(_skills(k).adverse_report(conn, req_id))
