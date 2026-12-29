"""Onboarding pack skills.

Plain functions: `(ctx: SkillContext, params) -> dict`. Connector calls run as `agent:provisioner`
(scoped token, idempotency key per step); record keeping runs as the system. Nothing here reads
an identifier for a model: document features arrive from the API already reduced to booleans.
"""

from __future__ import annotations

import secrets
from typing import Any

from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.engine.skills import SkillError
from peopleos.kernel.notify import notify, preferred_channels


def _themes_text(summary: dict[str, Any]) -> str:
    themes = summary.get("themes")
    return ", ".join(str(t) for t in themes) if isinstance(themes, list) else ""


REQUIRED_DOCS = ["relieving_letter", "address_proof", "pan_card", "bank_proof"]
FEATURE_KEYS = {
    "doc_type",
    "issuer_present",
    "dates_consistent",
    "name_match",
    "id_format_valid",
    "id_last4_match",
    "not_expired",
    "text_length_band",
}
OWNER_FOR = {
    "laptop": "it_head",
    "account": "it_head",
    "access": "admin_head",
    "payroll": "finance_controller",
}


def _emp(ctx: Any) -> str:
    return str(ctx.subject.get("emp_id") or ctx.subject.get("id") or "")


def _subject_user(ctx: Any) -> str | None:
    emp_id = _emp(ctx)
    row = ctx.conn.execute(
        "select user_id from user_account where emp_id = %s and kind = 'human'", (emp_id,)
    ).fetchone()
    return str(row["user_id"]) if row else None


def _role_holder_user(ctx: Any, role: str) -> str | None:
    email = ctx.company.role_holder(role)
    if not email:
        return None
    row = ctx.conn.execute(
        "select user_id from user_account where lower(email) = lower(%s)", (email,)
    ).fetchone()
    return str(row["user_id"]) if row else None


def _notify(
    ctx: Any,
    user_id: str | None,
    title: str,
    body: str,
    link: str | None = None,
    card: dict[str, Any] | None = None,
) -> bool:
    if not user_id:
        return False
    notify(
        ctx.conn,
        user_id,
        title,
        body,
        link=link,
        card={"run_id": ctx.run_id, **(card or {})},
        channels=preferred_channels(ctx.conn, user_id),
    )
    return True


# ---- 2. facts -------------------------------------------------------------------------------
def facts(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    """P2 facts about the joiner, the manager's token and the offer details. No P3 column is read."""
    emp_id = _emp(ctx)
    row = ctx.conn.execute(
        """select e.emp_id, e.title, e.level_key, e.band_key, e.job_family, e.employment_type, e.status,
                  e.join_date, e.org_unit_id, e.manager_emp_id, p.name_token, p.email, p.city,
                  ou.name as team, (p.uan_last4 is not null) as has_uan
             from employment e
             join person p on p.person_id = e.person_id
             left join org_unit ou on ou.unit_id = e.org_unit_id
            where e.emp_id = %s and e.valid_to is null""",
        (emp_id,),
    ).fetchone()
    if row is None:
        raise SkillError(f"no employment record for {emp_id}")
    manager = None
    if row["manager_emp_id"]:
        manager = ctx.conn.execute(
            """select p.name_token, u.user_id from employment m
                 join person p on p.person_id = m.person_id
                 left join user_account u on u.emp_id = m.emp_id and u.kind = 'human'
                where m.emp_id = %s and m.valid_to is null""",
            (row["manager_emp_id"],),
        ).fetchone()
    band = ctx.company.band(row["band_key"])
    offer = dict(p.get("offer") or {})
    join_date = offer.get("join_date") or (
        row["join_date"].isoformat() if row["join_date"] else None
    )
    if not join_date:
        raise SkillError("no joining date on the offer or the record")
    return {
        "emp_id": row["emp_id"],
        "name_token": row["name_token"],
        "email": row["email"],
        "city": row["city"],
        "title": offer.get("role") or row["title"],
        "band_key": row["band_key"],
        "job_family": row["job_family"],
        "employment_type": row["employment_type"],
        "status": row["status"],
        "team": row["team"],
        "org_unit_id": row["org_unit_id"],
        "manager_emp_id": row["manager_emp_id"],
        "manager_token": manager["name_token"] if manager else None,
        "manager_user_id": manager["user_id"] if manager else None,
        "has_uan": bool(row["has_uan"]),
        "probation_days": band.probation_days,
        "leave_policy": band.leave_policy,
        "offer_date": str(offer.get("offer_date") or ctx.names.get("now")),
        "candidate_notice_days": int(offer.get("candidate_notice_days") or 0),
        "proposed_join_date": str(join_date),
        "requested_extras": list(offer.get("requested_extras") or []),
    }


# ---- 3. documents --------------------------------------------------------------------------
def request_documents(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    required = list(p.get("required") or REQUIRED_DOCS)
    notice_version = str(p.get("notice_version") or "2026.1")
    existing = ctx.conn.execute(
        "select consent_id from consent where subject_type = 'person' and subject_id = %s and purpose = 'onboarding_docs' and run_id = %s",
        (emp_id, ctx.run_id),
    ).fetchone()
    consent_id = existing["consent_id"] if existing else "cons_" + secrets.token_hex(6)
    if not existing:
        ctx.conn.execute(
            "insert into consent(consent_id, subject_type, subject_id, purpose, notice_version, channel, run_id) values (%s,'person',%s,'onboarding_docs',%s,'web',%s)",
            (consent_id, emp_id, notice_version, ctx.run_id),
        )
    link = f"/onboarding/{emp_id}/documents"
    notified = _notify(
        ctx,
        _subject_user(ctx),
        "Documents needed before day one",
        "Please upload: "
        + ", ".join(d.replace("_", " ") for d in required)
        + f". Your consent (privacy notice {notice_version}, purpose: onboarding documents) is recorded when you submit.",
        link=link,
        card={
            "kind": "docs_request",
            "required": required,
            "consent_id": consent_id,
            "emp_id": emp_id,
        },
    )
    return {"required": required, "consent_id": consent_id, "link": link, "notified": notified}


def doc_features(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    """Keep only the boolean features the API computed; decide in code what is missing or failed."""
    docs = [d for d in (p.get("documents") or []) if isinstance(d, dict)]
    required = list(p.get("required") or REQUIRED_DOCS)
    features = [{k: v for k, v in d.items() if k in FEATURE_KEYS} for d in docs]
    present = {str(d.get("doc_type")) for d in features}
    missing = [r for r in required if r not in present]
    issues: list[str] = []
    for d in features:
        kind = str(d.get("doc_type"))
        if d.get("name_match") is False:
            issues.append(f"{kind}: name does not match the record")
        if d.get("id_format_valid") is False:
            issues.append(f"{kind}: identifier format invalid")
        if d.get("id_last4_match") is False:
            issues.append(f"{kind}: identifier does not match the one on file")
        if d.get("dates_consistent") is False:
            issues.append(f"{kind}: dates inconsistent")
        if d.get("not_expired") is False:
            issues.append(f"{kind}: expired")
    return {
        "documents": features,
        "missing": missing,
        "issues": issues,
        "all_checks_passed": not missing and not issues,
        "count": len(features),
    }


# ---- 7-10. provisioning (runs as agent:provisioner) -------------------------------------------
def _asset_row(
    ctx: Any, emp_id: str, asset_type: str, model: str | None, ext_ref: str | None, idem: str
) -> None:
    ctx.conn.execute(
        """insert into asset(asset_id, emp_id, asset_type, model, ext_ref, idem_key, status, allocated_at, run_id)
           values (%s,%s,%s,%s,%s,%s,'allocated', now(), %s)
           on conflict (idem_key) do update set ext_ref = excluded.ext_ref, status = 'allocated'""",
        ("ast_" + secrets.token_hex(6), emp_id, asset_type, model, ext_ref, idem, ctx.run_id),
    )


def allocate_asset(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    token = ctx.subject.get("name_token")
    connector = ctx.connectors.get("it_assets")
    items: list[dict[str, Any]] = [
        {"type": "laptop", "model": str(p.get("laptop") or "standard laptop")}
    ]
    if p.get("monitor"):
        items.append({"type": "monitor", "model": "27in monitor"})
    if p.get("phone"):
        items.append({"type": "phone", "model": "company phone"})
    out: list[dict[str, Any]] = []
    created = 0
    for item in items:
        key = f"{emp_id}:{item['type']}"
        res = connector.ensure(
            "it/assets",
            key,
            {"emp_token": token, "asset_type": item["type"], "model": item["model"]},
            f"{ctx.idem_key}:{item['type']}",
        )
        created += int(res.created)
        _asset_row(
            ctx,
            emp_id,
            item["type"],
            item["model"],
            str(res.data.get("id") or ""),
            f"{ctx.idem_key}:{item['type']}",
        )
        out.append({**item, "status": res.status, "ext_ref": res.data.get("id")})
    return {"items": out, "created": created, "bundle": p.get("bundle")}


def create_account(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    res = ctx.connectors.get("it_directory").ensure(
        "it/accounts",
        emp_id,
        {
            "emp_token": ctx.subject.get("name_token"),
            "email": ctx.subject.get("email"),
            "title": p.get("title") or ctx.subject.get("title"),
            "team": p.get("team"),
        },
        ctx.idem_key,
    )
    return {"email": ctx.subject.get("email"), "status": res.status, "ext_ref": res.data.get("id")}


def issue_access_card(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    admin = ctx.connectors.get("admin_facilities")
    card = admin.ensure(
        "admin/access-cards",
        emp_id,
        {
            "emp_token": ctx.subject.get("name_token"),
            "valid_from": p.get("join_date"),
            "city": ctx.subject.get("city"),
        },
        f"{ctx.idem_key}:card",
    )
    _asset_row(
        ctx, emp_id, "access_card", None, str(card.data.get("id") or ""), f"{ctx.idem_key}:card"
    )
    seat = admin.ensure(
        "admin/seats",
        emp_id,
        {
            "emp_token": ctx.subject.get("name_token"),
            "team": p.get("team"),
            "city": ctx.subject.get("city"),
        },
        f"{ctx.idem_key}:seat",
    )
    return {
        "card": {"status": card.status, "ext_ref": card.data.get("id")},
        "seat": {"status": seat.status, "ext_ref": seat.data.get("id")},
    }


def setup_payroll(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    """Payroll master record plus the PF applicability rule. The wage is read in code for the rule
    and sent to payroll (which needs it); it is never returned into the run context."""
    emp_id = _emp(ctx)
    row = ctx.conn.execute(
        """select e.monthly_gross_inr, e.employment_type, e.join_date, e.band_key, p.name_token, (p.uan_last4 is not null) as has_uan
             from employment e join person p on p.person_id = e.person_id
            where e.emp_id = %s and e.valid_to is null""",
        (emp_id,),
    ).fetchone()
    if row is None:
        raise SkillError(f"no employment record for {emp_id}")
    gross = float(row["monthly_gross_inr"] or 0)
    pf = ctx.rules.evaluate(
        "statutory.pf",
        {
            "pf_wage_monthly_inr": round(gross * 0.5, 2),
            "has_uan": bool(row["has_uan"]),
            "employment_type": row["employment_type"],
            "mode": "setup",
        },
        conn=ctx.conn,
        run_id=ctx.run_id,
        step_run_id=ctx.step_run_id,
    )
    res = ctx.connectors.get("payroll").ensure(
        "payroll/employees",
        emp_id,
        {
            "emp_token": row["name_token"],
            "join_date": row["join_date"].isoformat() if row["join_date"] else None,
            "band_key": row["band_key"],
            "employment_type": row["employment_type"],
            "monthly_gross_inr": gross,
            "pf_covered": bool(pf.outputs.get("covered")),
            "uan_on_file": bool(row["has_uan"]),
        },
        ctx.idem_key,
    )
    return {
        "status": res.status,
        "ext_ref": res.data.get("id"),
        "pf_covered": bool(pf.outputs.get("covered")),
        "uan_missing": bool(pf.outputs.get("uan_missing")),
        "pf_rule_version": pf.version,
        "flags": pf.flags,
        "needs_hr": bool(pf.outputs.get("uan_missing")),
    }


# ---- 12. join-ready check ---------------------------------------------------------------------
def ready_check(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    """Re-read every external resource (ensure-before-act in reverse) and chase whoever is late."""
    emp_id = _emp(ctx)
    checks = {
        "laptop": ("it_assets", "it/assets", f"{emp_id}:laptop"),
        "account": ("it_directory", "it/accounts", emp_id),
        "access": ("admin_facilities", "admin/access-cards", emp_id),
        "payroll": ("payroll", "payroll/employees", emp_id),
    }
    status: dict[str, str] = {}
    laggards: list[str] = []
    for name, (connector, resource, key) in checks.items():
        try:
            rec = ctx.connectors.get(connector).get(resource, key)
        except Exception as exc:  # noqa: BLE001 - a flaky system is a laggard, not a crash
            rec = None
            status[name] = f"unreachable: {type(exc).__name__}"
        if rec is None:
            laggards.append(name)
            status.setdefault(name, "missing")
        else:
            status[name] = str(rec.get("status") or "ok")
    docs_ok = bool(p.get("docs_ok", True))
    if not docs_ok:
        laggards.append("documents")
    notified: list[str] = []
    for name in laggards:
        owner = OWNER_FOR.get(name)
        if owner and _notify(
            ctx,
            _role_holder_user(ctx, owner),
            f"Join-ready check: {name} still pending for {ctx.subject.get('name_token')}",
            f"The {name} step has no record in the external system. Please complete it before the joining date.",
            link=f"/runs/{ctx.run_id}",
        ):
            notified.append(owner)
    return {"ready": not laggards, "laggards": laggards, "status": status, "notified": notified}


# ---- 13. buddy and day-1 plan ---------------------------------------------------------------------
def draft_day1_plan(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    unit = ctx.subject.get("org_unit_id")
    manager = ctx.subject.get("manager_emp_id")
    buddy = None
    if unit:
        buddy = ctx.conn.execute(
            """select e.emp_id, p.name_token from employment e join person p on p.person_id = e.person_id
                where e.org_unit_id = %s and e.status = 'active' and e.valid_to is null and e.emp_id <> %s
                  and (%s::text is null or e.emp_id <> %s)
                order by e.join_date asc nulls last limit 1""",
            (unit, emp_id, manager, manager),
        ).fetchone()
    team = str(p.get("team") or "the team")
    plan = [
        "09:30 Front desk: laptop, access card, seat",
        "10:00 Manager welcome and team introductions",
        f"11:00 Buddy walkthrough of {team} systems and rituals",
        "14:00 IT security briefing and policy e-acknowledgements",
        "16:00 First-week goals agreed with the manager",
    ]
    return {
        "buddy_emp_id": buddy["emp_id"] if buddy else None,
        "buddy_token": buddy["name_token"] if buddy else None,
        "plan": plan,
        "manager_emp_id": manager,
    }


# ---- 14. welcome pack ------------------------------------------------------------------------------
def send_welcome_pack(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    acks = list(
        p.get("acks") or ["code_of_conduct", "it_acceptable_use", "posh_policy", "leave_policy"]
    )
    note = str(p.get("note") or "Welcome aboard.")
    emp_id = _emp(ctx)
    sent = _notify(
        ctx,
        _subject_user(ctx),
        "Welcome to TBO: your day-1 pack",
        note
        + "\n\nPlease read and acknowledge: "
        + ", ".join(a.replace("_", " ") for a in acks)
        + ".",
        link=f"/onboarding/{emp_id}/acknowledge",
        card={"kind": "welcome_pack", "acks": acks, "emp_id": emp_id},
    )
    return {"sent": sent, "acks_requested": acks}


# ---- 15. day-30 check-in ---------------------------------------------------------------------------
def checkin_request(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    sent = _notify(
        ctx,
        _subject_user(ctx),
        "Thirty days in: how is it going?",
        "Reply in chat with a few lines: what is working, what is not, and anything you need. Your manager does not see the raw reply; HR sees a summary.",
        link=f"/chat?topic=day30&emp_id={emp_id}",
        card={"kind": "checkin", "emp_id": emp_id},
    )
    return {"sent": sent}


def checkin_record(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    summary = {
        "sentiment": p.get("sentiment"),
        "themes": p.get("themes") or [],
        "follow_up": bool(p.get("follow_up")),
    }
    append(
        ctx.conn,
        AuditEvent(
            actor_type="system",
            actor_id="pack:onboarding",
            action="onboarding.checkin.summary",
            decision="INFO",
            run_id=ctx.run_id,
            step_run_id=ctx.step_run_id,
            subject_type="employee",
            subject_id=emp_id,
            output_summary=summary,
        ),
    )
    hr_notified = False
    if summary["follow_up"]:
        from peopleos.kernel.tasks.approvers import ApproverResolver

        hr_bp = ApproverResolver(ctx.company).hr_bp_for(ctx.conn, emp_id)
        hr_notified = _notify(
            ctx,
            hr_bp.user_id if hr_bp else None,
            f"Day-30 check-in needs a follow-up ({ctx.subject.get('name_token')})",
            f"Sentiment: {summary['sentiment']}; themes: {_themes_text(summary)}",
            link=f"/runs/{ctx.run_id}",
        )
    return {**summary, "hr_notified": hr_notified}
