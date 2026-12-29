# ADR 0023: Синхронизация справочника подразделений и групп колледжа (Ports & Adapters, pybreaker, tenacity)

## Дата: 29-12-2026

## Статус: Accepted

## Контекст

На форме регистрации читателя (`/auth/register/`) поля `faculty` и `group` сейчас заполняются произвольным текстом. У расписания колледжа есть открытое HTTP API (`https://timetable.sielom.ru/api/divisions` и `/api/groups`), данные которого меняются редко (как правило, раз в семестр).

Прямой вызов внешнего API внутри `POST /auth/register/` нарушал бы надёжность критического контура: недоступность чужого сервиса задерживала бы или ломала регистрацию. С другой стороны, ручное поддержание списка всех учебных групп быстро устаревает.

## Решение

Принято решение синхронизировать подразделения и группы колледжа **асинхронно по расписанию (`systemd`-таймер)** в локальные таблицы PostgreSQL, изолируя внешний API за **Ports & Adapters** с **`pybreaker`** (circuit breaker) и **`tenacity`** (exponential backoff + jitter).

### Детали реализации

1. **Локальная проекция в PostgreSQL (`accounts`):**
   - `CollegeDivision`: `external_id` (unique, `id_1c` с fallback на `id`/`_id`), `name`, `short_name`, `is_active`, `synced_at`.
   - `CollegeGroup`: `external_id` (unique), `division` (nullable `PROTECT` FK на `CollegeDivision`, связывается через `group.divisionId` → `division.id_1c`), `name`, `course`, `is_active`, `synced_at`.
   - Существующие поля `User.faculty` и `User.group` остаются `CharField` (без ломающих изменений схемы и ограничений регистрации).
2. **Порт, адаптер и устойчивость (`accounts/directory.py`):**
   - `CollegeDirectoryPort` (Protocol): `fetch_divisions()` и `fetch_groups()`.
   - `TimetableSielomAdapter`: стандартный `urllib.request` с явным таймаутом (`COLLEGE_DIRECTORY_TIMEOUT_SECONDS`, по умолчанию `10` с) и `User-Agent`. Переводит HTTP `429`/`5xx` (с учётом числового `Retry-After`) и сетевые ошибки в `DirectoryTemporaryError`; прочие `4xx` и битый JSON — в `DirectoryPermanentError`.
   - `CollegeDirectorySyncService`: использует `pybreaker.CircuitBreaker(fail_max=3, reset_timeout=60, exclude=[DirectoryPermanentError])` и `tenacity.Retrying` (`stop_after_attempt`, повтор только `DirectoryTemporaryError`, exponential backoff + jitter с учётом `retry_after_seconds`). Срабатывание `pybreaker.CircuitBreakerError` сразу транслируется в `DirectoryCircuitOpenError` без дальнейших повторов. Backpressure не требуется, так как ежедневная синхронизация делает всего 2 GET-запроса.
   - При ошибке или пустом ответе API локальный снимок в PostgreSQL **не очищается**; обновление выполняется атомарно в `transaction.atomic()` с мягкой деактивацией (`is_active=False`) отсутствующих записей.
3. **Сетевая изоляция в Compose и расписание:**
   - В `compose.production.yaml` добавлен отдельный one-shot сервис `sync-directory` (`profiles: ["ops"]`), подключённый к сетям `backend` и `edge`. Основные сервисы `app`, `postgres` и `valkey` остаются строго на внутренней сети `backend` (`internal: true`) без доступа в интернет.
   - `deploy/scripts/run-manage.sh sync_college_directory` вызывает именно `sync-directory`.
   - Таймер `library-sync-college-directory.timer` запускается ежедневно в `04:30` (`RandomizedDelaySec=10m`, `Persistent=true`).
4. **Progressive enhancement на `/auth/register/`:**
   - К полям `faculty` и `group` привязаны `<datalist>` с актуальными активными значениями из БД. Если справочник пуст или БД временно недоступна в контексте, форма продолжает работать как обычный текстовый ввод.

## Альтернативы

* **Вызывать API колледжа прямо при регистрации:**
  * *Плюсы:* всегда свежие данные без таймера.
  * *Минусы:* внешняя точка отказа и задержки в горячем контуре регистрации.

* **Самописные retry и circuit breaker:**
  * *Плюсы:* на две зависимости меньше.
  * *Минусы:* лишний собственный код вместо проверенных `tenacity` и `pybreaker` (по аналогии с паттерном в PyBot-ITAcadem).

* **Жёсткие ForeignKey из `User` на справочник:**
  * *Плюсы:* строгая ссылочная целостность.
  * *Минусы:* ломает существующих пользователей, открытую регистрацию и ручной ввод при отсутствии группы в API расписания.

## Последствия

### Положительные

* [+] Регистрация не зависит от доступности сайта колледжа и использует локальные подсказки `<datalist>`.
* [+] Чистая граница Ports & Adapters: смена или отключение API не затрагивает модели/формы `accounts`.
* [+] Повторные попытки и защита от каскадных сбоев реализованы стандартными `tenacity` и `pybreaker`.
* [+] Исходящий доступ в интернет имеет только одноразовый контейнер `sync-directory`.

### Отрицательные

* [-] Схема `timetable.sielom.ru/api` не принадлежит проекту и может измениться без предупреждения; при сбое остаётся последний валидный снимок.
* [-] Добавлены две лёгкие Python-зависимости (`tenacity==9.2.1`, `pybreaker==1.4.1`).

## Ссылки

* [ADR 0004 — Sync-first, Async-capable](0004-sync-first-async-capable.md)
* [ADR 0006 — Один VPS с Docker Compose](0006-single-vps-compose-deployment.md)
* [accounts/directory.py](../../accounts/directory.py)
* [accounts/management/commands/sync_college_directory.py](../../accounts/management/commands/sync_college_directory.py)
* [deploy/systemd/library-sync-college-directory.timer](../../deploy/systemd/library-sync-college-directory.timer)
