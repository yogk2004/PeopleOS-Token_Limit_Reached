"""Channel adapters: recorded payloads in, native cards out, one identity link, outbox delivery."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from peopleos.kernel.channels.base import Action, OutboundMessage
from peopleos.kernel.channels.outbox import drain
from peopleos.kernel.db import DbContext
from peopleos.kernel.notify import notify, preferred_channels

pytestmark = pytest.mark.db
FIX = Path(__file__).parent / "fixtures" / "channels"
SECRET = "test-signing-secret"  # pragma: allowlist secret


def _fixture(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def _sign(body: bytes, ts: str | None = None) -> dict[str, str]:
    ts = ts or str(int(time.time()))
    digest = hmac.new(SECRET.encode(), f"v0:{ts}:{body.decode()}".encode(), hashlib.sha256)
    return {"x-slack-request-timestamp": ts, "x-slack-signature": "v0=" + digest.hexdigest()}


class FakeSlack:
    def __init__(self) -> None:
        self.posted: list[dict] = []
        self.emails: dict[str, str] = {}

    def conversations_open(self, users):
        return {"channel": {"id": "D_" + users[0]}}

    def chat_postMessage(self, channel, text, blocks):
        self.posted.append({"channel": channel, "text": text, "blocks": blocks})

    def users_info(self, user):
        return {"user": {"profile": {"email": self.emails.get(user, "")}}}


@pytest.fixture
def slack(settings):
    from peopleos.channels.slack import SlackAdapter

    s = settings.model_copy(
        update={
            "slack_bot_token": "xoxb-test",
            "slack_app_token": "xapp-test",
            "slack_signing_secret": SECRET,
        }
    )
    return SlackAdapter(s, client=FakeSlack())


@pytest.fixture
def teams(settings):
    from peopleos.channels.teams import TeamsAdapter

    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if "oauth2" in str(request.url):
            return httpx.Response(200, json={"access_token": "bot-token", "expires_in": 3600})
        return httpx.Response(200, json={"id": "act-1"})

    def verifier(token: str):
        if token == "good":
            return {"aud": "app-123", "iss": "https://api.botframework.com"}
        if token == "wrong-audience":
            return {"aud": "someone-else", "iss": "https://api.botframework.com"}
        raise ValueError("bad token")

    s = settings.model_copy(update={"teams_app_id": "app-123", "teams_app_password": "pw"})
    ad = TeamsAdapter(
        s, http=httpx.Client(transport=httpx.MockTransport(handler)), token_verifier=verifier
    )
    ad.sent = sent  # type: ignore[attr-defined]
    return ad


@pytest.fixture(scope="module")
def client(kernel):
    from peopleos.api.app import create_app

    return TestClient(create_app())


def _login(client, email, settings):
    r = client.post("/api/auth/login", json={"email": email, "password": settings.demo_password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _sys(kernel):
    return kernel.db.tx(ctx=DbContext.system())


def _unlink(kernel, channel, external_id):
    from peopleos.kernel.channels import identity

    with _sys(kernel) as conn:
        identity.unlink(conn, channel, external_id)


# ---- Slack -------------------------------------------------------------------------------------
def test_slack_signature_is_checked_before_anything(slack, settings):
    body = json.dumps(_fixture("slack_url_verification.json")).encode()
    assert slack.verify_signature(_sign(body), body)
    assert not slack.verify_signature(_sign(body), body + b" ")
    assert not slack.verify_signature(_sign(body, ts=str(int(time.time()) - 3600)), body)
    assert not slack.verify_signature({}, body)
    from peopleos.channels.slack import SlackAdapter

    bare = SlackAdapter(
        settings.model_copy(update={"slack_signing_secret": "", "slack_bot_token": ""})
    )
    assert not bare.configured and not bare.verify_signature(_sign(body), body)


def test_slack_receive_replays_recorded_payloads(slack):
    msg = slack.receive(_fixture("slack_message.json"))
    assert msg is not None and msg.external_user_id == "U0RAVI001"
    assert msg.text == "what is my leave balance?" and msg.conversation_id == "D0DMRAVI"
    assert slack.receive(_fixture("slack_bot_message.json")) is None
    assert slack.receive(_fixture("slack_url_verification.json")) is None
    act = slack.receive(_fixture("slack_block_action.json"))
    assert act is not None and act.kind == "action" and act.action_value == "confirm:ABC123"
    cmd = slack.receive(
        {
            "command": "/peopleos",
            "user_id": "U0RAVI001",
            "text": "balance",
            "channel_id": "D0DMRAVI",
        }
    )
    assert cmd is not None and cmd.kind == "command" and cmd.text == "balance"


def test_slack_render_is_block_kit_with_command_buttons_and_links(slack, settings):
    msg = OutboundMessage(
        "Casual leave Mon 05 Jan to Tue 06 Jan is 2 working days. Submit?",
        kind="confirm",
        facts=[("Type", "casual leave"), ("Working days", "2")],
        actions=[
            Action("confirm", "Yes, submit", value="confirm:tok", style="primary"),
            Action("cancel", "Change", value="cancel"),
        ],
        footnote="Entitlement check by rule leave.entitlement_check",
        citations=["leave_policy#casual-leave"],
    )
    rendered = slack.render(msg)
    kinds = [b["type"] for b in rendered["blocks"]]
    assert kinds == ["section", "section", "context", "actions", "context"]
    buttons = rendered["blocks"][3]["elements"]
    assert buttons[0]["value"] == "confirm:tok" and buttons[0]["style"] == "primary"
    assert "url" not in buttons[0]
    reserved = OutboundMessage(
        "Reserved decision.",
        kind="link",
        link="/?task=task_1",
        actions=[Action("open", "Open the secure page", url="/?task=task_1")],
    )
    r2 = slack.render(reserved)
    btn = r2["blocks"][1]["elements"][0]
    assert btn["url"] == f"{settings.web_url}/?task=task_1" and "value" not in btn


def test_link_code_then_chat_then_outbox_delivery(client, kernel, settings, slack, scripted):
    from peopleos.channels import dispatch

    ravi = _login(client, "ravi.nair@tbo.example", settings)
    code = client.post("/api/channels/link-code", json={"channel": "slack"}, headers=ravi).json()[
        "code"
    ]
    assert len(code) == 6 and code.isdigit()
    inbound = slack.receive(_fixture("slack_message.json"))
    first = dispatch.handle(kernel, slack, inbound)
    assert first.kind == "link" and "Link Slack" in first.text
    inbound.text = f"link {code}"
    linked = dispatch.handle(kernel, slack, inbound)
    assert linked.text.startswith("Linked.") and "Ravi" in linked.text
    inbound.text = "leave balance"
    answer = dispatch.handle(kernel, slack, inbound)
    assert any("(CL)" in f[0] for f in answer.facts)
    links = client.get("/api/channels/links", headers=ravi).json()["links"]
    assert any(link["channel"] == "slack" and link["external_id"] == "U0RAVI001" for link in links)
    with _sys(kernel) as conn:
        assert preferred_channels(conn, "E10014") == ("web", "slack")
        notify(
            conn,
            "E10014",
            "Leave approved",
            "2 working days of casual leave. Balance now 10 days.",
            link="/leave",
            channels=preferred_channels(conn, "E10014"),
        )
        res = drain(conn, slack)
        pending = conn.execute(
            "select count(*) as n from outbox where channel = 'slack' and sent_at is null"
        ).fetchone()["n"]
    assert res == {"sent": 1, "failed": 0} and pending == 0
    posted = slack.client.posted[-1]
    assert posted["channel"] == "D_U0RAVI001" and "Leave approved" in posted["text"]
    assert any(
        e.get("url", "").endswith("/leave")
        for b in posted["blocks"]
        if b["type"] == "actions"
        for e in b["elements"]
    )
    r = client.delete("/api/channels/links/slack/U0RAVI001", headers=ravi)
    assert r.status_code == 200
    with _sys(kernel) as conn:
        assert preferred_channels(conn, "E10014") == ("web",)


def test_bad_or_stale_link_code_is_a_security_event(kernel, slack):
    from peopleos.channels import dispatch

    inbound = slack.receive(_fixture("slack_message.json"))
    inbound.external_user_id = "U0UNKNOWN"
    inbound.text = "link 000000"
    with _sys(kernel) as conn:
        before = conn.execute(
            "select count(*) as n from security_event where kind = 'channel_link_failed'"
        ).fetchone()["n"]
    reply = dispatch.handle(kernel, slack, inbound)
    assert reply.kind == "error" and "not valid" in reply.text
    with _sys(kernel) as conn:
        after = conn.execute(
            "select count(*) as n from security_event where kind = 'channel_link_failed'"
        ).fetchone()["n"]
    assert after == before + 1


def test_slack_events_endpoint_verifies_then_answers_the_challenge(
    client, kernel, slack, teams, monkeypatch
):
    import peopleos.channels.api as capi
    from peopleos.channels.web import build as build_web

    monkeypatch.setattr(
        capi, "ADAPTERS", {"slack": slack, "teams": teams, "web": build_web(kernel.settings)}
    )
    body = json.dumps(_fixture("slack_url_verification.json")).encode()
    ok = client.post(
        "/api/channels/slack/events",
        content=body,
        headers={**_sign(body), "content-type": "application/json"},
    )
    assert ok.status_code == 200 and ok.json()["challenge"] == "challenge-echo-test-1234"
    bad = client.post(
        "/api/channels/slack/events", content=body, headers={"content-type": "application/json"}
    )
    assert bad.status_code == 401
    # an unlinked user's message is answered with linking instructions, posted back to the DM
    msg = json.dumps(_fixture("slack_message.json")).encode()
    r = client.post(
        "/api/channels/slack/events",
        content=msg,
        headers={**_sign(msg), "content-type": "application/json"},
    )
    assert r.status_code == 200 and slack.client.posted[-1]["channel"] == "D0DMRAVI"
    assert "Link Slack" in slack.client.posted[-1]["text"]


def test_unconfigured_channel_is_refused(client, kernel, settings, monkeypatch):
    import peopleos.channels.api as capi
    from peopleos.kernel.channels import load_adapters

    bare = settings.model_copy(
        update={
            "slack_bot_token": "",
            "slack_app_token": "",
            "slack_signing_secret": "",
            "teams_app_id": "",
            "teams_app_password": "",
        }
    )
    monkeypatch.setattr(capi, "ADAPTERS", load_adapters(bare))
    assert client.post("/api/channels/slack/events", content=b"{}").status_code == 503
    assert client.post("/api/channels/teams/messages", content=b"{}").status_code == 503


# ---- Teams -------------------------------------------------------------------------------------
def test_teams_token_is_verified_with_audience_and_issuer(teams):
    body = json.dumps(_fixture("teams_message.json")).encode()
    assert teams.verify_signature({"Authorization": "Bearer good"}, body)
    assert not teams.verify_signature({"Authorization": "Bearer bad"}, body)
    assert not teams.verify_signature({"Authorization": "Bearer wrong-audience"}, body)
    assert not teams.verify_signature({}, body)


def test_teams_receive_and_adaptive_card_render(teams, settings):
    msg = teams.receive(_fixture("teams_message.json"))
    assert msg is not None and msg.text == "what is my leave balance?"
    assert msg.external_user_id == "7a1d0a9e-4b3e-4d4a-9d0f-ravi00000001"
    assert (
        msg.metadata["service_url"].startswith("https://smba.trafficmanager.net")
        and msg.conversation_id == "a:1CONVERSATIONRAVI"
    )
    act = teams.receive(_fixture("teams_invoke.json"))
    assert act is not None and act.kind == "action" and act.action_value == "confirm:ABC123"
    rendered = teams.render(
        OutboundMessage(
            "Submit?",
            kind="confirm",
            facts=[("Working days", "2")],
            actions=[
                Action("confirm", "Yes", value="confirm:t", style="primary"),
                Action("open", "Open", url="/leave"),
            ],
            footnote="rule leave.entitlement_check",
        )
    )
    card = rendered["attachments"][0]["content"]
    assert card["type"] == "AdaptiveCard" and any(b["type"] == "FactSet" for b in card["body"])
    submit = next(a for a in card["actions"] if a["type"] == "Action.Submit")
    assert submit["data"] == {"action": "confirm:t"}
    link = next(a for a in card["actions"] if a["type"] == "Action.OpenUrl")
    assert link["url"] == f"{settings.web_url}/leave"


def test_teams_reply_and_proactive_delivery(client, kernel, settings, teams, scripted):
    from peopleos.channels import dispatch

    ravi = _login(client, "ravi.nair@tbo.example", settings)
    code = client.post("/api/channels/link-code", json={"channel": "teams"}, headers=ravi).json()[
        "code"
    ]
    inbound = teams.receive(_fixture("teams_message.json"))
    inbound.text = f"link {code}"
    assert dispatch.handle(kernel, teams, inbound).text.startswith("Linked.")
    inbound = teams.receive(_fixture("teams_message.json"))
    reply = dispatch.handle(kernel, teams, inbound)
    teams.reply(inbound, teams.render(reply))
    urls = [str(r.url) for r in teams.sent]
    assert any("oauth2/v2.0/token" in u for u in urls)
    post = teams.sent[-1]
    assert (
        str(post.url)
        == "https://smba.trafficmanager.net/in/v3/conversations/a:1CONVERSATIONRAVI/activities/1766800100000"
    )
    assert post.headers["authorization"] == "Bearer bot-token"
    sent_card = json.loads(post.content)
    assert sent_card["replyToId"] == "1766800100000" and any(
        b["type"] == "FactSet" for b in sent_card["attachments"][0]["content"]["body"]
    )
    # the conversation reference was remembered, so a notification can be delivered proactively
    with _sys(kernel) as conn:
        notify(
            conn,
            "E10014",
            "Handover due",
            "Please confirm the handover.",
            link="/",
            channels=("teams",),
        )
        res = drain(conn, teams)
    assert res == {"sent": 1, "failed": 0}
    assert (
        str(teams.sent[-1].url)
        == "https://smba.trafficmanager.net/in/v3/conversations/a:1CONVERSATIONRAVI/activities"
    )
    _unlink(kernel, "teams", inbound.external_user_id)


def test_teams_endpoint(client, kernel, slack, teams, monkeypatch):
    import peopleos.channels.api as capi
    from peopleos.channels.web import build as build_web

    monkeypatch.setattr(
        capi, "ADAPTERS", {"slack": slack, "teams": teams, "web": build_web(kernel.settings)}
    )
    body = json.dumps(_fixture("teams_message.json")).encode()
    assert (
        client.post(
            "/api/channels/teams/messages",
            content=body,
            headers={"content-type": "application/json"},
        ).status_code
        == 401
    )
    ok = client.post(
        "/api/channels/teams/messages",
        content=body,
        headers={"Authorization": "Bearer good", "content-type": "application/json"},
    )
    assert ok.status_code == 200
    replied = json.loads(teams.sent[-1].content)
    assert "Link Teams" in replied["text"]


# ---- web ---------------------------------------------------------------------------------------
def test_web_adapter_and_discovery(kernel):
    from peopleos.kernel.channels import load_adapters

    adapters = load_adapters(kernel.settings)
    assert set(adapters) >= {"web", "slack", "teams"}
    web = adapters["web"]
    assert web.configured and web.verify_signature({}, b"")
    inbound = web.receive({"user_id": "E10014", "text": "help"})
    assert inbound is not None and inbound.external_user_id == "E10014"
    rendered = web.render(
        OutboundMessage("hi", link="/chat", actions=[Action("open", "Open", url="/leave")])
    )
    assert rendered["link"].endswith("/chat") and rendered["actions"][0]["url"].endswith("/leave")
