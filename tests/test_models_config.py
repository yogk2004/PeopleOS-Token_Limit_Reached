"""config/models.yaml and config/hardware_profiles.yaml are consistent and resolve per profile."""

from __future__ import annotations

import pytest

from peopleos.kernel.models.config import ModelsConfig, load_hardware_profiles, load_models_config


def test_every_tier_resolves_on_every_profile():
    cfg = load_models_config()
    profiles = load_hardware_profiles()
    for p in profiles.profiles.values():
        assert p.local_t1 in cfg.models
        for key in p.local_models:
            assert cfg.is_local(cfg.model(key)), key
        for tier in cfg.tiers:
            chain = cfg.resolve_tier(tier, p)
            assert chain, (tier, p.key)
            assert len({m.key for m in chain}) == len(chain)


def test_t1_is_local_first_then_hosted_on_ram_4gb():
    cfg = load_models_config()
    chain = [m.key for m in cfg.resolve_tier("T1", load_hardware_profiles().get("ram_4gb"))]
    assert chain == ["qwen2.5-1.5b-local", "gpt-oss-20b-groq", "gemini-3.5-flash-lite"]


def test_models_declare_price_provenance_and_licence():
    cfg = load_models_config()
    for m in cfg.models.values():
        assert m.licence and m.licence_verified_on, m.key
        assert "P3" not in m.allowed_data_classes
        if cfg.is_local(m):
            assert m.price_confidence == "free" and m.compute_inr_per_second > 0, m.key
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
        "tiers": {"T1": {"primary": "m"}},
    }


def test_bad_references_are_rejected():
    raw = _raw()
    raw["models"]["m"]["provider"] = "nope"
    with pytest.raises(ValueError, match="unknown provider"):
        ModelsConfig.model_validate(raw)
    raw = _raw()
    raw["tiers"]["T1"]["primary"] = "ghost"
    with pytest.raises(ValueError, match="unknown model"):
        ModelsConfig.model_validate(raw)


def test_p3_can_never_be_allowed_for_a_model():
    raw = _raw()
    raw["models"]["m"]["allowed_data_classes"] = ["P0", "P3"]
    with pytest.raises(ValueError, match="P3"):
        ModelsConfig.model_validate(raw)
