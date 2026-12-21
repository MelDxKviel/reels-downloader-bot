"""
Pure URL utility functions: normalization, platform detection, Instagram fallback logic.
"""

import hashlib
import re
from collections.abc import Iterator
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

# Hostnames (and their subdomains) that we will accept for downloading.
# Matched against the parsed URL host, never against the raw string, so
# look-alikes like ``youtube.com.evil.com`` cannot slip through.
_SUPPORTED_HOSTS = frozenset(
    {
        "youtube.com",
        "youtu.be",
        "instagram.com",
        "kkinstagram.com",
        "tiktok.com",
        "twitter.com",
        "x.com",
    }
)

# Маркеры ошибок yt-dlp, означающих, что Instagram заблокировал анонимный
# доступ (нужна авторизация, кончился лимит запросов или IP в чёрном списке).
# Все они лечатся одинаково — повтором через зеркало kkinstagram, поэтому
# сюда входят не только явные auth-ошибки, но и "empty media response" /
# "rate-limit reached": так yt-dlp сообщает, что Instagram вернул пустой
# ответ анонимному запросу (частый случай для датацентровых IP).
INSTAGRAM_AUTH_ERROR_MARKERS = (
    "sign in",
    "login",
    "login_required",
    "requires authentication",
    "authentication required",
    "not logged in",
    "consent_required",
    "checkpoint_required",
    "empty media response",
    "rate-limit reached",
    "rate limit reached",
)

# URL pattern shared by all text/inline handlers. The lookahead after the
# trusted host enforces a hostname boundary so look-alikes like
# ``https://m.youtube.com.evil.com/path`` do NOT match as supported URLs —
# without it the regex would greedily include the evil suffix in
# ``[^\s<>"\']*`` and the match would reach the downloader.
URL_PATTERN = re.compile(
    r"https?://(?:[\w-]+\.)*"
    r"(?:youtube\.com|youtu\.be|instagram\.com|kkinstagram\.com"
    r"|tiktok\.com|twitter\.com|x\.com|twitch\.tv)"
    r"(?=[/:?#]|$)"
    r'[^\s<>"\']*',
    re.IGNORECASE,
)

# Twitch also hosts live channels and full broadcasts. Accept only clip paths.
_TWITCH_CLIP_URL = re.compile(
    r"https?://(?:clips\.twitch\.tv/|(?:(?:www|m|go)\.)?twitch\.tv/(?:\w+/)?clip/)"
    r"(?P<slug>[\w-]+)/?(?:[?#]\S*)?",
    re.IGNORECASE | re.ASCII,
)

# Punctuation we strip from the tail of a captured URL. Users commonly write
# sentences like "смотри https://x.com/abc, круто", and the regex above would
# otherwise greedily include the trailing comma/dot/quote.
_TRAILING_URL_PUNCT = ".,;:!?)\"'»>]}"

_TRACKING_PARAM_NAMES = frozenset({"si", "feature", "ref"})


def _is_tracking_param(name: str) -> bool:
    return name.startswith("utm_") or name in _TRACKING_PARAM_NAMES


def twitch_clip_url(url: str) -> str | None:
    """Use the case-sensitive clip slug for both yt-dlp and cache identity."""
    match = _TWITCH_CLIP_URL.fullmatch(url)
    if not match or match["slug"].lower() == "embed":
        return None
    return f"https://clips.twitch.tv/{match['slug']}"


def normalize_url(url: str) -> str:
    """Canonicalize Twitch clips or strip tracking parameters (utm_*, si, feature, ref).

    Uses a proper URL parser so that removing the first query parameter does
    not leave a dangling ``&`` (the previous regex-only version produced
    invalid URLs like ``?utm=x&v=y`` → ``&v=y``).
    """
    if clip := twitch_clip_url(url):
        return clip
    try:
        parsed = urlparse(url)
    except ValueError:
        return url
    if not parsed.query:
        return url
    filtered = [
        (name, value)
        for name, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not _is_tracking_param(name)
    ]
    new_query = urlencode(filtered)
    return urlunparse(parsed._replace(query=new_query))


def _supported_urls(text: str | None) -> Iterator[str]:
    for match in URL_PATTERN.finditer(text or ""):
        url = match.group(0).rstrip(_TRAILING_URL_PUNCT)
        if is_supported_url(url):
            yield url


def extract_url(text: Optional[str]) -> Optional[str]:
    """Return the first supported URL with trailing punctuation stripped."""
    return next(_supported_urls(text), None)


def extract_urls(text: str | None) -> list[str]:
    """Return distinct supported URLs in order, keeping the first original spelling.

    Tracking-only variants share the same identity as the download cache.
    """
    urls = []
    seen = set()
    for url in _supported_urls(text):
        normalized = normalize_url(url)
        if normalized not in seen:
            seen.add(normalized)
            urls.append(url)
    return urls


def get_url_hash(url: str) -> str:
    """Return a 16-char MD5 hex digest of the normalized URL."""
    return hashlib.md5(normalize_url(url).encode()).hexdigest()[:16]


def is_supported_url(url: str) -> bool:
    """True if ``url`` points at a host we know how to download from.

    Uses ``urlparse`` so look-alike domains (``youtube.com.evil.com``) are
    rejected — substring matching is not safe here.
    """
    if twitch_clip_url(url):
        return True
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    return any(host == base or host.endswith("." + base) for base in _SUPPORTED_HOSTS)


def get_platform_name(url: str) -> str:
    if twitch_clip_url(url):
        return "Twitch"
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return "Unknown"
    if (
        host == "youtube.com"
        or host.endswith(".youtube.com")
        or host == "youtu.be"
        or host.endswith(".youtu.be")
    ):
        return "YouTube"
    if (
        host == "instagram.com"
        or host.endswith(".instagram.com")
        or host == "kkinstagram.com"
        or host.endswith(".kkinstagram.com")
    ):
        return "Instagram"
    if host == "tiktok.com" or host.endswith(".tiktok.com"):
        return "TikTok"
    if (
        host == "twitter.com"
        or host.endswith(".twitter.com")
        or host == "x.com"
        or host.endswith(".x.com")
    ):
        return "X/Twitter"
    return "Unknown"


def is_youtube_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return (
        host == "youtube.com"
        or host.endswith(".youtube.com")
        or host == "youtu.be"
        or host.endswith(".youtu.be")
    )


def tiktok_photo_page(url: str) -> tuple[str, str] | None:
    """Return the post ID and the TikTok page carrying its full image metadata."""
    parsed = urlparse(url)
    if parsed.hostname not in {"tiktok.com", "www.tiktok.com", "m.tiktok.com"}:
        return None
    match = re.fullmatch(r"/@([\w.-]*)/photo/([0-9]+)/?", parsed.path)
    if not match:
        return None
    author, post_id = match.groups()
    return post_id, f"https://www.tiktok.com/@{author}/video/{post_id}"


def is_instagram_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "instagram.com" or host.endswith(".instagram.com")


def is_single_youtube_video_url(url: str) -> bool:
    """Accept video links while rejecting channel and playlist-only requests."""
    if not is_youtube_url(url):
        return False
    parsed = urlparse(url)
    path = parsed.path.strip("/")
    host = (parsed.hostname or "").lower()
    if host == "youtu.be" or host.endswith(".youtu.be"):
        return bool(path and "/" not in path)
    if path == "watch":
        return any(name == "v" and value for name, value in parse_qsl(parsed.query))
    parts = path.split("/")
    return (
        len(parts) == 2
        and parts[0] in {"shorts", "live", "embed", "v"}
        and bool(parts[1])
        and parts[1] != "videoseries"
    )


def is_twitter_url(url: str) -> bool:
    """True for X/Twitter URLs (twitter.com or x.com, incl. subdomains)."""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return (
        host == "twitter.com"
        or host.endswith(".twitter.com")
        or host == "x.com"
        or host.endswith(".x.com")
    )


def is_instagram_post_url(url: str) -> bool:
    """True for Instagram URLs pointing to a single post/reel/tv item."""
    if not (is_instagram_url(url) or is_kkinstagram_url(url)):
        return False
    path = urlparse(url).path or ""
    return bool(re.search(r"/(?:p|reel|reels|tv)/[^/?#]+", path, re.IGNORECASE))


def is_instagram_photo_candidate_url(url: str) -> bool:
    """
    True only для URL вида /p/<shortcode> — такие посты могут быть фото или
    каруселью фото. /reel/, /reels/ и /tv/ всегда видео, проверять их на
    фото бессмысленно.
    """
    if not (is_instagram_url(url) or is_kkinstagram_url(url)):
        return False
    path = urlparse(url).path or ""
    return bool(re.search(r"/p/[^/?#]+", path, re.IGNORECASE))


def is_kkinstagram_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "kkinstagram.com" or host.endswith(".kkinstagram.com")


def build_kkinstagram_url(url: str) -> Optional[str]:
    if not is_instagram_url(url):
        return None
    parsed = urlparse(url)
    return urlunparse(parsed._replace(netloc="kkinstagram.com"))


def should_retry_with_kkinstagram(url: str, error_msg_lower: str) -> bool:
    if is_kkinstagram_url(url) or not is_instagram_url(url):
        return False
    return any(marker in error_msg_lower for marker in INSTAGRAM_AUTH_ERROR_MARKERS)
