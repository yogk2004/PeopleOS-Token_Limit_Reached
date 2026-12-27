"""`peopleos`: the one entry point for developers (no `make` needed).

Groups (each `--help` lists its commands):
  up / down / doctor          local stack lifecycle and environment checks
  db migrate|status|reset     schema
  seed                        synthetic data
  company validate|generate   hierarchy and org files
  crypto rotate               key rotation
  audit verify                hash-chain verification
  test                        lint and the pytest suite
  run                         api, worker, mocks, web, channels
  hardware / models / rag     profiles, the model gateway, the handbook index
  policies                    rules: list, golden tests, explain
  channels                    identity links, outbox, replays
  new / pack / connector      scaffolding and checks for extensions
  scenarios                   the security scenarios with their tests
  privacy                     DSAR export, requests, erasure, retention
  docs                        link check and the private PDFs
  benchmark                   run, show and list measured results
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from peopleos.settings import REPO_ROOT, get_settings

app = typer.Typer(help="PeopleOS command line", no_args_is_help=True, rich_markup_mode="rich")
db_app = typer.Typer(help="Database schema commands", no_args_is_help=True)
company_app = typer.Typer(help="Company hierarchy and org files", no_args_is_help=True)
crypto_app = typer.Typer(help="Encryption keys", no_args_is_help=True)
audit_app = typer.Typer(help="Audit log", no_args_is_help=True)
app.add_typer(db_app, name="db")
app.add_typer(company_app, name="company")
app.add_typer(crypto_app, name="crypto")
app.add_typer(audit_app, name="audit")
console = Console()


def _port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _compose(*args: str, check: bool = True) -> int:
    cmd = ["docker", "compose", *args]
    console.print(f"[dim]$ {' '.join(cmd)}[/dim]")
    return subprocess.run(cmd, cwd=REPO_ROOT, check=check).returncode


# ---------------------------------------------------------------- stack lifecycle
@app.command()
def up(
    app_profile: bool = typer.Option(
        False, "--app", help="also run api, worker and web as containers"
    ),
    low_memory: bool = typer.Option(
        False, "--low-memory", help="start only the database (no mocks container)"
    ),
) -> None:
    """Start the local stack (db + mocks) after checking for port conflicts."""
    s = get_settings()
    if not (REPO_ROOT / ".env").exists():
        console.print("[red].env is missing.[/red] Copy .env.example to .env and fill it in.")
        raise typer.Exit(1)
    if _port_in_use(s.postgres_port):
        running = subprocess.run(
            ["docker", "ps", "--filter", "name=peopleos-db", "--format", "{{.Names}}"],
            capture_output=True,
            text=True,
        ).stdout.strip()
        if running != "peopleos-db":
            console.print(
                f"[red]Port {s.postgres_port} is already in use by something that is not peopleos-db.[/red]\n"
                "Set POSTGRES_PORT to a free port in .env (for example 5433) and run `peopleos up` again."
            )
            raise typer.Exit(2)
    services = ["db"] if low_memory else ["db", "mocks"]
    args = ["up", "-d", *services]
    if app_profile:
        args = ["--profile", "app", "up", "-d", "--build"]
    _compose(*args)
    console.print("[green]stack is up[/green]. Next: `peopleos db migrate` then `peopleos seed`.")


@app.command()
def down(
    volumes: bool = typer.Option(
        False, "--volumes", "-v", help="DELETE all data (the pgdata volume)"
    ),
) -> None:
    """Stop the local stack. With --volumes this deletes every database row."""
    if volumes:
        console.print(
            "[bold red]WARNING: --volumes deletes all data in the Postgres volume.[/bold red]"
        )
        if not typer.confirm("Continue?", default=False):
            raise typer.Exit(1)
        _compose("down", "-v")
    else:
        _compose("down")


@app.command()
def doctor() -> None:
    """Check the environment: .env, Docker, database, Ollama, ports."""
    s = get_settings()
    table = Table(title="peopleos doctor", show_lines=False)
    table.add_column("check")
    table.add_column("result")

    def row(name: str, ok: bool, detail: str) -> None:
        table.add_row(name, ("[green]ok[/green] " if ok else "[red]FAIL[/red] ") + detail)

    row(".env", (REPO_ROOT / ".env").exists(), str(REPO_ROOT / ".env"))
    row("python", sys.version_info >= (3, 12), sys.version.split()[0])
    docker = subprocess.run(
        ["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True
    )
    row("docker", docker.returncode == 0, docker.stdout.strip() or "Docker Desktop is not running")
    from peopleos.kernel.db import get_db

    db_ok = get_db().ping()
    row("database", db_ok, s.db_url.split("@")[-1] if db_ok else "run `docker compose up -d db`")
    try:
        import httpx

        v = httpx.get(f"{s.ollama_base_url}/api/version", timeout=2).json().get("version")
        row("ollama", True, f"version {v} at {s.ollama_base_url}")
    except Exception:  # noqa: BLE001
        row(
            "ollama",
            False,
            f"not reachable at {s.ollama_base_url} (start Ollama; hosted tiers still work)",
        )
    row("mocks", _port_in_use(s.mocks_port), f"port {s.mocks_port}")
    row("hardware profile", True, s.hardware_profile)
    row("mode", True, s.peopleos_mode)
    console.print(table)


# ---------------------------------------------------------------- database
@db_app.command("migrate")
def db_migrate() -> None:
    """Apply pending SQL migrations from migrations/ (pack migrations are listed by `pack check`, not applied here)."""
    from peopleos.kernel.db import get_db
    from peopleos.kernel.migrate import run_migrations

    s = get_settings()
    ran = run_migrations(
        get_db(), s.postgres_app_password, echo=lambda m: console.print(f"[green]{m}[/green]")
    )
    console.print(f"{len(ran)} migration(s) applied" if ran else "schema is up to date")


@db_app.command("status")
def db_status() -> None:
    """Show applied and pending migrations."""
    from peopleos.kernel.db import get_db
    from peopleos.kernel.migrate import applied, pending

    done = sorted(applied(get_db()))
    todo = [p.name for p in pending(get_db())]
    console.print(f"applied: {done}\npending: {todo}")


@db_app.command("reset")
def db_reset(yes: bool = typer.Option(False, "--yes", help="do not ask")) -> None:
    """Truncate all data tables and re-seed (keeps the schema). Deletes data."""
    if not yes and not typer.confirm(
        "This deletes every row in the database. Continue?", default=False
    ):
        raise typer.Exit(1)
    from peopleos.company.seed import default_envelope_and_seed

    default_envelope_and_seed(reset=True, echo=console.print)


@app.command()
def seed(
    reset: bool = typer.Option(False, "--reset", help="truncate data tables first"),
    regenerate: bool = typer.Option(
        False, "--regenerate", help="regenerate people.csv from org.yaml first"
    ),
    rng_seed: int = typer.Option(42, "--seed", help="random seed for regeneration"),
) -> None:
    """Load the synthetic company (people, org units, assets, leave, candidates) into the database."""
    from peopleos.company.seed import default_envelope_and_seed, generate_company_files
    from peopleos.company.validate import validate_company

    s = get_settings()
    if regenerate:
        console.print(generate_company_files(s.company_dir, seed=rng_seed))
    rep = validate_company(s.company_dir)
    for w in rep.warnings:
        console.print(f"[yellow]warning:[/yellow] {w}")
    if not rep.ok:
        for e in rep.errors:
            console.print(f"[red]error:[/red] {e}")
        raise typer.Exit(1)
    default_envelope_and_seed(reset=reset, echo=console.print)


# ---------------------------------------------------------------- company
@company_app.command("validate")
def company_validate(
    path: Path | None = typer.Argument(None, help="company folder (default from .env)"),
) -> None:
    """Validate org.yaml, hierarchy.yaml, holidays.yaml and people.csv."""
    from peopleos.company.validate import validate_company

    rep = validate_company(path or get_settings().company_dir)
    for w in rep.warnings:
        console.print(f"[yellow]warning:[/yellow] {w}")
    for e in rep.errors:
        console.print(f"[red]error:[/red] {e}")
    console.print("[green]valid[/green]" if rep.ok else "[red]invalid[/red]")
    raise typer.Exit(0 if rep.ok else 1)


@company_app.command("generate")
def company_generate(
    path: Path | None = typer.Argument(None),
    rng_seed: int = typer.Option(42, "--seed"),
    headcount: int | None = typer.Option(None, "--headcount"),
) -> None:
    """Regenerate people.csv, candidates.csv and requisitions.yaml from org.yaml (deterministic)."""
    from peopleos.company.seed import generate_company_files

    console.print(
        generate_company_files(
            path or get_settings().company_dir, seed=rng_seed, headcount=headcount
        )
    )


@company_app.command("show")
def company_show() -> None:
    """Print ladders, bands and departments."""
    from peopleos.company.loader import default_company

    cfg = default_company()
    t = Table(title=f"{cfg.company['name']}: ladders")
    t.add_column("ladder")
    t.add_column("levels (key: title -> band)")
    for lad in cfg.ladders.values():
        t.add_row(lad.key, ", ".join(f"{lv.key}: {lv.title} -> {lv.band}" for lv in lad.levels))
    console.print(t)
    t2 = Table(title="bands")
    for c in ("band", "name", "notice", "bundle", "leave policy"):
        t2.add_column(c)
    for b in cfg.bands.values():
        t2.add_row(b.key, b.name, str(b.notice_days), b.asset_bundle, b.leave_policy)
    console.print(t2)
    console.print("active ladders:", cfg.org.get("ladders"))


# ---------------------------------------------------------------- crypto / audit
@crypto_app.command("rotate")
def crypto_rotate(yes: bool = typer.Option(False, "--yes")) -> None:
    """Create a new data-encryption key and re-encrypt all P3 columns under it."""
    from peopleos.kernel.crypto.envelope import get_envelope
    from peopleos.kernel.db import get_db

    if not yes and not typer.confirm(
        "Rotate the data-encryption key and re-encrypt all sensitive columns?", default=False
    ):
        raise typer.Exit(1)
    env = get_envelope()
    with get_db().tx(admin=True) as conn:
        new_id = env.rotate(conn)
        n = env.reencrypt(
            conn,
            "person",
            "person_id",
            ["phone_enc", "address_enc", "aadhaar_enc", "pan_enc", "bank_account_enc", "uan_enc"],
        )
        n += env.reencrypt(conn, "candidate", "cand_id", ["phone_enc"])
        n += env.reencrypt(conn, "vault.complaint", "complaint_id", ["content_enc"])
    console.print(f"[green]rotated[/green] to {new_id}; re-encrypted {n} rows")


@audit_app.command("verify")
def audit_verify(start: int = typer.Option(1, "--start")) -> None:
    """Recompute the audit hash chain and report the first tampered row, if any."""
    from peopleos.kernel.audit import verify
    from peopleos.kernel.db import get_db

    with get_db().tx(admin=True) as conn:
        res = verify(conn, start_seq=start)
    if res.ok:
        console.print(f"[green]chain intact[/green]: {res.checked} events verified")
    else:
        console.print(
            f"[red]chain broken[/red] at seq {res.first_bad_seq}: {res.reason} ({res.checked} ok before it)"
        )
        raise typer.Exit(1)


# ---------------------------------------------------------------- tests
@app.command()
def test(
    governance: bool = typer.Option(
        False, "--governance", help="only the release-blocking governance suite"
    ),
    ui: bool = typer.Option(False, "--ui", help="include Playwright UI tests"),
    lint: bool = typer.Option(True, "--lint/--no-lint", help="run ruff first"),
    extra: list[str] = typer.Argument(None),
) -> None:
    """Run lint and the pytest suite (governance failures block release); mypy runs in CI."""
    env = dict(os.environ)
    if lint:
        rc = subprocess.run(
            [sys.executable, "-m", "ruff", "check", "peopleos", "tests", "mocks"],
            cwd=REPO_ROOT,
            env=env,
        ).returncode
        if rc:
            console.print("[red]ruff failed[/red]")
            raise typer.Exit(rc)
    args = [sys.executable, "-m", "pytest"]
    if governance:
        args += ["-m", "governance"]
    elif not ui:
        args += ["-m", "not ui"]
    args += list(extra or [])
    rc = subprocess.run(args, cwd=REPO_ROOT, env=env).returncode
    raise typer.Exit(rc)


def _register_optional_groups() -> None:
    """Later phases register their command groups here (kept lazy so a broken module never hides the CLI)."""
    for mod_name in (
        "peopleos.cli.run",
        "peopleos.cli.policies",
        "peopleos.cli.hardware",
        "peopleos.cli.models",
        "peopleos.cli.rag",
        "peopleos.cli.channels",
        "peopleos.cli.new",
        "peopleos.cli.packs",
        "peopleos.cli.connectors",
        "peopleos.cli.scenarios",
        "peopleos.cli.privacy",
        "peopleos.cli.docs",
        "peopleos.cli.benchmark",
    ):
        try:
            mod = __import__(mod_name, fromlist=["register"])
        except ModuleNotFoundError as exc:
            if exc.name != mod_name:
                raise
            continue
        mod.register(app)


_register_optional_groups()

if __name__ == "__main__":
    app()
