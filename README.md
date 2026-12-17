# AutoTube Flow — Direct MP4 YouTube Queue

Built from the original AutoTube Flow ZIP. Existing queue JSON, Telegram API endpoint, dashboard webhook reporting and YouTube upload flow are retained where applicable; HTML rendering and the three background music files are removed.

## Video flow
1. Send a ready-made MP4 to the Telegram bot/group.
2. Add optional caption metadata:
   ```
   TITLE: Video title
   DESCRIPTION: YouTube description
   HASHTAGS: #TagOne #TagTwo #Shorts
   VISIBILITY: public
   ```
3. Telegram webhook starts GitHub Actions with the Telegram message/file details.
4. GitHub downloads the original MP4 and uploads it directly to YouTube; no HTML-to-video, music mixing, or re-encoding is performed.
5. Upload link and success/failure status are sent to the configured Telegram group. Dashboard webhook reporting is retained as optional.

## Large files over Telegram Bot API's 20 MB download ceiling
The Telegram Bot API file download route is not suitable for large files. This workflow includes a **Telegram client API (Telethon)** download path that retrieves the media from the source Telegram chat/message. Configure GitHub Secrets:
- `TELEGRAM_API_ID`
- `TELEGRAM_API_HASH`
- `TELETHON_SESSION_STRING`

Also retain `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_WEBHOOK_SECRET`, `GITHUB_TOKEN`, `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`.
The webhook passes source chat ID and message ID to GitHub. For large-file download, Telethon requires a valid logged-in session string for a Telegram user/client account; never publish or share this session string.

Optional existing Dashboard secrets:
- `DASHBOARD_WEBHOOK_URL`
- `DASHBOARD_WEBHOOK_SECRET`

## Queue schedule
`data/video-queue.json` is set to Asia/Kolkata, 3 daily slots: 09:00, 15:00, 18:00. This config stores the intended schedule. The original ZIP has a queue store but no separate queue scheduler/worker that automatically claims one pending item at each slot. Therefore, automatic three-slot dispatch still needs the existing Apps Script/queue trigger to call this workflow at those times and pass the next pending video. This ZIP does not falsely claim the cron queue processor already exists.

## Timeout
GitHub Actions job timeout is 360 minutes (6 hours). This is the maximum workflow job runtime setting, not a guaranteed video duration/download limit. Large file size, runner disk, network and YouTube API limits still apply.

Keep a backup of your repo before replacing it. Code has not been live-tested with your Telegram account, YouTube channel or Dashboard.
