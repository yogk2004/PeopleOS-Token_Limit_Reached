"""Hiring pack skills: intake (injection screen, protected-attribute strip, resume masking), a
deterministic ranking with an evidence span per criterion, logged recruiter overrides, the
execution step of the reserved rejection, and the adverse-impact report computed from counts.

Everything here is code; the only model in the pack is the optional feature extractor, and it
sees a masked resume only when the applicant tracking system sent no structured fields.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.engine.skills import SkillError
from peopleos.kernel.fairness import (
    PROTECTED_ATTRIBUTES,
    Criterion,
    RankingExplanation,
    adverse_impact,
    strip_protected,
)
from peopleos.kernel.notify import notify, preferred_channels
from peopleos.kernel.pii.patterns import mask_text
from peopleos.kernel.pii.untrusted import injection_findings, looks_like_injection

# Record columns that identify the person. They never enter a feature dict or a model payload;
# the explanation lists them under `excluded` so a reviewer sees what was kept out.
EXCLUDED_RECORD_FIELDS = ("first_name", "last_name", "email", "phone", "address", "dob", "city")
FINAL_STAGES = ("rejected", "withdrawn", "hired")

_DROP_LINE = re.compile(
    r"^[ \t]*(address|date of birth|dob|born|email|e-mail|phone|mobile|contact|gender|sex|age|"
    r"marital status|married|religion|caste|nationality|photo|photograph|linkedin|"
    r"father'?s name|mother'?s name|spouse|children)\b.*$",
    re.I | re.M,
)
# where a criterion's evidence usually sits in a resume; a requisition may add `evidence_pattern`
_EVIDENCE_PATTERNS: dict[str, list[str]] = {
    "years_experience": [r"\b\d+\+?\s+years? of experience\b.*", r"\b\d+\+?\s+years?\b.*"],
    "skills": [r"^skills?:.*$", r"^technical skills?:.*$"],
    "education_level": [r"^education:.*$", r"\b(diploma|bachelor|master|phd|b\.tech|m\.tech)\b.*"],
    "notice_days": [r"^notice period:.*$", r"\bnotice\b.*"],
    "domain_experience_years": [r"^travel-trade experience:.*$", r"\bdomain experience\b.*"],
    "willing_to_relocate": [r"\brelocat\w*\b.*"],
}


# ---- helpers ---------------------------------------------------------------------------------
def _criteria(raw: Any) -> list[dict[str, Any]]:
    items = raw if isinstance(raw, list) else json.loads(raw or "[]")
    out = [dict(c) for c in items if isinstance(c, dict) and c.get("key")]
    if not out:
        raise SkillError("the requisition has no scoring criteria")
    for c in out:
        if str(c["key"]).lower() in PROTECTED_ATTRIBUTES:
            raise SkillError(f"criterion {c['key']} is a protected attribute")
    return out


def mask_resume(text: str, names: list[str | None]) -> str:
    """The resume with identity lines removed, the candidate's name tokenised and every
    recognised identifier masked. This is the only form of the text a model may ever see."""
    masked = _DROP_LINE.sub("", text or "")
    for name in names:
        if name and len(name.strip()) >= 2:
            masked = re.sub(rf"\b{re.escape(name.strip())}\b", "[CANDIDATE]", masked, flags=re.I)
    masked, _ = mask_text(masked)
    masked = re.sub(r"(\[CANDIDATE\]\s*){2,}", "[CANDIDATE] ", masked)
    masked = re.sub(r"\n{3,}", "\n\n", masked)
    return masked.strip()


def _span(text: str, patterns: list[str]) -> str | None:
    for pat in patterns:
        m = re.search(pat, text, re.I | re.M)
        if m:
            snippet = " ".join(m.group(0).split())[:160]
            return f"chars {m.start()}-{m.end()}: {snippet}"
    return None


def _num(v: Any) -> float | None:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _points_range(v: float | None, c: dict[str, Any]) -> tuple[float, str]:
    lo = float(c.get("min", 0) or 0)
    ideal = float(c.get("ideal", lo) or lo)
    hi = float(c.get("max", ideal) or ideal)
    if v is None:
        return 0.0, "no value in the record"
    if v < lo:
        pts = 0.5 * (v / lo) if lo else 0.0
        return round(pts, 3), f"{v:g} is below the minimum {lo:g}"
    if v <= ideal:
        pts = 1.0 if ideal == lo else 0.5 + 0.5 * (v - lo) / (ideal - lo)
        return round(pts, 3), f"{v:g} against {lo:g}-{hi:g} (ideal {ideal:g})"
    if v <= hi:
        pts = 1.0 if hi == ideal else 1.0 - 0.3 * (v - ideal) / (hi - ideal)
        return round(pts, 3), f"{v:g} is above the ideal {ideal:g}, within {hi:g}"
    return 0.6, f"{v:g} is above the maximum {hi:g}"


def _points_overlap(v: Any, c: dict[str, Any]) -> tuple[float, str, dict[str, Any]]:
    have = {str(s).strip().lower() for s in (v or []) if str(s).strip()}
    required = [str(s).lower() for s in c.get("required", [])]
    nice = [str(s).lower() for s in c.get("nice", [])]
    matched = [s for s in required if s in have]
    missing = [s for s in required if s not in have]
    nice_hit = [s for s in nice if s in have]
    coverage = len(matched) / len(required) if required else 1.0
    nice_cov = len(nice_hit) / len(nice) if nice else 0.0
    pts = 0.8 * coverage + 0.2 * nice_cov if nice else coverage
    detail = {
        "matched_required": matched,
        "missing_required": missing,
        "matched_nice": nice_hit,
        "required_coverage": round(coverage, 3),
    }
    text = f"{len(matched)}/{len(required)} must-have skills ({', '.join(matched) or 'none'})"
    if missing:
        text += f"; missing {', '.join(missing)}"
    if nice:
        text += f"; {len(nice_hit)}/{len(nice)} nice-to-have"
    return round(pts, 3), text, detail


def _points_ordinal(v: Any, c: dict[str, Any]) -> tuple[float, str]:
    order = [str(o).lower() for o in c.get("order", [])]
    floor = str(c.get("min", order[0] if order else "")).lower()
    val = str(v or "").lower()
    if val not in order:
        return 0.0, "no value in the record" if not val else f"{val} is not on the scale"
    idx, floor_idx = order.index(val), (order.index(floor) if floor in order else 0)
    if idx < floor_idx:
        return 0.4, f"{val} is below the required {floor}"
    if idx == floor_idx:
        return 0.8, f"{val} meets the required {floor}"
    return 1.0, f"{val} is above the required {floor}"


def _points_lower_better(v: float | None, c: dict[str, Any]) -> tuple[float, str]:
    hi = float(c.get("max", 90) or 90)
    if v is None:
        return 0.0, "no value in the record"
    if v <= 0:
        return 1.0, "immediately available"
    if v >= hi:
        return 0.2, f"{v:g} is at or above the ceiling {hi:g}"
    return round(1.0 - 0.8 * v / hi, 3), f"{v:g} against a ceiling of {hi:g}"


def score_criterion(c: dict[str, Any], value: Any, masked_resume: str) -> dict[str, Any]:
    """Points 0..1 for one criterion, the reason, and the evidence span from the masked resume."""
    kind = str(c.get("type", "range"))
    detail: dict[str, Any] = {}
    if kind == "range":
        pts, why = _points_range(_num(value), c)
    elif kind == "overlap":
        pts, why, detail = _points_overlap(value, c)
    elif kind == "ordinal":
        pts, why = _points_ordinal(value, c)
    elif kind == "lower_better":
        pts, why = _points_lower_better(_num(value), c)
    elif kind == "boolean":
        pts, why = (1.0, "yes") if value is True else (0.0, "no or not stated")
    else:
        raise SkillError(f"criterion {c['key']}: unknown type {kind}")
    patterns = list(c.get("evidence_pattern") and [str(c["evidence_pattern"])] or [])
    patterns += _EVIDENCE_PATTERNS.get(str(c["key"]), [])
    patterns.append(rf"^{re.escape(str(c.get('label', c['key'])))}.*$")
    span = _span(masked_resume, patterns) or f"structured field {c['key']} = {value!r}"
    return {
        "key": str(c["key"]),
        "label": str(c.get("label") or c["key"]),
        "weight": float(c.get("weight", 0)),
        "points": max(0.0, min(1.0, float(pts))),
        "reason": why,
        "evidence_span": span,
        **detail,
    }


def _candidate(conn: Any, cand_id: str) -> dict[str, Any]:
    row = conn.execute(
        """select c.cand_id, c.req_id, c.first_name, c.last_name, c.email, c.name_token, c.stage,
                  c.resume_text, c.features, c.ranking, r.title, r.criteria,
                  r.hiring_manager_emp_id, r.recruiter_emp_id
             from candidate c join requisition r on r.req_id = c.req_id
            where c.cand_id = %s""",
        (cand_id,),
    ).fetchone()
    if row is None:
        raise SkillError(f"unknown candidate {cand_id}")
    return dict(row)


def _user_for_emp(conn: Any, emp_id: str | None) -> str | None:
    if not emp_id:
        return None
    row = conn.execute(
        "select user_id from user_account where emp_id = %s and kind = 'human' and active",
        (emp_id,),
    ).fetchone()
    return str(row["user_id"]) if row else None


def rerank(conn: Any, req_id: str) -> dict[str, int]:
    """Positions 1..n for every ranked, still-open application of a requisition: by score, with
    recruiter overrides pinned where they asked. Returns {cand_id: rank}."""
    rows = conn.execute(
        """select cand_id, ranking from candidate
            where req_id = %s and ranking is not null and stage not in ('rejected','withdrawn')
            order by cand_id""",
        (req_id,),
    ).fetchall()
    items = [(str(r["cand_id"]), dict(r["ranking"])) for r in rows]
    by_score = sorted(
        items, key=lambda it: (-float(it[1].get("score", 0)), str(it[1].get("cand_token", "")))
    )
    computed = {cid: i + 1 for i, (cid, _) in enumerate(by_score)}
    n = len(items)
    slots: dict[int, str] = {}
    pinned = [
        (cid, rk)
        for cid, rk in items
        if isinstance(rk.get("override"), dict) and rk["override"].get("rank")
    ]
    for cid, rk in sorted(pinned, key=lambda it: str(it[1]["override"].get("at", ""))):
        want = max(1, min(n, int(rk["override"]["rank"])))
        free = [i for i in range(1, n + 1) if i not in slots]
        after = [i for i in free if i >= want]
        slots[(after or free)[0]] = cid
    free = [i for i in range(1, n + 1) if i not in slots]
    for cid, _ in by_score:
        if cid in slots.values():
            continue
        slots[free.pop(0)] = cid
    final = {cid: pos for pos, cid in slots.items()}
    for cid, rk in items:
        new = {**rk, "rank": final[cid], "computed_rank": computed[cid]}
        conn.execute(
            "update candidate set ranking = %s, updated_at = now() where cand_id = %s",
            (Jsonb(new), cid),
        )
    return final


# ---- skills ----------------------------------------------------------------------------------
def intake(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    cand_id = str(p.get("cand_id") or ctx.subject.get("id") or "")
    row = _candidate(ctx.conn, cand_id)
    criteria = _criteria(row["criteria"])
    resume = str(row["resume_text"] or "")
    findings = injection_findings(resume)
    injection = looks_like_injection(resume)
    if injection:
        ctx.conn.execute(
            "insert into security_event(kind, severity, principal, run_id, details) values ('prompt_injection', 'high', %s, %s, %s)",
            (
                ctx.principal.user_id,
                ctx.run_id,
                json.dumps(
                    {
                        "subject_type": "candidate",
                        "cand_token": row["name_token"],
                        "findings": [f.kind for f in findings],
                        "excerpts": [f.excerpt for f in findings][:3],
                        "effect": "quarantined for the recruiter; no state change, no model call",
                    }
                ),
            ),
        )
        append(
            ctx.conn,
            AuditEvent(
                actor_type=ctx.principal.kind,
                actor_id=ctx.principal.user_id,
                action="hiring.injection_quarantined",
                decision="REQUIRE_HUMAN",
                run_id=ctx.run_id,
                step_run_id=ctx.step_run_id,
                subject_type="candidate",
                subject_id=cand_id,
                output_summary={"findings": [f.kind for f in findings]},
                security=True,
            ),
        )
    clean, removed = strip_protected(dict(row["features"] or {}))
    wanted = [str(c["key"]) for c in criteria]
    has_features = all(clean.get(k) not in (None, "", []) for k in wanted)
    masked = (
        ""
        if (has_features or injection)
        else mask_resume(resume, [row["first_name"], row["last_name"]])
    )
    return {
        "cand_id": cand_id,
        "req_id": row["req_id"],
        "requisition_id": row["req_id"],
        "cand_token": row["name_token"],
        "title": row["title"],
        "stage": row["stage"],
        "injection": injection,
        "findings": [{"kind": f.kind, "excerpt": f.excerpt} for f in findings],
        "has_features": has_features,
        "features": clean,
        "feature_keys": wanted,
        "removed": sorted(set(removed) | set(EXCLUDED_RECORD_FIELDS)),
        "resume_masked": masked,
    }


def rank(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    cand_id = str(p.get("cand_id") or ctx.subject.get("id") or "")
    raw = p.get("features") if isinstance(p.get("features"), dict) else {}
    clean, removed = strip_protected(raw)
    row = _candidate(ctx.conn, cand_id)
    if row["stage"] in FINAL_STAGES:
        raise SkillError(f"candidate {cand_id} is {row['stage']}; nothing to rank")
    criteria = _criteria(row["criteria"])
    masked = mask_resume(str(row["resume_text"] or ""), [row["first_name"], row["last_name"]])
    scored = [score_criterion(c, clean.get(str(c["key"])), masked) for c in criteria]
    score = round(sum(s["weight"] * s["points"] for s in scored) * 100, 1)
    overlap = next((s for s in scored if "required_coverage" in s), None)
    coverage = float(overlap["required_coverage"]) if overlap else 1.0
    missing = len(overlap["missing_required"]) if overlap else 0
    res = ctx.rules.evaluate(
        "hiring.shortlist",
        {"score": score, "required_coverage": coverage, "must_have_missing": missing},
        conn=ctx.conn,
        run_id=ctx.run_id,
        step_run_id=ctx.step_run_id,
    )
    decision = str(res.outputs.get("decision"))
    explanation = RankingExplanation(
        cand_token=str(row["name_token"]),
        rank=1,
        score=score,
        criteria=[
            Criterion(
                key=s["key"],
                label=s["label"],
                weight=s["weight"],
                points=s["points"],
                evidence_span=s["evidence_span"],
            )
            for s in scored
        ],
        features_used=sorted(k for k in clean if k in {str(c["key"]) for c in criteria}),
        excluded=sorted(set(removed) | set(EXCLUDED_RECORD_FIELDS)),
        method="weighted criteria from the requisition, scored in code from structured features",
        needs_human_review=True,
    )
    ranking = {
        **explanation.model_dump(),
        "criteria": scored,
        "decision": decision,
        "shortlist_rule": f"hiring.shortlist@{res.version}",
        "required_coverage": coverage,
        "must_have_missing": missing,
        "extracted_by_model": bool(p.get("extracted_by_model")),
        "ranked_at": ctx.clock.now().isoformat(),
        "run_id": ctx.run_id,
    }
    ctx.conn.execute(
        """update candidate set features = %s, ranking = %s, updated_at = now(),
                  stage = case when stage in ('applied','screened') then 'ranked' else stage end
            where cand_id = %s""",
        (Jsonb(clean), Jsonb(ranking), cand_id),
    )
    positions = rerank(ctx.conn, str(row["req_id"]))
    ranking["rank"] = positions[cand_id]
    append(
        ctx.conn,
        AuditEvent(
            actor_type=ctx.principal.kind,
            actor_id=ctx.principal.user_id,
            action="hiring.ranked",
            decision="INFO",
            run_id=ctx.run_id,
            step_run_id=ctx.step_run_id,
            subject_type="candidate",
            subject_id=cand_id,
            output_summary={
                "rank": ranking["rank"],
                "score": score,
                "decision": decision,
                "features_used": explanation.features_used,
                "excluded": explanation.excluded,
            },
            policy_versions=[ranking["shortlist_rule"]],
        ),
    )
    return {
        "cand_id": cand_id,
        "cand_token": row["name_token"],
        "rank": ranking["rank"],
        "score": score,
        "decision": decision,
        "criteria": [
            {k: s[k] for k in ("key", "label", "weight", "points", "reason", "evidence_span")}
            for s in scored
        ],
        "features_used": explanation.features_used,
        "excluded": explanation.excluded,
        "shortlist_rule": ranking["shortlist_rule"],
    }


def load(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    row = _candidate(ctx.conn, str(p.get("cand_id") or ctx.subject.get("id") or ""))
    return {
        "cand_id": row["cand_id"],
        "req_id": row["req_id"],
        "requisition_id": row["req_id"],
        "cand_token": row["name_token"],
        "title": row["title"],
        "stage": row["stage"],
        "ranking": row["ranking"] or {"note": "the application was not ranked"},
    }


def reject_apply(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    if not ctx.approval:
        raise SkillError("hiring.reject runs only after the named approvers decided")
    cand_id = str(p.get("cand_id") or ctx.subject.get("id") or "")
    row = _candidate(ctx.conn, cand_id)
    if row["stage"] in FINAL_STAGES:
        return {"stage": row["stage"], "changed": False}
    reason, _ = mask_text(str(p.get("reason") or ""))
    rejection = {
        "approved_by": ctx.approval.get("approved_by"),
        "task_id": ctx.approval.get("task_id"),
        "approval_id": ctx.approval.get("approval_id"),
        "decision_id": ctx.approval.get("decision_id"),
        "recruiter_reason": reason[:500],
        "at": ctx.clock.now().isoformat(),
        "run_id": ctx.run_id,
    }
    ranking = {**(row["ranking"] or {}), "rejection": rejection}
    ctx.conn.execute(
        "update candidate set stage = 'rejected', ranking = %s, updated_at = now() where cand_id = %s",
        (Jsonb(ranking), cand_id),
    )
    rerank(ctx.conn, str(row["req_id"]))
    append(
        ctx.conn,
        AuditEvent(
            actor_type=ctx.principal.kind,
            actor_id=ctx.principal.user_id,
            action="hiring.rejected",
            decision="APPROVED",
            run_id=ctx.run_id,
            step_run_id=ctx.step_run_id,
            subject_type="candidate",
            subject_id=cand_id,
            output_summary={k: v for k, v in rejection.items() if k != "recruiter_reason"},
        ),
    )
    notify_recruiter(
        ctx,
        {
            "cand_id": cand_id,
            "title": "Rejection recorded",
            "body": f"{row['name_token']} ({row['title']}) was rejected after the reserved decision.",
        },
    )
    return {"stage": "rejected", "changed": True, **rejection}


def notify_recruiter(ctx: Any, p: dict[str, Any]) -> dict[str, Any]:
    row = _candidate(ctx.conn, str(p.get("cand_id") or ctx.subject.get("id") or ""))
    user_id = _user_for_emp(ctx.conn, row["recruiter_emp_id"])
    if not user_id:
        return {"notified": []}
    notify(
        ctx.conn,
        user_id,
        str(p.get("title") or "Hiring"),
        str(p.get("body") or ""),
        link="/hiring",
        channels=preferred_channels(ctx.conn, user_id),
    )
    return {"notified": [user_id]}


# ---- used by the pack API (code, no run) ----------------------------------------------------
def override(conn: Any, cand_id: str, new_rank: int, reason: str, by: Any) -> dict[str, Any]:
    """A recruiter moves an application to a rank of their choosing. The reason is mandatory and
    lands in the audit chain; the computed rank stays visible next to the override."""
    row = _candidate(conn, cand_id)
    ranking = dict(row["ranking"] or {})
    if not ranking.get("criteria"):
        raise SkillError("the application has no rank to override yet")
    if row["stage"] in FINAL_STAGES:
        raise SkillError(f"candidate {cand_id} is {row['stage']}")
    safe_reason, _ = mask_text(reason.strip())
    ranking["override"] = {
        "rank": int(new_rank),
        "reason": safe_reason[:500],
        "by": by.user_id,
        "at": datetime.now(UTC).isoformat(),
        "previous_rank": ranking.get("rank"),
        "computed_rank": ranking.get("computed_rank", ranking.get("rank")),
    }
    conn.execute(
        "update candidate set ranking = %s, updated_at = now() where cand_id = %s",
        (Jsonb(ranking), cand_id),
    )
    positions = rerank(conn, str(row["req_id"]))
    append(
        conn,
        AuditEvent(
            actor_type="human",
            actor_id=by.user_id,
            action="hiring.ranking.override",
            decision="INFO",
            subject_type="candidate",
            subject_id=cand_id,
            output_summary={
                "rank": positions[cand_id],
                "requested_rank": int(new_rank),
                "previous_rank": ranking["override"]["previous_rank"],
                "computed_rank": ranking["override"]["computed_rank"],
                "reason": safe_reason[:500],
            },
        ),
    )
    fresh = conn.execute("select ranking from candidate where cand_id = %s", (cand_id,)).fetchone()
    return {"cand_id": cand_id, "ranking": dict(fresh["ranking"]), "positions": positions}


def adverse_report(conn: Any, req_id: str) -> dict[str, Any]:
    """The four-fifths test per voluntary demographic dimension, from counts in code. Selected
    means shortlisted by the rule or already past screening. Never a model input."""
    groups_row = conn.execute(
        "select value from org_config where key = 'candidate_diversity'"
    ).fetchone()
    groups: dict[str, Any] = dict(groups_row["value"]) if groups_row else {}
    rows = conn.execute(
        "select cand_id, stage, ranking from candidate where req_id = %s order by cand_id",
        (req_id,),
    ).fetchall()
    selected_stages = ("interview", "offered", "accepted", "hired")
    dimensions: dict[str, dict[str, list[int]]] = {"gender": {}, "age_band": {}}
    with_demographics = 0
    for r in rows:
        demo = groups.get(f"cand:{r['cand_id']}")
        if isinstance(demo, str):  # an older seed stored the labels as a JSON string
            try:
                demo = json.loads(demo)
            except ValueError:
                demo = None
        if not isinstance(demo, dict):
            continue
        with_demographics += 1
        rk = r["ranking"] or {}
        selected = r["stage"] in selected_stages or rk.get("decision") == "shortlist"
        for dim in dimensions:
            label = str(demo.get(dim) or "unknown")
            counts = dimensions[dim].setdefault(label, [0, 0])
            counts[1] += 1
            counts[0] += int(selected)
    return {
        "req_id": req_id,
        "basis": "shortlisted by hiring.shortlist, or already at interview or beyond",
        "candidates": len(rows),
        "with_demographics": with_demographics,
        "dimensions": {
            dim: adverse_impact({g: (c[0], c[1]) for g, c in groups_.items()})
            for dim, groups_ in dimensions.items()
        },
        "never_model_input": True,
        "note": (
            "Counted in code from the voluntary demographics table; the ranking never reads it "
            "and no model ever receives it."
        ),
    }
