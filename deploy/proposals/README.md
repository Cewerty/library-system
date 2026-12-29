# OPS-01 — Foundation-изменения (применены в INT-01)

Ранее предлагавшиеся OPS-01 патчи для активных `config/**`,
`.github/workflows/**`, `.dockerignore` и `justfile` **применены** интегратором
в `integration/mvp` вместе с единым контрактом структурированного логирования:

- логирование и middleware объединены по [ADR-0020](../../docs/adr/0020-structured-logging-contract.md)
  (переносимый контракт Sreda Media v1, `request_id`/`correlation_id`,
  `TrustedProxyMiddleware`, `RequestCorrelationMiddleware`);
- production settings (`config/settings/production.py`) включают HTTPS/HSTS,
  cookie-контракт, обязательный `TRUSTED_PROXY_CIDRS` и JSON `LOGGING`;
- `.dockerignore` исключает `deploy/.env*`, вложенные `.env*`,
  `deploy/.artifacts`, `deploy/backups`, `deploy/proposals`, `deploy/workflows`,
  `deploy/systemd`;
- `justfile` добавлены `check-logs` и проверка `deploy/workflows/deploy-production.yml`;
- `.github/workflows/ci.yml` добавлен job `production-static` (production
  Compose `config --quiet` + `caddy validate` в закреплённом образе).

Файлы старых пересекающихся патчей удалены, чтобы их нельзя было применить
поверх согласованного контракта. История — в OPS-01 handoff/`task/ops-01` @
`abbbcf5`.

## Открытые условия OPS-01 / QA-NFR-04

- 15 SQL-first `models.W045` осознанно подавлены
  `SILENCED_SYSTEM_CHECKS = ["models.W045"]` по решению
  [ADR-0007](../../docs/adr/0007-postgresql-integrity-and-concurrency.md);
  `check --deploy --tag security --fail-level WARNING` и полный
  `check --deploy --fail-level WARNING` выполняются в `ops-local-test`;
- `library-cleanup-auth-state.timer` включать после принятого SHA с командой
  `cleanup_auth_state` (она уже есть в INT-01, требуется решение оператора);
- реальный VPS/DNS/TLS, GitHub Environment `production`, `/etc/library/ops.env`,
  systemd timers, защищённый off-site rclone и независимая проверка
  восстановления делаются оператором на инфраструктуре после отдельного
  решения владельца.
