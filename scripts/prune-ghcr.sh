#!/usr/bin/env bash
# Keep the current image version and the immediately previous tagged version
# for each GHCR package; delete all older versions (including untagged ones).
#
# Safe by default: prints what would be deleted and deletes nothing. Fails
# closed (no deletions) if the requested VERSION tag is missing from a package,
# unless --fallback-newest is explicitly passed.
#
# Usage:
#   scripts/prune-ghcr.sh [version]               # dry run (default)
#   scripts/prune-ghcr.sh --apply [version]       # delete (asks for confirmation)
#   scripts/prune-ghcr.sh --apply --yes [version] # delete without prompting
#
# Options:
#   --apply            Perform deletions. Without it the script only prints a plan.
#   --dry-run          Force a dry run (also honored via DRY_RUN=1).
#   --yes, -y          Skip the interactive confirmation prompt (for non-interactive use).
#   --fallback-newest  If a package lacks the requested VERSION tag, keep the
#                      newest version instead of failing closed. Never deletes
#                      anything when the requested tag is present.
#   -h, --help         Show this help.
#
# Requires `gh` authenticated for github.com with package delete access.
set -euo pipefail

usage() {
  awk 'NR > 1 && /^set -euo pipefail$/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0"
}

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OWNER="${GHCR_OWNER:-hunterkennedy}"
PACKAGES=(palpal-frontend palpal-conductor)

APPLY=0
ASSUME_YES=0
FALLBACK_NEWEST=0
VERSION_ARG=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --apply) APPLY=1 ;;
    --dry-run) APPLY=0 ;;
    --yes|-y) ASSUME_YES=1 ;;
    --fallback-newest) FALLBACK_NEWEST=1 ;;
    -h|--help) usage; exit 0 ;;
    --*)
      echo "error: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      if [ -n "${VERSION_ARG}" ]; then
        echo "error: unexpected argument: $1" >&2
        exit 2
      fi
      VERSION_ARG="$1"
      ;;
  esac
  shift
done

if [ "${DRY_RUN:-0}" = "1" ]; then
  if [ "${APPLY}" = "1" ]; then
    echo "note: DRY_RUN=1 overrides --apply; no versions will be deleted"
  fi
  APPLY=0
fi

if [ -n "${VERSION_ARG}" ]; then
  VERSION="${VERSION_ARG}"
elif [ -f "${REPO_ROOT}/VERSION" ]; then
  VERSION="$(tr -d '[:space:]' < "${REPO_ROOT}/VERSION")"
else
  echo "error: no version given and ${REPO_ROOT}/VERSION is missing" >&2
  exit 1
fi

if [[ ! "${VERSION}" =~ ^[0-9A-Za-z._-]+$ ]]; then
  echo "error: invalid version tag: '${VERSION}'" >&2
  exit 1
fi

if ! command -v gh >/dev/null 2>&1; then
  echo "error: gh CLI is required to prune GHCR package versions" >&2
  exit 1
fi

has_tag() {
  local tags="$1" want="$2"
  printf ',%s,' "${tags}" | grep -Fq ",${want},"
}

PLAN_PKG=()
PLAN_ID=()
PLAN_META=()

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

  # Find the current version by its exact version tag.
  for line in "${versions[@]}"; do
    IFS=$'\t' read -r _created id tags <<< "${line}"
    if has_tag "${tags}" "${VERSION}"; then
      current_id="${id}"
      break
    fi
  done
  if [ -z "${current_id}" ]; then
    if [ "${FALLBACK_NEWEST}" != "1" ]; then
      echo "error: ${pkg} has no version tagged '${VERSION}'; refusing to prune (no versions deleted). Pass --fallback-newest to prune against the newest version instead." >&2
      exit 1
    fi
    echo "  warning: no version tagged '${VERSION}'; falling back to newest version (--fallback-newest)"
    IFS=$'\t' read -r _created current_id _tags <<< "${versions[0]}"
  fi

  # Previous = newest version with a real tag (not just :latest) that isn't current.
  for line in "${versions[@]}"; do
    IFS=$'\t' read -r _created id tags <<< "${line}"
    if [ "${id}" != "${current_id}" ] && [ -n "${tags}" ]; then
      other_tags="$(printf '%s' "${tags}" | tr ',' '\n' | grep -vx 'latest' || true)"
      if [ -n "${other_tags}" ]; then
        previous_id="${id}"
        break
      fi
    fi
  done

  echo "  keep version IDs: current=${current_id:-none} previous=${previous_id:-none}"

  for line in "${versions[@]}"; do
    IFS=$'\t' read -r created id tags <<< "${line}"
    if [ "${id}" = "${current_id}" ] || [ "${id}" = "${previous_id}" ]; then
      echo "  keep   ${id} (${created}) [${tags:--untagged-}]"
      continue
    fi

    if [ "${APPLY}" = "1" ]; then
      echo "  plan delete ${id} (${created}) [${tags:--untagged-}]"
    else
      echo "  would delete ${id} (${created}) [${tags:--untagged-}]"
    fi
    PLAN_PKG+=("${pkg}")
    PLAN_ID+=("${id}")
    PLAN_META+=("${created} [${tags:--untagged-}]")
  done
done

if [ "${#PLAN_ID[@]}" -eq 0 ]; then
  echo "Nothing to delete."
  exit 0
fi

if [ "${APPLY}" != "1" ]; then
  echo "Dry run: no versions deleted. Re-run with --apply to delete."
  exit 0
fi

if [ "${ASSUME_YES}" != "1" ]; then
  if [ ! -t 0 ]; then
    echo "error: refusing to delete non-interactively without --yes" >&2
    exit 1
  fi
  echo
  read -r -p "Delete ${#PLAN_ID[@]} package version(s)? Type 'yes' to confirm: " reply || true
  if [ "${reply:-}" != "yes" ]; then
    echo "Aborted: no versions deleted."
    exit 1
  fi
fi

for i in "${!PLAN_ID[@]}"; do
  pkg="${PLAN_PKG[$i]}"
  id="${PLAN_ID[$i]}"
  gh api --method DELETE "users/${OWNER}/packages/container/${pkg}/versions/${id}" --silent
  echo "  deleted ${pkg} ${id} (${PLAN_META[$i]})"
done
