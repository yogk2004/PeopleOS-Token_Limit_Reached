"""Cost meter: every model call becomes a `cost_ledger` row, measured, never estimated.

Two numbers per call: `cost_inr` is what we actually pay (0 for tokens on a free tier, local
compute otherwise) and `list_cost_inr` is the list-price equivalent, so a projection can be made
at paid rates. Prices come from `config/models.yaml` with their provenance and the table version
is stored with each row so a later re-pricing is auditable.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import psycopg

from peopleos.kernel.models.config import ModelConfig, ModelsConfig


@dataclass(frozen=True)
class Priced:
    cost_inr: float
    list_cost_inr: float
    credits_used_usd: float
    price_in: float
    price_out: float
    fx: float


class CostMeter:
    def __init__(self, config: ModelsConfig, hardware_profile: str) -> None:
        self.config = config
        self.hardware_profile = hardware_profile

    # ---- pricing ------------------------------------------------------------------------------
    def price(
        self, model: ModelConfig, *, tokens_in: int, tokens_out: int, compute_seconds: float = 0.0
    ) -> Priced:
        provider = self.config.provider_of(model)
        price = model.price_usd_per_mtok
        fx = self.config.fx_inr_per_usd
        list_usd = tokens_in / 1e6 * price.input + tokens_out / 1e6 * price.output
        compute_inr = compute_seconds * model.compute_inr_per_second
        list_inr = list_usd * fx + compute_inr
        if provider.is_free_tier or model.free_credit_balance_usd > 0:
            # Tokens cost nothing today; record what the free tier absorbed as credits.
            return Priced(compute_inr, list_inr, list_usd, price.input, price.output, fx)
        return Priced(list_inr, list_inr, 0.0, price.input, price.output, fx)

    def estimate_inr(self, model: ModelConfig, *, tokens_in: int, tokens_out: int) -> float:
        """List-price estimate used only by the budget guard before a call is made."""
        price = model.price_usd_per_mtok
        return (tokens_in / 1e6 * price.input + tokens_out / 1e6 * price.output) * (
            self.config.fx_inr_per_usd
        )

    # ---- ledger -------------------------------------------------------------------------------
    def record(
        self,
        conn: psycopg.Connection[Any],
        *,
        kind: str,
        provider: str,
        model: str,
        tier: str = "",
        hosting_region: str = "",
        tokens_in: int = 0,
        tokens_out: int = 0,
        priced: Priced | None = None,
        compute_seconds: float = 0.0,
        run_id: str = "",
        step_run_id: int | None = None,
        workflow_id: str = "",
        pack: str = "",
        is_retry: bool = False,
        latency_ms: int | None = None,
        status: str = "ok",
        tag: str = "",
        escalation: bool = False,
        route_reason: str = "",
        attempt_no: int | None = None,
    ) -> int:
        p = priced or Priced(0.0, 0.0, 0.0, 0.0, 0.0, self.config.fx_inr_per_usd)
        row = conn.execute(
            """insert into cost_ledger(run_id, step_run_id, workflow_id, pack, kind, tier, provider, model,
                                       hosting_region, hardware_profile, tokens_in, tokens_out,
                                       price_table_version, price_in_usd_per_mtok, price_out_usd_per_mtok,
                                       fx_inr_per_usd, cost_inr, list_cost_inr, credits_used_usd,
                                       compute_seconds, is_retry, latency_ms, status, tag,
                                       escalation, route_reason, attempt_no)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               returning id""",
            (
                run_id or None,
                step_run_id,
                workflow_id or None,
                pack or None,
                kind,
                tier or None,
                provider,
                model,
                hosting_region or None,
                self.hardware_profile,
                tokens_in,
                tokens_out,
                self.config.price_table_version,
                p.price_in,
                p.price_out,
                p.fx,
                round(p.cost_inr, 6),
                round(p.list_cost_inr, 6),
                round(p.credits_used_usd, 6),
                round(compute_seconds, 3),
                is_retry,
                latency_ms,
                status,
                tag[:200] if tag else None,
                escalation,
                route_reason[:200] if route_reason else None,
                attempt_no,
            ),
        ).fetchone()
        assert row is not None
        return int(row["id"])

    # ---- queries ------------------------------------------------------------------------------
    @staticmethod
    def run_total(conn: psycopg.Connection[Any], run_id: str) -> float:
        row = conn.execute(
            "select coalesce(sum(cost_inr), 0) as total from cost_ledger where run_id = %s",
            (run_id,),
        ).fetchone()
        return float(row["total"]) if row else 0.0

    @staticmethod
    def hosted_list_cost_today(conn: psycopg.Connection[Any]) -> float:
        row = conn.execute(
            """select coalesce(sum(list_cost_inr), 0) as total from cost_ledger
                where kind = 'llm' and hosting_region <> 'IN' and ts >= date_trunc('day', now())"""
        ).fetchone()
        return float(row["total"]) if row else 0.0

    @staticmethod
    def summary(conn: psycopg.Connection[Any], since_days: int = 7) -> dict[str, Any]:
        interval = f"{int(since_days)} days"
        totals = conn.execute(
            """select count(*) as calls,
                      count(*) filter (where status <> 'ok') as errors,
                      count(*) filter (where is_retry) as retries,
                      count(*) filter (where escalation) as escalations,
                      coalesce(sum(cost_inr) filter (where escalation), 0) as escalation_cost_inr,
                      coalesce(sum(tokens_in), 0) as tokens_in,
                      coalesce(sum(tokens_out), 0) as tokens_out,
                      coalesce(sum(cost_inr), 0) as cost_inr,
                      coalesce(sum(list_cost_inr), 0) as list_cost_inr,
                      coalesce(sum(credits_used_usd), 0) as credits_used_usd,
                      coalesce(sum(compute_seconds), 0) as compute_seconds
                 from cost_ledger where ts >= now() - %s::interval""",
            (interval,),
        ).fetchone()
        by_model = conn.execute(
            """select provider, model, tier, hosting_region,
                      count(*) as calls, count(*) filter (where status <> 'ok') as errors,
                      count(*) filter (where escalation) as escalations,
                      coalesce(sum(tokens_in), 0) as tokens_in, coalesce(sum(tokens_out), 0) as tokens_out,
                      coalesce(sum(cost_inr), 0) as cost_inr, coalesce(sum(list_cost_inr), 0) as list_cost_inr,
                      coalesce(avg(latency_ms), 0) as avg_latency_ms
                 from cost_ledger where ts >= now() - %s::interval
                group by provider, model, tier, hosting_region order by calls desc""",
            (interval,),
        ).fetchall()
        per_workflow = conn.execute(
            """select r.workflow_id,
                      count(*) as runs,
                      count(*) filter (where r.state = 'completed') as completed,
                      coalesce(avg(r.cost_inr) filter (where r.state = 'completed'), 0) as avg_cost_inr,
                      coalesce(sum(r.cost_inr), 0) as total_cost_inr,
                      coalesce((select sum(l.list_cost_inr) from cost_ledger l where l.workflow_id = r.workflow_id and l.ts >= now() - %s::interval), 0) as list_cost_inr,
                      coalesce((select count(*) from cost_ledger l where l.workflow_id = r.workflow_id and l.kind = 'llm' and l.ts >= now() - %s::interval), 0) as model_calls,
                      coalesce((select count(*) from cost_ledger l where l.workflow_id = r.workflow_id and l.escalation and l.ts >= now() - %s::interval), 0) as escalations,
                      coalesce((select sum(l.cost_inr) from cost_ledger l where l.workflow_id = r.workflow_id and l.escalation and l.ts >= now() - %s::interval), 0) as escalation_cost_inr
                 from workflow_run r where r.started_at >= now() - %s::interval
                group by r.workflow_id order by runs desc""",
            (interval, interval, interval, interval, interval),
        ).fetchall()
        workflows = [{k: _num(v) for k, v in r.items()} for r in per_workflow]
        for w in workflows:
            calls = int(w.get("model_calls") or 0)
            w["escalation_rate"] = (int(w.get("escalations") or 0) / calls) if calls else None
        return {
            "since_days": since_days,
            "totals": {k: _num(v) for k, v in dict(totals or {}).items()},
            "by_model": [{k: _num(v) for k, v in r.items()} for r in by_model],
            "per_workflow": workflows,
        }

    @staticmethod
    def escalations(conn: psycopg.Connection[Any], since_days: int = 7) -> dict[str, Any]:
        """How often the router had to escalate and what the escalations cost, overall and per
        workflow. An escalation is a call made because a cheaper model's answer missed the gate."""
        interval = f"{int(since_days)} days"
        total = conn.execute(
            """select count(*) as calls, count(*) filter (where escalation) as escalated_calls,
                      coalesce(sum(cost_inr) filter (where escalation), 0) as cost_inr,
                      coalesce(sum(list_cost_inr) filter (where escalation), 0) as list_cost_inr
                 from cost_ledger where kind = 'llm' and ts >= now() - %s::interval""",
            (interval,),
        ).fetchone()
        rows = conn.execute(
            """select coalesce(workflow_id, 'ad hoc') as workflow_id, count(*) as calls,
                      count(*) filter (where escalation) as escalated_calls,
                      coalesce(sum(cost_inr) filter (where escalation), 0) as cost_inr
                 from cost_ledger where kind = 'llm' and ts >= now() - %s::interval
                group by 1 order by escalated_calls desc, calls desc""",
            (interval,),
        ).fetchall()
        calls = int(total["calls"]) if total else 0
        escalated = int(total["escalated_calls"]) if total else 0
        by_workflow = []
        for r in rows:
            c, e = int(r["calls"]), int(r["escalated_calls"])
            by_workflow.append(
                {
                    "workflow_id": r["workflow_id"],
                    "calls": c,
                    "escalated_calls": e,
                    "rate": (e / c) if c else None,
                    "cost_inr": _num(r["cost_inr"]),
                }
            )
        return {
            "since_days": since_days,
            "calls": calls,
            "escalated_calls": escalated,
            "rate": (escalated / calls) if calls else None,
            "cost_inr": _num(total["cost_inr"]) if total else 0.0,
            "list_cost_inr": _num(total["list_cost_inr"]) if total else 0.0,
            "by_workflow": by_workflow,
        }


def _num(value: Any) -> Any:
    if hasattr(value, "quantize"):  # Decimal
        return float(value)
    return value
