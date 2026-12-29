"""What the Models page, `peopleos models plan|apply|key` and `peopleos hardware plan` share:
one snapshot of this machine, the catalogue and the keys; the apply step; key changes; and
"who would be chosen now" per task class. Key values never appear in anything returned here.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import psycopg

from peopleos.kernel.audit.chain import AuditEvent, append
from peopleos.kernel.errors import ConfigError
from peopleos.kernel.hardware import MachineSpecs, ModelFit, classify, licence_vetted, measure_model
from peopleos.kernel.models.config import ModelsConfig
from peopleos.kernel.models.cost import CostMeter
from peopleos.kernel.models.keys import key_status, key_vars, scrub, set_env_value, validate_key
from peopleos.kernel.models.local_config import PULLS, PlanItem, apply_plan, build_plan
from peopleos.kernel.models.providers import PROVIDER_TYPES, HttpProvider
from peopleos.kernel.models.router import Capacity

log = logging.getLogger(__name__)

TASK_CLASS_TIER = {"simple": "T1", "explain": "T1", "moderate": "T2", "complex": "T3"}
__all__ = ["licence_vetted"]
ADMIN_ROLES = ("hr_head", "it_head", "compliance")


@dataclass
class Snapshot:
    specs: MachineSpecs
    ollama: dict[str, Any]
    installed: set[str]
    fits: dict[str, ModelFit]
    keys: dict[str, dict[str, Any]]
    plan: list[PlanItem]
    base: ModelsConfig
    effective: ModelsConfig
    measured: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def ollama_ok(self) -> bool:
        return bool(self.ollama.get("ok"))

    def capacity(self) -> Capacity:
        return Capacity(
            ram_total_gb=self.specs.ram_total_gb,
            ram_available_gb=self.specs.ram_available_gb,
            vram_total_gb=self.specs.vram_total_gb,
            installed=frozenset(self.installed),
            ollama_ok=self.ollama_ok,
            source="injected" if self.specs.source == "injected" else "live",
            measured_at=self.specs.measured_at,
        )


def local_provider(gw: Any) -> Any | None:
    for name, pcfg in gw.config.providers.items():
        if pcfg.is_local and name in gw.providers:
            return gw.providers[name]
    return None


def snapshot(
    gw: Any,
    *,
    specs: MachineSpecs | None = None,
    measure_models: bool = False,
    env: dict[str, str] | None = None,
    measured: dict[str, dict[str, Any]] | None = None,
) -> Snapshot:
    """Read the machine, ask Ollama what is installed, classify every local model (measuring the
    installed, runnable ones when asked, else using `measured` figures from an earlier check),
    read key presence, and build the apply plan."""
    from peopleos.kernel.models.gateway import provider_env

    specs = specs or MachineSpecs.live()
    ollama = local_provider(gw)
    health: dict[str, Any] = {"ok": False, "detail": "no local provider configured"}
    installed: set[str] = set()
    if ollama is not None:
        try:
            health = ollama.health()
            installed = {str(m) for m in health.get("models", []) if m}
        except Exception as exc:  # noqa: BLE001 - a down Ollama is a fact to show
            health = {"ok": False, "detail": str(exc)}
    cfg = gw.config
    measured = dict(measured or {})
    fits: dict[str, ModelFit] = {}
    # injected specs are a what-if about fit, so they assume Ollama is up; the apply plan below
    # still uses the real health, because nothing can be pulled without Ollama
    fit_ollama_ok = bool(health.get("ok")) or specs.source == "injected"
    for key, model in cfg.models.items():
        if not cfg.is_local(model):
            continue
        if (
            measure_models
            and ollama is not None
            and health.get("ok")
            and model.name in installed
            and classify(model, specs, installed, ollama_ok=True).runnable
        ):
            measured[key] = measure_model(ollama, model)
        fits[key] = classify(
            model, specs, installed, measured=measured.get(key), ollama_ok=fit_ollama_ok
        )
    env = env if env is not None else provider_env(gw.settings)
    keys = key_status(cfg, env)
    base = ModelsConfig.load(use_local=False)
    plan = build_plan(
        cfg,
        fits,
        keys,
        ollama_ok=bool(health.get("ok")),
        disk_free_gb=specs.disk_free_gb,
        base=base,
    )
    return Snapshot(specs, health, installed, fits, keys, plan, base, cfg, measured)


def apply(
    gw: Any,
    conn: psycopg.Connection[Any] | None,
    *,
    actor: str,
    snap: Snapshot | None = None,
    background: bool = False,
    progress: Callable[[str, Any], None] | None = None,
) -> list[PlanItem]:
    """Make the running system match the local file: pull what can be pulled, check keys, reload
    the pool in this process (other processes follow within 30 s). Idempotent and audited."""
    snap = snap or snapshot(gw)
    ollama = local_provider(gw)

    def key_check(model_key: str) -> tuple[bool, str]:
        model = gw.config.models.get(model_key)
        if model is None or gw.config.is_local(model):
            return True, "local model"
        provider = gw.providers.get(model.provider)
        if provider is None:
            return False, "no adapter"
        status = snap.keys.get(model.provider) or {} if snap else {}
        if status.get("needs_key") and not status.get("present"):
            return False, "no API key"
        return validate_key(provider, model)

    items = apply_plan(
        snap.plan,
        ollama=ollama,
        key_check=key_check,
        progress=progress,
        tracker=PULLS,
        background=background,
    )
    gw.reload(conn)
    if conn is not None:
        audit(
            conn,
            actor,
            "models.apply",
            {
                "items": [
                    {"kind": i.kind, "subject": i.subject, "done": i.done, "blocked": i.blocked}
                    for i in items
                ]
            },
        )
    return items


def set_key(
    gw: Any,
    conn: psycopg.Connection[Any] | None,
    name: str,
    value: str,
    *,
    actor: str,
    validate: bool = True,
) -> dict[str, Any]:
    """Store a provider key in `.env` after a one-token test call. Returns status only."""
    cfg = gw.config
    owners = [p for p, pcfg in cfg.providers.items() if name in key_vars(pcfg)]
    if not owners:
        known = sorted({v for pcfg in cfg.providers.values() for v in key_vars(pcfg)})
        raise ConfigError(f"{name} is not a key any configured provider reads; known: {known}")
    value = value.strip()
    if not value:
        raise ConfigError("the key is empty")
    result: dict[str, Any] = {"env": name, "providers": owners, "validated": None, "detail": ""}
    if validate:
        provider_name = owners[0]
        pcfg = cfg.providers[provider_name]
        model = next(
            (m for m in cfg.models.values() if m.provider == provider_name and m.enabled), None
        ) or next((m for m in cfg.models.values() if m.provider == provider_name), None)
        if model is None:
            result["detail"] = "no model configured for this provider; stored without a test call"
        else:
            from peopleos.kernel.models.gateway import provider_env

            env = dict(provider_env(gw.settings))
            env[name] = value
            old = gw.providers.get(provider_name)
            client = old.client if isinstance(old, HttpProvider) else None
            probe = PROVIDER_TYPES[pcfg.type](provider_name, pcfg, client=client, env=env)
            ok, detail = validate_key(probe, model, value)
            result["validated"] = ok
            result["detail"] = scrub(detail, [value])
            if not ok:
                if conn is not None:
                    audit(conn, actor, "models.key_rejected", {"env": name, "detail": detail})
                return result
    set_env_value(name, value)
    gw.reload(conn)
    result["present"] = True
    if conn is not None:
        audit(
            conn,
            actor,
            "models.key_set",
            {"env": name, "providers": owners, "validated": result["validated"]},
        )
    return result


def audit(conn: psycopg.Connection[Any], actor: str, action: str, summary: dict[str, Any]) -> None:
    append(
        conn,
        AuditEvent(
            actor_type="system" if actor in ("system", "cli") else "human",
            actor_id=actor,
            action=action,
            decision="INFO",
            output_summary=summary,
            security=action.startswith("models.key"),
        ),
    )


def choices(
    gw: Any,
    *,
    hosted_list_today: float | None = None,
    preference: str | None = None,
    calls: int = 1000,
) -> list[dict[str, Any]]:
    """Who would answer right now for each task class, why, and what a thousand calls cost."""
    out: list[dict[str, Any]] = []
    for task_class, tier in TASK_CLASS_TIER.items():
        plan = gw.plan(
            tier=tier,
            task_class=task_class,
            hosted_list_today=hosted_list_today,
            preference=preference,
        )
        first = plan.order[0] if plan.order else None
        reason = ""
        if first is not None:
            reason = (
                "most capable in the pool"
                if plan.preference == "best_quality"
                else f"cheapest candidate with capability {first.quality.value:.2f} "
                f"({first.quality.source}) at or above the {plan.capability_floor:.2f} floor"
            )
        out.append(
            {
                "task_class": task_class,
                "tier": tier,
                "complexity": plan.complexity.label,
                "preference": plan.preference,
                "capability_floor": plan.capability_floor,
                "gate": plan.gate,
                "chosen": first.key if first else None,
                "reason": reason or "no model can take this: it goes to a named human",
                "est_cost_inr_per_call": round(first.est_cost_inr, 6) if first else None,
                f"est_cost_inr_per_{calls}": round(first.est_cost_inr * calls, 2)
                if first
                else None,
                "order": [c.key for c in plan.order],
                "left_out": [
                    {"model": c.key, "why": c.excluded or c.skipped}
                    for c in plan.candidates
                    if c.excluded or c.skipped
                ],
            }
        )
    return out


def spend_by_model(conn: psycopg.Connection[Any], since_days: int = 7) -> dict[str, Any]:
    """Live spend and escalation rate per model over the last N days, from the cost ledger."""
    summary = CostMeter.summary(conn, since_days)
    by_model: dict[str, dict[str, Any]] = {}
    for row in summary["by_model"]:
        entry = by_model.setdefault(
            row["model"],
            {"calls": 0, "errors": 0, "escalations": 0, "cost_inr": 0.0, "list_cost_inr": 0.0},
        )
        entry["calls"] += int(row["calls"] or 0)
        entry["errors"] += int(row["errors"] or 0)
        entry["escalations"] += int(row.get("escalations") or 0)
        entry["cost_inr"] += float(row["cost_inr"] or 0)
        entry["list_cost_inr"] += float(row["list_cost_inr"] or 0)
    for entry in by_model.values():
        entry["escalation_rate"] = entry["escalations"] / entry["calls"] if entry["calls"] else None
    return {"since_days": since_days, "by_model": by_model, "totals": summary["totals"]}


# ---- measurements ------------------------------------------------------------------------------
def latest_measurement(conn: psycopg.Connection[Any]) -> dict[str, Any] | None:
    """The newest hardware_measurement row with its stored per-model figures."""
    row = conn.execute(
        """select id, ts, profile, host_os, ram_total_gb, ram_available_gb, vram_total_gb, vram_used_gb,
                  ollama_version, models_installed, verdict, details
             from hardware_measurement order by id desc limit 1"""
    ).fetchone()
    if not row:
        return None
    out = dict(row)
    out["ts"] = row["ts"].isoformat(timespec="minutes")
    for k in ("ram_total_gb", "ram_available_gb", "vram_total_gb", "vram_used_gb"):
        out[k] = float(row[k]) if row[k] is not None else None
    return out


def measured_speeds(measurement: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Per model key, the measured speed figures stored with a hardware check (if any)."""
    if not measurement:
        return {}
    details = measurement.get("details") or {}
    out: dict[str, dict[str, Any]] = {}
    for fit in details.get("models") or []:
        if fit.get("speed_source") == "measured":
            out[fit["key"]] = {
                "ok": True,
                "tokens_per_s": fit.get("tokens_per_s"),
                "first_token_s": fit.get("first_token_s"),
                "peak_ram_gb": fit.get("peak_ram_gb"),
                "measured_at": fit.get("measured_at") or measurement.get("ts"),
            }
    return out


def record_snapshot(conn: psycopg.Connection[Any], snap: Snapshot, profile: str, *, by: str) -> int:
    """Store a snapshot as a hardware_measurement row (what `peopleos hardware check` writes)."""
    from psycopg.types.json import Jsonb

    profile_cfg = None
    try:
        from peopleos.kernel.models.config import load_hardware_profiles

        profile_cfg = load_hardware_profiles().get(profile)
    except Exception:  # noqa: BLE001 - an unknown profile still gets its machine recorded
        profile_cfg = None
    wanted = list(profile_cfg.local_models) if profile_cfg else []
    missing = [
        {
            "key": k,
            "name": snap.effective.models[k].name,
            "approx_download_gb": snap.effective.models[k].approx_download_gb,
        }
        for k in wanted
        if k in snap.effective.models and snap.effective.models[k].name not in snap.installed
    ]
    if not snap.ollama_ok:
        verdict = "ollama-unreachable"
    elif missing:
        verdict = "models-missing"
    elif profile_cfg and float(profile_cfg.expected_ram_gb.get("ollama_model", 0)) > (
        snap.specs.ram_available_gb or 0
    ):
        verdict = "tight-memory"
    else:
        verdict = "ok"
    row = conn.execute(
        """insert into hardware_measurement(profile, host_os, ram_total_gb, ram_available_gb, vram_total_gb,
               vram_used_gb, ollama_version, models_installed, models_missing, verdict, details)
           values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
        (
            profile,
            snap.specs.host_os,
            snap.specs.ram_total_gb,
            snap.specs.ram_available_gb,
            snap.specs.vram_total_gb,
            snap.specs.vram_used_gb,
            snap.ollama.get("version"),
            Jsonb(sorted(snap.installed)),
            Jsonb(missing),
            verdict,
            Jsonb(
                {
                    "cpus": snap.specs.cpus,
                    "cpu_name": snap.specs.cpu_name,
                    "gpu": {"name": snap.specs.gpu_name, "vram_total_gb": snap.specs.vram_total_gb}
                    if snap.specs.vram_total_gb
                    else None,
                    "ollama_ok": snap.ollama_ok,
                    "disk_free_gb": snap.specs.disk_free_gb,
                    "disk_total_gb": snap.specs.disk_total_gb,
                    "specs": snap.specs.as_dict(),
                    "models": [f.as_dict() for f in snap.fits.values()],
                    "measured": sorted(snap.measured),
                    "by": by,
                }
            ),
        ),
    ).fetchone()
    return int(row["id"]) if row else 0
