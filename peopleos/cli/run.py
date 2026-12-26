"""`peopleos run api|worker|mocks|web|channels`."""

from __future__ import annotations

import os

import typer

run_app = typer.Typer(
    help="Run a process: api, worker, mocks, web or channels.", no_args_is_help=True
)


@run_app.command()
def api(host: str = "127.0.0.1", port: int | None = None, reload: bool = False) -> None:
    """Start the FastAPI server (127.0.0.1 by default)."""
    import uvicorn

    from peopleos.settings import get_settings

    s = get_settings()
    uvicorn.run(
        "peopleos.api.app:create_app",
        factory=True,
        host=host,
        port=port or s.api_port,
        reload=reload,
        log_level=s.log_level.lower(),
    )


@run_app.command()
def worker(worker_id: str = "worker-1", poll: float = 0.5) -> None:
    """Start the workflow engine worker."""
    from peopleos.worker import main

    main(worker_id=worker_id, poll_seconds=poll)


@run_app.command()
def mocks(host: str = "127.0.0.1", port: int | None = None, fault_rate: float = 0.0) -> None:
    """Start the mock IT/Admin/payroll APIs natively (Compose runs them too)."""
    import uvicorn

    from peopleos.settings import get_settings

    os.environ["MOCK_FAULT_RATE"] = str(fault_rate)
    uvicorn.run("mocks.app:app", host=host, port=port or get_settings().mocks_port)


@run_app.command()
def web(port: int | None = None, api_port: int | None = None, install: bool = True) -> None:
    """Start the Vite dev server for the web app on 127.0.0.1 (proxies /api to the API port)."""
    import shutil
    import subprocess

    from peopleos.settings import REPO_ROOT, get_settings

    s = get_settings()
    web_dir = REPO_ROOT / "web"
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    if npm is None:
        typer.echo(
            "npm was not found. Install Node.js 22+ (https://nodejs.org) and retry.", err=True
        )
        raise typer.Exit(1)
    env = dict(os.environ)
    env["WEB_PORT"] = str(port or s.web_port)
    env["API_PORT"] = str(api_port or s.api_port)
    if install and not (web_dir / "node_modules").exists():
        typer.echo("Installing web dependencies (npm ci) ...")
        subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=web_dir, env=env, check=True)
    typer.echo(
        f"web: http://127.0.0.1:{env['WEB_PORT']}  (API proxied to 127.0.0.1:{env['API_PORT']})"
    )
    raise typer.Exit(subprocess.call([npm, "run", "dev"], cwd=web_dir, env=env))


@run_app.command()
def channels(
    poll: float = typer.Option(2.0, "--poll", help="seconds between outbox sweeps"),
    once: bool = typer.Option(False, "--once", help="one outbox sweep, then exit"),
    socket_mode: bool = typer.Option(
        True, "--socket-mode/--no-socket-mode", help="connect to Slack over Socket Mode"
    ),
) -> None:
    """Start the chat channels: Slack Socket Mode (no public URL) and outbox delivery for every
    configured channel. Teams receives messages through the API; this loop sends its replies."""
    from peopleos.channels.runner import main

    main(poll_seconds=poll, once=once, socket_mode=socket_mode)


def register(app: typer.Typer) -> None:
    app.add_typer(run_app, name="run")
