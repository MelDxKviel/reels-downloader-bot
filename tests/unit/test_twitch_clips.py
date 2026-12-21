from unittest.mock import Mock

import pytest
from yt_dlp.extractor.twitch import TwitchClipsIE

from src.bot.handlers import download
from src.services.downloader import DownloadResult, VideoDownloader
from src.services.i18n import Translator
from src.services.url_utils import (
    extract_url,
    extract_urls,
    get_platform_name,
    get_url_hash,
    is_supported_url,
)

from ._helpers import make_db, make_message, make_status_message

SLUG = "BlazingTalentedWerewolfDancingBaby-R8a4EfKe5EOW1f7b"
SHARED = f"https://www.twitch.tv/melharucos/clip/{SLUG}?tt_content=url&tt_medium=clips_api"
SHORT = f"https://clips.twitch.tv/{SLUG}"


@pytest.mark.parametrize(
    "url",
    [SHARED, SHORT, f"https://m.twitch.tv/user_1/clip/{SLUG}/", f"https://twitch.tv/clip/{SLUG}"],
)
def test_clip_links_share_cache(url):
    assert extract_url(f"Клип ({url}).") == url
    assert is_supported_url(url)
    assert get_platform_name(url) == "Twitch"
    assert get_url_hash(url) == get_url_hash(SHORT)


@pytest.mark.parametrize(
    "url",
    [
        "https://twitch.tv/melharucos",
        "https://www.twitch.tv/videos/123",
        "https://www.twitch.tv/user/clip/",
        "https://clips.twitch.tv/",
        "https://clips.twitch.tv/embed",
        "https://clips.twitch.tv.evil.com/Slug",
        "https://www.twitch.tv.evil.com/user/clip/Slug",
        "https://twitch.tv/user/clip/Slug/extra",
    ],
)
def test_non_clip_skipped_even_before_valid_clip(url):
    assert not is_supported_url(url)
    assert extract_url(url) is None
    assert extract_url(f"{url} {SHARED}") == SHARED
    assert extract_urls(f"{url} {SHARED} {SHORT} {SHORT}_2") == [SHARED, f"{SHORT}_2"]


async def test_twitch_download_and_inline_cache(tmp_path, monkeypatch):
    async def worker(service, url, allow_carousel, *, quality):
        return await service._download_source(url, allow_carousel, quality=quality)

    service = VideoDownloader(str(tmp_path), worker_runner=worker)
    monkeypatch.setattr(download, "downloader", service)
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"clip")
    backend = Mock(return_value=DownloadResult(success=True, file_path=str(path)))
    monkeypatch.setattr(service, "_download_sync", backend)
    msg = make_message(SHARED)
    msg.answer.return_value = make_status_message()
    msg.bot.send_video.return_value.video.file_id = "clip-id"
    db = make_db()
    db.get_user_download_quality.return_value = "720"

    await download.handle_url(msg, db, Translator("ru"))

    url, options = backend.call_args.args
    assert url == SHORT and TwitchClipsIE.suitable(url)
    assert options["noplaylist"] and options["format_sort"][0] == "res:720"
    msg.bot.send_video.assert_awaited_once()
    db.record_download.assert_awaited_once_with(
        user_id=msg.from_user.id, platform="Twitch", url=SHARED, success=True
    )
    assert service.get_telegram_file_id(SHORT, quality="720") == "clip-id"
    assert (await service.download(SHORT, quality="720")).from_cache
    backend.assert_called_once()
