"""Kill switch.

`controls` rows pause the whole platform, a pack, a workflow, an agent, a skill, a connector or a
channel. The engine reads them before every dispatch through a two-second cache. If the table
cannot be read, writes fail closed: the step is paused, never executed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import psycopg

from peopleos.kernel.errors import KillSwitchActive

CACHE_SECONDS = 2.0


@dataclass
class ControlState:
    paused: dict[tuple[str, str], str] = field(default_factory=dict)  # (type, id) -> reason
    read_at: float = 0.0
    read_ok: bool = False

    def reason_for(self, targets: list[tuple[str, str]]) -> str | None:
        if ("all", "*") in self.paused:
            return self.paused[("all", "*")] or "platform paused"
        for t in targets:
            if t in self.paused:
                return self.paused[t] or f"{t[0]} {t[1]} paused"
        return None


class KillSwitch:
    def __init__(self, cache_seconds: float = CACHE_SECONDS) -> None:
        self.cache_seconds = cache_seconds
        self._state = ControlState()

    def _load(self, conn: psycopg.Connection[Any]) -> ControlState:
        rows = conn.execute(
            "select target_type, target_id, reason from controls where paused"
        ).fetchall()
        return ControlState(
            paused={(r["target_type"], r["target_id"]): r["reason"] or "" for r in rows},
            read_at=time.monotonic(),
            read_ok=True,
        )

    def state(self, conn: psycopg.Connection[Any], force: bool = False) -> ControlState:
        if (
            force
            or not self._state.read_ok
            or time.monotonic() - self._state.read_at > self.cache_seconds
        ):
            try:
                self._state = self._load(conn)
            except Exception as exc:  # noqa: BLE001 - any read failure => unknown state
                self._state = ControlState(read_at=time.monotonic(), read_ok=False)
                self._state.paused[("unreadable", "*")] = (
                    f"controls unreadable: {type(exc).__name__}"
                )
        return self._state

    def check(
        self,
        conn: psycopg.Connection[Any],
        targets: list[tuple[str, str]],
        is_write: bool,
        force: bool = False,
    ) -> None:
        """Raise `KillSwitchActive` when the step must not run.

        Writes fail closed when the controls table cannot be read. Reads continue, because a read
        cannot damage the record and blocking them would hide the outage from the people trying to
        diagnose it.
        """
        st = self.state(conn, force=force)
        if not st.read_ok:
            if is_write:
                raise KillSwitchActive("controls unreadable; writes fail closed")
            return
        reason = st.reason_for(targets)
        if reason is not None:
            raise KillSwitchActive(reason)

    def invalidate(self) -> None:
        self._state = ControlState()


def set_control(
    conn: psycopg.Connection[Any],
    target_type: str,
    target_id: str,
    paused: bool,
    reason: str,
    set_by: str,
) -> None:
    conn.execute(
        """insert into controls(target_type, target_id, paused, reason, set_by, set_at)
           values (%s, %s, %s, %s, %s, now())
           on conflict (target_type, target_id) do update
             set paused = excluded.paused, reason = excluded.reason, set_by = excluded.set_by, set_at = now()""",
        (target_type, target_id, paused, reason, set_by),
    )


def list_controls(conn: psycopg.Connection[Any]) -> list[dict[str, Any]]:
    return conn.execute(
        "select target_type, target_id, paused, reason, set_by, set_at from controls order by target_type, target_id"
    ).fetchall()
