"""Gateway: egress, cheapest-capable routing, failover, budgets, rules-only, production region,
ledger. The cost-aware cascade itself (escalation, capability floors, capacity) is in
tests/test_router.py."""

from __future__ import annotations

import pytest

from peopleos.kernel.errors import BudgetExceeded, ConfigError, ModelUnavailable
from peopleos.kernel.models.calibration import Calibrator
from peopleos.kernel.models.config import load_models_config
from peopleos.kernel.models.fake import FakeProvider
from peopleos.kernel.models.gateway import build_gateway
from peopleos.kernel.models.providers import ProviderError
from peopleos.kernel.models.router import Capacity
from peopleos.kernel.pdp.governance import Governance

pytestmark = [pytest.mark.db, pytest.mark.governance]
PAYLOAD = {
    "first_name": "Ravi",
    "last_name": "Nair",
    "text": "leave balance? call me on 9876543210",
    "pan": "ABCDE1234F",
}
# A 4 GB class laptop with only the small model installed: what the demo machine looks like.
LAPTOP = Capacity(
    ram_total_gb=7.8,
    ram_available_gb=4.0,
    installed=frozenset({"qwen2.5:1.5b"}),
    ollama_ok=True,
    source="injected",
)


@pytest.fixture
def gw(settings, envelope, seeded):
    cfg = load_models_config().model_copy(deep=True)
    fakes = {
        name: FakeProvider(name, p, installed=["qwen2.5:1.5b"] if name == "ollama" else None)
        for name, p in cfg.providers.items()
    }
    g = build_gateway(
        settings,
        Governance.load(),
        providers=fakes,
        envelope=envelope,
        config=cfg,
        hardware_profile="ram_4gb",
        capacity=LAPTOP,
    )
    g.fakes = fakes
    return g


def _call(gw, conn, run_id, **kw):
    args = {"tier": "T1", "purpose": "test", "system_prompt": "Classify.", "payload": PAYLOAD}
    args.update(kw)
    return gw.complete(conn, run_id=run_id, **args)


def test_local_first_with_masked_payload_and_ledger(conn, gw):
    gw.fakes["ollama"].script.append({"label": "leave_balance", "confidence": 0.91})
    call = _call(gw, conn, "run-gw-1")
    assert call.model_key == "qwen2.5-1.5b-local" and call.parsed["label"] == "leave_balance"
    assert call.hosting_region == "IN" and call.failovers == 0
    req = gw.fakes["ollama"].last_request
    sent = req.messages[1].content
    assert "9876543210" not in sent and "Ravi" not in sent and "ABCDE1234F" not in sent
    assert "[PHONE_IN]" in sent and req.messages[0].content.endswith("nothing else.")
    rows = conn.execute(
        "select * from cost_ledger where run_id = %s order by id", ("run-gw-1",)
    ).fetchall()
    assert len(rows) == 1 and rows[0]["status"] == "ok" and rows[0]["is_retry"] is False
    assert rows[0]["provider"] == "ollama" and rows[0]["hardware_profile"] == "ram_4gb"
    assert float(rows[0]["cost_inr"]) > 0 and float(rows[0]["compute_seconds"]) > 0
    assert rows[0]["price_table_version"] == gw.config.price_table_version
    log = conn.execute(
        "select * from model_payload_log where id = %s", (call.payload_log_id,)
    ).fetchone()
    assert log["run_id"] == "run-gw-1" and log["hosting_region"] == "IN"
    assert "9876543210" not in log["masked_payload"] and "Ravi" not in log["masked_payload"]
    assert {d["field"] for d in log["fields_dropped"]} == {"pan"} and log["tokens_in"] > 0


def test_failover_records_error_then_success_and_free_tier_cost(conn, gw):
    gw.fakes["ollama"].always = ProviderError("ollama: HTTP 503: busy", retryable=True, status=503)
    gw.fakes["groq"].script.append({"label": "payslip", "confidence": 0.9})
    call = _call(gw, conn, "run-gw-2")
    assert call.model_key == "gpt-oss-20b-groq" and call.failovers == 1
    assert [a.outcome for a in call.attempts] == ["error", "ok"] and call.escalations == 0
    assert call.attempts[1].reason == "failover after a provider error"
    rows = conn.execute(
        "select status, is_retry, cost_inr, list_cost_inr, credits_used_usd from cost_ledger where run_id = %s order by id",
        ("run-gw-2",),
    ).fetchall()
    assert [(r["status"], r["is_retry"]) for r in rows] == [("error", False), ("ok", True)]
    ok = rows[1]
    assert float(ok["cost_inr"]) == 0 and float(ok["list_cost_inr"]) > 0
    assert float(ok["credits_used_usd"]) > 0 and call.cost_inr == 0 and call.list_cost_inr > 0


def test_missing_local_model_is_reported_not_mocked(conn, gw):
    gw.fakes["ollama"].installed = []
    gw.fakes["groq"].script.append({"ok": True, "confidence": 1})
    call = _call(gw, conn, "run-gw-3", payload={"q": 1})
    assert call.attempts[0].outcome == "error" and "not installed" in call.attempts[0].detail
    assert call.model_key == "gpt-oss-20b-groq"


def test_every_model_failing_raises_model_unavailable_with_reasons(conn, gw):
    for f in gw.fakes.values():
        f.always = ProviderError("down", retryable=True, status=503)
    with pytest.raises(ModelUnavailable, match="qwen2.5-1.5b-local: error"):
        _call(gw, conn, "run-gw-4", payload={"q": 1})
    row = conn.execute(
        "select count(*) as n from cost_ledger where run_id = %s and status = 'error'",
        ("run-gw-4",),
    ).fetchone()
    assert row["n"] == 3


def test_rules_only_mode_blocks_every_call_and_is_audited(conn, gw):
    gw.set_rules_only(conn, True, by="kavya.iyer", reason="incident drill")
    with pytest.raises(ModelUnavailable, match="rules-only"):
        _call(gw, conn, "", payload={"q": 1})
    assert all(not f.calls for f in gw.fakes.values())
    ev = conn.execute(
        "select output_summary from audit_event where action = 'models.rules_only' order by seq desc limit 1"
    ).fetchone()
    assert ev and ev["output_summary"]["on"] is True
    gw.set_rules_only(conn, False, by="kavya.iyer")
    assert gw.rules_only(conn) is False


def test_production_mode_allows_only_india_hosted_providers(conn, gw):
    gw.settings = gw.settings.model_copy(update={"peopleos_mode": "production"})
    gw.fakes["ollama"].installed = []
    with pytest.raises(ModelUnavailable) as exc:
        _call(gw, conn, "run-gw-5", payload={"q": 1})
    assert "production allows only ['IN']" in str(exc.value)
    assert not gw.fakes["groq"].calls and not gw.fakes["gemini"].calls
    gw.fakes["ollama"].installed = ["qwen2.5:1.5b"]
    call = _call(gw, conn, "run-gw-5b", payload={"q": 1})
    assert call.hosting_region == "IN" and call.provider == "ollama"


def test_data_class_gate_skips_models_that_may_not_see_p2(conn, gw):
    gw.config.models["qwen2.5-1.5b-local"].allowed_data_classes = ["P0", "P1"]
    gw.fakes["groq"].script.append({"ok": 1, "confidence": 0.9})
    call = _call(gw, conn, "run-gw-6", payload={"first_name": "Ravi"})
    assert call.attempts[0].outcome == "skipped" and "P2" in call.attempts[0].detail
    assert call.model_key == "gpt-oss-20b-groq"


def test_run_budget_guard_refuses_before_calling(conn, gw):
    with pytest.raises(BudgetExceeded):
        _call(gw, conn, "run-gw-7", tier="T2", payload={"q": 1}, budget_inr=0.000001)
    assert not gw.fakes["groq"].calls and not gw.fakes["gemini"].calls


def test_daily_hosted_budget_skips_hosted_models(conn, gw):
    conn.execute(
        "insert into cost_ledger(kind, provider, model, hosting_region, list_cost_inr, cost_inr) values ('llm','groq','gpt-oss-20b-groq','US', %s, 0)",
        (gw.config.budgets.daily_hosted_budget_inr + 1,),
    )
    gw.fakes["ollama"].installed = []
    with pytest.raises(ModelUnavailable, match="daily hosted budget"):
        _call(gw, conn, "run-gw-8", payload={"q": 1})
    assert not gw.fakes["groq"].calls


def test_disabled_models_are_skipped_and_t3_needs_complex_tasks(conn, gw):
    with pytest.raises(ConfigError):
        _call(gw, conn, "run-gw-9", tier="T3", payload={"q": 1}, task_class="simple")
    gw.config.models["gemini-3.5-flash"].enabled = False
    gw.fakes["groq"].script.append({"ok": 1, "confidence": 0.9})
    call = _call(gw, conn, "run-gw-9", tier="T3", payload={"q": 1}, task_class="complex")
    by_key = {c["model"]: c for c in call.routing["candidates"]}
    assert by_key["gemini-3.5-flash"]["excluded"].startswith("disabled")
    # complex work skips every model below the capability floor, cheapest capable wins
    assert "below the" in by_key["qwen2.5-1.5b-local"]["skipped"]
    assert (
        call.model_key == "gpt-oss-120b-groq" and call.routing["complexity"]["label"] == "complex"
    )
    assert not gw.fakes["gemini"].calls


def test_rate_limited_provider_cools_down_instead_of_being_hammered(conn, gw):
    gw.fakes["ollama"].installed = []
    gw.fakes["groq"].script.append(
        ProviderError("groq: HTTP 429: rate limit", retryable=True, status=429, retry_after=30)
    )
    gw.fakes["gemini"].always = {"ok": 1, "confidence": 0.9}
    first = _call(gw, conn, "run-gw-11", payload={"q": 1})
    assert first.model_key == "gemini-3.5-flash-lite" and first.attempts[1].outcome == "error"
    second = _call(gw, conn, "run-gw-11", payload={"q": 2})
    skipped = [a for a in second.attempts if a.model_key == "gpt-oss-20b-groq"][0]
    assert skipped.outcome == "skipped" and "rate-limited" in skipped.detail
    assert len(gw.fakes["groq"].calls) == 1 and 0 < gw.rate_limited_for("groq") <= 30


def test_non_json_answers_are_returned_unparsed(conn, gw):
    """A refusal escalates to more capable models; when they all refuse the text comes back as
    it was said, never turned into made-up JSON."""
    for f in gw.fakes.values():
        f.always = "I cannot help with that."
    call = _call(gw, conn, "run-gw-10", payload={"q": 1})
    assert call.parsed is None and call.text.startswith("I cannot")
    assert call.escalations == gw.config.routing.max_escalations and not call.gate_met
    assert [a.outcome for a in call.attempts if a.outcome != "skipped"] == ["refusal"] * 3


def test_calibration_replaces_raw_confidence_once_measured(conn):
    cal = Calibrator(bins=10, min_samples=10)
    assert cal.calibrate(conn, "m", "intent", 0.95) == (0.95, False)
    for i in range(12):
        cal.record(conn, "m", "intent", 0.95, correct=i < 4)  # 4 of 12 right at "0.95"
    value, calibrated = cal.calibrate(conn, "m", "intent", 0.97)
    assert calibrated and value == pytest.approx((4 + 1) / (12 + 2), abs=1e-4)
    curve = cal.curve(conn, "m", "intent")
    assert curve["samples"] == 12 and curve["bins"][9]["n"] == 12
    assert curve["expected_calibration_error"] > 0.5


@pytest.mark.slow
def test_embedder_meters_compute(conn, gw):
    from peopleos.kernel.models.embeddings import Embedder

    emb = Embedder(gw.config.embeddings, gw.cost)
    vecs = emb.embed(["earned leave carry forward"], conn, tag="embed-test")
    assert len(vecs) == 1 and len(vecs[0]) == 384
    row = conn.execute(
        "select kind, provider, compute_seconds from cost_ledger where tag = 'embed-test' order by id desc limit 1"
    ).fetchone()
    assert row and row["kind"] == "embedding" and row["provider"] == "local"
    assert float(row["compute_seconds"]) > 0
