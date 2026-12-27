"""Direct Telegram Group delivery via Bot API (sendVideo + summaries + alerts)."""

from __future__ import annotations

import html
import logging
import time
from pathlib import Path
from typing import Any

from config import Settings
from core.viral_scorer import ViralClip

logger = logging.getLogger("auto_clipper.telegram")

TELEGRAM_API_BASE = "https://api.telegram.org/bot{token}/{method}"
TELEGRAM_CAPTION_LIMIT = 1024
TELEGRAM_MESSAGE_LIMIT = 4096


def format_clip_caption(
    clip: ViralClip,
    channel_name: str,
    source_url: str,
    style_id: str | None = None,
    title_override: str | None = None,
    description_override: str | None = None,
    hashtags_override: list[str] | None = None,
    channel_handle: str | None = None,
    scheduled_at_hint: str | None = None,
) -> str:
    """Format a rich Telegram HTML caption (English title, style, description, hashtags, credit, slot)."""
    from core.captions import transliterate_to_hinglish

    title_clean = transliterate_to_hinglish((title_override or clip.title).strip())
    desc_clean = transliterate_to_hinglish((description_override or clip.description or clip.hook_line or "").strip())
    if len(desc_clean) > 220:
        desc_clean = desc_clean[:217].rsplit(" ", 1)[0] + "..."

    title_html = html.escape(title_clean)
    desc_html = html.escape(desc_clean)
    score_int = int(round(clip.score))
    tags_list = hashtags_override if hashtags_override is not None else clip.hashtags
    hashtags_str = html.escape(" ".join(tags_list[:9]))
    channel_html = html.escape(channel_name.strip())
    url_html = html.escape(source_url.strip(), quote=True)

    parts = [f"<b>{title_html}</b>"]
    if style_id:
        from core.style_engine import get_style_info
        s_info = get_style_info(style_id)
        style_badge = f"{s_info.get('code', '')} — {style_id}".strip(" —")
        meta_line = f"Style: <b>{html.escape(style_badge)}</b> | Score: <b>{score_int}/100</b>"
    else:
        meta_line = f"Hook Score: <b>{score_int}/100</b>"
    if channel_handle:
        meta_line += f" | Channel: <b>{html.escape(channel_handle)}</b>"
    parts.append(meta_line)
    if scheduled_at_hint:
        parts.append(f"Queue Slot: <b>{html.escape(scheduled_at_hint[:16])} IST</b>")
    if desc_html:
        parts.append(f"<i>{desc_html}</i>")
    if hashtags_str:
        parts.append(hashtags_str)
    parts.append(f"Credit: {channel_html} — {url_html}")

    caption = "\n\n".join(parts)
    if len(caption) > TELEGRAM_CAPTION_LIMIT:
        caption = caption[: TELEGRAM_CAPTION_LIMIT - 3] + "..."
    return caption


def _post_with_retries(
    url: str,
    data: dict[str, Any],
    files_factory: Any = None,
    timeout: int = 180,
    max_retries: int = 3,
) -> dict[str, Any]:
    """POST to Telegram Bot API with retry + HTTP 429 flood-control handling."""
    import requests

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        files = files_factory() if files_factory is not None else None
        try:
            resp = requests.post(url, data=data, files=files, timeout=timeout)
            if resp.status_code == 429:
                retry_after = 5
                try:
                    retry_after = int(resp.json().get("parameters", {}).get("retry_after", 5))
                except Exception:
                    pass
                logger.warning("Telegram rate limit (429). Sleeping %ds...", retry_after)
                time.sleep(min(retry_after + 1, 60))
                continue

            payload = resp.json()
            if resp.ok and payload.get("ok"):
                return payload

            description = payload.get("description", resp.text[:300])
            # Retry HTML entity parse errors once as plain text outside or raise
            if resp.status_code == 400 and "can't parse entities" in str(description).lower():
                raise ValueError(f"Telegram HTML parse error: {description}")
            raise RuntimeError(f"Telegram API error ({resp.status_code}): {description}")
        except ValueError:
            raise
        except Exception as exc:
            last_error = exc
            logger.warning("Telegram request attempt %d/%d failed: %s", attempt, max_retries, exc)
            if attempt < max_retries:
                time.sleep(min(15, 2 ** attempt))
        finally:
            if files:
                for file_obj in files.values():
                    try:
                        if hasattr(file_obj, "close"):
                            file_obj.close()
                    except Exception:
                        pass

    raise RuntimeError(f"Telegram API failed after {max_retries} attempts: {last_error}")


def send_message(
    text: str,
    settings: Settings,
    chat_id: str | None = None,
    parse_mode: str = "HTML",
    disable_web_page_preview: bool = True,
) -> bool:
    """Send a text alert or status summary to the target Telegram Group."""
    target_chat = str(chat_id or settings.telegram_chat_id).strip()
    token = settings.telegram_bot_token.strip()
    if not token or not target_chat:
        logger.warning("Skipping Telegram message (credentials not configured).")
        return False

    url = TELEGRAM_API_BASE.format(token=token, method="sendMessage")
    truncated = text[:TELEGRAM_MESSAGE_LIMIT]
    data: dict[str, Any] = {
        "chat_id": target_chat,
        "text": truncated,
        "disable_web_page_preview": disable_web_page_preview,
    }
    if parse_mode:
        data["parse_mode"] = parse_mode

    try:
        _post_with_retries(url, data=data, timeout=30, max_retries=settings.max_retries)
        return True
    except ValueError:
        # Fallback to plain text if HTML escaping ever conflicts
        data.pop("parse_mode", None)
        try:
            _post_with_retries(url, data=data, timeout=30, max_retries=2)
            return True
        except Exception as exc:
            logger.error("Telegram plain-text fallback send failed: %s", exc)
            return False
    except Exception as exc:
        logger.error("Failed to send Telegram message: %s", exc)
        return False


def send_video_to_group(
    video_path: Path,
    caption: str,
    duration: float,
    settings: Settings,
    chat_id: str | None = None,
) -> dict[str, Any]:
    """Upload a finished vertical MP4 clip straight to the Telegram Group and return file metadata."""
    if not video_path.exists():
        raise FileNotFoundError(f"Clip file does not exist: {video_path}")

    size_mb = video_path.stat().st_size / (1024 * 1024)
    if size_mb > 49.5:
        raise RuntimeError(
            f"Clip {video_path.name} is {size_mb:.2f} MB, exceeding Telegram Bot API's 50 MB upload cap."
        )

    target_chat = str(chat_id or settings.telegram_chat_id).strip()
    token = settings.telegram_bot_token.strip()
    url = TELEGRAM_API_BASE.format(token=token, method="sendVideo")

    data: dict[str, Any] = {
        "chat_id": target_chat,
        "caption": caption[:TELEGRAM_CAPTION_LIMIT],
        "parse_mode": "HTML",
        "supports_streaming": "true",
        "width": str(settings.output_width),
        "height": str(settings.output_height),
        "duration": str(max(1, int(round(duration)))),
    }

    logger.info("Sending %s (%.2f MB, %ds) to Telegram Group %s...", video_path.name, size_mb, int(round(duration)), target_chat)

    try:
        resp = _post_with_retries(
            url,
            data=data,
            files_factory=lambda: {"video": open(video_path, "rb")},
            timeout=240,
            max_retries=settings.max_retries,
        )
    except ValueError:
        data.pop("parse_mode", None)
        resp = _post_with_retries(
            url,
            data=data,
            files_factory=lambda: {"video": open(video_path, "rb")},
            timeout=240,
            max_retries=2,
        )

    result_msg = (resp or {}).get("result") or {}
    video_obj = result_msg.get("video") or result_msg.get("document") or {}
    logger.info("Delivered %s to Telegram Group %s.", video_path.name, target_chat)
    return {
        "ok": True,
        "chat_id": str((result_msg.get("chat") or {}).get("id") or target_chat),
        "message_id": str(result_msg.get("message_id") or ""),
        "file_id": str(video_obj.get("file_id") or ""),
        "file_unique_id": str(video_obj.get("file_unique_id") or ""),
    }


def send_completion_summary(
    video_title: str,
    channel_name: str,
    source_url: str,
    clips_sent: int,
    total_requested: int,
    settings: Settings,
    chat_id: str | None = None,
) -> bool:
    """Send a brief summary message after finishing a video."""
    msg = (
        f"<b>Batch Complete</b>\n"
        f"Source: {html.escape(video_title)}\n"
        f"Channel: {html.escape(channel_name)}\n"
        f"Clips Delivered: <b>{clips_sent}/{total_requested}</b>\n"
        f"Link: {html.escape(source_url)}"
    )
    return send_message(msg, settings=settings, chat_id=chat_id)


def send_error_alert(
    context: str,
    error_message: str,
    settings: Settings,
    chat_id: str | None = None,
) -> bool:
    """Send a clean error alert to the Telegram Group when a video fails."""
    msg = (
        f"<b>Auto Clipper Alert</b>\n"
        f"Context: {html.escape(context)}\n"
        f"Error: <code>{html.escape(error_message[:600])}</code>"
    )
    return send_message(msg, settings=settings, chat_id=chat_id)
