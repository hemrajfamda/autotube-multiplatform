
import asyncio
import hashlib
import json
import os
import re
import requests
from datetime import datetime, timezone, timedelta

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from telethon import TelegramClient

IST = timezone(timedelta(hours=5, minutes=30))
QUEUE_FILE = "queue.json"


def now_ist():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def clean_str(val):
    if val is None:
        return ""
    s = str(val).strip()
    if s.lower() in ("null", "none", "undefined"):
        return ""
    return s


def clean_id(val):
    s = clean_str(val)
    if re.fullmatch(r"-?\d+\.0+", s):
        return str(int(float(s)))
    return s


def load_queue():
    if not os.path.exists(QUEUE_FILE):
        return {"videos": [], "pending_metadata": []}

    with open(QUEUE_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    data.setdefault("videos", [])
    data.setdefault("pending_metadata", [])
    return data


def save_queue(data):
    with open(QUEUE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_github_event():
    path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not path or not os.path.exists(path):
        return {}

    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def extract_payload(event):
    cp = event.get("client_payload") or {}
    inputs = event.get("inputs") or {}

    if isinstance(cp, str):
        try:
            cp = json.loads(cp)
        except Exception:
            cp = {}

    tp = cp.get("telegram_payload") or cp.get("update") or cp.get("payload") or {}

    if isinstance(tp, str):
        try:
            tp = json.loads(tp)
        except Exception:
            tp = {}

    objects = []

    for container in (cp, tp, inputs):
        if not isinstance(container, dict):
            continue

        objects.append(container)

        for key in (
            "message", "channel_post", "edited_message",
            "edited_channel_post", "data", "reply_to_message"
        ):
            value = container.get(key)
            if isinstance(value, dict):
                objects.append(value)

    def get(keys):
        for obj in objects:
            for key in keys:
                value = clean_str(obj.get(key))
                if value:
                    return value
        return ""

    media = []

    for obj in objects:
        for key in ("video", "document", "animation"):
            if isinstance(obj.get(key), dict):
                media.append(obj[key])

    file_id = get(["file_id", "fileId", "telegram_file_id"])

    if not file_id:
        for obj in media:
            file_id = clean_str(obj.get("file_id"))
            if file_id:
                break

    file_unique_id = get(["file_unique_id", "fileUniqueId"])

    message_id = clean_id(get(["message_id", "messageId", "msg_id"]))
    chat_id = clean_id(get(["chat_id", "chatId", "telegram_chat_id"]))

    if not chat_id:
        for obj in objects:
            chat = obj.get("chat")
            if isinstance(chat, dict):
                chat_id = clean_id(chat.get("id"))
                if chat_id:
                    break

    caption = get(["caption", "video_caption", "telegram_caption", "text", "raw_caption"])

    visibility = get(["visibility", "privacyStatus", "privacy"])

    # Reply metadata support
    reply_to_message_id = ""

    for obj in objects:
        reply = obj.get("reply_to_message")
        if isinstance(reply, dict):
            reply_to_message_id = clean_id(reply.get("message_id"))
            break

    # Bulk metadata fields
    videos = cp.get("videos") if isinstance(cp, dict) else None

    if not isinstance(videos, list):
        videos = []

    return {
        "file_id": file_id,
        "file_unique_id": file_unique_id,
        "caption": caption,
        "chat_id": chat_id,
        "message_id": message_id,
        "reply_to_message_id": reply_to_message_id,
        "visibility": visibility,
        "videos": videos,
        "metadata_only": not bool(file_id),
    }


def send_telegram_message(chat_id, text):
    token = clean_str(os.environ.get("TELEGRAM_BOT_TOKEN"))
    chat_id = clean_id(chat_id)

    if not token or not chat_id:
        print("Telegram notification skipped: token/chat_id missing")
        return False

    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={
                "chat_id": chat_id,
                "text": text,
                "disable_web_page_preview": False,
            },
            timeout=30,
        )

        print("Telegram sendMessage:", response.status_code, response.text)
        return response.ok

    except Exception as e:
        print("Telegram notification error:", e)
        return False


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
            remaining = caption[title_match.end():].strip()
            desc = remaining

    else:
        lines = [line.strip() for line in caption.splitlines() if line.strip()]

        if lines:
            title = lines[0]
            desc = "\n".join(lines[1:])
        else:
            title = ""
            desc = ""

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


def is_duplicate_by_id(queue_data, file_unique_id, file_id):
    for item in queue_data["videos"]:
        if item.get("status") in ("uploaded", "uploading"):
            if file_unique_id and item.get("file_unique_id") == file_unique_id:
                return item

            if file_id and item.get("file_id") == file_id:
                return item

    return None


def is_duplicate_by_hash(queue_data, file_hash):
    for item in queue_data["videos"]:
        if item.get("status") == "uploaded" and item.get("file_hash") == file_hash:
            return item

    return None


def compute_sha256(path):
    h = hashlib.sha256()

    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)

    return h.hexdigest()


async def download_with_telethon(chat_id, message_id, out_path):
    client = TelegramClient(
        "bot_session",
        int(os.environ["TELEGRAM_API_ID"]),
        os.environ["TELEGRAM_API_HASH"]
    )

    await client.start(bot_token=os.environ["TELEGRAM_BOT_TOKEN"])

    try:
        msg = await client.get_messages(
            int(float(chat_id)),
            ids=int(float(message_id))
        )

        if not msg or not msg.media:
            raise RuntimeError("Telegram media not found")

        await client.download_media(msg, file=out_path)

    finally:
        await client.disconnect()

    return out_path


def download_telegram_video(file_id, chat_id, message_id, out_path="video.mp4"):
    token = os.environ["TELEGRAM_BOT_TOKEN"]

    response = requests.get(
        f"https://api.telegram.org/bot{token}/getFile",
        params={"file_id": file_id},
        timeout=30,
    ).json()

    if response.get("ok"):
        file_path = response["result"]["file_path"]

        with requests.get(
            f"https://api.telegram.org/file/bot{token}/{file_path}",
            stream=True,
            timeout=300,
        ) as r:
            r.raise_for_status()

            with open(out_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)

        return out_path

    if (
        os.environ.get("TELEGRAM_API_ID")
        and os.environ.get("TELEGRAM_API_HASH")
        and chat_id and message_id
    ):
        return asyncio.run(
            download_with_telethon(chat_id, message_id, out_path)
        )

    raise RuntimeError(response.get("description", "Telegram download failed"))


def upload_to_youtube(video_path, title, description, tags, visibility):
    creds = Credentials(
        None,
        refresh_token=os.environ["YOUTUBE_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YOUTUBE_CLIENT_ID"],
        client_secret=os.environ["YOUTUBE_CLIENT_SECRET"],
    )

    youtube = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": "22",
        },
        "status": {
            "privacyStatus": visibility,
        },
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

    return "https://youtu.be/" + response["id"]


def find_video_by_message(queue_data, message_id):
    message_id = clean_id(message_id)

    for item in queue_data["videos"]:
        if clean_id(item.get("message_id")) == message_id:
            return item

    return None


def process_metadata_event(ev, queue_data):
    reply_id = ev.get("reply_to_message_id")
    caption = ev.get("caption", "")

    # Single video Reply
    if reply_id:
        video = find_video_by_message(queue_data, reply_id)

        if video:
            video["caption"] = caption
            video["metadata_received"] = True
            video["updated_at"] = now_ist()
            save_queue(queue_data)

            send_telegram_message(
                ev.get("chat_id"),
                f"✅ Metadata received for video #{video.get('id')}\n"
                "You can now run the upload workflow."
            )

            return True

    # Bulk metadata
    bulk_videos = ev.get("videos", [])

    if bulk_videos:
        pending = [
            v for v in queue_data["videos"]
            if v.get("status") == "pending_metadata"
        ]

        for index, metadata in enumerate(bulk_videos):
            if index >= len(pending):
                break

            pending[index]["caption"] = clean_str(metadata.get("caption"))
            pending[index]["metadata_received"] = True
            pending[index]["updated_at"] = now_ist()

        save_queue(queue_data)

        send_telegram_message(
            ev.get("chat_id"),
            f"✅ Bulk metadata received for {min(len(bulk_videos), len(pending))} videos."
        )

        return True

    return False


def main():
    event = load_github_event()
    ev = extract_payload(event)
    queue_data = load_queue()

    # Metadata-only event: do not attempt upload without video
    if ev.get("metadata_only"):
        if process_metadata_event(ev, queue_data):
            return

        send_telegram_message(
            ev.get("chat_id"),
            "⚠️ Metadata received, but matching video is not in queue yet."
        )
        return

    file_id = clean_str(os.environ.get("TELEGRAM_FILE_ID")) or ev["file_id"]
    file_unique_id = clean_str(os.environ.get("TELEGRAM_FILE_UNIQUE_ID")) or ev["file_unique_id"]
    caption = clean_str(os.environ.get("TELEGRAM_CAPTION")) or ev["caption"]
    chat_id = clean_id(os.environ.get("TELEGRAM_CHAT_ID")) or ev["chat_id"]
    message_id = clean_id(os.environ.get("TELEGRAM_MESSAGE_ID")) or ev["message_id"]

    if not file_id:
        raise RuntimeError("TELEGRAM_FILE_ID is missing")

    dup = is_duplicate_by_id(queue_data, file_unique_id, file_id)

    if dup:
        send_telegram_message(
            chat_id,
            f"⚠️ Duplicate video detected\n"
            f"Title: {dup.get('title')}\n"
            f"Link: {dup.get('youtube_url', 'Processing')}"
        )
        return

    # Video without metadata: save pending and wait
    if not caption.strip():
        record = {
            "id": len(queue_data["videos"]) + 1,
            "file_id": file_id,
            "file_unique_id": file_unique_id,
            "chat_id": chat_id,
            "message_id": message_id,
            "caption": "",
            "title": "",
            "status": "pending_metadata",
            "metadata_received": False,
            "youtube_url": "",
            "file_hash": "",
            "created_at": now_ist(),
            "updated_at": now_ist(),
        }

        queue_data["videos"].append(record)
        save_queue(queue_data)

        send_telegram_message(
            chat_id,
            f"📥 Video received and saved as pending metadata.\n"
            f"Video ID: {record['id']}\n"
            "Reply to this video with Title, Description and Hashtags."
        )
        return

    title, desc, tags, visibility = parse_caption(caption, ev.get("visibility", ""))

    record = {
        "id": len(queue_data["videos"]) + 1,
        "file_id": file_id,
        "file_unique_id": file_unique_id,
        "chat_id": chat_id,
        "message_id": message_id,
        "caption": caption,
        "title": title,
        "status": "uploading",
        "metadata_received": True,
        "visibility": visibility,
        "file_hash": "",
        "youtube_url": "",
        "error": "",
        "created_at": now_ist(),
        "updated_at": now_ist(),
    }

    queue_data["videos"].append(record)
    save_queue(queue_data)

    try:
        video_path = download_telegram_video(file_id, chat_id, message_id)
        file_hash = compute_sha256(video_path)

        duplicate_hash = is_duplicate_by_hash(queue_data, file_hash)

        if duplicate_hash:
            record["status"] = "duplicate"
            record["file_hash"] = file_hash
            save_queue(queue_data)

            send_telegram_message(
                chat_id,
                f"⚠️ Same video already uploaded.\n"
                f"Title: {duplicate_hash.get('title')}\n"
                f"Link: {duplicate_hash.get('youtube_url')}"
            )
            return

        record["file_hash"] = file_hash

        youtube_url = upload_to_youtube(
            video_path,
            title,
            desc,
            tags,
            visibility
        )

        record["status"] = "uploaded"
        record["youtube_url"] = youtube_url
        record["updated_at"] = now_ist()

        save_queue(queue_data)

        send_telegram_message(
            chat_id,
            f"✅ YouTube Upload Complete!\n\n"
            f"📌 Title: {title}\n"
            f"🔗 Link: {youtube_url}"
        )

    except Exception as e:
        record["status"] = "failed"
        record["error"] = str(e)
        record["updated_at"] = now_ist()
        save_queue(queue_data)

        send_telegram_message(
            chat_id,
            f"❌ Upload Failed\nTitle: {title}\nError: {e}"
        )
        raise


if __name__ == "__main__":
    main()
