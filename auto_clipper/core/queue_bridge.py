"""Bridge between Auto Clipper (Telegram delivery) and root autotube-multiplatform queue.json.

Reuses the exact same 3-daily-slot IST scheduling format (09:00, 15:00, 18:00) and
queue.json schema as channel1/channel2/channel3 so parse_and_upload.py, /status, /schedule,
and Jarvis analytics all work seamlessly for channel4 (@RealMindsetWithMe).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from config import BASE_DIR

logger = logging.getLogger("auto_clipper.queue_bridge")

IST = timezone(timedelta(hours=5, minutes=30))
REPO_ROOT = BASE_DIR.parent
DEFAULT_QUEUE_FILE = REPO_ROOT / "queue.json"
DEFAULT_SLOTS = ((9, 0), (15, 0), (18, 0))


def _now_ist_str() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def _parse_slots_ist() -> list[tuple[int, int]]:
    raw = (os.environ.get("SCHEDULE_SLOTS_IST") or "").strip()
    if not raw:
        return list(DEFAULT_SLOTS)
    parsed: list[tuple[int, int]] = []
    for item in raw.split(","):
        m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", item)
        if m:
            hh, mm = int(m.group(1)), int(m.group(2))
            if 0 <= hh <= 23 and 0 <= mm <= 59:
                parsed.append((hh, mm))
    return sorted(set(parsed)) if parsed else list(DEFAULT_SLOTS)


def _parse_ist_dt(val: str) -> datetime | None:
    s = (val or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def load_root_queue(queue_file: Path = DEFAULT_QUEUE_FILE) -> dict[str, Any]:
    if not queue_file.exists():
        return {"videos": []}
    try:
        data = json.loads(queue_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("videos"), list):
            return data
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to read %s (%s); starting fresh dict.", queue_file, exc)
    return {"videos": []}


def save_root_queue(queue_data: dict[str, Any], queue_file: Path = DEFAULT_QUEUE_FILE) -> None:
    queue_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = queue_file.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(queue_data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, queue_file)


def count_ready_for_channel(channel_id: str = "channel4", queue_file: Path = DEFAULT_QUEUE_FILE) -> int:
    """Count un-uploaded 'ready' (or 'uploading') jobs queued for channel_id."""
    data = load_root_queue(queue_file)
    total = 0
    for item in data.get("videos") or []:
        cid = str(item.get("channel_id") or "channel1").strip()
        if cid == channel_id and item.get("status") in ("ready", "uploading"):
            total += 1
    return total


def count_created_today_for_channel(
    channel_id: str = "channel4",
    queue_file: Path = DEFAULT_QUEUE_FILE,
    now_dt: datetime | None = None,
) -> int:
    """Count auto_clipper clips created today (IST) for channel_id."""
    today_prefix = (now_dt or datetime.now(IST)).strftime("%Y-%m-%d")
    data = load_root_queue(queue_file)
    total = 0
    for item in data.get("videos") or []:
        cid = str(item.get("channel_id") or "channel1").strip()
        if cid != channel_id:
            continue
        if item.get("source") != "auto_clipper":
            continue
        created = str(item.get("created_at") or "").strip()
        if created.startswith(today_prefix):
            total += 1
    return total


def get_channel_schedule_stats(
    channel_id: str = "channel4",
    queue_file: Path = DEFAULT_QUEUE_FILE,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Return full scheduling backlog & runway stats for Telegram status reporting."""
    data = load_root_queue(queue_file)
    slots_per_day = max(1, len(_parse_slots_ist()))
    ready_items: list[dict[str, Any]] = []
    uploaded_count = 0
    failed_count = 0

    for item in data.get("videos") or []:
        cid = str(item.get("channel_id") or "channel1").strip()
        if cid != channel_id:
            continue
        status = str(item.get("status") or "").lower()
        if status in ("ready", "uploading"):
            ready_items.append(item)
        elif status == "uploaded":
            uploaded_count += 1
        elif status in ("failed", "upload_uncertain"):
            failed_count += 1

    sched_list = sorted(
        [str(x.get("scheduled_at") or "").strip() for x in ready_items if str(x.get("scheduled_at") or "").strip()]
    )
    ready_count = len(ready_items)
    runway_days = round(ready_count / slots_per_day, 1) if ready_count else 0.0

    return {
        "channel_id": channel_id,
        "ready_count": ready_count,
        "uploaded_count": uploaded_count,
        "failed_count": failed_count,
        "created_today": count_created_today_for_channel(channel_id, queue_file=queue_file, now_dt=now_dt),
        "first_scheduled_at": sched_list[0] if sched_list else "",
        "last_scheduled_at": sched_list[-1] if sched_list else "",
        "slots_per_day": slots_per_day,
        "slots_display": ", ".join(f"{h:02d}:{m:02d}" for h, m in _parse_slots_ist()),
        "runway_days": runway_days,
    }


def compute_next_slot_ist(
    queue_data: dict[str, Any],
    channel_id: str = "channel4",
    now_dt: datetime | None = None,
    min_lead_minutes: int = 5,
) -> str:
    """Return next free IST upload slot ('YYYY-MM-DD HH:MM:SS') matching 09:00, 15:00, 18:00."""
    slots = _parse_slots_ist()
    now_dt = now_dt or datetime.now(IST)
    earliest = now_dt + timedelta(minutes=min_lead_minutes)

    taken: set[str] = set()
    for item in queue_data.get("videos") or []:
        cid = str(item.get("channel_id") or "channel1").strip()
        if cid != channel_id or item.get("status") not in ("ready", "uploading"):
            continue
        sched = str(item.get("scheduled_at") or "").strip()
        dt = _parse_ist_dt(sched)
        if dt and dt >= earliest:
            taken.add(dt.strftime("%Y-%m-%d %H:%M"))

    for day_offset in range(0, 400):
        base_date = (now_dt + timedelta(days=day_offset)).date()
        for hh, mm in slots:
            cand = datetime(base_date.year, base_date.month, base_date.day, hh, mm, 0, tzinfo=IST)
            if cand < earliest:
                continue
            key = cand.strftime("%Y-%m-%d %H:%M")
            if key not in taken:
                return cand.strftime("%Y-%m-%d %H:%M:%S")

    return (now_dt + timedelta(days=1)).strftime("%Y-%m-%d 09:00:00")


def enqueue_clip_for_youtube(
    *,
    channel_id: str,
    chat_id: str,
    message_id: str,
    file_id: str,
    file_unique_id: str,
    file_name: str,
    title: str,
    description: str,
    tags: list[str],
    visibility: str = "public",
    source_video_id: str = "",
    source_url: str = "",
    style_used: str = "",
    hook_score: float = 0.0,
    queue_file: Path = DEFAULT_QUEUE_FILE,
) -> tuple[str, str]:
    """Append a delivered Telegram clip directly to root queue.json as a scheduled 'ready' job.

    Returns: (job_id, scheduled_at_ist)
    """
    if not file_id:
        raise ValueError("Cannot enqueue clip without Telegram file_id.")

    queue_data = load_root_queue(queue_file)
    raw_key = f"{channel_id}:{chat_id}:{message_id}:{file_id}"
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:12].upper()
    job_id = f"AT-{digest}"
    scheduled_at = compute_next_slot_ist(queue_data, channel_id=channel_id)
    now_str = _now_ist_str()

    entry: dict[str, Any] = {
        "job_id": job_id,
        "id": job_id,
        "channel_id": channel_id,
        "chat_id": str(chat_id),
        "message_id": str(message_id),
        "file_id": str(file_id),
        "file_unique_id": str(file_unique_id or ""),
        "file_name": file_name,
        "caption": f"Title: {title}\nDescription: {description}",
        "title": title,
        "description": description,
        "tags": tags,
        "visibility": visibility or "public",
        "status": "ready",
        "metadata_received": True,
        "scheduled_at": scheduled_at,
        "source": "auto_clipper",
        "source_video_id": source_video_id,
        "source_url": source_url,
        "style_used": style_used,
        "hook_score": round(float(hook_score), 1),
        "youtube_video_id": "",
        "youtube_url": "",
        "error": "",
        "created_at": now_str,
        "updated_at": now_str,
    }
    queue_data["videos"].append(entry)
    save_root_queue(queue_data, queue_file)
    logger.info("Enqueued %s for %s at %s IST (%s)", job_id, channel_id, scheduled_at, title[:55])
    return job_id, scheduled_at
