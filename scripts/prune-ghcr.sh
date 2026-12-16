#!/usr/bin/env bash
# Keep the current image version and the immediately previous tagged version
# for each GHCR package; delete all older versions (including untagged ones).
#
# Usage:
#   scripts/prune-ghcr.sh [version]          # prune (default version from VERSION)
#   DRY_RUN=1 scripts/prune-ghcr.sh [version] # show what would be deleted
#
# Requires `gh` authenticated for github.com with package delete access.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OWNER="${GHCR_OWNER:-hunterkennedy}"
VERSION="${1:-$(cat "${REPO_ROOT}/VERSION")}"
DRY_RUN="${DRY_RUN:-0}"
PACKAGES=(palpal-frontend palpal-conductor)

if ! command -v gh >/dev/null 2>&1; then
  echo "error: gh CLI is required to prune GHCR package versions" >&2
  exit 1
fi

for pkg in "${PACKAGES[@]}"; do
  echo "== ${pkg} (keep current + previous, current target: ${VERSION})"
  mapfile -t versions < <(
    gh api --paginate "users/${OWNER}/packages/container/${pkg}/versions?per_page=100" \
      --jq '.[] | [.created_at, (.id | tostring), ((.metadata.container.tags // []) | join(","))] | @tsv' \
      | sort -r
  )

  if [ "${#versions[@]}" -eq 0 ]; then
    echo "  no versions found"
    continue
  fi

  current_id=""
  previous_id=""

  # Find the current version by target tag or latest.
  for line in "${versions[@]}"; do
    IFS=$'\t' read -r _created id tags <<< "${line}"
    if printf ',%s,' "${tags}" | grep -Fq ",${VERSION}," || printf ',%s,' "${tags}" | grep -Fq ",latest,"; then
      current_id="${id}"
      break
    fi
  done
  if [ -z "${current_id}" ]; then
    IFS=$'\t' read -r _created current_id _tags <<< "${versions[0]}"
  fi

  # Previous = newest tagged version that isn't the current one.
  for line in "${versions[@]}"; do
    IFS=$'\t' read -r _created id tags <<< "${line}"
    if [ "${id}" != "${current_id}" ] && [ -n "${tags}" ]; then
      previous_id="${id}"
      break
    fi
  done

  echo "  keep version IDs: current=${current_id:-none} previous=${previous_id:-none}"

  for line in "${versions[@]}"; do
    IFS=$'\t' read -r created id tags <<< "${line}"
    if [ "${id}" = "${current_id}" ] || [ "${id}" = "${previous_id}" ]; then
      echo "  keep   ${id} (${created}) [${tags:--untagged-}]"
      continue
    fi

    if [ "${DRY_RUN}" = "1" ]; then
      echo "  would delete ${id} (${created}) [${tags:--untagged-}]"
    else
      echo "  delete ${id} (${created}) [${tags:--untagged-}]"
      gh api --method DELETE "users/${OWNER}/packages/container/${pkg}/versions/${id}" --silent
    fi
  done
done
