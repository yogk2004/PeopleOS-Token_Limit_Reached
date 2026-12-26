-- 002: kernel tables (engine, tasks, audit, cost, controls, policies, model payload log).

create table if not exists event_inbox (
  event_id        text primary key,
  event_type      text not null,
  payload         jsonb not null,
  received_at     timestamptz not null default now(),
  run_id          text,
  duplicate_count int not null default 0
);

create table if not exists workflow_run (
  run_id            text primary key,
  workflow_id       text not null,
  workflow_version  text not null,
  pack              text not null,
  subject_type      text,
  subject_id        text,
  trigger_event_id  text,
  state             text not null check (state in ('running','waiting','paused','completed','failed','cancelled')),
  context           jsonb not null default '{}'::jsonb,
  principal         jsonb not null default '{}'::jsonb,
  budget_inr        numeric(10,4),
  cost_inr          numeric(12,6) not null default 0,
  tag               text,
  started_at        timestamptz not null default now(),
  ended_at          timestamptz,
  updated_at        timestamptz not null default now(),
  error             text
);
create index if not exists workflow_run_state_idx on workflow_run(state);
create index if not exists workflow_run_wf_idx on workflow_run(workflow_id, started_at);

create table if not exists step_run (
  step_run_id      bigserial primary key,
  run_id           text not null references workflow_run(run_id) on delete cascade,
  step_id          text not null,
  branch_id        text not null default '',
  step_type        text not null,
  attempt          int not null default 1,
  idem_key         text not null unique,         -- exactly-once effect per business key
  state            text not null check (state in
                   ('queued','claimed','waiting','human','done','failed','paused','skipped','compensated')),
  available_at     timestamptz not null default now(),
  claimed_by       text,
  claimed_at       timestamptz,
  started_at       timestamptz,
  ended_at         timestamptz,
  tier             text,
  model            text,
  provider         text,
  confidence       numeric(5,4),
  input_ref        text,
  output           jsonb,
  error            text,
  cost_inr         numeric(12,6) not null default 0,
  pdp_decision     jsonb,
  wait_until       timestamptz,
  wait_event       text,
  reminders        jsonb not null default '[]'::jsonb,
  reminders_sent   int not null default 0,
  human_touch      boolean not null default false,  -- did a human do anything in this step?
  human_touch_kind text,                            -- back_office | candidate | manager_confirm | reserved
  created_at       timestamptz not null default now()
);
create index if not exists step_run_queue_idx on step_run(state, available_at);
create index if not exists step_run_run_idx on step_run(run_id);

create table if not exists human_task (
  task_id            text primary key,
  run_id             text,
  step_run_id        bigint,
  kind               text not null check (kind in
                     ('approval','review','exception','conflict','outage','security','dsar','budget')),
  decision_id        text,                 -- reserved-registry id when this is a reserved decision
  action             text,
  status             text not null check (status in ('open','approved','rejected','escalated','cancelled','resolved')),
  reason_code        text,                 -- reserved | uncertainty | failure | conflict | security | budget
  assignee_user_id   text references user_account(user_id),
  assignee_name      text,
  chain              jsonb not null default '[]'::jsonb,   -- named approvers in order
  chain_position     int not null default 0,
  mode               text not null default 'sequential',    -- sequential | parallel
  approvals_needed   int not null default 1,
  approvals_done     int not null default 0,
  subject_type       text,
  subject_id         text,
  subject_user_id    text,
  requester_user_id  text,
  context            jsonb not null default '{}'::jsonb,    -- the context bundle
  suggested_action   jsonb,
  sla_due            timestamptz,
  reminders_sent     int not null default 0,
  decided_by_user_id text references user_account(user_id),
  decided_at         timestamptz,
  decision           text,
  reason             text,
  step_up_verified   boolean not null default false,
  sod_exempt         boolean not null default false,
  created_at         timestamptz not null default now(),
  updated_at         timestamptz not null default now(),
  constraint human_task_decided_by_human check (status <> 'approved' or decided_by_user_id is not null)
);
create index if not exists human_task_assignee_idx on human_task(assignee_user_id, status);

create table if not exists approval (
  approval_id       bigserial primary key,
  task_id           text not null references human_task(task_id),
  approver_user_id  text not null references user_account(user_id),
  decision          text not null check (decision in ('approved','rejected')),
  reason            text,
  step_up_verified  boolean not null default false,
  step_up_token_id  text,
  channel           text,
  decided_at        timestamptz not null default now()
);

-- Layer 3 of reserved-decision enforcement: a reserved action may only be recorded with a human
-- approver and a matching approval row. The trigger in 003 enforces it for every code path.
create table if not exists reserved_action (
  id            bigserial primary key,
  decision_id   text not null,
  action        text not null,
  subject_type  text,
  subject_id    text,
  task_id       text not null references human_task(task_id),
  approved_by   text not null references user_account(user_id),
  approval_id   bigint not null references approval(approval_id),
  run_id        text,
  executed_at   timestamptz not null default now(),
  unique (task_id, action)
);

create table if not exists step_up_token (
  token_id   text primary key,
  user_id    text not null references user_account(user_id),
  task_id    text,
  issued_at  timestamptz not null default now(),
  expires_at timestamptz not null,
  used_at    timestamptz
);

create table if not exists audit_event (
  seq             bigserial primary key,
  ts              timestamptz not null,
  actor_type      text not null,
  actor_id        text not null,
  acting_for      text not null default '',
  action          text not null,
  decision        text not null default '',
  run_id          text not null default '',
  step_run_id     bigint,
  subject_type    text not null default '',
  subject_id      text not null default '',
  inputs_ref      text not null default '',
  output_summary  jsonb not null default '{}'::jsonb,
  policy_versions jsonb not null default '[]'::jsonb,
  prompt_version  text not null default '',
  model           text not null default '',
  reasoning       text not null default '',
  cost_inr        numeric(12,6) not null default 0,
  security        boolean not null default false,
  prev_hash       text not null,
  hash            text not null unique
);
create index if not exists audit_event_run_idx on audit_event(run_id);
create index if not exists audit_event_subject_idx on audit_event(subject_id);

create table if not exists cost_ledger (
  id                     bigserial primary key,
  ts                     timestamptz not null default now(),
  run_id                 text,
  step_run_id            bigint,
  workflow_id            text,
  pack                   text,
  kind                   text not null check (kind in ('llm','embedding','compute','infra')),
  tier                   text,
  provider               text,
  model                  text,
  hosting_region         text,
  hardware_profile       text,
  tokens_in              int not null default 0,
  tokens_out             int not null default 0,
  price_table_version    text,
  price_in_usd_per_mtok  numeric(10,4),
  price_out_usd_per_mtok numeric(10,4),
  fx_inr_per_usd         numeric(8,2),
  cost_inr               numeric(12,6) not null default 0,   -- what we actually pay (0 on free credits)
  list_cost_inr          numeric(12,6) not null default 0,   -- list-price equivalent
  credits_used_usd       numeric(12,6) not null default 0,
  compute_seconds        numeric(10,3) not null default 0,
  is_retry               boolean not null default false,
  latency_ms             int,
  status                 text not null default 'ok',
  tag                    text
);
create index if not exists cost_ledger_run_idx on cost_ledger(run_id);

-- Kill switch. Read before every step dispatch (2 s cache). Fail closed for writes if unreadable.
create table if not exists controls (
  target_type text not null check (target_type in ('all','pack','workflow','agent','skill','connector','channel')),
  target_id   text not null default '*',
  paused      boolean not null default false,
  reason      text,
  set_by      text,
  set_at      timestamptz not null default now(),
  primary key (target_type, target_id)
);

create table if not exists policy_version (
  id                        bigserial primary key,
  rule_id                   text not null,
  semver                    text not null,
  yaml                      text not null,
  source                    text,
  owner                     text,
  effective_from            date,
  effective_to              date,
  status                    text not null default 'proposed'
                            check (status in ('proposed','tested','approved','active','retired','rejected')),
  tests_hash                text,
  tests_passed              boolean,
  tests_report              jsonb,
  shadow_report             jsonb,
  needs_legal_confirmation  boolean not null default true,
  proposed_by               text,
  approved_by               text,
  activated_at              timestamptz,
  created_at                timestamptz not null default now(),
  unique (rule_id, semver)
);

create table if not exists rule_evaluation (
  id          bigserial primary key,
  rule_id     text not null,
  semver      text not null,
  inputs      jsonb not null,
  outputs     jsonb not null,
  run_id      text,
  step_run_id bigint,
  ts          timestamptz not null default now()
);
create index if not exists rule_evaluation_rule_idx on rule_evaluation(rule_id, ts);

create table if not exists reserved_registry_version (
  version         int primary key,
  yaml            text not null,
  changed_by      text,
  second_approver text,
  change_note     text,
  active          boolean not null default true,
  created_at      timestamptz not null default now()
);

create table if not exists security_event (
  id        bigserial primary key,
  ts        timestamptz not null default now(),
  kind      text not null,
  severity  text not null default 'medium',
  principal text,
  run_id    text,
  details   jsonb not null default '{}'::jsonb,
  handled   boolean not null default false
);

-- "What did the model see": the exact masked payload per call, with hosting.
create table if not exists model_payload_log (
  id                bigserial primary key,
  ts                timestamptz not null default now(),
  run_id            text,
  step_run_id       bigint,
  agent_id          text,
  tier              text,
  provider          text,
  model             text,
  hosting_region    text,
  hosting_location  text,
  purpose           text,
  fields_sent       jsonb not null default '[]'::jsonb,
  fields_dropped    jsonb not null default '[]'::jsonb,
  masked_payload    text not null,
  masked_entities   jsonb not null default '[]'::jsonb,
  response_summary  text,
  tokens_in         int,
  tokens_out        int,
  cost_inr          numeric(12,6)
);

-- token <-> value map for name tokenisation, per run, TTL-deleted. Never leaves the boundary.
create table if not exists pii_token_vault (
  run_id     text not null,
  token      text not null,
  value_enc  text not null,
  kind       text not null,
  expires_at timestamptz not null,
  primary key (run_id, token)
);

create table if not exists outbox (
  id          bigserial primary key,
  kind        text not null,
  channel     text,
  recipient   text,
  payload     jsonb not null,
  created_at  timestamptz not null default now(),
  sent_at     timestamptz,
  attempts    int not null default 0,
  last_error  text
);

create table if not exists notification (
  id         bigserial primary key,
  user_id    text not null,
  channel    text not null default 'web',
  title      text not null,
  body       text not null,
  link       text,
  card       jsonb,
  read_at    timestamptz,
  created_at timestamptz not null default now()
);
create index if not exists notification_user_idx on notification(user_id, created_at);

create table if not exists chat_message (
  id         bigserial primary key,
  user_id    text not null,
  channel    text not null,
  direction  text not null check (direction in ('in','out')),
  text       text not null,
  payload    jsonb,
  created_at timestamptz not null default now()
);
create index if not exists chat_message_user_idx on chat_message(user_id, created_at);

create table if not exists read_access_log (
  id        bigserial primary key,
  ts        timestamptz not null default now(),
  user_id   text not null,
  resource  text not null,
  row_count int not null,
  purpose   text
);

create table if not exists alert (
  id           bigserial primary key,
  ts           timestamptz not null default now(),
  kind         text not null,
  severity     text not null default 'medium',
  user_id      text,
  details      jsonb not null default '{}'::jsonb,
  acknowledged boolean not null default false
);

create table if not exists doc_chunk (
  chunk_id   bigserial primary key,
  source     text not null,
  section    text,
  heading    text,
  text       text not null,
  embedding  vector(384),
  meta       jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);
create index if not exists doc_chunk_embedding_idx on doc_chunk using hnsw (embedding vector_cosine_ops);

create table if not exists semantic_cache (
  id         bigserial primary key,
  question   text not null,
  embedding  vector(384),
  answer     jsonb not null,
  hits       int not null default 0,
  created_at timestamptz not null default now(),
  expires_at timestamptz
);

create table if not exists retention_job_log (
  id         bigserial primary key,
  ts         timestamptz not null default now(),
  entity     text not null,
  action     text not null,
  affected   int not null default 0,
  details    jsonb not null default '{}'::jsonb
);
