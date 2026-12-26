"""Load packs from disk.

A pack is a directory with `pack.yaml`, `workflows/*.yaml`, optional `skills.yaml`, `agents.yaml`,
`connectors.yaml`, `policies/*.yaml` and `migrations/*.sql`. The kernel never imports pack code at
load time; Python skills are resolved lazily when a step runs. Duplicate names across packs are a
configuration error, so a pack can never shadow another or the kernel's built-in skills.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from peopleos.kernel.errors import ConfigError
from peopleos.kernel.registry.models import (
    AgentDef,
    ConnectorDef,
    PackManifest,
    SkillDef,
    WorkflowDef,
)
from peopleos.settings import REPO_ROOT

DEFAULT_PACKS_DIR = REPO_ROOT / "packs"


def _yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc


def _validation_error(path: Path, exc: ValidationError) -> ConfigError:
    lines = [f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()]
    return ConfigError(f"{path}: " + "; ".join(lines))


class Registry:
    def __init__(self) -> None:
        self.packs: dict[str, PackManifest] = {}
        self.workflows: dict[str, WorkflowDef] = {}
        self.skills: dict[str, SkillDef] = {}
        self.agents: dict[str, AgentDef] = {}
        self.connectors: dict[str, ConnectorDef] = {}
        self.policy_dirs: list[Path] = []
        self.migration_files: list[Path] = []
        self.api_files: list[tuple[str, Path]] = []  # (pack, path): FastAPI routers a pack adds
        self._python_cache: dict[str, Callable[..., Any]] = {}

    # ---- loading ----------------------------------------------------------------------
    @classmethod
    def load(cls, roots: Iterable[Path] | None = None) -> Registry:
        reg = cls()
        for root in roots or [DEFAULT_PACKS_DIR]:
            if not root.exists():
                continue
            for pack_dir in sorted(p for p in root.iterdir() if p.is_dir()):
                if pack_dir.name.startswith("_") or not (pack_dir / "pack.yaml").exists():
                    continue
                reg.load_pack(pack_dir)
        return reg

    def load_pack(self, pack_dir: Path) -> PackManifest:
        raw = _yaml(pack_dir / "pack.yaml") or {}
        try:
            manifest = PackManifest(**raw, path=str(pack_dir))
        except ValidationError as exc:
            raise _validation_error(pack_dir / "pack.yaml", exc) from exc
        if manifest.pack in self.packs:
            raise ConfigError(
                f"pack {manifest.pack} is defined twice ({self.packs[manifest.pack].path} and {pack_dir})"
            )
        self.packs[manifest.pack] = manifest
        for wf_path in sorted((pack_dir / "workflows").glob("*.yaml")):
            data = _yaml(wf_path) or {}
            data.setdefault("pack", manifest.pack)
            try:
                wf = WorkflowDef(**data, source_path=str(wf_path))
            except ValidationError as exc:
                raise _validation_error(wf_path, exc) from exc
            if wf.workflow in self.workflows:
                raise ConfigError(f"workflow {wf.workflow} defined twice")
            self.workflows[wf.workflow] = wf
        self._load_list(pack_dir / "skills.yaml", "skills", SkillDef, self.skills, manifest.pack)
        self._load_list(pack_dir / "agents.yaml", "agents", AgentDef, self.agents, manifest.pack)
        self._load_list(
            pack_dir / "connectors.yaml", "connectors", ConnectorDef, self.connectors, manifest.pack
        )
        if (pack_dir / "policies").is_dir():
            self.policy_dirs.append(pack_dir / "policies")
        if (pack_dir / "migrations").is_dir():
            self.migration_files.extend(sorted((pack_dir / "migrations").glob("*.sql")))
        if (pack_dir / "api.py").exists():
            self.api_files.append((manifest.pack, pack_dir / "api.py"))
        return manifest

    def _load_list(
        self, path: Path, key: str, model: type[Any], target: dict[str, Any], pack: str
    ) -> None:
        if not path.exists():
            return
        raw = _yaml(path) or {}
        items = raw.get(key, raw) if isinstance(raw, dict) else raw
        for item in items or []:
            try:
                obj = model(**item, pack=pack)
            except ValidationError as exc:
                raise _validation_error(path, exc) from exc
            if obj.name in target:
                raise ConfigError(
                    f"{key[:-1]} {obj.name} defined twice (packs {target[obj.name].pack} and {pack})"
                )
            target[obj.name] = obj

    # ---- lookups ----------------------------------------------------------------------
    def workflow(self, name: str) -> WorkflowDef:
        try:
            return self.workflows[name]
        except KeyError:
            raise ConfigError(f"unknown workflow {name}") from None

    def skill(self, name: str) -> SkillDef:
        try:
            return self.skills[name]
        except KeyError:
            raise ConfigError(f"unknown skill {name}") from None

    def agent(self, name: str) -> AgentDef:
        try:
            return self.agents[name]
        except KeyError:
            raise ConfigError(f"unknown agent {name}") from None

    def connector(self, name: str) -> ConnectorDef:
        try:
            return self.connectors[name]
        except KeyError:
            raise ConfigError(f"unknown connector {name}") from None

    def triggers_for(self, event_type: str) -> list[WorkflowDef]:
        return [w for w in self.workflows.values() if w.trigger and w.trigger.event == event_type]

    def load_module(self, pack: str, file_part: str) -> Any:
        """Import a Python file that lives inside a pack directory (never outside it)."""
        pack_dir = Path(self.packs[pack].path)
        path = (pack_dir / file_part).resolve()
        if pack_dir.resolve() not in path.parents:
            raise ConfigError(f"pack {pack}: python file {file_part} must live inside the pack")
        name = f"peopleos_pack_{pack}_{path.stem}"
        cached = sys.modules.get(name)
        if cached is not None and getattr(cached, "__file__", None) == str(path):
            return cached
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ConfigError(f"pack {pack}: cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        # Registered before execution so pydantic and dataclasses can resolve the module's own
        # (postponed) annotations, exactly as for a normally imported module.
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            sys.modules.pop(name, None)
            raise
        return module

    def python_skill(self, skill: SkillDef) -> Callable[..., Any]:
        """Load `<file>.py:<function>` from the skill's pack directory (cached)."""
        key = f"{skill.pack}:{skill.python}"
        if key in self._python_cache:
            return self._python_cache[key]
        file_part, _, func = skill.python.partition(":")
        module = self.load_module(skill.pack, file_part)
        fn = getattr(module, func, None)
        if not callable(fn):
            raise ConfigError(f"skill {skill.name}: {func} not found in {file_part}")
        self._python_cache[key] = fn
        return fn

    def api_routers(self) -> list[tuple[str, Any]]:
        """FastAPI routers declared by packs (`api.py` exposing `router`)."""
        out: list[tuple[str, Any]] = []
        for pack, path in self.api_files:
            module = self.load_module(pack, path.name)
            router = getattr(module, "router", None)
            if router is None:
                raise ConfigError(f"pack {pack}: api.py must define `router`")
            out.append((pack, router))
        return out

    def summary(self) -> dict[str, Any]:
        return {
            "packs": {k: v.model_dump() for k, v in self.packs.items()},
            "workflows": {
                k: {
                    "version": v.version,
                    "pack": v.pack,
                    "steps": len(v.all_steps()),
                    "trigger": v.trigger.event if v.trigger else None,
                }
                for k, v in self.workflows.items()
            },
            "skills": sorted(self.skills),
            "agents": sorted(self.agents),
            "connectors": sorted(self.connectors),
        }
