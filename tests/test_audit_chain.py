import psycopg
import pytest

from peopleos.kernel.audit import AuditEvent, append, verify
from peopleos.kernel.db import DbContext

pytestmark = pytest.mark.db


def test_append_and_verify(db, seeded):
    with db.tx(admin=True) as conn:
        for i in range(3):
            append(
                conn,
                AuditEvent(
                    actor_type="agent",
                    actor_id="agent:doc_verifier",
                    acting_for="E10003",
                    action=f"test.action.{i}",
                    decision="ALLOW",
                    cost_inr=0.0118,
                ),
            )
        res = verify(conn)
    assert res.ok and res.checked >= 3


@pytest.mark.governance
def test_app_role_cannot_update_or_delete_audit(db, seeded):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.tx(DbContext.system()) as conn:
            conn.execute("update audit_event set reasoning = 'edited' where seq = 1")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.tx(DbContext.system()) as conn:
            conn.execute("delete from audit_event where seq = 1")


@pytest.mark.governance
def test_trigger_blocks_even_the_superuser(db, seeded):
    with pytest.raises(psycopg.errors.RaiseException):
        with db.tx(admin=True) as conn:
            conn.execute("update audit_event set reasoning = 'edited' where seq = 1")


@pytest.mark.governance
def test_tampering_is_detected(conn):
    """Scenario 6: a DBA disables the trigger and edits a row; the verifier reports that row.

    Runs inside a rolled-back transaction so the shared test database keeps an intact chain."""
    for i in range(2):
        append(conn, AuditEvent(actor_type="system", actor_id="t", action=f"tamper.setup.{i}"))
    target = conn.execute(
        "select seq from audit_event order by seq desc limit 1 offset 1"
    ).fetchone()["seq"]
    conn.execute("alter table audit_event disable trigger audit_event_append_only")
    conn.execute("update audit_event set reasoning = 'quietly edited' where seq = %s", (target,))
    conn.execute("alter table audit_event enable trigger audit_event_append_only")
    res = verify(conn)
    assert not res.ok and res.first_bad_seq == target
    # partial verification from the next row still works
    res2 = verify(conn, start_seq=target + 1)
    assert res2.ok
