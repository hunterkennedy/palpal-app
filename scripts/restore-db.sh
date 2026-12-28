#!/usr/bin/env bash
# Restore a palpal encrypted database backup into the running Postgres container.
#
# Usage:
#   scripts/restore-db.sh [--container NAME] [--database DB] [--key-file FILE] [--create] BACKUP_FILE
#
# Options:
#   --container NAME   Postgres container (default: palpal-postgres)
#   --database DB      Target database (default: the container's POSTGRES_DB)
#   --key-file FILE    Encryption key file (default: $BACKUP_ENCRYPTION_KEY_FILE or
#                      ${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key)
#   --create           Create the target database if it does not exist
#
# WARNING: restores into an existing database. Pass a disposable database name for tests.

set -euo pipefail

CONTAINER="${POSTGRES_CONTAINER:-palpal-postgres}"
DATABASE=""
KEY_FILE="${BACKUP_ENCRYPTION_KEY_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key}"
CREATE_DB=0

usage() {
  echo "Usage: $0 [--container NAME] [--database DB] [--key-file FILE] [--create] BACKUP_FILE" >&2
  exit 2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --container) CONTAINER="${2:?missing value for --container}"; shift 2 ;;
    --database) DATABASE="${2:?missing value for --database}"; shift 2 ;;
    --key-file) KEY_FILE="${2:?missing value for --key-file}"; shift 2 ;;
    --create) CREATE_DB=1; shift ;;
    -h|--help) usage ;;
    --*) echo "Error: unknown option $1" >&2; usage ;;
    *) BACKUP_FILE="$1"; shift ;;
  esac
done

if [[ -z "${BACKUP_FILE:-}" || ! -f "$BACKUP_FILE" ]]; then
  echo "Error: backup file is required and must exist" >&2
  usage
fi
if ! command -v podman >/dev/null 2>&1; then
  echo "Error: podman not found in PATH" >&2
  exit 1
fi
if [[ ! -s "$KEY_FILE" ]]; then
  echo "Error: encryption key file '$KEY_FILE' is missing or empty" >&2
  exit 1
fi
if [[ "$(podman inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)" != "true" ]]; then
  echo "Error: container '$CONTAINER' is not running" >&2
  exit 1
fi

if [[ -z "$DATABASE" ]]; then
  DATABASE="$(podman exec "$CONTAINER" printenv POSTGRES_DB | tr -d '\r')"
fi
if [[ -z "$DATABASE" || "$DATABASE" == "postgres" || "$DATABASE" == template* ]]; then
  echo "Error: refusing unsafe target database '$DATABASE'" >&2
  exit 1
fi

umask 077
TMP_DIR="$(mktemp -d)"
PLAIN_GZ="${TMP_DIR}/restore.sql.gz"
cleanup() { rm -rf -- "$TMP_DIR"; }
trap cleanup EXIT

if ! openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 \
  -pass "file:${KEY_FILE}" -in "$BACKUP_FILE" -out "$PLAIN_GZ"; then
  echo "Error: decryption failed (wrong key or corrupted backup); nothing restored" >&2
  exit 1
fi
if [[ ! -s "$PLAIN_GZ" ]] || ! gzip -t "$PLAIN_GZ"; then
  echo "Error: decrypted backup is not valid gzip; nothing restored" >&2
  exit 1
fi

DB_EXISTS="$(podman exec "$CONTAINER" sh -c \
  'psql -U "$POSTGRES_USER" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '\''$1'\''"' _ "$DATABASE" | tr -d '[:space:]')"
if [[ "$DB_EXISTS" != "1" ]]; then
  if [[ "$CREATE_DB" -eq 1 ]]; then
    podman exec "$CONTAINER" createdb -U "$(podman exec "$CONTAINER" printenv POSTGRES_USER | tr -d '\r')" "$DATABASE"
  else
    echo "Error: database '$DATABASE' does not exist (pass --create to create it)" >&2
    exit 1
  fi
fi

if ! gunzip -c "$PLAIN_GZ" | podman exec -i "$CONTAINER" sh -c \
  'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1"' _ "$DATABASE" >/dev/null; then
  echo "Error: restore failed" >&2
  exit 1
fi

printf 'Restored %s into database %s on %s\n' "$BACKUP_FILE" "$DATABASE" "$CONTAINER"
