"""Retrieval over the company handbook: chunk by heading, embed locally, search with pgvector.

Used by the Helpdesk pack, the concierge and the policy editor's help chatbot. Everything runs on
the CPU with FastEmbed (bge-small, 384 dimensions); nothing leaves the machine. A semantic cache
answers repeated questions without a model call.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg

from peopleos.kernel.models.embeddings import Embedder, default_embedder
from peopleos.settings import REPO_ROOT

HANDBOOK_DIR = REPO_ROOT / "policies" / "handbook"
CHUNK_MAX_CHARS = 1200
_HEADING = re.compile(r"^(#{1,3})\s+(.*)$")


@dataclass
class Chunk:
    source: str
    section: str
    heading: str
    text: str
    meta: dict[str, Any] = field(default_factory=dict)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]


def chunk_markdown(path: Path) -> list[Chunk]:
    """One chunk per heading section (long sections split at paragraph boundaries)."""
    source = path.stem
    title = source
    chunks: list[Chunk] = []
    heading = ""
    buf: list[str] = []
    level_path: list[str] = []

    def flush() -> None:
        body = "\n".join(buf).strip()
        buf.clear()
        if not body:
            return
        section = "#".join([source] + [s for s in level_path if s])
        paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        piece = ""
        parts: list[str] = []
        for para in paras:
            if piece and len(piece) + len(para) + 2 > CHUNK_MAX_CHARS:
                parts.append(piece)
                piece = para
            else:
                piece = f"{piece}\n\n{para}" if piece else para
        if piece:
            parts.append(piece)
        for i, part in enumerate(parts):
            sec = section if len(parts) == 1 else f"{section}#{i + 1}"
            text = f"{title} / {heading}\n\n{part}" if heading else f"{title}\n\n{part}"
            chunks.append(Chunk(source, sec, heading or title, text, {"title": title}))

    for line in path.read_text(encoding="utf-8").splitlines():
        m = _HEADING.match(line)
        if m:
            flush()
            level, heading = len(m.group(1)), m.group(2).strip()
            if level == 1:
                title = heading
                level_path = []
                heading = ""
            else:
                level_path = level_path[: level - 2] + [_slug(heading)]
            continue
        buf.append(line)
    flush()
    return chunks


def _vec(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


def ingest(
    conn: psycopg.Connection[Any],
    root: Path | None = None,
    embedder: Embedder | None = None,
    *,
    replace: bool = True,
    files: Sequence[Path] | None = None,
) -> dict[str, int]:
    """Embed every markdown file under `root` (or the given files) into doc_chunk. Idempotent
    per source file: the file's stem is its source name."""
    root = root or HANDBOOK_DIR
    embedder = embedder or default_embedder()
    files = list(files) if files is not None else sorted(root.glob("*.md"))
    total = 0
    for path in files:
        chunks = chunk_markdown(path)
        if replace:
            conn.execute("delete from doc_chunk where source = %s", (path.stem,))
        for start in range(0, len(chunks), 32):
            batch = chunks[start : start + 32]
            vectors = embedder.embed([c.text for c in batch], conn, tag=f"ingest:{path.stem}")
            for c, v in zip(batch, vectors, strict=True):
                conn.execute(
                    "insert into doc_chunk(source, section, heading, text, embedding, meta) values (%s,%s,%s,%s,%s::vector,%s)",
                    (c.source, c.section, c.heading, c.text, _vec(v), json.dumps(c.meta)),
                )
        total += len(chunks)
    return {"files": len(files), "chunks": total}


def search(
    conn: psycopg.Connection[Any],
    question: str,
    k: int = 4,
    embedder: Embedder | None = None,
    *,
    run_id: str = "",
    sources: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Nearest chunks to the question; `sources` narrows to named documents (by file stem)."""
    embedder = embedder or default_embedder()
    (q,) = embedder.embed([question], conn, run_id=run_id, tag="query")
    if sources:
        rows = conn.execute(
            """select chunk_id, source, section, heading, text, 1 - (embedding <=> %s::vector) as score
                 from doc_chunk where source = any(%s) order by embedding <=> %s::vector limit %s""",
            (_vec(q), list(sources), _vec(q), k),
        ).fetchall()
    else:
        rows = conn.execute(
            """select chunk_id, source, section, heading, text, 1 - (embedding <=> %s::vector) as score
                 from doc_chunk order by embedding <=> %s::vector limit %s""",
            (_vec(q), _vec(q), k),
        ).fetchall()
    return [{**dict(r), "score": round(float(r["score"]), 4)} for r in rows]


def cache_lookup(
    conn: psycopg.Connection[Any],
    question: str,
    embedder: Embedder | None = None,
    *,
    threshold: float = 0.92,
    run_id: str = "",
) -> dict[str, Any] | None:
    """A close-enough earlier question answers this one without a model call."""
    embedder = embedder or default_embedder()
    (q,) = embedder.embed([question], conn, run_id=run_id, tag="cache")
    row = conn.execute(
        """select id, question, answer, 1 - (embedding <=> %s::vector) as score
             from semantic_cache where expires_at is null or expires_at > now()
            order by embedding <=> %s::vector limit 1""",
        (_vec(q), _vec(q)),
    ).fetchone()
    if row is None or float(row["score"]) < threshold:
        return None
    conn.execute("update semantic_cache set hits = hits + 1 where id = %s", (row["id"],))
    answer = dict(row["answer"]) if isinstance(row["answer"], dict) else {"answer": row["answer"]}
    return {
        **answer,
        "cache_id": int(row["id"]),
        "cached_question": row["question"],
        "score": round(float(row["score"]), 4),
    }


def cache_store(
    conn: psycopg.Connection[Any],
    question: str,
    answer: dict[str, Any],
    embedder: Embedder | None = None,
    *,
    ttl_days: int = 30,
) -> int:
    embedder = embedder or default_embedder()
    (q,) = embedder.embed([question], conn, tag="cache-store")
    row = conn.execute(
        "insert into semantic_cache(question, embedding, answer, expires_at) values (%s, %s::vector, %s, now() + make_interval(days => %s)) returning id",
        (question, _vec(q), json.dumps(answer), ttl_days),
    ).fetchone()
    assert row is not None
    return int(row["id"])
