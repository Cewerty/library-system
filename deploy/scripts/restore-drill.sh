#!/usr/bin/env bash
# Restore a pg_dump backup into a separate clean Compose project/database.
# Guards: target project/database must differ from source, target DB must end
# with _restore, and the restore project must have no existing volumes unless
# RESTORE_ALLOW_EXISTING=1 is set explicitly.
#
# Usage: restore-drill.sh [backup.dump]
# Local stand defaults: RESTORE_PROJECT=library-ops-01-restore,
# RESTORE_DB=library_ops01_restore, new project-scoped volumes.

set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_common.sh
. "$SCRIPT_DIR/_common.sh"

BACKUP_FILE="${1:-}"
load_ops_env

RESTORE_PROJECT="${RESTORE_PROJECT:-library-ops-01-restore}"
RESTORE_DB="${RESTORE_DB:-library_ops01_restore}"
RESTORE_SUBNET="${RESTORE_BACKEND_SUBNET:-172.30.42.0/24}"
: "${BACKUP_DIR:?BACKUP_DIR is required}"

require_safe_identifier RESTORE_PROJECT "$RESTORE_PROJECT"
require_safe_identifier RESTORE_DB "$RESTORE_DB"

if [[ "$RESTORE_PROJECT" == "$OPS_PROJECT_NAME" ]]; then
  echo "refusing to restore into the source Compose project" >&2
  exit 2
fi
if [[ "$RESTORE_PROJECT" != *-restore ]]; then
  echo "restore project name must end with -restore" >&2
  exit 2
fi
if [[ "$RESTORE_DB" == "$POSTGRES_DB" ]]; then
  echo "refusing to restore into the source database" >&2
  exit 2
fi
if [[ "$RESTORE_DB" != *_restore ]]; then
  echo "restore database name must end with _restore" >&2
  exit 2
fi

if [[ -z "$BACKUP_FILE" ]]; then
  BACKUP_FILE="$(ls -1t "$BACKUP_DIR"/library_*.dump 2>/dev/null | head -n 1 || true)"
fi
if [[ -z "$BACKUP_FILE" || ! -f "$BACKUP_FILE" ]]; then
  echo "backup file not found (pass a path or run backup-postgres.sh first)" >&2
  exit 2
fi
if [[ ! -f "${BACKUP_FILE}.sha256" ]]; then
  echo "checksum file is missing: ${BACKUP_FILE}.sha256" >&2
  exit 2
fi
( cd "$(dirname "$BACKUP_FILE")" && sha256sum -c "$(basename "${BACKUP_FILE}.sha256")" > /dev/null ) \
  || { echo "backup checksum verification failed" >&2; exit 1; }

TMP_ENV="$(mktemp)"
chmod 600 "$TMP_ENV"
cleanup() {
  rm -f "$TMP_ENV"
}
trap cleanup EXIT

grep -q '^POSTGRES_DB=' "$OPS_ENV_FILE" || { echo "POSTGRES_DB missing in env file" >&2; exit 2; }
grep -q '^OPS_BACKEND_SUBNET=' "$OPS_ENV_FILE" || { echo "OPS_BACKEND_SUBNET missing in env file" >&2; exit 2; }
grep -q '^TRUSTED_PROXY_CIDRS=' "$OPS_ENV_FILE" || { echo "TRUSTED_PROXY_CIDRS missing in env file" >&2; exit 2; }

sed -E \
  -e "s|^POSTGRES_DB=.*|POSTGRES_DB=${RESTORE_DB}|" \
  -e "s|^OPS_BACKEND_SUBNET=.*|OPS_BACKEND_SUBNET=${RESTORE_SUBNET}|" \
  -e "s|^TRUSTED_PROXY_CIDRS=.*|TRUSTED_PROXY_CIDRS=${RESTORE_SUBNET}|" \
  -e "s|^RESTORE_PROJECT=.*|RESTORE_PROJECT=${RESTORE_PROJECT}|" \
  -e "s|^RESTORE_DB=.*|RESTORE_DB=${RESTORE_DB}|" \
  "$OPS_ENV_FILE" > "$TMP_ENV"

if ! grep -q "^POSTGRES_DB=${RESTORE_DB}$" "$TMP_ENV"; then
  echo "failed to derive isolated restore env" >&2
  exit 2
fi

# Never print the derived env; it contains the same synthetic/secret values.
# Reload the derived values into the shell as well: exported variables from the
# source env take precedence over `docker compose --env-file` and would
# otherwise reuse the source database/subnet in the restore project.
set -a
# shellcheck disable=SC1090
. "$TMP_ENV"
set +a
export OPS_ENV_FILE="$TMP_ENV"
init_ops_compose "$RESTORE_PROJECT"

EXISTING="$(docker volume ls -q --filter "label=com.docker.compose.project=${RESTORE_PROJECT}")"
EXISTING_CONTAINERS="$(docker ps -aq --filter "label=com.docker.compose.project=${RESTORE_PROJECT}")"
if [[ -n "$EXISTING$EXISTING_CONTAINERS" && "${RESTORE_ALLOW_EXISTING:-0}" != "1" ]]; then
  echo "restore project already has volumes/containers; use new volumes or set RESTORE_ALLOW_EXISTING=1 only for an explicit re-drill" >&2
  exit 2
fi

BACKUP_EPOCH="$(stat -c %Y "$BACKUP_FILE")"
BACKUP_SHA="$(awk '{print $1}' "${BACKUP_FILE}.sha256")"
BACKUP_SIZE="$(stat -c %s "$BACKUP_FILE")"
RECOVERY_POINT_UTC="$(date -u -d "@${BACKUP_EPOCH}" +%Y-%m-%dT%H:%M:%SZ)"

TOTAL_START="$(date +%s)"
"${OPS_COMPOSE[@]}" up -d --wait postgres
DB_START="$(date +%s)"

RESTORE_START="$(date +%s)"
"${OPS_COMPOSE[@]}" exec -T -u postgres postgres \
  pg_restore --exit-on-error --no-owner --no-privileges --single-transaction \
  -U "$POSTGRES_USER" -d "$RESTORE_DB" < "$BACKUP_FILE"
RESTORE_END="$(date +%s)"

verify_count() {
  local label="$1"
  local query="$2"
  local value
  value="$("${OPS_COMPOSE[@]}" exec -T -u postgres postgres \
    psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$RESTORE_DB" -tAc "$query" | tr -d '[:space:]')"
  if [[ ! "$value" =~ ^[0-9]+$ || "$value" -lt 1 ]]; then
    echo "restore verification failed: ${label}=${value}" >&2
    exit 1
  fi
  printf '%s=%s\n' "$label" "$value" >&2
}

verify_count "user_role_join" \
  "SELECT count(*) FROM accounts_user u JOIN accounts_userrole ur ON ur.user_id = u.id WHERE u.username = 'ops01_synthetic_reader' AND ur.role = 'reader';"
verify_count "loan_book_copy_reader_join" \
  "SELECT count(*) FROM circulation_loan l JOIN catalog_bookcopy bc ON bc.id = l.copy_id JOIN catalog_book b ON b.id = bc.book_id JOIN accounts_user u ON u.id = l.reader_id WHERE u.username = 'ops01_synthetic_reader' AND b.title = 'OPS-01 synthetic book' AND bc.inventory_number = 'OPS01-SYN-001' AND l.status = 'ACTIVE';"
verify_count "book_author_join" \
  "SELECT count(*) FROM catalog_book_authors ba JOIN catalog_book b ON b.id = ba.book_id JOIN catalog_author a ON a.id = ba.author_id WHERE b.title = 'OPS-01 synthetic book' AND a.name = 'OPS-01 Synthetic Author';"
verify_count "audit_loan_join" \
  "SELECT count(*) FROM audit_auditevent ae JOIN circulation_loan l ON l.id = ae.entity_id AND ae.entity_type = 'loan' WHERE ae.action = 'loan.issued' AND ae.correlation_id = '11111111-1111-4111-8111-111111111111' AND l.copy_id = (SELECT id FROM catalog_bookcopy WHERE inventory_number = 'OPS01-SYN-001');"

VERIFIED="$(date +%s)"
RESTORE_SECONDS="$(( RESTORE_END - RESTORE_START ))"
TOTAL_SECONDS="$(( VERIFIED - TOTAL_START ))"
BACKUP_AGE="$(( RESTORE_START - BACKUP_EPOCH ))"

ARTIFACT_DIR="${OPS_ARTIFACT_DIR:-$ROOT_DIR/deploy/.artifacts}"
mkdir -p "$ARTIFACT_DIR"
umask 077
EVIDENCE_FILE="${ARTIFACT_DIR}/restore-drill-$(date -u +%Y%m%dT%H%M%SZ).json"
printf '{"event":"restore_drill","status":"success","source_db":"%s","target_db":"%s","restore_project":"%s","backup_file":"%s","backup_size_bytes":%s,"backup_sha256":"%s","recovery_point_utc":"%s","backup_age_at_restore_start_seconds":%s,"rpo_target_hours":24,"restore_seconds":%s,"total_seconds":%s,"rto_target_seconds":7200,"verified_queries":["user_role_join","loan_book_copy_reader_join","book_author_join","audit_loan_join"],"offsite_confirmed":false}\n' \
  "$POSTGRES_DB" "$RESTORE_DB" "$RESTORE_PROJECT" "$(basename "$BACKUP_FILE")" \
  "$BACKUP_SIZE" "$BACKUP_SHA" "$RECOVERY_POINT_UTC" "$BACKUP_AGE" \
  "$RESTORE_SECONDS" "$TOTAL_SECONDS" > "$EVIDENCE_FILE"
chmod 600 "$EVIDENCE_FILE"

if [[ "${RESTORE_KEEP_RUNNING:-0}" != "1" ]]; then
  # Stop containers but preserve project-scoped restore volumes for inspection.
  "${OPS_COMPOSE[@]}" down
fi

printf '{"event":"restore_drill","status":"success","target_db":"%s","restore_project":"%s","restore_seconds":%s,"total_seconds":%s,"recovery_point_utc":"%s","backup_age_seconds":%s,"evidence_file":"%s","offsite_confirmed":false}\n' \
  "$RESTORE_DB" "$RESTORE_PROJECT" "$RESTORE_SECONDS" "$TOTAL_SECONDS" \
  "$RECOVERY_POINT_UTC" "$BACKUP_AGE" "$EVIDENCE_FILE"
