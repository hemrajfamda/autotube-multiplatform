"""Configuration loader, logging setup, and persistent state helpers.

100% free, zero-API-key configuration: only Telegram bot credentials and local
processing preferences are required.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - fallback when dotenv isn't installed
    load_dotenv = None


BASE_DIR = Path(__file__).resolve().parent
STATE_DIR = BASE_DIR / "state"
PROCESSED_STATE_FILE = STATE_DIR / "processed.json"
OUTPUTS_DIR = BASE_DIR / "outputs"
DOWNLOADS_DIR = BASE_DIR / "downloads"
CACHE_DIR = BASE_DIR / "cache"
LOGS_DIR = BASE_DIR / "logs"
LOG_FILE = LOGS_DIR / "clipper.log"

_STATE_LOCK = threading.Lock()


def _fallback_load_env(env_path: Path) -> None:
    """Minimal .env parser used only if python-dotenv is not installed."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _load_dotenv_file() -> None:
    env_path = BASE_DIR / ".env"
    if load_dotenv is not None:
        load_dotenv(dotenv_path=env_path, override=False)
    else:
        _fallback_load_env(env_path)


def _get_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _get_int(name: str, default: int, min_val: int | None = None, max_val: int | None = None) -> int:
    raw = os.getenv(name)
    try:
        val = int(raw.strip()) if raw is not None and raw.strip() != "" else default
    except ValueError:
        val = default
    if min_val is not None:
        val = max(min_val, val)
    if max_val is not None:
        val = min(max_val, val)
    return val


def _get_float(name: str, default: float, min_val: float | None = None, max_val: float | None = None) -> float:
    raw = os.getenv(name)
    try:
        val = float(raw.strip()) if raw is not None and raw.strip() != "" else default
    except ValueError:
        val = default
    if min_val is not None:
        val = max(min_val, val)
    if max_val is not None:
        val = min(max_val, val)
    return val


def _get_list(name: str, default: str) -> list[str]:
    raw = os.getenv(name, default)
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return items if items else [item.strip() for item in default.split(",") if item.strip()]


def _get_int_set(name: str) -> set[int]:
    raw = os.getenv(name, "").strip()
    result: set[int] = set()
    if not raw:
        return result
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            result.add(int(part))
        except ValueError:
            continue
    return result


@dataclass
class Settings:
    """Application settings loaded from environment variables / .env file."""

    # Telegram delivery (free via @BotFather)
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    allowed_user_ids: set[int] = field(default_factory=set)

    # Auto-discovery
    video_providers: list[str] = field(
        default_factory=lambda: [
            "dailymotion",
            "peertube",
            "archive_org",
            "youtube",
        ]
    )
    niche_queries: list[str] = field(
        default_factory=lambda: [
            "hindi motivation podcast",
            "motivational speech hindi",
            "self improvement podcast hindi",
        ]
    )
    daily_video_count: int = 2
    discover_search_limit: int = 20
    min_video_minutes: int = 10
    max_video_minutes: int = 120

    # Clipping parameters
    clips_per_video: int = 5
    clip_min_seconds: int = 25
    clip_max_seconds: int = 55
    dead_air_pause_seconds: float = 0.7

    # Local transcription
    whisper_model: str = "small"
    whisper_device: str = "auto"
    whisper_compute_type: str = "auto"

    # Optional Netscape-format cookies.txt path for authenticated yt-dlp YouTube access
    youtube_cookies_file: str = ""

    # Optional local Ollama re-ranking (zero API key, zero cost)
    use_ollama: bool = False
    ollama_model: str = "llama3.2"
    ollama_base_url: str = "http://localhost:11434"

    # Captions & render
    caption_font: str = "Montserrat ExtraBold"
    caption_highlight_color: str = "&H0000D4FF&"
    caption_primary_color: str = "&H00FFFFFF&"
    caption_outline_color: str = "&H00000000&"
    caption_font_size: int = 72
    caption_words_per_line: int = 4
    output_width: int = 1080
    output_height: int = 1920
    output_fps: int = 30
    video_crf: int = 23
    fallback_crf: int = 29
    max_file_size_mb: float = 48.0
    audio_bitrate: str = "128k"
    target_lufs: float = -14.0

    # Cleanup & storage
    cleanup_after_send: bool = True
    keep_downloads: bool = False
    max_retries: int = 3

    # Paths
    base_dir: Path = BASE_DIR
    state_dir: Path = STATE_DIR
    processed_state_file: Path = PROCESSED_STATE_FILE
    outputs_dir: Path = OUTPUTS_DIR
    downloads_dir: Path = DOWNLOADS_DIR
    cache_dir: Path = CACHE_DIR
    logs_dir: Path = LOGS_DIR
    log_file: Path = LOG_FILE

    def ensure_directories(self) -> None:
        """Create required runtime directories if missing."""
        for directory in (
            self.state_dir,
            self.outputs_dir,
            self.downloads_dir,
            self.cache_dir,
            self.logs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def validate_telegram(self) -> None:
        """Raise ValueError if Telegram credentials are missing or placeholder."""
        token = self.telegram_bot_token.strip()
        chat_id = self.telegram_chat_id.strip()
        if not token or token == "your_telegram_bot_token_here":
            raise ValueError(
                "TELEGRAM_BOT_TOKEN is not configured. Create a free bot with @BotFather and set it in .env."
            )
        if not chat_id:
            raise ValueError(
                "TELEGRAM_CHAT_ID is not configured. Add your target Telegram Group ID to .env."
            )


    def get_valid_cookies_path(self) -> str | None:
        """Return cookies.txt path if configured, exists, and is non-empty."""
        raw = (self.youtube_cookies_file or "").strip()
        if not raw:
            return None
        path = Path(raw).expanduser()
        if path.is_file() and path.stat().st_size > 0:
            return str(path)
        return None


def normalize_cookies_to_netscape(raw_text: str) -> tuple[str, str, int]:
    """Convert Netscape, JSON array (Cookie-Editor), or Cookie header text to Netscape format.

    Returns:
        (netscape_text, detected_format, cookie_count)
    """
    text = (raw_text or "").strip().lstrip("\ufeff")
    if not text:
        return "", "empty", 0

    def _netscape_line(
        domain: str,
        path: str,
        secure: bool,
        expiry: int,
        name: str,
        value: str,
    ) -> str:
        dom = (domain or ".youtube.com").strip()
        if not dom:
            dom = ".youtube.com"
        include_sub = "TRUE" if dom.startswith(".") else "FALSE"
        p = (path or "/").strip() or "/"
        sec = "TRUE" if secure else "FALSE"
        exp = str(max(0, int(expiry)))
        return f"{dom}\t{include_sub}\t{p}\t{sec}\t{exp}\t{name}\t{value}"

    # 1. JSON format (Cookie-Editor / EditThisCookie exports)
    if text.startswith("[") or text.startswith("{"):
        try:
            parsed = json.loads(text)
            cookie_list: list[Any]
            if isinstance(parsed, list):
                cookie_list = parsed
            elif isinstance(parsed, dict) and isinstance(parsed.get("cookies"), list):
                cookie_list = parsed["cookies"]
            else:
                cookie_list = []

            lines: list[str] = []
            for item in cookie_list:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                value = str(item.get("value") if item.get("value") is not None else "")
                if not name:
                    continue
                domain = str(item.get("domain") or ".youtube.com").strip()
                if item.get("hostOnly") is True and domain.startswith("."):
                    domain = domain.lstrip(".")
                path = str(item.get("path") or "/")
                secure = bool(item.get("secure", name.startswith(("__Secure-", "__Host-"))))
                raw_exp = item.get("expirationDate") or item.get("expires") or 0
                try:
                    expiry = int(float(raw_exp))
                except (TypeError, ValueError):
                    expiry = 0
                lines.append(_netscape_line(domain, path, secure, expiry, name, value))

            if lines:
                return "# Netscape HTTP Cookie File\n" + "\n".join(lines) + "\n", "json", len(lines)
        except json.JSONDecodeError:
            pass

    # 2. Existing Netscape tab-separated format
    tab_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#HttpOnly_"):
            tab_lines.append(line)
            continue
        if line.startswith("#"):
            continue
        parts = raw_line.split("\t")
        if len(parts) >= 7:
            tab_lines.append(raw_line.rstrip("\r\n"))
    if tab_lines:
        return "# Netscape HTTP Cookie File\n" + "\n".join(tab_lines) + "\n", "netscape", len(tab_lines)

    # 3. Single-line Cookie header format: "Cookie: SID=...; HSID=...; ..."
    header = text
    if header.lower().startswith("cookie:"):
        header = header.split(":", 1)[1].strip()
    if "=" in header:
        # Support semicolon-separated pairs or newline-separated key=value pairs
        sep_text = header.replace("\n", ";")
        lines = []
        for pair in sep_text.split(";"):
            pair = pair.strip()
            if not pair or "=" not in pair:
                continue
            name, value = pair.split("=", 1)
            name = name.strip()
            value = value.strip()
            if not name or " " in name:
                continue
            secure = name.startswith(("__Secure-", "__Host-", "SAPISID", "SSID"))
            lines.append(_netscape_line(".youtube.com", "/", secure, 0, name, value))
        if lines:
            return "# Netscape HTTP Cookie File\n" + "\n".join(lines) + "\n", "header", len(lines)

    return text + "\n", "unknown", 0


def load_settings() -> Settings:
    """Load and normalize Settings from .env and process environment."""
    _load_dotenv_file()

    clip_min = _get_int("CLIP_MIN_SECONDS", 25, min_val=10, max_val=180)
    clip_max = _get_int("CLIP_MAX_SECONDS", 55, min_val=clip_min + 5, max_val=300)
    min_vid = _get_int("MIN_VIDEO_MINUTES", 10, min_val=1, max_val=240)
    max_vid = _get_int("MAX_VIDEO_MINUTES", 120, min_val=min_vid + 1, max_val=600)

    settings = Settings(
        telegram_bot_token=(
            os.getenv("CLIPPER_TELEGRAM_BOT_TOKEN", "").strip()
            or os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        ),
        telegram_chat_id=(
            os.getenv("CLIPPER_TELEGRAM_CHAT_ID", "").strip()
            or os.getenv("TELEGRAM_CHAT_ID", "").strip()
        ),
        allowed_user_ids=_get_int_set("ALLOWED_USER_IDS"),
        video_providers=[
            p.lower()
            for p in _get_list(
                "VIDEO_PROVIDERS",
                "dailymotion,peertube,archive_org,youtube",
            )
        ],
        niche_queries=_get_list(
            "NICHE_QUERIES",
            "hindi motivation podcast,motivational speech hindi,self improvement podcast hindi",
        ),
        daily_video_count=_get_int("DAILY_VIDEO_COUNT", 2, min_val=1, max_val=20),
        discover_search_limit=_get_int("DISCOVER_SEARCH_LIMIT", 20, min_val=5, max_val=50),
        min_video_minutes=min_vid,
        max_video_minutes=max_vid,
        clips_per_video=_get_int("CLIPS_PER_VIDEO", 5, min_val=1, max_val=20),
        clip_min_seconds=clip_min,
        clip_max_seconds=clip_max,
        dead_air_pause_seconds=_get_float("DEAD_AIR_PAUSE_SECONDS", 0.7, min_val=0.3, max_val=5.0),
        whisper_model=os.getenv("WHISPER_MODEL", "small").strip() or "small",
        whisper_device=os.getenv("WHISPER_DEVICE", "auto").strip() or "auto",
        whisper_compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "auto").strip() or "auto",
        youtube_cookies_file=os.getenv("YOUTUBE_COOKIES_FILE", "").strip(),
        use_ollama=_get_bool("USE_OLLAMA", False),
        ollama_model=os.getenv("OLLAMA_MODEL", "llama3.2").strip() or "llama3.2",
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").strip().rstrip("/"),
        caption_font=os.getenv("CAPTION_FONT", "Montserrat ExtraBold").strip() or "Montserrat ExtraBold",
        caption_highlight_color=os.getenv("CAPTION_HIGHLIGHT_COLOR", "&H0000D4FF&").strip() or "&H0000D4FF&",
        cleanup_after_send=_get_bool("CLEANUP_AFTER_SEND", True),
        keep_downloads=_get_bool("KEEP_DOWNLOADS", False),
    )
    settings.ensure_directories()
    return settings


def setup_logging(log_file: Path = LOG_FILE, level: int = logging.INFO) -> logging.Logger:
    """Configure rotating file logging and console output."""
    log_file.parent.mkdir(parents=True, exist_ok=True)

    root_logger = logging.getLogger("auto_clipper")
    if root_logger.handlers:
        return root_logger

    root_logger.setLevel(level)
    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)
    root_logger.propagate = False
    return root_logger


def _default_state() -> dict[str, Any]:
    return {
        "processed_videos": {},
        "total_clips_sent": 0,
        "last_run_at": None,
    }


def load_processed_state(state_file: Path = PROCESSED_STATE_FILE) -> dict[str, Any]:
    """Load deduplication history from state/processed.json safely."""
    with _STATE_LOCK:
        if not state_file.exists():
            return _default_state()
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return _default_state()
            data.setdefault("processed_videos", {})
            data.setdefault("total_clips_sent", 0)
            data.setdefault("last_run_at", None)
            return data
        except (OSError, json.JSONDecodeError):
            return _default_state()


def save_processed_state(state: dict[str, Any], state_file: Path = PROCESSED_STATE_FILE) -> None:
    """Atomically write deduplication history to state/processed.json."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    with _STATE_LOCK:
        fd, tmp_path = tempfile.mkstemp(prefix="processed_", suffix=".json", dir=str(state_file.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                json.dump(state, tmp_file, indent=2, ensure_ascii=False)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, state_file)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise


def get_processed_ids(state_file: Path = PROCESSED_STATE_FILE) -> set[str]:
    """Return the set of already-processed video IDs."""
    state = load_processed_state(state_file)
    return set(state.get("processed_videos", {}).keys())


def mark_video_processed(
    video_id: str,
    title: str,
    channel_name: str,
    url: str,
    clips_sent: int,
    state_file: Path = PROCESSED_STATE_FILE,
    status: str = "completed",
) -> None:
    """Record a processed video ID and increment total clip count."""
    now_iso = datetime.now(timezone.utc).isoformat()
    state = load_processed_state(state_file)
    state.setdefault("processed_videos", {})[video_id] = {
        "title": title,
        "channel_name": channel_name,
        "url": url,
        "clips_sent": clips_sent,
        "status": status,
        "processed_at": now_iso,
    }
    state["total_clips_sent"] = int(state.get("total_clips_sent", 0)) + int(clips_sent)
    state["last_run_at"] = now_iso
    save_processed_state(state, state_file)
