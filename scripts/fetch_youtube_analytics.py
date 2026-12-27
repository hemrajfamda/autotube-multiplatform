#!/usr/bin/env python3
"""Fetch real YouTube Data API v3 & Analytics API v2 metrics for all AutoTube channels.

Uses existing repository OAuth refresh tokens (zero extra secrets required):
- channel1 (MOON MAN): YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / YOUTUBE_REFRESH_TOKEN
- channel2 (YQORIN): YOUTUBE_CLIENT_ID_2 / YOUTUBE_CLIENT_SECRET_2 / YOUTUBE_REFRESH_TOKEN_2
- channel3 (Grow With Book): YOUTUBE_CLIENT_ID_3 / YOUTUBE_CLIENT_SECRET_3 / YOUTUBE_REFRESH_TOKEN_3
- autotube-flow (Motion With Vision): public channel/video stats fetched via any active
  OAuth token (or optional YOUTUBE_API_KEY) using known channel ID UCPE7iY6gqgVeJNnrWTOiFhQ.

Outputs sanitized, non-secret `analytics.json` for JARVIS // OS.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

FLOW_QUEUE_URL = (
    "https://raw.githubusercontent.com/hemrajfamda/autotube-flow/main/data/video-queue.json"
)
FLOW_HISTORY_URL = (
    "https://raw.githubusercontent.com/hemrajfamda/OpenJarvis/main/jarvis-web/autotube_flow_history.json"
)

CHANNEL_CONFIGS = [
    {
        "key": "channel1",
        "label": "MOON MAN",
        "handle": "@MoonmanIndia",
        "channel_id": "UChqxtmrcQbT2FTBTXN4detw",
        "repo": "hemrajfamda/autotube-multiplatform",
        "client_id_env": "YOUTUBE_CLIENT_ID",
        "client_secret_env": "YOUTUBE_CLIENT_SECRET",
        "refresh_token_env": "YOUTUBE_REFRESH_TOKEN",
    },
    {
        "key": "channel2",
        "label": "YQORIN",
        "handle": "@YQORIN",
        "channel_id": "UCEkUhXPBTCLzWtbYPhp9W7A",
        "repo": "hemrajfamda/autotube-multiplatform",
        "client_id_env": "YOUTUBE_CLIENT_ID_2",
        "client_secret_env": "YOUTUBE_CLIENT_SECRET_2",
        "refresh_token_env": "YOUTUBE_REFRESH_TOKEN_2",
    },
    {
        "key": "channel3",
        "label": "Grow With Book",
        "handle": "@Growwithbook",
        "channel_id": "UCJooWmSSeD_EiMErdssi-mQ",
        "repo": "hemrajfamda/autotube-multiplatform",
        "client_id_env": "YOUTUBE_CLIENT_ID_3",
        "client_secret_env": "YOUTUBE_CLIENT_SECRET_3",
        "refresh_token_env": "YOUTUBE_REFRESH_TOKEN_3",
    },
    {
        "key": "channel4",
        "label": "Real Mindset With Me",
        "handle": "@RealMindsetWithMe",
        "channel_id": "",
        "repo": "hemrajfamda/autotube-multiplatform",
        "client_id_env": "YOUTUBE_CLIENT_ID_4",
        "client_secret_env": "YOUTUBE_CLIENT_SECRET_4",
        "refresh_token_env": "YOUTUBE_REFRESH_TOKEN_4",
    },
]

FLOW_CONFIG = {
    "key": "autotube-flow",
    "label": "Motion With Vision",
    "handle": "@motionwithvision",
    "channel_id": "UCPE7iY6gqgVeJNnrWTOiFhQ",
    "repo": "hemrajfamda/autotube-flow",
}

YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/)([A-Za-z0-9_-]{11})")


def extract_video_id(url: str) -> str:
    m = YT_ID_RE.search(url or "")
    return m.group(1) if m else ""


def http_json(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, data: bytes | None = None) -> Any:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def exchange_refresh_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    body = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    res = http_json(
        "https://oauth2.googleapis.com/token",
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=body,
    )
    return str(res.get("access_token") or "")


def safe_int(val: Any) -> int:
    try:
        return int(val)
    except Exception:
        return 0


def parse_channel_item(item: dict[str, Any], cfg: dict[str, str]) -> dict[str, Any]:
    sn = item.get("snippet") or {}
    st = item.get("statistics") or {}
    thumbs = sn.get("thumbnails") or {}
    avatar = (
        (thumbs.get("medium") or {}).get("url")
        or (thumbs.get("default") or {}).get("url")
        or (thumbs.get("high") or {}).get("url")
        or ""
    )
    return {
        "key": cfg["key"],
        "channel_id": item.get("id") or cfg["channel_id"],
        "title": sn.get("title") or cfg["label"],
        "handle": sn.get("customUrl") or cfg["handle"],
        "url": f"https://www.youtube.com/{sn.get('customUrl') or cfg['handle']}",
        "avatar": avatar,
        "repo": cfg["repo"],
        "subscriber_count": safe_int(st.get("subscriberCount")),
        "hidden_subscribers": bool(st.get("hiddenSubscriberCount", False)),
        "view_count": safe_int(st.get("viewCount")),
        "video_count": safe_int(st.get("videoCount")),
        "analytics_28d": None,
        "analytics_7d": None,
        "status": "live",
        "error": "",
    }


def fetch_analytics_report(token: str, days: int) -> dict[str, Any]:
    end_d = datetime.now(timezone.utc).date()
    start_d = end_d - timedelta(days=days)
    params = urllib.parse.urlencode(
        {
            "ids": "channel==MINE",
            "startDate": start_d.isoformat(),
            "endDate": end_d.isoformat(),
            "metrics": "views,estimatedMinutesWatched,averageViewDuration,likes,comments,subscribersGained,subscribersLost",
        }
    )
    url = f"https://youtubeanalytics.googleapis.com/v2/reports?{params}"
    res = http_json(url, headers={"Authorization": f"Bearer {token}"})
    rows = res.get("rows") or []
    if not rows or not rows[0]:
        return {
            "days": days,
            "views": 0,
            "watch_minutes": 0,
            "avg_view_duration_sec": 0,
            "likes": 0,
            "comments": 0,
            "subs_gained": 0,
            "subs_lost": 0,
        }
    row = rows[0]
    return {
        "days": days,
        "views": safe_int(row[0]),
        "watch_minutes": round(float(row[1]), 1),
        "avg_view_duration_sec": round(float(row[2]), 1),
        "likes": safe_int(row[3]),
        "comments": safe_int(row[4]),
        "subs_gained": safe_int(row[5]),
        "subs_lost": safe_int(row[6]),
    }


def fetch_videos_stats(video_ids: list[str], *, token: str = "", api_key: str = "") -> dict[str, dict[str, Any]]:
    stats: dict[str, dict[str, Any]] = {}
    unique_ids = list(dict.fromkeys([vid for vid in video_ids if len(vid) == 11]))
    for i in range(0, len(unique_ids), 50):
        chunk = unique_ids[i : i + 50]
        params: dict[str, str] = {
            "part": "snippet,statistics,contentDetails",
            "id": ",".join(chunk),
        }
        headers: dict[str, str] = {}
        if api_key:
            params["key"] = api_key
        elif token:
            headers["Authorization"] = f"Bearer {token}"
        else:
            break
        url = f"https://www.googleapis.com/youtube/v3/videos?{urllib.parse.urlencode(params)}"
        res = http_json(url, headers=headers)
        for item in res.get("items") or []:
            vid = item.get("id") or ""
            sn = item.get("snippet") or {}
            st = item.get("statistics") or {}
            thumbs = sn.get("thumbnails") or {}
            thumb = (
                (thumbs.get("medium") or {}).get("url")
                or (thumbs.get("high") or {}).get("url")
                or (thumbs.get("default") or {}).get("url")
                or ""
            )
            stats[vid] = {
                "video_id": vid,
                "channel_id": sn.get("channelId") or "",
                "title": sn.get("title") or "",
                "published_at": str(sn.get("publishedAt") or "")[:19],
                "thumbnail": thumb,
                "views": safe_int(st.get("viewCount")),
                "likes": safe_int(st.get("likeCount")),
                "comments": safe_int(st.get("commentCount")),
            }
    return stats


def load_all_video_ids() -> list[str]:
    vids: list[str] = []
    qf = Path("queue.json")
    if qf.exists():
        try:
            qdata = json.loads(qf.read_text(encoding="utf-8"))
            items = qdata.get("videos", []) if isinstance(qdata, dict) else qdata
            for v in items:
                if isinstance(v, dict):
                    vid = extract_video_id(str(v.get("youtube_url") or ""))
                    if vid:
                        vids.append(vid)
        except Exception as exc:
            print(f"queue.json read warning: {exc}")

    for remote in (FLOW_QUEUE_URL, FLOW_HISTORY_URL):
        try:
            data = http_json(remote, headers={"User-Agent": "JarvisAnalyticsSync/1.0"})
            items = data.get("videos", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            for v in items:
                if isinstance(v, dict):
                    vid = extract_video_id(str(v.get("youtube_url") or ""))
                    if vid:
                        vids.append(vid)
        except Exception as exc:
            print(f"Remote video list warning ({remote}): {exc}")

    return list(dict.fromkeys(vids))


def _parse_compact_count(raw: str) -> int:
    s = (raw or "").strip().upper().replace(",", "")
    m = re.match(r"([0-9]+(?:\.[0-9]+)?)\s*([KMB]?)", s)
    if not m:
        return 0
    num = float(m.group(1))
    mult = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(m.group(2), 1)
    return int(round(num * mult))


def fetch_public_channel_fallback(cfg: dict[str, str]) -> dict[str, Any]:
    """Fetch public subscriber count, video count, title, and avatar via YouTube HTML."""
    url = f"https://www.youtube.com/channel/{cfg['channel_id']}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    html = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", errors="ignore")
    # Match combined accessibility/metadata like "36 subscribers, 50 videos" or separate phrases
    sub_count = 0
    sub_text = ""
    vid_count = 0
    m_combo = re.search(r'"([0-9.,KMBkmb]+)\s+subscribers?(?:,\s*([0-9.,KMBkmb]+)\s+videos?)?"', html)
    if m_combo:
        sub_text = m_combo.group(1)
        sub_count = _parse_compact_count(sub_text)
        if m_combo.group(2):
            vid_count = _parse_compact_count(m_combo.group(2))
    if not sub_count:
        m_sub = re.search(r'([0-9.,KMBkmb]+)\s+subscribers?', html)
        if m_sub:
            sub_text = m_sub.group(1)
            sub_count = _parse_compact_count(sub_text)
    if not vid_count:
        m_vid = re.search(r'"([0-9.,KMBkmb]+)\s+videos?"', html)
        if m_vid:
            vid_count = _parse_compact_count(m_vid.group(1))
    m_av = re.search(r'<meta property="og:image" content="([^"]+)"', html)
    m_title = re.search(r'<meta property="og:title" content="([^"]+)"', html)
    return {
        "key": cfg["key"],
        "channel_id": cfg["channel_id"],
        "title": m_title.group(1) if m_title else cfg["label"],
        "handle": cfg["handle"],
        "url": f"https://www.youtube.com/{cfg['handle']}",
        "avatar": m_av.group(1) if m_av else "",
        "repo": cfg["repo"],
        "subscriber_count": sub_count,
        "subscriber_text": sub_text or str(sub_count),
        "hidden_subscribers": False,
        "view_count": 0,
        "video_count": vid_count,
        "analytics_28d": None,
        "analytics_7d": None,
        "status": "public_live",
        "error": "",
    }


def fetch_public_video_views(vid: str) -> dict[str, Any] | None:
    """Fetch public view count and publish date for a single YouTube video."""
    try:
        url = f"https://www.youtube.com/watch?v={vid}"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        html = urllib.request.urlopen(req, timeout=12).read().decode("utf-8", errors="ignore")
        m_vc = re.search(r'"viewCount":"(\d+)"', html)
        m_lc = re.search(r'"likeCount":"(\d+)"', html)
        if not m_lc:
            m_lc = re.search(r'"label":"like this video along with ([0-9,]+) other', html)
        m_title = re.search(r'<meta name="title" content="([^"]*)"', html)
        m_cid = re.search(r'"channelId":"(UC[A-Za-z0-9_-]{22})"', html)
        m_pub = re.search(r'"publishDate":"([^"]+)"', html)
        views = safe_int(m_vc.group(1)) if m_vc else 0
        likes = safe_int(m_lc.group(1).replace(",", "")) if m_lc else 0
        return {
            "video_id": vid,
            "channel_id": m_cid.group(1) if m_cid else "",
            "title": m_title.group(1) if m_title else "",
            "published_at": str(m_pub.group(1) if m_pub else "")[:19],
            "thumbnail": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
            "views": views,
            "likes": likes,
            "comments": 0,
        }
    except Exception:
        return None


def main() -> None:
    api_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    channels_out: dict[str, dict[str, Any]] = {}
    any_token = ""
    errors: list[str] = []

    for cfg in CHANNEL_CONFIGS:
        cid = os.environ.get(cfg["client_id_env"], "").strip()
        csec = os.environ.get(cfg["client_secret_env"], "").strip()
        rtok = os.environ.get(cfg["refresh_token_env"], "").strip()

        entry: dict[str, Any] = {
            "key": cfg["key"],
            "channel_id": cfg["channel_id"],
            "title": cfg["label"],
            "handle": cfg["handle"],
            "url": f"https://www.youtube.com/{cfg['handle']}",
            "avatar": "",
            "repo": cfg["repo"],
            "subscriber_count": 0,
            "view_count": 0,
            "video_count": 0,
            "analytics_28d": None,
            "analytics_7d": None,
            "status": "pending",
            "error": "",
        }
        try:
            tok = ""
            if cid and csec and rtok:
                tok = exchange_refresh_token(cid, csec, rtok)
                if tok and not any_token:
                    any_token = tok

            if tok:
                ch_res = http_json(
                    "https://www.googleapis.com/youtube/v3/channels?part=snippet,statistics&mine=true",
                    headers={"Authorization": f"Bearer {tok}"},
                )
            elif api_key:
                ch_res = http_json(
                    f"https://www.googleapis.com/youtube/v3/channels?part=snippet,statistics&id={cfg['channel_id']}&key={urllib.parse.quote(api_key)}"
                )
            else:
                raise RuntimeError("No OAuth credentials or YOUTUBE_API_KEY available")

            items = ch_res.get("items") or []
            if not items:
                raise RuntimeError("Channel item missing from YouTube API response")
            entry = parse_channel_item(items[0], cfg)

            if tok:
                try:
                    entry["analytics_28d"] = fetch_analytics_report(tok, 28)
                    entry["analytics_7d"] = fetch_analytics_report(tok, 7)
                except urllib.error.HTTPError as he:
                    entry["analytics_error"] = f"Analytics API HTTP {he.code}"
                except Exception as exc:
                    entry["analytics_error"] = str(exc)[:120]
        except urllib.error.HTTPError as he:
            detail = f"HTTP {he.code}"
            try:
                body = json.loads(he.read().decode("utf-8", errors="ignore"))
                msg = (body.get("error") or {}).get("message") or body.get("error_description") or ""
                if msg:
                    detail = f"HTTP {he.code}: {msg[:120]}"
            except Exception:
                pass
            entry["status"] = "error"
            entry["error"] = detail
            errors.append(f"{cfg['key']}: {detail}")
        except Exception as exc:
            entry["status"] = "error"
            entry["error"] = str(exc)[:140]
            errors.append(f"{cfg['key']}: {str(exc)[:120]}")

        if entry["status"] != "live":
            try:
                pub_entry = fetch_public_channel_fallback(cfg)
                pub_entry["api_note"] = entry.get("error", "")
                entry = pub_entry
            except Exception as pexc:
                errors.append(f"{cfg['key']}_public: {str(pexc)[:100]}")

        channels_out[cfg["key"]] = entry
        print(
            f"[{cfg['key']}] {entry['title']} | status={entry['status']} | "
            f"subs={entry['subscriber_count']} | views={entry['view_count']} | "
            f"videos={entry['video_count']} | err={entry['error']}"
        )

    # Fetch Motion With Vision (autotube-flow) channel stats (API first, then public fallback)
    flow_entry: dict[str, Any] = {
        "key": FLOW_CONFIG["key"],
        "channel_id": FLOW_CONFIG["channel_id"],
        "title": FLOW_CONFIG["label"],
        "handle": FLOW_CONFIG["handle"],
        "url": f"https://www.youtube.com/{FLOW_CONFIG['handle']}",
        "avatar": "",
        "repo": FLOW_CONFIG["repo"],
        "subscriber_count": 0,
        "view_count": 0,
        "video_count": 0,
        "analytics_28d": None,
        "analytics_7d": None,
        "status": "pending",
        "error": "",
    }
    try:
        if api_key:
            fres = http_json(
                f"https://www.googleapis.com/youtube/v3/channels?part=snippet,statistics&id={FLOW_CONFIG['channel_id']}&key={urllib.parse.quote(api_key)}"
            )
        elif any_token:
            fres = http_json(
                f"https://www.googleapis.com/youtube/v3/channels?part=snippet,statistics&id={FLOW_CONFIG['channel_id']}",
                headers={"Authorization": f"Bearer {any_token}"},
            )
        else:
            raise RuntimeError("No active token/key to fetch Motion With Vision channel stats")
        fitems = fres.get("items") or []
        if fitems:
            flow_entry = parse_channel_item(fitems[0], FLOW_CONFIG)
    except Exception as exc:
        flow_entry["status"] = "error"
        flow_entry["error"] = str(exc)[:140]
        errors.append(f"autotube-flow: {str(exc)[:120]}")

    if flow_entry["status"] != "live":
        try:
            pub_flow = fetch_public_channel_fallback(FLOW_CONFIG)
            pub_flow["api_note"] = flow_entry.get("error", "")
            flow_entry = pub_flow
        except Exception as pexc:
            errors.append(f"autotube-flow_public: {str(pexc)[:100]}")

    channels_out["autotube-flow"] = flow_entry
    print(
        f"[autotube-flow] {flow_entry['title']} | status={flow_entry['status']} | "
        f"subs={flow_entry['subscriber_count']} | views={flow_entry['view_count']} | "
        f"videos={flow_entry['video_count']} | err={flow_entry['error']}"
    )

    # Fetch per-video views/likes/comments for ALL videos across BOTH repos!
    video_stats: dict[str, dict[str, Any]] = {}
    all_vids = load_all_video_ids()
    print(f"Fetching live stats for {len(all_vids)} unique YouTube videos...")
    if api_key or any_token:
        try:
            video_stats = fetch_videos_stats(all_vids, token=any_token, api_key=api_key)
        except Exception as exc:
            errors.append(f"videos_stats: {str(exc)[:120]}")
            print(f"Video stats API fetch warning: {exc}")

    # Public fallback for any missing video view counts (parallelized for speed)
    missing_vids = [vid for vid in all_vids if vid not in video_stats]
    if missing_vids:
        from concurrent.futures import ThreadPoolExecutor

        print(f"Fetching public view counts for {len(missing_vids)} videos...")
        with ThreadPoolExecutor(max_workers=6) as pool:
            for res in pool.map(fetch_public_video_views, missing_vids):
                if res and res.get("video_id"):
                    video_stats[res["video_id"]] = res

    print(f"Collected live stats for {len(video_stats)} videos!")

    # Compute tracked views per channel whenever channel-level view_count wasn't provided by API
    by_cid_views: dict[str, int] = {}
    by_cid_likes: dict[str, int] = {}
    for v in video_stats.values():
        vcid = v.get("channel_id") or ""
        if vcid:
            by_cid_views[vcid] = by_cid_views.get(vcid, 0) + safe_int(v.get("views"))
            by_cid_likes[vcid] = by_cid_likes.get(vcid, 0) + safe_int(v.get("likes"))
    for ch in channels_out.values():
        cid_val = ch.get("channel_id") or ""
        ch["tracked_views"] = by_cid_views.get(cid_val, 0)
        ch["tracked_likes"] = by_cid_likes.get(cid_val, 0)
        if not ch.get("view_count") and ch["tracked_views"] > 0:
            ch["view_count"] = ch["tracked_views"]

    # Totals summary
    total_subs = sum(c.get("subscriber_count", 0) for c in channels_out.values())
    total_views = sum(c.get("view_count", 0) for c in channels_out.values())
    total_yt_videos = sum(c.get("video_count", 0) for c in channels_out.values())
    total_video_likes = sum(v.get("likes", 0) for v in video_stats.values())
    total_video_comments = sum(v.get("comments", 0) for v in video_stats.values())

    # Top 12 videos globally
    top_videos = sorted(video_stats.values(), key=lambda x: x.get("views", 0), reverse=True)[:12]

    source_mode = "youtube_data_api_v3" if any(c.get("status") == "live" for c in channels_out.values()) else "youtube_public_live"
    out = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": source_mode,
        "totals": {
            "subscribers": total_subs,
            "channel_views": total_views,
            "youtube_videos": total_yt_videos,
            "tracked_videos": len(video_stats),
            "total_likes": total_video_likes,
            "total_comments": total_video_comments,
        },
        "channels": channels_out,
        "videos": video_stats,
        "top_videos": top_videos,
        "errors": errors,
    }
    Path("analytics.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote analytics.json (subs={total_subs}, views={total_views}, tracked_videos={len(video_stats)}, errors={len(errors)})")


if __name__ == "__main__":
    main()
