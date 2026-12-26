"""`peopleos connector generate|list`: a connector and skill stubs from an OpenAPI file."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from peopleos.settings import REPO_ROOT

connector_app = typer.Typer(help="Connectors to external systems.", no_args_is_help=True)
console = Console()


@connector_app.command("generate")
def generate(
    name: str = typer.Argument(..., help="short lowercase name, e.g. bgv"),
    openapi: Path = typer.Option(..., "--openapi", help="OpenAPI 3 file (YAML or JSON)"),
    pack: str | None = typer.Option(
        None, "--pack", help="add to this existing pack instead of creating packs/<name>_connector"
    ),
    owner_role: str = typer.Option("it_owner", "--owner-role", help="role that owns outages"),
) -> None:
    """Create a connector definition and one skill stub per operation."""
    from peopleos.cli.scaffold import ScaffoldError, generate_connector

    try:
        result = generate_connector(REPO_ROOT, name, openapi, pack=pack, owner_role=owner_role)
    except ScaffoldError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    for p in result["created"]:
        console.print(f"[green]wrote[/green] {Path(p).relative_to(REPO_ROOT)}")
    console.print(
        f"operations: {', '.join(result['operations'])}\n"
        f"Next: set {result['env_var']} in .env (and .env.example), point it at the mock or the real "
        f"system, call the skills from a workflow, then `peopleos pack check {result['pack']}`."
    )


@connector_app.command("list")
def list_connectors() -> None:
    """Connectors declared by every pack."""
    from peopleos.kernel.registry.loader import Registry

    reg = Registry.load()
    t = Table(title="Connectors")
    for col in ("name", "pack", "kind", "owner", "base url env", "description"):
        t.add_column(col)
    for c in sorted(reg.connectors.values(), key=lambda c: c.name):
        t.add_row(c.name, c.pack, c.kind, c.owner_role, c.base_url_env or "-", c.description[:60])
    console.print(t)


def register(app: typer.Typer) -> None:
    app.add_typer(connector_app, name="connector")
