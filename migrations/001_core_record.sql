-- 001: system of record (hire to exit). Effective-dated employment, encrypted PII columns.
create extension if not exists vector;

-- Wrapped data-encryption keys (envelope encryption). The master key never enters the database.
create table if not exists data_key (
  dek_id          text primary key,
  wrapped         bytea not null,
  provider_key_id text not null,
  created_at      timestamptz not null default now(),
  retired_at      timestamptz
);

create table if not exists org_unit (
  unit_id       text primary key,
  name          text not null,
  kind          text not null check (kind in ('company','department','team')),
  parent_id     text references org_unit(unit_id),
  cost_centre   text,
  head_emp_id   text,
  hr_bp_emp_id  text,
  created_at    timestamptz not null default now()
);

-- A person. Names are P2 (tokenised before any model call). P3 columns are encrypted.
create table if not exists person (
  person_id         text primary key,
  first_name        text not null,
  last_name         text not null,
  name_token        text not null unique,          -- EMP_7F3A style pseudonym used in model payloads
  email             text not null unique,
  dob               date,                           -- never sent to a model
  city              text,
  phone_enc         text, phone_last4 text,
  address_enc       text,
  aadhaar_enc       text, aadhaar_last4 text,
  pan_enc           text, pan_last4 text,
  bank_account_enc  text, bank_last4 text,
  ifsc              text,
  uan_enc           text, uan_last4 text,
  dpdp_flags        jsonb not null default '{}'::jsonb,
  anonymised_at     timestamptz,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now()
);

-- Effective-dated employment rows: the current row has valid_to IS NULL.
create table if not exists employment (
  row_id            bigserial primary key,
  emp_id            text not null,
  person_id         text not null references person(person_id),
  org_unit_id       text references org_unit(unit_id),
  manager_emp_id    text,
  title             text,
  level_key         text,
  band_key          text,
  job_family        text,
  employment_type   text not null default 'permanent'
                    check (employment_type in ('permanent','fixed_term','contract','intern')),
  status            text not null
                    check (status in ('candidate','offered','preboarding','active','on_notice','exited','archived')),
  join_date         date,
  resignation_date  date,
  last_working_day  date,
  exit_date         date,
  monthly_gross_inr numeric(12,2),                 -- P3: exact salary; masked by role, never to a model
  valid_from        timestamptz not null default now(),
  valid_to          timestamptz,
  changed_by        text,
  change_reason     text
);
create unique index if not exists employment_current_uidx on employment(emp_id) where valid_to is null;
create index if not exists employment_manager_idx on employment(manager_emp_id) where valid_to is null;
create index if not exists employment_unit_idx on employment(org_unit_id) where valid_to is null;

-- Login accounts and principals. Agents are rows too (kind = 'agent') so that foreign keys and
-- triggers can tell a human from an agent.
create table if not exists user_account (
  user_id        text primary key,
  kind           text not null check (kind in ('human','agent','system')),
  email          text unique,
  person_id      text references person(person_id),
  emp_id         text,
  password_hash  text,
  roles          text[] not null default '{}',
  scopes         text[] not null default '{}',
  active         boolean not null default true,
  created_at     timestamptz not null default now(),
  last_login_at  timestamptz
);

create table if not exists leave_ledger (
  entry_id     bigserial primary key,
  emp_id       text not null,
  leave_type   text not null,                 -- CL | EL | SL (keys from company policy)
  days         numeric(6,2) not null,         -- positive = credit, negative = debit
  entry_kind   text not null check (entry_kind in ('accrual','request','encashment','adjustment','lapse')),
  from_date    date,
  to_date      date,
  status       text not null default 'approved',
  rule_version text,
  run_id       text,
  note         text,
  created_by   text,
  created_at   timestamptz not null default now()
);
create index if not exists leave_ledger_emp_idx on leave_ledger(emp_id);

create table if not exists asset (
  asset_id     text primary key,
  emp_id       text,
  asset_type   text not null,                 -- laptop | monitor | access_card | phone
  model        text,
  serial       text,
  ext_ref      text,                          -- id in the external (mock) system
  idem_key     text unique,
  status       text not null check (status in ('pending','allocated','returned','lost')),
  allocated_at timestamptz,
  returned_at  timestamptz,
  run_id       text
);

create table if not exists requisition (
  req_id                 text primary key,
  title                  text not null,
  org_unit_id            text,
  level_key              text,
  hiring_manager_emp_id  text,
  recruiter_emp_id       text,
  criteria               jsonb not null,      -- structured, job-relevant criteria with weights
  status                 text not null default 'open',
  created_at             timestamptz not null default now()
);

create table if not exists candidate (
  cand_id     text primary key,
  req_id      text references requisition(req_id),
  first_name  text not null,
  last_name   text not null,
  name_token  text not null unique,
  email       text not null unique,
  phone_enc   text,
  consent_id  text,
  stage       text not null check (stage in
              ('applied','screened','ranked','interview','offered','accepted','rejected','withdrawn','hired')),
  resume_text text,                           -- untrusted data; stripped of protected attributes before use
  features    jsonb,                          -- structured job-relevant features only
  ranking     jsonb,                          -- rank, score, criteria, weights, evidence spans
  offer       jsonb,
  emp_id      text,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);

create table if not exists consent (
  consent_id     text primary key,
  subject_type   text not null,               -- candidate | person
  subject_id     text not null,
  purpose        text not null,
  notice_version text not null,
  granted_at     timestamptz,
  withdrawn_at   timestamptz,
  channel        text,
  run_id         text
);

create table if not exists dsar_request (
  request_id    text primary key,
  person_id     text not null,
  request_type  text not null check (request_type in ('access','correction','erasure')),
  status        text not null default 'open',
  payload       jsonb,
  owner_user_id text,
  sla_due       timestamptz,
  resolved_at   timestamptz,
  run_id        text,
  created_at    timestamptz not null default now()
);

-- Voluntary, separately stored diversity data. Used ONLY by the adverse-impact report; never a model input.
create table if not exists diversity_voluntary (
  person_id    text primary key references person(person_id),
  group_labels jsonb not null,
  provided_at  timestamptz not null default now()
);

-- Restricted vault for POSH / grievance / whistleblower reports. Separate schema, ICC-only access.
create schema if not exists vault;
create table if not exists vault.complaint (
  complaint_id     text primary key,
  route_type       text not null check (route_type in ('posh','grievance','whistleblower')),
  reporter_user_id text,
  content_enc      text not null,
  status           text not null default 'routed',
  assigned_role    text not null default 'icc',
  created_at       timestamptz not null default now(),
  acknowledged_at  timestamptz
);

create table if not exists delegation (
  delegation_id bigserial primary key,
  from_user_id  text not null references user_account(user_id),
  to_user_id    text not null references user_account(user_id),
  from_date     date not null,
  to_date       date not null,
  reason        text,
  created_at    timestamptz not null default now()
);

create table if not exists holiday (
  day    date primary key,
  name   text not null,
  region text not null default 'IN'
);

create table if not exists org_config (
  key        text primary key,
  value      jsonb not null,
  updated_at timestamptz not null default now()
);

create table if not exists field_reveal_log (
  id         bigserial primary key,
  ts         timestamptz not null default now(),
  user_id    text not null,
  person_id  text not null,
  field      text not null,
  purpose    text not null,
  run_id     text
);
