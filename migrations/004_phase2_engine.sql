-- 004: Phase 2 engine additions. Parallel approver chains must see and act on their tasks; wait keys need an index.

drop policy if exists task_select on human_task;
create policy task_select on human_task for select using (
  app_has_any_role(array['system','hr_ops','hr_head','compliance'])
  or assignee_user_id = app_user_id() or requester_user_id = app_user_id() or subject_user_id = app_user_id()
  or chain @> jsonb_build_array(jsonb_build_object('user_id', app_user_id()))
  or exists (select 1 from approval a where a.task_id = human_task.task_id and a.approver_user_id = app_user_id()));
drop policy if exists task_write on human_task;
create policy task_write on human_task for all using (
  app_has_any_role(array['system','hr_ops','hr_head']) or assignee_user_id = app_user_id()
  or chain @> jsonb_build_array(jsonb_build_object('user_id', app_user_id())))
  with check (app_has_any_role(array['system','hr_ops','hr_head']) or assignee_user_id = app_user_id()
  or chain @> jsonb_build_array(jsonb_build_object('user_id', app_user_id())));

create index if not exists step_run_wait_event_idx on step_run(wait_event) where state = 'waiting';
create index if not exists step_run_wait_until_idx on step_run(wait_until) where state = 'waiting';
create index if not exists human_task_run_idx on human_task(run_id);
create index if not exists rule_evaluation_run_idx on rule_evaluation(run_id);
