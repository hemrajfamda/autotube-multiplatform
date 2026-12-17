"""YouTube Data API v3 resumable MP4 uploader using OAuth 2.0 refresh tokens."""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List

from config import AppConfig

logger = logging.getLogger(__name__)

YOUTUBE_TOKEN_URI = "https://oauth2.googleapis.com/token"
YOUTUBE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
RETRIABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class YouTubeUploadError(RuntimeError):
    """Raised when YouTube credentials are invalid or upload fails."""


def title_from_filename(file_name: str, max_length: int = 100) -> str:
    """Generate a clean YouTube title from an MP4 filename."""
    stem = Path(file_name or "Untitled Video").stem
    cleaned = re.sub(r"[_\-]+", " ", stem).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        cleaned = "Untitled Video"
    return cleaned[:max_length]


def _build_youtube_client(config: AppConfig):
    if not (config.youtube_client_id and config.youtube_client_secret and config.youtube_refresh_token):
        raise YouTubeUploadError(
            "YouTube upload requires YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, "
            "and YOUTUBE_REFRESH_TOKEN environment variables."
        )

    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials(
        token=None,
        refresh_token=config.youtube_refresh_token,
        token_uri=YOUTUBE_TOKEN_URI,
        client_id=config.youtube_client_id,
        client_secret=config.youtube_client_secret,
        scopes=YOUTUBE_SCOPES,
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload_to_youtube(
    config: AppConfig,
    video_path: Path,
    file_name: str,
    caption: str = "",
    max_retries: int = 5,
) -> Dict[str, str]:
    """Upload an MP4 file to YouTube using resumable upload with transient error retries.

    Returns:
      {"status": "SUCCESS", "video_id": "...", "url": "https://youtu.be/..."}
    """
    if not video_path.exists():
        raise YouTubeUploadError(f"Local video file does not exist: {video_path}")

    youtube = _build_youtube_client(config)

    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    yt_cfg = config.youtube or {}
    title = title_from_filename(file_name)
    description = (caption or "").strip() or yt_cfg.get(
        "default_description", "Uploaded via AutoTube MultiPlatform Automation."
    )
    privacy_status = yt_cfg.get("privacy_status", "public")
    category_id = str(yt_cfg.get("category_id", "22"))
    tags: List[str] = list(yt_cfg.get("default_tags", []))
    made_for_kids = bool(yt_cfg.get("made_for_kids", False))

    body: Dict[str, Any] = {
        "snippet": {
            "title": title,
            "description": description[:5000],
            "categoryId": category_id,
        },
        "status": {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": made_for_kids,
        },
    }
    if tags:
        body["snippet"]["tags"] = tags

    media = MediaFileUpload(
        str(video_path),
        mimetype="video/mp4",
        chunksize=8 * 1024 * 1024,  # 8 MB resumable chunks
        resumable=True,
    )

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
    )

    response = None
    retry_count = 0

    while response is None:
        try:
            status, response = request.next_chunk()
            if status:
                logger.info("YouTube upload progress: %d%%", int(status.progress() * 100))
        except HttpError as exc:
            status_code = exc.resp.status if exc.resp else None
            if status_code in RETRIABLE_STATUS_CODES and retry_count < max_retries:
                retry_count += 1
                sleep_s = min(60, 2 ** retry_count)
                logger.warning(
                    "YouTube transient HTTP %s error; retrying (%d/%d) in %ds...",
                    status_code,
                    retry_count,
                    max_retries,
                    sleep_s,
                )
                time.sleep(sleep_s)
                continue
            raise YouTubeUploadError(f"YouTube API HttpError ({status_code}): {exc}") from exc
        except Exception as exc:
            if retry_count < max_retries:
                retry_count += 1
                sleep_s = min(60, 2 ** retry_count)
                logger.warning(
                    "YouTube upload network error (%s); retrying (%d/%d) in %ds...",
                    exc,
                    retry_count,
                    max_retries,
                    sleep_s,
                )
                time.sleep(sleep_s)
                continue
            raise YouTubeUploadError(f"YouTube upload failed: {exc}") from exc

    video_id = response.get("id")
    if not video_id:
        raise YouTubeUploadError(f"YouTube API did not return a video ID: {response}")

    return {
        "status": "SUCCESS",
        "video_id": video_id,
        "url": f"https://youtu.be/{video_id}",
        "error": "",
    }
