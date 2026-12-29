"""Onboarding pack API: start a journey, submit documents, acknowledge policies, day-30 reply.

Documents are reduced to boolean *features* here, in code, with the person's own record: name
match, identifier format, last-4 match. The raw text is never stored and never reaches a model.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from peopleos.api.deps import human, kernel, tx
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.pii.patterns import find_pii, last4, mask_text, verhoeff_valid
from peopleos.kernel.principal import Principal
from peopleos.kernel.tasks import waiting

router = APIRouter(tags=["onboarding"])
WORKFLOW = "onboarding.v1"
ISSUER_WORDS = re.compile(
    r"\b(ltd|limited|pvt|private|inc|llp|bank|government|govt|income tax|uidai|university|college|municipal|corporation)\b",
    re.I,
)
ID_DOCS = {
    "pan_card": ("PAN", "pan_last4"),
    "aadhaar": ("AADHAAR", "aadhaar_last4"),
    "bank_proof": ("LONG_DIGITS", "bank_last4"),
}


class DocumentIn(BaseModel):
    doc_type: str = Field(pattern=r"^[a-z_]{3,40}$")
    text: str = Field(default="", max_length=20_000)
    issuer: str | None = None
    issued_on: date | None = None
    expires_on: date | None = None


class DocumentsIn(BaseModel):
    documents: list[DocumentIn]
    consent: bool = True


class StartIn(BaseModel):
    emp_id: str
    join_date: date | None = None
    offer_date: date | None = None
    candidate_notice_days: int = 0
    role: str | None = None
    requested_extras: list[str] = []


class AckIn(BaseModel):
    policies: list[str]


class CheckinIn(BaseModel):
    reply: str = Field(max_length=4000)


def extract_features(doc: DocumentIn, person: dict[str, Any], today: date) -> dict[str, Any]:
    """Boolean features only. Comparisons with the identifiers on file happen here, in code."""
    text = doc.text or ""
    low = text.lower()
    first = str(person.get("first_name") or "").lower()
    last = str(person.get("last_name") or "").lower()
    name_match = bool(first and last and first in low and last in low)
    issuer_present = bool(doc.issuer) or bool(ISSUER_WORDS.search(text))
    dates_consistent = True
    if doc.issued_on and doc.issued_on > today:
        dates_consistent = False
    if doc.issued_on and doc.expires_on and doc.expires_on <= doc.issued_on:
        dates_consistent = False
    not_expired = doc.expires_on is None or doc.expires_on >= today
    id_format_valid: bool | None = None
    id_last4_match: bool | None = None
    if doc.doc_type in ID_DOCS:
        kind, column = ID_DOCS[doc.doc_type]
        matches = [m for m in find_pii(text) if m.kind == kind]
        if doc.doc_type == "aadhaar":
            matches = [m for m in matches if verhoeff_valid(re.sub(r"\D", "", m.text))]
        id_format_valid = bool(matches)
        on_file = person.get(column)
        if matches and on_file:
            id_last4_match = any(last4(m.text) == on_file for m in matches)
        elif matches:
            id_last4_match = None
        else:
            id_last4_match = False if on_file else None
    n = len(text)
    band = "short" if n < 200 else ("medium" if n < 2000 else "long")
    return {
        "doc_type": doc.doc_type,
        "issuer_present": issuer_present,
        "dates_consistent": dates_consistent,
        "name_match": name_match,
        "id_format_valid": id_format_valid,
        "id_last4_match": id_last4_match,
        "not_expired": not_expired,
        "text_length_band": band,
    }


def _allowed_for(p: Principal, emp_id: str) -> None:
    if p.emp_id != emp_id and not p.has_role("hr_ops", "hr_head"):
        raise HTTPException(403, "only the joiner or HR operations can do this")


def _emit(
    k: Kernel, p: Principal, action: str, emp_id: str, event_type: str, payload: dict[str, Any]
) -> list[str]:
    """Every emit passes the PDP as `event.emit`: own record, HR scope or the subject's manager."""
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
                context={"pack_action": action},
            ),
        )
        if not d.allowed:
            raise HTTPException(403, d.reason)
    # The event bus is the system: the caller is recorded on the event, the audit rows it writes
    # (workflow starts, PDP decisions) are not limited by the caller's own row visibility.
    with k.db.tx(ctx=DbContext.system()) as conn:
        return k.engine.ingest_event(conn, event_type, {"emp_id": emp_id, **payload}, principal=p)


@router.post("/onboarding/start")
def start_journey(
    body: StartIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """HR starts a journey by emitting the HRIS offer-accepted event (idempotent on its content)."""
    if not p.has_role("hr_ops", "hr_head"):
        raise HTTPException(403, "HR operations start onboarding journeys")
    with k.db.tx(ctx=DbContext.system()) as conn:
        row = conn.execute(
            "select e.join_date, e.title from employment e where e.emp_id = %s and e.valid_to is null",
            (body.emp_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(404, "no employment record for that employee id")
    offer = {
        "join_date": (body.join_date or row["join_date"] or date.today()).isoformat(),
        "offer_date": (body.offer_date or date.today()).isoformat(),
        "candidate_notice_days": body.candidate_notice_days,
        "role": body.role or row["title"],
        "requested_extras": body.requested_extras,
    }
    runs = _emit(k, p, "event.emit", body.emp_id, "hris.offer.accepted", {"offer": offer})
    return {"started_runs": runs, "offer": offer}


@router.post("/onboarding/{emp_id}/documents")
def submit_documents(
    emp_id: str, body: DocumentsIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    _allowed_for(p, emp_id)
    if not body.consent:
        raise HTTPException(400, "consent is required to process onboarding documents")
    with k.db.tx(ctx=DbContext.system()) as conn:
        person = conn.execute(
            """select p.first_name, p.last_name, p.pan_last4, p.aadhaar_last4, p.bank_last4
                 from person p join employment e on e.person_id = p.person_id
                where e.emp_id = %s and e.valid_to is null""",
            (emp_id,),
        ).fetchone()
    if person is None:
        raise HTTPException(404, "unknown employee")
    today = k.engine.clock.now().date()
    features = [extract_features(d, dict(person), today) for d in body.documents]
    with k.db.tx(ctx=DbContext.system()) as conn:
        conn.execute(
            "update consent set granted_at = coalesce(granted_at, now()), channel = %s where subject_type = 'person' and subject_id = %s and purpose = 'onboarding_docs'",
            (p.channel or "web", emp_id),
        )
    runs = _emit(
        k,
        p,
        "onboarding.docs.submit",
        emp_id,
        "onboarding.docs.submitted",
        {"documents": features, "consent_granted": True, "count": len(features)},
    )
    return {"accepted": len(features), "features": features, "started_runs": runs}


@router.post("/onboarding/{emp_id}/acknowledge")
def acknowledge(
    emp_id: str, body: AckIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    _allowed_for(p, emp_id)
    _emit(
        k,
        p,
        "onboarding.ack",
        emp_id,
        "onboarding.policies.acknowledged",
        {"policies": body.policies},
    )
    return {"acknowledged": body.policies}


@router.post("/onboarding/{emp_id}/checkin")
def checkin(
    emp_id: str, body: CheckinIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    _allowed_for(p, emp_id)
    masked, _ = mask_text(body.reply)
    _emit(k, p, "onboarding.checkin.reply", emp_id, "onboarding.checkin.replied", {"reply": masked})
    return {"received": True}


@router.post("/onboarding/{emp_id}/ready")
def mark_ready(
    emp_id: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    if not p.has_role("hr_ops", "hr_head", "it_owner", "admin_owner"):
        raise HTTPException(403, "HR, IT or Admin mark a joiner ready")
    _emit(k, p, "onboarding.ready", emp_id, "onboarding.ready", {})
    return {"ready": True}


@router.get("/onboarding/journeys")
def journeys(
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    d = k.pdp.decide(
        conn,
        PolicyRequest(
            p, action="read:runs", resource_type="workflow_run", purpose="onboarding journeys"
        ),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)
    if p.has_role("hr_ops", "hr_head"):
        runs = conn.execute(
            """select r.run_id, r.subject_id, r.state, r.started_at, r.ended_at, r.cost_inr,
                      r.context->'vars'->'joiner'->>'name_token' as name_token,
                      r.context->'vars'->'joiner'->>'title' as title,
                      r.context->'vars'->'joiner'->>'team' as team,
                      (select count(*) from step_run s where s.run_id = r.run_id and s.state = 'done') as steps_done,
                      (select count(*) from step_run s where s.run_id = r.run_id and s.state in ('human','waiting','paused')) as steps_parked,
                      (select count(*) from step_run s where s.run_id = r.run_id and s.human_touch and coalesce(s.human_touch_kind,'') not in ('candidate','employee','manager_confirm')) as back_office_touches,
                      (select string_agg(distinct s.step_id, ',') from step_run s where s.run_id = r.run_id and s.state in ('human','waiting')) as waiting_step
                 from workflow_run r where r.workflow_id = %s order by r.started_at desc limit 100""",
            (WORKFLOW,),
        ).fetchall()
        pending = conn.execute(
            """select e.emp_id, p.name_token, e.title, e.join_date from employment e join person p on p.person_id = e.person_id
                where e.status = 'preboarding' and e.valid_to is null
                  and not exists (select 1 from workflow_run r where r.workflow_id = %s and r.subject_id = e.emp_id and r.state not in ('cancelled','failed'))
                order by e.join_date nulls last limit 50""",
            (WORKFLOW,),
        ).fetchall()
    else:
        runs = conn.execute(
            "select run_id, subject_id, state, started_at, ended_at, cost_inr from workflow_run where workflow_id = %s and subject_id = %s order by started_at desc",
            (WORKFLOW, p.emp_id),
        ).fetchall()
        pending = []

    def ser(r: dict[str, Any]) -> dict[str, Any]:
        return {
            k2: (
                v.isoformat()
                if hasattr(v, "isoformat")
                else (float(v) if k2 == "cost_inr" and v is not None else v)
            )
            for k2, v in r.items()
        }

    out = [ser(dict(r)) for r in runs]
    _name_waiting(k, p, out)
    return {"runs": out, "not_started": [ser(dict(r)) for r in pending]}


def _name_waiting(k: Kernel, p: Principal, rows: list[dict[str, Any]]) -> None:
    """`waiting_on` is the person (with their role), the event or "the system" a live run waits
    on, as the Inbox words it; `waiting_step` keeps the step ids for developers."""
    for row in rows:
        row["waiting_on"] = None
    live = [r for r in rows if r.get("state") in ("running", "waiting", "paused")]
    if not live:
        return
    with k.db.tx(ctx=DbContext.system()) as sys_conn:
        for row in live:
            row["waiting_on"] = waiting.short_text(
                sys_conn,
                row["run_id"],
                registry=k.registry,
                viewer_emp_id=p.emp_id,
                resolver=k.tasks.resolver,
            )
