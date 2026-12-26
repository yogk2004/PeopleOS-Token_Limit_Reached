"""Request dependencies: the kernel, the principal from the bearer token, and role guards."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
from fastapi import Depends, Header, HTTPException, status

from peopleos.kernel.bootstrap import Kernel, get_kernel
from peopleos.kernel.identity.auth import AuthError, decode_token
from peopleos.kernel.principal import Principal


def kernel() -> Kernel:
    return get_kernel()


def principal(
    authorization: str | None = Header(default=None), k: Kernel = Depends(kernel)
) -> Principal:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    try:
        return decode_token(authorization.split(" ", 1)[1].strip(), k.settings.secret_key)
    except AuthError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc


def human(p: Principal = Depends(principal)) -> Principal:
    if not p.is_human:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "humans only")
    return p


def require_roles(*roles: str) -> Any:
    def _dep(p: Principal = Depends(principal)) -> Principal:
        if not p.has_role(*roles):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"needs one of {roles}")
        return p

    return _dep


def tx(
    p: Principal = Depends(principal), k: Kernel = Depends(kernel)
) -> Iterator[psycopg.Connection[Any]]:
    """A transaction with row-level security set for the caller."""
    with k.db.tx(ctx=p.to_db_context()) as conn:
        yield conn
