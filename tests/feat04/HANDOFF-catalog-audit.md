# FEAT-04 · Handoff Agent B (Каталог и аудит)

- Task ID: FEAT-04 (Agent B · catalog-audit)
- Ветка: `task/feat-04-catalog-audit`
- База: `573fa2c2dc8bec948a3a96270ec356e1ae2344a2`
- Head (implementation commit): `8d4f06f1650f6dc4448368759b040cc774d3a776`; этот handoff добавлен отдельным локальным коммитом поверх него (финальный HEAD ветки — коммит с этим файлом).
- Дата: 18.12.2026
- Окружение: Windows, Python 3.14.5 (`.venv` из `uv sync --locked`), локальный PostgreSQL 18 на
  `127.0.0.1:55440`, тестовая БД `library_test_feat04_catalog_audit`; Docker/реальный Valkey
  недоступны и в этих тестах не использовались.

## Файлы (только разрешённая зона)

- `catalog/admin.py` — регистрация Author/Category/Book/BookCopy на `django.contrib.admin.site`.
- `catalog/admin_common.py` — `CatalogServiceAdminMixin`: service-backed save, преобразование
  ошибок сервиса в ошибки формы, no-op `save_model`/`save_related`, запрет delete/actions/POST
  changelist, общие custom POST archive/restore views с `admin_site.admin_view` + `csrf_protect`.
- `catalog/admin_references.py` — формы и ModelAdmin для Author, Category.
- `catalog/admin_books.py` — формы и ModelAdmin для Book, BookCopy; статусный POST endpoint,
  фильтрация archived Author/Category/Book селектов с сохранением текущих archived связей.
- `catalog/templates/admin/catalog/change_form.html` — extends `admin/change_form.html`
  (Unfold), блок `form_after`: POST-формы архивирования/восстановления/смены статуса с CSRF.
- `web/staff_catalog.py` — composition-обёртки над `circulation.services.CirculationService`
  для guarded archive/restore Book/BookCopy и transition BookCopy; controlled-ошибки.
  `catalog` не импортирует `circulation`; локальные импорты circulation/catalog внутри функций
  обёртки не создают import cycle при autodiscover.
- `audit/admin.py` — Unfold `AuditEventAdmin`, scoped queryset/detail, read-only блокировки,
  `AuditEventChangeList` для явных фильтров.
- `audit/templates/admin/audit/auditevent/change_list.html` — GET-форма фильтров журнала.
- `tests/test_feat04_catalog_admin.py`, `tests/test_feat04_audit_admin.py` — integration-тесты
  на реальном PostgreSQL через `admin.site` URLConf (`config.urls`).
- `tests/feat04/HANDOFF-catalog-audit.md` — этот файл.
- Миграций нет. `accounts`, `circulation`, `config/**`, `web/urls.py`, шаблоны вне зоны,
  lockfiles/compose/CI/канонические docs и `tests/qa/` не изменялись.

## Регистрации и endpoints

Все регистрации — на `django.contrib.admin.site`; ModelAdmin наследуют
`unfold.admin.ModelAdmin`:

| Модель | ModelAdmin | Стандартные имена admin |
|---|---|---|
| `catalog.Author` | `catalog.admin_references.AuthorAdmin` | `admin:catalog_author_changelist/add/change/delete` |
| `catalog.Category` | `catalog.admin_references.CategoryAdmin` | `admin:catalog_category_changelist/add/change/delete` |
| `catalog.Book` | `catalog.admin_books.BookAdmin` | `admin:catalog_book_changelist/add/change/delete` |
| `catalog.BookCopy` | `catalog.admin_books.BookCopyAdmin` | `admin:catalog_bookcopy_changelist/add/change/delete` |
| `audit.AuditEvent` | `audit.admin.AuditEventAdmin` | `admin:audit_auditevent_changelist/change/add/delete` |

Custom POST endpoints (`ModelAdmin.get_urls`, только POST; GET → 405, без мутации):

- `/admin/catalog/author/<object_id>/archive/` — `admin:catalog_author_archive`
- `/admin/catalog/author/<object_id>/restore/` — `admin:catalog_author_restore`
- `/admin/catalog/category/<object_id>/archive/` — `admin:catalog_category_archive`
- `/admin/catalog/category/<object_id>/restore/` — `admin:catalog_category_restore`
- `/admin/catalog/book/<object_id>/archive/` — `admin:catalog_book_archive`
- `/admin/catalog/book/<object_id>/restore/` — `admin:catalog_book_restore`
- `/admin/catalog/bookcopy/<object_id>/archive/` — `admin:catalog_bookcopy_archive`
- `/admin/catalog/bookcopy/<object_id>/restore/` — `admin:catalog_bookcopy_restore`
- `/admin/catalog/bookcopy/<object_id>/status/` — `admin:catalog_bookcopy_change_status`
  (POST `target_status` ∈ `BookCopy.Status` choices)

Каждый custom view подключён как
`self.admin_site.admin_view(csrf_protect(handler))`; внутри проверяются:
`POST` (иначе 405), активный `is_staff`, текущее Django permission
`has_change_permission` и текущая `accounts.UserRole` (`librarian`/`admin`) через
`user_can_manage_catalog`; сервисы дополнительно проверяют роль сами (включая no-op).
Ошибки `CatalogError`/`StaffCatalogError` показываются как controlled `messages.error` с
редиректом на change-форму (не 500); `PermissionDenied` → 403.

## Поведение форм и полей

- **Author/Category**: `name` редактируется, `archived_at` — readonly; create/update идут через
  `LocalCatalogService.create_author/update_author` и `create_category/update_category`.
- **Book**: `title`, `category`, `isbn`, `authors` (filter_horizontal), `archived_at` readonly.
  `BookAdminForm` ограничивает `category`/`authors` неархивными значениями; при редактировании
  дополнительно включает уже связанные archived category/authors. Новые archived связи
  отклоняются формой (и сервером), существующие сохраняются. Сохранение с несколькими авторами
  идёт через `LocalCatalogService.create_book/update_book`; `save_related` — no-op, чтобы
  M2M не обходил сервис; ровно одно событие `book.created`/`book.updated` на сохранение.
- **BookCopy**: `book`, `inventory_number` редактируются; `status` и `archived_at` readonly,
  при создании статус не принимается из POST и выставляется сервисом `OK`. Create/update через
  `LocalCatalogService.create_book_copy/update_book_copy_metadata`; прямой POST со `status`
  игнорируется. Смена статуса только через `admin:catalog_bookcopy_change_status` →
  `web.staff_catalog.transition_book_copy` → `CirculationService.transition_book_copy` (FSM
  python-statemachine + запрет при ACTIVE займе); недопустимый статус, недопустимый переход,
  терминальный `WRITTEN_OFF` и активный заём дают controlled сообщение без мутации/аудита.
- **Service errors**: `CatalogValidationError`, `CatalogConflictError`, `CatalogNotFoundError`,
  `CatalogPermissionError` (последнее → 403) из `save_form` перехватываются; `changeform_view`
  повторно рендерит связанную форму с ошибками полей/non-field (маркер на request, без второго
  вызова сервиса и без двойного аудита). `save_model`/`save_related` — no-op для catalog.
- **Delete/actions**: `has_delete_permission=False`, `get_actions` → `{}`, `actions=None`,
  `delete_model`/`delete_queryset` → `PermissionDenied`, POST на changelist → 403. Запрещено
  для всех ролей, включая superuser; `delete_selected` отсутствует.
- **AuditEvent**: list/detail только чтение; `fields` все readonly
  (`occurred_at, actor, action, entity_type, entity_id, correlation_id, payload`);
  `list_display = occurred_at, action, entity_type, entity_id, correlation_id`,
  `list_per_page=20`, `ordering=(-occurred_at, -id)`.
  `has_view_permission` требует active `is_staff` + Django `audit.view_auditevent` + текущую
  `UserRole` librarian/admin. `has_add_permission`/`has_change_permission`/
  `has_delete_permission` всегда `False` (включая superuser), `actions=None`, `get_actions()={}`,
  `list_editable=()`, `get_inline_instances()=[]`, POST changelist → 403,
  `save_form/save_model/save_formset/delete_model/delete_queryset` → `PermissionDenied`.
  `get_queryset` вызывает `audit.queries.audit_events` (scope до фильтров) с GET-параметрами
  `action`, `entity_type`, `entity_id`, `actor_id`; `get_object` вызывает
  `audit.queries.audit_event`. `AuditEventChangeList` исключает эти 4 параметра из
  стандартного lookup Django Admin, чтобы scope/фильтры/пагинация не дублировались.
  Шаблон `change_list.html` содержит GET-форму фильтров; параметры сохраняются в пагинации.
  `reader`/аноним/`staff reader` не получают журнал; библиотекарь видит только
  author/category/book/book_copy/loan события; админ — весь журнал (включая `user.*`).

## Матрица AC/INV → проверки

| Критерий | Тесты (фактически пройдены на PostgreSQL) |
|---|---|
| AC-ADMIN-01 / FR-ADMIN-01: staff permissions + Unfold ModelAdmin, catalog CRUD через services | `test_catalog_models_registered_on_default_admin_site_with_unfold`, `test_author_and_category_create_update_go_through_service_single_audit`, `test_book_save_with_multiple_authors_single_audit_and_preserves_authors`, `test_bookcopy_create_update_and_service_conflict_error_in_form` |
| AC-CAT-04/05/15: Book/BookCopy validation/уникальность/контролируемые ошибки формы | `test_bookcopy_create_update_and_service_conflict_error_in_form` (дубликат inventory и service conflict archived Book как ошибки формы), `test_book_save...` |
| AC-CAT-07 / INV-15: только FSM-переходы BookCopy через service, active-loan guard | `test_bookcopy_status_transitions_through_service_and_controls` |
| AC-CAT-08 / INV-17: archive/restore, идемпотентный no-op без аудита, ACTIVE guard, archived селекты, hard delete | `test_author_category_archive_restore_idempotent_and_audit`, `test_book_and_bookcopy_archive_restore_guarded_and_idempotent`, `test_book_and_bookcopy_archive_guard_with_active_loan_including_repeat_archive`, `test_book_admin_selectors_exclude_archived_and_server_rejects_new_archived_links`, `test_hard_delete_and_delete_selected_forbidden_for_superuser` |
| FR-ADMIN-01 / POST/CSRF/роли: endpoints только POST, CSRF, текущая UserRole | `test_catalog_post_endpoints_require_post_csrf_permissions_and_reject_noop_without_role` |
| AC-AUDIT-03 / INV-21 / FR-AUDIT-03/04: read-only, scope list/detail/filters/pagination/IDOR, без мутаций даже superuser | `test_audit_event_admin_is_on_unfold_site_and_scope_separates_roles`, `test_audit_filters_tampering_and_counts_stay_inside_scope`, `test_audit_same_timestamps_ordering_pagination_and_scope`, `test_audit_admin_mutations_blocked_for_superuser_and_other_staff` |
| AC-AUDIT-01/02: ровно одно событие на успешную мутацию, ложного нет при отказе | все catalog admin тесты выше проверяют счётчики `AuditEvent` по action/entity_id; audit admin mutations проверяют неизменность |

## Выполненные команды и фактические результаты

| Команда | Фактический результат |
|---|---|
| `uv sync --locked` | завершено, 70 пакетов установлено из lockfile (долгий copy на E:, без ошибок) |
| `.venv/Scripts/python.exe -m pytest tests/test_feat04_catalog_admin.py tests/test_feat04_audit_admin.py -q --tb=short` | **16 passed** |
| `.venv/Scripts/python.exe -m pytest tests/test_feat04_catalog_admin.py tests/test_feat04_audit_admin.py tests/test_fnd03_queries_boundaries.py -q --tb=short` | **19 passed** (включая import-boundaries) |
| `.venv/Scripts/python.exe -m pytest tests/test_feat02_local_operations.py tests/test_feat03_operations.py tests/test_fnd04_ui.py tests/test_feat01_ui_contract.py tests/test_feat01_recovery_access.py -q --tb=short -k "not real_valkey"` | **60 passed, 1 failed**: `test_fnd04_ui.py::test_base_template_uses_vite_manifest_and_accessibility_hooks` — отсутствует `static/dist/.vite/manifest.json` (нужен `npm run build`; не относится к catalog-audit и не выполнялся) |
| `.venv/Scripts/ruff.exe check catalog/admin*.py audit/admin.py web/staff_catalog.py tests/test_feat04_catalog_admin.py tests/test_feat04_audit_admin.py` | **All checks passed!** |
| `.venv/Scripts/ruff.exe format --check ...` (те же файлы) | **8 files already formatted** |
| `.venv/Scripts/python.exe -m pyright` (весь проект) | **0 errors, 0 warnings, 0 informations** |
| `.venv/Scripts/python.exe manage.py check --settings=config.settings.test` | без ошибок; 15 существующих `models.W045` (RawSQL CHECK constraints) |
| `.venv/Scripts/python.exe manage.py makemigrations --check --dry-run --settings=config.settings.test` | **No changes detected** |

Не выполнялось: `npm run build`, Playwright, реальный Valkey/Docker, production settings/deploy,
проверка защищённого Unfold `AdminSite` subclass / staff-session cookie / admin limiter (зона
интегратора FEAT-04). Тесты используют стандартный `admin.site` URLConf (`config.urls`) и
`force_login` с сессией Django; staff permissions синхронизированы `DjangoUserAccessService.assign_role`.

## Permission-map сверка (без правок accounts)

- Фактическая карта `accounts/services.py::_ROLE_PERMISSION_MAP` соответствует DOMAIN §4 для
  нашей зоны: librarian и admin имеют catalog author/category/book/bookcopy `view/add/change`,
  circulation loan `view/add/change`, audit auditevent `view`; delete-прав нет ни у кого;
  admin дополнительно имеет accounts permissions. Расхождения, требующего правки `accounts`,
  не обнаружено.
- Admin-код намеренно требует **одновременно** Django permission и актуальную `UserRole`
  (defense-in-depth); `assign_role` синхронизирует `is_staff`/permissions из роли.
- Замечание для владельца/circulation (вне write zone): `CirculationService.restore_book_copy`
  вызывает `_require_free(copy)` и для restore, поэтому повторный restore уже неархивного
  экземпляра с ACTIVE займом возвращает controlled conflict, тогда как повторный restore
  неархивной книги без активного займа — успешный no-op. AC-CAT-08 явно требует сохранения
  ACTIVE-guard для повторного архивирования; если для restore нужен успешный no-op даже при
  активном займе, это изменение `circulation` вне зоны Agent B.

## Риски/открытые вопросы

1. Интегратору: подключить защищённый Unfold `AdminSite` subclass (отдельная staff cookie,
   `auth_version`, limiter, Unfold settings) к тем же `admin.site` registrations; наши views
   используют `self.admin_site.admin_view` и URL names `admin:catalog_*`/`admin:audit_*`.
2. Шаблоны переопределяют Unfold-блоки `form_after` (change_form) и `search` (change_list);
   проверить в браузере после подключения финальной темы/стафф-сессии.
3. `tests/test_fnd04_ui.py` требует frontend build (`static/dist/.vite/manifest.json`);
   падение связано с отсутствием build-артефакта, не с изменениями catalog/audit.
4. Реальный Valkey/Docker и Playwright в этом окружении недоступны; не заявляются как
   пройденные.
