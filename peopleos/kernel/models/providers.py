"""Thin provider adapters over httpx (ADR-007: no SDKs, no LiteLLM).

Three wire protocols cover every provider we use: Ollama's `/api/chat`, the OpenAI-compatible
`/chat/completions` (Groq, vLLM, any custom endpoint) and Gemini's `generateContent`. Each adapter
does exactly three things: build the request, map the response to `ModelResponse`, and translate
failures into `ProviderError` with a `retryable` flag that the gateway uses for failover. API keys
are read from the environment at call time and never logged; provider error bodies are masked
before they are raised because a provider may echo the prompt back.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

import httpx

from peopleos.kernel.models.config import ModelConfig, ModelsConfig, ProviderConfig
from peopleos.kernel.pii.patterns import mask_text


@dataclass(frozen=True)
class ChatMessage:
    role: str  # system | user | assistant
    content: str


@dataclass
class ModelRequest:
    messages: list[ChatMessage]
    json_output: bool = True
    json_schema: dict[str, Any] | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    timeout_seconds: float | None = None


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json_text(text: str) -> dict[str, Any] | None:
    """Tolerant JSON extraction: strips code fences and anything around the outermost object."""
    candidate = _FENCE.sub("", text.strip()).strip()
    start, end = candidate.find("{"), candidate.rfind("}")
    attempts = [candidate]
    if start >= 0 and end > start:
        attempts.append(candidate[start : end + 1])
    for attempt in attempts:
        try:
            value = json.loads(attempt)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


@dataclass
class ModelResponse:
    text: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    model_name: str
    provider: str
    served_model: str = ""
    finish_reason: str = ""
    compute_seconds: float = 0.0  # local models: wall time the server reports for the call
    reasoning_tokens: int = 0
    raw_usage: dict[str, Any] = field(default_factory=dict)

    def json(self) -> dict[str, Any] | None:
        return parse_json_text(self.text)


class ProviderError(Exception):
    def __init__(
        self,
        message: str,
        *,
        retryable: bool,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after


@runtime_checkable
class ModelProvider(Protocol):
    name: str
    config: ProviderConfig

    def chat(self, model: ModelConfig, request: ModelRequest) -> ModelResponse: ...

    def health(self) -> dict[str, Any]: ...


RETRYABLE_STATUSES = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


def _retry_after(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("retry-after")
    try:
        return float(raw) if raw else None
    except ValueError:
        return None


def _error_detail(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        err = body.get("error", body) if isinstance(body, dict) else body
        detail = err.get("message", json.dumps(err)) if isinstance(err, dict) else str(err)
    except ValueError:
        detail = resp.text
    return mask_text(str(detail)[:300])[0]


class _HttpProvider:
    """Shared plumbing: base URL, key lookup, POST with error mapping."""

    def __init__(
        self,
        name: str,
        config: ProviderConfig,
        *,
        client: httpx.Client | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.name = name
        self.config = config
        self._env = env
        self.client = client or httpx.Client(
            timeout=httpx.Timeout(config.timeout_seconds, connect=10.0)
        )

    @property
    def env(self) -> Mapping[str, str]:
        return self._env if self._env is not None else os.environ

    @property
    def base_url(self) -> str:
        base = self.config.base_url
        if not base and self.config.base_url_env:
            base = self.env.get(self.config.base_url_env, "")
        return base.rstrip("/")

    def api_keys(self) -> list[str]:
        keys: list[str] = []
        for var in (self.config.api_key_env, self.config.api_key_env_fallback):
            value = self.env.get(var, "") if var else ""
            if value:
                keys.append(value)
        return keys

    def _timeout(self, request: ModelRequest) -> httpx.Timeout:
        seconds = request.timeout_seconds or self.config.timeout_seconds
        return httpx.Timeout(seconds, connect=10.0)

    def _post(
        self, url: str, body: dict[str, Any], headers: dict[str, str], timeout: httpx.Timeout
    ) -> httpx.Response:
        if not self.base_url:
            raise ProviderError(
                f"{self.name}: no base URL (set {self.config.base_url_env or 'base_url'})",
                retryable=False,
            )
        try:
            resp = self.client.post(url, json=body, headers=headers, timeout=timeout)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                f"{self.name}: timed out after {timeout.read or 0:.0f}s", retryable=True
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"{self.name}: {exc.__class__.__name__}: {mask_text(str(exc))[0][:200]}",
                retryable=True,
            ) from exc
        if resp.status_code >= 400:
            raise ProviderError(
                f"{self.name}: HTTP {resp.status_code}: {_error_detail(resp)}",
                retryable=resp.status_code in RETRYABLE_STATUSES,
                status=resp.status_code,
                retry_after=_retry_after(resp),
            )
        return resp

    def _get(self, url: str, headers: dict[str, str], timeout: float = 5.0) -> Any:
        resp = self.client.get(url, headers=headers, timeout=timeout)
        resp.raise_for_status()
        return resp.json()


def _messages(request: ModelRequest) -> list[dict[str, str]]:
    return [{"role": m.role, "content": m.content} for m in request.messages]


# ---------------------------------------------------------------------------- Ollama (local)
class OllamaProvider(_HttpProvider):
    def chat(self, model: ModelConfig, request: ModelRequest) -> ModelResponse:
        body: dict[str, Any] = {
            "model": model.name,
            "messages": _messages(request),
            "stream": False,
            "options": {
                "temperature": (
                    request.temperature if request.temperature is not None else model.temperature
                ),
                "num_predict": request.max_tokens or model.max_tokens,
            },
            "keep_alive": model.extra.get("keep_alive", "15m"),
        }
        if request.json_output:
            use_schema = bool(request.json_schema) and bool(model.extra.get("schema_format"))
            body["format"] = request.json_schema if use_schema else "json"
        t0 = time.perf_counter()
        try:
            resp = self._post(f"{self.base_url}/api/chat", body, {}, self._timeout(request))
        except ProviderError as exc:
            if exc.status == 404:
                raise ProviderError(
                    f"ollama: model {model.name!r} is not installed; run `peopleos hardware pull`",
                    retryable=False,
                    status=404,
                ) from exc
            raise
        data = resp.json()
        latency = int((time.perf_counter() - t0) * 1000)
        message = data.get("message") or {}
        usage_keys = (
            "total_duration",
            "load_duration",
            "prompt_eval_duration",
            "eval_duration",
            "prompt_eval_count",
            "eval_count",
        )
        return ModelResponse(
            text=str(message.get("content") or ""),
            tokens_in=int(data.get("prompt_eval_count") or 0),
            tokens_out=int(data.get("eval_count") or 0),
            latency_ms=latency,
            model_name=model.name,
            provider=self.name,
            served_model=str(data.get("model") or model.name),
            finish_reason=str(data.get("done_reason") or ""),
            compute_seconds=float(data.get("total_duration") or 0) / 1e9,
            raw_usage={k: data.get(k) for k in usage_keys if k in data},
        )

    def health(self) -> dict[str, Any]:
        try:
            version = self._get(f"{self.base_url}/api/version", {}).get("version")
            models = [m["name"] for m in self.installed_models()]
            return {"ok": True, "version": version, "models": models, "base_url": self.base_url}
        except (httpx.HTTPError, ValueError, ProviderError) as exc:
            return {"ok": False, "detail": f"not reachable at {self.base_url}: {exc}"}

    def installed_models(self) -> list[dict[str, Any]]:
        data = self._get(f"{self.base_url}/api/tags", {})
        out: list[dict[str, Any]] = []
        for m in data.get("models", []):
            details = m.get("details") or {}
            out.append(
                {
                    "name": m.get("name"),
                    "size_gb": round(float(m.get("size") or 0) / 1e9, 2),
                    "quantization": details.get("quantization_level"),
                    "parameter_size": details.get("parameter_size"),
                    "family": details.get("family"),
                }
            )
        return out

    def pull(self, name: str, progress: Callable[[dict[str, Any]], None] | None = None) -> None:
        """Download a model, streaming progress lines to `progress`. Only the CLI calls this."""
        with self.client.stream(
            "POST", f"{self.base_url}/api/pull", json={"model": name, "stream": True}, timeout=None
        ) as resp:
            if resp.status_code >= 400:
                raise ProviderError(
                    f"ollama: pull failed with HTTP {resp.status_code}", retryable=False
                )
            for line in self._lines(resp):
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("error"):
                    raise ProviderError(f"ollama: {event['error']}", retryable=False)
                if progress:
                    progress(event)

    @staticmethod
    def _lines(resp: httpx.Response) -> Iterator[str]:
        yield from resp.iter_lines()


# ----------------------------------------------------------------- OpenAI-compatible (Groq, custom)
class OpenAICompatibleProvider(_HttpProvider):
    PASSTHROUGH = ("reasoning_effort", "top_p", "seed", "service_tier", "stop")

    def chat(self, model: ModelConfig, request: ModelRequest) -> ModelResponse:
        keys = self.api_keys()
        if self.config.api_key_env and not keys:
            raise ProviderError(
                f"{self.name}: {self.config.api_key_env} is not set in .env",
                retryable=False,
                status=401,
            )
        headers = {"Authorization": f"Bearer {keys[0]}"} if keys else {}
        body: dict[str, Any] = {
            "model": model.name,
            "messages": _messages(request),
            "temperature": (
                request.temperature if request.temperature is not None else model.temperature
            ),
            "max_tokens": request.max_tokens or model.max_tokens,
        }
        if request.json_output:
            if request.json_schema and model.extra.get("schema_format"):
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "answer", "schema": request.json_schema},
                }
            else:
                body["response_format"] = {"type": "json_object"}
        for key in self.PASSTHROUGH:
            if key in model.extra:
                body[key] = model.extra[key]
        t0 = time.perf_counter()
        resp = self._post(
            f"{self.base_url}/chat/completions", body, headers, self._timeout(request)
        )
        data = resp.json()
        latency = int((time.perf_counter() - t0) * 1000)
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        usage = data.get("usage") or {}
        details = usage.get("completion_tokens_details") or {}
        return ModelResponse(
            text=str(message.get("content") or ""),
            tokens_in=int(usage.get("prompt_tokens") or 0),
            tokens_out=int(usage.get("completion_tokens") or 0),
            latency_ms=latency,
            model_name=model.name,
            provider=self.name,
            served_model=str(data.get("model") or ""),
            finish_reason=str(choice.get("finish_reason") or ""),
            reasoning_tokens=int(details.get("reasoning_tokens") or 0),
            raw_usage=usage,
        )

    def health(self) -> dict[str, Any]:
        keys = self.api_keys()
        if self.config.api_key_env and not keys:
            return {"ok": False, "detail": f"{self.config.api_key_env} is not set in .env"}
        try:
            headers = {"Authorization": f"Bearer {keys[0]}"} if keys else {}
            data = self._get(f"{self.base_url}/models", headers)
            names = sorted(m.get("id", "") for m in data.get("data", []))
            return {"ok": True, "models": names, "base_url": self.base_url}
        except (httpx.HTTPError, ValueError) as exc:
            return {"ok": False, "detail": mask_text(str(exc))[0][:200]}


# ----------------------------------------------------------------------------------- Gemini
class GeminiProvider(_HttpProvider):
    def chat(self, model: ModelConfig, request: ModelRequest) -> ModelResponse:
        keys = self.api_keys()
        if not keys:
            raise ProviderError(
                f"{self.name}: {self.config.api_key_env} is not set in .env",
                retryable=False,
                status=401,
            )
        system = "\n\n".join(m.content for m in request.messages if m.role == "system")
        contents = [
            {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
            for m in request.messages
            if m.role != "system"
        ]
        generation: dict[str, Any] = {
            "temperature": (
                request.temperature if request.temperature is not None else model.temperature
            ),
            "maxOutputTokens": request.max_tokens or model.max_tokens,
        }
        if request.json_output:
            generation["responseMimeType"] = "application/json"
            if request.json_schema and model.extra.get("schema_format"):
                generation["responseSchema"] = request.json_schema
        if "thinking_level" in model.extra:
            generation["thinkingConfig"] = {"thinkingLevel": str(model.extra["thinking_level"])}
        elif "thinking_budget" in model.extra:
            generation["thinkingConfig"] = {"thinkingBudget": int(model.extra["thinking_budget"])}
        body: dict[str, Any] = {"contents": contents, "generationConfig": generation}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        url = f"{self.base_url}/models/{model.name}:generateContent"
        t0 = time.perf_counter()
        resp: httpx.Response | None = None
        for index, key in enumerate(keys):
            try:
                resp = self._post(url, body, {"x-goog-api-key": key}, self._timeout(request))
                break
            except ProviderError as exc:
                # The second key is a fallback for quota (429) or a key the project rejects (403).
                if exc.status in (429, 403) and index + 1 < len(keys):
                    continue
                raise
        assert resp is not None
        data = resp.json()
        latency = int((time.perf_counter() - t0) * 1000)
        feedback = data.get("promptFeedback") or {}
        if feedback.get("blockReason"):
            raise ProviderError(
                f"gemini: prompt blocked ({feedback['blockReason']})", retryable=False
            )
        candidates = data.get("candidates") or []
        if not candidates:
            raise ProviderError("gemini: empty response (no candidates)", retryable=True)
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(str(p.get("text") or "") for p in parts if not p.get("thought"))
        usage = data.get("usageMetadata") or {}
        thoughts = int(usage.get("thoughtsTokenCount") or 0)
        return ModelResponse(
            text=text,
            tokens_in=int(usage.get("promptTokenCount") or 0),
            tokens_out=int(usage.get("candidatesTokenCount") or 0) + thoughts,
            latency_ms=latency,
            model_name=model.name,
            provider=self.name,
            served_model=str(data.get("modelVersion") or ""),
            finish_reason=str(candidates[0].get("finishReason") or ""),
            reasoning_tokens=thoughts,
            raw_usage=usage,
        )

    def health(self) -> dict[str, Any]:
        keys = self.api_keys()
        if not keys:
            return {"ok": False, "detail": f"{self.config.api_key_env} is not set in .env"}
        try:
            data = self._get(f"{self.base_url}/models?pageSize=5", {"x-goog-api-key": keys[0]})
            return {
                "ok": True,
                "models": [
                    m.get("name", "").removeprefix("models/") for m in data.get("models", [])
                ],
                "keys": len(keys),
            }
        except (httpx.HTTPError, ValueError) as exc:
            return {"ok": False, "detail": mask_text(str(exc))[0][:200]}


HttpProvider = _HttpProvider  # the adapters that hold a client and an environment
PROVIDER_TYPES: dict[str, Callable[..., ModelProvider]] = {
    "ollama": OllamaProvider,
    "openai_compatible": OpenAICompatibleProvider,
    "gemini": GeminiProvider,
}


def build_providers(
    config: ModelsConfig,
    *,
    env: Mapping[str, str] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, ModelProvider]:
    """One adapter per configured provider. `env` overrides os.environ (settings supply keys)."""
    out: dict[str, ModelProvider] = {}
    for name, pcfg in config.providers.items():
        out[name] = PROVIDER_TYPES[pcfg.type](name, pcfg, client=client, env=env)
    return out
