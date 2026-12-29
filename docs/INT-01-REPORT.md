# INT-01 / QA-01 — отчёт о сведении и независимой приёмке

Дата: 19.12.2026

Кодовый SHA кандидата: `3fe33d96743a4560d0023a7334d24a2614e851cb` (`integration/mvp`).
Финальный документ-коммит (этот отчёт и статус ROADMAP) не меняет исполняемый код.

## Что сведено

- `task/qa-01` @ `a6b573c`: 40 файлов независимых тестов/HTTPS-стенда и concurrency-тесты
  `tests/qa/accounts/test_races.py`, `tests/qa/circulation/test_races.py`.
- 9 согласованных owner-патчей (Foundation logging/QA tooling, Accounts/Auth, Catalog,
  Circulation, Audit, UI) и CI-шаг `just playwright-qa`.
- Audit `5d0eebe`: operational-лог `audit.event` пишется только после commit
  (`transaction.on_commit`), доменный `AuditEvent` остаётся синхронным; при rollback
  ложного `audit.event` нет.
- Foundation/OPS logging-контракт: [ADR-0020](adr/0020-structured-logging-contract.md)
  на основе переносимого контракта Sreda Media v1. Скопированы
  `docs/examples/logs/log-event.v1.schema.json`, `valid.jsonl` и профиль
  `library-examples.jsonl`; добавлены `just check-logs` и `scripts/check_log_schema.py`.
  Объединены `configure_logging`/`build_logging_config`, `RequestCorrelationMiddleware`
  (`request_finished`, `X-Request-ID`/`X-Correlation-ID`, `correlation_id`, `request_id`) и
  `TrustedProxyMiddleware` (`TRUSTED_PROXY_CIDRS`), production HTTPS/HSTS/cookies/LOGGING.
- OPS-01 (`ef939e6` + исправления `d5c2565`, `3f381dd`, `cf9856e`): production Compose,
  Caddy/Gunicorn/systemd/скрипты/runbook сведены в `integration/mvp`; исправлены
  PID-limit синтаксис Compose, запуск Caddy с явной командой и приоритет изолированного
  env в restore drill; добавлены CI jobs `production-static` и `ops-local-test`.
- Закрыты независимые пробелы QA-01:
  - `tests/qa/accounts/test_deactivation_active_loan.py` — AC-AUTH-07: предупреждение о
    ACTIVE займе, сохранность займа, аудит деактивации, отзыв JWT/refresh, отказ новой
    выдачи, возврат библиотекарем, откат деактивации/auth_version/сессий при сбое AuditEvent;
  - `tests/qa/accounts/test_identity_port.py` — QA-NFR-02: единый контракт `IdentityPort`
    для `LocalIdentityAdapter` и `FakeIdentityAdapter`;
  - `tests/qa/operations/test_resilience_logging.py` обновлён под ADR-0020: проверяются
    обязательные поля контракта, `request_finished`, `X-Request-ID`/`X-Correlation-ID`,
    связь `correlation_id` с `AuditEvent`, отсутствие секретов и rollback-лог.

## Доказательства на SHA `3fe33d9`

CI GitHub Actions: [run 50424828606](https://github.com/Cewerty/library-system/actions/runs/50424828606)
— все три job-а зелёные.

| Проверка | Фактический результат |
|---|---|
| `Quality gate (PostgreSQL 18 + Valkey 9.2)` | `506 passed` (76.81s), покрытие ветвлений `88.20%` (порог 80%), `just check`/`just security` зелёные |
| `just playwright` (UI smoke) | `6 passed` |
| `just playwright-qa` (HTTPS QA E2E) | `10 passed` |
| `Production config static checks` | production Compose `config --quiet` + `caddy validate` — success |
| `OPS local-test production-profile stand` | `env_check` ok, build/migrate/collectstatic, `check --deploy --tag security` (0 issues), HTTPS smoke (`healthz`, `readyz`, HSTS, `X-Request-ID`, `X-Correlation-ID`, redirect, forwarded spoof, static), PostgreSQL down → `healthz=200`/`readyz=503`, Valkey down → `readyz=200`, restart/persistence, `backup_health` ok, изолированный `restore_drill` success (local profile, `offsite_confirmed=false`) |

Повторные зелёные прогоны того же кода/контракта: run `50423916108` (SHA `cf9856e`,
`503 passed`, QA E2E 10 passed, OPS local-test success); ранее `50422152745` и
`50421502820` (QA E2E 10 passed). Дополнительно независимый повторный прогон
`just playwright-qa` на финальном SHA выполнен ещё раз (см. финальный CI run ветки).

## Статус QA-01

QA-01 закрыт для функционального MVP: Must AC по SPEC, QA-NFR-01/02/03/05, реальные
PostgreSQL/Valkey, повторяемые Playwright-прогоны и отсутствие flake подтверждены на
финальном кандидате; Audit rollback и Foundation/OPS logging-контракт закрыты.

Вне закрытия QA-01 (условия публичного релиза) остаются:

- QA-NFR-04 / OPS-01: реальный VPS, DNS/TLS, GitHub Environment `production`,
  `/etc/library/ops.env`, systemd timers, защищённый off-site rclone и независимое
  восстановление на реальных данных; локальный стенд проверяет только механику;
- REL-01 — человеческая приёмка владельцем.

Решение владельца по `models.W045` оформлено отдельным коммитом: SQL-first CHECK
сохранены, `SILENCED_SYSTEM_CHECKS = ["models.W045"]` добавлен по
[ADR-0007](adr/0007-postgresql-integrity-and-concurrency.md), а полный
`manage.py check --deploy --fail-level WARNING` добавлен в CI `ops-local-test`.

## Очистка

Stash `pre-int01 working tree (QA source + old patches)` проверен: все его пути уже
присутствуют в HEAD, уникальных файлов нет; полный патч сохранён вне репозитория в
`E:/library-worktrees/pre-int01-stash-backup.patch`, после чего stash удалён.
