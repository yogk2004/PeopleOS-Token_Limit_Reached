from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from peopleos import __version__
from peopleos.api.deps import kernel, principal
from peopleos.kernel.bootstrap import Kernel, kernel_summary
from peopleos.kernel.errors import DatabaseUnavailable
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["health"])


@router.get("/health")
def health(k: Kernel = Depends(kernel)) -> dict[str, Any]:
    try:
        db_ok = k.db.ping()
    except DatabaseUnavailable:
        db_ok = False
    return {
        "ok": db_ok,
        "version": __version__,
        "mode": k.settings.peopleos_mode,
        "db": db_ok,
        **kernel_summary(k),
    }


@router.get("/docs/base")
def docs_base(k: Kernel = Depends(kernel), _p: Principal = Depends(principal)) -> dict[str, str]:
    """Where in-product Docs links point: the repository's docs folder for the demo."""
    gh = k.settings.github_url.rstrip("/")
    return {"url": f"{gh}/blob/main/docs" if gh else "/docs", "source": "github" if gh else "local"}
