#!/usr/bin/env bash
# Provision/repair the least-privilege runtime Postgres role on an existing
# volume and (re)generate the app/migration DSN secret files.
#
# Usage:
#   scripts/init-db-roles.sh [--env-file PATH] [--secrets-dir DIR] [--container NAME]
#
# Safe to rerun. Runs SQL as the container's owner role over the local Unix
# socket (no owner password needed on the host) and never prints passwords.
# Fresh volumes get the same role automatically from postgres-init/01-app-role.sh.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="${ENV_FILE:-$REPO_ROOT/.env}"
SECRETS_DIR="${SECRETS_DIR:-$REPO_ROOT/secrets}"
CONTAINER="${POSTGRES_CONTAINER:-palpal-postgres}"
POSITIONAL_SEEN=0

usage() {
  cat <<'EOF'
Usage: scripts/init-db-roles.sh [options] [ENV_FILE]

Creates or updates the runtime app role (default: palpal_app) in the running
Postgres container, grants least-privilege DML/sequence access on schema
public (plus ALTER DEFAULT PRIVILEGES for future migrations), and rewrites:
  secrets/database_url            (app role runtime DSN)
  secrets/migration_database_url  (owner role migration DSN)

Options:
  --env-file PATH       Read non-secret topology/credentials source from PATH (default: .env)
  --secrets-dir DIR     Secret files directory (default: ./secrets)
  --container NAME      Postgres container name (default: palpal-postgres)
  -h, --help            Show this help

Environment overrides: POSTGRES_CONTAINER, CONTAINER_RUNTIME (podman|docker).
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file)
      [[ $# -ge 2 ]] || { echo "Error: --env-file requires a path" >&2; exit 2; }
      ENV_FILE="$2"
      shift 2
      ;;
    --secrets-dir)
      [[ $# -ge 2 ]] || { echo "Error: --secrets-dir requires a path" >&2; exit 2; }
      SECRETS_DIR="$2"
      shift 2
      ;;
    --container)
      [[ $# -ge 2 ]] || { echo "Error: --container requires a name" >&2; exit 2; }
      CONTAINER="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "Error: unknown option '$1'" >&2
      usage >&2
      exit 2
      ;;
    *)
      if [[ "$POSITIONAL_SEEN" -eq 1 ]]; then
        echo "Error: unexpected argument '$1'" >&2
        exit 2
      fi
      POSITIONAL_SEEN=1
      ENV_FILE="$1"
      shift
      ;;
  esac
done

if [[ -n "${CONTAINER_RUNTIME:-}" ]]; then
  RUNTIME="$CONTAINER_RUNTIME"
elif command -v podman >/dev/null 2>&1; then
  RUNTIME="podman"
elif command -v docker >/dev/null 2>&1; then
  RUNTIME="docker"
else
  echo "Error: neither podman nor docker found in PATH" >&2
  exit 1
fi

# Ensure secret files exist (idempotent; also fixes permissions).
"$SCRIPT_DIR/init-secrets.sh" --env-file "$ENV_FILE" --secrets-dir "$SECRETS_DIR"

read_env_value() {
  local key="$1" file="$2"
  local line result="" k v
  [[ -f "$file" ]] || return 0
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%$'\r'}"
    [[ "$line" =~ ^[[:space:]]*# ]] && continue
    [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] || continue
    k="${BASH_REMATCH[2]}"
    if [[ "$k" == "$key" ]]; then
      v="${BASH_REMATCH[3]}"
      if [[ "$v" =~ ^\"(.*)\"$ ]]; then
        v="${BASH_REMATCH[1]}"
      elif [[ "$v" =~ ^\'(.*)\'$ ]]; then
        v="${BASH_REMATCH[1]}"
      fi
      result="$v"
    fi
  done < "$file"
  printf '%s' "$result"
}

source_value() {
  local key="$1"
  if [[ -n "${!key:-}" ]]; then
    printf '%s' "${!key}"
  else
    read_env_value "$key" "$ENV_FILE"
  fi
}

urlencode() {
  local value="$1"
  if command -v python3 >/dev/null 2>&1; then
    printf '%s' "$value" | python3 -c 'import sys, urllib.parse; sys.stdout.write(urllib.parse.quote(sys.stdin.read(), safe=""))'
  else
    local out="" i c
    for ((i = 0; i < ${#value}; i++)); do
      c="${value:i:1}"
      case "$c" in
        [a-zA-Z0-9.~_-]) out+="$c" ;;
        *) out+="$(printf '%%%02X' "'$c")" ;;
      esac
    done
    printf '%s' "$out"
  fi
}

build_dsn() {
  local user="$1" password="$2" db="$3" host="$4" port="$5"
  local enc_user enc_pass enc_db
  enc_user="$(urlencode "$user")"
  enc_pass="$(urlencode "$password")"
  enc_db="$(urlencode "$db")"
  printf 'postgresql://%s:%s@%s:%s/%s' "$enc_user" "$enc_pass" "$host" "$port" "$enc_db"
}

write_secret_file() {
  local name="$1" value="$2"
  local tmp
  umask 077
  tmp="$(mktemp "$SECRETS_DIR/.${name}.XXXXXX")"
  printf '%s\n' "$value" > "$tmp"
  chmod 600 -- "$tmp"
  mv -f -- "$tmp" "$SECRETS_DIR/$name"
  echo "wrote   secrets/$name"
}

POSTGRES_USER_VALUE="$(source_value POSTGRES_USER)"
POSTGRES_DB_VALUE="$(source_value POSTGRES_DB)"
POSTGRES_HOST_VALUE="$(source_value POSTGRES_HOST)"
POSTGRES_PORT_VALUE="$(source_value POSTGRES_PORT)"
PALPAL_APP_USER_VALUE="$(source_value PALPAL_APP_USER)"
POSTGRES_USER_VALUE="${POSTGRES_USER_VALUE:-palpal}"
POSTGRES_DB_VALUE="${POSTGRES_DB_VALUE:-palpal}"
POSTGRES_HOST_VALUE="${POSTGRES_HOST_VALUE:-postgres}"
POSTGRES_PORT_VALUE="${POSTGRES_PORT_VALUE:-5432}"
PALPAL_APP_USER_VALUE="${PALPAL_APP_USER_VALUE:-palpal_app}"

if [[ ! "$PALPAL_APP_USER_VALUE" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
  echo "Error: PALPAL_APP_USER must be a simple SQL identifier" >&2
  exit 2
fi
APP_USER_LC="${PALPAL_APP_USER_VALUE,,}"
OWNER_USER_LC="${POSTGRES_USER_VALUE,,}"
if [[ "$APP_USER_LC" == "$OWNER_USER_LC" || "$APP_USER_LC" == "postgres" || "$APP_USER_LC" == pg_* ]]; then
  echo "Error: PALPAL_APP_USER must not be the owner/postgres or a pg_* role" >&2
  exit 2
fi

if [[ ! -s "$SECRETS_DIR/palpal_app_password" ]]; then
  echo "Error: app role password secret '$SECRETS_DIR/palpal_app_password' is missing" >&2
  exit 1
fi
APP_PASSWORD="$(cat -- "$SECRETS_DIR/palpal_app_password")"
APP_PASSWORD="${APP_PASSWORD%$'\r'}"
APP_PASSWORD="${APP_PASSWORD%$'\n'}"
if [[ -z "${APP_PASSWORD//[[:space:]]/}" ]]; then
  echo "Error: app role password secret is empty" >&2
  exit 1
fi

if [[ ! -s "$SECRETS_DIR/postgres_password" ]]; then
  echo "Error: owner password secret '$SECRETS_DIR/postgres_password' is missing" >&2
  exit 1
fi
OWNER_PASSWORD="$(cat -- "$SECRETS_DIR/postgres_password")"
OWNER_PASSWORD="${OWNER_PASSWORD%$'\r'}"
OWNER_PASSWORD="${OWNER_PASSWORD%$'\n'}"
if [[ -z "${OWNER_PASSWORD//[[:space:]]/}" ]]; then
  echo "Error: owner password secret is empty" >&2
  exit 1
fi

if [[ "$("$RUNTIME" inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)" != "true" ]]; then
  echo "Error: container '$CONTAINER' is not running; start postgres first" >&2
  exit 1
fi

# Dollar-quote the password so any characters are safely embedded in the SQL
# sent over stdin to psql inside the container (never in argv or shell logs).
TAG="palpal_pw_$(openssl rand -hex 12)"
while [[ "$APP_PASSWORD" == *"$TAG"* ]]; do
  TAG="palpal_pw_$(openssl rand -hex 12)"
done

SQL="$(cat <<SQL
SELECT format('CREATE ROLE %I LOGIN', :'app_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\\gexec
SELECT format(
  'ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',
  :'app_user', \$TAG\$$APP_PASSWORD\$TAG\$
)
\\gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), :'app_user')
\\gexec
SELECT format('REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC', current_database())
\\gexec
SELECT format('REVOKE TEMPORARY ON DATABASE %I FROM %I', current_database(), :'app_user')
\\gexec
SELECT format('GRANT USAGE ON SCHEMA public TO %I', :'app_user')
\\gexec
SELECT format('REVOKE CREATE ON SCHEMA public FROM %I', :'app_user')
\\gexec
SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I', :'app_user')
\\gexec
SELECT format('GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO %I', :'app_user')
\\gexec
SELECT format('REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLE schema_migrations FROM %I', :'app_user')
WHERE to_regclass('public.schema_migrations') IS NOT NULL
\\gexec
SELECT format('GRANT SELECT ON TABLE schema_migrations TO %I', :'app_user')
WHERE to_regclass('public.schema_migrations') IS NOT NULL
\\gexec
SELECT format('REVOKE DELETE, TRUNCATE ON TABLE admin_audit FROM %I', :'app_user')
WHERE to_regclass('public.admin_audit') IS NOT NULL
\\gexec
SELECT format('GRANT SELECT, INSERT, UPDATE ON TABLE admin_audit TO %I', :'app_user')
WHERE to_regclass('public.admin_audit') IS NOT NULL
\\gexec
SELECT format(
  'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
  :'app_user'
)
\\gexec
SELECT format(
  'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO %I',
  :'app_user'
)
\\gexec
SQL
)"

printf '%s\n' "$SQL" | "$RUNTIME" exec -i "$CONTAINER" \
  psql --username "$POSTGRES_USER_VALUE" --dbname "$POSTGRES_DB_VALUE" \
  --no-psqlrc --set=ON_ERROR_STOP=1 --single-transaction \
  --set=app_user="$PALPAL_APP_USER_VALUE" >/dev/null

# Verify the role exists with the expected least-privilege attributes.
ROLE_CHECK="$("$RUNTIME" exec "$CONTAINER" \
  psql --username "$POSTGRES_USER_VALUE" --dbname "$POSTGRES_DB_VALUE" \
  --no-psqlrc -At -v ON_ERROR_STOP=1 \
  -c "SELECT rolcanlogin || ':' || rolsuper || ':' || rolcreatedb || ':' || rolcreaterole FROM pg_roles WHERE rolname = '$PALPAL_APP_USER_VALUE'")"
if [[ "$ROLE_CHECK" != "true:false:false:false" ]]; then
  echo "Error: app role '$PALPAL_APP_USER_VALUE' verification failed" >&2
  exit 1
fi

write_secret_file database_url \
  "$(build_dsn "$PALPAL_APP_USER_VALUE" "$APP_PASSWORD" "$POSTGRES_DB_VALUE" "$POSTGRES_HOST_VALUE" "$POSTGRES_PORT_VALUE")"
write_secret_file migration_database_url \
  "$(build_dsn "$POSTGRES_USER_VALUE" "$OWNER_PASSWORD" "$POSTGRES_DB_VALUE" "$POSTGRES_HOST_VALUE" "$POSTGRES_PORT_VALUE")"

echo "App role '$PALPAL_APP_USER_VALUE' ensured and DSN secret files updated."
