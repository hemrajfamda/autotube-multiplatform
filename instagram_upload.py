"""Instagram Reels publisher using the official Meta Instagram Graph API.

Workflow:
1. Validate META_ACCESS_TOKEN and META_IG_USER_ID (Professional Business/Creator account).
2. Upload local MP4 to configured public media host (Cloudinary, S3, or Cloudflare R2).
3. Create REELS media container: POST /{ig_user_id}/media.
4. Poll container processing status: GET /{creation_id}?fields=status_code,status.
5. Publish Reel: POST /{ig_user_id}/media_publish.
6. Fetch Reel permalink: GET /{media_id}?fields=permalink.
7. Clean up temporary hosted video file.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Dict, Optional

import requests

from config import AppConfig
from media_host import BaseMediaHost, MediaHostError, create_media_host

logger = logging.getLogger(__name__)

GRAPH_API_BASE = "https://graph.facebook.com"


class InstagramUploadError(RuntimeError):
    """Raised when Instagram Graph API Reel publishing fails."""


def _graph_url(version: str, path: str) -> str:
    v = version.strip().lstrip("/")
    if not v.startswith("v"):
        v = f"v{v}"
    return f"{GRAPH_API_BASE}/{v}/{path.lstrip('/')}"


def upload_to_instagram_reels(
    config: AppConfig,
    video_path: Path,
    caption: str = "",
    media_host: Optional[BaseMediaHost] = None,
) -> Dict[str, str]:
    """Publish an MP4 video as an Instagram Reel via Meta Graph API."""
    if not config.meta_access_token or not config.meta_ig_user_id:
        raise InstagramUploadError(
            "Instagram Reels upload requires META_ACCESS_TOKEN and META_IG_USER_ID "
            "(for an Instagram Professional Business/Creator account connected to a Facebook Page)."
        )
    if not video_path.exists():
        raise InstagramUploadError(f"Local video file does not exist: {video_path}")

    # Step 1: Host video at a real public HTTPS URL
    try:
        host = media_host or create_media_host(config)
        public_video_url, remote_id = host.upload_video(video_path)
    except MediaHostError as exc:
        raise InstagramUploadError(f"Public media hosting required for Instagram Reels: {exc}") from exc

    ig_cfg = config.instagram or {}
    share_to_feed = bool(ig_cfg.get("share_to_feed", True))
    poll_interval = int(ig_cfg.get("poll_interval_seconds", 10))
    max_polls = int(ig_cfg.get("max_poll_attempts", 30))
    cleanup_after = bool(ig_cfg.get("cleanup_hosted_media_after_publish", True))
    version = config.meta_graph_version

    try:
        # Step 2: Create REELS container
        create_url = _graph_url(version, f"{config.meta_ig_user_id}/media")
        create_payload = {
            "media_type": "REELS",
            "video_url": public_video_url,
            "caption": (caption or "")[:2200],
            "share_to_feed": "true" if share_to_feed else "false",
            "access_token": config.meta_access_token,
        }
        create_resp = requests.post(create_url, data=create_payload, timeout=60)
        create_data = create_resp.json()
        if create_resp.status_code >= 400 or "id" not in create_data:
            err = create_data.get("error", {}).get("message", create_resp.text)
            raise InstagramUploadError(f"Instagram container creation failed: {err}")

        creation_id = create_data["id"]
        logger.info("Created Instagram Reels container: %s", creation_id)

        # Step 3: Poll container status until FINISHED
        status_url = _graph_url(version, creation_id)
        finished = False
        for poll_num in range(1, max_polls + 1):
            st_resp = requests.get(
                status_url,
                params={
                    "fields": "status_code,status",
                    "access_token": config.meta_access_token,
                },
                timeout=30,
            )
            st_data = st_resp.json()
            if st_resp.status_code >= 400:
                err = st_data.get("error", {}).get("message", st_resp.text)
                raise InstagramUploadError(f"Instagram status check failed: {err}")

            status_code = str(st_data.get("status_code", "")).upper()
            logger.info("Instagram container %s poll %d/%d: %s", creation_id, poll_num, max_polls, status_code)

            if status_code == "FINISHED":
                finished = True
                break
            if status_code in ("ERROR", "EXPIRED"):
                detail = st_data.get("status") or status_code
                raise InstagramUploadError(f"Instagram media processing failed: {detail}")

            time.sleep(poll_interval)

        if not finished:
            raise InstagramUploadError(
                f"Instagram container {creation_id} did not finish processing within "
                f"{max_polls * poll_interval} seconds."
            )

        # Step 4: Publish the Reel
        publish_url = _graph_url(version, f"{config.meta_ig_user_id}/media_publish")
        pub_resp = requests.post(
            publish_url,
            data={
                "creation_id": creation_id,
                "access_token": config.meta_access_token,
            },
            timeout=60,
        )
        pub_data = pub_resp.json()
        if pub_resp.status_code >= 400 or "id" not in pub_data:
            err = pub_data.get("error", {}).get("message", pub_resp.text)
            raise InstagramUploadError(f"Instagram media_publish failed: {err}")

        media_id = pub_data["id"]

        # Step 5: Fetch permalink if available
        permalink = ""
        try:
            link_resp = requests.get(
                _graph_url(version, media_id),
                params={"fields": "permalink", "access_token": config.meta_access_token},
                timeout=30,
            )
            if link_resp.status_code < 400:
                permalink = link_resp.json().get("permalink", "")
        except Exception as exc:
            logger.warning("Could not fetch Instagram permalink for %s: %s", media_id, exc)

        return {
            "status": "SUCCESS",
            "video_id": media_id,
            "url": permalink or f"https://www.instagram.com/reel/{media_id}/",
            "error": "",
        }
    finally:
        if cleanup_after:
            host.delete_video(remote_id)
