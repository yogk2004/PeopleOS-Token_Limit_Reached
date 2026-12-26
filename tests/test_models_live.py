"""Live provider calls. Off by default: set PEOPLEOS_LIVE_MODELS=1 (uses free-tier quota)."""

from __future__ import annotations

import os

import pytest

from peopleos.kernel.models.gateway import build_gateway
from peopleos.kernel.models.providers import ChatMessage, ModelRequest

pytestmark = [
    pytest.mark.model,
    pytest.mark.skipif(
        os.environ.get("PEOPLEOS_LIVE_MODELS") != "1",
        reason="set PEOPLEOS_LIVE_MODELS=1 to call the real providers",
    ),
]


def test_each_reachable_provider_answers_json(settings):
    gw = build_gateway(settings)
    answered = []
    for name, provider in gw.providers.items():
        health = provider.health()
        if not health.get("ok"):
            continue
        model = next(
            (m for m in gw.config.models.values() if m.provider == name and m.enabled), None
        )
        if model is None or (name == "ollama" and model.name not in health.get("models", [])):
            continue
        r = provider.chat(
            model,
            ModelRequest(
                [
                    ChatMessage("system", "Reply with a single JSON object and nothing else."),
                    ChatMessage("user", 'Return {"ok": true}'),
                ],
                max_tokens=200,
            ),
        )
        assert r.json() == {"ok": True} and r.tokens_in > 0, (name, r.text)
        answered.append(name)
    assert answered, "no provider was reachable"
