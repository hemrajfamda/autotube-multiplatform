# Zero-API-Key Autonomous Auto-Discovery & Video Clipping System (Telegram Delivery Only)

A 100% free, local, **zero-AI-API-key** autonomous pipeline that discovers long-form Hindi/Hinglish/English motivation (or any niche) videos on YouTube via `yt-dlp`, transcribes locally with `faster-whisper`, detects high-retention viral moments offline, reframes to **9:16 vertical (1080×1920)** with speaker face-tracking, burns in animated word-by-word captions, normalizes audio to **-14 LUFS**, keeps every file **under 48 MB**, and delivers directly to your **Telegram Group**.

> **Scope Boundary:** This project stops strictly at Telegram Group delivery. It does **not** include any YouTube upload system, YouTube Data API keys, Google Sheets, Gemini/OpenAI/Claude API keys, or cloud LLM calls.

> **Responsible Use Reminder:** Only clip and repurpose videos you own or have explicit permission to clip, and always keep the original creator credit and source link intact.

---

## Project Structure

```text
auto_clipper/
├── config.py               # .env loader, search queries, clip limits, caption styling, state helpers
├── requirements.txt        # Pinned free/open-source Python dependencies
├── .env.example            # Only Telegram Bot Token, Chat ID & local preferences
├── state/
│   └── processed.json      # Deduplication history (never re-clip same video ID)
├── core/
│   ├── discover.py         # yt-dlp auto-search for Motivation/niche long videos
│   ├── download.py         # yt-dlp 1080p MP4 + subtitle downloader + WAV extractor
│   ├── transcribe.py       # Subtitle parser (json3/vtt) + local faster-whisper word timestamps
│   ├── viral_scorer.py     # Zero-API-key local viral moment detector (+ optional Ollama)
│   ├── reframe.py          # OpenCV + MediaPipe 9:16 smart speaker face-tracking
│   ├── captions.py         # Word-by-word highlighted .ass subtitle generator
│   ├── render.py           # FFmpeg cut, dead-air trim, crop, captions, -14 LUFS, <48 MB cap
│   └── telegram_bot.py     # Direct Telegram Group sendVideo + progress/error alerts
├── outputs/                # Temporary rendered clips (auto-cleaned after send)
├── downloads/              # Temporary source downloads (auto-cleaned when KEEP_DOWNLOADS=false)
├── cache/                  # Cached word-level transcript JSONs
├── logs/                   # Rotating runtime logs (clipper.log)
├── main.py                 # Full automated CLI & scheduled pipeline runner
├── bot_runner.py           # 24/7 Telegram listener for /clip, /discover, /status commands
└── README.md               # Step-by-step setup & run guide
```

---

## Step 1: Install System Prerequisites

### 1.1 Install Python 3.10–3.12
Check your Python version:
```bash
python3 --version
```

### 1.2 Install FFmpeg (with `libass` and `libx264`)
- **Ubuntu / Debian:**
  ```bash
  sudo apt update && sudo apt install -y ffmpeg fonts-noto-core
  ```
- **macOS (Homebrew):**
  ```bash
  brew install ffmpeg
  ```
- **Windows (Winget or Chocolatey):**
  ```powershell
  winget install Gyan.FFmpeg
  ```
  Verify both binaries are on `PATH`:
  ```bash
  ffmpeg -version
  ffprobe -version
  ```

### 1.3 Recommended Fonts (Hindi / Hinglish / English)
- Install **Montserrat ExtraBold** for punchy English/Hinglish titles and captions.
- For Hindi Devanagari captions, install **Noto Sans Devanagari** (already included in `fonts-noto-core` on Ubuntu). `libass` automatically falls back to a Devanagari font for Hindi glyphs.

---

## Step 2: Set Up Python Environment

```bash
cd auto_clipper
python3 -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r requirements.txt
```

> **Tip:** YouTube updates player signatures frequently. If downloads ever fail, upgrade `yt-dlp`:
> ```bash
> pip install -U yt-dlp
> ```

---

## Step 3: Create a Free Telegram Bot & Find Your Group `CHAT_ID`

### 3.1 Create the Bot via `@BotFather`
1. Open Telegram and search for **`@BotFather`**.
2. Send `/newbot`.
3. Choose a display name (e.g., `Auto Clipper`) and a username ending in `bot` (e.g., `my_autoclipper_bot`).
4. Copy the HTTP API token shown (this is your `TELEGRAM_BOT_TOKEN`).

### 3.2 Add the Bot to Your Telegram Group
1. Create a Telegram Group (or open an existing one).
2. Add your new bot to the group and promote it to **Admin** (or ensure it can send videos and messages).
3. Disable Group Privacy if you want it to see commands reliably, or invoke commands with `/clip@your_bot_username` (standard `/` commands work even with privacy enabled).

### 3.3 Find the Group `TELEGRAM_CHAT_ID`
1. Send any message inside the group, e.g., `hello`.
2. Open this URL in your browser (replace `<YOUR_TOKEN>`):
   ```text
   https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates
   ```
3. Look for `"chat":{"id":-1001234567890,...}` — copy that negative number (including the `-`).
4. That value is your `TELEGRAM_CHAT_ID`.

### 3.4 Existing Telegram Group IDs & Secrets in `autotube-multiplatform`
This folder sits isolated inside `autotube-multiplatform` without touching the existing YouTube/Meta upload pipeline. Here is what the repository already uses:

| Channel Key | Channel Name | Existing Telegram Group `chat_id` |
| --- | --- | --- |
| `channel1` | **MOON MAN** | `-1005846537911` |
| `channel2` | **YQORIN** | `-1006098400497` |
| `channel3` | **Grow With Book** | `-1005904198710` |

**Where to store secrets (GitHub Actions → Settings → Secrets and variables → Actions):**
- **`TELEGRAM_BOT_TOKEN`** — *Already exists* in the repo (reused automatically by `auto_clipper` unless you set `CLIPPER_TELEGRAM_BOT_TOKEN` for a separate bot).
- **`CLIPPER_TELEGRAM_CHAT_ID`** *(new secret to add)* — Set this to your target Telegram Group ID (either a brand-new clips group or one of the 3 IDs above). Keeping the `CLIPPER_` prefix ensures it never conflicts with `channel1`/`channel2`/`channel3`.
- You can run it anytime from **Actions → Auto Clipper (Telegram Delivery Only)** (`.github/workflows/auto_clipper.yml`) or locally using `.env`.

### 3.5 Tested Zero-API-Key Video Providers (No Login / No Bot-Check)
Live-tested from GitHub Actions (`ubuntu-24.04` datacenter IP):

| Provider | Search API | Download on Cloud IP | Status |
| --- | --- | --- | --- |
| **Dailymotion** | `api.dailymotion.com` | `yt-dlp` | **Working** (Hindi & English talks/podcasts) |
| **Odysee** | `lighthouse.odysee.tv` | `yt-dlp` | **Working** (podcasts & motivation) |
| **PeerTube** | `sepiasearch.org` | `yt-dlp` | **Working** (multi-format open video) |
| **Internet Archive** | `archive.org/advancedsearch.php` | Direct HTTPS MP4 | **Working** (public domain/CC talks) |
| **YouTube** | `yt-dlp` search | Blocked on cloud IP (`Sign in to confirm you're not a bot`) | **Local PC / Residential IP only** |
| **Rumble** | HTML search | Blocked (`403 Cloudflare`) | Skipped |
| **TED / Wikimedia** | RSS / MediaWiki API | Sub API `410` / sparse results | Skipped |

---

## Step 4: Configure `.env`

Copy `.env.example` to `.env` and fill in only your Telegram credentials and preferences:

```bash
cp .env.example .env
```

Key settings in `.env`:
| Variable | Default | Description |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | — | Bot token from `@BotFather` |
| `TELEGRAM_CHAT_ID` | — | Target Telegram Group ID (negative integer) |
| `NICHE_QUERIES` | `hindi motivation podcast,motivational speech hindi,self improvement podcast hindi` | Comma-separated `yt-dlp` search queries |
| `DAILY_VIDEO_COUNT` | `2` | Top unique-channel videos processed per run |
| `CLIPS_PER_VIDEO` | `5` | Viral clips produced per video |
| `CLIP_MIN_SECONDS` | `25` | Minimum clip duration |
| `CLIP_MAX_SECONDS` | `55` | Maximum clip duration |
| `WHISPER_MODEL` | `small` | Local `faster-whisper` model (`tiny`, `base`, `small`, `medium`, `large-v3`) |
| `USE_OLLAMA` | `false` | Optional local Ollama re-ranking (free, offline) |
| `OLLAMA_MODEL` | `llama3.2` | Local Ollama model name if `USE_OLLAMA=true` |
| `CAPTION_FONT` | `Montserrat ExtraBold` | ASS subtitle font family |
| `CAPTION_HIGHLIGHT_COLOR` | `&H0000D4FF&` | Active word highlight color (ASS `&HAABBGGRR&`) |
| `CLEANUP_AFTER_SEND` | `true` | Delete rendered `.mp4`/`.ass` after Telegram upload |
| `ALLOWED_USER_IDS` | *(empty)* | Optional comma-separated user IDs allowed to run bot commands |

---

## Step 5: Test & Run

### 5.1 Dry Run (No Rendering, No Telegram Send)
Preview discovered videos, transcript parsing, and viral clip scoring plan:
```bash
python main.py --dry-run
```
Dry run for a specific video URL:
```bash
python main.py --dry-run --url "https://www.youtube.com/watch?v=VIDEO_ID" --clips 3
```

### 5.2 Full Automated Run (Discover → Clip → Send to Telegram Group)
```bash
python main.py
```
Clip a single video URL from the command line:
```bash
python main.py --url "https://www.youtube.com/watch?v=VIDEO_ID" --clips 3 --seconds 45
```

### 5.3 24/7 Interactive Telegram Bot Mode
```bash
python bot_runner.py
```
Supported Telegram Group commands:
- `/discover` — Immediately run auto-discovery and deliver finished clips to the group
- `/clip <video_url> [count] [seconds]` — Clip any YouTube, Twitch, X, or `yt-dlp`-supported link on demand
- `/status` — Show total videos processed, total clips sent, active job state, and last run timestamp
- `/help` — Show command usage

---

## Step 6: Optional Local Ollama Enhancement (Still $0, Zero API Keys)

If you want slightly punchier titles and LLM re-ranking of the top 15 local candidates completely offline:
1. Install Ollama from [ollama.com](https://ollama.com).
2. Pull a lightweight local model:
   ```bash
   ollama pull llama3.2
   ```
3. Set `USE_OLLAMA=true` in `.env`.

If Ollama is stopped or unreachable, `viral_scorer.py` silently falls back to the built-in offline scoring engine.

---

## Step 7: Automated Scheduling

### Linux (`cron`)
Run daily at 9:00 AM local time:
```bash
crontab -e
```
Add:
```cron
0 9 * * * cd /absolute/path/to/auto_clipper && /absolute/path/to/auto_clipper/.venv/bin/python main.py >> logs/cron.log 2>&1
```

### Windows Task Scheduler
1. Open **Task Scheduler** → **Create Basic Task**.
2. Trigger: **Daily** at your preferred time (e.g., `09:00 AM`).
3. Action: **Start a program**
   - Program/script: `C:\path\to\auto_clipper\.venv\Scripts\python.exe`
   - Add arguments: `main.py`
   - Start in: `C:\path\to\auto_clipper`

---

## Logs & State
- **Logs:** `logs/clipper.log` (automatically rotated at 5 MB, 3 backups).
- **Deduplication history:** `state/processed.json` (prevents re-clipping the same video ID).
- **Transcript cache:** `cache/<video_id>.transcript.json` (prevents re-transcribing on re-runs).

## Troubleshooting
- **`FFmpeg is not installed`**: Ensure `ffmpeg` and `ffprobe` are installed and available on your `PATH`.
- **File size near Telegram limit**: `render.py` automatically detects outputs over `48 MB` and re-encodes once with a higher CRF + bitrate cap before sending.
- **No face detected**: `reframe.py` automatically falls back to smooth center 9:16 cropping without crashing.
- **Slow transcription on CPU**: Switch `WHISPER_MODEL=base` or `tiny` in `.env` for faster runs.
