"""Channels: the adapter contract plus identity links and outbox delivery (kernel side).

The adapters themselves (web, Slack, Teams) live in `peopleos/channels/`, an extension package
the kernel discovers but never depends on. See docs/CHANNELS.md.
"""

from __future__ import annotations

import importlib
import pkgutil

from peopleos.kernel.channels.base import (
    Action,
    BaseChannelAdapter,
    ChannelAdapter,
    InboundMessage,
    OutboundMessage,
)
from peopleos.settings import Settings, get_settings

__all__ = [
    "Action",
    "BaseChannelAdapter",
    "ChannelAdapter",
    "InboundMessage",
    "OutboundMessage",
    "load_adapters",
]

_NOT_ADAPTERS = {"api", "dispatch", "runner"}


def load_adapters(settings: Settings | None = None) -> dict[str, ChannelAdapter]:
    """Every module in `peopleos.channels` that exposes `build(settings)`, keyed by adapter name."""
    settings = settings or get_settings()
    try:
        pkg = importlib.import_module("peopleos.channels")
    except ModuleNotFoundError as exc:
        if exc.name != "peopleos.channels":
            raise
        return {}
    out: dict[str, ChannelAdapter] = {}
    for info in pkgutil.iter_modules(pkg.__path__):
        if info.name.startswith("_") or info.name in _NOT_ADAPTERS:
            continue
        mod = importlib.import_module(f"peopleos.channels.{info.name}")
        build = getattr(mod, "build", None)
        if build is None:
            continue
        adapter = build(settings)
        if adapter is not None:
            out[adapter.name] = adapter
    return out
