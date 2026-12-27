"""HTTP surface: login, inbox, step-up, decide, runs, audit, controls, failure shield."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from peopleos.kernel.db import DbContext
from peopleos.kernel.principal import Principal

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


def _login(client, email, settings):
    r = client.post("/api/auth/login", json={"email": email, "password": settings.demo_password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_health_and_login(client, settings):
    h = client.get("/api/health").json()
    assert h["ok"] and "demo.provision" in h["workflows"]
    bad = client.post(
        "/api/auth/login", json={"email": "kavya.iyer@tbo.example", "password": "nope"}
    )
    assert bad.status_code == 401
    hdr = _login(client, "kavya.iyer@tbo.example", settings)
    me = client.get("/api/auth/me", headers=hdr).json()
    assert me["name"] == "Kavya Iyer" and "hr_head" in me["roles"]
    assert client.get("/api/auth/me").status_code == 401


def test_reserved_flow_over_http(client, kernel, settings, people):
    neha = people["neha.kapoor"]
    ravi_h = _login(client, "ravi.nair@tbo.example", settings)
    r = client.post(
        "/api/runs",
        json={
            "workflow": "demo.resignation",
            "subject_type": "employee",
            "inputs": {"resignation_date": "2026-04-01"},
        },
        headers=ravi_h,
    )
    assert r.status_code == 200, r.text
    run_id = r.json()["run_id"]
    kernel.engine.run_until_idle()
    meera_h = _login(client, "meera.rao@tbo.example", settings)
    inbox = client.get("/api/tasks", headers=meera_h).json()
    task = next(t for t in inbox if t["run_id"] == run_id)
    assert task["decision_id"] == "resignation.accept"
    # the subject cannot see the approver's private step-up, cannot decide
    assert (
        client.post(
            f"/api/tasks/{task['task_id']}/decide", json={"decision": "approved"}, headers=ravi_h
        ).status_code
        == 403
    )
    # approver without step-up
    no_su = client.post(
        f"/api/tasks/{task['task_id']}/decide", json={"decision": "approved"}, headers=meera_h
    )
    assert no_su.status_code == 401
    su = client.post(
        "/api/auth/step-up",
        json={"password": settings.demo_password, "task_id": task["task_id"]},
        headers=meera_h,
    )
    assert su.status_code == 200
    ok = client.post(
        f"/api/tasks/{task['task_id']}/decide",
        json={"decision": "approved", "reason": "ok", "step_up_token": su.json()["step_up_token"]},
        headers=meera_h,
    )
    assert ok.status_code == 200 and ok.json()["assignee_user_id"] == neha.user_id
    neha_h = _login(client, "neha.kapoor@tbo.example", settings)
    su2 = client.post(
        "/api/auth/step-up",
        json={"password": settings.demo_password, "task_id": task["task_id"]},
        headers=neha_h,
    ).json()
    done = client.post(
        f"/api/tasks/{task['task_id']}/decide",
        json={"decision": "approved", "step_up_token": su2["step_up_token"]},
        headers=neha_h,
    )
    assert done.status_code == 200 and done.json()["status"] == "approved"
    kernel.engine.run_until_idle()
    detail = client.get(f"/api/runs/{run_id}", headers=ravi_h).json()
    assert detail["run"]["state"] == "completed"
    assert any(a["action"] == "task.decided" for a in detail["audit"])
    # a stranger cannot read this run
    pooja_h = _login(client, "pooja.desai@tbo.example", settings)
    assert client.get(f"/api/runs/{run_id}", headers=pooja_h).status_code == 403
    verify = client.get(
        "/api/audit/verify", headers=_login(client, "kavya.iyer@tbo.example", settings)
    ).json()
    assert verify["ok"]


def test_agent_token_cannot_use_human_endpoints(client, kernel, settings):
    from peopleos.kernel.identity.auth import mint_agent_token

    with kernel.db.tx(ctx=DbContext.system()) as conn:
        tok = mint_agent_token(conn, "agent:concierge", settings.secret_key)
    r = client.get("/api/tasks", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403


def test_controls_require_hr_head(client, kernel, settings):
    ravi_h = _login(client, "ravi.nair@tbo.example", settings)
    assert (
        client.post(
            "/api/controls", json={"paused": True, "reason": "x"}, headers=ravi_h
        ).status_code
        == 403
    )
    kavya_h = _login(client, "kavya.iyer@tbo.example", settings)
    assert (
        client.post(
            "/api/controls", json={"paused": True, "reason": "drill"}, headers=kavya_h
        ).status_code
        == 200
    )
    try:
        assert any(c["paused"] for c in client.get("/api/controls", headers=kavya_h).json())
        blocked = client.post(
            "/api/runs", json={"workflow": "demo.child", "subject_type": "employee"}, headers=ravi_h
        )
        assert blocked.status_code == 403
    finally:
        client.post("/api/controls", json={"paused": False, "reason": ""}, headers=kavya_h)


def test_lifting_the_kill_switch_resumes_parked_runs_from_the_same_step(
    client, kernel, settings, people
):
    kavya_h = _login(client, "kavya.iyer@tbo.example", settings)
    pooja = people["pooja.desai"]
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.provision",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=pooja.emp_id,
        )
    try:
        assert (
            client.post(
                "/api/controls", json={"paused": True, "reason": "drill"}, headers=kavya_h
            ).status_code
            == 200
        )
        kernel.engine.run_until_idle()
        with kernel.db.tx(ctx=DbContext.system()) as conn:
            st = kernel.engine.status(conn, run_id)
        assert st.state == "paused"
        parked = [s["step_id"] for s in st.steps if s["state"] == "paused"]
        assert parked, "the first write step parks while everything is paused"
        lifted = client.post("/api/controls", json={"paused": False, "reason": ""}, headers=kavya_h)
        assert lifted.status_code == 200 and lifted.json()["resumed_runs"] >= 1
        kernel.engine.run_until_idle()
        with kernel.db.tx(ctx=DbContext.system()) as conn:
            st = kernel.engine.status(conn, run_id)
        assert st.state == "completed"
        assert all(st.step(sid)["state"] == "done" for sid in parked), "same step, not a restart"
    finally:
        client.post("/api/controls", json={"paused": False, "reason": ""}, headers=kavya_h)


def test_failure_shield_when_database_is_down(kernel, settings, monkeypatch):
    from peopleos.api.app import create_app
    from peopleos.kernel.errors import DatabaseUnavailable

    app = create_app()
    c = TestClient(app)

    def down(*a, **k):
        raise DatabaseUnavailable(DatabaseUnavailable.friendly)

    monkeypatch.setattr(kernel.db, "tx", down)
    r = c.post("/api/auth/login", json={"email": "x@tbo.example", "password": "y"})
    assert r.status_code == 503 and "docker compose up -d db" in r.json()["message"]


def test_principal_db_context_scopes_agent_to_the_person(people):
    ravi = people["ravi.nair"]
    agent = Principal.agent("agent:concierge", ("chat:read",), acting_for=ravi)
    ctx = agent.to_db_context()
    assert (
        ctx.user_id == ravi.user_id
        and ctx.roles == ravi.roles
        and ctx.acting_for == "agent:concierge"
    )
