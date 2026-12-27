[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Hardware profiles

A profile says which local model fills tier T1, how much memory the stack should need, how many
model calls may run at once, and which optional components (Presidio NER, OCR) are on. The active
profile is `HARDWARE_PROFILE` in `.env`; `config/hardware_profiles.yaml` defines them.

| Profile | Local T1 | Quant | Expected RAM (whole stack) | Expected VRAM | Concurrency | Presidio | OCR |
|---------|----------|-------|----------------------------|---------------|-------------|----------|-----|
| `ram_4gb` (default) | `qwen2.5:1.5b` (~1.0 GB download) | Q4_K_M | 2.3 GB (model 1.3, api 0.25, worker 0.25, postgres 0.2, web dev 0.3) | 1.2 GB | 1 | off (deterministic recognisers always run) | plain text, lazy |
| `ram_8gb` | `qwen2.5:7b` (~4.7 GB) | Q4_K_M | 6.2 GB (model 4.8) | 4.5 GB | 2 | on, `en_core_web_sm` | rapidocr, lazy |
| `ram_16gb` | `qwen2.5:14b` (~9.0 GB) | Q4_K_M | 11.0 GB (model 9.5) | 9.0 GB | 4 | on | rapidocr |

Hosted tiers T2 and T3 are the same on every profile; a bigger local model only means fewer T1
misses and therefore fewer hosted calls. The expected numbers are design budgets; the measured
ones come from this machine.

## Commands

```
peopleos hardware show              # the table above plus measured values and eval accuracy
peopleos hardware check [-p NAME]   # RAM, GPU, Ollama, installed models, memory verdict; recorded in hardware_measurement
peopleos hardware check --write     # also copy measured RAM/VRAM into the YAML (comments preserved)
peopleos hardware set ram_8gb       # writes HARDWARE_PROFILE in .env; restart api and worker
peopleos hardware pull [-p NAME]    # downloads the missing local models via Ollama; always asks first
```

`check` exits 1 when a local model of the profile is missing or Ollama is unreachable. A missing
model is never hidden behind a mock: T1 fails over to the hosted models (demo mode only) and every
such call is visible in `peopleos models payloads` with its hosting region.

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

## Measured on the reference laptop (2026-12-27)

| Fact | Value |
|------|-------|
| Host | Windows 11, 8 CPUs, 8.42 GB RAM (0.84 GB free with the IDE, Docker Desktop and a browser open) |
| GPU | NVIDIA GeForce GTX 1650, 4 GB VRAM |
| Ollama | 0.40.26 at 127.0.0.1:11434; installed: `qwen2.5:1.5b` Q4_K_M (0.99 GB) |
| Cold start | 83 s for the first JSON call (18 s model load, 47 s prompt evaluation of 48 tokens) |
| Warm call | 0.78 s (46 in / 21 out tokens; prompt 394 ms, generation 359 ms) |
| FastEmbed first load | 23 s including the model download; 384 dimensions |
| Verdict | `tight-memory`: the model's 1.3 GB exceeded the 0.84 GB free at the time; it still ran from GPU memory |

The cold-start number matters for the benchmark: the first call after an idle period on this
class of machine is slow, so the gateway's Ollama timeout is 240 s and `keep_alive` is 15 minutes.

## Switching profiles

1. `peopleos hardware check -p ram_8gb` to see whether the machine fits (RAM, VRAM, free memory).
2. `peopleos hardware pull -p ram_8gb` to download `qwen2.5:7b` (asks before downloading 4.7 GB).
3. `peopleos hardware set ram_8gb`, then restart `peopleos run api` and `peopleos run worker`.
4. `peopleos models test ram_8gb` to confirm the local model answers, then
   `peopleos models eval --write` to record its measured accuracy in the profile.
