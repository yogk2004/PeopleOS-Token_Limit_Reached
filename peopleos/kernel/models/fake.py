"""A scripted, in-process provider for tests and the benchmark's fault injection.

It never touches the network. Script it with dicts (returned as JSON), strings, or exceptions;
`fail_rate` injects retryable 503s at random so failover and retry paths get exercised.
"""

from __future__ import annotations

import json
import random
from collections import deque
from typing import Any

from peopleos.kernel.models.config import Hosting, ModelConfig, ProviderConfig
from peopleos.kernel.models.providers import ModelRequest, ModelResponse, ProviderError


class FakeProvider:
    def __init__(
        self,
        name: str = "fake",
        config: ProviderConfig | None = None,
        *,
        responses: list[Any] | None = None,
        latency_ms: int = 3,
        fail_rate: float = 0.0,
        seed: int = 7,
        installed: list[str] | None = None,
    ) -> None:
        self.name = name
        self.config = config or ProviderConfig(
            type="ollama",
            base_url="http://fake.invalid",
            hosting=Hosting(region="IN", location="in-process fake", production_ok=True),
        )
        self.script: deque[Any] = deque(responses or [])
        self.default: Any = {"label": "other", "confidence": 0.5}
        self.always: Any = None
        self.calls: list[tuple[str, ModelRequest]] = []
        self.latency_ms = latency_ms
        self.fail_rate = fail_rate
        self._rng = random.Random(seed)
        self.installed = installed  # None means every model is installed

    def chat(self, model: ModelConfig, request: ModelRequest) -> ModelResponse:
        self.calls.append((model.key, request))
        if self.installed is not None and model.name not in self.installed:
            raise ProviderError(
                f"{self.name}: model {model.name!r} is not installed", retryable=False, status=404
            )
        if self.fail_rate and self._rng.random() < self.fail_rate:
            raise ProviderError(f"{self.name}: injected fault", retryable=True, status=503)
        item = self.always
        if item is None:
            item = self.script.popleft() if self.script else self.default
        if isinstance(item, Exception):
            raise item
        text = item if isinstance(item, str) else json.dumps(item)
        prompt_chars = sum(len(m.content) for m in request.messages)
        return ModelResponse(
            text=text,
            tokens_in=max(1, prompt_chars // 4),
            tokens_out=max(1, len(text) // 4),
            latency_ms=self.latency_ms,
            model_name=model.name,
            provider=self.name,
            served_model=model.name,
            finish_reason="stop",
            compute_seconds=self.latency_ms / 1000 if self.config.is_local else 0.0,
        )

    def health(self) -> dict[str, Any]:
        return {"ok": True, "detail": "fake provider", "models": list(self.installed or [])}

    def installed_models(self) -> list[dict[str, Any]]:
        return [{"name": n, "size_gb": 0.0} for n in (self.installed or [])]

    @property
    def last_request(self) -> ModelRequest | None:
        return self.calls[-1][1] if self.calls else None
