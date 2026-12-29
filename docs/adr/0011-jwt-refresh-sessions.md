# ADR 0011: PyJWT и refresh-сессии в PostgreSQL

## Дата: 15-12-2026

## Статус: Accepted

## Контекст

MVP использует JWT для access и refresh. По NFR-SEC-02 и AC-AUTH-03 сервер ротирует refresh и отклоняет его после ротации или отзыва. Для этого помимо проверки подписи нужно знать, какое поколение refresh действует в конкретной сессии.

## Решение

По Q6.1 (A-OPEN-02, ARCH-01) Token Service в `accounts` использует **PyJWT**, а состояние refresh-сессий хранит в **PostgreSQL**. Проверенный релиз — PyJWT 2.15.1. Для lockfile FND-01 выбирает patch-версию ветки 2.15 по [ADR-0016](0016-runtime-and-dependency-baseline.md).

### Детали реализации

1. Один пользовательский JWT-вход создаёт одну refresh-сессию. Она связана с внутренним User и хранит текущее поколение refresh и состояние отзыва. Refresh JWT содержит идентификатор сессии и поколение. Сервер проверяет подлинность токена до работы с сессией.
2. Успешная ротация атомарно меняет поколение. Из двух параллельных запросов с одним действующим refresh только один может выдать новые токены. По Q6.3 от 15.12.2026 повтор подлинного неистёкшего refresh предыдущего поколения отклоняется и немедленно отзывает эту refresh-сессию без льготного окна. Отзыв фиксируется в PostgreSQL до ответа. Поддельный или истёкший refresh отклоняется без изменения состояния сессии. Другие refresh-сессии пользователя продолжают действовать.
3. Отзыв refresh-сессии блокирует дальнейшее обновление токенов в ней. Logout отзывает её по AC-AUTH-03. Recovery отзывает все refresh-сессии пользователя и инвалидирует ранее выданный access через `auth_version` по [ADR-0012](0012-assisted-account-recovery.md).
4. По Q6.2 от 15.12.2026 access действует до 5 минут с момента выдачи, refresh — до 30 минут с момента входа или последней успешной ротации. Абсолютный срок refresh-сессии составляет 8 часов с момента входа. Ротация сохраняет этот срок. `exp` каждого токена ограничен абсолютным сроком сессии. По достижении этого срока требуется новый вход.
5. По Q6.4 от 15.12.2026 PyJWT подписывает и проверяет JWT с фиксированным HS256 и отдельным случайным ключом не менее 256 бит. Валидация требует ожидаемый тип access или refresh, ожидаемые `iss` и `aud`, `sub` внутреннего User и действующий `exp`. Алгоритм задаёт сервер. Профиль адаптирован из DiceAPI ADR-0004.
6. По Q6.7 от 15.12.2026 access JWT содержит идентификатор входа `sid`. На каждом защищённом запросе сервер проверяет в PostgreSQL существующую активную refresh-сессию с этим идентификатором и владельцем `sub`, а также актуальные `is_active`, полномочия и `auth_version`. После JWT logout или защитного отзыва при повторе ранее выданный access отклоняется со следующего запроса, даже если его `exp` ещё не наступил. Другие входы того же пользователя продолжают действовать. Это решение заменяет исходное правило Q6.4 о сроке использования access после отзыва.
7. По Q6.5 и Q6.9 JWT передаются в host-only cookies `__Host-library_access` (`Path=/`) и `__Secure-library_refresh` (`Path=/auth/session/`) с `HttpOnly`, `Secure`, `SameSite=Lax` и сроком до `exp`. POST refresh и logout размещаются под `/auth/session/`. Logout принимает действующий refresh и при истёкшем access, отзывает его сессию и удаляет обе JWT cookies по путям установки.
8. По Q6.9 сервер выставляет cookies по HTTPS с `Secure` и без `Domain`, включая `__Host-library_csrf` (`Path=/`) и staff cookie из ADR-0002. Django `CsrfViewMiddleware` защищает изменяющие запросы, в том числе login, registration, refresh и logout. Формы передают `{% csrf_token %}`, HTMX отправляет `X-CSRFToken` из отрендеренного сервером HTML. Успешный пользовательский login ротирует CSRF-секрет, следующая страница получает новый токен. Login и registration расходуют попытку по ADR-0010 даже при невалидном CSRF.
9. Истёкшие refresh-сессии очищаются management-командой `cleanup_auth_state` (рабочее имя; FEAT-01) по условию `absolute_expires_at < now - 24h`. Запуск выполняется ежедневно системным планировщиком в OPS-01 рядом с `clearsessions` и backup, без workers/брокера в MVP (ADR-0004). Проверка сессий не зависит от очистки: отозванные и истёкшие записи отклоняются и до удаления. В дальнейшем системный планировщик будет заменён фоновой задачей после отдельного решения/ADR по [ADR-0004](0004-sync-first-async-capable.md) и BL-13. Схема и при необходимости индексы под очистку (`absolute_expires_at`) закладываются в FND-03.

## Альтернативы

- **SimpleJWT 5.5.1.** Предоставляет blacklist, добавляет DRF и не заявляет официальную поддержку Django 6.0 в этом релизе.
- **Refresh JWT без серверного состояния.** Упрощает выпуск и проверку, но не обеспечивает немедленный отзыв refresh для отдельной сессии.

## Последствия

- Однократность ротации и отзыв проверяются на PostgreSQL по AC-AUTH-03 в FEAT-01 и QA-01.
- Каждая ротация требует записи в PostgreSQL. Истёкшие refresh-сессии очищаются по правилу п.9; до очистки они отклоняются проверкой состояния и срока.

## Ссылки

- [ADR 0002 — AuthN ports and adapters](0002-authn-ports-and-adapters.md)
- [ARCHITECTURE — NFR-SEC-02 и A-OPEN-02](../ARCHITECTURE.md)
- [SPEC — AC-AUTH-03 и AC-AUTH-06](../SPEC.md)
- [ROADMAP — ARCH-01, FEAT-01, QA-01](../ROADMAP.md)
- [PyJWT 2.15.1](https://pypi.org/project/PyJWT/2.15.1/)
- [SimpleJWT 5.5.1](https://pypi.org/project/djangorestframework-simplejwt/5.5.1/)
- [DiceAPI ADR-0004](https://github.com/Cewerty/DiceAPI/blob/5ad6fa21899d43f42155a7206ca4418940685eb2/docs/adr/0004-auth-authlib-refresh-anonymous.md#L11-L19)
- [RFC 7518 §3.2 — минимальный размер ключа HS256](https://www.rfc-editor.org/rfc/rfc7518.html#section-3.2)
- [RFC 8725 §3.12 — раздельная проверка типов JWT](https://www.rfc-editor.org/rfc/rfc8725.html#section-3.12)
- [Django 6.0 — CSRF для форм и JavaScript-запросов](https://docs.djangoproject.com/en/6.0/howto/csrf/)
- [OWASP ASVS 5.0.0 §7.4 — завершение сессии](https://github.com/OWASP/ASVS/blob/v5.0.0/5.0/en/0x16-V7-Session-Management.md#v74-session-termination)
- [OWASP ASVS 5.0.0 §3.3 — атрибуты и префиксы cookies](https://github.com/OWASP/ASVS/blob/v5.0.0/5.0/en/0x12-V3-Web-Frontend-Security.md#v33-cookie-setup)
