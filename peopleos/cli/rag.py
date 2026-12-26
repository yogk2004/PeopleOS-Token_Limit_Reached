"""`peopleos rag ingest|ask|status`: the handbook index behind the helpdesk and the concierge."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

rag_app = typer.Typer(
    help="Handbook retrieval index (local embeddings, pgvector)", no_args_is_help=True
)
console = Console()


@rag_app.command("ingest")
def ingest(
    path: Path | None = typer.Option(
        None, help="Folder of markdown files (default policies/handbook)"
    ),
    docs: bool = typer.Option(
        False, "--docs", help="Index docs/POLICY_AUTHORING.md for the policy help chatbot instead"
    ),
) -> None:
    """Chunk and embed the handbook (or the authoring guide) into doc_chunk, idempotent per file."""
    from peopleos.kernel import rag
    from peopleos.kernel.db import DbContext, get_db
    from peopleos.settings import REPO_ROOT

    files = [REPO_ROOT / "docs" / "POLICY_AUTHORING.md"] if docs else None
    with get_db().tx(ctx=DbContext.system()) as conn:
        counts = rag.ingest(conn, path, files=files)
    console.print(f"[green]ingested[/green] {counts['chunks']} chunks from {counts['files']} files")


@rag_app.command("ask")
def ask(question: str, k: int = typer.Option(4, help="passages to show")) -> None:
    """Show what retrieval returns for a question (no model call)."""
    from peopleos.kernel import rag
    from peopleos.kernel.db import DbContext, get_db

    with get_db().tx(ctx=DbContext.system()) as conn:
        cached = rag.cache_lookup(conn, question)
        hits = rag.search(conn, question, k=k)
    if cached:
        console.print(
            f"[cyan]semantic cache hit[/cyan] ({cached['score']}): {cached.get('answer')}"
        )
    table = Table(title=f"top {k} passages")
    table.add_column("score")
    table.add_column("section")
    table.add_column("text")
    for h in hits:
        table.add_row(str(h["score"]), h["section"], h["text"][:160].replace("\n", " "))
    console.print(table)


@rag_app.command("status")
def status() -> None:
    """Chunks per source and cache size."""
    from peopleos.kernel.db import DbContext, get_db

    with get_db().tx(ctx=DbContext.system()) as conn:
        rows = conn.execute(
            "select source, count(*) as n from doc_chunk group by source order by source"
        ).fetchall()
        cache = conn.execute(
            "select count(*) as n, coalesce(sum(hits),0) as hits from semantic_cache"
        ).fetchone()
    for r in rows:
        console.print(f"{r['source']:32} {r['n']:4} chunks")
    assert cache is not None
    console.print(f"semantic cache: {cache['n']} answers, {cache['hits']} hits")


def register(app: typer.Typer) -> None:
    app.add_typer(rag_app, name="rag")
