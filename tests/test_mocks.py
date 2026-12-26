"""Mock systems: idempotency and fault injection behave as the engine assumes."""

from __future__ import annotations

import pytest

from peopleos.kernel.connectors.base import ConnectorError, HttpConnector
from peopleos.kernel.registry.models import ConnectorDef


@pytest.fixture
def conn(mocks_client):
    mocks_client.post("/_reset")
    return HttpConnector(
        ConnectorDef(name="it_mock", kind="mock", owner_role="it_owner"), client=mocks_client
    )


def test_ensure_creates_once_then_finds(conn, mocks_client):
    a = conn.ensure("it/accounts", "E1", {"name_token": "EMP_000001"}, "idem-1")
    b = conn.ensure("it/accounts", "E1", {"name_token": "EMP_000001"}, "idem-2")
    assert a.created and b.status == "exists"
    assert len(mocks_client.get("/it/accounts").json()) == 1


def test_duplicate_fault_is_healed_by_ensure(conn, mocks_client):
    mocks_client.post("/_faults", json={"rate": 1.0, "modes": ["duplicate"]})
    with pytest.raises(ConnectorError) as exc:
        conn.ensure("it/accounts", "E2", {"name_token": "EMP_000002"}, "idem-3")
    assert exc.value.retryable
    mocks_client.post("/_faults", json={"rate": 0.0})
    again = conn.ensure("it/accounts", "E2", {"name_token": "EMP_000002"}, "idem-3")
    assert again.status == "exists", "the lost reply did not create a second account"
    assert len(mocks_client.get("/it/accounts").json()) == 1


def test_500_is_retryable_and_4xx_is_not(conn, mocks_client):
    mocks_client.post("/_faults", json={"rate": 1.0, "modes": ["500"]})
    with pytest.raises(ConnectorError) as exc:
        conn.get("it/accounts", "E9")
    assert exc.value.retryable and exc.value.status == 500
    mocks_client.post("/_faults", json={"rate": 0.0})
    with pytest.raises(ConnectorError) as exc2:
        conn.call("POST", "/payroll/fnf/nothing/release", None, "idem")
    assert not exc2.value.retryable and exc2.value.status == 403


def test_payroll_release_demands_a_human_approval_reference(conn, mocks_client):
    conn.ensure("payroll/fnf", "E5", {"amount_inr": 1000}, "idem-5")
    with pytest.raises(ConnectorError):
        conn.call("POST", "/payroll/fnf/E5/release", None, "idem-6")
    out = conn.call(
        "POST",
        "/payroll/fnf/E5/release",
        None,
        "idem-6",
        headers={"X-Approved-By": "E10002", "X-Approval-Id": "7"},
    )
    assert out["status"] == "released" and out["released_by"] == "E10002"
