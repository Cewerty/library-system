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

- полный `manage.py check --deploy --fail-level WARNING` всё ещё содержит 15
  существующих `models.W045` (RawSQL CheckConstraint в FND-03); это отдельное
  решение Foundation/FND-03/владельца, OPS-01 их не подавляет;
- `library-cleanup-auth-state.timer` включать после принятого SHA с командой
  `cleanup_auth_state` (она уже есть в INT-01, требуется решение оператора);
- реальный VPS/DNS/TLS, GitHub Environment `production`, `/etc/library/ops.env`,
  systemd timers, защищённый off-site rclone и независимая проверка
  восстановления делаются оператором на инфраструктуре после отдельного
  решения владельца.
