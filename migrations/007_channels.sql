-- 007: chat channels. A Slack or Teams user is linked to an account once (by a one-time code typed
-- in the channel, or by the workspace's verified e-mail); the outbox that adapters drain gets a
-- retry schedule.

create table if not exists channel_identity (
  channel      text not null,
  external_id  text not null,
  user_id      text not null references user_account(user_id),
  display      text,
  verified_by  text not null default 'code',          -- code | email | admin
  metadata     jsonb not null default '{}'::jsonb,    -- conversation reference, team / tenant ids
  linked_at    timestamptz not null default now(),
  primary key (channel, external_id)
);
create index if not exists channel_identity_user_idx on channel_identity(user_id);

create table if not exists channel_link_code (
  code        text primary key,
  user_id     text not null references user_account(user_id),
  channel     text,                                   -- null: any channel may redeem it
  expires_at  timestamptz not null,
  used_at     timestamptz,
  created_at  timestamptz not null default now()
);

alter table outbox add column if not exists available_at timestamptz not null default now();
create index if not exists outbox_pending_idx on outbox(channel, available_at) where sent_at is null;

alter table channel_identity enable row level security;
alter table channel_link_code enable row level security;

drop policy if exists channel_identity_select on channel_identity;
create policy channel_identity_select on channel_identity for select
  using (app_has_any_role(array['system','hr_head','compliance']) or user_id = app_user_id());
drop policy if exists channel_identity_write on channel_identity;
create policy channel_identity_write on channel_identity for all
  using (app_has_role('system')) with check (app_has_role('system'));

drop policy if exists channel_link_code_all on channel_link_code;
create policy channel_link_code_all on channel_link_code for all
  using (app_has_role('system') or user_id = app_user_id())
  with check (app_has_role('system') or user_id = app_user_id());
