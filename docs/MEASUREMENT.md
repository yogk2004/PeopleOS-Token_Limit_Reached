[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Measurement: how the numbers are made

**Who this is for.** Anyone who reads a number on the Impact dashboard or in a benchmark result
and wants to know where it came from: an evaluator checking the claims, a developer changing a
query, an operator deciding whether a projection can be trusted. Every figure below was read from
the repository or from `peopleos benchmark list` and `peopleos benchmark show <tag>` on 2026-12-27; the
model evaluations, the hardware measurement and the routing notes were added on 2026-12-29.
The rule behind all of it is [ADR-009](ARCHITECTURE_DECISIONS.md#adr-009-measure-cost-do-not-estimate-it):
measure cost, do not estimate it.

## Contents

1. [What "measured, not estimated" means here](#what-measured-not-estimated-means-here)
2. [Dashboard](#dashboard)
3. [Benchmark](#benchmark)
4. [Calibration and the scripted-onboarding caveat](#calibration-and-the-scripted-onboarding-caveat)
5. [Results so far](#results-so-far)
6. [How to read the numbers honestly](#how-to-read-the-numbers-honestly)

## What "measured, not estimated" means here

A number is **measured** when it is a query over rows that real runs wrote. A number is an
**input** when a person typed it into `config/benchmark.yaml`. The dashboard and the harness label
every input as such. Nothing is estimated unless it is marked "modelled".

| Quantity | Where it comes from | Source |
|---|---|---|
| Cost of one model call | One `cost_ledger` row per attempt, written by the gateway from the provider's own response: `tokens_in`, `tokens_out`, `latency_ms`, `compute_seconds`. A failed attempt is a row too (`status = error`). | `peopleos/kernel/models/gateway.py`, `cost.py` |
| INR price of tokens | `price_usd_per_mtok` from `config/models.yaml` times `fx_inr_per_usd` (90.0, an input). Each row stores the price it used and `price_table_version` (`2026-12-B`), so a later re-pricing is auditable. Each price carries a `price_confidence` (`official`, `third_party`, `unverified`, `free`); the hosted prices in use today are `third_party`. | `config/models.yaml`, `cost_ledger.price_table_version` |
| What we actually pay | `cost_inr`. On a free tier the tokens cost nothing, so `cost_inr` is only the local compute part; the list value of those tokens goes to `credits_used_usd`. | `CostMeter.price` |
| List price | `list_cost_inr`: the same call at the published rates, used for the "at list price" projection. | `CostMeter.price` |
| Local compute | `compute_seconds × compute_inr_per_second` (0.0008 INR/s for `qwen2.5-1.5b-local`, 0.0003 INR/s for embeddings; the per-second rates are inputs documented in [MODELS.md](MODELS.md#cost-meter)). | `config/models.yaml`, `cost_ledger.compute_seconds` |
| Cost of one workflow | `workflow_run.cost_inr`, the sum of its agent steps' measured cost. Per-family median, mean and p95 are over **completed** runs only. | `peopleos/benchmark/metrics.py` (`family_metrics`) |
| Automation rates | From `step_run.human_touch` and `human_touch_kind`: "no back-office touch" means no completed step was touched by an HR, IT or finance person (`back_office`); "no human touch" means no step was touched by anyone, including the subject and their manager. | `metrics.py` |
| Escalation | Runs with a `human_task` of kind `exception`, `outage`, `conflict`, `budget` or `security`. Reserved decisions (`decision_id` set) are counted separately. | `metrics.py` |
| Model escalations | `cost_ledger.escalation` is true on a call the router made because a cheaper model's answer missed the tier's confidence gate; `route_reason` and `attempt_no` say why and when. Counted per window on the dashboard (`cost.escalations`: calls, escalated calls, their INR, by workflow) and per family in a benchmark (`model_escalations`, `model_escalation_rate`, `model_escalation_cost_inr`). | `peopleos/kernel/models/cost.py` (`CostMeter.escalations`), `metrics.py` |
| Cycle time | Machine seconds from `workflow_run.started_at` to `ended_at`; in a benchmark also simulated seconds on the harness clock, which plays people with the delays in `human_latency`. | `metrics.py`, `config/benchmark.yaml` |
| Fixed costs | `projection.fixed_inr_per_month`: hosting, GPU, provider subscriptions. All 0 today because the demo runs on a laptop on free tiers; an input to edit when a bill exists. | `config/benchmark.yaml` |
| Monthly volumes | `projection.monthly_volume` at 1,795 members: onboarding 27, exit 22, leave 2,154, helpdesk 1,436 per month. Inputs. | `config/benchmark.yaml` |
| Monthly projection | For each family, measured mean INR per completed run × monthly volume, summed, plus fixed costs; a second total uses the list-price mean. | `metrics.py` (`projection`) |
| Modelled estimate | The pencil estimate kept beside the measurement: `tokens_per_model_call` (900 in, 180 out) × the reference model's list price (`gpt-oss-20b-groq`: 0.075 / 0.30 USD per million) × `model_calls_per_run` (onboarding 3, exit 2, leave 0, helpdesk 1) = 0.010935 INR per call. Shown only so the gap is visible. | `metrics.py` (`modelled`) |

The Dashboard and `GET /api/models/costs` both report the hosted list-price spend of the current
day against `daily_hosted_budget_inr` (150 INR); past it the gateway skips hosted models.

## Dashboard

The Impact dashboard (`web/src/pages/Dashboard.tsx`) reads `GET /api/dashboard/summary?days=N`
and `GET /api/dashboard/benchmarks` (`peopleos/api/routers/dashboard.py`). It is visible to
`hr_ops`, `hr_head`, `compliance`, `it_owner` and `finance_owner`, and the read itself passes the
PDP as `read:dashboard`. Two controls change the scope of the top half of the page: the **window**
(last 7, 30, 90 or 365 days of live runs) and the **source** (live runs in the window, or the
latest stored benchmark). Live families are the runs of `onboarding.v1`, `exit.v1`, `leave.v1` and
`helpdesk.v1` started in the window.

| Card | What it shows | Data source, in plain words |
|---|---|---|
| Per completed workflow | Mean model and compute cost in INR, with completed of started | `workflow_run.cost_inr` of completed runs in the four families, totalled and divided by their count |
| No back-office touch | Share of completed runs no HR, IT or finance person touched | `step_run.human_touch_kind = 'back_office'` per run, over completed runs |
| No human touch | Share of completed runs with no human step at all | any `step_run.human_touch` per run, over completed runs |
| Escalated to a person | Share of runs with an exception, conflict, outage, budget or security task | `human_task.kind` per run |
| Reserved decisions | Count of runs that reached a named human for a reserved decision, and the share | `human_task.decision_id is not null` per run |
| Monthly projection | INR per month at 1,795 members (marked as not measured) | measured mean per family × `monthly_volume` + `fixed_inr_per_month` from `config/benchmark.yaml` |
| Cost per completed workflow (chart) | Median, mean and p95 INR by family | `workflow_run.cost_inr` of completed runs |
| Modelled against measured (chart) | The pencil estimate beside the measured median | `modelled` from `config/benchmark.yaml` priced at the reference model's list price in `config/models.yaml` |
| No back-office touch, No human touch (meters) | The two rates per family | same as the tiles |
| Model spend by tier and hardware profile | INR in the ledger grouped by `tier` and by `hardware_profile` | `cost_ledger` where `kind = 'llm'`; for a benchmark, the per-family `cost_by_tier` and `cost_by_hardware_profile` stored in its results |
| Runs per day | Started and completed runs per day in the live window (always live, even when the source is a benchmark) | `workflow_run` grouped by day |
| By family (table) | Started, completed, median and p95 INR, both rates, escalation, reserved share, cycle time, model calls, model escalations (share of the family's calls and the INR spent on them), cache hits | the same rows; cycle time is machine seconds for live runs and simulated seconds for a benchmark; model escalations are `cost_ledger.escalation` over the family's calls; cache hits are helpdesk `reply` steps with `output.cache_hit = true` |
| Projection (table) | One line per family: volume (input), measured mean per run, runs measured, INR per month measured and at list price; then the fixed-cost lines and the totals | `projection()` over the live or benchmark families |
| Governance: Every action through the policy point | Auto-approvals (always 0, by construction); kill switch state; policy decisions audited and denied; agent actions denied; reserved decisions made and open; approvals with step-up over all approvals; security events and unhandled ones; bulk-read alerts; reserved registry version | `controls` through `KillSwitch.state`; `audit_event` with action `pdp:%` and `decision = 'DENY'`, and `actor_type = 'agent'`; `human_task` with `decision_id`; `approval.step_up_verified`; `security_event`; `alert` with kind `bulk_read%`; the loaded registry version |
| Compliance: DPDP controls in numbers | Sensitive reveals logged; record reads logged; consents on record; data-subject requests open and total; complaints routed; model payloads logged; the active data key; the last retention job | `field_reveal_log`, `read_access_log`, `consent`, `dsar_request`, `workflow_run` where `workflow_id = 'helpdesk.complaint.v1'`, `model_payload_log`, `data_key` with `retired_at is null`, `retention_job_log` |
| Safe failure: What broke and how it stopped | Runs failed; runs paused; steps retried; outage tasks; exception and conflict tasks; budget stops; model calls failed and retried; model escalations (calls to a more capable model after a weak answer, as a share of calls, with their INR); faults injected (benchmark source only) | `workflow_run.state`; `step_run.attempt > 1`; `human_task.kind`; `cost_ledger` with `status <> 'ok'`, `is_retry` and `escalation` (`cost.escalations` in the summary); the benchmark's stored `faults_injected` |
| Benchmark runs: Stored results, newest first | Tag, start, providers (scripted or real), fault rate and hits, sizes, profile, projected INR per month, commit | `benchmark_run` rows, newest first, up to 50 |

The page header's "How the numbers are made" link points at this section; the benchmark card's
"Harness" link points at the next one.

## Benchmark

The harness (`peopleos/benchmark/harness.py`) is the pack tests at volume: it starts journeys
through the packs' own entry functions (`start_journey`, `file_resignation`, `request_leave_for`,
`ask_question`), plays the named humans (joiner, manager, approvers with step-up, HR business
partner) on a controllable clock, injects faults into the mock connectors and the model providers,
lets the engine run until nothing moves, and then reads cost, touches, cycle time and escalations
back from the tables the runs wrote. The published configuration is in `config/benchmark.yaml`.

### Sizes, faults and clock

| Setting | Value | Meaning |
|---|---|---|
| `sizes` | onboarding 200, exit 150, leave 500, helpdesk 500 | journeys per family in the published run; `--scale 0.1` runs a tenth |
| `fault_rate` | 0.10 | share of connector calls (mock modes `500`, `timeout`, `duplicate`) and model calls that are made to fail |
| `seed` | 42 | the random seed; the same seed gives the same questions, leave types and fault draws |
| `human_latency` | candidate P2D, manager_confirm PT4H, back_office PT6H, reserved P1D, employee P1D | simulated time a person takes before each touch, added on the benchmark clock |
| `helpdesk` | 40 distinct questions, 60 % repeats | repeats exercise the semantic cache the way production would |

Every onboarding journey gets a freshly cloned pre-boarding person (`B<tag-hash><n>`), so a tag
can be used once per database; reusing a tag is refused.

### Scripted against live

| Mode | Command | What answers the model calls |
|---|---|---|
| Scripted | `peopleos benchmark run --scripted --tag <tag> [--scale 0.1]` | `RoutingFakeProvider` (`peopleos/kernel/models/fake.py`), registered under every provider name. It answers by the shape of the masked payload, in process, with no network. It still fails `fault_rate` of its calls with a retryable 503, so failover and retries run. Token counts are approximated from text length; compute seconds come from the fake's 3 ms latency; token cost is zero. |
| Live | `peopleos benchmark run --tag <tag> [--scale 0.1]` | the real providers from `config/models.yaml`, each wrapped in `FaultyProvider`, which fails `fault_rate` of calls. Spends real free-tier credits and local compute; rate limits apply. |

In both modes the gateway routes through the router's pool, so ledger rows carry the real model
keys. On the measured laptop the pool for simple work starts with `qwen2.5-1.5b-local` and continues
with the hosted models cheapest first (`gpt-oss-20b-groq`, `gpt-oss-120b-groq`,
`gemini-3.5-flash-lite`, `qwen3.8-27b-groq`, `gemini-3.5-flash`); a failed call moves on to the
next one and an answer under the tier's confidence gate escalates to the next, more capable one, at
most twice each. The runs of 2026-12-27 below predate the router and used that build's fixed T1
chain (`qwen2.5-1.5b-local`, then `gpt-oss-20b-groq`, then `gemini-3.5-flash-lite`). The
`faults_injected.model` counter only counts the live wrappers; in scripted mode the fake's own
injected failures show up as `model_calls_failed` and `model_retries` in the family rows instead.

### What a result contains and where it is stored

`Harness.collect` builds one JSON document; `persist` writes it to `private/benchmarks/<tag>.json`
(the folder is gitignored) and upserts the same document, minus the run ids, into the
`benchmark_run` table (`migrations/008_benchmark.sql`: tag, started and ended, hardware profile,
scripted flag, fault rate, sizes, the config it ran under, results, git sha). The dashboard reads
the table; `peopleos benchmark show <tag>` prints the headline lines (per family: runs, done, INR median, mean and p95, both automation rates, escalation and reserved shares, model calls, `model esc.` and `esc. INR`); `peopleos benchmark export
<tag>` writes the stored copy to a file.

| Key | Content |
|---|---|
| `tag`, `seed`, `scripted`, `fault_rate`, `sizes_requested`, `hardware_profile`, `started_at`, `ended_at`, `git_sha` | the run's identity and configuration |
| `human_actions_played`, `timer_advances` | how many times the harness acted as a person and how often it jumped the clock to a waiting timer |
| `faults_injected` | `connector` (from the mock's call log) and `model` (from the live wrappers) |
| `families.<family>` | `runs`, `by_state`, `completed`; `cost_inr` (n, median, mean, p95, max, total); `list_cost_inr_total`; `cost_by_tier`; `cost_by_hardware_profile`; `models` (tier, provider, model, calls, cost); `model_calls`, `model_payloads_logged`, `model_calls_failed`, `model_retries`, `model_escalations`, `model_escalation_rate`, `model_escalation_cost_inr`; `tokens`; `automation` (`no_back_office_touch`, `no_human_touch`, `completed`); `escalation` (`runs_with_exception_or_outage`, `rate`, `runs_with_reserved_decision`, `reserved_rate`, `steps_retried`); `cycle_time` (`machine_seconds`, `simulated_seconds`); `semantic_cache_hits` |
| `projection` | members, one line per family, fixed costs, variable and total INR per month measured and at list price, and the note that volumes and fixed costs are inputs |
| `modelled` | the pencil estimate: reference model, INR per call, per-run INR, assumptions |
| `run_ids` | every run the harness started, per family (file only) |

## Calibration and the scripted-onboarding caveat

A model reports a confidence with every answer. PeopleOS does not take that number at face value
([ADR-010](ARCHITECTURE_DECISIONS.md#adr-010-confidence-is-the-models-number-corrected-by-measurement)).
`peopleos models eval` runs the labelled sets in `config/eval/` (`doc_verifier.yaml`,
`intent_classification.yaml`) through the gateway and records, per `(model, task)` and per
confidence bin (10 bins), how many answers landed in the bin and how many were right
(`model_calibration`). At run time `Calibrator.calibrate` looks up the bin of the raw confidence,
pools neighbouring bins until it has at least three samples, and returns the Laplace-smoothed
accuracy `(correct + 1) / (n + 2)` as the confidence the engine compares with the threshold. Below
`min_samples_per_model` (20) samples the raw number is used and marked uncalibrated.
`peopleos models calibration <model> <task>` prints the curve with its expected calibration error.

On 2026-12-27 the curve for `qwen2.5-1.5b-local` on `doc_verifier` had 24 samples, calibrated,
ECE 0.4833: 21 answers in the 0.9 to 1.0 bin with a measured accuracy of 0.43, 3 in the 0.5 to 0.6
bin at 0.33. The same measured accuracy appears as `eval_accuracy.doc_verifier: 0.4167` in
`config/hardware_profiles.yaml` for `ram_4gb`.

**Why onboarding shows 0 % "no back-office touch" in the two small runs and 2.5 % in the full
run.** The onboarding workflow's `verify_docs` step (`packs/onboarding/workflows/onboarding.yaml`)
is an agent step with `confidence_threshold: 0.85` and `review_roles: [hr_bp]`. In a scripted run
the fake answers with `confidence: 0.93`, but the call is booked against the model that answered
it: in those runs the then-fixed T1 primary `qwen2.5-1.5b-local` (since 2026-12-29 the router
picks the cheapest model in the pool that clears the floor for the step's task class, which for
`simple` agent steps on the measured laptop is the same model), and the calibrator
(`peopleos/kernel/models/agent_runner.py`, keyed by that model and the agent name) applies its
curve: 0.93 falls in the 0.9 to 1.0 bin, so the calibrated confidence becomes about 0.43
((9 + 1) / (21 + 2)). That is below 0.85, so the engine opens a `review` task for the HR business
partner and marks the step `human_touch_kind = 'back_office'`. Nearly every completed onboarding
journey therefore carries a back-office touch. The live run shows the same 0 % for the same
reason: the real 1.5B model's confidence is corrected by the same curve. The 4 journeys (2.5 % of
159) without a back-office touch in the full run are most likely those whose `verify_docs` call
was retried on `gemini-3.5-flash-lite` after an injected failure: that model has no calibration
samples for `doc_verifier` (0 of the 20 required), so its raw 0.93 stood and passed the threshold.
A retry on `gpt-oss-20b-groq` does not pass: its 0.9 to 1.0 bin has 25 samples at 0.80 accuracy,
which calibrates 0.93 to about 0.78 ((20 + 1) / (25 + 2)). The stored result does not record which
step each call served, so this is the likely cause, not a measured one.
This is the measurement working as intended: a 1.5B model on the 4 GB profile is not yet reliable
enough on document verification to be trusted without a person, and the number says so. A larger
profile (`ram_8gb`, `ram_16gb`) has no measured accuracy yet (`null` in the profile file), so its
rate is unknown, not better.

## Results so far

Four runs were stored when this page was written (`peopleos benchmark list`, which prints start
times in UTC; the JSON files carry the same instants in IST). All four ran on the `ram_4gb`
profile with a 10 % fault rate and seed 42. The first is a tenth of the published size, the
second a small live run, the third and fourth the published 200 / 150 / 500 / 500 configuration
with the scripted provider: the third exposed three defects and the fourth is the same run after
they were fixed.

| Tag | Providers | Sizes (onb / exit / leave / help) | Faults injected | Duration | Started (IST) | Commit |
|---|---|---|---|---|---|---|
| `scripted-010-20261227` | scripted (`RoutingFakeProvider`) | 20 / 15 / 50 / 50 | 54 connector, 0 counted model (the fake failed 14 calls: 11 onboarding, 1 exit, 2 helpdesk) | 2 min 34 s (04:19:50 to 04:22:24) | 2026-12-27 04:19 | 3334c23 |
| `live-small-20261227` | real: Ollama `qwen2.5:1.5b` with `gpt-oss-20b-groq` failover | 5 / 5 / 20 / 20 | 16 connector, 7 model | 2 min 51 s (05:30:41 to 05:33:31) | 2026-12-27 05:30 | f7c4e70 |
| `scripted-full-20261227` | scripted (`RoutingFakeProvider`), zero token cost | 200 / 150 / 500 / 500 requested; 200 / 150 / 497 / 461 started | 536 connector, 0 counted model (the fake failed 67 calls: 44 onboarding, 18 exit, 5 helpdesk) | 68 min 55 s (06:09:20 to 07:18:15) | 2026-12-27 06:09 | 85951f0 |
| `scripted-full-20261227b` | scripted (`RoutingFakeProvider`), zero token cost | 200 / 150 / 500 / 500 requested; 200 / 150 / 500 / 492 started, all completed | 536 connector, 0 counted model (the fake failed 81 calls: 67 onboarding, 14 exit) | 32 min 7 s (09:08:50 to 09:40:57) | 2026-12-27 09:08 | dd7f678 |

**The live run was small on purpose.** Groq's free tier allows about 10 requests a minute on
`gpt-oss-20b` (HTTP 429 was observed on 2026-12-27, see `config/models.yaml`), Gemini's free tier
answered HTTP 429 "exceeded your current quota" for `gemini-3.1-pro-preview` (so it is disabled in
`config/models.yaml`), and the reference laptop is in the 4 GB class with a single Ollama slot
(`concurrency_limit: 1`). A 200 / 150 / 500 / 500 run with real providers would
have spent hours in rate-limit cooldowns, so the live run was sized at 5 / 5 / 20 / 20.

### `scripted-010-20261227`, per family

| Family | Runs | Completed | INR median / mean / p95 | No back-office touch | No human touch | Escalated | Reserved | Model calls (failed) | Cache hits | Cycle time, machine median | Cycle time, simulated median |
|---|---|---|---|---|---|---|---|---|---|---|---|
| onboarding | 20 | 11 (9 left `waiting`) | 0.000006 / 0.0000051 / 0.000006 | 0 % | 0 % | 45 % (9 runs) | 0 % | 52 (11) | 0 | 67.6 s | 48.1 days |
| exit | 15 | 15 | 0.000002 / 0.0000019 / 0.000002 | 100 % | 0 % | 0 % | 100 % | 16 (1) | 0 | 60.6 s | 96.7 days |
| leave | 50 | 49 (1 `waiting`) | 0 / 0 / 0 | 100 % | 83.7 % | 2 % (1 run) | 0 % | 0 | 0 | 7.6 s | 5.8 days |
| helpdesk | 50 | 50 | 0 / 0.00000072 / 0.000002 | 62 % | 62 % | 0 % | 0 % | 21 (2) | 31 | 0.57 s | 5.4 days |

Monthly projection at 1,795 members: **INR 0.00 measured** (0.0012), **INR 0.41 at list price**,
fixed costs INR 0. Human actions played: 206. Tokens: 18,661 in, 2,016 out.

The nine onboarding runs left `waiting` are a known harness defect of that commit, not a workflow
stall: the harness called `TaskService.resolve` without the required outcome, so every timed-out
"waiting for the pending systems" exception task was refused and the affected journeys stayed
open. Fixed in commit `6b67e5e` ("fix(benchmark): exception tasks are resolved with an outcome").
The 45 % escalation rate for onboarding is those nine runs.

### `live-small-20261227`, per family

| Family | Runs | Completed | INR median / mean / p95 | No back-office touch | No human touch | Escalated | Reserved | Model calls (failed) | Cache hits | Cycle time, machine median | Cycle time, simulated median |
|---|---|---|---|---|---|---|---|---|---|---|---|
| onboarding | 5 | 5 | 0.001418 / 0.003259 / 0.009884 | 0 % | 0 % | 0 % | 0 % | 19 (4): 15 Ollama, 4 Groq | 0 | 40.7 s | 37.1 days |
| exit | 5 | 5 | 0.00168 / 0.00156 / 0.002274 | 100 % | 0 % | 0 % | 100 % | 6 (1): 5 Ollama, 1 Groq | 0 | 32.8 s | 63.7 days |
| leave | 20 | 20 | 0 / 0 / 0 | 100 % | 90 % | 0 % | 0 % | 0 | 0 | 3.6 s | 8.0 hours |
| helpdesk | 20 | 20 | 0 / 0.00335 / 0.014241 | 75 % | 75 % | 0 % | 0 % | 8 (0): 8 Ollama | 12 | 8.6 s | 9.9 s |

Monthly projection at 1,795 members: **INR 4.93 measured**, **INR 5.13 at list price**, fixed
costs INR 0. Human actions played: 63; timer advances: 4. Tokens: 16,879 in, 3,661 out. The
measured INR here is almost entirely local compute (`compute_seconds × 0.0008 INR/s` for
`qwen2.5-1.5b-local`); the four Groq answers cost 0 INR on the free tier and their list value
appears in the list-price total. The helpdesk mean of 0.00335 INR with a median of 0 reflects the
semantic cache: 12 of 20 questions were answered from `semantic_cache` without a model call.

### `scripted-full-20261227`, per family

The published configuration, run with the scripted provider on 2026-12-27 from 06:09 to 07:18 IST
(68 minutes 55 seconds, about 69 minutes) at commit `85951f0`. Every model answer came from
`RoutingFakeProvider`, so the token cost is zero and the measured INR is local compute only; the
mocks injected 536 connector faults.

| Family | Requested | Started | Completed | INR median / mean / p95 | No back-office touch | No human touch | Escalated | Reserved | Model calls (failed) | Cache hits | Cycle time, machine median | Cycle time, simulated median |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| onboarding | 200 | 200 | 159 (41 left `running`) | 0.000004 / 0.0000036 / 0.000004 | 2.5 % (4 runs) | 0 % | 20.5 % (41 runs) | 0 % | 402 (44): 359 `qwen2.5-1.5b-local`, 36 `gpt-oss-20b-groq`, 7 `gemini-3.5-flash-lite` | 0 | 888 s | 466 days |
| exit | 150 | 150 | 148 (2 left `waiting`) | 0.000002 / 0.0000018 / 0.000002 | 100 % | 0 % | 0 % | 100 % (150 runs) | 167 (18): 150 `qwen2.5-1.5b-local`, 15 `gpt-oss-20b-groq`, 2 `gemini-3.5-flash-lite` | 0 | 543 s | 1,229 days |
| leave | 500 | 497 | 493 (4 left `running`) | 0 / 0 / 0 | 100 % | 83.0 % | 0.8 % (4 runs) | 2.0 % (10 runs) | 0 | 0 | 73 s | 551 days |
| helpdesk | 500 | 461 | 461 | 0 / 0.00000016 / 0.000002 | 100 % | 100 % | 0 % | 0 % | 47 (5): 42 `qwen2.5-1.5b-local`, 5 `gpt-oss-20b-groq` | 419 | 7.6 s | 530 days |

Monthly projection at 1,795 members: **INR 0.00 measured** (0.0004), **INR 0.19 at list price**,
fixed costs INR 0. Human actions played: 51,456; timer advances: 0. Tokens: 201,540 in, 16,523 out.

What the counts mean:

* **Completed 159 / 200 onboarding and 148 / 150 exit.** This run found three defects, all
  fixed and tested afterwards (commits `11ba48a` in the kernel and `b9da258` in the harness; the
  repeat is the next section). The 41 onboarding journeys were caught by a wait-step defect: a
  timed-out wait that a person had marked "resolved" timed out again on resume and opened the same
  exception task once per resolution (one journey collected 1,158 tasks), which is also why the
  harness played 51,456 human actions. The 2 exit journeys stopped at a two-person acceptance:
  SLA escalation had handed the task back to the Head of HR, who had already approved it as the
  manager, and the database's two-person rule (`approval_distinct_guard` in
  `migrations/003_guards_and_rls.sql`) refused the second signature, which is what the guard is
  for; escalation now walks past anyone who already approved. The third defect was in the harness:
  it advanced the shared clock by a person's response time for every task it played, not once per
  round, so the simulated clock ran years ahead and every re-entered wait timed out at once.
* **Started 497 / 500 leave and 461 / 500 helpdesk.** The harness asked for 500 of each; 497 and
  461 runs started (`run_ids` in the result file). The event inbox derives an event id from the
  event type and the payload (`ingest_event` in `peopleos/kernel/engine/executor.py`), so a request
  identical to an earlier one, the same employee asking the same question or the same employee
  requesting the same leave type for the same dates, is treated as a replay: `duplicate_count`
  goes up and no new run starts. The harness draws employees with replacement and repeats 60 % of
  the questions, so such collisions are expected. All per-family rates are over the runs that
  started.
* **Failed model calls are the fake's own faults.** The fake fails 10 % of calls with a retryable
  503, and the gateway retried each one on the next model in that build's fixed T1 chain (the router replaced the chains on 2026-12-29). That is why 36 + 7
  onboarding calls, 15 + 2 exit calls and 5 helpdesk calls are booked against `gpt-oss-20b-groq`
  and `gemini-3.5-flash-lite` (43, 17 and 5 retries, matching `model_retries`). The same fake
  answered them, at zero token cost.
* **Helpdesk needed 42 model answers for 461 questions.** 419 were served from `semantic_cache`
  (40 distinct questions, 60 % repeats), so both automation rates are 100 %. The cache's embedding
  calls (`BAAI/bge-small-en-v1.5`, local) cost 0.001971 INR of compute in the ledger; that is not
  part of the per-run figure.
* **Leave reached a reserved decision in 10 runs (2.0 %).** The leave workflow
  (`packs/leave/workflows/leave.yaml`) reserves over-entitlement for the policy owner; the two
  smaller runs had no such request.
* **Simulated cycle times are not usable in this run.** The harness has one clock for all
  journeys and advances it before every human action it plays (`_act_on_open_tasks` in
  `peopleos/benchmark/harness.py`), so with 51,456 actions a journey's simulated span includes
  the delays played for every other journey open at the same time. The machine times are real
  wall-clock spans while the engine worked through the whole batch on one laptop.

### `scripted-full-20261227b`, per family

The same configuration, repeated after the fixes, on 2026-12-27 from 09:08:50 to 09:40:57 IST
(32 minutes 7 seconds) at commit `dd7f678`. Scripted provider, zero token cost; the mocks injected
536 connector faults; the fake failed 81 model calls (67 onboarding, 14 exit), each retried on
the next model of that build's fixed tier-1 chain. Every journey that started completed; the harness played
2,156 human actions, jumped the clock to a waiting timer 10 times and left no step open.

| Family | Requested | Started | Completed | INR median / mean / p95 | No back-office touch | No human touch | Escalated | Reserved | Model calls (failed) | Cache hits | Cycle time, machine median | Cycle time, simulated median |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| onboarding | 200 | 200 | 200 | 0.000006 / 0.0000050 / 0.000006 | 2.0 % (4 runs) | 0 % | 20.5 % (41 runs) | 0 % | 625 (67): 560 `qwen2.5-1.5b-local`, 56 `gpt-oss-20b-groq`, 9 `gemini-3.5-flash-lite` | 0 | 1,059 s | 71.1 days |
| exit | 150 | 150 | 150 | 0.000002 / 0.0000018 / 0.000002 | 95.3 % | 0 % | 4.7 % (7 runs) | 100 % (150 runs) | 163 (14): 150 `qwen2.5-1.5b-local`, 12 `gpt-oss-20b-groq`, 1 `gemini-3.5-flash-lite` | 0 | 654 s | 61.0 days |
| leave | 500 | 500 | 500 | 0 / 0 / 0 | 99.2 % | 82.2 % | 0.8 % (4 runs) | 2.0 % (10 runs) | 0 | 0 | 75 s | 1.0 day |
| helpdesk | 500 | 492 | 492 | 0 / 0 / 0 | 100 % | 100 % | 0 % | 0 % | 0 | 465 | 5.4 s | 6.3 s |

Monthly projection at 1,795 members: **INR 0.00 measured** (0.00018), **INR 0.04 at list price**,
fixed costs INR 0. Tokens: 178,840 in, 19,267 out (the scripted provider's approximation).

What the counts mean:

* **Every journey completed.** 200 onboarding, 150 exit, 500 leave and 492 helpdesk runs ended
  `completed`; the harness's new `stuck_steps_left_open` counter is 0.
* **Started 492 / 500 helpdesk.** 465 questions started the answer workflow and 27 questions
  were complaints (the screen in `packs/helpdesk/screen.py` routes them to the id-only complaint
  workflow instead of an answer); both are counted. The 8 others were, by the seed, the same
  person asking the same question as in an earlier run on this database, and the event inbox
  treats an identical payload as a replay of the event it already holds (`duplicate_count` on
  `helpdesk.question` rows rose from 2 to 10 during the run); no run starts for a replay, by
  design. Leave started 500 / 500 because each request now carries its own note.
* **Helpdesk made no model call.** The semantic cache (`semantic_cache`) already held every one
  of the 40 distinct questions from the earlier runs on the same database, so all 465 questions
  were served from it. On a fresh database the first occurrence of each question goes to the
  model, as in the first full run (47 calls). The cache's embedding calls cost 0.001813 INR of
  local compute, booked outside the per-run figure.
* **Onboarding automation is unchanged** and the caveat below still applies: 196 of 200
  journeys carried one HR review of the document verdict because scripted calls inherit the
  1.5B model's calibration curve; the 4 that did not were verdicts retried on
  `gemini-3.5-flash-lite`, which has no calibration samples yet. Escalation at 20.5 % is the 41
  journeys in which a connector fault outlasted its retries and a person resolved the outage
  task; the remaining 159 recovered on retry alone (192 steps retried in all).
* **Exit's seven escalations** are `fnf_draft` steps whose payroll connector call failed past its
  retries; a person resolved each exception and the run went on. Reserved stays at 100 %
  because every acceptance is a reserved decision with two named approvers and step-up.
* **Simulated cycle times are upper bounds.** The harness still has one clock for every journey
  and now advances it once per round by the slowest person played (146 days of skew over the
  run), so a journey's simulated span includes rounds spent on other journeys. The machine times
  are real wall-clock spans while the engine worked through the whole batch on one laptop.

### Model evaluations and the machine, 2026-12-29

`peopleos models eval` was run on 2026-12-29 on the reference laptop against every enabled model,
one call per labelled example, with the hosted calls paced by `hosted_requests_per_minute` (10).
The rows below are read from `eval_run` (`n` is the examples answered; a set with fewer than
`MIN_EVAL_N` = 10 answers is not a measurement). The router uses the latest row per model and task,
averaged over the two tasks, as the model's measured capability; `peopleos models list` shows the
same numbers in its capability column, marked `measured` or `assumed`.

| Model | `doc_verifier` (correct / n) | `intent` (correct / n) | Capability used by the router |
|---|---|---|---|
| `qwen2.5-1.5b-local` | 0.417 (10 / 24) | 0.550 (22 / 40) | 0.48 measured |
| `gpt-oss-20b-groq` | 0.625 (15 / 24) | 0.875 (35 / 40) | 0.75 measured |
| `gpt-oss-120b-groq` | 0.708 (17 / 24) | 0.925 (37 / 40) | 0.82 measured |
| `gemini-3.5-flash-lite` | 0.905 (19 / 21) | 0.972 (35 / 36) | 0.94 measured |
| `qwen3.8-27b-groq` | 0.958 (23 / 24) | 0.975 (39 / 40) | 0.97 measured |
| `gemini-3.5-flash` | 1.000 (7 / 7), below the 10 needed, so ignored | not run | 0.82 assumed (the catalogue prior) |

What the numbers change. Under the `balanced` preference the capability floors are 0.30 for simple
work, 0.55 for moderate work (and the chat `explain` class) and 0.75 for complex work, so on this
laptop `qwen2.5-1.5b-local` (0.48) answers simple work only and `gpt-oss-20b-groq` (0.75) is the
cheapest model for everything else. `uv run peopleos hardware plan` prints that table with the
estimated cost per 1,000 calls: ₹2.06 for the local model and ₹21.60 for `gpt-oss-20b-groq` at
list price. The local figure is the median latency of the model's successful calls in `cost_ledger`
(2.57 s over the two logged so far) times its compute rate of ₹0.0008 per second, so it moves as
the ledger fills; the hosted figure is the price table applied to the estimated tokens.

The machine. `hardware check` #3 (2026-12-29, 11:26 UTC) measured 8.42 GB of RAM with 0.77 GB free
at the time, 4.0 GB of VRAM, 79.3 GB of free disk and Ollama up with `qwen2.5:1.5b` installed. On
that otherwise idle machine the installed model was timed at 79.0 tokens per second with a 5.43 s
first token (load plus prompt evaluation) and 0.47 GB of peak RAM. Three re-checks from the Models
page during the screenshot walk (#5, #7 and #8, 12:13 to 12:24 UTC), with the full stack, a browser
and the tests running and 0.04 to 0.27 GB of RAM free, timed it at 56.0, 52.3 and 52.5 tokens per
second, about 53 under load, with the model already resident (first token 0.18 to 0.42 s). The 7 B
model is downloadable but borderline here (14 tokens per second estimated, 4.8 GB needed) and the
14 B model cannot run (9.5 GB needed). The router's pool is built from the newest such row, and
`hardware plan` and the Models page show the speed that row carries: measured when that check timed
the model, otherwise an estimate labelled as such. Row #9 (12:33 UTC, a check run without
timing) carried no timing and put the 98.5 tokens per second estimate back on screen; row #10
(16:34 UTC, a timed `hardware check` with the four servers up and 0.84 GB of RAM free) timed the model at
67.2 tokens per second with a 10.18 s first token, the cold load again after the 15-minute
`keep_alive` had evicted the weights, and is the row the commands read now.

No benchmark has been run with the router yet. The four stored runs predate it, so their results
carry no escalation fields; the next run will fill `model esc.` and `esc. INR`.

### Reading across the runs

* Leave costs nothing in every run because rules in code decide it; no agent step exists in
  `leave.v1`. Its "no human touch" rate (83.7 % scripted tenth, 90 % live, 83.0 % full) is the
  share of requests that needed no manager confirmation.
* Exit reaches a reserved decision in 100 % of runs by design: accepting a resignation is a
  floor entry in `governance/reserved_decisions.yaml`.
* Helpdesk's two rates are equal because the only human who ever touches a helpdesk run is a
  back-office person (a question the model could not answer with confidence). The rate climbs
  with volume because repeats hit the semantic cache: 31 hits in 50 questions (62 %), 12 in 20
  live (75 %), 419 in 461 (100 %, every uncached question answered without a person), and 465 in
  465 in the repeated full run, where the cache was already warm from the earlier runs.
* The simulated cycle times are long because `human_latency` adds days for candidates and
  employees and the onboarding workflow itself waits up to P3D for documents, P7D for the policy
  acknowledgement and P30D for the day-30 check-in. In the full runs they are inflated further by
  the shared harness clock, as explained above; the repeated run's 71 days for onboarding is an
  upper bound, not the span of one journey on its own.

## How to read the numbers honestly

* Per-run INR figures are measured on free tiers and a laptop. The list-price column is the
  number to use when a paid plan is on the table; the fixed-cost lines are zero until a bill exists.
* Hosted prices are `third_party` in `config/models.yaml`; verify them against the providers'
  pricing pages before relying on a projection.
* The live sample is small. Five onboarding runs give a mean, not a distribution. The full
  200 / 150 / 500 / 500 run has the published sizes, but its model answers are scripted, so its
  cost figures measure local compute and its automation figures measure the engine, the
  calibration curves and the harness, not model quality.
* The 0 % to 2.5 % onboarding automation rate is a measured limit of the 1.5B model on a 4 GB
  profile, explained above, not a property of the workflow.
* Monthly volumes (27 / 22 / 2,154 / 1,436) are assumptions about TBO's 1,795 members, stated as
  inputs on the dashboard and in `config/benchmark.yaml`.
* The model evaluations are measured on labelled synthetic sets of 24 and 40 examples. They rank
  the models on this laptop today and feed the router; they are not a benchmark of the models in
  general, and a hosted set that answered fewer than 10 examples is ignored.
