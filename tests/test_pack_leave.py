"""Leave pack: rules decide; the manager taps once; over-entitlement is reserved for the policy owner."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

from peopleos.kernel.db import DbContext
from peopleos.kernel.identity.auth import step_up

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


def _login(client, email, settings):
    r = client.post("/api/auth/login", json={"email": email, "password": settings.demo_password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _sys(kernel):
    return kernel.db.tx(ctx=DbContext.system())


def _status(kernel, run_id):
    with _sys(kernel) as conn:
        return kernel.engine.status(conn, run_id)


def _steps(st):
    return [(s["step_id"], s["state"], (s.get("error") or "")[:80]) for s in st.steps]


def _open_tasks(kernel, run_id):
    with _sys(kernel) as conn:
        return [
            dict(r)
            for r in conn.execute(
                "select * from human_task where run_id = %s and status = 'open' order by created_at",
                (run_id,),
            ).fetchall()
        ]


def _holidays() -> set[date]:
    path = Path(__file__).resolve().parent.parent / "companies" / "tbo" / "holidays.yaml"
    return {h["date"] for h in yaml.safe_load(path.read_text(encoding="utf-8"))["holidays"]}


def _next_monday(d: date, weeks_ahead: int) -> date:
    """A Monday about `weeks_ahead` weeks out whose Monday-to-Friday has no public holiday,
    so working-day counts do not depend on the date the suite runs."""
    base = d + timedelta(days=7 * weeks_ahead)
    monday = base + timedelta(days=(7 - base.weekday()) % 7 or 7)
    holidays = _holidays()
    while any(monday + timedelta(days=i) in holidays for i in range(5)):
        monday += timedelta(days=7)
    return monday


def _request(client, headers, leave_type, start: date, days: int, reason="family"):
    r = client.post(
        "/api/leave/request",
        json={
            "leave_type": leave_type,
            "from_date": start.isoformat(),
            "to_date": (start + timedelta(days=days - 1)).isoformat(),
            "reason": reason,
        },
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return r.json()["started_runs"][0]


def test_within_balance_is_approved_by_rule_with_no_human(
    kernel, client, settings, people, scripted
):
    ravi = people["ravi.nair"]
    h = _login(client, "ravi.nair@tbo.example", settings)
    before = client.get("/api/leave/balance", headers=h).json()
    assert before["emp_id"] == ravi.emp_id and before["entitlements"]["EL"] == 18
    assert before["balances"]["EL"] >= 2, before
    start = _next_monday(scripted.clock.now().date(), 3)
    run_id = _request(client, h, "EL", start, 2, reason="cousin's wedding, call 98765 43210")
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed", _steps(st)
    assert st.step("check")["output"]["decision"] == "auto_approve_by_rule"
    assert st.step("manager_review")["state"] == "skipped"
    assert st.step("exception")["state"] == "skipped"
    post = st.step("post")["output"]
    assert post["posted"] and post["days"] == -2 and post["employee_told"] and post["manager_told"]
    assert st.human_touch is False and st.cost_inr == 0, "rules only: no model, no human"
    after = client.get("/api/leave/balance", headers=h).json()
    assert after["balances"]["EL"] == before["balances"]["EL"] - 2
    with _sys(kernel) as conn:
        row = conn.execute(
            "select days, entry_kind, status, note from leave_ledger where run_id = %s", (run_id,)
        ).fetchone()
        ctx = conn.execute(
            "select context from workflow_run where run_id = %s", (run_id,)
        ).fetchone()["context"]
    assert row["days"] == -2 and row["entry_kind"] == "request" and row["status"] == "approved"
    assert "98765" not in str(ctx) and "[PHONE_IN]" in ctx["vars"]["request"]["reason"]
    mine = client.get("/api/leave/requests", headers=h).json()["requests"]
    assert any(x["run_id"] == run_id and x["decision"] == "auto_approve_by_rule" for x in mine)


def test_short_notice_long_leave_is_the_managers_one_tap(
    kernel, client, settings, people, scripted
):
    meera = people["meera.rao"]
    h = _login(client, "ravi.nair@tbo.example", settings)
    today = scripted.clock.now().date()
    start = today + timedelta(days=(7 - today.weekday()) % 7 or 7)  # next Monday, under 7 days
    while (start - today).days >= 7:
        start -= timedelta(days=7)
    if start <= today:
        start = today + timedelta(days=1)
    run_id = _request(client, h, "EL", start, 5)
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.step("check")["output"]["decision"] == "manager_review", st.step("check")["output"]
    assert st.step("manager_review")["state"] == "human", _steps(st)
    (task,) = _open_tasks(kernel, run_id)
    assert task["assignee_user_id"] == meera.user_id and task["decision_id"] is None
    with _sys(kernel) as conn:
        kernel.tasks.decide(conn, task["task_id"], meera, "approved", "fine with me")
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed", _steps(st)
    assert st.step("manager_review")["human_touch_kind"] == "manager_confirm"
    assert st.human_touch is True and st.back_office_touch is False
    assert st.step("post")["output"]["posted"] is True


def test_over_entitlement_is_reserved_for_the_policy_owner(
    kernel, client, settings, people, scripted
):
    kavya = people["kavya.iyer"]
    h = _login(client, "asha.pillai@tbo.example", settings)
    bal = client.get("/api/leave/balance", headers=h).json()["balances"]["CL"]
    start = _next_monday(scripted.clock.now().date(), 4)
    run_id = _request(client, h, "CL", start, int(bal) + 10)
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.step("check")["output"]["decision"] == "exception", st.step("check")["output"]
    (task,) = _open_tasks(kernel, run_id)
    assert task["decision_id"] == "policy.exception" and task["action"] == "leave.over_entitlement"
    assert task["assignee_user_id"] == kavya.user_id, "the leave policy owner is the HR head"
    assert task["context"]["step_up_required"] is True
    with _sys(kernel) as conn:
        tok, _ = step_up(conn, kavya, settings.demo_password, task["task_id"])
        kernel.tasks.decide(
            conn, task["task_id"], kavya, "approved", "medical", step_up_token_id=tok
        )
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed", _steps(st)
    post = st.step("post")["output"]
    assert post["excess_days"] > 0 and post["balance_after"] < 0
    assert st.step("exception")["human_touch_kind"] == "reserved"
    with _sys(kernel) as conn:
        ra = conn.execute(
            "select action, approved_by from reserved_action where run_id = %s", (run_id,)
        ).fetchone()
        note = conn.execute(
            "select note from leave_ledger where run_id = %s", (run_id,)
        ).fetchone()["note"]
    assert ra["action"] == "leave.over_entitlement" and ra["approved_by"] == kavya.user_id
    assert "without pay" in note

    # the same exception rejected: nothing is posted, the employee is told
    run2 = _request(client, h, "CL", _next_monday(scripted.clock.now().date(), 6), 20)
    kernel.engine.run_until_idle()
    (task2,) = _open_tasks(kernel, run2)
    with _sys(kernel) as conn:
        tok, _ = step_up(conn, kavya, settings.demo_password, task2["task_id"])
        kernel.tasks.decide(conn, task2["task_id"], kavya, "rejected", "no", step_up_token_id=tok)
    kernel.engine.run_until_idle()
    st2 = _status(kernel, run2)
    assert st2.state == "completed" and st2.step("declined")["state"] == "done", _steps(st2)
    assert st2.step("post") is None
    with _sys(kernel) as conn:
        assert (
            conn.execute(
                "select count(*) as n from leave_ledger where run_id = %s", (run2,)
            ).fetchone()["n"]
            == 0
        )


def test_sick_leave_beyond_two_days_waits_for_a_certificate(
    kernel, client, settings, people, scripted
):
    karan = people["karan.malhotra"]
    h = _login(client, "karan.malhotra@tbo.example", settings)
    start = _next_monday(scripted.clock.now().date(), 0)  # Monday to Wednesday: three working days
    run_id = _request(client, h, "SL", start, 3)
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.step("check")["output"]["sick_needs_certificate"] is True
    assert st.step("post")["output"]["posted"] is True, "approved on trust"
    assert st.step("certificate_wait")["state"] == "waiting", _steps(st)
    r = client.post(
        f"/api/leave/{karan.emp_id}/certificate", json={"note": "Dr. Rao, 2 days rest"}, headers=h
    )
    assert r.status_code == 200
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed", _steps(st)
    assert st.step("certificate_wait")["human_touch_kind"] == "employee"


def test_leave_api_guards(client, settings, people, scripted):
    ravi_h = _login(client, "ravi.nair@tbo.example", settings)
    meera_h = _login(client, "meera.rao@tbo.example", settings)
    asha = people["asha.pillai"]
    karan = people["karan.malhotra"]
    today = scripted.clock.now().date().isoformat()
    assert (
        client.post(
            "/api/leave/request",
            json={"leave_type": "EL", "from_date": today, "to_date": today, "emp_id": asha.emp_id},
            headers=ravi_h,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/leave/request",
            json={"leave_type": "XL", "from_date": today, "to_date": today},
            headers=ravi_h,
        ).status_code
        == 400
    )
    assert (
        client.get(f"/api/leave/balance?emp_id={karan.emp_id}", headers=ravi_h).status_code == 403
    )
    assert (
        client.get(f"/api/leave/balance?emp_id={karan.emp_id}", headers=meera_h).status_code == 200
    )
    assert client.get("/api/leave/balance").status_code == 401
