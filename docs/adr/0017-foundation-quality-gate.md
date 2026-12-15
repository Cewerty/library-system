# ADR 0017: Строгий quality gate для агентной разработки

## Дата: 15-12-2026

## Статус: Accepted

## Контекст

FND-01 задаёт общий способ проверки для локальной работы и CI. QA-01 независимо проверяет реализацию по SPEC и DOMAIN. При параллельной работе агентов необходимы воспроизводимые проверки, способные остановить изменение, даже если его автор не заметил нарушение контракта.

## Решение

По Q12 локальные проверки и GitHub Actions вызывают одни рецепты из justfile. FND-01 закрепляет установку из lockfiles и запускает начальный набор проверок. Последующие пакеты добавляют свои сценарии в эти рецепты, а QA-01 проверяет полный gate на интегрированном MVP.

| Проверка | Обязательный результат |
|---|---|
| Установка | `uv sync --locked` и `npm ci` из чистого checkout. CI использует версии и образы ADR-0016. |
| Python и Django | `ruff check`, `ruff format --check`, Pyright strict для прикладного кода, `manage.py check`, `makemigrations --check --dry-run` и применение миграций на пустой PostgreSQL. `django-stubs` даёт стабы Pyright. Динамические границы ORM типизируются явно. |
| Интеграция | pytest с настоящими PostgreSQL и Valkey. Независимые транзакции и процессы проверяют конкуренцию, инварианты, откат аудита, fail-closed, отзыв и изоляцию сессий, идемпотентность и IDOR по SPEC. |
| Frontend | TypeScript strict с `tsc --noEmit`, производственная сборка Vite/Tailwind, Playwright Chromium для критических браузерных сценариев интегрированного MVP. |
| Безопасность | Gitleaks с редактированием секретов в выводе, `pip-audit` по экспорту из Python lockfile, `npm audit` по npm lockfile. Workflow проверяют actionlint и zizmor. Внешние GitHub Actions закрепляются по полному commit SHA. PR-проверки работают с минимальными разрешениями и без deployment secrets. |

### Приёмка интеграции и публичного запуска

1. QA-01 держит совокупное покрытие прикладного Python-кода не ниже **80% с включённым учётом ветвлений**. Сценарии SPEC остаются обязательными независимо от процента. Сгенерированные миграции проверяются применением на чистой БД.
2. Playwright проверяет обычную отправку формы и HTMX swap с серверной ошибкой, изоляцию пользовательского и Admin-входа и сквозной сценарий выдачи и возврата. Браузерные артефакты должны помогать разбирать падения. Временный успех повторного прогона не заменяет результат обязательной проверки.
3. Обязательные CI-проверки завершаются ошибкой при провале. Рецепты проверки не переписывают код и lockfiles. Независимые критерии SPEC/DOMAIN изменяются только при согласованном изменении требований.
4. Перед публичным запуском OPS-01 выполняет `manage.py check --deploy --fail-level WARNING` с production-конфигурацией и проверяет фактические HTTPS, периметр и восстановление по QA-NFR-04.

## Альтернатива

Ручной список команд быстрее подготовить. Он даёт разные результаты локально и в CI и позволяет пропустить проверку при передаче работы между агентами.

## Последствия

- Разделение статического анализа, интеграционных и браузерных тестов даёт быстрый диагноз и оставляет полный gate обязательным для интеграции.
- FND-01 фиксирует команды и версии инструментов. QA-01 подтверждает успешные прогоны независимо от автора реализации. Проверки реализации и решение о релизе остаются отдельными этапами.

## Ссылки

- [ROADMAP — FND-01 и QA-01](../ROADMAP.md)
- [SPEC — QA-NFR-01..05](../SPEC.md)
- [ADR 0016 — версии и lockfiles](0016-runtime-and-dependency-baseline.md)
- [DiceAPI — justfile](https://github.com/Cewerty/DiceAPI/blob/5ad6fa21899d43f42155a7206ca4418940685eb2/justfile#L11-L24)
- [University-match — CI зависимостей](https://github.com/Cewerty/University-match/blob/cbadc09f7a1537181875dc778ac8670fa372174f/.github/workflows/dependencies.yml)
- [Sreda Media — проверки Django](https://github.com/Sreda-Media/sreda-media/blob/a98d01427685630e4afbd50b393061328757a136/apps/cms-api/justfile#L17-L42)
- [Digital-hire-reports — frontend scripts](https://github.com/Cewerty/Digital-hire-reports/blob/ab3a3ca9d74f896405f0181d2c412c7e37b095c7/package.json#L7-L16)
- [GitHub — безопасное использование Actions](https://docs.github.com/en/actions/reference/security/secure-use)
- [pytest-cov — покрытие ветвлений и порог](https://pytest-cov.readthedocs.io/en/latest/config.html)
- [Playwright — запуск в CI](https://playwright.dev/docs/ci)
