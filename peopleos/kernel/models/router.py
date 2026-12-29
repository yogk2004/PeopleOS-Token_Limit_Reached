"""Cost-aware routing: which model answers, in what order, and why.

Three parts, all deterministic (the same input always gives the same plan):

- `Capacity`: what this machine can run right now (free RAM, VRAM, installed local models),
  read from the latest `hardware_measurement` row or, failing that, measured live.
- `ComplexityScorer`: a 0..1 score and a label (simple / moderate / complex) from signals that
  need no personal data: task class, input length, how many items there are to compare, output
  schema size, conflict flags, policy-sensitive wording in the already-masked text, and whether
  an earlier attempt failed.
- `Router`: the candidate pool (models that can run here, have a key, are enabled, inside region
  and daily budget), each with an estimated cost and a capability figure (measured accuracy from
  `peopleos models eval` when it exists, otherwise an assumed prior from the model's size, marked
  as such), and the plan: cheapest capable model first; the gateway escalates to the next-cheapest
  *more capable* candidate only when an answer misses the tier's confidence gate, is not JSON or
  is a refusal. A bigger model is never used just because it is bigger.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import psycopg

from peopleos.kernel.logging import get_logger
from peopleos.kernel.models.config import (
    LABELS,
    HardwareProfile,
    ModelConfig,
    ModelsConfig,
    ProviderConfig,
)
from peopleos.kernel.models.cost import CostMeter
from peopleos.kernel.models.providers import ModelProvider
from peopleos.settings import Settings

log = get_logger(__name__)
DEFAULT_CLASSES: tuple[str, ...] = ("P0", "P1", "P2")
REFRESH_CHECK_SECONDS = 30.0
MIN_EVAL_N = 10  # an eval run with fewer answered examples does not count as a measurement
MEASURED = "measured"
ASSUMED = "assumed"

# Words that make a task policy-sensitive: a human is likelier to be needed, so start higher.
_SENSITIVE = re.compile(
    r"\b(harass\w*|posh|complain\w*|grievance|whistle\w*|discriminat\w*|disciplin\w*|terminat\w*|"
    r"legal|lawsuit|court|appeal|dispute\w*|exception|override|waive\w*|misconduct|fraud\w*|"
    r"medical|health|pregnan\w*|disabilit\w*|salary|compensation|settlement)\b",
    re.IGNORECASE,
)
_CONFLICT_KEYS = re.compile(r"conflict|mismatch|discrepan|disput|exception|override|flag", re.I)
_REFUSAL = re.compile(
    r"\b(i cannot|i can't|i am unable|i'm unable|unable to (help|assist|comply)|cannot (help|assist|comply)|"
    r"not able to help|as an ai)\b",
    re.IGNORECASE,
)
_SIZE_PRIOR: tuple[tuple[float, float], ...] = (
    (2, 0.45),
    (4, 0.52),
    (8, 0.60),
    (15, 0.68),
    (30, 0.74),
    (80, 0.80),
    (float("inf"), 0.84),
)


def looks_like_refusal(text: str) -> bool:
    return bool(_REFUSAL.search(text or ""))


# ------------------------------------------------------------------------------------ capacity
@dataclass(frozen=True)
class Capacity:
    """What this machine can run: the facts the pool is built from."""

    ram_total_gb: float | None = None
    ram_available_gb: float | None = None
    vram_total_gb: float | None = None
    installed: frozenset[str] = frozenset()  # local model names Ollama reports
    ollama_ok: bool = False
    source: str = "unknown"  # "measurement #id at <time>" | "live" | "injected"
    measured_at: str = ""
    measurement_id: int | None = None

    @classmethod
    def from_measurement(cls, row: Mapping[str, Any]) -> Capacity:
        details = row.get("details") or {}
        installed = row.get("models_installed") or []
        ts: Any = row.get("ts")
        when = ts.isoformat(timespec="minutes") if hasattr(ts, "isoformat") else str(ts or "")
        return cls(
            ram_total_gb=_float(row.get("ram_total_gb")),
            ram_available_gb=_float(row.get("ram_available_gb")),
            vram_total_gb=_float(row.get("vram_total_gb")),
            installed=frozenset(str(n) for n in installed),
            ollama_ok=bool(details.get("ollama_ok", bool(installed))),
            source=f"hardware check #{row.get('id')} at {when}",
            measured_at=when,
            measurement_id=int(row["id"]) if row.get("id") is not None else None,
        )

    @classmethod
    def latest(cls, conn: psycopg.Connection[Any]) -> Capacity | None:
        row = conn.execute(
            """select id, ts, ram_total_gb, ram_available_gb, vram_total_gb, models_installed, details
                 from hardware_measurement order by id desc limit 1"""
        ).fetchone()
        return cls.from_measurement(row) if row else None

    @classmethod
    def live(cls, local_provider: ModelProvider | None) -> Capacity:
        """A fresh look at RAM, VRAM and Ollama; used when nothing has been measured yet."""
        from peopleos.kernel.hardware import gpu_info, ram_info

        ram = ram_info()
        ram_total = ram["total_gb"] if ram else None
        ram_avail = ram["available_gb"] if ram else None
        gpu = gpu_info()
        vram = float(gpu["vram_total_gb"]) if gpu else None
        installed: set[str] = set()
        ok = False
        if local_provider is not None:
            try:
                health = local_provider.health()
                ok = bool(health.get("ok"))
                installed = {str(m) for m in health.get("models", []) if m}
            except Exception as exc:  # noqa: BLE001 - a down Ollama is a fact, not a failure
                log.info("local provider not reachable while measuring capacity: %s", exc)
        return cls(ram_total, ram_avail, vram, frozenset(installed), ok, source="live")

    def fits(self, model: ModelConfig, local: bool) -> tuple[bool, str]:
        """Can this model run here? Hosted models always can; local ones need Ollama, the weights
        and enough free RAM (or VRAM). The text is the reason shown to people."""
        if not local:
            return True, "hosted"
        if not self.ollama_ok and not self.installed:
            return False, "Ollama is not reachable (start it or set OLLAMA_BASE_URL)"
        if model.name not in self.installed:
            size = (
                f" (about {model.approx_download_gb:g} GB download)"
                if model.approx_download_gb
                else ""
            )
            return False, f"not installed{size}: `peopleos hardware pull`"
        need = model.ram_needed_gb
        if need is None:
            return True, "RAM need unknown; assumed to fit"
        if self.vram_total_gb and self.vram_total_gb >= need:
            return True, f"fits in {self.vram_total_gb:g} GB VRAM"
        if self.ram_available_gb is None:
            return True, "RAM not measured; assumed to fit"
        if self.ram_available_gb >= need:
            return True, f"needs about {need:g} GB of RAM, {self.ram_available_gb:g} GB free"
        return False, f"needs about {need:g} GB of RAM, {self.ram_available_gb:g} GB free"

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "measured_at": self.measured_at,
            "ram_total_gb": self.ram_total_gb,
            "ram_available_gb": self.ram_available_gb,
            "vram_total_gb": self.vram_total_gb,
            "installed": sorted(self.installed),
            "ollama_ok": self.ollama_ok,
        }


def _float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------------------------- quality
@dataclass(frozen=True)
class Quality:
    value: float
    source: str  # measured | assumed
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {"value": round(self.value, 3), "source": self.source, "detail": self.detail}


def size_prior(params_b: float | None) -> float | None:
    if params_b is None:
        return None
    for limit, value in _SIZE_PRIOR:
        if params_b <= limit:
            return value
    return _SIZE_PRIOR[-1][1]


def load_measured_quality(conn: psycopg.Connection[Any]) -> dict[str, Quality]:
    """Latest eval accuracy per model and task, averaged per model. A run that answered fewer
    than MIN_EVAL_N examples (rate limits, outages) is too thin to count as measured."""
    rows = conn.execute(
        """select distinct on (model_key, task) model_key, task, accuracy, ts
             from eval_run where accuracy is not null and n >= %s
            order by model_key, task, ts desc""",
        (MIN_EVAL_N,),
    ).fetchall()
    per_model: dict[str, list[tuple[str, float, Any]]] = {}
    for r in rows:
        per_model.setdefault(str(r["model_key"]), []).append(
            (str(r["task"]), float(r["accuracy"]), r["ts"])
        )
    out: dict[str, Quality] = {}
    for key, tasks in per_model.items():
        mean = sum(a for _t, a, _ts in tasks) / len(tasks)
        parts = ", ".join(f"{t} {a:.2f}" for t, a, _ts in sorted(tasks))
        latest = max(ts for _t, _a, ts in tasks)
        when = latest.date().isoformat() if hasattr(latest, "date") else str(latest)
        out[key] = Quality(
            round(mean, 4),
            MEASURED,
            f"mean accuracy of {len(tasks)} eval task(s): {parts} (last run {when})",
        )
    return out


def load_measured_latency(conn: psycopg.Connection[Any]) -> dict[str, float]:
    """Median seconds per successful call over the last 30 days, per model key."""
    rows = conn.execute(
        """select model, percentile_cont(0.5) within group (order by latency_ms) as median_ms
             from cost_ledger
            where kind = 'llm' and status = 'ok' and latency_ms is not null
              and ts > now() - interval '30 days'
            group by model"""
    ).fetchall()
    return {str(r["model"]): float(r["median_ms"]) / 1000.0 for r in rows if r["median_ms"]}


# ---------------------------------------------------------------------------------- complexity
@dataclass
class ComplexityResult:
    score: float
    label: str
    reasons: list[str]
    task_class: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "label": self.label,
            "task_class": self.task_class,
            "reasons": self.reasons,
        }


class ComplexityScorer:
    """Deterministic: the same inputs always give the same score, label and reasons."""

    def __init__(self, config: ModelsConfig) -> None:
        self.cfg = config.routing.complexity

    def score(
        self,
        *,
        task_class: str = "simple",
        tier_floor: str = "simple",
        text: str = "",
        payload: Any = None,
        json_schema: Mapping[str, Any] | None = None,
        est_tokens_in: int | None = None,
        prior_failures: int = 0,
    ) -> ComplexityResult:
        cfg = self.cfg
        reasons: list[str] = []
        base = cfg.task_class.get(task_class, cfg.task_class.get("simple", 0.2))
        score = base
        reasons.append(f"task class {task_class} starts at {base:.2f}")
        tokens = est_tokens_in if est_tokens_in is not None else len(text) // 4
        if tokens >= cfg.very_long_input_tokens:
            score += 0.2
            reasons.append(f"very long input (about {tokens} tokens) +0.20")
        elif tokens >= cfg.long_input_tokens:
            score += 0.1
            reasons.append(f"long input (about {tokens} tokens) +0.10")
        items = _largest_list(payload)
        if items >= cfg.very_many_items:
            score += 0.2
            reasons.append(f"{items} items to compare +0.20")
        elif items >= cfg.many_items:
            score += 0.1
            reasons.append(f"{items} items to compare +0.10")
        props = _schema_properties(json_schema)
        if props >= cfg.large_schema_properties:
            score += 0.1
            reasons.append(f"output schema with {props} fields +0.10")
        flags = _conflict_flags(payload)
        if flags:
            score += 0.15
            reasons.append(f"conflict flags set ({', '.join(flags[:3])}) +0.15")
        words = sorted({m.group(0).lower() for m in _SENSITIVE.finditer(text or "")})
        if words:
            score += 0.15
            reasons.append(f"policy-sensitive wording ({', '.join(words[:3])}) +0.15")
        if prior_failures > 0:
            bump = 0.15 * min(prior_failures, 2)
            score += bump
            reasons.append(f"{prior_failures} earlier failed attempt(s) +{bump:.2f}")
        floor_min = {"moderate": cfg.moderate_from, "complex": cfg.complex_from}.get(tier_floor)
        if floor_min is not None and score < floor_min:
            score = floor_min
            reasons.append(f"tier handles at least {tier_floor} work: raised to {floor_min:.2f}")
        score = round(min(max(score, 0.0), 1.0), 3)
        label = (
            "complex"
            if score >= cfg.complex_from
            else "moderate"
            if score >= cfg.moderate_from
            else "simple"
        )
        return ComplexityResult(score, label, reasons, task_class)


def _largest_list(payload: Any, depth: int = 0) -> int:
    if depth > 2:
        return 0
    best = 0
    if isinstance(payload, list):
        best = len(payload)
        for item in payload[:20]:
            best = max(best, _largest_list(item, depth + 1))
    elif isinstance(payload, dict):
        for value in payload.values():
            best = max(best, _largest_list(value, depth + 1))
    return best


def _schema_properties(schema: Mapping[str, Any] | None) -> int:
    if not schema:
        return 0
    props = schema.get("properties") or {}
    n = len(props)
    for value in props.values():
        if isinstance(value, dict) and value.get("type") in ("object", "array"):
            n += 1
    return n


def _conflict_flags(payload: Any) -> list[str]:
    flags: list[str] = []
    if not isinstance(payload, dict):
        return flags
    for key, value in payload.items():
        k = str(key)
        if k == "all_checks_passed" and value is False:
            flags.append("all_checks_passed=false")
        elif k in ("missing", "issues", "conflicts", "discrepancies") and value:
            flags.append(f"{k} present")
        elif _CONFLICT_KEYS.search(k) and value not in (None, False, 0, "", [], {}):
            flags.append(k)
    return flags


# ----------------------------------------------------------------------------------- candidates
@dataclass
class Candidate:
    model: ModelConfig
    provider: ProviderConfig
    local: bool
    est_cost_inr: float
    est_seconds: float
    quality: Quality
    fit_note: str = ""
    excluded: str | None = None  # pool-level: cannot run here, no key, disabled, region, budget
    skipped: str | None = None  # plan-level: below the capability floor for this call

    @property
    def key(self) -> str:
        return self.model.key

    @property
    def eligible(self) -> bool:
        return self.excluded is None and self.skipped is None

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model.key,
            "name": self.model.name,
            "provider": self.model.provider,
            "local": self.local,
            "region": self.provider.hosting.region,
            "est_cost_inr": round(self.est_cost_inr, 6),
            "est_seconds": round(self.est_seconds, 2),
            "capability": self.quality.as_dict(),
            "fit": self.fit_note,
            "excluded": self.excluded,
            "skipped": self.skipped,
        }


@dataclass
class Plan:
    """The order the gateway will try models in for one call, with everything it left out."""

    complexity: ComplexityResult
    preference: str
    capability_floor: float
    gate: float
    candidates: list[Candidate]  # every configured model, cost order, with reasons
    order: list[Candidate] = field(default_factory=list)  # the ones that may be called, in order
    capacity: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "complexity": self.complexity.as_dict(),
            "preference": self.preference,
            "capability_floor": self.capability_floor,
            "gate": self.gate,
            "order": [c.key for c in self.order],
            "candidates": [c.as_dict() for c in self.candidates],
            "capacity": self.capacity,
        }


class Router:
    def __init__(
        self,
        config: ModelsConfig,
        providers: Mapping[str, ModelProvider],
        settings: Settings | Callable[[], Settings],
        cost: CostMeter,
        *,
        profile: HardwareProfile | None = None,
    ) -> None:
        self.config = config
        self.providers = providers
        self._settings = settings
        self.cost = cost
        self.profile = profile
        self.scorer = ComplexityScorer(config)
        self.capacity: Capacity = Capacity()
        self.measured_quality: dict[str, Quality] = {}
        self.measured_latency: dict[str, float] = {}
        self.refreshed_at: float | None = None
        self._last_check: float = 0.0
        self._pinned: bool = False  # an injected capacity is never replaced by a measurement

    @property
    def settings(self) -> Settings:
        return self._settings() if callable(self._settings) else self._settings

    # ---- refresh --------------------------------------------------------------------------------
    def refresh(
        self, conn: psycopg.Connection[Any] | None = None, *, capacity: Capacity | None = None
    ) -> Capacity:
        """Recompute the pool's inputs: capacity from an injected value, the latest hardware
        measurement, or a live look; measured quality and latency when a connection is given."""
        if capacity is not None:
            self.capacity = capacity
            self._pinned = capacity.source == "injected"
        elif not self._pinned:
            latest = Capacity.latest(conn) if conn is not None else None
            self.capacity = latest or Capacity.live(self._local_provider())
        if conn is not None:
            try:
                self.measured_quality = load_measured_quality(conn)
                self.measured_latency = load_measured_latency(conn)
            except (
                psycopg.Error
            ) as exc:  # a missing table on an old database must not block routing
                log.warning("could not load measured quality: %s", exc)
        self.refreshed_at = time.monotonic()
        self._last_check = time.monotonic()
        log.info(
            "model pool refreshed: capacity from %s; %d local model(s) installed; %d measured",
            self.capacity.source,
            len(self.capacity.installed),
            len(self.measured_quality),
            extra={"run_id": ""},
        )
        return self.capacity

    @property
    def pinned(self) -> bool:
        """True when an injected capacity is in force (tests, dry runs): no live re-measuring."""
        return self._pinned

    def maybe_refresh(self, conn: psycopg.Connection[Any]) -> bool:
        """Pick up a newer hardware check without a restart (at most one small query per 30 s)."""
        now = time.monotonic()
        if self._pinned or now - self._last_check < REFRESH_CHECK_SECONDS:
            return False
        self._last_check = now
        row = conn.execute("select max(id) as id from hardware_measurement").fetchone()
        latest = int(row["id"]) if row and row["id"] is not None else None
        if latest is not None and latest != self.capacity.measurement_id:
            self.refresh(conn)
            return True
        return False

    def _local_provider(self) -> ModelProvider | None:
        for name, pcfg in self.config.providers.items():
            if pcfg.is_local and name in self.providers:
                return self.providers[name]
        return None

    # ---- figures per model ------------------------------------------------------------------------
    def quality_of(self, model: ModelConfig) -> Quality:
        measured = self.measured_quality.get(model.key)
        if measured:
            return measured
        if self.profile and model.key == self.profile.local_t1:
            values = [v for v in self.profile.eval_accuracy.values() if v is not None]
            if values:
                parts = ", ".join(
                    f"{k} {v:.2f}" for k, v in self.profile.eval_accuracy.items() if v is not None
                )
                return Quality(
                    round(sum(values) / len(values), 4),
                    MEASURED,
                    f"eval accuracy in config/hardware_profiles.yaml: {parts}",
                )
        if model.quality_prior is not None:
            return Quality(model.quality_prior, ASSUMED, "quality_prior in config/models.yaml")
        prior = size_prior(model.params_b)
        if prior is not None:
            return Quality(prior, ASSUMED, f"prior for a {model.params_b:g}B-parameter model")
        return Quality(0.7, ASSUMED, "no size or prior given")

    def estimate(
        self, model: ModelConfig, *, tokens_in: int, tokens_out: int
    ) -> tuple[float, float]:
        """(estimated INR, estimated seconds) for one call to this model."""
        r = self.config.routing
        local = self.config.is_local(model)
        measured = self.measured_latency.get(model.key)
        if local:
            if measured:
                seconds = measured
            else:
                tps = max(2.0, r.local_tokens_per_second_prior / max(model.params_b or 1.0, 0.5))
                seconds = r.local_startup_seconds_prior + tokens_out / tps
            return seconds * model.compute_inr_per_second, seconds
        cost = self.cost.estimate_inr(model, tokens_in=tokens_in, tokens_out=tokens_out)
        return cost, measured or r.hosted_seconds_prior

    def exclusion(
        self,
        model: ModelConfig,
        *,
        hosted_list_today: float | None = None,
    ) -> tuple[str | None, str]:
        """Pool-level reason a model is out (None when it is in) and the fit note."""
        provider_cfg = self.config.provider_of(model)
        local = provider_cfg.is_local
        if not model.enabled:
            return "disabled in config/models.yaml", ""
        provider = self.providers.get(model.provider)
        if provider is None:
            return f"provider {model.provider!r} is not configured", ""
        ok, note = self.capacity.fits(model, local)
        if not ok:
            return note, note
        if not local:
            keys_fn = getattr(provider, "api_keys", None)
            if provider_cfg.api_key_env and callable(keys_fn) and not keys_fn():
                return f"no API key: set {provider_cfg.api_key_env} in .env", note
            base_fn = getattr(provider, "base_url", None)
            if provider_cfg.base_url_env and not provider_cfg.base_url and not base_fn:
                return f"no base URL: set {provider_cfg.base_url_env} in .env", note
        if self.settings.is_production:
            allow = self.config.egress.region_allow_production
            if provider_cfg.hosting.region not in allow:
                return (
                    f"hosted in {provider_cfg.hosting.region}; production allows only {allow}",
                    note,
                )
            if not provider_cfg.hosting.production_ok:
                return "provider is not marked production_ok", note
        budget = self.config.budgets.daily_hosted_budget_inr
        if not local and hosted_list_today is not None and hosted_list_today >= budget:
            return (
                f"daily hosted budget reached ({hosted_list_today:.2f} >= {budget:.2f} INR list)",
                note,
            )
        return None, note

    # ---- pool and plan ----------------------------------------------------------------------------
    def pool(
        self,
        *,
        tokens_in: int = 200,
        tokens_out: int = 600,
        hosted_list_today: float | None = None,
        preference: str | None = None,
    ) -> list[Candidate]:
        """Every configured model with its estimate, capability and (if any) exclusion reason,
        ordered the way the plan will walk them."""
        out: list[Candidate] = []
        for model in self.config.models.values():
            provider_cfg = self.config.provider_of(model)
            cost, seconds = self.estimate(model, tokens_in=tokens_in, tokens_out=tokens_out)
            excluded, note = self.exclusion(model, hosted_list_today=hosted_list_today)
            out.append(
                Candidate(
                    model=model,
                    provider=provider_cfg,
                    local=provider_cfg.is_local,
                    est_cost_inr=cost,
                    est_seconds=seconds,
                    quality=self.quality_of(model),
                    fit_note=note,
                    excluded=excluded,
                )
            )
        pref = preference or self.config.routing.preference
        if pref == "best_quality":
            out.sort(key=lambda c: (-c.quality.value, c.est_cost_inr, c.key))
        else:
            out.sort(key=lambda c: (c.est_cost_inr, -c.quality.value, c.key))
        return out

    def plan(
        self,
        *,
        tier: str,
        task_class: str = "simple",
        text: str = "",
        payload: Any = None,
        json_schema: Mapping[str, Any] | None = None,
        tokens_in: int = 200,
        tokens_out: int = 600,
        prior_failures: int = 0,
        hosted_list_today: float | None = None,
        preference: str | None = None,
        only_models: Iterable[str] | None = None,
    ) -> Plan:
        tier_cfg = self.config.tier(tier)
        pref = preference or self.config.routing.preference
        if pref not in self.config.routing.capability_floor:
            raise ValueError(f"unknown routing preference {pref!r}")
        complexity = self.scorer.score(
            task_class=task_class,
            tier_floor=tier_cfg.floor,
            text=text,
            payload=payload,
            json_schema=json_schema,
            est_tokens_in=tokens_in,
            prior_failures=prior_failures,
        )
        floor = self.config.routing.floors(pref).for_label(complexity.label)
        candidates = self.pool(
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            hosted_list_today=hosted_list_today,
            preference=pref,
        )
        only = set(only_models or ())
        order: list[Candidate] = []
        for c in candidates:
            if only:
                if c.key not in only:
                    c.skipped = "not the model asked for"
                elif c.excluded is None:
                    order.append(c)
                continue
            if c.excluded is not None:
                continue
            if c.quality.value < floor:
                c.skipped = (
                    f"capability {c.quality.value:.2f} ({c.quality.source}) is below the "
                    f"{floor:.2f} needed for {complexity.label} work under the {pref} preference"
                )
                continue
            order.append(c)
        return Plan(
            complexity=complexity,
            preference=pref,
            capability_floor=floor,
            gate=self.config.gate(tier),
            candidates=candidates,
            order=order,
            capacity=self.capacity.as_dict(),
        )

    def explain_text(self, plan: Plan) -> str:
        """A few plain lines a person can read; used by the CLI dry run and the logs."""
        c = plan.complexity
        lines = [
            f"complexity {c.score:.2f} -> {c.label} ({'; '.join(c.reasons)})",
            f"preference {plan.preference}: capability floor {plan.capability_floor:.2f}, confidence gate {plan.gate:.2f}",
            f"capacity: {plan.capacity.get('source')}; free RAM {plan.capacity.get('ram_available_gb')} GB; "
            f"installed {', '.join(plan.capacity.get('installed') or []) or 'none'}",
        ]
        for i, cand in enumerate(plan.order, 1):
            why = "cheapest capable" if i == 1 else "next-cheapest more capable (escalation)"
            lines.append(
                f"{i}. {cand.key}: about {cand.est_cost_inr:.4f} INR, capability "
                f"{cand.quality.value:.2f} ({cand.quality.source}) - {why}"
            )
        left = [cand for cand in plan.candidates if not cand.eligible]
        for cand in left:
            lines.append(f"   out: {cand.key}: {cand.excluded or cand.skipped}")
        return "\n".join(lines)


def payload_text(payload: Any) -> str:
    """The text the scorer reads when it is given a payload rather than the masked text."""
    if isinstance(payload, str):
        return payload
    try:
        return json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(payload)


__all__ = [
    "ASSUMED",
    "DEFAULT_CLASSES",
    "LABELS",
    "MEASURED",
    "Candidate",
    "Capacity",
    "ComplexityResult",
    "ComplexityScorer",
    "Plan",
    "Quality",
    "Router",
    "load_measured_latency",
    "load_measured_quality",
    "looks_like_refusal",
    "payload_text",
    "size_prior",
]
