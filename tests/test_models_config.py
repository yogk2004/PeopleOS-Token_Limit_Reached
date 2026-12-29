"""config/models.yaml and config/hardware_profiles.yaml are consistent, and the router orders the
catalogue the way the docs say: local first, then the cheapest capable hosted models."""

from __future__ import annotations

import pytest

from peopleos.kernel.models.config import (
    LABELS,
    ModelsConfig,
    load_hardware_profiles,
    load_models_config,
)
from peopleos.kernel.models.cost import CostMeter
from peopleos.kernel.models.fake import FakeProvider
from peopleos.kernel.models.router import Capacity, Router
from peopleos.settings import get_settings


def test_profiles_and_tiers_are_consistent():
    cfg = load_models_config()
    profiles = load_hardware_profiles()
    for p in profiles.profiles.values():
        assert p.local_t1 in cfg.models and cfg.is_local(cfg.model(p.local_t1))
        for key in p.local_models:
            assert cfg.is_local(cfg.model(key)), key
    for name, tier in cfg.tiers.items():
        assert tier.floor in LABELS, name
        assert 0.0 < cfg.gate(name) <= 1.0, name
    assert cfg.routing.preference in cfg.routing.capability_floor
    assert cfg.routing.max_escalations == 2 and cfg.routing.max_failovers == 2


def _router(cfg: ModelsConfig, capacity: Capacity) -> Router:
    fakes = {name: FakeProvider(name, p) for name, p in cfg.providers.items()}
    r = Router(cfg, fakes, get_settings(), CostMeter(cfg, "ram_4gb"))
    r.refresh(capacity=capacity)
    return r


def test_router_orders_the_4gb_laptop_local_first_then_cheapest_hosted():
    cfg = load_models_config().model_copy(deep=True)
    laptop = Capacity(
        ram_total_gb=7.8,
        ram_available_gb=4.0,
        installed=frozenset({"qwen2.5:1.5b"}),
        ollama_ok=True,
        source="injected",
    )
    plan = _router(cfg, laptop).plan(tier="T1", task_class="simple")
    assert [c.key for c in plan.order] == [
        "qwen2.5-1.5b-local",
        "gpt-oss-20b-groq",
        "gpt-oss-120b-groq",
        "gemini-3.5-flash-lite",
        "qwen3.8-27b-groq",
        "gemini-3.5-flash",
    ]
    out = {c.key: c.excluded for c in plan.candidates if c.excluded}
    # the bigger local models are opt-in (enable them on the Models page once they fit)
    assert out["qwen2.5-7b-local"].startswith("disabled")
    assert out["qwen2.5-14b-local"].startswith("disabled")
    assert out["gemini-3.1-pro-preview"].startswith("disabled")
    costs = [c.est_cost_inr for c in plan.order]
    assert costs == sorted(costs) and costs[0] > 0


def test_models_declare_price_provenance_and_licence():
    cfg = load_models_config()
    for m in cfg.models.values():
        assert m.licence and m.licence_verified_on, m.key
        assert "P3" not in m.allowed_data_classes
        if cfg.is_local(m):
            assert m.price_confidence == "free" and m.compute_inr_per_second > 0, m.key
            assert m.ram_needed_gb and m.ram_needed_gb > 0, m.key
        else:
            assert m.price_source, m.key
            assert m.price_confidence in ("official", "third_party", "unverified"), m.key
        if m.price_confidence == "unverified":
            assert not m.enabled, f"{m.key}: a model with an unverified price must stay disabled"


def test_free_tier_providers_are_demo_only_and_local_is_india():
    cfg = load_models_config()
    for name, p in cfg.providers.items():
        if p.is_free_tier:
            assert not p.hosting.production_ok, name
        if p.is_local:
            assert p.hosting.region == "IN" and p.hosting.production_ok


def _raw() -> dict:
    return {
        "price_table_version": "t",
        "providers": {"x": {"type": "ollama"}},
        "models": {"m": {"provider": "x", "name": "n"}},
        "tiers": {"T1": {"floor": "simple", "min_confidence": 0.8}},
    }


def test_bad_references_and_tunables_are_rejected():
    raw = _raw()
    raw["models"]["m"]["provider"] = "nope"
    with pytest.raises(ValueError, match="unknown provider"):
        ModelsConfig.model_validate(raw)
    raw = _raw()
    raw["tiers"]["T1"]["floor"] = "enormous"
    with pytest.raises(ValueError):
        ModelsConfig.model_validate(raw)
    raw = _raw()
    raw["routing"] = {"preference": "cheapest"}
    with pytest.raises(ValueError):
        ModelsConfig.model_validate(raw)
    raw = _raw()
    raw["routing"] = {"max_escalations": -1}
    with pytest.raises(ValueError, match="cannot be negative"):
        ModelsConfig.model_validate(raw)
    raw = _raw()
    raw["models"]["m"]["quality_prior"] = 1.5
    with pytest.raises(ValueError, match="quality_prior"):
        ModelsConfig.model_validate(raw)


def test_defaults_fill_in_every_preference_and_gate():
    cfg = ModelsConfig.model_validate(_raw())
    assert set(cfg.routing.capability_floor) == {"lowest_cost", "balanced", "best_quality"}
    assert cfg.gate("T1") == 0.8
    cfg.tiers["T1"].min_confidence = 0.0
    assert cfg.gate("T1") == cfg.routing.default_min_confidence
    assert cfg.model("m").ram_needed_gb is None  # no download size: unknown, assumed to fit


def test_p3_can_never_be_allowed_for_a_model():
    raw = _raw()
    raw["models"]["m"]["allowed_data_classes"] = ["P0", "P3"]
    with pytest.raises(ValueError, match="P3"):
        ModelsConfig.model_validate(raw)
