"""Slack adapter: Socket Mode by default (no public URL), Events API behind a verified signature.

Thin by design: Bolt only carries events in and messages out; everything else is the kernel.
Buttons carry command values; a reserved decision renders as a link to the re-authenticated page.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

import psycopg

from peopleos.kernel.channels.base import (
    BaseChannelAdapter,
    InboundMessage,
    OutboundMessage,
)
from peopleos.kernel.logging import get_logger
from peopleos.settings import Settings

log = get_logger(__name__)
_MENTION = re.compile(r"<@[A-Z0-9]+(?:\|[^>]*)?>")
SIGNATURE_WINDOW_SECONDS = 300


class SlackAdapter(BaseChannelAdapter):
    name = "slack"

    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        super().__init__(web_url=settings.web_url, link_by_email=settings.channel_link_by_email)
        self.bot_token = settings.slack_bot_token
        self.app_token = settings.slack_app_token
        self.signing_secret = settings.slack_signing_secret
        self.configured = bool(self.bot_token and (self.app_token or self.signing_secret))
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            from slack_sdk import WebClient

            self._client = WebClient(token=self.bot_token)
        return self._client

    # ---- contract ---------------------------------------------------------------------
    def verify_signature(self, headers: Mapping[str, str], body: bytes) -> bool:
        if not self.signing_secret:
            return False
        h = {k.lower(): v for k, v in headers.items()}
        ts, sig = h.get("x-slack-request-timestamp", ""), h.get("x-slack-signature", "")
        if not ts.isdigit() or abs(time.time() - int(ts)) > SIGNATURE_WINDOW_SECONDS:
            return False
        base = f"v0:{ts}:{body.decode('utf-8', 'replace')}".encode()
        expected = "v0=" + hmac.new(self.signing_secret.encode(), base, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, sig)

    def receive(self, payload: Mapping[str, Any]) -> InboundMessage | None:
        kind = payload.get("type")
        if kind == "event_callback":
            ev = payload.get("event") or {}
            if ev.get("type") not in ("message", "app_mention"):
                return None
            if ev.get("bot_id") or ev.get("subtype") or not ev.get("user"):
                return None
            return InboundMessage(
                channel=self.name,
                external_user_id=str(ev["user"]),
                text=_MENTION.sub("", str(ev.get("text") or "")).strip(),
                conversation_id=str(ev.get("channel") or ""),
                message_id=str(ev.get("ts") or ""),
                metadata={"channel_id": ev.get("channel"), "team_id": payload.get("team_id")},
            )
        if kind == "block_actions":
            user = payload.get("user") or {}
            actions = payload.get("actions") or []
            if not user.get("id") or not actions:
                return None
            act = actions[0]
            return InboundMessage(
                channel=self.name,
                external_user_id=str(user["id"]),
                action_value=str(act.get("value") or act.get("action_id") or ""),
                kind="action",
                conversation_id=str((payload.get("channel") or {}).get("id") or ""),
                message_id=str((payload.get("message") or {}).get("ts") or ""),
                display_name=str(user.get("name") or ""),
                metadata={"channel_id": (payload.get("channel") or {}).get("id")},
            )
        if "command" in payload and payload.get("user_id"):
            return InboundMessage(
                channel=self.name,
                external_user_id=str(payload["user_id"]),
                text=str(payload.get("text") or "help").strip(),
                kind="command",
                conversation_id=str(payload.get("channel_id") or ""),
                display_name=str(payload.get("user_name") or ""),
                metadata={
                    "channel_id": payload.get("channel_id"),
                    "team_id": payload.get("team_id"),
                },
            )
        return None  # url_verification, bot echoes, reactions, ...

    def render(self, message: OutboundMessage) -> dict[str, Any]:
        blocks: list[dict[str, Any]] = []
        text = message.text
        if message.title:
            text = f"*{message.title}*\n{text}"
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}})
        facts = message.facts
        for i in range(0, len(facts), 10):
            blocks.append(
                {
                    "type": "section",
                    "fields": [
                        {"type": "mrkdwn", "text": f"*{k}*\n{v}"[:2000]}
                        for k, v in facts[i : i + 10]
                    ],
                }
            )
        if message.citations:
            blocks.append(
                {
                    "type": "context",
                    "elements": [
                        {"type": "mrkdwn", "text": "Sources: " + ", ".join(message.citations)}
                    ],
                }
            )
        elements: list[dict[str, Any]] = []
        for a in message.actions:
            btn: dict[str, Any] = {
                "type": "button",
                "action_id": f"peopleos:{a.id}",
                "text": {"type": "plain_text", "text": a.label[:75]},
            }
            if a.url:
                btn["url"] = self.absolute(a.url)
            else:
                btn["value"] = a.value[:2000]
            if a.style in ("primary", "danger"):
                btn["style"] = a.style
            elements.append(btn)
        if message.link and not any(a.url for a in message.actions):
            elements.append(
                {
                    "type": "button",
                    "action_id": "peopleos:open",
                    "text": {"type": "plain_text", "text": "Open in PeopleOS"},
                    "url": self.absolute(message.link),
                }
            )
        if elements:
            blocks.append({"type": "actions", "elements": elements[:25]})
        if message.footnote:
            blocks.append(
                {
                    "type": "context",
                    "elements": [{"type": "mrkdwn", "text": message.footnote[:2000]}],
                }
            )
        return {
            "text": (message.title + ": " if message.title else "") + message.text,
            "blocks": blocks,
        }

    def deliver(
        self, conn: psycopg.Connection[Any], user_id: str, rendered: dict[str, Any]
    ) -> None:
        row = conn.execute(
            "select external_id from channel_identity where channel = 'slack' and user_id = %s order by linked_at desc limit 1",
            (user_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"{user_id} has not linked Slack")
        dm = self.client.conversations_open(users=[str(row["external_id"])])
        channel_id = (
            dm["channel"]["id"] if isinstance(dm, dict) or hasattr(dm, "__getitem__") else dm
        )
        self.client.chat_postMessage(
            channel=channel_id, text=rendered["text"], blocks=rendered["blocks"]
        )

    # ---- extras used by the dispatcher and the runner -------------------------------------
    def post(self, inbound: InboundMessage, rendered: dict[str, Any]) -> None:
        """Reply where the message came from (Events API path)."""
        if inbound.conversation_id:
            self.client.chat_postMessage(
                channel=inbound.conversation_id, text=rendered["text"], blocks=rendered["blocks"]
            )

    def lookup_email(self, external_id: str) -> str:
        """The workspace's verified e-mail for a user (needs the users:read.email scope)."""
        try:
            info = self.client.users_info(user=external_id)
            return str((info["user"].get("profile") or {}).get("email") or "")
        except Exception as exc:  # noqa: BLE001 - optional enrichment only
            log.info("slack users_info failed for %s: %s", external_id, type(exc).__name__)
            return ""

    def start_socket_mode(
        self, handler: Callable[[InboundMessage], OutboundMessage | None]
    ) -> None:
        """Blocking: connect over Socket Mode and route every event through `handler`."""
        from slack_bolt import App
        from slack_bolt.adapter.socket_mode import SocketModeHandler

        app = App(
            token=self.bot_token,
            signing_secret=self.signing_secret or None,
            token_verification_enabled=False,
        )

        def _route(body: dict[str, Any], say: Any, ack: Any, respond: Any | None = None) -> None:
            ack()
            inbound = self.receive(body)
            if inbound is None:
                return
            reply = handler(inbound)
            if reply is None:
                return
            rendered = self.render(reply)
            if respond is not None and inbound.kind in ("action", "command"):
                respond(text=rendered["text"], blocks=rendered["blocks"], replace_original=False)
            else:
                say(text=rendered["text"], blocks=rendered["blocks"])

        app.event("message")(lambda body, say, ack: _route(body, say, ack))
        app.event("app_mention")(lambda body, say, ack: _route(body, say, ack))
        app.action(re.compile(r"^peopleos:"))(
            lambda body, say, ack, respond: _route(body, say, ack, respond)
        )
        app.command("/peopleos")(lambda body, say, ack, respond: _route(body, say, ack, respond))
        log.info("slack socket mode: connecting")
        SocketModeHandler(app, self.app_token).start()


def build(settings: Settings) -> SlackAdapter:
    return SlackAdapter(settings)


def parse_interaction_form(form: Mapping[str, str]) -> dict[str, Any]:
    """Slack posts interactions as a form with one `payload` field holding JSON."""
    raw = form.get("payload")
    if raw:
        data = json.loads(raw)
        return dict(data) if isinstance(data, dict) else {}
    return {k: v for k, v in form.items()}
