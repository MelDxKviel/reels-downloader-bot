import json
import time
from http.cookiejar import MozillaCookieJar
from urllib.request import Request

import pytest
from yt_dlp.cookies import YoutubeDLCookieJar

from src.services.cookie_import import MAX_COOKIE_BYTES, CookieImportError, parse_cookies

IG = {"domain": ".instagram.com", "name": "sessionid", "value": "synthetic-secret"}


def _youtube(name, expires=0, domain=".youtube.com"):
    return {"domain": domain, "name": name, "value": "synthetic", "expirationDate": expires}


def _assert_invalid(data, reason, platform="instagram"):
    with pytest.raises(CookieImportError) as err:
        parse_cookies(platform, data)
    assert err.value.reason == reason
    assert str(err.value) == reason
    assert err.value.__context__ is None


def test_netscape_roundtrip_in_both_consumers(tmp_path):
    imported = parse_cookies(
        "instagram",
        b"\xef\xbb\xbf# Netscape HTTP Cookie File\r\n# private comment\r\n"
        b"#HttpOnly_.Instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tsynthetic-secret\r\n"
        b"www.instagram.com\tFALSE\t/\tFALSE\t\tcsrftoken\tcsrf\r\n"
        b".instagram.com\tTRUE\t/\tTRUE\t1\tsessionid\tstale\r\n"
        b".instagram.com.evil.com\tTRUE\t/\tTRUE\t0\tother\tforeign\r\n",
    )
    assert imported.count == 2
    assert imported.expires_at is None
    assert b"#HttpOnly_.instagram.com" in imported.payload
    assert b"private" not in imported.payload
    assert b"foreign" not in imported.payload
    assert b"stale" not in imported.payload
    assert "synthetic-secret" not in repr(imported)
    assert parse_cookies("instagram", imported.payload) == imported

    path = tmp_path / "import.txt"
    path.write_bytes(imported.payload)
    for jar in (MozillaCookieJar(), YoutubeDLCookieJar()):
        jar.load(str(path), ignore_discard=True)
        for host in ("i.instagram.com", "www.instagram.com", "kkinstagram.com"):
            request = Request(f"https://{host}/")
            jar.add_cookie_header(request)
            if host == "kkinstagram.com":
                assert request.get_header("Cookie") is None
            else:
                assert "sessionid=synthetic-secret" in request.get_header("Cookie")


@pytest.mark.parametrize("sid", ["SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID"])
def test_youtube_json_export_roundtrip(sid, tmp_path):
    end = int(time.time()) + 3600
    rows = [
        _youtube("LOGIN_INFO", end + 0.3, "www.youtube.com") | {"httpOnly": True},
        _youtube(sid, 0, "youtube.com") | {"hostOnly": False},
        _youtube("SAPISID", 0, ".google.com") | {"value": "unrelated"},
        IG,
    ]
    imported = parse_cookies("youtube", json.dumps({"cookies": rows}).encode())
    assert imported.count == 2
    assert imported.expires_at == end
    assert b"unrelated" not in imported.payload
    assert b"synthetic-secret" not in imported.payload
    path = tmp_path / "export.txt"
    path.write_bytes(imported.payload)
    jar = YoutubeDLCookieJar(path)
    jar.load()
    assert {c.name for c in jar.get_cookies_for_url("https://www.youtube.com")} == {
        "LOGIN_INFO",
        sid,
    }


def test_youtube_keeps_longest_lived_alternative_and_limits_by_login():
    end = int(time.time()) + 3600
    rows = [_youtube("LOGIN_INFO", end + 5), _youtube("SAPISID", end)]
    rows.append(_youtube("__Secure-3PAPISID", end + 10))
    assert parse_cookies("youtube", json.dumps(rows).encode()).expires_at == end + 5
    rows[0] = _youtube("LOGIN_INFO")
    assert parse_cookies("youtube", json.dumps(rows).encode()).expires_at == end + 10
    rows.append(_youtube("__Secure-1PAPISID"))
    assert parse_cookies("youtube", json.dumps(rows).encode()).expires_at is None


def test_json_cookie_replacements_keep_the_last_live_value():
    end = int(time.time()) + 600
    data = [
        IG | {"expires": -1},
        IG | {"value": "updated", "expires": end},
        IG | {"value": "stale", "expires": 1},
    ]
    imported = parse_cookies("instagram", json.dumps(data).encode())
    assert imported.count == 1
    assert imported.expires_at == end
    assert imported.payload.endswith(b"\tsessionid\tupdated\n")


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        ([_youtube("LOGIN_INFO")], "missing"),
        ([_youtube("SID"), _youtube("SAPISID")], "missing"),
        ([_youtube("LOGIN_INFO"), _youtube("SAPISID", domain="m.youtube.com")], "missing"),
        ([_youtube("LOGIN_INFO"), _youtube("SAPISID") | {"path": "/watch"}], "missing"),
        ([_youtube("LOGIN_INFO", 1), _youtube("__Secure-3PAPISID")], "expired"),
        ([_youtube("LOGIN_INFO"), _youtube("SAPISID", 1)], "expired"),
    ],
)
def test_invalid_youtube_session(rows, reason):
    _assert_invalid(json.dumps(rows).encode(), reason, "youtube")


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"domain": ".kkinstagram.com"}, "domain"),
        ({"domain": ".instagram.com.evil.test"}, "domain"),
        ({"domain": ".www.instagram.com"}, "missing"),
        ({"domain": "i.instagram.com"}, "missing"),
        ({"name": "csrftoken"}, "missing"),
        ({"value": ""}, "missing"),
        ({"expires": 1}, "expired"),
        ({"expirationDate": 0.7}, "expired"),
        ({"path": "/api/"}, "missing"),
        ({"name": "bad=name"}, "format"),
        ({"value": "synthetic-secret; another=value"}, "format"),
        ({"value": "\x00"}, "format"),
        ({"value": "\r\n.injected.com\t..."}, "format"),
        ({"path": "/\t"}, "format"),
        ({"value": 123}, "format"),
        ({"expirationDate": "soon"}, "format"),
        ({"expirationDate": 999999999999}, "format"),
        ({"httpOnly": "true"}, "format"),
    ],
)
def test_invalid_instagram_export(changes, reason):
    _assert_invalid(json.dumps([IG | changes]).encode(), reason)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"# Netscape HTTP Cookie File\n",
        b"\xffsynthetic-secret",
        b'{"value":"synthetic-secret",',
        b'{"cookies":123}',
        b"[{}]",
        b".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tsynthetic-secret\nmalformed",
        b".instagram.com\tFALSE\t/\tTRUE\t0\tsessionid\tsynthetic-secret",
        b".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tsynthetic-secret\textra",
    ],
)
def test_invalid_input_never_leaks_contents(data):
    _assert_invalid(data, "format")


def test_size_and_platform_limits():
    _assert_invalid(b" " * (MAX_COOKIE_BYTES + 1), "too_large")
    _assert_invalid(json.dumps([IG]).encode(), "domain", "../instagram")
