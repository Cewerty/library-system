# ADR 0003: Server-driven UI на Django Templates, HTMX и Stimulus

## Дата: 14-12-2026

## Статус: Accepted

## Контекст

Нужны каталог, формы выдачи/возврата и личный кабинет с доступными состояниями loading/error/empty. Основная логика должна оставаться на сервере, а небольшой бюджет и короткий эксперимент не оправдывают отдельный SPA и публичный REST API. При этом интерфейсу нужны частичные обновления и локальная интерактивность.

## Решение

Принято решение использовать **Django Templates/Partials + HTMX + Stimulus с TypeScript strict + Tailwind, сборку через Vite**, потому что Django остаётся источником истины, HTML рендерится на сервере, а клиент отвечает только за локальное поведение.

### Детали реализации

1. HTMX отправляет запросы и заменяет серверные HTML fragments; обычные URL и формы остаются fallback там, где это утверждено в SPEC.
2. Stimulus-контроллеры небольшие и типизированные; бизнес-правила и предметное состояние в браузер не переносятся.
3. После HTMX swaps проверяются lifecycle контроллеров, отсутствие дублированных обработчиков и очистка слушателей/таймеров.
4. Обязательны семантический HTML, labels, keyboard navigation, видимый focus и loading/error/empty/success states.
5. Alpine.js, SPA и UI kit без необходимости не добавляются. Для быстрого прототипирования владелец выбрал `django-crispy-forms` с `crispy-tailwind` для рендеринга пользовательских Django-форм и daisyUI для общих CSS-компонентов поверх Tailwind 4. FND-04 включает шаблоны и используемые классы crispy-tailwind в обнаружение исходников Tailwind и проверяет production-сборку с daisyUI. Валидация, сообщения об ошибках и CSRF остаются в Django. HTMX и Stimulus отвечают за согласованный контракт браузерного взаимодействия.
6. FEAT-04 использует `django-unfold` как тему Django Admin. Вход, database-backed staff session, CSRF, RBAC, read-only аудит и вызов общих application services подчиняются согласованному Admin-контракту. Публичный CSS и тема Admin имеют отдельные точки подключения.
7. По Q12 `django-htmx` определяет вид HTML-ответа для обычного запроса и HTMX. Серверные проверки доступа и CSRF общие. `django-filter` применяет явные фильтры к уже разрешённым queryset каталога и журнала аудита. Варианты кэшируемых ответов, зависящие от HTMX, различаются по `Vary: HX-Request`.

## Альтернативы

* **SPA (React/Vue) + REST API:**
  * *Плюсы:* богатая клиентская интерактивность и отдельный frontend toolchain.
  * *Минусы:* два источника состояния, больше API/security work, дублирование логики; вне scope MVP.
* **Только классические Django forms без HTMX/Stimulus:**
  * *Плюсы:* минимум JavaScript и сборки.
  * *Минусы:* больше полных перезагрузок и менее удобные динамические состояния.

## Последствия

### Положительные

* [+] RBAC, валидация и доступность вычисляются на сервере.
* [+] Меньше клиентского состояния и объёма frontend-кода.
* [+] Частичные обновления сохраняются без отдельного API.

### Отрицательные

* [-] Нужно тестировать взаимодействие HTMX lifecycle и Stimulus, а не только изолированный JS.
* [-] Добавляется frontend build и quality gate `tsc --noEmit`.

## Ссылки

* [ARCHITECTURE — AD-03](../ARCHITECTURE.md)
* [SPEC — AC-CAT-03 и AC-UI-01](../SPEC.md)
* [crispy-tailwind — шаблоны и сборка стилей](https://django-crispy-forms.github.io/crispy-tailwind/getting_started.html)
* [daisyUI 5 — Tailwind CSS 4](https://daisyui.com/docs/upgrade/)
* [Unfold — подключение темы Django Admin](https://unfoldadmin.com/docs/installation/quickstart/)
* [django-htmx — middleware и кэширование](https://django-htmx.readthedocs.io/en/latest/middleware.html)
* [django-filter — FilterSet](https://django-filter.readthedocs.io/en/stable/guide/usage.html)
* [ROADMAP — FND-04](../ROADMAP.md)
