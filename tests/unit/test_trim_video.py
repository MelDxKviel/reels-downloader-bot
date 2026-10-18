"""Video fragments have accurate boundaries, playable codecs and owned temporary files."""

import asyncio
import importlib
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.bot.commands import admin_commands, user_commands
from src.services.i18n import Translator


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_trim_is_discoverable_in_both_command_menus(lang):
    for commands in (user_commands, admin_commands):
        assert any(command.command == "trim" for command in commands(Translator(lang)))


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [("0", "60", (0, 60)), ("0:10", "0:25", (10, 25)), ("1:02:03", "1:02:04", (3723, 3724))],
)
def test_parse_range_accepts_seconds_minutes_and_hours(start, end, expected):
    trim = importlib.import_module("src.services.video_trim")
    assert trim.parse_trim_range(start, end) == expected


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("-1", "10"),
        ("10", "10"),
        ("11", "10"),
        ("0", "61"),
        ("nan", "10"),
        ("0", "inf"),
        ("1.5", "3"),
        ("0:60", "2:00"),
        ("1:60:00", "1:60:05"),
        ("1:2:3:4", "10"),
        ("", "10"),
        ("1;touch /tmp/no", "10"),
        ("９", "10"),
        pytest.param("9" * 5000, "10", id="overlong-timestamp"),
    ],
)
def test_parse_range_rejects_invalid_or_expensive_requests(start, end):
    trim = importlib.import_module("src.services.video_trim")
    with pytest.raises(ValueError):
        trim.parse_trim_range(start, end)


@pytest.fixture(scope="module")
def trim_source(tmp_path_factory):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and ffprobe are required for real trim verification")
    source = tmp_path_factory.mktemp("trim-source") / "source.mp4"
    # The first second is red, then blue: a frame at the output's start proves seeking.
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=120x160:r=25:d=1",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=120x160:r=25:d=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=4",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            "-map",
            "2:a",
            "-c:v",
            "libx264",
            "-g",
            "100",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
        capture_output=True,
        timeout=20,
    )
    return source


def probe(path):
    return json.loads(
        subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            check=True,
            capture_output=True,
            timeout=15,
        ).stdout
    )


async def test_real_trim_seeks_between_keyframes_preserves_audio_geometry_and_previews(
    tmp_path, trim_source
):
    trim = importlib.import_module("src.services.video_trim")
    result = await trim.trim_video(str(trim_source), 2, 3, output_dir=str(tmp_path))
    assert result.success, result.error_code
    metadata = probe(result.file_path)
    video = next(s for s in metadata["streams"] if s["codec_type"] == "video")
    audio = next(s for s in metadata["streams"] if s["codec_type"] == "audio")
    assert (video["codec_name"], video["pix_fmt"]) == ("h264", "yuv420p")
    assert (video["width"], video["height"]) == (120, 160)
    assert audio["codec_name"] == "aac"
    assert float(metadata["format"]["duration"]) == pytest.approx(1, abs=0.1)
    assert (result.width, result.height) == (120, 160)
    assert result.duration == pytest.approx(1, abs=0.1)
    frame = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            result.file_path,
            "-frames:v",
            "1",
            "-vf",
            "scale=1:1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        check=True,
        capture_output=True,
        timeout=15,
    ).stdout
    assert frame[2] > 200 and frame[0] < 30, "Must start in the blue segment"
    assert Path(result.thumbnail_path).stat().st_size < 200_000
    assert max(probe(result.thumbnail_path)["streams"][0][k] for k in ("width", "height")) <= 320
    assert Path(result.cover_path).is_file()
    assert trim_source.exists()


@pytest.mark.parametrize(("start", "end"), [(4, 5), (3, 5)])
async def test_trim_rejects_interval_outside_video_without_partial_output(
    tmp_path, trim_source, start, end
):
    trim = importlib.import_module("src.services.video_trim")
    result = await trim.trim_video(str(trim_source), start, end, output_dir=str(tmp_path))
    assert not result.success
    assert result.error_code == "trim.outside_video"
    assert not list(tmp_path.iterdir())


async def test_trim_rejects_corrupt_source(tmp_path):
    trim = importlib.import_module("src.services.video_trim")
    source = tmp_path / "bad.mp4"
    source.write_bytes(b"not video")
    result = await trim.trim_video(str(source), 0, 1, output_dir=str(tmp_path))
    assert not result.success
    assert result.error_code == "trim.invalid_media"
    assert list(tmp_path.iterdir()) == [source]


async def test_trim_rejects_audio_disguised_as_video(tmp_path, trim_source):
    trim = importlib.import_module("src.services.video_trim")
    audio = tmp_path / "audio.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(trim_source), "-vn", "-c:a", "copy", str(audio)],
        check=True,
        capture_output=True,
        timeout=15,
    )
    result = await trim.trim_video(str(audio), 0, 1, output_dir=str(tmp_path))
    assert not result.success and result.error_code == "trim.invalid_media"
    assert list(tmp_path.iterdir()) == [audio]


@pytest.mark.parametrize("rotate", [False, True])
async def test_trim_accepts_silent_video_and_applies_rotation(tmp_path, trim_source, rotate):
    trim = importlib.import_module("src.services.video_trim")
    source = tmp_path / "silent.mp4"
    help_text = subprocess.run(
        ["ffmpeg", "-h", "full"], check=True, capture_output=True, timeout=15
    ).stdout
    rotation_input = (
        ["-display_rotation", "90"] if rotate and b"-display_rotation" in help_text else []
    )
    rotation_output = ["-metadata:s:v:0", "rotate=90"] if rotate and not rotation_input else []
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            *rotation_input,
            "-i",
            str(trim_source),
            "-an",
            "-c:v",
            "copy",
            *rotation_output,
            str(source),
        ],
        check=True,
        capture_output=True,
        timeout=15,
    )
    result = await trim.trim_video(str(source), 1, 2, output_dir=str(tmp_path))
    assert result.success, result.error_code
    metadata = probe(result.file_path)
    assert [s["codec_type"] for s in metadata["streams"]] == ["video"]
    assert (result.width, result.height) == ((160, 120) if rotate else (120, 160))


async def test_trim_caps_large_video_without_cropping(tmp_path, trim_source):
    trim = importlib.import_module("src.services.video_trim")
    source = tmp_path / "large.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=green:s=1600x900:r=25:d=1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(source),
        ],
        check=True,
        capture_output=True,
        timeout=15,
    )
    result = await trim.trim_video(str(source), 0, 1, output_dir=str(tmp_path))
    assert result.success, result.error_code
    assert (result.width, result.height) == (1280, 720)


async def test_handler_delivers_real_trim_and_removes_source_and_previews(
    tmp_path, trim_source, monkeypatch, db_service
):
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from src.bot.handlers import trim
    from src.services.downloader import VideoDownloader

    from ._helpers import make_message, make_status_message

    monkeypatch.setattr(trim, "DOWNLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(trim, "downloader", VideoDownloader(str(tmp_path)))
    message = make_message("/trim 2 3", user_id=100, chat_id=-100)
    message.reply_to_message = make_message(user_id=999)
    message.reply_to_message.video = MagicMock(
        file_id="video", file_size=trim_source.stat().st_size
    )
    message.answer.return_value = make_status_message()
    message.bot.get_file.return_value = MagicMock(file_path="telegram/source.mp4")
    storage = MemoryStorage()
    state = FSMContext(storage, StorageKey(bot_id=1, chat_id=-100, user_id=100))

    async def download(path, destination):
        shutil.copyfile(trim_source, destination)

    delivered = []

    async def send(**kwargs):
        metadata = probe(kwargs["video"].path)
        assert float(metadata["format"]["duration"]) == pytest.approx(1, abs=0.1)
        assert (kwargs["width"], kwargs["height"]) == (120, 160)
        assert Path(kwargs["cover"].path).is_file()
        assert Path(kwargs["thumbnail"].path).is_file()
        delivered.append(kwargs["video"].path)

    message.bot.download_file.side_effect = download
    message.answer_video.side_effect = send
    try:
        await trim.cmd_trim(message, state, db_service, Translator("ru"))
    finally:
        await storage.close()
    assert len(delivered) == 1
    assert not list(tmp_path.iterdir())
    assert trim_source.exists()
    assert (await db_service.get_user_stats(100))["successful_downloads"] == 1


@pytest.mark.parametrize("interruption", [TimeoutError, asyncio.CancelledError])
async def test_trim_reaps_encoder_before_removing_partial_output(tmp_path, interruption):
    trim = importlib.import_module("src.services.video_trim")
    process = MagicMock(returncode=None)
    process.communicate = AsyncMock(side_effect=interruption)
    process.wait = AsyncMock()
    output = tmp_path / "partial.mp4"

    async def launch(*args, **kwargs):
        output.write_bytes(b"partial")
        return process

    async def reap():
        process.kill.assert_called_once()
        assert output.exists()

    process.wait.side_effect = reap
    with patch.object(trim.asyncio, "create_subprocess_exec", side_effect=launch):
        with pytest.raises(interruption):
            await trim._run_process(["ffmpeg", str(output)], timeout=1)
    process.wait.assert_awaited_once()


async def test_trim_cancellation_removes_owned_output(tmp_path, trim_source):
    trim = importlib.import_module("src.services.video_trim")
    original = trim._run_process

    async def interrupt_encoding(cmd, **kwargs):
        if cmd[0] == "ffmpeg":
            Path(cmd[-1]).write_bytes(b"partial")
            raise asyncio.CancelledError
        return await original(cmd, **kwargs)

    with patch.object(trim, "_run_process", side_effect=interrupt_encoding):
        with pytest.raises(asyncio.CancelledError):
            await trim.trim_video(str(trim_source), 0, 1, output_dir=str(tmp_path))
    assert not list(tmp_path.iterdir())


async def test_trim_refuses_oversized_encoded_output(tmp_path, trim_source, monkeypatch):
    trim = importlib.import_module("src.services.video_trim")
    monkeypatch.setattr(trim, "MAX_FILE_SIZE", 1)
    result = await trim.trim_video(str(trim_source), 0, 1, output_dir=str(tmp_path))
    assert not result.success
    assert result.error_code == "trim.too_large"
    assert not list(tmp_path.iterdir())
