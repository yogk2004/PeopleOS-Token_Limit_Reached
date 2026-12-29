"""Browser tests for the Phase 5 screens: chat, leave, runs, onboarding and exit (marker `ui`).

Skips with the commands to start the servers when they are not reachable. Screenshots go to
private/screenshots/ for the screenshot checklist. Needs the worker running for the leave
decision to appear in the chat thread.
"""

# ruff: noqa: F811  (fixtures are re-imported from test_ui_smoke on purpose)
from __future__ import annotations

import re
import time
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pytest

from peopleos.settings import get_settings
from tests.test_ui_smoke import _shot, browser, page, web_url  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = pytest.mark.ui


def _login(pg: Page, url: str, email: str) -> None:
    pg.goto(f"{url}/login")
    if "/login" not in pg.url:
        pg.get_by_role("button", name="Sign out").click()
        pg.wait_for_url("**/login")
    pg.get_by_label("Work email").fill(email)
    pg.locator("input[type=password]").fill(get_settings().demo_password)
    pg.get_by_role("button", name="Continue").click()
    pg.get_by_role("heading", name="Inbox").wait_for()


def _settled_shot(pg: Page, name: str) -> None:
    pg.wait_for_timeout(1_000)  # let the staggered fade-ins finish before the capture
    _shot(pg, name)


def _next_monday(d: date, weeks: int) -> date:
    base = d + timedelta(days=7 * weeks)
    return base + timedelta(days=(7 - base.weekday()) % 7 or 7)


def test_chat_leave_balance_then_confirmed_request(page: Page, web_url: str) -> None:
    _login(page, web_url, "ravi.nair@tbo.example")
    page.get_by_role("link", name="Chat").click()
    page.get_by_role("heading", name="Chat").wait_for()
    page.get_by_label("Message").fill("leave balance")
    page.get_by_role("button", name="Send").click()
    page.get_by_text("Your leave balances today").last.wait_for()
    assert page.get_by_text("no model", exact=False).first.is_visible()
    _settled_shot(page, "05_chat_balance")
    cl = page.locator("dd").filter(has_text=re.compile(r"of \d+ days")).last.inner_text()
    if int(cl.split()[0]) < 1:
        pytest.skip("casual leave exhausted on this database; reseed with `peopleos seed --reset`")
    monday = _next_monday(date.today(), 4)
    # the reference makes the event unique: the event bus ignores a payload it has already seen,
    # and the same Monday is picked on several calendar days
    ref = int(time.time()) % 1_000_000
    page.get_by_label("Message").fill(f"1 day casual leave from {monday.isoformat()} ref {ref}")
    page.get_by_role("button", name="Send").click()
    page.get_by_text("Submit?").last.wait_for()
    _settled_shot(page, "06_chat_confirm")
    page.get_by_role("button", name="Yes, submit").last.click()
    page.get_by_text("Submitted.", exact=False).last.wait_for()
    _settled_shot(page, "07_chat_decided")
    # the worker decides by rule and the outcome lands in the Inbox, never as a chat card
    page.get_by_role("link", name=re.compile("^Inbox")).click()
    page.get_by_text("Leave approved", exact=False).first.wait_for(timeout=30_000)
    assert page.get_by_text("notification", exact=True).count() == 0


def test_chat_link_code_panel(page: Page, web_url: str) -> None:
    _login(page, web_url, "ravi.nair@tbo.example")
    page.goto(f"{web_url}/chat")
    page.get_by_role("button", name="Link Slack").click()
    code = page.get_by_role("status").inner_text()
    assert re.search(r"\b\d{6}\b", code), code
    _settled_shot(page, "08_chat_link_slack")


def test_leave_page_and_run_detail(page: Page, web_url: str) -> None:
    _login(page, web_url, "ravi.nair@tbo.example")
    page.goto(f"{web_url}/leave")
    page.get_by_role("heading", name="Leave", exact=True).wait_for()
    page.get_by_text("Casual leave (CL)").first.wait_for()
    page.get_by_text("Leave request").first.wait_for()  # the request filed from chat
    _settled_shot(page, "09_leave")
    page.get_by_role("link", name="Runs").click()
    page.get_by_role("heading", name="Runs").wait_for()
    page.get_by_role("row").nth(1).click()
    page.get_by_text("What happened").wait_for()
    page.get_by_text("Hash-chained").wait_for()
    _settled_shot(page, "10_run_detail")


def test_hr_sees_onboarding_and_exit_journeys(page: Page, web_url: str) -> None:
    _login(page, web_url, "kavya.iyer@tbo.example")
    page.goto(f"{web_url}/onboarding")
    page.get_by_role("heading", name="Onboarding").wait_for()
    page.get_by_role("tab", name=re.compile("Not started")).click()
    _settled_shot(page, "11_onboarding_hr")
    page.goto(f"{web_url}/exit")
    page.get_by_role("heading", name="Resignation and exit").wait_for()
    assert page.get_by_text("All exits").is_visible()
    _settled_shot(page, "12_exit_hr")
