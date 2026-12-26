# Синхронизация куки → сервер (`sync_cookies.py`)

> Администратор из `ADMIN_USERS` может [обновить cookies через `/cookies`](../COOKIES_GUIDE.md)
> в личном чате с ботом. Файл из бота имеет приоритет над файлами, которые обновляют
> этот скрипт и GitHub Actions. Чтобы снова применять результаты синхронизации,
> подтверди сброс для нужной платформы в `/cookies`.

Скрипт автоматически выполняет четыре шага.

1. Получает куки **YouTube** и **Instagram** из твоего браузера (`yt-dlp --cookies-from-browser`).
2. Фильтрует их по доменам платформ.
3. Передаёт их по SSH на сервер с ботом, перезаписывая файл **на месте**.
4. При изменениях запускает `docker compose up -d` для сервиса бота.

Вся конфигурация — через переменные окружения. Запускается с твоей машины (Windows/macOS/Linux), сервер — Linux с Docker Compose.

## Требования

- **Python 3.14.8** и **yt-dlp** на твоей машине. Проще всего из корня проекта: `uv sync --locked` (uv использует `.python-version`, yt-dlp уже в зависимостях) и запускать через `uv run`.
- Доступ к серверу по SSH (те же координаты, что у `DEPLOY_*` в [`.github/workflows/cd.yml`](../.github/workflows/cd.yml)):
  - **по ключу** (по умолчанию) — нужен **OpenSSH client** (`ssh`) в `PATH`. На Windows 11: *Settings → Apps → Optional Features → OpenSSH Client*.
  - **по паролю** — нужен пакет **paramiko** (см. [SSH по паролю](#ssh-по-паролю)).
- Ты залогинен в YouTube/Instagram в выбранном браузере.

## Настройка

```bash
cp scripts/sync-cookies.env.example .env.sync
# заполни DEPLOY_HOST / DEPLOY_USER / DEPLOY_PATH и при необходимости остальное
```

Полный список переменных — в [`sync-cookies.env.example`](sync-cookies.env.example).

Оба SSH-транспорта проверяют ключ сервера по `~/.ssh/known_hosts` и отклоняют
неизвестный или изменившийся ключ до передачи cookies и пароля. Перед первым запуском
подключись вручную: `ssh -p PORT USER@HOST`. Сверь показанный fingerprint с ключом
из консоли сервера или панели хостинга и только после проверки сохрани его.
Для нестандартного порта запись в `known_hosts` должна относиться к `[HOST]:PORT`.

`DEPLOY_PATH` должен быть абсолютным Linux-путём к каталогу проекта. Пути файлов куки
допускаются относительные либо абсолютные **внутри этого каталога**; `..`, симлинки,
специальные файлы и непустые каталоги отклоняются. Это защищает файлы сервера от
ошибочного значения `YT_COOKIES_FILE_HOST_PATH` или `INSTA_COOKIES_FILE_HOST_PATH`.

## Запуск

```bash
# сухой прогон — собрать куки и показать, что уедет (в ./cookie-sync-preview/), ничего не заливая
uv run python scripts/sync_cookies.py --dry-run

# боевой прогон
uv run python scripts/sync_cookies.py

# только одна платформа
uv run python scripts/sync_cookies.py --platforms youtube

# другой env-файл / форс-рестарт
uv run python scripts/sync_cookies.py --env-file prod.env --restart always
```

`--help` покажет все флаги. Без `uv` — просто `python scripts/sync_cookies.py`.

## SSH по паролю

Если на сервер заходишь по паролю, а не по ключу:

1. Поставь `paramiko` (один раз) — любой вариант:
   ```bash
   uv add paramiko                                       # добавить в проект
   uv run --with paramiko python scripts/sync_cookies.py # или разово на запуск
   pip install paramiko                                  # или в системный python
   ```
2. Задай пароль в `.env.sync`:
   ```env
   DEPLOY_PASSWORD=твой_пароль
   ```

Как только `DEPLOY_PASSWORD` задан, скрипт переключается на paramiko: одно соединение
на весь прогон (пароль используется один раз), системный `ssh` уже не нужен. Если ключ
зашифрован — задай `DEPLOY_KEY_PASSPHRASE`.

> Надёжнее один раз настроить вход по ключу (`ssh-copy-id user@host`): пароль не хранится
> в файле и paramiko не нужен. Но парольный режим тоже рабочий — `.env.sync` уже в
> `.gitignore` и в коммит не попадёт.

## Первый запуск на сервере

Оба файла Compose уже подключают `./cookies.txt` и `./instagram-cookies.txt` по путям
`/app/cookies.txt` и `/app/instagram-cookies.txt`. Если меняешь пути на хосте, укажи
одинаковые значения `YT_COOKIES_FILE_HOST_PATH` и `INSTA_COOKIES_FILE_HOST_PATH`
в локальном `.env.sync` и серверном `.env`.

Запусти синхронизацию до первого `docker compose up -d` или заранее создай файлы в
`DEPLOY_PATH` командой `touch cookies.txt instagram-cookies.txt`. Иначе Docker может
создать на их месте каталоги. Скрипт заменяет только пустые каталоги.

## Автоматизация (куки протухают)

Сессии живут недолго — гоняй скрипт периодически.

**Windows (Task Scheduler):**
```powershell
$action  = New-ScheduledTaskAction -Execute "python" `
  -Argument "scripts\sync_cookies.py" -WorkingDirectory "C:\Users\Igor\Documents\projects\reels-downloader-bot"
$trigger = New-ScheduledTaskTrigger -Daily -At 9am
Register-ScheduledTask -TaskName "sync-bot-cookies" -Action $action -Trigger $trigger
```

**Linux/macOS (cron, ежедневно в 9:00):**
```cron
0 9 * * * cd /path/to/reels-downloader-bot && uv run python scripts/sync_cookies.py >> sync-cookies.log 2>&1
```

## Как это устроено / нюансы

- **Один дамп на все платформы.** Браузер хранит куки всех сайтов вместе, поэтому `yt-dlp`
  вызывается один раз, а дальше jar фильтруется по доменам каждой платформы.
- **Перезапись на месте.** Контент уходит на сервер через stdin (без проблем с длиной
  командной строки на Windows) и пишется поверх существующего файла (тот же inode) —
  смонтированный в контейнер файл обновляется без рестарта.
  Перед записью весь новый файл принимается во временный файл с правами `600`;
  при ошибке записи скрипт пытается восстановить прежнее содержимое в том же inode.
- **`RESTART_BOT=auto`** вызывает `docker compose up -d <service>` только при
  изменении куки. Команда заодно применяет изменения конфигурации Compose.
- **Приватность.** Скрипт отправляет на сервер cookies доменов `youtube.com`,
  `youtube-nocookie.com` и `google.com` для YouTube, `instagram.com` и `cdninstagram.com`
  для Instagram. Используй отдельный профиль браузера с выделенными аккаунтами.
  Для `/cookies` экспортируй только текущий сайт. Если YouTube часто меняет cookies,
  попробуй [экспорт из приватного окна](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies).
- **Chrome 127+ (App-Bound Encryption).** Если из Chrome/Edge/Brave куки не вытаскиваются —
  поставь `COOKIE_BROWSER=firefox`, закрой браузер на время выгрузки или укажи отдельный профиль.
