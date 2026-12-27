"""Print the licence of every installed Python distribution and every web dependency.

Run `uv run python scripts/license_inventory.py` and paste the tables into LICENSES.md when
dependencies change. Direct dependencies come first, then dev dependencies, then transitive ones.
The web part reads web/node_modules/<name>/package.json for the packages listed in web/package.json.
"""

from __future__ import annotations

import importlib.metadata as md
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PERMISSIVE = re.compile(
    r"MIT|BSD|Apache|PSF|ISC|MPL|Python Software|Unlicense|0BSD|BlueOak|OFL|CC0|Zlib", re.I
)


def _name(spec: str) -> str:
    return re.split(r"[<>=!~\[; ]", spec, maxsplit=1)[0].lower().replace("_", "-")


def python_rows() -> list[tuple[str, str, str, str]]:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    direct = {_name(d) for d in pyproject["project"]["dependencies"]}
    dev: set[str] = set()
    for group in (pyproject.get("dependency-groups") or {}).values():
        dev |= {_name(d) for d in group if isinstance(d, str)}
    for extra in (pyproject["project"].get("optional-dependencies") or {}).values():
        dev |= {_name(d) for d in extra}
    rows = []
    for dist in md.distributions():
        name = dist.metadata["Name"]
        low = name.lower().replace("_", "-")
        licence = dist.metadata.get("License-Expression") or ""
        if not licence:
            classifiers = [
                c for c in dist.metadata.get_all("Classifier") or [] if c.startswith("License ::")
            ]
            licence = "; ".join(c.split("::")[-1].strip() for c in classifiers)
        if not licence:
            licence = (
                (dist.metadata.get("License") or "").splitlines()[0][:60]
                if dist.metadata.get("License")
                else ""
            )
        kind = "direct" if low in direct else ("dev" if low in dev else "transitive")
        rows.append(
            (kind, name, dist.version, licence or "UNKNOWN (check the wheel's LICENSE file)")
        )
    order = {"direct": 0, "dev": 1, "transitive": 2}
    return sorted(rows, key=lambda r: (order[r[0]], r[1].lower()))


def web_rows() -> list[tuple[str, str, str, str]]:
    web = ROOT / "web"
    pkg = json.loads((web / "package.json").read_text(encoding="utf-8"))
    kinds = {k: "direct" for k in pkg.get("dependencies", {})}
    kinds.update({k: "dev" for k in pkg.get("devDependencies", {})})
    rows = []
    for name, kind in kinds.items():
        meta_path = web / "node_modules" / name / "package.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            licence = meta.get("license") or "/".join(
                x.get("type", "") for x in meta.get("licenses", [])
            )
            rows.append((kind, name, meta.get("version", "?"), licence or "UNKNOWN"))
        except FileNotFoundError:
            rows.append((kind, name, "?", "not installed: run npm ci in web/"))
    return sorted(rows, key=lambda r: (r[0] != "direct", r[1]))


def main() -> int:
    flagged = 0
    print("## Python\n\n| kind | package | version | licence |\n|---|---|---|---|")
    for kind, name, version, licence in python_rows():
        mark = "" if PERMISSIVE.search(licence) else " **(check)**"
        flagged += bool(mark)
        print(f"| {kind} | {name} | {version} | {licence}{mark} |")
    print("\n## Web\n\n| kind | package | version | licence |\n|---|---|---|---|")
    for kind, name, version, licence in web_rows():
        mark = "" if PERMISSIVE.search(licence) else " **(check)**"
        flagged += bool(mark)
        print(f"| {kind} | {name} | {version} | {licence}{mark} |")
    print(f"\n{flagged} entries marked (check): not matched by the permissive-licence pattern.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
