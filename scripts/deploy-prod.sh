#!/usr/bin/env bash
# Deploy the production stack using already-pushed release images.
#
# Usage:
#   IMAGE_TAG=1.2.3 scripts/deploy-prod.sh
#
# IMAGE_TAG must be an explicit semver-style release tag (for example 1.2.3 or
# 1.2.3-rc.1). Empty values and "latest" are rejected so production always
# tracks an immutable release.
#
# Environment:
#   IMAGE_TAG          Required release version (e.g. 1.2.3)
#   CONTAINER_RUNTIME  Container runtime for compose (default: podman)
#   COMPOSE            Optional full compose command override
#                      (default: "$CONTAINER_RUNTIME compose"; e.g.
#                      COMPOSE="docker compose")

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

usage() {
  cat <<'EOF'
Usage: IMAGE_TAG=<semver> scripts/deploy-prod.sh

Validates IMAGE_TAG (rejects empty and "latest") and runs:
  <runtime> compose -f docker-compose.prod.yml up -d

Environment:
  IMAGE_TAG          Required explicit release tag (e.g. 1.2.3)
  CONTAINER_RUNTIME  Runtime to use (default: podman)
  COMPOSE            Optional compose command override (e.g. "docker compose")
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi
if [[ $# -gt 0 ]]; then
  echo "Error: unexpected argument '$1'" >&2
  usage >&2
  exit 2
fi

TAG="${IMAGE_TAG:-}"
if [[ -z "$TAG" ]]; then
  echo "Error: IMAGE_TAG is required (set it to an explicit release version, e.g. IMAGE_TAG=1.2.3)" >&2
  exit 1
fi
if [[ "$TAG" == "latest" || "$TAG" == *":latest" ]]; then
  echo "Error: IMAGE_TAG must not be 'latest'; set an explicit release version" >&2
  exit 1
fi
if [[ ! "$TAG" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-+][0-9A-Za-z.-]+)?$ ]]; then
  echo "Error: IMAGE_TAG must be semver-style MAJOR.MINOR.PATCH (optional -prerelease/+build), got '$TAG'" >&2
  exit 1
fi
export IMAGE_TAG="$TAG"

RUNTIME="${CONTAINER_RUNTIME:-podman}"
if [[ -n "${COMPOSE:-}" ]]; then
  read -r -a COMPOSE_CMD <<< "$COMPOSE"
else
  COMPOSE_CMD=("$RUNTIME" compose)
fi
if [[ "${#COMPOSE_CMD[@]}" -eq 0 ]]; then
  echo "Error: COMPOSE is empty" >&2
  exit 1
fi
if ! command -v "${COMPOSE_CMD[0]}" >/dev/null 2>&1; then
  echo "Error: compose command '${COMPOSE_CMD[0]}' not found in PATH" >&2
  exit 1
fi

cd "$REPO_ROOT"
echo "==> Deploying palpal ${IMAGE_TAG} (${COMPOSE_CMD[*]} -f docker-compose.prod.yml up -d)"
exec "${COMPOSE_CMD[@]}" -f docker-compose.prod.yml up -d
