"""Dual-mode Telegram video downloader (Bot API + automatic MTProto fallback).

Method A: Telegram Bot API getFile download (for files <= 20 MB).
Method B: Telethon MTProto user-session download (automatic fallback for files > 20 MB).

Preserves the original MP4 without any re-encoding or compression.
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Callable, Optional, Tuple

import requests

from config import AppConfig
from mtproto_downloader import MTProtoDownloadError, download_large_video

logger = logging.getLogger(__name__)

BOT_API_BASE = "https://api.telegram.org"


class TelegramDownloadError(RuntimeError):
    """Raised when both Bot API and MTProto download methods fail."""


def sanitize_filename(file_name: str, fallback_prefix: str = "video") -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", (file_name or "").strip()).strip("._")
    if not clean:
        clean = f"{fallback_prefix}.mp4"
    if not clean.lower().endswith(".mp4"):
        clean = f"{clean}.mp4"
    return clean


def cleanup_temp_file(file_path: Optional[Path]) -> None:
    """Safely delete a temporary video file after publishing and reporting."""
    if not file_path:
        return
    try:
        if file_path.exists():
            file_path.unlink()
            logger.info("Deleted temporary video file: %s", file_path)
    except OSError as exc:
        logger.warning("Failed to delete temporary file %s: %s", file_path, exc)


def _download_via_bot_api(
    bot_token: str,
    file_id: str,
    destination_path: Path,
    max_bytes: int,
    max_attempts: int = 3,
    timeout_seconds: int = 120,
) -> Tuple[Optional[Path], Optional[str]]:
    """Attempt Method A download via Telegram Bot API.

    Returns:
      (Path, None) on success.
      (None, "TOO_BIG") when file exceeds 20 MB Bot API limit -> triggers Method B fallback.
      Raises TelegramDownloadError on other persistent errors.
    """
    if not bot_token:
        raise TelegramDownloadError("TELEGRAM_BOT_TOKEN is not configured.")

    get_file_url = f"{BOT_API_BASE}/bot{bot_token}/getFile"
    last_err: Optional[Exception] = None

    for attempt in range(1, max_attempts + 1):
        try:
            resp = requests.get(get_file_url, params={"file_id": file_id}, timeout=30)
            payload = resp.json()
            if not payload.get("ok"):
                desc = str(payload.get("description", "Unknown Bot API error"))
                if "file is too big" in desc.lower():
                    logger.info("Bot API reported 'file is too big'; falling back to MTProto.")
                    return None, "TOO_BIG"
                raise TelegramDownloadError(f"Telegram getFile failed: {desc}")

            result = payload.get("result", {})
            file_size = int(result.get("file_size", 0) or 0)
            if file_size > max_bytes:
                logger.info(
                    "File size (%d bytes) exceeds Bot API limit (%d bytes); falling back to MTProto.",
                    file_size,
                    max_bytes,
                )
                return None, "TOO_BIG"

            file_path = result.get("file_path")
            if not file_path:
                raise TelegramDownloadError("Telegram getFile returned no file_path.")

            download_url = f"{BOT_API_BASE}/file/bot{bot_token}/{file_path}"
            destination_path.parent.mkdir(parents=True, exist_ok=True)

            with requests.get(download_url, stream=True, timeout=timeout_seconds) as dl_resp:
                dl_resp.raise_for_status()
                with destination_path.open("wb") as fh:
                    for chunk in dl_resp.iter_content(chunk_size=1024 * 256):
                        if chunk:
                            fh.write(chunk)

            if not destination_path.exists() or destination_path.stat().st_size == 0:
                raise TelegramDownloadError("Bot API downloaded an empty file.")

            return destination_path, None

        except TelegramDownloadError:
            raise
        except Exception as exc:
            last_err = exc
            logger.warning("Bot API download attempt %d/%d failed: %s", attempt, max_attempts, exc)
            cleanup_temp_file(destination_path)
            if attempt < max_attempts:
                time.sleep(3 * attempt)

    raise TelegramDownloadError(f"Bot API download failed after {max_attempts} attempts: {last_err}")


def download_telegram_video(
    config: AppConfig,
    job: dict,
    bot_api_fn: Callable = _download_via_bot_api,
    mtproto_fn: Callable = download_large_video,
) -> Tuple[Path, str]:
    """Download video for a queue job using Bot API first, then MTProto fallback.

    Returns (local_file_path, method_used) where method_used is 'bot_api' or 'mtproto'.
    """
    temp_dir = Path(config.temp_download_dir)
    temp_dir.mkdir(parents=True, exist_ok=True)

    safe_name = sanitize_filename(job.get("file_name", ""), fallback_prefix=job.get("job_id", "video"))
    dest_path = temp_dir / f"{job.get('job_id', 'job')}_{safe_name}"

    file_id = job.get("file_id", "")
    chat_id = job.get("chat_id", "")
    message_id = job.get("message_id", "")

    # Try Method A: Bot API
    if file_id and config.telegram_bot_token:
        try:
            downloaded_path, reason = bot_api_fn(
                bot_token=config.telegram_bot_token,
                file_id=file_id,
                destination_path=dest_path,
                max_bytes=config.telegram_bot_api_max_bytes,
            )
            if downloaded_path is not None:
                logger.info("Downloaded %s via Telegram Bot API.", downloaded_path.name)
                return downloaded_path, "bot_api"
            if reason == "TOO_BIG":
                logger.info("Switching to Method B (MTProto) for job %s.", job.get("job_id"))
        except TelegramDownloadError as exc:
            logger.warning("Bot API download error (%s); attempting MTProto fallback.", exc)
            if not (config.telegram_api_id and config.telegram_api_hash and config.telethon_session):
                raise

    # Method B: MTProto / Telethon fallback
    try:
        downloaded_path = mtproto_fn(
            config=config,
            chat_id=chat_id,
            message_id=message_id,
            destination_path=dest_path,
        )
        logger.info("Downloaded %s via Telethon MTProto.", downloaded_path.name)
        return downloaded_path, "mtproto"
    except MTProtoDownloadError as exc:
        raise TelegramDownloadError(str(exc)) from exc
