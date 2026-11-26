# AGENTS.md

This file provides guidance to coding agents working with this repository.

## Project Overview

A Telegram bot that downloads videos from YouTube, Instagram Reels, TikTok, and X/Twitter using `yt-dlp`. Built with Python 3.14.8, aiogram 3.x (async), SQLAlchemy async ORM, and PostgreSQL. Supports whitelist-based access control, per-user download statistics, format conversion (MP3, voice, GIF, video note), inline-mode downloads, and a bilingual interface (Russian / English) with per-user language preference.

## Commands

```bash
# Install dependencies
uv sync --locked

# Run locally
uv run python -m src.main

# Lint (ruff, 100 char line length, rules E/F/I/W)
uv run ruff check src/
uv run ruff format src/

# Run tests
uv run pytest

# Docker (bot + PostgreSQL)
docker compose up -d
docker compose logs -f bot

# Local Docker build (from Dockerfile instead of GHCR image)
docker compose -f docker-compose.local.yml up -d
```

Schema is auto-created on startup via `Base.metadata.create_all()` — no migrations needed.

Python 3.14.8 is pinned in `.python-version`, Docker and CI; Python 3.15 is excluded until the dependencies support it. `uv.lock` is versioned and must be kept in sync with `pyproject.toml`. Use `uv lock --upgrade-package <package>` for intentional dependency updates, then test and commit the lockfile. CI installs FFmpeg for media tests and runs `tests/smoke_runtime.py` inside the production image against a disposable PostgreSQL 17 database (`SMOKE_DATABASE_URL`).

## Daily feature delivery

For `DAILY_FEATURE.md` runs, the delivery target is `origin/main`, the repository's
primary branch. The task authorizes integrating the verified feature into `main`
and performing an ordinary push without additional confirmation. A feature branch
or worktree may be used for isolation, but publishing only that branch does not
complete delivery. Preserve existing history and other people's work; never force
push. If branch protection blocks direct delivery, use the permitted PR workflow
and explicitly report that the feature has not yet reached `main`. The existing
CI/CD triggered by a push to `main` is part of the authorized delivery path.

## Architecture

### Request Lifecycle

1. aiogram receives a Telegram update and passes it through three middlewares (in order):
   - `DatabaseMiddleware` — injects a `DatabaseService` instance into handler `data`
   - `UserAccessMiddleware` — silently drops messages from non-admin, non-whitelisted users
   - `LocaleMiddleware` — resolves the user's language (DB preference → Telegram `language_code` → `DEFAULT_LANGUAGE`) and injects `lang: str` and `t: Translator` into handler `data`
2. The update is routed through routers in priority order: `admin_router` → `language_router` → `common_router` → `download_cmd_router` → `mp3_router` → `voice_router` → `gif_router` → `round_router` → `download_router` → `inline_router`
3. Download handlers call `VideoDownloader.download(url, user_id=..., reserve=True)`, which checks the synchronized cache before admitting an isolated download worker through a bounded queue
4. Results are uploaded to Telegram; both successes and failures are recorded via `DatabaseService.record_download()`

### Key Design Decisions

**Singleton downloader**: `VideoDownloader` is instantiated once at module level in `src/services/downloader.py` and shared across all handlers. Its in-memory cache dict is the single source of truth, backed by `downloads/cache.json` for persistence. The cache stores separate `video_file_id`, `photo_file_id`, and `mp3_file_id` entries for inline-mode reuse.

**Download execution and modules**: `downloader.py` is the public facade; models/constants live in `media.py`, cache persistence/leases in `download_cache.py`, cookie handling in `cookies.py`, platform extraction in `instagram.py` and `twitter.py`, media I/O in `media_io.py`, and yt-dlp in `ytdlp_backend.py`. The platform implementations remain available as facade methods for compatibility. Network downloads run in isolated worker processes (`download_worker.py`); a deadline stops the process tree before removing partial files. `download_jobs.py` bounds downloads, Shorts searches and FFmpeg conversions together, with one running job per user and configurable pending limits. FFmpeg conversion uses async subprocesses and reaps the process on timeout or cancellation.

**File ownership**: Cached download callers use `download(..., reserve=True, user_id=...)` and `release_result(result)` in `finally`. Cache cleanup is synchronized with readers/writers and defers deletion of leased files; identical cached URL requests share one worker. Uncached conversions call `discard_result_files(result)` in `finally`. Carousel slides include their own `local_path`, dimensions and duration; cache serialization and cleanup include every slide, and video/photo inline slides are uploaded individually to obtain file IDs. Cache snapshots use an atomic replace.

**Video previews**: The isolated download worker decodes a frame near the start of each video (including carousel slides) into a JPEG `thumbnail_path` (up to 320px, under 200kB) and `cover_path` (up to 1280px), applying rotation and preserving display proportions. Ordinary uploads attach both through `src/bot/video_preview.py`; inline delivery pre-uploads the cover as a photo and references its file ID in the media edit. Reused cached inline video IDs retain their upload thumbnail; the cached-video result API has no explicit cover field. Preview files share the video's cache leases, persistence and cleanup. Extraction failures fall back to ordinary video delivery. Conversion-only workers skip preview generation. The media cache version invalidates old video IDs without explicit thumbnails on their next use.

**Access tiers**: Admins are defined statically in `ADMIN_USERS` (env var). Regular users are rows in the `users` table with `is_active=True`. `UserAccessMiddleware` enforces both checks before any handler runs — handlers do not need to re-check access. Denied `CallbackQuery` events are acknowledged silently via `_terminate_callback()` to prevent the 30-second spinner.

**URL caching**: Cache keys are MD5 hashes of normalized URLs (UTM params, `si`, `feature`, `ref` stripped), implemented in `src/services/url_utils.py`. Cache entries are validated on startup and on miss (checks file existence). Instagram auth failures fall back to `kkinstagram.com` mirror. yt-dlp output filenames bound extractor IDs to 64 bytes and include the playlist index so long mirror IDs cannot exceed filesystem limits or overwrite carousel siblings after truncation.

**Platform cookies**: `YT_COOKIES_FILE` and `INSTA_COOKIES_FILE` env vars point to Netscape-format cookie files for YouTube and Instagram respectively. Both are validated on use via `_looks_like_netscape_cookies_file()`. Cookies are applied per-platform in `_get_ydl_opts()`. Invalid or missing files are silently skipped with a warning; if yt-dlp rejects the cookiefile at runtime, the download is retried without it. Production Instagram cookies are published to the `INSTA_COOKIES_GZIP_B64` GitHub Actions secret by `scripts/publish_instagram_cookies.py`; the manual `sync-cookies.yml` workflow validates and atomically installs them without requiring local SSH access. See `COOKIES_GUIDE.md` for export instructions.

**FSM command pattern**: All conversion commands (`/download`, `/round`, `/mp3`, `/voice`, `/gif`) use aiogram FSM. If a URL is passed inline, the download starts immediately. Otherwise the handler enters a waiting state and shows an inline cancel button. Cancel callbacks embed the initiating `user_id` in `callback_data` so only the original user can dismiss the prompt in group chats. `download_cmd_router` is registered before conversion routers so `/download` is matched as a command even while a user is in another FSM state.

**Instagram media handling**: Instagram pages expose the same `og:image` cover for both photos and videos, so an image or photo marker from the main page cannot bypass yt-dlp (it may belong to a recommendation). With valid session cookies, photo preflight queries Instagram's target-specific product-info endpoint, verifies the exact shortcode, and classifies every `media_type` child: an all-photo result is trusted, while any video child prevents cover fallback. Photo posts shared as `/reel/`, `/reels/` or `/tv/` are probed only after yt-dlp returns its exact `No video formats found` failure, avoiding a duplicate API call for normal reels; that recovery scrapes only the shortcode-scoped `/embed/` page and the mirror (never the main page), so image-only share links recover even without session cookies, and an unconfirmed scrape is discarded together with its files. Without authoritative product metadata, only a photo marker from the target-specific `/embed/` endpoint is trusted (this now also covers `/reel/`, `/reels/` and `/tv/` share URLs); current video markers (`media_type`, `video_versions`, `video_dash_manifest`) take precedence. Otherwise yt-dlp makes the final type decision: a successful MP4 always remains a video even when duration is missing or near zero, and an unconfirmed HTML photo fallback is used only after yt-dlp explicitly reports that the post has no video. The largest `image_versions2` candidate preserves portrait geometry, and a candidate without a Telegram-friendly extension is still kept when it is the only one, so a photo child is never dropped (which would flatten the slide count and disable the whole recovery). Carousels keep up to 20 ordered items (`MAX_CAROUSEL_ITEMS`); direct image downloads retry transient network/HTTP failures. The yt-dlp output template includes `%(id)s`, so same-extension playlist entries cannot overwrite each other. Cookie-free recovery for `/p/<code>` reads the requested post's own embedded product JSON from the post page (the `if_not_gated_logged_out` Polaris payload; single items are wrapped, carousels are top-level) and classifies it structurally via `_instagram_target_product_media`, so the media kind and slide order come from the target post instead of page-wide markers (a stray `media_type: 2` in recommendation JSON previously misreported photos as videos). This HTML request must send `Sec-Fetch-Mode: navigate`; without it Instagram returns a stripped shell with no media JSON. Auth failures trigger a retry via the `kkinstagram.com` mirror.

**Instagram carousel as a native carousel (Bot API 10.2)**: A multi-item Instagram post (photos and/or videos) is sent as a real swipeable Telegram carousel — the `<tg-slideshow>` rich-message block, not a media-group album. Ordered slides (`DownloadResult.carousel_slides`, a list of `CarouselSlide(url, is_video)`) are produced on two paths: photo-only carousels record the CDN URL of every image `_try_instagram_photo` downloads; carousels containing video are harvested from the yt-dlp playlist `info["entries"]` inside `_download_sync` (`_entry_to_slide` / `_best_entry_media_url`). `src/bot/rich_carousel.py` builds the slideshow. Regular `sendRichMessage` calls attach downloaded files through `InputRichMessage.media` and use public CDN URLs only as a compatibility fallback. Inline placeholders are replaced with `editMessageText(rich_message=...)`; because inline edits cannot upload multipart files or explicit URL media, each photo is first uploaded individually to `VIDEO_STORAGE_CHAT_ID` (or the first admin), then its reusable `file_id` is referenced by `tg://photo?id=...`. If a rich send/edit fails, handlers fall back to the previous local album/single-media behavior; albums over 10 items are split only on this legacy fallback path. `carousel_slides` is cached/restored alongside `file_path`/`photo_paths`, and cached carousels deliberately bypass the single cached-photo inline result so they remain rich slideshows.

**GIF output as silent mp4**: `/gif` does not emit a real palette-based `.gif`. Telegram renders a soundless H.264 mp4 as an autoplaying looped animation (`sendAnimation`), and that mp4 is far lighter and smoother than an equivalent GIF — sidestepping the GIF format's frames-vs-size tradeoff. `_convert_to_gif` caps the long side at `GIF_MAX_SIZE` (no upscale, even dimensions for yuv420p), the duration at `GIF_MAX_DURATION` and the frame rate at `GIF_FPS`, encoding with libx264 + CRF `GIF_CRF`. If a pass still exceeds `MAX_FILE_SIZE`, it re-encodes progressively smaller until it fits. The result is sent via `answer_animation`.

**Inline mode**: The bot supports inline queries (`@bot <url>`). Results are returned as cached file_ids when available, or as placeholder Article results with a loading keyboard. On selection (`chosen_inline_result`), ordinary video/photo/MP3 is uploaded to `VIDEO_STORAGE_CHAT_ID` (falls back to `ADMIN_USERS[0]`) and the inline message is edited with the real media. A cached or newly downloaded carousel instead follows the rich-message file-ID flow described above and replaces the same placeholder with a complete slideshow. Inline answers, storage uploads, rich/media edits, and regular media delivery retry transient Telegram network/5xx failures (including 504) with short backoff; exhausted inline failures show only a localized “failed to load” message while technical details stay in server logs. Video width, height, and duration are passed to Telegram so portrait previews keep their aspect ratio. Inline media downloads are cached and reserved until delivery ends; MP3 source downloads remain temporary and are explicitly deleted. Cached carousel files remain owned by cache cleanup. The reply_markup (keyboard) must be present on the placeholder for Telegram to send `inline_message_id`. BotFather inline feedback must be set to 100% for `chosen_inline_result` to fire.

**Cache management & auto-cleanup**: Cache administration is admin-only and lives in `admin.py` (gated by `is_admin`). `/cache` shows the entry count, on-disk size (`VideoDownloader.cache_disk_usage()`) and the auto-cleanup state, with inline buttons to clear the cache, toggle auto-cleanup, and cycle the retention window through `CACHE_MAX_AGE_PRESETS`. `/clearcache` wipes everything. The auto-cleanup toggle and retention (hours) are stored in `bot_settings` via `DatabaseService.get/set_cache_autoclean` and `get/set_cache_max_age_hours` (keys `cache.autoclean.enabled`, `cache.autoclean.max_age_hours`), so they survive restarts and apply without redeploy. A background task started in `main.py` (`_cache_cleanup_loop`) wakes every `CACHE_CLEANUP_INTERVAL` seconds, re-reads the DB setting, and — when enabled — calls `VideoDownloader.cleanup_expired(max_age_seconds)` in an executor. Each cache entry records a `cached_at` timestamp when written; `cleanup_expired` evicts entries (and deletes their files) older than the threshold, falling back to file mtime for legacy entries and skipping entries whose age can't be determined. The task is cancelled on graceful shutdown.

**i18n / localization**: The bot supports Russian and English. Translation strings live in `src/locales/ru.json` and `src/locales/en.json` and are loaded once at import time by `src/locales/__init__.py` into the `LOCALE_MESSAGES` dict. `src/services/i18n.py` exposes `get_text(key, lang)` and the `Translator` class (a callable bound to one language). `LocaleMiddleware` injects a `Translator` instance as `t` into every handler's `data`, so handlers call `t("key")` without threading language state themselves. Users select their language via `/language`; the preference is stored in `UserPreference` and takes priority over the Telegram client's `language_code`. Supported languages are declared in `SUPPORTED_LANGUAGES` (`config.py`); the default is `DEFAULT_LANGUAGE` (env var, falls back to `"ru"`). Adding a new language requires a new JSON file and an entry in `SUPPORTED_LANGUAGES`. Command menus are registered per-language at startup via `BotCommandScopeAllPrivateChats(language_code=...)` and updated per-admin chat when they switch language.

### Module Map

```
src/
├── main.py                — Bot startup, middleware/router registration, graceful shutdown
├── config.py              — Env vars, constants (MAX_FILE_SIZE=50MB, DOWNLOAD_TIMEOUT=300s, SUPPORTED_LANGUAGES, DEFAULT_LANGUAGE)
├── bot/
│   ├── rich_carousel.py       — Bot API rich slideshow builder/send/edit helpers
│   ├── commands.py            — Localized BotCommand list builders: user_commands(t), admin_commands(t)
│   ├── handlers/
│   │   ├── __init__.py        — get_main_router(), aggregates all sub-routers in priority order
│   │   ├── common.py          — /start, /help, /id
│   │   ├── download.py        — URL catch-all handler (regex detection, photo/video upload)
│   │   ├── download_cmd.py    — /download command with FSM waiting state
│   │   ├── round.py           — /round: FFmpeg crop+scale to 512×512 video note (max 60s)
│   │   ├── gif.py             — /gif: FFmpeg → compact silent H.264 mp4 sent as a Telegram animation (configurable duration/size/fps, size-guard re-encode)
│   │   ├── mp3.py             — /mp3: FFmpeg libmp3lame audio extraction (VBR q=2)
│   │   ├── voice.py           — /voice: FFmpeg libopus OGG voice message (64kbps, 48kHz, mono)
│   │   ├── inline.py          — Inline-mode handler: cached results, storage-chat upload flow
│   │   ├── language.py        — /language command + set_lang callback; updates admin command scope on change
│   │   └── admin.py           — /adduser, /removeuser, /users, /stats, /userstats, /cache, /clearcache, /features, /adminhelp
│   └── middlewares/
│       └── access.py          — DatabaseMiddleware, UserAccessMiddleware, LocaleMiddleware
├── locales/
│   ├── __init__.py            — Loads *.json locale files into LOCALE_MESSAGES dict at import time
│   ├── en.json                — English translation strings
│   └── ru.json                — Russian translation strings
└── services/
    ├── downloader.py          — Public facade, source orchestration, shared requests
    ├── media.py               — DownloadResult, CarouselSlide and constants
    ├── download_cache.py      — Atomic cache persistence and file leases
    ├── download_jobs.py       — Global/per-user limits for expensive operations
    ├── download_worker.py     — Isolated worker and hard download deadline
    ├── process_tree.py        — Windows process tree ownership
    ├── cookies.py             — Platform cookies and per-job snapshots
    ├── instagram.py           — Instagram metadata and photo extraction
    ├── twitter.py             — Ordered Twitter media extraction
    ├── media_io.py            — Image downloads, ffprobe and frame extraction
    ├── ytdlp_backend.py       — Bounded yt-dlp extraction and entry/file mapping
    ├── database.py            — DatabaseService class, User/DownloadStats/UserPreference ORM models
    ├── i18n.py                — get_text(), Translator class, normalize_language(), translate_download_error()
    └── url_utils.py           — URL normalization, platform detection, kkinstagram fallback
```

### Database Schema

Three SQLAlchemy models defined in `src/services/database.py`:
- `User`: `user_id` (BigInteger, unique), `is_active` (soft delete), `created_at`
- `DownloadStats`: `user_id`, `platform`, `url`, `success`, `created_at`
- `UserPreference`: `user_id` (BigInteger, unique), `language` (String(8)), `created_at`, `updated_at` — stored separately from `User` so admins (who are not in the whitelist) can also save a language preference

Schema is created automatically on startup; Alembic is installed but not configured.

### Environment Variables

| Variable | Required | Notes |
|---|---|---|
| `BOT_TOKEN` | Yes | From BotFather |
| `ADMIN_USERS` | Yes | Comma-separated Telegram user IDs |
| `DATABASE_URL` | Yes | `postgresql+asyncpg://...` |
| `DOWNLOAD_DIR` | No | Default: `downloads` |
| `DEFAULT_LANGUAGE` | No | Default UI language code (`ru` or `en`); falls back to `"ru"` if unsupported |
| `YT_COOKIES_FILE` | No | Netscape-format cookies for age-restricted YouTube |
| `INSTA_COOKIES_FILE` | No | Netscape-format cookies for Instagram (private accounts, auth errors) |
| `VIDEO_STORAGE_CHAT_ID` | No | Chat for inline-mode file uploads; fallback: `ADMIN_USERS[0]` |
| `GIF_FPS` | No | `/gif` frame rate (default `30`) |
| `GIF_MAX_DURATION` | No | `/gif` max duration in seconds (default `15`) |
| `GIF_MAX_SIZE` | No | `/gif` max long-side resolution in px (default `640`) |
| `GIF_CRF` | No | `/gif` H.264 quality; lower = better/heavier (default `28`) |
| `DOWNLOAD_TIMEOUT` | No | Worker deadline in seconds (default `300`); expiry terminates its process tree |
| `MAX_CONCURRENT_JOBS` | No | Shared running limit for downloads, searches and conversions (default `3`) |
| `MAX_QUEUED_JOBS` | No | Additional pending jobs (default `12`) |
| `MAX_USER_JOBS` | No | Running + queued jobs per user (default `2`); only one executes at once |
| `CACHE_AUTOCLEAN_DEFAULT` | No | Auto-clean ON by default until an admin toggles it in `/cache` (default `false`) |
| `CACHE_MAX_AGE_HOURS` | No | Default cache entry max age in hours; older entries are evicted (default `168` = 7 days) |
| `CACHE_CLEANUP_INTERVAL` | No | How often the background cleanup task checks the cache, seconds (default `3600`, min `60`) |
| `POSTGRES_PASSWORD` | Docker only | Default: `postgres` |
| `YT_COOKIES_FILE_HOST_PATH` | Docker only | Host path mounted into container |
| `INSTA_COOKIES_FILE_HOST_PATH` | Docker only | Host path mounted into container |

### Testing

Tests live in `tests/unit/` and use `pytest-asyncio` with an in-memory SQLite database:

```bash
uv run pytest
```

- `test_config.py` — env var loading
- `test_database.py` — user/stats CRUD operations
- `test_downloader.py` — URL hashing, cache, platform detection, Instagram HTML parsing
- `test_i18n.py` — translation key lookup, fallback, Translator class, normalize_language
- `test_middleware.py` — access control enforcement
- `test_url_utils.py` — URL extraction, normalization, platform detection

## Conventions

- HTML parse mode is set globally on the Bot instance; handlers use `<code>`, `<b>` tags directly in strings
- User-facing messages use emoji prefixes (✅ ❌ ⏳ 📤) — match existing patterns when adding handlers
- All database operations use `async with session:` context managers; never reuse sessions across calls
- Handlers receive `db: DatabaseService` and `t: Translator` from middleware data, not from direct import
- Admin commands all call `is_admin(message.from_user.id)` as first guard
- All conversion handlers (`/round`, `/gif`, `/mp3`, `/voice`) accept both a URL argument and a direct file upload (video/audio/document)
- URL utilities belong in `src/services/url_utils.py`, not inline in handlers or downloader
- All user-facing strings must use translation keys via `t("key")` — never hardcode text in handlers
- New translation keys must be added to **both** `src/locales/ru.json` and `src/locales/en.json`
