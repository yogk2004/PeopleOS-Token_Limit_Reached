"""Plain-language answers about my own requests and tasks.

Code gathers the facts (from the same Inbox service the web uses, so the person sees only what
they are entitled to), a small model may phrase them, and every name, date and number in the
reply is checked against those facts; anything unsupported, or no reachable model, falls back to
a fixed template built from the same facts. Nothing here decides or writes."""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any

from peopleos.kernel.channels.base import Action, OutboundMessage
from peopleos.kernel.db import DbContext
from peopleos.kernel.inbox import InboxService, Item
from peopleos.kernel.models.egress import ADHOC_RUN_ID
from peopleos.kernel.pdp.pdp import PolicyRequest

log = logging.getLogger(__name__)

MAX_ITEMS = 3
PURPOSE = "chat.explain"
TASK_CLASS = "explain"
WORKFLOW_HINTS = (
    ("leave", "leave.v1"),
    ("resign", "exit.v1"),
    ("exit", "exit.v1"),
    ("notice", "exit.v1"),
    ("onboard", "onboarding.v1"),
    ("joining", "onboarding.v1"),
    ("complaint", "helpdesk.complaint.v1"),
    ("question", "helpdesk.v1"),
    ("helpdesk", "helpdesk.v1"),
)
SYSTEM_PROMPT = """You explain where an HR request stands to the person it belongs to.
Use only the facts given. Never add a name, a date, a number or a reason that is not in the
facts; if the facts do not say, say that you do not know. Two or three short sentences, plain
English, no markdown, no greeting. Placeholders such as EMP_a1b2c3 are names: copy them exactly.
Reply with JSON: {"answer": string}."""
ANSWER_SCHEMA = {
    "type": "object",
    "required": ["answer"],
    "properties": {"answer": {"type": "string"}},
}
# Capitalised words a sentence may start with or that are not names; anything else capitalised
# must come from the facts.
SAFE_WORDS = frozenset(
    """HR Inbox Nothing Nobody Your You The It This That If Then When Once Step I No Yes Open Head
    CEO IT Currently Right Now Next After Also Meanwhile Until Because There They He She We So As At
    In On For To And But Or Its Their Our My Me Please Note Still Already Yet Waiting Decision
    Decided Approved Declined Request Leave Resignation Onboarding Exit Complaint Task Manager Partner
    Business Reminder Update Nobody Everyone Someone""".split()
)
_NAME_RE = re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+\b")
_CAP_RE = re.compile(r"\b[A-Z][a-z]{1,}\b")
_DATE_RE = re.compile(r"\b\d{1,2} [A-Z][a-z]{2} \d{4}\b|\b\d{4}-\d{2}-\d{2}\b")
_NUM_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")
_TOKEN_RE = re.compile(r"\b(?:EMP|MAIL|ID)_[0-9a-f]{6}\b")


def _when(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).strftime("%d %b %Y")
    except ValueError:
        return iso


def pick(items: list[Item], text: str) -> list[Item]:
    """The items the question is about: a named workflow wins, then live before finished, then
    the most recent; at most MAX_ITEMS."""
    lowered = text.lower()
    wanted = [wf for word, wf in WORKFLOW_HINTS if word in lowered]
    chosen = [i for i in items if i.kind != "notification"]
    if "task" in lowered or "approve" in lowered or "decide" in lowered:
        tasks = [i for i in chosen if i.kind == "task"]
        chosen = tasks or chosen
    if wanted:
        by_wf = [i for i in chosen if i.workflow_id in wanted]
        chosen = by_wf or chosen
    chosen.sort(key=lambda i: (not i.live, -i.changed_at.timestamp()))
    return chosen[:MAX_ITEMS]


def facts_for(item: Item, detail: dict[str, Any]) -> dict[str, Any]:
    """Only what the viewer may know, in plain words, no step ids."""
    w = detail.get("waiting") or {}
    facts: dict[str, Any] = {
        "what": item.title,
        "kind": "task waiting for your decision" if item.needs_my_decision else item.kind,
        "state": "in progress" if item.live else item.state,
        "started": _when(item.created_at.isoformat()),
        "inbox_key": item.key,
    }
    if item.confidential:
        facts["waiting_on"] = w.get("text") or "the responsible officer (confidential route)"
        facts["note"] = "routed confidentially; the handler is not named"
        return facts
    if item.live:
        facts["waiting_on"] = w.get("text") or item.waiting_on or "the system"
        if w.get("position") and (w.get("total") or 0) > 1:
            facts["step"] = f"Step {w['position']} of {w['total']}"
        if w.get("next_text"):
            facts["next"] = w["next_text"]
        if w.get("timeout_text"):
            facts["timeout"] = w["timeout_text"]
        if w.get("due"):
            facts["due"] = _when(w["due"])
    else:
        facts["waiting_on"] = "nobody"
        task = detail.get("task") or {}
        if task.get("decision"):
            facts["decision"] = task["decision"]
        run = (detail.get("run") or {}).get("run") or {}
        if run.get("ended_at"):
            facts["ended"] = _when(run["ended_at"])
    if item.messages:
        last = item.messages[-1]
        facts["latest_update"] = f"{last['title']}: {last['body']}"[:240]
    return facts


def template(facts: dict[str, Any]) -> str:
    what = facts.get("what", "your request")
    if facts.get("note"):
        return (
            f"Your {what} was routed confidentially to the responsible officer. The handler is "
            "not named here, by design, and no automated system read it. You will hear from a "
            "person directly."
        )
    if facts.get("waiting_on") == "nobody":
        bits = [f"Your {what} is finished"]
        if facts.get("decision"):
            bits[0] += f": {facts['decision']}"
        if facts.get("ended"):
            bits[0] += f" (on {facts['ended']})"
        bits[0] += "."
        if facts.get("latest_update"):
            bits.append(f"Latest update: {facts['latest_update']}")
        return " ".join(bits)
    if facts.get("kind") == "task waiting for your decision":
        text = f"{what} is waiting for your decision."
    else:
        text = f"Your {what}, started {facts.get('started', '')}, is waiting on {facts.get('waiting_on')}."
    if facts.get("step"):
        text += f" {facts['step']}."
    if facts.get("next"):
        text += f" {facts['next']}"
    if facts.get("timeout"):
        text += f" {facts['timeout']}"
    return text.replace("  ", " ").strip()


def ungrounded(answer: str, facts: list[dict[str, Any]]) -> str:
    """Why an answer is not grounded in the facts, or an empty string when it is: every
    multi-word name, every capitalised word inside a sentence, every date and every number in
    the answer must appear in the facts. (The reason names the kind of slip, never the words.)"""
    if not answer:
        return "empty answer"
    if _TOKEN_RE.search(answer):
        return "a name token was not restored"
    blob = " ".join(str(v) for f in facts for v in f.values()).lower()
    for name in _NAME_RE.findall(answer):
        # a run of capitalised words is a name unless every word is ordinary ("Your Leave")
        words = name.split()
        if all(w in SAFE_WORDS for w in words):
            continue
        if name.lower() not in blob and any(w.lower() not in blob for w in words):
            return "a name not in the facts"
    for word in _CAP_RE.findall(answer):
        if word in SAFE_WORDS:
            continue
        if word.lower() not in blob:
            return "a capitalised word not in the facts"
    for d in _DATE_RE.findall(answer):
        if d.lower() not in blob:
            return f"a date not in the facts ({d})"
    for n in _NUM_RE.findall(answer):
        if n not in blob:
            return f"a number not in the facts ({n})"
    return ""


def grounded(answer: str, facts: list[dict[str, Any]]) -> bool:
    return not ungrounded(answer, facts)


def phrase(
    k: Any, conn: Any, p: Any, question: str, facts: list[dict[str, Any]]
) -> tuple[str | None, str]:
    """Ask a small model to phrase the facts; (answer, model label) or (None, reason)."""
    gateway = getattr(getattr(k.engine, "agent_runner", None), "gateway", None)
    if gateway is None:
        return None, "no model gateway"
    names = sorted(
        {
            m.group(0)
            for f in facts
            for v in f.values()
            if isinstance(v, str)
            for m in _NAME_RE.finditer(v)
        }
    )
    try:
        call = gateway.complete(
            conn,
            tier="T1",
            purpose=PURPOSE,
            system_prompt=SYSTEM_PROMPT,
            payload={"question": question, "facts": facts},
            run_id="",
            agent_id="concierge_explain",
            data_classes=("P0", "P1"),
            json_schema=ANSWER_SCHEMA,
            max_tokens=220,
            temperature=0.0,
            task_class=TASK_CLASS,
            subject_names=names,
        )
    except Exception as exc:  # noqa: BLE001 - the model layer must never break the chat
        log.info("explain: model unavailable, using the template: %s", exc)
        return None, "no model reachable"
    parsed = call.parsed if isinstance(call.parsed, dict) else {}
    answer = str(parsed.get("answer") or "").strip()
    answer = str(gateway.egress.vault.detokenise(conn, ADHOC_RUN_ID, answer))
    label = f"{call.model_key} ({call.tier})"
    why = ungrounded(answer, facts)
    if why:
        log.info("explain: model answer not grounded (%s); using the template", why)
        return None, f"{label}, answer not grounded"
    return answer, label


def explain(k: Any, p: Any, text: str, channel: str = "web") -> tuple[OutboundMessage, None]:
    with k.db.tx(ctx=p.to_db_context()) as conn:
        d = k.pdp.decide(
            conn,
            PolicyRequest(
                p,
                action="read:inbox",
                resource_type="inbox_item",
                subject_user_id=p.user_id,
                purpose="chat explain",
            ),
        )
    if not d.allowed:
        return OutboundMessage(f"Not allowed: {d.reason}", kind="error"), None
    svc = InboxService(registry=k.registry, resolver=k.tasks.resolver)
    with k.db.tx(ctx=DbContext.system()) as conn:
        items = pick(svc.all_items(conn, p), text)
        if not items:
            return (
                OutboundMessage(
                    "You have no requests or tasks for me to explain yet. Ask for leave, or say "
                    "“status” once something is in flight.",
                    kind="answer",
                ),
                None,
            )
        details = [svc.detail(conn, p, i.key) for i in items]
        facts = [facts_for(i, dd) for i, dd in zip(items, details, strict=True)]
        answer, label = phrase(k, conn, p, text, facts)
    if answer is None:
        answer = " ".join(template(f) for f in facts)
        source = f"template ({label})"
    else:
        source = f"phrased by {label}, checked against the facts"
    first = items[0]
    actions = [Action("inbox", "Open in Inbox", value="", url=f"/inbox/{first.key}")]
    if first.run_id and not first.confidential:
        actions.append(Action("run", "Open full run", value="", url=f"/runs/{first.run_id}"))
    fact_rows: list[tuple[str, str]] = []
    for f in facts:
        fact_rows.append((str(f.get("what"))[:60], f"waiting on {f.get('waiting_on')}"))
    return (
        OutboundMessage(
            answer,
            kind="answer",
            facts=fact_rows,
            actions=actions,
            footnote=f"Facts from the system of record · {source} · nothing decided here",
            link=f"/inbox/{first.key}",
        ),
        None,
    )
