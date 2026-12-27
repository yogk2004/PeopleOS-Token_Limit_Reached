"""Human tasks: approver resolution from the org chart and the decision rules."""

from __future__ import annotations

import time

import pytest

from peopleos.kernel.db import DbContext
from peopleos.kernel.errors import PolicyDenied
from peopleos.kernel.identity.auth import step_up
from peopleos.kernel.pdp import PolicyRequest
from peopleos.kernel.principal import Principal
from peopleos.kernel.tasks import ApproverResolver, TaskError

pytestmark = pytest.mark.db


@pytest.fixture
def sysconn(kernel):
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        with conn.transaction(force_rollback=True):
            yield conn


def test_resolver_uses_org_chart(kernel, sysconn, people):
    r = ApproverResolver(kernel.company)
    ravi, meera, neha, kavya, nisha = (
        people[x] for x in ("ravi.nair", "meera.rao", "neha.kapoor", "kavya.iyer", "nisha.verma")
    )
    chain = r.resolve(
        sysconn,
        ["reporting_manager", "hr_bp"],
        subject_emp_id=ravi.emp_id,
        subject_user_id=ravi.user_id,
        requester_user_id=ravi.user_id,
    )
    assert [a.user_id for a in chain] == [meera.user_id, neha.user_id]
    chain2 = r.resolve(sysconn, ["finance_controller", "hr_head"], subject_emp_id=ravi.emp_id)
    assert [a.user_id for a in chain2] == [nisha.user_id, kavya.user_id]
    pooja = people["pooja.desai"]
    sales = r.resolve(sysconn, ["hr_bp"], subject_emp_id=pooja.emp_id)
    assert sales[0].user_id == people["farhan.ali"].user_id, "sales has its own HR business partner"


def test_resolver_finds_hiring_roles_from_the_requisition(kernel, sysconn, people):
    r = ApproverResolver(kernel.company)
    req = sysconn.execute(
        "select req_id, hiring_manager_emp_id, recruiter_emp_id from requisition where req_id = 'REQ-2026-001'"
    ).fetchone()
    cand = sysconn.execute(
        "select cand_id from candidate where req_id = %s order by cand_id limit 1", (req["req_id"],)
    ).fetchone()
    # the requisition named in a step's inputs (how the engine passes a human task's context)
    chain = r.resolve(
        sysconn,
        ["hiring_manager", "recruiter"],
        context={"inputs": {"requisition_id": req["req_id"]}},
    )
    assert [a.emp_id for a in chain] == [req["hiring_manager_emp_id"], req["recruiter_emp_id"]]
    # or reached through the candidate the task is about
    by_subject = r.resolve(
        sysconn, ["recruiter"], subject_type="candidate", subject_id=cand["cand_id"]
    )
    assert by_subject[0].emp_id == req["recruiter_emp_id"]
    # the recruiter who asked never approves their own request: the chain moves on
    tara = people["tara.bose"]
    moved = r.resolve(
        sysconn,
        ["recruiter"],
        requester_user_id=tara.user_id,
        subject_type="candidate",
        subject_id=cand["cand_id"],
    )
    assert moved[0].user_id != tara.user_id
    # without any requisition the role falls back to the escalation path, never to nobody
    fallback = r.resolve(sysconn, ["hiring_manager"], context={})
    assert fallback[0].user_id == people["kavya.iyer"].user_id


def test_resolver_keeps_requester_subject_and_approver_distinct(kernel, sysconn, people):
    r = ApproverResolver(kernel.company)
    meera, suresh = people["meera.rao"], people["suresh.iyengar"]
    # Meera resigns: her reporting manager is Suresh; if Suresh were also the requester the chain must move up
    chain = r.resolve(
        sysconn,
        ["reporting_manager"],
        subject_emp_id=meera.emp_id,
        subject_user_id=meera.user_id,
        requester_user_id=suresh.user_id,
    )
    assert chain[0].user_id not in (meera.user_id, suresh.user_id)
    # the Head of HR cannot approve her own matter: falls through to the CEO
    kavya = people["kavya.iyer"]
    chain2 = r.resolve(
        sysconn,
        ["hr_head"],
        subject_emp_id=kavya.emp_id,
        subject_user_id=kavya.user_id,
        requester_user_id=kavya.user_id,
    )
    assert chain2[0].user_id == people["anand.krishnan"].user_id


def test_policy_owner_resolves_by_domain(kernel, sysconn, people):
    r = ApproverResolver(kernel.company)
    ravi = people["ravi.nair"]
    asset = r.resolve(
        sysconn,
        ["policy_owner"],
        subject_emp_id=ravi.emp_id,
        context={"action": "asset.nonstandard"},
    )
    wfh = r.resolve(
        sysconn, ["policy_owner"], subject_emp_id=ravi.emp_id, context={"action": "wfh.over_limit"}
    )
    assert asset[0].user_id == people["dev.khanna"].user_id
    assert wfh[0].user_id == people["meera.rao"].user_id


def test_two_person_parallel_decision_needs_two_distinct_humans(kernel, sysconn, settings, people):
    ravi, nisha, kavya = people["ravi.nair"], people["nisha.verma"], people["kavya.iyer"]
    d = kernel.pdp.decide(
        sysconn, PolicyRequest(Principal.system(), action="fnf.release", is_write=True)
    )
    task = kernel.tasks.create(
        sysconn,
        kind="approval",
        title="Release F&F",
        action="fnf.release",
        decision=d,
        mode="parallel",
        subject_type="employee",
        subject_id=ravi.emp_id,
        subject_emp_id=ravi.emp_id,
        subject_user_id=ravi.user_id,
    )
    assert task["approvals_needed"] == 2 and task["mode"] == "parallel"
    tok, _ = step_up(sysconn, nisha, settings.demo_password, task["task_id"])
    t = kernel.tasks.decide(sysconn, task["task_id"], nisha, "approved", step_up_token_id=tok)
    assert t["status"] == "open" and t["approvals_done"] == 1
    tok_again, _ = step_up(sysconn, nisha, settings.demo_password, task["task_id"])
    with pytest.raises(PolicyDenied):
        kernel.tasks.decide(sysconn, task["task_id"], nisha, "approved", step_up_token_id=tok_again)
    tok2, _ = step_up(sysconn, kavya, settings.demo_password, task["task_id"])
    t = kernel.tasks.decide(sysconn, task["task_id"], kavya, "approved", step_up_token_id=tok2)
    assert (
        t["status"] == "approved"
        and t["approvals_done"] == 2
        and t["decided_by_user_id"] == kavya.user_id
    )


def test_assigning_a_task_to_an_agent_is_impossible(kernel, sysconn, people):
    with pytest.raises(TaskError):
        kernel.tasks.create(
            sysconn, kind="review", title="x", assignee_user_ids=["agent:concierge"]
        )


def test_delegation_to_agent_is_refused_and_to_human_moves_the_task(kernel, sysconn, people):
    ravi, meera, suresh = people["ravi.nair"], people["meera.rao"], people["suresh.iyengar"]
    task = kernel.tasks.create(
        sysconn,
        kind="review",
        title="Confirm day-1 plan",
        chain_roles=["reporting_manager"],
        subject_type="employee",
        subject_id=ravi.emp_id,
        subject_emp_id=ravi.emp_id,
        subject_user_id=ravi.user_id,
        step_up_required=False,
    )
    assert task["assignee_user_id"] == meera.user_id
    with pytest.raises(PolicyDenied):
        kernel.tasks.delegate(sysconn, task["task_id"], meera, "agent:concierge")
    with pytest.raises(PolicyDenied):
        kernel.tasks.delegate(sysconn, task["task_id"], meera, ravi.user_id)  # the subject
    moved = kernel.tasks.delegate(sysconn, task["task_id"], meera, suresh.user_id, "on leave")
    assert moved["assignee_user_id"] == suresh.user_id
    with pytest.raises(PolicyDenied):
        kernel.tasks.decide(sysconn, task["task_id"], meera, "approved")
    done = kernel.tasks.decide(sysconn, task["task_id"], suresh, "approved", "looks good")
    assert done["status"] == "approved"


def test_inbox_lists_tasks_for_the_named_person_only(kernel, sysconn, people):
    ravi, meera, asha = people["ravi.nair"], people["meera.rao"], people["asha.pillai"]
    task = kernel.tasks.create(
        sysconn,
        kind="review",
        title="Inbox test",
        chain_roles=["reporting_manager"],
        subject_type="employee",
        subject_id=ravi.emp_id,
        subject_emp_id=ravi.emp_id,
        subject_user_id=ravi.user_id,
        step_up_required=False,
    )
    ids_meera = {t["task_id"] for t in kernel.tasks.inbox(sysconn, meera)}
    ids_asha = {t["task_id"] for t in kernel.tasks.inbox(sysconn, asha)}
    assert task["task_id"] in ids_meera and task["task_id"] not in ids_asha
    notes = sysconn.execute(
        "select user_id, body from notification where user_id = %s order by id desc limit 1",
        (meera.user_id,),
    ).fetchone()
    assert notes is not None and "named reporting manager" in notes["body"]


FAST_SLA = {"remind": "PT1H", "escalate_after": "PT2H", "escalate_to": "hr_head"}


def test_escalation_never_lands_on_someone_who_already_approved(kernel, sysconn, people):
    """Found by the full-size benchmark: the Head of HR approved first, the manager sat on the
    task, and escalation handed it back to the Head of HR, whom the two-person trigger then
    refused. Escalation now walks up the reporting line past anyone who already approved."""
    ravi, meera, kavya, anand = (
        people[x] for x in ("ravi.nair", "meera.rao", "kavya.iyer", "anand.krishnan")
    )
    task = kernel.tasks.create(
        sysconn,
        kind="approval",
        title="Two people confirm the transfer",
        chain_roles=["hr_head", "reporting_manager"],
        subject_type="employee",
        subject_id=ravi.emp_id,
        subject_emp_id=ravi.emp_id,
        subject_user_id=ravi.user_id,
        sla=FAST_SLA,
    )
    assert [c["user_id"] for c in task["chain"]] == [kavya.user_id, meera.user_id]
    t = kernel.tasks.decide(sysconn, task["task_id"], kavya, "approved", "fine by HR")
    assert t["approvals_done"] == 1 and t["assignee_user_id"] == meera.user_id
    time.sleep(0.05)  # PT2H on the fast test clock
    swept = kernel.tasks.sweep(sysconn)
    t = kernel.tasks.get(sysconn, task["task_id"])
    assert swept["escalated"] >= 1 and t["status"] == "open" and t["approvals_done"] == 1
    assert t["assignee_user_id"] == anand.user_id, "past the Head of HR, who already approved"
    assert t["chain"][-1]["escalated"] is True and t["chain"][-1]["user_id"] == anand.user_id
    assert t["context"]["escalated"]["to"] == anand.user_id
    t = kernel.tasks.decide(sysconn, task["task_id"], anand, "approved", "agreed")
    assert t["status"] == "approved" and t["approvals_done"] == 2
    approvers = {
        r["approver_user_id"]
        for r in sysconn.execute(
            "select approver_user_id from approval where task_id = %s", (task["task_id"],)
        ).fetchall()
    }
    assert approvers == {kavya.user_id, anand.user_id}


def test_next_approver_after_an_escalated_approval_is_a_distinct_person(kernel, sysconn, people):
    """The manager does not respond, the task escalates to the Head of HR who is also second in
    the chain. Her approval counts once; the second approval goes to the manager, not to her."""
    ravi, meera, kavya = (people[x] for x in ("ravi.nair", "meera.rao", "kavya.iyer"))
    task = kernel.tasks.create(
        sysconn,
        kind="approval",
        title="Two people confirm the transfer",
        chain_roles=["reporting_manager", "hr_head"],
        subject_type="employee",
        subject_id=ravi.emp_id,
        subject_emp_id=ravi.emp_id,
        subject_user_id=ravi.user_id,
        sla=FAST_SLA,
    )
    assert [c["user_id"] for c in task["chain"]] == [meera.user_id, kavya.user_id]
    time.sleep(0.05)
    kernel.tasks.sweep(sysconn)
    t = kernel.tasks.get(sysconn, task["task_id"])
    assert t["assignee_user_id"] == kavya.user_id and len(t["chain"]) == 3
    t = kernel.tasks.decide(sysconn, task["task_id"], kavya, "approved", "fine by HR")
    assert t["status"] == "open" and t["approvals_done"] == 1
    assert t["assignee_user_id"] == meera.user_id, "the only distinct person left in the chain"
    with pytest.raises(PolicyDenied):
        kernel.tasks.decide(sysconn, task["task_id"], kavya, "approved", "again")
    t = kernel.tasks.decide(sysconn, task["task_id"], meera, "approved", "agreed")
    assert t["status"] == "approved" and t["approvals_done"] == 2


def test_escalation_with_no_distinct_human_reminds_instead(kernel, sysconn, people):
    """When nobody distinct exists within four hops the task stays where it is and is reminded.
    It is never approved for anyone."""
    anand, kavya = people["anand.krishnan"], people["kavya.iyer"]
    # the CEO is the subject, so the escalation role (Head of HR) is the only approver and her
    # manager is the excluded subject
    task = kernel.tasks.create(
        sysconn,
        kind="approval",
        title="Confirm the CEO's address change",
        chain_roles=["hr_head"],
        subject_type="employee",
        subject_id=anand.emp_id,
        subject_emp_id=anand.emp_id,
        subject_user_id=anand.user_id,
        sla=FAST_SLA,
    )
    assert task["assignee_user_id"] == kavya.user_id
    time.sleep(0.05)
    swept = kernel.tasks.sweep(sysconn)
    t = kernel.tasks.get(sysconn, task["task_id"])
    assert swept["escalated"] == 0 and swept["reminded"] >= 1
    assert t["status"] == "open" and t["assignee_user_id"] == kavya.user_id
    assert "escalation_skipped" in t["context"] and "escalated" not in t["context"]
