from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from peopleos.api.deps import human, kernel
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.identity.auth import login, step_up
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["auth"])


class LoginIn(BaseModel):
    email: str
    password: str
    channel: str = "web"


class StepUpIn(BaseModel):
    password: str
    task_id: str


@router.post("/auth/login")
def do_login(body: LoginIn, k: Kernel = Depends(kernel)) -> dict[str, Any]:
    with k.db.tx(ctx=DbContext.system()) as conn:
        principal, token = login(
            conn, body.email, body.password, k.settings.secret_key, channel=body.channel
        )
    return {"token": token, "principal": _public(principal)}


@router.get("/auth/me")
def me(p: Principal = Depends(human)) -> dict[str, Any]:
    return _public(p)


@router.post("/auth/step-up")
def do_step_up(
    body: StepUpIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    with k.db.tx(ctx=DbContext.system()) as conn:
        token_id, expires = step_up(conn, p, body.password, body.task_id)
    return {"step_up_token": token_id, "expires_at": expires.isoformat()}


def _public(p: Principal) -> dict[str, Any]:
    return {
        "user_id": p.user_id,
        "kind": p.kind,
        "roles": list(p.roles),
        "emp_id": p.emp_id,
        "org_unit": p.org_unit,
        "name": p.display_name,
    }
