"""TikTok photo mode uses a different post payload from video mode."""

from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

import yt_dlp
from yt_dlp.extractor.tiktok import TikTokVMIE

from src.services.media import MAX_CAROUSEL_ITEMS, CarouselSlide, DownloadResult
from src.services.url_utils import tiktok_photo_page


class TikTokMixin:
    def _download_tiktok_post(self, url: str, opts: dict) -> DownloadResult:
        photo = tiktok_photo_page(url)
        if photo or TikTokVMIE.suitable(url):
            with yt_dlp.YoutubeDL(opts) as ydl:
                if not photo:
                    # Resolve once, before yt-dlp dispatches to the video or generic extractor.
                    redirect = ydl.extract_info(url, download=False, process=False)
                    url = redirect["url"]
                    photo = tiktok_photo_page(url)
                if photo:
                    return self._download_tiktok_photos(ydl, *photo)
        return self._download_sync(url, opts)

    def _download_tiktok_photos(self, ydl, post_id: str, page_url: str) -> DownloadResult:
        # The /photo/ landing page can omit the images. The /video/ view of
        # that same ID carries the photo-mode payload in webapp.video-detail.
        extractor = ydl.get_info_extractor("TikTok")
        post, status = extractor._extract_web_data_and_status(page_url, post_id)
        if status or not isinstance(post, dict) or str(post.get("id")) != post_id:
            return DownloadResult(success=False, error_code="downloader.error.no_info")
        image_post = post.get("imagePost")
        images = image_post.get("images") if isinstance(image_post, dict) else None
        if not isinstance(images, list) or not images:
            return DownloadResult(success=False, error_code="downloader.error.no_info")

        slides = []
        batch = uuid4().hex
        with ExitStack() as partial:
            for index, item in enumerate(images[:MAX_CAROUSEL_ITEMS]):
                image = item.get("imageURL") if isinstance(item, dict) else None
                urls = image.get("urlList") if isinstance(image, dict) else None
                if not isinstance(urls, list):
                    return DownloadResult(success=False, error_code="downloader.error.no_info")
                for url in urls:
                    if not isinstance(url, str) or not url.startswith("https://"):
                        continue
                    path = self._download_image_sync(
                        url,
                        str(self.download_dir / f"{batch}_{index}"),
                        referer="https://www.tiktok.com/",
                    )
                    if path:
                        partial.callback(Path(path).unlink, missing_ok=True)
                        slides.append(CarouselSlide(url=url, local_path=path))
                        break
                else:
                    return DownloadResult(
                        success=False, error_code="downloader.error.file_not_downloaded"
                    )
            partial.pop_all()

        return DownloadResult(
            success=True,
            file_path=slides[0].local_path,
            title=image_post.get("title") or post.get("desc"),
            is_photo=True,
            photo_paths=[slide.local_path for slide in slides],
            carousel_slides=slides if len(slides) > 1 else None,
            media_type_confirmed=True,
        )
