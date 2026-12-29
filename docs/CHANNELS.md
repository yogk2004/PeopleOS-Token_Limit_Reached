[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Channels: web, Slack and Teams

People ask and act where they work. A channel is a thin adapter over the same kernel: the same
concierge, the same policy decision point, the same audit. Nothing about Slack or Teams is known
to the kernel beyond the `ChannelAdapter` contract (ADR-012).

## The contract

```python
class ChannelAdapter(Protocol):
    name: str                      # "web" | "slack" | "teams" | yours
    configured: bool               # secrets present in .env
    def verify_signature(self, headers, body) -> bool   # runs before anything is parsed
    def receive(self, payload) -> InboundMessage | None # channel payload -> message (None = ignore)
    def render(self, message: OutboundMessage) -> dict  # message -> native card
    def link_identity(self, conn, inbound, code=None) -> str | None  # one-time identity link
    def deliver(self, conn, user_id, rendered) -> None  # outbox row -> the linked person
```

`InboundMessage` carries the external user id, the text or a pressed button's value, the
conversation reference and, only when the channel itself vouches for it, the person's e-mail.
`OutboundMessage` is channel-neutral: text, facts, citations, buttons, a footnote and a web link.
Buttons carry short command values (`confirm:<token>`, `cancel`); a reserved decision is never a
button, only a link to the signed-in web page where the approver re-authenticates.

Files: contract and identity in `peopleos/kernel/channels/`; adapters, dispatcher, webhooks and
the runner in `peopleos/channels/` (an extension package, free to change without touching the
kernel); the conversation itself in `packs/concierge/`.

## Pipeline for one message (brief, section 11.1)

| Stage | Where | Cost |
|---|---|---|
| 1 Identify | `dispatch.handle`: channel user → account via `channel_identity` | 0 |
| 2 Sensitive check | `packs/helpdesk/screen.py` regexes; a hit goes encrypted to the ICC vault and stops | 0 |
| 3 Intent | exact commands → embedding nearest-intent over `intents.yaml` phrases (local bge-small) → T1 model only if still ambiguous | 0 to about ₹0.01 |
| 4 Plan | dates, counts and leave types parsed in code; missing slots asked back | 0 |
| 5 Policy + confirm | preview from the ledger and the calendar; every write waits for "Yes" | 0 |
| 6 Act or route | engine events (`leave.requested`, `hr.resignation.submitted`) or a human task | 0 |
| 7 Answer | entitlements from rules, handbook answers from RAG with citations and a semantic cache | T1 with cache |

Everything a person types is masked before it is stored (`chat_message`) or reaches a model.
Complaint text is never stored in chat history. Twenty messages a minute per person.

Messages are filed under conversations. A person has one active conversation per channel
(`chat_conversation`; the web Chat and a Slack DM are two conversations), every message joins the
active one on its channel, and a conversation that stays quiet for `CHAT_IDLE_MINUTES` (30 by
default) is closed by the worker's sweeper, which runs every 60 seconds, or on the person's next
message. The next message starts a fresh conversation; the old one stays readable under History
in the web app. A confirmation button whose conversation has closed is refused as expired and
nothing is submitted (`tests/test_chat_conversations.py::test_slack_and_web_keep_separate_conversations`,
`::test_a_confirmation_expires_with_its_conversation`).

## Identity linking (once per channel)

Two ways, both anchored on something already proven:

1. **Code.** Sign in to the web app → Chat → "Link Slack" or "Link Teams" → a six-digit code valid
   for ten minutes (`POST /api/channels/link-code`) → type `link 123456` to the bot. The sign-in is
   the identity check. Used codes and expired codes are refused; a bad code is a `security_event`.
2. **Verified e-mail.** When the workspace vouches for the user's e-mail (Slack `users.info` with
   the `users:read.email` scope; Teams via Microsoft Entra ID) and exactly one active account has
   it, the link is made on first contact. Turn this off with `CHANNEL_LINK_BY_EMAIL=false`.

Every link is an audit event (`channel.link`); people see and remove their links in Chat or with
`DELETE /api/channels/links/{channel}/{external_id}`. HR heads can link by hand:
`peopleos channels link slack U0ABC ravi.nair@tbo.example`.

After linking, every message runs as that person's principal with their rights only. An agent
never exceeds the person it acts for; in chat there is no agent principal at all.

## Delivery: the outbox

`notify()` writes one `notification` row, which the web app shows in the Inbox (never in Chat),
and one `outbox` row per other channel the person linked (`preferred_channels`). `peopleos run channels` drains the outbox for every configured
adapter (claims with `for update skip locked`, retries with exponential back-off, eight attempts),
so an approval card, a leave decision or a handover reminder lands in Slack or Teams within the
poll interval. `peopleos channels drain --once` does one sweep; `peopleos channels status` shows
links and pending rows. Links in those messages point at the web app's Inbox (`/inbox/task:<id>`
for a task, `/inbox/request:<run>` for a request the person made), built on `WEB_BASE_URL`.

## Slack

Socket Mode is the default: the bot opens an outbound WebSocket to Slack, so **no public URL and
no tunnel** are needed. The Events API endpoints exist too (`/api/channels/slack/events`,
`/interactions`, `/commands`) and verify the `v0` request signature with a five-minute window.

Create the app at api.slack.com/apps (from scratch):

1. **Socket Mode** → on. Generate an app-level token with `connections:write` → `SLACK_APP_TOKEN`.
2. **OAuth & Permissions** → bot token scopes: `chat:write`, `im:history`, `im:write`,
   `app_mentions:read`, `commands`, `users:read`, `users:read.email`. Install to the workspace →
   `SLACK_BOT_TOKEN`. **Basic Information** → signing secret → `SLACK_SIGNING_SECRET`.
3. **Event Subscriptions** → on; bot events `message.im` and `app_mention`.
4. **Interactivity & Shortcuts** → on (Socket Mode needs no URL).
5. **Slash Commands** → `/peopleos` (any description).
6. **App Home** → allow the Messages tab and "Allow users to send Slash commands and messages".

Then: `uv run peopleos run channels`. Open a DM with the bot, type `help`. Rendering: Block Kit
sections and fields for facts, a context block for sources and the footnote, buttons with command
values, link buttons into the web app.

## Microsoft Teams

Teams can only call a public HTTPS endpoint, so the Teams path needs one in front of the API
(`/api/channels/teams/messages`). This build binds everything to 127.0.0.1 and never opens a
tunnel on its own; put your own reverse proxy or tunnel in front when you demo Teams, and keep
the web app's address in `WEB_BASE_URL` so cards link to the right place.

1. Azure portal → **Azure Bot** (multi-tenant or single-tenant). Messaging endpoint:
   `https://<your-host>/api/channels/teams/messages`. Note the Microsoft App ID → `TEAMS_APP_ID`
   and create a client secret → `TEAMS_APP_PASSWORD`.
2. Channels → add **Microsoft Teams**.
3. Teams app package (Developer Portal): a bot with the same App ID, personal scope. Sideload it.

Inbound activities are verified by their Bot Framework JWT (RS256 against the published JWKS,
audience = your App ID, Bot Framework issuers). Replies are Adaptive Cards (FactSet for facts,
`Action.Submit` for command buttons, `Action.OpenUrl` into the web app) posted to the activity's
`serviceUrl` with a token from the Microsoft identity platform (client credentials). The first
message stores the conversation reference, so later notifications are delivered proactively.
No Bot Framework SDK: it is about 300 lines of httpx and PyJWT.

## Web

The web channel is the API itself. `POST /api/chat/messages` takes `{text}` or `{action_value}`
(plus the `conversation_id` the page is showing; the server decides which conversation is active)
and answers `{reply, conversation_id}`. `GET /api/chat/messages` returns `{messages, conversation}`
for the active conversation: chat rows only. Tasks and notifications are not in the thread; they
live in the Inbox (`GET /api/inbox`), and a chat reply that concerns one links to it
(`/inbox/task:<id>`). The History tab uses `GET /api/chat/conversations`,
`GET /api/chat/conversations/{id}/messages` (a read-only transcript), `POST /api/chat/conversations`
(start a new one) and `POST /api/chat/conversations/{id}/close`. The Chat page polls every three
seconds, so it notices when the sweeper closes an idle conversation; decisions and approvals arrive
in the Inbox, whose unread badge polls every 30 seconds.

## Demo without Slack or Teams

`peopleos channels replay slack tests/fixtures/channels/slack_message.json --as ravi.nair@tbo.example`
runs a recorded payload through receive → concierge → render and prints the Block Kit. The
kernel, the audit and the reply are identical to the live path; only the transport is skipped.

## Adding a channel

```bash
uv run peopleos new channel whatsapp
```

creates `peopleos/channels/whatsapp.py` (a `BaseChannelAdapter` subclass with the four methods
to fill in), a recorded fixture and a contract test. Identity linking, masking, the concierge and
the audit are inherited. Nothing in the kernel changes; CI checks that.

## Security notes

* Signature or token verification happens before the body is parsed; failures are 401, an
  unconfigured channel is 503.
* Chat alone never completes a reserved decision: the approver gets a link to the signed-in page
  and re-authenticates there (guardrail: step-up for reserved approvals).
* A reason is required for every approval made from chat; it is stored with the approval and the
  channel is recorded on the decision.
* Rate limit of twenty messages a minute per person; identifiers masked before storage; complaint
  text never in chat history; adapters never log message bodies.
* A channel can be paused from the Controls page (target type `channel`, id `slack`, `teams` or
  `web`): chat checks the kill switch for that channel before anything is stored or understood
  and answers only "This channel is paused: <reason>"; the other channels keep working
  (`handle_message` in `packs/concierge/api.py`,
  `tests/test_pack_concierge.py::test_a_paused_channel_answers_only_with_the_pause`).
* Contract tests replay recorded payloads: `tests/test_channels.py`, fixtures in
  `tests/fixtures/channels/`.
