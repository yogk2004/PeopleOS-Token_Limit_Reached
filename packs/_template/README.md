# __Title__ pack

What this service line does, in one paragraph. Who asks, what the rule decides, where a person
must look, and which decisions are reserved.

| Decision by rule `__PACK__.eligibility` | What happens | Human touch |
|---|---|---|
| `auto_approve_by_rule` | fulfilled by the skill, requester told | none |
| `manager_review` | the manager's one tap | manager |
| `exception` | reserved `__PACK__.exception`, decided by the policy owner | reserved |

Files: `workflows/request.yaml`, `skills.yaml` + `skills.py`, `policies/__PACK__/eligibility.yaml`,
`agents.yaml` (optional), `api.py` (`POST /api/__PACK__/request`, `GET /api/__PACK__/requests`).
Tests: `tests/test_pack___PACK__.py`. Guide: `docs/ADD_A_SERVICE_LINE.md`.
