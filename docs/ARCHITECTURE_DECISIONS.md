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
Zero marginal cost for most calls; honest about where data goes.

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

