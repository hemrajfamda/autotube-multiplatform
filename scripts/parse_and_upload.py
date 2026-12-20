import asyncio
import hashlib
import json
import os
import re
from datetime import datetime, timezone, timedelta

import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from telethon import TelegramClient

IST = timezone(timedelta(hours=5, minutes=30))
QUEUE_FILE = "queue.json"


def now_ist():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def load_queue():
    if not os.path.exists(QUEUE_FILE):
        return {"videos": []}
    with open(QUEUE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_queue(data):
    with open(QUEUE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def send_telegram_message(chat_id: str, text: str):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token or not chat_id:
        return
    requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat_id, "text": text, "disable_web_page_preview": False},
        timeout=30,
    )


def parse_caption(caption: str):
    caption = (caption or "").replace("\r\n", "\n").strip()
    hashtags = list(dict.fromkeys(re.findall(r"#(\w+)", caption)))

    vis_match = re.search(
        r"(?im)^[^\w\n]*visibility\s*[:\-]\s*(public|unlisted|private)\b", caption
    )
    visibility = (
        vis_match.group(1).lower()
        if vis_match
        else os.environ.get("YOUTUBE_VISIBILITY", "public")
    )
    clean_caption = re.sub(
        r"(?im)^[^\w\n]*visibility\s*[:\-]\s*(public|unlisted|private)\s*$", "", caption
    ).strip()

    title = ""
    desc = ""

    # Case 1: Caption me "Title:" ya "Description:" likha ho (single ya multi-line)
    title_header = re.search(r"(?im)^[^\w\n]*title\s*[:\-]\s*(.*)$", clean_caption)
    desc_header = re.search(r"(?im)^[^\w\n]*description\s*[:\-]\s*(.*)$", clean_caption)

    if title_header:
        # Title: ke baad same line ya agli line se title uthao
        title_inline = title_header.group(1).strip()
        after_title = clean_caption[title_header.end():]
        if desc_header and desc_header.start() > title_header.start():
            between = clean_caption[title_header.end():desc_header.start()].strip()
            title = title_inline if title_inline else (between.splitlines()[0].strip() if between else "")
            desc_inline = desc_header.group(1).strip()
            after_desc = clean_caption[desc_header.end():].strip()
            desc = "\n".join(p for p in [desc_inline, after_desc] if p).strip()
        else:
            remaining_lines = [l.strip() for l in after_title.splitlines() if l.strip()]
            if title_inline:
                title = title_inline
                desc = "\n".join(remaining_lines)
            elif remaining_lines:
                title = remaining_lines[0]
                desc = "\n".join(remaining_lines[1:])
    else:
        # Case 2: Bina label ke seedha caption (1st line = Title, baaki = Description)
        lines = [line.strip() for line in clean_caption.splitlines() if line.strip()]
        if lines:
            title = lines[0]
            desc = "\n".join(lines[1:]) if len(lines) > 1 else lines[0]

    # Cleanup markdown stars/extra spaces from title
    title = re.sub(r"^\*+|\*+$", "", title).strip()
    if not title:
        title = "Untitled Video"

    if not desc:
        desc = title

    # Missing hashtags ko description ke end me add karo (bina duplicate kiye)
    missing_tags = [f"#{h}" for h in hashtags if f"#{h}".lower() not in desc.lower()]
    if missing_tags:
        desc = f"{desc}\n\n{' '.join(missing_tags)}".strip()

    return title[:100], desc[:5000], hashtags[:15], visibility


def is_duplicate_by_id(queue_data, file_unique_id: str, file_id: str):
    for item in queue_data["videos"]:
        if item.get("status") in ("uploaded", "uploading"):
            if file_unique_id and item.get("file_unique_id") == file_unique_id:
                return item
            if file_id and item.get("file_id") == file_id:
                return item
    return None


def is_duplicate_by_hash(queue_data, file_hash: str):
    for item in queue_data["videos"]:
        if item.get("status") == "uploaded" and item.get("file_hash") == file_hash:
            return item
    return None


def compute_sha256(path: str):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


async def fetch_caption_with_telethon(chat_id: str, message_id: str):
    api_id = int(os.environ["TELEGRAM_API_ID"])
    api_hash = os.environ["TELEGRAM_API_HASH"]
    bot_token = os.environ["TELEGRAM_BOT_TOKEN"]

    client = TelegramClient("bot_session_caption", api_id, api_hash)
    await client.start(bot_token=bot_token)
    try:
        msg = await client.get_messages(int(chat_id), ids=int(message_id))
        if msg and getattr(msg, "message", None):
            return msg.message.strip()
        return ""
    finally:
        await client.disconnect()


async def download_with_telethon(chat_id: str, message_id: str, out_path: str):
    api_id = int(os.environ["TELEGRAM_API_ID"])
    api_hash = os.environ["TELEGRAM_API_HASH"]
    bot_token = os.environ["TELEGRAM_BOT_TOKEN"]

    client = TelegramClient("bot_session", api_id, api_hash)
    await client.start(bot_token=bot_token)
    try:
        msg = await client.get_messages(int(chat_id), ids=int(message_id))
        if not msg or not msg.media:
            raise RuntimeError("Telethon: Message or media not found.")
        await client.download_media(msg, file=out_path)
    finally:
        await client.disconnect()
    return out_path


def download_telegram_video(file_id: str, chat_id: str, message_id: str, out_path: str = "video.mp4"):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    resp = requests.get(
        f"https://api.telegram.org/bot{token}/getFile",
        params={"file_id": file_id},
        timeout=30,
    ).json()

    if resp.get("ok") and resp.get("result", {}).get("file_path"):
        file_path = resp["result"]["file_path"]
        with requests.get(f"https://api.telegram.org/file/bot{token}/{file_path}", stream=True, timeout=300) as r:
            r.raise_for_status()
            with open(out_path, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)
        return out_path

    if os.environ.get("TELEGRAM_API_ID") and os.environ.get("TELEGRAM_API_HASH") and chat_id and message_id:
        print("Bot API limit hit (>20MB). Switching to Telethon MTProto...")
        return asyncio.run(download_with_telethon(chat_id, message_id, out_path))

    raise RuntimeError(f"Telegram download failed: {resp.get('description', 'Unknown error')}")


def upload_to_youtube(video_path: str, title: str, description: str, tags: list, visibility: str):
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
    media = MediaFileUpload(video_path, mimetype="video/mp4", resumable=True, chunksize=5 * 1024 * 1024)
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        _, response = request.next_chunk()

    return f"https://youtu.be/{response['id']}"


def main():
    file_id = os.environ.get("TELEGRAM_FILE_ID", "").strip()
    file_unique_id = os.environ.get("TELEGRAM_FILE_UNIQUE_ID", "").strip()
    caption = os.environ.get("TELEGRAM_CAPTION", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    message_id = os.environ.get("TELEGRAM_MESSAGE_ID", "").strip()

    if not file_id:
        raise RuntimeError("TELEGRAM_FILE_ID is missing")

    # Agar env me caption khali aaya ho, to Telegram message se direct caption nikal lo
    if not caption and os.environ.get("TELEGRAM_API_ID") and os.environ.get("TELEGRAM_API_HASH") and chat_id and message_id:
        try:
            print("TELEGRAM_CAPTION is empty. Fetching caption directly from Telegram message...")
            caption = asyncio.run(fetch_caption_with_telethon(chat_id, message_id))
        except Exception as cap_err:
            print(f"Could not fetch caption via Telethon: {cap_err}")

    print(f"Received Caption: {repr(caption)}")

    queue_data = load_queue()

    dup = is_duplicate_by_id(queue_data, file_unique_id, file_id)
    if dup:
        msg = (
            f"⚠️ Duplicate Video Detected! यह वीडियो पहले ही अपलोड हो चुका है।\n"
            f"📌 Title: {dup.get('title')}\n"
            f"🔗 Link: {dup.get('youtube_url', 'Processing...')}"
        )
        print(msg)
        send_telegram_message(chat_id, msg)
        return

    title, desc, tags, visibility = parse_caption(caption)
    print(f"Parsed Title: {title}")
    print(f"Parsed Visibility: {visibility} | Tags: {tags}")

    record = {
        "id": len(queue_data["videos"]) + 1,
        "file_id": file_id,
        "file_unique_id": file_unique_id,
        "chat_id": chat_id,
        "message_id": message_id,
        "title": title,
        "caption": caption,
        "visibility": visibility,
        "status": "uploading",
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
        dup_hash = is_duplicate_by_hash(queue_data, file_hash)
        if dup_hash:
            queue_data["videos"].pop()
            save_queue(queue_data)
            msg = (
                f"⚠️ Duplicate Video (Same File Content)! यह वीडियो पहले से अपलोड है।\n"
                f"📌 Title: {dup_hash.get('title')}\n"
                f"🔗 Link: {dup_hash.get('youtube_url')}"
            )
            print(msg)
            send_telegram_message(chat_id, msg)
            return

        record["file_hash"] = file_hash
        youtube_url = upload_to_youtube(video_path, title, desc, tags, visibility)

        record["status"] = "uploaded"
        record["youtube_url"] = youtube_url
        record["updated_at"] = now_ist()
        save_queue(queue_data)

        msg = f"✅ Video Uploaded to YouTube!\n\n📌 Title: {title}\n🔗 Link: {youtube_url}"
        print(msg)
        send_telegram_message(chat_id, msg)

    except Exception as e:
        record["status"] = "failed"
        record["error"] = str(e)
        record["updated_at"] = now_ist()
        save_queue(queue_data)

        err_msg = f"❌ Upload Failed!\n\n📌 Title: {title}\n⚠️ Error: {str(e)}\n\nदोबारा कोशिश के लिए /retry भेजें।"
        print(err_msg)
        send_telegram_message(chat_id, err_msg)
        raise


if __name__ == "__main__":
    main()
