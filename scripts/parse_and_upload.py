
import asyncio
import hashlib
import json
import os
import re
import sys
import requests

from datetime import datetime, timezone, timedelta
from pathlib import Path

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from googleapiclient.errors import HttpError
from telethon import TelegramClient

IST = timezone(timedelta(hours=5, minutes=30))

QUEUE_FILE = "queue.json"
VIDEO_DIR = Path("queue/videos")
TEST_DIR = Path(".test_upload")
CONTEXT_FILE = ".autotube_run.json"

MAX_VIDEO_BYTES = 95 * 1024 * 1024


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

    if channel_id not in ("channel1", "channel2"):
        channel_id = "channel1"

    return channel_id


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
        raise RuntimeError(
            "queue.json पढ़ने में समस्या: " + str(error)
        )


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
        return {
            "notifications": [],
            "ready_job_ids": []
        }

    try:
        with open(CONTEXT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        if isinstance(data, dict):
            data.setdefault("notifications", [])
            data.setdefault("ready_job_ids", [])
            return data

    except Exception:
        pass

    return {
        "notifications": [],
        "ready_job_ids": []
    }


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

    digest = hashlib.sha256(
        raw.encode("utf-8")
    ).hexdigest()[:12]

    return "AT-" + digest.upper()


def find_video_by_message(
    queue_data,
    chat_id,
    message_id,
    channel_id=None
):
    chat_id = clean_id(chat_id)
    message_id = clean_id(message_id)

    for item in queue_data["videos"]:
        if (
            clean_id(item.get("chat_id")) == chat_id
            and clean_id(item.get("message_id")) == message_id
        ):
            if channel_id:
                stored_channel = get_channel_id(item)

                if stored_channel != channel_id:
                    continue

            return item

    return None


def find_video_by_job_or_message(
    queue_data,
    chat_id,
    target,
    channel_id=None
):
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


def compute_sha256(path):
    digest = hashlib.sha256()

    with open(path, "rb") as f:
        for chunk in iter(
            lambda: f.read(1024 * 1024),
            b""
        ):
            digest.update(chunk)

    return digest.hexdigest()


# =========================================================
# TELEGRAM
# =========================================================

def send_telegram_message(chat_id, message):
    token = clean_str(
        os.environ.get("TELEGRAM_BOT_TOKEN")
    )

    chat_id = clean_id(chat_id)

    if not token or not chat_id:
        print("Telegram notification skipped: missing token/chat ID")
        return False

    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={
                "chat_id": chat_id,
                "text": str(message),
                "disable_web_page_preview": False
            },
            timeout=30
        )

        print(
            "Telegram notification:",
            response.status_code,
            response.text[:300]
        )

        return response.ok

    except Exception as error:
        print("Telegram notification error:", error)
        return False


async def download_with_telethon(
    chat_id,
    message_id,
    output_path
):
    api_id = clean_str(
        os.environ.get("TELEGRAM_API_ID")
    )

    api_hash = clean_str(
        os.environ.get("TELEGRAM_API_HASH")
    )

    bot_token = clean_str(
        os.environ.get("TELEGRAM_BOT_TOKEN")
    )

    if not api_id or not api_hash or not bot_token:
        raise RuntimeError(
            "Large video download ke liye "
            "TELEGRAM_API_ID aur TELEGRAM_API_HASH required hain."
        )

    client = TelegramClient(
        "bot_session",
        int(api_id),
        api_hash
    )

    await client.start(bot_token=bot_token)

    try:
        message = await client.get_messages(
            int(float(chat_id)),
            ids=int(float(message_id))
        )

        if not message or not message.media:
            raise RuntimeError(
                "Original Telegram video message not found."
            )

        await client.download_media(
            message,
            file=str(output_path)
        )

    finally:
        await client.disconnect()

    return str(output_path)


def download_telegram_video(
    file_id,
    chat_id,
    message_id,
    output_path
):
    token = clean_str(
        os.environ.get("TELEGRAM_BOT_TOKEN")
    )

    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN missing")

    output_path = Path(output_path)
    output_path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    try:
        response = requests.get(
            f"https://api.telegram.org/bot{token}/getFile",
            params={"file_id": file_id},
            timeout=30
        )

        response.raise_for_status()

        data = response.json()

        if not data.get("ok"):
            raise RuntimeError(
                data.get("description", "Telegram getFile failed")
            )

        file_path = data["result"]["file_path"]

        with requests.get(
            f"https://api.telegram.org/file/bot{token}/{file_path}",
            stream=True,
            timeout=300
        ) as download:

            download.raise_for_status()

            with open(output_path, "wb") as output:
                for chunk in download.iter_content(
                    chunk_size=1024 * 1024
                ):
                    if chunk:
                        output.write(chunk)

        if not output_path.exists() or output_path.stat().st_size <= 0:
            raise RuntimeError("Downloaded video is empty.")

        return str(output_path)

    except Exception as bot_api_error:
        print("Bot API download failed:", bot_api_error)

        if output_path.exists():
            output_path.unlink()

        if chat_id and message_id:
            return asyncio.run(
                download_with_telethon(
                    chat_id,
                    message_id,
                    output_path
                )
            )

        raise RuntimeError(
            "Telegram download failed: " + str(bot_api_error)
        )


# =========================================================
# EVENT PARSING
# =========================================================

def load_event_payload():
    event = load_event()

    github_event = clean_str(
        os.environ.get("GITHUB_EVENT_NAME")
    )

    if github_event == "schedule":
        return "schedule", {}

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

    mode = clean_str(
        inputs.get("mode")
    ) or "upload"

    if mode == "command":
        payload = dict(inputs)
        payload["command"] = inputs.get("command", "")
        return "telegram_command", payload

    return "telegram_video_upload", dict(inputs)


# =========================================================
# CAPTION / METADATA
# =========================================================

def parse_caption(caption, default_visibility=""):
    caption = (
        caption or ""
    ).replace("\r\n", "\n").strip()

    hashtags = list(dict.fromkeys(
        re.findall(r"#([^\s#]+)", caption)
    ))

    visibility_match = re.search(
        r"(?im)^\s*visibility\s*[:\-]\s*"
        r"(public|unlisted|private)\b",
        caption
    )

    visibility = (
        visibility_match.group(1).lower()
        if visibility_match
        else (
            default_visibility
            or os.environ.get(
                "YOUTUBE_VISIBILITY",
                "public"
            )
        ).lower()
    )

    if visibility not in (
        "public",
        "unlisted",
        "private"
    ):
        visibility = "public"

    caption = re.sub(
        r"(?im)^\s*visibility\s*[:\-]\s*"
        r"(public|unlisted|private)\s*$",
        "",
        caption
    ).strip()

    title_match = re.search(
        r"(?im)^\s*title\s*[:\-]\s*(.*)$",
        caption
    )

    desc_match = re.search(
        r"(?im)^\s*description\s*[:\-]\s*(.*)$",
        caption
    )

    if title_match:
        title = title_match.group(1).strip()

        if desc_match:
            desc = desc_match.group(1).strip()
            remaining = caption[desc_match.end():].strip()

            if remaining:
                desc += "\n" + remaining

        else:
            desc = caption[title_match.end():].strip()

    else:
        lines = [
            line.strip()
            for line in caption.splitlines()
            if line.strip()
        ]

        title = lines[0] if lines else ""

        desc = (
            "\n".join(lines[1:])
            if len(lines) > 1
            else ""
        )

    title = title.replace("<", "").replace(">", "").strip()

    if not title:
        title = "Untitled Video"

    if not desc:
        desc = title

    missing_tags = [
        "#" + tag
        for tag in hashtags
        if ("#" + tag).lower() not in desc.lower()
    ]

    if missing_tags:
        desc += "\n\n" + " ".join(missing_tags)

    tags = []
    total_length = 0

    for tag in hashtags[:15]:
        if total_length + len(tag) + 1 <= 450:
            tags.append(tag)
            total_length += len(tag) + 1

    return (
        title[:100],
        desc[:5000],
        tags,
        visibility
    )


# =========================================================
# NORMAL VIDEO QUEUE
# =========================================================

def prepare_video(payload, queue_data, context):
    chat_id = clean_id(payload.get("chat_id"))
    message_id = clean_id(payload.get("message_id"))
    file_id = clean_str(payload.get("file_id"))
    caption = clean_str(payload.get("caption"))
    channel_id = get_channel_id(payload)

    if not file_id or not chat_id or not message_id:
        add_notification(
            context,
            chat_id,
            "⚠️ Video details missing hain. "
            "Telegram file_id/chat_id/message_id nahi mila."
        )
        return

    existing = find_video_by_message(
        queue_data,
        chat_id,
        message_id,
        channel_id
    )

    if existing:
        add_notification(
            context,
            chat_id,
            "ℹ️ Ye video pehle se queue mein hai.\n"
            f"Job ID: {existing.get('job_id')}\n"
            f"Status: {existing.get('status')}"
        )
        return

    reported_size = int(payload.get("file_size") or 0)

    if reported_size > MAX_VIDEO_BYTES:
        add_notification(
            context,
            chat_id,
            "❌ Video 95 MB se badi hai. "
            "GitHub normal Git file limit ke karan save nahi ki."
        )
        return

    job_id = make_job_id(chat_id, message_id)

    VIDEO_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    video_path = VIDEO_DIR / f"{job_id}.mp4"

    record = {
        "job_id": job_id,
        "id": job_id,
        "channel_id": channel_id,
        "chat_id": chat_id,
        "message_id": message_id,
        "file_id": file_id,
        "file_unique_id": clean_str(
            payload.get("file_unique_id")
        ),
        "file_name": clean_str(
            payload.get("file_name")
        ) or "video.mp4",
        "caption": caption,
        "title": "",
        "description": "",
        "tags": [],
        "visibility": "public",
        "video_path": str(video_path),
        "file_hash": "",
        "status": "downloading",
        "metadata_received": bool(caption),
        "youtube_video_id": "",
        "youtube_url": "",
        "error": "",
        "created_at": now_ist(),
        "updated_at": now_ist()
    }

    queue_data["videos"].append(record)
    save_queue(queue_data)

    try:
        download_telegram_video(
            file_id,
            chat_id,
            message_id,
            str(video_path)
        )

        actual_size = video_path.stat().st_size

        if actual_size <= 0:
            raise RuntimeError(
                "Downloaded video file is empty."
            )

        if actual_size > MAX_VIDEO_BYTES:
            video_path.unlink(missing_ok=True)
            raise RuntimeError(
                "Video 95 MB se badi hai."
            )

        record["file_hash"] = compute_sha256(video_path)

        record["status"] = (
            "ready"
            if caption
            else "pending_metadata"
        )

        record["updated_at"] = now_ist()

        save_queue(queue_data)

        add_notification(
            context,
            chat_id,
            "✅ Video GitHub Queue mein save ho gayi!\n\n"
            f"Job ID: {job_id}\n"
            f"Channel: {channel_id}\n"
            f"Telegram Message ID: {message_id}\n"
            f"File size: {actual_size / (1024 * 1024):.1f} MB\n\n"
            "Ab original video par Reply karke Title, "
            "Description aur Hashtags bhejo.\n"
            "Ya Bulk ke liye VIDEO 1, VIDEO 2 format use karo.\n"
            "Metadata milne ke baad video agli scheduled slot par upload hogi."
        )

    except Exception as error:
        record["status"] = "failed"
        record["error"] = str(error)
        record["updated_at"] = now_ist()

        if video_path.exists():
            try:
                video_path.unlink()
            except Exception:
                pass

        save_queue(queue_data)

        add_notification(
            context,
            chat_id,
            "❌ Video save nahi ho payi.\n"
            f"Job ID: {job_id}\n"
            f"Error: {error}"
        )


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
        add_notification(
            context,
            chat_id,
            "❌ Test video details missing hain. Dobara /check bhejo."
        )
        return

    job_id = make_job_id(chat_id, message_id)

    TEST_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    video_path = TEST_DIR / f"{job_id}.mp4"

    try:
        download_telegram_video(
            file_id,
            chat_id,
            message_id,
            str(video_path)
        )

        actual_size = video_path.stat().st_size

        if actual_size <= 0:
            raise RuntimeError(
                "Downloaded test video is empty."
            )

        if actual_size > MAX_VIDEO_BYTES:
            video_path.unlink(missing_ok=True)
            raise RuntimeError(
                "Test video 95 MB se badi hai."
            )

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
            "🎬 Test video download ho gayi. "
            "Ab immediate YouTube test upload shuru hoga. "
            "Channel: " + channel_id +
            "\nYe normal Queue mein nahi jayegi."
        )

    except Exception as error:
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
            "❌ Test video download failed.\n"
            f"Job ID: {job_id}\n"
            f"Error: {error}"
        )


# =========================================================
# SINGLE + BULK METADATA
# =========================================================

def apply_metadata(payload, queue_data, context):
    chat_id = clean_id(payload.get("chat_id"))
    channel_id = get_channel_id(payload)

    reply_id = clean_id(
        payload.get("reply_to_message_id")
    )

    caption = clean_str(
        payload.get("caption")
    )

    # SINGLE VIDEO REPLY
    if reply_id:
        video = find_video_by_message(
            queue_data,
            chat_id,
            reply_id,
            channel_id
        )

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
                "⚠️ यह वीडियो पहले ही upload हो चुकी है:\n"
                + video.get("youtube_url", "")
            )
            return

        if video.get("status") in (
            "uploading",
            "upload_uncertain"
        ):
            add_notification(
                context,
                chat_id,
                "⚠️ यह वीडियो Uploading या अनिश्चित स्थिति में है। "
                "Duplicate Upload रोकने के लिए Metadata अभी नहीं बदला गया।"
            )
            return

        if not caption:
            add_notification(
                context,
                chat_id,
                "⚠️ Metadata खाली है। Title और Description भेजो।"
            )
            return

        video["caption"] = caption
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
            "वीडियो अगली scheduled slot पर upload होगी।"
        )

        return

    # BULK METADATA
    bulk_videos = payload.get("videos") or []

    if not bulk_videos:
        add_notification(
            context,
            chat_id,
            "⚠️ Bulk में VIDEO 1 / VIDEO 2 blocks नहीं मिले।"
        )
        return

    pending = [
        v for v in queue_data["videos"]
        if (
            clean_id(v.get("chat_id")) == chat_id
            and get_channel_id(v) == channel_id
            and v.get("status") == "pending_metadata"
        )
    ]

    pending.sort(
        key=lambda item: item.get("created_at", "")
    )

    matched = []
    unmatched = []
    used_numbers = set()

    for metadata in bulk_videos:
        try:
            number = int(metadata.get("number", 0))
        except Exception:
            number = 0

        caption_text = clean_str(
            metadata.get("caption")
        )

        if (
            number < 1
            or number > len(pending)
            or not caption_text
            or number in used_numbers
        ):
            unmatched.append(number)
            continue

        used_numbers.add(number)

        video = pending[number - 1]

        video["caption"] = caption_text
        video["metadata_received"] = True
        video["status"] = "ready"
        video["error"] = ""
        video["updated_at"] = now_ist()

        matched.append(video)

    save_queue(queue_data)

    if matched:
        details = "\n".join(
            f"{v['job_id']} — Message ID {v['message_id']}"
            for v in matched
        )

        add_notification(
            context,
            chat_id,
            f"✅ Bulk metadata match हो गया: {len(matched)} video(s)\n"
            f"Channel: {channel_id}\n\n"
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
# YOUTUBE AUTHENTICATION
# =========================================================

def get_youtube_service(channel_id="channel1"):
    channel_id = clean_str(channel_id)

    if channel_id == "channel2":
        suffix = "_2"
    else:
        suffix = ""

    refresh_token = clean_str(
        os.environ.get("YOUTUBE_REFRESH_TOKEN" + suffix)
    )

    client_id = clean_str(
        os.environ.get("YOUTUBE_CLIENT_ID" + suffix)
    )

    client_secret = clean_str(
        os.environ.get("YOUTUBE_CLIENT_SECRET" + suffix)
    )

    required = {
        "YOUTUBE_REFRESH_TOKEN" + suffix: refresh_token,
        "YOUTUBE_CLIENT_ID" + suffix: client_id,
        "YOUTUBE_CLIENT_SECRET" + suffix: client_secret
    }

    for key, value in required.items():
        if not value:
            raise RuntimeError(
                key + " secret missing for " + channel_id
            )

    credentials = Credentials(
        None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret
    )

    credentials.refresh(Request())

    return build(
        "youtube",
        "v3",
        credentials=credentials,
        cache_discovery=False
    )


# =========================================================
# YOUTUBE UPLOAD
# =========================================================

def upload_to_youtube(
    video_path,
    title,
    description,
    tags,
    visibility,
    channel_id="channel1"
):
    youtube = get_youtube_service(channel_id)

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": "22"
        },
        "status": {
            "privacyStatus": visibility
        }
    }

    media = MediaFileUpload(
        video_path,
        mimetype="video/mp4",
        resumable=True,
        chunksize=5 * 1024 * 1024
    )

    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media
    )

    response = None

    while response is None:
        status, response = request.next_chunk()

        if status:
            print(
                "YouTube upload progress:",
                int(status.progress() * 100),
                "%"
            )

    video_id = response["id"]

    return {
        "id": video_id,
        "url": "https://youtu.be/" + video_id
    }


# =========================================================
# UPLOAD READY VIDEOS
# =========================================================

def upload_ready_videos(queue_data, context, job_ids):
    unique_ids = list(dict.fromkeys(job_ids))

    for job_id in unique_ids:
        video = next(
            (
                v for v in queue_data["videos"]
                if v.get("job_id") == job_id
            ),
            None
        )

        if not video:
            continue

        if video.get("status") != "ready":
            print(
                "Skipping non-ready job:",
                job_id,
                video.get("status")
            )
            continue

        if not video.get("metadata_received"):
            continue

        chat_id = video.get("chat_id")
        channel_id = get_channel_id(video)
        video_path = video.get("video_path", "")

        if not video_path or not os.path.exists(video_path):
            video["status"] = "failed"
            video["error"] = (
                "Saved video file not found in GitHub workspace."
            )
            video["updated_at"] = now_ist()

            save_queue(queue_data)

            add_notification(
                context,
                chat_id,
                "❌ Upload failed: GitHub में video file नहीं मिली.\n"
                f"Job ID: {job_id}"
            )

            continue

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
                video_path,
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

            add_notification(
                context,
                chat_id,
                "✅ YouTube Upload Complete!\n\n"
                f"Channel: {channel_id}\n"
                f"Job ID: {job_id}\n"
                f"Telegram Message ID: {video.get('message_id')}\n"
                f"Title: {title}\n"
                f"YouTube Video ID: {result['id']}\n"
                f"Link: {result['url']}"
            )

        except HttpError as error:
            video["status"] = "upload_uncertain"
            video["error"] = str(error)
            video["updated_at"] = now_ist()

            save_queue(queue_data)

            add_notification(
                context,
                chat_id,
                "⚠️ YouTube Upload का परिणाम निश्चित नहीं है।\n\n"
                f"Channel: {channel_id}\n"
                f"Job ID: {job_id}\n"
                f"Error: {str(error)[:500]}\n\n"
                "Duplicate Upload से बचने के लिए इसे automatic retry नहीं किया गया। "
                "पहले YouTube Studio में जाँच करें।"
            )

        except Exception as error:
            video["status"] = "upload_uncertain"
            video["error"] = str(error)
            video["updated_at"] = now_ist()

            save_queue(queue_data)

            add_notification(
                context,
                chat_id,
                "⚠️ Upload के दौरान error आया और परिणाम निश्चित नहीं है।\n\n"
                f"Channel: {channel_id}\n"
                f"Job ID: {job_id}\n"
                f"Error: {str(error)[:500]}\n\n"
                "Duplicate Upload रोकने के लिए automatic retry नहीं किया गया। "
                "पहले YouTube Studio में जाँच करें।"
            )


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
            raise RuntimeError(
                "Test video workspace mein nahi mili."
            )

        title, description, tags, visibility = parse_caption(
            test.get("caption", ""),
            "unlisted"
        )

        if not re.search(
            r"(?im)^\s*visibility\s*[:\-]",
            test.get("caption", "")
        ):
            visibility = "unlisted"

        result = upload_to_youtube(
            video_path,
            title,
            description,
            tags,
            visibility,
            channel_id
        )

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
        if test.get("status") == "uploaded":
            if video_path and os.path.exists(video_path):
                try:
                    os.remove(video_path)
                except Exception:
                    pass

        context["test_upload"] = test


# =========================================================
# COMMANDS
# =========================================================

def queue_counts(videos):
    statuses = [
        "pending_metadata",
        "ready",
        "uploading",
        "upload_uncertain",
        "uploaded",
        "failed"
    ]

    counts = {
        status: sum(
            1 for v in videos
            if v.get("status") == status
        )
        for status in statuses
    }

    counts["total"] = len(videos)

    return counts


def handle_command(
    command,
    chat_id,
    queue_data,
    context,
    channel_id="channel1"
):
    command = clean_str(command)
    chat_id = clean_id(chat_id)
    channel_id = clean_str(channel_id) or "channel1"

    first_line = (
        command.splitlines()[0]
        if command
        else ""
    )

    parts = first_line.strip().split()

    if not parts:
        return

    name = parts[0].split("@")[0].lower()
    argument = parts[1] if len(parts) > 1 else ""

    videos = [
        v for v in queue_data["videos"]
        if (
            clean_id(v.get("chat_id")) == chat_id
            and get_channel_id(v) == channel_id
        )
    ]

    if name == "/status":
        c = queue_counts(videos)

        add_notification(
            context,
            chat_id,
            "📊 AutoTube Queue Status\n\n"
            f"Channel: {channel_id}\n"
            f"Total: {c['total']}\n"
            f"Pending Metadata: {c['pending_metadata']}\n"
            f"Ready: {c['ready']}\n"
            f"Uploading: {c['uploading']}\n"
            f"Upload Uncertain: {c['upload_uncertain']}\n"
            f"Uploaded: {c['uploaded']}\n"
            f"Failed: {c['failed']}"
        )

        return

    if name == "/pending":
        pending = [
            v for v in videos
            if v.get("status") in (
                "pending_metadata",
                "ready",
                "uploading",
                "upload_uncertain"
            )
        ]

        if not pending:
            message = "📭 कोई pending video नहीं है।"

        else:
            message = "📥 Pending Videos\n\n" + "\n".join(
                f"{v.get('job_id')} | "
                f"Message ID: {v.get('message_id')} | "
                f"{v.get('status')}"
                for v in pending[:20]
            )

        add_notification(context, chat_id, message)
        return

    if name == "/uploaded":
        uploaded = [
            v for v in videos
            if v.get("status") == "uploaded"
        ][-10:]

        if not uploaded:
            message = "अभी कोई uploaded video नहीं है।"

        else:
            message = "✅ Uploaded Videos\n\n" + "\n\n".join(
                f"{v.get('title') or 'Untitled'}\n"
                f"Job: {v.get('job_id')}\n"
                f"{v.get('youtube_url')}"
                for v in uploaded
            )

        add_notification(context, chat_id, message)
        return

    if name == "/failed":
        failed = [
            v for v in videos
            if v.get("status") in (
                "failed",
                "upload_uncertain"
            )
        ]

        if not failed:
            message = "✅ कोई failed या uncertain video नहीं है।"

        else:
            message = "❌ Failed / Uncertain Videos\n\n" + "\n\n".join(
                f"{v.get('job_id')} | "
                f"Message ID: {v.get('message_id')}\n"
                f"Status: {v.get('status')}\n"
                f"Error: {v.get('error', '')[:250]}"
                for v in failed[:15]
            )

        add_notification(context, chat_id, message)
        return

    if name == "/retry":
        if not argument:
            add_notification(
                context,
                chat_id,
                "Usage: /retry JOB_ID\n"
                "Example: /retry AT-123456ABCDEF"
            )
            return

        video = find_video_by_job_or_message(
            queue_data,
            chat_id,
            argument,
            channel_id
        )

        if not video:
            add_notification(
                context,
                chat_id,
                "⚠️ Job ID या Message ID नहीं मिला।"
            )
            return

        if video.get("status") == "uploaded":
            add_notification(
                context,
                chat_id,
                "यह वीडियो पहले ही upload हो चुकी है:\n"
                + video.get("youtube_url", "")
            )
            return

        if video.get("status") in (
            "uploading",
            "upload_uncertain"
        ):
            add_notification(
                context,
                chat_id,
                "⚠️ इस वीडियो का Upload परिणाम अनिश्चित है। "
                "पहले YouTube Studio में जाँच करें। "
                "Duplicate Upload से बचने के लिए Retry नहीं किया गया।"
            )
            return

        if video.get("status") != "failed":
            add_notification(
                context,
                chat_id,
                "यह Job Retry के लिए Failed स्थिति में नहीं है।\n"
                f"Current status: {video.get('status')}"
            )
            return

        if not video.get("metadata_received"):
            add_notification(
                context,
                chat_id,
                "पहले इस वीडियो का Title, Description और Hashtags भेजो।"
            )
            return

        path = video.get("video_path", "")

        if not path or not os.path.exists(path):
            add_notification(
                context,
                chat_id,
                "❌ Video file GitHub Queue में नहीं मिली। Retry नहीं हो सकता।"
            )
            return

        video["status"] = "ready"
        video["error"] = ""
        video["updated_at"] = now_ist()

        save_queue(queue_data)

        add_notification(
            context,
            chat_id,
            "🔄 Video फिर से Ready हो गई।\n"
            f"Job ID: {video['job_id']}\n"
            "अगली scheduled slot पर upload होगी।"
        )

        return

    if name == "/help":
        add_notification(
            context,
            chat_id,
            "AutoTube Commands\n\n"
            "/status — Queue report\n"
            "/pending — Pending videos\n"
            "/uploaded — Uploaded videos\n"
            "/failed — Failed / uncertain videos\n"
            "/retry JOB_ID — Retry safe failed video\n"
            "/check — Immediate test upload\n\n"
            "Single Metadata: Original video पर Reply करो।\n"
            "Bulk Metadata: VIDEO 1, VIDEO 2 format use करो।\n\n"
            "Regular uploads: 09:00, 15:00, 18:00 IST."
        )

        return

    add_notification(
        context,
        chat_id,
        "Unknown command. /help भेजो।"
    )


# =========================================================
# PREPARE
# =========================================================

def prepare():
    queue_data = load_queue()

    context = {
        "notifications": [],
        "ready_job_ids": [],
        "event_type": "",
        "command": "",
        "chat_id": "",
        "channel_id": "channel1"
    }

    event_type, payload = load_event_payload()

    context["event_type"] = event_type
    context["chat_id"] = clean_id(
        payload.get("chat_id")
    )
    context["channel_id"] = get_channel_id(payload)

    if event_type == "telegram_video_upload":
        prepare_video(
            payload,
            queue_data,
            context
        )

    elif event_type == "telegram_metadata":
        apply_metadata(
            payload,
            queue_data,
            context
        )

    elif event_type == "telegram_command":
        context["command"] = clean_str(
            payload.get("command")
        )

    elif event_type == "telegram_check_upload":
        prepare_test_video(
            payload,
            context
        )

    elif event_type == "schedule":
        print("Scheduled upload run prepared.")

    else:
        add_notification(
            context,
            context["chat_id"],
            "⚠️ Unsupported GitHub event: " + event_type
        )

    save_queue(queue_data)
    save_context(context)

    print("Prepare complete:", event_type)


# =========================================================
# PROCESS
# =========================================================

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

    elif event_type == "telegram_check_upload":
        process_test_upload(context)

    elif event_type == "schedule":

        # Only videos that are ready, have metadata,
        # and do not already have a YouTube video ID.
        ready_videos = [
            v for v in queue_data["videos"]
            if (
                v.get("status") == "ready"
                and v.get("metadata_received")
                and not clean_str(v.get("youtube_video_id"))
            )
        ]

        # Oldest queued video goes first.
        ready_videos.sort(
            key=lambda item: item.get("created_at", "")
        )

        print(
            "Scheduled ready videos:",
            len(ready_videos)
        )

        # Upload ONLY ONE video in this scheduled run.
        if ready_videos:
            next_video = ready_videos[0]

            next_job_id = clean_str(
                next_video.get("job_id")
            )

            print(
                "Scheduled upload selected:",
                next_job_id,
                "Channel:",
                get_channel_id(next_video)
            )

            upload_ready_videos(
                queue_data,
                context,
                [next_job_id]
            )

        else:
            print(
                "No Ready videos. Scheduled slot skipped."
            )

    save_queue(queue_data)
    save_context(context)

    print("Process complete:", event_type)


# =========================================================
# NOTIFY
# =========================================================

def notify():
    context = load_context()

    notifications = context.get(
        "notifications",
        []
    )

    for item in notifications:
        send_telegram_message(
            item.get("chat_id"),
            item.get("message", "")
        )

    print(
        "Notifications processed:",
        len(notifications)
    )


# =========================================================
# MAIN
# =========================================================

def main():
    phase = "process"

    if len(sys.argv) > 1:
        phase = sys.argv[1].strip().lower()

    VIDEO_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    TEST_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    if phase == "prepare":
        prepare()

    elif phase == "process":
        process()

    elif phase == "notify":
        notify()

    else:
        raise RuntimeError(
            "Unknown phase. Use prepare, process or notify."
        )


if __name__ == "__main__":
    main()
