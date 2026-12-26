"""Private admin flow for refreshing the bot's shared platform sessions."""

import asyncio
import io
import secrets
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta

from aiogram import F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from src.bot.handlers import admin
from src.services.cookie_check import check_session
from src.services.cookie_import import (
    MAX_COOKIE_BYTES,
    CookieImport,
    CookieImportError,
    parse_cookies,
)
from src.services.cookies import PLATFORMS, CookieStatus, cookie_status, update_cookies
from src.services.i18n import Translator

router = Router()
_UPLOAD_SECONDS = 300
_CONFIRM_SECONDS = 120
# Only ambiguous online checks need a short-lived second step. Keep the filtered
# jar out of FSM storage, callback data and the database, even if the user leaves.
_pending: dict[str, CookieImport] = {}


class CookieStates(StatesGroup):
    waiting_for_file = State()
    confirming = State()


class _BoundedBuffer(io.BytesIO):
    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > MAX_COOKIE_BYTES:
            raise CookieImportError("too_large")
        return super().write(data)


def _private(message: Message, user_id: int) -> bool:
    return message.chat.type == "private" and message.chat.id == user_id


def _looks_like_pasted_export(text: str | None) -> bool:
    return bool(
        text and any(marker in text for marker in ("\t", "sessionid", "SAPISID", "LOGIN_INFO"))
    )


def _button(text: str, action: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=f"cookies:{action}")


def _prompt_buttons(t: Translator, token: str, confirm: str | None = None) -> InlineKeyboardMarkup:
    row = [_button(t("common.cancel_button"), f"cancel:{token}")]
    if confirm:
        row.insert(0, _button(t(f"cookies.confirm.{confirm}"), f"confirm:{token}"))
    return InlineKeyboardMarkup(inline_keyboard=[row])


def _describe(status: CookieStatus, t: Translator) -> str:
    if status.error == "storage":
        return t("cookies.error.storage")
    if status.jar is None and not status.error:
        return t("cookies.none")
    source = t("cookies.managed" if status.revision else "cookies.server")
    if status.jar is None:
        detail = t("cookies.expired" if status.error == "expired" else "cookies.invalid")
    elif status.jar.expires_at:
        date = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=status.jar.expires_at)
        detail = t("cookies.until", date=date.strftime("%Y-%m-%d %H:%M"))
    else:
        detail = t("cookies.session")
    return f"{source} · {detail}"


def _panel(t: Translator) -> tuple[str, InlineKeyboardMarkup]:
    lines = [t("cookies.title"), ""]
    rows = []
    for platform in PLATFORMS:
        status = cookie_status(platform)
        name = t(f"cookies.{platform}")
        lines.append(f"<b>{name}</b> · {_describe(status, t)}")
        row = [_button(t("cookies.upload", name=name), f"upload:{platform}")]
        if status.jar:
            row.append(_button(t("cookies.check"), f"check:{platform}"))
        if status.revision:
            row.append(_button(t("cookies.reset"), f"reset:{platform}"))
        rows.append(row)
    lines.extend(["", t("cookies.hint")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_panel(
    message: Message, state: FSMContext, t: Translator, *, edit: bool = False, notice: str = ""
) -> None:
    text, markup = await asyncio.to_thread(_panel, t)
    if notice:
        text = f"{notice}\n\n{text}"
    if edit:
        await message.edit_text(text, reply_markup=markup)
        panel_id = message.message_id
    else:
        panel = await message.answer(text, reply_markup=markup)
        panel_id = panel.message_id
    # A new command may have arrived while Telegram was sending the panel.
    if await state.get_state() is None and not await state.get_data():
        await state.set_data({"cookie_panel": panel_id})


@router.message(F.text, Command("cookies"))
async def cmd_cookies(message: Message, state: FSMContext, t: Translator) -> None:
    if not admin.is_admin(message.from_user.id):
        await message.answer(t("admin.only"))
        return
    if not _private(message, message.from_user.id):
        await message.answer(t("cookies.private"))
        return
    if _looks_like_pasted_export(message.text):
        await _remove_upload(message, t)
        await message.answer(t("cookies.file_only"))
    _pending.pop((await state.get_data()).get("cookie_token"), None)
    await state.clear()
    await _show_panel(message, state, t)


async def _commit(
    message: Message,
    state: FSMContext,
    t: Translator,
    data: dict,
    jar: CookieImport | None,
    notice: str,
) -> None:
    platform = data["platform"]
    await state.clear()
    try:
        # A session can expire during the network check or manual confirmation.
        if jar is not None:
            jar = parse_cookies(platform, jar.payload)
        saved = await asyncio.to_thread(update_cookies, platform, jar, data["revision"])
        if not saved:
            notice = t("cookies.conflict")
    except CookieImportError as exc:
        notice = t(
            f"cookies.error.{exc.reason}",
            name=t(f"cookies.{platform}"),
            limit=MAX_COOKIE_BYTES // 1024,
        )
    except OSError:
        notice = t("cookies.error.storage")
    await _show_panel(message, state, t, edit=True, notice=notice)


async def _still_current(state: FSMContext, previous: str | None, data: dict) -> bool:
    """Re-check the exact prompt after Telegram or the site has responded."""
    return await state.get_state() == previous and await state.get_data() == data


@router.callback_query(F.data.startswith("cookies:"))
async def cookie_action(callback: CallbackQuery, state: FSMContext, t: Translator) -> None:
    uid = callback.from_user.id
    if not admin.is_admin(uid):
        await callback.answer(t("common.access_denied_callback"), show_alert=True)
        return
    message = callback.message
    if not isinstance(message, Message) or not _private(message, uid):
        await callback.answer(t("cookies.private"), show_alert=True)
        return

    action, _, value = callback.data.removeprefix("cookies:").partition(":")
    data = await state.get_data()
    current = await state.get_state()
    if data.get("cookie_panel") != message.message_id:
        await callback.answer(t("cookies.stale"))
        return

    if action in {"cancel", "confirm"}:
        if (
            value != data.get("cookie_token")
            or current not in {CookieStates.waiting_for_file.state, CookieStates.confirming.state}
            or (action == "confirm" and current != CookieStates.confirming.state)
        ):
            await callback.answer(t("cookies.stale"))
            return
        if action == "cancel" or time.monotonic() >= data["until"]:
            _pending.pop(value, None)
            await state.clear()
            await callback.answer(t("cookies.stale") if action != "cancel" else None)
            await _show_panel(message, state, t, edit=True)
            return
        await callback.answer()
        if not await _still_current(state, current, data):
            return
        jar = _pending.pop(value, None)
        if data["action"] == "save" and jar is None:
            await state.clear()
            await _show_panel(message, state, t, edit=True, notice=t("cookies.stale"))
            return
        name = t(f"cookies.{data['platform']}")
        notice = t("cookies.saved_unverified" if jar else "cookies.reset_done", name=name)
        await _commit(message, state, t, data, jar, notice)
        return

    if current is not None or value not in PLATFORMS or action not in {"check", "upload", "reset"}:
        await callback.answer(t("cookies.stale"))
        return
    platform = value
    name = t(f"cookies.{platform}")
    status = await asyncio.to_thread(cookie_status, platform)
    if action == "check":
        if status.jar is None:
            await callback.answer(t("cookies.stale"))
            return
        await callback.answer(t("cookies.checking", name=name))
        result = await check_session(platform, status.jar.payload)
        await message.answer(t(f"cookies.check.{result}", name=name))
        return
    if action == "reset" and not status.revision:
        await callback.answer(t("cookies.stale"))
        return

    await callback.answer()
    if not await _still_current(state, current, data):
        return
    token = secrets.token_hex(8)
    resetting = action == "reset"
    prompt = (
        t("cookies.reset_prompt", name=name)
        if resetting
        else t(
            "cookies.prompt",
            name=name,
            site=t(f"cookies.site.{platform}"),
            limit=MAX_COOKIE_BYTES // 1024,
        )
    )
    if platform == "youtube" and not resetting:
        prompt += "\n\n" + t("cookies.youtube_tip")
    await message.edit_text(
        prompt,
        reply_markup=_prompt_buttons(t, token, "reset" if resetting else None),
        disable_web_page_preview=True,
    )
    if not await _still_current(state, current, data):
        return
    await state.update_data(
        platform=platform,
        action=action,
        revision=status.revision,
        cookie_token=token,
        until=time.monotonic() + (_CONFIRM_SECONDS if resetting else _UPLOAD_SECONDS),
    )
    await state.set_state(CookieStates.confirming if resetting else CookieStates.waiting_for_file)


async def _remove_upload(message: Message, t: Translator) -> None:
    try:
        await message.delete()
    except Exception:
        await message.answer(t("cookies.delete_warning"))


async def _read_document(message: Message, t: Translator, platform: str) -> CookieImport:
    document = message.document
    try:
        if (document.file_size or 0) > MAX_COOKIE_BYTES:
            raise CookieImportError("too_large")
        with _BoundedBuffer() as buffer:
            async with asyncio.timeout(20):
                await message.bot.download(document, destination=buffer, timeout=15)
            return parse_cookies(platform, buffer.getvalue())
    finally:
        await _remove_upload(message, t)


@router.message(
    CookieStates.waiting_for_file,
    (F.document & ~F.caption.startswith("/")) | (F.text & ~F.text.startswith("/")),
)
async def cookie_document(message: Message, state: FSMContext, t: Translator) -> None:
    if not admin.is_admin(message.from_user.id) or not _private(message, message.from_user.id):
        return
    data = await state.get_data()
    if (
        not data.get("cookie_token")
        or await state.get_state() != CookieStates.waiting_for_file.state
    ):
        return
    document = message.document
    is_export = document and (document.file_name or "").lower().endswith((".txt", ".json"))
    pasted = _looks_like_pasted_export(message.text)
    if time.monotonic() >= data["until"]:
        await state.clear()
        if not is_export and not pasted:
            # A forgotten prompt must not swallow a normal link hours later.
            raise SkipHandler
        await _remove_upload(message, t)
        await message.answer(t("cookies.stale"))
        return
    if not is_export:
        if pasted:
            await _remove_upload(message, t)
        await message.answer(t("cookies.file_only"))
        return

    platform = data["platform"]
    name = t(f"cookies.{platform}")
    try:
        jar = await _read_document(message, t, platform)
    except CookieImportError as exc:
        await message.answer(
            t(f"cookies.error.{exc.reason}", name=name, limit=MAX_COOKIE_BYTES // 1024)
        )
        return
    except Exception:
        # Telegram and decoder errors may include a URL, token or document fragment.
        await message.answer(t("cookies.error.download"))
        return

    waiting = CookieStates.waiting_for_file.state
    if not await _still_current(state, waiting, data):
        return
    progress = await message.answer(t("cookies.checking", name=name))
    result = await check_session(platform, jar.payload)
    if not await _still_current(state, waiting, data):
        with suppress(Exception):
            await progress.delete()
        return
    if time.monotonic() >= data["until"]:
        await state.clear()
        await progress.edit_text(t("cookies.stale"))
    elif result == "rejected":
        await progress.edit_text(t("cookies.error.rejected", name=name))
    elif result == "active":
        await _commit(progress, state, t, data, jar, t("cookies.saved", name=name))
    else:
        token = secrets.token_hex(8)
        await progress.edit_text(
            t("cookies.unverified", name=name), reply_markup=_prompt_buttons(t, token, "save")
        )
        if not await _still_current(state, waiting, data):
            return
        _pending[token] = jar
        asyncio.get_running_loop().call_later(_CONFIRM_SECONDS, _pending.pop, token, None)
        await state.update_data(
            cookie_panel=progress.message_id,
            cookie_token=token,
            action="save",
            until=time.monotonic() + _CONFIRM_SECONDS,
        )
        await state.set_state(CookieStates.confirming)
