#!/usr/bin/env bash
# HTTPS/perimeter smoke checks for a running production stand.
# Usage: smoke.sh [https_base_url] [http_base_url]
# Local stand example:
#   CURL_CA_BUNDLE=/tmp/ops01-root.crt \
#     deploy/scripts/smoke.sh https://localhost:18443 http://localhost:18104

set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_common.sh
. "$SCRIPT_DIR/_common.sh"

load_ops_env
init_ops_compose "$OPS_PROJECT_NAME"

BASE_URL="${1:-${SMOKE_BASE_URL:-https://${APP_DOMAIN}}}"
HTTP_URL="${2:-${SMOKE_HTTP_URL:-http://${APP_DOMAIN}}}"
BASE_URL="${BASE_URL%/}"
HTTP_URL="${HTTP_URL%/}"

CURL=(curl --silent --show-error --max-time 10)
if [[ -n "${CURL_CA_BUNDLE:-}" ]]; then
  CURL+=(--cacert "$CURL_CA_BUNDLE")
fi

expect_status() {
  local expected="$1"
  local url="$2"
  local code
  code="$("${CURL[@]}" -o /dev/null -w '%{http_code}' "$url" || true)"
  if [[ "$code" != "$expected" ]]; then
    echo "smoke failed: ${url} expected HTTP ${expected}, got ${code}" >&2
    exit 1
  fi
}

expect_status 200 "${BASE_URL}/healthz"
expect_status 200 "${BASE_URL}/readyz"

HEADERS="$("${CURL[@]}" -D - -o /dev/null "${BASE_URL}/healthz")"
grep -qi '^strict-transport-security:' <<< "$HEADERS" || {
  echo "smoke failed: missing Strict-Transport-Security" >&2
  exit 1
}
grep -qi '^x-request-id:' <<< "$HEADERS" || {
  echo "smoke failed: missing X-Request-ID (ADR-0020 correlation middleware required)" >&2
  exit 1
}
grep -qi '^x-correlation-id:' <<< "$HEADERS" || {
  echo "smoke failed: missing X-Correlation-ID (ADR-0020 correlation middleware required)" >&2
  exit 1
}

if [[ -n "$HTTP_URL" && "$HTTP_URL" != "-" ]]; then
  HTTP_CODE="$(curl --silent --show-error --max-time 10 -o /dev/null -w '%{http_code}' "${HTTP_URL}/healthz" || true)"
  if [[ "$HTTP_CODE" != "301" && "$HTTP_CODE" != "308" ]]; then
    echo "smoke failed: HTTP ingress did not redirect to HTTPS (got ${HTTP_CODE})" >&2
    exit 1
  fi
fi

# Spoofed client forwarding headers must not downgrade HTTPS or confuse the
# single trusted client IP; Caddy overwrites them from connection facts.
SPOOF_CODE="$("${CURL[@]}" -o /dev/null -w '%{http_code}' \
  -H 'X-Forwarded-For: 203.0.113.10' \
  -H 'X-Forwarded-Proto: http' \
  "${BASE_URL}/healthz" || true)"
if [[ "$SPOOF_CODE" != "200" ]]; then
  echo "smoke failed: spoofed X-Forwarded-Proto affected HTTPS response (${SPOOF_CODE})" >&2
  exit 1
fi

ASSET_PATH="$("${OPS_COMPOSE[@]}" exec -T app python -c '
import json
from pathlib import Path
manifest = json.loads(Path("static/dist/.vite/manifest.json").read_text(encoding="utf-8"))
entry = manifest.get("frontend/src/main.ts") or manifest.get("main") or {}
css = entry.get("css") or []
asset = css[0] if css else entry.get("file")
if not asset:
    raise SystemExit("no Vite asset in manifest")
print("/static/dist/" + asset)
' | tr -d '\r')"
if [[ -z "$ASSET_PATH" ]]; then
  echo "smoke failed: cannot resolve Vite asset path" >&2
  exit 1
fi
STATIC_RESULT="$("${CURL[@]}" -o /dev/null -w '%{http_code} %{size_download}' "${BASE_URL}${ASSET_PATH}" || true)"
read -r STATIC_CODE STATIC_SIZE <<< "$STATIC_RESULT"
if [[ "$STATIC_CODE" != "200" || "${STATIC_SIZE:-0}" -le 0 ]]; then
  echo "smoke failed: static asset ${ASSET_PATH} status=${STATIC_CODE} size=${STATIC_SIZE:-0}" >&2
  exit 1
fi

printf '{"event":"smoke","status":"ok","base_url":"%s","checks":["healthz","readyz","hsts","request_id","correlation_id","https_redirect","forwarded_spoof","static"],"static_asset":"%s"}\n' \
  "$BASE_URL" "$ASSET_PATH"
