"""Extract a selected video fragment from a link, upload or replied message."""

import html
import logging
import uuid
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from src.bot.telegram_retry import (
    TELEGRAM_UPLOAD_TIMEOUT,
    retry_transient_telegram,
    telegram_duration,
)
from src.bot.video_preview import video_preview_inputs
from src.config import DOWNLOAD_DIR, MAX_FILE_SIZE
from src.services.database import DatabaseService
from src.services.downloader import DownloadResult, downloader
from src.services.i18n import Translator, translate_download_error
from src.services.url_utils import extract_url
from src.services.video_trim import MAX_TRIM_DURATION, parse_trim_range, trim_video

logger = logging.getLogger(__name__)
router = Router()


class TrimStates(StatesGroup):
    waiting_for_input = State()


def _message_source(message: Message | None) -> dict | None:
    if message is None:
        return None
    media = message.video or message.document
    if media:
        if not message.video and not (media.mime_type or "").startswith("video/"):
            raise ValueError("trim.invalid_media")
        if media.file_size and media.file_size > MAX_FILE_SIZE:
            raise ValueError("trim.too_large")
        return {"file_id": media.file_id, "file_size": media.file_size}
    url = extract_url(message.text or message.caption)
    return {"url": url} if url else None


async def _prompt(message: Message, state: FSMContext, t: Translator, data: dict, error=None):
    text = t("trim.prompt", limit=MAX_TRIM_DURATION)
    if error:
        text = t(error) + "\n\n" + text
    elif data.get("start") is not None:
        text = t("trim.source_prompt", start=data["start"], end=data["end"]) + "\n\n" + text
    elif data.get("source"):
        text = t("trim.range_prompt") + "\n\n" + text
    prompt = await message.answer(
        text,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=t("common.cancel_button"),
                        callback_data=f"cancel_trim:{message.from_user.id}",
                    )
                ]
            ]
        ),
    )
    await state.set_state(TrimStates.waiting_for_input)
    await state.set_data({**data, "prompt_message_id": prompt.message_id})


async def _record(db, message, platform, url, success):
    try:
        await db.record_download(
            user_id=message.from_user.id, platform=platform, url=url, success=success
        )
    except Exception:
        logger.exception("Could not record trim outcome for user %s", message.from_user.id)


async def _edit_status(status: Message, text: str) -> None:
    try:
        await retry_transient_telegram(lambda: status.edit_text(text), "editMessageText(trim)")
    except Exception:
        logger.debug("Could not update trim progress message", exc_info=True)


async def _process_source(
    message: Message, db: DatabaseService, t: Translator, *, source: dict, start: int, end: int
) -> None:
    url = source.get("url") or f"upload:{message.from_user.id}"
    platform = downloader.get_platform_name(url) if source.get("url") else "Upload"
    status = await message.answer(t("common.processing"))
    original: DownloadResult | None = None
    output: DownloadResult | None = None
    upload = Path(DOWNLOAD_DIR) / f"trim_upload_{uuid.uuid4().hex}.mp4"
    try:
        if source.get("url"):
            original = await downloader.download(
                source["url"], allow_carousel=False, user_id=message.from_user.id
            )
            if not original.success or not original.file_path:
                await _edit_status(
                    status,
                    t("download.failed", reason=html.escape(translate_download_error(t, original))),
                )
                await _record(db, message, platform, url, False)
                return
            if original.is_photo:
                await _edit_status(status, t("trim.invalid_media"))
                await _record(db, message, platform, url, False)
                return

        async def convert():
            if original is None:
                file = await message.bot.get_file(source["file_id"])
                await message.bot.download_file(file.file_path, destination=str(upload))
            path = original.file_path if original else str(upload)
            if Path(path).stat().st_size > MAX_FILE_SIZE:
                return DownloadResult(success=False, error_code="trim.too_large")
            return await trim_video(path, start, end, output_dir=str(DOWNLOAD_DIR))

        await _edit_status(status, t("trim.convert_status", start=start, end=end))
        output = await downloader.run_conversion(message.from_user.id, convert)
        if output is None or not output.success:
            await _edit_status(
                status, t((output.error_code if output else None) or "trim.convert_error")
            )
            await _record(db, message, platform, url, False)
            return
        await retry_transient_telegram(
            lambda: message.answer_video(
                video=FSInputFile(output.file_path),
                **video_preview_inputs(output),
                duration=telegram_duration(output.duration),
                width=output.width,
                height=output.height,
                supports_streaming=True,
                request_timeout=TELEGRAM_UPLOAD_TIMEOUT,
                caption=t("trim.caption", start=start, end=end),
            ),
            "sendVideo(trim)",
        )
    except Exception:
        logger.exception("Trim failed for user %s", message.from_user.id)
        await _edit_status(status, t("trim.convert_error"))
        await _record(db, message, platform, url, False)
        return
    finally:
        if output is not None:
            downloader.discard_result_files(output)
        if original is not None and not original.from_cache:
            downloader.discard_result_files(original)
        upload.unlink(missing_ok=True)
    await _record(db, message, platform, url, True)
    try:
        await status.delete()
    except Exception:
        logger.debug("Could not delete trim progress message", exc_info=True)


async def _accept_input(
    message: Message,
    state: FSMContext,
    db: DatabaseService,
    t: Translator,
    *,
    text: str,
    data: dict,
    source_message: Message | None,
) -> None:
    source = data.get("source")
    error = None
    try:
        explicit_url = extract_url(text)
        # An attachment being sent now takes priority over a URL in its caption.
        if source_message and (source_message.video or source_message.document):
            source = _message_source(source_message)
        elif explicit_url:
            source = {"url": explicit_url}
        elif source_message:
            source = _message_source(source_message) or source
    except ValueError as exc:
        error = str(exc)

    parts = text.split(maxsplit=2)
    start, end = data.get("start"), data.get("end")
    # A bare URL or upload reuses the range entered with /trim START END.
    if parts and not (len(parts) == 1 and extract_url(parts[0])):
        try:
            if len(parts) < 2:
                raise ValueError("Missing endpoint")
            start, end = parse_trim_range(parts[0], parts[1])
        except ValueError:
            start, end = None, None
            error = "trim.invalid_range"

    if error or start is None or source is None:
        await _prompt(message, state, t, {"source": source, "start": start, "end": end}, error)
        return
    await state.clear()
    prompt_id = data.get("prompt_message_id")
    if prompt_id:
        try:
            await message.bot.delete_message(message.chat.id, prompt_id)
        except Exception:
            logger.debug("Could not delete trim prompt", exc_info=True)
    await _process_source(message, db, t, source=source, start=start, end=end)


@router.message(Command("trim"))
async def cmd_trim(message: Message, state: FSMContext, db: DatabaseService, t: Translator) -> None:
    parts = (message.text or "").split(maxsplit=1)
    text = parts[1] if len(parts) > 1 else ""
    # An explicit URL overrides a replied attachment, as in the other conversions.
    source_message = None if extract_url(text) else message.reply_to_message
    await _accept_input(message, state, db, t, text=text, data={}, source_message=source_message)


@router.callback_query(F.data.startswith("cancel_trim:"))
async def cancel_trim(callback: CallbackQuery, state: FSMContext, t: Translator) -> None:
    try:
        owner = int(callback.data.split(":", 1)[1])
    except IndexError, ValueError:
        await callback.answer()
        return
    if callback.from_user.id != owner:
        await callback.answer(t("common.not_your_operation"), show_alert=True)
        return
    data = await state.get_data()
    if callback.message is None or data.get("prompt_message_id") != callback.message.message_id:
        await callback.answer(t("common.stale_prompt"))
        return
    await state.clear()
    await callback.message.edit_text(t("trim.cancelled"))
    await callback.answer()


@router.message(TrimStates.waiting_for_input, F.text, ~F.text.startswith("/"))
@router.message(TrimStates.waiting_for_input, F.video | F.document)
async def trim_got_input(
    message: Message, state: FSMContext, db: DatabaseService, t: Translator
) -> None:
    await _accept_input(
        message,
        state,
        db,
        t,
        text=message.text or message.caption or "",
        data=await state.get_data(),
        source_message=message,
    )
