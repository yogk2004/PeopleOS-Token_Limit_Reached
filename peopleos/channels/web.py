"""The web channel: the API itself. Identity is the login, so there is nothing to link."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import psycopg

from peopleos.kernel.channels.base import BaseChannelAdapter, InboundMessage, OutboundMessage
from peopleos.settings import Settings


class WebAdapter(BaseChannelAdapter):
    name = "web"
    configured = True

    def verify_signature(self, headers: Mapping[str, str], body: bytes) -> bool:
        return True  # the bearer token was already verified by the API dependency

    def receive(self, payload: Mapping[str, Any]) -> InboundMessage | None:
        user = str(payload.get("user_id") or "")
        if not user:
            return None
        return InboundMessage(
            channel=self.name,
            external_user_id=user,
            text=str(payload.get("text") or ""),
            action_value=payload.get("action_value"),
            kind="action" if payload.get("action_value") else "message",
        )

    def resolve_user(self, conn: psycopg.Connection[Any], inbound: InboundMessage) -> str | None:
        return inbound.external_user_id

    def render(self, message: OutboundMessage) -> dict[str, Any]:
        d = message.as_dict()
        d["link"] = self.absolute(message.link)
        for a in d["actions"]:
            if a.get("url"):
                a["url"] = self.absolute(a["url"])
        return d

    def deliver(
        self, conn: psycopg.Connection[Any], user_id: str, rendered: dict[str, Any]
    ) -> None:
        return None  # the web app reads the notification table directly


def build(settings: Settings) -> WebAdapter:
    return WebAdapter(web_url=settings.web_url, link_by_email=False)
