"""Rules in code: the safe evaluator refuses anything but arithmetic and the goldens hold."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from peopleos.company.loader import default_company
from peopleos.kernel.rules import RuleEngine, SafeExpr, UnsafeExpression, WorkingCalendar
from peopleos.kernel.rules.expr import round_inr
from peopleos.settings import REPO_ROOT


@pytest.fixture(scope="module")
def engine() -> RuleEngine:
    cfg = default_company()
    cal = WorkingCalendar(cfg.holiday_dates(), cfg.working_week())
    return RuleEngine.from_dir(REPO_ROOT / "policies", cal.functions())


@pytest.mark.parametrize(
    "source",
    [
        "__import__('os').system('x')",
        "().__class__",
        "open('x')",
        "lambda: 1",
        "[x for x in range(3)]",
        "a.b",
        "exec('1')",
        "f'{a}'",
        "a := 1",
        "2 ** 100",
    ],
)
def test_unsafe_expressions_are_rejected(source: str) -> None:
    with pytest.raises(UnsafeExpression):
        SafeExpr(source).evaluate({"a": 1})


def test_safe_expression_arithmetic_and_conditionals() -> None:
    e = SafeExpr("round_inr(15 / 26 * basic * years) if eligible else 0")
    assert e.evaluate({"basic": 60000, "years": 5, "eligible": True}) == 173077
    assert e.evaluate({"basic": 60000, "years": 5, "eligible": False}) == 0
    assert SafeExpr('{"B1": 30, "B3": 60}[band]').evaluate({"band": "B3"}) == 60
    assert SafeExpr("1 < x <= 3 and not y").evaluate({"x": 2, "y": False}) is True


def test_round_inr_is_half_up() -> None:
    assert round_inr(2.5) == 3
    assert round_inr(41538.46) == 41538
    assert round_inr("71221.15") == 71221


def test_all_golden_tests_pass(engine: RuleEngine) -> None:
    report = engine.run_golden_tests()
    failures = [r for r in report if not r["ok"]]
    assert len(report) >= 20
    assert failures == [], failures


def test_gratuity_eligibility_uses_actual_service_not_rounded_years(engine: RuleEngine) -> None:
    base = {"last_drawn_basic_da_monthly_inr": 60000, "employment_type": "permanent"}
    short = engine.evaluate(
        "statutory.gratuity", {**base, "join_date": "2021-04-01", "last_working_day": "2026-03-30"}
    )
    exact = engine.evaluate(
        "statutory.gratuity", {**base, "join_date": "2021-04-01", "last_working_day": "2026-03-31"}
    )
    assert short.outputs["eligible"] is False and short.outputs["amount_inr"] == 0
    assert exact.outputs["eligible"] is True and exact.outputs["amount_inr"] == 173077
    assert exact.needs_legal_confirmation is True
    assert "Payment of Gratuity Act" in exact.source


@settings(max_examples=60, deadline=None)
@given(
    days=st.integers(min_value=1, max_value=40 * 365),
    basic=st.integers(min_value=10000, max_value=500000),
)
def test_gratuity_amount_is_monotonic_and_capped(days: int, basic: int) -> None:
    cfg = default_company()
    cal = WorkingCalendar(cfg.holiday_dates(), cfg.working_week())
    eng = RuleEngine.from_dir(REPO_ROOT / "policies", cal.functions())
    join = date(1990, 1, 1)
    lwd = date.fromordinal(join.toordinal() + days - 1)
    res = eng.evaluate(
        "statutory.gratuity",
        {
            "join_date": join,
            "last_working_day": lwd,
            "last_drawn_basic_da_monthly_inr": basic,
            "employment_type": "permanent",
        },
    )
    amount = res.outputs["amount_inr"]
    assert 0 <= amount <= 2000000
    assert isinstance(amount, int)
    assert res.outputs["eligible"] == (days >= 1826)
    if not res.outputs["eligible"]:
        assert amount == 0


def test_working_calendar_skips_weekends_and_holidays() -> None:
    cal = WorkingCalendar([date(2026, 3, 4)], ["mon", "tue", "wed", "thu", "fri"])
    assert cal.add_working_days(date(2026, 3, 6), 2) == date(2026, 3, 10)
    assert cal.add_working_days(date(2026, 3, 6), -3) == date(2026, 3, 2)
    assert cal.working_days_between(date(2026, 3, 2), date(2026, 3, 6)) == 3
    assert cal.next_working_day(date(2026, 3, 7)) == date(2026, 3, 9)


@pytest.mark.db
def test_rule_evaluation_is_recorded(conn, engine: RuleEngine) -> None:
    before = conn.execute("select count(*) as n from rule_evaluation").fetchone()["n"]
    engine.evaluate(
        "onboarding.probation", {"join_date": "2026-01-05", "probation_days": 90}, conn=conn
    )
    after = conn.execute("select count(*) as n from rule_evaluation").fetchone()["n"]
    assert after == before + 1
    row = conn.execute(
        "select rule_id, semver, outputs from rule_evaluation order by id desc limit 1"
    ).fetchone()
    assert row["rule_id"] == "onboarding.probation"
    assert row["outputs"]["outputs"]["probation_end"] == "2026-04-05"


def test_policies_dir_has_no_tests_dir_confusion() -> None:
    assert (Path(REPO_ROOT) / "policies" / "statutory" / "gratuity.yaml").exists()
