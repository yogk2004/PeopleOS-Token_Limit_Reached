"""Regex recognisers + Verhoeff checksum for Aadhaar.

Order matters: longer or more specific patterns run first so that, for example, an Aadhaar
number is labelled AADHAAR and not caught later as a generic digit run.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# ---- Verhoeff (Aadhaar check digit) -------------------------------------------------------
_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
    [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8],
    [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2],
    [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
    [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
    [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0],
    [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5],
    [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_check_digit(number: str) -> str:
    c = 0
    for i, ch in enumerate(reversed(number)):
        c = _D[c][_P[(i + 1) % 8][int(ch)]]
    return str(_INV[c])


def verhoeff_valid(number: str) -> bool:
    digits = re.sub(r"\D", "", number)
    if len(digits) != 12:
        return False
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


# ---- patterns ------------------------------------------------------------------------------
PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("PAN", re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")),
    ("IFSC", re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")),
    ("AADHAAR", re.compile(r"\b[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}\b")),
    # Indian mobiles are often written as two groups of five ("98765 43210"); allow one separator.
    ("PHONE_IN", re.compile(r"(?<!\d)(?:\+91[ -]?|0)?[6-9]\d{4}[ -]?\d{5}(?!\d)")),
    ("AMOUNT_INR", re.compile(r"(?:₹|Rs\.?|INR)\s?\d[\d,]*(?:\.\d+)?")),
    # Any long digit run (UAN, bank account, card, anything we did not foresee).
    ("LONG_DIGITS", re.compile(r"(?<!\d)\d{8,18}(?!\d)")),
]


@dataclass(frozen=True)
class Match:
    kind: str
    start: int
    end: int
    text: str


def find_pii(text: str) -> list[Match]:
    found: list[Match] = []
    taken: list[tuple[int, int]] = []
    for kind, rx in PATTERNS:
        for m in rx.finditer(text):
            span = (m.start(), m.end())
            if any(a < span[1] and span[0] < b for a, b in taken):
                continue
            taken.append(span)
            found.append(Match(kind, m.start(), m.end(), m.group(0)))
    return sorted(found, key=lambda x: x.start)


def mask_text(text: str, placeholder: str = "[{kind}]") -> tuple[str, list[Match]]:
    """Replace every recognised identifier with a placeholder such as [AADHAAR]."""
    matches = find_pii(text)
    out: list[str] = []
    pos = 0
    for m in matches:
        out.append(text[pos : m.start])
        out.append(placeholder.format(kind=m.kind))
        pos = m.end
    out.append(text[pos:])
    return "".join(out), matches


def last4(value: str | None) -> str:
    """The last four characters of an identifier, for masked display. Never sent to a model."""
    if not value:
        return ""
    digits = re.sub(r"\s|-", "", value)
    return digits[-4:]
