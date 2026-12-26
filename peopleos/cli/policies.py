"""`peopleos policies list|test|explain`: rules in code, with their golden tests."""

from __future__ import annotations

import json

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


def register(app: typer.Typer) -> None:
    app.add_typer(policies_app, name="policies")
