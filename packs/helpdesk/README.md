# Helpdesk pack

Policy questions from the web, Slack or Teams, answered from the company handbook.

1. **Screen in code.** Anything that reads like a complaint (POSH, whistleblower, grievance) is
   stored encrypted in the ICC-only vault and routed by id to the responsible officer. No model,
   no text in any run context or chat log. The Inbox and chat describe such a run as waiting on
   "the responsible officer (confidential route; the handler is not named)".
2. **Semantic cache.** A close-enough earlier question (cosine over local bge-small embeddings,
   threshold 0.92) answers immediately with no model call.
3. **Retrieve.** Top-4 handbook passages from `doc_chunk` (pgvector, HNSW) built by
   `peopleos rag ingest` from `policies/handbook/*.md`.
4. **Answer with citations.** `policy_helper` (T1 work; the router picks the cheapest capable
   model) answers from the passages only. Below the confidence gate the draft goes to the HR
   business partner as a review task in their Inbox; nothing reaches the employee before a human
   looked.
5. **Reply and remember.** The answer is filed under the asker's chat conversation on their
   channel (an answer that arrives after they left opens a conversation titled "HR helpdesk
   answer", which the next visit resumes); good or human-confirmed answers are cached for 30 days.

Files: `workflows/helpdesk.yaml`, `workflows/complaint.yaml`, `skills.yaml` + `skills.py`
(`conversation_for` files replies under a conversation), `screen.py`, `agents.yaml`, `api.py`
(`POST /api/helpdesk/ask`, `GET /api/helpdesk/questions`).
Kernel pieces: `peopleos/kernel/rag.py`, `peopleos rag ingest|ask|status`.
Tests: `tests/test_pack_helpdesk.py`.
