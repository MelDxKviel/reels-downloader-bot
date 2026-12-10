import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from yt_dlp.extractor.tiktok import TikTokIE, TikTokVMIE
from yt_dlp.networking import Response

from src.services.downloader import DownloadResult, VideoDownloader

SHORT = "https://vt.tiktok.com/ZSsde1WjK/"
PHOTO = "https://www.tiktok.com/@example/photo/123"
VIDEO = "https://www.tiktok.com/@example/video/123"
CDN = "https://p16-common-sign.tiktokcdn-eu.com/"


def mock_post(monkeypatch, images, post_id="123"):
    payload = {"id": post_id, "desc": "Photos", "imagePost": {"images": images}}
    scope = {"webapp.video-detail": {"statusCode": 0, "itemInfo": {"itemStruct": payload}}}
    data = json.dumps({"__DEFAULT_SCOPE__": scope})
    html = f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{data}</script>'
    response = Response(io.BytesIO(html.encode()), VIDEO, {"Content-Type": "text/html"})
    page = Mock(return_value=(html, response))
    monkeypatch.setattr(TikTokIE, "_download_webpage_handle", page)
    return page


def image(name):
    return {"imageURL": {"urlList": [CDN + name]}}


@pytest.mark.parametrize("count", [1, 3, 21])
async def test_short_link_downloads_ordered_photos(monkeypatch, tmp_path, count):
    service = VideoDownloader(str(tmp_path))
    redirect = Mock(return_value=SimpleNamespace(url=PHOTO + "?_r=1"))
    monkeypatch.setattr(TikTokVMIE, "_request_webpage", redirect)
    images = [image(str(i)) for i in range(count)]
    page = mock_post(monkeypatch, images)

    def open_image(request, timeout):
        assert request.get_header("Referer") == "https://www.tiktok.com/"
        content = request.full_url.removeprefix(CDN).encode().ljust(1024)
        response = io.BytesIO(content)
        response.headers = {"Content-Type": "image/jpeg"}
        return response

    monkeypatch.setattr("src.services.media_io.urllib.request.urlopen", open_image)
    result = await service._download_source(SHORT)

    assert result.success and result.is_photo
    redirect.assert_called_once()
    assert page.call_args.args[:2] == (VIDEO, "123")
    assert result.file_path == result.photo_paths[0]
    expected = [str(i) for i in range(min(count, 20))]
    assert [Path(path).read_text().strip() for path in result.photo_paths] == expected
    if count > 1:
        assert [slide.url for slide in result.carousel_slides] == [CDN + i for i in expected]
        assert [slide.local_path for slide in result.carousel_slides] == result.photo_paths
    else:
        assert result.carousel_slides is None


async def test_mismatched_photo_id_is_rejected(monkeypatch, tmp_path):
    service = VideoDownloader(str(tmp_path))
    mock_post(monkeypatch, [image("other")], post_id="999")
    fetch = Mock()
    monkeypatch.setattr(service, "_download_image_sync", fetch)
    result = await service._download_source(PHOTO)
    assert not result.success
    fetch.assert_not_called()


async def test_partial_carousel_is_discarded(monkeypatch, tmp_path):
    service = VideoDownloader(str(tmp_path))
    mock_post(monkeypatch, [image("one"), image("two")])
    first = tmp_path / "first.jpg"
    first.touch()
    monkeypatch.setattr(service, "_download_image_sync", Mock(side_effect=[str(first), None]))
    result = await service._download_source(PHOTO)
    assert not result.success
    assert not first.exists()


async def test_short_video_uses_ordinary_downloader(monkeypatch, tmp_path):
    service = VideoDownloader(str(tmp_path))
    monkeypatch.setattr(
        TikTokVMIE, "_request_webpage", Mock(return_value=SimpleNamespace(url=VIDEO))
    )
    video = DownloadResult(success=True, file_path="video.mp4")
    fetch = Mock(return_value=video)
    monkeypatch.setattr(service, "_download_sync", fetch)
    assert await service._download_source(SHORT) is video
    assert fetch.call_args.args[0] == VIDEO
