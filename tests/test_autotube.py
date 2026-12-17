"""Automated test suite for AutoTube MultiPlatform Automation.

Covers:
1. Queue scheduling & Asia/Kolkata timezone handling.
2. Next available slot assignment & slot collision prevention.
3. Continuous queue mode scheduling.
4. Telegram media metadata extraction (video, MP4 document, channel_post, non-MP4 rejection).
5. Duplicate prevention (enqueueing & per-platform retry safety).
6. Queue status updates & bulk progress calculations.
7. Retry handling (auto-retry backoff & manual /retry recovery).
8. Platform partial success handling.
9. Invalid / missing credentials error reporting (YouTube, Instagram, Facebook, MediaHost, MTProto).
10. Upload error reporting & Telegram report formatting.
11. Bot commands (/start, /status, /queue, /history, /failed, /retry, /pause, /resume, /cancel, /help).
12. Bot API -> MTProto automatic fallback & temp file cleanup.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from config import AppConfig
from facebook_upload import FacebookUploadError, upload_to_facebook_page
from instagram_upload import InstagramUploadError, upload_to_instagram_reels
from media_host import MediaHostConfigError, create_media_host
from mtproto_downloader import MTProtoDownloadError, download_large_video
from queue_manager import (
    PLATFORM_FAILED,
    PLATFORM_PENDING,
    PLATFORM_SUCCESS,
    QueueManager,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_PARTIAL_SUCCESS,
    STATUS_PENDING,
    STATUS_PROCESSING,
    STATUS_SUCCESS,
)
from queue_store import InMemoryQueueStore
from runner import process_single_job
from scheduler import find_next_available_slot, format_iso, is_job_due
from telegram_bot import AutoTubeTelegramBot, extract_mp4_metadata
from telegram_download import download_telegram_video
from telegram_report import (
    format_bulk_progress_report,
    format_live_status_report,
    format_upload_report,
)
from youtube_upload import YouTubeUploadError, title_from_filename, upload_to_youtube

IST = ZoneInfo("Asia/Kolkata")


class TestScheduler(unittest.TestCase):
    def test_next_slot_examples_asia_kolkata(self):
        # 08:00 AM -> 09:00 AM same day
        dt_08 = datetime(2026, 12, 17, 8, 0, tzinfo=IST)
        self.assertEqual(
            find_next_available_slot(reference_time=dt_08),
            datetime(2026, 12, 17, 9, 0, tzinfo=IST),
        )
        # 10:00 AM -> 01:00 PM same day
        dt_10 = datetime(2026, 12, 17, 10, 0, tzinfo=IST)
        self.assertEqual(
            find_next_available_slot(reference_time=dt_10),
            datetime(2026, 12, 17, 13, 0, tzinfo=IST),
        )
        # 02:00 PM -> 03:00 PM same day
        dt_14 = datetime(2026, 12, 17, 14, 0, tzinfo=IST)
        self.assertEqual(
            find_next_available_slot(reference_time=dt_14),
            datetime(2026, 12, 17, 15, 0, tzinfo=IST),
        )
        # 04:00 PM -> 06:00 PM same day
        dt_16 = datetime(2026, 12, 17, 16, 0, tzinfo=IST)
        self.assertEqual(
            find_next_available_slot(reference_time=dt_16),
            datetime(2026, 12, 17, 18, 0, tzinfo=IST),
        )
        # After 06:00 PM -> next day 09:00 AM
        dt_19 = datetime(2026, 12, 17, 19, 0, tzinfo=IST)
        self.assertEqual(
            find_next_available_slot(reference_time=dt_19),
            datetime(2026, 12, 18, 9, 0, tzinfo=IST),
        )

    def test_slot_collision_prevention(self):
        ref = datetime(2026, 12, 17, 8, 0, tzinfo=IST)
        occupied = [
            format_iso(datetime(2026, 12, 17, 9, 0, tzinfo=IST)),
            format_iso(datetime(2026, 12, 17, 13, 0, tzinfo=IST)),
        ]
        slot = find_next_available_slot(reference_time=ref, occupied_iso_times=occupied)
        self.assertEqual(slot, datetime(2026, 12, 17, 15, 0, tzinfo=IST))

    def test_continuous_queue_mode(self):
        ref = datetime(2026, 12, 17, 10, 0, 0, tzinfo=IST)
        slot1 = find_next_available_slot(
            reference_time=ref,
            queue_mode="continuous",
            continuous_delay_seconds=90,
        )
        self.assertEqual(slot1, ref)
        slot2 = find_next_available_slot(
            reference_time=ref,
            occupied_iso_times=[format_iso(slot1)],
            queue_mode="continuous",
            continuous_delay_seconds=90,
        )
        self.assertEqual(slot2, datetime(2026, 12, 17, 10, 1, 30, tzinfo=IST))

    def test_is_job_due(self):
        now = datetime(2026, 12, 17, 9, 5, tzinfo=IST)
        self.assertTrue(is_job_due(format_iso(datetime(2026, 12, 17, 9, 0, tzinfo=IST)), now=now))
        self.assertFalse(is_job_due(format_iso(datetime(2026, 12, 17, 13, 0, tzinfo=IST)), now=now))


class TestTelegramMetadata(unittest.TestCase):
    def test_extract_video_message(self):
        upd = {
            "update_id": 100,
            "message": {
                "message_id": 55,
                "date": 1765942200,
                "chat": {"id": -1001234567890, "type": "supergroup"},
                "caption": "Morning motivation clip",
                "video": {
                    "file_id": "BAACAgUAAxkBAAI",
                    "file_unique_id": "AgAD123",
                    "file_name": "Motivation_01.mp4",
                    "mime_type": "video/mp4",
                    "file_size": 15_000_000,
                },
            },
        }
        meta = extract_mp4_metadata(upd)
        self.assertIsNotNone(meta)
        self.assertEqual(meta["file_name"], "Motivation_01.mp4")
        self.assertEqual(meta["caption"], "Morning motivation clip")
        self.assertEqual(meta["media_kind"], "video")
        self.assertEqual(meta["chat_id"], "-1001234567890")
        self.assertEqual(meta["message_id"], "55")

    def test_extract_mp4_document_channel_post(self):
        upd = {
            "update_id": 101,
            "channel_post": {
                "message_id": 88,
                "date": 1765942200,
                "chat": {"id": -100999888777, "type": "channel"},
                "document": {
                    "file_id": "BQACAgUAAxkBAAI",
                    "file_unique_id": "AgAD999",
                    "file_name": "Documentary_036.mp4",
                    "mime_type": "video/mp4",
                    "file_size": 45_000_000,
                },
            },
        }
        meta = extract_mp4_metadata(upd)
        self.assertIsNotNone(meta)
        self.assertEqual(meta["media_kind"], "document")
        self.assertEqual(meta["file_name"], "Documentary_036.mp4")

    def test_reject_non_mp4_document(self):
        upd = {
            "update_id": 102,
            "message": {
                "message_id": 89,
                "chat": {"id": 12345},
                "document": {
                    "file_id": "DOC123",
                    "file_name": "notes.pdf",
                    "mime_type": "application/pdf",
                },
            },
        }
        self.assertIsNone(extract_mp4_metadata(upd))


class TestQueueManagerAndRunner(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryQueueStore()
        self.config = AppConfig(
            timezone="Asia/Kolkata",
            queue_mode="scheduled",
            schedule_slots=["09:00", "13:00", "15:00", "18:00"],
            max_retries=3,
            platforms={"youtube": True, "instagram": True, "facebook": True},
        )
        self.qm = QueueManager(self.store, self.config)

    def test_duplicate_prevention_and_bulk_ordering(self):
        base = datetime(2026, 12, 17, 8, 0, tzinfo=IST)
        job1, created1 = self.qm.enqueue_video("-1001", "10", "FILE_A", "v1.mp4", now=base)
        job1_dup, created_dup = self.qm.enqueue_video("-1001", "10", "FILE_A", "v1.mp4", now=base)
        job2, created2 = self.qm.enqueue_video("-1001", "11", "FILE_B", "v2.mp4", now=base)

        self.assertTrue(created1)
        self.assertFalse(created_dup)
        self.assertEqual(job1["job_id"], job1_dup["job_id"])
        self.assertTrue(created2)
        # Slots must not collide: 09:00 and 13:00
        self.assertIn("09:00:00", job1["scheduled_at"])
        self.assertIn("13:00:00", job2["scheduled_at"])

    def test_partial_success_and_safe_retry(self):
        base = datetime(2026, 12, 17, 8, 0, tzinfo=IST)
        job, _ = self.qm.enqueue_video("-1001", "20", "FILE_PARTIAL", "MyVideo.mp4", "Caption", now=base)
        claimed = self.qm.claim_job(job["job_id"], now=datetime(2026, 12, 17, 9, 1, tzinfo=IST))
        self.assertEqual(claimed["status"], STATUS_PROCESSING)

        with tempfile.TemporaryDirectory() as tmpdir:
            dummy_mp4 = Path(tmpdir) / "MyVideo.mp4"
            dummy_mp4.write_bytes(b"fake-mp4-bytes")

            sent_messages = []

            def fake_downloader(cfg, j):
                return dummy_mp4, "bot_api"

            def fake_yt(**kwargs):
                return {"status": PLATFORM_SUCCESS, "video_id": "yt123", "url": "https://youtu.be/yt123", "error": ""}

            def fake_ig(**kwargs):
                raise InstagramUploadError("Media hosting not configured")

            def fake_fb(**kwargs):
                return {"status": PLATFORM_SUCCESS, "video_id": "fb999", "url": "https://facebook.com/p/videos/fb999/", "error": ""}

            def fake_notify(token, chat_id, text):
                sent_messages.append(text)
                return True

            updated = process_single_job(
                config=self.config,
                qm=self.qm,
                job=claimed,
                downloader_fn=fake_downloader,
                youtube_fn=fake_yt,
                instagram_fn=fake_ig,
                facebook_fn=fake_fb,
                notify_fn=fake_notify,
            )

            self.assertEqual(updated["status"], STATUS_PARTIAL_SUCCESS)
            self.assertEqual(updated["youtube_status"], PLATFORM_SUCCESS)
            self.assertEqual(updated["instagram_status"], PLATFORM_FAILED)
            self.assertEqual(updated["facebook_status"], PLATFORM_SUCCESS)
            self.assertFalse(dummy_mp4.exists(), "Temporary MP4 must be deleted after publishing.")
            self.assertTrue(any("PARTIAL SUCCESS" in m for m in sent_messages))
            self.assertTrue(any("Media hosting not configured" in m for m in sent_messages))

        # Manual /retry should keep YouTube & Facebook as SUCCESS and reset only Instagram to PENDING
        requeued = self.qm.retry_failed_jobs(job_id=job["job_id"])
        self.assertEqual(len(requeued), 1)
        self.assertEqual(requeued[0]["status"], STATUS_PENDING)
        self.assertEqual(requeued[0]["youtube_status"], PLATFORM_SUCCESS)
        self.assertEqual(requeued[0]["facebook_status"], PLATFORM_SUCCESS)
        self.assertEqual(requeued[0]["instagram_status"], PLATFORM_PENDING)

    def test_auto_retry_on_total_failure_until_max_retries(self):
        base = datetime(2026, 12, 17, 8, 0, tzinfo=IST)
        self.config.max_retries = 2
        job, _ = self.qm.enqueue_video("-1001", "30", "FILE_FAIL", "fail.mp4", now=base)

        # Attempt 1 -> should schedule auto-retry (PENDING)
        claimed1 = self.qm.claim_job(job["job_id"])
        out1 = self.qm.record_job_outcome(
            job["job_id"],
            {
                "youtube": {"status": PLATFORM_FAILED, "error": "Timeout"},
                "instagram": {"status": PLATFORM_FAILED, "error": "Timeout"},
                "facebook": {"status": PLATFORM_FAILED, "error": "Timeout"},
            },
        )
        self.assertEqual(out1["status"], STATUS_PENDING)
        self.assertIn("Auto-retry 1/2", out1["error"])

        # Attempt 2 -> hits max_retries -> FAILED
        claimed2 = self.qm.claim_job(job["job_id"])
        out2 = self.qm.record_job_outcome(
            job["job_id"],
            {
                "youtube": {"status": PLATFORM_FAILED, "error": "Timeout"},
                "instagram": {"status": PLATFORM_FAILED, "error": "Timeout"},
                "facebook": {"status": PLATFORM_FAILED, "error": "Timeout"},
            },
        )
        self.assertEqual(out2["status"], STATUS_FAILED)

    def test_bot_commands_and_cancel_confirmation(self):
        bot = AutoTubeTelegramBot(self.config, self.qm)
        base = datetime(2026, 12, 17, 8, 0, tzinfo=IST)
        job, _ = self.qm.enqueue_video("-1001", "40", "FILE_CMD", "clip.mp4", now=base)

        self.assertIn("Welcome", bot.handle_command("-1001", "/start"))
        self.assertIn("/retry", bot.handle_command("-1001", "/help"))
        self.assertIn("Total Videos Received: 1", bot.handle_command("-1001", "/status"))
        self.assertIn("clip.mp4", bot.handle_command("-1001", "/queue"))

        # Pause & Resume
        self.assertIn("PAUSED", bot.handle_command("-1001", "/pause"))
        self.assertTrue(self.qm.is_paused())
        self.assertEqual(self.qm.get_due_jobs(now=datetime(2026, 12, 17, 10, 0, tzinfo=IST)), [])
        self.assertIn("RESUMED", bot.handle_command("-1001", "/resume"))
        self.assertFalse(self.qm.is_paused())

        # Cancel requires CONFIRM
        prompt = bot.handle_command("-1001", f"/cancel {job['job_id']}")
        self.assertIn("CONFIRM", prompt)
        self.assertEqual(self.qm.get_job(job["job_id"])["status"], STATUS_PENDING)

        confirmed = bot.handle_command("-1001", f"/cancel {job['job_id']} CONFIRM")
        self.assertIn("cancelled", confirmed.lower())
        self.assertEqual(self.qm.get_job(job["job_id"])["status"], STATUS_CANCELLED)


class TestDownloaderFallbackAndCredentials(unittest.TestCase):
    def test_bot_api_to_mtproto_fallback(self):
        cfg = AppConfig(telegram_bot_token="fake-token")
        job = {"job_id": "JOB-1", "chat_id": "-1001", "message_id": "55", "file_id": "BIG_FILE", "file_name": "big.mp4"}

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg.temp_download_dir = tmpdir
            expected_path = Path(tmpdir) / "JOB-1_big.mp4"

            def fake_bot_api(**kwargs):
                return None, "TOO_BIG"

            def fake_mtproto(config, chat_id, message_id, destination_path):
                destination_path.write_bytes(b"large-video-data")
                return destination_path

            out_path, method = download_telegram_video(
                cfg, job, bot_api_fn=fake_bot_api, mtproto_fn=fake_mtproto
            )
            self.assertEqual(method, "mtproto")
            self.assertEqual(out_path, expected_path)
            self.assertTrue(out_path.exists())

    def test_invalid_or_missing_credentials_raise_clear_errors(self):
        cfg = AppConfig()
        with tempfile.TemporaryDirectory() as tmpdir:
            mp4 = Path(tmpdir) / "test.mp4"
            mp4.write_bytes(b"mp4")

            with self.assertRaises(YouTubeUploadError):
                upload_to_youtube(cfg, mp4, "test.mp4")

            with self.assertRaises(InstagramUploadError):
                upload_to_instagram_reels(cfg, mp4)

            with self.assertRaises(FacebookUploadError):
                upload_to_facebook_page(cfg, mp4, "test.mp4")

            with self.assertRaises(MediaHostConfigError):
                create_media_host(cfg)

            with self.assertRaises(MTProtoDownloadError):
                download_large_video(cfg, "-1001", "10", Path(tmpdir) / "out.mp4")

    def test_title_generation_and_report_formatting(self):
        self.assertEqual(title_from_filename("Documentary_036-final.mp4"), "Documentary 036 final")
        cfg = AppConfig()
        store = InMemoryQueueStore()
        qm = QueueManager(store, cfg)
        stats = qm.get_stats()
        live = format_live_status_report(stats, cfg.timezone)
        self.assertIn("AUTOTUBE BULK UPLOAD STATUS", live)
        report = format_upload_report(
            {
                "job_id": "JOB-99",
                "file_name": "MyVideo.mp4",
                "youtube_status": "SUCCESS",
                "instagram_status": "SUCCESS",
                "facebook_status": "SUCCESS",
                "scheduled_at": "2026-12-17T09:00:00+05:30",
                "completed_at": "2026-12-17T09:02:00+05:30",
                "attempts": "1",
                "post_urls": json.dumps({"youtube": "https://youtu.be/xyz"}),
                "status": STATUS_SUCCESS,
                "error": "",
            },
            cfg,
        )
        self.assertIn("ALL PLATFORMS SUCCESS", report)
        self.assertIn("https://youtu.be/xyz", report)
        bulk = format_bulk_progress_report(
            {"file_name": "MyVideo.mp4", "post_urls": json.dumps({"youtube": "https://youtu.be/xyz"})},
            stats,
        )
        self.assertIn("VIDEO UPLOAD COMPLETED", bulk)


if __name__ == "__main__":
    unittest.main()
