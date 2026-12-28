#!/usr/bin/env bash
# Back up the palpal Postgres database from the running container, encrypted
# at rest with AES-256-CBC + PBKDF2 (openssl).
#
# Usage:
#   scripts/backup-db.sh [--dry-run]
#
# Environment overrides:
#   BACKUP_DIR                  Destination directory (default: ${XDG_DATA_HOME:-$HOME/.local/share}/palpal-backups)
#   POSTGRES_CONTAINER          Container name (default: palpal-postgres)
#   BACKUP_ENCRYPTION_KEY_FILE  Path to a secret key file (default: ${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key)
#   BACKUP_REMOTE               Optional rclone remote destination (e.g. b2:palpal-backups) for offsite copy
#   BACKUP_KEEP_DAYS            Optional local retention in days (0/unset keeps everything)
#
# Generate a key once:
#   install -d -m 700 "${XDG_CONFIG_HOME:-$HOME/.config}/palpal"
#   (umask 077; openssl rand -hex 32 > "${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key")
#
# Writes a timestamped, gzip-compressed, encrypted plain-SQL dump with mode 0600.
# The database password is never read on the host or printed.

set -euo pipefail

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY_RUN=1
elif [[ $# -gt 0 ]]; then
  echo "Usage: $0 [--dry-run]" >&2
  exit 2
fi

CONTAINER="${POSTGRES_CONTAINER:-palpal-postgres}"
BACKUP_DIR="${BACKUP_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/palpal-backups}"
KEY_FILE="${BACKUP_ENCRYPTION_KEY_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key}"
STAMP="$(date -u +%Y%m%d-%H%M%SZ)"
OUT="${BACKUP_DIR}/palpal-db-${STAMP}.sql.gz.enc"

if [[ "$DRY_RUN" -eq 1 ]]; then
  printf 'Dry run: would dump database from container %s to %s (encrypted)\n' "$CONTAINER" "$OUT"
  exit 0
fi

if ! command -v podman >/dev/null 2>&1; then
  echo "Error: podman not found in PATH" >&2
  exit 1
fi
if ! command -v openssl >/dev/null 2>&1; then
  echo "Error: openssl not found in PATH" >&2
  exit 1
fi

if [[ ! -s "$KEY_FILE" ]]; then
  echo "Error: encryption key file '$KEY_FILE' is missing or empty." >&2
  echo "Create one with: (umask 077; openssl rand -hex 32 > '$KEY_FILE')" >&2
  exit 1
fi
KEY_PERMS="$(stat -c '%a' "$KEY_FILE")"
if [[ "$KEY_PERMS" != "600" && "$KEY_PERMS" != "400" ]]; then
  echo "Error: key file '$KEY_FILE' has permissions $KEY_PERMS; expected 600 or 400" >&2
  exit 1
fi

if [[ "$(podman inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)" != "true" ]]; then
  echo "Error: container '$CONTAINER' is not running" >&2
  exit 1
fi

if ! podman exec "$CONTAINER" sh -c 'command -v pg_dump >/dev/null 2>&1'; then
  echo "Error: pg_dump not available in container '$CONTAINER'" >&2
  exit 1
fi

umask 077
mkdir -p -- "$BACKUP_DIR"

PLAIN_TMP="${OUT}.plain.tmp"
ENC_TMP="${OUT}.tmp"
cleanup() {
  rm -f -- "$PLAIN_TMP" "$ENC_TMP"
}
trap cleanup EXIT

# Run as the postgres container's configured database user over the local
# Unix socket (no password needed on the host and no secret on the command line).
if ! podman exec "$CONTAINER" sh -c \
  'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-acl' \
  | gzip -9 > "$PLAIN_TMP"; then
  echo "Error: pg_dump failed; no backup written" >&2
  exit 1
fi

if [[ ! -s "$PLAIN_TMP" ]] || ! gzip -t "$PLAIN_TMP"; then
  echo "Error: backup validation failed; no backup written" >&2
  exit 1
fi

if ! openssl enc -aes-256-cbc -salt -pbkdf2 -iter 200000 \
  -pass "file:${KEY_FILE}" -in "$PLAIN_TMP" -out "$ENC_TMP"; then
  echo "Error: encryption failed; no backup written" >&2
  exit 1
fi
rm -f -- "$PLAIN_TMP"

if [[ ! -s "$ENC_TMP" ]] || [[ "$(head -c 8 "$ENC_TMP")" != "Salted__" ]]; then
  echo "Error: encrypted backup validation failed; no backup written" >&2
  exit 1
fi

mv -- "$ENC_TMP" "$OUT"
trap - EXIT
printf 'Encrypted backup written: %s (%s bytes)\n' "$OUT" "$(wc -c < "$OUT")"

if [[ -n "${BACKUP_REMOTE:-}" ]]; then
  if ! command -v rclone >/dev/null 2>&1; then
    echo "Error: BACKUP_REMOTE is set but rclone is not installed" >&2
    exit 1
  fi
  rclone copyto "$OUT" "${BACKUP_REMOTE%/}/$(basename "$OUT")"
  printf 'Offsite copy uploaded to: %s\n' "${BACKUP_REMOTE%/}/$(basename "$OUT")"
fi

KEEP_DAYS="${BACKUP_KEEP_DAYS:-0}"
if [[ "$KEEP_DAYS" =~ ^[0-9]+$ ]] && (( KEEP_DAYS > 0 )); then
  find "$BACKUP_DIR" -maxdepth 1 -type f -name 'palpal-db-*.sql.gz.enc' \
    -mtime "+${KEEP_DAYS}" -print -delete
fi
