"""`peopleos run api|worker|mocks`."""

from __future__ import annotations

import os

import typer

run_app = typer.Typer(help="Run a process: api, worker or mocks.", no_args_is_help=True)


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


def register(app: typer.Typer) -> None:
    app.add_typer(run_app, name="run")
