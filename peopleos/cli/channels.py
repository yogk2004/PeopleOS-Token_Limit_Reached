"""`peopleos channels status|link|unlink|drain|replay`: chat channels without opening Slack."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

channels_app = typer.Typer(
    help="Chat channels: identity links, outbox, replays.", no_args_is_help=True
)
console = Console()


@channels_app.command()
def status() -> None:
    """Which adapters are configured, how many people are linked, what waits in the outbox."""
    from peopleos.kernel.channels import load_adapters
    from peopleos.kernel.channels.outbox import pending_counts
    from peopleos.kernel.db import DbContext, get_db
    from peopleos.settings import get_settings

    adapters = load_adapters(get_settings())
    with get_db().tx(ctx=DbContext.system()) as conn:
        links = {
            str(r["channel"]): int(r["n"])
            for r in conn.execute(
                "select channel, count(*) as n from channel_identity group by channel"
            ).fetchall()
        }
        pending = pending_counts(conn)
    t = Table(title="channels")
    for c in ("channel", "configured", "linked people", "outbox pending"):
        t.add_column(c)
    for name, ad in sorted(adapters.items()):
        t.add_row(
            name,
            "[green]yes[/green]" if ad.configured else "[yellow]no[/yellow]",
            str(links.get(name, 0)),
            str(pending.get(name, 0)),
        )
    console.print(t)
    console.print(f"web links point at {get_settings().web_url}")


@channels_app.command()
def link(
    channel: str,
    external_id: str,
    email: str,
    yes: bool = typer.Option(False, "--yes", help="do not ask"),
) -> None:
    """Link a channel user id to the account with this e-mail (recorded as an admin link)."""
    from peopleos.kernel.channels import identity
    from peopleos.kernel.db import DbContext, get_db

    if not yes and not typer.confirm(
        f"Link {channel} user {external_id} to {email}?", default=False
    ):
        raise typer.Exit(1)
    with get_db().tx(ctx=DbContext.system()) as conn:
        row = conn.execute(
            "select user_id from user_account where lower(email) = lower(%s) and kind = 'human' and active",
            (email,),
        ).fetchone()
        if row is None:
            console.print(f"[red]no active human account with e-mail {email}[/red]")
            raise typer.Exit(1)
        identity.link(conn, channel, external_id, str(row["user_id"]), verified_by="admin")
    console.print(f"[green]linked[/green] {channel}:{external_id} -> {row['user_id']}")


@channels_app.command()
def unlink(channel: str, external_id: str) -> None:
    """Remove a channel link."""
    from peopleos.kernel.channels import identity
    from peopleos.kernel.db import DbContext, get_db

    with get_db().tx(ctx=DbContext.system()) as conn:
        ok = identity.unlink(conn, channel, external_id)
    console.print("[green]unlinked[/green]" if ok else "[yellow]no such link[/yellow]")


@channels_app.command()
def drain(
    channel: str | None = typer.Option(
        None, "--channel", help="one channel (default: all configured)"
    ),
    limit: int = typer.Option(50, "--limit"),
) -> None:
    """Deliver pending outbox rows once (the long-running loop is `peopleos run channels`)."""
    from peopleos.kernel.channels import load_adapters
    from peopleos.kernel.channels.outbox import drain as drain_once
    from peopleos.kernel.db import DbContext, get_db
    from peopleos.settings import get_settings

    adapters = load_adapters(get_settings())
    names = (
        [channel] if channel else [n for n, a in adapters.items() if a.configured and n != "web"]
    )
    for name in names:
        ad = adapters.get(name)
        if ad is None:
            console.print(f"[red]unknown channel {name}[/red]")
            raise typer.Exit(1)
        with get_db().tx(ctx=DbContext.system()) as conn:
            res = drain_once(conn, ad, limit=limit)
        console.print(f"{name}: sent {res['sent']}, failed {res['failed']}")


@channels_app.command()
def replay(
    channel: str,
    fixture: Path = typer.Argument(..., help="a recorded channel payload (JSON)"),
    as_user: str | None = typer.Option(
        None, "--as", help="treat the payload's sender as this account (e-mail) without a link"
    ),
) -> None:
    """Run a recorded payload through receive -> concierge -> render and print the result.

    This is the demo fallback when Slack or Teams is unreachable: the kernel, the audit and the
    reply are identical, only the transport is skipped."""
    from peopleos.channels.dispatch import handle
    from peopleos.kernel.bootstrap import get_kernel
    from peopleos.kernel.channels import load_adapters

    k = get_kernel()
    adapter = load_adapters(k.settings).get(channel)
    if adapter is None:
        console.print(f"[red]unknown channel {channel}[/red]")
        raise typer.Exit(1)
    payload = json.loads(fixture.read_text(encoding="utf-8"))
    inbound = adapter.receive(payload)
    if inbound is None:
        console.print("[yellow]the adapter ignored this payload (not a user message)[/yellow]")
        raise typer.Exit(0)
    if as_user:
        inbound.email = as_user
    reply = handle(k, adapter, inbound)
    if reply is None:
        console.print("[yellow]no reply[/yellow]")
        return
    console.print_json(json.dumps(adapter.render(reply), default=str))


def register(app: typer.Typer) -> None:
    app.add_typer(channels_app, name="channels")
