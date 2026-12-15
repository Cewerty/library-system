# ARCH-01 — Architecture & Security Grilling

15 декабря 2026 г. DISC-01 и ARCH-01 завершены. Блокирующие решения подтверждены, в том числе независимая защита INV-11 по Q8.3. Следующий пакет реализации — FND-01. Локальная функциональная приёмка и публичный запуск требуют отдельных доказательств. [ROADMAP](ROADMAP.md) · [Handoff](../HANDOFF-GRILLING.md)

## Согласованные решения

| ID | Контракт и компромисс | Источник |
|---|---|---|
| Q1–Q2 | Один bounded context, четыре Django Apps и `web` без моделей. `circulation` оркестрирует сквозные операции и зависит от `catalog` в одном направлении. Один deploy упрощает эксплуатацию, а границы модулей проверяются отдельно. | [ADR-0001](adr/0001-modular-monolith.md) · [ARCHITECTURE](ARCHITECTURE.md) |
| Q3 · A-OPEN-01 | WSGI и синхронные Gunicorn workers. Единая синхронная транзакция проще для защиты инвариантов. Блокирующее I/O требует таймаутов и бюджета соединений. | [ADR-0004](adr/0004-sync-first-async-capable.md) |
| Q4–Q5, Q6.1–Q6.12 · A-OPEN-02 | Пользовательский JWT и database-backed Admin session изолированы. PyJWT, PostgreSQL refresh-сессии с ротацией и отзывом, TTL 5 мин / 30 мин / 8 ч, проверка `sid` на защищённом запросе. Строгий отзыв при повторе refresh может потребовать нового входа при гонке. Django CSRF, очное одноразовое восстановление, отзыв обоих контуров при recovery или деактивации, Argon2id и общая парольная политика. Valkey ограничивает попытки атомарно, при отказе вход недоступен. Caddy задаёт доверенный IP и схему. | [ADR-0002](adr/0002-authn-ports-and-adapters.md) · [ADR-0010](adr/0010-valkey-security-rate-limiting.md) · [ADR-0011](adr/0011-jwt-refresh-sessions.md) · [ADR-0012](adr/0012-assisted-account-recovery.md) · [ADR-0013](adr/0013-session-revocation-on-deactivation.md) · [ADR-0014](adr/0014-password-policy.md) |
| Q7 · A-OPEN-03 | Identity Port и Token Service Port с внутренним `accounts.User` до первой миграции. Локальный адаптер отвечает за проверку credentials обоих контуров. Интеграция с колледжем и linking ждут спецификации и доступа. | [ADR-0002](adr/0002-authn-ports-and-adapters.md) · [SPEC, AC-AUTH-05](SPEC.md) |
| Q8.1–Q8.2 · A-OPEN-06 | Блокировки `User → Book → BookCopy → Loan`, PostgreSQL uniqueness и запись AuditEvent в транзакции. Идемпотентность возврата требует сохранить исходный результат и проверить параметры повтора. | [ADR-0007](adr/0007-postgresql-integrity-and-concurrency.md) · [ADR-0015](adr/0015-return-idempotency.md) |
| Q8.3 · INV-11 | Сервис и PostgreSQL `CHECK` проверяют дату возврата по календарной дате выдачи в одном часовом поясе клуба. Смена зоны требует миграции и повторной проверки записей. | [ADR-0007](adr/0007-postgresql-integrity-and-concurrency.md) · [SPEC, AC-CIRC-08](SPEC.md) |
| Q9 | `AuditRecorder` проверяет разрешённые поля payload и пишет событие синхронно. Ограничения чтения общие для списка и прямого ID. Схема расширяется при добавлении каждого нового действия. | [ADR-0009](adr/0009-audit-recorder-contract.md) · [SPEC, AC-AUDIT-01/03](SPEC.md) |
| Q10 · A-OPEN-04 | Локальный MVP проверяется в локальной среде. Публичный запуск требует фактического VPS, DNS/TLS, оператора, лимитов, мониторинга и проверенного восстановления в OPS-01. | [ADR-0006](adr/0006-single-vps-compose-deployment.md) · [SPEC, QA-NFR-03/04](SPEC.md) |
| Q11 · A-OPEN-05 | Зафиксированы ветки стека и правила воспроизводимой сборки. Точные версии, lockfiles, digests и проверка чистого checkout входят в FND-01. | [ADR-0016](adr/0016-runtime-and-dependency-baseline.md) |
| Q12 | Crispy forms с `crispy-tailwind` и daisyUI ускоряют прототипирование, Unfold оформляет Admin. `django-htmx` помогает обработать HTMX-запросы, `django-filter` фильтрует выборки после RBAC. Строгий gate требует общих `just`-рецептов, Pyright strict, проверок PostgreSQL/Valkey, Playwright Chromium, проверок секретов, зависимостей и workflows. На QA-01 действует совокупное покрытие Python с учётом ветвлений ≥ 80% и независимо от процента выполняются обязательные сценарии SPEC. | [ADR-0003](adr/0003-server-driven-ui.md) · [ADR-0017](adr/0017-foundation-quality-gate.md) |

Q13 согласован как Deferred. Прикладной кэш данных и HTML вне MVP. Повторное рассмотрение в HARD-03 зависит от конкретного узкого места по замерам HARD-01. Valkey обслуживает security rate limiting. [ARCHITECTURE](ARCHITECTURE.md) · [ROADMAP](ROADMAP.md) · [ADR-0010](adr/0010-valkey-security-rate-limiting.md)

## Приёмка и доказательства

| ID | Доказательство, требуемое SPEC | Статус |
|---|---|---|
| QA-NFR-01/02 | PostgreSQL concurrency и rollback, проверка AuthN, RBAC, IDOR, CSRF, recovery и отзыва, реальные Valkey fail-closed и restart. | Контракты описаны. Интеграционные прогоны входят в QA-01. |
| QA-NFR-03/05 | Локальный рестарт и сохранность, health/readiness, конфигурация и логи. Чистая установка, типы, миграции, сборка, браузер и security checks. | Пройдены изолированные UI-пробы. Начальные проверки проекта входят в foundation, итоговые — в QA-01. |
| QA-NFR-04 | Проверенный HTTPS-периметр, backup/restore, RPO ≤ 24 ч, RTO ≤ 2 ч. | Ожидается OPS-01 перед публичным запуском. |
| QA-NFR-06/07 (P1) | Нагрузочные метрики, SLI/SLO и расширенная resilience. | Ожидаются HARD-01/02. |

- Изолированный Django 6.1.4 с `django-crispy-forms` 2.7 и `crispy-tailwind` 1.0.3 отрисовал label, CSRF и серверную ошибку. Unfold 0.112.0 отрисовал Admin login с CSRF и ресурсами темы. Vite 8.4.3, Tailwind 4.3.5 и daisyUI 5.8.3 собрали CSS для классов daisyUI и crispy-tailwind при явном подключении источников crispy-tailwind. Первая установка npm завершилась таймаутом, повтор с публичным registry завершился успешно. Пробы выполнены вне проекта.
- Рецепты для Q12 сверены с четырьмя репозиториями по ссылкам на конкретные коммиты. В документах описаны команды для реализации. [ADR-0017](adr/0017-foundation-quality-gate.md) · [Handoff](../HANDOFF-GRILLING.md)
- Сверка OWASP покрывала выбранные контроли дизайна AuthN. Проверки реализации, начиная с QA-NFR-02, выполняются по SPEC. [Handoff](../HANDOFF-GRILLING.md) · [SPEC](SPEC.md)
- В рабочем каталоге `rg` подтвердил связь ADR-0017 с NFR-QA-01, QA-NFR-05 и ROADMAP. PowerShell `Test-Path` проверил существование целей 84 локальных ссылок в отчёте, handoff, ADR-0017 и реестре ADR.

## Риски и блокеры

| Риск или условие | Влияние и контроль | Статус |
|---|---|---|
| Календарная граница INV-11 | Разные зоны в сервисе и `CHECK` дали бы разные локальные даты. FND-03 фиксирует подтверждённое имя IANA-зоны клуба в миграции и использует его в сервисе. | Контракт согласован. Значение зоны и проверки границы входят в FND-03 и QA-01. [DOMAIN](DOMAIN.md) · [SPEC, AC-CIRC-08](SPEC.md) |
| Повтор refresh, блокировка по username, Valkey outage | Гонка вкладок может завершить вход, общий счётчик может временно ограничить легитимный аккаунт, недоступность Valkey останавливает вход и регистрацию. Строгий отзыв и fail-closed закреплены в согласованных контрактах. | QA-NFR-02 проверяет конкурентность, ответы 429/503 и независимость сессий. |
| Политика хранения и публичная эксплуатация | До публикации нужны решение DEC-06/BL-18, назначенный оператор, готовая инфраструктура DEC-07 и доказательства QA-NFR-04. Один VPS остаётся единой точкой отказа. | Блокирует публичный запуск, владелец и OPS-01. [PRD](PRD.md) · [ARCHITECTURE](ARCHITECTURE.md) |
| Совместимость точных версий | Изолированная отрисовка не подтверждает совместимость всего проекта. Повторяемую установку и штатные проверки подтверждают lockfiles, CI и интеграционные прогоны. | FND-01, FND-04, QA-01. [ROADMAP](ROADMAP.md) |

## Изменённые материалы

По Q12 обновлены [ADR-0003](adr/0003-server-driven-ui.md), [ADR-0016](adr/0016-runtime-and-dependency-baseline.md), [реестр ADR](adr/README.md), [ARCHITECTURE](ARCHITECTURE.md), [SPEC](SPEC.md), [ROADMAP](ROADMAP.md), [README](../README.md) и [handoff](../HANDOFF-GRILLING.md). Добавлены [ADR-0017](adr/0017-foundation-quality-gate.md) и этот отчёт. По Q8.3 также обновлены [DOMAIN](DOMAIN.md) и [ADR-0007](adr/0007-postgresql-integrity-and-concurrency.md). Трассировка остальных решений сохранена в handoff. Изменения сохранены напрямую в рабочем каталоге без Git. Реализация, миграции и CI в ARCH-01 не запускались.
