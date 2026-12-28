#!/usr/bin/env bash
# Validate an OPS-01 env file without printing secret values.
# Usage: check-env.sh [path/to/env-file] [--allow-local-profile]

set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_common.sh
. "$SCRIPT_DIR/_common.sh"

ENV_FILE="${1:-${OPS_ENV_FILE:-$DEFAULT_ENV_FILE}}"
ALLOW_LOCAL=0
if [[ "${2:-}" == "--allow-local-profile" ]]; then
  ALLOW_LOCAL=1
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "env file not found: $ENV_FILE" >&2
  exit 2
fi

load_ops_env "$ENV_FILE"

REQUIRED=(
  APP_DOMAIN CADDY_TLS DJANGO_SECRET_KEY JWT_SECRET_KEY DJANGO_ALLOWED_HOSTS
  DJANGO_CSRF_TRUSTED_ORIGINS OPS_BACKEND_SUBNET TRUSTED_PROXY_CIDRS
  POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD VALKEY_URL OPS_PROJECT_NAME
  BACKUP_DIR BACKUP_OFFSITE_REQUIRED
)

for name in "${REQUIRED[@]}"; do
  value="${!name:-}"
  if [[ -z "$value" ]]; then
    echo "missing required env: $name" >&2
    exit 2
  fi
  if [[ "$value" == *CHANGE_ME* || "$value" == *REPLACE_ME* ]]; then
    echo "placeholder is not replaced: $name" >&2
    exit 2
  fi
done

if (( ${#DJANGO_SECRET_KEY} < 50 )); then
  echo "DJANGO_SECRET_KEY must be at least 50 characters" >&2
  exit 2
fi

if (( ${#JWT_SECRET_KEY} < 32 )); then
  echo "JWT_SECRET_KEY must be at least 32 characters" >&2
  exit 2
fi

if [[ "$DJANGO_CSRF_TRUSTED_ORIGINS" != https://* ]]; then
  echo "DJANGO_CSRF_TRUSTED_ORIGINS must use https://" >&2
  exit 2
fi

if [[ "$TRUSTED_PROXY_CIDRS" != "$OPS_BACKEND_SUBNET" ]]; then
  echo "TRUSTED_PROXY_CIDRS must match OPS_BACKEND_SUBNET for this single-network stand" >&2
  exit 2
fi

require_safe_identifier POSTGRES_DB "$POSTGRES_DB"
require_safe_identifier POSTGRES_USER "$POSTGRES_USER"
require_safe_identifier OPS_PROJECT_NAME "$OPS_PROJECT_NAME"

if [[ "$BACKUP_OFFSITE_REQUIRED" == "true" ]]; then
  if [[ -z "${BACKUP_OFFSITE_REMOTE:-}" || "${BACKUP_OFFSITE_REMOTE:-}" == *CHANGE_ME* ]]; then
    echo "BACKUP_OFFSITE_REMOTE must be configured when BACKUP_OFFSITE_REQUIRED=true" >&2
    exit 2
  fi
elif [[ "$ALLOW_LOCAL" -ne 1 && "${BACKUP_OFFSITE_RISK_ACCEPTED:-false}" != "true" ]]; then
  echo "BACKUP_OFFSITE_REQUIRED=false in production requires BACKUP_OFFSITE_RISK_ACCEPTED=true (see ADR-0021) or --allow-local-profile" >&2
  exit 2
fi

if [[ "${APP_DOMAIN}" == "localhost" && "$ALLOW_LOCAL" -ne 1 ]]; then
  echo "APP_DOMAIN=localhost is only allowed for the local test profile" >&2
  exit 2
fi

OFFSITE_MODE="required"
if [[ "$BACKUP_OFFSITE_REQUIRED" != "true" ]]; then
  if [[ "$ALLOW_LOCAL" -eq 1 ]]; then
    OFFSITE_MODE="local_profile_only"
  else
    OFFSITE_MODE="local_only_risk_accepted"
  fi
fi

printf '{"event":"env_check","status":"ok","profile":"%s","backup_offsite":"%s"}\n' \
  "$([[ "$ALLOW_LOCAL" -eq 1 ]] && echo local-test || echo production)" \
  "$OFFSITE_MODE"
