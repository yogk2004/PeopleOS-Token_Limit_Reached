-- Runs after every migration batch (idempotent). The app role gets DML on everything, never DDL.
grant usage on schema public, vault to peopleos_app;
grant select, insert, update, delete on all tables in schema public to peopleos_app;
grant select, insert, update, delete on all tables in schema vault to peopleos_app;
grant usage, select on all sequences in schema public to peopleos_app;
grant usage, select on all sequences in schema vault to peopleos_app;
-- Append-only: the app role can never update or delete audit rows (the trigger covers everyone else).
revoke update, delete on audit_event from peopleos_app;
revoke update, delete on reserved_action from peopleos_app;
revoke update, delete on approval from peopleos_app;
revoke delete on schema_migrations from peopleos_app;
