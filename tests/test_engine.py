"""Engine: governed flow end to end against the fixture pack and in-process mocks."""

from __future__ import annotations

import time
from typing import Any

import pytest

from peopleos.kernel.audit import verify
from peopleos.kernel.controls import set_control
from peopleos.kernel.db import DbContext
from peopleos.kernel.engine.executor import AgentResult
from peopleos.kernel.errors import PolicyDenied
from peopleos.kernel.identity.auth import AuthError, load_principal, step_up
from peopleos.kernel.principal import Principal

pytestmark = pytest.mark.db


class StubAgent:
    def __init__(self, confidence: float, output: dict[str, Any] | None = None) -> None:
        self.confidence = confidence
        self.output = output or {"verdict": "ok"}
        self.calls = 0

    def run(self, conn, **kw):
        self.calls += 1
        return AgentResult(
            output=dict(self.output),
            confidence=self.confidence,
            tier="T1",
            model="stub",
            provider="test",
            cost_inr=0.01,
        )


def _sys(kernel):
    return kernel.db.tx(ctx=DbContext.system())


def _reset_mocks(mocks_client):
    mocks_client.post("/_reset")


def _status(kernel, run_id):
    with _sys(kernel) as conn:
        return kernel.engine.status(conn, run_id)


def _open_tasks(kernel, run_id):
    with _sys(kernel) as conn:
        return [
            dict(r)
            for r in conn.execute(
                "select * from human_task where run_id = %s order by created_at", (run_id,)
            ).fetchall()
        ]


# ---- 1. event -> workflow -> connector, exactly once ------------------------------------------
def test_event_triggers_provisioning_and_is_idempotent(kernel, mocks_client, people):
    _reset_mocks(mocks_client)
    ravi = people["ravi.nair"]
    with _sys(kernel) as conn:
        runs = kernel.engine.ingest_event(
            conn, "demo.hired", {"emp_id": ravi.emp_id}, event_id="evt_test_hire_1"
        )
        dup = kernel.engine.ingest_event(
            conn, "demo.hired", {"emp_id": ravi.emp_id}, event_id="evt_test_hire_1"
        )
    assert len(runs) == 1 and dup == []
    kernel.engine.run_until_idle()
    st = _status(kernel, runs[0])
    assert st.state == "completed", [(s["step_id"], s["state"], s["error"]) for s in st.steps]
    assert st.step("create_account")["output"]["status"] == "created"
    assert st.step("hello")["output"]["greeting"].startswith("hello EMP_")
    assert not st.human_touch
    assert mocks_client.get(f"/it/accounts/{ravi.emp_id}").status_code == 200
    # re-executing the finished step is a no-op; re-ensuring finds the account instead of creating another
    with _sys(kernel) as conn:
        sr = conn.execute(
            "select step_run_id from step_run where run_id = %s and step_id = 'create_account'",
            (runs[0],),
        ).fetchone()
        kernel.engine.execute(conn, sr["step_run_id"])
        again = kernel.connectors.get("it_mock").ensure(
            "it/accounts", ravi.emp_id, {"name_token": "x"}, "another-key"
        )
    assert again.status == "exists"
    assert len(mocks_client.get("/it/accounts").json()) == 1
    with _sys(kernel) as conn:
        pdp_rows = conn.execute(
            "select count(*) as n from audit_event where run_id = %s and action like 'pdp:%%'",
            (runs[0],),
        ).fetchone()["n"]
        read_rows = conn.execute(
            "select count(*) as n from audit_event where run_id = %s and action = 'pdp:read:person'",
            (runs[0],),
        ).fetchone()["n"]
    assert pdp_rows >= 5 and read_rows >= 1, "every step, including the read, went through the PDP"


# ---- 2. failures retry, then open an outage task for the connector owner --------------------
def test_connector_failure_retries_then_escalates_to_owner(kernel, mocks_client, people):
    _reset_mocks(mocks_client)
    asha = people["asha.pillai"]
    mocks_client.post("/_faults", json={"rate": 1.0, "modes": ["500"]})
    with _sys(kernel) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.provision",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=asha.emp_id,
        )
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    step = st.step("create_account")
    assert step["state"] == "human" and step["attempt"] == 3, (
        step["state"],
        step["attempt"],
        step["error"],
    )
    tasks = _open_tasks(kernel, run_id)
    assert tasks and tasks[0]["kind"] == "outage"
    assert (
        tasks[0]["assignee_user_id"] == people["dev.khanna"].user_id
    )  # IT head owns the IT connector
    mocks_client.post("/_faults", json={"rate": 0.0})
    with _sys(kernel) as conn:
        kernel.tasks.resolve(
            conn, tasks[0]["task_id"], people["dev.khanna"], "retry", "mock recovered"
        )
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed"
    assert st.back_office_touch, "a human had to touch this run; the automation rate must say so"


# ---- 3. reserved decision: named humans, step-up, separation of duties, layer 3 ----------------
def test_reserved_resignation_needs_two_named_humans_with_step_up(kernel, settings, people):
    ravi, meera, neha, kavya = (
        people["ravi.nair"],
        people["meera.rao"],
        people["neha.kapoor"],
        people["kavya.iyer"],
    )
    with _sys(kernel) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.resignation",
            principal=ravi,
            subject_type="employee",
            subject_id=ravi.emp_id,
            inputs={"resignation_date": "2026-02-02"},
        )
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "waiting" and st.step("accept")["state"] == "human"
    assert st.step("notice")["output"]["notice_days"] == 30
    task = _open_tasks(kernel, run_id)[0]
    assert task["kind"] == "approval" and task["decision_id"] == "resignation.accept"
    assert task["assignee_user_id"] == meera.user_id, "reporting manager first"
    assert [c["user_id"] for c in task["chain"]] == [meera.user_id, neha.user_id], (
        "then the HR business partner"
    )
    assert task["requester_user_id"] == ravi.user_id and task["subject_user_id"] == ravi.user_id
    agent = Principal.agent("agent:concierge", ("workflow:start",))
    with _sys(kernel) as conn:
        with pytest.raises(PolicyDenied):
            kernel.tasks.decide(conn, task["task_id"], agent, "approved")
        with pytest.raises(PolicyDenied):
            kernel.tasks.decide(conn, task["task_id"], ravi, "approved")  # subject
        with pytest.raises(PolicyDenied):
            kernel.tasks.decide(conn, task["task_id"], kavya, "approved")  # not the named approver
        with pytest.raises(AuthError):
            kernel.tasks.decide(conn, task["task_id"], meera, "approved")  # no step-up
    with _sys(kernel) as conn:
        tok, _ = step_up(conn, meera, settings.demo_password, task["task_id"])
        kernel.tasks.decide(
            conn, task["task_id"], meera, "approved", "handover agreed", step_up_token_id=tok
        )
        t2 = kernel.tasks.get(conn, task["task_id"])
    assert (
        t2["status"] == "open"
        and t2["assignee_user_id"] == neha.user_id
        and t2["approvals_done"] == 1
    )
    with _sys(kernel) as conn:
        with pytest.raises(AuthError):
            kernel.tasks.decide(
                conn, task["task_id"], neha, "approved", step_up_token_id=tok
            )  # token already used, wrong user
        tok2, _ = step_up(conn, neha, settings.demo_password, task["task_id"])
        kernel.tasks.decide(conn, task["task_id"], neha, "approved", "ok", step_up_token_id=tok2)
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed", [(s["step_id"], s["state"], s["error"]) for s in st.steps]
    assert st.step("accept")["human_touch_kind"] == "reserved"
    with _sys(kernel) as conn:
        emp = conn.execute(
            "select status, last_working_day from employment where emp_id = %s and valid_to is null",
            (ravi.emp_id,),
        ).fetchone()
        ra = conn.execute(
            "select * from reserved_action where task_id = %s", (task["task_id"],)
        ).fetchone()
        chain = verify(conn)
    assert (
        emp["status"] == "on_notice"
        and str(emp["last_working_day"]) == st.step("notice")["output"]["earliest_lwd"]
    )
    assert ra["approved_by"] == neha.user_id and ra["action"] == "resignation.accept"
    assert chain.ok


def test_reserved_rejection_takes_the_on_reject_path(kernel, settings, people):
    karan, meera = people["karan.malhotra"], people["meera.rao"]
    with _sys(kernel) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.resignation",
            principal=karan,
            subject_type="employee",
            subject_id=karan.emp_id,
            inputs={"resignation_date": "2026-02-02"},
        )
    kernel.engine.run_until_idle()
    task = _open_tasks(kernel, run_id)[0]
    with _sys(kernel) as conn:
        tok, _ = step_up(conn, meera, settings.demo_password, task["task_id"])
        kernel.tasks.decide(
            conn, task["task_id"], meera, "rejected", "let's talk first", step_up_token_id=tok
        )
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed"
    assert st.step("withdrawn") is not None and st.step("withdrawn")["state"] == "done"
    assert st.step("apply") is None, "the state change never ran"
    with _sys(kernel) as conn:
        emp = conn.execute(
            "select status from employment where emp_id = %s and valid_to is null", (karan.emp_id,)
        ).fetchone()
    assert emp["status"] == "active"


# ---- 4. kill switch -------------------------------------------------------------------------
def test_kill_switch_pauses_writes_and_fails_closed(kernel, mocks_client, people, monkeypatch):
    _reset_mocks(mocks_client)
    pooja = people["pooja.desai"]
    with _sys(kernel) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.provision",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=pooja.emp_id,
        )
        set_control(conn, "all", "*", True, "incident drill", "test")
    kernel.kill_switch.invalidate()
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert (
        st.state == "paused"
        and st.steps[0]["state"] == "paused"
        and "incident drill" in st.steps[0]["error"]
    )
    assert mocks_client.get(f"/it/accounts/{pooja.emp_id}").status_code == 404
    # while paused, nothing new starts either: starting a run is a write
    with _sys(kernel) as conn:
        with pytest.raises(PolicyDenied):
            kernel.engine.start_run(
                conn,
                "demo.provision",
                principal=Principal.system(),
                subject_type="employee",
                subject_id=pooja.emp_id,
            )
        set_control(conn, "all", "*", False, "", "test")
    kernel.kill_switch.invalidate()
    with _sys(kernel) as conn:
        kernel.engine.resume_paused(conn, run_id, people["kavya.iyer"])
    # controls table unreadable => reads continue, writes fail closed
    from peopleos.kernel import controls as controls_mod

    def boom(self, conn):
        raise RuntimeError("controls table unreachable")

    monkeypatch.setattr(controls_mod.KillSwitch, "_load", boom)
    kernel.kill_switch.invalidate()
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.step("lookup")["state"] == "done", (
        "a read is not blocked by an unreadable control table"
    )
    assert st.state == "paused" and "fail closed" in (st.step("create_account")["error"] or "")
    assert mocks_client.get(f"/it/accounts/{pooja.emp_id}").status_code == 404
    monkeypatch.undo()
    kernel.kill_switch.invalidate()
    with _sys(kernel) as conn:
        kernel.engine.resume_paused(conn, run_id, people["kavya.iyer"])
    kernel.engine.run_until_idle()
    assert _status(kernel, run_id).state == "completed"


# ---- 5. parallel + wait + candidate touch --------------------------------------------------------
def test_parallel_join_then_wait_for_event(kernel, people):
    priya = people["priya.sharma"]
    with _sys(kernel) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.parallel_wait",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=priya.emp_id,
        )
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "waiting"
    assert (
        st.step("fanout")["state"] == "done"
        and st.step("b2")["output"]["greeting"] == "hello branch-b"
    )
    assert (
        st.step("docs")["state"] == "waiting"
        and st.step("docs")["wait_event"] == f"demo.docs:{priya.emp_id}"
    )
    with _sys(kernel) as conn:
        kernel.engine.ingest_event(conn, "demo.docs", {"emp_id": priya.emp_id, "files": 3})
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed"
    assert st.step("docs")["human_touch"] and st.step("docs")["human_touch_kind"] == "candidate"
    assert st.human_touch and not st.back_office_touch, "the candidate acted; no back office did"


def test_wait_timeout_opens_an_exception_task(kernel, people):
    suresh = people["suresh.iyengar"]
    with _sys(kernel) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.parallel_wait",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=suresh.emp_id,
        )
    kernel.engine.run_until_idle()
    # on the fast clock P2D is 0.17 s; once it has elapsed a tick fires the timer
    time.sleep(0.4)
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.step("docs")["state"] == "human"
    assert any(t["kind"] == "exception" for t in _open_tasks(kernel, run_id))


def test_resolving_a_timed_out_wait_moves_on_and_retry_rearms_it(kernel, people):
    """Found by the full-size benchmark: a timed-out wait that a person had marked resolved
    timed out again on resume and opened the same exception task once per resolution."""
    suresh = people["suresh.iyengar"]
    with _sys(kernel) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.parallel_wait",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=suresh.emp_id,
        )
    kernel.engine.run_until_idle()
    time.sleep(0.4)
    kernel.engine.run_until_idle()
    first = [t for t in _open_tasks(kernel, run_id) if t["kind"] == "exception"]
    assert len(first) == 1 and first[0]["status"] == "open"
    # "retry": the person gives the candidate more time, so the step waits again
    with _sys(kernel) as conn:
        owner = load_principal(conn, first[0]["assignee_user_id"])
        kernel.tasks.resolve(conn, first[0]["task_id"], owner, "retry", "asked for more time")
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.step("docs")["state"] == "waiting" and st.step("docs")["wait_until"] is not None
    time.sleep(0.4)
    kernel.engine.run_until_idle()
    tasks = [t for t in _open_tasks(kernel, run_id) if t["kind"] == "exception"]
    assert len(tasks) == 2 and tasks[1]["status"] == "open", "the second timeout asks once more"
    # "resolved": the matter is handled, the run goes on; no third task, ever
    with _sys(kernel) as conn:
        owner = load_principal(conn, tasks[1]["assignee_user_id"])
        kernel.tasks.resolve(conn, tasks[1]["task_id"], owner, "resolved", "documents came by post")
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed" and st.step("docs")["state"] == "done"
    assert st.step("docs")["human_touch"] is True
    after = [t for t in _open_tasks(kernel, run_id) if t["kind"] == "exception"]
    assert len(after) == 2 and all(t["status"] == "resolved" for t in after)


# ---- 6. agents: confidence gate ---------------------------------------------------------------
def test_low_confidence_agent_goes_to_a_human_and_high_confidence_does_not(kernel, people):
    imran = people["imran.qureshi"]
    low = StubAgent(0.4, {"verdict": "unsure"})
    kernel.engine.agent_runner = low
    with _sys(kernel) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.agent",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=imran.emp_id,
        )
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.step("verify")["state"] == "human" and float(
        st.step("verify")["confidence"]
    ) == pytest.approx(0.4)
    task = _open_tasks(kernel, run_id)[0]
    assert (
        task["kind"] == "review" and task["assignee_user_id"] == people["farhan.ali"].user_id
    )  # sales HR BP
    with _sys(kernel) as conn:
        kernel.tasks.decide(conn, task["task_id"], people["farhan.ali"], "approved", "checked")
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed" and st.step("verify")["output"]["human_confirmed"] is True
    assert float(st.cost_inr) == pytest.approx(0.01)
    kernel.engine.agent_runner = StubAgent(0.95)
    with _sys(kernel) as conn:
        run2 = kernel.engine.start_run(
            conn,
            "demo.agent",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=imran.emp_id,
        )
    kernel.engine.run_until_idle()
    st2 = _status(kernel, run2)
    assert st2.state == "completed" and not st2.human_touch


# ---- 7. PDP deny inside a run ---------------------------------------------------------------------
def test_agent_skill_declaring_p3_is_denied_and_flagged(kernel, people):
    ravi = people["ravi.nair"]
    with _sys(kernel) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.denied",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=ravi.emp_id,
        )
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "failed" and st.step("peek")["pdp_decision"]["rule"] == "agent.p3_never"
    tasks = _open_tasks(kernel, run_id)
    assert (
        tasks[0]["kind"] == "security"
        and tasks[0]["assignee_user_id"] == people["kavya.iyer"].user_id
    )


# ---- 8. subflows ---------------------------------------------------------------------------------
def test_subflow_completes_parent(kernel, people):
    with _sys(kernel) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.parent",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=people["ravi.nair"].emp_id,
        )
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed" and st.step("after")["output"] == {"parent_done": True}
    child_id = st.step("child")["output"]["child_run_id"]
    assert _status(kernel, child_id).state == "completed"


# ---- 9. no auto approval anywhere -------------------------------------------------------------------
def test_sweeper_reminds_and_escalates_but_never_approves(kernel, people):
    asha, kavya = people["asha.pillai"], people["kavya.iyer"]
    with _sys(kernel) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.resignation",
            principal=asha,
            subject_type="employee",
            subject_id=asha.emp_id,
            inputs={"resignation_date": "2026-03-02"},
        )
    kernel.engine.run_until_idle()
    task = _open_tasks(kernel, run_id)[0]
    time.sleep(0.15)  # PT24H reminder on the fast clock
    with _sys(kernel) as conn:
        first = kernel.tasks.sweep(conn)
    assert first["reminded"] + first["escalated"] >= 1
    time.sleep(0.5)  # PT48H on the fast clock
    with _sys(kernel) as conn:
        second = kernel.tasks.sweep(conn)
        t = kernel.tasks.get(conn, task["task_id"])
    assert first["escalated"] + second["escalated"] >= 1
    assert t["status"] == "open" and t["approvals_done"] == 0 and t["decided_by_user_id"] is None
    assert t["assignee_user_id"] == kavya.user_id, "escalation moves the question to the Head of HR"
    assert (
        t["context"]["sla"]["auto_approve"] == "never"
        and t["context"]["escalated"]["to"] == kavya.user_id
    )
    assert _status(kernel, run_id).state == "waiting"
