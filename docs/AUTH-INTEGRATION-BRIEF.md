# Памятка по интеграции внешнего AuthN / AuthZ (например, вход по телефону)

Этот документ **не задаёт протокол внешней системы** (SMS/OTP, OAuth2/OIDC, собственный SSO API и т.д. — это на стороне внешнего провайдера). Он фиксирует **точки стыка и инварианты со стороны `library-system`**, чтобы подключить внешнюю регистрацию/аутентификацию минимальными правками и без поломки защиты.

---

## 1. Главная граница: предметные модули трогать не нужно

`catalog`, `circulation`, `audit` и `web` не зависят от способа аутентификации и не импортируют `IdentityPort` или `TokenService`. Они работают только с внутренним `accounts.User` и читают актуальную роль из PostgreSQL (`accounts.UserRole`):

- [`catalog/permissions.py`](../catalog/permissions.py)
- [`circulation/permissions.py`](../circulation/permissions.py)
- [`audit/queries.py`](../audit/queries.py)

Вся интеграция внешнего AuthN локализуется в приложении `accounts/` (и при необходимости в `config/` / `compose.production.yaml`).

---

## 2. Точки стыка в `accounts/`

| Файл | Назначение | Что делать при интеграции |
| --- | --- | --- |
| [`accounts/contracts.py`](../accounts/contracts.py) | `IdentityPort`, `TokenService`, `UserAccessService` | `IdentityPort` сейчас рассчитан на одношаговый `authenticate(username, password) -> User \| None`. Для «телефон + пароль» достаточно реализовать адаптер. Для многошагового OTP (SMS/звонок) или OAuth2/OIDC редиректа нужно расширить контракт или добавить отдельный порт/views. |
| [`accounts/runtime.py`](../accounts/runtime.py) | Фабрики `get_identity_adapter()` и `get_token_service()` | Сейчас возвращает конкретный `LocalIdentityAdapter`. Точка переключения адаптера (лучше вынести выбор в ENV / `config/env.py`). |
| [`accounts/tokens.py`](../accounts/tokens.py) + [`accounts/cookies.py`](../accounts/cookies.py) | `JwtTokenService`, `RefreshSession`, HttpOnly cookies, CSRF | **Можно переиспользовать без изменений.** Как только внешний провайдер установил личность и вернул/создал активного `accounts.User`, достаточно вызвать `get_token_service().issue_session(user)` и `set_auth_cookies(response, pair)`. |
| [`accounts/services.py`](../accounts/services.py) | `register_user()`, `DjangoUserAccessService` | `register_user()` требует локальный пароль (15–128 символов). Для пользователей из внешнего провайдера лучше добавить отдельный provisioning-сервис: создать `User` с `set_unusable_password()`, создать `UserRole(role="reader")` и записать `AuditEvent` в одной транзакции. |
| [`accounts/views.py`](../accounts/views.py) + [`accounts/urls.py`](../accounts/urls.py) | Маршруты `/auth/*` | Сюда добавляются новые шаги входа/регистрации (например, отправка/подтверждение кода или OAuth callback). |

---

## 3. Инварианты БД и безопасности, которые важно не сломать

1. **Обязательные поля `accounts.User` (PostgreSQL `CHECK`):**
   В [`accounts/models.py`](../accounts/models.py) на уровне БД запрещены пустые (после `btrim`) значения `username`, `first_name`, `last_name`, `faculty`, `group`, а `username` уникален регистронезависимо.
   - Если внешняя система при регистрации по телефону **не отдаёт** ФИО / отделение / группу, нужно предусмотреть шаг дозаполнения профиля перед созданием `User` (либо осознанно согласовать ослабление `INV-09` и миграцию `CHECK`-ограничений).
   - Для связывания внешнего субъекта (телефон / external ID) с внутренним `User` рекомендуется отдельная таблица (например, `ExternalIdentity(provider, external_subject -> user)`), чтобы не перегружать `username` и поддержать смену номера.

2. **Роли и AuthZ (`accounts.UserRole`, [ADR-0018](adr/0018-rbac-user-role.md)):**
   - Прикладная роль (`reader` / `librarian` / `admin`) **всегда** читается из таблицы `accounts.UserRole` на каждом запросе, а не из JWT claims.
   - Каждому новому пользователю в той же транзакции обязательно создаётся `UserRole(role=UserRole.Role.READER)` (отсутствие записи не даёт прав).
   - Если внешняя система умеет отдавать роли или статус отчисления/блокировки, их стоит **проецировать в `UserRole` и `is_active` через `DjangoUserAccessService`** (`assign_role`, `deactivate_user`, `reactivate_user` в [`accounts/services.py`](../accounts/services.py)) — это автоматически синхронизирует `is_staff`/permissions, отзовёт все активные JWT/Admin-сессии через `auth_version` ([ADR-0013](adr/0013-session-revocation-on-deactivation.md)) и запишет доменный аудит.

3. **Изоляция контура `/admin/` ([ADR-0002](adr/0002-authn-ports-and-adapters.md)):**
   - Обычный UI (`/account/`, `/auth/*`) работает на JWT-cookies (`__Host-library_access` / `__Secure-library_refresh`), а `/admin/` — строго на database-backed Django staff session (`__Secure-library_admin_session`, `Path=/admin/`).
   - [`ProtectedAdminSite`](../accounts/admin_site.py) проверяет `get_session_auth_hash()` и `auth_version` на каждом запросе.
   - **Рекомендация для старта:** перевести на телефонную регистрацию/вход пользовательский контур (`/auth/*`), а вход сотрудников в `/admin/` оставить на локальном пароле (или переводить отдельным шагом после согласования).

4. **Rate limiting и защита от SMS-флуда ([ADR-0010](adr/0010-valkey-security-rate-limiting.md)):**
   - [`accounts/middleware.py`](../accounts/middleware.py) перехватывает `POST` на `/auth/login/`, `/admin/login/`, `/auth/register/`, `/auth/recovery/` **до CSRF и обработки формы** через атомарные Lua-счётчики Valkey (fail-closed `503` при недоступности Valkey).
   - Любые новые эндпоинты (особенно отправка SMS/звонков и проверка OTP) обязательно нужно подключить к Valkey-лимитеру (лимит по IP + по номеру телефона), иначе внешний SMS-шлюз уязвим к флуду и SMS pumping.

5. **Сетевая изоляция контейнера `app` ([compose.production.yaml](../compose.production.yaml)):**
   - В production основной контейнер `app` подключён только к внутренней сети `backend` (`internal: true`) без доступа в интернет.
   - Если внешний auth-сервис работает на том же сервере — подключить его по выделенной локальной Docker-сети/loopback. Если это внешний HTTPS API — потребуется явно согласовать ограниченный egress (или локальный proxy/gateway) и задать connect/read/total timeouts (`NFR-CONC-03`).

---

## 4. Что удобно согласовать перед началом интеграции

1. **Протокол входа:** OAuth2/OIDC SSO, собственный HTTP API с SMS/OTP или «телефон + пароль»?
2. **Данные профиля:** приходят ли из внешней системы ФИО, отделение/корпус и группа, или пользователь дозаполняет их при первом входе?
3. **Роли и блокировки:** роли (`reader` / `librarian` / `admin`) остаются локальными внутри библиотеки или синхронизируются из внешней системы?
4. **Контур `/admin/`:** остаётся на локальных паролях сотрудников или тоже переводится на внешний вход?

---

## Ссылки

- [ADR 0002 — Selective Ports and Adapters для AuthN](adr/0002-authn-ports-and-adapters.md)
- [ADR 0010 — Valkey security rate limiting](adr/0010-valkey-security-rate-limiting.md)
- [ADR 0011 — PyJWT и refresh-сессии в PostgreSQL](adr/0011-jwt-refresh-sessions.md)
- [ADR 0013 — Отзыв сессий при деактивации](adr/0013-session-revocation-on-deactivation.md)
- [ADR 0018 — Явная прикладная роль `accounts.UserRole`](adr/0018-rbac-user-role.md)
