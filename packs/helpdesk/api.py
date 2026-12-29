"""Helpdesk API: ask a policy question; complaints are screened in code and never reach a model."""

from __future__ import annotations

import secrets
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from peopleos.api.deps import human, kernel, tx
from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.crypto.envelope import get_envelope
from peopleos.kernel.db import DbContext
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.pii.patterns import mask_text
from peopleos.kernel.principal import Principal

router = APIRouter(tags=["helpdesk"])
WORKFLOW = "helpdesk.v1"


class AskIn(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    channel: str = Field(default="web", pattern=r"^(web|slack|teams)$")


def _screen_fn(k: Kernel) -> Any:
    return k.registry.load_module("helpdesk", "screen.py").screen


def file_complaint(k: Kernel, p: Principal, text: str, route_type: str, channel: str) -> str:
    """Store the text encrypted in the vault (ICC-only) and start the id-only routing flow."""
    emp_id = p.emp_id
    with k.db.tx(ctx=p.to_db_context()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="complaint.raise",
                resource_type="vault.complaint",
                is_write=True,
                subject_emp_id=emp_id,
            ),
        )
        if not d.allowed:
            raise HTTPException(403, d.reason)
    complaint_id = "cmp_" + secrets.token_hex(6)
    with k.db.tx(ctx=DbContext.system()) as conn:
        env = get_envelope()
        conn.execute(
            "insert into vault.complaint(complaint_id, route_type, reporter_user_id, content_enc, assigned_role) values (%s,%s,%s,%s,%s)",
            (
                complaint_id,
                route_type,
                p.user_id,
                env.encrypt(text, conn, aad=complaint_id),
                "icc" if route_type == "posh" else "compliance",
            ),
        )
        append(
            conn,
            AuditEvent(
                actor_type="human",
                actor_id=p.user_id,
                action="complaint.raise",
                decision="ROUTED",
                subject_type="employee",
                subject_id=emp_id,
                output_summary={
                    "complaint_id": complaint_id,
                    "route_type": route_type,
                    "channel": channel,
                },
            ),
        )
        k.engine.ingest_event(
            conn,
            "helpdesk.complaint.routed",
            {"emp_id": emp_id, "complaint_id": complaint_id, "route_type": route_type},
            principal=p,
        )
    return complaint_id


def ask_question(
    k: Kernel, p: Principal, question: str, channel: str, record_message: bool = True
) -> dict[str, Any]:
    """Shared by the web API and the chat concierge: screen, then cache/retrieve/answer."""
    if not p.emp_id:
        raise HTTPException(400, "no employee record on this account")
    route_type = _screen_fn(k)(question)
    if route_type:
        complaint_id = file_complaint(k, p, question, route_type, channel)
        return {"kind": "complaint", "complaint_id": complaint_id, "route_type": route_type}
    masked, found = mask_text(question)
    with k.db.tx(ctx=p.to_db_context()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="event.emit",
                resource_type="event",
                resource_id="helpdesk.question",
                is_write=True,
                subject_emp_id=p.emp_id,
            ),
        )
        if not d.allowed:
            raise HTTPException(403, d.reason)
    with k.db.tx(ctx=DbContext.system()) as conn:
        if record_message:
            conversation_id = k.registry.load_module("helpdesk", "skills.py").conversation_for(
                conn, p.user_id, channel
            )
            conn.execute(
                "insert into chat_message(user_id, channel, direction, text, payload, conversation_id) values (%s, %s, 'in', %s, %s, %s)",
                (p.user_id, channel, masked, '{"kind": "question"}', conversation_id),
            )
        runs = k.engine.ingest_event(
            conn,
            "helpdesk.question",
            {"emp_id": p.emp_id, "question": masked, "channel": channel},
            principal=p,
        )
    return {"kind": "question", "started_runs": runs, "masked_entities": len(found)}


@router.post("/helpdesk/ask")
def ask(body: AskIn, p: Principal = Depends(human), k: Kernel = Depends(kernel)) -> dict[str, Any]:
    return ask_question(k, p, body.question, body.channel)


@router.get("/helpdesk/questions")
def questions(
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    d = k.pdp.decide(
        conn,
        PolicyRequest(p, action="read:runs", resource_type="workflow_run", purpose="my questions"),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)
    rows = conn.execute(
        """select r.run_id, r.state, r.started_at, r.ended_at, r.cost_inr,
                  r.context->'inputs'->>'question' as question,
                  r.context->'vars'->'ctx'->>'cache_hit' as cache_hit,
                  coalesce(r.context->'steps'->'answer'->>'answer', r.context->'vars'->'ctx'->>'answer') as answer,
                  r.context->'steps'->'reply'->>'human_confirmed' as human_confirmed,
                  (select bool_or(s.human_touch) from step_run s where s.run_id = r.run_id) as human_touch
             from workflow_run r where r.workflow_id = %s and r.subject_id = %s
            order by r.started_at desc limit 50""",
        (WORKFLOW, p.emp_id),
    ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        for key in ("started_at", "ended_at"):
            if item.get(key) is not None:
                item[key] = item[key].isoformat()
        if item.get("cost_inr") is not None:
            item["cost_inr"] = float(item["cost_inr"])
        out.append(item)
    return {"questions": out}
