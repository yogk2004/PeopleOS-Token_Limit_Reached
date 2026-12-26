"""Mock IT, Admin and Payroll APIs with fault injection.

Every create endpoint is idempotent on `Idempotency-Key` and on the business key, and every
resource has a GET by key so the kernel can ensure-before-act. Faults: a global rate
(`MOCK_FAULT_RATE`, default 0) picks a mode at random; the `X-Mock-Fault` header forces one:
`500` (fails before writing), `timeout` (sleeps 6 s then 504), `duplicate` (writes, then returns
500 so the caller believes it failed), `slow` (2 s delay, then succeeds). `/_faults`, `/_state` and
`/_reset` are test controls. Nothing here stores a real identifier: the kernel only sends tokens.
"""

from __future__ import annotations

import os
import random
import threading
import time
import uuid
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel

app = FastAPI(title="PeopleOS mock systems", version="0.2.0")

_lock = threading.Lock()
STATE: dict[str, dict[str, dict[str, Any]]] = {
    "it/accounts": {},
    "it/assets": {},
    "it/tickets": {},
    "admin/access-cards": {},
    "admin/seats": {},
    "payroll/employees": {},
    "payroll/fnf": {},
}
IDEMPOTENCY: dict[str, dict[str, Any]] = {}
CALLS: list[dict[str, Any]] = []
FAULTS: dict[str, Any] = {
    "rate": float(os.environ.get("MOCK_FAULT_RATE", "0") or 0),
    "modes": ["500", "timeout", "duplicate"],
}
_rng = random.Random(int(os.environ.get("MOCK_SEED", "7")))


class FaultConfig(BaseModel):
    rate: float = 0.0
    modes: list[str] = ["500", "timeout", "duplicate"]
    seed: int | None = None


def _pick_fault(forced: str | None) -> str | None:
    if forced:
        return forced
    if FAULTS["rate"] > 0 and _rng.random() < FAULTS["rate"]:
        return _rng.choice(FAULTS["modes"])
    return None


def _record(kind: str, resource: str, key: str, fault: str | None, idem: str | None) -> None:
    CALLS.append(
        {
            "kind": kind,
            "resource": resource,
            "key": key,
            "fault": fault,
            "idem": idem,
            "ts": time.time(),
        }
    )


def _create(
    resource: str, body: dict[str, Any], idem: str | None, forced: str | None, response: Response
) -> dict[str, Any]:
    key = str(body.get("key") or body.get("emp_id") or body.get("id") or uuid.uuid4().hex[:8])
    fault = _pick_fault(forced)
    with _lock:
        _record("create", resource, key, fault, idem)
        store = STATE[resource]
        if idem and idem in IDEMPOTENCY:
            response.status_code = 200
            return {**IDEMPOTENCY[idem], "idempotent_replay": True}
        if fault == "500":
            raise HTTPException(status_code=500, detail="mock: internal error before write")
        if fault == "timeout":
            pass  # handled outside the lock
        if key in store:
            response.status_code = 200
            return {**store[key], "already_exists": True}
        record = {
            **body,
            "key": key,
            "id": f"{resource.split('/')[-1][:3].upper()}-{uuid.uuid4().hex[:8]}",
            "status": "active",
            "created_at": time.time(),
        }
        store[key] = record
        if idem:
            IDEMPOTENCY[idem] = record
        if fault == "duplicate":
            raise HTTPException(
                status_code=500, detail="mock: write succeeded but the reply was lost"
            )
    if fault == "timeout":
        time.sleep(6)
        raise HTTPException(status_code=504, detail="mock: upstream timeout")
    if fault == "slow":
        time.sleep(2)
    response.status_code = 201
    return record


def _get(resource: str, key: str, forced: str | None) -> dict[str, Any]:
    fault = _pick_fault(forced)
    _record("get", resource, key, fault, None)
    if fault == "500":
        raise HTTPException(status_code=500, detail="mock: internal error")
    if fault == "timeout":
        time.sleep(6)
        raise HTTPException(status_code=504, detail="mock: upstream timeout")
    rec = STATE[resource].get(key)
    if rec is None:
        raise HTTPException(status_code=404, detail="not found")
    return rec


# ---- generic resource routes ------------------------------------------------------------------
@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "faults": FAULTS}


def _route(resource: str) -> None:
    @app.post(f"/{resource}", name=f"create_{resource}")
    async def create(
        request: Request,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        x_mock_fault: str | None = Header(default=None, alias="X-Mock-Fault"),
    ) -> dict[str, Any]:
        body = await request.json()
        return _create(resource, body, idempotency_key, x_mock_fault, response)

    @app.get(f"/{resource}/{{key}}", name=f"get_{resource}")
    def get(
        key: str, x_mock_fault: str | None = Header(default=None, alias="X-Mock-Fault")
    ) -> dict[str, Any]:
        return _get(resource, key, x_mock_fault)

    @app.get(f"/{resource}", name=f"list_{resource}")
    def list_all() -> list[dict[str, Any]]:
        return list(STATE[resource].values())


for _res in list(STATE):
    _route(_res)


# ---- actions with business meaning -------------------------------------------------------------
@app.post("/it/accounts/{key}/deactivate")
def deactivate_account(
    key: str,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    x_mock_fault: str | None = Header(default=None, alias="X-Mock-Fault"),
) -> dict[str, Any]:
    fault = _pick_fault(x_mock_fault)
    _record("deactivate", "it/accounts", key, fault, idempotency_key)
    if fault in ("500", "duplicate"):
        if fault == "duplicate" and key in STATE["it/accounts"]:
            STATE["it/accounts"][key]["status"] = "disabled"
        raise HTTPException(status_code=500, detail="mock: internal error")
    rec = STATE["it/accounts"].get(key)
    if rec is None:
        raise HTTPException(status_code=404, detail="no such account")
    rec["status"] = "disabled"
    rec["disabled_at"] = time.time()
    return rec


@app.post("/admin/access-cards/{key}/deactivate")
def deactivate_card(
    key: str, x_mock_fault: str | None = Header(default=None, alias="X-Mock-Fault")
) -> dict[str, Any]:
    fault = _pick_fault(x_mock_fault)
    _record("deactivate", "admin/access-cards", key, fault, None)
    if fault == "500":
        raise HTTPException(status_code=500, detail="mock: internal error")
    rec = STATE["admin/access-cards"].get(key)
    if rec is None:
        raise HTTPException(status_code=404, detail="no such card")
    rec["status"] = "disabled"
    return rec


@app.post("/payroll/fnf/{key}/release")
def release_fnf(
    key: str,
    x_approved_by: str | None = Header(default=None, alias="X-Approved-By"),
    x_approval_id: str | None = Header(default=None, alias="X-Approval-Id"),
    x_mock_fault: str | None = Header(default=None, alias="X-Mock-Fault"),
) -> dict[str, Any]:
    """Payroll refuses to release a settlement without a recorded human approval reference."""
    fault = _pick_fault(x_mock_fault)
    _record("release", "payroll/fnf", key, fault, None)
    if not x_approved_by or not x_approval_id:
        raise HTTPException(
            status_code=403, detail="release needs X-Approved-By and X-Approval-Id (human sign-off)"
        )
    if fault == "500":
        raise HTTPException(status_code=500, detail="mock: payroll engine error")
    rec = STATE["payroll/fnf"].get(key)
    if rec is None:
        raise HTTPException(status_code=404, detail="no such settlement")
    if rec.get("status") == "released":
        return {**rec, "already_released": True}
    rec.update(
        {
            "status": "released",
            "released_by": x_approved_by,
            "approval_id": x_approval_id,
            "released_at": time.time(),
        }
    )
    return rec


# ---- test controls ---------------------------------------------------------------------------
@app.get("/_faults")
def get_faults() -> dict[str, Any]:
    return FAULTS


@app.post("/_faults")
def set_faults(cfg: FaultConfig) -> dict[str, Any]:
    global _rng
    FAULTS["rate"] = max(0.0, min(1.0, cfg.rate))
    FAULTS["modes"] = cfg.modes
    if cfg.seed is not None:
        _rng = random.Random(cfg.seed)
    return FAULTS


@app.get("/_state")
def get_state() -> dict[str, Any]:
    return {
        "counts": {k: len(v) for k, v in STATE.items()},
        "calls": len(CALLS),
        "idempotency_keys": len(IDEMPOTENCY),
    }


@app.get("/_calls")
def get_calls(limit: int = 200) -> list[dict[str, Any]]:
    return CALLS[-limit:]


@app.post("/_reset")
def reset() -> dict[str, Any]:
    with _lock:
        for v in STATE.values():
            v.clear()
        IDEMPOTENCY.clear()
        CALLS.clear()
        FAULTS["rate"] = 0.0
    return {"ok": True}


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    uvicorn.run(
        app,
        host=os.environ.get("MOCKS_HOST", "127.0.0.1"),
        port=int(os.environ.get("MOCKS_PORT", "8100")),
    )
