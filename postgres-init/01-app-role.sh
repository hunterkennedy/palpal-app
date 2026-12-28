#!/bin/bash
# Fresh-volume Postgres init: create the least-privilege runtime app role.
#
# Runs once from /docker-entrypoint-initdb.d/ as the POSTGRES_USER owner after
# initdb. Creates/updates PALPAL_APP_USER (default: palpal_app) with LOGIN but
# no superuser/createdb/createrole, grants DML + sequence access on the public
# schema, and sets ALTER DEFAULT PRIVILEGES so tables/sequences created by
# future owner-run migrations are automatically usable by the app role.
#
# Existing volumes are handled by scripts/init-db-roles.sh instead.
set -euo pipefail

APP_USER="${PALPAL_APP_USER:-palpal_app}"
PASSWORD_FILE="${PALPAL_APP_PASSWORD_FILE:-/run/secrets/palpal_app_password}"

if [[ ! -r "$PASSWORD_FILE" ]]; then
  echo "Error: app role password file '$PASSWORD_FILE' is missing or unreadable" >&2
  exit 1
fi

APP_PASSWORD="$(tr -d '\r\n' < "$PASSWORD_FILE")"
if [[ -z "${APP_PASSWORD//[[:space:]]/}" ]]; then
  echo "Error: app role password file '$PASSWORD_FILE' is empty" >&2
  exit 1
fi

# Pass the password to psql via the environment and \getenv so it never appears
# in process arguments or in this script's stdout/stderr.
export PALPAL_APP_USER="$APP_USER"
export PALPAL_APP_PASSWORD="$APP_PASSWORD"

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --single-transaction --no-psqlrc --set=ON_ERROR_STOP=1 <<'SQL'
\getenv app_user PALPAL_APP_USER
\getenv app_password PALPAL_APP_PASSWORD

SELECT format('CREATE ROLE %I LOGIN', :'app_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec

SELECT format(
  'ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'app_user', :'app_password'
)
\gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), :'app_user')
\gexec

SELECT format('GRANT USAGE ON SCHEMA public TO %I', :'app_user')
\gexec
SELECT format('REVOKE CREATE ON SCHEMA public FROM %I', :'app_user')
\gexec
SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I', :'app_user')
\gexec
SELECT format('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO %I', :'app_user')
\gexec

SELECT format(
  'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
  :'app_user'
)
\gexec
SELECT format(
  'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO %I',
  :'app_user'
)
\gexec
SQL

echo "Initialized least-privilege app role '$APP_USER'"
