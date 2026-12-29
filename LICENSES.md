# Licences

TBO PeopleOS itself is licensed under the **Apache License 2.0** (see [LICENSE](LICENSE); `pyproject.toml` declares the same).
This file lists what the project depends on and under which terms, so that everything can be used commercially.
Rule of the brief: every component must be commercially usable; free API tiers are marked **demo-only**; anything
GPL or AGPL would be flagged for a decision. **Nothing GPL or AGPL was found.** One LGPL library (the PostgreSQL
driver) is flagged below.

Regenerate the dependency tables with:

```bash
uv run python scripts/license_inventory.py
```

The script reads `pyproject.toml`, the installed wheels' metadata and `web/node_modules/*/package.json`, and marks
every licence that is not in the permissive set with "(check)". Last run: 2026-12-27.

## Pinning policy

- Python: `uv.lock` pins every package with SHA-256 hashes; `pyproject.toml` sets `exclude-newer = 2026-12-19`, so no
  release younger than about a week before the build is picked up without a deliberate change.
- Web: `web/package-lock.json` pins every npm package with integrity hashes; `npm ci` installs exactly that.
- Models: `config/models.yaml` names each model tag and the price table version used for costing.
- Docker: image tags are pinned in `docker-compose.yml` except `ollama/ollama:latest` (the Ollama server; models are pulled by name).

## Flagged for your decision

| Component | Licence | Why it is flagged | Assessment |
|---|---|---|---|
| psycopg 3.3.10, psycopg-binary 3.3.10, psycopg-pool 3.3.4 | LGPL-3.0-only | The brief asks to flag copyleft licences. LGPL is weak copyleft. | Used unmodified as a library, imported at runtime. The LGPL allows this in a commercial product as long as the library itself stays LGPL and can be replaced (it can: it is a normal pip dependency). It is the standard PostgreSQL driver for Python 3. If you prefer no LGPL at all, `asyncpg` (Apache-2.0) is the usual alternative and would need an adapter rewrite in `peopleos/kernel/db.py`. |
| hypothesis 6.177.1 (dev only) | MPL-2.0 | File-level copyleft. | Test-time only, never shipped. No obligation on our code. |
| lightningcss 1.33.0 (web, transitive via Tailwind v4) | MPL-2.0 | File-level copyleft. | Build-time CSS tool; its output is our CSS, not a derivative of the tool. No obligation on our code. |
| graceful-fs 4.2.12 (web, transitive) | BlueOak-1.0.0 | Unusual name. | Permissive licence, commercially usable. |
| py_rust_stemmers 0.1.8 (transitive via FastEmbed) | MIT (the wheel ships a `LICENSE` file; the metadata field is empty, which is why the script marks it) | Metadata gap only. | Fine. |

## Hosted services and free tiers (demo-only)

| Service | Used for | Terms | Status |
|---|---|---|---|
| GroqCloud free tier (`openai/gpt-oss-20b`, `openai/gpt-oss-120b`, `qwen/qwen3.8-27b`) | Hosted candidates in the router's pools for every tier: the cheapest capable choice for moderate and complex work on a 4 GB class machine, and the escalation target when the local model's answer misses the gate | Free tier, rate-limited (10 requests/min observed), US data centres, not for production | **demo-only**; synthetic data only; a paid plan is needed for real use |
| Google AI Studio free tier (`gemini-3.5-flash-lite`, `gemini-3.5-flash`; `gemini-3.1-pro-preview` disabled) | Hosted candidates in the router's pools for every tier | Unpaid tier may use prompts to improve Google products; no region guarantee | **demo-only**; synthetic data only |
| Slack (Socket Mode) | Chat channel | Slack API terms; app installed in your own workspace | Needs your workspace tokens in `.env` |
| Microsoft Teams (Bot Framework) | Chat channel | Microsoft Bot Framework and Azure terms | Needs an Azure bot registration; see `docs/CHANNELS.md` |
| GitHub | Repository hosting, in-app Docs links | GitHub terms | `GITHUB_URL` in `.env` |

No real personal data is ever sent to any of these: the demo tenant is synthetic (Faker-generated) and P3 fields never leave the machine.

## Models and weights

| Model | Where it runs | Licence | Notes |
|---|---|---|---|
| Qwen2.5 1.5B / 7B / 14B (`qwen2.5:1.5b`, `qwen2.5:7b`, `qwen2.5:14b`) | Local, Ollama (T1 per hardware profile) | Apache-2.0 (Qwen2.5 model licence for these sizes) | Pulled with `peopleos hardware pull`; weights stay on your machine |
| `openai/gpt-oss-20b`, `openai/gpt-oss-120b` | Groq free tier | Apache-2.0 weights; OpenAI gpt-oss usage policy | demo-only via Groq |
| `qwen/qwen3.8-27b` | Groq free tier | Apache-2.0 (Qwen series); check the model card when you enable it | demo-only via Groq |
| Gemini 3.5 Flash / Flash-Lite | Google AI Studio | Proprietary service, Google API terms | demo-only |
| `BAAI/bge-small-en-v1.5` (FastEmbed, ONNX, CPU) | Local | MIT | Embeddings for the handbook chatbot; 384 dimensions; nothing leaves the machine |
| RapidOCR models (optional `ocr` extra, `rapidocr-onnxruntime`) | Local | Apache-2.0 | Optional; document images are never sent to a hosted model |

## Docker images

| Image | Licence | Use |
|---|---|---|
| `pgvector/pgvector:pg16` | PostgreSQL Licence (PostgreSQL) and PostgreSQL-style licence (pgvector) | The database |
| `ollama/ollama:latest` | MIT (server); models have their own licences above | Local models |
| `quay.io/keycloak/keycloak:26.0` | Apache-2.0 | Present in `docker-compose.yml` for a future SSO step; the code does not use it |

## Fonts

| Font | Package | Licence |
|---|---|---|
| Fraunces (variable) | `@fontsource-variable/fraunces` 5.3.2 | SIL Open Font License 1.1 |
| JetBrains Mono (variable) | `@fontsource-variable/jetbrains-mono` 5.3.1 | SIL Open Font License 1.1 |
| Manrope (variable) | `@fontsource-variable/manrope` 5.3.2 | SIL Open Font License 1.1 |

## Python dependencies (runtime)

| Package | Version | Licence | Used for |
|---|---|---|---|
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause | AES-256-GCM field encryption |
| Faker | 40.83.0 | MIT | Synthetic company data |
| fastapi | 0.168.3 | MIT | HTTP API |
| fastembed | 0.10.0 | Apache-2.0 | Local embeddings (handbook chatbot) |
| httpx | 0.29.0 | BSD-3-Clause | Thin adapters for model providers, connectors, mocks |
| Markdown | 3.11.4 | BSD-3-Clause | Private PDF build (`peopleos docs build-private`) |
| opentelemetry-api / opentelemetry-sdk | 1.46.2 | Apache-2.0 | Tracing hooks |
| presidio-analyzer | 2.2.366 | MIT | PII detection before any model call |
| presidio-anonymizer | 2.2.362 | MIT | PII masking |
| psutil | 7.2.2 | BSD-3-Clause | Hardware profile detection (RAM) |
| psycopg (+ psycopg-binary, psycopg-pool) | 3.3.10 / 3.3.4 | **LGPL-3.0-only** (flagged above) | PostgreSQL driver and pool |
| pydantic | 2.14.4 | MIT | Schemas |
| pydantic-settings | 2.16.4 | MIT | `.env` settings |
| PyJWT | 2.15.1 | MIT | Login tokens, step-up tokens |
| python-dateutil | 4.0.0 | BSD-3-Clause | Calendar rules |
| python-multipart | 0.0.37 | Apache-2.0 | Form uploads |
| PyYAML | 6.0.5 | MIT | Config, policies, packs |
| rich | 15.0.0 | MIT | CLI tables |
| slack-bolt / slack-sdk | 1.31.2 / 3.53.0 | MIT | Slack Socket Mode adapter |
| typer | 0.29.5 | MIT | The `peopleos` CLI |
| uvicorn | 0.58.0 | BSD-3-Clause | ASGI server |

## Python dependencies (development and optional)

| Package | Version | Licence | Used for |
|---|---|---|---|
| detect-secrets | 1.5.0 | Apache-2.0 | Secret scan before every commit |
| hypothesis | 6.177.1 | MPL-2.0 (dev only) | Property tests |
| mypy | 2.5.0 | MIT | Type checking |
| pip-audit | 2.10.1 | Apache-2.0 | Dependency vulnerability audit |
| playwright | 1.66.1 | Apache-2.0 | Browser tests, screenshots, PDF build |
| pytest, pytest-cov | 9.2.0 / 7.1.0 | MIT | Tests |
| rapidocr-onnxruntime (optional `ocr` extra) | 1.4.4 | Apache-2.0 | Local OCR of document images |
| ruff | 0.17.8 | MIT | Lint and format |
| types-Markdown, types-python-dateutil, types-PyYAML | 2026-12 stubs | Apache-2.0 | Type stubs |

Transitive Python packages (about 100) are all MIT, BSD, Apache-2.0, PSF, ISC or MPL-2.0 except the LGPL psycopg family
listed above; the inventory script prints the full list.

## Web dependencies

| Package | Version | Licence | Kind |
|---|---|---|---|
| react, react-dom | 19.3.1 | MIT | runtime |
| react-router | 8.5.5 | MIT | runtime |
| motion | 15.0.3 | MIT | runtime |
| lucide-react | 1.94.0 | ISC | runtime |
| @fontsource-variable/fraunces, jetbrains-mono, manrope | 5.3.x | OFL-1.1 | runtime (fonts) |
| vite | 8.4.4 | MIT | dev |
| @vitejs/plugin-react | 6.3.1 | MIT | dev |
| tailwindcss, @tailwindcss/vite | 4.3.5 | MIT | dev |
| typescript | 6.0.3 | Apache-2.0 | dev |
| @types/node, @types/react, @types/react-dom | 26.6.12 / 19.3.4 / 19.3.0 | MIT | dev |

All 59 installed npm packages: MIT 47, ISC 2, Apache-2.0 2, BSD-3-Clause 1, 0BSD 1, MPL-2.0 2 (lightningcss, build-time), BlueOak-1.0.0 1 (graceful-fs), OFL-1.1 3 (fonts).

## Data

The tenant "TBO (synthetic demo tenant)" in `companies/tbo/` is generated by `peopleos company generate` with Faker.
Every name, Aadhaar, PAN, bank account, phone and address is fake. No real personal data is used or committed anywhere.
