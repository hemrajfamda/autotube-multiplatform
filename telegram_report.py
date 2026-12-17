"""Telegram reporting and notification formatter for AutoTube MultiPlatform."""

from __future__ import annotations

import json
import logging
from typing import Dict, Optional

import requests

from config import AppConfig
from queue_manager import (
    QueueStats,
    STATUS_FAILED,
    STATUS_PARTIAL_SUCCESS,
    STATUS_PENDING,
    STATUS_SUCCESS,
)
from scheduler import format_human_time

logger = logging.getLogger(__name__)

BOT_API_BASE = "https://api.telegram.org"


def send_telegram_message(
    bot_token: str,
    chat_id: str | int,
    text: str,
    reply_to_message_id: Optional[int] = None,
    disable_web_page_preview: bool = True,
) -> bool:
    """Send a text message to Telegram via Bot API."""
    if not bot_token or not chat_id:
        logger.warning("Skipping Telegram send: TELEGRAM_BOT_TOKEN or chat_id missing.")
        return False

    url = f"{BOT_API_BASE}/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": str(chat_id),
        "text": text[:4096],
        "disable_web_page_preview": disable_web_page_preview,
    }
    if reply_to_message_id:
        payload["reply_to_message_id"] = int(reply_to_message_id)

    try:
        resp = requests.post(url, json=payload, timeout=20)
        data = resp.json()
        if not data.get("ok"):
            logger.error("Telegram sendMessage failed: %s", data.get("description"))
            return False
        return True
    except Exception as exc:
        logger.error("Telegram sendMessage exception: %s", exc)
        return False


def format_upload_report(job: Dict[str, str], config: AppConfig) -> str:
    """Format the per-video multi-platform upload report."""
    try:
        urls = json.loads(job.get("post_urls") or "{}")
    except json.JSONDecodeError:
        urls = {}

    status = job.get("status", "UNKNOWN")
    if status == STATUS_SUCCESS:
        status_label = "ALL PLATFORMS SUCCESS"
    elif status == STATUS_PARTIAL_SUCCESS:
        status_label = "PARTIAL SUCCESS"
    elif status == STATUS_PENDING:
        status_label = "FAILED (RETRY SCHEDULED)"
    else:
        status_label = "FAILED"

    scheduled_str = format_human_time(job.get("scheduled_at", ""), config.timezone)
    completed_str = format_human_time(job.get("completed_at", ""), config.timezone)

    lines = [
        "AUTOTUBE UPLOAD REPORT",
        "",
        f"Job ID: {job.get('job_id', 'N/A')}",
        f"Video: {job.get('file_name', 'Unknown.mp4')}",
        "",
        f"YouTube: {job.get('youtube_status', 'N/A')}",
        f"Instagram: {job.get('instagram_status', 'N/A')}",
        f"Facebook: {job.get('facebook_status', 'N/A')}",
        "",
        f"Scheduled Time: {scheduled_str}",
        f"Completed Time: {completed_str}",
        f"Attempts: {job.get('attempts', '0')} / {config.max_retries}",
        "",
    ]

    if urls.get("youtube"):
        lines.append(f"YouTube URL: {urls['youtube']}")
    if urls.get("instagram"):
        lines.append(f"Instagram URL: {urls['instagram']}")
    if urls.get("facebook"):
        lines.append(f"Facebook URL: {urls['facebook']}")

    if any(urls.get(k) for k in ("youtube", "instagram", "facebook")):
        lines.append("")

    lines.append(f"Status: {status_label}")

    if job.get("error"):
        lines.append(f"Error / Retry Info: {job['error']}")

    return "\n".join(lines)


def format_bulk_progress_report(job: Dict[str, str], stats: QueueStats) -> str:
    """Format the automatic bulk progress notification after a completed upload."""
    try:
        urls = json.loads(job.get("post_urls") or "{}")
    except json.JSONDecodeError:
        urls = {}

    lines = [
        "VIDEO UPLOAD COMPLETED",
        "",
        f"Video: {job.get('file_name', 'Unknown.mp4')}",
        "",
        f"Uploaded: {stats.succeeded} / {stats.total}",
        f"Remaining: {stats.remaining}",
        f"Pending: {stats.pending}",
        f"Currently Uploading: {stats.processing}",
        f"Failed: {stats.failed}",
        f"Partial Success: {stats.partial_success}",
        f"Progress: {stats.progress_percent:.1f}%",
        "",
    ]
    if urls.get("youtube"):
        lines.append(f"YouTube URL: {urls['youtube']}")
    if urls.get("instagram"):
        lines.append(f"Instagram URL: {urls['instagram']}")
    if urls.get("facebook"):
        lines.append(f"Facebook URL: {urls['facebook']}")

    return "\n".join(lines).strip()


def format_live_status_report(stats: QueueStats, timezone_name: str = "Asia/Kolkata") -> str:
    """Format the /status live bulk queue report."""
    next_slot = (
        format_human_time(stats.next_scheduled_at, timezone_name)
        if stats.next_scheduled_at
        else "None scheduled"
    )
    queue_state = "PAUSED" if stats.is_paused else "ACTIVE"

    lines = [
        "AUTOTUBE BULK UPLOAD STATUS",
        f"Queue State: {queue_state}",
        "",
        f"Total Videos Received: {stats.total}",
        f"Successfully Uploaded: {stats.succeeded}",
        f"Partial Success: {stats.partial_success}",
        f"Pending Videos: {stats.pending}",
        f"Currently Uploading: {stats.processing}",
        f"Failed Videos: {stats.failed}",
        f"Remaining Videos: {stats.remaining}",
        f"Progress: {stats.progress_percent:.1f}%",
        "",
        f"Next Scheduled Upload: {next_slot}",
    ]
    if stats.currently_uploading_file:
        lines.append(f"Active Video: {stats.currently_uploading_file}")

    return "\n".join(lines)


def format_queue_completed_summary(stats: QueueStats) -> str:
    """Format final summary report when all pending videos in a bulk batch finish."""
    return "\n".join(
        [
            "AUTOTUBE QUEUE PROCESSING COMPLETE",
            "",
            f"Total Videos Processed: {stats.total}",
            f"Successfully Uploaded (All Platforms): {stats.succeeded}",
            f"Partial Success: {stats.partial_success}",
            f"Failed Videos: {stats.failed}",
            f"Progress: {stats.progress_percent:.1f}%",
            "",
            "Use /history to view published URLs or /failed and /retry to recover failed jobs.",
        ]
    )
