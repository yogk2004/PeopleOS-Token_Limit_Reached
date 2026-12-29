"""Measurements from the tables the runs wrote: cost, touches, cycle time, escalations.

Nothing here is estimated. The only inputs are the monthly volumes and fixed costs in
config/benchmark.yaml, and they are reported as inputs next to the measured figures.
"""

from __future__ import annotations

import statistics
from datetime import datetime
from typing import Any

import psycopg

FAMILIES = ("onboarding", "exit", "leave", "helpdesk")


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = max(0, min(len(s) - 1, round(p * (len(s) - 1))))
    return float(s[k])


def _stats(values: list[float]) -> dict[str, float]:
    if not values:
        return {"n": 0, "median": 0.0, "mean": 0.0, "p95": 0.0, "max": 0.0, "total": 0.0}
    return {
        "n": len(values),
        "median": float(statistics.median(values)),
        "mean": float(statistics.fmean(values)),
        "p95": _pct(values, 0.95),
        "max": float(max(values)),
        "total": float(sum(values)),
    }


def family_metrics(
    conn: psycopg.Connection[Any],
    run_ids: list[str],
    clock_elapsed_s: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Everything the dashboard shows for one family of runs, from the system of record."""
    if not run_ids:
        return {"runs": 0}
    runs = [
        dict(r)
        for r in conn.execute(
            "select run_id, state, cost_inr, started_at, ended_at from workflow_run where run_id = any(%s)",
            (run_ids,),
        ).fetchall()
    ]
    by_state: dict[str, int] = {}
    for r in runs:
        by_state[r["state"]] = by_state.get(r["state"], 0) + 1
    completed = [r for r in runs if r["state"] == "completed"]
    done_ids = [r["run_id"] for r in completed]
    cost = [float(r["cost_inr"]) for r in completed]
    machine_s = [
        (r["ended_at"] - r["started_at"]).total_seconds()
        for r in completed
        if r["ended_at"] and r["started_at"]
    ]
    simulated_s = [clock_elapsed_s[r] for r in done_ids if clock_elapsed_s and r in clock_elapsed_s]
    touches = conn.execute(
        """select run_id,
                  bool_or(human_touch) as any_human,
                  bool_or(human_touch and human_touch_kind = 'back_office') as back_office,
                  bool_or(human_touch and human_touch_kind = 'reserved') as reserved,
                  bool_or(state = 'failed') as any_failed_step,
                  count(*) filter (where attempt > 1) as retried_steps
             from step_run where run_id = any(%s) group by run_id""",
        (run_ids,),
    ).fetchall()
    t_by_run = {t["run_id"]: dict(t) for t in touches}
    no_back_office = sum(1 for rid in done_ids if not t_by_run.get(rid, {}).get("back_office"))
    no_human = sum(1 for rid in done_ids if not t_by_run.get(rid, {}).get("any_human"))
    tasks = conn.execute(
        """select run_id, kind, decision_id is not null as reserved, reason_code
             from human_task where run_id = any(%s)""",
        (run_ids,),
    ).fetchall()
    escalated_runs = {
        t["run_id"]
        for t in tasks
        if t["kind"] in ("exception", "outage", "conflict", "budget", "security")
    }
    reserved_runs = {t["run_id"] for t in tasks if t["reserved"]}
    ledger = conn.execute(
        """select coalesce(tier, 'none') as tier, provider, model, hardware_profile,
                  count(*) filter (where kind = 'llm') as calls,
                  count(*) filter (where kind = 'llm' and status <> 'ok') as failed_calls,
                  count(*) filter (where is_retry) as retries,
                  count(*) filter (where kind = 'llm' and escalation) as escalated_calls,
                  coalesce(sum(cost_inr) filter (where escalation), 0) as escalation_cost_inr,
                  coalesce(sum(tokens_in), 0) as tokens_in, coalesce(sum(tokens_out), 0) as tokens_out,
                  coalesce(sum(cost_inr), 0) as cost_inr, coalesce(sum(list_cost_inr), 0) as list_cost_inr,
                  coalesce(sum(compute_seconds), 0) as compute_seconds
             from cost_ledger where run_id = any(%s)
            group by 1, 2, 3, 4 order by cost_inr desc""",
        (run_ids,),
    ).fetchall()
    by_tier: dict[str, dict[str, float]] = {}
    by_profile: dict[str, float] = {}
    total_list = 0.0
    calls = failed_calls = retries = escalated_calls = 0
    escalation_cost = 0.0
    tokens_in = tokens_out = 0
    for row in ledger:
        t = by_tier.setdefault(row["tier"], {"calls": 0, "cost_inr": 0.0, "list_cost_inr": 0.0})
        t["calls"] += int(row["calls"])
        t["cost_inr"] += float(row["cost_inr"])
        t["list_cost_inr"] += float(row["list_cost_inr"])
        prof = row["hardware_profile"] or "n/a"
        by_profile[prof] = by_profile.get(prof, 0.0) + float(row["cost_inr"])
        total_list += float(row["list_cost_inr"])
        calls += int(row["calls"])
        failed_calls += int(row["failed_calls"])
        retries += int(row["retries"])
        escalated_calls += int(row["escalated_calls"])
        escalation_cost += float(row["escalation_cost_inr"])
        tokens_in += int(row["tokens_in"])
        tokens_out += int(row["tokens_out"])
    payloads = conn.execute(
        "select count(*) as n from model_payload_log where run_id = any(%s)", (run_ids,)
    ).fetchone()
    cache_hits = conn.execute(
        """select count(*) as n from step_run
            where run_id = any(%s) and step_id = 'reply' and (output->>'cache_hit') = 'true'""",
        (run_ids,),
    ).fetchone()
    out = {
        "runs": len(runs),
        "by_state": by_state,
        "completed": len(completed),
        "cost_inr": _stats(cost),
        "list_cost_inr_total": total_list,
        "cost_by_tier": by_tier,
        "cost_by_hardware_profile": by_profile,
        "models": [
            {
                "tier": r["tier"],
                "provider": r["provider"],
                "model": r["model"],
                "calls": int(r["calls"]),
                "cost_inr": float(r["cost_inr"]),
            }
            for r in ledger
            if r["model"]
        ],
        "model_calls": calls,
        "model_payloads_logged": int(payloads["n"]) if payloads else 0,
        "model_calls_failed": failed_calls,
        "model_retries": retries,
        "model_escalations": escalated_calls,
        "model_escalation_rate": (escalated_calls / calls) if calls else None,
        "model_escalation_cost_inr": escalation_cost,
        "tokens": {"in": tokens_in, "out": tokens_out},
        "automation": {
            "no_back_office_touch": (no_back_office / len(completed)) if completed else None,
            "no_human_touch": (no_human / len(completed)) if completed else None,
            "completed": len(completed),
        },
        "escalation": {
            "runs_with_exception_or_outage": len(escalated_runs),
            "rate": (len(escalated_runs) / len(runs)) if runs else None,
            "runs_with_reserved_decision": len(reserved_runs),
            "reserved_rate": (len(reserved_runs) / len(runs)) if runs else None,
            "steps_retried": int(sum(int(t.get("retried_steps") or 0) for t in t_by_run.values())),
            "model_escalation_rate": (escalated_calls / calls) if calls else None,
        },
        "cycle_time": {
            "machine_seconds": _stats(machine_s),
            "simulated_seconds": _stats(simulated_s),
        },
        "semantic_cache_hits": int(cache_hits["n"]) if cache_hits else 0,
    }
    return out


def projection(results: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Monthly INR at the configured volumes: measured mean cost x volume, plus fixed costs."""
    proj = cfg.get("projection", {})
    volumes: dict[str, int] = dict(proj.get("monthly_volume", {}))
    fixed: dict[str, float] = {
        k: float(v) for k, v in (proj.get("fixed_inr_per_month") or {}).items()
    }
    lines = []
    measured_total = 0.0
    list_total = 0.0
    for fam in FAMILIES:
        m = results.get("families", {}).get(fam) or {}
        n_done = (m.get("cost_inr") or {}).get("n", 0)
        mean = float((m.get("cost_inr") or {}).get("mean", 0.0))
        list_mean = (float(m.get("list_cost_inr_total", 0.0)) / n_done) if n_done else 0.0
        vol = int(volumes.get(fam, 0))
        lines.append(
            {
                "family": fam,
                "monthly_volume": vol,
                "measured_mean_inr": mean,
                "list_mean_inr": list_mean,
                "measured_monthly_inr": mean * vol,
                "list_monthly_inr": list_mean * vol,
                "runs_measured": n_done,
            }
        )
        measured_total += mean * vol
        list_total += list_mean * vol
    fixed_total = sum(fixed.values())
    return {
        "members": int(proj.get("members", 0)),
        "lines": lines,
        "fixed_inr_per_month": fixed,
        "variable_measured_inr_per_month": measured_total,
        "variable_list_price_inr_per_month": list_total,
        "total_measured_inr_per_month": measured_total + fixed_total,
        "total_list_price_inr_per_month": list_total + fixed_total,
        "note": "volumes and fixed costs are inputs from config/benchmark.yaml; per-run costs are measured",
    }


def modelled(
    cfg: dict[str, Any], price_in_usd: float, price_out_usd: float, fx: float
) -> dict[str, Any]:
    """The pencil-and-paper estimate, kept next to the measurement so the gap is visible."""
    m = cfg.get("modelled", {})
    tok = m.get("tokens_per_model_call", {"in": 900, "out": 180})
    per_call = (
        (float(tok["in"]) * price_in_usd + float(tok["out"]) * price_out_usd) / 1_000_000 * fx
    )
    calls = m.get("model_calls_per_run", {})
    return {
        "reference_model": m.get("reference_model"),
        "inr_per_model_call": per_call,
        "per_run_inr": {fam: per_call * float(calls.get(fam, 0)) for fam in FAMILIES},
        "assumptions": {
            "tokens_per_model_call": tok,
            "model_calls_per_run": calls,
            "fx_inr_per_usd": fx,
        },
    }


def modelled_from_config(bench_cfg: dict[str, Any]) -> dict[str, Any]:
    """Price the pencil estimate at the reference model's list price from config/models.yaml."""
    from peopleos.kernel.models.config import load_models_config

    cfg = load_models_config()
    ref = (bench_cfg.get("modelled") or {}).get("reference_model")
    model = cfg.models.get(ref) if ref else None
    if model is None:
        return {"reference_model": ref, "note": "reference model not in config/models.yaml"}
    price = model.price_usd_per_mtok
    return modelled(bench_cfg, float(price.input), float(price.output), float(cfg.fx_inr_per_usd))


def to_jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, datetime):
        return obj.isoformat()
    if type(obj).__name__ == "Decimal":
        return float(obj)
    return obj
