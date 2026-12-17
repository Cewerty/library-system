# FEAT-04 · Handoff Agent A (staff-auth)

- Task ID: FEAT-04 (Agent A · Staff Auth и аккаунты)
- Ветка: `task/feat-04-staff-auth`
- База: `573fa2c2dc8bec948a3a96270ec356e1ae2344a2`
- Дата: 18.12.2026
- Окружение: Windows, Python 3.14.5 (uv), Django 6.1.4, django-unfold 0.112.0; PostgreSQL 18 на
  `127.0.0.1:55440`, тестовая БД `library_test_feat04_staff`; Docker/Valkey недоступны.
- Примечание: сессия агента прерывалась сетевым сбоем; финальные проверки и коммит handoff
  подтверждены ведущим интегратором на сохранённых файлах агента.

## Файлы (только разрешённая зона)

- `accounts/admin_site.py` — `ProtectedAdminSite(UnfoldAdminSite)`, `resolve_admin_staff_user`,
  `role_for_user_id`, константы admin session.
- `accounts/admin_config.py` — `ProtectedAdminConfig(AdminConfig)` с
  `default_site = "accounts.admin_site.ProtectedAdminSite"`.
- `accounts/admin.py` — Unfold-регистрации `User`, `UserRole`, `RefreshSession`, `RecoveryCode`
  на `django.contrib.admin.site`; отключены add/change/delete/actions/password routes;
  сервисные действия роли/деактивации/реактивации и выдача recovery-кода.
- `accounts/templates/accounts/staff/` — `admin_login.html`, `admin_recovery_form.html`,
  `admin_recovery_result.html`, `admin_user_change.html`, `admin_user_deactivate.html`.
- `web/staff_accounts.py` — композитный read query активных займов для предупреждения при
  деактивации (accounts не импортирует catalog/circulation).
- `tests/test_feat04_staff_auth.py` — 11 тестов auth/session/limiter/CSRF/logout/revocation.
- `tests/test_feat04_staff_accounts.py` — 4 теста ролей/lifecycle/recovery/read-only профиля.
- `tests/test_feat04_staff_routes.py` — 10 негативных тестов прямых маршрутов/секретов/сессий.
- `tests/feat04/staff_helper.py`, `tests/feat04/staff_settings.py`, `tests/feat04/staff_urls.py`,
  `tests/feat04/__init__.py`.
- Миграций нет; config/settings, config/urls, tests/qa, lockfiles, CI, docs не изменялись.

## Подключение AdminSite (patch ведущего интегратора)

Django разрешает `django.contrib.admin.site` в защищённый Unfold AdminSite так:

```python
INSTALLED_APPS = [
    "unfold.apps.BasicAppConfig",  # вместо "unfold": иначе DefaultAppConfig.ready() перезапишет admin.site
    "accounts.admin_config.ProtectedAdminConfig",  # вместо "django.contrib.admin"
    # ... остальные приложения без изменений
]
SESSION_COOKIE_NAME = "__Secure-library_admin_session"
SESSION_COOKIE_PATH = "/admin/"
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_SAVE_EVERY_REQUEST = True
SESSION_COOKIE_DOMAIN = None
```

`config/urls.py` остаётся `path("admin/", admin.site.urls)`.

## Контракт / эндпоинты (namespace `admin`)

- `admin:login` (`/admin/login/`): GET/POST через `get_identity_adapter()`; POST требует метку
  `AuthAttemptRateLimitMiddleware` (`kind="login"`), иначе 503 до проверки; общий generic отказ;
  cookie `__Secure-library_admin_session` host-only `Path=/admin/` HttpOnly Secure Lax 8ч;
  сохраняет `library_admin_auth_version = user.auth_version`; safe `next`; без Token Service/JWT.
- `admin:logout` (`/admin/logout/`): только POST + CSRF, независимый выход, редирект на login.
- `admin:password_change` / `admin:password_change_done` и
  `admin:accounts_user_password_change`: 403 для всех, включая superuser.
- `admin:accounts_user_changelist` / change (`/admin/accounts/user/…`): только admin-роль +
  Django permission; read-only профиль/флаги; POST change/add/delete/actions запрещены;
  `is_staff`, `groups`, `user_permissions`, пароль не редактируются.
- `admin:accounts_user_recovery_code` (`/admin/accounts/user/recovery-code/`): GET форма/POST
  выдача через `issue_recovery_code`; librarian только читатель, admin любой; успех — HTML с
  кодом только после POST, `Cache-Control: no-store`, без URL/flash/audit/логов.
- `admin:accounts_user_assign_role` (POST) — `DjangoUserAccessService.assign_role`;
  `admin:accounts_user_deactivate` (GET подтверждение с предупреждением об ACTIVE-займах / POST
  `confirm=yes`) — `deactivate_user`; `admin:accounts_user_reactivate` (POST) — `reactivate_user`.
  Всё только admin-роль + permissions, CSRF, аудит через сервисы.
- `admin:accounts_userrole_*`, `admin:accounts_refreshsession_*`,
  `admin:accounts_recoverycode_*`: admin-only read-only; `Group` снят с регистрации.
- `ProtectedAdminSite.has_permission` и `admin_view` проверяют на каждом запросе: Django session
  auth hash, сохранённый `auth_version` == текущей, `is_active`, `is_staff`, текущую
  `UserRole` (librarian/admin), совпадение `request.user`. Невалидная/отозванная сессия
  очищается (`flush`) и запрос уходит на login с общим сообщением ADR-0019. `GET` не мутирует.

## Матрица AC/INV → проверки

| Критерий | Проверки (фактически пройдены) |
|---|---|
| AC-ADMIN-01 / AC-AUTH-02 (Admin contour) | `test_admin_login_uses_identity_port_sets_cookie_contract_and_no_jwt`, `test_admin_login_generic_failure_never_creates_session`, `test_admin_login_429_retry_after_and_503_fail_closed_without_session`, `test_admin_login_csrf_required_and_invalid_csrf_spends_attempt_before_view`, `test_admin_login_safe_next_and_post_logout_csrf`, `test_registrations_and_admin_config_are_on_default_admin_site` |
| AC-AUTH-04 / contour isolation | `test_admin_and_jwt_contours_are_isolated_and_logouts_independent`, `test_admin_session_checks_role_flag_version_and_password_drift`, `test_admin_operation_requires_actual_django_permission`, `test_direct_route_for_reader_force_session_is_denied` |
| AC-AUTH-06 / AC-AUTH-07 / ADR-0012/0013 | `test_admin_session_revoked_by_recovery_deactivation_and_not_restored`, `test_admin_login_race_changed_auth_version_rejected`, `test_admin_assign_role_deactivate_reactivate_through_services_with_audit` |
| FR-ADMIN-01 / FR-AUTH-03 / Q5 | `test_librarian_cannot_list_edit_promote_or_deactivate_users`, `test_recovery_code_issuance_form_permissions_no_store_and_no_secret_leaks`, `test_admin_user_role_change_page_shows_readonly_profile_and_actions` |
| Прямые маршруты / запреты / CSRF | `test_direct_password_change_routes_are_disabled_even_for_superuser`, `test_direct_user_add_change_delete_and_sensitive_fields_are_blocked`, `test_direct_userrole_editing_add_delete_and_delete_selected_blocked`, `test_group_and_auth_user_password_admin_routes_are_unavailable_even_superuser`, `test_account_mutations_require_csrf_via_direct_post`, `test_tampered_session_without_accepted_auth_version_cannot_use_admin` |
| AC-UI-01 (admin login/accounts) | Unfold login/change templates, semantic labels, alerts, CSRF, no-store; браузерная проверка — на интеграционном стенде |

## Фактические команды и результаты

| Команда | Результат |
|---|---|
| `.venv/Scripts/python.exe -m pytest tests/test_feat04_staff_auth.py tests/test_feat04_staff_accounts.py tests/test_feat04_staff_routes.py -q --tb=short` | **25 passed** (24.39s) на PostgreSQL 18 |
| `.venv/Scripts/ruff.exe check ...` (10 файлов зоны) | `All checks passed!` |
| `.venv/Scripts/ruff.exe format --check ...` | `10 files already formatted` |
| `.venv/Scripts/python.exe -m pyright` | `0 errors, 0 warnings, 0 informations` |
| `.venv/Scripts/python.exe manage.py check --settings=config.settings.test` | 0 ошибок, 15 существующих `models.W045` |
| `.venv/Scripts/python.exe manage.py makemigrations --check --dry-run --settings=config.settings.test` | `No changes detected` (schema не менялась) |

## Риски / ограничения / стыки

1. Реальный Valkey/Docker недоступен; limiter проверен с существующим `FakeRateLimiter` и
   middleware-контрактом. Compose/Valkey-прогон остаётся открытым для общего стенда.
2. Интеграция: ведущий должен переключить `INSTALLED_APPS` на
   `unfold.apps.BasicAppConfig` + `accounts.admin_config.ProtectedAdminConfig` и session
   settings (см. выше). `tests/feat04/staff_settings.py` подтверждает этот патч.
3. B/C-тесты, использующие `force_login` без `library_admin_auth_version`, должны быть
   адаптированы к реальной защищённой сессии (строгий отказ без принятой версии — намеренный
   контракт; см. `test_tampered_session_without_accepted_auth_version_cannot_use_admin`).
4. Браузерный контур Admin/HTTPS и Playwright — ведущий интегратор на собранном SHA.
