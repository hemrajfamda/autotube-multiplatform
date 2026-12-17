"""Facebook Page video publisher using the official Meta Graph API.

NOTE: Meta's official Graph API supports publishing videos to Facebook Pages
(requires a Page Access Token with `pages_manage_posts` / `publish_video` permissions).
Personal Facebook profile publishing is NOT supported by the official Graph API.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Dict

import requests

from config import AppConfig
from youtube_upload import title_from_filename

logger = logging.getLogger(__name__)

GRAPH_VIDEO_BASE = "https://graph-video.facebook.com"


class FacebookUploadError(RuntimeError):
    """Raised when Facebook Page video publishing fails."""


def _video_endpoint(version: str, page_id: str) -> str:
    v = version.strip().lstrip("/")
    if not v.startswith("v"):
        v = f"v{v}"
    return f"{GRAPH_VIDEO_BASE}/{v}/{page_id}/videos"


def _upload_simple(
    endpoint: str,
    access_token: str,
    video_path: Path,
    title: str,
    description: str,
) -> str:
    with video_path.open("rb") as fh:
        resp = requests.post(
            endpoint,
            data={
                "access_token": access_token,
                "title": title,
                "description": description,
            },
            files={"source": (video_path.name, fh, "video/mp4")},
            timeout=300,
        )
    data = resp.json()
    if resp.status_code >= 400 or "id" not in data:
        err = data.get("error", {}).get("message", resp.text)
        raise FacebookUploadError(f"Facebook simple upload failed: {err}")
    return str(data["id"])


def _upload_resumable(
    endpoint: str,
    access_token: str,
    video_path: Path,
    title: str,
    description: str,
) -> str:
    """Meta 3-phase resumable video upload (start -> transfer -> finish)."""
    file_size = video_path.stat().st_size

    # Phase 1: Start
    start_resp = requests.post(
        endpoint,
        data={
            "upload_phase": "start",
            "file_size": str(file_size),
            "access_token": access_token,
        },
        timeout=60,
    )
    start_data = start_resp.json()
    if start_resp.status_code >= 400 or "upload_session_id" not in start_data:
        err = start_data.get("error", {}).get("message", start_resp.text)
        raise FacebookUploadError(f"Facebook resumable start failed: {err}")

    session_id = start_data["upload_session_id"]
    video_id = str(start_data.get("video_id", ""))
    start_offset = int(start_data["start_offset"])
    end_offset = int(start_data["end_offset"])

    # Phase 2: Transfer chunks
    with video_path.open("rb") as fh:
        while start_offset < end_offset:
            fh.seek(start_offset)
            chunk = fh.read(end_offset - start_offset)
            tr_resp = requests.post(
                endpoint,
                data={
                    "upload_phase": "transfer",
                    "upload_session_id": session_id,
                    "start_offset": str(start_offset),
                    "access_token": access_token,
                },
                files={"video_file_chunk": (video_path.name, chunk, "application/octet-stream")},
                timeout=300,
            )
            tr_data = tr_resp.json()
            if tr_resp.status_code >= 400 or "start_offset" not in tr_data:
                err = tr_data.get("error", {}).get("message", tr_resp.text)
                raise FacebookUploadError(f"Facebook resumable transfer failed: {err}")
            start_offset = int(tr_data["start_offset"])
            end_offset = int(tr_data["end_offset"])

    # Phase 3: Finish
    fin_resp = requests.post(
        endpoint,
        data={
            "upload_phase": "finish",
            "upload_session_id": session_id,
            "title": title,
            "description": description,
            "access_token": access_token,
        },
        timeout=60,
    )
    fin_data = fin_resp.json()
    if fin_resp.status_code >= 400 or not fin_data.get("success", False):
        err = fin_data.get("error", {}).get("message", fin_resp.text)
        raise FacebookUploadError(f"Facebook resumable finish failed: {err}")

    return video_id or str(fin_data.get("video_id", ""))


def upload_to_facebook_page(
    config: AppConfig,
    video_path: Path,
    file_name: str,
    caption: str = "",
    max_retries: int = 3,
) -> Dict[str, str]:
    """Upload an MP4 video to a Facebook Page via Meta Graph API with retries."""
    if not config.meta_access_token or not config.meta_page_id:
        raise FacebookUploadError(
            "Facebook Page upload requires META_ACCESS_TOKEN (Page Access Token) and META_PAGE_ID."
        )
    if not video_path.exists():
        raise FacebookUploadError(f"Local video file does not exist: {video_path}")

    endpoint = _video_endpoint(config.meta_graph_version, config.meta_page_id)
    title = title_from_filename(file_name)
    description = (caption or "").strip() or title
    threshold = int((config.facebook or {}).get("resumable_threshold_bytes", 50 * 1024 * 1024))
    use_resumable = video_path.stat().st_size > threshold

    last_err = None
    for attempt in range(1, max_retries + 1):
        try:
            if use_resumable:
                video_id = _upload_resumable(
                    endpoint=endpoint,
                    access_token=config.meta_access_token,
                    video_path=video_path,
                    title=title,
                    description=description,
                )
            else:
                video_id = _upload_simple(
                    endpoint=endpoint,
                    access_token=config.meta_access_token,
                    video_path=video_path,
                    title=title,
                    description=description,
                )

            return {
                "status": "SUCCESS",
                "video_id": video_id,
                "url": f"https://www.facebook.com/{config.meta_page_id}/videos/{video_id}/",
                "error": "",
            }
        except Exception as exc:
            last_err = exc
            logger.warning("Facebook upload attempt %d/%d failed: %s", attempt, max_retries, exc)
            if attempt < max_retries:
                time.sleep(5 * attempt)

    raise FacebookUploadError(f"Facebook Page upload failed after {max_retries} attempts: {last_err}")
