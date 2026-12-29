"""`peopleos models list|route|test|eval|plan|apply|key|payloads|costs|calibration|rules-only`: the
gateway, measured; the local override file applied; keys stored without ever being shown."""

from __future__ import annotations

import json
import re
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import typer
import yaml
from rich.console import Console
from rich.table import Table

from peopleos.settings import REPO_ROOT

models_app = typer.Typer(
    help="Model gateway: list models, test a profile, run evals, view payloads and costs.",
    no_args_is_help=True,
)
console = Console()
PING_PAYLOAD = {"task": "ping", "instruction": "return exactly this object", "expect": {"ok": True}}


def _gateway(profile: str | None = None) -> Any:
    from peopleos.kernel.models.gateway import build_gateway

    return build_gateway(hardware_profile=profile)


def _system_conn() -> Any:
    from peopleos.kernel.db import DbContext, get_db

    return get_db().tx(ctx=DbContext.system())


# ---------------------------------------------------------------------------------------- list
@models_app.command("list")
def list_models() -> None:
    """Every configured model with hosting, price (and where it came from), licence, estimated
    cost per call, capability (measured or assumed) and whether the router can use it now."""
    gw = _gateway()
    with _system_conn() as conn:
        gw.refresh_pool(conn)
    cfg = gw.config
    t = Table(
        title=f"Models (price table {cfg.price_table_version}, 1 USD = {cfg.fx_inr_per_usd} INR)"
    )
    for col in (
        "key",
        "provider",
        "hosted",
        "USD/Mtok in/out",
        "price source",
        "est INR/call",
        "capability",
        "licence",
        "data",
        "state",
    ):
        t.add_column(col)
    for cand in gw.router.pool():
        m, p = cand.model, cand.provider
        reason = gw.eligibility(m)
        t.add_row(
            m.key,
            f"{m.provider}: {m.name}",
            f"{p.hosting.region} ({'free tier' if p.is_free_tier else 'local' if p.is_local else 'paid'})",
            f"{m.price_usd_per_mtok.input:g} / {m.price_usd_per_mtok.output:g}",
            m.price_confidence,
            f"{cand.est_cost_inr:.4f}",
            f"{cand.quality.value:.2f} ({cand.quality.source})",
            m.licence[:38],
            ",".join(m.allowed_data_classes),
            "[green]eligible[/green]" if reason is None else f"[yellow]{reason}[/yellow]",
        )
    console.print(t)
    cap = gw.router.capacity
    console.print(
        f"capacity: {cap.source}; free RAM {cap.ram_available_gb} GB; installed: "
        f"{', '.join(sorted(cap.installed)) or 'none'}; preference {cfg.routing.preference}"
    )
    t2 = Table(
        title=f"Tiers on profile {gw.profile_key} (mode: {gw.settings.peopleos_mode}): the order the router tries"
    )
    for col in ("tier", "floor", "gate", "task classes", "would route (cheapest capable first)"):
        t2.add_column(col)
    for tier, tc in cfg.tiers.items():
        t2.add_row(
            tier,
            tc.floor,
            f"{cfg.gate(tier):.2f}",
            ",".join(tc.allowed_task_classes) or "any",
            " -> ".join(gw.route_preview(tier)) or "[red]nothing can run[/red]",
        )
    console.print(t2)
    console.print('`peopleos models route --explain "<task>"` shows the decision for one task.')


# --------------------------------------------------------------------------------------- route
@models_app.command("route")
def route(
    explain: str = typer.Option(
        ..., "--explain", help="the task, in words or as JSON; nothing is sent to any model"
    ),
    tier: str = typer.Option("T1", "--tier"),
    task_class: str = typer.Option(
        "simple", "--task-class", help="simple | moderate | complex | explain"
    ),
    preference: str | None = typer.Option(
        None, "--preference", help="lowest_cost | balanced | best_quality (default: config)"
    ),
    data_classes: str = typer.Option("P0,P1,P2", "--data-classes"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Dry run of the router: complexity, candidates with cost and capability, and the order
    models would be tried in. No model is called and nothing is written."""
    gw = _gateway()
    with _system_conn() as conn:
        gw.refresh_pool(conn)
        hosted_today = gw.cost.hosted_list_cost_today(conn)
    try:
        payload: Any = json.loads(explain)
    except ValueError:
        payload = {"task": explain}
    text = json.dumps(payload, ensure_ascii=False)
    plan = gw.plan(
        tier=tier,
        task_class=task_class,
        text=text,
        payload=payload,
        tokens_in=len(text) // 4 + 40,
        hosted_list_today=hosted_today,
        preference=preference,
    )
    classes = {c.strip() for c in data_classes.split(",") if c.strip()}
    if as_json:
        console.print_json(json.dumps(plan.as_dict(), default=str))
        return
    c = plan.complexity
    console.print(f"[bold]complexity[/bold] {c.score:.2f} -> {c.label}")
    for r in c.reasons:
        console.print(f"  - {r}")
    cap = plan.capacity
    console.print(
        f"[bold]capacity[/bold] {cap.get('source')}: free RAM {cap.get('ram_available_gb')} GB, "
        f"VRAM {cap.get('vram_total_gb') or 0} GB, installed {', '.join(cap.get('installed') or []) or 'none'}"
    )
    console.print(
        f"[bold]preference[/bold] {plan.preference}: capability floor {plan.capability_floor:.2f}, "
        f"confidence gate {plan.gate:.2f}, up to {gw.config.routing.max_escalations} escalation(s) and "
        f"{gw.config.routing.max_failovers} failover(s)"
    )
    t = Table(title="candidates in the order the router walks them")
    for col in ("#", "model", "where", "est INR", "est s", "capability", "decision"):
        t.add_column(col)
    order = {cand.key: i + 1 for i, cand in enumerate(plan.order)}
    for cand in plan.candidates:
        n = order.get(cand.key)
        skip = gw._call_time_skip(cand.model, classes) if cand.eligible else None
        if cand.excluded:
            decision = f"[yellow]out: {cand.excluded}[/yellow]"
        elif cand.skipped:
            decision = f"[yellow]skipped: {cand.skipped}[/yellow]"
        elif skip:
            decision = f"[yellow]skipped: {skip}[/yellow]"
        elif n == 1:
            decision = (
                "[green]first: cheapest capable[/green]"
                if plan.preference != "best_quality"
                else "[green]first: most capable[/green]"
            )
        elif (n or 1) - 1 <= gw.config.routing.max_escalations:
            decision = f"escalation {(n or 1) - 1} if the answer before it misses the gate"
        else:
            decision = (
                f"reached only after a provider error: the escalation limit is "
                f"{gw.config.routing.max_escalations}"
            )
        t.add_row(
            str(n or ""),
            cand.key,
            cand.provider.hosting.region,
            f"{cand.est_cost_inr:.4f}",
            f"{cand.est_seconds:.1f}",
            f"{cand.quality.value:.2f} ({cand.quality.source})",
            decision,
        )
    console.print(t)
    if not plan.order:
        console.print("[red]no model can take this task here; it would go to a named human[/red]")
    console.print(
        "After the escalation limit, or when the run or daily budget would be exceeded, the step "
        "goes to a named human. Nothing was sent to a model."
    )


# ---------------------------------------------------------------------------------------- test
def _ping(gw: Any, model: Any) -> dict[str, Any]:
    from peopleos.kernel.models.providers import ChatMessage, ModelRequest, ProviderError

    provider = gw.providers[model.provider]
    request = ModelRequest(
        [
            ChatMessage(
                "system",
                "You echo test payloads. Reply with a single JSON object and nothing else.",
            ),
            ChatMessage("user", json.dumps(PING_PAYLOAD)),
        ],
        max_tokens=min(model.max_tokens, 200),
    )
    t0 = time.perf_counter()
    try:
        r = provider.chat(model, request)
    except ProviderError as exc:
        return {
            "ok": False,
            "detail": str(exc),
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        }
    parsed = r.json() or {}
    priced = gw.cost.price(
        model, tokens_in=r.tokens_in, tokens_out=r.tokens_out, compute_seconds=r.compute_seconds
    )
    return {
        "ok": True,
        "json_ok": parsed.get("ok") is True or parsed.get("expect", {}).get("ok") is True,
        "latency_ms": r.latency_ms,
        "tokens_in": r.tokens_in,
        "tokens_out": r.tokens_out,
        "reasoning_tokens": r.reasoning_tokens,
        "served_model": r.served_model,
        "cost_inr": priced.cost_inr,
        "list_cost_inr": priced.list_cost_inr,
        "response": r,
        "priced": priced,
    }


@models_app.command("test")
def test_profile(
    profile: str | None = typer.Argument(None, help="hardware profile (default: active)"),
    tiers: str = typer.Option("T1,T2,T3", "--tiers", help="comma-separated tiers to exercise"),
    record: bool = typer.Option(True, "--record/--no-record", help="write cost ledger rows"),
) -> None:
    """Call every model the router could pick on each tier with a tiny JSON prompt and report
    what really answered; models the pool leaves out are listed with the reason."""
    from peopleos.kernel.errors import DatabaseUnavailable

    gw = _gateway(profile)
    try:
        with _system_conn() as conn:
            gw.refresh_pool(conn)
    except DatabaseUnavailable:
        pass  # the live look taken when the gateway was built stands
    t = Table(title=f"models test: profile {gw.profile_key}")
    for col in ("tier", "model", "where", "result", "latency", "tokens in/out", "INR paid / list"):
        t.add_column(col)
    ledger_notes: list[str] = []
    rc = 0
    seen: set[str] = set()
    for tier in [x.strip() for x in tiers.split(",") if x.strip()]:
        tc = gw.config.tier(tier)
        task_class = tc.allowed_task_classes[0] if tc.allowed_task_classes else "simple"
        plan = gw.plan(tier=tier, task_class=task_class)
        for cand in plan.candidates:
            model = cand.model
            p = cand.provider
            where = f"{p.hosting.region}: {p.hosting.location[:28]}"
            reason = cand.excluded or cand.skipped or gw.eligibility(model)
            if reason:
                t.add_row(tier, model.key, where, f"[yellow]skipped: {reason}[/yellow]", "", "", "")
                continue
            if model.key in seen:
                t.add_row(tier, model.key, where, "[dim]tested above[/dim]", "", "", "")
                continue
            seen.add(model.key)
            res = _ping(gw, model)
            if res["ok"]:
                verdict = (
                    "[green]ok[/green]" if res["json_ok"] else "[yellow]answered, JSON off[/yellow]"
                )
                t.add_row(
                    tier,
                    model.key,
                    where,
                    f"{verdict} ({res['served_model'] or model.name})",
                    f"{res['latency_ms']} ms",
                    f"{res['tokens_in']}/{res['tokens_out']}"
                    + (
                        f" (+{res['reasoning_tokens']} reasoning)"
                        if res["reasoning_tokens"]
                        else ""
                    ),
                    f"{res['cost_inr']:.5f} / {res['list_cost_inr']:.5f}",
                )
                if record:
                    try:
                        with _system_conn() as conn:
                            gw.cost.record(
                                conn,
                                kind="llm",
                                provider=model.provider,
                                model=model.key,
                                tier=tier,
                                hosting_region=p.hosting.region,
                                tokens_in=res["tokens_in"],
                                tokens_out=res["tokens_out"],
                                priced=res["priced"],
                                compute_seconds=res["response"].compute_seconds,
                                latency_ms=res["latency_ms"],
                                tag="models test",
                            )
                    except DatabaseUnavailable:
                        ledger_notes.append("cost ledger not written: database is down")
            else:
                rc = 1
                t.add_row(
                    tier,
                    model.key,
                    where,
                    f"[red]{res['detail'][:90]}[/red]",
                    f"{res['latency_ms']} ms",
                    "",
                    "",
                )
    console.print(t)
    for n in sorted(set(ledger_notes)):
        console.print(f"[yellow]{n}[/yellow]")
    console.print(
        "Missing local models are reported, never mocked: `peopleos hardware pull` installs them."
    )
    raise typer.Exit(rc)


# ---------------------------------------------------------------------------------------- eval
def load_eval_sets(root: Path | None = None) -> list[dict[str, Any]]:
    root = root or (REPO_ROOT / "config" / "eval")
    sets: list[dict[str, Any]] = []
    for path in sorted(root.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        data["path"] = str(path)
        sets.append(data)
    return sets


def run_eval(
    gw: Any,
    eval_set: dict[str, Any],
    *,
    tier: str = "T1",
    limit: int = 0,
    model_key: str | None = None,
) -> dict[str, Any]:
    """Run one labelled set through the gateway, record calibration bins and an eval_run row."""
    from peopleos.kernel.errors import KernelError

    task = str(eval_set["task"])
    labels = list(eval_set.get("labels", []))
    instruction = str(eval_set.get("instruction", "")).strip()
    system_prompt = (
        f"{instruction}\n\nAllowed labels: {json.dumps(labels)}.\n"
        'Return {"label": <one allowed label>, "confidence": <0..1>, "reasoning": <one short sentence>}.'
    )
    examples = list(eval_set.get("examples", []))
    if limit:
        examples = examples[:limit]
    run_id = f"eval:{task}:{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}"
    pace = 60.0 / max(1, gw.config.budgets.hosted_requests_per_minute)
    per_model: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    only = [model_key] if model_key else None  # pin one model: no escalation, measure it alone
    for i, ex in enumerate(examples):
        with _system_conn() as conn:
            call = None
            for attempt in range(4):
                try:
                    call = gw.complete(
                        conn,
                        tier=tier,
                        purpose=f"eval:{task}",
                        system_prompt=system_prompt,
                        payload=ex["input"],
                        run_id=run_id,
                        calibration_task=task,
                        only_models=only,
                    )
                    break
                except KernelError as exc:
                    waits = [gw.rate_limited_for(p) for p in gw.providers]
                    if "429" in str(exc) and attempt < 3:
                        time.sleep(
                            min(max(waits + [pace]), 60.0)
                        )  # free tiers: wait out the window
                        continue
                    failures.append(f"#{i}: {exc}")
                    break
            if call is None:
                continue
            if not gw.config.is_local(gw.config.model(call.model_key)) and pace > 0:
                time.sleep(pace)  # stay under hosted_requests_per_minute
            parsed = call.parsed or {}
            predicted = str(parsed.get("label", "")).strip()
            try:
                conf = min(max(float(parsed.get("confidence", 0.0)), 0.0), 1.0)
            except (TypeError, ValueError):
                conf = 0.0
            correct = predicted == str(ex["label"])
            gw.calibrator.record(conn, call.model_key, task, conf, correct)
            stat = per_model.setdefault(
                call.model_key,
                {
                    "n": 0,
                    "correct": 0,
                    "latencies": [],
                    "cost_inr": 0.0,
                    "list_cost_inr": 0.0,
                    "provider": call.provider,
                    "wrong": [],
                },
            )
            stat["n"] += 1
            stat["correct"] += int(correct)
            stat["latencies"].append(call.latency_ms)
            stat["cost_inr"] += call.cost_inr
            stat["list_cost_inr"] += call.list_cost_inr
            if not correct:
                stat["wrong"].append(
                    {"i": i, "expected": ex["label"], "got": predicted, "confidence": conf}
                )
    results = []
    for key, s in per_model.items():
        lat = sorted(s["latencies"])
        p95 = lat[min(len(lat) - 1, int(round(0.95 * (len(lat) - 1))))] if lat else None
        row = {
            "task": task,
            "model_key": key,
            "provider": s["provider"],
            "n": s["n"],
            "correct": s["correct"],
            "accuracy": round(s["correct"] / s["n"], 4) if s["n"] else None,
            "mean_latency_ms": int(statistics.mean(lat)) if lat else None,
            "p95_latency_ms": p95,
            "cost_inr": round(s["cost_inr"], 6),
            "list_cost_inr": round(s["list_cost_inr"], 6),
            "wrong": s["wrong"][:20],
        }
        with _system_conn() as conn:
            conn.execute(
                """insert into eval_run(hardware_profile, tier, model_key, provider, task, n, correct, accuracy,
                                        mean_latency_ms, p95_latency_ms, cost_inr, list_cost_inr, details)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    gw.profile_key,
                    tier,
                    key,
                    s["provider"],
                    task,
                    row["n"],
                    row["correct"],
                    row["accuracy"],
                    row["mean_latency_ms"],
                    row["p95_latency_ms"],
                    row["cost_inr"],
                    row["list_cost_inr"],
                    __import__("psycopg").types.json.Jsonb(
                        {"wrong": row["wrong"], "run_id": run_id}
                    ),
                ),
            )
        results.append(row)
    return {
        "task": task,
        "run_id": run_id,
        "examples": len(examples),
        "results": results,
        "failures": failures,
    }


def _write_eval_accuracy(profile_key: str, values: dict[str, float | None]) -> None:
    from peopleos.kernel.models.config import PROFILES_PATH, clear_config_caches

    lines = PROFILES_PATH.read_text(encoding="utf-8").splitlines(keepends=True)
    in_block = False
    out: list[str] = []
    for line in lines:
        head = re.match(r"^  ([A-Za-z0-9_]+):\s*$", line)
        if head:
            in_block = head.group(1) == profile_key
        m = re.match(r"^(\s+eval_accuracy:\s*)\{([^}]*)\}(.*)$", line)
        if in_block and m:
            current = yaml.safe_load("{" + m.group(2) + "}") or {}
            current.update(values)
            body = ", ".join(f"{k}: {'null' if v is None else v}" for k, v in current.items())
            line = f"{m.group(1)}{{ {body} }}{m.group(3)}\n"
        out.append(line)
    PROFILES_PATH.write_text("".join(out), encoding="utf-8")
    clear_config_caches()


@models_app.command("eval")
def eval_command(
    task: str | None = typer.Option(
        None, "--task", help="only this task (file name stem or task id)"
    ),
    tier: str = typer.Option("T1", "--tier"),
    model: str | None = typer.Option(
        None, "--model", help="force one model key instead of the tier chain"
    ),
    limit: int = typer.Option(0, "--limit", help="only the first N examples per set"),
    write: bool = typer.Option(
        False, "--write", help="copy accuracy into config/hardware_profiles.yaml"
    ),
    profile: str | None = typer.Option(None, "--profile"),
) -> None:
    """Run the labelled synthetic eval sets (config/eval) through the gateway; records calibration."""
    gw = _gateway(profile)
    sets = [
        s for s in load_eval_sets() if not task or task in (s.get("task"), Path(s["path"]).stem)
    ]
    if not sets:
        console.print("[red]no eval set matched[/red]")
        raise typer.Exit(1)
    accuracy: dict[str, float | None] = {}
    for s in sets:
        console.print(
            f"running {s['task']} ({min(limit, len(s.get('examples', []))) if limit else len(s.get('examples', []))} examples) ..."
        )
        out = run_eval(gw, s, tier=tier, limit=limit, model_key=model)
        t = Table(title=f"eval {out['task']} (run {out['run_id']})")
        for col in (
            "model",
            "n",
            "correct",
            "accuracy",
            "mean ms",
            "p95 ms",
            "INR paid",
            "INR list",
        ):
            t.add_column(col)
        for r in out["results"]:
            t.add_row(
                r["model_key"],
                str(r["n"]),
                str(r["correct"]),
                f"{r['accuracy']:.2%}" if r["accuracy"] is not None else "-",
                str(r["mean_latency_ms"]),
                str(r["p95_latency_ms"]),
                f"{r['cost_inr']:.5f}",
                f"{r['list_cost_inr']:.5f}",
            )
        console.print(t)
        for f in out["failures"][:5]:
            console.print(f"[yellow]{f}[/yellow]")
        if out["results"]:
            primary = out["results"][0]
            accuracy[out["task"]] = primary["accuracy"]
            for w in primary["wrong"][:5]:
                console.print(
                    f"  wrong #{w['i']}: expected {w['expected']}, got {w['got']!r} at confidence {w['confidence']:.2f}"
                )
    if write and accuracy:
        _write_eval_accuracy(gw.profile_key, accuracy)
        console.print(f"eval_accuracy written for profile {gw.profile_key}: {accuracy}")


# ------------------------------------------------------------------------------------- payloads
@models_app.command("payloads")
def payloads(
    run_id: str | None = typer.Option(None, "--run"),
    limit: int = typer.Option(20, "--limit"),
    show: int | None = typer.Option(None, "--id", help="print one payload in full"),
) -> None:
    """ "What did the model see": the exact masked payload per call, with hosting and cost."""
    with _system_conn() as conn:
        if show is not None:
            row = conn.execute("select * from model_payload_log where id = %s", (show,)).fetchone()
            if not row:
                console.print("[red]no such payload[/red]")
                raise typer.Exit(1)
            console.print(
                f"[bold]payload {row['id']}[/bold] {row['ts']:%Y-%m-%d %H:%M:%S} run={row['run_id']} agent={row['agent_id']} purpose={row['purpose']}"
            )
            console.print(
                f"model: {row['provider']}/{row['model']} tier {row['tier']} hosted in {row['hosting_region']} ({row['hosting_location']})"
            )
            console.print(f"fields sent: {row['fields_sent']}")
            console.print(f"fields dropped: {row['fields_dropped']}")
            console.print(f"masked entities: {row['masked_entities']}")
            console.print("[bold]exactly what the model saw:[/bold]")
            console.print(row["masked_payload"], markup=False, highlight=False)
            console.print("[bold]response summary:[/bold]")
            console.print(row["response_summary"], markup=False, highlight=False)
            return
        rows = conn.execute(
            """select id, ts, run_id, agent_id, tier, provider, model, hosting_region, purpose, tokens_in, tokens_out, cost_inr,
                      jsonb_array_length(fields_dropped) as dropped
                 from model_payload_log where (%s::text is null or run_id = %s) order by id desc limit %s""",
            (run_id, run_id, limit),
        ).fetchall()
    t = Table(title="model payload log (newest first)")
    for col in (
        "id",
        "time",
        "run",
        "agent",
        "tier",
        "model",
        "where",
        "purpose",
        "tok in/out",
        "dropped",
        "INR",
    ):
        t.add_column(col)
    for r in rows:
        t.add_row(
            str(r["id"]),
            f"{r['ts']:%m-%d %H:%M}",
            (r["run_id"] or "")[:14],
            (r["agent_id"] or "")[:18],
            r["tier"] or "",
            r["model"],
            r["hosting_region"] or "",
            (r["purpose"] or "")[:24],
            f"{r['tokens_in']}/{r['tokens_out']}",
            str(r["dropped"]),
            f"{float(r['cost_inr'] or 0):.5f}",
        )
    console.print(t)
    console.print("`peopleos models payloads --id N` prints one payload in full.")


# ---------------------------------------------------------------------------------------- costs
@models_app.command("costs")
def costs(since_days: int = typer.Option(7, "--since-days")) -> None:
    """Measured spend: totals, by model, and INR per completed workflow run."""
    from peopleos.kernel.models.cost import CostMeter

    gw = _gateway()
    with _system_conn() as conn:
        s = CostMeter.summary(conn, since_days)
        today = CostMeter.hosted_list_cost_today(conn)
    tot = s["totals"]
    console.print(
        f"last {since_days} days: {tot['calls']} calls ({tot['errors']} errors, {tot['retries']} retries), "
        f"{tot['tokens_in']} in / {tot['tokens_out']} out tokens, paid {tot['cost_inr']:.4f} INR, "
        f"list {tot['list_cost_inr']:.4f} INR, free-tier credits {tot['credits_used_usd']:.5f} USD, "
        f"local compute {tot['compute_seconds']:.1f} s"
    )
    console.print(
        f"hosted today (list): {today:.4f} INR of the {gw.config.budgets.daily_hosted_budget_inr:.2f} INR daily budget"
    )
    t = Table(title="by model")
    for col in (
        "provider",
        "model",
        "tier",
        "where",
        "calls",
        "errors",
        "tok in/out",
        "INR paid",
        "INR list",
        "avg ms",
    ):
        t.add_column(col)
    for r in s["by_model"]:
        t.add_row(
            r["provider"],
            r["model"],
            r["tier"] or "",
            r["hosting_region"] or "",
            str(r["calls"]),
            str(r["errors"]),
            f"{r['tokens_in']}/{r['tokens_out']}",
            f"{r['cost_inr']:.4f}",
            f"{r['list_cost_inr']:.4f}",
            f"{r['avg_latency_ms']:.0f}",
        )
    console.print(t)
    t2 = Table(title="per workflow (measured on real runs)")
    for col in ("workflow", "runs", "completed", "INR per completed run", "INR total", "INR list"):
        t2.add_column(col)
    for r in s["per_workflow"]:
        t2.add_row(
            r["workflow_id"],
            str(r["runs"]),
            str(r["completed"]),
            f"{r['avg_cost_inr']:.4f}",
            f"{r['total_cost_inr']:.4f}",
            f"{r['list_cost_inr']:.4f}",
        )
    console.print(t2)


@models_app.command("calibration")
def calibration(model: str = typer.Argument(...), task: str = typer.Argument(...)) -> None:
    """Show the measured calibration curve for a model and task."""
    gw = _gateway()
    with _system_conn() as conn:
        curve = gw.calibrator.curve(conn, model, task)
    console.print(
        f"{model} / {task}: {curve['samples']} samples, calibrated={curve['calibrated']}, ECE={curve['expected_calibration_error']}"
    )
    t = Table()
    for col in ("confidence bin", "n", "measured accuracy"):
        t.add_column(col)
    for b in curve["bins"]:
        t.add_row(
            f"{b['lo']:.1f}-{b['hi']:.1f}",
            str(b["n"]),
            "-" if b["accuracy"] is None else f"{b['accuracy']:.2f}",
        )
    console.print(t)


@models_app.command("rules-only")
def rules_only(
    state: str = typer.Argument("status", help="on | off | status"),
    reason: str = typer.Option("", "--reason"),
) -> None:
    """Rules-only mode: no model is called; every agent step goes to a human. Audited."""
    gw = _gateway()
    with _system_conn() as conn:
        if state in ("on", "off"):
            gw.set_rules_only(conn, state == "on", by="cli", reason=reason)
        elif state != "status":
            console.print("[red]use on, off or status[/red]")
            raise typer.Exit(2)
        current = gw.rules_only(conn)
    console.print(
        f"rules-only mode is [bold]{'ON' if current else 'off'}[/bold]"
        + (" (forced by MODELS_RULES_ONLY in .env)" if gw.settings.models_rules_only else "")
    )


# ---------------------------------------------------------------------------------- plan / apply
def _plan_table(items: list[Any], *, with_done: bool) -> Table:
    t = Table(title="plan" if not with_done else "applied")
    cols = ["action", "model / setting", "detail", "size"] + (["result"] if with_done else [])
    for col in cols:
        t.add_column(col)
    for i in items:
        detail = i.detail + (f" [yellow](blocked: {i.blocked})[/yellow]" if i.blocked else "")
        row = [i.kind, i.subject, detail, f"{i.size_gb:g} GB" if i.size_gb else ""]
        if with_done:
            row.append(i.done)
        t.add_row(*row)
    return t


@models_app.command("plan")
def plan_cmd(
    as_json: bool = typer.Option(False, "--json", help="machine-readable output"),
) -> None:
    """What config/models.local.yaml changes on top of config/models.yaml and what `apply` would
    do about it (downloads with sizes, keys that are missing). Nothing is changed."""
    from peopleos.kernel.models.admin import snapshot

    gw = _gateway()
    snap = snapshot(gw)
    if as_json:
        console.print_json(
            json.dumps(
                {
                    "local_file": gw.config.local_path,
                    "overrides": gw.config.local_overrides,
                    "plan": [i.as_dict() for i in snap.plan],
                    "disk_free_gb": snap.specs.disk_free_gb,
                }
            )
        )
        return
    console.print(
        f"local file: {gw.config.local_path} "
        f"({'present' if gw.config.local_overrides else 'absent or empty'})"
    )
    if not snap.plan:
        console.print("[green]nothing to do[/green]: the running set matches the files")
        return
    console.print(_plan_table(snap.plan, with_done=False))
    pulls = [i for i in snap.plan if i.kind == "pull" and not i.blocked]
    if pulls:
        total = sum(i.size_gb or 0 for i in pulls)
        console.print(
            f"downloads: {len(pulls)}, about {total:g} GB; disk free {snap.specs.disk_free_gb} GB"
        )


@models_app.command("apply")
def apply_cmd(
    yes: bool = typer.Option(False, "--yes", "-y", help="skip the download confirmation"),
) -> None:
    """Make the running system match the files: pull missing local models that fit (size printed,
    disk checked, vetted licences only), test enabled hosted keys with one token, reload the pool.
    Idempotent: run it twice and the second run finds nothing to do. Audited."""
    from peopleos.kernel.errors import DatabaseUnavailable
    from peopleos.kernel.models.admin import apply, snapshot

    gw = _gateway()
    snap = snapshot(gw)
    if not snap.plan:
        console.print("[green]nothing to do[/green]: the running set matches the files")
        return
    console.print(_plan_table(snap.plan, with_done=False))
    pulls = [i for i in snap.plan if i.kind == "pull" and not i.blocked]
    if pulls:
        total = sum(i.size_gb or 0 for i in pulls)
        console.print(
            f"about to download {len(pulls)} model(s), about {total:g} GB; "
            f"disk free {snap.specs.disk_free_gb} GB"
        )
        if not yes and not typer.confirm("Continue?", default=False):
            raise typer.Exit(1)
    last: dict[str, int] = {}

    def progress(key: str, ev: Any) -> None:
        total_b = ev.get("total") or 0
        if total_b:
            bucket = int((ev.get("completed") or 0) * 10 / total_b)
            if bucket != last.get(key):
                console.print(f"  {key}: {ev.get('status', '')} {bucket * 10}%")
                last[key] = bucket

    try:
        with _system_conn() as conn:
            items = apply(gw, conn, actor="cli", snap=snap, progress=progress)
    except DatabaseUnavailable:
        items = apply(gw, None, actor="cli", snap=snap, progress=progress)
        console.print("[yellow]database down: applied without an audit row[/yellow]")
    console.print(_plan_table(items, with_done=True))
    console.print("pool reloaded here; the API and worker pick the change up within 30 s")


key_app = typer.Typer(
    help="Provider API keys: stored in .env, tested, never shown.", no_args_is_help=True
)
models_app.add_typer(key_app, name="key")


@key_app.command("set")
def key_set(
    name: str = typer.Argument(..., help="environment variable, e.g. GROQ_API_KEY"),
    from_stdin: bool = typer.Option(False, "--stdin", help="read the key from standard input"),
    validate: bool = typer.Option(
        True, "--validate/--no-validate", help="one-token test call before storing"
    ),
) -> None:
    """Store a hosted provider's key in .env after a one-token test call. The value is read from a
    hidden prompt (or --stdin), never echoed, never logged and never written to the audit log."""
    import sys

    from peopleos.kernel.errors import ConfigError, DatabaseUnavailable
    from peopleos.kernel.models.admin import set_key

    value = sys.stdin.readline().strip() if from_stdin else typer.prompt(f"{name}", hide_input=True)
    gw = _gateway()
    try:
        try:
            with _system_conn() as conn:
                result = set_key(gw, conn, name, value, actor="cli", validate=validate)
        except DatabaseUnavailable:
            result = set_key(gw, None, name, value, actor="cli", validate=validate)
    except ConfigError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from None
    if result.get("validated") is False:
        console.print(f"[red]not stored:[/red] the test call failed: {result['detail']}")
        raise typer.Exit(1)
    console.print(
        f"[green]{name} stored[/green] for {', '.join(result['providers'])}"
        + (f" (test call ok: {result['detail']})" if result.get("validated") else "")
        + "; the API and worker pick it up within 30 s"
    )


@key_app.command("status")
def key_status_cmd() -> None:
    """Which providers have a key present (names of variables only, never values)."""
    from peopleos.kernel.models.gateway import provider_env
    from peopleos.kernel.models.keys import key_status

    gw = _gateway()
    status = key_status(gw.config, provider_env(gw.settings))
    t = Table(title="provider keys (.env)")
    for col in ("provider", "variable(s)", "present"):
        t.add_column(col)
    for name, st in status.items():
        if not st["needs_key"]:
            t.add_row(name, "-", "[dim]no key needed[/dim]")
            continue
        t.add_row(
            name,
            ", ".join(st["env"]),
            "[green]yes[/green] (" + ", ".join(st["present_vars"]) + ")"
            if st["present"]
            else "[red]missing[/red]",
        )
    console.print(t)


def register(app: typer.Typer) -> None:
    app.add_typer(models_app, name="models")
