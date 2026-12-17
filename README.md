# AutoTube MultiPlatform Automation

A complete, standalone, serverless multi-platform video publishing automation system built with **Python, Telegram Bot API + Telethon MTProto, Google Sheets, Google Apps Script, YouTube Data API v3, Meta Graph API (Instagram Reels & Facebook Page), and GitHub Actions** — requiring **no rented VPS or permanent server**.

> **Isolation Guarantee:** This is a brand-new, self-contained repository. Deploying it in its own Private GitHub repository with its own Telegram Bot, Google Sheet, and API credentials will **not** modify, replace, or interfere with any existing AutoTube repository or YouTube channel.
>
> **Verification Status:** Unit-tested & syntax-verified (14/14 automated tests passing). Live publishing requires completing the credential & API setup steps below. See `TESTING.md` for full details.

---

## 1. Architecture

```text
Telegram (Private Group / Channel / Chat)
   │  (Send 1 or 100 MP4 videos as video or document)
   ▼
Telegram Bot Receiver (telegram_bot.py — runs in GitHub Actions poll_once or local polling)
   ▼
Queue Manager & Timezone Scheduler (queue_manager.py + scheduler.py)
   ▼
Google Sheets Persistent Queue ('queue' & 'settings' tabs) + Optional Apps Script Dashboard
   ▼
GitHub Actions Scheduled Runner (.github/workflows/upload.yml -> runner.py)
   ├── Method A: Telegram Bot API Download (<= 20 MB)
   └── Method B: Telethon MTProto Fallback (> 20 MB, original MP4 preserved)
   ▼
Multi-Platform Publishers (Independent per-platform tracking):
   ├── YouTube Data API v3 (OAuth 2.0 Resumable Upload)
   ├── Instagram Graph API Reels (via Cloudinary / AWS S3 / Cloudflare R2 public URL)
   └── Facebook Page Video API (Simple & 3-Phase Resumable Upload)
   ▼
Telegram Reports (Per-Video Report + Bulk Progress + Live /status + Completion Summary)
   ▼
Temporary MP4 & Hosted Media Cleanup
```

---

## 2. Project File Structure

```text
AutoTube-MultiPlatform/
├── .github/workflows/upload.yml      # Scheduled & manual GitHub Actions workflow
├── scripts/
│   ├── generate_telethon_session.py  # One-time Telethon StringSession generator
│   └── generate_youtube_token.py     # One-time YouTube OAuth2 refresh token generator
├── tests/
│   └── test_autotube.py              # 14 automated unit tests
├── config.py                         # Config & environment secret loader
├── config.json                       # Schedule, timezone, modes, and platform toggles
├── scheduler.py                      # Asia/Kolkata slot & continuous queue scheduler
├── queue_store.py                    # Google Sheets (Service Account) & In-Memory store
├── queue_manager.py                  # Queue state machine, duplicate guard, retries, stats
├── telegram_bot.py                   # Bulk MP4 ingestion & full bot command handler
├── telegram_download.py              # Method A Bot API + automatic Method B fallback
├── mtproto_downloader.py             # Method B Telethon MTProto >20 MB downloader
├── media_host.py                     # Cloudinary / Amazon S3 / Cloudflare R2 adapter
├── youtube_upload.py                 # Real YouTube Data API v3 resumable uploader
├── instagram_upload.py               # Real Meta Instagram Graph API Reels publisher
├── facebook_upload.py                # Real Meta Facebook Page video publisher
├── telegram_report.py                # Upload, progress, live status & completion reports
├── runner.py                         # Main GitHub Actions execution entrypoint
├── google_apps_script.gs             # Google Sheets Dashboard & manual workflow trigger
├── requirements.txt                  # Python dependencies
├── .env.example                      # Environment variable template
├── .gitignore                        # Prevents committing secrets/sessions/MP4s
├── README.md                         # English documentation
├── README_HINDI.md                   # Hindi documentation
└── TESTING.md                        # Automated test report & live requirements
```

---

## 3. Scheduling Behavior & GitHub Actions Timing Limitation

### Default Daily Schedule (`Asia/Kolkata`)
- **09:00 AM** — Video 1
- **01:00 PM** — Video 2
- **03:00 PM** — Video 3
- **06:00 PM** — Video 4

Videos are assigned to the next available unoccupied slot in exact arrival order:
- Arrives at 08:00 AM → assigned to **09:00 AM**
- Arrives at 10:00 AM → assigned to **01:00 PM**
- Arrives at 02:00 PM → assigned to **03:00 PM**
- Arrives at 04:00 PM → assigned to **06:00 PM**
- Arrives after 06:00 PM → assigned to **next day 09:00 AM**

### Queue Modes (`config.json` -> `queue_mode`)
1. **`scheduled` (Default):** Publishes videos one by one strictly as their daily slots become due (`scheduled_at <= now`).
2. **`continuous`:** Publishes queued videos sequentially with `continuous_mode_delay_seconds` delay and `max_jobs_per_run` rate limiting.

### Important GitHub Actions Cron Limitation
GitHub Actions scheduled workflows (`cron`) **do not guarantee exact-minute execution**; during peak GitHub load, cron runs can be delayed by 3–15 minutes.
**How this system solves it reliably:**
- `.github/workflows/upload.yml` runs every 15 minutes (`*/15 * * * *`) with a `concurrency` lock (`cancel-in-progress: false`).
- `runner.py` checks `scheduled_at <= now` rather than matching an exact minute. Even if GitHub Actions triggers at 09:07 AM instead of 09:00 AM, the 09:00 AM video is immediately detected as due and published once.
- A `PROCESSING` lock in Google Sheets plus GitHub Actions `concurrency` guarantees a video is **never published twice**, even if a run overlaps or is triggered manually.

---

## 4. Step-by-Step Setup Guides

### Step 1: Telegram Bot & Private Group/Channel Setup
1. Open Telegram and message **@BotFather** → send `/newbot` → choose a name and username → copy the **Bot Token** (`TELEGRAM_BOT_TOKEN`).
2. Create a **Private Telegram Group** (or Channel) for your videos and add your new bot as an **Administrator** (with permission to read and send messages).
3. In BotFather, run `/setprivacy` → select your bot → **Disable** (so the bot can receive videos & commands in your private group).
4. Send a test message in your group, then open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser to find the numeric `"chat":{"id": -100...}`. Save this as `TELEGRAM_CHAT_ID`.

### Step 2: Telethon MTProto Setup (Required for Videos > 20 MB)
Telegram's hosted Bot API blocks downloads over 20 MB. When a video exceeds 20 MB, AutoTube automatically falls back to Telethon MTProto without compressing or altering your MP4.
1. Go to [https://my.telegram.org](https://my.telegram.org) → **API development tools** → create an app → copy `api_id` (`TELEGRAM_API_ID`) and `api_hash` (`TELEGRAM_API_HASH`).
2. Make sure your **personal Telegram user account** is a member of the same private group/channel where you upload videos.
3. Run the included helper script once on your computer (or Android Termux):
   ```bash
   pip install telethon
   python scripts/generate_telethon_session.py
   ```
4. Enter your phone number and Telegram login OTP. Copy the printed session string into GitHub Secrets as `TELETHON_SESSION`. **Never commit it to Git.**

### Step 3: Google Sheets & Service Account Setup
1. Create a new Google Sheet and copy its ID from the URL (`https://docs.google.com/spreadsheets/d/<GOOGLE_SHEET_ID>/edit`).
2. In [Google Cloud Console](https://console.cloud.google.com):
   - Create a project (or use a dedicated project for this new system).
   - Enable **Google Sheets API** and **Google Drive API**.
   - Go to **IAM & Admin → Service Accounts** → Create Service Account → create a **JSON Key** and download it.
3. Open the downloaded JSON file, find `client_email`, and **Share your Google Sheet with that email as Editor**.
4. Copy the entire JSON content of that key file into GitHub Secrets as `GOOGLE_SERVICE_ACCOUNT_JSON`.
5. AutoTube automatically creates/verifies the `queue` tab with all 17 required columns (`job_id` through `completed_at`) and the `settings` tab.

### Step 4: YouTube Data API v3 (OAuth 2.0) Setup
> YouTube publishing will not work until OAuth 2.0 and YouTube Data API v3 are configured.
1. In Google Cloud Console, enable **YouTube Data API v3**.
2. Go to **APIs & Services → OAuth consent screen** → choose **External**, add your Google account as a **Test User**, and add scope `https://www.googleapis.com/auth/youtube.upload`.
3. Go to **Credentials → Create Credentials → OAuth client ID → Desktop app** → download `client_secret.json`.
4. Run the included helper script once locally:
   ```bash
   pip install google-auth-oauthlib
   python scripts/generate_youtube_token.py client_secret.json
   ```
5. Sign in with the YouTube channel account you want to publish to. Copy the printed `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, and `YOUTUBE_REFRESH_TOKEN` into GitHub Secrets.

### Step 5: Meta Graph API Setup (Instagram Reels & Facebook Page)
> **Important Meta API Requirements:**
> - **Instagram Reels** requires an **Instagram Professional (Business or Creator) account** linked to a **Facebook Page**.
> - **Facebook Video Upload** supports **Facebook Pages only** (Meta's official Graph API does not allow automated publishing to personal Facebook profiles).
1. Go to [Meta for Developers](https://developers.facebook.com/) → Create a **Business** App → add **Facebook Login for Business** / **Instagram Graph API**.
2. Link your Instagram Professional account to your Facebook Page in Facebook Page Settings.
3. Generate a **Long-Lived Page Access Token** (or System User Token in Meta Business Manager) with permissions:
   - `pages_show_list`
   - `pages_read_engagement`
   - `pages_manage_posts`
   - `publish_video`
   - `instagram_basic`
   - `instagram_content_publish`
4. Find your **Facebook Page ID** (`META_PAGE_ID`) and query `GET /{META_PAGE_ID}?fields=instagram_business_account&access_token=...` to get your **Instagram User ID** (`META_IG_USER_ID`).
5. Store `META_ACCESS_TOKEN`, `META_IG_USER_ID`, `META_PAGE_ID`, and `META_GRAPH_VERSION` (e.g., `v21.0`) in GitHub Secrets.

### Step 6: Public Media Hosting Setup (Required for Instagram Reels)
Meta's Instagram Graph API requires a publicly accessible HTTPS URL to pull the MP4 video. AutoTube uploads the MP4 temporarily, publishes the Reel, and immediately deletes the temporary hosted copy.

Choose **one** provider and set `MEDIA_HOST_PROVIDER`:
- **Option A: Cloudinary (Easiest free tier)**
  - `MEDIA_HOST_PROVIDER` = `cloudinary`
  - `CLOUDINARY_CLOUD_NAME` = your Cloud Name
  - `MEDIA_HOST_API_KEY` = your Cloudinary API Key
  - `MEDIA_HOST_SECRET` = your Cloudinary API Secret
- **Option B: Cloudflare R2**
  - `MEDIA_HOST_PROVIDER` = `r2`
  - `S3_BUCKET_NAME` = bucket name
  - `S3_ENDPOINT_URL` = `https://<account_id>.r2.cloudflarestorage.com`
  - `S3_PUBLIC_BASE_URL` = your public `r2.dev` or custom domain URL
  - `MEDIA_HOST_API_KEY` = R2 Access Key ID
  - `MEDIA_HOST_SECRET` = R2 Secret Access Key
- **Option C: Amazon S3**
  - `MEDIA_HOST_PROVIDER` = `s3`
  - `S3_BUCKET_NAME`, `S3_REGION`, `MEDIA_HOST_API_KEY`, `MEDIA_HOST_SECRET` (optional `S3_PUBLIC_BASE_URL`; falls back to 1-hour presigned HTTPS URL).

*If media hosting is not configured, Instagram Reels will cleanly report an error instead of falsely reporting success.*

### Step 7: GitHub Secrets Setup
Create a **Private GitHub repository** (recommended for security), then go to **Settings → Secrets and variables → Actions → New repository secret** and add:

| Secret Name | Required For |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Telegram Bot & reporting |
| `TELEGRAM_CHAT_ID` | Restricting bot to your group/channel |
| `TELEGRAM_API_ID` | MTProto >20 MB downloads |
| `TELEGRAM_API_HASH` | MTProto >20 MB downloads |
| `TELETHON_SESSION` | MTProto >20 MB downloads |
| `GOOGLE_SHEET_ID` | Google Sheets queue |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | Google Sheets auth |
| `YOUTUBE_CLIENT_ID` | YouTube uploads |
| `YOUTUBE_CLIENT_SECRET` | YouTube uploads |
| `YOUTUBE_REFRESH_TOKEN` | YouTube uploads |
| `META_ACCESS_TOKEN` | Instagram Reels & Facebook Page |
| `META_IG_USER_ID` | Instagram Reels |
| `META_PAGE_ID` | Facebook Page |
| `META_GRAPH_VERSION` | Meta API version (e.g., `v21.0`) |
| `MEDIA_HOST_PROVIDER` | `cloudinary`, `s3`, or `r2` |
| `CLOUDINARY_CLOUD_NAME` | Cloudinary hosting |
| `MEDIA_HOST_API_KEY` | Cloudinary / S3 / R2 key |
| `MEDIA_HOST_SECRET` | Cloudinary / S3 / R2 secret |
| `S3_BUCKET_NAME` | S3 / R2 hosting |
| `S3_REGION` | S3 / R2 hosting |
| `S3_ENDPOINT_URL` | Cloudflare R2 endpoint |
| `S3_PUBLIC_BASE_URL` | Cloudflare R2 / S3 public base URL |

### Step 8: Enable GitHub Actions & Run a Manual Test
1. Open your GitHub repository → **Actions** tab → enable workflows if prompted.
2. Select **AutoTube MultiPlatform Upload Runner** → click **Run workflow** → click the green **Run workflow** button.
3. Inspect the live logs to confirm Telegram polling, Google Sheets connection, and queue processing work cleanly.

### Step 9: Optional Google Apps Script Dashboard
1. Open your Google Sheet → **Extensions → Apps Script**.
2. Paste the contents of `google_apps_script.gs` and save.
3. Go to **Project Settings → Script Properties** and add:
   - `GITHUB_TOKEN` (GitHub Fine-Grained Personal Access Token with **Actions: Read & Write** on this repo)
   - `GITHUB_OWNER` (your GitHub username)
   - `GITHUB_REPO` (your new repository name)
   - `GITHUB_WORKFLOW_FILE` = `upload.yml`
4. Reload your Google Sheet and use the **AutoTube Control** menu to refresh the dashboard or trigger GitHub Actions manually.

---

## 5. Telegram Bot Commands

| Command | Description |
|---|---|
| `/start` | Welcome message and quick instructions |
| `/status` | Live bulk status: Total, Uploaded, Pending, Uploading, Failed, Remaining, Progress %, Next Slot |
| `/queue` | Pending videos in order with Job IDs and scheduled times |
| `/history` | Successfully uploaded videos and their published URLs |
| `/failed` | Failed / partial uploads and their error reasons |
| `/retry [JOB_ID]` | Safely retries failed uploads (skips platforms that already succeeded) |
| `/pause` | Pauses new scheduled publishing without deleting queued videos |
| `/resume` | Resumes scheduled publishing |
| `/cancel <JOB_ID>` | Cancels a pending video (asks for `/cancel <JOB_ID> CONFIRM` first) |
| `/help` | Lists all commands |

---

## 6. Uploading to GitHub from Android / Mobile

1. Extract `AutoTube-MultiPlatform.zip` on your phone using your file manager (or ZArchiver).
2. Open Chrome on Android, go to [https://github.com/new](https://github.com/new), enable **Desktop site** in Chrome menu if needed, create a **Private** repository (e.g., `AutoTube-MultiPlatform`), and initialize with a blank README.
3. **Option A (Browser Upload):** Tap **Add file → Upload files**, select the files from the extracted folder, and commit. *(Note: To upload `.github/workflows/upload.yml` via browser, tap **Add file → Create new file**, type `.github/workflows/upload.yml` as the filename, and paste its contents.)*
4. **Option B (Termux — Recommended for clean full folder push):**
   ```bash
   pkg update && pkg install git python
   cd /sdcard/Download/AutoTube-MultiPlatform
   git init
   git branch -M main
   git add .
   git commit -m "Initial AutoTube MultiPlatform setup"
   git remote add origin https://github.com/<YOUR_USERNAME>/AutoTube-MultiPlatform.git
   git push -u origin main
   ```
5. In GitHub mobile/desktop browser, open **Settings → Secrets and variables → Actions** and add all required secrets.

---

## 7. Troubleshooting Guide

- **Video > 20 MB fails to download:** Verify `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, and `TELETHON_SESSION` are set, and confirm your Telegram user account (not just the bot) is a member of the private group/channel.
- **Instagram returns "Public media hosting required":** Set `MEDIA_HOST_PROVIDER` (`cloudinary`, `s3`, or `r2`) and its matching secrets in GitHub Secrets.
- **Instagram returns OAuth/Permissions error:** Ensure the Instagram account is a **Professional (Business/Creator)** account linked to a Facebook Page, and your Meta token includes `instagram_content_publish`.
- **YouTube returns `invalid_grant`:** If your Google Cloud OAuth consent screen is in **Testing** mode, refresh tokens expire after 7 days. Publish the OAuth app to **Production** (or regenerate the refresh token via `scripts/generate_youtube_token.py`).
- **Google Sheets `PermissionError` / `403`:** Share the Google Sheet with the Service Account's `client_email` as **Editor**.
- **Video stuck in `PROCESSING`:** If a runner crashes mid-upload, `runner.py` automatically recovers stale `PROCESSING` jobs after 45 minutes (`stale_processing_timeout_minutes` in `config.json`).
