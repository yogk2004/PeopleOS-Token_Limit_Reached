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
