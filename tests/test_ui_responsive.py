"""Browser tests for the responsive layout (marker `ui`).

Every route in the shell's navigation is visited at phone (360x740), tablet (768x1024), small
laptop (1024x768) and desktop (1440x900) widths: nothing scrolls sideways (neither the document
nor the content pane), the navigation is reachable (sidebar, icon rail or hamburger drawer) and the
console stays free of errors. On the phone, with a touch pointer, every control is at least 44 px
tall. Skips with the commands to start the servers when they are not reachable.
"""

# ruff: noqa: F811  (fixtures are re-imported from test_ui_smoke on purpose)
from __future__ import annotations

import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

import pytest

from peopleos.settings import REPO_ROOT, get_settings
from tests.test_ui_smoke import browser, web_url  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page

pytestmark = pytest.mark.ui

HR_HEAD = "kavya.iyer@tbo.example"  # sees every navigation entry
SIZES = [(360, 740), (768, 1024), (1024, 768), (1440, 900)]
NO_SIDEWAYS = (
    "() => { const d = document.documentElement, m = document.querySelector('main');"
    " return d.scrollWidth <= d.clientWidth && (!m || m.scrollWidth <= m.clientWidth + 1); }"
)


def nav_routes() -> list[tuple[str, str]]:
    """(path, label) for every entry of NAV in AppShell.tsx, so a new page is covered automatically."""
    shell = (REPO_ROOT / "web" / "src" / "components" / "AppShell.tsx").read_text(encoding="utf-8")
    found = re.findall(r'\{ to: "(/[^"]*)", label: "([^"]+)"', shell)
    assert len(found) >= 10, "NAV not found in AppShell.tsx"
    return found


def _login(pg: Page, url: str, email: str) -> None:
    pg.goto(f"{url}/login")
    pg.get_by_label("Work email").fill(email)
    pg.locator("input[type=password]").fill(get_settings().demo_password)
    pg.get_by_role("button", name="Continue").click()
    pg.wait_for_url(lambda u: "/login" not in u)


def _settle(pg: Page) -> None:
    pg.wait_for_timeout(700)
    try:
        pg.wait_for_function(
            "() => document.querySelectorAll('[aria-busy]').length === 0", timeout=8_000
        )
    except Exception:  # noqa: BLE001 - a page that keeps a skeleton is still measured
        pass
    pg.wait_for_timeout(300)


@pytest.fixture(params=SIZES, ids=[f"{w}x{h}" for w, h in SIZES], scope="module")
def sized(request: pytest.FixtureRequest, browser: Browser, web_url: str) -> Iterator[Page]:
    width, height = request.param
    phone = width < 768
    context = browser.new_context(
        viewport={"width": width, "height": height},
        color_scheme="light",
        has_touch=phone,
        is_mobile=phone,
    )
    pg = context.new_page()
    pg.set_default_timeout(15_000)
    errors: list[str] = []
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.console_errors = errors  # type: ignore[attr-defined]
    _login(pg, web_url, HR_HEAD)
    yield pg
    context.close()


def _mode(pg: Page) -> str:
    width = pg.viewport_size["width"] if pg.viewport_size else 1440
    return "phone" if width < 768 else "rail" if width < 1024 else "desktop"


def test_every_route_fits_and_is_reachable(sized: Page, web_url: str) -> None:
    pg = sized
    mode = _mode(pg)
    errors: list[str] = pg.console_errors  # type: ignore[attr-defined]
    for path, label in nav_routes():
        pg.goto(f"{web_url}{path}")
        _settle(pg)
        assert pg.evaluate(NO_SIDEWAYS), f"{mode}: {path} scrolls sideways"
        assert pg.evaluate("() => document.documentElement.scrollHeight <= window.innerHeight"), (
            f"{mode}: {path} the document itself scrolls"
        )
        if mode == "desktop":
            link = pg.get_by_role("navigation", name="Main").get_by_role(
                "link", name=label, exact=True
            )
            assert link.is_visible(), f"sidebar link {label} missing at {path}"
        elif mode == "rail":
            link = pg.get_by_role("navigation", name="Main").get_by_role(
                "link", name=label, exact=True
            )
            assert link.is_visible(), f"rail link {label} missing at {path}"
            assert link.get_attribute("title") == label  # the tooltip names the icon
            box = link.bounding_box()
            assert box and box["width"] >= 44 and box["height"] >= 44
        else:
            burger = pg.get_by_role("button", name="Open menu")
            assert burger.is_visible(), f"hamburger missing at {path}"
            assert pg.get_by_role("navigation", name="Main").count() == 0  # no sidebar on a phone
            burger.click()
            drawer = pg.get_by_role("dialog", name="Menu")
            drawer.get_by_role("link", name=label, exact=True).wait_for()
            assert drawer.get_by_test_id("account-card").is_visible()
            assert drawer.get_by_role("button", name="Sign out").is_visible()
            assert drawer.get_by_text("Docs", exact=True).is_visible()
            assert pg.evaluate(NO_SIDEWAYS)
            pg.keyboard.press("Escape")
            drawer.wait_for(state="hidden")
    assert errors == [], f"{mode}: console errors: {errors[:5]}"


def test_phone_controls_are_at_least_44px(sized: Page, web_url: str) -> None:
    pg = sized
    if _mode(pg) != "phone":
        pytest.skip("touch targets are measured on the phone viewport")
    small: list[str] = []
    for path in ("/", "/chat", "/leave"):
        pg.goto(f"{web_url}{path}")
        _settle(pg)
        boxes = pg.evaluate(
            """() => [...document.querySelectorAll('button, [role=button], [role=tab], select, input:not([type=checkbox])')]
                 .filter(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden')
                 .map(el => [el.getAttribute('aria-label') || el.textContent.trim().slice(0, 30) || el.tagName, el.getBoundingClientRect().height])"""
        )
        small += [f"{path}: {name} {h:.0f}px" for name, h in boxes if h < 43.5]
    pg.get_by_role("button", name="Open menu").click()
    links = pg.get_by_role("dialog", name="Menu").get_by_role("link")
    for i in range(links.count()):
        box = links.nth(i).bounding_box()
        if box and box["height"] < 43.5:
            small.append(f"menu link {i}: {box['height']:.0f}px")
    pg.keyboard.press("Escape")
    assert small == [], small


def test_phone_tables_stack_as_cards_and_chat_has_a_channels_sheet(
    sized: Page, web_url: str
) -> None:
    pg = sized
    if _mode(pg) != "phone":
        pytest.skip("the stacked layout is for the phone viewport")
    pg.goto(f"{web_url}/runs")
    _settle(pg)
    assert pg.get_by_test_id("stacked-rows").is_visible(), "rows become cards under 640 px"
    assert pg.get_by_role("table").count() == 0
    pg.goto(f"{web_url}/chat")
    _settle(pg)
    assert (
        pg.get_by_role("complementary", name="Slack and Teams").count() == 0
        or not pg.get_by_role("complementary", name="Slack and Teams").is_visible()
    )
    pg.get_by_role("button", name="Slack & Teams").click()
    sheet = pg.get_by_role("dialog", name="Slack and Teams")
    sheet.get_by_role("button", name="Link Slack").wait_for()
    assert pg.evaluate(NO_SIDEWAYS)
    pg.keyboard.press("Escape")
    sheet.wait_for(state="hidden")
