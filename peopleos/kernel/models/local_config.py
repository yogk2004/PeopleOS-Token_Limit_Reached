"""`config/models.local.yaml`: what this machine's admins changed on top of `config/models.yaml`,
and the plan/apply that makes the running system match it.

The Models page and `peopleos models apply` share this code. The local file is gitignored and
holds only overrides (enabled flags, the routing preference, custom models and their providers);
`ModelsConfig.load` merges it over the catalogue. A plan lists what differs and what apply would
do: pull a missing local model (size and disk checked first, vetted licences only), check that
an enabled hosted provider has a key, and reload the pool. Apply is idempotent: a second run
finds nothing to do. Key values never pass through here.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from peopleos.kernel.errors import ConfigError
from peopleos.kernel.hardware import CANNOT_RUN, INSTALLED, ModelFit, licence_vetted
from peopleos.kernel.models import config as config_module
from peopleos.kernel.models.config import ModelsConfig, deep_merge

if TYPE_CHECKING:
    from peopleos.kernel.models.providers import ModelProvider

log = logging.getLogger(__name__)

HEADER = """# Per-machine model settings written by the Models page and `peopleos models apply`.
# Merged over config/models.yaml; gitignored. Edit by hand if you like: the same keys apply.
"""
PREFERENCES = ("lowest_cost", "balanced", "best_quality")
KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,47}$")
URL_RE = re.compile(r"^https?://[^\s/]+(?::\d+)?(?:/[^\s]*)?$")


def local_path() -> Path:
    """The override file; tests point `config.LOCAL_MODELS_PATH` elsewhere."""
    return config_module.LOCAL_MODELS_PATH


def read_local(path: Path | None = None) -> dict[str, Any]:
    target = path or local_path()
    if not target.exists():
        return {}
    try:
        data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"{target.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{target.name}: expected a mapping at the top level")
    return data


def write_local(data: dict[str, Any], path: Path | None = None) -> Path:
    """Write the overrides (pruned of empty sections) atomically and drop the config cache."""
    target = path or local_path()
    pruned = _prune(data)
    text = HEADER + (yaml.safe_dump(pruned, sort_keys=False, allow_unicode=True) if pruned else "")
    # validate before writing: a broken override must never take the running system down
    base = ModelsConfig.load(use_local=False)
    try:
        ModelsConfig.model_validate(deep_merge(base.model_dump(by_alias=True), pruned))
    except ValueError as exc:
        raise ConfigError(f"the change would make the model config invalid: {exc}") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".models.local.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    config_module.clear_config_caches()
    return target


def _prune(data: Any) -> Any:
    if isinstance(data, dict):
        out = {k: _prune(v) for k, v in data.items()}
        return {k: v for k, v in out.items() if v not in ({}, None)}
    return data


# ---- edits --------------------------------------------------------------------------------------
def set_enabled(key: str, enabled: bool, path: Path | None = None) -> dict[str, Any]:
    """Enable or disable a model. An override equal to the catalogue value is removed again."""
    base = ModelsConfig.load(use_local=False)
    data = read_local(path)
    models = data.setdefault("models", {})
    entry = models.setdefault(key, {})
    if key in base.models and base.models[key].enabled == enabled and "provider" not in entry:
        entry.pop("enabled", None)
    elif key in base.models or "provider" in entry:
        entry["enabled"] = enabled
    else:
        raise ConfigError(f"unknown model {key!r}")
    write_local(data, path)
    return data


def set_preference(preference: str, path: Path | None = None) -> dict[str, Any]:
    if preference not in PREFERENCES:
        raise ConfigError(f"preference must be one of {PREFERENCES}")
    base = ModelsConfig.load(use_local=False)
    data = read_local(path)
    routing = data.setdefault("routing", {})
    if base.routing.preference == preference:
        routing.pop("preference", None)
    else:
        routing["preference"] = preference
    write_local(data, path)
    return data


@dataclass
class CustomModelSpec:
    """An OpenAI-compatible model an admin adds from the Models page or the CLI."""

    key: str
    name: str
    base_url: str
    region: str = "UNKNOWN"
    location: str = ""
    price_in_usd_per_mtok: float = 0.0
    price_out_usd_per_mtok: float = 0.0
    api_key_env: str = ""
    params_b: float | None = None
    quality_prior: float | None = None
    context_window: int = 8192
    max_tokens: int = 600
    licence: str = ""
    allowed_data_classes: list[str] = field(default_factory=lambda: ["P0", "P1"])

    def provider_name(self) -> str:
        return "custom_" + re.sub(r"[^a-z0-9]+", "_", self.key.lower()).strip("_")

    def env_name(self) -> str:
        return (
            self.api_key_env
            or "CUSTOM_" + re.sub(r"[^A-Z0-9]+", "_", self.key.upper()).strip("_") + "_API_KEY"
        )

    def validate(self) -> None:
        if not KEY_RE.match(self.key):
            raise ConfigError("model key: lower-case letters, digits, dots, dashes; 2 to 48 chars")
        if not self.name.strip():
            raise ConfigError("the model name at the endpoint is required")
        if not URL_RE.match(self.base_url.strip()):
            raise ConfigError("base URL must be an http(s) URL such as https://host/v1")
        if "P3" in self.allowed_data_classes:
            raise ConfigError("P3 data may never reach a model")
        if self.price_in_usd_per_mtok < 0 or self.price_out_usd_per_mtok < 0:
            raise ConfigError("prices cannot be negative")
        if self.quality_prior is not None and not 0 <= self.quality_prior <= 1:
            raise ConfigError("quality prior is between 0 and 1")
        if not re.match(r"^[A-Z][A-Z0-9_]{2,63}$", self.env_name()):
            raise ConfigError("API key variable: upper-case letters, digits and _")


def add_custom_model(spec: CustomModelSpec, path: Path | None = None) -> dict[str, Any]:
    spec.validate()
    base = ModelsConfig.load(use_local=False)
    if spec.key in base.models:
        raise ConfigError(f"{spec.key!r} is already in config/models.yaml")
    data = read_local(path)
    providers = data.setdefault("providers", {})
    providers[spec.provider_name()] = {
        "type": "openai_compatible",
        "base_url": spec.base_url.strip().rstrip("/"),
        "api_key_env": spec.env_name(),
        "timeout_seconds": 60,
        "hosting": {
            "region": spec.region.strip().upper() or "UNKNOWN",
            "location": spec.location.strip() or "custom OpenAI-compatible endpoint",
            "production_ok": False,
            "note": "added on the Models page; region as entered, not verified",
        },
        "verified_on": "",
    }
    models = data.setdefault("models", {})
    models[spec.key] = {
        "provider": spec.provider_name(),
        "name": spec.name.strip(),
        "params_b": spec.params_b,
        "quality_prior": spec.quality_prior,
        "context_window": spec.context_window,
        "max_tokens": spec.max_tokens,
        "price_usd_per_mtok": {
            "in": spec.price_in_usd_per_mtok,
            "out": spec.price_out_usd_per_mtok,
        },
        "price_confidence": "unverified",
        "price_source": "entered on the Models page",
        "licence": spec.licence.strip(),
        "allowed_data_classes": list(spec.allowed_data_classes),
        "enabled": True,
        "note": f"custom model added {datetime.now(UTC).date().isoformat()}",
    }
    write_local(data, path)
    return data


def remove_custom_model(key: str, path: Path | None = None) -> dict[str, Any]:
    data = read_local(path)
    entry = (data.get("models") or {}).pop(key, None)
    if entry is None or "provider" not in entry:
        raise ConfigError(f"{key!r} is not a custom model from the local file")
    (data.get("providers") or {}).pop(entry["provider"], None)
    write_local(data, path)
    return data


# ---- plan ---------------------------------------------------------------------------------------
@dataclass
class PlanItem:
    """One difference or action. `blocked` says why apply will not do it on its own."""

    kind: str  # enable | disable | preference | custom_model | pull | key | reload
    subject: str
    detail: str
    size_gb: float | None = None
    blocked: str = ""
    done: str = ""  # filled by apply: "pulled", "ok", "skipped", an error

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def diff_items(base: ModelsConfig, effective: ModelsConfig) -> list[PlanItem]:
    """What the local file changes relative to the catalogue."""
    items: list[PlanItem] = []
    for key, model in effective.models.items():
        if key not in base.models:
            items.append(
                PlanItem(
                    "custom_model",
                    key,
                    f"{model.name} via {model.provider} ({effective.providers[model.provider].hosting.region})",
                )
            )
        elif base.models[key].enabled != model.enabled:
            items.append(
                PlanItem(
                    "enable" if model.enabled else "disable",
                    key,
                    "enabled by the local file" if model.enabled else "disabled by the local file",
                )
            )
    if base.routing.preference != effective.routing.preference:
        items.append(
            PlanItem(
                "preference",
                effective.routing.preference,
                f"routing preference {base.routing.preference} -> {effective.routing.preference}",
            )
        )
    return items


def action_items(
    effective: ModelsConfig,
    fits: Mapping[str, ModelFit],
    key_status: Mapping[str, Mapping[str, Any]],
    *,
    ollama_ok: bool,
    disk_free_gb: float | None,
) -> list[PlanItem]:
    """What apply would have to do so the enabled set can actually answer."""
    items: list[PlanItem] = []
    for key, model in effective.models.items():
        if not model.enabled:
            continue
        if effective.is_local(model):
            fit = fits.get(key)
            if fit is None or fit.status == INSTALLED:
                continue
            size = model.approx_download_gb
            item = PlanItem(
                "pull",
                key,
                f"download {model.name}" + (f" (about {size:g} GB)" if size else ""),
                size_gb=size,
            )
            if not ollama_ok:
                item.blocked = "Ollama is not reachable"
            elif fit.status == CANNOT_RUN:
                item.blocked = fit.reason
            elif not fit.licence_vetted:
                item.blocked = (
                    f"licence {model.licence or 'unknown'!r} is not on the vetted list; "
                    "a person pulls this one deliberately"
                )
            elif size and disk_free_gb is not None and size + 1.0 > disk_free_gb:
                item.blocked = f"needs about {size:g} GB of disk, {disk_free_gb:g} GB free"
            items.append(item)
        else:
            status = key_status.get(model.provider) or {}
            if status.get("needs_key") and not status.get("present"):
                names = status.get("env") or []
                items.append(
                    PlanItem(
                        "key",
                        key,
                        f"{model.provider} has no API key",
                        blocked=f"set {' or '.join(names)} (Models page or `peopleos models key set`)",
                    )
                )
            if status.get("base_url_present") is False:
                items.append(
                    PlanItem(
                        "key",
                        key,
                        f"{model.provider} has no base URL",
                        blocked=f"set {status.get('base_url_env')} in .env",
                    )
                )
    return items


def build_plan(
    effective: ModelsConfig,
    fits: Mapping[str, ModelFit],
    key_status: Mapping[str, Mapping[str, Any]],
    *,
    ollama_ok: bool,
    disk_free_gb: float | None,
    base: ModelsConfig | None = None,
) -> list[PlanItem]:
    base = base or ModelsConfig.load(use_local=False)
    return diff_items(base, effective) + action_items(
        effective, fits, key_status, ollama_ok=ollama_ok, disk_free_gb=disk_free_gb
    )


# ---- apply --------------------------------------------------------------------------------------
class PullTracker:
    """Progress of model downloads started by apply, for the page to poll. In memory, per process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, dict[str, Any]] = {}

    def start(self, key: str, name: str, size_gb: float | None) -> None:
        with self._lock:
            self._state[key] = {
                "key": key,
                "name": name,
                "size_gb": size_gb,
                "status": "starting",
                "percent": 0,
                "done": False,
                "error": "",
                "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
            }

    def update(self, key: str, event: Mapping[str, Any]) -> None:
        total = float(event.get("total") or 0)
        completed = float(event.get("completed") or 0)
        with self._lock:
            st = self._state.get(key)
            if st is None:
                return
            st["status"] = str(event.get("status") or st["status"])
            if total:
                st["percent"] = int(min(100, completed * 100 / total))

    def finish(self, key: str, error: str = "") -> None:
        with self._lock:
            st = self._state.get(key)
            if st is None:
                return
            st["done"] = True
            st["error"] = error
            st["status"] = "failed" if error else "done"
            st["percent"] = st["percent"] if error else 100

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            st = self._state.get(key)
            return dict(st) if st else None

    def active(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(s) for s in self._state.values()]


PULLS = PullTracker()


def apply_plan(
    items: list[PlanItem],
    *,
    ollama: ModelProvider | None,
    key_check: Callable[[str], tuple[bool, str]] | None = None,
    progress: Callable[[str, Mapping[str, Any]], None] | None = None,
    tracker: PullTracker | None = None,
    background: bool = False,
) -> list[PlanItem]:
    """Do what the plan says: pull unblocked local models (in a thread when `background`), run a
    one-token check on enabled hosted models with a key, mark everything else as a note.
    Returns the items with `done` filled in."""
    tracker = tracker or PULLS
    for item in items:
        if item.kind == "pull":
            if item.blocked:
                item.done = "skipped"
                continue
            if ollama is None or not hasattr(ollama, "pull"):
                item.done = "skipped: no local provider"
                continue
            if background:
                _pull_async(ollama, item, tracker)
                item.done = "started"
            else:
                item.done = _pull(ollama, item, tracker, progress)
        elif item.kind == "key":
            item.done = "skipped" if item.blocked else "ok"
        elif item.kind in ("enable", "disable", "preference", "custom_model"):
            if key_check is not None and item.kind in ("enable", "custom_model"):
                ok, detail = key_check(item.subject)
                item.done = f"checked: {detail}" if ok else f"check failed: {detail}"
            else:
                item.done = "ok"
        else:
            item.done = "ok"
    return items


def _pull(
    ollama: Any,
    item: PlanItem,
    tracker: PullTracker,
    progress: Callable[[str, Mapping[str, Any]], None] | None,
) -> str:
    from peopleos.kernel.models.providers import ProviderError

    name = item.detail.split(" ")[1] if item.detail.startswith("download ") else item.subject
    tracker.start(item.subject, name, item.size_gb)

    def on_event(ev: Mapping[str, Any]) -> None:
        tracker.update(item.subject, ev)
        if progress:
            progress(item.subject, ev)

    try:
        ollama.pull(name, on_event)
    except (ProviderError, OSError) as exc:
        tracker.finish(item.subject, str(exc))
        log.warning("pull of %s failed: %s", name, exc)
        return f"failed: {exc}"
    tracker.finish(item.subject)
    return "pulled"


def _pull_async(ollama: Any, item: PlanItem, tracker: PullTracker) -> None:
    current = tracker.get(item.subject)
    if current and not current["done"]:
        return  # already downloading
    name = item.detail.split(" ")[1] if item.detail.startswith("download ") else item.subject
    tracker.start(item.subject, name, item.size_gb)
    thread = threading.Thread(
        target=_pull, args=(ollama, item, tracker, None), name=f"pull-{item.subject}", daemon=True
    )
    thread.start()


def licence_note(licence: str) -> str:
    return "vetted" if licence_vetted(licence) else "needs a look"
