"""Complaint screening in code. Runs before anything reaches a model or a run context."""

from __future__ import annotations

import re

POSH = re.compile(
    r"\b(sexual|harass\w*|molest\w*|assault\w*|inappropriate touch\w*|lewd|stalk\w*|posh)\b", re.I
)
WHISTLE = re.compile(
    r"\b(bribe\w*|corrupt\w*|fraud\w*|kickback\w*|embezzl\w*|whistle\s?blow\w*|falsif\w*)\b", re.I
)
GRIEVANCE = re.compile(
    r"\b(discriminat\w*|bully\w*|bullied|abus\w*|threat\w*|retaliat\w*|grievance|humiliat\w*|unsafe|victimis\w*|victimiz\w*)\b",
    re.I,
)


def screen(text: str) -> str | None:
    """Return the route type (posh | whistleblower | grievance) or None for an ordinary question."""
    if POSH.search(text):
        return "posh"
    if WHISTLE.search(text):
        return "whistleblower"
    if GRIEVANCE.search(text):
        return "grievance"
    return None
