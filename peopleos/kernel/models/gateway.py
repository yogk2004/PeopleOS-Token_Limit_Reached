"""The model gateway: the one way the kernel talks to a model.

`complete()` does, in order: refuse in rules-only mode; filter the payload through the PII egress
(fail closed); ask the router for a plan (complexity score, candidate pool built from the latest
hardware measurement, cheapest capable model first); call the candidates in that order, failing
over on provider errors and escalating to the next-cheapest more capable model only when an
answer misses the tier's confidence gate, is not JSON or is a refusal; stop at the escalation and
failover limits or when the run or daily budget is reached, so the caller routes the step to a
named human; record one `cost_ledger` row per attempt; and write the exact masked payload plus
the routing decision to `model_payload_log` for every model that saw it.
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
    clear_config_caches,
    load_hardware_profiles,
    load_models_config,
)
from peopleos.kernel.models.cost import CostMeter, Priced
from peopleos.kernel.models.egress import EgressFilter, EgressResult, TokenVault
from peopleos.kernel.models.providers import (
    PROVIDER_TYPES,
    ChatMessage,
    HttpProvider,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ProviderError,
    build_providers,
)
from peopleos.kernel.models.router import (
    DEFAULT_CLASSES,
    REFRESH_CHECK_SECONDS,
    Candidate,
    Capacity,
    Plan,
    Router,
    looks_like_refusal,
)
from peopleos.kernel.pdp.governance import Governance
from peopleos.settings import Settings, get_settings

log = get_logger(__name__)
RULES_ONLY_KEY = "models:rules_only"


@dataclass
class Attempt:
    model_key: str
    provider: str
    outcome: str  # ok | low_confidence | invalid | refusal | error | skipped
    detail: str = ""
    latency_ms: int | None = None
    ledger_id: int | None = None
    confidence: float | None = None
    cost_inr: float = 0.0
    reason: str = ""  # why this model was tried: cheapest capable, escalation, failover

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model_key,
            "provider": self.provider,
            "outcome": self.outcome,
            "detail": self.detail[:200],
            "latency_ms": self.latency_ms,
            "confidence": self.confidence,
            "cost_inr": round(self.cost_inr, 6),
            "reason": self.reason,
        }


@dataclass
class _Answer:
    candidate: Candidate
    response: ModelResponse
    parsed: dict[str, Any] | None
    confidence: float
    calibrated: bool
    priced: Priced
    attempt: Attempt
    payload_log_id: int | None = None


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
    cost_inr: float  # everything this call cost, escalation attempts included
    list_cost_inr: float
    payload_log_id: int | None
    egress: EgressResult
    attempts: list[Attempt] = field(default_factory=list)
    confidence: float = 0.0  # calibrated confidence of the answer returned
    calibrated: bool = False
    gate: float = 0.0
    gate_met: bool = False
    chosen_cost_inr: float = 0.0
    escalations: int = 0
    routing: dict[str, Any] = field(default_factory=dict)

    @property
    def failovers(self) -> int:
        return sum(1 for a in self.attempts if a.outcome == "error")


def provider_env(settings: Settings) -> dict[str, str]:
    """Environment for the adapters: settings (from .env) win over the process environment, and
    any `*_API_KEY` / `*_BASE_URL` line in `.env` is read fresh so a key set by the Models page or
    `peopleos models key set` counts without a restart (custom providers have no settings field)."""
    from peopleos.kernel.models.keys import KEY_SUFFIXES, read_env_file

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
    for var, value in read_env_file().items():
        if var.endswith(KEY_SUFFIXES) and value:
            env[var] = value
    return env


def _same_env(provider: HttpProvider, env: dict[str, str], pcfg: ProviderConfig) -> bool:
    names = (pcfg.api_key_env, pcfg.api_key_env_fallback, pcfg.base_url_env)
    return all(not n or provider.env.get(n, "") == env.get(n, "") for n in names)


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
        capacity: Capacity | None = None,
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
        self.router = Router(
            config, providers, lambda: self.settings, self.cost, profile=self.profile
        )
        self.router.refresh(capacity=capacity)  # live look now; build_kernel re-reads from the DB
        self._config_stamp = self._stamp()
        self._last_stamp_check = time.monotonic()
        self._rules_only_cache: tuple[float, bool] | None = None
        self._cooldown: dict[
            str, float
        ] = {}  # provider -> monotonic time until which it is rate-limited

    @property
    def profile(self) -> HardwareProfile:
        return self.profiles.get(self.profile_key)

    # ---- pool -------------------------------------------------------------------------------------
    def refresh_pool(
        self, conn: psycopg.Connection[Any] | None = None, *, capacity: Capacity | None = None
    ) -> Capacity:
        """Rebuild the candidate pool from the latest hardware measurement (or an injected one)
        and reload measured quality and latency. Called at API and worker start, after every
        hardware check (picked up within 30 s), and by tests."""
        return self.router.refresh(conn, capacity=capacity)

    # ---- live configuration -------------------------------------------------------------------
    @staticmethod
    def _stamp() -> tuple[float, float]:
        """Modification times of the local override file and `.env`: a change means a reload."""
        from peopleos.kernel.models.keys import env_path
        from peopleos.kernel.models.local_config import local_path

        def mtime(path: Any) -> float:
            try:
                return float(path.stat().st_mtime)
            except OSError:
                return 0.0

        return (mtime(local_path()), mtime(env_path()))

    def reload(
        self,
        conn: psycopg.Connection[Any] | None = None,
        *,
        config: ModelsConfig | None = None,
    ) -> None:
        """Re-read the catalogue with the local override and `.env`, rebuild only the adapters
        whose configuration or key changed (the rest, test fakes included, stay), and refresh the
        pool. The API calls this after apply or a key change; every process also calls it within
        30 s of either file changing, so nothing needs a restart."""
        clear_config_caches()
        config = config or load_models_config()
        env = provider_env(self.settings)
        providers: dict[str, ModelProvider] = {}
        rebuilt: list[str] = []
        for name, pcfg in config.providers.items():
            old = self.providers.get(name)
            if old is not None and not isinstance(old, HttpProvider) and old.config == pcfg:
                providers[name] = old  # a scripted fake or an injected adapter stays as it is
            elif isinstance(old, HttpProvider) and old.config == pcfg and _same_env(old, env, pcfg):
                providers[name] = old
            else:
                client = old.client if isinstance(old, HttpProvider) else None
                providers[name] = PROVIDER_TYPES[pcfg.type](name, pcfg, client=client, env=env)
                rebuilt.append(name)
        pinned = self.router.capacity if self.router.pinned else None
        self.providers = providers
        self.config = config
        self.cost.config = config
        self.router = Router(
            config, providers, lambda: self.settings, self.cost, profile=self.profile
        )
        self.router.refresh(conn, capacity=pinned)
        self._config_stamp = self._stamp()
        self._last_stamp_check = time.monotonic()
        log.info(
            "model gateway reloaded: %d model(s), preference %s, adapters rebuilt: %s",
            len(config.models),
            config.routing.preference,
            ", ".join(rebuilt) or "none",
            extra={"run_id": ""},
        )

    def maybe_reload(self, conn: psycopg.Connection[Any] | None = None) -> bool:
        """Reload when `config/models.local.yaml` or `.env` changed (checked at most every 30 s)."""
        now = time.monotonic()
        if now - self._last_stamp_check < REFRESH_CHECK_SECONDS:
            return False
        self._last_stamp_check = now
        if self._stamp() != self._config_stamp:
            self.reload(conn)
            return True
        return False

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
    def eligibility(
        self,
        model: ModelConfig,
        data_classes: Iterable[str] = DEFAULT_CLASSES,
        *,
        hosted_list_today: float | None = None,
    ) -> str | None:
        """None when the model may be used now; otherwise the reason it is left out."""
        excluded, _note = self.router.exclusion(model, hosted_list_today=hosted_list_today)
        if excluded:
            return excluded
        return self._call_time_skip(model, set(data_classes))

    def _call_time_skip(self, model: ModelConfig, classes: set[str]) -> str | None:
        missing = sorted(classes - set(model.allowed_data_classes))
        if missing:
            return f"data classes {missing} are not allowed for this model"
        remaining = self.rate_limited_for(model.provider)
        if remaining > 0:
            return f"rate-limited by the provider; cooling down for {remaining:.0f}s"
        return None

    def plan(
        self,
        *,
        tier: str,
        task_class: str = "simple",
        text: str = "",
        payload: Any = None,
        json_schema: dict[str, Any] | None = None,
        tokens_in: int = 200,
        tokens_out: int | None = None,
        prior_failures: int = 0,
        hosted_list_today: float | None = None,
        preference: str | None = None,
        only_models: Iterable[str] | None = None,
    ) -> Plan:
        """A dry run of the routing decision: no model is called, nothing is written."""
        tier_cfg = self.config.tier(tier)
        if tier_cfg.allowed_task_classes and task_class not in tier_cfg.allowed_task_classes:
            raise ConfigError(
                f"tier {tier} serves task classes {tier_cfg.allowed_task_classes}, not {task_class!r}"
            )
        return self.router.plan(
            tier=tier,
            task_class=task_class,
            text=text,
            payload=payload,
            json_schema=json_schema,
            tokens_in=tokens_in,
            tokens_out=tokens_out or self.config.budgets.per_call_max_tokens_hard_cap // 2,
            prior_failures=prior_failures,
            hosted_list_today=hosted_list_today,
            preference=preference,
            only_models=only_models,
        )

    def route_preview(self, tier: str, task_class: str | None = None) -> list[str]:
        """Model keys in the order the router would try them for a typical call on this tier."""
        tier_cfg = self.config.tier(tier)
        tc = task_class or (
            tier_cfg.allowed_task_classes[0] if tier_cfg.allowed_task_classes else "simple"
        )
        return [c.key for c in self.plan(tier=tier, task_class=tc).order]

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
        calibration_task: str = "",
        prior_failures: int = 0,
        preference: str | None = None,
        only_models: Iterable[str] | None = None,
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
        self.maybe_reload(conn)
        self.router.maybe_refresh(conn)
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
        est_out = min(max_tokens or hard_cap // 2, hard_cap)
        spent = self.cost.run_total(conn, run_id) if run_id and budget_inr is not None else 0.0
        hosted_today = self.cost.hosted_list_cost_today(conn)
        if not workflow_id and run_id:
            workflow_id = self._workflow_of(conn, run_id)
        pack = workflow_id.split(".")[0] if workflow_id else ""
        plan = self.router.plan(
            tier=tier,
            task_class=task_class,
            text=egress.text,
            payload=egress.payload,
            json_schema=json_schema,
            tokens_in=est_in,
            tokens_out=est_out,
            prior_failures=prior_failures,
            hosted_list_today=hosted_today,
            preference=preference,
            only_models=only_models,
        )
        routing = self.config.routing
        gate = plan.gate
        cal_task = calibration_task or purpose
        # The gate applies when the caller asked for a confidence (no schema, or a schema with the
        # field) or when the model volunteers one; a schema without it is accepted on valid JSON.
        wants_confidence = json_schema is None or "confidence" in (
            json_schema.get("properties") or {}
        )
        attempts: list[Attempt] = []
        answers: list[_Answer] = []
        errors = 0
        budget_blocked = False
        for cand in plan.order:
            model = cand.model
            provider_cfg = cand.provider
            if answers and len(answers) > routing.max_escalations:
                break
            if errors > routing.max_failovers:
                break
            skip = self._call_time_skip(model, classes)
            if skip:
                attempts.append(Attempt(model.key, model.provider, "skipped", skip))
                continue
            if (
                answers
                and not only_models
                and cand.quality.value <= answers[-1].candidate.quality.value
            ):
                attempts.append(
                    Attempt(
                        model.key,
                        model.provider,
                        "skipped",
                        f"not more capable than {answers[-1].candidate.key} "
                        f"({cand.quality.value:.2f} <= {answers[-1].candidate.quality.value:.2f})",
                    )
                )
                continue
            out_tokens = min(max_tokens or model.max_tokens, hard_cap)
            if budget_inr is not None:
                # local compute counts too: the router's estimate, not only the list price
                est, _secs = self.router.estimate(model, tokens_in=est_in, tokens_out=out_tokens)
                if spent + est > budget_inr:
                    budget_blocked = True
                    attempts.append(
                        Attempt(
                            model.key,
                            model.provider,
                            "skipped",
                            f"run budget: spent {spent:.4f} + estimate {est:.4f} > {budget_inr:.4f} INR",
                        )
                    )
                    continue
            if answers:
                prev = answers[-1]
                reason = f"escalation after {prev.candidate.key}: {prev.attempt.outcome}" + (
                    f" {prev.confidence:.2f} < {gate:.2f}"
                    if prev.attempt.outcome == "low_confidence"
                    else ""
                )
            elif errors:
                reason = "failover after a provider error"
            else:
                reason = "cheapest capable" if plan.preference != "best_quality" else "most capable"
            provider = self.providers[model.provider]
            request = ModelRequest(
                messages,
                json_output=True,
                json_schema=json_schema,
                max_tokens=out_tokens,
                temperature=temperature,
            )
            is_retry = errors > 0
            escalation = bool(answers)
            attempt_no = len(attempts) + 1
            t0 = time.perf_counter()
            try:
                response = provider.chat(model, request)
            except ProviderError as exc:
                latency = int((time.perf_counter() - t0) * 1000)
                self._note_rate_limit(model.provider, exc)
                errors += 1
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
                    escalation=escalation,
                    route_reason=reason,
                    attempt_no=attempt_no,
                )
                attempts.append(
                    Attempt(
                        model.key,
                        model.provider,
                        "error",
                        str(exc),
                        latency,
                        ledger_id,
                        reason=reason,
                    )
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
            parsed = response.json()
            raw = parsed.get("confidence") if parsed else None
            try:
                raw_conf = min(max(float(raw), 0.0), 1.0) if raw is not None else 0.0
            except (TypeError, ValueError):
                raw_conf = 0.0
            confidence, calibrated = self.calibrator.calibrate(conn, model.key, cal_task, raw_conf)
            if parsed is None:
                outcome = "refusal" if looks_like_refusal(response.text) else "invalid"
                detail = f"answer was not JSON: {response.text[:120]}"
                confidence, calibrated = 0.0, False
            elif raw is None and not wants_confidence:
                outcome, detail = "ok", f"{response.served_model} (no confidence asked for)"
                confidence, calibrated = 1.0, False
            elif confidence >= gate:
                outcome, detail = "ok", response.served_model
            else:
                outcome = "low_confidence"
                detail = f"confidence {confidence:.2f} below the gate {gate:.2f}"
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
                escalation=escalation,
                route_reason=reason,
                attempt_no=attempt_no,
            )
            attempt = Attempt(
                model.key,
                model.provider,
                outcome,
                detail,
                response.latency_ms,
                ledger_id,
                confidence=round(confidence, 4),
                cost_inr=priced.cost_inr,
                reason=reason,
            )
            attempts.append(attempt)
            answers.append(_Answer(cand, response, parsed, confidence, calibrated, priced, attempt))
            if outcome == "ok":
                break
        if not answers:
            summary = self._summary(attempts, plan)
            if budget_blocked and errors == 0:
                raise BudgetExceeded(
                    f"tier {tier}: every capable model would exceed the run budget of {budget_inr} INR ({summary})"
                )
            raise ModelUnavailable(f"tier {tier}: no model answered. {summary or 'empty pool'}")
        best = max(
            answers, key=lambda a: (a.attempt.outcome == "ok", a.confidence, -answers.index(a))
        )
        escalations = len(answers) - 1
        routing_log = {
            **plan.as_dict(),
            "attempts": [a.as_dict() for a in attempts],
            "chosen": best.candidate.key,
            "escalations": escalations,
            "failovers": errors,
            "gate_met": best.attempt.outcome == "ok",
        }
        for ans in answers:
            ans.payload_log_id = self._log_payload(
                conn,
                egress,
                ans.response,
                ans.candidate.model,
                ans.candidate.provider,
                tier=tier,
                purpose=purpose,
                run_id=run_id,
                step_run_id=step_run_id,
                agent_id=agent_id,
                priced=ans.priced,
                attempts=attempts,
                routing=routing_log,
                chosen=ans is best,
            )
        if escalations:
            log.info(
                "routing: %s answered after %d escalation(s) on tier %s (%s)",
                best.candidate.key,
                escalations,
                tier,
                plan.complexity.label,
                extra={"run_id": run_id},
            )
        total_cost = sum(a.priced.cost_inr for a in answers)
        total_list = sum(a.priced.list_cost_inr for a in answers)
        return GatewayCall(
            text=best.response.text,
            parsed=best.parsed,
            model_key=best.candidate.key,
            model_name=best.candidate.model.name,
            served_model=best.response.served_model,
            provider=best.candidate.model.provider,
            tier=tier,
            hosting_region=best.candidate.provider.hosting.region,
            hosting_location=best.candidate.provider.hosting.location,
            tokens_in=best.response.tokens_in,
            tokens_out=best.response.tokens_out,
            latency_ms=best.response.latency_ms,
            cost_inr=total_cost,
            list_cost_inr=total_list,
            payload_log_id=best.payload_log_id,
            egress=egress,
            attempts=attempts,
            confidence=round(best.confidence, 4),
            calibrated=best.calibrated,
            gate=gate,
            gate_met=best.attempt.outcome == "ok",
            chosen_cost_inr=best.priced.cost_inr,
            escalations=escalations,
            routing=routing_log,
        )

    # ---- helpers ------------------------------------------------------------------------------
    @staticmethod
    def _summary(attempts: list[Attempt], plan: Plan) -> str:
        parts = [f"{a.model_key}: {a.outcome} ({a.detail})" for a in attempts]
        parts += [
            f"{c.key}: out ({c.excluded or c.skipped})" for c in plan.candidates if not c.eligible
        ]
        return "; ".join(parts)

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
        routing: dict[str, Any] | None = None,
        chosen: bool = True,
    ) -> int:
        summary = {
            "served_model": response.served_model,
            "finish_reason": response.finish_reason,
            "reasoning_tokens": response.reasoning_tokens,
            "text": self.egress.mask_output(response.text)[:1000],
            "attempts": [a.as_dict() for a in attempts],
            "egress": egress.summary(),
            "chosen": chosen,
            "routing": routing or {},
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
                json.dumps(summary, ensure_ascii=False, default=str),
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
    capacity: Capacity | None = None,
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
        capacity=capacity,
    )
