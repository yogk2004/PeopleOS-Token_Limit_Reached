from pathlib import Path

from peopleos.company.loader import load_company
from peopleos.company.synth import Generator
from peopleos.company.validate import validate_company
from peopleos.settings import REPO_ROOT

ROOT = REPO_ROOT / "companies" / "tbo"


def test_company_files_validate():
    rep = validate_company(ROOT)
    assert rep.ok, rep.errors


def test_ladders_and_bands():
    cfg = load_company(ROOT)
    assert cfg.ladder_for_family("engineering").key == "sde"
    assert cfg.ladder_for_family("sales").key == "l10"
    assert cfg.band("B3").notice_days == 60
    assert cfg.bundle_for("engineering", "B1") == "pro"
    assert cfg.bundle_for("sales", "B1") == "standard"
    assert cfg.leave_policy("B5")["EL"] == 24
    assert cfg.role_holder("hr_bp", "engineering") == "neha.kapoor@tbo.example"
    assert cfg.role_holder("hr_bp", "operations") == "arjun.mehta@tbo.example"


def test_generator_is_deterministic(tmp_path: Path):
    cfg = load_company(ROOT)
    a = Generator(cfg, seed=7, headcount=80).run(tmp_path / "a")
    b = Generator(cfg, seed=7, headcount=80).run(tmp_path / "b")
    assert a == b
    assert (tmp_path / "a" / "people.csv").read_bytes() == (
        tmp_path / "b" / "people.csv"
    ).read_bytes()
    assert a["people"] >= 80


def test_generated_aadhaar_pass_verhoeff(tmp_path: Path):
    import csv

    from peopleos.kernel.pii.patterns import verhoeff_valid

    cfg = load_company(ROOT)
    Generator(cfg, seed=3, headcount=40).run(tmp_path)
    rows = list(csv.DictReader((tmp_path / "people.csv").open(encoding="utf-8")))
    assert all(verhoeff_valid(r["aadhaar"]) for r in rows)
    ceo = next(r for r in rows if r["email"] == "anand.krishnan@tbo.example")
    assert ceo["manager_email"] == ""
