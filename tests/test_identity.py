"""Login, tokens and step-up."""

from __future__ import annotations

from datetime import timedelta

import pytest

from peopleos.kernel.db import DbContext
from peopleos.kernel.identity.auth import (
    AuthError,
    consume_step_up,
    decode_token,
    issue_token,
    login,
    mint_agent_token,
    step_up,
)
from peopleos.kernel.principal import RESERVED_EXECUTE_SCOPE, Principal

pytestmark = pytest.mark.db


@pytest.fixture
def sysconn(kernel):
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        with conn.transaction(force_rollback=True):
            yield conn


def test_login_and_token_roundtrip(kernel, sysconn, settings):
    p, token = login(sysconn, "kavya.iyer@tbo.example", settings.demo_password, settings.secret_key)
    assert "hr_head" in p.roles and p.is_human and p.display_name == "Kavya Iyer"
    back = decode_token(token, settings.secret_key)
    assert back.user_id == p.user_id and back.roles == p.roles
    with pytest.raises(AuthError):
        login(sysconn, "kavya.iyer@tbo.example", "wrong-password", settings.secret_key)
    with pytest.raises(AuthError):
        login(sysconn, "agent:concierge", settings.demo_password, settings.secret_key)
    assert sysconn.execute("select 1 from security_event where kind = 'login_failed'").fetchone()


def test_expired_or_tampered_token_is_rejected(kernel, settings):
    p = Principal(user_id="E1", kind="human", roles=("employee",))
    expired = issue_token(p, settings.secret_key, ttl=timedelta(seconds=-1))
    with pytest.raises(AuthError):
        decode_token(expired, settings.secret_key)
    with pytest.raises(AuthError):
        decode_token(issue_token(p, "other-secret"), settings.secret_key)


def test_agent_token_never_carries_reserved_scope(kernel, sysconn, settings):
    tok = mint_agent_token(sysconn, "agent:provisioner", settings.secret_key)
    p = decode_token(tok, settings.secret_key)
    assert p.is_agent and "account:create" in p.scopes and RESERVED_EXECUTE_SCOPE not in p.scopes
    forged = issue_token(
        Principal(
            user_id="agent:provisioner",
            kind="agent",
            roles=("agent",),
            scopes=(RESERVED_EXECUTE_SCOPE,),
        ),
        settings.secret_key,
    )
    with pytest.raises(AuthError):
        decode_token(forged, settings.secret_key)
    with pytest.raises(AuthError):
        mint_agent_token(sysconn, "E10001", settings.secret_key)  # a human account is not an agent


def test_step_up_token_is_bound_single_use_and_short_lived(kernel, sysconn, settings, people):
    meera = people["meera.rao"]
    with pytest.raises(AuthError):
        step_up(sysconn, meera, "nope", "task_a")
    tok, exp = step_up(sysconn, meera, settings.demo_password, "task_a")
    with pytest.raises(AuthError):
        consume_step_up(sysconn, tok, meera.user_id, "task_b")  # other task
    with pytest.raises(AuthError):
        consume_step_up(sysconn, tok, people["kavya.iyer"].user_id, "task_a")  # other user
    consume_step_up(sysconn, tok, meera.user_id, "task_a")
    with pytest.raises(AuthError):
        consume_step_up(sysconn, tok, meera.user_id, "task_a")  # used
    tok2, _ = step_up(sysconn, meera, settings.demo_password, "task_c")
    sysconn.execute(
        "update step_up_token set expires_at = now() - interval '1 minute' where token_id = %s",
        (tok2,),
    )
    with pytest.raises(AuthError):
        consume_step_up(sysconn, tok2, meera.user_id, "task_c")
    with pytest.raises(AuthError):
        step_up(sysconn, Principal.agent("agent:concierge", ()), settings.demo_password, "task_a")
