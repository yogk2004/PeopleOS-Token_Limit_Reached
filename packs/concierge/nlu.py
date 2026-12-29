"""Understanding a chat message without a model wherever possible.

Order (brief, section 11.1): exact commands and buttons; dates, counts and leave types parsed in
code; embedding nearest-intent over phrases the packs declare (local bge-small); a T1
classification only when that is still ambiguous. Nothing here writes or decides.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

from peopleos.kernel.db import DbContext
from peopleos.kernel.errors import ConfigError
from peopleos.kernel.registry.models import StepDef

log = logging.getLogger(__name__)

ACCEPT = 0.80  # nearest-intent score accepted outright
SURE_MARGIN = 0.04  # or this far ahead of the runner-up when above FLOOR
FLOOR = 0.72

MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
        start=1,
    )
}
WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
}  # fmt: skip
NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5,
}  # fmt: skip
MODEL_INTENTS = {
    "leave_request": "leave.request",
    "leave_balance": "leave.balance",
    "policy_question": "policy.question",
    "status": "status",
    "my_tasks": "tasks",
    "resign": "resign",
    "explain": "explain",
    "help": "help",
}


@dataclass
class Slots:
    leave_type: str | None = None
    from_date: date | None = None
    to_date: date | None = None
    days: int | None = None

    def merge(self, other: Slots) -> Slots:
        return Slots(
            leave_type=self.leave_type or other.leave_type,
            from_date=self.from_date or other.from_date,
            to_date=self.to_date or other.to_date,
            days=self.days or other.days,
        )


@dataclass
class IntentDef:
    name: str
    phrases: list[str]
    pack: str = ""
    handler: str = ""  # "file.py:function" inside that pack; empty = built-in handler
    description: str = ""


@dataclass
class Understanding:
    intent: str | None
    score: float
    source: str  # command | embedding | model | fallback
    slots: Slots = field(default_factory=Slots)
    args: dict[str, Any] = field(default_factory=dict)


# ---- 1. exact commands -------------------------------------------------------------------------
_DECIDE_RE = re.compile(
    r"(approve|reject)\s+(\S+)(?:[\s,:-]+(?:because|reason|as|since)?\s*(.*))?$", re.I | re.S
)


def parse_command(text: str) -> tuple[str, dict[str, Any]] | None:
    t = text.strip().rstrip(".!").lower()
    if t.startswith("confirm:"):
        return "confirm", {"token": text.strip().split(":", 1)[1].strip()}
    m = _DECIDE_RE.fullmatch(text.strip())
    if m and re.search(r"[0-9_-]", m.group(2)):
        return "decide", {
            "decision": "approved" if m.group(1).lower() == "approve" else "rejected",
            "task_id": m.group(2).rstrip(".,"),
            "reason": (m.group(3) or "").strip(),
        }
    if re.fullmatch(r"(help|\?|hi|hello|hey|start|menu|namaste)", t):
        return "help", {}
    if re.fullmatch(r"(yes|y|yeah|yep|ok|okay|confirm|submit|haan|ha|sure|go ahead|do it)", t):
        return "confirm", {}
    if re.fullmatch(r"(no|n|nope|cancel|not now|change|nahi|stop|never mind)", t):
        return "cancel", {}
    if re.fullmatch(r"(status|my requests|requests|track|updates?|where is it)", t):
        return "status", {}
    if re.fullmatch(r"(tasks|inbox|approvals|my approvals|pending approvals|to ?do)", t):
        return "tasks", {}
    if re.fullmatch(r"((my |leave )?balances?|leave balance|balance)", t):
        return "leave.balance", {}
    return None


def looks_like_question(text: str) -> bool:
    t = text.strip().lower()
    return t.endswith("?") or bool(
        re.match(r"^(what|how|when|where|who|which|can|could|is|are|do|does|am|should|will)\b", t)
    )


# ---- 2. slots in code --------------------------------------------------------------------------
def leave_type(text: str) -> str | None:
    t = text.lower()
    if re.search(r"\b(sick|ill|unwell|fever|doctor|medical|hospital|not well)\b", t):
        return "SL"
    if re.search(r"\b(earned|annual|vacation|privilege|pl|el)\b", t):
        return "EL"
    if re.search(r"\b(casual|cl)\b", t):
        return "CL"
    return None


def day_count(text: str) -> int | None:
    m = re.search(
        r"\b(\d{1,2}|a|an|one|two|three|four|five|six|seven|eight|nine|ten|ek|do|teen|char|paanch)\s+(?:working\s+)?(?:days?|din)\b",
        text.lower(),
    )
    if not m:
        return None
    tok = m.group(1)
    return int(tok) if tok.isdigit() else NUMBER_WORDS.get(tok)


def _year_fix(d: date, today: date) -> date:
    return d.replace(year=d.year + 1) if d < today - timedelta(days=30) else d


def parse_dates(text: str, today: date, calendar: Any) -> tuple[date, date] | None:
    """Explicit dates win; then tomorrow/today/weekday words; a day count extends the start."""
    t = text.lower()
    found: list[date] = []
    for m in re.finditer(r"\b(20\d\d)-(\d\d)-(\d\d)\b", t):
        try:
            found.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            continue
    for m in re.finditer(
        r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:,?\s+(20\d\d))?\b",
        t,
    ):
        found.extend(_mk(int(m.group(1)), MONTHS[m.group(2)], m.group(3), today))
    for m in re.finditer(
        r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(20\d\d))?",
        t,
    ):
        found.extend(_mk(int(m.group(2)), MONTHS[m.group(1)], m.group(3), today))
    if not found:
        if "day after tomorrow" in t or "parso" in t:
            found = [today + timedelta(days=2)]
        elif re.search(r"\b(tomorrow|tmrw|kal)\b", t):
            found = [today + timedelta(days=1)]
        elif re.search(r"\b(today|aaj)\b", t):
            found = [today]
        else:
            wd = re.search(
                r"\b(?:next|this|on|coming|from)?\s*(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)\b",
                t,
            )
            if wd:
                target = WEEKDAYS[wd.group(1)]
                delta = (target - today.weekday()) % 7 or 7
                found = [today + timedelta(days=delta)]
            elif "next week" in t:
                found = [today + timedelta(days=(7 - today.weekday()) % 7 or 7)]
    if not found:
        return None
    found = sorted(set(found))
    if len(found) >= 2:
        return found[0], found[-1]
    start = found[0]
    n = day_count(text)
    if n and n > 1:
        return start, calendar.add_working_days(start, n - 1)
    return start, start


def _mk(day: int, month: int, year: str | None, today: date) -> list[date]:
    try:
        d = date(int(year) if year else today.year, month, day)
    except ValueError:
        return []
    return [_year_fix(d, today) if not year else d]


def extract_slots(text: str, today: date, calendar: Any) -> Slots:
    dates = parse_dates(text, today, calendar)
    return Slots(
        leave_type=leave_type(text),
        from_date=dates[0] if dates else None,
        to_date=dates[1] if dates else None,
        days=day_count(text),
    )


# ---- 3. embedding nearest-intent ----------------------------------------------------------------
def load_intents(pack_dirs: dict[str, str]) -> list[IntentDef]:
    out: list[IntentDef] = []
    for pack, path in sorted(pack_dirs.items()):
        f = Path(path) / "intents.yaml"
        if not f.exists():
            continue
        data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        for item in data.get("intents") or []:
            out.append(
                IntentDef(
                    name=str(item["name"]),
                    phrases=[str(p) for p in item.get("phrases") or []],
                    pack=pack,
                    handler=str(item.get("handler") or ""),
                    description=str(item.get("description") or ""),
                )
            )
    return out


class IntentIndex:
    """Phrase vectors kept in memory; the first call loads the local embedding model."""

    def __init__(self, intents: list[IntentDef]) -> None:
        self.intents = intents
        self._labels = [(i.name, p) for i in intents for p in i.phrases]
        self._vectors: list[list[float]] | None = None

    def _embedder(self) -> Any:
        from peopleos.kernel.models.embeddings import default_embedder

        return default_embedder()

    def _ensure(self) -> list[list[float]]:
        if self._vectors is None:
            self._vectors = [_unit(v) for v in self._embedder().embed([p for _, p in self._labels])]
        return self._vectors

    def rank(self, text: str) -> list[tuple[str, float]]:
        if not self._labels:
            return []
        vectors = self._ensure()
        q = _unit(self._embedder().embed([text])[0])
        best: dict[str, float] = {}
        for (name, _), v in zip(self._labels, vectors, strict=True):
            s = sum(a * b for a, b in zip(q, v, strict=True))
            if s > best.get(name, -1.0):
                best[name] = s
        return sorted(best.items(), key=lambda kv: kv[1], reverse=True)


def _unit(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


_BALANCE_WORDS = re.compile(r"\b(balance|balances|left|remaining|how many|how much|bachi|kitni)\b")


_EXPLAIN_RE = re.compile(
    r"^\s*(what(?:'s| is| has been) (?:happening|going on|the hold[- ]?up)|explain|"
    r"why (?:is|has|hasn't|has not|was) (?:it|my|this|that)|what happens next|"
    r"what does (?:this|that|my) (?:task|request) need)",
    re.I,
)


def refine(intent: str | None, text: str, slots: Slots) -> str | None:
    """Slots parsed in code beat a near tie between the two leave intents, and an opening such
    as "what is happening with", "explain" or "why is it waiting" always asks about the person's
    own request or task, whatever the embedding thought."""
    if intent in (None, "policy.question", "status", "help") and _EXPLAIN_RE.search(text):
        return "explain"
    has_when = slots.from_date is not None or slots.days is not None
    asks_balance = bool(_BALANCE_WORDS.search(text.lower()))
    if intent in (None, "leave.balance", "leave.request", "policy.question") and has_when:
        if not asks_balance and (slots.leave_type or intent in ("leave.balance", "leave.request")):
            return "leave.request"
    if intent == "leave.request" and asks_balance and not has_when:
        return "leave.balance"
    return intent


def decide_from_ranking(ranked: list[tuple[str, float]]) -> tuple[str | None, float]:
    if not ranked:
        return None, 0.0
    top, score = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
    if score >= ACCEPT or (score >= FLOOR and score - runner_up >= SURE_MARGIN):
        return top, score
    return None, score


# ---- 4. the model, last ------------------------------------------------------------------------
def classify_with_model(k: Any, principal: Any, masked: str, today: date) -> Understanding:
    """One T1 call through the engine's agent runner (so calibration, cost and the payload log
    apply). Any failure degrades to "not understood"; chat never breaks because a model did."""
    try:
        agent = k.registry.agent("concierge_intent")
    except ConfigError:
        return Understanding(None, 0.0, "model")
    step = StepDef(
        id="intent",
        type="agent",
        agent=agent.name,
        inputs={"utterance": "{{ inputs.utterance }}", "today": "{{ inputs.today }}"},
    )
    try:
        with k.db.tx(ctx=DbContext.system()) as conn:
            res = k.engine.agent_runner.run(
                conn,
                agent=agent,
                step=step,
                names={"inputs": {"utterance": masked, "today": today.isoformat()}, "subject": {}},
                principal=principal,
                run_id="",
                step_run_id=0,
            )
    except Exception as exc:  # noqa: BLE001 - the model layer must never break the chat
        log.warning("concierge intent model failed: %s", exc)
        return Understanding(None, 0.0, "model")
    out = res.output if isinstance(res.output, dict) else {}
    intent = MODEL_INTENTS.get(str(out.get("intent") or ""))
    if res.confidence < agent.confidence_threshold:
        return Understanding(None, float(res.confidence), "model")
    raw: dict[str, Any] = out["slots"] if isinstance(out.get("slots"), dict) else {}
    slots = Slots(
        leave_type=_lt(raw.get("leave_type")),
        from_date=_iso(raw.get("from_date")),
        to_date=_iso(raw.get("to_date")),
    )
    return Understanding(intent, float(res.confidence), "model", slots)


def _lt(v: Any) -> str | None:
    s = str(v or "").upper()
    return s if s in ("CL", "EL", "SL") else None


def _iso(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        return None
