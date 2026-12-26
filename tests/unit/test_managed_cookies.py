import os
import stat
from pathlib import Path

import pytest

from src.services import cookies
from src.services.cookie_import import MAX_COOKIE_BYTES, parse_cookies
from src.services.cookies import CookieStatus, cookie_status, update_cookies
from src.services.downloader import VideoDownloader
from src.services.media import DownloadResult

IG_URL = "https://www.instagram.com/reel/example/"
YT_URL = "https://youtu.be/example"


@pytest.fixture
def managed(tmp_path, monkeypatch):
    directory = tmp_path / "managed"
    monkeypatch.setattr(cookies, "MANAGED_DIR", directory)
    monkeypatch.setattr(cookies, "INSTA_COOKIES_FILE", None)
    monkeypatch.setattr(cookies, "YT_COOKIES_FILE", None)
    return directory


def _jar(platform="instagram", value="synthetic"):
    names = ("sessionid",) if platform == "instagram" else ("LOGIN_INFO", "SAPISID")
    data = "".join(f".{platform}.com\tTRUE\t/\tTRUE\t0\t{name}\t{value}\n" for name in names)
    return parse_cookies(platform, data.encode())


@pytest.mark.parametrize(
    ("platform", "setting", "url"),
    [("instagram", "INSTA_COOKIES_FILE", IG_URL), ("youtube", "YT_COOKIES_FILE", YT_URL)],
)
def test_existing_and_new_workers_observe_install_replace_reset(
    managed, tmp_path, monkeypatch, platform, setting, url
):
    server = tmp_path / "mount.txt"
    monkeypatch.setattr(cookies, setting, str(server))
    server.touch()
    assert cookie_status(platform) == CookieStatus(None)
    backup = _jar(platform, "server")
    server.write_bytes(backup.payload)
    bot = VideoDownloader(str(tmp_path / "downloads"))
    assert cookie_status(platform) == CookieStatus(None, backup)
    assert bot._get_ydl_opts("out", url)["cookiefile"] == str(server)

    assert update_cookies(platform, _jar(platform), None)
    worker = VideoDownloader(str(bot.download_dir / "job-new"))
    revision = cookie_status(platform).revision
    assert revision is not None
    replacement = _jar(platform, "replacement")
    assert update_cookies(platform, replacement, revision)
    status = cookie_status(platform)
    assert status.jar == replacement
    assert status.revision != revision
    for service in (bot, worker, VideoDownloader(str(bot.download_dir / "job-another"))):
        source = Path(service._get_ydl_opts("out", url)["cookiefile"])
        assert source.parent == managed
        assert source.read_bytes() == replacement.payload
        if platform == "instagram":
            assert next(iter(service._load_instagram_cookie_jar())).value == "replacement"
    assert update_cookies(platform, None, status.revision)
    assert cookie_status(platform) == CookieStatus(None, backup)
    assert server.read_bytes() == backup.payload
    assert worker._get_ydl_opts("out", url)["cookiefile"] == str(server)
    assert not list(managed.iterdir())


def test_reset_during_download_does_not_restore_managed_jar(managed, tmp_path, monkeypatch):
    worker = VideoDownloader(str(tmp_path / "job-download"))
    assert update_cookies("instagram", _jar(), None)
    original = worker._get_ydl_opts("out", IG_URL)

    def fake_download(url, opts):
        snapshot = Path(opts["cookiefile"])
        assert snapshot.parent == worker.download_dir
        assert update_cookies("instagram", None, cookie_status("instagram").revision)
        assert snapshot.read_bytes() == _jar().payload
        snapshot.write_bytes(b"yt-dlp refreshed the working copy")
        return DownloadResult(success=True)

    monkeypatch.setattr(worker, "_download_sync_with_opts", fake_download)
    assert worker._download_sync(IG_URL, original).success
    assert not list(worker.download_dir.iterdir())
    # A second job resolved the same path but hasn't started its snapshot yet.
    prepared, snapshot = worker._prepare_ydl_cookie_snapshot(original)
    assert snapshot is None
    assert "cookiefile" not in prepared
    assert not list(managed.iterdir())
    assert cookie_status("instagram") == CookieStatus(None)


def test_separate_platforms_and_media_cache(managed, tmp_path):
    bot = VideoDownloader(str(tmp_path / "downloads"))
    for platform in ("instagram", "youtube"):
        assert update_cookies(platform, _jar(platform), None)
    youtube = cookie_status("youtube")
    assert update_cookies("instagram", None, cookie_status("instagram").revision)
    for url in (IG_URL, "https://kkinstagram.com/reel/a/", "https://x.com/u/status/1"):
        assert "cookiefile" not in bot._get_ydl_opts("out", url)
    video = bot.download_dir / "video.mp4"
    video.write_bytes(b"video")
    bot.add_to_cache(YT_URL, DownloadResult(success=True, file_path=str(video)))
    assert bot.clear_cache() == 1
    assert not video.exists()
    assert cookie_status("youtube") == youtube
    assert Path(bot._get_ydl_opts("out", YT_URL)["cookiefile"]).read_bytes() == youtube.jar.payload


def test_stale_admin_actions_leave_the_newer_session_alone(managed):
    assert update_cookies("instagram", _jar(), None)
    old = cookie_status("instagram")
    assert update_cookies("instagram", _jar(value="new"), old.revision)
    new = cookie_status("instagram")
    for stale in (None, old.revision):
        assert not update_cookies("instagram", _jar(value="late"), stale)
        assert not update_cookies("instagram", None, stale)
    assert cookie_status("instagram") == new


@pytest.mark.parametrize("operation", ["fsync", "replace"])
def test_failed_write_preserves_previous_file(managed, monkeypatch, operation):
    assert update_cookies("instagram", _jar(), None)
    before = cookie_status("instagram")
    new = _jar(value="new")

    def fail(*args):
        if operation == "replace":
            temp, dest = map(Path, args)
            assert temp.parent == dest.parent == managed
            assert temp.read_bytes() == new.payload
            assert dest.read_bytes() == before.jar.payload
        raise OSError("storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, operation, fail)
        with pytest.raises(OSError, match="storage failure"):
            update_cookies("instagram", new, before.revision)
    assert cookie_status("instagram") == before
    assert list(managed.iterdir()) == [managed / "instagram.txt"]


@pytest.mark.parametrize(
    ("data", "error"),
    [(b"bad data", "format"), (b"x" * (MAX_COOKIE_BYTES + 1), "too_large"), (b"", "format")],
    ids=("malformed", "oversized", "empty"),
)
def test_invalid_managed_jar_can_be_reset(managed, data, error):
    managed.mkdir()
    (managed / "instagram.txt").write_bytes(data)
    status = cookie_status("instagram")
    assert status.jar is None and status.error == error
    assert status.revision is not None
    assert update_cookies("instagram", None, status.revision)


def test_mounted_json_is_not_reported_as_usable(tmp_path, monkeypatch):
    source = tmp_path / "export.json"
    source.write_bytes(b'[{"domain":".instagram.com","name":"sessionid","value":"demo"}]')
    monkeypatch.setattr(cookies, "INSTA_COOKIES_FILE", str(source))
    assert cookie_status("instagram") == CookieStatus(None, error="format")


def test_non_regular_files_are_never_replaced_or_read(managed, tmp_path):
    (managed / "instagram.txt").mkdir(parents=True)
    assert cookie_status("instagram").error == "storage"
    assert VideoDownloader(str(tmp_path / "job"))._get_instagram_cookiefile() is None
    with pytest.raises(OSError):
        update_cookies("instagram", _jar(), None)
    with pytest.raises(ValueError):
        update_cookies("../instagram", _jar(), None)


@pytest.mark.parametrize("link_directory", [True, False])
def test_symlinks_are_never_followed(managed, tmp_path, link_directory):
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "instagram.txt"
    target.write_bytes(_jar().payload)
    try:
        if link_directory:
            managed.symlink_to(outside, target_is_directory=True)
        else:
            managed.mkdir()
            (managed / "instagram.txt").symlink_to(target)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    assert cookie_status("instagram").error == "storage"
    with pytest.raises(OSError):
        update_cookies("instagram", _jar(value="new"), None)
    assert target.read_bytes() == _jar().payload


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_posix_permissions(managed):
    managed.mkdir(mode=0o755)
    assert update_cookies("instagram", _jar(), None)
    assert stat.S_IMODE(managed.stat().st_mode) == 0o700
    assert stat.S_IMODE((managed / "instagram.txt").stat().st_mode) == 0o600
