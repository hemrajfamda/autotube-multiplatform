"""Live diagnostic probe for 7 legitimate, zero-API-key video providers.

Tests public search APIs and downloadability (without any login/cookies or
anti-bot bypass) so we know which providers work cleanly from GitHub Actions.
"""

from __future__ import annotations

import json
import sys
from typing import Any

import requests
import yt_dlp

HEADERS = {"User-Agent": "AutoClipper/1.0 (+https://github.com/hemrajfamda/autotube-multiplatform)"}


def _check_ytdlp(url: str) -> tuple[bool, str]:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 20,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                return False, "empty info"
            fmts = info.get("formats") or []
            has_video = any(f.get("vcodec") not in (None, "none") for f in fmts) or bool(info.get("url"))
            dur = info.get("duration")
            return has_video, f"title={str(info.get('title'))[:50]!r}, dur={dur}s, formats={len(fmts)}"
    except Exception as exc:
        return False, str(exc)[:180]


def probe_dailymotion() -> dict[str, Any]:
    out: dict[str, Any] = {"provider": "dailymotion", "search_ok": False, "download_ok": False}
    try:
        r = requests.get(
            "https://api.dailymotion.com/videos",
            params={
                "search": "hindi motivation",
                "fields": "id,title,duration,views_total,url,owner.screenname",
                "longer_than": 10,
                "shorter_than": 90,
                "limit": 5,
                "sort": "relevance",
            },
            headers=HEADERS,
            timeout=15,
        )
        out["http"] = r.status_code
        items = r.json().get("list") or [] if r.ok else []
        if not items:
            # Retry broader query
            r = requests.get(
                "https://api.dailymotion.com/videos",
                params={
                    "search": "motivation speech",
                    "fields": "id,title,duration,views_total,url,owner.screenname",
                    "longer_than": 10,
                    "shorter_than": 90,
                    "limit": 5,
                    "sort": "relevance",
                },
                headers=HEADERS,
                timeout=15,
            )
            items = r.json().get("list") or [] if r.ok else []
        out["count"] = len(items)
        if items:
            out["search_ok"] = True
            sample = items[0]
            out["sample"] = {k: sample.get(k) for k in ("id", "title", "duration", "views_total", "url")}
            dl_ok, dl_msg = _check_ytdlp(sample["url"])
            out["download_ok"] = dl_ok
            out["download_detail"] = dl_msg
    except Exception as exc:
        out["error"] = str(exc)[:180]
    return out


def probe_archive_org() -> dict[str, Any]:
    out: dict[str, Any] = {"provider": "archive_org", "search_ok": False, "download_ok": False}
    try:
        r = requests.get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": "mediatype:movies AND (motivation OR motivational OR podcast OR speech) AND format:MPEG4",
                "fl[]": ["identifier", "title", "downloads", "creator", "publicdate"],
                "sort[]": "downloads desc",
                "rows": 8,
                "output": "json",
            },
            headers=HEADERS,
            timeout=20,
        )
        out["http"] = r.status_code
        docs = (r.json().get("response") or {}).get("docs") or [] if r.ok else []
        out["count"] = len(docs)
        if docs:
            out["search_ok"] = True
            for doc in docs[:3]:
                ident = doc.get("identifier")
                mr = requests.get(f"https://archive.org/metadata/{ident}", headers=HEADERS, timeout=15)
                if not mr.ok:
                    continue
                files = mr.json().get("files") or []
                mp4s = [
                    f for f in files
                    if str(f.get("name", "")).lower().endswith(".mp4")
                    and f.get("source") in ("derivative", "original")
                ]
                if mp4s:
                    mp4s.sort(key=lambda x: int(x.get("size") or 0))
                    pick = mp4s[0]
                    dl_url = f"https://archive.org/download/{ident}/{pick['name']}"
                    hr = requests.head(dl_url, allow_redirects=True, headers=HEADERS, timeout=15)
                    out["sample"] = {
                        "id": ident,
                        "title": doc.get("title"),
                        "file": pick.get("name"),
                        "length": pick.get("length"),
                        "size_mb": round(int(pick.get("size") or 0) / (1024 * 1024), 1),
                        "dl_status": hr.status_code,
                        "url": dl_url,
                    }
                    if hr.status_code in (200, 206):
                        out["download_ok"] = True
                        break
    except Exception as exc:
        out["error"] = str(exc)[:180]
    return out


def probe_peertube() -> dict[str, Any]:
    out: dict[str, Any] = {"provider": "peertube_sepiasearch", "search_ok": False, "download_ok": False}
    try:
        r = requests.get(
            "https://sepiasearch.org/api/v1/search/videos",
            params={
                "search": "motivation speech",
                "count": 8,
                "durationMin": 600,
                "durationMax": 3600,
                "sort": "-views",
            },
            headers=HEADERS,
            timeout=15,
        )
        out["http"] = r.status_code
        items = r.json().get("data") or [] if r.ok else []
        out["count"] = len(items)
        if items:
            out["search_ok"] = True
            for it in items[:3]:
                url = it.get("url")
                if not url:
                    continue
                dl_ok, dl_msg = _check_ytdlp(url)
                if dl_ok:
                    out["sample"] = {"title": it.get("name"), "duration": it.get("duration"), "views": it.get("views"), "url": url}
                    out["download_ok"] = True
                    out["download_detail"] = dl_msg
                    break
                out["download_detail"] = dl_msg
    except Exception as exc:
        out["error"] = str(exc)[:180]
    return out


def probe_odysee() -> dict[str, Any]:
    out: dict[str, Any] = {"provider": "odysee", "search_ok": False, "download_ok": False}
    try:
        r = requests.get(
            "https://lighthouse.odysee.tv/search",
            params={"s": "motivation podcast", "size": 5, "mediaType": "video", "resolve": "true"},
            headers=HEADERS,
            timeout=15,
        )
        out["http"] = r.status_code
        items = r.json() if r.ok and isinstance(r.json(), list) else []
        out["count"] = len(items)
        if items:
            out["search_ok"] = True
            for it in items[:3]:
                name = it.get("name")
                claim_id = it.get("claimId")
                if name and claim_id:
                    url = f"https://odysee.com/{name}:{claim_id}"
                    dl_ok, dl_msg = _check_ytdlp(url)
                    if dl_ok:
                        out["sample"] = {"title": it.get("title"), "duration": it.get("duration"), "url": url}
                        out["download_ok"] = True
                        out["download_detail"] = dl_msg
                        break
                    out["download_detail"] = dl_msg
    except Exception as exc:
        out["error"] = str(exc)[:180]
    return out


def probe_ted() -> dict[str, Any]:
    out: dict[str, Any] = {"provider": "ted", "search_ok": False, "download_ok": False}
    try:
        r = requests.get(
            "https://www.ted.com/talks/subtitles/id/1/lang/en",
            headers=HEADERS,
            timeout=15,
        )
        out["subtitles_api_http"] = r.status_code
        rss = requests.get("https://feeds.feedburner.com/TEDTalks_video", headers=HEADERS, timeout=15)
        out["rss_http"] = rss.status_code
        if rss.ok and "enclosure" in rss.text:
            import re
            matches = re.findall(r'https://[^"]+\.mp4[^"]*', rss.text)
            if matches:
                out["search_ok"] = True
                mp4_url = matches[0].replace("&amp;", "&")
                hr = requests.head(mp4_url, allow_redirects=True, headers=HEADERS, timeout=15)
                out["sample"] = {"url": mp4_url[:140], "dl_status": hr.status_code}
                out["download_ok"] = hr.status_code in (200, 206)
    except Exception as exc:
        out["error"] = str(exc)[:180]
    return out


def probe_rumble() -> dict[str, Any]:
    out: dict[str, Any] = {"provider": "rumble", "search_ok": False, "download_ok": False}
    try:
        r = requests.get("https://rumble.com/search/video?q=motivation", headers=HEADERS, timeout=15)
        out["http"] = r.status_code
        out["blocked"] = ("cloudflare" in r.text.lower() or "just a moment" in r.text.lower() or r.status_code == 403)
        if r.ok and not out["blocked"]:
            out["search_ok"] = True
    except Exception as exc:
        out["error"] = str(exc)[:180]
    return out


def probe_wikimedia() -> dict[str, Any]:
    out: dict[str, Any] = {"provider": "wikimedia_commons", "search_ok": False, "download_ok": False}
    try:
        r = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": "filetype:video motivation OR speech OR lecture",
                "gsrnamespace": 6,
                "gsrlimit": 5,
                "prop": "imageinfo",
                "iiprop": "url|size|mime",
                "format": "json",
            },
            headers=HEADERS,
            timeout=15,
        )
        out["http"] = r.status_code
        pages = ((r.json().get("query") or {}).get("pages") or {}) if r.ok else {}
        out["count"] = len(pages)
        if pages:
            out["search_ok"] = True
            for p in pages.values():
                ii = (p.get("imageinfo") or [{}])[0]
                u = ii.get("url")
                if u:
                    hr = requests.head(u, allow_redirects=True, headers=HEADERS, timeout=15)
                    out["sample"] = {"title": p.get("title"), "mime": ii.get("mime"), "dl_status": hr.status_code, "url": u[:140]}
                    if hr.status_code in (200, 206):
                        out["download_ok"] = True
                        break
    except Exception as exc:
        out["error"] = str(exc)[:180]
    return out


def main() -> int:
    results = [
        probe_dailymotion(),
        probe_archive_org(),
        probe_peertube(),
        probe_odysee(),
        probe_ted(),
        probe_rumble(),
        probe_wikimedia(),
    ]
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
