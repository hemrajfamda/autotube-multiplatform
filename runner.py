"""Main scheduled & manual runner for GitHub Actions (no VPS required).

Execution flow:
1. Load config.json + environment secrets.
2. Connect to Google Sheets persistent queue.
3. Poll Telegram once (`poll_once`) to ingest newly sent bulk MP4 videos & answer bot commands.
4. Recover any stale PROCESSING jobs from interrupted runs.
5. Check pause state and active lock (never process two videos simultaneously).
6. Fetch due PENDING jobs in original order.
7. For each job (1 per run in Scheduled Mode, or up to max_jobs_per_run with delay in Continuous Mode):
   - Claim job (PENDING -> PROCESSING).
   - Download MP4 (Bot API <= 20 MB, automatic Telethon MTProto fallback for larger videos).
   - Upload independently to each enabled platform (skipping platforms already marked SUCCESS).
   - Record per-platform statuses & overall status (SUCCESS / PARTIAL_SUCCESS / FAILED / retry PENDING).
   - Send detailed Telegram upload report + bulk progress report.
   - Delete temporary MP4 file immediately.
   - If no PENDING jobs remain after this batch, send Queue Completion Summary.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from config import AppConfig, load_config
from facebook_upload import upload_to_facebook_page
from instagram_upload import upload_to_instagram_reels
from queue_manager import (
    PLATFORM_FAILED,
    PLATFORM_SUCCESS,
    QueueManager,
    STATUS_PENDING,
    STATUS_SUCCESS,
)
from queue_store import GoogleSheetsQueueStore
from telegram_bot import AutoTubeTelegramBot
from telegram_download import cleanup_temp_file, download_telegram_video
from telegram_report import (
    format_bulk_progress_report,
    format_queue_completed_summary,
    format_upload_report,
    send_telegram_message,
)
from youtube_upload import upload_to_youtube

logger = logging.getLogger(__name__)


def process_single_job(
    config: AppConfig,
    qm: QueueManager,
    job: Dict[str, str],
    downloader_fn: Callable = download_telegram_video,
    youtube_fn: Callable = upload_to_youtube,
    instagram_fn: Callable = upload_to_instagram_reels,
    facebook_fn: Callable = upload_to_facebook_page,
    notify_fn: Callable = send_telegram_message,
) -> Dict[str, str]:
    """Process one claimed job end-to-end with strict cleanup and reporting."""
    job_id = job["job_id"]
    target_chat = job.get("chat_id") or config.telegram_chat_id
    local_video_path: Optional[Path] = None

    try:
        try:
            enabled_map = json.loads(job.get("platforms") or "{}")
        except json.JSONDecodeError:
            enabled_map = dict(config.platforms)

        # Download MP4 from Telegram (Bot API -> MTProto automatic fallback)
        try:
            local_video_path, method_used = downloader_fn(config, job)
            logger.info("Job %s downloaded via %s to %s", job_id, method_used, local_video_path)
        except Exception as exc:
            logger.error("Job %s download failed: %s", job_id, exc)
            updated = qm.mark_download_failure(job_id, str(exc))
            report = format_upload_report(updated, config)
            notify_fn(config.telegram_bot_token, target_chat, report)
            return updated

        platform_results: Dict[str, Dict[str, Any]] = {}

        # 1. YouTube
        if enabled_map.get("youtube"):
            if job.get("youtube_status") == PLATFORM_SUCCESS:
                logger.info("Job %s: YouTube already succeeded previously; skipping to avoid duplicate.", job_id)
            else:
                try:
                    platform_results["youtube"] = youtube_fn(
                        config=config,
                        video_path=local_video_path,
                        file_name=job.get("file_name", ""),
                        caption=job.get("caption", ""),
                    )
                except Exception as exc:
                    logger.error("Job %s YouTube upload failed: %s", job_id, exc)
                    platform_results["youtube"] = {
                        "status": PLATFORM_FAILED,
                        "url": "",
                        "error": str(exc),
                    }

        # 2. Instagram Reels
        if enabled_map.get("instagram"):
            if job.get("instagram_status") == PLATFORM_SUCCESS:
                logger.info("Job %s: Instagram already succeeded previously; skipping.", job_id)
            else:
                try:
                    platform_results["instagram"] = instagram_fn(
                        config=config,
                        video_path=local_video_path,
                        caption=job.get("caption", ""),
                    )
                except Exception as exc:
                    logger.error("Job %s Instagram upload failed: %s", job_id, exc)
                    platform_results["instagram"] = {
                        "status": PLATFORM_FAILED,
                        "url": "",
                        "error": str(exc),
                    }

        # 3. Facebook Page
        if enabled_map.get("facebook"):
            if job.get("facebook_status") == PLATFORM_SUCCESS:
                logger.info("Job %s: Facebook already succeeded previously; skipping.", job_id)
            else:
                try:
                    platform_results["facebook"] = facebook_fn(
                        config=config,
                        video_path=local_video_path,
                        file_name=job.get("file_name", ""),
                        caption=job.get("caption", ""),
                    )
                except Exception as exc:
                    logger.error("Job %s Facebook upload failed: %s", job_id, exc)
                    platform_results["facebook"] = {
                        "status": PLATFORM_FAILED,
                        "url": "",
                        "error": str(exc),
                    }

        updated = qm.record_job_outcome(job_id, platform_results)
        stats = qm.get_stats()

        # Send detailed multi-platform upload report
        upload_report = format_upload_report(updated, config)
        notify_fn(config.telegram_bot_token, target_chat, upload_report)

        # Send bulk progress notification if uploaded successfully
        if updated.get("status") == STATUS_SUCCESS:
            progress_report = format_bulk_progress_report(updated, stats)
            notify_fn(config.telegram_bot_token, target_chat, progress_report)

        # Send queue completion summary if no pending jobs remain
        if stats.total > 0 and stats.pending == 0 and stats.processing == 0:
            summary = format_queue_completed_summary(stats)
            notify_fn(config.telegram_bot_token, target_chat, summary)

        return updated
    finally:
        cleanup_temp_file(local_video_path)


def run_once(
    config: AppConfig,
    qm: QueueManager,
    skip_telegram_poll: bool = False,
) -> int:
    """Execute one runner cycle. Returns number of jobs processed."""
    if not skip_telegram_poll and config.telegram_bot_token:
        try:
            bot = AutoTubeTelegramBot(config, qm)
            bot.poll_once()
        except Exception as exc:
            logger.error("Telegram poll_once failed (continuing to queue check): %s", exc)

    recovered = qm.recover_stale_processing_jobs()
    if recovered:
        logger.warning("Recovered stale PROCESSING jobs: %s", recovered)

    if qm.is_paused():
        logger.info("Queue is currently PAUSED. Skipping scheduled publishing.")
        return 0

    active = qm.has_active_processing_job()
    if active:
        logger.info(
            "Another job (%s) is currently PROCESSING. Exiting to prevent concurrent duplicates.",
            active.get("job_id"),
        )
        return 0

    due_jobs = qm.get_due_jobs()
    if not due_jobs:
        logger.info("No due jobs at this time.")
        return 0

    limit = 1 if config.queue_mode == "scheduled" else max(1, config.max_jobs_per_run)
    processed = 0

    for idx, candidate in enumerate(due_jobs[:limit]):
        claimed = qm.claim_job(candidate["job_id"])
        if not claimed:
            logger.warning("Could not claim job %s (already claimed or status changed).", candidate["job_id"])
            continue
        process_single_job(config, qm, claimed)
        processed += 1
        if config.queue_mode == "continuous" and idx + 1 < len(due_jobs[:limit]):
            logger.info(
                "Continuous mode delay: sleeping %ds before next video...",
                config.continuous_mode_delay_seconds,
            )
            time.sleep(config.continuous_mode_delay_seconds)

    return processed


def main() -> int:
    parser = argparse.ArgumentParser(description="AutoTube MultiPlatform Scheduled Runner")
    parser.add_argument("--config", default=None, help="Path to config.json")
    parser.add_argument("--skip-poll", action="store_true", help="Skip Telegram getUpdates polling step")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    cfg = load_config(args.config)
    store = GoogleSheetsQueueStore(
        sheet_id=cfg.google_sheet_id,
        service_account_json=cfg.google_service_account_json,
        sheet_name=cfg.sheet_name,
        settings_sheet_name=cfg.settings_sheet_name,
    )
    qm = QueueManager(store, cfg)
    count = run_once(cfg, qm, skip_telegram_poll=args.skip_poll)
    logger.info("Runner finished. Jobs processed: %d", count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
