"""Zero-API-key YouTube auto-discovery using yt-dlp search."""

from __future__ import annotations

import logging
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from config import Settings, get_processed_ids

logger = logging.getLogger("auto_clipper.discover")


@dataclass
class DiscoveredVideo:
    """Metadata for a discovered long-form candidate video."""

    video_id: str
    url: str
    title: str
    channel_name: str
    duration: int
    view_count: int = 0
    like_count: int = 0
    upload_date: str = ""
    query: str = ""
    rank_score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _parse_upload_age_days(upload_date: str | None) -> float:
    """Convert yt-dlp YYYYMMDD upload_date to age in days."""
    if not upload_date or len(upload_date) != 8:
        return 365.0
    try:
        dt = datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0
        return max(age, 0.5)
    except ValueError:
        return 365.0


def compute_rank_score(
    view_count: int,
    like_count: int,
    upload_date: str | None,
) -> float:
    """Rank candidate videos by views (0-45) + like ratio (0-30) + recency (0-25)."""
    views = max(int(view_count or 0), 0)
    likes = max(int(like_count or 0), 0)

    # Views component: log10 scale (1k -> ~19, 100k -> ~32, 1M -> ~39, 10M -> 45)
    if views > 0:
        views_score = min(45.0, max(0.0, (math.log10(views) / 7.0) * 45.0))
    else:
        views_score = 0.0

    # Like ratio component: 5%+ like-to-view ratio hits near full score
    if views >= 100 and likes > 0:
        like_ratio = min(likes / views, 0.12)
        like_score = min(30.0, (like_ratio / 0.06) * 30.0)
    elif likes > 0:
        like_score = 10.0
    else:
        # Neutral baseline when YouTube hides like counts
        like_score = 8.0

    # Recency component: smooth decay favoring recent uploads without ignoring evergreen hits
    age_days = _parse_upload_age_days(upload_date)
    recency_score = 25.0 * math.exp(-age_days / 180.0)

    return round(views_score + like_score + recency_score, 2)


def filter_and_rank_candidates(
    candidates: list[dict[str, Any]],
    processed_ids: set[str],
    min_duration_sec: int,
    max_duration_sec: int,
    limit: int,
) -> list[DiscoveredVideo]:
    """Filter raw metadata entries, score them, and ensure one video per channel."""
    seen_ids: set[str] = set()
    scored: list[DiscoveredVideo] = []

    for entry in candidates:
        if not entry:
            continue
        vid = str(entry.get("id") or "").strip()
        if not vid or vid in seen_ids or vid in processed_ids:
            continue
        seen_ids.add(vid)

        if entry.get("is_live") or entry.get("live_status") in {"is_live", "is_upcoming"}:
            logger.debug("Skipping live/upcoming video: %s", vid)
            continue

        duration = int(entry.get("duration") or 0)
        if duration < min_duration_sec or duration > max_duration_sec:
            logger.debug("Skipping %s due to duration=%ss (bounds %s-%s)", vid, duration, min_duration_sec, max_duration_sec)
            continue

        title = str(entry.get("title") or "").strip()
        channel_name = str(
            entry.get("channel") or entry.get("uploader") or entry.get("uploader_id") or "Unknown Creator"
        ).strip()
        url = str(entry.get("webpage_url") or entry.get("url") or f"https://www.youtube.com/watch?v={vid}").strip()
        if not url.startswith("http"):
            url = f"https://www.youtube.com/watch?v={vid}"

        views = int(entry.get("view_count") or 0)
        likes = int(entry.get("like_count") or 0)
        upload_date = str(entry.get("upload_date") or "").strip()
        query = str(entry.get("_source_query") or "").strip()

        rank_score = compute_rank_score(views, likes, upload_date)
        scored.append(
            DiscoveredVideo(
                video_id=vid,
                url=url,
                title=title or f"Video {vid}",
                channel_name=channel_name,
                duration=duration,
                view_count=views,
                like_count=likes,
                upload_date=upload_date,
                query=query,
                rank_score=rank_score,
            )
        )

    scored.sort(key=lambda item: (item.rank_score, item.view_count), reverse=True)

    # Avoid picking two videos from the same channel in a single run
    selected: list[DiscoveredVideo] = []
    used_channels: set[str] = set()
    for item in scored:
        channel_key = item.channel_name.lower()
        if channel_key in used_channels:
            logger.debug("Skipping duplicate channel '%s' for video %s", item.channel_name, item.video_id)
            continue
        used_channels.add(channel_key)
        selected.append(item)
        if len(selected) >= limit:
            break

    return selected


def discover_videos(settings: Settings, count: int | None = None) -> list[DiscoveredVideo]:
    """Search YouTube via yt-dlp (zero API keys) and return top-ranked long-form videos."""
    try:
        import yt_dlp
    except ImportError as exc:
        raise RuntimeError("yt-dlp is not installed. Run `pip install -r requirements.txt`.") from exc

    target_count = count if count is not None else settings.daily_video_count
    min_sec = settings.min_video_minutes * 60
    max_sec = settings.max_video_minutes * 60
    processed_ids = get_processed_ids(settings.processed_state_file)

    logger.info(
        "Starting zero-API-key discovery across %d queries (target=%d videos, duration=%d-%d min, %d already processed)",
        len(settings.niche_queries),
        target_count,
        settings.min_video_minutes,
        settings.max_video_minutes,
        len(processed_ids),
    )

    # Step 1: Fast flat search to collect candidate IDs and rough durations/views
    flat_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "ignoreerrors": True,
        "noplaylist": True,
    }

    flat_candidates: dict[str, dict[str, Any]] = {}
    with yt_dlp.YoutubeDL(flat_opts) as ydl:
        for query in settings.niche_queries:
            search_spec = f"ytsearch{settings.discover_search_limit}:{query}"
            logger.info("Searching: %s", search_spec)
            try:
                info = ydl.extract_info(search_spec, download=False)
            except Exception as exc:
                logger.warning("Search failed for query '%s': %s", query, exc)
                continue

            entries = (info or {}).get("entries") or []
            for entry in entries:
                if not entry:
                    continue
                vid = str(entry.get("id") or "").strip()
                if not vid or vid in processed_ids or vid in flat_candidates:
                    continue
                duration = entry.get("duration")
                if duration is not None:
                    try:
                        dur_int = int(duration)
                    except (TypeError, ValueError):
                        dur_int = 0
                    if dur_int and (dur_int < min_sec or dur_int > max_sec):
                        continue
                entry["_source_query"] = query
                flat_candidates[vid] = entry

    if not flat_candidates:
        logger.warning("No new candidate videos matched search queries and duration filters.")
        return []

    # Pre-sort by rough view count so we only fetch full metadata (extract_flat=False) on top candidates
    pre_filtered = sorted(
        flat_candidates.values(),
        key=lambda e: int(e.get("view_count") or 0),
        reverse=True,
    )
    max_deep_inspect = max(target_count * 6, 12)
    shortlist = pre_filtered[:max_deep_inspect]

    logger.info("Fetching full metadata for %d shortlisted candidates...", len(shortlist))

    # Step 2: Full metadata extraction (extract_flat=False) on top filtered items
    full_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": False,
        "skip_download": True,
        "ignoreerrors": True,
        "noplaylist": True,
    }

    enriched: list[dict[str, Any]] = []
    with yt_dlp.YoutubeDL(full_opts) as ydl:
        for item in shortlist:
            vid = str(item.get("id") or "").strip()
            video_url = str(item.get("url") or f"https://www.youtube.com/watch?v={vid}")
            if not video_url.startswith("http"):
                video_url = f"https://www.youtube.com/watch?v={vid}"
            try:
                details = ydl.extract_info(video_url, download=False)
            except Exception as exc:
                logger.warning("Skipping candidate %s due to metadata error: %s", vid, exc)
                continue
            if not details:
                continue
            details["_source_query"] = item.get("_source_query", "")
            enriched.append(details)

    selected = filter_and_rank_candidates(
        candidates=enriched,
        processed_ids=processed_ids,
        min_duration_sec=min_sec,
        max_duration_sec=max_sec,
        limit=target_count,
    )

    for idx, video in enumerate(selected, start=1):
        logger.info(
            "Selected #%d: [%s] %s | %s | %dm%02ds | views=%s | score=%.1f",
            idx,
            video.video_id,
            video.title,
            video.channel_name,
            video.duration // 60,
            video.duration % 60,
            f"{video.view_count:,}",
            video.rank_score,
        )

    return selected
