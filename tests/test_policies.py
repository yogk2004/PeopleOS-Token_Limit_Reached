"""The policy editor: schema checks, diff, golden tests and shadow evaluation of a draft, and the
lifecycle that needs two distinct humans and a fresh sign-in (security scenario 7, rule
tampering). Also the help chatbot, which drafts and never activates."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

from peopleos.kernel.db import DbContext
from peopleos.kernel.identity.auth import load_principal, step_up
from peopleos.kernel.rules.versions import (
    FUNCTION_DOCS,
    PolicyError,
    PolicyVersions,
    check_draft,
    reference,
    validate_document,
)
from peopleos.settings import REPO_ROOT

pytestmark = pytest.mark.db

RULE = "exit.fnf_timeline"
RULE_FILE = REPO_ROOT / "policies" / "exit" / "fnf_timeline.yaml"


def _draft(version: str, reminder_expected: str = "2026-02-04") -> str:
    """The F&F timeline with a reminder two working days before the draft is due."""
    text = RULE_FILE.read_text(encoding="utf-8")
    text = text.replace('version: "1.0.0"', f'version: "{version}"')
    text = text.replace(
        "  - set: fnf_draft_due = add_working_days(last_working_day, -5)\n",
        "  - set: fnf_draft_due = add_working_days(last_working_day, -5)\n"
        "  - set: fnf_reminder_due = add_working_days(fnf_draft_due, -2)\n",
    )
    text = text.replace(
        "manager_handover_due, fnf_draft_due]",
        "manager_handover_due, fnf_draft_due, fnf_reminder_due]",
    )
    text += (
        "  - name: the reminder lands two working days before the draft\n"
        "    inputs: { last_working_day: 2026-02-13 }\n"
        f'    expect: {{ fnf_reminder_due: "{reminder_expected}" }}\n'
    )
    return text


def _uid(conn, email: str) -> str:
    row = conn.execute("select user_id from user_account where email = %s", (email,)).fetchone()
    assert row, email
    return row["user_id"]


@pytest.fixture
def restore_rule(kernel):
    """Whatever a test activates is retired again so the file rule runs for everyone else."""
    yield
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        conn.execute("delete from policy_version where rule_id = %s", (RULE,))
        conn.execute("delete from security_event where kind like 'policy_%%'")
        kernel.rules.load_overrides(conn, force=True)
    assert kernel.rules.rules[RULE].version == "1.0.0"


# ---- schema and checks --------------------------------------------------------------------------
def test_schema_names_every_problem(kernel):
    raw = yaml.safe_load(RULE_FILE.read_text(encoding="utf-8"))
    assert validate_document(raw, kernel.rules.functions) == []
    bad = dict(raw)
    bad["extra"] = 1
    bad["inputs"] = {"last_working_day": "datetime"}
    bad["steps"] = raw["steps"] + [
        {"set": "late = add_days(unknown_name, 1)"},
        {"set": "oops = open('x')"},
    ]
    bad["outputs"] = raw["outputs"] + ["never_defined"]
    bad["flags"] = [{"when": "settlement_due", "text": "x", "kind": "shout"}]
    bad["tests"] = []
    problems = validate_document(bad, kernel.rules.functions)
    joined = "\n".join(problems)
    for needle in (
        "unknown key(s): extra",
        "type must be one of",
        "unknown name unknown_name",
        "only whitelisted functions",
        "never_defined",
        "kind must be one of",
        "golden test is required",
    ):
        assert needle in joined, (needle, joined)
    assert validate_document("not a mapping")[0].startswith("the document must be a mapping")


def test_check_draft_reports_diff_tests_and_shadow(kernel):
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        # make sure there is at least one past decision to replay
        kernel.rules.evaluate(RULE, {"last_working_day": "2026-02-13"}, conn)
        good = check_draft(kernel.rules, conn, RULE, _draft("1.1.0"))
        bad = check_draft(kernel.rules, conn, RULE, _draft("1.1.0", reminder_expected="2026-02-05"))
        stale = check_draft(kernel.rules, conn, RULE, RULE_FILE.read_text(encoding="utf-8"))
    assert good.problems == [] and good.tests_passed and len(good.tests) == 3
    assert any(line.startswith("+  - set: fnf_reminder_due") for line in good.diff)
    assert (
        good.shadow
        and good.shadow["replayed"] >= 1
        and good.shadow["changed"] == 0
        and good.shadow["errors"] == 0
    )
    assert good.summary["version"] == "1.1.0" and good.summary["previous_version"] == "1.0.0"
    assert not bad.tests_passed and bad.problems == []
    assert any("version must be above 1.0.0" in p for p in stale.problems)


# ---- scenario 7: rule tampering --------------------------------------------------------------
def test_two_humans_and_a_fresh_sign_in_move_a_rule_version(kernel, settings, restore_rule):
    svc = PolicyVersions(kernel.rules)
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        compliance = load_principal(conn, _uid(conn, "rohan.das@tbo.example"))
        hr_head = load_principal(conn, _uid(conn, "kavya.iyer@tbo.example"))
        employee = load_principal(conn, _uid(conn, "ravi.nair@tbo.example"))

        # an employee cannot propose; a failing draft can be proposed but never approved
        with pytest.raises(PolicyError) as exc:
            svc.propose(conn, employee, RULE, _draft("1.0.1"))
        assert exc.value.status == 403
        failing = svc.propose(
            conn, compliance, RULE, _draft("1.0.1", reminder_expected="2026-02-05")
        )
        assert failing["status"] == "proposed" and failing["tests_passed"] is False
        with pytest.raises(PolicyError, match="golden tests must pass"):
            svc.approve(conn, hr_head, failing["id"], step_up_token=None)
        with pytest.raises(PolicyError, match="second approver"):
            svc.activate(conn, hr_head, failing["id"], step_up_token=None)

        # a passing draft: the proposer cannot approve it, nobody approves without step-up
        good = svc.propose(
            conn, compliance, RULE, _draft("1.1.0"), note="reminder before the F&F draft"
        )
        assert good["status"] == "tested" and good["tests_passed"] is True
        with pytest.raises(PolicyError, match="second person"):
            svc.approve(conn, compliance, good["id"], step_up_token=None)
        with pytest.raises(PolicyError, match="fresh sign-in"):
            svc.approve(conn, hr_head, good["id"], step_up_token=None)
        token_for_other, _ = step_up(
            conn, hr_head, settings.demo_password, f"policy:{failing['id']}"
        )
        with pytest.raises(PolicyError, match="step-up refused"):
            svc.approve(conn, hr_head, good["id"], step_up_token=token_for_other)
        token, _ = step_up(conn, hr_head, settings.demo_password, f"policy:{good['id']}")
        approved = svc.approve(conn, hr_head, good["id"], step_up_token=token)
        assert approved["status"] == "approved" and approved["approved_by"] == hr_head.user_id

        # activation needs its own fresh sign-in; the used token is burnt
        with pytest.raises(PolicyError, match="step-up refused"):
            svc.activate(conn, hr_head, good["id"], step_up_token=token)
        token2, _ = step_up(conn, hr_head, settings.demo_password, f"policy:{good['id']}")
        active = svc.activate(conn, hr_head, good["id"], step_up_token=token2)
        assert active["status"] == "active"
        assert kernel.rules.rules[RULE].version == "1.1.0"
        res = kernel.rules.evaluate(RULE, {"last_working_day": "2026-02-13"})
        assert res.outputs["fnf_reminder_due"].isoformat() == "2026-02-04"
        assert kernel.rules.current_yaml(RULE).startswith("rule: exit.fnf_timeline")

        actions = [
            r["action"] + ":" + r["decision"]
            for r in conn.execute(
                "select action, decision from audit_event where subject_type = 'policy_version' order by seq"
            ).fetchall()
        ]
        assert "policy.proposed:INFO" in actions and "policy.approved:APPROVED" in actions
        assert "policy.activated:APPROVED" in actions and "policy.approve:DENY" in actions
        kinds = {
            r["kind"]
            for r in conn.execute(
                "select kind from security_event where kind like 'policy_%%'"
            ).fetchall()
        }
        assert {"policy_self_approval_attempt", "policy_step_up_rejected"} <= kinds

        # a second version retires the first
        later = svc.propose(conn, compliance, RULE, _draft("1.2.0"))
        token3, _ = step_up(conn, hr_head, settings.demo_password, f"policy:{later['id']}")
        svc.approve(conn, hr_head, later["id"], step_up_token=token3)
        token4, _ = step_up(conn, hr_head, settings.demo_password, f"policy:{later['id']}")
        svc.activate(conn, hr_head, later["id"], step_up_token=token4)
        states = {
            r["semver"]: r["status"]
            for r in conn.execute(
                "select semver, status from policy_version where rule_id = %s", (RULE,)
            ).fetchall()
        }
        assert states["1.1.0"] == "retired" and states["1.2.0"] == "active"


def test_an_active_row_written_behind_the_process_is_ignored(kernel, restore_rule):
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        proposer = _uid(conn, "rohan.das@tbo.example")
        row = conn.execute(
            """insert into policy_version(rule_id, semver, yaml, status, tests_passed, proposed_by, activated_at)
               values (%s, '9.9.9', %s, 'active', true, %s, now()) returning id""",
            (RULE, _draft("9.9.9"), proposer),
        ).fetchone()
        n = kernel.rules.load_overrides(conn, force=True)
        assert n == 0 and kernel.rules.rules[RULE].version == "1.0.0"
        ev = conn.execute(
            "select details from security_event where kind = 'policy_version_tampered' and details->>'version_id' = %s",
            (str(row["id"]),),
        ).fetchall()
        assert len(ev) == 1 and ev[0]["details"]["problem"] == "no second approver"
        kernel.rules.load_overrides(conn, force=True)  # reported once, not on every reload
        assert (
            conn.execute(
                "select count(*) as n from security_event where kind = 'policy_version_tampered'"
            ).fetchone()["n"]
            == 1
        )


# ---- the editor over HTTP and the help chatbot ----------------------------------------------------
@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


def _login(client, email, settings):
    r = client.post("/api/auth/login", json={"email": email, "password": settings.demo_password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_editor_api_lists_checks_proposes_and_refuses_employees(
    client, settings, kernel, restore_rule
):
    hc = _login(client, "rohan.das@tbo.example", settings)
    hk = _login(client, "kavya.iyer@tbo.example", settings)
    he = _login(client, "ravi.nair@tbo.example", settings)
    assert client.get("/api/policies", headers=he).status_code == 403
    listing = client.get("/api/policies", headers=hc).json()
    assert any(
        r["rule_id"] == RULE and r["path"] == "policies/exit/fnf_timeline.yaml"
        for r in listing["rules"]
    )
    assert listing["you"]["can_propose"] is True
    ref = client.get("/api/policies/reference", headers=hc).json()
    assert {f["name"] for f in ref["functions"]} >= {
        "add_working_days",
        "round_inr",
        "days_between",
    }
    detail = client.get(f"/api/policies/{RULE}", headers=hk).json()
    assert detail["yaml"].startswith("rule: exit.fnf_timeline") and detail["version"] == "1.0.0"
    check = client.post(
        f"/api/policies/{RULE}/check", json={"yaml": _draft("1.1.0")}, headers=hc
    ).json()
    assert check["ok"] and check["tests_passed"] and check["diff"]
    bad = client.post(f"/api/policies/{RULE}/versions", json={"yaml": "rule: [broken"}, headers=hc)
    assert bad.status_code == 422
    proposed = client.post(
        f"/api/policies/{RULE}/versions",
        json={"yaml": _draft("1.1.0"), "effective_from": "2027-01-01", "note": "reminder"},
        headers=hc,
    )
    assert proposed.status_code == 200, proposed.text
    vid = proposed.json()["id"]
    assert (
        client.post(f"/api/policies/versions/{vid}/approve", json={}, headers=hc).status_code == 403
    )
    assert (
        client.post(f"/api/policies/versions/{vid}/approve", json={}, headers=hk).status_code == 401
    )
    wrong = client.post(
        f"/api/policies/versions/{vid}/step-up",
        json={"password": "not-it"},  # pragma: allowlist secret
        headers=hk,
    )
    assert wrong.status_code == 401
    tok = client.post(
        f"/api/policies/versions/{vid}/step-up",
        json={"password": settings.demo_password},
        headers=hk,
    ).json()
    ok = client.post(
        f"/api/policies/versions/{vid}/approve",
        json={"step_up_token": tok["step_up_token"]},
        headers=hk,
    )
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    tok2 = client.post(
        f"/api/policies/versions/{vid}/step-up",
        json={"password": settings.demo_password},
        headers=hk,
    ).json()
    act = client.post(
        f"/api/policies/versions/{vid}/activate",
        json={"step_up_token": tok2["step_up_token"]},
        headers=hk,
    )
    assert act.status_code == 200 and act.json()["status"] == "active"
    # effective next year: active in the record, the file rule still runs today
    assert kernel.rules.rules[RULE].version == "1.0.0"
    detail = client.get(f"/api/policies/{RULE}", headers=hk).json()
    assert detail["versions"][0]["status"] == "active" and detail["override"] is None


def test_help_chatbot_cites_the_guide_and_only_drafts(client, settings):
    hc = _login(client, "rohan.das@tbo.example", settings)
    r = client.post(
        "/api/policies/help",
        json={
            "question": "How do I add a deadline two working days after the last working day?",
            "rule_id": RULE,
        },
        headers=hc,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["drafts_only"] is True and body["tier"] == "T1"
    assert body["passages"] and all(
        p["id"].startswith("POLICY_AUTHORING#") for p in body["passages"]
    )
    assert body["answer"]
    assert "activate" not in {k for k in body}  # nothing in the reply can act
    he = _login(client, "ravi.nair@tbo.example", settings)
    assert (
        client.post(
            "/api/policies/help", json={"question": "what is a rule?"}, headers=he
        ).status_code
        == 403
    )


def test_every_function_is_documented(kernel):
    text = Path(REPO_ROOT / "docs" / "POLICY_AUTHORING.md").read_text(encoding="utf-8")
    for f in reference(kernel.rules.functions)["functions"]:
        assert f["name"] in FUNCTION_DOCS and FUNCTION_DOCS[f["name"]][1], f["name"]
        assert f"`{f['name']}(" in text, f"{f['name']} missing from docs/POLICY_AUTHORING.md"
