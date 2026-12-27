[Docs index](INDEX.md) · [User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Writing policy rules

PeopleOS decides leave, notice periods, full-and-final (F&F) timelines, gratuity, provident
fund and probation with **rules in code, not with a model**. A rule is a small YAML file under
`policies/<domain>/`. It names its inputs, computes named steps in a safe expression language,
publishes some of those names as outputs, raises flags when a condition holds, and carries its
own golden tests. The model never sees a rule's inputs; it only ever drafts text around the
numbers a rule produced.

This guide is also what the help chatbot in the Policy Editor is grounded on. The chatbot
explains and drafts; it never activates anything.

## How a rule runs

1. The engine coerces the inputs to their declared types.
2. It evaluates the `steps` in order. Each step defines one name from inputs, earlier steps,
   literals and the whitelisted functions below.
3. The `outputs` are the names the caller receives. Everything else is working state.
4. Each `flag` whose `when` expression is true is attached to the result with its text.
5. The evaluation (inputs, outputs, trace, version) is written to `rule_evaluation`, so every
   decision can be replayed and explained later, and so a draft can be shadow-evaluated.

Workflows call a rule by id, for example `exit.fnf_timeline`, and get its outputs; the audit
event of the step records the rule version that decided.

## Document schema

```yaml
rule: exit.fnf_timeline          # lower-case domain.name; must match the file it replaces
version: "1.1.0"                 # quoted semver, strictly above the running version
owner: finance_controller        # the role accountable for the rule
source: "Code on Wages, 2019 s.17(2) ..."   # the legal or policy citation (optional but expected)
needs_legal_confirmation: true   # true until counsel has confirmed the reading
description: One or two sentences on what the rule decides.
inputs:
  last_working_day: date         # date | number | integer | boolean | string; add ? for optional
steps:
  - set: settlement_due = add_working_days(last_working_day, 2)
  - set: fnf_draft_due = add_working_days(last_working_day, -5)
outputs: [settlement_due, fnf_draft_due]
flags:
  - when: settlement_due != add_days(last_working_day, 2)
    kind: info                   # needs_legal_confirmation | info | warning
    text: "Weekend or holiday moved the statutory settlement date."
tests:
  - name: friday LWD settles on tuesday
    inputs: { last_working_day: 2026-03-06 }
    expect: { settlement_due: "2026-03-10" }
```

Required keys: `rule`, `version`, `owner`, `inputs`, `steps`, `outputs`, `tests`. Optional:
`source`, `needs_legal_confirmation`, `description`, `citation`, `flags`. Any other key is
refused by the schema check, with the line that caused it.

### Types

| type | meaning |
|---|---|
| `date` | an ISO date such as `2026-03-31`; test inputs may write it unquoted |
| `number` | a decimal amount or count |
| `integer` | a whole number |
| `boolean` | `true` or `false` |
| `string` | text, compared with `==` and `in` |

Add `?` after a type (`reason: string?`) to make an input optional; it is then `None` when absent.

## Keywords

Expressions are Python-like but deliberately small. Nothing parses that is not on this page.

### Operators

| group | operators |
|---|---|
| arithmetic | `+ - * / // %` and `**` with a bounded exponent |
| comparison | `== != < <= > >=` |
| logic | `and or not` |
| choice | `value_if_true if condition else value_if_false` |
| membership | `in`, `not in` on lists and text |
| literals | numbers, quoted text, `True`, `False`, `None`, lists `[a, b]`, mappings `{k: v}` |

### Functions

| function | what it does | example |
|---|---|---|
| `min(a, b, ...)` | the smallest of the values | `min(raw_amount, 2000000)` |
| `max(a, b, ...)` | the largest of the values | `max(years_for_amount, 1)` |
| `abs(x)` | the value without its sign | `abs(balance)` |
| `floor(x)` | round down to a whole number | `floor(service_days / 365.25)` |
| `ceil(x)` | round up to a whole number | `ceil(hours / 8)` |
| `int(x)` | a whole number, dropping the fraction | `int(notice_days)` |
| `float(x)` | a decimal number | `float(monthly_gross)` |
| `str(x)` | text | `str(code)` |
| `len(x)` | the length of a text or list | `len(documents)` |
| `round_inr(amount)` | round to the nearest rupee, half up. Only amounts are rounded, never eligibility | `round_inr(capped_amount)` |
| `round_to(x, places)` | round half up to the given decimal places | `round_to(rate, 2)` |
| `days_between(a, b)` | calendar days from a to b | `days_between(join_date, last_working_day)` |
| `months_between(a, b)` | whole months from a to b | `months_between(join_date, today)` |
| `years_between(a, b)` | years from a to b as a decimal, on 365.25-day years | `years_between(join_date, last_working_day)` |
| `add_days(d, n)` | the date n calendar days after d; a negative n goes back | `add_days(resignation_date, notice_days)` |
| `date(text)` | a date from ISO text | `date("2026-03-31")` |
| `is_working_day(d)` | true when d is a working day in the company calendar | `is_working_day(last_working_day)` |
| `next_working_day(d)` | d itself when it is a working day, else the next one | `next_working_day(join_date)` |
| `add_working_days(d, n)` | n working days after d, skipping weekends and the holiday list | `add_working_days(last_working_day, 2)` |
| `working_days_between(a, b)` | working days from a to b | `working_days_between(from_date, to_date)` |

The working-day functions read the company calendar in `companies/<company>/org.yaml`
(working week and holiday list), so a rule never hard-codes a holiday.

### What is refused

Imports, attribute access on objects, calls to anything not in the table above, comprehensions,
`lambda`, assignment inside an expression, byte literals and huge powers. The schema check also
refuses a step that uses a name no input or earlier step defined, an output that was never
defined, a flag kind outside the three, and a document without a golden test.

## Golden tests

Every rule carries the examples that prove it. A test names what it proves, gives inputs, and
expects outputs and flags:

```yaml
tests:
  - name: one day short of five years is not eligible
    inputs: { join_date: 2021-04-01, last_working_day: 2026-03-30, last_drawn_basic_da_monthly_inr: 60000, employment_type: permanent }
    expect: { eligible: false, amount_inr: 0 }
    expect_flags: [needs_legal_confirmation]
  - name: exactly five years, no flags
    inputs: { ... }
    expect: { eligible: true, amount_inr: 173077 }
    expect_no_flags: true
```

Numbers compare to six decimals, dates compare as ISO text, booleans as booleans. Run them with
`peopleos policies test [rule]`; CI runs them all. A version whose tests do not all pass can be
saved as a proposal but cannot be approved.

Write a test for every boundary the law or the policy names: the day before and the day of
eligibility, a holiday that moves a deadline, the ceiling, the rounding half-way case, the
optional input left out.

## Shadow evaluation

When you check or propose a draft, the editor replays the latest recorded decisions of that rule
(`rule_evaluation`, up to 200) through the draft and reports how many came out the same, how many
changed, and how many errored, with samples of the changes. Nothing is re-decided: the report
tells you what the new version would have done. A change you did not intend shows up here before
anyone approves.

## From draft to active

A rule version moves through fixed states, and the database alone cannot move it:

| step | who | what is checked |
|---|---|---|
| **propose** | a person with the `compliance` or `hr_head` role | YAML parses, schema passes, version is above the running one, diff computed, golden tests run, shadow report computed. Status becomes `tested` when every test passes, else `proposed` |
| **approve** | a *different* person with `compliance` or `hr_head`, after a fresh sign-in (step-up) | status must be `tested`; the proposer cannot approve their own version |
| **activate** | an approver, after another fresh sign-in | status must be `approved`; the previous active version retires with `effective_to` set |
| **reject** | an approver | any version not yet active |

An `effective_from` date may be set on the proposal. The version activates immediately in the
record but only replaces the running rule from that date; the worker reloads active versions
every 30 seconds and at start-up.

The rule loader ignores an active row that lacks a second approver, a passing test run or the
step-up mark, keeps the file rule in force, and raises a `policy_version_tampered` security
event. That is the third enforcement layer: editing the table is not a way to change a rule.

Every transition writes an audit event (`policy.proposed`, `policy.approved`,
`policy.activated`, `policy.rejected`, and `DENY` events for refused attempts) carrying
`rule_id:semver`.

## Worked example: moving the F&F draft a day earlier

The F&F timeline rule plans backwards from the settlement deadline. Suppose finance wants the
draft five working days before the last working day to become six, and a reminder two working
days earlier than that.

1. Open `exit.fnf_timeline` in the editor. Bump `version` to `"1.1.0"`.
2. Change the step: `fnf_draft_due = add_working_days(last_working_day, -6)`.
3. Add a step and an output: `fnf_reminder_due = add_working_days(fnf_draft_due, -2)`.
4. Update the golden tests: the existing expectations for `fnf_draft_due` move one working day
   earlier; add a test for a draft date that lands on a holiday.
5. Check: the diff shows the three lines, the tests pass, the shadow report shows every past
   exit's `fnf_draft_due` moved by one working day and nothing else changed.
6. Propose with an `effective_from` of the first of next month and a note with the reason.
7. A second compliance or HR head approves with a fresh sign-in, then activates.

The settlement date itself never moves: it comes from the Code on Wages, and the flag reminds
whoever edits that the statutory outputs need legal confirmation.

## The help chatbot

The panel beside the editor answers questions about this page, the rule schema and the
keywords. It retrieves the matching sections of this document, asks the cheapest model tier
with those sections and your question, and cites the sections it used. It can propose a YAML
snippet for you to paste into the draft. It cannot save, propose, approve or activate, and it is
never given employee records: the only data it sees is this document, the schema and the text
you type. If no model is available it still shows the matching sections.

## Commands

| command | purpose |
|---|---|
| `peopleos policies list` | every rule with version, owner, legal flag and test count |
| `peopleos policies test [rule]` | run the golden tests; exit 1 on failure |
| `peopleos policies explain <rule> --inputs '{...}'` | evaluate once and print the trace |
| `peopleos policies check <file>` | schema, tests and diff for a draft file, without saving |
| `peopleos policies versions [rule]` | stored versions and their status |
| `peopleos rag ingest --docs` | index this guide for the help chatbot |

## FAQ

**Can I round eligibility?** No. Round amounts with `round_inr`; test eligibility on exact days.

**My rule needs a holiday the calendar lacks.** Add it to the company's holiday list, not to the rule.

**Can a pack ship its own rules?** Yes, under `packs/<pack>/policies/`; a pack rule may not reuse
a kernel rule id.

**Who sees a rule's inputs?** Only the workflow step that calls it; the rule engine never calls a
model, and `rule_evaluation` is readable by HR and compliance roles only.
