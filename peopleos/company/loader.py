"""Typed access to `companies/<co>/org.yaml`, `hierarchy.yaml` and `holidays.yaml`.

Rules and code use LEVEL and BAND keys from these files; titles are display only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from peopleos.kernel.errors import ConfigError


@dataclass(frozen=True)
class Level:
    key: str
    title: str
    band: str
    index: int  # 0-based position in the ladder (seniority within the ladder)


@dataclass(frozen=True)
class Ladder:
    key: str
    name: str
    levels: tuple[Level, ...]

    def level(self, key: str) -> Level:
        for lv in self.levels:
            if lv.key == key:
                return lv
        raise ConfigError(f"ladder {self.key!r} has no level {key!r}")

    def levels_in_band(self, band: str) -> list[Level]:
        return [lv for lv in self.levels if lv.band == band]


@dataclass(frozen=True)
class Band:
    key: str
    name: str
    notice_days: int
    probation_days: int
    asset_bundle: str
    leave_policy: str
    approval_limit_inr: int
    can_manage: bool


@dataclass(frozen=True)
class Department:
    key: str
    name: str
    share: float
    cost_centre: str
    family: str
    teams: tuple[str, ...]


@dataclass
class CompanyConfig:
    root: Path
    org: dict[str, Any]
    hierarchy: dict[str, Any]
    holidays: dict[str, Any]
    ladders: dict[str, Ladder] = field(default_factory=dict)
    bands: dict[str, Band] = field(default_factory=dict)
    departments: list[Department] = field(default_factory=list)

    # ---- convenience -----------------------------------------------------------------------
    @property
    def company(self) -> dict[str, Any]:
        return self.org["company"]

    @property
    def email_domain(self) -> str:
        return str(self.company.get("email_domain", "example.com"))

    def department(self, key: str) -> Department:
        for d in self.departments:
            if d.key == key:
                return d
        raise ConfigError(f"unknown department {key!r}")

    def ladder_for_family(self, family: str) -> Ladder:
        cfg = self.org.get("ladders", {})
        by_family = cfg.get("by_family", {}) or {}
        key = by_family.get(family) or by_family.get("default") or cfg.get("default")
        if key not in self.ladders:
            raise ConfigError(
                f"ladder {key!r} (family {family!r}) is not defined in hierarchy.yaml"
            )
        return self.ladders[key]

    def band(self, key: str) -> Band:
        try:
            return self.bands[key]
        except KeyError as exc:
            raise ConfigError(f"unknown band {key!r}") from exc

    def bundle_for(self, family: str, band_key: str) -> str:
        bundles = self.org.get("asset_bundles", {})
        override = (bundles.get("overrides_by_family", {}) or {}).get(family, {}) or {}
        return str(override.get(band_key) or self.band(band_key).asset_bundle)

    def bundle_items(self, bundle_key: str) -> dict[str, Any]:
        bundles = self.org.get("asset_bundles", {})
        if bundle_key not in bundles:
            raise ConfigError(f"unknown asset bundle {bundle_key!r}")
        return dict(bundles[bundle_key])

    def leave_policy(self, band_key: str) -> dict[str, Any]:
        name = self.band(band_key).leave_policy
        return dict(self.org["leave_policies"][name])

    def holiday_dates(self) -> set[date]:
        out: set[date] = set()
        for h in self.holidays.get("holidays", []):
            d = h["date"]
            out.add(d if isinstance(d, date) else date.fromisoformat(str(d)))
        return out

    def working_week(self) -> list[str]:
        return list(
            self.holidays.get("working_week")
            or self.org.get("working_week")
            or ["Mon", "Tue", "Wed", "Thu", "Fri"]
        )

    def role_holder(self, role: str, department: str | None = None) -> str | None:
        holders = self.org.get("role_holders", {})
        val = holders.get(role)
        if isinstance(val, dict):
            return val.get(department or "default") or val.get("default")
        return val

    def approval_chain(self, decision_id: str) -> list[str]:
        return list((self.org.get("approval_chains") or {}).get(decision_id, []))

    def policy_owner_role(self, domain: str) -> str:
        return str((self.org.get("policy_owners") or {}).get(domain, "hr_head"))


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"missing file: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a mapping at the top level")
    return data


def load_company(root: Path) -> CompanyConfig:
    org = _read_yaml(root / "org.yaml")
    hierarchy = _read_yaml(root / "hierarchy.yaml")
    hol_file = org.get("holidays_file", "holidays.yaml")
    holidays = _read_yaml(root / hol_file) if (root / hol_file).exists() else {}
    cfg = CompanyConfig(root=root, org=org, hierarchy=hierarchy, holidays=holidays)

    for key, b in (hierarchy.get("bands") or {}).items():
        cfg.bands[key] = Band(
            key=key,
            name=str(b.get("name", key)),
            notice_days=int(b["notice_days"]),
            probation_days=int(b.get("probation_days", 90)),
            asset_bundle=str(b["asset_bundle"]),
            leave_policy=str(b.get("leave_policy", "standard")),
            approval_limit_inr=int(b.get("approval_limit_inr", 0)),
            can_manage=bool(b.get("can_manage", True)),
        )
    for key, lad in (hierarchy.get("ladders") or {}).items():
        levels = tuple(
            Level(key=str(lv["key"]), title=str(lv["title"]), band=str(lv["band"]), index=i)
            for i, lv in enumerate(lad.get("levels") or [])
        )
        cfg.ladders[key] = Ladder(key=key, name=str(lad.get("name", key)), levels=levels)
    for d in org.get("departments") or []:
        cfg.departments.append(
            Department(
                key=str(d["key"]),
                name=str(d["name"]),
                share=float(d.get("share", 0)),
                cost_centre=str(d.get("cost_centre", "")),
                family=str(d.get("family", "default")),
                teams=tuple(str(t) for t in d.get("teams") or []),
            )
        )
    return cfg


def default_company() -> CompanyConfig:
    from peopleos.settings import get_settings

    return load_company(get_settings().company_dir)
