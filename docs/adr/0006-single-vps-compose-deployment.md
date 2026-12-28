# ADR 0006: Один VPS с Docker Compose, Caddy, Gunicorn и PostgreSQL

## Дата: 14-12-2026

## Статус: Accepted

## Контекст

Бюджет ориентировочно 500 ₽/месяц, профиль нагрузки не подтверждён, а воспроизводимый deploy и восстановление важнее сложной платформы. Приложение должно автоматически подниматься после аварийного завершения, использовать HTTPS и не хранить единственные резервные копии на том же VPS.

Решение принято для топологии и базового production-контура. По Q10 граница локальной приёмки согласована. Конкретный тариф, провайдер, DNS, off-site storage, оператор и ресурсные лимиты относятся к OPS-01/A-OPEN-04 и подтверждаются перед публичным релизом.

## Решение

Принято решение использовать **один VPS с Docker Compose: Caddy → Django/Gunicorn → PostgreSQL на persistent volume**, потому что это минимальная воспроизводимая топология для монолита и бюджетной эксплуатации. ADR-0010 дополняет контур одним Valkey container исключительно для security rate limiting, не меняя единый deploy unit и систему предметной записи.

### Детали реализации

1. Caddy обеспечивает TLS и reverse proxy; статика собирается и обслуживается после `collectstatic`. По Q6.12 Caddy — единственный публичный вход. Listener Gunicorn доступен только Caddy по выделенной внутренней сети, порт на хосте не публикуется. Caddy заменяет клиентские `X-Forwarded-For` и `X-Forwarded-Proto` адресом и схемой фактического соединения. Django доверяет переданным метаданным только от Caddy. Для rate limiting Django принимает ровно один корректный IP из `X-Forwarded-For`.
2. Gunicorn запускает Django по синхронной модели ADR-0004; restart policies, health/readiness, resource limits и log rotation обязательны.
3. PostgreSQL доступен только внутри контура, данные — на persistent volume, runtime credentials отдельные и не в Git.
4. Уточнено 15-12-2026 ADR-0010: тот же Compose включает Valkey только для security rate limiting, с internal network, AOF everysec + volume, bounded maxmemory/noeviction и fail-closed login/registration. Valkey не становится брокером или хранилищем предметного состояния; off-site backup counters не требуется.
5. `pg_dump` выполняется системным планировщиком не реже цели RPO; копии хранятся вне VPS, restore проверяется на изолированной БД. (Исключение для первого запуска с явным принятием риска локального backup зафиксировано в [ADR 0021](0021-local-only-backup-risk-acceptance.md).)
6. GitHub Actions выполняет checks и контролируемый deployment; Ansible provisioning — P1.
7. Внешние uptime/error monitoring используются при наличии; тяжёлый observability stack на VPS не устанавливается.

### Граница приёмки по Q10

- Локальный MVP проверяет перезапуск, сохранность данных, JSON-логи и два endpoint. `/healthz` показывает, что процесс приложения отвечает. `/readyz` проверяет доступность PostgreSQL с коротким таймаутом. При отказе Valkey readiness остаётся доступным, а login и registration возвращают 503 по ADR-0010.
- Перед публичным запуском OPS-01 подтверждает VPS, DNS/TLS, оператора и ресурсные лимиты. Резервные копии PostgreSQL хранятся защищённо вне VPS. Изолированная проверка восстановления подтверждает цели RPO ≤ 24 ч и RTO ≤ 2 ч.
- 30-дневное измерение SLO выполняется в HARD-02. QA-NFR-03 и QA-NFR-04 определяют доказательства локальной и публичной приёмки.

## Альтернативы

* **Kubernetes / managed container platform:**
  * *Плюсы:* оркестрация, стандартные deployment primitives, масштабирование.
  * *Минусы:* стоимость и сложность несопоставимы с одним маленьким приложением.
* **Serverless / managed PaaS:**
  * *Плюсы:* меньше системного администрирования.
  * *Минусы:* зависимость от провайдера, неподтверждённые лимиты и стоимость, сложнее повторить текущий PostgreSQL/backup контур.

## Последствия

### Положительные

* [+] Минимальные инфраструктурные затраты и понятный runbook.
* [+] Локальная и production-like среда используют один Compose-подход.
* [+] Backup/restore и restart policies явно входят в приёмку.

### Отрицательные

* [-] Один VPS — SPOF; высокая доступность не гарантируется.
* [-] 100 RPS и latency targets требуют измерения и не следуют из выбора топологии.
* [-] VPS, DNS и внешнее хранилище остаются операционными блокерами публичного релиза.

## Ссылки

* [ARCHITECTURE — разделы 4–6](../ARCHITECTURE.md)
* [ROADMAP — OPS-01 и HARD-01..03](../ROADMAP.md)
* [Caddy — правила для forwarded-заголовков](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy#defaults)
* [Django 6.0 — SECURE_PROXY_SSL_HEADER](https://docs.djangoproject.com/en/6.0/ref/settings/#secure-proxy-ssl-header)
* [ADR 0004 — Sync-first, Async-capable](0004-sync-first-async-capable.md)
* [ADR 0010 — Valkey Security Rate Limiting](0010-valkey-security-rate-limiting.md)
