#!/usr/bin/env bash
# Create/refresh the untracked ./secrets/ directory used by Compose secret
# mounts, sourcing values from .env when present and generating strong random
# values for missing required secrets.
#
# Usage:
#   scripts/init-secrets.sh [--env-file PATH] [--secrets-dir DIR] [--dry-run]
#
# Idempotent: existing non-empty secret files are kept (never overwritten), new
# files are written mode 0600 inside a mode 0700 directory, and secret values
# are never printed to stdout/stderr.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="${ENV_FILE:-$REPO_ROOT/.env}"
SECRETS_DIR="${SECRETS_DIR:-$REPO_ROOT/secrets}"
DRY_RUN=0
POSITIONAL_SEEN=0

usage() {
  cat <<'EOF'
Usage: scripts/init-secrets.sh [options] [ENV_FILE]

Creates ./secrets/ (mode 0700) with one mode-0600 file per Compose secret.
Existing non-empty files are kept; missing files are populated from .env (or
generated with `openssl rand -hex 32` when no usable value exists).

Options:
  --env-file PATH      Read source values from PATH (default: .env)
  --secrets-dir DIR    Write secret files to DIR (default: ./secrets)
  --dry-run            Show create/keep actions without modifying files
  -h, --help           Show this help

Recognized .env keys: POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB,
PALPAL_APP_USER, PALPAL_APP_PASSWORD, CONDUCTOR_ADMIN_KEY, BLURB_API_KEY,
JWT_SECRET, SOURCE_URL_ENCRYPTION_KEY, ADMIN_PASSWORD_HASH, ADMIN_PASSWORD,
B2_ENDPOINT_URL, B2_KEY_ID, B2_APP_KEY, B2_BUCKET, POSTGRES_HOST,
POSTGRES_PORT.

Notes:
  - DATABASE_URL and MIGRATION_DATABASE_URL secret files are generated from the
    app/owner credentials (the runtime app role vs the migration owner role),
    not copied from .env.
  - ADMIN_PASSWORD_HASH is copied when provided. If only ADMIN_PASSWORD is
    provided, a scrypt hash is derived from it with node and stored in
    secrets/admin_password_hash; the plaintext is never stored as a secret file.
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
    --dry-run)
      DRY_RUN=1
      shift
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
      # Treat a single positional argument as the env file.
      POSITIONAL_SEEN=1
      ENV_FILE="$1"
      shift
      ;;
  esac
done

if [[ "$DRY_RUN" -eq 0 ]]; then
  if ! command -v openssl >/dev/null 2>&1; then
    echo "Error: openssl is required to generate missing secrets" >&2
    exit 1
  fi
  umask 077
  mkdir -p -- "$SECRETS_DIR"
  chmod 700 -- "$SECRETS_DIR"
fi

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

is_usable_secret() {
  local value="$1" cleaned
  [[ -n "$value" ]] || return 1
  cleaned="$(printf '%s' "$value" | tr '[:upper:]' '[:lower:]')"
  cleaned="${cleaned#"${cleaned%%[![:space:]]*}"}"
  cleaned="${cleaned%"${cleaned##*[![:space:]]}"}"
  [[ -n "$cleaned" ]] || return 1
  case "$cleaned" in
    changeme|admin|password|secret|test|dev|example) return 1 ;;
    changeme*|change-me*|change_me*|replace-*|replace_*|your-*|your_*|example*|placeholder*) return 1 ;;
  esac
  return 0
}

generate_secret() {
  openssl rand -hex 32
}

existing_file_value() {
  local path="$SECRETS_DIR/$1"
  if [[ -s "$path" ]]; then
    cat -- "$path"
  fi
}

write_secret_file() {
  local name="$1" value="$2"
  local path="$SECRETS_DIR/$name"
  local action="create"

  if [[ -f "$path" ]]; then
    if [[ -s "$path" || -z "$value" ]]; then
      action="keep"
    else
      action="update"
    fi
  fi

  if [[ "$action" == "keep" ]]; then
    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "keep    secrets/$name"
    else
      chmod 600 -- "$path"
      echo "keep    secrets/$name"
    fi
    return 0
  fi

  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "would $action secrets/$name"
    return 0
  fi

  local tmp
  tmp="$(mktemp "$SECRETS_DIR/.${name}.XXXXXX")"
  if [[ -n "$value" ]]; then
    printf '%s\n' "$value" > "$tmp"
  else
    : > "$tmp"
  fi
  chmod 600 -- "$tmp"
  mv -f -- "$tmp" "$path"
  echo "$action  secrets/$name"
}

# Resolve a primary secret from an existing file, else a usable source value,
# else a freshly generated random value.
resolve_primary_secret() {
  local name="$1" env_key="$2" mode="${3:-generate}"
  local existing candidate value
  existing="$(existing_file_value "$name")"
  if [[ -n "$existing" ]]; then
    printf '%s' "$existing"
    return 0
  fi
  candidate="$(source_value "$env_key")"
  if [[ "$mode" == "copy" ]]; then
    if [[ -n "$candidate" ]] && is_usable_secret "$candidate"; then
      value="$candidate"
    else
      value=""
    fi
  else
    if is_usable_secret "$candidate"; then
      value="$candidate"
    else
      value="$(generate_secret)"
    fi
  fi
  printf '%s' "$value"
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

derive_admin_password_hash() {
  local password="$1"
  if ! command -v node >/dev/null 2>&1; then
    return 1
  fi
  printf '%s' "$password" | node -e '
const { randomBytes, scryptSync } = require("node:crypto");
const N = 16384;
const R = 8;
const P = 1;
const KEY_LENGTH = 64;
let input = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
  input += chunk;
});
process.stdin.on("end", () => {
  const salt = randomBytes(16);
  const hash = scryptSync(input.normalize("NFKC"), salt, KEY_LENGTH, {
    N,
    r: R,
    p: P,
    maxmem: 256 * 1024 * 1024,
  });
  const b64u = (value) => value.toString("base64url");
  process.stdout.write(
    `scrypt:${N}:${R}:${P}:${b64u(salt)}:${b64u(hash)}`,
  );
});
'
}

# Non-secret connection topology (matches the Compose service name/port).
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

postgres_password="$(resolve_primary_secret postgres_password POSTGRES_PASSWORD generate)"
palpal_app_password="$(resolve_primary_secret palpal_app_password PALPAL_APP_PASSWORD generate)"
conductor_admin_key="$(resolve_primary_secret conductor_admin_key CONDUCTOR_ADMIN_KEY generate)"
blurb_api_key="$(resolve_primary_secret blurb_api_key BLURB_API_KEY generate)"
jwt_secret="$(resolve_primary_secret jwt_secret JWT_SECRET generate)"
source_url_encryption_key="$(resolve_primary_secret source_url_encryption_key SOURCE_URL_ENCRYPTION_KEY generate)"
admin_password_hash="$(resolve_primary_secret admin_password_hash ADMIN_PASSWORD_HASH copy)"
if [[ -z "$admin_password_hash" ]]; then
  admin_password_bootstrap="$(source_value ADMIN_PASSWORD)"
  if is_usable_secret "$admin_password_bootstrap"; then
    admin_password_hash="$(derive_admin_password_hash "$admin_password_bootstrap" || true)"
    if [[ -z "$admin_password_hash" ]]; then
      echo "Error: could not derive ADMIN_PASSWORD_HASH from ADMIN_PASSWORD (node is required)." >&2
    fi
  fi
fi
unset admin_password_bootstrap

b2_endpoint_url="$(existing_file_value b2_endpoint_url)"
if [[ -z "$b2_endpoint_url" ]]; then
  b2_endpoint_url="$(source_value B2_ENDPOINT_URL)"
fi

b2_key_id="$(resolve_primary_secret b2_key_id B2_KEY_ID copy)"
b2_app_key="$(resolve_primary_secret b2_app_key B2_APP_KEY copy)"
b2_bucket="$(resolve_primary_secret b2_bucket B2_BUCKET copy)"

write_secret_file postgres_password "$postgres_password"
write_secret_file palpal_app_password "$palpal_app_password"
write_secret_file conductor_admin_key "$conductor_admin_key"
write_secret_file blurb_api_key "$blurb_api_key"
write_secret_file jwt_secret "$jwt_secret"
write_secret_file source_url_encryption_key "$source_url_encryption_key"
write_secret_file admin_password_hash "$admin_password_hash"
write_secret_file b2_endpoint_url "$b2_endpoint_url"
write_secret_file b2_key_id "$b2_key_id"
write_secret_file b2_app_key "$b2_app_key"
write_secret_file b2_bucket "$b2_bucket"

# Derived DSNs: runtime app role vs owner migration role. Existing non-empty
# DSN files are kept; scripts/init-db-roles.sh rewrites them from current
# credentials when roles/passwords change.
existing_database_url="$(existing_file_value database_url)"
if [[ -n "$existing_database_url" ]]; then
  database_url="$existing_database_url"
else
  database_url="$(build_dsn "$PALPAL_APP_USER_VALUE" "$palpal_app_password" "$POSTGRES_DB_VALUE" "$POSTGRES_HOST_VALUE" "$POSTGRES_PORT_VALUE")"
fi
existing_migration_url="$(existing_file_value migration_database_url)"
if [[ -n "$existing_migration_url" ]]; then
  migration_database_url="$existing_migration_url"
else
  migration_database_url="$(build_dsn "$POSTGRES_USER_VALUE" "$postgres_password" "$POSTGRES_DB_VALUE" "$POSTGRES_HOST_VALUE" "$POSTGRES_PORT_VALUE")"
fi

write_secret_file database_url "$database_url"
write_secret_file migration_database_url "$migration_database_url"

if [[ -z "$admin_password_hash" ]]; then
  echo "Warning: no usable ADMIN_PASSWORD_HASH or ADMIN_PASSWORD provided; secrets/admin_password_hash is empty and admin login will fail until you set ADMIN_PASSWORD_HASH (or ADMIN_PASSWORD) and rerun init-secrets.sh." >&2
fi

obsolete_admin_password="$SECRETS_DIR/admin_password"
if [[ -e "$obsolete_admin_password" || -L "$obsolete_admin_password" ]]; then
  if [[ ! -s "$obsolete_admin_password" ]]; then
    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "would remove obsolete empty secrets/admin_password"
    else
      rm -f -- "$obsolete_admin_password"
      echo "removed obsolete empty secrets/admin_password"
    fi
  else
    echo "Warning: secrets/admin_password is obsolete (plaintext fallback removed) and unused; delete it after verifying ADMIN_PASSWORD_HASH login." >&2
  fi
fi

if [[ -z "$b2_key_id" || -z "$b2_app_key" || -z "$b2_bucket" ]]; then
  echo "Note: B2 credentials are not configured; set B2_DISABLED=true for local/testing or populate B2_* and rerun." >&2
fi

echo "Secrets ready in $SECRETS_DIR (directory mode 700, files mode 600)."
