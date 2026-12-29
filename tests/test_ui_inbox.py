"""Browser checks for the Inbox (workstream D): the unread badge and tab title follow the
count, the sign-in toast announces unread items, and a row opens the workflow detail that names
the person who decides. Needs the stack running on 127.0.0.1 (api, worker, mocks, web)."""

# ruff: noqa: F811

from __future__ import annotations

import re
import secrets
import time
from datetime import timedelta

import httpx
import pytest
from playwright.sync_api import Page, expect

from peopleos.settings import get_settings
from tests.test_ui_phase5 import _login, _settled_shot
from tests.test_ui_smoke import browser, page, web_url  # noqa: F401

pytestmark = pytest.mark.ui
API = "http://127.0.0.1:8000"


def _api_login(email: str) -> dict[str, str]:
    r = httpx.post(
        f"{API}/api/auth/login",
        json={"email": email, "password": get_settings().demo_password},
        timeout=30,
    )
    if r.status_code != 200:
        pytest.skip(f"API not reachable or login failed: {r.status_code}")
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _say(hdr: dict[str, str], text: str) -> dict:
    r = httpx.post(
        f"{API}/api/chat/messages", json={"channel": "web", "text": text}, headers=hdr, timeout=60
    )
    assert r.status_code == 200, r.text
    return r.json()["reply"]


def _file_short_notice_leave() -> str:
    """Ravi asks for five working days of earned leave at short notice; Meera must decide."""
    ravi = _api_login("ravi.nair@tbo.example")
    from datetime import date

    start = date.today() + timedelta(days=2)
    while start.weekday() >= 5:
        start += timedelta(days=1)
    ref = secrets.randbelow(900_000) + 100_000
    preview = _say(ravi, f"5 days earned leave from {start.isoformat()} ref {ref}")
    if preview["kind"] != "confirm" or "manager" not in preview["text"]:
        pytest.skip(f"could not file a manager-review leave today: {preview['text'][:120]}")
    done = _say(ravi, "yes")
    assert done["text"].startswith("Sent to Meera Rao, your manager"), done["text"]
    return done["link"].split("request:", 1)[1]


def _unread_badge(pg: Page):
    return pg.get_by_role("navigation", name="Main").get_by_test_id("inbox-unread")


def _wait_for_task(hdr: dict[str, str], run_id: str) -> None:
    """The worker opens the manager's task a moment after the request is filed."""
    for _ in range(60):
        items = httpx.get(f"{API}/api/inbox", headers=hdr, timeout=30).json()["items"]
        if any(i["kind"] == "task" and i["run_id"] == run_id for i in items):
            return
        time.sleep(0.5)
    pytest.fail(
        f"no task for {run_id} reached the manager's inbox in 30 s (is the worker running?)"
    )


def test_sign_in_toast_badge_and_tab_title_follow_the_unread_count(
    page: Page, web_url: str
) -> None:
    run_id = _file_short_notice_leave()
    meera = _api_login("meera.rao@tbo.example")
    _wait_for_task(meera, run_id)
    before = httpx.get(f"{API}/api/inbox/summary", headers=meera, timeout=30).json()["unread"]
    assert before >= 1
    _login(page, web_url, "meera.rao@tbo.example")
    toast = page.get_by_text(re.compile(r"You have \d+ unread items?"))
    toast.wait_for(timeout=15_000)
    assert page.get_by_role("link", name="Open Inbox").is_visible()
    badge = _unread_badge(page)
    expect(badge).to_have_text(str(before) if before <= 99 else "99+")
    assert page.title().startswith(f"({before}) PeopleOS")
    _settled_shot(page, "02_inbox")
    # the row for Ravi's request is unread (bold, dot) and opening it marks it read
    rows = page.get_by_test_id("inbox-row").filter(has_text="Long leave at short notice")
    rows.first.wait_for()
    first = rows.first
    opened_key = first.get_attribute("data-key")
    assert first.get_attribute("data-unread") == "true"
    first.get_by_role("button").first.click()
    detail = page.get_by_test_id("inbox-detail")
    detail.wait_for()
    expect(page.get_by_test_id("waiting-on")).to_have_text("Meera Rao (manager)")
    assert (
        page.get_by_test_id("who-decides").get_by_text("Step 1 of 1").count() == 0
    )  # one approver: no step counter
    assert (
        detail.get_by_text("Asked by").is_visible()
        and detail.get_by_text("Ravi Nair").first.is_visible()
    )
    assert detail.get_by_role("button", name="Delete").is_disabled()
    assert detail.get_by_text("still waiting for you").is_visible()
    _settled_shot(page, "03_inbox_detail")
    expect(badge).to_have_text(str(before - 1)) if before - 1 > 0 else expect(badge).to_have_count(
        0
    )
    title_after = page.title()
    assert (before - 1 == 0 and title_after == "TBO PeopleOS") or title_after.startswith(
        f"({before - 1}) PeopleOS"
    )
    page.get_by_role("button", name="Close").click()
    # read rows sort below unread ones, so find the opened row again by its key
    reopened = page.locator(f'[data-testid="inbox-row"][data-key="{opened_key}"]')
    expect(reopened).to_have_attribute("data-unread", "false")
    assert run_id


def test_requester_sees_waiting_on_and_can_delete_with_the_exact_warning(
    page: Page, web_url: str
) -> None:
    run_id = _file_short_notice_leave()
    _login(page, web_url, "ravi.nair@tbo.example")
    row = page.locator(f'[data-testid="inbox-row"][data-key="request:{run_id}"]')
    row.wait_for()
    expect(row.get_by_test_id("inbox-summary")).to_have_text("Waiting on Meera Rao (manager)")
    row.get_by_role("button").first.click()
    detail = page.get_by_test_id("inbox-detail")
    detail.wait_for()
    expect(page.get_by_test_id("waiting-on")).to_have_text("Meera Rao (manager)")
    assert detail.get_by_text("What happens next").is_visible()
    assert detail.get_by_text("Nothing is approved automatically").is_visible()
    assert detail.get_by_role("link", name="Open full run").is_visible()
    detail.get_by_role("button", name="Delete").click()
    dialog = page.get_by_role("dialog", name="Delete from your inbox?")
    dialog.wait_for()
    expect(dialog).to_contain_text(
        "This removes it from your inbox only. The action itself and its audit record are kept permanently in the database."
    )
    _settled_shot(page, "04_inbox_delete_confirm")
    dialog.get_by_role("button", name="Delete").click()
    page.get_by_text("Removed from your inbox").wait_for()
    expect(row).to_have_count(0)
    page.get_by_role("tab", name=re.compile("^Deleted")).click()
    deleted_row = page.locator(f'[data-testid="inbox-row"][data-key="request:{run_id}"]')
    deleted_row.wait_for()
    deleted_row.get_by_role("button", name="Restore").click()
    page.get_by_text("Restored").first.wait_for()
    expect(deleted_row).to_have_count(0)
    # the Leave page says who it waits on, not a step id
    page.goto(f"{web_url}/leave")
    page.get_by_role("heading", name="Leave", exact=True).wait_for()
    page.get_by_text("Meera Rao (manager)").first.wait_for()
    assert page.get_by_text("manager_review").count() == 0
    _settled_shot(page, "09_leave")


def test_phone_opens_the_item_as_its_own_page(browser, web_url: str) -> None:
    run_id = _file_short_notice_leave()
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="light")
    pg = ctx.new_page()
    try:
        _login(pg, web_url, "ravi.nair@tbo.example")
        row = pg.locator(f'[data-testid="inbox-row"][data-key="request:{run_id}"]')
        row.wait_for()
        _settled_shot(pg, "phone_inbox")
        row.get_by_role("button").first.click()
        pg.wait_for_url(f"**/inbox/request:{run_id}")
        expect(pg.get_by_test_id("waiting-on")).to_have_text("Meera Rao (manager)")
        assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        ctx.close()
