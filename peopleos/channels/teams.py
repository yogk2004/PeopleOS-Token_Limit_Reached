"""Microsoft Teams adapter over the Bot Framework REST API, with plain httpx (no SDK).

Inbound activities are verified by their Bot Framework JWT (RS256 against the published JWKS,
audience = the app id). Replies and proactive outbox messages are Adaptive Cards posted to the
conversation's service URL with an app token from the Microsoft identity platform.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx
import psycopg
from psycopg.types.json import Jsonb

from peopleos.kernel.channels.base import BaseChannelAdapter, InboundMessage, OutboundMessage
from peopleos.kernel.logging import get_logger
from peopleos.settings import Settings

log = get_logger(__name__)
OPENID_CONFIG = "https://login.botframework.com/v1/.well-known/openidconfiguration"
TOKEN_URL = "https://login.microsoftonline.com/botframework.com/oauth2/v2.0/token"
SCOPE = "https://api.botframework.com/.default"
ISSUERS = {
    "https://api.botframework.com",
    "https://sts.windows.net/d6d49420-f39b-4df7-a1dc-d59a935871db/",
    "https://sts.windows.net/f8cdef31-a31e-4b4a-93e4-5f571e91255a/",
}
_AT = re.compile(r"<at>.*?</at>", re.S)


class TeamsAdapter(BaseChannelAdapter):
    name = "teams"

    def __init__(
        self,
        settings: Settings,
        http: httpx.Client | None = None,
        token_verifier: Callable[[str], Mapping[str, Any]] | None = None,
    ) -> None:
        super().__init__(web_url=settings.web_url, link_by_email=settings.channel_link_by_email)
        self.app_id = settings.teams_app_id
        self.app_password = settings.teams_app_password
        self.configured = bool(self.app_id and self.app_password)
        self._http = http or httpx.Client(timeout=10.0)
        self._verifier = token_verifier
        self._jwks_client: Any | None = None
        self._token: tuple[str, float] = ("", 0.0)

    # ---- contract ---------------------------------------------------------------------
    def verify_signature(self, headers: Mapping[str, str], body: bytes) -> bool:
        if not self.configured:
            return False
        h = {k.lower(): v for k, v in headers.items()}
        auth = h.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            return False
        token = auth.split(" ", 1)[1].strip()
        try:
            claims = self._verifier(token) if self._verifier else self._verify_jwt(token)
        except Exception as exc:  # noqa: BLE001 - any verification failure is a rejection
            log.info("teams token rejected: %s", type(exc).__name__)
            return False
        aud = claims.get("aud")
        aud_ok = aud == self.app_id or (isinstance(aud, list) and self.app_id in aud)
        return bool(aud_ok and claims.get("iss") in ISSUERS)

    def _verify_jwt(self, token: str) -> Mapping[str, Any]:
        import jwt

        if self._jwks_client is None:
            meta = self._http.get(OPENID_CONFIG).json()
            self._jwks_client = jwt.PyJWKClient(meta["jwks_uri"], cache_keys=True)
        key = self._jwks_client.get_signing_key_from_jwt(token)
        claims: dict[str, Any] = jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],
            audience=self.app_id,
            options={"verify_iss": False},
        )
        return claims

    def receive(self, payload: Mapping[str, Any]) -> InboundMessage | None:
        kind = payload.get("type")
        frm = payload.get("from") or {}
        conv = payload.get("conversation") or {}
        user = str(frm.get("aadObjectId") or frm.get("id") or "")
        metadata = {
            "service_url": payload.get("serviceUrl"),
            "conversation_id": conv.get("id"),
            "tenant_id": ((payload.get("channelData") or {}).get("tenant") or {}).get("id"),
            "bot_id": (payload.get("recipient") or {}).get("id"),
            "from_id": frm.get("id"),
        }
        base: dict[str, Any] = dict(
            channel=self.name,
            external_user_id=user,
            conversation_id=str(conv.get("id") or ""),
            message_id=str(payload.get("id") or ""),
            display_name=str(frm.get("name") or ""),
            metadata=metadata,
        )
        if not user:
            return None
        if kind == "message":
            value = payload.get("value")
            if isinstance(value, dict) and value.get("action"):
                return InboundMessage(action_value=str(value["action"]), kind="action", **base)
            text = _AT.sub("", str(payload.get("text") or "")).strip()
            if not text:
                return None
            return InboundMessage(text=text, **base)
        if kind == "invoke" and payload.get("name") == "adaptiveCard/action":
            data = ((payload.get("value") or {}).get("action") or {}).get("data") or {}
            if data.get("action"):
                return InboundMessage(action_value=str(data["action"]), kind="action", **base)
            return None
        if kind == "conversationUpdate":
            bot = metadata["bot_id"]
            added = [m for m in payload.get("membersAdded") or [] if m.get("id") != bot]
            if added:
                return InboundMessage(text="help", kind="system", **base)
        return None

    def render(self, message: OutboundMessage) -> dict[str, Any]:
        body: list[dict[str, Any]] = []
        if message.title:
            body.append(
                {
                    "type": "TextBlock",
                    "text": message.title,
                    "weight": "Bolder",
                    "size": "Medium",
                    "wrap": True,
                }
            )
        body.append({"type": "TextBlock", "text": message.text, "wrap": True})
        if message.facts:
            body.append(
                {"type": "FactSet", "facts": [{"title": k, "value": v} for k, v in message.facts]}
            )
        if message.citations:
            body.append(
                {
                    "type": "TextBlock",
                    "text": "Sources: " + ", ".join(message.citations),
                    "isSubtle": True,
                    "size": "Small",
                    "wrap": True,
                }
            )
        if message.footnote:
            body.append(
                {
                    "type": "TextBlock",
                    "text": message.footnote,
                    "isSubtle": True,
                    "size": "Small",
                    "wrap": True,
                }
            )
        actions: list[dict[str, Any]] = []
        for a in message.actions:
            if a.url:
                actions.append(
                    {"type": "Action.OpenUrl", "title": a.label, "url": self.absolute(a.url)}
                )
            else:
                actions.append(
                    {
                        "type": "Action.Submit",
                        "title": a.label,
                        "data": {"action": a.value},
                        "style": "positive"
                        if a.style == "primary"
                        else ("destructive" if a.style == "danger" else "default"),
                    }
                )
        if message.link and not any(a.url for a in message.actions):
            actions.append(
                {
                    "type": "Action.OpenUrl",
                    "title": "Open in PeopleOS",
                    "url": self.absolute(message.link),
                }
            )
        card = {
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "type": "AdaptiveCard",
            "version": "1.5",
            "body": body,
            "actions": actions,
        }
        return {
            "type": "message",
            "text": (message.title + ": " if message.title else "") + message.text,
            "attachments": [
                {"contentType": "application/vnd.microsoft.card.adaptive", "content": card}
            ],
        }

    def deliver(
        self, conn: psycopg.Connection[Any], user_id: str, rendered: dict[str, Any]
    ) -> None:
        row = conn.execute(
            "select external_id, metadata from channel_identity where channel = 'teams' and user_id = %s order by linked_at desc limit 1",
            (user_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"{user_id} has not linked Teams")
        meta = row["metadata"] if isinstance(row["metadata"], dict) else {}
        service_url, conversation_id = meta.get("service_url"), meta.get("conversation_id")
        if not service_url or not conversation_id:
            raise RuntimeError(
                f"{user_id}: no Teams conversation reference yet (they must message the bot once)"
            )
        self._post(
            f"{str(service_url).rstrip('/')}/v3/conversations/{conversation_id}/activities",
            rendered,
        )

    # ---- extras ---------------------------------------------------------------------------
    def reply(self, inbound: InboundMessage, rendered: dict[str, Any]) -> None:
        service_url = str(inbound.metadata.get("service_url") or "").rstrip("/")
        if not service_url or not inbound.conversation_id:
            raise RuntimeError("activity has no service url or conversation")
        path = f"{service_url}/v3/conversations/{inbound.conversation_id}/activities"
        if inbound.message_id:
            path += f"/{inbound.message_id}"
        activity = dict(rendered)
        activity["replyToId"] = inbound.message_id or None
        self._post(path, activity)

    def remember_conversation(self, conn: psycopg.Connection[Any], inbound: InboundMessage) -> None:
        if inbound.metadata.get("service_url") and inbound.metadata.get("conversation_id"):
            conn.execute(
                "update channel_identity set metadata = metadata || %s where channel = 'teams' and external_id = %s",
                (
                    Jsonb(
                        {
                            k: inbound.metadata[k]
                            for k in ("service_url", "conversation_id", "tenant_id")
                            if inbound.metadata.get(k)
                        }
                    ),
                    inbound.external_user_id,
                ),
            )

    def _post(self, url: str, activity: dict[str, Any]) -> None:
        r = self._http.post(
            url, json=activity, headers={"Authorization": f"Bearer {self._bot_token()}"}
        )
        r.raise_for_status()

    def _bot_token(self) -> str:
        token, expires = self._token
        if token and time.time() < expires - 60:
            return token
        r = self._http.post(
            TOKEN_URL,
            data={
                "grant_type": "client_credentials",
                "client_id": self.app_id,
                "client_secret": self.app_password,
                "scope": SCOPE,
            },
        )
        r.raise_for_status()
        data = r.json()
        self._token = (str(data["access_token"]), time.time() + float(data.get("expires_in", 3600)))
        return self._token[0]


def build(settings: Settings) -> TeamsAdapter:
    return TeamsAdapter(settings)
