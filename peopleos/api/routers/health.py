from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from peopleos import __version__
from peopleos.api.deps import kernel
from peopleos.kernel.bootstrap import Kernel, kernel_summary
from peopleos.kernel.errors import DatabaseUnavailable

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
