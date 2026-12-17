"""Queue management, duplicate protection, bulk stats, retries, and state transitions."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from config import AppConfig
from queue_store import BaseQueueStore
from scheduler import (
    find_next_available_slot,
    format_iso,
    is_job_due,
    now_in_tz,
    parse_iso_datetime,
)

STATUS_PENDING = "PENDING"
STATUS_PROCESSING = "PROCESSING"
STATUS_SUCCESS = "SUCCESS"
STATUS_PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
STATUS_FAILED = "FAILED"
STATUS_CANCELLED = "CANCELLED"

PLATFORM_PENDING = "PENDING"
PLATFORM_SKIPPED = "DISABLED"
PLATFORM_SUCCESS = "SUCCESS"
PLATFORM_FAILED = "FAILED"


@dataclass
class QueueStats:
    total: int
    succeeded: int
    partial_success: int
    pending: int
    processing: int
    failed: int
    cancelled: int
    remaining: int
    progress_percent: float
    next_scheduled_at: str
    is_paused: bool
    currently_uploading_file: str


class QueueManager:
    """Manages persistent multi-platform video publishing jobs."""

    def __init__(self, store: BaseQueueStore, config: AppConfig) -> None:
        self.store = store
        self.config = config

    def is_paused(self) -> bool:
        return self.store.get_setting("paused", "false").lower() == "true"

    def set_paused(self, paused: bool) -> None:
        self.store.set_setting("paused", "true" if paused else "false")

    def get_last_telegram_update_id(self) -> int:
        val = self.store.get_setting("telegram_last_update_id", "0")
        try:
            return int(val)
        except ValueError:
            return 0

    def set_last_telegram_update_id(self, update_id: int) -> None:
        self.store.set_setting("telegram_last_update_id", str(update_id))

    def get_all_jobs(self) -> List[Dict[str, str]]:
        return self.store.get_all_jobs()

    def get_job(self, job_id: str) -> Optional[Dict[str, str]]:
        for job in self.store.get_all_jobs():
            if job.get("job_id") == job_id:
                return job
        return None

    def is_duplicate(self, chat_id: str, message_id: str, file_id: str) -> Optional[Dict[str, str]]:
        """Prevent duplicate enqueueing of the same Telegram message or active file."""
        for job in self.store.get_all_jobs():
            if job.get("status") == STATUS_CANCELLED:
                continue
            if str(job.get("chat_id")) == str(chat_id) and str(job.get("message_id")) == str(message_id):
                return job
            if file_id and job.get("file_id") == file_id and job.get("status") in (
                STATUS_PENDING,
                STATUS_PROCESSING,
                STATUS_SUCCESS,
            ):
                return job
        return None

    def _occupied_slots(self, jobs: List[Dict[str, str]]) -> List[str]:
        return [
            j["scheduled_at"]
            for j in jobs
            if j.get("scheduled_at")
            and j.get("status") in (STATUS_PENDING, STATUS_PROCESSING, STATUS_SUCCESS, STATUS_PARTIAL_SUCCESS)
        ]

    def enqueue_video(
        self,
        chat_id: str | int,
        message_id: str | int,
        file_id: str,
        file_name: str,
        caption: str = "",
        now: Optional[datetime] = None,
        platforms_override: Optional[Dict[str, bool]] = None,
    ) -> Tuple[Dict[str, str], bool]:
        """Add a received MP4 video to the persistent queue.

        Returns (job_dict, created_new). If duplicate, returns (existing_job, False).
        """
        existing = self.is_duplicate(str(chat_id), str(message_id), file_id)
        if existing is not None:
            return existing, False

        jobs = self.store.get_all_jobs()
        ref_now = now or now_in_tz(self.config.timezone)
        occupied = self._occupied_slots(jobs)

        scheduled_dt = find_next_available_slot(
            reference_time=ref_now,
            occupied_iso_times=occupied,
            slots=self.config.schedule_slots,
            timezone_name=self.config.timezone,
            queue_mode=self.config.queue_mode,
            continuous_delay_seconds=self.config.continuous_mode_delay_seconds,
        )

        platforms_cfg = dict(platforms_override or self.config.platforms)
        job_id = f"JOB-{ref_now.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"

        job: Dict[str, str] = {
            "job_id": job_id,
            "chat_id": str(chat_id),
            "message_id": str(message_id),
            "file_id": str(file_id),
            "file_name": file_name or f"video_{message_id}.mp4",
            "caption": caption or "",
            "status": STATUS_PENDING,
            "scheduled_at": format_iso(scheduled_dt),
            "platforms": json.dumps(platforms_cfg),
            "attempts": "0",
            "youtube_status": PLATFORM_PENDING if platforms_cfg.get("youtube") else PLATFORM_SKIPPED,
            "instagram_status": PLATFORM_PENDING if platforms_cfg.get("instagram") else PLATFORM_SKIPPED,
            "facebook_status": PLATFORM_PENDING if platforms_cfg.get("facebook") else PLATFORM_SKIPPED,
            "post_urls": json.dumps({}),
            "error": "",
            "created_at": format_iso(ref_now),
            "completed_at": "",
        }
        self.store.append_job(job)
        return job, True

    def recover_stale_processing_jobs(self, now: Optional[datetime] = None) -> List[str]:
        """Recover jobs stuck in PROCESSING longer than stale_processing_timeout_minutes."""
        ref_now = now or now_in_tz(self.config.timezone)
        timeout = timedelta(minutes=self.config.stale_processing_timeout_minutes)
        recovered: List[str] = []

        for job in self.store.get_all_jobs():
            if job.get("status") != STATUS_PROCESSING:
                continue
            ref_ts = parse_iso_datetime(job.get("completed_at") or job.get("created_at"), self.config.timezone)
            if ref_ts is None or (ref_now - ref_ts) >= timeout:
                attempts = int(job.get("attempts") or "0")
                if attempts >= self.config.max_retries:
                    self.store.update_job(
                        job["job_id"],
                        {
                            "status": STATUS_FAILED,
                            "error": "Job timed out while PROCESSING and exceeded max retries.",
                        },
                    )
                else:
                    self.store.update_job(
                        job["job_id"],
                        {
                            "status": STATUS_PENDING,
                            "error": "Recovered from stale PROCESSING state; queued for retry.",
                        },
                    )
                recovered.append(job["job_id"])
        return recovered

    def has_active_processing_job(self) -> Optional[Dict[str, str]]:
        for job in self.store.get_all_jobs():
            if job.get("status") == STATUS_PROCESSING:
                return job
        return None

    def get_due_jobs(self, now: Optional[datetime] = None) -> List[Dict[str, str]]:
        """Return PENDING jobs that are due, strictly preserving original queue order."""
        if self.is_paused():
            return []
        ref_now = now or now_in_tz(self.config.timezone)
        due: List[Dict[str, str]] = []
        for job in self.store.get_all_jobs():
            if job.get("status") != STATUS_PENDING:
                continue
            if self.config.queue_mode == "continuous":
                if is_job_due(job.get("scheduled_at", ""), now=ref_now, timezone_name=self.config.timezone):
                    due.append(job)
            else:
                if is_job_due(job.get("scheduled_at", ""), now=ref_now, timezone_name=self.config.timezone):
                    due.append(job)

        # Sort by scheduled_at, then created_at, then numeric message_id to guarantee deterministic order
        def _sort_key(j: Dict[str, str]):
            msg_num = int(j["message_id"]) if str(j.get("message_id", "")).isdigit() else 0
            return (j.get("scheduled_at", ""), j.get("created_at", ""), msg_num)

        due.sort(key=_sort_key)
        return due

    def claim_job(self, job_id: str, now: Optional[datetime] = None) -> Optional[Dict[str, str]]:
        """Transition a PENDING job to PROCESSING and increment attempts atomically."""
        if self.has_active_processing_job() is not None:
            return None
        job = self.get_job(job_id)
        if not job or job.get("status") != STATUS_PENDING:
            return None

        attempts = int(job.get("attempts") or "0") + 1
        ref_now = now or now_in_tz(self.config.timezone)
        updates = {
            "status": STATUS_PROCESSING,
            "attempts": str(attempts),
            "completed_at": format_iso(ref_now),  # records processing start timestamp until completion
        }
        if not self.store.update_job(job_id, updates):
            return None
        job.update(updates)
        return job

    def record_job_outcome(
        self,
        job_id: str,
        platform_results: Dict[str, Dict[str, Any]],
        now: Optional[datetime] = None,
    ) -> Dict[str, str]:
        """Update per-platform statuses, post URLs, errors, and overall job status.

        platform_results example:
          {
            "youtube": {"status": "SUCCESS", "url": "https://youtu.be/abc", "video_id": "abc", "error": ""},
            "instagram": {"status": "FAILED", "url": "", "error": "Media hosting not configured"},
            "facebook": {"status": "SUCCESS", "url": "https://facebook.com/...", "error": ""}
          }
        """
        job = self.get_job(job_id)
        if not job:
            raise KeyError(f"Job not found: {job_id}")

        ref_now = now or now_in_tz(self.config.timezone)
        try:
            enabled_map = json.loads(job.get("platforms") or "{}")
        except json.JSONDecodeError:
            enabled_map = dict(self.config.platforms)

        try:
            existing_urls = json.loads(job.get("post_urls") or "{}")
        except json.JSONDecodeError:
            existing_urls = {}

        updates: Dict[str, str] = {}
        errors: List[str] = []
        enabled_names = [p for p in ("youtube", "instagram", "facebook") if enabled_map.get(p)]

        success_count = 0
        failed_count = 0

        for platform in ("youtube", "instagram", "facebook"):
            col_name = f"{platform}_status"
            if not enabled_map.get(platform):
                updates[col_name] = PLATFORM_SKIPPED
                continue

            prev_status = job.get(col_name, PLATFORM_PENDING)
            if platform in platform_results:
                res = platform_results[platform]
                st = res.get("status", PLATFORM_FAILED)
                updates[col_name] = st
                if res.get("url"):
                    existing_urls[platform] = res["url"]
                if res.get("video_id"):
                    existing_urls[f"{platform}_id"] = res["video_id"]
                if st == PLATFORM_SUCCESS:
                    success_count += 1
                else:
                    failed_count += 1
                    err_msg = res.get("error") or "Unknown error"
                    errors.append(f"{platform.capitalize()}: {err_msg}")
            else:
                updates[col_name] = prev_status
                if prev_status == PLATFORM_SUCCESS:
                    success_count += 1
                elif prev_status == PLATFORM_FAILED:
                    failed_count += 1

        attempts = int(job.get("attempts") or "1")
        if not enabled_names:
            overall_status = STATUS_FAILED
            errors.append("No target platforms enabled.")
        elif success_count == len(enabled_names):
            overall_status = STATUS_SUCCESS
        elif success_count > 0 and failed_count > 0:
            overall_status = STATUS_PARTIAL_SUCCESS
        else:
            overall_status = STATUS_FAILED

        updates["status"] = overall_status
        updates["post_urls"] = json.dumps(existing_urls)
        updates["error"] = " | ".join(errors)
        updates["completed_at"] = format_iso(ref_now)

        # Automatic retry scheduling if completely failed and retries remain
        if overall_status == STATUS_FAILED and attempts < self.config.max_retries:
            retry_at = ref_now + timedelta(minutes=self.config.retry_backoff_minutes)
            updates["status"] = STATUS_PENDING
            updates["scheduled_at"] = format_iso(retry_at)
            updates["error"] = (
                f"{updates['error']} (Auto-retry {attempts}/{self.config.max_retries} scheduled for "
                f"{retry_at.strftime('%I:%M %p')})"
            )

        self.store.update_job(job_id, updates)
        job.update(updates)
        return job

    def mark_download_failure(
        self,
        job_id: str,
        error_message: str,
        now: Optional[datetime] = None,
    ) -> Dict[str, str]:
        """Handle failure before platform uploads (e.g., Telegram download failure)."""
        job = self.get_job(job_id)
        if not job:
            raise KeyError(f"Job not found: {job_id}")
        ref_now = now or now_in_tz(self.config.timezone)
        attempts = int(job.get("attempts") or "1")

        if attempts < self.config.max_retries:
            retry_at = ref_now + timedelta(minutes=self.config.retry_backoff_minutes)
            updates = {
                "status": STATUS_PENDING,
                "scheduled_at": format_iso(retry_at),
                "error": (
                    f"Download error: {error_message} "
                    f"(Auto-retry {attempts}/{self.config.max_retries} at {retry_at.strftime('%I:%M %p')})"
                ),
                "completed_at": format_iso(ref_now),
            }
        else:
            updates = {
                "status": STATUS_FAILED,
                "error": f"Download error (max retries reached): {error_message}",
                "completed_at": format_iso(ref_now),
            }
        self.store.update_job(job_id, updates)
        job.update(updates)
        return job

    def retry_failed_jobs(self, job_id: Optional[str] = None, now: Optional[datetime] = None) -> List[Dict[str, str]]:
        """Safely requeue FAILED or PARTIAL_SUCCESS jobs without re-uploading already succeeded platforms."""
        ref_now = now or now_in_tz(self.config.timezone)
        jobs = self.store.get_all_jobs()
        occupied = self._occupied_slots(jobs)
        requeued: List[Dict[str, str]] = []

        for job in jobs:
            if job_id and job.get("job_id") != job_id:
                continue
            if job.get("status") not in (STATUS_FAILED, STATUS_PARTIAL_SUCCESS):
                continue

            next_slot = find_next_available_slot(
                reference_time=ref_now,
                occupied_iso_times=occupied,
                slots=self.config.schedule_slots,
                timezone_name=self.config.timezone,
                queue_mode=self.config.queue_mode,
                continuous_delay_seconds=self.config.continuous_mode_delay_seconds,
            )
            slot_iso = format_iso(next_slot)
            occupied.append(slot_iso)

            updates: Dict[str, str] = {
                "status": STATUS_PENDING,
                "scheduled_at": slot_iso,
                "attempts": "0",
                "error": "",
            }
            # Reset only FAILED platforms back to PENDING; preserve SUCCESS platforms
            for p in ("youtube", "instagram", "facebook"):
                col = f"{p}_status"
                if job.get(col) == PLATFORM_FAILED:
                    updates[col] = PLATFORM_PENDING

            self.store.update_job(job["job_id"], updates)
            job.update(updates)
            requeued.append(job)

        return requeued

    def cancel_job(self, job_id: str) -> Tuple[bool, str]:
        """Cancel a specific PENDING job."""
        job = self.get_job(job_id)
        if not job:
            return False, f"Job `{job_id}` not found."
        if job.get("status") != STATUS_PENDING:
            return False, f"Job `{job_id}` cannot be cancelled because its status is `{job.get('status')}`."
        self.store.update_job(job_id, {"status": STATUS_CANCELLED, "error": "Cancelled by user."})
        return True, f"Job `{job_id}` ({job.get('file_name')}) has been cancelled."

    def get_stats(self) -> QueueStats:
        jobs = [j for j in self.store.get_all_jobs() if j.get("status") != STATUS_CANCELLED]
        all_jobs = self.store.get_all_jobs()
        total = len(jobs)
        succeeded = sum(1 for j in jobs if j.get("status") == STATUS_SUCCESS)
        partial = sum(1 for j in jobs if j.get("status") == STATUS_PARTIAL_SUCCESS)
        pending_jobs = [j for j in jobs if j.get("status") == STATUS_PENDING]
        processing_jobs = [j for j in jobs if j.get("status") == STATUS_PROCESSING]
        failed = sum(1 for j in jobs if j.get("status") == STATUS_FAILED)
        cancelled = sum(1 for j in all_jobs if j.get("status") == STATUS_CANCELLED)

        pending = len(pending_jobs)
        processing = len(processing_jobs)
        remaining = pending + processing + failed + partial
        progress = round((succeeded / total) * 100.0, 1) if total > 0 else 0.0

        pending_jobs.sort(key=lambda j: j.get("scheduled_at", ""))
        next_scheduled = pending_jobs[0].get("scheduled_at", "") if pending_jobs else ""
        current_file = processing_jobs[0].get("file_name", "") if processing_jobs else ""

        return QueueStats(
            total=total,
            succeeded=succeeded,
            partial_success=partial,
            pending=pending,
            processing=processing,
            failed=failed,
            cancelled=cancelled,
            remaining=remaining,
            progress_percent=progress,
            next_scheduled_at=next_scheduled,
            is_paused=self.is_paused(),
            currently_uploading_file=current_file,
        )
