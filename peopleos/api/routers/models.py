"""Model gateway views: configuration, "what did the model see", costs, calibration, rules-only."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from peopleos.api.deps import human, kernel, require_roles
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.models.cost import CostMeter
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["models"])
VIEWERS = ("hr_head", "hr_ops", "compliance", "it_owner")
SWITCHERS = ("hr_head", "it_owner")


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
    tiers: dict[str, Any] = {}
    for tier in gw.config.tiers:
        tiers[tier] = [
            {
                "key": m.key,
                "provider": m.provider,
                "name": m.name,
                "region": gw.config.provider_of(m).hosting.region,
                "location": gw.config.provider_of(m).hosting.location,
                "free_tier": gw.config.provider_of(m).is_free_tier,
                "price_usd_per_mtok": {
                    "in": m.price_usd_per_mtok.input,
                    "out": m.price_usd_per_mtok.output,
                },
                "price_confidence": m.price_confidence,
                "licence": m.licence,
                "enabled": m.enabled,
                "skipped_because": gw.eligibility(m, hosted_list_today=hosted_today),
            }
            for m in gw.chain(tier)
        ]
    return {
        "mode": k.settings.peopleos_mode,
        "hardware_profile": gw.profile_key,
        "price_table_version": gw.config.price_table_version,
        "fx_inr_per_usd": gw.config.fx_inr_per_usd,
        "rules_only": rules_only,
        "tiers": tiers,
        "budgets": gw.config.budgets.model_dump(),
        "hosted_list_cost_today_inr": hosted_today,
        "egress": {
            "never_send": gw.config.egress.never_send,
            "region_allow_production": gw.config.egress.region_allow_production,
            "tokenise_keys": gw.config.egress.tokenise_keys,
        },
    }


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
