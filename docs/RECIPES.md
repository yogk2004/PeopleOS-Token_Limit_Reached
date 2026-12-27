[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Recipes: five small service lines

Each recipe is a pack you can build in an hour from `packs/_template` (see
[ADD_A_SERVICE_LINE.md](ADD_A_SERVICE_LINE.md)). The pattern is always the same: a rule in code
decides, a skill does the work through an idempotent connector, a named person appears only where
the rule says so, and anything outside policy is a reserved exception. The kernel is never edited.

Every recipe below lists the event, the rule, the human touches and the reserved action. Amounts
and thresholds are examples for the synthetic company; put the real policy clause in `source:`.

## 1. Laptop refresh

| | |
|---|---|
| Event | `laptop_refresh.requested` (chat: "my laptop is slow", or the asset age timer) |
| Facts skill | current asset from `asset` (model, allocated_at), band's asset bundle from the company config |
| Rule `laptop_refresh.eligibility` | `age_months >= 36` → `auto_approve_by_rule`; `24..36` with a ticket from IT → `manager_review`; a model above the band's bundle → `exception` (reserved `asset.nonstandard`, already in the registry) |
| Skills | `connector_ensure` on `it_assets` (`laptop`, key = emp_id + year) then `asset_assign`; `asset_return_all` for the old device on the timer |
| Human touches | manager one tap (24–36 months); IT owner fulfils the task (back office) |
| Reserved | `asset.nonstandard` → IT head with step-up |
| Model | none |

## 2. Work-from-home exception

| | |
|---|---|
| Event | `wfh.requested` with `days`, `from_date`, `reason` (masked before it is stored) |
| Facts skill | WFH days already taken this quarter from an `org_config`-backed ledger or a pack migration table `wfh_ledger` |
| Rule `wfh.policy` | within the band's quarterly allowance → `auto_approve_by_rule`; over → `exception` with flag `reserved_decision` (`wfh.over_limit` is already a reserved action) |
| Skills | `record_note` + `notify_send` to the employee and manager; calendar connector optional |
| Human touches | none within policy |
| Reserved | `wfh.over_limit` → policy owner (HR head) with step-up |
| Model | none. If the reason text must be summarised for the approver, add the template's T1 summariser: it sees masked text only |

## 3. Travel advance

| | |
|---|---|
| Event | `travel_advance.requested` with `amount_inr`, `trip_dates`, `purpose` |
| Facts skill | months in service, open advances not yet settled (from the payroll mock `GET /advances?emp_id=`) |
| Rule `travel_advance.eligibility` | the template's rule: under 6 months or above ₹10,000 → `manager_review`; above ₹50,000 or an unsettled advance → `exception` |
| Skills | `connector_call` on `payroll` (`POST /advances`, idempotent on `ctx.idem_key`); `notify_send` |
| Human touches | manager one tap; finance owner fulfils the payout task when the mock needs a human reference |
| Reserved | `travel_advance.exception` (matches `*.exception`) → finance controller via the policy-owner map |
| Model | none |

## 4. Referral bonus

| | |
|---|---|
| Event | `referral.hired` emitted by the hiring pack when a referred candidate reaches `hired` (add `referrer_emp_id` to the candidate record through a pack migration) |
| Facts skill | referrer's employment status, the hire's join date, the bonus table by level from the company config |
| Rule `referral.bonus` | pay at day 90 if both are active and the referrer is not in HR or the hiring chain; `0` otherwise. A `wait` step `until_event: hris.day90` or a `timeout: P90D` |
| Skills | `connector_call` on `payroll` (`POST /one-time-payments`), `notify_send` |
| Human touches | none within policy; the payroll mock refuses without an approval reference, so the payout step declares `action: comp.change`, which is reserved |
| Reserved | `comp.change` → HR head then finance controller (two humans, step-up); amounts are P3 and never reach a model |
| Model | none |

## 5. Data correction

| | |
|---|---|
| Event | `data_correction.requested` with `field`, `new_value` (chat: "my address changed") |
| Facts skill | which column, its class (P1/P2/P3 from `config/governance.yaml`), whether a document is required |
| Rule `data_correction.policy` | P1 fields (team, preferred name) → `auto_approve_by_rule`; P2 (address) → `manager_review` or HR ops review; P3 (bank account, PAN) → `exception` with a document and a reveal logged at the review step |
| Skills | `employment_update` / an encrypted `person` update through the envelope (`encrypt` helper), `record_note`, `notify_send`; the DSAR log records the change for the subject's own export |
| Human touches | HR ops review for P2/P3 with a step-up when a bank account changes |
| Reserved | `data_correction.exception` → HR head; a bank change needs the finance owner as second approver (`approver.chain: [hr_head, finance_controller]`) |
| Model | none. Documents are read by the local OCR path only; images never leave the machine |

## The checklist for every recipe

1. `uv run peopleos new pack <name>`; rename the workflow trigger and the rule.
2. Put the policy clause in the rule's `source:`; write the golden tests first.
3. Declare every write as a skill with its `action`; reserved actions are matched by the registry, not by the pack.
4. Call external systems through `connector_ensure`/`connector_call` with `ctx.idem_key`.
5. `uv run peopleos pack check <name>`, then `uv run pytest tests/test_pack_<name>.py`.
6. Add the pack to `config/governance.yaml#lifecycle` if it changes what happens in a lifecycle state, and link its README from the app's definition screens (`DocsLink`).
