-- 012_routing.sql: cost-aware model routing. Every cost_ledger row says why the router tried
-- that model (route_reason), where it sat in the cascade (attempt_no) and whether the call was
-- an escalation (a cheaper model had answered below the confidence gate, not in JSON or with a
-- refusal). The Impact dashboard and the benchmark read escalation rate and cost from here.
alter table cost_ledger add column if not exists escalation   boolean not null default false;
alter table cost_ledger add column if not exists route_reason text;
alter table cost_ledger add column if not exists attempt_no   int;
create index if not exists cost_ledger_workflow_ts_idx on cost_ledger(workflow_id, ts);
