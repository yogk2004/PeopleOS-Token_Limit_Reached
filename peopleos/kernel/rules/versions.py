"""Rule versions: check a draft (schema, diff, golden tests, shadow evaluation against past
decisions) and move it proposed -> tested -> approved -> active with two distinct humans and a
fresh sign-in. The files under policies/ hold the base rules; `policy_version` holds what people
changed, and the engine lays the active, effective version over the file rule of the same id.
"""

from __future__ import annotations

import ast
import difflib
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import psycopg
import yaml

from peopleos.kernel.audit.chain import AuditEvent, append
from peopleos.kernel.errors import KernelError
from peopleos.kernel.identity.auth import AuthError, consume_step_up
from peopleos.kernel.principal import Principal
from peopleos.kernel.rules.engine import _SET_RE, RuleDef, RuleEngine, _close, parse_rule_document
from peopleos.kernel.rules.expr import BASE_FUNCTIONS, SafeExpr, UnsafeExpression
from peopleos.settings import REPO_ROOT

INPUT_TYPES = ("date", "number", "integer", "boolean", "string")
FLAG_KINDS = ("needs_legal_confirmation", "info", "warning")
TOP_KEYS = (
    "rule",
    "version",
    "owner",
    "source",
    "needs_legal_confirmation",
    "description",
    "citation",
    "inputs",
    "steps",
    "outputs",
    "flags",
    "tests",
)
REQUIRED_KEYS = ("rule", "version", "owner", "inputs", "steps", "outputs", "tests")
RULE_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
LITERAL_NAMES = frozenset({"True", "False", "None"})
PROPOSER_ROLES = ("compliance", "hr_head")
APPROVER_ROLES = ("compliance", "hr_head")
STATUSES = ("proposed", "tested", "approved", "active", "retired", "rejected")

FUNCTION_DOCS: dict[str, tuple[str, str, str]] = {
    "min": ("min(a, b, ...)", "the smallest of the values", "min(raw_amount, 2000000)"),
    "max": ("max(a, b, ...)", "the largest of the values", "max(years_for_amount, 1)"),
    "abs": ("abs(x)", "the value without its sign", "abs(balance)"),
    "floor": ("floor(x)", "round down to a whole number", "floor(service_days / 365.25)"),
    "ceil": ("ceil(x)", "round up to a whole number", "ceil(hours / 8)"),
    "int": ("int(x)", "a whole number, dropping the fraction", "int(notice_days)"),
    "float": ("float(x)", "a decimal number", "float(monthly_gross)"),
    "str": ("str(x)", "text", "str(code)"),
    "len": ("len(x)", "the length of a text or list", "len(documents)"),
    "round_inr": (
        "round_inr(amount)",
        "round to the nearest rupee, half up; only amounts are rounded, never eligibility",
        "round_inr(capped_amount)",
    ),
    "round_to": (
        "round_to(x, places)",
        "round half up to the given decimal places",
        "round_to(rate, 2)",
    ),
    "days_between": (
        "days_between(a, b)",
        "calendar days from a to b",
        "days_between(join_date, last_working_day)",
    ),
    "months_between": (
        "months_between(a, b)",
        "whole months from a to b",
        "months_between(join_date, today)",
    ),
    "years_between": (
        "years_between(a, b)",
        "years from a to b as a decimal, on 365.25-day years",
        "years_between(join_date, last_working_day)",
    ),
    "add_days": (
        "add_days(d, n)",
        "the date n calendar days after d; a negative n goes back",
        "add_days(resignation_date, notice_days)",
    ),
    "date": ("date(text)", "a date from ISO text", 'date("2026-03-31")'),
    "is_working_day": (
        "is_working_day(d)",
        "true when d is a working day in the company calendar",
        "is_working_day(last_working_day)",
    ),
    "next_working_day": (
        "next_working_day(d)",
        "d itself when it is a working day, else the next one",
        "next_working_day(join_date)",
    ),
    "add_working_days": (
        "add_working_days(d, n)",
        "n working days after d, skipping weekends and holidays",
        "add_working_days(last_working_day, 2)",
    ),
    "working_days_between": (
        "working_days_between(a, b)",
        "working days from a to b",
        "working_days_between(from_date, to_date)",
    ),
}


class PolicyError(KernelError):
    """A rule version cannot move the way the caller asked. `status` is the HTTP code to use."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


# ---- schema -------------------------------------------------------------------------------
def _all_functions(
    functions: Mapping[str, Callable[..., Any]] | None,
) -> dict[str, Callable[..., Any]]:
    out: dict[str, Callable[..., Any]] = dict(BASE_FUNCTIONS)
    out.update(functions or {})
    return out


def _names_in(expr: SafeExpr) -> set[str]:
    called = {
        n.func.id
        for n in ast.walk(expr.tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    return {n.id for n in ast.walk(expr.tree) if isinstance(n, ast.Name)} - called


def validate_document(
    raw: Any, functions: Mapping[str, Callable[..., Any]] | None = None
) -> list[str]:
    """Every problem with a rule document, in file order. Empty means it will parse and run."""
    problems: list[str] = []
    if not isinstance(raw, dict):
        return [
            "the document must be a mapping with rule, version, owner, inputs, steps, outputs and tests"
        ]
    unknown = sorted(set(raw) - set(TOP_KEYS))
    if unknown:
        problems.append(f"unknown key(s): {', '.join(unknown)}; allowed: {', '.join(TOP_KEYS)}")
    missing = [k for k in REQUIRED_KEYS if k not in raw]
    if missing:
        problems.append(f"missing: {', '.join(missing)}")
    rid = raw.get("rule")
    if rid is not None and not (isinstance(rid, str) and RULE_ID_RE.match(rid)):
        problems.append("rule must be lower-case domain.name, such as exit.fnf_timeline")
    ver = raw.get("version")
    if ver is not None and not (isinstance(ver, str) and SEMVER_RE.match(ver)):
        problems.append('version must be a quoted semver string such as "1.2.0"')
    if "owner" in raw and not (isinstance(raw["owner"], str) and raw["owner"].strip()):
        problems.append("owner must name a role, such as hr_head or finance_controller")
    if "needs_legal_confirmation" in raw and not isinstance(raw["needs_legal_confirmation"], bool):
        problems.append("needs_legal_confirmation must be true or false")
    funcs = _all_functions(functions)
    known: set[str] = set()
    inputs = raw.get("inputs")
    if inputs is not None:
        if not isinstance(inputs, dict) or not inputs:
            problems.append("inputs must be a mapping of name: type with at least one entry")
        else:
            for name, kind in inputs.items():
                if not (isinstance(name, str) and NAME_RE.match(name)):
                    problems.append(f"input {name!r} is not a valid name")
                if not (isinstance(kind, str) and kind.rstrip("?") in INPUT_TYPES):
                    problems.append(
                        f"input {name}: type must be one of {', '.join(INPUT_TYPES)} (add ? for optional)"
                    )
                known.add(str(name))
    steps = raw.get("steps")
    if steps is not None:
        if not isinstance(steps, list) or not steps:
            problems.append("steps must be a list of 'set: name = expression' entries")
        else:
            for i, item in enumerate(steps, start=1):
                text = item.get("set") if isinstance(item, dict) else item
                if not isinstance(text, str):
                    problems.append(f"step {i}: expected 'set: name = expression'")
                    continue
                m = _SET_RE.match(text)
                if not m:
                    problems.append(f"step {i}: expected 'name = expression', got {text!r}")
                    continue
                name, source = m.group(1), m.group(2)
                try:
                    expr = SafeExpr(source, funcs)
                except UnsafeExpression as exc:
                    problems.append(f"step {i} ({name}): {exc}")
                    known.add(name)
                    continue
                for unknown_name in sorted(_names_in(expr) - known - set(funcs) - LITERAL_NAMES):
                    problems.append(
                        f"step {i} ({name}): unknown name {unknown_name}; define it as an input or an earlier step"
                    )
                known.add(name)
    outputs = raw.get("outputs")
    if outputs is not None:
        if not isinstance(outputs, list) or not outputs:
            problems.append("outputs must list at least one name")
        else:
            for o in outputs:
                if o not in known:
                    problems.append(f"output {o} is neither an input nor a step")
    flags = raw.get("flags")
    if flags is not None:
        if not isinstance(flags, list):
            problems.append("flags must be a list of when/text/kind entries")
        else:
            for i, f in enumerate(flags, start=1):
                if not isinstance(f, dict) or "when" not in f or "text" not in f:
                    problems.append(f"flag {i}: needs when and text")
                    continue
                try:
                    expr = SafeExpr(str(f["when"]), funcs)
                    for unknown_name in sorted(
                        _names_in(expr) - known - set(funcs) - LITERAL_NAMES
                    ):
                        problems.append(f"flag {i}: unknown name {unknown_name}")
                except UnsafeExpression as exc:
                    problems.append(f"flag {i}: {exc}")
                if str(f.get("kind", "needs_legal_confirmation")) not in FLAG_KINDS:
                    problems.append(f"flag {i}: kind must be one of {', '.join(FLAG_KINDS)}")
    tests = raw.get("tests")
    if tests is not None:
        if not isinstance(tests, list) or not tests:
            problems.append(
                "at least one golden test is required (tests: list of name, inputs, expect)"
            )
        else:
            input_names = set(inputs or {}) if isinstance(inputs, dict) else set()
            required = (
                {k for k, v in (inputs or {}).items() if isinstance(v, str) and not v.endswith("?")}
                if isinstance(inputs, dict)
                else set()
            )
            for i, t in enumerate(tests, start=1):
                if not isinstance(t, dict) or not isinstance(t.get("inputs"), dict):
                    problems.append(f"test {i}: needs a name and an inputs mapping")
                    continue
                if not t.get("name"):
                    problems.append(f"test {i}: give it a name that says what it proves")
                for k in t["inputs"]:
                    if k not in input_names:
                        problems.append(f"test {i}: {k} is not an input")
                for k in sorted(required - set(t["inputs"])):
                    problems.append(f"test {i}: missing input {k}")
                if not (t.get("expect") or t.get("expect_flags") or t.get("expect_no_flags")):
                    problems.append(
                        f"test {i}: expects nothing; add expect, expect_flags or expect_no_flags"
                    )
                for k in t.get("expect") or {}:
                    if isinstance(outputs, list) and k not in outputs:
                        problems.append(f"test {i}: expect {k} is not an output")
                for fk in t.get("expect_flags") or []:
                    if fk not in FLAG_KINDS:
                        problems.append(f"test {i}: expect_flags {fk} is not a flag kind")
    return problems


def _semver(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


# ---- checking a draft ------------------------------------------------------------------------
@dataclass
class CheckReport:
    rule_id: str
    problems: list[str]
    diff: list[str] = field(default_factory=list)
    tests: list[dict[str, Any]] = field(default_factory=list)
    tests_passed: bool = False
    shadow: dict[str, Any] | None = None
    summary: dict[str, Any] = field(default_factory=dict)
    rule: RuleDef | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "ok": not self.problems,
            "problems": self.problems,
            "diff": self.diff,
            "tests": self.tests,
            "tests_passed": self.tests_passed,
            "shadow": self.shadow,
            "summary": self.summary,
        }


def check_draft(
    engine: RuleEngine,
    conn: psycopg.Connection[Any] | None,
    rule_id: str,
    yaml_text: str,
    *,
    shadow_limit: int = 200,
) -> CheckReport:
    """Validate, diff against what runs now, run the draft's golden tests and replay past
    decisions through it. Writes nothing."""
    try:
        raw = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        return CheckReport(rule_id, [f"not valid YAML: {str(exc).splitlines()[0]}"])
    problems = validate_document(raw, engine.functions)
    if isinstance(raw, dict) and raw.get("rule") not in (None, rule_id):
        problems.append(f"the document's rule must be {rule_id}")
    current = engine.rules.get(rule_id)
    current_yaml = engine.current_yaml(rule_id)
    floor = _semver(current.version) if current else (0, 0, 0)
    if conn is not None:
        stored = conn.execute(
            "select max(semver) as v from policy_version where rule_id = %s and status <> 'rejected'",
            (rule_id,),
        ).fetchone()
        if stored and stored["v"]:
            try:
                floor = max(floor, _semver(stored["v"]))
            except ValueError:
                pass
    new_version = str(raw.get("version", "")) if isinstance(raw, dict) else ""
    if SEMVER_RE.match(new_version) and _semver(new_version) <= floor:
        problems.append(f"version must be above {'.'.join(str(x) for x in floor)}")
    report = CheckReport(rule_id, problems)
    report.diff = list(
        difflib.unified_diff(
            current_yaml.splitlines(),
            yaml_text.splitlines(),
            fromfile=f"{rule_id}@{current.version if current else 'none'}",
            tofile=f"{rule_id}@{new_version or 'draft'}",
            lineterm="",
            n=2,
        )
    )
    if problems:
        return report
    rule = parse_rule_document(raw, Path(f"draft:{rule_id}"), engine.functions)
    report.rule = rule
    scratch = RuleEngine({rule_id: rule}, engine.functions)
    report.tests = scratch.run_golden_tests(rule_id)
    report.tests_passed = bool(report.tests) and all(t["ok"] for t in report.tests)
    report.summary = {
        "rule_id": rule.rule_id,
        "version": rule.version,
        "previous_version": current.version if current else None,
        "owner": rule.owner,
        "inputs": rule.inputs,
        "outputs": rule.outputs,
        "steps": len(rule.steps),
        "flags": len(rule.flags),
        "tests": len(rule.tests),
        "needs_legal_confirmation": rule.needs_legal_confirmation,
        "new_rule": current is None,
    }
    if conn is not None:
        report.shadow = shadow_evaluate(scratch, conn, rule_id, limit=shadow_limit)
    return report


def shadow_evaluate(
    scratch: RuleEngine, conn: psycopg.Connection[Any], rule_id: str, *, limit: int = 200
) -> dict[str, Any]:
    """Replay the latest recorded decisions of this rule through the draft and count what changes."""
    rows = conn.execute(
        "select inputs, outputs, ts from rule_evaluation where rule_id = %s order by ts desc limit %s",
        (rule_id, limit),
    ).fetchall()
    same = changed = errors = 0
    samples: list[dict[str, Any]] = []
    first_error = ""
    for r in rows:
        before = (r["outputs"] or {}).get("outputs") or {}
        try:
            after = scratch.evaluate(rule_id, r["inputs"] or {}).as_dict()["outputs"]
        except Exception as exc:  # noqa: BLE001 - a draft may reject old inputs; that is a finding
            errors += 1
            first_error = first_error or str(exc)
            continue
        keys = set(before) & set(after)
        diffs = {
            k: {"before": before[k], "after": after[k]}
            for k in sorted(keys)
            if not _close(after[k], before[k])
        }
        if diffs:
            changed += 1
            if len(samples) < 10:
                samples.append({"at": r["ts"].isoformat(), "inputs": r["inputs"], "changes": diffs})
        else:
            same += 1
    return {
        "replayed": len(rows),
        "same": same,
        "changed": changed,
        "errors": errors,
        "first_error": first_error,
        "samples": samples,
        "note": "past decisions are replayed through the draft; nothing is re-decided",
    }


# ---- the lifecycle ---------------------------------------------------------------------------
def _clean(row: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        out[k] = v.isoformat() if isinstance(v, datetime | date) else v
    return out


class PolicyVersions:
    """Propose, approve, activate, reject and list rule versions."""

    def __init__(self, engine: RuleEngine) -> None:
        self.engine = engine

    # ---- reads --------------------------------------------------------------------------
    def rules(self, conn: psycopg.Connection[Any] | None = None) -> list[dict[str, Any]]:
        pending: dict[str, int] = {}
        if conn is not None:
            for r in conn.execute(
                "select rule_id, count(*) as n from policy_version where status in ('proposed','tested','approved') group by rule_id"
            ).fetchall():
                pending[r["rule_id"]] = int(r["n"])
        out = []
        for rid, rule in sorted(self.engine.rules.items()):
            path = rule.path
            try:
                rel = str(path.relative_to(REPO_ROOT)).replace("\\", "/")
            except ValueError:
                rel = str(path)
            ov = self.engine.overrides.get(rid)
            out.append(
                {
                    "rule_id": rid,
                    "version": rule.version,
                    "owner": rule.owner,
                    "needs_legal_confirmation": rule.needs_legal_confirmation,
                    "description": rule.description,
                    "citation": rule.citation,
                    "domain": rid.split(".")[0],
                    "path": rel if not rel.startswith("policy_version:") else None,
                    "inputs": rule.inputs,
                    "outputs": rule.outputs,
                    "tests": len(rule.tests),
                    "active_version_id": ov["version_id"] if ov else None,
                    "pending_versions": pending.get(rid, 0),
                }
            )
        return out

    def versions(
        self, conn: psycopg.Connection[Any], rule_id: str | None = None
    ) -> list[dict[str, Any]]:
        sql = "select * from policy_version"
        params: tuple[Any, ...] = ()
        if rule_id:
            sql += " where rule_id = %s"
            params = (rule_id,)
        sql += " order by created_at desc limit 200"
        return [_clean(r) for r in conn.execute(sql, params).fetchall()]

    def get(self, conn: psycopg.Connection[Any], version_id: int) -> dict[str, Any]:
        row = conn.execute("select * from policy_version where id = %s", (version_id,)).fetchone()
        if row is None:
            raise PolicyError("no such rule version", 404)
        return _clean(row)

    # ---- writes -------------------------------------------------------------------------
    def propose(
        self,
        conn: psycopg.Connection[Any],
        principal: Principal,
        rule_id: str,
        yaml_text: str,
        *,
        effective_from: date | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        self._require(principal, PROPOSER_ROLES, "propose a rule version")
        report = check_draft(self.engine, conn, rule_id, yaml_text)
        if report.problems:
            raise PolicyError("the draft has problems: " + "; ".join(report.problems), 422)
        assert report.rule is not None
        rule = report.rule
        status = "tested" if report.tests_passed else "proposed"
        tests_hash = hashlib.sha256(
            json.dumps(rule.tests, sort_keys=True, default=str).encode()
        ).hexdigest()
        row = conn.execute(
            """insert into policy_version(rule_id, semver, yaml, source, owner, effective_from, status, tests_hash,
                                          tests_passed, tests_report, shadow_report, needs_legal_confirmation,
                                          proposed_by, note, diff)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning *""",
            (
                rule_id,
                rule.version,
                yaml_text,
                rule.citation,
                rule.owner,
                effective_from,
                status,
                tests_hash,
                report.tests_passed,
                json.dumps(report.tests),
                json.dumps(report.shadow, default=str),
                rule.needs_legal_confirmation,
                principal.user_id,
                note or None,
                "\n".join(report.diff),
            ),
        ).fetchone()
        assert row is not None
        self._audit(
            conn,
            principal,
            "policy.proposed",
            "INFO",
            row,
            {
                "status": status,
                "tests": len(report.tests),
                "tests_passed": report.tests_passed,
                "shadow_changed": (report.shadow or {}).get("changed"),
                "effective_from": effective_from.isoformat() if effective_from else None,
            },
        )
        return _clean(row)

    def approve(
        self,
        conn: psycopg.Connection[Any],
        principal: Principal,
        version_id: int,
        step_up_token: str | None,
    ) -> dict[str, Any]:
        self._require(principal, APPROVER_ROLES, "approve a rule version")
        row = self._lock(conn, version_id)
        if row["proposed_by"] == principal.user_id:
            self._security(conn, principal, row, "self_approval_attempt")
            self._audit(
                conn,
                principal,
                "policy.approve",
                "DENY",
                row,
                {"reason": "proposer cannot approve"},
                security=True,
            )
            raise PolicyError(
                "a second person must approve: the proposer cannot approve their own version", 403
            )
        if row["status"] == "proposed":
            raise PolicyError(
                "golden tests must pass before approval: fix the draft and propose it again"
            )
        if row["status"] != "tested":
            raise PolicyError(f"this version is {row['status']}, not awaiting approval")
        self._step_up(conn, principal, row, step_up_token, "approving")
        updated = conn.execute(
            "update policy_version set status = 'approved', approved_by = %s, approved_at = now(), step_up_verified = true where id = %s returning *",
            (principal.user_id, version_id),
        ).fetchone()
        assert updated is not None
        self._audit(
            conn, principal, "policy.approved", "APPROVED", updated, {"step_up_verified": True}
        )
        return _clean(updated)

    def reject(
        self, conn: psycopg.Connection[Any], principal: Principal, version_id: int, reason: str
    ) -> dict[str, Any]:
        self._require(principal, APPROVER_ROLES, "reject a rule version")
        row = self._lock(conn, version_id)
        if row["status"] in ("active", "retired"):
            raise PolicyError(f"an {row['status']} version cannot be rejected; propose a newer one")
        updated = conn.execute(
            "update policy_version set status = 'rejected', note = coalesce(note || E'\\n', '') || %s where id = %s returning *",
            (f"rejected by {principal.user_id}: {reason}", version_id),
        ).fetchone()
        assert updated is not None
        self._audit(conn, principal, "policy.rejected", "REJECTED", updated, {"reason": reason})
        return _clean(updated)

    def activate(
        self,
        conn: psycopg.Connection[Any],
        principal: Principal,
        version_id: int,
        step_up_token: str | None,
    ) -> dict[str, Any]:
        self._require(principal, APPROVER_ROLES, "activate a rule version")
        row = self._lock(conn, version_id)
        if row["status"] in ("proposed", "tested"):
            self._audit(
                conn,
                principal,
                "policy.activate",
                "DENY",
                row,
                {"reason": f"status {row['status']}: needs a second approver first"},
                security=True,
            )
            raise PolicyError(
                "a second approver must approve the version before it can be activated", 403
            )
        if row["status"] != "approved":
            raise PolicyError(f"this version is {row['status']}, not approved")
        if row["proposed_by"] == principal.user_id and row["approved_by"] == principal.user_id:
            raise PolicyError("the proposer cannot also be the only approver", 403)
        self._step_up(conn, principal, row, step_up_token, "activating")
        conn.execute(
            "update policy_version set status = 'retired', effective_to = coalesce(%s, current_date) where rule_id = %s and status = 'active'",
            (row["effective_from"], row["rule_id"]),
        )
        updated = conn.execute(
            "update policy_version set status = 'active', activated_at = now(), activated_by = %s where id = %s returning *",
            (principal.user_id, version_id),
        ).fetchone()
        assert updated is not None
        self.engine.load_overrides(conn, force=True)
        in_force = row["effective_from"] is None or row["effective_from"] <= date.today()
        self._audit(
            conn,
            principal,
            "policy.activated",
            "APPROVED",
            updated,
            {
                "effective_from": updated["effective_from"].isoformat()
                if updated["effective_from"]
                else None,
                "in_force_now": in_force,
            },
        )
        return _clean(updated)

    # ---- helpers ------------------------------------------------------------------------
    @staticmethod
    def _require(principal: Principal, roles: tuple[str, ...], what: str) -> None:
        if not principal.is_human:
            raise PolicyError(f"only a person may {what}; agents cannot", 403)
        if not principal.has_role(*roles):
            raise PolicyError(f"only {' or '.join(roles)} may {what}", 403)

    @staticmethod
    def _lock(conn: psycopg.Connection[Any], version_id: int) -> dict[str, Any]:
        row = conn.execute(
            "select * from policy_version where id = %s for update", (version_id,)
        ).fetchone()
        if row is None:
            raise PolicyError("no such rule version", 404)
        return dict(row)

    def _step_up(
        self,
        conn: psycopg.Connection[Any],
        principal: Principal,
        row: Mapping[str, Any],
        token: str | None,
        what: str,
    ) -> None:
        if not token:
            self._audit(
                conn,
                principal,
                f"policy.{what}",
                "DENY",
                row,
                {"reason": "no step-up token"},
                security=True,
            )
            raise PolicyError(
                f"{what} a rule version needs a fresh sign-in: request a step-up token first", 401
            )
        try:
            consume_step_up(conn, token, principal.user_id, f"policy:{row['id']}")
        except AuthError as exc:
            self._security(conn, principal, row, "step_up_rejected")
            raise PolicyError(f"step-up refused: {exc}", 401) from exc

    def _audit(
        self,
        conn: psycopg.Connection[Any],
        principal: Principal,
        action: str,
        decision: str,
        row: Mapping[str, Any],
        summary: dict[str, Any],
        *,
        security: bool = False,
    ) -> None:
        append(
            conn,
            AuditEvent(
                actor_type="human",
                actor_id=principal.user_id,
                action=action,
                decision=decision,
                subject_type="policy_version",
                subject_id=str(row["id"]),
                output_summary={"rule_id": row["rule_id"], "semver": row["semver"], **summary},
                policy_versions=[f"{row['rule_id']}:{row['semver']}"],
                security=security,
            ),
        )

    @staticmethod
    def _security(
        conn: psycopg.Connection[Any], principal: Principal, row: Mapping[str, Any], kind: str
    ) -> None:
        conn.execute(
            "insert into security_event(kind, severity, principal, details) values (%s, 'medium', %s, %s)",
            (
                f"policy_{kind}",
                principal.user_id,
                json.dumps({"version_id": str(row["id"]), "rule_id": row["rule_id"]}),
            ),
        )


def reference(functions: Mapping[str, Callable[..., Any]] | None = None) -> dict[str, Any]:
    """The keyword panel: every function a rule may call, the types, operators and document keys."""
    funcs = _all_functions(functions)
    rows = []
    for name in sorted(funcs):
        sig, desc, example = FUNCTION_DOCS.get(name, (f"{name}(...)", "", ""))
        rows.append({"name": name, "signature": sig, "description": desc, "example": example})
    return {
        "functions": rows,
        "types": [
            {
                "type": "date",
                "meaning": "an ISO date such as 2026-03-31; add ? to make an input optional",
            },
            {"type": "number", "meaning": "a decimal amount or count"},
            {"type": "integer", "meaning": "a whole number"},
            {"type": "boolean", "meaning": "true or false"},
            {"type": "string", "meaning": "text, compared with == and in"},
        ],
        "operators": [
            "+ - * / // %",
            "== != < <= > >=",
            "and or not",
            "x if condition else y",
            "in, not in",
            "lists [a, b] and mappings {k: v}",
        ],
        "forbidden": [
            "imports",
            "attribute access on objects",
            "calls to anything but the functions above",
            "comprehensions",
            "lambda",
            "assignment inside expressions",
            "powers above 2**64",
        ],
        "document": {
            "required": list(REQUIRED_KEYS),
            "optional": [k for k in TOP_KEYS if k not in REQUIRED_KEYS],
            "flag_kinds": list(FLAG_KINDS),
            "statuses": list(STATUSES),
        },
        "test_format": {
            "name": "what the test proves",
            "inputs": "{input: value, ...}",
            "expect": "{output: value, ...}",
            "expect_flags": "[needs_legal_confirmation]",
            "expect_no_flags": "true",
        },
        "lifecycle": [
            "propose: schema check, diff, golden tests, shadow evaluation; status proposed or tested",
            "approve: a different person with the compliance or hr_head role, with a fresh sign-in; needs status tested",
            "activate: an approver with a fresh sign-in; the previous active version retires; effective_from may be in the future",
            "the loader ignores an active row that skipped any of these and raises a security event",
        ],
    }


__all__ = [
    "APPROVER_ROLES",
    "FUNCTION_DOCS",
    "PROPOSER_ROLES",
    "CheckReport",
    "PolicyError",
    "PolicyVersions",
    "check_draft",
    "reference",
    "shadow_evaluate",
    "validate_document",
]
