"""Facts about this machine that the model router and the hardware CLI both need: RAM, GPU."""

from __future__ import annotations

import shutil
import subprocess
from typing import Any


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
