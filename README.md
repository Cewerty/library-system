# Library System — студенческая библиотека

**Статус:** внутренний MVP реализован и прошёл независимую приёмку INT-01/QA-01 (506 тестов, CI зелёный). Production-контур OPS-01 и публичный релиз — отдельный трек, не требующийся для внутренней демонстрации.

Система учёта физических книг студенческого клуба: каталог, поиск, самостоятельная регистрация читателей, выдача и возврат экземпляров, контроль просрочек и история займов. Дополнительная цель — ограниченный эксперимент по Agentic Software Engineering с переиспользованием инженерной инфраструктуры.

## Стек

- Django 6.1, Python 3.14, PostgreSQL 18, uv. Ветки зависимостей и правила фиксации версий — в [ADR-0016](docs/adr/0016-runtime-and-dependency-baseline.md).
- Django Templates и Partials, HTMX, Tailwind CSS с daisyUI, Stimulus + TypeScript strict, Vite. Для форм — django-crispy-forms с crispy-tailwind, для Django Admin — Unfold. Без SPA и публичного REST API.
- Modular Monolith в одном bounded context, Pragmatic DDD без догматичных tactical patterns, идиоматичный Django, Ports and Adapters для AuthN, JWT в cookies, RBAC.
- structlog, pydantic-settings, python-statemachine V3 для переходов BookCopy, Valkey + redis-py для security rate limiting (atomic Lua, fail-closed), pytest-django, Ruff, GitHub Actions, Docker Compose, Caddy, Gunicorn. Ansible — P1 для VPS.
- OpenCode и Git worktrees, ручные точки интеграции, SDD + grill-me. Orca подключается после локальной проверки.

## Документация

| Документ | Назначение |
|---|---|
| [AGENTS.md](AGENTS.md) | Правила работы агентов и quality gates |
| [PRD](docs/PRD.md) | Цели, пользователи, scope, требования |
| [DOMAIN](docs/DOMAIN.md) | Модель данных, правила, инварианты |
| [ARCHITECTURE](docs/ARCHITECTURE.md) | Архитектурные решения, NFR, инфраструктура |
| [SPEC](docs/SPEC.md) | Проверяемые сценарии и критерии приёмки |
| [ROADMAP](docs/ROADMAP.md) | MoSCoW, DAG, задачи для агентов, backlog |
| [DEMO-SCENARIO](docs/DEMO-SCENARIO.md) | Локальная демонстрация, тестовые данные и запись видео |
| [ADR](docs/adr/README.md) | Реестр архитектурных решений, статусы и шаблон нового ADR |

## Быстрый старт

Требования: Python 3.14 (через `uv`), Node 24 (через `npm`), `just` 1.46+, Docker Compose v2 с доступным daemon (для PostgreSQL 18.7 и Valkey 9.2.2), а для `just security` — установленные `gitleaks` и `actionlint` (в CI ставятся из закреплённых версий). Все значения в `.env` — локальные тестовые, не production secrets.

1. Скопируйте `.env.example` в `.env` и при необходимости измените `COMPOSE_PROJECT_NAME`, `APP_PORT` и тестовые credentials для отдельного worktree (FND-02):
   ```powershell
   Copy-Item .env.example .env
   ```
2. Установите зависимости строго из lockfiles:
   ```shell
   just install
   ```
   Рецепт выполняет `uv sync --locked` и `npm ci`.
3. Запустите dev/test Compose-контур:
   ```shell
   just compose-up
   ```
   Собирается `app` и поднимаются PostgreSQL 18.7, Valkey 9.2.2 и Django на `127.0.0.1:${APP_PORT}`. PostgreSQL и Valkey не публикуют порты на хост и доступны приложению по внутренним именам сервисов. Остановка — `just compose-down`, логи — `just compose-logs`.
4. Миграции и тесты выполняйте в app-контейнере:
   ```shell
   just compose migrate
   just compose test
   just compose test-unit
   ```
   `just compose <recipe>` — запуск любого рецепта justfile внутри сервиса `app` (например, `just compose migrate`).
5. Быстрые проверки на хосте без Docker:
   - `just check` — Ruff check/format, Pyright strict, `tsc --noEmit`, `manage.py check`, `makemigrations --check --dry-run`, production-сборка Vite/Tailwind с daisyUI и crispy-tailwind;
   - `just test-unit` — unit-тесты без внешних сервисов с покрытием `config` и `web` (порог 80% по ветвлениям);
   - `just playwright` — production-сборка и Playwright smoke (`tests/e2e/ui-smoke.spec.ts`) через локальный WSGI smoke-сервер без БД; перед первым запуском выполните `npx playwright install --with-deps chromium`;
   - `just security` — Gitleaks с редактированием вывода, `pip-audit` по runtime-экспорту `uv.lock`, `npm audit`, `actionlint`, `zizmor`.
   Для `just migrate` и `just test` на хосте (вне Compose) задайте в окружении `POSTGRES_HOST`/`POSTGRES_PORT` и `VALKEY_URL`, указывающие на доступные реальные PostgreSQL 18 и Valkey 9.2; в CI используются сервис-контейнеры с теми же версиями.

### UI baseline FND-04 и границы пакетов

FND-04 поставляет общие `templates/base.html`, `includes/` (шапка, ролевая навигация, футер, messages, POST-выход с CSRF), шаблоны ошибок 403/404/500/503, подключение production-ассетов через `static/dist/.vite/manifest.json`, общий шаблон поля crispy-tailwind с `aria-invalid`/`aria-describedby`/`errorlist`, Stimulus-контроллер `form-feedback` и HTMX-контракт partial/fallback с `Vary: HX-Request`. Минимальная страница проверки — `/ui/reference/` (а также `/ui/reference/panel/` и `/ui/reference/recovery/`): она использует только демо-данные и не заменяет пользовательские экраны.

- FND-03: доменные модели/миграции `accounts`, `catalog`, `circulation`, `audit`, публичные контракты и тесты инвариантов на PostgreSQL/Valkey.
- FND-04: общие шаблоны, partials-инфраструктура, эталонная форма/контроллер, HTMX/CSRF-контракт, Tailwind/crispy-tailwind, Playwright smoke и CI-шаг.
- FEAT-01/02/03/04: конкретные экраны каталога, входа/регистрации/восстановления и кабинета с реальными данными/сервисами, а также Admin/staff-экраны на Unfold; макет `design/fnd-04-mockup.html` остаётся дизайн-контрактом для них.
- OPS-01: production Compose/Caddy, backup/restore и `check --deploy`.

CI workflow `.github/workflows/ci.yml` запускает те же рецепты justfile на PostgreSQL 18.7 и Valkey 9.2.2 с закреплёнными образами и внешними Actions по полному SHA, устанавливает Playwright Chromium и запускает `just playwright`. Фактический прогон workflow выполняется в GitHub Actions; локально проверяются `actionlint` и `zizmor`.

## Ограничения эксперимента

По состоянию на 15 декабря 2026 г. прежний ресурс OpenCode исчерпан. Запуск пишущего агента зависит от подтверждённого доступа к провайдеру. Цель личного участия — 4–8 часов суммарно, со сверкой результатов на 4 часах и условиями остановки из [ROADMAP](docs/ROADMAP.md#4-запуск-изоляция-и-остановка). Публичный релиз требует независимой приёмки и готовой инфраструктуры.

Notion GTD: [проект](https://app.notion.com/p/435b59af086a811d8e7ef5da81f22716). Концепция согласована с В.В. Панасеней 14 декабря 2026 г. Предметные правила внутреннего MVP зафиксированы в DEC-01–07. DISC-01 и ARCH-01 закрыты. Для публичного запуска остаются политика хранения (BL-18), оператор и инфраструктура.
