"""The access matrix as the product shows it: lifecycle states, roles x data classes x actions,
field classes, reveal rules and the reserved registry. Read-only; the files are the source."""

from __future__ import annotations

from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException

from peopleos.api.deps import human, kernel, tx
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["governance"])

LIFECYCLE_ORDER = (
    "candidate",
    "offered",
    "preboarding",
    "active",
    "on_notice",
    "exited",
    "archived",
)


def _flat_entry(e: dict[str, Any]) -> dict[str, Any]:
    """The registry nests the approver (chain, mode, by_policy_owner); the page reads them flat."""
    approver = e.get("approver") or {}
    return {
        **e,
        "chain": list(approver.get("chain") or []),
        "mode": approver.get("mode") or "sequential",
        "by_policy_owner": bool(approver.get("by_policy_owner")),
        "evidence_required": list(e.get("evidence_required") or []),
        "actions": list(e.get("actions") or []),
    }


@router.get("/governance")
def get_governance(
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    d = k.pdp.decide(
        conn,
        PolicyRequest(p, action="read:governance", resource_type="governance", purpose="matrix"),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)
    raw = k.governance.raw
    counts: dict[str, int] = {}
    if k.governance.union(p.roles).scopes.get("all"):
        for r in conn.execute(
            "select status, count(*) as n from employment where valid_to is null group by status"
        ).fetchall():
            counts[r["status"]] = int(r["n"])
    visibility = raw.get("lifecycle_visibility", {})
    described = {s["state"]: s for s in raw.get("lifecycle", [])}
    lifecycle = []
    for state in LIFECYCLE_ORDER:
        vis = visibility.get(state, {})
        desc = described.get(state, {})
        lifecycle.append(
            {
                "state": state,
                "title": desc.get("title", state.replace("_", " ").title()),
                "what_happens": desc.get("what_happens", ""),
                "agents_do": desc.get("agents_do", ""),
                "humans_decide": desc.get("humans_decide", ""),
                "packs": desc.get("packs", []),
                "visible_to": vis.get("visible_to", []),
                "fields_hidden": vis.get("fields_hidden", []),
                "note": vis.get("note") or vis.get("self") or "",
                "count": counts.get(state),
            }
        )
    roles = {}
    for name, spec in (raw.get("roles") or {}).items():
        eff = k.governance.role(name)
        roles[name] = {
            "description": spec.get("description", ""),
            "inherits": spec.get("inherits", []),
            "scopes": {s: v for s, v in eff.scopes.items() if v},
            "actions": sorted(eff.actions),
            "never": sorted(eff.never),
            "data": spec.get("data")
            or spec.get("data_all")
            or spec.get("data_reports")
            or spec.get("data_tasks")
            or spec.get("data_candidates")
            or spec.get("data_complaints")
            or {},
        }
    you = k.governance.union(p.roles)
    return {
        "data_classes": raw.get("data_classes", {}),
        "fields": raw.get("fields", {}),
        "roles": roles,
        "reveal_rules": raw.get("reveal_rules", {}),
        "bulk_read": raw.get("bulk_read", {}),
        "lifecycle": lifecycle,
        "reserved": {
            "version": k.reserved.version,
            "entries": [_flat_entry(e.as_dict()) for e in k.reserved.entries],
        },
        "you": {
            "roles": list(p.roles),
            "scopes": {s: v for s, v in you.scopes.items() if v},
            "actions": sorted(you.actions),
            "never": sorted(you.never),
        },
        "policy_versions": [f"reserved_registry:v{k.reserved.version}", "governance:v1"],
    }
