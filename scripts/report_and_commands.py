import csv
import json
import os
import subprocess
from datetime import datetime, timezone, timedelta

import requests
from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFont

IST = timezone(timedelta(hours=5, minutes=30))
QUEUE_FILE = "queue.json"


def load_queue():
    if not os.path.exists(QUEUE_FILE):
        return {"videos": []}
    with open(QUEUE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def tg_api(method: str, data=None, files=None):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    return requests.post(
        f"https://api.telegram.org/bot{token}/{method}",
        data=data,
        files=files,
        timeout=60,
    )


def send_text(chat_id: str, text: str):
    tg_api("sendMessage", data={"chat_id": chat_id, "text": text, "disable_web_page_preview": True})


def send_document(chat_id: str, file_path: str, caption: str):
    with open(file_path, "rb") as f:
        tg_api("sendDocument", data={"chat_id": chat_id, "caption": caption}, files={"document": f})


def send_photo(chat_id: str, file_path: str, caption: str):
    with open(file_path, "rb") as f:
        tg_api("sendPhoto", data={"chat_id": chat_id, "caption": caption}, files={"photo": f})


def handle_status(chat_id: str, videos: list):
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    uploaded = [v for v in videos if v.get("status") == "uploaded"]
    today_uploaded = [v for v in uploaded if str(v.get("updated_at", "")).startswith(today_str)]
    uploading = [v for v in videos if v.get("status") == "uploading"]
    pending = [v for v in videos if v.get("status") == "pending"]
    failed = [v for v in videos if v.get("status") == "failed"]

    lines = [
        "📊 YouTube Upload Status",
        "",
        f"✅ Total Uploaded: {len(uploaded)}",
        f"📅 Today Uploaded: {len(today_uploaded)}",
        f"⏳ Uploading: {len(uploading)}",
        f"🕒 Pending: {len(pending)}",
        f"❌ Failed: {len(failed)}",
    ]

    if uploading:
        lines.append("\n⏳ Currently Uploading:")
        for v in uploading:
            lines.append(f"• {v.get('title')}")

    if pending:
        lines.append("\n🕒 Pending Queue:")
        for i, v in enumerate(pending[:5], 1):
            lines.append(f"{i}. {v.get('title')}")

    if uploaded:
        lines.append("\n🔗 Last 3 Uploaded:")
        for v in uploaded[-3:][::-1]:
            lines.append(f"• {v.get('title')} — {v.get('youtube_url')}")

    if failed:
        lines.append("\n❌ Failed (Use /retry):")
        for v in failed[-3:]:
            lines.append(f"• {v.get('title')} ({v.get('error', '')[:60]})")

    send_text(chat_id, "\n".join(lines))


def handle_uploaded(chat_id: str, videos: list):
    uploaded = [v for v in videos if v.get("status") == "uploaded"]
    if not uploaded:
        send_text(chat_id, "अभी तक कोई भी वीडियो अपलोड नहीं हुआ है।")
        return
    lines = [f"✅ Total Uploaded Videos ({len(uploaded)}):\n"]
    for i, v in enumerate(uploaded[-20:][::-1], 1):
        lines.append(f"{i}. {v.get('title')}\n   🔗 {v.get('youtube_url')} ({v.get('updated_at')})")
    send_text(chat_id, "\n".join(lines))


def handle_sheet(chat_id: str, videos: list):
    out = "youtube_report.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["ID", "Title", "Status", "YouTube URL", "Visibility", "Created At", "Updated At", "Error"])
        for v in videos:
            writer.writerow([
                v.get("id", ""),
                v.get("title", ""),
                v.get("status", ""),
                v.get("youtube_url", ""),
                v.get("visibility", ""),
                v.get("created_at", ""),
                v.get("updated_at", ""),
                v.get("error", ""),
            ])
    send_document(chat_id, out, "📄 YouTube Upload Report (CSV / Sheet)")


def handle_pdf(chat_id: str, videos: list):
    out = "youtube_report.pdf"
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, "YouTube Automation Report", ln=True, align="C")

    uploaded = sum(1 for v in videos if v.get("status") == "uploaded")
    pending = sum(1 for v in videos if v.get("status") in ("pending", "uploading"))
    failed = sum(1 for v in videos if v.get("status") == "failed")

    pdf.set_font("Helvetica", "", 11)
    pdf.cell(0, 8, f"Total: {len(videos)} | Uploaded: {uploaded} | Pending: {pending} | Failed: {failed}", ln=True, align="C")
    pdf.ln(5)

    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(15, 8, "ID", border=1)
    pdf.cell(80, 8, "Title", border=1)
    pdf.cell(25, 8, "Status", border=1)
    pdf.cell(70, 8, "YouTube Link", border=1, ln=True)

    pdf.set_font("Helvetica", "", 9)
    for v in videos[-40:]:
        title = str(v.get("title", "")).encode("latin-1", "replace").decode("latin-1")[:38]
        status = str(v.get("status", ""))
        url = str(v.get("youtube_url", ""))[:35]
        pdf.cell(15, 7, str(v.get("id", "")), border=1)
        pdf.cell(80, 7, title, border=1)
        pdf.cell(25, 7, status, border=1)
        pdf.cell(70, 7, url, border=1, ln=True)

    pdf.output(out)
    send_document(chat_id, out, "📑 YouTube Upload Report (PDF)")


def handle_image(chat_id: str, videos: list):
    out = "youtube_status.png"
    uploaded = sum(1 for v in videos if v.get("status") == "uploaded")
    pending = sum(1 for v in videos if v.get("status") in ("pending", "uploading"))
    failed = sum(1 for v in videos if v.get("status") == "failed")

    img = Image.new("RGB", (900, 520), color=(18, 24, 38))
    draw = ImageDraw.Draw(img)
    font_lg = ImageFont.load_default()

    draw.text((40, 30), "YOUTUBE AUTOMATION DASHBOARD", fill=(255, 255, 255), font=font_lg)
    draw.text((40, 60), f"Generated: {datetime.now(IST).strftime('%Y-%m-%d %H:%M IST')}", fill=(160, 175, 200), font=font_lg)

    boxes = [
        ("TOTAL", str(len(videos)), (59, 130, 246)),
        ("UPLOADED", str(uploaded), (34, 197, 94)),
        ("PENDING", str(pending), (234, 179, 8)),
        ("FAILED", str(failed), (239, 68, 68)),
    ]
    x = 40
    for label, val, color in boxes:
        draw.rectangle([x, 110, x + 190, 210], fill=(30, 41, 59), outline=color, width=3)
        draw.text((x + 20, 130), label, fill=color, font=font_lg)
        draw.text((x + 20, 165), val, fill=(255, 255, 255), font=font_lg)
        x += 210

    draw.text((40, 245), "RECENT VIDEOS:", fill=(148, 163, 184), font=font_lg)
    y = 275
    for v in videos[-6:][::-1]:
        line = f"[{v.get('status', '').upper()}] {str(v.get('title', ''))[:45]}  {v.get('youtube_url', '')}"
        draw.text((40, y), line, fill=(226, 232, 240), font=font_lg)
        y += 35

    img.save(out)
    send_photo(chat_id, out, "🖼️ YouTube Status Dashboard")


def handle_retry(chat_id: str, queue_data: dict):
    failed = [v for v in queue_data["videos"] if v.get("status") == "failed"]
    if not failed:
        send_text(chat_id, "✅ कोई भी फेल वीडियो नहीं है।")
        return

    send_text(chat_id, f"🔄 {len(failed)} फेल वीडियो को दोबारा अपलोड किया जा रहा है...")
    for v in failed:
        env = os.environ.copy()
        env["TELEGRAM_FILE_ID"] = v.get("file_id", "")
        env["TELEGRAM_FILE_UNIQUE_ID"] = v.get("file_unique_id", "")
        env["TELEGRAM_CAPTION"] = v.get("caption", "")
        env["TELEGRAM_CHAT_ID"] = v.get("chat_id", chat_id)
        env["TELEGRAM_MESSAGE_ID"] = str(v.get("message_id", ""))
        subprocess.run(["python", "scripts/parse_and_upload.py"], env=env, check=False)


def main():
    cmd = os.environ.get("TELEGRAM_COMMAND", "/status").strip().lower().split()[0]
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    queue_data = load_queue()
    videos = queue_data.get("videos", [])

    if cmd == "/status":
        handle_status(chat_id, videos)
    elif cmd == "/uploaded":
        handle_uploaded(chat_id, videos)
    elif cmd in ("/sheet", "/export_csv"):
        handle_sheet(chat_id, videos)
    elif cmd in ("/pdf", "/export_pdf"):
        handle_pdf(chat_id, videos)
    elif cmd in ("/image", "/report_img"):
        handle_image(chat_id, videos)
    elif cmd == "/retry":
        handle_retry(chat_id, queue_data)
    else:
        send_text(chat_id, "उपलब्ध कमांड्स: /status, /uploaded, /sheet, /pdf, /image, /retry")


if __name__ == "__main__":
    main()
