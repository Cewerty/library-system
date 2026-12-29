# FEAT-04 · Handoff Agent C (выдача, возврат и экраны библиотекаря)

- Task ID: FEAT-04 (Agent C · circulation staff admin)
- Ветка: `task/feat-04-circulation`
- База: `573fa2c2dc8bec948a3a96270ec356e1ae2344a2`
- Head: коммит, содержащий этот файл (`git -C E:/library-worktrees/feat-04-circulation log -1 --format=%H`)
- Дата: 18.12.2026
- Окружение: Windows, Python 3.14.5 (uv), Django 6.1.4, django-unfold 0.112.0; локальная
  PostgreSQL 18 на `127.0.0.1:55440`, отдельная тестовая БД `library_test_feat04_circulation`;
  Docker и реальный Valkey недоступны и для этого среза не требовались.

## Файлы (только разрешённая зона)

- `circulation/admin.py` — `LoanAdmin` (Unfold `ModelAdmin`) на `django.contrib.admin.site`,
  read-only администрирование `Loan`, защищённые staff views и маршруты.
- `circulation/admin_forms.py` — `IssueLoanForm`, `ReturnLoanForm`, `ReasonForm`,
  `ReaderLookupForm`, `available_copies()` (только список выбора для формы; сервис —
  авторитетная проверка доступности).
- `circulation/templates/admin/circulation/`:
  - `base.html` — общая обёртка над `admin/base_site.html` (Unfold), навигация, доступность,
    адаптивная таблица, видимый focus;
  - `loan/issue.html`, `loan/reader_lookup.html`, `loan/loans_active.html`,
    `loan/loans_overdue.html`, `loan/_loans_table.html`, `loan/return.html`,
    `loan/confirm_lost.html`, `loan/reason_form.html`, `loan/change_form.html`,
    `loan/change_list.html`.
- `tests/test_feat04_loans_access.py` — права/роли/аноним/читатель, CSRF, GET без мутаций,
    read-only ModelAdmin, запрет прямого save/add/delete/superuser/inlines.
- `tests/test_feat04_loans_flows.py` — выдача (+14 дней в зоне клуба, редактирование,
    доступность 2→1→2), отказы выдачи, возврат OK/DAMAGED, идемпотентность возврата.
- `tests/test_feat04_loans_actions.py` — потеря, отмена, компенсация возврата, списки
    активных/просроченных, поиск читателя, пустые состояния, границы дат.
- `tests/feat04/loans_helpers.py` — локальные helpers (`loans_`); `tests/feat04/__init__.py`
    намеренно не создавался, чтобы не выходить за префикс write-zone (namespace package
    работает; интегратор может добавить общий файл при сведении).
- Миграций нет. Защищённые зоны (`accounts`, `catalog`, `audit`, `config`, `web`, `justfile`,
  lockfiles, compose, CI, канонические docs, `tests/qa/`) не изменялись. Новых зависимостей нет.

## Регистрация Admin и защита модели

- Регистрация: `@admin.register(Loan)` → `circulation.admin.LoanAdmin` на
  `django.contrib.admin.site` (стандартный `admin.site`, без создания своего `AdminSite`).
- `LoanAdmin` наследует `unfold.admin.ModelAdmin`.
- `has_add_permission`, `has_change_permission`, `has_delete_permission` всегда `False`
  (включая superuser); `save_model`, `delete_model`, `delete_queryset`, `save_formset`
  поднимают `PermissionDenied`. Inlines отсутствуют. `actions = None`.
- Все поля `Loan` в карточке read-only через `fields/readonly_fields`; кнопки сохранения нет.
  `id`, `copy_display` (книга + инв. номер), `reader_display` (логин + ФИО), `issued_at`,
  `due_date`, `status`, `closed_at`, `cancellation_reason` только для чтения.
- `has_module_permission`/`has_view_permission` требуют активного staff, permission
  `circulation.view_loan` и текущей роли `librarian`/`admin` в `accounts.UserRole`
  (defense-in-depth против рассинхронизированных прав).
- `ReturnIdempotencyRecord` отдельно в Admin не регистрировался (вне обязательного объёма
  среза; история займа и аудит доступны через штатные механизмы).

## Защищённые staff-экраны и URL (на `admin.site`, namespace `admin`)

Все views обёрнуты в `admin_site.admin_view` + `csrf_protect` + `require_http_methods(["GET", "POST"])`.
На каждом запросе проверяются `request.user.has_perm(...)` и текущая роль `UserRole`
(`librarian`/`admin`) через `circulation.permissions.require_operator`. GET не мутирует;
мутации выполняются только POST. Контролируемые ошибки `CirculationError` отображаются
сообщениями формы без stack trace.

| Метод | Путь | URL name | Permission / роль | Назначение и контракт |
|---|---|---|---|---|
| GET, POST | `/admin/circulation/loan/issue/` | `admin:circulation_loan_issue` | `circulation.add_loan` + librarian/admin | Форма выдачи: `reader_username`, `copy` (только доступные экземпляры), `due_date` (initial `default_due_date()`, ISO `YYYY-MM-DD`, редактируемая). POST → `CirculationService.issue_loan(actor, reader_id=..., copy_id=..., due_date=..., correlation_id=uuid4())`. Успех 302 на карточку займа + success message; ошибки формы/валидации 400, конфликты (деактивирован, просрочка) 409. |
| GET | `/admin/circulation/loan/reader-lookup/` | `admin:circulation_loan_reader_lookup` | `circulation.view_loan` + librarian/admin | GET `?username=...` → `reader_by_username(actor, username)`; показывает ФИО, факультет, группу только найденного читателя. Нет полей номера/скана/фото документа. Неизвестный логин — контролируемая ошибка формы (200). POST → 405. |
| GET | `/admin/circulation/loan/active/` | `admin:circulation_loan_active` | `circulation.view_loan` + librarian/admin | `active_loans(actor)`; таблица всех ACTIVE с отметкой просрочки по локальной дате клуба, ссылками на действия, empty state «Активных займов нет.». POST → 405. |
| GET | `/admin/circulation/loan/overdue/` | `admin:circulation_loan_overdue` | `circulation.view_loan` + librarian/admin | `overdue_loans(actor)`; только ACTIVE с `due_date < сегодня в Asia/Yekaterinburg`, empty state «Просроченных займов нет.». POST → 405. |
| GET, POST | `/admin/circulation/loan/return/<int:loan_id>/` | `admin:circulation_loan_return` | `circulation.change_loan` + librarian/admin | GET генерирует `uuid4()` в hidden `idempotency_key`; `copy_status` ∈ OK/DAMAGED. POST → `return_loan(actor, loan_id=..., copy_status=..., idempotency_key=..., correlation_id=uuid4())`. Повтор с тем же UUID/параметрами → 302 + info message «Повтор возврата…», без мутации/аудита. Тот же UUID с другими параметрами/займом → 409. Новый ключ для закрытого займа → 409. Ошибки формы 400. |
| GET, POST | `/admin/circulation/loan/lost/<int:loan_id>/` | `admin:circulation_loan_lost` | `circulation.change_loan` + librarian/admin | GET — подтверждение; POST → `mark_loan_lost(actor, loan_id=..., correlation_id=uuid4())`. Успех 302; конфликт 409. |
| GET, POST | `/admin/circulation/loan/cancel/<int:loan_id>/` | `admin:circulation_loan_cancel` | `circulation.change_loan` + librarian/admin | Форма `ReasonForm` (непустая причина обязательна). POST → `cancel_loan(actor, loan_id=..., reason=trimmed, correlation_id=uuid4())`. Успех 302, пустая причина 400, конфликт 409. |
| GET, POST | `/admin/circulation/loan/reverse-return/<int:loan_id>/` | `admin:circulation_loan_reverse_return` | `circulation.change_loan` + librarian/admin | Форма `ReasonForm` (непустая причина обязательна). POST → `reverse_return(actor, loan_id=..., reason=trimmed, correlation_id=uuid4())`. Успех 302, пустая причина 400, запрет/конфликт 409. |
| GET | `/admin/circulation/loan/` | `admin:circulation_loan_changelist` | view_loan + роль | Read-only changelist с навигацией на staff-экраны; добавить/изменить/удалить напрямую нельзя. |
| GET | `/admin/circulation/loan/<int:loan_id>/change/` | `admin:circulation_loan_change` | view_loan + роль | Read-only карточка + ссылки на возврат/потерю/отмену/компенсацию. POST change → 403. |
| GET/POST | `/admin/circulation/loan/add/`, `.../<id>/delete/` | стандартные admin | — | Всегда 403 (`has_add/delete_permission=False`). |

### Формы

- `IssueLoanForm`: `reader_username` (trim, обязателен), `copy` (`TypedChoiceField`,
  coerce int, только `available_copies()`: неархивная книга/экземпляр, OK, нет ACTIVE-займа;
  сервис всё равно перепроверяет), `due_date` (`DateInput(format="%Y-%m-%d", type="date")`).
- `ReturnLoanForm`: `copy_status` (`RadioSelect` OK/DAMAGED), `idempotency_key`
  (`UUIDField`, hidden). Ключ сохраняется при ошибке формы; несколько GET дают разные ключи.
- `ReasonForm`: `reason` (Textarea, trim, непустая; ошибка «Причина не может быть пустой.»).
- `ReaderLookupForm`: `username` (GET-поиск, trim).

### Сообщения и статусы

- Успех мутации: 302 PRG на `admin:circulation_loan_change`, сообщение через Django messages
  (отображается Unfold): выдача, возврат (включая `copy_status`), повтор возврата (info),
  потеря, отмена, компенсация.
- Ошибки формы/сервисная валидация/не найденный читатель: 400 с ошибками полей/формы и
  `role="alert"`; конфликты состояния/идемпотентности/деактивированный читатель/просрочка: 409.
- Нет прав/роль: 403 (`PermissionDenied`); аноним/не-staff: штатный redirect `/admin/login/`
  через `admin_site.admin_view`; недопустимый HTTP-метод: 405.

## Матрица AC/INV → проверки → статус

| Критерий | Проверки | Статус / ограничение |
|---|---|---|
| FR-CIRC-01, AC-CIRC-01, AC-CIRC-06, AC-CIRC-08, INV-01/02/04/06/11 | `test_feat04_loans_flows.py::test_issue_default_due_date_plus_14_club_days_and_editable`, `test_issue_multiple_active_loans_allowed_for_same_reader`, `test_issue_rejects_deactivated_reader_and_overdue_boundary` (due_date < today → 400) | Проверено на PostgreSQL: default +14 в Asia/Yekaterinburg, ISO-поле редактируемо, выдача 2→1, несколько активных займов читателя, service-валидация/DB CHECK не менялись. |
| FR-CIRC-02, AC-CIRC-03, AC-CIRC-10, INV-02/03/04/06/14/15 | `test_feat04_loans_flows.py::test_return_ok_and_damaged_availability_and_audit`, `test_return_rejects_unknown_status_and_invalid_key_before_mutation` | Проверено: OK возвращает доступность 2→1→2, DAMAGED недоступен, Loan RETURNED/closed_at, аудит `loan.returned` с copy_status_before/after; иной статус отклоняется формой до сервиса. |
| FR-CIRC-03, AC-CIRC-04, INV-05/21 | `test_feat04_loans_actions.py::test_reader_lookup_lists_boundaries_and_empty_states` | Проверено: due_date == локальная дата сегодня не просрочен, вчера — просрочен; active/overdue списки, исключение RETURNED/LOST/CANCELLED, RBAC, пустые состояния. Фонового обновления нет. |
| FR-CIRC-04, AC-CIRC-05, FR-AUDIT-01 | `test_feat04_loans_actions.py::test_reader_lookup_lists_boundaries_and_empty_states`, `test_feat04_loans_flows.py::test_issue_default_due_date_plus_14_club_days_and_editable` | Проверено: поиск по username (trim/регистр через `reader_by_username`), показ ФИО/факультета/группы, отсутствие полей документа, аудит выдачи фиксирует actor/entity; лишние данные других читателей не выводятся. |
| FR-CIRC-05, AC-CIRC-07, INV-05/10 | `test_feat04_loans_flows.py::test_issue_rejects_deactivated_reader_and_overdue_boundary` | Проверено: ACTIVE просроченный заём блокирует (409), due_date сегодня не блокирует, RETURNED/LOST/CANCELLED не блокируют, деактивированный читатель отклоняется (409), новый Loan/аудит успеха не создаются. |
| FR-CIRC-06, AC-CIRC-09, INV-02/04/05/06/14 | `test_feat04_loans_actions.py::test_mark_lost_flow_lists_and_does_not_block_new_loan` | Проверено: Loan LOST/closed_at, BookCopy LOST, аудит `loan.lost`, исчезновение из active/overdue, повтор 409, потеря не блокирует новый заём. |
| FR-CIRC-07, AC-CIRC-11, INV-01/02/04/06/14/18 | `test_feat04_loans_actions.py::test_cancel_requires_reason_copy_stays_ok_and_available_audit_created` | Проверено: пустая/пробельная причина 400 без мутаций; отмена CANCELLED/closed_at/причина trim, BookCopy OK и доступен, аудит `loan.cancelled` с причиной, issue-аудит не изменён; повтор/RETURNED/LOST → 409. |
| FR-CIRC-08, AC-CIRC-12, INV-19 | `test_feat04_loans_actions.py::test_reverse_return_requires_reason_restores_active_and_ok_including_damaged`, `test_reverse_return_forbidden_after_reissue_archive_lost_written_off` | Проверено: причина обязательна; RETURNED→ACTIVE/closed_at=NULL; BookCopy всегда OK, включая компенсацию возврата DAMAGED, и остаётся недоступным до фактического возврата; аудит `loan.return_reversal` с `closed_at_before`/reason, исходный return-аудит неизменен; запрет после повторной выдачи, архивирования copy/book, LOST/WRITTEN_OFF copy, исходных LOST/CANCELLED/ACTIVE займов. |
| FR-CIRC-09, AC-CIRC-13, INV-20, ADR-0015 | `test_feat04_loans_flows.py::test_return_idempotency_replay_conflict_and_after_compensation`, `test_return_form_reuses_hidden_key_after_form_error_then_succeeds` | Проверено HTTP-уровнем: hidden UUID на GET, тот же UUID при повторной отправке/ошибке формы, последовательный replay без второй мутации/аудита (в т.ч. после компенсации), конфликт того же ключа с другим займом/статусом → 409, новый ключ на RETURNED → 409. Параллельная HTTP-гонка не гонялась здесь — покрыта сервисными PostgreSQL-тестами FEAT-03/FND-03. |
| AC-CIRC-14, INV-14/22 | Сервис/БД ограничения не менялись; все операции идут через `CirculationService` | Сохранено; миграций нет. |
| FR-ADMIN-01, AC-ADMIN-01 | `test_feat04_loans_access.py` (все тесты): аноним/читатель/staff-читатель с устаревшими правами → 302/403, нет мутаций; снятие permission/понижение роли → 403 со следующего запроса; CSRF на всех мутирующих endpoint; read-only Loan Admin, add/change/delete → 403 даже superuser; `save_model/delete_model/save_formset` → `PermissionDenied`; inlines отсутствуют. | Проверено на `admin.site` через реальные URL `/admin/...`; используется штатный `admin_site.admin_view`. Защищённый Unfold AdminSite (staff session cookie `__Secure-library_admin_session`, auth_version, login limiter, logout) подключает ведущий интегратор/Agent staff-auth — в этом срезе тесты входят через Django test client `force_login`. |
| FR-UI-01, AC-UI-01 | Шаблоны: semantic `<form>`, `<label for>`, `fieldset/legend`, `aria-describedby`, `role="alert"`, `<table>` с `<caption>`/`<th scope="col">`, `overflow-x:auto`, visible `:focus-visible`, empty/success/error states, responsive CSS; проверяются наличие labels/полей/таблиц/сообщений в тестах. | Серверные HTML-формы без SPA/HTMX (полная перезагрузка/PRG); визуальная проверка клавиатуры/узкого экрана/Playwright не выполнялась (Docker/браузер не поднимались). |
| FR-AUDIT-01/02, AC-AUDIT-01/02 (контур займов) | Все мутации вызывают `CirculationService` с `actor=request.user`, валидированными параметрами и `correlation_id=uuid4()`; тесты проверяют действия/actor/entity/payload и отсутствие событий при отказах; поле `cancellation_reason`/причины не логируется вне payload сервиса. | Проверено для `loan.issued`, `loan.returned`, `loan.lost`, `loan.cancelled`, `loan.return_reversal`. Read-scope аудита и UI журнала вне этого среза. |

## Фактические команды и результаты

| Команда | Результат |
|---|---|
| `uv sync --locked` | Успешно: создан `.venv`, установлено 70 пакетов из lockfile (на E: заняло ~19м35с из-за full copy вместо hardlink; зависимость не менялась). |
| `.venv/Scripts/python.exe -m pytest tests/test_feat04_loans_access.py tests/test_feat04_loans_flows.py tests/test_feat04_loans_actions.py -q --tb=short` | **19 passed** (последний прогон: 50.63s; ранее 115.78s) на реальной PostgreSQL 18, `config.settings.test`. |
| `.venv/Scripts/python.exe -m pytest tests/test_feat01_role_sync.py tests/test_feat01_recovery_access.py tests/test_fnd03_queries_boundaries.py tests/test_feat03_unit.py -q --tb=short` | **18 passed** (46.44s). |
| `.venv/Scripts/python.exe -m pytest tests/test_feat03_operations.py -q --tb=short` | **22 passed** (27.95s), последовательный запуск. |
| `.venv/Scripts/ruff.exe check circulation/admin.py circulation/admin_forms.py tests/test_feat04_loans_*.py tests/feat04/loans_helpers.py` | `All checks passed!` |
| `.venv/Scripts/ruff.exe format --check ...` (те же файлы) | `6 files already formatted` |
| `.venv/Scripts/pyright.exe` (весь проект) | `0 errors, 0 warnings, 0 informations` (strict). |
| `.venv/Scripts/python.exe manage.py check` | 0 ошибок; 15 существующих предупреждений `models.W045` (RawSQL CHECK в accounts/audit/catalog/circulation), не связанных с изменением. |
| `.venv/Scripts/python.exe manage.py makemigrations --check --dry-run` | `No changes detected`; в выводе есть предупреждение о недоступности dev-БД `library_dev_feat04_circulation` (используется dev settings; pytest работает с `config.settings.test` и тестовой БД; схема не менялась). |
| `git diff --check` | Чисто (новые файлы untracked до коммита; после коммита — clean). |

Примечание: один параллельный запуск двух pytest-процессов с общей `POSTGRES_TEST_DB` дал
`UniqueViolation pg_database_datname_index` (конфликт создания тестовой БД, не дефект кода);
последовательный повтор `test_feat03_operations.py` прошёл 22 passed.

## Риски, ограничения, открытые вопросы

1. **Интеграция с защищённым AdminSite:** `LoanAdmin` и staff-экраны зарегистрированы на
   `django.contrib.admin.site` и используют `admin_site.admin_view`; ведущий интегратор
   подключает защищённый Unfold AdminSite, отдельную staff-session cookie, `auth_version`,
   limiter и logout. В этом срезе они не переопределялись; тесты используют `force_login`
   Django test client, а не реальный браузерный staff cookie-контур.
2. **Valkey/Docker/Playwright:** реальный Valkey/Compose/браузер не запускались; rate limiting
   в этих views не участвует (это не login/registration). Доступность/клавиатура/узкий экран
   проверены статически/HTML-тестами, но не Playwright-прогоном.
3. **Параллельный HTTP double-submit возврата:** последовательный replay и конфликты
   проверены через views; конкурентная PostgreSQL-гонка (`(actor,key)` unique) покрыта
   тестами сервиса FEAT-03/FND-03, здесь не дублировалась.
4. **Статус ответов:** выбран контракт 302 на успех (PRG), 400 на ошибки формы/валидацию,
   409 на конфликты состояния/идемпотентности, 403 на права, 405 на недопустимый метод;
   это зафиксировано в коде и тестах среза и может быть согласовано интегратором при
   объединении с общим UI-контрактом.
5. **`available_copies()`** повторяет условие INV-04 только для удобства выбора в форме;
   авторитетная проверка остаётся в `CirculationService.issue_loan` (включая гонку).
6. **Reader lookup** показывает ФИО/факультет/группу любого пользователя по username
   (включая staff), как определено `circulation.queries.reader_by_username`; ограничение
   «только читатель» не добавлялось в view, чтобы не дублировать предметные правила вне
   сервиса/согласованного контракта.
7. **`tests/feat04/__init__.py`** не создан из-за строгого префикса write-zone; namespace
   package импортируется в pytest. Интегратор может добавить общий `__init__.py` при сведении.
