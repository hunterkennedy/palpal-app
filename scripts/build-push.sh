#!/usr/bin/env bash
# Build and push both images to ghcr.io, tagged with the version.
# The mutable :latest tag is only pushed when explicitly opted in with PUSH_LATEST=1.
# Usage: ./scripts/build-push.sh [version]
# Requires: podman or docker (logged into ghcr.io)
# Set CONTAINER_ENGINE=podman to force Podman (default: podman if installed, else docker)
# Set PUSH_LATEST=1 to also build and push the mutable :latest tag.
# Set PRUNE_OLD_IMAGES=1 to prune old GHCR versions after a successful push
#   (asks for confirmation; set PRUNE_YES=1 to skip the prompt).
# Set ALLOW_DIRTY=1 to build from a dirty git worktree (refused by default).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [ "${ALLOW_DIRTY:-0}" != "1" ]; then
  if ! git -C "${REPO_ROOT}" diff --quiet -- || ! git -C "${REPO_ROOT}" diff --cached --quiet --; then
    echo "error: git worktree has uncommitted tracked changes; commit them first (or set ALLOW_DIRTY=1 to override)" >&2
    exit 1
  fi
fi

if [ -n "${CONTAINER_ENGINE:-}" ]; then
  ENGINE="${CONTAINER_ENGINE}"
elif command -v podman >/dev/null 2>&1; then
  ENGINE="podman"
else
  ENGINE="docker"
fi

REGISTRY="ghcr.io/hunterkennedy"
VERSION_FILE="${REPO_ROOT}/VERSION"

if [ -f "${VERSION_FILE}" ]; then
  CURRENT="$(tr -d '[:space:]' < "${VERSION_FILE}")"
else
  echo "warning: ${VERSION_FILE} not found; assuming 0.0.0" >&2
  CURRENT="0.0.0"
fi

if [[ ! "${CURRENT}" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]]; then
  echo "error: ${VERSION_FILE} must contain MAJOR.MINOR.PATCH (got '${CURRENT}')" >&2
  exit 1
fi
MAJOR="${BASH_REMATCH[1]}"
MINOR="${BASH_REMATCH[2]}"
PATCH="${BASH_REMATCH[3]}"
DEFAULT="${MAJOR}.${MINOR}.$((PATCH + 1))"

INPUT="${1:-}"
if [ -z "${INPUT}" ] && [ -t 0 ]; then
  read -rp "Version [${DEFAULT}]: " INPUT || true
fi
VERSION="${INPUT:-$DEFAULT}"

if [[ ! "${VERSION}" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-+][0-9A-Za-z.-]+)?$ ]]; then
  echo "error: invalid version '${VERSION}' (expected semver, e.g. 1.2.3)" >&2
  exit 1
fi

echo "==> Building palpal v${VERSION}..."

FRONTEND_TAGS=(-t "${REGISTRY}/palpal-frontend:${VERSION}")
CONDUCTOR_TAGS=(-t "${REGISTRY}/palpal-conductor:${VERSION}")
PUSH_TAGS=("${VERSION}")

if [ "${PUSH_LATEST:-0}" = "1" ]; then
  echo "note: PUSH_LATEST=1 -> also tagging/pushing mutable :latest"
  FRONTEND_TAGS+=(-t "${REGISTRY}/palpal-frontend:latest")
  CONDUCTOR_TAGS+=(-t "${REGISTRY}/palpal-conductor:latest")
  PUSH_TAGS+=("latest")
fi

"${ENGINE}" build \
  --build-arg APP_VERSION="${VERSION}" \
  "${FRONTEND_TAGS[@]}" \
  "${REPO_ROOT}/palpal-frontend"

"${ENGINE}" build \
  "${CONDUCTOR_TAGS[@]}" \
  "${REPO_ROOT}/palpal-conductor"

echo "==> Pushing to ghcr.io (${PUSH_TAGS[*]})..."
for TAG in "${PUSH_TAGS[@]}"; do
  "${ENGINE}" push "${REGISTRY}/palpal-frontend:${TAG}"
  "${ENGINE}" push "${REGISTRY}/palpal-conductor:${TAG}"
done

echo "${VERSION}" > "${VERSION_FILE}"

if [ "${PRUNE_OLD_IMAGES:-0}" = "1" ]; then
  echo "==> Pruning old GHCR versions (keeping current + previous)..."
  PRUNE_ARGS=(--apply)
  if [ "${PRUNE_YES:-0}" = "1" ]; then
    PRUNE_ARGS+=(--yes)
  fi
  "${REPO_ROOT}/scripts/prune-ghcr.sh" "${PRUNE_ARGS[@]}" "${VERSION}" || \
    echo "warning: GHCR prune failed (need gh auth with delete:packages); old versions left untouched"
fi

echo "==> Done. v${VERSION} (tags: ${PUSH_TAGS[*]})"
