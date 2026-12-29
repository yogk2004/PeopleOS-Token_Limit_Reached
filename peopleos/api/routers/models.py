"""Model gateway views: configuration and routing, "what did the model see", a routing dry run,
costs with escalations, calibration, rules-only."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from peopleos.api.deps import human, kernel, require_roles
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.errors import ConfigError
from peopleos.kernel.models.cost import CostMeter
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["models"])
VIEWERS = ("hr_head", "hr_ops", "compliance", "it_head")
SWITCHERS = ("hr_head", "it_head")


def _gateway(k: Kernel) -> Any:
    if k.gateway is None:
        raise HTTPException(503, "model gateway is not configured")
    return k.gateway


@router.get("/models/config")
def models_config(
    p: Principal = Depends(require_roles(*VIEWERS)), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    gw = _gateway(k)
    with k.db.tx(ctx=DbContext.system()) as conn:
        rules_only = gw.rules_only(conn)
        hosted_today = CostMeter.hosted_list_cost_today(conn)
        gw.router.maybe_refresh(conn)
    tiers: dict[str, Any] = {}
    for tier, tc in gw.config.tiers.items():
        task_class = tc.allowed_task_classes[0] if tc.allowed_task_classes else "simple"
        plan = gw.plan(tier=tier, task_class=task_class, hosted_list_today=hosted_today)
        position = {c.key: i + 1 for i, c in enumerate(plan.order)}
        tiers[tier] = [
            {
                "key": c.model.key,
                "provider": c.model.provider,
                "name": c.model.name,
                "region": c.provider.hosting.region,
                "location": c.provider.hosting.location,
                "free_tier": c.provider.is_free_tier,
                "local": c.local,
                "price_usd_per_mtok": {
                    "in": c.model.price_usd_per_mtok.input,
                    "out": c.model.price_usd_per_mtok.output,
                },
                "price_confidence": c.model.price_confidence,
                "licence": c.model.licence,
                "enabled": c.model.enabled,
                "est_cost_inr": round(c.est_cost_inr, 6),
                "est_seconds": round(c.est_seconds, 2),
                "capability": c.quality.value,
                "capability_source": c.quality.source,
                "capability_detail": c.quality.detail,
                "order": position.get(c.key),
                "skipped_because": c.excluded
                or c.skipped
                or gw.eligibility(c.model, hosted_list_today=hosted_today),
            }
            for c in plan.candidates
        ]
    r = gw.config.routing
    return {
        "mode": k.settings.peopleos_mode,
        "hardware_profile": gw.profile_key,
        "price_table_version": gw.config.price_table_version,
        "fx_inr_per_usd": gw.config.fx_inr_per_usd,
        "rules_only": rules_only,
        "tiers": tiers,
        "tier_settings": {
            name: {
                "floor": tc.floor,
                "gate": gw.config.gate(name),
                "allowed_task_classes": tc.allowed_task_classes,
                "description": tc.description,
            }
            for name, tc in gw.config.tiers.items()
        },
        "routing": {
            "preference": r.preference,
            "max_escalations": r.max_escalations,
            "max_failovers": r.max_failovers,
            "default_min_confidence": r.default_min_confidence,
            "capability_floor": {k_: v.model_dump() for k_, v in r.capability_floor.items()},
            "capacity": gw.router.capacity.as_dict(),
            "measured_models": sorted(gw.router.measured_quality),
        },
        "budgets": gw.config.budgets.model_dump(),
        "hosted_list_cost_today_inr": hosted_today,
        "egress": {
            "never_send": gw.config.egress.never_send,
            "region_allow_production": gw.config.egress.region_allow_production,
            "tokenise_keys": gw.config.egress.tokenise_keys,
        },
    }


@router.get("/models/route")
def route_dry_run(
    task: str = "",
    tier: str = "T1",
    task_class: str = "simple",
    preference: str | None = None,
    p: Principal = Depends(require_roles(*VIEWERS)),
    k: Kernel = Depends(kernel),
) -> dict[str, Any]:
    """What the router would do for a task: complexity, candidates with cost and capability, and
    the order models would be tried in. Nothing is sent to a model and nothing is written."""
    gw = _gateway(k)
    with k.db.tx(ctx=DbContext.system()) as conn:
        hosted_today = CostMeter.hosted_list_cost_today(conn)
        gw.router.maybe_refresh(conn)
    try:
        payload: Any = json.loads(task) if task.strip().startswith("{") else {"task": task}
    except ValueError:
        payload = {"task": task}
    text = json.dumps(payload, ensure_ascii=False)
    try:
        plan = gw.plan(
            tier=tier,
            task_class=task_class,
            text=text,
            payload=payload,
            tokens_in=len(text) // 4 + 40,
            hosted_list_today=hosted_today,
            preference=preference,
        )
    except (ConfigError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    out = plan.as_dict()
    out["explanation"] = gw.router.explain_text(plan)
    out["limits"] = {
        "max_escalations": gw.config.routing.max_escalations,
        "max_failovers": gw.config.routing.max_failovers,
    }
    return out


@router.get("/models/payloads")
def list_payloads(
    run_id: str | None = None,
    limit: int = 50,
    p: Principal = Depends(require_roles(*VIEWERS)),
    k: Kernel = Depends(kernel),
) -> list[dict[str, Any]]:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        rows = conn.execute(
            """select id, ts, run_id, step_run_id, agent_id, tier, provider, model, hosting_region,
                      hosting_location, purpose, tokens_in, tokens_out, cost_inr,
                      jsonb_array_length(fields_sent) as fields_sent,
                      jsonb_array_length(fields_dropped) as fields_dropped
                 from model_payload_log
                where (%s::text is null or run_id = %s)
                order by id desc limit %s""",
            (run_id, run_id, max(1, min(limit, 500))),
        ).fetchall()
    return [{**r, "ts": r["ts"].isoformat(), "cost_inr": float(r["cost_inr"] or 0)} for r in rows]


@router.get("/models/payloads/{payload_id}")
def get_payload(
    payload_id: int,
    p: Principal = Depends(require_roles(*VIEWERS)),
    k: Kernel = Depends(kernel),
) -> dict[str, Any]:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        row = conn.execute(
            "select * from model_payload_log where id = %s", (payload_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404, "no such payload")
    out = dict(row)
    out["ts"] = row["ts"].isoformat()
    out["cost_inr"] = float(row["cost_inr"] or 0)
    try:
        out["response_summary"] = json.loads(row["response_summary"] or "{}")
    except ValueError:
        pass
    return out


@router.get("/models/costs")
def costs(
    since_days: int = 7,
    p: Principal = Depends(require_roles(*VIEWERS)),
    k: Kernel = Depends(kernel),
) -> dict[str, Any]:
    gw = _gateway(k)
    with k.db.tx(ctx=DbContext.system()) as conn:
        summary = CostMeter.summary(conn, since_days)
        summary["hosted_list_cost_today_inr"] = CostMeter.hosted_list_cost_today(conn)
        summary["escalations"] = CostMeter.escalations(conn, since_days)
    summary["daily_hosted_budget_inr"] = gw.config.budgets.daily_hosted_budget_inr
    summary["price_table_version"] = gw.config.price_table_version
    return summary


@router.get("/models/calibration")
def calibration(
    model: str,
    task: str,
    p: Principal = Depends(require_roles(*VIEWERS)),
    k: Kernel = Depends(kernel),
) -> dict[str, Any]:
    gw = _gateway(k)
    with k.db.tx(ctx=DbContext.system()) as conn:
        return gw.calibrator.curve(conn, model, task)


class RulesOnlyBody(BaseModel):
    on: bool
    reason: str = ""


@router.post("/models/rules-only")
def set_rules_only(
    body: RulesOnlyBody,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
) -> dict[str, Any]:
    if not p.has_role(*SWITCHERS):
        raise HTTPException(403, f"rules-only mode is switched by {SWITCHERS}")
    gw = _gateway(k)
    with k.db.tx(ctx=DbContext.system()) as conn:
        gw.set_rules_only(conn, body.on, by=p.user_id, reason=body.reason)
        state = gw.rules_only(conn)
    return {"rules_only": state, "by": p.user_id}


# ---- the Models page: this machine, local and hosted models, keys, plan and apply --------------
ADMINS = ("hr_head", "it_head", "compliance")
KEY_TASK = "models:keys"


def _admin_payload(k: Kernel, gw: Any, conn: Any, *, snap: Any | None = None) -> dict[str, Any]:
    """Everything the Models page shows. Key values are never part of it."""
    from peopleos.kernel.models import admin
    from peopleos.kernel.models.local_config import PULLS

    measurement = admin.latest_measurement(conn)
    snap = snap or admin.snapshot(gw, measured=admin.measured_speeds(measurement))
    hosted_today = CostMeter.hosted_list_cost_today(conn)
    cfg = gw.config
    overrides = cfg.local_overrides or {}
    model_overrides = overrides.get("models") or {}
    local_rows: list[dict[str, Any]] = []
    hosted_rows: list[dict[str, Any]] = []
    plan_t1 = gw.plan(tier="T1", task_class="simple", hosted_list_today=hosted_today)
    by_key = {c.key: c for c in plan_t1.candidates}
    measured_latency = getattr(gw.router, "measured_latency", {}) or {}
    for key, model in cfg.models.items():
        cand = by_key.get(key)
        quality = gw.router.quality_of(model)
        common = {
            "key": key,
            "name": model.name,
            "provider": model.provider,
            "enabled": model.enabled,
            "overridden": "enabled" in (model_overrides.get(key) or {}),
            "licence": model.licence,
            "licence_vetted": admin.licence_vetted(model.licence),
            "params_b": model.params_b,
            "capability": quality.value,
            "capability_source": quality.source,
            "capability_detail": quality.detail,
            "est_cost_inr": round(cand.est_cost_inr, 6) if cand else None,
            "est_seconds": round(cand.est_seconds, 2) if cand else None,
            "measured_latency_ms": measured_latency.get(key),
            "price_usd_per_mtok": {
                "in": model.price_usd_per_mtok.input,
                "out": model.price_usd_per_mtok.output,
            },
            "price_confidence": model.price_confidence,
            "allowed_data_classes": model.allowed_data_classes,
            "in_pool": bool(cand and cand.eligible),
            "left_out": (cand.excluded or cand.skipped) if cand else "",
        }
        if cfg.is_local(model):
            fit = snap.fits.get(key)
            local_rows.append(
                {
                    **common,
                    **(fit.as_dict() if fit else {}),
                    "pull": PULLS.get(key),
                }
            )
        else:
            pcfg = cfg.providers[model.provider]
            ks = snap.keys.get(model.provider) or {}
            hosted_rows.append(
                {
                    **common,
                    "region": pcfg.hosting.region,
                    "location": pcfg.hosting.location,
                    "free_tier": pcfg.is_free_tier,
                    "production_ok": pcfg.hosting.production_ok,
                    "key_env": ks.get("env") or [],
                    "key_present": bool(ks.get("present")),
                    "needs_key": bool(ks.get("needs_key")),
                    "base_url_present": ks.get("base_url_present", True),
                    "custom": key not in snap.base.models,
                }
            )
    return {
        "machine": {
            "specs": snap.specs.as_dict(),
            "ollama": {k_: v for k_, v in snap.ollama.items() if k_ != "models"},
            "installed": sorted(snap.installed),
            "measured_at": measurement["ts"] if measurement else None,
            "measurement_id": measurement["id"] if measurement else None,
            "measured_models": sorted(admin.measured_speeds(measurement)),
        },
        "local": local_rows,
        "hosted": hosted_rows,
        "routing": {
            "preference": cfg.routing.preference,
            "base_preference": snap.base.routing.preference,
            "max_escalations": cfg.routing.max_escalations,
            "capability_floor": {
                k_: v.model_dump() for k_, v in cfg.routing.capability_floor.items()
            },
        },
        "local_file": {
            "path": cfg.local_path,
            "present": bool(overrides),
            "overrides": overrides,
        },
        "plan": [i.as_dict() for i in snap.plan],
        "pulls": PULLS.active(),
        "choices": admin.choices(gw, hosted_list_today=hosted_today),
        "spend": admin.spend_by_model(conn, 7),
        "escalations": CostMeter.escalations(conn, 7),
        "price_table_version": cfg.price_table_version,
        "fx_inr_per_usd": cfg.fx_inr_per_usd,
        "hardware_profile": gw.profile_key,
        "mode": k.settings.peopleos_mode,
    }


@router.get("/models/admin")
def models_admin(
    p: Principal = Depends(require_roles(*ADMINS)), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """The Models page: this machine, every local and hosted model, keys (presence only), the
    apply plan, who would be chosen now, and spend per model."""
    gw = _gateway(k)
    with k.db.tx(ctx=DbContext.system()) as conn:
        gw.maybe_reload(conn)
        gw.router.maybe_refresh(conn)
        return _admin_payload(k, gw, conn)


@router.post("/models/admin/recheck")
def models_recheck(
    p: Principal = Depends(require_roles(*ADMINS)), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """Re-measure this machine (and time each installed runnable model once), store the
    measurement and rebuild the pool from it. Audited."""
    from peopleos.kernel.models import admin

    gw = _gateway(k)
    snap = admin.snapshot(gw, measure_models=True)
    with k.db.tx(ctx=DbContext.system()) as conn:
        mid = admin.record_snapshot(conn, snap, gw.profile_key, by=p.user_id)
        admin.audit(
            conn,
            p.user_id,
            "hardware.recheck",
            {
                "measurement_id": mid,
                "measured": sorted(snap.measured),
                "installed": sorted(snap.installed),
            },
        )
    with k.db.tx(ctx=DbContext.system()) as conn:
        gw.refresh_pool(conn)
        return _admin_payload(k, gw, conn, snap=snap)


class AdminSettingsBody(BaseModel):
    models: dict[str, bool] = {}
    preference: str | None = None


@router.put("/models/admin/settings")
def models_admin_settings(
    body: AdminSettingsBody,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
) -> dict[str, Any]:
    """Enable or disable models and set the routing preference. Written to
    config/models.local.yaml (never to the catalogue), audited, and live at once."""
    from peopleos.kernel.models import admin, local_config

    if not p.has_role(*ADMINS):
        raise HTTPException(403, f"the Models page is for {ADMINS}")
    gw = _gateway(k)
    changes: dict[str, Any] = {}
    try:
        for key, enabled in body.models.items():
            local_config.set_enabled(key, enabled)
            changes[key] = {"enabled": enabled}
        if body.preference:
            local_config.set_preference(body.preference)
            changes["preference"] = body.preference
    except ConfigError as exc:
        raise HTTPException(400, str(exc)) from exc
    with k.db.tx(ctx=DbContext.system()) as conn:
        gw.reload(conn)
        admin.audit(conn, p.user_id, "models.settings_changed", {"changes": changes})
        return _admin_payload(k, gw, conn)


class CustomModelBody(BaseModel):
    key: str
    name: str
    base_url: str
    region: str = "UNKNOWN"
    location: str = ""
    price_in_usd_per_mtok: float = 0.0
    price_out_usd_per_mtok: float = 0.0
    api_key_env: str = ""
    params_b: float | None = None
    quality_prior: float | None = None
    licence: str = ""


@router.post("/models/admin/custom")
def models_admin_custom(
    body: CustomModelBody,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
) -> dict[str, Any]:
    """Add an OpenAI-compatible model: base URL, model name, prices and region. Its key goes
    through the key endpoint (step-up), never through here."""
    from peopleos.kernel.models import admin, local_config

    if not p.has_role(*ADMINS):
        raise HTTPException(403, f"the Models page is for {ADMINS}")
    gw = _gateway(k)
    spec = local_config.CustomModelSpec(**body.model_dump())
    try:
        local_config.add_custom_model(spec)
    except ConfigError as exc:
        raise HTTPException(400, str(exc)) from exc
    with k.db.tx(ctx=DbContext.system()) as conn:
        gw.reload(conn)
        admin.audit(
            conn,
            p.user_id,
            "models.custom_added",
            {
                "key": spec.key,
                "provider": spec.provider_name(),
                "region": spec.region,
                "env": spec.env_name(),
            },
        )
        return _admin_payload(k, gw, conn)


@router.delete("/models/admin/custom/{key}")
def models_admin_custom_delete(
    key: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    from peopleos.kernel.models import admin, local_config

    if not p.has_role(*ADMINS):
        raise HTTPException(403, f"the Models page is for {ADMINS}")
    gw = _gateway(k)
    try:
        local_config.remove_custom_model(key)
    except ConfigError as exc:
        raise HTTPException(400, str(exc)) from exc
    with k.db.tx(ctx=DbContext.system()) as conn:
        gw.reload(conn)
        admin.audit(conn, p.user_id, "models.custom_removed", {"key": key})
        return _admin_payload(k, gw, conn)


@router.post("/models/admin/apply")
def models_admin_apply(
    p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """Run the plan: downloads start in the background (progress under `pulls`), keys of enabled
    hosted models are tested with one token, the pool is reloaded. Idempotent; audited."""
    from peopleos.kernel.models import admin

    if not p.has_role(*ADMINS):
        raise HTTPException(403, f"the Models page is for {ADMINS}")
    gw = _gateway(k)
    with k.db.tx(ctx=DbContext.system()) as conn:
        items = admin.apply(gw, conn, actor=p.user_id, background=True)
        out = _admin_payload(k, gw, conn)
    out["applied"] = [i.as_dict() for i in items]
    return out


@router.post("/models/admin/pull/{key}")
def models_admin_pull(
    key: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """Download one local model now (it must fit and carry a vetted licence). Progress under
    `pulls`; the model joins the pool once installed and enabled."""
    from peopleos.kernel.models import admin
    from peopleos.kernel.models.local_config import PULLS, PlanItem, apply_plan

    if not p.has_role(*ADMINS):
        raise HTTPException(403, f"the Models page is for {ADMINS}")
    gw = _gateway(k)
    model = gw.config.models.get(key)
    if model is None or not gw.config.is_local(model):
        raise HTTPException(404, "no such local model")
    snap = admin.snapshot(gw)
    fit = snap.fits.get(key)
    if fit is None or fit.status == "installed":
        raise HTTPException(409, "already installed")
    if not fit.runnable:
        raise HTTPException(409, f"cannot run here: {fit.reason}")
    if not fit.licence_vetted:
        raise HTTPException(
            409,
            f"licence {model.licence or 'unknown'!r} is not on the vetted list; pull it deliberately with `peopleos hardware pull`",
        )
    item = PlanItem("pull", key, f"download {model.name}", size_gb=model.approx_download_gb)
    apply_plan([item], ollama=admin.local_provider(gw), tracker=PULLS, background=True)
    with k.db.tx(ctx=DbContext.system()) as conn:
        admin.audit(
            conn,
            p.user_id,
            "models.pull_started",
            {"key": key, "size_gb": model.approx_download_gb},
        )
    return {"key": key, "pull": PULLS.get(key), "pulls": PULLS.active()}


@router.get("/models/admin/pulls")
def models_admin_pulls(
    p: Principal = Depends(require_roles(*ADMINS)), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    from peopleos.kernel.models.local_config import PULLS

    gw = _gateway(k)
    active = PULLS.active()
    if any(x["done"] and not x["error"] for x in active) and not gw.router.pinned:
        with k.db.tx(ctx=DbContext.system()) as conn:
            gw.refresh_pool(conn)  # a finished download joins the pool without a restart
    return {"pulls": active}


class StepUpBody(BaseModel):
    password: str


@router.post("/models/admin/step-up")
def models_admin_step_up(
    body: StepUpBody, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """A fresh sign-in before a key change: password checked, one-time token bound to the keys."""
    from peopleos.kernel.identity.auth import AuthError, step_up

    if not p.has_role(*ADMINS):
        raise HTTPException(403, f"the Models page is for {ADMINS}")
    try:
        with k.db.tx(ctx=DbContext.system()) as conn:
            token, expires = step_up(conn, p, body.password, KEY_TASK)
    except AuthError as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"step_up_token": token, "expires_at": expires.isoformat()}


class KeyBody(BaseModel):
    value: str
    step_up_token: str


@router.put("/models/admin/keys/{name}")
def models_admin_key(
    name: str, body: KeyBody, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    """Store a provider key in `.env` after a one-token test call. Needs a step-up token. The
    response, the logs and the audit row carry the variable's name only, never its value."""
    from peopleos.kernel.identity.auth import AuthError, consume_step_up
    from peopleos.kernel.models import admin

    if not p.has_role(*ADMINS):
        raise HTTPException(403, f"the Models page is for {ADMINS}")
    gw = _gateway(k)
    with k.db.tx(ctx=DbContext.system()) as conn:
        try:
            consume_step_up(conn, body.step_up_token, p.user_id, KEY_TASK)
        except AuthError as exc:
            raise HTTPException(403, str(exc)) from exc
        try:
            result = admin.set_key(gw, conn, name, body.value, actor=p.user_id)
        except ConfigError as exc:
            raise HTTPException(400, str(exc)) from exc
    if result.get("validated") is False:
        raise HTTPException(422, f"the test call failed, nothing stored: {result['detail']}")
    return {k_: v for k_, v in result.items() if k_ != "value"}
