"""
Tests for VideoDownloader: cache operations, cookie validation, yt-dlp integration.
"""

import os
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.services.downloader import DownloadResult, VideoDownloader, _is_instagram_cdn_host

# ── helpers ──────────────────────────────────────────────────────────────────


async def _in_process_worker(service, url, allow_carousel, *, quality="standard"):
    # Source orchestration unit tests replace external backends in this process.
    # Separate worker integration tests exercise production process isolation.
    return await service._download_source(url, allow_carousel, quality=quality)


def make_downloader(tmp_path: Path) -> VideoDownloader:
    return VideoDownloader(str(tmp_path), worker_runner=_in_process_worker)


def fake_video(tmp_path: Path, name: str = "video.mp4", size: int = 1024) -> Path:
    f = tmp_path / name
    f.write_bytes(b"x" * size)
    return f


# ── cache: get / add / invalidation ──────────────────────────────────────────


def test_get_from_cache_miss(tmp_path):
    d = make_downloader(tmp_path)
    assert d.get_from_cache("https://youtube.com/watch?v=miss") is None


def test_add_and_get_from_cache(tmp_path):
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path)
    url = "https://youtube.com/watch?v=abc"

    d.add_to_cache(
        url, DownloadResult(success=True, file_path=str(video), title="T", duration=60.0)
    )

    result = d.get_from_cache(url)
    assert result is not None
    assert result.success
    assert result.from_cache
    assert result.title == "T"
    assert result.duration == 60.0


def test_cache_entry_normalizes_url(tmp_path):
    """URLs that differ only in tracking params share one cache entry."""
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path)

    base_url = "https://youtube.com/watch?v=abc"
    utm_url = "https://youtube.com/watch?v=abc&utm_source=telegram"

    d.add_to_cache(
        base_url, DownloadResult(success=True, file_path=str(video), title="T", duration=10.0)
    )

    assert d.get_from_cache(utm_url) is not None


def test_get_from_cache_invalidates_deleted_file(tmp_path):
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path)
    url = "https://youtube.com/watch?v=abc"
    url_hash = d._get_url_hash(url)

    d.cache[url_hash] = {"file_path": str(video), "title": "T", "duration": 10.0}
    video.unlink()  # delete the file

    assert d.get_from_cache(url) is None
    assert url_hash not in d.cache  # cleaned up


def test_add_to_cache_does_not_store_failed_result(tmp_path):
    d = make_downloader(tmp_path)
    url = "https://youtube.com/watch?v=fail"
    d.add_to_cache(url, DownloadResult(success=False, error="oops"))
    assert d.get_from_cache(url) is None


def test_cache_persists_to_json(tmp_path):
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path)
    url = "https://youtube.com/watch?v=abc"

    d.add_to_cache(url, DownloadResult(success=True, file_path=str(video), title="T", duration=5.0))

    # New instance loads the saved JSON
    d2 = make_downloader(tmp_path)
    assert d2.get_from_cache(url) is not None


def test_video_dimensions_survive_cache_roundtrip(tmp_path):
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path)
    url = "https://youtube.com/watch?v=portrait"
    d.add_to_cache(
        url,
        DownloadResult(
            success=True,
            file_path=str(video),
            duration=12.5,
            width=720,
            height=1280,
        ),
    )

    cached = d.get_from_cache(url)
    assert cached is not None
    assert (cached.width, cached.height, cached.duration) == (720, 1280, 12.5)


def test_legacy_media_cache_is_evicted_but_mp3_file_id_is_preserved(tmp_path):
    d = make_downloader(tmp_path)
    photo = fake_video(tmp_path, "wrong-cover.jpg")
    url = "https://www.instagram.com/p/VIDEO/"
    url_hash = d._get_url_hash(url)
    d.cache[url_hash] = {
        "file_path": str(photo),
        "is_photo": True,
        "telegram_photo_file_id": "bad-photo-id",
        "telegram_mp3_file_id": "good-mp3-id",
    }

    assert d.get_from_cache(url) is None
    assert not photo.exists()
    assert d.get_telegram_photo_file_id(url) is None
    assert d.get_telegram_mp3_file_id(url) == "good-mp3-id"
    reloaded = make_downloader(tmp_path)
    assert reloaded.get_telegram_mp3_file_id(url) == "good-mp3-id"


@pytest.mark.parametrize("is_photo", [False, True])
def test_missing_v2_local_file_preserves_current_telegram_ids_across_restart(tmp_path, is_photo):
    d = make_downloader(tmp_path)
    media = fake_video(tmp_path, "media.jpg" if is_photo else "media.mp4")
    url = "https://www.instagram.com/p/telegram-only/"
    d.add_to_cache(
        url,
        DownloadResult(
            success=True,
            file_path=str(media),
            is_photo=is_photo,
            photo_paths=[str(media)] if is_photo else None,
        ),
    )
    if is_photo:
        d.set_telegram_photo_file_id(url, "media-id")
    else:
        d.set_telegram_file_id(url, "media-id")
    d.set_telegram_mp3_file_id(url, "mp3-id")
    media.unlink()

    assert d.get_from_cache(url) is None
    getter = d.get_telegram_photo_file_id if is_photo else d.get_telegram_file_id
    opposite_getter = d.get_telegram_file_id if is_photo else d.get_telegram_photo_file_id
    assert getter(url) == "media-id"
    assert opposite_getter(url) is None
    assert d.get_telegram_mp3_file_id(url) == "mp3-id"

    reloaded = make_downloader(tmp_path)
    reloaded_getter = (
        reloaded.get_telegram_photo_file_id if is_photo else reloaded.get_telegram_file_id
    )
    assert reloaded_getter(url) == "media-id"
    assert reloaded.get_telegram_mp3_file_id(url) == "mp3-id"


# ── cache: clear ──────────────────────────────────────────────────────────────


def test_clear_cache_removes_files_and_entries(tmp_path):
    d = make_downloader(tmp_path)
    files = [fake_video(tmp_path, f"v{i}.mp4") for i in range(3)]
    for i, f in enumerate(files):
        d.add_to_cache(
            f"https://youtube.com/watch?v={i}",
            DownloadResult(success=True, file_path=str(f), title="T", duration=1.0),
        )

    assert len(d.cache) == 3
    count = d.clear_cache()

    assert count == 3
    assert len(d.cache) == 0
    for f in files:
        assert not f.exists()


def test_clear_cache_returns_0_when_empty(tmp_path):
    d = make_downloader(tmp_path)
    assert d.clear_cache() == 0


# ── cache: cleanup_expired (auto-clean) ───────────────────────────────────────


def test_add_to_cache_records_cached_at(tmp_path):
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path)
    url = "https://youtube.com/watch?v=ts"
    d.add_to_cache(url, DownloadResult(success=True, file_path=str(video), title="T"))
    entry = d.cache[d._get_url_hash(url)]
    assert isinstance(entry.get("cached_at"), float)


def test_set_telegram_file_id_new_entry_records_cached_at(tmp_path):
    d = make_downloader(tmp_path)
    url = "https://youtube.com/watch?v=fid"
    d.set_telegram_file_id(url, "abc")
    entry = d.cache[d._get_url_hash(url)]
    assert "cached_at" in entry


def test_cache_disk_usage_sums_existing_files(tmp_path):
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path, "v.mp4", size=2048)
    d.add_to_cache(
        "https://youtube.com/watch?v=sz",
        DownloadResult(success=True, file_path=str(video), title="S"),
    )
    assert d.cache_disk_usage() == 2048


def test_cleanup_expired_removes_old_keeps_fresh(tmp_path):
    d = make_downloader(tmp_path)
    old = fake_video(tmp_path, "old.mp4")
    new = fake_video(tmp_path, "new.mp4")
    d.add_to_cache(
        "https://youtube.com/watch?v=old",
        DownloadResult(success=True, file_path=str(old), title="O"),
    )
    d.add_to_cache(
        "https://youtube.com/watch?v=new",
        DownloadResult(success=True, file_path=str(new), title="N"),
    )
    old_hash = d._get_url_hash("https://youtube.com/watch?v=old")
    d.cache[old_hash]["cached_at"] = time.time() - 10 * 3600  # backdate 10h

    entries, files = d.cleanup_expired(max_age_seconds=3600)  # 1h threshold

    assert entries == 1
    assert files == 1
    assert not old.exists()
    assert new.exists()
    assert old_hash not in d.cache


def test_cleanup_expired_uses_file_mtime_for_legacy_entries(tmp_path):
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path)
    url_hash = d._get_url_hash("https://youtube.com/watch?v=legacy")
    d.cache[url_hash] = {"file_path": str(video), "title": "L"}  # no cached_at
    old = time.time() - 10 * 3600
    os.utime(video, (old, old))

    entries, files = d.cleanup_expired(max_age_seconds=3600)

    assert entries == 1
    assert files == 1
    assert url_hash not in d.cache


def test_cleanup_expired_skips_unknown_age(tmp_path):
    d = make_downloader(tmp_path)
    url_hash = d._get_url_hash("https://youtube.com/watch?v=fileidonly")
    # file_id-only legacy entry: no cached_at, no file on disk → age unknown.
    d.cache[url_hash] = {"telegram_file_id": "abc"}

    entries, files = d.cleanup_expired(max_age_seconds=3600)

    assert entries == 0
    assert url_hash in d.cache


def test_cleanup_expired_zero_age_is_noop(tmp_path):
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path)
    d.add_to_cache(
        "https://youtube.com/watch?v=x",
        DownloadResult(success=True, file_path=str(video), title="X"),
    )
    assert d.cleanup_expired(0) == (0, 0)
    assert video.exists()


# ── netscape cookie validation ────────────────────────────────────────────────


def test_looks_like_netscape_cookies_with_header(tmp_path):
    f = tmp_path / "cookies.txt"
    f.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tFALSE\t0\tSID\tv\n")
    d = make_downloader(tmp_path)
    assert d._looks_like_netscape_cookies_file(str(f)) is True


def test_looks_like_netscape_cookies_with_tab_row(tmp_path):
    f = tmp_path / "cookies.txt"
    f.write_text(".youtube.com\tTRUE\t/\tFALSE\t0\tSID\tvalue\n")
    d = make_downloader(tmp_path)
    assert d._looks_like_netscape_cookies_file(str(f)) is True


def test_looks_like_netscape_cookies_rejects_json(tmp_path):
    f = tmp_path / "cookies.txt"
    f.write_text('{"not": "netscape"}')
    d = make_downloader(tmp_path)
    assert d._looks_like_netscape_cookies_file(str(f)) is False


def test_looks_like_netscape_cookies_missing_file(tmp_path):
    d = make_downloader(tmp_path)
    assert d._looks_like_netscape_cookies_file(str(tmp_path / "nonexistent.txt")) is False


# ── ydl opts ──────────────────────────────────────────────────────────────────


def test_get_ydl_opts_no_cookiefile_for_non_youtube(tmp_path):
    d = make_downloader(tmp_path)
    opts = d._get_ydl_opts("out.%(ext)s", "https://www.instagram.com/reel/abc/")
    assert "cookiefile" not in opts


@pytest.mark.parametrize("cookiefile", [None, "youtube.txt"])
def test_youtube_uses_default_player_clients(tmp_path, monkeypatch, cookiefile):
    d = make_downloader(tmp_path)
    monkeypatch.setattr(d, "_get_youtube_cookiefile", lambda: cookiefile)
    opts = d._get_ydl_opts("out.%(ext)s", "https://www.youtube.com/watch?v=laxidqEjla4")
    assert opts.get("cookiefile") == cookiefile
    assert "player_client" not in opts.get("extractor_args", {}).get("youtube", {})


def test_get_ydl_opts_format_without_ffmpeg(tmp_path):
    d = make_downloader(tmp_path)
    d.has_ffmpeg = False
    opts = d._get_ydl_opts("out.%(ext)s", "https://youtube.com/watch?v=abc")
    assert "best[ext=mp4]" in opts["format"]
    assert opts["format_sort"][0] == "res:480"
    assert "merge_output_format" not in opts


def test_get_ydl_opts_format_with_ffmpeg(tmp_path):
    d = make_downloader(tmp_path)
    d.has_ffmpeg = True
    opts = d._get_ydl_opts("out.%(ext)s", "https://youtube.com/watch?v=abc")
    assert "bestvideo" in opts["format"]
    assert opts.get("merge_output_format") == "mp4"


def test_get_ydl_opts_retries_http_fragments_and_extractor_with_backoff(tmp_path):
    d = make_downloader(tmp_path)
    opts = d._get_ydl_opts("out.%(ext)s", "https://youtube.com/watch?v=x")
    assert opts["retries"] == 3
    assert opts["fragment_retries"] == 3
    assert opts["extractor_retries"] == 3
    assert opts["retry_sleep_functions"]["http"](n=0) == 1
    assert opts["retry_sleep_functions"]["extractor"](n=3) == 8


def test_video_metadata_ffprobe_applies_rotation():
    probe = MagicMock(
        returncode=0,
        stdout=(
            '{"streams":[{"width":1920,"height":1080,'
            '"side_data_list":[{"rotation":-90}]}],"format":{"duration":"5.5"}}'
        ),
    )
    with (
        patch("src.services.downloader.shutil.which", return_value="ffprobe"),
        patch("src.services.media_io.subprocess.run", return_value=probe),
    ):
        width, height, duration = VideoDownloader._video_metadata(
            {"width": 1920, "height": 1080}, "portrait.mp4"
        )
    assert (width, height, duration) == (1080, 1920, 5.5)


def test_video_metadata_ffprobe_zero_rotation_overrides_stale_extractor_rotation():
    probe = MagicMock(
        returncode=0,
        stdout=(
            '{"streams":[{"width":720,"height":1280,'
            '"side_data_list":[{"rotation":0}]}],"format":{}}'
        ),
    )
    with (
        patch("src.services.downloader.shutil.which", return_value="ffprobe"),
        patch("src.services.media_io.subprocess.run", return_value=probe),
    ):
        width, height, _duration = VideoDownloader._video_metadata(
            {"width": 1280, "height": 720, "rotation": 90}, "portrait.mp4"
        )
    assert (width, height) == (720, 1280)


# ── download: unsupported URL ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_download_rejects_unsupported_url(tmp_path):
    d = make_downloader(tmp_path)
    result = await d.download("https://example.com/video")
    assert not result.success
    assert result.error_code == "downloader.error.unsupported_url"


# ── download: cache hit ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_download_returns_cached_result(tmp_path):
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path)
    url = "https://youtube.com/watch?v=cached"

    d.add_to_cache(
        url, DownloadResult(success=True, file_path=str(video), title="Cached", duration=5.0)
    )

    result = await d.download(url)
    assert result.success
    assert result.from_cache
    assert result.title == "Cached"


# ── download: successful yt-dlp call ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_download_success_via_yt_dlp(tmp_path):
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path, "downloaded.mp4")
    url = "https://youtube.com/watch?v=realvideo"

    with patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls:
        mock_ydl = MagicMock()
        mock_cls.return_value.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = {"title": "My Video", "duration": 120.0}
        mock_ydl.prepare_filename.return_value = str(video)

        result = await d.download(url)

    assert result.success
    assert result.title == "My Video"
    assert result.duration == 120.0
    assert not result.from_cache


@pytest.mark.asyncio
async def test_download_caches_result_after_success(tmp_path):
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path, "downloaded.mp4")
    url = "https://youtube.com/watch?v=newvideo"

    with patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls:
        mock_ydl = MagicMock()
        mock_cls.return_value.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = {"title": "V", "duration": 10.0}
        mock_ydl.prepare_filename.return_value = str(video)

        await d.download(url)

    # Second call should be a cache hit without calling yt-dlp again
    result = await d.download(url)
    assert result.from_cache


# ── download: yt-dlp error handling ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_download_handles_unavailable_video(tmp_path):
    from yt_dlp.utils import DownloadError

    d = make_downloader(tmp_path)
    url = "https://youtube.com/watch?v=unavailable"

    with patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls:
        mock_ydl = MagicMock()
        mock_cls.return_value.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.side_effect = DownloadError("Video unavailable")

        result = await d.download(url)

    assert not result.success
    assert "недоступно" in result.error


@pytest.mark.asyncio
async def test_download_handles_private_video(tmp_path):
    from yt_dlp.utils import DownloadError

    d = make_downloader(tmp_path)
    url = "https://youtube.com/watch?v=private"

    with patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls:
        mock_ydl = MagicMock()
        mock_cls.return_value.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.side_effect = DownloadError("Private video")

        result = await d.download(url)

    assert not result.success
    assert "приватное" in result.error


@pytest.mark.asyncio
async def test_download_handles_file_too_large(tmp_path):
    from src.config import MAX_FILE_SIZE

    d = make_downloader(tmp_path)
    # Create file larger than MAX_FILE_SIZE
    big_video = fake_video(tmp_path, "big.mp4", size=MAX_FILE_SIZE + 1)
    url = "https://youtube.com/watch?v=toobig"

    with patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls:
        mock_ydl = MagicMock()
        mock_cls.return_value.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = {"title": "Big", "duration": 600.0}
        mock_ydl.prepare_filename.return_value = str(big_video)

        result = await d.download(url)

    assert not result.success
    assert result.error_code == "downloader.error.file_too_large"
    assert not big_video.exists()  # file should be deleted


# ── telegram file id cache ────────────────────────────────────────────────────


def test_set_and_get_telegram_file_id(tmp_path):
    d = make_downloader(tmp_path)
    url = "https://youtube.com/watch?v=abc"
    assert d.get_telegram_file_id(url) is None

    d.set_telegram_file_id(url, "file_id_123")
    assert d.get_telegram_file_id(url) == "file_id_123"


def test_set_telegram_file_id_noop_on_empty(tmp_path):
    d = make_downloader(tmp_path)
    url = "https://youtube.com/watch?v=abc"
    d.set_telegram_file_id(url, "")
    assert d.get_telegram_file_id(url) is None


def test_set_telegram_file_id_noop_when_same(tmp_path):
    """Setting the same file_id twice should not trigger a second cache save."""
    d = make_downloader(tmp_path)
    url = "https://youtube.com/watch?v=abc"
    d.set_telegram_file_id(url, "file_id_abc")
    with patch.object(d, "_save_cache") as mock_save:
        d.set_telegram_file_id(url, "file_id_abc")
    mock_save.assert_not_called()


def test_set_and_get_telegram_photo_file_id(tmp_path):
    d = make_downloader(tmp_path)
    url = "https://www.instagram.com/p/ABC/"
    assert d.get_telegram_photo_file_id(url) is None

    d.set_telegram_photo_file_id(url, "photo_file_id_xyz")
    assert d.get_telegram_photo_file_id(url) == "photo_file_id_xyz"


def test_telegram_media_file_id_setters_replace_the_opposite_type(tmp_path):
    d = make_downloader(tmp_path)
    url = "https://www.instagram.com/p/CHANGED/"

    d.set_telegram_file_id(url, "video-id")
    d.set_telegram_photo_file_id(url, "photo-id")
    assert d.get_telegram_file_id(url) is None
    assert d.get_telegram_photo_file_id(url) == "photo-id"
    assert d.get_cached_media_type(url) == "photo"

    d.set_telegram_file_id(url, "new-video-id")
    assert d.get_telegram_photo_file_id(url) is None
    assert d.get_telegram_file_id(url) == "new-video-id"
    assert d.get_cached_media_type(url) == "video"


def test_set_and_get_telegram_mp3_file_id(tmp_path):
    d = make_downloader(tmp_path)
    url = "https://youtube.com/watch?v=abc"
    assert d.get_telegram_mp3_file_id(url) is None

    d.set_telegram_mp3_file_id(url, "mp3_file_id_999")
    assert d.get_telegram_mp3_file_id(url) == "mp3_file_id_999"


# ── get_cached_media_type ─────────────────────────────────────────────────────


def test_get_cached_media_type_none_for_unknown(tmp_path):
    d = make_downloader(tmp_path)
    assert d.get_cached_media_type("https://youtube.com/watch?v=miss") is None


def test_get_cached_media_type_video(tmp_path):
    d = make_downloader(tmp_path)
    url = "https://youtube.com/watch?v=abc"
    video = fake_video(tmp_path)
    d.add_to_cache(url, DownloadResult(success=True, file_path=str(video), title="T"))
    assert d.get_cached_media_type(url) == "video"


def test_get_cached_media_type_photo(tmp_path):
    d = make_downloader(tmp_path)
    url = "https://www.instagram.com/p/ABC/"
    photo = fake_video(tmp_path, "photo.jpg")
    d.add_to_cache(
        url,
        DownloadResult(
            success=True, file_path=str(photo), title="T", is_photo=True, photo_paths=[str(photo)]
        ),
    )
    assert d.get_cached_media_type(url) == "photo"


def test_get_cached_media_type_via_telegram_file_id(tmp_path):
    d = make_downloader(tmp_path)
    url = "https://youtube.com/watch?v=abc"
    d.set_telegram_file_id(url, "file_id_123")
    assert d.get_cached_media_type(url) == "video"


# ── cache: photo entries ──────────────────────────────────────────────────────


def test_add_and_get_photo_from_cache(tmp_path):
    d = make_downloader(tmp_path)
    photo = fake_video(tmp_path, "photo.jpg")
    url = "https://www.instagram.com/p/ABC/"

    d.add_to_cache(
        url,
        DownloadResult(
            success=True, file_path=str(photo), title="P", is_photo=True, photo_paths=[str(photo)]
        ),
    )

    result = d.get_from_cache(url)
    assert result is not None
    assert result.is_photo is True
    assert result.photo_paths == [str(photo)]
    assert result.from_cache is True


def test_photo_cache_invalidated_when_files_deleted(tmp_path):
    d = make_downloader(tmp_path)
    photo = fake_video(tmp_path, "photo.jpg")
    url = "https://www.instagram.com/p/ABC/"

    d.add_to_cache(
        url,
        DownloadResult(
            success=True, file_path=str(photo), title="P", is_photo=True, photo_paths=[str(photo)]
        ),
    )
    photo.unlink()

    assert d.get_from_cache(url) is None


# ── _parse_instagram_html ─────────────────────────────────────────────────────


def test_parse_instagram_html_extracts_og_image():
    html = '<meta property="og:image" content="https://cdn.example.com/photo.jpg">'
    result = VideoDownloader._parse_instagram_html(html)
    assert "https://cdn.example.com/photo.jpg" in result["image_urls"]
    assert result["has_video_marker"] is False


def test_parse_instagram_html_detects_video_url():
    html = '<meta property="og:video" content="https://cdn.example.com/video.mp4">'
    result = VideoDownloader._parse_instagram_html(html)
    assert result["video_url"] == "https://cdn.example.com/video.mp4"
    assert result["has_video_marker"] is True


def test_parse_instagram_html_detects_is_video_marker():
    html = '{"is_video": true}'
    result = VideoDownloader._parse_instagram_html(html)
    assert result["has_video_marker"] is True


@pytest.mark.parametrize(
    "marker",
    [
        '"media_type": 2',
        '"video_versions": [{"url": "https://cdn.example.com/video.mp4"}]',
        '"video_dash_manifest": "<MPD/>"',
        '"__typename": "GraphVideo"',
    ],
)
def test_parse_instagram_html_modern_video_markers_override_square_cover(marker):
    html = (
        '<meta property="og:image" '
        'content="https://scontent.cdninstagram.com/v/t51/cover.jpg?stp=s1080x1080">'
        f"{{{marker}}}"
    )
    result = VideoDownloader._parse_instagram_html(html)
    assert result["media_kind"] == "video"
    assert result["has_video_marker"] is True


def test_parse_instagram_html_bare_og_image_is_unknown_not_photo():
    html = '<meta property="og:image" content="https://cdn.example.com/cover.jpg">'
    result = VideoDownloader._parse_instagram_html(html)
    assert result["media_kind"] == "unknown"


def test_parse_instagram_html_prefers_largest_image_versions2_candidate():
    large = "https://scontent.cdninstagram.com/v/t51/portrait-large.jpg"
    small = "https://scontent.cdninstagram.com/v/t51/portrait-small.jpg"
    html = (
        '{"media_type":1,"image_versions2":{"candidates":['
        f'{{"width":320,"height":568,"url":"{small}"}},'
        f'{{"url":"{large}","height":1920,"width":1080}}]}}'
    )
    result = VideoDownloader._parse_instagram_html(html)
    assert result["media_kind"] == "photo"
    assert result["image_urls"] == [large]


def test_parse_instagram_html_extracts_title():
    html = '<meta property="og:title" content="My Post Title">'
    result = VideoDownloader._parse_instagram_html(html)
    assert result["title"] == "My Post Title"


def test_parse_instagram_html_deduplicates_images():
    html = (
        '<meta property="og:image" content="https://cdn.example.com/photo.jpg">'
        '<meta property="og:image" content="https://cdn.example.com/photo.jpg">'
    )
    result = VideoDownloader._parse_instagram_html(html)
    assert result["image_urls"].count("https://cdn.example.com/photo.jpg") == 1


def test_parse_instagram_html_empty():
    result = VideoDownloader._parse_instagram_html("")
    assert result["image_urls"] == []
    assert result["video_url"] is None
    assert result["has_video_marker"] is False
    assert result["title"] is None


@pytest.mark.parametrize(
    "host",
    [
        "scontent.cdninstagram.com",
        "scontent-iad3-1.cdninstagram.com",
        "scontent-iad3-1.fbcdn.net",
    ],
)
def test_is_instagram_cdn_host_accepts_real_cdn(host):
    assert _is_instagram_cdn_host(host) is True


@pytest.mark.parametrize(
    "host",
    [
        # Regression: "scontent" substring match would have accepted this.
        "scontent.evil.com",
        "scontent-iad3.malicious.org",
        "notcdninstagram.com",
        "example.com",
        "",
        None,
    ],
)
def test_is_instagram_cdn_host_rejects_look_alikes(host):
    assert _is_instagram_cdn_host(host) is False


def test_is_resized_variant_detects_stp_size_marker():
    assert VideoDownloader._is_resized_variant(
        "https://scontent.cdninstagram.com/v/t51/photo.jpg?stp=dst-jpg_e35_s1080x1080&oh=a"
    )
    assert VideoDownloader._is_resized_variant(
        "https://scontent.cdninstagram.com/v/t51/photo.jpg?stp=dst-jpg_e35_s640x640&oh=a"
    )
    assert not VideoDownloader._is_resized_variant(
        "https://scontent.cdninstagram.com/v/t51/photo.jpg?stp=dst-jpg_e35&oh=a"
    )
    assert not VideoDownloader._is_resized_variant(
        "https://scontent.cdninstagram.com/v/t51/photo.jpg"
    )


def test_parse_instagram_html_prefers_display_url_over_og_image():
    # Embed pages put the uncropped original in display_url and a square-cropped
    # preview in og:image — make sure display_url wins the ordering.
    html = (
        '<meta property="og:image" '
        'content="https://scontent.cdninstagram.com/v/t51/photo.jpg?stp=s1080x1080">'
        '{"display_url": "https://scontent.cdninstagram.com/v/t51/photo.jpg?stp=e35"}'
    )
    result = VideoDownloader._parse_instagram_html(html)
    assert result["image_urls"][0] == "https://scontent.cdninstagram.com/v/t51/photo.jpg?stp=e35"


# ── _extract_ig_shortcode ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.instagram.com/p/ABC123/", "ABC123"),
        ("https://www.instagram.com/reel/XYZ789/", "XYZ789"),
        ("https://www.instagram.com/tv/DEF456/", "DEF456"),
        ("https://www.instagram.com/reels/GHI012/", "GHI012"),
    ],
)
def test_extract_ig_shortcode(url, expected):
    assert VideoDownloader._extract_ig_shortcode(url) == expected


def test_extract_ig_shortcode_returns_none_for_profile():
    assert VideoDownloader._extract_ig_shortcode("https://www.instagram.com/user/") is None


# ── download: cookie retry logic ─────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "failure"),
    [
        (
            "https://youtube.com/watch?v=cookietest",
            "does not look like a netscape format cookies file",
        ),
        ("https://youtu.be/cookietest", "Requested format is not available"),
        ("https://youtube.com/shorts/cookietest", "HTTP Error 403: Forbidden"),
        ("https://youtube.com/watch?v=cookietest", "Sign in to confirm you’re not a bot"),
        ("https://www.instagram.com/reel/abc/", "Instagram sent an empty media response"),
        ("https://www.instagram.com/reel/abc/", "login_required"),
        ("https://www.instagram.com/reel/abc/", "Failed to parse JSON (caused by JSONDecodeError)"),
        ("https://www.instagram.com/reel/abc/", "HTTP Error 401: Unauthorized"),
        ("https://www.instagram.com/reel/abc/", "HTTP Error 403: Forbidden"),
    ],
)
async def test_download_retries_origin_without_cookies(tmp_path, url, failure):
    """A public retry stays on the original platform and drops the session."""
    from yt_dlp.utils import DownloadError

    d = make_downloader(tmp_path)
    video = fake_video(tmp_path, "video.mp4")

    call_count = 0

    def fake_extract(download_url, download=True):
        nonlocal call_count
        call_count += 1
        assert download_url == url
        if call_count == 1:
            raise DownloadError(failure)
        return {"title": "Retried", "duration": 5.0}

    with patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls:
        mock_ydl = MagicMock()
        mock_cls.return_value.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.side_effect = fake_extract
        mock_ydl.prepare_filename.return_value = str(video)

        # Inject a cookiefile so the retry branch is reachable.
        original_get_ydl_opts = d._get_ydl_opts

        def patched_get_ydl_opts(output_path, u, *, quality="standard"):
            opts = original_get_ydl_opts(output_path, u)
            opts["cookiefile"] = "/fake/cookies.txt"
            return opts

        d._get_ydl_opts = patched_get_ydl_opts
        result = await d.download(url)

    assert result.success
    assert call_count == 2
    assert mock_cls.call_args_list[0].args[0]["cookiefile"] == "/fake/cookies.txt"
    assert "cookiefile" not in mock_cls.call_args_list[1].args[0]


def test_instagram_empty_response_and_mirror_timeout(tmp_path):
    from yt_dlp.utils import DownloadError

    d = make_downloader(tmp_path)
    with patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls:
        extract = mock_cls.return_value.__enter__.return_value.extract_info
        extract.side_effect = [
            DownloadError("Instagram sent an empty media response"),
            DownloadError("HTTP Error 504: Gateway Timeout"),
        ]
        result = d._download_sync("https://www.instagram.com/reel/abc/", {})
    assert not result.success
    assert result.error_code == "downloader.error.instagram_unavailable"
    assert result.error_args is None
    assert [call.args[0] for call in extract.call_args_list] == [
        "https://www.instagram.com/reel/abc/",
        "https://kkinstagram.com/reel/abc/",
    ]


def test_instagram_html_response_without_session_does_not_retry(tmp_path):
    from yt_dlp.utils import DownloadError

    d = make_downloader(tmp_path)
    with patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls:
        extract = mock_cls.return_value.__enter__.return_value.extract_info
        extract.side_effect = DownloadError("Failed to parse JSON")
        result = d._download_sync("https://www.instagram.com/reel/abc/", {})
    assert not result.success
    extract.assert_called_once()


@pytest.mark.parametrize(
    ("cookiefile", "failure"),
    [
        (None, "Requested format is not available"),
        ("youtube.txt", "Private video"),
        ("youtube.txt", "Video unavailable"),
        ("youtube.txt", "HTTP Error 429: Too Many Requests"),
    ],
)
def test_youtube_skips_unhelpful_retries(tmp_path, cookiefile, failure):
    from yt_dlp.utils import DownloadError

    d = make_downloader(tmp_path)
    with patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls:
        mock_cls.return_value.__enter__.return_value.extract_info.side_effect = DownloadError(
            failure
        )
        result = d._download_sync("https://youtu.be/cookietest", {"cookiefile": cookiefile})
    assert not result.success
    mock_cls.assert_called_once()


# ── download: photo frame extraction ─────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("duration", [None, 0.0, 0.5])
async def test_download_keeps_instagram_video_when_duration_missing_or_short(tmp_path, duration):
    """A real /p/*.mp4 stays video even when Instagram omits or rounds duration."""
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path, "downloaded.mp4")
    url = "https://www.instagram.com/p/ABC123/"

    with (
        patch.object(d, "_try_instagram_photo", return_value=None),
        patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls,
    ):
        mock_ydl = MagicMock()
        mock_cls.return_value.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = {"title": "Video Post", "duration": duration}
        mock_ydl.prepare_filename.return_value = str(video)

        with patch.object(d, "_extract_photo_frame") as mock_extract:
            result = await d.download(url)

    assert result.success
    assert result.is_photo is False
    assert result.file_path == str(video)
    mock_extract.assert_not_called()


@pytest.mark.asyncio
async def test_download_skips_photo_extraction_for_reel(tmp_path):
    """/reel/ URLs are never treated as photo candidates."""
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path, "reel.mp4")
    url = "https://www.instagram.com/reel/XYZ789/"

    with patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls:
        mock_ydl = MagicMock()
        mock_cls.return_value.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = {"title": "Reel", "duration": 0.0}
        mock_ydl.prepare_filename.return_value = str(video)

        with patch.object(d, "_extract_photo_frame") as mock_extract:
            result = await d.download(url)

    mock_extract.assert_not_called()
    assert result.success
    assert result.is_photo is False


@pytest.mark.asyncio
async def test_download_skips_photo_extraction_when_duration_above_threshold(tmp_path):
    """/p/ posts with duration > 1s are treated as videos."""
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path, "longvideo.mp4")
    url = "https://www.instagram.com/p/VIDEO123/"

    with patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls:
        mock_ydl = MagicMock()
        mock_cls.return_value.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = {"title": "Long", "duration": 30.0}
        mock_ydl.prepare_filename.return_value = str(video)

        with patch.object(d, "_extract_photo_frame") as mock_extract:
            result = await d.download(url)

    mock_extract.assert_not_called()
    assert result.success


# ── download: Twitter / X image posts ────────────────────────────────────────


@pytest.mark.asyncio
async def test_download_twitter_image_via_prepare_filename(tmp_path):
    """yt-dlp downloading a jpg for a Twitter photo post → returned as is_photo=True."""
    d = make_downloader(tmp_path)
    photo = fake_video(tmp_path, "tweet_img.jpg")
    url = "https://x.com/user/status/123456789"

    with (
        patch.object(d, "_fetch_twitter_media", return_value=None),
        patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls,
    ):
        mock_ydl = MagicMock()
        mock_cls.return_value.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = {"title": "Tweet photo", "duration": None}
        mock_ydl.prepare_filename.return_value = str(photo)

        result = await d.download(url)

    assert result.success
    assert result.is_photo is True
    assert result.photo_paths == [str(photo)]
    assert not result.from_cache


@pytest.mark.asyncio
async def test_download_twitter_image_via_progress_hook(tmp_path):
    """Image file captured by the progress hook is returned as is_photo=True."""
    d = make_downloader(tmp_path)
    photo = fake_video(tmp_path, "hook_img.jpg")
    url = "https://twitter.com/user/status/111222333"

    class FakeYDL:
        def __init__(self, opts):
            self._hooks = opts.get("progress_hooks", [])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def extract_info(self, _url, download=True):
            for hook in self._hooks:
                hook({"status": "finished", "filename": str(photo)})
            return {"title": "Hook photo", "duration": None}

        def prepare_filename(self, info):
            return str(photo)

    with (
        patch.object(d, "_fetch_twitter_media", return_value=None),
        patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL", FakeYDL),
    ):
        result = await d.download(url)

    assert result.success
    assert result.is_photo is True
    assert result.photo_paths == [str(photo)]


@pytest.mark.asyncio
async def test_download_twitter_multi_image_returns_carousel(tmp_path):
    """Multiple images captured via progress hook → photo carousel."""
    d = make_downloader(tmp_path)
    photo1 = fake_video(tmp_path, "tw_1.jpg")
    photo2 = fake_video(tmp_path, "tw_2.jpg")
    url = "https://x.com/user/status/999888777"

    class FakeYDL:
        def __init__(self, opts):
            self._hooks = opts.get("progress_hooks", [])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def extract_info(self, _url, download=True):
            for hook in self._hooks:
                hook({"status": "finished", "filename": str(photo1)})
                hook({"status": "finished", "filename": str(photo2)})
            return {"title": "Multi-image tweet", "duration": None}

        def prepare_filename(self, info):
            return str(photo1)

    with (
        patch.object(d, "_fetch_twitter_media", return_value=None),
        patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL", FakeYDL),
    ):
        result = await d.download(url)

    assert result.success
    assert result.is_photo is True
    assert len(result.photo_paths) == 2
    assert str(photo1) in result.photo_paths
    assert str(photo2) in result.photo_paths


@pytest.mark.asyncio
async def test_download_twitter_video_not_treated_as_photo(tmp_path):
    """Twitter video (mp4) must NOT be returned as a photo."""
    d = make_downloader(tmp_path)
    video = fake_video(tmp_path, "tweet_video.mp4")
    url = "https://x.com/user/status/555444333"

    with (
        patch.object(d, "_fetch_twitter_media", return_value=None),
        patch("src.services.ytdlp_backend.yt_dlp.YoutubeDL") as mock_cls,
    ):
        mock_ydl = MagicMock()
        mock_cls.return_value.__enter__.return_value = mock_ydl
        mock_ydl.extract_info.return_value = {"title": "Tweet video", "duration": 15.0}
        mock_ydl.prepare_filename.return_value = str(video)

        result = await d.download(url)

    assert result.success
    assert result.is_photo is False
    assert result.photo_paths is None
