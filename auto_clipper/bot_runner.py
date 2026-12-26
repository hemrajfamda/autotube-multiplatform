"""24/7 Telegram Group listener for /discover, /clip, and /status commands.

Scope boundary: strictly delivers rendered 9:16 vertical clips into TELEGRAM_CHAT_ID.
No YouTube uploads, no Google Sheets, no cloud AI API keys.
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from config import Settings, load_processed_state, load_settings, setup_logging
from core.telegram_bot import send_message
from main import process_single_video, run_discovery_pipeline

logger = logging.getLogger("auto_clipper.bot_runner")

_JOB_LOCK = threading.Lock()
_CURRENT_JOB: dict[str, str | None] = {"label": None}


def _is_valid_http_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _is_authorized(update: Update, settings: Settings) -> bool:
    """Allow commands from configured TELEGRAM_CHAT_ID and optional ALLOWED_USER_IDS."""
    chat = update.effective_chat
    user = update.effective_user
    if chat is None:
        return False

    configured_chat = settings.telegram_chat_id.strip()
    if configured_chat and str(chat.id) != configured_chat:
        logger.warning("Ignored command from unauthorized chat_id=%s", chat.id)
        return False

    if settings.allowed_user_ids:
        if user is None or user.id not in settings.allowed_user_ids:
            logger.warning("Ignored command from unauthorized user_id=%s", user.id if user else None)
            return False

    return True


def _start_background_job(
    label: str,
    target_fn,
    settings: Settings,
    chat_id: str,
) -> bool:
    """Run a heavy clipping job in a daemon thread if no other job is active."""
    if not _JOB_LOCK.acquire(blocking=False):
        return False

    _CURRENT_JOB["label"] = label

    def runner() -> None:
        try:
            target_fn()
        except Exception as exc:
            logger.error("Background job '%s' crashed: %s", label, exc, exc_info=True)
            send_message(
                f"<b>Job Failed:</b> {label}\n<code>{str(exc)[:500]}</code>",
                settings=settings,
                chat_id=chat_id,
                parse_mode="HTML",
            )
        finally:
            _CURRENT_JOB["label"] = None
            _JOB_LOCK.release()

    thread = threading.Thread(target=runner, daemon=True, name=f"clipper-{label[:20]}")
    thread.start()
    return True


def build_handlers(settings: Settings):
    """Create Telegram command handlers bound to loaded settings."""

    async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(update, settings) or update.effective_message is None:
            return
        help_text = (
            "<b>Auto Clipper Bot Ready (Zero-API-Key)</b>\n\n"
            "<b>Commands:</b>\n"
            "• <code>/discover</code> — Auto-discover trending motivation videos & send clips here\n"
            "• <code>/clip &lt;video_url&gt; [count] [seconds]</code> — Clip any YouTube/Twitch/X link on demand\n"
            "• <code>/status</code> — View total videos processed and clips sent\n\n"
            "<i>Reminder: Only clip videos you own or have permission to repurpose with credit.</i>"
        )
        await update.effective_message.reply_text(help_text, parse_mode="HTML")

    async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(update, settings) or update.effective_message is None:
            return
        state = load_processed_state(settings.processed_state_file)
        processed_count = len(state.get("processed_videos", {}))
        total_clips = int(state.get("total_clips_sent", 0))
        last_run = state.get("last_run_at") or "Never"
        active_job = _CURRENT_JOB["label"] or "Idle"
        ollama_state = f"Enabled ({settings.ollama_model})" if settings.use_ollama else "Off (100% built-in scorer)"

        text = (
            "<b>Auto Clipper Status</b>\n\n"
            f"State: <b>{active_job}</b>\n"
            f"Videos Processed: <b>{processed_count}</b>\n"
            f"Total Clips Sent: <b>{total_clips}</b>\n"
            f"Last Completed Run: <code>{last_run}</code>\n"
            f"Whisper Model: <code>{settings.whisper_model}</code>\n"
            f"Ollama Enhancement: <code>{ollama_state}</code>"
        )
        await update.effective_message.reply_text(text, parse_mode="HTML")

    async def cmd_discover(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(update, settings) or update.effective_message is None or update.effective_chat is None:
            return
        chat_id = str(update.effective_chat.id)

        def job() -> None:
            results = run_discovery_pipeline(
                settings=settings,
                dry_run=False,
                notify_telegram=True,
                target_chat_id=chat_id,
            )
            sent_total = sum(int(r.get("clips_sent", 0)) for r in results)
            send_message(
                f"<b>Discovery Finished</b>\nProcessed: {len(results)} video(s) | Delivered: {sent_total} clip(s).",
                settings=settings,
                chat_id=chat_id,
            )

        started = _start_background_job("auto-discovery", job, settings, chat_id)
        if not started:
            active = _CURRENT_JOB["label"] or "another job"
            await update.effective_message.reply_text(
                f"Busy right now running: <b>{active}</b>. Please try again once it finishes.",
                parse_mode="HTML",
            )
            return

        await update.effective_message.reply_text(
            f"Starting auto-discovery for up to <b>{settings.daily_video_count}</b> video(s) "
            f"({settings.clips_per_video} clips each). Clips will be delivered straight here!",
            parse_mode="HTML",
        )

    async def cmd_clip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not _is_authorized(update, settings) or update.effective_message is None or update.effective_chat is None:
            return

        args = context.args or []
        if not args:
            await update.effective_message.reply_text(
                "Usage: <code>/clip &lt;video_url&gt; [count] [seconds]</code>\n"
                "Example: <code>/clip https://youtu.be/VIDEO_ID 3 45</code>",
                parse_mode="HTML",
            )
            return

        video_url = args[0].strip()
        if not _is_valid_http_url(video_url):
            await update.effective_message.reply_text("Please provide a valid http(s) video URL.")
            return

        clip_count = settings.clips_per_video
        if len(args) >= 2:
            try:
                clip_count = max(1, min(15, int(args[1])))
            except ValueError:
                await update.effective_message.reply_text("Invalid clip count. Must be an integer (1-15).")
                return

        max_seconds = settings.clip_max_seconds
        min_seconds = settings.clip_min_seconds
        if len(args) >= 3:
            try:
                max_seconds = max(15, min(180, int(args[2])))
                min_seconds = max(10, min(settings.clip_min_seconds, max_seconds - 10))
            except ValueError:
                await update.effective_message.reply_text("Invalid seconds value. Must be an integer (15-180).")
                return

        chat_id = str(update.effective_chat.id)

        def job() -> None:
            process_single_video(
                video_url=video_url,
                settings=settings,
                dry_run=False,
                clip_count=clip_count,
                min_seconds=min_seconds,
                max_seconds=max_seconds,
                notify_telegram=True,
                target_chat_id=chat_id,
                record_state=True,
            )

        started = _start_background_job(f"manual-clip", job, settings, chat_id)
        if not started:
            active = _CURRENT_JOB["label"] or "another job"
            await update.effective_message.reply_text(
                f"Busy right now running: <b>{active}</b>. Please wait for it to finish.",
                parse_mode="HTML",
            )
            return

        await update.effective_message.reply_text(
            f"Queued manual clip job:\n"
            f"URL: {video_url}\n"
            f"Clips: <b>{clip_count}</b> | Target duration: <b>{min_seconds}-{max_seconds}s</b>\n"
            "Downloading, transcribing locally, reframing 9:16, and delivering here...",
            parse_mode="HTML",
        )

    return [
        CommandHandler(["start", "help"], cmd_start),
        CommandHandler("status", cmd_status),
        CommandHandler("discover", cmd_discover),
        CommandHandler("clip", cmd_clip),
    ]


def main() -> int:
    settings = load_settings()
    setup_logging(settings.log_file)
    try:
        settings.validate_telegram()
    except ValueError as exc:
        logger.error("Configuration error: %s", exc)
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    logger.info("Starting Telegram bot listener for chat_id=%s", settings.telegram_chat_id)
    app = Application.builder().token(settings.telegram_bot_token).build()
    for handler in build_handlers(settings):
        app.add_handler(handler)

    app.run_polling(drop_pending_updates=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
