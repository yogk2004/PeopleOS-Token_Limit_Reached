-- Inbox: per-person read and soft-delete state for the items the inbox shows (tasks assigned to
-- the person, notifications addressed to them, their own in-flight requests). The items
-- themselves (human_task, notification, workflow_run) and their audit rows are never deleted from
-- here; deleting removes an item from one person's inbox only.
create table if not exists inbox_item_state (
  user_id    text not null,
  item_kind  text not null check (item_kind in ('task','notification','request')),
  item_id    text not null,
  read_at    timestamptz,
  deleted_at timestamptz,
  updated_at timestamptz not null default now(),
  primary key (user_id, item_kind, item_id)
);
create index if not exists inbox_item_state_user_idx on inbox_item_state(user_id, deleted_at);

alter table inbox_item_state enable row level security;
drop policy if exists inbox_item_state_all on inbox_item_state;
create policy inbox_item_state_all on inbox_item_state for all
  using (app_has_role('system') or user_id = app_user_id())
  with check (app_has_role('system') or user_id = app_user_id());
