# FEAT-04 · Handoff Agent A (staff-auth)

- Task ID: FEAT-04 (Agent A · Staff Auth и аккаунты)
- Ветка: `task/feat-04-staff-auth`
- База: `573fa2c2dc8bec948a3a96270ec356e1ae2344a2`
- Head реализации: `f2f7f3a` + `191f00d` (коммит с этим handoff — следующий; точный SHA в ответе агента/`git log -1 --format=%H`)
- Дата: 18.12.2026
- Окружение: Windows, Python 3.14.5 (uv), Django 6.1.4, django-unfold 0.112.0; PostgreSQL 18 на
  `127.0.0.1:55440`, тестовая БД `library_test_feat04_staff`; Docker/Valkey недоступны.

## Файлы (только разрешённая зона)

- `accounts/admin_site.py` — `ProtectedAdminSite(UnfoldAdminSite)`, `resolve_admin_staff_user`,
  `role_for_user_id`, константы admin session; защита каждого запроса, login/logout,
  запрет password change, rolling 8ч, sidebar-ссылка «Код восстановления» для staff.
- `accounts/admin_config.py` — `ProtectedAdminConfig(AdminConfig)` с
  `default_site = "accounts.admin_site.ProtectedAdminSite"`.
- `accounts/admin.py` — Unfold-регистрации `User`, `UserRole`, `RefreshSession`, `RecoveryCode`
  на `django.contrib.admin.site`; отключены add/change/delete/actions/password routes;
  сервисные действия роли/деактивации/реактивации и выдача recovery-кода; снят `Group`,
  удалён `delete_selected` из actions текущего `admin.site`.
- `accounts/templates/accounts/staff/` — `admin_login.html`, `admin_recovery_form.html`,
  `admin_recovery_result.html`, `admin_user_change.html`, `admin_user_deactivate.html`.
- `web/staff_accounts.py` — композитный read query активных займов для предупреждения при
  деактивации (accounts не импортирует catalog/circulation; использует публичный
  `circulation.queries.active_loans` с проверкой operator).
- `tests/test_feat04_staff_auth.py` — 11 тестов auth/session/limiter/CSRF/logout/revocation/drift.
- `tests/test_feat04_staff_accounts.py` — 4 теста ролей/lifecycle/recovery/read-only профиля
  (включая librarian UI link; всего по трём файлам 25 тестов).
- `tests/test_feat04_staff_routes.py` — 10 негативных тестов прямых маршрутов/секретов/сессий.
- `tests/feat04/staff_helper.py`, `tests/feat04/staff_settings.py`, `tests/feat04/staff_urls.py`,
  `tests/feat04/__init__.py`, `tests/feat04/HANDOFF-staff-auth.md`.
- Миграций нет; `config/settings/**`, `config/urls.py`, `web/urls.py`, canonical docs,
  lockfiles, CI, compose, `justfile`, чужие app-файлы и `tests/qa/` не изменялись.

## Подключение AdminSite (patch ведущего интегратора)

Ведущий уже подготовил `config/admin_config.py` с `AdminConfig.default_site` +
`unfold.apps.BasicAppConfig`; ветка `feat-04` также ожидает именно путь
`accounts.admin_site.ProtectedAdminSite`. Итоговый patch настроек:

```python
INSTALLED_APPS = [
    "unfold.apps.BasicAppConfig",  # вместо "unfold": иначе DefaultAppConfig.ready() перезапишет admin.site
    "accounts.admin_config.ProtectedAdminConfig",  # либо config.admin_config.* с default_site ниже
    # ... остальные приложения без изменений
]


# config/admin_config.py (если используется обёртка config):
class ProtectedAdminConfig(AdminConfig):
    default_site = "accounts.admin_site.ProtectedAdminSite"


SESSION_COOKIE_NAME = "__Secure-library_admin_session"
SESSION_COOKIE_PATH = "/admin/"
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = True
SESSION_COOKIE_DOMAIN = None
```

`config/urls.py:11` остаётся `path("admin/", admin.site.urls)`. В `tests/feat04/staff_settings.py`
этот patch воспроизведён для проверки: `uv run pytest --ds=tests.feat04.staff_settings ...`
проходит 25 тестами.

## Контракт / эндпоинты (namespace `admin`)

- `admin:login` (`/admin/login/`): GET/POST через `accounts.runtime.get_identity_adapter()`;
  POST требует метку `AuthAttemptRateLimitMiddleware` (`kind="login"`), иначе 503 до проверки;
  middleware расходует ровно одну попытку до CSRF (повторного limiter в view нет); общий
  generic отказ; cookie `__Secure-library_admin_session` host-only `Path=/admin/` HttpOnly
  Secure Lax 8ч rolling (`set_expiry(28800)` на login и каждом защищённом запросе);
  сохраняет `library_admin_auth_version = user.auth_version` после проверки credentials под
  блокировкой пользователя; safe `next`; без Token Service/JWT.
- `admin:logout` (`/admin/logout/`): только POST + CSRF, независимый выход, редирект на login
  (или safe `next`), очищает Django session cookie, JWT-сессии не отзывает.
- `admin:password_change` / `admin:password_change_done` и
  `admin:accounts_user_password_change` (`/admin/accounts/user/<id>/password/`): 403 для всех,
  включая superuser.
- `admin:accounts_user_changelist` / change (`/admin/accounts/user/…`): только admin-роль +
  Django permission; read-only профиль/флаги; POST change/add/delete/actions запрещены;
  `is_staff`, `is_superuser`, `groups`, `user_permissions`, пароль не редактируются.
- `admin:accounts_user_recovery_code` (`/admin/accounts/user/recovery-code/`): GET форма/POST
  выдача через `issue_recovery_code`; librarian только читатель, admin любой; успех — HTML с
  кодом только после POST, `Cache-Control: no-store`, без URL/flash/audit/логов; GET код не
  создаёт и не показывает; CSRF обязателен; ссылка в sidebar для librarian/admin.
- `admin:accounts_user_assign_role` (POST `/admin/accounts/user/<id>/assign-role/`) —
  `DjangoUserAccessService.assign_role` (admin-роль + `accounts.change_userrole`);
  `admin:accounts_user_deactivate` (GET подтверждение с предупреждением об ACTIVE-займах / POST
  с непустым `confirm`, `no-store`) — `deactivate_user` (admin-роль + `accounts.change_user`);
  `admin:accounts_user_reactivate` (POST) — `reactivate_user` (те же права). Всё через общие
  сервисы с аудитом; direct GET на POST-действия — 405.
- `admin:accounts_userrole_*`, `admin:accounts_refreshsession_*`,
  `admin:accounts_recoverycode_*`: admin-only read-only; `Group` снят с регистрации.
- `ProtectedAdminSite.has_permission` и `admin_view` проверяют на каждом защищённом запросе:
  standard Django session auth hash, сохранённый `auth_version` == текущей, `is_active`,
  `is_staff`, текущую `UserRole` (librarian/admin), совпадение `request.user`, backend session;
  Django permissions проверяются операциями/ModelAdmin. Невалидная/отозванная сессия
  очищается (`flush`) и запрос уходит на login с общим сообщением ADR-0019. Регистрации и
  custom URLs живут только на `django.contrib.admin.site` / `ModelAdmin.get_urls`.

## Матрица AC/INV → проверки

| Критерий | Проверки (фактически пройдены) |
|---|---|
| AC-ADMIN-01 / AC-AUTH-02 (Admin contour) / FR-ADMIN-01 | `test_admin_login_uses_identity_port_sets_cookie_contract_and_no_jwt`, `test_admin_login_generic_failure_never_creates_session`, `test_admin_login_429_retry_after_and_503_fail_closed_without_session`, `test_admin_login_csrf_required_and_invalid_csrf_spends_attempt_before_view`, `test_admin_login_safe_next_and_post_logout_csrf`, `test_registrations_and_admin_config_are_on_default_admin_site` |
| AC-AUTH-04 / INV-07 / INV-08 / contour isolation | `test_admin_and_jwt_contours_are_isolated_and_logouts_independent`, `test_admin_session_checks_role_flag_version_and_password_drift`, `test_admin_operation_requires_actual_django_permission`, `test_direct_route_for_reader_force_session_is_denied` |
| AC-AUTH-06 / AC-AUTH-07 / INV-16 / ADR-0012/0013 | `test_admin_session_revoked_by_recovery_deactivation_and_not_restored`, `test_admin_login_race_changed_auth_version_rejected`, `test_admin_assign_role_deactivate_reactivate_through_services_with_audit` (включая активный заём: warning, сохранность, блокировка новой выдачи, возможность возврата) |
| FR-ADMIN-01 / FR-AUTH-03 / FR-AUTH-04 / INV-07 / Q5 | `test_librarian_cannot_list_edit_promote_or_deactivate_users`, `test_recovery_code_issuance_form_permissions_no_store_and_no_secret_leaks`, `test_admin_user_role_change_page_shows_readonly_profile_and_actions` |
| Прямые маршруты / запреты / CSRF / hard delete / AuditEvent-контур | `test_direct_password_change_routes_are_disabled_even_for_superuser`, `test_direct_user_add_change_delete_and_sensitive_fields_are_blocked`, `test_direct_userrole_editing_add_delete_and_delete_selected_blocked`, `test_group_and_auth_user_password_admin_routes_are_unavailable_even_superuser`, `test_account_mutations_require_csrf_via_direct_post`, `test_tampered_session_without_accepted_auth_version_cannot_use_admin` |
| AC-UI-01 (admin login/accounts) | Unfold login/change templates, semantic labels, alerts, CSRF, `no-store`; браузерная проверка — на интеграционном стенде/Playwright |

Примечание по границам: AuditEvent read scope/запрет мутаций AuditEvent и catalog hard delete
реализуются соответствующими admin-срезами B/C; наш `ProtectedAdminSite` дополнительно удаляет
`delete_selected` глобально, а accounts-модели не имеют delete/change. Сервисные операции
используют существующие транзакционные сервисы/аудит FEAT-01/FEAT-03 (INV-06).

## Фактические команды и результаты

| Команда | Результат |
|---|---|
| `uv sync --locked` | успешно, `.venv` из lockfile |
| `uv run pytest tests/test_feat04_staff_auth.py tests/test_feat04_staff_accounts.py tests/test_feat04_staff_routes.py -q --tb=short` | **25 passed** на PostgreSQL 18 (`library_test_feat04_staff`) |
| `uv run pytest --ds=tests.feat04.staff_settings ... те же 3 файла ... -q --tb=short` | **25 passed** — подтверждает integration patch `BasicAppConfig` + `ProtectedAdminConfig` + session cookie settings |
| `uv run pytest tests/test_feat01_*.py tests/test_fnd03_accounts_ports.py tests/test_fnd03_accounts_schema.py tests/test_fnd03_queries_boundaries.py` (15 файлов, полный список из FEAT-01) | **85 passed** |
| `uv run ruff check accounts/admin*.py web/staff_accounts.py tests/feat04 tests/test_feat04_staff_*.py` | `All checks passed!` |
| `uv run ruff format --check` те же 12 файлов | `12 files already formatted` |
| `uv run pyright` | `0 errors, 0 warnings, 0 informations` |
| `uv run python manage.py check` (и `--settings=tests.feat04.staff_settings`) | 0 ошибок; 15 существующих `models.W045` (RawSQL CHECK) |
| `uv run python manage.py makemigrations --check --dry-run` (и `--settings=tests.feat04.staff_settings`) | `No changes detected`; схема не менялась. При дефолтном `config.settings.test` на этой машине только предупреждение о недоступной dev-БД `library_dev_feat04_staff`, результат проверки миграций не зависит |

## Сверка FEAT-01 handoff с текущим кодом (обнаруженные расхождения)

`tests/feat01/FEAT-01-HANDOFF.md` частично устарел относительно текущей базы `573fa2c`:

1. FEAT-01-HANDOFF.md:61-74 («Патч интегратору: `web/urls.py`») утверждает, что нужно добавить
   `include("accounts.urls")` и `include("web.account_urls")`; фактически текущий
   `web/urls.py:10-11` уже содержит оба include внутри `app_name = "web"`.
2. FEAT-01-HANDOFF.md:76-113 («Предложение Foundation: `config/settings/base.py`,
   `config/env.py`, `.env.example`») перечисляет middleware/JWT/CSRF/validators как ожидающий
   патч; фактически текущий `config/settings/base.py:38` уже подключает
   `accounts.middleware.AuthAttemptRateLimitMiddleware` до CSRF, строки 46-54 задают
   JWT/CSRF cookie settings, строки 91-94 — `AUTH_PASSWORD_VALIDATORS`; `config/env.py:29-30,50`
   уже содержит `jwt_secret_key`/`trusted_proxy_ips`.
3. FEAT-01-HANDOFF.md:175 (Q5: отключение прямой смены пароля в Admin — зона FEAT-04) —
   реализовано в `accounts/admin.py`/`accounts/admin_site.py` (все password_change/set routes
   и direct change/add POST отдают 403, включая superuser).
4. FEAT-01-HANDOFF.md:195-197 (FEAT-04: staff session, инвалидация Admin sessions при
   recovery/deactivation, предупреждение об ACTIVE займах, общий limiter) — реализовано и
   покрыто тестами FEAT-04 выше; отмеченная в handoff «инвалидация staff sessions — условие
   FEAT-04» закрыта.
5. FEAT-01-HANDOFF.md:136-139 staff session contract совпадает с реализацией; расхождений в
   самом контракте нет. FEAT-01-HANDOFF.md:95-99 (settings patch) также уже присутствуют в
   базе (см. п.2).

## Риски / ограничения / стыки

1. Реальный Valkey/Docker недоступен; limiter проверен с существующим `FakeRateLimiter` и
   middleware-контрактом (включая 429/Retry-After, 503 fail-closed, marker). Compose/Valkey и
   Playwright остаются открытыми для общего стенда.
2. Интеграция: ведущий должен сохранить `unfold.apps.BasicAppConfig` +
   `accounts.admin_config.ProtectedAdminConfig` (или `config.admin_config.*` с
   `default_site="accounts.admin_site.ProtectedAdminSite"`) и session settings выше;
   `tests/feat04/staff_settings.py` подтверждает patch. Без `SESSION_COOKIE_*` настроек
   Django будет использовать другую cookie, и контракт cookie не выполнится.
3. Тесты/срезы B/C, использующие `client.force_login(...)` для `/admin/`, должны быть
   адаптированы к реальной защищённой сессии (`library_admin_auth_version` обязателен; строгий
   отказ без него — намеренный контракт, см.
   `test_tampered_session_without_accepted_auth_version_cannot_use_admin`). Вход в Admin — только
   через `/admin/login/`.
4. Другие admin-срезы (catalog/circulation/audit) должны сами запрещать
   `has_delete_permission`/мутации AuditEvent и применять audit read scope; наш site убирает
   `delete_selected` глобально, но не подменяет их ModelAdmin-проверки.
5. Браузерный контур Admin/HTTPS/Playwright и реальные Valkey-проверки — интегратор/QA на
   собранном SHA.
