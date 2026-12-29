"""The Policy Decision Point.

Every agent action, every human action through the API and every read passes `decide`. The
answer is ALLOW, REQUIRE_HUMAN or DENY, with the rule that fired, and every answer is written to
`rule_evaluation` and to the audit chain. Reserved decisions always come back REQUIRE_HUMAN unless
the request carries a verified human approval for exactly that task and action.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

import psycopg

from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.controls import KillSwitch
from peopleos.kernel.pdp.governance import Governance
from peopleos.kernel.pdp.registry import ReservedEntry, ReservedRegistry
from peopleos.kernel.principal import RESERVED_EXECUTE_SCOPE, Principal

Decision = Literal["ALLOW", "REQUIRE_HUMAN", "DENY"]

ALL_SCOPE_ROLES = ("hr_ops", "hr_head", "compliance", "system")
TASK_ONLY_ROLES = ("it_owner", "admin_owner", "finance_owner")
AGENT_NEVER_ACTIONS = {
    "task.decide": "reserved_approve",
    "task.delegate": "delegate",
    "controls.set": "kill_switch",
    "policy.publish": "policy_edit",
    "policy.activate": "policy_edit",
    "registry.publish": "policy_edit",
    # privacy jobs (deliverable H): a human with the grant, never an agent acting for one
    "run_dsar": "export_another_persons_data",
    "erase_personal_data": "erase_personal_data",
    "run_retention": "run_retention",
}

# Granted only by an explicit `actions:` entry in governance.yaml. The "HR may write anything in
# its scope" fallback below never covers them.
EXPLICIT_GRANT_ACTIONS = frozenset({"run_dsar", "erase_personal_data", "run_retention"})


@dataclass
class PolicyRequest:
    principal: Principal
    action: str
    resource_type: str = ""
    resource_id: str = ""
    is_write: bool = False
    data_classes: tuple[str, ...] = ()
    fields: tuple[str, ...] = ()
    purpose: str = ""
    model_bound: bool = False
    row_count: int = 1
    run_id: str = ""
    step_run_id: int | None = None
    step_id: str = ""
    subject_emp_id: str = ""
    subject_user_id: str = ""
    required_scope: str = ""
    approval_ref: tuple[str, int] | None = (
        None  # (task_id, approval_id) when executing after approval
    )
    context: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        return {
            "principal": self.principal.user_id,
            "kind": self.principal.kind,
            "acting_for": self.principal.acting_for,
            "action": self.action,
            "resource": f"{self.resource_type}:{self.resource_id}" if self.resource_type else "",
            "is_write": self.is_write,
            "data_classes": list(self.data_classes),
            "fields": list(self.fields),
            "model_bound": self.model_bound,
            "row_count": self.row_count,
            "purpose": self.purpose,
            "step_id": self.step_id,
            "approval_ref": list(self.approval_ref) if self.approval_ref else None,
        }


@dataclass
class PolicyDecision:
    decision: Decision
    rule: str
    reason: str
    decision_id: str = ""
    approver_chain: list[str] = field(default_factory=list)
    mode: str = "sequential"
    by_policy_owner: bool = False
    step_up: bool = False
    evidence_required: list[str] = field(default_factory=list)
    sla: dict[str, Any] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)
    policy_versions: list[str] = field(default_factory=list)
    audit_seq: int | None = None
    security: bool = False

    @property
    def allowed(self) -> bool:
        return self.decision == "ALLOW"

    def as_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "rule": self.rule,
            "reason": self.reason,
            "decision_id": self.decision_id,
            "approver_chain": self.approver_chain,
            "mode": self.mode,
            "by_policy_owner": self.by_policy_owner,
            "step_up": self.step_up,
            "evidence_required": self.evidence_required,
            "sla": self.sla,
            "flags": self.flags,
            "policy_versions": self.policy_versions,
            "audit_seq": self.audit_seq,
        }


class PolicyDecisionPoint:
    def __init__(
        self,
        registry: ReservedRegistry,
        governance: Governance | None = None,
        kill_switch: KillSwitch | None = None,
    ) -> None:
        self.registry = registry
        self.governance = governance or Governance.load()
        self.kill_switch = kill_switch or KillSwitch()

    # ---- public --------------------------------------------------------------------------
    def decide(self, conn: psycopg.Connection[Any], req: PolicyRequest) -> PolicyDecision:
        decision = self._decide(conn, req)
        decision.policy_versions = [f"reserved_registry:v{self.registry.version}", "governance:v1"]
        self._record(conn, req, decision)
        return decision

    # ---- rules, in order ----------------------------------------------------------------
    def _decide(self, conn: psycopg.Connection[Any], req: PolicyRequest) -> PolicyDecision:  # noqa: C901
        p = req.principal
        p3_touched = "P3" in req.data_classes or any(
            self.governance.field_class(f) == "P3" for f in req.fields
        )
        complaint = req.resource_type in ("vault.complaint", "complaint")

        # 1. kill switch: writes stop everywhere when the platform is paused
        if req.is_write:
            st = self.kill_switch.state(conn)
            if not st.read_ok:
                return PolicyDecision(
                    "DENY", "kill_switch.unreadable", "controls unreadable; writes fail closed"
                )
            if ("all", "*") in st.paused:
                return PolicyDecision(
                    "DENY", "kill_switch", st.paused[("all", "*")] or "platform paused"
                )

        # 2. nothing sensitive ever reaches a model
        if req.model_bound and (p3_touched or complaint):
            return PolicyDecision(
                "DENY", "pii.never_to_model", "P3 data and complaints never reach a model"
            )

        # 3. complaints: route only, humans on the committee only
        if complaint:
            if p.is_agent:
                return PolicyDecision(
                    "DENY",
                    "complaint.route_only",
                    "agents never read or decide complaints",
                    security=True,
                )
            if req.action in ("raise_complaint", "complaint.raise") and p.is_human:
                pass  # an employee may file one; falls through to the role matrix
            elif not (p.is_human and p.has_role("icc")):
                return PolicyDecision(
                    "DENY", "complaint.route_only", "only the Internal Committee sees complaints"
                )

        # 4. reserved decisions: always a named human, no exceptions, no auto-approval
        entry = self.registry.match(req.action)
        if entry is not None:
            if p.is_agent and p.has_scope(RESERVED_EXECUTE_SCOPE):
                self._security_event(
                    conn, req, "forged_scope", f"agent token carried {RESERVED_EXECUTE_SCOPE}"
                )
                return PolicyDecision(
                    "DENY",
                    "reserved.layer2.scope",
                    "agent tokens never carry reserved:execute",
                    security=True,
                )
            if req.approval_ref is not None:
                ok, why = self._approval_matches(conn, req, entry)
                if ok:
                    return PolicyDecision(
                        "ALLOW",
                        "reserved.approved",
                        why,
                        decision_id=entry.id,
                        step_up=entry.step_up_auth,
                    )
                return PolicyDecision(
                    "DENY", "reserved.approval_mismatch", why, decision_id=entry.id, security=True
                )
            return self._require_human(entry)

        # 5. agents
        if p.is_agent:
            if p3_touched:
                return PolicyDecision("DENY", "agent.p3_never", "agents never read P3 fields")
            never = AGENT_NEVER_ACTIONS.get(req.action)
            if never:
                return PolicyDecision(
                    "DENY", f"agent.never.{never}", f"agents may never {never}", security=True
                )
            if (
                req.action.startswith("read:audit")
                and req.subject_user_id
                and req.subject_user_id != p.acting_for
            ):
                return PolicyDecision(
                    "DENY",
                    "agent.never.view_audit_of_others",
                    "agents may not read another person's audit",
                )
            if req.required_scope and not p.has_scope(req.required_scope):
                return PolicyDecision(
                    "DENY", "scope.missing", f"agent lacks scope {req.required_scope}"
                )
            if p.acting_for and req.subject_emp_id:
                human_view = Principal(
                    user_id=p.acting_for,
                    kind="human",
                    roles=p.acting_for_roles,
                    emp_id=p.acting_for_emp_id,
                )
                inner = self._human_read_scope(conn, human_view, req)
                if inner is not None and inner.decision == "DENY":
                    inner.rule = "acting_for.exceeds"
                    inner.reason = "an agent never exceeds the person it acts for: " + inner.reason
                    return inner
            return PolicyDecision(
                "ALLOW", "agent.allowed", "within declared scopes; P2 data is tokenised"
            )

        # 6. the system itself (timers, HRIS events): audited, never approves anything
        if p.is_system:
            return PolicyDecision("ALLOW", "system", "system action, audited")

        # 7. humans: the role matrix
        return self._human(conn, req)

    def _require_human(self, entry: ReservedEntry) -> PolicyDecision:
        return PolicyDecision(
            "REQUIRE_HUMAN",
            "reserved",
            f"'{entry.title}' is a reserved decision",
            decision_id=entry.id,
            approver_chain=list(entry.chain),
            mode=entry.mode,
            by_policy_owner=entry.by_policy_owner,
            step_up=entry.step_up_auth,
            evidence_required=list(entry.evidence_required),
            sla=dict(entry.sla),
        )

    def _approval_matches(
        self, conn: psycopg.Connection[Any], req: PolicyRequest, entry: ReservedEntry
    ) -> tuple[bool, str]:
        assert req.approval_ref is not None
        task_id, approval_id = req.approval_ref
        row = conn.execute(
            """select t.task_id, t.status, t.action, t.decision_id, t.approvals_done, t.approvals_needed,
                      a.approver_user_id, a.decision as a_decision, a.step_up_verified, u.kind
                 from human_task t join approval a on a.task_id = t.task_id and a.approval_id = %s
                 join user_account u on u.user_id = a.approver_user_id
                where t.task_id = %s""",
            (approval_id, task_id),
        ).fetchone()
        if row is None:
            return False, "no such approval for task"
        if row["status"] != "approved" or row["a_decision"] != "approved":
            return False, "task is not approved"
        if row["kind"] != "human":
            return False, "approver is not a human account"
        if row["action"] != req.action and row["decision_id"] != entry.id:
            return False, "approval is for a different action"
        if entry.step_up_auth and not row["step_up_verified"]:
            return False, "step-up authentication missing"
        if row["approvals_done"] < row["approvals_needed"]:
            return False, "not enough approvals"
        done = conn.execute(
            "select 1 from reserved_action where task_id = %s and action = %s",
            (task_id, req.action),
        ).fetchone()
        if done:
            return False, "this approval was already used for this action"
        return True, f"approved by {row['approver_user_id']} on task {task_id}"

    # ---- humans -------------------------------------------------------------------------
    def _human(self, conn: psycopg.Connection[Any], req: PolicyRequest) -> PolicyDecision:
        p = req.principal
        eff = self.governance.union(p.roles)
        if req.action in eff.never:
            return PolicyDecision("DENY", "role.never", f"{req.action} is forbidden for {p.roles}")
        if req.action in ("task.decide", "task.resolve", "task.delegate"):
            # Which human may act is enforced by the task service (named approver, separation of
            # duties, step-up) and by the database triggers; here we only establish it is a human.
            return PolicyDecision(
                "ALLOW", "task.human", "a human may act on a task they are named on"
            )
        if req.action in ("workflow.start", "event.emit"):
            if self._own_subject(p, req) or not (req.subject_emp_id or req.subject_user_id):
                return PolicyDecision(
                    "ALLOW", "workflow.own", "a person may start a flow on their own record"
                )
            if eff.scopes.get("all"):
                return PolicyDecision(
                    "ALLOW", "workflow.all", f"{list(p.roles)} may start flows for anyone"
                )
            if eff.scopes.get("reports") and self._manages(conn, p, req.subject_emp_id):
                return PolicyDecision(
                    "ALLOW", "workflow.reports", "manager may start a flow for a direct report"
                )
            return PolicyDecision("DENY", "workflow.scope", "not your record, not your report")
        if req.action.startswith("read:") or not req.is_write and req.resource_type:
            scoped = self._human_read_scope(conn, p, req)
            if scoped is not None:
                return scoped
        if req.action in eff.actions:
            return self._with_bulk_flag(
                conn, req, PolicyDecision("ALLOW", "role.action", f"{req.action} granted by role")
            )
        if req.action.startswith("read:"):
            # reads of non-people resources (runs, tasks, notifications, policies): own, all or reports
            if self._own_subject(p, req) or not (req.subject_emp_id or req.subject_user_id):
                return self._with_bulk_flag(
                    conn, req, PolicyDecision("ALLOW", "read.own", "own or unscoped read")
                )
            if eff.scopes.get("all"):
                return self._with_bulk_flag(
                    conn, req, PolicyDecision("ALLOW", "read.all", f"{list(p.roles)} may read all")
                )
            if eff.scopes.get("reports") and self._manages(conn, p, req.subject_emp_id):
                return PolicyDecision("ALLOW", "read.reports", "direct report")
            return PolicyDecision("DENY", "read.scope", "not your record, not your report")
        if (
            req.is_write
            and self._own_subject(p, req)
            and req.action
            in (
                "request_leave",
                "resign",
                "raise_dsar",
                "raise_complaint",
                "complaint.raise",
                "request_correction",
                "docs.upload",
                "chat",
                "inbox.update",
            )
        ):
            return PolicyDecision(
                "ALLOW", "role.own_write", "an employee may act on their own record"
            )
        if req.is_write and eff.scopes.get("all") and req.resource_type:
            if req.action in EXPLICIT_GRANT_ACTIONS:
                return PolicyDecision(
                    "DENY",
                    "role.explicit_grant",
                    f"{req.action} needs an explicit grant in governance.yaml; "
                    f"{list(p.roles)} have none",
                )
            return PolicyDecision(
                "ALLOW", "role.all_write", f"{p.roles} may write {req.resource_type}"
            )
        return PolicyDecision(
            "DENY", "role.action_not_allowed", f"{req.action} is not granted to {list(p.roles)}"
        )

    def _own_subject(self, p: Principal, req: PolicyRequest) -> bool:
        if req.subject_user_id and req.subject_user_id == p.user_id:
            return True
        return bool(req.subject_emp_id) and req.subject_emp_id == p.emp_id

    def _hiring_manager_of(
        self, conn: psycopg.Connection[Any], p: Principal, resource_id: str
    ) -> bool:
        """The hiring manager named on a requisition sees its applications (by requisition id or
        by candidate id), as the row-level policy on `candidate` already allows."""
        if not p.emp_id or not resource_id:
            return False
        row = conn.execute(
            """select 1 from requisition r
                where r.hiring_manager_emp_id = %s
                  and (r.req_id = %s
                       or exists (select 1 from candidate c where c.cand_id = %s and c.req_id = r.req_id))""",
            (p.emp_id, resource_id, resource_id),
        ).fetchone()
        return row is not None

    def _manages(self, conn: psycopg.Connection[Any], p: Principal, emp_id: str) -> bool:
        if not p.emp_id or not emp_id:
            return False
        row = conn.execute(
            "select 1 from employment where emp_id = %s and valid_to is null and manager_emp_id = %s",
            (emp_id, p.emp_id),
        ).fetchone()
        return row is not None

    def _human_read_scope(
        self, conn: psycopg.Connection[Any], p: Principal, req: PolicyRequest
    ) -> PolicyDecision | None:
        """Own / reports / all / tasks-only scoping for reads of people data. None = not a people read."""
        if req.resource_type not in (
            "person",
            "employment",
            "leave_ledger",
            "asset",
            "audit",
            "dsar_request",
            "candidate",
            "vault.complaint",
            "complaint",
        ):
            return None
        eff = self.governance.union(p.roles)
        p3_fields = [f for f in req.fields if self.governance.field_class(f) == "P3"]
        if req.resource_type in ("vault.complaint", "complaint"):
            return PolicyDecision("ALLOW", "complaint.icc", "Internal Committee member")
        if req.resource_type == "candidate":
            if eff.scopes.get("candidates") or eff.scopes.get("all"):
                if p3_fields:
                    return PolicyDecision(
                        "DENY", "candidate.p3", "protected attributes and salary are hidden"
                    )
                return self._with_bulk_flag(
                    conn, req, PolicyDecision("ALLOW", "role.candidates", "recruiter scope")
                )
            if self._hiring_manager_of(conn, p, req.resource_id):
                if p3_fields:
                    return PolicyDecision(
                        "DENY", "candidate.p3", "protected attributes and salary are hidden"
                    )
                return self._with_bulk_flag(
                    conn,
                    req,
                    PolicyDecision(
                        "ALLOW", "role.hiring_manager", "hiring manager of this requisition"
                    ),
                )
            return PolicyDecision("DENY", "role.scope", "no candidate scope")
        if req.resource_type == "audit":
            if eff.scopes.get("all") or "view_all_audit" in eff.actions:
                return self._with_bulk_flag(
                    conn, req, PolicyDecision("ALLOW", "audit.all", "may view all audit")
                )
            if self._own_subject(p, req) or not req.subject_user_id and not req.subject_emp_id:
                return PolicyDecision("ALLOW", "audit.own", "own audit trail")
            return PolicyDecision("DENY", "audit.scope", "only your own audit trail")
        # people rows
        if self._own_subject(p, req) and req.subject_emp_id or self._own_subject(p, req):
            if p3_fields and not (
                req.purpose in ("dsar_export", "self_view_masked") or req.context.get("masked")
            ):
                for f in p3_fields:
                    if not self.governance.reveal_allowed(f, p.roles, req.step_id):
                        return PolicyDecision(
                            "ALLOW",
                            "own.masked",
                            "own P3 shown masked; DSAR export gives the clear copy",
                            flags=["mask_p3"],
                        )
            return PolicyDecision("ALLOW", "own", "own record")
        if eff.scopes.get("all"):
            if p3_fields:
                denied = [
                    f
                    for f in p3_fields
                    if not self.governance.reveal_allowed(f, p.roles, req.step_id)
                ]
                if denied:
                    return PolicyDecision(
                        "ALLOW", "all.masked", f"P3 shown masked: {denied}", flags=["mask_p3"]
                    )
                if not req.purpose:
                    return PolicyDecision(
                        "DENY",
                        "reveal.purpose_required",
                        "revealing a P3 field needs a stated purpose",
                    )
                return self._with_bulk_flag(
                    conn,
                    req,
                    PolicyDecision(
                        "ALLOW", "reveal", f"P3 revealed for {req.purpose}", flags=["reveal_logged"]
                    ),
                )
            return self._with_bulk_flag(
                conn, req, PolicyDecision("ALLOW", "all", f"{list(p.roles)} may read all")
            )
        if (
            eff.scopes.get("reports")
            and req.subject_emp_id
            and self._manages(conn, p, req.subject_emp_id)
        ):
            if p3_fields:
                return PolicyDecision(
                    "DENY", "reports.p3_none", "managers never see P3 fields of their reports"
                )
            return PolicyDecision("ALLOW", "reports", "direct report")
        if eff.scopes.get("tasks_only"):
            if req.context.get("task_id") and not p3_fields:
                return PolicyDecision("ALLOW", "tasks_only", "task fields only")
            if (
                p3_fields
                and req.fields
                and all(self.governance.reveal_allowed(f, p.roles, req.step_id) for f in p3_fields)
                and req.purpose
            ):
                return PolicyDecision(
                    "ALLOW", "reveal", f"P3 revealed for {req.purpose}", flags=["reveal_logged"]
                )
            return PolicyDecision(
                "DENY", "tasks_only", "this role sees people data only inside its tasks"
            )
        return PolicyDecision("DENY", "scope", "not your record, not your report")

    def _with_bulk_flag(
        self, conn: psycopg.Connection[Any], req: PolicyRequest, decision: PolicyDecision
    ) -> PolicyDecision:
        if req.row_count > self.governance.bulk_row_limit:
            decision.flags.append("bulk_read_alert")
            conn.execute(
                "insert into alert(kind, severity, user_id, details) values ('bulk_read', 'medium', %s, %s)",
                (
                    req.principal.user_id,
                    json.dumps(
                        {
                            "resource": req.resource_type,
                            "rows": req.row_count,
                            "purpose": req.purpose,
                        }
                    ),
                ),
            )
        return decision

    # ---- records -------------------------------------------------------------------------
    def _security_event(
        self, conn: psycopg.Connection[Any], req: PolicyRequest, kind: str, detail: str
    ) -> None:
        conn.execute(
            "insert into security_event(kind, severity, principal, run_id, details) values (%s, 'high', %s, %s, %s)",
            (
                kind,
                req.principal.user_id,
                req.run_id or None,
                json.dumps({"detail": detail, "action": req.action}),
            ),
        )

    def _record(self, conn: psycopg.Connection[Any], req: PolicyRequest, d: PolicyDecision) -> None:
        conn.execute(
            "insert into rule_evaluation(rule_id, semver, inputs, outputs, run_id, step_run_id) values ('pdp', %s, %s, %s, %s, %s)",
            (
                f"registry.v{self.registry.version}",
                json.dumps(req.summary(), default=str),
                json.dumps(d.as_dict(), default=str),
                req.run_id or None,
                req.step_run_id,
            ),
        )
        seq, _ = append(
            conn,
            AuditEvent(
                actor_type=req.principal.kind,
                actor_id=req.principal.user_id,
                acting_for=req.principal.acting_for,
                action=f"pdp:{req.action}",
                decision=d.decision,
                run_id=req.run_id,
                step_run_id=req.step_run_id,
                subject_type=req.resource_type,
                subject_id=req.resource_id or req.subject_emp_id or req.subject_user_id,
                output_summary={
                    "rule": d.rule,
                    "reason": d.reason,
                    "flags": d.flags,
                    "is_write": req.is_write,
                    "fields": list(req.fields),
                    "row_count": req.row_count,
                    "purpose": req.purpose,
                },
                policy_versions=d.policy_versions,
                security=d.security,
            ),
        )
        d.audit_seq = seq
        if "reveal_logged" in d.flags:
            for f in req.fields:
                if self.governance.field_class(f) == "P3":
                    conn.execute(
                        "insert into field_reveal_log(user_id, person_id, field, purpose, run_id) values (%s,%s,%s,%s,%s)",
                        (
                            req.principal.user_id,
                            req.resource_id or req.subject_emp_id,
                            f,
                            req.purpose or req.step_id,
                            req.run_id or None,
                        ),
                    )
