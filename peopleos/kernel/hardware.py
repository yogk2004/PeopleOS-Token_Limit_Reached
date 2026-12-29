"""Facts about this machine and what each local model can do here.

RAM, GPU/VRAM, CPU and free disk are read with psutil and nvidia-smi; every local model in the
catalogue is classified as `installed`, `downloadable` or `cannot_run` with the reason in words,
and an installed model can be measured with one real request (seconds to the first token,
tokens per second, peak RAM). Figures carry their provenance: `measured` or `estimated`.
The model router and the hardware CLI both read from here; nothing here writes anywhere.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from peopleos.kernel.models.config import ModelConfig
    from peopleos.kernel.models.providers import ModelProvider

INSTALLED = "installed"
DOWNLOADABLE = "downloadable"
CANNOT_RUN = "cannot_run"

# Speed priors for a model nobody has measured yet. A model's token rate is bounded by how fast
# its weights can be read once per token: memory bandwidth divided by the bytes it occupies.
# Both figures are conservative laptop values and every number derived from them says "estimated".
GPU_GBPS = 128.0  # a small laptop GPU (GTX 1650 class)
CPU_GBPS = 20.0  # dual-channel laptop DDR4
HEADROOM_GB = 0.5  # free RAM to leave untouched when judging what fits right now
MAX_RESERVE_GB = 3.5  # the OS plus the PeopleOS stack on a big machine
FULL_FRACTION = 0.85  # a model may take at most this share of the usable room
TIGHT_FRACTION = 0.70  # above this share it is flagged borderline
# Licences a model may be downloaded under without a person looking first.
VETTED_LICENCES = ("Apache-2.0", "MIT", "BSD-2-Clause", "BSD-3-Clause")


def gpu_info() -> dict[str, Any] | None:
    """NVIDIA only (nvidia-smi); other GPUs report None and the check falls back to RAM."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    name, total, used = [x.strip() for x in out.stdout.strip().splitlines()[0].split(",")[:3]]
    return {
        "name": name,
        "vram_total_gb": round(float(total) / 1024, 2),
        "vram_used_gb": round(float(used) / 1024, 2),
    }


def ram_info() -> dict[str, float] | None:
    """Total and available RAM in GB, or None when psutil cannot read them."""
    try:
        import psutil

        vm = psutil.virtual_memory()
    except Exception:  # noqa: BLE001 - psutil missing or unreadable
        return None
    return {"total_gb": round(vm.total / 1e9, 2), "available_gb": round(vm.available / 1e9, 2)}


def cpu_info() -> dict[str, Any]:
    """Logical/physical core counts and the processor name the OS reports."""
    try:
        import psutil

        logical, physical = psutil.cpu_count(logical=True), psutil.cpu_count(logical=False)
    except Exception:  # noqa: BLE001
        logical, physical = os.cpu_count(), None
    name = platform.processor() or os.environ.get("PROCESSOR_IDENTIFIER", "") or platform.machine()
    return {"logical": logical, "physical": physical, "name": name.strip()}


def models_dir() -> Path:
    """Where Ollama keeps its weights (OLLAMA_MODELS, else ~/.ollama/models)."""
    return Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")


def disk_info(path: Path | None = None) -> dict[str, Any] | None:
    """Free and total space in GB on the drive that holds the local model weights."""
    target = path or models_dir()
    while not target.exists() and target.parent != target:
        target = target.parent
    try:
        usage = shutil.disk_usage(target)
    except OSError:
        return None
    return {
        "total_gb": round(usage.total / 1e9, 1),
        "free_gb": round(usage.free / 1e9, 1),
        "path": str(target),
    }


@dataclass(frozen=True)
class MachineSpecs:
    """The figures a fit decision needs; `source` says whether they were read or injected."""

    ram_total_gb: float | None = None
    ram_available_gb: float | None = None
    vram_total_gb: float | None = None
    vram_used_gb: float | None = None
    gpu_name: str = ""
    cpus: int | None = None
    cpu_name: str = ""
    disk_free_gb: float | None = None
    disk_total_gb: float | None = None
    host_os: str = ""
    source: str = "measured"  # measured | injected
    measured_at: str = ""

    @classmethod
    def live(cls) -> MachineSpecs:
        ram = ram_info() or {}
        gpu = gpu_info() or {}
        cpu = cpu_info()
        disk = disk_info() or {}
        return cls(
            ram_total_gb=ram.get("total_gb"),
            ram_available_gb=ram.get("available_gb"),
            vram_total_gb=gpu.get("vram_total_gb"),
            vram_used_gb=gpu.get("vram_used_gb"),
            gpu_name=str(gpu.get("name") or ""),
            cpus=cpu.get("logical"),
            cpu_name=str(cpu.get("name") or ""),
            disk_free_gb=disk.get("free_gb"),
            disk_total_gb=disk.get("total_gb"),
            host_os=f"{platform.system()} {platform.release()}",
            source="measured",
            measured_at=datetime.now(UTC).isoformat(timespec="minutes"),
        )

    @classmethod
    def injected(
        cls,
        ram_total_gb: float,
        ram_available_gb: float | None = None,
        vram_total_gb: float | None = None,
        *,
        disk_free_gb: float | None = 200.0,
    ) -> MachineSpecs:
        """Specs for tests and dry runs; `source` says so wherever they are shown."""
        return cls(
            ram_total_gb=ram_total_gb,
            ram_available_gb=ram_total_gb * 0.6 if ram_available_gb is None else ram_available_gb,
            vram_total_gb=vram_total_gb,
            gpu_name="injected GPU" if vram_total_gb else "",
            cpus=8,
            cpu_name="injected",
            disk_free_gb=disk_free_gb,
            disk_total_gb=disk_free_gb,
            host_os="injected",
            source="injected",
            measured_at=datetime.now(UTC).isoformat(timespec="minutes"),
        )

    def reserve_gb(self) -> float:
        """RAM the OS and the rest of the stack keep for themselves: grows with the machine."""
        total = self.ram_total_gb or 0.0
        return round(min(MAX_RESERVE_GB, 0.35 * total + 0.5), 2)

    def room_gb(self) -> float | None:
        """Memory a model may occupy at all: VRAM plus RAM beyond the reserve."""
        if self.ram_total_gb is None:
            return None
        return round((self.vram_total_gb or 0.0) + max(self.ram_total_gb - self.reserve_gb(), 0), 2)

    def room_now_gb(self) -> float | None:
        """Memory a model could occupy right now: VRAM plus free RAM beyond a small headroom."""
        if self.ram_available_gb is None:
            return None
        return round((self.vram_total_gb or 0.0) + max(self.ram_available_gb - HEADROOM_GB, 0), 2)

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["reserve_gb"] = self.reserve_gb()
        d["room_gb"] = self.room_gb()
        d["room_now_gb"] = self.room_now_gb()
        return d


def licence_vetted(licence: str) -> bool:
    """True when weights under this licence may be pulled without a person looking first."""
    text = (licence or "").strip()
    return any(text.startswith(v) for v in VETTED_LICENCES)


def estimate_tokens_per_s(need_gb: float | None, specs: MachineSpecs) -> float | None:
    """Bandwidth-bound estimate: the share of the weights that fits in VRAM streams at GPU speed,
    the rest at RAM speed. Honest to within a factor of two; always labelled estimated."""
    if not need_gb or need_gb <= 0:
        return None
    vram = specs.vram_total_gb or 0.0
    gpu_share = min(1.0, vram / need_gb) if vram else 0.0
    gpu_rate = GPU_GBPS / need_gb
    cpu_rate = CPU_GBPS / need_gb
    rate = 1.0 / (gpu_share / gpu_rate + (1.0 - gpu_share) / cpu_rate)
    return round(rate, 1)


@dataclass(frozen=True)
class ModelFit:
    """One local model on this machine: can it run, and how fast (measured or estimated)."""

    key: str
    name: str
    status: str  # installed | downloadable | cannot_run
    reason: str
    borderline: bool = False
    ram_needed_gb: float | None = None
    download_gb: float | None = None
    tokens_per_s: float | None = None
    speed_source: str = ""  # measured | estimated | ""
    first_token_s: float | None = None
    peak_ram_gb: float | None = None
    measured_at: str = ""
    licence: str = ""
    licence_vetted: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def runnable(self) -> bool:
        return self.status != CANNOT_RUN

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["runnable"] = self.runnable
        return d


def classify(
    model: ModelConfig,
    specs: MachineSpecs,
    installed: set[str] | frozenset[str],
    *,
    measured: dict[str, Any] | None = None,
    ollama_ok: bool = True,
) -> ModelFit:
    """Decide what a local model is on this machine, with the reason a person can act on."""
    need = model.ram_needed_gb
    download = model.approx_download_gb
    room = specs.room_gb()
    room_now = specs.room_now_gb()
    is_installed = model.name in installed
    base: dict[str, Any] = {
        "key": model.key,
        "name": model.name,
        "ram_needed_gb": need,
        "download_gb": download,
        "licence": model.licence,
        "licence_vetted": licence_vetted(model.licence),
    }
    m = measured or {}
    if m.get("ok"):
        speed: dict[str, Any] = {
            "tokens_per_s": m.get("tokens_per_s"),
            "speed_source": "measured",
            "first_token_s": m.get("first_token_s"),
            "peak_ram_gb": m.get("peak_ram_gb"),
            "measured_at": str(m.get("measured_at") or ""),
            "detail": {k: v for k, v in m.items() if k not in ("ok",)},
        }
    else:
        est = estimate_tokens_per_s(need, specs)
        speed = {
            "tokens_per_s": est,
            "speed_source": "estimated" if est is not None else "",
            "detail": {"error": m["detail"]} if m and m.get("detail") else {},
        }
    vram = specs.vram_total_gb or 0.0
    total = specs.ram_total_gb
    if not ollama_ok:
        return ModelFit(
            status=CANNOT_RUN,
            reason="Ollama is not reachable (start it or set OLLAMA_BASE_URL)",
            **base,
            **speed,
        )
    tight_now = need is not None and room_now is not None and need > room_now
    now_text = (
        f"; tight right now: {room_now:g} GB free across VRAM and RAM"
        if tight_now and room_now is not None
        else ""
    )
    if is_installed:
        text = "installed"
        if need is not None:
            text += f"; needs about {need:g} GB"
        return ModelFit(
            status=INSTALLED, reason=text + now_text, borderline=tight_now, **base, **speed
        )
    if need is None:
        return ModelFit(
            status=DOWNLOADABLE,
            reason="RAM need unknown; assumed to fit",
            borderline=True,
            **base,
            **speed,
        )
    if room is not None and need > room * FULL_FRACTION:
        offer = f"{vram:g} GB VRAM and {total:g} GB RAM" if vram else f"{total:g} GB RAM, no GPU"
        return ModelFit(
            status=CANNOT_RUN,
            reason=(
                f"needs about {need:g} GB; this machine offers {offer} "
                f"({room:g} GB usable after {specs.reserve_gb():g} GB for the OS and the stack)"
            ),
            **base,
            **speed,
        )
    if download and specs.disk_free_gb is not None and download + 1.0 > specs.disk_free_gb:
        return ModelFit(
            status=CANNOT_RUN,
            reason=f"needs about {download:g} GB of disk, {specs.disk_free_gb:g} GB free",
            **base,
            **speed,
        )
    tight_room = room is not None and need > room * TIGHT_FRACTION
    size = f"about {download:g} GB download; " if download else ""
    text = f"{size}needs about {need:g} GB"
    if tight_room and room is not None:
        text += f"; borderline: {need:g} of {room:g} GB usable"
    return ModelFit(
        status=DOWNLOADABLE,
        reason=text + now_text,
        borderline=tight_room or tight_now,
        **base,
        **speed,
    )


def _ollama_rss_gb() -> float:
    try:
        import psutil

        total = 0
        for p in psutil.process_iter(["name", "memory_info"]):
            name = (p.info.get("name") or "").lower()
            if "ollama" in name and p.info.get("memory_info"):
                total += p.info["memory_info"].rss
        return total / 1e9
    except Exception:  # noqa: BLE001
        return 0.0


def measure_model(
    provider: ModelProvider, model: ModelConfig, *, max_tokens: int = 48
) -> dict[str, Any]:
    """Load a local model and answer one short request. Returns measured figures: seconds to the
    first token (load plus prompt evaluation), tokens per second, peak RAM taken while answering
    (the larger of the system's free-RAM dip and Ollama's own growth). No company data is sent:
    the prompt is a fixed counting exercise."""
    from peopleos.kernel.models.providers import ChatMessage, ModelRequest, ProviderError

    try:
        import psutil
    except Exception:  # noqa: BLE001
        psutil = None

    def available() -> float:
        return float(psutil.virtual_memory().available) if psutil else 0.0

    samples: list[float] = []
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            samples.append(available())
            stop.wait(0.1)

    before = available()
    rss_before = _ollama_rss_gb()
    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    request = ModelRequest(
        [ChatMessage("user", "Count from one to twenty in words, separated by commas.")],
        json_output=False,
        max_tokens=max_tokens,
        temperature=0.0,
    )
    t0 = time.perf_counter()
    try:
        resp = provider.chat(model, request)
    except ProviderError as exc:
        stop.set()
        return {"ok": False, "detail": str(exc), "measured_at": _now()}
    finally:
        stop.set()
        sampler.join(timeout=1.0)
    wall = time.perf_counter() - t0
    usage = resp.raw_usage or {}
    eval_count = int(usage.get("eval_count") or resp.tokens_out or 0)
    eval_s = float(usage.get("eval_duration") or 0) / 1e9
    load_s = float(usage.get("load_duration") or 0) / 1e9
    prompt_s = float(usage.get("prompt_eval_duration") or 0) / 1e9
    if eval_s > 0 and eval_count:
        tokens_per_s: float | None = round(eval_count / eval_s, 1)
    elif wall > 0 and eval_count:
        tokens_per_s = round(eval_count / wall, 1)
    else:
        tokens_per_s = None
    dip = max(0.0, (before - min(samples, default=before)) / 1e9)
    growth = max(0.0, _ollama_rss_gb() - rss_before)
    return {
        "ok": True,
        "tokens_per_s": tokens_per_s,
        "first_token_s": round(load_s + prompt_s, 2) if (load_s or prompt_s) else round(wall, 2),
        "load_s": round(load_s, 2),
        "wall_s": round(wall, 2),
        "tokens_out": eval_count,
        "peak_ram_gb": round(max(dip, growth), 2),
        "served_model": resp.served_model,
        "measured_at": _now(),
    }


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
