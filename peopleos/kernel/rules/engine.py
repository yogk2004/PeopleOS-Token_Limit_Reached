"""Versioned rule files.

A rule file (`policies/<domain>/<name>.yaml`) declares inputs, ordered `set:` steps written in the
safe expression language, outputs, flags (text attached when a condition holds) and golden tests.
Every evaluation is recorded in `rule_evaluation` when a connection is given, so each decision can
be replayed and explained.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import yaml

from peopleos.kernel.errors import ConfigError
from peopleos.kernel.rules.expr import SafeExpr, UnsafeExpression

_SET_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$", re.S)


@dataclass
class RuleFlag:
    when: SafeExpr
    text: str
    kind: str = "needs_legal_confirmation"


@dataclass
class RuleDef:
    rule_id: str
    version: str
    owner: str
    source: str
    needs_legal_confirmation: bool
    inputs: dict[str, str]
    steps: list[tuple[str, SafeExpr]]
    outputs: list[str]
    flags: list[RuleFlag]
    tests: list[dict[str, Any]]
    path: Path
    description: str = ""
    citation: str = ""


@dataclass
class RuleResult:
    rule_id: str
    version: str
    inputs: dict[str, Any]
    outputs: dict[str, Any]
    trace: list[tuple[str, Any]] = field(default_factory=list)
    flags: list[dict[str, str]] = field(default_factory=list)
    needs_legal_confirmation: bool = False
    source: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "version": self.version,
            "outputs": _jsonable(self.outputs),
            "flags": self.flags,
            "needs_legal_confirmation": self.needs_legal_confirmation,
            "source": self.source,
            "trace": [(k, _jsonable(v)) for k, v in self.trace],
        }


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def _coerce(kind: str, value: Any) -> Any:
    if value is None:
        return None
    if kind == "date":
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        return date.fromisoformat(str(value)[:10])
    if kind == "number":
        return float(value) if not isinstance(value, bool) else float(int(value))
    if kind == "integer":
        return int(value)
    if kind == "boolean":
        if isinstance(value, str):
            return value.lower() in ("1", "true", "yes")
        return bool(value)
    return value


def parse_rule_document(
    raw: Any, path: Path, functions: Mapping[str, Callable[..., Any]] | None
) -> RuleDef:
    """Turn a loaded YAML document into a rule. `path` names where it came from (a file or a
    stored version) for error messages and diffs."""
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: a rule document must be a mapping")
    try:
        steps: list[tuple[str, SafeExpr]] = []
        for item in raw.get("steps", []):
            text = item["set"] if isinstance(item, dict) else str(item)
            m = _SET_RE.match(text)
            if not m:
                raise ConfigError(f"{path}: bad step {text!r}; expected 'name = expression'")
            steps.append((m.group(1), SafeExpr(m.group(2), functions)))
        flags = [
            RuleFlag(
                when=SafeExpr(str(f["when"]), functions),
                text=str(f["text"]),
                kind=str(f.get("kind", "needs_legal_confirmation")),
            )
            for f in raw.get("flags", [])
        ]
        return RuleDef(
            rule_id=str(raw["rule"]),
            version=str(raw.get("version", "0.0.0")),
            owner=str(raw.get("owner", "")),
            source=str(raw.get("source", "")),
            needs_legal_confirmation=bool(raw.get("needs_legal_confirmation", True)),
            inputs={str(k): str(v) for k, v in (raw.get("inputs") or {}).items()},
            steps=steps,
            outputs=[str(o) for o in raw.get("outputs", [])],
            flags=flags,
            tests=list(raw.get("tests", [])),
            path=path,
            description=str(raw.get("description", "")),
            citation=str(raw.get("citation", raw.get("source", ""))),
        )
    except (KeyError, TypeError, UnsafeExpression) as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def _parse_rule(path: Path, functions: Mapping[str, Callable[..., Any]] | None) -> RuleDef:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return parse_rule_document(raw, path, functions)


def load_rules(
    root: Path, functions: Mapping[str, Callable[..., Any]] | None = None
) -> dict[str, RuleDef]:
    rules: dict[str, RuleDef] = {}
    for path in sorted(root.rglob("*.yaml")):
        if path.name.startswith("_") or "tests" in path.parts[len(root.parts) :]:
            continue
        rule = _parse_rule(path, functions)
        if rule.rule_id in rules:
            raise ConfigError(
                f"duplicate rule id {rule.rule_id} in {path} and {rules[rule.rule_id].path}"
            )
        rules[rule.rule_id] = rule
    return rules


class RuleEngine:
    """Rules from files, with active versions from `policy_version` laid over them.

    The files are the base. An active, effective version approved by a second person with a
    fresh sign-in replaces the file rule of the same id; anything in the table that skipped
    those steps is ignored and raised as a security event, so editing the table is not a way
    to change a rule."""

    def __init__(
        self,
        rules: Mapping[str, RuleDef],
        functions: Mapping[str, Callable[..., Any]] | None = None,
    ) -> None:
        self.base_rules = dict(rules)
        self.rules = dict(rules)
        self.functions: dict[str, Callable[..., Any]] = dict(functions or {})
        self.overrides: dict[str, dict[str, Any]] = {}
        self._overrides_checked_at = 0.0
        self._overrides_stamp: tuple[Any, ...] | None = None

    @classmethod
    def from_dir(
        cls, root: Path, functions: Mapping[str, Callable[..., Any]] | None = None
    ) -> RuleEngine:
        return cls(load_rules(root, functions), functions)

    def current_yaml(self, rule_id: str) -> str:
        """The text of the rule as it runs now: the active version, else the file."""
        ov = self.overrides.get(rule_id)
        if ov:
            return str(ov["yaml"])
        rule = self.rules.get(rule_id)
        if rule and rule.path.exists():
            return rule.path.read_text(encoding="utf-8")
        return ""

    def load_overrides(
        self, conn: psycopg.Connection[Any], *, force: bool = False, min_interval_s: float = 30.0
    ) -> int:
        """Lay active, effective policy versions over the file rules. Cheap when nothing changed:
        a stamp query every `min_interval_s`, a reload only when the stamp moves."""
        now = time.monotonic()
        if not force and now - self._overrides_checked_at < min_interval_s:
            return len(self.overrides)
        self._overrides_checked_at = now
        stamp_row = conn.execute(
            "select count(*) as n, max(activated_at) as at, current_date as today from policy_version where status = 'active'"
        ).fetchone()
        stamp = (stamp_row["n"], stamp_row["at"], stamp_row["today"]) if stamp_row else None
        if not force and stamp == self._overrides_stamp:
            return len(self.overrides)
        self._overrides_stamp = stamp
        rows = conn.execute(
            """select id, rule_id, semver, yaml, proposed_by, approved_by, tests_passed, step_up_verified,
                      effective_from, activated_at
                 from policy_version
                where status = 'active' and (effective_from is null or effective_from <= current_date)
                order by activated_at"""
        ).fetchall()
        active: dict[str, RuleDef] = {}
        meta: dict[str, dict[str, Any]] = {}
        for r in rows:
            problem = _override_problem(r)
            if problem is None:
                try:
                    rule = parse_rule_document(
                        yaml.safe_load(r["yaml"]), Path(f"policy_version:{r['id']}"), self.functions
                    )
                    if rule.rule_id != r["rule_id"]:
                        problem = "document rule id differs from the row"
                except (ConfigError, yaml.YAMLError) as exc:
                    problem = f"does not parse: {exc}"
            if problem is not None:
                _flag_tampered(conn, r, problem)
                continue
            active[r["rule_id"]] = rule
            meta[r["rule_id"]] = {
                "version_id": r["id"],
                "semver": r["semver"],
                "yaml": r["yaml"],
                "activated_at": r["activated_at"],
                "effective_from": r["effective_from"],
            }
        self.rules = dict(self.base_rules)
        self.rules.update(active)
        self.overrides = meta
        return len(active)

    def evaluate(
        self,
        rule_id: str,
        inputs: Mapping[str, Any],
        conn: psycopg.Connection[Any] | None = None,
        run_id: str | None = None,
        step_run_id: int | None = None,
    ) -> RuleResult:
        rule = self.rules.get(rule_id)
        if rule is None:
            raise ConfigError(f"unknown rule {rule_id}")
        names: dict[str, Any] = {}
        for key, kind in rule.inputs.items():
            if key not in inputs and not kind.endswith("?"):
                raise ConfigError(f"rule {rule_id} missing input {key}")
            names[key] = _coerce(kind.rstrip("?"), inputs.get(key))
        trace: list[tuple[str, Any]] = []
        for name, expr in rule.steps:
            names[name] = expr.evaluate(names)
            trace.append((name, names[name]))
        outputs = {k: names.get(k) for k in rule.outputs}
        flags = [{"kind": f.kind, "text": f.text} for f in rule.flags if f.when.evaluate(names)]
        result = RuleResult(
            rule_id=rule.rule_id,
            version=rule.version,
            inputs={k: _jsonable(v) for k, v in names.items() if k in rule.inputs},
            outputs=outputs,
            trace=trace,
            flags=flags,
            needs_legal_confirmation=rule.needs_legal_confirmation,
            source=rule.source,
        )
        if conn is not None:
            conn.execute(
                "insert into rule_evaluation(rule_id, semver, inputs, outputs, run_id, step_run_id) values (%s,%s,%s,%s,%s,%s)",
                (
                    rule.rule_id,
                    rule.version,
                    json.dumps(result.inputs, default=str),
                    json.dumps(result.as_dict(), default=str),
                    run_id,
                    step_run_id,
                ),
            )
        return result

    # ---- golden tests ---------------------------------------------------------------------
    def run_golden_tests(self, rule_id: str | None = None) -> list[dict[str, Any]]:
        report: list[dict[str, Any]] = []
        for rid, rule in self.rules.items():
            if rule_id and rid != rule_id:
                continue
            for t in rule.tests:
                try:
                    res = self.evaluate(rid, t.get("inputs", {}))
                    failures = []
                    for k, expected in (t.get("expect") or {}).items():
                        got = res.outputs.get(k)
                        if not _close(got, expected):
                            failures.append(f"{k}: expected {expected!r}, got {got!r}")
                    for flag_kind in t.get("expect_flags", []) or []:
                        if not any(f["kind"] == flag_kind for f in res.flags):
                            failures.append(f"expected flag {flag_kind}")
                    if t.get("expect_no_flags") and res.flags:
                        failures.append(f"unexpected flags {[f['kind'] for f in res.flags]}")
                    report.append(
                        {
                            "rule": rid,
                            "test": t.get("name", "?"),
                            "ok": not failures,
                            "failures": failures,
                        }
                    )
                except Exception as exc:  # noqa: BLE001 - report, don't crash the runner
                    report.append(
                        {
                            "rule": rid,
                            "test": t.get("name", "?"),
                            "ok": False,
                            "failures": [str(exc)],
                        }
                    )
        return report


def _close(got: Any, expected: Any) -> bool:
    if isinstance(expected, bool) or isinstance(got, bool):
        return bool(got) == bool(expected)
    if isinstance(expected, int | float) and isinstance(got, int | float):
        return abs(float(got) - float(expected)) < 1e-6
    if isinstance(got, date) and isinstance(expected, str):
        return got.isoformat() == expected
    if isinstance(got, date) and isinstance(expected, date):
        return got == expected
    return got == expected


def _override_problem(row: Mapping[str, Any]) -> str | None:
    if not row["tests_passed"]:
        return "golden tests did not pass"
    if not row["approved_by"]:
        return "no second approver"
    if row["approved_by"] == row["proposed_by"]:
        return "approver is the proposer"
    if not row["step_up_verified"]:
        return "no fresh sign-in on approval"
    return None


def _flag_tampered(conn: psycopg.Connection[Any], row: Mapping[str, Any], problem: str) -> None:
    """An active row that skipped the process is ignored and reported once."""
    seen = conn.execute(
        "select 1 from security_event where kind = 'policy_version_tampered' and details->>'version_id' = %s",
        (str(row["id"]),),
    ).fetchone()
    if seen:
        return
    conn.execute(
        "insert into security_event(kind, severity, principal, details) values ('policy_version_tampered', 'high', 'system', %s)",
        (
            json.dumps(
                {
                    "version_id": str(row["id"]),
                    "rule_id": row["rule_id"],
                    "semver": row["semver"],
                    "problem": problem,
                    "action": "ignored; the file rule stays in force",
                }
            ),
        ),
    )
