#!/usr/bin/env bash
# PostgreSQL pg_dump backup with local integrity validation, optional protected
# off-site delivery (rclone) and status file for health monitoring.
# Valkey counters are intentionally excluded (ADR-0010).
# Usage: backup-postgres.sh   (env loaded from $OPS_ENV_FILE or deploy/.env.production)

set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_common.sh
. "$SCRIPT_DIR/_common.sh"

load_ops_env
init_ops_compose "$OPS_PROJECT_NAME"

: "${BACKUP_DIR:?BACKUP_DIR is required}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
BACKUP_OFFSITE_REQUIRED="${BACKUP_OFFSITE_REQUIRED:-true}"
BACKUP_OFFSITE_REMOTE="${BACKUP_OFFSITE_REMOTE:-}"
RCLONE_CONFIG="${RCLONE_CONFIG:-/etc/library/rclone.conf}"

umask 077
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR" 2>/dev/null || true

STAGE="init"
TMP_FILE=""
OUT_FILE=""
STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
START_EPOCH="$(date +%s)"
STATUS_FILE="$BACKUP_DIR/last-backup.json"

write_failure() {
  local code=$?
  if [[ -n "${TMP_FILE:-}" && -f "$TMP_FILE" ]]; then
    rm -f "$TMP_FILE"
  fi
  local at
  at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  printf '{"status":"failed","stage":"%s","exit_code":%s,"at":"%s","source_db":"%s"}\n' \
    "$STAGE" "$code" "$at" "$POSTGRES_DB" > "$STATUS_FILE" 2>/dev/null || true
  chmod 600 "$STATUS_FILE" 2>/dev/null || true
  echo "backup failed at stage=${STAGE} exit_code=${code}" >&2
  exit "$code"
}
trap write_failure ERR

STAGE="dump"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="$BACKUP_DIR/library_${POSTGRES_DB}_${TIMESTAMP}.dump"
TMP_FILE="${OUT_FILE}.partial"

# Run as OS user postgres inside the container (local socket trust) so the DB
# password never appears in host process arguments.
"${OPS_COMPOSE[@]}" exec -T -u postgres postgres \
  pg_dump --format=custom --compress=6 --no-owner --no-privileges \
  -U "$POSTGRES_USER" -d "$POSTGRES_DB" > "$TMP_FILE"

STAGE="integrity"
if [[ ! -s "$TMP_FILE" ]]; then
  echo "pg_dump produced an empty file" >&2
  false
fi
"${OPS_COMPOSE[@]}" exec -T -u postgres postgres pg_restore --list < "$TMP_FILE" > /dev/null
mv "$TMP_FILE" "$OUT_FILE"
TMP_FILE=""
SHA="$(sha256sum "$OUT_FILE" | awk '{print $1}')"
printf '%s  %s\n' "$SHA" "$(basename "$OUT_FILE")" > "${OUT_FILE}.sha256"
chmod 600 "$OUT_FILE" "${OUT_FILE}.sha256"
SIZE="$(stat -c %s "$OUT_FILE")"

STAGE="offsite"
OFFSITE_STATUS="local_profile_only"
if [[ "$BACKUP_OFFSITE_REQUIRED" != "true" && "${BACKUP_OFFSITE_RISK_ACCEPTED:-false}" == "true" ]]; then
  OFFSITE_STATUS="local_only_risk_accepted"
fi
OFFSITE_UPLOADED=false
OFFSITE_VERIFIED=false
REMOTE_BASE="${BACKUP_OFFSITE_REMOTE%/}"

if [[ "$BACKUP_OFFSITE_REQUIRED" == "true" ]]; then
  if [[ -z "$REMOTE_BASE" || "$REMOTE_BASE" == *CHANGE_ME* ]]; then
    echo "BACKUP_OFFSITE_REMOTE is required when BACKUP_OFFSITE_REQUIRED=true" >&2
    false
  fi
  if ! command -v rclone >/dev/null 2>&1; then
    echo "rclone is required for off-site backup delivery" >&2
    false
  fi
  if [[ ! -r "$RCLONE_CONFIG" ]]; then
    echo "rclone config is missing or unreadable: $RCLONE_CONFIG" >&2
    false
  fi
  rclone --config "$RCLONE_CONFIG" copyto "$OUT_FILE" "$REMOTE_BASE/$(basename "$OUT_FILE")"
  OFFSITE_UPLOADED=true
  rclone --config "$RCLONE_CONFIG" copyto \
    "${OUT_FILE}.sha256" "$REMOTE_BASE/$(basename "${OUT_FILE}.sha256")"
  # Verify remote object presence/size/hash via rclone check.
  rclone --config "$RCLONE_CONFIG" check "$BACKUP_DIR" "$REMOTE_BASE" \
    --include "$(basename "$OUT_FILE")" \
    --include "$(basename "${OUT_FILE}.sha256")"
  OFFSITE_VERIFIED=true
  OFFSITE_STATUS="rclone_verified"
elif [[ -n "$REMOTE_BASE" && "$REMOTE_BASE" != *CHANGE_ME* ]]; then
  if ! command -v rclone >/dev/null 2>&1; then
    echo "rclone is required for configured off-site delivery" >&2
    false
  fi
  rclone --config "$RCLONE_CONFIG" copyto "$OUT_FILE" "$REMOTE_BASE/$(basename "$OUT_FILE")"
  rclone --config "$RCLONE_CONFIG" copyto \
    "${OUT_FILE}.sha256" "$REMOTE_BASE/$(basename "${OUT_FILE}.sha256")"
  rclone --config "$RCLONE_CONFIG" check "$BACKUP_DIR" "$REMOTE_BASE" \
    --include "$(basename "$OUT_FILE")" \
    --include "$(basename "${OUT_FILE}.sha256")"
  OFFSITE_UPLOADED=true
  OFFSITE_VERIFIED=true
  OFFSITE_STATUS="rclone_verified"
fi

STAGE="retention"
find "$BACKUP_DIR" -maxdepth 1 -type f -name 'library_*.dump' -mtime "+$BACKUP_RETENTION_DAYS" -delete
find "$BACKUP_DIR" -maxdepth 1 -type f -name 'library_*.dump.sha256' -mtime "+$BACKUP_RETENTION_DAYS" -delete

STAGE="status"
FINISHED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
DURATION="$(( $(date +%s) - START_EPOCH ))"
printf '{"status":"success","started_at":"%s","finished_at":"%s","duration_seconds":%s,"source_db":"%s","filename":"%s","size_bytes":%s,"sha256":"%s","integrity":"pg_restore_list_ok","offsite_required":%s,"offsite_status":"%s","offsite_uploaded":%s,"offsite_verified":%s}\n' \
  "$STARTED_AT" "$FINISHED_AT" "$DURATION" "$POSTGRES_DB" "$(basename "$OUT_FILE")" \
  "$SIZE" "$SHA" "$(json_bool "$BACKUP_OFFSITE_REQUIRED")" "$OFFSITE_STATUS" \
  "$(json_bool "$OFFSITE_UPLOADED")" "$(json_bool "$OFFSITE_VERIFIED")" > "${STATUS_FILE}.tmp"
chmod 600 "${STATUS_FILE}.tmp"
mv "${STATUS_FILE}.tmp" "$STATUS_FILE"
trap - ERR

printf '{"event":"postgres_backup","status":"success","filename":"%s","size_bytes":%s,"duration_seconds":%s,"offsite_status":"%s"}\n' \
  "$(basename "$OUT_FILE")" "$SIZE" "$DURATION" "$OFFSITE_STATUS"
