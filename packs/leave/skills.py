"""Leave pack skills: rules in code, no model. The ledger is the system of record."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from peopleos.kernel.engine.skills import SkillError, leave_post_entry
from peopleos.kernel.notify import notify, preferred_channels
from peopleos.kernel.rules.calendar import WorkingCalendar
from peopleos.kernel.tasks.approvers import ApproverResolver

LEAVE_TYPES = {"CL": "casual leave", "EL": "earned leave", "SL": "sick leave"}


def _emp(ctx: Any) -> str:
    return str(ctx.subject.get("emp_id") or ctx.subject.get("id") or "")


def _date(v: Any) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def _user_of(ctx: Any, emp_id: str) -> str | None:
    row = ctx.conn.execute(
        "select user_id from user_account where emp_id = %s and kind = 'human'", (emp_id,)
    ).fetchone()
    return str(row["user_id"]) if row else None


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


def balance_of(conn: Any, emp_id: str, leave_type: str) -> float:
    row = conn.execute(
        "select coalesce(sum(days), 0) as bal from leave_ledger where emp_id = %s and leave_type = %s and status = 'approved'",
        (emp_id, leave_type),
    ).fetchone()
    return float(row["bal"]) if row else 0.0


def plan(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    leave_type = str(p.get("leave_type") or "").upper()
    if leave_type not in LEAVE_TYPES:
        raise SkillError(f"unknown leave type {leave_type!r}")
    from_d, to_d = _date(p["from_date"]), _date(p["to_date"])
    if to_d < from_d:
        raise SkillError("the leave ends before it starts")
    row = ctx.conn.execute(
        "select band_key from employment where emp_id = %s and valid_to is null", (emp_id,)
    ).fetchone()
    if row is None:
        raise SkillError(f"no current employment for {emp_id}")
    cal = WorkingCalendar(ctx.company.holiday_dates(), ctx.company.working_week())
    working = cal.working_days_between(from_d - timedelta(days=1), to_d)
    policy = ctx.company.leave_policy(row["band_key"])
    return {
        "leave_type": leave_type,
        "leave_name": LEAVE_TYPES[leave_type],
        "from_date": from_d.isoformat(),
        "to_date": to_d.isoformat(),
        "calendar_days": (to_d - from_d).days + 1,
        "working_days": working,
        "balance_days": balance_of(ctx.conn, emp_id, leave_type),
        "entitlement_days": policy.get(leave_type),
        "submitted_on": ctx.clock.now().date().isoformat(),
        "reason": str(p.get("reason") or "")[:300],
    }


def post(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = _emp(ctx)
    plan_ = dict(p.get("plan") or {})
    days = float(plan_.get("working_days") or 0)
    if days <= 0:
        return {"posted": False, "reason": "no working days in the range"}
    balance = balance_of(ctx.conn, emp_id, str(plan_["leave_type"]))
    excess = max(0.0, days - balance)
    note = f"{plan_.get('leave_name')} {plan_.get('from_date')} to {plan_.get('to_date')}; decided by {p.get('decided_by') or 'rule'}"
    if excess > 0:
        note += (
            f"; {excess:g} day(s) beyond balance approved by the policy owner as leave without pay"
        )
    entry = leave_post_entry(
        ctx,
        {
            "leave_type": plan_["leave_type"],
            "days": -days,
            "entry_kind": "request",
            "from_date": plan_.get("from_date"),
            "to_date": plan_.get("to_date"),
            "status": "approved",
            "rule_version": p.get("rule_version"),
            "note": note,
        },
    )
    after = balance_of(ctx.conn, emp_id, str(plan_["leave_type"]))
    manager = ApproverResolver(ctx.company).manager_of(ctx.conn, emp_id)
    employee_told = _notify(
        ctx,
        _user_of(ctx, emp_id),
        f"Leave approved: {plan_.get('from_date')} to {plan_.get('to_date')}",
        f"{days:g} working day(s) of {plan_.get('leave_name')}. Balance now {after:g} days."
        + (f" {excess:g} day(s) are without pay." if excess > 0 else ""),
        link="/leave",
    )
    manager_told = _notify(
        ctx,
        manager.user_id if manager else None,
        f"{ctx.subject.get('name_token')} is on leave {plan_.get('from_date')} to {plan_.get('to_date')}",
        f"{days:g} working day(s), decided by {p.get('decided_by') or 'rule'}.",
        link=f"/runs/{ctx.run_id}",
    )
    return {
        "posted": True,
        "entry_id": entry["entry_id"],
        "days": -days,
        "balance_after": after,
        "excess_days": excess,
        "employee_told": employee_told,
        "manager_told": manager_told,
    }


def decline(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    plan_ = dict(p.get("plan") or {})
    told = _notify(
        ctx,
        _user_of(ctx, _emp(ctx)),
        f"Leave not approved: {plan_.get('from_date')} to {plan_.get('to_date')}",
        f"Your {plan_.get('leave_name')} request was declined by {p.get('decided_by') or 'the approver'}. "
        "Talk to your manager or HR business partner.",
        link=f"/runs/{ctx.run_id}",
    )
    return {"posted": False, "employee_told": told}
