"""Channel webhooks and identity-link endpoints, mounted under /api by the kernel's app factory."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from peopleos.api.deps import human, kernel, tx
from peopleos.channels import dispatch
from peopleos.channels.slack import SlackAdapter, parse_interaction_form
from peopleos.channels.teams import TeamsAdapter
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.channels import identity, load_adapters
from peopleos.kernel.channels.base import ChannelAdapter
from peopleos.kernel.db import DbContext
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["channels"])
ADAPTERS: dict[str, ChannelAdapter] | None = None  # tests inject configured adapters here


def _adapters(k: Kernel) -> dict[str, ChannelAdapter]:
    global ADAPTERS
    if ADAPTERS is None:
        ADAPTERS = load_adapters(k.settings)
    return ADAPTERS


def _adapter(k: Kernel, name: str) -> ChannelAdapter:
    ad = _adapters(k).get(name)
    if ad is None:
        raise HTTPException(404, f"unknown channel {name}")
    if not ad.configured:
        raise HTTPException(503, f"{name} is not configured; see docs/CHANNELS.md")
    return ad


class LinkCodeIn(BaseModel):
    channel: str | None = Field(default=None, pattern=r"^(slack|teams)$")


@router.post("/channels/link-code")
def link_code(
    body: LinkCodeIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    with k.db.tx(ctx=DbContext.system()) as conn:
        code, expires = identity.issue_link_code(conn, p.user_id, body.channel)
    return {
        "code": code,
        "expires_at": expires.isoformat(),
        "instructions": f"In {body.channel or 'the chat app'}, message the PeopleOS bot: link {code}",
    }


@router.get("/channels/links")
def links(
    p: Principal = Depends(human), conn: psycopg.Connection[Any] = Depends(tx)
) -> dict[str, Any]:
    return {"links": identity.links_for(conn, p.user_id)}


@router.delete("/channels/links/{channel}/{external_id}")
def unlink(
    channel: str, external_id: str, p: Principal = Depends(human), k: Kernel = Depends(kernel)
) -> dict[str, Any]:
    with k.db.tx(ctx=DbContext.system()) as conn:
        row = identity.lookup(conn, channel, external_id)
        if row is None or (row["user_id"] != p.user_id and not p.has_role("hr_head")):
            raise HTTPException(404, "no such link")
        identity.unlink(conn, channel, external_id)
    return {"unlinked": True}


# ---- Slack (Events API; Socket Mode needs none of these) ------------------------------------
def _verify(adapter: ChannelAdapter, headers: Mapping[str, str], body: bytes) -> None:
    if not adapter.verify_signature(headers, body):
        raise HTTPException(401, "signature verification failed")


@router.post("/channels/slack/events")
async def slack_events(request: Request, k: Kernel = Depends(kernel)) -> dict[str, Any]:
    body = await request.body()
    adapter = _adapter(k, "slack")
    _verify(adapter, request.headers, body)
    payload = json.loads(body or b"{}")
    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge", "")}
    inbound = adapter.receive(payload)
    if inbound is None:
        return {"ok": True}
    reply = await run_in_threadpool(dispatch.handle, k, adapter, inbound)
    if reply is not None and isinstance(adapter, SlackAdapter):
        await run_in_threadpool(adapter.post, inbound, adapter.render(reply))
    return {"ok": True}


@router.post("/channels/slack/interactions")
async def slack_interactions(request: Request, k: Kernel = Depends(kernel)) -> dict[str, Any]:
    body = await request.body()
    adapter = _adapter(k, "slack")
    _verify(adapter, request.headers, body)
    form = await request.form()
    payload = parse_interaction_form({k2: str(v) for k2, v in form.items()})
    inbound = adapter.receive(payload)
    if inbound is None:
        return {"ok": True}
    reply = await run_in_threadpool(dispatch.handle, k, adapter, inbound)
    if reply is None:
        return {"ok": True}
    return {**adapter.render(reply), "replace_original": False, "response_type": "ephemeral"}


@router.post("/channels/slack/commands")
async def slack_commands(request: Request, k: Kernel = Depends(kernel)) -> dict[str, Any]:
    body = await request.body()
    adapter = _adapter(k, "slack")
    _verify(adapter, request.headers, body)
    form = await request.form()
    inbound = adapter.receive({k2: str(v) for k2, v in form.items()})
    if inbound is None:
        return {"response_type": "ephemeral", "text": "Say `/peopleos help`."}
    reply = await run_in_threadpool(dispatch.handle, k, adapter, inbound)
    if reply is None:
        return {"response_type": "ephemeral", "text": "Nothing to say."}
    return {**adapter.render(reply), "response_type": "ephemeral"}


# ---- Teams (Bot Framework) --------------------------------------------------------------------
@router.post("/channels/teams/messages")
async def teams_messages(request: Request, k: Kernel = Depends(kernel)) -> dict[str, Any]:
    body = await request.body()
    adapter = _adapter(k, "teams")
    _verify(adapter, request.headers, body)
    payload = json.loads(body or b"{}")
    inbound = adapter.receive(payload)
    if inbound is None:
        return {}
    reply = await run_in_threadpool(dispatch.handle, k, adapter, inbound)
    if reply is not None and isinstance(adapter, TeamsAdapter):
        await run_in_threadpool(adapter.reply, inbound, adapter.render(reply))
    if payload.get("type") == "invoke":
        return {"status": 200}
    return {"received_at": datetime.now(UTC).isoformat()}
