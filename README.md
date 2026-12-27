# PeopleOS

**Agents do the work. People make the decisions that matter.**

PeopleOS is an agent-first HR platform for onboarding, leave, helpdesk, resignation and exit, with a hiring example built on the same kernel. Agents draft, extract, route and chase. Every action an agent takes, including a read, passes a policy decision point. Reserved decisions always wait for a named human with re-authentication, and no agent can ever approve, delegate or switch anything off. Sensitive personal data never reaches a model. Costs are measured from real runs, not estimated.

**Start here:** [User guide](docs/USER_GUIDE.md) (for evaluators) · [Developer guide](docs/DEVELOPER_GUIDE.md) · [Docs index](docs/INDEX.md)

> Everything in this repository is synthetic: the company "TBO" here is a generated demo tenant with fake people, fake identifiers and mock systems. No real personal data is used anywhere.

## The problem

HR work is a long chain of small, rule-bound steps across many systems, and most of it is chasing: documents, approvals, access, assets, settlements. Generative AI can do the drafting and the chasing, but an HR system holds the most sensitive data in a company (Aadhaar, PAN, bank accounts, salaries, health, complaints) and makes decisions people have a legal right to have made by a person. An AI-native HR platform therefore needs guardrails that are enforced in code and in the database, not in a prompt, and a cost story that is measured, not promised.

## What it does

| Area | What the agents do | What only humans decide |
|---|---|---|
| Onboarding | Build the plan, verify documents (structured features only), open IT, admin and finance tasks through connectors, chase, confirm day 1 | Document verdicts under the confidence gate, exceptions, the manager's day-1 confirmation |
| Leave | Answer balances, evaluate the policy rules, file the request, remind the approver | The manager's approval (named, with reason) |
| Helpdesk | Grounded answers from the handbook with citations, semantic cache | Anything the handbook does not cover becomes a task |
| Resignation and exit | Notice dates, clearances, settlement draft, access revocation on the last day | Acceptance, early release and settlement release (reserved, with step-up) |
| Hiring (example pack) | Blind ranking on job-relevant features, explanations with evidence, adverse-impact report counted in code | Shortlist review, override with a logged reason, rejection (reserved, two named humans) |
| Governance | Policy drafts checked against golden tests, a chatbot that answers from the policy text | Policy activation by two distinct humans, the reserved registry, the kill switch |
| Privacy | DSAR export, retention job, erasure by anonymisation with a tombstone | Erasure (compliance only, exited people, statutory hold) |

Channels: web chat and pages, Slack (Socket Mode, no public URL) and Microsoft Teams, all through the same concierge pack and the same policies.

Screenshot pending: `docs/screenshots/02-employee-chat.png`
<!-- ![An employee asks for leave in chat; the concierge answers with the balance and asks for confirmation](docs/screenshots/02-employee-chat.png) -->

Screenshot pending: `docs/screenshots/03-onboarding-timeline.png`
<!-- ![A joiner's onboarding timeline: what the agents did, what waits for a human](docs/screenshots/03-onboarding-timeline.png) -->

## Architecture

```mermaid
flowchart LR
  subgraph Channels
    W[Web app<br/>React + Vite]
    S[Slack<br/>Socket Mode]
    T[Teams]
  end
  subgraph API["FastAPI (127.0.0.1:8000)"]
    R[Routers]
    P[Principal<br/>JWT + step-up]
  end
  subgraph Kernel["Kernel (frozen)"]
    PDP[Policy decision point]
    E[Engine<br/>events, runs, steps]
    TK[Human tasks<br/>named approvers]
    G[Model gateway<br/>masking, tiers, calibration, cost]
    A[Audit chain]
    K[Kill switch]
  end
  subgraph Ext["Extension points"]
    PK[Packs: onboarding, leave,<br/>helpdesk, exit, concierge, hiring]
    PO[Policies as rules]
    RG[Reserved registry]
    CN[Connectors to mocks]
  end
  DB[(PostgreSQL 16<br/>RLS, triggers, pgvector)]
  M1[Ollama local model]
  M2[Groq / Gemini<br/>free tiers, demo-only]
  W & S & T --> R --> P --> PDP
  PDP --> E --> TK
  E --> PK --> CN
  PDP --> PO & RG
  E --> G --> M1 & M2
  PDP & E & TK & G --> A --> DB
  K -.writes fail closed.-> PDP
```

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the ten diagrams (layers, request flow, governed flow, three-layer enforcement, model routing, database, hierarchy, pack layout, channel flow, hardware profiles) and [docs/ARCHITECTURE_DECISIONS.md](docs/ARCHITECTURE_DECISIONS.md) for the why.

## Quick start

Prerequisites: **Python 3.12**, **[uv](https://docs.astral.sh/uv/)**, **Node 22+**, **Docker Desktop**, **Git**. Ollama is optional (the 4 GB profile pulls `qwen2.5:1.5b`; without it the system runs on rules and human tasks).

### Step 1 — Install the prerequisites

Each block below checks what's already installed and installs only what's missing. Pick the one for your OS, expand it, and run it.

<details>
<summary><strong>Windows</strong> (PowerShell — winget ships with Windows 11 / updated Windows 10)</summary>

```powershell
function Test-Cmd($name) { [bool](Get-Command $name -ErrorAction SilentlyContinue) }
function Refresh-Path {
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" +
                [System.Environment]::GetEnvironmentVariable("Path","User")
}

if (-not (Test-Cmd winget)) {
    Write-Host "winget missing. Install 'App Installer' from the Microsoft Store, then re-run." -ForegroundColor Red
    exit 1
}

if (-not (Test-Cmd git)) {
    winget install --id Git.Git -e --accept-package-agreements --accept-source-agreements
    Refresh-Path
}
Write-Host "Git: $(git --version)" -ForegroundColor Green

if (-not (Test-Cmd python) -or ((python --version) -notmatch "3\.12")) {
    winget install --id Python.Python.3.12 -e --accept-package-agreements --accept-source-agreements
    Refresh-Path
}
Write-Host "Python: $(python --version)" -ForegroundColor Green

if (-not (Test-Cmd uv)) {
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    Refresh-Path
    $env:Path += ";$env:USERPROFILE\.local\bin"
}
Write-Host "uv: $(uv --version)" -ForegroundColor Green

$nodeMajor = 0
if (Test-Cmd node) { $nodeMajor = [int]((node --version) -replace 'v(\d+)\..*','$1') }
if ($nodeMajor -lt 22) {
    winget install --id OpenJS.NodeJS.LTS -e --accept-package-agreements --accept-source-agreements
    Refresh-Path
}
Write-Host "Node: $(node --version)" -ForegroundColor Green

if (-not (Test-Cmd docker)) {
    winget install --id Docker.DockerDesktop -e --accept-package-agreements --accept-source-agreements
    Write-Host "Docker Desktop installed. Launch it from the Start menu once (it needs WSL2 + a restart on first run)." -ForegroundColor Yellow
} else {
    Write-Host "Docker: $(docker --version)" -ForegroundColor Green
}

# optional: winget install --id Ollama.Ollama -e

Write-Host "`nClose and reopen your terminal so PATH changes apply everywhere." -ForegroundColor Cyan
```

</details>

<details>
<summary><strong>macOS</strong> (bash/zsh terminal, Homebrew)</summary>

```bash
#!/usr/bin/env bash
set -e
has() { command -v "$1" >/dev/null 2>&1; }

if ! has brew; then
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  if [ -d /opt/homebrew/bin ]; then eval "$(/opt/homebrew/bin/brew shellenv)"; echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
  else eval "$(/usr/local/bin/brew shellenv)"; echo 'eval "$(/usr/local/bin/brew shellenv)"' >> ~/.zprofile; fi
fi
echo "Homebrew: $(brew --version | head -1)"

has git || brew install git
echo "Git: $(git --version)"

has python3.12 || { brew install python@3.12; brew link --overwrite python@3.12; }
echo "Python: $(python3.12 --version)"

if ! has uv; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
  echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zprofile
fi
echo "uv: $(uv --version)"

NODE_MAJOR=0; has node && NODE_MAJOR=$(node --version | sed 's/v\([0-9]*\).*/\1/')
if [ "$NODE_MAJOR" -lt 22 ]; then brew install node@22; brew link --overwrite node@22; fi
echo "Node: $(node --version)"

if ! has docker; then
  brew install --cask docker
  echo "Docker Desktop installed. Open Docker.app from Launchpad once to finish setup."
else
  echo "Docker: $(docker --version)"
fi

# optional: brew install ollama

echo "Open a new terminal tab so PATH changes apply everywhere."
```

</details>

<details>
<summary><strong>Linux</strong> (bash — Debian/Ubuntu, Fedora or Arch; auto-detects the package manager)</summary>

```bash
#!/usr/bin/env bash
set -e
has() { command -v "$1" >/dev/null 2>&1; }

if has apt-get; then PM=apt; elif has dnf; then PM=dnf; elif has pacman; then PM=pacman
else echo "Unsupported package manager — install git, python3.12, node 22+, docker manually."; exit 1; fi
echo "Package manager: $PM"

if ! has git; then
  case "$PM" in
    apt) sudo apt-get update && sudo apt-get install -y git ;;
    dnf) sudo dnf install -y git ;;
    pacman) sudo pacman -Sy --noconfirm git ;;
  esac
fi
echo "Git: $(git --version)"

if ! has python3.12; then
  case "$PM" in
    apt) sudo add-apt-repository -y ppa:deadsnakes/ppa && sudo apt-get update && sudo apt-get install -y python3.12 python3.12-venv ;;
    dnf) sudo dnf install -y python3.12 ;;
    pacman) sudo pacman -Sy --noconfirm python ;;
  esac
fi
echo "Python: $(python3.12 --version)"

if ! has uv; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
  grep -qxF 'export PATH="$HOME/.local/bin:$PATH"' ~/.bashrc || echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
fi
echo "uv: $(uv --version)"

NODE_MAJOR=0; has node && NODE_MAJOR=$(node --version | sed 's/v\([0-9]*\).*/\1/')
if [ "$NODE_MAJOR" -lt 22 ]; then
  case "$PM" in
    apt) curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash - && sudo apt-get install -y nodejs ;;
    dnf) curl -fsSL https://rpm.nodesource.com/setup_22.x | sudo bash - && sudo dnf install -y nodejs ;;
    pacman) sudo pacman -Sy --noconfirm nodejs npm ;;
  esac
fi
echo "Node: $(node --version)"

if ! has docker; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
  echo "Added $USER to the docker group — log out/in (or run 'newgrp docker') for it to take effect."
fi
echo "Docker: $(docker --version)"

# optional: curl -fsSL https://ollama.com/install.sh | sh

echo "Open a new shell session so PATH and group changes apply."
```

</details>

### Step 2 — Start Docker Desktop

Launch Docker Desktop (Windows/macOS) and wait for the tray/menu-bar icon to say it's running — the CLI being installed is not the same as the engine being up. Confirm with:

```bash
docker info
```

If that errors with something like `cannot find the file specified` or `Cannot connect to the Docker daemon`, Docker Desktop isn't running yet; open it and wait, then try again. On Linux the daemon runs as a service and needs no manual launch (`sudo systemctl status docker` to check).

### Step 3 — Clone and configure

```bash
git clone https://github.com/yogk2004/PeopleOS-Token_Limit_Reached.git
cd PeopleOS-Token_Limit_Reached
uv sync --all-extras            # locked, hashed dependencies
```

Copy the env template, then fill it in:

<details>
<summary><strong>macOS / Linux</strong></summary>

```bash
cp .env.example .env
```

</details>

<details>
<summary><strong>Windows</strong> (PowerShell or cmd)</summary>

```powershell
copy .env.example .env
```

</details>

Open `.env` and set at least `DEMO_PASSWORD` plus whichever API keys you have (`GROQ_API_KEY`, `GEMINI_API_KEY`, etc. — all optional, the system runs on rules without them). Two values can't be left as the `change-me-64-hex` placeholder or the next steps will fail with a `non-hexadecimal number` error: `SECRET_KEY` (signs session tokens) and `PEOPLEOS_MASTER_KEY` (wraps the PII encryption keys). Generate a fresh 64-character hex string for **each** of them — don't reuse the same value twice:

<details>
<summary><strong>Windows / macOS / Linux</strong> — generate a secret (run twice, once per key)</summary>

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

</details>

Paste the two outputs into `.env`:

```
SECRET_KEY=<first generated value>
PEOPLEOS_MASTER_KEY=<second generated value>
```

### Step 4 — Bring up the stack

```bash
uv run peopleos up              # Postgres (pgvector) and the mock vendor systems, on 127.0.0.1 only
uv run peopleos doctor
uv run peopleos db migrate
uv run peopleos seed            # 1,800+ synthetic people, policies, candidates
uv run peopleos hardware pull   # optional: the profile's local model through Ollama
```

### Step 5 — Run it (three terminals)

```bash
uv run peopleos run api
uv run peopleos run worker
uv run peopleos run web         # http://127.0.0.1:5173 (runs npm ci the first time)
```

Every port binds to 127.0.0.1. Secrets live in `.env` only (`.env.example` lists them). The full walk-through, reset and recovery steps are in the [Developer guide](docs/DEVELOPER_GUIDE.md).

Screenshot pending: `docs/screenshots/01-login.png`
<!-- ![Sign-in page](docs/screenshots/01-login.png) -->

## Demo accounts

All accounts use the password set as `DEMO_PASSWORD` in your `.env`. It is never printed.

| Account | Person | Use it for |
|---|---|---|
| `ravi.nair@tbo.example` | Ravi Nair, SDE2 (employee) | Chat, leave, helpdesk, resignation, own DSAR export |
| `meera.rao@tbo.example` | Meera Rao, Engineering Manager | Approvals with step-up, the chat approval refusal |
| `priya.sharma@tbo.example` | Priya Sharma, joining in 21 days | The onboarding timeline as the joiner |
| `kavya.iyer@tbo.example` | Kavya Iyer, Head of HR | Dashboard, Policies, Controls (kill switch), Model inputs, Access, People |
| `arjun.mehta@tbo.example` | Arjun Mehta, HR Operations Lead | Document reviews, reveal with purpose |
| `rohan.das@tbo.example` | Rohan Das, Compliance and Legal Lead | Second policy approver, DSAR, erasure, retention |
| `tara.bose@tbo.example` | Tara Bose, Talent Acquisition Lead | Hiring board, ranking, override |
| `dev.khanna@tbo.example` | Dev Khanna, Head of IT | IT tasks, Model inputs, rules-only switch |
| `nisha.verma@tbo.example` | Nisha Verma, Finance Controller | Payroll and settlement tasks |
| `vikram.singh@tbo.example` | Vikram Singh, Head of Admin and Facilities | Access cards, desks, assets |
| `sunita.menon@tbo.example` | Sunita Menon, ICC Presiding Officer | Complaints (humans only) |

## Hardware profiles

The active profile is `HARDWARE_PROFILE` in `.env` (`peopleos hardware show|check|set|pull`).

| Profile | Local model (T1) | Expected RAM | Status |
|---|---|---|---|
| `ram_4gb` | `qwen2.5:1.5b` via Ollama | about 2.3 GB total | **Measured** on the development laptop; the demo profile |
| `ram_8gb` | `qwen2.5:7b` | about 6.2 GB | Configured, switch by config, **untested** here |
| `ram_16gb` | `qwen2.5:14b` | about 11 GB | Configured, switch by config, **untested** here |

Hosted models (Groq and Gemini free tiers) are the failover chain on every profile and are demo-only. Details: [docs/HARDWARE_PROFILES.md](docs/HARDWARE_PROFILES.md), [docs/MODELS.md](docs/MODELS.md).

## Measured results

The rule of this project is "measure, do not estimate": INR per completed workflow comes from the cost ledger that real runs on synthetic data wrote, with a monthly projection at TBO's volume of 1,795 members. How the numbers are made: [docs/MEASUREMENT.md](docs/MEASUREMENT.md). Stored runs (`peopleos benchmark list|show`):

**Full size, scripted provider** (`scripted-full-20261227b`, 2026-12-27, 32 minutes, 4 GB profile, 10 % injected faults: 536 connector faults, 81 failed model calls retried on the next model). The scripted provider answers in process at zero token cost, so the INR column is local compute; the list-price column prices the same calls at the hosted rates in `config/models.yaml`.

| Family | Requested | Completed | INR per completed workflow, measured mean (p95) | No back-office touch | No human touch | Escalated to a person | Reserved decision | Model calls |
|---|---|---|---|---|---|---|---|---|
| Onboarding | 200 | 200 | 0.0000050 (0.000006) | 2.0 % | 0 % | 20.5 % | 0 % | 625 |
| Exit | 150 | 150 | 0.0000018 (0.000002) | 95.3 % | 0 % | 4.7 % | 100 % | 163 |
| Leave | 500 | 500 | 0 (0) | 99.2 % | 82.2 % | 0.8 % | 2.0 % | 0 |
| Helpdesk | 500 | 492 | 0 (0) | 100 % | 100 % | 0 % | 0 % | 0 (465 cache hits) |

Monthly projection at 1,795 members: **INR 0.00 measured, INR 0.04 at list price**, fixed costs INR 0. Eight helpdesk asks were exact repeats of earlier asks on the same database and were treated as replays; helpdesk made no model call because the semantic cache was already warm from earlier runs (the first full-size run, on a colder cache, made 47). Onboarding's 0 % "no human touch" is honest: the 1.5B verifier's calibrated confidence sits under the 0.85 gate, so each journey carries one HR review of the document verdict, and the manager's day-one confirmation is a human step by design.

**Small live run with the real providers** (`live-small-20261227`: 5 onboarding, 5 exit, 20 leave, 20 helpdesk, Ollama `qwen2.5:1.5b` locally with Groq `gpt-oss-20b` failover; sized small because the free tiers rate-limit at about ten requests a minute): every run completed; measured mean INR per workflow 0.0033 onboarding, 0.0016 exit, 0 leave, 0.0033 helpdesk; **projection INR 4.93 a month measured, INR 5.13 at list price**.

An earlier full-size run (`scripted-full-20261227`) left 43 journeys open and exposed three defects (a wait-step loop, escalation to an approver who had already signed, a harness clock bug); they were fixed and tested the same day and the run was repeated. Both results stay on record.

Fixed monthly costs (hosting, GPU, provider plans) are inputs in `config/benchmark.yaml` and stand at INR 0 because the demo runs on a laptop; the dashboard says so next to the figure.

Screenshot pending: `docs/screenshots/10-impact-dashboard.png`
<!-- ![Impact dashboard: measured cost per workflow, automation rates, projection at 1,795 members](docs/screenshots/10-impact-dashboard.png) -->

## Guardrails and how they are enforced

| Guardrail | Where it is enforced | Proven by |
|---|---|---|
| Every agent action, reads included, passes the policy decision point | `peopleos/kernel/pdp/pdp.py` | `tests/test_pdp.py` |
| Reserved decisions need a named human from the org chart, two distinct approvers where required, step-up re-authentication; never delegable to an agent; **no auto-approval, ever** | Layer 1: the PDP. Layer 2: `peopleos/kernel/principal.py` (an agent can never hold the reserved-execute scope). Layer 3: Postgres triggers and row-level security in `migrations/003_guards_and_rls.sql` | `tests/test_pdp.py`, `tests/test_db_guards.py`, `tests/test_tasks.py`, `tests/test_pack_concierge.py` |
| Aadhaar, PAN, bank details, phone, address, exact salary, health data and complaints never reach a model, not even the last 4 digits; names and ids are tokenised per run | `peopleos/kernel/pii/`, `peopleos/kernel/models/` (gateway), the `model_payload_log` the Model inputs page shows | `tests/test_egress.py`, `tests/test_pii_leak_guard.py` (CI gate) |
| Kill switch: writes fail closed when the platform or a target is paused, or when the controls table cannot be read (the policy decision point denies with HTTP 403; the engine's own check answers 423); lifting it resumes parked steps from where they stopped | `peopleos/kernel/controls.py` | `tests/test_pdp.py`, `tests/test_engine.py`, `tests/test_ui_phase6.py` |
| Field encryption AES-256-GCM with envelope keys; reveal only by entitled roles at the step that needs it, with a logged purpose | `peopleos/kernel/crypto/`, `peopleos/api/routers/people.py` | `tests/test_api_people.py` |
| DSAR export, erasure by anonymisation with a tombstone, retention jobs | `peopleos/kernel/privacy.py` | `tests/test_privacy.py` |
| Hash-chained, append-only audit | `peopleos/kernel/audit/` | `peopleos audit verify` |

The eleven security scenarios of the brief (prompt injection in a resume, an agent trying to approve, insider bulk reads, forged step-up, and so on) are listed by `uv run peopleos scenarios list` and run by `uv run peopleos scenarios run --all`. Details: [docs/SECURITY_AND_PRIVACY.md](docs/SECURITY_AND_PRIVACY.md), [docs/RISKS.md](docs/RISKS.md).

Screenshot pending: `docs/screenshots/04-approver-inbox.png`
<!-- ![The approver's inbox: a reserved decision waits for a named human with step-up](docs/screenshots/04-approver-inbox.png) -->

Screenshot pending: `docs/screenshots/05-red-team-blocked.png`
<!-- ![A manager tries to approve a reserved decision from chat and is sent to the secure page](docs/screenshots/05-red-team-blocked.png) -->

Screenshot pending: `docs/screenshots/07-kill-switch.png`
<!-- ![Controls page: the platform paused with a reason, writes fail closed](docs/screenshots/07-kill-switch.png) -->

Screenshot pending: `docs/screenshots/08-model-input-viewer.png`
<!-- ![Model inputs: exactly what a model saw, with the fields dropped and why](docs/screenshots/08-model-input-viewer.png) -->

Screenshot pending: `docs/screenshots/09-access-visibility.png`
<!-- ![Access and visibility: roles by data classes, lifecycle states and the reserved registry](docs/screenshots/09-access-visibility.png) -->

Screenshot pending: `docs/screenshots/06-policy-editor.png`
<!-- ![Policy editor: a draft checked against golden tests, waiting for two approvers](docs/screenshots/06-policy-editor.png) -->

## Extending

The kernel is frozen; everything a company changes is an extension point and a config file:

- **Pack** (a service line): `uv run peopleos new pack <name>` scaffolds workflows, skills, agents, API routes and tests from `packs/_template`; `uv run peopleos pack check <name>` validates it; `scripts/check_kernel_untouched.py` fails CI when a pack change touches `kernel/`. The hiring example was built this way in 12 recorded minutes. Guide: [docs/ADD_A_SERVICE_LINE.md](docs/ADD_A_SERVICE_LINE.md), recipes: [docs/RECIPES.md](docs/RECIPES.md).
- **Policy**: rules as data in `policies/` with sources, owners and golden tests; the editor and chatbot in the app. [docs/POLICY_AUTHORING.md](docs/POLICY_AUTHORING.md).
- **Reserved entry**: `governance/reserved_decisions.yaml` (chain of named roles, mode, step-up, evidence).
- **Connector**: `uv run peopleos connector generate <name> --openapi <file>`.
- **Channel**: `uv run peopleos new channel <name>`; Slack and Teams ship. [docs/CHANNELS.md](docs/CHANNELS.md).
- **Model or provider**: `config/models.yaml` and `config/hardware_profiles.yaml`; thin httpx adapters, no framework. [docs/MODELS.md](docs/MODELS.md).
- **Hierarchy and people**: `companies/tbo/org.yaml`, regenerated with `uv run peopleos company generate`.

Screenshot pending: `docs/screenshots/11-hiring-ranking.png`
<!-- ![Hiring board: blind ranking with criteria, weights and evidence; rejection is reserved](docs/screenshots/11-hiring-ranking.png) -->

## Repository layout

| Path | What it holds |
|---|---|
| `peopleos/kernel/` | The frozen kernel: PDP, engine, tasks, audit chain, crypto, PII masking, model gateway, controls, privacy jobs |
| `peopleos/api/` | FastAPI app and routers |
| `peopleos/cli/` | The `peopleos` command |
| `peopleos/channels/` | Web, Slack (Socket Mode) and Teams adapters |
| `peopleos/benchmark/` | The measurement harness |
| `peopleos/company/` | Synthetic tenant generator and seed |
| `packs/` | Service lines: onboarding, leave, helpdesk, exit, concierge, connectors, hiring_example, `_template` |
| `policies/` | Rules as data with golden tests |
| `governance/` | The reserved-decisions registry |
| `config/` | Governance matrix, models, hardware profiles, benchmark inputs, eval sets |
| `companies/tbo/` | The synthetic tenant: org chart, people, candidates, requisitions |
| `migrations/` | PostgreSQL schema, guards, row-level security |
| `mocks/` | Mock HRIS, IT, admin and finance systems |
| `web/` | React, Vite, TypeScript, Tailwind v4, Motion |
| `tests/` | Pytest suites, including the red-team and browser tests |
| `docs/` | Public documentation ([index](docs/INDEX.md)) |
| `scripts/` | CI kernel guard, licence inventory, database role init |
| `docker-compose.yml`, `Dockerfile` | Postgres with pgvector and the mocks by default; the `app` profile builds the API, worker and web images. Every port on 127.0.0.1 |

## Tests

```bash
uv run pytest -m "not ui and not model"       # needs Postgres; 267 passed from a clean clone on 2026-12-27
uv run pytest -m ui -q                         # browser tests; needs api, worker, mocks, web running
uv run peopleos scenarios run --all            # the eleven security scenarios
uv run peopleos docs check                     # every docs link and anchor resolves
```

CI (`.github/workflows/ci.yml`) runs lint, type check, the kernel guard, migrate and seed, the test suite, the dependency audit, the secret scan and the PII-in-logs guard; the web job builds the app.

## Licences

Apache-2.0 for this project ([LICENSE](LICENSE)). Every dependency, model, font, Docker image and hosted service is listed with its licence in [LICENSES.md](LICENSES.md). Nothing GPL or AGPL; the LGPL PostgreSQL driver is flagged with an assessment; free API tiers are marked demo-only.

## AI coding tools used

This repository was built with Claude Code (Anthropic, model Claude Fable 5.1) in VS Code, working from the hackathon brief and the baseline document, with the human owner directing scope, reviewing results and taking the screenshots. Every "it works" statement in the docs and reports comes from a command that was actually run.

## Honest limitations

- The measured runs are small (sizes are stated with every figure); the free hosted tiers and a 4 GB laptop set the pace. Fixed hosting costs are inputs at INR 0.
- The external systems (HRIS, IT, admin, finance) are mocks with fault injection; the connector layer is real, the systems are not.
- Slack and Teams adapters are tested on recorded payloads; a live workspace and an Azure bot registration need your tokens. Teams also needs a public HTTPS route, which this build does not open.
- The 8 GB and 16 GB hardware profiles are configured but were not run on this machine.
- Scripted benchmark calls inherit the local model's calibration curve, so scripted onboarding runs route every document verdict to HR review (the live run shows the model itself under the gate). The fix is listed in the private leftover list.
- DSAR export, erasure and retention have an API and a CLI, no web page yet; erasure is compliance-only rather than a two-approver reserved decision.
- Keycloak is present in `docker-compose.yml` for a future SSO step and is not wired; local accounts with JWT and step-up tokens are used.
- Document OCR is an optional local extra; no document image ever goes to a hosted model.
