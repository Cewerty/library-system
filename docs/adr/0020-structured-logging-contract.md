# ADR 0020: Контракт структурированного логирования

## Дата: 19-12-2026

## Статус: Accepted

## Контекст

NFR-OBS-01 требует structlog JSON в stdout с request/correlation ID, без секретов и лишней PII. До этого решения QA-патч и OPS-предложение независимо ввели два несовместимых варианта `config/logging.py` и `config/middleware.py` (`X-Correlation-ID`/`CorrelationIdMiddleware` против `X-Request-ID`/`RequestCorrelationMiddleware`). Операционные логи также должны быть отделены от доменного `AuditEvent` (ADR-0005/ADR-0009) и не содержать ложного `audit.event` при откате транзакции.

Владелец проекта указал переиспользовать переносимый контракт из Sreda Media: [ADR 0024](https://github.com/Sreda-Media/sreda-media/blob/main/docs/adr/0024-structured-logging-contract.md), [JSON Schema v1](https://github.com/Sreda-Media/sreda-media/blob/main/docs/examples/logs/log-event.v1.schema.json) и [примеры JSONL](https://github.com/Sreda-Media/sreda-media/blob/main/docs/examples/logs/valid.jsonl).

## Решение

Принято решение использовать **переносимый контракт структурированного журнала v1 из Sreda Media** как единый Foundation/OPS-контракт для библиотечной системы. Схема и примеры скопированы в `docs/examples/logs/`:

- `log-event.v1.schema.json` — Draft 2020-12, одно событие на строку JSONL UTF-8;
- `valid.jsonl` — переносимые примеры Sreda Media;
- `library-examples.jsonl` — примеры профиля библиотечной системы.

### Переносимая часть

- Приложение пишет в stdout по одному JSON-объекту на строку. Сбор, ротация и хранение — ответственность среды исполнения.
- Обязательные семь полей верхнего уровня — непустые строки: `event`, `component`, `operation`, `outcome`, `timestamp`, `environment`, `release`.
- `event` соответствует `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$`; `timestamp` — RFC 3339 с часовым поясом; `level` при наличии — `DEBUG|INFO|WARNING|ERROR|CRITICAL`; `elapsed_ms` — конечное неотрицательное число; `status_code` — целое 100..599.
- Идентификаторы: `request_id` — одна попытка HTTP-запроса; `correlation_id` — группа связанных операций (совпадает с `AuditEvent.correlation_id`); `trace_id` — только при наличии валидного контекста трассировки (сейчас опускается).
- Запрещены тела запросов/ответов, пользовательский контент, персональные и внешние идентификаторы, cookie, Authorization, токены, recovery-коды, query string, пароли, DSN и тексты исключений. Очистка выполняется до вывода, рекурсивно по вложенным объектам и массивам. Дополнительные поля разрешены профилем операции.

### Профиль библиотечной системы

| Область | `event` | `component` | `operation` | `outcome` | Дополнительные поля |
|---|---|---|---|---|---|
| HTTP-запрос | `request_finished` | `web` | `http_request` | 2xx–3xx `success`, 4xx `client_error`, 5xx/исключение `server_error` | `request_id`, `correlation_id`, `status_code`, `elapsed_ms`, `method`, `path` (без query string), при исключении `error_category` |
| Доменный аудит (operational) | `audit.event` | `audit` | `record_audit_event` | `success` | `action`, `entity_type`, `entity_id`, `actor_id`, `correlation_id`; payload не логируется; запись только после commit (`transaction.on_commit`) |
| Прочие записи structlog/stdlib | `log_record` (для stdlib с нестабильным текстом) | `library` | `log` | `failure` для WARNING/ERROR/CRITICAL, иначе `success` | безопасные технические поля; текст сообщения сохраняется как `message` после очистки, `exc_info`/стек не выводятся |

- `component` по умолчанию `library`; `operation` по умолчанию `log`; `outcome` по умолчанию зависит от уровня.
- `environment` берётся из `APP_ENVIRONMENT` (dev/test — `development`, production — `production`, локальный OPS-стенд — `local-test`); `release` — из `APP_RELEASE_SHA` (в production deploy передаёт принятый SHA, вне deploy — `dev`).
- `request_id` — UUIDv4/UUIDv7 в нижнем регистре с дефисами. Принимается из `X-Request-Id` только от доверенного прокси (`TRUSTED_PROXY_CIDRS`, ingress Caddy) и только в валидном формате; иначе генерируется сервером UUIDv7. Итоговый ID возвращается в заголовке `X-Request-ID`.
- `correlation_id` — UUID в нижнем регистре, совпадающий с `AuditEvent.correlation_id` (доменное поле имеет тип UUID). Принимается из `X-Correlation-Id` от любого клиента, если значение является валидным UUID; невалидное значение молча игнорируется, генерируется UUIDv4. Итоговый ID возвращается в `X-Correlation-ID`. Это осознанное сужение переносимого правила Sreda Media (`[a-zA-Z0-9_-]{8,64}`) ради совместимости с доменной схемой аудита; `request_id` при этом остаётся отдельным идентификатором попытки.
- Контекст идентификаторов очищается при выходе из запроса, включая исключения; `configure_structlog`/`configure_logging` используют один `ProcessorFormatter` и динамический stdout-handler, поэтому pytest/capsys и повторная настройка не ломают вывод.
- Django `LOGGING` строится той же функцией `build_logging_config`; логи `django`, `django.server` и `django.request` идут в тот же JSON-поток без plain-text обработчиков и email-уведомлений.

### Как подключается новый профиль/сервис

Для другого сервиса достаточно скопировать `log-event.v1.schema.json` и примеры JSONL; версия относится к файлу схемы, добавлять её в каждое событие не требуется. Профиль библиотечной системы проверяется `just check-logs` (скрипт `scripts/check_log_schema.py` читает JSONL-примеры без внешней зависимости) и независимыми тестами `tests/qa/operations/test_resilience_logging.py`.

## Альтернативы

* **Два независимых контракта QA и OPS:** несовместимые `config/logging.py` и `config/middleware.py`, два заголовка и два поля ID; интеграция требует ручного выбора и ломает часть проверок.
* **Свободный текст:** ломает поиск и алёрты при рефакторинге сообщений.
* **Единая жёсткая схема без дополнительных полей:** фоновым операциям и аудиту пришлось бы выдумывать `status_code`/`request_id`; переносимый контракт разрешает дополнительные поля профиля.

## Последствия

### Положительные

* [+] Один контракт и один набор заголовков/полей для QA, Foundation и OPS.
* [+] Логи пригодны для поиска по окружению, компоненту, версии, `request_id` и `correlation_id`.
* [+] Секреты, PII и тексты исключений исключены до вывода; rollback не оставляет ложного `audit.event`.
* [+] Схема и примеры переносимы в другие сервисы без привязки к библиотеке логирования.

### Отрицательные

* [-] Команда поддерживает словарь событий/результатов и проверку очистки при добавлении новых логов.
* [-] Восстановить содержимое запроса или исключения по журналу нельзя — только безопасная техническая категория.
* [-] `correlation_id` в библиотечной системе ограничен UUID из-за доменного `AuditEvent`, в отличие от произвольной строки в Sreda Media.

## Ссылки

* [Sreda Media ADR 0024 — Контракт структурированного логирования](https://github.com/Sreda-Media/sreda-media/blob/main/docs/adr/0024-structured-logging-contract.md)
* [JSON Schema v1](https://github.com/Sreda-Media/sreda-media/blob/main/docs/examples/logs/log-event.v1.schema.json) · [valid.jsonl](https://github.com/Sreda-Media/sreda-media/blob/main/docs/examples/logs/valid.jsonl)
* [ARCHITECTURE — NFR-OBS-01](../ARCHITECTURE.md)
* [ADR-0005 — Транзакционный доменный аудит](0005-transactional-domain-audit.md) · [ADR-0009 — AuditRecorder](0009-audit-recorder-contract.md)
* [QA-01 handoff](../../tests/qa) · [OPS-01 runbook](../../deploy/runbook.md)
