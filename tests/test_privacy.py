"""Deliverable H end to end: the DSAR export, data-subject requests, erasure by anonymisation
with a tombstone, and the retention job. Who may do what goes through the PDP; agents are refused
in the kernel."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from peopleos.kernel.audit import verify
from peopleos.kernel.crypto.envelope import get_envelope
from peopleos.kernel.db import DbContext
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.principal import Principal
from peopleos.kernel.privacy import run_retention

pytestmark = pytest.mark.db

P3_COLUMNS = (
    "dob",
    "phone_enc",
    "phone_last4",
    "address_enc",
    "aadhaar_enc",
    "aadhaar_last4",
    "pan_enc",
    "pan_last4",
    "bank_account_enc",
    "bank_last4",
    "uan_enc",
    "uan_last4",
    "ifsc",
)


@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


def _login(client, email, settings):
    r = client.post("/api/auth/login", json={"email": email, "password": settings.demo_password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _system(kernel):
    return kernel.db.tx(ctx=DbContext.system())


def _exited(kernel, offset: int = 0) -> str:
    """An exited, not yet anonymised employee id (oldest exit first)."""
    with _system(kernel) as conn:
        rows = conn.execute(
            "select e.emp_id from employment e join person p on p.person_id = e.person_id "
            "where e.valid_to is null and e.status = 'exited' and p.anonymised_at is null "
            "order by e.exit_date, e.emp_id"
        ).fetchall()
    assert len(rows) > offset + 2, "the seed needs a few exited people"
    return str(rows[offset]["emp_id"])


def _person_id(kernel, emp_id: str) -> str:
    with _system(kernel) as conn:
        row = conn.execute(
            "select person_id from employment where emp_id = %s and valid_to is null", (emp_id,)
        ).fetchone()
    assert row is not None
    return str(row["person_id"])


# ---- export -----------------------------------------------------------------------------------
def test_own_dsar_export_has_the_clear_copy_and_is_recorded(client, settings, people, kernel):
    ravi = people["ravi.nair"]
    h = _login(client, "ravi.nair@tbo.example", settings)
    r = client.get(f"/api/privacy/export/{ravi.emp_id}", headers=h)
    assert r.status_code == 200, r.text
    doc = r.json()
    person_id = _person_id(kernel, ravi.emp_id)
    with _system(kernel) as conn:
        row = conn.execute(
            "select phone_enc from person where person_id = %s", (person_id,)
        ).fetchone()
        phone = get_envelope().decrypt(row["phone_enc"], conn)
        req = conn.execute(
            "select request_type, status, owner_user_id from dsar_request where request_id = %s",
            (doc["request_id"],),
        ).fetchone()
        ev = conn.execute(
            "select output_summary from audit_event where action = 'dsar.export' and subject_id = %s "
            "order by seq desc limit 1",
            (person_id,),
        ).fetchone()
    person = doc["sections"]["person"]
    assert phone and person["phone"] == phone, (
        "the export is the clear copy, decrypted on the server"
    )
    assert person["email"] == "ravi.nair@tbo.example"
    for section in (
        "employment",
        "leave_ledger",
        "chat_messages",
        "disclosure_log",
        "model_payloads",
    ):
        assert section in doc["sections"]
    assert req is not None and (req["request_type"], req["status"]) == ("access", "resolved")
    assert req["owner_user_id"] == ravi.user_id
    assert ev is not None and ev["output_summary"]["request_id"] == doc["request_id"]
    assert "no model was involved" in doc["note"]


def test_a_colleague_cannot_export_your_data_but_compliance_can(client, settings, people):
    karan = people["karan.malhotra"]
    h = _login(client, "ravi.nair@tbo.example", settings)
    r = client.get(f"/api/privacy/export/{karan.emp_id}", headers=h)
    assert r.status_code == 403 and "run_dsar" in r.text
    # HR has the all-scope but not the explicit grant: the write fallback never covers run_dsar
    h = _login(client, "arjun.mehta@tbo.example", settings)
    r = client.get(f"/api/privacy/export/{karan.emp_id}", headers=h)
    assert r.status_code == 403 and "explicit grant" in r.text
    h = _login(client, "rohan.das@tbo.example", settings)
    r = client.get(f"/api/privacy/export/{karan.emp_id}", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["sections"]["person"]["email"] == "karan.malhotra@tbo.example"
    assert r.json()["requested_by"] == people["rohan.das"].user_id


# ---- requests ---------------------------------------------------------------------------------
def test_an_employee_raises_a_request_and_sees_only_their_own(client, settings, people, kernel):
    ravi = people["ravi.nair"]
    h = _login(client, "ravi.nair@tbo.example", settings)
    r = client.post(
        "/api/privacy/requests",
        json={"request_type": "correction", "note": "my city is Pune, not Mumbai"},
        headers=h,
    )
    assert r.status_code == 200, r.text
    created = r.json()
    assert created["status"] == "open" and created["sla_due"]
    r = client.post("/api/privacy/requests", json={"request_type": "correction"}, headers=h)
    assert r.status_code == 409
    mine = client.get("/api/privacy/requests", headers=h).json()
    assert created["request_id"] in {x["request_id"] for x in mine}
    assert {x["person_id"] for x in mine} == {_person_id(kernel, ravi.emp_id)}
    comp = _login(client, "rohan.das@tbo.example", settings)
    everyone = client.get("/api/privacy/requests", headers=comp).json()
    assert created["request_id"] in {x["request_id"] for x in everyone}
    assert len({x["person_id"] for x in everyone}) > 1


# ---- erasure ----------------------------------------------------------------------------------
def test_erasure_needs_compliance_and_an_exited_person(client, settings, people, kernel):
    ravi = people["ravi.nair"]
    comp = _login(client, "rohan.das@tbo.example", settings)
    r = client.post(
        f"/api/privacy/erase/{ravi.emp_id}", json={"reason": "test: an active person"}, headers=comp
    )
    assert r.status_code == 409 and "exited" in r.text
    exited = _exited(kernel)
    hr_head = _login(client, "kavya.iyer@tbo.example", settings)
    r = client.post(
        f"/api/privacy/erase/{exited}",
        json={"reason": "HR head without the grant"},
        headers=hr_head,
    )
    assert r.status_code == 403 and "explicit grant" in r.text
    emp = _login(client, "ravi.nair@tbo.example", settings)
    r = client.post(
        f"/api/privacy/erase/{exited}", json={"reason": "an employee trying"}, headers=emp
    )
    assert r.status_code == 403
    r = client.post(f"/api/privacy/erase/{exited}", json={"reason": "short"}, headers=comp)
    assert r.status_code == 400
    # left recently and never asked: the statutory hold refuses it
    r = client.post(
        f"/api/privacy/erase/{exited}", json={"reason": "retention is not over yet"}, headers=comp
    )
    assert r.status_code == 409 and "hold" in r.text
    r = client.post(
        "/api/privacy/erase/E99999", json={"reason": "no such person at all"}, headers=comp
    )
    assert r.status_code == 404


def test_erasure_on_request_anonymises_and_keeps_a_tombstone(client, settings, kernel):
    emp_id = _exited(kernel)
    person_id = _person_id(kernel, emp_id)
    with _system(kernel) as conn:
        accounts = [
            str(r["user_id"])
            for r in conn.execute(
                "select user_id from user_account where emp_id = %s or person_id = %s",
                (emp_id, person_id),
            ).fetchall()
        ]
        assert accounts
        conn.execute(
            "insert into dsar_request(request_id, person_id, request_type, status, payload, sla_due) "
            "values ('dsar_test_erase', %s, 'erasure', 'open', '{}', now() + interval '30 days')",
            (person_id,),
        )
        conn.execute(
            "insert into chat_message(user_id, channel, direction, text) values (%s, 'web', 'in', 'hello')",
            (accounts[0],),
        )
        leave_before = conn.execute(
            "select count(*) as n from leave_ledger where emp_id = %s", (emp_id,)
        ).fetchone()["n"]
    comp = _login(client, "rohan.das@tbo.example", settings)
    r = client.post(
        f"/api/privacy/erase/{emp_id}",
        json={"reason": "erasure request dsar_test_erase from the person"},
        headers=comp,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["requested_by_subject"] is True
    counts = body["counts"]
    assert counts["person_anonymised"] == 1 and counts["employment_archived"] == 1
    assert counts["chat_messages_deleted"] >= 1 and counts["accounts_disabled"] >= 1
    with _system(kernel) as conn:
        p = conn.execute("select * from person where person_id = %s", (person_id,)).fetchone()
        assert p is not None, "the tombstone row stays"
        assert (p["first_name"], p["last_name"]) == ("Erased", "Record")
        assert p["anonymised_at"] is not None and p["email"].endswith("@erased.invalid")
        assert all(p[c] is None for c in P3_COLUMNS)
        e = conn.execute(
            "select status, monthly_gross_inr, change_reason from employment where emp_id = %s and valid_to is null",
            (emp_id,),
        ).fetchone()
        assert e["status"] == "archived" and e["monthly_gross_inr"] is None
        assert e["change_reason"].startswith("anonymised:")
        assert (
            conn.execute(
                "select count(*) as n from leave_ledger where emp_id = %s", (emp_id,)
            ).fetchone()["n"]
            == leave_before
        ), "statutory records stay"
        assert (
            conn.execute(
                "select count(*) as n from chat_message where user_id = any(%s)", (accounts,)
            ).fetchone()["n"]
            == 0
        )
        acct = conn.execute(
            "select active, email, password_hash from user_account where user_id = %s",
            (accounts[0],),
        ).fetchone()
        assert acct["active"] is False and acct["password_hash"] is None
        assert acct["email"].endswith("@erased.invalid")
        req = conn.execute(
            "select status from dsar_request where request_id = 'dsar_test_erase'"
        ).fetchone()
        assert req["status"] == "resolved"
        ev = conn.execute(
            "select security, output_summary from audit_event where action = 'person.anonymised' "
            "and subject_id = %s order by seq desc limit 1",
            (person_id,),
        ).fetchone()
        assert ev is not None and ev["security"] is True
        assert ev["output_summary"]["counts"]["person_anonymised"] == 1
        assert verify(conn).ok, "the audit chain is never rewritten"
    # twice is refused; the export now shows the tombstone and nothing sensitive
    r = client.post(
        f"/api/privacy/erase/{emp_id}", json={"reason": "trying a second time"}, headers=comp
    )
    assert r.status_code == 409 and "already" in r.text
    r = client.get(f"/api/privacy/export/{emp_id}", headers=comp)
    assert r.status_code == 200
    person = r.json()["sections"]["person"]
    assert (
        person["first_name"] == "Erased" and person["phone"] is None and person["aadhaar"] is None
    )


def test_agents_never_erase_or_export_others_even_for_compliance(kernel, people):
    comp = people["rohan.das"]
    agent = Principal.agent("agent:concierge", ("hr:read_tokenised",), comp)
    with _system(kernel) as conn, conn.transaction(force_rollback=True):
        for action in ("erase_personal_data", "run_retention", "run_dsar"):
            d = kernel.pdp.decide(
                conn,
                PolicyRequest(
                    agent, action=action, resource_type="privacy", resource_id="E1", is_write=True
                ),
            )
            assert not d.allowed and d.rule.startswith("agent.never"), (action, d)
            assert d.security
        d = kernel.pdp.decide(
            conn,
            PolicyRequest(
                comp,
                action="erase_personal_data",
                resource_type="privacy",
                resource_id="E1",
                is_write=True,
            ),
        )
        assert d.allowed and d.rule == "role.action"


# ---- retention --------------------------------------------------------------------------------
def test_retention_job_counts_on_a_dry_run_then_deletes_and_logs(client, settings, people, kernel):
    ravi = people["ravi.nair"]
    with _system(kernel) as conn:
        conn.execute(
            "insert into chat_message(user_id, channel, direction, text, created_at) "
            "values (%s, 'web', 'in', 'old message', now() - interval '400 days')",
            (ravi.user_id,),
        )
        conn.execute(
            "insert into chat_message(user_id, channel, direction, text) values (%s, 'web', 'in', 'fresh message')",
            (ravi.user_id,),
        )
        conn.execute(
            "insert into notification(user_id, title, body, created_at) "
            "values (%s, 'old', 'old', now() - interval '400 days')",
            (ravi.user_id,),
        )
        conn.execute(
            "insert into pii_token_vault(run_id, token, value_enc, kind, expires_at) "
            "values ('run_retention_test', 'EMP_TEST', 'x', 'name', now() - interval '1 hour')"
        )
    comp = _login(client, "rohan.das@tbo.example", settings)
    emp = _login(client, "ravi.nair@tbo.example", settings)
    r = client.post("/api/privacy/retention/run", json={"dry_run": False}, headers=emp)
    assert r.status_code == 403
    r = client.post("/api/privacy/retention/run", json={"dry_run": True}, headers=comp)
    assert r.status_code == 200, r.text
    by = {row["entity"]: row for row in r.json()["rows"]}
    assert by["chat_message"]["action"] == "dry_run" and by["chat_message"]["affected"] >= 1
    assert by["pii_token_vault"]["affected"] >= 1
    with _system(kernel) as conn:
        assert (
            conn.execute(
                "select count(*) as n from chat_message where text = 'old message'"
            ).fetchone()["n"]
            == 1
        )
    r = client.post("/api/privacy/retention/run", json={"dry_run": False}, headers=comp)
    assert r.status_code == 200, r.text
    rows = r.json()["rows"]
    by = {row["entity"]: row for row in rows}
    assert by["chat_message"]["action"] == "deleted" and by["chat_message"]["affected"] >= 1
    assert by["notification"]["affected"] >= 1 and by["pii_token_vault"]["affected"] >= 1
    assert by["person"]["action"] == "anonymised", "exited people past the hold are anonymised"
    with _system(kernel) as conn:
        assert (
            conn.execute(
                "select count(*) as n from chat_message where text = 'old message'"
            ).fetchone()["n"]
            == 0
        )
        assert (
            conn.execute(
                "select count(*) as n from chat_message where text = 'fresh message'"
            ).fetchone()["n"]
            == 1
        )
        assert (
            conn.execute(
                "select count(*) as n from pii_token_vault where run_id = 'run_retention_test'"
            ).fetchone()["n"]
            == 0
        )
        log = conn.execute(
            "select entity, action, affected from retention_job_log order by id desc limit %s",
            (len(rows),),
        ).fetchall()
    assert {(x["entity"], x["action"]) for x in log} == {(x["entity"], x["action"]) for x in rows}
    status = client.get("/api/privacy/retention", headers=comp).json()
    assert (
        status["can_run"] is True
        and status["jobs"]
        and status["policy"]["chat_message_days"] == 180
    )
    status = client.get("/api/privacy/retention", headers=emp).json()
    assert (
        status["can_run"] is False
        and status["jobs"] == []
        and "chat_message_days" in status["policy"]
    )


def test_retention_anonymises_exited_people_after_the_hold_unless_held(kernel):
    a, b = _exited(kernel, 0), _exited(kernel, 1)
    with _system(kernel) as conn, conn.transaction(force_rollback=True):
        conn.execute(
            "update employment set exit_date = date '2005-01-01' where emp_id = any(%s) and valid_to is null",
            ([a, b],),
        )
        conn.execute(
            "update person set dpdp_flags = dpdp_flags || '{\"statutory_hold\": true}'::jsonb "
            "where person_id = (select person_id from employment where emp_id = %s and valid_to is null)",
            (b,),
        )
        rows = run_retention(conn, kernel.governance.raw)
        done = next(r for r in rows if r["entity"] == "person")
        assert done["action"] == "anonymised" and a in done["emp_ids"] and b not in done["emp_ids"]
        state = {
            str(r["emp_id"]): r["anonymised_at"]
            for r in conn.execute(
                "select e.emp_id, p.anonymised_at from employment e join person p on p.person_id = e.person_id "
                "where e.emp_id = any(%s) and e.valid_to is null",
                ([a, b],),
            ).fetchall()
        }
        assert state[a] is not None and state[b] is None
