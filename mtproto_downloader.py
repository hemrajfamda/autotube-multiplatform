"""Method B: Large video downloader using Telegram MTProto (Telethon StringSession).

Used automatically when a Telegram video exceeds the 20 MB Bot API getFile limit
or when Bot API returns a size-limit error. Preserves the original MP4 untouched
(no re-encoding or compression).
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Optional

from config import AppConfig

logger = logging.getLogger(__name__)


class MTProtoDownloadError(RuntimeError):
    """Raised when Telethon MTProto download fails or credentials are missing."""


def _parse_chat_peer(chat_id: str | int) -> int | str:
    s = str(chat_id).strip()
    if s.lstrip("-").isdigit():
        return int(s)
    return s


async def _download_via_telethon_async(
    api_id: int,
    api_hash: str,
    session_string: str,
    chat_id: str | int,
    message_id: int,
    destination_path: Path,
) -> Path:
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    destination_path.parent.mkdir(parents=True, exist_ok=True)
    peer = _parse_chat_peer(chat_id)

    client = TelegramClient(StringSession(session_string), api_id, api_hash)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise MTProtoDownloadError(
                "TELETHON_SESSION is not authorized or has expired. "
                "Regenerate it using scripts/generate_telethon_session.py."
            )

        entity = await client.get_entity(peer)
        message = await client.get_messages(entity, ids=int(message_id))
        if message is None or not message.media:
            raise MTProtoDownloadError(
                f"Message {message_id} in chat {chat_id} was not found or has no media."
            )

        last_pct = {"val": -1}

        def _progress(received: int, total: int) -> None:
            if total > 0:
                pct = int((received / total) * 100)
                if pct >= last_pct["val"] + 20:
                    last_pct["val"] = pct
                    logger.info("MTProto download progress: %d%% (%d/%d bytes)", pct, received, total)

        downloaded = await client.download_media(
            message,
            file=str(destination_path),
            progress_callback=_progress,
        )
        if not downloaded:
            raise MTProtoDownloadError("Telethon download_media returned empty result.")

        out_path = Path(downloaded)
        if not out_path.exists() or out_path.stat().st_size == 0:
            raise MTProtoDownloadError(f"Downloaded file is missing or empty: {out_path}")

        return out_path
    finally:
        await client.disconnect()


def download_large_video(
    config: AppConfig,
    chat_id: str | int,
    message_id: str | int,
    destination_path: Path,
    max_attempts: int = 3,
    retry_delay_seconds: int = 5,
) -> Path:
    """Download a Telegram video via MTProto (Telethon) with retry logic."""
    if not config.telegram_api_id or not config.telegram_api_hash or not config.telethon_session:
        raise MTProtoDownloadError(
            "MTProto fallback requires TELEGRAM_API_ID, TELEGRAM_API_HASH, and TELETHON_SESSION "
            "environment variables. Video exceeds the 20 MB Telegram Bot API download limit."
        )

    try:
        api_id = int(config.telegram_api_id)
    except ValueError as exc:
        raise MTProtoDownloadError("TELEGRAM_API_ID must be a numeric integer.") from exc

    msg_id = int(message_id)
    last_error: Optional[Exception] = None

    for attempt in range(1, max_attempts + 1):
        try:
            logger.info(
                "Starting MTProto download (attempt %d/%d) for chat=%s msg=%s",
                attempt,
                max_attempts,
                chat_id,
                msg_id,
            )
            return asyncio.run(
                _download_via_telethon_async(
                    api_id=api_id,
                    api_hash=config.telegram_api_hash,
                    session_string=config.telethon_session,
                    chat_id=chat_id,
                    message_id=msg_id,
                    destination_path=destination_path,
                )
            )
        except Exception as exc:
            last_error = exc
            logger.warning("MTProto download attempt %d failed: %s", attempt, exc)
            if destination_path.exists():
                try:
                    destination_path.unlink()
                except OSError:
                    pass
            if attempt < max_attempts:
                time.sleep(retry_delay_seconds * attempt)

    raise MTProtoDownloadError(f"MTProto download failed after {max_attempts} attempts: {last_error}")
