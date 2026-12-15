# ADR 0002: Selective Ports and Adapters для аутентификации

## Дата: 14-12-2026

## Статус: Accepted

## Контекст

MVP должен работать с локальной регистрацией, но в будущем возможен AuthN колледжа/клуба. Доступ к внешнему провайдеру, его протокол и правила связывания аккаунтов не подтверждены. При этом внутренние пользователи, RBAC и предметная логика не должны зависеть от внешней системы.

Локальная регистрация, JWT и ограниченное применение Ports and Adapters согласованы с владельцем проекта. Сам внешний AuthN и account linking в MVP не входят.

## Решение

Принято решение использовать **два узких порта: Identity/Authentication Port и Token Service Port**, потому что они отделяют установление личности от выпуска, проверки, ротации и отзыва токенов, не оборачивая при этом каждый ORM-вызов.

### Детали реализации

1. Локальный адаптер использует Django credentials и штатный Argon2id password hasher. Установка пароля подчиняется общей [парольной политике ADR-0014](0014-password-policy.md).
2. JWT-адаптер использует PyJWT. Состояние refresh-сессий хранится в PostgreSQL, сроки жизни токенов и браузерный контракт cookies/CSRF определены в [ADR-0011](0011-jwt-refresh-sessions.md).
3. Внутренний `User` и серверный RBAC остаются источником актуальных `is_active` и полномочий; JWT claims не заменяют авторизацию.
4. Для NFR-MOD-01 контракт Identity Port проверяется с локальным и fake adapters. Обоим потребителям AuthN доступен активный внутренний User при успехе и единый отказ при неуспехе.
5. Не создавать фиктивный OIDC adapter, таблицу account linking или внешний Identity Adapter до согласованного провайдера и протокола.
6. Уточнено 15-12-2026: оба порта, локальный/JWT adapters и token/recovery services находятся в `accounts`. Предметные модули получают внутреннего User и не импортируют Token Service; `accounts` не импортирует `catalog`/`circulation`, а кабинет компонуется в `web` через публичный query займов.
7. Уточнено 15-12-2026 (Q5 и Q6.9): обычные routes аутентифицируются только JWT, а `/admin/` — только штатной database-backed staff session с отдельной host-only cookie `__Secure-library_admin_session` (`Path=/admin/`, HttpOnly, Secure, SameSite=Lax, 8ч rolling). Это второй infrastructure auth mechanism, а не вторая идентичность или предметная зависимость. `/admin/login/` использует тот же Identity Port и Valkey limiter; активный `is_staff` и permissions проверяются при каждом запросе. Recovery инвалидирует admin sessions через password/session auth hash и отзывает refresh; logout контуров независим. Admin не обходит общие services, read-only аудит и запрет hard delete даже для superuser.

8. По [ADR-0013](0013-session-revocation-on-deactivation.md) успешный Admin login сохраняет текущую `auth_version` в staff session. Защищённые запросы проверяют её вместе со штатным session auth hash. Деактивация повышает версию и отзывает все refresh-сессии в общей транзакции.

### Контракт MVP по Q7

- **Identity Port** — синхронная проверка username и пароля. Результат — активный внутренний `User` либо единый отказ аутентификации. Обычный login и Django Admin используют один локальный адаптер.
- **Token Service Port** — синхронные выпуск пары JWT для установленной личности, разрешение access во внутреннего пользователя, ротация refresh и отзыв JWT-сессии. Контракт жизненного цикла определён ADR-0011. Cookies, CSRF и HTTP-ответы обрабатывает Django-слой. Admin login использует Identity Port и штатную database-backed staff session.
- **Модель User** — `accounts.User` на базе Django `AbstractUser`, с полями INV-09, внутренним ID и `auth_version`. FND-03 задаёт `AUTH_USER_MODEL=accounts.User` до первой миграции, создаёт таблицу в первой миграции `accounts` и защищает регистронезависимую уникальность username в PostgreSQL.
- **Интеграция колледжа** — Deferred до получения спецификации и доступа. Связывание аккаунтов требует отдельного согласования.

## Альтернативы

* **Прямая зависимость предметной логики от Django auth и конкретной JWT-библиотеки:**
  * *Плюсы:* меньше интерфейсов и файлов.
  * *Минусы:* будущая замена AuthN затрагивает предметные сценарии, контрактную замену сложнее тестировать.
* **Полноценный Hexagonal Architecture для всех операций и repository interfaces поверх ORM:**
  * *Плюсы:* единый архитектурный стиль.
  * *Минусы:* чрезмерные обёртки для простого CRUD и транзакций Django, выше стоимость изменений.

## Последствия

### Положительные

* [+] Локальный MVP не блокируется неподтверждённым внешним провайдером.
* [+] Граница замены AuthN явно определена и проверяется fake adapter.
* [+] Идентичность и полномочия не размываются между JWT и внешней системой.

### Отрицательные

* [-] Нужно поддерживать два контракта и их реализации даже для локального AuthN.
* [-] Неполный контракт портов может создать ложное ощущение заменяемости; детали обязательны в ARCH-01.

## Ссылки

* [ARCHITECTURE — AD-02 и A-OPEN-02/03](../ARCHITECTURE.md)
* [PRD — FR-AUTH-01/02](../PRD.md)
* [SPEC — AC-AUTH-01..04](../SPEC.md)
* [ADR 0001 — Modular Monolith](0001-modular-monolith.md)
* [Django 6.0 — выбор custom User до миграций](https://docs.djangoproject.com/en/6.0/topics/auth/customizing/#using-a-custom-user-model-when-starting-a-project)
