-- Benchmark results: one row per `peopleos benchmark run`, with the config it ran under.
create table if not exists benchmark_run (
  tag              text primary key,
  started_at       timestamptz not null default now(),
  ended_at         timestamptz,
  hardware_profile text,
  scripted         boolean not null default false,
  fault_rate       numeric(5,3) not null default 0,
  sizes            jsonb not null default '{}'::jsonb,
  config           jsonb not null default '{}'::jsonb,
  results          jsonb not null default '{}'::jsonb,
  git_sha          text
);
alter table benchmark_run enable row level security;
drop policy if exists benchmark_select on benchmark_run;
create policy benchmark_select on benchmark_run for select using (true);
drop policy if exists benchmark_write on benchmark_run;
create policy benchmark_write on benchmark_run for all using (app_has_role('system')) with check (app_has_role('system'));
