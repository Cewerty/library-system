#!/bin/sh
set -eu

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v ON_ERROR_STOP=1 \
  -v test_user="$TEST_DB_USER" \
  -v test_password="$TEST_DB_PASSWORD" <<'EOSQL'
CREATE ROLE :"test_user" LOGIN PASSWORD :'test_password' CREATEDB;
EOSQL
