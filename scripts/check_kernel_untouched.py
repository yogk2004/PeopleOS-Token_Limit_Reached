"""CI guard: a change that adds or edits a pack must not touch the kernel.

Usage: python scripts/check_kernel_untouched.py <base_ref> <head_ref>
Fails when the diff touches both `packs/` (or `connectors/`, `channels/`) and `peopleos/kernel/`.
A kernel change is allowed on its own; a kernel change bundled with a pack change is the smell
the brief warns about ("adding a service line must not require a kernel edit").
"""

from __future__ import annotations

import subprocess
import sys

KERNEL_PREFIX = "peopleos/kernel/"
EXTENSION_PREFIXES = ("packs/", "connectors/", "peopleos/channels/", "policies/", "companies/")


def changed_files(base: str, head: str) -> list[str]:
    out = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...{head}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [line.strip().replace("\\", "/") for line in out.splitlines() if line.strip()]


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "origin/main"
    head = sys.argv[2] if len(sys.argv) > 2 else "HEAD"
    files = changed_files(base, head)
    kernel = [f for f in files if f.startswith(KERNEL_PREFIX)]
    ext = [f for f in files if f.startswith(EXTENSION_PREFIXES)]
    allow = (
        "[allow-kernel-change]"
        in subprocess.run(
            ["git", "log", "-1", "--pretty=%B", head], capture_output=True, text=True
        ).stdout
    )
    if kernel and ext and not allow:
        print("FAIL: this change edits both the kernel and an extension point:")
        for f in kernel:
            print("  kernel:", f)
        for f in ext[:10]:
            print("  extension:", f)
        print(
            "Packs must plug into the kernel without editing it. If the kernel change is a deliberate "
            "release, put [allow-kernel-change] in the commit message and explain why."
        )
        return 1
    print(f"ok: {len(kernel)} kernel file(s), {len(ext)} extension file(s) changed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
