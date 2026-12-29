"""Chat history in the browser: a visit is one conversation; leaving Chat ends it, coming back
starts an empty one, and the old one is readable under History.

Needs the stack running on 127.0.0.1 (api, worker, mocks, web); see tests/test_ui_smoke.py."""

# ruff: noqa: F811  (fixtures are re-imported from test_ui_smoke on purpose)
from __future__ import annotations

import time
from typing import TYPE_CHECKING

import pytest

from tests.test_ui_phase5 import _login, _settled_shot
from tests.test_ui_smoke import browser, page, web_url  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = pytest.mark.ui


def test_leaving_chat_files_the_conversation_under_history(page: Page, web_url: str) -> None:
    _login(page, web_url, "ravi.nair@tbo.example")
    page.goto(f"{web_url}/chat")
    page.get_by_test_id("chat-messages").wait_for()
    marker = f"help {int(time.time()) % 1_000_000}"  # a unique first message names the conversation
    page.get_by_label("Message").fill(marker)
    page.get_by_role("button", name="Send").click()
    page.locator('[data-message="out"]').last.wait_for()
    assert page.locator('[data-message="in"]').last.inner_text().startswith(marker)

    # leave for the Inbox: the conversation closes a moment later
    page.get_by_role("link", name="Inbox", exact=True).first.click()
    page.get_by_role("heading", name="Inbox").wait_for()
    page.wait_for_timeout(1_200)

    # back in Chat: a fresh, empty conversation
    page.goto(f"{web_url}/chat")
    page.get_by_text("Say hello").wait_for()
    assert page.locator("[data-message]").count() == 0

    # the earlier one is under History, read-only, with "Start new chat"
    page.get_by_role("tab", name="History").click()
    page.get_by_test_id("chat-history").wait_for()
    row = page.get_by_role("button", name=f"Open conversation: {marker}")
    row.wait_for()
    assert "2 messages" in row.inner_text()
    _settled_shot(page, "chat_history_list")
    row.click()
    transcript = page.get_by_test_id("chat-transcript")
    transcript.wait_for()
    transcript.get_by_text(marker).wait_for()
    transcript.get_by_text("I can help with").wait_for()
    assert page.get_by_text("closed", exact=True).first.is_visible()
    _settled_shot(page, "chat_history_transcript")
    page.get_by_role("button", name="Start new chat").click()
    page.get_by_text("Say hello").wait_for()
    assert page.get_by_role("tab", name="Chat").get_attribute("aria-selected") == "true"
