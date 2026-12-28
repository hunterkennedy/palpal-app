#!/usr/bin/env bash
# Build and push both images to ghcr.io, tagged with the version and :latest.
# Usage: ./scripts/build-push.sh [version]
# Requires: podman or docker (logged into ghcr.io)
# Set CONTAINER_ENGINE=podman to force Podman (default: podman if installed, else docker)
set -euo pipefail

if [ -n "${CONTAINER_ENGINE:-}" ]; then
  ENGINE="${CONTAINER_ENGINE}"
elif command -v podman >/dev/null 2>&1; then
  ENGINE="podman"
else
  ENGINE="docker"
fi

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REGISTRY="ghcr.io/hunterkennedy"

CURRENT=$(cat "${REPO_ROOT}/VERSION")

MAJOR=$(echo "$CURRENT" | cut -d. -f1)
MINOR=$(echo "$CURRENT" | cut -d. -f2)
PATCH=$(echo "$CURRENT" | cut -d. -f3)
DEFAULT="${MAJOR}.${MINOR}.$((PATCH + 1))"

INPUT="${1:-}"
if [ -z "${INPUT}" ]; then
  read -rp "Version [${DEFAULT}]: " INPUT
fi
VERSION="${INPUT:-$DEFAULT}"

echo "$VERSION" > "${REPO_ROOT}/VERSION"
echo "==> Building palpal v${VERSION}..."

"${ENGINE}" build \
  --build-arg APP_VERSION="${VERSION}" \
  -t "${REGISTRY}/palpal-frontend:${VERSION}" \
  -t "${REGISTRY}/palpal-frontend:latest" \
  "${REPO_ROOT}/palpal-frontend"

"${ENGINE}" build \
  -t "${REGISTRY}/palpal-conductor:${VERSION}" \
  -t "${REGISTRY}/palpal-conductor:latest" \
  "${REPO_ROOT}/palpal-conductor"

echo "==> Pushing to ghcr.io..."
for TAG in "${VERSION}" latest; do
  "${ENGINE}" push "${REGISTRY}/palpal-frontend:${TAG}"
  "${ENGINE}" push "${REGISTRY}/palpal-conductor:${TAG}"
done

if [ "${PRUNE_OLD_IMAGES:-1}" = "1" ]; then
  echo "==> Pruning old GHCR versions (keeping current + previous)..."
  "${REPO_ROOT}/scripts/prune-ghcr.sh" "${VERSION}" || \
    echo "warning: GHCR prune failed (need gh auth with delete:packages); old versions left untouched"
fi

echo "==> Done. v${VERSION} (tags: ${VERSION}, latest)"
