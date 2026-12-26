"""Plain-SQL migrations.

Files live in `migrations/NNN_name.sql` and run in name order exactly once. `_grants.sql`
runs after every migration batch (idempotent) so new tables are reachable by the app role.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any  # noqa: F401

from psycopg import sql

from peopleos.kernel.db import Database
from peopleos.settings import REPO_ROOT

MIGRATIONS_DIR = REPO_ROOT / "migrations"


def ensure_app_role(db: Database, password: str) -> None:
    """Create or update the non-superuser role used by the API and worker.

    Role DDL cannot take bind parameters, so the password is composed as a safe SQL literal.
    """
    with db.tx(admin=True) as conn:
        row = conn.execute("select 1 from pg_roles where rolname = 'peopleos_app'").fetchone()
        if row is None:
            conn.execute(
                sql.SQL(
                    "create role peopleos_app login nosuperuser nocreatedb nocreaterole password {}"
                ).format(sql.Literal(password))
            )
        else:
            conn.execute(
                sql.SQL("alter role peopleos_app with password {}").format(sql.Literal(password))
            )
        conn.execute("create extension if not exists vector")
        current = conn.execute("select current_database() as d").fetchone()
        assert current is not None
        db_name = current["d"]
        conn.execute(
            sql.SQL("grant connect on database {} to peopleos_app").format(sql.Identifier(db_name))
        )


def applied(db: Database) -> set[str]:
    with db.tx(admin=True) as conn:
        conn.execute(
            "create table if not exists schema_migrations "
            "(name text primary key, applied_at timestamptz not null default now())"
        )
        rows = conn.execute("select name from schema_migrations").fetchall()
    return {r["name"] for r in rows}


def pending(db: Database) -> list[Path]:
    done = applied(db)
    files = sorted(p for p in MIGRATIONS_DIR.glob("*.sql") if not p.name.startswith("_"))
    return [p for p in files if p.name not in done]


def run_migrations(
    db: Database, app_password: str | None = None, echo: Callable[[str], None] = print
) -> list[str]:
    if app_password:
        ensure_app_role(db, app_password)
    ran: list[str] = []
    for path in pending(db):
        with db.tx(admin=True) as conn:
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("insert into schema_migrations(name) values (%s)", (path.name,))
        ran.append(path.name)
        echo(f"applied {path.name}")
    grants = MIGRATIONS_DIR / "_grants.sql"
    if grants.exists():
        with db.tx(admin=True) as conn:
            conn.execute(grants.read_text(encoding="utf-8"))
    return ran
