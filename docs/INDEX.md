[User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Documentation index

**Who this is for.** Anyone opening the `docs/` folder for the first time: an evaluator who wants
to check the claims, a developer who wants to change or extend the platform, an operator who has
to run it. This page says what each document is for, in which order to read them for your role,
and where the in-app "Docs:" links land. The product's Docs button in the left nav opens this page.

## The documents

| Document | Who it is for | Read it when |
|---|---|---|
| [User guide](USER_GUIDE.md) | People who use the product: employees, managers, HR, IT, finance, compliance | you want to do something in the app: request leave, approve a task, onboard a joiner, read the dashboard |
| [Developer guide](DEVELOPER_GUIDE.md) | Developers setting up and changing the code | you are installing the stack, running tests, or making your first change |
| [Architecture](ARCHITECTURE.md) | Developers who need the map: layers, diagrams, kernel modules, engine lifecycle, routers, CLI, web app | you need to know where something lives or how a request or a workflow step travels |
| [Architecture decisions](ARCHITECTURE_DECISIONS.md) | Anyone asking "why was it built this way" | you want the context, the decision and the cost of each big choice (ADR-001 to ADR-014) |
| [Security and privacy](SECURITY_AND_PRIVACY.md) | Evaluators, compliance, security reviewers | you want roles, the access matrix, masking and reveal, reserved decisions, what reaches a model, DPDP controls |
| [Measurement](MEASUREMENT.md) | Evaluators and anyone reading a number | you want to know how every dashboard card and benchmark figure is made, and the results so far |
| [Operations](OPERATIONS.md) | Operators | you run the stack day to day: processes, safe failure, the kill switch, backups and recovery |
| [Models](MODELS.md) | Developers and operators choosing or changing models | you want the gateway, tiers, PII egress, cost meter and the model catalogue |
| [Hardware profiles](HARDWARE_PROFILES.md) | Whoever installs on a given machine | you need to pick `ram_4gb`, `ram_8gb` or `ram_16gb`, check memory, pull models |
| [Channels](CHANNELS.md) | Developers wiring Slack or Teams | you want the adapter contract, identity linking, the outbox, and how to add a channel |
| [Policy authoring](POLICY_AUTHORING.md) | HR, compliance and developers writing rules | you want to write or change a leave, notice, settlement, gratuity or PF rule and move it from draft to active |
| [Add a service line](ADD_A_SERVICE_LINE.md) | Developers adding a pack | you want to build a new HR service line without touching the kernel; includes the hiring example |
| [Recipes](RECIPES.md) | Developers who want a worked pattern | you want one of five small service lines (laptop refresh, WFH exception, travel advance, referral bonus, data correction) as a model |
| [Risks](RISKS.md) | Evaluators and the team | you want the known risks, their likelihood and what mitigates them |

Security and privacy, Operations, Risks, the User guide and the Developer guide were written in
parallel with this index. At the last check on 2026-12-27 all fifteen documents were on disk and
`peopleos docs check` reported 0 problems over 16 files and 310 links (the docs and `README.md`).
In the table of in-app links below, an anchor is marked "verified" only where the heading was
found in the target file on 2026-12-27.

## Start here

### If you are evaluating the platform

1. Read the first section of the [User guide](USER_GUIDE.md) and sign in with a demo account.
2. Read [Measurement](MEASUREMENT.md), then open the Impact dashboard and compare the cards with the table of sources.
3. Read [Security and privacy](SECURITY_AND_PRIVACY.md), then open the Access and visibility page and the Model inputs page.
4. Skim the ten diagrams in [Architecture](ARCHITECTURE.md#diagrams); diagram 4 is the three-layer enforcement of reserved decisions.
5. Finish with [Risks](RISKS.md) and the ADRs you care about in [Architecture decisions](ARCHITECTURE_DECISIONS.md).

### If you are a developer

1. Follow the [Developer guide](DEVELOPER_GUIDE.md) to install, migrate, seed and run the tests.
2. Read [Architecture](ARCHITECTURE.md): the layers, the engine lifecycle and the "where to look when" table.
3. Read [Add a service line](ADD_A_SERVICE_LINE.md) and build one of the [Recipes](RECIPES.md) from `packs/_template`.
4. When your pack needs a rule, read [Policy authoring](POLICY_AUTHORING.md); when it needs a model, read [Models](MODELS.md).
5. Before you open a pull request, re-read [ADR-001](ARCHITECTURE_DECISIONS.md#adr-001-frozen-kernel-everything-else-is-a-pack): a pack change must not touch `peopleos/kernel/`.

### If you operate it

1. Pick a profile with [Hardware profiles](HARDWARE_PROFILES.md) and run `peopleos hardware check`.
2. Follow [Operations](OPERATIONS.md) for the processes (`peopleos run api|worker|mocks|web|channels`), safe failure and the kill switch.
3. Read the retention and erasure parts of [Security and privacy](SECURITY_AND_PRIVACY.md) and `peopleos privacy policy`.
4. If people will chat from Slack or Teams, follow [Channels](CHANNELS.md).
5. Use [Measurement](MEASUREMENT.md#benchmark) to run and store a benchmark before and after a change.

## In-app Docs links

The product renders "Docs: ..." links with `web/src/components/DocsLink.tsx`. The base URL comes
from `GET /api/docs/base`: the repository's `docs/` folder on GitHub when `GITHUB_URL` is set,
otherwise `/docs`. Every link found by `grep -rn "DocsLink file=" web/src` on 2026-12-27:

| Page (file) | Link text | Target | Status |
|---|---|---|---|
| Left nav (`components/AppShell.tsx`) | Docs | `INDEX.md` | verified (this page) |
| Dashboard (`pages/Dashboard.tsx`) | How the numbers are made | `MEASUREMENT.md#dashboard` | verified |
| Dashboard | Harness | `MEASUREMENT.md#benchmark` | verified |
| Dashboard | Reserved | `SECURITY_AND_PRIVACY.md#reserved-decisions` | verified: heading "Reserved decisions" |
| Dashboard | Reveal | `SECURITY_AND_PRIVACY.md#field-masking-and-reveal` | verified: heading "Field masking and reveal" |
| Dashboard | Runbook | `OPERATIONS.md#safe-failure` | verified: heading "Safe failure" |
| Access and visibility (`pages/Access.tsx`) | Access matrix | `SECURITY_AND_PRIVACY.md#access-matrix` | verified: heading "Access matrix" |
| Access and visibility | Roles | `SECURITY_AND_PRIVACY.md#roles` | verified: heading "Roles" |
| Access and visibility | Reserved | `SECURITY_AND_PRIVACY.md#reserved-decisions` | verified: heading "Reserved decisions" |
| Controls (`pages/Controls.tsx`) | Safe failure | `OPERATIONS.md#safe-failure` | verified: heading "Safe failure" |
| People (`pages/People.tsx`) | Masking and reveal; Reveal rules | `SECURITY_AND_PRIVACY.md#field-masking-and-reveal` | verified: heading "Field masking and reveal" |
| Model inputs (`pages/ModelInputs.tsx`) | Model egress | `SECURITY_AND_PRIVACY.md#model-egress` | verified: heading "Model egress" |
| Hiring (`pages/Hiring.tsx`) | Hiring pack | `ADD_A_SERVICE_LINE.md#the-hiring-example` | verified: heading "The hiring example" |
| Policy editor (`pages/Policies.tsx`) | How to write a rule | `POLICY_AUTHORING.md#writing-policy-rules` | verified: title "Writing policy rules" |
| Policy editor | Schema | `POLICY_AUTHORING.md#document-schema` | verified: heading "Document schema" |
| Policy editor | Approval flow | `POLICY_AUTHORING.md#from-draft-to-active` | verified: heading "From draft to active" |
| Policy editor | Full keyword reference | `POLICY_AUTHORING.md#keywords` | verified: heading "Keywords" |

Every anchor the web uses matches a real heading (GitHub style: lower case, spaces to hyphens,
punctuation removed), including the five in `POLICY_AUTHORING.md` and `ADD_A_SERVICE_LINE.md` and
the six in `SECURITY_AND_PRIVACY.md` and `OPERATIONS.md`. No mismatch was found.

## Conventions used in these documents

* Every document starts with the same one-line navigation bar and a "Who this is for" paragraph.
* Links between documents are relative; anchors are GitHub style.
* Commands are shown as `peopleos ...`; run them as `uv run peopleos ...` when the virtual
  environment is not activated.
* Everything in `companies/tbo/` is synthetic. No document contains a real person's data.
