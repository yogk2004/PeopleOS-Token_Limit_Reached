"""People and governance over HTTP: row-level security, field masking, reveal with purpose,
the bulk-read alert (scenario 3) and the access matrix every role may read."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from peopleos.kernel.crypto.envelope import get_envelope
from peopleos.kernel.db import DbContext
from tests.test_pdp import sysconn  # noqa: F401 - fixture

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


def _sensitive(profile, field):
    return next(s for s in profile["sensitive"] if s["field"] == field)


def test_employee_sees_only_self_and_own_p3_masked(client, settings, people):
    ravi = people["ravi.nair"]
    h = _login(client, "ravi.nair@tbo.example", settings)
    listing = client.get("/api/people", headers=h).json()
    assert [r["emp_id"] for r in listing["rows"]] == [ravi.emp_id]
    assert listing["scope"] == "own_and_reports"
    me = client.get(f"/api/people/{ravi.emp_id}", headers=h).json()
    assert me["access"]["p3"] == "last4"
    phone = _sensitive(me, "person.phone")
    assert phone["present"] and phone["last4"] and len(phone["last4"]) == 4
    assert not phone["can_reveal"]
    # a colleague is neither visible in the list nor as a profile, and no field leaks
    karan = people["karan.malhotra"]
    r = client.get(f"/api/people/{karan.emp_id}", headers=h)
    assert r.status_code == 403
    assert "last4" not in r.text and karan.emp_id not in r.text
    # own reveal stays masked: the clear copy comes from a DSAR export, not the screen
    r = client.post(
        f"/api/people/{ravi.emp_id}/reveal",
        json={"field": "person.phone", "purpose": "checking my own number"},
        headers=h,
    )
    assert r.status_code == 403


def test_manager_sees_reports_p2_but_no_p3_at_all(client, settings, people):
    meera, ravi = people["meera.rao"], people["ravi.nair"]
    h = _login(client, "meera.rao@tbo.example", settings)
    listing = client.get("/api/people", headers=h).json()
    ids = {r["emp_id"] for r in listing["rows"]}
    assert meera.emp_id in ids and people["kavya.iyer"].emp_id not in ids
    found = client.get("/api/people", params={"q": "Ravi Nair"}, headers=h).json()["rows"]
    assert [r["emp_id"] for r in found] == [ravi.emp_id]
    assert all(
        r["manager_emp_id"] == meera.emp_id or r["emp_id"] == meera.emp_id for r in listing["rows"]
    )
    report = client.get(f"/api/people/{ravi.emp_id}", headers=h).json()
    assert report["title"] and report["access"]["rule"] == "reports"
    assert report["access"]["p3"] == "hidden"
    assert all(s["last4"] is None and not s["can_reveal"] for s in report["sensitive"])
    assert "monthly_gross_inr" not in report
    r = client.post(
        f"/api/people/{ravi.emp_id}/reveal",
        json={"field": "employment.monthly_gross_inr", "purpose": "salary review planning"},
        headers=h,
    )
    assert r.status_code == 403


def test_hr_sees_all_masked_and_reveals_with_a_logged_purpose(
    client, settings, people, kernel, sysconn
):
    ravi = people["ravi.nair"]
    h = _login(client, "arjun.mehta@tbo.example", settings)
    listing = client.get("/api/people", params={"limit": 10}, headers=h).json()
    assert listing["scope"] == "all" and len(listing["rows"]) == 10 and not listing["bulk_alert"]
    assert all("phone_enc" not in r and "phone_last4" not in r for r in listing["rows"])
    prof = client.get(f"/api/people/{ravi.emp_id}", headers=h).json()
    assert prof["access"]["p3"] == "last4" and _sensitive(prof, "person.phone")["can_reveal"]
    # purpose required
    r = client.post(
        f"/api/people/{ravi.emp_id}/reveal",
        json={"field": "person.phone", "purpose": ""},
        headers=h,
    )
    assert r.status_code == 400
    # the bank account is only revealable at the payroll or settlement step
    r = client.post(
        f"/api/people/{ravi.emp_id}/reveal",
        json={"field": "person.bank_account", "purpose": "just curious about it"},
        headers=h,
    )
    assert r.status_code == 403
    r = client.post(
        f"/api/people/{ravi.emp_id}/reveal",
        json={
            "field": "person.bank_account",
            "purpose": "final settlement transfer",
            "step_id": "exit.fnf_release",
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    enc = sysconn.execute(
        "select p.bank_account_enc as v from person p join employment e on e.person_id = p.person_id where e.emp_id = %s and e.valid_to is null",
        (ravi.emp_id,),
    ).fetchone()["v"]
    assert r.json()["value"] == get_envelope().decrypt(enc, sysconn)
    # the phone may be revealed at any step; the reveal is logged with the purpose and audited
    r = client.post(
        f"/api/people/{ravi.emp_id}/reveal",
        json={"field": "person.phone", "purpose": "call about joining documents"},
        headers=h,
    )
    assert r.status_code == 200 and r.json()["value"].startswith("+91")
    log = sysconn.execute(
        "select user_id, field, purpose from field_reveal_log order by id desc limit 1"
    ).fetchone()
    assert log["field"] == "person.phone" and "joining" in log["purpose"]
    audit = sysconn.execute(
        "select decision, output_summary from audit_event where actor_id = %s and action = 'pdp:read:person' order by seq desc limit 1",
        (log["user_id"],),
    ).fetchone()
    assert audit["decision"] == "ALLOW" and "reveal_logged" in str(audit["output_summary"])


def test_insider_over_reach_is_limited_alerted_and_audited(client, settings, kernel, sysconn):
    """Scenario 3: an HR user pulls many records. Row limits hold, the alert fires, audit shows it."""
    h = _login(client, "arjun.mehta@tbo.example", settings)
    before = sysconn.execute("select count(*) as n from alert where kind = 'bulk_read'").fetchone()[
        "n"
    ]
    r = client.get("/api/people", params={"limit": 500, "purpose": "export"}, headers=h).json()
    assert len(r["rows"]) == kernel.governance.bulk_row_limit == 50
    assert r["truncated"] and r["bulk_alert"]
    after = sysconn.execute("select count(*) as n from alert where kind = 'bulk_read'").fetchone()[
        "n"
    ]
    assert after == before + 1
    audit = sysconn.execute(
        "select output_summary from audit_event where action = 'pdp:read:person' order by seq desc limit 3"
    ).fetchall()
    assert any("bulk_read_alert" in str(a["output_summary"]) for a in audit)
    # browsing page after page trips the per-minute rate alert too
    for _ in range(5):
        client.get("/api/people", params={"limit": 50}, headers=h)
    rate = sysconn.execute(
        "select count(*) as n from alert where kind = 'bulk_read_rate' and ts > now() - interval '1 minute'"
    ).fetchone()["n"]
    assert rate >= 1
    rows_logged = sysconn.execute(
        "select coalesce(sum(row_count),0) as n from read_access_log where ts > now() - interval '1 minute'"
    ).fetchone()["n"]
    assert rows_logged >= 300


def test_tasks_only_role_cannot_browse_people(client, settings, people):
    h = _login(client, "dev.khanna@tbo.example", settings)
    r = client.get(f"/api/people/{people['ravi.nair'].emp_id}", headers=h)
    assert r.status_code == 403


def test_governance_matrix_is_readable_by_everyone(client, settings, kernel):
    h = _login(client, "ravi.nair@tbo.example", settings)
    g = client.get("/api/governance", headers=h).json()
    assert [s["state"] for s in g["lifecycle"]] == [
        "candidate",
        "offered",
        "preboarding",
        "active",
        "on_notice",
        "exited",
        "archived",
    ]
    assert all(s["what_happens"] for s in g["lifecycle"])
    assert g["lifecycle"][3]["count"] is None  # counts are for the all-scope roles
    assert "reserved_approve" in g["roles"]["agent"]["never"]
    assert g["you"]["roles"] == ["employee"] and "chat" in g["you"]["actions"]
    assert g["reserved"]["entries"] and g["reserved"]["version"] == kernel.reserved.version
    # the page reads the approver chain flat; every entry carries one (a list, maybe empty)
    assert all(isinstance(e["chain"], list) and e["mode"] for e in g["reserved"]["entries"])
    hr = client.get("/api/governance", headers=_login(client, "kavya.iyer@tbo.example", settings))
    assert hr.json()["lifecycle"][3]["count"] > 1000


def test_rls_holds_even_without_the_api(kernel, people):
    """The database itself hides rows: an employee's transaction cannot see a colleague."""
    ravi, karan = people["ravi.nair"], people["karan.malhotra"]
    with kernel.db.tx(ctx=ravi.to_db_context()) as conn:
        rows = conn.execute("select emp_id from employment where valid_to is null").fetchall()
        assert {r["emp_id"] for r in rows} == {ravi.emp_id}
        assert conn.execute("select count(*) as n from person").fetchone()["n"] == 1
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        assert (
            conn.execute(
                "select count(*) as n from employment where emp_id = %s", (karan.emp_id,)
            ).fetchone()["n"]
            == 1
        )
