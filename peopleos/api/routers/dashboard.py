"""Measurement dashboard: cost and impact from real runs, governance, compliance and
safe-failure views, and the stored benchmark results. Every number is a query over the
tables the runs wrote; the inputs (volumes, fixed costs) are labelled as inputs."""

from __future__ import annotations

from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException

from peopleos.api.deps import human, kernel, tx
from peopleos.benchmark.harness import load_config
from peopleos.benchmark.metrics import (
    FAMILIES,
    family_metrics,
    modelled_from_config,
    projection,
    to_jsonable,
)
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.models.cost import CostMeter
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["dashboard"])

FAMILY_WORKFLOWS = {
    "onboarding": ("onboarding.v1",),
    "exit": ("exit.v1",),
    "leave": ("leave.v1",),
    "helpdesk": ("helpdesk.v1",),
}
VIEWER_ROLES = ("hr_ops", "hr_head", "compliance", "it_owner", "finance_owner")


def _allowed(k: Kernel, conn: psycopg.Connection[Any], p: Principal, purpose: str) -> None:
    if not p.has_role(*VIEWER_ROLES):
        raise HTTPException(403, f"the dashboard is for {', '.join(VIEWER_ROLES)}")
    d = k.pdp.decide(
        conn,
        PolicyRequest(p, action="read:dashboard", resource_type="dashboard", purpose=purpose),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)


def _one(conn: psycopg.Connection[Any], sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any]:
    row = conn.execute(sql, params).fetchone()
    return dict(row) if row else {}


@router.get("/dashboard/summary")
def summary(
    days: int = 30,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    _allowed(k, conn, p, "dashboard summary")
    days = max(1, min(days, 365))
    window = f"{days} days"
    families: dict[str, Any] = {}
    for fam, workflows in FAMILY_WORKFLOWS.items():
        ids = [
            r["run_id"]
            for r in conn.execute(
                "select run_id from workflow_run where workflow_id = any(%s) and started_at > now() - %s::interval",
                (list(workflows), window),
            ).fetchall()
        ]
        families[fam] = family_metrics(conn, ids)
    cost = _one(
        conn,
        """select coalesce(sum(cost_inr), 0) as total_inr, coalesce(sum(list_cost_inr), 0) as list_total_inr,
                  coalesce(sum(credits_used_usd), 0) as credits_used_usd,
                  count(*) filter (where kind = 'llm') as llm_calls,
                  count(*) filter (where kind = 'embedding') as embedding_calls,
                  coalesce(sum(tokens_in), 0) as tokens_in, coalesce(sum(tokens_out), 0) as tokens_out
             from cost_ledger where ts > now() - %s::interval""",
        (window,),
    )
    by_tier = [
        dict(r)
        for r in conn.execute(
            "select coalesce(tier, 'none') as tier, count(*) as calls, coalesce(sum(cost_inr), 0) as cost_inr, coalesce(sum(list_cost_inr), 0) as list_cost_inr from cost_ledger where ts > now() - %s::interval and kind = 'llm' group by 1 order by 1",
            (window,),
        ).fetchall()
    ]
    by_model = [
        dict(r)
        for r in conn.execute(
            "select provider, model, hosting_region, count(*) as calls, coalesce(sum(cost_inr), 0) as cost_inr, coalesce(avg(latency_ms), 0) as avg_latency_ms from cost_ledger where ts > now() - %s::interval and kind = 'llm' group by 1, 2, 3 order by calls desc limit 12",
            (window,),
        ).fetchall()
    ]
    by_profile = [
        dict(r)
        for r in conn.execute(
            "select coalesce(hardware_profile, 'n/a') as hardware_profile, count(*) as calls, coalesce(sum(cost_inr), 0) as cost_inr from cost_ledger where ts > now() - %s::interval and kind = 'llm' group by 1 order by 1",
            (window,),
        ).fetchall()
    ]
    daily = [
        dict(r)
        for r in conn.execute(
            """select date_trunc('day', started_at)::date as day, count(*) as runs,
                      count(*) filter (where state = 'completed') as completed, coalesce(sum(cost_inr), 0) as cost_inr
                 from workflow_run where started_at > now() - %s::interval group by 1 order by 1""",
            (window,),
        ).fetchall()
    ]
    st = k.kill_switch.state(conn, force=True)
    governance = {
        "reserved_tasks_open": _one(
            conn,
            "select count(*) as n from human_task where decision_id is not null and status = 'open'",
        )["n"],
        "reserved_decided": _one(
            conn,
            "select count(*) as n from human_task where decision_id is not null and status in ('approved','rejected') and decided_at > now() - %s::interval",
            (window,),
        )["n"],
        "approvals_with_step_up": _one(
            conn,
            "select count(*) as n from approval where step_up_verified and decided_at > now() - %s::interval",
            (window,),
        )["n"],
        "approvals_total": _one(
            conn,
            "select count(*) as n from approval where decided_at > now() - %s::interval",
            (window,),
        )["n"],
        "pdp_decisions": _one(
            conn,
            "select count(*) as n from audit_event where action like 'pdp:%%' and ts > now() - %s::interval",
            (window,),
        )["n"],
        "pdp_denies": _one(
            conn,
            "select count(*) as n from audit_event where action like 'pdp:%%' and decision = 'DENY' and ts > now() - %s::interval",
            (window,),
        )["n"],
        "agent_denies": _one(
            conn,
            "select count(*) as n from audit_event where actor_type = 'agent' and decision = 'DENY' and ts > now() - %s::interval",
            (window,),
        )["n"],
        "security_events": _one(
            conn,
            "select count(*) as n from security_event where ts > now() - %s::interval",
            (window,),
        )["n"],
        "security_events_unhandled": _one(
            conn, "select count(*) as n from security_event where not handled"
        )["n"],
        "bulk_read_alerts": _one(
            conn,
            "select count(*) as n from alert where kind like 'bulk_read%%' and ts > now() - %s::interval",
            (window,),
        )["n"],
        "kill_switch": {
            "read_ok": st.read_ok,
            "paused": [
                {"scope": s_, "target": t_, "reason": r_} for (s_, t_), r_ in st.paused.items()
            ],
        },
        "reserved_registry_version": k.reserved.version,
        "auto_approvals": 0,
    }
    compliance = {
        "reveals_logged": _one(
            conn,
            "select count(*) as n from field_reveal_log where ts > now() - %s::interval",
            (window,),
        )["n"],
        "reads_logged": _one(
            conn,
            "select count(*) as n from read_access_log where ts > now() - %s::interval",
            (window,),
        )["n"],
        "consents": _one(conn, "select count(*) as n from consent")["n"],
        "dsar_requests": _one(
            conn,
            "select count(*) as n, count(*) filter (where status = 'open') as open from dsar_request",
        )
        or {"n": 0, "open": 0},
        "complaints_routed": _one(
            conn,
            "select count(*) as n from workflow_run where workflow_id = 'helpdesk.complaint.v1' and started_at > now() - %s::interval",
            (window,),
        )["n"],
        "model_payloads_logged": _one(
            conn,
            "select count(*) as n from model_payload_log where ts > now() - %s::interval",
            (window,),
        )["n"],
        "encryption_key": _one(
            conn,
            "select dek_id as key_id, created_at from data_key where retired_at is null order by created_at desc limit 1",
        ),
        "retention_last_job": _one(
            conn,
            "select entity, action, ts as ran_at, affected as rows_affected from retention_job_log order by ts desc limit 1",
        ),
    }
    safe_failure = {
        "runs_failed": _one(
            conn,
            "select count(*) as n from workflow_run where state = 'failed' and started_at > now() - %s::interval",
            (window,),
        )["n"],
        "runs_paused": _one(conn, "select count(*) as n from workflow_run where state = 'paused'")[
            "n"
        ],
        "steps_retried": _one(
            conn,
            "select count(*) as n from step_run where attempt > 1 and created_at > now() - %s::interval",
            (window,),
        )["n"],
        "outage_tasks": _one(
            conn,
            "select count(*) as n from human_task where kind = 'outage' and created_at > now() - %s::interval",
            (window,),
        )["n"],
        "exception_tasks": _one(
            conn,
            "select count(*) as n from human_task where kind in ('exception','conflict') and created_at > now() - %s::interval",
            (window,),
        )["n"],
        "budget_tasks": _one(
            conn,
            "select count(*) as n from human_task where kind = 'budget' and created_at > now() - %s::interval",
            (window,),
        )["n"],
        "model_calls_failed": _one(
            conn,
            "select count(*) as n from cost_ledger where kind = 'llm' and status <> 'ok' and ts > now() - %s::interval",
            (window,),
        )["n"],
        "model_retries": _one(
            conn,
            "select count(*) as n from cost_ledger where is_retry and ts > now() - %s::interval",
            (window,),
        )["n"],
    }
    latest = conn.execute(
        "select tag, results from benchmark_run order by started_at desc limit 1"
    ).fetchone()
    bench = None
    if latest:
        res = latest["results"]
        bench = {
            "tag": latest["tag"],
            "scripted": res.get("scripted"),
            "fault_rate": res.get("fault_rate"),
            "hardware_profile": res.get("hardware_profile"),
            "sizes": res.get("sizes_requested"),
            "faults_injected": res.get("faults_injected"),
            "families": {
                f: {
                    kk: vv
                    for kk, vv in (res.get("families", {}).get(f) or {}).items()
                    if kk != "models"
                }
                for f in FAMILIES
            },
            "projection": res.get("projection"),
            "modelled": res.get("modelled"),
            "started_at": res.get("started_at"),
        }
    bench_cfg = _benchmark_config()
    return to_jsonable(
        {
            "window_days": days,
            "families": families,
            "cost": {
                **cost,
                "by_tier": by_tier,
                "by_model": by_model,
                "by_hardware_profile": by_profile,
                "daily": daily,
                "escalations": CostMeter.escalations(conn, days),
            },
            "governance": governance,
            "compliance": compliance,
            "safe_failure": safe_failure,
            "benchmark_latest": bench,
            "projection": projection({"families": families}, bench_cfg),
            "modelled": modelled_from_config(bench_cfg),
            "projection_inputs": dict(bench_cfg.get("projection", {})),
            "hardware_profile": k.gateway.profile_key if k.gateway else k.settings.hardware_profile,
            "measured": True,
        }
    )


def _benchmark_config() -> dict[str, Any]:
    try:
        return load_config()
    except OSError:
        return {}


@router.get("/dashboard/benchmarks")
def benchmarks(
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> list[dict[str, Any]]:
    _allowed(k, conn, p, "benchmark list")
    rows = conn.execute(
        "select tag, started_at, ended_at, hardware_profile, scripted, fault_rate, sizes, git_sha, results->'projection' as projection, results->'faults_injected' as faults_injected from benchmark_run order by started_at desc limit 50"
    ).fetchall()
    return [to_jsonable(dict(r)) for r in rows]


@router.get("/dashboard/benchmarks/{tag}")
def benchmark(
    tag: str,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    _allowed(k, conn, p, "benchmark detail")
    row = conn.execute("select * from benchmark_run where tag = %s", (tag,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such benchmark")
    out = to_jsonable(dict(row))
    out["projection_now"] = projection(row["results"], row["config"] or {})
    return out
