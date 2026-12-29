# Onboarding pack

Offer accepted to day 30. One workflow, `onboarding.v1`, triggered by `hris.offer.accepted`.
Fifteen journey steps, numbered in the step titles; some journey steps are two engine steps.

| # | Journey step | Engine steps | Human touch |
|---|--------------|--------------|-------------|
| 1 | Offer-accepted event | `ingest` (set) | no |
| 2 | Draft record; joining date vs notice | `facts` (skill), `joining_date` (rule), `joining_exception` (task, only when infeasible) | exception only |
| 3 | Request documents, consent, wait | `request_docs` (skill), `await_docs` (wait) | candidate (counted separately) |
| 4 | Verify documents | `doc_features` (skill, code), `verify_docs` (agent T1, gate 0.85) | no; low confidence opens an HR review |
| 5 | Document issue | `doc_exception` (task, only when the verdict is not accept) | exception only |
| 6 | Role to asset bundle | `asset_bundle` (rule) | no |
| 7-10 | Laptop, account, card and seat, payroll + PF | `provision` (parallel, four branches) | no |
| 11 | Non-standard asset | `asset_exception` (reserved policy exception, Head of IT) | exception only |
| 12 | Join-ready check, chase laggards | `ready_check` (skill), `ready_wait` (wait, only when not ready) | no |
| 13 | Buddy and day-1 plan | `day1_plan` (skill), `buddy_confirm` (manager one-tap) | manager confirm (counted separately) |
| 14 | Welcome pack and e-acknowledgements | `welcome_note` (agent T1, rule fallback), `welcome_send` (skill), `await_ack` (wait) | candidate |
| 15 | Day-30 check-in | `day30_wait`, `checkin_ask`, `checkin_wait`, `checkin_summary` (agent T1), `checkin_record` | employee reply |

Model steps: three (document verification, welcome note, check-in summary); the router picks the
cheapest capable model for each. Everything else is a rule, a skill or a timer. Identifiers never
reach a model: the API extracts document *features* in code (name match, identifier format,
last-4 match) and only the features travel. Every human step is an Inbox item for the person it
names (the HR business partner for a document review, the manager for the day-1 plan); the
journey row and the run page show "Waiting on <name (role)>".

## Files

- `workflows/onboarding.yaml`: the workflow.
- `skills.yaml` + `skills.py`: pack skills (connector calls run as `agent:provisioner`; record keeping as the system).
- `agents.yaml`: three narrow agents with prompts and output schemas.
- Connectors (IT assets, IT directory, Admin facilities, Payroll) come from the shared `packs/connectors` pack.
- `api.py`: `/api/onboarding/*` routes (start a journey, submit documents, acknowledge policies, day-30 reply).
- Rules live in `policies/onboarding/` (joining date, asset bundle, welcome template, check-in fallback) and `policies/statutory/pf.yaml`.

## Try it

```
peopleos run api            # terminal 1
peopleos run worker         # terminal 2
peopleos run web            # terminal 3, then Onboarding in the sidebar, "Start journey" for the pre-boarding joiner;
                            # the reviewer and the manager find their steps in the Inbox
```
