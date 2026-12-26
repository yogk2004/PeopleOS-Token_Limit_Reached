"""People: the system of record as each role may see it.

Every call passes the policy decision point (reads included). Rows come back through
row-level security; fields come back through the masking layer: P3 fields are never in a
list, masked with the last four digits in a profile when the role may see that much, hidden
entirely for managers, and revealed in clear only to an entitled role, at an entitled step,
with a stated purpose that is logged.
"""

from __future__ import annotations

import json
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from peopleos.api.deps import human, kernel, tx
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.crypto.envelope import get_envelope
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["people"])

# P3 fields a profile carries, with their columns: (encrypted column, last-4 column).
P3_COLUMNS: dict[str, tuple[str | None, str | None]] = {
    "person.phone": ("phone_enc", "phone_last4"),
    "person.aadhaar": ("aadhaar_enc", "aadhaar_last4"),
    "person.pan": ("pan_enc", "pan_last4"),
    "person.bank_account": ("bank_account_enc", "bank_last4"),
    "person.uan": ("uan_enc", "uan_last4"),
    "person.address": ("address_enc", None),
    "person.dob": (None, None),
    "employment.monthly_gross_inr": (None, None),
}
P2_FIELDS = (
    "person.first_name",
    "person.last_name",
    "person.email",
    "person.city",
    "employment.title",
    "employment.org_unit_id",
    "employment.join_date",
    "employment.status",
)

LIST_SQL = """
select e.emp_id, p.person_id, p.first_name, p.last_name, p.name_token, p.email, p.city,
       e.title, e.level_key, e.band_key, e.job_family, e.org_unit_id, o.name as org_unit,
       e.manager_emp_id, e.status, e.join_date, e.employment_type,
       (select concat_ws(' ', mp.first_name, mp.last_name) from employment me
          join person mp on mp.person_id = me.person_id
         where me.emp_id = e.manager_emp_id and me.valid_to is null limit 1) as manager_name
  from employment e
  join person p on p.person_id = e.person_id
  left join org_unit o on o.unit_id = e.org_unit_id
 where e.valid_to is null
"""


def _jsonable(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in row.items():
        if hasattr(value, "isoformat"):
            out[key] = value.isoformat()
        elif type(value).__name__ == "Decimal":
            out[key] = float(value)
        else:
            out[key] = value
    return out


def _decide(
    k: Kernel,
    conn: psycopg.Connection[Any],
    p: Principal,
    *,
    resource: str = "person",
    subject: str = "",
    fields: tuple[str, ...] = (),
    purpose: str = "",
    step_id: str = "",
    row_count: int = 1,
    resource_id: str = "",
) -> Any:
    return k.pdp.decide(
        conn,
        PolicyRequest(
            p,
            action=f"read:{resource}",
            resource_type=resource,
            resource_id=resource_id or subject,
            subject_emp_id=subject,
            fields=fields,
            purpose=purpose,
            step_id=step_id,
            row_count=row_count,
        ),
    )


def _log_read(
    conn: psycopg.Connection[Any], p: Principal, resource: str, rows: int, purpose: str
) -> bool:
    """Record the read; raise a rate alert when one person pulls too many rows in a minute."""
    conn.execute(
        "insert into read_access_log(user_id, resource, row_count, purpose) values (%s, %s, %s, %s)",
        (p.user_id, resource, rows, purpose or None),
    )
    return False


def _rate_alert(conn: psycopg.Connection[Any], k: Kernel, p: Principal) -> bool:
    threshold = int(
        (k.governance.raw.get("bulk_read") or {}).get("alert_threshold_rows_per_minute", 200)
    )
    agg = conn.execute(
        "select coalesce(sum(row_count), 0) as n from read_access_log where user_id = %s and ts > now() - interval '1 minute'",
        (p.user_id,),
    ).fetchone()
    total = int(agg["n"]) if agg else 0
    if total <= threshold:
        return False
    recent = conn.execute(
        "select 1 from alert where kind = 'bulk_read_rate' and user_id = %s and ts > now() - interval '1 minute'",
        (p.user_id,),
    ).fetchone()
    if recent is None:
        conn.execute(
            "insert into alert(kind, severity, user_id, details) values ('bulk_read_rate', 'high', %s, %s)",
            (p.user_id, json.dumps({"rows_last_minute": int(total), "threshold": threshold})),
        )
    return True


@router.get("/people")
def list_people(
    q: str | None = None,
    status: str | None = None,
    unit: str | None = None,
    limit: int = 50,
    purpose: str = "",
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    """People this role may see: self, direct reports, or everyone (HR, compliance).

    The requested `limit` is what the policy judges (a large one raises the bulk-read alert);
    the rows returned never exceed the governance row limit.
    """
    row_limit = k.governance.bulk_row_limit
    scope_all = k.governance.union(p.roles).scopes.get("all", False)
    if scope_all:
        d = _decide(k, conn, p, fields=P2_FIELDS, row_count=max(limit, 1), purpose=purpose)
        if not d.allowed:
            raise HTTPException(403, d.reason)
        flags = list(d.flags)
    else:
        own = _decide(k, conn, p, subject=p.emp_id, fields=P2_FIELDS, purpose=purpose)
        if not own.allowed:
            raise HTTPException(403, own.reason)
        flags = []
    sql = LIST_SQL
    params: list[Any] = []
    if q:
        sql += " and (p.first_name || ' ' || p.last_name ilike %s or e.emp_id ilike %s or p.email ilike %s or e.title ilike %s)"
        params += [f"%{q}%", f"%{q}%", f"%{q}%", f"%{q}%"]
    if status:
        sql += " and e.status = %s"
        params.append(status)
    if unit:
        sql += " and e.org_unit_id = %s"
        params.append(unit)
    capped = max(1, min(limit, row_limit))
    sql += " order by p.first_name, p.last_name limit %s"
    params.append(capped + 1)
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]  # RLS already filtered
    if not scope_all:
        # a manager sees direct reports; each one is its own audited decision
        kept = []
        for r in rows:
            if r["emp_id"] == p.emp_id:
                kept.append(r)
                continue
            d = _decide(k, conn, p, subject=r["emp_id"], fields=P2_FIELDS)
            if d.allowed:
                kept.append(r)
        rows = kept
    truncated = len(rows) > capped
    rows = rows[:capped]
    _log_read(conn, p, "person", len(rows), purpose)
    rate_alert = _rate_alert(conn, k, p)
    return {
        "rows": [_jsonable(r) for r in rows],
        "limited_to": row_limit,
        "truncated": truncated or limit > row_limit,
        "bulk_alert": "bulk_read_alert" in flags or rate_alert,
        "scope": "all" if scope_all else "own_and_reports",
    }


def _profile_row(conn: psycopg.Connection[Any], emp_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        LIST_SQL.replace("where e.valid_to is null", "where e.valid_to is null and e.emp_id = %s"),
        (emp_id,),
    ).fetchone()
    return dict(row) if row else None


@router.get("/people/{emp_id}")
def get_person(
    emp_id: str,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    base = _decide(k, conn, p, subject=emp_id, fields=P2_FIELDS, resource_id=emp_id)
    if not base.allowed:
        raise HTTPException(403, base.reason)
    row = _profile_row(conn, emp_id)
    if row is None:
        # RLS hides rows this person may not read; HR gets a real 404
        raise HTTPException(404 if base.rule in ("all", "reveal") else 403, "no such record")
    # may this role see the masked form (last four digits) of P3 fields?
    p3 = _decide(k, conn, p, subject=emp_id, fields=tuple(P3_COLUMNS), resource_id=emp_id)
    show_last4 = p3.allowed and "mask_p3" in p3.flags
    person = conn.execute(
        "select dob, phone_last4, aadhaar_last4, pan_last4, bank_last4, uan_last4, ifsc, dpdp_flags, anonymised_at, "
        "(phone_enc is not null) as has_phone, (address_enc is not null) as has_address, "
        "(aadhaar_enc is not null) as has_aadhaar, (pan_enc is not null) as has_pan, "
        "(bank_account_enc is not null) as has_bank, (uan_enc is not null) as has_uan "
        "from person where person_id = %s",
        (row["person_id"],),
    ).fetchone()
    if person is None:
        raise HTTPException(404, "no such record")
    salary_present = False
    if p3.allowed:
        sal = conn.execute(
            "select monthly_gross_inr is not null as present from employment where emp_id = %s and valid_to is null",
            (emp_id,),
        ).fetchone()
        salary_present = bool(sal and sal["present"])
    sensitive: list[dict[str, Any]] = []
    for field_name, (enc_col, last4_col) in P3_COLUMNS.items():
        if field_name == "employment.monthly_gross_inr":
            present = bool(salary_present)
        elif field_name == "person.dob":
            present = person["dob"] is not None
        else:
            present = bool(person[f"has_{enc_col.split('_')[0]}"]) if enc_col else False
        rule = k.governance.reveal_rules.get(field_name) or {}
        can_reveal = any(r in rule.get("roles", []) for r in p.roles)
        sensitive.append(
            {
                "field": field_name,
                "present": present,
                "shown": "hidden" if not p3.allowed else "masked",
                "last4": (person[last4_col] if (show_last4 and last4_col) else None),
                "reveal_roles": rule.get("roles", []),
                "reveal_steps": rule.get("at_steps", []),
                "can_reveal": can_reveal and p3.allowed,
            }
        )
    out = _jsonable(row)
    out["sensitive"] = sensitive
    out["access"] = {
        "rule": base.rule,
        "p3": "last4" if show_last4 else ("hidden" if not p3.allowed else "masked"),
        "roles": list(p.roles),
    }
    leave = _decide(k, conn, p, resource="leave_ledger", subject=emp_id, resource_id=emp_id)
    if leave.allowed:
        bal = conn.execute(
            "select leave_type, coalesce(sum(days), 0) as balance from leave_ledger where emp_id = %s and status = 'approved' group by leave_type",
            (emp_id,),
        ).fetchall()
        out["leave_balances"] = {r["leave_type"]: float(r["balance"]) for r in bal}
    assets = _decide(k, conn, p, resource="asset", subject=emp_id, resource_id=emp_id)
    if assets.allowed:
        out["assets"] = [
            _jsonable(dict(r))
            for r in conn.execute(
                "select asset_id, asset_type as kind, model, status, allocated_at from asset where emp_id = %s order by allocated_at desc nulls last",
                (emp_id,),
            ).fetchall()
        ]
    out["lifecycle"] = k.governance.raw.get("lifecycle_visibility", {}).get(row["status"], {})
    _log_read(conn, p, "person", 1, "profile")
    return out


class RevealIn(BaseModel):
    field: str
    purpose: str
    step_id: str = ""


@router.post("/people/{emp_id}/reveal")
def reveal_field(
    emp_id: str,
    body: RevealIn,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    """Show one P3 field in clear: entitled role, entitled step, stated purpose, logged."""
    if body.field not in P3_COLUMNS:
        raise HTTPException(400, f"not a revealable field: {body.field}")
    if len(body.purpose.strip()) < 8:
        raise HTTPException(400, "state the purpose in a sentence; it is logged")
    d = _decide(
        k,
        conn,
        p,
        subject=emp_id,
        resource_id=emp_id,
        fields=(body.field,),
        purpose=body.purpose.strip(),
        step_id=body.step_id,
    )
    if not d.allowed or "reveal_logged" not in d.flags:
        raise HTTPException(403, d.reason if not d.allowed else "this role sees the field masked")
    enc_col, _ = P3_COLUMNS[body.field]
    value: Any = None
    if body.field == "employment.monthly_gross_inr":
        row = conn.execute(
            "select monthly_gross_inr as v from employment where emp_id = %s and valid_to is null",
            (emp_id,),
        ).fetchone()
        value = None if row is None or row["v"] is None else float(row["v"])
    elif body.field == "person.dob":
        row = conn.execute(
            "select p.dob as v from person p join employment e on e.person_id = p.person_id where e.emp_id = %s and e.valid_to is null",
            (emp_id,),
        ).fetchone()
        value = None if row is None or row["v"] is None else row["v"].isoformat()
    else:
        assert enc_col is not None
        row = conn.execute(
            f"select p.{enc_col} as v from person p join employment e on e.person_id = p.person_id where e.emp_id = %s and e.valid_to is null",
            (emp_id,),
        ).fetchone()
        value = get_envelope().decrypt(row["v"], conn) if row and row["v"] else None
    if row is None:
        raise HTTPException(404, "no such record")
    return {"field": body.field, "value": value, "logged": True, "decision_id": d.decision_id}
