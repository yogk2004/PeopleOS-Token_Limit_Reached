"""Load the synthetic company into Postgres.

Runs as the admin role (bypasses RLS). Encrypts every P3 column through the envelope, hashes the
shared demo password once, and writes a genesis audit event. `reset=True` truncates everything
except migrations and data keys.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

from peopleos.company.loader import CompanyConfig
from peopleos.kernel.audit import AuditEvent, append
from peopleos.kernel.crypto import Envelope
from peopleos.kernel.db import Database
from peopleos.kernel.identity.passwords import hash_password
from peopleos.kernel.pii.patterns import last4
from peopleos.settings import REPO_ROOT

RESET_TABLES = [
    "retention_job_log",
    "semantic_cache",
    "doc_chunk",
    "alert",
    "read_access_log",
    "chat_message",
    "notification",
    "outbox",
    "pii_token_vault",
    "model_payload_log",
    "security_event",
    "reserved_registry_version",
    "rule_evaluation",
    "policy_version",
    "controls",
    "cost_ledger",
    "audit_event",
    "step_up_token",
    "reserved_action",
    "approval",
    "human_task",
    "step_run",
    "workflow_run",
    "event_inbox",
    "field_reveal_log",
    "org_config",
    "holiday",
    "delegation",
    "vault.complaint",
    "diversity_voluntary",
    "dsar_request",
    "consent",
    "candidate",
    "requisition",
    "asset",
    "leave_ledger",
    "user_account",
    "employment",
    "person",
    "org_unit",
]

AGENT_ACCOUNTS = [
    ("agent:concierge", ["chat:read", "workflow:start", "approval:create", "hr:read_tokenised"]),
    ("agent:doc_verifier", ["docs:read_masked", "docs:flag_issue"]),
    (
        "agent:provisioner",
        ["asset:allocate", "account:create", "access_card:issue", "payroll:setup", "notify:send"],
    ),
    ("agent:compliance_reader", ["rules:explain"]),
    ("agent:insights", ["aggregate:read"]),
    ("agent:ranker", ["candidate:read_features", "ranking:write"]),
    ("agent:policy_helper", ["docs:read"]),
]


def _slug(text: str) -> str:
    return "".join(ch.lower() if ch.isalnum() else "-" for ch in text).strip("-").replace("--", "-")


def _token_for(emp_id: str) -> str:
    return "EMP_" + hashlib.sha256(f"token:{emp_id}".encode()).hexdigest()[:6].upper()


def _d(val: str | None) -> date | None:
    return date.fromisoformat(val) if val else None


def seed_database(
    db: Database,
    cfg: CompanyConfig,
    envelope: Envelope,
    demo_password: str,
    reset: bool = False,
    echo: Callable[[str], None] = print,
    rng_seed: int = 42,
) -> dict[str, int]:
    rng = random.Random(rng_seed)
    counts: dict[str, int] = {}
    root = cfg.root
    with db.tx(admin=True) as conn:
        if reset:
            conn.execute("truncate table " + ", ".join(RESET_TABLES) + " restart identity cascade")
            echo("reset: all data tables truncated")
        envelope.ensure_active_key(conn)
        enc = lambda v: envelope.encrypt(v, conn)  # noqa: E731

        # ---- holidays ----
        for h in cfg.holidays.get("holidays", []):
            d = h["date"] if isinstance(h["date"], date) else date.fromisoformat(str(h["date"]))
            conn.execute(
                "insert into holiday(day, name, region) values (%s, %s, %s) on conflict (day) do nothing",
                (d, h["name"], h.get("region", "IN")),
            )

        # ---- org units ----
        company_id = str(cfg.company["id"])
        conn.execute(
            "insert into org_unit(unit_id, name, kind, parent_id) values (%s, %s, 'company', null) on conflict do nothing",
            (company_id, cfg.company["name"]),
        )
        team_unit: dict[tuple[str, str], str] = {}
        for dep in cfg.departments:
            dep_id = f"dept:{dep.key}"
            conn.execute(
                "insert into org_unit(unit_id, name, kind, parent_id, cost_centre) values (%s, %s, 'department', %s, %s) on conflict do nothing",
                (dep_id, dep.name, company_id, dep.cost_centre),
            )
            for t in dep.teams:
                tid = f"team:{dep.key}:{_slug(t)}"
                team_unit[(dep.key, t)] = tid
                conn.execute(
                    "insert into org_unit(unit_id, name, kind, parent_id, cost_centre) values (%s, %s, 'team', %s, %s) on conflict do nothing",
                    (tid, t, dep_id, dep.cost_centre),
                )

        # ---- people ----
        with (root / "people.csv").open(encoding="utf-8", newline="") as fh:
            people = list(csv.DictReader(fh))
        emp_by_email = {p["email"]: p["emp_id"] for p in people}
        pw_hash = hash_password(demo_password)
        person_rows: list[tuple[Any, ...]] = []
        emp_rows: list[tuple[Any, ...]] = []
        user_rows: list[tuple[Any, ...]] = []
        for p in people:
            pid = "P" + p["emp_id"][1:]
            person_rows.append(
                (
                    pid,
                    p["first_name"],
                    p["last_name"],
                    _token_for(p["emp_id"]),
                    p["email"],
                    _d(p["dob"]),
                    p["city"],
                    enc(p["phone"]),
                    last4(p["phone"]),
                    enc(p["address"]),
                    enc(p["aadhaar"]),
                    last4(p["aadhaar"]),
                    enc(p["pan"]),
                    last4(p["pan"]),
                    enc(p["bank_account"]),
                    last4(p["bank_account"]),
                    p["ifsc"],
                    enc(p["uan"]),
                    last4(p["uan"]),
                    json.dumps({"notice_version": "2026.1", "basis": "employment_s7i"}),
                )
            )
            emp_rows.append(
                (
                    p["emp_id"],
                    pid,
                    team_unit.get((p["department"], p["team"])),
                    emp_by_email.get(p["manager_email"]),
                    p["title"],
                    p["level_key"],
                    p["band_key"],
                    p["job_family"],
                    p["employment_type"],
                    p["status"],
                    _d(p["join_date"]),
                    _d(p["resignation_date"]),
                    _d(p["last_working_day"]),
                    _d(p["exit_date"]),
                    int(p["monthly_gross_inr"]),
                    "seed",
                    "initial load",
                )
            )
            roles = [r for r in p["roles"].split(";") if r]
            user_rows.append(
                (
                    p["emp_id"],
                    "human",
                    p["email"],
                    pid,
                    p["emp_id"],
                    pw_hash,
                    roles,
                    p["status"] != "exited",
                )
            )
        with conn.cursor() as cur:
            cur.executemany(
                """insert into person(person_id, first_name, last_name, name_token, email, dob, city,
                   phone_enc, phone_last4, address_enc, aadhaar_enc, aadhaar_last4, pan_enc, pan_last4,
                   bank_account_enc, bank_last4, ifsc, uan_enc, uan_last4, dpdp_flags)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
                person_rows,
            )
            cur.executemany(
                """insert into employment(emp_id, person_id, org_unit_id, manager_emp_id, title, level_key, band_key,
                   job_family, employment_type, status, join_date, resignation_date, last_working_day, exit_date,
                   monthly_gross_inr, changed_by, change_reason)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                emp_rows,
            )
            cur.executemany(
                "insert into user_account(user_id, kind, email, person_id, emp_id, password_hash, roles, active) values (%s,%s,%s,%s,%s,%s,%s,%s)",
                user_rows,
            )
        counts["people"] = len(people)

        # heads and HR business partners on org units
        ceo = cfg.role_holder("ceo")
        for dep in cfg.departments:
            heads = [
                p
                for p in people
                if p["department"] == dep.key
                and p["manager_email"] == ceo
                and "manager" in p["roles"]
            ]
            if heads:
                conn.execute(
                    "update org_unit set head_emp_id = %s where unit_id = %s",
                    (heads[0]["emp_id"], f"dept:{dep.key}"),
                )
            hr_bp = cfg.role_holder("hr_bp", dep.key)
            if hr_bp and hr_bp in emp_by_email:
                conn.execute(
                    "update org_unit set hr_bp_emp_id = %s where unit_id = %s",
                    (emp_by_email[hr_bp], f"dept:{dep.key}"),
                )
        if ceo in emp_by_email:
            conn.execute(
                "update org_unit set head_emp_id = %s where unit_id = %s",
                (emp_by_email[ceo], company_id),
            )

        # ---- leave ledger and assets ----
        today = date.today()
        year_start = date(today.year, 1, 1)
        leave_rows: list[tuple[Any, ...]] = []
        asset_rows: list[tuple[Any, ...]] = []
        for p in people:
            if p["status"] not in ("active", "preboarding"):
                continue
            pol = cfg.leave_policy(p["band_key"])
            join = _d(p["join_date"]) or today
            if p["status"] == "active":
                months_elapsed = max(
                    1,
                    (today.year - max(join, year_start).year) * 12
                    + today.month
                    - max(join, year_start).month
                    + 1,
                )
                months_in_year = (
                    max(1, 12 - (max(join, year_start).month - 1))
                    if join.year == today.year
                    else 12
                )
                cl = round(pol["CL"] * months_in_year / 12, 1)
                el_cf = (
                    min(rng.randint(0, 12), pol["el_carry_forward_max"]) if join < year_start else 0
                )
                el = round(pol["EL"] * months_elapsed / 12, 1)
                leave_rows += [
                    (
                        p["emp_id"],
                        "CL",
                        cl,
                        "accrual",
                        year_start,
                        None,
                        "leave.entitlement@1.0.0",
                        "annual CL credit",
                        "seed",
                    ),
                    (
                        p["emp_id"],
                        "SL",
                        pol["SL"],
                        "accrual",
                        year_start,
                        None,
                        "leave.entitlement@1.0.0",
                        "annual SL credit",
                        "seed",
                    ),
                    (
                        p["emp_id"],
                        "EL",
                        el,
                        "accrual",
                        year_start,
                        None,
                        "leave.entitlement@1.0.0",
                        "EL accrued to date",
                        "seed",
                    ),
                ]
                if el_cf:
                    leave_rows.append(
                        (
                            p["emp_id"],
                            "EL",
                            el_cf,
                            "accrual",
                            year_start,
                            None,
                            "leave.entitlement@1.0.0",
                            "EL carried forward",
                            "seed",
                        )
                    )
                for _ in range(rng.randint(0, 3)):
                    kind = rng.choice(["CL", "CL", "EL", "SL"])
                    days = rng.choice([0.5, 1, 1, 2, 3])
                    start = year_start + timedelta(
                        days=rng.randint(0, max(1, (today - year_start).days - 3))
                    )
                    leave_rows.append(
                        (
                            p["emp_id"],
                            kind,
                            -days,
                            "request",
                            start,
                            start + timedelta(days=int(days) - 1 if days >= 1 else 0),
                            "leave.entitlement@1.0.0",
                            "approved by policy",
                            "seed",
                        )
                    )
            bundle_key = cfg.bundle_for(p["job_family"], p["band_key"])
            bundle = cfg.bundle_items(bundle_key)
            status = "allocated" if p["status"] == "active" else "pending"
            items = [("laptop", bundle["laptop"])]
            if bundle.get("monitor"):
                items.append(("monitor", "Dell 24in"))
            if bundle.get("phone"):
                items.append(("phone", "Pixel 8a"))
            if bundle.get("access_card"):
                items.append(("access_card", "HID iClass"))
            for atype, model in items:
                serial = f"{atype[:3].upper()}-{rng.randint(100000, 999999)}"
                asset_rows.append(
                    (
                        f"AST-{p['emp_id']}-{atype}",
                        p["emp_id"] if status == "allocated" else None,
                        atype,
                        model,
                        serial,
                        f"EXT-{serial}",
                        f"seed:{p['emp_id']}:{atype}",
                        status,
                        join if status == "allocated" else None,
                    )
                )
        with conn.cursor() as cur:
            cur.executemany(
                "insert into leave_ledger(emp_id, leave_type, days, entry_kind, from_date, to_date, rule_version, note, created_by) values (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                leave_rows,
            )
            cur.executemany(
                "insert into asset(asset_id, emp_id, asset_type, model, serial, ext_ref, idem_key, status, allocated_at) values (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                asset_rows,
            )
        counts["leave_entries"], counts["assets"] = len(leave_rows), len(asset_rows)

        # ---- diversity (separate table, report-only) ----
        div_path = root / "diversity_voluntary.csv"
        if div_path.exists():
            with div_path.open(encoding="utf-8", newline="") as fh:
                rows = [
                    (
                        "P" + r["emp_id"][1:],
                        json.dumps({"gender": r["gender"], "age_band": r["age_band"]}),
                    )
                    for r in csv.DictReader(fh)
                ]
            with conn.cursor() as cur:
                cur.executemany(
                    "insert into diversity_voluntary(person_id, group_labels) values (%s, %s::jsonb) on conflict do nothing",
                    rows,
                )
            counts["diversity"] = len(rows)

        # ---- requisitions and candidates ----
        req_path = root / "requisitions.yaml"
        if req_path.exists():
            reqs = yaml.safe_load(req_path.read_text(encoding="utf-8"))["requisitions"]
            for r in reqs:
                conn.execute(
                    """insert into requisition(req_id, title, org_unit_id, level_key, hiring_manager_emp_id, recruiter_emp_id, criteria, status)
                       values (%s,%s,%s,%s,%s,%s,%s::jsonb,%s)""",
                    (
                        r["req_id"],
                        r["title"],
                        team_unit.get((r["department"], r["team"])),
                        r["level_key"],
                        emp_by_email.get(r["hiring_manager_email"]),
                        emp_by_email.get(r["recruiter_email"]),
                        json.dumps(r["criteria"]),
                        r.get("status", "open"),
                    ),
                )
            counts["requisitions"] = len(reqs)
        cand_path = root / "candidates.csv"
        if cand_path.exists():
            with cand_path.open(encoding="utf-8", newline="") as fh:
                cands = list(csv.DictReader(fh))
            for c in cands:
                consent_id = f"CONS-{c['cand_id']}"
                features = {
                    "years_experience": int(c["years_experience"]),
                    "skills": [s for s in c["skills"].split(";") if s],
                    "education_level": c["education_level"],
                    "notice_days": int(c["notice_days"]),
                    "domain_experience_years": int(c["domain_experience_years"]),
                    "willing_to_relocate": c["willing_to_relocate"] == "yes",
                }
                conn.execute(
                    """insert into candidate(cand_id, req_id, first_name, last_name, name_token, email, phone_enc, consent_id, stage, resume_text, features)
                       values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
                    (
                        c["cand_id"],
                        c["req_id"],
                        c["first_name"],
                        c["last_name"],
                        "CND_" + hashlib.sha256(c["cand_id"].encode()).hexdigest()[:6].upper(),
                        c["email"],
                        enc(c["phone"]),
                        consent_id,
                        c["stage"],
                        c["resume_text"],
                        json.dumps(features),
                    ),
                )
                conn.execute(
                    "insert into consent(consent_id, subject_type, subject_id, purpose, notice_version, granted_at, channel) values (%s,'candidate',%s,'recruitment','2026.1', now() - interval '10 days', 'careers_portal')",
                    (consent_id, c["cand_id"]),
                )
            counts["candidates"] = len(cands)
            cdiv = root / "candidate_diversity.csv"
            if cdiv.exists():
                with cdiv.open(encoding="utf-8", newline="") as fh:
                    rows = [
                        (
                            "cand:" + r["cand_id"],
                            json.dumps({"gender": r["gender"], "age_band": r["age_band"]}),
                        )
                        for r in csv.DictReader(fh)
                    ]
                # candidates are not persons; store under a prefixed key in org_config for the report
                conn.execute(
                    "insert into org_config(key, value) values ('candidate_diversity', %s::jsonb) on conflict (key) do update set value = excluded.value, updated_at = now()",
                    (json.dumps(dict(rows)),),
                )

        # ---- org config snapshot (hierarchy as the UI and rules see it) ----
        snapshot = {
            "company": cfg.company,
            "ladders": {
                k: {"name": v.name, "levels": [lv.__dict__ for lv in v.levels]}
                for k, v in cfg.ladders.items()
            },
            "bands": {k: b.__dict__ for k, b in cfg.bands.items()},
            "ladder_selection": cfg.org.get("ladders"),
            "asset_bundles": cfg.org.get("asset_bundles"),
            "leave_policies": cfg.org.get("leave_policies"),
            "approval_chains": cfg.org.get("approval_chains"),
            "policy_owners": cfg.org.get("policy_owners"),
            "role_holders": cfg.org.get("role_holders"),
            "departments": [d.__dict__ for d in cfg.departments],
        }
        conn.execute(
            "insert into org_config(key, value) values ('company', %s::jsonb) on conflict (key) do update set value = excluded.value, updated_at = now()",
            (json.dumps(snapshot, default=str),),
        )

        # ---- controls, reserved registry, system and agent principals ----
        conn.execute(
            "insert into controls(target_type, target_id, paused, set_by) values ('all', '*', false, 'seed') on conflict do nothing"
        )
        registry_yaml = (REPO_ROOT / "governance" / "reserved_decisions.yaml").read_text(
            encoding="utf-8"
        )
        conn.execute(
            "insert into reserved_registry_version(version, yaml, changed_by, second_approver, change_note) values (1, %s, 'seed', 'seed', 'initial registry from governance/reserved_decisions.yaml') on conflict (version) do nothing",
            (registry_yaml,),
        )
        conn.execute(
            "insert into user_account(user_id, kind, roles, scopes) values ('system', 'system', '{system}', '{*}') on conflict do nothing"
        )
        for uid, scopes in AGENT_ACCOUNTS:
            conn.execute(
                "insert into user_account(user_id, kind, roles, scopes) values (%s, 'agent', '{agent}', %s) on conflict (user_id) do update set scopes = excluded.scopes",
                (uid, scopes),
            )
        append(
            conn,
            AuditEvent(
                actor_type="system",
                actor_id="seed",
                action="system.seed.completed",
                decision="INFO",
                output_summary={k: v for k, v in counts.items()},
            ),
        )
    echo(f"seeded: {counts}")
    return counts


def default_envelope_and_seed(
    reset: bool = False, echo: Callable[[str], None] = print
) -> dict[str, int]:
    from peopleos.company.loader import default_company
    from peopleos.kernel.crypto.envelope import get_envelope
    from peopleos.kernel.db import get_db
    from peopleos.settings import get_settings

    s = get_settings()
    return seed_database(
        get_db(), default_company(), get_envelope(), s.demo_password, reset=reset, echo=echo
    )


def generate_company_files(
    root: Path, seed: int = 42, headcount: int | None = None
) -> dict[str, int]:
    from peopleos.company.loader import load_company
    from peopleos.company.synth import Generator

    return Generator(load_company(root), seed=seed, headcount=headcount).run(root)
