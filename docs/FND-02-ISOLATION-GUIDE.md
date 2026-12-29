# FND-02 — гайд по проверке и закрытию изоляции окружений

Документ описывает воспроизводимую проверку FND-02 на машине с Docker Compose runtime.
Без реального запуска Compose-проектов FND-02 не считается закрытым: статической проверки
`compose.yaml` недостаточно.

Основание: `docs/ROADMAP.md` (карточка FND-02 и §4), `AGENTS.md`, `compose.yaml`,
`justfile`, `.env.example`.

## 1. Что именно нужно доказать

Для двух независимых worktree на одном известном SHA нужно подтвердить:

1. Подняты два разных Compose-проекта с разными `COMPOSE_PROJECT_NAME` и `APP_PORT`.
2. Запись тестовой строки в окружении A не видна в окружении B (PostgreSQL и Valkey).
3. Перезапуск сервисов в A не меняет данные и доступность B.
4. Порты не конфликтуют; PostgreSQL и Valkey не опубликованы на хост; приложения
   доступны только на своих loopback-портах.
5. Удаление тестового окружения A затрагивает только проект A; проект B, его данные
   и доступность остаются нетронутыми.
6. Две независимые сессии работают в своих worktree, не смешивая файлы, ветки и ENV.
7. В handoff зафиксированы версии, SHA, команды, фактические результаты и способ
   восстановления сессии. Секреты и credentials в handoff не попадают.

## 2. Предварительные условия

- Docker Engine/Desktop с Compose v2 и работающим Linux-контура́ми (локально Linux либо
  Docker Desktop + WSL2). Проверка: `docker version`, `docker compose version`.
- Свободное место на диске Docker data-root. На Windows при переполненном `C:` перенесите
  data-root на другой диск до запуска (Docker Desktop → Settings → Resources → Disk image
  location / data-root) и убедитесь, что WSL2 доступен.
- `git`, `just` 1.46+, `uv` 0.11.16, Node 24.
- Два worktree на одном проверяемом SHA, например:

```powershell
git -c safe.directory=E:/library-system -C E:/library-system status --short --branch
git -c safe.directory=E:/library-system -C E:/library-system rev-parse HEAD
git -c safe.directory=E:/library-system -C E:/library-system worktree list
```

Для FND-02 можно использовать два уже существующих worktree на одном SHA
(`E:/library-system` и `E:/library-worktrees/fnd-03`) либо создать отдельные
`E:/library-worktrees/fnd-02-a` и `E:/library-worktrees/fnd-02-b` от проверенного SHA.
Зафиксируйте выбранный SHA в handoff.

## 3. Изолированные `.env` для A и B

В каждом worktree создайте свой игнорируемый Git файл `.env` на основе `.env.example`.
Значения ниже — только локальные тестовые, не production secrets.

Окружение A (`E:/library-system/.env`):

```dotenv
COMPOSE_PROJECT_NAME=library-fnd-02-a
APP_PORT=18002

DJANGO_DEBUG=true
DJANGO_SECRET_KEY=insecure-local-test-only-secret-key-change-me-a-0123456789
JWT_SECRET_KEY=insecure-local-test-only-jwt-secret-key-change-me-a-0123456789
TRUSTED_PROXY_IPS=
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
DJANGO_CSRF_TRUSTED_ORIGINS=http://localhost:18002,http://127.0.0.1:18002
DJANGO_TIME_ZONE=Asia/Yekaterinburg

POSTGRES_DB=library_dev_a
POSTGRES_USER=library_a
POSTGRES_PASSWORD=insecure-local-test-only-password-a
POSTGRES_HOST=postgres
POSTGRES_PORT=5432
POSTGRES_TEST_DB=library_test_a
POSTGRES_TEST_USER=library_test_a
POSTGRES_TEST_PASSWORD=insecure-test-only-password-a

VALKEY_URL=redis://valkey:6379/0
LOG_LEVEL=INFO
```

Окружение B (`E:/library-worktrees/fnd-03/.env`):

```dotenv
COMPOSE_PROJECT_NAME=library-fnd-02-b
APP_PORT=18003

DJANGO_DEBUG=true
DJANGO_SECRET_KEY=insecure-local-test-only-secret-key-change-me-b-0123456789
JWT_SECRET_KEY=insecure-local-test-only-jwt-secret-key-change-me-b-0123456789
TRUSTED_PROXY_IPS=
DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1
DJANGO_CSRF_TRUSTED_ORIGINS=http://localhost:18003,http://127.0.0.1:18003
DJANGO_TIME_ZONE=Asia/Yekaterinburg

POSTGRES_DB=library_dev_b
POSTGRES_USER=library_b
POSTGRES_PASSWORD=insecure-local-test-only-password-b
POSTGRES_HOST=postgres
POSTGRES_PORT=5432
POSTGRES_TEST_DB=library_test_b
POSTGRES_TEST_USER=library_test_b
POSTGRES_TEST_PASSWORD=insecure-test-only-password-b

VALKEY_URL=redis://valkey:6379/0
LOG_LEVEL=INFO
```

Проверьте, что `.env` не попадает в Git (`git status --short`), а проекты, порты,
имена БД и тестовые credentials различаются.

## 4. Запуск двух окружений

В каждом worktree установите зависимости из lockfiles и поднимите Compose:

```powershell
cd E:/library-system
just install
just compose-up

cd E:/library-worktrees/fnd-03
just install
just compose-up
```

Проверьте контейнеры и порты:

```powershell
docker compose -p library-fnd-02-a ps
docker compose -p library-fnd-02-b ps
docker compose -p library-fnd-02-a port postgres 5432
docker compose -p library-fnd-02-a port valkey 6379
Get-NetTCPConnection -State Listen |
  Where-Object LocalPort -in 18002,18003 |
  Select-Object LocalAddress,LocalPort,OwningProcess
```

Ожидается:

- имена контейнеров, networks и volumes имеют префиксы `library-fnd-02-a_` и
  `library-fnd-02-b_`;
- у `postgres` и `valkey` нет опубликованных host-портов;
- `app` слушает только `127.0.0.1:18002` и `127.0.0.1:18003` соответственно;
- `Invoke-RestMethod http://127.0.0.1:18002/healthz` и `.../readyz` (и аналогично
  для 18003) возвращают успешный статус.

## 5. Проверка изоляции данных

### PostgreSQL

Создайте тестовую таблицу и вставьте разные маркеры в A и B:

```powershell
docker compose -p library-fnd-02-a exec -T postgres psql -U library_a -d library_dev_a -c "CREATE TABLE IF NOT EXISTS fnd02_isolation_probe (id text PRIMARY KEY); INSERT INTO fnd02_isolation_probe (id) VALUES ('A') ON CONFLICT DO NOTHING;"
docker compose -p library-fnd-02-b exec -T postgres psql -U library_b -d library_dev_b -c "CREATE TABLE IF NOT EXISTS fnd02_isolation_probe (id text PRIMARY KEY); INSERT INTO fnd02_isolation_probe (id) VALUES ('B') ON CONFLICT DO NOTHING;"
```

Убедитесь, что A видит только `A`, а B — только `B`:

```powershell
docker compose -p library-fnd-02-a exec -T postgres psql -U library_a -d library_dev_a -c "SELECT id FROM fnd02_isolation_probe ORDER BY id;"
docker compose -p library-fnd-02-b exec -T postgres psql -U library_b -d library_dev_b -c "SELECT id FROM fnd02_isolation_probe ORDER BY id;"
```

### Valkey

```powershell
docker compose -p library-fnd-02-a exec -T valkey valkey-cli SET fnd02:probe A
docker compose -p library-fnd-02-b exec -T valkey valkey-cli GET fnd02:probe
docker compose -p library-fnd-02-b exec -T valkey valkey-cli SET fnd02:probe B
docker compose -p library-fnd-02-a exec -T valkey valkey-cli GET fnd02:probe
```

Ожидается: в B `GET fnd02:probe` до записи возвращает `(nil)`; после записи A и B
хранят собственные значения и не видят чужих ключей.

## 6. Проверка перезапуска и удаления

### Перезапуск A

```powershell
docker compose -p library-fnd-02-a restart postgres valkey app
docker compose -p library-fnd-02-a ps
docker compose -p library-fnd-02-a exec -T postgres psql -U library_a -d library_dev_a -c "SELECT id FROM fnd02_isolation_probe;"
docker compose -p library-fnd-02-b exec -T postgres psql -U library_b -d library_dev_b -c "SELECT id FROM fnd02_isolation_probe;"
Invoke-RestMethod http://127.0.0.1:18002/readyz
Invoke-RestMethod http://127.0.0.1:18003/readyz
```

Ожидается: данные A сохранились после перезапуска; B продолжает отвечать и сохраняет
свои данные; остановка/перезапуск A не влияет на доступность B.

### Удаление A

Перед удалением убедитесь, что проект A — именно ваш временный тестовый проект:

```powershell
docker compose -p library-fnd-02-a config --volumes
docker ps --filter "label=com.docker.compose.project=library-fnd-02-a"
```

Удалите только проект A и его volumes:

```powershell
docker compose -p library-fnd-02-a down -v --remove-orphans
```

Проверьте, что:

- контейнеры, networks и volumes A удалены;
- `docker compose -p library-fnd-02-b ps` показывает работающие сервисы B;
- `http://127.0.0.1:18003/readyz` отвечает успешно;
- маркер `B` в PostgreSQL и ключ `fnd02:probe` в Valkey проекта B на месте.

Не используйте глобальные `docker system prune` или удаление volumes без привязки к
`library-fnd-02-a`, чтобы не задеть чужие окружения.

## 7. Проверка сессий и handoff

- Запустите две независимые сессии OpenCode в разных worktree; зафиксируйте ID сессий
  без токенов/паролей.
- Убедитесь, что изменения/файлы одной сессии не появляются в другом worktree, а ветки
  не пересекаются.
- В handoff приложите:
  - базовый SHA и `git worktree list`;
  - версии `docker version`, `docker compose version`, `just --version`, `uv --version`,
    `node --version`;
  - несекретные параметры `.env` (project name, port, DB names, users);
  - команды и фактические результаты всех проверок выше;
  - результат удаления A и сохранности B;
  - путь возобновления сессии и оставшиеся ограничения.

После успешной проверки зафиксируйте SHA, на котором она выполнена, как подтверждённый
для FND-02 и передайте его интегратору/владельцу. До этого FND-02 остаётся открытым.
