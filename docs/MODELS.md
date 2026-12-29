[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Models: the gateway, the router, PII egress, cost meter

PeopleOS never lets code call a model directly. Every call goes through `ModelGateway.complete`
(`peopleos/kernel/models/gateway.py`), which decides *whether* a model may be called, *what* it
may see, *which* model is the cheapest one able to do the work, and *what it cost*. The catalogue
is `config/models.yaml`; what an administrator changes on one machine goes to the gitignored
`config/models.local.yaml` (through the Models page or `peopleos models`), never into the
catalogue and never into code. Keys live in `.env` only.

## Tiers

A tier is a service level, not a fixed model. It says how demanding the work is and how sure the
answer must be before it counts; the router picks the model.

| Tier | Purpose | Floor (least complexity it is built for) | Confidence gate | Task classes |
|------|---------|------------------------------------------|-----------------|--------------|
| T0 | Rules in code (gratuity, notice, F&F dates, leave entitlement). No model. | – | – | – |
| T1 | Extraction, classification, short drafts, grounded answers | `simple` | 0.85 | any |
| T2 | A second look with more context after a T1 miss | `moderate` | 0.75 | any |
| T3 | Rare multi-document conflict reasoning | `complex` | 0.70 | `complex` only |

The gate (`min_confidence` per tier, `routing.default_min_confidence` 0.70 otherwise) is enforced:
an answer below it is escalated to the next candidate, and when the candidates are used up the
step goes to a named human. No frontier model is reachable on the free tiers we hold (Gemini Pro
returned HTTP 429 "exceeded your current quota" on 2026-12-27), so `gemini-3.1-pro-preview` is
defined but `enabled: false`; enabling it after adding billing is one toggle on the Models page.

## Cost-aware routing

`peopleos/kernel/models/router.py` runs before every call. A bigger model is never used just
because it is bigger.

1. **Complexity.** `ComplexityScorer` scores the task from deterministic signals only (never
   personal data): the task class the step declares (`simple` 0.20, `explain` 0.45, `moderate`
   0.50, `complex` 0.80), the length of the input, how many items it compares, the size of the
   output schema and how many times the step already failed. From 0.40 the label is `moderate`,
   from 0.70 `complex` (`routing.complexity` in `config/models.yaml`).
2. **Candidate pool.** `Capacity` comes from the latest `hardware_measurement` row (or a live
   look, or injected figures in tests): installed local models that fit in the memory that is
   free now, hosted models whose key is present, each allowed for the requested data classes,
   inside the region rule and the daily hosted budget. Every model left out keeps its reason
   ("needs about 9.5 GB of RAM, 4.0 GB free", "no API key: set GROQ_API_KEY in .env", "Ollama
   unreachable", "disabled in config/models.yaml", "production region", "daily hosted budget").
   The pool is rebuilt when the API or the worker starts, when a newer hardware measurement
   appears and when `config/models.local.yaml` or `.env` changes (checked at most every 30 s).
3. **Capability.** Each model carries a capability figure: **measured** when at least ten
   answered examples exist in `eval_run` for it (the mean accuracy over the labelled sets), else
   the profile's `eval_accuracy`, else **assumed** from `quality_prior` or a size prior. The word
   measured or assumed travels with the number everywhere it is shown.
4. **Order.** Candidates whose capability is below the floor for the task's complexity are
   skipped with that reason. The rest are ordered by estimated cost per call (local: compute rate
   times the expected seconds per call, which is the median latency of that model's calls in the
   cost ledger over the last 30 days when there is one, else an estimate from its speed; hosted:
   list price times the estimated tokens times the INR rate), cheapest first. Under `best_quality` they are ordered by
   capability instead. The floors per preference: `lowest_cost` 0.00 / 0.40 / 0.65, `balanced`
   and `best_quality` 0.30 / 0.55 / 0.75 for simple / moderate / complex work.
5. **Cascade.** The first candidate answers. The next, more capable one is tried only when the
   answer is below the tier's gate, is not valid JSON when JSON was asked for, or is a refusal:
   at most `max_escalations` (2) times. A provider error (timeout, 429, 5xx, missing local model)
   moves to the next candidate as a failover, at most `max_failovers` (2) times. Masking, the
   egress guard, the data-class rule, the region rule and the kill switch run on every attempt.
6. **Budget stop.** When even the cheapest estimate would take the run past its budget the
   gateway raises `BudgetExceeded` before any call and the engine opens a task for a named human.
7. **Record.** Every answered attempt is a `model_payload_log` row whose response summary carries
   `routing` (complexity, candidates with their exclusions, attempts with confidence and cost,
   the chosen model, escalations, failovers, the gate) and a `cost_ledger` row with
   `attempt_no`, `escalation` and `route_reason`. The Model inputs page shows this as the
   "Routing" section of a payload and as the "Escalations" tile.

The confidence gate applies when the caller asked for a confidence (no schema, or a schema with a
`confidence` property) or when the model volunteered one; otherwise valid JSON is accepted. Agent
steps pass their retry count into the scorer and record the decision in `output._routing`.

### A dry run on the reference laptop (2026-12-29)

`peopleos models route --explain "<task>" [--tier T1|T2|T3] [--task-class simple|moderate|complex|explain] [--preference lowest_cost|balanced|best_quality]`
prints the decision without calling a model. With `balanced`, the measured capability figures
below and `qwen2.5:1.5b` as the only installed local model:

| Task | Complexity | Order the router walks | Why |
|------|------------|------------------------|-----|
| "Which leave type is this: two days off next week for a wedding" (T1) | 0.20 simple | `qwen2.5-1.5b-local` (₹0.0008, capability 0.48 measured) → `gpt-oss-20b-groq` (₹0.0206, 0.75) → `gpt-oss-120b-groq` (₹0.0413, 0.82) | floor 0.30 for simple work; the local model is the cheapest capable; the two Groq models are escalations 1 and 2; `gemini-3.5-flash-lite` and `qwen3.8-27b-groq` are reached only after a provider error because the escalation limit is 2 |
| "Reconcile three contradicting documents about the notice period…" (T3, complex) | 0.80 complex | `gpt-oss-20b-groq` → `gpt-oss-120b-groq` → `gemini-3.5-flash-lite` | floor 0.75: the 1.5B model is skipped ("capability 0.48 (measured) is below the 0.75 needed for complex work under the balanced preference") |

`peopleos hardware plan` adds "who would answer now" per task class with the cost of 1,000 calls:
simple → `qwen2.5-1.5b-local` at ₹0.80 (₹2.06 after a re-check under load: a local model's figure is its measured latency times the compute rate, so it moves with the machine); explain, moderate and complex → `gpt-oss-20b-groq` at
₹21.60. Chat "explain" answers are therefore phrased by the hosted 20B model under `balanced`
(the local model measured 48 % on the evals); under `lowest_cost` the local model answers them.
Switch the preference on the Models page or with `peopleos models apply` after editing
`routing.preference` in `config/models.local.yaml`.

## What happens on a call

1. **Rules-only switch.** If `MODELS_RULES_ONLY=true` or `peopleos models rules-only on` was set,
   the call is refused and the engine routes the step to a named human. The switch is audited.
2. **PII egress** (`egress.py`). The payload is rewritten before any model sees it:
   - fields in `egress.drop_keys`, any `*_last4`/`*_enc`/`*_hash` field, and every field whose
     governance class is P3 are dropped (Aadhaar, PAN, bank, phone, address, DOB, salary, health,
     complaints);
   - identity values (`first_name`, `last_name`, `email`, `emp_id`, ...) become per-run tokens
     such as `EMP_1a2b3c`; the token-to-value map is AES-256-GCM encrypted in `pii_token_vault`
     and purged after `vault_ttl` (7 days); calls outside a run use the vault key `adhoc`;
   - free text goes through the deterministic recognisers (`peopleos/kernel/pii/patterns.py`),
     so an Aadhaar number inside a ticket becomes `[AADHAAR]`, a phone `[PHONE_IN]`, an amount
     `[AMOUNT_INR]`; the subject's names inside text become their tokens;
   - document images, data URIs and binary blobs raise `EgressViolation` (never sent anywhere);
   - a final scan refuses the payload if any identifier survived (fail closed).
3. **Routing.** The router scores the task, builds the pool and orders the candidates as
   described above; the tier's `allowed_task_classes` (T3: `complex` only) is checked first.
4. **Cascade.** Cheapest capable candidate first; escalation on a low-confidence, non-JSON or
   refused answer; failover on a provider error; each attempt is one `cost_ledger` row.
5. **Ledger and payload log.** The chosen answer writes `cost_ledger` (tokens, measured latency,
   list price, what we paid, free-tier credits, local compute seconds, `escalation`,
   `route_reason`, `attempt_no`) and `model_payload_log` with the *exact* masked text the model
   received, the fields dropped, the masked entities, the hosting region and location, a masked
   response summary and the routing record.

If no candidate answers above the gate, the engine receives confidence 0 with the reason and opens
a review task for a named human. Nothing is guessed.

## Providers and where they run

| Provider | Type | Region / location | Tier | Production | Note |
|----------|------|-------------------|------|------------|------|
| `ollama` | local HTTP | IN, this machine | – | yes | nothing leaves the machine |
| `groq` | OpenAI-compatible | US, GroqCloud | free | no | rate-limited (10 requests/min and 8k tokens/min observed); synthetic data only |
| `gemini` | Gemini API | GLOBAL, Google AI Studio | free | no | unpaid tier may use prompts to improve Google products; synthetic data only |
| `custom` | OpenAI-compatible | set `hosting.region` yourself | – | no until you say so | any vLLM/TGI/OpenAI-style endpoint (`CUSTOM_LLM_BASE_URL`, `CUSTOM_LLM_API_KEY`) |
| `custom_<slug>` | OpenAI-compatible | the region you typed, unverified | – | no | added from the Models page ("Add custom model"); P0/P1 data only, prices marked unverified |

In `PEOPLEOS_MODE=production` only providers whose `hosting.region` is in
`egress.region_allow_production` (default `[IN]`) **and** `production_ok: true` are called. With
the shipped config that is Ollama only; a paid India-region endpoint is a custom provider entry.
Enabling a hosted model on the Models page does not bypass this: the region rule and the daily
hosted budget still apply on every call.

## Model catalogue (price table `2026-12-B`)

Prices are USD per million tokens, **list**, with provenance. `third_party` means read from a
pricing tracker on 2026-12-27, not from the provider's page: verify before relying on a projection.

| Key | Model | Licence | In / Out | Confidence | Enabled by default |
|-----|-------|---------|----------|------------|--------------------|
| `qwen2.5-1.5b-local` | qwen2.5:1.5b Q4_K_M (needs about 1.3 GB) | Apache-2.0 | 0 / 0 (+ compute 0.0008 INR/s) | free | yes |
| `qwen2.5-7b-local` | qwen2.5:7b Q4_K_M (about 4.8 GB) | Apache-2.0 | 0 / 0 (+ 0.0012 INR/s) | free | no: opt in on the Models page once it fits |
| `qwen2.5-14b-local` | qwen2.5:14b Q4_K_M (about 9.5 GB) | Apache-2.0 | 0 / 0 (+ 0.0020 INR/s) | free | no: opt in |
| `gpt-oss-20b-groq` | openai/gpt-oss-20b | Apache-2.0 + OpenAI gpt-oss usage policy | 0.075 / 0.30 | third_party | yes |
| `gpt-oss-120b-groq` | openai/gpt-oss-120b | Apache-2.0 + usage policy | 0.15 / 0.60 | third_party | yes |
| `qwen3.8-27b-groq` | qwen/qwen3.8-27b | Apache-2.0 | 0.80 / 4.00 | third_party | yes |
| `gemini-3.5-flash-lite` | gemini-3.5-flash-lite | Gemini API terms | 0.30 / 2.50 | third_party | yes |
| `gemini-3.5-flash` | gemini-3.5-flash (served `gemini-3.6-flash` on 2026-12-27) | Gemini API terms | 1.50 / 9.00 | third_party | yes |
| `gemini-3.1-pro-preview` | disabled: needs billing | Gemini API terms | 2.00 / 12.00 | unverified | no |

The two bigger local models are opt-in because `peopleos models apply` downloads every enabled
local model that fits, and a multi-gigabyte download should never start because of a default.
Local compute rates are an estimate of laptop power and amortisation (not a measurement) and are
labelled as such; everything else in the ledger (tokens, latency, retries) is measured.

### Measured on the reference laptop

Hardware measurement of 2026-12-29 (`peopleos hardware check`, one fixed 48-token counting
prompt per installed model; see [Hardware profiles](HARDWARE_PROFILES.md)):

| Model | Status here | Speed | First token | Peak RAM |
|-------|-------------|-------|-------------|----------|
| qwen2.5:1.5b (Ollama, GTX 1650), idle machine | installed | 79 tokens/s, measured | 5.43 s including the cold load | 0.5 GB |
| qwen2.5:1.5b, re-checked with the stack, a browser and the test run in progress (the figure in the screenshots) | installed | 53 tokens/s, measured | 0.2 s, weights already in VRAM | 0.0 GB (in VRAM) |
| qwen2.5:7b | downloadable, borderline (4.7 GB download; tight right now) | 14 tokens/s, estimated | – | – |
| qwen2.5:14b | cannot run (needs about 9.5 GB; 8.97 GB usable) | 3.3 tokens/s, estimated | – | – |

Latency of single calls on 2026-12-27 (one tiny JSON call per model through the real adapters):

| Model | Call | Latency | Tokens |
|-------|------|---------|--------|
| qwen2.5:1.5b (Ollama, GTX 1650) | cold start (model load + first prompt) | 83 s | 48 in |
| qwen2.5:1.5b | warm JSON classification | 0.78 s | 46 in / 21 out |
| openai/gpt-oss-20b (Groq) | JSON classification, `reasoning_effort: low` | 0.46 s | 151 in / 49 out (26 reasoning) |
| qwen/qwen3.8-27b (Groq) | JSON classification | 0.17 s | 66 in / 19 out |
| gemini-3.5-flash-lite | JSON classification | 2.5 s | 50 in / 25 out |
| gemini-3.5-flash | tiny JSON, thinking minimal | 11-16 s | 11 in / 5 out (+54 thoughts without the setting) |

Measured accuracy on the two labelled synthetic sets on 2026-12-29 (`peopleos models eval
--model <key>`, same prompts, through the gateway, hosted calls paced to 10 requests a minute;
these are the `eval_run` rows the router reads):

| Model | intent | doc_verifier | Capability the router uses | Mean latency (intent / doc) | INR list for both sets |
|-------|--------|--------------|----------------------------|-----------------------------|------------------------|
| `qwen2.5-1.5b-local` | 22/40 = 55.0 % | 10/24 = 41.7 % | 0.48 measured | 923 / 1440 ms | 0.057 (local compute) |
| `gpt-oss-20b-groq` | 35/40 = 87.5 % | 15/24 = 62.5 % | 0.75 measured | 433 / 448 ms | 0.22 |
| `gpt-oss-120b-groq` | 37/40 = 92.5 % | 17/24 = 70.8 % | 0.82 measured | 414 / 436 ms | 0.46 |
| `gemini-3.5-flash-lite` | 35/36 = 97.2 % (4 calls failed with HTTP 503) | 19/21 = 90.5 % (3 failed) | 0.94 measured | 977 / 2167 ms | 0.80 |
| `qwen3.8-27b-groq` | 39/40 = 97.5 % | 23/24 = 95.8 % | 0.97 measured | 676 / 621 ms | 2.00 |
| `gemini-3.5-flash` | no row | 7/7, but only 7 of 24 calls finished (p95 26.5 s) | 0.82 assumed (`quality_prior`): fewer than ten answered examples | 6561 ms | 0.47 |

The router ignores an eval run with fewer than ten answered examples (`MIN_EVAL_N`), which is why
`gemini-3.5-flash` keeps its assumed figure. The 1.5B model is free and local but measured 48 %
on average, so under the `balanced` preference it is the first choice for `simple` work only; the
hosted 20B model is 27 points better on intent and 21 on document features at about two paise
per call. These numbers come from 40 and 24 examples and move by several points between runs.

Running the labelled evals against Groq showed the free tier's real limit: **10 requests per
minute** on `openai/gpt-oss-20b` (HTTP 429 "Please try again in 6s"). The gateway reacts by
putting that provider on a cooldown (`retry-after`, or `rate_limit_cooldown_seconds`) and failing
over; `peopleos models eval` paces hosted calls to `hosted_requests_per_minute` and waits out a
429 instead of discarding the example.

Two findings shaped the config: Groq's `json_object` mode fails with `json_validate_failed` when
gpt-oss spends the whole token budget on reasoning (hence `reasoning_effort: low` and 800 output
tokens), and Gemini 2.5 models are closed to new users, so only 3.x names are configured.

## Confidence and calibration

A model reports its own `confidence`. That number is passed through `model_calibration`
(`calibration.py`): once at least `calibration.min_samples_per_model` labelled answers exist for
that model and agent, the measured accuracy of the matching confidence bin replaces the raw
number (Laplace-smoothed, neighbouring bins pooled until three samples). Below that threshold
the raw value is used and the step output carries `calibrated: false`, so a reviewer can see the
gate was not yet measured. The calibrated number is what the router compares with the tier's
gate when it decides whether to escalate. `peopleos models eval` runs the labelled synthetic sets
in `config/eval/` (helpdesk intents, document-verifier features) through the gateway, records the
bins and an `eval_run` row, and `--write` copies the accuracy into the hardware profile.

## Cost meter

Every attempt is a `cost_ledger` row with two money columns: `cost_inr` is what we pay today
(0 for tokens on a free tier; local compute seconds times the profile's rate otherwise) and
`list_cost_inr` is the list-price equivalent used for projections. `credits_used_usd` shows what
a free tier absorbed; `escalation`, `route_reason` and `attempt_no` say why the row exists.
Budgets live in `config/models.yaml`:

- `default_run_budget_inr` (3 INR): the engine pauses a run and opens a budget task when its
  measured cost passes it; the gateway refuses before the first call when even the cheapest
  candidate's estimate would cross it.
- `daily_hosted_budget_inr` (150 INR list): hosted models leave the pool for the rest of the day
  once reached; local models keep working.
- `per_call_max_tokens_hard_cap` (1500).

See it: `peopleos models costs`, `GET /api/models/costs` (per model, with the escalation rate and
cost of the last days), the Model inputs page and the Impact dashboard ("Model escalations" per
family). INR per completed workflow is computed from `workflow_run.cost_inr` of real runs on
synthetic data.

## "What did the model see"

`peopleos models payloads` lists calls; `peopleos models payloads --id N` prints the exact masked
payload, the fields dropped with reasons, the masked entities, the response summary and the
routing record. `GET /api/models/payloads` and `/api/models/payloads/{id}` serve the same to HR
leadership, HR operations, compliance and IT (row-level security on `model_payload_log`); the
Model inputs page shows the routing record as the "Routing" section of each payload.

## Changing providers

Three places, one rule: the catalogue describes what exists, the local file describes what this
machine uses, `.env` holds the keys.

1. **The Models page** (`/models`, for the Head of HR, the Head of IT and Compliance) shows this
   machine, every local model as installed, downloadable or cannot run, every hosted model with
   its key present or missing, and what each call costs. Its Enable toggles, "Download", "Add
   custom model" and the routing preference are written to `config/models.local.yaml`, which is
   merged over `config/models.yaml` at load time; a broken override is refused before it lands.
   "Add API key" asks for a fresh password (step-up), tests the key with a one-token call and
   stores it in `.env`; the value is never returned by any endpoint, never logged and never in an
   audit row (the audit event `models.key_set` records the variable name). "Apply" runs the same
   code as the command below.
2. **The command line.** `peopleos models plan` prints what the local file changes and what apply
   would do; `peopleos models apply` pulls the missing enabled local models that fit (size printed,
   free disk checked, vetted licences only: Apache-2.0, MIT, BSD), tests the keys of the enabled
   hosted models with one token and reloads the candidate pool without a restart. It is
   idempotent. `peopleos models key set GROQ_API_KEY` asks for the key with a hidden prompt (or
   `--stdin`), validates it and writes it to `.env`; `peopleos models key status` shows presence
   only.
3. **A new provider or model in the catalogue** is still a YAML edit: add a provider under
   `providers:` with `type` (`ollama`, `openai_compatible` or `gemini`), `base_url` or
   `base_url_env`, `api_key_env` and an honest `hosting` block; add models under `models:` with
   the exact size/variant licence, price and provenance, `allowed_data_classes` (P3 is rejected
   by validation) and, for local models, `approx_download_gb`, `ram_gb_needed` and
   `compute_inr_per_second`. There is no primary or failover list to edit: the router orders the
   pool from cost and capability. `peopleos models list` shows the result, `peopleos models test`
   calls each candidate once and reports what answered.

The API and the worker re-read `config/models.local.yaml` and `.env` within 30 s of a change, so
a key set from the page or the shell is used by the next call. Keys the adapters read:
`GROQ_API_KEY`, `GEMINI_API_KEY` (fallback `GEMINI_API_KEY_2`), `CUSTOM_LLM_API_KEY` and
`CUSTOM_<KEY>_API_KEY` for custom models added from the page.

## Commands

| Command | What it does |
|---------|--------------|
| `peopleos models list` | catalogue with hosting, price provenance, licence, estimated INR per call, capability (measured or assumed), whether the router can use each model now, and the order per tier |
| `peopleos models route --explain "<task>" [--tier] [--task-class] [--preference] [--data-classes] [--json]` | dry run of the router: complexity, candidates with cost, capability and the reason each is first, an escalation, skipped or out; no model is called |
| `peopleos models test` | one tiny JSON call per candidate per tier; reports latency, tokens, cost; models the pool leaves out are listed with the reason, never mocked |
| `peopleos models eval [--task intent] [--model KEY] [--limit N] [--write]` | labelled eval sets through the gateway; accuracy, p95 latency, cost, calibration bins |
| `peopleos models payloads [--run ID] [--id N]` | what did the model see, with the routing record |
| `peopleos models costs [--since-days 7]` | measured spend, by model and per completed workflow, with escalations |
| `peopleos models calibration <model> <task>` | the measured calibration curve |
| `peopleos models rules-only on|off|status` | stop all model calls (audited) |
| `peopleos models plan [--json]` | the diff between the local file and the catalogue, and what apply would do |
| `peopleos models apply [--yes]` | downloads, key tests and a pool reload; idempotent; audited as `models.apply` |
| `peopleos models key set NAME [--stdin] [--no-validate]`, `peopleos models key status` | set or check a provider key in `.env`; the value is never echoed |

## Libraries we deliberately do not use

No LiteLLM (malicious releases in March and October 2026), no LangChain/LangGraph/LlamaIndex/
CrewAI/AutoGen, no heavy guardrail frameworks. Each provider is a thin `httpx` adapter of about
a hundred lines (`providers.py`); see [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md).
