"""Privacy jobs (deliverable H): the DSAR export, erasure by anonymisation with a tombstone,
and the retention job.

Plain words for a new developer:

* **DSAR export** (`dsar_export`) builds one JSON document with everything the platform holds
  about one person, in clear. The person gets it for their own record (DPDP right of access);
  compliance gets it when handling a request. Sensitive fields are decrypted here, on the server,
  never sent to a model, and the export itself is recorded (``dsar_request`` + audit event).
* **Erasure** (`anonymise`) overwrites the identifiers, nulls every encrypted field and its
  last-4 copy, deletes chat history, notifications and chat-channel links, and leaves the person
  and employment rows in place as a **tombstone**. Runs, tasks, leave entries and the audit chain
  keep pointing at a valid id, and the audit chain is never rewritten (its summaries carry
  pseudonyms, not names). The operation is itself appended to the audit chain.
* **Retention** (`run_retention`) deletes log rows that have served their purpose after the
  number of days in ``config/governance.yaml`` (``retention:``) and anonymises exited people
  once the statutory hold has passed. Every table it touches gets a ``retention_job_log`` row,
  which the Impact dashboard shows as "Last retention job".

Who may call what is decided by the PDP in the API layer (``raise_dsar`` for your own export,
``run_dsar``, ``erase_personal_data`` and ``run_retention`` for compliance). Agents are refused
in the kernel (``AGENT_NEVER_ACTIONS``). Rows are changed under the *system* database context
because row-level security would otherwise hide another person's chat history from compliance.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg

from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.crypto.envelope import get_envelope

DEFAULT_RETENTION: dict[str, Any] = {
    "chat_message_days": 180,
    "notification_days": 90,
    "read_access_log_days": 365,
    "model_payload_log_days": 90,
    "exited_anonymise_after_days": 2555,
    "hold_flag": "statutory_hold",
    "dsar_sla_days": 30,
}

# table, timestamp column, config key. Rows older than the configured days are deleted.
AGED_TABLES: tuple[tuple[str, str, str], ...] = (
    ("chat_message", "created_at", "chat_message_days"),
    ("chat_conversation", "last_message_at", "chat_message_days"),
    ("notification", "created_at", "notification_days"),
    ("read_access_log", "ts", "read_access_log_days"),
    ("model_payload_log", "ts", "model_payload_log_days"),
)

ERASED_FIRST_NAME = "Erased"
ERASED_LAST_NAME = "Record"


class ErasureRefused(Exception):
    """The record may not be erased yet (active person, statutory hold, already erased)."""


def retention_policy(raw: dict[str, Any]) -> dict[str, Any]:
    """The retention section of governance.yaml with defaults filled in."""
    out = dict(DEFAULT_RETENTION)
    out.update({k: v for k, v in (raw.get("retention") or {}).items() if v is not None})
    return out


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def _rows(conn: psycopg.Connection[Any], sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    return [_jsonable(dict(r)) for r in conn.execute(sql, params).fetchall()]


def _lookup(conn: psycopg.Connection[Any], emp_id: str) -> dict[str, Any]:
    row = conn.execute(
        "select e.emp_id, e.person_id, e.status, e.exit_date, p.anonymised_at, p.dpdp_flags "
        "from employment e join person p on p.person_id = e.person_id "
        "where e.emp_id = %s and e.valid_to is null",
        (emp_id,),
    ).fetchone()
    if row is None:
        raise LookupError(f"no current employment row for {emp_id}")
    return dict(row)


def _account_ids(conn: psycopg.Connection[Any], emp_id: str, person_id: str) -> list[str]:
    return [
        str(r["user_id"])
        for r in conn.execute(
            "select user_id from user_account where emp_id = %s or person_id = %s",
            (emp_id, person_id),
        ).fetchall()
    ]


def _run_ids(conn: psycopg.Connection[Any], emp_id: str, person_id: str) -> list[str]:
    return [
        str(r["run_id"])
        for r in conn.execute(
            "select run_id from workflow_run where subject_id in (%s, %s)", (emp_id, person_id)
        ).fetchall()
    ]


# ---- DSAR export ----------------------------------------------------------------------------
def dsar_export(
    conn: psycopg.Connection[Any], emp_id: str, *, requested_by: str, actor_type: str = "human"
) -> dict[str, Any]:
    """Everything held about one person, in clear, plus the disclosure log (who revealed what).

    Records the export as a resolved ``dsar_request`` of type ``access`` and appends an audit
    event. Raises LookupError when there is no such person.
    """
    rec = _lookup(conn, emp_id)
    person_id = str(rec["person_id"])
    env = get_envelope()

    def clear(value: str | None) -> str | None:
        return env.decrypt(value, conn) if value else None

    p = conn.execute("select * from person where person_id = %s", (person_id,)).fetchone()
    assert p is not None
    person = {
        "person_id": person_id,
        "first_name": p["first_name"],
        "last_name": p["last_name"],
        "email": p["email"],
        "dob": p["dob"],
        "city": p["city"],
        "phone": clear(p["phone_enc"]),
        "address": clear(p["address_enc"]),
        "aadhaar": clear(p["aadhaar_enc"]),
        "pan": clear(p["pan_enc"]),
        "bank_account": clear(p["bank_account_enc"]),
        "ifsc": p["ifsc"],
        "uan": clear(p["uan_enc"]),
        "dpdp_flags": p["dpdp_flags"],
        "anonymised_at": p["anonymised_at"],
        "created_at": p["created_at"],
    }
    accounts = _account_ids(conn, emp_id, person_id)
    run_ids = _run_ids(conn, emp_id, person_id)
    sections: dict[str, Any] = {
        "person": _jsonable(person),
        "employment": _rows(
            conn,
            "select emp_id, org_unit_id, manager_emp_id, title, level_key, band_key, job_family, "
            "employment_type, status, join_date, resignation_date, last_working_day, exit_date, "
            "monthly_gross_inr, valid_from, valid_to, change_reason from employment "
            "where emp_id = %s order by valid_from",
            (emp_id,),
        ),
        "leave_ledger": _rows(
            conn,
            "select leave_type, days, entry_kind, from_date, to_date, status, note, created_at "
            "from leave_ledger where emp_id = %s order by created_at",
            (emp_id,),
        ),
        "accounts": _rows(
            conn,
            "select user_id, email, roles, active, created_at, last_login_at from user_account "
            "where user_id = any(%s) order by user_id",
            (accounts,),
        ),
        "workflow_runs": _rows(
            conn,
            "select run_id, workflow_id, pack, state, started_at, ended_at from workflow_run "
            "where run_id = any(%s) order by started_at",
            (run_ids,),
        ),
        "tasks_about_me": _rows(
            conn,
            "select task_id, kind, action, status, decision, reason, created_at, decided_at "
            "from human_task where subject_id in (%s, %s) or subject_user_id = any(%s) "
            "order by created_at",
            (emp_id, person_id, accounts),
        ),
        "chat_messages": _rows(
            conn,
            "select channel, direction, text, created_at from chat_message "
            "where user_id = any(%s) order by created_at",
            (accounts,),
        ),
        "chat_conversations": _rows(
            conn,
            "select channel, title, status, started_at, last_message_at, ended_at "
            "from chat_conversation where user_id = any(%s) order by started_at",
            (accounts,),
        ),
        "notifications": _rows(
            conn,
            "select channel, title, body, read_at, created_at from notification "
            "where user_id = any(%s) order by created_at",
            (accounts,),
        ),
        "inbox_state": _rows(
            conn,
            "select item_kind, item_id, read_at, deleted_at, updated_at from inbox_item_state "
            "where user_id = any(%s) order by updated_at",
            (accounts,),
        ),
        "channel_links": _rows(
            conn,
            "select channel, external_id, display, verified_by, linked_at from channel_identity "
            "where user_id = any(%s) order by linked_at",
            (accounts,),
        ),
        "consents": _rows(
            conn,
            "select purpose, notice_version, granted_at, withdrawn_at, channel from consent "
            "where subject_id in (%s, %s) order by granted_at",
            (emp_id, person_id),
        ),
        "disclosure_log": _rows(
            conn,
            "select ts, user_id as revealed_by, field, purpose, run_id from field_reveal_log "
            "where person_id = %s order by ts",
            (person_id,),
        ),
        "model_payloads": _rows(
            conn,
            "select ts, provider, model, purpose, fields_sent, fields_dropped from model_payload_log "
            "where run_id = any(%s) order by ts",
            (run_ids,),
        ),
        "requests": _rows(
            conn,
            "select request_id, request_type, status, sla_due, resolved_at, created_at "
            "from dsar_request where person_id = %s order by created_at",
            (person_id,),
        ),
    }
    counts = {k: (len(v) if isinstance(v, list) else 1) for k, v in sections.items()}
    request_id = f"dsar_{secrets.token_hex(6)}"
    conn.execute(
        "insert into dsar_request(request_id, person_id, request_type, status, payload, "
        "owner_user_id, resolved_at) values (%s, %s, 'access', 'resolved', %s::jsonb, %s, now())",
        (request_id, person_id, json.dumps({"sections": counts}), requested_by),
    )
    append(
        conn,
        AuditEvent(
            actor_type=actor_type,
            actor_id=requested_by,
            action="dsar.export",
            decision="INFO",
            subject_type="person",
            subject_id=person_id,
            output_summary={"request_id": request_id, "sections": counts},
        ),
    )
    return {
        "request_id": request_id,
        "generated_at": datetime.now(UTC).isoformat(),
        "subject": {"emp_id": emp_id, "person_id": person_id},
        "requested_by": requested_by,
        "note": (
            "This export was produced on the server from the encrypted record. "
            "Sensitive fields were decrypted for you alone; no model was involved."
        ),
        "sections": sections,
    }


# ---- erasure by anonymisation + tombstone --------------------------------------------------
def anonymise(
    conn: psycopg.Connection[Any],
    emp_id: str,
    *,
    actor: str,
    reason: str,
    hold_days: int | None = None,
    hold_flag: str = "statutory_hold",
    actor_type: str = "human",
    today: date | None = None,
) -> dict[str, Any]:
    """Erase one exited person's identifiers; keep the rows as a tombstone.

    Refuses (ErasureRefused) when the person is still active, is already anonymised, carries the
    statutory-hold flag, or left less than ``hold_days`` ago without asking for erasure (an open
    ``dsar_request`` of type ``erasure`` counts as asking). Raises LookupError for an unknown id.
    """
    rec = _lookup(conn, emp_id)
    person_id = str(rec["person_id"])
    today = today or date.today()
    if rec["anonymised_at"] is not None:
        raise ErasureRefused(f"{emp_id} was already anonymised on {rec['anonymised_at']:%Y-%m-%d}")
    if rec["status"] not in ("exited", "archived"):
        raise ErasureRefused(
            f"only an exited person can be erased; {emp_id} is '{rec['status']}'. "
            "Run the exit first."
        )
    flags = rec["dpdp_flags"] or {}
    if flags.get(hold_flag):
        raise ErasureRefused(
            f"a {hold_flag} is set on {emp_id}; compliance must lift it before erasure"
        )
    requested = (
        conn.execute(
            "select 1 from dsar_request where person_id = %s and request_type = 'erasure' "
            "and status = 'open'",
            (person_id,),
        ).fetchone()
        is not None
    )
    if hold_days is not None and not requested and rec["exit_date"] is not None:
        hold_until = rec["exit_date"] + timedelta(days=int(hold_days))
        if today < hold_until:
            raise ErasureRefused(
                f"statutory hold until {hold_until:%Y-%m-%d}: before that date erasure needs an "
                "open erasure request from the person"
            )

    counts: dict[str, int] = {}
    accounts = _account_ids(conn, emp_id, person_id)
    run_ids = _run_ids(conn, emp_id, person_id)

    def do(key: str, sql: str, params: tuple[Any, ...]) -> None:
        counts[key] = conn.execute(sql, params).rowcount

    # per-run tokens and run/task copies that may carry personal data
    do("pii_tokens_deleted", "delete from pii_token_vault where run_id = any(%s)", (run_ids,))
    do(
        "step_outputs_cleared",
        "update step_run set output = null, input_ref = null where run_id = any(%s)",
        (run_ids,),
    )
    do(
        "runs_tombstoned",
        "update workflow_run set context = '{\"anonymised\": true}'::jsonb where run_id = any(%s)",
        (run_ids,),
    )
    do(
        "tasks_tombstoned",
        "update human_task set context = '{\"anonymised\": true}'::jsonb, suggested_action = null "
        "where subject_id in (%s, %s) or run_id = any(%s)",
        (emp_id, person_id, run_ids),
    )
    # accounts, conversations and chat-channel links
    do(
        "accounts_disabled",
        "update user_account set email = 'erased-' || lower(user_id) || '@erased.invalid', "
        "password_hash = null, active = false where user_id = any(%s)",
        (accounts,),
    )
    do("chat_messages_deleted", "delete from chat_message where user_id = any(%s)", (accounts,))
    do(
        "chat_conversations_deleted",
        "delete from chat_conversation where user_id = any(%s)",
        (accounts,),
    )
    do("notifications_deleted", "delete from notification where user_id = any(%s)", (accounts,))
    do("inbox_state_deleted", "delete from inbox_item_state where user_id = any(%s)", (accounts,))
    do("channel_links_deleted", "delete from channel_identity where user_id = any(%s)", (accounts,))
    do("link_codes_deleted", "delete from channel_link_code where user_id = any(%s)", (accounts,))
    # statutory records stay, free text and salary go
    do(
        "leave_notes_cleared",
        "update leave_ledger set note = null where emp_id = %s and note is not null",
        (emp_id,),
    )
    do(
        "salary_cleared",
        "update employment set monthly_gross_inr = null where emp_id = %s "
        "and monthly_gross_inr is not null",
        (emp_id,),
    )
    do(
        "employment_archived",
        "update employment set status = 'archived', changed_by = %s, change_reason = %s "
        "where emp_id = %s and valid_to is null",
        (actor, f"anonymised: {reason}"[:200], emp_id),
    )
    do("diversity_deleted", "delete from diversity_voluntary where person_id = %s", (person_id,))
    # the tombstone: ids stay, identifiers go
    do(
        "person_anonymised",
        "update person set first_name = %s, last_name = %s, "
        "email = 'erased-' || lower(person_id) || '@erased.invalid', dob = null, city = null, "
        "phone_enc = null, phone_last4 = null, address_enc = null, aadhaar_enc = null, "
        "aadhaar_last4 = null, pan_enc = null, pan_last4 = null, bank_account_enc = null, "
        "bank_last4 = null, ifsc = null, uan_enc = null, uan_last4 = null, "
        "anonymised_at = now(), updated_at = now() where person_id = %s",
        (ERASED_FIRST_NAME, ERASED_LAST_NAME, person_id),
    )
    conn.execute(
        "update dsar_request set status = 'resolved', resolved_at = now() "
        "where person_id = %s and request_type = 'erasure' and status = 'open'",
        (person_id,),
    )
    request_id = f"dsar_{secrets.token_hex(6)}"
    conn.execute(
        "insert into dsar_request(request_id, person_id, request_type, status, payload, "
        "owner_user_id, resolved_at) values (%s, %s, 'erasure', 'resolved', %s::jsonb, %s, now())",
        (
            request_id,
            person_id,
            json.dumps({"reason": reason, "requested_by_subject": requested, "counts": counts}),
            actor,
        ),
    )
    append(
        conn,
        AuditEvent(
            actor_type=actor_type,
            actor_id=actor,
            action="person.anonymised",
            decision="INFO",
            subject_type="person",
            subject_id=person_id,
            output_summary={"emp_id": emp_id, "reason": reason, "counts": counts},
            security=True,
        ),
    )
    return {
        "emp_id": emp_id,
        "person_id": person_id,
        "request_id": request_id,
        "requested_by_subject": requested,
        "counts": counts,
    }


# ---- retention job --------------------------------------------------------------------------
def _log_job(
    conn: psycopg.Connection[Any], entity: str, action: str, affected: int, details: dict[str, Any]
) -> dict[str, Any]:
    conn.execute(
        "insert into retention_job_log(entity, action, affected, details) values (%s, %s, %s, %s::jsonb)",
        (entity, action, affected, json.dumps(details, default=str)),
    )
    return {"entity": entity, "action": action, "affected": affected, **details}


def run_retention(
    conn: psycopg.Connection[Any],
    raw_governance: dict[str, Any],
    *,
    dry_run: bool = False,
    actor: str = "system",
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Apply the retention policy once. Returns one row per entity; each is also logged.

    ``dry_run`` counts what would go and logs it with action ``dry_run`` so the dashboard shows
    the rehearsal too.
    """
    policy = retention_policy(raw_governance)
    out: list[dict[str, Any]] = []
    for table, column, key in AGED_TABLES:
        days = int(policy.get(key) or 0)
        if days <= 0:
            continue
        if dry_run:
            row = conn.execute(
                f"select count(*) as n from {table} where {column} < now() - make_interval(days => %s)",
                (days,),
            ).fetchone()
            n = int(row["n"]) if row else 0
        else:
            n = conn.execute(
                f"delete from {table} where {column} < now() - make_interval(days => %s)", (days,)
            ).rowcount
        out.append(_log_job(conn, table, "dry_run" if dry_run else "deleted", n, {"days": days}))
    if dry_run:
        row = conn.execute(
            "select count(*) as n from pii_token_vault where expires_at < now()"
        ).fetchone()
        n = int(row["n"]) if row else 0
    else:
        n = conn.execute("delete from pii_token_vault where expires_at < now()").rowcount
    out.append(
        _log_job(
            conn, "pii_token_vault", "dry_run" if dry_run else "deleted", n, {"rule": "expired"}
        )
    )
    hold_days = int(policy.get("exited_anonymise_after_days") or 0)
    if hold_days > 0:
        hold_flag = str(policy.get("hold_flag") or "statutory_hold")
        today = today or date.today()
        due = conn.execute(
            "select e.emp_id from employment e join person p on p.person_id = e.person_id "
            "where e.valid_to is null and e.status = 'exited' and p.anonymised_at is null "
            "and e.exit_date is not null and e.exit_date < %s "
            "and coalesce((p.dpdp_flags ->> %s)::boolean, false) = false order by e.exit_date",
            (today - timedelta(days=hold_days), hold_flag),
        ).fetchall()
        emp_ids = [str(r["emp_id"]) for r in due]
        done: list[str] = []
        if not dry_run:
            for emp_id in emp_ids:
                anonymise(
                    conn,
                    emp_id,
                    actor=actor,
                    reason=f"retention: exited more than {hold_days} days ago",
                    hold_days=hold_days,
                    hold_flag=hold_flag,
                    actor_type="system",
                    today=today,
                )
                done.append(emp_id)
        out.append(
            _log_job(
                conn,
                "person",
                "dry_run" if dry_run else "anonymised",
                len(emp_ids),
                {"days": hold_days, "emp_ids": (emp_ids if dry_run else done)[:50]},
            )
        )
    return out
