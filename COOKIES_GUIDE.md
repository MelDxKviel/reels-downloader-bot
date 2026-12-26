# Настройка cookies для YouTube и Instagram

Cookies позволяют боту загружать материалы, к которым есть доступ у вашего аккаунта,
например видео YouTube с ограничением по возрасту или публикации закрытого профиля Instagram.

## Обновление через бота

> ⚠️ Cookies дают доступ к сеансу. Используйте отдельный аккаунт и только доверенного
> бота. Сеанс общий для загрузок всех пользователей. Файл проходит через
> [облачный чат Telegram](https://telegram.org/faq#q-so-how-do-you-encrypt-data) без
> сквозного шифрования. Бот попытается удалить сообщение с файлом, но не гарантирует
> удаление всех копий. Для обновления без Telegram подойдут файлы на сервере,
> GitHub Actions или [синхронизация по SSH](./scripts/README.md).

1. Если ваш ID есть в `ADMIN_USERS`, отправьте `/cookies` в личном чате с ботом
   и выберите обновление Instagram или YouTube.
2. Войдите в аккаунт только на сайте в браузере. Никогда не отправляйте боту
   пароли и коды подтверждения.
3. Экспортируйте cookies **только текущего сайта** в формате Netscape (`.txt`) или
   JSON из расширения браузера (`.json`). Отправьте файл **документом** в течение **5 минут**
   после выбора сайта. Максимальный размер — **256 КиБ**.

Бот проверит формат, домен, срок действия и запросит подтверждение сеанса у сайта.
При отказе прежний файл останется на месте. Если сайт не дал однозначного ответа,
можно в течение **2 минут** подтвердить замену вручную. После сохранения новые
загрузки сразу используют этот сеанс. Перезапуск не нужен.

В `/cookies` видны источник и срок действия, если он указан. Сайт может отозвать
сеанс раньше. В любой момент нажмите кнопку проверки для нужной платформы.

## Экспорт cookies из браузера

YouTube может менять cookies в открытых вкладках. По [рекомендации yt-dlp](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies)
войдите в YouTube в единственной вкладке нового приватного окна. В той же вкладке
откройте [robots.txt](https://www.youtube.com/robots.txt), экспортируйте cookies
`youtube.com` и сразу закройте окно.

### Chrome / Chromium / Edge / Brave

1. Установите расширение **[Get cookies.txt LOCALLY](https://chrome.google.com/webstore/detail/get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc)**.
2. Откройте сайт, на котором вы авторизованы (youtube.com или instagram.com).
3. Выберите экспорт только для текущего сайта и сохраните файл.

### Firefox

1. Установите расширение **[cookies.txt](https://addons.mozilla.org/en-US/firefox/addon/cookies-txt/)**.
2. Откройте нужный сайт в авторизованном состоянии.
3. Выберите экспорт только для текущего сайта и сохраните файл.

## Где хранятся cookies и как вернуться к файлам на сервере

Файлы из `/cookies` хранятся в `./cookies/managed/instagram.txt` и
`./cookies/managed/youtube.txt`. В обоих вариантах Docker Compose для них выделен
постоянный том `managed_cookies:/app/cookies/managed`. Ограничьте доступ к каталогу
и резервным копиям. Не добавляйте файлы cookies в Git.

Для каждой платформы файл из бота имеет приоритет даже после перезапуска или
синхронизации через GitHub Actions и SSH. Чтобы вернуться к файлу из переменной
окружения, выберите сброс в `/cookies` и подтвердите его. Бот удалит только свою
копию для выбранного сайта. Если другого файла нет, загрузки продолжатся без cookies.

Для прямой настройки через переменные окружения нужен **Netscape TXT** с первой строкой
`# Netscape HTTP Cookie File`. JSON при загрузке через `/cookies` бот преобразует сам.

### Запуск локально (`.env`)

Положите нужные файлы в корень проекта и укажите пути в `.env`.

```env
YT_COOKIES_FILE=./cookies.txt
INSTA_COOKIES_FILE=./instagram-cookies.txt
```

Задавать обе переменные необязательно — укажите только те, что нужны.

### Запуск через Docker Compose

Оба файла Compose уже подключают эти файлы в режиме «только чтение».

| Платформа | Путь на хосте по умолчанию | Переменная для смены пути | Путь в контейнере |
|---|---|---|---|
| YouTube | `./cookies.txt` | `YT_COOKIES_FILE_HOST_PATH` | `/app/cookies.txt` |
| Instagram | `./instagram-cookies.txt` | `INSTA_COOKIES_FILE_HOST_PATH` | `/app/instagram-cookies.txt` |

---

## Обновление Instagram через GitHub Actions

В репозитории есть ручной GitHub Actions workflow `Sync Instagram Cookies`. Он получает
cookies из зашифрованного GitHub secret, проверяет Netscape-формат и срок действия `sessionid`,
атомарно заменяет файл на сервере и пересоздаёт контейнер бота. Значения cookies в логи не
выводятся.

Один раз авторизуйте [GitHub CLI](https://cli.github.com/) командой `gh auth login`. Затем из
корня репозитория можно прочитать cookies прямо из Firefox:

```bash
uv run python scripts/publish_instagram_cookies.py --browser firefox
```

Или передать Netscape-файл, экспортированный расширением браузера:

```bash
uv run python scripts/publish_instagram_cookies.py \
  --cookie-file ~/Downloads/instagram.com_cookies.txt
```

Скрипт оставляет только домены `instagram.com`, требует непросроченный `sessionid`, обновляет
secret `INSTA_COOKIES_GZIP_B64` через stdin и запускает workflow. Поэтому SSH с локального
компьютера не нужен — сервер использует уже настроенные deploy-secrets GitHub Actions.

Для одной проверки без изменений:

```bash
uv run python scripts/publish_instagram_cookies.py --browser firefox --dry-run
```

---

## Устранение проблем

**Ошибка `does not look like a Netscape format cookies file`**
— файл экспортирован в неверном формате. Убедитесь, что первая строка начинается с `# Netscape HTTP Cookie File`.

**Cookies не применяются, в логах нет ошибок**
— проверьте активный источник в `/cookies`. Для файлов из переменных окружения сверяйте
относительные пути с директорией запуска бота.

**Ошибка `Sign in` или `login_required` несмотря на cookies**
— проверьте сеанс в `/cookies`. Если сайт его отклонил, войдите в аккаунт заново и повторите экспорт.

**YouTube: «Sign in to confirm you're not a bot»**
— даже активный сеанс не гарантирует доступ к конкретному ролику. Повторите экспорт
из нового приватного окна по [инструкции yt-dlp](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies).
