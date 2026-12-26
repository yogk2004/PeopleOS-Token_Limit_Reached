"""Scaffolding behind `peopleos new pack`, `peopleos connector generate` and `peopleos pack check`.

Pure functions over a repository root, so the tests can run them against a temporary copy. The
kernel is never written to: a new service line is a directory under `packs/` plus a test file.
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PACK_NAME_RE = re.compile(r"[a-z][a-z0-9_]{1,30}")
RESERVED_PACK_NAMES = frozenset({"kernel", "template", "_template", "connectors", "test", "tests"})
KERNEL_INTERNALS = (
    "peopleos.kernel.engine.executor",
    "peopleos.kernel.pdp.pdp import PolicyDecisionPoint",
)


class ScaffoldError(ValueError):
    pass


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _title_for(name: str) -> str:
    return name.replace("_", " ").strip().capitalize()


# ---- peopleos new pack --------------------------------------------------------------------------
def scaffold_pack(root: Path, name: str, title: str | None = None) -> list[Path]:
    """Copy `packs/_template` to `packs/<name>` with every placeholder replaced, and add the
    pack's test file. Returns the files created."""
    if not PACK_NAME_RE.fullmatch(name) or name in RESERVED_PACK_NAMES:
        raise ScaffoldError("pack name: lowercase letters, digits or underscores, not reserved")
    template = root / "packs" / "_template"
    if not template.is_dir():
        raise ScaffoldError(f"template missing at {template}")
    target = root / "packs" / name
    if target.exists():
        raise ScaffoldError(f"{target.relative_to(root)} already exists")
    test_path = root / "tests" / f"test_pack_{name}.py"
    if test_path.exists():
        raise ScaffoldError(f"{test_path.relative_to(root)} already exists")
    title = title or _title_for(name)
    created: list[Path] = []

    def fill(text: str) -> str:
        return text.replace("__PACK__", name).replace("__Title__", title)

    for src in sorted(template.rglob("*")):
        if src.is_dir() or "__pycache__" in src.parts:
            continue
        rel = Path(fill(str(src.relative_to(template))))
        if src.name == "test_pack.py.tmpl":
            dest = test_path
        else:
            dest = target / rel
        _write(dest, fill(src.read_text(encoding="utf-8")))
        created.append(dest)
    return created


# ---- peopleos connector generate ---------------------------------------------------------------
@dataclass
class Operation:
    operation_id: str
    method: str
    path: str
    summary: str = ""
    path_params: list[str] = field(default_factory=list)
    has_body: bool = False

    @property
    def function(self) -> str:
        snake = re.sub(r"(?<!^)(?=[A-Z])", "_", self.operation_id).lower()
        return re.sub(r"[^a-z0-9_]", "_", snake).strip("_") or f"{self.method}_{self.path}"


def load_openapi(spec_path: Path) -> dict[str, Any]:
    text = spec_path.read_text(encoding="utf-8")
    data = json.loads(text) if spec_path.suffix.lower() == ".json" else yaml.safe_load(text)
    if not isinstance(data, dict) or "paths" not in data:
        raise ScaffoldError(f"{spec_path} is not an OpenAPI document with paths")
    return data


def operations(spec: dict[str, Any]) -> list[Operation]:
    out: list[Operation] = []
    for path, item in (spec.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        shared_params = item.get("parameters") or []
        for method in ("get", "post", "put", "patch", "delete"):
            op = item.get(method)
            if not isinstance(op, dict):
                continue
            params = [*shared_params, *(op.get("parameters") or [])]
            path_params = [
                str(p["name"]) for p in params if isinstance(p, dict) and p.get("in") == "path"
            ]
            op_id = str(op.get("operationId") or f"{method}_{re.sub(r'[^a-zA-Z0-9]+', '_', path)}")
            out.append(
                Operation(
                    operation_id=op_id,
                    method=method.upper(),
                    path=str(path),
                    summary=str(op.get("summary") or op.get("description") or "")[:120],
                    path_params=path_params,
                    has_body="requestBody" in op,
                )
            )
    if not out:
        raise ScaffoldError("the OpenAPI document declares no operations")
    return out


_CONNECTOR_SKILL = '''

def {fn}(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    """{summary} ({method} {path}). Generated stub: adjust the payload mapping."""
    connector = ctx.connectors.get("{name}")
    path = "{path}"{format_call}
    return connector.call("{method}", path, {payload}, ctx.idem_key)
'''

_CONNECTOR_SKILLS_HEADER = '''"""Skills for the `{name}` connector, generated from {spec} by `peopleos connector generate`.

Each function is one operation: path parameters come from the step's params, the body from
`params.payload`. The connector adds the idempotency key and the approval headers; the policy
decision point sees every call as the skill's declared action."""

from __future__ import annotations

from typing import Any
'''


def generate_connector(
    root: Path,
    name: str,
    spec_path: Path,
    *,
    pack: str | None = None,
    owner_role: str = "it_owner",
    base_url_env: str | None = None,
) -> dict[str, Any]:
    """Create (or extend) a pack with a connector definition and one skill stub per operation."""
    if not PACK_NAME_RE.fullmatch(name):
        raise ScaffoldError("connector name: lowercase letters, digits or underscores")
    spec = load_openapi(spec_path)
    ops = operations(spec)
    pack_name = pack or f"{name}_connector"
    pack_dir = root / "packs" / pack_name
    env_var = base_url_env or f"{name.upper()}_BASE_URL"
    created: list[Path] = []
    if not pack_dir.exists():
        if pack is not None:
            raise ScaffoldError(f"pack {pack} does not exist under packs/")
        _write(
            pack_dir / "pack.yaml",
            yaml.safe_dump(
                {
                    "pack": pack_name,
                    "version": "1.0.0",
                    "title": f"{_title_for(name)} connector",
                    "description": f"Connector and skills for {spec.get('info', {}).get('title', name)}, generated from {spec_path.name}.",
                    "owner_role": owner_role,
                    "requires_kernel": ">=0.1",
                },
                sort_keys=False,
                allow_unicode=True,
            ),
        )
        created.append(pack_dir / "pack.yaml")
    # connectors.yaml
    conn_path = pack_dir / "connectors.yaml"
    conn_doc = yaml.safe_load(conn_path.read_text(encoding="utf-8")) if conn_path.exists() else {}
    conn_items = list((conn_doc or {}).get("connectors") or [])
    if any(c.get("name") == name for c in conn_items):
        raise ScaffoldError(f"connector {name} already declared in {conn_path}")
    conn_items.append(
        {
            "name": name,
            "kind": "http",
            "owner_role": owner_role,
            "base_url_env": env_var,
            "description": str(spec.get("info", {}).get("title") or name),
        }
    )
    _write(
        conn_path, yaml.safe_dump({"connectors": conn_items}, sort_keys=False, allow_unicode=True)
    )
    created.append(conn_path)
    # skills.yaml + skills_<name>.py
    skills_path = pack_dir / "skills.yaml"
    skills_doc = (
        yaml.safe_load(skills_path.read_text(encoding="utf-8")) if skills_path.exists() else {}
    )
    skill_items = list((skills_doc or {}).get("skills") or [])
    module = f"skills_{name}.py"
    body = _CONNECTOR_SKILLS_HEADER.format(name=name, spec=spec_path.name)
    for op in ops:
        skill_name = f"{name}.{op.function}"
        if any(s.get("name") == skill_name for s in skill_items):
            continue
        skill_items.append(
            {
                "name": skill_name,
                "title": op.summary or f"{op.method} {op.path}",
                "action": f"{name}.{op.function}",
                "is_write": op.method != "GET",
                "data_classes": ["P1"],
                "connector": name,
                "python": f"{module}:{op.function}",
            }
        )
        fmt = ""
        if op.path_params:
            args = ", ".join(f'{p}=str(p["{p}"])' for p in op.path_params)
            fmt = f".format({args})"
        body += _CONNECTOR_SKILL.format(
            fn=op.function,
            summary=op.summary or op.operation_id,
            method=op.method,
            path=op.path,
            name=name,
            format_call=fmt,
            payload='dict(p.get("payload") or {})' if op.has_body or op.method != "GET" else "None",
        )
    _write(
        skills_path, yaml.safe_dump({"skills": skill_items}, sort_keys=False, allow_unicode=True)
    )
    _write(pack_dir / module, body)
    created += [skills_path, pack_dir / module]
    return {
        "pack": pack_name,
        "connector": name,
        "env_var": env_var,
        "operations": [op.operation_id for op in ops],
        "created": created,
    }


# ---- peopleos pack check -----------------------------------------------------------------------
def check_pack(root: Path, name: str) -> list[str]:
    """Static checks a pack must pass before it is loaded by a worker. Returns problems."""
    from peopleos.company.loader import default_company
    from peopleos.kernel.bootstrap import build_rules
    from peopleos.kernel.registry.loader import Registry

    problems: list[str] = []
    packs_dir = root / "packs"
    try:
        registry = Registry.load([packs_dir])
    except Exception as exc:  # noqa: BLE001 - the check reports, it does not crash
        return [f"packs do not load: {exc}"]
    if name not in registry.packs:
        return [f"no pack named {name} under {packs_dir}"]
    pack_dir = Path(registry.packs[name].path)
    try:
        rules, _cal = build_rules(default_company(), registry)
    except Exception as exc:  # noqa: BLE001
        return [f"rules do not load: {exc}"]
    known_rules = set(rules.rules)
    for wf in registry.workflows.values():
        if wf.pack != name:
            continue
        for step in wf.all_steps():
            if step.type == "skill" and step.skill:
                if step.skill not in registry.skills and step.skill not in _builtin_skills():
                    problems.append(f"{wf.workflow}/{step.id}: unknown skill {step.skill}")
            if step.type == "agent" and step.agent and step.agent not in registry.agents:
                problems.append(f"{wf.workflow}/{step.id}: unknown agent {step.agent}")
            if step.type == "rule" and step.rule and step.rule not in known_rules:
                problems.append(f"{wf.workflow}/{step.id}: unknown rule {step.rule}")
            if step.type == "human_task" and not step.assignees and not step.action:
                problems.append(
                    f"{wf.workflow}/{step.id}: a human task names assignees or a reserved action"
                )
            if step.fallback_rule and step.fallback_rule not in known_rules:
                problems.append(
                    f"{wf.workflow}/{step.id}: unknown fallback rule {step.fallback_rule}"
                )
    for skill in registry.skills.values():
        if skill.pack != name or not skill.python:
            continue
        file_part = skill.python.split(":", 1)[0]
        if not (pack_dir / file_part).exists():
            problems.append(f"skill {skill.name}: {file_part} is missing")
    own_rules = {
        rid
        for rid, rule in rules.rules.items()
        if Path(rule.path).resolve().is_relative_to(pack_dir.resolve())
    }
    for rid in sorted(own_rules):
        if not rules.rules[rid].tests:
            problems.append(f"rule {rid} has no golden tests")
    for report in rules.run_golden_tests():
        if report["rule"] in own_rules and not report["ok"]:
            problems.append(f"golden test failed: {report['rule']} :: {report['test']}")
    for py in pack_dir.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        for needle in KERNEL_INTERNALS:
            if needle in text:
                problems.append(f"{py.name} reaches into kernel internals ({needle})")
    return problems


def _builtin_skills() -> set[str]:
    from peopleos.kernel.engine.skills import BUILTIN

    return set(BUILTIN)


def remove_scaffold(root: Path, name: str) -> None:
    """Undo `scaffold_pack` (used by the tests)."""
    shutil.rmtree(root / "packs" / name, ignore_errors=True)
    (root / "tests" / f"test_pack_{name}.py").unlink(missing_ok=True)
