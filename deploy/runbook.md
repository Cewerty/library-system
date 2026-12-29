# OPS-01 — Runbook production-контура и локального стенда

Документ подготовлен в рамках OPS-01 (Must для публичного релиза). Он описывает
production Compose/Caddy/Gunicorn/PostgreSQL/Valkey, контролируемый deploy,
backup/off-site/restore, системное расписание и воспроизводимую проверку на
изолированном локальном стенде. Публичный запуск требует отдельного решения
владельца и закрытия условий QA-NFR-04.

Источники: `AGENTS.md`, `docs/ROADMAP.md` (OPS-01, BL-18), `docs/PRD.md`
(DEC-06/07), `docs/SPEC.md` (QA-NFR-03/04/05), `docs/ARCHITECTURE.md` §§2–5 и
A-OPEN-04, `docs/adr/0004`, `0006`, `0010`, `0011`, `0012`, `0016`, `0017`.

## 1. Состав поставки и границы

Зона записи OPS-01:

- `compose.production.yaml` — production-контур (отдельный от dev/test `compose.yaml`);
- `deploy/Dockerfile`, `deploy/Dockerfile.dockerignore` — production-образ из
  lockfiles, Vite/Tailwind, без dev-зависимостей, `.env`, Git и артефактов;
- `deploy/gunicorn/gunicorn.conf.py` — sync workers и конечные бюджеты;
- `deploy/caddy/Caddyfile` — единственный ingress, TLS, статика, перезапись
  forwarding-заголовков;
- `deploy/compose.host-proxy.yaml` + `deploy/caddy/Caddyfile.host-proxy` —
  shared-VPS override (например, `club-server` с хостовым Nginx на `80/443`):
  убирает публикации `80/443` и ACME у контейнерного Caddy, публикуя HTTP на
  `127.0.0.1:${OPS_HTTP_PORT:-18082}:80`, а TLS терминирует хостовый прокси
  (примеры — в `deploy/host-proxy/`).
- `deploy/compose.local-test.yaml` — локальный override: только Caddy на
  `127.0.0.1:18104` и `127.0.0.1:18443`, локальный CA Caddy (`internal`);
- `deploy/env.production.example`, `deploy/env.local-test.example` — примеры ENV
  без реальных секретов;
- `deploy/scripts/*` — check-env, backup/health, restore drill, seed, smoke,
  deploy, run-manage;
- `deploy/systemd/*` — таймеры/сервисы `pg_dump`, `clearsessions`,
  `cleanup_auth_state`, `backup-health`, `sync-college-directory` (ADR-0023);
- `.github/workflows/deploy-production.yml` — активный ручной workflow
  контролируемого деплоя на принятом SHA (шаблон сохраняется в
  `deploy/workflows/deploy-production.yml`);
- `deploy/proposals/README.md` — учёт применённых Foundation-изменений OPS-01
  (единый logging-контракт — по [ADR-0020](../docs/adr/0020-structured-logging-contract.md)).

Изменения активных `config/**`, `.github/workflows/**`, `.dockerignore` и
`justfile`, ранее предлагавшиеся OPS-01, применены интегратором в INT-01 вместе
с единым контрактом структурированного логирования Sreda Media v1 (ADR-0020),
включая `TrustedProxyMiddleware`, production HTTPS/LOGGING и `production-static`
job в CI.

## 2. Архитектура и изоляция

| Сервис | Образ (tag@digest) | Сеть | Порты на хост | Volume |
|---|---|---|---|---|
| `caddy` | `caddy:2.11.9-alpine@sha256:003a9780…836f0` | `edge` (ACME/outbound), `backend` | production `80/443`; local `127.0.0.1:18104/18443` | `caddy_data`, `caddy_config`, `static_data` (ro) |
| `app` (Gunicorn sync) | сборка `deploy/Dockerfile` → `library-app:<SHA>` | только `backend` (internal) | нет (только `expose 8000`) | нет; root FS read-only + tmpfs `/tmp` |
| `postgres` | `postgres:18.7-alpine@sha256:5a7b763f…22a9d` | только `backend` | нет | `postgres_data:/var/lib/postgresql` |
| `valkey` | `valkey/valkey:9.2.2-alpine3.25@sha256:ae04a502…b21a` | только `backend` | нет | `valkey_data:/data` |
| `migrate`, `collectstatic`, `manage` | `library-app:<SHA>` (one-shot, profiles `release`/`ops`) | `backend` | нет | `collectstatic`: `static_data` |

- Только Caddy подключён к non-internal сети `edge`, необходимой для ACME/OCSP.
  `backend` — `internal: true`: нет исходящего интернета и нет опубликованных
  портов. Адрес подсети задаётся `OPS_BACKEND_SUBNET` и совпадает с
  `TRUSTED_PROXY_CIDRS` (проверяется `check-env.sh`).
- Caddy — единственный ingress. Он перезаписывает входящие
  `X-Forwarded-For: {remote_host}`, `X-Forwarded-Proto: {scheme}`,
  `X-Forwarded-Host: {host}`, удаляет `Forwarded` и `X-Real-IP`. Поэтому
  клиентские forwarded-заголовки не могут подменить IP или HTTPS-схему.
- Gunicorn слушает `0.0.0.0:8000` только внутри контейнера/сети `backend`;
  наружу порт не публикуется. `forwarded_allow_ips = ""` отключает доверие
  Gunicorn к forwarded-заголовкам; Django принимает метаданные только от
  доверенного CIDR через `TrustedProxyMiddleware` ([ADR-0020](../docs/adr/0020-structured-logging-contract.md), §9).
- `app` запускает `config.wsgi:application` через Gunicorn sync workers
  (ADR-0004). ASGI/async/workers/брокер не используются.
- Caddy обслуживает `/static/*` из `static_data` (наполняется шагом
  `collectstatic`), остальное проксирует в `app:8000`. TLS — автоматический
  ACME в production или локальный CA `internal` на стенде.
- PostgreSQL и Valkey используют project-scoped named volumes, без внешних
  общих volumes. Valkey — только security rate-limit counters (ADR-0010):
  `appendonly yes`, `appendfsync everysec`, `maxmemory 64mb`,
  `maxmemory-policy noeviction`, `maxclients 128`; off-site backup Valkey
  исключён.
- Все сервисы имеют `restart: unless-stopped` (кроме one-shot), healthcheck,
  `json-file` логи с ротацией (`max-size 10m`, `max-file 5`), лимиты
  CPU/RAM/PIDs. `app` работает под non-root UID/GID `10001:10001`,
  `read_only: true`, `no-new-privileges`.

### Образы и секреты

- Все базовые/сторонние образы закреплены `tag@sha256:digest` (ADR-0016).
  `app` собирается из `uv.lock`/`package-lock.json` для конкретного
  `APP_RELEASE_SHA`; тег образа содержит SHA, сам SHA проверяется deploy-скриптом
  в чистом checkout. Для раскатки из registry в будущем нужно закрепить и digest
  собранного образа (сейчас VPS собирает локально из lockfiles).
- `deploy/Dockerfile` не использует `COPY . .` в runtime-стадии: копируются
  только `manage.py`, `config`, Django apps, `templates`, `static`, собранный
  `static/dist` и Gunicorn config. `deploy/Dockerfile.dockerignore` исключает
  `.git`, `.env*`, `node_modules`, `.venv`, `staticfiles`, тесты, docs, design и
  deploy-служебные файлы. Runtime-стадия ставит зависимости с `--no-dev`.
- Реальные секреты — только в `deploy/.env.production` (или `/etc/library/…`) на
  VPS, права `600`, владелец deploy/operator. В Git только примеры с
  `CHANGE_ME`. Не выводите `docker compose config` без `--quiet` в логи/CI:
  он раскрывает значения env.

## 3. Бюджеты тестового профиля (требуют измерения на VPS)

Ориентир VPS: 1–2 vCPU, 2 ГБ RAM, 20 ГБ SSD (ARCHITECTURE §4). Значения ниже —
**параметры тестового профиля**, а не подтверждённые NFR-PERF; после появления
VPS их нужно проверить HARD-01/02 и скорректировать.

| Параметр | Значение | Обоснование |
|---|---|---|
| Gunicorn workers / threads | 2 sync × 1 thread | ограниченный CPU/RAM; Argon2id CPU-bound; нет неограниченного fan-out |
| Gunicorn timeout / graceful | 30 с / 30 с | совпадает с Caddy `response_header_timeout 30s`; `stop_grace_period 35s` |
| Gunicorn keepalive / max_requests | 5 с / 1000 + jitter 100 | ограничение времени жизни worker и дрейфа RSS |
| DB connections | app ≤ 2 одновременно (+1 one-shot release/ops); PostgreSQL `max_connections=40` | `CONN_MAX_AGE=0`, каждый sync worker держит не более одного запроса/соединения |
| Valkey clients | пул ≤ 32 на worker × 2 = ≤64; сервер `maxclients 128`; `maxmemory 64mb`, `noeviction` | конечный пул/таймаут 2 с из `accounts.rate_limit.RateLimitConfig` |
| RAM limits | caddy 128M, postgres 512M, valkey 192M (maxmemory 64M + AOF headroom), app 384M | сумма ≤ 1.25 ГБ, запас для ОС на 2 ГБ VPS |
| CPU limits | caddy 0.5, postgres 1.0, valkey 0.5, app 1.0 | не более 2 vCPU в сумме |
| PIDs limits | caddy 128, postgres 256, valkey 64, app 128 | защита от fork-бомб |
| Внешние таймауты | PostgreSQL connect_timeout 3 с; Valkey 2 с; Caddy dial 5 с / response header 30 с | ADR-0004/0010, fail-closed login/registration при недоступности Valkey |
| PostgreSQL | shared_buffers 128MB, effective_cache_size 256MB, work_mem 4MB, maintenance_work_mem 64MB, shm 128MB | профиль малого VPS |
| Ротация логов | json-file 10 МБ × 5 на сервис | ограничение диска, без тяжёлого observability stack |

## 4. Переменные окружения и секреты

Production:

```bash
cp deploy/env.production.example deploy/.env.production
chmod 600 deploy/.env.production
# отредактировать: APP_DOMAIN, CADDY_TLS (email для ACME),
# DJANGO_SECRET_KEY (>=50 случайных символов, например openssl rand -hex 48),
# POSTGRES_*, DJANGO_ALLOWED_HOSTS, DJANGO_CSRF_TRUSTED_ORIGINS,
# OPS_BACKEND_SUBNET/TRUSTED_PROXY_CIDRS, BACKUP_OFFSITE_REMOTE, OPS_PROJECT_NAME.
deploy/scripts/check-env.sh deploy/.env.production
```

- `TRUSTED_PROXY_CIDRS` должен совпадать с `OPS_BACKEND_SUBNET`; при пустом
  значении production settings падают fail-fast.
- `APP_ENVIRONMENT=production` и `APP_RELEASE_SHA` попадают в обязательные поля
  `environment`/`release` каждой JSON-записи логов; `APP_RELEASE_SHA`
  экспортирует `deploy/scripts/deploy.sh` из принятого SHA.
- `APP_RELEASE_SHA` экспортирует `deploy/scripts/deploy.sh` из принятого SHA.
- `DJANGO_ALLOWED_HOSTS` должен включать `127.0.0.1` для внутреннего
  healthcheck контейнера `app` (`http://127.0.0.1:8000/healthz`), например:
  `DJANGO_ALLOWED_HOSTS=library-system.sr3da.ru,127.0.0.1`.
- Если хост не поддерживает hairpin NAT к своему публичному IP, для прохождения
  `deploy/scripts/smoke.sh` внутри `deploy.sh` добавьте в `/etc/hosts` запись
  `127.0.0.1 library-system.sr3da.ru`.
- `BACKUP_OFFSITE_REQUIRED=true` требует настроенный rclone remote; локальный
  профиль стенда использует `deploy/env.local-test.example` с
  `BACKUP_OFFSITE_REQUIRED=false` (это **не** production). Для временного
  принятия риска локального backup без off-site в production (ADR-0021)
  требуется явно задать `BACKUP_OFFSITE_REQUIRED=false` и
  `BACKUP_OFFSITE_RISK_ACCEPTED=true`.

## 5. Контролируемый deploy и миграции

Автоматический деплой: job `deploy` в `.github/workflows/ci.yml` запускается
после успешного прохождения `quality-gate`, `production-static` и
`ops-local-test` на `push` в `integration/mvp` (без опасного `workflow_run`).
Ручной деплой/откат по 40-hex SHA: `.github/workflows/deploy-production.yml`
(`workflow_dispatch`). Оба используют GitHub Environment `production` и секреты
`PRODUCTION_HOST`, `PRODUCTION_USER`, `PRODUCTION_SSH_KEY`,
`PRODUCTION_KNOWN_HOSTS`. Если секреты ещё не заданы, auto-deploy пропускается
с предупреждением `::notice::`. В PR deployment secrets недоступны; внешние
Actions не используются (при добавлении — только полный SHA commit).

Дополнительные one-shot команды эксплуатации:

- Начальное наполнение каталога (12 книг с экземплярами, идемпотентно, без
  тестовых пользователей и займов):
  `docker compose --env-file /etc/library/ops.env -f compose.production.yaml -f deploy/compose.host-proxy.yaml -p "$OPS_PROJECT_NAME" run --rm --no-deps manage seed_starter_books`
- Синхронизация подразделений и учебных групп из API расписания колледжа
  (ADR-0023, через one-shot сервис `sync-directory` с сетью `edge`):
  `/opt/library/deploy/scripts/run-manage.sh sync_college_directory` (по таймеру
  `library-sync-college-directory.timer` ежедневно в `04:30`).

Порядок контролируемого deploy (`deploy/scripts/deploy.sh <accepted-sha>`):

1. Проверить: SHA состоит из 40 hex, `git rev-parse HEAD` совпадает, рабочее
   дерево чистое, env проходит `check-env.sh`, `docker compose ... config --quiet`.
2. Собрать `app` из lockfiles на этом SHA (`docker compose ... build app`),
   подтянуть закреплённые образы (`pull --ignore-buildable`), проверить
   Caddyfile внутри pinned-образа.
3. Поднять PostgreSQL и Valkey (`up -d --wait postgres valkey`).
4. Если схема уже есть — сделать pre-migration backup (`backup-postgres.sh`);
   при первом deploy схема отсутствует, шаг пропускается.
5. Показать `migrate --plan`, затем выполнить миграции **отдельным** one-shot
   сервисом `migrate` (`run --rm --no-deps migrate`). Автозапуска миграций при
   `up` нет (профиль `release`).
6. Выполнить `collectstatic` отдельным шагом (`run --rm --no-deps collectstatic`)
   в общий volume `static_data`.
7. Перезапустить `app` и `caddy` (`up -d --wait app caddy`), выполнить `smoke.sh`.

### Возврат к совместимой версии

Обратимость схемы **не предполагается**. Перед deploy проверьте новые миграции
(включая `operations`/`reverse_sql` и влияние на данные) и зафиксируйте план.

Совместимый rollback (миграция обратно совместима: старый код работает с новой
схемой, например только добавлены nullable-поля/индексы):

1. Выбрать предыдущий принятый SHA, присутствующий в `/opt/library` и с
   локальным образом `library-app:<prev-sha>`.
2. `git checkout --detach <prev-sha>`; `export APP_RELEASE_SHA=<prev-sha>`;
   пересобрать/проверить образ (если он уже есть — тег совпадает).
3. Запустить `app`/`caddy` на предыдущем образе:
   `docker compose --env-file deploy/.env.production -f compose.production.yaml -p "$OPS_PROJECT_NAME" up -d --wait app caddy`.
4. Проверить `smoke.sh`. Миграции **не откатывать** автоматически.

### Необратимая миграция / rollback, требующий восстановления

Если новая миграция несовместима со старым кодом или разрушительна (удаление/
переименование/сужение типов/переписывание данных):

1. Остановить deploy до применения миграции; согласовать с владельцем и
   подготовить прямой и обратный план миграции (или подтвердить необратимость).
2. До применения — свежий backup (`backup-postgres.sh`) и проверка restore на
   изолированной БД (`restore-drill.sh`).
3. При отказе после применения: остановить `caddy`/`app`, развернуть предыдущий
   SHA, восстановить PostgreSQL из подтверждённой копии в **отдельную чистую БД**
   и переключить `POSTGRES_DB`/сервис только по решению владельца (процедура
   ниже). Учитывайте потерю данных после точки backup (RPO ≤24 ч).
4. Никогда не переписывать уже применённую миграцию молча и не запускать
   `migrate` назад без проверенного плана.

## 6. Backup, off-site, мониторинг копий и restore

### Расписание и хранение

- `deploy/systemd/library-backup.timer` — ежедневно `02:30` (`Persistent=true`,
  jitter 10m), RPO-цель ≤ 24 ч. Выполняет `backup-postgres.sh`.
- `backup-postgres.sh`: `pg_dump --format=custom --no-owner --no-privileges`
  внутри контейнера PostgreSQL (пароль не попадает в аргументы хоста),
  проверка `pg_restore --list`, SHA-256, файл `library_<db>_<UTC>.dump` +
  `.sha256` в `BACKUP_DIR` (права 700/600, retention `BACKUP_RETENTION_DAYS`).
- Off-site: при `BACKUP_OFFSITE_REQUIRED=true` обязателен `rclone` и
  root-only конфиг (`RCLONE_CONFIG=/etc/library/rclone.conf`); скрипт делает
  `rclone copyto` копии и `.sha256` в `BACKUP_OFFSITE_REMOTE` и проверяет
  доставку/целостность `rclone check`. Ошибка любого шага → ненулевой exit и
  `last-backup.json` со `status: failed`; systemd unit падает.
- `last-backup.json` фиксирует успех, длительность, размер, SHA, этап, статус
  off-site. `backup-health.sh` (+ hourly timer
  `library-backup-health.timer`) проверяет: последний статус `success`, наличие
  dump/checksum, `sha256sum -c`, возраст файла ≤ `BACKUP_MAX_AGE_HOURS` (24 ч),
  и при `BACKUP_OFFSITE_REQUIRED=true` — `offsite_verified: true`. Ненулевой
  exit должен быть подключён к внешнему алерту/мониторингу оператором.
- Valkey counters **не** включаются в off-site backup (ADR-0010); потеря
  Valkey volume — документированный остаточный риск.
- Реальный off-site (S3/WebDAV/SFTP через rclone), шифрование/права доступа,
  расписание и проверка доставки требуют VPS и credentials оператора. Локальный
  стенд проверяет только механику local backup/restore; `offsite_confirmed:false`.

### Восстановление в отдельную чистую БД (drill)

`restore-drill.sh`:

- требует явный target: `RESTORE_PROJECT` (по умолчанию
  `library-ops-01-restore`, должен отличаться от исходного проекта и
  заканчиваться на `-restore`), `RESTORE_DB` (по умолчанию
  `library_ops01_restore`, не равен исходной БД и заканчивается на `_restore`);
- отказывается работать, если у restore-проекта уже есть containers/volumes
  (кроме явного `RESTORE_ALLOW_EXISTING=1`), тем самым гарантируя новые volumes;
- проверяет checksum backup, поднимает только `postgres` в отдельном проекте с
  отдельной подсетью (`RESTORE_BACKEND_SUBNET`), выполняет
  `pg_restore --exit-on-error --single-transaction`, проверяет связанные
  записи (user+role, book+copy+loan+reader, audit+loan) на синтетических
  данных, записывает `deploy/.artifacts/restore-drill-<UTC>.json` с длительностью
  (RTO), временем точки восстановления (RPO) и `offsite_confirmed:false`;
- останавливает restore-проект без удаления volumes (`down`, не `down -v`).

Перед повторным drill используйте только явное удаление volumes **restore**
проекта после проверки (`docker compose ... -p library-ops-01-restore down -v`);
никогда не используйте глобальные prune/удаление чужих volumes.

## 7. Наблюдаемость и эксплуатация

- `/healthz` — liveness процесса (без БД), `/readyz` — проверка PostgreSQL с
  коротким `connect_timeout=3`; при отказе PostgreSQL `/readyz` возвращает 503,
  при отказе только Valkey readiness/каталог остаются доступны, login/
  registration должны отвечать 503 fail-closed (FEAT-01).
- Логи: Caddy — JSON stdout; Django/structlog — JSON stdout по контракту
  [ADR-0020](../docs/adr/0020-structured-logging-contract.md): обязательные
  `event/component/operation/outcome/timestamp/environment/release`,
  `request_id` (`X-Request-ID`) и `correlation_id` (`X-Correlation-ID`), без
  секретов, паролей, JWT, тел запросов, query string, текстов исключений и
  избыточной PII. Gunicorn access log отключён (доступы — в JSON Caddy),
  errorlog минимальный (`warning`) в stderr контейнера.
- Docker `json-file` ротация ограничивает диски. Просмотр:
  `docker compose ... logs --no-color --tail=200 app caddy postgres valkey`.
- Базовое наблюдение ошибок: healthchecks/restart, `library-backup-health.timer`
  и журнал systemd; внешний uptime/error monitoring (Uptime Kuma/GlitchTip/
  внешние проверки) настраивается оператором отдельно; тяжёлый стек на VPS не
  ставится. 30-дневный SLI/SLO — HARD-02 после публичного развёртывания.
- Systemd units устанавливаются из `deploy/systemd/` в `/etc/systemd/system/`;
  `/etc/library/ops.env` содержит `OPS_PROJECT_NAME`, `OPS_ENV_FILE` и при
  необходимости `OPS_EXTRA_COMPOSE_FILE`. Включать
  `library-cleanup-auth-state.timer` **нельзя** до принятого SHA с FEAT-01
  management-командой `cleanup_auth_state` (см. §10).

## 8. Локальный изолированный стенд (тестовая VM с Docker)

Требования: Linux VM с Docker Engine/Compose v2.24+ (для `!override`), свободные
loopback-порты `18104`/`18443`, `curl`, `bash`, `rclone` не требуется для
local-профиля. Все команды выполняются из корня checkout на проверяемом SHA;
используются только явные `-f`, `-p` и отдельные volumes проектов.

```bash
# 0. Подготовка ENV (секреты не коммитим; права 600)
cp deploy/env.local-test.example deploy/.env.local-test
chmod 600 deploy/.env.local-test
deploy/scripts/check-env.sh deploy/.env.local-test --allow-local-profile

# 1. Проверка конфигурации до запуска (без вывода секретов)
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 config --quiet
# Caddy validate через pinned-образ (entrypoint caddy):
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 run --rm --no-deps caddy \
  validate --config /etc/caddy/Caddyfile --adapter caddyfile

# 2. Сборка из lockfiles и запуск с нуля
export APP_RELEASE_SHA=local-test
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 build app
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 up -d --wait postgres valkey
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 run --rm --no-deps migrate
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 run --rm --no-deps collectstatic
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 up -d --wait app caddy

# 3. Django deploy check: полный check --deploy проходит; осознанное
#    подавление models.W045 по решению ADR-0007 описано в §9
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 run --rm --no-deps app \
  python manage.py check --deploy --fail-level WARNING

# 4. Экспорт локального CA Caddy ТОЛЬКО в клиент проверки (не trust ОС)
CA_DIR="$(mktemp -d)"
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 cp \
  caddy:/data/caddy/pki/authorities/local/root.crt "$CA_DIR/root.crt"
export CURL_CA_BUNDLE="$CA_DIR/root.crt"

# 5. HTTPS, статика, forwarded spoof (smoke проверяет X-Request-ID и X-Correlation-ID)
CURL_CA_BUNDLE="$CA_DIR/root.crt" \
  deploy/scripts/smoke.sh https://localhost:18443 http://localhost:18104
# Ожидается HTTP 308 на http://localhost:18104/healthz, 200 на HTTPS,
# статика из manifest, HSTS, X-Request-ID/X-Correlation-ID, spoofed X-Forwarded-Proto не меняет 200.

# 6. Внутренние порты не опубликованы (ожидаются пустые выводы)
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 port postgres 5432
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 port valkey 6379
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 port app 8000
ss -ltn | grep -E ':(18104|18443)\b'   # только 127.0.0.1

# 7. Деградация PostgreSQL отдельно от Valkey
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 stop postgres
curl -sS -o /dev/null -w 'healthz=%{http_code}\n' \
  --cacert "$CA_DIR/root.crt" https://localhost:18443/healthz   # 200
curl -sS -o /dev/null -w 'readyz=%{http_code}\n' \
  --cacert "$CA_DIR/root.crt" https://localhost:18443/readyz    # 503
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 start postgres
# дождаться healthy и readyz=200
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 stop valkey
curl -sS -o /dev/null -w 'readyz_valkey_down=%{http_code}\n' \
  --cacert "$CA_DIR/root.crt" https://localhost:18443/readyz       # 200
# login/registration 503 fail-closed проверяется после FEAT-01 (см. §10)
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 start valkey

# 8. Синтетические записи, перезапуск и сохранность данных
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 exec -T app python - \
  < deploy/scripts/seed-synthetic.py
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 restart app caddy postgres valkey
# после healthy повторить smoke и проверить записи:
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 exec -T -u postgres postgres \
  psql -U library_ops01 -d library_ops01 -c \
  "SELECT count(*) FROM accounts_user u JOIN circulation_loan l ON l.reader_id = u.id WHERE u.username='ops01_synthetic_reader';"

# 9. JSON-логи по ADR-0020 без PII/секретов (пример проверки)
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 logs --no-color app caddy | tail -n 200

# 10. Backup + изолированный restore drill
OPS_ENV_FILE="$PWD/deploy/.env.local-test" deploy/scripts/backup-postgres.sh
OPS_ENV_FILE="$PWD/deploy/.env.local-test" deploy/scripts/backup-health.sh
OPS_ENV_FILE="$PWD/deploy/.env.local-test" deploy/scripts/restore-drill.sh
# restore поднимает проект library-ops-01-restore, БД library_ops01_restore,
# новые volumes, проверяет связанные записи/аудит, пишет evidence в
# deploy/.artifacts/restore-drill-*.json, затем останавливает restore-проект,
# сохраняя его volumes.

# 11. Остановка ТОЛЬКО своих стендов, volumes сохраняются
docker compose --env-file deploy/.env.local-test \
  -f compose.production.yaml -f deploy/compose.local-test.yaml \
  -p library-ops-01 down
# restore-проект уже остановлен скриптом; при необходимости:
# docker compose --env-file deploy/.env.local-test \
#   -f compose.production.yaml -f deploy/compose.local-test.yaml \
#   -p library-ops-01-restore down
```

Для проверки, что используются именно свои проект/volumes, перед остановкой:
`docker compose ... -p library-ops-01 config --volumes` и
`docker volume ls --filter label=com.docker.compose.project=library-ops-01`.
Никогда не используйте `docker system prune`, `down -v` для общего проекта или
удаление чужих volumes.

## 9. Изменения Foundation, применённые в INT-01

Единый контракт структурированного логирования зафиксирован в
[ADR-0020](../docs/adr/0020-structured-logging-contract.md) на основе
переносимой схемы Sreda Media v1. Применены:

1. `config/settings/production.py`, `config/env.py`, `config/logging.py`,
   `config/middleware.py`:
   - `SECURE_PROXY_SSL_HEADER`, `SECURE_SSL_REDIRECT`, HSTS, nosniff, referrer,
     `X_FRAME_OPTIONS`, обязательные `TRUSTED_PROXY_CIDRS`;
   - cookies: `__Host-library_csrf` (`Path=/`, Secure, no Domain),
     `__Secure-library_admin_session` (`Path=/admin/`, HttpOnly, Secure,
     SameSite=Lax, host-only, 8ч rolling, `SESSION_SAVE_EVERY_REQUEST=True`);
   - `TrustedProxyMiddleware` — принимает forwarded-метаданные только от peer
     из `TRUSTED_PROXY_CIDRS`; ровно один валидный IP в `X-Forwarded-For`,
     иначе `get_trusted_client_ip()` → `None` (FEAT-01 возвращает 503 на
     login/registration до credentials/создания User); от недоверенного peer
     forwarded-заголовки удаляются до `SecurityMiddleware`;
   - `RequestCorrelationMiddleware` — выдаёт `request_id` (`X-Request-ID`,
     UUIDv7; входящий UUIDv4/7 принимается только от доверенного прокси) и
     `correlation_id` (`X-Correlation-ID`, UUID, совпадающий с
     `AuditEvent.correlation_id`), пишет JSON-лог `request_finished` без query
     string/тел/PII и очищает контекст при выходе;
   - `config/logging.py` — structlog + stdlib logging через один
     `ProcessorFormatter`: обязательные поля контракта, редакция секретов/PII,
     без текстов исключений; `audit.event` пишется только после commit.
2. `.dockerignore` (исключения `deploy/.env*`, вложенных `.env*`), `justfile`
   (`check-logs`, `workflows` также проверяет
   `deploy/workflows/deploy-production.yml`), `.github/workflows/ci.yml`
   (job `production-static`: production Compose config + Caddy validate с
   синтетическим env примером).

С `config.settings.production` все `security.W*` отсутствуют (`--tag security` →
0 issues). Предупреждения `models.W045` о 15 SQL-first RawSQL CheckConstraint
(FND-03) осознанно подавлены `SILENCED_SYSTEM_CHECKS = ["models.W045"]` по
решению владельца, зафиксированному в
[ADR-0007](../docs/adr/0007-postgresql-integrity-and-concurrency.md): PostgreSQL
остаётся источником истины, сервисы выполняют валидацию до записи, а
ограничения проверяются миграциями и тестами на реальном PostgreSQL. В CI
(`ops-local-test`) выполняются и `check --deploy --tag security --fail-level WARNING`,
и полный `check --deploy --fail-level WARNING`; оба должны завершаться без ошибок.

## 10. Требования к FEAT-01

- Management-команда `cleanup_auth_state` по ADR-0011 п.9 и ADR-0012 п.5:
  удаление RefreshSession с `absolute_expires_at < now - 24h` и RecoveryCode с
  `expires_at < now - 24h`; ежедневный запуск через
  `deploy/systemd/library-cleanup-auth-state.timer` **после** получения SHA.
  До этого единица присутствует, но не включается — фактический пробел.
- Login/registration (включая `/admin/login/`) получают клиентский IP только
  через `get_trusted_client_ip(request)` (или `request.trusted_client_ip`);
  при `None` — 503 fail-closed до проверки credentials/Argon2id/создания User.
  Не использовать напрямую `REMOTE_ADDR`/сырой `X-Forwarded-For`.
- Использовать production cookies/CSRF-контракт Foundation, ротацию
  CSRF после login, Valkey limiter с bounded pool/timeout (ADR-0010), 503 при
  Valkey outage без fallback, `/readyz` и `/healthz` не зависят от Valkey.
- Не логировать пароли/JWT/коды/лишние PII; correlation ID из structlog
  contextvars доступен для аудита/логов; `/admin/` staff session 8ч rolling и
  отдельный logout.

## 11. Что проверено локально и открытые условия QA-NFR-04

**Проверено в этой сессии (Windows-хост без Docker):** см. §12 фактические
результаты команд. Docker Engine/Compose на хосте отсутствует (`docker` не
найден), поэтому сборка/запуск контейнеров, Compose-стенд, HTTPS/static/ports/
restart/perimeter smoke и запуск `backup-postgres.sh`/`restore-drill.sh`/
systemd требуют Docker-хоста/тестовой VM; точные команды даны в §8.
Дополнительно Caddy v2.11.9 (совпадает с pinned-образом) проверен отдельным
временным бинарём: `caddy validate` для production и local-test конфигураций
прошёл, механика перезаписи forwarded-заголовков проверена локально. На
хосте также выполнен вспомогательный drill на отдельном временном кластере
PostgreSQL 18.1 (не Compose-стенд); он подтвердил SQL-механику seed/dump/
restore/связей/аудита, но не заменяет проверку Compose-проекта
`library-ops-01-restore` и volumes. Никакие внешние ресурсы/VPS/DNS/хранилища
не затрагивались; собственные Docker-стенды не поднимались, volumes не
создавались/не удалялись.

**Открытые условия QA-NFR-04 до публичного релиза:**

- реальный VPS (тариф/провайдер/CPU/RAM/диск) и измерение бюджетов HARD-01/02;
- публичный DNS и TLS-сертификат/ACME для реального домена, проверка
  HTTPS/perimeter smoke извне;
- оператор, ответственный за эксплуатацию, алерты, доступы и ротацию секретов;
- утверждённая политика хранения и обработки ПДн (BL-18 / DEC-06), включая
  сроки хранения аудита;
- реальный защищённый off-site backup (rclone remote, шифрование, доступ,
  проверка доставки/целостности и независимое восстановление) и подтверждение
  RPO ≤ 24 ч / RTO ≤ 2 ч на реальных данных; локальный drill проверяет только
  механику;
- ревью применённых Foundation-изменений (ADR-0020, config/logging/proxy/CI) и
  получение FEAT-01 SHA с `cleanup_auth_state`;
- независимый прогон QA-01/QA-NFR-04 и решение владельца о публичном запуске
  (и отдельное решение по релизу).

## 12. Фактические результаты проверок OPS-01

Окружение: Windows-хост, checkout `E:/library-worktrees/ops-01`, branch
`task/ops-01`, base `0c483f8ba82d4610ecf5bb834688e4522ea31841`. `docker` и
`caddy` в PATH отсутствуют; `just 1.46.0`, `uv 0.11.16`, `node v24.15.0`,
`ruff 0.17.7`, `pytest 9.2.0`, `pyright 1.1.414`, `zizmor 1.33.1`,
`actionlint 1.7.12`, `gitleaks 8.30.1` доступны.

| Проверка | Команда | Фактический результат |
|---|---|---|
| YAML/Compose структура | PyYAML load `compose.production.yaml`, `deploy/compose.local-test.yaml`, `deploy/workflows/deploy-production.yml` | все документы валидны; сторонние образы `tag@sha256:...`; `postgres`/`valkey`/`app` без `ports`; `backend.internal=true`; local override — только `caddy` на `127.0.0.1:18104/18443` |
| Compose config | `docker compose ... config --quiet` | **не выполнено: docker не установлен**; команда для VM в §8 |
| Caddy validate | `caddy validate --config deploy/caddy/Caddyfile --adapter caddyfile` (Caddy v2.11.9) | exit 0 `Valid configuration` для `APP_DOMAIN=localhost/CADDY_TLS=internal` и `APP_DOMAIN=library.example.org/CADDY_TLS=ops@example.org`; предупреждения `Unnecessary header_up X-Forwarded-For/Proto/Host` (не ошибки; явная перезапись оставлена для безопасности) |
| Caddy forwarded rewrite | временный локальный reverse_proxy + echo upstream | spoofed `X-Forwarded-For: 203.0.113.77`, `X-Forwarded-Proto: http`, `X-Forwarded-Host: evil.example`, `Forwarded`, `X-Real-IP` → upstream получил `X-Forwarded-For: 127.0.0.1`, `X-Forwarded-Proto: http` (факт схемы соединения), `X-Forwarded-Host: 127.0.0.1`, `Forwarded`/`X-Real-IP` отсутствуют |
| `just check` | `just check` (с тестовыми env CI-типа) | exit 0: `ruff check` All checks passed, `ruff format --check` 103 files already formatted, `pyright` 0 errors/0 warnings, `tsc --noEmit` ok, Django `check` + `makemigrations --check --dry-run` No changes detected (15 `models.W045` warnings, exit 0), Vite/Tailwind build ok |
| `just security` | `just security` | exit 0: gitleaks `no leaks found`; pip-audit `No known vulnerabilities found`; npm audit `found 0 vulnerabilities`; actionlint ok; zizmor `No findings to report. Good job!` (offline warning) |
| Workflow template | `actionlint deploy/workflows/deploy-production.yml`; `zizmor .github/workflows deploy/workflows/deploy-production.yml` | actionlint exit 0; zizmor exit 0 `No findings to report. Good job! (1 suppressed)`; предложенный `ci.yml` патч также actionlint/zizmor exit 0; `git apply --check` обоих патчей exit 0 |
| Baseline `check --deploy` | `DJANGO_SETTINGS_MODULE=config.settings.production ... manage.py check --deploy --fail-level WARNING` | exit 1: 4 `security.W004/W008/W012/W016` + 15 `models.W045` (RawSQL constraints) |
| Предлагаемый config preview | временная копия с `foundation-config.patch`; `check --deploy --fail-level WARNING`, `check --deploy --tag security --fail-level WARNING`, middleware/logging test | security tag: exit 0 `0 issues`; полный deploy check: exit 1 только 15 `models.W045` (открытый вопрос Foundation/FND-03); JSON logging sample выдал JSON-строки с `request_id`; middleware: trusted single XFF → IP принят, multi-XFF → `None`, untrusted spoof → все forwarded удалены; cookies/proxy settings соответствуют контракту |
| Compose stand: build/up/migrations/HTTPS/static/ports/restart/logs | §8 | **не выполнено: Docker отсутствует**; переданы точные команды для тестовой VM |
| Вспомогательный PostgreSQL drill | отдельный временный кластер PostgreSQL 18.1 на `127.0.0.1:58103`, `migrate` → `seed-synthetic.py` → `pg_dump -Fc` → `pg_restore --single-transaction` в `library_ops01_restore` | миграции OK; seed создал user+role, author+book, copy, active loan, 2 audit events; dump 68 894 байт, sha256 `63330bf8f48f962b7e744639976934d7ea3845b3c9e8a99f6f215b061c5cbd5a`; `pg_restore --list` OK; restore 1.06 с; 4 проверки связей (`user_role_join`, `loan_book_copy_reader_join`, `book_author_join`, `audit_loan_join`) = 1; backup point `2026-12-17T11:40:40Z`, age 5 с; **offsite_confirmed=false**, Compose restore project/volumes не проверялись; временный кластер остановлен и удалён |

Недоступные/неприменимые инструменты и окружение фиксируются дословно без
секретов: `docker` — not found; Compose runtime на хосте не подтверждён;
Caddy CLI не установлен (валидация выполнена временным Caddy v2.11.9);
`uv sync --locked` в сессии выполнялся с локальным кэшем на E: и был прерван
из-за заполнения системного диска C:; зависимости в `.venv` восстановлены
точечно `pip install --ignore-installed --no-cache-dir` по версиям из
`pyproject.toml/uv.lock`; итоговые `just check`/`just security` выполнены на
исправленном окружении. Это ограничение локального хоста, не production-контура.
