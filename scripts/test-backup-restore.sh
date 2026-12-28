#!/usr/bin/env bash
# End-to-end encrypted backup + restore verification against disposable DBs.
#
# Creates a PALPALBK1 encrypted backup of the running palpal database, restores
# it into an empty temporary database, verifies schema_migrations row counts
# match, checks non-empty refusal and tamper detection (target stays empty and
# usable), then drops the temporary databases and deletes temp key/backup files.
#
# Environment:
#   CONTAINER_RUNTIME   Container runtime (default: podman)
#   POSTGRES_CONTAINER  Postgres container (default: palpal-postgres)
#
# Usage: scripts/test-backup-restore.sh

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUNTIME="${CONTAINER_RUNTIME:-podman}"
CONTAINER="${POSTGRES_CONTAINER:-palpal-postgres}"
TEST_DB="palpal_restore_test_$$"
TAMPER_DB="palpal_restore_tamper_$$"
TMP_DIR="$(mktemp -d)"
KEY_FILE="${TMP_DIR}/backup.key"
BACKUP_DIR="${TMP_DIR}/backups"
TAMPERED_FILE="${TMP_DIR}/tampered.sql.gz.enc"

drop_db_if_exists() {
  local db="$1"
  "$RUNTIME" exec -i "$CONTAINER" sh -c \
    'exec psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -v db="$1"' _ "$db" >/dev/null 2>&1 <<'SQL' || true
DROP DATABASE IF EXISTS :"db";
SQL
}

cleanup() {
  if command -v "$RUNTIME" >/dev/null 2>&1; then
    drop_db_if_exists "$TEST_DB"
    drop_db_if_exists "$TAMPER_DB"
  fi
  rm -rf -- "$TMP_DIR"
}
trap cleanup EXIT

if ! command -v "$RUNTIME" >/dev/null 2>&1; then
  echo "Error: container runtime '$RUNTIME' not found in PATH (set CONTAINER_RUNTIME)" >&2
  exit 1
fi
if ! command -v node >/dev/null 2>&1; then
  echo "Error: node not found in PATH" >&2
  exit 1
fi

umask 077
if command -v openssl >/dev/null 2>&1; then
  openssl rand -hex 32 > "$KEY_FILE"
else
  node -e 'process.stdout.write(require("node:crypto").randomBytes(32).toString("hex"))' > "$KEY_FILE"
fi
chmod 600 "$KEY_FILE"

CONTAINER_RUNTIME="$RUNTIME" BACKUP_ENCRYPTION_KEY_FILE="$KEY_FILE" BACKUP_DIR="$BACKUP_DIR" \
  "$REPO_ROOT/scripts/backup-db.sh"
BACKUP_FILE="$(find "$BACKUP_DIR" -maxdepth 1 -name 'palpal-db-*.sql.gz.enc' | head -1)"
if [[ -z "$BACKUP_FILE" ]]; then
  echo "Error: backup script produced no file" >&2
  exit 1
fi
if [[ "$(head -c 9 "$BACKUP_FILE")" != "PALPALBK1" ]]; then
  echo "Error: backup does not start with PALPALBK1 authenticated header" >&2
  exit 1
fi
if head -c 2 "$BACKUP_FILE" | grep -q '^--'; then
  echo "Error: backup appears to be plaintext SQL" >&2
  exit 1
fi

create_empty_db() {
  local db="$1"
  "$RUNTIME" exec -i "$CONTAINER" sh -c \
    'exec psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres -v db="$1"' _ "$db" >/dev/null <<'SQL'
CREATE DATABASE :"db";
SQL
}

# 1. Normal restore into an empty database.
create_empty_db "$TEST_DB"
CONTAINER_RUNTIME="$RUNTIME" "$REPO_ROOT/scripts/restore-db.sh" \
  --container "$CONTAINER" --database "$TEST_DB" --key-file "$KEY_FILE" "$BACKUP_FILE"

SOURCE_COUNT="$("$RUNTIME" exec "$CONTAINER" sh -c \
  'psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "SELECT count(*) FROM schema_migrations"' | tr -d '[:space:]')"
RESTORED_COUNT="$("$RUNTIME" exec "$CONTAINER" sh -c \
  'psql -X -U "$POSTGRES_USER" -d "$1" -tAc "SELECT count(*) FROM schema_migrations"' _ "$TEST_DB" | tr -d '[:space:]')"
if [[ -z "$SOURCE_COUNT" || "$SOURCE_COUNT" != "$RESTORED_COUNT" || "$RESTORED_COUNT" -lt 1 ]]; then
  echo "Error: migration count mismatch (source=$SOURCE_COUNT restored=$RESTORED_COUNT)" >&2
  exit 1
fi
if ! "$RUNTIME" exec "$CONTAINER" sh -c \
  'psql -X -U "$POSTGRES_USER" -d "$1" -tAc "SELECT 1 FROM settings LIMIT 1"' _ "$TEST_DB" >/dev/null; then
  echo "Error: restored database is missing expected tables" >&2
  exit 1
fi

# 2. Non-empty target is refused without --force.
if CONTAINER_RUNTIME="$RUNTIME" "$REPO_ROOT/scripts/restore-db.sh" \
  --container "$CONTAINER" --database "$TEST_DB" --key-file "$KEY_FILE" "$BACKUP_FILE" >/dev/null 2>&1; then
  echo "Error: restore into non-empty database succeeded without --force" >&2
  exit 1
fi

# 3. Tampered ciphertext must fail authentication before modifying the target.
cp -- "$BACKUP_FILE" "$TAMPERED_FILE"
node -e '
const fs = require("node:fs");
const path = process.argv[1];
const bytes = fs.readFileSync(path);
const offset = Math.max(9, Math.floor(bytes.length / 2));
bytes[offset] ^= 0x01;
fs.writeFileSync(path, bytes);
' "$TAMPERED_FILE"

create_empty_db "$TAMPER_DB"
if CONTAINER_RUNTIME="$RUNTIME" "$REPO_ROOT/scripts/restore-db.sh" \
  --container "$CONTAINER" --database "$TAMPER_DB" --key-file "$KEY_FILE" "$TAMPERED_FILE" >/dev/null 2>&1; then
  echo "Error: tampered backup was restored successfully" >&2
  exit 1
fi
TAMPER_OK="$("$RUNTIME" exec "$CONTAINER" sh -c \
  'psql -X -U "$POSTGRES_USER" -d "$1" -tAc "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname NOT IN ('\''pg_catalog'\'', '\''information_schema'\'') AND n.nspname NOT LIKE '\''pg_toast%'\'' AND n.nspname NOT LIKE '\''pg_temp_%'\''"' _ "$TAMPER_DB" | tr -d '[:space:]')"
if [[ "$TAMPER_OK" != "0" ]]; then
  echo "Error: tampered restore left ${TAMPER_OK:-unknown} user objects in target database" >&2
  exit 1
fi

printf 'Backup/restore test passed: %s migrations restored into %s; tamper rejected (target remained empty)\n' \
  "$RESTORED_COUNT" "$TEST_DB"
