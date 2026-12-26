"""Inbound message -> identity -> concierge -> reply. The same for every channel."""

from __future__ import annotations

import re
from typing import Any

from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.channels.base import Action, ChannelAdapter, InboundMessage, OutboundMessage
from peopleos.kernel.db import DbContext
from peopleos.kernel.identity.auth import AuthError, load_principal

LINK_RE = re.compile(r"^(?:link\s+)?(\d{6})$", re.I)


def link_instructions(adapter: ChannelAdapter) -> OutboundMessage:
    return OutboundMessage(
        "I do not know who you are yet. Sign in to PeopleOS on the web, open Chat, choose "
        f"“Link {adapter.name.title()}” and type the six-digit code here. The code expires in ten minutes.",
        kind="link",
        link="/chat",
        actions=[Action("open", "Open PeopleOS", url="/chat", style="primary")],
        footnote="Identity is linked once; every later message acts as you, with your rights only.",
    )


def handle(k: Kernel, adapter: ChannelAdapter, inbound: InboundMessage) -> OutboundMessage | None:
    text = (inbound.text or "").strip()
    with k.db.tx(ctx=DbContext.system()) as conn:
        user_id = adapter.resolve_user(conn, inbound)
        just_linked = False
        if user_id is None:
            m = LINK_RE.match(text)
            if m:
                user_id = adapter.link_identity(conn, inbound, code=m.group(1))
                if user_id is None:
                    return OutboundMessage(
                        "That code is not valid or has expired. Generate a new one in the web app "
                        "(Chat → Link this channel) and try again.",
                        kind="error",
                    )
                just_linked = True
            else:
                if not inbound.email:
                    lookup = getattr(adapter, "lookup_email", None)
                    if callable(lookup) and getattr(adapter, "link_by_email", False):
                        inbound.email = str(lookup(inbound.external_user_id) or "")
                user_id = adapter.link_identity(conn, inbound)
                if user_id is None:
                    return link_instructions(adapter)
                just_linked = True
        remember = getattr(adapter, "remember_conversation", None)
        if callable(remember):
            remember(conn, inbound)
        try:
            principal = load_principal(conn, user_id, channel=adapter.name)
        except AuthError as exc:
            return OutboundMessage(f"Your account cannot use chat right now: {exc}", kind="error")
    if just_linked:
        return OutboundMessage(
            f"Linked. You are {principal.display_name} here from now on. Say “help” to see what I can do.",
            kind="answer",
            footnote="Linked identity · audited",
        )
    if inbound.kind == "system":
        text = "help"
    concierge: Any = k.registry.load_module("concierge", "api.py")
    reply: OutboundMessage = concierge.handle_message(
        k, principal, text, adapter.name, action_value=inbound.action_value
    )
    return reply
