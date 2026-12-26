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


# ---- Phase 5: shipped packs with scripted models and a controllable clock ---------------------
class RoutingFake:
    """Built lazily (FakeProvider import is cheap but keeps conftest import-light)."""


def _routing_fake_class():
    import json

    from peopleos.kernel.models.fake import FakeProvider

    class _RoutingFake(FakeProvider):
        """Answers by the shape of the masked payload, so every pack agent gets a plausible reply."""

        def chat(self, model, request):
            try:
                payload = json.loads(request.messages[-1].content)
            except ValueError:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            if "documents" in payload:
                ok = bool(payload.get("all_checks_passed")) and not payload.get("missing")
                self.default = {
                    "decision": "accept" if ok else "needs_human",
                    "issues": [] if ok else ["code flagged an issue"],
                    "confidence": 0.93,
                    "reasoning": "scripted",
                }
            elif "start_date" in payload:
                self.default = {
                    "note": f"Welcome to the {payload.get('team')} team. See you on {payload.get('start_date')}.",
                    "confidence": 0.9,
                    "reasoning": "scripted",
                }
            elif "reply" in payload:
                self.default = {
                    "sentiment": "positive",
                    "themes": ["team", "tooling"],
                    "follow_up": False,
                    "confidence": 0.9,
                    "reasoning": "scripted",
                }
            elif "notice_days" in payload:
                self.default = {
                    "summary": (
                        f"Resignation with a {payload.get('notice_days')}-day notice; "
                        f"shortfall {payload.get('shortfall_days')} days; "
                        f"earned leave {payload.get('el_balance_days')} days."
                    ),
                    "confidence": 0.9,
                    "reasoning": "scripted",
                }
            elif "passages" in payload:
                question = str(payload.get("question", "")).lower()
                passages = payload.get("passages") or []
                if "mars" in question or not passages:
                    self.default = {
                        "answer": "The handbook does not cover this.",
                        "citations": [],
                        "confidence": 0.2,
                        "reasoning": "not covered",
                    }
                else:
                    first = passages[0] if isinstance(passages[0], dict) else {}
                    self.default = {
                        "answer": f"According to the handbook: {str(first.get('text', ''))[:160]}",
                        "citations": [str(first.get("id", ""))],
                        "confidence": 0.9,
                        "reasoning": "scripted",
                    }
            elif "utterance" in payload:
                u = str(payload.get("utterance", "")).lower()
                if "chutti" in u or "leave" in u or "off" in u:
                    self.default = {
                        "intent": "leave_request",
                        "slots": {"leave_type": "CL", "from_date": None, "to_date": None},
                        "confidence": 0.9,
                        "reasoning": "scripted",
                    }
                elif u.rstrip().endswith("?"):
                    self.default = {
                        "intent": "policy_question",
                        "confidence": 0.85,
                        "reasoning": "scripted",
                    }
                else:
                    self.default = {"intent": "other", "confidence": 0.3, "reasoning": "scripted"}
            elif "answers" in payload:
                self.default = {
                    "sentiment": "neutral",
                    "themes": ["growth", "manager"],
                    "would_recommend": True,
                    "follow_up": True,
                    "confidence": 0.9,
                    "reasoning": "scripted",
                }
            else:
                self.default = {"confidence": 0.2}
            return super().chat(model, request)

    return _RoutingFake


@pytest.fixture(scope="module")
def scripted(kernel, settings, envelope, mocks_client):
    """Real gateway over scripted providers and a controllable clock on the shared kernel.

    Restored afterwards; runs of shipped workflows still open are cancelled so later modules'
    fast clocks never drive them into real model calls."""
    from types import SimpleNamespace

    from peopleos.kernel.clock import Clock
    from peopleos.kernel.db import DbContext
    from peopleos.kernel.models.agent_runner import GatewayAgentRunner
    from peopleos.kernel.models.config import load_models_config
    from peopleos.kernel.models.gateway import build_gateway
    from peopleos.kernel.pdp.governance import Governance

    fake_cls = _routing_fake_class()
    cfg = load_models_config().model_copy(deep=True)
    fakes = {
        name: fake_cls(name, p, installed=["qwen2.5:1.5b"] if name == "ollama" else None)
        for name, p in cfg.providers.items()
    }
    gw = build_gateway(
        settings,
        Governance.load(),
        providers=fakes,
        envelope=envelope,
        config=cfg,
        hardware_profile="ram_4gb",
    )
    saved = (kernel.engine.agent_runner, kernel.engine.clock, kernel.tasks.clock)
    clock = Clock(scale=1)
    kernel.engine.agent_runner = GatewayAgentRunner(gw)
    kernel.engine.clock = clock
    kernel.tasks.clock = clock
    mocks_client.post("/_reset")
    yield SimpleNamespace(gw=gw, fakes=fakes, clock=clock)
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        conn.execute(
            """update step_run set state = 'skipped', ended_at = now()
                where state in ('queued','waiting','human','claimed','paused')
                  and run_id in (select run_id from workflow_run
                                  where workflow_id not like 'demo.%%' and state in ('running','waiting','paused'))"""
        )
        conn.execute(
            "update workflow_run set state = 'cancelled', ended_at = now() where workflow_id not like 'demo.%%' and state in ('running','waiting','paused')"
        )
    kernel.engine.agent_runner, kernel.engine.clock, kernel.tasks.clock = saved
