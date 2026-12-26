# 🎬 Reels Downloader Bot

> A Telegram bot for downloading videos from YouTube, Instagram Reels, TikTok, X (Twitter), and Twitch Clips.
> Built with **aiogram 3.x** + **yt-dlp**, PostgreSQL statistics, and an access control system.

![Python](https://img.shields.io/badge/Python-3.14.8-blue?logo=python&logoColor=white)
![aiogram](https://img.shields.io/badge/aiogram-3.x-2CA5E0?logo=telegram&logoColor=white)
![yt-dlp](https://img.shields.io/badge/yt--dlp-latest-red)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17-336791?logo=postgresql&logoColor=white)
[![CI](https://github.com/meldxkviel/reels-downloader-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/meldxkviel/reels-downloader-bot/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/meldxkviel/reels-downloader-bot/branch/main/graph/badge.svg)](https://codecov.io/gh/meldxkviel/reels-downloader-bot)

[🇷🇺 Русская версия](./README_RU.md)

---

## 📋 Table of Contents

- [Features](#-features)
- [Quick Start](#-quick-start)
- [Configuration](#-configuration)
- [Local Setup](#-local-setup-via-uv)
- [Docker Compose](#-docker-compose)
- [Bot Commands](#-bot-commands)
- [Cookies (YouTube & Instagram)](#-cookies-youtube--instagram)

---

## ✨ Features

| Feature | Description |
|---|---|
| 📥 **Multi-platform** | YouTube, Instagram Reels, TikTok, X (Twitter), Twitch Clips |
| 📎 **Batch downloads** | `/batch` downloads up to five links in order, with a completion summary |
| ✂️ **Video fragments** | `/trim` extracts a chosen interval as MP4 with sound |
| ⚡ **Download cache** | Repeated links are served instantly from local cache |
| 🔐 **Access control** | Whitelist system: only added users can use the bot |
| 🪄 **Inline mode** | Send videos from any chat: `@bot_name <url>` |
| 🎥 **Video notes** | `/round` command — converts video to Telegram video note format |
| ↩️ **Convert by replying** | Reply to an existing video, file or link with `/mp3`, `/voice`, `/gif` or `/round` |
| 📊 **Statistics** | Per-platform and per-user download stats stored in PostgreSQL |
| 🌐 **Localization** | Interface in Russian and English; each user picks their language via `/language` |
| 🐳 **Docker Compose** | Bot + PostgreSQL launched with a single command |
| 🍪 **Cookies** | Admins can check and refresh YouTube and Instagram sessions via `/cookies` |

---

## 🚀 Quick Start

```bash
# 1. Clone the repository
git clone https://github.com/meldxkviel/reels-downloader-bot.git
cd reels-downloader-bot

# 2. Create .env file
cp .env.example .env  # or create manually (see Configuration section)

# 3. Launch via Docker Compose
docker compose up -d

# 4. Check logs
docker compose logs -f bot
```

---

## ⚙️ Configuration

Create a `.env` file in the project root:

```env
# Required
BOT_TOKEN=your_bot_token_from_botfather
ADMIN_USERS=123456789,987654321   # Comma-separated Telegram user IDs

# Database
DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/downloader_bot
POSTGRES_PASSWORD=postgres        # Docker Compose only

# Optional
DEFAULT_LANGUAGE=ru                      # Interface language: ru or en (default: ru)
DOWNLOAD_DIR=downloads                   # Directory for downloaded files
YT_COOKIES_FILE=./cookies.txt            # Cookies for age-restricted YouTube
INSTA_COOKIES_FILE=./instagram-cookies.txt  # Cookies for Instagram (private accounts)
VIDEO_STORAGE_CHAT_ID=-1001234567890     # Chat for inline pre-upload (fallback: first ADMIN_USERS)
DOWNLOAD_TIMEOUT=300                    # Download timeout, seconds
MAX_CONCURRENT_JOBS=3                   # Active downloads, conversions and searches
MAX_QUEUED_JOBS=12                      # Additional jobs allowed to wait
MAX_USER_JOBS=2                         # Active + queued jobs per user

# Docker Compose only
YT_COOKIES_FILE_HOST_PATH=./cookies.txt               # Host path to YouTube cookies
INSTA_COOKIES_FILE_HOST_PATH=./instagram-cookies.txt  # Host path to Instagram cookies
```

### Environment Variables

| Variable | Required | Description |
|---|:---:|---|
| `BOT_TOKEN` | ✅ | Bot token from [@BotFather](https://t.me/BotFather) |
| `ADMIN_USERS` | ✅ | Telegram user IDs of admins (comma-separated) |
| `DATABASE_URL` | ✅ | PostgreSQL connection string (async SQLAlchemy) |
| `POSTGRES_PASSWORD` | Docker | PostgreSQL password for Docker Compose |
| `DEFAULT_LANGUAGE` | ❌ | Default UI language (`ru` or `en`, default: `ru`) |
| `DOWNLOAD_DIR` | ❌ | File storage directory (default: `downloads`) |
| `YT_COOKIES_FILE` | ❌ | Path to Netscape cookies file for YouTube |
| `INSTA_COOKIES_FILE` | ❌ | Path to Netscape cookies file for Instagram |
| `VIDEO_STORAGE_CHAT_ID` | ❌ | Chat for temporary video upload in inline mode to obtain `file_id`. If not set, falls back to the first admin in `ADMIN_USERS` |
| `DOWNLOAD_TIMEOUT` | ❌ | Download timeout in seconds (default: `300`) |
| `MAX_CONCURRENT_JOBS` | ❌ | Maximum simultaneous downloads, conversions and searches (default: `3`) |
| `MAX_QUEUED_JOBS` | ❌ | Maximum waiting jobs beyond the active workers (default: `12`) |
| `MAX_USER_JOBS` | ❌ | Maximum active and queued jobs per user (default: `2`) |
| `GIF_FPS` | ❌ | Animation frame rate (default: `30`) |
| `GIF_MAX_DURATION` | ❌ | Maximum animation duration in seconds (default: `15`) |
| `GIF_MAX_SIZE` | ❌ | Maximum long-side animation resolution in pixels (default: `640`) |
| `GIF_CRF` | ❌ | H.264 quality; lower means better quality and larger files (default: `28`) |
| `CACHE_AUTOCLEAN_DEFAULT` | ❌ | Enable automatic cache cleanup until overridden in `/cache` (default: `false`) |
| `CACHE_MAX_AGE_HOURS` | ❌ | Cache retention until overridden in `/cache` (default: `168`, seven days) |
| `CACHE_CLEANUP_INTERVAL` | ❌ | Cleanup check interval in seconds (default: `3600`, minimum: `60`) |
| `YT_COOKIES_FILE_HOST_PATH` | Docker | Host path to YouTube cookies (mounted into container) |
| `INSTA_COOKIES_FILE_HOST_PATH` | Docker | Host path to Instagram cookies (mounted into container) |

> ⚠️ If `ADMIN_USERS` is empty, all admin commands will be unavailable.  
> ⚠️ Regular users must be added by an admin via `/adduser`.

---

## 💻 Local Setup (via uv)

Python **3.14.8** is pinned in `.python-version`, Docker and CI. Use a current version
of uv; it installs the selected interpreter automatically. Python 3.15 is not supported yet.

```bash
# 1. Install uv (package manager)
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Install the locked dependencies (also recreates an older Python environment)
uv sync --locked

# 3. Start the bot (schema is created automatically on first run)
uv run python -m src.main
```

`uv.lock` is versioned and used by local setup, CI and Docker. To update a dependency,
run `uv lock --upgrade-package yt-dlp` (replace the package name as needed), then
`uv sync --locked`, run the tests and commit the updated lockfile.

> 💡 Some video formats require **FFmpeg**. Without it, some downloads may fail (especially when audio and video streams need to be merged).  
> Install: `sudo apt install ffmpeg` (Linux) or `brew install ffmpeg` (macOS).

For local YouTube downloads, install [Deno](https://deno.com/) 2.3 or later and
check that `deno --version` works. Docker includes Deno. Keep the `default` and
`curl-cffi` extras of yt-dlp enabled for YouTube challenge solving and public
Instagram posts.

---

## 🐳 Docker Compose

```bash
# Start the bot and database
docker compose up -d

# Stream logs
docker compose logs -f bot

# Stop
docker compose down
```

**Under the hood:**
- `bot` — bot container (image from GitHub Container Registry)
- `db` — PostgreSQL 17 Alpine with health check
- Database data is stored in the `postgres_data` volume
- Downloaded files are mounted at `./downloads/`

Both Compose files pass `DEFAULT_LANGUAGE`, `VIDEO_STORAGE_CHAT_ID`, `GIF_*`, `CACHE_*`,
`DOWNLOAD_TIMEOUT` and the three `MAX_*_JOBS` limits from `.env` into the bot. After editing
these values, run `docker compose up -d bot` (add `-f docker-compose.local.yml` for a local
build). Cache preferences already saved through `/cache` take precedence over the initial
cleanup defaults.

---

## 📱 Bot Commands

### User Commands

| Command | Description |
|---|---|
| `/start` | Welcome message and brief instructions |
| `/help` | Command reference |
| `/id` | Show your Telegram user ID |
| `/download [url]` | Download video by URL (immediate or FSM waiting state) |
| `/batch [urls]` | Download up to five different links in one message |
| `/trim [start end] [url]` | Extract a video fragment up to 60 seconds long |
| `/mp3 [url]` | Download audio and send as an MP3 file |
| `/voice [url]` | Download audio and send as a Telegram voice message |
| `/gif [url]` | Download video and convert to a GIF |
| `/round [url]` | Download video and send as a video note (circle) |
| `/language` | Choose interface language (🇷🇺 Russian / 🇬🇧 English) |
| `/cache` | Show local cache info |
| `/clearcache` | Clear the local cache |

> 💡 You can also just send a URL in the chat — the bot will download it automatically.

To convert something already in the chat, **reply to that message** with `/mp3`,
`/voice`, `/gif` or `/round`, without arguments. This works with videos, documents
whose MIME type is `video/*`, and visible links in message text or captions.
`/voice` also accepts audio messages sent as music/files (`audio/*` documents).
For example, reply `/mp3` to a video the bot just sent to extract its audio.

An explicit URL after the command takes priority over the replied message. When
replying to a video with a link in its caption, the attached video is converted.
Unsupported replies show the usual input prompt; documents of an unsupported
type show a format error. The result is sent to the chat where the command was
called, and statistics/queue limits belong to the caller. Existing access rules,
conversion limits and Telegram file-download restrictions still apply. No new
configuration is needed; without a usable reply you can still send a source
after the command and cancel via its button.

### Twitch Clips

Send a link like `https://www.twitch.tv/CHANNEL/clip/CLIP_ID` or
`https://clips.twitch.tv/CLIP_ID`. Both links share a cache entry for the same
clip. Live streams and past broadcasts are unsupported.

### Video Fragments

Send `/trim 0:10 0:25 https://youtu.be/VIDEO_ID` to receive seconds 10–25 as a
playable MP4 with sound (if the source has audio). To use an existing video,
video document or link, reply to its message with `/trim 0:10 0:25`.
An explicit link after the interval takes priority over the reply.

You can also send `/trim` first: the bot remembers a replied source and asks for
the interval. Or send `/trim 10 25`, then a link or video file when prompted.
An uploaded video can carry the interval in its caption, such as `0:10 0:25`.
The cancel button dismisses input waiting and belongs to the caller.

Times accept whole seconds, `M:SS` or `H:MM:SS`. The end must follow the start
and stay within the source duration; fragments can be at most **60 seconds**.
Both the downloaded source and result must fit **50 MB**; Telegram's own file
download restrictions also apply to uploads. Photos and audio-only sources are
rejected. Video is encoded as H.264/AAC, fitted within 1280 pixels without
upscaling, with portrait geometry and preview images preserved.

No new settings are needed. This command uses the standard conversion quality,
existing access rules, bounded job queue and deadlines. Temporary sources,
fragments and previews are deleted after delivery or cancellation; the shared
media cache and inline results are preserved. `/trim` is available in bot chats.

### Batch Downloads

Send a list after `/batch`, separated by spaces or new lines:

```text
/batch https://youtu.be/VIDEO_ID
https://www.instagram.com/p/POST_ID/
https://x.com/user/status/POST_ID
```

You can also send `/batch` first, then the links in a single message. The cancel
button dismisses the input prompt; it does not interrupt downloads already running.
The bot accepts up to **five different supported links**, skips unsupported sites
and repeated URLs (including variants differing only in tracking parameters), and
preserves the first occurrence of each link. If the list exceeds the limit,
**nothing is downloaded**: shorten the list and send it again.

Each post is delivered in order as its usual video, photo or complete carousel.
An individual download or upload failure does not stop the remaining links. The
summary shows how many posts were sent and the positions of failed links in the
list after duplicates and unsupported sites have been removed, so you can retry
those links. Positions count posts, including whole carousels, rather than files.
Your quality profile, cache, per-user queue limits and the 50 MB file limit apply
to each link; statistics record each attempted post separately. No new settings
are needed. `/batch` works in bot chats; inline mode continues to accept one link.

### Inline Mode

In any chat (even where the bot isn't a member), type:

```
@bot_name https://www.youtube.com/shorts/XXXXXXXXXXX
```

Telegram will show a result card — select it and the media will be sent to the current chat under your name. Instagram photo carousels are delivered as native swipeable rich-message slideshows, including inline mode. Cached videos are delivered instantly. New URLs first show a "⏳ Loading…" placeholder that is replaced once downloaded.

> ⚙️ For the deferred scenario to work:
> - Enable inline mode in BotFather (`/setinline`)
> - Enable inline feedback (`/setinlinefeedback → 100%`)
> - Set `VIDEO_STORAGE_CHAT_ID` (any chat/channel where the bot can send and delete messages). Telegram doesn't allow uploading new files directly during an inline edit, so the bot first publishes media to the storage chat, retrieves reusable `file_id` values, inserts them into the inline video/photo or rich carousel, and deletes the intermediate messages. If `VIDEO_STORAGE_CHAT_ID` is not set, the fallback is the first admin's DM (`ADMIN_USERS[0]`).
>
> The whitelist also applies to inline queries: users not on the list will receive an empty response.

### Admin Commands

> Available only to users in `ADMIN_USERS`. Full reference: `/adminhelp`.

| Command | Description |
|---|---|
| `/adduser USER_ID` | Add a user (grant access) |
| `/hd USER_ID 720` | Set HD quality up to 720p for this user |
| `/hd USER_ID 1080` | Set Full HD quality up to 1080p for this user |
| `/hd USER_ID off` | Return this user to standard quality (480p target) |
| `/hd USER_ID` | Show the user's current quality profile |
| `/removeuser USER_ID` | Remove a user (revoke access) |
| `/users` | List all allowed users |
| `/stats` | Overall bot statistics by platform |
| `/userstats USER_ID` | Statistics for a specific user |
| `/cookies` | Check, update or reset Instagram and YouTube cookies in a private chat |
| `/adminhelp` | Admin command reference |

Quality profiles are stored in PostgreSQL and take effect on subsequent requests,
including after a restart. Everyone (including admins) starts with the 480p target;
use `/hd YOUR_ID 1080` to enable Full HD for yourself. Profiles apply to ordinary
links, `/download`, inline video and Shorts. Source photos keep their existing
quality, and MP3/voice/GIF/round conversions use the standard profile.

The resolution target uses the shorter side, so portrait Instagram Reels at
1080×1920 qualify as 1080p. The bot selects the best source format up to the target;
when none is available below it, it uses the smallest available format without
transcoding or upscaling. Known files over 50 MB are skipped during selection, and
the final file is also checked against the 50 MB limit. Quality profiles have
separate local media and Telegram file-ID caches. The existing queue, concurrency
limits and download deadlines apply to HD as well. `/hd` does not grant bot access.
The new `user_download_settings` table is created automatically on startup.

---

## 🍪 Cookies (YouTube & Instagram)

> ⚠️ Cookies grant access to your session. Use a dedicated account and a trusted bot.
> All users' downloads share this session. [Telegram cloud chats](https://telegram.org/faq#q-so-how-do-you-encrypt-data)
> lack end-to-end encryption. The bot tries to delete the upload message but cannot
> guarantee removal of every copy.

1. As an admin listed in `ADMIN_USERS`, send `/cookies` in a private chat with the bot
   and choose to update **Instagram** or **YouTube**.
2. Sign in on the website in your browser. Never send passwords or verification codes
   to the bot. Export cookies **only for the current site** as Netscape TXT or browser
   extension JSON.
3. Send the export as a **document** (up to **256 KiB**) within **5 minutes**.

The bot checks the session before saving. A rejection leaves the previous file intact.
If the check is inconclusive, you have **2 minutes** to confirm the change manually.
New downloads use the saved session immediately. Open `/cookies` to see the source
and expiry, if known, or run another check.

To reduce YouTube cookie rotation, use a fresh private window and close it right
after export. Follow the [yt-dlp export guide](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies).

The bot saves `instagram.txt` and `youtube.txt` in `./cookies/managed/`. Both Compose
files use the persistent volume `managed_cookies:/app/cookies/managed`. An upload
takes priority until you confirm a reset for that site in `/cookies`. The bot then
uses the corresponding Netscape file from `INSTA_COOKIES_FILE` or `YT_COOKIES_FILE`,
if available. [GitHub Actions for Instagram](./COOKIES_GUIDE.md) and
[SSH sync](./scripts/README.md) still update those fallback files.
