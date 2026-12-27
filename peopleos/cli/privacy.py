"""`peopleos privacy export|requests|erase|retention|policy`: the DSAR export, erasure by
anonymisation and the retention job (deliverable H), run by the operator without the web app."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.table import Table

privacy_app = typer.Typer(
    help="Privacy jobs: DSAR export, data-subject requests, erasure, retention.",
    no_args_is_help=True,
)
if TYPE_CHECKING:
    from peopleos.kernel.pdp.governance import Governance

console = Console()
EXPORT_DIR = Path("private") / "exports"


def _governance() -> Governance:
    from peopleos.kernel.pdp.governance import Governance

    return Governance.load()


@privacy_app.command()
def export(
    emp_id: str,
    out: Path | None = typer.Option(None, "--out", help="where to write the JSON"),
    stdout: bool = typer.Option(
        False, "--stdout", help="print the export instead of writing a file"
    ),
) -> None:
    """Write one person's DSAR export (clear copy) to private/exports/<emp_id>.json."""
    from peopleos.kernel.db import DbContext, get_db
    from peopleos.kernel.privacy import dsar_export

    with get_db().tx(ctx=DbContext.system()) as conn:
        try:
            doc = dsar_export(conn, emp_id, requested_by="cli", actor_type="system")
        except LookupError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
    text = json.dumps(doc, indent=2, default=str)
    if stdout:
        print(text)
        return
    target = out or (EXPORT_DIR / f"{emp_id}.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    counts = {k: (len(v) if isinstance(v, list) else 1) for k, v in doc["sections"].items()}
    console.print(f"wrote {target} ({len(text):,} bytes), request {doc['request_id']}")
    console.print("sections: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    console.print(
        "[dim]the file holds clear personal data: keep it under private/ (gitignored)[/dim]"
    )


@privacy_app.command()
def requests(
    all_rows: bool = typer.Option(False, "--all", help="include resolved requests"),
) -> None:
    """List data-subject requests (open ones by default)."""
    from peopleos.kernel.db import DbContext, get_db

    with get_db().tx(ctx=DbContext.system()) as conn:
        rows = conn.execute(
            "select request_id, person_id, request_type, status, owner_user_id, sla_due, created_at "
            "from dsar_request where %s or status = 'open' order by created_at desc limit 200",
            (all_rows,),
        ).fetchall()
    t = Table(title="data-subject requests")
    for c in ("request", "person", "type", "status", "owner", "due", "raised"):
        t.add_column(c)
    for r in rows:
        t.add_row(
            str(r["request_id"]),
            str(r["person_id"]),
            str(r["request_type"]),
            str(r["status"]),
            str(r["owner_user_id"] or "-"),
            r["sla_due"].strftime("%Y-%m-%d") if r["sla_due"] else "-",
            r["created_at"].strftime("%Y-%m-%d %H:%M"),
        )
    console.print(t)


@privacy_app.command()
def erase(
    emp_id: str,
    reason: str = typer.Option(..., "--reason", help="why; it is logged in the audit chain"),
    yes: bool = typer.Option(False, "--yes", help="do not ask"),
) -> None:
    """Erase an exited person by anonymisation; the row stays as a tombstone. Irreversible."""
    from peopleos.kernel.db import DbContext, get_db
    from peopleos.kernel.privacy import ErasureRefused, anonymise, retention_policy

    if len(reason.strip()) < 8:
        console.print("[red]state the reason in a sentence[/red]")
        raise typer.Exit(2)
    if not yes and not typer.confirm(f"Erase {emp_id}'s identifiers for good?"):
        raise typer.Exit(1)
    policy = retention_policy(_governance().raw)
    with get_db().tx(ctx=DbContext.system()) as conn:
        try:
            result = anonymise(
                conn,
                emp_id,
                actor="cli",
                reason=reason.strip(),
                hold_days=int(policy["exited_anonymise_after_days"]),
                hold_flag=str(policy["hold_flag"]),
                actor_type="system",
            )
        except LookupError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
        except ErasureRefused as exc:
            console.print(f"[yellow]refused:[/yellow] {exc}")
            raise typer.Exit(2) from exc
    t = Table(title=f"{emp_id} anonymised (request {result['request_id']})")
    t.add_column("what")
    t.add_column("rows", justify="right")
    for k, v in result["counts"].items():
        t.add_row(k.replace("_", " "), str(v))
    console.print(t)


@privacy_app.command()
def retention(
    dry_run: bool = typer.Option(False, "--dry-run", help="count only; nothing is deleted"),
) -> None:
    """Apply the retention policy from config/governance.yaml once; every table is logged."""
    from peopleos.kernel.db import DbContext, get_db
    from peopleos.kernel.privacy import run_retention

    with get_db().tx(ctx=DbContext.system()) as conn:
        rows = run_retention(conn, _governance().raw, dry_run=dry_run, actor="cli")
    t = Table(title="retention job" + (" (dry run)" if dry_run else ""))
    for c in ("entity", "action", "rows", "rule"):
        t.add_column(c)
    for r in rows:
        rule = f"older than {r['days']} days" if "days" in r else str(r.get("rule", ""))
        if r.get("emp_ids"):
            rule += ": " + ", ".join(r["emp_ids"][:5]) + (" …" if len(r["emp_ids"]) > 5 else "")
        t.add_row(str(r["entity"]), str(r["action"]), str(r["affected"]), rule)
    console.print(t)


@privacy_app.command()
def policy() -> None:
    """Show the retention policy with defaults filled in."""
    from peopleos.kernel.privacy import retention_policy

    t = Table(title="retention policy (config/governance.yaml: retention)")
    t.add_column("setting")
    t.add_column("value")
    for k, v in retention_policy(_governance().raw).items():
        t.add_row(k, str(v))
    console.print(t)


def register(app: typer.Typer) -> None:
    app.add_typer(privacy_app, name="privacy")
