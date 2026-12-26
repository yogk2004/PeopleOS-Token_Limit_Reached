"""The model gateway: the one way the kernel talks to a model.

`complete()` does, in order: refuse in rules-only mode; filter the payload through the PII egress
(fail closed); resolve the tier's model chain for the current hardware profile; skip models that
are disabled, not allowed for the data classes, outside the production region allow-list or over
budget; call the first eligible model and fail over on any provider error; record one
`cost_ledger` row per attempt; and write the exact masked payload to `model_payload_log`.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import httpx
import psycopg
from psycopg.types.json import Jsonb

from peopleos.kernel.audit.chain import AuditEvent, append
from peopleos.kernel.clock import Clock, default_clock
from peopleos.kernel.crypto.envelope import Envelope
from peopleos.kernel.errors import BudgetExceeded, ConfigError, ModelUnavailable
from peopleos.kernel.logging import get_logger
from peopleos.kernel.models.calibration import Calibrator
from peopleos.kernel.models.config import (
    HardwareProfile,
    HardwareProfiles,
    ModelConfig,
    ModelsConfig,
    ProviderConfig,
    load_hardware_profiles,
    load_models_config,
)
from peopleos.kernel.models.cost import CostMeter, Priced
from peopleos.kernel.models.egress import EgressFilter, EgressResult, TokenVault
from peopleos.kernel.models.providers import (
    ChatMessage,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ProviderError,
    build_providers,
)
from peopleos.kernel.pdp.governance import Governance
from peopleos.settings import Settings, get_settings

log = get_logger(__name__)
RULES_ONLY_KEY = "models:rules_only"
DEFAULT_CLASSES = ("P0", "P1", "P2")


@dataclass
class Attempt:
    model_key: str
    provider: str
    outcome: str  # ok | error | skipped
    detail: str = ""
    latency_ms: int | None = None
    ledger_id: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model_key,
            "provider": self.provider,
            "outcome": self.outcome,
            "detail": self.detail[:200],
            "latency_ms": self.latency_ms,
        }


@dataclass
class GatewayCall:
    text: str
    parsed: dict[str, Any] | None
    model_key: str
    model_name: str
    served_model: str
    provider: str
    tier: str
    hosting_region: str
    hosting_location: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    cost_inr: float
    list_cost_inr: float
    payload_log_id: int | None
    egress: EgressResult
    attempts: list[Attempt] = field(default_factory=list)

    @property
    def failovers(self) -> int:
        return sum(1 for a in self.attempts if a.outcome != "ok")


def provider_env(settings: Settings) -> dict[str, str]:
    """Environment for the adapters: settings (from .env) win over the process environment."""
    env = dict(os.environ)
    for var, value in {
        "OLLAMA_BASE_URL": settings.ollama_base_url,
        "GROQ_API_KEY": settings.groq_api_key,
        "GEMINI_API_KEY": settings.gemini_api_key,
        "GEMINI_API_KEY_2": settings.gemini_api_key_2,
        "CUSTOM_LLM_BASE_URL": settings.custom_llm_base_url,
        "CUSTOM_LLM_API_KEY": settings.custom_llm_api_key,
    }.items():
        if value:
            env[var] = value
    return env


class ModelGateway:
    def __init__(
        self,
        config: ModelsConfig,
        profiles: HardwareProfiles,
        providers: dict[str, ModelProvider],
        settings: Settings,
        *,
        governance: Governance,
        hardware_profile: str | None = None,
        envelope: Envelope | None = None,
        clock: Clock | None = None,
        cost_meter: CostMeter | None = None,
        calibrator: Calibrator | None = None,
        egress: EgressFilter | None = None,
    ) -> None:
        self.config = config
        self.profiles = profiles
        self.providers = providers
        self.settings = settings
        self.governance = governance
        self.profile_key = hardware_profile or settings.hardware_profile or profiles.default
        self.profiles.get(self.profile_key)  # fail early on an unknown profile
        self.clock = clock or default_clock()
        self.cost = cost_meter or CostMeter(config, self.profile_key)
        self.calibrator = calibrator or Calibrator(
            config.calibration.bins, config.calibration.min_samples_per_model
        )
        vault = TokenVault(settings.secret_key, config.egress.vault_ttl, envelope)
        self.egress = egress or EgressFilter(config.egress, governance, vault)
        self._rules_only_cache: tuple[float, bool] | None = None
        self._cooldown: dict[
            str, float
        ] = {}  # provider -> monotonic time until which it is rate-limited

    @property
    def profile(self) -> HardwareProfile:
        return self.profiles.get(self.profile_key)

    # ---- rules-only switch ----------------------------------------------------------------------
    def rules_only(self, conn: psycopg.Connection[Any]) -> bool:
        if self.settings.models_rules_only:
            return True
        now = time.monotonic()
        if self._rules_only_cache and now - self._rules_only_cache[0] < 2.0:
            return self._rules_only_cache[1]
        row = conn.execute(
            "select value from org_config where key = %s", (RULES_ONLY_KEY,)
        ).fetchone()
        on = bool(row and isinstance(row["value"], dict) and row["value"].get("on"))
        self._rules_only_cache = (now, on)
        return on

    def set_rules_only(
        self, conn: psycopg.Connection[Any], on: bool, by: str, reason: str = ""
    ) -> None:
        conn.execute(
            """insert into org_config(key, value, updated_at) values (%s, %s, now())
               on conflict (key) do update set value = excluded.value, updated_at = now()""",
            (
                RULES_ONLY_KEY,
                Jsonb({"on": on, "by": by, "reason": reason, "at": self.clock.now().isoformat()}),
            ),
        )
        self._rules_only_cache = None
        append(
            conn,
            AuditEvent(
                actor_type="system" if by == "system" else "human",
                actor_id=by,
                action="models.rules_only",
                decision="INFO",
                output_summary={"on": on, "reason": reason},
            ),
        )

    # ---- resolution ---------------------------------------------------------------------------
    def chain(self, tier: str) -> list[ModelConfig]:
        return self.config.resolve_tier(tier, self.profile)

    def eligibility(
        self,
        model: ModelConfig,
        data_classes: Iterable[str] = DEFAULT_CLASSES,
        *,
        hosted_list_today: float | None = None,
    ) -> str | None:
        """None when the model may be used now; otherwise the reason it is skipped."""
        provider = self.config.provider_of(model)
        if not model.enabled:
            return "disabled in config/models.yaml"
        if model.provider not in self.providers:
            return f"provider {model.provider!r} is not configured"
        missing = sorted(set(data_classes) - set(model.allowed_data_classes))
        if missing:
            return f"data classes {missing} are not allowed for this model"
        if self.settings.is_production:
            allow = self.config.egress.region_allow_production
            if provider.hosting.region not in allow:
                return f"hosted in {provider.hosting.region}; production allows only {allow}"
            if not provider.hosting.production_ok:
                return "provider is not marked production_ok"
        budget = self.config.budgets.daily_hosted_budget_inr
        if not provider.is_local and hosted_list_today is not None and hosted_list_today >= budget:
            return f"daily hosted budget reached ({hosted_list_today:.2f} >= {budget:.2f} INR list)"
        remaining = self.rate_limited_for(model.provider)
        if remaining > 0:
            return f"rate-limited by the provider; cooling down for {remaining:.0f}s"
        return None

    def rate_limited_for(self, provider: str) -> float:
        """Seconds left in a provider's cooldown after an HTTP 429 (0 when it may be called)."""
        until = self._cooldown.get(provider)
        if until is None:
            return 0.0
        remaining = until - time.monotonic()
        if remaining <= 0:
            del self._cooldown[provider]
            return 0.0
        return remaining

    def _note_rate_limit(self, provider: str, exc: ProviderError) -> None:
        if exc.status == 429:
            wait = exc.retry_after or self.config.budgets.rate_limit_cooldown_seconds
            self._cooldown[provider] = time.monotonic() + max(1.0, float(wait))

    # ---- the call -----------------------------------------------------------------------------
    def complete(
        self,
        conn: psycopg.Connection[Any],
        *,
        tier: str,
        purpose: str,
        system_prompt: str,
        payload: Any,
        run_id: str = "",
        step_run_id: int | None = None,
        agent_id: str = "",
        data_classes: Iterable[str] = DEFAULT_CLASSES,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        budget_inr: float | None = None,
        task_class: str = "simple",
        subject_names: Iterable[str] = (),
        workflow_id: str = "",
    ) -> GatewayCall:
        if self.rules_only(conn):
            raise ModelUnavailable(
                "rules-only mode is on: no model is called (turn it off with `peopleos models rules-only off`)"
            )
        tier_cfg = self.config.tier(tier)
        if tier_cfg.allowed_task_classes and task_class not in tier_cfg.allowed_task_classes:
            raise ConfigError(
                f"tier {tier} serves task classes {tier_cfg.allowed_task_classes}, not {task_class!r}"
            )
        classes = set(data_classes)
        egress = self.egress.prepare(
            conn,
            run_id=run_id,
            payload=payload,
            allowed_data_classes=classes,
            subject_names=subject_names,
        )
        system = system_prompt.rstrip() + "\n\nReply with a single JSON object and nothing else."
        messages = [ChatMessage("system", system), ChatMessage("user", egress.text)]
        est_in = (len(system) + len(egress.text)) // 4 + 16
        hard_cap = self.config.budgets.per_call_max_tokens_hard_cap
        chain = self.chain(tier)
        spent = self.cost.run_total(conn, run_id) if run_id and budget_inr is not None else 0.0
        hosted_today = self.cost.hosted_list_cost_today(conn)
        if not workflow_id and run_id:
            workflow_id = self._workflow_of(conn, run_id)
        pack = workflow_id.split(".")[0] if workflow_id else ""
        attempts: list[Attempt] = []
        for model in chain:
            provider_cfg = self.config.provider_of(model)
            reason = self.eligibility(model, classes, hosted_list_today=hosted_today)
            if reason:
                attempts.append(Attempt(model.key, model.provider, "skipped", reason))
                continue
            out_tokens = min(max_tokens or model.max_tokens, hard_cap)
            if budget_inr is not None:
                est = self.cost.estimate_inr(model, tokens_in=est_in, tokens_out=out_tokens)
                if spent + est > budget_inr:
                    attempts.append(
                        Attempt(
                            model.key,
                            model.provider,
                            "skipped",
                            f"run budget: spent {spent:.4f} + estimate {est:.4f} > {budget_inr:.4f} INR",
                        )
                    )
                    continue
            provider = self.providers[model.provider]
            request = ModelRequest(
                messages,
                json_output=True,
                json_schema=json_schema,
                max_tokens=out_tokens,
                temperature=temperature,
            )
            is_retry = any(a.outcome == "error" for a in attempts)
            t0 = time.perf_counter()
            try:
                response = provider.chat(model, request)
            except ProviderError as exc:
                latency = int((time.perf_counter() - t0) * 1000)
                self._note_rate_limit(model.provider, exc)
                ledger_id = self.cost.record(
                    conn,
                    kind="llm",
                    provider=model.provider,
                    model=model.key,
                    tier=tier,
                    hosting_region=provider_cfg.hosting.region,
                    run_id=run_id,
                    step_run_id=step_run_id,
                    workflow_id=workflow_id,
                    pack=pack,
                    is_retry=is_retry,
                    latency_ms=latency,
                    status="error",
                    tag=str(exc),
                )
                attempts.append(
                    Attempt(model.key, model.provider, "error", str(exc), latency, ledger_id)
                )
                log.warning(
                    "model %s failed (%s); failing over",
                    model.key,
                    str(exc)[:160],
                    extra={"run_id": run_id},
                )
                continue
            priced = self.cost.price(
                model,
                tokens_in=response.tokens_in,
                tokens_out=response.tokens_out,
                compute_seconds=response.compute_seconds,
            )
            ledger_id = self.cost.record(
                conn,
                kind="llm",
                provider=model.provider,
                model=model.key,
                tier=tier,
                hosting_region=provider_cfg.hosting.region,
                tokens_in=response.tokens_in,
                tokens_out=response.tokens_out,
                priced=priced,
                compute_seconds=response.compute_seconds,
                run_id=run_id,
                step_run_id=step_run_id,
                workflow_id=workflow_id,
                pack=pack,
                is_retry=is_retry,
                latency_ms=response.latency_ms,
                status="ok",
                tag=purpose,
            )
            attempts.append(
                Attempt(
                    model.key,
                    model.provider,
                    "ok",
                    response.served_model,
                    response.latency_ms,
                    ledger_id,
                )
            )
            payload_log_id = self._log_payload(
                conn,
                egress,
                response,
                model,
                provider_cfg,
                tier=tier,
                purpose=purpose,
                run_id=run_id,
                step_run_id=step_run_id,
                agent_id=agent_id,
                priced=priced,
                attempts=attempts,
            )
            return GatewayCall(
                text=response.text,
                parsed=response.json(),
                model_key=model.key,
                model_name=model.name,
                served_model=response.served_model,
                provider=model.provider,
                tier=tier,
                hosting_region=provider_cfg.hosting.region,
                hosting_location=provider_cfg.hosting.location,
                tokens_in=response.tokens_in,
                tokens_out=response.tokens_out,
                latency_ms=response.latency_ms,
                cost_inr=priced.cost_inr,
                list_cost_inr=priced.list_cost_inr,
                payload_log_id=payload_log_id,
                egress=egress,
                attempts=attempts,
            )
        summary = "; ".join(f"{a.model_key}: {a.outcome} ({a.detail})" for a in attempts)
        if attempts and all(
            a.outcome == "skipped" and a.detail.startswith("run budget") for a in attempts
        ):
            raise BudgetExceeded(
                f"tier {tier}: every model would exceed the run budget of {budget_inr} INR ({summary})"
            )
        raise ModelUnavailable(f"tier {tier}: no model answered. {summary or 'empty chain'}")

    # ---- helpers ------------------------------------------------------------------------------
    @staticmethod
    def _workflow_of(conn: psycopg.Connection[Any], run_id: str) -> str:
        row = conn.execute(
            "select workflow_id from workflow_run where run_id = %s", (run_id,)
        ).fetchone()
        return str(row["workflow_id"]) if row else ""

    def _log_payload(
        self,
        conn: psycopg.Connection[Any],
        egress: EgressResult,
        response: ModelResponse,
        model: ModelConfig,
        provider_cfg: ProviderConfig,
        *,
        tier: str,
        purpose: str,
        run_id: str,
        step_run_id: int | None,
        agent_id: str,
        priced: Priced,
        attempts: list[Attempt],
    ) -> int:
        summary = {
            "served_model": response.served_model,
            "finish_reason": response.finish_reason,
            "reasoning_tokens": response.reasoning_tokens,
            "text": self.egress.mask_output(response.text)[:1000],
            "attempts": [a.as_dict() for a in attempts],
            "egress": egress.summary(),
        }
        row = conn.execute(
            """insert into model_payload_log(run_id, step_run_id, agent_id, tier, provider, model, hosting_region,
                                             hosting_location, purpose, fields_sent, fields_dropped, masked_payload,
                                             masked_entities, response_summary, tokens_in, tokens_out, cost_inr)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
            (
                run_id or None,
                step_run_id,
                agent_id or None,
                tier,
                model.provider,
                model.key,
                provider_cfg.hosting.region,
                provider_cfg.hosting.location,
                purpose,
                Jsonb(egress.fields_sent),
                Jsonb(egress.fields_dropped),
                egress.text
                if self.config.egress.log_masked_payloads
                else "[payload logging is off]",
                Jsonb(egress.masked_entities),
                json.dumps(summary, ensure_ascii=False),
                response.tokens_in,
                response.tokens_out,
                round(priced.cost_inr, 6),
            ),
        ).fetchone()
        assert row is not None
        return int(row["id"])

    def health(self) -> dict[str, dict[str, Any]]:
        return {name: p.health() for name, p in self.providers.items()}


def build_gateway(
    settings: Settings | None = None,
    governance: Governance | None = None,
    *,
    providers: dict[str, ModelProvider] | None = None,
    client: httpx.Client | None = None,
    envelope: Envelope | None = None,
    hardware_profile: str | None = None,
    config: ModelsConfig | None = None,
    profiles: HardwareProfiles | None = None,
) -> ModelGateway:
    settings = settings or get_settings()
    governance = governance or Governance.load()
    config = config or load_models_config()
    profiles = profiles or load_hardware_profiles()
    providers = providers or build_providers(config, env=provider_env(settings), client=client)
    return ModelGateway(
        config,
        profiles,
        providers,
        settings,
        governance=governance,
        envelope=envelope,
        hardware_profile=hardware_profile,
    )
