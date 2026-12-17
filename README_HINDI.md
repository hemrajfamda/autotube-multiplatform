# AutoTube MultiPlatform Automation (हिंदी गाइड)

यह एक पूरा, अलग और सर्वरलेस (बिना VPS के) मल्टी-प्लेटफॉर्म वीडियो ऑटोमेशन सिस्टम है जो **Telegram, Google Sheets, Google Apps Script, YouTube Data API v3, Meta Graph API (Instagram Reels और Facebook Page), और GitHub Actions** पर चलता है।

> **सुरक्षा और अलगाव (Isolation):** यह सिस्टम पूरी तरह नया और अलग है। इसे एक नई **Private GitHub Repository** में सेटअप करने से आपके किसी भी पुराने AutoTube सिस्टम या पुराने YouTube चैनल पर कोई असर नहीं पड़ेगा।
>
> **टेस्टिंग स्टेटस:** सभी 14 ऑटोमेटेड यूनिट टेस्ट और 17 Python फाइलों का सिंटैक्स चेक पास हो चुका है (विवरण के लिए `TESTING.md` देखें)। लाइव अपलोड के लिए नीचे दिए गए API और Secrets सेटअप पूरे करने होंगे।

---

## 1. यह सिस्टम कैसे काम करता है?

1. आप अपने प्राइवेट Telegram ग्रुप या चैनल में **एक या एक साथ कई (Bulk) MP4 वीडियो** भेजते हैं (वीडियो या डॉक्यूमेंट के रूप में)।
2. बॉट हर वीडियो को उसी क्रम में **Google Sheets (`queue` शीट)** में सेव करता है और अगला खाली समय स्लॉट असाइन करता है।
3. **डिफ़ॉल्ट समय सारिणी (Asia/Kolkata):**
   - **09:00 AM** — वीडियो 1
   - **01:00 PM** — वीडियो 2
   - **03:00 PM** — वीडियो 3
   - **06:00 PM** — वीडियो 4
   *(शाम 6 बजे के बाद आने वाले वीडियो अगले दिन सुबह 9:00 AM के स्लॉट में लग जाते हैं। दो वीडियो को कभी एक ही स्लॉट नहीं मिलता।)*
4. **GitHub Actions** हर 15 मिनट में ऑटोमेटिक चलता है, ड्यू वीडियो को डाउनलोड करता है:
   - **20 MB तक:** Telegram Bot API से डाउनलोड।
   - **20 MB से बड़ा वीडियो:** ऑटोमेटिक **Telethon MTProto** से डाउनलोड (बिना वीडियो कंप्रेस या खराब किए)।
5. वीडियो को **YouTube, Instagram Reels, और Facebook Page** पर अपलोड किया जाता है।
6. अपलोड के बाद Telegram पर पूरी रिपोर्ट (URLs और प्रोग्रेस % के साथ) भेजी जाती है और टेम्पररी MP4 फाइल तुरंत डिलीट कर दी जाती है।

---

## 2. सेटअप गाइड (Step-by-Step)

### चरण 1: Telegram Bot और प्राइवेट ग्रुप सेटअप
1. Telegram में **@BotFather** को `/newbot` भेजें और नया बॉट बनाएं। मिला हुआ टोकन `TELEGRAM_BOT_TOKEN` में सेव करें।
2. एक नया **Private Telegram Group** (या Channel) बनाएं और अपने बॉट को **Admin** बनाएं।
3. BotFather में `/setprivacy` चलाकर अपने बॉट के लिए **Disable** चुनें।
4. ग्रुप का `chat_id` (जैसे `-1001234567890`) निकालकर `TELEGRAM_CHAT_ID` में रखें।

### चरण 2: बड़े वीडियो (>20 MB) के लिए Telethon Session बनाएं
1. [https://my.telegram.org](https://my.telegram.org) पर लॉगिन करें → **API development tools** → `TELEGRAM_API_ID` और `TELEGRAM_API_HASH` कॉपी करें।
2. ध्यान दें कि आपका पर्सनल Telegram अकाउंट भी उसी प्राइवेट ग्रुप/चैनल का मेंबर हो।
3. अपने कंप्यूटर या मोबाइल (Termux) में यह स्क्रिप्ट चलाएं:
   ```bash
   pip install telethon
   python scripts/generate_telethon_session.py
   ```
4. OTP डालकर लॉगिन करें। जो Session String प्रिंट होगी उसे GitHub Secrets में `TELETHON_SESSION` के नाम से सेव करें।

### चरण 3: Google Sheets और Service Account सेटअप
1. एक नई Google Sheet बनाएं और URL से `GOOGLE_SHEET_ID` कॉपी करें।
2. Google Cloud Console में **Google Sheets API** और **Google Drive API** ऑन करें।
3. एक **Service Account** बनाएं और उसकी **JSON Key** डाउनलोड करें।
4. JSON फाइल में दिए गए `client_email` को अपनी Google Sheet में **Editor** के रूप में Share करें।
5. पूरी JSON फाइल का टेक्स्ट GitHub Secrets में `GOOGLE_SERVICE_ACCOUNT_JSON` में सेव करें।

### चरण 4: YouTube OAuth 2.0 सेटअप
1. Google Cloud Console में **YouTube Data API v3** ऑन करें।
2. OAuth Consent Screen सेटअप करें और Desktop App के लिए `client_secret.json` डाउनलोड करें।
3. यह कमांड चलाएं:
   ```bash
   pip install google-auth-oauthlib
   python scripts/generate_youtube_token.py client_secret.json
   ```
4. प्रिंट हुए `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, और `YOUTUBE_REFRESH_TOKEN` को GitHub Secrets में डालें।

### चरण 5: Meta Graph API (Instagram Reels & Facebook Page)
> **जरूरी शर्तें:**
> - Instagram Reels के लिए **Instagram Business या Creator अकाउंट** होना चाहिए जो **Facebook Page** से जुड़ा हो।
> - Facebook पर केवल **Facebook Page** में वीडियो अपलोड हो सकता है (पर्सनल प्रोफाइल पर आधिकारिक API अनुमति नहीं देता)।
1. [Meta for Developers](https://developers.facebook.com/) पर Business App बनाएं।
2. Long-Lived Page Access Token बनाएं जिसमें `pages_manage_posts`, `publish_video`, `instagram_basic`, और `instagram_content_publish` परमिशन हों।
3. `META_ACCESS_TOKEN`, `META_IG_USER_ID`, `META_PAGE_ID`, और `META_GRAPH_VERSION` (`v21.0`) को GitHub Secrets में सेव करें।

### चरण 6: Instagram के लिए Public Media Hosting (Cloudinary / S3 / Cloudflare R2)
Instagram Graph API को वीडियो खींचने के लिए एक पब्लिक HTTPS लिंक चाहिए होता है।
सबसे आसान तरीका **Cloudinary (Free Tier)** है:
- `MEDIA_HOST_PROVIDER` = `cloudinary`
- `CLOUDINARY_CLOUD_NAME` = आपका Cloud Name
- `MEDIA_HOST_API_KEY` = Cloudinary API Key
- `MEDIA_HOST_SECRET` = Cloudinary API Secret
*(आप चाहें तो `s3` या `r2` भी इस्तेमाल कर सकते हैं। पब्लिश होते ही अस्थायी वीडियो अपने आप डिलीट हो जाएगा।)*

---

## 3. मोबाइल (Android) से GitHub पर अपलोड कैसे करें?

1. `AutoTube-MultiPlatform.zip` को अपने फोन में **ZArchiver** या File Manager से Extract करें।
2. Chrome में [https://github.com/new](https://github.com/new) खोलें और एक **Private Repository** बनाएं (जैसे `AutoTube-MultiPlatform`)।
3. **आसान और पूरा तरीका (Termux से):**
   ```bash
   pkg update && pkg install git python
   cd /sdcard/Download/AutoTube-MultiPlatform
   git init
   git branch -M main
   git add .
   git commit -m "Initial AutoTube MultiPlatform setup"
   git remote add origin https://github.com/<आपका_यूज़रनेम>/AutoTube-MultiPlatform.git
   git push -u origin main
   ```
4. GitHub Repository में **Settings → Secrets and variables → Actions** में जाकर सभी Secrets जोड़ें।
5. **Actions** टैब में जाकर **AutoTube MultiPlatform Upload Runner** को ऑन करें और **Run workflow** दबाकर पहला मैनुअल टेस्ट चलाएं।

---

## 4. Telegram बॉट कमांड्स

- `/start` — बॉट शुरू करें और जानकारी देखें
- `/status` — लाइव स्टेटस (कुल वीडियो, अपलोड हुए, पेंडिंग, फेल, प्रोग्रेस %, अगला स्लॉट)
- `/queue` — पेंडिंग वीडियो की लिस्ट और समय
- `/history` — सफल अपलोड और उनके असली लिंक (URLs)
- `/failed` — फेल हुए वीडियो और कारण
- `/retry` — फेल हुए वीडियो को सुरक्षित रूप से दोबारा क्यू में लगाएं (जो प्लेटफॉर्म पहले सफल हो चुके हैं, वे दोबारा अपलोड नहीं होंगे)
- `/pause` — बिना क्यू डिलीट किए शेड्यूल अपलोड रोकें
- `/resume` — रुका हुआ शेड्यूल फिर से चालू करें
- `/cancel <JOB_ID>` — किसी पेंडिंग वीडियो को कन्फर्मेशन (`CONFIRM`) के बाद कैंसिल करें
- `/help` — सभी कमांड्स की सूची

---

## 5. सामान्य समस्याएं और समाधान (Troubleshooting)

- **GitHub Actions ठीक उसी मिनट पर नहीं चला:** GitHub Actions का `cron` 3–15 मिनट देर से चल सकता है। इसलिए हमारा सिस्टम हर 15 मिनट में चेक करता है और समय पूरा होते ही (`scheduled_at <= now`) वीडियो पब्लिश कर देता है, साथ ही डुप्लीकेट लॉक लगा रहता है।
- **Instagram अपलोड फेल हो रहा है:** जांचें कि `MEDIA_HOST_PROVIDER` और Cloudinary/S3/R2 के Secrets सही डाले गए हैं और Instagram अकाउंट Business/Creator है।
- **YouTube `invalid_grant` एरर:** Google Cloud में OAuth App को Testing से **Production** पर पब्लिश करें या `generate_youtube_token.py` से नया Refresh Token बनाएं।
- **Google Sheet Permission Error:** Service Account के `client_email` को Google Sheet में Editor एक्सेस जरूर दें।
