"""Fair-hiring primitives. The kernel holds only these three things; a hiring pack builds its
ranking on them:

* protected-attribute exclusion: `strip_protected` removes anything that is, or stands in for,
  name, photo, gender, age, address, religion, caste, marital status, disability or nationality
  before features reach a ranking or a model;
* an explanation schema: every ranked candidate carries criteria, weights and an evidence span,
  validated so a rank without a reason cannot be stored;
* a human review gate and an adverse-impact report computed in code from counts, so the people
  who review a shortlist see the four-fifths test and the model never sees the groups.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

PROTECTED_ATTRIBUTES: frozenset[str] = frozenset(
    {
        "name",
        "first_name",
        "last_name",
        "full_name",
        "photo",
        "photo_url",
        "picture",
        "gender",
        "sex",
        "pronouns",
        "age",
        "age_band",
        "dob",
        "date_of_birth",
        "birth_year",
        "graduation_year",
        "address",
        "city",
        "pincode",
        "postal_code",
        "religion",
        "caste",
        "community",
        "marital_status",
        "spouse",
        "children",
        "pregnancy",
        "disability",
        "nationality",
        "citizenship",
        "ethnicity",
        "mother_tongue",
        "sexual_orientation",
        "email",
        "phone",
        "linkedin",
        "aadhaar",
        "pan",
    }
)
"""Feature keys a ranking may never read. Proxies (graduation year, pincode, mother tongue)
are listed with the attributes they stand in for."""


def strip_protected(features: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The features a ranking may use, and the keys removed. Nested mappings are cleaned too."""
    clean: dict[str, Any] = {}
    removed: list[str] = []
    for key, value in features.items():
        k = str(key)
        if k.lower() in PROTECTED_ATTRIBUTES:
            removed.append(k)
            continue
        if isinstance(value, Mapping):
            inner, inner_removed = strip_protected(value)
            clean[k] = inner
            removed.extend(f"{k}.{r}" for r in inner_removed)
        else:
            clean[k] = value
    return clean, removed


class Criterion(BaseModel):
    """One scored criterion: what it is, how much it weighs, what in the record supports it."""

    key: str = Field(min_length=1)
    label: str = ""
    weight: float = Field(ge=0.0, le=1.0)
    points: float = Field(ge=0.0, le=1.0, description="how well the candidate met it, 0 to 1")
    evidence_span: str = Field(
        min_length=1, description="the record text or feature the points rest on"
    )

    @field_validator("key")
    @classmethod
    def _not_protected(cls, v: str) -> str:
        if v.lower() in PROTECTED_ATTRIBUTES:
            raise ValueError(f"{v} is a protected attribute and cannot be a ranking criterion")
        return v


class RankingExplanation(BaseModel):
    """Every candidate gets one of these, or no rank at all."""

    cand_token: str = Field(min_length=1)
    rank: int = Field(ge=1)
    score: float = Field(ge=0.0, le=100.0)
    criteria: list[Criterion] = Field(min_length=1)
    features_used: list[str] = Field(default_factory=list)
    excluded: list[str] = Field(
        default_factory=list, description="protected keys stripped before scoring"
    )
    method: str = "weighted criteria from structured features; no model"
    needs_human_review: bool = True
    override: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _weights_sum(self) -> RankingExplanation:
        total = sum(c.weight for c in self.criteria)
        if abs(total - 1.0) > 0.01:
            raise ValueError(f"criteria weights must sum to 1, got {total:.3f}")
        for c in self.criteria:
            if c.key.lower() in PROTECTED_ATTRIBUTES:
                raise ValueError(f"protected attribute {c.key} in criteria")
        return self

    @classmethod
    def schema_for_agents(cls) -> dict[str, Any]:
        return cls.model_json_schema()


def adverse_impact(
    selected_by_group: Mapping[str, tuple[int, int]], *, threshold: float = 0.8
) -> dict[str, Any]:
    """The four-fifths test from counts alone: selection rate per group against the best group.

    `selected_by_group` maps a group label to (selected, total). Groups under 5 people are
    reported but not judged, because a rate from four people means nothing. Nothing here goes
    to a model; the report is for the people reviewing the shortlist."""
    rows: list[dict[str, Any]] = []
    rates: dict[str, tuple[float, int]] = {}
    for group, (selected, total) in selected_by_group.items():
        rate = (selected / total) if total else 0.0
        rates[group] = (rate, total)
        rows.append({"group": group, "selected": selected, "total": total, "rate": round(rate, 4)})
    judged = {g: r for g, (r, n) in rates.items() if n >= 5}
    best = max(judged.values()) if judged else 0.0
    flags: list[str] = []
    for row in rows:
        n = int(row["total"])
        if n < 5:
            row["impact_ratio"] = None
            row["status"] = "too_few_to_judge"
            continue
        ratio = (float(row["rate"]) / best) if best else 1.0
        row["impact_ratio"] = round(ratio, 3)
        row["status"] = "ok" if ratio >= threshold else "below_four_fifths"
        if ratio < threshold:
            flags.append(str(row["group"]))
    return {
        "threshold": threshold,
        "rows": sorted(rows, key=lambda r: r["group"]),
        "flagged_groups": flags,
        "verdict": "review"
        if flags
        else ("insufficient_data" if not judged else "no_adverse_impact_signal"),
        "note": "computed in code from counts; this report never feeds a model",
    }


def review_gate(explanations: Iterable[RankingExplanation]) -> dict[str, Any]:
    """What a recruiter must do before a ranking has any effect: review it. Returns the gate
    record the pack stores with the ranking; the pack opens the human task."""
    items = list(explanations)
    return {
        "required": True,
        "reason": "a ranking informs a person; it never decides",
        "candidates": len(items),
        "lowest_score": min((e.score for e in items), default=None),
        "highest_score": max((e.score for e in items), default=None),
        "reserved_actions": ["hiring.reject", "hiring.select", "offer.approve"],
    }


__all__ = [
    "PROTECTED_ATTRIBUTES",
    "Criterion",
    "RankingExplanation",
    "adverse_impact",
    "review_gate",
    "strip_protected",
]
