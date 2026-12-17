"""Telegram Bot receiver and command handler for AutoTube MultiPlatform.

Supports:
1. One-shot polling (`poll_once`) inside GitHub Actions (no VPS required).
2. Continuous long-polling (`run_polling`) for local or dedicated execution.
3. Accepting MP4 videos sent as Telegram `video` messages OR `document` messages.
4. Private chat, private Telegram group, and Telegram channel workflows.
5. Full command suite:
   /start, /status, /queue, /history, /failed, /retry, /pause, /resume, /cancel, /help
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from config import AppConfig, load_config
from queue_manager import (
    QueueManager,
    STATUS_FAILED,
    STATUS_PARTIAL_SUCCESS,
    STATUS_PENDING,
    STATUS_SUCCESS,
)
from queue_store import GoogleSheetsQueueStore
from scheduler import format_human_time
from telegram_report import format_live_status_report, send_telegram_message

logger = logging.getLogger(__name__)

BOT_API_BASE = "https://api.telegram.org"


def extract_mp4_metadata(update: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Extract MP4 video metadata from a Telegram message or channel_post update.

    Accepts:
      - Telegram `video` messages (video/mp4 or .mp4 filename)
      - Telegram `document` messages with mime_type == 'video/mp4' or filename ending in '.mp4'

    Returns None if the update does not contain an MP4 video.
    """
    msg = update.get("message") or update.get("channel_post")
    if not msg:
        return None

    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    message_id = msg.get("message_id")
    caption = (msg.get("caption") or "").strip()
    date_unix = msg.get("date")
    upload_date = (
        datetime.fromtimestamp(date_unix, tz=timezone.utc).isoformat()
        if isinstance(date_unix, (int, float))
        else ""
    )

    video = msg.get("video")
    if video:
        mime = (video.get("mime_type") or "video/mp4").lower()
        file_name = video.get("file_name") or f"video_{message_id}.mp4"
        if "mp4" in mime or file_name.lower().endswith(".mp4"):
            return {
                "chat_id": str(chat_id),
                "message_id": str(message_id),
                "file_id": str(video.get("file_id", "")),
                "file_unique_id": str(video.get("file_unique_id", "")),
                "file_name": file_name,
                "file_size": int(video.get("file_size") or 0),
                "mime_type": mime,
                "caption": caption,
                "upload_date": upload_date,
                "media_kind": "video",
            }
        return None

    doc = msg.get("document")
    if doc:
        mime = (doc.get("mime_type") or "").lower()
        file_name = doc.get("file_name") or ""
        if mime == "video/mp4" or file_name.lower().endswith(".mp4"):
            return {
                "chat_id": str(chat_id),
                "message_id": str(message_id),
                "file_id": str(doc.get("file_id", "")),
                "file_unique_id": str(doc.get("file_unique_id", "")),
                "file_name": file_name or f"document_{message_id}.mp4",
                "file_size": int(doc.get("file_size") or 0),
                "mime_type": mime or "video/mp4",
                "caption": caption,
                "upload_date": upload_date,
                "media_kind": "document",
            }
    return None


class AutoTubeTelegramBot:
    """Handles Telegram updates, bulk MP4 ingestion, and all bot commands."""

    def __init__(self, config: AppConfig, queue_manager: QueueManager) -> None:
        self.config = config
        self.qm = queue_manager

    def _is_authorized_chat(self, chat_id: str | int) -> bool:
        """If TELEGRAM_CHAT_ID is configured, restrict bot actions to that group/channel/chat."""
        allowed = self.config.telegram_chat_id.strip()
        if not allowed:
            return True
        allowed_ids = {cid.strip() for cid in allowed.split(",") if cid.strip()}
        return str(chat_id) in allowed_ids

    def _reply(self, chat_id: str | int, text: str, reply_to: Optional[int] = None) -> None:
        send_telegram_message(
            bot_token=self.config.telegram_bot_token,
            chat_id=chat_id,
            text=text,
            reply_to_message_id=reply_to,
        )

    def handle_command(self, chat_id: str, text: str) -> str:
        """Execute a Telegram bot command and return the response message."""
        parts = text.strip().split()
        raw_cmd = parts[0].lower()
        # Strip @BotUsername suffix used in Telegram groups
        cmd = raw_cmd.split("@")[0]
        args = parts[1:]

        if cmd == "/start":
            return (
                "Welcome to AutoTube MultiPlatform Automation!\n\n"
                "Send one or multiple MP4 videos (as video or document) to add them to the "
                "automatic publishing queue for YouTube, Instagram Reels, and Facebook.\n\n"
                "Use /help to view all commands."
            )

        if cmd == "/help":
            return (
                "AUTOTUBE BOT COMMANDS\n\n"
                "/start - Welcome & quick overview\n"
                "/status - Live bulk queue status and progress %\n"
                "/queue - View pending videos and next scheduled slots\n"
                "/history - View successfully uploaded videos and URLs\n"
                "/failed - View failed / partial uploads and error reasons\n"
                "/retry [JOB_ID] - Safely retry failed videos (all or specific job)\n"
                "/pause - Pause new scheduled publishing without deleting queue\n"
                "/resume - Resume scheduled publishing\n"
                "/cancel <JOB_ID> - Cancel a pending video (requires confirmation)\n"
                "/help - Show this help message"
            )

        if cmd == "/status":
            stats = self.qm.get_stats()
            return format_live_status_report(stats, self.config.timezone)

        if cmd == "/queue":
            pending = [j for j in self.qm.get_all_jobs() if j.get("status") == STATUS_PENDING]
            pending.sort(key=lambda j: j.get("scheduled_at", ""))
            if not pending:
                return "Publishing queue is empty. Send MP4 videos to enqueue them."
            lines = [f"PENDING PUBLISHING QUEUE ({len(pending)} videos)", ""]
            for idx, job in enumerate(pending[:20], start=1):
                slot_str = format_human_time(job.get("scheduled_at", ""), self.config.timezone)
                lines.append(f"{idx}. {job['file_name']}\n   ID: {job['job_id']} | Slot: {slot_str}")
            if len(pending) > 20:
                lines.append(f"\n...and {len(pending) - 20} more queued videos.")
            return "\n".join(lines)

        if cmd == "/history":
            done = [
                j
                for j in self.qm.get_all_jobs()
                if j.get("status") in (STATUS_SUCCESS, STATUS_PARTIAL_SUCCESS)
            ]
            if not done:
                return "No videos have been published yet."
            lines = [f"PUBLISHED UPLOAD HISTORY (latest {min(len(done), 15)} of {len(done)})", ""]
            for job in reversed(done[-15:]):
                try:
                    urls = json.loads(job.get("post_urls") or "{}")
                except json.JSONDecodeError:
                    urls = {}
                url_parts = []
                if urls.get("youtube"):
                    url_parts.append(f"YT: {urls['youtube']}")
                if urls.get("instagram"):
                    url_parts.append(f"IG: {urls['instagram']}")
                if urls.get("facebook"):
                    url_parts.append(f"FB: {urls['facebook']}")
                url_line = " | ".join(url_parts) if url_parts else "No URLs recorded"
                lines.append(f"- {job['file_name']} [{job['status']}]\n  {url_line}")
            return "\n".join(lines)

        if cmd == "/failed":
            failed = [
                j
                for j in self.qm.get_all_jobs()
                if j.get("status") in (STATUS_FAILED, STATUS_PARTIAL_SUCCESS)
            ]
            if not failed:
                return "No failed or partially failed uploads found."
            lines = [f"FAILED / PARTIAL UPLOADS ({len(failed)})", ""]
            for job in failed[:15]:
                lines.append(
                    f"- {job['job_id']} | {job['file_name']} [{job['status']}]\n"
                    f"  Error: {job.get('error') or 'Unknown error'}"
                )
            lines.append("\nRun /retry to requeue failed uploads safely.")
            return "\n".join(lines)

        if cmd == "/retry":
            target_id = args[0].strip() if args else None
            requeued = self.qm.retry_failed_jobs(job_id=target_id)
            if not requeued:
                return "No failed or partial jobs found to retry."
            lines = [f"Safely requeued {len(requeued)} job(s) (already-succeeded platforms will be skipped):"]
            for job in requeued[:10]:
                slot_str = format_human_time(job["scheduled_at"], self.config.timezone)
                lines.append(f"- {job['job_id']} ({job['file_name']}) -> {slot_str}")
            return "\n".join(lines)

        if cmd == "/pause":
            self.qm.set_paused(True)
            return "Queue publishing is now PAUSED. Queued videos remain safely stored. Use /resume to continue."

        if cmd == "/resume":
            self.qm.set_paused(False)
            return "Queue publishing has been RESUMED. Pending videos will publish on schedule."

        if cmd == "/cancel":
            if not args:
                return "Usage: /cancel <JOB_ID>\nUse /queue to find the Job ID."
            job_id = args[0].strip()
            confirmed = len(args) >= 2 and args[1].strip().upper() == "CONFIRM"
            if not confirmed:
                job = self.qm.get_job(job_id)
                if not job:
                    return f"Job {job_id} not found."
                if job.get("status") != STATUS_PENDING:
                    return f"Job {job_id} is {job.get('status')} and cannot be cancelled."
                return (
                    f"Confirmation required to cancel pending video:\n"
                    f"Job ID: {job_id}\n"
                    f"File: {job.get('file_name')}\n\n"
                    f"Reply with:\n/cancel {job_id} CONFIRM"
                )
            ok, msg = self.qm.cancel_job(job_id)
            return msg

        return "Unknown command. Use /help to see all supported commands."

    def process_update(self, update: Dict[str, Any]) -> Tuple[str, Optional[str]]:
        """Process a single Telegram update dict. Returns (action_type, reply_text)."""
        msg = update.get("message") or update.get("channel_post")
        if not msg:
            return "ignored", None

        chat_id = str(msg.get("chat", {}).get("id", ""))
        message_id = msg.get("message_id")
        if not chat_id or not self._is_authorized_chat(chat_id):
            logger.warning("Ignoring update from unauthorized chat_id=%s", chat_id)
            return "unauthorized", None

        # 1. Check for MP4 video or MP4 document
        media = extract_mp4_metadata(update)
        if media:
            job, created = self.qm.enqueue_video(
                chat_id=media["chat_id"],
                message_id=media["message_id"],
                file_id=media["file_id"],
                file_name=media["file_name"],
                caption=media["caption"],
            )
            slot_str = format_human_time(job["scheduled_at"], self.config.timezone)
            if created:
                reply = (
                    f"Video queued for publishing!\n\n"
                    f"Job ID: {job['job_id']}\n"
                    f"File: {job['file_name']}\n"
                    f"Scheduled Slot: {slot_str}\n"
                    f"Platforms: {', '.join(self.config.enabled_platforms()) or 'None'}"
                )
                return "enqueued", reply
            else:
                reply = (
                    f"Duplicate video detected (already in queue).\n"
                    f"Job ID: {job['job_id']} | Status: {job['status']} | Slot: {slot_str}"
                )
                return "duplicate", reply

        # 2. Check for bot command
        text = (msg.get("text") or "").strip()
        if text.startswith("/"):
            reply = self.handle_command(chat_id, text)
            return "command", reply

        # 3. Non-MP4 document warning
        if msg.get("document"):
            reply = "Only MP4 video files (.mp4) are accepted by AutoTube MultiPlatform."
            return "rejected_media", reply

        return "ignored", None

    def poll_once(self, limit: int = 100) -> int:
        """Fetch all pending Telegram updates once (ideal for GitHub Actions without a VPS)."""
        if not self.config.telegram_bot_token:
            raise ValueError("TELEGRAM_BOT_TOKEN is required to poll Telegram.")

        offset = self.qm.get_last_telegram_update_id()
        params: Dict[str, Any] = {
            "timeout": 0,
            "limit": limit,
            "allowed_updates": ["message", "channel_post"],
        }
        if offset > 0:
            params["offset"] = offset + 1

        url = f"{BOT_API_BASE}/bot{self.config.telegram_bot_token}/getUpdates"
        resp = requests.get(url, params=params, timeout=30)
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram getUpdates failed: {data.get('description')}")

        updates: List[Dict[str, Any]] = data.get("result", [])
        # Sort by update_id to strictly preserve original Telegram message order
        updates.sort(key=lambda u: int(u.get("update_id", 0)))

        processed_count = 0
        highest_update_id = offset

        for upd in updates:
            upd_id = int(upd.get("update_id", 0))
            msg = upd.get("message") or upd.get("channel_post") or {}
            chat_id = str(msg.get("chat", {}).get("id", ""))
            message_id = msg.get("message_id")

            action, reply = self.process_update(upd)
            if reply and chat_id:
                self._reply(chat_id, reply, reply_to=message_id if "message" in upd else None)
            if action in ("enqueued", "command"):
                processed_count += 1
            if upd_id > highest_update_id:
                highest_update_id = upd_id

        if highest_update_id > offset:
            self.qm.set_last_telegram_update_id(highest_update_id)

        logger.info("Telegram poll_once complete: %d updates fetched, %d actions processed.", len(updates), processed_count)
        return processed_count

    def run_polling(self, interval_seconds: int = 5) -> None:
        """Continuously poll Telegram updates (optional local/worker mode)."""
        logger.info("Starting continuous Telegram bot polling (interval=%ss)...", interval_seconds)
        while True:
            try:
                self.poll_once()
            except Exception as exc:
                logger.error("Polling error: %s", exc)
            time.sleep(interval_seconds)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    cfg = load_config()
    store = GoogleSheetsQueueStore(
        sheet_id=cfg.google_sheet_id,
        service_account_json=cfg.google_service_account_json,
        sheet_name=cfg.sheet_name,
        settings_sheet_name=cfg.settings_sheet_name,
    )
    qm = QueueManager(store, cfg)
    bot = AutoTubeTelegramBot(cfg, qm)
    bot.run_polling()
