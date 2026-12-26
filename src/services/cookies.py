"""Cookies implementation for the downloader."""

import http.cookiejar
import logging
import os
import shutil
import stat
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from src.config import INSTA_COOKIES_FILE, YT_COOKIES_FILE
from src.services.cookie_import import (
    MAX_COOKIE_BYTES,
    CookieImport,
    CookieImportError,
    parse_cookies,
)

logger = logging.getLogger(__name__)

# Workers share the bot's working directory, but have individual media directories.
# Keep secrets out of the media cache and the read-only deployment mounts.
MANAGED_DIR = Path("cookies/managed")
PLATFORMS = ("instagram", "youtube")
_write_lock = threading.Lock()
type Revision = tuple[int, int] | None


@dataclass(frozen=True)
class CookieStatus:
    revision: Revision
    jar: CookieImport | None = None
    error: str | None = None


def _managed_path(platform: str) -> Path:
    if platform not in PLATFORMS:
        raise ValueError("Unknown cookie platform")
    if MANAGED_DIR.is_symlink():
        raise OSError("Invalid cookie directory")
    return MANAGED_DIR / f"{platform}.txt"


def _revision(path: Path) -> Revision:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise OSError("Invalid cookie file")
    return info.st_ino, info.st_mtime_ns


def _cookie_source(platform: str) -> tuple[str | None, Revision]:
    path = _managed_path(platform)
    if revision := _revision(path):
        return str(path), revision
    return (INSTA_COOKIES_FILE if platform == "instagram" else YT_COOKIES_FILE), None


def cookie_status(platform: str) -> CookieStatus:
    """Inspect the effective file for the panel and its optional online check."""
    revision = None
    try:
        source, revision = _cookie_source(platform)
        if not source or not os.path.isfile(source):
            return CookieStatus(revision)
        with open(source, "rb") as file:
            data = file.read(MAX_COOKIE_BYTES + 1)
        if not data and revision is None:
            return CookieStatus(None)  # Empty mount created by deployment.
        if len(data) > MAX_COOKIE_BYTES:
            return CookieStatus(revision, error="too_large")
        # JSON and headerless exports are normalized during chat import only.
        # The downloader hands existing files directly to MozillaCookieJar.
        if not data.startswith((b"# Netscape HTTP Cookie File", b"# HTTP Cookie File")):
            return CookieStatus(revision, error="format")
        return CookieStatus(revision, jar=parse_cookies(platform, data))
    except CookieImportError as exc:
        return CookieStatus(revision, error=exc.reason)
    except OSError:
        return CookieStatus(revision, error="storage")


def update_cookies(platform: str, jar: CookieImport | None, expected: Revision) -> bool:
    """Install a validated export, or remove only the override on confirmed reset.

    An older prompt must never replace a newer upload from another admin.
    """
    path = _managed_path(platform)
    with _write_lock:
        if _revision(path) != expected:
            return False
        if jar is None:
            path.unlink(missing_ok=True)
            return True

        MANAGED_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            MANAGED_DIR.chmod(0o700)
        fd, tmp = tempfile.mkstemp(dir=MANAGED_DIR)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(jar.payload)
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return True


class CookieMixin:
    def _looks_like_netscape_cookies_file(self, path: str) -> bool:
        """
        Быстрая проверка, что файл похож на cookies в Netscape формате (требуется yt-dlp).
        """
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                for _ in range(15):
                    line = f.readline()
                    if not line:
                        break
                    stripped = line.strip()
                    if not stripped:
                        continue
                    lower = stripped.lower()
                    if lower.startswith("# netscape"):
                        return True
                    if stripped.startswith("#"):
                        continue
                    if "\t" in stripped:
                        parts = stripped.split("\t")
                        if len(parts) >= 7:
                            return True
                    break
        except OSError:
            return False
        return False

    def _get_cookiefile(self, platform: str) -> Optional[str]:
        try:
            source, _ = _cookie_source(platform)
        except OSError:
            logger.warning("Cannot access %s cookies", platform)
            return None
        if not source or not os.path.isfile(source):
            return None
        if not self._looks_like_netscape_cookies_file(source):
            logger.warning("Ignoring invalid Netscape cookie file for %s", platform)
            return None
        return source

    def _get_youtube_cookiefile(self) -> Optional[str]:
        return self._get_cookiefile("youtube")

    def _get_instagram_cookiefile(self) -> Optional[str]:
        return self._get_cookiefile("instagram")

    def _load_instagram_cookie_jar(self) -> Optional[http.cookiejar.MozillaCookieJar]:
        cookiefile = self._get_instagram_cookiefile()
        if not cookiefile:
            return None
        jar = http.cookiejar.MozillaCookieJar()
        try:
            jar.load(cookiefile, ignore_discard=True, ignore_expires=True)
            return jar
        except Exception:
            # LoadError may include an entire cookie line.
            logger.warning("Не удалось загрузить Instagram cookies для HTML-скрапинга")
            return None

    def _prepare_ydl_cookie_snapshot(self, ydl_opts: dict) -> tuple[dict, Optional[str]]:
        """Give yt-dlp a private writable copy of a configured cookie jar.

        yt-dlp saves its cookie jar when ``YoutubeDL`` closes, even when the
        caller only intended to read an existing file. Production cookie files
        are deliberately mounted read-only, so every download gets a unique
        snapshot in the job directory, so hard timeouts also clean it up. Keeping the snapshot local to
        ``_download_sync`` also prevents concurrent downloads from rewriting the
        same jar.
        """

        prepared_opts = ydl_opts.copy()
        cookiefile = prepared_opts.get("cookiefile")
        if not isinstance(cookiefile, (str, os.PathLike)):
            return prepared_opts, None

        source_path = os.fspath(cookiefile)
        if not os.path.isfile(source_path):
            # A reset can remove the managed file after option construction.
            # Do not let yt-dlp recreate it when saving its jar on close.
            if Path(source_path).parent == MANAGED_DIR:
                prepared_opts.pop("cookiefile")
            return prepared_opts, None

        fd, snapshot_path = tempfile.mkstemp(
            prefix=".reels-downloader-cookie-",
            suffix=".txt",
            dir=self.download_dir,
        )
        os.close(fd)
        try:
            # copyfile copies bytes, not the source's read-only mode.
            shutil.copyfile(source_path, snapshot_path)
            os.chmod(snapshot_path, 0o600)
        except Exception:
            try:
                os.remove(snapshot_path)
            except OSError:
                pass
            raise

        prepared_opts["cookiefile"] = snapshot_path
        return prepared_opts, snapshot_path
