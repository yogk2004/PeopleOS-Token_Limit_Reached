# Helpdesk pack

Policy questions from the web, Slack or Teams, answered from the company handbook.

1. **Screen in code.** Anything that reads like a complaint (POSH, whistleblower, grievance) is
   stored encrypted in the ICC-only vault and routed by id to the responsible officer. No model,
   no text in any run context or chat log.
2. **Semantic cache.** A close-enough earlier question (cosine over local bge-small embeddings,
   threshold 0.92) answers immediately with no model call.
3. **Retrieve.** Top-4 handbook passages from `doc_chunk` (pgvector, HNSW) built by
   `peopleos rag ingest` from `policies/handbook/*.md`.
4. **Answer with citations.** `policy_helper` (T1) answers from the passages only. Below the
   confidence threshold the draft goes to the HR business partner as a review task; nothing
   reaches the employee before a human looked.
5. **Reply and remember.** The answer goes out on the asker's channel; good or human-confirmed
   answers are cached for 30 days.

Files: `workflows/helpdesk.yaml`, `workflows/complaint.yaml`, `skills.yaml` + `skills.py`,
`screen.py`, `agents.yaml`, `api.py` (`POST /api/helpdesk/ask`, `GET /api/helpdesk/questions`).
Kernel pieces: `peopleos/kernel/rag.py`, `peopleos rag ingest|ask|status`.
Tests: `tests/test_pack_helpdesk.py`.
