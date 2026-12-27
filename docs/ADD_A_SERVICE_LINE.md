[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# How to add a new service line

A service line is a **pack**: a directory under `packs/` that the worker loads at start. It brings
its own workflows, skills, agents, connectors, rules, migrations and API routes. It never edits
the kernel; a CI check (`scripts/check_kernel_untouched.py`) fails a change that touches both.

This guide builds a pack in about thirty minutes. The hiring pack at the end was built this way;
its timing is recorded in [The hiring example](#the-hiring-example).

## Before you start

```bash
uv run peopleos doctor          # .env, Docker, database, Ollama, ports
uv run peopleos pack list       # what a worker loads today
```

You need the stack from the README (`peopleos up`, `peopleos db migrate`, `peopleos seed`).

## Step 1: scaffold (2 minutes)

```bash
uv run peopleos new pack travel_advance --title "Travel advance"
```

This copies `packs/_template` to `packs/travel_advance/` with every placeholder filled, and adds
`tests/test_pack_travel_advance.py`:

| File | What it is |
|---|---|
| `pack.yaml` | name, version, owner role, docs link |
| `workflows/request.yaml` | the journey: facts skill, rule, manager tap, reserved exception, fulfil, decline |
| `skills.yaml` + `skills.py` | the deterministic things a step can do, each with its `action`, `is_write` and data classes |
| `policies/travel_advance/eligibility.yaml` | the rule in code with golden tests; editable later in the Policy editor |
| `agents.yaml` | an optional model step; delete it when no model is needed |
| `api.py` | routes mounted under `/api` without touching the kernel |
| `README.md` | the one-page description screens link to |

Run the check now; the scaffold passes it:

```bash
uv run peopleos pack check travel_advance
```

## Step 2: the rule first (5 minutes)

Open `policies/travel_advance/eligibility.yaml`. Put the policy clause in `source:`, rename the
inputs to what the policy actually depends on, and write the golden tests before the steps. Rules
use the safe expression language described in [POLICY_AUTHORING.md](POLICY_AUTHORING.md): no
loops, no imports, a fixed set of functions (`days_between`, `add_working_days`, `round_inr`,
...). Anything that must be a person's call becomes a `flags:` entry of kind `reserved_decision`
and a `decision` value the workflow routes on.

```bash
uv run peopleos policies test travel_advance.eligibility
```

## Step 3: the workflow (8 minutes)

Open `workflows/request.yaml`. Keep the shape:

1. **facts** (skill, read-only): everything the rule needs, nothing more. P3 fields (salary,
   identifiers, bank, health) stay out.
2. **decide** (rule): the rule from step 2.
3. **a person only when the rule says so**: a `human_task` with `when:` and `assignees:` from the
   org chart (`reporting_manager`, `hr_bp`, `policy_owner`, `hiring_manager`, `recruiter`, or a
   company role holder). A reserved action is named with `action:`; the registry decides who
   approves, with step-up, and nobody can auto-approve it.
4. **fulfil** (skill, write): the work, through `connector_ensure`/`connector_call` so a retry
   never does it twice (`ctx.idem_key`).
5. **end**, plus a **declined** branch reached through `on_reject:`.

Templates are `{{ inputs.x }}`, `{{ vars.saved }}`, `{{ steps.id.field }}`, `{{ event.x }}`. A
step runs when its `when:` is true; `save_as:` stores a skill's output under `vars`.

Every step passes the policy decision point before it runs, reads included. The PDP sees the
skill's declared `action`, `is_write` and `data_classes`, so declare them truthfully.

## Step 4: skills (8 minutes)

Each function in `skills.py` takes `(ctx, params)` and returns a JSON-able dict. `ctx` gives you
the connection (already under the caller's row-level security), `run_id`, `principal`, `subject`,
`connectors`, `rules`, `company`, `clock`, and `approval` once a reserved step was approved. Raise
`SkillError` for anything the run should stop on; the engine retries by `on_error` and opens an
outage task for the connector's owner when a system is down.

Need an external system? Generate the connector and its skill stubs from the vendor's OpenAPI
file:

```bash
uv run peopleos connector generate bgv --openapi vendor/bgv-openapi.yaml --pack travel_advance
```

Set `BGV_BASE_URL` in `.env` (point it at `mocks/` while developing; see `mocks/app.py` for the
pattern). Every call carries an idempotency key and, after a reserved approval, the approval
reference headers the payroll mock insists on.

## Step 5: a model, only if you must (3 minutes)

Most service lines need none. If free text has to be classified or summarised, keep
`agents.yaml`: pick tier T1 (the cheapest that works; the gateway falls back to the next tier and
to rules), set `confidence_threshold`, and route unsure answers to a role with
`on_low_confidence: human_task` and `review_roles`. The agent's inputs go through the PII egress:
identifiers are masked, names tokenised, P3 fields refused, and the exact payload is kept in the
model-input viewer. Mask free text in your API before it is stored (`mask_text`).

Agents run on an agent account from `peopleos/company/seed.py` (`AGENT_ACCOUNTS`); the template
uses `agent:policy_helper`.

## Step 6: tests and check (4 minutes)

```bash
uv run peopleos pack check travel_advance
uv run pytest tests/test_pack_travel_advance.py -q
```

The generated test drives the real engine against the seeded database with scripted models. Add
one test per human touch and one for the reserved exception. Then the red-team basics the brief
asks for: an agent token cannot decide the task, a requester cannot approve their own request,
and the reserved step refuses to run without a step-up verified approval. The kernel tests
already cover the mechanisms; your test shows them firing on your flow.

## Step 7: wire it into the product (3 minutes)

* **Chat**: the concierge starts your workflow when a skill emits your event; add an intent to
  `packs/concierge` or expose `POST /api/<pack>/request`.
* **Screens**: link the README from the relevant definition screen with `DocsLink`.
* **Lifecycle**: if the service line changes what happens in a lifecycle state, add it to
  `config/governance.yaml#lifecycle` so the Access and Visibility page shows it.
* **Docs**: a line in `docs/RECIPES.md` or the user guide.

Commit the pack on its own. `scripts/check_kernel_untouched.py origin/main HEAD` must print
`ok: 0 kernel file(s)`.

## The hiring example

`packs/hiring_example/` (pack name `hiring`) is the worked example: blind ranking on structured,
job-relevant features from the requisition's own criteria, with reasons.

| Guarantee | Where |
|---|---|
| Name, photo, gender, age, address and their proxies never enter a feature dict or a model payload | `strip_protected` in the kernel, called by `hiring.intake` and `hiring.rank`; `mask_resume` in the pack removes identity lines and tokenises the name |
| Every rank carries criteria, weights and an evidence span | `RankingExplanation` (kernel schema) validated before anything is stored |
| A resume that tries to instruct the system changes nothing | `looks_like_injection` (kernel) → `security_event` + a `security` task for the recruiter; the model step is skipped |
| The recruiter reviews every rank and may override with a reason | `review` task; `POST /api/hiring/candidates/{id}/override` writes audit event `hiring.ranking.override` |
| Rejection is reserved | `hiring.reject` matches `hiring.final`: hiring manager, then Head of HR, each with step-up |
| The adverse-impact report never feeds a model | `adverse_impact` (kernel) over counts in `adverse_report`; checked by a test that scans the model payload log |
| Rules in code wherever possible | scoring is code; `hiring.shortlist` holds the thresholds and is editable in the Policy editor |

**Timing.** Writing the pack from the template conventions (manifest, two workflows, five skills,
one agent, one rule, the API module and the README) took 12 minutes of wall-clock time on
2026-12-27 (04:58 to 05:10 IST), including the tests passing against the real engine. Two kernel
bugs surfaced while doing it (the engine's candidate subject loader queried a column that did not
exist, and the policy decision point did not grant a hiring manager read access the row-level
policy already allowed); they were fixed in separate kernel commits, which is exactly the
separation the CI check enforces. Nothing in `peopleos/kernel/` references the pack
(`tests/test_pack_hiring.py::test_kernel_has_no_reference_to_the_hiring_pack`).

Tests: `tests/test_pack_hiring.py`. Recipes for five more service lines: [RECIPES.md](RECIPES.md).
