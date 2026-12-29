"""Drive hundreds of real workflow runs on synthetic data and measure them.

The harness is the same thing the pack tests do, at volume: it starts journeys through the
packs' own entry functions, plays the named humans (joiner, manager, approvers with step-up,
HR business partner) on a controllable clock, injects faults into the mock connectors and the
model providers, and then reads cost, touches, cycle time and escalations back from the tables
the runs wrote. Nothing is estimated; `--scripted` replaces the model providers with the
deterministic scripted provider (zero model cost) and says so in the results.
"""

from __future__ import annotations

import hashlib
import json
import random
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from peopleos.benchmark.metrics import (
    FAMILIES,
    family_metrics,
    modelled_from_config,
    projection,
    to_jsonable,
)
from peopleos.kernel.clock import Clock, parse_duration
from peopleos.kernel.db import DbContext
from peopleos.kernel.identity.auth import load_principal, step_up
from peopleos.kernel.identity.passwords import hash_password
from peopleos.kernel.pii.patterns import verhoeff_valid
from peopleos.kernel.principal import Principal
from peopleos.settings import REPO_ROOT

CONFIG_PATH = REPO_ROOT / "config" / "benchmark.yaml"
RESULTS_DIR = REPO_ROOT / "private" / "benchmarks"

QUESTIONS = [
    "How many casual leaves do I get in a year?",
    "Can I carry forward earned leave to next year?",
    "How many days of sick leave need a medical certificate?",
    "What is the notice period during probation?",
    "When is salary credited every month?",
    "How do I claim travel expenses?",
    "What is the daily allowance for domestic travel?",
    "Can I work from home two days a week?",
    "Who approves a work from home request?",
    "What laptop do I get as a new joiner?",
    "How do I report a lost access card?",
    "What happens to my earned leave when I resign?",
    "How is gratuity calculated?",
    "When will my full and final settlement be paid?",
    "What is the probation period for new joiners?",
    "How do I get confirmed after probation?",
    "What health insurance cover do employees have?",
    "Can I add my parents to the medical insurance?",
    "What is the code of conduct on gifts from vendors?",
    "How do I raise a grievance about my manager?",
    "What is the maternity leave entitlement?",
    "Is there paternity leave?",
    "How many public holidays are there this year?",
    "Can I encash earned leave while employed?",
    "What is the reimbursement limit for internet at home?",
    "How do I request a monitor for home?",
    "What are the working hours?",
    "Do I get compensatory off for working on a holiday?",
    "What is the policy on moonlighting?",
    "How do I update my bank account for salary?",
    "What is the leave policy for bereavement?",
    "How much notice do I need to give for earned leave?",
    "What is the dress code?",
    "How do I apply for a sabbatical?",
    "Who is my HR business partner?",
    "What is the referral bonus?",
    "How do I get my experience letter after leaving?",
    "When does the appraisal cycle run?",
    "What is covered by the relocation policy?",
    "Can I take leave during notice period?",
]
# a person acts on the same step at most this often per run; beyond it the harness leaves the
# task open and reports the run as not completed instead of looping
MAX_ACTIONS_PER_STEP = 3
POLICIES = ["code_of_conduct", "it_acceptable_use", "posh_policy", "leave_policy"]


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    return dict(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def git_sha() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            check=False,
        ).stdout.strip()
    except OSError:
        return ""


class FaultyProvider:
    """Wraps a real provider and fails a share of calls, so failover and rule fallbacks run."""

    def __init__(self, inner: Any, rate: float, rng: random.Random) -> None:
        self.inner = inner
        self.rate = rate
        self.rng = rng
        self.name = inner.name
        self.config = inner.config
        self.injected = 0

    def chat(self, model: Any, request: Any) -> Any:
        from peopleos.kernel.models.providers import ProviderError

        if self.rate and self.rng.random() < self.rate:
            self.injected += 1
            raise ProviderError(
                f"{self.name}: injected benchmark fault", retryable=True, status=503
            )
        return self.inner.chat(model, request)

    def health(self) -> dict[str, Any]:
        return dict(self.inner.health())

    def __getattr__(self, item: str) -> Any:
        return getattr(self.inner, item)


@dataclass
class Family:
    name: str
    run_ids: list[str] = field(default_factory=list)
    started_clock: dict[str, datetime] = field(default_factory=dict)
    ended_clock: dict[str, datetime] = field(default_factory=dict)
    subjects: dict[str, str] = field(default_factory=dict)  # run_id -> emp_id


class Harness:
    def __init__(
        self,
        k: Any,
        *,
        config: dict[str, Any],
        sizes: dict[str, int],
        fault_rate: float,
        seed: int,
        tag: str,
        password: str,
        mocks_module: Any | None = None,
        scripted: bool = False,
        echo: Callable[[str], None] = print,
        model_fault_injectors: list[FaultyProvider] | None = None,
    ) -> None:
        self.k = k
        self.cfg = config
        self.sizes = {f: int(sizes.get(f, 0)) for f in FAMILIES}
        self.fault_rate = fault_rate
        self.rng = random.Random(seed)
        self.seed = seed
        self.tag = tag
        self.password = password
        self.mocks = mocks_module
        self.scripted = scripted
        self.echo = echo
        self.injectors = model_fault_injectors or []
        self.latency = {
            k_: parse_duration(v) for k_, v in (config.get("human_latency") or {}).items()
        }
        self.families = {f: Family(f) for f in FAMILIES}
        self.clock = Clock(scale=1)
        self._saved = (k.engine.clock, k.tasks.clock)
        self.started_at = datetime.now().astimezone()
        self.human_actions = 0
        self.timer_advances = 0
        self._acted_on: dict[int, int] = {}  # step_run_id -> how often a person acted on it
        self.stuck_steps = 0

    # ---- plumbing ----------------------------------------------------------------------------
    def _sys(self) -> Any:
        return self.k.db.tx(ctx=DbContext.system())

    def _principal(self, user_id: str) -> Principal:
        with self._sys() as conn:
            return load_principal(conn, user_id)

    def _drain(self) -> int:
        total = 0
        for _ in range(50):
            n = self.k.engine.run_until_idle()
            total += n
            if n == 0:
                break
        return total

    def _all_run_ids(self) -> list[str]:
        return [rid for f in self.families.values() for rid in f.run_ids]

    def _note_started(self, fam: str, run_ids: list[str], emp_id: str) -> None:
        f = self.families[fam]
        for rid in run_ids:
            f.run_ids.append(rid)
            f.started_clock[rid] = self.clock.now()
            f.subjects[rid] = emp_id

    def _note_finished(self) -> None:
        ids = self._all_run_ids()
        if not ids:
            return
        with self._sys() as conn:
            rows = conn.execute(
                "select run_id from workflow_run where run_id = any(%s) and state in ('completed','failed','cancelled')",
                (ids,),
            ).fetchall()
        done = {r["run_id"] for r in rows}
        for f in self.families.values():
            for rid in f.run_ids:
                if rid in done and rid not in f.ended_clock:
                    f.ended_clock[rid] = self.clock.now()

    def _hr(self) -> Principal:
        email = self.k.company.role_holder("hr_head")
        with self._sys() as conn:
            row = conn.execute(
                "select user_id from user_account where email = %s", (email,)
            ).fetchone()
        if row is None:
            raise RuntimeError("no Head of HR account; seed the database first")
        return self._principal(row["user_id"])

    # ---- synthetic people --------------------------------------------------------------------
    def _managers(self, n: int) -> list[str]:
        with self._sys() as conn:
            rows = conn.execute(
                """select m.emp_id from employment m
                     join user_account u on u.emp_id = m.emp_id and u.kind = 'human' and u.active
                    where m.valid_to is null and m.status = 'active'
                      and exists (select 1 from employment r where r.manager_emp_id = m.emp_id and r.valid_to is null)
                      and m.manager_emp_id is not null
                    order by m.emp_id"""
            ).fetchall()
        ids = [r["emp_id"] for r in rows]
        self.rng.shuffle(ids)
        return ids[: max(1, min(n, len(ids)))] or ids

    def _active_subjects(self, n: int, *, with_replacement: bool = False) -> list[str]:
        with self._sys() as conn:
            rows = conn.execute(
                """select e.emp_id from employment e
                     join user_account u on u.emp_id = e.emp_id and u.kind = 'human' and u.active
                     join user_account m on m.emp_id = e.manager_emp_id and m.kind = 'human' and m.active
                    where e.valid_to is null and e.status = 'active'
                      and u.email not in (select email from user_account where email like '%%@tbo.example' and array_length(roles, 1) > 1)
                      and not exists (select 1 from workflow_run w where w.subject_id = e.emp_id and w.state in ('running','waiting','paused'))
                    order by e.emp_id"""
            ).fetchall()
        ids = [r["emp_id"] for r in rows]
        if not ids:
            raise RuntimeError("no eligible active employees; seed the database first")
        if with_replacement:
            return [self.rng.choice(ids) for _ in range(n)]
        self.rng.shuffle(ids)
        return ids[:n]

    def _make_joiners(self, n: int) -> list[str]:
        """Clone a pre-boarding record n times: same encrypted identifiers (so documents can be
        built from the last-four digits on file), fresh ids, e-mails and accounts."""
        managers = self._managers(max(10, n // 10))
        with self._sys() as conn:
            tpl = conn.execute(
                """select e.emp_id, e.person_id, e.org_unit_id, e.title, e.level_key, e.band_key, e.job_family
                     from employment e where e.valid_to is null and e.status = 'preboarding' order by e.emp_id limit 1"""
            ).fetchone()
            if tpl is None:
                tpl = conn.execute(
                    "select emp_id, person_id, org_unit_id, title, level_key, band_key, job_family from employment where valid_to is null and status = 'active' order by emp_id limit 1"
                ).fetchone()
            assert tpl is not None
            pw = hash_password(self.password)
            join = (self.clock.now().date() + timedelta(days=21)).isoformat()
            made: list[str] = []
            # Six hex characters of the tag's hash: two runs with different tags never share an
            # id, however alike the tags look (two tags ending in the same date did collide).
            tag_key = hashlib.sha1(self.tag.encode("utf-8")).hexdigest()[:6].upper()
            first = conn.execute(
                "select 1 from person where person_id = %s", (f"BP{tag_key}0000",)
            ).fetchone()
            if first is not None:
                raise RuntimeError(
                    f"benchmark tag {self.tag!r} was already used on this database; pick a new --tag"
                )
            for i in range(n):
                suffix = f"{tag_key}{i:04d}"
                emp_id = f"B{suffix}"
                person_id = f"BP{suffix}"
                email = f"bench.{suffix.lower()}@tbo.example"
                conn.execute(
                    """insert into person(person_id, first_name, last_name, name_token, email, dob, city,
                              phone_enc, phone_last4, address_enc, aadhaar_enc, aadhaar_last4, pan_enc, pan_last4,
                              bank_account_enc, bank_last4, ifsc, uan_enc, uan_last4, dpdp_flags)
                       select %s, 'Bench', %s, %s, %s, dob, city, phone_enc, phone_last4, address_enc, aadhaar_enc,
                              aadhaar_last4, pan_enc, pan_last4, bank_account_enc, bank_last4, ifsc, uan_enc, uan_last4,
                              jsonb_build_object('benchmark', %s::text)
                         from person where person_id = %s""",
                    (
                        person_id,
                        f"Joiner {i + 1:04d}",
                        f"EMP_{suffix}",
                        email,
                        self.tag,
                        tpl["person_id"],
                    ),
                )
                conn.execute(
                    """insert into employment(emp_id, person_id, org_unit_id, manager_emp_id, title, level_key, band_key,
                              job_family, employment_type, status, join_date, changed_by, change_reason)
                       values (%s, %s, %s, %s, %s, %s, %s, %s, 'permanent', 'preboarding', %s, 'benchmark', %s)""",
                    (
                        emp_id,
                        person_id,
                        tpl["org_unit_id"],
                        managers[i % len(managers)],
                        tpl["title"],
                        tpl["level_key"],
                        tpl["band_key"],
                        tpl["job_family"],
                        join,
                        f"benchmark {self.tag}",
                    ),
                )
                conn.execute(
                    "insert into user_account(user_id, kind, email, person_id, emp_id, password_hash, roles, active) values (%s, 'human', %s, %s, %s, %s, '{employee}', true)",
                    (emp_id, email, person_id, emp_id, pw),
                )
                made.append(emp_id)
        return made

    def _docs_for(self, emp_id: str) -> list[dict[str, Any]]:
        with self._sys() as conn:
            row = conn.execute(
                """select p.first_name, p.last_name, p.pan_last4, p.aadhaar_last4, p.bank_last4
                     from person p join employment e on e.person_id = p.person_id
                    where e.emp_id = %s and e.valid_to is null""",
                (emp_id,),
            ).fetchone()
        assert row is not None
        name = f"{row['first_name']} {row['last_name']}"
        aadhaar = ""
        for prefix in range(20_000_000, 20_002_000):
            cand = f"{prefix}{row['aadhaar_last4'] or '0000'}"
            if verhoeff_valid(cand):
                aadhaar = cand
                break
        pan = "ABCDE1" + (row["pan_last4"] or "234F")
        bank = "1122334455" + (row["bank_last4"] or "0001")
        return [
            {
                "doc_type": "relieving_letter",
                "text": f"Globex Travel Pvt Ltd relieves {name} of all duties with effect from 1 Dec 2026.",
                "issuer": "Globex Travel Pvt Ltd",
                "issued_on": "2026-12-01",
            },
            {
                "doc_type": "address_proof",
                "text": f"Electricity bill. Consumer: {name}. 12 Lake View Road, Sector 29, Gurugram.",
                "issuer": "DHBVN",
            },
            {
                "doc_type": "pan_card",
                "text": f"INCOME TAX DEPARTMENT GOVT OF INDIA {name} Permanent Account Number {pan}",
            },
            {"doc_type": "aadhaar", "text": f"Government of India {name} DOB 12/04/1996 {aadhaar}"},
            {
                "doc_type": "bank_proof",
                "text": f"HDFC Bank statement for {name}. Account No {bank} IFSC HDFC0001234",
            },
        ]

    # ---- the humans --------------------------------------------------------------------------
    def _touch_kind(self, task: dict[str, Any]) -> str:
        if task.get("decision_id") or (task.get("context") or {}).get("step_up_required"):
            return "reserved"
        if (
            task["kind"] == "approval"
            and (task.get("context") or {}).get("human_touch_kind") == "manager_confirm"
        ):
            return "manager_confirm"
        if task["kind"] == "approval" and task.get("subject_id") and task.get("assignee_user_id"):
            with self._sys() as conn:
                mgr = conn.execute(
                    "select 1 from employment where emp_id = %s and valid_to is null and manager_emp_id = (select emp_id from user_account where user_id = %s)",
                    (task["subject_id"], task["assignee_user_id"]),
                ).fetchone()
            if mgr:
                return "manager_confirm"
        return "back_office"

    def _act_on_open_tasks(self) -> int:
        ids = self._all_run_ids()
        if not ids:
            return 0
        with self._sys() as conn:
            tasks = [
                dict(t)
                for t in conn.execute(
                    "select * from human_task where run_id = any(%s) and status = 'open' order by created_at",
                    (ids,),
                ).fetchall()
            ]
        acted = 0
        slowest = timedelta(0)
        for task in tasks:
            if not task.get("assignee_user_id"):
                continue
            step_run_id = int(task["step_run_id"] or 0)
            if step_run_id and self._acted_on.get(step_run_id, 0) >= MAX_ACTIONS_PER_STEP:
                # the same step keeps coming back to a person: leave it open and count the run
                # as not completed rather than loop (an engine bug showed up exactly this way)
                if self._acted_on[step_run_id] == MAX_ACTIONS_PER_STEP:
                    self.stuck_steps += 1
                    self._acted_on[step_run_id] += 1
                    self.echo(f"  step_run {step_run_id} keeps asking a person; left open")
                continue
            kind = self._touch_kind(task)
            # the people work in parallel: the round takes as long as its slowest person, not
            # the sum of everyone's response times
            slowest = max(slowest, self.latency.get(kind, timedelta(hours=4)))
            try:
                with self._sys() as conn:
                    approver = load_principal(conn, task["assignee_user_id"])
                    if task["kind"] in ("approval", "review"):
                        tok = None
                        if (task.get("context") or {}).get("step_up_required") or task.get(
                            "decision_id"
                        ):
                            tok, _ = step_up(conn, approver, self.password, task["task_id"])
                        self.k.tasks.decide(
                            conn,
                            task["task_id"],
                            approver,
                            "approved",
                            "benchmark: agreed",
                            step_up_token_id=tok,
                        )
                    else:
                        # exception, outage, conflict, security, budget: the person confirms the
                        # situation is handled and the run goes on ("resolved"), never "retry"
                        # forever
                        self.k.tasks.resolve(
                            conn, task["task_id"], approver, "resolved", "benchmark: resolved"
                        )
                acted += 1
                self.human_actions += 1
                if step_run_id:
                    self._acted_on[step_run_id] = self._acted_on.get(step_run_id, 0) + 1
            except Exception as exc:  # noqa: BLE001 - a refused action is data, not a crash
                self.echo(
                    f"  task {task['task_id']} ({task['kind']}) not acted on: {str(exc)[:80]}"
                )
        if acted:
            self.clock.advance(slowest)
        return acted

    def _complaint_runs(self, complaint_id: str) -> list[str]:
        with self._sys() as conn:
            rows = conn.execute(
                "select run_id from workflow_run where context -> 'event' ->> 'complaint_id' = %s",
                (complaint_id,),
            ).fetchall()
        return [str(r["run_id"]) for r in rows]

    def _advance_timers(self) -> bool:
        ids = self._all_run_ids()
        if not ids:
            return False
        with self._sys() as conn:
            row = conn.execute(
                "select min(wait_until) as t from step_run where run_id = any(%s) and state = 'waiting' and wait_until is not null and wait_until > %s",
                (ids, self.clock.now()),
            ).fetchone()
        if row is None or row["t"] is None:
            return False
        target = row["t"] + timedelta(minutes=1)
        if target - self.clock.now() > timedelta(days=120):
            return False
        self.clock.advance(target - self.clock.now())
        self.timer_advances += 1
        return True

    def _settle(self, rounds: int = 40, *, timers: bool = True) -> None:
        """Run the engine and play the humans until nothing moves. With `timers`, jump the clock
        to the next waiting timer too; without, stop at the point where a person is expected."""
        for _ in range(rounds):
            self._drain()
            if self._act_on_open_tasks():
                continue
            self._drain()
            if not timers or not self._advance_timers():
                break
        self._note_finished()

    # ---- families ----------------------------------------------------------------------------
    def run_onboarding(self, n: int) -> None:
        if n <= 0:
            return
        mod = self.k.registry.load_module("onboarding", "api.py")
        hr = self._hr()
        joiners = self._make_joiners(n)
        self.echo(f"onboarding: {n} journeys")
        for emp_id in joiners:
            r = mod.start_journey(mod.StartIn(emp_id=emp_id, candidate_notice_days=0), hr, self.k)
            self._note_started("onboarding", list(r["started_runs"]), emp_id)
        self._drain()
        self.clock.advance(self.latency.get("candidate", timedelta(days=2)))
        for emp_id in joiners:
            p = self._principal(emp_id)
            docs = [mod.DocumentIn(**d) for d in self._docs_for(emp_id)]
            mod.submit_documents(emp_id, mod.DocumentsIn(documents=docs, consent=True), p, self.k)
            self.human_actions += 1
        self._settle(timers=False)
        self.clock.advance(self.latency.get("candidate", timedelta(days=2)))
        for emp_id in joiners:
            try:
                mod.acknowledge(
                    emp_id, mod.AckIn(policies=POLICIES), self._principal(emp_id), self.k
                )
                self.human_actions += 1
            except Exception as exc:  # noqa: BLE001
                self.echo(f"  ack for {emp_id} refused: {str(exc)[:60]}")
        self._settle(timers=False)
        self.clock.advance(timedelta(days=31))
        self._drain()
        for emp_id in joiners:
            try:
                mod.checkin(
                    emp_id,
                    mod.CheckinIn(
                        reply="Settling in well, the team is helpful and the laptop arrived on time."
                    ),
                    self._principal(emp_id),
                    self.k,
                )
                self.human_actions += 1
            except Exception as exc:  # noqa: BLE001
                self.echo(f"  check-in for {emp_id} refused: {str(exc)[:60]}")
        self._settle()

    def run_exit(self, n: int) -> None:
        if n <= 0:
            return
        mod = self.k.registry.load_module("exit", "api.py")
        subjects = self._active_subjects(n)
        self.echo(f"exit: {len(subjects)} resignations")
        today = self.clock.now().date()
        for emp_id in subjects:
            p = self._principal(emp_id)
            early = self.rng.random() < 0.4
            r = mod.file_resignation(
                self.k,
                p,
                emp_id,
                requested_last_working_day=(today + timedelta(days=12)) if early else None,
                reason_category=self.rng.choice(
                    ["better_offer", "personal", "relocation", "higher_studies"]
                ),
            )
            self._note_started("exit", list(r["started_runs"]), emp_id)
        self._settle(timers=False)
        for emp_id in subjects:
            try:
                mod.interview(
                    emp_id,
                    mod.InterviewIn(answers="Growth was slow but the team was supportive."),
                    self._principal(emp_id),
                    self.k,
                )
                self.human_actions += 1
            except Exception:  # noqa: BLE001 - interview flow may not have started for failed runs
                pass
        for _ in range(12):
            self._settle()
            ids = self.families["exit"].run_ids
            with self._sys() as conn:
                open_n = conn.execute(
                    "select count(*) as n from workflow_run where run_id = any(%s) and state in ('running','waiting','paused')",
                    (ids,),
                ).fetchone()["n"]
            if not open_n:
                break
            self.clock.advance(timedelta(days=7))
        self._note_finished()

    def run_leave(self, n: int) -> None:
        if n <= 0:
            return
        mod = self.k.registry.load_module("leave", "api.py")
        subjects = self._active_subjects(n, with_replacement=True)
        self.echo(f"leave: {n} requests")
        cal = self.k.calendar
        today = self.clock.now().date()
        for i, emp_id in enumerate(subjects):
            p = self._principal(emp_id)
            roll = self.rng.random()
            if roll < 0.7:
                lt, days, lead = "CL", self.rng.randint(1, 2), self.rng.randint(5, 20)
            elif roll < 0.85:
                lt, days, lead = (
                    "EL",
                    self.rng.randint(4, 6),
                    self.rng.randint(1, 5),
                )  # short notice, long
            elif roll < 0.95:
                lt, days, lead = "EL", self.rng.randint(2, 3), self.rng.randint(10, 25)
            else:
                lt, days, lead = "SL", self.rng.randint(1, 3), 0
            start: date = cal.next_working_day(today + timedelta(days=lead), inclusive=True)
            end: date = cal.add_working_days(start, days - 1) if days > 1 else start
            try:
                r = mod.request_leave_for(self.k, p, emp_id, lt, start, end, f"benchmark #{i + 1}")
                self._note_started("leave", list(r["started_runs"]), emp_id)
            except Exception as exc:  # noqa: BLE001
                self.echo(f"  leave for {emp_id} refused: {str(exc)[:60]}")
        self._settle(timers=False)

    def run_helpdesk(self, n: int) -> None:
        if n <= 0:
            return
        mod = self.k.registry.load_module("helpdesk", "api.py")
        hcfg = self.cfg.get("helpdesk") or {}
        distinct = max(1, min(int(hcfg.get("distinct_questions", 40)), len(QUESTIONS)))
        repeat_share = float(hcfg.get("repeat_share", 0.6))
        bank = QUESTIONS[:distinct]
        subjects = self._active_subjects(n, with_replacement=True)
        self.echo(f"helpdesk: {n} questions ({distinct} distinct)")
        # Questions arrive over a working day, not all at once: ask them in waves and let
        # each wave finish before the next, so a repeat can hit the answer cache the way it
        # would in production. One wave is about a tenth of the batch.
        asked: list[str] = []
        seen: set[tuple[str, str]] = set()
        wave = max(1, n // 10)
        for i, emp_id in enumerate(subjects):
            if asked and self.rng.random() < repeat_share:
                q = self.rng.choice(asked)
            else:
                q = self.rng.choice(bank)
            if (emp_id, q) in seen:
                # the same person asking the identical question again is a replay to the
                # engine (idempotency), not a new request: pick a question they have not asked
                fresh = [x for x in bank if (emp_id, x) not in seen]
                if not fresh:
                    continue
                q = self.rng.choice(fresh)
            seen.add((emp_id, q))
            asked.append(q)
            p = self._principal(emp_id)
            try:
                r = mod.ask_question(self.k, p, q, "web", record_message=False)
                if r.get("kind") == "complaint":
                    # a complaint starts the id-only routing workflow instead of an answer
                    self._note_started("helpdesk", self._complaint_runs(r["complaint_id"]), emp_id)
                else:
                    self._note_started("helpdesk", list(r.get("started_runs") or []), emp_id)
            except Exception as exc:  # noqa: BLE001
                self.echo(f"  question for {emp_id} refused: {str(exc)[:60]}")
            if (i + 1) % wave == 0:
                self._settle(timers=False)
                self.clock.advance("PT30M")
        self._settle(timers=False)

    # ---- run and measure ---------------------------------------------------------------------
    def run(self) -> dict[str, Any]:
        self.k.engine.clock = self.clock
        self.k.tasks.clock = self.clock
        mock_faults_before = self._mock_fault_count()
        try:
            if self.mocks is not None:
                self.mocks.FAULTS["rate"] = self.fault_rate
            self.run_onboarding(self.sizes["onboarding"])
            self.run_exit(self.sizes["exit"])
            self.run_leave(self.sizes["leave"])
            self.run_helpdesk(self.sizes["helpdesk"])
            self._settle()
        finally:
            if self.mocks is not None:
                self.mocks.FAULTS["rate"] = 0.0
            self.k.engine.clock, self.k.tasks.clock = self._saved
        return self.collect(mock_faults_before)

    def _mock_fault_count(self) -> int:
        if self.mocks is None:
            return 0
        return sum(1 for c in self.mocks.CALLS if c.get("fault"))

    def collect(self, mock_faults_before: int = 0) -> dict[str, Any]:
        results: dict[str, Any] = {
            "tag": self.tag,
            "seed": self.seed,
            "scripted": self.scripted,
            "fault_rate": self.fault_rate,
            "sizes_requested": self.sizes,
            "hardware_profile": self.k.settings.hardware_profile,
            "started_at": self.started_at.isoformat(),
            "ended_at": datetime.now().astimezone().isoformat(),
            "git_sha": git_sha(),
            "human_actions_played": self.human_actions,
            "timer_advances": self.timer_advances,
            "stuck_steps_left_open": self.stuck_steps,
            "clock_skew_days": round(self.clock.offset.total_seconds() / 86400, 2),
            "faults_injected": {
                "connector": self._mock_fault_count() - mock_faults_before,
                "model": sum(i.injected for i in self.injectors),
            },
            "families": {},
        }
        with self._sys() as conn:
            for fam in FAMILIES:
                f = self.families[fam]
                elapsed = {
                    rid: (f.ended_clock[rid] - f.started_clock[rid]).total_seconds()
                    for rid in f.run_ids
                    if rid in f.ended_clock and rid in f.started_clock
                }
                results["families"][fam] = family_metrics(conn, f.run_ids, elapsed)
            results["projection"] = projection(results, self.cfg)
            results["modelled"] = self._modelled()
            results["run_ids"] = {fam: self.families[fam].run_ids for fam in FAMILIES}
        return to_jsonable(results)

    def _modelled(self) -> dict[str, Any]:
        return modelled_from_config(self.cfg)


def persist(k: Any, results: dict[str, Any], config: dict[str, Any]) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"{results['tag']}.json"
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    slim = {k_: v for k_, v in results.items() if k_ != "run_ids"}
    with k.db.tx(ctx=DbContext.system()) as conn:
        conn.execute(
            """insert into benchmark_run(tag, started_at, ended_at, hardware_profile, scripted, fault_rate, sizes, config, results, git_sha)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               on conflict (tag) do update set ended_at = excluded.ended_at, results = excluded.results""",
            (
                results["tag"],
                results["started_at"],
                results["ended_at"],
                results["hardware_profile"],
                results["scripted"],
                results["fault_rate"],
                json.dumps(results["sizes_requested"]),
                json.dumps(to_jsonable(config)),
                json.dumps(slim),
                results.get("git_sha") or None,
            ),
        )
    return out


def summary_lines(results: dict[str, Any]) -> list[str]:
    """A plain-text table of the headline numbers."""
    lines = [
        f"benchmark {results['tag']}  scripted={results['scripted']}  fault_rate={results['fault_rate']}  "
        f"profile={results['hardware_profile']}  faults injected: {results['faults_injected']}",
        f"{'family':<11}{'runs':>6}{'done':>6}{'INR median':>12}{'INR mean':>10}{'INR p95':>9}{'no back office':>16}{'no human':>10}{'escal.':>8}{'reserved':>10}{'calls':>7}{'model esc.':>12}{'esc. INR':>10}",
    ]
    for fam, m in results["families"].items():
        if not m.get("runs"):
            lines.append(f"{fam:<11}{0:>6}")
            continue
        c = m["cost_inr"]
        a = m["automation"]
        e = m["escalation"]
        pct = lambda v: "   –" if v is None else f"{100 * v:5.1f}%"  # noqa: E731
        lines.append(
            f"{fam:<11}{m['runs']:>6}{m['completed']:>6}{c['median']:>12.4f}{c['mean']:>10.4f}{c['p95']:>9.4f}"
            f"{pct(a['no_back_office_touch']):>16}{pct(a['no_human_touch']):>10}{pct(e['rate']):>8}{pct(e['reserved_rate']):>10}{m['model_calls']:>7}"
            f"{pct(m.get('model_escalation_rate')):>12}{float(m.get('model_escalation_cost_inr') or 0):>10.4f}"
        )
    p = results["projection"]
    lines.append(
        f"monthly projection at {p['members']} members: INR {p['total_measured_inr_per_month']:.2f} measured "
        f"(INR {p['total_list_price_inr_per_month']:.2f} at list price), fixed INR {sum(p['fixed_inr_per_month'].values()):.0f}"
    )
    return lines
