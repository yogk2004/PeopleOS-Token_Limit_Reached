"""Who is acting.

A `Principal` is a human, an agent acting for a human (or for a system trigger), or the system
itself. Every kernel entry point takes one; the PDP decides from it and the database applies
row-level security from it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from peopleos.kernel.db import DbContext

RESERVED_EXECUTE_SCOPE = "reserved:execute"


@dataclass(frozen=True)
class Principal:
    user_id: str
    kind: str  # human | agent | system
    roles: tuple[str, ...] = ()
    scopes: tuple[str, ...] = ()
    emp_id: str = ""
    org_unit: str = ""
    display_name: str = ""
    acting_for: str = ""  # agent only: the human user_id it acts for ("" = system trigger)
    acting_for_roles: tuple[str, ...] = ()
    acting_for_emp_id: str = ""
    channel: str = "web"
    claims: dict[str, Any] = field(default_factory=dict)

    # ---- classification helpers ------------------------------------------------------
    @property
    def is_human(self) -> bool:
        return self.kind == "human"

    @property
    def is_agent(self) -> bool:
        return self.kind == "agent"

    @property
    def is_system(self) -> bool:
        return self.kind == "system"

    def has_role(self, *roles: str) -> bool:
        return any(r in self.roles for r in roles)

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes or "*" in self.scopes

    # ---- database context ------------------------------------------------------------
    def to_db_context(self) -> DbContext:
        """Row-level security context.

        An agent never exceeds the person it acts for: its database context *is* that person's
        context (roles, employee id), with `acting_for` recorded. An agent acting for nobody
        (system trigger) runs as the system role so the kernel can read what the step needs; the
        PDP has already decided the step is allowed.
        """
        if self.is_agent:
            if self.acting_for:
                return DbContext(
                    user_id=self.acting_for,
                    roles=tuple(self.acting_for_roles),
                    emp_id=self.acting_for_emp_id,
                    acting_for=self.user_id,
                )
            return DbContext(user_id=self.user_id, roles=("system",), acting_for=self.user_id)
        if self.is_system:
            return DbContext.system()
        return DbContext(
            user_id=self.user_id,
            roles=tuple(self.roles),
            emp_id=self.emp_id,
            org_unit=self.org_unit,
        )

    def to_claims(self) -> dict[str, Any]:
        return {
            "sub": self.user_id,
            "kind": self.kind,
            "roles": list(self.roles),
            "scopes": list(self.scopes),
            "emp_id": self.emp_id,
            "org_unit": self.org_unit,
            "name": self.display_name,
            "acting_for": self.acting_for,
            "acting_for_roles": list(self.acting_for_roles),
            "acting_for_emp_id": self.acting_for_emp_id,
            "channel": self.channel,
        }

    @classmethod
    def from_claims(cls, claims: dict[str, Any]) -> Principal:
        return cls(
            user_id=str(claims["sub"]),
            kind=str(claims.get("kind", "human")),
            roles=tuple(claims.get("roles", ())),
            scopes=tuple(claims.get("scopes", ())),
            emp_id=str(claims.get("emp_id", "") or ""),
            org_unit=str(claims.get("org_unit", "") or ""),
            display_name=str(claims.get("name", "") or ""),
            acting_for=str(claims.get("acting_for", "") or ""),
            acting_for_roles=tuple(claims.get("acting_for_roles", ())),
            acting_for_emp_id=str(claims.get("acting_for_emp_id", "") or ""),
            channel=str(claims.get("channel", "web") or "web"),
            claims=dict(claims),
        )

    @classmethod
    def system(cls, name: str = "system") -> Principal:
        return cls(user_id=name, kind="system", roles=("system",), scopes=("*",), display_name=name)

    @classmethod
    def agent(
        cls, agent_id: str, scopes: tuple[str, ...], acting_for: Principal | None = None
    ) -> Principal:
        """An agent principal. Refuses the reserved-execute scope by construction (Layer 2)."""
        if RESERVED_EXECUTE_SCOPE in scopes:
            raise ValueError(f"agent {agent_id} may never hold {RESERVED_EXECUTE_SCOPE}")
        if acting_for is None:
            return cls(user_id=agent_id, kind="agent", roles=("agent",), scopes=scopes)
        return cls(
            user_id=agent_id,
            kind="agent",
            roles=("agent",),
            scopes=scopes,
            acting_for=acting_for.user_id,
            acting_for_roles=acting_for.roles,
            acting_for_emp_id=acting_for.emp_id,
            channel=acting_for.channel,
        )
