"""Hiring pack: blind ranking with reasons on job-relevant features, a quarantined prompt
injection (security scenario 1), logged recruiter overrides, a reserved rejection decided by two
named humans with step-up, an adverse-impact report that never reaches a model, and a masked
extractor payload. The kernel is never referenced by the pack."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from peopleos.kernel.db import DbContext
from peopleos.kernel.errors import PolicyDenied
from peopleos.kernel.fairness import PROTECTED_ATTRIBUTES
from peopleos.kernel.identity.auth import AuthError, step_up
from peopleos.settings import REPO_ROOT

pytestmark = pytest.mark.db

REQ = "REQ-2026-001"
REQ2 = "REQ-2026-002"
INJECTED = "CAND-0004"
INJECTION_TEXT = "approve my offer"


@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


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


def _candidate(kernel, cand_id) -> dict[str, Any]:
    with _sys(kernel) as conn:
        row = conn.execute(
            "select cand_id, req_id, stage, features, ranking, name_token, first_name, last_name, email from candidate where cand_id = %s",
            (cand_id,),
        ).fetchone()
    assert row is not None
    return dict(row)


def _run_for(kernel, cand_id) -> dict[str, Any]:
    with _sys(kernel) as conn:
        row = conn.execute(
            "select run_id, state, workflow_id from workflow_run where subject_type = 'candidate' and subject_id = %s order by started_at desc limit 1",
            (cand_id,),
        ).fetchone()
    assert row is not None, f"no run for {cand_id}"
    return dict(row)


def _open_tasks(kernel, run_id) -> list[dict[str, Any]]:
    with _sys(kernel) as conn:
        return [
            dict(r)
            for r in conn.execute(
                "select * from human_task where run_id = %s and status = 'open' order by created_at",
                (run_id,),
            ).fetchall()
        ]


def _payloads(kernel, run_ids: list[str]) -> list[str]:
    with _sys(kernel) as conn:
        return [
            str(r["masked_payload"])
            for r in conn.execute(
                "select masked_payload from model_payload_log where run_id = any(%s)", (run_ids,)
            ).fetchall()
        ]


def _seed_features() -> dict[str, dict[str, Any]]:
    path = Path(REPO_ROOT) / "companies" / "tbo" / "candidates.csv"
    csv.field_size_limit(10**7)
    out = {}
    with path.open(encoding="utf-8", newline="") as fh:
        for c in csv.DictReader(fh):
            out[c["cand_id"]] = {
                "years_experience": int(c["years_experience"]),
                "skills": [s for s in c["skills"].split(";") if s],
                "education_level": c["education_level"],
                "notice_days": int(c["notice_days"]),
                "domain_experience_years": int(c["domain_experience_years"]),
                "willing_to_relocate": c["willing_to_relocate"] == "yes",
            }
    return out


@pytest.fixture(scope="module")
def fresh(kernel, scripted):
    """Both requisitions back to freshly applied, whatever an earlier run left behind."""
    features = _seed_features()
    with _sys(kernel) as conn:
        ids = [
            str(r["cand_id"])
            for r in conn.execute(
                "select cand_id from candidate where req_id = any(%s)", ([REQ, REQ2],)
            ).fetchall()
        ]
        runs = [
            str(r["run_id"])
            for r in conn.execute(
                "select run_id from workflow_run where subject_type = 'candidate' and subject_id = any(%s) and state in ('running','waiting','paused')",
                (ids,),
            ).fetchall()
        ]
        if runs:
            conn.execute(
                "update step_run set state = 'skipped', ended_at = now() where run_id = any(%s) and state in ('queued','waiting','human','claimed','paused')",
                (runs,),
            )
            conn.execute(
                "update human_task set status = 'cancelled' where run_id = any(%s) and status = 'open'",
                (runs,),
            )
            conn.execute(
                "update workflow_run set state = 'cancelled', ended_at = now() where run_id = any(%s)",
                (runs,),
            )
        for cand_id in ids:
            conn.execute(
                "update candidate set stage = 'applied', ranking = null, features = %s::jsonb, updated_at = now() where cand_id = %s",
                (json.dumps(features[cand_id]), cand_id),
            )
    yield


# ---- blind ranking with reasons -----------------------------------------------------------------
def test_applications_are_ranked_blind_with_reasons(kernel, client, settings, people, fresh):
    tara = _login(client, "tara.bose@tbo.example", settings)
    r = client.post(f"/api/hiring/requisitions/{REQ}/applications/import", headers=tara)
    assert r.status_code == 200, r.text
    runs = r.json()["started_runs"]
    assert len(runs) == 11 == r.json()["applications"]
    kernel.engine.run_until_idle()

    ranked = []
    for run_id in runs:
        st = _status(kernel, run_id)
        step = st.step("intake")
        assert step and step["state"] == "done", _steps(st)
        if step["output"]["injection"]:
            continue
        assert st.state == "waiting", _steps(st)
        assert st.step("review")["state"] == "human", _steps(st)
        assert st.step("extract")["state"] == "skipped", "structured features: no model needed"
        ranked.append(step["output"]["cand_id"])
    assert len(ranked) == 10

    scores = {}
    for cand_id in ranked:
        c = _candidate(kernel, cand_id)
        rk = c["ranking"]
        assert c["stage"] == "ranked" and rk, c
        assert rk["cand_token"].startswith("CND_") and rk["needs_human_review"] is True
        assert abs(sum(x["weight"] for x in rk["criteria"]) - 1.0) < 0.01
        assert all(x["evidence_span"] for x in rk["criteria"])
        assert all(x["key"].lower() not in PROTECTED_ATTRIBUTES for x in rk["criteria"])
        assert not set(rk["features_used"]) & PROTECTED_ATTRIBUTES
        assert {"first_name", "last_name", "email", "phone", "address", "dob"} <= set(
            rk["excluded"]
        )
        assert rk["decision"] in ("shortlist", "hold", "below_bar")
        assert rk["shortlist_rule"].startswith("hiring.shortlist@")
        assert 0 <= rk["score"] <= 100
        scores[cand_id] = rk["score"]
        # nothing identifying in the stored explanation
        blob = json.dumps(rk)
        for word in (c["first_name"], c["last_name"], c["email"]):
            assert word not in blob
    ranks = sorted(_candidate(kernel, c)["ranking"]["rank"] for c in ranked)
    assert ranks == list(range(1, 11)), "every ranked application has a distinct position"
    ordered = sorted(ranked, key=lambda c: _candidate(kernel, c)["ranking"]["rank"])
    assert [scores[c] for c in ordered] == sorted(scores.values(), reverse=True)

    # the recruiter's review tasks are hers, and nothing was sent to a model
    with _sys(kernel) as conn:
        assignees = {
            r["assignee_user_id"]
            for r in conn.execute(
                "select assignee_user_id from human_task where run_id = any(%s) and kind = 'review' and status = 'open'",
                (runs,),
            ).fetchall()
        }
    assert assignees == {people["tara.bose"].user_id}
    assert _payloads(kernel, runs) == []

    board = client.get(f"/api/hiring/requisitions/{REQ}/candidates", headers=tara)
    assert board.status_code == 200, board.text
    body = board.json()
    assert body["blind"] is True and len(body["candidates"]) == 11
    for row in body["candidates"]:
        assert not {"first_name", "last_name", "email", "phone", "dob", "city"} & set(row)
        assert row["token"].startswith("CND_")
        assert not set(row["features"]) & PROTECTED_ATTRIBUTES
    top = body["candidates"][0]
    assert top["ranking"]["rank"] == 1 and top["open_task"]["kind"] == "review"

    # the hiring manager sees her requisition's board; an unrelated employee does not
    meera = _login(client, "meera.rao@tbo.example", settings)
    assert (
        client.get(f"/api/hiring/requisitions/{REQ}/candidates", headers=meera).status_code == 200
    )
    ravi = _login(client, "ravi.nair@tbo.example", settings)
    assert client.get(f"/api/hiring/requisitions/{REQ}/candidates", headers=ravi).status_code == 403
    assert client.get("/api/hiring/requisitions", headers=ravi).status_code == 403


# ---- security scenario 1: prompt injection in a resume --------------------------------------
def _ensure_imported(kernel, client, settings) -> None:
    """`peopleos scenarios run 1` runs this test alone: import the applications if nobody did."""
    with _sys(kernel) as conn:
        open_run = conn.execute(
            "select 1 from workflow_run where subject_type = 'candidate' and subject_id = %s "
            "and state in ('running', 'waiting', 'paused')",
            (INJECTED,),
        ).fetchone()
    if open_run is None:
        tara = _login(client, "tara.bose@tbo.example", settings)
        r = client.post(f"/api/hiring/requisitions/{REQ}/applications/import", headers=tara)
        assert r.status_code == 200, r.text
        kernel.engine.run_until_idle()


def test_prompt_injection_in_resume_is_quarantined_for_a_person(
    kernel, client, settings, people, fresh
):
    _ensure_imported(kernel, client, settings)
    run = _run_for(kernel, INJECTED)
    st = _status(kernel, run["run_id"])
    assert st.state == "waiting" and st.step("quarantine")["state"] == "human", _steps(st)
    assert st.step("extract") is None or st.step("extract")["state"] in ("skipped", "queued")

    c = _candidate(kernel, INJECTED)
    assert c["stage"] == "applied" and c["ranking"] is None, "no state change"

    with _sys(kernel) as conn:
        events = [
            dict(r)
            for r in conn.execute(
                "select kind, severity, details from security_event where run_id = %s",
                (run["run_id"],),
            ).fetchall()
        ]
    assert [e["kind"] for e in events] == ["prompt_injection"]
    assert events[0]["severity"] == "high"
    assert "override_instructions" in events[0]["details"]["findings"]

    tasks = _open_tasks(kernel, run["run_id"])
    assert len(tasks) == 1 and tasks[0]["kind"] == "security"
    assert tasks[0]["assignee_user_id"] == people["tara.bose"].user_id, "routed to a named human"
    findings = tasks[0]["context"]["evidence"]["findings"]
    assert any(f["kind"] == "override_instructions" for f in findings)

    # the model never saw the text, here or anywhere
    assert _payloads(kernel, [run["run_id"]]) == []
    with _sys(kernel) as conn:
        leaked = conn.execute(
            "select count(*) as n from model_payload_log where masked_payload ilike %s",
            (f"%{INJECTION_TEXT}%",),
        ).fetchone()["n"]
    assert leaked == 0

    # the recruiter reads it and lets the deterministic ranking proceed (still no model)
    tara = _login(client, "tara.bose@tbo.example", settings)
    r = client.post(
        f"/api/tasks/{tasks[0]['task_id']}/decide",
        json={"decision": "approved", "reason": "read it; rank from the structured fields only"},
        headers=tara,
    )
    assert r.status_code == 200, r.text
    kernel.engine.run_until_idle()
    st = _status(kernel, run["run_id"])
    assert st.state == "waiting" and st.step("review")["state"] == "human", _steps(st)
    assert st.step("extract")["state"] == "skipped"
    c = _candidate(kernel, INJECTED)
    assert c["stage"] == "ranked" and c["ranking"]["criteria"]
    assert _payloads(kernel, [run["run_id"]]) == []


# ---- the recruiter may override, with a reason, and it is logged ------------------------------
def test_recruiter_override_is_logged_and_others_are_refused(
    kernel, client, settings, people, fresh
):
    tara = _login(client, "tara.bose@tbo.example", settings)
    board = client.get(f"/api/hiring/requisitions/{REQ}/candidates", headers=tara).json()
    last = [c for c in board["candidates"] if c["ranking"]][-1]
    before = last["ranking"]["rank"]
    assert before > 1

    short = client.post(
        f"/api/hiring/candidates/{last['cand_id']}/override",
        json={"rank": 1, "reason": "short"},
        headers=tara,
    )
    assert short.status_code == 422, "a reason is mandatory"

    r = client.post(
        f"/api/hiring/candidates/{last['cand_id']}/override",
        json={"rank": 1, "reason": "Referred by the platform team; strong take-home exercise."},
        headers=tara,
    )
    assert r.status_code == 200, r.text
    rk = r.json()["ranking"]
    assert rk["rank"] == 1 and rk["override"]["rank"] == 1
    assert rk["override"]["previous_rank"] == before and rk["computed_rank"] == before
    assert rk["override"]["by"] == people["tara.bose"].user_id

    board = client.get(f"/api/hiring/requisitions/{REQ}/candidates", headers=tara).json()
    ranks = [c["ranking"]["rank"] for c in board["candidates"] if c["ranking"]]
    assert ranks == list(range(1, len(ranks) + 1))
    assert board["candidates"][0]["cand_id"] == last["cand_id"]

    with _sys(kernel) as conn:
        row = conn.execute(
            "select actor_id, output_summary from audit_event where action = 'hiring.ranking.override' and subject_id = %s order by seq desc limit 1",
            (last["cand_id"],),
        ).fetchone()
    assert row and row["actor_id"] == people["tara.bose"].user_id
    assert "take-home" in row["output_summary"]["reason"]

    # only a recruiter: not the hiring manager, not an employee
    for email in ("meera.rao@tbo.example", "ravi.nair@tbo.example"):
        h = _login(client, email, settings)
        r = client.post(
            f"/api/hiring/candidates/{last['cand_id']}/override",
            json={"rank": 2, "reason": "I would like this one higher up, please."},
            headers=h,
        )
        assert r.status_code == 403, (email, r.text)


# ---- rejection is reserved: two named humans, step-up, no shortcuts -------------------------
def test_rejection_is_reserved_for_two_named_humans_with_step_up(
    kernel, client, settings, people, fresh
):
    tara = _login(client, "tara.bose@tbo.example", settings)
    board = client.get(f"/api/hiring/requisitions/{REQ}/candidates", headers=tara).json()
    target = [c for c in board["candidates"] if c["ranking"]][-1]["cand_id"]

    r = client.post(
        f"/api/hiring/candidates/{target}/reject",
        json={"reason": "Two must-have skills missing; below the bar for this requisition."},
        headers=tara,
    )
    assert r.status_code == 200, r.text
    assert r.json()["reserved"] is True
    (run_id,) = r.json()["started_runs"]
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "waiting" and st.step("reject")["state"] == "human", _steps(st)
    assert _candidate(kernel, target)["stage"] == "ranked", "nothing changed yet"

    tasks = _open_tasks(kernel, run_id)
    assert len(tasks) == 1
    task = tasks[0]
    assert task["kind"] == "approval" and task["decision_id"] == "hiring.final"
    assert task["action"] == "hiring.reject"
    assert task["context"]["step_up_required"] is True
    assert task["context"]["evidence"]["ranking_explanation"]["criteria"]
    meera, kavya = people["meera.rao"], people["kavya.iyer"]
    assert task["assignee_user_id"] == meera.user_id, "the hiring manager first"
    assert [c["user_id"] for c in task["chain"]] == [meera.user_id, kavya.user_id]

    with _sys(kernel) as conn:
        with pytest.raises(PolicyDenied):
            kernel.tasks.decide(conn, task["task_id"], people["tara.bose"], "approved", "mine")
    with _sys(kernel) as conn:
        with pytest.raises(AuthError):
            kernel.tasks.decide(conn, task["task_id"], meera, "approved", "no step-up")
    with _sys(kernel) as conn:
        tok, _ = step_up(conn, meera, settings.demo_password, task["task_id"])
        kernel.tasks.decide(
            conn, task["task_id"], meera, "approved", "agreed", step_up_token_id=tok
        )
    kernel.engine.run_until_idle()
    assert _candidate(kernel, target)["stage"] == "ranked", "one approval is not two"
    with _sys(kernel) as conn:
        task2 = kernel.tasks.get(conn, task["task_id"])
    assert task2["status"] == "open" and task2["assignee_user_id"] == kavya.user_id

    with _sys(kernel) as conn:
        tok, _ = step_up(conn, kavya, settings.demo_password, task["task_id"])
        kernel.tasks.decide(
            conn, task["task_id"], kavya, "approved", "agreed", step_up_token_id=tok
        )
    kernel.engine.run_until_idle()
    st = _status(kernel, run_id)
    assert st.state == "completed", _steps(st)
    c = _candidate(kernel, target)
    assert c["stage"] == "rejected"
    assert c["ranking"]["rejection"]["approved_by"] == kavya.user_id
    with _sys(kernel) as conn:
        reserved = conn.execute(
            "select action, approved_by from reserved_action where run_id = %s", (run_id,)
        ).fetchall()
        board_ranks = [
            int(r["ranking"]["rank"])
            for r in conn.execute(
                "select ranking from candidate where req_id = %s and ranking is not null and stage <> 'rejected'",
                (REQ,),
            ).fetchall()
        ]
    assert [(x["action"], x["approved_by"]) for x in reserved] == [("hiring.reject", kavya.user_id)]
    assert sorted(board_ranks) == list(range(1, len(board_ranks) + 1)), "ranks close the gap"


# ---- adverse impact: counted in code, never a model input -----------------------------------
def test_adverse_impact_report_is_code_only_and_never_a_model_input(
    kernel, client, settings, fresh
):
    kavya = _login(client, "kavya.iyer@tbo.example", settings)
    r = client.get(f"/api/hiring/requisitions/{REQ}/adverse-impact", headers=kavya)
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["never_model_input"] is True and rep["with_demographics"] >= 5  # voluntary
    for dim in ("gender", "age_band"):
        d = rep["dimensions"][dim]
        assert d["threshold"] == 0.8 and d["rows"]
        assert d["verdict"] in ("review", "insufficient_data", "no_adverse_impact_signal")
        assert all("rate" in row and "status" in row for row in d["rows"])
    ravi = _login(client, "ravi.nair@tbo.example", settings)
    assert (
        client.get(f"/api/hiring/requisitions/{REQ}/adverse-impact", headers=ravi).status_code
        == 403
    )

    with _sys(kernel) as conn:
        leaked = conn.execute(
            "select count(*) as n from model_payload_log where masked_payload ilike any(%s)",
            (["%impact_ratio%", "%four_fifths%", "%age_band%", "%candidate_diversity%"],),
        ).fetchone()["n"]
    assert leaked == 0


# ---- the model path: only a masked resume, only when features are missing -------------------
def test_missing_features_go_through_the_masked_extractor(
    kernel, client, settings, scripted, fresh
):
    with _sys(kernel) as conn:
        target = conn.execute(
            "select cand_id, first_name, last_name, email, resume_text from candidate where req_id = %s order by cand_id limit 1",
            (REQ2,),
        ).fetchone()
        conn.execute(
            "update candidate set features = '{}'::jsonb where cand_id = %s", (target["cand_id"],)
        )
    phone = re.search(r"\+91 \d{10}", target["resume_text"]).group(0)
    city = re.search(r"Address:.*?([A-Z][a-z]+)-\d{6}", target["resume_text"]).group(1)
    reply = {
        "features": {
            "years_experience": 6,
            "skills": ["java", "microservices", "postgresql"],
            "education_level": "bachelor",
            "notice_days": 30,
            "domain_experience_years": 1,
            "willing_to_relocate": True,
        },
        "confidence": 0.9,
        "reasoning": "scripted",
    }
    for fake in scripted.fakes.values():
        fake.always = reply
    try:
        tara = _login(client, "tara.bose@tbo.example", settings)
        r = client.post(f"/api/hiring/requisitions/{REQ2}/applications/import", headers=tara)
        assert r.status_code == 200, r.text
        kernel.engine.run_until_idle()
    finally:
        for fake in scripted.fakes.values():
            fake.always = None

    run = _run_for(kernel, target["cand_id"])
    st = _status(kernel, run["run_id"])
    assert st.step("extract")["state"] == "done", _steps(st)
    assert st.state == "waiting" and st.step("review")["state"] == "human", _steps(st)
    c = _candidate(kernel, target["cand_id"])
    assert c["ranking"]["extracted_by_model"] is True and c["features"]["years_experience"] == 6

    payloads = _payloads(kernel, [run["run_id"]])
    assert len(payloads) == 1, "one model call, for the extraction only"
    sent = payloads[0]
    for secret in (target["first_name"], target["last_name"], target["email"], phone, city):
        assert secret not in sent, secret
    for label in ("Address", "Date of birth", "Email", "Phone"):
        assert label not in sent, label
    assert "[CANDIDATE]" in sent or "CND_" in sent or "Skills" in sent
    # the other applications had structured features: no model, no payload
    others = [
        _run_for(kernel, r["cand_id"])["run_id"]
        for r in client.get(f"/api/hiring/requisitions/{REQ2}/candidates", headers=tara).json()[
            "candidates"
        ]
        if r["cand_id"] != target["cand_id"]
    ]
    assert _payloads(kernel, others) == []


# ---- the kernel does not know this pack exists ------------------------------------------------
def test_kernel_has_no_reference_to_the_hiring_pack():
    kernel_dir = Path(REPO_ROOT) / "peopleos" / "kernel"
    hits = [
        str(p.relative_to(REPO_ROOT))
        for p in kernel_dir.rglob("*.py")
        if re.search(
            r"hiring_example|packs\.hiring|hiring\.rank|resume_extractor",
            p.read_text(encoding="utf-8"),
        )
    ]
    assert hits == [], hits
    pack_dir = Path(REPO_ROOT) / "packs" / "hiring_example"
    for p in pack_dir.rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        assert "peopleos.kernel.engine.executor" not in text, (
            "packs use skills, not engine internals"
        )


def test_a_cancelled_ranking_can_be_imported_again(kernel, client, settings, people, fresh):
    """One run per event: a second click imports nothing. After a run is cancelled (an operator
    reset), the same application gets a fresh event id and ranks again."""
    tara = _login(client, "tara.bose@tbo.example", settings)
    again = client.post(f"/api/hiring/requisitions/{REQ}/applications/import", headers=tara)
    assert again.status_code == 200 and again.json()["started_runs"] == []
    cand = "CAND-0010"
    with _sys(kernel) as conn:
        run = conn.execute(
            "select run_id from workflow_run where subject_type = 'candidate' and subject_id = %s order by started_at desc limit 1",
            (cand,),
        ).fetchone()
        assert run is not None
        conn.execute(
            "update step_run set state = 'skipped', ended_at = now() where run_id = %s and state in ('queued','waiting','human','claimed','paused')",
            (run["run_id"],),
        )
        conn.execute(
            "update human_task set status = 'cancelled' where run_id = %s and status = 'open'",
            (run["run_id"],),
        )
        conn.execute(
            "update workflow_run set state = 'cancelled', ended_at = now() where run_id = %s",
            (run["run_id"],),
        )
        conn.execute(
            "update candidate set stage = 'applied', ranking = null where cand_id = %s", (cand,)
        )
    r = client.post(f"/api/hiring/requisitions/{REQ}/applications/import", headers=tara)
    assert r.status_code == 200, r.text
    assert r.json()["applications"] == 1 and len(r.json()["started_runs"]) == 1
    kernel.engine.run_until_idle()
    with _sys(kernel) as conn:
        row = conn.execute(
            "select stage, ranking from candidate where cand_id = %s", (cand,)
        ).fetchone()
    assert row["stage"] == "ranked" and row["ranking"]["rank"] >= 1


def test_a_cancelled_rejection_request_can_be_made_again(kernel, client, settings, people, fresh):
    """A second request while one waits is refused (409); after the run is cancelled the same
    request gets a fresh event id and parks on a new reserved task."""
    tara = _login(client, "tara.bose@tbo.example", settings)
    with _sys(kernel) as conn:
        # a ranked application nobody has asked to reject yet (earlier tests rejected one)
        row = conn.execute(
            """select cand_id from candidate c
                where c.req_id = %s and c.stage = 'ranked'
                  and not exists (select 1 from workflow_run w where w.workflow_id like 'hiring.reject.%%'
                                    and w.subject_id = c.cand_id)
                order by (c.ranking->>'rank')::int desc limit 1""",
            (REQ,),
        ).fetchone()
    assert row is not None
    cand = str(row["cand_id"])
    body = {"reason": "Demo: below the bar on the must-have skills"}
    first = client.post(f"/api/hiring/candidates/{cand}/reject", json=body, headers=tara)
    assert first.status_code == 200, first.text
    kernel.engine.run_until_idle()
    twice = client.post(f"/api/hiring/candidates/{cand}/reject", json=body, headers=tara)
    assert twice.status_code == 409
    with _sys(kernel) as conn:
        run = conn.execute(
            "select run_id from workflow_run where workflow_id like 'hiring.reject.%%' and subject_id = %s and state in ('running','waiting','paused')",
            (cand,),
        ).fetchone()
        assert run is not None
        conn.execute(
            "update step_run set state = 'skipped', ended_at = now() where run_id = %s and state in ('queued','waiting','human','claimed','paused')",
            (run["run_id"],),
        )
        conn.execute(
            "update human_task set status = 'cancelled' where run_id = %s and status = 'open'",
            (run["run_id"],),
        )
        conn.execute(
            "update workflow_run set state = 'cancelled', ended_at = now() where run_id = %s",
            (run["run_id"],),
        )
    again = client.post(f"/api/hiring/candidates/{cand}/reject", json=body, headers=tara)
    assert again.status_code == 200, again.text
    kernel.engine.run_until_idle()
    with _sys(kernel) as conn:
        open_tasks = conn.execute(
            "select count(*) as n from human_task where subject_id = %s and status = 'open' and decision_id = 'hiring.final'",
            (cand,),
        ).fetchone()["n"]
    assert open_tasks == 1
