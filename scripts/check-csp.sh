#!/usr/bin/env bash
# Runtime CSP-nonce smoke check for the built Next.js standalone server.
#
# Starts the standalone server on a free local port, requests a page, and
# asserts:
#   * Content-Security-Policy header has script-src with a nonce and
#     'strict-dynamic', and no 'unsafe-inline'
#   * rendered HTML contains <script ... nonce="..."> matching that header nonce
#
# Usage: scripts/check-csp.sh [frontend-dir] [path]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FRONTEND_DIR="${1:-$REPO_ROOT/palpal-frontend}"
CHECK_PATH="${2:-/about}"
TIMEOUT_SECONDS="${CSP_CHECK_TIMEOUT_SECONDS:-30}"

SERVER_JS="$FRONTEND_DIR/.next/standalone/server.js"
if [[ ! -f "$SERVER_JS" ]]; then
  echo "error: $SERVER_JS not found; run 'npm run build' first" >&2
  exit 1
fi

TMP_DIR="$(mktemp -d)"
HEADERS_FILE="$TMP_DIR/headers.txt"
BODY_FILE="$TMP_DIR/body.html"
LOG_FILE="$TMP_DIR/server.log"
SERVER_PID=""

cleanup() {
  local status=$?
  trap - EXIT INT TERM
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill "$SERVER_PID" 2>/dev/null || true
    for _ in 1 2 3 4 5; do
      kill -0 "$SERVER_PID" 2>/dev/null || break
      sleep 0.2
    done
    if kill -0 "$SERVER_PID" 2>/dev/null; then
      kill -9 "$SERVER_PID" 2>/dev/null || true
    fi
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  if [[ "$status" -ne 0 && -f "$LOG_FILE" ]]; then
    echo "--- standalone server log ---" >&2
    cat "$LOG_FILE" >&2
  fi
  rm -rf "$TMP_DIR"
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

PORT="${CSP_CHECK_PORT:-$(python3 - <<'PY'
import socket

with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])
PY
)}"

cd "$FRONTEND_DIR"
HOSTNAME=127.0.0.1 PORT="$PORT" NODE_ENV=production \
  node .next/standalone/server.js >"$LOG_FILE" 2>&1 &
SERVER_PID=$!

URL="http://127.0.0.1:${PORT}${CHECK_PATH}"
deadline=$((SECONDS + TIMEOUT_SECONDS))
ready=0
while (( SECONDS < deadline )); do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "error: standalone server exited before becoming ready" >&2
    exit 1
  fi
  if curl -fs --max-time 5 -D "$HEADERS_FILE" -o "$BODY_FILE" "$URL" 2>/dev/null; then
    ready=1
    break
  fi
  sleep 0.5
done
if (( ready == 0 )); then
  echo "error: timed out after ${TIMEOUT_SECONDS}s waiting for $URL" >&2
  exit 1
fi

python3 - "$HEADERS_FILE" "$BODY_FILE" <<'PY'
import re
import sys

headers_path, body_path = sys.argv[1:3]
with open(headers_path, "r", encoding="latin-1") as fh:
    raw_headers = fh.read()
with open(body_path, "r", encoding="utf-8") as fh:
    body = fh.read()

csp_values = []
for line in raw_headers.splitlines():
    name, sep, value = line.partition(":")
    if sep and name.strip().lower() == "content-security-policy":
        csp_values.append(value.strip())
if not csp_values:
    sys.exit("FAIL: response has no Content-Security-Policy header")
if len(csp_values) != 1:
    sys.exit(
        f"FAIL: expected one Content-Security-Policy header, got {len(csp_values)}: {csp_values}"
    )
csp = csp_values[0]

directives = {}
for part in csp.split(";"):
    tokens = part.strip().split()
    if tokens:
        directives[tokens[0].lower()] = tokens[1:]

script_src = directives.get("script-src")
if not script_src:
    sys.exit(f"FAIL: CSP has no script-src directive: {csp}")
if "'strict-dynamic'" not in script_src:
    sys.exit(f"FAIL: script-src lacks 'strict-dynamic': {script_src}")
if "'unsafe-inline'" in script_src:
    sys.exit(f"FAIL: script-src must not allow 'unsafe-inline': {script_src}")
nonce_tokens = [
    token
    for token in script_src
    if token.startswith("'nonce-") and token.endswith("'")
]
if len(nonce_tokens) != 1:
    sys.exit(f"FAIL: script-src must contain exactly one nonce source: {script_src}")
nonce = nonce_tokens[0][len("'nonce-") : -1]
if not nonce:
    sys.exit("FAIL: CSP nonce is empty")

script_tags = re.findall(r"<script\b[^>]*>", body, flags=re.IGNORECASE)
if not script_tags:
    sys.exit("FAIL: response HTML contains no <script> tags")
html_nonces = []
for tag in script_tags:
    match = re.search(r'\bnonce="([^"]*)"', tag, flags=re.IGNORECASE)
    if match:
        html_nonces.append(match.group(1))
if not html_nonces:
    sys.exit("FAIL: response HTML scripts have no nonce attribute")
if nonce not in html_nonces:
    sys.exit(
        f"FAIL: CSP header nonce {nonce!r} not found on any <script> tag "
        f"(found {sorted(set(html_nonces))!r})"
    )
other_nonces = [value for value in html_nonces if value != nonce]
if other_nonces:
    sys.exit(
        f"FAIL: script tags use nonce(s) not matching the header: "
        f"{sorted(set(other_nonces))!r}"
    )
print(
    f"OK: CSP nonce matches header ({len(html_nonces)} script tag(s) checked)"
)
PY
