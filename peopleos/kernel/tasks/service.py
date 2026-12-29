"""Human tasks.

A task is created when the PDP says REQUIRE_HUMAN, when an agent is unsure, when a connector keeps
failing, when a conflict or a security signal appears, or when a budget is exceeded. Only a human
account can decide one. Reserved decisions need a fresh step-up token. Requester, subject and
approver are distinct. Reminders and escalations change who is asked, never what is decided:
there is no code path in this module that approves anything by itself.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import psycopg

from peopleos.company.loader import CompanyConfig
from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.clock import Clock, default_clock, parse_duration
from peopleos.kernel.errors import KernelError, PolicyDenied
from peopleos.kernel.identity.auth import AuthError, consume_step_up
from peopleos.kernel.notify import notify, preferred_channels
from peopleos.kernel.pdp.pdp import PolicyDecision
from peopleos.kernel.principal import Principal
from peopleos.kernel.tasks.approvers import Approver, ApproverResolver, NoApprover

Listener = Callable[[psycopg.Connection[Any], dict[str, Any]], None]


class TaskError(KernelError):
    pass


def _json(value: Any) -> str:
    return json.dumps(value, default=str)


class HumanTaskService:
    def __init__(
        self,
        company: CompanyConfig,
        clock: Clock | None = None,
        resolver: ApproverResolver | None = None,
    ) -> None:
        self.company = company
        self.clock = clock or default_clock()
        self.resolver = resolver or ApproverResolver(company)
        self.listeners: list[Listener] = []

    # ---- creation -----------------------------------------------------------------------
    def create(
        self,
        conn: psycopg.Connection[Any],
        *,
        kind: str,
        title: str,
        action: str = "",
        decision: PolicyDecision | None = None,
        chain_roles: list[str] | None = None,
        assignee_user_ids: list[str] | None = None,
        mode: str | None = None,
        subject_type: str = "",
        subject_id: str = "",
        subject_emp_id: str = "",
        subject_user_id: str = "",
        requester_user_id: str = "",
        context: dict[str, Any] | None = None,
        suggested_action: dict[str, Any] | None = None,
        run_id: str | None = None,
        step_run_id: int | None = None,
        reason_code: str = "",
        sla: dict[str, Any] | None = None,
        step_up_required: bool | None = None,
        created_by: Principal | None = None,
    ) -> dict[str, Any]:
        context = dict(context or {})
        context.setdefault("action", action)
        context["title"] = title
        sla = dict(sla or (decision.sla if decision else {}) or {})
        if decision is not None:
            chain_roles = chain_roles or (
                ["policy_owner"] if decision.by_policy_owner else list(decision.approver_chain)
            )
            mode = mode or decision.mode
            if step_up_required is None:
                step_up_required = decision.step_up
            if decision.evidence_required:
                context["evidence_required"] = decision.evidence_required
        mode = mode or "sequential"
        step_up_required = bool(step_up_required)
        if assignee_user_ids:
            approvers = [
                self._approver_for_user(conn, u, role=f"user:{u}") for u in assignee_user_ids
            ]
        else:
            approvers = self.resolver.resolve(
                conn,
                chain_roles or ["hr_head"],
                subject_emp_id=subject_emp_id,
                subject_user_id=subject_user_id,
                requester_user_id=requester_user_id,
                context=context,
                escalate_to=str(sla.get("escalate_to", "hr_head")),
                subject_type=subject_type,
                subject_id=subject_id,
            )
        if not approvers:
            raise TaskError("a task needs at least one approver")
        task_id = "task_" + secrets.token_hex(6)
        remind = parse_duration(str(sla.get("remind", "PT24H")))
        sla_due = self.clock.after(remind)
        context["step_up_required"] = step_up_required
        context["sla"] = {
            "remind": str(sla.get("remind", "PT24H")),
            "escalate_after": str(sla.get("escalate_after", "PT48H")),
            "escalate_to": str(sla.get("escalate_to", "hr_head")),
            "auto_approve": "never",
            "created_at": self.clock.now().isoformat(),
        }
        first = approvers[0]
        conn.execute(
            """insert into human_task(task_id, run_id, step_run_id, kind, decision_id, action, status, reason_code,
                   assignee_user_id, assignee_name, chain, chain_position, mode, approvals_needed, approvals_done,
                   subject_type, subject_id, subject_user_id, requester_user_id, context, suggested_action, sla_due)
               values (%s,%s,%s,%s,%s,%s,'open',%s,%s,%s,%s,0,%s,%s,0,%s,%s,%s,%s,%s,%s,%s)""",
            (
                task_id,
                run_id,
                step_run_id,
                kind,
                decision.decision_id if decision else None,
                action or None,
                reason_code or (decision.rule if decision else kind),
                first.user_id if mode == "sequential" else None,
                first.name if mode == "sequential" else None,
                _json([a.as_dict() for a in approvers]),
                mode,
                len(approvers),
                subject_type or None,
                subject_id or None,
                subject_user_id or None,
                requester_user_id or None,
                _json(context),
                _json(suggested_action) if suggested_action else None,
                sla_due,
            ),
        )
        recipients = [first] if mode == "sequential" else approvers
        for a in recipients:
            notify(
                conn,
                a.user_id,
                f"Decision needed: {title}",
                f"You are the named {a.role.replace('_', ' ')} for this {kind}. Open the task to review the context bundle.",
                link=f"/inbox/task:{task_id}",
                card={"task_id": task_id, "kind": kind, "action": action},
                channels=preferred_channels(conn, a.user_id),
            )
        append(
            conn,
            AuditEvent(
                actor_type=created_by.kind if created_by else "system",
                actor_id=created_by.user_id if created_by else "system",
                acting_for=created_by.acting_for if created_by else "",
                action="task.created",
                decision="REQUIRE_HUMAN" if kind == "approval" else "INFO",
                run_id=run_id or "",
                step_run_id=step_run_id,
                subject_type=subject_type,
                subject_id=subject_id or subject_emp_id,
                output_summary={
                    "task_id": task_id,
                    "kind": kind,
                    "action": action,
                    "approvers": [a.user_id for a in approvers],
                    "mode": mode,
                    "step_up_required": step_up_required,
                },
            ),
        )
        return self.get(conn, task_id)

    def _approver_for_user(
        self, conn: psycopg.Connection[Any], user_id: str, role: str
    ) -> Approver:
        row = conn.execute(
            """select u.user_id, u.kind, u.emp_id, coalesce(p.first_name || ' ' || p.last_name, u.user_id) as name
                 from user_account u left join person p on p.person_id = u.person_id where u.user_id = %s""",
            (user_id,),
        ).fetchone()
        if row is None or row["kind"] != "human":
            raise TaskError(f"{user_id} is not a human account and cannot be assigned a decision")
        return Approver(role, row["user_id"], row["name"], row["emp_id"] or "")

    # ---- reading ------------------------------------------------------------------------
    def get(self, conn: psycopg.Connection[Any], task_id: str) -> dict[str, Any]:
        row = conn.execute("select * from human_task where task_id = %s", (task_id,)).fetchone()
        if row is None:
            raise TaskError(f"task {task_id} not found")
        return dict(row)

    def _lock_task(self, conn: psycopg.Connection[Any], task_id: str) -> dict[str, Any]:
        """Lock the row for update. Under row-level security a row the caller may read but not act
        on comes back empty from FOR UPDATE: that is a permission problem, not a missing task."""
        task = conn.execute(
            "select * from human_task where task_id = %s for update", (task_id,)
        ).fetchone()
        if task is None:
            visible = conn.execute(
                "select 1 from human_task where task_id = %s", (task_id,)
            ).fetchone()
            if visible:
                raise PolicyDenied("you are not permitted to act on this task")
            raise TaskError("task not found")
        return dict(task)

    def inbox(
        self, conn: psycopg.Connection[Any], principal: Principal, status: str = "open"
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            """select * from human_task
                where status = %s and (
                      assignee_user_id = %s
                   or (mode = 'parallel' and chain @> %s::jsonb)
                   or requester_user_id = %s or subject_user_id = %s)
                order by created_at desc""",
            (
                status,
                principal.user_id,
                _json([{"user_id": principal.user_id}]),
                principal.user_id,
                principal.user_id,
            ),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- deciding -----------------------------------------------------------------------
    def decide(
        self,
        conn: psycopg.Connection[Any],
        task_id: str,
        principal: Principal,
        decision: str,
        reason: str = "",
        step_up_token_id: str | None = None,
        channel: str = "web",
    ) -> dict[str, Any]:
        if decision not in ("approved", "rejected"):
            raise TaskError("decision must be 'approved' or 'rejected'")
        if not principal.is_human:
            conn.execute(
                "insert into security_event(kind, severity, principal, details) values ('non_human_decision_attempt', 'high', %s, %s)",
                (principal.user_id, _json({"task_id": task_id})),
            )
            raise PolicyDenied("only a human can decide a task")
        task = self._lock_task(conn, task_id)
        if task["status"] != "open":
            raise TaskError(f"task is {task['status']}")
        chain = task["chain"] if isinstance(task["chain"], list) else json.loads(task["chain"])
        chain_ids = [c["user_id"] for c in chain]
        if task["mode"] == "sequential":
            if task["assignee_user_id"] != principal.user_id:
                raise PolicyDenied("you are not the named approver for this step")
        else:
            already = {
                r["approver_user_id"]
                for r in conn.execute(
                    "select approver_user_id from approval where task_id = %s", (task_id,)
                ).fetchall()
            }
            if principal.user_id not in chain_ids:
                raise PolicyDenied("you are not in the approver chain")
            if principal.user_id in already:
                raise PolicyDenied("you have already recorded a decision on this task")
        if not task["sod_exempt"] and principal.user_id in (
            task["requester_user_id"],
            task["subject_user_id"],
        ):
            raise PolicyDenied("requester, subject and approver must be distinct people")
        ctx = task["context"] if isinstance(task["context"], dict) else json.loads(task["context"])
        step_up_verified = False
        if ctx.get("step_up_required"):
            if not step_up_token_id:
                raise AuthError("this reserved decision needs re-authentication (step-up token)")
            consume_step_up(conn, step_up_token_id, principal.user_id, task_id)
            step_up_verified = True
        row = conn.execute(
            """insert into approval(task_id, approver_user_id, decision, reason, step_up_verified, step_up_token_id, channel)
               values (%s,%s,%s,%s,%s,%s,%s) returning approval_id""",
            (
                task_id,
                principal.user_id,
                decision,
                reason,
                step_up_verified,
                step_up_token_id,
                channel,
            ),
        ).fetchone()
        assert row is not None
        approval_id = int(row["approval_id"])
        if decision == "rejected":
            conn.execute(
                """update human_task set status = 'rejected', decided_by_user_id = %s, decided_at = now(), decision = 'rejected',
                          reason = %s, step_up_verified = %s, updated_at = now() where task_id = %s""",
                (principal.user_id, reason, step_up_verified, task_id),
            )
        else:
            done = int(task["approvals_done"]) + 1
            if done >= int(task["approvals_needed"]):
                conn.execute(
                    """update human_task set status = 'approved', approvals_done = %s, decided_by_user_id = %s, decided_at = now(),
                              decision = 'approved', reason = %s, step_up_verified = %s, updated_at = now() where task_id = %s""",
                    (done, principal.user_id, reason, step_up_verified, task_id),
                )
            else:
                nxt = None
                if task["mode"] == "sequential":
                    approved = self._approved_by(conn, task_id)
                    nxt = self._next_in_chain(chain, done, approved)
                    if nxt is None:
                        # every name left in the chain has already approved (an escalation can
                        # repeat a person): the remaining approval goes up the reporting line
                        target = self._escalation_target(
                            conn, task, ctx.get("sla", {}), exclude=approved
                        )
                        if target is not None:
                            nxt = {**target.as_dict(), "escalated": True}
                            chain.append(nxt)
                conn.execute(
                    """update human_task set approvals_done = %s, chain_position = %s, assignee_user_id = %s, assignee_name = %s,
                              chain = %s, sla_due = %s, updated_at = now() where task_id = %s""",
                    (
                        done,
                        done,
                        nxt["user_id"] if nxt else task["assignee_user_id"],
                        nxt["name"] if nxt else task["assignee_name"],
                        _json(chain),
                        self.clock.after(parse_duration(ctx.get("sla", {}).get("remind", "PT24H"))),
                        task_id,
                    ),
                )
                if nxt:
                    notify(
                        conn,
                        nxt["user_id"],
                        f"Decision needed: {ctx.get('title', task['kind'])}",
                        "The previous approver has approved. You are next in the chain.",
                        link=f"/inbox/task:{task_id}",
                        channels=preferred_channels(conn, nxt["user_id"]),
                    )
        append(
            conn,
            AuditEvent(
                actor_type="human",
                actor_id=principal.user_id,
                action="task.decided",
                decision=decision.upper(),
                run_id=task["run_id"] or "",
                step_run_id=task["step_run_id"],
                subject_type=task["subject_type"] or "",
                subject_id=task["subject_id"] or "",
                output_summary={
                    "task_id": task_id,
                    "approval_id": approval_id,
                    "step_up_verified": step_up_verified,
                    "channel": channel,
                    "reason": reason[:500],
                },
            ),
        )
        for rid in (task["requester_user_id"], task["subject_user_id"]):
            if rid and rid != principal.user_id:
                notify(
                    conn,
                    rid,
                    f"Update: {ctx.get('title', task['kind'])}",
                    f"Decision recorded: {decision}.",
                    link=f"/inbox/task:{task_id}",
                )
        updated = self.get(conn, task_id)
        updated["last_approval_id"] = approval_id
        if updated["status"] in ("approved", "rejected"):
            for listener in self.listeners:
                listener(conn, updated)
        return updated

    def resolve(
        self,
        conn: psycopg.Connection[Any],
        task_id: str,
        principal: Principal,
        outcome: str,
        note: str = "",
    ) -> dict[str, Any]:
        """Close a non-approval task (outage, exception, conflict, security, budget).

        `outcome` is retry | resolved | cancelled. Only humans. Never turns into an approval."""
        if not principal.is_human:
            raise PolicyDenied("only a human can resolve a task")
        if outcome not in ("retry", "resolved", "cancelled"):
            raise TaskError("outcome must be retry, resolved or cancelled")
        task = self._lock_task(conn, task_id)
        if task["status"] != "open":
            raise TaskError("task not open")
        if task["kind"] == "approval":
            raise TaskError("approval tasks are decided, not resolved")
        chain = task["chain"] if isinstance(task["chain"], list) else json.loads(task["chain"])
        allowed = {c["user_id"] for c in chain} | {task["assignee_user_id"]}
        if principal.user_id not in allowed and not principal.has_role("hr_head"):
            raise PolicyDenied("not assigned to you")
        status = "resolved" if outcome in ("retry", "resolved") else "cancelled"
        conn.execute(
            "update human_task set status = %s, decided_by_user_id = %s, decided_at = now(), decision = %s, reason = %s, updated_at = now() where task_id = %s",
            (status, principal.user_id, outcome, note, task_id),
        )
        append(
            conn,
            AuditEvent(
                actor_type="human",
                actor_id=principal.user_id,
                action="task.resolved",
                decision=outcome.upper(),
                run_id=task["run_id"] or "",
                step_run_id=task["step_run_id"],
                subject_type=task["subject_type"] or "",
                subject_id=task["subject_id"] or "",
                output_summary={"task_id": task_id, "note": note[:500]},
            ),
        )
        updated = self.get(conn, task_id)
        updated["outcome"] = outcome
        for listener in self.listeners:
            listener(conn, updated)
        return updated

    def delegate(
        self,
        conn: psycopg.Connection[Any],
        task_id: str,
        principal: Principal,
        to_user_id: str,
        note: str = "",
    ) -> dict[str, Any]:
        if not principal.is_human:
            raise PolicyDenied("agents cannot delegate")
        task = self._lock_task(conn, task_id)
        if task["status"] != "open":
            raise TaskError("task not open")
        if task["assignee_user_id"] != principal.user_id:
            raise PolicyDenied("only the current assignee can delegate")
        target = conn.execute(
            "select kind, emp_id from user_account where user_id = %s and active", (to_user_id,)
        ).fetchone()
        if target is None or target["kind"] != "human":
            raise PolicyDenied("delegation to an agent or unknown account is impossible")
        if to_user_id in (task["requester_user_id"], task["subject_user_id"]):
            raise PolicyDenied("cannot delegate to the requester or the subject")
        conn.execute(
            "insert into delegation(from_user_id, to_user_id, from_date, to_date, reason) values (%s,%s,current_date,current_date + 30,%s)",
            (principal.user_id, to_user_id, f"task:{task_id} {note}".strip()),
        )
        new_approver = self._approver_for_user(conn, to_user_id, role="delegate")
        chain = task["chain"] if isinstance(task["chain"], list) else json.loads(task["chain"])
        pos = int(task["chain_position"])
        if pos < len(chain):
            chain[pos] = {**new_approver.as_dict(), "delegated_from": principal.user_id}
        conn.execute(
            "update human_task set assignee_user_id = %s, assignee_name = %s, chain = %s, updated_at = now() where task_id = %s",
            (new_approver.user_id, new_approver.name, _json(chain), task_id),
        )
        notify(
            conn,
            to_user_id,
            "Task delegated to you",
            note or "A decision was delegated to you.",
            link=f"/inbox/task:{task_id}",
        )
        append(
            conn,
            AuditEvent(
                actor_type="human",
                actor_id=principal.user_id,
                action="task.delegated",
                decision="INFO",
                run_id=task["run_id"] or "",
                subject_type=task["subject_type"] or "",
                subject_id=task["subject_id"] or "",
                output_summary={"task_id": task_id, "to": to_user_id},
            ),
        )
        return self.get(conn, task_id)

    # ---- distinct people -------------------------------------------------------------------
    @staticmethod
    def _approved_by(conn: psycopg.Connection[Any], task_id: str) -> set[str]:
        """Everyone who has recorded an approval on the task (the two-person rule's memory)."""
        return {
            str(r["approver_user_id"])
            for r in conn.execute(
                "select approver_user_id from approval where task_id = %s and decision = 'approved'",
                (task_id,),
            ).fetchall()
        }

    @staticmethod
    def _next_in_chain(
        chain: list[dict[str, Any]], done: int, approved: set[str]
    ) -> dict[str, Any] | None:
        """The next approver after `done` approvals: the first person in the chain, from the
        current position round to the start, who has not approved yet. Nobody approves twice."""
        for entry in chain[done:] + chain[:done]:
            if entry["user_id"] not in approved:
                return entry
        return None

    def _escalation_target(
        self,
        conn: psycopg.Connection[Any],
        task: dict[str, Any],
        sla: dict[str, Any],
        *,
        exclude: set[str],
    ) -> Approver | None:
        """The named human an overdue task goes to: the configured escalation role, walking up
        that person's reporting line while the candidate is the approver who did not respond,
        has already approved this task, or is its requester or subject. None when no distinct
        human exists within four hops; the task then stays where it is and is reminded, never
        approved."""
        role = str(sla.get("escalate_to", "hr_head"))
        # the person who did not respond is not an escalation target either
        blocked = set(exclude) | {str(task["assignee_user_id"] or "")}
        if not task.get("sod_exempt"):
            blocked |= {
                str(x) for x in (task.get("requester_user_id"), task.get("subject_user_id")) if x
            }
        try:
            target: Approver | None = self.resolver.resolve(
                conn,
                [role],
                subject_emp_id="",
                subject_user_id=task["subject_user_id"] or "",
                requester_user_id=task["requester_user_id"] or "",
            )[0]
        except NoApprover:
            return None
        hops = 0
        while target is not None and target.user_id in blocked and hops < 4:
            up = self.resolver.manager_of(conn, target.emp_id)
            target = Approver(role, up.user_id, up.name, up.emp_id) if up else None
            hops += 1
        if target is None or target.user_id in blocked:
            return None
        return target

    # ---- reminders and escalation (never approve) ------------------------------------------
    def sweep(self, conn: psycopg.Connection[Any], now: datetime | None = None) -> dict[str, int]:
        now = now or self.clock.now()
        reminded = escalated = 0
        rows = conn.execute(
            "select * from human_task where status = 'open' and sla_due is not null and sla_due <= %s for update skip locked",
            (now,),
        ).fetchall()
        for task in rows:
            ctx = (
                task["context"]
                if isinstance(task["context"], dict)
                else json.loads(task["context"])
            )
            sla = ctx.get("sla", {})
            created = datetime.fromisoformat(sla.get("created_at", task["created_at"].isoformat()))
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            escalate_after = parse_duration(sla.get("escalate_after", "PT48H"))
            overdue = (now - created) >= self.clock.scaled(escalate_after)
            target: Approver | None = None
            if overdue and not ctx.get("escalated"):
                # never to someone who already approved this task (two-person rule)
                target = self._escalation_target(
                    conn, task, sla, exclude=self._approved_by(conn, task["task_id"])
                )
                if target is None:
                    ctx["escalation_skipped"] = {
                        "at": now.isoformat(),
                        "reason": "no distinct human beyond the current chain; reminded instead",
                    }
            if target is not None:
                chain = (
                    task["chain"] if isinstance(task["chain"], list) else json.loads(task["chain"])
                )
                chain.append({**target.as_dict(), "escalated": True})
                ctx["escalated"] = {"to": target.user_id, "at": now.isoformat()}
                conn.execute(
                    """update human_task set status = 'open', assignee_user_id = %s, assignee_name = %s, chain = %s, context = %s,
                              reminders_sent = reminders_sent + 1, sla_due = %s, updated_at = now() where task_id = %s""",
                    (
                        target.user_id,
                        target.name,
                        _json(chain),
                        _json(ctx),
                        self.clock.after(parse_duration(sla.get("remind", "PT24H"))),
                        task["task_id"],
                    ),
                )
                notify(
                    conn,
                    target.user_id,
                    f"Escalated: {ctx.get('title', task['kind'])}",
                    "The named approver did not respond in time. The decision is now with you. Nothing has been approved automatically.",
                    link=f"/inbox/task:{task['task_id']}",
                    channels=preferred_channels(conn, target.user_id),
                )
                append(
                    conn,
                    AuditEvent(
                        actor_type="system",
                        actor_id="task-sweeper",
                        action="task.escalated",
                        decision="INFO",
                        run_id=task["run_id"] or "",
                        subject_type=task["subject_type"] or "",
                        subject_id=task["subject_id"] or "",
                        output_summary={"task_id": task["task_id"], "to": target.user_id},
                    ),
                )
                escalated += 1
            else:
                conn.execute(
                    "update human_task set reminders_sent = reminders_sent + 1, sla_due = %s, context = %s, updated_at = now() where task_id = %s",
                    (
                        self.clock.after(parse_duration(sla.get("remind", "PT24H"))),
                        _json(ctx),
                        task["task_id"],
                    ),
                )
                if task["assignee_user_id"]:
                    notify(
                        conn,
                        task["assignee_user_id"],
                        f"Reminder: {ctx.get('title', task['kind'])}",
                        "This decision is still waiting for you.",
                        link=f"/inbox/task:{task['task_id']}",
                        channels=preferred_channels(conn, task["assignee_user_id"]),
                    )
                reminded += 1
        return {"reminded": reminded, "escalated": escalated}
