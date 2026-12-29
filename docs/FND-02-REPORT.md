# FND-02 — evidence / handoff по проверке изоляции Compose-окружений

Дата проверки: 2026-12-17 (локальное время VM)
Хост: Linux VM (`vbox`), пользователь `ilya`.

## 1. Итог

**FND-02 подтверждён на SHA `ec84eb2ce3876cf9555353d68fc8ab634098f525`.**

Проверка выполнена не статически: подняты два реальных Compose-проекта
(`library-fnd-02-a` и `library-fnd-02-b`) из двух worktree на одном SHA,
подтверждены разные проекты/порты/БД/credentials, изоляция PostgreSQL и Valkey,
неизменность B при перезапуске A, отсутствие published-портов у postgres/valkey,
локальность портов приложений, удаление только A с сохранностью B, изоляция
worktree/веток/ENV, а также две отдельные CLI-сессии OpenCode.

Секреты и credentials (пароли БД, `DJANGO_SECRET_KEY`, токены) в отчёт не включены.

## 2. Среда и фактические версии

ОС/архитектура:
- `Fedora Linux 40 (Workstation Edition)`, `x86_64`, kernel `6.14.5-100.fc40.x86_64`
- Свободное место на `/` до запуска: ~18G; после сборки/прогона: 16G (59% занято на 39G)
- `sudo` требует пароль (не использовался); `systemd` активен; доступ в интернет есть
- Пользователь `ilya` уже в группе `docker`; `/var/run/docker.sock` доступен, `docker version` работает без интерактива

Установленные/обновлённые инструменты (в `~/.local/bin`, PATH добавлен в `~/.zshenv`, `~/.zshrc`, `~/.bashrc`):
- `just` обновлён с 1.40.0 до **1.46.0**
- `uv` обновлён с 0.6.14 до **0.11.16**
- Node.js обновлён с v20.19.1 до **v24.24.0**, npm **11.21.3**
- Docker Engine уже был установлен: **28.1.1** (client/server, API 1.49)
- Docker Compose plugin: **v2.35.1**
- git: **2.49.0**

Фактические выводы:
```text
$ docker version --format 'Client={{.Client.Version}} Server={{.Server.Version}} API={{.Server.APIVersion}}'
Client=28.1.1 Server=28.1.1 API=1.49
$ docker compose version
Docker Compose version v2.35.1
$ just --version
just 1.46.0
$ uv --version
uv 0.11.16 (x86_64-unknown-linux-gnu)
$ node --version
v24.24.0
$ npm --version
11.21.3
```

## 3. SHA и worktree

Репозиторий клонирован из `https://github.com/Cewerty/library-system.git` в
`/home/ilya/library-fnd-02`, ветка `integration/mvp`, ожидаемый и фактический SHA совпали.

```text
$ git -C /home/ilya/library-fnd-02 rev-parse HEAD
ec84eb2ce3876cf9555353d68fc8ab634098f525

$ git -C /home/ilya/library-fnd-02 worktree list
/home/ilya/library-fnd-02    ec84eb2 [integration/mvp]
/home/ilya/library-fnd-02-a  ec84eb2 [fnd-02-a]
/home/ilya/library-fnd-02-b  ec84eb2 [fnd-02-b]
```

Оба worktree созданы от одного SHA:

```text
$ git -C /home/ilya/library-fnd-02-a rev-parse HEAD
ec84eb2ce3876cf9555353d68fc8ab634098f525
$ git -C /home/ilya/library-fnd-02-b rev-parse HEAD
ec84eb2ce3876cf9555353d68fc8ab634098f525
```

После всех проверок оба worktree чистые (0 dirty; `.env` и артефакты установки игнорируются Git).

## 4. Несекретные параметры `.env`

Созданы игнорируемые `.env` в обоих worktree по разделу 3 гайда (значения — только локальные тестовые).
Проверка игнорирования: `git -C /home/ilya/library-fnd-02-a check-ignore -v .env` →
`.gitignore:19:.env	.env`. В `git status` `.env` не появлялся.

| Параметр | A | B |
|---|---|---|
| `COMPOSE_PROJECT_NAME` | `library-fnd-02-a` | `library-fnd-02-b` |
| `APP_PORT` | `18002` | `18003` |
| `POSTGRES_DB` | `library_dev_a` | `library_dev_b` |
| `POSTGRES_USER` | `library_a` | `library_b` |
| `POSTGRES_TEST_DB` | `library_test_a` | `library_test_b` |
| `POSTGRES_TEST_USER` | `library_test_a` | `library_test_b` |

Пароли БД и `DJANGO_SECRET_KEY` различаются между A и B, в отчёт не включены.

## 5. Установка и запуск окружений

В каждом worktree выполнено:

```text
$ just install
uv sync --locked        # успешно, 71 пакет разрешён, 68 установлен
npm ci                  # успешно, added 38 packages, 0 vulnerabilities

$ just compose-up
docker compose up -d --build --wait   # успешно в обоих окружениях
```

Образы `postgres:18.7-alpine@sha256:5a7b...` и `valkey/valkey:9.2.2-alpine3.25@sha256:ae04...`
скачаны напрямую из Docker Hub с pinned digest (зеркало `mirror.gcr.io` не потребовалось).
Сборка `app` из `Dockerfile` прошла в обоих проектах, оба стека поднялись и стали `healthy`.

### Health/readiness

```text
$ curl -fsS -w ' HTTP=%{http_code}\n' http://127.0.0.1:18002/healthz
{"status": "ok"} HTTP=200
$ curl -fsS -w ' HTTP=%{http_code}\n' http://127.0.0.1:18002/readyz
{"status": "ok"} HTTP=200
$ curl -fsS -w ' HTTP=%{http_code}\n' http://127.0.0.1:18003/healthz
{"status": "ok"} HTTP=200
$ curl -fsS -w ' HTTP=%{http_code}\n' http://127.0.0.1:18003/readyz
{"status": "ok"} HTTP=200
```

### Контейнеры, сети, volumes, порты

`docker compose -p library-fnd-02-a ps` / `-b ps`: в каждом проекте 3 контейнера
(`app`, `postgres`, `valkey`) в статусе `Up ... (healthy)`, имена с префиксами
`library-fnd-02-a-` и `library-fnd-02-b-`.

Порты:
```text
$ docker compose -p library-fnd-02-a port postgres 5432
no port 5432/tcp for container library-fnd-02-a-postgres-1   (exit 1)
$ docker compose -p library-fnd-02-a port valkey 6379
no port 6379/tcp for container library-fnd-02-a-valkey-1     (exit 1)
$ docker compose -p library-fnd-02-b port postgres 5432
no port 5432/tcp for container library-fnd-02-b-postgres-1   (exit 1)
$ docker compose -p library-fnd-02-b port valkey 6379
no port 6379/tcp for container library-fnd-02-b-valkey-1     (exit 1)
$ docker compose -p library-fnd-02-a port app 8000
127.0.0.1:18002
$ docker compose -p library-fnd-02-b port app 8000
127.0.0.1:18003
```

`docker ps`:
- `library-fnd-02-a-app-1` → `127.0.0.1:18002->8000/tcp`
- `library-fnd-02-b-app-1` → `127.0.0.1:18003->8000/tcp`
- postgres/valkey в обоих проектах — колонка PORTS пустая

`ss -ltn`:
```text
LISTEN 0 4096 127.0.0.1:18002 0.0.0.0:*
LISTEN 0 4096 127.0.0.1:18003 0.0.0.0:*
```
(имя процесса в `ss -ltnp` не отображается без root, но адреса/порты подтверждены,
а bindings контейнеров подтверждены `docker ps`/`compose port`).

Volumes/networks до удаления:
```text
library-fnd-02-a_postgres_data
library-fnd-02-a_valkey_data
library-fnd-02-b_postgres_data
library-fnd-02-b_valkey_data
library-fnd-02-a_backend, library-fnd-02-a_edge
library-fnd-02-b_backend, library-fnd-02-b_edge
```

## 6. Изоляция данных PostgreSQL и Valkey

PostgreSQL:
```text
$ docker compose -p library-fnd-02-a exec -T postgres psql -U library_a -d library_dev_a -c \
  "CREATE TABLE IF NOT EXISTS fnd02_isolation_probe (id text PRIMARY KEY); INSERT INTO fnd02_isolation_probe (id) VALUES ('A') ON CONFLICT DO NOTHING;"
CREATE TABLE
INSERT 0 1
$ docker compose -p library-fnd-02-b exec -T postgres psql -U library_b -d library_dev_b -c \
  "CREATE TABLE IF NOT EXISTS fnd02_isolation_probe (id text PRIMARY KEY); INSERT INTO fnd02_isolation_probe (id) VALUES ('B') ON CONFLICT DO NOTHING;"
CREATE TABLE
INSERT 0 1
$ docker compose -p library-fnd-02-a exec -T postgres psql -U library_a -d library_dev_a -c \
  "SELECT id FROM fnd02_isolation_probe ORDER BY id;"
 id
----
 A
(1 row)
$ docker compose -p library-fnd-02-b exec -T postgres psql -U library_b -d library_dev_b -c \
  "SELECT id FROM fnd02_isolation_probe ORDER BY id;"
 id
----
 B
(1 row)
```

Valkey:
```text
$ docker compose -p library-fnd-02-a exec -T valkey valkey-cli SET fnd02:probe A
OK
$ docker compose -p library-fnd-02-b exec -T valkey valkey-cli GET fnd02:probe
(пустой ответ / nil до записи)
$ docker compose -p library-fnd-02-b exec -T valkey valkey-cli SET fnd02:probe B
OK
$ docker compose -p library-fnd-02-a exec -T valkey valkey-cli GET fnd02:probe
A
$ docker compose -p library-fnd-02-b exec -T valkey valkey-cli GET fnd02:probe
B
$ docker compose -p library-fnd-02-a exec -T valkey valkey-cli KEYS 'fnd02:*'
fnd02:probe
$ docker compose -p library-fnd-02-b exec -T valkey valkey-cli KEYS 'fnd02:*'
fnd02:probe
```

Вывод: A видит только маркер `A`, B — только `B`; Valkey-ключи независимы.

## 7. Перезапуск A

```text
$ docker compose -p library-fnd-02-a restart postgres valkey app
 Container library-fnd-02-a-valkey-1  Started
 Container library-fnd-02-a-postgres-1 Started
 Container library-fnd-02-a-app-1     Started

$ docker compose -p library-fnd-02-a exec -T postgres psql -U library_a -d library_dev_a \
  -c "SELECT id FROM fnd02_isolation_probe;"
 A

$ docker compose -p library-fnd-02-b exec -T postgres psql -U library_b -d library_dev_b \
  -c "SELECT id FROM fnd02_isolation_probe;"
 B

$ docker compose -p library-fnd-02-a exec -T valkey valkey-cli GET fnd02:probe
A
$ docker compose -p library-fnd-02-b exec -T valkey valkey-cli GET fnd02:probe
B
```

После ожидания готовности приложения:
```text
$ curl -fsS -w ' HTTP=%{http_code}\n' http://127.0.0.1:18002/readyz
{"status": "ok"} HTTP=200
$ curl -fsS -w ' HTTP=%{http_code}\n' http://127.0.0.1:18003/readyz
{"status": "ok"} HTTP=200
$ curl -fsS http://127.0.0.1:18002/healthz; echo
{"status": "ok"}
$ curl -fsS http://127.0.0.1:18003/healthz; echo
{"status": "ok"}
```

Контейнеры B не перезапускались: `StartedAt` и `RestartCount=0` до и после операции совпали
(`app=2026-12-16T22:16:46.796372977Z`, `postgres=2026-12-16T22:16:14.445765777Z`,
`valkey=2026-12-16T22:16:14.493413789Z`). Перезапуск A не повлиял на данные и доступность B.

Примечание: первый `curl /readyz` A сразу после `restart` вернул connection reset (HTTP 000),
пока `app` ещё стартовал (`health: starting`). После ожидания готовности получен HTTP 200;
`postgres`/`valkey` A к этому моменту были `healthy`. Это штатный старт процесса, не дефект изоляции.

## 8. Удаление A и сохранность B

Перед удалением убедились в принадлежности проекта:
```text
$ cd /home/ilya/library-fnd-02-a
$ docker compose -p library-fnd-02-a config --volumes
postgres_data
valkey_data
$ docker ps --filter "label=com.docker.compose.project=library-fnd-02-a" --format '{{.Names}}\t{{.Status}}'
library-fnd-02-a-app-1	Up ... (healthy)
library-fnd-02-a-postgres-1	Up ... (healthy)
library-fnd-02-a-valkey-1	Up ... (healthy)
```

Удаление только A:
```text
$ docker compose -p library-fnd-02-a down -v --remove-orphans
 Container library-fnd-02-a-app-1  Removed
 Container library-fnd-02-a-postgres-1  Removed
 Container library-fnd-02-a-valkey-1  Removed
 Volume library-fnd-02-a_valkey_data  Removed
 Volume library-fnd-02-a_postgres_data  Removed
 Network library-fnd-02-a_backend  Removed
 Network library-fnd-02-a_edge  Removed
```

Проверка после удаления:
- контейнеры A (`label=com.docker.compose.project=library-fnd-02-a`): отсутствуют
- networks A (`library-fnd-02-a_*`): отсутствуют
- volumes A (`library-fnd-02-a_*`): отсутствуют
- порт `18002` больше не слушается
- B продолжает работать: `docker compose -p library-fnd-02-b ps` — все 3 сервиса `Up ... (healthy)`
- `curl http://127.0.0.1:18003/readyz` → `{"status": "ok"}` HTTP=200
- PostgreSQL B: `SELECT id FROM fnd02_isolation_probe` → `B`
- Valkey B: `GET fnd02:probe` → `B`
- volumes/networks B на месте: `library-fnd-02-b_postgres_data`, `library-fnd-02-b_valkey_data`,
  `library-fnd-02-b_backend`, `library-fnd-02-b_edge`

## 9. Изоляция worktree/веток/ENV и сессии OpenCode

Worktree/файлы:
- создан файл `/home/ilya/library-fnd-02-a/fnd02-worktree-probe-a.txt` с маркером
- проверено, что `/home/ilya/library-fnd-02-b/fnd02-worktree-probe-a.txt` не существует
- после проверки probe-файл удалён; worktree остались чистыми
- ветки разные: `fnd-02-a` и `fnd-02-b`, обе на `ec84eb2...`; `.env` у каждого свои и игнорируются Git

Две независимые CLI-сессии OpenCode (неинтерактивный `opencode run`, короткий read-only prompt «Reply with exactly OK»):
- в `/home/ilya/library-fnd-02-a`: session ID `ses_d7f0f1d5fffe3IfN2txnh0BB9v` (`FND-02 session A probe`), ответ `OK`, exit 0
- в `/home/ilya/library-fnd-02-b`: session ID `ses_d7f0efe91ffe1eVLNeZ9Yx8SPt` (`FND-02 session B probe`), ответ `OK`, exit 0

Текущая рабочая сессия, выполнявшая проверку: `ses_d7f1e4c43ffexe5HkFe6OD6AFV`
(`OPENCODE_SESSION_ID` из окружения; токены/секреты не фиксировались).

Ограничение: все worktree являются linked worktree одного git-репозитория, поэтому
OpenCode показывает общий project-scoped список сессий из любого worktree
(`opencode session list` видит все три ID). Сами сессии имеют разные ID и запускались
из разных рабочих каталогов; отдельного длительного интерактивного агента в каждом worktree
не запускали — использованы независимые CLI-сессии с read-only prompt.

## 10. Очистка

После сбора доказательств остановлен и удалён только собственный проект B:
```text
$ cd /home/ilya/library-fnd-02-b
$ docker compose -p library-fnd-02-b config --volumes
valkey_data
postgres_data
$ docker compose -p library-fnd-02-b down -v --remove-orphans
 ... все контейнеры, volumes и networks B удалены
```

Итоговое состояние:
- контейнеры `library-fnd-02-*` — нет
- networks `library-fnd-02-*` — нет
- volumes `library-fnd-02-*` — нет
- ports `18002`, `18003` — не слушаются
- чужие контейнеры/volumes/projects не затрагивались; `docker system prune` не выполнялся

Worktree `/home/ilya/library-fnd-02-a` и `/home/ilya/library-fnd-02-b` сохранены для возобновления
(чистые, с локальными игнорируемыми `.env`; `.venv`/`node_modules` также игнорируются).
Ветки `fnd-02-a`/`fnd-02-b` не пушились и не мержились.

## 11. Возобновление сессии и ограничения

- Каталог-клон: `/home/ilya/library-fnd-02` (ветка `integration/mvp`, SHA `ec84eb2...`)
- Worktree A: `/home/ilya/library-fnd-02-a` (ветка `fnd-02-a`)
- Worktree B: `/home/ilya/library-fnd-02-b` (ветка `fnd-02-b`)
- Возобновление текущей сессии: `cd /home/ilya/library-fnd-02 && opencode --session ses_d7f1e4c43ffexe5HkFe6OD6AFV`
  (или из канонического checkout того же git-проекта; сессии OpenCode привязаны к git-проекту)
- Возобновление CLI-сессий: `cd /home/ilya/library-fnd-02-a && opencode --session ses_d7f0f1d5fffe3IfN2txnh0BB9v`,
  `cd /home/ilya/library-fnd-02-b && opencode --session ses_d7f0efe91ffe1eVLNeZ9Yx8SPt`
- Инструменты `just`, `uv`, `node`, `npm` установлены в `~/.local/bin`; PATH добавлен в
  `~/.zshenv`, `~/.zshrc`, `~/.bashrc` (для новых shell-сессий доступны без ручного export)
- Docker уже работал у пользователя через группу `docker`; перелогин не потребовался
- Ограничение: в `ss -ltnp` без root не отображается имя процесса, но bindings подтверждены Docker
- Ограничение: сессии OpenCode имеют общий project-scoped список для linked worktrees (см. §9)
- Ничего не пушилось и не мержилось в GitHub; изменения в репозиторий не коммитились

## 12. Краткий чек-лист приёмки FND-02

- [x] Два разных Compose-проекта с разными `COMPOSE_PROJECT_NAME`/`APP_PORT`
- [x] Два worktree на одном известном SHA `ec84eb2...`
- [x] Разные PostgreSQL DB/пользователи и разные runtime/test credentials, разные Valkey-проекты
- [x] Запись в PostgreSQL/Valkey A не видна B (и наоборот)
- [x] Перезапуск сервисов A не меняет данные и доступность B
- [x] PostgreSQL/Valkey не опубликованы на хост; app слушает только `127.0.0.1:18002/18003`
- [x] Удаление A (`down -v --remove-orphans`) удаляет только A; B, его данные и health остаются
- [x] Изоляция worktree/веток/ENV; две отдельные сессии OpenCode зафиксированы
- [x] Версии, SHA, команды, фактические результаты и путь возобновления зафиксированы без секретов
- [x] Временные тестовые окружения A и B остановлены и удалены; чужие ресурсы не затронуты
