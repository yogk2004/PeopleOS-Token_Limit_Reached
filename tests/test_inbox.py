"""The Inbox: everything that routes to a person reaches them there, named plainly.

Reproduction first (workstream D): as ravi.nair file an earned-leave request that needs the
manager, and a resignation; check what the requester, the named manager and the Head of HR each
see in the Inbox, the Leave list and the chat. Then the Gmail-style behaviour: unread, read,
Completed, soft delete with its audit row, restore; and the plain-language explanation whose
every fact comes from the system of record."""

from __future__ import annotations

import secrets
from datetime import timedelta

import pytest
from starlette.testclient import TestClient

from peopleos.kernel.inbox import DECIDE_FIRST, DELETE_NOTE
from peopleos.kernel.models.providers import ProviderError
from tests.test_pack_concierge import _login, _pick_subject, _say, _sys
from tests.test_pack_helpdesk import _ask, handbook  # noqa: F401  (fixture reused)

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


@pytest.fixture(scope="module", autouse=True)
def _fresh_rate_limits(kernel):
    """These tests send Ravi a dozen chat messages; the concierge module that runs next in the
    same process must not inherit that minute's count."""
    concierge = kernel.registry.load_module("concierge", "api.py")
    concierge.reset_rate_limit()
    yield
    concierge.reset_rate_limit()


def _items(client, hdr, folder="inbox"):
    r = client.get("/api/inbox", params={"folder": folder}, headers=hdr)
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _summary(client, hdr):
    return client.get("/api/inbox/summary", headers=hdr).json()


def _file_short_notice_leave(client, kernel, scripted, hdr) -> str:
    """Five working days of earned leave starting in two days: the rule sends it to the manager.
    The reference keeps the event unique so the bus never treats it as a repeat."""
    today = scripted.clock.now().date()
    start = kernel.calendar.next_working_day(today + timedelta(days=2))
    ref = secrets.randbelow(900_000) + 100_000
    preview = _say(client, hdr, f"5 days earned leave from {start.isoformat()} ref {ref}")
    assert preview["kind"] == "confirm", preview
    assert "Meera Rao, your manager" in preview["text"]
    assert ("Decided by", "Meera Rao, your manager") in [tuple(f) for f in preview["facts"]]
    done = _say(client, hdr, "yes")
    assert done["text"].startswith("Sent to Meera Rao, your manager, for approval"), done["text"]
    assert done["text"].endswith("in your Inbox.")
    assert done["link"].startswith("/inbox/request:run_")
    kernel.engine.run_until_idle()
    return done["link"].split("request:", 1)[1]


def test_short_notice_leave_reaches_manager_and_requester_through_the_inbox(
    client, kernel, settings, scripted
):
    ravi = _login(client, "ravi.nair@tbo.example", settings)
    meera = _login(client, "meera.rao@tbo.example", settings)
    kavya = _login(client, "kavya.iyer@tbo.example", settings)
    run_id = _file_short_notice_leave(client, kernel, scripted, ravi)

    # the requester: one unread request item that names the person, and no card in chat
    mine = next(i for i in _items(client, ravi) if i["key"] == f"request:{run_id}")
    assert mine["unread"] and mine["live"] and mine["folder"] == "inbox"
    assert mine["waiting_on"] == "Meera Rao (manager)"
    assert mine["summary"] == "Waiting on Meera Rao (manager)"
    assert mine["title"].startswith("Leave request: 5 days earned leave")
    assert _summary(client, ravi)["unread"] >= 1
    leave_rows = client.get("/api/leave/requests", headers=ravi).json()["requests"]
    row = next(r for r in leave_rows if r["run_id"] == run_id)
    assert row["waiting_on"] == "Meera Rao (manager)" and row["waiting_step"] == "manager_review"
    runs = client.get("/api/runs", headers=ravi).json()
    assert next(r for r in runs if r["run_id"] == run_id)["waiting_on"] == "Meera Rao (manager)"
    thread = client.get("/api/chat/messages", headers=ravi).json()["messages"]
    assert thread and all(m["source"] == "chat" for m in thread)

    # the named manager: the decision in her Inbox, unread, with the chain and what happens next
    task_item = next(i for i in _items(client, meera) if i["run_id"] == run_id)
    assert task_item["kind"] == "task" and task_item["needs_my_decision"] and task_item["unread"]
    assert not task_item["title"][0].isdigit()  # no "4." step number in a title
    assert task_item["asked_by"]["name"] == "Ravi Nair"
    assert any(m["title"].startswith("Decision needed") for m in task_item["messages"])
    detail = client.get(f"/api/inbox/{task_item['key']}", headers=meera).json()
    assert detail["waiting"]["text"] == "Meera Rao (manager)"
    assert [(c["name"], c["label"], c["status"]) for c in detail["chain"]] == [
        ("Meera Rao", "manager", "current")
    ]
    assert "HR business partner" in detail["waiting"]["timeout_text"]
    assert "Nothing is approved automatically" in detail["waiting"]["timeout_text"]
    assert detail["can_decide"] and not detail["can_delete"]
    assert detail["delete_blocked_reason"] == DECIDE_FIRST
    assert detail["delete_note"] == DELETE_NOTE
    assert detail["run"]["steps"] and detail["links"]["run"] == f"/runs/{run_id}"
    refused = client.delete(f"/api/inbox/{task_item['key']}", headers=meera)
    assert refused.status_code == 409 and refused.json()["detail"] == DECIDE_FIRST

    # the Head of HR is not in this chain: nothing about it in her Inbox, though the HR list shows it
    assert all(i["run_id"] != run_id for i in _items(client, kavya))
    hr_rows = client.get("/api/leave/requests", headers=kavya).json()["requests"]
    assert next(r for r in hr_rows if r["run_id"] == run_id)["waiting_on"] == "Meera Rao (manager)"

    # opening marks read; the badge follows
    before = _summary(client, meera)["unread"]
    read = client.post(f"/api/inbox/{task_item['key']}/read", headers=meera).json()["item"]
    assert read["unread"] is False and read["read_at"]
    assert _summary(client, meera)["unread"] == before - 1

    # she decides on the secure page; the item moves to Completed for her
    decided = client.post(
        f"/api/tasks/{task_item['task_id']}/decide",
        json={"decision": "approved", "reason": "cover arranged"},
        headers=meera,
    )
    assert decided.status_code == 200, decided.text
    kernel.engine.run_until_idle()
    assert all(i["key"] != task_item["key"] for i in _items(client, meera))
    done_item = next(i for i in _items(client, meera, "completed") if i["key"] == task_item["key"])
    assert done_item["state"] == "approved" and not done_item["live"]

    # the requester learns the outcome in the Inbox (unread again), never in chat
    mine = next(i for i in _items(client, ravi) if i["key"] == f"request:{run_id}")
    assert mine["unread"] and mine["folder"] == "inbox" and not mine["live"]
    titles = [m["title"] for m in mine["messages"]]
    assert any(t.startswith("Leave approved") for t in titles), titles
    thread = client.get("/api/chat/messages", headers=ravi).json()["messages"]
    assert all(m["source"] == "chat" for m in thread)
    client.post(f"/api/inbox/{mine['key']}/read", headers=ravi)
    assert any(i["key"] == mine["key"] for i in _items(client, ravi, "completed"))
    assert all(i["key"] != mine["key"] for i in _items(client, ravi))

    # soft delete: audited, nothing underneath is touched, and Restore brings it back
    with _sys(kernel) as conn:
        counts_before = conn.execute(
            "select (select count(*) from human_task) as t, (select count(*) from notification) as n, (select count(*) from workflow_run) as r, (select count(*) from audit_event) as a"
        ).fetchone()
    deleted = client.delete(f"/api/inbox/{mine['key']}", headers=ravi)
    assert deleted.status_code == 200 and deleted.json()["item"]["folder"] == "deleted"
    assert any(i["key"] == mine["key"] for i in _items(client, ravi, "deleted"))
    with _sys(kernel) as conn:
        counts_after = conn.execute(
            "select (select count(*) from human_task) as t, (select count(*) from notification) as n, (select count(*) from workflow_run) as r, (select count(*) from audit_event) as a"
        ).fetchone()
        audit = conn.execute(
            "select actor_id, output_summary from audit_event where action = 'inbox.item_deleted' and subject_id = %s",
            (mine["key"],),
        ).fetchone()
    assert (counts_after["t"], counts_after["n"], counts_after["r"]) == (
        counts_before["t"],
        counts_before["n"],
        counts_before["r"],
    )
    assert counts_after["a"] > counts_before["a"] and audit["actor_id"] == "E10014"
    assert audit["output_summary"]["kind"] == "request"
    restored = client.post(f"/api/inbox/{mine['key']}/restore", headers=ravi)
    assert restored.status_code == 200 and restored.json()["item"]["folder"] == "completed"
    with _sys(kernel) as conn:
        assert (
            conn.execute(
                "select count(*) as n from audit_event where action = 'inbox.item_restored' and subject_id = %s",
                (mine["key"],),
            ).fetchone()["n"]
            == 1
        )


def test_nobody_else_can_read_or_change_my_inbox_items(client, kernel, settings, scripted):
    ravi = _login(client, "ravi.nair@tbo.example", settings)
    asha = _login(client, "asha.pillai@tbo.example", settings)
    run_id = _file_short_notice_leave(client, kernel, scripted, ravi)
    key = f"request:{run_id}"
    assert client.get(f"/api/inbox/{key}", headers=asha).status_code == 404
    assert client.post(f"/api/inbox/{key}/read", headers=asha).status_code == 404
    assert client.delete(f"/api/inbox/{key}", headers=asha).status_code == 404
    assert client.get("/api/inbox/nonsense", headers=ravi).status_code == 400
    assert client.get("/api/inbox", params={"folder": "spam"}, headers=ravi).status_code == 400


def test_resignation_names_the_manager_then_hr_in_chat_and_inbox(
    client, kernel, settings, scripted
):
    emp_id, email, manager_email = _pick_subject(kernel, 9)
    leaver = _login(client, email, settings)
    preview = _say(client, leaver, "I want to resign")
    reviewed_by = dict(tuple(f) for f in preview["facts"])["Reviewed by"]
    assert "(manager)" in reviewed_by and "(HR business partner)" in reviewed_by, reviewed_by
    submitted = _say(client, leaver, "yes")
    assert (
        submitted["text"].startswith("Submitted to ")
        and ", your manager, to accept first; then " in submitted["text"]
    )
    assert "(HR business partner)" in submitted["text"] and submitted["text"].endswith(
        "in your Inbox."
    )
    kernel.engine.run_until_idle()
    with _sys(kernel) as conn:
        task = conn.execute(
            "select task_id, run_id, chain from human_task where subject_id = %s and status = 'open' and decision_id = 'resignation.accept'",
            (emp_id,),
        ).fetchone()
    assert task is not None
    manager = _login(client, manager_email, settings)
    detail = client.get(f"/api/inbox/task:{task['task_id']}", headers=manager).json()
    w = detail["waiting"]
    assert (w["position"], w["total"]) == (1, 2)
    assert w["text"].endswith("(manager)") and w["next_text"].startswith("Then ")
    assert "(HR business partner) decides." in w["next_text"]
    assert [c["status"] for c in detail["chain"]] == ["current", "next"]
    assert detail["requires_step_up"] and detail["can_decide"]
    mine = next(i for i in _items(client, leaver) if i["run_id"] == task["run_id"])
    assert mine["waiting_on"].endswith("(manager)") and mine["waiting"]["total"] == 2
    status = _say(client, leaver, "status")
    assert any("waiting on" in f[1] and "(manager)" in f[1] for f in status["facts"]), status[
        "facts"
    ]
    assert not any("manager_review" in f[1] or "accept" == f[1] for f in status["facts"])


def test_explain_uses_only_the_facts_and_a_small_model(client, kernel, settings, scripted):
    ravi = _login(client, "ravi.nair@tbo.example", settings)
    run_id = _file_short_notice_leave(client, kernel, scripted, ravi)
    before = {name: len(f.calls) for name, f in scripted.fakes.items()}
    reply = _say(client, ravi, "what is happening with my leave request")
    assert reply["kind"] == "answer" and "Meera Rao" in reply["text"], reply
    assert [a["id"] for a in reply["actions"]] == ["inbox", "run"]
    assert reply["actions"][0]["url"].startswith("/inbox/request:run_")
    assert reply["actions"][1]["url"] == reply["actions"][0]["url"].replace(
        "/inbox/request:", "/runs/"
    )
    assert "phrased by" in reply["footnote"] and "(T1)" in reply["footnote"], reply["footnote"]
    assert "T3" not in reply["footnote"]
    # exactly one model call, made by the cheapest model the router finds capable of "explain"
    # work; the footnote names that model, and it is never a T3-only one
    expected = scripted.gw.route_preview("T1", "explain")[0]
    made = {
        n: len(f.calls) - before[n] for n, f in scripted.fakes.items() if len(f.calls) > before[n]
    }
    assert sum(made.values()) == 1, made
    key, request = scripted.fakes[next(iter(made))].calls[-1]
    assert key == expected and f"phrased by {expected} (T1)" in reply["footnote"], reply["footnote"]
    assert "Meera" not in request.messages[-1].content  # names tokenised before any model sees them
    with _sys(kernel) as conn:
        logged = conn.execute(
            "select purpose, tier from model_payload_log where purpose = 'chat.explain' order by id desc limit 1"
        ).fetchone()
    assert logged is not None and logged["tier"] == "T1"

    # a model that invents a name, a date or a number is overruled by the template
    try:
        for fake in scripted.fakes.values():
            fake.always = {
                "answer": "Rahul Verma approved it on 5 Jan 2030 for 12 days.",
                "confidence": 0.9,
            }
        invented = _say(client, ravi, "why is my leave request waiting")
        assert "Rahul Verma" not in invented["text"] and "2030" not in invented["text"]
        assert "Meera Rao (manager)" in invented["text"] and "template" in invented["footnote"]
        # no reachable model at all: the same template, no error
        for fake in scripted.fakes.values():
            fake.always = ProviderError("down", retryable=False, status=503)
        down = _say(client, ravi, "explain my leave request")
        assert "Meera Rao (manager)" in down["text"] and "template" in down["footnote"]
        assert "Nothing is approved automatically" in down["text"]
    finally:
        for fake in scripted.fakes.values():
            fake.always = None
    assert run_id  # the request is still waiting on the manager; nothing was decided here
    with _sys(kernel) as conn:
        assert (
            conn.execute("select state from workflow_run where run_id = %s", (run_id,)).fetchone()[
                "state"
            ]
            == "waiting"
        )


@pytest.mark.usefixtures("handbook")
def test_confidential_route_never_names_a_handler(client, kernel, settings, scripted):
    ravi = _login(client, "ravi.nair@tbo.example", settings)
    res = _ask(client, ravi, "My manager keeps making sexual comments about me in stand-ups.")
    assert res["kind"] == "complaint"
    kernel.engine.run_until_idle()
    with _sys(kernel) as conn:
        run = conn.execute(
            "select run_id from workflow_run where workflow_id = 'helpdesk.complaint.v1' and subject_id = 'E10014' order by started_at desc limit 1"
        ).fetchone()
        officer = conn.execute(
            "select p.first_name || ' ' || p.last_name as name from user_account u join person p on p.person_id = u.person_id where u.user_id = (select user_id from notification where link like '/complaints/%%' order by id desc limit 1)"
        ).fetchone()
    assert run is not None and officer is not None
    item = next(
        i
        for i in _items(client, ravi) + _items(client, ravi, "completed")
        if i["run_id"] == run["run_id"]
    )
    assert item["confidential"] and item["run_link"] is None
    detail = client.get(f"/api/inbox/{item['key']}", headers=ravi).json()
    blob = str(detail)
    assert officer["name"] not in blob and "confidential" in detail["waiting"]["text"]
    assert detail["run"] is None and detail["chain"] == []
    explained = _say(client, ravi, "what is happening with my complaint")
    assert officer["name"] not in explained["text"] and "confidential" in explained["text"].lower()
    assert all(a["id"] != "run" for a in explained["actions"])
