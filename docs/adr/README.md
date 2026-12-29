# Architecture Decision Records

Здесь фиксируются отдельные архитектурные решения и их статус. `ARCHITECTURE.md` описывает систему целиком, а ADR отвечает на вопрос «какое решение принято, почему и что оно меняет».

## Правила для разработчиков и агентов

- `Accepted` — обязательное решение. Не нарушать молча; изменение оформляется новым ADR, а старый получает `Deprecated` или ссылку на superseding ADR.
- `Proposed` — предложение, а не разрешение реализовывать его как утверждённый контракт. Требует Architecture Grilling / решения владельца.
- `Rejected` сохраняется как запись о рассмотренной альтернативе.
- Новый ADR создаётся по [0000-template.md](0000-template.md), получает следующий номер и добавляется в таблицу ниже.
- Продуктовые OPEN/DEC, инварианты и проверяемые AC остаются в PRD/DOMAIN/SPEC; ADR не дублирует их без необходимости.

## Реестр

| ADR | Решение | Статус | Дата |
|---|---|---|---|
| [0001](0001-modular-monolith.md) | Модульный монолит Django + PostgreSQL | Accepted | 14-12-2026 |
| [0002](0002-authn-ports-and-adapters.md) | Selective Ports and Adapters для AuthN и токенов | Accepted | 14-12-2026 |
| [0003](0003-server-driven-ui.md) | Django Templates/HTMX/Stimulus + TypeScript strict | Accepted | 14-12-2026 |
| [0004](0004-sync-first-async-capable.md) | Sync-first, Async-capable | Accepted | 15-12-2026 |
| [0005](0005-transactional-domain-audit.md) | Транзакционный доменный аудит отдельно от логов | Accepted | 14-12-2026 |
| [0006](0006-single-vps-compose-deployment.md) | Один VPS, Docker Compose, Caddy/Gunicorn/PostgreSQL | Accepted | 14-12-2026 |
| [0007](0007-postgresql-integrity-and-concurrency.md) | Constraints и транзакции PostgreSQL для инвариантов займов | Accepted | 14-12-2026 |
| [0008](0008-bookcopy-state-machine.md) | Конечный автомат BookCopy на python-statemachine V3 | Accepted | 14-12-2026 |
| [0009](0009-audit-recorder-contract.md) | Общий AuditRecorder и JSONB payload | Accepted | 14-12-2026 |
| [0010](0010-valkey-security-rate-limiting.md) | Valkey для security rate limiting с fail-closed | Accepted | 15-12-2026 |
| [0011](0011-jwt-refresh-sessions.md) | PyJWT и refresh-сессии в PostgreSQL | Accepted | 15-12-2026 |
| [0012](0012-assisted-account-recovery.md) | Очное восстановление доступа | Accepted | 15-12-2026 |
| [0013](0013-session-revocation-on-deactivation.md) | Отзыв сессий при деактивации аккаунта | Accepted | 15-12-2026 |
| [0014](0014-password-policy.md) | Единая парольная политика | Accepted | 15-12-2026 |
| [0015](0015-return-idempotency.md) | Идемпотентность возврата | Accepted | 15-12-2026 |
| [0016](0016-runtime-and-dependency-baseline.md) | Версии стека и воспроизводимая сборка | Accepted | 15-12-2026 |
| [0017](0017-foundation-quality-gate.md) | Строгий quality gate для агентной разработки | Accepted | 15-12-2026 |
| [0018](0018-rbac-user-role.md) | Явная прикладная роль accounts.UserRole | Accepted | 17-12-2026 |
| [0019](0019-fnd-04-url-and-ui-decisions.md) | URL-маршруты и решения UI-контракта FND-04 | Accepted | 17-12-2026 |
| [0020](0020-structured-logging-contract.md) | Контракт структурированного логирования (Sreda Media v1) | Accepted | 19-12-2026 |
| [0021](0021-local-only-backup-risk-acceptance.md) | Временное принятие риска локального backup PostgreSQL без off-site | Accepted | 29-12-2026 |
| [0022](0022-postgresql-russian-fts-and-trgm.md) | Полнотекстовый и нечёткий поиск на русском языке в PostgreSQL 18 (russian FTS + pg_trgm) | Accepted | 29-12-2026 |
| [0023](0023-college-directory-sync-ports-and-adapters.md) | Синхронизация справочника подразделений и групп колледжа (Ports & Adapters, pybreaker, tenacity) | Accepted | 29-12-2026 |
| [0024](0024-book-covers-media-subsystem.md) | Подсистема хранения, трансформации и доставки обложек книг (Media & CDN) | Proposed | 29-12-2026 |

Открытые архитектурные вопросы A-OPEN-01..06 находятся в [ARCHITECTURE.md](../ARCHITECTURE.md). Их перечисление здесь не означает принятие решения. Продуктовые решения DEC-01..07 зафиксированы в [PRD](../PRD.md).
