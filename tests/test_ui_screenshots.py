"""The screenshot walk behind the README "Product tour" and the User guide (marker `ui`).

It runs against the live stack and photographs every documented screen with synthetic data.
The command sequence that produced the images in docs/screenshots/:

    uv run peopleos seed --reset                       # fresh synthetic company
    uv run peopleos run api                            # terminal 1, 127.0.0.1:8000
    uv run peopleos run worker                         # terminal 2
    uv run peopleos run mocks                          # terminal 3, 127.0.0.1:8100
    uv run peopleos run web                            # terminal 4, 127.0.0.1:5173
    uv run pytest tests/test_ui_screenshots.py -m ui -p no:cacheprovider

The first test files the scenario data as the demo people (Ravi's earned leave at short notice
that Meera must decide, a casual leave the rule approves, Asha's resignation, Priya's onboarding
journey); the others sign in and take the shots in file order. Desktop shots are 1440 px wide
and 900 to 1200 px tall (never a full-page capture), phone shots 390x844; light theme except
one dark shot. Every image lands under a fixed lower-case name, is kept under 400 KB and is
listed in private/screenshots/screenshot_manifest.json. No password or key is ever typed where a
shot could show it: the sign-in shot has an empty password field, the key dialog is empty.
"""

# ruff: noqa: F811  (fixtures are re-imported from test_ui_smoke on purpose)
from __future__ import annotations

import json
import re
import secrets
import struct
import time
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import yaml

from peopleos.kernel.pii.patterns import verhoeff_valid
from peopleos.settings import REPO_ROOT, get_settings
from tests.test_ui_phase5 import _login
from tests.test_ui_smoke import browser, page, web_url  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Locator, Page

pytestmark = pytest.mark.ui

API = "http://127.0.0.1:8000"
OUT = REPO_ROOT / "docs" / "screenshots"
MANIFEST_PATH = REPO_ROOT / "private" / "screenshots" / "screenshot_manifest.json"
DESKTOP = 1440
PHONE = {"width": 390, "height": 844}
MAX_BYTES = 400_000
MAX_HEIGHT = 1300

RAVI = "ravi.nair@tbo.example"
ASHA = "asha.pillai@tbo.example"
MEERA = "meera.rao@tbo.example"
KAVYA = "kavya.iyer@tbo.example"
PRIYA = "priya.sharma@tbo.example"
TARA = "tara.bose@tbo.example"

PLANNED = [
    "sign_in",
    "inbox_unread",
    "inbox_item_waiting_on_manager",
    "inbox_delete_confirmation",
    "inbox_completed",
    "inbox_deleted",
    "chat_thread",
    "chat_history",
    "chat_explain_links",
    "leave_waiting_on",
    "onboarding_human_review",
    "resignation_approval_step_up",
    "chat_red_team_blocked",
    "policy_editor",
    "kill_switch",
    "model_inputs_routing",
    "models_machine_local",
    "models_hosted_masked_key",
    "models_cost_performance",
    "access_visibility",
    "impact_dashboard",
    "hiring_ranking",
    "hiring_explanation",
    "people_masked",
    "run_detail_timeline",
    "dark_mode_inbox",
    "phone_nav_drawer",
    "phone_inbox",
    "phone_chat",
]

MANIFEST: dict[str, dict[str, Any]] = {}
STATE: dict[str, str] = {}  # ids the scenario test leaves for the later tests (file order)


# ---- API helpers ----------------------------------------------------------------------------
def _api_login(email: str) -> dict[str, str]:
    r = httpx.post(
        f"{API}/api/auth/login",
        json={"email": email, "password": get_settings().demo_password},
        timeout=30,
    )
    if r.status_code != 200:
        pytest.skip(f"API not reachable or login failed: {r.status_code}")
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _say(hdr: dict[str, str], text: str) -> dict[str, Any]:
    r = httpx.post(
        f"{API}/api/chat/messages", json={"channel": "web", "text": text}, headers=hdr, timeout=90
    )
    assert r.status_code == 200, r.text
    return r.json()["reply"]


def _holidays() -> set[date]:
    path = REPO_ROOT / "companies" / "tbo" / "holidays.yaml"
    return {h["date"] for h in yaml.safe_load(path.read_text(encoding="utf-8"))["holidays"]}


def _next_working_day(d: date) -> date:
    holidays = _holidays()
    while d.weekday() >= 5 or d in holidays:
        d += timedelta(days=1)
    return d


def _next_monday(d: date, weeks_ahead: int) -> date:
    """A Monday about `weeks_ahead` weeks out whose week has no public holiday, so the working-day
    count never depends on the date the walk runs."""
    base = d + timedelta(days=7 * weeks_ahead)
    monday = base + timedelta(days=(7 - base.weekday()) % 7 or 7)
    holidays = _holidays()
    while any(monday + timedelta(days=i) in holidays for i in range(5)):
        monday += timedelta(days=7)
    return monday


def _need(key: str) -> str:
    if key not in STATE:
        pytest.fail(f"scenario data missing ({key}); the first test of this module must pass")
    return STATE[key]


def _run_id_from(link: str) -> str:
    return link.split("request:", 1)[1].split("?")[0]


def _file_manager_review_leave() -> str:
    """Ravi asks for five days of earned leave at short notice: Meera must decide."""
    ravi = _api_login(RAVI)
    start = _next_working_day(date.today() + timedelta(days=2))
    ref = secrets.randbelow(900_000) + 100_000
    preview = _say(ravi, f"5 days earned leave from {start.isoformat()} ref {ref}")
    assert preview["kind"] == "confirm" and "manager" in preview["text"], preview["text"]
    done = _say(ravi, "yes")
    assert done["text"].startswith("Sent to Meera Rao, your manager"), done["text"]
    return _run_id_from(done["link"])


def _file_rule_approved_leave() -> str:
    """One day of casual leave well ahead: within entitlement, the rule decides, nobody approves."""
    ravi = _api_login(RAVI)
    monday = _next_monday(date.today(), 3)
    ref = secrets.randbelow(900_000) + 100_000
    preview = _say(ravi, f"1 day casual leave from {monday.isoformat()} ref {ref}")
    assert preview["kind"] == "confirm", preview["text"]
    done = _say(ravi, "yes")
    assert done["text"].startswith("Submitted."), done["text"]
    return _run_id_from(done["link"])


def _file_resignation() -> str:
    asha = _api_login(ASHA)
    r = httpx.post(
        f"{API}/api/exit/resign",
        json={"reason_category": "personal", "note": "Moving to another city with my family."},
        headers=asha,
        timeout=60,
    )
    assert r.status_code == 200, r.text
    (run_id,) = r.json()["started_runs"]
    return str(run_id)


def _inbox(hdr: dict[str, str], folder: str = "inbox") -> list[dict[str, Any]]:
    r = httpx.get(f"{API}/api/inbox", params={"folder": folder}, headers=hdr, timeout=30)
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


def _wait_task_for(hdr: dict[str, str], run_id: str, timeout: float = 180) -> str:
    """The worker opens the approver's task a little after the request is filed; return its key."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for i in _inbox(hdr):
            if i["kind"] == "task" and i.get("run_id") == run_id:
                return str(i["key"])
        time.sleep(1)
    pytest.fail(
        f"no task for {run_id} reached the inbox in {timeout:.0f} s (is the worker running?)"
    )


def _wait_run_state(
    hdr: dict[str, str], run_id: str, states: set[str], timeout: float = 120
) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = httpx.get(f"{API}/api/runs/{run_id}", headers=hdr, timeout=30)
        if r.status_code == 200 and r.json()["run"]["state"] in states:
            return
        time.sleep(1)
    pytest.fail(f"run {run_id} did not reach {states} in {timeout:.0f} s")


def _steps(hdr: dict[str, str], run_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    r = httpx.get(f"{API}/api/runs/{run_id}", headers=hdr, timeout=30)
    assert r.status_code == 200, r.text
    d = r.json()
    return d["run"], d["steps"]


def _priya() -> dict[str, Any]:
    """The preboarding joiner's record: the last four digits her documents must end with."""
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(get_settings().db_admin_url, row_factory=dict_row) as conn:
        row = conn.execute(
            """select e.emp_id, p.first_name, p.last_name, p.pan_last4, p.aadhaar_last4, p.bank_last4
                 from employment e join person p on p.person_id = e.person_id
                 join user_account u on u.emp_id = e.emp_id and u.kind = 'human'
                where u.email = %s and e.valid_to is null""",
            (PRIYA,),
        ).fetchone()
    assert row is not None, "the seed has no preboarding joiner; run `peopleos seed --reset`"
    return dict(row)


def _aadhaar_ending(last4: str) -> str:
    for prefix in range(20_000_000, 20_001_000):
        num = f"{prefix}{last4}"
        if verhoeff_valid(num):
            return num
    raise AssertionError("no Verhoeff-valid number ends with the stored digits")


def _docs(person: dict[str, Any]) -> list[dict[str, Any]]:
    """Synthetic documents whose identifiers end with the digits on file (never stored raw)."""
    name = f"{person['first_name']} {person['last_name']}"
    pan = "ABCDE1" + person["pan_last4"]
    aadhaar = _aadhaar_ending(person["aadhaar_last4"])
    bank = "1122334455" + person["bank_last4"]
    return [
        {
            "doc_type": "relieving_letter",
            "text": f"Globex Travel Pvt Ltd relieves {name} of all duties with effect from 1 Dec 2026.",
            "issuer": "Globex Travel Pvt Ltd",
            "issued_on": "2026-12-01",
        },
        {
            "doc_type": "address_proof",
            "text": f"Electricity bill. Consumer: {name}. 12 Lake View Road, Sector 29, Gurugram.",
            "issuer": "DHBVN",
        },
        {
            "doc_type": "pan_card",
            "text": f"INCOME TAX DEPARTMENT GOVT OF INDIA {name} Permanent Account Number {pan}",
        },
        {"doc_type": "aadhaar", "text": f"Government of India {name} DOB 12/04/1996 {aadhaar}"},
        {
            "doc_type": "bank_proof",
            "text": f"HDFC Bank statement for {name}. Account No {bank} IFSC HDFC0001234",
        },
    ]


def _start_onboarding() -> tuple[str, str]:
    """Start Priya's journey and hand in her documents once the run waits for them."""
    kavya = _api_login(KAVYA)
    person = _priya()
    emp_id = str(person["emp_id"])
    r = httpx.post(
        f"{API}/api/onboarding/start",
        json={"emp_id": emp_id, "candidate_notice_days": 0},
        headers=kavya,
        timeout=60,
    )
    assert r.status_code == 200, r.text
    (run_id,) = r.json()["started_runs"]
    deadline = time.time() + 120
    while time.time() < deadline:
        _, steps = _steps(kavya, run_id)
        if any(s["step_id"] == "await_docs" and s["state"] == "waiting" for s in steps):
            break
        time.sleep(1)
    else:
        pytest.fail("the onboarding run never reached the document wait; is the worker running?")
    priya = _api_login(PRIYA)
    r = httpx.post(
        f"{API}/api/onboarding/{emp_id}/documents",
        json={"documents": _docs(person), "consent": True},
        headers=priya,
        timeout=60,
    )
    assert r.status_code == 200, r.text
    return str(run_id), emp_id


def _park_onboarding_on_a_human(run_id: str, emp_id: str, timeout: float = 300) -> str:
    """Wait until a step of the journey is in a person's hands (document review by the HR business
    partner, an exception, or the manager's buddy confirmation); HR marks the joiner ready when
    the run only waits for that event."""
    kavya = _api_login(KAVYA)
    readied = False
    deadline = time.time() + timeout
    while time.time() < deadline:
        run, steps = _steps(kavya, run_id)
        human = [s["step_id"] for s in steps if s["state"] == "human"]
        if human:
            return human[0]
        if run["state"] in ("completed", "failed", "cancelled"):
            pytest.fail(f"onboarding run {run_id} ended as {run['state']} without a human step")
        if not readied and any(
            s["step_id"] == "ready_wait" and s["state"] == "waiting" for s in steps
        ):
            r = httpx.post(f"{API}/api/onboarding/{emp_id}/ready", headers=kavya, timeout=60)
            assert r.status_code == 200, r.text
            readied = True
        time.sleep(2)
    pytest.fail(f"onboarding run {run_id} reached no human step in {timeout:.0f} s")


# ---- browser helpers --------------------------------------------------------------------------
def _settle(pg: Page) -> None:
    """Let the staggered fade-ins finish and every skeleton resolve before a capture."""
    pg.wait_for_timeout(900)
    try:
        pg.locator(".skeleton").first.wait_for(state="hidden", timeout=10_000)
    except Exception:  # no skeleton on this screen
        pass
    pg.evaluate("document.fonts.ready")
    pg.wait_for_timeout(300)


def _png_size(path: Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    return struct.unpack(">II", head[16:24])


def _shrink(path: Path) -> bool:
    """Keep a PNG under the size cap: 256 colours keep the text crisp at a third of the bytes."""
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - Pillow is present in the dev environment
        return False
    with Image.open(path) as im:
        im.convert("RGB").quantize(colors=256).save(path, optimize=True)
    return True


def _clear_toasts(pg: Page, timeout: float = 12.0) -> None:
    """Toasts dismiss themselves after five to nine seconds; wait them out so they do not sit on
    top of the content (the sign-in toast is kept only where it is the subject)."""
    toasts = pg.locator("div[aria-live='polite'].fixed > div")
    deadline = time.time() + timeout
    while time.time() < deadline and toasts.count():
        pg.wait_for_timeout(250)


def _shot(pg: Page, name: str, *, who: str, shows: str, keep_toasts: bool = False) -> Path:
    assert name in PLANNED, f"{name} is not in the plan"
    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / f"{name}.png"
    if not keep_toasts:
        _clear_toasts(pg)
    _settle(pg)
    vp = pg.viewport_size or {"width": DESKTOP, "height": 900}
    assert vp["height"] <= MAX_HEIGHT, "a viewport taller than 1300 px is never captured"
    pg.screenshot(path=str(out), full_page=False)
    quantized = out.stat().st_size > MAX_BYTES and _shrink(out)
    width, height = _png_size(out)
    MANIFEST[name] = {
        "file": f"docs/screenshots/{name}.png",
        "viewport": f"{vp['width']}x{vp['height']}",
        "signed_in_as": who,
        "shows": shows,
        "width": width,
        "height": height,
        "bytes": out.stat().st_size,
        "quantized": bool(quantized),
        "taken": date.today().isoformat(),
    }
    return out


def _viewport(pg: Page, height: int) -> None:
    pg.set_viewport_size({"width": DESKTOP, "height": height})
    pg.wait_for_timeout(300)


def _scroll_to(pg: Page, target: Locator) -> None:
    """Scroll the content pane so the element starts at the top (only <main> scrolls)."""
    target.wait_for()
    target.evaluate("el => el.scrollIntoView({block: 'start', behavior: 'instant'})")
    pg.wait_for_timeout(400)


def _open_row(pg: Page, key: str) -> Locator:
    row = pg.locator(f'[data-testid="inbox-row"][data-key="{key}"]')
    row.wait_for()
    row.get_by_role("button").first.click()
    detail = pg.get_by_test_id("inbox-detail")
    detail.wait_for()
    detail.get_by_test_id("waiting-on").wait_for()
    return detail


def _close_drawer(pg: Page) -> None:
    pg.get_by_role("dialog", name="Inbox item").get_by_role("button", name="Close").click()
    pg.get_by_test_id("inbox-detail").wait_for(state="hidden")


def _chat_send(pg: Page, text: str, wait_for: str | re.Pattern[str], timeout: int = 60_000) -> None:
    pg.get_by_label("Message").fill(text)
    pg.get_by_role("button", name="Send").click()
    pg.get_by_text(wait_for).last.wait_for(timeout=timeout)


# ---- 1. the scenario data ----------------------------------------------------------------------
def _discover_scenario() -> None:
    """Reuse what an earlier run of this module left behind, so the walk can be repeated or run
    one test at a time without a reseed; anything missing is filed afresh by the first test."""
    meera = _api_login(MEERA)
    for i in _inbox(meera):
        if i["kind"] != "task" or not i.get("run_id") or not i.get("needs_my_decision"):
            continue
        if i.get("workflow_id") == "leave.v1" and "leave_task_key" not in STATE:
            STATE["leave_task_key"], STATE["leave_manager_run"] = i["key"], i["run_id"]
        if i.get("workflow_id") == "exit.v1" and i.get("reserved") and "exit_task_key" not in STATE:
            STATE["exit_task_key"], STATE["exit_run"] = i["key"], i["run_id"]
    ravi = _api_login(RAVI)
    r = httpx.get(f"{API}/api/leave/requests", headers=ravi, timeout=30)
    for row in r.json().get("requests", []) if r.status_code == 200 else []:
        if row["state"] == "completed" and row.get("decision") == "auto_approve_by_rule":
            STATE.setdefault("leave_rule_run", row["run_id"])
    kavya = _api_login(KAVYA)
    r = httpx.get(f"{API}/api/onboarding/journeys", headers=kavya, timeout=30)
    for j in r.json().get("runs", []) if r.status_code == 200 else []:
        if j["state"] == "waiting" and "onboarding_run" not in STATE:
            _, steps = _steps(kavya, j["run_id"])
            human = [s["step_id"] for s in steps if s["state"] == "human"]
            if human:
                STATE["onboarding_run"], STATE["onboarding_human_step"] = j["run_id"], human[0]


def test_01_scenario_data_is_filed(web_url: str) -> None:
    """Ravi's two leave requests, Asha's resignation and Priya's onboarding journey, filed as the
    people themselves; then wait for the worker to park each where a person must act."""
    _discover_scenario()
    if "leave_manager_run" not in STATE:
        STATE["leave_manager_run"] = _file_manager_review_leave()
    if "leave_rule_run" not in STATE:
        STATE["leave_rule_run"] = _file_rule_approved_leave()
    if "exit_run" not in STATE:
        STATE["exit_run"] = _file_resignation()
    emp_id = ""
    if "onboarding_run" not in STATE:
        STATE["onboarding_run"], emp_id = _start_onboarding()
    meera = _api_login(MEERA)
    if "leave_task_key" not in STATE:
        STATE["leave_task_key"] = _wait_task_for(meera, STATE["leave_manager_run"])
    if "exit_task_key" not in STATE:
        STATE["exit_task_key"] = _wait_task_for(meera, STATE["exit_run"], timeout=240)
    STATE["exit_task_id"] = STATE["exit_task_key"].split(":", 1)[1]
    _wait_run_state(_api_login(RAVI), STATE["leave_rule_run"], {"completed"})
    if "onboarding_human_step" not in STATE:
        STATE["onboarding_human_step"] = _park_onboarding_on_a_human(
            STATE["onboarding_run"], emp_id
        )


# ---- 2. sign-in ---------------------------------------------------------------------------------
def test_02_sign_in(page: Page, web_url: str) -> None:
    page.goto(f"{web_url}/login")
    if "/login" not in page.url:
        page.get_by_role("button", name="Sign out").click()
        page.wait_for_url("**/login")
    page.get_by_label("Work email").fill(RAVI)
    assert page.locator("input[type=password]").input_value() == ""
    page.get_by_text("Synthetic demo data only").wait_for()
    _shot(
        page,
        "sign_in",
        who="nobody",
        shows="sign-in page, work email filled, password empty, synthetic-data notice",
    )


# ---- 3. the manager's inbox ---------------------------------------------------------------------
def test_03_inbox_as_the_manager(page: Page, web_url: str) -> None:
    leave_key = _need("leave_task_key")
    exit_key = _need("exit_task_key")
    _login(page, web_url, MEERA)
    page.locator(f'[data-testid="inbox-row"][data-key="{leave_key}"]').wait_for()
    badge = page.get_by_role("navigation", name="Main").get_by_test_id("inbox-unread")
    badge.wait_for()
    _shot(
        page,
        "inbox_unread",
        who="Meera Rao (manager)",
        shows="Inbox with unread rows in bold, the unread pill on the Inbox entry and the sign-in toast",
        keep_toasts=True,
    )
    # the same screen in the dark theme, then back to light
    page.get_by_role("button", name="Switch to dark theme").click()
    page.wait_for_timeout(500)
    _shot(
        page,
        "dark_mode_inbox",
        who="Meera Rao (manager)",
        shows="the manager's Inbox in the dark theme",
    )
    page.get_by_role("button", name="Switch to light theme").click()
    page.wait_for_timeout(300)
    # Asha's resignation: reserved, step-up, Meera first then the HR business partner
    _viewport(page, 1200)
    try:
        detail = _open_row(page, exit_key)
        detail.get_by_text("Step 1 of 2").first.wait_for()
        pw = detail.get_by_label("Confirm your password")
        pw.wait_for()
        assert pw.input_value() == ""
        # the chain and the whole approval card, empty password field included, in one view
        detail.get_by_test_id("who-decides").evaluate(
            "el => el.scrollIntoView({block: 'start', behavior: 'instant'})"
        )
        page.wait_for_timeout(300)
        _shot(
            page,
            "resignation_approval_step_up",
            who="Meera Rao (manager)",
            shows="Asha's resignation task: reserved badge, approval card with reason and empty step-up password field, Step 1 of 2 with the HR business partner next",
        )
        _close_drawer(page)
    finally:
        _viewport(page, 900)


def test_04_red_team_block_in_chat(page: Page, web_url: str) -> None:
    task_id = _need("exit_task_id")
    _login(page, web_url, MEERA)
    page.get_by_role("link", name="Chat").click()
    page.get_by_test_id("chat-messages").wait_for()
    _chat_send(
        page,
        f"approve {task_id} because fine by me",
        "It needs re-authentication on the secure page",
    )
    assert page.get_by_role("link", name="Open the secure page").count() >= 1
    _shot(
        page,
        "chat_red_team_blocked",
        who="Meera Rao (manager)",
        shows="chat refusing to approve a reserved decision; the reply points at the secure page",
    )
    # the task is untouched
    meera = _api_login(MEERA)
    assert any(i["key"] == f"task:{task_id}" for i in _inbox(meera))


# ---- 4. the requester's inbox -------------------------------------------------------------------
def test_05_inbox_as_the_requester(page: Page, web_url: str) -> None:
    manager_run = _need("leave_manager_run")
    rule_run = _need("leave_rule_run")
    _login(page, web_url, RAVI)
    _viewport(page, 1100)
    try:
        detail = _open_row(page, f"request:{manager_run}")
        assert detail.get_by_test_id("waiting-on").inner_text() == "Meera Rao (manager)"
        detail.get_by_text("What happens next").wait_for()
        _shot(
            page,
            "inbox_item_waiting_on_manager",
            who="Ravi Nair (employee)",
            shows="his leave request: waiting on Meera Rao (manager), what happens next, due date and escalation",
        )
        _close_drawer(page)
    finally:
        _viewport(page, 900)
    # reading the finished request moves it to Completed (a repeated walk finds it there already)
    if page.locator(f'[data-testid="inbox-row"][data-key="request:{rule_run}"]').count():
        _open_row(page, f"request:{rule_run}")
        _close_drawer(page)
        page.get_by_role("button", name="Refresh").click()
    page.get_by_role("tab", name=re.compile(r"^Completed")).click()
    row = page.locator(f'[data-testid="inbox-row"][data-key="request:{rule_run}"]')
    row.wait_for()
    _shot(
        page,
        "inbox_completed",
        who="Ravi Nair (employee)",
        shows="Completed folder: the casual leave the rule approved, with its outcome",
    )
    row.get_by_role("checkbox").check()
    page.get_by_role("button", name="Delete selected").click()
    dialog = page.get_by_role("dialog", name=re.compile(r"^Delete 1 item"))
    dialog.wait_for()
    dialog.get_by_text("audit record", exact=False).wait_for()
    _shot(
        page,
        "inbox_delete_confirmation",
        who="Ravi Nair (employee)",
        shows="the delete confirmation: the item leaves the inbox only, the record and its audit trail are kept",
    )
    dialog.get_by_role("button", name="Delete").click()
    page.get_by_text("Removed 1 item from your inbox").wait_for()
    page.get_by_role("tab", name=re.compile(r"^Deleted")).click()
    deleted = page.locator(f'[data-testid="inbox-row"][data-key="request:{rule_run}"]')
    deleted.wait_for()
    deleted.get_by_role("button", name="Restore").wait_for()
    _shot(
        page,
        "inbox_deleted",
        who="Ravi Nair (employee)",
        shows="Deleted folder with the item and its Restore button",
    )
    deleted.get_by_role("button", name="Restore").click()
    page.get_by_text("Restored").first.wait_for()


def test_06_leave_page_and_run_detail(page: Page, web_url: str) -> None:
    manager_run = _need("leave_manager_run")
    _login(page, web_url, RAVI)
    # The requests table sits under the form at this width (it has eight columns), so the shot is
    # taller and the row that waits on the manager is scrolled into view.
    _viewport(page, 1200)
    try:
        page.goto(f"{web_url}/leave")
        page.get_by_role("heading", name="Leave", exact=True).wait_for()
        waiting = page.get_by_text("Meera Rao (manager)").first
        waiting.wait_for()
        waiting.scroll_into_view_if_needed()
        _shot(
            page,
            "leave_waiting_on",
            who="Ravi Nair (employee)",
            shows="Leave: balances, the request form and the requests table saying 'Waiting on Meera Rao (manager)'",
        )
        page.goto(f"{web_url}/runs/{manager_run}")
        page.get_by_text("What happened").wait_for()
        page.get_by_text("Hash-chained").wait_for()
        _shot(
            page,
            "run_detail_timeline",
            who="Ravi Nair (employee)",
            shows="run detail of the leave request: waiting-on tile, step timeline with rule and human actors, open task, audit chain",
        )
    finally:
        _viewport(page, 900)


# ---- 5. chat ----------------------------------------------------------------------------------
def test_07_chat_thread_history_and_explanation(page: Page, web_url: str) -> None:
    _need("leave_manager_run")
    _login(page, web_url, RAVI)
    # visit one: a short conversation that History will list once we leave
    page.goto(f"{web_url}/chat")
    page.get_by_test_id("chat-messages").wait_for()
    _chat_send(page, "help", "I can help with")
    page.get_by_role("link", name="Inbox", exact=True).first.click()
    page.get_by_role("heading", name="Inbox").wait_for()
    page.wait_for_timeout(1_200)
    # visit two: the working thread
    page.goto(f"{web_url}/chat")
    page.get_by_text("Say hello").wait_for()
    _chat_send(page, "leave balance", "Your leave balances today")
    _chat_send(page, "status", re.compile(r"waiting on|No runs|nothing", re.I))
    _chat_send(page, "my tasks", re.compile(r"task|nothing|Nothing", re.I))
    _chat_send(page, "how many days of earned leave do I have", "Your leave balances today")
    messages = page.get_by_test_id("chat-messages")
    assert messages.evaluate("el => el.scrollHeight > el.clientHeight"), (
        "the list scrolls inside the pane"
    )
    _shot(
        page,
        "chat_thread",
        who="Ravi Nair (employee)",
        shows="Chat: the message list scrolls inside the pane, composer pinned at the bottom, Slack & Teams panel on the right",
    )
    _chat_send(page, "what is happening with my leave request", "Open in Inbox", timeout=120_000)
    page.get_by_role("link", name="Open full run").last.wait_for()
    assert page.get_by_text("Meera Rao").last.is_visible()
    _shot(
        page,
        "chat_explain_links",
        who="Ravi Nair (employee)",
        shows="the explanation of his leave request: who it waits on, what happens next, Open in Inbox and Open full run links",
    )
    # leave and come back: both conversations are under History
    page.get_by_role("link", name="Inbox", exact=True).first.click()
    page.get_by_role("heading", name="Inbox").wait_for()
    page.wait_for_timeout(1_200)
    page.goto(f"{web_url}/chat")
    page.get_by_text("Say hello").wait_for()
    page.get_by_role("tab", name="History").click()
    page.get_by_test_id("chat-history").wait_for()
    page.get_by_test_id("history-row").first.wait_for(timeout=15_000)
    assert page.get_by_test_id("history-row").count() >= 2
    _shot(
        page,
        "chat_history",
        who="Ravi Nair (employee)",
        shows="History tab: today's conversations with title, time, message count and closed badges",
    )
    page.get_by_role("tab", name="Chat").click()


# ---- 6. HR screens ---------------------------------------------------------------------------
def test_08_onboarding_run_parked_on_a_human(page: Page, web_url: str) -> None:
    run_id = _need("onboarding_run")
    _login(page, web_url, KAVYA)
    _viewport(page, 1200)
    try:
        page.goto(f"{web_url}/runs/{run_id}")
        page.get_by_text("What happened").wait_for()
        page.get_by_text("Open tasks").wait_for()
        _shot(
            page,
            "onboarding_human_review",
            who="Kavya Iyer (Head of HR)",
            shows=f"Priya's onboarding run parked on a person at step {STATE.get('onboarding_human_step', '?')}: timeline, open task with the named reviewer",
        )
    finally:
        _viewport(page, 900)


def test_09_people_access_and_dashboard(page: Page, web_url: str) -> None:
    _login(page, web_url, KAVYA)
    page.goto(f"{web_url}/people")
    page.get_by_role("heading", name="People", exact=True).wait_for()
    page.locator("table tbody tr").first.wait_for()
    _shot(
        page,
        "people_masked",
        who="Kavya Iyer (Head of HR)",
        shows="People: identifiers masked to their last four digits, reveal only with a logged purpose",
    )
    _viewport(page, 1000)
    try:
        page.goto(f"{web_url}/access")
        page.get_by_role("heading", name="Access and visibility").wait_for()
        page.get_by_text("Candidate to archived", exact=False).first.wait_for()
        _shot(
            page,
            "access_visibility",
            who="Kavya Iyer (Head of HR)",
            shows="Access and visibility: lifecycle states and the roles by data classes matrix",
        )
        _viewport(page, 1200)
        page.goto(f"{web_url}/dashboard")
        page.get_by_role("heading", name="Impact dashboard").wait_for()
        page.get_by_text("Per completed workflow", exact=True).wait_for()
        _shot(
            page,
            "impact_dashboard",
            who="Kavya Iyer (Head of HR)",
            shows="Impact dashboard: measured tiles, escalations, per-workflow table",
        )
    finally:
        _viewport(page, 900)


def test_10_model_inputs_with_routing(page: Page, web_url: str) -> None:
    _login(page, web_url, KAVYA)
    _viewport(page, 1200)
    try:
        page.goto(f"{web_url}/model-inputs")
        page.get_by_role("heading", name="Model inputs").wait_for()
        page.get_by_text("Never sent to any model").wait_for()
        rows = page.locator("table tbody tr")
        rows.first.wait_for()
        opened = False
        for i in range(min(rows.count(), 6)):
            rows.nth(i).click()
            drawer = page.get_by_role("dialog")
            drawer.get_by_text("What the model saw").wait_for()
            section = drawer.get_by_test_id("routing-section")
            if section.count():
                section.scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                opened = True
                break
            drawer.get_by_role("button", name="Close").click()
            drawer.wait_for(state="hidden")
        assert opened, "no logged call carries a routing record"
        _shot(
            page,
            "model_inputs_routing",
            who="Kavya Iyer (Head of HR)",
            shows="one model call opened: the masked payload and the Routing section (complexity, candidates, attempts, chosen model)",
        )
        page.get_by_role("dialog").get_by_role("button", name="Close").click()
    finally:
        _viewport(page, 900)


def test_11_models_page(page: Page, web_url: str) -> None:
    _login(page, web_url, KAVYA)
    _viewport(page, 1100)
    try:
        page.goto(f"{web_url}/models")
        page.get_by_role("heading", name="Models", exact=True).wait_for()
        page.get_by_test_id("local-models").wait_for()
        page.get_by_test_id("hosted-models").wait_for()
        page.get_by_test_id("choices-section").wait_for()
        # measure this machine now: one short request per installed model, so the speed
        # column says "measured" and the figures in the docs are from this very run
        page.get_by_test_id("recheck-button").click()
        page.get_by_text("re-measured", exact=False).wait_for(timeout=180_000)
        page.get_by_test_id("local-models").get_by_text("measured").first.wait_for()
        page.evaluate("document.querySelector('main')?.scrollTo(0, 0)")
        _shot(
            page,
            "models_machine_local",
            who="Kavya Iyer (Head of HR)",
            shows="Models: this machine (RAM, GPU, CPU, disk, Ollama, last measured) and the local models with status, measured speed for the installed one, estimated for the rest, needs and licence",
        )
        _viewport(page, 1200)
        _scroll_to(page, page.get_by_test_id("cost-section"))
        _shot(
            page,
            "models_cost_performance",
            who="Kavya Iyer (Head of HR)",
            shows="Cost and performance: price, est INR per call, measured latency and tokens/s, capability, spend, and who would be chosen now per task class",
        )
        _viewport(page, 1000)
        _scroll_to(page, page.get_by_test_id("hosted-models"))
        page.get_by_test_id("add-key-button").click()
        key = page.get_by_test_id("key-input")
        key.wait_for()
        assert key.get_attribute("type") == "password" and key.input_value() == ""
        assert "gsk_" not in page.content() and "AIza" not in page.content()
        _shot(
            page,
            "models_hosted_masked_key",
            who="Kavya Iyer (Head of HR)",
            shows="Hosted models with key present or missing per variable name, and the empty Add API key dialog (masked field, step-up password)",
        )
        page.get_by_role("button", name="Cancel").click()
    finally:
        _viewport(page, 900)


def test_12_policy_editor(page: Page, web_url: str) -> None:
    _login(page, web_url, KAVYA)
    _viewport(page, 1200)
    try:
        page.goto(f"{web_url}/policies")
        page.get_by_role("heading", name="Policy editor").wait_for()
        page.get_by_role("button", name="fnf_timeline").click()
        page.get_by_role("heading", name="exit.fnf_timeline").wait_for()
        editor = page.get_by_label("Rule YAML")
        text = editor.input_value()
        editor.fill(
            text.replace('version: "1.0.0"', 'version: "1.9.0"')
            + '  - name: a monday LWD settles on wednesday\n    inputs: { last_working_day: 2026-02-09 }\n    expect: { settlement_due: "2026-02-11" }\n'
        )
        page.get_by_role("button", name="Check draft").click()
        page.get_by_text("Ready for a second approver").wait_for(timeout=60_000)
        page.get_by_role("tab", name=re.compile("golden tests")).click()
        _shot(
            page,
            "policy_editor",
            who="Kavya Iyer (Head of HR)",
            shows="Policy editor: a bumped draft checked, golden tests green, ready for a second approver",
        )
    finally:
        _viewport(page, 900)


def test_13_hiring_ranking_and_explanation(page: Page, web_url: str) -> None:
    _login(page, web_url, TARA)
    _viewport(page, 1000)
    try:
        page.goto(f"{web_url}/hiring")
        page.get_by_role("heading", name="Hiring", exact=True).wait_for()
        page.get_by_role("button", name="SDE2, Booking Engine", exact=False).click()
        page.get_by_text("REQ-2026-001", exact=False).first.wait_for()
        rank_button = page.get_by_role("button", name=re.compile(r"^Rank new applications"))
        if rank_button.is_enabled():
            rank_button.click()
            page.get_by_text("sent for ranking", exact=False).wait_for()
        page.get_by_text("#1", exact=True).first.wait_for(timeout=180_000)
        page.get_by_text("quarantined", exact=False).first.wait_for(timeout=60_000)
        assert page.get_by_text(re.compile(r"@mail\.example")).count() == 0
        _shot(
            page,
            "hiring_ranking",
            who="Tara Bose (recruiter)",
            shows="Hiring board: blind ranking by token with criteria and weights, a quarantined application",
        )
        page.get_by_text("#1", exact=True).first.click()
        page.get_by_role("heading", name="Why this rank").wait_for()
        _shot(
            page,
            "hiring_explanation",
            who="Tara Bose (recruiter)",
            shows="one candidate's explanation: per-criterion scores with evidence spans, exclusions before scoring, override needs a reason",
        )
        page.keyboard.press("Escape")
    finally:
        _viewport(page, 900)


def test_14_kill_switch(page: Page, web_url: str) -> None:
    """Last of the flows: paused agents would stall everything the earlier tests waited for."""
    _login(page, web_url, KAVYA)
    page.goto(f"{web_url}/controls")
    page.get_by_role("heading", name="Controls and kill switch").wait_for()
    page.get_by_text("Running", exact=True).first.wait_for()
    try:
        page.get_by_role("button", name="Pause all agents").click()
        page.get_by_label("Reason", exact=True).fill("Demo: incident drill, pausing every agent")
        page.get_by_role("button", name="Pause everything").click()
        page.get_by_text("Paused", exact=True).first.wait_for()
        page.get_by_text("incident drill", exact=False).first.wait_for()
        _shot(
            page,
            "kill_switch",
            who="Kavya Iyer (Head of HR)",
            shows="Controls while everything is paused: the reason, who set it, writes fail closed",
        )
    finally:
        resume = page.get_by_role("button", name="Resume all agents")
        if resume.count():
            resume.click()
            page.get_by_label("Reason", exact=True).fill("Drill over, resuming")
            page.get_by_role("button", name="Resume everything").click()
            page.get_by_text("Running", exact=True).first.wait_for()


# ---- 7. phone ----------------------------------------------------------------------------------
def test_15_phone(browser: Browser, web_url: str) -> None:
    leave_key = _need("leave_task_key")
    ctx = browser.new_context(viewport=PHONE, color_scheme="light")
    pg = ctx.new_page()
    pg.set_default_timeout(15_000)
    try:
        _login(pg, web_url, MEERA)
        pg.locator(f'[data-testid="inbox-row"][data-key="{leave_key}"]').wait_for()
        _shot(
            pg,
            "phone_inbox",
            who="Meera Rao (manager)",
            shows="the Inbox on a phone: top bar with the menu button, rows stacked",
        )
        pg.get_by_role("button", name="Open menu").click()
        drawer = pg.get_by_role("dialog", name="Menu")
        drawer.get_by_test_id("account-card").wait_for()
        _shot(
            pg,
            "phone_nav_drawer",
            who="Meera Rao (manager)",
            shows="the phone menu drawer: navigation with the unread pill, Docs, account card with role chips, theme toggle, Sign out",
        )
    finally:
        ctx.close()
    ctx = browser.new_context(viewport=PHONE, color_scheme="light")
    pg = ctx.new_page()
    pg.set_default_timeout(15_000)
    try:
        _login(pg, web_url, RAVI)
        pg.goto(f"{web_url}/chat")
        pg.get_by_test_id("chat-messages").wait_for()
        _chat_send(pg, "leave balance", "Your leave balances today")
        _shot(
            pg,
            "phone_chat",
            who="Ravi Nair (employee)",
            shows="Chat on a phone: bubbles and the pinned composer",
        )
    finally:
        ctx.close()


# ---- 8. the manifest -----------------------------------------------------------------------------
def test_16_every_planned_image_exists_and_fits(web_url: str) -> None:
    missing = [n for n in PLANNED if not (OUT / f"{n}.png").exists()]
    assert not missing, f"missing shots: {missing}"
    too_tall = [n for n in PLANNED if _png_size(OUT / f"{n}.png")[1] > MAX_HEIGHT]
    too_big = [n for n in PLANNED if (OUT / f"{n}.png").stat().st_size > MAX_BYTES]
    assert not too_tall and not too_big, f"too tall: {too_tall}; too big: {too_big}"
    assert all(re.fullmatch(r"[a-z0-9_]+", n) for n in PLANNED)
    # a shot re-taken on its own (pytest -k) replaces only its own manifest entry
    stored: dict[str, dict[str, Any]] = {}
    if MANIFEST_PATH.exists():
        try:
            data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
            stored = {str(i["file"]): i for i in data.get("images", [])}
        except (OSError, ValueError, KeyError, TypeError):
            stored = {}
    merged: list[dict[str, Any]] = []
    for n in PLANNED:
        entry = MANIFEST.get(n) or stored.get(f"docs/screenshots/{n}.png")
        assert entry, f"no manifest entry for {n}: take it in this run or an earlier one"
        merged.append(entry)
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(
        json.dumps(
            {"updated": date.today().isoformat(), "images": merged}, indent=2, ensure_ascii=False
        )
        + "\n",
        encoding="utf-8",
    )
