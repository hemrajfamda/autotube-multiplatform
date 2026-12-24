# AutoTube Telegram-to-YouTube Automation

## Features
- **Auto Caption Parsing:** Extracts Title, Description, `#Hashtags` (YouTube Tags), and `Visibility: public/unlisted/private`.
- **Dual-Engine Downloader (Up to 2 GB):** Uses Telegram Bot API (<20 MB) with automatic Telethon MTProto fallback (>20 MB).
- **Duplicate Prevention:** Checks both Telegram `file_unique_id` and video SHA-256 content hash.
- **Queue & Status Tracking:** Saves full history in `queue.json`.
- **Telegram Commands:**
  - `/status` — Live summary (Total uploaded, Today, Uploading, Pending, Failed)
  - `/uploaded` — List of uploaded videos with YouTube links
  - `/sheet` — Download `.csv` report
  - `/pdf` — Download `.pdf` report
  - `/image` — Download `.png` dashboard summary card
  - `/retry` — Retry failed uploads

## Required GitHub Secrets
Add these under **Settings → Secrets and variables → Actions**:
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_API_ID` (from my.telegram.org, for >20MB videos/ZIPs and >49MB previews)
- `TELEGRAM_API_HASH` (from my.telegram.org, for >20MB videos/ZIPs and >49MB previews)
- `YOUTUBE_CLIENT_ID` / `YOUTUBE_CLIENT_SECRET` / `YOUTUBE_REFRESH_TOKEN` (and `_2`, `_3` for `channel2`, `channel3`)

Optional Repository Variable:
- `SCHEDULE_SLOTS_IST` — Comma-separated daily IST upload slots (default: `09:00,15:00,18:00`)

## ZIP Batch Pipeline (alongside existing flow)
Existing single/bulk video & reply-metadata flows remain unchanged. Whenever a `.zip` file is sent in a channel group (`channel1`, `channel2`, `channel3`):
1. Downloads the ZIP from Telegram (Bot API <20 MB, Telethon fallback up to 2 GB).
2. Safely extracts videos and metadata files (with Zip Slip & junk-file protection).
3. Matches videos with metadata automatically using any of these formats:
   - Sidecar files with matching name (`01_topic.mp4` + `01_topic.txt` / `.md` / `.json`)
   - Combined `.json` manifest (list or filename-keyed dict)
   - Combined `.csv` manifest (`file_name` / `number`, `title`, `description`, `tags`, `visibility`)
   - Combined bulk `.txt` / `.md` with `VIDEO 1`, `VIDEO 2` blocks (or `---` separators)
   - Unmatched videos stay as `pending_metadata` so you can reply to their preview on Telegram.
4. Prepares YouTube fields (`title`, `description`, `tags`, `visibility`, and `youtube_queries`).
5. Converts/remuxes each video to streaming H.264/AAC MP4 (`ffmpeg` + `+faststart`) and sends every MP4 back to the Telegram group as a preview with its **Job ID**, **schedule time (IST)**, **title**, and **YouTube queries**. The preview `file_id` and `message_id` returned by Telegram are saved in `queue.json` (no large video binaries committed to Git).
6. Auto-assigns upcoming IST upload slots (`09:00,15:00,18:00` by default) and sends a full schedule summary to the group. Check anytime with `/schedule`.

### Webhook Event for Apps Script / Bot
Send `repository_dispatch` with `event_type: "telegram_zip_upload"` (or even `telegram_video_upload` with `file_name` ending in `.zip` / `mime_type: "application/zip"`):
```json
{
  "event_type": "telegram_zip_upload",
  "client_payload": {
    "channel_id": "channel1",
    "chat_id": "-1005846537911",
    "message_id": "123",
    "file_id": "<telegram_document_file_id>",
    "file_name": "batch.zip",
    "mime_type": "application/zip"
  }
}
```

## Multi-Platform Publishing: Facebook Page & Instagram Reels
Each channel (`channel1`, `channel2`, `channel3`) can optionally connect to its own Facebook Page and linked Instagram Business/Creator account. Publishing is non-blocking — YouTube uploads succeed even if Facebook or Instagram is not configured or fails.

Add these under **Settings → Secrets and variables → Actions** (no suffix for `channel1`, `_2` for `channel2`, `_3` for `channel3`):
- `META_APP_ID` / `META_APP_ID_2` / `META_APP_ID_3`
- `META_APP_SECRET` / `META_APP_SECRET_2` / `META_APP_SECRET_3`
- `FB_PAGE_ID` / `FB_PAGE_ID_2` / `FB_PAGE_ID_3`
- `FB_PAGE_ACCESS_TOKEN` / `FB_PAGE_ACCESS_TOKEN_2` / `FB_PAGE_ACCESS_TOKEN_3`
- `IG_USER_ID` / `IG_USER_ID_2` / `IG_USER_ID_3`
- `IG_ACCESS_TOKEN` / `IG_ACCESS_TOKEN_2` / `IG_ACCESS_TOKEN_3` *(optional; defaults to `FB_PAGE_ACCESS_TOKEN*`)*

To convert `META_APP_ID`, `META_APP_SECRET`, and a short-lived User Token (from Meta Graph API Explorer with `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`, `instagram_basic`, `instagram_content_publish`) into a permanent Page Access Token + auto-detected `FB_PAGE_ID` and `IG_USER_ID`, run:
```bash
python scripts/meta_setup.py --channel channel3
```


