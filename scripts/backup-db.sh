#!/usr/bin/env bash
# Back up the palpal Postgres database from the running container.
#
# Usage:
#   scripts/backup-db.sh [--dry-run]
#
# Environment overrides:
#   BACKUP_DIR          Destination directory (default: ${XDG_DATA_HOME:-$HOME/.local/share}/palpal-backups)
#   POSTGRES_CONTAINER  Container name (default: palpal-postgres)
#
# Writes a timestamped, gzip-compressed plain-SQL dump with mode 0600.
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
STAMP="$(date -u +%Y%m%d-%H%M%SZ)"
OUT="${BACKUP_DIR}/palpal-db-${STAMP}.sql.gz"

if [[ "$DRY_RUN" -eq 1 ]]; then
  printf 'Dry run: would dump database from container %s to %s\n' "$CONTAINER" "$OUT"
  exit 0
fi

if ! command -v podman >/dev/null 2>&1; then
  echo "Error: podman not found in PATH" >&2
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

TMP="${OUT}.tmp"
cleanup() {
  rm -f -- "$TMP"
}
trap cleanup EXIT

# Run as the postgres container's configured database user over the local
# Unix socket (no password needed on the host and no secret on the command line).
if ! podman exec "$CONTAINER" sh -c \
  'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-acl' \
  | gzip -9 > "$TMP"; then
  echo "Error: pg_dump failed; no backup written" >&2
  exit 1
fi

if [[ ! -s "$TMP" ]] || ! gzip -t "$TMP"; then
  echo "Error: backup validation failed; no backup written" >&2
  exit 1
fi

mv -- "$TMP" "$OUT"
trap - EXIT
printf 'Backup written: %s (%s bytes)\n' "$OUT" "$(wc -c < "$OUT")"
