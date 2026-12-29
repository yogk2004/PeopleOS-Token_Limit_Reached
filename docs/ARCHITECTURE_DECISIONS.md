[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Architecture decisions

Short records of the choices that shape PeopleOS. Each has the context, the decision and what it
costs us. Newer entries are appended; a reversed decision is marked superseded, never deleted.

## ADR-001 Frozen kernel, everything else is a pack
**Context.** The brief asks for a platform, not a point solution, and for HR to add packs without
touching governance. **Decision.** `peopleos/kernel/` (engine, PDP, registry, tasks, identity,
audit, crypto, PII, models) is the only privileged code. Packs under `packs/` contribute workflows,
skills, agents, connectors and policies as YAML plus small Python files, loaded by the registry.
A CI check fails any change that touches both `peopleos/kernel/` and an extension directory unless
the commit says `[allow-kernel-change]`. **Consequences.** Packs cannot weaken a guardrail;
kernel changes are rare, reviewed, and visible.

## ADR-002 Durable workflows on PostgreSQL only
**Context.** Temporal or a queue would add services a 4 GB laptop cannot afford, and the demo must
run from `docker compose up -d db`. **Decision.** `workflow_run`/`step_run` rows are the state;
steps are claimed with `FOR UPDATE SKIP LOCKED`; `step_run.idem_key` gives exactly-once per step;
waits, timers, retries with backoff, parallel joins and sub-flows are rows and indexes. The demo
clock scales durations only, never calendar rules. **Consequences.** One dependency, one backup,
one place to look. Throughput is bounded by Postgres row locks, which is far above HR volumes.

## ADR-003 The Policy Decision Point sees every action, including reads
**Context.** The baseline design checked only writes; a read of a sensitive field is itself a
decision. **Decision.** Every skill, agent step, connector call, task action and people read goes
through `PolicyDecisionPoint.decide`, which records a `rule_evaluation` and an audit event.
**Consequences.** Reads cost one indexed insert each; in exchange the audit log answers "who saw
what, why" for DPDP purpose limitation.

## ADR-004 Reserved decisions are enforced three independent ways
**Decision.** (1) The PDP answers REQUIRE_HUMAN for any registry match regardless of the
principal; (2) agent principals and tokens can never carry `reserved:execute` (constructor, mint
and decode all refuse); (3) database triggers require a human `approved_by` with a matching,
unused `approval` and `reserved_action` row, and `employment_status_guard` blocks an exit without
one. Each layer has a red-team test. **Consequences.** A bug in one layer cannot approve anything.

## ADR-005 Policy rules are data evaluated by a whitelisted expression engine
**Context.** Statutory and company rules change, must be testable, and must never run arbitrary
code. **Decision.** `SafeExpr` evaluates an AST whitelist (arithmetic, comparisons, mapping
access, a fixed function table including working-calendar helpers); rules are YAML with golden
tests and legal-confirmation flags; every evaluation is recorded. **Consequences.** HR can
author rules with a diff and goldens; there is no `eval`, no imports, no attribute access.

## ADR-006 Thin httpx adapters, no LiteLLM, no agent frameworks
**Context.** LiteLLM shipped malicious releases in March and October 2026; LangChain-family
libraries bring large dependency trees and hide the request a model receives, which conflicts
with the "what did the model see" requirement. **Decision.** Three adapters over `httpx`
(Ollama `/api/chat`, OpenAI-compatible `/chat/completions`, Gemini `generateContent`) behind a
`ModelProvider` protocol; a `FakeProvider` for tests and fault injection. **Consequences.** About
500 lines we own and can read; new providers are a small class or, usually, a YAML entry.

## ADR-007 PII egress is deterministic and fails closed
**Decision.** Field names, governance classes and regex recognisers decide what leaves; names
are per-run HMAC tokens with an encrypted vault; images and binaries are refused; a final scan
rejects any payload with a surviving identifier. Presidio is optional and additive, never the
only line of defence. **Consequences.** Behaviour is explainable and testable (property tests);
some false positives (any 8+ digit number is masked) are accepted on purpose.

## ADR-008 Local first, hosted on measured need
**Decision.** T1 is a local open-weight model chosen by the hardware profile; hosted models are
failover for T1 and primary only for T2/T3. The gate between tiers is a confidence threshold
read through a calibration table built from labelled synthetic evals. Hosted free tiers are
`production_ok: false`; production mode allows India-hosted providers only. **Consequences.**
Zero marginal cost for most calls; honest about where data goes. **Status.** The fixed
primary/failover chains are superseded by [ADR-018](#adr-018-the-router-calls-the-cheapest-capable-model-first);
the confidence gate, the calibration table, the hosting rule and the preference for local models
stand.

## ADR-009 Measure cost, do not estimate it
**Decision.** Every attempt writes a `cost_ledger` row with tokens, latency, list price (with
provenance and table version), what we paid, free-tier credits and local compute seconds; INR per
completed workflow comes from real runs. Prices and the INR rate are inputs and are labelled as
such. **Consequences.** Projections at 1,795 members use measured per-run cost times stated
volume assumptions, and can be re-priced later without re-running.

## ADR-010 Confidence is the model's number, corrected by measurement
**Context.** Groq and Gemini do not expose token log-probabilities uniformly. **Decision.** Ask for
`confidence` in the JSON answer, then calibrate it per model and agent from recorded outcomes;
mark the result `calibrated: false` until enough samples exist. **Consequences.** The threshold
is meaningful after an eval run and visibly provisional before it.

## ADR-011 Embeddings with FastEmbed (ONNX), vectors in pgvector
**Decision.** `BAAI/bge-small-en-v1.5` (MIT, 384 dimensions) via FastEmbed on CPU; chunks and the
semantic cache live in Postgres with `pgvector`. **Consequences.** No PyTorch, no vector service;
first load costs about 23 s once.

## ADR-012 Chat channels via one adapter contract
**Decision.** `ChannelAdapter` (`receive`, `render`, `verify_signature`, `link_identity`) with
web, Slack (Socket Mode: no public endpoint) and Teams implementations, each with contract tests
that replay recorded payloads. **Consequences.** A new channel is a class plus fixtures; the
kernel never learns channel specifics.

## ADR-013 Chat intent: commands, then embeddings, then a model
**Decision.** A chat message is understood in three cheap-to-expensive layers: exact commands
and button values; nearest intent by local embeddings over phrases each pack declares in
`intents.yaml`; a T1 classification only when the ranking is ambiguous. Dates, counts and leave
types are parsed in code, and code-parsed slots break ties between intents. **Consequences.**
Most messages cost nothing and are explainable (the stored message records which layer
understood it); Hinglish and short phrasings degrade gracefully through the embedding layer;
packs add intents without touching the concierge.

## ADR-014 Chat identity is linked once, anchored on a proven sign-in
**Decision.** A Slack or Teams user becomes an account only by a six-digit code generated while
signed in to the web app, or by the workspace's verified e-mail; every link is audited, every
bad code is a security event, and the person can see and remove links. After linking, chat runs
as the person's own principal: there is no bot principal and no agent in the loop.
**Consequences.** Impersonation in chat needs the person's web credentials or their workspace
account; reserved decisions still need re-authentication on the web, so chat alone can never
complete one.

## ADR-015 Chat is a sequence of conversations, not one endless thread
**Context.** The chat stored every message of a person in one list. A confirmation button from
last week could still be pressed, "History" meant scrolling, and Slack, Teams and the web shared
one unbroken thread. **Decision.** Every message belongs to a `chat_conversation` (one active per
person and channel, enforced by a partial unique index and opened under an advisory lock). A web
conversation ends when the person leaves Chat, signs out, closes the tab or stays quiet for
`CHAT_IDLE_MINUTES` (30); the worker sweeps idle ones every minute; channels get one conversation
per channel with the same idle rule. Closing a conversation expires every unconsumed
confirmation in it, so a stale button answers "That confirmation expired when its chat ended.
Nothing was submitted." Earlier conversations are read-only transcripts under a History tab;
existing messages were back-filled into conversations split at 30-minute gaps.
**Consequences.** A visit to Chat starts clean and the previous context is one click away; a
write can only be confirmed in the conversation that proposed it; retention, DSAR export and
erasure gained one table (`chat_message_days` applies to both).

## ADR-016 The Inbox is a view with its own read and delete state; the records stay
**Context.** Approvers wanted a mail-like inbox: unread marks, folders, delete. Human tasks,
runs and notifications are governed records that must never disappear, and an audit chain that
can be edited is worthless. **Decision.** The Inbox is computed from `human_task`,
`workflow_run` and `notification` for the viewer; the only state it owns is
`inbox_item_state(user_id, item_kind, item_id, read_at, deleted_at)`. Delete is a soft delete
of the viewer's own row, audited as `inbox.item_deleted`, reversible from the Deleted folder
(`inbox.item_restored`), and refused with HTTP 409 while the item is a decision still waiting
for that person ("This decision is still waiting for you; decide it first."). Every read and
write goes through the PDP (`read:inbox`, `inbox.update`, own items only); the queries then run
as the system and filter on the viewer because row-level security on `human_task` alone cannot
express "a run about me". **Consequences.** Nothing governed is ever removed by a person tidying
their inbox; the same item can be unread for one person and deleted for another; the
confirmation dialog can promise, truthfully, that the action and its audit record are kept.

## ADR-017 Decisions and notices leave the chat; the chat names the person they went to
**Context.** Tasks and outcome notifications were rendered as cards inside the chat thread, so
a manager could miss a decision between two messages, and a requester was told "waiting on
manager_review" with a step id. **Decision.** Chat shows chat messages only. Everything that
needs a person or informs one is an Inbox item: a task assigned to me (or a parallel chain I am
in), one of my own requests shown as "Waiting on Meera Rao (manager)", or a notification
addressed to me, folded into the request it is about. The waiting text is computed in the
kernel (`peopleos/kernel/tasks/waiting.py`) from the approval chain with plain role labels, the
step position, the next approver, the SLA and stand-in detection; confidential routes name no
handler. Chat replies name the same people ("Sent to Meera Rao, your manager, for approval; I
will tell you the outcome in your Inbox.") and an `explain` intent answers "what is happening
with my leave request" from facts gathered in code; a small model may phrase them, but every
name, date and number in the answer must appear in the facts or a template is used instead.
Slack and Teams still receive notifications through the outbox. **Consequences.** One place to
look for anything that waits on you, with an unread count in the shell; the requester always
knows who holds the request; chat explanations cannot invent a person or a date.

## ADR-018 The router calls the cheapest capable model first
**Context.** Tiers used to be fixed chains (a primary model and failovers per tier), the tier's
`min_confidence` was parsed but never enforced, and a hosted model was used whenever a step said
T2 even for trivial work. **Decision.** A tier is a service level: a floor of complexity and a
confidence gate. Before every call the router scores the task's complexity from deterministic
signals, builds the candidate pool from the latest hardware measurement (what is installed and
fits), the keys present, the data classes, the region rule and the daily budget, drops the
candidates whose measured (or, failing that, assumed) capability is below the floor for that
complexity, and orders the rest by estimated cost per call. The cheapest answers first; the next
is tried only when the answer misses the gate, is not JSON or is a refusal (at most 2
escalations) or on a provider error (at most 2 failovers). When even the cheapest estimate
would break the run budget nothing is called and a named human gets the step. Every attempt is a
ledger row and the whole decision is kept with the payload log. **Consequences.** A bigger model
is never used just because it is bigger; the local 1.5B model answers simple work and the
hosted 20B model answers "explain" and moderate work on the reference laptop under the
`balanced` preference; `lowest_cost` and `best_quality` move the floors or the order; the
escalation rate and its cost are measured on the dashboard, and the capability figures that
drive the order are either measured evals or visibly marked assumed.

## ADR-019 Administrators change a local override file; `apply` makes the machine match it
**Context.** Which models are enabled, which keys exist and whether the 7B model has been
downloaded differ from machine to machine, yet `config/models.yaml` is the shared, reviewed
catalogue. Keys must never land in a file that is committed, shown or logged. **Decision.**
Every change from the Models page or the `peopleos models` commands goes to the gitignored
`config/models.local.yaml`, deep-merged over the catalogue at load time and validated before it
is written. `peopleos models plan` shows the difference and the work it implies;
`peopleos models apply` (and the page's Apply button, the same code) pulls the missing enabled
local models that fit (size printed, free disk checked, vetted licences only), tests the keys of
the enabled hosted models with one token and reloads the candidate pool; it is idempotent. Keys
are written to `.env` only, after a step-up on the page and a one-token test call; they are
never returned by an endpoint, never logged and never in an audit payload (the audit row holds
the variable name). The API and the worker watch the local file and `.env` and reload within
30 s. **Consequences.** The catalogue stays reviewable and identical for everyone; a machine's
choices are visible in one file and can be reset by deleting it; downloads happen only on an
explicit opt-in; a secret has exactly one home.
