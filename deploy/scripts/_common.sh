#!/usr/bin/env bash
# Shared helpers for OPS-01 ops scripts. Source only; never prints secrets.

set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DEFAULT_ENV_FILE="${ROOT_DIR}/deploy/.env.production"

OPS_COMPOSE=()

load_ops_env() {
  local env_file="${1:-${OPS_ENV_FILE:-$DEFAULT_ENV_FILE}}"
  if [[ ! -f "$env_file" ]]; then
    echo "missing env file: $env_file" >&2
    exit 2
  fi
  export OPS_ENV_FILE="$env_file"
  set -a
  # shellcheck disable=SC1090
  . "$env_file"
  set +a
  : "${OPS_PROJECT_NAME:?OPS_PROJECT_NAME is required}"
  : "${POSTGRES_DB:?POSTGRES_DB is required}"
  : "${POSTGRES_USER:?POSTGRES_USER is required}"
}

init_ops_compose() {
  local project="$1"
  local env_file="${OPS_ENV_FILE:-$DEFAULT_ENV_FILE}"
  OPS_COMPOSE=(
    docker compose
    --env-file "$env_file"
    -f "$ROOT_DIR/compose.production.yaml"
  )
  if [[ -n "${OPS_EXTRA_COMPOSE_FILE:-}" ]]; then
    OPS_COMPOSE+=(-f "$ROOT_DIR/${OPS_EXTRA_COMPOSE_FILE}")
  fi
  OPS_COMPOSE+=(-p "$project")
}

require_safe_identifier() {
  local name="$1"
  local value="$2"
  if [[ ! "$value" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]]; then
    echo "invalid identifier for $name" >&2
    exit 2
  fi
}

json_bool() {
  if [[ "$1" == "true" ]]; then
    printf 'true'
  else
    printf 'false'
  fi
}
