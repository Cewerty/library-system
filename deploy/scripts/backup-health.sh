#!/usr/bin/env bash
# Check latest PostgreSQL backup success, age (RPO <= BACKUP_MAX_AGE_HOURS by
# default 24h), local integrity and off-site verification state.
# Exits non-zero on any failed condition; prints JSON for journald/monitoring.

set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_common.sh
. "$SCRIPT_DIR/_common.sh"

load_ops_env

: "${BACKUP_DIR:?BACKUP_DIR is required}"
MAX_AGE_HOURS="${BACKUP_MAX_AGE_HOURS:-24}"
OFFSITE_REQUIRED="${BACKUP_OFFSITE_REQUIRED:-true}"
STATUS_FILE="$BACKUP_DIR/last-backup.json"

fail() {
  printf '{"event":"backup_health","status":"failed","reason":"%s"}\n' "$1"
  exit 1
}

[[ -f "$STATUS_FILE" ]] || fail "missing_status"
grep -q '"status":"success"' "$STATUS_FILE" || fail "last_backup_failed"

DUMP_NAME="$(sed -n 's/.*"filename":"\([^"]*\)".*/\1/p' "$STATUS_FILE" | head -n 1)"
[[ -n "$DUMP_NAME" ]] || fail "missing_filename"
DUMP_PATH="$BACKUP_DIR/$DUMP_NAME"
[[ -f "$DUMP_PATH" ]] || fail "missing_dump_file"
[[ -f "${DUMP_PATH}.sha256" ]] || fail "missing_checksum"

( cd "$BACKUP_DIR" && sha256sum -c "$(basename "${DUMP_PATH}.sha256")" > /dev/null 2>&1 ) \
  || fail "checksum_mismatch"

REMOTE_VERIFIED="$(grep -o '"offsite_verified":true' "$STATUS_FILE" || true)"
if [[ "$OFFSITE_REQUIRED" == "true" && -z "$REMOTE_VERIFIED" ]]; then
  fail "offsite_not_verified"
fi

NOW="$(date +%s)"
MTIME="$(stat -c %Y "$DUMP_PATH")"
AGE="$(( NOW - MTIME ))"
MAX_AGE="$(( MAX_AGE_HOURS * 3600 ))"
if (( AGE > MAX_AGE )); then
  fail "backup_too_old"
fi

printf '{"event":"backup_health","status":"ok","backup_age_seconds":%s,"max_age_seconds":%s,"offsite_required":%s,"offsite_verified":%s}\n' \
  "$AGE" "$MAX_AGE" "$(json_bool "$OFFSITE_REQUIRED")" \
  "$([[ -n "$REMOTE_VERIFIED" ]] && echo true || echo false)"
