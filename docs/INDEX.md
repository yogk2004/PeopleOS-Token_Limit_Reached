[User guide](USER_GUIDE.md) · [Developer guide](DEVELOPER_GUIDE.md) · [Architecture](ARCHITECTURE.md)

# Documentation index

**Who this is for.** Anyone opening the `docs/` folder for the first time: an evaluator who wants
to check the claims, a developer who wants to change or extend the platform, an operator who has
to run it. This page says what each document is for, in which order to read them for your role,
and where the in-app "Docs" links land. The Docs menu in the left nav of the product opens this
page and nine of the documents below it.

## The documents

| Document | Who it is for | Read it when |
|---|---|---|
| [User guide](USER_GUIDE.md) | People who use the product: employees, managers, HR, IT, finance, compliance | you want to do something in the app: request leave, decide a task in your Inbox, onboard a joiner, manage models, read the dashboard |
| [Developer guide](DEVELOPER_GUIDE.md) | Developers setting up and changing the code | you are installing the stack, running the tests, regenerating the screenshots, or making your first change |
| [Architecture](ARCHITECTURE.md) | Developers who need the map: layers, diagrams, kernel modules, engine lifecycle, routers, CLI, web app | you need to know where something lives or how a request, a chat message or a workflow step travels |
| [Architecture decisions](ARCHITECTURE_DECISIONS.md) | Anyone asking "why was it built this way" | you want the context, the decision and the cost of each big choice (ADR-001 to ADR-019) |
| [Security and privacy](SECURITY_AND_PRIVACY.md) | Evaluators, compliance, security reviewers | you want roles, the access matrix, masking and reveal, reserved decisions, what reaches a model, where API keys live, DPDP controls |
| [Measurement](MEASUREMENT.md) | Evaluators and anyone reading a number | you want to know how every dashboard card and benchmark figure is made, and the results so far |
| [Operations](OPERATIONS.md) | Operators | you run the stack day to day: processes, safe failure, the kill switch, models and keys, backups and recovery |
| [Models](MODELS.md) | Developers and operators choosing or changing models | you want the gateway, the cost-aware router, tiers, PII egress, the cost meter, the catalogue and the Models page |
| [Hardware profiles](HARDWARE_PROFILES.md) | Whoever installs on a given machine | you want to know what this machine can run: the profiles, how a local model is classified as installed, downloadable or cannot run, `hardware check` and `hardware plan` |
| [Channels](CHANNELS.md) | Developers wiring Slack or Teams | you want the adapter contract, identity linking, conversations per channel, the outbox, and how to add a channel |
| [Policy authoring](POLICY_AUTHORING.md) | HR, compliance and developers writing rules | you want to write or change a leave, notice, settlement, gratuity or PF rule and move it from draft to active |
| [Add a service line](ADD_A_SERVICE_LINE.md) | Developers adding a pack | you want to build a new HR service line without touching the kernel; includes the hiring example |
| [Recipes](RECIPES.md) | Developers who want a worked pattern | you want one of five small service lines (laptop refresh, WFH exception, travel advance, referral bonus, data correction) as a model |
| [Risks](RISKS.md) | Evaluators and the team | you want the known risks, their likelihood and what mitigates them |

The screenshots the User guide and `README.md` show are listed in
[docs/screenshots/README.md](screenshots/README.md) with what each one shows and the command that
regenerates them.

At the last check on 2026-12-29 all fifteen documents were on disk and `peopleos docs check`
reported 0 problems over 24 files and 474 links (the documents,
`README.md`, the screenshots README and the private guides). `tests/test_docs_links.py` repeats the
link check on every test run and also checks every in-app link in the table below against the
headings of its target.

## Start here

### If you are evaluating the platform

1. Read the first section of the [User guide](USER_GUIDE.md) and sign in with a demo account; start in the Inbox.
2. Read [Measurement](MEASUREMENT.md), then open the Impact dashboard and compare the cards with the table of sources.
3. Read [Security and privacy](SECURITY_AND_PRIVACY.md), then open the Access and visibility page and the Model inputs page.
4. Skim the ten diagrams in [Architecture](ARCHITECTURE.md#diagrams); diagram 4 is the three-layer enforcement of reserved decisions, diagram 5 the cost-aware model routing.
5. Finish with [Risks](RISKS.md) and the ADRs you care about in [Architecture decisions](ARCHITECTURE_DECISIONS.md).

### If you are a developer

1. Follow the [Developer guide](DEVELOPER_GUIDE.md) to install, migrate, seed and run the tests.
2. Read [Architecture](ARCHITECTURE.md): the layers, the engine lifecycle and the "where to look when" table.
3. Read [Add a service line](ADD_A_SERVICE_LINE.md) and build one of the [Recipes](RECIPES.md) from `packs/_template`.
4. When your pack needs a rule, read [Policy authoring](POLICY_AUTHORING.md); when it needs a model, read [Models](MODELS.md) and run `peopleos models route --explain`.
5. Before you open a pull request, re-read [ADR-001](ARCHITECTURE_DECISIONS.md#adr-001-frozen-kernel-everything-else-is-a-pack): a pack change must not touch `peopleos/kernel/`.

### If you operate it

1. Run `peopleos hardware check` and `peopleos hardware plan`, or open the Models page, and read [Hardware profiles](HARDWARE_PROFILES.md) for what the result means.
2. Follow [Operations](OPERATIONS.md) for the processes (`peopleos run api|worker|mocks|web|channels`), safe failure and the kill switch.
3. Add hosted keys on the Models page or with `peopleos models key set`; [Models](MODELS.md#changing-providers) says where they go.
4. Read the retention and erasure parts of [Security and privacy](SECURITY_AND_PRIVACY.md) and `peopleos privacy policy`.
5. If people will chat from Slack or Teams, follow [Channels](CHANNELS.md).
6. Use [Measurement](MEASUREMENT.md#benchmark) to run and store a benchmark before and after a change.

## In-app Docs links

The Docs menu in the left nav (`web/src/components/AppShell.tsx`) lists ten documents: this index,
the User guide, the Developer guide, Architecture, Security and privacy, Measurement, Operations,
Models, Hardware profiles and Risks. The pages render "Docs: ..." links with
`web/src/components/DocsLink.tsx`. The base URL comes from `GET /api/docs/base`: the repository's
`docs/` folder on GitHub when `GITHUB_URL` is set, otherwise `/docs`. Every link found by
`grep -rn "DocsLink file=" web/src` on 2026-12-29:

| Page (file) | Link text | Target | Heading in the target |
|---|---|---|---|
| Dashboard (`pages/Dashboard.tsx`) | How the numbers are made | `MEASUREMENT.md#dashboard` | "Dashboard" |
| Dashboard | Harness | `MEASUREMENT.md#benchmark` | "Benchmark" |
| Dashboard | Reserved | `SECURITY_AND_PRIVACY.md#reserved-decisions` | "Reserved decisions" |
| Dashboard | Reveal | `SECURITY_AND_PRIVACY.md#field-masking-and-reveal` | "Field masking and reveal" |
| Dashboard | Runbook | `OPERATIONS.md#safe-failure` | "Safe failure" |
| Access and visibility (`pages/Access.tsx`) | Access matrix | `SECURITY_AND_PRIVACY.md#access-matrix` | "Access matrix" |
| Access and visibility | Roles | `SECURITY_AND_PRIVACY.md#roles` | "Roles" |
| Access and visibility | Reserved | `SECURITY_AND_PRIVACY.md#reserved-decisions` | "Reserved decisions" |
| Controls (`pages/Controls.tsx`) | Safe failure | `OPERATIONS.md#safe-failure` | "Safe failure" |
| People (`pages/People.tsx`) | Masking and reveal; Reveal rules | `SECURITY_AND_PRIVACY.md#field-masking-and-reveal` | "Field masking and reveal" |
| Model inputs (`pages/ModelInputs.tsx`) | Model egress | `SECURITY_AND_PRIVACY.md#model-egress` | "Model egress" |
| Model inputs | How routing works | `MODELS.md#cost-aware-routing` | "Cost-aware routing" |
| Models (`pages/Models.tsx`) | Changing providers | `MODELS.md#changing-providers` | "Changing providers" |
| Hiring (`pages/Hiring.tsx`) | Hiring pack | `ADD_A_SERVICE_LINE.md#the-hiring-example` | "The hiring example" |
| Policy editor (`pages/Policies.tsx`) | How to write a rule | `POLICY_AUTHORING.md#writing-policy-rules` | title "Writing policy rules" |
| Policy editor | Schema | `POLICY_AUTHORING.md#document-schema` | "Document schema" |
| Policy editor | Approval flow | `POLICY_AUTHORING.md#from-draft-to-active` | "From draft to active" |
| Policy editor | Full keyword reference | `POLICY_AUTHORING.md#keywords` | "Keywords" |

Anchors are GitHub style: lower case, spaces to hyphens, punctuation removed. The pack manifests
(`packs/*/pack.yaml`) carry `docs:` links of the same shape into the User guide and
`README.md`; the same test checks them.

## Conventions used in these documents

* Every document starts with the same one-line navigation bar and a "Who this is for" paragraph.
* Links between documents are relative; anchors are GitHub style; images are plain Markdown image
  tags with relative forward-slash paths and alt text.
* Commands are shown as `peopleos ...`; run them as `uv run peopleos ...` when the virtual
  environment is not activated.
* Every number is from something that was run on the date beside it; nothing is estimated unless it
  says so.
* Everything in `companies/tbo/` is synthetic. No document contains a real person's data.
