# FEAT-04 · Итоговый handoff и матрица доказательств

- Task ID: FEAT-04 (Admin и экраны библиотекаря), интегратор/ведущий OpenCode
- База волны: `573fa2c2dc8bec948a3a96270ec356e1ae2344a2` (`integration/mvp`)
- Ветка сведения: `task/feat-04`, worktree `E:/library-worktrees/feat-04`
- Код-кандидат (проверен полным gate и ревью): `32c7e7122b57e28c257a51965e029524670c9693`; этот handoff добавлен отдельным doc-only коммитом, финальный HEAD ветки — коммит с этим файлом (`git -C E:/library-worktrees/feat-04 log -1 --format=%H`).
- Входные ветки: `task/feat-04-staff-auth` @ `982e22259d84c63db3be52dbb957eb21e7494d2f`, `task/feat-04-catalog-audit` @ `5959341aab63d610609a08bc3861f0076998ddf3`, `task/feat-04-circulation` @ `ea6ffae59de8064e19bb1543861750e48b713d59`.
- Дата: 18.12.2026. Окружение: Windows, Python 3.14.5 (uv, lockfile), Django 6.1.4, django-unfold 0.112.0, Node 24.15, Chrome/Playwright; локальный изолированный PostgreSQL 18.1 на `127.0.0.1:55440` (ICU `ru-RU`), отдельные тестовые БД на каждый worktree. Docker CLI и реальный Valkey на хосте недоступны.
- Канонический checkout `E:/library-system` и `tests/qa/` не изменялись; push/PR/merge в `integration/mvp`/`main` не выполнялись.

## Изменённые файлы

- `accounts/admin_config.py`, `accounts/admin_site.py`, `accounts/admin.py`, `accounts/templates/accounts/staff/**` — защищённый Unfold AdminSite, staff session/login/logout, read-only User/UserRole/RefreshSession/RecoveryCode, сервисные роли/деактивация/реактивация, выдача recovery-кода, запреты прямых маршрутов и пароля.
- `catalog/admin.py`, `catalog/admin_common.py`, `catalog/admin_references.py`, `catalog/admin_books.py`, `catalog/templates/admin/catalog/change_form.html` — Unfold-регистрации Author/Category/Book/BookCopy, сохранение только через `LocalCatalogService`, архив/восстановление и статус через guarded services, запрет hard delete/delete_selected.
- `audit/admin.py`, `audit/templates/admin/audit/auditevent/change_list.html` — read-only AuditEvent, scoped list/detail через `audit.queries`, фильтры внутри scope, запрет мутаций даже superuser.
- `circulation/admin.py`, `circulation/admin_forms.py`, `circulation/templates/admin/circulation/**` — read-only LoanAdmin, поиск читателя, активные/просроченные займы, выдача (+14 дней в зоне клуба), возврат с UUID идемпотентности, потеря, отмена, компенсация возврата.
- `web/staff_accounts.py` — композитный read query активных займов для предупреждения при деактивации (без импорта accounts→circulation).
- `web/staff_catalog.py` — композитные обёртки guarded-вызовов `CirculationService` для catalog Admin (без импорта catalog→circulation; без собственных предметных правил/транзакций).
- `web/catalog_views.py`, `web/urls.py`, `config/urls.py` — исправление контура публичного каталога: archived visibility только по JWT (`get_request_jwt_user`), а не по Django staff session; namespace `catalog` вынесен на корневой `/catalog/` (ранее реальный `config.urls` давал 500 из-за `web:catalog` vs `catalog:*`).
- `config/settings/base.py` — `unfold.apps.BasicAppConfig` + `accounts.admin_config.ProtectedAdminConfig`, session-cookie контур Admin, `UNFOLD["ACCOUNT"]["navigation"]` без нерабочей ссылки смены пароля.
- `circulation/services.py` — bugfix AC-CAT-08: no-op восстановление уже неархивного экземпляра с ACTIVE-займом не отклоняется; archive и реальный restore сохраняют ACTIVE guard.
- `tests/test_feat04_staff_*.py`, `tests/test_feat04_catalog_admin.py`, `tests/test_feat04_audit_admin.py`, `tests/test_feat04_loans_*.py`, `tests/test_feat04_integration_admin_ui.py`, `tests/feat04/**`, `tests/test_feat02_catalog_views.py` (JWT-клиенты для архива и негатив staff-session-only).
- `tests/feat04/e2e/**` — ручной HTTPS/Playwright harness с `README.md`; в CI/justfile не подключён.
- Миграций нет; модели и lockfiles не менялись.

## Ключевые контракты и маршруты

- `INSTALLED_APPS`: `"unfold.apps.BasicAppConfig"` и `"accounts.admin_config.ProtectedAdminConfig"` (`default_site = "accounts.admin_site.ProtectedAdminSite"`); `config/urls.py`: `path("admin/", admin.site.urls)`, `path("catalog/", include("web.catalog_urls"))`.
- Session/cookie Admin: `SESSION_ENGINE=db`, `__Secure-library_admin_session`, host-only, `Path=/admin/`, `Secure`, `HttpOnly`, `SameSite=Lax`, 8ч rolling (`SESSION_COOKIE_AGE=28800`, `SESSION_SAVE_EVERY_REQUEST=True`). JWT-контур использует отдельные cookies; staff session не аутентифицирует обычные routes; JWT не открывает Admin.
- `/admin/login/` — `get_identity_adapter()`, без TokenService/JWT, общий Valkey bucket с `/auth/login/` через `AuthAttemptRateLimitMiddleware` до CSRF/Argon2id, generic failure, 429/Retry-After, 503 fail-closed при недоступности limiter/недоверенном IP/отсутствии отметки middleware; при login сохраняется `admin_auth_version`. `/admin/logout/` — только POST+CSRF, независим от JWT.
- Admin-роли и сервисы: `admin:accounts_user_recovery_code` (POST выдача кода, librarian→reader, admin→any, `no-store`, без URL/flash/логов/аудита), `admin:accounts_user_assign_role`, `admin:accounts_user_deactivate` (GET подтверждение + предупреждение об ACTIVE-займах / POST), `admin:accounts_user_reactivate`; всё через `DjangoUserAccessService`/`issue_recovery_code` и аудит.
- Каталог/аудит: регистрации `admin:catalog_{author,category,book,bookcopy}_*`, custom POST `<object_id>/archive|restore/`, `bookcopy/<id>/status/`; `admin:audit_auditevent_*` read-only со scope `audit.queries`.
- Займы: регистрация `admin:circulation_loan_*`; staff-экраны `/admin/circulation/loan/issue/`, `reader-lookup/`, `active/`, `overdue/`, `return/<id>/`, `lost/<id>/`, `cancel/<id>/`, `reverse-return/<id>/`; доступность/статусы меняются только через `CirculationService`.

## Матрица AC/INV/NFR → доказательства

| Критерий | Проверки и результат |
|---|---|
| AC-ADMIN-01 / FR-ADMIN-01 | `tests/test_feat04_staff_auth.py`, `test_feat04_staff_accounts.py`, `test_feat04_staff_routes.py` (25 passed): IdentityPort login, cookie contract, 429/503, CSRF, logout, contour isolation, revocation, drift, recovery code, direct routes/password/UserRole/Group/superuser. `test_feat04_catalog_admin.py` (16 с audit): service-backed CRUD, single audit, archive/restore/status guards, no delete/delete_selected. `test_feat04_loans_access.py` и flows: permissions/CSRF/read-only Loan/inlines, availability, return idempotency. |
| AC-UI-01 / FR-UI-01 | Интеграционные шаблоны Unfold/circulation/catalog с semantic labels, alerts, table caption/scope, focus, empty/error/success; `tests/test_fnd04_ui.py`, `tests/feat04/e2e` HTTPS-сценарий (Chrome, реальный Django/PostgreSQL, cookie flags, CSRF-less POST 403, viewport 390 без overflow, visible focus); `just playwright` smoke 6 passed. |
| AC-AUTH-02/04/06/07 | Staff login использует общий limiter (middleware) и тот же IdentityPort; shared bucket/429/503/CSRF проверены `test_feat04_staff_auth.py` (включая invalid CSRF → расход попытки → 429 на следующем POST с pair limit 1); JWT/Admin contours изолированы; recovery/deactivation инвалидируют admin sessions (`password`/session auth hash + `auth_version`), reactivation не восстанавливает; деактивация с ACTIVE-займом показывает предупреждение и сохраняет займы; recovery-код без секретов в URL/логах/flash/аудите. |
| AC-CAT-07/08 / INV-15/17 | `test_feat04_catalog_admin.py`: BookCopy transitions только через `CirculationService` (FSM/ACTIVE guard/WRITTEN_OFF), archived Author/Category исключены из селектов (кроме текущих связей), повтор archive/restore без второго аудита, hard delete запрещён superuser. Найден и исправлен дефект base: no-op restore активного экземпляра с ACTIVE-займом теперь успешен без мутации/аудита (`circulation/services.py`), закрыт интеграционным сценарием. |
| AC-CAT-01/02/INV-23 | `test_feat04_integration_admin_ui.py`: книга+2 экземпляра через Admin, доступность 2→1→2 в публичном каталоге; archived visibility теперь только по JWT (librarian/admin), staff-session-only не открывает архив (FEAT-02 тесты обновлены, новый integration test). |
| AC-CIRC-01..14 (админ-контур) | `test_feat04_loans_flows.py`, `test_feat04_loans_actions.py`, `test_feat04_loans_access.py` (19 passed в срезе, плюс интеграционный сквозной сценарий): +14 дней в `Asia/Yekaterinburg` и редактирование, отказ deactivated/overdue/unavailable, ACTIVE-просрочка на границе даты клуба, несколько активных займов, return OK/DAMAGED, UUID replay/конфликт, lost, cancel/reason, reverse-return/reason/DAMAGED→OK, история и аудит. |
| AC-AUDIT-01..04 / INV-21 | `test_feat04_audit_admin.py` (4 passed): scope до фильтров/счётчиков/пагинации/загрузки по ID, одинаковые timestamps, подмена параметров/прямой URL, read-only/запрет add/change/delete/bulk даже superuser; все мутации каталога/займов создают ровно одно соответствующее событие через сервисы; интеграционный сценарий проверяет librarian vs admin scope и отсутствие доступа к accounts-событию. |
| QA-NFR-01/02/03/05 (локальная часть) | PostgreSQL 18 integration/race/rollback/idempotency тесты; полный pytest 302 passed, 2 deselected; coverage 88.50% с ветвлениями (порог 80%); `just check` и `just security` exit 0; Playwright smoke 6 passed; ручной HTTPS browser scenario. Реальный Valkey/Compose и QA-01 полный gate остаются открытыми (см. ниже). |
| INV-07/16, границы импортов | `test_fnd03_queries_boundaries.py` и интеграционные прогоны: `accounts` не импортирует catalog/circulation, `catalog` не импортирует circulation, `audit` не импортирует application services; `web` без моделей/миграций. |

## Фактические команды и результаты (кандидат `32c7e71`)

| Команда | Результат |
|---|---|
| `uv sync --locked` (worktree интеграции) | successfully checked/installed from lockfile (exit 0) |
| `npm ci` | 42 packages, 0 vulnerabilities |
| `pytest -k "not real_valkey" --cov=accounts --cov=catalog --cov=circulation --cov=audit --cov=config --cov=web --cov-branch --cov-report=term-missing` | **302 passed, 2 deselected**; **88.50%** branch coverage (required 80%) |
| Целевые срезы до сведения | staff-auth 25 passed; catalog-audit 16 passed; circulation 19 passed (PostgreSQL 18) |
| `just check` | **EXIT=0**: ruff check/format, Pyright strict 0 errors, `tsc --noEmit`, `manage.py check` (15 существующих W045 RawSQL), `makemigrations --check --dry-run` No changes, Vite/Tailwind build |
| `just security` | **EXIT=0**: gitleaks, pip-audit 0 известных уязвимостей, npm audit 0, actionlint, zizmor 0 findings |
| `just playwright` (PLAYWRIGHT_EXECUTABLE_PATH=Chrome) | **6 passed** (FND-04 UI smoke) |
| `node tests/feat04/e2e/admin_scenario.cjs` (реальный Django/PostgreSQL/HTTPS, Chrome) | `ok: true`; `__Secure-library_admin_session` path `/admin/`, secure, httpOnly, SameSite Lax, host-only 127.0.0.1; availability `2 -> 1 -> 2`; `loan.issued`/`loan.returned`; CSRF-less POST `403`; viewport 390/390 без overflow |
| `git diff --check` | clean |

### Не выполнялось / ограничения окружения

- `docker compose up/build`, `just compose-up`, `just compose migrate`, `docker compose ... just test` — **Docker CLI отсутствует** на машине (`docker` не распознан). Чистые миграции проверены локальным PostgreSQL 18.1 через pytest-django и dev-БД; Compose-прогон не выполнялся.
- Реальный Valkey: 2 теста исключены `-k "not real_valkey"` — `tests/test_infra.py::test_real_valkey_92_connection_with_resp2`, `tests/test_fnd03_rate_limiter.py::test_real_valkey_adapter_language_atomicity_and_fail_closed`; multi-process/concurrency/restart/AOF/noeviction/fail-closed на реальном Valkey не выполнялись. В pytest использованы существующие `FakeRateLimiter`/middleware-тесты; E2E harness также использует `FakeRateLimiter` (задокументировано в `tests/feat04/e2e/README.md`).
- GitHub Actions workflow не запускался; CI-прогон остаётся для INT-01/QA-01.
- Полноценный Playwright сценарий с БД/HTTPS — ручной локальный harness; в `playwright.config.ts`/`justfile`/CI он не подключён (чтобы не менять зоны Foundation/CI без владельца).

## Независимое ревью

- Ревьюер в отдельной read-only сессии проверил кандидат `87908e5` в порядке: изоляция JWT/Admin и fail-closed, permissions/прямые URL, отсутствие обхода сервисов, аудит и сквозной сценарий SPEC §2.
- Findings и исправления (закоммичены в `32c7e71`):
  1. **High** `web/catalog_views.py`: archived visibility по Django session → исправлено на JWT-only (`get_request_jwt_user`), добавлены FEAT-02/integration тесты (JWT librarian видит архив, staff-session-only — нет).
  2. **Medium** E2E harness не был подключён к CI/Playwright и использовал dev DB → явно оформлен как ручной локальный harness с README, переносимым выбором браузера; не выдаётся за CI evidence.
  3. **Low** скрыта нерабочая ссылка смены пароля в Unfold account menu через `UNFOLD["ACCOUNT"]["navigation"]`; ссылка «К пользователю» в результате recovery-кода скрыта для librarian (`can_view_target_user`).
  4. Minor тесты усилены (CSRF на hard-delete, 429 после invalid CSRF для `/admin/login/`, `hidden.entity_id`, `SESSION_SAVE_EVERY_REQUEST=True`).
- Повторная read-only проверка на `32c7e71` подтвердила: все findings закрыты, новых blocker/high нет. Остаточное non-blocking замечание: ссылка «К пользователю» для admin-роли теоретически может дать 403 при ручном дрейфе Django permissions (defense-in-depth сохраняется); это не librarian dead-link.

## FEAT-01 handoff — сверка и расхождения

- `web/urls.py` уже содержит `accounts.urls` и `web.account_urls` (FEAT-01 handoff считал патч ожидающим); `config/settings/base.py`/`config/env.py` уже содержат middleware/JWT/CSRF/validators патч. Q5 (запрет прямой смены пароля в Admin) закрыт FEAT-04.
- Дополнительно найден и исправлен интеграционный дефект базовой ветки: каталог был вложен под `web` namespace, а шаблоны/`web/catalog_views.py` использовали `catalog:*`; перенос include в `config/urls.py` восстановил `/catalog/` на реальном URLConf. Требует ретроспективного согласования Foundation/владельца URL.

## Риски, открытые вопросы и следующий шаг

1. **Владельцы/Foundation:** **подтверждено владельцем 18.12.2026.** Приняты оба интеграционных изменения вне исходных write-zone: перенос `/catalog/` include в `config/urls.py` (namespace `catalog:*`) и bugfix AC-CAT-08 в `circulation/services.py` (повторный restore уже активного экземпляра с ACTIVE-займом — успешный no-op без мутации/аудита; archive и реальный restore guard сохраняют). Изменения минимальны и покрыты тестами.
2. **Архитектурное примечание:** `accounts/admin.py` лениво вызывает `web.staff_accounts` (read query), `catalog/admin_*.py` импортирует `web.staff_catalog` (тонкие обёртки над `CirculationService` с переводом ошибок). Статические границы импортов соблюдены; `web` не содержит моделей/предметных правил/транзакций. Если владелец считает импорт `web` из app-слоя недопустимым, потребуется согласованный composition-патч.
3. **Recovery-код permissions:** **подтверждено владельцем 18.12.2026 — вариант A.** Доступ к выдаче recovery-кода определяется staff session + актуальной `UserRole` (`librarian`/`admin`) + серверной проверкой `issue_recovery_code`; дополнительный Django-модельный permission `accounts.*` не требуется и не добавляется. Django permissions остаются инфраструктурным слоем стандартных Admin-экранов и синхронизируются из `UserRole` по ADR-0018, чтобы RBAC не размывался по нескольким источникам. Если позже потребуется отдельный deny-флаг по permissions — это отдельное решение с изменением карты ролей и тестов.
4. **Valkey/Compose/CI:** реальный Valkey и Compose-прогон обязательны для INT-01/QA-01; Docker на Windows-хосте недоступен. Полный Playwright E2E с БД для CI требует согласованного стенда (harness сейчас ручной).
5. **Следующий шаг:** финальная приёмка ветки `task/feat-04` интегратором (владельцы Foundation/Circulation подтверждают п.1), затем INT-01: сведение в `integration/mvp` с чистой PostgreSQL-миграцией, реальным Valkey/Compose, CI и независимым прогоном QA-01. Слияние в `integration/mvp`/`main`, push и PR — только по решению владельца.
