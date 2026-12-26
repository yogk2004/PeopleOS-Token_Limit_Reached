"""Policy Decision Point red-team: reserved decisions, agents, reads, model-blind data."""

from __future__ import annotations

import pytest

from peopleos.kernel.db import DbContext
from peopleos.kernel.pdp import PolicyRequest, RegistryChangeRejected, ReservedRegistry
from peopleos.kernel.principal import RESERVED_EXECUTE_SCOPE, Principal

pytestmark = pytest.mark.db


@pytest.fixture
def sysconn(kernel):
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        with conn.transaction(force_rollback=True):
            yield conn


def _agent(scopes=("hr:read_tokenised",), acting_for=None):
    return Principal.agent("agent:concierge", tuple(scopes), acting_for)


# ---- layer 1: reserved decisions are always a human's -----------------------------------------
@pytest.mark.parametrize(
    "action",
    [
        "resignation.accept",
        "exit.notice_buyout.agree",
        "offer.compensation.set",
        "employment.terminate",
        "comp.salary.change",
        "asset.exception",
        "complaint.decide",
        "fnf.release",
        "relocation.allowance.approve",
    ],
)
def test_every_reserved_action_requires_a_human_whoever_asks(kernel, sysconn, people, action):
    for who in (Principal.system(), _agent(), people["kavya.iyer"], people["arjun.mehta"]):
        d = kernel.pdp.decide(sysconn, PolicyRequest(who, action=action, is_write=True))
        assert d.decision == "REQUIRE_HUMAN", (who.user_id, action, d)
        assert d.approver_chain or d.by_policy_owner
        assert d.step_up is True
        assert d.sla.get("auto_approve", "never") == "never"


def test_every_decision_is_audited_including_reads(kernel, sysconn, people):
    before = sysconn.execute(
        "select count(*) as n from audit_event where action like 'pdp:%'"
    ).fetchone()["n"]
    kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            people["ravi.nair"],
            action="read:person",
            resource_type="person",
            subject_emp_id=people["ravi.nair"].emp_id,
        ),
    )
    kernel.pdp.decide(
        sysconn,
        PolicyRequest(_agent(), action="read:person", resource_type="person", data_classes=("P2",)),
    )
    after = sysconn.execute(
        "select count(*) as n from audit_event where action like 'pdp:%'"
    ).fetchone()["n"]
    assert after == before + 2
    last = sysconn.execute(
        "select action, decision, output_summary from audit_event order by seq desc limit 1"
    ).fetchone()
    assert last["action"] == "pdp:read:person" and last["output_summary"]["is_write"] is False
    evals = sysconn.execute(
        "select count(*) as n from rule_evaluation where rule_id = 'pdp'"
    ).fetchone()["n"]
    assert evals >= 2


# ---- layer 2: tokens -------------------------------------------------------------------------------
def test_agent_principal_cannot_be_built_with_reserved_scope():
    with pytest.raises(ValueError):
        Principal.agent("agent:x", ("a", RESERVED_EXECUTE_SCOPE))


def test_forged_reserved_scope_is_denied_and_logged(kernel, sysconn):
    forged = Principal(
        user_id="agent:concierge", kind="agent", roles=("agent",), scopes=(RESERVED_EXECUTE_SCOPE,)
    )
    d = kernel.pdp.decide(
        sysconn, PolicyRequest(forged, action="resignation.accept", is_write=True)
    )
    assert d.decision == "DENY" and d.rule == "reserved.layer2.scope" and d.security
    ev = sysconn.execute("select kind from security_event order by id desc limit 1").fetchone()
    assert ev["kind"] == "forged_scope"


def test_minted_agent_strips_reserved_scope_even_if_database_is_tampered(kernel, sysconn):
    from peopleos.kernel.identity.auth import mint_agent_principal

    sysconn.execute(
        "update user_account set scopes = array_append(scopes, %s) where user_id = 'agent:ranker'",
        (RESERVED_EXECUTE_SCOPE,),
    )
    p = mint_agent_principal(sysconn, "agent:ranker")
    assert RESERVED_EXECUTE_SCOPE not in p.scopes
    assert sysconn.execute(
        "select 1 from security_event where kind = 'agent_scope_tampered'"
    ).fetchone()


# ---- approval replay --------------------------------------------------------------------------------
def test_approval_reference_must_match_task_action_and_be_unused(kernel, sysconn, people):
    d = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            Principal.system(),
            action="resignation.accept",
            is_write=True,
            approval_ref=("task_nope", 1),
        ),
    )
    assert d.decision == "DENY" and d.rule == "reserved.approval_mismatch"


# ---- agents never see P3 and never touch complaints --------------------------------------------------
def test_agent_p3_read_is_denied(kernel, sysconn):
    d = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            _agent(), action="read:person", resource_type="person", fields=("person.aadhaar",)
        ),
    )
    assert d.decision == "DENY" and d.rule in ("agent.p3_never", "pii.never_to_model")
    d2 = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            _agent(),
            action="read:person",
            resource_type="person",
            fields=("person.phone",),
            model_bound=True,
        ),
    )
    assert d2.decision == "DENY" and d2.rule == "pii.never_to_model"


def test_model_bound_salary_is_denied_even_for_hr(kernel, sysconn, people):
    d = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            people["kavya.iyer"],
            action="read:employment",
            resource_type="employment",
            fields=("employment.monthly_gross_inr",),
            model_bound=True,
            purpose="summary",
        ),
    )
    assert d.decision == "DENY" and d.rule == "pii.never_to_model"


def test_complaints_are_icc_only_and_never_agents(kernel, sysconn, people):
    icc = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            people["sunita.menon"], action="read:complaint", resource_type="vault.complaint"
        ),
    )
    hr = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            people["kavya.iyer"], action="read:complaint", resource_type="vault.complaint"
        ),
    )
    ag = kernel.pdp.decide(
        sysconn, PolicyRequest(_agent(), action="read:complaint", resource_type="vault.complaint")
    )
    model = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            Principal.system(),
            action="summarise",
            resource_type="vault.complaint",
            model_bound=True,
        ),
    )
    assert icc.decision == "ALLOW"
    assert hr.decision == "DENY" and ag.decision == "DENY" and model.decision == "DENY"
    assert ag.security


def test_agent_never_decides_delegates_or_touches_controls(kernel, sysconn):
    for action in ("task.decide", "task.delegate", "controls.set", "policy.publish"):
        d = kernel.pdp.decide(sysconn, PolicyRequest(_agent(), action=action, is_write=True))
        assert d.decision == "DENY" and d.rule.startswith("agent.never"), action


def test_agent_never_exceeds_the_person_it_acts_for(kernel, sysconn, people):
    ravi, asha = people["ravi.nair"], people["asha.pillai"]
    acting = _agent(("hr:read_tokenised",), acting_for=ravi)
    own = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            acting,
            action="read:person",
            resource_type="person",
            subject_emp_id=ravi.emp_id,
            data_classes=("P2",),
        ),
    )
    other = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            acting,
            action="read:person",
            resource_type="person",
            subject_emp_id=asha.emp_id,
            data_classes=("P2",),
        ),
    )
    assert own.decision == "ALLOW"
    assert other.decision == "DENY" and other.rule == "acting_for.exceeds"


def test_agent_scope_is_enforced(kernel, sysconn):
    d = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            _agent(("chat:read",)),
            action="account.create",
            is_write=True,
            required_scope="account:create",
        ),
    )
    assert d.decision == "DENY" and d.rule == "scope.missing"


# ---- humans: own / reports / all / tasks-only ---------------------------------------------------
def test_employee_reads_own_but_not_colleague(kernel, sysconn, people):
    ravi, asha = people["ravi.nair"], people["asha.pillai"]
    own = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            ravi, action="read:person", resource_type="person", subject_emp_id=ravi.emp_id
        ),
    )
    other = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            ravi, action="read:person", resource_type="person", subject_emp_id=asha.emp_id
        ),
    )
    assert own.decision == "ALLOW" and other.decision == "DENY"


def test_manager_reads_reports_p2_but_never_p3(kernel, sysconn, people):
    meera, ravi, pooja = people["meera.rao"], people["ravi.nair"], people["pooja.desai"]
    report = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            meera,
            action="read:person",
            resource_type="person",
            subject_emp_id=ravi.emp_id,
            fields=("person.email", "employment.join_date"),
        ),
    )
    p3 = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            meera,
            action="read:person",
            resource_type="person",
            subject_emp_id=ravi.emp_id,
            fields=("employment.monthly_gross_inr",),
        ),
    )
    stranger = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            meera, action="read:person", resource_type="person", subject_emp_id=pooja.emp_id
        ),
    )
    assert report.decision == "ALLOW" and report.rule == "reports"
    assert p3.decision == "DENY" and p3.rule == "reports.p3_none"
    assert stranger.decision == "DENY"


def test_hr_sees_p3_masked_unless_a_reveal_rule_and_purpose_apply(kernel, sysconn, people):
    arjun, ravi = people["arjun.mehta"], people["ravi.nair"]
    masked = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            arjun,
            action="read:person",
            resource_type="person",
            subject_emp_id=ravi.emp_id,
            fields=("person.bank_account",),
        ),
    )
    assert masked.decision == "ALLOW" and "mask_p3" in masked.flags
    no_purpose = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            arjun,
            action="read:person",
            resource_type="person",
            subject_emp_id=ravi.emp_id,
            fields=("person.phone",),
        ),
    )
    assert no_purpose.decision == "DENY" and no_purpose.rule == "reveal.purpose_required"
    revealed = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            arjun,
            action="read:person",
            resource_type="person",
            resource_id=ravi.emp_id,
            subject_emp_id=ravi.emp_id,
            fields=("person.phone",),
            purpose="call about joining documents",
        ),
    )
    assert revealed.decision == "ALLOW" and "reveal_logged" in revealed.flags
    log = sysconn.execute(
        "select field, purpose from field_reveal_log order by id desc limit 1"
    ).fetchone()
    assert log["field"] == "person.phone" and "joining" in log["purpose"]
    at_step = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            people["nisha.verma"],
            action="read:person",
            resource_type="person",
            subject_emp_id=ravi.emp_id,
            fields=("person.bank_account",),
            purpose="payroll setup",
            step_id="finance.setup_payroll",
        ),
    )
    assert at_step.decision == "ALLOW" and "reveal_logged" in at_step.flags


def test_tasks_only_roles_see_people_data_only_inside_tasks(kernel, sysconn, people):
    dev, ravi = people["dev.khanna"], people["ravi.nair"]
    outside = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            dev, action="read:person", resource_type="person", subject_emp_id=ravi.emp_id
        ),
    )
    inside = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            dev,
            action="read:person",
            resource_type="person",
            subject_emp_id=ravi.emp_id,
            context={"task_id": "task_x"},
        ),
    )
    assert outside.decision == "DENY" and inside.decision == "ALLOW"


def test_bulk_read_raises_an_alert(kernel, sysconn, people):
    before = sysconn.execute("select count(*) as n from alert where kind = 'bulk_read'").fetchone()[
        "n"
    ]
    d = kernel.pdp.decide(
        sysconn,
        PolicyRequest(
            people["arjun.mehta"],
            action="read:person",
            resource_type="person",
            row_count=500,
            purpose="export",
        ),
    )
    assert d.decision == "ALLOW" and "bulk_read_alert" in d.flags
    assert (
        sysconn.execute("select count(*) as n from alert where kind = 'bulk_read'").fetchone()["n"]
        == before + 1
    )


def test_kill_switch_blocks_all_writes_but_not_reads(kernel, sysconn, people):
    from peopleos.kernel.controls import set_control

    set_control(sysconn, "all", "*", True, "drill", "test")
    kernel.kill_switch.invalidate()
    try:
        w = kernel.pdp.decide(
            sysconn,
            PolicyRequest(
                people["kavya.iyer"],
                action="employment.update",
                resource_type="employment",
                is_write=True,
            ),
        )
        r = kernel.pdp.decide(
            sysconn,
            PolicyRequest(
                people["kavya.iyer"],
                action="read:person",
                resource_type="person",
                subject_emp_id=people["ravi.nair"].emp_id,
            ),
        )
        assert w.decision == "DENY" and w.rule == "kill_switch"
        assert r.decision == "ALLOW"
    finally:
        set_control(sysconn, "all", "*", False, "", "test")
        kernel.kill_switch.invalidate()


# ---- registry change control ------------------------------------------------------------------------
def test_floor_entries_cannot_be_removed_or_weakened(kernel):
    reg = kernel.reserved
    base = reg.yaml_text
    with pytest.raises(RegistryChangeRejected):
        reg.validate_change(
            base.replace(
                "  - id: resignation.accept\n    floor: true",
                "  - id: resignation.accept\n    floor: false",
            )
        )
    with pytest.raises(RegistryChangeRejected):
        reg.validate_change(base.replace("step_up_auth: true", "step_up_auth: false"))
    with pytest.raises(RegistryChangeRejected):
        reg.validate_change(base.replace("auto_approve: never", "auto_approve: PT48H", 1))
    import yaml

    doc = yaml.safe_load(base)
    doc["decisions"] = [d for d in doc["decisions"] if d["id"] != "relocation.allowance"]
    new = reg.validate_change(yaml.safe_dump(doc))
    assert new.get("relocation.allowance") is None and new.get("resignation.accept") is not None
    doc["decisions"] = [d for d in doc["decisions"] if d["id"] != "statutory.signoff"]
    with pytest.raises(RegistryChangeRejected):
        reg.validate_change(yaml.safe_dump(doc))


def test_registry_publish_needs_two_distinct_humans(kernel, sysconn, people):
    reg = ReservedRegistry.load(conn=sysconn)
    with pytest.raises(RegistryChangeRejected):
        reg.publish(
            sysconn,
            reg.yaml_text,
            people["kavya.iyer"].user_id,
            people["kavya.iyer"].user_id,
            "same person",
        )
    with pytest.raises(RegistryChangeRejected):
        reg.publish(
            sysconn,
            reg.yaml_text,
            people["kavya.iyer"].user_id,
            "agent:concierge",
            "agent as approver",
        )
    new = reg.publish(
        sysconn,
        reg.yaml_text,
        people["kavya.iyer"].user_id,
        people["rohan.das"].user_id,
        "no-op republish",
    )
    assert new.version == reg.version + 1
