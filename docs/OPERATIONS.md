[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Operations runbook

**Who this is for.** Whoever keeps TBO PeopleOS running: the person who starts the processes in the
morning, answers "why did this stop", pauses the agents when something looks wrong, rotates keys,
runs the retention job and restores a backup. It assumes the stack is installed as described in the
[Developer guide](DEVELOPER_GUIDE.md#3-run-locally). Everything below was checked against the code
on 2026-12-29; commands are written as `uv run peopleos ...`. Nothing here prints a secret: demo
accounts sign in with the password held in the `DEMO_PASSWORD` entry of `.env`.

## Daily operations

The processes and how to tell each one is alive:

| Process | Start | Check |
|---|---|---|
| PostgreSQL (`db` container, `peopleos-db`) | `uv run peopleos up` (also starts `mocks`) | `docker compose ps`; `uv run peopleos db status` |
| Connector mocks (`mocks` container) | `uv run peopleos up`, or `uv run peopleos run mocks [--fault-rate 0.0]` on the host | `GET http://127.0.0.1:8100/health`; `uv run peopleos connector list` |
| API | `uv run peopleos run api [--host 127.0.0.1] [--port 8000] [--reload]` | `GET http://127.0.0.1:8000/api/health` returns `ok`, `version`, `mode`, `db`; interactive docs at `/api/docs` |
| Worker | `uv run peopleos run worker [--worker-id worker-1] [--poll 0.5]` | the log line `engine worker-1 started`; the Runs page shows steps moving. Its `chat-sweeper` thread closes chat conversations that have been quiet for `CHAT_IDLE_MINUTES` (30) every 60 s and logs `closed N idle chat conversation(s)` |
| Web | `uv run peopleos run web [--port 5173] [--api-port 8000]` | `http://127.0.0.1:5173` loads the login page |
| Channels runner | `uv run peopleos run channels [--poll 2.0] [--once] [--no-socket-mode]` | `uv run peopleos channels status` |

A morning check, in order:

1. `uv run peopleos doctor`: `.env`, Python, Docker, database, Ollama, mocks port, profile, mode.
2. `uv run peopleos db status`: no pending migrations.
3. Sign in as an `hr_head` or `hr_ops` account and open the Impact dashboard (`/dashboard`). The
   card "Every action through the policy point" shows the kill switch row, security events,
   bulk-read alerts and the reserved registry version; "What broke and how it stopped" shows
   failed and paused runs, retried steps, outage tasks, exception and conflict tasks, budget stops,
   failed model calls and model escalations. How each number is made is in
   [Measurement](MEASUREMENT.md#dashboard).
4. Open the Inbox for tasks of kind outage, exception and budget: each is a thing the system
   stopped on purpose and is waiting for a human to clear.
5. `uv run peopleos audit verify`: the chain is intact.
6. `uv run peopleos models costs --since-days 1`: what the models cost yesterday, against the
   daily hosted budget of 150 INR (`daily_hosted_budget_inr` in `config/models.yaml`).
7. `uv run peopleos privacy requests`: open data-subject requests and their age against the
   30-day SLA (`dsar_sla_days`).
8. If chat is on: `uv run peopleos channels status` shows configured channels, link counts and
   pending outbox rows.
9. `uv run peopleos models plan` answers `nothing to do: the running set matches the files` when
   the catalogue, this machine's `config/models.local.yaml`, the installed local models and the
   keys agree; otherwise it lists the downloads (with sizes) and the missing keys that
   `uv run peopleos models apply` would act on. `uv run peopleos models key status` names which
   key variables are present, never their values.

Two switches worth knowing. `DEMO_TIME_SCALE=8640` in `.env` makes one day pass in ten seconds so
waits, reminders and escalations fire during a demo; set it back to `1` for anything that should
behave like real time. `MODELS_RULES_ONLY=true` stops every model call and sends every agent step
to a human.

Logs are JSON lines on stderr from each process (`peopleos/kernel/logging.py`); every message goes
through `mask_text` before it is written, so names and identifiers do not end up in a terminal
scrollback. `LOG_LEVEL` controls the verbosity.

## Safe failure

The platform is built to stop rather than guess. When a part fails, a write is refused, a step
waits, or a human gets a task; nothing is lost and nothing is done twice. This table is what the
Controls page and the dashboard link to.

| Failure | What you see | What the system does | What you do |
|---|---|---|---|
| Kill switch on | writes return HTTP 423 `{"error": "paused", "message": ...}`; reads keep working | the PDP denies every write with reason `kill_switch`; the engine moves the step and its run to `paused` | fix the cause, then resume (next section) |
| `controls` table unreadable | writes return HTTP 423 with "controls unreadable; writes fail closed" | `peopleos/kernel/controls.py` fails closed for writes and lets reads continue | treat it as a database problem; check `db status` |
| Database container stopped | HTTP 503 `{"error": "database_unavailable", "message": ..., "fix": "docker compose up -d db"}`; the web shows "The database is not running. Run `docker compose up -d db` and try again."; the worker logs `tick failed` and keeps polling | nothing is written; the worker retries each poll | start Docker Desktop (after a reboot), `docker compose up -d db`, retry; the data is in the `pgdata` volume |
| Model provider outage | `cost_ledger` rows whose `status` is not `ok`; "Model calls failed" rises on the dashboard | the router builds the pool per call: every enabled model this machine can run, cheapest first, skipping any below the capability floor for the task class (`GET /api/health` shows the current order per tier under `models`). A provider error moves on to the next model, at most `max_failovers` (2) times; an answer below the tier's `min_confidence` escalates to the next, more capable one, at most `max_escalations` (2) times, and each extra attempt is a ledger row with `escalation` set. When no model answers, `ModelUnavailable` names each model's reason, the agent runner reports confidence 0 and the engine opens a `review` task for the step's `review_roles` (default `hr_bp`) | nothing urgent; the task waits for its human. `uv run peopleos models route --explain "<task>"` shows what would answer now and why the rest are skipped. Read [Models](MODELS.md#what-happens-on-a-call) |
| Free-tier rate limit (HTTP 429) | a cooldown in the logs; hosted calls skip to the next model | the provider is skipped for `retry_after` or `rate_limit_cooldown_seconds` (15 s); `hosted_requests_per_minute` (10) paces evals | nothing, or switch to rules-only for the day |
| Daily hosted budget spent | hosted models are skipped for the rest of the day | `daily_hosted_budget_inr` (150 INR) is the list price of today's hosted calls; past it only the local model is tried | wait for midnight, raise the budget in `config/models.yaml`, or accept more human review |
| Connector fault (timeout, 5xx, 408, 425, 429) | the step shows retries on the Runs page; "Steps retried" and "Outage tasks" rise | retries with `backoff * 2^(attempt-1)` up to `on_error.retry`, then `on_error.then`: `human_task` opens a task of kind `outage` assigned to the connector owner's named person (`it_owner` to `role_holders.it_head`, `admin_owner` to `admin_head`, `finance_owner` to `finance_controller`, all in `org.yaml`); `ensure` is GET-then-POST with an `Idempotency-Key`, so a retry never creates a duplicate | fix the vendor (or clear the mock fault at `/_faults`), then choose `retry` on the task; `resolved` or `cancelled` are the other outcomes |
| Wait timeout | a `wait` step reaches its `timeout` | `on_timeout: continue` (the default) moves on; `human_task` opens an `exception` task titled "Timed out: ..." for `hr_bp`; a step id jumps there | decide the task; nothing was done without you |
| Run over budget | "Budget stops" rises; the run is `paused` with reason "budget exceeded" | `workflow_run.budget_inr` comes from the workflow definition; `config/models.yaml` sets `default_run_budget_inr` 3.00 INR. Before each attempt the gateway adds the router's estimate for the candidate to what the run has spent; a candidate that would pass the budget is skipped, and when every capable model would, it raises `BudgetExceeded` without calling anything, so the agent runner reports confidence 0 and the step goes to its review human. When a step's measured cost takes the run past the budget, the engine opens a task of kind `budget` for `hr_head` and pauses the run | the `hr_head` decides the task; then resume the run |
| Worker crash | steps stay `claimed` | a claim older than ten minutes is requeued on the next tick; a step that crashes outside its own error handling is marked `failed` and its run fails closed | restart the worker; read the run detail |

```mermaid
flowchart TD
  A["Step fails"] --> B{"Connector error?"}
  B -- yes --> C["Retry with backoff<br/>up to on_error.retry"]
  C --> D{"Still failing?"}
  D -- yes --> E["Task kind outage<br/>to the connector owner"]
  D -- no --> Z["Step done"]
  B -- no --> F{"No model answered<br/>or confidence still low<br/>after up to 2 escalations?"}
  F -- yes --> G["Task kind review<br/>to review_roles"]
  F -- no --> H{"Budget exceeded?"}
  H -- yes --> I["Task kind budget to hr_head<br/>run paused"]
  H -- no --> J["Task kind exception<br/>or run failed"]
```

Why a human and not a retry forever: a stuck retry hides a broken vendor, and a guessed outcome in
HR has legal weight. The retry budget is small and the hand-over is explicit, with the reason on the
task. The engine details are in [Failures, retries and timeouts](ARCHITECTURE.md#failures-retries-and-timeouts).

## Kill switch

The kill switch is a row in the `controls` table. `target_type` is `all` for everything, or `pack`,
`workflow`, `agent`, `skill`, `connector` or `channel` for one target; `target_id` is `*` or the
name. The PDP reads the table with a two-second cache (`CACHE_SECONDS` in
`peopleos/kernel/controls.py`), so a pause takes effect within two seconds everywhere. The engine
checks pack, workflow, skill, connector and agent targets before every step; chat checks the
`channel` target before it stores or interprets a message, so a paused channel answers only with
the pause and its reason.

Who may use it (`config/governance.yaml`):

| Action | PDP action | Roles | Where |
|---|---|---|---|
| Pause or resume everything | `kill_switch` | `hr_head` | Controls page: "Pause all agents", "Resume all agents" |
| Pause or resume one target | `connector_kill_switch` | `hr_head`, `it_owner`, `admin_owner`, `finance_owner` | Controls page: "Pause this target". Lifting any switch requeues the parked steps from the step they stopped at (`resume_all_paused` in `peopleos/kernel/engine/executor.py`); a step whose target is still paused parks again |
| Switch models off and on | `POST /api/models/rules-only` | `hr_head`, `it_head` | Controls page: "Switch to rules-only", "Allow models again" |

Agents can never touch it: `controls.set` is in `AGENT_NEVER_ACTIONS`.

In the product: sign in as the HR head, open Controls (`/controls`, titled "Controls and kill
switch"), type a reason of at least five characters and press the button. The page's "Safe
failure" link lands on the section above. The [User guide](USER_GUIDE.md#49-controls) shows the
page; scene [5.9](USER_GUIDE.md#59-kill-switch-mid-run) pauses a run mid-flight.

From the command line or a script, the same thing is one request:

```text
POST /api/controls
{"target_type": "all", "target_id": "*", "paused": true, "reason": "vendor incident 2026-12-27"}
```

`GET /api/controls` lists the current rows. Every change is an audit event `controls.set` with
decision `PAUSED` or `RESUMED`, marked as a security event, and the API invalidates the cache at
once (`k.kill_switch.invalidate()`).

What a pause does. New writes are denied with reason `kill_switch` and the API answers HTTP 423.
The engine stops the step it was about to run and sets the step and its run to `paused`. Reads,
the dashboard and the audit log keep working, so you can investigate while paused.

Resuming. "Resume all agents" (or `paused: false`) lifts the denial. Paused runs do not restart on
their own, not even when the switch is lifted: `POST /api/runs/{run_id}/resume` requeues the paused
steps from where they stopped, and only a human with `hr_head` or `hr_ops` may call it. No page
offers that button today; filter the Runs page by state `paused` to list them, then send the
request (the interactive docs at `/api/docs` can do it). Targeted pauses are the gentler tool: pause the
`connector` `payroll` while the payroll vendor is down and leave leave requests running.

Rules-only is a second, softer switch: `uv run peopleos models rules-only on|off|status
[--reason "..."]` (or the Controls page) sets the database key `models:rules_only`; the gateway
reads it with a two-second cache and raises `ModelUnavailable` for every call, so each agent step
goes to its review human. `MODELS_RULES_ONLY=true` in `.env` does the same at start-up.

## Models and the machine

The catalogue is `config/models.yaml`. What this machine changed (enabled flags, the routing
preference, custom OpenAI-compatible models) lives in `config/models.local.yaml`, gitignored and
merged over the catalogue at load. The Models page (`/models`, for `hr_head`, `it_head` and
`compliance`) writes that file and `.env`, never the database. The gateway in the API and in the
worker re-reads both files when either changes, checking at most every 30 s, so a change made with
the commands below or on the Models page reaches the running processes without a restart.

| Task | Command | Notes |
|---|---|---|
| See the catalogue, prices, measured capability and the order per tier | `uv run peopleos models list` | the capacity line names the `hardware check` the pool is built from and the free RAM it saw |
| Measure this machine | `uv run peopleos hardware check [--profile P] [--no-measure] [--no-record] [--write] [--json]` | RAM, GPU, CPU, disk, Ollama, installed models; times each installed local model on one short answer; stores a `hardware_measurement` row, which the router's pool follows; `--write` copies measured RAM and VRAM into `config/hardware_profiles.yaml`; exit 1 when models are missing or Ollama is unreachable |
| See what fits | `uv run peopleos hardware plan [--ram-gb N] [--vram-gb N] [--json]` | each local model as installed, downloadable or cannot run here, with the RAM it needs, its download size and its speed (measured when the newest stored check timed it, otherwise an estimate labelled as such); then who would answer each task class now and at what cost per 1,000 calls; the what-if options pretend a different machine |
| Dry-run the router | `uv run peopleos models route --explain "<task>" [--tier T1] [--task-class simple\|moderate\|complex\|explain] [--preference lowest_cost\|balanced\|best_quality] [--data-classes P0,P1,P2] [--json]` | complexity, candidates with cost and capability, the order they would be tried in and why the rest are skipped; no model is called, nothing is written |
| Compare the files with what runs | `uv run peopleos models plan [--json]` | prints the local file's path and whether it is present, then the downloads (with sizes) and the missing keys `apply` would act on, or `nothing to do` |
| Make the running system match the files | `uv run peopleos models apply [--yes]` | pulls missing local models that fit (sizes printed, free disk checked, vetted licences only), asks `Continue?` before downloading unless `--yes`, tests each enabled hosted key with one token, reloads the pool and writes an audit row `models.apply`; idempotent, the second run finds nothing to do |
| Store a provider key | `uv run peopleos models key set GROQ_API_KEY [--stdin] [--no-validate]` | hidden prompt or standard input; a one-token test call first (exit 1 and nothing stored when it fails); rewrites one line of `.env`; the value is never echoed, logged or audited, and the audit row (`models.key_set`, `models.key_rejected`) names the variable |
| Which keys are present | `uv run peopleos models key status` | variable names and yes or missing, never values |
| Call every model the router could pick | `uv run peopleos models test [profile] [--tiers T1,T2,T3] [--no-record]` | a tiny JSON prompt per model, what really answered, and the models the pool leaves out with the reason; writes cost ledger rows unless `--no-record` |
| Measure accuracy | `uv run peopleos models eval [--task T] [--tier T1] [--model KEY] [--limit N] [--write]` | runs the labelled synthetic sets in `config/eval` through the gateway, records calibration bins and one `eval_run` row per set; a run with at least 10 examples becomes the model's measured capability in the router; `--write` also copies the accuracy into `config/hardware_profiles.yaml` |

Budget stops. A run's `budget_inr` is checked before every model call and after every step. The
gateway skips a candidate whose estimated cost would pass the budget and raises `BudgetExceeded`
when none fits; the agent runner turns that into confidence 0 and a review task for a named
person, with no call made. The engine pauses a run whose measured cost has passed the budget and
opens a `budget` task for `hr_head` ([Safe failure](#safe-failure)). The daily hosted budget
(`daily_hosted_budget_inr`, 150 INR at list price) removes hosted models from the pool for the
rest of the day; the local model keeps answering.

The kill switch and rules-only are unchanged by the router: a paused target still stops before any
step, and `MODELS_RULES_ONLY=true` or the Controls page still blocks every call.

## Key rotation

Encryption at rest is an envelope (`peopleos/kernel/crypto/envelope.py`): each sensitive column is
AES-256-GCM, the ciphertext is `v1:<dek_id>:<nonce>:<ciphertext>`, and the data-encryption keys
(DEKs) are stored wrapped in the `data_key` table. The wrapping key is the master key:
`PEOPLEOS_MASTER_KEY` (64 hex chars) or, when that is empty, `.keys/master.key`, created on first
use with mode 600 and gitignored (`LocalKeyringProvider` in `peopleos/kernel/crypto/keyring.py`).
Read [Encryption and keys](SECURITY_AND_PRIVACY.md#encryption-and-keys) for the design.

Rotating the data key:

```text
uv run peopleos crypto rotate [--yes]
```

It retires the active DEK, creates a new one and re-encrypts, in one pass:

| Table | Key column | Columns re-encrypted |
|---|---|---|
| `person` | `person_id` | `phone_enc`, `address_enc`, `aadhaar_enc`, `pan_enc`, `bank_account_enc`, `uan_enc` |
| `candidate` | `cand_id` | `phone_enc` |
| `vault.complaint` | `complaint_id` | `content_enc` |

It prints `rotated to <dek_id>; re-encrypted N rows`. The retired DEK stays in `data_key`, so any
other ciphertext written under it (for example `pii_token_vault` rows, which expire after seven
days) still decrypts; it is rewritten under the new key the next time the row is saved. The
dashboard card "DPDP controls in numbers" shows the active data key.

Rotating the master key is not automated. The `data_key` rows are wrapped with the current master
key and there is no re-wrap command, so a changed `PEOPLEOS_MASTER_KEY` (or a deleted
`.keys/master.key`) makes every DEK, and therefore every encrypted column, unreadable. Change it only
together with a fresh database (`uv run peopleos down --volumes`, then `up`, `db migrate`, `seed`).

KMS. `KmsKeyProvider` in `peopleos/kernel/crypto/keyring.py` is a template that raises
`NotImplementedError`. Its docstring mentions `CRYPTO_PROVIDER=kms`, but no such setting exists and
`get_envelope()` always builds the local keyring. Plugging in a cloud KMS means implementing that
class and adding the setting; it is a kernel change.

Other secrets. `SECRET_KEY` signs session and step-up tokens (HS256); changing it signs everyone
out and voids pending step-up tokens, which is the point when a token may have leaked. Provider
keys (`GROQ_API_KEY`, `GEMINI_API_KEY`, `GEMINI_API_KEY_2`, `CUSTOM_LLM_API_KEY`) are rotated at
the provider and stored with `uv run peopleos models key set <VARIABLE>` or on the Models page (a
fresh step-up, a one-token test call, an audit row that names the variable only); the gateway
re-reads `.env` within 30 s, so they need no restart. Channel tokens (`SLACK_*`, `TEAMS_*`) and
`SECRET_KEY` are read once at start-up: restart the processes after changing them.

## Retention and erasure

The policy lives in the `retention` block of `config/governance.yaml`; `uv run peopleos privacy
policy` prints it. Read [Privacy rights](SECURITY_AND_PRIVACY.md#privacy-rights-dsar-erasure-retention)
for the rights and the legal framing; this section is the operator's part.

| Setting | Value | Meaning |
|---|---|---|
| `chat_message_days` | 180 | chat rows, and conversations whose last message is older than this, are deleted by the retention job |
| `notification_days` | 90 | notifications older than this are deleted |
| `read_access_log_days` | 365 | read-access log rows older than this are deleted |
| `model_payload_log_days` | 90 | "what did the model see" rows older than this are deleted |
| `exited_anonymise_after_days` | 2555 | an exited person is anonymised seven years after leaving |
| `hold_flag` | `statutory_hold` | a person with `dpdp_flags.statutory_hold` set is never anonymised or erased |
| `dsar_sla_days` | 30 | how long a data-subject request may stay open |

Expired `pii_token_vault` rows (older than `vault_ttl`, seven days) are purged in the same job.

Commands (`peopleos/cli/privacy.py`) and routes (`peopleos/api/routers/privacy.py`):

| Task | Command | API | Who |
|---|---|---|---|
| Export one person's data (DSAR) | `uv run peopleos privacy export <emp_id> [--out FILE] [--stdout]`, default `private/exports/<emp_id>.json` | `GET /api/privacy/export/{emp_id}` | the person for their own record (`raise_dsar`), `compliance` for anyone (`run_dsar`) |
| Raise a request | | `POST /api/privacy/requests` with type `access`, `correction` or `erasure`; 409 when one is already open | the person (`raise_dsar`) |
| List requests | `uv run peopleos privacy requests [--all]` | `GET /api/privacy/requests` | own requests; compliance and HR see everyone's (row-level security decides) |
| Erase by anonymisation | `uv run peopleos privacy erase <emp_id> --reason "..." [--yes]` (reason of at least 8 characters) | `POST /api/privacy/erase/{emp_id}`; 409 `ErasureRefused` when refused | `compliance` (`erase_personal_data`) |
| Run retention | `uv run peopleos privacy retention [--dry-run]` (the CLI deletes unless `--dry-run`) | `POST /api/privacy/retention/run` (`dry_run` defaults to true) | `compliance` (`run_retention`) |
| Show the policy (CLI) and the job history (API) | `uv run peopleos privacy policy` | `GET /api/privacy/retention` (policy for `read:retention`; job rows for `view_all_audit` or `run_retention`) | compliance, HR head |

Erasure rules (`peopleos/kernel/privacy.py`). Anonymisation is refused for an active employee,
for a person already anonymised, when `statutory_hold` is set, and inside the hold period after
exit unless the person has an open erasure request. It never deletes the `person` and `employment`
rows: it writes a tombstone (first name "Erased", last name "Record", an `@erased.invalid` e-mail,
employment status `archived`), clears the encrypted columns and their last-four digits, the date
of birth, city, salary and leave notes, disables the user account, resolves the open erasure request and
appends the audit event `person.anonymised` as a security event. Exports append `dsar.export`,
requests append `dsar.raised`. Every retention pass writes one `retention_job_log` row per table
with the action and the count, dry run included.

Agents are excluded by construction: `run_dsar`, `erase_personal_data` and `run_retention` are in
`AGENT_NEVER_ACTIONS`, and in the role matrix they need an explicit grant (`EXPLICIT_GRANT_ACTIONS`
in `peopleos/kernel/pdp/pdp.py`), which only `compliance` has.

On the dashboard, the card "DPDP controls in numbers" shows data-subject requests (open and total),
the active data key and the last retention job; its hint names the command,
`peopleos privacy retention`.

Statutory hold. The flag is read everywhere it matters, but nothing in the product sets it: there
is no API route, command or page that writes `dpdp_flags.statutory_hold` today. Until there is,
a hold is a data change made by an administrator, and it must be recorded outside the product.

There is no scheduler. The retention job runs when a `compliance` user calls the route or an
operator runs the command; put the command in your own scheduler if you need it periodic.

## Backups and restore

What to back up, together, because each is useless without the others:

1. The database: the `pgdata` volume of the `db` service (Compose names it `peopleos_pgdata`).
2. The master key: `.keys/master.key`, or wherever `PEOPLEOS_MASTER_KEY` is kept. Without it the
   `*_enc` columns in the dump are noise.
3. `.env` (kept in a secrets store, never in git), `config/models.local.yaml` (this machine's
   model choices, gitignored) and `private/` (DSAR exports, screenshots, stored benchmark
   exports). `companies/tbo/` is in git already.

Dump and restore run inside the `db` container, so the credentials come from the container's own
`POSTGRES_USER` and `POSTGRES_DB` variables and no password is typed:

```text
mkdir -p private/backups
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > private/backups/peopleos-2026-12-27.dump

docker compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < private/backups/peopleos-2026-12-27.dump
```

A plain SQL dump works the same way with `pg_dump ... ` (no `-Fc`) and `psql -U "$POSTGRES_USER"
-d "$POSTGRES_DB"` on the way back. Stop the API, the worker and the channels runner before a
restore so no step is half-written.

Restoring onto an empty volume: `uv run peopleos up` first. On a fresh volume the init script
`scripts/db-init/01-app-role.sh` creates the `peopleos_app` role and the `vector` extension, which
the dump expects. Then restore, then check:

1. `uv run peopleos db status` shows every migration applied and nothing pending.
2. `uv run peopleos audit verify` reports the chain intact; a dump taken while a transaction was
   appending may end one row short, which is fine, but a broken link means the dump was altered.
3. Decrypt something: reveal one masked field with a purpose on a person's profile (People page),
   or run `uv run peopleos privacy export <emp_id>`. Both call the envelope, so they fail when the
   master key does not match the `data_key` rows.
4. Start the worker and watch the Runs page: steps that were `claimed` at dump time are requeued
   after ten minutes.

`uv run peopleos privacy export <emp_id>` is the per-person backup for a DSAR; it is not a
substitute for the dump.

## Monitoring

What is instrumented today, honestly: `opentelemetry-api` and `opentelemetry-sdk` are listed in
`pyproject.toml`, but no module imports them. There are no traces, no metrics exporter and no
OpenTelemetry collector to point at. What you have instead is structured logs and a set of tables
that the dashboard reads.

Logs. Each process writes JSON lines to stderr (`peopleos/kernel/logging.py`), masked by
`mask_text`. Collect them with whatever reads stderr (a systemd journal, Docker logs, a file).

Health. `GET /api/health` returns `ok`, `version`, `mode`, `db` and a summary of the loaded kernel
(company, packs, workflows, rules, reserved registry version, connectors, hardware profile, the
order the router would try models in per tier under `models`, and `routing_preference`). It needs
no sign-in, which makes it a good liveness probe.

Tables that double as monitoring:

| Table | What lands there | Shown on |
|---|---|---|
| `audit_event` | every action and decision, hash-chained | Runs detail; `peopleos audit verify`; `GET /api/audit/verify` (`hr_head`, `compliance`, `hr_ops`) |
| `security_event` | `kind`, `severity`, `principal`, `run_id`, `details`, `handled`. Kinds written today: `login_failed` (low), `step_up_failed` (medium), `agent_scope_tampered` (high), `forged_scope` (high), `non_human_decision_attempt` (high), `policy_version_tampered` (high), `policy_self_approval_attempt` and `policy_step_up_rejected` (medium), `channel_link_failed` (low), `prompt_injection` (high, written by the hiring example pack) | dashboard "Security events" |
| `alert` | `kind` `bulk_read` when a read passes the bulk threshold (`bulk_read.alert_threshold_rows_per_minute` 200 in `config/governance.yaml`), with an `acknowledged` flag | dashboard "Bulk-read alerts" |
| `rule_evaluation` | one row per PDP decision and per rule evaluation | Runs detail |
| `cost_ledger` | one row per model attempt: provider, model, tier, hosting region, tokens in and out, `cost_inr` and `list_cost_inr`, latency, `status` (`ok` by default), `attempt_no`, `route_reason` and the `escalation` flag | `peopleos models costs`; dashboard (`cost.escalations`) |
| `hardware_measurement` | one row per `hardware check`: RAM, free RAM, VRAM, Ollama version, installed and missing models, verdict and the measured speed of each installed model; the router's pool follows the latest row | `peopleos models list` (capacity line); Models page |
| `eval_run` | one row per `models eval` set: model, task, `n`, `correct`, `accuracy`, latency; the latest row per model and task with `n` of at least 10 is the model's measured capability | `peopleos models list` (capability column); Models page |
| `model_payload_log` | the exact masked payload of each successful call | Model inputs page; `peopleos models payloads [--run ID] [--limit 20] [--id N]` |
| `human_task` | kinds `outage`, `exception`, `budget`, `review`, `approval` | Inbox; dashboard "What broke and how it stopped" |
| `retention_job_log` | one row per table per retention pass | dashboard "Last retention job"; `GET /api/privacy/retention` |
| `event_inbox` | `duplicate_count` grows when the same event is ingested twice | Runs detail |

Nothing in the product sets `security_event.handled` or `alert.acknowledged` yet; the counts on
the dashboard are totals, and triage happens outside the product.

The dashboard (`GET /api/dashboard/summary`, roles `hr_ops`, `hr_head`, `compliance`, `it_owner`,
`finance_owner`) is the one screen to watch: [Measurement](MEASUREMENT.md#dashboard) explains each
card and the [User guide](USER_GUIDE.md#6-how-to-read-the-dashboard) reads it card by card. For a
model-quality view, `uv run peopleos models calibration <model> <task>` prints the calibration
bins once there are enough samples.

## Incident checklist

1. Confirm what is wrong. `uv run peopleos doctor`, `GET /api/health`, the dashboard card "What
   broke and how it stopped", and the worker's stderr.
2. If personal data or money could be touched by a wrong action, pause first and investigate
   second: as `hr_head`, Controls page, "Pause all agents" with a reason. A targeted pause (one
   connector, one workflow) is better when you already know the blast radius.
3. If a model may have seen something it should not, press "Switch to rules-only" (`hr_head` or
   `it_head`), then read the exact payloads with `uv run peopleos models payloads --limit 20` or
   the Model inputs page. The egress is deterministic, so what you see is what left.
4. Database down: start Docker Desktop, `docker compose up -d db`, `uv run peopleos db status`,
   then `uv run peopleos audit verify`.
5. Vendor or connector outage: open the Inbox as the connector's owner, read the `outage` tasks,
   fix or wait, then choose `retry`. Nothing was created twice; `ensure` is idempotent.
6. Hosted provider outage or quota: nothing to do for safety; the router moves on to the next
   model in the pool, skips a provider on cooldown, and steps that no model can answer become
   review tasks. `uv run peopleos models route --explain "<task>"` shows what would answer now.
   Clear the review tasks when the provider is back, or leave rules-only on until it is.
7. Check the security tables: `security_event` rows of severity `high` and `alert` rows since the
   incident began. Note the principals involved.
8. Suspected key or token leak: `uv run peopleos crypto rotate --yes`; replace `SECRET_KEY` in
   `.env` (signs everyone out); rotate provider keys at the provider and store them with
   `uv run peopleos models key set <VARIABLE>` (picked up within 30 s); rotate channel tokens at
   the provider and replace them in `.env`; restart the API, the worker and the channels runner
   for `SECRET_KEY` and the channel tokens.
9. Verify integrity before resuming: `uv run peopleos audit verify`, `uv run peopleos db status`,
   `uv run peopleos policies list` (active rule versions as expected), `GET /api/governance`
   (reserved registry version as expected).
10. Resume: "Resume all agents", then `POST /api/runs/{run_id}/resume` for each paused run
    (`hr_head` or `hr_ops`), then watch the Runs page.
11. Record: the pause and resume are already in the audit chain as `controls.set`. Add what
    happened and what changed to [Risks](RISKS.md).
12. Take a backup once the system is quiet again (previous section).
