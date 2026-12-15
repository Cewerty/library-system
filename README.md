# Library System — студенческая библиотека

**Статус:** проектирование, SDD baseline v0.1 · 14 декабря 2026 г. Приложение ещё не реализовано.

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
| [ADR](docs/adr/README.md) | Реестр архитектурных решений, статусы и шаблон нового ADR |

## Быстрый старт

Пока не реализован: команды установки, запуска, миграций, создания администратора и тестов должны быть проверены и добавлены foundation-агентом (FND-01/03 в ROADMAP). Не считать наличие документации доказательством работоспособности. Целевой интерфейс автоматизации — justfile; точные команды фиксировать после их реализации.

## Ограничения эксперимента

По состоянию на 15 декабря 2026 г. прежний ресурс OpenCode исчерпан. Запуск пишущего агента зависит от подтверждённого доступа к провайдеру. Цель личного участия — 4–8 часов суммарно, со сверкой результатов на 4 часах и условиями остановки из [ROADMAP](docs/ROADMAP.md#4-запуск-изоляция-и-остановка). Публичный релиз требует независимой приёмки и готовой инфраструктуры.

Notion GTD: [проект](https://app.notion.com/p/435b59af086a811d8e7ef5da81f22716). Концепция согласована с В.В. Панасеней 14 декабря 2026 г. Предметные правила внутреннего MVP зафиксированы в DEC-01–07. DISC-01 и ARCH-01 закрыты. Для публичного запуска остаются политика хранения (BL-18), оператор и инфраструктура.
