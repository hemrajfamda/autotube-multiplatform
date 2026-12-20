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
- `TELEGRAM_API_ID` (from my.telegram.org, for >20MB videos)
- `TELEGRAM_API_HASH` (from my.telegram.org, for >20MB videos)
- `YOUTUBE_CLIENT_ID`
- `YOUTUBE_CLIENT_SECRET`
- `YOUTUBE_REFRESH_TOKEN`
