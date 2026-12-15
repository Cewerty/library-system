# ADR 0016: Версии стека и воспроизводимая сборка

## Дата: 15-12-2026

## Статус: Accepted

## Контекст

FND-01 должен воспроизводить одну конфигурацию окружения в свежем checkout, локальной разработке и CI. A-OPEN-05 определяет базовые ветки, а проверяемые patch-версии и образы фиксируются при bootstrap.

## Решение

По Q11 действуют следующие ветки зависимостей:

| Зона | Baseline |
|---|---|
| Backend | Python 3.14, Django 6.1, psycopg 3, PyJWT 2.15, python-statemachine 3.2 с синхронными callbacks |
| Хранилища | PostgreSQL 18, Valkey 9.2, синхронный redis-py 8.2 с явно заданным RESP2 |
| Frontend | Node 24 LTS, Vite 8, Tailwind 4 с daisyUI 5, TypeScript 7 в strict-режиме, HTMX 2, Stimulus 3. Формы и тема Django Admin определены в ADR-0003. |

### Детали реализации и проверки

1. FND-01 выбирает актуальные совместимые patch-версии и коммитит `uv.lock` и `package-lock.json`. Образы фиксируются тегом и digest. Обновления зависимостей идут через изменение lockfiles либо ссылок на образы и повтор quality gates.
2. CI устанавливает зависимости из зафиксированного состояния через `uv sync --locked` и `npm ci`. Проверки охватывают миграции на PostgreSQL, сохранность данных при рестарте контейнера, синхронные переходы FSM, реальный Valkey с Lua и frontend-сборку с `tsc --noEmit`.
3. Реализация Valkey adapter соблюдает ADR-0010 и ADR-0004. Таймаут Lua с неизвестным результатом не приводит к автоматическому повтору команды и не разрешает выполнить защищённую операцию.
4. Фактически выбранные patch-версии, digests и результаты проверок фиксируются в FND-01. Этот ADR задаёт baseline для сборки.

## Альтернатива

Указывать только диапазоны зависимостей и плавающие теги образов проще при bootstrap. Два запуска могут получить разные транзитивные зависимости и разные исполняемые образы.

## Последствия

- Изменения окружения видны в diff lockfiles и ссылок на образы.
- Поддерживаемые ветки получают patch-обновления через обычный review и повтор CI.

## Ссылки

- [ROADMAP — FND-01](../ROADMAP.md)
- [ADR 0003 — пользовательский интерфейс](0003-server-driven-ui.md)
- [Django — поддерживаемые версии](https://www.djangoproject.com/download/#supported-versions)
- [Django 6.1 — поддерживаемые версии Python](https://docs.djangoproject.com/en/6.1/releases/6.1/#python-compatibility)
- [PostgreSQL — поддерживаемые версии](https://www.postgresql.org/support/versioning/)
- [Valkey — поддерживаемые версии](https://valkey.io/download/#supported-versions)
- [redis-py — выбор RESP](https://redis.readthedocs.io/en/stable/examples/connection_examples.html)
- [python-statemachine — выбор синхронного движка](https://python-statemachine.readthedocs.io/en/latest/async.html#engine-selection)
- [Node.js — LTS](https://nodejs.org/en/about/previous-releases)
- [Vite 8 — поддержка Node.js](https://vite.dev/blog/announcing-vite8#node-js-support)
- [uv — lock и sync](https://docs.astral.sh/uv/concepts/projects/sync/)
