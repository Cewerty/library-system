#!/usr/bin/env bash
# Run an allow-listed Django management command as a bounded one-shot Compose
# service. Used by systemd timers for clearsessions and cleanup_auth_state.

set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_common.sh
. "$SCRIPT_DIR/_common.sh"

if [[ "$#" -ne 1 ]]; then
  echo "usage: run-manage.sh <clearsessions|cleanup_auth_state|sync_college_directory>" >&2
  exit 2
fi

COMMAND="$1"
SERVICE="manage"
case "$COMMAND" in
  clearsessions|cleanup_auth_state) ;;
  sync_college_directory)
    SERVICE="sync-directory"
    ;;
  *)
    echo "management command is not allow-listed: $COMMAND" >&2
    exit 2
    ;;
esac

load_ops_env
init_ops_compose "$OPS_PROJECT_NAME"

START_EPOCH="$(date +%s)"
# shellcheck disable=SC2317
on_fail() {
  local code=$?
  printf '{"event":"manage_command","command":"%s","status":"failed","exit_code":%s,"duration_seconds":%s}\n' \
    "$COMMAND" "$code" "$(( $(date +%s) - START_EPOCH ))"
  exit "$code"
}
trap on_fail ERR

"${OPS_COMPOSE[@]}" run --rm --no-deps "$SERVICE" "$COMMAND"
printf '{"event":"manage_command","command":"%s","status":"success","duration_seconds":%s}\n' \
  "$COMMAND" "$(( $(date +%s) - START_EPOCH ))"
