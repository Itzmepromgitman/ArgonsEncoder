# Developed by ARGON telegram: @REACTIVEARGON
import asyncio
import glob
import json
import os
import uuid
from html import escape
from pathlib import Path

from pyrogram import Client, filters
from pyrogram.types import InputMediaPhoto

from bot.config import (
    DOWNLOAD_DIR,
    FFMPEG_BIN,
    FFPROBE_BIN,
    MAX_CONCURRENT_DOWNLOADS,
    MAX_FILE_SIZE,
    MAX_MEDIA_DURATION,
    MIN_FREE_DISK_BYTES,
    MIN_OUTPUT_RESERVATION_BYTES,
)
from bot.decorator import task
from bot.func.encode import probe_file, safe_download_media, sanitize_filename
from bot.func.queue_manager import queue_manager
from bot.logger import LOGGER
from bot.utils.format import humanbytes
from database import is_user_tombstoned, privacy_admission_lock

log = LOGGER(__name__)
_SCREENSHOT_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
_ACTIVE_SCREENSHOTS: set[int] = set()
_SCREENSHOT_TASKS: dict[int, asyncio.Task] = {}


async def _run_exec(*args, timeout: int = 120) -> bytes:
    """Run a trusted media utility and surface a concise failure."""
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=timeout
        )
    except asyncio.TimeoutError as exc:
        proc.kill()
        await proc.wait()
        raise RuntimeError(f"{Path(args[0]).name} timed out") from exc
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode != 0:
        tail = stderr.decode(errors="replace").strip()[-300:]
        raise RuntimeError(f"{Path(args[0]).name} failed ({proc.returncode}): {tail}")
    return stdout


async def _probe_frame_rate(path: str) -> float | None:
    """Read a cheap stream-level frame-rate hint without decoding the video."""
    try:
        process = await asyncio.create_subprocess_exec(
            FFPROBE_BIN,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=avg_frame_rate,r_frame_rate",
            "-of",
            "json",
            path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=20)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            return None
        except asyncio.CancelledError:
            process.kill()
            await process.wait()
            raise
        if process.returncode != 0:
            return None
        stream = json.loads(stdout.decode(errors="replace"))["streams"][0]
        for key in ("avg_frame_rate", "r_frame_rate"):
            value = str(stream.get(key, "0/0"))
            numerator, _, denominator = value.partition("/")
            if numerator.isdigit() and denominator.isdigit() and int(denominator) > 0:
                fps = float(numerator) / float(denominator)
                if 0 < fps <= 240:
                    return fps
    except (OSError, ValueError, KeyError, IndexError, asyncio.TimeoutError):
        return None
    return None


@Client.on_message(filters.command("ss") & filters.private)
@task
async def screenshot_command(client: Client, message, query=False):
    if not message.reply_to_message:
        await message.reply_text(
            "📸 <b>Reply to a video</b>\n<i>I’ll sample five frames across its timeline.</i>"
        )
        return

    target_msg = message.reply_to_message
    if not (target_msg.video or target_msg.document):
        await message.reply_text("❌ <b>That attachment is not a video.</b>")
        return

    doc = target_msg.video or target_msg.document
    doc_mime = str(getattr(doc, "mime_type", "") or "")
    file_name = str(getattr(doc, "file_name", "") or "video.mp4")
    extension = Path(file_name).suffix.lower()
    supported = extension in {
        ".mp4", ".avi", ".mov", ".mkv", ".wmv", ".flv", ".webm", ".m4v",
        ".3gp", ".ogv", ".ts", ".mts", ".m2ts", ".vob", ".asf", ".rm", ".rmvb",
    }
    if not target_msg.video and not (doc_mime.startswith("video/") or supported):
        await message.reply_text("❌ <b>That file is not a supported video.</b>")
        return

    file_size = int(getattr(doc, "file_size", 0) or 0)
    if file_size > MAX_FILE_SIZE:
        await message.reply_text(
            "⚠️ <b>Video is too large</b>\n"
            f"<blockquote>{humanbytes(file_size)} · limit {humanbytes(MAX_FILE_SIZE)}</blockquote>"
        )
        return
    if float(getattr(doc, "duration", 0) or 0) > MAX_MEDIA_DURATION:
        await message.reply_text(
            "⚠️ <b>Video is too long</b>\n"
            f"<i>The limit is {MAX_MEDIA_DURATION // 3600} hours.</i>"
        )
        return

    user_id = message.from_user.id
    reservation_bytes = max(
        MIN_OUTPUT_RESERVATION_BYTES,
        file_size + MIN_OUTPUT_RESERVATION_BYTES,
    ) if file_size > 0 else MIN_FREE_DISK_BYTES
    reservation_active = False
    async with privacy_admission_lock:
        if await is_user_tombstoned(user_id):
            await message.reply_text(
                "🗑 <b>Your bot data was deleted.</b>\n"
                "<i>Send /start to create a fresh profile.</i>"
            )
            return
        if user_id in _ACTIVE_SCREENSHOTS:
            await message.reply_text("⏳ <b>Screenshots are already running.</b>")
            return
        _ACTIVE_SCREENSHOTS.add(user_id)
        _SCREENSHOT_TASKS[user_id] = asyncio.current_task()
        try:
            reserved = await queue_manager.reserve_disk(reservation_bytes)
        except asyncio.CancelledError:
            _ACTIVE_SCREENSHOTS.discard(user_id)
            _SCREENSHOT_TASKS.pop(user_id, None)
            raise
        if not reserved:
            _ACTIVE_SCREENSHOTS.discard(user_id)
            _SCREENSHOT_TASKS.pop(user_id, None)
            await message.reply_text(
                "⚠️ <b>Server storage is reserved</b>\n"
                "<i>Please try again when a slot frees up.</i>"
            )
            return
        reservation_active = True
    try:
        await asyncio.wait_for(_SCREENSHOT_SEMAPHORE.acquire(), timeout=0.5)
    except asyncio.TimeoutError:
        await queue_manager.release_disk(reservation_bytes)
        reservation_active = False
        _ACTIVE_SCREENSHOTS.discard(user_id)
        _SCREENSHOT_TASKS.pop(user_id, None)
        await message.reply_text("⚠️ <b>Screenshot capacity is busy.</b>\n<i>Try again shortly.</i>")
        return
    except asyncio.CancelledError:
        await queue_manager.release_disk(reservation_bytes)
        reservation_active = False
        _ACTIVE_SCREENSHOTS.discard(user_id)
        _SCREENSHOT_TASKS.pop(user_id, None)
        raise

    status_msg = None
    downloads_dir = Path(DOWNLOAD_DIR)
    downloads_dir.mkdir(parents=True, exist_ok=True)
    file_path = downloads_dir / (
        f"ss_{message.from_user.id}_{uuid.uuid4().hex[:8]}_{sanitize_filename(file_name)}"
    )
    downloaded_path = None
    frame_paths = []

    try:
        status_msg = await message.reply_text(
            "📥 <b>Preparing screenshots…</b>\n"
            "<i>Downloading once, then extracting five frames in a single pass.</i>"
        )
        downloaded_path = await safe_download_media(
            client, target_msg, str(file_path), status_msg
        )
        if not downloaded_path:
            await status_msg.edit(
                "❌ <b>Download failed</b>\n<i>Check your connection and try again.</i>"
            )
            return

        await status_msg.edit(
            "📸 <b>Extracting frames…</b>\n<i>One optimized FFmpeg pass · five timeline samples</i>"
        )
        duration = float(getattr(doc, "duration", 0) or 0)
        if duration <= 0:
            duration = float((await probe_file(downloaded_path))["duration"])
        if duration <= 0:
            raise RuntimeError("video duration is unavailable")
        if duration > MAX_MEDIA_DURATION:
            raise RuntimeError(
                f"video duration exceeds the {MAX_MEDIA_DURATION // 3600}h limit"
            )

        requested_times = [
            duration * ratio for ratio in (0.0, 0.2, 0.4, 0.6, 0.8)
        ]
        run_id = uuid.uuid4().hex[:8]
        frame_times = requested_times

        async def _extract_frame(index: int, timestamp: float) -> tuple[float, str] | None:
            out_path = str(downloads_dir / f"ss_{run_id}_frame_{index:02d}.jpg")
            cmd = [
                FFMPEG_BIN,
                "-nostats",
                "-loglevel",
                "error",
                "-y",
            ]
            if timestamp > 0:
                cmd.extend(["-ss", f"{timestamp:.3f}"])
            cmd.extend([
                "-i",
                downloaded_path,
                "-an",
                "-sn",
                "-dn",
                "-threads",
                "1",
                "-frames:v",
                "1",
                "-vf",
                "scale='min(1280,iw)':-2",
                "-q:v",
                "4",
                out_path,
            ])
            await _run_exec(*cmd)
            return (timestamp, out_path) if os.path.isfile(out_path) else None

        results = await asyncio.gather(
            *(_extract_frame(i, t) for i, t in enumerate(requested_times)),
            return_exceptions=True,
        )
        frame_pairs = [
            item for item in results
            if isinstance(item, tuple) and len(item) == 2 and item[1]
        ]
        frame_paths = [path for _, path in frame_pairs]
        if not frame_pairs:
            for item in results:
                if isinstance(item, Exception):
                    raise item
            raise RuntimeError("FFmpeg produced no frames")

        await status_msg.edit(
            f"📤 <b>Sending {len(frame_pairs)} screenshots…</b>\n"
            "<i>High-quality JPEG previews are grouped in the album.</i>"
        )
        media = [
            InputMediaPhoto(
                path,
                caption=f"⏱ <code>{ts:.1f}s</code>",
            )
            for ts, path in frame_pairs
        ]
        media[0].caption = (
            "📸 <b>Video screenshots</b>\n"
            f"📁 <code>{escape(file_name)}</code>\n"
            f"⏱ Duration: <code>{duration:.1f}s</code>\n"
            f"<i>{len(frame_pairs)} frames sampled across the timeline</i>"
        )
        if len(media) == 1:
            await message.reply_photo(
                photo=media[0].media,
                caption=media[0].caption,
            )
        else:
            await message.reply_media_group(media)
        await status_msg.delete()
    except Exception as exc:
        log.error(f"Screenshot extraction failed: {exc}", exc_info=True)
        try:
            if status_msg:
                await status_msg.edit(
                    "❌ <b>Screenshots failed</b>\n"
                    "<blockquote>The video may be damaged or use an unsupported stream.</blockquote>"
                )
        except Exception:
            pass
    finally:
        discovered_paths = (
            glob.glob(str(downloads_dir / f"ss_{run_id}_frame_*.jpg"))
            if "run_id" in locals()
            else []
        )
        cleanup_paths = set(frame_paths) | set(discovered_paths)
        if downloaded_path:
            cleanup_paths.add(downloaded_path)
        for path in cleanup_paths:
            try:
                if path and os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass
        _SCREENSHOT_SEMAPHORE.release()
        if reservation_active:
            await queue_manager.release_disk(reservation_bytes)
        _ACTIVE_SCREENSHOTS.discard(locals().get("user_id", 0))
        _SCREENSHOT_TASKS.pop(locals().get("user_id", 0), None)
