"""Resilient yt-dlp downloader for 1080p MP4 video, subtitles, and 16 kHz WAV audio."""

from __future__ import annotations

import logging
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config import Settings

logger = logging.getLogger("auto_clipper.download")


@dataclass
class DownloadResult:
    """Artifacts produced by downloading a source video."""

    video_id: str
    url: str
    title: str
    channel_name: str
    duration: int
    video_path: Path | None = None
    subtitle_paths: list[Path] = field(default_factory=list)
    audio_path: Path | None = None


def _collect_subtitles(video_dir: Path, video_id: str) -> list[Path]:
    """Locate downloaded json3/vtt subtitle files sorted by preference (manual hi/en first)."""
    candidates: list[Path] = []
    for ext in ("*.json3", "*.vtt"):
        candidates.extend(video_dir.glob(f"{video_id}{ext}"))

    def sort_key(path: Path) -> tuple[int, int, str]:
        name = path.name.lower()
        # Prefer json3 over vtt because json3 carries precise per-word offsets
        fmt_rank = 0 if name.endswith(".json3") else 1
        if ".hi." in name or ".hi-orig." in name:
            lang_rank = 0
        elif ".en." in name or ".en-orig." in name:
            lang_rank = 1
        else:
            lang_rank = 2
        return (fmt_rank, lang_rank, name)

    return sorted(set(candidates), key=sort_key)


def _find_video_file(video_dir: Path, video_id: str) -> Path | None:
    """Locate the downloaded MP4/MKV/WEBM video file."""
    preferred = video_dir / f"{video_id}.mp4"
    if preferred.exists() and preferred.stat().st_size > 0:
        return preferred
    for ext in ("mp4", "mkv", "webm", "mov"):
        matches = list(video_dir.glob(f"{video_id}*.{ext}"))
        for match in matches:
            if match.stat().st_size > 0:
                return match
    return None


def fetch_video_metadata(url: str, max_retries: int = 3) -> dict[str, Any]:
    """Fetch metadata for any supported URL (YouTube, Twitch, X, etc.) without downloading."""
    try:
        import yt_dlp
    except ImportError as exc:
        raise RuntimeError("yt-dlp is not installed. Run `pip install -r requirements.txt`.") from exc

    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
    }
    last_err: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if info:
                    return info
                raise RuntimeError(f"Empty metadata returned for {url}")
        except Exception as exc:
            last_err = exc
            logger.warning("Metadata attempt %d/%d failed for %s: %s", attempt, max_retries, url, exc)
            if attempt < max_retries:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"Could not fetch metadata for {url}: {last_err}")


def download_video(
    url: str,
    settings: Settings,
    video_id_hint: str | None = None,
    subtitles_only: bool = False,
) -> DownloadResult:
    """Download up to 1080p MP4 plus hi/en subtitles with 3 retry attempts."""
    try:
        import yt_dlp
    except ImportError as exc:
        raise RuntimeError("yt-dlp is not installed. Run `pip install -r requirements.txt`.") from exc

    settings.downloads_dir.mkdir(parents=True, exist_ok=True)
    out_template = str(settings.downloads_dir / "%(id)s" / "%(id)s.%(ext)s")

    ydl_opts: dict[str, Any] = {
        "outtmpl": out_template,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "retries": settings.max_retries,
        "fragment_retries": settings.max_retries,
        "file_access_retries": settings.max_retries,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": ["hi", "hi-orig", "en", "en-orig"],
        "subtitlesformat": "json3/vtt/best",
        "socket_timeout": 30,
        "remote_components": ["ejs:github"],
    }
    cookie_path = settings.get_valid_cookies_path()
    if cookie_path:
        ydl_opts["cookiefile"] = cookie_path
        logger.info("Using cookies file for yt-dlp download.")

    if subtitles_only:
        ydl_opts["skip_download"] = True
    else:
        # Download MP4 first without failing on optional subtitle HTTP 429 errors
        ydl_opts["writesubtitles"] = False
        ydl_opts["writeautomaticsub"] = False
        ydl_opts["format"] = "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b"
        ydl_opts["format_sort"] = ["res:1080", "vcodec:h264", "acodec:aac", "fps"]
        ydl_opts["merge_output_format"] = "mp4"

    last_error: Exception | None = None
    info: dict[str, Any] | None = None
    for attempt in range(1, settings.max_retries + 1):
        try:
            logger.info(
                "Downloading %s (attempt %d/%d, subtitles_only=%s)",
                url,
                attempt,
                settings.max_retries,
                subtitles_only,
            )
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
            if info:
                break
        except Exception as exc:
            last_error = exc
            err_msg = str(exc)
            if "sign in to confirm" in err_msg.lower() and cookie_path:
                hint = (
                    "YOUTUBE_COOKIES_TXT may be expired or missing logged-in session cookies "
                    "(export full Netscape cookies.txt for youtube.com, not just VISITOR_INFO1_LIVE/PREF)."
                )
                logger.error("%s", hint)
                raise RuntimeError(f"{hint} Original error: {err_msg}") from exc
            # Fail fast on permanently unavailable/private videos
            permanent_markers = (
                "Private video",
                "Video unavailable",
                "This video has been removed",
                "Sign in to confirm your age",
                "Members-only",
            )
            if any(marker.lower() in err_msg.lower() for marker in permanent_markers):
                logger.error("Skipping permanently unavailable video %s: %s", url, err_msg)
                raise RuntimeError(f"Video unavailable: {err_msg}") from exc

            logger.warning("Download attempt %d/%d failed for %s: %s", attempt, settings.max_retries, url, exc)
            if attempt < settings.max_retries:
                backoff = min(15, 2 ** attempt)
                time.sleep(backoff)

    if not info:
        raise RuntimeError(f"Failed to download {url} after {settings.max_retries} attempts: {last_error}")

    # Best-effort separate subtitle fetch (English first, then Hindi fallback; ignores 429 cleanly)
    if not subtitles_only:
        for lang_group in (["en", "en-orig"], ["hi", "hi-orig"]):
            sub_opts = dict(ydl_opts)
            sub_opts.pop("format", None)
            sub_opts.pop("format_sort", None)
            sub_opts.pop("merge_output_format", None)
            sub_opts["skip_download"] = True
            sub_opts["writesubtitles"] = True
            sub_opts["writeautomaticsub"] = True
            sub_opts["subtitleslangs"] = lang_group
            sub_opts["ignoreerrors"] = True
            try:
                with yt_dlp.YoutubeDL(sub_opts) as ydl:
                    ydl.extract_info(url, download=True)
            except Exception as sub_exc:
                logger.warning("Optional subtitle fetch (%s) skipped: %s", lang_group, sub_exc)

    video_id = str(video_id_hint or info.get("id") or "video").strip()
    raw_info_id = str(info.get("id") or video_id).strip()
    video_dir = settings.downloads_dir / raw_info_id
    video_dir.mkdir(parents=True, exist_ok=True)

    video_path = None if subtitles_only else _find_video_file(video_dir, raw_info_id)
    if not subtitles_only and video_path is None:
        # Fallback: direct streaming HTTP download if URL points straight to an MP4
        if url.lower().split("?", 1)[0].endswith(".mp4"):
            import requests

            video_dir = settings.downloads_dir / video_id
            video_dir.mkdir(parents=True, exist_ok=True)
            direct_mp4 = video_dir / f"{video_id}.mp4"
            logger.info("Downloading direct MP4 via HTTP stream: %s", url)
            with requests.get(url, stream=True, timeout=60, headers={"User-Agent": "AutoClipper/1.0"}) as r:
                r.raise_for_status()
                with open(direct_mp4, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            f.write(chunk)
            video_path = direct_mp4
        else:
            raise RuntimeError(f"Download completed for {video_id} but output MP4 file was not found in {video_dir}.")

    subtitle_paths = _collect_subtitles(video_dir, raw_info_id)
    title = str(info.get("title") or f"Video {video_id}").strip()
    channel_name = str(
        info.get("channel") or info.get("uploader") or info.get("uploader_id") or "Unknown Creator"
    ).strip()
    duration = int(info.get("duration") or 0)
    canonical_url = str(info.get("webpage_url") or url).strip()

    logger.info(
        "Ready: [%s] '%s' | video=%s | subtitles=%d",
        video_id,
        title,
        video_path.name if video_path else "skipped",
        len(subtitle_paths),
    )

    return DownloadResult(
        video_id=video_id,
        url=canonical_url,
        title=title,
        channel_name=channel_name,
        duration=duration,
        video_path=video_path,
        subtitle_paths=subtitle_paths,
    )


def extract_wav_audio(video_path: Path, output_wav: Path, sample_rate: int = 16000) -> Path:
    """Extract mono 16 kHz PCM WAV via FFmpeg for faster-whisper and RMS energy scoring."""
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    if output_wav.exists() and output_wav.stat().st_size > 1024:
        return output_wav

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(video_path),
        "-vn",
        "-acodec",
        "pcm_s16le",
        "-ar",
        str(sample_rate),
        "-ac",
        "1",
        str(output_wav),
    ]
    logger.info("Extracting 16 kHz mono WAV: %s -> %s", video_path.name, output_wav.name)
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise RuntimeError("FFmpeg is not installed or not found on PATH.") from exc
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"FFmpeg audio extraction failed: {exc.stderr.strip()}") from exc

    return output_wav


def cleanup_download_dir(video_id: str, settings: Settings) -> None:
    """Remove downloaded source files for a video when KEEP_DOWNLOADS=false."""
    if settings.keep_downloads:
        return
    video_dir = settings.downloads_dir / video_id
    if not video_dir.exists():
        return
    import shutil

    try:
        shutil.rmtree(video_dir)
        logger.info("Cleaned up source download directory: %s", video_dir)
    except OSError as exc:
        logger.warning("Could not remove download directory %s: %s", video_dir, exc)
