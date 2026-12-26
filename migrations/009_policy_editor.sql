-- 009: policy editor. A rule version moves proposed -> tested -> approved -> active with two
-- distinct humans and a fresh sign-in; the loader refuses an active row that skipped either.
alter table policy_version
  add column if not exists note             text,
  add column if not exists diff             text,
  add column if not exists approved_at      timestamptz,
  add column if not exists activated_by     text,
  add column if not exists step_up_verified boolean not null default false;
create index if not exists policy_version_rule_status_idx on policy_version(rule_id, status);
