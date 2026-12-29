"""Chat conversations: one per visit, closed on leaving or idling, listed under History; a
confirmation never outlives the conversation that asked for it; nobody reads anyone else's."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from starlette.testclient import TestClient

from peopleos.kernel.db import DbContext
from tests.test_pack_concierge import _login, _next_monday, _say

pytestmark = pytest.mark.db

# Asha owns the conversations here; Ravi only tries to read them. The concierge allows a person
# 20 messages a minute, and tests/test_pack_concierge.py (which runs next) spends Ravi's share.
ASHA = "asha.pillai@tbo.example"  # E10015, employee
RAVI = "ravi.nair@tbo.example"  # E10014, employee


@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


def _sys(kernel):
    return kernel.db.tx(ctx=DbContext.system())


def _convs(kernel):
    return kernel.registry.load_module("concierge", "conversations.py")


def _open(client, hdr) -> dict:
    r = client.post("/api/chat/conversations", json={"channel": "web"}, headers=hdr)
    assert r.status_code == 200, r.text
    return r.json()["conversation"]


def _close(client, hdr, cid: int) -> int:
    return client.post(f"/api/chat/conversations/{cid}/close", headers=hdr).status_code


def _close_all(client, hdr) -> None:
    for c in client.get("/api/chat/conversations", headers=hdr).json()["conversations"]:
        if c["status"] == "active":
            _close(client, hdr, c["id"])


def test_a_visit_has_one_active_conversation_and_messages_attach_to_it(
    client, kernel, settings, scripted
):
    asha = _login(client, ASHA, settings)
    _close_all(client, asha)
    first = _open(client, asha)
    assert first["status"] == "active" and first["channel"] == "web"
    assert _open(client, asha)["id"] == first["id"], "a second open resumes the active one"
    r = client.post(
        "/api/chat/messages",
        json={"text": "help", "channel": "web", "conversation_id": first["id"]},
        headers=asha,
    )
    assert r.status_code == 200 and r.json()["conversation_id"] == first["id"]
    thread = client.get("/api/chat/messages", headers=asha).json()
    assert thread["conversation"]["id"] == first["id"]
    assert [m["direction"] for m in thread["messages"] if m["source"] == "chat"] == ["in", "out"]
    assert all(
        m["conversation_id"] == first["id"] for m in thread["messages"] if m["source"] == "chat"
    )
    listed = client.get("/api/chat/conversations", headers=asha).json()
    assert listed["idle_minutes"] == settings.chat_idle_minutes
    mine = next(c for c in listed["conversations"] if c["id"] == first["id"])
    assert mine["title"] == "help" and mine["message_count"] == 2 and mine["status"] == "active"
    transcript = client.get(f"/api/chat/conversations/{first['id']}/messages", headers=asha).json()
    assert [m["text"] for m in transcript["messages"]][0] == "help"
    assert transcript["conversation"]["id"] == first["id"]


def test_closing_ends_the_visit_and_the_next_one_starts_empty(client, kernel, settings, scripted):
    asha = _login(client, ASHA, settings)
    _close_all(client, asha)
    first = _open(client, asha)
    _say(client, asha, "leave balance")
    assert _close(client, asha, first["id"]) == 200
    assert _close(client, asha, first["id"]) == 200, "closing twice is harmless"
    rows = client.get("/api/chat/conversations", headers=asha).json()["conversations"]
    closed = next(c for c in rows if c["id"] == first["id"])
    assert closed["status"] == "closed" and closed["ended_at"] is not None
    second = _open(client, asha)
    assert second["id"] != first["id"]
    assert client.get("/api/chat/messages", headers=asha).json()["messages"] == []
    # the old one is still readable under History, with its messages
    old = client.get(f"/api/chat/conversations/{first['id']}/messages", headers=asha).json()
    assert old["conversation"]["status"] == "closed" and len(old["messages"]) == 2
    titles = [
        c["title"]
        for c in client.get("/api/chat/conversations", headers=asha).json()["conversations"]
    ]
    assert "leave balance" in titles


def test_nobody_reads_or_closes_another_persons_conversation(client, kernel, settings, scripted):
    asha = _login(client, ASHA, settings)
    ravi = _login(client, RAVI, settings)
    _close_all(client, asha)
    mine = _open(client, asha)
    _say(client, asha, "help")
    assert (
        client.get(f"/api/chat/conversations/{mine['id']}/messages", headers=ravi).status_code
        == 404
    )
    assert (
        client.get(
            "/api/chat/messages", params={"conversation_id": mine["id"]}, headers=ravi
        ).status_code
        == 404
    )
    assert _close(client, ravi, mine["id"]) == 404
    others = client.get("/api/chat/conversations", headers=ravi).json()["conversations"]
    assert all(c["id"] != mine["id"] for c in others)
    still = client.get("/api/chat/conversations", headers=asha).json()["conversations"]
    assert next(c for c in still if c["id"] == mine["id"])["status"] == "active"


def test_a_confirmation_expires_with_its_conversation(client, kernel, settings, scripted):
    asha = _login(client, ASHA, settings)
    _close_all(client, asha)
    first = _open(client, asha)
    monday = _next_monday(scripted.clock.now().date(), 3)
    preview = _say(client, asha, f"1 day casual leave from {monday.isoformat()}")
    assert preview["kind"] == "confirm"
    confirm = next(a for a in preview["actions"] if a["id"] == "confirm")
    with _sys(kernel) as conn:
        before = conn.execute(
            "select count(*) as n from workflow_run where workflow_id = 'leave.v1' and subject_id = 'E10015'"
        ).fetchone()["n"]
    assert _close(client, asha, first["id"]) == 200
    # the card in the closed conversation is marked expired
    with _sys(kernel) as conn:
        row = conn.execute(
            "select payload->'pending' as pending from chat_message where conversation_id = %s and payload->>'kind' = 'confirm'",
            (first["id"],),
        ).fetchone()
    assert row["pending"]["consumed"] is True and row["pending"]["expired"] is True
    # pressing it from the next visit submits nothing
    refused = _say(client, asha, action=confirm["value"])
    assert refused["kind"] == "error" and "expired" in refused["text"].lower()
    with _sys(kernel) as conn:
        after = conn.execute(
            "select count(*) as n from workflow_run where workflow_id = 'leave.v1' and subject_id = 'E10015'"
        ).fetchone()["n"]
    assert after == before


def test_idle_conversations_are_closed_by_the_sweeper_and_on_return(kernel, people):
    convs = _convs(kernel)
    asha = people["asha.pillai"]
    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)  # fixed: nothing here depends on today
    with _sys(kernel) as conn:
        for c in convs.list_for(conn, asha.user_id):
            if c["status"] == "active":
                convs.close(conn, c["id"], now=now)
        quiet = convs.open_or_resume(conn, asha.user_id, "web", idle_minutes=30, now=now)
        assert convs.sweep_idle(conn, idle_minutes=30, now=now + timedelta(minutes=29)) == 0
        assert convs.sweep_idle(conn, idle_minutes=30, now=now + timedelta(minutes=31)) == 1
        assert convs.get_for(conn, quiet["id"], asha.user_id)["status"] == "closed"
        # coming back after a long pause also starts afresh, without waiting for the sweeper
        resumed = convs.open_or_resume(
            conn, asha.user_id, "web", idle_minutes=30, now=now + timedelta(minutes=40)
        )
        later = convs.open_or_resume(
            conn, asha.user_id, "web", idle_minutes=30, now=now + timedelta(minutes=80)
        )
        assert resumed["id"] != quiet["id"] and later["id"] != resumed["id"]
        assert convs.get_for(conn, resumed["id"], asha.user_id)["status"] == "closed"
        convs.close(conn, later["id"], now=now + timedelta(minutes=81))
    from peopleos.worker import sweep_idle_conversations

    assert sweep_idle_conversations(kernel) >= 0  # the worker's job runs on the real clock


def test_simultaneous_opens_share_one_conversation(kernel, people):
    """Opening the page and sending at the same moment (or React's development double mount) must
    not race into two active conversations: the partial unique index would reject the second."""
    from concurrent.futures import ThreadPoolExecutor

    convs = _convs(kernel)
    asha = people["asha.pillai"]
    with _sys(kernel) as conn:
        for c in convs.list_for(conn, asha.user_id):
            if c["status"] == "active":
                convs.close(conn, c["id"])

    def open_once(_i: int) -> int:
        with _sys(kernel) as conn:
            return int(convs.open_or_resume(conn, asha.user_id, "web", idle_minutes=30)["id"])

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = set(pool.map(open_once, range(8)))
    assert len(ids) == 1, ids
    with _sys(kernel) as conn:
        convs.close(conn, ids.pop())


def test_slack_and_web_keep_separate_conversations(kernel, people, scripted):
    concierge = kernel.registry.load_module("concierge", "api.py")
    convs = _convs(kernel)
    asha = people["asha.pillai"]
    _reply, slack1 = concierge.handle_message_in_conversation(kernel, asha, "help", "slack")
    _reply, slack2 = concierge.handle_message_in_conversation(kernel, asha, "tasks", "slack")
    _reply, web = concierge.handle_message_in_conversation(kernel, asha, "help", "web")
    assert slack1["id"] == slack2["id"] != web["id"]
    with _sys(kernel) as conn:
        assert convs.get_for(conn, slack1["id"], asha.user_id)["channel"] == "slack"
        assert convs.get_for(conn, slack1["id"], asha.user_id)["message_count"] == 4
        convs.close(conn, slack1["id"])
        convs.close(conn, web["id"])


def test_backfill_groups_old_messages_by_half_hour_gaps(kernel):
    """Messages written before conversations existed are grouped per person and channel, split
    where more than 30 minutes passed, titled with the first message from the person."""
    user = "E99901"  # nobody's account: these rows are synthetic and cleaned up below
    t0 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
    rows = [
        ("web", "in", "leave balance", t0),
        ("web", "out", "Your leave balances today:", t0 + timedelta(seconds=2)),
        ("web", "in", "help", t0 + timedelta(minutes=20)),
        ("web", "in", "status", t0 + timedelta(minutes=65)),  # 45 minutes later: a new group
        ("slack", "in", "tasks", t0 + timedelta(minutes=66)),  # another channel: its own group
    ]
    with _sys(kernel) as conn:
        for channel, direction, text, at in rows:
            conn.execute(
                "insert into chat_message(user_id, channel, direction, text, payload, created_at) values (%s,%s,%s,%s,'{}'::jsonb,%s)",
                (user, channel, direction, text, at),
            )
        assigned = conn.execute("select chat_backfill_conversations() as n").fetchone()["n"]
        assert assigned >= 5  # other tests may have left legacy rows of their own
        mine = conn.execute(
            "select count(*) as n from chat_message where user_id = %s and conversation_id is not null",
            (user,),
        ).fetchone()["n"]
        assert mine == 5
        groups = conn.execute(
            """select c.channel, c.title, c.status, c.started_at, c.last_message_at,
                      (select count(*) from chat_message m where m.conversation_id = c.id) as n
                 from chat_conversation c where c.user_id = %s order by c.started_at""",
            (user,),
        ).fetchall()
        assert [(g["channel"], g["title"], g["n"], g["status"]) for g in groups] == [
            ("web", "leave balance", 3, "closed"),
            ("web", "status", 1, "closed"),
            ("slack", "tasks", 1, "closed"),
        ]
        assert groups[0]["started_at"] == t0 and groups[0]["last_message_at"] == t0 + timedelta(
            minutes=20
        )
        assert (
            conn.execute(
                "select count(*) as n from chat_message where user_id = %s and conversation_id is null",
                (user,),
            ).fetchone()["n"]
            == 0
        )
        assert conn.execute("select chat_backfill_conversations() as n").fetchone()["n"] == 0, (
            "idempotent"
        )
        conn.execute("delete from chat_message where user_id = %s", (user,))
        conn.execute("delete from chat_conversation where user_id = %s", (user,))


def test_conversations_are_exported_erased_and_reset_with_the_rest(kernel):
    from peopleos.company.seed import RESET_TABLES
    from peopleos.kernel.privacy import AGED_TABLES

    assert "chat_conversation" in RESET_TABLES
    assert ("chat_conversation", "last_message_at", "chat_message_days") in AGED_TABLES
    import inspect

    from peopleos.kernel import privacy

    source = inspect.getsource(privacy)
    assert '"chat_conversations": _rows(' in source  # part of the DSAR export
    assert (
        "delete from chat_conversation where user_id = any(%s)" in source
    )  # erased with the person
