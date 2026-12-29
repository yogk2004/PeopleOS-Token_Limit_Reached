"""Cost-aware routing: cheapest capable model first, escalation only on a weak answer, the pool
follows what this machine can run and which keys exist, and budgets end in a named human.
Deterministic: fake providers only, injected capacity, no network."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from peopleos.cli.main import app
from peopleos.kernel.db import DbContext
from peopleos.kernel.errors import BudgetExceeded, KernelError
from peopleos.kernel.models.agent_runner import GatewayAgentRunner
from peopleos.kernel.models.config import load_models_config
from peopleos.kernel.models.fake import FakeProvider
from peopleos.kernel.models.gateway import build_gateway
from peopleos.kernel.models.providers import ProviderError
from peopleos.kernel.models.router import Capacity, ComplexityScorer
from peopleos.kernel.pdp.governance import Governance
from peopleos.kernel.principal import Principal

pytestmark = [pytest.mark.db, pytest.mark.governance]

LAPTOP = Capacity(
    ram_total_gb=7.8,
    ram_available_gb=4.0,
    installed=frozenset({"qwen2.5:1.5b"}),
    ollama_ok=True,
    source="injected",
)
WORKSTATION = Capacity(
    ram_total_gb=16.0,
    ram_available_gb=12.5,
    installed=frozenset({"qwen2.5:1.5b", "qwen2.5:14b"}),
    ollama_ok=True,
    source="injected",
)
SIMPLE = {"text": "what is my leave balance"}


def _build(settings, envelope, *, capacity=LAPTOP, installed=("qwen2.5:1.5b",)):
    cfg = load_models_config().model_copy(deep=True)
    for m in cfg.models.values():  # the bigger local models are opt-in; these tests are about RAM
        if cfg.is_local(m):
            m.enabled = True
    fakes = {
        name: FakeProvider(name, p, installed=list(installed) if name == "ollama" else None)
        for name, p in cfg.providers.items()
    }
    gw = build_gateway(
        settings,
        Governance.load(),
        providers=fakes,
        envelope=envelope,
        config=cfg,
        hardware_profile="ram_4gb",
        capacity=capacity,
    )
    gw.fakes = fakes
    return gw


@pytest.fixture
def gw(settings, envelope, seeded):
    return _build(settings, envelope)


def _call(gw, conn, run_id, **kw):
    args = {"tier": "T1", "purpose": "router-test", "system_prompt": "Classify.", "payload": SIMPLE}
    args.update(kw)
    return gw.complete(conn, run_id=run_id, **args)


def _ledger(conn, run_id):
    return [
        dict(r)
        for r in conn.execute(
            "select model, status, escalation, route_reason, attempt_no, cost_inr from cost_ledger where run_id = %s order by id",
            (run_id,),
        ).fetchall()
    ]


# ---- the cascade ----------------------------------------------------------------------------------
def test_simple_task_uses_the_cheapest_model_with_no_escalation(conn, gw):
    gw.fakes["ollama"].script.append({"label": "leave_balance", "confidence": 0.9})
    call = _call(gw, conn, "rt-1")
    assert call.model_key == "qwen2.5-1.5b-local" and call.escalations == 0 and call.gate_met
    assert call.routing["complexity"]["label"] == "simple"
    assert call.routing["order"][0] == "qwen2.5-1.5b-local"
    costs = {c["model"]: c["est_cost_inr"] for c in call.routing["candidates"] if not c["excluded"]}
    assert costs["qwen2.5-1.5b-local"] == min(costs.values())
    rows = _ledger(conn, "rt-1")
    assert len(rows) == 1 and rows[0]["escalation"] is False and rows[0]["attempt_no"] == 1
    assert rows[0]["route_reason"] == "cheapest capable"
    assert all(not f.calls for n, f in gw.fakes.items() if n != "ollama")


def test_low_confidence_escalates_exactly_once_to_the_next_cheapest_more_capable_model(conn, gw):
    gw.fakes["ollama"].script.append({"label": "other", "confidence": 0.5})
    gw.fakes["groq"].script.append({"label": "payslip", "confidence": 0.92})
    call = _call(gw, conn, "rt-2")
    assert call.model_key == "gpt-oss-20b-groq" and call.escalations == 1 and call.gate_met
    live = [a for a in call.attempts if a.outcome != "skipped"]
    assert [a.outcome for a in live] == ["low_confidence", "ok"]
    assert live[1].reason.startswith(
        "escalation after qwen2.5-1.5b-local: low_confidence 0.50 < 0.85"
    )
    assert [r["escalation"] for r in _ledger(conn, "rt-2")] == [False, True]
    assert len(gw.fakes["groq"].calls) == 1 and not gw.fakes["gemini"].calls
    # the whole call is costed, not only the answer that was kept
    assert call.cost_inr == pytest.approx(sum(a.cost_inr for a in live))


def test_complex_work_skips_every_model_below_the_capability_floor(conn, gw):
    gw.fakes["groq"].script.append({"verdict": "conflict", "confidence": 0.9})
    call = _call(gw, conn, "rt-3", task_class="complex")
    assert call.routing["complexity"]["label"] == "complex"
    skipped = {c["model"]: c["skipped"] for c in call.routing["candidates"] if c["skipped"]}
    assert "below the 0.75 needed for complex work" in skipped["qwen2.5-1.5b-local"]
    assert "gpt-oss-20b-groq" in skipped  # a 21B mixture is assumed 0.74: not enough for complex
    assert call.model_key == "gpt-oss-120b-groq" and not gw.fakes["ollama"].calls


def test_a_bigger_model_is_never_used_just_because_it_is_bigger(conn, gw):
    """The 120B model is eligible for simple work but costs more, so it is only an escalation."""
    gw.fakes["ollama"].script.append({"label": "leave_balance", "confidence": 0.95})
    call = _call(gw, conn, "rt-4")
    assert call.model_key == "qwen2.5-1.5b-local"
    order = call.routing["order"]
    assert order.index("gpt-oss-120b-groq") > order.index("gpt-oss-20b-groq") > 0


def test_escalation_stops_at_the_limit_and_returns_the_best_answer(conn, gw):
    for f in gw.fakes.values():
        f.always = {"label": "other", "confidence": 0.3}
    gw.fakes["groq"].script.append({"label": "other", "confidence": 0.6})  # first groq call: 20b
    gw.fakes["groq"].always = None
    gw.fakes["groq"].default = {"label": "other", "confidence": 0.3}
    call = _call(gw, conn, "rt-5")
    assert call.escalations == gw.config.routing.max_escalations == 2 and not call.gate_met
    assert call.model_key == "gpt-oss-20b-groq" and call.confidence == pytest.approx(0.6)
    assert len(_ledger(conn, "rt-5")) == 3 and not gw.fakes["gemini"].calls


# ---- budgets ----------------------------------------------------------------------------------------
def test_exhausted_budget_refuses_before_any_call(conn, gw):
    with pytest.raises(BudgetExceeded):
        _call(gw, conn, "rt-6", budget_inr=0.000001)
    assert all(not f.calls for f in gw.fakes.values())
    assert _ledger(conn, "rt-6") == []


def test_budget_ends_the_cascade_and_hands_the_weak_answer_to_the_caller(conn, gw):
    """The cheap local answer is weak, but every escalation would break the run budget: the call
    returns the weak answer with gate_met false, so the caller routes the step to a human."""
    gw.fakes["ollama"].script.append({"label": "other", "confidence": 0.4})
    call = _call(gw, conn, "rt-7", budget_inr=0.02)
    assert call.model_key == "qwen2.5-1.5b-local" and not call.gate_met and call.escalations == 0
    budget_skips = [a for a in call.attempts if a.outcome == "skipped" and "run budget" in a.detail]
    assert budget_skips and not gw.fakes["groq"].calls and not gw.fakes["gemini"].calls


@pytest.fixture
def budget_kernel(kernel, envelope):
    gw = _build(kernel.settings, envelope)
    previous = kernel.engine.agent_runner
    kernel.engine.agent_runner = GatewayAgentRunner(gw)
    yield kernel, gw
    kernel.engine.agent_runner = previous


def test_exhausted_run_budget_ends_in_a_named_human_task_with_no_more_calls(budget_kernel, people):
    kernel, gw = budget_kernel
    for f in gw.fakes.values():
        f.always = {"verdict": "documents_ok", "confidence": 0.95}
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        run_id = kernel.engine.start_run(
            conn,
            "demo.agent",
            principal=Principal.system(),
            subject_type="employee",
            subject_id=people["ravi.nair"].emp_id,
        )
        conn.execute("update workflow_run set budget_inr = 0.000001 where run_id = %s", (run_id,))
    kernel.engine.run_until_idle()
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        st = kernel.engine.status(conn, run_id)
        tasks = conn.execute(
            "select kind, assignee_user_id, status from human_task where run_id = %s", (run_id,)
        ).fetchall()
        ledger = conn.execute(
            "select count(*) as n from cost_ledger where run_id = %s", (run_id,)
        ).fetchone()["n"]
    step = st.step("verify")
    assert step["state"] == "human" and "budget" in step["output"]["_agent"]["reasoning"]
    assert tasks and tasks[0]["status"] == "open" and tasks[0]["assignee_user_id"]
    assert ledger == 0 and all(not f.calls for f in gw.fakes.values())
    with kernel.db.tx(ctx=DbContext.system()) as conn:  # leave no open task for later sweeps
        conn.execute("delete from human_task where run_id = %s", (run_id,))


# ---- the pool: capacity, keys, data classes ---------------------------------------------------------
def test_a_model_that_cannot_run_here_is_never_chosen_even_if_cheapest(settings, envelope, conn):
    gw = _build(settings, envelope, installed=("qwen2.5:1.5b", "qwen2.5:7b"))
    gw.config.models["qwen2.5-7b-local"].compute_inr_per_second = 0.00001  # now the cheapest
    gw.refresh_pool(
        capacity=Capacity(
            ram_total_gb=7.8,
            ram_available_gb=4.0,
            installed=frozenset({"qwen2.5:1.5b", "qwen2.5:7b"}),
            ollama_ok=True,
            source="injected",
        )
    )
    gw.fakes["ollama"].script.append({"label": "x", "confidence": 0.9})
    call = _call(gw, conn, "rt-8")
    out = {c["model"]: c["excluded"] for c in call.routing["candidates"]}
    assert out["qwen2.5-7b-local"] == "needs about 4.8 GB of RAM, 4 GB free"
    assert call.model_key == "qwen2.5-1.5b-local"
    # with enough memory the same model is the cheapest and goes first
    gw.refresh_pool(
        capacity=Capacity(
            ram_total_gb=16.0,
            ram_available_gb=12.0,
            installed=frozenset({"qwen2.5:1.5b", "qwen2.5:7b"}),
            ollama_ok=True,
            source="injected",
        )
    )
    plan = gw.plan(tier="T1", payload=SIMPLE)
    assert plan.order[0].key == "qwen2.5-7b-local"


def test_injected_capacity_adds_the_large_local_model(gw):
    before = {c.key for c in gw.plan(tier="T1", task_class="complex", payload=SIMPLE).order}
    assert "qwen2.5-14b-local" not in before
    gw.refresh_pool(capacity=WORKSTATION)
    plan = gw.plan(tier="T1", task_class="complex", payload=SIMPLE, preference="lowest_cost")
    assert "qwen2.5-14b-local" in {c.key for c in plan.order}
    assert plan.capacity["ram_available_gb"] == 12.5


def test_hosted_model_without_an_api_key_is_excluded(conn, gw):
    gw.fakes["groq"].keys = []
    gw.fakes["ollama"].always = ProviderError("ollama: HTTP 503: busy", retryable=True, status=503)
    gw.fakes["gemini"].script.append({"label": "x", "confidence": 0.9})
    call = _call(gw, conn, "rt-9")
    out = {c["model"]: c["excluded"] for c in call.routing["candidates"]}
    assert out["gpt-oss-20b-groq"] == "no API key: set GROQ_API_KEY in .env"
    assert call.model_key == "gemini-3.5-flash-lite" and not gw.fakes["groq"].calls


def test_p3_data_is_never_routed_to_any_model(conn, gw):
    with pytest.raises(KernelError, match="P3"):
        _call(gw, conn, "rt-10", data_classes=("P0", "P3"))
    assert all(not f.calls for f in gw.fakes.values())
    assert all("P3" not in m.allowed_data_classes for m in gw.config.models.values())


def test_ollama_down_leaves_only_hosted_models(settings, envelope):
    gw = _build(
        settings,
        envelope,
        capacity=Capacity(
            ram_available_gb=4.0, installed=frozenset(), ollama_ok=False, source="injected"
        ),
    )
    plan = gw.plan(tier="T1", payload=SIMPLE)
    assert all(not c.local for c in plan.order) and plan.order
    out = {c.key: c.excluded for c in plan.candidates if c.excluded}
    assert out["qwen2.5-1.5b-local"].startswith("Ollama is not reachable")


# ---- determinism and preferences --------------------------------------------------------------------
def test_the_same_input_always_gives_the_same_decision(gw):
    payload = {"documents": [{"type": "id"}, {"type": "address"}], "all_checks_passed": False}
    a = gw.plan(tier="T1", payload=payload, text=json.dumps(payload))
    b = gw.plan(tier="T1", payload=payload, text=json.dumps(payload))
    assert a.as_dict() == b.as_dict()
    assert a.complexity.reasons  # every decision explains itself


def test_the_three_preferences_change_the_choice_for_moderate_work(gw):
    picks = {
        pref: gw.plan(tier="T1", task_class="moderate", payload=SIMPLE, preference=pref)
        .order[0]
        .key
        for pref in ("lowest_cost", "balanced", "best_quality")
    }
    assert picks == {
        "lowest_cost": "qwen2.5-1.5b-local",
        "balanced": "gpt-oss-20b-groq",
        "best_quality": "gpt-oss-120b-groq",
    }


def test_complexity_scorer_reads_signals_not_people():
    scorer = ComplexityScorer(load_models_config())
    small = scorer.score(
        task_class="simple", text="leave balance?", payload={"q": "leave balance?"}
    )
    assert small.label == "simple" and small.score < 0.4
    heavy_payload = {
        "documents": [{"id": i} for i in range(10)],
        "all_checks_passed": False,
        "conflicts": ["name differs"],
    }
    heavy = scorer.score(
        task_class="simple",
        text="harassment complaint with a legal dispute " + json.dumps(heavy_payload),
        payload=heavy_payload,
        json_schema={"properties": {f"f{i}": {"type": "string"} for i in range(9)}},
        prior_failures=1,
    )
    assert heavy.label == "complex" and heavy.score >= 0.7
    joined = " ".join(heavy.reasons)
    assert "items to compare" in joined and "conflict flags" in joined
    assert "policy-sensitive wording" in joined and "earlier failed attempt" in joined
    assert "output schema" in joined
    floor = scorer.score(task_class="simple", tier_floor="complex", text="x", payload={})
    assert floor.label == "complex" and "tier handles at least complex" in " ".join(floor.reasons)
    assert scorer.score(task_class="explain", text="", payload={}).label == "moderate"
    assert heavy == scorer.score(
        task_class="simple",
        text="harassment complaint with a legal dispute " + json.dumps(heavy_payload),
        payload=heavy_payload,
        json_schema={"properties": {f"f{i}": {"type": "string"} for i in range(9)}},
        prior_failures=1,
    )


# ---- measurements feed the router -------------------------------------------------------------------
def test_pool_follows_the_latest_hardware_measurement(settings, envelope, conn):
    gw = _build(settings, envelope, capacity=None, installed=("qwen2.5:1.5b", "qwen2.5:14b"))
    conn.execute(
        """insert into hardware_measurement(profile, host_os, ram_total_gb, ram_available_gb, vram_total_gb,
                                            models_installed, models_missing, verdict, details)
           values ('ram_16gb', 'test', 16, 12.5, 0, %s, '[]', 'ok', %s)""",
        (json.dumps(["qwen2.5:1.5b", "qwen2.5:14b"]), json.dumps({"ollama_ok": True})),
    )
    cap = gw.refresh_pool(conn)
    assert cap.source.startswith("hardware check #") and cap.ram_available_gb == 12.5
    plan = gw.plan(tier="T1", task_class="complex", payload=SIMPLE, preference="lowest_cost")
    assert "qwen2.5-14b-local" in {c.key for c in plan.order}
    # a newer check is picked up without a restart
    conn.execute(
        """insert into hardware_measurement(profile, host_os, ram_total_gb, ram_available_gb, models_installed, verdict, details)
           values ('ram_4gb', 'test', 7.8, 2.0, %s, 'ok', %s)""",
        (json.dumps(["qwen2.5:1.5b", "qwen2.5:14b"]), json.dumps({"ollama_ok": True})),
    )
    gw.router._last_check = 0.0
    assert gw.router.maybe_refresh(conn) is True
    out = {c.key: c.excluded for c in gw.plan(tier="T1", payload=SIMPLE).candidates}
    assert out["qwen2.5-14b-local"] == "needs about 9.5 GB of RAM, 2 GB free"


def test_measured_eval_accuracy_replaces_the_assumed_prior(conn, gw):
    for task, acc in (("intent", 0.95), ("doc_verifier", 0.85)):
        conn.execute(
            """insert into eval_run(hardware_profile, tier, model_key, provider, task, n, correct, accuracy)
               values ('ram_4gb', 'T1', 'gpt-oss-20b-groq', 'groq', %s, 20, %s, %s)""",
            (task, int(acc * 20), acc),
        )
    gw.refresh_pool(conn)
    q20 = gw.router.quality_of(gw.config.model("gpt-oss-20b-groq"))
    assert q20.source == "measured" and q20.value == pytest.approx(0.9)
    q120 = gw.router.quality_of(gw.config.model("gpt-oss-120b-groq"))
    assert q120.source == "assumed" and "117B" in q120.detail
    q15 = gw.router.quality_of(gw.config.model("qwen2.5-1.5b-local"))
    assert q15.source == "measured"  # from the profile's eval_accuracy or an eval_run row


def test_routing_decision_is_logged_with_every_payload(conn, gw):
    gw.fakes["ollama"].script.append({"label": "other", "confidence": 0.5})
    gw.fakes["groq"].script.append({"label": "payslip", "confidence": 0.92})
    call = _call(gw, conn, "rt-11")
    rows = conn.execute(
        "select id, model, response_summary from model_payload_log where run_id = %s order by id",
        ("rt-11",),
    ).fetchall()
    assert [r["model"] for r in rows] == ["qwen2.5-1.5b-local", "gpt-oss-20b-groq"]
    summaries = [json.loads(r["response_summary"]) for r in rows]
    assert [s["chosen"] for s in summaries] == [False, True]
    routing = summaries[1]["routing"]
    assert routing["chosen"] == "gpt-oss-20b-groq" and routing["escalations"] == 1
    assert {c["model"] for c in routing["candidates"]} == set(gw.config.models)
    assert call.payload_log_id == rows[1]["id"]


def test_route_cli_dry_run_explains_without_calling_a_model():
    r = CliRunner().invoke(
        app,
        ["models", "route", "--explain", "what is my leave balance", "--json"],
        env={"COLUMNS": "200"},
    )
    assert r.exit_code == 0, r.output
    plan = json.loads(r.output)
    assert plan["complexity"]["label"] == "simple" and plan["candidates"]
    assert "order" in plan and plan["preference"] in ("lowest_cost", "balanced", "best_quality")
