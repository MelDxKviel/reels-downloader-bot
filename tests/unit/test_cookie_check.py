import asyncio
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from src.services import cookie_check
from src.services.cookie_check import check_session
from src.services.cookie_import import parse_cookies

INSTAGRAM = (
    b"# Netscape HTTP Cookie File\n"
    b"#HttpOnly_.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tfake-session\n"
    b"www.instagram.com\tFALSE\t/\tTRUE\t0\tother\twww-only\n"
    b".instagram.com\tTRUE\t/elsewhere\tTRUE\t0\tother\tother-path\n"
)
YOUTUBE = (
    b"# Netscape HTTP Cookie File\n"
    b".youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\tfake-login\n"
    b"www.youtube.com\tFALSE\t/\tTRUE\t0\tSAPISID\tfake-id\n"
)


@pytest.fixture
def http(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(aiohttp, "ClientSession", client)
    get = MagicMock()
    client.return_value.__aenter__.return_value.get = get
    response = get.return_value.__aenter__.return_value
    response.status = 200
    response.content.read = AsyncMock()
    return client, get, response


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (200, b'{"status":"ok","user":{"pk":42}}', "active"),
        (200, b'{"status":"ok","user":{}}', "unknown"),
        (200, b'{"status":"ok","user":{"pk":{}}}', "unknown"),
        (200, b'{"status":"ok","message":"login_required"}', "unknown"),
        (200, b'{"status":"fail","message":"login_required"}', "rejected"),
        (403, b'{"error_type":"login_required"}', "rejected"),
        (401, b'{"message":"challenge_required"}', "unknown"),
        (429, b'{"message":"login_required"}', "unknown"),
        (302, b'{"status":"ok","user":{"pk":42}}', "unknown"),
        (200, b"<html>login_required</html>", "unknown"),
        (200, b"[]", "unknown"),
    ],
)
async def test_instagram_requires_explicit_evidence(http, status, body, expected):
    client, get, response = http
    response.status = status
    response.content.read.side_effect = [body[:8], body[8:], b""]
    assert (
        await check_session("instagram", parse_cookies("instagram", INSTAGRAM).payload) == expected
    )

    assert 0 < client.call_args.kwargs["timeout"].total <= 10
    get.assert_called_once()
    assert get.call_args.args == ("https://i.instagram.com/api/v1/accounts/current_user/",)
    assert get.call_args.kwargs["allow_redirects"] is False
    headers = get.call_args.kwargs["headers"]
    assert headers["Cookie"] == "sessionid=fake-session"
    assert headers["X-IG-App-ID"]


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (200, b'<script>ytcfg.set( {"LOGGED_IN": true} );</script>', "active"),
        (200, b'ytcfg.set({"LOGGED_IN":false});', "rejected"),
        (200, b'ytcfg.set({"LOGGED_IN":"false"});', "unknown"),
        (200, b'ytcfg.set({"other":{"LOGGED_IN":true}});', "unknown"),
        (200, b'ytcfg.set({"LOGGED_IN":true});ytcfg.set({"LOGGED_IN":false});', "unknown"),
        (200, b'{"LOGGED_IN":true}', "unknown"),
        (503, b'ytcfg.set({"LOGGED_IN":false});', "unknown"),
    ],
)
async def test_youtube_reads_only_web_config(http, status, body, expected):
    _, get, response = http
    response.status = status
    response.content.read.side_effect = [body, b""]
    assert await check_session("youtube", parse_cookies("youtube", YOUTUBE).payload) == expected

    get.assert_called_once()
    assert get.call_args.args == ("https://www.youtube.com/",)
    assert get.call_args.kwargs["allow_redirects"] is False
    assert get.call_args.kwargs["headers"]["Cookie"] == "LOGIN_INFO=fake-login; SAPISID=fake-id"


async def test_response_read_has_hard_limit(http):
    _, _, response = http
    limit = cookie_check._MAX_BYTES
    response.content.read.side_effect = [
        b"x" * (limit - 3),
        b"abc",
        b'ytcfg.set({"LOGGED_IN":true});',
    ]
    assert await check_session("youtube", YOUTUBE) == "unknown"
    assert [call.args[0] for call in response.content.read.await_args_list] == [limit, 3]


@pytest.mark.parametrize("error", [TimeoutError, aiohttp.ClientConnectionError])
async def test_http_errors_do_not_expose_cookie_data(http, error, caplog, capsys):
    _, get, _ = http
    get.return_value.__aenter__.side_effect = error("fake-session")
    assert await check_session("instagram", INSTAGRAM) == "unknown"
    captured = capsys.readouterr()
    assert "fake-session" not in captured.err + captured.out + caplog.text


async def test_cancellation_propagates(http):
    _, _, response = http
    response.content.read.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await check_session("youtube", YOUTUBE)


async def test_never_sends_unrelated_or_missing_cookies(http):
    client, _, _ = http
    assert await check_session("https://example.com", INSTAGRAM) == "unknown"
    assert await check_session("youtube", INSTAGRAM) == "unknown"
    assert await check_session("instagram", b"") == "unknown"
    client.assert_not_called()
