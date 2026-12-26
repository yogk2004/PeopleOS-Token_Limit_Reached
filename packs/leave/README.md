# Leave pack

Rules in code, no model, one workflow (`leave.v1`).

| Decision by rule `leave.entitlement_check` | What happens | Human touch |
|---|---|---|
| `auto_approve_by_rule` (within balance, enough notice) | ledger entry posted, employee and manager told | none |
| `manager_review` (earned leave over three working days at under seven days' notice) | manager's one tap | manager (not back office) |
| `exception` (over entitlement) | reserved `leave.over_entitlement`, decided by the leave policy owner (HR head) with step-up; the excess is leave without pay | reserved |
| `sick_needs_certificate` (sick leave beyond two days) | approved on trust; certificate within seven days or HR follows up | employee |

Files: `workflows/leave.yaml`, `skills.yaml` + `skills.py`, `api.py` (`POST /api/leave/request`,
`GET /api/leave/balance`, `GET /api/leave/requests`, `POST /api/leave/{emp_id}/certificate`).
Rule: `policies/leave/entitlement_check.yaml`. Tests: `tests/test_pack_leave.py`.
