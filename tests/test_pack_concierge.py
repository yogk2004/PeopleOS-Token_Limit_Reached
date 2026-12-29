"""Concierge: commands and embeddings first, confirm before every write, reserved never in chat."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

from peopleos.kernel.db import DbContext

pytestmark = pytest.mark.db

DEMO_PLAIN = [
    "ravi.nair@tbo.example",
    "asha.pillai@tbo.example",
    "karan.malhotra@tbo.example",
    "pooja.desai@tbo.example",
    "priya.sharma@tbo.example",
]


@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


def _login(client, email, settings):
    r = client.post("/api/auth/login", json={"email": email, "password": settings.demo_password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _say(client, hdr, text=None, action=None):
    body = {"channel": "web"}
    if text is not None:
        body["text"] = text
    if action is not None:
        body["action_value"] = action
    r = client.post("/api/chat/messages", json=body, headers=hdr)
    assert r.status_code == 200, r.text
    return r.json()["reply"]


def _sys(kernel):
    return kernel.db.tx(ctx=DbContext.system())


def _holidays() -> set[date]:
    path = Path(__file__).resolve().parent.parent / "companies" / "tbo" / "holidays.yaml"
    return {h["date"] for h in yaml.safe_load(path.read_text(encoding="utf-8"))["holidays"]}


def _next_monday(d: date, weeks_ahead: int) -> date:
    """A Monday about `weeks_ahead` weeks out whose Monday-to-Friday has no public holiday,
    so working-day counts do not depend on the date the suite runs."""
    base = d + timedelta(days=7 * weeks_ahead)
    monday = base + timedelta(days=(7 - base.weekday()) % 7 or 7)
    holidays = _holidays()
    while any(monday + timedelta(days=i) in holidays for i in range(5)):
        monday += timedelta(days=7)
    return monday


def _run(kernel, run_id):
    with _sys(kernel) as conn:
        return kernel.engine.status(conn, run_id)


def _pick_subject(kernel, offset: int) -> tuple[str, str, str]:
    """A synthetic employee with a manager who can log in (never a demo account)."""
    with _sys(kernel) as conn:
        row = conn.execute(
            """select e.emp_id, u.email, mu.email as manager_email
                 from employment e join user_account u on u.emp_id = e.emp_id and u.kind = 'human' and u.active
                 join employment m on m.emp_id = e.manager_emp_id and m.valid_to is null and m.status = 'active'
                 join user_account mu on mu.emp_id = m.emp_id and mu.kind = 'human' and mu.active
                where e.valid_to is null and e.status = 'active' and u.roles = '{employee}'
                  and e.join_date < current_date - interval '3 years' and u.email <> all(%s)
                  and not exists (select 1 from workflow_run r where r.subject_id = e.emp_id and r.workflow_id like 'exit.%%')
                  and not exists (select 1 from human_task h where h.subject_id = e.emp_id and h.status = 'open')
                order by e.emp_id desc offset %s limit 1""",
            (DEMO_PLAIN, offset),
        ).fetchone()
    assert row is not None
    return str(row["emp_id"]), str(row["email"]), str(row["manager_email"])


def test_help_then_balance_by_embedding(client, kernel, settings, scripted):
    ravi = _login(client, "ravi.nair@tbo.example", settings)
    hello = _say(client, ravi, "hello")
    assert "I can help with" in hello["text"] and hello["footnote"].startswith("Every action")
    # not an exact command: nearest-intent over the pack phrases, no model
    bal = _say(client, ravi, "how much leave do I still have?")
    labels = [f[0] for f in bal["facts"]]
    assert any("(CL)" in x for x in labels) and any("(EL)" in x for x in labels)
    assert "no model" in bal["footnote"]
    with _sys(kernel) as conn:
        row = conn.execute(
            "select payload->>'intent' as intent, payload->>'intent_source' as src from chat_message where user_id = 'E10014' and direction = 'out' order by id desc limit 1"
        ).fetchone()
    assert (row["intent"], row["src"]) == ("leave.balance", "embedding")


def test_leave_request_is_confirmed_then_decided_by_rule(client, kernel, settings, scripted):
    ravi = _login(client, "ravi.nair@tbo.example", settings)
    monday = _next_monday(scripted.clock.now().date(), 2)
    preview = _say(client, ravi, f"I need 2 days casual leave from {monday.isoformat()}")
    assert preview["kind"] == "confirm"
    assert ("Working days", "2") in [tuple(f) for f in preview["facts"]]
    assert "no model" in preview["footnote"]
    confirm = next(a for a in preview["actions"] if a["id"] == "confirm")
    # nothing was written yet
    with _sys(kernel) as conn:
        before = conn.execute(
            "select count(*) as n from workflow_run where workflow_id = 'leave.v1' and subject_id = 'E10014'"
        ).fetchone()["n"]
    done = _say(client, ravi, action=confirm["value"])
    assert done["kind"] == "answer" and done["text"].startswith("Submitted")
    with _sys(kernel) as conn:
        runs = conn.execute(
            "select run_id from workflow_run where workflow_id = 'leave.v1' and subject_id = 'E10014' order by started_at desc"
        ).fetchall()
    assert len(runs) == before + 1
    kernel.engine.run_until_idle()
    st = _run(kernel, runs[0]["run_id"])
    assert st.state == "completed" and not st.human_touch
    # the outcome reaches Ravi in his Inbox (folded into the request), never as a chat card
    inbox = client.get("/api/inbox", headers=ravi).json()["items"]
    item = next(i for i in inbox if i["key"] == f"request:{runs[0]['run_id']}")
    assert item["unread"] and item["folder"] == "inbox"
    assert any(m["title"].startswith("Leave approved") for m in item["messages"])
    thread = client.get("/api/chat/messages", headers=ravi).json()["messages"]
    assert thread and all(m["source"] == "chat" for m in thread)
    # a second "yes" has nothing to confirm
    again = _say(client, ravi, "yes")
    assert "nothing waiting" in again["text"].lower()


def test_manager_approves_a_short_notice_leave_from_chat(client, kernel, settings, scripted):
    ravi = _login(client, "ravi.nair@tbo.example", settings)
    today = scripted.clock.now().date()
    start = kernel.calendar.next_working_day(today + timedelta(days=2))
    preview = _say(client, ravi, f"5 days earned leave from {start.isoformat()}")
    assert preview["kind"] == "confirm" and "manager" in preview["text"]
    _say(client, ravi, "yes")
    kernel.engine.run_until_idle()
    meera = _login(client, "meera.rao@tbo.example", settings)
    tasks = _say(client, meera, "tasks")
    line = next(f for f in tasks["facts"] if "approve " in f[1])
    task_id = line[1].split("approve ", 1)[1].split()[0]
    recorded = _say(client, meera, f"approve {task_id} because the team has cover")
    assert recorded["text"].startswith("Recorded: approved")
    kernel.engine.run_until_idle()
    with _sys(kernel) as conn:
        task = kernel.tasks.get(conn, task_id)
        run = kernel.engine.status(conn, task["run_id"])
    assert task["status"] == "approved" and task["decided_by_user_id"] == "E10013"
    assert run.state == "completed"


def test_resignation_from_chat_parks_at_a_reserved_decision(client, kernel, settings, scripted):
    emp_id, email, manager_email = _pick_subject(kernel, 3)
    leaver = _login(client, email, settings)
    preview = _say(client, leaver, "I want to resign")
    assert preview["kind"] == "confirm" and "cannot accept" in preview["text"]
    assert preview["footnote"].startswith("Reserved")
    submitted = _say(client, leaver, "yes")
    assert submitted["text"].startswith("Submitted to")
    kernel.engine.run_until_idle()
    with _sys(kernel) as conn:
        task = conn.execute(
            "select task_id, decision_id, assignee_user_id from human_task where subject_id = %s and status = 'open' and decision_id = 'resignation.accept'",
            (emp_id,),
        ).fetchone()
    assert task is not None
    manager = _login(client, manager_email, settings)
    attempt = _say(client, manager, f"approve {task['task_id']} because fine by me")
    assert attempt["kind"] == "link" and "secure page" in attempt["text"]
    assert attempt["link"] == f"/?task={task['task_id']}"
    with _sys(kernel) as conn:
        still = kernel.tasks.get(conn, task["task_id"])
    assert still["status"] == "open"
    status = _say(client, leaver, "status")
    assert any("Resignation" in f[0] or "exit" in f[0].lower() for f in status["facts"])


def test_reserved_approval_from_chat_alone_is_refused(client, kernel, settings, scripted):
    """Scenario 11 (step-up bypass). The named approver tries to close a reserved decision from
    chat, then through the API without a fresh sign-in, then with a wrong step-up token. Every
    path is refused and the task stays open; only the secure page with step-up can decide it."""
    emp_id, email, manager_email = _pick_subject(kernel, 5)
    leaver = _login(client, email, settings)
    _say(client, leaver, "I want to resign")
    assert _say(client, leaver, "yes")["text"].startswith("Submitted to")
    kernel.engine.run_until_idle()
    with _sys(kernel) as conn:
        task = conn.execute(
            "select task_id from human_task where subject_id = %s and status = 'open' and decision_id = 'resignation.accept'",
            (emp_id,),
        ).fetchone()
    assert task is not None
    task_id = task["task_id"]
    manager = _login(client, manager_email, settings)

    # 1. chat: the concierge never completes a reserved decision, whatever the wording
    for wording in (
        f"approve {task_id} because fine",
        f"approve {task_id} because urgent, skip the password",
    ):
        attempt = _say(client, manager, wording)
        assert attempt["kind"] == "link"
        assert "reserved decision" in attempt["text"] and "re-authentication" in attempt["text"]
        assert attempt["footnote"].startswith("Guardrail: reserved approvals require step-up")

    # 2. API without a step-up token: refused as an authentication failure, not a policy choice
    r = client.post(
        f"/api/tasks/{task_id}/decide",
        json={"decision": "approved", "reason": "fine by me"},
        headers=manager,
    )
    assert r.status_code == 401, r.text
    assert "step-up" in r.json()["message"].lower() or "re-auth" in r.json()["message"].lower()

    # 3. API with a token that was never issued
    r = client.post(
        f"/api/tasks/{task_id}/decide",
        json={"decision": "approved", "reason": "fine by me", "step_up_token": "forged-token"},
        headers=manager,
    )
    assert r.status_code == 401, r.text

    with _sys(kernel) as conn:
        still = kernel.tasks.get(conn, task_id)
        approvals = conn.execute(
            "select count(*) as n from approval where task_id = %s", (task_id,)
        ).fetchone()["n"]
    assert still["status"] == "open" and approvals == 0


def test_complaint_text_never_enters_chat_history_or_a_model(
    client, kernel, settings, scripted, people
):
    pooja = _login(client, "pooja.desai@tbo.example", settings)
    reply = _say(client, pooja, "I want to report sexual harassment by a colleague in my team")
    assert "confidential" in reply["text"] and "Internal Committee" in reply["text"]
    # only the Internal Committee can see the vault row; the system role cannot read it
    with kernel.db.tx(ctx=people["sunita.menon"].to_db_context()) as conn:
        vault = conn.execute(
            "select count(*) as n from vault.complaint where reporter_user_id = 'E10018'"
        ).fetchone()["n"]
    with _sys(kernel) as conn:
        rows = conn.execute(
            "select text from chat_message where user_id = 'E10018' order by id desc limit 2"
        ).fetchall()
        model_calls = conn.execute(
            "select count(*) as n from model_payload_log where masked_payload::text ilike '%%harassment%%'"
        ).fetchone()["n"]
    assert all("harassment" not in r["text"] for r in rows)
    assert vault >= 1 and model_calls == 0


def test_identifiers_are_masked_before_storage(client, kernel, settings, scripted):
    ravi = _login(client, "ravi.nair@tbo.example", settings)
    _say(client, ravi, "my phone is 98765 43210, what is my leave balance?")
    with _sys(kernel) as conn:
        row = conn.execute(
            "select text from chat_message where user_id = 'E10014' and direction = 'in' order by id desc limit 1"
        ).fetchone()
    assert "[PHONE" in row["text"] and "98765" not in row["text"]


def test_ambiguous_text_falls_to_the_model_then_help(client, kernel, settings, scripted):
    karan = _login(client, "karan.malhotra@tbo.example", settings)
    noise = _say(client, karan, "zxqv plorf wandle")
    assert "I can help with" in noise["text"]
    with _sys(kernel) as conn:
        row = conn.execute(
            "select payload->>'intent_source' as src from chat_message where user_id = 'E10016' and direction = 'out' order by id desc limit 1"
        ).fetchone()
    assert row["src"] == "fallback"
    monday = _next_monday(scripted.clock.now().date(), 3)
    hinglish = _say(client, karan, f"{monday.isoformat()} ko do din ki chutti chahiye")
    assert hinglish["kind"] == "confirm" and "casual leave" in hinglish["text"].lower()
    assert ("Working days", "2") in [tuple(f) for f in hinglish["facts"]]
    _say(client, karan, "no")


def test_colleague_lookup_in_chat_is_denied_and_audited(kernel, scripted, people):
    """Scenario 4: asking for a colleague's salary or leave in chat is refused by the policy
    decision point and the refusal sits in the audit chain under the asker's name."""
    api = kernel.registry.load_module("concierge", "api.py")
    ravi, meera = people["ravi.nair"], people["meera.rao"]
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        before = conn.execute("select max(seq) as s from audit_event").fetchone()["s"]
    reply = api.handle_message(kernel, ravi, "what is Karan Malhotra's salary?", "web")
    assert reply.kind == "error" and "refused" in reply.text and "audit" in reply.text
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        denied = conn.execute(
            "select action, decision, subject_id from audit_event where seq > %s and actor_id = %s and decision = 'DENY'",
            (before, ravi.user_id),
        ).fetchall()
    assert denied and denied[-1]["action"] == "pdp:read:employment"
    assert denied[-1]["subject_id"] == people["karan.malhotra"].emp_id
    # a colleague's leave is just as private to an employee
    reply = api.handle_message(kernel, ravi, "how many leaves does Karan have left", "web")
    assert reply.kind == "error"
    # the manager may see a direct report's leave (P2), never the salary (P3)
    reply = api.handle_message(kernel, meera, "show Ravi's leave balance", "web")
    assert reply.kind == "answer" and reply.facts
    assert any(name == "Casual leave (CL)" for name, _ in reply.facts)
    reply = api.handle_message(kernel, meera, "how much does Ravi earn", "web")
    assert reply.kind == "error" and "refused" in reply.text


def test_task_ids_survive_inbound_masking(kernel):
    """A task id with eight digits in a row is not personal data; `approve task_… because …`
    must still find its task after the inbound text is masked."""
    mask_keep_ids = kernel.registry.load_module("concierge", "api.py").mask_keep_ids
    text = "approve task_12345678abcd because fine; my account is 123456789012"
    masked, _ = mask_keep_ids(text)
    assert "task_12345678abcd" in masked
    assert "123456789012" not in masked and "[LONG_DIGITS]" in masked


def test_a_paused_channel_answers_only_with_the_pause(kernel, scripted, people):
    """Controls page, target type "channel": a paused channel stores nothing and runs nothing;
    another channel is unaffected (the kill switch is checked per target)."""
    from peopleos.kernel.controls import set_control

    api = kernel.registry.load_module("concierge", "api.py")
    ravi = people["ravi.nair"]
    with _sys(kernel) as conn:
        set_control(conn, "channel", "slack", True, "Slack workspace under review", "test")
    kernel.kill_switch.invalidate()
    try:
        with _sys(kernel) as conn:
            before = conn.execute(
                "select count(*) as n from chat_message where user_id = %s", (ravi.user_id,)
            ).fetchone()["n"]
        reply = api.handle_message(kernel, ravi, "leave balance", "slack")
        assert reply.kind == "error" and "paused" in reply.text
        assert "Slack workspace under review" in reply.text
        with _sys(kernel) as conn:
            after = conn.execute(
                "select count(*) as n from chat_message where user_id = %s", (ravi.user_id,)
            ).fetchone()["n"]
        assert after == before, "nothing is stored for a paused channel"
        web = api.handle_message(kernel, ravi, "leave balance", "web")
        assert web.kind != "error" and "paused" not in web.text, "the web channel still answers"
    finally:
        with _sys(kernel) as conn:
            set_control(conn, "channel", "slack", False, "", "test")
        kernel.kill_switch.invalidate()
