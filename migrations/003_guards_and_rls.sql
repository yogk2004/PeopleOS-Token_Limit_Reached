-- 003: database guards (layer 3 of reserved enforcement, append-only audit, delegation) and
-- row-level security. Helper functions are SECURITY DEFINER (owned by the superuser) so they can
-- look up org data without recursing into the policies they support.

-- ---------- principal helpers ----------
create or replace function app_user_id() returns text language sql stable as
$$ select coalesce(nullif(current_setting('app.user_id', true), ''), '') $$;

create or replace function app_emp_id() returns text language sql stable as
$$ select coalesce(nullif(current_setting('app.emp_id', true), ''), '') $$;

create or replace function app_roles() returns text[] language sql stable as
$$ select string_to_array(coalesce(current_setting('app.roles', true), ''), ',') $$;

create or replace function app_has_role(r text) returns boolean language sql stable as
$$ select r = any(app_roles()) $$;

create or replace function app_has_any_role(rs text[]) returns boolean language sql stable as
$$ select app_roles() && rs $$;

create or replace function app_owns_person(pid text) returns boolean
language sql stable security definer set search_path = public as
$$ select exists (select 1 from employment e where e.person_id = pid and e.emp_id = app_emp_id())
       or exists (select 1 from user_account u where u.user_id = app_user_id() and u.person_id = pid) $$;

create or replace function app_manages_emp(target_emp text) returns boolean
language sql stable security definer set search_path = public as
$$ select app_emp_id() <> '' and exists (
     select 1 from employment e where e.emp_id = target_emp and e.valid_to is null
       and e.manager_emp_id = app_emp_id()) $$;

create or replace function app_manages_person(pid text) returns boolean
language sql stable security definer set search_path = public as
$$ select app_emp_id() <> '' and exists (
     select 1 from employment e where e.person_id = pid and e.valid_to is null
       and e.manager_emp_id = app_emp_id()) $$;

create or replace function app_is_human(uid text) returns boolean
language sql stable security definer set search_path = public as
$$ select exists (select 1 from user_account u where u.user_id = uid and u.kind = 'human' and u.active) $$;

-- ---------- append-only audit ----------
create or replace function raise_append_only() returns trigger language plpgsql as $$
begin
  raise exception 'audit_event is append-only (attempted %)', tg_op using errcode = 'P0001';
end $$;
drop trigger if exists audit_event_append_only on audit_event;
create trigger audit_event_append_only
  before update or delete on audit_event for each row execute function raise_append_only();

-- ---------- approvals must be human, step-up verified for reserved decisions, SoD ----------
create or replace function approval_guard() returns trigger language plpgsql security definer
set search_path = public as $$
declare t human_task%rowtype;
begin
  if not app_is_human(new.approver_user_id) then
    raise exception 'approval rejected: approver % is not an active human principal (layer 3)', new.approver_user_id;
  end if;
  select * into t from human_task where task_id = new.task_id;
  if t.task_id is null then
    raise exception 'approval rejected: unknown task %', new.task_id;
  end if;
  if t.decision_id is not null and not new.step_up_verified then
    raise exception 'approval rejected: reserved decision % needs step-up re-authentication (layer 3)', t.decision_id;
  end if;
  if not t.sod_exempt then
    if t.subject_user_id is not null and t.subject_user_id = new.approver_user_id then
      raise exception 'approval rejected: approver cannot be the subject (separation of duties)';
    end if;
    if t.requester_user_id is not null and t.requester_user_id = new.approver_user_id
       and t.decision_id is not null then
      raise exception 'approval rejected: approver cannot be the requester (separation of duties)';
    end if;
  end if;
  return new;
end $$;
drop trigger if exists approval_guard_trg on approval;
create trigger approval_guard_trg before insert on approval for each row execute function approval_guard();

-- Two-person decisions need two distinct approvers.
create or replace function approval_distinct_guard() returns trigger language plpgsql security definer
set search_path = public as $$
begin
  if exists (select 1 from approval a where a.task_id = new.task_id and a.approver_user_id = new.approver_user_id
             and a.decision = 'approved' and new.decision = 'approved') then
    raise exception 'approval rejected: % already approved task % (two-person rule)', new.approver_user_id, new.task_id;
  end if;
  return new;
end $$;
drop trigger if exists approval_distinct_trg on approval;
create trigger approval_distinct_trg before insert on approval for each row execute function approval_distinct_guard();

-- ---------- human_task: reserved tasks can only be decided by humans ----------
create or replace function human_task_guard() returns trigger language plpgsql security definer
set search_path = public as $$
begin
  if new.status in ('approved','rejected') and (old.status is distinct from new.status) then
    if new.decided_by_user_id is null or not app_is_human(new.decided_by_user_id) then
      raise exception 'task % cannot be decided by a non-human principal (layer 3)', new.task_id;
    end if;
    if new.status = 'approved' and new.decision_id is not null then
      if not exists (select 1 from approval a where a.task_id = new.task_id
                     and a.approver_user_id = new.decided_by_user_id and a.decision = 'approved'
                     and a.step_up_verified) then
        raise exception 'reserved task % approved without a step-up verified approval row (layer 3)', new.task_id;
      end if;
    end if;
  end if;
  new.updated_at := now();
  return new;
end $$;
drop trigger if exists human_task_guard_trg on human_task;
create trigger human_task_guard_trg before update on human_task for each row execute function human_task_guard();

-- ---------- reserved_action: the only way a reserved effect may be recorded ----------
create or replace function reserved_action_guard() returns trigger language plpgsql security definer
set search_path = public as $$
declare t human_task%rowtype; a approval%rowtype;
begin
  if not app_is_human(new.approved_by) then
    raise exception 'reserved action % refused: approved_by % is not a human (layer 3)', new.action, new.approved_by;
  end if;
  select * into t from human_task where task_id = new.task_id;
  if t.task_id is null or t.status <> 'approved' or t.decision_id is distinct from new.decision_id then
    raise exception 'reserved action % refused: task % is not an approved task for decision % (layer 3)',
      new.action, new.task_id, new.decision_id;
  end if;
  select * into a from approval where approval_id = new.approval_id;
  if a.approval_id is null or a.task_id <> new.task_id or a.approver_user_id <> new.approved_by
     or a.decision <> 'approved' or not a.step_up_verified then
    raise exception 'reserved action % refused: no matching step-up verified approval (layer 3)', new.action;
  end if;
  return new;
end $$;
drop trigger if exists reserved_action_guard_trg on reserved_action;
create trigger reserved_action_guard_trg before insert on reserved_action for each row execute function reserved_action_guard();

create or replace function raise_immutable() returns trigger language plpgsql as $$
begin
  raise exception '% is immutable (attempted %)', tg_table_name, tg_op;
end $$;
drop trigger if exists reserved_action_immutable on reserved_action;
create trigger reserved_action_immutable before update or delete on reserved_action
  for each row execute function raise_immutable();
drop trigger if exists approval_immutable on approval;
create trigger approval_immutable before update or delete on approval
  for each row execute function raise_immutable();

-- Packs call this from their own triggers to demand a recorded reserved action.
create or replace function kernel_require_reserved(p_action text, p_subject_type text, p_subject_id text)
returns void language plpgsql stable security definer set search_path = public as $$
begin
  if not exists (select 1 from reserved_action r where r.action = p_action
                 and r.subject_type = p_subject_type and r.subject_id = p_subject_id) then
    raise exception 'state change refused: % on % % needs a human-approved reserved action (layer 3)',
      p_action, p_subject_type, p_subject_id;
  end if;
end $$;

-- Employment: entering notice requires an accepted resignation by a human.
create or replace function employment_status_guard() returns trigger language plpgsql security definer
set search_path = public as $$
begin
  if tg_op = 'INSERT' and new.status = 'on_notice' then
    perform kernel_require_reserved('resignation.accept', 'employee', new.emp_id);
  elsif tg_op = 'UPDATE' and new.status = 'on_notice' and old.status is distinct from 'on_notice' then
    perform kernel_require_reserved('resignation.accept', 'employee', new.emp_id);
  end if;
  return new;
end $$;
drop trigger if exists employment_status_guard_trg on employment;
create trigger employment_status_guard_trg before insert or update on employment
  for each row execute function employment_status_guard();

-- Delegation to an agent is impossible by construction.
create or replace function delegation_guard() returns trigger language plpgsql security definer
set search_path = public as $$
begin
  if not app_is_human(new.to_user_id) then
    raise exception 'delegation refused: % is not a human principal', new.to_user_id;
  end if;
  if new.to_user_id = new.from_user_id then
    raise exception 'delegation refused: cannot delegate to yourself';
  end if;
  return new;
end $$;
drop trigger if exists delegation_guard_trg on delegation;
create trigger delegation_guard_trg before insert or update on delegation for each row execute function delegation_guard();

-- ---------- row-level security ----------
alter table person enable row level security;
alter table employment enable row level security;
alter table leave_ledger enable row level security;
alter table asset enable row level security;
alter table candidate enable row level security;
alter table human_task enable row level security;
alter table audit_event enable row level security;
alter table vault.complaint enable row level security;
alter table diversity_voluntary enable row level security;
alter table dsar_request enable row level security;
alter table notification enable row level security;
alter table chat_message enable row level security;

-- person
drop policy if exists person_select on person;
create policy person_select on person for select using (
  app_has_any_role(array['system','hr_ops','hr_head','compliance'])
  or app_owns_person(person_id) or app_manages_person(person_id));
drop policy if exists person_write on person;
create policy person_write on person for all using (app_has_any_role(array['system','hr_ops','hr_head']))
  with check (app_has_any_role(array['system','hr_ops','hr_head']));

-- employment
drop policy if exists employment_select on employment;
create policy employment_select on employment for select using (
  app_has_any_role(array['system','hr_ops','hr_head','compliance','finance_owner'])
  or emp_id = app_emp_id() or app_manages_emp(emp_id));
drop policy if exists employment_write on employment;
create policy employment_write on employment for all using (app_has_any_role(array['system','hr_ops','hr_head']))
  with check (app_has_any_role(array['system','hr_ops','hr_head']));

-- leave ledger
drop policy if exists leave_select on leave_ledger;
create policy leave_select on leave_ledger for select using (
  app_has_any_role(array['system','hr_ops','hr_head','compliance']) or emp_id = app_emp_id() or app_manages_emp(emp_id));
drop policy if exists leave_write on leave_ledger;
create policy leave_write on leave_ledger for all using (app_has_any_role(array['system','hr_ops','hr_head']))
  with check (app_has_any_role(array['system','hr_ops','hr_head']));

-- assets
drop policy if exists asset_select on asset;
create policy asset_select on asset for select using (
  app_has_any_role(array['system','hr_ops','hr_head','it_owner','admin_owner']) or emp_id = app_emp_id() or app_manages_emp(emp_id));
drop policy if exists asset_write on asset;
create policy asset_write on asset for all using (app_has_any_role(array['system','hr_ops','hr_head','it_owner']))
  with check (app_has_any_role(array['system','hr_ops','hr_head','it_owner']));

-- candidates
drop policy if exists candidate_select on candidate;
create policy candidate_select on candidate for select using (
  app_has_any_role(array['system','hr_ops','hr_head','recruiter'])
  or exists (select 1 from requisition r where r.req_id = candidate.req_id and r.hiring_manager_emp_id = app_emp_id())
  or app_user_id() = 'cand:' || cand_id);
drop policy if exists candidate_write on candidate;
create policy candidate_write on candidate for all using (app_has_any_role(array['system','hr_ops','hr_head','recruiter']))
  with check (app_has_any_role(array['system','hr_ops','hr_head','recruiter']));

-- human tasks: your own, or HR/system
drop policy if exists task_select on human_task;
create policy task_select on human_task for select using (
  app_has_any_role(array['system','hr_ops','hr_head','compliance'])
  or assignee_user_id = app_user_id() or requester_user_id = app_user_id() or subject_user_id = app_user_id()
  or exists (select 1 from approval a where a.task_id = human_task.task_id and a.approver_user_id = app_user_id()));
drop policy if exists task_write on human_task;
create policy task_write on human_task for all using (
  app_has_any_role(array['system','hr_ops','hr_head']) or assignee_user_id = app_user_id())
  with check (app_has_any_role(array['system','hr_ops','hr_head']) or assignee_user_id = app_user_id());

-- audit: HR head, compliance and system see everything; others see what concerns them
drop policy if exists audit_select on audit_event;
create policy audit_select on audit_event for select using (
  app_has_any_role(array['system','hr_head','compliance','hr_ops'])
  or actor_id = app_user_id() or acting_for = app_user_id() or subject_id = app_emp_id());
drop policy if exists audit_insert on audit_event;
create policy audit_insert on audit_event for insert with check (true);

-- complaints: ICC only (system may route/insert)
drop policy if exists complaint_select on vault.complaint;
create policy complaint_select on vault.complaint for select using (app_has_role('icc'));
drop policy if exists complaint_insert on vault.complaint;
create policy complaint_insert on vault.complaint for insert with check (app_has_any_role(array['system','icc']));
drop policy if exists complaint_update on vault.complaint;
create policy complaint_update on vault.complaint for update using (app_has_role('icc'));

-- diversity data: only the adverse-impact report (compliance / hr_head / system)
drop policy if exists diversity_all on diversity_voluntary;
create policy diversity_all on diversity_voluntary for all using (app_has_any_role(array['system','hr_head','compliance']))
  with check (app_has_any_role(array['system','hr_head','compliance']));

-- DSAR: own requests, compliance, HR
drop policy if exists dsar_all on dsar_request;
create policy dsar_all on dsar_request for all using (
  app_has_any_role(array['system','hr_ops','hr_head','compliance']) or app_owns_person(person_id))
  with check (app_has_any_role(array['system','hr_ops','hr_head','compliance']) or app_owns_person(person_id));

-- notifications and chat history: own rows (system writes)
drop policy if exists notification_all on notification;
create policy notification_all on notification for all using (app_has_role('system') or user_id = app_user_id())
  with check (app_has_role('system') or user_id = app_user_id());
drop policy if exists chat_all on chat_message;
create policy chat_all on chat_message for all using (app_has_role('system') or user_id = app_user_id())
  with check (app_has_role('system') or user_id = app_user_id());
