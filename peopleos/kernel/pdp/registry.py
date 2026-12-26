"""Reserved-decision registry.

Loaded from `governance/reserved_decisions.yaml`, or from the active row of
`reserved_registry_version` when HR has edited it in the console. Floor entries (the brief's
minimum set) can be tightened but never removed, widened to `auto_approve`, or stripped of
step-up authentication: `validate_change` enforces that for every edit path.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg
import yaml

from peopleos.kernel.errors import ConfigError
from peopleos.settings import REPO_ROOT

DEFAULT_PATH = REPO_ROOT / "governance" / "reserved_decisions.yaml"


class RegistryChangeRejected(ConfigError):
    pass


@dataclass
class ReservedEntry:
    id: str
    title: str
    actions: list[str]
    floor: bool = False
    chain: list[str] = field(default_factory=list)
    mode: str = "sequential"
    by_policy_owner: bool = False
    evidence_required: list[str] = field(default_factory=list)
    sla: dict[str, Any] = field(default_factory=dict)
    step_up_auth: bool = True
    model_blind: bool = False

    @property
    def approvals_needed(self) -> int:
        return len(self.chain) if self.mode == "parallel" else 1

    def matches(self, action: str) -> bool:
        return any(fnmatch.fnmatchcase(action, pattern) for pattern in self.actions)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "actions": list(self.actions),
            "floor": self.floor,
            "approver": {
                "chain": list(self.chain),
                "mode": self.mode,
                "by_policy_owner": self.by_policy_owner,
            },
            "evidence_required": list(self.evidence_required),
            "sla": dict(self.sla),
            "step_up_auth": self.step_up_auth,
            "model_blind": self.model_blind,
        }


def _parse(raw: dict[str, Any]) -> tuple[int, list[ReservedEntry]]:
    entries: list[ReservedEntry] = []
    for d in raw.get("decisions", []):
        approver = d.get("approver") or {}
        sla = dict(d.get("sla") or {})
        if str(sla.get("auto_approve", "never")) != "never":
            raise RegistryChangeRejected(f"{d.get('id')}: auto_approve must be 'never'")
        entries.append(
            ReservedEntry(
                id=str(d["id"]),
                title=str(d.get("title", d["id"])),
                actions=[str(a) for a in d.get("actions", [])],
                floor=bool(d.get("floor", False)),
                chain=[str(c) for c in approver.get("chain", [])],
                mode=str(approver.get("mode", "sequential")),
                by_policy_owner=bool(approver.get("by_policy_owner", False)),
                evidence_required=[str(e) for e in d.get("evidence_required", [])],
                sla=sla,
                step_up_auth=bool(d.get("step_up_auth", True)),
                model_blind=bool(d.get("model_blind", False)),
            )
        )
    ids = [e.id for e in entries]
    if len(ids) != len(set(ids)):
        raise RegistryChangeRejected("duplicate decision ids")
    return int(raw.get("version", 1)), entries


class ReservedRegistry:
    def __init__(self, version: int, entries: list[ReservedEntry], yaml_text: str) -> None:
        self.version = version
        self.entries = entries
        self.yaml_text = yaml_text

    @classmethod
    def from_yaml(cls, text: str) -> ReservedRegistry:
        raw = yaml.safe_load(text) or {}
        version, entries = _parse(raw)
        return cls(version, entries, text)

    @classmethod
    def load(
        cls, path: Path = DEFAULT_PATH, conn: psycopg.Connection[Any] | None = None
    ) -> ReservedRegistry:
        """The active database version wins over the file (HR may have edited it in the console)."""
        if conn is not None:
            row = conn.execute(
                "select version, yaml from reserved_registry_version where active order by version desc limit 1"
            ).fetchone()
            if row:
                reg = cls.from_yaml(row["yaml"])
                reg.version = int(row["version"])
                return reg
        return cls.from_yaml(path.read_text(encoding="utf-8"))

    def match(self, action: str) -> ReservedEntry | None:
        for e in self.entries:
            if e.matches(action):
                return e
        return None

    def get(self, decision_id: str) -> ReservedEntry | None:
        return next((e for e in self.entries if e.id == decision_id), None)

    def reserved_actions(self) -> list[str]:
        return sorted({a for e in self.entries for a in e.actions})

    # ---- change control ---------------------------------------------------------------
    def validate_change(self, new_yaml: str) -> ReservedRegistry:
        """Accept a new registry only if every floor entry survives, with its actions, step-up and
        never-auto-approve intact. HR may add entries, add actions, add approvers, or remove its own
        custom entries."""
        new = ReservedRegistry.from_yaml(new_yaml)
        for old in self.entries:
            if not old.floor:
                continue
            cand = new.get(old.id)
            if cand is None:
                raise RegistryChangeRejected(f"floor decision {old.id} cannot be removed")
            if not cand.floor:
                raise RegistryChangeRejected(f"floor decision {old.id} cannot be demoted")
            missing = set(old.actions) - set(cand.actions)
            if missing:
                raise RegistryChangeRejected(
                    f"{old.id}: floor actions cannot be removed: {sorted(missing)}"
                )
            if not cand.step_up_auth:
                raise RegistryChangeRejected(
                    f"{old.id}: step-up authentication cannot be switched off"
                )
            if old.model_blind and not cand.model_blind:
                raise RegistryChangeRejected(f"{old.id}: model_blind cannot be switched off")
            if not cand.chain and not cand.by_policy_owner:
                raise RegistryChangeRejected(f"{old.id}: an approver chain is required")
        return new

    def publish(
        self,
        conn: psycopg.Connection[Any],
        new_yaml: str,
        changed_by: str,
        second_approver: str,
        note: str,
    ) -> ReservedRegistry:
        """Store a validated new version. Two distinct humans are required."""
        if not changed_by or not second_approver or changed_by == second_approver:
            raise RegistryChangeRejected("registry changes need two distinct human approvers")
        new = self.validate_change(new_yaml)
        kinds = conn.execute(
            "select user_id, kind from user_account where user_id = any(%s)",
            ([changed_by, second_approver],),
        ).fetchall()
        if len(kinds) != 2 or any(k["kind"] != "human" for k in kinds):
            raise RegistryChangeRejected("both approvers must be human accounts")
        new.version = self.version + 1
        conn.execute("update reserved_registry_version set active = false where active")
        conn.execute(
            "insert into reserved_registry_version(version, yaml, changed_by, second_approver, change_note, active) values (%s,%s,%s,%s,%s,true)",
            (new.version, new_yaml, changed_by, second_approver, note),
        )
        return new
