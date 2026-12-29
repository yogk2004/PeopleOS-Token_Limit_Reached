# Exit pack: resignation to settlement

Two workflows. `exit.v1` runs from the resignation to the settlement watch; `exit.interview.v1`
starts from the acceptance event and runs on its own clock so a slow interview never blocks pay.

## The journey (`exit.v1`)

| # | Step | Who or what | Governance |
|---|------|-------------|------------|
| 1 | Resignation received (web, Slack or Teams, or HR on behalf) | employee | PDP `event.emit`: own record, HR scope or the manager |
| 2 | Notice days, earliest and requested last working day, balances, tenure | rule `exit.notice_period` inside a system skill | salary is read in code and never returned |
| 3 | Approver summary | `exit_summariser` (T1), fallback rule `exit.summary_template` | drafts only, tokens only |
| 4 | **Accept the resignation** | reporting manager, then HR business partner | reserved `resignation.accept`, step-up, two distinct humans |
| 5 | **Agree an earlier release** (only when asked) | the same chain | reserved `exit.release_date.agree` |
| 6 | T-minus timeline from the two-working-day settlement deadline; everyone told | rule `exit.fnf_timeline` | `needs_legal_confirmation` (Code on Wages s.17) |
| 7 | IT offboarding ticket | connector `it_directory` | retries, then the IT owner |
| 8 | Handover confirmed | reporting manager, one tap | plain approval; a rejection becomes an HR exception |
| 9 | Advances and recoveries | connector `payroll` | read only |
| 10 | Full and final draft | system skill: gratuity, earned-leave encashment, notice recovery, PF guidance | amounts go to payroll only; the run keeps component names |
| 11 | T-3 working days: chase pending clearances | timer, notifications | no human task unless something is stuck |
| 12 | T-1: final leave balance | system skill | a changed balance is a finance exception, never a silent rewrite |
| 13 | **Release the settlement** | finance controller, then HR head | reserved `fnf.release`; payroll refuses without the approval reference |
| 14 | Last working day: accounts and card deactivated, assets returned, record `exited` | connectors + system | |
| 15 | Paid within two working days? | system skill | alert and notification to finance when late |

Rejections: a rejected acceptance ends the run with employment unchanged; a rejected release opens
a finance exception. Every reserved step leaves a `reserved_action` row bound to the approval.

Who sees what: the resignation lands in the manager's Inbox as a reserved task with step-up and
the chain "Step 1 of 2", then in the HR business partner's; the leaver's own Inbox shows the
request as "Waiting on Meera Rao (manager)" and the chat confirmation names the same people
("Submitted to Meera Rao, your manager, to accept first; then <name> (HR business partner)").
Outcome notifications carry the run id, so the Inbox folds them into the request.

## Files

- `workflows/exit.yaml`, `workflows/interview.yaml`
- `skills.yaml` + `skills.py` (all system-run; connectors from the shared `packs/connectors` pack)
- `agents.yaml`: `exit_summariser` (concierge account) and `exit_insights` (insights account)
- `api.py`: `POST /api/exit/resign`, `POST /api/exit/{emp_id}/interview`, `GET /api/exit/journeys`
- Rules: `policies/exit/*` (notice period, timeline, summary template, interview fallback),
  `policies/statutory/gratuity.yaml`, `policies/statutory/pf.yaml`, `policies/leave/el_encashment.yaml`

## Try it

```bash
peopleos run api                      # then, as an employee:
curl -s -X POST 127.0.0.1:8000/api/exit/resign -H "Authorization: Bearer $TOKEN" \
     -H "content-type: application/json" \
     -d '{"requested_last_working_day": "2027-02-05", "reason_category": "better_offer"}'
```

The tests in `tests/test_pack_exit.py` drive the whole journey with a controllable clock.
