set windows-shell := ["cmd.exe", "/c"]
set dotenv-load := true

npm := if os() == "windows" { "npm.cmd" } else { "npm" }
pytest_workers := env("PYTEST_WORKERS", "4")

default:
    @just --list

# Install Python and Node dependencies exactly from lockfiles.
install:
    uv sync --locked
    {{npm}} ci

# Ruff lint and formatting check.
lint:
    uv run ruff check .
    uv run ruff format --check .

# Apply safe Ruff fixes and formatting locally.
format:
    uv run ruff check --fix .
    uv run ruff format .

# Pyright strict for Python application code and tests.
typecheck:
    uv run pyright

# TypeScript strict check (no emit).
typecheck-js:
    {{npm}} run typecheck

# Django system checks.
django-check:
    uv run python manage.py check

# Fail if model changes have no committed migration.
migrations-check:
    uv run python manage.py makemigrations --check --dry-run

# Apply migrations to the configured PostgreSQL database (requires compose-up).
migrate:
    uv run python manage.py migrate --noinput

# Production Vite/Tailwind build including daisyUI.
build-frontend:
    {{npm}} run build

# Build production assets and run Playwright Chromium UI smoke tests.
playwright: build-frontend
    {{npm}} run test:e2e

# Build production assets and run real HTTPS QA acceptance/recovery/catalog Playwright tests.
playwright-qa: build-frontend
    {{npm}} run test:e2e:qa

# Validate JSONL log examples against the structured logging contract (ADR-0020).
check-logs:
    uv run python scripts/check_log_schema.py

# Seed deterministic synthetic demo catalog/users in the dev database.
demo-seed:
    uv run python scripts/seed_demo.py

# Seed demo data inside the running dev Compose app container.
compose-demo-seed:
    docker compose exec -T app python scripts/seed_demo.py

# Build production assets and record the automated QA E2E demo video.
playwright-demo: build-frontend
    {{npm}} run test:e2e:demo

# Fast local gate that does not need PostgreSQL/Valkey.
check: lint typecheck typecheck-js django-check migrations-check build-frontend check-logs

# Full test suite: parallel non-serial tests + serial Valkey/canonical-DB tests with combined coverage.
test:
    uv run pytest --ds=config.settings.test -n {{pytest_workers}} --dist loadscope -m "not serial" --cov=accounts --cov=catalog --cov=circulation --cov=audit --cov=config --cov=web --cov-branch --cov-fail-under=0 --cov-report=
    uv run pytest --ds=config.settings.test -m serial --cov=accounts --cov=catalog --cov=circulation --cov=audit --cov=config --cov=web --cov-branch --cov-append --cov-report=term-missing

# Fast local integration iteration (reuses worker DBs, skips coverage and serial tests).
test-fast:
    uv run pytest --ds=config.settings.test -n {{pytest_workers}} --dist loadscope --reuse-db --no-cov -m "not serial"

# Unit tests only, for machines without Compose runtime.
test-unit:
    uv run pytest --ds=config.settings.test -m unit --cov=config --cov=web --cov-branch --cov-report=term-missing

# Start isolated PostgreSQL 18 and Valkey 9.2 for this Compose project.
compose-up:
    docker compose up -d --build --wait

# Stop this Compose project; named volumes are preserved for inspection.
compose-down:
    docker compose down

# Follow logs for this Compose project.
compose-logs:
    docker compose logs -f --tail=100

# Run a recipe inside the Compose app service, e.g. `just compose migrate`.
compose *ARGS:
    docker compose run --rm app just {{ARGS}}

# Gitleaks working-tree scan with redacted output.
secrets:
    gitleaks dir . --config .gitleaks.toml --redact --no-banner

# pip-audit against runtime requirements exported from uv.lock.
audit-python:
    uv run python scripts/audit_python.py

# npm audit against package-lock.json.
audit-npm:
    {{npm}} audit --audit-level=high

# actionlint and zizmor checks for GitHub Actions workflows.
workflows:
    actionlint
    actionlint deploy/workflows/deploy-production.yml
    uv run zizmor .github/workflows deploy/workflows/deploy-production.yml

# Security, dependency and workflow checks per ADR-0017.
security: secrets audit-python audit-npm workflows
