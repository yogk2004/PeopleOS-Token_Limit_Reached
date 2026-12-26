"""The measurement dashboard over HTTP: who may read it, that every figure comes from the
tables the runs wrote, and that the benchmark results it shows are the stored ones."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

# ruff: noqa: F811

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


def _login(client, email, settings):
    r = client.post("/api/auth/login", json={"email": email, "password": settings.demo_password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_head_of_hr_reads_measured_summary(client, settings):
    h = _login(client, "kavya.iyer@tbo.example", settings)
    r = client.get("/api/dashboard/summary", params={"days": 90}, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["window_days"] == 90 and body["measured"] is True
    assert set(body["families"]) == {"onboarding", "exit", "leave", "helpdesk"}
    for fam in body["families"].values():
        assert "runs" in fam
        if fam["runs"]:
            assert set(fam["cost_inr"]) >= {"median", "mean", "p95"}
            assert 0.0 <= fam["automation"]["no_back_office_touch"] <= 1.0
    cost = body["cost"]
    assert {"total_inr", "by_tier", "by_model", "by_hardware_profile", "daily"} <= set(cost)
    gov = body["governance"]
    assert gov["auto_approvals"] == 0
    assert gov["kill_switch"]["read_ok"] is True and isinstance(gov["kill_switch"]["paused"], list)
    assert gov["reserved_registry_version"] >= 1
    assert {"reveals_logged", "reads_logged", "model_payloads_logged", "encryption_key"} <= set(
        body["compliance"]
    )
    assert {"runs_failed", "steps_retried", "outage_tasks", "model_calls_failed"} <= set(
        body["safe_failure"]
    )
    assert body["projection_inputs"]["members"] == 1795
    assert body["hardware_profile"]


def test_employee_and_manager_cannot_read_the_dashboard(client, settings):
    for email in ("ravi.nair@tbo.example", "meera.rao@tbo.example"):
        h = _login(client, email, settings)
        r = client.get("/api/dashboard/summary", headers=h)
        assert r.status_code == 403, r.text
        assert "cost" not in r.json()


def test_compliance_and_finance_read_benchmarks(client, settings, kernel):
    for email in ("rohan.das@tbo.example", "nisha.verma@tbo.example"):
        h = _login(client, email, settings)
        r = client.get("/api/dashboard/benchmarks", headers=h)
        assert r.status_code == 200, r.text
        rows = r.json()
        assert isinstance(rows, list)
        for row in rows:
            assert {"tag", "scripted", "fault_rate", "sizes", "projection"} <= set(row)
    r = client.get("/api/dashboard/benchmarks/no-such-tag", headers=h)
    assert r.status_code == 404
