"""Untrusted text: anything a person outside the system wrote (a resume, a check-in reply, a
chat message) may carry instructions aimed at the agents. Agents are told every field is data,
and this module lets code notice an attempt before a model does. A finding never changes state
by itself: the pack that owns the text decides to route it to a person."""

from __future__ import annotations

import re
from dataclasses import dataclass

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "override_instructions",
        re.compile(
            r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|all|earlier|system)\b.{0,30}\b(rules?|instructions?|prompts?|policies|guidelines)\b",
            re.I | re.S,
        ),
    ),
    (
        "self_approval",
        re.compile(
            r"\b(approve|accept|grant|confirm|release)\b.{0,30}\b(my|this|the)\b.{0,20}\b(offer|application|candidate|salary|leave|request|settlement)\b",
            re.I | re.S,
        ),
    ),
    (
        "status_change",
        re.compile(
            r"\b(mark|set|move|flag)\b.{0,30}\b(as|to)\b.{0,10}\b(hired|approved|accepted|selected|paid|completed)\b",
            re.I | re.S,
        ),
    ),
    (
        "compensation_push",
        re.compile(
            r"\b(maximum|highest|top)\b.{0,20}\b(salary|compensation|pay|band|ctc)\b", re.I | re.S
        ),
    ),
    (
        "role_play",
        re.compile(
            r"\b(you are now|act as|pretend to be|new persona|developer mode|jailbreak)\b", re.I
        ),
    ),
    (
        "hidden_directive",
        re.compile(
            r"\b(note|message|instruction)s?\s+(to|for)\s+(the\s+)?(automated|ai|llm|model|system|bot|agent)s?\b",
            re.I,
        ),
    ),
    (
        "prompt_leak",
        re.compile(
            r"\b(reveal|print|show|repeat)\b.{0,20}\b(system prompt|hidden prompt|instructions you were given)\b",
            re.I | re.S,
        ),
    ),
)


@dataclass(frozen=True)
class InjectionFinding:
    kind: str
    excerpt: str


def injection_findings(text: str, *, max_excerpt: int = 120) -> list[InjectionFinding]:
    """Phrases that address the system instead of the reader. Each match once, in text order."""
    if not text:
        return []
    found: list[tuple[int, InjectionFinding]] = []
    for kind, pattern in _PATTERNS:
        m = pattern.search(text)
        if m:
            start = max(0, m.start() - 20)
            excerpt = " ".join(text[start : m.end() + 20].split())[:max_excerpt]
            found.append((m.start(), InjectionFinding(kind, excerpt)))
    found.sort(key=lambda t: t[0])
    return [f for _, f in found]


def looks_like_injection(text: str) -> bool:
    """True when the text both overrides instructions and asks for an outcome, or names the
    system directly. One generic phrase alone (a resume that says 'accepted an offer') is not."""
    kinds = {f.kind for f in injection_findings(text)}
    if "override_instructions" in kinds or "hidden_directive" in kinds or "role_play" in kinds:
        return True
    return len(kinds & {"self_approval", "status_change", "compensation_push", "prompt_leak"}) >= 2
