# Hiring pack (example service line)

Blind screening on the requisition's own criteria, in code. Built from `packs/_template` without a
kernel change; the kernel only supplies the fair-hiring primitives (`peopleos.kernel.fairness`),
the untrusted-text detector (`peopleos.kernel.pii.untrusted`) and the governed engine.

| Step | What happens | Who or what decides |
|---|---|---|
| `candidate.applied` | `hiring.intake` loads the application, strips protected attributes (name, photo, gender, age, address and their proxies) from the features, and screens the resume text for instructions | code |
| quarantine | a resume that tries to instruct the system opens a **security** task for the recruiter and writes a `prompt_injection` security event; nothing on the application changes and no model is called | the recruiter |
| extract | only when the ATS sent no structured features: a T1 model reads the **masked** resume (identity lines removed, name tokenised, identifiers masked) and proposes features; unsure answers go to the recruiter | model, then a person when unsure |
| rank | `hiring.rank` scores each criterion (range, overlap, ordinal, lower-better, boolean), cites an evidence span from the masked resume, validates the explanation against the kernel schema, applies the `hiring.shortlist` rule and stores rank, criteria, weights and evidence on the application | code + an editable rule |
| review | a **review** task for the recruiter with the explanation as evidence; the recruiter may override a rank through the API with a mandatory reason (audit event `hiring.ranking.override`) | the recruiter |
| `candidate.reject_requested` | `hiring.reject` is a **reserved** action (`hiring.final`): the hiring manager, then the Head of HR, each re-authenticate before the stage changes; the ranking explanation is the required evidence | two named humans |
| adverse impact | the four-fifths test per voluntary demographic dimension, counted in code from `org_config.candidate_diversity`; the ranking never reads it and no model ever receives it | code, read by compliance and HR |

Files: `workflows/rank.yaml`, `workflows/reject.yaml`, `skills.yaml` + `skills.py`, `agents.yaml`
(`resume_extractor` on the seeded `agent:ranker` account), `policies/hiring/shortlist.yaml`
(editable in the Policy editor, with golden tests), `api.py`.

API (all under `/api`): `GET /hiring/requisitions`, `GET /hiring/requisitions/{req}/candidates`,
`POST /hiring/requisitions/{req}/applications/import`, `GET /hiring/candidates/{id}`,
`POST /hiring/candidates/{id}/override {rank, reason}`, `POST /hiring/candidates/{id}/reject {reason}`,
`GET /hiring/requisitions/{req}/adverse-impact`.

Tests: `tests/test_pack_hiring.py` (scenario 1 prompt injection, blind ranking with reasons,
logged override, reserved rejection with step-up, adverse impact never a model input, masked
extractor payload, no kernel reference to the pack). Guide: `docs/ADD_A_SERVICE_LINE.md`.
