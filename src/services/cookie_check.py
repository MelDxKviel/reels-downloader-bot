"""On-demand session checks. Never persist responses or follow redirects with cookies."""

import json
import re
from typing import Literal
from urllib.parse import urlsplit

import aiohttp

from src.services.media import _INSTAGRAM_APP_ID, _INSTAGRAM_ASBD_ID, BROWSER_USER_AGENT

type SessionStatus = Literal["active", "rejected", "unknown"]

_URLS = {
    "instagram": "https://i.instagram.com/api/v1/accounts/current_user/",
    "youtube": "https://www.youtube.com/",
}
_MAX_BYTES = 256 * 1024


def _cookie_header(payload: bytes, url: str) -> str:
    """Use only the validated export's root-path cookies for this host and its parent."""
    host = urlsplit(url).netloc
    domains = {host, host.partition(".")[2]}
    pairs = []
    for line in payload.decode().splitlines():
        line = line.removeprefix("#HttpOnly_")
        if not line or line.startswith("#"):
            continue
        domain, _, path, _, _, name, value = line.split("\t")
        if domain.lstrip(".") in domains and path == "/":
            pairs.append(f"{name}={value}")
    return "; ".join(pairs)


def _instagram_status(status: int, body: bytes) -> SessionStatus:
    data = json.loads(body)
    if not isinstance(data, dict):
        return "unknown"
    user = data.get("user")
    if "login_required" in (data.get("message"), data.get("error_type")):
        return "unknown" if user or data.get("status") == "ok" else "rejected"
    if status == 200 and data.get("status") == "ok" and isinstance(user, dict):
        if str(user.get("pk") or user.get("id")).isdecimal():
            return "active"
    return "unknown"


def _youtube_status(body: bytes) -> SessionStatus:
    # Inspect the top-level web config only. Page content may contain arbitrary text.
    flags = set()
    for match in re.finditer(rb"\bytcfg\.set\s*\(\s*({.*?})\s*\)\s*;", body, re.DOTALL):
        config = json.loads(match[1])
        flag = config.get("LOGGED_IN")
        if isinstance(flag, bool):
            flags.add(flag)
    if len(flags) != 1:
        return "unknown"
    return "active" if True in flags else "rejected"


async def check_session(platform: str, payload: bytes) -> SessionStatus:
    """Probe a filtered Netscape export without changing the saved session."""
    url = _URLS.get(platform)
    if not url:
        return "unknown"
    try:
        cookie = _cookie_header(payload, url)
        if not cookie:
            return "unknown"
        headers = {
            "User-Agent": BROWSER_USER_AGENT,
            "Cookie": cookie,
            "Accept-Encoding": "identity",
        }
        if platform == "instagram":
            headers.update(
                {
                    "X-IG-App-ID": _INSTAGRAM_APP_ID,
                    "X-ASBD-ID": _INSTAGRAM_ASBD_ID,
                    "X-IG-WWW-Claim": "0",
                    "Origin": "https://www.instagram.com",
                    "Referer": "https://www.instagram.com/",
                }
            )
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=7),
            cookie_jar=aiohttp.DummyCookieJar(),
            auto_decompress=False,
        ) as session:
            async with session.get(url, headers=headers, allow_redirects=False) as response:
                if response.status != 200 and not (
                    platform == "instagram" and response.status in {400, 401, 403}
                ):
                    return "unknown"
                body = bytearray()
                while len(body) < _MAX_BYTES:
                    chunk = await response.content.read(_MAX_BYTES - len(body))
                    if not chunk:
                        break
                    body.extend(chunk)
                if platform == "youtube":
                    return _youtube_status(bytes(body))
                return _instagram_status(response.status, bytes(body))
    except Exception:
        # Neither the source data nor HTTP errors (which may contain it) belong in logs.
        return "unknown"
