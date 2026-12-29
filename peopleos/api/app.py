"""Create the FastAPI app: routers, the failure shield for database outages, CORS for the web app."""

from __future__ import annotations

import importlib
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from peopleos import __version__
from peopleos.api.routers import (
    audit,
    auth,
    controls,
    dashboard,
    events,
    governance,
    health,
    inbox,
    models,
    people,
    policies,
    privacy,
    runs,
    tasks,
)
from peopleos.kernel.errors import (
    ConfigError,
    DatabaseUnavailable,
    KillSwitchActive,
    PolicyDenied,
)
from peopleos.kernel.identity.auth import AuthError
from peopleos.kernel.logging import configure_logging
from peopleos.kernel.registry.loader import Registry
from peopleos.kernel.tasks.service import TaskError
from peopleos.settings import get_settings


def create_app(registry: Registry | None = None) -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(
        title="TBO PeopleOS API",
        version=__version__,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            f"http://127.0.0.1:{settings.web_port}",
            f"http://localhost:{settings.web_port}",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(DatabaseUnavailable)
    async def _db_down(_r: Request, exc: DatabaseUnavailable) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={
                "error": "database_unavailable",
                "message": exc.friendly,
                "fix": "docker compose up -d db",
            },
        )

    @app.exception_handler(PolicyDenied)
    async def _denied(_r: Request, exc: PolicyDenied) -> JSONResponse:
        return JSONResponse(
            status_code=403, content={"error": "policy_denied", "message": str(exc)}
        )

    @app.exception_handler(AuthError)
    async def _auth(_r: Request, exc: AuthError) -> JSONResponse:
        return JSONResponse(status_code=401, content={"error": "auth", "message": str(exc)})

    @app.exception_handler(KillSwitchActive)
    async def _kill(_r: Request, exc: KillSwitchActive) -> JSONResponse:
        return JSONResponse(status_code=423, content={"error": "paused", "message": str(exc)})

    @app.exception_handler(TaskError)
    async def _task(_r: Request, exc: TaskError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"error": "task", "message": str(exc)})

    @app.exception_handler(ConfigError)
    async def _config(_r: Request, exc: ConfigError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"error": "config", "message": str(exc)})

    for router in (
        health.router,
        auth.router,
        tasks.router,
        inbox.router,
        models.router,
        runs.router,
        events.router,
        audit.router,
        controls.router,
        people.router,
        privacy.router,
        governance.router,
        dashboard.router,
        policies.router,
    ):
        app.include_router(router, prefix="/api")
    # packs plug their own routes in under /api without touching the kernel
    for _pack, pack_router in (registry or Registry.load()).api_routers():
        app.include_router(pack_router, prefix="/api")
    # channel adapters (peopleos/channels/, an extension) mount their webhooks the same way
    try:
        channels_api = importlib.import_module("peopleos.channels.api")
    except ModuleNotFoundError as exc:
        if exc.name not in ("peopleos.channels", "peopleos.channels.api"):
            raise
        channels_api = None
    if channels_api is not None:
        app.include_router(channels_api.router, prefix="/api")
    return app


def openapi_summary(app: FastAPI) -> dict[str, Any]:
    return {"routes": sorted(getattr(r, "path", "") for r in app.routes)}
