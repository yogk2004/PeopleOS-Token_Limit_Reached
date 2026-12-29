"""The Inbox API: the person's own tasks, notifications and requests in three folders, with
read and soft-delete state. Every call passes the policy decision point for the person's own
items (`read:inbox`, `inbox.update`); the queries then run as the system and filter on the
person, because the row-level policies of `human_task` alone cannot express "a run about me"."""

from __future__ import annotations

from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException

from peopleos.api.deps import human, kernel, tx
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.inbox import FOLDERS, InboxError, InboxService
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["inbox"])


def _service(k: Kernel) -> InboxService:
    return InboxService(registry=k.registry, resolver=k.tasks.resolver)


def _allow(
    k: Kernel,
    conn: psycopg.Connection[Any],
    p: Principal,
    *,
    write: bool,
    purpose: str,
    key: str = "",
) -> None:
    d = k.pdp.decide(
        conn,
        PolicyRequest(
            p,
            action="inbox.update" if write else "read:inbox",
            resource_type="inbox_item",
            resource_id=key,
            is_write=write,
            subject_user_id=p.user_id,
            purpose=purpose,
        ),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)


@router.get("/inbox")
def list_items(
    folder: str = "inbox",
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    if folder not in FOLDERS:
        raise HTTPException(400, f"folder must be one of {', '.join(FOLDERS)}")
    _allow(k, conn, p, write=False, purpose="inbox list")
    with k.db.tx(ctx=DbContext.system()) as sys_conn:
        items = _service(k).items(sys_conn, p, folder)
    return {"folder": folder, "items": [i.as_dict() for i in items]}


@router.get("/inbox/summary")
def summary(
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    _allow(k, conn, p, write=False, purpose="inbox badge")
    with k.db.tx(ctx=DbContext.system()) as sys_conn:
        return _service(k).summary(sys_conn, p)


@router.get("/inbox/{key}")
def detail(
    key: str,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    _allow(k, conn, p, write=False, purpose="inbox item", key=key)
    try:
        with k.db.tx(ctx=DbContext.system()) as sys_conn:
            return _service(k).detail(sys_conn, p, key)
    except InboxError as exc:
        raise HTTPException(exc.status, exc.detail) from exc


@router.post("/inbox/{key}/read")
def mark_read(
    key: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    try:
        with k.db.tx(ctx=DbContext.system()) as conn:
            _allow(k, conn, p, write=True, purpose="inbox read", key=key)
            item = _service(k).mark_read(conn, p, key)
    except InboxError as exc:
        raise HTTPException(exc.status, exc.detail) from exc
    return {"item": item.as_dict()}


@router.delete("/inbox/{key}")
def delete(key: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)) -> dict[str, Any]:
    try:
        with k.db.tx(ctx=DbContext.system()) as conn:
            _allow(k, conn, p, write=True, purpose="inbox delete", key=key)
            item = _service(k).delete(conn, p, key)
    except InboxError as exc:
        raise HTTPException(exc.status, exc.detail) from exc
    return {"item": item.as_dict()}


@router.post("/inbox/{key}/restore")
def restore(key: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)) -> dict[str, Any]:
    try:
        with k.db.tx(ctx=DbContext.system()) as conn:
            _allow(k, conn, p, write=True, purpose="inbox restore", key=key)
            item = _service(k).restore(conn, p, key)
    except InboxError as exc:
        raise HTTPException(exc.status, exc.detail) from exc
    return {"item": item.as_dict()}
