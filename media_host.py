"""Public media hosting adapter for Instagram Reels publishing.

Instagram Graph API requires a publicly accessible HTTPS URL for Meta's servers
to fetch the MP4 video when creating a REELS container.

Supported providers:
  - cloudinary (CLOUDINARY_CLOUD_NAME, MEDIA_HOST_API_KEY, MEDIA_HOST_SECRET)
  - s3         (S3_BUCKET_NAME, S3_REGION, MEDIA_HOST_API_KEY, MEDIA_HOST_SECRET, optional S3_PUBLIC_BASE_URL)
  - r2         (S3_BUCKET_NAME, S3_ENDPOINT_URL, S3_PUBLIC_BASE_URL, MEDIA_HOST_API_KEY, MEDIA_HOST_SECRET)

Never fabricates or hardcodes fake public URLs. If hosting is not configured,
raises MediaHostConfigError so Instagram reports a clear failure.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Tuple

import requests

from config import AppConfig

logger = logging.getLogger(__name__)


class MediaHostError(RuntimeError):
    """Base error for public media hosting operations."""


class MediaHostConfigError(MediaHostError):
    """Raised when public media hosting credentials or provider settings are missing."""


class BaseMediaHost(ABC):
    @abstractmethod
    def upload_video(self, file_path: Path) -> Tuple[str, str]:
        """Upload local MP4 and return (public_https_url, remote_identifier)."""
        raise NotImplementedError

    @abstractmethod
    def delete_video(self, remote_identifier: str) -> None:
        """Delete the temporarily hosted MP4 after Instagram finishes publishing."""
        raise NotImplementedError


class CloudinaryMediaHost(BaseMediaHost):
    """Uploads temporary MP4 videos to Cloudinary using signed REST API."""

    def __init__(self, cloud_name: str, api_key: str, api_secret: str, folder: str = "autotube_temp") -> None:
        if not (cloud_name and api_key and api_secret):
            raise MediaHostConfigError(
                "Cloudinary media host requires CLOUDINARY_CLOUD_NAME, "
                "MEDIA_HOST_API_KEY, and MEDIA_HOST_SECRET."
            )
        self.cloud_name = cloud_name
        self.api_key = api_key
        self.api_secret = api_secret
        self.folder = folder

    def _sign(self, params: dict) -> str:
        sorted_items = sorted((k, v) for k, v in params.items() if v is not None and v != "")
        to_sign = "&".join(f"{k}={v}" for k, v in sorted_items) + self.api_secret
        return hashlib.sha1(to_sign.encode("utf-8")).hexdigest()

    def upload_video(self, file_path: Path) -> Tuple[str, str]:
        if not file_path.exists():
            raise MediaHostError(f"Video file not found: {file_path}")

        timestamp = int(time.time())
        public_id = f"autotube_{uuid.uuid4().hex[:12]}"
        sign_params = {
            "folder": self.folder,
            "public_id": public_id,
            "timestamp": timestamp,
        }
        signature = self._sign(sign_params)

        url = f"https://api.cloudinary.com/v1_1/{self.cloud_name}/video/upload"
        data = {
            "api_key": self.api_key,
            "timestamp": str(timestamp),
            "folder": self.folder,
            "public_id": public_id,
            "signature": signature,
        }

        with file_path.open("rb") as fh:
            resp = requests.post(
                url,
                data=data,
                files={"file": (file_path.name, fh, "video/mp4")},
                timeout=300,
            )

        payload = resp.json()
        if resp.status_code >= 400 or "secure_url" not in payload:
            err = payload.get("error", {}).get("message", resp.text)
            raise MediaHostError(f"Cloudinary upload failed: {err}")

        return payload["secure_url"], payload["public_id"]

    def delete_video(self, remote_identifier: str) -> None:
        if not remote_identifier:
            return
        timestamp = int(time.time())
        sign_params = {"public_id": remote_identifier, "timestamp": timestamp}
        signature = self._sign(sign_params)
        url = f"https://api.cloudinary.com/v1_1/{self.cloud_name}/video/destroy"
        try:
            resp = requests.post(
                url,
                data={
                    "api_key": self.api_key,
                    "timestamp": str(timestamp),
                    "public_id": remote_identifier,
                    "signature": signature,
                },
                timeout=30,
            )
            if resp.status_code >= 400:
                logger.warning("Cloudinary cleanup returned %s: %s", resp.status_code, resp.text)
        except Exception as exc:
            logger.warning("Cloudinary cleanup failed for %s: %s", remote_identifier, exc)


class S3CompatibleMediaHost(BaseMediaHost):
    """Supports Amazon S3 and Cloudflare R2 public buckets via boto3."""

    def __init__(
        self,
        provider: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = "us-east-1",
        endpoint_url: str = "",
        public_base_url: str = "",
        folder: str = "autotube_temp",
    ) -> None:
        if not (bucket and access_key and secret_key):
            raise MediaHostConfigError(
                f"{provider.upper()} media host requires S3_BUCKET_NAME, "
                "MEDIA_HOST_API_KEY (Access Key ID), and MEDIA_HOST_SECRET (Secret Access Key)."
            )
        if provider == "r2" and (not endpoint_url or not public_base_url):
            raise MediaHostConfigError(
                "Cloudflare R2 requires S3_ENDPOINT_URL (https://<account_id>.r2.cloudflarestorage.com) "
                "and S3_PUBLIC_BASE_URL (your public R2 custom domain or r2.dev URL)."
            )

        import boto3

        self.provider = provider
        self.bucket = bucket
        self.region = region
        self.public_base_url = public_base_url.rstrip("/")
        self.folder = folder.strip("/")

        client_kwargs = {
            "aws_access_key_id": access_key,
            "aws_secret_access_key": secret_key,
            "region_name": region,
        }
        if endpoint_url:
            client_kwargs["endpoint_url"] = endpoint_url

        self._s3 = boto3.client("s3", **client_kwargs)

    def upload_video(self, file_path: Path) -> Tuple[str, str]:
        if not file_path.exists():
            raise MediaHostError(f"Video file not found: {file_path}")

        key = f"{self.folder}/{uuid.uuid4().hex[:12]}_{file_path.name}" if self.folder else f"{uuid.uuid4().hex[:12]}_{file_path.name}"
        extra_args = {"ContentType": "video/mp4"}

        try:
            self._s3.upload_file(str(file_path), self.bucket, key, ExtraArgs=extra_args)
        except Exception as exc:
            raise MediaHostError(f"{self.provider.upper()} upload failed: {exc}") from exc

        if self.public_base_url:
            public_url = f"{self.public_base_url}/{key}"
        else:
            # Generate a 1-hour presigned HTTPS URL for S3 if no public CDN domain is set
            public_url = self._s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.bucket, "Key": key},
                ExpiresIn=3600,
            )

        return public_url, key

    def delete_video(self, remote_identifier: str) -> None:
        if not remote_identifier:
            return
        try:
            self._s3.delete_object(Bucket=self.bucket, Key=remote_identifier)
        except Exception as exc:
            logger.warning("%s cleanup failed for %s: %s", self.provider.upper(), remote_identifier, exc)


def create_media_host(config: AppConfig) -> BaseMediaHost:
    """Factory that builds the configured public media host adapter."""
    provider = (config.media_host_provider or "").strip().lower()
    folder = config.media_host.get("folder", "autotube_temp")

    if provider == "cloudinary":
        return CloudinaryMediaHost(
            cloud_name=config.cloudinary_cloud_name,
            api_key=config.media_host_api_key,
            api_secret=config.media_host_secret,
            folder=folder,
        )
    if provider in ("s3", "r2"):
        return S3CompatibleMediaHost(
            provider=provider,
            bucket=config.s3_bucket_name,
            access_key=config.media_host_api_key,
            secret_key=config.media_host_secret,
            region=config.s3_region,
            endpoint_url=config.s3_endpoint_url,
            public_base_url=config.s3_public_base_url,
            folder=folder,
        )
    raise MediaHostConfigError(
        f"Unsupported or unconfigured MEDIA_HOST_PROVIDER '{provider}'. "
        "Set MEDIA_HOST_PROVIDER to 'cloudinary', 's3', or 'r2' with valid credentials."
    )
