"""Zero-API-key multi-provider video auto-discovery.

Supported public providers (no AI/YouTube API keys, no cookies, no login):
  - dailymotion  : Public REST API (api.dailymotion.com) — Hindi & English motivation/podcasts
  - odysee       : Public Lighthouse Search API (lighthouse.odysee.tv) — podcasts & talks
  - peertube     : Federated Sepia Search API (sepiasearch.org) — open-source video network
  - archive_org  : Internet Archive Advanced Search API (archive.org) — direct MP4 speeches
  - youtube      : yt-dlp built-in search (best on local/residential IPs)
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

import requests

from config import Settings, get_processed_ids

logger = logging.getLogger("auto_clipper.discover")

_HTTP_HEADERS = {
    "User-Agent": "AutoClipper/1.0 (+https://github.com/hemrajfamda/autotube-multiplatform)"
}

# Skip songs, music compilations, gaming, and movie uploads so we get spoken motivation/podcasts
_NON_SPEECH_NOISE_RE = re.compile(
    r"\b(song|songs|jukebox|music video|gaana|gana|bgm|lofi|lo-fi|mashup|remix|dj|soundtrack|"
    r"gameplay|walkthrough|speedrun|playthrough|snes|nes|ps4|ps5|xbox|full movie|trailer|teaser|"
    r"bhajan|aarti|album)\b",
    re.IGNORECASE,
)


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
    provider: str = "youtube"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_speech_candidate(title: str) -> bool:
    """Return True when title does not look like music/gaming/movie filler."""
    return not bool(_NON_SPEECH_NOISE_RE.search(title or ""))


def _parse_upload_age_days(upload_date: str | None) -> float:
    """Convert YYYYMMDD upload_date to age in days."""
    if not upload_date or len(upload_date) != 8:
        return 365.0
    try:
        dt = datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0
        return max(age, 0.5)
    except ValueError:
        return 365.0


def _unix_to_yyyymmdd(ts: Any) -> str:
    try:
        val = int(ts)
        if val <= 0:
            return ""
        return datetime.fromtimestamp(val, tz=timezone.utc).strftime("%Y%m%d")
    except (TypeError, ValueError, OSError):
        return ""


def _parse_length_to_seconds(raw: Any) -> int:
    """Parse archive.org duration strings like '1234.5', '15:30', or '1:02:10'."""
    if raw is None:
        return 0
    s = str(raw).strip()
    if not s:
        return 0
    if ":" in s:
        parts = s.split(":")
        try:
            nums = [float(p) for p in parts]
        except ValueError:
            return 0
        if len(nums) == 3:
            return int(nums[0] * 3600 + nums[1] * 60 + nums[2])
        if len(nums) == 2:
            return int(nums[0] * 60 + nums[1])
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0


def compute_rank_score(
    view_count: int,
    like_count: int,
    upload_date: str | None,
) -> float:
    """Rank candidates favoring latest trending hits: recency (0-42) + views (0-35) + like ratio (0-23)."""
    views = max(int(view_count or 0), 0)
    likes = max(int(like_count or 0), 0)

    # Views component: log10 scale
    if views > 0:
        views_score = min(35.0, max(0.0, (math.log10(views) / 7.0) * 35.0))
    else:
        views_score = 0.0

    # Like ratio component
    if views >= 100 and likes > 0:
        like_ratio = min(likes / views, 0.12)
        like_score = min(23.0, (like_ratio / 0.06) * 23.0)
    elif likes > 0:
        like_score = 8.0
    else:
        like_score = 6.0

    # Strong recency boost: last 30d ~40+, last 90d ~32+, last 180d ~23+, >2yr drops low
    age_days = _parse_upload_age_days(upload_date)
    recency_score = 42.0 * math.exp(-age_days / 150.0)

    return round(views_score + like_score + recency_score, 2)


_CELEBRITY_MOTIVATION_BOOST_WORDS = (
    "ranveer", "shamani", "sandeep", "maheshwari", "srk", "shah rukh", "virat", "kohli",
    "dhoni", "hrithik", "roshan", "salman", "aamir", "akshay", "ranbir", "kapoor",
    "amitabh", "bachchan", "nawazuddin", "pankaj tripathi", "vicky kaushal", "rajkummar",
    "sonu sood", "anil kapoor", "suniel shetty", "rohit sharma", "neeraj chopra",
    "rattan tata", "ratan tata", "apj", "kalam", "vivek bindra", "gopal das", "sadguru",
    "celebrity", "actor", "superstar", "motivation", "motivational", "discipline", "mindset",
    "consistency", "success", "speech", "podcast", "interview", "life lesson", "advice", "focus",
)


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
            continue

        duration = int(entry.get("duration") or 0)
        if duration < min_duration_sec or duration > max_duration_sec:
            continue

        title = str(entry.get("title") or "").strip()
        if not title:
            continue
        if not _is_speech_candidate(title) and entry.get("_allow_noise") is not True:
            continue

        views = int(entry.get("view_count") or 0)
        likes = int(entry.get("like_count") or 0)
        upload_date = str(entry.get("upload_date") or "").strip()
        age_days = _parse_upload_age_days(upload_date)
        title_l = title.lower()
        has_celeb_or_motivation = any(kw in title_l for kw in _CELEBRITY_MOTIVATION_BOOST_WORDS)

        # Skip old videos (>18 months) unless they are mega-viral celebrity motivation talks (>=2M views)
        if upload_date and age_days > 540 and not (views >= 2_000_000 and has_celeb_or_motivation):
            logger.debug("Skipping older video %s (age=%dd, views=%d)", vid, int(age_days), views)
            continue

        channel_name = str(
            entry.get("channel") or entry.get("uploader") or entry.get("uploader_id") or "Unknown Creator"
        ).strip()
        provider = str(entry.get("_provider") or "youtube").strip()
        url = str(entry.get("webpage_url") or entry.get("url") or "").strip()
        if not url:
            if provider == "youtube":
                url = f"https://www.youtube.com/watch?v={vid}"
            else:
                continue
        elif not url.startswith("http") and provider == "youtube":
            url = f"https://www.youtube.com/watch?v={vid}"

        query = str(entry.get("_source_query") or "").strip()
        rank_score = compute_rank_score(views, likes, upload_date)
        # Boost trending celebrity motivation / podcast titles
        matched_boosts = sum(1 for kw in _CELEBRITY_MOTIVATION_BOOST_WORDS if kw in title_l)
        if matched_boosts:
            rank_score = round(rank_score + min(18.0, 5.0 * matched_boosts), 2)

        scored.append(
            DiscoveredVideo(
                video_id=vid,
                url=url,
                title=title,
                channel_name=channel_name,
                duration=duration,
                view_count=views,
                like_count=likes,
                upload_date=upload_date,
                query=query,
                rank_score=rank_score,
                provider=provider,
            )
        )

    scored.sort(key=lambda item: (item.rank_score, item.view_count), reverse=True)

    selected: list[DiscoveredVideo] = []
    used_channels: set[str] = set()
    for item in scored:
        channel_key = item.channel_name.lower()
        if channel_key in used_channels:
            continue
        used_channels.add(channel_key)
        selected.append(item)
        if len(selected) >= limit:
            break

    return selected


def _verify_ytdlp_stream(url: str) -> tuple[bool, int]:
    """Quickly verify that yt-dlp can extract playable video formats without login/bot-check."""
    try:
        import yt_dlp
    except ImportError:
        return False, 0

    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 15,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if not info:
            return False, 0
        fmts = info.get("formats") or []
        video_fmts = [f for f in fmts if f.get("vcodec") not in (None, "none")]
        max_height = max((int(f.get("height") or 0) for f in video_fmts), default=0)
        has_video = bool(video_fmts) or bool(info.get("url"))
        if has_video and max_height and max_height < 360:
            logger.debug("Skipping low-resolution stream (%dp) for %s", max_height, url)
            return False, 0
        dur = int(info.get("duration") or 0)
        return has_video, dur
    except Exception as exc:
        logger.debug("yt-dlp verify failed for %s: %s", url, exc)
        return False, 0


def _discover_dailymotion(
    settings: Settings,
    processed_ids: set[str],
    min_sec: int,
    max_sec: int,
    target_count: int,
) -> list[DiscoveredVideo]:
    """Discover motivational speeches/podcasts via Dailymotion's public zero-key API."""
    logger.info("Searching provider: dailymotion")
    raw_entries: list[dict[str, Any]] = []
    queries = list(settings.niche_queries) + ["motivational speech", "self improvement podcast"]

    seen_dm: set[str] = set()
    for query in queries:
        try:
            resp = requests.get(
                "https://api.dailymotion.com/videos",
                params={
                    "search": query,
                    "fields": "id,title,duration,views_total,likes_total,created_time,url,owner.screenname,language",
                    "longer_than": max(1, min_sec // 60),
                    "shorter_than": min(180, max_sec // 60),
                    "flags": "no_live",
                    "sort": "relevance",
                    "limit": 20,
                },
                headers=_HTTP_HEADERS,
                timeout=15,
            )
            if not resp.ok:
                logger.warning("Dailymotion HTTP %s for query '%s'", resp.status_code, query)
                continue
            items = resp.json().get("list") or []
        except Exception as exc:
            logger.warning("Dailymotion search error for '%s': %s", query, exc)
            continue

        for it in items:
            raw_id = str(it.get("id") or "").strip()
            prefixed_id = f"dm_{raw_id}"
            if not raw_id or prefixed_id in processed_ids or prefixed_id in seen_dm:
                continue
            seen_dm.add(prefixed_id)
            title = str(it.get("title") or "").strip()
            if not _is_speech_candidate(title):
                continue
            raw_entries.append(
                {
                    "id": prefixed_id,
                    "title": title,
                    "channel": str(it.get("owner.screenname") or "Dailymotion Creator").strip(),
                    "duration": int(it.get("duration") or 0),
                    "view_count": int(it.get("views_total") or 0),
                    "like_count": int(it.get("likes_total") or 0),
                    "upload_date": _unix_to_yyyymmdd(it.get("created_time")),
                    "url": str(it.get("url") or f"https://www.dailymotion.com/video/{raw_id}").strip(),
                    "_source_query": query,
                    "_provider": "dailymotion",
                }
            )

    ranked = filter_and_rank_candidates(raw_entries, processed_ids, min_sec, max_sec, limit=max(target_count * 4, 8))
    verified: list[DiscoveredVideo] = []
    for cand in ranked:
        ok, dur = _verify_ytdlp_stream(cand.url)
        if ok:
            if dur > 0:
                cand.duration = dur
            verified.append(cand)
            if len(verified) >= target_count:
                break
    return verified


def _discover_odysee(
    settings: Settings,
    processed_ids: set[str],
    min_sec: int,
    max_sec: int,
    target_count: int,
) -> list[DiscoveredVideo]:
    """Discover motivational podcasts/talks via Odysee's public Lighthouse search API."""
    logger.info("Searching provider: odysee")
    raw_entries: list[dict[str, Any]] = []
    queries = list(settings.niche_queries) + ["motivational speech", "self improvement podcast"]

    seen_ody: set[str] = set()
    for query in queries:
        try:
            resp = requests.get(
                "https://lighthouse.odysee.tv/search",
                params={"s": query, "size": 15, "mediaType": "video", "resolve": "true"},
                headers=_HTTP_HEADERS,
                timeout=15,
            )
            if not resp.ok:
                continue
            items = resp.json() if isinstance(resp.json(), list) else []
        except Exception as exc:
            logger.warning("Odysee search error for '%s': %s", query, exc)
            continue

        for it in items:
            name = str(it.get("name") or "").strip()
            claim_id = str(it.get("claimId") or "").strip()
            if not name or not claim_id:
                continue
            prefixed_id = f"ody_{claim_id[:16]}"
            if prefixed_id in processed_ids or prefixed_id in seen_ody:
                continue
            seen_ody.add(prefixed_id)
            title = str(it.get("title") or name).strip()
            if not _is_speech_candidate(title):
                continue
            dur = int(it.get("duration") or 0)
            if dur and (dur < min_sec or dur > max_sec):
                continue
            raw_entries.append(
                {
                    "id": prefixed_id,
                    "title": title,
                    "channel": str(it.get("channel") or "Odysee Creator").strip(),
                    "duration": dur if dur else min_sec + 60,
                    "view_count": int(it.get("view_count") or 0),
                    "like_count": 0,
                    "upload_date": str(it.get("release_time") or "")[:10].replace("-", ""),
                    "url": f"https://odysee.com/{name}:{claim_id}",
                    "_source_query": query,
                    "_provider": "odysee",
                }
            )

    ranked = filter_and_rank_candidates(raw_entries, processed_ids, min_sec, max_sec, limit=max(target_count * 4, 8))
    verified: list[DiscoveredVideo] = []
    for cand in ranked:
        ok, dur = _verify_ytdlp_stream(cand.url)
        if ok and min_sec <= (dur or cand.duration) <= max_sec:
            if dur:
                cand.duration = dur
            verified.append(cand)
            if len(verified) >= target_count:
                break
    return verified


def _discover_peertube(
    settings: Settings,
    processed_ids: set[str],
    min_sec: int,
    max_sec: int,
    target_count: int,
) -> list[DiscoveredVideo]:
    """Discover motivational videos via PeerTube's federated Sepia Search API."""
    logger.info("Searching provider: peertube (sepiasearch.org)")
    raw_entries: list[dict[str, Any]] = []
    queries = list(settings.niche_queries) + ["motivational speech", "discipline mindset podcast"]

    seen_pt: set[str] = set()
    for query in queries:
        try:
            resp = requests.get(
                "https://sepiasearch.org/api/v1/search/videos",
                params={
                    "search": query,
                    "count": 15,
                    "durationMin": min_sec,
                    "durationMax": max_sec,
                    "nsfw": "false",
                    "sort": "-views",
                    "languageOneOf[]": ["hi", "en"],
                },
                headers=_HTTP_HEADERS,
                timeout=15,
            )
            if not resp.ok:
                continue
            items = resp.json().get("data") or []
        except Exception as exc:
            logger.warning("PeerTube search error for '%s': %s", query, exc)
            continue

        for it in items:
            uuid = str(it.get("uuid") or it.get("shortUUID") or "").strip()
            url = str(it.get("url") or "").strip()
            if not uuid or not url:
                continue
            prefixed_id = f"pt_{uuid[:16]}"
            if prefixed_id in processed_ids or prefixed_id in seen_pt:
                continue
            seen_pt.add(prefixed_id)
            title = str(it.get("name") or "").strip()
            if not _is_speech_candidate(title):
                continue
            channel_info = it.get("channel") or it.get("account") or {}
            channel_name = str(channel_info.get("displayName") or channel_info.get("name") or "PeerTube Creator").strip()
            pub_date = str(it.get("publishedAt") or "")[:10].replace("-", "")
            raw_entries.append(
                {
                    "id": prefixed_id,
                    "title": title,
                    "channel": channel_name,
                    "duration": int(it.get("duration") or 0),
                    "view_count": int(it.get("views") or 0),
                    "like_count": int(it.get("likes") or 0),
                    "upload_date": pub_date,
                    "url": url,
                    "_source_query": query,
                    "_provider": "peertube",
                }
            )

    ranked = filter_and_rank_candidates(raw_entries, processed_ids, min_sec, max_sec, limit=max(target_count * 4, 8))
    verified: list[DiscoveredVideo] = []
    for cand in ranked:
        ok, dur = _verify_ytdlp_stream(cand.url)
        if ok:
            if dur:
                cand.duration = dur
            verified.append(cand)
            if len(verified) >= target_count:
                break
    return verified


def _discover_archive_org(
    settings: Settings,
    processed_ids: set[str],
    min_sec: int,
    max_sec: int,
    target_count: int,
) -> list[DiscoveredVideo]:
    """Discover public speeches/podcasts via Internet Archive's open JSON API."""
    logger.info("Searching provider: archive_org")
    queries = [
        "mediatype:movies AND format:MPEG4 AND (subject:motivation OR title:motivational OR subject:self-help) AND NOT subject:game",
        "mediatype:movies AND format:MPEG4 AND (title:speech OR title:podcast) AND (motivation OR success OR discipline) AND NOT subject:game",
    ]
    selected: list[DiscoveredVideo] = []
    used_channels: set[str] = set()

    for q in queries:
        if len(selected) >= target_count:
            break
        try:
            resp = requests.get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": q,
                    "fl[]": ["identifier", "title", "downloads", "creator", "publicdate"],
                    "sort[]": "downloads desc",
                    "rows": 12,
                    "output": "json",
                },
                headers=_HTTP_HEADERS,
                timeout=20,
            )
            if not resp.ok:
                continue
            docs = (resp.json().get("response") or {}).get("docs") or []
        except Exception as exc:
            logger.warning("Archive.org search error: %s", exc)
            continue

        for doc in docs:
            ident = str(doc.get("identifier") or "").strip()
            prefixed_id = f"ia_{ident}"
            if not ident or prefixed_id in processed_ids:
                continue
            title = str(doc.get("title") or ident).strip()
            if not _is_speech_candidate(title):
                continue
            creator = doc.get("creator") or "Internet Archive"
            if isinstance(creator, list):
                creator = creator[0] if creator else "Internet Archive"
            creator_str = str(creator).strip()
            if creator_str.lower() in used_channels:
                continue

            try:
                mr = requests.get(f"https://archive.org/metadata/{ident}", headers=_HTTP_HEADERS, timeout=15)
                if not mr.ok:
                    continue
                files = mr.json().get("files") or []
            except Exception:
                continue

            mp4s = [
                f for f in files
                if str(f.get("name", "")).lower().endswith(".mp4")
                and f.get("source") in ("derivative", "original")
            ]
            if not mp4s:
                continue
            # Prefer moderately sized MP4s under 350 MB with valid duration
            candidates_mp4: list[tuple[int, dict[str, Any], int]] = []
            for f in mp4s:
                size_bytes = int(f.get("size") or 0)
                dur_s = _parse_length_to_seconds(f.get("length"))
                if size_bytes <= 0 or size_bytes > 350 * 1024 * 1024:
                    continue
                if dur_s and not (min_sec <= dur_s <= max_sec):
                    continue
                candidates_mp4.append((size_bytes, f, dur_s))
            if not candidates_mp4:
                continue
            candidates_mp4.sort(key=lambda item: item[0])
            _, best_file, best_dur = candidates_mp4[0]
            dl_url = f"https://archive.org/download/{ident}/{best_file['name']}"
            pub_date = str(doc.get("publicdate") or "")[:10].replace("-", "")
            views = int(doc.get("downloads") or 0)
            selected.append(
                DiscoveredVideo(
                    video_id=prefixed_id,
                    url=dl_url,
                    title=title,
                    channel_name=creator_str,
                    duration=best_dur or min_sec + 120,
                    view_count=views,
                    upload_date=pub_date,
                    query="archive_org",
                    rank_score=compute_rank_score(views, 0, pub_date),
                    provider="archive_org",
                )
            )
            used_channels.add(creator_str.lower())
            if len(selected) >= target_count:
                break

    return selected


def _discover_youtube(
    settings: Settings,
    processed_ids: set[str],
    min_sec: int,
    max_sec: int,
    target_count: int,
) -> list[DiscoveredVideo]:
    """Search YouTube via yt-dlp (zero API keys; works best on residential IPs)."""
    try:
        import yt_dlp
    except ImportError:
        return []

    cookie_path = settings.get_valid_cookies_path()
    if cookie_path:
        logger.info("Using YouTube cookies file for authenticated discovery.")

    logger.info("Searching provider: youtube (yt-dlp)")
    flat_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "ignoreerrors": True,
        "noplaylist": True,
    }
    if cookie_path:
        flat_opts["cookiefile"] = cookie_path

    flat_candidates: dict[str, dict[str, Any]] = {}
    with yt_dlp.YoutubeDL(flat_opts) as ydl:
        for query in settings.niche_queries:
            search_spec = f"ytsearch{settings.discover_search_limit}:{query}"
            try:
                info = ydl.extract_info(search_spec, download=False)
            except Exception as exc:
                logger.warning("YouTube search failed for '%s': %s", query, exc)
                continue
            for entry in (info or {}).get("entries") or []:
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
                entry["_provider"] = "youtube"
                flat_candidates[vid] = entry

    if not flat_candidates:
        return []

    shortlist = sorted(
        flat_candidates.values(),
        key=lambda e: int(e.get("view_count") or 0),
        reverse=True,
    )[: max(target_count * 6, 12)]

    full_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": False,
        "skip_download": True,
        "ignoreerrors": True,
        "ignore_no_formats_error": True,
        "noplaylist": True,
        "remote_components": ["ejs:github"],
    }
    if cookie_path:
        full_opts["cookiefile"] = cookie_path
    enriched: list[dict[str, Any]] = []
    bot_blocked = 0
    with yt_dlp.YoutubeDL(full_opts) as ydl:
        for item in shortlist:
            vid = str(item.get("id") or "").strip()
            video_url = str(item.get("url") or f"https://www.youtube.com/watch?v={vid}")
            if not video_url.startswith("http"):
                video_url = f"https://www.youtube.com/watch?v={vid}"
            try:
                details = ydl.extract_info(video_url, download=False)
            except Exception as exc:
                if "sign in to confirm" in str(exc).lower():
                    bot_blocked += 1
                continue
            if not details:
                continue
            details["_source_query"] = item.get("_source_query", "")
            details["_provider"] = "youtube"
            enriched.append(details)

    if not enriched and bot_blocked > 0 and cookie_path:
        logger.error(
            "YouTube still blocked %d/%d candidates despite cookies file. "
            "Make sure YOUTUBE_COOKIES_TXT is a full Netscape cookies.txt export for a logged-in youtube.com session "
            "(not only VISITOR_INFO1_LIVE/PREF), or refresh expired cookies.",
            bot_blocked,
            len(shortlist),
        )

    return filter_and_rank_candidates(enriched, processed_ids, min_sec, max_sec, limit=target_count)


_PROVIDER_DISCOVERERS = {
    "dailymotion": _discover_dailymotion,
    "odysee": _discover_odysee,
    "peertube": _discover_peertube,
    "archive_org": _discover_archive_org,
    "youtube": _discover_youtube,
}


def discover_videos(settings: Settings, count: int | None = None) -> list[DiscoveredVideo]:
    """Discover long-form videos across configured zero-API-key providers with auto-fallback."""
    target_count = count if count is not None else settings.daily_video_count
    min_sec = settings.min_video_minutes * 60
    max_sec = settings.max_video_minutes * 60
    processed_ids = get_processed_ids(settings.processed_state_file)

    logger.info(
        "Starting multi-provider discovery: providers=%s | target=%d | duration=%d-%d min | %d processed",
        settings.video_providers,
        target_count,
        settings.min_video_minutes,
        settings.max_video_minutes,
        len(processed_ids),
    )

    selected: list[DiscoveredVideo] = []
    used_ids: set[str] = set(processed_ids)
    used_channels: set[str] = set()

    for provider_name in settings.video_providers:
        remaining = target_count - len(selected)
        if remaining <= 0:
            break
        fn = _PROVIDER_DISCOVERERS.get(provider_name.lower().strip())
        if fn is None:
            logger.warning("Unknown provider '%s' in VIDEO_PROVIDERS; skipping.", provider_name)
            continue
        try:
            found = fn(settings, used_ids, min_sec, max_sec, remaining)
        except Exception as exc:
            logger.warning("Provider '%s' failed (%s); falling back to next provider.", provider_name, exc)
            continue

        for video in found:
            ch_key = video.channel_name.lower()
            if video.video_id in used_ids or ch_key in used_channels:
                continue
            used_ids.add(video.video_id)
            used_channels.add(ch_key)
            selected.append(video)
            if len(selected) >= target_count:
                break

        if found:
            logger.info("Provider '%s' contributed %d verified candidate(s).", provider_name, len(found))
        else:
            logger.info("Provider '%s' returned 0 usable candidates; trying next provider.", provider_name)

    for idx, video in enumerate(selected, start=1):
        logger.info(
            "Selected #%d [%s]: [%s] %s | %s | %dm%02ds | views=%s | score=%.1f",
            idx,
            video.provider,
            video.video_id,
            video.title,
            video.channel_name,
            video.duration // 60,
            video.duration % 60,
            f"{video.view_count:,}",
            video.rank_score,
        )

    return selected


INDIAN_MOTIVATION_QUERIES: tuple[str, ...] = (
    "raj shamani podcast motivation 2026",
    "ranveer show hindi motivation 2026",
    "sonu sharma latest motivational speech 2026",
    "sandeep maheshwari latest motivation 2026",
    "indian celebrity motivational speech hindi 2026",
    "gaur gopal das suhani shah motivation 2026",
)

FOREIGN_MOTIVATION_QUERIES: tuple[str, ...] = (
    "denzel washington motivational speech 2026",
    "arnold schwarzenegger discipline speech motivation",
    "david goggins mindset discipline motivation 2026",
    "alex hormozi chris williamson mindset podcast 2026",
    "mel robbins andrew huberman motivation 2026",
    "simon sinek tony robbins powerful speech 2026",
)


def discover_mixed_motivation_videos(
    settings: Settings,
    count: int = 3,
) -> list[DiscoveredVideo]:
    """Discover latest motivation videos with a strict ~2 Indian + 1 Foreign/English mix per 3 items."""
    from dataclasses import replace

    target_total = max(1, int(count))
    foreign_target = max(1, target_total // 3) if target_total >= 3 else 0
    indian_target = max(1, target_total - foreign_target)

    min_sec = settings.min_video_minutes * 60
    max_sec = settings.max_video_minutes * 60
    processed_ids = get_processed_ids(settings.processed_state_file)
    used_ids: set[str] = set(processed_ids)

    ind_settings = replace(settings, niche_queries=list(INDIAN_MOTIVATION_QUERIES))
    for_settings = replace(settings, niche_queries=list(FOREIGN_MOTIVATION_QUERIES))

    logger.info(
        "Mixed motivation discovery: target=%d (Indian=%d, Foreign/English=%d, providers=%s)",
        target_total,
        indian_target,
        foreign_target,
        settings.video_providers,
    )

    indian_videos: list[DiscoveredVideo] = []
    foreign_videos: list[DiscoveredVideo] = []

    for pname in settings.video_providers:
        fn = _PROVIDER_DISCOVERERS.get(pname.lower().strip())
        if fn is None:
            continue
        if len(indian_videos) < indian_target:
            try:
                found_in = fn(ind_settings, used_ids, min_sec, max_sec, indian_target - len(indian_videos))
                for v in found_in:
                    if v.video_id not in used_ids:
                        v.query = f"[IN] {v.query}"
                        used_ids.add(v.video_id)
                        indian_videos.append(v)
            except Exception as exc:
                logger.warning("Indian discovery on '%s' failed: %s", pname, exc)

        if len(foreign_videos) < foreign_target:
            try:
                found_fr = fn(for_settings, used_ids, min_sec, max_sec, foreign_target - len(foreign_videos))
                for v in found_fr:
                    if v.video_id not in used_ids:
                        v.query = f"[EN] {v.query}"
                        used_ids.add(v.video_id)
                        foreign_videos.append(v)
            except Exception as exc:
                logger.warning("Foreign discovery on '%s' failed: %s", pname, exc)

    # Interleave cleanly as: IN, IN, EN, IN, IN, EN ...
    mixed: list[DiscoveredVideo] = []
    ii, fi = 0, 0
    while len(mixed) < target_total and (ii < len(indian_videos) or fi < len(foreign_videos)):
        for _ in range(2):
            if ii < len(indian_videos) and len(mixed) < target_total:
                mixed.append(indian_videos[ii])
                ii += 1
        if fi < len(foreign_videos) and len(mixed) < target_total:
            mixed.append(foreign_videos[fi])
            fi += 1

    # Fallback top-up if either bucket returned fewer videos
    while len(mixed) < target_total and ii < len(indian_videos):
        mixed.append(indian_videos[ii])
        ii += 1
    while len(mixed) < target_total and fi < len(foreign_videos):
        mixed.append(foreign_videos[fi])
        fi += 1

    for idx, video in enumerate(mixed, start=1):
        logger.info(
            "Mixed Selected #%d %s [%s]: %s | %s | %dm%02ds | views=%s",
            idx,
            video.query[:4],
            video.video_id,
            video.title,
            video.channel_name,
            video.duration // 60,
            video.duration % 60,
            f"{video.view_count:,}",
        )
    return mixed
