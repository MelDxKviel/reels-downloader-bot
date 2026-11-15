"""Exercise real yt-dlp file writes with long IDs returned by the Instagram mirror."""

from pathlib import Path

import pytest
import yt_dlp
from yt_dlp.utils import DownloadError

from src.services.downloader import VideoDownloader


@pytest.mark.parametrize("slide_count", [1, 2])
async def test_mirror_long_ids_download_to_distinct_short_filenames(
    tmp_path, monkeypatch, slide_count
):
    source_files = []
    for index in range(slide_count):
        source = tmp_path / f"source-{index}.mp4"
        source.write_bytes(bytes([index + 1]) * 1024)
        source_files.append(source)
    download_dir = tmp_path / "downloads"
    service = VideoDownloader(str(download_dir))
    service.has_ffmpeg = False
    calls = []

    class LocalYoutubeDL(yt_dlp.YoutubeDL):
        def __init__(self, opts):
            super().__init__(
                {**opts, "enable_file_urls": True, "cachedir": False, "noprogress": True}
            )

        def extract_info(self, url, download=True):
            calls.append(url)
            if "kkinstagram.com" not in url:
                raise DownloadError(
                    "Requested content is not available, rate-limit or login required"
                )
            # Same long prefix, different suffixes: truncation alone would overwrite slides.
            entries = [
                {
                    "id": "AQ" * 60 + ".mp4?" + "_nc_token=длинный&" * 30 + str(index),
                    "title": f"Slide {index}",
                    "url": source.as_uri(),
                    "ext": "mp4",
                    "vcodec": "avc1",
                    "acodec": "mp4a",
                    "width": 720,
                    "height": 1280,
                    "duration": 1,
                }
                for index, source in enumerate(source_files)
            ]
            info = (
                {
                    "_type": "playlist",
                    "id": "post",
                    "title": "Post",
                    "extractor": "generic",
                    "extractor_key": "Generic",
                    "webpage_url": url,
                    "entries": entries,
                }
                if slide_count > 1
                else entries[0]
            )
            return self.process_ie_result(info, download=download)

    monkeypatch.setattr("src.services.ytdlp_backend.yt_dlp.YoutubeDL", LocalYoutubeDL)
    # Do not depend on the developer's configured Instagram session.
    monkeypatch.setattr(service, "_get_instagram_cookiefile", lambda: None)

    result = await service._download_source("https://www.instagram.com/reel/DeUsZ4yMXKK/")

    assert result.success, result.error
    paths = [Path(slide.local_path) for slide in result.carousel_slides or []]
    if slide_count == 1:
        paths = [Path(result.file_path)]
    assert len(paths) == len(set(paths)) == slide_count
    assert [path.read_bytes() for path in paths] == [path.read_bytes() for path in source_files]
    assert all(path.parent == download_dir and len(path.name.encode()) <= 100 for path in paths)
    assert set(download_dir.iterdir()) == set(paths)
    assert calls == [
        "https://www.instagram.com/reel/DeUsZ4yMXKK/",
        "https://kkinstagram.com/reel/DeUsZ4yMXKK/",
    ]
