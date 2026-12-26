"""Browser tests for the Phase 6 screens: the impact dashboard, and later the policy editor,
access page, kill switch, model-input viewer and hiring ranking (marker `ui`).

Skips with the commands to start the servers when they are not reachable. Screenshots go to
private/screenshots/ for the screenshot checklist.
"""

# ruff: noqa: F811  (fixtures are re-imported from test_ui_smoke on purpose)
from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.test_ui_phase5 import _login, _settled_shot
from tests.test_ui_smoke import _shot, browser, page, web_url  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = pytest.mark.ui


def test_dashboard_shows_measured_figures_and_benchmark(page: Page, web_url: str) -> None:
    _login(page, web_url, "kavya.iyer@tbo.example")
    page.get_by_role("link", name="Dashboard").click()
    page.get_by_role("heading", name="Impact dashboard").wait_for()
    page.get_by_text("Per completed workflow", exact=True).wait_for()
    # every chart has a table twin and the figures are labelled measured or input
    assert page.get_by_text("measured", exact=True).first.is_visible()
    assert page.get_by_text("input", exact=True).first.is_visible()
    chart_toggles = page.get_by_role("button", name="table", exact=True)
    assert chart_toggles.count() >= 5
    chart_toggles.first.click()
    page.get_by_role("columnheader", name="Median", exact=True).wait_for()
    page.get_by_role("button", name="chart", exact=True).first.click()
    # the longest window, then the latest benchmark when one is stored
    page.get_by_role("button", name="Last year").click()
    page.get_by_text("last 365 days").first.wait_for()
    bench = page.get_by_role("button", name="Latest benchmark")
    if bench.is_enabled():
        bench.click()
        page.get_by_text("benchmark scripted", exact=False).first.wait_for()
        assert page.get_by_text("faults injected", exact=False).first.is_visible()
    _settled_shot(page, "10_impact_dashboard")
    # governance view never shows an auto-approval
    row = page.get_by_text("Auto-approvals").locator("xpath=ancestor::li[1]")
    assert row.inner_text().strip().endswith("0")


def test_dashboard_is_not_for_employees(page: Page, web_url: str) -> None:
    _login(page, web_url, "ravi.nair@tbo.example")
    assert page.get_by_role("link", name="Dashboard").count() == 0
    page.goto(f"{web_url}/dashboard")
    page.wait_for_timeout(800)
    assert (
        page.get_by_text("Impact dashboard").count() == 0
        or page.get_by_text("could not load").count() == 1
    )
