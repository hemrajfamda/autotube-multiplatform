import crypto from "node:crypto";

const OWNER = process.env.GITHUB_OWNER || "hemrajfamda";
const REPO = process.env.GITHUB_REPO || "autotube-multiplatform";
const WORKFLOW = process.env.GITHUB_WORKFLOW_FILE || "render.yml";
const BRANCH = process.env.GITHUB_BRANCH || "main";

function safeEqual(a, b) {
  if (!a || !b) return false;
  const x = Buffer.from(a);
  const y = Buffer.from(b);
  return x.length === y.length && crypto.timingSafeEqual(x, y);
}

function metadata(caption = "", name = "video.mp4") {
  const get = (key) => {
    const line = caption.split(/\r?\n/).find(s =>
      new RegExp("^\\s*" + key + "\\s*:", "i").test(s)
    );
    return line
      ? line.replace(new RegExp("^\\s*" + key + "\\s*:\\s*", "i"), "").trim()
      : "";
  };

  const hashtags = get("HASHTAGS") ||
    (caption.match(/#[\p{L}\p{N}_]+/gu) || []).join(" ");

  return {
    title: (get("TITLE") || name.replace(/\.[^.]+$/, "").replace(/[-_]+/g, " ")).slice(0, 100),
    description: get("DESCRIPTION").slice(0, 5000),
    hashtags: hashtags.slice(0, 1000),
    visibility: ["public", "unlisted", "private"].includes(get("VISIBILITY").toLowerCase())
      ? get("VISIBILITY").toLowerCase()
      : "public"
  };
}

export default async function handler(req, res) {
  if (req.method !== "POST") {
    return res.status(405).send("Method not allowed");
  }

  if (!safeEqual(
    req.headers["x-telegram-bot-api-secret-token"],
    process.env.TELEGRAM_WEBHOOK_SECRET
  )) {
    return res.status(401).send("Unauthorized");
  }

  if (!process.env.AUTOTUBE_DISPATCH_TOKEN) {
    return res.status(500).json({ ok: false, error: "GitHub dispatch token missing" });
  }

  try {
    const msg = req.body?.message || req.body?.edited_message;
    const media = msg?.video || msg?.document;

    if (!msg || !media) {
      return res.status(200).json({ ok: true, ignored: "Send a ready MP4 video" });
    }

    const filename = media.file_name || "video.mp4";

    if (msg.document && !/\.mp4$/i.test(filename)) {
      return res.status(200).json({ ok: true, ignored: "Only MP4 accepted" });
    }

    const meta = metadata(msg.caption || "", filename);

    const payload = {
      job_id: crypto.randomUUID(),
      file_id: media.file_id,
      file_name: filename,
      telegram_chat_id: String(msg.chat?.id || ""),
      telegram_message_id: String(msg.message_id || ""),
      title: meta.title,
      description: meta.description,
      hashtags: meta.hashtags,
      visibility: meta.visibility
    };

    const url = `https://api.github.com/repos/${OWNER}/${REPO}/dispatches`;

    const r = await fetch(url, {
      method: "POST",
      headers: {
        Accept: "application/vnd.github+json",
        Authorization: `Bearer ${process.env.AUTOTUBE_DISPATCH_TOKEN}`,
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json"
      },
      body: JSON.stringify({
        event_type: "telegram_video_upload",
        client_payload: payload
      })
    });

    if (!r.ok) {
      console.error("GitHub dispatch failed:", await r.text());
      return res.status(502).json({ ok: false, error: "GitHub workflow dispatch failed" });
    }

    return res.status(200).json({
      ok: true,
      queued: true,
      job_id: payload.job_id,
      title: meta.title
    });

  } catch (e) {
    console.error("Telegram webhook:", e);
    return res.status(500).json({ ok: false, error: "Internal error" });
  }
}
