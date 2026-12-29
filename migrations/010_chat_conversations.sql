-- 010: chat conversations. Every chat message belongs to a conversation: one visit to Chat on the
-- web, or one stretch of messages on Slack or Teams. A conversation is active until the person
-- leaves the page, signs out, closes the tab or stays quiet for CHAT_IDLE_MINUTES; then it is
-- closed, appears under History, and a confirmation still waiting in it has expired.
create table if not exists chat_conversation (
  id              bigserial primary key,
  user_id         text not null,
  channel         text not null,
  title           text,
  started_at      timestamptz not null default now(),
  last_message_at timestamptz not null default now(),
  ended_at        timestamptz,
  status          text not null default 'active' check (status in ('active', 'closed'))
);
create index if not exists chat_conversation_user_idx on chat_conversation(user_id, last_message_at desc);
-- one active conversation per person and channel
create unique index if not exists chat_conversation_one_active_idx
  on chat_conversation(user_id, channel) where status = 'active';

alter table chat_message
  add column if not exists conversation_id bigint references chat_conversation(id) on delete set null;
create index if not exists chat_message_conversation_idx on chat_message(conversation_id, id);

-- the same row-level rule as chat_message: the system, or the person the conversation belongs to
alter table chat_conversation enable row level security;
drop policy if exists chat_conversation_all on chat_conversation;
create policy chat_conversation_all on chat_conversation for all
  using (app_has_role('system') or user_id = app_user_id())
  with check (app_has_role('system') or user_id = app_user_id());

-- Backfill: messages that predate conversations are grouped per person and channel and split
-- where more than 30 minutes passed between two messages; each group becomes a closed
-- conversation titled with its first message from the person. Safe to run again: only messages
-- without a conversation are touched. Returns the number of messages assigned.
create or replace function chat_backfill_conversations() returns integer
language plpgsql as $$
declare
  assigned integer := 0;
begin
  with ordered as (
    select id, user_id, channel, direction, text, created_at,
           lag(created_at) over (partition by user_id, channel order by created_at, id) as prev_at
      from chat_message
     where conversation_id is null
  ), marked as (
    select *,
           case when prev_at is null or created_at - prev_at > interval '30 minutes' then 1 else 0 end as starts
      from ordered
  ), grouped as (
    select *,
           sum(starts) over (partition by user_id, channel order by created_at, id rows unbounded preceding) as grp
      from marked
  ), convs as (
    insert into chat_conversation(user_id, channel, title, started_at, last_message_at, ended_at, status)
    select user_id, channel,
           left((array_agg(text order by created_at, id) filter (where direction = 'in'))[1], 60),
           min(created_at), max(created_at), max(created_at), 'closed'
      from grouped
     group by user_id, channel, grp
    returning id, user_id, channel, started_at, last_message_at
  )
  update chat_message m
     set conversation_id = c.id
    from convs c
   where m.conversation_id is null
     and m.user_id = c.user_id and m.channel = c.channel
     and m.created_at between c.started_at and c.last_message_at;
  get diagnostics assigned = row_count;
  return assigned;
end
$$;
select chat_backfill_conversations();
