"""API keys for hosted providers: kept only in `.env`, checked with a one-token call, never shown.

Nothing in this module returns, logs or audits a key's value. What leaves is the variable's
name, whether a value is present, and whether a test call with it worked.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from peopleos.settings import REPO_ROOT

if TYPE_CHECKING:
    from peopleos.kernel.models.config import ModelConfig, ModelsConfig, ProviderConfig
    from peopleos.kernel.models.providers import ModelProvider

log = logging.getLogger(__name__)

ENV_PATH = REPO_ROOT / ".env"
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
KEY_SUFFIXES = ("_API_KEY", "_BASE_URL")
REDACTED = "[key]"


def env_path() -> Path:
    """The `.env` file keys are written to; tests point this at a temporary file."""
    return ENV_PATH


def read_env_file(path: Path | None = None) -> dict[str, str]:
    """KEY=VALUE lines of a dotenv file (quotes stripped, comments and blanks skipped)."""
    target = path or env_path()
    out: dict[str, str] = {}
    if not target.exists():
        return out
    for raw in target.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :]
        name, _, value = line.partition("=")
        name = name.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if ENV_NAME_RE.match(name):
            out[name] = value
    return out


def set_env_value(name: str, value: str, path: Path | None = None) -> None:
    """Write NAME=value into `.env`, replacing the line when it exists; other lines untouched.
    The value is never logged. An empty value removes the line."""
    if not ENV_NAME_RE.match(name):
        raise ValueError("an environment variable name is upper-case letters, digits and _")
    value = value.strip()
    if any(ch in value for ch in "\r\n"):
        raise ValueError("a key is a single line")
    target = path or env_path()
    lines = target.read_text(encoding="utf-8").splitlines(keepends=True) if target.exists() else []
    newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    pattern = re.compile(rf"^\s*(export\s+)?{re.escape(name)}\s*=")
    out: list[str] = []
    done = False
    for line in lines:
        if pattern.match(line):
            if value and not done:
                out.append(f"{name}={value}{newline}")
            done = True  # a repeated line is dropped rather than left to shadow the new value
            continue
        out.append(line)
    if value and not done:
        if out and not out[-1].endswith(("\n", "\r\n")):
            out[-1] += newline
        out.append(f"{name}={value}{newline}")
    _atomic_write(target, "".join(out))
    log.info("env %s %s in %s", name, "set" if value else "removed", target.name)


def _atomic_write(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def key_vars(provider: ProviderConfig) -> list[str]:
    """The environment variable names a provider reads its key from (primary, then fallback)."""
    return [v for v in (provider.api_key_env, provider.api_key_env_fallback) if v]


def key_status(config: ModelsConfig, env: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """Per provider: which variables hold its key and whether any is present. Never the value."""
    out: dict[str, dict[str, Any]] = {}
    for name, pcfg in config.providers.items():
        names = key_vars(pcfg)
        present = [v for v in names if env.get(v)]
        base_url_env = pcfg.base_url_env
        out[name] = {
            "env": names,
            "present": bool(present) if names else True,
            "present_vars": present,
            "needs_key": bool(names),
            "base_url_env": base_url_env,
            "base_url_present": bool(pcfg.base_url or (base_url_env and env.get(base_url_env))),
        }
    return out


def scrub(text: str, secrets: list[str]) -> str:
    """Remove secret values from a message before it is shown, logged or stored."""
    out = text
    for s in secrets:
        if s and len(s) >= 6:
            out = out.replace(s, REDACTED)
    return out


def validate_key(provider: ModelProvider, model: ModelConfig, *secrets: str) -> tuple[bool, str]:
    """One-token test call through the provider adapter. Returns (ok, detail without secrets)."""
    from peopleos.kernel.models.providers import ChatMessage, ModelRequest, ProviderError

    request = ModelRequest(
        [ChatMessage("user", "Reply with the single word OK.")],
        json_output=False,
        max_tokens=4,
        temperature=0.0,
    )
    try:
        resp = provider.chat(model, request)
    except ProviderError as exc:
        return False, scrub(str(exc), list(secrets))
    except Exception as exc:  # noqa: BLE001 - a network error is a result here, not a crash
        return False, scrub(f"{type(exc).__name__}: {exc}", list(secrets))
    return True, f"answered in {resp.latency_ms} ms ({resp.served_model or model.name})"
