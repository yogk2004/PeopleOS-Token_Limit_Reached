#!/bin/bash
# Runs once when the Postgres volume is first created.
# Creates the non-superuser application role so that row-level security applies to the API and worker.
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
  DO \$\$
  BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'peopleos_app') THEN
      CREATE ROLE peopleos_app LOGIN PASSWORD '${POSTGRES_APP_PASSWORD}' NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
  END
  \$\$;
  CREATE EXTENSION IF NOT EXISTS vector;
  GRANT CONNECT ON DATABASE "$POSTGRES_DB" TO peopleos_app;
EOSQL
