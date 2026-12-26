"""`peopleos hardware show|check|set|pull`: which local model fits this machine, measured."""

from __future__ import annotations

import json
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.table import Table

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


def gpu_info() -> dict[str, Any] | None:
    """NVIDIA only (nvidia-smi); other GPUs report None and the check falls back to RAM."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    name, total, used = [x.strip() for x in out.stdout.strip().splitlines()[0].split(",")[:3]]
    return {
        "name": name,
        "vram_total_gb": round(float(total) / 1024, 2),
        "vram_used_gb": round(float(used) / 1024, 2),
    }


def measure(profile_key: str) -> dict[str, Any]:
    """Collect RAM, GPU, Ollama and model facts for a profile. Reads only; changes nothing."""
    import psutil

    cfg, profiles = _configs()
    profile = profiles.get(profile_key)
    vm = psutil.virtual_memory()
    gpu = gpu_info()
    ollama = _ollama()
    health = ollama.health()
    installed = {m["name"] for m in (ollama.installed_models() if health.get("ok") else [])}
    wanted = [cfg.model(k) for k in profile.local_models]
    missing = [
        {"key": m.key, "name": m.name, "approx_download_gb": m.approx_download_gb}
        for m in wanted
        if m.name not in installed
    ]
    model_ram = float(profile.expected_ram_gb.get("ollama_model", 0))
    available = vm.available / 1e9
    if not health.get("ok"):
        verdict = "ollama-unreachable"
    elif missing:
        verdict = "models-missing"
    elif model_ram > available:
        verdict = "tight-memory"
    else:
        verdict = "ok"
    return {
        "profile": profile_key,
        "host_os": f"{platform.system()} {platform.release()}",
        "cpus": psutil.cpu_count(),
        "ram_total_gb": round(vm.total / 1e9, 2),
        "ram_available_gb": round(available, 2),
        "gpu": gpu,
        "ollama": health,
        "models_installed": sorted(installed),
        "models_missing": missing,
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
                    Jsonb({"cpus": m["cpus"], "gpu": m["gpu"], "ollama_ok": m["ollama"].get("ok")}),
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
    as_json: bool = typer.Option(False, "--json", help="machine-readable output"),
) -> None:
    """Measure this machine against a profile: RAM, GPU, Ollama, installed models, memory budget."""
    key = profile or get_settings().hardware_profile
    m = measure(key)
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
        t.add_row("host", f"{m['host_os']}, {m['cpus']} CPUs")
        t.add_row("RAM", f"{m['ram_total_gb']} GB total, {m['ram_available_gb']} GB available now")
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
