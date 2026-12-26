"""Typed view of `config/models.yaml` and `config/hardware_profiles.yaml`.

Changing a provider, a model, a price or a tier is an edit to YAML; this module only validates it
and answers questions such as "which models serve tier T1 on the ram_4gb profile?".
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from peopleos.kernel.errors import ConfigError
from peopleos.settings import REPO_ROOT

MODELS_PATH = REPO_ROOT / "config" / "models.yaml"
PROFILES_PATH = REPO_ROOT / "config" / "hardware_profiles.yaml"
PROFILE_REF = "@profile."


class Hosting(BaseModel):
    region: str = "UNKNOWN"
    location: str = ""
    tier: str = ""  # "free" marks a rate-limited free tier (demo only)
    production_ok: bool = False
    note: str = ""


class ProviderConfig(BaseModel):
    type: Literal["ollama", "openai_compatible", "gemini"]
    base_url: str = ""
    base_url_env: str = ""
    api_key_env: str = ""
    api_key_env_fallback: str = ""
    hosting: Hosting = Field(default_factory=Hosting)
    timeout_seconds: float = 60.0
    verified_on: str = ""

    @property
    def is_local(self) -> bool:
        return self.type == "ollama"

    @property
    def is_free_tier(self) -> bool:
        return self.hosting.tier == "free"


class Price(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    input: float = Field(0.0, alias="in")
    output: float = Field(0.0, alias="out")


class ModelConfig(BaseModel):
    key: str = ""
    provider: str
    name: str
    params_b: float | None = None
    quantisation: str = ""
    approx_download_gb: float | None = None
    context_window: int = 8192
    max_tokens: int = 600
    temperature: float = 0.1
    extra: dict[str, Any] = Field(default_factory=dict)
    price_usd_per_mtok: Price = Field(default_factory=lambda: Price.model_validate({}))
    price_confidence: Literal["official", "third_party", "unverified", "free"] = "unverified"
    price_source: str = ""
    free_credit_balance_usd: float = 0.0
    compute_inr_per_second: float = 0.0
    licence: str = ""
    licence_source: str = ""
    licence_verified_on: str = ""
    allowed_data_classes: list[str] = Field(default_factory=lambda: ["P0", "P1", "P2"])
    enabled: bool = True
    note: str = ""

    @model_validator(mode="after")
    def _never_p3(self) -> ModelConfig:
        if "P3" in self.allowed_data_classes:
            raise ValueError(f"model {self.name}: P3 data may never reach a model")
        return self


class TierConfig(BaseModel):
    description: str = ""
    primary: str
    failover: list[str] = Field(default_factory=list)
    min_confidence: float = 0.0
    allowed_task_classes: list[str] = Field(default_factory=list)
    note: str = ""

    @property
    def chain(self) -> list[str]:
        return [self.primary, *self.failover]


class Budgets(BaseModel):
    default_run_budget_inr: float = 3.0
    per_call_max_tokens_hard_cap: int = 1500
    daily_hosted_budget_inr: float = 150.0
    hosted_requests_per_minute: int = 10
    rate_limit_cooldown_seconds: float = 15.0


class EgressConfig(BaseModel):
    region_allow_production: list[str] = Field(default_factory=lambda: ["IN"])
    log_masked_payloads: bool = True
    never_send: list[str] = Field(default_factory=list)
    tokenise_keys: list[str] = Field(
        default_factory=lambda: ["first_name", "last_name", "name", "full_name", "email", "emp_id"]
    )
    drop_keys: list[str] = Field(default_factory=list)
    drop_key_suffixes: list[str] = Field(default_factory=lambda: ["_last4", "_enc", "_hash"])
    vault_ttl: str = "P7D"


class CalibrationConfig(BaseModel):
    bins: int = 10
    min_samples_per_model: int = 20
    eval_sets: str = "config/eval"


class EmbeddingsConfig(BaseModel):
    model: str = "BAAI/bge-small-en-v1.5"
    dimensions: int = 384
    compute_inr_per_second: float = 0.0003
    licence: str = "MIT"


class ModelsConfig(BaseModel):
    price_table_version: str
    fx_inr_per_usd: float = 90.0
    default_hardware_profile: str = "ram_4gb"
    providers: dict[str, ProviderConfig]
    models: dict[str, ModelConfig]
    tiers: dict[str, TierConfig]
    embeddings: EmbeddingsConfig = Field(default_factory=EmbeddingsConfig)
    budgets: Budgets = Field(default_factory=Budgets)
    egress: EgressConfig = Field(default_factory=EgressConfig)
    calibration: CalibrationConfig = Field(default_factory=CalibrationConfig)

    @model_validator(mode="after")
    def _check_references(self) -> ModelsConfig:
        for key, m in self.models.items():
            m.key = key
            if m.provider not in self.providers:
                raise ValueError(f"model {key}: unknown provider {m.provider!r}")
        for tier, t in self.tiers.items():
            for ref in t.chain:
                if not ref.startswith(PROFILE_REF) and ref not in self.models:
                    raise ValueError(f"tier {tier}: unknown model {ref!r}")
        return self

    @classmethod
    def load(cls, path: Path = MODELS_PATH) -> ModelsConfig:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            return cls.model_validate(raw)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise ConfigError(f"{path.name}: {exc}") from exc

    def model(self, key: str) -> ModelConfig:
        try:
            return self.models[key]
        except KeyError:
            raise ConfigError(f"unknown model {key!r} (see config/models.yaml)") from None

    def provider_of(self, model: ModelConfig) -> ProviderConfig:
        return self.providers[model.provider]

    def tier(self, name: str) -> TierConfig:
        try:
            return self.tiers[name]
        except KeyError:
            raise ConfigError(f"unknown tier {name!r}; tiers: {sorted(self.tiers)}") from None

    def resolve_tier(self, tier: str, profile: HardwareProfile) -> list[ModelConfig]:
        """Model chain for a tier on a profile: `@profile.local_t1` becomes the profile's local model."""
        out: list[ModelConfig] = []
        for ref in self.tier(tier).chain:
            keys = [ref]
            if ref.startswith(PROFILE_REF):
                attr = ref[len(PROFILE_REF) :]
                value = getattr(profile, attr, None)
                if value is None:
                    raise ConfigError(f"tier {tier}: profile {profile.key!r} has no {attr!r}")
                keys = [str(v) for v in value] if isinstance(value, list) else [str(value)]
            for k in keys:
                m = self.model(k)
                if m not in out:
                    out.append(m)
        return out

    def is_local(self, model: ModelConfig) -> bool:
        return self.provider_of(model).is_local


class HardwareProfile(BaseModel):
    key: str = ""
    description: str = ""
    local_t1: str
    local_models: list[str] = Field(default_factory=list)
    quantisation: str = ""
    expected_ram_gb: dict[str, float] = Field(default_factory=dict)
    expected_vram_gb: float | None = None
    measured_ram_gb: float | None = None
    measured_vram_gb: float | None = None
    concurrency_limit: int = 1
    embeddings: dict[str, Any] = Field(default_factory=dict)
    ocr: dict[str, Any] = Field(default_factory=dict)
    presidio: dict[str, Any] = Field(default_factory=dict)
    hosted_tiers: list[str] = Field(default_factory=lambda: ["T2", "T3"])
    eval_accuracy: dict[str, float | None] = Field(default_factory=dict)
    cost_note: str = ""

    @property
    def expected_total_ram_gb(self) -> float:
        return float(self.expected_ram_gb.get("total") or sum(self.expected_ram_gb.values()))


class HardwareProfiles(BaseModel):
    default: str
    profiles: dict[str, HardwareProfile]

    @model_validator(mode="after")
    def _keys(self) -> HardwareProfiles:
        for key, p in self.profiles.items():
            p.key = key
        if self.default not in self.profiles:
            raise ValueError(f"default profile {self.default!r} is not defined")
        return self

    @classmethod
    def load(cls, path: Path = PROFILES_PATH) -> HardwareProfiles:
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            return cls.model_validate(raw)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise ConfigError(f"{path.name}: {exc}") from exc

    def get(self, key: str) -> HardwareProfile:
        try:
            return self.profiles[key]
        except KeyError:
            raise ConfigError(
                f"unknown hardware profile {key!r}; options: {sorted(self.profiles)}"
            ) from None


@lru_cache
def load_models_config() -> ModelsConfig:
    return ModelsConfig.load()


@lru_cache
def load_hardware_profiles() -> HardwareProfiles:
    return HardwareProfiles.load()


def clear_config_caches() -> None:
    load_models_config.cache_clear()
    load_hardware_profiles.cache_clear()
