"""Typed view of `config/models.yaml` and `config/hardware_profiles.yaml`.

Changing a provider, a model, a price, a tier gate or a routing tunable is an edit to YAML; this
module only validates it and answers questions such as "what does tier T2 require?" or "which
capability floor applies to a complex task under the balanced preference?". Which model answers a
call is decided at run time by `peopleos.kernel.models.router` from these figures and from what
this machine can run.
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
LOCAL_MODELS_PATH = (
    REPO_ROOT / "config" / "models.local.yaml"
)  # gitignored; written by the Models page
PROFILES_PATH = REPO_ROOT / "config" / "hardware_profiles.yaml"


def deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """`over` on top of `base`: nested dicts merge key by key, anything else is replaced."""
    out: dict[str, Any] = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


ComplexityLabel = Literal["simple", "moderate", "complex"]
Preference = Literal["lowest_cost", "balanced", "best_quality"]
LABELS: tuple[str, ...] = ("simple", "moderate", "complex")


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
    ram_gb_needed: float | None = (
        None  # local models: RAM to load and run; estimated from the download when absent
    )
    quality_prior: float | None = (
        None  # assumed capability 0..1 until an eval measures it (hosted models without a size)
    )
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
        if self.quality_prior is not None and not 0.0 <= self.quality_prior <= 1.0:
            raise ValueError(f"model {self.name}: quality_prior must be between 0 and 1")
        return self

    @property
    def ram_needed_gb(self) -> float | None:
        """RAM a local model needs: the configured figure, else weights plus a context allowance."""
        if self.ram_gb_needed is not None:
            return self.ram_gb_needed
        if self.approx_download_gb is not None:
            return round(self.approx_download_gb * 1.2 + 0.4, 1)
        return None


class TierConfig(BaseModel):
    """A tier is a service level: the least complexity it handles and the confidence gate an
    answer must pass. The router picks the cheapest model able to do work of that complexity."""

    description: str = ""
    floor: ComplexityLabel = "simple"
    min_confidence: float = 0.0  # 0 means "use routing.default_min_confidence"
    allowed_task_classes: list[str] = Field(default_factory=list)
    note: str = ""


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


class CapabilityFloors(BaseModel):
    """Least capability (measured accuracy, or an assumed prior) a model needs per complexity."""

    simple: float = 0.0
    moderate: float = 0.40
    complex: float = 0.65

    def for_label(self, label: str) -> float:
        return float(getattr(self, label, self.simple))


class ComplexityConfig(BaseModel):
    """Tunables of the deterministic complexity scorer (see router.ComplexityScorer)."""

    task_class: dict[str, float] = Field(
        default_factory=lambda: {"simple": 0.20, "explain": 0.45, "moderate": 0.50, "complex": 0.80}
    )
    moderate_from: float = 0.40  # score at which the label becomes "moderate"
    complex_from: float = 0.70  # score at which the label becomes "complex"
    long_input_tokens: int = 800
    very_long_input_tokens: int = 2000
    many_items: int = 4
    very_many_items: int = 9
    large_schema_properties: int = 8

    @model_validator(mode="after")
    def _ordered(self) -> ComplexityConfig:
        if not 0.0 < self.moderate_from < self.complex_from <= 1.0:
            raise ValueError("complexity: need 0 < moderate_from < complex_from <= 1")
        return self


def _default_floors() -> dict[str, CapabilityFloors]:
    return {
        "lowest_cost": CapabilityFloors(simple=0.0, moderate=0.40, complex=0.65),
        "balanced": CapabilityFloors(simple=0.30, moderate=0.55, complex=0.75),
        "best_quality": CapabilityFloors(simple=0.30, moderate=0.55, complex=0.75),
    }


class RoutingConfig(BaseModel):
    """The `routing:` section of config/models.yaml."""

    preference: Preference = "balanced"
    max_escalations: int = 2  # more capable models tried after a low-confidence or invalid answer
    max_failovers: int = 2  # other models tried after provider errors
    default_min_confidence: float = 0.70  # gate for a tier that sets no min_confidence
    capability_floor: dict[str, CapabilityFloors] = Field(default_factory=_default_floors)
    complexity: ComplexityConfig = Field(default_factory=ComplexityConfig)
    local_tokens_per_second_prior: float = 60.0  # divided by params_b when no latency is measured
    local_startup_seconds_prior: float = 1.5
    hosted_seconds_prior: float = 2.0

    @model_validator(mode="after")
    def _complete(self) -> RoutingConfig:
        defaults = _default_floors()
        for name, floors in defaults.items():
            self.capability_floor.setdefault(name, floors)
        if self.max_escalations < 0 or self.max_failovers < 0:
            raise ValueError("routing: max_escalations and max_failovers cannot be negative")
        return self

    def floors(self, preference: str | None = None) -> CapabilityFloors:
        return self.capability_floor[preference or self.preference]


class ModelsConfig(BaseModel):
    price_table_version: str
    fx_inr_per_usd: float = 90.0
    default_hardware_profile: str = "ram_4gb"
    providers: dict[str, ProviderConfig]
    models: dict[str, ModelConfig]
    tiers: dict[str, TierConfig]
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    embeddings: EmbeddingsConfig = Field(default_factory=EmbeddingsConfig)
    budgets: Budgets = Field(default_factory=Budgets)
    egress: EgressConfig = Field(default_factory=EgressConfig)
    calibration: CalibrationConfig = Field(default_factory=CalibrationConfig)
    local_overrides: dict[str, Any] = Field(
        default_factory=dict, exclude=True
    )  # what the local file added
    local_path: str = Field("", exclude=True)

    @model_validator(mode="after")
    def _check_references(self) -> ModelsConfig:
        for key, m in self.models.items():
            m.key = key
            if m.provider not in self.providers:
                raise ValueError(f"model {key}: unknown provider {m.provider!r}")
        if not self.tiers:
            raise ValueError("at least one tier must be defined")
        return self

    @classmethod
    def load(
        cls, path: Path = MODELS_PATH, *, local_path: Path | None = None, use_local: bool = True
    ) -> ModelsConfig:
        """The catalogue, with `config/models.local.yaml` (admin changes made on this machine:
        enabled flags, the routing preference, custom models) merged over it when present."""
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise ConfigError(f"{path.name}: {exc}") from exc
        local = local_path if local_path is not None else LOCAL_MODELS_PATH
        overrides: dict[str, Any] = {}
        if use_local and local.exists():
            try:
                overrides = yaml.safe_load(local.read_text(encoding="utf-8")) or {}
            except (OSError, ValueError, yaml.YAMLError) as exc:
                raise ConfigError(f"{local.name}: {exc}") from exc
            if not isinstance(overrides, dict):
                raise ConfigError(f"{local.name}: expected a mapping at the top level")
            raw = deep_merge(raw, overrides)
        try:
            cfg = cls.model_validate(raw)
        except ValueError as exc:
            where = f"{path.name} + {local.name}" if overrides else path.name
            raise ConfigError(f"{where}: {exc}") from exc
        cfg.local_overrides = overrides
        cfg.local_path = str(local)
        return cfg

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

    def gate(self, tier: str) -> float:
        """The calibrated confidence an answer must reach on this tier before it is accepted."""
        t = self.tier(tier)
        return t.min_confidence if t.min_confidence > 0 else self.routing.default_min_confidence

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
