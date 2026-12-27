"""The workflow engine.

Durable, Postgres-only. A run is a `workflow_run` row; each step is a `step_run` row with a unique
idempotency key, claimed with `FOR UPDATE SKIP LOCKED`. Every step passes the kill switch and the
Policy Decision Point before it does anything. REQUIRE_HUMAN opens a task and parks the step;
DENY fails the run and opens a security task; ALLOW dispatches. Failures retry with backoff and
then open an outage task for the connector owner. Nothing in this module can approve a reserved
decision: it only re-checks the human's approval and records the reserved action (Layer 3 trigger
validates it again inside the database).
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

import psycopg
from psycopg.types.json import Jsonb

from peopleos.company.loader import CompanyConfig
from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.clock import Clock, default_clock, parse_duration
from peopleos.kernel.connectors.base import ConnectorError, ConnectorRegistry
from peopleos.kernel.controls import KillSwitch
from peopleos.kernel.db import Database, DbContext, set_db_context
from peopleos.kernel.engine.skills import SkillContext, SkillError, SkillRuntime
from peopleos.kernel.engine.templating import render, truthy
from peopleos.kernel.errors import ConfigError, KillSwitchActive, PolicyDenied
from peopleos.kernel.identity.auth import mint_agent_principal
from peopleos.kernel.logging import get_logger
from peopleos.kernel.pdp.pdp import PolicyDecision, PolicyDecisionPoint, PolicyRequest
from peopleos.kernel.principal import Principal
from peopleos.kernel.registry.loader import Registry
from peopleos.kernel.registry.models import AgentDef, StepDef, WorkflowDef
from peopleos.kernel.rules.engine import RuleEngine
from peopleos.kernel.tasks.service import HumanTaskService

log = get_logger(__name__)

STALE_CLAIM = timedelta(minutes=10)
OWNER_ROLE_HOLDER = {
    "it_owner": "it_head",
    "admin_owner": "admin_head",
    "finance_owner": "finance_controller",
    "hr_ops": "hr_bp",
    "hr_head": "hr_head",
    "compliance": "compliance_lead",
}
ACTIVE_STATES = ("queued", "claimed", "waiting", "human", "paused")


def _iso(value: Any) -> Any:
    """Dates and datetimes as ISO strings so step outputs are JSON-able."""
    return value.isoformat() if hasattr(value, "isoformat") else value


@dataclass
class AgentResult:
    output: dict[str, Any]
    confidence: float
    tier: str = ""
    model: str = ""
    provider: str = ""
    cost_inr: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    payload_log_id: int | None = None
    reasoning: str = ""


class AgentRunner(Protocol):
    def run(
        self,
        conn: psycopg.Connection[Any],
        *,
        agent: AgentDef,
        step: StepDef,
        names: dict[str, Any],
        principal: Principal,
        run_id: str,
        step_run_id: int,
    ) -> AgentResult: ...


class RulesOnlyAgentRunner:
    """No model gateway: every agent step is routed to a human (or its fallback rule)."""

    def run(self, conn: psycopg.Connection[Any], **kw: Any) -> AgentResult:
        return AgentResult(
            output={}, confidence=0.0, model="rules-only", reasoning="no model configured"
        )


@dataclass
class RunStatus:
    run_id: str
    state: str
    steps: list[dict[str, Any]] = field(default_factory=list)
    open_tasks: list[dict[str, Any]] = field(default_factory=list)
    cost_inr: float = 0.0
    human_touch: bool = False
    back_office_touch: bool = False

    def step(self, step_id: str) -> dict[str, Any] | None:
        return next((s for s in self.steps if s["step_id"] == step_id), None)


class Engine:
    def __init__(
        self,
        db: Database,
        registry: Registry,
        pdp: PolicyDecisionPoint,
        tasks: HumanTaskService,
        rules: RuleEngine,
        company: CompanyConfig,
        connectors: ConnectorRegistry | None = None,
        kill_switch: KillSwitch | None = None,
        clock: Clock | None = None,
        agent_runner: AgentRunner | None = None,
        worker_id: str = "worker-1",
    ) -> None:
        self.db = db
        self.registry = registry
        self.pdp = pdp
        self.tasks = tasks
        self.rules = rules
        self.company = company
        self.connectors = connectors or ConnectorRegistry()
        self.kill_switch = kill_switch or pdp.kill_switch
        self.clock = clock or default_clock()
        self.agent_runner: AgentRunner = agent_runner or RulesOnlyAgentRunner()
        self.worker_id = worker_id
        self.skills = SkillRuntime(registry)
        self._last_sweep = 0.0
        self.tasks.listeners.append(self.on_task_decided)

    # =============================== starting ===================================================
    def start_run(
        self,
        conn: psycopg.Connection[Any],
        workflow_id: str,
        *,
        principal: Principal,
        event: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
        subject_type: str = "",
        subject_id: str = "",
        trigger_event_id: str | None = None,
        tag: str | None = None,
        parent_run_id: str | None = None,
    ) -> str:
        wf = self.registry.workflow(workflow_id)
        subject = self._subject(conn, subject_type, subject_id)
        decision = self.pdp.decide(
            conn,
            PolicyRequest(
                principal,
                action="workflow.start",
                resource_type="workflow",
                resource_id=workflow_id,
                is_write=True,
                subject_emp_id=str(subject.get("emp_id", "")),
                subject_user_id=str(subject.get("user_id", "")),
                required_scope="workflow:start" if principal.is_agent else "",
            ),
        )
        if not decision.allowed:
            raise PolicyDenied(f"cannot start {workflow_id}: {decision.reason}")
        run_id = "run_" + secrets.token_hex(6)
        context = {
            "event": event or {},
            "inputs": inputs or {},
            "subject": subject,
            "steps": {},
            "vars": {},
            "run": {
                "id": run_id,
                "workflow": wf.workflow,
                "pack": wf.pack,
                "parent": parent_run_id,
            },
        }
        conn.execute(
            """insert into workflow_run(run_id, workflow_id, workflow_version, pack, subject_type, subject_id, trigger_event_id,
                   state, context, principal, budget_inr, tag)
               values (%s,%s,%s,%s,%s,%s,%s,'running',%s,%s,%s,%s)""",
            (
                run_id,
                wf.workflow,
                wf.version,
                wf.pack,
                subject_type or None,
                subject_id or None,
                trigger_event_id,
                Jsonb(context),
                Jsonb(principal.to_claims()),
                wf.budget_inr,
                tag,
            ),
        )
        append(
            conn,
            AuditEvent(
                actor_type=principal.kind,
                actor_id=principal.user_id,
                acting_for=principal.acting_for,
                action="run.started",
                decision="ALLOW",
                run_id=run_id,
                subject_type=subject_type,
                subject_id=subject_id,
                output_summary={
                    "workflow": wf.workflow,
                    "version": wf.version,
                    "trigger_event_id": trigger_event_id,
                },
            ),
        )
        first = wf.first()
        if first is None:
            self._finish_run(conn, run_id, "completed")
        else:
            self._enqueue(conn, run_id, first, "")
        return run_id

    def _subject(
        self, conn: psycopg.Connection[Any], subject_type: str, subject_id: str
    ) -> dict[str, Any]:
        subject: dict[str, Any] = {"type": subject_type, "id": subject_id}
        if not subject_id:
            return subject
        if subject_type in ("person", "employee"):
            row = conn.execute(
                """select e.emp_id, p.name_token, p.email, p.city, e.title, e.level_key, e.band_key, e.job_family,
                          e.employment_type, e.status, e.join_date, e.org_unit_id, e.manager_emp_id, e.resignation_date,
                          e.last_working_day, u.user_id
                     from employment e join person p on p.person_id = e.person_id
                     left join user_account u on u.emp_id = e.emp_id and u.kind = 'human'
                    where e.emp_id = %s and e.valid_to is null""",
                (subject_id,),
            ).fetchone()
            if row:
                subject.update({k: _iso(v) for k, v in dict(row).items()})
        elif subject_type == "candidate":
            row = conn.execute(
                "select cand_id, name_token, req_id, stage from candidate where cand_id = %s",
                (subject_id,),
            ).fetchone()
            if row:
                subject.update(dict(row))
        return subject

    # =============================== events =====================================================
    def ingest_event(
        self,
        conn: psycopg.Connection[Any],
        event_type: str,
        payload: dict[str, Any],
        event_id: str | None = None,
        principal: Principal | None = None,
    ) -> list[str]:
        """Record an event exactly once, resume steps waiting for it, start triggered workflows."""
        payload = dict(payload)
        if event_id is None:
            digest = hashlib.sha256(
                (event_type + json.dumps(payload, sort_keys=True, default=str)).encode()
            ).hexdigest()[:16]
            event_id = f"evt_{digest}"
        inserted = conn.execute(
            "insert into event_inbox(event_id, event_type, payload) values (%s,%s,%s) on conflict (event_id) do nothing returning event_id",
            (event_id, event_type, Jsonb(payload)),
        ).fetchone()
        if inserted is None:
            conn.execute(
                "update event_inbox set duplicate_count = duplicate_count + 1 where event_id = %s",
                (event_id,),
            )
            return []
        subject_id = str(
            payload.get("subject_id")
            or payload.get("emp_id")
            or payload.get("person_id")
            or payload.get("candidate_id")
            or payload.get("run_id")
            or ""
        )
        keys = [f"{event_type}:{subject_id}", f"{event_type}:*"]
        conn.execute(
            """update step_run set state = 'queued', available_at = now(),
                      output = coalesce(output, '{}'::jsonb) || %s
                where state = 'waiting' and wait_event = any(%s)""",
            (Jsonb({"event": payload, "event_type": event_type}), keys),
        )
        run_ids: list[str] = []
        actor = principal or Principal.system("event-bus")
        for wf in self.registry.triggers_for(event_type):
            trig = wf.trigger
            assert trig is not None
            names = {"event": payload, "now": self.clock.now().isoformat()}
            if not truthy(trig.when, names):
                continue
            sid = str(render(trig.subject_id, names) or "")
            inputs = render(trig.inputs, names)
            starter = (
                actor
                if (trig.acting_as == "requester" and principal is not None)
                else Principal.system("event-bus")
            )
            run_ids.append(
                self.start_run(
                    conn,
                    wf.workflow,
                    principal=starter,
                    event={**payload, "type": event_type, "event_id": event_id},
                    inputs=inputs,
                    subject_type=trig.subject_type,
                    subject_id=sid,
                    trigger_event_id=event_id,
                )
            )
        if run_ids:
            conn.execute(
                "update event_inbox set run_id = %s where event_id = %s",
                (",".join(run_ids), event_id),
            )
        return run_ids

    # =============================== queue ======================================================
    def _enqueue(
        self,
        conn: psycopg.Connection[Any],
        run_id: str,
        step: StepDef,
        branch_id: str,
        available_at: datetime | None = None,
    ) -> int | None:
        idem = f"{run_id}/{branch_id}/{step.id}"
        row = conn.execute(
            """insert into step_run(run_id, step_id, branch_id, step_type, idem_key, state, available_at)
               values (%s,%s,%s,%s,%s,'queued',%s) on conflict (idem_key) do nothing returning step_run_id""",
            (run_id, step.id, branch_id, step.type, idem, available_at or self.clock.now()),
        ).fetchone()
        conn.execute(
            "update workflow_run set state = 'running', updated_at = now() where run_id = %s and state in ('waiting','running')",
            (run_id,),
        )
        return int(row["step_run_id"]) if row else None

    def claim(self, conn: psycopg.Connection[Any], limit: int = 5) -> list[int]:
        rows = conn.execute(
            """with c as (
                   select step_run_id from step_run
                    where state = 'queued' and available_at <= %s
                    order by available_at
                    limit %s for update skip locked)
               update step_run s set state = 'claimed', claimed_by = %s, claimed_at = now()
                 from c where s.step_run_id = c.step_run_id
               returning s.step_run_id""",
            (self.clock.now(), limit, self.worker_id),
        ).fetchall()
        return [int(r["step_run_id"]) for r in rows]

    def tick(self, limit: int = 5) -> int:
        """One worker iteration. Returns the number of steps executed."""
        with self.db.tx(ctx=DbContext.system()) as conn:
            conn.execute(
                "update step_run set state = 'queued', claimed_by = null where state = 'claimed' and claimed_at < now() - %s",
                (STALE_CLAIM,),
            )
            self._fire_timers(conn)
            ids = self.claim(conn, limit)
        for step_run_id in ids:
            try:
                with self.db.tx(ctx=DbContext.system()) as conn:
                    self.execute(conn, step_run_id)
            except Exception as exc:  # noqa: BLE001 - never let one step kill the worker
                log.exception(
                    "step %s crashed outside its own error handling: %s", step_run_id, exc
                )
                with self.db.tx(ctx=DbContext.system()) as conn:
                    message = f"{type(exc).__name__}: {exc}"[:500]
                    row = conn.execute(
                        "update step_run set state = 'failed', error = %s, ended_at = now() where step_run_id = %s and state = 'claimed' returning run_id",
                        (message, step_run_id),
                    ).fetchone()
                    if row:  # the run fails closed instead of staying 'running' forever
                        self._finish_run(
                            conn, row["run_id"], "failed", error=f"step crashed: {message}"
                        )
        if time.monotonic() - self._last_sweep > 30:
            self._last_sweep = time.monotonic()
            with self.db.tx(ctx=DbContext.system()) as conn:
                self.tasks.sweep(conn)
                self.rules.load_overrides(conn)  # an activated rule version reaches the worker
        return len(ids)

    def run_until_idle(self, max_loops: int = 500) -> int:
        total = 0
        for _ in range(max_loops):
            n = self.tick(limit=20)
            total += n
            if n == 0:
                with self.db.tx(ctx=DbContext.system()) as conn:
                    pending = conn.execute(
                        "select count(*) as n from step_run where state = 'queued' and available_at <= %s",
                        (self.clock.now(),),
                    ).fetchone()
                if not pending or pending["n"] == 0:
                    break
        return total

    def run_forever(self, stop: threading.Event | None = None, poll_seconds: float = 0.5) -> None:
        stop = stop or threading.Event()
        log.info("engine %s started", self.worker_id)
        while not stop.is_set():
            try:
                n = self.tick()
            except Exception as exc:  # noqa: BLE001
                log.exception("tick failed: %s", exc)
                n = 0
            if n == 0:
                stop.wait(poll_seconds)

    def _fire_timers(self, conn: psycopg.Connection[Any]) -> None:
        now = self.clock.now()
        conn.execute(
            """update step_run set state = 'queued', available_at = now(),
                      output = coalesce(output, '{}'::jsonb) || '{"timed_out": true}'::jsonb
                where state = 'waiting' and wait_until is not null and wait_until <= %s""",
            (now,),
        )
        due = conn.execute(
            "select step_run_id, run_id, reminders, reminders_sent from step_run where state = 'waiting' and jsonb_array_length(reminders) > reminders_sent"
        ).fetchall()
        for r in due:
            reminders = r["reminders"]
            nxt = reminders[r["reminders_sent"]]
            if datetime.fromisoformat(nxt["at"]) <= now:
                run = conn.execute(
                    "select context from workflow_run where run_id = %s", (r["run_id"],)
                ).fetchone()
                if run:
                    subject_user = (run["context"].get("subject") or {}).get("user_id")
                    if subject_user:
                        from peopleos.kernel.notify import notify

                        notify(
                            conn,
                            subject_user,
                            nxt.get("title", "Reminder"),
                            nxt.get("body", "Something is waiting for you."),
                            link=f"/runs/{r['run_id']}",
                        )
                conn.execute(
                    "update step_run set reminders_sent = reminders_sent + 1 where step_run_id = %s",
                    (r["step_run_id"],),
                )

    # =============================== executing ==================================================
    def _names(self, run: dict[str, Any]) -> dict[str, Any]:
        ctx = dict(run["context"])
        names = {
            "event": ctx.get("event", {}),
            "inputs": ctx.get("inputs", {}),
            "subject": ctx.get("subject", {}),
            "steps": ctx.get("steps", {}),
            "vars": ctx.get("vars", {}),
            "run": ctx.get("run", {"id": run["run_id"]}),
            "now": self.clock.now().date().isoformat(),
        }
        names.update(ctx.get("vars", {}))
        return names

    def _exec_principal(
        self,
        conn: psycopg.Connection[Any],
        run_principal: Principal,
        step: StepDef,
        meta: dict[str, Any] | None,
    ) -> Principal:
        account = ""
        if step.type == "agent" and step.agent:
            account = self.registry.agent(step.agent).account
        elif meta and meta.get("agent_account"):
            account = str(meta["agent_account"])
        if account:
            acting_for = run_principal if run_principal.is_human else None
            return mint_agent_principal(conn, account, acting_for)
        return Principal.system(f"engine:{self.worker_id}")

    def execute(self, conn: psycopg.Connection[Any], step_run_id: int) -> None:  # noqa: C901
        sr = conn.execute(
            "select * from step_run where step_run_id = %s for update", (step_run_id,)
        ).fetchone()
        if sr is None or sr["state"] not in ("claimed", "queued"):
            return
        run = conn.execute(
            "select * from workflow_run where run_id = %s for update", (sr["run_id"],)
        ).fetchone()
        assert run is not None
        if run["state"] in ("completed", "failed", "cancelled"):
            conn.execute(
                "update step_run set state = 'skipped', ended_at = now() where step_run_id = %s",
                (step_run_id,),
            )
            return
        wf = self.registry.workflow(run["workflow_id"])
        step = wf.find(sr["step_id"])
        if step is None:
            raise ConfigError(f"step {sr['step_id']} not in workflow {wf.workflow}")
        names = self._names(run)
        run_principal = Principal.from_claims(run["principal"])
        conn.execute(
            "update step_run set started_at = coalesce(started_at, now()) where step_run_id = %s",
            (step_run_id,),
        )

        # resumed after a human decision or an awaited event?
        prior = dict(sr["output"] or {})
        if step.type == "wait" and ("event" in prior or prior.get("timed_out")):
            self._finish_wait(conn, run, wf, sr, step, prior, names)
            return
        if step.type == "subflow" and "event" in prior:
            child_state = (prior["event"] or {}).get("state")
            output = {"child_run_id": prior.get("child_run_id"), "child_state": child_state}
            if child_state != "completed":
                self._handle_error(
                    conn, run, wf, sr, step, SkillError(f"child run ended {child_state}")
                )
                return
            self._complete_step(conn, run, wf, sr, step, output)
            return
        if prior.get("rejected"):
            self._after_rejection(conn, run, wf, sr, step, prior)
            return
        if prior.get("manual"):
            self._complete_step(
                conn, run, wf, sr, step, prior, human_touch=True, touch_kind="back_office"
            )
            return
        if prior.get("human_confirmed"):
            self._complete_step(
                conn,
                run,
                wf,
                sr,
                step,
                prior,
                human_touch=True,
                touch_kind=str(prior.get("touch_kind", "back_office")),
            )
            return

        # when-guard (a broken expression is a configuration error: never retried, never hangs)
        try:
            applies = truthy(step.when, names)
        except Exception as exc:  # noqa: BLE001 - UnsafeExpression, NameError, TypeError...
            self._handle_error(
                conn, run, wf, sr, step, ConfigError(f"when-guard of {step.id!r}: {exc}")
            )
            return
        if not applies:
            self._complete_step(
                conn, run, wf, sr, step, {"skipped": True, "when": step.when}, state="skipped"
            )
            return

        # skill metadata (for PDP and kill-switch targets)
        meta: dict[str, Any] | None = None
        skill_fn = None
        if step.type == "skill":
            skill_fn, meta = self.skills.resolve(str(step.skill))
        targets: list[tuple[str, str]] = [("pack", wf.pack), ("workflow", wf.workflow)]
        if meta:
            targets.append(("skill", str(meta["name"])))
            if meta.get("connector"):
                targets.append(("connector", str(meta["connector"])))
        if step.type == "agent" and step.agent:
            targets.append(("agent", self.registry.agent(step.agent).account))
        is_write = bool(meta["is_write"]) if meta else step.is_write
        try:
            self.kill_switch.check(conn, targets, is_write=is_write)
        except KillSwitchActive as exc:
            self._pause(conn, run, sr, step, str(exc))
            return

        exec_principal = self._exec_principal(conn, run_principal, step, meta)
        action = step.action or (
            str(meta["action"]) if meta else f"{step.type}:{step.rule or step.agent or step.id}"
        )
        subject = names["subject"]
        approval_ref = None
        if prior.get("approval"):
            approval_ref = (
                str(prior["approval"]["task_id"]),
                int(prior["approval"]["approval_id"]),
            )
        decision = self.pdp.decide(
            conn,
            PolicyRequest(
                exec_principal,
                action=action,
                resource_type=str(subject.get("type", "")),
                resource_id=str(subject.get("id", "")),
                is_write=is_write,
                data_classes=tuple(meta.get("data_classes", []))
                if meta
                else (("P2",) if step.type == "agent" else ()),
                fields=tuple(meta.get("fields", [])) if meta else (),
                model_bound=step.type == "agent",
                run_id=run["run_id"],
                step_run_id=step_run_id,
                step_id=step.id,
                subject_emp_id=str(subject.get("emp_id", "")),
                subject_user_id=str(subject.get("user_id", "")),
                required_scope=str(meta.get("required_scope", "")) if meta else "",
                approval_ref=approval_ref,
                context={"step_type": step.type},
            ),
        )
        conn.execute(
            "update step_run set pdp_decision = %s where step_run_id = %s",
            (Jsonb(decision.as_dict()), step_run_id),
        )
        if decision.decision == "DENY":
            self._deny(conn, run, wf, sr, step, decision)
            return
        if decision.decision == "REQUIRE_HUMAN":
            self._require_human(conn, run, sr, step, decision, names, run_principal, action)
            return

        try:
            with conn.transaction():  # savepoint: a failed step leaves the engine's rows intact
                # ALLOW: record the reserved action first when this is an approved reserved step (Layer 3)
                approval_info = prior.get("approval")
                if approval_info and decision.rule == "reserved.approved":
                    conn.execute(
                        """insert into reserved_action(decision_id, action, subject_type, subject_id, task_id, approved_by, approval_id, run_id)
                           values (%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (
                            decision.decision_id,
                            action,
                            str(
                                subject.get("reserved_subject_type")
                                or (
                                    "employee" if subject.get("emp_id") else subject.get("type", "")
                                )
                            ),
                            str(subject.get("emp_id") or subject.get("id", "")),
                            approval_info["task_id"],
                            approval_info["approved_by"],
                            approval_info["approval_id"],
                            run["run_id"],
                        ),
                    )
                if step.type == "skill":
                    assert skill_fn is not None and meta is not None
                    output = self._run_skill(
                        conn, run, sr, step, names, exec_principal, skill_fn, approval_info
                    )
                elif step.type == "rule":
                    res = self.rules.evaluate(
                        str(step.rule),
                        render(step.inputs, names),
                        conn=conn,
                        run_id=run["run_id"],
                        step_run_id=step_run_id,
                    )
                    output = {
                        **res.outputs,
                        "flags": res.flags,
                        "rule_version": res.version,
                        "needs_legal_confirmation": res.needs_legal_confirmation,
                        "source": res.source,
                    }
                    output = {k: _iso(v) for k, v in output.items()}
                elif step.type == "agent":
                    if self._run_agent(conn, run, wf, sr, step, names, exec_principal):
                        return
                    refreshed = conn.execute(
                        "select output from step_run where step_run_id = %s", (step_run_id,)
                    ).fetchone()
                    assert refreshed is not None
                    output = dict(refreshed["output"] or {})
                elif step.type == "human_task":
                    if approval_info:
                        output = {"approval": approval_info, "decision": "approved"}
                        self._complete_step(
                            conn,
                            run,
                            wf,
                            sr,
                            step,
                            output,
                            human_touch=True,
                            touch_kind=self._touch_kind(step, decision),
                        )
                        return
                    self._open_plain_task(conn, run, sr, step, names, run_principal)
                    return
                elif step.type == "wait":
                    self._start_wait(conn, sr, step, names)
                    return
                elif step.type == "parallel":
                    for b in step.branches:
                        first = b.steps[0] if b.steps else None
                        if first:
                            self._enqueue(conn, run["run_id"], first, f"{step.id}/{b.id}")
                    conn.execute(
                        "update step_run set state = 'waiting', wait_event = %s where step_run_id = %s",
                        (f"join:{step.id}", step_run_id),
                    )
                    return
                elif step.type == "subflow":
                    child = self.start_run(
                        conn,
                        str(step.workflow),
                        principal=run_principal,
                        inputs=render(step.subflow_inputs, names),
                        subject_type=str(subject.get("type", "")),
                        subject_id=str(subject.get("id", "")),
                        parent_run_id=run["run_id"],
                    )
                    conn.execute(
                        "update step_run set state = 'waiting', wait_event = %s, output = %s where step_run_id = %s",
                        (f"run.completed:{child}", Jsonb({"child_run_id": child}), step_run_id),
                    )
                    return
                elif step.type == "emit":
                    payload = render(step.payload, names)
                    payload.setdefault("subject_id", subject.get("emp_id") or subject.get("id"))
                    started = self.ingest_event(
                        conn, str(step.event), payload, principal=run_principal
                    )
                    output = {"event": step.event, "started_runs": started}
                elif step.type == "set":
                    values = render(step.set, names)
                    ctx = dict(run["context"])
                    ctx.setdefault("vars", {}).update(values)
                    conn.execute(
                        "update workflow_run set context = %s where run_id = %s",
                        (Jsonb(ctx), run["run_id"]),
                    )
                    run = {**run, "context": ctx}
                    output = dict(values)
                elif step.type == "end":
                    output = {"end": True}
                else:
                    raise ConfigError(f"unknown step type {step.type}")
        except (
            ConnectorError,
            SkillError,
            PolicyDenied,
            psycopg.Error,
            ConfigError,
            KeyError,
            ValueError,
        ) as exc:
            self._handle_error(conn, run, wf, sr, step, exc)
            return
        self._complete_step(
            conn,
            run,
            wf,
            sr,
            step,
            output,
            human_touch=bool(approval_info),
            touch_kind=self._touch_kind(step, decision) if approval_info else None,
        )

    # ---- handlers ------------------------------------------------------------------------
    def _run_skill(
        self,
        conn: psycopg.Connection[Any],
        run: dict[str, Any],
        sr: dict[str, Any],
        step: StepDef,
        names: dict[str, Any],
        exec_principal: Principal,
        fn: Any,
        approval_info: dict[str, Any] | None,
    ) -> dict[str, Any]:
        params = render(step.params, names)
        ctx = SkillContext(
            conn=conn,
            run_id=run["run_id"],
            step_run_id=int(sr["step_run_id"]),
            step_id=step.id,
            idem_key=str(sr["idem_key"]),
            principal=exec_principal,
            names=names,
            connectors=self.connectors,
            rules=self.rules,
            company=self.company,
            clock=self.clock,
            approval=approval_info,
        )
        # the step's data access happens as the executing principal (an agent never exceeds the
        # person it acts for); the engine's own bookkeeping switches back to the system context.
        set_db_context(conn, exec_principal.to_db_context())
        try:
            with conn.transaction():  # savepoint: a failed skill leaves the engine's rows intact
                output = fn(ctx, params)
        finally:
            set_db_context(conn, DbContext.system())
        for event_type, payload in ctx.emitted:
            payload.setdefault(
                "subject_id", names["subject"].get("emp_id") or names["subject"].get("id")
            )
            self.ingest_event(conn, event_type, payload, principal=exec_principal)
        return dict(output or {})

    def _run_agent(
        self,
        conn: psycopg.Connection[Any],
        run: dict[str, Any],
        wf: WorkflowDef,
        sr: dict[str, Any],
        step: StepDef,
        names: dict[str, Any],
        exec_principal: Principal,
    ) -> bool:
        """Returns True when the step was parked (human review) and must not be completed now."""
        agent = self.registry.agent(str(step.agent))
        result = self.agent_runner.run(
            conn,
            agent=agent,
            step=step,
            names=names,
            principal=exec_principal,
            run_id=run["run_id"],
            step_run_id=int(sr["step_run_id"]),
        )
        threshold = (
            step.confidence_threshold
            if step.confidence_threshold is not None
            else agent.confidence_threshold
        )
        output = {
            **result.output,
            "_agent": {
                "name": agent.name,
                "confidence": result.confidence,
                "threshold": threshold,
                "tier": result.tier,
                "model": result.model,
                "provider": result.provider,
                "cost_inr": result.cost_inr,
                "payload_log_id": result.payload_log_id,
                "reasoning": result.reasoning[:1000],
            },
        }
        conn.execute(
            "update step_run set output = %s, tier = %s, model = %s, provider = %s, confidence = %s, cost_inr = cost_inr + %s where step_run_id = %s",
            (
                Jsonb(output),
                result.tier or None,
                result.model or None,
                result.provider or None,
                result.confidence,
                result.cost_inr,
                sr["step_run_id"],
            ),
        )
        conn.execute(
            "update workflow_run set cost_inr = cost_inr + %s where run_id = %s",
            (result.cost_inr, run["run_id"]),
        )
        if run["budget_inr"] is not None and float(run["cost_inr"]) + result.cost_inr > float(
            run["budget_inr"]
        ):
            self.tasks.create(
                conn,
                kind="budget",
                title=f"Budget exceeded on {wf.title or wf.workflow}",
                chain_roles=["hr_head"],
                subject_type=str(names["subject"].get("type", "")),
                subject_id=str(names["subject"].get("id", "")),
                context={
                    "run_id": run["run_id"],
                    "cost_inr": float(run["cost_inr"]) + result.cost_inr,
                    "budget_inr": float(run["budget_inr"]),
                },
                run_id=run["run_id"],
                step_run_id=int(sr["step_run_id"]),
                reason_code="budget",
            )
            self._pause(conn, run, sr, step, "budget exceeded")
            return True
        if result.confidence >= threshold:
            return False
        if step.on_low_confidence == "fallback_rule" and step.fallback_rule:
            res = self.rules.evaluate(
                step.fallback_rule,
                render(step.inputs, names),
                conn=conn,
                run_id=run["run_id"],
                step_run_id=int(sr["step_run_id"]),
            )
            output.update({k: _iso(v) for k, v in res.outputs.items()})
            output["_agent"]["fallback_rule"] = step.fallback_rule
            conn.execute(
                "update step_run set output = %s where step_run_id = %s",
                (Jsonb(output), sr["step_run_id"]),
            )
            return False
        if step.on_low_confidence == "fail":
            self._handle_error(
                conn,
                run,
                wf,
                sr,
                step,
                SkillError(f"agent confidence {result.confidence:.2f} below {threshold}"),
            )
            return True
        roles = step.review_roles or ["hr_bp"]
        self.tasks.create(
            conn,
            kind="review",
            title=step.title or f"Review: {agent.title or agent.name}",
            chain_roles=roles,
            subject_type=str(names["subject"].get("type", "")),
            subject_id=str(names["subject"].get("id", "")),
            subject_emp_id=str(names["subject"].get("emp_id", "")),
            subject_user_id=str(names["subject"].get("user_id", "")),
            context={
                "run_id": run["run_id"],
                "step_id": step.id,
                "confidence": result.confidence,
                "threshold": threshold,
                "reasoning": result.reasoning[:1000],
            },
            suggested_action=result.output,
            run_id=run["run_id"],
            step_run_id=int(sr["step_run_id"]),
            reason_code="uncertainty",
            step_up_required=False,
        )
        conn.execute(
            "update step_run set state = 'human', human_touch = true, human_touch_kind = 'back_office' where step_run_id = %s",
            (sr["step_run_id"],),
        )
        self._refresh_run_state(conn, run["run_id"])
        return True

    def _open_plain_task(
        self,
        conn: psycopg.Connection[Any],
        run: dict[str, Any],
        sr: dict[str, Any],
        step: StepDef,
        names: dict[str, Any],
        run_principal: Principal,
    ) -> None:
        subject = names["subject"]
        evidence = render(step.evidence, names) if step.evidence else {}
        self.tasks.create(
            conn,
            kind=step.kind
            if step.kind
            in (
                "approval",
                "review",
                "exception",
                "conflict",
                "outage",
                "security",
                "dsar",
                "budget",
            )
            else "review",
            title=step.title or step.id,
            action=step.action or "",
            chain_roles=step.assignees or ["hr_bp"],
            mode=step.mode,
            subject_type=str(subject.get("type", "")),
            subject_id=str(subject.get("id", "")),
            subject_emp_id=str(subject.get("emp_id", "")),
            subject_user_id=str(subject.get("user_id", "")),
            requester_user_id=run_principal.user_id if run_principal.is_human else "",
            context={
                "run_id": run["run_id"],
                "step_id": step.id,
                "evidence": evidence,
                "inputs": render(step.inputs, names),
            },
            run_id=run["run_id"],
            step_run_id=int(sr["step_run_id"]),
            sla=step.sla,
            step_up_required=False,
            created_by=run_principal,
        )
        kind = step.human_touch_kind or (
            "manager_confirm" if "reporting_manager" in step.assignees else "back_office"
        )
        conn.execute(
            "update step_run set state = 'human', human_touch = true, human_touch_kind = %s where step_run_id = %s",
            (kind, sr["step_run_id"]),
        )
        self._refresh_run_state(conn, run["run_id"])

    def _require_human(
        self,
        conn: psycopg.Connection[Any],
        run: dict[str, Any],
        sr: dict[str, Any],
        step: StepDef,
        decision: PolicyDecision,
        names: dict[str, Any],
        run_principal: Principal,
        action: str = "",
    ) -> None:
        subject = names["subject"]
        evidence = render(step.evidence, names) if step.evidence else {}
        action = action or step.action or ""  # the resolved action: the step's own, or the skill's
        self.tasks.create(
            conn,
            kind="approval",
            title=step.title or decision.reason,
            action=action,
            decision=decision,
            subject_type=str(subject.get("type", "")),
            subject_id=str(subject.get("id", "")),
            subject_emp_id=str(subject.get("emp_id", "")),
            subject_user_id=str(subject.get("user_id", "")),
            requester_user_id=run_principal.user_id if run_principal.is_human else "",
            context={
                "run_id": run["run_id"],
                "step_id": step.id,
                "evidence": evidence,
                "inputs": render(step.inputs, names),
                "steps": names["steps"],
                "policy_domain": action.split(".")[0],
            },
            suggested_action=render(step.params, names) if step.params else None,
            run_id=run["run_id"],
            step_run_id=int(sr["step_run_id"]),
            reason_code="reserved",
            created_by=run_principal,
        )
        conn.execute(
            "update step_run set state = 'human', human_touch = true, human_touch_kind = 'reserved' where step_run_id = %s",
            (sr["step_run_id"],),
        )
        self._refresh_run_state(conn, run["run_id"])

    def _start_wait(
        self,
        conn: psycopg.Connection[Any],
        sr: dict[str, Any],
        step: StepDef,
        names: dict[str, Any],
    ) -> None:
        subject = names["subject"]
        match = (
            str(render(step.match, names))
            if step.match
            else str(subject.get("emp_id") or subject.get("id") or "*")
        )
        wait_event = f"{step.until_event}:{match}" if step.until_event else None
        # durations may be templates (e.g. a T-minus plan computed by a rule earlier in the run)
        timeout = str(render(step.timeout, names) or "") if step.timeout else ""
        wait_until = self.clock.after(parse_duration(timeout)) if timeout else None
        reminders = [
            {
                "at": self.clock.after(parse_duration(str(render(r, names)))).isoformat(),
                "title": step.title or "Reminder",
                "body": f"Still waiting: {step.title or step.id}",
            }
            for r in step.reminders
            if render(r, names)
        ]
        conn.execute(
            "update step_run set state = 'waiting', wait_event = %s, wait_until = %s, reminders = %s where step_run_id = %s",
            (wait_event, wait_until, Jsonb(reminders), sr["step_run_id"]),
        )
        self._refresh_run_state(conn, sr["run_id"])

    def _finish_wait(
        self,
        conn: psycopg.Connection[Any],
        run: dict[str, Any],
        wf: WorkflowDef,
        sr: dict[str, Any],
        step: StepDef,
        prior: dict[str, Any],
        names: dict[str, Any],
    ) -> None:
        if "event" in prior:
            touch = (
                step.human_touch_kind
            )  # e.g. "candidate" when the awaited event is a person's own action
            self._complete_step(
                conn,
                run,
                wf,
                sr,
                step,
                {"event": prior["event"], "event_type": prior.get("event_type")},
                human_touch=bool(touch),
                touch_kind=touch,
            )
            return
        if prior.get("manual"):
            # A person closed the timeout from their inbox ("resolved": the pending matter is
            # handled). The wait is over and the run goes on with what it has. Without this
            # branch the step would time out again on resume and open the same exception task
            # once per resolution, forever.
            self._complete_step(
                conn,
                run,
                wf,
                sr,
                step,
                {**prior, "timed_out": True},
                human_touch=True,
                touch_kind="back_office",
            )
            return
        # timed out
        if step.on_timeout in (None, "continue"):
            self._complete_step(conn, run, wf, sr, step, {"timed_out": True})
        elif step.on_timeout == "human_task":
            self.tasks.create(
                conn,
                kind="exception",
                title=f"Timed out: {step.title or step.id}",
                chain_roles=["hr_bp"],
                subject_type=str(names["subject"].get("type", "")),
                subject_id=str(names["subject"].get("id", "")),
                subject_emp_id=str(names["subject"].get("emp_id", "")),
                subject_user_id=str(names["subject"].get("user_id", "")),
                context={"run_id": run["run_id"], "step_id": step.id},
                run_id=run["run_id"],
                step_run_id=int(sr["step_run_id"]),
                reason_code="failure",
                step_up_required=False,
            )
            conn.execute(
                "update step_run set state = 'human', human_touch = true, human_touch_kind = 'back_office' where step_run_id = %s",
                (sr["step_run_id"],),
            )
            self._refresh_run_state(conn, run["run_id"])
        else:
            target = wf.find(str(step.on_timeout))
            if target is None:
                raise ConfigError(f"on_timeout step {step.on_timeout} not found")
            self._complete_step(
                conn,
                run,
                wf,
                sr,
                step,
                {"timed_out": True, "jump": target.id},
                next_override=target,
            )

    # ---- outcomes ------------------------------------------------------------------------
    def _touch_kind(self, step: StepDef, decision: PolicyDecision) -> str:
        if decision.decision_id or decision.rule.startswith("reserved"):
            return "reserved"
        return step.human_touch_kind or (
            "manager_confirm" if "reporting_manager" in step.assignees else "back_office"
        )

    def _complete_step(
        self,
        conn: psycopg.Connection[Any],
        run: dict[str, Any],
        wf: WorkflowDef,
        sr: dict[str, Any],
        step: StepDef,
        output: dict[str, Any],
        state: str = "done",
        human_touch: bool = False,
        touch_kind: str | None = None,
        next_override: StepDef | None = None,
    ) -> None:
        conn.execute(
            """update step_run set state = %s, output = %s, ended_at = now(), error = null,
                      human_touch = human_touch or %s, human_touch_kind = coalesce(%s, human_touch_kind)
                where step_run_id = %s""",
            (state, Jsonb(output), human_touch, touch_kind, sr["step_run_id"]),
        )
        ctx = dict(run["context"])
        ctx.setdefault("steps", {})[step.id] = output
        if step.save_as:
            ctx.setdefault("vars", {})[step.save_as] = output
        conn.execute(
            "update workflow_run set context = %s, updated_at = now() where run_id = %s",
            (Jsonb(ctx), run["run_id"]),
        )
        append(
            conn,
            AuditEvent(
                actor_type="system",
                actor_id=f"engine:{self.worker_id}",
                action=f"step.{state}",
                decision="INFO",
                run_id=run["run_id"],
                step_run_id=int(sr["step_run_id"]),
                subject_type=str(run["subject_type"] or ""),
                subject_id=str(run["subject_id"] or ""),
                output_summary={
                    "step_id": step.id,
                    "type": step.type,
                    "keys": sorted(output)[:20],
                    "human_touch": human_touch,
                    "touch_kind": touch_kind,
                },
            ),
        )
        if step.type == "end":
            self._finish_run(conn, run["run_id"], "completed")
            return
        nxt = next_override or wf.after(step.id, sr["branch_id"])
        if nxt is not None:
            self._enqueue(conn, run["run_id"], nxt, sr["branch_id"])
            return
        if sr["branch_id"]:
            self._check_join(conn, run, wf, sr["branch_id"])
            return
        self._finish_run(conn, run["run_id"], "completed")

    def _check_join(
        self, conn: psycopg.Connection[Any], run: dict[str, Any], wf: WorkflowDef, branch_id: str
    ) -> None:
        parallel_id = branch_id.split("/")[0]
        parent = wf.find(parallel_id)
        assert parent is not None
        for b in parent.branches:
            bid = f"{parallel_id}/{b.id}"
            active = conn.execute(
                "select count(*) as n from step_run where run_id = %s and branch_id = %s and state = any(%s)",
                (run["run_id"], bid, list(ACTIVE_STATES)),
            ).fetchone()
            if active and active["n"]:
                return
            last = b.steps[-1] if b.steps else None
            if last is not None:
                done = conn.execute(
                    "select 1 from step_run where run_id = %s and branch_id = %s and step_id = %s and state in ('done','skipped')",
                    (run["run_id"], bid, last.id),
                ).fetchone()
                if not done:
                    return
        join = conn.execute(
            "select * from step_run where run_id = %s and step_id = %s and state = 'waiting' for update",
            (run["run_id"], parallel_id),
        ).fetchone()
        if join is None or join["state"] != "waiting":
            return
        fresh = conn.execute(
            "select * from workflow_run where run_id = %s", (run["run_id"],)
        ).fetchone()
        assert fresh is not None
        self._complete_step(
            conn, fresh, wf, join, parent, {"joined": [b.id for b in parent.branches]}
        )

    def _finish_run(
        self, conn: psycopg.Connection[Any], run_id: str, state: str, error: str | None = None
    ) -> None:
        conn.execute(
            "update workflow_run set state = %s, ended_at = now(), updated_at = now(), error = %s where run_id = %s",
            (state, error, run_id),
        )
        run = conn.execute("select * from workflow_run where run_id = %s", (run_id,)).fetchone()
        assert run is not None
        append(
            conn,
            AuditEvent(
                actor_type="system",
                actor_id=f"engine:{self.worker_id}",
                action=f"run.{state}",
                decision="INFO",
                run_id=run_id,
                subject_type=str(run["subject_type"] or ""),
                subject_id=str(run["subject_id"] or ""),
                output_summary={
                    "workflow": run["workflow_id"],
                    "cost_inr": float(run["cost_inr"]),
                    "error": error,
                },
                cost_inr=float(run["cost_inr"]),
            ),
        )
        parent = (run["context"].get("run") or {}).get("parent")
        self.ingest_event(
            conn,
            "run.completed",
            {
                "run_id": run_id,
                "state": state,
                "parent_run_id": parent,
                "workflow": run["workflow_id"],
            },
        )

    def _refresh_run_state(self, conn: psycopg.Connection[Any], run_id: str) -> None:
        row = conn.execute(
            """select sum(case when state in ('queued','claimed') then 1 else 0 end) as active,
                      sum(case when state in ('human','waiting','paused') then 1 else 0 end) as parked
                 from step_run where run_id = %s""",
            (run_id,),
        ).fetchone()
        assert row is not None
        state = (
            "running"
            if (row["active"] or 0) > 0
            else ("waiting" if (row["parked"] or 0) > 0 else None)
        )
        if state:
            conn.execute(
                "update workflow_run set state = %s, updated_at = now() where run_id = %s and state in ('running','waiting')",
                (state, run_id),
            )

    def _pause(
        self,
        conn: psycopg.Connection[Any],
        run: dict[str, Any],
        sr: dict[str, Any],
        step: StepDef,
        reason: str,
    ) -> None:
        conn.execute(
            "update step_run set state = 'paused', error = %s where step_run_id = %s",
            (reason[:500], sr["step_run_id"]),
        )
        conn.execute(
            "update workflow_run set state = 'paused', updated_at = now(), error = %s where run_id = %s",
            (reason[:500], run["run_id"]),
        )
        append(
            conn,
            AuditEvent(
                actor_type="system",
                actor_id=f"engine:{self.worker_id}",
                action="step.paused",
                decision="DENY",
                run_id=run["run_id"],
                step_run_id=int(sr["step_run_id"]),
                subject_type=str(run["subject_type"] or ""),
                subject_id=str(run["subject_id"] or ""),
                output_summary={"step_id": step.id, "reason": reason},
                security=True,
            ),
        )

    def resume_paused(
        self, conn: psycopg.Connection[Any], run_id: str, principal: Principal
    ) -> int:
        if not principal.is_human or not principal.has_role("hr_head", "hr_ops"):
            raise PolicyDenied("only HR can resume a paused run")
        cur = conn.execute(
            "update step_run set state = 'queued', available_at = now(), error = null where run_id = %s and state = 'paused' returning step_run_id",
            (run_id,),
        )
        n = len(cur.fetchall())
        conn.execute(
            "update workflow_run set state = 'running', error = null, updated_at = now() where run_id = %s and state = 'paused'",
            (run_id,),
        )
        return n

    def resume_all_paused(self, conn: psycopg.Connection[Any]) -> int:
        """Requeue every parked step after a control is lifted; returns the number of runs.

        A step whose own target is still paused parks again at dispatch, so lifting one
        switch never bypasses another. Called by the controls API after a successful lift."""
        cur = conn.execute(
            "update step_run set state = 'queued', available_at = now(), error = null where state = 'paused' returning run_id"
        )
        run_ids = sorted({str(r["run_id"]) for r in cur.fetchall()})
        if run_ids:
            conn.execute(
                "update workflow_run set state = 'running', error = null, updated_at = now() where run_id = any(%s) and state = 'paused'",
                (run_ids,),
            )
        return len(run_ids)

    def _deny(
        self,
        conn: psycopg.Connection[Any],
        run: dict[str, Any],
        wf: WorkflowDef,
        sr: dict[str, Any],
        step: StepDef,
        decision: PolicyDecision,
    ) -> None:
        conn.execute(
            "update step_run set state = 'failed', error = %s, ended_at = now() where step_run_id = %s",
            (f"DENY {decision.rule}: {decision.reason}"[:500], sr["step_run_id"]),
        )
        subject = run["context"].get("subject") or {}
        self.tasks.create(
            conn,
            kind="security",
            title=f"Policy denied: {step.title or step.id}",
            chain_roles=["hr_head"],
            subject_type=str(subject.get("type", "")),
            subject_id=str(subject.get("id", "")),
            context={
                "run_id": run["run_id"],
                "step_id": step.id,
                "rule": decision.rule,
                "reason": decision.reason,
            },
            run_id=run["run_id"],
            step_run_id=int(sr["step_run_id"]),
            reason_code="security",
            step_up_required=False,
        )
        self._finish_run(
            conn, run["run_id"], "failed", error=f"policy denied at {step.id}: {decision.rule}"
        )

    def _handle_error(
        self,
        conn: psycopg.Connection[Any],
        run: dict[str, Any],
        wf: WorkflowDef,
        sr: dict[str, Any],
        step: StepDef,
        exc: Exception,
    ) -> None:
        retryable = getattr(exc, "retryable", True) and not isinstance(
            exc, PolicyDenied | ConfigError
        )
        attempt = int(sr["attempt"])
        message = f"{type(exc).__name__}: {exc}"[:500]
        log.warning("step %s/%s attempt %s failed: %s", run["run_id"], step.id, attempt, message)
        if retryable and attempt <= step.on_error.retry:
            delay = parse_duration(step.on_error.backoff) * (2 ** (attempt - 1))
            conn.execute(
                "update step_run set state = 'queued', attempt = attempt + 1, available_at = %s, error = %s where step_run_id = %s",
                (self.clock.after(delay), message, sr["step_run_id"]),
            )
            append(
                conn,
                AuditEvent(
                    actor_type="system",
                    actor_id=f"engine:{self.worker_id}",
                    action="step.retry",
                    decision="INFO",
                    run_id=run["run_id"],
                    step_run_id=int(sr["step_run_id"]),
                    subject_type=str(run["subject_type"] or ""),
                    subject_id=str(run["subject_id"] or ""),
                    output_summary={
                        "step_id": step.id,
                        "attempt": attempt,
                        "error": message,
                        "retry_at": self.clock.after(delay).isoformat(),
                    },
                ),
            )
            return
        then = step.on_error.then
        if then == "continue":
            self._complete_step(conn, run, wf, sr, step, {"error": message, "continued": True})
            return
        if then == "fail":
            conn.execute(
                "update step_run set state = 'failed', error = %s, ended_at = now() where step_run_id = %s",
                (message, sr["step_run_id"]),
            )
            self._finish_run(conn, run["run_id"], "failed", error=f"{step.id}: {message}")
            return
        owner_role = step.on_error.owner_role
        if not owner_role and step.type == "skill" and step.skill:
            _, meta = self.skills.resolve(step.skill)
            if meta.get("connector") and self.connectors.has(str(meta["connector"])):
                owner_role = self.connectors.get(str(meta["connector"])).owner_role
        holder = OWNER_ROLE_HOLDER.get(owner_role or "", owner_role or "hr_head")
        subject = run["context"].get("subject") or {}
        self.tasks.create(
            conn,
            kind="outage" if isinstance(exc, ConnectorError) else "exception",
            title=f"Needs a hand: {step.title or step.id}",
            chain_roles=[holder],
            subject_type=str(subject.get("type", "")),
            subject_id=str(subject.get("id", "")),
            subject_emp_id=str(subject.get("emp_id", "")),
            subject_user_id=str(subject.get("user_id", "")),
            context={
                "run_id": run["run_id"],
                "step_id": step.id,
                "attempts": attempt,
                "error": message,
                "options": ["retry", "resolved", "cancelled"],
            },
            run_id=run["run_id"],
            step_run_id=int(sr["step_run_id"]),
            reason_code="failure",
            step_up_required=False,
        )
        conn.execute(
            "update step_run set state = 'human', error = %s, human_touch = true, human_touch_kind = 'back_office' where step_run_id = %s",
            (message, sr["step_run_id"]),
        )
        self._refresh_run_state(conn, run["run_id"])

    def _after_rejection(
        self,
        conn: psycopg.Connection[Any],
        run: dict[str, Any],
        wf: WorkflowDef,
        sr: dict[str, Any],
        step: StepDef,
        prior: dict[str, Any],
    ) -> None:
        if step.on_reject:
            target = wf.find(step.on_reject)
            if target is None:
                raise ConfigError(f"on_reject step {step.on_reject} not found")
            self._complete_step(
                conn,
                run,
                wf,
                sr,
                step,
                {**prior, "decision": "rejected"},
                human_touch=True,
                touch_kind=str(prior.get("touch_kind", "reserved")),
                next_override=target,
            )
            return
        conn.execute(
            "update step_run set state = 'done', output = %s, ended_at = now(), human_touch = true where step_run_id = %s",
            (Jsonb({**prior, "decision": "rejected"}), sr["step_run_id"]),
        )
        self._finish_run(conn, run["run_id"], "cancelled", error=f"rejected at {step.id}")

    # ---- task listener ----------------------------------------------------------------------
    def on_task_decided(self, conn: psycopg.Connection[Any], task: dict[str, Any]) -> None:
        if not task.get("step_run_id"):
            return
        sr = conn.execute(
            "select * from step_run where step_run_id = %s for update", (task["step_run_id"],)
        ).fetchone()
        if sr is None or sr["state"] != "human":
            return
        prior = dict(sr["output"] or {})
        outcome = task.get("outcome")  # resolve() path
        if outcome == "retry":
            # a wait step that timed out starts waiting again (the timed_out flag is cleared);
            # any other step runs again from attempt 1
            conn.execute(
                """update step_run set state = 'queued', available_at = now(), attempt = 1, error = null,
                          output = coalesce(output, '{}'::jsonb) - 'timed_out' where step_run_id = %s""",
                (sr["step_run_id"],),
            )
        elif outcome == "resolved":
            conn.execute(
                "update step_run set state = 'queued', available_at = now(), output = %s where step_run_id = %s",
                (
                    Jsonb(
                        {
                            **prior,
                            "manual": True,
                            "task_id": task["task_id"],
                            "note": task.get("reason"),
                        }
                    ),
                    sr["step_run_id"],
                ),
            )
        elif outcome == "cancelled":
            conn.execute(
                "update step_run set state = 'failed', ended_at = now(), error = 'cancelled by human' where step_run_id = %s",
                (sr["step_run_id"],),
            )
            self._finish_run(
                conn,
                sr["run_id"],
                "cancelled",
                error=f"cancelled at {sr['step_id']} by {task.get('decided_by_user_id')}",
            )
            return
        elif task["status"] == "approved":
            if task["kind"] == "review":
                suggested = task.get("suggested_action") or {}
                conn.execute(
                    "update step_run set state = 'queued', available_at = now(), output = %s where step_run_id = %s",
                    (
                        Jsonb(
                            {
                                **prior,
                                **(suggested if isinstance(suggested, dict) else {}),
                                "human_confirmed": True,
                                "task_id": task["task_id"],
                                "touch_kind": "back_office",
                            }
                        ),
                        sr["step_run_id"],
                    ),
                )
            else:
                approval = {
                    "task_id": task["task_id"],
                    "approval_id": task.get("last_approval_id"),
                    "approved_by": task["decided_by_user_id"],
                    "decision_id": task.get("decision_id"),
                }
                conn.execute(
                    "update step_run set state = 'queued', available_at = now(), output = %s where step_run_id = %s",
                    (Jsonb({**prior, "approval": approval}), sr["step_run_id"]),
                )
        elif task["status"] == "rejected":
            conn.execute(
                "update step_run set state = 'queued', available_at = now(), output = %s where step_run_id = %s",
                (
                    Jsonb(
                        {
                            **prior,
                            "rejected": True,
                            "task_id": task["task_id"],
                            "reason": task.get("reason"),
                            "touch_kind": "reserved"
                            if task["kind"] == "approval"
                            else "back_office",
                        }
                    ),
                    sr["step_run_id"],
                ),
            )
        conn.execute(
            "update workflow_run set state = 'running', updated_at = now() where run_id = %s and state in ('waiting','running')",
            (sr["run_id"],),
        )

    # ---- status ---------------------------------------------------------------------------------
    def status(self, conn: psycopg.Connection[Any], run_id: str) -> RunStatus:
        run = conn.execute("select * from workflow_run where run_id = %s", (run_id,)).fetchone()
        if run is None:
            raise ConfigError(f"run {run_id} not found")
        steps = [
            dict(r)
            for r in conn.execute(
                "select * from step_run where run_id = %s order by step_run_id", (run_id,)
            ).fetchall()
        ]
        tasks = [
            dict(r)
            for r in conn.execute(
                "select * from human_task where run_id = %s and status = 'open' order by created_at",
                (run_id,),
            ).fetchall()
        ]
        return RunStatus(
            run_id=run_id,
            state=run["state"],
            steps=steps,
            open_tasks=tasks,
            cost_inr=float(run["cost_inr"]),
            human_touch=any(s["human_touch"] for s in steps),
            back_office_touch=any(
                s["human_touch"] and s["human_touch_kind"] in ("back_office", "reserved")
                for s in steps
            ),
        )
