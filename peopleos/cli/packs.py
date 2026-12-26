"""`peopleos pack list|check`: the service lines a worker will load, and a pre-flight check."""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

from peopleos.settings import REPO_ROOT

pack_app = typer.Typer(help="Packs (service lines): list and check.", no_args_is_help=True)
console = Console()


@pack_app.command("list")
def list_packs() -> None:
    """Every pack with its workflows, skills, agents, connectors and rules."""
    from peopleos.company.loader import default_company
    from peopleos.kernel.bootstrap import build_rules
    from peopleos.kernel.registry.loader import Registry

    reg = Registry.load()
    rules, _ = build_rules(default_company(), reg)
    t = Table(title="Packs")
    for col in ("pack", "version", "owner", "workflows", "skills", "agents", "connectors", "rules"):
        t.add_column(col)
    for name, m in sorted(reg.packs.items()):
        own_rules = [rid for rid, r in rules.rules.items() if str(r.path).startswith(str(m.path))]
        t.add_row(
            name,
            m.version,
            m.owner_role,
            ", ".join(w for w, wf in reg.workflows.items() if wf.pack == name) or "-",
            str(sum(1 for s in reg.skills.values() if s.pack == name)),
            str(sum(1 for a in reg.agents.values() if a.pack == name)),
            str(sum(1 for c in reg.connectors.values() if c.pack == name)),
            ", ".join(own_rules) or "-",
        )
    console.print(t)


@pack_app.command("check")
def check(name: str = typer.Argument(..., help="pack name as in pack.yaml")) -> None:
    """Pre-flight: workflows reference known skills, agents and rules; the pack's rules have
    passing golden tests; no kernel internals are imported. Exit 1 on problems."""
    from peopleos.cli.scaffold import check_pack

    problems = check_pack(REPO_ROOT, name)
    for p in problems:
        console.print(f"[red]problem[/] {p}")
    if problems:
        raise typer.Exit(1)
    console.print(f"[green]ok[/] pack {name} loads cleanly and its golden tests pass")


def register(app: typer.Typer) -> None:
    app.add_typer(pack_app, name="pack")
