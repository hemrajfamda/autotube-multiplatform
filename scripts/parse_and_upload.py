
import asyncio
import hashlib
import json
import os
import re
import requests
from datetime import datetime, timezone, timedelta
from pathlib import Path

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from telethon import TelegramClient

IST = timezone(timedelta(hours=5, minutes=30))

QUEUE_FILE = "queue.json"
VIDEO_DIR = Path("queue/videos")
TEST_DIR = Path(".test_upload")
CONTEXT_FILE = ".autotube_run.json"

MAX_VIDEO_BYTES = 95 * 1024 * 1024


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


def load_queue():
    if not os.path.exists(QUEUE_FILE):
        return {"videos": []}

    with open(QUEUE_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    data.setdefault("videos", [])
    return data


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

    with open(CONTEXT_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_context(context):
    with open(CONTEXT_FILE, "w", encoding="utf-8") as f:
        json.dump(context, f, ensure_ascii=False, indent=2)


def add_notification(context, chat_id, message):
    if chat_id and message:
        context.setdefault("notifications", []).append({
            "chat_id": str(chat_id),
            "message": str(message)
        })


def make_job_id(chat_id, message_id):
    raw = f"{chat_id}:{message_id}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return "AT-" + digest.upper()


def find_video_by_message(queue_data, chat_id, message_id):
    chat_id = clean_id(chat_id)
    message_id = clean_id(message_id)

    for item in queue_data["videos"]:
        if (
            clean_id(item.get("chat_id")) == chat_id
            and clean_id(item.get("message_id")) == message_id
        ):
            return item

    return None


def find_video_by_job_or_message(queue_data, chat_id, target):
    target = clean_id(target)
    chat_id = clean_id(chat_id)

    for item in queue_data["videos"]:
        if clean_id(item.get("chat_id")) != chat_id:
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
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def send_telegram_message(chat_id, message):
    token = clean_str(os.environ.get("TELEGRAM_BOT_TOKEN"))
    chat_id = clean_id(chat_id)

    if not token or not chat_id:
        print("Telegram notification skipped: missing token/chat ID")
        return False

    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={
                "chat_id": chat_id,
                "text": message,
                "disable_web_page_preview": False
            },
            timeout=30
        )

        print("Telegram notification:", response.status_code)
        print(response.text[:500])

        return response.ok

    except Exception as error:
        print("Telegram notification error:", error)
        return False


async def download_with_telethon(chat_id, message_id, output_path):
    api_id = clean_str(os.environ.get("TELEGRAM_API_ID"))
    api_hash = clean_str(os.environ.get("TELEGRAM_API_HASH"))
    bot_token = clean_str(os.environ.get("TELEGRAM_BOT_TOKEN"))

    if not api_id or not api_hash or not bot_token:
        raise RuntimeError(
            "Large video download ke liye TELEGRAM_API_ID aur "
            "TELEGRAM_API_HASH secrets required hain."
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
            raise RuntimeError("Original Telegram video message not found.")

        await client.download_media(
            message,
            file=str(output_path)
        )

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

        data = response.json()

        if not data.get("ok"):
            raise RuntimeError(data.get("description", "getFile failed"))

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


def parse_caption(caption, default_visibility=""):
    caption = (caption or "").replace("\r\n", "\n").strip()

    hashtags = list(dict.fromkeys(
        re.findall(r"#([^\s#]+)", caption)
    ))

    visibility_match = re.search(
        r"(?im)^\s*visibility\s*[:\-]\s*(public|unlisted|private)\b",
        caption
    )

    visibility = (
        visibility_match.group(1).lower()
        if visibility_match
        else (
            default_visibility
            or os.environ.get("YOUTUBE_VISIBILITY", "public")
        ).lower()
    )

    if visibility not in ("public", "unlisted", "private"):
        visibility = "public"

    caption = re.sub(
        r"(?im)^\s*visibility\s*[:\-]\s*(public|unlisted|private)\s*$",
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
        desc = "\n".join(lines[1:]) if len(lines) > 1 else ""

    title = title.replace("<", "").replace(">", "").strip()

    if not title:
        title = "Untitled Video"

    if not desc:
        desc = title

    missing_tags = [
        "#" + tag for tag in hashtags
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

    return title[:100], desc[:5000], tags, visibility


def load_event_payload():
    event = load_event()
    github_event = clean_str(os.environ.get("GITHUB_EVENT_NAME"))

    # GitHub scheduled workflow
    if github_event == "schedule":
        return "schedule", {}

    action = clean_str(event.get("action"))
    client_payload = event.get("client_payload") or {}
    inputs = event.get("inputs") or {}

    if isinstance(client_payload, str):
        try:
            client_payload = json.loads(client_payload)
        except Exception:
            client_payload = {}

    if not isinstance(client_payload, dict):
        client_payload = {}

    if not isinstance(inputs, dict):
        inputs = {}

    if action:
        return action, client_payload

    mode = clean_str(inputs.get("mode")) or "upload"

    if mode == "command":
        event_type = "telegram_command"
    else:
        event_type = "telegram_video_upload"

    payload = dict(inputs)

    if mode == "command":
        payload["command"] = inputs.get("command", "")

    return event_type, payload


def prepare_video(payload, queue_data, context):
    chat_id = clean_id(payload.get("chat_id"))
    message_id = clean_id(payload.get("message_id"))
    file_id = clean_str(payload.get("file_id"))

    file_unique_id = clean_str(payload.get("file_unique_id"))
    caption = clean_str(payload.get("caption"))

    if not file_id:
        add_notification(
            context,
            chat_id,
            "⚠️ Video event mein Telegram file_id missing hai."
        )
        return

    if not chat_id or not message_id:
        add_notification(
            context,
            chat_id,
            "⚠️ Video ka chat ID ya message ID missing hai."
        )
        return

    existing = find_video_by_message(
        queue_data,
        chat_id,
        message_id
    )

    if existing:
        add_notification(
            context,
            chat_id,
            "ℹ️ Ye video pehle se queue mein hai.\n"
            f"Job ID: {existing.get('job_id')}\n"
            f"Message ID: {message_id}"
        )
        return

    reported_size = int(payload.get("file_size") or 0)

    if reported_size > MAX_VIDEO_BYTES:
        add_notification(
            context,
            chat_id,
            "❌ Video 95 MB se bada hai. GitHub repository ki "
            "normal Git file limit ke karan ise queue mein save nahi kiya."
        )
        return

    job_id = make_job_id(chat_id, message_id)

    VIDEO_DIR.mkdir(parents=True, exist_ok=True)

    video_path = VIDEO_DIR / f"{job_id}.mp4"

    record = {
        "job_id": job_id,
        "id": job_id,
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
        "video_path": str(video_path),
        "file_hash": "",
        "status": "downloading",
        "metadata_received": False,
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

        actual_size = os.path.getsize(video_path)

        if actual_size <= 0:
            raise RuntimeError("Downloaded video file is empty.")

        if actual_size > MAX_VIDEO_BYTES:
            os.remove(video_path)
            raise RuntimeError(
                "Video 95 MB se bada hai; GitHub normal Git limit ke "
                "andar ise store nahi kiya ja sakta."
            )

        record["file_hash"] = compute_sha256(video_path)
        record["status"] = "pending_metadata"

        if caption:
            record["metadata_received"] = True
            record["status"] = "ready"

        record["updated_at"] = now_ist()
        save_queue(queue_data)

        add_notification(
            context,
            chat_id,
            "✅ Video GitHub mein safely save ho gaya!\n\n"
            f"Job ID: {job_id}\n"
            f"Telegram Message ID: {message_id}\n"
            f"File size: {actual_size / (1024 * 1024):.1f} MB\n\n"
            "Ab is original video par Reply karke Title, Description "
            "aur Hashtags bhejo.\n"
            "Ya multiple videos ke liye VIDEO 1, VIDEO 2 format use karo.\n\n"
            "Metadata milne ke baad video agli scheduled upload slot ka "
            "intezar karegi."
        )

    except Exception as error:
        record["status"] = "failed"
        record["error"] = str(error)
        record["updated_at"] = now_ist()
        save_queue(queue_data)

        add_notification(
            context,
            chat_id,
            "❌ Video GitHub queue mein save nahi ho paya.\n"
            f"Job ID: {job_id}\n"
            f"Error: {error}"
        )


def prepare_test_video(payload, context):
    chat_id = clean_id(payload.get("chat_id"))
    message_id = clean_id(payload.get("message_id"))
    file_id = clean_str(payload.get("file_id"))
    caption = clean_str(payload.get("caption"))

    if not file_id or not chat_id or not message_id:
        add_notification(
            context,
            chat_id,
            "❌ Test video details missing hain. Dobara /check bhejkar "
            "video send karo."
        )
        return

    job_id = make_job_id(chat_id, message_id)
    TEST_DIR.mkdir(parents=True, exist_ok=True)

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
            raise RuntimeError("Downloaded test video is empty.")

        context["test_upload"] = {
            "job_id": job_id,
            "chat_id": chat_id,
            "message_id": message_id,
            "caption": caption,
            "video_path": str(video_path),
            "status": "downloaded"
        }

        add_notification(
            context,
            chat_id,
            "🎬 Test video download ho gayi.\n"
            "Ab YouTube par immediate test upload shuru hoga.\n"
            "Ye regular queue mein add nahi hogi."
        )

    except Exception as error:
        context["test_upload"] = {
            "job_id": job_id,
            "chat_id": chat_id,
            "message_id": message_id,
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


def apply_metadata(payload, queue_data, context):
    chat_id = clean_id(payload.get("chat_id"))
    reply_id = clean_id(payload.get("reply_to_message_id"))
    caption = clean_str(payload.get("caption"))

    if reply_id:
        video = find_video_by_message(
            queue_data,
            chat_id,
            reply_id
        )

        if not video:
            add_notification(
                context,
                chat_id,
                "⚠️ Is Reply ke original video ka record queue mein nahi mila.\n"
                f"Message ID: {reply_id}"
            )
            return

        if not caption:
            add_notification(
                context,
                chat_id,
                "⚠️ Metadata empty hai. Title aur Description bhejo."
            )
            return

        video["caption"] = caption
        video["metadata_received"] = True
        video["status"] = "ready"
        video["updated_at"] = now_ist()

        save_queue(queue_data)

        add_notification(
            context,
            chat_id,
            "✅ Metadata match ho gaya.\n"
            f"Job ID: {video['job_id']}\n"
            "Video ab agli scheduled upload slot ka intezar karegi."
        )
        return

    bulk_videos = payload.get("videos") or []

    if not bulk_videos:
        add_notification(
            context,
            chat_id,
            "⚠️ Bulk metadata mein VIDEO 1 / VIDEO 2 blocks nahi mile."
        )
        return

    pending = [
        video for video in queue_data["videos"]
        if (
            clean_id(video.get("chat_id")) == chat_id
            and video.get("status") == "pending_metadata"
        )
    ]

    pending.sort(key=lambda item: item.get("created_at", ""))

    matched = []
    unmatched = []

    for metadata in bulk_videos:
        try:
            number = int(metadata.get("number", 0))
        except Exception:
            number = 0

        caption_text = clean_str(metadata.get("caption"))

        if number < 1 or number > len(pending) or not caption_text:
            unmatched.append(number)
            continue

        video = pending[number - 1]

        video["caption"] = caption_text
        video["metadata_received"] = True
        video["status"] = "ready"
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
            f"✅ Bulk metadata match ho gaya: {len(matched)} video(s)\n\n"
            + details +
            "\n\nYe videos agli scheduled upload slot ka intezar karengi."
        )

    if unmatched:
        add_notification(
            context,
            chat_id,
            "⚠️ Kuch VIDEO numbers match nahi hue: " +
            ", ".join(str(n) for n in unmatched) +
            "\nVIDEO 1 oldest pending video se match hota hai."
        )

    if not matched and not unmatched:
        add_notification(
            context,
            chat_id,
            "⚠️ Is chat mein metadata ke liye pending videos nahi mile."
        )


def upload_to_youtube(video_path, title, description, tags, visibility):
    required = [
        "YOUTUBE_REFRESH_TOKEN",
        "YOUTUBE_CLIENT_ID",
        "YOUTUBE_CLIENT_SECRET"
    ]

    for key in required:
        if not clean_str(os.environ.get(key)):
            raise RuntimeError(key + " secret missing")

    credentials = Credentials(
        None,
        refresh_token=os.environ["YOUTUBE_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YOUTUBE_CLIENT_ID"],
        client_secret=os.environ["YOUTUBE_CLIENT_SECRET"]
    )

    youtube = build(
        "youtube",
        "v3",
        credentials=credentials
    )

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
        _, response = request.next_chunk()

    video_id = response["id"]

    return {
        "id": video_id,
        "url": "https://youtu.be/" + video_id
    }


def upload_ready_videos(queue_data, context, job_ids):
    unique_ids = list(dict.fromkeys(job_ids))

    for job_id in unique_ids:
        video = next(
            (
                item for item in queue_data["videos"]
                if item.get("job_id") == job_id
            ),
            None
        )

        if not video:
            continue

        if video.get("status") != "ready":
            continue

        if not video.get("metadata_received"):
            continue

        chat_id = video.get("chat_id")
        video_path = video.get("video_path", "")

        if not video_path or not os.path.exists(video_path):
            video["status"] = "failed"
            video["error"] = "Saved video file not found in GitHub workspace."
            video["updated_at"] = now_ist()
            save_queue(queue_data)

            add_notification(
                context,
                chat_id,
                "❌ Upload failed: saved video file nahi mili.\n"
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
            video["error"] = ""
            video["updated_at"] = now_ist()

            save_queue(queue_data)

            result = upload_to_youtube(
                video_path,
                title,
                description,
                tags,
                visibility
            )

            video["status"] = "uploaded"
            video["youtube_video_id"] = result["id"]
            video["youtube_url"] = result["url"]
            video["updated_at"] = now_ist()

            save_queue(queue_data)

            add_notification(
                context,
                chat_id,
                "✅ YouTube Upload Complete!\n\n"
                f"Job ID: {job_id}\n"
                f"Telegram Message ID: {video.get('message_id')}\n"
                f"Title: {title}\n"
                f"YouTube Video ID: {result['id']}\n"
                f"Link: {result['url']}"
            )

        except Exception as error:
            video["status"] = "failed"
            video["error"] = str(error)
            video["updated_at"] = now_ist()
            save_queue(queue_data)

            add_notification(
                context,
                chat_id,
                "❌ YouTube Upload Failed\n\n"
                f"Job ID: {job_id}\n"
                f"Message ID: {video.get('message_id')}\n"
                f"Title: {video.get('title') or 'Not available'}\n"
                f"Error: {error}\n\n"
                f"Retry: /retry {job_id}"
            )


def process_test_upload(context):
    test = context.get("test_upload") or {}

    if not test:
        return

    chat_id = test.get("chat_id")
    job_id = test.get("job_id", "TEST")
    video_path = test.get("video_path", "")

    if test.get("status") == "failed":
        return

    try:
        if not video_path or not os.path.exists(video_path):
            raise RuntimeError("Test video file workspace mein nahi mili.")

        title, description, tags, visibility = parse_caption(
            test.get("caption", ""),
            "unlisted"
        )

        # Test uploads remain unlisted unless caption explicitly says otherwise.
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
            visibility
        )

        test["status"] = "uploaded"
        test["youtube_video_id"] = result["id"]
        test["youtube_url"] = result["url"]

        add_notification(
            context,
            chat_id,
            "✅ TEST UPLOAD SUCCESSFUL!\n\n"
            f"Job ID: {job_id}\n"
            f"Title: {title}\n"
            f"Visibility: {visibility}\n"
            f"YouTube Video ID: {result['id']}\n"
            f"Link: {result['url']}\n\n"
            "Ye test video regular queue mein add nahi hui."
        )

    except Exception as error:
        test["status"] = "failed"
        test["error"] = str(error)

        add_notification(
            context,
            chat_id,
            "❌ TEST UPLOAD FAILED!\n\n"
            f"Job ID: {job_id}\n"
            f"Error: {error}"
        )

    finally:
        if video_path and os.path.exists(video_path):
            try:
                os.remove(video_path)
            except Exception:
                pass

        context["test_upload"] = test


def queue_counts(queue_data):
    videos = queue_data["videos"]

    statuses = [
        "pending_metadata",
        "ready",
        "uploading",
        "uploaded",
        "failed"
    ]

    counts = {
        status: sum(
            1 for video in videos
            if video.get("status") == status
        )
        for status in statuses
    }

    counts["total"] = len(videos)
    return counts


def handle_command(command, chat_id, queue_data, context):
    command = clean_str(command)
    chat_id = clean_id(chat_id)

    first_line = command.splitlines()[0] if command else ""
    parts = first_line.strip().split()

    if not parts:
        return

    name = parts[0].split("@")[0].lower()
    argument = parts[1] if len(parts) > 1 else ""

    videos = [
        video for video in queue_data["videos"]
        if clean_id(video.get("chat_id")) == chat_id
    ]

    if name == "/status":
        counts = queue_counts({"videos": videos})

        message = (
            "📊 AutoTube Queue Status\n\n"
            f"Total: {counts['total']}\n"
            f"Pending Metadata: {counts['pending_metadata']}\n"
            f"Ready: {counts['ready']}\n"
            f"Uploading: {counts['uploading']}\n"
            f"Uploaded: {counts['uploaded']}\n"
            f"Failed: {counts['failed']}"
        )

        add_notification(context, chat_id, message)
        return

    if name == "/pending":
        pending = [
            video for video in videos
            if video.get("status") in (
                "pending_metadata", "ready", "uploading"
            )
        ]

        if not pending:
            message = "📭 Koi pending video nahi hai."
        else:
            lines = [
                f"{v.get('job_id')} | Message ID: {v.get('message_id')} | "
                f"{v.get('status')}"
                for v in pending[:20]
            ]
            message = "📥 Pending Videos\n\n" + "\n".join(lines)

        add_notification(context, chat_id, message)
        return

    if name == "/uploaded":
        uploaded = [
            video for video in videos
            if video.get("status") == "uploaded"
        ]

        uploaded = uploaded[-10:]

        if not uploaded:
            message = "Abhi koi uploaded video nahi hai."
        else:
            lines = [
                f"{v.get('title') or 'Untitled'}\n"
                f"Job: {v.get('job_id')}\n"
                f"{v.get('youtube_url')}"
                for v in uploaded
            ]
            message = "✅ Uploaded Videos\n\n" + "\n\n".join(lines)

        add_notification(context, chat_id, message)
        return

    if name == "/failed":
        failed = [
            video for video in videos
            if video.get("status") == "failed"
        ]

        if not failed:
            message = "✅ Koi failed video nahi hai."
        else:
            lines = [
                f"{v.get('job_id')} | Message ID: {v.get('message_id')}\n"
                f"Error: {v.get('error', '')[:250]}"
                for v in failed[:15]
            ]
            message = "❌ Failed Videos\n\n" + "\n\n".join(lines)

        add_notification(context, chat_id, message)
        return

    if name == "/retry":
        if not argument:
            add_notification(
                context,
                chat_id,
                "Usage: /retry JOB_ID\nExample: /retry AT-123456ABCDEF"
            )
            return

        video = find_video_by_job_or_message(
            queue_data,
            chat_id,
            argument
        )

        if not video:
            add_notification(
                context,
                chat_id,
                "⚠️ Is Job ID ya Message ID ka video nahi mila."
            )
            return

        if video.get("status") == "uploaded":
            add_notification(
                context,
                chat_id,
                "Ye video pehle hi upload ho chuka hai:\n" +
                video.get("youtube_url", "")
            )
            return

        if not video.get("metadata_received"):
            add_notification(
                context,
                chat_id,
                "Is video ka metadata abhi pending hai. Pehle Title, "
                "Description aur Hashtags bhejo."
            )
            return

        video_path = video.get("video_path", "")

        if not video_path or not os.path.exists(video_path):
            add_notification(
                context,
                chat_id,
                "❌ Video file GitHub queue mein nahi mili. "
                "Is retry se upload nahi ho sakta."
            )
            return

        video["status"] = "ready"
        video["error"] = ""
        video["updated_at"] = now_ist()

        save_queue(queue_data)

        add_notification(
            context,
            chat_id,
            "🔄 Video dobara Ready ho gayi.\n"
            f"Job ID: {video['job_id']}\n"
            "Ye agli scheduled upload slot par upload hogi."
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
            "/failed — Failed videos\n"
            "/retry JOB_ID — Next scheduled slot par retry\n"
            "/check — Immediate test upload mode\n\n"
            "Single metadata: Original video par Reply karo.\n"
            "Bulk metadata: VIDEO 1, VIDEO 2 format use karo.\n\n"
            "Regular uploads: 09:00, 15:00, 18:00 IST."
        )
        return

    add_notification(
        context,
        chat_id,
        "Unknown command. /help bhejo."
    )


def prepare():
    queue_data = load_queue()

    context = {
        "notifications": [],
        "ready_job_ids": [],
        "event_type": "",
        "command": "",
        "chat_id": ""
    }

    event_type, payload = load_event_payload()

    context["event_type"] = event_type
    context["chat_id"] = clean_id(payload.get("chat_id"))

    try:
        if event_type == "telegram_video_upload":
            prepare_video(payload, queue_data, context)

        elif event_type == "telegram_metadata":
            apply_metadata(payload, queue_data, context)

        elif event_type == "telegram_command":
            context["command"] = clean_str(payload.get("command"))

        elif event_type == "telegram_check_upload":
            prepare_test_video(payload, context)

        elif event_type == "schedule":
            print("Scheduled upload run prepared.")

        else:
            add_notification(
                context,
                context["chat_id"],
                "⚠️ Unsupported GitHub event: " + event_type
            )

    except Exception as error:
        add_notification(
            context,
            context["chat_id"],
            "❌ Prepare step error: " + str(error)
        )

    save_queue(queue_data)
    save_context(context)

    print("Prepare complete.")
    print("Event:", event_type)


def process():
    queue_data = load_queue()
    context = load_context()

    event_type = context.get("event_type", "")

    if event_type == "telegram_command":
        handle_command(
            context.get("command", ""),
            context.get("chat_id", ""),
            queue_data,
            context
        )

    elif event_type == "telegram_check_upload":
        process_test_upload(context)

    elif event_type == "schedule":
        # Scheduled runs upload every eligible Ready video.
        ready_ids = [
            video.get("job_id")
            for video in queue_data["videos"]
            if (
                video.get("status") == "ready"
                and video.get("metadata_received")
            )
        ]

        print("Scheduled ready videos:", len(ready_ids))

        if ready_ids:
            upload_ready_videos(
                queue_data,
                context,
                ready_ids
            )
        else:
            print("No Ready videos. Scheduled slot skipped.")

    # Normal video and metadata events never upload queue videos here.
    save_queue(queue_data)
    save_context(context)

    print("Process complete.")
    print("Event:", event_type)


def notify():
    context = load_context()

    notifications = context.get("notifications", [])

    for item in notifications:
        send_telegram_message(
            item.get("chat_id"),
            item.get("message", "")
        )

    print("Notifications processed:", len(notifications))


def main():
    phase = "process"

    if len(os.sys.argv) > 1:
        phase = os.sys.argv[1].strip().lower()

    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    TEST_DIR.mkdir(parents=True, exist_ok=True)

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
