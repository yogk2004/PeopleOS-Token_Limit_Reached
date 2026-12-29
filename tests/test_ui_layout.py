"""Browser tests for the app shell's layout (marker `ui`).

The shell is exactly one viewport tall: the header and the sidebar never move, the account card
at the foot of the sidebar is always visible, only the content pane scrolls on list pages, and on
the Chat page only the message list scrolls while the composer stays pinned. Skips with the
commands to start the servers when they are not reachable.
"""

# ruff: noqa: F811  (fixtures are re-imported from test_ui_smoke on purpose)
from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

import httpx
import pytest

from peopleos.settings import get_settings
from tests.test_ui_phase5 import _login
from tests.test_ui_smoke import browser, page, web_url  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = pytest.mark.ui

EMPLOYEE = "ravi.nair@tbo.example"
HR_HEAD = "kavya.iyer@tbo.example"
PAGE_FITS = (
    "() => document.documentElement.scrollHeight <= window.innerHeight"
    " && document.documentElement.scrollWidth <= window.innerWidth"
)
AT_END = "el => el.scrollTop + el.clientHeight >= el.scrollHeight - 2"


def _token(web_url: str, email: str) -> str:
    r = httpx.post(
        f"{web_url}/api/auth/login",
        json={"email": email, "password": get_settings().demo_password},
        timeout=10.0,
    )
    r.raise_for_status()
    return str(r.json()["token"])


def _say(web_url: str, token: str, text: str) -> dict[str, object]:
    """Send one chat message through the API and return the reply, waiting out the concierge's
    limit of 20 messages a minute per person instead of silently losing a message to it."""
    for _ in range(40):
        r = httpx.post(
            f"{web_url}/api/chat/messages",
            json={"text": text, "channel": "web"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
        )
        r.raise_for_status()
        reply = r.json()["reply"]
        if not str(reply["text"]).startswith("Too many messages"):
            return dict(reply)
        time.sleep(3)
    raise AssertionError("the chat kept refusing messages for two minutes")


def _fresh_conversation(web_url: str, token: str) -> None:
    """Close the person's active web conversation so the messages seeded next start a new one
    that no browser page from an earlier test can still close on its way out."""
    headers = {"Authorization": f"Bearer {token}"}
    r = httpx.get(f"{web_url}/api/chat/conversations", headers=headers, timeout=10.0)
    r.raise_for_status()
    for c in r.json()["conversations"]:
        if c["status"] == "active" and c["channel"] == "web":
            httpx.post(
                f"{web_url}/api/chat/conversations/{c['id']}/close", headers=headers, timeout=10.0
            ).raise_for_status()


def _inside_viewport(pg: Page, selector: str) -> None:
    box = pg.locator(selector).first.bounding_box()
    assert box is not None, f"{selector} is not rendered"
    width, height = pg.evaluate("() => [window.innerWidth, window.innerHeight]")
    assert box["y"] >= 0 and box["y"] + box["height"] <= height + 0.5, (selector, box, height)
    assert box["x"] >= 0 and box["x"] + box["width"] <= width + 0.5, (selector, box, width)


def test_chat_message_list_scrolls_but_the_page_does_not(page: Page, web_url: str) -> None:
    token = _token(web_url, EMPLOYEE)
    _fresh_conversation(web_url, token)
    for _ in range(10):  # 10 questions and 10 answers: 20 rows, far more than one screen
        _say(web_url, token, "help")
    _login(page, web_url, EMPLOYEE)
    page.goto(f"{web_url}/chat")
    page.get_by_role("heading", name="Chat").wait_for()
    page.wait_for_function(
        "() => document.querySelectorAll('[data-testid=chat-messages] [data-message]').length >= 20"
    )
    page.wait_for_timeout(400)
    assert page.evaluate(PAGE_FITS), "the document itself must not scroll"
    main = page.locator("main")
    assert main.evaluate("el => el.scrollHeight <= el.clientHeight + 1"), (
        "the content pane does not scroll on the chat page"
    )
    pane = page.get_by_test_id("chat-messages")
    size = pane.evaluate("el => ({ sh: el.scrollHeight, ch: el.clientHeight, st: el.scrollTop })")
    assert size["sh"] > size["ch"], size  # the list is the scrolling part
    assert size["st"] + size["ch"] >= size["sh"] - 2, size  # it opened at the latest message
    _inside_viewport(page, "[aria-label=Message]")  # the composer is pinned and visible

    # scrolled up, two polls later the position is unchanged
    pane.evaluate("el => { el.scrollTop = 0 }")
    page.wait_for_timeout(6_500)
    assert pane.evaluate("el => el.scrollTop") < 5

    # a message arriving meanwhile does not move the list; a button offers to jump
    _say(web_url, token, "help")
    jump = page.get_by_role("button", name=re.compile("Jump to latest"))
    jump.wait_for(timeout=10_000)
    assert pane.evaluate("el => el.scrollTop") < 5
    jump.click()
    page.wait_for_function(AT_END, arg=pane.element_handle())
    jump.wait_for(state="hidden", timeout=5_000)  # back at the end, the offer goes away
    assert page.evaluate(PAGE_FITS)


@pytest.mark.parametrize("path", ["/", "/chat", "/runs"])
def test_account_card_is_always_inside_the_viewport(page: Page, web_url: str, path: str) -> None:
    _login(page, web_url, HR_HEAD)  # the head of HR has the longest navigation
    page.goto(f"{web_url}{path}")
    page.wait_for_timeout(800)
    assert page.evaluate(PAGE_FITS)
    _inside_viewport(page, "[data-testid=account-card]")
    _inside_viewport(page, "header")
    # on a short window the navigation scrolls and the footer still stays visible
    page.set_viewport_size({"width": 1280, "height": 560})
    page.wait_for_timeout(300)
    try:
        assert page.evaluate(PAGE_FITS)
        _inside_viewport(page, "[data-testid=account-card]")
        nav = page.get_by_role("navigation", name="Main")
        assert nav.evaluate("el => el.scrollHeight > el.clientHeight"), (
            "the navigation, not the shell, scrolls when the window is short"
        )
    finally:
        page.set_viewport_size({"width": 1440, "height": 900})


def test_header_and_table_header_stay_put_when_the_content_pane_scrolls(
    page: Page, web_url: str
) -> None:
    _login(page, web_url, HR_HEAD)
    page.goto(f"{web_url}/runs")
    page.get_by_role("heading", name="Runs").wait_for()
    page.get_by_role("columnheader").first.wait_for()
    page.wait_for_timeout(500)
    header_before = page.locator("header").first.bounding_box()
    main = page.locator("main")
    main_top = main.bounding_box()
    assert header_before is not None and main_top is not None
    main.evaluate("el => { el.scrollTop = el.scrollHeight }")
    page.wait_for_timeout(300)
    assert page.locator("header").first.bounding_box() == header_before
    _inside_viewport(page, "[data-testid=account-card]")
    assert page.evaluate(PAGE_FITS)
    if main.evaluate("el => el.scrollHeight > el.clientHeight + 1"):
        th = page.get_by_role("columnheader").first.bounding_box()
        assert th is not None and th["y"] >= main_top["y"] - 1, (th, main_top)
