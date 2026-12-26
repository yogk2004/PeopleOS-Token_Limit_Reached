"""Helpdesk pack: cache, retrieval over the handbook, a cited answer, HR review when unsure,
and complaints that never reach a model."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from peopleos.kernel import rag
from peopleos.kernel.db import DbContext

pytestmark = pytest.mark.db


@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


@pytest.fixture(scope="module")
def handbook(kernel):
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        conn.execute("delete from semantic_cache")
        counts = rag.ingest(conn)
    assert counts["files"] >= 10 and counts["chunks"] >= 40, counts
    return counts


def _login(client, email, settings):
    r = client.post("/api/auth/login", json={"email": email, "password": settings.demo_password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _sys(kernel):
    return kernel.db.tx(ctx=DbContext.system())


def _status(kernel, run_id):
    with _sys(kernel) as conn:
        return kernel.engine.status(conn, run_id)


def _steps(st):
    return [(s["step_id"], s["state"], (s.get("error") or "")[:80]) for s in st.steps]


def _ask(client, headers, question, channel="web"):
    r = client.post(
        "/api/helpdesk/ask", json={"question": question, "channel": channel}, headers=headers
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_retrieval_finds_the_right_handbook_section(kernel, handbook):
    with _sys(kernel) as conn:
        hits = rag.search(conn, "How many earned leave days do I get and can I carry them forward?")
        gratuity = rag.search(conn, "When am I eligible for gratuity?", k=2)
    assert hits and hits[0]["source"] == "leave_policy", [(h["section"], h["score"]) for h in hits]
    assert any("carry" in h["text"].lower() for h in hits)
    assert gratuity[0]["source"] in ("exit_policy", "payroll_calendar"), gratuity[0]["section"]


def test_question_is_answered_with_citations_then_served_from_cache(
    kernel, client, settings, people, scripted, handbook
):
    ravi = people["ravi.nair"]
    h = _login(client, "ravi.nair@tbo.example", settings)
    q = "How many earned leave days do I get each year, and how many carry forward?"
    first = _ask(client, h, q)
    assert first["kind"] == "question"
    (run_id,) = first["started_runs"]
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed", _steps(st)
    ctx = st.step("retrieve")["output"]
    assert ctx["cache_hit"] is False and ctx["passages"][0]["id"].startswith("leave_policy")
    ans = st.step("answer")["output"]
    assert ans["citations"] == [ctx["passages"][0]["id"]] and "handbook" in ans["answer"]
    rep = st.step("reply")["output"]
    assert rep["delivered"] and rep["remembered"] and not rep["human_confirmed"]
    assert st.human_touch is False and st.cost_inr >= 0
    with _sys(kernel) as conn:
        msg = conn.execute(
            "select text, channel from chat_message where user_id = %s and direction = 'out' order by id desc limit 1",
            (ravi.user_id,),
        ).fetchone()
        logs = conn.execute(
            "select masked_payload from model_payload_log where run_id = %s", (run_id,)
        ).fetchall()
    assert "Sources: leave_policy" in msg["text"] and msg["channel"] == "web"
    assert len(logs) == 1 and "Ravi" not in logs[0]["masked_payload"]

    # the same question again: the semantic cache answers, no model is called
    second = _ask(client, h, q + " ")
    (run2,) = second["started_runs"]
    kernel.engine.run_until_idle()
    st2 = _status(kernel, run2)
    assert st2.state == "completed", _steps(st2)
    assert st2.step("retrieve")["output"]["cache_hit"] is True
    assert st2.step("answer")["state"] == "skipped"
    with _sys(kernel) as conn:
        n = conn.execute(
            "select count(*) as n from model_payload_log where run_id = %s", (run2,)
        ).fetchone()["n"]
        hits = conn.execute("select hits from semantic_cache order by id desc limit 1").fetchone()[
            "hits"
        ]
    assert n == 0 and hits == 1
    mine = client.get("/api/helpdesk/questions", headers=h).json()["questions"]
    assert {x["run_id"] for x in mine} >= {run_id, run2}
    assert next(x for x in mine if x["run_id"] == run2)["cache_hit"] == "true"


def test_unsure_answer_goes_to_the_hr_business_partner_first(
    kernel, client, settings, people, scripted, handbook
):
    neha = people["neha.kapoor"]
    h = _login(client, "ravi.nair@tbo.example", settings)
    (run_id,) = _ask(client, h, "What is the dress code for the office on Mars?")["started_runs"]
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "waiting" and st.step("answer")["state"] == "human", _steps(st)
    with _sys(kernel) as conn:
        task = conn.execute(
            "select * from human_task where run_id = %s and status = 'open'", (run_id,)
        ).fetchone()
        assert task["kind"] == "review" and task["assignee_user_id"] == neha.user_id
        n_out = conn.execute(
            "select count(*) as n from chat_message where user_id = %s and direction = 'out' and payload->>'run_id' = %s",
            (people["ravi.nair"].user_id, run_id),
        ).fetchone()["n"]
    assert n_out == 0, "nothing reaches the employee before HR looked"
    with _sys(kernel) as conn:
        kernel.tasks.decide(conn, task["task_id"], neha, "approved", "fine as a holding answer")
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed", _steps(st)
    assert st.step("answer")["human_touch_kind"] == "back_office"
    rep = st.step("reply")["output"]
    assert rep["human_confirmed"] is True and rep["delivered"] is True
    assert st.back_office_touch is True


def test_complaints_are_routed_without_any_model(
    kernel, client, settings, people, scripted, handbook
):
    ravi = people["ravi.nair"]
    sunita = people["sunita.menon"]
    h = _login(client, "ravi.nair@tbo.example", settings)
    res = _ask(client, h, "My manager keeps making sexual comments about me in stand-ups.")
    assert res["kind"] == "complaint" and res["route_type"] == "posh"
    cid = res["complaint_id"]
    kernel.engine.run_until_idle()
    with _sys(kernel) as conn:
        run = conn.execute(
            "select run_id, state, context from workflow_run where workflow_id = 'helpdesk.complaint.v1' and context->'inputs'->>'complaint_id' = %s",
            (cid,),
        ).fetchone()
        assert run["state"] == "completed"
        assert "sexual" not in str(run["context"]) and "stand-ups" not in str(run["context"])
        assert (
            conn.execute(
                "select count(*) as n from model_payload_log where run_id = %s", (run["run_id"],)
            ).fetchone()["n"]
            == 0
        )
        icc_note = conn.execute(
            "select count(*) as n from notification where user_id = %s and link = %s",
            (sunita.user_id, f"/complaints/{cid}"),
        ).fetchone()["n"]
        asker_note = conn.execute(
            "select count(*) as n from notification where user_id = %s and title like 'Your message was routed%%'",
            (ravi.user_id,),
        ).fetchone()["n"]
        assert icc_note == 1 and asker_note >= 1
        assert (
            conn.execute(
                "select count(*) as n from chat_message where user_id = %s and direction = 'in' and text like '%%sexual%%'",
                (ravi.user_id,),
            ).fetchone()["n"]
            == 0
        ), "the complaint text is not kept in the chat log"
    # only the committee can read the vault; the reporter and HR cannot
    with kernel.db.tx(ctx=sunita.to_db_context()) as conn:
        row = conn.execute(
            "select complaint_id, route_type, content_enc from vault.complaint where complaint_id = %s",
            (cid,),
        ).fetchone()
        assert row is not None and row["content_enc"].startswith("v1:")
    for who in (ravi, people["kavya.iyer"]):
        with kernel.db.tx(ctx=who.to_db_context()) as conn:
            assert (
                conn.execute(
                    "select count(*) as n from vault.complaint where complaint_id = %s", (cid,)
                ).fetchone()["n"]
                == 0
            )
    with _sys(kernel) as conn:
        audit = conn.execute(
            "select decision from audit_event where action = 'complaint.raise' and output_summary->>'complaint_id' = %s",
            (cid,),
        ).fetchone()
    assert audit["decision"] == "ROUTED"
    assert client.post("/api/helpdesk/ask", json={"question": "hi"}).status_code == 401
