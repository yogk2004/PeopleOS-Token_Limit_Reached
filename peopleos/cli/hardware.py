"""`peopleos hardware show|check|plan|set|pull`: what this machine is and which local models fit it,
measured where possible and labelled estimated elsewhere."""

from __future__ import annotations

import json
import platform
import re
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

from peopleos.kernel.hardware import MachineSpecs
from peopleos.settings import REPO_ROOT, get_settings

hardware_app = typer.Typer(
    help="Hardware profiles: show, check this machine, set the active one, pull local models.",
    no_args_is_help=True,
)
console = Console()


def _configs() -> tuple[Any, Any]:
    from peopleos.kernel.models.config import load_hardware_profiles, load_models_config

    return load_models_config(), load_hardware_profiles()


def _ollama() -> Any:
    from peopleos.kernel.models.config import load_models_config
    from peopleos.kernel.models.gateway import provider_env
    from peopleos.kernel.models.providers import OllamaProvider

    cfg = load_models_config()
    return OllamaProvider("ollama", cfg.providers["ollama"], env=provider_env(get_settings()))


def measure(
    profile_key: str,
    *,
    measure_models: bool = False,
    specs: MachineSpecs | None = None,
    measured: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Collect RAM, GPU, CPU, disk, Ollama and model facts for a profile; classify every local
    model in the catalogue and, when asked, measure the installed runnable ones with one short
    call each (else reuse `measured` figures from an earlier check, so a speed stays labelled
    measured). Reads only; changes nothing. `specs` may be injected (tests, what-if)."""
    from peopleos.kernel.hardware import classify, measure_model

    cfg, profiles = _configs()
    profile = profiles.get(profile_key)
    specs = specs or MachineSpecs.live()
    ollama = _ollama()
    health = ollama.health()
    installed = {m["name"] for m in (ollama.installed_models() if health.get("ok") else [])}
    wanted = [cfg.model(k) for k in profile.local_models]
    missing = [
        {"key": m.key, "name": m.name, "approx_download_gb": m.approx_download_gb}
        for m in wanted
        if m.name not in installed
    ]
    local_models = [m for m in cfg.models.values() if cfg.is_local(m)]
    measured = dict(measured or {})
    if measure_models and health.get("ok"):
        for m in local_models:
            if m.name in installed and classify(m, specs, installed, ollama_ok=True).runnable:
                measured[m.key] = measure_model(ollama, m)
    # A what-if (injected specs) asks whether the models would fit, so it assumes Ollama is up;
    # a real machine without Ollama cannot run any of them, and the reason says so.
    ollama_ok = bool(health.get("ok")) or specs.source == "injected"
    fits = [
        classify(m, specs, installed, measured=measured.get(m.key), ollama_ok=ollama_ok)
        for m in local_models
    ]
    model_ram = float(profile.expected_ram_gb.get("ollama_model", 0))
    available = specs.ram_available_gb or 0.0
    if not health.get("ok"):
        verdict = "ollama-unreachable"
    elif missing:
        verdict = "models-missing"
    elif model_ram > available:
        verdict = "tight-memory"
    else:
        verdict = "ok"
    gpu = (
        {
            "name": specs.gpu_name,
            "vram_total_gb": specs.vram_total_gb,
            "vram_used_gb": specs.vram_used_gb,
        }
        if specs.vram_total_gb
        else None
    )
    return {
        "profile": profile_key,
        "host_os": specs.host_os or f"{platform.system()} {platform.release()}",
        "cpus": specs.cpus,
        "cpu_name": specs.cpu_name,
        "ram_total_gb": specs.ram_total_gb,
        "ram_available_gb": specs.ram_available_gb,
        "gpu": gpu,
        "disk_free_gb": specs.disk_free_gb,
        "disk_total_gb": specs.disk_total_gb,
        "ollama": health,
        "models_installed": sorted(installed),
        "models_missing": missing,
        "models": [f.as_dict() for f in fits],
        "measured": sorted(measured),
        "specs": specs.as_dict(),
        "expected_total_ram_gb": profile.expected_total_ram_gb,
        "expected_model_ram_gb": model_ram,
        "expected_vram_gb": profile.expected_vram_gb,
        "verdict": verdict,
    }


def _record(m: dict[str, Any]) -> str:
    from psycopg.types.json import Jsonb

    from peopleos.kernel.db import DbContext, get_db
    from peopleos.kernel.errors import DatabaseUnavailable

    try:
        with get_db().tx(ctx=DbContext.system()) as conn:
            conn.execute(
                """insert into hardware_measurement(profile, host_os, ram_total_gb, ram_available_gb, vram_total_gb,
                       vram_used_gb, ollama_version, models_installed, models_missing, verdict, details)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    m["profile"],
                    m["host_os"],
                    m["ram_total_gb"],
                    m["ram_available_gb"],
                    (m["gpu"] or {}).get("vram_total_gb"),
                    (m["gpu"] or {}).get("vram_used_gb"),
                    m["ollama"].get("version"),
                    Jsonb(m["models_installed"]),
                    Jsonb(m["models_missing"]),
                    m["verdict"],
                    Jsonb(
                        {
                            "cpus": m["cpus"],
                            "cpu_name": m.get("cpu_name"),
                            "gpu": m["gpu"],
                            "ollama_ok": m["ollama"].get("ok"),
                            "disk_free_gb": m.get("disk_free_gb"),
                            "disk_total_gb": m.get("disk_total_gb"),
                            "specs": m.get("specs"),
                            "models": m.get("models", []),
                            "measured": m.get("measured", []),
                        }
                    ),
                ),
            )
        return "recorded in hardware_measurement"
    except DatabaseUnavailable:
        return "not recorded (database is down: `docker compose up -d db`)"


def _write_measured(profile_key: str, ram_gb: float, vram_gb: float | None) -> None:
    """Line-based edit so the YAML comments survive."""
    from peopleos.kernel.models.config import PROFILES_PATH, clear_config_caches

    lines = PROFILES_PATH.read_text(encoding="utf-8").splitlines(keepends=True)
    in_block = False
    out: list[str] = []
    for line in lines:
        head = re.match(r"^  ([A-Za-z0-9_]+):\s*$", line)
        if head:
            in_block = head.group(1) == profile_key
        if in_block and re.match(r"^\s+measured_ram_gb:", line):
            line = f"    measured_ram_gb: {ram_gb}\n"
        elif in_block and re.match(r"^\s+measured_vram_gb:", line):
            line = f"    measured_vram_gb: {'null' if vram_gb is None else vram_gb}\n"
        out.append(line)
    PROFILES_PATH.write_text("".join(out), encoding="utf-8")
    clear_config_caches()


@hardware_app.command("show")
def show() -> None:
    """List the profiles, their expected and measured footprint, and which one is active."""
    cfg, profiles = _configs()
    s = get_settings()
    t = Table(
        title=f"Hardware profiles (active: {s.hardware_profile}, default: {profiles.default})"
    )
    for col in (
        "profile",
        "local T1 model",
        "quant",
        "RAM GB exp/meas",
        "VRAM GB exp/meas",
        "conc.",
        "hosted tiers",
        "eval accuracy",
    ):
        t.add_column(col)
    for key, p in profiles.profiles.items():
        mark = "* " if key == s.hardware_profile else "  "
        meas_ram = "-" if p.measured_ram_gb is None else f"{p.measured_ram_gb:.1f}"
        meas_vram = "-" if p.measured_vram_gb is None else f"{p.measured_vram_gb:.1f}"
        t.add_row(
            mark + key,
            cfg.model(p.local_t1).name,
            p.quantisation,
            f"{p.expected_total_ram_gb:.1f} / {meas_ram}",
            f"{p.expected_vram_gb or 0:.1f} / {meas_vram}",
            str(p.concurrency_limit),
            ",".join(p.hosted_tiers),
            ", ".join(f"{k}={'?' if v is None else v}" for k, v in p.eval_accuracy.items()),
        )
    console.print(t)
    console.print(
        "* = active (HARDWARE_PROFILE in .env). `peopleos hardware check` measures this machine; "
        "`peopleos hardware set <profile>` switches."
    )


@hardware_app.command("check")
def check(
    profile: str | None = typer.Option(
        None, "--profile", "-p", help="profile to check (default: active)"
    ),
    write: bool = typer.Option(
        False, "--write", help="copy measured RAM/VRAM into config/hardware_profiles.yaml"
    ),
    record: bool = typer.Option(
        True, "--record/--no-record", help="store the measurement in the database"
    ),
    measure_models: bool = typer.Option(
        True,
        "--measure/--no-measure",
        help="load each installed runnable model once and time one short answer",
    ),
    as_json: bool = typer.Option(False, "--json", help="machine-readable output"),
) -> None:
    """Measure this machine against a profile: RAM, GPU, CPU, disk, Ollama, installed models and
    what every local model in the catalogue is here (installed, downloadable, cannot run)."""
    key = profile or get_settings().hardware_profile
    m = measure(key, measure_models=measure_models)
    note = _record(m) if record else "not recorded (--no-record)"
    if write:
        _write_measured(key, m["ram_total_gb"], (m["gpu"] or {}).get("vram_total_gb"))
        note += "; measured values written to config/hardware_profiles.yaml"
    if as_json:
        console.print_json(json.dumps({**m, "note": note}))
    else:
        t = Table(title=f"hardware check: profile {key}")
        t.add_column("check")
        t.add_column("result")
        t.add_row(
            "host", f"{m['host_os']}, {m['cpus']} CPUs ({m.get('cpu_name') or 'unknown CPU'})"
        )
        t.add_row("RAM", f"{m['ram_total_gb']} GB total, {m['ram_available_gb']} GB available now")
        t.add_row(
            "disk",
            f"{m['disk_free_gb']} GB free of {m['disk_total_gb']} GB where Ollama keeps its weights"
            if m.get("disk_free_gb") is not None
            else "not readable",
        )
        gpu = m["gpu"]
        t.add_row(
            "GPU",
            f"{gpu['name']}: {gpu['vram_total_gb']} GB VRAM ({gpu['vram_used_gb']} GB used)"
            if gpu
            else "none detected (nvidia-smi not found): CPU inference",
        )
        oll = m["ollama"]
        t.add_row(
            "Ollama",
            f"version {oll.get('version')} at {oll.get('base_url')}"
            if oll.get("ok")
            else f"[red]{oll.get('detail')}[/red]",
        )
        t.add_row("installed models", ", ".join(m["models_installed"]) or "none")
        t.add_row(
            "profile needs",
            ", ".join(
                f"{x['name']} (~{x['approx_download_gb']} GB download) [red]missing[/red]"
                for x in m["models_missing"]
            )
            or "all local models installed",
        )
        t.add_row(
            "memory budget",
            f"profile expects {m['expected_total_ram_gb']} GB for the whole stack "
            f"({m['expected_model_ram_gb']} GB for the model); {m['ram_available_gb']} GB is free now",
        )
        colour = {"ok": "green", "tight-memory": "yellow", "models-missing": "yellow"}.get(
            m["verdict"], "red"
        )
        t.add_row("verdict", f"[{colour}]{m['verdict']}[/{colour}]")
        console.print(t)
        console.print(_fit_table(m))
        console.print(note)
        if m["verdict"] == "models-missing":
            console.print(
                "Run [bold]peopleos hardware pull[/bold] to download the missing model(s). Until then T1 falls over to hosted models (demo only)."
            )
        elif m["verdict"] == "tight-memory":
            console.print(
                "Close other applications or pick a smaller profile; the model may swap or be evicted."
            )
        elif m["verdict"] == "ollama-unreachable":
            console.print(
                "Start Ollama (https://ollama.com) or set OLLAMA_BASE_URL. Hosted failover still works for T1 in demo mode."
            )
    if m["verdict"] in ("models-missing", "ollama-unreachable"):
        raise typer.Exit(1)


def _fit_table(m: dict[str, Any]) -> Table:
    """Every local model in the catalogue and what it is on this machine."""
    t = Table(title="local models on this machine")
    for col in ("model", "status", "speed", "RAM need", "download", "licence", "why"):
        t.add_column(col)
    colour = {"installed": "green", "downloadable": "yellow", "cannot_run": "red"}
    for f in m.get("models", []):
        if f.get("tokens_per_s") is not None:
            speed = f"{f['tokens_per_s']:g} tok/s ({f['speed_source']})"
            if f["speed_source"] == "measured":
                if f.get("first_token_s") is not None:
                    speed += f", first token {f['first_token_s']:g} s incl. load"
                if f.get("peak_ram_gb") is not None:
                    speed += f", peak RAM {f['peak_ram_gb']:g} GB"
        else:
            speed = "-"
        t.add_row(
            f["key"],
            f"[{colour.get(f['status'], 'white')}]{f['status']}[/{colour.get(f['status'], 'white')}]"
            + (" (borderline)" if f.get("borderline") else ""),
            speed,
            f"{f['ram_needed_gb']:g} GB" if f.get("ram_needed_gb") else "?",
            f"{f['download_gb']:g} GB" if f.get("download_gb") else "-",
            (f.get("licence") or "?") + (" (vetted)" if f.get("licence_vetted") else ""),
            f["reason"],
        )
    return t


@hardware_app.command("plan")
def plan(
    profile: str | None = typer.Option(None, "--profile", "-p"),
    ram_gb: float | None = typer.Option(
        None, "--ram-gb", help="what-if: pretend this much RAM in total"
    ),
    vram_gb: float | None = typer.Option(None, "--vram-gb", help="what-if: pretend this much VRAM"),
    as_json: bool = typer.Option(False, "--json", help="machine-readable output"),
) -> None:
    """What fits here and who the router would pick now, without changing anything. With
    --ram-gb/--vram-gb the figures are injected (a what-if), say so, and assume Ollama is up."""
    from peopleos.kernel.errors import DatabaseUnavailable
    from peopleos.kernel.models.admin import (
        choices,
        latest_measurement,
        measured_speeds,
        snapshot,
    )
    from peopleos.kernel.models.gateway import build_gateway

    key = profile or get_settings().hardware_profile
    specs = MachineSpecs.injected(ram_gb, vram_total_gb=vram_gb) if ram_gb else None
    gw = build_gateway(hardware_profile=key)
    # Speeds measured by an earlier `hardware check`, measured capability and latency all live in
    # the database; without it the estimates and priors stand and say so.
    measured: dict[str, Any] = {}
    try:
        from peopleos.kernel.db import DbContext, get_db

        with get_db().tx(ctx=DbContext.system()) as conn:
            measured = measured_speeds(latest_measurement(conn))
    except DatabaseUnavailable:
        pass
    m = measure(key, specs=specs, measured=measured)
    snap = snapshot(gw, specs=specs or MachineSpecs.live(), measured=measured)
    try:
        with get_db().tx(ctx=DbContext.system()) as conn:
            gw.refresh_pool(conn, capacity=snap.capacity())
    except DatabaseUnavailable:
        gw.refresh_pool(capacity=snap.capacity())
    picks = choices(gw)
    if as_json:
        console.print_json(
            json.dumps({**m, "choices": picks, "apply_plan": [i.as_dict() for i in snap.plan]})
        )
        return
    console.print(
        f"[bold]machine[/bold] ({m['specs']['source']}): {m['ram_total_gb']} GB RAM, "
        f"{m['ram_available_gb']} GB free, VRAM {(m['gpu'] or {}).get('vram_total_gb') or 0} GB, "
        f"disk free {m['disk_free_gb']} GB; Ollama {'up' if m['ollama'].get('ok') else 'down'}"
    )
    console.print(_fit_table(m))
    t = Table(title="who would answer now")
    for col in ("task class", "tier", "chosen", "est INR per 1,000 calls", "why"):
        t.add_column(col)
    for c in picks:
        t.add_row(
            c["task_class"],
            c["tier"],
            c["chosen"] or "[red]nobody: a named human[/red]",
            f"{c['est_cost_inr_per_1000']:.2f}" if c["est_cost_inr_per_1000"] is not None else "-",
            c["reason"],
        )
    console.print(t)
    if snap.plan:
        console.print("[bold]`peopleos models apply` would:[/bold]")
        for i in snap.plan:
            flag = f" [yellow](blocked: {i.blocked})[/yellow]" if i.blocked else ""
            console.print(f"  - {i.kind} {i.subject}: {i.detail}{flag}")
    else:
        console.print(
            "`peopleos models apply` has nothing to do: the running set matches the files."
        )


@hardware_app.command("set")
def set_profile(
    profile: str = typer.Argument(..., help="ram_4gb | ram_8gb | ram_16gb"),
    env_file: Path = typer.Option(REPO_ROOT / ".env", "--env-file", hidden=True),
) -> None:
    """Make PROFILE the active profile by writing HARDWARE_PROFILE in .env (other lines untouched)."""
    _cfg, profiles = _configs()
    profiles.get(profile)  # raises ConfigError with the options when unknown
    lines = (
        env_file.read_text(encoding="utf-8").splitlines(keepends=True) if env_file.exists() else []
    )
    out: list[str] = []
    done = False
    for line in lines:
        if re.match(r"^\s*HARDWARE_PROFILE\s*=", line):
            out.append(f"HARDWARE_PROFILE={profile}\n")
            done = True
        else:
            out.append(line)
    if not done:
        if out and not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(f"HARDWARE_PROFILE={profile}\n")
    env_file.write_text("".join(out), encoding="utf-8")
    get_settings.cache_clear()
    console.print(
        f"[green]HARDWARE_PROFILE={profile}[/green] written to {env_file.name}. Restart the API and worker to apply it."
    )
    m = measure(profile)
    if m["models_missing"]:
        names = ", ".join(x["name"] for x in m["models_missing"])
        console.print(f"[yellow]not installed yet:[/yellow] {names}. Run `peopleos hardware pull`.")


@hardware_app.command("pull")
def pull(
    profile: str | None = typer.Option(None, "--profile", "-p"),
    yes: bool = typer.Option(False, "--yes", "-y", help="skip the confirmation"),
) -> None:
    """Download the local models a profile needs via Ollama. Asks first: downloads are large."""
    key = profile or get_settings().hardware_profile
    m = measure(key)
    if not m["ollama"].get("ok"):
        console.print(f"[red]Ollama is not reachable:[/red] {m['ollama'].get('detail')}")
        raise typer.Exit(1)
    missing = m["models_missing"]
    if not missing:
        console.print(f"[green]all local models for {key} are installed[/green]")
        return
    total = sum(float(x["approx_download_gb"] or 0) for x in missing)
    for x in missing:
        console.print(f"  {x['name']}  ~{x['approx_download_gb']} GB download")
    console.print(
        f"profile expects {m['expected_model_ram_gb']} GB RAM for the model; {m['ram_available_gb']} GB is free now"
    )
    if not yes and not typer.confirm(
        f"Download {len(missing)} model(s), about {total:.1f} GB?", default=False
    ):
        raise typer.Exit(1)
    ollama = _ollama()
    for x in missing:
        console.print(f"pulling {x['name']} ...")
        last: dict[str, Any] = {"bucket": -1, "status": ""}

        def progress(ev: dict[str, Any], last: dict[str, Any] = last) -> None:
            total_b = ev.get("total") or 0
            if total_b:
                bucket = int((ev.get("completed") or 0) * 10 / total_b)
                if bucket != last["bucket"]:
                    console.print(f"  {ev.get('status', '')} {bucket * 10}%")
                    last["bucket"] = bucket
            elif ev.get("status") and ev["status"] != last["status"]:
                console.print(f"  {ev['status']}")
                last["status"] = ev["status"]

        ollama.pull(x["name"], progress)
        console.print(f"[green]done[/green] {x['name']}")


def register(app: typer.Typer) -> None:
    app.add_typer(hardware_app, name="hardware")
