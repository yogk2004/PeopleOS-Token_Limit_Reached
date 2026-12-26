"""Access matrix loaded from config/governance.yaml."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from peopleos.settings import REPO_ROOT

DEFAULT_PATH = REPO_ROOT / "config" / "governance.yaml"


@dataclass
class EffectiveRole:
    name: str
    scopes: dict[str, bool] = field(default_factory=dict)
    actions: set[str] = field(default_factory=set)
    never: set[str] = field(default_factory=set)
    data_all: dict[str, list[str]] = field(default_factory=dict)
    data_reports: dict[str, list[str]] = field(default_factory=dict)
    data_tasks: dict[str, list[str]] = field(default_factory=dict)


class Governance:
    def __init__(self, raw: dict[str, Any]) -> None:
        self.raw = raw
        self.fields: dict[str, dict[str, Any]] = dict(raw.get("fields", {}))
        self.reveal_rules: dict[str, dict[str, Any]] = dict(raw.get("reveal_rules", {}))
        self.bulk_row_limit = int((raw.get("bulk_read") or {}).get("default_row_limit", 50))
        self._roles: dict[str, EffectiveRole] = {}
        for name in raw.get("roles", {}):
            self._roles[name] = self._resolve(name, set())

    @classmethod
    def load(cls, path: Path = DEFAULT_PATH) -> Governance:
        return cls(yaml.safe_load(path.read_text(encoding="utf-8")) or {})

    def _resolve(self, name: str, seen: set[str]) -> EffectiveRole:
        if name in seen:
            return EffectiveRole(name)
        seen.add(name)
        spec = self.raw.get("roles", {}).get(name) or {}
        eff = EffectiveRole(name)
        for parent in spec.get("inherits", []):
            p = self._resolve(parent, seen)
            eff.scopes.update(p.scopes)
            eff.actions |= p.actions
            eff.never |= p.never
        eff.scopes.update({k: bool(v) for k, v in (spec.get("scopes") or {}).items()})
        eff.actions |= set(spec.get("actions", []))
        eff.never |= set(spec.get("never", []))
        eff.data_all = dict(spec.get("data_all", {}))
        eff.data_reports = dict(spec.get("data_reports", {}))
        eff.data_tasks = dict(spec.get("data_tasks", {}))
        return eff

    def role(self, name: str) -> EffectiveRole:
        return self._roles.get(name, EffectiveRole(name))

    def union(self, roles: tuple[str, ...] | list[str]) -> EffectiveRole:
        out = EffectiveRole("+".join(roles))
        for r in roles:
            eff = self.role(r)
            for k, v in eff.scopes.items():
                out.scopes[k] = out.scopes.get(k, False) or v
            out.actions |= eff.actions
            out.never |= eff.never
        return out

    def field_class(self, field_name: str) -> str:
        spec = self.fields.get(field_name)
        if spec is None:
            table = field_name.split(".")[0]
            spec = self.fields.get(f"{table}.*")
        return str((spec or {}).get("class", "P2"))

    def field_is_model_blind(self, field_name: str) -> bool:
        spec = self.fields.get(field_name) or self.fields.get(field_name.split(".")[0] + ".*") or {}
        return bool(spec.get("model_blind")) or self.field_class(field_name) == "P3"

    def reveal_allowed(self, field_name: str, roles: tuple[str, ...], step_id: str) -> bool:
        rule = self.reveal_rules.get(field_name)
        if not rule:
            return False
        if not any(r in rule.get("roles", []) for r in roles):
            return False
        steps = rule.get("at_steps", [])
        return "any" in steps or (bool(step_id) and step_id in steps)
