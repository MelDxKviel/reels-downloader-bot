"""Validate a browser export and keep only cookies for the requested platform."""

import json
import re
import time
from dataclasses import dataclass, field
from math import inf

MAX_COOKIE_BYTES = 256 * 1024
_HEADER = "# Netscape HTTP Cookie File\n"
_HTTP_ONLY = "#HttpOnly_"
# Each group needs one valid cookie. YouTube follows yt-dlp's _has_auth_cookies.
_REQUIRED = {
    "instagram": ({"sessionid"},),
    "youtube": ({"LOGIN_INFO"}, {"SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID"}),
}
_HOSTS = {
    "instagram": {"instagram.com", "www.instagram.com", "i.instagram.com"},
    "youtube": {"youtube.com", "www.youtube.com"},
}


class CookieImportError(ValueError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class CookieImport:
    payload: bytes = field(repr=False)
    count: int
    expires_at: int | None


def _json_rows(text: str):
    rows = json.loads(text)
    if isinstance(rows, dict):
        rows = rows["cookies"]
    if not isinstance(rows, list):
        raise CookieImportError("format")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("domain"), str):
            raise CookieImportError("format")
        domain = row["domain"]
        secure = row.get("secure", True)
        http_only = row.get("httpOnly", False)
        host_only = row.get("hostOnly", not domain.startswith("."))
        if not all(isinstance(flag, bool) for flag in (secure, http_only, host_only)):
            raise CookieImportError("format")
        if not host_only and not domain.startswith("."):
            domain = "." + domain
        expires = row.get("expirationDate", row.get("expires"))
        if expires is None or expires == -1:
            expires = 0
        yield (
            (_HTTP_ONLY if http_only else "") + domain,
            str(not host_only).upper(),
            row.get("path", "/"),
            str(secure).upper(),
            str(expires),
            row["name"],
            row["value"],
        )


def _netscape_rows(text: str):
    for line in text.replace("\r\n", "\n").split("\n"):
        if not line.strip() or (line.startswith("#") and not line.startswith(_HTTP_ONLY)):
            continue
        yield line.split("\t")


def _parse(platform: str, text: str) -> CookieImport:
    rows = _json_rows(text) if text.lstrip().startswith(("[", "{")) else _netscape_rows(text)
    required = _REQUIRED[platform]
    markers = set.union(*required)
    now = time.time()
    seen = matched = False
    cookies = {}
    auth = {}
    for row in rows:
        seen = True
        if not all(isinstance(v, str) and v.isascii() and v.isprintable() for v in row):
            raise CookieImportError("format")
        raw_domain, include, path, secure, expiry, name, value = row
        domain = raw_domain.removeprefix(_HTTP_ONLY).lower()
        host = domain.removeprefix(".")
        if host not in _HOSTS[platform]:
            continue
        matched = True
        if (
            include != str(domain.startswith(".")).upper()
            or secure not in ("TRUE", "FALSE")
            or not path.startswith("/")
            or ";" in path
            or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9a-zA-Z-]+", name)
            or ";" in value
            or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]+)?", expiry or "0")
        ):
            raise CookieImportError("format")
        timestamp = float(expiry or "0")
        if timestamp > 253402300799:  # last Unix second representable by datetime
            raise CookieImportError("format")
        # A positive sub-second timestamp is expired, never a session cookie.
        expires = max(1, int(timestamp)) if timestamp else 0
        if not value.strip():
            continue
        key = (domain, path, name)
        if name in markers:
            # Instagram uses both www.instagram.com and i.instagram.com.
            if path != "/" or (platform == "instagram" and host != "instagram.com"):
                continue
            # Keep the last live value per (domain, path, name) like CookieJar.
            if key not in auth or not expires or expires > now:
                auth[key] = expires or inf
        if expires and expires <= now:
            continue
        prefix = _HTTP_ONLY if raw_domain.startswith(_HTTP_ONLY) else ""
        cookies[key] = "\t".join(
            (prefix + domain, include, path, secure, str(expires), name, value)
        )

    if not seen:
        raise CookieImportError("format")
    if not matched:
        raise CookieImportError("domain")
    deadlines = []
    for names in required:
        candidates = [end for (_, _, name), end in auth.items() if name in names]
        if not candidates:
            raise CookieImportError("missing")
        deadlines.append(max(candidates))
    deadline = min(deadlines)
    if deadline <= now:
        raise CookieImportError("expired")
    payload = (_HEADER + "\n".join(cookies.values()) + "\n").encode()
    if len(payload) > MAX_COOKIE_BYTES:
        raise CookieImportError("too_large")
    return CookieImport(payload, len(cookies), None if deadline == inf else deadline)


def parse_cookies(platform: str, data: bytes) -> CookieImport:
    """Return a canonical Netscape file. Never include a bad row in an exception."""
    if platform not in _REQUIRED:
        raise CookieImportError("domain")
    if len(data) > MAX_COOKIE_BYTES:
        raise CookieImportError("too_large")
    try:
        return _parse(platform, data.decode("utf-8-sig"))
    except CookieImportError:
        raise
    except ValueError, KeyError, RecursionError:
        # JSON and Unicode exceptions can retain the complete source document.
        pass
    raise CookieImportError("format")
