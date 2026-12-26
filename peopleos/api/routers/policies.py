"""Policy editor over HTTP: the rules as they run, a draft checked (schema, diff, golden tests,
shadow evaluation), versions moved by two distinct humans with a fresh sign-in, the keyword
reference, and a help chatbot grounded on docs/POLICY_AUTHORING.md that drafts and never
activates. Reads pass the policy decision point like every other read."""

from __future__ import annotations

from datetime import date
from typing import Any

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from peopleos.api.deps import human, kernel, tx
from peopleos.kernel import rag
from peopleos.kernel.bootstrap import Kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.errors import ConfigError, ModelUnavailable
from peopleos.kernel.identity.auth import AuthError, step_up
from peopleos.kernel.pdp.pdp import PolicyRequest
from peopleos.kernel.principal import Principal
from peopleos.kernel.rules.versions import (
    APPROVER_ROLES,
    PROPOSER_ROLES,
    PolicyError,
    PolicyVersions,
    check_draft,
    reference,
)
from peopleos.settings import REPO_ROOT

router = APIRouter(tags=["policies"])

READER_ROLES = ("hr_ops", "hr_head", "compliance", "finance_owner", "it_owner")
AUTHORING_DOC = REPO_ROOT / "docs" / "POLICY_AUTHORING.md"
HELP_SOURCES = ("POLICY_AUTHORING",)
HELP_SYSTEM = (
    "You are the PeopleOS policy-authoring helper. The user asks how to write or change a rule. "
    "Answer the `question` using ONLY the `passages` (sections of the authoring guide) and the rule "
    "schema they describe; `draft_excerpt` is the rule the user is editing. Be brief and concrete. "
    "Put the ids of the passages you used in `citations`. When asked to draft, put a YAML snippet "
    "that follows the schema in `suggested_yaml`; it is a draft for a person to paste and check, "
    "nothing more. You never see employee data and cannot save, propose, approve or activate a rule. "
    "If the passages do not cover the question, say so instead of guessing.\n"
    'Reply with JSON: {"answer": string, "citations": [string], "suggested_yaml": string}.'
)
HELP_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "string"}},
        "suggested_yaml": {"type": "string"},
    },
    "required": ["answer", "citations"],
}


class DraftIn(BaseModel):
    yaml: str = Field(min_length=1, max_length=60_000)


class ProposeIn(DraftIn):
    effective_from: date | None = None
    note: str = ""


class StepUpIn(BaseModel):
    password: str


class TokenIn(BaseModel):
    step_up_token: str | None = None


class RejectIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class HelpIn(BaseModel):
    question: str = Field(min_length=3, max_length=2_000)
    rule_id: str | None = None
    draft_yaml: str | None = Field(default=None, max_length=20_000)


def _svc(k: Kernel) -> PolicyVersions:
    return PolicyVersions(k.rules)


def _read_ok(k: Kernel, conn: psycopg.Connection[Any], p: Principal, purpose: str) -> None:
    if not p.has_role(*READER_ROLES):
        raise HTTPException(403, f"policy rules are read by {', '.join(READER_ROLES)}")
    d = k.pdp.decide(
        conn,
        PolicyRequest(p, action="read:policy", resource_type="policy_version", purpose=purpose),
    )
    if not d.allowed:
        raise HTTPException(403, d.reason)


def _you(p: Principal) -> dict[str, Any]:
    return {
        "user_id": p.user_id,
        "can_propose": p.has_role(*PROPOSER_ROLES),
        "can_approve": p.has_role(*APPROVER_ROLES),
    }


@router.get("/policies")
def list_rules(
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    _read_ok(k, conn, p, "policy list")
    return {"rules": _svc(k).rules(conn), "you": _you(p)}


@router.get("/policies/reference")
def keyword_reference(
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    _read_ok(k, conn, p, "keyword reference")
    return reference(k.rules.functions)


@router.get("/policies/versions")
def list_versions(
    rule_id: str | None = None,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> list[dict[str, Any]]:
    _read_ok(k, conn, p, "policy versions")
    return _svc(k).versions(conn, rule_id)


@router.get("/policies/versions/{version_id}")
def get_version(
    version_id: int,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    _read_ok(k, conn, p, "policy version")
    try:
        return _svc(k).get(conn, version_id)
    except PolicyError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.post("/policies/versions/{version_id}/step-up")
def version_step_up(
    version_id: int,
    body: StepUpIn,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    """A fresh sign-in bound to this version: approving and activating each burn one token."""
    if not p.has_role(*APPROVER_ROLES):
        raise HTTPException(403, f"only {' or '.join(APPROVER_ROLES)} approve rule versions")
    try:
        token, expires = step_up(conn, p, body.password, f"policy:{version_id}")
    except AuthError as exc:
        raise HTTPException(401, str(exc)) from exc
    return {"step_up_token": token, "expires_at": expires.isoformat()}


@router.post("/policies/versions/{version_id}/approve")
def approve_version(
    version_id: int,
    body: TokenIn,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    try:
        return _svc(k).approve(conn, p, version_id, body.step_up_token)
    except PolicyError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.post("/policies/versions/{version_id}/activate")
def activate_version(
    version_id: int,
    body: TokenIn,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    try:
        return _svc(k).activate(conn, p, version_id, body.step_up_token)
    except PolicyError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.post("/policies/versions/{version_id}/reject")
def reject_version(
    version_id: int,
    body: RejectIn,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    try:
        return _svc(k).reject(conn, p, version_id, body.reason)
    except PolicyError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@router.post("/policies/help")
def help_chat(
    body: HelpIn,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    """Grounded on the authoring guide, answered by the cheapest tier, drafts only. Retrieval
    and the model call run as the system: the payload log and the cost ledger are its tables,
    and nothing from the caller's records is read."""
    _read_ok(k, conn, p, "policy help")
    _ensure_help_index(k)
    answer = ""
    citations: list[str] = []
    suggested = ""
    model = "none"
    cost = 0.0
    note = ""
    with k.db.tx(ctx=DbContext.system()) as sconn:
        hits = rag.search(sconn, body.question, k=4, sources=list(HELP_SOURCES))
        passages = [
            {
                "id": f"{h['source']}#{h['section']}",
                "heading": h["heading"],
                "section": h["section"],
                "text": h["text"],
                "score": h["score"],
            }
            for h in hits
        ]
        payload: dict[str, Any] = {
            "question": body.question,
            "passages": [
                {"id": x["id"], "heading": x["heading"], "text": x["text"]} for x in passages
            ],
            "rule_id": body.rule_id,
            "draft_excerpt": (body.draft_yaml or "")[:1_500],
        }
        try:
            if k.gateway is None:
                raise ModelUnavailable("no model gateway is configured")
            call = k.gateway.complete(
                sconn,
                tier="T1",
                purpose="policy_help",
                system_prompt=HELP_SYSTEM,
                payload=payload,
                json_schema=HELP_SCHEMA,
                task_class="simple",
                agent_id="policy_helper",
                max_tokens=700,
            )
            parsed = call.parsed or {}
            model = call.model_key
            cost = call.cost_inr
            answer = str(parsed.get("answer") or "").strip()
            citations = [
                str(c)
                for c in (parsed.get("citations") or [])
                if str(c) in {x["id"] for x in passages}
            ]
            suggested = str(parsed.get("suggested_yaml") or "")
            if not answer:
                # a small model sometimes echoes the input instead of answering: say so and
                # let the matching sections carry the explanation
                note = f"{model} did not answer in the expected shape; the matching sections are shown instead"
                answer = _sections_answer(passages)
            if not citations:
                citations = [x["id"] for x in passages[:2]]
        except (ModelUnavailable, ConfigError) as exc:
            note = f"no model answered ({str(exc)[:120]}); the matching sections are shown instead"
            answer = "No model is available right now. " + _sections_answer(passages)
            citations = [x["id"] for x in passages]
    by_id = {x["id"]: x for x in passages}
    return {
        "answer": answer,
        "citations": [
            by_id.get(c, {"id": c, "heading": "", "section": "", "text": ""}) for c in citations
        ],
        "suggested_yaml": suggested,
        "drafts_only": True,
        "model": model,
        "tier": "T1",
        "cost_inr": cost,
        "note": note,
        "passages": passages,
    }


@router.get("/policies/{rule_id}")
def get_rule(
    rule_id: str,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    _read_ok(k, conn, p, f"policy {rule_id}")
    svc = _svc(k)
    rows = [r for r in svc.rules(conn) if r["rule_id"] == rule_id]
    if not rows:
        raise HTTPException(404, "no such rule")
    evaluations = conn.execute(
        "select count(*) as n, max(ts) as last from rule_evaluation where rule_id = %s", (rule_id,)
    ).fetchone()
    ov = k.rules.overrides.get(rule_id)
    return {
        **rows[0],
        "yaml": k.rules.current_yaml(rule_id),
        "versions": svc.versions(conn, rule_id),
        "evaluations": int(evaluations["n"]) if evaluations else 0,
        "last_evaluated": evaluations["last"].isoformat()
        if evaluations and evaluations["last"]
        else None,
        "override": (
            {
                "version_id": ov["version_id"],
                "semver": ov["semver"],
                "activated_at": ov["activated_at"].isoformat() if ov.get("activated_at") else None,
                "effective_from": ov["effective_from"].isoformat()
                if ov.get("effective_from")
                else None,
            }
            if ov
            else None
        ),
        "you": _you(p),
    }


@router.post("/policies/{rule_id}/check")
def check_rule_draft(
    rule_id: str,
    body: DraftIn,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    _read_ok(k, conn, p, f"check draft of {rule_id}")
    return check_draft(k.rules, conn, rule_id, body.yaml).as_dict()


@router.post("/policies/{rule_id}/versions")
def propose_rule_version(
    rule_id: str,
    body: ProposeIn,
    p: Principal = Depends(human),
    k: Kernel = Depends(kernel),
    conn: psycopg.Connection[Any] = Depends(tx),
) -> dict[str, Any]:
    try:
        return _svc(k).propose(
            conn, p, rule_id, body.yaml, effective_from=body.effective_from, note=body.note
        )
    except PolicyError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


def _ensure_help_index(k: Kernel) -> None:
    """Index the authoring guide on first use so the chatbot has something to cite."""
    with k.db.tx(ctx=DbContext.system()) as conn:
        row = conn.execute(
            "select count(*) as n from doc_chunk where source = any(%s)", (list(HELP_SOURCES),)
        ).fetchone()
        if row and int(row["n"]) > 0:
            return
        if AUTHORING_DOC.exists():
            rag.ingest(conn, files=[AUTHORING_DOC])


def _sections_answer(passages: list[dict[str, Any]]) -> str:
    if not passages:
        return "Nothing in the authoring guide matches the question."
    top = passages[0]
    excerpt = " ".join(str(top["text"]).split())[:420]
    return f'From the guide, section "{top["heading"] or top["section"]}": {excerpt}'
