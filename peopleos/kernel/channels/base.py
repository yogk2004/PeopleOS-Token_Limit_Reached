"""The channel adapter contract (ADR-012).

A channel (web, Slack, Teams, ...) is a thin adapter over the same kernel: it turns a channel
payload into an `InboundMessage`, renders an `OutboundMessage` into the channel's native format,
links a channel user to an account once, and delivers outbox rows. Everything that decides or
writes happens behind it, in the concierge pack and the engine, under the person's own principal.

Rules every adapter inherits:
* `verify_signature` runs before anything is parsed; an unverifiable request is dropped.
* Buttons carry short command values (`confirm:<token>`), never data. A reserved decision is only
  ever a link to the re-authenticated web page: chat alone never completes one.
* Text is masked by the kernel before it is stored or reaches a model; adapters never log bodies.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol, runtime_checkable

import psycopg

from peopleos.kernel.channels import identity as _identity


@dataclass(frozen=True)
class Action:
    """A button. With `url` it is a link into the web app; otherwise `value` comes back as a command."""

    id: str
    label: str
    value: str = ""
    style: str = "default"  # default | primary | danger
    url: str | None = None


@dataclass
class InboundMessage:
    channel: str
    external_user_id: str
    text: str = ""
    action_value: str | None = None  # the pressed button's value
    kind: str = "message"  # message | action | command | system
    conversation_id: str = ""
    message_id: str = ""
    display_name: str = ""
    email: str = ""  # only when the channel itself vouches for it (verified workspace e-mail)
    metadata: dict[str, Any] = field(default_factory=dict)  # conversation reference for replies


@dataclass
class OutboundMessage:
    text: str
    kind: str = "answer"  # answer | confirm | card | pending | link | error
    title: str = ""
    facts: list[tuple[str, str]] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    footnote: str = ""
    link: str | None = None  # a web path such as /inbox?task=tsk_1; adapters make it absolute

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["facts"] = [[a, b] for a, b in self.facts]
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> OutboundMessage:
        return cls(
            text=str(d.get("text") or ""),
            kind=str(d.get("kind") or "answer"),
            title=str(d.get("title") or ""),
            facts=[(str(a), str(b)) for a, b in (d.get("facts") or [])],
            citations=[str(c) for c in (d.get("citations") or [])],
            actions=[Action(**a) for a in (d.get("actions") or [])],
            footnote=str(d.get("footnote") or ""),
            link=d.get("link"),
        )

    @classmethod
    def from_notification(cls, payload: Mapping[str, Any]) -> OutboundMessage:
        """An outbox row written by `notify()`: title, body, link and an optional card."""
        card = payload.get("card")
        facts: list[tuple[str, str]] = []
        if isinstance(card, dict):
            raw = card.get("facts") or {}
            if isinstance(raw, dict):
                facts = [(str(k), str(v)) for k, v in raw.items()]
        return cls(
            text=str(payload.get("body") or ""),
            kind="card" if card else "answer",
            title=str(payload.get("title") or ""),
            facts=facts,
            link=payload.get("link"),
        )


@runtime_checkable
class ChannelAdapter(Protocol):
    name: str
    configured: bool

    def verify_signature(self, headers: Mapping[str, str], body: bytes) -> bool: ...

    def receive(self, payload: Mapping[str, Any]) -> InboundMessage | None: ...

    def render(self, message: OutboundMessage) -> dict[str, Any]: ...

    def link_identity(
        self, conn: psycopg.Connection[Any], inbound: InboundMessage, code: str | None = None
    ) -> str | None: ...

    def resolve_user(
        self, conn: psycopg.Connection[Any], inbound: InboundMessage
    ) -> str | None: ...

    def deliver(
        self, conn: psycopg.Connection[Any], user_id: str, rendered: dict[str, Any]
    ) -> None: ...


class BaseChannelAdapter:
    """Identity linking shared by every adapter; subclasses add the channel-specific four."""

    name = "base"
    configured = False

    def __init__(self, *, web_url: str = "", link_by_email: bool = True) -> None:
        self.web_url = web_url.rstrip("/")
        self.link_by_email = link_by_email

    def absolute(self, path: str | None) -> str | None:
        if not path:
            return None
        if path.startswith(("http://", "https://")):
            return path
        return f"{self.web_url}{path if path.startswith('/') else '/' + path}"

    # ---- identity -------------------------------------------------------------------
    def resolve_user(self, conn: psycopg.Connection[Any], inbound: InboundMessage) -> str | None:
        row = _identity.lookup(conn, self.name, inbound.external_user_id)
        if row is None:
            return None
        if inbound.metadata:
            _identity.touch_metadata(conn, self.name, inbound.external_user_id, inbound.metadata)
        return str(row["user_id"])

    def link_identity(
        self, conn: psycopg.Connection[Any], inbound: InboundMessage, code: str | None = None
    ) -> str | None:
        if code:
            return _identity.redeem_link_code(
                conn,
                code,
                self.name,
                inbound.external_user_id,
                display=inbound.display_name,
                metadata=inbound.metadata,
            )
        if inbound.email and self.link_by_email:
            return _identity.link_by_email(
                conn,
                self.name,
                inbound.external_user_id,
                inbound.email,
                display=inbound.display_name,
                metadata=inbound.metadata,
            )
        return None

    # ---- channel specific -------------------------------------------------------------
    def verify_signature(self, headers: Mapping[str, str], body: bytes) -> bool:
        raise NotImplementedError

    def receive(self, payload: Mapping[str, Any]) -> InboundMessage | None:
        raise NotImplementedError

    def render(self, message: OutboundMessage) -> dict[str, Any]:
        raise NotImplementedError

    def deliver(
        self, conn: psycopg.Connection[Any], user_id: str, rendered: dict[str, Any]
    ) -> None:
        raise NotImplementedError
