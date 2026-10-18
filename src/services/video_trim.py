"""Bounded local video trimming; callers own successful outputs and their previews."""

import asyncio
import json
import logging
import math
import re
import shutil
import uuid
from pathlib import Path

from src.config import MAX_FILE_SIZE
from src.services.media import DownloadResult

logger = logging.getLogger(__name__)
MAX_TRIM_DURATION = 60


def parse_trim_range(start: str, end: str) -> tuple[int, int]:
    """Accept whole seconds, M:SS or H:MM:SS, with a positive span up to one minute."""

    def timestamp(value):
        if len(value) > 12 or not re.fullmatch(r"[0-9]+(?::[0-9]{2}){0,2}", value):
            raise ValueError("Invalid timestamp")
        parts = [int(part) for part in value.split(":")]
        if any(part >= 60 for part in parts[1:]):
            raise ValueError("Invalid minutes or seconds")
        seconds = 0
        for part in parts:
            seconds = seconds * 60 + part
        return seconds

    first, last = timestamp(start), timestamp(end)
    if not 0 < last - first <= MAX_TRIM_DURATION:
        raise ValueError("Invalid trim interval")
    return first, last


async def _run_process(cmd: list[str], *, timeout: int) -> bytes:
    """Kill and reap media tools on deadlines or cancellation before unlinking files."""
    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError, asyncio.CancelledError:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()
        raise
    if process.returncode != 0:
        raise ValueError("Media tool failed")
    return stdout


async def _probe(path: str) -> tuple[int, int, float]:
    data = json.loads(
        await _run_process(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,width,height,duration:format=duration",
                "-of",
                "json",
                path,
            ],
            timeout=15,
        )
    )
    stream = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    if stream is None:
        raise ValueError("No video stream")
    width, height = int(stream["width"]), int(stream["height"])
    duration = float(stream.get("duration") or data["format"]["duration"])
    if min(width, height) < 2 or not math.isfinite(duration) or duration <= 0:
        raise ValueError("Invalid video metadata")
    return width, height, duration


async def trim_video(input_path: str, start: int, end: int, *, output_dir: str) -> DownloadResult:
    """Encode an accurate H.264/AAC MP4, including optional JPEG preview attachments.

    Runs inside the shared conversion queue. No local cache or Telegram file IDs
    are written: each result belongs to its caller until delivery finishes.
    """
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        return DownloadResult(success=False, error_code="trim.tools_missing")
    try:
        parse_trim_range(str(start), str(end))
    except ValueError:
        return DownloadResult(success=False, error_code="trim.invalid_range")
    try:
        _, _, duration = await _probe(input_path)
    except OSError, ValueError, TimeoutError, KeyError, TypeError:
        return DownloadResult(success=False, error_code="trim.invalid_media")
    if start >= duration or end > duration + 0.05:
        return DownloadResult(success=False, error_code="trim.outside_video")

    output = Path(output_dir) / f"trim_{uuid.uuid4().hex}.mp4"
    thumbnail = output.with_suffix(".thumbnail.jpg")
    cover = output.with_suffix(".cover.jpg")
    keep_output = False
    try:
        # Input seeking with re-encoding discards frames before the exact start.
        # Normalize pixel aspect ratio, fit within 1280px and keep even dimensions.
        await _run_process(
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-y",
                "-ss",
                str(start),
                "-i",
                input_path,
                "-t",
                str(end - start),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-vf",
                "scale=w='trunc(iw*sar/2)*2':h='trunc(ih/2)*2',setsar=1,"
                "scale=w='min(iw,1280)':h='min(ih,1280)':force_original_aspect_ratio=decrease:"
                "force_divisible_by=2",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "23",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-map_metadata",
                "-1",
                "-movflags",
                "+faststart",
                str(output),
            ],
            timeout=180,
        )
        if not 0 < output.stat().st_size <= MAX_FILE_SIZE:
            return DownloadResult(success=False, error_code="trim.too_large")
        width, height, actual_duration = await _probe(str(output))
        result = DownloadResult(
            success=True,
            file_path=str(output),
            width=width,
            height=height,
            duration=actual_duration,
        )
        for field, path, size in (("thumbnail_path", thumbnail, 320), ("cover_path", cover, 1280)):
            try:
                await _run_process(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-nostdin",
                        "-y",
                        "-i",
                        str(output),
                        "-frames:v",
                        "1",
                        "-vf",
                        f"scale=w='min(iw,{size})':h='min(ih,{size})':"
                        "force_original_aspect_ratio=decrease",
                        "-q:v",
                        "6",
                        "-update",
                        "1",
                        str(path),
                    ],
                    timeout=15,
                )
                if path.stat().st_size > 0 and (size != 320 or path.stat().st_size < 200_000):
                    setattr(result, field, str(path))
                else:
                    path.unlink(missing_ok=True)
            except OSError, ValueError, TimeoutError:
                path.unlink(missing_ok=True)
                logger.debug("Trim preview unavailable", exc_info=True)
        keep_output = True
        return result
    except OSError, ValueError, TimeoutError, KeyError, TypeError:
        logger.warning("Video trim failed", exc_info=True)
        return DownloadResult(success=False, error_code="trim.convert_error")
    finally:
        if not keep_output:
            for path in (output, thumbnail, cover):
                path.unlink(missing_ok=True)
