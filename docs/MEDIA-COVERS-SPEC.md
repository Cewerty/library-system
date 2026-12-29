# Техническая спецификация: Подсистема хранения, трансформации и доставки обложек книг (Media & CDN)

- **Проект:** `library-system` (библиотечная система клуба «Среда»)
- **Стек:** Django 6.1+ (синхронный WSGI + Gunicorn по [ADR-0004](adr/0004-sync-first-async-capable.md)), Django Templates + HTMX + Stimulus ([ADR-0003](adr/0003-server-driven-ui.md)), PostgreSQL 18, `django-storages` (`S3Storage` + `boto3`), Pillow, `imgproxy`, host Nginx (`proxy_cache`), S3-совместимое хранилище
- **Целевая аудитория:** РФ
- **Статус:** **Proposed** (архитектурный стандарт под будущую подсистему обложек книг; не внедрено в текущий MVP и не изменяет действующие контракты до утверждения владельцем, см. [ADR-0024](adr/0024-book-covers-media-subsystem.md))

---

## 1. Цели и архитектурные границы

### Цели

- Изолировать хранение, очистку, обработку и раздачу обложек книг от синхронных воркеров Gunicorn и предметного домена `catalog`.
- Обеспечить безопасный приём изображений из обоих источников — **ручной загрузки сотрудником** (Django Admin / web UI) и **автоматической загрузки по URL / от внешнего ИИ-контура** (защита от подделки типов, pixel bombs, SSRF и утечки EXIF/GPS).
- Обеспечить автоматическую оптимизацию веса и форматов (AVIF / WebP / JPEG) без обрезки обложек и без ручной подготовки картинок.
- Обеспечить переключение с кэширующего Nginx на внешний российский CDN (или смену S3-провайдера) без миграций БД и правок кода `catalog`.
- Сохранить совместимость с бюджетным VPS-профилем проекта ([ARCHITECTURE.md](ARCHITECTURE.md), [compose.production.yaml](../compose.production.yaml)) и простым локальным запуском без S3/`imgproxy`.

### Осознанные ограничения (Non-Goals)

- **Никакого самописного CDN или ресайзера на Python:** трансформацией занимается `imgproxy`, доставкой и кэшированием — host Nginx или внешний российский CDN.
- **Без смены базового стека `library-system`:** не вводятся `django-modern-rest`, `msgspec`, Dishka/DI-контейнеры ([ADR-0001](adr/0001-modular-monolith.md)), ASGI/`sync_to_async` ([ADR-0004](adr/0004-sync-first-async-capable.md)) и Astro ([ADR-0003](adr/0003-server-driven-ui.md)). Все компоненты Django-слоя остаются синхронными.
- **Без приватного бакета и presigned URL:** обложки книг в каталоге публичны. Если позже появятся приватные вложения, для них оформляется отдельное решение.
- **Без MinIO Community:** проект заархивирован и не получает патчей безопасности. Для self-hosted при необходимости рассматриваются **Garage** или **SeaweedFS**, но для текущего VPS приоритет у управляемого российского S3.
- **Без Cloudflare:** для российской аудитории не используется из-за рисков маршрутизации и ограничений провайдеров.
- **Логика ИИ-поиска/генерации вне этой спецификации:** данный документ фиксирует только не-ИИ бекенд-контракт приёма, очистки, хранения, трансформации и доставки изображений. Выбор LLM/поискового провайдера, модерация кандидатов и расписание фонового поиска оформляются отдельно.

---

## 2. Целевая архитектура и потоки данных

Подсистема разделена на три независимых слоя: **Origin Storage (S3)**, **Transformation (`imgproxy`)** и **Edge Cache / CDN (`media.*`)**.

```text
[Manual Upload Flow (Staff)]
Staff -> Host Nginx (11m + limit_req) -> Caddy -> Gunicorn WSGI (sync)
      -> RBAC check (catalog.permissions)
      -> ImageSanitizer (magic bytes + exif_transpose + Pillow re-encode)
      -> Public S3 Bucket (UUID key)
      -> PostgreSQL (catalog.Book stores only relative S3 key) + AuditRecorder

[Automated / AI URL Ingestion Flow (Isolated Ops/Worker)]
AI / External Lookup (ops container on `edge` + `backend`, ADR-0023 pattern)
      -> SafeImageFetcher (SSRF guard + IP/redirect check + 10 MB stream cap + timeouts)
      -> ImageSanitizer (magic bytes + exif_transpose + Pillow re-encode)
      -> Public S3 Bucket (UUID key)
      -> PostgreSQL (relative S3 key, never overwriting manual cover without explicit flag)

[Public Media Read Flow (Production)]
Browser -> media.library-system.sr3da.ru (Host Nginx proxy_cache / RU CDN)
        --[HIT]--> cached AVIF/WebP/JPEG (immutable)
        --[MISS + proxy_cache_lock]--> imgproxy (portrait rs:fit presets + HMAC) -> S3 Public Bucket

[Local Dev Read Flow (USE_S3_STORAGE=false)]
Browser -> Django MEDIA_URL -> local FileSystemStorage (bypasses imgproxy)
```

### Поток 1: ручная загрузка сотрудником (Upload)

1. Сотрудник (`librarian` / `admin`) отправляет `multipart/form-data` через Django Admin или защищённую форму каталога (с CSRF и серверной проверкой `catalog.permissions`).
2. Host Nginx отсекает запросы тяжелее `11m` и применяет `limit_req`.
3. Синхронный application service `catalog` валидирует права и размер файла (`0 < size <= 10 MB`).
4. `ImageSanitizer` (синхронно, Pillow) проверяет magic bytes, габариты и полностью перекодирует изображение (удаляя EXIF, XMP и полиглоты).
5. `PublicS3Storage` загружает очищенные байты под UUID-ключом в публичный S3-бакет.
6. В PostgreSQL на модели `catalog.Book` сохраняется **только относительный ключ объекта S3** (например, `covers/2026/12/4f9c...jpg`) — без домена и параметров ресайза — вместе с доменным событием через `AuditRecorder`.

### Поток 2: программный приём по внешнему URL (AI / External Ingestion)

1. Основной контейнер `app` остаётся на внутренней сети `backend` (`internal: true`) без доступа в интернет ([compose.production.yaml](../compose.production.yaml)).
2. Загрузка обложек по внешним URL (из ИИ-поиска или каталогов вроде OpenLibrary / Google Books) выполняется из выделенного ops/worker-контейнера с сетью `edge` (по паттерну `sync-directory` из [ADR-0023](adr/0023-college-directory-sync-ports-and-adapters.md)) либо путём передачи уже проверенных байтов во внутренний ingestion-сервис.
3. `SafeImageFetcher` скачивает ресурс с SSRF-защитой, строгими таймаутами и потоковой отсечкой по `10 MB` *до* загрузки тела в RAM.
4. Далее байты проходят **ровно тот же** `ImageSanitizer` → `PublicS3Storage` → сохранение относительного ключа в PostgreSQL.
5. Невалидные, битые или подозрительные ответы отклоняются без записи в S3 и БД.

### Поток 3: чтение публичных обложек (Production)

1. Django Templates / HTMX рендерят URL обложки через единый URL-билдер вида `https://media.library-system.sr3da.ru/<hmac_signature>/<preset>/plain/s3://<bucket>/<key>`.
2. Запрос попадает на **host Nginx** (`proxy_cache` на диске) или внешний российский CDN. При `HIT` файл отдаётся напрямую без участия `imgproxy` и S3.
3. При `MISS` Nginx (с `proxy_cache_lock`) отправляет один запрос в контейнер `imgproxy`.
4. `imgproxy` забирает оригинал из S3, применяет портретный `rs:fit`-пресет, выбирает оптимальный формат по заголовку `Accept` (AVIF / WebP / исходный) и отдаёт ответ с `Cache-Control: public, max-age=31536000, immutable`.

### Поток 4: локальная разработка (`USE_S3_STORAGE=false`)

1. В локальном окружении Django переключается на `FileSystemStorage` (`MEDIA_ROOT` / `MEDIA_URL`).
2. URL-билдер обложек при `USE_S3_STORAGE=false` **обходит `imgproxy`** и возвращает прямой локальный `MEDIA_URL/<key>`, чтобы разработчику не приходилось поднимать S3 и `imgproxy` для базовой работы с каталогом.
3. При интеграционном тестировании медиа-контура (`USE_S3_STORAGE=true`) используется полный путь S3 + `imgproxy`.

---

## 3. Слой хранения (S3 Origin) и бюджет VPS

### Выбор движка хранилища

Учитывая ресурсные ограничения текущего VPS (1–2 vCPU, ~2 ГБ RAM, см. [ARCHITECTURE.md](ARCHITECTURE.md) и [compose.production.yaml](../compose.production.yaml)):

- **Приоритет для production — управляемый российский S3:** **Selectel S3**, **Yandex Object Storage** или **Timeweb Cloud S3**.
  - Не потребляет RAM/CPU/диск на боевой ВМ рядом с PostgreSQL, Valkey и Gunicorn.
  - Для объёмов библиотечных обложек (единицы гигабайт) стоимость минимальна, а эксплуатационная надёжность и долговечность значительно выше локального диска.
- **Self-hosted S3 (запасной вариант только при расширении ресурсов ВМ):** **Garage** (Rust, AGPLv3) или **SeaweedFS** (Go, Apache 2.0).
  - Требует отдельного блочного тома/диска, смонтированного по `UUID` в `/etc/fstab` (`defaults,noatime,nofail`), и отдельного off-site бэкапа (`rclone sync`) — локальный диск на той же ВМ off-site бэкапом не считается.

### Параметры публичного бакета

| Параметр | Публичный бакет (`covers` / `default`) |
| --- | --- |
| **Назначение** | Обложки книг каталога |
| **Управление доступом** | Bucket Policy или приватный origin с read-only ключом для `imgproxy` (`default_acl=None`) |
| **Отдача пользователю** | Только через `media.*` (`imgproxy` + edge cache), без прямого раскрытия внутренних URL |
| **Ключи доступа** | Отдельная пара `S3_PUBLIC_*` с минимальными правами (write для приложения/ingestion, read-only для `imgproxy`) |
| **Заголовок объекта** | `Cache-Control: public, max-age=31536000, immutable` |

### Требования к `django-storages`, `boto3` и моделям

- Конфигурация описывается через словарь `STORAGES` (Django 6.x) с бэкендом `storages.backends.s3.S3Storage`.
- Для совместимости с `boto3 >= 1.36` и не-AWS S3 обязательно передавать единый `botocore.config.Config`:
  - `signature_version="s3v4"`
  - `s3={"addressing_style": "path"}` (для Garage / SeaweedFS) или `"virtual"` (для облачных провайдеров при поддержке)
  - `request_checksum_calculation="when_required"`
  - `response_checksum_validation="when_required"`
- На модели `catalog.Book` рекомендуется хранить чистый относительный ключ в `CharField` (например, `cover_key = models.CharField(max_length=255, blank=True, default="")`), а не привязывать конкретный класс storage к миграциям. Если используется `ImageField`/`FileField`, передавать хранилище строго через callable, чтобы класс не попадал в файлы миграций.
- При `USE_S3_STORAGE=false` используется `django.core.files.storage.FileSystemStorage`.

---

## 4. Контракт безопасного приёма изображений

### Лимиты и валидация

| Уровень | Ограничение | Назначение |
| --- | --- | --- |
| **Host Nginx** | `client_max_body_size 11m` + `limit_req` | Защита от флуда и переполнения памяти до Python |
| **Django** | `FILE_UPLOAD_MAX_MEMORY_SIZE = 2 MB`, `DATA_UPLOAD_MAX_MEMORY_SIZE = 10 MB` | Сброс крупных загрузок во временный файл (`/tmp`) вместо RAM |
| **`SafeImageFetcher`** | Только `http(s)`, SSRF-фильтр IP, `<= 3` редиректов, streaming cap `10 MB`, `connect <= 3s / read <= 10s / total <= 15s` | Безопасное скачивание обложек по внешним URL (ИИ / каталоги) |
| **`ImageSanitizer`** | Magic bytes (`JPEG`, `PNG`, `WEBP`), сторона `<= 6000 px`, площадь `<= 25 MP` (`Image.MAX_IMAGE_PIXELS`) | Защита от подмены MIME, XSS (запрет SVG) и pixel bombs |

### Контракт `SafeImageFetcher` (для URL от ИИ и внешних каталогов)

1. Разрешены только схемы `https://` и `http://` (приоритет `https://`) и стандартные порты `80`/`443`; любые `file://`, `data:`, `ftp://`, пользовательские порты отклоняются.
2. Перед установкой соединения выполняется DNS-резолв, и все возвращённые адреса проверяются через `ipaddress`: запрещаются `private`, `loopback`, `link_local` (включая cloud metadata `169.254.169.254`), `multicast`, `reserved`, `unspecified` для IPv4 и IPv6.
3. Защита от DNS rebinding: соединение устанавливается по проверенному IP (или с проверкой peer IP на каждый хоп).
4. Редиректы либо запрещены, либо ограничены максимум `3` хопами с полной повторной проверкой схемы/хоста/IP для каждого `Location`.
5. Чтение тела ответа идёт потоково чанками с жёсткой отсечкой при превышении `10 MB` (заголовку `Content-Length` не доверяем).
6. Явные таймауты (`connect <= 3s`, `read <= 10s`, общий бюджет `<= 15s`) и bounded retry только на временные сетевые ошибки (`tenacity` + `pybreaker` по аналогии с [ADR-0023](adr/0023-college-directory-sync-ports-and-adapters.md), в соответствии с `NFR-CONC-03`).

### Пайплайн `ImageSanitizer` (единый для ручной загрузки и URL ingestion)

1. **Игнорирование метаданных клиента/источника:** `Content-Type` и исходное имя файла не используются при принятии решений и формировании ключа.
2. **Проверка сигнатуры и габаритов:** определение формата по magic bytes (допускаются только `JPEG`, `PNG`, `WEBP`; SVG, TIFF, BMP, анимированные GIF и прочие типы отклоняются), проверка ширины/высоты `<= 6000 px` и площади `<= 25 MP`.
3. **Очистка и нормализация:** `ImageOps.exif_transpose` (фиксация ориентации) с последующей полной перекодировкой в Pillow (`JPEG Q88 progressive` / `PNG optimize` / `WebP Q88`) без переноса EXIF/XMP/IPTC и служебных PNG-чанков.
4. **Именование ключей:** `covers/{YYYY}/{MM}/{uuid4_hex}.{canonical_ext}` с `file_overwrite=False`.
5. **Синхронное исполнение:** без `sync_to_async`, без DI-контейнера; `ImageSanitizer` и storage передаются явно или получаются через простые factory-функции модуля (как в `accounts/runtime.py`).

---

## 5. Трансформация на лету (`imgproxy`)

### Защита от DDoS-ресайза (обязательно)

Произвольные размеры в открытых URL запрещены. Обязательно комбинировать оба механизма:

- **Режим строгих пресетов (`IMGPROXY_ONLY_PRESETS=true`):** `imgproxy` принимает только заранее описанные имена пресетов.
- **HMAC-подпись URL (`IMGPROXY_KEY` + `IMGPROXY_SALT`):** ссылки подписываются на стороне Django в синхронном URL-билдере `catalog`.

### Каталог портретных пресетов для книжных обложек

Книжные обложки имеют вертикальные пропорции (~2:3) и содержат текст (название, автора, издательство) у верхнего и нижнего краёв. Использование `rs:fill` (кроп) обрезает типографику, поэтому для обложек применяется **`rs:fit`**:

| Пресет | Параметры обработки | Назначение |
| --- | --- | --- |
| `cover_thumb` | `rs:fit:240:360/q:80` | Миниатюры в таблицах Django Admin и компактных списках |
| `cover_card` | `rs:fit:400:600/q:82` | Карточки книг в каталоге и результатах поиска |
| `cover_detail` | `rs:fit:800:1200/q:85` | Детальная страница книги |
| `cover_og` *(опционально)* | `rs:fit:1200:630/q:85/f:jpg` | Явный JPEG для превью в мессенджерах (Telegram, VK) |

### Согласование форматов, сетевая изоляция и лимиты VPS

- Включены `IMGPROXY_ENABLE_WEBP_DETECTION=true`, `IMGPROXY_ENABLE_AVIF_DETECTION=true`, `IMGPROXY_STRIP_METADATA=true`, `IMGPROXY_USE_S3=true`.
- `imgproxy` запускается в Docker Compose без публикации порта наружу (либо слушает только `127.0.0.1` для host Nginx), с read-only S3-ключами на публичный бакет и `no-new-privileges:true`.
- Для защиты бюджетного VPS задаются явные ресурсные ограничения:
  - `IMGPROXY_CONCURRENCY=2`
  - `IMGPROXY_MAX_SRC_RESOLUTION=25` (мегапиксели)
  - `IMGPROXY_MAX_SRC_FILE_SIZE=10485760` (10 МБ)
  - Docker limits: `cpus: "0.5"`, `memory: 256M`, `pids: 64`.

---

## 6. Кэширование и доставка (Edge Layer)

### Этап 1 (MVP и средний трафик): host Nginx с `proxy_cache` на `media.*`

В текущей схеме деплоя ([deploy/compose.host-proxy.yaml](../deploy/compose.host-proxy.yaml), [deploy/host-proxy/nginx.library-system.sr3da.ru.conf.example](../deploy/host-proxy/nginx.library-system.sr3da.ru.conf.example)) контейнерный Caddy обслуживает Django-приложение, а **host Nginx** терминирует TLS на хосте. Дисковый `proxy_cache` для отдельного поддомена `media.library-system.sr3da.ru` (без cookies основного домена) размещается именно в **host Nginx** перед `imgproxy` (не пытаясь эмулировать дисковый кэш внутри штатного Caddy).

Обязательные требования к конфигу Nginx:

- **Раздельный ключ кэша по формату (`Accept`):** нельзя кэшировать AVIF/WebP и JPEG под одним ключом.

```nginx
map $http_accept $img_fmt {
    default      "orig";
    "~*avif"     "avif";
    "~*webp"     "webp";
}
```

Ключ кэша:

```nginx
proxy_cache_key "$host$uri$is_args$args|$img_fmt";
```

Ответ дополняется заголовком `Vary: Accept`.

- **Защита от thundering herd:** `proxy_cache_lock on; proxy_cache_lock_age 5s; proxy_cache_lock_timeout 5s;`.
- **Отказоустойчивость:** `proxy_cache_use_stale error timeout updating http_500 http_502 http_503 http_504;` и `proxy_cache_background_update on;`.
- **Сроки кэширования:** `proxy_cache_valid 200 30d;`, `proxy_cache_valid 400 403 404 1m;`.
- **Неизменяемость:** имена файлов содержат UUID, пресеты версионируются → `Cache-Control: public, max-age=31536000, immutable`. Инвалидация старых файлов не требуется: новая обложка получает новый ключ.
- **Трассировка:** проброс `X-Request-ID` и вывод `X-Cache-Status` (`HIT` / `MISS` / `STALE`) в JSON-логи Nginx.

### Этап 2 (Масштабирование): внешний российский CDN

Подключение внешнего CDN (**Selectel CDN**, **Yandex Cloud CDN** или **EdgeЦентр**) выполняется без изменений в коде приложения при наступлении любого из триггеров:

- Исходящий медиа-трафик стабильно превышает `300–500 GB/мес` или упирается в полосу ВМ.
- 95-й перцентиль TTFB за пределами региона сервера превышает `300–400 ms` и бьёт по LCP.
- Требуется выделенная L7 DDoS-защита на периметре медиа-домена.

**Порядок миграции на Этап 2:**

1. Перевести текущий Nginx-кэш в origin-хост (`media-origin.library-system.sr3da.ru`) и ограничить доступ к нему (по IP CDN или секретному заголовку).
2. Настроить CDN-ресурс с учётом `Vary: Accept` (или нормализации `Accept` на edge) и подключить TLS-сертификат на `media.library-system.sr3da.ru`.
3. Переключить DNS-запись `media.library-system.sr3da.ru` на CNAME провайдера CDN.

---

## 7. Политика очистки «осиротевших» объектов в S3 (Orphan GC)

Поскольку ключи объектов неизменяемы (`UUID`), замена обложки вручную или повторный прогон ИИ оставляют прежний объект в S3.

- **На горячем пути (при сохранении `Book`) синхронное удаление старого объекта из S3 не выполняется:** это исключает проблему dual-write (откат транзакции PostgreSQL после уже удалённого файла в S3) и не удлиняет HTTP-запрос.
- **На этапе запуска (до ~2 GB / ~5 000 объектов):** накопление старых версий допускается как осознанный временный компромисс при ограниченном бюджете.
- **Плановая очистка (production hardening):** management-команда `cleanup_orphan_covers` по `systemd`-таймеру (рядом с `cleanup_auth_state` и `sync_college_directory`) в ops-контейнере с сетью `edge`:
  - получает список ключей с префиксом `covers/` в S3 старше безопасного grace-окна (например, `24h`, чтобы не задеть текущие незавершённые загрузки);
  - сравнивает с актуальным множеством `catalog_book.cover_key` в PostgreSQL;
  - удаляет неиспользуемые объекты с dry-run режимом и структурированным логированием количества удалённых ключей.

---

## 8. Контракт переменных окружения

| Сервис | Переменные | Назначение |
| --- | --- | --- |
| **Django (`app` / `ops`)** | `USE_S3_STORAGE`, `S3_ENDPOINT_URL`, `S3_REGION_NAME`, `S3_ADDRESSING_STYLE` | Переключение S3 / `FileSystemStorage` и параметры подключения |
| **Django (`app` / `ops`)** | `S3_PUBLIC_BUCKET`, `S3_PUBLIC_ACCESS_KEY`, `S3_PUBLIC_SECRET_KEY` | Публичный бакет обложек (write-ключ) |
| **Django (`app` / `ops`)** | `IMGPROXY_BASE_URL`, `IMGPROXY_KEY`, `IMGPROXY_SALT` | Сборка HMAC-подписанных URL для `imgproxy` (при `USE_S3_STORAGE=true`) |
| **Django (`ops`)** | `COVER_FETCH_CONNECT_TIMEOUT`, `COVER_FETCH_READ_TIMEOUT`, `COVER_FETCH_MAX_BYTES` | Таймауты и лимит размера для `SafeImageFetcher` |
| **`imgproxy`** | `IMGPROXY_KEY`, `IMGPROXY_SALT`, `IMGPROXY_ONLY_PRESETS`, `IMGPROXY_PRESETS` | Защита от ресайз-DoS и список портретных `rs:fit` пресетов |
| **`imgproxy`** | `IMGPROXY_USE_S3`, `IMGPROXY_S3_ENDPOINT`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION` | Read-only доступ к публичному S3-бакету |
| **`imgproxy`** | `IMGPROXY_ENABLE_WEBP_DETECTION`, `IMGPROXY_ENABLE_AVIF_DETECTION`, `IMGPROXY_MAX_SRC_RESOLUTION`, `IMGPROXY_MAX_SRC_FILE_SIZE`, `IMGPROXY_CONCURRENCY` | Автоформаты, защита от image bombs и лимит нагрузки на VPS |

---

## 9. Наблюдаемость, бэкапы и критерии приёмки (DoD)

### Мониторинг и бэкапы

- **Логи:** JSON-формат в `stdout` для Nginx (`cache_status`, `upstream_time`, `request_id`) и Django (`structlog` по контракту [ADR-0020](adr/0020-structured-logging-contract.md), без секретов и URL с креденшлами).
- **Доступность:** `healthcheck` контейнера `imgproxy` + внешняя проверка контрольной обложки через `media.*` (например, Uptime Kuma).
- **Бэкапы:** при использовании управляемого S3 включается версионирование/репликация или периодическая выгрузка метаданных; при self-hosted S3 обязателен ежедневный `systemd`-таймер `rclone sync` во внешний бакет с отдельным ключом + еженедельная проверка целостности.

### Критерии приёмки (Definition of Done при реализации)

- [ ] **Ручная загрузка и санитайзер:** текстовый файл с расширением `.jpg`, SVG или изображение тяжелее `10 MB` отклоняются (`415` / `413` / `400`); валидный JPEG с GPS-тегами и EXIF-поворотом сохраняется в S3 правильно повёрнутым и полностью без EXIF.
- [ ] **Безопасный URL ingestion (`SafeImageFetcher`):** попытки скачать `http://127.0.0.1/...`, `http://169.254.169.254/...`, приватные адреса RFC1918, цепочку из `> 3` редиректов или поток тяжелее `10 MB` отклоняются до записи в S3 и без загрузки тела целиком в RAM.
- [ ] **Изоляция данных и локальный режим:** в БД хранится только относительный S3-ключ; при `USE_S3_STORAGE=false` приложение работает локально на `FileSystemStorage` и отдаёт обложки через `MEDIA_URL` в обход `imgproxy`.
- [ ] **Защита и пресеты `imgproxy`:** запрос с произвольными размерами вне разрешённых пресетов или с неверной HMAC-подписью возвращает `403` / `404`; портретные обложки масштабируются через `rs:fit` без обрезки названия и автора.
- [ ] **Кэш и форматы:** повторный запрос отдаёт `X-Cache-Status: HIT` без обращения к `imgproxy`; клиент с `Accept: image/avif` получает `image/avif`, а клиент без поддержки WebP/AVIF получает JPEG без отравления кэша.
- [ ] **Отказоустойчивость:** при временной остановке контейнера `imgproxy` ранее закэшированные обложки продолжают отдаваться с кодом `200` (`X-Cache-Status: STALE`), а при недоступности S3/медиа основной каталог и выдача книг продолжают работать.
