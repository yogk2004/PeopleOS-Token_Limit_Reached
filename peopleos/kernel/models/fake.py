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
        keys: list[str] | None = None,
    ) -> None:
        self.name = name
        self.config = config or ProviderConfig(
            type="ollama",
            base_url="http://fake.invalid",
            hosting=Hosting(region="IN", location="in-process fake", production_ok=True),
        )
        # Hosted fakes "have a key" unless a test takes it away (the router excludes keyless models).
        self.keys: list[str] = ["fake-key"] if keys is None else list(keys)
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

    def api_keys(self) -> list[str]:
        return list(self.keys)

    @property
    def base_url(self) -> str:
        return self.config.base_url or "http://fake.invalid"

    @property
    def last_request(self) -> ModelRequest | None:
        return self.calls[-1][1] if self.calls else None


class RoutingFakeProvider(FakeProvider):
    """A scripted provider that answers by the *shape* of the masked payload, so every pack
    agent gets a plausible, deterministic reply. Used by the tests and by the benchmark's
    `--scripted` mode (zero model cost; the ledger still records tokens and the compute time)."""

    def chat(self, model: ModelConfig, request: ModelRequest) -> ModelResponse:
        try:
            payload = json.loads(request.messages[-1].content)
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if "documents" in payload:
            ok = bool(payload.get("all_checks_passed")) and not payload.get("missing")
            self.default = {
                "decision": "accept" if ok else "needs_human",
                "issues": [] if ok else ["code flagged an issue"],
                "confidence": 0.93,
                "reasoning": "scripted",
            }
        elif "start_date" in payload:
            self.default = {
                "note": f"Welcome to the {payload.get('team')} team. See you on {payload.get('start_date')}.",
                "confidence": 0.9,
                "reasoning": "scripted",
            }
        elif "reply" in payload:
            self.default = {
                "sentiment": "positive",
                "themes": ["team", "tooling"],
                "follow_up": False,
                "confidence": 0.9,
                "reasoning": "scripted",
            }
        elif "notice_days" in payload:
            self.default = {
                "summary": (
                    f"Resignation with a {payload.get('notice_days')}-day notice; "
                    f"shortfall {payload.get('shortfall_days')} days; "
                    f"earned leave {payload.get('el_balance_days')} days."
                ),
                "confidence": 0.9,
                "reasoning": "scripted",
            }
        elif "passages" in payload:
            question = str(payload.get("question", "")).lower()
            passages = payload.get("passages") or []
            if "mars" in question or not passages:
                self.default = {
                    "answer": "The handbook does not cover this.",
                    "citations": [],
                    "confidence": 0.2,
                    "reasoning": "not covered",
                }
            else:
                first = passages[0] if isinstance(passages[0], dict) else {}
                self.default = {
                    "answer": f"According to the handbook: {str(first.get('text', ''))[:160]}",
                    "citations": [str(first.get("id", ""))],
                    "confidence": 0.9,
                    "reasoning": "scripted",
                }
        elif "utterance" in payload:
            u = str(payload.get("utterance", "")).lower()
            if "chutti" in u or "leave" in u or "off" in u:
                self.default = {
                    "intent": "leave_request",
                    "slots": {"leave_type": "CL", "from_date": None, "to_date": None},
                    "confidence": 0.9,
                    "reasoning": "scripted",
                }
            elif u.rstrip().endswith("?"):
                self.default = {
                    "intent": "policy_question",
                    "confidence": 0.85,
                    "reasoning": "scripted",
                }
            else:
                self.default = {"intent": "other", "confidence": 0.3, "reasoning": "scripted"}
        elif "facts" in payload and "question" in payload:
            facts = payload.get("facts") or []
            first = (
                facts[0] if isinstance(facts, list) and facts and isinstance(facts[0], dict) else {}
            )
            self.default = {
                "answer": (
                    f"Your {first.get('what', 'request')} is {first.get('state', 'in progress')}; "
                    f"it is waiting on {first.get('waiting_on', 'nobody')}. {first.get('next', '')}"
                ).strip(),
                "confidence": 0.9,
                "reasoning": "scripted",
            }
        elif "answers" in payload:
            self.default = {
                "sentiment": "neutral",
                "themes": ["growth", "manager"],
                "would_recommend": True,
                "follow_up": True,
                "confidence": 0.9,
                "reasoning": "scripted",
            }
        else:
            self.default = {"confidence": 0.2}
        return super().chat(model, request)
