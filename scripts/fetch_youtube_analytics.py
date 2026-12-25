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

        channels_out[cfg["key"]] = entry
        print(
            f"[{cfg['key']}] {entry['title']} | status={entry['status']} | "
            f"subs={entry['subscriber_count']} | views={entry['view_count']} | "
            f"videos={entry['video_count']} | err={entry['error']}"
        )

    # Fetch Motion With Vision (autotube-flow) public channel stats using API key or any valid OAuth token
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
            print(f"Video stats fetch warning: {exc}")

    print(f"Collected live stats for {len(video_stats)} videos!")

    # Totals summary
    total_subs = sum(c.get("subscriber_count", 0) for c in channels_out.values())
    total_views = sum(c.get("view_count", 0) for c in channels_out.values())
    total_yt_videos = sum(c.get("video_count", 0) for c in channels_out.values())
    total_video_likes = sum(v.get("likes", 0) for v in video_stats.values())
    total_video_comments = sum(v.get("comments", 0) for v in video_stats.values())

    # Top 12 videos globally
    top_videos = sorted(video_stats.values(), key=lambda x: x.get("views", 0), reverse=True)[:12]

    out = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "youtube_data_api_v3",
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
