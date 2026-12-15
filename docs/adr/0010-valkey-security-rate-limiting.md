# ADR 0010: Valkey для security rate limiting

## Дата: 15-12-2026

## Статус: Accepted

## Контекст

NFR-SEC-05 требует общего rate limiting для login/registration при нескольких Gunicorn workers и возможных будущих репликах. LocMemCache не обеспечивает cross-process состояние, а generic cache `incr()` не гарантирует атомарность на всех backends. PostgreSQL-backed counters уменьшили бы число компонентов, но добавили бы writes основной БД и потребовали бы отдельной координации с регистрационной транзакцией.

Владелец выбрал Valkey как выделенный backend на основании переиспользуемого инфраструктурного опыта и желания отделить эфемерные security-counters от системы предметной записи. Обзор DiceAPI, University-match и PyBot-ITAcadem показал полезные cache/Compose/AOF/health patterns, но не production-ready Django limiter: исходный код async/Redis, встречаются fail-open, локальные limiters и небезопасный повтор handler. Поэтому переиспользуются только проверенные инфраструктурные подходы, а не middleware без адаптации и тестов.

## Решение

Принято решение использовать **один Valkey container в Docker Compose исключительно для security rate limiting в MVP**, с атомарными Lua-операциями и fail-closed для защищаемых endpoints, потому что это обеспечивает общие счётчики для workers/реплик и разгружает PostgreSQL без ослабления защиты при аварии backend.

### Детали реализации

1. Синхронный `redis-py` client и небольшой sync adapter в `accounts`. Ветки Valkey 9.2 и redis-py 8.2 и явный RESP2 определены в [ADR-0016](0016-runtime-and-dependency-baseline.md). Никаких async middleware в WSGI-only MVP.
2. Короткая параметризованная Lua script атомарно выполняет проверку, increment и TTL. Связанные counters обрабатываются одной операцией, ключи передаются явно. Раздельные `GET → INCR → EXPIRE`, динамический Lua и непроверенный generic `cache.incr()` запрещены.
3. Учитываются **все login POST и registration POST attempts**, а не только failed logins/successful registrations. Попытка расходуется до Argon2id или создания User. Это устраняет check-then-act и распределённую транзакцию Valkey + PostgreSQL; неуспешная регистрация также расходует попытку.
4. При превышении лимита возвращается контролируемый 429. При недоступности/timeout Valkey login/registration возвращают 503 до проверки credentials или создания User; tokens не выдаются. Fallback в локальную память и выполнение без counter запрещены.
5. Fail-closed ограничен защищаемыми entrypoints: анонимный каталог и операции с существующим валидным access token от limiter не зависят. Ошибки логируются без паролей, JWT, credentials из URL и лишних идентификаторов. Побочный service никогда не вызывается повторно после неизвестной ошибки limiter.
6. Включаются `appendonly yes`, `appendfsync everysec` и named volume для сохранения counters при restart; допускается потеря примерно последней секунды при аварии. Off-site backup Valkey не требуется, полная потеря VPS может сбросить окна и является остаточным риском.
7. `maxmemory` задаётся явно, политика `noeviction` не позволяет молча удалить counters; исчерпание памяти ведёт к fail-closed защищаемых операций. Valkey доступен только во внутренней сети, без published port, с healthcheck, restart policy и resource limits.
8. Valkey не является брокером, session store, Domain Audit, refresh-revocation store или источником предметных данных. Общий page/session cache и другие применения требуют отдельного обоснования.
9. Из существующих репозиториев допустимо переиспользовать после review только инфраструктурные patterns: internal/hardened Compose, AOF/volume, health/integration-test подход. Fail-open, небезопасный catch-all/retry и локальные limiters не переносятся.

### Production-лимиты по Q6.11

| Операция | Область | Попытки | Окно |
|---|---|---:|---|
| Login | IP + нормализованный username | 5 | 15 минут |
| Login | IP | 20 | 15 минут |
| Login | Нормализованный username независимо от IP | 15 | 15 минут |
| Registration | IP | 3 | 1 час |

Три login-лимита применяются одновременно и делят счётчики между пользовательским login и `/admin/login/`.
Username для счётчиков нормализуется по тем же правилам, что при входе. Лимит на username действует до
проверки credentials и не зависит от того, существует ли аккаунт. Пороги и окна конфигурируются.
Отказ по исчерпанной квоте действует до истечения окна. Порог на username замедляет распределённый перебор
и создаёт риск временного отказа во входе конкретному пользователю. IP-лимит может задевать пользователей
за общим NAT.

По Q6.12 production login и registration определяют IP клиента по контракту доверенного Caddy
из [ADR-0006](0006-single-vps-compose-deployment.md). Если достоверный IP определить нельзя,
запрос отклоняется с 503 до проверки credentials или создания User. При исчерпании квоты Lua
возвращает оставшиеся TTL блокирующих счётчиков в той же атомарной операции. Ответ 429 содержит
`Retry-After` с наибольшим из этих TTL, округлённым вверх до целых секунд.

## Альтернативы

* **PostgreSQL-backed counters:**
  * *Плюсы:* нет нового компонента, общая транзакция с регистрацией, меньше failure modes.
  * *Минусы:* дополнительная нагрузка на основную БД и смешение ответственности; владелец предпочёл выделенный backend.
* **Fail-open при недоступности Valkey:**
  * *Плюсы:* login/registration сохраняют доступность.
  * *Минусы:* brute-force/spam защита отключается в критический период; неприемлемо для security control.
* **Учёт только failed logins/successful registrations через reservation/compensation:**
  * *Плюсы:* более мягкая пользовательская политика.
  * *Минусы:* race conditions, distributed dual-write, recovery неизвестных исходов и сложные компенсации.
* **Без AOF / с eviction:**
  * *Плюсы:* проще и дешевле эксплуатация.
  * *Минусы:* restart/eviction сбрасывает окна и позволяет повторить попытки.

## Последствия

### Положительные

* [+] Общие атомарные counters для workers и будущих реплик за Load Balancer.
* [+] PostgreSQL остаётся единственным источником предметной истины и не получает writes rate limiter.
* [+] Авария Valkey, restart или memory pressure не отключают защиту незаметно.
* [+] Нет распределённой транзакции между регистрацией и расходованием квоты.

### Отрицательные

* [-] Login/registration теряют доступность при недоступности Valkey; Resilience этих endpoints ниже, хотя остальные сценарии продолжают работать.
* [-] Добавляются контейнер, RAM, локальный AOF, мониторинг и failure tests.
* [-] Неуспешная регистрация расходует попытку; fixed window допускает всплеск на границе окон.
* [-] Полная потеря локального Valkey volume может сбросить окна; это не входит в Domain RPO.

## Ссылки

* [Valkey — Redis compatibility](https://valkey.io/topics/migration)
* [Valkey — Atomic Lua scripting](https://valkey.io/topics/eval-intro/)
* [Valkey — INCR rate limiter и race conditions](https://valkey.io/commands/incr/#pattern-rate-limiter)
* [Valkey — Persistence](https://valkey.io/topics/persistence/)
* [Django 6.0 — Cache limitations](https://docs.djangoproject.com/en/6.0/topics/cache/)
* [ARCHITECTURE — NFR-SEC-05 и Security design](../ARCHITECTURE.md)
* [SPEC — AC-AUTH-02](../SPEC.md)
* [RFC 6585 §4 — HTTP 429](https://www.rfc-editor.org/rfc/rfc6585.html#section-4)
* [RFC 9110 §10.2.3 — Retry-After](https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3)
* [ADR 0004 — Sync-first, Async-capable](0004-sync-first-async-capable.md)
* [ADR 0006 — Single VPS Compose Deployment](0006-single-vps-compose-deployment.md)
