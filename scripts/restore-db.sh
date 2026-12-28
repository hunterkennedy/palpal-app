#!/usr/bin/env bash
# Restore a palpal encrypted database backup into the running Postgres container.
#
# Usage:
#   scripts/restore-db.sh --database DB [--container NAME] [--key-file FILE] [--create] [--force] BACKUP_FILE
#
# Options:
#   --database DB      Target database (required; strict identifier: A-Za-z_ then
#                      A-Za-z0-9_, 1-63 chars; reserved names refused)
#   --container NAME   Postgres container (default: palpal-postgres)
#   --key-file FILE    Encryption key file (default: $BACKUP_ENCRYPTION_KEY_FILE or
#                      ${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key)
#   --create           Create the target database if it does not exist
#   --force            Allow restoring into a database that already has objects;
#                      without this flag a non-empty target is refused
#
# Environment:
#   CONTAINER_RUNTIME  Container runtime (default: podman)
#
# The backup is authenticated and gzip-validated before the target database is
# created or modified. Decryption and decompression stream into psql inside a
# single transaction; no plaintext temporary file is written.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CRYPT_SCRIPT="${SCRIPT_DIR}/backup-crypt.mjs"

RUNTIME="${CONTAINER_RUNTIME:-podman}"
CONTAINER="${POSTGRES_CONTAINER:-palpal-postgres}"
DATABASE=""
KEY_FILE="${BACKUP_ENCRYPTION_KEY_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key}"
CREATE_DB=0
FORCE=0
BACKUP_FILE=""

usage() {
  echo "Usage: $0 --database DB [--container NAME] [--key-file FILE] [--create] [--force] BACKUP_FILE" >&2
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --container)
      [[ $# -ge 2 ]] || { echo "Error: missing value for --container" >&2; usage; }
      CONTAINER="$2"; shift 2 ;;
    --database)
      [[ $# -ge 2 ]] || { echo "Error: missing value for --database" >&2; usage; }
      DATABASE="$2"; shift 2 ;;
    --key-file)
      [[ $# -ge 2 ]] || { echo "Error: missing value for --key-file" >&2; usage; }
      KEY_FILE="$2"; shift 2 ;;
    --create) CREATE_DB=1; shift ;;
    --force) FORCE=1; shift ;;
    -h|--help) usage ;;
    --*) echo "Error: unknown option $1" >&2; usage ;;
    *)
      if [[ -n "$BACKUP_FILE" ]]; then
        echo "Error: unexpected extra argument '$1'" >&2
        usage
      fi
      BACKUP_FILE="$1"; shift ;;
  esac
done

if [[ -z "$BACKUP_FILE" || ! -f "$BACKUP_FILE" || ! -r "$BACKUP_FILE" ]]; then
  echo "Error: backup file is required and must be a readable file" >&2
  usage
fi
if [[ -z "$DATABASE" ]]; then
  echo "Error: --database is required" >&2
  usage
fi
if [[ "$DATABASE" == -* || ! "$DATABASE" =~ ^[A-Za-z_][A-Za-z0-9_]{0,62}$ ]]; then
  echo "Error: invalid target database name '$DATABASE' (expected ^[A-Za-z_][A-Za-z0-9_]{0,62}\$, no leading dash)" >&2
  exit 2
fi
case "$DATABASE" in
  postgres|template0|template1|template*)
    echo "Error: refusing reserved target database '$DATABASE'" >&2
    exit 2
    ;;
esac

if ! command -v "$RUNTIME" >/dev/null 2>&1; then
  echo "Error: container runtime '$RUNTIME' not found in PATH (set CONTAINER_RUNTIME)" >&2
  exit 1
fi
if ! command -v node >/dev/null 2>&1; then
  echo "Error: node not found in PATH (required for backup decryption)" >&2
  exit 1
fi
if ! command -v gunzip >/dev/null 2>&1; then
  echo "Error: gunzip not found in PATH" >&2
  exit 1
fi
if [[ ! -f "$CRYPT_SCRIPT" ]]; then
  echo "Error: missing encryption helper: $CRYPT_SCRIPT" >&2
  exit 1
fi
if [[ ! -s "$KEY_FILE" ]]; then
  echo "Error: encryption key file '$KEY_FILE' is missing or empty" >&2
  exit 1
fi
KEY_PERMS="$(stat -c '%a' "$KEY_FILE")"
if [[ "$KEY_PERMS" != "600" && "$KEY_PERMS" != "400" ]]; then
  echo "Error: key file '$KEY_FILE' has permissions $KEY_PERMS; expected 600 or 400" >&2
  exit 1
fi
if [[ "$("$RUNTIME" inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)" != "true" ]]; then
  echo "Error: container '$CONTAINER' is not running" >&2
  exit 1
fi

psql_postgres() {
  # Run SQL on the maintenance database with identifier/string values passed as
  # psql variables (never interpolated into SQL by the shell).
  "$RUNTIME" exec -i "$CONTAINER" sh -c \
    'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres "$@"' _ "$@"
}

DB_EXISTS="$(psql_postgres -v db="$DATABASE" -tA <<'SQL' | tr -d '[:space:]'
SELECT 1 FROM pg_database WHERE datname = :'db';
SQL
)"

if [[ "$DB_EXISTS" != "1" && "$CREATE_DB" -ne 1 ]]; then
  echo "Error: database '$DATABASE' does not exist (pass --create to create it)" >&2
  exit 1
fi

if [[ "$DB_EXISTS" == "1" && "$FORCE" -ne 1 ]]; then
  HAS_OBJECTS="$("$RUNTIME" exec -i "$CONTAINER" sh -c \
    'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -tA' _ "$DATABASE" <<'SQL' | tr -d '[:space:]'
SELECT EXISTS (
  SELECT 1
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
    AND n.nspname NOT LIKE 'pg_toast%'
    AND n.nspname NOT LIKE 'pg_temp_%'
);
SQL
)"
  if [[ "$HAS_OBJECTS" == "t" ]]; then
    echo "Error: target database '$DATABASE' is not empty (pass --force to restore into it)" >&2
    exit 1
  fi
fi

# Authenticate and validate the entire encrypted gzip stream before creating or
# touching the target database. Discard the plaintext through gzip -t.
if ! node "$CRYPT_SCRIPT" decrypt "$KEY_FILE" < "$BACKUP_FILE" | gzip -t; then
  echo "Error: backup authentication/validation failed (wrong key or corrupted/tampered backup); nothing restored" >&2
  exit 1
fi

if [[ "$DB_EXISTS" != "1" ]]; then
  if ! psql_postgres -v db="$DATABASE" -q <<'SQL'; then
CREATE DATABASE :"db";
SQL
    echo "Error: failed to create database '$DATABASE'" >&2
    exit 1
  fi
fi

if ! node "$CRYPT_SCRIPT" decrypt "$KEY_FILE" < "$BACKUP_FILE" \
  | gunzip -c \
  | "$RUNTIME" exec -i "$CONTAINER" sh -c \
      'exec psql -X -q --single-transaction -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1"' _ "$DATABASE" >/dev/null; then
  echo "Error: restore failed (transaction rolled back)" >&2
  exit 1
fi

printf 'Restored %s into database %s on %s\n' "$BACKUP_FILE" "$DATABASE" "$CONTAINER"
