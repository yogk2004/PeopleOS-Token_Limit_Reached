-- 005: the audit chain head must be read with full visibility, whatever the caller's row-level
-- security context. Otherwise an append made inside an employee's transaction would chain onto
-- the last row *that employee can see* and break the chain for everyone.
create or replace function audit_head() returns table(seq bigint, hash text)
language sql stable security definer set search_path = public as $$
  select seq, hash from audit_event order by seq desc limit 1
$$;
grant execute on function audit_head() to public;
