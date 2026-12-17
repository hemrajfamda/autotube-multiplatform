"""Centralized configuration and environment secret loader for AutoTube MultiPlatform."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config.json"


@dataclass
class AppConfig:
    project_name: str = "AutoTube MultiPlatform Automation"
    timezone: str = "Asia/Kolkata"
    queue_mode: str = "scheduled"  # "scheduled" or "continuous"
    schedule_slots: List[str] = field(default_factory=lambda: ["09:00", "13:00", "15:00", "18:00"])
    continuous_mode_delay_seconds: int = 60
    max_jobs_per_run: int = 1
    max_retries: int = 3
    retry_backoff_minutes: int = 15
    stale_processing_timeout_minutes: int = 45
    sheet_name: str = "queue"
    settings_sheet_name: str = "settings"
    temp_download_dir: str = "tmp_downloads"
    telegram_bot_api_max_bytes: int = 20 * 1024 * 1024  # 20 MB
    platforms: Dict[str, bool] = field(
        default_factory=lambda: {"youtube": True, "instagram": True, "facebook": True}
    )
    youtube: Dict[str, Any] = field(default_factory=dict)
    instagram: Dict[str, Any] = field(default_factory=dict)
    facebook: Dict[str, Any] = field(default_factory=dict)
    media_host: Dict[str, Any] = field(default_factory=dict)

    # Secrets loaded from environment variables (never hardcoded)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_api_id: str = ""
    telegram_api_hash: str = ""
    telethon_session: str = ""
    google_sheet_id: str = ""
    google_service_account_json: str = ""
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_refresh_token: str = ""
    meta_access_token: str = ""
    meta_ig_user_id: str = ""
    meta_page_id: str = ""
    meta_graph_version: str = "v21.0"

    # Media host secrets
    media_host_provider: str = ""
    cloudinary_cloud_name: str = ""
    media_host_api_key: str = ""
    media_host_secret: str = ""
    s3_bucket_name: str = ""
    s3_region: str = "auto"
    s3_endpoint_url: str = ""
    s3_public_base_url: str = ""

    def enabled_platforms(self) -> List[str]:
        return [name for name, enabled in self.platforms.items() if enabled]


def load_config(config_path: str | Path | None = None) -> AppConfig:
    """Load config.json and overlay environment variables."""
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    raw: Dict[str, Any] = {}
    if path.exists():
        with path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)

    cfg = AppConfig(
        project_name=raw.get("project_name", "AutoTube MultiPlatform Automation"),
        timezone=os.getenv("AUTOTUBE_TIMEZONE", raw.get("timezone", "Asia/Kolkata")),
        queue_mode=os.getenv("AUTOTUBE_QUEUE_MODE", raw.get("queue_mode", "scheduled")).lower(),
        schedule_slots=raw.get("schedule_slots", ["09:00", "13:00", "15:00", "18:00"]),
        continuous_mode_delay_seconds=int(
            os.getenv("AUTOTUBE_CONTINUOUS_DELAY", raw.get("continuous_mode_delay_seconds", 60))
        ),
        max_jobs_per_run=int(os.getenv("AUTOTUBE_MAX_JOBS_PER_RUN", raw.get("max_jobs_per_run", 1))),
        max_retries=int(os.getenv("AUTOTUBE_MAX_RETRIES", raw.get("max_retries", 3))),
        retry_backoff_minutes=int(raw.get("retry_backoff_minutes", 15)),
        stale_processing_timeout_minutes=int(raw.get("stale_processing_timeout_minutes", 45)),
        sheet_name=raw.get("sheet_name", "queue"),
        settings_sheet_name=raw.get("settings_sheet_name", "settings"),
        temp_download_dir=raw.get("temp_download_dir", "tmp_downloads"),
        telegram_bot_api_max_bytes=int(raw.get("telegram_bot_api_max_bytes", 20 * 1024 * 1024)),
        platforms=raw.get("platforms", {"youtube": True, "instagram": True, "facebook": True}),
        youtube=raw.get("youtube", {}),
        instagram=raw.get("instagram", {}),
        facebook=raw.get("facebook", {}),
        media_host=raw.get("media_host", {}),
        # Environment secrets
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        telegram_api_id=os.getenv("TELEGRAM_API_ID", "").strip(),
        telegram_api_hash=os.getenv("TELEGRAM_API_HASH", "").strip(),
        telethon_session=os.getenv("TELETHON_SESSION", "").strip(),
        google_sheet_id=os.getenv("GOOGLE_SHEET_ID", "").strip(),
        google_service_account_json=os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip(),
        youtube_client_id=os.getenv("YOUTUBE_CLIENT_ID", "").strip(),
        youtube_client_secret=os.getenv("YOUTUBE_CLIENT_SECRET", "").strip(),
        youtube_refresh_token=os.getenv("YOUTUBE_REFRESH_TOKEN", "").strip(),
        meta_access_token=os.getenv("META_ACCESS_TOKEN", "").strip(),
        meta_ig_user_id=os.getenv("META_IG_USER_ID", "").strip(),
        meta_page_id=os.getenv("META_PAGE_ID", "").strip(),
        meta_graph_version=os.getenv("META_GRAPH_VERSION", "v21.0").strip() or "v21.0",
        media_host_provider=os.getenv(
            "MEDIA_HOST_PROVIDER", raw.get("media_host", {}).get("provider", "cloudinary")
        ).strip().lower(),
        cloudinary_cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME", "").strip(),
        media_host_api_key=os.getenv("MEDIA_HOST_API_KEY", "").strip(),
        media_host_secret=os.getenv("MEDIA_HOST_SECRET", "").strip(),
        s3_bucket_name=os.getenv("S3_BUCKET_NAME", "").strip(),
        s3_region=os.getenv("S3_REGION", "auto").strip() or "auto",
        s3_endpoint_url=os.getenv("S3_ENDPOINT_URL", "").strip(),
        s3_public_base_url=os.getenv("S3_PUBLIC_BASE_URL", "").strip(),
    )

    if cfg.queue_mode not in ("scheduled", "continuous"):
        raise ValueError(f"Invalid queue_mode: {cfg.queue_mode}. Must be 'scheduled' or 'continuous'.")

    return cfg
