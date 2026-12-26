"""Database access.

Two connection pools:
- `app` pool: the non-superuser role `peopleos_app`. Row-level security applies.
- `admin` pool: the Postgres superuser. Only migrations, seeding and tests use it.

Every transaction for a human or agent principal sets Postgres session settings
(`app.user_id`, `app.roles`, `app.emp_id`, `app.org_unit`) that the RLS policies read.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from peopleos.kernel.errors import DatabaseUnavailable


@dataclass(frozen=True)
class DbContext:
    """Who the transaction runs for. RLS policies read these values."""

    user_id: str = ""
    roles: tuple[str, ...] = ()
    emp_id: str = ""
    org_unit: str = ""
    acting_for: str = ""
    extra: dict[str, str] = field(default_factory=dict)

    @staticmethod
    def system() -> DbContext:
        return DbContext(user_id="system", roles=("system",))


def _is_connection_refused(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(
        s in text
        for s in (
            "connection refused",
            "could not connect",
            "actively refused",
            "is the server running",
            "connection timed out",
            "server closed the connection",
            "no route to host",
        )
    )


class Database:
    def __init__(
        self, url: str, admin_url: str | None = None, min_size: int = 1, max_size: int = 8
    ):
        self.url = url
        self.admin_url = admin_url or url
        self._min, self._max = min_size, max_size
        self._pool: ConnectionPool | None = None
        self._admin_pool: ConnectionPool | None = None
        self._lock = threading.Lock()

    # ---- pools -------------------------------------------------------------
    def _make_pool(self, url: str) -> ConnectionPool:
        return ConnectionPool(
            url,
            min_size=self._min,
            max_size=self._max,
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
            timeout=10,
            reconnect_timeout=5,
        )

    @property
    def pool(self) -> ConnectionPool:
        with self._lock:
            if self._pool is None:
                try:
                    self._pool = self._make_pool(self.url)
                except psycopg.OperationalError as exc:  # pragma: no cover - env specific
                    raise DatabaseUnavailable(DatabaseUnavailable.friendly) from exc
            return self._pool

    @property
    def admin_pool(self) -> ConnectionPool:
        with self._lock:
            if self._admin_pool is None:
                try:
                    self._admin_pool = self._make_pool(self.admin_url)
                except psycopg.OperationalError as exc:  # pragma: no cover
                    raise DatabaseUnavailable(DatabaseUnavailable.friendly) from exc
            return self._admin_pool

    def close(self) -> None:
        for p in (self._pool, self._admin_pool):
            if p is not None:
                p.close()
        self._pool = self._admin_pool = None

    # ---- transactions ------------------------------------------------------
    @contextmanager
    def tx(
        self, ctx: DbContext | None = None, admin: bool = False
    ) -> Iterator[psycopg.Connection[Any]]:
        """A transaction. Commits on success, rolls back on error.

        `ctx` sets the principal for row-level security. `admin=True` uses the superuser
        pool (migrations, seed, tests only).
        """
        pool = self.admin_pool if admin else self.pool
        try:
            with pool.connection() as conn:
                with conn.transaction():
                    if ctx is not None:
                        set_db_context(conn, ctx)
                    yield conn
        except (psycopg.OperationalError, Exception) as exc:  # noqa: BLE001
            if isinstance(exc, psycopg.OperationalError) and _is_connection_refused(exc):
                raise DatabaseUnavailable(DatabaseUnavailable.friendly) from exc
            if type(exc).__name__ == "PoolTimeout" or "pool" in type(exc).__module__:
                raise DatabaseUnavailable(DatabaseUnavailable.friendly) from exc
            raise

    def ping(self) -> bool:
        try:
            with self.tx(admin=False) as conn:
                conn.execute("select 1")
            return True
        except DatabaseUnavailable:
            return False


def set_db_context(conn: psycopg.Connection[Any], ctx: DbContext) -> None:
    """Publish the principal to Postgres for RLS policies (transaction-local)."""
    conn.execute("select set_config('app.user_id', %s, true)", (ctx.user_id,))
    conn.execute("select set_config('app.roles', %s, true)", (",".join(ctx.roles),))
    conn.execute("select set_config('app.emp_id', %s, true)", (ctx.emp_id,))
    conn.execute("select set_config('app.org_unit', %s, true)", (ctx.org_unit,))
    conn.execute("select set_config('app.acting_for', %s, true)", (ctx.acting_for,))


_default: Database | None = None
_default_lock = threading.Lock()


def get_db() -> Database:
    """Process-wide database built from settings."""
    global _default
    with _default_lock:
        if _default is None:
            from peopleos.settings import get_settings

            s = get_settings()
            _default = Database(s.db_url, s.db_admin_url)
        return _default


def set_default_db(db: Database | None) -> None:
    """Tests point the kernel at a throw-away database."""
    global _default
    with _default_lock:
        _default = db
