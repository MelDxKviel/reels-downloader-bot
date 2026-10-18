"""Trim delivery, input ownership and cleanup using real FSM, queue and SQLite."""

import asyncio
from importlib import import_module
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram.exceptions import TelegramServerError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import SendVideo

from src.bot.middlewares.access import UserAccessMiddleware
from src.services.download_jobs import DownloadJobs
from src.services.downloader import DownloadResult, VideoDownloader
from src.services.i18n import Translator

from ._helpers import make_callback, make_db, make_message, make_status_message


@pytest.fixture
async def state():
    storage = MemoryStorage()
    yield FSMContext(storage, StorageKey(bot_id=1, chat_id=-100, user_id=100))
    await storage.close()


@pytest.fixture
def trim(tmp_path, monkeypatch):
    module = import_module("src.bot.handlers.trim")
    monkeypatch.setattr(module, "DOWNLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(module, "downloader", VideoDownloader(str(tmp_path)))
    return module


def video_message(kind="video", *, mime="video/mp4", size=1000):
    source = make_message(user_id=999)
    setattr(source, kind, MagicMock(file_id="source-file", file_size=size, mime_type=mime))
    return source


@pytest.mark.parametrize("lang", ["ru", "en"])
@pytest.mark.parametrize("kind", ["video", "document", "link"])
async def test_trim_reply_uses_caller_queue_statistics_and_cleans_every_file(
    trim, tmp_path, state, db_service, monkeypatch, lang, kind
):
    queue = DownloadJobs(workers=1, queued=0, per_user=1)
    monkeypatch.setattr(import_module("src.services.downloader"), "jobs", queue)
    await db_service.set_user_download_quality(100, "1080")
    message = make_message("/trim 0:10 0:25", user_id=100, chat_id=-100)
    message.reply_to_message = video_message(kind) if kind != "link" else make_message()
    message.reply_to_message.caption = "https://youtu.be/caption"
    message.answer.return_value = make_status_message()
    sources = []

    async def worker(service, url, allow_carousel, *, quality):
        assert url == "https://youtu.be/caption"
        assert allow_carousel is False and quality == "standard"
        path = tmp_path / "url-source.mp4"
        path.write_bytes(b"video")
        sources.append(path)
        return DownloadResult(success=True, file_path=str(path))

    trim.downloader._worker_runner = worker

    async def telegram_download(path, destination):
        Path(destination).write_bytes(b"telegram video")
        sources.append(Path(destination))

    message.bot.get_file.return_value = MagicMock(file_path="telegram/video")
    message.bot.download_file.side_effect = telegram_download

    async def encode(path, start, end, *, output_dir):
        assert Path(path).exists() and (start, end) == (10, 25)
        assert queue.pending == 1 and queue._users[100] == 1
        output = tmp_path / "clip.mp4"
        thumbnail = tmp_path / "clip.thumbnail.jpg"
        cover = tmp_path / "clip.cover.jpg"
        for file in (output, thumbnail, cover):
            file.write_bytes(b"owned output")
        return DownloadResult(
            success=True,
            file_path=str(output),
            width=120,
            height=160,
            duration=15,
            thumbnail_path=str(thumbnail),
            cover_path=str(cover),
        )

    async def deliver(**kwargs):
        assert Path(kwargs["video"].path).is_file()
        assert Path(kwargs["thumbnail"].path).is_file()
        assert Path(kwargs["cover"].path).is_file()
        assert (kwargs["width"], kwargs["height"], kwargs["duration"]) == (120, 160, 15)
        assert kwargs["supports_streaming"] is True

    message.answer_video.side_effect = deliver
    with patch.object(trim, "trim_video", side_effect=encode):
        await trim.cmd_trim(message, state, db_service, Translator(lang))
    message.answer_video.assert_awaited_once()
    assert sources and not list(tmp_path.iterdir())
    assert not trim.downloader.cache
    assert queue.pending == 0 and not queue._users
    assert await state.get_state() is None
    assert (await db_service.get_user_stats(100))["successful_downloads"] == 1
    assert (await db_service.get_user_stats(999))["total_downloads"] == 0
    if kind != "link":
        message.bot.get_file.assert_awaited_once_with("source-file")


async def test_explicit_link_overrides_replied_video(trim, state):
    message = make_message("/trim 10 20 https://youtu.be/explicit")
    message.reply_to_message = video_message()
    with patch.object(trim, "_process_source", AsyncMock()) as process:
        await trim.cmd_trim(message, state, make_db(), Translator("en"))
    assert process.await_args.kwargs["source"] == {"url": "https://youtu.be/explicit"}
    message.bot.get_file.assert_not_awaited()


async def test_prompt_can_accept_range_then_uploaded_video(trim, state):
    message = make_message("/trim 10 25")
    message.answer.return_value = make_status_message()
    await trim.cmd_trim(message, state, make_db(), Translator("en"))
    assert await state.get_state() == trim.TrimStates.waiting_for_input.state
    data = await state.get_data()
    assert (data["start"], data["end"]) == (10, 25)
    upload = video_message()
    with patch.object(trim, "_process_source", AsyncMock()) as process:
        await trim.trim_got_input(upload, state, make_db(), Translator("en"))
    assert process.await_args.kwargs["start"] == 10
    assert process.await_args.kwargs["end"] == 25
    assert process.await_args.kwargs["source"]["file_id"] == "source-file"
    assert await state.get_state() is None


async def test_bare_command_remembers_reply_until_range_arrives(trim, state):
    message = make_message("/trim")
    message.reply_to_message = video_message()
    message.answer.return_value = make_status_message()
    await trim.cmd_trim(message, state, make_db(), Translator("ru"))
    with patch.object(trim, "_process_source", AsyncMock()) as process:
        await trim.trim_got_input(make_message("0:10 0:25"), state, make_db(), Translator("ru"))
    assert process.await_args.kwargs["source"]["file_id"] == "source-file"
    assert process.await_args.kwargs["start"] == 10


async def test_bare_prompt_accepts_video_with_range_in_caption(trim, state):
    prompt = make_message("/trim")
    prompt.answer.return_value = make_status_message()
    await trim.cmd_trim(prompt, state, make_db(), Translator("en"))
    message = video_message()
    message.caption = "1 3"
    with patch.object(trim, "_process_source", AsyncMock()) as process:
        await trim.trim_got_input(message, state, make_db(), Translator("en"))
    assert (process.await_args.kwargs["start"], process.await_args.kwargs["end"]) == (1, 3)


async def test_invalid_replacement_range_cannot_silently_reuse_previous_interval(trim, state):
    message = make_message("/trim 10 20")
    message.answer.return_value = make_status_message()
    await trim.cmd_trim(message, state, make_db(), Translator("en"))
    invalid = make_message("20 10")
    invalid.answer.return_value = make_status_message()
    await trim.trim_got_input(invalid, state, make_db(), Translator("en"))
    with patch.object(trim, "_process_source", AsyncMock()) as process:
        await trim.trim_got_input(
            make_message("https://youtu.be/x"), state, make_db(), Translator("en")
        )
    process.assert_not_awaited()
    assert await state.get_state() == trim.TrimStates.waiting_for_input.state


async def test_new_trim_does_not_reuse_source_of_an_old_prompt(trim, state):
    old = make_message("/trim")
    old.reply_to_message = video_message()
    old.answer.return_value = make_status_message()
    await trim.cmd_trim(old, state, make_db(), Translator("en"))
    new = make_message("/trim 1 2")
    new.answer.return_value = make_status_message()
    with patch.object(trim, "_process_source", AsyncMock()) as process:
        await trim.cmd_trim(new, state, make_db(), Translator("en"))
    process.assert_not_awaited()
    assert (await state.get_data())["source"] is None


@pytest.mark.parametrize("text", ["/trim 10 5 https://youtu.be/x", "/trim 0 61 https://youtu.be/x"])
async def test_invalid_range_never_downloads_and_allows_retry(trim, state, text):
    message = make_message(text)
    message.answer.return_value = make_status_message()
    with patch.object(trim.downloader, "download", AsyncMock()) as download:
        await trim.cmd_trim(message, state, make_db(), Translator("en"))
    download.assert_not_awaited()
    assert "60" in message.answer.await_args.args[0]
    assert await state.get_state() == trim.TrimStates.waiting_for_input.state


@pytest.mark.parametrize("mime", ["application/pdf", "audio/mpeg", None])
async def test_unsupported_document_is_not_downloaded(trim, state, mime):
    message = make_message("/trim 0 1")
    message.reply_to_message = video_message("document", mime=mime)
    message.answer.return_value = make_status_message()
    await trim.cmd_trim(message, state, make_db(), Translator("en"))
    message.bot.get_file.assert_not_awaited()
    assert Translator("en")("trim.invalid_media") in message.answer.await_args.args[0]


@pytest.mark.parametrize("outcome", ["send_failed", "cancelled", "conversion_failed", "success"])
async def test_delivery_always_cleans_uncached_source_and_output(
    trim, tmp_path, state, db_service, outcome
):
    source = tmp_path / "source.mp4"
    output = tmp_path / "clip.mp4"
    source.write_bytes(b"source")
    output.write_bytes(b"output")
    message = make_message("/trim 0 1 https://youtu.be/x")
    message.answer.return_value = make_status_message()
    if outcome in {"send_failed", "cancelled"}:
        message.answer_video.side_effect = (
            RuntimeError("private technical detail")
            if outcome == "send_failed"
            else asyncio.CancelledError()
        )
    converted = DownloadResult(
        success=outcome != "conversion_failed",
        file_path=str(output),
        error_code="trim.invalid_media",
    )
    with (
        patch.object(
            trim.downloader,
            "download",
            AsyncMock(return_value=DownloadResult(success=True, file_path=str(source))),
        ),
        patch.object(trim, "trim_video", AsyncMock(return_value=converted)),
    ):
        if outcome == "cancelled":
            with pytest.raises(asyncio.CancelledError):
                await trim.cmd_trim(message, state, db_service, Translator("en"))
        else:
            await trim.cmd_trim(message, state, db_service, Translator("en"))
    assert not source.exists() and not output.exists()
    stats = await db_service.get_user_stats(100)
    assert stats["successful_downloads"] == int(outcome == "success")
    assert stats["failed_downloads"] == int(outcome not in {"success", "cancelled"})


async def test_transient_delivery_is_retried_before_cleanup(trim, tmp_path, state):
    message = make_message("/trim 0 1 https://youtu.be/x")
    message.answer.return_value = make_status_message()
    source = tmp_path / "source.mp4"
    output = tmp_path / "output.mp4"
    source.write_bytes(b"source")
    output.write_bytes(b"output")
    attempts = []

    async def deliver(**kwargs):
        assert Path(kwargs["video"].path).exists()
        attempts.append(1)
        if len(attempts) == 1:
            raise TelegramServerError(method=SendVideo(chat_id=100, video="x"), message="504")

    message.answer_video.side_effect = deliver
    with (
        patch.object(
            trim.downloader,
            "download",
            AsyncMock(return_value=DownloadResult(success=True, file_path=str(source))),
        ),
        patch.object(
            trim,
            "trim_video",
            AsyncMock(return_value=DownloadResult(success=True, file_path=str(output))),
        ),
        patch("src.bot.telegram_retry.asyncio.sleep", AsyncMock()),
    ):
        await trim.cmd_trim(message, state, make_db(), Translator("en"))
    assert len(attempts) == 2 and not output.exists()


@pytest.mark.parametrize(
    ("owner", "prompt_id", "cancelled"), [(100, 99, True), (999, 99, False), (100, 1, False)]
)
async def test_cancel_requires_owner_and_current_prompt(trim, state, owner, prompt_id, cancelled):
    await state.set_state(trim.TrimStates.waiting_for_input)
    await state.set_data({"prompt_message_id": 99})
    callback = make_callback("cancel_trim:100", user_id=owner)
    callback.message.message_id = prompt_id
    await trim.cancel_trim(callback, state, Translator("en"))
    assert (await state.get_state() is None) == cancelled
    assert callback.message.edit_text.await_count == int(cancelled)
    callback.answer.assert_awaited_once()


async def test_whitelist_denial_prevents_trim_even_with_source(trim, state):
    message = make_message("/trim 0 1 https://youtu.be/x", user_id=999)
    db = make_db()
    db.is_feature_enabled.return_value = True
    handler = AsyncMock()
    with patch("src.bot.middlewares.access.ADMIN_USERS", []):
        await UserAccessMiddleware(db)(handler, message, {"state": state})
    handler.assert_not_awaited()


@pytest.mark.parametrize("failure", ["download", "photo", "upload", "oversized"])
async def test_source_failures_are_localized_recorded_and_cleaned(
    trim, tmp_path, state, db_service, failure
):
    message = make_message("/trim 0 1 https://youtu.be/x")
    status = make_status_message()
    message.answer.return_value = status
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    result = DownloadResult(
        success=failure != "download",
        file_path=str(source),
        is_photo=failure == "photo",
        error="<private&detail>",
    )
    if failure in {"upload", "oversized"}:
        message.text = "/trim 0 1"
        message.reply_to_message = video_message(size=1000 if failure == "upload" else 60_000_000)

        async def fail_download(path, destination):
            Path(destination).write_bytes(b"partial")
            raise RuntimeError("private detail")

        message.bot.get_file.return_value = MagicMock(file_path="telegram/source")
        message.bot.download_file.side_effect = fail_download
    with (
        patch.object(trim.downloader, "download", AsyncMock(return_value=result)),
        patch.object(trim, "trim_video", AsyncMock()) as convert,
    ):
        await trim.cmd_trim(message, state, db_service, Translator("en"))
    convert.assert_not_awaited()
    if failure == "oversized":
        message.bot.get_file.assert_not_awaited()
    else:
        assert (await db_service.get_user_stats(100))["failed_downloads"] == 1
    if failure in {"photo", "download"}:
        assert not source.exists()
    assert not list(tmp_path.glob("trim_upload_*"))
    if failure == "download":
        assert "&lt;private&amp;detail&gt;" in status.edit_text.await_args.args[0]


async def test_conversion_preserves_full_inline_carousel_cache(trim, tmp_path, state):
    from src.services.media import CarouselSlide

    cached_file = tmp_path / "cached.mp4"
    cached_photo = tmp_path / "cached.jpg"
    source = tmp_path / "uncached.mp4"
    for path in (cached_file, cached_photo, source):
        path.write_bytes(b"media")
    url = "https://instagram.com/p/carousel/"
    trim.downloader.add_to_cache(
        url,
        DownloadResult(
            success=True,
            file_path=str(cached_file),
            carousel_slides=[
                CarouselSlide("v", is_video=True, local_path=str(cached_file)),
                CarouselSlide("p", local_path=str(cached_photo)),
            ],
        ),
        quality="1080",
    )
    trim.downloader.set_telegram_file_id(url, "inline-id", quality="1080")
    message = make_message(f"/trim 0 1 {url}")
    message.answer.return_value = make_status_message()
    with (
        patch.object(
            trim.downloader,
            "download",
            AsyncMock(return_value=DownloadResult(success=True, file_path=str(source))),
        ),
        patch.object(
            trim,
            "trim_video",
            AsyncMock(return_value=DownloadResult(success=False, error_code="trim.invalid_media")),
        ),
    ):
        await trim.cmd_trim(message, state, make_db(), Translator("en"))
    assert not source.exists()
    assert cached_file.exists() and cached_photo.exists()
    assert len(trim.downloader.get_cached_carousel_slides(url, quality="1080")) == 2
    assert trim.downloader.get_telegram_file_id(url, quality="1080") == "inline-id"


async def test_progress_edit_failure_does_not_prevent_delivery_or_change_success(
    trim, tmp_path, state, db_service
):
    source = tmp_path / "source.mp4"
    output = tmp_path / "clip.mp4"
    source.write_bytes(b"source")
    output.write_bytes(b"output")
    message = make_message("/trim 0 1 https://youtu.be/x")
    status = make_status_message()
    status.edit_text.side_effect = RuntimeError("progress unavailable")
    status.delete.side_effect = RuntimeError("progress unavailable")
    message.answer.return_value = status
    with (
        patch.object(
            trim.downloader,
            "download",
            AsyncMock(return_value=DownloadResult(success=True, file_path=str(source))),
        ),
        patch.object(
            trim,
            "trim_video",
            AsyncMock(return_value=DownloadResult(success=True, file_path=str(output))),
        ),
    ):
        await trim.cmd_trim(message, state, db_service, Translator("en"))
    message.answer_video.assert_awaited_once()
    assert (await db_service.get_user_stats(100))["successful_downloads"] == 1
    assert not output.exists() and not source.exists()


async def test_full_conversion_queue_does_not_download_telegram_source(
    trim, state, db_service, monkeypatch
):
    queue = DownloadJobs(workers=1, queued=0, per_user=1)
    monkeypatch.setattr(import_module("src.services.downloader"), "jobs", queue)
    started = asyncio.Event()
    release = asyncio.Event()

    async def hold_slot():
        started.set()
        await release.wait()

    held = asyncio.create_task(queue.run(999, hold_slot))
    await started.wait()
    message = make_message("/trim 0 1")
    message.reply_to_message = video_message()
    message.answer.return_value = make_status_message()
    try:
        await trim.cmd_trim(message, state, db_service, Translator("en"))
    finally:
        release.set()
        await held
    message.bot.get_file.assert_not_awaited()
    assert (await db_service.get_user_stats(100))["failed_downloads"] == 1
    assert queue.pending == 0
