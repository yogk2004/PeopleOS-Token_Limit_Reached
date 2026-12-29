"""Browser smoke test for the web app (marker `ui`).

Runs only when a dev server and the API are reachable; otherwise it skips with the exact
commands to start them. It signs in as the seeded Head of HR with DEMO_PASSWORD from .env
(never printed), checks the inbox and the design-system page, flips the theme and stores
screenshots under private/screenshots/ (gitignored) for the screenshot checklist.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest

from peopleos.settings import REPO_ROOT, get_settings

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page

pytestmark = pytest.mark.ui

WEB_URL = os.environ.get("PEOPLEOS_WEB_URL", "http://127.0.0.1:5173")
SHOTS = REPO_ROOT / "private" / "screenshots"


def _reachable(url: str) -> bool:
    try:
        return httpx.get(url, timeout=3.0).status_code < 500
    except httpx.HTTPError:
        return False


@pytest.fixture(scope="module")
def web_url() -> str:
    if not _reachable(WEB_URL):
        pytest.skip(f"web app not reachable at {WEB_URL}; start it with `peopleos run web`")
    if not _reachable(f"{WEB_URL}/api/health"):
        pytest.skip("API not reachable through the web proxy; start it with `peopleos run api`")
    return WEB_URL


@pytest.fixture(scope="module")
def browser(web_url: str) -> Iterator[Browser]:
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # browser binaries missing
            pytest.skip(
                f"chromium not installed for Playwright; run `uv run playwright install chromium` ({str(exc)[:80]})"
            )
        yield b
        b.close()


@pytest.fixture(scope="module")
def page(browser: Browser) -> Iterator[Page]:
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="light")
    pg = context.new_page()
    pg.set_default_timeout(15_000)
    yield pg
    context.close()


def _shot(page: Page, name: str) -> Path:
    SHOTS.mkdir(parents=True, exist_ok=True)
    out = SHOTS / f"{name}.png"
    page.screenshot(path=str(out), full_page=True)
    return out


def test_login_lands_on_inbox(page: Page, web_url: str) -> None:
    page.goto(f"{web_url}/login")
    assert page.title() == "TBO PeopleOS"
    page.get_by_label("Work email").fill("kavya.iyer@tbo.example")
    page.locator("input[type=password]").fill(get_settings().demo_password)
    _shot(page, "01_login")
    page.get_by_role("button", name="Continue").click()
    page.get_by_role("heading", name="Inbox").wait_for()
    assert page.get_by_text("Kavya Iyer").first.is_visible()
    # the mail-style folders render: Inbox, Completed and Deleted
    assert page.get_by_role("tab", name=re.compile("^Completed")).is_visible()
    assert page.get_by_role("tab", name=re.compile("^Deleted")).is_visible()
    _shot(page, "02_inbox")


def test_fonts_are_self_hosted(page: Page) -> None:
    loaded = page.evaluate(
        """async () => { await document.fonts.ready;
            return ["Fraunces Variable", "Manrope Variable", "JetBrains Mono Variable"]
              .map(f => [f, document.fonts.check(`16px "${f}"`)]); }"""
    )
    assert all(ok for _, ok in loaded), loaded
    # nothing is fetched from a third-party font host
    hosts = page.evaluate(
        "() => performance.getEntriesByType('resource').map(e => new URL(e.name).host)"
    )
    assert all(h.startswith("127.0.0.1") for h in hosts), set(hosts)


def test_design_system_and_theme_toggle(page: Page, web_url: str) -> None:
    page.goto(f"{web_url}/design-system")
    page.get_by_role("heading", name="One palette, three typefaces, one easing").wait_for()
    for section in ("Typography", "Palette", "Buttons", "Approval card", "Data table", "Timeline"):
        assert page.get_by_role("heading", name=section, exact=True).is_visible(), section
    before = page.evaluate("document.documentElement.dataset.theme")
    _shot(page, "03_design_system_light" if before != "dark" else "03_design_system_dark")
    page.get_by_role("button", name="Switch to").click()
    after = page.evaluate("document.documentElement.dataset.theme")
    assert after != before and after in ("light", "dark")
    assert page.evaluate("localStorage.getItem('peopleos.theme')") == after
    _shot(page, "04_design_system_dark" if after == "dark" else "04_design_system_light")
    # the approval card refuses to submit without a reason (no silent approvals)
    page.get_by_role("button", name="Approve").click()
    assert page.get_by_role("alert").filter(has_text="A reason is required").is_visible()
    if after == "dark":  # restore the light theme for the next run
        page.get_by_role("button", name="Switch to").click()


def test_unauthenticated_redirects_to_login(browser: Browser, web_url: str) -> None:
    pg = browser.new_page()
    pg.goto(f"{web_url}/design-system")
    pg.wait_for_url("**/login")
    assert "/login" in pg.url
    pg.close()
