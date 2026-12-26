"""`peopleos benchmark`: measured cost and impact from real runs on synthetic data."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, cast

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(
    help="Benchmark harness: run, show and list measured results.", no_args_is_help=True
)
console = Console()


@app.command("run")
def run(
    onboarding: int | None = typer.Option(
        None, help="onboarding journeys (default from config/benchmark.yaml)"
    ),
    exit_: int | None = typer.Option(None, "--exit", help="resignations"),
    leave: int | None = typer.Option(None, help="leave requests"),
    helpdesk: int | None = typer.Option(None, help="helpdesk questions"),
    fault_rate: float | None = typer.Option(
        None, help="injected fault share (connectors and models)"
    ),
    scripted: bool = typer.Option(
        False, help="scripted model provider: zero model cost, deterministic"
    ),
    seed: int | None = typer.Option(None, help="random seed"),
    tag: str | None = typer.Option(None, help="name for this run (default: timestamp)"),
    scale: float = typer.Option(
        1.0, help="multiply every size by this (0.1 = a tenth of the published run)"
    ),
) -> None:
    """Drive the four workflow families at volume and measure them from the ledger."""
    from starlette.testclient import TestClient

    import mocks.app as mocks
    from peopleos.benchmark.harness import Harness, load_config, persist, summary_lines
    from peopleos.kernel.bootstrap import build_kernel
    from peopleos.kernel.models.agent_runner import GatewayAgentRunner
    from peopleos.settings import get_settings

    settings = get_settings()
    cfg = load_config()
    sizes = dict(cfg.get("sizes", {}))
    for name, val in (
        ("onboarding", onboarding),
        ("exit", exit_),
        ("leave", leave),
        ("helpdesk", helpdesk),
    ):
        if val is not None:
            sizes[name] = val
    sizes = {k: max(0, int(round(v * scale))) for k, v in sizes.items()}
    rate = float(cfg.get("fault_rate", 0.1)) if fault_rate is None else fault_rate
    seed_v = int(cfg.get("seed", 42)) if seed is None else seed
    tag_v = tag or time.strftime("bench-%Y%m%d-%H%M%S")
    mocks_client = TestClient(mocks.app)
    mocks_client.post("/_reset")
    gateway, injectors = _gateway(settings, scripted, rate, seed_v)
    k = build_kernel(
        settings=settings,
        http_client=cast(Any, mocks_client),
        worker_id="benchmark",
        gateway=gateway,
    )
    k.engine.agent_runner = GatewayAgentRunner(gateway)
    console.print(
        f"[bold]benchmark {tag_v}[/bold]  sizes={sizes}  fault_rate={rate}  scripted={scripted}  profile={settings.hardware_profile}"
    )
    if not scripted:
        console.print(
            "[yellow]real model providers: this spends tokens on the configured tiers and takes a while[/yellow]"
        )
    h = Harness(
        k,
        config=cfg,
        sizes=sizes,
        fault_rate=rate,
        seed=seed_v,
        tag=tag_v,
        password=settings.demo_password,
        mocks_module=mocks,
        scripted=scripted,
        echo=lambda m: console.print(m),
        model_fault_injectors=injectors,
    )
    results = h.run()
    out = persist(k, results, cfg)
    for line in summary_lines(results):
        console.print(line)
    console.print(f"results: {out}  (and table benchmark_run, tag {tag_v})")


def _gateway(settings: Any, scripted: bool, rate: float, seed: int) -> tuple[Any, list[Any]]:
    import random

    from peopleos.benchmark.harness import FaultyProvider
    from peopleos.kernel.crypto.envelope import get_envelope
    from peopleos.kernel.models.config import load_models_config
    from peopleos.kernel.models.gateway import build_gateway, build_providers, provider_env
    from peopleos.kernel.models.providers import ModelProvider
    from peopleos.kernel.pdp.governance import Governance

    cfg = load_models_config().model_copy(deep=True)
    rng = random.Random(seed)
    if scripted:
        from peopleos.kernel.models.fake import RoutingFakeProvider

        providers: dict[str, ModelProvider] = {
            name: RoutingFakeProvider(
                name,
                p,
                fail_rate=rate,
                seed=seed,
                installed=["qwen2.5:1.5b"] if name == "ollama" else None,
            )
            for name, p in cfg.providers.items()
        }
        injectors = []
    else:
        real = build_providers(cfg, env=provider_env(settings), client=None)
        injectors = [FaultyProvider(p, rate, rng) for p in real.values()]
        providers = {i.name: cast(ModelProvider, i) for i in injectors}
    gw = build_gateway(
        settings,
        Governance.load(),
        providers=providers,
        envelope=get_envelope(),
        config=cfg,
        hardware_profile=settings.hardware_profile,
    )
    return gw, injectors


@app.command("show")
def show(tag: str | None = typer.Argument(None, help="benchmark tag (default: latest)")) -> None:
    """Print the stored results of a benchmark run."""
    from peopleos.benchmark.harness import summary_lines
    from peopleos.kernel.db import DbContext, get_db

    with get_db().tx(ctx=DbContext.system()) as conn:
        if tag:
            row = conn.execute(
                "select results from benchmark_run where tag = %s", (tag,)
            ).fetchone()
        else:
            row = conn.execute(
                "select results from benchmark_run order by started_at desc limit 1"
            ).fetchone()
    if row is None:
        console.print(
            "no benchmark stored yet; run `peopleos benchmark run --scripted --scale 0.05` first"
        )
        raise typer.Exit(1)
    for line in summary_lines(row["results"]):
        console.print(line)


@app.command("list")
def list_runs() -> None:
    """Stored benchmark runs."""
    from peopleos.kernel.db import DbContext, get_db

    t = Table("tag", "started", "profile", "scripted", "faults", "sizes", "git")
    with get_db().tx(ctx=DbContext.system()) as conn:
        rows = conn.execute(
            "select tag, started_at, hardware_profile, scripted, fault_rate, sizes, git_sha from benchmark_run order by started_at desc"
        ).fetchall()
    for r in rows:
        t.add_row(
            r["tag"],
            str(r["started_at"])[:19],
            r["hardware_profile"] or "",
            str(r["scripted"]),
            str(r["fault_rate"]),
            json.dumps(r["sizes"]),
            r["git_sha"] or "",
        )
    console.print(t)


@app.command("export")
def export(tag: str, out: Path = typer.Option(Path("private/benchmarks/export.json"))) -> None:
    """Write one run's results to a JSON file."""
    from peopleos.kernel.db import DbContext, get_db

    with get_db().tx(ctx=DbContext.system()) as conn:
        row = conn.execute("select results from benchmark_run where tag = %s", (tag,)).fetchone()
    if row is None:
        raise typer.Exit(1)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(row["results"], indent=2), encoding="utf-8")
    console.print(f"wrote {out}")


def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name="benchmark")
