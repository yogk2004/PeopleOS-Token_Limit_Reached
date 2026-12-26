"""Login, bearer tokens, agent tokens and step-up authentication.

Humans log in with email + password (demo accounts share DEMO_PASSWORD; the hash is still per
account). Tokens are HS256 JWTs signed with SECRET_KEY. Agent tokens are minted by the kernel from
the agent's account scopes and can never carry `reserved:execute` (Layer 2). A reserved approval
needs a step-up token: the approver re-enters their password, gets a five-minute single-use token
bound to them and to the task.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import psycopg

from peopleos.kernel.errors import KernelError
from peopleos.kernel.identity.passwords import verify_password
from peopleos.kernel.principal import RESERVED_EXECUTE_SCOPE, Principal

TOKEN_TTL = timedelta(hours=8)
STEP_UP_TTL = timedelta(minutes=5)
ALGO = "HS256"


class AuthError(KernelError):
    pass


def load_principal(conn: psycopg.Connection[Any], user_id: str, channel: str = "web") -> Principal:
    row = conn.execute(
        """select u.user_id, u.kind, u.roles, u.scopes, u.emp_id, u.active,
                  p.first_name, p.last_name, e.org_unit_id
             from user_account u
             left join person p on p.person_id = u.person_id
             left join employment e on e.emp_id = u.emp_id and e.valid_to is null
            where u.user_id = %s""",
        (user_id,),
    ).fetchone()
    if row is None:
        raise AuthError("unknown account")
    if not row["active"]:
        raise AuthError("account is inactive")
    name = " ".join(x for x in (row["first_name"], row["last_name"]) if x) or row["user_id"]
    return Principal(
        user_id=row["user_id"],
        kind=row["kind"],
        roles=tuple(row["roles"] or ()),
        scopes=tuple(row["scopes"] or ()),
        emp_id=row["emp_id"] or "",
        org_unit=row["org_unit_id"] or "",
        display_name=name,
        channel=channel,
    )


def login(
    conn: psycopg.Connection[Any], email: str, password: str, secret: str, channel: str = "web"
) -> tuple[Principal, str]:
    row = conn.execute(
        "select user_id, kind, password_hash, active from user_account where lower(email) = lower(%s)",
        (email.strip(),),
    ).fetchone()
    if row is None or row["kind"] != "human" or not row["active"]:
        raise AuthError("invalid email or password")
    if not verify_password(password, row["password_hash"]):
        conn.execute(
            "insert into security_event(kind, severity, principal, details) values ('login_failed', 'low', %s, '{}')",
            (row["user_id"],),
        )
        raise AuthError("invalid email or password")
    principal = load_principal(conn, row["user_id"], channel=channel)
    conn.execute(
        "update user_account set last_login_at = now() where user_id = %s", (principal.user_id,)
    )
    return principal, issue_token(principal, secret)


def issue_token(principal: Principal, secret: str, ttl: timedelta = TOKEN_TTL) -> str:
    now = datetime.now(UTC)
    claims = principal.to_claims()
    claims.update(
        {"iat": int(now.timestamp()), "exp": int((now + ttl).timestamp()), "iss": "peopleos"}
    )
    return jwt.encode(claims, secret, algorithm=ALGO)


def decode_token(token: str, secret: str) -> Principal:
    try:
        claims = jwt.decode(token, secret, algorithms=[ALGO], issuer="peopleos")
    except jwt.PyJWTError as exc:
        raise AuthError(f"invalid token: {exc}") from exc
    principal = Principal.from_claims(claims)
    if principal.is_agent and RESERVED_EXECUTE_SCOPE in principal.scopes:
        # Layer 2: a token like this can only be forged; it is never honoured.
        raise AuthError("agent token carries a forbidden scope")
    return principal


def mint_agent_principal(
    conn: psycopg.Connection[Any], agent_id: str, acting_for: Principal | None = None
) -> Principal:
    """Agent principal from the agent's account. Scopes come from the database, never from input."""
    row = conn.execute(
        "select user_id, kind, scopes, active from user_account where user_id = %s", (agent_id,)
    ).fetchone()
    if row is None or row["kind"] != "agent":
        raise AuthError(f"{agent_id} is not an agent account")
    if not row["active"]:
        raise AuthError(f"{agent_id} is disabled")
    scopes = tuple(s for s in (row["scopes"] or ()) if s != RESERVED_EXECUTE_SCOPE)
    if RESERVED_EXECUTE_SCOPE in (row["scopes"] or ()):
        conn.execute(
            "insert into security_event(kind, severity, principal, details) values ('agent_scope_tampered', 'high', %s, '{}')",
            (agent_id,),
        )
    return Principal.agent(agent_id, scopes, acting_for)


def mint_agent_token(
    conn: psycopg.Connection[Any], agent_id: str, secret: str, acting_for: Principal | None = None
) -> str:
    return issue_token(
        mint_agent_principal(conn, agent_id, acting_for), secret, ttl=timedelta(minutes=30)
    )


# ---- step-up authentication ----------------------------------------------------------------
def step_up(
    conn: psycopg.Connection[Any], principal: Principal, password: str, task_id: str
) -> tuple[str, datetime]:
    if not principal.is_human:
        raise AuthError("only humans can step up")
    row = conn.execute(
        "select password_hash from user_account where user_id = %s and kind = 'human' and active",
        (principal.user_id,),
    ).fetchone()
    if row is None or not verify_password(password, row["password_hash"]):
        conn.execute(
            "insert into security_event(kind, severity, principal, details) values ('step_up_failed', 'medium', %s, %s)",
            (principal.user_id, json.dumps({"task_id": task_id})),
        )
        raise AuthError("re-authentication failed")
    token_id = "su_" + secrets.token_urlsafe(18)
    expires = datetime.now(UTC) + STEP_UP_TTL
    conn.execute(
        "insert into step_up_token(token_id, user_id, task_id, expires_at) values (%s,%s,%s,%s)",
        (token_id, principal.user_id, task_id, expires),
    )
    return token_id, expires


def consume_step_up(
    conn: psycopg.Connection[Any], token_id: str, user_id: str, task_id: str
) -> None:
    """Validate and burn a step-up token. Raises AuthError when it is missing, foreign, used or stale."""
    row = conn.execute(
        "select user_id, task_id, expires_at, used_at from step_up_token where token_id = %s for update",
        (token_id,),
    ).fetchone()
    if row is None or row["user_id"] != user_id or row["task_id"] != task_id:
        raise AuthError("step-up token does not match this approver and task")
    if row["used_at"] is not None:
        raise AuthError("step-up token already used")
    if row["expires_at"] < datetime.now(UTC):
        raise AuthError("step-up token expired")
    conn.execute("update step_up_token set used_at = now() where token_id = %s", (token_id,))
