# ARCHITECTURE — Library System

Baseline v0.1 · 14 декабря 2026. Согласованные решения и NFR отражают обсуждение владельца проекта. Конкретный VPS, профиль нагрузки, детали токенов и модель исполнения подлежат проверке/уточнению; стратегия асинхронности предложена, но ещё не утверждена отдельно.

## 1. Драйверы и решения

| Характеристика | Приоритет | Следствие |
|---|---|---|
| Data Integrity | Критический | ACID, ограничения PostgreSQL, тесты конкуренции |
| Durability | Критический | Персистентные данные, внешние резервные копии, восстановление |
| Availability | Высокий | SLO, внешние проверки |
| Resilience | Высокий | Перезапуск, bounded retry, timeouts |
| Auditability | Высокий | Транзакционный аудит отдельно от операционных логов |
| Security | Высокий | RBAC, безопасная аутентификация, DevSecOps |
| Modifiability | Средний | Заменяемый AuthN-адаптер |
| Performance | Средний | Измерения на бюджетном VPS, оптимизация по фактам |

**AD-01 — Modular Monolith + Pragmatic DDD ([ADR-0001](adr/0001-modular-monolith.md)).** Один репозиторий, приложение, PostgreSQL и один bounded context библиотеки. Предметные модули, явные application services и инварианты применяются прагматично, без догматичного внедрения всех tactical DDD patterns: Django Apps не являются отдельными bounded contexts, а Aggregate/Repository/Domain Event интерфейсы не создаются ради терминологии. ORM, constraints и идиоматичные Django-операции являются частью модели и защиты инвариантов. Без SPA, микросервисов, отдельного сервиса аудита, событийной шины и DI-контейнера. Утверждены четыре Django Apps: `accounts`, `catalog`, `circulation`, `audit`, а также `web` composition без моделей и миграций. Application services для критических мутаций, forms/views для HTTP/UI.

**Границы `catalog`/`circulation` — согласовано 15 декабря 2026 в Architecture Grilling.** Зависимость однонаправлена: `circulation → catalog`; обратный импорт запрещён. `catalog` владеет Author/Category/Book/BookCopy, локальными правилами и FSM экземпляра. `circulation` владеет Loan и application-service оркестрацией операций, которым нужна атомарная проверка Loan и BookCopy: выдача/возврат/потеря/компенсации, guarded-архивирование Book/BookCopy и guarded-переходы BookCopy. Это координация use case на application layer, а не перенос локальных предметных правил каталога или смена владельца таблиц. Операции вызывают локальные возможности `catalog` внутри общей `transaction.atomic()` и не используют неатомарный предварительный SELECT. Для сквозных экранов web/composition-слой проекта объединяет публичные read queries модулей; он не содержит предметных правил и мутаций. Generic repositories, event bus и денормализованный ON_LOAN для разрыва зависимости не вводятся.

**Границы `accounts`/`audit`/`web` — согласовано 15 декабря 2026 в Architecture Grilling.** `accounts` владеет User, локальной идентичностью, RBAC, Identity/Token ports и adapters, registration/recovery/token services; он использует публичный AuditRecorder, но не импортирует `catalog`/`circulation`. `audit` владеет AuditEvent, AuditRecorder и read queries аудита и не импортирует application services остальных модулей. Data-связь `AuditEvent.actor` с `AUTH_USER_MODEL` разрешена и не считается application-layer циклом. `circulation` предоставляет query собственных займов; `web` компонует его с профилем для кабинета и объединяет другие сквозные read-only экраны. `web` не имеет моделей, миграций, предметных правил или мутаций. Identity/Token adapters не используются предметными модулями. FND-03 владеет исходными общими миграциями и публичными контрактами; дальнейшие изменения схемы выполняет назначенный владелец соответствующего app. Универсальный `core` с чужими моделями и скрытый предметный аудит через Django signals запрещены.

**RBAC и `accounts.UserRole` — зафиксировано 17 декабря 2026 ([ADR-0018](adr/0018-rbac-user-role.md)).** Прикладная роль пользователя хранится в `accounts.UserRole` (`OneToOneField` на User, значения `reader`/`librarian`/`admin`, CHECK в PostgreSQL). `UserRole` — единственный источник прикладной роли для серверных проверок; отсутствие записи не даёт привилегий библиотекаря или администратора. Саморегистрация создаёт `reader` без `is_staff` и привилегированных permissions; назначение роли и деактивация идут через application service `accounts` с аудитом. Django `is_staff`, Groups и permissions остаются инфраструктурным контуром `/admin/` и не заменяют `UserRole`: для Admin нужны одновременно активный `is_staff`, актуальные permissions и согласованная роль. JWT claims не являются источником актуальной роли.

**AD-02 — Selective Ports and Adapters ([ADR-0002](adr/0002-authn-ports-and-adapters.md)).** Разделить установление личности (Identity/Authentication Port) и выпуск/проверку/отзыв токенов (Token Service Port). Локальный адаптер использует Django credentials, JWT-адаптер — проверенную библиотеку. Внутренний User и RBAC независимы от внешнего провайдера. Колледжный/клубный AuthN — будущий адаптер; его протокол, доступ, связывание аккаунтов не подтверждены. Не делать фиктивную реализацию OIDC и не блокировать MVP внешним AuthN. JWT не заменяет авторизацию. Адаптеры не должны требовать обёрток над каждым ORM-вызовом.

**AD-03 — Server-driven UI ([ADR-0003](adr/0003-server-driven-ui.md)).** Django Templates/Partials рендерят HTML; HTMX отправляет запросы и заменяет фрагменты, `django-htmx` определяет представление ответа; Stimulus + TypeScript strict ведёт только локальное UI-поведение; Tailwind оформляет; Vite собирает ресурсы. Один origin. Проверять lifecycle контроллеров после swap и tsc; не переносить предметное состояние на клиент. Для MVP пользовательские формы рендерятся через django-crispy-forms с crispy-tailwind, общие CSS-компоненты оформляет daisyUI. Тему Django Admin предоставляет django-unfold. `django-filter` применяет объявленные фильтры к выборкам после ограничения доступа по RBAC. Готовые Stimulus Components опциональны.

**AD-05 — Конечный автомат BookCopy ([ADR-0008](adr/0008-bookcopy-state-machine.md)).** Согласованные переходы BookCopy реализуются в доменном service (в текущей терминологии — application service) с использованием `python-statemachine` V3, а не собственной FSM. Django ORM остаётся persistence, транзакции и аудит выполняются тем же service, ORM/БД продолжают защищать инварианты. Зависимость фиксируется в lockfile; совместимость конкретной V3 и API проверяется в A-OPEN-05 до реализации. Библиотека не заменяет permission checks и не даёт прямого редактирования статуса через Admin.

**AD-04 — Sync-first, Async-capable ([ADR-0004](adr/0004-sync-first-async-capable.md)), согласовано 15 декабря 2026.** MVP использует только синхронный WSGI + Gunicorn sync workers: views, middleware, services, ORM, аудит, локальная auth и Argon2id синхронны. Общие service contracts не возвращают awaitable; ASGI, async views/adapters и `DJANGO_ALLOW_ASYNC_UNSAFE` в MVP запрещены. Async-capable означает лишь возможность будущего перехода через отдельный ADR при подтверждённом сценарии и измерениях, а не поддерживаемый сейчас runtime mode. Транзакции выполняются цельной синхронной функцией; Django 6.0 не поддерживает транзакции в async mode. Критические эффекты не выполняются fire-and-forget или через `on_commit`; backup выполняет системный планировщик, отдельные workers/брокер не вводятся. Generic retry мутаций запрещён; повтор возможен только после доказанного rollback и при безопасности операции, но не при неизвестном результате commit. Workers/threads/DB connections и внешние операции имеют явные конечные лимиты; внешнее I/O — connect/read/total timeout и общий бюджет попыток. Точные ресурсные лимиты устанавливает OPS-01 для фактического VPS.

**AD-06 — Domain Audit contract ([ADR-0009](adr/0009-audit-recorder-contract.md)).** Все предметные services записывают аудит через небольшой общий интерфейс `AuditRecorder`. `AuditEvent` имеет стабильные actor/action/entity_type/entity_id/occurred_at/correlation_id и PostgreSQL JSONB `payload` для action-specific изменений, причин и безопасных before/after значений. По Q9 recorder проверяет JSONB по явному списку полей для действия. `audit` применяет единые серверные ограничения к списку и отдельным событиям, включая Admin. Читатель получает историю из своих Loan через `circulation`. Секреты и избыточные PII запрещены. Индексы выбираются при реализации под сортировку и разрешённые фильтры. Интерфейс допускает fake/mock для unit-тестов и подключается явно без DI-контейнера; обязательные integration-тесты используют реальный recorder и PostgreSQL, чтобы доказать атомарность, а не только вызов mock.

**AD-07 — Valkey security rate limiting ([ADR-0010](adr/0010-valkey-security-rate-limiting.md)), согласовано 15 декабря 2026.** Один Valkey container используется только для login/registration counters. Синхронный `redis-py` adapter выполняет check + increment + TTL короткой параметризованной Lua script. Учитываются все POST attempts до Argon2id/создания User, включая неуспешную регистрацию, поэтому распределённая транзакция с PostgreSQL не нужна. Превышение — 429; недоступность/timeout — fail-closed 503 без credentials/мутаций/токенов, без memory fallback. Существующий access token и анонимный каталог продолжают работать. Valkey размещается во internal network без published port, с bounded pool/timeouts/maxmemory, `noeviction`, AOF everysec + volume, health/restart/resource limits. Это не session/page cache, брокер или предметное хранилище; off-site backup counters не требуется.

## 2. Согласованные NFR

P0 — базовые требования MVP; P1 — production hardening, без блокирования функционального прототипа. Цели P1 сохраняются, но их достижение нельзя заявлять до измерения. Полноценный SLO измеряется после релиза; безопасность и восстановление — до публичного релиза.

| ID | Требование | Приоритет / проверка |
|---|---|---|
| NFR-AVAIL-01 | SLO 99% за скользящие 30 дней (временной бюджет 7 ч 12 мин) | P1 tracking; внешний синтетический SLI предпочтителен, точные endpoint/интервал/критерии успеха уточнить |
| NFR-PERF-01 | Целевой пик 100 RPS | P1, нагрузочный тест |
| NFR-PERF-02 | p99 ≤ 3 с при согласованном профиле | P1, нагрузочный тест |
| NFR-PERF-03 | p95 обычных операций ≤ 500 мс | P1, нагрузочный тест |
| NFR-RES-01 | Автоматическое восстановление приложения после аварийного завершения | P0, проверка перезапуска |
| NFR-RES-02 | Ограниченный exponential backoff с jitter только для безопасных повторов, лимит попыток и общий бюджет | P1 расширенные политики; P0 не допускать небезопасных повторов |
| NFR-DATA-01 | Подтверждённые транзакции сохраняются после рестарта приложения | P0, проверка сохранности |
| NFR-DATA-02 | Инварианты выдерживают конкуренцию | P0, PostgreSQL integration tests |
| NFR-DATA-03 | RPO ≤ 24 ч, RTO ≤ 2 ч | P0 перед публичным релизом, внешние backup + restore drill |
| NFR-AUDIT-01 | Критические предметные операции фиксируются в Domain Audit Trail | P0, тест атомарности/полноты |
| NFR-SEC-01 | HTTPS пользовательских запросов | P0, smoke test релиза |
| NFR-SEC-02 | JWT access/refresh в HttpOnly, Secure, SameSite cookies; CSRF; ротация/отзыв refresh, актуальные права и is_active; изолированная database-backed staff session только для Admin с отзывом при recovery | P0, интеграционные security tests обоих контуров |
| NFR-SEC-03 | Хеширование паролей Argon2id средствами Django | P0, тест/настройка hasher |
| NFR-SEC-04 | Единая RBAC с серверной проверкой, защита от IDOR; актуальные is_active/is_staff/permissions, запрет обхода read-only/hard delete даже superuser | P0, матрица негативных тестов JWT и Admin |
| NFR-SEC-05 | Общие Valkey counters для всех login/registration POST attempts; atomic Lua check + increment + TTL; 429 при превышении, fail-closed 503 при недоступности без побочных эффектов; лимиты/окна конфигурируемы | P0, реальные Valkey multi-process/concurrency/failure/restart tests; production-значения определены в ADR-0010 |
| NFR-OBS-01 | structlog JSON stdout, request/correlation ID, без секретов и лишней PII | P0, проверка логов |
| NFR-OBS-02 | Health/readiness, мониторинг доступности и ошибок | P0 базовый контур; P1 расширение |
| NFR-MOD-01 | Замена AuthN-адаптера без изменения предметной логики | P0, контрактные тесты с fake adapter |
| NFR-OPS-01 | Воспроизводимый автоматизированный деплой | P0 минимальный pipeline; P1 Ansible provisioning |
| NFR-CFG-01 | Типизированная конфигурация pydantic-settings | P0, fail-fast при некорректной конфигурации |
| NFR-QA-01 | Воспроизводимые обязательные quality gates по ADR-0017 | P0, успешный CI |

### Конкурентность и async — согласовано 15 декабря 2026

| ID | Требование | Приоритет / проверка |
|---|---|---|
| NFR-CONC-01 | Конкурентные запросы не нарушают инварианты; уточняет NFR-DATA-02 | P0, PostgreSQL integration tests |
| NFR-CONC-02 | Workers, threads, одновременные внешние операции и DB connections явно ограничены конфигурацией; OPS-01 задаёт конечный бюджет для VPS, неограниченный fan-out запрещён | P0, конфигурационные проверки и restart smoke |
| NFR-CONC-03 | Каждое используемое внешнее I/O имеет connect/read/total timeout и общий конечный бюджет попыток; отсутствие I/O не требует искусственной реализации | P0 при наличии такого I/O, тесты таймаутов/бюджета |
| NFR-ASYNC-01 | Async рассматривается только для подтверждённого external I/O или long-lived сценария через отдельный ADR; это не требование добавить ASGI | P1, новый ADR и измерения |
| NFR-ASYNC-02 | Длительная некритичная операция выносится из запроса только при реальном сценарии и выбранном durable execution backend | P1, отдельный контракт execution |
| NFR-ASYNC-03 | При появлении фоновых задач обязательны bounded retry, observability, идемпотентность и обработка неизвестного результата | P1, failure/recovery tests |

MVP остаётся WSGI-only; эти условные P1-требования не разрешают внедрять ASGI, очереди или workers заранее.

## 3. Security design

Локальная регистрация использует штатный password hasher Django, Argon2id; пароль не шифруется обратимо. Token Service в `accounts` использует PyJWT с фиксированным HS256 и отдельным случайным ключом не менее 256 бит. Валидатор требует ожидаемый тип токена, `iss`, `aud`, `sub` и `exp`. Для каждого входа PostgreSQL хранит refresh-сессию с текущим поколением и состоянием отзыва. Ротация атомарно меняет поколение, поэтому один refresh нельзя успешно обменять дважды. Повтор подлинного неистёкшего refresh предыдущего поколения немедленно отзывает его refresh-сессию без льготного окна. Access действует до 5 минут с выдачи, refresh — до 30 минут с входа или последней успешной ротации. Оба срока ограничены 8 часами с момента входа ([ADR-0011](adr/0011-jwt-refresh-sessions.md)). Access JWT содержит идентификатор сессии `sid`. На каждом защищённом запросе сервер по `sid` и `sub` проверяет в PostgreSQL, что сессия существует, принадлежит пользователю, не отозвана и не истекла. После JWT logout или защитного отзыва при повторе ранее выданный access отклоняется со следующего запроса. При recovery по FR-AUTH-03 уже выданные access перестают действовать после повышения `auth_version` ([ADR-0012](adr/0012-assisted-account-recovery.md)). Проверка актуальности is_active и прав на сервере; JWT claims о роли не считать неизменно актуальными. CSRF для любых изменяющих cookie-auth запросов, включая login/logout и HTMX; не хранить токены в localStorage. Admin и пользовательские routes используют единую RBAC, но изолированные auth contours по следующему согласованному контракту. Rate limiting с учётом доверенного proxy и ограничением памяти/CPU. Не раскрывать существование аккаунта без необходимости. Не выкладывать публично до утверждения политики хранения и обработки данных (DEC-06/BL-18), назначения оператора и готовности инфраструктуры (DEC-07/A-OPEN-04), а также закрытия остальных security release blockers.

**JWT cookies и CSRF — Q6.5 и Q6.9.** `__Host-library_access` имеет `Path=/`, `__Secure-library_refresh` — `Path=/auth/session/`. Обе cookies host-only с `HttpOnly`, `Secure`, `SameSite=Lax` и сроком до `exp`. POST refresh и logout находятся под `/auth/session/`. Logout удаляет обе cookies по путям установки. Общая cookie Django CSRF `__Host-library_csrf` имеет `Path=/`, `Secure` и выставляется без `Domain`. Django `CsrfViewMiddleware` проверяет изменяющие запросы, включая login, registration, refresh и logout. Формы передают `{% csrf_token %}`, HTMX — `X-CSRFToken` из серверного HTML. Успешный JWT login ротирует CSRF-секрет, следующая страница получает новый токен. Login и registration учитывают попытки с невалидным CSRF по ADR-0010.

**Admin/Auth contours — согласовано 15 декабря 2026:** обычные routes принимают только JWT, `/admin/` — только штатную database-backed staff session. Это два infrastructure auth mechanisms с одним внутренним User и единой RBAC, без cross-authentication. Admin cookie `__Secure-library_admin_session`: `Path=/admin/`, HttpOnly, Secure, SameSite=Lax, host-only, 8 часов rolling; expired sessions очищаются `clearsessions` системным планировщиком. `/admin/login/` использует общий Identity Port, Argon2id и Valkey limiter; при outage новый login получает 503, существующая session продолжает работать. Активные is_active/is_staff, актуальные permissions и согласованная прикладная роль `accounts.UserRole` ([ADR-0018](adr/0018-rbac-user-role.md)) проверяются на каждом запросе, permission cache ограничен request. Recovery инвалидирует staff sessions через password/session auth hash и отзывает refresh; logout контуров независим. Admin mutations используют CSRF и общие services; Django LogEntry не заменяет AuditEvent. AuditEvent add/change/delete и catalog hard delete/delete_selected запрещены для всех ролей, включая superuser.

**Rate limiting — согласовано ADR-0010:** Valkey, атомарные Lua counters, все login/registration POST attempts до Argon2id/создания User, включая неуспешную регистрацию; 429 при превышении и fail-closed 503 при недоступности/timeout без credentials/мутаций/токенов. Это исключает distributed dual-write и check-then-act; rollback регистрации не компенсирует attempt. Существующий access token и анонимный каталог не зависят от limiter. В production вход ограничен 5 попытками за 15 минут на пару IP + нормализованный username, 20 за 15 минут на IP и 15 за 15 минут на нормализованный username независимо от IP. Регистрация ограничена 3 попытками за час на IP. Обычный вход и Admin делят все три входных счётчика. Пороги и окна конфигурируются. Ответ `429` указывает `Retry-After` по наибольшему оставшемуся TTL исчерпанной квоты, округлённому вверх до целых секунд. Lua возвращает TTL в атомарной операции проверки лимитов. Тесты используют уменьшенные настройки и управляемое время.

**Доверенный ingress — Q6.12.** Caddy принимает весь публичный трафик. Listener Gunicorn доступен только Caddy по выделенной внутренней сети, без публикации порта. Caddy заменяет входящие `X-Forwarded-For` и `X-Forwarded-Proto` данными соединения. Django принимает единственный IP из `X-Forwarded-For` только от доверенного Caddy. Если в production достоверный IP определить нельзя, login и registration отвечают 503 до проверки credentials и создания User ([ADR-0006](adr/0006-single-vps-compose-deployment.md)).

**Деактивация аккаунта.** Application service `accounts` в одной транзакции меняет `is_active`, повышает `auth_version`, отзывает все refresh-сессии и записывает AuditEvent. Admin сохраняет текущую версию аутентификации в staff session при входе и сверяет её на каждом защищённом запросе вместе со штатным session auth hash. Прежние JWT и staff sessions отклоняются со следующего запроса, даже если аккаунт снова сделать активным ([ADR-0013](adr/0013-session-revocation-on-deactivation.md)).

**Парольная политика.** При регистрации, recovery и установке пароля staff сервер проверяет длину 15–128 символов и версионированный локальный список распространённых паролей, который содержит минимум 3000 значений допустимой длины. Argon2id используется для хранения. Подробности валидаторов и ввода определены в [ADR-0014](adr/0014-password-policy.md).

## 4. Инфраструктура и эксплуатация

Бюджет ~500 ₽/месяц; тариф не выбран. Ориентир 1–2 vCPU, желательно от 2 ГБ RAM, 20 ГБ SSD (не гарантия ни доступности тарифа, ни 100 RPS). Один VPS — SPOF.

```mermaid
flowchart TD
  B[Browser / HTTPS] --> C[Caddy]
  subgraph VPS[Один VPS / Docker Compose]
    C --> D[Django + Gunicorn]
    D --> P[(PostgreSQL / volume)]
    D --> V[(Valkey / AOF volume / rate limits only)]
  end
  P -. backup .-> O[Off-site storage]
  M[External uptime monitor] --> C
  D -. errors/logs .-> E[External monitoring if available]
```

- 12-Factor: ENV-конфигурация, разделение build/release/run, stdout logs, процессы без локального предметного состояния. Предметное состояние — в PostgreSQL, резервные копии отдельно от VPS. Эфемерные security-counters — в Valkey с локальным AOF volume, не в локальной памяти workers.
- Будущий путь масштабирования: stateless-реплики Django/Gunicorn за Load Balancer с общей PostgreSQL и общими секретами/session/rate-limit storage. Это не текущий production baseline и не автоматическое следствие 12-Factor: потребуются отдельное инфраструктурное решение, LB/health checks, управление миграциями, статикой и наблюдаемостью. Сначала измеряются один VPS и фактический профиль нагрузки.
- Caddy TLS/reverse proxy, статика после сборки и collectstatic; конфигурация trusted hosts/proxy/security headers; health/readiness с минимальной утечкой данных. DB не публиковать наружу, отдельные runtime credentials; секреты не в Git.
- Docker Compose с персистентными PostgreSQL/Valkey volumes, restart policy, ограничением ресурсов и ротацией логов. Valkey только во internal network без published port, с maxmemory/noeviction, AOF everysec и healthcheck. GitHub Actions для checks и контролируемого deployment; Ansible P1 для provisioning/deploy при наличии VPS. Миграции и rollback описать в runbook; не предполагать обратимость каждой миграции.
- Резервное копирование PostgreSQL pg_dump по расписанию (не реже цели RPO), хранение вне VPS, ограничение доступа и защита данных; проверить restore на изолированной БД. Valkey counters не входят в Domain RPO и не копируются off-site; локальный AOF нужен только для continuity при restart, полная потеря volume является задокументированным риском. Настроить внешнюю доступность/ошибки (переиспользовать GlitchTip, Uptime Kuma, Telegram alerting при наличии), не устанавливать тяжёлый стек на малом VPS. Затраты на внешнее хранение не подтверждены.
- DevSecOps: secret/dependency scanning, статический анализ, security checks, минимальные привилегии. Lightweight SRE: SLI/SLO, error budget, runbook, мониторинг, восстановление. Operational Logging отдельно от Domain Audit Trail (см. DOMAIN).

## 5. Верификация производительности

Предварительный профиль: 5 RPS/5 мин baseline, 10 RPS/10 мин normal, 25 RPS/10 мин elevated, 50 RPS/5 мин stress, 100 RPS/1 мин peak. Это стартовый план эксперимента, не доказательство способности обслуживать нагрузку. Использовать Locust или k6; закрепить доли запросов, объём данных, concurrency, длительность, окружение, error rate/timeout policy и критерии обычной операции. Отдельно измерять auth с Argon2id, каталог/поиск, запись; не считать отказанные запросы успешными. Собирать p95/p99, throughput, ошибки, RAM/CPU/DB. Оптимизировать SQL/N+1, индексы, пагинацию, число workers/соединений, rate limits до усложнения архитектуры.

По Q13 прикладной кэш данных и HTML вне MVP. Вернуться к нему в HARD-03, если замеры HARD-01 покажут конкретное узкое место. Valkey выделен для security rate limiting по [ADR-0010](adr/0010-valkey-security-rate-limiting.md).

## 6. Открытые решения архитектуры

- A-OPEN-01 — **закрыт 15 декабря 2026:** AD-04 Accepted, MVP WSGI-only, NFR-CONC/ASYNC согласованы. Точные workers/threads/DB limits остаются конфигурацией OPS-01/A-OPEN-04 и не требуют нового решения execution model.
- A-OPEN-02 — **закрыт 15 декабря 2026.** Согласованы PyJWT, refresh-сессии в PostgreSQL, TTL, отзыв при повторе и немедленный отзыв access, профиль JWT и браузерный контракт cookies/CSRF (ADR-0011), Valkey backend/attempt semantics/fail-closed и production-лимиты с `Retry-After` (ADR-0010), доверенный ingress Caddy (ADR-0006), изолированная Admin staff session (ADR-0002), очное восстановление (ADR-0012), отзыв сессий при деактивации (ADR-0013) и парольная политика (ADR-0014). Продуктовая политика определена DEC-03.
- A-OPEN-03 — **закрыт для MVP по Q7.** Синхронный контракт Identity Port и Token Service Port, fake adapter и `accounts.User` на `AbstractUser` определены в ADR-0002. Протокол внешнего провайдера и связывание аккаунтов отложены до его спецификации и доступа.
- A-OPEN-04 — **граница приёмки согласована по Q10.** Локальный MVP проверяется по QA-NFR-03. VPS/DNS/TLS, защищённые off-site backup PostgreSQL, наблюдение, оператор, бюджет и ресурсные лимиты подтверждаются в OPS-01 до публичного запуска. Измерение SLI/SLO и нагрузочный профиль остаются в HARD-01/02.
- A-OPEN-05 — **закрыт по Q11.** Согласованные ветки Python, Django, PostgreSQL, Valkey, frontend toolchain и правила фиксации определены в [ADR-0016](adr/0016-runtime-and-dependency-baseline.md). FND-01 выбирает patch-версии, создаёт lockfiles и подтверждает чистую установку и интеграционные проверки.
- A-OPEN-06 — **закрыт по Q8.1 и Q8.2.** Граница `transaction.atomic()` и порядок `User` читателя → `Book` → `BookCopy` → существующий `Loan` определены в [ADR-0007](adr/0007-postgresql-integrity-and-concurrency.md). Там же по Q8.3 закреплён PostgreSQL `CHECK` для календарной границы INV-11. Область уникальности ключа возврата, сравнение параметров, атомарное хранение исходного результата и срок хранения определены в [ADR-0015](adr/0015-return-idempotency.md). Outbox отнесён к BL-17.
