"""Timezone-aware slot scheduler for AutoTube MultiPlatform.

Supports:
- Default Asia/Kolkata timezone and daily publishing slots (09:00, 13:00, 15:00, 18:00).
- Collision-free slot assignment so two videos never get assigned the same slot.
- Both Scheduled Mode (daily slots) and Continuous Queue Mode (sequential with delay).
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Iterable, List, Optional, Sequence, Set
from zoneinfo import ZoneInfo


DEFAULT_SLOTS = ("09:00", "13:00", "15:00", "18:00")


def get_tz(timezone_name: str = "Asia/Kolkata") -> ZoneInfo:
    return ZoneInfo(timezone_name)


def now_in_tz(timezone_name: str = "Asia/Kolkata") -> datetime:
    return datetime.now(get_tz(timezone_name))


def parse_slot_times(slots: Sequence[str]) -> List[time]:
    parsed: List[time] = []
    for raw in slots:
        parts = raw.strip().split(":")
        if len(parts) != 2:
            raise ValueError(f"Invalid slot format '{raw}'. Expected HH:MM (24-hour).")
        hour, minute = int(parts[0]), int(parts[1])
        parsed.append(time(hour=hour, minute=minute))
    parsed.sort()
    if not parsed:
        raise ValueError("At least one publishing slot must be configured.")
    return parsed


def parse_iso_datetime(value: str, timezone_name: str = "Asia/Kolkata") -> Optional[datetime]:
    if not value or not value.strip():
        return None
    dt = datetime.fromisoformat(value.strip())
    tz = get_tz(timezone_name)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def format_iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def format_human_time(dt_or_iso: datetime | str, timezone_name: str = "Asia/Kolkata") -> str:
    if isinstance(dt_or_iso, str):
        dt = parse_iso_datetime(dt_or_iso, timezone_name)
        if dt is None:
            return "N/A"
    else:
        dt = dt_or_iso.astimezone(get_tz(timezone_name))
    return dt.strftime("%I:%M %p (%d %b %Y)")


def _normalize_occupied_slots(
    occupied_iso_times: Iterable[str],
    timezone_name: str,
) -> Set[datetime]:
    occupied: Set[datetime] = set()
    for raw in occupied_iso_times:
        dt = parse_iso_datetime(raw, timezone_name)
        if dt is not None:
            # Normalize to minute precision for slot matching
            occupied.add(dt.replace(second=0, microsecond=0))
    return occupied


def find_next_available_slot(
    reference_time: Optional[datetime] = None,
    occupied_iso_times: Iterable[str] = (),
    slots: Sequence[str] = DEFAULT_SLOTS,
    timezone_name: str = "Asia/Kolkata",
    queue_mode: str = "scheduled",
    continuous_delay_seconds: int = 60,
) -> datetime:
    """Compute the next available publishing datetime in the configured timezone.

    In 'scheduled' mode:
      - Evaluates daily slots (e.g., 09:00, 13:00, 15:00, 18:00).
      - Finds the earliest slot strictly after `reference_time` that is not already occupied.
      - Never assigns two videos to the exact same slot.

    In 'continuous' mode:
      - Schedules immediately after `reference_time` or `continuous_delay_seconds` after
        the latest occupied slot, preserving order and rate limits.
    """
    tz = get_tz(timezone_name)
    ref = reference_time.astimezone(tz) if reference_time else now_in_tz(timezone_name)

    if queue_mode == "continuous":
        latest_occupied: Optional[datetime] = None
        for raw in occupied_iso_times:
            dt = parse_iso_datetime(raw, timezone_name)
            if dt is not None and (latest_occupied is None or dt > latest_occupied):
                latest_occupied = dt
        if latest_occupied is not None and latest_occupied >= ref:
            return (latest_occupied + timedelta(seconds=max(1, continuous_delay_seconds))).replace(
                microsecond=0
            )
        return ref.replace(microsecond=0)

    slot_times = parse_slot_times(slots)
    occupied = _normalize_occupied_slots(occupied_iso_times, timezone_name)

    day_offset = 0
    # Search up to 365 days ahead (sufficient for thousands of queued videos)
    while day_offset < 3650:
        candidate_date = (ref + timedelta(days=day_offset)).date()
        for slot_t in slot_times:
            candidate_dt = datetime(
                year=candidate_date.year,
                month=candidate_date.month,
                day=candidate_date.day,
                hour=slot_t.hour,
                minute=slot_t.minute,
                second=0,
                tzinfo=tz,
            )
            if candidate_dt <= ref:
                continue
            if candidate_dt in occupied:
                continue
            return candidate_dt
        day_offset += 1

    raise RuntimeError("Could not find an available publishing slot within 10 years.")


def is_job_due(
    scheduled_at_iso: str,
    now: Optional[datetime] = None,
    timezone_name: str = "Asia/Kolkata",
) -> bool:
    """Return True if the job's scheduled_at timestamp is <= now."""
    scheduled_dt = parse_iso_datetime(scheduled_at_iso, timezone_name)
    if scheduled_dt is None:
        return True
    current = now.astimezone(get_tz(timezone_name)) if now else now_in_tz(timezone_name)
    return scheduled_dt <= current
