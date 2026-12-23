# Developed by ARGON telegram: @REACTIVEARGON
import time
from html import escape
from typing import Optional

import psutil
from pyrogram import Client, filters
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    Message,
)

from bot.config import DOWNLOAD_DIR, OWNER_ID
from bot.decorator import is_banned, task
from bot.func.editquery import render_queue_text
from bot.func.encode import active_encodings
from bot.func.queue_manager import queue_manager
from bot.func.upload_manager import upload_manager
from bot.logger import LOGGER
from bot.utils.ui import (
    ICONS,
    btn,
    close_btn,
    empty_state,
    progress_bar,
    refresh_btn,
    safe_edit,
    truncate,
)

log = LOGGER(__name__)

BOT_START_TIME = time.time()


def _owns_callback_message(callback_query: CallbackQuery) -> bool:
    return (
        getattr(getattr(callback_query, "message", None), "chat", None) is not None
        and callback_query.message.chat.id == callback_query.from_user.id
    )


def _uptime_text() -> str:
    from bot.utils.format import format_time

    return format_time((int(time.time() - BOT_START_TIME) * 1000))


def _existing_back_callback(message) -> Optional[str]:
    markup = getattr(message, "reply_markup", None)
    rows = getattr(markup, "inline_keyboard", None) or []
    for row in rows:
        for button in row:
            cb = getattr(button, "callback_data", None)
            if cb and (cb == "cb_start" or cb.startswith("enc_back_")):
                return cb
    return None


def _has_callback(message, target: str) -> bool:
    markup = getattr(message, "reply_markup", None)
    rows = getattr(markup, "inline_keyboard", None) or []
    return any(
        getattr(button, "callback_data", None) == target
        for row in rows
        for button in row
    )


def _queue_keyboard(
    jobs,
    refresh_cb: str = "queue_view",
    back_cb: Optional[str] = None,
    upload_cancel: bool = False,
) -> InlineKeyboardMarkup:
    """Numbered cancel buttons with a clear header action row."""
    buttons = []
    if jobs:
        row = []
        for i, job in enumerate(jobs[:20], 1):
            row.append(btn(f"{i} 🚫", f"qcancel_{job.job_id}", style="danger"))
            if len(row) == 3:
                buttons.append(row)
                row = []
        if row:
            buttons.append(row)
        buttons.append([refresh_btn(refresh_cb)])
    if upload_cancel:
        buttons.append([btn("⏹ Cancel deliveries", "queue_cancel_uploads", style="danger")])
    if back_cb:
        buttons.append([btn(f"{ICONS.back} Back", back_cb)])
    buttons.append([close_btn()])
    return InlineKeyboardMarkup(buttons)


@Client.on_message(filters.command("cancel") & filters.private)
@task
async def cancel_command(client: Client, message: Message):
    try:
        args = message.command
        user_id = message.from_user.id

        if len(args) < 2:
            await message.reply_text(
                "⚠️ Usage: <code>/cancel JOB_ID</code>\n<i>Get IDs from /queue.</i>"
            )
            return

        job_id = args[1]
        job = queue_manager.get_job(job_id)

        if not job:
            await message.reply_text(
                f"❌ No job <code>{escape(str(job_id))}</code> found — it may have already finished."
            )
            return

        if job.user_id != user_id and user_id != OWNER_ID:
            await message.reply_text("❌ That's not your job.")
            return

        if job.status == "running":
            if await _cancel_single_job(job_id):
                await message.reply_text(
                    f"🚫 Job <code>{escape(str(job_id))}</code> cancelled."
                )
            else:
                await message.reply_text(
                    f"⚠️ Could not cancel job <code>{escape(str(job_id))}</code>."
                )
        else:
            if await queue_manager.cancel_job(job_id):
                await message.reply_text(f"🚫 Job <code>{job_id}</code> removed from queue.")
            else:
                await message.reply_text(
                    f"⚠️ Could not cancel job <code>{escape(str(job_id))}</code>."
                )

    except Exception as e:
        log.error(f"Error in cancel command: {e}")
        await message.reply_text("❌ An error occurred.")


def _user_queue_view(user_id: int):
    is_owner = user_id == OWNER_ID
    jobs = queue_manager.get_all_jobs() if is_owner else queue_manager.get_user_jobs(user_id)
    text = render_queue_text(jobs, for_user=user_id)
    uploads = upload_manager.get_user_jobs(user_id)
    if uploads:
        uploading = sum(1 for item in uploads if item.status == "uploading")
        waiting = len(uploads) - uploading
        text += (
            f"\n<blockquote>{ICONS.upload} Delivery: <code>{uploading}</code> uploading · "
            f"<code>{waiting}</code> waiting</blockquote>"
        )
    if jobs:
        text += "\n\n<i>Tap 🚫 next to a number to cancel that job.</i>"
    return jobs, text


@Client.on_message(filters.command("queue") & filters.private)
@task
async def queue_command(client: Client, message: Message):
    user_id = message.from_user.id
    jobs, text = _user_queue_view(user_id)
    await message.reply_text(
        text,
        reply_markup=_queue_keyboard(
            jobs,
            upload_cancel=bool(upload_manager.get_user_jobs(user_id)),
        ),
    )


@Client.on_callback_query(filters.regex(r"^queue_view$") & filters.private)
async def queue_view_refresh(client: Client, callback_query: CallbackQuery):
    if not _owns_callback_message(callback_query):
        await callback_query.answer("This panel belongs to another chat.", show_alert=True)
        return
    user_id = callback_query.from_user.id
    back_cb = _existing_back_callback(callback_query.message)
    jobs, text = _user_queue_view(user_id)
    try:
        await safe_edit(
            callback_query.message,
            text,
            _queue_keyboard(
                jobs,
                back_cb=back_cb,
                upload_cancel=bool(upload_manager.get_user_jobs(user_id)),
            ),
        )
    except Exception:
        pass
    await callback_query.answer()


@Client.on_callback_query(filters.regex(r"^qcancel_") & filters.private)
async def queue_cancel_single(client: Client, callback_query: CallbackQuery):
    if not _owns_callback_message(callback_query):
        await callback_query.answer("This panel belongs to another chat.", show_alert=True)
        return
    user_id = callback_query.from_user.id
    job_id = callback_query.data.replace("qcancel_", "", 1)

    job = queue_manager.get_job(job_id)
    if not job:
        await callback_query.answer("Job already finished.", show_alert=True)
        return
    if job.user_id != user_id and user_id != OWNER_ID:
        await callback_query.answer("❌ That's not your job.", show_alert=True)
        return

    back_cb = _existing_back_callback(callback_query.message)
    ok = await _cancel_single_job(job_id)
    await callback_query.answer("🚫 Cancelled" if ok else "⚠️ Could not cancel")

    # Refresh without answering the same callback query a second time.
    jobs, text = _user_queue_view(user_id)
    await safe_edit(
        callback_query.message,
        text,
        _queue_keyboard(
            jobs,
            back_cb=back_cb,
            upload_cancel=bool(upload_manager.get_user_jobs(user_id)),
        ),
    )


@Client.on_message(filters.command("status") & filters.private)
@task
async def status_command(client: Client, message: Message):
    text, buttons = _status_card(message.from_user.id)
    await message.reply_text(text, reply_markup=buttons)


_CPU_PRIMED = False


def _read_cpu_percent() -> float:
    global _CPU_PRIMED
    if not _CPU_PRIMED:
        _CPU_PRIMED = True
        try:
            psutil.cpu_percent(interval=None)
        except Exception:
            pass
    return psutil.cpu_percent(interval=None)


def _status_card(user_id: int = OWNER_ID, home_button: bool = False):
    is_owner = user_id == OWNER_ID
    jobs = queue_manager.get_all_jobs() if is_owner else queue_manager.get_user_jobs(user_id)
    uploads = upload_manager.get_all_jobs() if is_owner else upload_manager.get_user_jobs(user_id)
    uploading = sum(1 for item in uploads if item.status == "uploading")
    delivery_pending = len(uploads) - uploading
    running = [j for j in jobs if j.status in ("running", "yielded")]
    pending = len(jobs) - len(running)

    cpu = _read_cpu_percent()
    ram = psutil.virtual_memory().percent
    try:
        disk_usage = psutil.disk_usage(DOWNLOAD_DIR)
    except (FileNotFoundError, OSError):
        disk_usage = psutil.disk_usage(".")
    disk = disk_usage.percent
    free_gb = disk_usage.free / (1024 ** 3)

    running_lines = ""
    for job in running[:5]:
        proc = active_encodings.get(job.job_id)
        pct_val = proc.stats.percent if proc else None
        pct = f"{pct_val:.0f}%" if pct_val is not None else "?"
        bar = f"<code>{progress_bar(pct_val, width=8)}</code> " if pct_val is not None else ""
        name = job.file_name if job.file_name != "Unknown" else job.job_id
        icon = ICONS.pause if job.status == "yielded" else ICONS.encode
        running_lines += (
            f"{icon} <code>{escape(truncate(name, 24))}</code>\n"
            f"   {bar}<b>{pct}</b>\n"
        )

    load_block = (
        f"🖥 CPU  <code>{progress_bar(cpu, width=10)}</code> <code>{cpu:.0f}%</code>\n"
        f"🧠 RAM  <code>{progress_bar(ram, width=10)}</code> <code>{ram:.0f}%</code>\n"
        f"💾 Disk <code>{progress_bar(disk, width=10)}</code> <code>{disk:.0f}%</code> · {free_gb:.1f} GB free"
    )

    text = (
        f"{ICONS.status} <b>{'Fleet' if is_owner else 'Your'} live status</b>\n"
        f"<blockquote>🎬 Encoding: <code>{len(running)}</code> · ⏳ Queued: <code>{pending}</code>\n"
        f"📤 Uploading: <code>{uploading}</code> · Wait: <code>{delivery_pending}</code>\n"
        f"⏱ Uptime: <code>{_uptime_text()}</code></blockquote>"
    )
    if running_lines:
        text += f"\n<blockquote>{running_lines.rstrip()}</blockquote>"
    text += f"\n<blockquote>{load_block}</blockquote>"

    status_buttons = [refresh_btn("st_refresh")]
    if home_button:
        status_buttons.append(btn(f"{ICONS.home} Home", "cb_start"))
    status_buttons.append(close_btn())
    buttons = InlineKeyboardMarkup([status_buttons])
    return text, buttons


@Client.on_callback_query(filters.regex(r"^st_refresh$") & filters.private)
async def status_refresh(client: Client, callback_query: CallbackQuery):
    if not _owns_callback_message(callback_query):
        await callback_query.answer("This panel belongs to another chat.", show_alert=True)
        return
    keep_home = _has_callback(callback_query.message, "cb_start")
    text, buttons = _status_card(callback_query.from_user.id, home_button=keep_home)
    try:
        await safe_edit(callback_query.message, text, buttons)
    except Exception:
        pass
    await callback_query.answer()


def _jobs_dashboard(jobs, page: int = 0):
    lines = []
    row = []
    buttons = []
    page_size = 15
    pages = max(1, (len(jobs) + page_size - 1) // page_size)
    page = max(0, min(page, pages - 1))
    visible = jobs[page * page_size : (page + 1) * page_size]
    for i, job in enumerate(visible, page * page_size + 1):
        icon = {"running": ICONS.encode, "yielded": ICONS.pause, "pending": "⏳"}.get(job.status, "•")
        lines.append(
            f"<b>{i}.</b> {icon} <code>{escape(truncate(job.file_name, 24))}</code> · "
            f"👤 <code>{job.user_id}</code> · ID <code>{job.job_id}</code>"
        )
        row.append(btn(f"{i} ❌", f"qj_{job.job_id}", style="danger"))
        if len(row) == 3:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(btn("⬅️ Previous", f"jobs_view_page_{page - 1}"))
        nav.append(btn(f"{page + 1}/{pages}", f"jobs_view_page_{page}"))
        if page + 1 < pages:
            nav.append(btn("Next ➡️", f"jobs_view_page_{page + 1}"))
        buttons.append(nav)
    buttons.append([refresh_btn(f"jobs_view_page_{page}")])
    buttons.append([close_btn()])

    body = "\n".join(lines)
    text = (
        f"{ICONS.jobs} <b>All jobs</b> · <code>{len(jobs)}</code>\n"
        f"<blockquote>{body}</blockquote>\n"
        f"<i>Page {page + 1}/{pages} · Tap a number to cancel that job.</i>"
    )
    return text, InlineKeyboardMarkup(buttons)


@Client.on_message(
    filters.command("jobs") & filters.user(OWNER_ID) & filters.private
)
async def jobs_command(client: Client, message: Message):
    """Owner-only fleet-wide job dashboard with per-job cancel buttons."""
    jobs = queue_manager.get_all_jobs()
    if not jobs:
        await message.reply_text(
            empty_state("No active jobs", "Queue and workers are idle.", "Upload a video to get started.")
        )
        return

    text, buttons = _jobs_dashboard(jobs)
    await message.reply_text(text, reply_markup=buttons)


@Client.on_callback_query(
    filters.regex(r"^jobs_view(?:_page_\d+)?$") & filters.private
)
async def jobs_view_refresh(client: Client, callback_query: CallbackQuery):
    if not _owns_callback_message(callback_query):
        await callback_query.answer("This panel belongs to another chat.", show_alert=True)
        return
    if callback_query.from_user.id != OWNER_ID:
        await callback_query.answer("Owner only.", show_alert=True)
        return
    jobs = queue_manager.get_all_jobs()
    try:
        page = int(callback_query.data.split("_page_")[-1])
    except (TypeError, ValueError):
        page = 0
    if not jobs:
        try:
            await safe_edit(
                callback_query.message,
                empty_state("No active jobs", "Queue and workers are idle."),
            )
        except Exception:
            pass
        await callback_query.answer()
        return

    text, buttons = _jobs_dashboard(jobs, page=page)
    try:
        await safe_edit(callback_query.message, text, buttons)
    except Exception:
        pass
    await callback_query.answer()


@Client.on_callback_query(filters.regex(r"^qj_") & filters.private)
async def qj_cancel(client: Client, callback_query: CallbackQuery):
    if not _owns_callback_message(callback_query):
        await callback_query.answer("This panel belongs to another chat.", show_alert=True)
        return
    if callback_query.from_user.id != OWNER_ID:
        await callback_query.answer("Owner only.", show_alert=True)
        return

    job_id = callback_query.data.replace("qj_", "", 1)
    ok = await _cancel_single_job(job_id)
    await callback_query.answer("🚫 Cancelled" if ok else "⚠️ Not cancellable")
    jobs = queue_manager.get_all_jobs()
    if jobs:
        text, buttons = _jobs_dashboard(jobs)
    else:
        text = empty_state("No active jobs", "Queue and workers are idle.")
        buttons = InlineKeyboardMarkup([[close_btn()]])
    await safe_edit(callback_query.message, text, buttons)


@Client.on_message(
    filters.command("info") & filters.user(OWNER_ID) & filters.private
)
async def info_command(client: Client, message: Message):
    try:
        args = message.command
        if len(args) < 2:
            await message.reply_text("⚠️ Usage: <code>/info JOB_ID</code>")
            return

        job_id = args[1]
        job = queue_manager.get_job(job_id)

        if not job:
            await message.reply_text("⚠️ Job not found (or already finished).")
            return

        try:
            user = await client.get_users(job.user_id)
            user_text = f"{user.mention} (<code>{user.id}</code>)"
            username = f"@{user.username}" if user.username else "N/A"
        except Exception:
            user_text = f"User ID: <code>{job.user_id}</code>"
            username = "Unknown"

        status_map = {
            "pending": "⏳ Pending",
            "running": "🎬 Running",
            "yielded": "⏸ Paused",
            "completed": "✅ Completed",
            "failed": "❌ Failed",
            "cancelled": "🚫 Cancelled",
        }
        status = status_map.get(job.status, job.status)

        text = (
            f"{ICONS.info} <b>Job information</b>\n\n"
            f"<blockquote>🆔 <b>ID:</b> <code>{escape(str(job.job_id))}</code>\n"
            f"📊 <b>Status:</b> {status}</blockquote>\n\n"
            f"<blockquote>👤 <b>User</b>\n"
            f"├ Name: {user_text}\n"
            f"└ Username: {username}</blockquote>\n\n"
            f"<blockquote>📁 <b>File</b>\n"
            f"├ Name: <code>{escape_filename(job.file_name)}</code>\n"
            f"└ Size: {job.file_size}</blockquote>"
        )

        await message.reply_text(text)

    except Exception as e:
        log.error(f"Error in info command: {e}")
        await message.reply_text("❌ An error occurred.")


def escape_filename(name: str) -> str:
    from html import escape

    return escape(str(name or ""))


@Client.on_message(filters.command("clear") & filters.private)
@task
async def clear_command(client: Client, message: Message):
    user_id = message.from_user.id

    if user_id == OWNER_ID:
        count_all = len(queue_manager.get_all_jobs())
        count_mine = len(queue_manager.get_user_jobs(user_id))
        buttons = InlineKeyboardMarkup(
            [
                [
                    btn(f"👤 My jobs ({count_mine})", "queue_clear_mine", style="danger"),
                    btn(f"🌐 All jobs ({count_all})", "queue_confirm_all", style="danger"),
                ],
                [close_btn("Cancel")],
            ]
        )
        await message.reply_text(
            f"{ICONS.queue} <b>Queue control</b>\n<i>Choose what to clear:</i>",
            reply_markup=buttons,
        )
    else:
        count = len(queue_manager.get_user_jobs(user_id))
        if count:
            await message.reply_text(
                f"⚠️ <b>Clear {count} queued job(s)?</b>\n<i>This cannot be undone.</i>",
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            btn("✅ Yes, clear", "queue_clear_mine", style="danger"),
                            btn("❌ No", "cb_close"),
                        ]
                    ]
                ),
            )
        else:
            await message.reply_text(
                empty_state("Nothing to clear", "You have no queued jobs.")
            )


@Client.on_message(
    filters.command("cancelall") & filters.user(OWNER_ID) & filters.private
)
async def cancel_all_command(client: Client, message: Message):
    count = len(queue_manager.get_all_jobs())
    await message.reply_text(
        f"⚠️ <b>Cancel all {count} jobs?</b>\n<i>This cannot be undone.</i>",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    btn("✅ Yes, cancel all", "queue_confirm_all", style="danger"),
                    btn("❌ No", "cb_close"),
                ]
            ]
        ),
    )


@Client.on_callback_query(
    filters.regex(r"^queue_(clear_mine|confirm_all|cancel|cancel_uploads)$") & filters.private
)
async def queue_callback_handler(client: Client, callback_query: CallbackQuery):
    if not _owns_callback_message(callback_query):
        await callback_query.answer("This panel belongs to another chat.", show_alert=True)
        return
    action = callback_query.data
    user_id = callback_query.from_user.id
    if await is_banned(user_id):
        await callback_query.answer("You are banned from using this bot.", show_alert=True)
        return

    # clear_mine always acts on the requesting user's own jobs. Fleet-wide
    # cancellation is restricted to the owner.
    if action == "queue_cancel_uploads":
        count = await upload_manager.cancel_user_jobs(user_id)
        try:
            await safe_edit(
                callback_query.message,
                f"⏹ Cancelled {count} pending delivery job(s).",
            )
        except Exception:
            pass
        await callback_query.answer()
        return

    if action == "queue_confirm_all" and user_id != OWNER_ID:
        await callback_query.answer("❌ Owner only.", show_alert=True)
        return
    if action not in ("queue_clear_mine", "queue_confirm_all", "queue_cancel") and user_id != OWNER_ID:
        await callback_query.answer("❌ Owner only.", show_alert=True)
        return

    if action == "queue_clear_mine":
        count = await _cancel_user_jobs(user_id)
        try:
            await safe_edit(callback_query.message, f"✅ Cleared {count} of your jobs.")
        except Exception:
            pass
        await callback_query.answer()

    elif action == "queue_confirm_all":
        count = await _cancel_all_jobs()
        try:
            await safe_edit(callback_query.message, f"✅ Cancelled all jobs ({count}).")
        except Exception:
            pass
        await callback_query.answer()

    elif action == "queue_cancel":
        try:
            await callback_query.message.delete()
        except Exception:
            pass
        await callback_query.answer()

    else:
        await callback_query.answer()


async def _cancel_user_jobs(user_id: int) -> int:
    jobs = queue_manager.get_user_jobs(user_id)
    count = 0
    for job in jobs:
        if await _cancel_single_job(job.job_id):
            count += 1
    return count


async def _cancel_all_jobs() -> int:
    count = 0
    for job in queue_manager.get_all_jobs():
        try:
            if await queue_manager.cancel_job(job.job_id):
                count += 1
        except Exception as e:
            log.error(f"Cancel failed for {job.job_id}: {e}")

    await queue_manager.clear_queue()
    return count


async def _cancel_single_job(job_id: str) -> bool:
    if await queue_manager.cancel_job(job_id):
        return True

    # Job row may be gone (terminal/evicted) while a process still runs.
    if job_id in active_encodings:
        try:
            await active_encodings[job_id].cancel()
            return True
        except Exception as e:
            log.error(f"Cancel failed for {job_id}: {e}")
    return False
