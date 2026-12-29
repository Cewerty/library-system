# Production image for the single-VPS deployment (OPS-01).
# Build from the repository root:
#   docker compose -f compose.production.yaml build app
# All base images are pinned by tag + digest (ADR-0016). Dependencies come
# strictly from uv.lock / package-lock.json; no secrets or dev files are copied.

FROM python:3.14.5-slim-bookworm@sha256:a9bee15510a364124aa24692899d269835683b883de42f7ebec8c293cf679ccb AS python-deps

COPY --from=ghcr.io/astral-sh/uv:0.11.16@sha256:440fd6477af86a2f1b38080c539f1672cd22acb1b1a47e321dba5158ab08864d /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON=/usr/local/bin/python3.14 \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock .python-version README.md ./
# --no-dev omits pytest/ruff/pyright/zizmor/playwright helpers from runtime.
RUN uv sync --locked --no-install-project --no-dev

FROM node:24.24.0-alpine3.25@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS frontend

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

# Explicit copy from context; deploy/Dockerfile.dockerignore excludes secrets,
# VCS, local env files, caches, tests and dev artifacts.
COPY . .

# Tailwind in frontend/src/styles.css scans crispy-tailwind templates through
# .venv/lib/python3.14/site-packages/crispy_tailwind/templates on Linux.
COPY --from=python-deps /opt/venv/lib/python3.14/site-packages/crispy_tailwind/templates \
    /app/.venv/lib/python3.14/site-packages/crispy_tailwind/templates

RUN npm run build

FROM python:3.14.5-slim-bookworm@sha256:a9bee15510a364124aa24692899d269835683b883de42f7ebec8c293cf679ccb AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    HOME=/tmp \
    DJANGO_SETTINGS_MODULE=config.settings.production

# Fixed non-root runtime identity; numeric UID/GID avoids passwd dependencies.
RUN mkdir -p /app/staticfiles \
    && chown 10001:10001 /app/staticfiles

WORKDIR /app

COPY --from=python-deps /opt/venv /opt/venv

COPY --chown=10001:10001 manage.py ./
COPY --chown=10001:10001 config ./config
COPY --chown=10001:10001 accounts ./accounts
COPY --chown=10001:10001 audit ./audit
COPY --chown=10001:10001 catalog ./catalog
COPY --chown=10001:10001 circulation ./circulation
COPY --chown=10001:10001 web ./web
COPY --chown=10001:10001 templates ./templates
COPY --chown=10001:10001 static ./static
COPY --from=frontend --chown=10001:10001 /app/static/dist ./static/dist
COPY --chown=10001:10001 deploy/gunicorn/gunicorn.conf.py ./deploy/gunicorn/gunicorn.conf.py

USER 10001:10001

EXPOSE 8000

CMD ["gunicorn", "--config", "/app/deploy/gunicorn/gunicorn.conf.py", "config.wsgi:application"]
