# OPS-01 — предлагаемые изменения Foundation (не применены)

OPS-01 не меняет активные `config/**`, `.github/workflows/**`, `.dockerignore` и
`justfile`. Ниже — минимальные патчи для согласования владельцем файлов
(Foundation) и интегратором. Применение после согласования; после применения
повторить `just check`, `just security`, `just migrate`, `just test` и
production `manage.py check --deploy --fail-level WARNING`.

## `foundation-config.patch`

Затрагивает:

- `config/settings/production.py` — обязательные HTTPS/proxy/cookie/HSTS
  настройки под Caddy, подключение middleware и JSON logging;
- `config/env.py` — типизированное поле `trusted_proxy_cidrs` (CSV,
  валидация CIDR; по умолчанию пусто для dev/tests);
- новый `config/logging.py` — structlog JSON stdout (stdlib + structlog через
  `ProcessorFormatter`);
- новый `config/middleware.py` — `TrustedProxyMiddleware` (доверие только
  `TRUSTED_PROXY_CIDRS`, ровно один валидный IP в `X-Forwarded-For`,
  удаление forwarded-заголовков от недоверенного peer до `SecurityMiddleware`)
  и `RequestCorrelationMiddleware` (`X-Request-ID`, structlog contextvars,
  JSON-лог запроса без query string/тел/PII);
- `tests/test_env.py` — `TRUSTED_PROXY_CIDRS` в `ENV_KEYS` для изоляции env.

Проверка после применения:

```bash
just check
DJANGO_SETTINGS_MODULE=config.settings.production \
DJANGO_SECRET_KEY="$(openssl rand -hex 48)" \
DJANGO_ALLOWED_HOSTS=localhost \
DJANGO_CSRF_TRUSTED_ORIGINS=https://localhost:18443 \
POSTGRES_DB=library_ops01 POSTGRES_USER=library_ops01 \
POSTGRES_PASSWORD=test-only VALKEY_URL=redis://valkey:6379/0 \
TRUSTED_PROXY_CIDRS=172.30.41.0/24 \
uv run python manage.py check --deploy --fail-level WARNING
```

Фактически с предлагаемым патчем `manage.py check --deploy --tag security
--fail-level WARNING` возвращает `System check identified no issues (0
silenced).`, JSON logging и trusted-proxy middleware проверены на временной
копии. Однако полный `check --deploy --fail-level WARNING` всё ещё завершается
ошибкой из-за 15 существующих предупреждений `models.W045` (RawSQL
CheckConstraint в `accounts`, `audit`, `catalog`, `circulation`, FND-03):
`Check constraint '…' contains RawSQL() expression and won't be validated during
the model full_clean().` Это не security-настройки OPS-01. Требуется решение
Foundation/FND-03/владельца: либо согласованно добавить `SILENCED_SYSTEM_CHECKS`
для `models.W045` с доказательством проверки ограничений на PostgreSQL и
обоснованием в ADR/документе, либо оставить как открытый блокер ADR-0017.
OPS-01 не подавляет проверки самостоятельно.

## `foundation-build-ci.patch`

Затрагивает:

- `.dockerignore` — исключения `deploy/.env*`, вложенных `.env*`,
  `deploy/.artifacts`, `deploy/backups`, `deploy/proposals`,
  `deploy/workflows`, `deploy/systemd` (дополнительно к
  `deploy/Dockerfile.dockerignore`);
- `justfile` — `workflows` проверяет также
  `deploy/workflows/deploy-production.yml` через actionlint и zizmor;
- `.github/workflows/ci.yml` — отдельный job `production-static`:
  `docker compose ... config --quiet` с синтетическим env-примером и
  `caddy validate` внутри закреплённого `caddy:2.11.9-alpine@sha256:…`
  (без секретов, с `permissions: contents: read`).

## Ручные действия после согласования

1. Владелец проекта/FEAT-01 реализует `cleanup_auth_state` и подтверждает SHA;
   до этого `library-cleanup-auth-state.timer` не включается.
2. Foundation применяет патчи и обновляет CI/quality gate.
3. Оператор настраивает VPS, DNS/TLS, GitHub Environment `production`,
   `/etc/library/ops.env`, systemd timers и off-site rclone; затем проводится
   отдельная проверка QA-NFR-04 и независимое ревью.
