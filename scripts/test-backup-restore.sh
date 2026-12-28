#!/usr/bin/env bash
# End-to-end encrypted backup + restore verification against a disposable DB.
#
# Creates an encrypted backup of the running palpal database, restores it into
# a temporary database, verifies schema_migrations row counts match, then drops
# the temporary database and deletes the temporary backup/key files.
#
# Usage: scripts/test-backup-restore.sh

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONTAINER="${POSTGRES_CONTAINER:-palpal-postgres}"
TEST_DB="palpal_restore_test_$$"
TMP_DIR="$(mktemp -d)"
KEY_FILE="${TMP_DIR}/backup.key"
BACKUP_DIR="${TMP_DIR}/backups"

cleanup() {
  if command -v podman >/dev/null 2>&1; then
    podman exec "$CONTAINER" dropdb -U "$(podman exec "$CONTAINER" printenv POSTGRES_USER 2>/dev/null | tr -d '\r')" \
      --if-exists "$TEST_DB" >/dev/null 2>&1 || true
  fi
  rm -rf -- "$TMP_DIR"
}
trap cleanup EXIT

umask 077
openssl rand -hex 32 > "$KEY_FILE"
chmod 600 "$KEY_FILE"

BACKUP_ENCRYPTION_KEY_FILE="$KEY_FILE" BACKUP_DIR="$BACKUP_DIR" \
  "$REPO_ROOT/scripts/backup-db.sh"
BACKUP_FILE="$(find "$BACKUP_DIR" -maxdepth 1 -name 'palpal-db-*.sql.gz.enc' | head -1)"
if [[ -z "$BACKUP_FILE" ]]; then
  echo "Error: backup script produced no file" >&2
  exit 1
fi
if head -c 7 "$BACKUP_FILE" | grep -q '^--'; then
  echo "Error: backup appears to be plaintext" >&2
  exit 1
fi

POSTGRES_USER_IN_CONTAINER="$(podman exec "$CONTAINER" printenv POSTGRES_USER | tr -d '\r')"
podman exec "$CONTAINER" createdb -U "$POSTGRES_USER_IN_CONTAINER" "$TEST_DB"

"$REPO_ROOT/scripts/restore-db.sh" --container "$CONTAINER" --database "$TEST_DB" \
  --key-file "$KEY_FILE" "$BACKUP_FILE"

SOURCE_COUNT="$(podman exec "$CONTAINER" sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "SELECT count(*) FROM schema_migrations"' | tr -d '[:space:]')"
RESTORED_COUNT="$(podman exec "$CONTAINER" sh -c \
  'psql -U "$POSTGRES_USER" -d "$1" -tAc "SELECT count(*) FROM schema_migrations"' _ "$TEST_DB" | tr -d '[:space:]')"
if [[ -z "$SOURCE_COUNT" || "$SOURCE_COUNT" != "$RESTORED_COUNT" || "$RESTORED_COUNT" -lt 1 ]]; then
  echo "Error: migration count mismatch (source=$SOURCE_COUNT restored=$RESTORED_COUNT)" >&2
  exit 1
fi

if ! podman exec "$CONTAINER" sh -c \
  'psql -U "$POSTGRES_USER" -d "$1" -tAc "SELECT 1 FROM settings LIMIT 1"' _ "$TEST_DB" >/dev/null; then
  echo "Error: restored database is missing expected tables" >&2
  exit 1
fi

printf 'Backup/restore test passed: %s migrations restored into %s\n' "$RESTORED_COUNT" "$TEST_DB"
