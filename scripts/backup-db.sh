#!/usr/bin/env bash
# Back up the palpal Postgres database from the running container, encrypted
# at rest with authenticated streaming AES-256-GCM (scripts/backup-crypt.mjs).
#
# Usage:
#   scripts/backup-db.sh [--dry-run]
#
# Environment overrides:
#   BACKUP_DIR                  Destination directory (default: ${XDG_DATA_HOME:-$HOME/.local/share}/palpal-backups)
#   POSTGRES_CONTAINER          Container name (default: palpal-postgres)
#   CONTAINER_RUNTIME           Container runtime (default: podman)
#   BACKUP_ENCRYPTION_KEY_FILE  Path to a secret key file (default: ${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key)
#   BACKUP_REMOTE               Optional rclone remote destination (e.g. b2:palpal-backups) for offsite copy
#   BACKUP_KEEP_DAYS            Optional local retention in days (0/unset keeps everything)
#
# Generate a key once (64 hex chars = 32 bytes, mode 0600):
#   install -d -m 700 "${XDG_CONFIG_HOME:-$HOME/.config}/palpal"
#   (umask 077; openssl rand -hex 32 > "${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key")
#   chmod 400 "${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key"
#
# Writes a timestamped, gzip-compressed, authenticated-encrypted plain-SQL dump
# (container format PALPALBK1) with mode 0600. The dump, gzip, and encryption
# steps stream directly to the temporary output file; no plaintext temp file is
# created. The database password is never read on the host or printed.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CRYPT_SCRIPT="${SCRIPT_DIR}/backup-crypt.mjs"

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
  DRY_RUN=1
elif [[ $# -gt 0 ]]; then
  echo "Usage: $0 [--dry-run]" >&2
  exit 2
fi

RUNTIME="${CONTAINER_RUNTIME:-podman}"
CONTAINER="${POSTGRES_CONTAINER:-palpal-postgres}"
BACKUP_DIR="${BACKUP_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/palpal-backups}"
KEY_FILE="${BACKUP_ENCRYPTION_KEY_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/palpal/backup.key}"
STAMP="$(date -u +%Y%m%d-%H%M%SZ)"
OUT="${BACKUP_DIR}/palpal-db-${STAMP}.sql.gz.enc"

if [[ "$DRY_RUN" -eq 1 ]]; then
  printf 'Dry run: would dump database from container %s to %s (AES-256-GCM encrypted)\n' "$CONTAINER" "$OUT"
  exit 0
fi

if ! command -v "$RUNTIME" >/dev/null 2>&1; then
  echo "Error: container runtime '$RUNTIME' not found in PATH (set CONTAINER_RUNTIME)" >&2
  exit 1
fi
if ! command -v node >/dev/null 2>&1; then
  echo "Error: node not found in PATH (required for backup encryption)" >&2
  exit 1
fi
if ! command -v gzip >/dev/null 2>&1; then
  echo "Error: gzip not found in PATH" >&2
  exit 1
fi
if [[ ! -f "$CRYPT_SCRIPT" ]]; then
  echo "Error: missing encryption helper: $CRYPT_SCRIPT" >&2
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

if [[ -n "${BACKUP_REMOTE:-}" ]] && ! command -v rclone >/dev/null 2>&1; then
  echo "Error: BACKUP_REMOTE is set but rclone is not installed" >&2
  exit 1
fi

if [[ "$("$RUNTIME" inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)" != "true" ]]; then
  echo "Error: container '$CONTAINER' is not running" >&2
  exit 1
fi

if ! "$RUNTIME" exec "$CONTAINER" sh -c 'command -v pg_dump >/dev/null 2>&1'; then
  echo "Error: pg_dump not available in container '$CONTAINER'" >&2
  exit 1
fi

umask 077
if [[ -L "$BACKUP_DIR" ]]; then
  echo "Error: backup directory '$BACKUP_DIR' must not be a symlink" >&2
  exit 1
fi
if [[ ! -d "$BACKUP_DIR" ]]; then
  mkdir -p -- "$BACKUP_DIR"
  chmod 700 -- "$BACKUP_DIR"
fi
DIR_UID="$(stat -c '%u' "$BACKUP_DIR")"
if [[ "$DIR_UID" != "$(id -u)" ]]; then
  echo "Error: backup directory '$BACKUP_DIR' is not owned by the current user" >&2
  exit 1
fi
DIR_PERMS="$(stat -c '%a' "$BACKUP_DIR")"
if (( (8#${DIR_PERMS} & 8#022) != 0 )); then
  echo "Error: backup directory '$BACKUP_DIR' is group/world writable (mode $DIR_PERMS)" >&2
  exit 1
fi
if [[ -e "$OUT" || -L "$OUT" ]]; then
  echo "Error: backup output already exists: $OUT" >&2
  exit 1
fi

TMP="$(mktemp "${OUT}.tmp.XXXXXX")"
chmod 600 -- "$TMP"
cleanup() {
  rm -f -- "$TMP"
}
trap cleanup EXIT

# Stream pg_dump -> gzip -> AES-256-GCM directly into the exclusive temp file.
# Run as the postgres container's configured database user over the local Unix
# socket (no password needed on the host and no secret on the command line).
if ! "$RUNTIME" exec "$CONTAINER" sh -c \
  'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-acl' \
  | gzip -9 \
  | node "$CRYPT_SCRIPT" encrypt "$KEY_FILE" > "$TMP"; then
  echo "Error: pg_dump/encryption failed; no backup written" >&2
  exit 1
fi

if [[ ! -s "$TMP" ]]; then
  echo "Error: backup validation failed (empty output); no backup written" >&2
  exit 1
fi
MAGIC="$(head -c 9 -- "$TMP" || true)"
if [[ "$MAGIC" != "PALPALBK1" ]]; then
  echo "Error: encrypted backup validation failed (bad header); no backup written" >&2
  exit 1
fi
# Smallest valid backup: 9-byte magic + final record (4 len + 12 nonce + 16 tag).
TMP_SIZE="$(stat -c '%s' "$TMP")"
if (( TMP_SIZE < 41 )); then
  echo "Error: encrypted backup validation failed (truncated); no backup written" >&2
  exit 1
fi

chmod 600 -- "$TMP"
mv -- "$TMP" "$OUT"
trap - EXIT
printf 'Encrypted backup written: %s (%s bytes)\n' "$OUT" "$(wc -c < "$OUT")"

if [[ -n "${BACKUP_REMOTE:-}" ]]; then
  rclone copyto "$OUT" "${BACKUP_REMOTE%/}/$(basename "$OUT")"
  printf 'Offsite copy uploaded to: %s\n' "${BACKUP_REMOTE%/}/$(basename "$OUT")"
fi

KEEP_DAYS="${BACKUP_KEEP_DAYS:-0}"
if [[ "$KEEP_DAYS" =~ ^[0-9]+$ ]] && (( KEEP_DAYS > 0 )); then
  find "$BACKUP_DIR" -maxdepth 1 -type f -name 'palpal-db-*.sql.gz.enc' \
    -mtime "+${KEEP_DAYS}" -print -delete
fi
