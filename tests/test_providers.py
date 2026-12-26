"""Provider adapters: request shape, usage parsing and error mapping, with a fake HTTP transport."""

from __future__ import annotations

import json

import httpx
import pytest

from peopleos.kernel.models.config import load_models_config
from peopleos.kernel.models.providers import (
    ChatMessage,
    GeminiProvider,
    ModelRequest,
    OllamaProvider,
    OpenAICompatibleProvider,
    ProviderError,
    parse_json_text,
)

CFG = load_models_config()
REQ = ModelRequest([ChatMessage("system", "Reply with JSON."), ChatMessage("user", '{"q": 1}')])


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_ollama_request_shape_and_usage():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "qwen2.5:1.5b",
                "message": {"role": "assistant", "content": '{"ok": true}'},
                "done_reason": "stop",
                "prompt_eval_count": 46,
                "eval_count": 21,
                "total_duration": 780_000_000,
                "load_duration": 1000,
            },
        )

    p = OllamaProvider(
        "ollama",
        CFG.providers["ollama"],
        client=_client(handler),
        env={"OLLAMA_BASE_URL": "http://ollama.test/"},
    )
    r = p.chat(CFG.model("qwen2.5-1.5b-local"), REQ)
    assert seen["url"] == "http://ollama.test/api/chat"
    assert seen["body"]["format"] == "json" and seen["body"]["stream"] is False
    assert seen["body"]["options"] == {"temperature": 0.1, "num_predict": 600}
    assert (r.tokens_in, r.tokens_out) == (46, 21) and r.json() == {"ok": True}
    assert r.compute_seconds == pytest.approx(0.78) and r.served_model == "qwen2.5:1.5b"


def test_ollama_missing_model_is_a_clear_non_retryable_error():
    p = OllamaProvider(
        "ollama",
        CFG.providers["ollama"],
        client=_client(
            lambda req: httpx.Response(404, json={"error": "model 'qwen2.5:7b' not found"})
        ),
        env={"OLLAMA_BASE_URL": "http://ollama.test"},
    )
    with pytest.raises(ProviderError) as exc:
        p.chat(CFG.model("qwen2.5-7b-local"), REQ)
    assert exc.value.status == 404 and not exc.value.retryable
    assert "hardware pull" in str(exc.value)


def test_openai_compatible_groq_shape_and_reasoning_tokens():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        seen["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-20b",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": '{"intent": "payslip", "confidence": 0.92}',
                            "reasoning": "short",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 151,
                    "completion_tokens": 49,
                    "completion_tokens_details": {"reasoning_tokens": 26},
                },
            },
        )

    p = OpenAICompatibleProvider(
        "groq", CFG.providers["groq"], client=_client(handler), env={"GROQ_API_KEY": "gsk_test"}
    )
    r = p.chat(CFG.model("gpt-oss-20b-groq"), REQ)
    assert seen["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert seen["auth"] == "Bearer gsk_test"
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert (
        seen["body"]["reasoning_effort"] == "low" and seen["body"]["model"] == "openai/gpt-oss-20b"
    )
    assert r.tokens_in == 151 and r.tokens_out == 49 and r.reasoning_tokens == 26
    assert r.json()["intent"] == "payslip" and r.served_model == "openai/gpt-oss-20b"


def test_openai_compatible_rate_limit_is_retryable_with_retry_after():
    p = OpenAICompatibleProvider(
        "groq",
        CFG.providers["groq"],
        client=_client(
            lambda req: httpx.Response(
                429, headers={"retry-after": "1.5"}, json={"error": {"message": "Rate limit"}}
            )
        ),
        env={"GROQ_API_KEY": "k"},
    )
    with pytest.raises(ProviderError) as exc:
        p.chat(CFG.model("gpt-oss-20b-groq"), REQ)
    assert exc.value.retryable and exc.value.status == 429 and exc.value.retry_after == 1.5


def test_openai_compatible_missing_key_fails_before_any_request():
    calls = []
    p = OpenAICompatibleProvider(
        "groq",
        CFG.providers["groq"],
        client=_client(lambda req: calls.append(1) or httpx.Response(200, json={})),
        env={},
    )
    with pytest.raises(ProviderError) as exc:
        p.chat(CFG.model("gpt-oss-20b-groq"), REQ)
    assert exc.value.status == 401 and not exc.value.retryable and not calls


def test_error_bodies_are_masked_before_they_are_raised():
    body = {"error": {"message": "failed_generation: Aadhaar 2345 6789 0123 call 9876543210"}}
    p = OpenAICompatibleProvider(
        "groq",
        CFG.providers["groq"],
        client=_client(lambda req: httpx.Response(400, json=body)),
        env={"GROQ_API_KEY": "k"},
    )
    with pytest.raises(ProviderError) as exc:
        p.chat(CFG.model("gpt-oss-20b-groq"), REQ)
    text = str(exc.value)
    assert "2345 6789 0123" not in text and "9876543210" not in text and "[AADHAAR]" in text


def test_gemini_shape_thinking_and_key_fallback():
    keys_seen = []

    def handler(request):
        keys_seen.append(request.headers.get("x-goog-api-key"))
        if len(keys_seen) == 1:
            return httpx.Response(429, json={"error": {"message": "quota exceeded"}})
        body = json.loads(request.content)
        assert str(request.url).endswith("/models/gemini-3.5-flash:generateContent")
        assert body["systemInstruction"]["parts"][0]["text"] == "Reply with JSON."
        assert body["contents"] == [{"role": "user", "parts": [{"text": '{"q": 1}'}]}]
        gen = body["generationConfig"]
        assert gen["responseMimeType"] == "application/json"
        assert gen["thinkingConfig"] == {"thinkingLevel": "minimal"}
        return httpx.Response(
            200,
            json={
                "modelVersion": "gemini-3.6-flash",
                "candidates": [
                    {"content": {"parts": [{"text": '{"ok": true}'}]}, "finishReason": "STOP"}
                ],
                "usageMetadata": {
                    "promptTokenCount": 11,
                    "candidatesTokenCount": 5,
                    "thoughtsTokenCount": 54,
                },
            },
        )

    p = GeminiProvider(
        "gemini",
        CFG.providers["gemini"],
        client=_client(handler),
        env={"GEMINI_API_KEY": "key-one", "GEMINI_API_KEY_2": "key-two"},
    )
    r = p.chat(CFG.model("gemini-3.5-flash"), REQ)
    assert keys_seen == ["key-one", "key-two"]
    assert r.served_model == "gemini-3.6-flash" and r.tokens_in == 11
    assert r.tokens_out == 59 and r.reasoning_tokens == 54 and r.json() == {"ok": True}


def test_gemini_blocked_prompt_is_not_retryable():
    p = GeminiProvider(
        "gemini",
        CFG.providers["gemini"],
        client=_client(
            lambda req: httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}})
        ),
        env={"GEMINI_API_KEY": "k"},
    )
    with pytest.raises(ProviderError) as exc:
        p.chat(CFG.model("gemini-3.5-flash-lite"), REQ)
    assert not exc.value.retryable and "blocked" in str(exc.value)


def test_parse_json_text_tolerates_fences_and_prose():
    assert parse_json_text('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_text('Sure! {"a": {"b": 2}} hope this helps') == {"a": {"b": 2}}
    assert parse_json_text("not json") is None
    assert parse_json_text("[1, 2]") is None
