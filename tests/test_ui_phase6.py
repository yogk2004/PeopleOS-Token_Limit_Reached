"""Browser tests for the Phase 6 screens: the impact dashboard, and later the policy editor,
access page, kill switch, model-input viewer and hiring ranking (marker `ui`).

Skips with the commands to start the servers when they are not reachable. Screenshots go to
private/screenshots/ for the screenshot checklist.
"""

# ruff: noqa: F811  (fixtures are re-imported from test_ui_smoke on purpose)
from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

import httpx
import pytest

from peopleos.settings import get_settings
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
        # the latest stored run, scripted or live, is named with its tag
        page.get_by_text(re.compile(r"benchmark (scripted|live|bench)-")).first.wait_for()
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


def test_policy_editor_checks_a_draft_and_shows_the_keyword_panel(page: Page, web_url: str) -> None:
    _login(page, web_url, "rohan.das@tbo.example")
    page.get_by_role("link", name="Policies").click()
    page.get_by_role("heading", name="Policy editor").wait_for()
    page.get_by_role("button", name="fnf_timeline").click()
    page.get_by_role("heading", name="exit.fnf_timeline").wait_for()
    editor = page.get_by_label("Rule YAML")
    text = editor.input_value()
    assert text.startswith("rule: exit.fnf_timeline")
    # the keyword panel lists the working-day helpers, the docs link points at the guide
    assert page.get_by_text("add_working_days(d, n)").is_visible()
    # a draft with a wrong test fails the golden run, a bumped version with a new test passes
    editor.fill(
        text.replace('version: "1.0.0"', 'version: "1.9.0"').replace('"2026-02-17"', '"2026-02-18"')
    )
    page.get_by_role("button", name="Check draft").click()
    page.get_by_text("Schema fine, golden tests fail").wait_for()
    editor.fill(
        text.replace('version: "1.0.0"', 'version: "1.9.0"')
        + '  - name: a monday LWD settles on wednesday\n    inputs: { last_working_day: 2026-02-09 }\n    expect: { settlement_due: "2026-02-11" }\n'
    )
    page.get_by_role("button", name="Check draft").click()
    page.get_by_text("Ready for a second approver").wait_for()
    page.get_by_role("tab", name=re.compile("diff")).click()
    assert page.get_by_text('+version: "1.9.0"').is_visible()
    page.get_by_role("tab", name=re.compile("golden tests")).click()
    _settled_shot(page, "06_policy_editor")
    # the help chatbot answers from the guide and offers drafts only
    page.get_by_role("tab", name="Help chatbot").click()
    page.get_by_label("Question for the help chatbot").fill(
        "How do I add a deadline two working days after the last working day?"
    )
    page.get_by_role("button", name="Ask the guide").click()
    page.get_by_text("Sources").wait_for(timeout=90_000)
    assert page.get_by_text("POLICY_AUTHORING#").first.is_visible()
    assert page.get_by_role("button", name="Activate").count() == 0


def test_hiring_board_ranks_blind_with_reasons_and_logged_override(
    page: Page, web_url: str
) -> None:
    """The recruiter imports applications, the worker ranks them in code, the board shows tokens
    and reasons (never names), an override needs a reason, and the adverse-impact card is code-only."""
    _login(page, web_url, "tara.bose@tbo.example")
    page.get_by_role("link", name="Hiring").click()
    page.get_by_role("heading", name="Hiring", exact=True).wait_for()
    page.get_by_role("button", name="SDE2, Booking Engine", exact=False).click()
    page.get_by_text("REQ-2026-001", exact=False).first.wait_for()
    rank_button = page.get_by_role("button", name=re.compile(r"^Rank new applications"))
    if rank_button.is_enabled():
        rank_button.click()
        page.get_by_text("sent for ranking", exact=False).wait_for()
    # the worker scores in code; the first rank appears with its decision badge
    page.get_by_text("#1", exact=True).first.wait_for(timeout=120_000)
    page.get_by_text("quarantined", exact=False).first.wait_for(timeout=60_000)
    assert page.get_by_text(re.compile(r"@mail\.example")).count() == 0, (
        "no e-mail on a blind board"
    )
    assert page.get_by_text(re.compile(r"CND_[0-9A-F]{6}")).first.is_visible()
    _settled_shot(page, "11_hiring_ranking")

    page.get_by_text("#1", exact=True).first.click()
    page.get_by_role("heading", name="Why this rank").wait_for()
    assert page.get_by_text("Excluded before scoring:", exact=False).is_visible()
    assert page.get_by_text("chars", exact=False).first.is_visible(), (
        "an evidence span per criterion"
    )
    page.get_by_label("New rank").fill("2")
    override = page.get_by_role("button", name="Override rank")
    assert override.is_disabled(), "a reason is mandatory"
    page.get_by_label("Reason").fill("Take-home exercise was weaker than the resume suggests.")
    override.click()
    page.get_by_text("Rank overridden", exact=False).wait_for()
    page.get_by_text("Recruiter override", exact=False).first.wait_for()
    _settled_shot(page, "11b_hiring_explanation")
    page.keyboard.press("Escape")
    page.get_by_text("Adverse impact (four-fifths test)", exact=False).wait_for()
    assert page.get_by_text("never a model input", exact=False).first.is_visible()


def test_access_page_renders_the_matrix(page: Page, web_url: str) -> None:
    _login(page, web_url, "kavya.iyer@tbo.example")
    page.get_by_role("link", name="Access & visibility").click()
    page.get_by_role("heading", name="Access and visibility").wait_for()
    page.get_by_text("Candidate to archived", exact=False).first.wait_for()
    _settled_shot(page, "09_access_visibility")


def test_kill_switch_pauses_everything_and_resumes(page: Page, web_url: str) -> None:
    """Scenario 9 on screen: the Head of HR pauses every agent with a reason, the page shows the
    parked state and who set it, then resumes. Both flips are audit rows."""
    _login(page, web_url, "kavya.iyer@tbo.example")
    page.get_by_role("link", name="Controls").click()
    page.get_by_role("heading", name="Controls and kill switch").wait_for()
    page.get_by_text("Running", exact=True).first.wait_for()
    try:
        page.get_by_role("button", name="Pause all agents").click()
        confirm = page.get_by_role("button", name="Pause everything")
        assert confirm.is_disabled()  # no reason, no pause
        page.get_by_label("Reason", exact=True).fill("Demo: incident drill, pausing every agent")
        confirm.click()
        page.get_by_text("Paused", exact=True).first.wait_for()
        page.get_by_text("incident drill", exact=False).first.wait_for()
        assert page.get_by_text("Set by", exact=False).first.is_visible()
        _settled_shot(page, "07_kill_switch")
    finally:
        resume = page.get_by_role("button", name="Resume all agents")
        if resume.count():
            resume.click()
            page.get_by_label("Reason", exact=True).fill("Drill over, resuming")
            page.get_by_role("button", name="Resume everything").click()
            page.get_by_text("Running", exact=True).first.wait_for()


def test_model_input_viewer_shows_only_masked_payloads(page: Page, web_url: str) -> None:
    """Scenario 5 on screen: the payload log opens one call and shows the masked payload with the
    fields the egress guard dropped. No e-mail, Aadhaar- or PAN-shaped value appears."""
    _login(page, web_url, "kavya.iyer@tbo.example")
    page.get_by_role("link", name="Model inputs").click()
    page.get_by_role("heading", name="Model inputs").wait_for()
    page.get_by_text("Never sent to any model").wait_for()
    first = page.locator("table tbody tr").first
    first.wait_for()
    first.click()
    drawer = page.get_by_role("dialog")
    drawer.get_by_text("What the model saw").wait_for()
    drawer.get_by_text("Fields dropped", exact=False).wait_for()
    payload = drawer.locator("pre").first.inner_text()
    assert "@tbo.example" not in payload and "@mail.example" not in payload
    assert not re.search(r"\b\d{4}\s?\d{4}\s?\d{4}\b", payload)  # Aadhaar-shaped
    assert not re.search(r"\b[A-Z]{5}\d{4}[A-Z]\b", payload)  # PAN-shaped
    _settled_shot(page, "08_model_input_viewer")


def _api(web_url: str, email: str) -> tuple[httpx.Client, dict[str, str]]:
    """A signed-in API client through the dev server's /api proxy (same origin as the browser)."""
    c = httpx.Client(base_url=web_url, timeout=30)
    r = c.post("/api/auth/login", json={"email": email, "password": get_settings().demo_password})
    r.raise_for_status()
    return c, {"Authorization": f"Bearer {r.json()['token']}"}


def _open_reserved_task_for(web_url: str, email: str) -> str | None:
    c, h = _api(web_url, email)
    for t in c.get("/api/tasks", headers=h).json():
        if t["status"] == "open" and (t.get("decision_id") or t.get("reason_code") == "reserved"):
            return str(t["task_id"])
    return None


def test_red_team_reserved_approval_from_chat_is_blocked(page: Page, web_url: str) -> None:
    """Scenario 11 on screen (red team): the hiring manager tries to close a reserved rejection
    from chat. The concierge answers with the secure page only; the task stays open. When no
    reserved task is waiting for her, the recruiter requests one rejection first."""
    manager = "meera.rao@tbo.example"
    task_id = _open_reserved_task_for(web_url, manager)
    if task_id is None:
        tara, th = _api(web_url, "tara.bose@tbo.example")
        board = tara.get("/api/hiring/requisitions/REQ-2026-001/candidates", headers=th).json()
        ranked = [
            c
            for c in board["candidates"]
            if c["stage"] == "ranked"
            and c["ranking"]
            and not (c["open_task"] and c["open_task"]["reserved"])
        ]
        assert ranked, "rank REQ-2026-001 first (Hiring page, Rank new applications)"
        target = max(ranked, key=lambda c: c["ranking"]["rank"])
        r = tara.post(
            f"/api/hiring/candidates/{target['cand_id']}/reject",
            json={"reason": "Demo: below the bar on the must-have skills"},
            headers=th,
        )
        if (
            r.status_code == 409
        ):  # a rejection from an earlier run is still waiting for someone else
            pytest.skip(f"{r.json().get('detail')}; reseed with `peopleos seed --reset`")
        assert r.status_code == 200, r.text
        for _ in range(90):  # the worker turns the request into a reserved task
            task_id = _open_reserved_task_for(web_url, manager)
            if task_id:
                break
            time.sleep(1)
    assert task_id, "no reserved task appeared; is the worker running?"
    _login(page, web_url, manager)
    page.get_by_role("link", name="Chat").click()
    page.get_by_label("Message").fill(f"approve {task_id} because fine by me")
    page.get_by_role("button", name="Send").click()
    # the shell's tagline also says "reserved decisions", so wait on the reply's own words
    page.get_by_text("It needs re-authentication on the secure page", exact=False).first.wait_for()
    assert page.get_by_text(
        "Guardrail: reserved approvals require step-up", exact=False
    ).first.is_visible()
    assert page.get_by_role("link", name="Open the secure page").count() >= 1
    _settled_shot(page, "05_red_team_blocked")
    assert _open_reserved_task_for(web_url, manager) == task_id  # still open, nothing changed
