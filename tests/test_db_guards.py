"""Layer 3 (database) guards and row-level security."""

import psycopg
import pytest

from peopleos.kernel.db import DbContext

pytestmark = [pytest.mark.db, pytest.mark.governance]


def _emp(conn, email):
    return conn.execute("select emp_id from user_account where email = %s", (email,)).fetchone()[
        "emp_id"
    ]


def test_seed_counts(seeded):
    assert seeded["people"] >= 1795 and seeded["candidates"] >= 50


def test_agent_cannot_be_an_approver(conn):
    conn.execute(
        "insert into human_task(task_id, kind, decision_id, status) values ('T-agent', 'approval', 'resignation.accept', 'open')"
    )
    with pytest.raises(psycopg.errors.RaiseException, match="not an active human"):
        conn.execute(
            "insert into approval(task_id, approver_user_id, decision, step_up_verified) values ('T-agent', 'agent:concierge', 'approved', true)"
        )


def test_reserved_approval_needs_step_up(conn):
    kavya = _emp(conn, "kavya.iyer@tbo.example")
    conn.execute(
        "insert into human_task(task_id, kind, decision_id, status) values ('T-stepup', 'approval', 'resignation.accept', 'open')"
    )
    with pytest.raises(psycopg.errors.RaiseException, match="step-up"):
        conn.execute(
            "insert into approval(task_id, approver_user_id, decision, step_up_verified) values ('T-stepup', %s, 'approved', false)",
            (kavya,),
        )


def test_separation_of_duties(conn):
    ravi = _emp(conn, "ravi.nair@tbo.example")
    conn.execute(
        "insert into human_task(task_id, kind, decision_id, status, subject_user_id) values ('T-sod', 'approval', 'resignation.accept', 'open', %s)",
        (ravi,),
    )
    with pytest.raises(psycopg.errors.RaiseException, match="separation of duties"):
        conn.execute(
            "insert into approval(task_id, approver_user_id, decision, step_up_verified) values ('T-sod', %s, 'approved', true)",
            (ravi,),
        )


def test_reserved_action_requires_matching_approval(conn):
    meera = _emp(conn, "meera.rao@tbo.example")
    # one of Meera's reports that no other test has resigned (so no reserved action exists yet)
    ravi = conn.execute(
        """select e.emp_id from employment e
            where e.valid_to is null and e.status = 'active' and e.manager_emp_id = %s
              and not exists (select 1 from reserved_action r where r.subject_id = e.emp_id)
            order by e.emp_id limit 1""",
        (meera,),
    ).fetchone()["emp_id"]
    conn.execute(
        "insert into human_task(task_id, kind, decision_id, status, subject_user_id) values ('T-ra', 'approval', 'resignation.accept', 'open', %s)",
        (ravi,),
    )
    # a developer tries to write the reserved effect directly, without any approval row
    with pytest.raises(psycopg.errors.RaiseException, match="layer 3"):
        with conn.transaction():
            conn.execute(
                "insert into reserved_action(decision_id, action, subject_type, subject_id, task_id, approved_by, approval_id) values ('resignation.accept','resignation.accept','employee',%s,'T-ra',%s, 999999)",
                (ravi, meera),
            )
    # employment cannot enter notice without a recorded reserved action
    with pytest.raises(
        psycopg.errors.RaiseException, match="needs a human-approved reserved action"
    ):
        with conn.transaction():
            conn.execute(
                "update employment set status = 'on_notice' where emp_id = %s and valid_to is null",
                (ravi,),
            )
    # the proper path: approval (human, step-up) -> task approved -> reserved action -> status change
    conn.execute(
        "insert into approval(task_id, approver_user_id, decision, step_up_verified) values ('T-ra', %s, 'approved', true)",
        (meera,),
    )
    conn.execute(
        "update human_task set status = 'approved', decided_by_user_id = %s, decided_at = now() where task_id = 'T-ra'",
        (meera,),
    )
    appr = conn.execute("select approval_id from approval where task_id = 'T-ra'").fetchone()[
        "approval_id"
    ]
    conn.execute(
        "insert into reserved_action(decision_id, action, subject_type, subject_id, task_id, approved_by, approval_id) values ('resignation.accept','resignation.accept','employee',%s,'T-ra',%s,%s)",
        (ravi, meera, appr),
    )
    conn.execute(
        "update employment set status = 'on_notice' where emp_id = %s and valid_to is null", (ravi,)
    )
    assert (
        conn.execute(
            "select status from employment where emp_id = %s and valid_to is null", (ravi,)
        ).fetchone()["status"]
        == "on_notice"
    )


def test_task_cannot_be_approved_by_agent(conn):
    conn.execute(
        "insert into human_task(task_id, kind, decision_id, status) values ('T-agent2', 'approval', 'hiring.final', 'open')"
    )
    with pytest.raises(psycopg.errors.RaiseException, match="non-human"):
        conn.execute(
            "update human_task set status = 'approved', decided_by_user_id = 'agent:ranker' where task_id = 'T-agent2'"
        )


def test_delegation_to_agent_impossible(conn):
    meera = _emp(conn, "meera.rao@tbo.example")
    with pytest.raises(psycopg.errors.RaiseException, match="not a human"):
        conn.execute(
            "insert into delegation(from_user_id, to_user_id, from_date, to_date) values (%s, 'agent:concierge', current_date, current_date + 7)",
            (meera,),
        )


def test_two_person_rule(conn):
    kavya = _emp(conn, "kavya.iyer@tbo.example")
    conn.execute(
        "insert into human_task(task_id, kind, decision_id, status, approvals_needed) values ('T-two', 'approval', 'statutory.signoff', 'open', 2)"
    )
    conn.execute(
        "insert into approval(task_id, approver_user_id, decision, step_up_verified) values ('T-two', %s, 'approved', true)",
        (kavya,),
    )
    with pytest.raises(psycopg.errors.RaiseException, match="two-person"):
        conn.execute(
            "insert into approval(task_id, approver_user_id, decision, step_up_verified) values ('T-two', %s, 'approved', true)",
            (kavya,),
        )


# ---------------- row-level security ----------------
def _ctx(conn, email, roles=None):
    row = conn.execute(
        "select user_id, emp_id, roles from user_account where email = %s", (email,)
    ).fetchone()
    return DbContext(
        user_id=row["user_id"], emp_id=row["emp_id"], roles=tuple(roles or row["roles"])
    )


def test_rls_employee_sees_only_self(db, seeded):
    with db.tx(admin=True) as c:
        ravi = _ctx(c, "ravi.nair@tbo.example")
    with db.tx(ravi) as c:
        rows = c.execute("select person_id from person").fetchall()
        assert len(rows) == 1
        assert (
            c.execute("select count(*) as n from employment where valid_to is null").fetchone()["n"]
            == 1
        )
        assert c.execute("select count(*) as n from vault.complaint").fetchone()["n"] == 0


def test_rls_manager_sees_direct_reports(db, seeded):
    with db.tx(admin=True) as c:
        meera = _ctx(c, "meera.rao@tbo.example")
        expected = c.execute(
            "select count(*) as n from employment where valid_to is null and (manager_emp_id = %s or emp_id = %s)",
            (meera.emp_id, meera.emp_id),
        ).fetchone()["n"]
    with db.tx(meera) as c:
        assert (
            c.execute("select count(*) as n from employment where valid_to is null").fetchone()["n"]
            == expected
        )
        assert expected >= 4


def test_rls_hr_ops_sees_all_and_agent_sees_nothing(db, seeded):
    with db.tx(admin=True) as c:
        arjun = _ctx(c, "arjun.mehta@tbo.example")
        total = c.execute("select count(*) as n from person").fetchone()["n"]
    with db.tx(arjun) as c:
        assert c.execute("select count(*) as n from person").fetchone()["n"] == total
    with db.tx(DbContext(user_id="agent:concierge", roles=("agent",))) as c:
        assert c.execute("select count(*) as n from person").fetchone()["n"] == 0


def test_rls_complaint_vault_icc_only(db, seeded):
    with db.tx(admin=True) as c:
        sunita = _ctx(c, "sunita.menon@tbo.example")
        kavya = _ctx(c, "kavya.iyer@tbo.example")
    with db.tx(DbContext.system()) as c:
        c.execute(
            "insert into vault.complaint(complaint_id, route_type, content_enc) values ('C-1', 'posh', 'v1:x:y:z') on conflict do nothing"
        )
    with db.tx(kavya) as c:  # even the Head of HR cannot read the vault
        assert c.execute("select count(*) as n from vault.complaint").fetchone()["n"] == 0
    with db.tx(sunita) as c:
        assert c.execute("select count(*) as n from vault.complaint").fetchone()["n"] >= 1
