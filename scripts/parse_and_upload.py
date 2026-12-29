import asyncio
import hashlib
import json
import os
import re
import shutil
import sys
import requests

from datetime import datetime, timezone, timedelta
from pathlib import Path

from google.oauth2.credentials import Credentials
from google.oauth2 import service_account
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from googleapiclient.errors import HttpError
from telethon import TelegramClient

try:
    import zip_processor
    import meta_publisher
    import publish_instagram_playwright
except ImportError:
    from scripts import zip_processor
    from scripts import meta_publisher
    from scripts import publish_instagram_playwright

IST = timezone(timedelta(hours=5, minutes=30))

QUEUE_FILE = "queue.json"
TEMP_DIR = Path(".tmp_upload")
TEMP_ZIP_DIR = Path(".tmp_zip")
TEST_DIR = Path(".test_upload")
CONTEXT_FILE = ".autotube_run.json"
IG_PENDING_DIR = Path(".ig_pending")
IG_RESULT_FILE = Path(".ig_debug/ig_result.json")

# Strict default YouTube channel_id -> Instagram channel_key mapping.
# Override anytime via IG_CHANNEL_MAP_JSON env var (e.g. {"channel5": "hotspot_hindi"}).
DEFAULT_IG_CHANNEL_KEYS = {
    "channel1": "moon_man_india",
    "channel2": "yqrin",
    "channel3": "grow_with_book",
    "channel4": "real_mindset_with_me",
    "channel5": "hotspot_hindi",
}

SHEET_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
SHEET_HEADERS = [
    "Job ID",
    "Channel",
    "Status",
    "Title",
    "YouTube URL",
    "YouTube Video ID",
    "Visibility",
    "Chat ID",
    "Message ID",
    "File Name",
    "Created At (IST)",
    "Updated At (IST)",
    "Uploaded At (IST)",
    "Error",
    "Scheduled At (IST)",
    "FB Status",
    "FB URL",
    "IG Status",
    "IG URL"
]


# =========================================================
# BASIC HELPERS
# =========================================================

def now_ist():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def clean_str(value):
    if value is None:
        return ""
    value = str(value).strip()
    if value.lower() in ("null", "none", "undefined"):
        return ""
    return value


def clean_id(value):
    value = clean_str(value)
    if re.fullmatch(r"-?\d+\.0+", value):
        return str(int(float(value)))
    return value


def get_channel_id(payload):
    channel_id = clean_str(payload.get("channel_id"))
    if channel_id not in ("channel1", "channel2", "channel3", "channel4"):
        channel_id = "channel1"
    return channel_id


def safe_delete_file(file_path):
    if not file_path:
        return
    try:
        path = Path(file_path)
        if path.exists() and path.is_file():
            path.unlink()
            print(f"Deleted temporary file: {path}")
    except Exception as error:
        print(f"Could not delete file {file_path}: {error}")


def load_queue():
    if not os.path.exists(QUEUE_FILE):
        return {"videos": []}
    try:
        with open(QUEUE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
        if not isinstance(data.get("videos"), list):
            data["videos"] = []
        return data
    except Exception as error:
        raise RuntimeError("queue.json पढ़ने में समस्या: " + str(error))


def save_queue(data):
    temp = QUEUE_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(temp, QUEUE_FILE)


def load_event():
    path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def load_context():
    if not os.path.exists(CONTEXT_FILE):
        return {"notifications": [], "ready_job_ids": []}
    try:
        with open(CONTEXT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("notifications", [])
            data.setdefault("ready_job_ids", [])
            return data
    except Exception:
        pass
    return {"notifications": [], "ready_job_ids": []}


def save_context(context):
    with open(CONTEXT_FILE, "w", encoding="utf-8") as f:
        json.dump(context, f, ensure_ascii=False, indent=2)


def add_notification(context, chat_id, message):
    chat_id = clean_id(chat_id)
    message = clean_str(message)
    if chat_id and message:
        context.setdefault("notifications", []).append({
            "chat_id": chat_id,
            "message": message
        })


def make_job_id(chat_id, message_id):
    raw = f"{chat_id}:{message_id}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return "AT-" + digest.upper()


def find_video_by_message(queue_data, chat_id, message_id, channel_id=None):
    chat_id = clean_id(chat_id)
    message_id = clean_id(message_id)
    for item in queue_data["videos"]:
        if (
            clean_id(item.get("chat_id")) == chat_id
            and clean_id(item.get("message_id")) == message_id
        ):
            if channel_id and get_channel_id(item) != channel_id:
                continue
            return item
    return None


def find_video_by_unique_id(queue_data, file_unique_id, channel_id=None):
    file_unique_id = clean_str(file_unique_id)
    if not file_unique_id:
        return None
    for item in queue_data["videos"]:
        if clean_str(item.get("file_unique_id")) == file_unique_id:
            if channel_id and get_channel_id(item) != channel_id:
                continue
            return item
    return None


def find_video_by_hash(queue_data, file_hash, channel_id=None):
    file_hash = clean_str(file_hash)
    if not file_hash:
        return None
    for item in queue_data["videos"]:
        if item.get("status") == "failed":
            continue
        if channel_id and get_channel_id(item) != channel_id:
            continue
        if (
            clean_str(item.get("file_hash")) == file_hash
            or clean_str(item.get("raw_file_hash")) == file_hash
        ):
            return item
    return None


def find_video_by_job_or_message(queue_data, chat_id, target, channel_id=None):
    target = clean_id(target)
    chat_id = clean_id(chat_id)
    for item in queue_data["videos"]:
        if clean_id(item.get("chat_id")) != chat_id:
            continue
        if channel_id and get_channel_id(item) != channel_id:
            continue
        if (
            clean_id(item.get("job_id")) == target
            or clean_id(item.get("message_id")) == target
        ):
            return item
    return None


# =========================================================
# GOOGLE SHEETS SYNC (NON-BLOCKING)
# =========================================================

def get_sheets_service():
    # Option 1: Service Account JSON (Recommended for GitHub Actions)
    sa_json = clean_str(os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON"))
    if sa_json:
        info = json.loads(sa_json)
        creds = service_account.Credentials.from_service_account_info(
            info,
            scopes=SHEET_SCOPES
        )
        return build("sheets", "v4", credentials=creds, cache_discovery=False)

    # Option 2: Fallback to existing OAuth Refresh Token (requires spreadsheets scope)
    refresh_token = clean_str(os.environ.get("YOUTUBE_REFRESH_TOKEN"))
    client_id = clean_str(os.environ.get("YOUTUBE_CLIENT_ID"))
    client_secret = clean_str(os.environ.get("YOUTUBE_CLIENT_SECRET"))

    if refresh_token and client_id and client_secret:
        creds = Credentials(
            None,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=client_id,
            client_secret=client_secret
        )
        creds.refresh(Request())
        return build("sheets", "v4", credentials=creds, cache_discovery=False)

    raise RuntimeError(
        "Google Sheets auth missing: GOOGLE_SERVICE_ACCOUNT_JSON ya spreadsheets scope wala OAuth token set karein."
    )


def ensure_sheet_tab_exists(service, spreadsheet_id, tab_name):
    meta = service.spreadsheets().get(spreadsheetId=spreadsheet_id).execute()
    existing_tabs = [
        sheet.get("properties", {}).get("title", "")
        for sheet in meta.get("sheets", [])
    ]
    if tab_name not in existing_tabs:
        service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={
                "requests": [
                    {"addSheet": {"properties": {"title": tab_name}}}
                ]
            }
        ).execute()
        print(f"Created new Google Sheet tab: {tab_name}")


def sync_queue_to_sheet(queue_data):
    spreadsheet_id = clean_str(os.environ.get("GOOGLE_SHEETS_ID"))
    if not spreadsheet_id:
        print("Google Sheets sync skipped: GOOGLE_SHEETS_ID secret is empty.")
        return False

    tab_name = clean_str(os.environ.get("GOOGLE_SHEETS_TAB")) or "VideoQueue"

    try:
        service = get_sheets_service()
        ensure_sheet_tab_exists(service, spreadsheet_id, tab_name)

        rows = [SHEET_HEADERS]
        for v in queue_data.get("videos", []):
            rows.append([
                clean_str(v.get("job_id")),
                get_channel_id(v),
                clean_str(v.get("status")),
                clean_str(v.get("title")),
                clean_str(v.get("youtube_url")),
                clean_str(v.get("youtube_video_id")),
                clean_str(v.get("visibility")),
                clean_id(v.get("chat_id")),
                clean_id(v.get("message_id")),
                clean_str(v.get("file_name")),
                clean_str(v.get("created_at")),
                clean_str(v.get("updated_at")),
                clean_str(v.get("uploaded_at")),
                clean_str(v.get("error"))[:500],
                clean_str(v.get("scheduled_at")),
                clean_str(v.get("facebook_status")),
                clean_str(v.get("facebook_url")),
                clean_str(v.get("instagram_status")),
                clean_str(v.get("instagram_url"))
            ])

        range_clear = f"'{tab_name}'!A:S"
        range_write = f"'{tab_name}'!A1"

        service.spreadsheets().values().clear(
            spreadsheetId=spreadsheet_id,
            range=range_clear,
            body={}
        ).execute()

        service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=range_write,
            valueInputOption="RAW",
            body={"values": rows}
        ).execute()

        print(f"✅ Google Sheets synced successfully! Tab: {tab_name} | Total videos: {len(rows) - 1}")
        return True

    except Exception as error:
        print(f"⚠️ Google Sheets sync failed (YouTube pipeline unaffected): {error}")
        return False


# =========================================================
# TELEGRAM
# =========================================================

def send_telegram_message(chat_id, message):
    token = clean_str(os.environ.get("TELEGRAM_BOT_TOKEN"))
    chat_id = clean_id(chat_id)
    if not token or not chat_id:
        print("Telegram notification skipped: missing token/chat ID")
        return False
    chunks = zip_processor.split_telegram_message(message, max_len=3900)
    if not chunks:
        return False
    all_ok = True
    for chunk in chunks:
        try:
            response = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                data={
                    "chat_id": chat_id,
                    "text": chunk,
                    "disable_web_page_preview": False
                },
                timeout=30
            )
            print("Telegram notification:", response.status_code, response.text[:300])
            if not response.ok:
                all_ok = False
        except Exception as error:
            print("Telegram notification error:", error)
            all_ok = False
    return all_ok


async def download_with_telethon(chat_id, message_id, output_path):
    api_id = clean_str(os.environ.get("TELEGRAM_API_ID"))
    api_hash = clean_str(os.environ.get("TELEGRAM_API_HASH"))
    bot_token = clean_str(os.environ.get("TELEGRAM_BOT_TOKEN"))

    if not api_id or not api_hash or not bot_token:
        raise RuntimeError(
            "Large video download ke liye TELEGRAM_API_ID aur TELEGRAM_API_HASH required hain."
        )

    client = TelegramClient("bot_session", int(api_id), api_hash)
    await client.start(bot_token=bot_token)
    try:
        message = await client.get_messages(int(float(chat_id)), ids=int(float(message_id)))
        if not message or not message.media:
            raise RuntimeError("Original Telegram video message not found.")
        await client.download_media(message, file=str(output_path))
    finally:
        await client.disconnect()

    return str(output_path)


def download_telegram_video(file_id, chat_id, message_id, output_path):
    token = clean_str(os.environ.get("TELEGRAM_BOT_TOKEN"))
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN missing")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        response = requests.get(
            f"https://api.telegram.org/bot{token}/getFile",
            params={"file_id": file_id},
            timeout=30
        )
        response.raise_for_status()
        data = response.json()
        if not data.get("ok"):
            raise RuntimeError(data.get("description", "Telegram getFile failed"))

        file_path = data["result"]["file_path"]
        with requests.get(
            f"https://api.telegram.org/file/bot{token}/{file_path}",
            stream=True,
            timeout=300
        ) as download:
            download.raise_for_status()
            with open(output_path, "wb") as output:
                for chunk in download.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        output.write(chunk)

        if not output_path.exists() or output_path.stat().st_size <= 0:
            raise RuntimeError("Downloaded video is empty.")
        return str(output_path)

    except Exception as bot_api_error:
        print("Bot API download failed, trying Telethon:", bot_api_error)
        safe_delete_file(output_path)
        if chat_id and message_id:
            return asyncio.run(download_with_telethon(chat_id, message_id, output_path))
        raise RuntimeError("Telegram download failed: " + str(bot_api_error))


# =========================================================
# EVENT PARSING
# =========================================================

def load_event_payload():
    event = load_event()
    github_event = clean_str(os.environ.get("GITHUB_EVENT_NAME"))

    if github_event == "schedule":
        sched_channel = clean_str(os.environ.get("TARGET_CHANNEL_ID")) or clean_str((event.get("inputs") or {}).get("channel_id"))
        return "schedule", ({"channel_id": sched_channel} if sched_channel else {})

    action = clean_str(event.get("action"))
    payload = event.get("client_payload") or {}
    inputs = event.get("inputs") or {}

    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            payload = {}

    if not isinstance(payload, dict):
        payload = {}
    if not isinstance(inputs, dict):
        inputs = {}

    if action:
        return action, payload

    mode = clean_str(inputs.get("mode")) or "upload"
    if mode == "command":
        payload = dict(inputs)
        payload["command"] = inputs.get("command", "")
        return "telegram_command", payload

    if mode == "zip":
        return "telegram_zip_upload", dict(inputs)

    if mode == "meta_test":
        return "telegram_meta_test", dict(inputs)

    # Apps Script / manual workflow_dispatch with mode="upload" and no file_id
    # => Scheduled queue upload for the specified channel
    if mode == "upload" and not clean_str(inputs.get("file_id")):
        return "schedule", dict(inputs)

    payload_inputs = dict(inputs)
    if zip_processor.is_zip_payload(payload_inputs):
        return "telegram_zip_upload", payload_inputs

    return "telegram_video_upload", payload_inputs


# =========================================================
# CAPTION / METADATA
# =========================================================

def parse_caption(caption, default_visibility=""):
    return zip_processor.parse_caption_text(caption, default_visibility)


# =========================================================
# NORMAL VIDEO QUEUE (SINGLE + BATCH — ONLY ID SAVED)
# =========================================================

def prepare_video(payload, queue_data, context):
    batch_items = payload.get("videos")
    parent_channel = get_channel_id(payload)
    parent_chat_id = clean_id(payload.get("chat_id"))

    # Batch mode (jab ek saath multiple videos aayen)
    if isinstance(batch_items, list):
        added = []
        duplicates = []

        for item in batch_items:
            if not isinstance(item, dict):
                continue

            chat_id = clean_id(item.get("chat_id") or parent_chat_id)
            message_id = clean_id(item.get("message_id"))
            file_id = clean_str(item.get("file_id"))
            file_unique_id = clean_str(item.get("file_unique_id"))
            caption = clean_str(item.get("caption"))
            channel_id = get_channel_id(item) if item.get("channel_id") else parent_channel

            if not file_id or not chat_id or not message_id:
                continue

            existing = find_video_by_message(queue_data, chat_id, message_id, channel_id)
            if not existing and file_unique_id:
                existing = find_video_by_unique_id(queue_data, file_unique_id, channel_id)

            if existing:
                duplicates.append(existing.get("job_id"))
                continue

            job_id = make_job_id(chat_id, message_id)
            record = {
                "job_id": job_id,
                "id": job_id,
                "channel_id": channel_id,
                "chat_id": chat_id,
                "message_id": message_id,
                "file_id": file_id,
                "file_unique_id": file_unique_id,
                "file_name": clean_str(item.get("file_name")) or "video.mp4",
                "caption": caption,
                "title": "",
                "description": "",
                "tags": [],
                "visibility": "public",
                "status": "ready" if caption else "pending_metadata",
                "metadata_received": bool(caption),
                "youtube_video_id": "",
                "youtube_url": "",
                "error": "",
                "created_at": now_ist(),
                "updated_at": now_ist()
            }
            queue_data["videos"].append(record)
            added.append(record)

        save_queue(queue_data)

        msg = (
            "✅ Batch Queue में सेव हो गया (GitHub पर डाउनलोड नहीं किया, Telegram पर सुरक्षित है)!\n\n"
            f"Channel: {parent_channel}\n"
            f"नई वीडियो जोड़ी गईं: {len(added)}\n"
            f"पहले से मौजूद (Duplicate): {len(duplicates)}"
        )
        if added:
            msg += (
                f"\nपहली Job ID: {added[0]['job_id']}\n"
                f"आख़िरी Job ID: {added[-1]['job_id']}\n\n"
                "अब Reply या Bulk (VIDEO 1, VIDEO 2...) से Metadata भेज दें।"
            )

        add_notification(context, parent_chat_id, msg)
        return

    # Single video mode (auto-route .zip documents to the ZIP pipeline)
    if zip_processor.is_zip_payload(payload):
        context["event_type"] = "telegram_zip_upload"
        prepare_zip_upload(payload, context)
        return

    # Meta-only test mode: send a video on Telegram with #metatest in caption
    if is_meta_test_caption(payload.get("caption")):
        context["event_type"] = "telegram_meta_test"
        prepare_meta_test(payload, context)
        return

    chat_id = clean_id(payload.get("chat_id"))
    message_id = clean_id(payload.get("message_id"))
    file_id = clean_str(payload.get("file_id"))
    file_unique_id = clean_str(payload.get("file_unique_id"))
    caption = clean_str(payload.get("caption"))
    channel_id = get_channel_id(payload)

    if not file_id or not chat_id or not message_id:
        add_notification(
            context,
            chat_id,
            "⚠️ Video details missing hain. Telegram file_id/chat_id/message_id nahi mila."
        )
        return

    existing = find_video_by_message(queue_data, chat_id, message_id, channel_id)
    if not existing and file_unique_id:
        existing = find_video_by_unique_id(queue_data, file_unique_id, channel_id)

    if existing:
        add_notification(
            context,
            chat_id,
            "ℹ️ Ye video pehle se queue mein hai.\n"
            f"Job ID: {existing.get('job_id')}\n"
            f"Status: {existing.get('status')}"
        )
        return

    job_id = make_job_id(chat_id, message_id)

    record = {
        "job_id": job_id,
        "id": job_id,
        "channel_id": channel_id,
        "chat_id": chat_id,
        "message_id": message_id,
        "file_id": file_id,
        "file_unique_id": file_unique_id,
        "file_name": clean_str(payload.get("file_name")) or "video.mp4",
        "caption": caption,
        "title": "",
        "description": "",
        "tags": [],
        "visibility": "public",
        "status": "ready" if caption else "pending_metadata",
        "metadata_received": bool(caption),
        "youtube_video_id": "",
        "youtube_url": "",
        "error": "",
        "created_at": now_ist(),
        "updated_at": now_ist()
    }

    queue_data["videos"].append(record)
    save_queue(queue_data)

    add_notification(
        context,
        chat_id,
        "✅ Video Queue mein register ho gayi (GitHub par download nahi ki, Telegram par safe hai)!\n\n"
        f"Job ID: {job_id}\n"
        f"Channel: {channel_id}\n"
        f"Telegram Message ID: {message_id}\n\n"
        "Ab original video par Reply karke Title, Description aur Hashtags bhejo.\n"
        "Ya Bulk ke liye VIDEO 1, VIDEO 2 format use karo.\n"
        "Baari aane par ye seedha Telegram se lekar YouTube par upload ho jayegi."
    )


# =========================================================
# ZIP ARCHIVE PIPELINE (UNZIP + MATCH + MP4 PREVIEW + SCHEDULE)
# =========================================================

def prepare_zip_upload(payload, context):
    chat_id = clean_id(payload.get("chat_id"))
    message_id = clean_id(payload.get("message_id"))
    file_id = clean_str(payload.get("file_id"))
    file_unique_id = clean_str(payload.get("file_unique_id"))
    file_name = clean_str(payload.get("file_name")) or "batch.zip"
    caption = clean_str(payload.get("caption"))
    channel_id = get_channel_id(payload)

    if not file_id or not chat_id or not message_id:
        add_notification(
            context,
            chat_id,
            "⚠️ ZIP file details missing hain. Telegram file_id/chat_id/message_id nahi mila."
        )
        context["zip_job"] = {}
        return

    zip_job_id = make_job_id(chat_id, f"zip:{message_id}")
    context["zip_job"] = {
        "zip_job_id": zip_job_id,
        "channel_id": channel_id,
        "chat_id": chat_id,
        "message_id": message_id,
        "file_id": file_id,
        "file_unique_id": file_unique_id,
        "file_name": file_name,
        "caption": caption,
        "visibility": clean_str(payload.get("visibility")),
    }
    print(f"Prepared ZIP job {zip_job_id} ({file_name}) for {channel_id} chat {chat_id}")


def process_zip_upload(queue_data, context):
    zip_job = context.get("zip_job") or {}
    if not zip_job:
        return

    zip_job_id = clean_str(zip_job.get("zip_job_id")) or "ZIP-JOB"
    chat_id = clean_id(zip_job.get("chat_id"))
    message_id = clean_id(zip_job.get("message_id"))
    file_id = clean_str(zip_job.get("file_id"))
    file_name = clean_str(zip_job.get("file_name")) or "batch.zip"
    channel_id = get_channel_id(zip_job)
    default_visibility = clean_str(zip_job.get("visibility"))

    work_dir = TEMP_ZIP_DIR / zip_job_id
    zip_path = work_dir / "input.zip"
    extract_dir = work_dir / "extracted"
    mp4_dir = work_dir / "mp4"

    send_telegram_message(
        chat_id,
        f"📦 ZIP file receive hui: {file_name}\n"
        f"Channel: {channel_id}\n"
        f"Batch ID: {zip_job_id}\n\n"
        "⏳ Unzip, metadata matching, MP4 preview conversion aur auto-schedule banaya ja raha hai..."
    )

    try:
        work_dir.mkdir(parents=True, exist_ok=True)
        download_telegram_video(file_id, chat_id, message_id, str(zip_path))

        extracted_files = zip_processor.safe_extract_zip(zip_path, extract_dir)
        videos, metadata_files, _others = zip_processor.discover_zip_contents(extracted_files)

        if not videos:
            add_notification(
                context,
                chat_id,
                f"⚠️ ZIP file mein koi supported video nahi mili.\n"
                f"Batch ID: {zip_job_id}\n"
                f"File: {file_name}"
            )
            return

        matched_pairs = zip_processor.match_videos_with_metadata(
            videos, metadata_files, default_visibility=default_visibility
        )

        # Reserve upcoming IST schedule slots for videos that already have metadata
        # (count only those needing auto-slots)
        entries_needing_slot = 0
        for pair in matched_pairs:
            meta = pair.get("metadata")
            if meta is None:
                continue
            pref_dt = zip_processor.parse_ist_datetime(meta.get("preferred_scheduled_at", ""))
            if not pref_dt or pref_dt < datetime.now(IST):
                entries_needing_slot += 1

        auto_slots = zip_processor.compute_next_schedule_slots(
            queue_data, channel_id, entries_needing_slot
        )
        slot_cursor = 0

        added_ready = []
        added_pending = []
        duplicates = []
        failed_items = []

        for idx, pair in enumerate(matched_pairs, 1):
            v_info = pair["video"]
            meta = pair["metadata"]
            match_method = pair["match_method"]

            src_path = v_info["path"]
            rel_path = v_info["rel_path"]
            orig_name = v_info["name"]

            try:
                raw_hash = zip_processor.sha256_file(src_path)
                job_id = make_job_id(chat_id, f"zip:{message_id}:{idx}:{raw_hash[:12]}")

                # Idempotency / duplicate checks
                existing = next(
                    (item for item in queue_data["videos"] if item.get("job_id") == job_id),
                    None
                )
                if not existing:
                    existing = find_video_by_hash(queue_data, raw_hash, channel_id)
                if existing:
                    duplicates.append((orig_name, existing.get("job_id"), existing.get("status")))
                    continue

                # Convert / remux to web-friendly MP4 for Telegram preview + YouTube
                mp4_path = mp4_dir / f"{job_id}.mp4"
                final_mp4, probe_info, convert_mode = zip_processor.ensure_mp4_for_preview(
                    src_path, mp4_path
                )
                mp4_hash = zip_processor.sha256_file(final_mp4)

                existing_mp4 = find_video_by_hash(queue_data, mp4_hash, channel_id)
                if existing_mp4:
                    duplicates.append((orig_name, existing_mp4.get("job_id"), existing_mp4.get("status")))
                    safe_delete_file(final_mp4)
                    continue

                # Determine schedule time
                scheduled_at = ""
                if meta is not None:
                    pref_dt = zip_processor.parse_ist_datetime(meta.get("preferred_scheduled_at", ""))
                    if pref_dt and pref_dt >= datetime.now(IST):
                        scheduled_at = pref_dt.strftime("%Y-%m-%d %H:%M:%S")
                    elif slot_cursor < len(auto_slots):
                        scheduled_at = auto_slots[slot_cursor]
                        slot_cursor += 1

                title = meta["title"] if meta else ""
                description = meta["description"] if meta else ""
                tags = meta["tags"] if meta else []
                visibility = meta["visibility"] if meta else (default_visibility or os.environ.get("YOUTUBE_VISIBILITY", "public")).lower()
                caption_text = meta["caption"] if meta else ""
                yt_queries = meta["youtube_queries"] if meta else []

                if visibility not in ("public", "unlisted", "private"):
                    visibility = "public"

                record = {
                    "job_id": job_id,
                    "id": job_id,
                    "channel_id": channel_id,
                    "chat_id": chat_id,
                    "message_id": "",
                    "file_id": "",
                    "file_unique_id": "",
                    "file_name": Path(orig_name).stem + ".mp4",
                    "original_file_name": orig_name,
                    "source_type": "zip",
                    "zip_job_id": zip_job_id,
                    "zip_file_name": file_name,
                    "zip_message_id": message_id,
                    "zip_entry_path": rel_path,
                    "match_method": match_method,
                    "convert_mode": convert_mode,
                    "caption": caption_text,
                    "title": title,
                    "description": description,
                    "tags": tags,
                    "youtube_queries": yt_queries,
                    "visibility": visibility,
                    "duration": probe_info.get("duration", 0),
                    "width": probe_info.get("width", 0),
                    "height": probe_info.get("height", 0),
                    "file_hash": mp4_hash,
                    "raw_file_hash": raw_hash,
                    "status": "ready" if meta else "pending_metadata",
                    "metadata_received": bool(meta),
                    "scheduled_at": scheduled_at,
                    "scheduled_timezone": "IST" if scheduled_at else "",
                    "preview_sent": False,
                    "preview_message_id": "",
                    "youtube_video_id": "",
                    "youtube_url": "",
                    "error": "",
                    "created_at": now_ist(),
                    "updated_at": now_ist(),
                }

                # Send MP4 preview back to Telegram group — Telegram stores the safe MP4 & returns file_id
                preview_caption = zip_processor.format_preview_caption(record)
                sent_info = zip_processor.send_telegram_video_preview(
                    chat_id, final_mp4, preview_caption, probe_info=probe_info
                )

                record["message_id"] = clean_id(sent_info.get("message_id"))
                record["preview_message_id"] = record["message_id"]
                record["file_id"] = clean_str(sent_info.get("file_id"))
                record["file_unique_id"] = clean_str(sent_info.get("file_unique_id"))
                record["preview_sent"] = True
                record["preview_method"] = sent_info.get("method", "bot_api")
                record["updated_at"] = now_ist()

                queue_data["videos"].append(record)
                save_queue(queue_data)

                if record["status"] == "ready":
                    added_ready.append(record)
                else:
                    added_pending.append(record)

                safe_delete_file(final_mp4)

            except Exception as item_err:
                print(f"ZIP item failed ({orig_name}): {item_err}")
                failed_items.append((orig_name, str(item_err)[:200]))

        # Build detailed completion + schedule summary for Telegram
        summary_lines = [
            "📦 ZIP Processing Complete!",
            "",
            f"Batch ID: {zip_job_id}",
            f"File: {file_name}",
            f"Channel: {channel_id}",
            f"Videos Found: {len(videos)} | Metadata Files: {len(metadata_files)}",
            f"Scheduled (Ready): {len(added_ready)}",
            f"Pending Metadata: {len(added_pending)}",
            f"Duplicates Skipped: {len(duplicates)}",
            f"Failed: {len(failed_items)}",
        ]

        if added_ready:
            summary_lines.append("")
            summary_lines.append("📅 Upload Schedule (IST):")
            for i, rec in enumerate(added_ready, 1):
                sched_disp = clean_str(rec.get("scheduled_at"))[:16] or "Next Slot"
                t_disp = clean_str(rec.get("title"))[:55]
                summary_lines.append(f"{i}. [{sched_disp} IST] {rec['job_id']} | {t_disp}")
                if rec.get("youtube_queries"):
                    summary_lines.append(f"   🔎 Queries: {', '.join(rec['youtube_queries'][:3])}")

        if added_pending:
            summary_lines.append("")
            summary_lines.append("⏳ Metadata Missing (preview video par Reply karke bhejo):")
            for rec in added_pending:
                summary_lines.append(
                    f"• {rec['job_id']} | Msg {rec.get('message_id')} | {rec.get('original_file_name')}"
                )

        if duplicates:
            summary_lines.append("")
            summary_lines.append("♻️ Duplicates Skipped:")
            for name, ex_id, ex_status in duplicates[:15]:
                summary_lines.append(f"• {name} (already {ex_id}, status: {ex_status})")

        if failed_items:
            summary_lines.append("")
            summary_lines.append("❌ Failed Items:")
            for name, err_txt in failed_items[:10]:
                summary_lines.append(f"• {name}: {err_txt}")

        summary_lines.append("")
        summary_lines.append("ℹ️ Poora schedule dekhne ke liye /schedule bhejo.")
        add_notification(context, chat_id, "\n".join(summary_lines))

    except Exception as error:
        print(f"ZIP processing failed ({zip_job_id}): {error}")
        add_notification(
            context,
            chat_id,
            f"❌ ZIP processing fail ho gayi.\n"
            f"Batch ID: {zip_job_id}\n"
            f"File: {file_name}\n"
            f"Error: {str(error)[:600]}"
        )
    finally:
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)
            print(f"Cleaned temporary ZIP directory: {work_dir}")


# =========================================================
# META-ONLY TEST (FACEBOOK + INSTAGRAM ONLY, SKIPS YOUTUBE)
# =========================================================

def is_meta_test_caption(caption):
    return bool(re.search(r"(?i)(?:^|\s)#metatest\b", clean_str(caption)))


def strip_meta_test_tag(caption):
    cleaned = re.sub(r"(?i)(?:^|\s)#metatest\b", " ", clean_str(caption))
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def prepare_meta_test(payload, context):
    chat_id = clean_id(payload.get("chat_id"))
    message_id = clean_id(payload.get("message_id"))
    file_id = clean_str(payload.get("file_id"))
    caption = clean_str(payload.get("caption"))
    channel_id = get_channel_id(payload)

    job_id = make_job_id(chat_id or channel_id, f"metatest:{message_id or 'latest'}")
    context["meta_test"] = {
        "job_id": job_id,
        "channel_id": channel_id,
        "chat_id": chat_id,
        "message_id": message_id,
        "file_id": file_id,
        "caption": caption,
    }
    print(f"Prepared Meta-only test {job_id} for {channel_id}")


def process_meta_test(queue_data, context):
    meta_job = context.get("meta_test") or {}
    if not meta_job:
        return

    channel_id = get_channel_id(meta_job)
    chat_id = clean_id(meta_job.get("chat_id"))
    message_id = clean_id(meta_job.get("message_id"))
    file_id = clean_str(meta_job.get("file_id"))
    raw_caption = clean_str(meta_job.get("caption"))
    job_id = clean_str(meta_job.get("job_id")) or "META-TEST"
    download_chat_id = clean_id(meta_job.get("source_chat_id")) or chat_id

    # If triggered manually without file_id, reuse the latest video from that channel in queue.json
    if not file_id:
        candidates = [
            v for v in queue_data.get("videos", [])
            if get_channel_id(v) == channel_id and clean_str(v.get("file_id"))
        ]
        if not candidates:
            add_notification(
                context,
                chat_id,
                f"❌ Meta Test ({channel_id}): file_id nahi mila aur queue mein koi video bhi nahi hai."
            )
            return
        latest = candidates[-1]
        file_id = clean_str(latest.get("file_id"))
        chat_id = chat_id or clean_id(latest.get("chat_id"))
        message_id = message_id or clean_id(latest.get("message_id"))
        download_chat_id = clean_id(latest.get("source_chat_id")) or chat_id
        raw_caption = raw_caption or clean_str(latest.get("caption"))
        job_id = clean_str(latest.get("job_id")) or job_id

    if not chat_id:
        print("Meta test warning: chat_id empty; result will only be logged in GitHub Actions.")

    TEST_DIR.mkdir(parents=True, exist_ok=True)
    video_path = TEST_DIR / f"{job_id}_meta.mp4"

    try:
        download_telegram_video(file_id, download_chat_id, message_id, str(video_path))
        if not video_path.exists() or video_path.stat().st_size <= 0:
            raise RuntimeError("Downloaded test video is empty.")

        clean_caption = strip_meta_test_tag(raw_caption)
        title, description, tags, _visibility = parse_caption(clean_caption, "public")
        if title == "Untitled Video" and not clean_caption:
            title = f"Meta Test ({channel_id})"
            description = f"Facebook & Instagram automation test for {channel_id}."

        results = meta_publisher.publish_to_meta_platforms(
            str(video_path),
            title,
            description,
            tags,
            channel_id
        )
        fb_res = results["facebook"]
        ig_res = results["instagram"]

        pw_staged = False
        if ig_res["status"] != "uploaded":
            pw_staged = stage_instagram_playwright_job(
                job_id=job_id,
                channel_id=channel_id,
                chat_id=chat_id,
                video_path=video_path,
                title=title,
                description=description,
                tags=tags,
            )

        lines = [
            "🧪 Meta Test Result (FB + IG Only — YouTube skipped)",
            "",
            f"Channel: {channel_id}",
            f"Job ID: {job_id}",
            f"Title: {title}",
            "",
        ]

        if fb_res["status"] == "uploaded":
            lines.append(f"📘 Facebook: SUCCESS ✅ ({fb_res.get('mode', 'upload')})")
            if fb_res.get("url"):
                lines.append(f"   {fb_res['url']}")
        elif fb_res["status"] == "failed":
            lines.append(f"📘 Facebook: FAILED ❌")
            lines.append(f"   {fb_res.get('error', '')[:350]}")
        else:
            lines.append(f"📘 Facebook: SKIPPED ⚪")
            if fb_res.get("error"):
                lines.append(f"   {fb_res['error'][:250]}")

        lines.append("")

        if ig_res["status"] == "uploaded":
            lines.append("📸 Instagram: SUCCESS ✅")
            lines.append(f"   {ig_res.get('url') or ('Media ID: ' + ig_res.get('media_id', ''))}")
        elif pw_staged:
            lines.append(f"📸 Instagram (Playwright): Staged for {resolve_ig_channel_key(channel_id)} — result alag message mein aayega.")
        elif ig_res["status"] == "failed":
            lines.append("📸 Instagram: FAILED ❌")
            lines.append(f"   {ig_res.get('error', '')[:350]}")
        else:
            lines.append("📸 Instagram: SKIPPED ⚪")
            if ig_res.get("error"):
                lines.append(f"   {ig_res['error'][:250]}")

        lines.append("")
        lines.append("ℹ️ YouTube par upload nahi kiya gaya aur queue.json nahi badla gaya.")
        report = "\n".join(lines)
        print(report)
        add_notification(context, chat_id, report)

    except Exception as error:
        err_msg = (
            f"❌ Meta Test failed ({channel_id})\n"
            f"Job ID: {job_id}\n"
            f"Error: {str(error)[:500]}"
        )
        print(err_msg)
        add_notification(context, chat_id, err_msg)
    finally:
        safe_delete_file(video_path)


# =========================================================
# CHECK TEST UPLOAD
# =========================================================

def prepare_test_video(payload, context):
    chat_id = clean_id(payload.get("chat_id"))
    message_id = clean_id(payload.get("message_id"))
    file_id = clean_str(payload.get("file_id"))
    caption = clean_str(payload.get("caption"))
    channel_id = get_channel_id(payload)

    if not file_id or not chat_id or not message_id:
        add_notification(context, chat_id, "❌ Test video details missing hain. Dobara /check bhejo.")
        return

    job_id = make_job_id(chat_id, message_id)
    TEST_DIR.mkdir(parents=True, exist_ok=True)
    video_path = TEST_DIR / f"{job_id}.mp4"

    try:
        download_telegram_video(file_id, chat_id, message_id, str(video_path))
        if video_path.stat().st_size <= 0:
            raise RuntimeError("Downloaded test video is empty.")

        context["test_upload"] = {
            "job_id": job_id,
            "channel_id": channel_id,
            "chat_id": chat_id,
            "message_id": message_id,
            "caption": caption,
            "video_path": str(video_path),
            "status": "downloaded"
        }

        add_notification(
            context,
            chat_id,
            "🎬 Test video download ho gayi. Ab immediate YouTube test upload shuru hoga.\n"
            f"Channel: {channel_id}\nYe normal Queue mein nahi jayegi."
        )
    except Exception as error:
        safe_delete_file(video_path)
        context["test_upload"] = {
            "job_id": job_id,
            "channel_id": channel_id,
            "chat_id": chat_id,
            "status": "failed",
            "error": str(error)
        }
        add_notification(
            context,
            chat_id,
            f"❌ Test video download failed.\nJob ID: {job_id}\nError: {error}"
        )


# =========================================================
# SINGLE + BULK METADATA
# =========================================================

def apply_metadata(payload, queue_data, context):
    chat_id = clean_id(payload.get("chat_id"))
    channel_id = get_channel_id(payload)
    reply_id = clean_id(payload.get("reply_to_message_id"))
    caption = clean_str(payload.get("caption"))

    if reply_id:
        video = find_video_by_message(queue_data, chat_id, reply_id, channel_id)
        if not video:
            add_notification(
                context,
                chat_id,
                "⚠️ Reply वाली original video queue में नहीं मिली.\n"
                f"Message ID: {reply_id}\n"
                f"Channel: {channel_id}\n\n"
                "पहले वीडियो Queue में Save होनी चाहिए। "
                "GitHub Actions में Video Upload Event चेक करें।"
            )
            return

        if video.get("status") == "uploaded":
            add_notification(
                context,
                chat_id,
                "⚠️ यह वीडियो पहले ही upload हो चुकी है:\n" + video.get("youtube_url", "")
            )
            return

        if video.get("status") in ("uploading", "upload_uncertain"):
            add_notification(
                context,
                chat_id,
                "⚠️ यह वीडियो Uploading या अनिश्चित स्थिति में है। "
                "Duplicate Upload रोकने के लिए Metadata अभी नहीं बदला गया।"
            )
            return

        if not caption:
            add_notification(context, chat_id, "⚠️ Metadata खाली है। Title और Description भेजो।")
            return

        title, description, tags, visibility = parse_caption(caption, video.get("visibility", ""))
        sched_note = "वीडियो अगली scheduled slot पर upload होगी।"
        if video.get("source_type") == "zip" and not clean_str(video.get("scheduled_at")):
            slots = zip_processor.compute_next_schedule_slots(queue_data, channel_id, 1)
            if slots:
                video["scheduled_at"] = slots[0]
                video["scheduled_timezone"] = "IST"
                sched_note = f"Scheduled Time: {slots[0][:16]} IST"

        video["caption"] = caption
        video["title"] = title
        video["description"] = description
        video["tags"] = tags
        video["visibility"] = visibility
        video["youtube_queries"] = zip_processor.build_youtube_queries(title, description, tags)
        video["metadata_received"] = True
        video["status"] = "ready"
        video["error"] = ""
        video["updated_at"] = now_ist()

        save_queue(queue_data)

        add_notification(
            context,
            chat_id,
            "✅ Single Video Metadata match हो गया.\n"
            f"Job ID: {video['job_id']}\n"
            f"Channel: {channel_id}\n"
            f"{sched_note}"
        )
        return

    bulk_videos = payload.get("videos") or []
    if not bulk_videos:
        add_notification(context, chat_id, "⚠️ Bulk में VIDEO 1 / VIDEO 2 blocks नहीं मिले।")
        return

    pending = [
        v for v in queue_data["videos"]
        if (
            clean_id(v.get("chat_id")) == chat_id
            and get_channel_id(v) == channel_id
            and v.get("status") == "pending_metadata"
        )
    ]
    pending.sort(key=lambda item: item.get("created_at", ""))

    matched = []
    unmatched = []
    used_numbers = set()

    for metadata in bulk_videos:
        try:
            number = int(metadata.get("number", 0))
        except Exception:
            number = 0
        caption_text = clean_str(metadata.get("caption"))

        if number < 1 or number > len(pending) or not caption_text or number in used_numbers:
            unmatched.append(number)
            continue

        used_numbers.add(number)
        video = pending[number - 1]
        title, description, tags, visibility = parse_caption(caption_text, video.get("visibility", ""))
        if video.get("source_type") == "zip" and not clean_str(video.get("scheduled_at")):
            slots = zip_processor.compute_next_schedule_slots(queue_data, channel_id, 1)
            if slots:
                video["scheduled_at"] = slots[0]
                video["scheduled_timezone"] = "IST"
        video["caption"] = caption_text
        video["title"] = title
        video["description"] = description
        video["tags"] = tags
        video["visibility"] = visibility
        video["youtube_queries"] = zip_processor.build_youtube_queries(title, description, tags)
        video["metadata_received"] = True
        video["status"] = "ready"
        video["error"] = ""
        video["updated_at"] = now_ist()
        matched.append(video)

    save_queue(queue_data)

    if matched:
        details = "\n".join(
            f"{v['job_id']} — Message ID {v['message_id']}"
            + (f" | {clean_str(v.get('scheduled_at'))[:16]} IST" if clean_str(v.get("scheduled_at")) else "")
            for v in matched
        )
        add_notification(
            context,
            chat_id,
            f"✅ Bulk metadata match हो गया: {len(matched)} video(s)\nChannel: {channel_id}\n\n"
            + details
            + "\n\nये वीडियो अगली scheduled slot पर upload होंगी।"
        )

    if unmatched:
        add_notification(
            context,
            chat_id,
            "⚠️ ये VIDEO numbers match नहीं हुए: "
            + ", ".join(str(n) for n in unmatched)
            + "\nVIDEO 1 सबसे पुरानी pending video है।"
        )


# =========================================================
# YOUTUBE AUTHENTICATION & UPLOAD
# =========================================================

def get_youtube_service(channel_id="channel1"):
    channel_id = clean_str(channel_id)
    if channel_id == "channel2":
        suffix = "_2"
    elif channel_id == "channel3":
        suffix = "_3"
    elif channel_id == "channel4":
        suffix = "_4"
    else:
        suffix = ""

    refresh_token = clean_str(os.environ.get("YOUTUBE_REFRESH_TOKEN" + suffix))
    client_id = clean_str(os.environ.get("YOUTUBE_CLIENT_ID" + suffix))
    client_secret = clean_str(os.environ.get("YOUTUBE_CLIENT_SECRET" + suffix))

    for key, value in {
        "YOUTUBE_REFRESH_TOKEN" + suffix: refresh_token,
        "YOUTUBE_CLIENT_ID" + suffix: client_id,
        "YOUTUBE_CLIENT_SECRET" + suffix: client_secret
    }.items():
        if not value:
            raise RuntimeError(key + " secret missing for " + channel_id)

    credentials = Credentials(
        None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret
    )
    credentials.refresh(Request())
    return build("youtube", "v3", credentials=credentials, cache_discovery=False)


def upload_to_youtube(video_path, title, description, tags, visibility, channel_id="channel1"):
    youtube = get_youtube_service(channel_id)
    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": "22"
        },
        "status": {"privacyStatus": visibility}
    }
    media = MediaFileUpload(
        video_path,
        mimetype="video/mp4",
        resumable=True,
        chunksize=5 * 1024 * 1024
    )
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print("YouTube upload progress:", int(status.progress() * 100), "%")

    video_id = response["id"]
    return {"id": video_id, "url": "https://youtu.be/" + video_id}


# =========================================================
# UPLOAD READY VIDEOS (DOWNLOAD JUST-IN-TIME & ALWAYS DELETE)
# =========================================================

def resolve_ig_channel_key(channel_id):
    """Map YouTube channel_id -> exact Instagram channel_key. Supports IG_CHANNEL_MAP_JSON override."""
    mapping = dict(DEFAULT_IG_CHANNEL_KEYS)
    raw_override = clean_str(os.environ.get("IG_CHANNEL_MAP_JSON"))
    if raw_override:
        try:
            override = json.loads(raw_override)
            if isinstance(override, dict):
                for k, v in override.items():
                    kc = clean_str(k)
                    vc = clean_str(v).lower()
                    if kc and vc:
                        mapping[kc] = vc
        except Exception as err:
            print(f"Warning: IG_CHANNEL_MAP_JSON parse failed ({err}); using defaults.")
    return clean_str(mapping.get(clean_str(channel_id))).lower()


def stage_instagram_playwright_job(job_id, channel_id, chat_id, video_path, title, description, tags):
    """
    Copy the already-downloaded MP4 + caption into .ig_pending/ so the guarded
    Playwright GitHub Actions step can upload it to the exact mapped Instagram account.
    Skips silently when IG_ACCOUNTS_JSON has no exact entry for this channel_key.
    """
    channel_key = resolve_ig_channel_key(channel_id)
    if not channel_key:
        print(f"Playwright IG skipped: no channel_key mapped for {channel_id}.")
        return False

    if not publish_instagram_playwright.has_ig_account(channel_key):
        print(f"Playwright IG skipped: channel_key='{channel_key}' not present in IG_ACCOUNTS_JSON.")
        return False

    try:
        src = Path(video_path)
        if not src.exists() or src.stat().st_size <= 0:
            print(f"Playwright IG skipped: source video missing for {job_id}.")
            return False

        IG_PENDING_DIR.mkdir(parents=True, exist_ok=True)
        dst_video = IG_PENDING_DIR / f"{job_id}.mp4"
        dst_caption = IG_PENDING_DIR / f"{job_id}.txt"
        shutil.copy2(src, dst_video)

        ig_caption = meta_publisher.build_social_caption(title, description, tags, max_len=2200)
        dst_caption.write_text(ig_caption, encoding="utf-8")

        meta_file = IG_PENDING_DIR / "job.json"
        meta_file.write_text(
            json.dumps(
                {
                    "job_id": job_id,
                    "channel_id": channel_id,
                    "channel_key": channel_key,
                    "chat_id": clean_id(chat_id),
                    "video_path": str(dst_video),
                    "caption_file": str(dst_caption),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"Staged Instagram Playwright job: {job_id} -> channel_key={channel_key}")
        return True
    except Exception as err:
        print(f"Warning: could not stage Instagram Playwright job for {job_id}: {err}")
        return False


def upload_ready_videos(queue_data, context, job_ids):
    unique_ids = list(dict.fromkeys(job_ids))
    TEMP_DIR.mkdir(parents=True, exist_ok=True)

    for job_id in unique_ids:
        video = next((v for v in queue_data["videos"] if v.get("job_id") == job_id), None)
        if not video:
            continue

        if video.get("status") != "ready":
            print("Skipping non-ready job:", job_id, video.get("status"))
            continue

        if not video.get("metadata_received"):
            continue

        chat_id = video.get("chat_id")
        message_id = video.get("message_id")
        file_id = video.get("file_id")
        channel_id = get_channel_id(video)

        upload_path = TEMP_DIR / f"{job_id}.mp4"
        download_chat_id = clean_id(video.get("source_chat_id")) or chat_id

        try:
            print(f"Downloading {job_id} from Telegram just-in-time...")
            download_telegram_video(file_id, download_chat_id, message_id, str(upload_path))
        except Exception as dl_error:
            video["status"] = "failed"
            video["error"] = f"Telegram download error: {dl_error}"
            video["updated_at"] = now_ist()
            save_queue(queue_data)
            add_notification(
                context,
                chat_id,
                f"❌ Upload से पहले Telegram से वीडियो डाउनलोड नहीं हो पाई।\nJob ID: {job_id}\nError: {dl_error}"
            )
            safe_delete_file(upload_path)
            continue

        # YouTube par upload karo aur baad mein temp file hamesha delete kar do
        try:
            title, description, tags, visibility = parse_caption(
                video.get("caption", ""),
                video.get("visibility", "")
            )
            video["title"] = title
            video["description"] = description
            video["tags"] = tags
            video["visibility"] = visibility
            video["status"] = "uploading"
            video["upload_started_at"] = now_ist()
            video["error"] = ""
            video["updated_at"] = now_ist()
            save_queue(queue_data)

            result = upload_to_youtube(
                str(upload_path),
                title,
                description,
                tags,
                visibility,
                channel_id
            )

            video["status"] = "uploaded"
            video["youtube_video_id"] = result["id"]
            video["youtube_url"] = result["url"]
            video["uploaded_at"] = now_ist()
            video["updated_at"] = now_ist()
            save_queue(queue_data)

            # Multi-platform publishing: Facebook Page & Instagram Reels (non-blocking)
            meta_results = meta_publisher.publish_to_meta_platforms(
                str(upload_path),
                title,
                description,
                tags,
                channel_id
            )
            fb_res = meta_results["facebook"]
            ig_res = meta_results["instagram"]

            video["facebook_status"] = fb_res["status"]
            video["facebook_video_id"] = fb_res.get("video_id", "")
            video["facebook_post_id"] = fb_res.get("post_id", "")
            video["facebook_url"] = fb_res.get("url", "")
            video["facebook_error"] = fb_res.get("error", "")

            video["instagram_status"] = ig_res["status"]
            video["instagram_media_id"] = ig_res.get("media_id", "")
            video["instagram_url"] = ig_res.get("url", "")
            video["instagram_error"] = ig_res.get("error", "")
            video["updated_at"] = now_ist()
            save_queue(queue_data)

            # Stage MP4 for optional Playwright Instagram Reels step (strict channel_key match, no double-post)
            if ig_res["status"] != "uploaded":
                stage_instagram_playwright_job(
                    job_id=job_id,
                    channel_id=channel_id,
                    chat_id=chat_id,
                    video_path=upload_path,
                    title=title,
                    description=description,
                    tags=tags,
                )

            extra_lines = []
            if fb_res["status"] == "uploaded":
                extra_lines.append(f"📘 Facebook: {fb_res['url'] or fb_res['video_id']}")
            elif fb_res["status"] == "failed":
                extra_lines.append(f"⚠️ Facebook Failed: {fb_res['error'][:180]}")
            elif fb_res.get("error"):
                extra_lines.append(f"ℹ️ Facebook: {fb_res['error'][:180]}")

            if ig_res["status"] == "uploaded":
                extra_lines.append(f"📸 Instagram: {ig_res['url'] or ig_res['media_id']}")
            elif ig_res["status"] == "failed":
                extra_lines.append(f"⚠️ Instagram Failed: {ig_res['error'][:180]}")
            elif ig_res.get("error"):
                extra_lines.append(f"ℹ️ Instagram: {ig_res['error'][:180]}")

            notify_text = (
                "✅ Upload Complete!\n\n"
                f"Channel: {channel_id}\n"
                f"Job ID: {job_id}\n"
                f"Telegram Message ID: {video.get('message_id')}\n"
                f"Title: {title}\n"
                f"▶️ YouTube: {result['url']}"
            )
            if extra_lines:
                notify_text += "\n" + "\n".join(extra_lines)

            add_notification(context, chat_id, notify_text)

        except (HttpError, Exception) as error:
            err_text = str(error)
            err_low = err_text.lower()
            is_pre_upload_auth_error = (
                not clean_str(video.get("youtube_video_id"))
                and any(
                    marker in err_low for marker in (
                        "invalid_grant",
                        "token has been expired",
                        "token has been revoked",
                        "secret missing",
                        "invalid_client",
                        "unauthorized_client",
                        "missing required parameter: refresh_token",
                    )
                )
            )
            if is_pre_upload_auth_error:
                suffix = "_2" if channel_id == "channel2" else ("_3" if channel_id == "channel3" else "")
                video["status"] = "failed"
                video["error"] = err_text
                video["updated_at"] = now_ist()
                save_queue(queue_data)

                add_notification(
                    context,
                    chat_id,
                    "❌ YouTube OAuth Token एक्सपायर / अमान्य है!\n\n"
                    f"Channel: {channel_id}\n"
                    f"Job ID: {job_id}\n"
                    f"Error: {err_text[:300]}\n\n"
                    f"कृपया GitHub Secret `YOUTUBE_REFRESH_TOKEN{suffix}` अपडेट करें "
                    f"(और OAuth Consent Screen को Production/Publish करें)।\n"
                    f"अपडेट के बाद `/retry {job_id}` भेजें — वीडियो दोबारा अपलोड नहीं हुई थी, इसलिए सुरक्षित रूप से फिर से शेड्यूल हो जाएगी।"
                )
            else:
                video["status"] = "upload_uncertain"
                video["error"] = err_text
                video["updated_at"] = now_ist()
                save_queue(queue_data)

                add_notification(
                    context,
                    chat_id,
                    "⚠️ YouTube Upload का परिणाम निश्चित नहीं है।\n\n"
                    f"Channel: {channel_id}\n"
                    f"Job ID: {job_id}\n"
                    f"Error: {err_text[:500]}\n\n"
                    "Duplicate Upload रोकने के लिए automatic retry नहीं किया गया। "
                    "पहले YouTube Studio में जाँच करें।"
                )

        finally:
            safe_delete_file(upload_path)


# =========================================================
# TEST UPLOAD
# =========================================================

def process_test_upload(context):
    test = context.get("test_upload") or {}
    if not test or test.get("status") != "downloaded":
        return

    chat_id = test.get("chat_id")
    channel_id = get_channel_id(test)
    job_id = test.get("job_id", "TEST")
    video_path = test.get("video_path", "")

    try:
        if not video_path or not os.path.exists(video_path):
            raise RuntimeError("Test video workspace mein nahi mili.")

        title, description, tags, visibility = parse_caption(test.get("caption", ""), "unlisted")
        if not re.search(r"(?im)^\s*visibility\s*[:\-]", test.get("caption", "")):
            visibility = "unlisted"

        result = upload_to_youtube(video_path, title, description, tags, visibility, channel_id)
        test["status"] = "uploaded"
        test["youtube_video_id"] = result["id"]
        test["youtube_url"] = result["url"]

        add_notification(
            context,
            chat_id,
            "✅ TEST UPLOAD SUCCESSFUL!\n\n"
            f"Channel: {channel_id}\n"
            f"Job ID: {job_id}\n"
            f"Title: {title}\n"
            f"Visibility: {visibility}\n"
            f"Link: {result['url']}\n\n"
            "यह टेस्ट वीडियो सामान्य Queue में नहीं गई।"
        )
    except Exception as error:
        test["status"] = "upload_uncertain"
        test["error"] = str(error)
        add_notification(
            context,
            chat_id,
            "⚠️ TEST UPLOAD का परिणाम निश्चित नहीं है।\n"
            f"Channel: {channel_id}\n"
            f"Job ID: {job_id}\n"
            f"Error: {str(error)[:500]}\n"
            "YouTube Studio में जाँच करें।"
        )
    finally:
        safe_delete_file(video_path)
        context["test_upload"] = test


# =========================================================
# COMMANDS
# =========================================================

def queue_counts(videos):
    statuses = ["pending_metadata", "ready", "uploading", "upload_uncertain", "uploaded", "failed"]
    counts = {s: sum(1 for v in videos if v.get("status") == s) for s in statuses}
    counts["total"] = len(videos)
    return counts


def handle_command(command, chat_id, queue_data, context, channel_id="channel1"):
    command = clean_str(command)
    chat_id = clean_id(chat_id)
    channel_id = clean_str(channel_id) or "channel1"

    first_line = command.splitlines()[0] if command else ""
    parts = first_line.strip().split()
    if not parts:
        return

    name = parts[0].split("@")[0].lower()
    argument = parts[1] if len(parts) > 1 else ""

    videos = [
        v for v in queue_data["videos"]
        if clean_id(v.get("chat_id")) == chat_id and get_channel_id(v) == channel_id
    ]

    if name == "/status":
        c = queue_counts(videos)
        scheduled_cnt = sum(
            1 for v in videos
            if v.get("status") == "ready" and clean_str(v.get("scheduled_at"))
        )
        fb_uploaded = sum(1 for v in videos if v.get("facebook_status") == "uploaded")
        ig_uploaded = sum(1 for v in videos if v.get("instagram_status") == "uploaded")
        meta_cfg = meta_publisher.get_meta_config(channel_id)
        fb_state = "Connected ✅" if meta_cfg["fb_configured"] else "Not Connected ⚪"
        ig_state = "Connected ✅" if meta_cfg["ig_configured"] else "Not Connected ⚪"
        add_notification(
            context,
            chat_id,
            "📊 AutoTube Queue Status\n\n"
            f"Channel: {channel_id}\n"
            f"Total: {c['total']}\n"
            f"Pending Metadata: {c['pending_metadata']}\n"
            f"Ready: {c['ready']} (Scheduled: {scheduled_cnt})\n"
            f"Uploading: {c['uploading']}\n"
            f"Upload Uncertain: {c['upload_uncertain']}\n"
            f"Uploaded (YT): {c['uploaded']}\n"
            f"Uploaded (FB): {fb_uploaded} | {fb_state}\n"
            f"Uploaded (IG): {ig_uploaded} | {ig_state}\n"
            f"Failed: {c['failed']}"
        )
        return

    if name == "/schedule":
        add_notification(
            context,
            chat_id,
            zip_processor.format_schedule_report(queue_data, chat_id, channel_id)
        )
        return

    if name == "/pending":
        pending = [
            v for v in videos
            if v.get("status") in ("pending_metadata", "ready", "uploading", "upload_uncertain")
        ]
        if not pending:
            message = "📭 कोई pending video नहीं है।"
        else:
            message = "📥 Pending Videos\n\n" + "\n".join(
                f"{v.get('job_id')} | Message ID: {v.get('message_id')} | {v.get('status')}"
                + (f" | {clean_str(v.get('scheduled_at'))[:16]} IST" if clean_str(v.get("scheduled_at")) else "")
                for v in pending[:20]
            )
        add_notification(context, chat_id, message)
        return

    if name == "/uploaded":
        uploaded = [v for v in videos if v.get("status") == "uploaded"][-10:]
        if not uploaded:
            message = "अभी कोई uploaded video नहीं है।"
        else:
            message = "✅ Uploaded Videos\n\n" + "\n\n".join(
                f"{v.get('title') or 'Untitled'}\nJob: {v.get('job_id')}\n{v.get('youtube_url')}"
                for v in uploaded
            )
        add_notification(context, chat_id, message)
        return

    if name == "/failed":
        failed = [v for v in videos if v.get("status") in ("failed", "upload_uncertain")]
        if not failed:
            message = "✅ कोई failed या uncertain video नहीं है।"
        else:
            message = "❌ Failed / Uncertain Videos\n\n" + "\n\n".join(
                f"{v.get('job_id')} | Message ID: {v.get('message_id')}\n"
                f"Status: {v.get('status')}\nError: {v.get('error', '')[:250]}"
                for v in failed[:15]
            )
        add_notification(context, chat_id, message)
        return

    if name == "/retry":
        if not argument:
            add_notification(context, chat_id, "Usage: /retry JOB_ID\nExample: /retry AT-123456ABCDEF")
            return

        video = find_video_by_job_or_message(queue_data, chat_id, argument, channel_id)
        if not video:
            add_notification(context, chat_id, "⚠️ Job ID या Message ID नहीं मिला।")
            return
        if video.get("status") == "uploaded":
            add_notification(context, chat_id, "यह वीडियो पहले ही upload हो चुकी है:\n" + video.get("youtube_url", ""))
            return
        if video.get("status") in ("uploading", "upload_uncertain"):
            add_notification(
                context,
                chat_id,
                "⚠️ इस वीडियो का Upload परिणाम अनिश्चित है। पहले YouTube Studio में जाँच करें। "
                "Duplicate Upload से बचने के लिए Retry नहीं किया गया।"
            )
            return
        if video.get("status") != "failed":
            add_notification(
                context,
                chat_id,
                f"यह Job Retry के लिए Failed स्थिति में नहीं है।\nCurrent status: {video.get('status')}"
            )
            return
        if not video.get("metadata_received"):
            add_notification(context, chat_id, "पहले इस वीडियो का Title, Description और Hashtags भेजो।")
            return
        if not clean_str(video.get("file_id")):
            add_notification(context, chat_id, "❌ Telegram file_id missing है। Retry नहीं हो सकता।")
            return

        video["status"] = "ready"
        video["error"] = ""
        video["updated_at"] = now_ist()
        save_queue(queue_data)

        add_notification(
            context,
            chat_id,
            f"🔄 Video फिर से Ready हो गई।\nJob ID: {video['job_id']}\nअगली scheduled slot पर upload होगी।"
        )
        return

    if name == "/help":
        add_notification(
            context,
            chat_id,
            "AutoTube Commands\n\n"
            "/status — Queue report\n"
            "/schedule — Upcoming upload schedule (IST)\n"
            "/pending — Pending videos\n"
            "/uploaded — Uploaded videos\n"
            "/failed — Failed / uncertain videos\n"
            "/retry JOB_ID — Retry safe failed video\n"
            "/check — Immediate test upload\n\n"
            "Single Metadata: Original video par Reply karo.\n"
            "Bulk Metadata: VIDEO 1, VIDEO 2 format use karo.\n"
            "ZIP Upload: Videos + Metadata (.txt/.md/.json/.csv) ko .zip mein bhejo.\n"
            "Bot unzip, match, MP4 preview + ID + auto-schedule bhej dega.\n\n"
            "Regular uploads: 09:00, 15:00, 18:00 IST."
        )
        return

    add_notification(context, chat_id, "Unknown command. /help भेजो।")


# =========================================================
# PREPARE / PROCESS / NOTIFY / MAIN
# =========================================================

def prepare():
    queue_data = load_queue()
    context = {
        "notifications": [],
        "ready_job_ids": [],
        "event_type": "",
        "command": "",
        "chat_id": "",
        "channel_id": "channel1",
        "target_channel_id": ""
    }

    event_type, payload = load_event_payload()
    context["event_type"] = event_type
    context["chat_id"] = clean_id(payload.get("chat_id"))
    context["channel_id"] = get_channel_id(payload)
    context["target_channel_id"] = clean_str(payload.get("channel_id"))

    if event_type == "telegram_video_upload":
        prepare_video(payload, queue_data, context)
    elif event_type == "telegram_zip_upload":
        prepare_zip_upload(payload, context)
    elif event_type == "telegram_meta_test":
        prepare_meta_test(payload, context)
    elif event_type == "telegram_metadata":
        apply_metadata(payload, queue_data, context)
    elif event_type == "telegram_command":
        context["command"] = clean_str(payload.get("command"))
    elif event_type == "telegram_check_upload":
        prepare_test_video(payload, context)
    elif event_type == "schedule":
        print("Scheduled upload run prepared for:", context["target_channel_id"] or "all channels")
    else:
        add_notification(context, context["chat_id"], "⚠️ Unsupported GitHub event: " + event_type)

    save_queue(queue_data)
    sync_queue_to_sheet(queue_data)
    save_context(context)
    print("Prepare complete:", context.get("event_type", event_type))


def process():
    queue_data = load_queue()
    context = load_context()
    event_type = context.get("event_type", "")

    if event_type == "telegram_command":
        handle_command(
            context.get("command", ""),
            context.get("chat_id", ""),
            queue_data,
            context,
            context.get("channel_id", "channel1")
        )
    elif event_type == "telegram_zip_upload":
        process_zip_upload(queue_data, context)
    elif event_type == "telegram_meta_test":
        process_meta_test(queue_data, context)
    elif event_type == "telegram_check_upload":
        process_test_upload(context)
    elif event_type == "schedule":
        target_channel = clean_str(context.get("target_channel_id"))
        next_video, next_future_at = zip_processor.select_next_scheduled_video(
            queue_data, target_channel=target_channel
        )
        print("Target channel:", target_channel or "all")

        if next_video:
            next_job_id = clean_str(next_video.get("job_id"))
            print(
                "Scheduled upload selected:",
                next_job_id,
                "Channel:",
                get_channel_id(next_video),
                "Scheduled At:",
                clean_str(next_video.get("scheduled_at")) or "FIFO"
            )
            upload_ready_videos(queue_data, context, [next_job_id])
        elif next_future_at:
            print(
                f"No due videos for {target_channel or 'all'}. "
                f"Next scheduled video is at {next_future_at} IST."
            )
        else:
            print("No Ready videos for", target_channel or "all", "- Scheduled slot skipped.")

    save_queue(queue_data)
    sync_queue_to_sheet(queue_data)
    save_context(context)
    print("Process complete:", event_type)


def notify():
    context = load_context()
    notifications = context.get("notifications", [])
    for item in notifications:
        send_telegram_message(item.get("chat_id"), item.get("message", ""))

    # Optional follow-up for Playwright Instagram Reels step (never contains cookies/secrets)
    if IG_RESULT_FILE.exists():
        try:
            ig_res = json.loads(IG_RESULT_FILE.read_text(encoding="utf-8"))
            status = clean_str(ig_res.get("status"))
            ckey = clean_str(ig_res.get("channel_key"))
            ig_user = clean_str(ig_res.get("ig_username"))
            ig_url = clean_str(ig_res.get("url"))
            reason = clean_str(ig_res.get("reason"))[:250]
            target_chat = clean_id(context.get("chat_id"))
            if not target_chat and notifications:
                target_chat = clean_id(notifications[-1].get("chat_id"))
            if target_chat and status in ("uploaded", "session_expired", "failed", "skipped"):
                if status == "uploaded":
                    msg = f"📸 Instagram Reel Uploaded (Playwright)\nChannel: {ckey}\nAccount: @{ig_user}"
                    if ig_url:
                        msg += f"\n🔗 {ig_url}"
                elif status == "session_expired":
                    msg = f"⚠️ SESSION_EXPIRED for {ckey} (@{ig_user})\nYouTube upload safe hai. IG_ACCOUNTS_JSON cookies refresh karein."
                elif status == "skipped":
                    msg = f"ℹ️ Instagram Playwright Skipped\nChannel: {ckey}\nReason: {reason}"
                else:
                    msg = f"⚠️ Instagram Playwright Upload Failed\nChannel: {ckey} (@{ig_user})\nReason: {reason}"
                send_telegram_message(target_chat, msg)
        except Exception as err:
            print(f"Warning: could not send Playwright IG notification: {err}")

    print("Notifications processed:", len(notifications))


def main():
    phase = sys.argv[1].strip().lower() if len(sys.argv) > 1 else "process"
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    TEST_DIR.mkdir(parents=True, exist_ok=True)

    if phase == "prepare":
        prepare()
    elif phase == "process":
        process()
    elif phase == "notify":
        notify()
    else:
        raise RuntimeError("Unknown phase. Use prepare, process or notify.")


if __name__ == "__main__":
    main()
