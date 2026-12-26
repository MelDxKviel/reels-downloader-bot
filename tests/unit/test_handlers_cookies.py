"""Exercise the admin cookie menu with a real aiogram FSM and offline Telegram calls."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import AnswerCallbackQuery, DeleteMessage
from aiogram.types import CallbackQuery, Chat, Document, Message, User

from src.bot.handlers import admin
from src.bot.handlers import admin_cookies as menu
from src.services import cookies
from src.services.cookie_import import MAX_COOKIE_BYTES
from src.services.i18n import Translator

t = Translator("en")
ADMIN = User(id=100, is_bot=False, first_name="Admin")
PRIVATE = Chat(id=ADMIN.id, type="private")
DOCUMENT = Document(file_id="file", file_unique_id="unique", file_name="cookies.txt")
EXPORT = b"# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tnew-secret\n"
OLD = EXPORT.replace(b"new-secret", b"old-secret")


def _message(bot, mid=1, user=ADMIN, chat=PRIVATE, **kwargs):
    return Message(message_id=mid, date=datetime.now(UTC), chat=chat, from_user=user, **kwargs).as_(
        bot
    )


@pytest.fixture
async def state():
    storage = MemoryStorage()
    yield FSMContext(storage, StorageKey(bot_id=1, chat_id=PRIVATE.id, user_id=ADMIN.id))
    await storage.close()


@pytest.fixture
def bot(tmp_path, monkeypatch):
    monkeypatch.setattr(cookies, "MANAGED_DIR", tmp_path / "managed")
    monkeypatch.setattr(cookies, "INSTA_COOKIES_FILE", None)
    monkeypatch.setattr(cookies, "YT_COOKIES_FILE", None)
    monkeypatch.setattr(admin, "is_admin", lambda uid: uid == ADMIN.id)
    monkeypatch.setattr(menu, "check_session", AsyncMock(return_value="active"))
    monkeypatch.setattr(menu, "_pending", {})
    bot = AsyncMock()
    bot.return_value = _message(bot, mid=2)
    bot.download.side_effect = lambda document, destination, **kwargs: destination.write(EXPORT)
    return bot


def _buttons(request):
    return {btn.callback_data for row in request.reply_markup.inline_keyboard for btn in row}


async def _tap(bot, state, data, user=ADMIN):
    callback = CallbackQuery(
        id="button", chat_instance="chat", data=data, from_user=user, message=bot.return_value
    ).as_(bot)
    await menu.cookie_action(callback, state, t)
    return bot.await_args.args[0]


async def _upload(bot, state):
    await menu.cmd_cookies(_message(bot, text="/cookies"), state, t)
    assert "cookies:upload:instagram" in _buttons(bot.await_args.args[0])
    await _tap(bot, state, "cookies:upload:instagram")
    assert await state.get_state() == menu.CookieStates.waiting_for_file.state
    bot.return_value = _message(bot, mid=5)
    await menu.cookie_document(_message(bot, mid=3, document=DOCUMENT), state, t)
    bot.download.assert_awaited_once()
    assert any(
        isinstance(req, DeleteMessage) and req.message_id == 3 for (req,), _ in bot.await_args_list
    )
    menu.check_session.assert_awaited_once_with("instagram", EXPORT)
    assert "new-secret" not in repr(bot.await_args_list)
    return bot.await_args.args[0]


@pytest.mark.parametrize(
    "uid, chat_id, chat_type",
    [(200, 200, "private"), (100, -100, "group"), (100, 200, "private")],
)
async def test_every_entry_point_requires_admin_in_own_private_chat(
    bot, state, uid, chat_id, chat_type
):
    user = User(id=uid, first_name="User", is_bot=False)
    chat = Chat(id=chat_id, type=chat_type)
    await menu.cmd_cookies(_message(bot, user=user, chat=chat, text="/cookies"), state, t)
    assert bot.await_args.args[0].text == t("admin.only" if uid != ADMIN.id else "cookies.private")
    assert not await state.get_data()

    bot.return_value = _message(bot, mid=2, chat=chat)
    await state.set_data({"cookie_panel": 2})
    ack = await _tap(bot, state, "cookies:upload:instagram", user)
    assert isinstance(ack, AnswerCallbackQuery) and ack.show_alert
    assert await state.get_state() is None

    await state.set_state(menu.CookieStates.waiting_for_file)
    await state.update_data(cookie_token="token", platform="instagram", until=float("inf"))
    await menu.cookie_document(_message(bot, user=user, chat=chat, document=DOCUMENT), state, t)
    bot.download.assert_not_awaited()
    menu.check_session.assert_not_awaited()
    assert not cookies.MANAGED_DIR.exists()


async def test_verified_upload_updates_panel_and_reset_requires_confirmation(
    bot, state, tmp_path, monkeypatch
):
    original = tmp_path / "instagram.txt"
    original.write_bytes(OLD)
    monkeypatch.setattr(cookies, "INSTA_COOKIES_FILE", str(original))
    panel = await _upload(bot, state)
    path = cookies.MANAGED_DIR / "instagram.txt"
    assert path.read_bytes() == EXPORT
    assert await state.get_state() is None
    assert t("cookies.managed") in panel.text
    assert {"cookies:check:instagram", "cookies:reset:instagram"} <= _buttons(panel)

    prompt = await _tap(bot, state, "cookies:reset:instagram")
    assert await state.get_state() == menu.CookieStates.confirming.state
    assert path.read_bytes() == EXPORT
    confirm = next(b for b in _buttons(prompt) if b.startswith("cookies:confirm:"))
    panel = await _tap(bot, state, confirm)
    assert not path.exists()
    assert original.read_bytes() == OLD
    assert t("cookies.server") in panel.text
    assert "cookies:check:instagram" in _buttons(panel)
    assert "cookies:reset:instagram" not in _buttons(panel)
    assert await state.get_state() is None


async def test_rejected_upload_preserves_previous_session_and_allows_retry(bot, state):
    cookies.MANAGED_DIR.mkdir()
    path = cookies.MANAGED_DIR / "instagram.txt"
    path.write_bytes(OLD)
    menu.check_session.return_value = "rejected"
    result = await _upload(bot, state)
    assert result.text == t("cookies.error.rejected", name=t("cookies.instagram"))
    assert path.read_bytes() == OLD
    assert await state.get_state() == menu.CookieStates.waiting_for_file.state


@pytest.mark.parametrize("decision", ["confirm", "cancel", "expire"])
async def test_inconclusive_upload_needs_timely_confirmation(bot, state, decision):
    menu.check_session.return_value = "unknown"
    prompt = await _upload(bot, state)
    data = await state.get_data()
    assert await state.get_state() == menu.CookieStates.confirming.state
    assert "new-secret" not in repr(data)
    assert not cookies.MANAGED_DIR.exists()
    action = "cancel" if decision == "cancel" else "confirm"
    button = next(b for b in _buttons(prompt) if b.startswith(f"cookies:{action}:"))
    if decision == "expire":
        await state.update_data(until=0)
    await _tap(bot, state, button)
    assert await state.get_state() is None
    assert not menu._pending
    path = cookies.MANAGED_DIR / "instagram.txt"
    if decision == "confirm":
        assert path.read_bytes() == EXPORT
    else:
        assert not path.exists()


@pytest.mark.parametrize("result", ["active", "unknown", "rejected"])
async def test_check_button_reports_result_without_overwriting_server_file(
    bot, state, tmp_path, monkeypatch, result
):
    path = tmp_path / "youtube.txt"
    payload = (
        b"# Netscape HTTP Cookie File\n"
        b".youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\tfake-login\n"
        b".youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\tfake-id\n"
    )
    path.write_bytes(payload)
    monkeypatch.setattr(cookies, "YT_COOKIES_FILE", str(path))
    menu.check_session.return_value = result
    await menu.cmd_cookies(_message(bot, text="/cookies"), state, t)
    buttons = _buttons(bot.await_args.args[0])
    assert "cookies:check:youtube" in buttons
    assert "cookies:reset:youtube" not in buttons
    reply = await _tap(bot, state, "cookies:check:youtube")
    menu.check_session.assert_awaited_once_with("youtube", payload)
    assert reply.text == t(f"cookies.check.{result}", name=t("cookies.youtube"))
    assert path.read_bytes() == payload
    assert not cookies.MANAGED_DIR.exists()


async def _start_upload(bot, state):
    await menu.cmd_cookies(_message(bot, text="/cookies"), state, t)
    return await _tap(bot, state, "cookies:upload:instagram")


@pytest.mark.parametrize("failure", ["format", "domain", "reported", "streamed", "download"])
async def test_bad_upload_deleted_without_disclosing_secrets(bot, state, caplog, failure):
    await _start_upload(bot, state)
    document = DOCUMENT
    expected = failure
    if failure == "reported":
        document = DOCUMENT.model_copy(update={"file_size": MAX_COOKIE_BYTES + 1})
        expected = "too_large"
    elif failure == "download":
        bot.download.side_effect = TimeoutError("sensitive-data")
    else:
        payload = {
            "format": b"not-a-cookie-sensitive-data",
            "domain": EXPORT.replace(b"instagram.com", b"example.org").rstrip(),
            "streamed": b"x" * MAX_COOKIE_BYTES,
        }[failure]
        if failure == "streamed":
            expected = "too_large"

        async def send_chunks(doc, destination, **kwargs):
            destination.write(payload)
            destination.write(b"sensitive-data")

        bot.download.side_effect = send_chunks
    await menu.cookie_document(_message(bot, mid=8, document=document), state, t)
    if failure == "reported":
        bot.download.assert_not_awaited()
    assert any(
        isinstance(req, DeleteMessage) and req.message_id == 8 for (req,), _ in bot.await_args_list
    )
    assert bot.await_args.args[0].text == t(
        f"cookies.error.{expected}", name="Instagram", limit=MAX_COOKIE_BYTES // 1024
    )
    assert (
        "sensitive-data"
        not in repr(bot.await_args_list) + repr(await state.get_data()) + caplog.text
    )
    assert await state.get_state() == menu.CookieStates.waiting_for_file.state
    menu.check_session.assert_not_awaited()
    assert not cookies.MANAGED_DIR.exists()


async def test_pasted_credentials_are_not_used_and_deletion_failure_is_reported(bot, state):
    await _start_upload(bot, state)

    def deny_delete(request):
        if isinstance(request, DeleteMessage):
            raise RuntimeError("sensitive-data")
        return bot.return_value

    bot.side_effect = deny_delete
    await menu.cookie_document(_message(bot, text="sessionid=sensitive-data"), state, t)
    assert [req.text for (req,), _ in bot.await_args_list[-2:]] == [
        t("cookies.delete_warning"),
        t("cookies.file_only"),
    ]
    assert "sensitive-data" not in repr(bot.await_args_list)
    bot.download.assert_not_awaited()
    menu.check_session.assert_not_awaited()


async def test_expired_upload_does_not_download(bot, state):
    await _start_upload(bot, state)
    await state.update_data(until=0)
    await menu.cookie_document(_message(bot, document=DOCUMENT), state, t)
    assert bot.await_args.args[0].text == t("cookies.stale")
    assert not await state.get_data()
    bot.download.assert_not_awaited()


async def test_expired_prompt_passes_normal_links_to_next_handler(bot, state):
    await _start_upload(bot, state)
    await state.update_data(until=0)
    with pytest.raises(SkipHandler):
        await menu.cookie_document(_message(bot, text="https://youtu.be/example"), state, t)
    assert not await state.get_data()
    assert await state.get_state() is None


async def test_paste_in_command_is_removed_instead_of_authenticating(bot, state):
    await menu.cmd_cookies(_message(bot, text="/cookies LOGIN_INFO=demo"), state, t)
    assert isinstance(bot.await_args_list[0].args[0], DeleteMessage)
    assert "demo" not in repr(bot.await_args_list)
    menu.check_session.assert_not_awaited()
    assert await state.get_state() is None


@pytest.mark.parametrize("phase", ["download", "check"])
async def test_cancel_during_io_prevents_use_or_replacement(bot, state, phase):
    prompt = await _start_upload(bot, state)
    cancel = next(b for b in _buttons(prompt) if b.startswith("cookies:cancel:"))

    async def cancel_download(doc, destination, **kwargs):
        destination.write(EXPORT)
        await _tap(bot, state, cancel)

    async def cancel_check(*args):
        await _tap(bot, state, cancel)
        return "active"

    if phase == "download":
        bot.download.side_effect = cancel_download
    else:
        menu.check_session.side_effect = cancel_check
    await menu.cookie_document(_message(bot, mid=8, document=DOCUMENT), state, t)
    if phase == "download":
        menu.check_session.assert_not_awaited()
    assert await state.get_state() is None
    assert not menu._pending
    assert not cookies.MANAGED_DIR.exists()


async def test_forged_and_stale_buttons_cannot_replace_or_cancel_another_operation(bot, state):
    prompt = await _start_upload(bot, state)
    original = await state.get_data()
    token = original["cookie_token"]
    for action in ["upload:youtube", "cancel:wrong", f"confirm:{token}", "reset:../"]:
        ack = await _tap(bot, state, f"cookies:{action}")
        assert ack.text == t("cookies.stale")
        assert await state.get_data() == original
    bot.return_value = _message(bot, mid=9)
    cancel = next(b for b in _buttons(prompt) if b.startswith("cookies:cancel:"))
    assert (await _tap(bot, state, cancel)).text == t("cookies.stale")
    assert await state.get_data() == original
    assert not cookies.MANAGED_DIR.exists()
