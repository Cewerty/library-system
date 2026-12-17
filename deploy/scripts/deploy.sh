#!/usr/bin/env bash
# Controlled production deploy of an accepted git SHA.
# Runs on the VPS from a clean checkout at the accepted SHA (workflow checks
# out the SHA before invoking this script):
#   deploy/scripts/deploy.sh <40-hex-sha>
# Steps: verify env/config/Caddyfile, build app from lockfiles, start data
# services, pre-migration backup, explicit migrate step, collectstatic,
# restart app/caddy, smoke. Schema rollback is NOT assumed; see runbook.

set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_common.sh
. "$SCRIPT_DIR/_common.sh"

if [[ "$#" -ne 1 || ! "$1" =~ ^[0-9a-f]{40}$ ]]; then
  echo "usage: deploy.sh <40-hex-accepted-sha>" >&2
  exit 2
fi
SHA="$1"

load_ops_env

CURRENT_SHA="$(git -C "$ROOT_DIR" rev-parse HEAD)"
if [[ "$CURRENT_SHA" != "$SHA" ]]; then
  echo "checkout HEAD ${CURRENT_SHA} does not match requested SHA ${SHA}" >&2
  exit 2
fi
if [[ -n "$(git -C "$ROOT_DIR" status --porcelain)" ]]; then
  echo "working tree is dirty; refusing to deploy" >&2
  exit 2
fi

"$SCRIPT_DIR/check-env.sh" "$OPS_ENV_FILE"
export APP_RELEASE_SHA="$SHA"
init_ops_compose "$OPS_PROJECT_NAME"

echo "==> validating Compose and Caddy configuration"
"${OPS_COMPOSE[@]}" config --quiet

echo "==> building application image from lockfiles at ${SHA}"
"${OPS_COMPOSE[@]}" build app
"${OPS_COMPOSE[@]}" pull caddy postgres valkey

echo "==> validating Caddyfile inside pinned image"
"${OPS_COMPOSE[@]}" run --rm --no-deps caddy \
  validate --config /etc/caddy/Caddyfile --adapter caddyfile

echo "==> starting PostgreSQL and Valkey"
"${OPS_COMPOSE[@]}" up -d --wait postgres valkey

HAS_SCHEMA="$("${OPS_COMPOSE[@]}" exec -T -u postgres postgres \
  psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc \
  "SELECT CASE WHEN to_regclass('public.django_migrations') IS NULL THEN 0 ELSE 1 END" | tr -d '[:space:]')"
if [[ "$HAS_SCHEMA" == "1" ]]; then
  echo "==> pre-migration backup"
  "$SCRIPT_DIR/backup-postgres.sh"
else
  echo "==> no existing schema; first deploy skips pre-migration backup"
fi

echo "==> migration plan"
"${OPS_COMPOSE[@]}" run --rm --no-deps manage migrate --plan

echo "==> applying migrations (controlled one-shot step)"
"${OPS_COMPOSE[@]}" run --rm --no-deps migrate

echo "==> collecting static files into shared volume"
"${OPS_COMPOSE[@]}" run --rm --no-deps collectstatic

echo "==> starting/updating app and caddy"
"${OPS_COMPOSE[@]}" up -d --wait app caddy

echo "==> smoke checks"
"$SCRIPT_DIR/smoke.sh"

echo "==> deploy finished successfully for SHA ${SHA}"
