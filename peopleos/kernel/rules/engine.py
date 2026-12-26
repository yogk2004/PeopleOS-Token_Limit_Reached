"""Versioned rule files.

A rule file (`policies/<domain>/<name>.yaml`) declares inputs, ordered `set:` steps written in the
safe expression language, outputs, flags (text attached when a condition holds) and golden tests.
Every evaluation is recorded in `rule_evaluation` when a connection is given, so each decision can
be replayed and explained.
"""

from __future__ import annotations

import json
import re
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


def _parse_rule(path: Path, functions: Mapping[str, Callable[..., Any]] | None) -> RuleDef:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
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
    except (KeyError, UnsafeExpression) as exc:
        raise ConfigError(f"{path}: {exc}") from exc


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
    def __init__(self, rules: Mapping[str, RuleDef]) -> None:
        self.rules = dict(rules)

    @classmethod
    def from_dir(
        cls, root: Path, functions: Mapping[str, Callable[..., Any]] | None = None
    ) -> RuleEngine:
        return cls(load_rules(root, functions))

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
