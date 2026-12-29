"""Exit pack skills.

Salary is read inside these functions, used as rule input and in the payroll payload, and is never
returned into the run context (which is logged and may feed a model). Dates and durations for the
T-minus waits are computed here against the company calendar.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.engine.skills import SkillError, account_deactivate, asset_return_all
from peopleos.kernel.notify import notify, preferred_channels
from peopleos.kernel.rules.calendar import WorkingCalendar
from peopleos.kernel.tasks.approvers import ApproverResolver


# ---- helpers -----------------------------------------------------------------------------------
def _emp(ctx: Any) -> str:
    return str(ctx.subject.get("emp_id") or ctx.subject.get("id") or "")


def _subject_user(ctx: Any) -> str | None:
    row = ctx.conn.execute(
        "select user_id from user_account where emp_id = %s and kind = 'human'", (_emp(ctx),)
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


def _manager_user(ctx: Any) -> str | None:
    mgr = ApproverResolver(ctx.company).manager_of(ctx.conn, _emp(ctx))
    return mgr.user_id if mgr else None


def _hr_bp_user(ctx: Any) -> str | None:
    bp = ApproverResolver(ctx.company).hr_bp_for(ctx.conn, _emp(ctx))
    return bp.user_id if bp else None


def _notify(ctx: Any, user_id: str | None, title: str, body: str, link: str | None = None) -> bool:
    """Tell one person; the card names the run so their Inbox shows the notice with the request."""
    if not user_id:
        return False
    notify(
        ctx.conn,
        user_id,
        title,
        body,
        link=link,
        card={"run_id": ctx.run_id},
        channels=preferred_channels(ctx.conn, user_id),
    )
    return True


def _employment(ctx: Any) -> dict[str, Any]:
    row = ctx.conn.execute(
        """select e.*, p.name_token, (p.uan_last4 is not null) as has_uan
             from employment e join person p on p.person_id = e.person_id
            where e.emp_id = %s and e.valid_to is null""",
        (_emp(ctx),),
    ).fetchone()
    if row is None:
        raise SkillError(f"no current employment for {_emp(ctx)}")
    return dict(row)


def _el_balance(ctx: Any) -> float:
    row = ctx.conn.execute(
        "select coalesce(sum(days), 0) as bal from leave_ledger where emp_id = %s and leave_type = 'EL' and status = 'approved'",
        (_emp(ctx),),
    ).fetchone()
    return float(row["bal"]) if row else 0.0


def _date(v: Any) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def _calendar(ctx: Any) -> WorkingCalendar:
    return WorkingCalendar(ctx.company.holiday_dates(), ctx.company.working_week())


# ---- 2. facts -----------------------------------------------------------------------------------
def facts(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    """Notice, earliest and requested last working day, balances, tenure. No amounts leave here."""
    row = _employment(ctx)
    band = ctx.company.band(row["band_key"])
    resignation_date = _date(p.get("resignation_date") or ctx.clock.now().date())
    join = _date(row["join_date"])
    requested = (
        _date(p["requested_last_working_day"]) if p.get("requested_last_working_day") else None
    )
    on_probation = (resignation_date - join).days < band.probation_days
    gross = float(row["monthly_gross_inr"] or 0)
    inputs: dict[str, Any] = {
        "band_key": row["band_key"],
        "on_probation": on_probation,
        "resignation_date": resignation_date.isoformat(),
        "monthly_gross_inr": gross,
    }
    if requested:
        inputs["requested_last_working_day"] = requested.isoformat()
    notice = ctx.rules.evaluate("exit.notice_period", inputs, ctx.conn, ctx.run_id, ctx.step_run_id)
    o = notice.outputs
    earliest = _date(o["earliest_lwd"])
    el = _el_balance(ctx)
    policy = ctx.company.leave_policy(row["band_key"])
    assets = ctx.conn.execute(
        "select count(*) as n from asset where emp_id = %s and status = 'allocated'", (_emp(ctx),)
    ).fetchone()["n"]
    return {
        "name_token": row["name_token"],
        "title": row["title"],
        "band_key": row["band_key"],
        "join_date": join.isoformat(),
        "tenure_years": round((earliest - join).days / 365.25, 1),
        "on_probation": on_probation,
        "notice_days": int(o["notice_days"]),
        "earliest_lwd": earliest.isoformat(),
        "requested_lwd": str(o["requested_lwd"])[:10],
        "shortfall_days": int(o["shortfall_days"]),
        "early_release_requested": bool(o["early_release_requested"]),
        "buyout_applicable": int(o["shortfall_days"]) > 0,
        "el_balance_days": el,
        "el_encashment_max": policy.get("el_encashment_max"),
        "assets_allocated": int(assets),
        "manager_emp_id": row["manager_emp_id"],
        "handover_status": "pending",
        "reason_category": p.get("reason_category"),
        "rule_version": notice.version,
        "needs_legal_confirmation": notice.needs_legal_confirmation,
        "legal_source": notice.source,
    }


# ---- 6. announce --------------------------------------------------------------------------------
def notify_acceptance(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    token = ctx.subject.get("name_token")
    lwd, due = str(p.get("lwd")), str(p.get("settlement_due"))
    sent: list[str] = []
    if _notify(
        ctx,
        _subject_user(ctx),
        "Your resignation has been accepted",
        f"Last working day {lwd}. Your settlement is due by {due}. Next: handover with your manager, "
        "IT clearance on your last day, and an exit interview whenever you are ready.",
        link=f"/exit/{emp_id}",
    ):
        sent.append("employee")
    if _notify(
        ctx,
        _manager_user(ctx),
        f"Handover for {token} by {p.get('manager_handover_due')}",
        "You will get a one-tap handover confirmation in your inbox.",
        link=f"/runs/{ctx.run_id}",
    ):
        sent.append("manager")
    if _notify(
        ctx,
        _hr_bp_user(ctx),
        f"Exit started for {token}",
        f"Last working day {lwd}; settlement due {due}.",
        link=f"/runs/{ctx.run_id}",
    ):
        sent.append("hr_bp")
    ctx.emit(
        "hr.resignation.accepted",
        {"emp_id": emp_id, "last_working_day": lwd, "settlement_due": due},
    )
    return {"notified": sent, "emitted": "hr.resignation.accepted"}


# ---- 7-9. clearances ----------------------------------------------------------------------------
def it_ticket(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    res = ctx.connectors.get("it_directory").ensure(
        "it/tickets",
        f"offboarding:{_emp(ctx)}",
        {
            "type": "offboarding",
            "emp_token": ctx.subject.get("name_token"),
            "last_working_day": str(p.get("lwd")),
            "actions": ["disable account on the last working day", "collect laptop", "mailbox"],
        },
        ctx.idem_key,
    )
    return {"ticket_ref": res.data.get("id") or f"offboarding:{_emp(ctx)}", "status": res.status}


def finance_dues(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    rec = ctx.connectors.get("payroll").get("payroll/employees", _emp(ctx))
    advances = (rec or {}).get("advances") or []
    return {"on_payroll": rec is not None, "has_dues": bool(advances), "items": len(advances)}


# ---- 10. full and final draft -------------------------------------------------------------------
def fnf_draft(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    """Compute every component in code from the rules and send the numbers to payroll only."""
    row = _employment(ctx)
    emp_id = _emp(ctx)
    gross = float(row["monthly_gross_inr"] or 0)
    basic = round(gross * 0.5, 2)
    lwd = _date(p["lwd"])
    join = _date(row["join_date"])
    policy = ctx.company.leave_policy(row["band_key"])
    el = _el_balance(ctx)
    ev = ctx.rules.evaluate
    grat = ev(
        "statutory.gratuity",
        {
            "join_date": join.isoformat(),
            "last_working_day": lwd.isoformat(),
            "last_drawn_basic_da_monthly_inr": basic,
            "employment_type": row["employment_type"],
        },
        ctx.conn,
        ctx.run_id,
        ctx.step_run_id,
    )
    enc = ev(
        "leave.el_encashment",
        {
            "el_balance_days": el,
            "encashment_max_days": float(policy.get("el_encashment_max") or 0),
            "monthly_basic_inr": basic,
        },
        ctx.conn,
        ctx.run_id,
        ctx.step_run_id,
    )
    pf = ev(
        "statutory.pf",
        {
            "pf_wage_monthly_inr": basic,
            "has_uan": bool(row["has_uan"]),
            "employment_type": row["employment_type"],
            "mode": "exit",
            "months_of_membership": max(0, (lwd.year - join.year) * 12 + lwd.month - join.month),
        },
        ctx.conn,
        ctx.run_id,
        ctx.step_run_id,
    )
    components: list[dict[str, Any]] = [
        {
            "name": "salary_to_last_working_day",
            "amount_inr": round(gross / 30 * lwd.day, 2),
            "rule": "payroll",
            "version": "-",
        },
        {
            "name": "earned_leave_encashment",
            "amount_inr": float(enc.outputs["amount_inr"]),
            "rule": "leave.el_encashment",
            "version": enc.version,
        },
    ]
    if grat.outputs.get("eligible"):
        components.append(
            {
                "name": "gratuity",
                "amount_inr": float(grat.outputs["amount_inr"]),
                "rule": "statutory.gratuity",
                "version": grat.version,
            }
        )
    shortfall = int(p.get("shortfall_days") or 0)
    if shortfall > 0 and p.get("early_release_agreed"):
        components.append(
            {
                "name": "notice_shortfall_recovery",
                "amount_inr": -round(gross / 30 * shortfall, 2),
                "rule": "exit.notice_period",
                "version": "1.0.0",
            }
        )
    net = round(sum(c["amount_inr"] for c in components), 2)
    discrepancies = ["net_negative"] if net < 0 else []
    legal_notes = [
        f"{r.rule_id} v{r.version} needs legal confirmation: {r.source}"
        for r in (grat, enc, pf)
        if r.needs_legal_confirmation
    ]
    payload = {
        "emp_token": row["name_token"],
        "last_working_day": lwd.isoformat(),
        "settlement_due": str(p.get("settlement_due")),
        "components": components,
        "net_inr": net,
        "pf_exit_guidance": pf.outputs.get("exit_guidance"),
        "needs_legal_confirmation": True,
        "legal_notes": legal_notes,
        "handover_done": bool(p.get("handover_done")),
    }
    res = ctx.connectors.get("payroll").ensure("payroll/fnf", emp_id, payload, ctx.idem_key)
    cal = _calendar(ctx)
    return {
        "fnf_ref": res.data.get("id") or emp_id,
        "status": res.status,
        "components": [c["name"] for c in components],
        "component_count": len(components),
        "gratuity_eligible": bool(grat.outputs.get("eligible")),
        "completed_years": grat.outputs.get("completed_years"),
        "encashable_days": float(enc.outputs["encashable_days"]),
        "lapsed_days": float(enc.outputs["lapsed_days"]),
        "pf_exit_guidance": pf.outputs.get("exit_guidance"),
        "discrepancies": discrepancies,
        "needs_legal_confirmation": True,
        "legal_notes": legal_notes,
        "t3_date": cal.add_working_days(lwd, -3).isoformat(),
        "t1_date": cal.add_working_days(lwd, -1).isoformat(),
        "lwd_next": (lwd + timedelta(days=1)).isoformat(),
    }


# ---- 11-12. T-minus follow-ups ------------------------------------------------------------------
def chase(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    chased: list[str] = []
    token = ctx.subject.get("name_token")
    ticket = ctx.connectors.get("it_directory").get("it/tickets", f"offboarding:{_emp(ctx)}")
    if ticket is None or ticket.get("status") not in ("closed", "done"):
        if _notify(
            ctx,
            _role_holder_user(ctx, "it_head"),
            f"IT offboarding for {token} is still open",
            f"Last working day {p.get('lwd')}. Ticket {p.get('ticket_ref') or 'missing'}.",
            link=f"/runs/{ctx.run_id}",
        ):
            chased.append("it_head")
    if not p.get("handover_done") and _notify(
        ctx,
        _manager_user(ctx),
        f"Handover for {token} not confirmed yet",
        f"Three working days to the last working day ({p.get('lwd')}).",
        link=f"/runs/{ctx.run_id}",
    ):
        chased.append("manager")
    return {"chased": chased}


def fnf_final(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    row = _employment(ctx)
    el = _el_balance(ctx)
    cap = float(ctx.company.leave_policy(row["band_key"]).get("el_encashment_max") or 0)
    encashable = max(0.0, min(el, cap))
    before = float(p.get("encashable_days") or 0)
    return {
        "el_balance_days": el,
        "encashable_days": encashable,
        "changed": abs(encashable - before) > 1e-9,
        "draft_updated": False,  # a changed balance is a finance exception, never a silent rewrite
        "ready_for_release": True,
    }


# ---- 13. release (reserved) ---------------------------------------------------------------------
def release_payment(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    """Runs only after the named humans approved: payroll gets their reference; the run keeps no amounts."""
    if not ctx.approval:
        raise SkillError("fnf.release runs only with a recorded human approval")
    headers = {
        "X-Approved-By": str(ctx.approval.get("approved_by", "")),
        "X-Approval-Id": str(ctx.approval.get("approval_id", "")),
    }
    rec = ctx.connectors.get("payroll").call(
        "POST", f"/payroll/fnf/{_emp(ctx)}/release", None, ctx.idem_key, headers
    )
    return {
        "status": rec.get("status"),
        "released_by": rec.get("released_by"),
        "approval_id": rec.get("approval_id"),
        "already_released": bool(rec.get("already_released")),
        "components": [c.get("name") for c in rec.get("components", []) if isinstance(c, dict)],
    }


# ---- 14. last working day -----------------------------------------------------------------------
def revoke_access(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    out: dict[str, Any] = {}
    itd = ctx.connectors.get("it_directory")
    if itd.get("it/accounts", emp_id) is not None:
        res = itd.call("POST", f"/it/accounts/{emp_id}/deactivate", None, ctx.idem_key)
        out["it_account"] = res.get("status", "disabled")
    else:
        out["it_account"] = "no_account"
    admin = ctx.connectors.get("admin_facilities")
    if admin.get("admin/access-cards", emp_id) is not None:
        res = admin.call("POST", f"/admin/access-cards/{emp_id}/deactivate", None, ctx.idem_key)
        out["access_card"] = res.get("status", "disabled")
    else:
        out["access_card"] = "no_card"
    out["logins_deactivated"] = account_deactivate(ctx, {})["deactivated"]
    out["assets_returned"] = asset_return_all(ctx, {})["returned"]
    return out


# ---- exit interview flow ------------------------------------------------------------------------
def interview_ask(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    ok = _notify(
        ctx,
        _subject_user(ctx),
        "Your exit interview",
        "Whenever you are ready before your last working day, tell us what worked and what did not. "
        "A short summary (never your words verbatim) goes to HR.",
        link=f"/exit/{_emp(ctx)}/interview",
    )
    return {"invited": ok}


def interview_record(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    raw_themes = p.get("themes")
    themes: list[str] = [str(t) for t in raw_themes] if isinstance(raw_themes, list) else []
    summary: dict[str, Any] = {
        "sentiment": p.get("sentiment"),
        "themes": themes,
        "would_recommend": p.get("would_recommend"),
        "follow_up": bool(p.get("follow_up")),
        "note": p.get("note") or "",
    }
    append(
        ctx.conn,
        AuditEvent(
            actor_type="system",
            actor_id="pack:exit",
            action="exit.interview.summary",
            decision="INFO",
            run_id=ctx.run_id,
            step_run_id=ctx.step_run_id,
            subject_type="employee",
            subject_id=_emp(ctx),
            output_summary=summary,
        ),
    )
    hr_notified = bool(summary["follow_up"]) and _notify(
        ctx,
        _hr_bp_user(ctx),
        f"Exit interview needs a follow-up ({ctx.subject.get('name_token')})",
        f"Sentiment {summary['sentiment']}; themes: {', '.join(themes)}.",
        link=f"/runs/{ctx.run_id}",
    )
    return {**summary, "hr_notified": hr_notified}


# ---- 15. settlement watch -----------------------------------------------------------------------
def settlement_watch(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    rec = ctx.connectors.get("payroll").get("payroll/fnf", _emp(ctx)) or {}
    due = _date(p["settlement_due"])
    released = rec.get("status") == "released"
    released_on = None
    if released and rec.get("released_at"):
        released_on = datetime.fromtimestamp(
            float(rec["released_at"]), tz=ctx.clock.now().tzinfo
        ).date()
    today = ctx.clock.now().date()
    on_time = bool(released and released_on and released_on <= due)
    late = (not released and today > due) or (
        released and released_on is not None and released_on > due
    )
    alerted = False
    if late or not released:
        finance = _role_holder_user(ctx, "finance_controller")
        ctx.conn.execute(
            "insert into alert(kind, severity, user_id, details) values (%s, %s, %s, %s)",
            (
                "settlement_late" if late else "settlement_pending",
                "high" if late else "medium",
                finance,
                __import__("json").dumps(
                    {
                        "emp_token": ctx.subject.get("name_token"),
                        "settlement_due": due.isoformat(),
                        "status": rec.get("status", "missing"),
                        "run_id": ctx.run_id,
                    }
                ),
            ),
        )
        alerted = _notify(
            ctx,
            finance,
            f"Settlement {'late' if late else 'pending'} for {ctx.subject.get('name_token')}",
            f"Due {due.isoformat()}; payroll status {rec.get('status', 'missing')}.",
            link=f"/runs/{ctx.run_id}",
        )
    return {
        "released": released,
        "released_on": released_on.isoformat() if released_on else None,
        "settlement_due": due.isoformat(),
        "on_time": on_time,
        "late": late,
        "alerted": alerted,
    }
