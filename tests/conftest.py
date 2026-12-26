"""Shared fixtures.

`db` creates (once) a throw-away database `peopleos_test`, runs migrations and seeds the synthetic
company. Tests marked `db` skip with a clear message when Postgres is not reachable.
"""

from __future__ import annotations

import os
from urllib.parse import urlsplit, urlunsplit

import pytest

from peopleos.kernel.db import Database, set_default_db

TEST_DB = "peopleos_test"


def _swap_db(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "/" + name, parts.query, parts.fragment))


@pytest.fixture(scope="session")
def settings():
    os.environ.setdefault("PEOPLEOS_MODE", "demo")
    from peopleos.settings import get_settings

    return get_settings()


@pytest.fixture(scope="session")
def db(settings):
    """Database handle for the test database (migrated and seeded)."""
    import psycopg

    from peopleos.kernel.migrate import run_migrations

    admin_main = settings.db_admin_url
    try:
        with psycopg.connect(admin_main, autocommit=True, connect_timeout=3) as conn:
            exists = conn.execute(
                "select 1 from pg_database where datname = %s", (TEST_DB,)
            ).fetchone()
            if not exists:
                conn.execute(f'create database "{TEST_DB}"')
    except psycopg.OperationalError as exc:  # pragma: no cover - env specific
        pytest.skip(f"PostgreSQL not reachable ({exc}); run `docker compose up -d db`")
    database = Database(
        _swap_db(settings.db_url, TEST_DB), _swap_db(admin_main, TEST_DB), max_size=6
    )
    run_migrations(database, settings.postgres_app_password, echo=lambda _m: None)
    set_default_db(database)
    yield database
    database.close()
    set_default_db(None)


@pytest.fixture(scope="session")
def envelope(db):
    from peopleos.kernel.crypto import Envelope, LocalKeyringProvider

    env = Envelope(LocalKeyringProvider("11" * 32))
    with db.tx(admin=True) as conn:
        env.ensure_active_key(conn)
    import peopleos.kernel.crypto.envelope as envmod

    envmod._default = env  # kernel code uses the test key
    return env


@pytest.fixture(scope="session")
def seeded(db, envelope, settings):
    """Seed the synthetic company once per session (reset first)."""
    from peopleos.company.loader import default_company
    from peopleos.company.seed import seed_database

    counts = seed_database(
        db, default_company(), envelope, settings.demo_password, reset=True, echo=lambda _m: None
    )
    return counts


@pytest.fixture
def conn(db, seeded):
    """An admin connection in a transaction that is rolled back after the test."""
    with db.admin_pool.connection() as c:
        with c.transaction(force_rollback=True):
            yield c


# ---- Phase 2: kernel with the fixture pack and in-process mocks ------------------------------
FIXTURE_PACKS = __import__("pathlib").Path(__file__).parent / "fixtures" / "packs"
REAL_PACKS = __import__("pathlib").Path(__file__).resolve().parents[1] / "packs"


@pytest.fixture(scope="session")
def mocks_client():
    from starlette.testclient import TestClient

    from mocks.app import app

    return TestClient(app)


@pytest.fixture(scope="session")
def kernel(db, seeded, settings, mocks_client):
    from peopleos.kernel.bootstrap import build_kernel, set_kernel
    from peopleos.kernel.clock import Clock

    k = build_kernel(
        db=db,
        settings=settings,
        pack_roots=[FIXTURE_PACKS, REAL_PACKS],  # the fixture pack plus the shipped packs
        http_client=mocks_client,
        worker_id="test-worker",
    )
    fast = Clock(scale=1_000_000)  # timers fire immediately; calendar rules are unaffected
    k.engine.clock = fast
    k.tasks.clock = fast
    set_kernel(k)
    yield k
    set_kernel(None)


@pytest.fixture
def people(kernel):
    """Load demo principals by email: people['kavya.iyer'] etc."""
    from peopleos.kernel.db import DbContext
    from peopleos.kernel.identity.auth import load_principal

    class _People:
        def __getitem__(self, handle: str):
            email = handle if "@" in handle else f"{handle}@tbo.example"
            with kernel.db.tx(ctx=DbContext.system()) as conn:
                row = conn.execute(
                    "select user_id from user_account where lower(email) = lower(%s)", (email,)
                ).fetchone()
                assert row is not None, f"no account for {email}"
                return load_principal(conn, row["user_id"])

    return _People()
