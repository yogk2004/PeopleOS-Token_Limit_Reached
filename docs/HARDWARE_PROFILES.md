[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Hardware profiles and what this machine can run

A profile is a design budget: which local model it was planned around, how much memory the whole
stack should need, how many model calls may run at once, and which optional components (Presidio
NER, OCR) are on. The active profile is `HARDWARE_PROFILE` in `.env`;
`config/hardware_profiles.yaml` defines them. What the machine can *actually* run is measured,
not assumed: `peopleos hardware check` reads RAM, GPU, CPU and disk, classifies every local model
in the catalogue as installed, downloadable or cannot run, and times the installed ones; the
router and the Models page work from that measurement.

| Profile | Planned local model | Quant | Expected RAM (whole stack) | Expected VRAM | Concurrency | Presidio | OCR |
|---------|---------------------|-------|----------------------------|---------------|-------------|----------|-----|
| `ram_4gb` (default) | `qwen2.5:1.5b` (1 GB download, needs about 1.3 GB) | Q4_K_M | 2.3 GB (model 1.3, api 0.25, worker 0.25, postgres 0.2, web dev 0.3) | 1.2 GB | 1 | off (deterministic recognisers always run) | plain text, lazy |
| `ram_8gb` | `qwen2.5:7b` (4.7 GB download, needs about 4.8 GB) | Q4_K_M | 6.2 GB (model 4.8) | 4.5 GB | 2 | on, `en_core_web_sm` | rapidocr, lazy |
| `ram_16gb` | `qwen2.5:14b` (9 GB download, needs about 9.5 GB) | Q4_K_M | 11.0 GB (model 9.5) | 9.0 GB | 4 | on | rapidocr |

The profile no longer pins the tier-1 model: the router picks the cheapest capable model from
everything that is installed and fits, so a machine on `ram_4gb` with the 7B model downloaded and
enabled uses it where its capability earns it (see [Cost-aware routing](MODELS.md#cost-aware-routing)).
The 7B and 14B models are `enabled: false` in the catalogue: enable them on the Models page (or in
`config/models.local.yaml`) once `hardware check` says they fit, then `peopleos models apply`
downloads them.

## Commands

```
peopleos hardware show                  # the profiles, expected and measured footprint, which is active
peopleos hardware check [-p NAME]       # RAM, GPU, CPU, disk, Ollama, installed models, every local model's fit;
                                        # times each installed runnable model once (--no-measure skips that);
                                        # recorded in hardware_measurement
peopleos hardware check --write         # also copy measured RAM/VRAM into the YAML (comments preserved)
peopleos hardware plan [--ram-gb N --vram-gb N] [--json]
                                        # what fits here, who the router would pick now per task class with the
                                        # cost of 1,000 calls, and what `models apply` would do; injected figures
                                        # say so and assume Ollama is up (a what-if is about fit, not about Ollama)
peopleos hardware set ram_8gb           # writes HARDWARE_PROFILE in .env; restart api and worker
peopleos hardware pull [-p NAME]        # downloads the profile's missing local models via Ollama; always asks first
```

`check` exits 1 when a local model of the profile is missing or Ollama is unreachable. A missing
model is never hidden behind a mock: the router leaves it out of the pool with the reason, hosted
models (demo mode only) answer instead, and every such call is visible in
`peopleos models payloads` with its hosting region.

## How a model is classified

`peopleos/kernel/hardware.py` applies one rule of thumb to every local model, with the figures
in words next to the verdict:

- **Reserve for the OS and the stack:** the smaller of 3.5 GB and 0.35 × RAM + 0.5 GB.
- **Usable room:** VRAM + (RAM total − reserve). A model whose `ram_gb_needed` is more than
  85 % of the room **cannot run** here. One that takes more than 70 % of the room, or does not
  fit in what is free right now (VRAM + free RAM − 0.5 GB), is marked **borderline**.
- **Installed** means Ollama lists it; **downloadable** means it fits and its download plus 1 GB
  fits the free disk on the drive that holds Ollama's weights.
- **Speed** is measured when the model is installed and runnable (one fixed 48-token counting
  prompt: seconds to the first token including the load, tokens per second, peak RAM), else a
  bandwidth-bound estimate: the share of the weights that fits in VRAM streams at 128 GB/s, the
  rest at 20 GB/s. The label `measured` or `estimated` is stored with the number.
- **Licence:** only vetted licences (Apache-2.0, MIT, BSD-2-Clause, BSD-3-Clause) are downloaded
  automatically by `models apply`; anything else is flagged for a person.

What the rule says for injected machines (`MachineSpecs.injected`, the same code path the tests
use; `qwen2.5:1.5b` installed), computed on 2026-12-29:

| Machine | Reserve / usable room | qwen2.5:1.5b (1.3 GB) | qwen2.5:7b (4.8 GB) | qwen2.5:14b (9.5 GB) |
|---------|-----------------------|-----------------------|---------------------|----------------------|
| 4 GB RAM, no GPU | 1.9 / 2.1 GB | installed, 15 tokens/s estimated | cannot run | cannot run |
| 8 GB RAM, no GPU | 3.3 / 4.7 GB | installed, 15 tokens/s | cannot run ("4.7 GB usable after 3.3 GB for the OS and the stack") | cannot run |
| 8 GB RAM, 4 GB VRAM | 3.3 / 8.7 GB | installed, 98 tokens/s estimated | downloadable, 14 tokens/s | cannot run |
| 16 GB RAM, no GPU | 3.5 / 12.5 GB | installed | downloadable, 4 tokens/s | downloadable, borderline ("9.5 of 12.5 GB usable"), 2 tokens/s |
| 16 GB RAM, 8 GB VRAM | 3.5 / 20.5 GB | installed | downloadable, 27 tokens/s | downloadable, 7 tokens/s |

The estimate for the 1.5B model on the 8 GB + 4 GB VRAM line is 98 tokens/s; the measurement on
that very machine (below) is 79 idle and 53 under load, which is why a measured figure replaces
the estimate once a check has timed the model. The newest stored check decides: `hardware plan`,
the Models page and the router's pool all read that row, so a `hardware check --no-measure` puts
the estimate back until the next timed check or a Re-check on the Models page.

## Measured on the reference laptop (2026-12-29)

`peopleos hardware check` and `peopleos hardware plan` on the development laptop, Ollama 0.40.26,
with the IDE, Docker Desktop, the four servers and a browser open:

| Fact | Value |
|------|-------|
| Host | Windows 11, Intel Core i5-10200H, 8 threads (the check prints the raw family string "Intel64 Family 6 Model 165"), 8.42 GB RAM, 0.3 to 0.8 GB free while the stack runs |
| GPU | NVIDIA GeForce GTX 1650, 4 GB VRAM |
| Disk | 79.3 GB free of 486.7 GB on the drive that holds Ollama's weights |
| Reserve / usable room | 3.45 GB / 8.97 GB |
| `qwen2.5:1.5b` | installed (1 GB download, needs about 1.3 GB): **79 tokens/s measured** on the idle machine, first token 5.43 s including the cold load, peak RAM 0.5 GB; re-checked from the Models page with the stack, a browser and the test run in progress: **53 tokens/s**, first token 0.2 s with the weights already in VRAM (the figure the screenshots show) |
| `qwen2.5:7b` | downloadable, **borderline**: 4.7 GB download, needs about 4.8 GB, "tight right now: 4.27 GB free across VRAM and RAM"; 14 tokens/s estimated; not downloaded or measured here |
| `qwen2.5:14b` | **cannot run**: needs about 9.5 GB, "this machine offers 4 GB VRAM and 8.42 GB RAM (8.97 GB usable after 3.45 GB for the OS and the stack)" |
| Who would answer now (balanced) | simple → `qwen2.5-1.5b-local` (₹0.80 per 1,000 calls after the idle check, ₹2.06 after the re-check under load); explain, moderate, complex → `gpt-oss-20b-groq` (₹21.60 per 1,000 calls) |
| Eval accuracy of the local model | intent 22/40 = 55 %, document features 10/24 = 41.7 % (capability 0.48, measured) |

Earlier measurements on the same laptop (2026-12-27) stand: the first JSON call after an idle
period took 83 s (18 s model load, 47 s prompt evaluation of 48 tokens), a warm call 0.78 s, the
FastEmbed first load 23 s including the model download. The cold-start number is why the
gateway's Ollama timeout is 240 s and `keep_alive` is 15 minutes.

## Memory budget on a 4 GB class machine

The 4 GB profile was designed so that the model (1.3 GB resident), the API and worker (0.25 GB
each), Postgres (0.2 GB) and the Vite dev server (0.3 GB) fit in about 2.3 GB, leaving room for
the OS and a browser. Practical rules:

- run `peopleos up --low-memory` (database only; mocks run in-process for tests);
- keep `concurrency_limit: 1` so only one generation holds the model at a time;
- the embedding model (`BAAI/bge-small-en-v1.5`, ONNX on CPU) loads lazily and needs about
  0.3 GB; it is only loaded when the helpdesk RAG is used;
- Presidio and spaCy stay off (they add about 0.6 GB); the deterministic Indian recognisers run
  regardless and are what the egress filter relies on.

## Switching profiles or adding a local model

1. `peopleos hardware check -p ram_8gb` (or `peopleos hardware plan --ram-gb 16 --vram-gb 8` for
   a what-if) to see whether the machine fits and what the router would pick.
2. Enable the model on the Models page, or put `models: { qwen2.5-7b-local: { enabled: true } }`
   in `config/models.local.yaml`; `peopleos models plan` shows the download with its size.
3. `peopleos models apply` downloads it (asks first, checks the free disk, vetted licences only)
   and reloads the pool without a restart. `peopleos hardware pull -p ram_8gb` does the download
   alone.
4. `peopleos hardware set ram_8gb` if the profile's other settings (concurrency, Presidio, OCR)
   should change too, then restart `peopleos run api` and `peopleos run worker`.
5. `peopleos hardware check` once more so the new model's speed is measured, then
   `peopleos models eval --model qwen2.5-7b-local` so its capability is measured rather than
   assumed; the router prefers the `eval_run` rows over the profile's `eval_accuracy`.
