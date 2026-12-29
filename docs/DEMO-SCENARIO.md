# Демонстрация внутреннего MVP

Документ описывает два независимых способа показа библиотечной системы без публичного хостинга:

1. ручной прогон на локальном Compose-стенде с синтетическими данными и записью экрана;
2. автоматическую запись видео сквозного сценария через Playwright (артефакт CI).

Публичный DNS/HTTPS и доступ из интернета для демонстрации не требуются. Используются только синтетические книги и пользователи.

## 1. Ручной прогон

### Подготовка локального стенда

Нужны Docker Desktop/Engine с Compose v2, `just`, `uv`, Node 24 (см. `README.md`). Из корня репозитория:

```powershell
# Windows PowerShell (Linux/macOS: cp .env.example .env)
Copy-Item .env.example .env
just install
just compose-up
just compose migrate
just compose-demo-seed
```

`compose-demo-seed` запускает `scripts/seed_demo.py` внутри контейнера `app` и создаёт идемпотентный синтетический набор:

- 5 книг и 9 экземпляров (часть экземпляров `DAMAGED`, чтобы показать недоступность);
- пользователей `demo_admin`, `demo_librarian`, `demo_reader`, `demo_reader2`;
- один активный заём `demo_reader` на экземпляр `DEMO-001-1`, чтобы сразу показать кабинет и возврат.

Скрипт отказывается работать с production/test/QA-базами; повторный запуск не создаёт дублей. Адрес приложения — `http://127.0.0.1:18001` (или `APP_PORT` из `.env`). Браузеры Chrome/Edge/Firefox считают localhost доверенным для Secure-cookie; если конкретный браузер всё же не сохраняет вход, используйте локальный HTTPS-стенд из `deploy/runbook.md` §8.

### Синтетические учётные данные

| Роль | Логин | Пароль | Вход |
|---|---|---|---|
| Администратор | `demo_admin` | `demo-admin-password-2026` | `/admin/login/` |
| Библиотекарь | `demo_librarian` | `demo-librarian-password-2026` | `/admin/login/` |
| Читатель (есть активный заём) | `demo_reader` | `demo-reader-password-2026` | `/auth/login/` |
| Второй читатель | `demo_reader2` | `demo-reader2-password-2026` | `/auth/login/` |

Для нового читателя в сценарии регистрации используйте, например, `demo_new_reader` и пароль `demo-new-reader-password-2026` (политика требует 15–128 символов).

### Сценарий записи (5–7 минут)

Запись экрана: OBS Studio, Xbox Game Bar (`Win+G`), ShareX или аналог; 1280×800/1920×1080, 30 fps. Ролик не коммитить в Git — передать файл принимающему (Telegram/диск/личное сообщение).

1. **0:00–0:40. Анонимный каталог.**
   - Открыть `/catalog/`, показать список книг и доступность.
   - Найти «Алгоритмы», открыть карточку книги, показать автора, категорию, ISBN и доступное количество.
   - Показать фильтр по категории «Программирование».
2. **0:40–1:30. Самостоятельная регистрация читателя.**
   - Открыть `/auth/register/`, зарегистрировать `demo_new_reader` (пароль `demo-new-reader-password-2026` и подтверждение).
   - Войти под новым читателем, показать `/account/` с пустым списком займов.
   - Выйти (кнопка выхода) или открыть окно инкогнито для следующей роли.
3. **1:30–2:30. Библиотекарь выдаёт книгу.**
   - Войти на `/admin/login/` как `demo_librarian`.
   - Открыть `/admin/circulation/loan/issue/`, указать читателя `demo_new_reader`, выбрать экземпляр (например, «Основы PostgreSQL»), показать due_date по умолчанию (+14 дней) и сохранить.
   - Показать карточку созданного займа и список `/admin/circulation/loan/active/`.
4. **2:30–3:30. Читатель видит заём.**
   - Войти как `demo_new_reader`, открыть `/account/` — показать активный заём, книгу, срок возврата и статус.
   - Дополнительно можно войти как `demo_reader` и показать засеянный активный заём.
5. **3:30–4:30. Библиотекарь оформляет возврат.**
   - Снова войти как `demo_librarian`, открыть заём и действие возврата, выбрать состояние `OK`, сохранить.
   - Показать сообщение/карточку «Возврат займа».
6. **4:30–5:15. История читателя и доступность.**
   - Войти как `demo_new_reader`, открыть `/account/` — заём в статусе «Возвращён», активных 0.
   - Открыть каталог и показать, что доступное количество вернулось к прежнему.
7. **5:15–6:00. Администратор и аудит.**
   - Войти на `/admin/login/` как `demo_admin`, открыть `/admin/audit/auditevent/`.
   - Показать события `user.registered`, `loan.issued`, `loan.returned` и фильтр по сущности/действию.

Во время записи не показывать реальные персональные данные, пароли реальных аккаунтов и содержимое `.env`/логов.

## 2. Автоматическая запись видео (Playwright + CI)

Сценарий: `tests/e2e/demo/demo.spec.ts`  
Конфиг: `playwright.demo.config.ts` (медленный темп `slowMo: 200`, `recordVideo` 1280×800)  
Сервер: существующий HTTPS QA-стенд `scripts/qa_e2e_server.py` с реальными PostgreSQL/Valkey и синтетическим seed.

Локальный запуск (нужны PostgreSQL/Valkey на loopback и QA-переменные):

```powershell
# Windows PowerShell
$env:QA_E2E_DB="library_demo_e2e"
$env:QA_E2E_CONFIRM_TEST_DB="1"
$env:QA_E2E_PORT="18443"
just playwright-demo

# Linux/macOS/CI
QA_E2E_DB=library_demo_e2e QA_E2E_CONFIRM_TEST_DB=1 QA_E2E_PORT=18443 just playwright-demo
```

Результат: `test-results/demo-video/library-system-demo.webm` (в `test-results/`, который исключён из Git).

В CI GitHub Actions шаг `Record automated demo video` выполняется в job `Quality gate (PostgreSQL 18 + Valkey 9.2)` после `just playwright-qa`; видео загружается артефактом `library-system-demo-video` со сроком хранения 14 дней. Скачать без публичного хостинга:

```shell
gh run download <run-id> --name library-system-demo-video --dir demo-video
```

Автоматический ролик не заменяет обязательный `just playwright-qa`: это отдельный демонстрационный сценарий для показа и передачи файла.
