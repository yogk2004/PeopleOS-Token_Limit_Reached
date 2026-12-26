"""`peopleos company validate`: catch hierarchy and org mistakes before seeding."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from peopleos.company.loader import CompanyConfig, load_company
from peopleos.kernel.errors import ConfigError

KNOWN_ROLES = {
    "employee",
    "manager",
    "hr_ops",
    "hr_head",
    "compliance",
    "it_owner",
    "it_head",
    "admin_owner",
    "finance_owner",
    "finance_controller",
    "recruiter",
    "icc",
    "agent",
    "system",
}
CHAIN_ROLES = {
    "reporting_manager",
    "hr_bp",
    "hr_head",
    "finance_controller",
    "hiring_manager",
    "policy_owner",
    "compliance_lead",
    "icc_officer",
    "it_head",
    "ceo",
    "admin_head",
}


@dataclass
class ValidationReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def validate_company(root: Path) -> ValidationReport:
    rep = ValidationReport()
    try:
        cfg = load_company(root)
    except ConfigError as exc:
        rep.errors.append(str(exc))
        return rep
    _check_hierarchy(cfg, rep)
    _check_org(cfg, rep)
    _check_people_csv(cfg, rep)
    return rep


def _check_hierarchy(cfg: CompanyConfig, rep: ValidationReport) -> None:
    if not cfg.ladders:
        rep.errors.append("hierarchy.yaml defines no ladders")
    if not cfg.bands:
        rep.errors.append("hierarchy.yaml defines no bands")
    for lad in cfg.ladders.values():
        keys = [lv.key for lv in lad.levels]
        if len(keys) != len(set(keys)):
            rep.errors.append(f"ladder {lad.key}: duplicate level keys")
        for lv in lad.levels:
            if lv.band not in cfg.bands:
                rep.errors.append(f"ladder {lad.key} level {lv.key}: unknown band {lv.band}")
        bands_seen = [lv.band for lv in lad.levels]
        order = [list(cfg.bands).index(b) for b in bands_seen if b in cfg.bands]
        if order != sorted(order):
            rep.warnings.append(f"ladder {lad.key}: bands are not in ascending order")
    for b in cfg.bands.values():
        if b.notice_days <= 0:
            rep.errors.append(f"band {b.key}: notice_days must be positive")
        if b.asset_bundle not in (cfg.org.get("asset_bundles") or {}):
            rep.errors.append(f"band {b.key}: unknown asset bundle {b.asset_bundle}")
        if b.leave_policy not in (cfg.org.get("leave_policies") or {}):
            rep.errors.append(f"band {b.key}: unknown leave policy {b.leave_policy}")


def _check_org(cfg: CompanyConfig, rep: ValidationReport) -> None:
    total = sum(d.share for d in cfg.departments)
    if abs(total - 1.0) > 0.02:
        rep.errors.append(f"department shares sum to {total:.2f}, expected 1.00")
    dept_keys = [d.key for d in cfg.departments]
    if len(dept_keys) != len(set(dept_keys)):
        rep.errors.append("duplicate department keys")
    for d in cfg.departments:
        if len(d.teams) != len(set(d.teams)):
            rep.errors.append(f"department {d.key}: duplicate teams")
        try:
            cfg.ladder_for_family(d.family)
        except ConfigError as exc:
            rep.errors.append(str(exc))
    mix = cfg.org.get("band_mix") or {}
    if mix and abs(sum(mix.values()) - 1.0) > 0.02:
        rep.errors.append("band_mix must sum to 1.0")
    for k in mix:
        if k not in cfg.bands:
            rep.errors.append(f"band_mix references unknown band {k}")
    for decision, chain in (cfg.org.get("approval_chains") or {}).items():
        for role in chain:
            if role not in CHAIN_ROLES:
                rep.errors.append(f"approval chain {decision}: unknown chain role {role}")
    for domain, role in (cfg.org.get("policy_owners") or {}).items():
        if role not in CHAIN_ROLES:
            rep.errors.append(f"policy owner for {domain}: unknown role {role}")
    emails = {a["email"] for a in cfg.org.get("demo_accounts") or []}
    for role, val in (cfg.org.get("role_holders") or {}).items():
        vals = list(val.values()) if isinstance(val, dict) else [val]
        for v in vals:
            if v not in emails:
                rep.errors.append(f"role holder {role} = {v} is not a demo account")
    for acc in cfg.org.get("demo_accounts") or []:
        try:
            dept = cfg.department(acc["department"])
        except ConfigError:
            rep.errors.append(
                f"demo account {acc['email']}: unknown department {acc.get('department')}"
            )
            continue
        if acc.get("team") not in dept.teams:
            rep.errors.append(
                f"demo account {acc['email']}: team {acc.get('team')} not in {dept.key}"
            )
        try:
            cfg.ladder_for_family(dept.family).level(acc["level"])
        except ConfigError as exc:
            rep.errors.append(f"demo account {acc['email']}: {exc}")
        for r in acc.get("roles", []):
            if r not in KNOWN_ROLES:
                rep.errors.append(f"demo account {acc['email']}: unknown role {r}")
        mgr = acc.get("manager")
        if mgr and mgr not in emails:
            rep.errors.append(f"demo account {acc['email']}: manager {mgr} is not a demo account")
    for h in cfg.holidays.get("holidays", []):
        d = h.get("date")
        if not isinstance(d, date):
            try:
                date.fromisoformat(str(d))
            except ValueError:
                rep.errors.append(f"holiday {h}: bad date")


def _check_people_csv(cfg: CompanyConfig, rep: ValidationReport) -> None:
    import csv

    path = cfg.root / "people.csv"
    if not path.exists():
        rep.warnings.append("people.csv not found: run `peopleos company generate` first")
        return
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    emails = [r["email"] for r in rows]
    if len(emails) != len(set(emails)):
        rep.errors.append("people.csv: duplicate emails")
    email_set = set(emails)
    for r in rows:
        if r["manager_email"] and r["manager_email"] not in email_set:
            rep.errors.append(f"people.csv: {r['email']} has unknown manager {r['manager_email']}")
        if r["band_key"] not in cfg.bands:
            rep.errors.append(f"people.csv: {r['email']} unknown band {r['band_key']}")
    target = int(cfg.company.get("headcount_target", 0))
    if target and len(rows) < target * 0.95:
        rep.warnings.append(f"people.csv has {len(rows)} people, target {target}")
