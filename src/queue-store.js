
const OWNER = "hemrajfamda";
const REPO = "autotube-flow";
const BRANCH = "main";
const FILE_PATH = "data/video-queue.json";

function headers() {
  if (!process.env.GITHUB_TOKEN) {
    throw new Error("GITHUB_TOKEN is missing");
  }

  return {
    Accept: "application/vnd.github+json",
    Authorization: `Bearer ${process.env.GITHUB_TOKEN}`,
    "X-GitHub-Api-Version": "2022-11-28"
  };
}

async function readFile() {
  const url = `https://api.github.com/repos/${OWNER}/${REPO}/contents/${FILE_PATH}?ref=${BRANCH}`;
  const response = await fetch(url, { headers: headers() });

  if (!response.ok) {
    throw new Error(`Queue read failed: ${response.status}`);
  }

  const result = await response.json();
  const content = Buffer.from(
    result.content.replace(/\s/g, ""),
    "base64"
  ).toString("utf8");

  return { data: JSON.parse(content), sha: result.sha };
}

async function saveFile(data, sha) {
  const url = `https://api.github.com/repos/${OWNER}/${REPO}/contents/${FILE_PATH}`;

  const response = await fetch(url, {
    method: "PUT",
    headers: {
      ...headers(),
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      message: "Update AutoTube video queue",
      content: Buffer.from(
        JSON.stringify(data, null, 2)
      ).toString("base64"),
      sha,
      branch: BRANCH
    })
  });

  if (!response.ok) {
    throw new Error(`Queue save failed: ${response.status} ${await response.text()}`);
  }

  return response.json();
}

export async function getQueue() {
  const { data } = await readFile();
  return data;
}

export async function addVideo(video) {
  if (!video?.job_id || !["mp4", "html", "html_code"].includes(video.type)) {
    throw new Error("Invalid video information");
  }

  if (video.type === "html_code" && !video.html_code) {
    throw new Error("HTML code is missing");
  }

  if (video.type !== "html_code" && !video.file_id) {
    throw new Error("Telegram file_id is missing");
  }

  for (let attempt = 1; attempt <= 3; attempt++) {
    const { data, sha } = await readFile();
    data.videos = Array.isArray(data.videos) ? data.videos : [];

    const duplicate = data.videos.find(item =>
      item.file_id === video.file_id ||
      (video.file_unique_id &&
       item.file_unique_id === video.file_unique_id)
    );

    if (duplicate) {
      return {
        added: false,
        duplicate: true,
        job_id: duplicate.job_id
      };
    }

    data.videos.push({
      job_id: video.job_id,
      file_id: video.file_id || "",
      file_unique_id: video.file_unique_id || "",
      html_code: video.html_code || "",
      file_name: video.file_name || "video",
      type: video.type,
      chat_id: video.chat_id || "",
      status: "queued",
      received_at: new Date().toISOString(),
      youtube_url: "",
      error: ""
    });

    try {
      await saveFile(data, sha);
      return { added: true, duplicate: false, job_id: video.job_id };
    } catch (error) {
      if (attempt === 3) throw error;
    }
  }

  throw new Error("Could not save video");
}
