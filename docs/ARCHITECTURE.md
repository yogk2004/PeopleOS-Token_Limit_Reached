[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md)

# Architecture

**Who this is for.** A developer who has never seen PeopleOS and needs a map before reading code.
It explains the layers, the one path every request and every workflow step takes, the three
places a reserved decision is enforced, how a model call is routed and metered, and where each
table, router, command and page lives. Every statement here was checked against the repository on
2026-12-29. The reasons behind the big choices are in [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md);
this document links the relevant ADR where a choice shows up.

## Contents

1. [The system in one paragraph](#the-system-in-one-paragraph)
2. [Diagrams](#diagrams)
3. [Repository layout](#repository-layout)
4. [The kernel, module by module](#the-kernel-module-by-module)
5. [Engine lifecycle](#engine-lifecycle)
6. [API routers](#api-routers)
7. [CLI command groups](#cli-command-groups)
8. [Web app structure](#web-app-structure)
9. [One model call, end to end](#one-model-call-end-to-end)
10. [Where to look when](#where-to-look-when)

## The system in one paragraph

PeopleOS is a Python 3.12 service (FastAPI, Pydantic v2, psycopg 3) over PostgreSQL 16 with
pgvector, a React + Vite + TypeScript web app styled with Tailwind v4, and a set of thin adapters
for Slack and Microsoft Teams. The code is split into a **frozen kernel** (`peopleos/kernel/`) and
**extension points** (`packs/`, `policies/`, `companies/`, `config/`, `governance/`,
`peopleos/channels/`). A pack declares workflows in YAML; the kernel's engine runs them as durable
rows in Postgres; every step passes a kill switch and the Policy Decision Point (PDP) before it
does anything; decisions that the brief reserves for a named human can only be completed through a
step-up verified approval, which the database checks again in triggers. Model calls go through one
gateway that masks personal data, picks the cheapest model the measured machine can run that is
capable enough for the task, escalates when a cheap answer is not confident enough, and writes a
cost row and a masked copy of the payload for every attempt. People see their tasks and notices in
an Inbox and talk to the concierge in chat conversations that close when idle. Nothing is
estimated: the dashboard and the benchmark read the tables the runs wrote
([MEASUREMENT.md](MEASUREMENT.md)). Why a frozen kernel: [ADR-001](ARCHITECTURE_DECISIONS.md#adr-001-frozen-kernel-everything-else-is-a-pack).

Ports, all bound to 127.0.0.1 (`peopleos/settings.py`, `docker-compose.yml`, `web/vite.config.ts`):

| Process | Port | Where it is set |
|---|---|---|
| API (FastAPI, uvicorn) | 8000 | `API_PORT`; `peopleos run api` |
| Web (Vite dev server, proxies `/api` to the API) | 5173 | `WEB_PORT`; `peopleos run web` |
| Mocks (IT, Admin, Payroll) | 8100 | `MOCKS_PORT`; `peopleos run mocks` or Compose service `mocks` |
| PostgreSQL 16 + pgvector | 5432 | `POSTGRES_PORT`; Compose service `db` |
| Ollama (native) | 11434 | `OLLAMA_BASE_URL`; the Compose `ollama` profile publishes 11435 instead |
| Keycloak (optional, Compose profile `keycloak` only) | 8180 | `KEYCLOAK_PORT`; not used by any code path |

## Diagrams

Each diagram is self-contained so it can be reused in a PDF guide. The caption says what it shows;
the "read it like this" line says where to start.

### 1. Layers

Caption: the eight layers and which one talks to which. Read it like this: start at the web app on
the top left, follow the arrows into the API, then into the kernel, and see that packs, models,
channels and mocks all hang off the kernel, never off each other.

```mermaid
flowchart TB
  subgraph Web["Web app: web/ (React, Vite, TypeScript, Tailwind v4) on 127.0.0.1:5173"]
    UI["Pages, components, lib/api.ts"]
  end
  subgraph API["API: peopleos/api (FastAPI) on 127.0.0.1:8000"]
    R["Kernel routers under /api"]
    PR["Pack routers from packs/*/api.py"]
    CR["Channel webhooks from peopleos/channels/api.py"]
  end
  subgraph Kernel["Frozen kernel: peopleos/kernel"]
    ENG["Engine (durable steps)"]
    PDP["Policy Decision Point"]
    TASKS["Human tasks"]
    GW["Model gateway"]
    RULES["Rules engine"]
    AUD["Audit chain"]
  end
  subgraph Packs["Extension points"]
    PK["packs/: onboarding, exit, leave, helpdesk,<br/>concierge, hiring_example, connectors"]
    POL["policies/: rule files and the handbook"]
    CO["companies/tbo: org, hierarchy, people"]
    CFG["config/ and governance/"]
  end
  subgraph Data["Data: PostgreSQL 16 + pgvector on 127.0.0.1:5432"]
    DB[("Tables with row-level security,<br/>guard triggers, hash-chained audit")]
  end
  subgraph Models["Models"]
    OL["Ollama, local, 127.0.0.1:11434"]
    HO["Groq and Gemini free tiers, hosted"]
  end
  subgraph Channels["Channels: peopleos/channels"]
    SL["Slack (Socket Mode)"]
    TM["Teams (Bot Framework)"]
  end
  subgraph Mocks["Mocks: mocks/app.py on 127.0.0.1:8100"]
    MK["IT, Admin and Payroll mock APIs"]
  end
  UI -->|"/api through the Vite proxy"| R
  R --> Kernel
  PR --> Kernel
  CR --> Kernel
  SL --> CR
  TM --> CR
  Kernel --> DB
  Kernel -.->|"loads at start"| Packs
  GW --> OL
  GW --> HO
  ENG -->|"connectors (ensure-before-act)"| MK
```

### 2. Request flow

Caption: what happens to one browser request. Read it like this: top to bottom, one arrow per hop;
the PDP and the database's row-level security are two separate checks and both always run.

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser (web/src/lib/api.ts)
  participant V as Vite dev server :5173
  participant F as FastAPI :8000 (peopleos/api/app.py)
  participant D as deps.py (principal, human, require_roles, tx)
  participant P as PDP (peopleos/kernel/pdp/pdp.py)
  participant S as Router or pack endpoint
  participant PG as PostgreSQL (app role, RLS on)
  B->>V: GET /api/people with Authorization: Bearer token
  V->>F: proxy /api to 127.0.0.1:8000
  F->>D: decode the HS256 token into a Principal (401 if missing or bad)
  D->>PG: begin tx; set app.user_id, app.roles, app.emp_id, app.org_unit
  F->>S: call the endpoint with Principal, Kernel and the connection
  S->>P: decide(action, resource, data classes, purpose)
  P->>PG: append audit_event (pdp:...) and rule_evaluation
  P-->>S: ALLOW, REQUIRE_HUMAN or DENY with the rule that fired
  S->>PG: query; RLS policies in migrations/003 filter the rows
  PG-->>S: only the rows this principal may see
  S-->>B: JSON; P3 fields masked unless a reveal with a logged purpose
  Note over F,PG: DatabaseUnavailable -> 503 with a fix hint, PolicyDenied -> 403, KillSwitchActive -> 423, TaskError -> 409
```

### 3. Governed flow

Caption: the life of a workflow step, from the event that starts a run to the audit row. Read it
like this: follow the solid path through the kill switch and the PDP; the three PDP answers fan out
to the right; the reserved branch loops back into the PDP with an approval reference.

```mermaid
flowchart TD
  EV["Event: POST /api/events or a pack entry function"] --> IN["Engine.ingest_event<br/>event_id = evt_ + sha256(type + canonical payload)[:16]"]
  IN -->|"new event id"| RUN["workflow_run row, state running"]
  IN -->|"same id again"| DUP["event_inbox.duplicate_count + 1, nothing starts"]
  RUN --> SR["step_run rows, idem_key = run_id/branch_id/step_id"]
  SR --> CLAIM["Worker claims queued steps FOR UPDATE SKIP LOCKED"]
  CLAIM --> KS{"Kill switch<br/>(controls table, 2 s cache)"}
  KS -->|"paused or unreadable"| PAUSE["step and run paused, security audit row"]
  KS -->|"live"| PDP{"PDP.decide"}
  PDP -->|"ALLOW"| DO["dispatch: skill, rule, agent, wait, parallel, subflow, emit, set"]
  PDP -->|"REQUIRE_HUMAN"| HT["human_task kind approval, reason reserved,<br/>named approvers from the org chart"]
  PDP -->|"DENY"| DENY["step failed, security task to hr_head, run failed"]
  HT --> SU["approver re-enters the password: step_up_token, 5 minutes"]
  SU --> APR["approval row (trigger: human, step-up, separation of duties)"]
  APR --> REQ["step requeued with the approval reference"]
  REQ --> PDP2{"PDP again: rule reserved.approved?"}
  PDP2 -->|"yes"| RA["reserved_action row (trigger checks task and approval, then immutable)"]
  RA --> DO
  DO --> OUT["step done, next step enqueued"]
  OUT --> AUD["audit_event appended: hash = sha256(row + prev_hash)"]
  HT --> AUD
  DENY --> AUD
```

### 4. Three-layer enforcement

Caption: the three independent places that stop an agent, or anyone without an approval, from
completing a reserved decision ([ADR-004](ARCHITECTURE_DECISIONS.md#adr-004-reserved-decisions-are-enforced-three-independent-ways)).
Read it like this: left to right; a request has to get past all three, and each layer would hold
on its own.

```mermaid
flowchart LR
  A["Someone or something attempts a reserved action<br/>(resignation.accept, hiring.reject, fnf.release, ...)"] --> L1
  subgraph L1["Layer 1: Policy Decision Point (peopleos/kernel/pdp/pdp.py)"]
    L1a["A reserved-registry action answers REQUIRE_HUMAN<br/>unless the request carries a verified approval for this task and action"]
    L1b["AGENT_NEVER_ACTIONS: task.decide, task.delegate, controls.set, policy.publish,<br/>policy.activate, registry.publish, run_dsar, erase_personal_data, run_retention"]
  end
  L1 --> L2
  subgraph L2["Layer 2: principal construction (peopleos/kernel/principal.py, identity/auth.py)"]
    L2a["Principal.agent() raises if the scopes contain reserved:execute"]
    L2b["agent tokens are minted from the agent account's scopes and never carry it"]
    L2c["an agent's database context is the human it acts for: it never exceeds that person"]
  end
  L2 --> L3
  subgraph L3["Layer 3: PostgreSQL triggers and RLS (migrations/003_guards_and_rls.sql)"]
    L3a["approval_guard: approver is an active human, step_up_verified for reserved, not the subject or requester"]
    L3b["human_task_guard: only a human decides; a reserved approval needs a step-up verified approval row"]
    L3c["reserved_action_guard: a matching approved task and approval, then the row is immutable"]
    L3d["employment_status_guard: on_notice needs a recorded resignation.accept"]
    L3e["audit_event append-only; row-level security on every people table"]
  end
```

### 5. Model routing

Caption: one agent step becoming one gateway call, and the rows it leaves behind. Read it like
this: top to bottom; the router builds the pool for this call from the measured machine and the
measured capabilities; the loop in the middle is the cascade (escalate after a weak answer, fail
over after an error, at most two of each); the right column is the evidence (ledger, payload log,
calibration).

```mermaid
flowchart TD
  ST["Agent step (type agent; tier from the step or the agent, T1 by default;<br/>task_class from the step, simple by default)"] --> AR["GatewayAgentRunner (peopleos/kernel/models/agent_runner.py)"]
  AR --> GW["ModelGateway.complete (peopleos/kernel/models/gateway.py)<br/>maybe_reload: re-read config/models.yaml, config/models.local.yaml and .env when they changed (checked at most every 30 s)"]
  GW --> RO{"rules-only mode on?"}
  RO -->|"yes"| NOM["ModelUnavailable -> confidence 0 -> a named human reviews"]
  RO -->|"no"| EG["EgressFilter: drop P3 keys, tokenise names into pii_token_vault,<br/>mask identifiers in free text, refuse if one remains"]
  EG --> RT["Router.plan (peopleos/kernel/models/router.py)"]
  RT --> CX["ComplexityScorer: signals only (input length, item count, schema size, task class);<br/>the tier's floor class can raise it, the person never does"]
  RT --> CAP["Capacity: the latest hardware_measurement (free RAM, VRAM, installed models, Ollama up)"]
  RT --> Q["capability per model: latest eval_run per task with n >= 10, else quality_prior<br/>(labelled measured or assumed)"]
  CX --> POOL["pool: enabled, runnable here, key present, data classes allowed,<br/>region allowed in production, daily hosted budget left,<br/>capability >= the floor for the class; cheapest first"]
  CAP --> POOL
  Q --> POOL
  POOL --> EL{"next candidate, and run budget left for its estimate?"}
  EL -->|"none left"| NOM
  EL -->|"call"| PV["provider adapter over httpx: Ollama /api/chat,<br/>OpenAI-compatible /chat/completions (Groq, custom), Gemini generateContent"]
  PV -->|"ProviderError or cooldown"| LEDE["cost_ledger row with status error; failover (max_failovers 2)"]
  LEDE --> EL
  PV -->|"answer"| LED["cost_ledger row: tokens, cost_inr, list_cost_inr, credits_used_usd,<br/>compute_seconds, price_table_version, attempt_no, route_reason, escalation"]
  LED --> GATE{"confidence >= the tier's min_confidence,<br/>valid JSON, not a refusal?"}
  GATE -->|"no, and escalations left (max_escalations 2)"| EL
  GATE -->|"yes, or no escalation left: best answer so far"| PL["model_payload_log row: masked payload, fields_sent, fields_dropped,<br/>response summary with the routing plan and every attempt"]
  PL --> CAL["Calibrator: raw confidence -> measured accuracy<br/>from model_calibration bins for this model and agent"]
  CAL --> TH{"confidence >= the step's threshold?"}
  TH -->|"yes"| GO["step completes with the detokenised answer"]
  TH -->|"no"| REV["review task to review_roles (default hr_bp), or a fallback rule"]
```

### 6. Database entity relationships

Caption: the core tables, keys and a few telling columns each, as created by `migrations/001` to
`migrations/012`. Read it like this: `person` and `workflow_run` are the two hubs; everything on
the left is the system of record, everything on the right is what a run writes. Solid lines are
foreign keys in the schema; the label names the column. Links by a plain `run_id` column without a
foreign key are drawn the same way for readability.

```mermaid
erDiagram
  org_unit ||--o{ org_unit : parent_id
  org_unit ||--o{ employment : org_unit_id
  person ||--o{ employment : person_id
  person ||--o{ user_account : person_id
  person ||--o{ dsar_request : person_id
  employment ||--o{ leave_ledger : emp_id
  user_account ||--o{ channel_identity : user_id
  user_account ||--o{ step_up_token : user_id
  user_account ||--o{ approval : approver_user_id
  user_account ||--o{ chat_conversation : user_id
  user_account ||--o{ inbox_item_state : user_id
  event_inbox ||--o{ workflow_run : trigger_event_id
  workflow_run ||--o{ step_run : run_id
  workflow_run ||--o{ human_task : run_id
  workflow_run ||--o{ cost_ledger : run_id
  workflow_run ||--o{ model_payload_log : run_id
  workflow_run ||--o{ pii_token_vault : run_id
  workflow_run ||--o{ audit_event : run_id
  human_task ||--o{ approval : task_id
  human_task ||--o{ reserved_action : task_id
  approval ||--o| reserved_action : approval_id

  person {
    text person_id PK
    text name_token UK
    text email UK
    text aadhaar_enc
    timestamptz anonymised_at
  }
  employment {
    bigserial row_id PK
    text emp_id
    text person_id FK
    text status
    timestamptz valid_to
  }
  user_account {
    text user_id PK
    text kind
    text_array roles
    text_array scopes
  }
  org_unit {
    text unit_id PK
    text kind
    text parent_id FK
    text hr_bp_emp_id
  }
  leave_ledger {
    bigserial entry_id PK
    text emp_id
    text leave_type
    numeric days
    text entry_kind
  }
  workflow_run {
    text run_id PK
    text workflow_id
    text state
    numeric cost_inr
    text trigger_event_id
  }
  step_run {
    bigserial step_run_id PK
    text run_id FK
    text idem_key UK
    text state
    boolean human_touch
  }
  human_task {
    text task_id PK
    text kind
    text status
    text decision_id
    jsonb chain
  }
  approval {
    bigserial approval_id PK
    text task_id FK
    text approver_user_id FK
    boolean step_up_verified
  }
  reserved_action {
    bigserial id PK
    text decision_id
    text task_id FK
    bigint approval_id FK
  }
  step_up_token {
    text token_id PK
    text user_id FK
    timestamptz expires_at
    timestamptz used_at
  }
  audit_event {
    bigserial seq PK
    text action
    text decision
    text prev_hash
    text hash UK
  }
  event_inbox {
    text event_id PK
    text event_type
    text run_id
    int duplicate_count
  }
  pii_token_vault {
    text run_id PK
    text token PK
    text value_enc
    timestamptz expires_at
  }
  model_payload_log {
    bigserial id PK
    text model
    jsonb fields_sent
    jsonb fields_dropped
    text masked_payload
  }
  cost_ledger {
    bigserial id PK
    text kind
    numeric cost_inr
    numeric list_cost_inr
    text price_table_version
    int attempt_no
    text route_reason
    boolean escalation
  }
  controls {
    text target_type PK
    text target_id PK
    boolean paused
    text reason
  }
  dsar_request {
    text request_id PK
    text person_id
    text request_type
    timestamptz sla_due
  }
  retention_job_log {
    bigserial id PK
    text entity
    text action
    int affected
  }
  channel_identity {
    text channel PK
    text external_id PK
    text user_id FK
    text verified_by
  }
  chat_conversation {
    bigserial id PK
    text user_id FK
    text channel
    text status
    timestamptz last_message_at
  }
  inbox_item_state {
    text user_id PK
    text item_kind PK
    text item_id PK
    timestamptz read_at
    timestamptz deleted_at
  }
  policy_version {
    bigserial id PK
    text rule_id
    text semver
    text status
    boolean step_up_verified
  }
```

### 7. Hierarchy: org units, bands, named people, approver chains

Caption: how a role name in a workflow becomes a named person on a task. Read it like this: the
left column is the company shape, the middle is the policy quantities that hang off bands, and
everything feeds the resolver at the bottom.

```mermaid
flowchart TD
  subgraph ORG["Org units (org_unit.kind), from companies/tbo/org.yaml"]
    C["company: TBO (synthetic tenant)"] --> D["department (9): engineering, product, sales, supply,<br/>finance, hr, it, admin, operations"]
    D --> T["team"]
  end
  subgraph LAD["Ladders and bands, from companies/tbo/hierarchy.yaml"]
    L["ladders: sde (L1-L5), mts (L1-L5), l10 (L1-L10)"] --> B["bands B1..B5 carry notice_days, probation_days,<br/>asset_bundle, leave_policy, approval_limit_inr"]
  end
  E["employment row: emp_id, manager_emp_id, level_key, band_key"] --> T
  E --> L
  RH["role_holders: ceo, hr_head, it_head,<br/>finance_controller, compliance_lead, icc_officer"]
  AC["approval_chains and policy_owners (org.yaml)"]
  RR["reserved registry: governance/reserved_decisions.yaml,<br/>7 floor entries plus custom ones, each with an approver chain"]
  RES["ApproverResolver (peopleos/kernel/tasks/approvers.py):<br/>reporting_manager and hr_bp from employment and org_unit,<br/>hiring_manager and recruiter from the requisition,<br/>policy_owner from the map, other roles from role_holders"]
  E --> RES
  RH --> RES
  AC --> RES
  RR --> RES
  RES --> HT["human_task.chain: named people in order;<br/>never the subject or the requester (walks up to the manager, then the escalation role, then hr_head)"]
```

### 8. Pack layout

Caption: the files of a pack, as `packs/_template` lays them out and `packs/onboarding` uses them.
Read it like this: everything inside the box ships with the pack; the three boxes outside are what
the kernel and CI do with it.

```mermaid
flowchart LR
  subgraph P["packs/NAME/ (copied from packs/_template by peopleos new pack NAME)"]
    M["pack.yaml: pack, version, title, owner_role, requires_kernel, docs"]
    W["workflows/*.yaml: trigger, budget_inr, steps (onboarding.yaml: 25 top-level steps, one parallel step with 4 branches)"]
    SY["skills.yaml: name, action, is_write, data_classes, python or builtin"]
    SP["skills.py: the functions skills.yaml points at"]
    AG["agents.yaml: account, tier, confidence_threshold, prompt, output_schema (optional)"]
    PO["policies/NAME/*.yaml: rule files with golden tests (template only; the shipped packs keep rules under policies/)"]
    API["api.py: a FastAPI router the app mounts under /api"]
    RD["README.md"]
    MG["migrations/*.sql: applied by peopleos db migrate (optional)"]
  end
  CN["packs/connectors/connectors.yaml: it_assets, it_directory, admin_facilities, payroll, each with an owner role"]
  TT["tests/test_pack_NAME.py from test_pack.py.tmpl"]
  REG["Registry (peopleos/kernel/registry/loader.py) validates every file; duplicate names across packs are an error"]
  CI["scripts/check_kernel_untouched.py: a change that touches packs/ and peopleos/kernel/ together fails CI"]
  P --> REG
  CN --> REG
  P --> TT
  P --> CI
```

### 9. Channel flow

Caption: one chat message from Slack, Teams or the web, and one notification going back out.
Read it like this: inbound on the left flows right to the concierge and back; the outbound path
at the bottom starts from any workflow's `notify()` call. The web app reads notifications and tasks
from the Inbox API (`/api/inbox`), never from the chat thread.

```mermaid
flowchart LR
  subgraph IN["Inbound"]
    S["Slack: Socket Mode thread in peopleos run channels,<br/>or Events API POST /api/channels/slack/events, /interactions, /commands"]
    T["Teams: Bot Framework POST /api/channels/teams/messages (RS256 JWT verified)"]
    W["Web: POST /api/chat/messages (the login is the identity)"]
  end
  S --> AD["adapter.receive -> InboundMessage<br/>(SlackAdapter, TeamsAdapter in peopleos/channels)"]
  T --> AD
  AD --> DI["dispatch.handle (peopleos/channels/dispatch.py)"]
  DI --> ID{"channel_identity row for this user?"}
  ID -->|"no"| LK["link once: six-digit code made in the web app (POST /api/channels/link-code)<br/>or the workspace's verified e-mail"]
  ID -->|"yes"| PRN["load_principal: the person's own roles and scopes"]
  LK --> PRN
  W --> CZ
  PRN --> CZ["concierge pack (packs/concierge): file under the active conversation for this channel<br/>(a new one after CHAT_IDLE_MINUTES of quiet) -> complaint screen in code -> exact commands -><br/>embedding nearest intent -> T1 model only if still unsure -> confirm -> engine or human task"]
  CZ --> OM["OutboundMessage (text, actions, link, footnote)"]
  OM --> RN["adapter.render: Slack blocks, Teams Adaptive Card, or JSON for the web"]
  RN --> RP["reply where the message came from"]
  NT["notify() from any workflow step"] --> NO["notification row: shown in the web app's Inbox (/inbox), never in Chat"]
  NT --> OB["outbox row per linked chat channel"]
  OB --> DR["outbox.drain: FOR UPDATE SKIP LOCKED, back-off, gives up after 8 attempts"]
  DR --> DL["adapter.deliver: Slack DM via chat.postMessage, Teams proactive message"]
```

### 10. Hardware profiles

Caption: `config/hardware_profiles.yaml` says what a class of machine is expected to carry;
`peopleos hardware check` measures the actual machine and stores a `hardware_measurement` row, and
the router builds its pool from that row, so the profile is an expectation and the measurement
decides. Read it like this: the profile on the left sets expectations; the measurement in the
middle is what the router reads; the right side is what happens to each local model in the
catalogue and where the hosted models come in.

```mermaid
flowchart LR
  ENV["HARDWARE_PROFILE in .env<br/>(peopleos hardware set PROFILE)"] --> P4
  ENV --> P8
  ENV --> P16
  subgraph P4["ram_4gb (default)"]
    A1["expects qwen2.5-1.5b-local (Q4_K_M, about 1.0 GB download)"]
    A2["expected RAM 2.3 GB in total (model 1.3), concurrency 1"]
    A3["Presidio off, OCR plain_text, embeddings loaded lazily"]
  end
  subgraph P8["ram_8gb"]
    B1["expects qwen2.5-7b-local (about 4.7 GB download)"]
    B2["expected RAM 6.2 GB in total (model 4.8), concurrency 2"]
    B3["Presidio on (en_core_web_sm), OCR rapidocr"]
  end
  subgraph P16["ram_16gb"]
    C1["expects qwen2.5-14b-local, with 7b also installed"]
    C2["expected RAM 11.0 GB in total (model 9.5), concurrency 4"]
    C3["Presidio on, OCR rapidocr, embeddings loaded at start"]
  end
  P4 --> HC["peopleos hardware check (peopleos/kernel/hardware.py, MachineSpecs):<br/>RAM, free RAM, VRAM, CPU, disk, Ollama, installed models;<br/>times each installed model once (measure_model) -> hardware_measurement row"]
  P8 --> HC
  P16 --> HC
  HC --> FIT["classify, per local model in the catalogue: installed, downloadable or cannot run here<br/>(its RAM need against free VRAM and RAM; speed measured or estimated; licence vetted or not)"]
  FIT --> PLAN["peopleos hardware plan, peopleos models plan, the Models page:<br/>what fits, download sizes, who would answer each task class and at what cost"]
  HC --> RT["Router.Capacity from the latest measurement: the pool holds only models that run here now"]
  RT --> H["hosted models on every machine when their keys are set:<br/>Groq and Gemini free tiers, synthetic data only; custom OpenAI-compatible endpoints, P0 and P1 only"]
  H --> EMB["embeddings always local: BAAI/bge-small-en-v1.5, 384 dimensions, FastEmbed (ONNX, CPU)"]
```

## Repository layout

Every top-level entry, one line each (`ls -la` at the repository root).

| Path | What it is |
|---|---|
| `peopleos/` | The Python package: `kernel/` (frozen core), `api/` (FastAPI app and routers), `cli/` (Typer commands), `channels/` (Slack, Teams, web adapters), `benchmark/` (harness and metrics), `company/` (synthetic company loader, generator, seeder), `settings.py`, `worker.py`. |
| `packs/` | Service lines: `_template`, `concierge`, `connectors`, `exit`, `helpdesk`, `hiring_example`, `leave`, `onboarding`. Each is YAML plus a small `skills.py` and `api.py`. |
| `policies/` | Rule files by domain (`exit/`, `leave/`, `onboarding/`, `statutory/`) and the company handbook in `handbook/*.md` that the helpdesk retrieves from. |
| `companies/tbo/` | The synthetic tenant: `org.yaml`, `hierarchy.yaml`, `holidays.yaml`, `people.csv` (1,843 people), `candidates.csv`, `requisitions.yaml`, two voluntary diversity CSVs, `policies/*.md`. All fictional. |
| `config/` | `models.yaml`, `hardware_profiles.yaml`, `governance.yaml` (access matrix, retention), `benchmark.yaml`, `eval/` (labelled eval sets), `wslconfig.example`; `models.local.yaml` is gitignored and holds this machine's model choices, merged over `models.yaml` at load. |
| `governance/` | `reserved_decisions.yaml`: the reserved-decision registry. |
| `migrations/` | Plain SQL, applied in name order once: `001_core_record` to `012_routing` (`010_chat_conversations`, `011_inbox`, `012_routing` are the newest), plus `_grants.sql` after every batch. |
| `mocks/` | `app.py`, a FastAPI stand-in for IT, Admin and Payroll with fault injection; `Dockerfile`. |
| `web/` | The React app: `src/pages`, `src/components`, `src/lib`, `src/styles`, `vite.config.ts`. |
| `tests/` | pytest suite (`test_*.py`, `conftest.py`, `fixtures/`). Markers: `db`, `model`, `governance`, `ui`, `slow`. |
| `scripts/` | `check_kernel_untouched.py` (CI guard) and `db-init/01-app-role.sh` (creates the non-superuser app role when the Compose database starts). |
| `docs/` | This folder. |
| `private/` | Gitignored. Benchmark results (`private/benchmarks/<tag>.json`), screenshots and working notes. |
| `.github/workflows/ci.yml` | CI: ruff, mypy, kernel guard, migrate and seed, pytest, pip-audit, detect-secrets, PII leak guard; a second job builds the web app. |
| `docker-compose.yml` | Services `db` and `mocks` by default; profiles `app` (api, worker, web), `keycloak`, `ollama`. Every port on 127.0.0.1. |
| `Dockerfile`, `.dockerignore` | The `api` and `worker` image: python:3.12-slim, `uv sync --frozen` from the hashed lock, no dev extras; `.env`, `.keys/` and `private/` never enter the build context. |
| `pyproject.toml`, `uv.lock`, `requirements.lock.txt` | Project metadata, the `peopleos` console script, locked dependencies (`exclude-newer = 2026-12-19`). |
| `README.md`, `.env.example`, `.gitattributes`, `.gitignore`, `.secrets.baseline` | Entry text, the environment template, line-ending rules, ignore rules, the audited detect-secrets baseline. |
| `.env` | Local secrets. Never read it, never commit it. |
| `.venv/`, `.hypothesis/`, `.mypy_cache/`, `.ruff_cache/`, `.git/` | Tool state. Ignored. |

## The kernel, module by module

The kernel is the small, stable core. Packs never import private kernel internals; they use the
documented extension points (workflow YAML, skill manifests, agent manifests, connector manifests,
policy files). A CI check fails when a pack change also changes anything under `peopleos/kernel/`.
Each entry below is the module's own docstring, shortened.

| Module | Purpose | Key names |
|---|---|---|
| `bootstrap.py` | Wires the kernel from configuration. One place builds the engine for the API, the worker, the CLI and the tests. | `Kernel` (settings, db, company, registry, governance, reserved, kill_switch, pdp, rules, calendar, tasks, connectors, engine, gateway), `build_kernel`, `get_kernel` |
| `principal.py` | Who is acting: a human, an agent acting for a human or a system trigger, or the system. Every kernel entry point takes one. An agent's database context is the human it acts for. | `Principal`, `RESERVED_EXECUTE_SCOPE`, `Principal.agent()` (refuses the reserved scope, Layer 2) |
| `db.py` | Two connection pools: `app` (role `peopleos_app`, RLS applies) and `admin` (superuser, migrations and seeding only). Each transaction sets `app.user_id`, `app.roles`, `app.emp_id`, `app.org_unit` for the RLS policies. | `DbContext`, `Database`, `set_db_context` |
| `errors.py` | Few, explicit exceptions. | `KernelError`, `DatabaseUnavailable`, `PolicyDenied`, `ReservedDecision`, `KillSwitchActive`, `ConfigError`, `ModelUnavailable`, `BudgetExceeded` |
| `clock.py` | Time for the kernel. `DEMO_TIME_SCALE` speeds up durations (reminders, SLAs) for demos; calendar rules always use real dates. | `Clock`, `parse_duration`, `default_clock` |
| `logging.py` | Structured, redacted logging: every record passes the PII masker. | `RedactingJsonFormatter`, `configure_logging`, `get_logger` |
| `migrate.py` | Plain-SQL migrations from `migrations/NNN_name.sql`, run once in name order; `_grants.sql` after every batch. | `run_migrations`, `pending`, `applied`, `ensure_app_role` |
| `controls.py` | The kill switch. `controls` rows pause the platform, a pack, a workflow, an agent, a skill, a connector or a channel. Read before every dispatch through a two-second cache; unreadable means writes fail closed. | `KillSwitch`, `ControlState`, `set_control`, `list_controls` |
| `notify.py` | One `notification` row, shown in the web app's Inbox, plus an `outbox` row per external channel. Links point at `/inbox/...`. Bodies are masked before they are stored. | `notify`, `preferred_channels` |
| `hardware.py` | Measures the machine (RAM, free RAM, VRAM, CPU, disk, Ollama, installed models) and classifies every local model in the catalogue as installed, downloadable or cannot run here, with a measured or estimated speed; times an installed model once. The router and the Models page read the stored measurement. | `MachineSpecs`, `ModelFit`, `classify`, `measure_model`, `licence_vetted`, `estimate_tokens_per_s` |
| `inbox.py` | The Inbox: tasks, notifications and the person's own requests as items keyed `task:<id>`, `notification:<id>`, `request:<run_id>` in the folders Inbox, Completed and Deleted, with per-person read and soft-delete state in `inbox_item_state`. A delete is refused while a decision waits on the person and never removes a task, notification, run or audit row. | `InboxService`, `Item`, `InboxError`, `parse_key` |
| `privacy.py` | The DSAR export, erasure by anonymisation with a tombstone, and the retention job from `config/governance.yaml`. | `dsar_export`, `anonymise`, `run_retention`, `retention_policy`, `ErasureRefused` |
| `rag.py` | Retrieval over the handbook: chunk by heading, embed locally, search with pgvector; a semantic cache answers repeats without a model. | `chunk_markdown`, `ingest`, `search`, `cache_lookup`, `cache_store` |
| `fairness.py` | Fair-hiring primitives: protected-attribute exclusion, an explanation schema, an adverse-impact report and a review gate. | `strip_protected`, `RankingExplanation`, `adverse_impact`, `review_gate` |
| `audit/chain.py` | Append-only, hash-chained audit log: `hash = sha256(canonical(row) + prev_hash)`. The database forbids UPDATE and DELETE. `verify()` names the first bad row. | `AuditEvent`, `append`, `verify`, `compute_hash` |
| `engine/executor.py` | The workflow engine. Durable, Postgres-only. See [Engine lifecycle](#engine-lifecycle). | `Engine`, `AgentRunner`, `RulesOnlyAgentRunner`, `RunStatus`, `ACTIVE_STATES`, `STALE_CLAIM` |
| `engine/skills.py` | Built-in skills (the deterministic things a step can do) and the runtime that resolves pack skills. Skills never decide anything reserved. | `SkillRuntime`, `SkillContext`, `notify_send`, `connector_ensure`, `connector_call`, `employment_update`, `leave_post_entry`, `leave_balance`, `asset_assign`, `asset_return_all`, `account_deactivate`, `record_note`, `event_emit`, `person_lookup`, `org_config_set` |
| `engine/templating.py` | `{{ expr }}` templates over the run context, evaluated with the safe expression language. | `render`, `render_expr`, `truthy` |
| `pdp/pdp.py` | The Policy Decision Point. Every agent action, every API action and every read passes `decide`. Answers ALLOW, REQUIRE_HUMAN or DENY with the rule that fired; each answer is written to `rule_evaluation` and the audit chain. | `PolicyDecisionPoint`, `PolicyRequest`, `PolicyDecision`, `AGENT_NEVER_ACTIONS`, `EXPLICIT_GRANT_ACTIONS` |
| `pdp/governance.py` | The access matrix loaded from `config/governance.yaml`. | `Governance`, `EffectiveRole` |
| `pdp/registry.py` | The reserved-decision registry from `governance/reserved_decisions.yaml` or the active `reserved_registry_version` row. Floor entries can be tightened, never removed or weakened. | `ReservedRegistry`, `ReservedEntry`, `RegistryChangeRejected` |
| `tasks/service.py` | Human tasks: created on REQUIRE_HUMAN, an unsure agent, a failing connector, a conflict, a security signal or a budget stop. Only a human decides; reserved decisions need a fresh step-up token; requester, subject and approver are distinct. No code path approves anything by itself. | `HumanTaskService`, `TaskError` |
| `tasks/approvers.py` | Resolves approver roles to named people from the org chart, the requisition, the policy-owner map and the role holders; walks up when a person would be in conflict. | `ApproverResolver`, `Approver`, `NoApprover` |
| `tasks/waiting.py` | Who a task or run is waiting on, as a named person with their role and for how long; confidential routes (`helpdesk.complaint.v1`, tasks of kind `security`) name nobody. Used by the Inbox and the chat. | `for_task`, `for_run`, `human_label`, `humanize_duration`, `is_confidential`, `CONFIDENTIAL_TEXT` |
| `identity/auth.py` | Login with e-mail and password, HS256 JWT bearer tokens (8 hours), agent tokens (30 minutes, never `reserved:execute`), step-up tokens (5 minutes, bound to a task). | `login`, `issue_token`, `decode_token`, `load_principal`, `mint_agent_principal`, `step_up`, `consume_step_up`, `AuthError` |
| `identity/passwords.py` | scrypt hashing with the standard library. | `hash_password`, `verify_password` |
| `crypto/envelope.py` | AES-256-GCM field encryption behind an envelope key. Ciphertext `v1:<dek_id>:<nonce>:<ciphertext+tag>`; `data_key` stores only wrapped keys. | `Envelope`, `EncryptedValue`, `get_envelope` |
| `crypto/keyring.py` | Key providers that wrap data-encryption keys with a master key that never touches the database. | `KeyProvider`, `LocalKeyringProvider`, `KmsKeyProvider` |
| `pii/patterns.py` | Deterministic recognisers for Indian identifiers (regex plus the Verhoeff checksum for Aadhaar). Always run, no model needed. | `find_pii`, `mask_text`, `last4`, `verhoeff_valid` |
| `pii/untrusted.py` | Spots instruction-like text in resumes, replies and chat before a model sees it. A finding never changes state by itself. | `injection_findings`, `looks_like_injection` |
| `models/gateway.py` | The one way the kernel talks to a model: egress, the router's plan, the cascade, the ledger and the payload log; re-reads its configuration and the keys in `.env` when they change. See [One model call, end to end](#one-model-call-end-to-end). | `ModelGateway`, `GatewayCall`, `Attempt`, `build_gateway`, `maybe_reload` |
| `models/config.py` | Typed view of `config/models.yaml` (with `config/models.local.yaml` merged over it) and `config/hardware_profiles.yaml`; a bad reference or tunable is a `ConfigError` at load. | `ModelsConfig`, `HardwareProfiles`, `TierConfig`, `RoutingConfig`, `CapabilityFloors`, `ComplexityConfig`, `Budgets`, `EgressConfig`, `load_models_config`, `load_hardware_profiles` |
| `models/providers.py` | Thin httpx adapters for three wire protocols: Ollama `/api/chat`, OpenAI-compatible `/chat/completions` (Groq, any custom endpoint), Gemini `generateContent`. No SDKs ([ADR-006](ARCHITECTURE_DECISIONS.md#adr-006-thin-httpx-adapters-no-litellm-no-agent-frameworks)). | `OllamaProvider`, `OpenAICompatibleProvider`, `GeminiProvider`, `ModelRequest`, `ModelResponse`, `ProviderError`, `build_providers` |
| `models/egress.py` | PII egress, the only path by which data reaches a model. Deterministic; fails closed ([ADR-007](ARCHITECTURE_DECISIONS.md#adr-007-pii-egress-is-deterministic-and-fails-closed)). | `EgressFilter`, `EgressResult`, `TokenVault`, `EgressViolation` |
| `models/cost.py` | Every model call becomes a `cost_ledger` row: `cost_inr` (what we pay) and `list_cost_inr` (list price), with the price table version, the attempt number and the route reason; `escalations` sums the extra calls the router made and what they cost. | `CostMeter`, `Priced` |
| `models/calibration.py` | Turns a model's stated confidence into a measured one from `model_calibration` bins per model and task. | `Calibrator`, `CalibrationBin` |
| `models/agent_runner.py` | Makes an agent step one gateway call and calibrates the returned confidence; any failure returns confidence 0 so a human takes over. | `GatewayAgentRunner` |
| `models/router.py` | The cost-aware router: scores a call's complexity from signals, reads the latest hardware measurement and the measured eval accuracies, and orders every model the machine can run cheapest first above the capability floor for the task class; the gateway cascades through that plan. Deterministic: the same input gives the same plan. | `Router`, `Plan`, `Candidate`, `Capacity`, `Quality`, `ComplexityScorer`, `ComplexityResult`, `MIN_EVAL_N`, `REFRESH_CHECK_SECONDS` |
| `models/local_config.py` | This machine's changes to the catalogue in `config/models.local.yaml` (enabled flags, routing preference, custom OpenAI-compatible models) and the plan that makes the running system match the files: pull what fits (size and disk checked, vetted licences only), test enabled keys, reload. | `set_enabled`, `set_preference`, `CustomModelSpec`, `add_custom_model`, `PlanItem`, `build_plan`, `apply_plan`, `PullTracker` |
| `models/keys.py` | Hosted-provider API keys: kept only in `.env`, checked with a one-token call, never returned, logged or audited by value. | `read_env_file`, `set_env_value`, `key_status`, `validate_key`, `scrub`, `ENV_PATH` |
| `models/admin.py` | What the Models page and the `models plan`, `apply` and `key` commands share: a snapshot of machine, models, keys and plan; apply; set a key; who would answer each task class; spend per model; the audit rows `models.apply`, `models.key_set` and `models.key_rejected`. | `snapshot`, `apply`, `set_key`, `choices`, `spend_by_model`, `record_snapshot`, `ADMIN_ROLES`, `TASK_CLASS_TIER` |
| `models/embeddings.py` | Local embeddings with FastEmbed (ONNX on CPU), metered as `kind = 'embedding'`. | `Embedder`, `default_embedder` |
| `models/fake.py` | A scripted in-process provider for tests and `benchmark --scripted`. | `FakeProvider`, `RoutingFakeProvider` |
| `rules/expr.py` | The safe expression language for rules: arithmetic, comparisons, boolean logic, literals, inputs and a whitelist of functions. Nothing else parses ([ADR-005](ARCHITECTURE_DECISIONS.md#adr-005-policy-rules-are-data-evaluated-by-a-whitelisted-expression-engine)). | `SafeExpr`, `evaluate`, `UnsafeExpression`, `days_between`, `add_days`, `round_inr` |
| `rules/engine.py` | Versioned rule files (`policies/<domain>/<name>.yaml`) with inputs, `set:` steps, outputs, flags and golden tests; each evaluation is recorded in `rule_evaluation`. | `RuleEngine`, `RuleDef`, `RuleResult`, `load_rules` |
| `rules/versions.py` | Draft checks (schema, diff, golden tests, shadow evaluation) and the proposed to tested to approved to active path with two distinct humans and a fresh sign-in. | `PolicyVersions`, `check_draft`, `shadow_evaluate`, `validate_document` |
| `rules/calendar.py` | Working-day calendar from the company holidays; never scaled by the demo clock. | `WorkingCalendar` |
| `registry/loader.py` | Loads packs from disk; pack code is resolved lazily when a step runs; duplicate names across packs are an error. | `Registry` (`load`, `api_routers`, `triggers_for`, `agent`, `load_module`) |
| `registry/models.py` | Pydantic models for everything a pack declares. | `WorkflowDef`, `StepDef`, `OnError`, `TriggerDef`, `SkillDef`, `AgentDef`, `ConnectorDef`, `PackManifest` |
| `connectors/base.py` | Ensure-before-act connectors: `ensure(resource, key, payload)` looks up by business key, creates only when absent, always sends an idempotency key. | `Connector`, `HttpConnector`, `ConnectorRegistry`, `ConnectorError`, `EnsureResult` |
| `channels/base.py` | The channel adapter contract ([ADR-012](ARCHITECTURE_DECISIONS.md#adr-012-chat-channels-via-one-adapter-contract)). | `ChannelAdapter`, `BaseChannelAdapter`, `InboundMessage`, `OutboundMessage`, `Action` |
| `channels/identity.py` | Links a Slack or Teams user to an account once, anchored on a proven sign-in or the workspace e-mail ([ADR-014](ARCHITECTURE_DECISIONS.md#adr-014-chat-identity-is-linked-once-anchored-on-a-proven-sign-in)). | `issue_link_code`, `redeem_link_code`, `link_by_email`, `lookup`, `link`, `unlink` |
| `channels/outbox.py` | Outbox delivery with `for update skip locked`, exponential back-off, eight attempts. | `claim`, `mark_sent`, `mark_failed`, `drain`, `pending_counts` |
| `channels/__init__.py` | Discovers adapters: every module in `peopleos/channels` that exposes `build(settings)`. | `load_adapters` |

## Engine lifecycle

Source: `peopleos/kernel/engine/executor.py`, `peopleos/kernel/registry/models.py`,
`migrations/002_kernel.sql`. Why Postgres and nothing else: [ADR-002](ARCHITECTURE_DECISIONS.md#adr-002-durable-workflows-on-postgresql-only).

### Runs

A run is a `workflow_run` row. Its `state` is one of:

| State | Meaning | Open or closed |
|---|---|---|
| `running` | at least one step is `queued` or `claimed` | open |
| `waiting` | every remaining step is parked: a `human`, `waiting` or `paused` step | open |
| `paused` | the kill switch or a budget stop parked the run; HR resumes it (`POST /api/runs/{run_id}/resume`, roles `hr_head` or `hr_ops`) | open |
| `completed` | the `end` step ran | closed |
| `failed` | a step failed past its retries with `then: fail`, or the PDP said DENY | closed |
| `cancelled` | a person chose `cancelled` on an outage or exception task | closed |

`ingest_event` records an event exactly once. When no `event_id` is given it derives one from the
payload: `evt_` + the first 16 hex characters of `sha256(event_type + canonical JSON payload)`. The
same payload twice is a replay: the second call increments `event_inbox.duplicate_count` and
starts nothing. A new event wakes steps waiting for `event_type:subject_id` or `event_type:*` and
starts every workflow whose trigger matches.

### Steps

A step is a `step_run` row with a unique idempotency key `run_id/branch_id/step_id`, so a step can
never be enqueued twice for the same run. A worker (`peopleos run worker`, polling every 0.5 s)
claims up to five queued steps at a time with `FOR UPDATE SKIP LOCKED`; a claim older than
`STALE_CLAIM` (10 minutes) is treated as abandoned by `tick`, so a crashed worker never blocks a
step for good. The worker process also runs a second thread that closes chat conversations idle
for `CHAT_IDLE_MINUTES` every 60 s (`sweep_idle_conversations` in `peopleos/worker.py`). Step states: `queued`, `claimed`, `waiting`, `human`, `done`, `failed`, `paused`,
`skipped`, `compensated`.

Step types (`StepType` in `registry/models.py`):

| Type | What the engine does |
|---|---|
| `skill` | resolves the skill from `skills.yaml`, runs the Python function or built-in with rendered `params`; the skill's `action`, `is_write`, `data_classes` and `fields` go to the PDP |
| `rule` | evaluates a rule file with rendered `inputs`; output carries `rule_version`, `flags`, `needs_legal_confirmation` |
| `agent` | one gateway call through `GatewayAgentRunner`; confidence below the threshold goes to a `review` task for `review_roles` (default `hr_bp`), or to `fallback_rule`, or fails, per `on_low_confidence` |
| `human_task` | opens a task of `kind` for `assignees` (role names resolved to people), with `evidence`, `sla`, `on_reject` |
| `wait` | parks until `until_event` (matched on the subject or `match`) or `timeout`; `reminders` are notifications at the listed durations; `on_timeout` is `continue`, `human_task` or a step id to jump to |
| `parallel` | enqueues the first step of every branch and waits on `join:<step id>` |
| `subflow` | starts a child run and waits on `run.completed:<child run id>` |
| `emit` | calls `ingest_event` with a rendered payload |
| `set` | writes values into the run context |
| `end` | finishes the run as `completed` |

Every step with a `when` guard that is false is completed as `skipped`.

### What happens before a step runs

1. Kill-switch check on `pack`, `workflow`, `skill`, `connector` and `agent` targets. Paused, or
   unreadable for a write, means the step and the run go to `paused` with a security audit row.
2. PDP `decide` with the step's action, the subject, the data classes and, for a requeued reserved
   step, the approval reference. The decision is stored in `step_run.pdp_decision`.
3. `DENY`: the step fails, a `security` task goes to `hr_head`, the run fails.
   `REQUIRE_HUMAN`: an `approval` task with `reason_code = reserved` goes to the resolved chain;
   the step is parked as `human` with `human_touch_kind = reserved`.
   `ALLOW`: if the step carries an approved reserved decision, the `reserved_action` row is written
   first (the Layer 3 trigger checks it), then the step body runs inside a savepoint.

### Failures, retries and timeouts

`on_error` defaults to `retry: 3`, `backoff: PT30S`, `then: human_task`. A retryable error requeues
the step after `backoff × 2^(attempt-1)` and writes a `step.retry` audit row. When retries run out:
`continue` completes the step with the error recorded; `fail` fails the run; `human_task` opens an
`outage` task (connector errors) or an `exception` task (anything else) for the connector's owner
role (or `on_error.owner_role`), with the options `retry`, `resolved` and `cancelled`.
`PolicyDenied` and `ConfigError` are never retried. Timers run inside each worker tick: a `wait`
whose `wait_until` has passed is requeued with `timed_out: true`, and due reminders are sent.

### Human tasks

Kinds: `approval`, `review`, `exception`, `conflict`, `outage`, `security`, `dsar`, `budget`.
Statuses: `open`, `approved`, `rejected`, `escalated`, `cancelled`, `resolved`. Reason codes:
`reserved`, `uncertainty`, `failure`, `conflict`, `security`, `budget`. When a task is decided the
engine's `on_task_decided` requeues the parked step with the outcome (approval reference, review
output, rejection, or `retry` / `resolved` / `cancelled` for exceptions), and the step passes the
kill switch and the PDP again before it runs.

### Budgets

A workflow may declare `budget_inr`. After every agent call the engine adds the measured cost to
`workflow_run.cost_inr`; past the budget it opens a `budget` task for `hr_head` and pauses the run.
Before each attempt the gateway adds the router's estimate for the candidate (tokens at list price
plus local compute) to what the run has spent and skips a candidate that would cross the budget;
when every capable model would, it raises `BudgetExceeded` without calling anything, the agent
runner answers with confidence 0 and the step goes to its review human
(`tests/test_router.py::test_exhausted_run_budget_ends_in_a_named_human_task_with_no_more_calls`).

## API routers

Every router is mounted under `/api` by `peopleos/api/app.py`. Kernel routers come first, then every
pack router the registry finds in `packs/*/api.py`, then the channel webhooks. Dependencies in
`peopleos/api/deps.py`: `principal` (bearer JWT to `Principal`), `human` (humans only),
`require_roles(...)`, `tx` (a transaction with the caller's RLS context). The OpenAPI UI is at
`/api/docs`.

| File | Routes (all prefixed with `/api`) | One line |
|---|---|---|
| `peopleos/api/routers/health.py` | `GET /health`, `GET /docs/base` | Liveness with a kernel summary; where the in-app Docs links point (`GITHUB_URL` or `/docs`) |
| `peopleos/api/routers/auth.py` | `POST /auth/login`, `GET /auth/me`, `POST /auth/step-up` | Login, the current principal, a five-minute step-up token for one task |
| `peopleos/api/routers/tasks.py` | `GET /tasks`, `GET /tasks/{task_id}`, `POST /tasks/{task_id}/decide`, `/resolve`, `/delegate` | Decide approvals and reviews, resolve exceptions, delegate to another human; the Inbox lists these tasks through `/inbox` |
| `peopleos/api/routers/inbox.py` | `GET /inbox?folder=inbox\|completed\|deleted`, `GET /inbox/summary`, `GET /inbox/{key}`, `POST /inbox/{key}/read`, `DELETE /inbox/{key}`, `POST /inbox/{key}/restore` | The Inbox: tasks, notifications and own requests as items (`task:<id>`, `notification:<id>`, `request:<run_id>`) with per-person read and soft-delete state; every call passes the PDP (`read:inbox`, `inbox.update`); delete answers 409 while a decision waits on the caller |
| `peopleos/api/routers/runs.py` | `GET /runs`, `GET /runs/{run_id}`, `POST /runs`, `POST /runs/{run_id}/resume` | Workflow runs and their steps; HR resumes a paused run |
| `peopleos/api/routers/events.py` | `POST /events` | Ingest an event (idempotent on the derived or given id) |
| `peopleos/api/routers/people.py` | `GET /people`, `GET /people/{emp_id}`, `POST /people/{emp_id}/reveal` | The system of record as the caller may see it; a reveal needs a purpose and is logged |
| `peopleos/api/routers/models.py` | `GET /models/config`, `GET /models/route`, `GET /models/payloads`, `GET /models/payloads/{payload_id}`, `GET /models/costs`, `GET /models/calibration`, `POST /models/rules-only`; for `hr_head`, `it_head` and `compliance`: `GET /models/admin`, `POST /models/admin/recheck`, `PUT /models/admin/settings`, `POST /models/admin/custom`, `DELETE /models/admin/custom/{key}`, `POST /models/admin/pull/{key}`, `GET /models/admin/pulls`, `POST /models/admin/apply`, `POST /models/admin/step-up`, `PUT /models/admin/keys/{name}` | The router's pool per tier and a dry-run route explanation, "what did the model see", measured spend, calibration curves, rules-only mode; the Models page: this machine, every model, keys by presence only, the apply plan, who would answer now, keys behind a step-up |
| `peopleos/api/routers/audit.py` | `GET /audit`, `GET /audit/verify` | The audit trail the caller may see; recompute the hash chain |
| `peopleos/api/routers/controls.py` | `GET /controls`, `POST /controls` | The kill switch |
| `peopleos/api/routers/governance.py` | `GET /governance` | The access matrix, lifecycle and reserved registry for the Access page |
| `peopleos/api/routers/privacy.py` | `GET /privacy/export/{emp_id}`, `POST /privacy/requests`, `GET /privacy/requests`, `POST /privacy/erase/{emp_id}`, `POST /privacy/retention/run`, `GET /privacy/retention` | DSAR export, data-subject requests, erasure, the retention job and policy |
| `peopleos/api/routers/dashboard.py` | `GET /dashboard/summary`, `GET /dashboard/benchmarks`, `GET /dashboard/benchmarks/{tag}` | Measured cost and impact, governance, compliance and safe-failure counts, stored benchmarks |
| `peopleos/api/routers/policies.py` | `GET /policies`, `GET /policies/reference`, `GET /policies/versions`, `GET /policies/versions/{version_id}`, `POST .../step-up`, `/approve`, `/activate`, `/reject`, `POST /policies/help`, `GET /policies/{rule_id}`, `POST /policies/{rule_id}/check`, `POST /policies/{rule_id}/versions` | The policy editor: rules, drafts, checks, versions, two-person activation, the help chatbot |
| `packs/concierge/api.py` | `POST /chat/messages`, `GET /chat/messages`, `GET /chat/conversations`, `POST /chat/conversations`, `GET /chat/conversations/{conversation_id}/messages`, `POST /chat/conversations/{conversation_id}/close` | The chat concierge for the web channel: every message files under the active conversation, the History tab lists closed ones |
| `packs/onboarding/api.py` | `POST /onboarding/start`, `POST /onboarding/{emp_id}/documents`, `/acknowledge`, `/checkin`, `/ready`, `GET /onboarding/journeys` | Offer accepted to day 30 |
| `packs/exit/api.py` | `POST /exit/resign`, `POST /exit/{emp_id}/interview`, `GET /exit/journeys` | Resignation to settlement |
| `packs/leave/api.py` | `POST /leave/request`, `GET /leave/balance`, `GET /leave/requests`, `POST /leave/{emp_id}/certificate` | Leave by rule |
| `packs/helpdesk/api.py` | `POST /helpdesk/ask`, `GET /helpdesk/questions` | Handbook answers with citations; complaints routed model-blind |
| `packs/hiring_example/api.py` | `GET /hiring/requisitions`, `GET /hiring/requisitions/{req_id}/candidates`, `POST .../applications/import`, `GET /hiring/candidates/{cand_id}`, `POST .../override`, `POST .../reject`, `GET .../adverse-impact` | Blind ranking with explanations, logged overrides, reserved rejection |
| `packs/_template/api.py` | `POST /__PACK__/request`, `GET /__PACK__/requests` | The scaffold a new pack starts from |
| `peopleos/channels/api.py` | `POST /channels/link-code`, `GET /channels/links`, `DELETE /channels/links/{channel}/{external_id}`, `POST /channels/slack/events`, `/interactions`, `/commands`, `POST /channels/teams/messages` | Identity linking and the Slack and Teams webhooks |

## CLI command groups

`peopleos` is the console script from `pyproject.toml` (`peopleos.cli.main:app`). Output of
`uv run peopleos --help` and each group's `--help` on 2026-12-29. Commands marked (writes) change
the database or start processes.

| Group or command | What it does |
|---|---|
| `up`, `down`, `doctor`, `seed`, `test` | Start the local stack after a port check (writes); stop it (with `--volumes` deletes every row); check `.env`, Docker, database, Ollama and ports; load the synthetic company (writes); run lint, type checks and pytest |
| `db migrate`, `db status`, `db reset` | Apply pending SQL and pack migrations (writes); show applied and pending; truncate and re-seed (writes) |
| `company validate`, `company generate`, `company show` | Validate `org.yaml`, `hierarchy.yaml`, `holidays.yaml`, `people.csv`; regenerate the CSVs deterministically; print ladders, bands and departments |
| `crypto rotate` | Create a new data-encryption key and re-encrypt all P3 columns (writes) |
| `audit verify` | Recompute the audit hash chain and report the first tampered row |
| `run api`, `run worker`, `run mocks`, `run web`, `run channels` | Start the FastAPI server, the engine worker, the mock APIs, the Vite dev server, or Slack Socket Mode plus outbox delivery (all start processes) |
| `policies list`, `test`, `explain`, `check`, `versions` | Rules with version, owner, legal-confirmation flag and test count; golden tests; one evaluation with its trace; schema, tests and diff for a draft; stored versions |
| `hardware show`, `check`, `plan`, `set`, `pull` | Profiles with expected and measured footprint; measure this machine, time the installed models and store a `hardware_measurement` row the router reads (writes); what fits here (installed, downloadable, cannot run) with sizes, the speed the newest stored check measured (else an estimate, labelled) and who would answer each task class at what estimated cost, with `--ram-gb` and `--vram-gb` what-ifs; set `HARDWARE_PROFILE` in `.env`; download local models via Ollama |
| `models list`, `route`, `test`, `eval`, `payloads`, `costs`, `calibration`, `rules-only`, `plan`, `apply`, `key set`, `key status` | Every configured model with price provenance, licence and measured or assumed capability, plus the order per tier; a dry run of the router for one task, nothing called; call every model the router could pick (writes ledger rows); run `config/eval` sets and record calibration and `eval_run` rows (writes); masked payloads per call; measured spend; the calibration curve for a model and task; switch models off or on; what `config/models.local.yaml` changes and what `apply` would do; make the running system match the files (downloads with sizes, disk check, vetted licences, one-token key tests, pool reload; writes, audited); store a provider key in `.env` after a test call (hidden prompt, never shown); which key variables are present |
| `rag ingest`, `ask`, `status` | Chunk and embed the handbook into `doc_chunk` (writes); show what retrieval returns; chunks per source |
| `channels status`, `link`, `unlink`, `drain`, `replay` | Configured adapters, linked people, outbox backlog; admin link and unlink (writes); deliver pending outbox rows once (writes); run a recorded payload through receive, concierge and render |
| `new pack`, `new channel` | Scaffold `packs/<name>/` from `packs/_template` with a test; scaffold `peopleos/channels/<name>.py` with a fixture and a contract test |
| `pack list`, `pack check` | Every pack with its workflows, skills, agents, connectors and rules; pre-flight checks (known skills, agents and rules; passing golden tests; no kernel internals imported) |
| `connector generate`, `connector list` | Create a connector definition with one skill stub per operation; connectors declared by every pack |
| `scenarios list`, `show`, `run` | The eleven security and quality scenarios with their automated proof; print one scene; run its tests (needs the database) |
| `privacy export`, `requests`, `erase`, `retention`, `policy` | DSAR export to `private/exports/<emp_id>.json`; list data-subject requests; erase an exited person by anonymisation (writes, irreversible); apply the retention policy once (writes); show the policy with defaults filled in |
| `docs check`, `docs build-private` | Check every relative link and `#anchor` in `docs/`, `README.md` and `private/`; build `private/<GUIDE>.pdf` from `private/<GUIDE>.md` with headless Chromium |
| `benchmark run`, `show`, `list`, `export` | Drive the four workflow families at volume (writes); print a stored run; list stored runs; write one run's results to a JSON file. See [MEASUREMENT.md](MEASUREMENT.md#benchmark) |

## Web app structure

`web/` is a Vite + React + TypeScript app with Tailwind v4 (`@tailwindcss/vite`) and `react-router`.
The dev server binds to 127.0.0.1 and proxies `/api` to the API port (`web/vite.config.ts`). The
bearer token lives in `sessionStorage` under `peopleos.token` (`web/src/lib/api.ts`).

### Pages (`web/src/pages`, routes from `web/src/app.tsx`)

| Route | File | Page title | Who sees it in the nav (`web/src/components/AppShell.tsx`) |
|---|---|---|---|
| `/login` | `Login.tsx` | Login | everyone |
| `/`, `/inbox`, `/inbox/:itemKey` | `Inbox.tsx` (`InboxPage`, `InboxItemPage`) | Inbox: tasks, notifications and your requests in three folders (Inbox, Completed, Deleted); an item opens beside the list, or as its own page on a phone | everyone |
| `/chat` | `Chat.tsx` | Chat: the active conversation, a History tab of closed ones, Slack and Teams linking | everyone |
| `/leave` | `Leave.tsx` | Leave: the request form above the rest of the page, beside it when the content pane is at least 96 rem wide (a container query) | everyone |
| `/onboarding` | `Onboarding.tsx` | Onboarding: journeys, each naming who it waits on | everyone |
| `/exit` | `Exit.tsx` | Resignation and exit: the form above the journey table, beside it from 96 rem; each journey names who it waits on | everyone |
| `/runs`, `/runs/:runId` | `Runs.tsx`, `RunDetail.tsx` | Runs; what happened and open tasks for one run | everyone |
| `/dashboard` | `Dashboard.tsx` | Impact dashboard | hr_head, hr_ops, compliance, it_owner, finance_owner |
| `/policies` | `Policies.tsx` | Policy editor | compliance, hr_head, hr_ops, finance_owner, it_owner |
| `/hiring` | `Hiring.tsx` | Hiring | recruiter, hr_ops, hr_head, compliance |
| `/people` | `People.tsx` | People | everyone (scope depends on role) |
| `/access` | `Access.tsx` | Access and visibility | everyone |
| `/controls` | `Controls.tsx` | Controls and kill switch | hr_head, it_head, it_owner, admin_owner, finance_owner, compliance |
| `/model-inputs` | `ModelInputs.tsx` | Model inputs ("what did the model see", with the routing decision per call) | hr_head, hr_ops, compliance, it_head |
| `/models` | `Models.tsx` | Models: this machine, local and hosted models, keys by presence, the apply plan, who answers each task class | hr_head, it_head, compliance |
| `/design-system` | `DesignSystem.tsx` | One palette, three typefaces, one easing | everyone |

The nav also has a Docs link that opens `INDEX.md` at the docs base returned by `GET /api/docs/base`.

`AppShell` is a fixed-height shell (`h-dvh overflow-hidden`; only the content pane scrolls) with
three widths: a full sidebar from 1024 px, an icon rail between 768 and 1023 px, and a top bar with
a hamburger drawer below 768 px. The Inbox badge in the shell polls the unread count every 30 s
(`web/src/lib/inbox.tsx`).

### Components (`web/src/components`)

`AppShell` (nav at three widths, page header, theme toggle, the unread badge), `ApprovalCard` (a
reserved or review decision with the step-up password when the registry needs it), `Badge`,
`Button`, `Card`, `Confidence` (a reading against its threshold, says whether it was calibrated),
`DataTable` (scrolls sideways inside its wrapper when it is too wide; words are never broken), `Dialog` (also `Drawer`, the phone-width sheet), `DocsLink` ("Docs: section" links
into this folder), `EmptyState`, `Field`, `InboxDetail` (one Inbox item in full: who asked, who
decides and where the chain stands, what happens next, the run timeline, the masked context and,
when it is your decision, the approval card), `Masked` (a P3 field as the policy shows it),
`RunTimeline` (one event per step: what ran, who touched it, the policy decision, confidence and
cost; the approval chain as named people, never a step id), `StatTile` (a number marked measured
or not), `Tabs`, `Timeline`, `Toast`, `charts` (bar lists, meters, range bars, dumbbells, columns).

### Lib and styles (`web/src/lib`, `web/src/styles`)

`api.ts` (typed fetch, friendly errors, the database-down shield, the TypeScript types for every
endpoint), `auth.tsx` (login state), `inbox.tsx` (the unread count, polled every 30 s, shared by the
badge and the tab title), `useMediaQuery.ts` (the three widths), `theme.tsx` (light and dark; the toggle sets `html[data-theme]`, which Tailwind's `dark:` variant follows),
`motion.ts` (one easing, three durations), `cn.ts` (class-name join); `tokens.css` and `global.css`.

## One model call, end to end

Source: `peopleos/kernel/models/agent_runner.py`, `gateway.py`, `router.py`, `egress.py`,
`cost.py`, `providers.py`, `calibration.py`, `peopleos/kernel/hardware.py`; configuration in
`config/models.yaml` (`routing`, `tiers`, `budgets`) with `config/models.local.yaml` merged over it. Why local first and why
measured confidence: [ADR-008](ARCHITECTURE_DECISIONS.md#adr-008-local-first-hosted-on-measured-need),
[ADR-010](ARCHITECTURE_DECISIONS.md#adr-010-confidence-is-the-models-number-corrected-by-measurement).
The user-facing description of the same path is [MODELS.md](MODELS.md#what-happens-on-a-call).

1. **The step.** An `agent` step names an agent from `agents.yaml` (account, tier, threshold,
   prompt, output schema). `GatewayAgentRunner.run` renders the step's `inputs` into a payload
   (or sends event, inputs and subject) and reads the run's `budget_inr`. The step's `task_class`
   (`simple` unless the step says otherwise) travels with the call.
2. **Rules-only gate and reload.** If rules-only mode is on (`POST /api/models/rules-only`, or
   `MODELS_RULES_ONLY=true`), `complete` raises `ModelUnavailable`; the runner returns confidence 0
   and the engine opens a review task. No model is called. Otherwise `maybe_reload` re-reads
   `config/models.yaml`, `config/models.local.yaml` and the provider keys in `.env` when any of them
   changed (checked at most every 30 s), and `Router.maybe_refresh` picks up a newer
   `hardware_measurement`.
3. **Egress.** `EgressFilter.prepare` drops keys in `egress.drop_keys` and suffixes in
   `drop_key_suffixes`, replaces values of `tokenise_keys` (names, e-mails, ids) with per-run tokens
   whose mapping is encrypted in `pii_token_vault` (TTL `vault_ttl`, P7D), masks identifiers found
   by `pii/patterns.py` inside free text, and refuses the whole payload if an identifier is still
   present. The result records `fields_sent`, `fields_dropped` and `masked_entities`.
4. **The plan.** `Router.plan` scores the complexity from signals only (input length, item and
   schema counts, the task class; the tier's floor class can raise it), reads the capacity (the
   latest `hardware_measurement`: free RAM, VRAM, installed models, Ollama up) and each model's
   capability (the latest `eval_run` per task with at least `MIN_EVAL_N`, 10, examples, averaged
   over the tasks; otherwise the catalogue's `quality_prior`), and lists the candidates cheapest
   first. A model is left out when it is disabled, cannot run here (`needs about N GB of RAM, M GB
   free`), has no API key (`no API key: set VAR in .env`), may not see the data classes, is
   outside `region_allow_production` in production mode, or when today's hosted list-price spend
   has passed `daily_hosted_budget_inr` (150 INR); it is skipped when its capability is below the
   floor for the class (`balanced`: 0.30 simple, 0.55 moderate, 0.75 complex). The plan is
   deterministic and is recorded with the call; `uv run peopleos models route --explain "<text>"`
   prints one without calling anything.
5. **The cascade.** The gateway walks the plan. Before each attempt it adds the router's estimate
   for the candidate to what the run has spent and skips it when that would pass `budget_inr`; a
   provider in a rate-limit cooldown (15 s after a 429) is skipped too. The provider adapter builds
   the request (JSON output, `max_tokens` capped at `per_call_max_tokens_hard_cap`, 1500), posts it
   with httpx, and maps the answer to a `ModelResponse` (text, tokens in and out, latency, served
   model, compute seconds for local models). A `ProviderError` writes a ledger row with
   `status = error` and the gateway fails over to the next candidate (at most `max_failovers`, 2).
   An answer whose confidence is below the tier's `min_confidence` (T1 0.85, T2 0.75, T3 0.70), is
   not valid JSON or is a refusal is kept, and the gateway escalates to the next candidate (at most
   `max_escalations`, 2); when the limit is reached, or no candidate is left, the best answer so far
   is returned. When nothing answered, `ModelUnavailable` (or `BudgetExceeded` when the budget
   blocked every candidate) names each model's reason and the runner returns confidence 0.
6. **The ledger row.** `CostMeter.record` inserts a `cost_ledger` row per attempt: tokens, the
   price per million tokens used, `fx_inr_per_usd`, `price_table_version` (`2026-12-B`),
   `cost_inr` (zero for tokens on a free tier, plus `compute_seconds × compute_inr_per_second` for
   local models), `list_cost_inr` (the same call at list price), `credits_used_usd` (what the free
   tier absorbed), `hosting_region`, `hardware_profile`, `attempt_no`, `route_reason` (`cheapest
   capable`, `escalation after <model>: ...`, `failover after a provider error`) and `escalation`.
7. **The payload log.** `model_payload_log` gets the masked text that was sent, the field lists,
   the masked response summary with the routing plan and every attempt
   (`response_summary.routing`), the hosting location and the cost. The Model inputs page and
   `peopleos models payloads` read it.
8. **Calibration.** The runner pops `confidence` from the JSON and calls
   `Calibrator.calibrate(model_key, agent.name, raw)`. With at least `min_samples_per_model` (20)
   samples for that model and task, the bin's measured accuracy (pooled to three or more samples,
   Laplace smoothed) replaces the raw number and the output is marked `calibrated: true`; below
   that the raw number is used and flagged uncalibrated.
9. **Threshold.** The engine compares the (calibrated) confidence with the step's or agent's
   `confidence_threshold`. At or above: the step completes with the detokenised output. Below: a
   `review` task for `review_roles`, or the `fallback_rule`, or a failure, as the step declares.

Everything the model saw and everything it cost is therefore in two tables, per call, before the
answer is used.

## Where to look when

| Question | Look here |
|---|---|
| How does a request get its roles and row visibility? | `peopleos/api/deps.py`, `peopleos/kernel/principal.py`, `peopleos/kernel/db.py`, `migrations/003_guards_and_rls.sql` |
| Why was an action allowed, denied or sent to a human? | `peopleos/kernel/pdp/pdp.py` (the rule names), `audit_event` rows with action `pdp:...`, `step_run.pdp_decision` |
| Which decisions are reserved for a named human? | `governance/reserved_decisions.yaml`, `peopleos/kernel/pdp/registry.py` |
| Who gets a task and in which order? | `peopleos/kernel/tasks/approvers.py`, `companies/tbo/org.yaml` (`approval_chains`, `policy_owners`, `role_holders`) |
| What stops an agent from approving something? | the three layers: `pdp/pdp.py` (`AGENT_NEVER_ACTIONS`), `principal.py` (`Principal.agent`), `migrations/003_guards_and_rls.sql` (triggers) |
| How does a workflow step run, retry, wait or time out? | `peopleos/kernel/engine/executor.py`, `peopleos/kernel/registry/models.py` (`StepDef`, `OnError`) |
| What can a skill do? | `peopleos/kernel/engine/skills.py` (built-ins), `packs/<pack>/skills.yaml` and `skills.py` |
| How do we talk to IT, Admin and Payroll without duplicates? | `peopleos/kernel/connectors/base.py`, `packs/connectors/connectors.yaml`, `mocks/app.py` |
| Which model answers, what did it see, what did it cost? | `config/models.yaml`, `peopleos/kernel/models/gateway.py`, `router.py`, `egress.py`, `cost.py`; tables `cost_ledger`, `model_payload_log`; [MODELS.md](MODELS.md) |
| Why did the router pick that model, and when does it escalate? | `peopleos/kernel/models/router.py`, `config/models.yaml` (`routing`, `tiers`), `cost_ledger.route_reason`, `model_payload_log.response_summary.routing`; `uv run peopleos models route --explain "<text>"` |
| Which local model runs on this machine? | `peopleos/kernel/hardware.py`, table `hardware_measurement`, `peopleos hardware check` and `hardware plan`, `config/hardware_profiles.yaml`; [HARDWARE_PROFILES.md](HARDWARE_PROFILES.md) |
| How does this machine change which models it runs, and where are the keys? | `config/models.local.yaml` (gitignored), `peopleos/kernel/models/local_config.py`, `keys.py`, `admin.py`, `peopleos/api/routers/models.py`; `peopleos models plan`, `apply`, `key set`, `key status` |
| How is a confidence number corrected? | `peopleos/kernel/models/calibration.py`, table `model_calibration`, `peopleos models calibration <model> <task>` |
| How are leave, notice and settlement computed? | `policies/<domain>/*.yaml`, `peopleos/kernel/rules/engine.py`, `expr.py`; [POLICY_AUTHORING.md](POLICY_AUTHORING.md) |
| How does a rule change go live? | `peopleos/kernel/rules/versions.py`, `peopleos/api/routers/policies.py`, table `policy_version`; [POLICY_AUTHORING.md](POLICY_AUTHORING.md#from-draft-to-active) |
| How does chat understand a message? | `packs/concierge/nlu.py`, `handlers.py`, `explain.py`, `intents.yaml`; [CHANNELS.md](CHANNELS.md) |
| How do chat conversations start, close and expire confirmations? | `packs/concierge/conversations.py`, `packs/concierge/api.py`, `peopleos/worker.py` (`sweep_idle_conversations`), table `chat_conversation`, `CHAT_IDLE_MINUTES` |
| What is in someone's Inbox, and who is a task waiting on? | `peopleos/kernel/inbox.py`, `peopleos/kernel/tasks/waiting.py`, `peopleos/api/routers/inbox.py`, table `inbox_item_state`; [SECURITY_AND_PRIVACY.md](SECURITY_AND_PRIVACY.md#the-inbox) |
| How are Slack and Teams wired? | `peopleos/channels/slack.py`, `teams.py`, `dispatch.py`, `runner.py`, `api.py`; `peopleos/kernel/channels/` |
| How is sensitive data stored and revealed? | `config/governance.yaml` (`fields`, `reveal_rules`), `peopleos/kernel/crypto/envelope.py`, `peopleos/api/routers/people.py`, table `field_reveal_log` |
| How are DSAR, erasure and retention done? | `peopleos/kernel/privacy.py`, `peopleos/api/routers/privacy.py`, `peopleos/cli/privacy.py`, `config/governance.yaml` (`retention`) |
| Is the audit log intact? | `peopleos/kernel/audit/chain.py`, `peopleos audit verify`, `GET /api/audit/verify` |
| How are the dashboard numbers made? | `peopleos/api/routers/dashboard.py`, `peopleos/benchmark/metrics.py`; [MEASUREMENT.md](MEASUREMENT.md#dashboard) |
| How is the benchmark run and stored? | `peopleos/benchmark/harness.py`, `peopleos/cli/benchmark.py`, `config/benchmark.yaml`, table `benchmark_run`, `private/benchmarks/`; [MEASUREMENT.md](MEASUREMENT.md#benchmark) |
| How do I add a service line? | `packs/_template`, `peopleos new pack`; [ADD_A_SERVICE_LINE.md](ADD_A_SERVICE_LINE.md), [RECIPES.md](RECIPES.md) |
| What does CI enforce? | `.github/workflows/ci.yml`, `scripts/check_kernel_untouched.py`, `pyproject.toml` (pytest markers) |
| Where are the synthetic people and the org? | `companies/tbo/`, `peopleos/company/synth.py`, `seed.py`, `loader.py` |
| Why was this designed this way? | [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md) |
