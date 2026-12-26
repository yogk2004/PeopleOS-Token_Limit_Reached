-- 006_models.sql: model gateway support (Phase 3): calibration bins, evaluation runs,
-- hardware measurements, indexes, and row-level security on the token vault and payload log.

create table if not exists model_calibration (
  model      text not null,
  task       text not null,
  bin        int  not null check (bin between 0 and 99),
  n          int  not null default 0,
  correct    int  not null default 0,
  updated_at timestamptz not null default now(),
  primary key (model, task, bin)
);

create table if not exists eval_run (
  id               bigserial primary key,
  ts               timestamptz not null default now(),
  hardware_profile text,
  tier             text,
  model_key        text not null,
  provider         text,
  task             text not null,
  n                int not null,
  correct          int not null,
  accuracy         numeric(5,4),
  mean_latency_ms  int,
  p95_latency_ms   int,
  cost_inr         numeric(12,6) not null default 0,
  list_cost_inr    numeric(12,6) not null default 0,
  details          jsonb not null default '{}'::jsonb
);

create table if not exists hardware_measurement (
  id               bigserial primary key,
  ts               timestamptz not null default now(),
  profile          text not null,
  host_os          text,
  ram_total_gb     numeric(6,2),
  ram_available_gb numeric(6,2),
  vram_total_gb    numeric(6,2),
  vram_used_gb     numeric(6,2),
  ollama_version   text,
  models_installed jsonb not null default '[]'::jsonb,
  models_missing   jsonb not null default '[]'::jsonb,
  verdict          text,
  details          jsonb not null default '{}'::jsonb
);

create index if not exists model_payload_log_run_idx on model_payload_log(run_id);
create index if not exists cost_ledger_ts_idx on cost_ledger(ts);
create index if not exists pii_token_vault_expires_idx on pii_token_vault(expires_at);

-- The token vault is written and read by the kernel only (system context).
alter table pii_token_vault enable row level security;
drop policy if exists pii_token_vault_system on pii_token_vault;
create policy pii_token_vault_system on pii_token_vault
  for all using (app_has_role('system')) with check (app_has_role('system'));

-- "What did the model see" is for HR leadership, operations, compliance and IT; only the kernel writes it.
alter table model_payload_log enable row level security;
drop policy if exists model_payload_log_read on model_payload_log;
create policy model_payload_log_read on model_payload_log
  for select using (app_has_any_role(array['system','hr_head','hr_ops','compliance','it_head']));
drop policy if exists model_payload_log_write on model_payload_log;
create policy model_payload_log_write on model_payload_log
  for insert with check (app_has_role('system'));
