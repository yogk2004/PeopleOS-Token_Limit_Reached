"""Privacy endpoints (deliverable H): the DSAR export, data-subject requests, erasure and the
retention job. Thin on purpose: the PDP decides under the caller's row-level-security context,
then the kernel's privacy module does the work under the system context (compliance could not
otherwise see another person's chat history to export or delete it)."""

from __future__ import annotations

import json
import secrets
from typing import Any, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from peopleos.api.deps import human, kernel
from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.principal import Principal
from peopleos.kernel.privacy import (
    ErasureRefused,
    anonymise,
    dsar_export,
    retention_policy,
    run_retention,
)

router = APIRouter(tags=["privacy"])


def _allow(
    k: Kernel,
    conn: psycopg.Connection[Any],
    p: Principal,
    action: str,
    *,
    resource_id: str = "",
    subject_emp_id: str = "",
    purpose: str = "",
) -> None:
    d = k.pdp.decide(
        conn,
        PolicyRequest(
            p,
            action=action,
            resource_type="privacy",
            resource_id=resource_id,
            subject_emp_id=subject_emp_id,
            is_write=True,
            purpose=purpose,
        ),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)


def _jsonable(row: dict[str, Any]) -> dict[str, Any]:
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in row.items()}


# ---- export -------------------------------------------------------------------------------
@router.get("/privacy/export/{emp_id}")
def export_personal_data(
    emp_id: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """The DSAR export: your own record (raise_dsar) or, for compliance, anyone's (run_dsar)."""
    own = bool(p.emp_id) and p.emp_id == emp_id
    with k.db.tx(ctx=p.to_db_context()) as conn:
        _allow(
            k,
            conn,
            p,
            "raise_dsar" if own else "run_dsar",
            resource_id=emp_id,
            subject_emp_id=emp_id,
            purpose="dsar_export",
        )
    with k.db.tx(ctx=DbContext.system()) as sconn:
        try:
            return dsar_export(sconn, emp_id, requested_by=p.user_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc


# ---- requests -----------------------------------------------------------------------------
class RequestIn(BaseModel):
    request_type: Literal["access", "correction", "erasure"]
    note: str = ""


@router.post("/privacy/requests")
def raise_request(
    body: RequestIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """A person asks for access, a correction or erasure of their own record."""
    if not p.emp_id:
        raise HTTPException(400, "this account has no employee record")
    sla_days = int(retention_policy(k.governance.raw).get("dsar_sla_days") or 30)
    with k.db.tx(ctx=p.to_db_context()) as conn:
        _allow(k, conn, p, "raise_dsar", resource_id=p.emp_id, subject_emp_id=p.emp_id)
        row = conn.execute(
            "select person_id from employment where emp_id = %s and valid_to is null", (p.emp_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(404, "no such record")
        person_id = str(row["person_id"])
        open_one = conn.execute(
            "select request_id from dsar_request where person_id = %s and request_type = %s "
            "and status = 'open'",
            (person_id, body.request_type),
        ).fetchone()
        if open_one is not None:
            raise HTTPException(
                409, f"an open {body.request_type} request already exists: {open_one['request_id']}"
            )
        request_id = f"dsar_{secrets.token_hex(6)}"
        created = conn.execute(
            "insert into dsar_request(request_id, person_id, request_type, status, payload, sla_due) "
            "values (%s, %s, %s, 'open', %s::jsonb, now() + make_interval(days => %s)) "
            "returning request_id, person_id, request_type, status, sla_due, created_at",
            (
                request_id,
                person_id,
                body.request_type,
                json.dumps({"note": body.note[:500]}),
                sla_days,
            ),
        ).fetchone()
        assert created is not None
        append(
            conn,
            AuditEvent(
                actor_type="human",
                actor_id=p.user_id,
                action="dsar.raised",
                decision="INFO",
                subject_type="person",
                subject_id=person_id,
                output_summary={"request_id": request_id, "request_type": body.request_type},
            ),
        )
        return _jsonable(dict(created))


@router.get("/privacy/requests")
def list_requests(
    p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> list[dict[str, Any]]:
    """Open and recent requests: your own, or everyone's for compliance and HR (row-level security)."""
    with k.db.tx(ctx=p.to_db_context()) as conn:
        rows = conn.execute(
            "select request_id, person_id, request_type, status, owner_user_id, sla_due, "
            "resolved_at, created_at from dsar_request order by created_at desc limit 200"
        ).fetchall()
    return [_jsonable(dict(r)) for r in rows]


# ---- erasure ------------------------------------------------------------------------------
class EraseIn(BaseModel):
    reason: str


@router.post("/privacy/erase/{emp_id}")
def erase_personal_data(
    emp_id: str, body: EraseIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """Compliance erases an exited person by anonymisation. The row stays as a tombstone."""
    reason = body.reason.strip()
    if len(reason) < 8:
        raise HTTPException(400, "state the reason in a sentence; it is logged")
    with k.db.tx(ctx=p.to_db_context()) as conn:
        _allow(k, conn, p, "erase_personal_data", resource_id=emp_id, subject_emp_id=emp_id)
    policy = retention_policy(k.governance.raw)
    with k.db.tx(ctx=DbContext.system()) as sconn:
        try:
            return anonymise(
                sconn,
                emp_id,
                actor=p.user_id,
                reason=reason,
                hold_days=int(policy["exited_anonymise_after_days"]),
                hold_flag=str(policy["hold_flag"]),
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ErasureRefused as exc:
            raise HTTPException(409, str(exc)) from exc


# ---- retention ----------------------------------------------------------------------------
class RetentionIn(BaseModel):
    dry_run: bool = True


@router.post("/privacy/retention/run")
def run_retention_job(
    body: RetentionIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """Run the retention policy once (compliance). Dry run by default."""
    with k.db.tx(ctx=p.to_db_context()) as conn:
        _allow(k, conn, p, "run_retention", resource_id="retention")
    with k.db.tx(ctx=DbContext.system()) as sconn:
        rows = run_retention(sconn, k.governance.raw, dry_run=body.dry_run, actor=p.user_id)
    return {"dry_run": body.dry_run, "rows": rows}


@router.get("/privacy/retention")
def retention_status(p: Principal = Depends(human), k: Kernel = Depends(kernel)) -> dict[str, Any]:
    """The retention policy (public) and, for audit roles, the last jobs."""
    with k.db.tx(ctx=p.to_db_context()) as conn:
        d = k.pdp.decide(conn, PolicyRequest(p, action="read:retention"))
        if not d.allowed:
            raise HTTPException(403, d.reason)
    eff = k.governance.union(p.roles)
    jobs: list[dict[str, Any]] = []
    if "view_all_audit" in eff.actions or "run_retention" in eff.actions:
        with k.db.tx(ctx=DbContext.system()) as sconn:
            jobs = [
                _jsonable(dict(r))
                for r in sconn.execute(
                    "select id, ts, entity, action, affected, details from retention_job_log "
                    "order by id desc limit 20"
                ).fetchall()
            ]
    return {
        "policy": retention_policy(k.governance.raw),
        "jobs": jobs,
        "can_run": "run_retention" in eff.actions,
    }
