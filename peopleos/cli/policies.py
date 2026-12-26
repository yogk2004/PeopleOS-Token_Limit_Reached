"""`peopleos policies list|test|explain|check|versions`: rules in code, with their golden tests."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

policies_app = typer.Typer(
    help="Policy rules: list, run golden tests, explain a rule.", no_args_is_help=True
)
console = Console()


def _engine():
    from peopleos.company.loader import default_company
    from peopleos.kernel.bootstrap import build_rules

    rules, _cal = build_rules(default_company())
    return rules


@policies_app.command("list")
def list_rules() -> None:
    """Show every rule with version, owner, legal-confirmation flag and test count."""
    eng = _engine()
    t = Table(title="Policy rules")
    for col in ("rule", "version", "owner", "needs legal confirmation", "tests", "source"):
        t.add_column(col)
    for rid, r in sorted(eng.rules.items()):
        t.add_row(
            rid,
            r.version,
            r.owner,
            "yes" if r.needs_legal_confirmation else "no",
            str(len(r.tests)),
            r.source[:70],
        )
    console.print(t)


@policies_app.command("test")
def run_tests(rule: str | None = typer.Argument(None, help="Rule id (default: all)")) -> None:
    """Run the golden tests declared inside the rule files. Exit 1 on any failure."""
    eng = _engine()
    report = eng.run_golden_tests(rule)
    bad = [r for r in report if not r["ok"]]
    for r in report:
        mark = "[green]PASS[/]" if r["ok"] else "[red]FAIL[/]"
        console.print(
            f"{mark} {r['rule']} :: {r['test']}"
            + ("" if r["ok"] else f"  {'; '.join(r['failures'])}")
        )
    console.print(f"{len(report) - len(bad)}/{len(report)} golden tests passed")
    if bad:
        raise typer.Exit(1)


@policies_app.command()
def explain(rule: str, inputs: str = typer.Option("{}", help="JSON object of inputs")) -> None:
    """Evaluate a rule once and print the trace, outputs and flags."""
    eng = _engine()
    res = eng.evaluate(rule, json.loads(inputs))
    console.print_json(json.dumps(res.as_dict(), default=str))


@policies_app.command()
def check(file: Path = typer.Argument(..., help="A draft rule file")) -> None:
    """Schema, golden tests and diff for a draft, without saving anything. Exit 1 on problems."""
    import yaml

    from peopleos.kernel.rules.versions import check_draft

    text = file.read_text(encoding="utf-8")
    raw = yaml.safe_load(text) or {}
    rule_id = str(raw.get("rule", file.stem)) if isinstance(raw, dict) else file.stem
    report = check_draft(_engine(), None, rule_id, text)
    for line in report.diff:
        console.print(line, highlight=False, markup=False)
    for t in report.tests:
        mark = "[green]PASS[/]" if t["ok"] else "[red]FAIL[/]"
        console.print(f"{mark} {t['test']}" + ("" if t["ok"] else f"  {'; '.join(t['failures'])}"))
    for problem in report.problems:
        console.print(f"[red]problem[/] {problem}")
    if report.problems or not report.tests_passed:
        console.print("[red]not ready[/]: fix the problems or the tests before proposing")
        raise typer.Exit(1)
    console.print(
        f"[green]ready[/] {rule_id} {report.summary['version']}: {len(report.tests)} golden tests pass"
    )


@policies_app.command()
def versions(rule: str | None = typer.Argument(None, help="Rule id (default: all)")) -> None:
    """Stored rule versions and their status."""
    from peopleos.kernel.db import DbContext, get_db
    from peopleos.kernel.rules.versions import PolicyVersions

    with get_db().tx(ctx=DbContext.system()) as conn:
        rows = PolicyVersions(_engine()).versions(conn, rule)
    t = Table(title="Rule versions")
    for col in (
        "id",
        "rule",
        "semver",
        "status",
        "proposed by",
        "approved by",
        "effective from",
        "tests",
    ):
        t.add_column(col)
    for r in rows:
        t.add_row(
            str(r["id"]),
            r["rule_id"],
            r["semver"],
            r["status"],
            r.get("proposed_by") or "",
            r.get("approved_by") or "",
            r.get("effective_from") or "",
            "pass" if r.get("tests_passed") else "fail",
        )
    console.print(t)


def register(app: typer.Typer) -> None:
    app.add_typer(policies_app, name="policies")
