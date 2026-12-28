#!/usr/bin/env bash
# Runtime CSP-nonce smoke check for the built Next.js standalone server.
#
# Starts the standalone server on a free local port, requests the configured
# page plus a dotted non-asset 404 path, and asserts:
#   * Content-Security-Policy header has script-src with a nonce and
#     'strict-dynamic', and no 'unsafe-inline' or 'unsafe-eval'
#   * EVERY rendered <script> tag has a nonce matching that header nonce
#   * nonces differ across requests
#   * /foo.bar (not a static asset) still gets CSP with matching script nonces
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
HEADERS_FILE2="$TMP_DIR/headers2.txt"
BODY_FILE2="$TMP_DIR/body2.html"
DOT_HEADERS_FILE="$TMP_DIR/dot-headers.txt"
DOT_BODY_FILE="$TMP_DIR/dot-body.html"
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
# Start with explicit test-only runtime secrets so the check works against a
# fresh build and never reads real credentials from the caller's environment.
env \
  -u ADMIN_PASSWORD -u ADMIN_PASSWORD_FILE -u ADMIN_PASSWORD_HASH_FILE \
  -u CONDUCTOR_ADMIN_KEY_FILE -u JWT_SECRET_FILE -u TRUSTED_PROXY_HEADER \
  HOSTNAME=127.0.0.1 PORT="$PORT" NODE_ENV=production \
  CONDUCTOR_URL="http://127.0.0.1:9" \
  CONDUCTOR_ADMIN_KEY="csp-check-conductor-admin-key" \
  JWT_SECRET="csp-check-jwt-secret-with-at-least-32-characters" \
  ADMIN_PASSWORD_HASH="scrypt:16384:8:1:b-EuMnUzoxfW0x4I0fHAdQ:3RkRHkDvGTdLjYCaAsmu6ABOz7YJKATDijwvU6L9BOlmvh7cTUCjEig2p5iDEPl7_qiP0I6LujIMYzDlMecSGA" \
  NEXT_TELEMETRY_DISABLED=1 \
  node .next/standalone/server.js >"$LOG_FILE" 2>&1 &
SERVER_PID=$!

URL="http://127.0.0.1:${PORT}${CHECK_PATH}"
DOT_URL="http://127.0.0.1:${PORT}/foo.bar"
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

curl -fsS --max-time 5 -D "$HEADERS_FILE2" -o "$BODY_FILE2" "$URL"
DOT_STATUS="$(curl -sS --max-time 5 -D "$DOT_HEADERS_FILE" -o "$DOT_BODY_FILE" -w '%{http_code}' "$DOT_URL")"
if [[ "$DOT_STATUS" != "404" ]]; then
  echo "error: expected 404 for $DOT_URL, got $DOT_STATUS" >&2
  exit 1
fi

python3 - "$HEADERS_FILE" "$BODY_FILE" "$HEADERS_FILE2" "$BODY_FILE2" "$DOT_HEADERS_FILE" "$DOT_BODY_FILE" <<'PY'
import re
import sys

headers_path, body_path, headers2_path, body2_path, dot_headers_path, dot_body_path = sys.argv[1:7]


def read(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def parse_csp(headers_path, label):
    with open(headers_path, "r", encoding="latin-1") as fh:
        raw_headers = fh.read()
    csp_values = []
    for line in raw_headers.splitlines():
        name, sep, value = line.partition(":")
        if sep and name.strip().lower() == "content-security-policy":
            csp_values.append(value.strip())
    if not csp_values:
        sys.exit(f"FAIL: {label} has no Content-Security-Policy header")
    if len(csp_values) != 1:
        sys.exit(
            f"FAIL: {label} expected one Content-Security-Policy header, got {len(csp_values)}: {csp_values}"
        )
    csp = csp_values[0]
    directives = {}
    for part in csp.split(";"):
        tokens = part.strip().split()
        if tokens:
            directives[tokens[0].lower()] = tokens[1:]
    script_src = directives.get("script-src")
    if not script_src:
        sys.exit(f"FAIL: {label} CSP has no script-src directive: {csp}")
    if "'strict-dynamic'" not in script_src:
        sys.exit(f"FAIL: {label} script-src lacks 'strict-dynamic': {script_src}")
    if "'unsafe-inline'" in script_src:
        sys.exit(f"FAIL: {label} script-src must not allow 'unsafe-inline': {script_src}")
    if "'unsafe-eval'" in script_src:
        sys.exit(f"FAIL: {label} script-src must not allow 'unsafe-eval' in production: {script_src}")
    nonce_tokens = [
        token
        for token in script_src
        if token.startswith("'nonce-") and token.endswith("'")
    ]
    if len(nonce_tokens) != 1:
        sys.exit(f"FAIL: {label} script-src must contain exactly one nonce source: {script_src}")
    nonce = nonce_tokens[0][len("'nonce-") : -1]
    if not nonce:
        sys.exit(f"FAIL: {label} CSP nonce is empty")
    return nonce


def check_scripts(body, nonce, label, require_scripts):
    script_tags = re.findall(r"<script\b[^>]*>", body, flags=re.IGNORECASE)
    if require_scripts and not script_tags:
        sys.exit(f"FAIL: {label} response HTML contains no <script> tags")
    for tag in script_tags:
        match = re.search(r"""\bnonce\s*=\s*(?:"([^"]*)"|'([^']*)')""", tag, flags=re.IGNORECASE)
        if not match:
            sys.exit(f"FAIL: {label} has <script> tag without nonce: {tag[:160]}")
        value = match.group(1) if match.group(1) is not None else match.group(2)
        if value != nonce:
            sys.exit(
                f"FAIL: {label} script nonce {value!r} does not match header nonce {nonce!r}"
            )
    return len(script_tags)


nonce = parse_csp(headers_path, "initial response")
script_count = check_scripts(read(body_path), nonce, "initial response", True)
print(f"OK: initial response CSP nonce matches all {script_count} script tag(s)")

nonce2 = parse_csp(headers2_path, "second response")
if nonce2 == nonce:
    sys.exit(f"FAIL: CSP nonce was reused across requests: {nonce!r}")
check_scripts(read(body2_path), nonce2, "second response", True)
print("OK: CSP nonce differs across requests")

dot_nonce = parse_csp(dot_headers_path, "/foo.bar response")
dot_count = check_scripts(read(dot_body_path), dot_nonce, "/foo.bar response", False)
print(f"OK: /foo.bar 404 has CSP and all {dot_count} script tag(s) match its nonce")
PY
