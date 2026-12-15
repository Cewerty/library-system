# HANDOFF — Architecture & Security Grilling (библиотечная система)

Файл-передача состояния. Создан 15 декабря 2026 для продолжения работы в другой сессии/другом ИИ.
Не является источником истины по продукту: источники истины — `docs/PRD.md`, `docs/DOMAIN.md`,
`docs/ARCHITECTURE.md`, `docs/SPEC.md`, `docs/ROADMAP.md`, `docs/adr/`, `AGENTS.md`.
Этот файл описывает **состояние процесса согласования**, а не новые требования.

Состояние Git и следующий запуск после Agentic Engineering Grilling описаны в [ROADMAP](docs/ROADMAP.md#4-запуск-изоляция-и-остановка). Раздел 5 ниже сохраняет историческое состояние до создания Git-репозитория.

---

## 1. Цель и границы

Провести финальный Architecture & Security Grilling проекта (Django 6 / PostgreSQL / модульный монолит)
и по итогам согласований актуализировать документы. По завершении — итоговый отчёт: принятые решения,
trade-offs, NFR, изменённые документы, матрица рисков, блокеры, готовность к реализации.

Жёсткие ограничения процесса:

- **Один вопрос за раз**, ждать согласования перед следующим.
- Формат каждого вопроса: техническая проблема → требования/документы → рекомендация → альтернативы и
  trade-offs → влияние (security / integrity / ops / сложность) → проверки.
- Классификация: **Blocking / Non-blocking / Deferred**. Сначала противоречия по контрактам, моделям,
  миграциям, безопасности, интеграции срезов.
- Не начинать реализацию приложения, не расширять scope MVP, не решать продуктовые вопросы за стейкхолдера.
- Не выдавать предложения за утверждённые решения; продуктовые OPEN-вопросы не закрывать самостоятельно.
- Стек и NFR-baseline не пересматривать без технического обоснования.
- Сохранять существующие ID и трассировку; отдельный ADR — только при значимом trade-off.

---

## 2. Что уже согласовано и зафиксировано в документах

### Q1 — Границы модулей и направление зависимости

`circulation → catalog` однонаправлена; `catalog` не импортирует `circulation`. Локальные правила и FSM
`BookCopy` остаются в `catalog`; сквозные guarded-операции (выдача/возврат, guarded-архивирование
Book/BookCopy, guarded-переходы) оркестрирует application service `circulation` в одной транзакции.
`web` — composition-слой без предметных правил.

Затронуто: `AGENTS.md`, `docs/ARCHITECTURE.md`, `docs/DOMAIN.md`, `docs/ROADMAP.md`.

### Q2 — Архитектурный стиль

**Pragmatic DDD в одном bounded context.** Четыре Django Apps: `accounts`, `catalog`, `circulation`,
`audit` + `web` (composition, без моделей и миграций). `accounts` не импортирует предметные модули;
`audit` не импортирует их application services; data-связь `AuditEvent.actor → AUTH_USER_MODEL` допустима.
Django Apps не считаются отдельными bounded contexts; Aggregate/Repository/Domain Event не вводятся ради
терминологии.

Затронуто: `AGENTS.md`, `README.md`, `docs/ARCHITECTURE.md`, `docs/DOMAIN.md`, `docs/ROADMAP.md`,
ADR-0001, ADR-0002.

### Q3 — Модель исполнения

MVP — синхронный **WSGI + Gunicorn sync workers**. Views, middleware, services, ORM, аудит, AuthN, Argon2id
синхронны. ASGI/async views/async-only контракты и `DJANGO_ALLOW_ASYNC_UNSAFE` в MVP запрещены.
Async-capable = только возможность будущего перехода через отдельный ADR после измерений.
Нет generic retry мутаций, нет `on_commit`/fire-and-forget для критических эффектов.
Горизонтальное масштабирование stateless-реплик за LB — будущий путь, не текущая топология.

ADR-0004 переведён в **Accepted**. Закрыт A-OPEN-01.

### Q4 — Rate limiting

**Valkey** (один container в Compose) только для security rate limiting:

- синхронный `redis-py`, короткая параметризованная atomic Lua (check + increment + TTL);
- adapter в `accounts`; generic `cache.incr()` без доказанной атомарности запрещён;
- считаются **все login/registration POST attempts** до Argon2id/создания User, включая неуспешную регистрацию;
- превышение → 429; недоступность/timeout → **fail-closed 503** без credentials/мутаций/токенов;
- LocMemCache fallback и повтор побочного service после неизвестной ошибки запрещены;
- Valkey — не брокер, не session store, не аудит, не refresh-revocation, не предметные данные;
- Compose: internal network без published port, bounded pool/timeouts/maxmemory, `noeviction`,
  AOF `everysec` + volume, health/restart/resource limits; off-site backup counters не требуется.

Создан **ADR-0010** (Accepted). Затронуто: `AGENTS.md`, `README.md`, `docs/DOMAIN.md`, `docs/SPEC.md`
(AC-AUTH-01/02), `docs/ROADMAP.md` (FND-01/FND-03/FEAT-01/OPS-01/QA-01/HARD-01), ADR-0006.

Зафиксированные остаточные риски: потеря ~1 секунды AOF при аварии; сброс счётчиков при полной потере
volume/VPS; всплеск на границе fixed window; fail-closed снижает Resilience login/registration
(анонимный каталог и действующий access token продолжают работать).

### Q5 — Разделение JWT и Django Admin

**Единая внутренняя идентичность и RBAC, но два изолированных browser-auth контура:**

- обычные protected routes — **только JWT access cookie**; refresh/logout только в JWT lifecycle;
- `/admin/` — **только штатная database-backed staff session** (`django_session` в PostgreSQL, не Valkey);
- cookie `__Secure-library_admin_session` (имя по Q6.9): `Path=/admin/`, HttpOnly, Secure, SameSite=Lax, host-only,
  8 часов rolling; expired sessions удаляются `clearsessions` системным планировщиком;
- JWT не заменяет staff identity в Admin; session не аутентифицирует обычные routes;
- `/admin/login/` использует тот же Identity Port, Argon2id и **тот же Valkey limiter**; при outage новый
  login получает 503, существующая валидная session продолжает работать;
- активный `is_active`, `is_staff` и актуальные permissions проверяются на каждом запросе; permission cache
  ограничен одним request/user object;
- recovery новым паролем инвалидирует admin sessions через password/session auth hash и отзывает refresh;
- logout контуров независим и явно документируется (нет иллюзии «глобального logout»);
- все Admin mutations — CSRF; критические actions вызывают общие application services; Django `LogEntry`
  не заменяет Domain AuditEvent;
- AuditEvent add/change/delete и catalog hard delete/`delete_selected` запрещены **для всех ролей,
  включая superuser**.

Затронуто: `AGENTS.md`, `docs/ARCHITECTURE.md` (security design, NFR-SEC-02/04, A-OPEN-02),
`docs/DOMAIN.md`, `docs/SPEC.md` (AC-AUTH-03/04/06, AC-ADMIN-01, QA-NFR-02), `docs/ROADMAP.md`
(FEAT-01/04, QA-01, OPS-01), ADR-0002 (пункт 7).

**Терминологическая оговорка, зафиксированная при согласовании:** staff session не проталкивается через
JWT Token Service; для предметных модулей оба механизма заканчиваются внутренним `request.user`.
JWT, session, cookies и Django middleware остаются infrastructure-границей `accounts`/`web`.

---

### Q6.1 — PyJWT и модель refresh-сессии

Согласовано 15.12.2026 в [ADR-0011](docs/adr/0011-jwt-refresh-sessions.md) (Accepted).
Token Service в `accounts` использует PyJWT. На каждый JWT-вход создаётся одна refresh-сессия в
PostgreSQL с привязкой к User, текущим поколением и состоянием отзыва. Атомарная ротация позволяет
выдать новые токены только одному из двух параллельных запросов с тем же refresh. Старое поколение
отклоняется, поддельный refresh не меняет сессию. Эти проверки зафиксированы в AC-AUTH-03.

### Q6.2 — Сроки жизни токенов и refresh-сессии

Согласовано 15.12.2026 в [ADR-0011](docs/adr/0011-jwt-refresh-sessions.md).
Access действует до 5 минут с выпуска, refresh — до 30 минут с входа или последней успешной
ротации. Срок обоих токенов ограничен 8 часами от входа. По достижении этого предела требуется
новый вход. Проверки с управляемым временем добавлены в AC-AUTH-03.

### Q6.3 — Отзыв при повторном использовании refresh

Согласовано 15.12.2026 в [ADR-0011](docs/adr/0011-jwt-refresh-sessions.md) и AC-AUTH-03.
Повтор подлинного неистёкшего refresh предыдущего поколения немедленно отзывает его сессию
без льготного окна. Отзыв фиксируется в PostgreSQL до ответа. Поддельный и истёкший refresh
не меняют состояние. Другие входы того же пользователя сохраняют возможность обновления.

### Q6.4 — Профиль JWT

Согласовано 15.12.2026 в [ADR-0011](docs/adr/0011-jwt-refresh-sessions.md) и AC-AUTH-03.
Из [DiceAPI ADR-0004](https://github.com/Cewerty/DiceAPI/blob/5ad6fa21899d43f42155a7206ca4418940685eb2/docs/adr/0004-auth-authlib-refresh-anonymous.md#L11-L19) адаптированы фиксированный HS256 и раздельная проверка типов.
PyJWT использует отдельный случайный ключ не менее 256 бит и проверяет тип, `iss`, `aud`, `sub`
и `exp`. Первоначальное правило об остаточной действительности access после отзыва заменено решением Q6.7.

### Q6.5 — Cookies и Django CSRF

Согласовано в [ADR-0011](docs/adr/0011-jwt-refresh-sessions.md) и AC-AUTH-03/04.
JWT cookies host-only с `HttpOnly`, `Secure`, `SameSite=Lax` и сроком до `exp`.
`__Host-library_access` имеет путь `/`, `__Secure-library_refresh` — `/auth/session/` (имена по Q6.9). POST refresh и logout
располагаются под этим префиксом. Logout принимает действующий refresh при истёкшем access.
Формы используют Django CSRF-токен, HTMX — `X-CSRFToken` из HTML. JWT login ротирует CSRF-секрет.
Login и registration расходуют попытку по ADR-0010 и при невалидном CSRF.

### Q6.6 — Очное восстановление доступа

Согласовано 15.12.2026 в [ADR-0012](docs/adr/0012-assisted-account-recovery.md) и AC-AUTH-06.
Сотрудник передаёт одноразовый код на 15 минут лично. PostgreSQL хранит хеш, перевыпуск
аннулирует предыдущий код. Один PostgreSQL commit погашает код, меняет пароль, отзывает
все refresh-сессии пользователя, повышает `auth_version` и записывает AuditEvent.
Старый access отклоняется по версии, Admin sessions — штатно по session auth hash.

### Q6.7 — Немедленный отзыв access завершённой JWT-сессии

Согласовано в [ADR-0011](docs/adr/0011-jwt-refresh-sessions.md) и AC-AUTH-03 после сверки с ASVS 7.4.1.
Access JWT содержит `sid`. На каждом защищённом запросе сервер сверяет действующую сессию
и её владельца в PostgreSQL вместе с User. После logout или защитного отзыва при повторе
даже неистёкший access отклоняется со следующего запроса. Другие входы пользователя продолжают работать.

### Q6.8 — Отзыв всех сессий при деактивации

Согласовано в [ADR-0013](docs/adr/0013-session-revocation-on-deactivation.md) и AC-AUTH-07.
Одна транзакция делает User неактивным, повышает `auth_version`, отзывает все его refresh-сессии
и записывает AuditEvent. Staff session хранит версию при входе и проверяет её вместе со штатным
session auth hash на каждом запросе. Возврат `is_active` не восстанавливает прежние сессии.

### Q6.9 — Префиксы защищённых cookies

Согласовано в ADR-0011 и ADR-0002 по ASVS 3.3.1. `__Host-library_access` и `__Host-library_csrf`
используют `Path=/`. `__Secure-library_refresh` и `__Secure-library_admin_session` используют
`Path=/auth/session/` и `Path=/admin/` соответственно. Все четыре cookies выставляются по HTTPS
с `Secure` и без `Domain`. AC-AUTH-03/04 и AC-ADMIN-01 фиксируют браузерный контракт.

### Q6.10 — Единая парольная политика

Согласовано в [ADR-0014](docs/adr/0014-password-policy.md) и QA-NFR-02. Регистрация, recovery и
установка пароля staff применяют одинаковые валидаторы. Допустимая длина 15–128 символов,
включая пробелы и Unicode. При входе пароль проверяется как введён. Django
`CommonPasswordValidator` использует версионированный локальный список минимум из
3000 распространённых паролей допустимой длины.

### Q6.11 — Production-лимиты входа и регистрации

Согласовано в [ADR-0010](docs/adr/0010-valkey-security-rate-limiting.md) и AC-AUTH-02.
Login ограничен 5 попытками за 15 минут на пару IP + нормализованный username, 20 за 15 минут
на IP и 15 за 15 минут на username независимо от IP. Все три лимита общие для обычного входа
и `/admin/login/`. Регистрация ограничена 3 попытками за час на IP. Конфигурация порогов
и окон сохраняется. Критерии приёмки включают смешанный трафик через оба маршрута и разные IP.

### Q6.12 — Доверенный Caddy и Retry-After

Согласовано в ADR-0006, ADR-0010 и AC-AUTH-02. Caddy — единственный публичный вход.
Gunicorn доступен только Caddy по выделенной внутренней сети, без опубликованного порта.
Caddy заменяет клиентские `X-Forwarded-For` и `X-Forwarded-Proto` данными соединения.
Django использует ровно один IP из заголовка от доверенного Caddy, иначе production
login и registration отвечают 503 до проверки credentials. Для 429 Lua возвращает
TTL исчерпанных квот в атомарной операции, `Retry-After` содержит наибольший TTL
в секундах с округлением вверх. Периметр проверяется в QA-NFR-04. A-OPEN-02 закрыт.

### Q7 — AuthN-порты и внутренний User

Согласовано в [ADR-0002](docs/adr/0002-authn-ports-and-adapters.md). Identity Port синхронно
проверяет username и пароль и возвращает активного внутреннего User либо единый отказ.
Token Service Port выпускает пару JWT, разрешает access во внутреннего пользователя,
ротирует refresh и отзывает JWT-сессию. Cookies и HTTP-ответы обрабатывает Django.
FND-03 задаёт `AUTH_USER_MODEL=accounts.User` до первой миграции и создаёт User на `AbstractUser`
с полями INV-09 и `auth_version`. Контракт проверяется на локальном и fake adapters,
первая миграция и регистронезависимая уникальность — на PostgreSQL. A-OPEN-03 закрыт для MVP.
Интеграция колледжа и связывание аккаунтов отложены до спецификации и доступа.

### Q8.1 — Транзакция и порядок блокировок в circulation

Согласовано в [ADR-0007](docs/adr/0007-postgresql-integrity-and-concurrency.md).
Сервисы берут нужные строки в порядке `User` читателя → `Book` → `BookCopy` → существующий
`Loan`. Деактивация берёт ту же строку User, guarded-архивирование и guarded-переходы соблюдают
тот же порядок для каталога. После захвата блокировок сервис заново проверяет инварианты
и в той же транзакции сохраняет предметный эффект и AuditEvent. QA-NFR-01 включает
конкурентную выдачу, архивирование, деактивацию и возврат последнего просроченного займа.

### Q8.2 — Idempotency key возврата

Согласовано в [ADR-0015](docs/adr/0015-return-idempotency.md). POST-форма передаёт UUID ключа.
PostgreSQL защищает уникальность `(actor_id, key)`. Параметры сравниваются по `loan_id` и выбранному
состоянию экземпляра. Успешный результат сохраняется в одной транзакции с возвратом и AuditEvent.
Повтор с тем же ключом и параметрами получает исходный результат после проверки прав, в том числе
после компенсации. Изменённые параметры дают конфликт. Во внутреннем MVP результат хранится
вместе с историей займа без отдельного TTL. A-OPEN-06 закрыт.

### Q8.3 — PostgreSQL `CHECK` для INV-11

Согласованы прикладная проверка `due_date` и независимый `CHECK` с явным приведением `issued_at`
к дате в IANA-зоне клуба. FND-03 фиксирует подтверждённое имя зоны в миграции и использует то же
значение в сервисе. AC-CIRC-08 и QA-NFR-01 покрывают границу локальной полуночи и прямую запись
при разных `TimeZone` подключений. [ADR-0007](docs/adr/0007-postgresql-integrity-and-concurrency.md)

### Q9 — Контракт записи и чтения аудита

Согласовано в [ADR-0009](docs/adr/0009-audit-recorder-contract.md) и AC-AUDIT-01/03.
Recorder проверяет допустимые поля JSONB по действию в транзакции предметной операции.
В профиле аудит хранит имена изменённых полей, в ролях и статусах — безопасные before/after,
в займах — внутренние идентификаторы, даты и предусмотренные предметной операцией причины.
Список, запись по ID и Django Admin используют общий read scope. История читателя строится
из его Loan. Идея отдельного механизма Domain Events отложена до появления второго потребителя
с конкретным сценарием. Согласованный аудит вызывает recorder синхронно в той же транзакции.
FastStream сохранён как возможный вариант для будущей доставки через брокер по отдельному ADR,
если появится реальный сценарий из BL-17.

### Q10 — Граница локальной и публичной приёмки

Согласовано по A-OPEN-04 в ADR-0006, ROADMAP и QA-NFR-03/04. Локальная приёмка проверяет
`/healthz`, `/readyz` с PostgreSQL и коротким таймаутом, деградацию login/registration при
отказе Valkey, рестарт, сохранность данных и структурированные логи. Перед публичным запуском
OPS-01 подтверждает VPS, DNS/TLS, оператора и ресурсные лимиты, защищённый off-site backup
PostgreSQL и изолированное восстановление с RPO ≤ 24 ч и RTO ≤ 2 ч. Измерение SLO остаётся
в HARD-02. Конкретная инфраструктура остаётся открытой до подготовки публичного запуска.

### Q11 — Версии и воспроизводимая сборка

Согласовано в [ADR-0016](docs/adr/0016-runtime-and-dependency-baseline.md). Python 3.14, Django 6.1,
psycopg 3, PyJWT 2.15, python-statemachine 3.2 синхронно, PostgreSQL 18, Valkey 9.2 с redis-py 8.2
и RESP2, Node 24 LTS, Vite 8, Tailwind 4, TypeScript 7, HTMX 2, Stimulus 3.
FND-01 выбирает patch-версии, коммитит `uv.lock` и `package-lock.json`, закрепляет образы тегом
и digest и проверяет чистую установку, миграции, FSM, Valkey, typecheck и сборку.
A-OPEN-05 закрыт для архитектурного baseline.

## 3. Открытый фронт

### Q6 — JWT и rate limits

Статус: **Q6.1–Q6.12 согласованы, A-OPEN-02 закрыт.** Проверка библиотек выполнена 15.12.2026.

Проверенные факты (PyPI/GitHub API, 15.12.2026):

| Пакет | Актуальная версия | Python | Django 6.0 | Зависимости |
|---|---|---|---|---|
| `PyJWT` | 2.15.1 (28.09.2026) | >=3.9, classifiers 3.10–3.15 | framework-agnostic, не привязан | только `cryptography` (extra `crypto`) |
| `djangorestframework-simplejwt` | 5.5.1 (21.07.2025) | >=3.9, classifiers до 3.13 | classifiers до Django 5.2; поддержка Django 6.0 есть только в `main` + CHANGELOG 6.0.0, релиз не опубликован | `django>=4.2`, **`djangorestframework>=3.14`**, `pyjwt>=1.7.1` |
| `djangorestframework` | 3.18.3 | — | `django>=5.2`, официальная поддержка 6.0 с 3.17.0 | — |

DiceAPI использует Bearer/JSON, хранит одну запись на refresh JWT и отзывает все refresh
пользователя при повторе. Библиотека использует cookies, хранит refresh-сессию на один вход
и отзывает затронутую сессию.

### Сверка AuthN с OWASP ASVS 5.0.0 от 15.12.2026

Сверены архитектурный контракт и критерии приёмки для JWT, cookies, входа, сессий и recovery.
Фиксированный HS256, предварительно сконфигурированный ключ, проверки типов и срока JWT
соответствуют выбранным мерам V9. Очный recovery с криптографически случайным одноразовым кодом,
ограниченным сроком и отзывом credentials следует подходу OWASP Forgot Password Cheat Sheet.
Это сверка документов. Соответствие реализации потребует проверок в FEAT-01, FEAT-04 и QA-01.
[ASVS V9](https://github.com/OWASP/ASVS/blob/v5.0.0/5.0/en/0x18-V9-Self-contained-Tokens.md) ·
[OWASP Forgot Password](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html)

Отзыв access после logout либо защитного отзыва refresh-сессии согласован в Q6.7 по ASVS 7.4.1.
Полный отзыв сессий при деактивации согласован в Q6.8 по ASVS 7.4.2.
Префиксы защищённых cookies согласованы в Q6.9 по ASVS 3.3.1.
Парольная политика для всех путей установки согласована в Q6.10 по ASVS V6.2.
Порог login на username независимо от IP и остальные production-лимиты согласованы в Q6.11.
[OWASP Login Throttling](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html#login-throttling)

Открытые находки уровня L2 для последующей оценки:

- **Контур Admin, L2.** Есть 8 часов rolling, абсолютный предел с момента входа не определён.
  MFA не входит в согласованный контракт входа. Уровень ASVS L2 не объявлен целью MVP.
  [ASVS V7.3](https://github.com/OWASP/ASVS/blob/v5.0.0/5.0/en/0x16-V7-Session-Management.md#v73-session-timeout) ·
  [ASVS V6.3](https://github.com/OWASP/ASVS/blob/v5.0.0/5.0/en/0x15-V6-Authentication.md#v63-general-authentication-security)

### Кэширование

- **Q13 · Deferred · Прикладной кэш.** Согласовано оставить прикладной кэш вне MVP и вернуться к нему в HARD-03, если замеры HARD-01 покажут конкретное узкое место. Valkey обслуживает security rate limiting. Caddy обслуживает собранную статику. Правило `Vary: HX-Request` применяется к кэшируемому HTML, если HTMX меняет ответ. [ADR-0010](docs/adr/0010-valkey-security-rate-limiting.md) · [ADR-0003](docs/adr/0003-server-driven-ui.md) · [ROADMAP](docs/ROADMAP.md)
- Публичный релиз проходит OPS-01 и согласованные release gates.

### Q12 — Django-экосистема и строгий quality gate · согласовано

Утверждены `django-htmx` для работы с HTMX-запросами в FND-04,
`django-filter` для фильтрации уже авторизованных выборок, Pyright strict + `django-stubs` как один
Python typecheck в FND-01. Стабы работают с Pyright, плагин вывода части ORM-типов выполняется
только mypy. Модели и публичные границы приложения аннотируются явно.
[django-htmx](https://django-htmx.readthedocs.io/en/latest/middleware.html) ·
[django-filter](https://django-filter.readthedocs.io/en/stable/guide/usage.html) ·
[django-stubs](https://github.com/typeddjango/django-stubs)

**Утверждено владельцем для быстрого UI-прототипа.** FND-04 использует `django-crispy-forms`
с `crispy-tailwind` для пользовательских форм и daisyUI 5 поверх Tailwind 4 для общих
CSS-компонентов. FEAT-04 использует Unfold как тему Django Admin. Изолированная проверка
на Django 6.1.4 с crispy-forms 2.7 и crispy-tailwind 1.0.3 отрисовала label, серверную
ошибку и CSRF. Проверка Unfold 0.112.0 отрисовала Admin login с CSRF и ресурсами темы.
Изолированная сборка Vite 8.4.3, Tailwind 4.3.5 и daisyUI 5.8.3 включила CSS для класса
daisyUI и класса crispy-tailwind при явном подключении источников пакета.
Полный UI и сценарии авторизации проверяются по AC-UI-01 и AC-ADMIN-01 при реализации.
[ADR-0003](docs/adr/0003-server-driven-ui.md) ·
[crispy-tailwind](https://django-crispy-forms.github.io/crispy-tailwind/getting_started.html) ·
[Unfold](https://unfoldadmin.com/docs/installation/quickstart/)

`django-tables2` остаётся кандидатом при потребности в переиспользуемых таблицах.
Импорт и экспорт относятся к BL-12 и зависят от наличия исходных данных.
`django-simple-history` ведёт историю снимков через signals. Аудит MVP покрывает
AuditRecorder, история читателя строится из Loan.
[django-simple-history](https://django-simple-history.readthedocs.io/en/latest/common_issues.html#bulk-creating-and-queryset-updating)

Сверены шаблоны проверок четырёх репозиториев:

- DiceAPI: общие команды `just` и разделение быстрой проверки и интеграционных тестов.
  [justfile](https://github.com/Cewerty/DiceAPI/blob/5ad6fa21899d43f42155a7206ca4418940685eb2/justfile#L11-L24)
- University-match: проверка lockfile, отдельные тесты, `pip-audit` и redacted Gitleaks.
  [justfile](https://github.com/Cewerty/University-match/blob/cbadc09f7a1537181875dc778ac8670fa372174f/justfile#L18-L26) ·
  [Dependency workflow](https://github.com/Cewerty/University-match/blob/cbadc09f7a1537181875dc778ac8670fa372174f/.github/workflows/dependencies.yml)
- Sreda Media: Django checks и проверка миграций, Pyright со стабами, PostgreSQL, отдельный
  deploy check. [CMS justfile](https://github.com/Sreda-Media/sreda-media/blob/a98d01427685630e4afbd50b393061328757a136/apps/cms-api/justfile#L17-L42) ·
  [CMS workflow](https://github.com/Sreda-Media/sreda-media/blob/a98d01427685630e4afbd50b393061328757a136/.github/workflows/cms-api.yml)
- Digital-hire-reports: один npm-скрипт для проверки frontend и отдельная сборка. Проверки CI
  для библиотеки запускаются без автоматических правок исходников.
  [package.json](https://github.com/Cewerty/Digital-hire-reports/blob/ab3a3ca9d74f896405f0181d2c412c7e37b095c7/package.json#L7-L16)

ADR-0017 закрепляет общие рецепты `just` для локального запуска и CI, проверку миграций на
чистом PostgreSQL, pytest с PostgreSQL и Valkey, TypeScript/Vite, Gitleaks с закрытием секретов в
выводе, `pip-audit`, `npm audit`, actionlint и zizmor. Для интегрированного MVP обязательны
Playwright Chromium, совокупное покрытие Python с учётом ветвлений ≥ 80% и отдельные сценарии
SPEC. Начальные команды и их результаты подтверждаются в FND-01, полный gate — в QA-01.
[ADR-0017](docs/adr/0017-foundation-quality-gate.md)

---

## 4. Реестр открытых решений

| ID | Содержание | Статус |
|---|---|---|
| A-OPEN-01 | Топология исполнения (WSGI vs ASGI) | **Закрыт** (ADR-0004) |
| A-OPEN-02 | JWT, сессии, recovery, rate limiting, trusted proxy и Retry-After | **Закрыт.** Q6.1–Q6.12, ADR-0002, ADR-0006 и ADR-0010–0014. Остаточные находки OWASP L2 перечислены в разделе 3. |
| A-OPEN-03 | Контракт ports, fake adapter, модель User, linking | **Закрыт для MVP.** Q7 и ADR-0002. Внешний провайдер и linking отложены до получения спецификации и доступа. |
| A-OPEN-04 | VPS/DNS/TLS, off-site backup PostgreSQL, наблюдение, оператор, бюджет, лимиты workers/Valkey | Граница приёмки согласована по Q10. Production-данные отложены до OPS-01 и остаются условием публичного запуска. |
| A-OPEN-05 | Версии зависимостей и lockfiles | **Закрыт по Q11.** ADR-0016 задаёт baseline, patch-версии, lockfiles, digests и успешные проверки — результат FND-01. |
| A-OPEN-06 | Порядок блокировок, транзакционные границы и idempotency key возврата | **Закрыт.** Q8.1/ADR-0007 и Q8.2/ADR-0015. |

Release blockers публичного запуска (внутренний MVP ими не блокируется): BL-18 (политика хранения/PII),
оператор и инфраструктура (DEC-06/DEC-07), security blockers из `docs/ARCHITECTURE.md`.
Продуктовые DEC-01..07 зафиксированы и не пересматриваются.

---

## 5. Состояние репозитория

- Репозиторий **не под git**: все правки — прямые изменения файлов на диске, ничего не закоммичено.
- Рабочая директория: `E:\library-system`.
- Изменялись только документы (`AGENTS.md`, `README.md`, `docs/**`, ADR). Кода приложения нет.
- ADR-0004 → Accepted; ADR-0010 создан и зарегистрирован в `docs/adr/README.md`;
  ADR-0006 дополнен ссылкой и уточнением про Valkey; ADR-0002 дополнен пунктом 7 про Admin contour.
- ADR-0011 создан и зарегистрирован как Accepted по Q6.1. Обновлены ADR-0002, ARCHITECTURE и AC-AUTH-03.
- Решение Q6.2 о TTL внесено в ADR-0011, ADR-0002, ARCHITECTURE и AC-AUTH-03.
- Решение Q6.3 об отзыве при повторе внесено в ADR-0011, ADR-0002, ARCHITECTURE и AC-AUTH-03.
- Решение Q6.4 о профиле JWT и access после JWT logout/повтора внесено в ADR-0011, ARCHITECTURE и SPEC.
- Решение Q6.5 о cookies и CSRF внесено в ADR-0011, ADR-0002, ARCHITECTURE и AC-AUTH-03/04.
- Решение Q6.6 об очном recovery внесено в ADR-0012 (Accepted), ADR-0011, ARCHITECTURE и AC-AUTH-03/06.
- Решение Q6.7 о немедленном отзыве access внесено в ADR-0011, ARCHITECTURE и AC-AUTH-03.
- Решение Q6.8 об отзыве сессий при деактивации внесено в ADR-0013 (Accepted), ADR-0002, DOMAIN, ARCHITECTURE и AC-AUTH-07.
- Решение Q6.9 о префиксах cookies внесено в ADR-0011, ADR-0002, AGENTS, ARCHITECTURE и AC-AUTH-03/04, AC-ADMIN-01.
- Решение Q6.10 о паролях внесено в ADR-0014 (Accepted), ADR-0002, ADR-0012, ARCHITECTURE и SPEC.
- Решение Q6.11 о production-порогах и общих счётчиках внесено в ADR-0010, ARCHITECTURE и AC-AUTH-02.
- Решение Q6.12 о Caddy и Retry-After внесено в ADR-0006, ADR-0010, ARCHITECTURE, ROADMAP, AC-AUTH-02 и QA-NFR-04.
- Решение Q7 о портах и User внесено в ADR-0002, ARCHITECTURE, ROADMAP, AC-AUTH-05 и QA-NFR-02.
- Решение Q8.1 о транзакции и блокировках внесено в ADR-0007, DOMAIN, ARCHITECTURE и QA-NFR-01.
- Решение Q8.2 об идемпотентности возврата внесено в ADR-0015 (Accepted), ADR-0007, DOMAIN, ARCHITECTURE, AC-CIRC-13 и ROADMAP.
- Решение Q8.3 о PostgreSQL `CHECK` для INV-11 внесено в ADR-0007, DOMAIN, ARCHITECTURE, AC-CIRC-08, QA-NFR-01 и ROADMAP.
- Решение Q9 о payload и read queries аудита внесено в ADR-0009, ARCHITECTURE и AC-AUDIT-01/03.
- Решение Q10 о локальной и публичной приёмке внесено в ADR-0006, ARCHITECTURE, ROADMAP и QA-NFR-03.
- Решение Q11 о версиях и фиксации сборки внесено в ADR-0016 (Accepted), ADR-0008/0010/0011, ARCHITECTURE, ROADMAP и README.
- В Q12 утверждены crispy-forms, crispy-tailwind, daisyUI и Unfold. Обновлены ADR-0003/0016, ARCHITECTURE, ROADMAP, SPEC и README.
- Закрытие Q12 внесено в ADR-0003, новый ADR-0017 и его реестр, ARCHITECTURE, SPEC и ROADMAP. Блокирующие решения закрыты. [Отчёт ARCH-01](docs/ARCH-01-REPORT.md)

---

## 6. Готовый промпт для продолжения в другом ИИ

```text
Продолжаем Architecture & Security Grilling проекта в E:\library-system
(Django 6 / PostgreSQL / модульный монолит, Pragmatic DDD в одном bounded context).

Источники истины: AGENTS.md, docs/PRD.md, docs/DOMAIN.md, docs/ARCHITECTURE.md,
docs/SPEC.md, docs/ROADMAP.md, docs/adr/*.md. Файл HANDOFF-GRILLING.md содержит
состояние процесса: какие вопросы уже согласованы и что осталось.

Протокол: строго один вопрос за раз; формат — проблема, требования/документы,
рекомендация, альтернативы и trade-offs, влияние (security/integrity/ops/сложность),
проверки; ждать согласования перед следующим вопросом. Классифицировать вопросы
Blocking / Non-blocking / Deferred. Не начинать реализацию, не расширять scope MVP,
не решать продуктовые вопросы за стейкхолдера, не выдавать предложения за
утверждённые решения, сохранять ID и трассировку.

Уже согласовано: Q1 (границы модулей, circulation → catalog), Q2 (Pragmatic DDD,
4 Django Apps + web), Q3 (синхронный WSGI + Gunicorn, ADR-0004 Accepted),
Q4 (Valkey security rate limiting, ADR-0010 Accepted), Q5 (JWT для приложения +
изолированная database-backed staff session только для /admin/).

Q6.1–Q6.12 согласованы, A-OPEN-02 закрыт (см. ADR-0006 и ADR-0010–0014). PyJWT с HS256 и раздельной проверкой типов,
refresh-сессии в PostgreSQL с атомарной ротацией поколения, TTL access до 5 минут и refresh
до 30 минут, абсолютный срок 8 часов с входа. Повтор отзывает затронутую refresh-сессию без
льготного окна. На защищённом запросе access требует действующую сессию, поэтому logout и отзыв
при повторе сразу блокируют дальнейшее использование. Браузерный контракт — __Host-library_access
с путём /, __Secure-library_refresh с путём /auth/session/, __Secure-library_admin_session
с путём /admin/ и Django CSRF cookie __Host-library_csrf с путём /.
Очное recovery использует одноразовый код на 15 минут, атомарно отзывает refresh и повышает
auth_version. Деактивация также повышает auth_version и отзывает все JWT и staff sessions.
Парольная политика устанавливает 15–128 символов и локальный список распространённых значений.
Production-пороги установлены в ADR-0010. Login и Admin делят счётчики, включая общий счётчик
на username независимо от IP. Caddy единственный публичный вход. Ответ 429 содержит Retry-After
по максимальному TTL исчерпанной квоты. Q7 согласован в ADR-0002, A-OPEN-03 закрыт для MVP.
Интеграция с колледжем отложена до спецификации и доступа. Q8.1 согласован в ADR-0007.
Порядок блокировок — User читателя → Book → BookCopy → существующий Loan. Q8.2 согласован
в ADR-0015, A-OPEN-06 закрыт. Q9 согласован в ADR-0009, аудит пишется синхронно с проверяемым
payload и единым серверным read scope. По Q10 граница локальной приёмки A-OPEN-04 определена,
подтверждение фактической инфраструктуры остаётся в OPS-01 до публичного запуска.
Q11 согласован в ADR-0016, A-OPEN-05 закрыт. Q12 согласован в ADR-0003 и ADR-0017.
Q8.3 закрыт в ADR-0007, DOMAIN и AC-CIRC-08. ARCH-01 завершён, следующий пакет реализации — FND-01.
По Q13 прикладной кэш оставлен вне MVP до подтверждения узкого места замерами HARD-01.
Valkey обслуживает security rate limiting.
Статус и матрица рисков — в docs/ARCH-01-REPORT.md.
Остаточные находки сверки с OWASP оставлены для отдельной оценки.

Пиши по-русски, кратко и по делу, без воды.
```

---

## 7. Как выгрузить эту сессию из OpenCode

### Вариант A — штатный экспорт сессии (проверено 15.12.2026)

OpenCode отдаёт полный транскрипт через API-эндпоинт `experimental.session.export`.
В PowerShell (важно: `opencode.cmd`, а не `opencode` — иначе сработает ExecutionPolicy):

```powershell
$out = "$env:USERPROFILE\Desktop\grilling-session.json"
New-Item -ItemType Directory -Force -Path (Split-Path $out) | Out-Null
& "$env:APPDATA\npm\opencode.cmd" api get "/api/experimental/session/$env:OPENCODE_SESSION_ID/export" |
  Out-File -FilePath $out -Encoding utf8
```

Проверка результата: файл должен начинаться с `{"data":...}`; в этой сессии получилось ~2,7 МБ.

Полезные варианты того же эндпоинта:

- `.../export?sanitize=true` — вырезает тексты сообщений, заголовки, пути и метаданные
  (для передачи наружу без содержимого; для продолжения работы **не подходит**).
- Список сессий и их ID: `opencode api get /api/session`.

### Вариант B — санитизированный экспорт

Если сессию нужно отдать в сторонний сервис, сначала прогоните `sanitize=true`, затем уберите вручную
всё, что не относится к делу. Помните, что полный экспорт содержит внутренние рассуждения,
фрагменты файлов и пути.

### Вариант C — вместо экспорта отдать этот файл

`HANDOFF-GRILLING.md` + сами документы (`AGENTS.md`, `docs/**`) дают новому ИИ 95% нужного контекста
без мегабайтов переписки. Для большинства моделей это работает лучше, чем сырой JSON.
Если нужен именно транскрипт — приложите `grilling-session.json` вместе с этим файлом.
