"""__Title__ skills. A skill gets a `SkillContext` (connection, run ids, principal, names,
connectors, rules, company, clock, approval) and its rendered params, and returns a JSON-able dict.
Skills never decide anything reserved: by the time one runs, the policy decision point has allowed
the step and, for reserved actions, the named humans have approved."""

from __future__ import annotations

from typing import Any

from peopleos.kernel.engine.skills import SkillError
from peopleos.kernel.notify import notify, preferred_channels


def _emp(ctx: Any) -> str:
    return str(ctx.subject.get("emp_id") or ctx.subject.get("id") or "")


def _user_of(ctx: Any, emp_id: str) -> str | None:
    row = ctx.conn.execute(
        "select user_id from user_account where emp_id = %s and kind = 'human'", (emp_id,)
    ).fetchone()
    return str(row["user_id"]) if row else None


def facts(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    """Everything the rule needs, from the record. Keep P3 fields (salary, identifiers) out."""
    request = dict(p.get("request") or {})
    emp = ctx.conn.execute(
        "select join_date from employment where emp_id = %s and valid_to is null", (_emp(ctx),)
    ).fetchone()
    if emp is None:
        raise SkillError(f"no active employment for {_emp(ctx)}")
    today = ctx.clock.now().date()
    months = (today.year - emp["join_date"].year) * 12 + today.month - emp["join_date"].month
    return {"amount_inr": float(request.get("amount_inr") or 0), "months_in_service": months}


def fulfil(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    """The write. Use `ctx.connectors.get("<name>").ensure(...)` for anything external so a retry
    never does the work twice (the idempotency key is `ctx.idem_key`)."""
    user_id = _user_of(ctx, _emp(ctx))
    if user_id:
        notify(
            ctx.conn,
            user_id,
            "__Title__: done",
            f"Your request was handled ({p.get('decision')}).",
            channels=preferred_channels(ctx.conn, user_id),
        )
    return {"fulfilled": True, "decision": p.get("decision")}


def decline(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    user_id = _user_of(ctx, _emp(ctx))
    if user_id:
        notify(
            ctx.conn,
            user_id,
            "__Title__: declined",
            "Your request was declined. Your manager or HR business partner can tell you more.",
            channels=preferred_channels(ctx.conn, user_id),
        )
    return {"declined": True}
