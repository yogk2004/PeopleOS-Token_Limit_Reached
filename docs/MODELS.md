[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Models: the gateway, tiers, PII egress, cost meter

PeopleOS never lets code call a model directly. Every call goes through `ModelGateway.complete`
(`peopleos/kernel/models/gateway.py`), which decides *whether* a model may be called, *what* it
may see, *which* model is cheapest that works, and *what it cost*. Changing a provider or a model
is an edit to `config/models.yaml`, never a code change.

## Tiers

| Tier | Purpose | Primary (ram_4gb) | Failover | Confidence gate |
|------|---------|-------------------|----------|-----------------|
| T0 | Rules in code (gratuity, notice, F&F dates, leave entitlement). No model. | – | – | – |
| T1 | Extraction, classification, short drafts, grounded answers | `qwen2.5:1.5b` on Ollama (local) | `openai/gpt-oss-20b` (Groq), `gemini-3.5-flash-lite` | 0.85 |
| T2 | Retry after a T1 miss with more context | `openai/gpt-oss-120b` (Groq) | `qwen/qwen3.8-27b` (Groq), `gemini-3.5-flash-lite` | 0.75 |
| T3 | Rare multi-document conflict reasoning, `task_class: complex` only | `gemini-3.5-flash` (thinking: minimal) | `openai/gpt-oss-120b` | per step |

The hardware profile decides the local T1 model (`@profile.local_t1`); see
[HARDWARE_PROFILES.md](HARDWARE_PROFILES.md). On `ram_8gb` T1 is `qwen2.5:7b`, on `ram_16gb`
`qwen2.5:14b`. No frontier model is reachable on the free tiers we hold (Gemini Pro returned
HTTP 429 "exceeded your current quota" on 2026-12-27), so `gemini-3.1-pro-preview` is defined but
`enabled: false`; enabling it after adding billing is a one-line edit.

## What happens on a call

1. **Rules-only switch.** If `MODELS_RULES_ONLY=true` or `peopleos models rules-only on` was set,
   the call is refused and the engine routes the step to a named human. The switch is audited.
2. **PII egress** (`egress.py`). The payload is rewritten before any model sees it:
   - fields in `egress.drop_keys`, any `*_last4`/`*_enc`/`*_hash` field, and every field whose
     governance class is P3 are dropped (Aadhaar, PAN, bank, phone, address, DOB, salary, health,
     complaints);
   - identity values (`first_name`, `last_name`, `email`, `emp_id`, ...) become per-run tokens
     such as `EMP_1a2b3c`; the token-to-value map is AES-256-GCM encrypted in `pii_token_vault`
     and purged after `vault_ttl` (7 days);
   - free text goes through the deterministic recognisers (`peopleos/kernel/pii/patterns.py`),
     so an Aadhaar number inside a ticket becomes `[AADHAAR]`, a phone `[PHONE_IN]`, an amount
     `[AMOUNT_INR]`; the subject's names inside text become their tokens;
   - document images, data URIs and binary blobs raise `EgressViolation` (never sent anywhere);
   - a final scan refuses the payload if any identifier survived (fail closed).
3. **Chain resolution.** The tier's primary and failover models are resolved for the active
   hardware profile. A model is skipped, with the reason recorded, when it is disabled, not
   allowed for the requested data classes, outside the production region allow-list, past the
   daily hosted budget, or when the run budget would be exceeded.
4. **Call and failover.** The first eligible model is called; any provider error (timeout, 429,
   5xx, missing local model, bad JSON mode) fails over to the next. Every attempt, including
   failures, is one `cost_ledger` row (`is_retry` marks attempts after a failure).
5. **Ledger and payload log.** The successful call writes `cost_ledger` (tokens, measured
   latency, list price, what we paid, free-tier credits, local compute seconds) and
   `model_payload_log` with the *exact* masked text the model received, the fields dropped, the
   masked entities, the hosting region and location, and a masked response summary.

If no model answers, the engine receives confidence 0 with the reason and opens a review task
for a named human. Nothing is guessed.

## Providers and where they run

| Provider | Type | Region / location | Tier | Production | Note |
|----------|------|-------------------|------|------------|------|
| `ollama` | local HTTP | IN, this machine | – | yes | nothing leaves the machine |
| `groq` | OpenAI-compatible | US, GroqCloud | free | no | rate-limited (8k tokens/min observed); synthetic data only |
| `gemini` | Gemini API | GLOBAL, Google AI Studio | free | no | unpaid tier may use prompts to improve Google products; synthetic data only |
| `custom` | OpenAI-compatible | set `hosting.region` yourself | – | no until you say so | any vLLM/TGI/OpenAI-style endpoint |

In `PEOPLEOS_MODE=production` only providers whose `hosting.region` is in
`egress.region_allow_production` (default `[IN]`) **and** `production_ok: true` are called. With
the shipped config that is Ollama only; a paid India-region endpoint is a `custom` provider entry.

## Model catalogue (price table `2026-12-B`)

Prices are USD per million tokens, **list**, with provenance. `third_party` means read from a
pricing tracker on 2026-12-27, not from the provider's page: verify before relying on a projection.

| Key | Model | Licence | In / Out | Confidence |
|-----|-------|---------|----------|------------|
| `qwen2.5-1.5b-local` | qwen2.5:1.5b Q4_K_M | Apache-2.0 | 0 / 0 (+ compute 0.0008 INR/s) | free |
| `qwen2.5-7b-local` | qwen2.5:7b Q4_K_M | Apache-2.0 | 0 / 0 (+ 0.0012 INR/s) | free |
| `qwen2.5-14b-local` | qwen2.5:14b Q4_K_M | Apache-2.0 | 0 / 0 (+ 0.0020 INR/s) | free |
| `gpt-oss-20b-groq` | openai/gpt-oss-20b | Apache-2.0 + OpenAI gpt-oss usage policy | 0.075 / 0.30 | third_party |
| `gpt-oss-120b-groq` | openai/gpt-oss-120b | Apache-2.0 + usage policy | 0.15 / 0.60 | third_party |
| `qwen3.8-27b-groq` | qwen/qwen3.8-27b | Apache-2.0 | 0.80 / 4.00 | third_party |
| `gemini-3.5-flash-lite` | gemini-3.5-flash-lite | Gemini API terms | 0.30 / 2.50 | third_party |
| `gemini-3.5-flash` | gemini-3.5-flash (served `gemini-3.6-flash` on 2026-12-27) | Gemini API terms | 1.50 / 9.00 | third_party |
| `gemini-3.1-pro-preview` | disabled: needs billing | Gemini API terms | 2.00 / 12.00 | unverified |

Local compute rates are an estimate of laptop power and amortisation (not a measurement) and are
labelled as such; everything else in the ledger (tokens, latency, retries) is measured.

### Measured on the reference laptop (2026-12-27)

| Model | Call | Latency | Tokens |
|-------|------|---------|--------|
| qwen2.5:1.5b (Ollama, GTX 1650) | cold start (model load + first prompt) | 83 s | 48 in |
| qwen2.5:1.5b | warm JSON classification | 0.78 s | 46 in / 21 out |
| openai/gpt-oss-20b (Groq) | JSON classification, `reasoning_effort: low` | 0.46 s | 151 in / 49 out (26 reasoning) |
| qwen/qwen3.8-27b (Groq) | JSON classification | 0.17 s | 66 in / 19 out |
| gemini-3.5-flash-lite | JSON classification | 2.5 s | 50 in / 25 out |
| gemini-3.5-flash | tiny JSON, thinking minimal | 11-16 s | 11 in / 5 out (+54 thoughts without the setting) |

`peopleos models test ram_4gb` on the same day, one tiny JSON call per model through the real
adapters (paid / list cost in INR at the table above):

| Tier | Model | Latency | Tokens in/out | INR paid / list |
|------|-------|---------|---------------|-----------------|
| T1 | qwen2.5:1.5b (local, GPU) | 6479 ms (first call after idle) | 51 / 6 | 0.00517 / 0.00517 (compute) |
| T1 | openai/gpt-oss-20b (Groq) | 322 ms | 141 / 49 (+22 reasoning) | 0 / 0.00227 |
| T1 | gemini-3.5-flash-lite | 936 ms | 39 / 37 | 0 / 0.00938 |
| T2 | openai/gpt-oss-120b (Groq) | 276 ms | 141 / 58 (+31 reasoning) | 0 / 0.00504 |
| T2 | qwen/qwen3.8-27b (Groq) | 106 ms | 55 / 6 | 0 / 0.00612 |
| T3 | gemini-3.5-flash (served gemini-3.6-flash) | 7671 ms | 39 / 5 | 0 / 0.00932 |

Running the labelled evals against Groq showed the free tier's real limit: **10 requests per
minute** on `openai/gpt-oss-20b` (HTTP 429 "Please try again in 6s"). The gateway reacts by
putting that provider on a cooldown (`retry-after`, or `rate_limit_cooldown_seconds`) and failing
over; `peopleos models eval` paces hosted calls to `hosted_requests_per_minute` and waits out a
429 instead of discarding the example.

Measured accuracy on the two labelled synthetic sets (`peopleos models eval`, same prompts, same
day, through the gateway; the hosted run paced to 10 requests/min):

| Model | intent (40) | doc_verifier (24) | mean latency | p95 | INR paid / list for both sets |
|-------|-------------|-------------------|--------------|-----|-------------------------------|
| qwen2.5:1.5b (local T1, `ram_4gb`) | 22/40 = 55.0% | 10/24 = 41.7% | 894 / 1273 ms | 1031 ms | 0.0286 compute / same |
| openai/gpt-oss-20b (Groq, T1 failover) | 34/40 = 85.0% | 16/24 = 66.7% | 399 / 366 ms | 470 / 499 ms | 0 / 0.2193 |

The hosted 20B model is 30 points better on intent and 25 on document features, at a list cost
of about 0.34 paise per call. That is the trade the tiering makes explicit: the 1.5B model is
free and local but its calibrated confidence on these tasks sits far below the 0.85 T1 gate, so
most such steps escalate; on `ram_8gb` the 7B model is the lever to measure next. These numbers
are from 40 and 24 examples and move by several points between runs.

Two findings shaped the config: Groq's `json_object` mode fails with `json_validate_failed` when
gpt-oss spends the whole token budget on reasoning (hence `reasoning_effort: low` and 800 output
tokens), and Gemini 2.5 models are closed to new users, so only 3.x names are configured.

## Confidence and calibration

A model reports its own `confidence`. That number is passed through `model_calibration`
(`calibration.py`): once at least `calibration.min_samples_per_model` labelled answers exist for
that model and agent, the measured accuracy of the matching confidence bin replaces the raw
number (Laplace-smoothed, neighbouring bins pooled until three samples). Below that threshold
the raw value is used and the step output carries `calibrated: false`, so a reviewer can see the
gate was not yet measured. `peopleos models eval` runs the labelled synthetic sets in
`config/eval/` (helpdesk intents, document-verifier features) through the gateway, records the
bins and an `eval_run` row, and `--write` copies the accuracy into the hardware profile.

## Cost meter

Every attempt is a `cost_ledger` row with two money columns: `cost_inr` is what we pay today
(0 for tokens on a free tier; local compute seconds times the profile's rate otherwise) and
`list_cost_inr` is the list-price equivalent used for projections. `credits_used_usd` shows what
a free tier absorbed. Budgets live in `config/models.yaml`:

- `default_run_budget_inr` (3 INR): the engine pauses a run and opens a budget task when its
  measured cost passes it; the gateway also refuses a call whose list-price estimate would cross it.
- `daily_hosted_budget_inr` (150 INR list): hosted models are skipped for the rest of the day
  once reached; local models keep working.
- `per_call_max_tokens_hard_cap` (1500).

See it: `peopleos models costs`, `GET /api/models/costs`, and the measurement dashboard (Phase 6).
INR per completed workflow is computed from `workflow_run.cost_inr` of real runs on synthetic data.

## "What did the model see"

`peopleos models payloads` lists calls; `peopleos models payloads --id N` prints the exact masked
payload, the fields dropped with reasons, the masked entities and the response summary.
`GET /api/models/payloads` and `/api/models/payloads/{id}` serve the same to HR leadership,
HR operations, compliance and IT (row-level security on `model_payload_log`).

## Changing providers

1. Add a provider under `providers:` with `type` (`ollama`, `openai_compatible` or `gemini`),
   `base_url` or `base_url_env`, `api_key_env`, and an honest `hosting` block.
2. Add models under `models:` with the exact size/variant licence, price and provenance,
   `allowed_data_classes` (P3 is rejected by validation) and, for local models,
   `approx_download_gb` and `compute_inr_per_second`.
3. Point a tier's `primary`/`failover` at the new keys. `peopleos models list` shows the result,
   `peopleos models test <profile>` calls each model once and reports what answered.

Keys live in `.env` only (`GROQ_API_KEY`, `GEMINI_API_KEY`, `GEMINI_API_KEY_2`,
`CUSTOM_LLM_API_KEY`); the adapters read them at call time and never log them.

## Commands

| Command | What it does |
|---------|--------------|
| `peopleos models list` | catalogue with hosting, price provenance, licence, eligibility and tier chains |
| `peopleos models test [profile]` | one tiny JSON call per model in the profile's chains; reports latency, tokens, cost; missing local models are reported, never mocked |
| `peopleos models eval [--task intent] [--limit N] [--write]` | labelled eval sets through the gateway; accuracy, p95 latency, cost, calibration bins |
| `peopleos models payloads [--run ID] [--id N]` | what did the model see |
| `peopleos models costs [--since-days 7]` | measured spend, by model and per completed workflow |
| `peopleos models calibration <model> <task>` | the measured calibration curve |
| `peopleos models rules-only on|off|status` | stop all model calls (audited) |

## Libraries we deliberately do not use

No LiteLLM (malicious releases in March and October 2026), no LangChain/LangGraph/LlamaIndex/
CrewAI/AutoGen, no heavy guardrail frameworks. Each provider is a thin `httpx` adapter of about
a hundred lines (`providers.py`); see [ARCHITECTURE_DECISIONS.md](ARCHITECTURE_DECISIONS.md).
