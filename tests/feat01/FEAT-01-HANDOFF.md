# FEAT-01 · Handoff и матрица доказательств

- Task ID: FEAT-01 (Accounts/Auth + кабинет читателя)
- Ветка: `task/feat-01`
- База: `0c483f8ba82d4610ecf5bb834688e4522ea31841` (integration/mvp с FND-03/FND-04);
  17.12.2026 ветка обновлена merge `integration/mvp` `7c17e5d` (FEAT-02/03 и решения QA-01 Q1–Q5).
- Head: коммит, содержащий этот файл (`git -C E:/library-worktrees/feat-01 log -1 --format=%H`)
- Дата: 17.12.2026
- Окружение: Windows, Python 3.14.5 (uv), Node 24, just 1.46; Docker CLI отсутствует; локальный
  изолированный PostgreSQL 18.1 (127.0.0.1:55432, собственный временный cluster, остановлен после
  прогона); реальный Valkey недоступен.

## Файлы (только разрешённая зона)

- `accounts/`: `errors.py` (дополнены ошибки), новые `access.py`, `cookies.py`, `forms.py`,
  `middleware.py`, `passwords.py`, `runtime.py`, `services.py`, `urls.py`, `views.py`,
  `management/commands/cleanup_auth_state.py`, `data/README.md`, `data/common-passwords-v1.txt`,
  `templates/accounts/**`
- `web/account_urls.py`, `web/account_views.py`, `web/templates/web/account/**`
- `tests/test_feat01_*.py`, `tests/feat01/**` (включая локальный тестовый URLConf)
- Защищённые файлы (`config/**`, `web/urls.py`, общие шаблоны/assets, manifests/lockfiles,
  justfile, compose, CI, канонические docs) не изменялись; merge принёс изменения integration/mvp.
  Миграций нет.

## Фактические команды и результаты

| Команда | Результат |
|---|---|
| `uv sync --locked` | успешно, зависимости установлены из lockfile |
| `npm ci` | успешно с локальным cache/temp на E: (C: был переполнен); 42 пакета |
| `just check` | EXIT=0: ruff check/format, pyright strict (0 errors), `tsc --noEmit`, `manage.py check` (15 существующих W045 о RawSQL CHECK), `makemigrations --check --dry-run` («No changes detected»), `npm run build` (Vite/daisyUI) |
| `just test-unit` | 48 passed, 91 deselected; покрытие config/web 84.98% (порог 80%) |
| `pytest tests/test_feat01_*.py` (unit+integration) | 42 passed на реальном PostgreSQL 18.1; rate limiter — `FakeRateLimiter` (не реальный Valkey) |
| `pytest` выбранных FND-03 integration (`accounts_schema`, `audit`, `accounts_ports`, `queries_boundaries`, `catalog_circulation_schema`) | 63 passed на PostgreSQL 18.1 |
| `just security` | EXIT=0: gitleaks, pip-audit (0 известных уязвимостей), npm audit (0), actionlint, zizmor (0 findings) |
| `git diff --check` | чисто |

Не выполнялось: `just compose-up`, `just compose migrate`, `docker compose ... just test`,
`just playwright` на реальном приложении, тесты реального Valkey (2 процесса, timeout,
restart/AOF/noeviction), проверка на согласованной VM/Compose — Docker CLI отсутствует,
Valkey недоступен. Интеграция и эти проверки остаются открытыми.

## Матрица AC/INV → проверка → статус

| Критерий | Проверка (файл/тест) | Статус |
|---|---|---|
| AC-AUTH-01 регистрация, reader, без прав, Argon2id, дубликаты/регистр, поля, подтверждение, Unicode/пробелы, 14/15/128/129 | `tests/test_feat01_passwords.py`, `tests/test_feat01_password_data.py`, `tests/test_feat01_auth_flows.py::test_registration_*`, `test_login_success...` | Проверено на PG для длины/дубликатов/ролей/хеша/аудита. Локальный список v1: первые 3000 уникальных значений из OWASP/SecLists Xato top-1M, commit `c205c36a445bff37f8e58a9ec829105cd4975c58`, MIT; SHA-256 и способ обновления закреплены в `accounts/data/README.md`; `LocalCommonPasswordValidator` наследует Django `CommonPasswordValidator`, fail-closed. Подключение `AUTH_PASSWORD_VALIDATORS` в settings — патч Foundation |
| AC-AUTH-02 login, cookies, 429/Retry-After, все scopes, порядок до CSRF/Argon2id, 429/503 без побочных эффектов, Valkey multi-process/timeout/restart/AOF | `tests/test_feat01_middleware.py`, `tests/test_feat01_trusted_proxy.py`, `tests/test_feat01_auth_hardening.py`, `tests/test_feat01_auth_flows.py`, `tests/test_feat01_cookies.py` | Проверено: fake limiter + middleware перед CSRF, invalid CSRF расходует попытку, recovery bucket 5/15 мин на доверенный IP, 429 c `Retry-After`, 503 без вызова view (включая нетрастового peer при настроенном Caddy и recovery), прямой вызов login/register/recovery без отметки middleware даёт 503, cookies flags/path/TTL. **Открыто:** реальный Valkey/2 процесса/restart/AOF/noeviction; подключение middleware в settings (патч Foundation ниже) |
| AC-AUTH-03 refresh-ротация, replay-отзыв, TTL 5/30/8, cookies, logout с истёкшим access, независимый вход, CSRF refresh | `tests/test_feat01_auth_flows.py::test_refresh_*`, `test_logout_*`, `tests/test_fnd03_accounts_ports.py` (FND-03), `tests/test_feat01_auth_hardening.py::test_login_rejects_recovery_race_between_password_check_and_session_issue` | Проверено на PG (endpoint + сервис FND-03). Access JWT при ротации в ту же секунду может совпадать побайтно (HS256/iat/exp), refresh и generation меняются. `issue_session` сверяет `auth_version` под блокировкой после проверки пароля; recovery-гонка не оставляет сессию |
| AC-AUTH-04 RBAC, актуальные права/деактивация со следующего запроса, JWT/Admin contours, CSRF login/register/refresh/logout, ротация CSRF после login | `tests/test_feat01_recovery_access.py::test_jwt_role_checks_*`, `tests/test_feat01_role_sync.py`, `tests/test_feat01_auth_flows.py`, `tests/test_feat01_ui_contract.py` | Проверено: 403/200 по актуальной роли из БД, Q3-синхронизация `is_staff`/`groups`/`user_permissions` из `UserRole` в `DjangoUserAccessService.assign_role`, защита от ручного дрейфа, JWT не открывает `/admin/`, Django session не открывает `/account/`, CSRF обязателен для login/register/refresh/logout, после login CSRF-cookie меняется, вложенные имена `web:accounts:*`/`web:account:*`, кабинет `no-store` и `hx-history=false` + `hx-push-url=false`. Флаги CSRF-cookie `__Host-library_csrf` задаются settings-патчем Foundation (в тестах — override) |
| AC-AUTH-05 User constraints/trim/уникальность | FND-03 `tests/test_fnd03_accounts_schema.py` | Проверено (FND-03), не менялось |
| AC-AUTH-06 recovery: выдача librarian→reader/admin→any, 8 цифр с нулями, 15 мин, хеш, перевыпуск, однократность, параллельное погашение, политика до погашения, отзыв access/refresh, audit rollback | `tests/test_feat01_recovery_access.py::test_*recovery*`, `tests/test_feat01_auth_hardening.py` | Проверено на PG, включая реальный параллельный тест (`transaction=True`) и rollback при сбое аудита. Перевыпуск не повторяет прежнее число пользователя, выдача сериализована advisory lock от коллизий разных пользователей, срок перепроверяется после блокировки. Инвалидация staff sessions — условие FEAT-04 (см. ниже) |
| AC-AUTH-07 деактивация: аудит, займы сохранены, отзыв сессий, гонка с refresh, rollback, повторная активация не восстанавливает сессии | `tests/test_feat01_recovery_access.py::test_access_service_*`, `test_concurrent_refresh_and_deactivation_*` | Проверено на PG. Предупреждение UI о активных займах и блокировка новой выдачи — FEAT-04/FEAT-03 (совместная проверка открыта) |
| AC-ACC-01 кабинет: свои активные/просроченные/история, чужие ID/параметры/URL/partials, два читателя, пустота, недоступность | `tests/test_feat01_cabinet_cleanup.py::test_cabinet_*`, `tests/test_feat01_ui_contract.py` | Проверено на PG; `no-store` и отключение HTMX history для кабинета; `own_loans` FEAT-03 |
| AC-UI-01 формы/partials, доступность, ошибки, 503 | `tests/test_feat01_forms.py`, `test_feat01_middleware.py`, `tests/test_feat01_auth_flows.py`, `tests/test_feat01_ui_contract.py` | Проверено: crispy-tailwind поля, `includes/_form_errors.html`, region/partials, `Vary: HX-Request`, вложенные URL-имена, ошибки без эха паролей/кода, 503 текст. Браузер/узкий экран/клавиатура/200% — Playwright открыт |
| AC-AUDIT-01/02 (accounts-события) | `tests/test_feat01_auth_flows.py`, `tests/test_feat01_recovery_access.py` | Проверено: `user.registered`, `user.roles_changed`, `user.deactivated`, `user.reactivated`, `user.recovery_code_issued`, `user.recovery_completed`; login/logout/refresh событий не создают; rollback при сбое recorder |
| AC-AUDIT-03/04 (применимо) | — | Вне зоны read queries FEAT-03; cleanup не удаляет User/AuditEvent/Loan (проверено) |
| QA-NFR-02 | часть: политика/валидаторы/cookies/CSRF/RBAC/IdentityPort | Частично проверено; реальный Valkey/QA-01 открыты |
| `cleanup_auth_state` | `tests/test_feat01_cabinet_cleanup.py::test_cleanup_auth_state_*` | Проверено: строгие `< now-24h` для `absolute_expires_at`/`expires_at`, граница ровно threshold сохраняется, повтор идемпотентен, предметные данные сохранены |

## Патч интегратору: `web/urls.py`

В текущем `web/urls.py` (после FEAT-02) добавить внутрь `app_name = "web"`:

```text
    path("", include("accounts.urls")),
    path("", include("web.account_urls")),
```

Тогда имена становятся вложенными `web:accounts:*` и `web:account:*`, а пути остаются
`/auth/register/`, `/auth/login/`, `/auth/session/refresh/`, `/auth/session/logout/`,
`/auth/recovery/`, `/account/`, `/account/loans/`. Шаблоны и `accounts.access.login_url`
уже используют вложенные имена; тесты используют `ROOT_URLCONF=tests.feat01.urls_test`
с модулем `tests.feat01.web_urls_test` (`app_name="web"`).

## Предложение Foundation: `config/settings/base.py`, `config/env.py`, `.env.example`

`config/env.py`:
```python
jwt_secret_key: SecretStr = Field(min_length=32)
trusted_proxy_ips: Annotated[list[str], NoDecode] = Field(default_factory=list)
```
и добавить `trusted_proxy_ips` в `@field_validator("django_allowed_hosts", "django_csrf_trusted_origins")`.

`config/settings/base.py`:
```python
MIDDLEWARE = [
    ...
    "django.middleware.common.CommonMiddleware",
    "accounts.middleware.AuthAttemptRateLimitMiddleware",  # строго ДО CsrfViewMiddleware
    "django.middleware.csrf.CsrfViewMiddleware",
    ...
]

JWT_SECRET_KEY = env.jwt_secret_key.get_secret_value()  # отдельный случайный ключ >=32 байт
JWT_ISSUER = "library-system"
JWT_AUDIENCE = "library-api"
ACCOUNTS_TRUSTED_PROXY_IPS = list(env.trusted_proxy_ips)  # production: адрес Caddy; dev: пусто

CSRF_COOKIE_NAME = "__Host-library_csrf"
CSRF_COOKIE_PATH = "/"
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_SAMESITE = "Lax"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "accounts.passwords.PasswordLengthValidator"},
    {"NAME": "accounts.passwords.LocalCommonPasswordValidator"},
]
```
`.env.example`: добавить `JWT_SECRET_KEY=<локальный тестовый ключ >=32 байт>` и
`TRUSTED_PROXY_IPS=`; для production OPS/FEAT-04 задают адрес Caddy. Замечание: при
`CSRF_COOKIE_SECURE=True` dev по plain HTTP может не сохранять CSRF-cookie в браузере — нужен
HTTPS/secure localhost или отдельное согласование dev-режима (ADR требует Secure).

## Парольный список (v1)

- Файл: `accounts/data/common-passwords-v1.txt` (или `settings.ACCOUNTS_COMMON_PASSWORDS_FILE`),
  UTF-8, одно значение на строку, первые 3000 уникальных значений длины 15–128, сравнение lowercase.
- Валидатор: `accounts.passwords.LocalCommonPasswordValidator` (наследник Django
  `CommonPasswordValidator`), настройка в `AUTH_PASSWORD_VALIDATORS` выше; при отсутствии/
  недостаточном размере/дубликатах/значении вне 15–128 — `ImproperlyConfigured` (fail-closed).
- Источник: OWASP/SecLists `Passwords/Common-Credentials/xato-net-10-million-passwords-1000000.txt`,
  commit `c205c36a445bff37f8e58a9ec829105cd4975c58`, лицензия MIT; SHA-256 исходника и локального
  файла, способ обновления и версионирование — `accounts/data/README.md`. Фиктивные данные для
  порога не использовались. Подключение в `AUTH_PASSWORD_VALIDATORS` остаётся патчем Foundation.

## Передача FEAT-04 / FEAT-03 / OPS-01

- FEAT-04:
  - Использовать `accounts.identity.LocalIdentityAdapter`, `accounts.runtime.get_token_service`,
    `accounts.middleware.AuthAttemptRateLimitMiddleware` (уже покрывает `/admin/login/`, admin view
    не должен повторно вызывать limiter), `accounts.forms`/`accounts.services`.
  - Сервисы: `DjangoUserAccessService.assign_role/deactivate_user/reactivate_user`,
    `issue_recovery_code(actor, target_user_id, correlation_id=...)`,
    `redeem_recovery_code(code, new_password)`; права проверяются на сервере по DOMAIN §4.
  - Staff session: при login сохранять `user.auth_version`; на каждом запросе сверять его с
    текущим `User.auth_version` вместе со штатным session auth hash, `is_active`, `is_staff`,
    актуальными permissions и `UserRole.role`; recovery/deactivation повышают `auth_version` и
    отзывают refresh (ADR-0002/0013). Logout контуров независим.
  - Деактивация: перед подтверждением показать предупреждение при наличии ACTIVE займов
    (запрос через circulation/Loan, не импортировать circulation в accounts); сервис не закрывает
    займы. Условие передачи: вызов сервиса и проверки staff session покрыть тестами FEAT-04.
- FEAT-03: `deactivate_user` сохраняет Loan без изменений; новая выдача неактивному читателю
  должна отклоняться (`InactiveReaderError`); совместный тест «гонка выдачи с деактивацией»
  остаётся открытым по brief. Кабинет использует `circulation.queries.own_loans` без изменений.
- OPS-01: ежедневно запускать `python manage.py cleanup_auth_state` системным планировщиком рядом
  с `clearsessions` и backup; команда безопасна к повтору, удаляет только
  `RefreshSession.absolute_expires_at < now - 24h` и `RecoveryCode.expires_at < now - 24h`.
  SHA: см. Head коммита этого handoff.

## Догоняющий пакет 17.12.2026 (DeepSeek Flash)

- Ветка обновлена merge `integration/mvp` (`7c17e5d`): подтянуты FEAT-02/03 и решения QA-01
  Q1–Q5; изменений в чужих доменах и общих контрактах не вносилось.
- Q2 (`user.registered` actor = созданный User) подтверждён существующим тестом.
- Q3: `DjangoUserAccessService.assign_role` теперь синхронизирует `is_staff`, очищает `groups`
  и назначает разрешённые Django permissions из `UserRole` в той же транзакции; повторный
  вызов с той же ролью исправляет ручной дрейф без ложного `user.roles_changed`; проверка
  прикладной роли по `UserRole` сохранена (defense-in-depth).
- `get_trusted_client_ip` при настроенных `ACCOUNTS_TRUSTED_PROXY_IPS` отклоняет нетрастовый
  peer (503 до view) вместо доверия его socket-адресу.
- TODO 1: локальный список v1 — первые 3000 уникальных значений, закреплён commit и SHA-256;
  валидатор наследует Django `CommonPasswordValidator`, проверен реальный список.
- TODO 2: recovery bucket 5/15 мин на доверенный IP (`rate:recovery:ip:*`, Valkey/Fake и
  middleware до CSRF/погашения), 429/503 fail-closed; прямой POST login/register/recovery
  без отметки middleware даёт 503 до любых побочных эффектов.
- TODO 3: `issue_session` под блокировкой сверяет `auth_version` с проверенным при входе;
  гонка recovery между проверкой пароля и выдачей сессии не создаёт сессию/токены.
- TODO 4: перевыпуск recovery-кода не повторяет прежнее число пользователя; выдача
  сериализована `pg_advisory_xact_lock` и проверяет активные коллизии разных пользователей;
  погашение перепроверяет срок после получения блокировки.
- TODO 5: шаблоны, `accounts.access.login_url` и тестовый URLConf используют вложенные
  `web:accounts:*`/`web:account:*`; кабинет отдаёт `Cache-Control: no-store` и отключает
  HTMX history (`hx-history="false"`, `hx-push-url="false"`).
- Q5 (отключение прямой смены пароля в Django Admin) остаётся зоной FEAT-04; в FEAT-01
  единственные пути установки пароля — регистрация и recovery.
- Фактические проверки после правок на локальной PostgreSQL 18.1 (C locale, 127.0.0.1:55432):
  - `pytest tests/test_feat01_*.py tests/test_fnd03_accounts_ports.py
    tests/test_fnd03_accounts_schema.py tests/test_fnd03_rate_limiter.py -q --tb=short
    -k "not real_valkey"` → **85 passed, 1 deselected** (реальный Valkey недоступен).
  - `just lint` → успешно; `just typecheck` → 0 errors; `just django-check` → 15 W045
    (существующие RawSQL CHECK); `just migrations-check` → No changes detected.
  - Полный `pytest -k "not real_valkey"` → проверяется отдельно; 2 известных падения
    `test_feat02_catalog_views.py` из-за C-locale локального PostgreSQL (кириллический
    `icontains`), не связаны с FEAT-01.

## Незакрытые критерии / следующий шаг

1. Foundation: применить settings/env/middleware/CSRF/JWT/validators патч; после этого повторить
   тесты на штатном `config.settings.*` и проверить флаги `__Host-library_csrf`.
2. Интегратор: вложить `accounts.urls` и `web.account_urls` в `web/urls.py` (имена
   `web:accounts:*`/`web:account:*`), прогнать `just test` и Playwright на общем стенде.
3. VM/Compose: `just compose-up`, чистая PostgreSQL 18.7, `docker compose ... just test`,
   реальный Valkey (2 процесса, timeout, restart/AOF/noeviction), 429/503 fail-closed.
4. FEAT-04: staff session, инвалидация Admin sessions при recovery/deactivation, отключение
   ручной правки `is_staff`/`groups`/`user_permissions` и прямой смены пароля в Admin (Q5),
   предупреждение об ACTIVE займах и общий Admin login limiter.
5. FEAT-03/совместные проверки и независимый reviewer/QA; пакет остаётся открытым.
