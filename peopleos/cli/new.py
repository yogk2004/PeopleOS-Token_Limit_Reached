"""`peopleos new channel <name>`: scaffold an adapter, a fixture and a contract test."""

from __future__ import annotations

import json
import re
from pathlib import Path

import typer
from rich.console import Console

from peopleos.settings import REPO_ROOT

new_app = typer.Typer(help="Scaffold extensions: packs and channels.", no_args_is_help=True)
console = Console()

_ADAPTER = '''"""{title} channel adapter (scaffold from `peopleos new channel {name}`).

Fill in the four channel-specific methods. Identity linking, the concierge, masking and the
audit come from the kernel; keep this file about the transport only. See docs/CHANNELS.md.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import psycopg

from peopleos.kernel.channels.base import BaseChannelAdapter, InboundMessage, OutboundMessage
from peopleos.settings import Settings


class {cls}Adapter(BaseChannelAdapter):
    name = "{name}"

    def __init__(self, settings: Settings) -> None:
        super().__init__(web_url=settings.web_url, link_by_email=settings.channel_link_by_email)
        self.settings = settings
        self.configured = False  # TODO: True when the channel's secrets are present in .env

    def verify_signature(self, headers: Mapping[str, str], body: bytes) -> bool:
        """Check the channel's request signature. Return False for anything you cannot verify."""
        raise NotImplementedError("TODO: verify the {title} signature")

    def receive(self, payload: Mapping[str, Any]) -> InboundMessage | None:
        """Turn one channel payload into an InboundMessage, or None for events to ignore."""
        text = str(payload.get("text") or "")
        user = str(payload.get("user") or "")
        if not user or not text:
            return None
        return InboundMessage(channel=self.name, external_user_id=user, text=text)

    def render(self, message: OutboundMessage) -> dict[str, Any]:
        """Render an OutboundMessage in the channel's native format."""
        return {{
            "text": message.text,
            "facts": [list(f) for f in message.facts],
            "buttons": [
                {{"label": a.label, "value": a.value, "url": self.absolute(a.url)}} for a in message.actions
            ],
            "link": self.absolute(message.link),
        }}

    def deliver(self, conn: psycopg.Connection[Any], user_id: str, rendered: dict[str, Any]) -> None:
        """Send a rendered message to the linked channel user (used by the outbox drainer)."""
        raise NotImplementedError("TODO: send to {title}")


def build(settings: Settings) -> {cls}Adapter:
    return {cls}Adapter(settings)
'''

_TEST = '''"""Contract test for the {name} channel adapter: replays the recorded fixture."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from peopleos.channels.{name} import build
from peopleos.kernel.channels.base import InboundMessage, OutboundMessage
from peopleos.settings import get_settings

FIXTURES = Path(__file__).parent / "fixtures" / "channels"


@pytest.fixture
def adapter():
    return build(get_settings())


def test_receive_recorded_message(adapter):
    payload = json.loads((FIXTURES / "{name}_message.json").read_text(encoding="utf-8"))
    inbound = adapter.receive(payload)
    assert isinstance(inbound, InboundMessage)
    assert inbound.external_user_id and inbound.text


def test_render_has_text_and_buttons(adapter):
    out = OutboundMessage(text="Hello", kind="confirm")
    rendered = adapter.render(out)
    assert "Hello" in json.dumps(rendered)
'''


@new_app.command()
def channel(
    name: str = typer.Argument(..., help="short lowercase name, e.g. whatsapp"),
    title: str | None = typer.Option(None, "--title", help="human name for docstrings"),
) -> None:
    """Create peopleos/channels/<name>.py, a fixture and a contract test."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,30}", name):
        console.print("[red]name must be lowercase letters, digits or underscores[/red]")
        raise typer.Exit(1)
    if name in ("api", "dispatch", "runner", "web", "slack", "teams"):
        console.print(f"[red]{name} is taken[/red]")
        raise typer.Exit(1)
    title = title or name.replace("_", " ").title()
    cls = "".join(part.title() for part in name.split("_"))
    adapter_path = REPO_ROOT / "peopleos" / "channels" / f"{name}.py"
    fixture_path = REPO_ROOT / "tests" / "fixtures" / "channels" / f"{name}_message.json"
    test_path = REPO_ROOT / "tests" / f"test_channel_{name}.py"
    for p in (adapter_path, fixture_path, test_path):
        if p.exists():
            console.print(f"[red]{p.relative_to(REPO_ROOT)} already exists[/red]")
            raise typer.Exit(1)
    fixture_path.parent.mkdir(parents=True, exist_ok=True)
    _write(adapter_path, _ADAPTER.format(name=name, title=title, cls=cls))
    _write(
        fixture_path,
        json.dumps({"user": "U_EXAMPLE", "text": "what is the casual leave entitlement?"}, indent=2)
        + "\n",
    )
    _write(test_path, _TEST.format(name=name))
    for p in (adapter_path, fixture_path, test_path):
        console.print(f"[green]created[/green] {p.relative_to(REPO_ROOT)}")
    console.print(
        "Next: implement verify_signature and deliver, add the channel's secrets to .env.example,\n"
        f"run `uv run pytest tests/test_channel_{name}.py`, and describe the channel in docs/CHANNELS.md."
    )


@new_app.command()
def pack(
    name: str = typer.Argument(..., help="short lowercase name, e.g. travel_advance"),
    title: str | None = typer.Option(None, "--title", help="human name for docs and messages"),
) -> None:
    """Create packs/<name>/ from packs/_template (workflow, skills, rule, agent, API, README)
    and tests/test_pack_<name>.py. The kernel is not touched."""
    from peopleos.cli.scaffold import ScaffoldError, scaffold_pack

    try:
        created = scaffold_pack(REPO_ROOT, name, title)
    except ScaffoldError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    for p in created:
        console.print(f"[green]created[/green] {p.relative_to(REPO_ROOT)}")
    console.print(
        f"Next: edit the workflow and the rule, run `uv run peopleos pack check {name}`, then\n"
        f"`uv run pytest tests/test_pack_{name}.py`. Guide: docs/ADD_A_SERVICE_LINE.md"
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def register(app: typer.Typer) -> None:
    app.add_typer(new_app, name="new")
