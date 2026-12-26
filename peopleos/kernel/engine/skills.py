"""Skills: the deterministic things a step can do.

Built-in skills live here; packs add their own in `skills.yaml` (pointing at a Python function in
the pack or at a built-in). A skill receives a `SkillContext` and its rendered params and returns a
JSON-able dict. Skills never decide anything reserved: by the time a skill runs, the PDP has
allowed the step and, for reserved actions, the human approval has been recorded.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import psycopg

from peopleos.company.loader import CompanyConfig
from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.clock import Clock
from peopleos.kernel.connectors.base import ConnectorRegistry
from peopleos.kernel.errors import ConfigError, KernelError
from peopleos.kernel.notify import notify, preferred_channels
from peopleos.kernel.principal import Principal
from peopleos.kernel.rules.engine import RuleEngine


class SkillError(KernelError):
    pass


@dataclass
class SkillContext:
    conn: psycopg.Connection[Any]
    run_id: str
    step_run_id: int
    step_id: str
    idem_key: str
    principal: Principal
    names: dict[str, Any]
    connectors: ConnectorRegistry
    rules: RuleEngine
    company: CompanyConfig
    clock: Clock
    approval: dict[str, Any] | None = None
    emitted: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        self.emitted.append((event_type, payload))

    @property
    def subject(self) -> dict[str, Any]:
        return dict(self.names.get("subject") or {})


SkillFn = Callable[[SkillContext, dict[str, Any]], dict[str, Any]]


# ---- helpers ---------------------------------------------------------------------------------
def _resolve_user(ctx: SkillContext, to: str) -> list[str]:
    """`to` may be a user id, "subject", "manager", "hr_bp", or a role holder name."""
    subject_emp = str(ctx.subject.get("emp_id") or ctx.subject.get("id") or "")
    if to == "subject":
        row = ctx.conn.execute(
            "select user_id from user_account where emp_id = %s and kind = 'human'", (subject_emp,)
        ).fetchone()
        return [row["user_id"]] if row else []
    if to == "manager":
        row = ctx.conn.execute(
            "select manager_emp_id from employment where emp_id = %s and valid_to is null",
            (subject_emp,),
        ).fetchone()
        return [row["manager_emp_id"]] if row and row["manager_emp_id"] else []
    if to == "hr_bp":
        from peopleos.kernel.tasks.approvers import ApproverResolver

        a = ApproverResolver(ctx.company).hr_bp_for(ctx.conn, subject_emp)
        return [a.user_id] if a else []
    if to in (
        "hr_head",
        "it_head",
        "finance_controller",
        "compliance_lead",
        "icc_officer",
        "admin_head",
        "ceo",
    ):
        email = ctx.company.role_holder(to)
        row = ctx.conn.execute(
            "select user_id from user_account where lower(email) = lower(%s)", (email,)
        ).fetchone()
        return [row["user_id"]] if row else []
    return [to]


def _close_and_insert_employment(
    ctx: SkillContext, emp_id: str, changes: dict[str, Any], reason: str
) -> dict[str, Any]:
    cur = ctx.conn.execute(
        "select * from employment where emp_id = %s and valid_to is null for update", (emp_id,)
    ).fetchone()
    if cur is None:
        raise SkillError(f"no current employment for {emp_id}")
    allowed = {
        "status",
        "resignation_date",
        "last_working_day",
        "exit_date",
        "manager_emp_id",
        "org_unit_id",
        "title",
        "level_key",
        "band_key",
    }
    bad = set(changes) - allowed
    if bad:
        raise SkillError(f"employment fields not writable by a skill: {sorted(bad)}")
    new = {
        k: cur[k]
        for k in cur
        if k not in ("row_id", "valid_from", "valid_to", "changed_by", "change_reason")
    }
    new.update(changes)
    ctx.conn.execute("update employment set valid_to = now() where row_id = %s", (cur["row_id"],))
    ctx.conn.execute(
        """insert into employment(emp_id, person_id, org_unit_id, manager_emp_id, title, level_key, band_key, job_family,
               employment_type, status, join_date, resignation_date, last_working_day, exit_date, monthly_gross_inr,
               changed_by, change_reason)
           values (%(emp_id)s,%(person_id)s,%(org_unit_id)s,%(manager_emp_id)s,%(title)s,%(level_key)s,%(band_key)s,%(job_family)s,
               %(employment_type)s,%(status)s,%(join_date)s,%(resignation_date)s,%(last_working_day)s,%(exit_date)s,%(monthly_gross_inr)s,
               %(changed_by)s,%(change_reason)s)""",
        {**new, "changed_by": ctx.principal.user_id, "change_reason": reason},
    )
    return {
        "emp_id": emp_id,
        "changes": {k: str(v) for k, v in changes.items()},
        "previous_status": cur["status"],
    }


# ---- built-in skills --------------------------------------------------------------------------
def notify_send(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    recipients: list[str] = []
    to = p.get("to", "subject")
    for t in to if isinstance(to, list) else [to]:
        recipients.extend(_resolve_user(ctx, str(t)))
    sent = []
    for uid in dict.fromkeys(recipients):
        notify(
            ctx.conn,
            uid,
            str(p.get("title", "PeopleOS")),
            str(p.get("body", "")),
            link=p.get("link"),
            card=p.get("card"),
            channels=tuple(p.get("channels") or preferred_channels(ctx.conn, uid)),
        )
        sent.append(uid)
    return {"notified": sent}


def connector_ensure(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    connector = ctx.connectors.get(str(p["connector"]))
    result = connector.ensure(
        str(p["resource"]), str(p["key"]), dict(p.get("payload") or {}), ctx.idem_key
    )
    return result.as_dict()


def connector_call(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    connector = ctx.connectors.get(str(p["connector"]))
    headers = {str(k): str(v) for k, v in (p.get("headers") or {}).items()}
    if ctx.approval:
        headers.setdefault("X-Approved-By", str(ctx.approval.get("approved_by", "")))
        headers.setdefault("X-Approval-Id", str(ctx.approval.get("approval_id", "")))
    return connector.call(
        str(p.get("method", "POST")), str(p["path"]), p.get("payload"), ctx.idem_key, headers
    )


def employment_update(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = str(p.get("emp_id") or ctx.subject.get("emp_id") or ctx.subject.get("id"))
    changes = dict(p.get("fields") or {})
    if p.get("status"):
        changes["status"] = p["status"]
    return _close_and_insert_employment(
        ctx, emp_id, changes, str(p.get("reason", f"workflow {ctx.run_id}"))
    )


def leave_post_entry(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = str(p.get("emp_id") or ctx.subject.get("emp_id") or ctx.subject.get("id"))
    row = ctx.conn.execute(
        """insert into leave_ledger(emp_id, leave_type, days, entry_kind, from_date, to_date, status, rule_version, run_id, note, created_by)
           values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning entry_id""",
        (
            emp_id,
            str(p["leave_type"]),
            float(p["days"]),
            str(p.get("entry_kind", "request")),
            p.get("from_date"),
            p.get("to_date"),
            str(p.get("status", "approved")),
            p.get("rule_version"),
            ctx.run_id,
            p.get("note"),
            ctx.principal.user_id,
        ),
    ).fetchone()
    assert row is not None
    return {"entry_id": int(row["entry_id"]), "emp_id": emp_id, "days": float(p["days"])}


def leave_balance(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = str(p.get("emp_id") or ctx.subject.get("emp_id") or ctx.subject.get("id"))
    rows = ctx.conn.execute(
        "select leave_type, coalesce(sum(days),0) as balance from leave_ledger where emp_id = %s and status = 'approved' group by leave_type",
        (emp_id,),
    ).fetchall()
    return {"emp_id": emp_id, "balances": {r["leave_type"]: float(r["balance"]) for r in rows}}


def asset_assign(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = str(p.get("emp_id") or ctx.subject.get("emp_id") or ctx.subject.get("id"))
    idem = f"{ctx.idem_key}:{p['asset_type']}"
    existing = ctx.conn.execute(
        "select asset_id, status from asset where idem_key = %s", (idem,)
    ).fetchone()
    if existing:
        return {"asset_id": existing["asset_id"], "status": existing["status"], "idempotent": True}
    asset_id = f"AST-{secrets.token_hex(4).upper()}"
    ctx.conn.execute(
        """insert into asset(asset_id, emp_id, asset_type, model, ext_ref, idem_key, status, allocated_at, run_id)
           values (%s,%s,%s,%s,%s,%s,%s,now(),%s)""",
        (
            asset_id,
            emp_id,
            str(p["asset_type"]),
            p.get("model"),
            p.get("ext_ref"),
            idem,
            str(p.get("status", "allocated")),
            ctx.run_id,
        ),
    )
    return {"asset_id": asset_id, "status": p.get("status", "allocated"), "idempotent": False}


def asset_return_all(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = str(p.get("emp_id") or ctx.subject.get("emp_id") or ctx.subject.get("id"))
    cur = ctx.conn.execute(
        "update asset set status = 'returned', returned_at = now() where emp_id = %s and status = 'allocated' returning asset_id",
        (emp_id,),
    )
    ids = [r["asset_id"] for r in cur.fetchall()]
    return {"returned": ids}


def account_deactivate(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    emp_id = str(p.get("emp_id") or ctx.subject.get("emp_id") or ctx.subject.get("id"))
    cur = ctx.conn.execute(
        "update user_account set active = false where emp_id = %s and kind = 'human' and active returning user_id",
        (emp_id,),
    )
    return {"deactivated": [r["user_id"] for r in cur.fetchall()]}


def record_note(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    append(
        ctx.conn,
        AuditEvent(
            actor_type=ctx.principal.kind,
            actor_id=ctx.principal.user_id,
            acting_for=ctx.principal.acting_for,
            action=str(p.get("action", "note")),
            decision="INFO",
            run_id=ctx.run_id,
            step_run_id=ctx.step_run_id,
            subject_type=str(ctx.subject.get("type", "")),
            subject_id=str(ctx.subject.get("id", "")),
            output_summary={"note": str(p.get("text", ""))[:500]},
        ),
    )
    return {"noted": True}


def event_emit(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    ctx.emit(str(p["event"]), dict(p.get("payload") or {}))
    return {"emitted": p["event"]}


def person_lookup(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    """P1/P2 fields only. Never returns an encrypted column or a last-4."""
    emp_id = str(p.get("emp_id") or ctx.subject.get("emp_id") or ctx.subject.get("id"))
    row = ctx.conn.execute(
        """select e.emp_id, p.name_token, p.email, p.city, e.title, e.level_key, e.band_key, e.job_family,
                  e.employment_type, e.status, e.join_date, e.org_unit_id, e.manager_emp_id,
                  e.resignation_date, e.last_working_day
             from employment e join person p on p.person_id = e.person_id
            where e.emp_id = %s and e.valid_to is null""",
        (emp_id,),
    ).fetchone()
    if row is None:
        raise SkillError(f"employee {emp_id} not visible to {ctx.principal.user_id}")
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in dict(row).items()}


def org_config_set(ctx: SkillContext, p: dict[str, Any]) -> dict[str, Any]:
    ctx.conn.execute(
        "insert into org_config(key, value) values (%s, %s) on conflict (key) do update set value = excluded.value, updated_at = now()",
        (str(p["key"]), json.dumps(p.get("value"))),
    )
    return {"key": p["key"]}


BUILTIN: dict[str, SkillFn] = {
    "notify.send": notify_send,
    "connector.ensure": connector_ensure,
    "connector.call": connector_call,
    "employment.update": employment_update,
    "leave.post_entry": leave_post_entry,
    "leave.balance": leave_balance,
    "asset.assign": asset_assign,
    "asset.return_all": asset_return_all,
    "account.deactivate": account_deactivate,
    "record.note": record_note,
    "event.emit": event_emit,
    "person.lookup": person_lookup,
    "org_config.set": org_config_set,
}

# Declared data classes / write flags for the built-ins (used by the PDP request).
BUILTIN_META: dict[str, dict[str, Any]] = {
    "notify.send": {"is_write": True, "data_classes": ["P2"], "action": "notify.send"},
    "connector.ensure": {
        "is_write": True,
        "data_classes": ["P1", "P2"],
        "action": "connector.ensure",
    },
    "connector.call": {"is_write": True, "data_classes": ["P1", "P2"], "action": "connector.call"},
    "employment.update": {"is_write": True, "data_classes": ["P2"], "action": "employment.update"},
    "leave.post_entry": {"is_write": True, "data_classes": ["P2"], "action": "leave.post"},
    "leave.balance": {"is_write": False, "data_classes": ["P2"], "action": "read:leave_ledger"},
    "asset.assign": {"is_write": True, "data_classes": ["P1"], "action": "asset.assign"},
    "asset.return_all": {"is_write": True, "data_classes": ["P1"], "action": "asset.return"},
    "account.deactivate": {
        "is_write": True,
        "data_classes": ["P2"],
        "action": "account.deactivate",
    },
    "record.note": {"is_write": True, "data_classes": ["P1"], "action": "record.note"},
    "event.emit": {"is_write": True, "data_classes": ["P1"], "action": "event.emit"},
    "person.lookup": {"is_write": False, "data_classes": ["P2"], "action": "read:person"},
    "org_config.set": {"is_write": True, "data_classes": ["P1"], "action": "org_config.set"},
}


class SkillRuntime:
    def __init__(self, registry: Any) -> None:
        self.registry = registry

    def resolve(self, name: str) -> tuple[SkillFn, dict[str, Any]]:
        """Return (callable, meta) for a built-in or pack skill."""
        if name in BUILTIN:
            return BUILTIN[name], {"name": name, **BUILTIN_META[name]}
        skill = self.registry.skill(name)
        meta = {
            "name": skill.name,
            "is_write": skill.is_write,
            "data_classes": list(skill.data_classes),
            "fields": list(skill.fields),
            "action": skill.action or f"skill:{skill.name}",
            "required_scope": skill.required_scope,
            "agent_account": skill.agent_account,
            "connector": skill.connector,
        }
        if skill.builtin:
            if skill.builtin not in BUILTIN:
                raise ConfigError(f"skill {name}: unknown builtin {skill.builtin}")
            return BUILTIN[skill.builtin], meta
        return self.registry.python_skill(skill), meta
