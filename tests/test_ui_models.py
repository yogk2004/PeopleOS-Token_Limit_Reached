"""Browser test for the Models page (marker `ui`): the entitled roles see this machine, the
local and hosted catalogues and the keys as present/missing; a toggle writes the local file
and shows up in the plan; everyone else gets a refusal card. Needs the running stack."""

# ruff: noqa: F811  (fixtures are re-imported from test_ui_smoke on purpose)
from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.test_ui_phase5 import _login, _settled_shot
from tests.test_ui_smoke import browser, page, web_url  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = pytest.mark.ui


def test_models_page_toggles_a_model_and_shows_the_plan(page: Page, web_url: str) -> None:
    _login(page, web_url, "kavya.iyer@tbo.example")
    page.get_by_role("link", name="Models", exact=True).click()
    page.get_by_role("heading", name="Models", exact=True).wait_for()
    page.get_by_test_id("machine-section").wait_for()
    page.get_by_test_id("local-models").wait_for()
    page.get_by_test_id("hosted-models").wait_for()
    page.get_by_test_id("cost-section").wait_for()
    # the machine figures are real numbers, the local models carry a status word each
    assert page.get_by_test_id("machine-section").inner_text().count("GB") >= 2
    local = page.get_by_test_id("local-models").inner_text()
    assert "qwen2.5-1.5b-local" in local and (
        "installed" in local or "downloadable" in local or "cannot run" in local
    )
    hosted = page.get_by_test_id("hosted-models").inner_text()
    assert "GROQ_API_KEY" in hosted and ("present" in hosted or "missing" in hosted)
    # never a key value: the only secret-looking strings on the page are variable names
    assert "gsk_" not in page.content() and "AIza" not in page.content()
    _settled_shot(page, "13_models_page")

    toggle = page.get_by_test_id("toggle-gemini-3.5-flash")
    was_on = toggle.get_attribute("aria-checked") == "true"
    toggle.click()
    page.get_by_test_id("plan-section").get_by_text("gemini-3.5-flash").first.wait_for()
    plan = page.get_by_test_id("plan-section").inner_text()
    assert ("disable" if was_on else "enable") in plan and "gemini-3.5-flash" in plan
    _settled_shot(page, "13b_models_plan")
    # back to the catalogue value: the override disappears from the plan again
    page.get_by_test_id("toggle-gemini-3.5-flash").click()
    page.get_by_test_id("plan-section").get_by_text("gemini-3.5-flash").wait_for(state="detached")
    assert "gemini-3.5-flash" not in page.get_by_test_id("plan-section").inner_text()
    # the key dialog masks what is typed
    page.get_by_test_id("add-key-button").click()
    assert page.get_by_test_id("key-input").get_attribute("type") == "password"
    page.get_by_role("button", name="Cancel").click()


def test_models_page_is_not_for_employees(page: Page, web_url: str) -> None:
    _login(page, web_url, "ravi.nair@tbo.example")
    assert page.get_by_role("link", name="Models", exact=True).count() == 0
    page.goto(f"{web_url}/models")
    page.get_by_text("This page is for the Head of HR").wait_for()
    assert page.get_by_test_id("machine-section").count() == 0
