[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Developer guide

**Who this is for.** A developer who has just cloned TBO PeopleOS and wants to run it, test it and
make a first change without breaking the rules the platform is built on. It covers the install, the
processes, the tests, how to reset everything, the ideas you need before you touch a pack, and what a
reviewer will look for. If you run the stack day to day, read [Operations](OPERATIONS.md). If you
need the map of the code, read [Architecture](ARCHITECTURE.md). Every path, command and flag below
was checked against the repository on 2026-12-29. Commands are written as `uv run peopleos ...` so
they work without activating the virtual environment.

## Contents

1. [Prerequisites](#1-prerequisites)
2. [Clone and configure](#2-clone-and-configure)
3. [Run locally](#3-run-locally)
4. [Tests](#4-tests)
5. [Full reset and recovery](#5-full-reset-and-recovery)
6. [Concepts](#6-concepts)
7. [Extension points](#7-extension-points)
8. [Hierarchy](#8-hierarchy)
9. [Review checklists](#9-review-checklists)
10. [Versioning](#10-versioning)
11. [Troubleshooting](#11-troubleshooting)
12. [Scaling notes](#12-scaling-notes)

## 1. Prerequisites

| Tool | Version | Why |
|---|---|---|
| Python | 3.12 (`requires-python = ">=3.12"` in `pyproject.toml`) | the API, the worker and the CLI |
| uv | CI pins 0.11.29 (`.github/workflows/ci.yml`) | installs the locked dependencies and runs every command |
| Node.js | 22 or newer (`engines` in `web/package.json`) | builds and serves the React web app |
| Docker Desktop | with Compose v2 (`docker compose`) | runs PostgreSQL 16 with pgvector and the connector mocks |
| Git | any recent version | the repository; the CI kernel guard reads `git diff` |
| Ollama | optional | runs the local models; `peopleos hardware pull` or `peopleos models apply` downloads them |

Hardware profiles and the measured machine. `config/hardware_profiles.yaml` holds three profiles.
A profile is an expectation: which local model the machine should carry and how much memory the
whole stack needs, which `peopleos hardware check` measures the machine against. Which model
answers a call is not the profile's decision: the router (`peopleos/kernel/models/router.py`) reads
the latest measurement and picks the cheapest model that can run here and clears the capability
floor for the task. Set the profile with `HARDWARE_PROFILE` in `.env` or
`peopleos hardware set <profile>`.

| Profile | Expected local model | Expected RAM for the whole stack | `concurrency_limit` |
|---|---|---|---|
| `ram_4gb` | `qwen2.5-1.5b-local` | 2.3 GB | 1 |
| `ram_8gb` | `qwen2.5-7b-local` | 6.2 GB | 2 |
| `ram_16gb` | `qwen2.5-14b-local` | 11.0 GB | 4 |

`concurrency_limit` is displayed by `peopleos hardware show`; no code enforces it today.
`uv run peopleos hardware plan` says which local models fit this machine (installed, downloadable,
cannot run) and who would answer each task class now. Details, the measurement commands and how to
switch are in [Hardware profiles](HARDWARE_PROFILES.md).

Without Ollama the pool holds only the hosted free tiers (Groq, Gemini) whose keys are set, and
`MODELS_RULES_ONLY=true` makes every agent step go to a human instead of a model. Read
[Models](MODELS.md#tiers) before you decide.

## 2. Clone and configure

1. Clone: `git clone <GITHUB_URL>` and `cd` into the folder. `<GITHUB_URL>` is the repository URL;
   the same value goes into the `GITHUB_URL` entry of `.env` so the in-product "Docs" links open
   the `docs/` folder on GitHub.
2. Install the Python side: `uv sync --all-extras`. CI uses `uv sync --all-extras --frozen`, which
   installs exactly what the lock says and never re-resolves.
3. `uv.lock` pins every package to one version with sha256 hashes (2522 hash entries at the time
   of writing), so two machines install byte-identical wheels.
4. `[tool.uv] exclude-newer = "2026-12-19T00:00:00Z"` in `pyproject.toml` tells uv to ignore any
   release published after that instant when it resolves. The lock cannot drift because a
   dependency shipped overnight. To take newer releases, move the date forward on purpose and commit
   the new `uv.lock`.
5. Copy the example environment: `cp .env.example .env` (PowerShell: `Copy-Item .env.example .env`)
   and fill in the secrets. `.env` is gitignored; never commit it.
6. The web dependencies install themselves: `peopleos run web` runs `npm ci` when `web/node_modules`
   is missing. You can also run `npm ci` in `web/` yourself.

Environment variables, grouped as in `.env.example`. "Secret" means there is no safe default: set it
yourself and never paste the value into a document or a ticket.

| Name | What it does | Demo default |
|---|---|---|
| **App** | | |
| `PEOPLEOS_MODE` | `demo` or `production`; production enforces the India region allow-list for hosted models | `demo` |
| `HARDWARE_PROFILE` | `ram_4gb`, `ram_8gb` or `ram_16gb` | `ram_4gb` |
| `COMPANY` | folder under `companies/` to load | `tbo` |
| `SECRET_KEY` | signs session and step-up tokens (HS256); the example file shows how to generate 64 hex chars | secret, set it yourself |
| `PEOPLEOS_MASTER_KEY` | 64 hex chars that wrap the data-encryption keys; when empty, `.keys/master.key` is created on first use | secret, set it yourself |
| `DEMO_PASSWORD` | the password of every seeded demo account | secret, set it yourself |
| `DEMO_TIME_SCALE` | `1` is real time; `8640` makes one day pass in ten seconds for demo timers | `1` |
| `LOG_LEVEL` | log level of the JSON logs | `INFO` |
| **Ports (all bound to 127.0.0.1)** | | |
| `POSTGRES_PORT` | host port of the `db` container | `5432` |
| `API_PORT` | port of `peopleos run api`; the web dev server proxies `/api` to it | `8000` |
| `WEB_PORT` | port of the Vite dev server (and of the `web` container) | `5173` |
| `MOCKS_PORT` | host port of the `mocks` container | `8100` |
| `KEYCLOAK_PORT` | host port of the optional `keycloak` container | `8180` |
| `OLLAMA_COMPOSE_PORT` | host port of the optional `ollama` container (profile `ollama`); a native Ollama keeps 11434 and `OLLAMA_BASE_URL` is what the code reads | `11435` |
| **Database** | | |
| `POSTGRES_USER` | admin user used for migrations and seeding | `postgres` |
| `POSTGRES_PASSWORD` | password of the admin user | secret, set it yourself |
| `POSTGRES_DB` | database name | `peopleos` |
| `POSTGRES_APP_PASSWORD` | password of the non-superuser role `peopleos_app` that the API and worker use (row-level security applies) | secret, set it yourself |
| `DATABASE_URL`, `DATABASE_ADMIN_URL` | optional full connection strings; derived from the values above when unset | unset |
| **Models** | | |
| `OLLAMA_BASE_URL` | where the local Ollama listens | `http://127.0.0.1:11434` |
| `GROQ_API_KEY`, `GEMINI_API_KEY`, `GEMINI_API_KEY_2` | hosted free-tier keys; a model whose key is missing is left out of the router's pool. Set them by hand, with `peopleos models key set <NAME>` (hidden prompt, one-token test call) or on the Models page; the gateway re-reads `.env` within 30 s | secret, optional |
| `CUSTOM_LLM_BASE_URL`, `CUSTOM_LLM_API_KEY` | any OpenAI-compatible endpoint (vLLM, LM Studio) | optional |
| `MODELS_RULES_ONLY` | `true`: never call a model; every agent step goes to a human | `false` |
| `PEOPLEOS_LIVE_MODELS` | `1` lets `pytest -m model` call the real providers (uses free-tier quota) | commented out |
| **Channels** | | |
| `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `SLACK_SIGNING_SECRET` | Slack app in Socket Mode | secret, optional |
| `TEAMS_APP_ID`, `TEAMS_APP_PASSWORD` | Azure Bot registration for Teams | secret, optional |
| `WEB_BASE_URL` | absolute web URL used in chat cards | empty, which means `http://127.0.0.1:WEB_PORT` |
| `CHANNEL_LINK_BY_EMAIL` | link a Slack or Teams user to the account with the same verified e-mail | `true` |
| `CHAT_IDLE_MINUTES` | a chat conversation that stays quiet this long is closed and moves to History; the worker checks every 60 s | `30` |
| **Mocks** | | |
| `MOCKS_BASE_URL` | base URL of the connector mocks | `http://127.0.0.1:8100` |
| **Git** | | |
| `GITHUB_URL` | repository URL; when set, in-product Docs links open `GITHUB_URL/blob/main/docs`, otherwise `/docs` | empty |

Names the Compose file and the mocks read that are not in `.env.example`: `OLLAMA_COMPOSE_PORT`
and `OLLAMA_BASE_URL_IN_DOCKER` (optional `ollama` container), `KEYCLOAK_ADMIN_PASSWORD` (optional
`keycloak` container), `MOCK_FAULT_RATE` and `MOCK_SEED` (`mocks/app.py`). They have defaults.

One more gitignored file matters: `config/models.local.yaml` holds this machine's model choices
(enabled flags, the routing preference, custom OpenAI-compatible models). The Models page and
`peopleos models apply` write it, and `ModelsConfig.load` merges it over `config/models.yaml`, so
the catalogue in git stays the same on every machine. `peopleos models plan` shows what it changes.

## 3. Run locally

### Docker Compose services

The Compose project is called `peopleos` (`docker-compose.yml`).

| Service | Image or build | Host port | Profile | Notes |
|---|---|---|---|---|
| `db` | `pgvector/pgvector:pg16`, container `peopleos-db` | `127.0.0.1:${POSTGRES_PORT:-5432}` | default | volume `pgdata`; `scripts/db-init/01-app-role.sh` creates the role `peopleos_app` and the `vector` extension on first start |
| `mocks` | build `./mocks` | `127.0.0.1:${MOCKS_PORT:-8100}` | default | the four fake vendor systems the connectors call |
| `api`, `worker` | build `.` with `dockerfile: Dockerfile` (python:3.12-slim, `uv sync --frozen` from the hashed lock, no dev extras; `.dockerignore` keeps `.env`, `private/` and `.keys/` out) | `127.0.0.1:${API_PORT:-8000}` for `api` | `app` | the image builds (about 965 MB) and `peopleos --help` runs inside it; the `app` profile was not run end to end against the database in this build, so treat it as untested and run both as host processes for the demo |
| `web` | build `./web` (nginx) | `127.0.0.1:${WEB_PORT:-5173}` | `app` | nginx proxies `/api/` to `http://api:8000` |
| `keycloak` | Keycloak | `127.0.0.1:${KEYCLOAK_PORT:-8180}` | `keycloak` | optional; the demo login is the built-in e-mail and password check against `user_account` |
| `ollama` | `ollama/ollama:latest` | `127.0.0.1:${OLLAMA_COMPOSE_PORT:-11435}` | `ollama` | optional; most people run Ollama on the host instead |

Every port is bound to `127.0.0.1`, never `0.0.0.0`. The database holds synthetic but realistic
personal data (names, addresses, PAN, Aadhaar, bank accounts), and the API has no TLS in the demo.
Loopback binding means nothing else on the network can reach Postgres, the mocks or the API. The
API (`peopleos run api --host 127.0.0.1`) and the Vite dev server bind the same way.

### First run

1. `uv run peopleos up` starts `db` and `mocks`. It refuses to run without `.env`, and it stops with
   a message when `POSTGRES_PORT` is used by something other than `peopleos-db`. `--low-memory`
   starts only the database. `--app` adds the `app` profile (containers for `api`, `worker` and
   `web`; the host processes below are the tested path).
2. `uv run peopleos doctor` checks `.env`, Python, Docker, the database, Ollama, the mocks port, the
   active profile and the mode.
3. `uv run peopleos db migrate` applies `migrations/NNN_name.sql` in name order, each exactly once,
   then `migrations/_grants.sql`. `uv run peopleos db status` lists applied and pending files. The
   help text mentions pack migrations, but the command reads only `migrations/` today.
4. `uv run peopleos seed` loads `companies/tbo` (people, org units, assets, leave, candidates) into
   the database. `--reset` truncates the data tables first, `--regenerate` rebuilds `people.csv`
   from `org.yaml` before loading, `--seed 42` fixes the random seed.
5. Optional local model: `uv run peopleos hardware plan` shows which local models fit this machine
   and what each download costs in disk; `uv run peopleos hardware pull` (or `peopleos models
   apply`) downloads them through Ollama (`POST /api/pull`) and asks first unless you pass `-y`.
   `hardware check` measures the machine, times the installed model and stores the measurement the
   router reads; `hardware set <profile>` switches profiles.
6. Start the processes, one terminal each:
   `uv run peopleos run api` (`--host 127.0.0.1 --port API_PORT --reload`),
   `uv run peopleos run worker` (`--worker-id worker-1 --poll 0.5`),
   `uv run peopleos run web` (`--port --api-port --install/--no-install`),
   and `uv run peopleos run channels` if you want chat delivery (see below).
   `uv run peopleos run mocks` (`--host --port --fault-rate 0.0`) replaces the `mocks` container
   when you want fault injection from the command line.
7. Open `http://127.0.0.1:5173`. Sign in with one of the demo accounts listed under
   `demo_accounts` in `companies/tbo/org.yaml` and the password held in the `DEMO_PASSWORD` entry
   of `.env`. The [User guide](USER_GUIDE.md#3-demo-accounts) walks through the accounts.

```mermaid
flowchart LR
  B["Browser 127.0.0.1:5173"] --> V["Vite dev server<br/>peopleos run web"]
  V -- "/api proxy" --> A["FastAPI<br/>peopleos run api"]
  A --> P[("PostgreSQL 16 + pgvector<br/>docker compose service db")]
  W["Worker<br/>peopleos run worker"] --> P
  W --> M["Mocks<br/>docker compose service mocks"]
  W --> O["Ollama local model"]
  W -. "escalation or failover" .-> H["Groq / Gemini free tiers"]
  C["Channels runner<br/>peopleos run channels"] --> P
  C --> S["Slack Socket Mode / Teams"]
```

### Chat channels

Slack runs in Socket Mode: the runner opens an outbound websocket, so no public URL and no tunnel
are needed. Set `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN` and `SLACK_SIGNING_SECRET`. Teams needs
`TEAMS_APP_ID` and `TEAMS_APP_PASSWORD`, and Microsoft must be able to reach
`/api/channels/teams/messages`, which this build never exposes on its own. The web channel is the
API itself and needs nothing.

| Command | What it does |
|---|---|
| `uv run peopleos run channels [--poll 2.0] [--once] [--no-socket-mode]` | drains the outbox and keeps the Slack socket open |
| `uv run peopleos channels status` | which channels are configured, link counts, where web links point |
| `uv run peopleos channels link <channel> <external_id> <email> [--yes]` | link a chat identity to an account by hand |
| `uv run peopleos channels unlink <channel> <external_id>` | remove a link |
| `uv run peopleos channels drain [--channel NAME] [--limit 50]` | one outbox sweep |
| `uv run peopleos channels replay <channel> <fixture.json> [--as EMAIL]` | replay a recorded message through the adapter without the real service |

The adapter contract, identity linking and the outbox are in [Channels](CHANNELS.md); the demo
without Slack or Teams is in [Channels](CHANNELS.md#demo-without-slack-or-teams).

## 4. Tests

`uv run peopleos test` runs `ruff check peopleos tests mocks` and then `pytest -m "not ui"`.
`--governance` runs only `-m governance`, `--ui` includes the Playwright tests, `--no-lint` skips
ruff, and extra arguments go to pytest. Despite its help text it does not run mypy; run that
yourself (below). CI runs `uv run pytest -m "not ui and not model" -q`; on 2026-12-29 that selects
321 of the 377 collected tests in 50 files (55 carry `ui`, 1 carries `model`), and `-m governance`
selects 62.

| Marker | Meaning | Needs |
|---|---|---|
| `db` | touches PostgreSQL | a reachable database; skipped with a message when there is none |
| `model` | calls real model providers | `PEOPLEOS_LIVE_MODELS=1`; uses free-tier quota |
| `governance` | the release-blocking governance suite | database |
| `ui` | Playwright through the real web app | four servers (below) and Chromium |
| `slow` | long-running | patience |

One test database. `tests/conftest.py` creates a throw-away database `peopleos_test` once per
session, runs the migrations and seeds with `reset=True`. Never run two pytest sessions at the same
time against the same Postgres: both would own `peopleos_test`. The `scripted` fixture replaces the
model providers with a routing fake, so the default suite calls no model.

### Test layout

| Area | Files (tests collected on 2026-12-29) | What they prove |
|---|---|---|
| Kernel: PDP, guards, identity, crypto, audit | `tests/test_pdp.py` (28), `test_db_guards.py` (12), `test_identity.py` (4), `test_crypto.py` (3), `test_audit_chain.py` (4), `test_company.py` (4), `test_clock.py` (2) | the three enforcement layers, row-level security, step-up, the hash chain |
| Engine and tasks | `test_engine.py` (12), `test_tasks.py` (11), `test_agent_runner.py` (4) | steps, retries, waits, human tasks, confidence gates |
| Models | `test_gateway.py` (14), `test_router.py` (20), `test_models_config.py` (7), `test_models_admin.py` (18), `test_models_cli.py` (4), `test_providers.py` (9), `test_egress.py` (9), `test_models_live.py` (1, marker `model`) | the gateway, the cost-aware router and its cascade, hardware fit, the local override, keys and the Models page, egress |
| PII | `test_pii_patterns.py` (5), `test_pii_leak_guard.py` (13) | the recognisers; the leak gate that CI runs on its own |
| Chat and Inbox | `test_chat_conversations.py` (9), `test_inbox.py` (5), `test_pack_concierge.py` (11), `test_channels.py` (12) | conversations and their lifecycle, the Inbox and its soft delete, the concierge, the Slack and Teams adapters |
| Packs | `test_pack_leave.py` (5), `test_pack_onboarding.py` (5), `test_pack_exit.py` (3), `test_pack_helpdesk.py` (4), `test_pack_hiring.py` (9) | each service line end to end, red-team cases included |
| Rules, policies, privacy, fairness | `test_rules.py` (18), `test_policies.py` (7), `test_privacy.py` (8), `test_fairness.py` (10) | golden tests, the policy editor, DSAR and erasure, adverse impact |
| API, dashboard, tooling | `test_api.py` (7), `test_api_people.py` (7), `test_api_dashboard.py` (3), `test_mocks.py` (4), `test_benchmark.py` (1), `test_scaffold.py` (3), `test_scenarios_cli.py` (1), `test_docs_links.py` (6) | HTTP paths, masking, the dashboard, the mocks, scaffolding, the docs link check |
| Browser (`ui`) | `test_ui_smoke.py` (4), `test_ui_phase5.py` (4), `test_ui_phase6.py` (8), `test_ui_layout.py` (5), `test_ui_responsive.py` (12), `test_ui_chat_history.py` (1), `test_ui_inbox.py` (3), `test_ui_models.py` (2), `test_ui_screenshots.py` (16) | the real web app in Chromium: the fixed-height shell, the three widths, the Inbox, chat History, the Models page; the screenshot walk behind the product tour (see below) |

The counts are from `uv run pytest --collect-only -q` per file. UI tests need the API, the worker,
the web dev server (`PEOPLEOS_WEB_URL`, default `http://127.0.0.1:5173`) and the mocks running,
plus Chromium: `uv run playwright install chromium` once. They skip with instructions when a server
is unreachable and write screenshots to `private/screenshots/`.

### Before you commit

Run what CI runs, in this order. CI (`.github/workflows/ci.yml`) adds `peopleos db migrate` and
`peopleos seed --reset` against a Postgres service, pip-audit (which does not block), and the PII
leak gate `tests/test_pii_leak_guard.py` on its own.

```text
uv run ruff check peopleos tests mocks
uv run ruff format --check peopleos tests mocks
uv run mypy peopleos
uv run pytest -m "not ui and not model" -q
uv run detect-secrets-hook --baseline .secrets.baseline $(git ls-files | grep -v -E 'companies/.*\.csv$|^uv\.lock$|\.(png|woff2|pdf|ico)$')
uv run peopleos docs check          # every relative link and #anchor in docs/, README.md and private/
cd web && npm run build             # tsc -b && vite build; npm run typecheck is tsc -b --noEmit alone
```

The kernel guard. On a pull request CI runs `scripts/check_kernel_untouched.py origin/<base> HEAD`:
a diff that touches both `peopleos/kernel/` and an extension path (`packs/`, `connectors/`,
`peopleos/channels/`, `policies/`, `companies/`) fails unless the commit message carries
`[allow-kernel-change]`. Run `uv run python scripts/check_kernel_untouched.py origin/main HEAD`
yourself first.

### Regenerating the screenshots

The images under `docs/screenshots/` come from a browser test, not from hand-made captures, so
they match the running app. The sequence:

1. `uv run peopleos seed --reset`
2. start `uv run peopleos run api`, `uv run peopleos run worker`, `uv run peopleos run mocks` and
   `uv run peopleos run web`, one terminal each, every one bound to 127.0.0.1
3. `uv run pytest tests/test_ui_screenshots.py -m ui -p no:cacheprovider`

The walk writes 29 images into `docs/screenshots/` under fixed lower-case names (desktop shots
1440 px wide and 900 to 1200 px tall, phone shots 390 × 844, light theme except one dark shot) and
the manifest `private/screenshots/screenshot_manifest.json` (file, viewport, who was signed in,
what the shot shows). The first test files the scenario data; the others sign in and take the shots
in file order, so `-k test_NN` reruns one shot. The test types nothing into password or key fields,
so no secret can appear in a picture. The list of images is in
[docs/screenshots/README.md](screenshots/README.md).

## 5. Full reset and recovery

| What | Command | What is lost |
|---|---|---|
| Working tree | `git status`, then `git stash` or `git checkout -- <path>` | uncommitted edits; `private/`, `.keys/` and `.env` are gitignored and untouched |
| Data, keep the schema | `uv run peopleos seed --reset` | every table in `RESET_TABLES` (`peopleos/company/seed.py`), then a fresh seed |
| Data, keep the schema, no seed options | `uv run peopleos db reset --yes` | the same truncation followed by the default seed; asks first without `--yes` |
| Containers and volumes | `uv run peopleos down --volumes` (asks first) or `docker compose down -v` | the `pgdata` volume: schema, migrations history and everything else; the `ollama` volume if you used that profile |
| Downloaded models | remove them in Ollama | re-download with `peopleos hardware pull` |

`RESET_TABLES` truncates, with restart identity and cascade: retention_job_log, semantic_cache,
doc_chunk, alert, read_access_log, chat_message, chat_conversation, inbox_item_state, notification, outbox, pii_token_vault,
model_payload_log, security_event, reserved_registry_version, rule_evaluation, policy_version,
controls, cost_ledger, audit_event, step_up_token, reserved_action, approval, human_task,
step_run, workflow_run, event_inbox, field_reveal_log, org_config, holiday, delegation,
vault.complaint, diversity_voluntary, dsar_request, consent, candidate, requisition, asset,
leave_ledger, user_account, employment, person, org_unit. Not truncated: `schema_migrations`,
`data_key`, `benchmark_run`, `hardware_measurement`, `eval_run`, `model_calibration`.

So a `seed --reset` keeps the stored benchmark summaries in `benchmark_run`, but the workflow runs,
steps, cost rows and audit events they were computed from are gone. The audit chain starts again at
sequence 1. After `down --volumes` nothing survives; run `up`, `db migrate`, `seed`.

Keys. The master key is `PEOPLEOS_MASTER_KEY` (64 hex chars) or, when that is empty,
`.keys/master.key`, created on first use with mode 600 and gitignored. It wraps the data-encryption
keys stored in `data_key`. If you lose it, every `*_enc` column is unreadable. If you change it, the
rows in `data_key` can no longer be unwrapped, and `data_key` survives `seed --reset`, so change the
master key only together with `down --volumes` or `db reset`. `uv run peopleos crypto rotate
[--yes]` retires the active data key, creates a new one and re-encrypts the person, candidate and
complaint columns (the list is in [Operations](OPERATIONS.md#key-rotation)).

Audit chain. `uv run peopleos audit verify [--start N]` recomputes the hash chain and names the
first bad row. Run it after any restore.

## 6. Concepts

**Kernel and packs.** `peopleos/kernel/` is frozen: engine, PDP, model gateway, crypto, audit,
tasks, the channel contract. A service line is a pack under `packs/<name>/` with its workflows,
skills, agents, rules and API routes, loaded by `peopleos/kernel/registry/loader.py`. CI runs
`scripts/check_kernel_untouched.py`: a diff that touches both `peopleos/kernel/` and `packs/`,
`connectors/`, `peopleos/channels/`, `policies/` or `companies/` fails unless the commit message
carries `[allow-kernel-change]`. Why: adding a service line must never require a kernel edit
([ADR-001](ARCHITECTURE_DECISIONS.md#adr-001-frozen-kernel-everything-else-is-a-pack)).

**Workflow definitions and step types.** YAML in `packs/<name>/workflows/`, parsed into
`WorkflowDef` and `StepDef` in `peopleos/kernel/registry/models.py`. The header has `workflow`,
`version`, `budget_inr` and a `trigger` (`event`, `when`, `subject_type`, `subject_id`, `inputs`,
`acting_as` system or requester). Step types: `skill`, `agent`, `rule`, `human_task`, `wait`,
`parallel`, `subflow`, `emit`, `set`, `end`. A step may carry `on_error` (`retry`, `backoff` as an
ISO duration, `then` as `human_task`, `fail` or `continue`, `owner_role`). A `wait` step has
`until_event`, `match`, `timeout`, `on_timeout` and `reminders`. An `agent` step has `tier`,
`confidence_threshold`, `on_low_confidence` (`human_task`, `fallback_rule`, `fail`),
`fallback_rule` and `review_roles`. `peopleos/kernel/engine/executor.py` runs them.

**Events and idempotency.** `ingest_event` in `executor.py` derives the id
`evt_` + sha256(event type + canonical payload)[:16] when the caller gives none. A repeat of the
same event increments `event_inbox.duplicate_count` and starts no run. Every step gets an
`idem_key`, unique per step, which connector writes send as the `Idempotency-Key` header. Why: a
crash, a retry or a double click must never do a thing twice.

**Runs and tasks.** A run is a `workflow_run` row and its `step_run` rows. The worker claims queued
steps with `FOR UPDATE SKIP LOCKED` (five per tick), requeues claims older than ten minutes, fires
timers and, every 30 seconds, sweeps tasks and reloads rule overrides; a second thread closes chat
conversations that have been quiet for `CHAT_IDLE_MINUTES` every 60 seconds. Run states: running,
waiting, paused, completed, failed, cancelled. Step states: queued, claimed, waiting, human, done,
failed, paused, skipped, compensated. Human work is a `human_task` row of kind approval, review,
exception, outage, budget or security. `peopleos/kernel/tasks/service.py` lets only a human decide, only the
named approver, with requester, subject and approver distinct, and with a step-up token when the
task requires one. Approvers come from `peopleos/kernel/tasks/approvers.py` (section 8). Read
[Engine lifecycle](ARCHITECTURE.md#engine-lifecycle) for the full picture.

**Conversations and the Inbox.** Chat messages belong to a `chat_conversation`
(`migrations/010_chat_conversations.sql`): one active conversation per person and channel, closed
after `CHAT_IDLE_MINUTES` of quiet or on request, then read-only under the History tab; a pending
confirmation expires with its conversation. Tasks, notifications and the person's own requests are
not chat messages: they are Inbox items (`peopleos/kernel/inbox.py`, routes in
`peopleos/api/routers/inbox.py`; keys `task:<id>`, `notification:<id>`, `request:<run_id>`) in
three folders, with per-person read and soft-delete state in `inbox_item_state`
(`migrations/011_inbox.sql`). Every Inbox call passes the PDP (`read:inbox`, `inbox.update`); a
delete hides the item for that person only and is refused with 409 while a decision is waiting on
them. `peopleos/kernel/tasks/waiting.py` names who a task is waiting on (person and role;
confidential routes name nobody). Links in chat replies and notifications point at `/inbox/<key>`.
The decisions behind this are in [Architecture decisions](ARCHITECTURE_DECISIONS.md).

**PDP decisions.** `peopleos/kernel/pdp/pdp.py` answers every action, reads included, with
`ALLOW`, `REQUIRE_HUMAN` or `DENY`. Order: kill switch, then "P3 and complaint content never reach a
model", then the reserved registry, then the agent rules, then system, then the human role matrix
from `config/governance.yaml`. Each decision is written to `rule_evaluation` and to the audit
chain; a read above the bulk threshold inserts an `alert` of kind `bulk_read`. The matrix is in
[Security and privacy](SECURITY_AND_PRIVACY.md#access-matrix);
[ADR-003](ARCHITECTURE_DECISIONS.md#adr-003-the-policy-decision-point-sees-every-action-including-reads) says why reads are included.

**Reserved decisions and step-up.** `governance/reserved_decisions.yaml` (version 1) lists the
decisions only a named human may take: the floor entries `resignation.accept`, `hiring.final`,
`people.disciplinary`, `comp.change`, `policy.exception`, `complaint.route_only` and
`statutory.signoff`, plus the custom `relocation.allowance`. `auto_approve` must be `never`. Three
independent layers enforce this: the PDP returns `REQUIRE_HUMAN` unless an `approval_ref` matches;
`peopleos/kernel/principal.py` refuses the `reserved:execute` scope when a principal is built; and
`migrations/003_guards_and_rls.sql` adds triggers and row-level security that reject the write even
from application code that got it wrong. Step-up re-authentication (`POST /api/auth/step-up`,
`peopleos/kernel/identity/auth.py`) issues a five-minute, single-use token bound to the user and the
task; session tokens last eight hours. See
[ADR-004](ARCHITECTURE_DECISIONS.md#adr-004-reserved-decisions-are-enforced-three-independent-ways).

**Principals.** `peopleos/kernel/principal.py` has three kinds: `human`, `agent` and `system`. An
agent `acting_for` a human never exceeds that human's rights. Agents never see P3 and never get the
actions in `AGENT_NEVER_ACTIONS`: `task.decide`, `task.delegate`, `controls.set`, `policy.publish`,
`policy.activate`, `registry.publish`, `run_dsar`, `erase_personal_data`, `run_retention`. The
seeded agent accounts (`AGENT_ACCOUNTS` in `peopleos/company/seed.py`) are `agent:concierge`,
`agent:doc_verifier`, `agent:provisioner`, `agent:compliance_reader`, `agent:insights`,
`agent:ranker` and `agent:policy_helper`.

**Data classes and tokenisation.** Every skill and agent declares `data_classes` from P0 to P3.
P3 data and complaint content never go to a model. Before any model call,
`peopleos/kernel/models/egress.py` drops the P3 keys, replaces names with `EMP_xxxxxx` tokens (an
HMAC, with the mapping in the encrypted `pii_token_vault`, kept for `vault_ttl`, seven days), runs
the regex recognisers in `peopleos/kernel/pii/patterns.py` (Aadhaar numbers pass a Verhoeff check),
refuses images, and scans the final payload once more. Anything that still looks like PII fails the
call closed. [ADR-007](ARCHITECTURE_DECISIONS.md#adr-007-pii-egress-is-deterministic-and-fails-closed) and
[Model egress](SECURITY_AND_PRIVACY.md#model-egress).

**Model gateway and router: pool, cascade, calibration.** `peopleos/kernel/models/gateway.py`
reads `config/models.yaml` with `config/models.local.yaml` merged over it. A call names a tier,
which is a service level with a confidence gate and a floor task class (T1 0.85, T2 0.75, T3 0.70
and complex work only), and a task class (`simple`, `moderate`, `complex`, `explain`; an agent step
is `simple` unless it sets `task_class`). `peopleos/kernel/models/router.py` scores the input's
complexity from signals only (length, item counts, schema size), then builds the pool: every
enabled model the measured machine can run (`hardware_measurement`), whose provider has a key, that
may see the payload's data classes, that is inside the region allow-list in production and under
the daily hosted budget, ordered cheapest first and skipping any below the capability floor for the
task class. A model's capability is its measured eval accuracy (`eval_run`, at least 10 examples)
or the catalogue's `quality_prior`. The gateway calls the pool in order: an answer below the tier's
gate escalates to the next model (at most `max_escalations`, 2), a provider error or a rate-limit
cooldown fails over (at most `max_failovers`, 2), and the best answer so far is returned. Every
attempt writes a `cost_ledger` row (`attempt_no`, `route_reason`, `escalation`); a success writes
the masked payload and the routing decision to `model_payload_log`.
`peopleos/kernel/models/calibration.py` corrects a model's confidence from measured outcomes once
it has 20 samples for a model and task. `MODELS_RULES_ONLY` or the database switch
`models:rules_only` turns models off. The gateway re-reads the two configuration files and `.env`
within 30 s of a change (`maybe_reload`). Read [Models](MODELS.md#what-happens-on-a-call) and try
`uv run peopleos models route --explain "<text>"`.

**Kill switch.** `peopleos/kernel/controls.py` keeps a `controls` table with `target_type` in
`all`, `pack`, `workflow`, `agent`, `skill`, `connector`, `channel`. The PDP reads it with a
two-second cache. A write while paused is denied; a write while the table is unreadable is also
denied (fail closed); reads continue. The API turns that into HTTP 423. How to use it is in
[Operations](OPERATIONS.md#kill-switch).

**Audit chain.** `peopleos/kernel/audit/chain.py` appends one row per action with
`sha256(canonical row + prev_hash)` under advisory lock 42001; `audit_head()` is a `SECURITY
DEFINER` function from `migrations/005_audit_head.sql`. Revoked grants and a trigger make the table
append-only even for the admin role. `peopleos audit verify` recomputes the chain.
[Audit chain](SECURITY_AND_PRIVACY.md#audit-chain).

**Channels.** The contract lives in `peopleos/kernel/channels/` (inbound and outbound messages,
the outbox); the adapters live outside the kernel in `peopleos/channels/` (`slack.py`, `teams.py`,
`web.py`). Outbound messages go through the outbox with up to eight attempts and exponential backoff
capped at 60 minutes. A chat identity is linked once, anchored on a proven sign-in
([ADR-014](ARCHITECTURE_DECISIONS.md#adr-014-chat-identity-is-linked-once-anchored-on-a-proven-sign-in)).

**Connectors: ensure-before-act and mocks.** `peopleos/kernel/connectors/base.py` offers
`ensure(resource, key, payload, idem_key)`: GET first, POST only when the resource is missing, and
a 409 is answered by reading again. Timeouts, 5xx, 408, 425 and 429 raise a retryable
`ConnectorError`. Connectors are declared in `packs/connectors/connectors.yaml` (`it_assets`,
`it_directory`, `admin_facilities`, `payroll`), each with an owner role and a base URL from
`MOCKS_BASE_URL`. `mocks/app.py` is idempotent and injects faults (`500`, `timeout`, `duplicate`,
`slow`) through `MOCK_FAULT_RATE` or the `X-Mock-Fault` header, with `/_faults`, `/_state`,
`/_calls`, `/_reset` and `/health` for tests.

**Hierarchy: levels and bands.** People sit on a ladder level that maps to a band (B1 to B5), and
rules reference level keys and band keys, never job titles, because titles change and keys do not.
Section 8 has the files.

## 7. Extension points

| Add a | Command | Files created | Then |
|---|---|---|---|
| Pack | `uv run peopleos new pack <name> [--title "..."]` | `packs/<name>/pack.yaml`, `skills.yaml`, `agents.yaml`, `README.md`, `skills.py`, `api.py`, `workflows/request.yaml`, `policies/<name>/eligibility.yaml`, and `tests/test_pack_<name>.py` (from `packs/_template`) | edit the workflow and the rule, `uv run peopleos pack check <name>`, `uv run pytest tests/test_pack_<name>.py`; guide: [Add a service line](ADD_A_SERVICE_LINE.md#step-1-scaffold-2-minutes) |
| Skill | none; edit the pack | an entry in `packs/<name>/skills.yaml` (`name`, `title`, `action`, `is_write`, `data_classes`, `python: skills.py:function`) and the function in `skills.py` taking a `SkillContext` | `pack check` verifies the module exists; built-in skills live in `peopleos/kernel/engine/skills.py` |
| Agent | none; edit the pack | an entry in `packs/<name>/agents.yaml` (`name`, `account`, `title`, `purpose`, `tier`, `confidence_threshold`, `data_classes`, `prompt`, `output_schema`) | the `account` must be one of the seeded agent accounts, or add one to `AGENT_ACCOUNTS` |
| Connector | `uv run peopleos connector generate <name> --openapi FILE [--pack P] [--owner-role it_owner]` | `packs/<name>_connector/pack.yaml` (when the pack is new), an entry in `connectors.yaml` (`kind: http`, `base_url_env: <NAME>_BASE_URL`), one skill per operation in `skills.yaml`, `skills_<name>.py` | add the vendor's routes to `mocks/app.py` for the demo; `uv run peopleos connector list` |
| Policy rule | none; write YAML | `policies/<area>/<rule>.yaml` or `packs/<name>/policies/...` with `rule`, quoted semver `version`, `owner`, `source`, `needs_legal_confirmation`, inputs, steps, outputs, flags, `tests` | `uv run peopleos policies check <file>`, `policies test [rule]`, `policies explain <rule> --inputs '{}'`; guide: [Policy authoring](POLICY_AUTHORING.md) |
| Reserved entry | none; edit YAML | a new entry in `governance/reserved_decisions.yaml` with `auto_approve: never` and an approver chain | the floor entries cannot be removed (`validate_change`); a new registry version needs two distinct human approvers (`ReservedRegistry.publish` in `peopleos/kernel/pdp/registry.py`; there is no API route for it yet, `GET /api/governance` is read-only) |
| Channel | `uv run peopleos new channel <name> [--title "..."]` | `peopleos/channels/<name>.py`, `tests/fixtures/channels/<name>_message.json`, `tests/test_channel_<name>.py` | implement `verify_signature` and `deliver`, add the secrets to `.env.example`, run the test, describe it in [Channels](CHANNELS.md#adding-a-channel) |
| Model or provider | none for a model: edit `config/models.yaml`, or on one machine `config/models.local.yaml` (written by `peopleos models apply` and by the Models page, which can also add an OpenAI-compatible endpoint as a custom model) | a catalogue entry with price, licence, `allowed_data_classes` and a `quality_prior`; the router places it by cost and measured capability, so there is no tier chain to edit | `uv run peopleos models route --explain "<text>"` shows where it lands and `uv run peopleos models eval --model <key>` measures it; a new provider class goes in `peopleos/kernel/models/providers.py`, which is kernel code and needs `[allow-kernel-change]`; see [Changing providers](MODELS.md#changing-providers) |

`uv run peopleos pack list` shows what is loaded. `uv run peopleos pack check <name>` fails on
unknown skills, agents or rules, a human task without assignees or a reserved action, a rule
without golden tests, a failing golden test, a missing Python module, or pack code that reaches into
kernel internals. `uv run peopleos scenarios list` and `scenarios show N` describe the eleven demo
scenes a pack should fit into.

## 8. Hierarchy

Three files under `companies/tbo/`:

| File | Contents |
|---|---|
| `org.yaml` | the company (`headcount_target` 1800, `email_domain` tbo.example), ladders by job family, departments with share, cost centre, family and teams, `band_mix`, `asset_bundles`, `leave_policies`, `approval_chains`, `policy_owners`, `role_holders`, `demo_accounts` |
| `hierarchy.yaml` | ladders (`sde`, `mts`, `l10`) whose level keys map to bands; bands B1 to B5 with `notice_days` (30, 30, 60, 60, 90), `probation_days`, `asset_bundle`, `leave_policy`, `approval_limit_inr`, `can_manage` |
| `holidays.yaml` | the working week (Monday to Friday) and the holiday list |

Named people. `role_holders` names one e-mail per role: `ceo`, `hr_head`, `it_head`,
`finance_controller`, `compliance_lead`, `icc_officer`, `admin_head`, and `hr_bp` per department
with a default. `policy_owners` maps a policy area to a role (asset to `it_head`, leave to
`hr_head`, wfh to `reporting_manager`, travel to `finance_controller`, onboarding to `hr_head`).
A person's roles are the `roles` column of `people.csv`; the demo accounts get theirs from
`demo_accounts[].roles` in `org.yaml`, and the generator adds `hr_ops`, `recruiter`, `it_owner`,
`admin_owner` and `finance_owner` by team and `manager` to anyone with reports.

Generator. `uv run peopleos company generate [PATH] [--seed 42] [--headcount N]`
(`peopleos/company/synth.py`, Faker `en_IN`, deterministic for a seed) writes the demo accounts
first, fills departments by share, draws bands from `band_mix`, and produces `people.csv`,
`diversity_voluntary.csv`, `requisitions.yaml`, `candidates.csv` and `candidate_diversity.csv`.
`uv run peopleos company validate [PATH]` checks `hierarchy.yaml`, `org.yaml` and `people.csv`
against each other; `uv run peopleos company show` prints the ladders and bands.
`peopleos seed --regenerate` runs the generator before loading.

Approver chains end at named humans. A reserved registry entry carries `approver.chain`, a list
such as `[reporting_manager, hr_bp, hr_head]`. `peopleos/kernel/tasks/approvers.py` resolves each
name to a person: `reporting_manager` is `employment.manager_emp_id`; `hr_bp` is
`org_unit.hr_bp_emp_id`, walking up to six levels, else `role_holders.hr_bp` for the department;
`hiring_manager` and `recruiter` come from the requisition; `policy_owner` from `policy_owners`;
`user:<id>` names one account; anything else is a `role_holders` key. When the resolved person is
the requester or the subject, the resolver walks up the manager line (four hops), then
`escalate_to`, then `hr_head`, then `ceo`, and raises `NoApprover` if nobody qualifies. Note that
`approval_chains` in `org.yaml` is validated but not read by the resolver;
`CompanyConfig.approval_chain()` in `peopleos/company/loader.py` has no callers. Diagram 7 in
[Architecture](ARCHITECTURE.md#7-hierarchy-org-units-bands-named-people-approver-chains) draws it.

## 9. Review checklists

New pack:

1. The diff touches nothing under `peopleos/kernel/`. Run
   `uv run python scripts/check_kernel_untouched.py origin/main HEAD` yourself before CI does.
2. `uv run peopleos pack check <name>` passes.
3. `tests/test_pack_<name>.py` covers the happy path and at least one red-team case: a prompt
   injection in free text, a reserved decision attempted by an agent, or a connector fault. Models
   to copy: `tests/test_pack_hiring.py::test_prompt_injection_in_resume_is_quarantined_for_a_person`
   and `tests/test_pack_hiring.py::test_kernel_has_no_reference_to_the_hiring_pack`.
4. Every write skill names a real `action` the PDP knows, and `data_classes` are honest.
5. The pack's `README.md` is written and the UI page that exposes the pack links to it with
   `DocsLink` (`web/src/components/DocsLink.tsx`), as the Hiring page links to
   [the hiring example](ADD_A_SERVICE_LINE.md#the-hiring-example).
6. Golden tests exist for every rule in the pack.
7. `uv run peopleos test` and `uv run mypy peopleos` are green.

Policy change:

1. `uv run peopleos policies check <file>` and `uv run peopleos policies test <rule>` pass, with a
   new golden test for the changed behaviour.
2. The `version` is bumped (semver, quoted) and `source` names the document the rule follows.
3. In the product the change goes draft to proposed to tested to approved to active on the
   Policies page ("Check draft", "Propose version", "Approve", "Activate"). Proposer and approver
   must be two different humans with the `compliance` or `hr_head` role, and approve and activate
   need a fresh step-up ("Re-authenticate and approve", "Re-authenticate and activate").
4. `uv run peopleos policies versions <rule>` shows the new row; the worker picks it up within
   30 seconds. [From draft to active](POLICY_AUTHORING.md#from-draft-to-active).

Model change:

1. `uv run peopleos models eval [--task T] [--tier T1] [--model M] [--limit N] [--write]` on the
   relevant task before and after; compare the accuracy.
2. Open the Model inputs page (or `uv run peopleos models payloads --limit 20`) and confirm the
   payloads still show tokens, not names, and no P3.
3. `uv run peopleos models costs --since-days 7` and the daily hosted budget
   (`daily_hosted_budget_inr`) still make sense; see [Cost meter](MODELS.md#cost-meter).
4. `uv run peopleos models list` shows the catalogue you expect; a disabled model stays disabled.
5. `uv run peopleos models route --explain "<text>" --task-class moderate` shows the order the
   router would try and why the other models are skipped; after `uv run peopleos models apply`,
   `uv run peopleos models plan` answers `nothing to do`.

## 10. Versioning

| Thing | How it is versioned | Where it is recorded |
|---|---|---|
| Policy rules | quoted semver in the YAML (`version: "1.2.0"`); the editor creates `policy_version` rows that move proposed, tested, approved, active (or retired, rejected) | `policy_version`; `peopleos policies versions [rule]` |
| Reserved registry | integer `version` in `governance/reserved_decisions.yaml` (1 today); a published change is a new row and the active row wins | `reserved_registry_version`; `GET /api/governance` |
| Workflows | `version` in the workflow YAML, copied to `workflow_run.workflow_version` when a run starts, so runs can be told apart after a change | `workflow_run` |
| Database schema | `migrations/NNN_name.sql`, three digits, applied in name order exactly once; the next number is 013; `_grants.sql` re-runs after every batch; never edit an applied file, add a new one | `schema_migrations`; `peopleos db status` |
| Code | `peopleos/__init__.py` is `0.1.0`; commits follow Conventional Commits: `type(scope): subject` with types `feat`, `fix`, `test`, `docs`, `style` and scopes such as `kernel`, `cli`, `web`, `packs`, `api`, `benchmark` | `git log` |

## 11. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| HTTP 503 `database_unavailable`; the web says "The database is not running. Run `docker compose up -d db` and try again." | the Postgres container stopped, usually after a reboot | start Docker Desktop, `docker compose up -d db`, retry; data is in the `pgdata` volume |
| `peopleos up` says the port is used by something that is not `peopleos-db` | another Postgres or service on `POSTGRES_PORT` | set `POSTGRES_PORT` (for example 5433) in `.env` and run `peopleos up` again |
| `ollama: model '...' is not installed; run peopleos hardware pull` | the profile's model is missing in Ollama; the router leaves it out of the pool meanwhile | `uv run peopleos models apply` or `uv run peopleos hardware pull`, or set a smaller profile |
| Hosted model answers slow down or stop; `cost_ledger` shows 429 | free-tier rate limit | nothing to do: the gateway waits out the cooldown (`retry_after` or 15 s) and moves on to the next model in the router's pool; to stop model calls entirely set `MODELS_RULES_ONLY=true` or use "Switch to rules-only" on the Controls page |
| Writes return HTTP 423 `{"error": "paused"}` | the kill switch is on | an `hr_head` resumes on the Controls page; see [Operations](OPERATIONS.md#kill-switch) |
| The Models page says `cannot run here: ...`, or `models plan` blocks a download | the model needs more RAM or VRAM than this machine has, more disk than is free, or its licence is not on the vetted list | `uv run peopleos hardware plan` explains the fit; pick a smaller model or free the space |
| A chat button answers that the confirmation expired | the conversation closed after `CHAT_IDLE_MINUTES` of quiet, or was closed from History | ask again in the new conversation; nothing was submitted |
| `DELETE /api/inbox/{key}` answers 409 | the item is a decision still waiting on you | decide it first; a delete only hides an item from your own folders |
| pytest fails with database errors or hangs on `peopleos_test` | two pytest sessions at once, or a left-over session | wait for the other session; run one session per Postgres |
| Files show as modified after checkout on Windows, or scripts fail on `\r` | line endings | `.gitattributes` sets `* text=auto eol=lf`; run `git add --renormalize .` after changing `core.autocrlf`, and keep editors on LF |
| UI tests skip with "chromium not installed for Playwright" | browsers not downloaded | `uv run playwright install chromium` |
| `python`, `pytest` or `peopleos` is "not found" or imports the wrong packages | the virtual environment is not active | prefix every command with `uv run`; uv picks the project environment from `uv.lock` |
| `docker compose --profile app up` fails to build or start | the image needs network access to pull `python:3.12-slim` and `ghcr.io/astral-sh/uv`; a stale `.env` port clashes with a host process on 8000 or 5173 | pull the base images once, stop the host `api` and `web` processes first, or run `api`, `worker` and `web` as host processes (section 3) |

## 12. Scaling notes

This is a single-node demo. What the design allows, and what it does not:

* Workers. Steps are claimed with `FOR UPDATE SKIP LOCKED`, so several `peopleos run worker
  --worker-id <name>` processes can share one database without a broker. Each uses a pool of at
  most eight connections (`peopleos/kernel/db.py`, `max_size=8`).
* Pool sizes. The API and each worker open their own pool (min 1, max 8, ten-second wait). Raise
  Postgres `max_connections` before you raise pool sizes.
* pgvector. Document chunks and the semantic cache live in `doc_chunk` and `semantic_cache` with
  FastEmbed vectors ([ADR-011](ARCHITECTURE_DECISIONS.md#adr-011-embeddings-with-fastembed-onnx-vectors-in-pgvector));
  `uv run peopleos rag status` reports them.
* Keys. `KmsKeyProvider` in `peopleos/kernel/crypto/keyring.py` is a template that raises
  `NotImplementedError`; `get_envelope()` in `peopleos/kernel/crypto/envelope.py` always builds the
  local keyring. A cloud KMS needs that provider implemented and a setting to select it.
* Hosted-model budget. `daily_hosted_budget_inr` (150 INR list price per day) and
  `hosted_requests_per_minute` (10) in `config/models.yaml` are the levers; past the daily budget
  hosted models are skipped and the local model carries the load.
* The engine is PostgreSQL only, on purpose: one durable store for runs, steps, events, tasks and
  the audit chain, and no broker to operate. Read
  [ADR-002](ARCHITECTURE_DECISIONS.md#adr-002-durable-workflows-on-postgresql-only) before
  proposing a queue.
* Telemetry. `opentelemetry-api` and `opentelemetry-sdk` are declared in `pyproject.toml` but not
  imported anywhere yet; what exists is JSON logging and the tables listed in
  [Operations](OPERATIONS.md#monitoring).
