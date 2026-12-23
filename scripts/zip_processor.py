import asyncio
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import requests
except ImportError:
    requests = None

IST = timezone(timedelta(hours=5, minutes=30))

VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v",
    ".3gp", ".flv", ".wmv", ".ts", ".mpeg", ".mpg"
}
METADATA_TEXT_EXTENSIONS = {".txt", ".md"}
METADATA_JSON_EXTENSIONS = {".json"}
METADATA_CSV_EXTENSIONS = {".csv"}
METADATA_EXTENSIONS = METADATA_TEXT_EXTENSIONS | METADATA_JSON_EXTENSIONS | METADATA_CSV_EXTENSIONS

DEFAULT_SCHEDULE_SLOTS = ("09:00", "15:00", "18:00")
BOT_API_UPLOAD_LIMIT_BYTES = 49 * 1024 * 1024  # Safe margin under Telegram Bot API 50 MB limit
MAX_ZIP_EXTRACT_BYTES = int(os.environ.get("MAX_ZIP_EXTRACT_BYTES", str(4 * 1024 * 1024 * 1024)))
MAX_ZIP_FILES = int(os.environ.get("MAX_ZIP_FILES", "200"))
SCHEDULE_GRACE_MINUTES = int(os.environ.get("SCHEDULE_GRACE_MINUTES", "15"))

ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "into", "will",
    "have", "what", "when", "where", "which", "about", "after", "before", "over",
    "under", "only", "just", "more", "than", "also", "very", "how", "why", "are",
    "was", "were", "can", "could", "should", "would", "not", "but", "all", "one",
    "shorts", "short", "youtube", "youtubeshorts", "video", "viral", "factsinhindi"
}


# =========================================================
# TEXT & PATH HELPERS
# =========================================================

def strip_invisible_chars(text):
    if text is None:
        return ""
    return ZERO_WIDTH_RE.sub("", str(text))


def clean_str(value):
    if value is None:
        return ""
    value = strip_invisible_chars(value).strip()
    if value.lower() in ("null", "none", "undefined"):
        return ""
    return value


def natural_sort_key(value):
    text = str(value).lower()
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


def normalize_stem(name):
    stem = Path(str(name)).stem
    stem = strip_invisible_chars(stem).lower().strip()
    stem = re.sub(r"[\s_\-]+", "_", stem)
    stem = re.sub(r"[^\w\u0900-\u097f]+", "_", stem)
    return stem.strip("_")


def is_junk_zip_entry(member_name):
    normalized = member_name.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p]
    if not parts:
        return True
    if "__MACOSX" in parts:
        return True
    base = parts[-1]
    if base.startswith("._") or base in (".DS_Store", "Thumbs.db", "desktop.ini"):
        return True
    if base.startswith("."):
        return True
    return False


def is_zip_payload(payload, event_type=""):
    if event_type == "telegram_zip_upload":
        return True
    if not isinstance(payload, dict):
        return False
    file_name = clean_str(payload.get("file_name")).lower()
    mime_type = clean_str(payload.get("mime_type")).lower()
    if file_name.endswith(".zip"):
        return True
    if mime_type in ("application/zip", "application/x-zip-compressed", "multipart/x-zip"):
        return True
    if payload.get("is_zip") is True:
        return True
    return False


def sha256_file(file_path):
    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def split_telegram_message(text, max_len=3900):
    text = str(text or "").strip()
    if not text:
        return []
    if len(text) <= max_len:
        return [text]

    chunks = []
    current = []
    current_len = 0
    for line in text.splitlines():
        line_len = len(line) + 1
        if current and current_len + line_len > max_len:
            chunks.append("\n".join(current))
            current = [line]
            current_len = line_len
        elif line_len > max_len:
            if current:
                chunks.append("\n".join(current))
                current = []
                current_len = 0
            for start in range(0, len(line), max_len):
                chunks.append(line[start:start + max_len])
        else:
            current.append(line)
            current_len += line_len
    if current:
        chunks.append("\n".join(current))
    return chunks


# =========================================================
# SAFE ZIP EXTRACTION & DISCOVERY
# =========================================================

def safe_extract_zip(zip_path, extract_dir, max_bytes=MAX_ZIP_EXTRACT_BYTES, max_files=MAX_ZIP_FILES):
    zip_path = Path(zip_path)
    extract_dir = Path(extract_dir).resolve()
    extract_dir.mkdir(parents=True, exist_ok=True)

    if not zip_path.exists() or not zipfile.is_zipfile(zip_path):
        raise ValueError("Invalid ZIP file: file corrupt ya supported .zip archive nahi hai.")

    extracted = []
    total_size = 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if len(infos) > max_files * 3:
            raise ValueError(f"ZIP mein bahut zyada entries hain ({len(infos)}).")

        for info in infos:
            if info.is_dir():
                continue

            raw_name = info.filename.replace("\\", "/")
            if is_junk_zip_entry(raw_name):
                continue

            if len(extracted) >= max_files:
                raise ValueError(f"ZIP mein maximum {max_files} files allow hain.")

            # Prevent symlink / absolute / traversal (Zip Slip)
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                print(f"Skipping symlink inside ZIP: {raw_name}")
                continue

            if raw_name.startswith("/") or re.match(r"^[A-Za-z]:", raw_name):
                raise ValueError(f"Unsafe absolute path in ZIP: {raw_name}")

            target_path = (extract_dir / raw_name).resolve()
            try:
                target_path.relative_to(extract_dir)
            except ValueError:
                raise ValueError(f"Unsafe path traversal detected in ZIP: {raw_name}")

            total_size += info.file_size
            if total_size > max_bytes:
                raise ValueError("ZIP extracted size limit exceed ho gaya (Zip bomb protection).")

            target_path.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(target_path, "wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)

            rel_path = target_path.relative_to(extract_dir).as_posix()
            extracted.append({
                "path": target_path,
                "rel_path": rel_path,
                "name": target_path.name,
                "ext": target_path.suffix.lower(),
                "stem_norm": normalize_stem(target_path.name),
                "dir_rel": str(Path(rel_path).parent).replace("\\", "/"),
            })

    extracted.sort(key=lambda item: natural_sort_key(item["rel_path"]))
    return extracted


def discover_zip_contents(extracted_files):
    videos = [f for f in extracted_files if f["ext"] in VIDEO_EXTENSIONS]
    metadata_files = [f for f in extracted_files if f["ext"] in METADATA_EXTENSIONS]
    others = [f for f in extracted_files if f["ext"] not in VIDEO_EXTENSIONS and f["ext"] not in METADATA_EXTENSIONS]

    videos.sort(key=lambda item: natural_sort_key(item["rel_path"]))
    metadata_files.sort(key=lambda item: natural_sort_key(item["rel_path"]))
    return videos, metadata_files, others


# =========================================================
# METADATA PARSING & YOUTUBE QUERY GENERATION
# =========================================================

def parse_caption_text(caption, default_visibility=""):
    caption = strip_invisible_chars(caption or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    hashtags = list(dict.fromkeys(re.findall(r"#([^\s#]+)", caption)))

    visibility_match = re.search(
        r"(?im)^\s*visibility\s*[:\-]\s*(public|unlisted|private)\b",
        caption
    )
    visibility = (
        visibility_match.group(1).lower()
        if visibility_match
        else (clean_str(default_visibility) or os.environ.get("YOUTUBE_VISIBILITY", "public")).lower()
    )
    if visibility not in ("public", "unlisted", "private"):
        visibility = "public"

    caption_clean = re.sub(
        r"(?im)^\s*visibility\s*[:\-]\s*(public|unlisted|private)\s*$",
        "",
        caption
    ).strip()

    # Handle both "Title: Foo" and "Title:\nFoo" (including leading invisible chars already stripped)
    title_match = re.search(r"(?im)^\s*title\s*[:\-]\s*(.*)$", caption_clean)
    desc_match = re.search(r"(?im)^\s*description\s*[:\-]\s*(.*)$", caption_clean)
    hashtags_label_match = re.search(r"(?im)^\s*(?:hashtags|tags)\s*[:\-]\s*(.*)$", caption_clean)

    if title_match:
        title = title_match.group(1).strip()
        if not title:
            after_title = caption_clean[title_match.end():].lstrip("\n")
            next_lines = after_title.splitlines()
            if next_lines and not re.match(r"(?i)^\s*(description|hashtags|tags|visibility)\s*[:\-]", next_lines[0]):
                title = next_lines[0].strip()

        if desc_match:
            desc_first = desc_match.group(1).strip()
            remaining = caption_clean[desc_match.end():].strip()
            desc = (desc_first + "\n" + remaining).strip() if desc_first else remaining
        else:
            start_pos = title_match.end()
            desc = caption_clean[start_pos:].strip()
            if title and desc.startswith(title):
                desc = desc[len(title):].strip()
    else:
        lines = [line.strip() for line in caption_clean.splitlines() if line.strip()]
        title = lines[0] if lines else ""
        desc = "\n".join(lines[1:]) if len(lines) > 1 else ""

    # Clean up redundant leading "Description:" inside desc if present
    desc = re.sub(r"(?im)^\s*description\s*[:\-]\s*", "", desc).strip()

    # Also support comma-separated tags on a "Tags:" line
    extra_tags = []
    if hashtags_label_match:
        raw_tag_line = hashtags_label_match.group(1).strip()
        if raw_tag_line and "#" not in raw_tag_line:
            extra_tags = [t.strip().lstrip("#") for t in raw_tag_line.split(",") if t.strip()]

    all_tags = list(dict.fromkeys(hashtags + extra_tags))

    title = title.replace("<", "").replace(">", "").strip()
    if not title:
        title = "Untitled Video"
    if not desc:
        desc = title

    missing_tags = [
        "#" + tag for tag in hashtags
        if ("#" + tag).lower() not in desc.lower()
    ]
    if missing_tags:
        desc += "\n\n" + " ".join(missing_tags)

    tags = []
    total_length = 0
    for tag in all_tags[:15]:
        if total_length + len(tag) + 1 <= 450:
            tags.append(tag)
            total_length += len(tag) + 1

    return title[:100], desc[:5000], tags, visibility


def build_youtube_queries(title, description="", tags=None, explicit_queries=None):
    queries = []
    if isinstance(explicit_queries, list):
        for q in explicit_queries:
            q_clean = clean_str(q)
            if q_clean:
                queries.append(q_clean)
    elif isinstance(explicit_queries, str) and clean_str(explicit_queries):
        for q in re.split(r"[,;\n|]+", explicit_queries):
            q_clean = clean_str(q)
            if q_clean:
                queries.append(q_clean)

    # Clean title without hashtags / emojis noise for primary query
    title_no_tags = re.sub(r"#[^\s#]+", "", clean_str(title))
    title_parts = [p.strip() for p in re.split(r"[|•–—:]+", title_no_tags) if p.strip()]
    for part in title_parts[:2]:
        cleaned = re.sub(r"\s+", " ", part).strip(" -!?.,")
        if len(cleaned) >= 4:
            queries.append(cleaned)

    # Top informative tags (skip generic "shorts" / "youtubeshorts")
    tag_list = tags or []
    topic_tags = [
        clean_str(t).lstrip("#")
        for t in tag_list
        if clean_str(t).lstrip("#").lower() not in ("shorts", "short", "youtubeshorts", "viral", "trending")
    ]
    if topic_tags:
        # Split CamelCase tags into readable search terms
        readable = []
        for t in topic_tags[:5]:
            spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", t)
            readable.append(spaced.strip())
        if readable:
            queries.append(" ".join(readable[:3]))
        for t in readable[:3]:
            if len(t) >= 3:
                queries.append(t)

    # Extract a couple of strong English words if query list is still short
    if len(queries) < 2 and description:
        words = re.findall(r"[A-Za-z][A-Za-z0-9]{3,}", clean_str(description))
        keywords = []
        for w in words:
            wl = w.lower()
            if wl not in STOPWORDS and wl not in keywords:
                keywords.append(wl)
            if len(keywords) >= 4:
                break
        if keywords:
            queries.append(" ".join(keywords))

    deduped = []
    seen = set()
    for q in queries:
        key = q.lower()
        if key not in seen:
            seen.add(key)
            deduped.append(q[:80])
    return deduped[:6]


def normalize_metadata_object(raw_meta, default_visibility=""):
    """Convert raw string caption or dict metadata into normalized fields + caption."""
    if isinstance(raw_meta, str):
        caption = strip_invisible_chars(raw_meta).strip()
        if not caption:
            return None
        title, desc, tags, vis = parse_caption_text(caption, default_visibility)
        return {
            "caption": caption,
            "title": title,
            "description": desc,
            "tags": tags,
            "visibility": vis,
            "youtube_queries": build_youtube_queries(title, desc, tags),
            "preferred_scheduled_at": "",
        }

    if not isinstance(raw_meta, dict):
        return None

    # Normalize dict keys to lowercase
    norm = {str(k).strip().lower(): v for k, v in raw_meta.items()}
    caption = clean_str(norm.get("caption"))
    title_val = clean_str(norm.get("title"))
    desc_val = clean_str(norm.get("description") or norm.get("desc"))
    tags_raw = norm.get("tags") or norm.get("hashtags") or []
    vis_val = clean_str(norm.get("visibility") or norm.get("privacy") or default_visibility)
    preferred_sched = clean_str(
        norm.get("scheduled_at") or norm.get("schedule_time") or norm.get("schedule") or norm.get("publish_at")
    )
    explicit_queries = norm.get("youtube_queries") or norm.get("youtube_query") or norm.get("queries")

    if isinstance(tags_raw, str):
        hash_found = re.findall(r"#([^\s#,]+)", tags_raw)
        if hash_found:
            tags_list = hash_found
        else:
            tags_list = [t.strip().lstrip("#") for t in re.split(r"[,;\n]+", tags_raw) if t.strip()]
    elif isinstance(tags_raw, list):
        tags_list = [clean_str(t).lstrip("#") for t in tags_raw if clean_str(t)]
    else:
        tags_list = []

    if not caption:
        parts = []
        if title_val:
            parts.append(f"Title: {title_val}")
        if desc_val:
            parts.append(f"Description: {desc_val}")
        if tags_list:
            parts.append("Hashtags: " + " ".join("#" + t for t in tags_list if " " not in t))
        if vis_val:
            parts.append(f"Visibility: {vis_val}")
        caption = "\n".join(parts).strip()

    if not caption:
        return None

    title, desc, parsed_tags, visibility = parse_caption_text(caption, vis_val or default_visibility)
    if title_val and title == "Untitled Video":
        title = title_val.replace("<", "").replace(">", "").strip()[:100]
    if desc_val and desc == title:
        desc = desc_val[:5000]

    merged_tags = []
    seen_t = set()
    for t in (parsed_tags + tags_list):
        tl = t.lower()
        if t and tl not in seen_t:
            seen_t.add(tl)
            merged_tags.append(t)
        if len(merged_tags) >= 15:
            break

    return {
        "caption": caption,
        "title": title,
        "description": desc,
        "tags": merged_tags,
        "visibility": visibility,
        "youtube_queries": build_youtube_queries(title, desc, merged_tags, explicit_queries),
        "preferred_scheduled_at": preferred_sched,
    }


def _extract_entry_ref_from_dict(d):
    norm = {str(k).strip().lower(): v for k, v in d.items()}
    file_ref = clean_str(
        norm.get("file_name")
        or norm.get("filename")
        or norm.get("video")
        or norm.get("video_file")
        or norm.get("file")
        or norm.get("name")
    )
    num_raw = norm.get("number") or norm.get("index") or norm.get("no") or norm.get("sr") or norm.get("id")
    number = None
    if num_raw is not None and str(num_raw).strip() != "":
        m = re.search(r"\d+", str(num_raw))
        if m:
            number = int(m.group(0))
    return file_ref, number


def parse_bulk_text_blocks(text):
    """Parse combined .txt/.md files with VIDEO 1 / VIDEO 2 / --- / File: blocks."""
    text = strip_invisible_chars(text).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    blocks = []

    # Pattern A: Explicit "VIDEO 1", "Video #2:", etc. headers
    header_matches = list(re.finditer(r"(?im)^\s*(?:#{1,3}\s*)?video\s*#?\s*(\d+)\b.*$", text))
    if header_matches:
        for i, match in enumerate(header_matches):
            number = int(match.group(1))
            start = match.end()
            end = header_matches[i + 1].start() if i + 1 < len(header_matches) else len(text)
            body = text[start:end].strip()
            body = re.sub(r"^[=\-_*]{3,}\s*", "", body).strip()
            body = re.sub(r"\s*[=\-_*]{3,}$", "", body).strip()
            file_match = re.search(r"(?im)^\s*(?:file|filename|video_file)\s*[:\-]\s*(.+)$", body)
            file_ref = file_match.group(1).strip() if file_match else ""
            if file_match:
                body = (body[:file_match.start()] + body[file_match.end():]).strip()
            if body:
                blocks.append({"number": number, "file_ref": file_ref, "raw": body})
        return blocks

    # Pattern B: Separated by horizontal rule (--- or ===)
    parts = [p.strip() for p in re.split(r"(?m)^\s*[=\-_]{3,}\s*$", text) if p.strip()]
    if len(parts) > 1:
        for idx, part in enumerate(parts, 1):
            file_match = re.search(r"(?im)^\s*(?:file|filename|video_file)\s*[:\-]\s*(.+)$", part)
            file_ref = file_match.group(1).strip() if file_match else ""
            if file_match:
                part = (part[:file_match.start()] + part[file_match.end():]).strip()
            if part:
                blocks.append({"number": idx, "file_ref": file_ref, "raw": part})
        return blocks

    # Single metadata block
    file_match = re.search(r"(?im)^\s*(?:file|filename|video_file)\s*[:\-]\s*(.+)$", text)
    file_ref = file_match.group(1).strip() if file_match else ""
    body = (text[:file_match.start()] + text[file_match.end():]).strip() if file_match else text
    return [{"number": None, "file_ref": file_ref, "raw": body}]


def match_videos_with_metadata(videos, metadata_files, default_visibility=""):
    """
    Match extracted video files with metadata files from the ZIP.
    Returns list of dicts: {"video": video_info, "metadata": normalized_meta_or_None, "match_method": str}
    """
    results = [
        {"video": v, "metadata": None, "match_method": "unmatched"}
        for v in videos
    ]
    if not videos:
        return results

    used_meta_files = set()

    # Helper indexes
    by_rel = {v["rel_path"].lower(): i for i, v in enumerate(videos)}
    by_name = {}
    by_stem = {}
    by_dir_stem = {}
    for i, v in enumerate(videos):
        by_name.setdefault(v["name"].lower(), []).append(i)
        by_stem.setdefault(v["stem_norm"], []).append(i)
        dir_key = (v["dir_rel"].lower(), v["stem_norm"])
        by_dir_stem.setdefault(dir_key, []).append(i)

    def resolve_video_index(file_ref="", number=None):
        if file_ref:
            ref_clean = file_ref.replace("\\", "/").strip()
            ref_low = ref_clean.lower()
            if ref_low in by_rel:
                return by_rel[ref_low]
            ref_base = Path(ref_clean).name.lower()
            if ref_base in by_name and len(by_name[ref_base]) == 1:
                return by_name[ref_base][0]
            ref_stem = normalize_stem(ref_clean)
            if ref_stem and ref_stem in by_stem and len(by_stem[ref_stem]) == 1:
                return by_stem[ref_stem][0]
        if number is not None and 1 <= number <= len(videos):
            return number - 1
        return None

    # ---- Priority 1: Direct sidecar files (same directory + stem, or unique global stem) ----
    for mf in metadata_files:
        if mf["ext"] not in (".txt", ".md", ".json"):
            continue
        dir_key = (mf["dir_rel"].lower(), mf["stem_norm"])
        target_idx = None
        if dir_key in by_dir_stem and len(by_dir_stem[dir_key]) == 1:
            target_idx = by_dir_stem[dir_key][0]
        elif mf["stem_norm"] in by_stem and len(by_stem[mf["stem_norm"]]) == 1:
            # Skip obvious combined manifest names for stem matching
            if mf["stem_norm"] not in ("metadata", "captions", "manifest", "videos", "info", "data", "meta", "readme"):
                target_idx = by_stem[mf["stem_norm"]][0]

        if target_idx is None or results[target_idx]["metadata"] is not None:
            continue

        try:
            content = mf["path"].read_text(encoding="utf-8-sig", errors="replace")
            if mf["ext"] == ".json":
                parsed_json = json.loads(content)
                # Only treat as sidecar if it's a single metadata object (not a list/manifest of multiple videos)
                if isinstance(parsed_json, dict) and "videos" not in parsed_json and "items" not in parsed_json:
                    meta_obj = normalize_metadata_object(parsed_json, default_visibility)
                else:
                    continue
            else:
                meta_obj = normalize_metadata_object(content, default_visibility)

            if meta_obj:
                results[target_idx]["metadata"] = meta_obj
                results[target_idx]["match_method"] = f"sidecar:{mf['name']}"
                used_meta_files.add(mf["rel_path"])
        except Exception as err:
            print(f"Could not parse sidecar metadata {mf['rel_path']}: {err}")

    # ---- Priority 2: Structured JSON / CSV manifests ----
    for mf in metadata_files:
        if mf["rel_path"] in used_meta_files:
            continue
        if mf["ext"] == ".json":
            try:
                content = mf["path"].read_text(encoding="utf-8-sig", errors="replace")
                data = json.loads(content)
                entries = []
                if isinstance(data, list):
                    for idx, item in enumerate(data, 1):
                        if isinstance(item, dict):
                            f_ref, num = _extract_entry_ref_from_dict(item)
                            entries.append((f_ref, num if num is not None else idx, item))
                        elif isinstance(item, str):
                            entries.append(("", idx, item))
                elif isinstance(data, dict):
                    if isinstance(data.get("videos"), list):
                        for idx, item in enumerate(data["videos"], 1):
                            if isinstance(item, dict):
                                f_ref, num = _extract_entry_ref_from_dict(item)
                                entries.append((f_ref, num if num is not None else idx, item))
                    elif isinstance(data.get("items"), list):
                        for idx, item in enumerate(data["items"], 1):
                            if isinstance(item, dict):
                                f_ref, num = _extract_entry_ref_from_dict(item)
                                entries.append((f_ref, num if num is not None else idx, item))
                    else:
                        # Dict keyed by filename/stem/number
                        for key, val in data.items():
                            k_str = clean_str(key)
                            if re.fullmatch(r"\d+", k_str):
                                entries.append(("", int(k_str), val))
                            else:
                                entries.append((k_str, None, val))

                matched_any = False
                for f_ref, num, raw_val in entries:
                    target_idx = resolve_video_index(f_ref, num)
                    if target_idx is None or results[target_idx]["metadata"] is not None:
                        continue
                    meta_obj = normalize_metadata_object(raw_val, default_visibility)
                    if meta_obj:
                        results[target_idx]["metadata"] = meta_obj
                        results[target_idx]["match_method"] = f"json:{mf['name']}"
                        matched_any = True
                if matched_any:
                    used_meta_files.add(mf["rel_path"])
            except Exception as err:
                print(f"Could not parse JSON manifest {mf['rel_path']}: {err}")

        elif mf["ext"] == ".csv":
            try:
                content = mf["path"].read_text(encoding="utf-8-sig", errors="replace")
                reader = csv.DictReader(content.splitlines())
                matched_any = False
                for idx, row in enumerate(reader, 1):
                    if not isinstance(row, dict):
                        continue
                    f_ref, num = _extract_entry_ref_from_dict(row)
                    target_idx = resolve_video_index(f_ref, num if num is not None else idx)
                    if target_idx is None or results[target_idx]["metadata"] is not None:
                        continue
                    meta_obj = normalize_metadata_object(row, default_visibility)
                    if meta_obj:
                        results[target_idx]["metadata"] = meta_obj
                        results[target_idx]["match_method"] = f"csv:{mf['name']}"
                        matched_any = True
                if matched_any:
                    used_meta_files.add(mf["rel_path"])
            except Exception as err:
                print(f"Could not parse CSV manifest {mf['rel_path']}: {err}")

    # ---- Priority 3: Combined bulk text files (VIDEO 1 / VIDEO 2 / ---) ----
    for mf in metadata_files:
        if mf["rel_path"] in used_meta_files or mf["ext"] not in METADATA_TEXT_EXTENSIONS:
            continue
        try:
            content = mf["path"].read_text(encoding="utf-8-sig", errors="replace")
            blocks = parse_bulk_text_blocks(content)
            matched_any = False
            for block in blocks:
                if block["file_ref"] or block["number"] is not None:
                    target_idx = resolve_video_index(block["file_ref"], block["number"])
                    if target_idx is None or results[target_idx]["metadata"] is not None:
                        continue
                    meta_obj = normalize_metadata_object(block["raw"], default_visibility)
                    if meta_obj:
                        results[target_idx]["metadata"] = meta_obj
                        results[target_idx]["match_method"] = f"bulk_text:{mf['name']}"
                        matched_any = True
            if matched_any:
                used_meta_files.add(mf["rel_path"])
        except Exception as err:
            print(f"Could not parse bulk text metadata {mf['rel_path']}: {err}")

    # ---- Priority 4: Single video + single remaining metadata file fallback ----
    if len(videos) == 1 and results[0]["metadata"] is None:
        leftover_meta = [mf for mf in metadata_files if mf["rel_path"] not in used_meta_files]
        if len(leftover_meta) == 1 and leftover_meta[0]["ext"] in METADATA_TEXT_EXTENSIONS:
            mf = leftover_meta[0]
            try:
                content = mf["path"].read_text(encoding="utf-8-sig", errors="replace")
                meta_obj = normalize_metadata_object(content, default_visibility)
                if meta_obj:
                    results[0]["metadata"] = meta_obj
                    results[0]["match_method"] = f"single_fallback:{mf['name']}"
            except Exception as err:
                print(f"Could not parse single metadata fallback {mf['rel_path']}: {err}")

    return results


# =========================================================
# FFMPEG PROBE & MP4 CONVERSION
# =========================================================

def has_ffmpeg():
    return shutil.which("ffmpeg") is not None


def has_ffprobe():
    return shutil.which("ffprobe") is not None


def probe_video(video_path):
    info = {
        "video_codec": "",
        "audio_codec": "",
        "pix_fmt": "",
        "width": 0,
        "height": 0,
        "duration": 0,
        "format_name": "",
    }
    if not has_ffprobe():
        return info
    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "quiet", "-print_format", "json",
                "-show_format", "-show_streams", str(video_path)
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return info
        data = json.loads(proc.stdout)
        fmt = data.get("format") or {}
        info["format_name"] = clean_str(fmt.get("format_name"))
        try:
            info["duration"] = int(round(float(fmt.get("duration", 0) or 0)))
        except Exception:
            info["duration"] = 0

        for stream in data.get("streams") or []:
            codec_type = stream.get("codec_type")
            if codec_type == "video" and not info["video_codec"]:
                info["video_codec"] = clean_str(stream.get("codec_name")).lower()
                info["pix_fmt"] = clean_str(stream.get("pix_fmt")).lower()
                try:
                    info["width"] = int(stream.get("width", 0) or 0)
                    info["height"] = int(stream.get("height", 0) or 0)
                except Exception:
                    pass
                if not info["duration"]:
                    try:
                        info["duration"] = int(round(float(stream.get("duration", 0) or 0)))
                    except Exception:
                        pass
            elif codec_type == "audio" and not info["audio_codec"]:
                info["audio_codec"] = clean_str(stream.get("codec_name")).lower()
    except Exception as err:
        print(f"ffprobe failed for {video_path}: {err}")
    return info


def ensure_mp4_for_preview(input_path, output_path):
    """
    Ensure video is a Telegram- and YouTube-friendly MP4 (H.264/AAC + faststart).
    Returns (str(output_path), probe_info, mode_str).
    """
    input_path = Path(input_path)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    src_probe = probe_video(input_path)
    is_mp4_ext = input_path.suffix.lower() == ".mp4"
    video_ok = src_probe["video_codec"] in ("h264",) and src_probe["pix_fmt"] in ("yuv420p", "")
    audio_ok = src_probe["audio_codec"] in ("aac", "")

    if not has_ffmpeg():
        if is_mp4_ext:
            shutil.copy2(input_path, output_path)
            return str(output_path), src_probe, "copy_no_ffmpeg"
        raise RuntimeError(
            f"ffmpeg installed nahi hai, isliye {input_path.suffix} ko MP4 mein convert nahi kiya ja saka."
        )

    # Fast lossless remux when already H.264/AAC MP4
    if is_mp4_ext and video_ok and audio_ok:
        remux_cmd = [
            "ffmpeg", "-y", "-i", str(input_path),
            "-c", "copy", "-movflags", "+faststart",
            str(output_path)
        ]
        proc = subprocess.run(remux_cmd, capture_output=True, text=True, timeout=300, check=False)
        if proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
            return str(output_path), probe_video(output_path), "remux_faststart"
        if output_path.exists():
            output_path.unlink()

    # Full compatible transcode to H.264 + AAC + yuv420p + faststart
    transcode_cmd = [
        "ffmpeg", "-y", "-i", str(input_path),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        str(output_path)
    ]
    proc = subprocess.run(transcode_cmd, capture_output=True, text=True, timeout=900, check=False)
    if proc.returncode != 0 or not output_path.exists() or output_path.stat().st_size <= 0:
        err_tail = (proc.stderr or "")[-400:]
        raise RuntimeError(f"ffmpeg MP4 conversion failed: {err_tail}")

    return str(output_path), probe_video(output_path), "transcoded_h264_mp4"


# =========================================================
# AUTO-SCHEDULING SYSTEM (IST)
# =========================================================

def get_schedule_slots_ist():
    raw = clean_str(os.environ.get("SCHEDULE_SLOTS_IST"))
    candidates = [s.strip() for s in raw.split(",") if s.strip()] if raw else list(DEFAULT_SCHEDULE_SLOTS)
    parsed = []
    for slot in candidates:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", slot)
        if not m:
            continue
        hh, mm = int(m.group(1)), int(m.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            parsed.append((hh, mm))
    if not parsed:
        parsed = [(9, 0), (15, 0), (18, 0)]
    return sorted(set(parsed))


def parse_ist_datetime(value):
    text = clean_str(value)
    if not text:
        return None
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%d-%m-%Y %H:%M",
        "%d/%m/%Y %H:%M",
    ):
        try:
            dt = datetime.strptime(text, fmt)
            return dt.replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def compute_next_schedule_slots(queue_data, channel_id, count, now_dt=None, min_lead_minutes=5):
    """
    Compute `count` upcoming IST slot strings ("YYYY-MM-DD HH:MM:SS") for `channel_id`.
    Skips already-assigned future slots and reserves earliest slots for existing
    unscheduled 'ready' videos so FIFO order matches the displayed schedule.
    """
    if count <= 0:
        return []

    slots = get_schedule_slots_ist()
    now_dt = now_dt or datetime.now(IST)
    earliest = now_dt + timedelta(minutes=min_lead_minutes)

    taken_slots = set()
    unscheduled_ready_count = 0

    for v in queue_data.get("videos", []):
        v_chan = clean_str(v.get("channel_id")) or "channel1"
        if v_chan != channel_id:
            continue
        if v.get("status") not in ("ready", "uploading"):
            continue
        sched_str = clean_str(v.get("scheduled_at"))
        if sched_str:
            sched_dt = parse_ist_datetime(sched_str)
            if sched_dt and sched_dt >= earliest:
                taken_slots.add(sched_dt.strftime("%Y-%m-%d %H:%M"))
        elif v.get("status") == "ready" and v.get("metadata_received"):
            unscheduled_ready_count += 1

    # Generate candidate future slots and reserve for unscheduled legacy ready items first
    assigned = []
    reserved_skipped = 0
    day_offset = 0
    while len(assigned) < count and day_offset < 366:
        base_date = (now_dt + timedelta(days=day_offset)).date()
        for hh, mm in slots:
            candidate = datetime(base_date.year, base_date.month, base_date.day, hh, mm, 0, tzinfo=IST)
            if candidate < earliest:
                continue
            key = candidate.strftime("%Y-%m-%d %H:%M")
            if key in taken_slots:
                continue
            if reserved_skipped < unscheduled_ready_count:
                reserved_skipped += 1
                taken_slots.add(key)
                continue
            assigned.append(candidate.strftime("%Y-%m-%d %H:%M:%S"))
            taken_slots.add(key)
            if len(assigned) >= count:
                break
        day_offset += 1

    return assigned


def select_next_scheduled_video(queue_data, target_channel="", now_dt=None, grace_minutes=SCHEDULE_GRACE_MINUTES):
    """
    Pick the next ready video to upload for `target_channel`:
    1. Due scheduled videos (scheduled_at <= now + grace_minutes), earliest scheduled_at first.
    2. Legacy ready videos without scheduled_at, FIFO by created_at.
    3. If none match, return (None, next_future_scheduled_str).
    """
    now_dt = now_dt or datetime.now(IST)
    cutoff = now_dt + timedelta(minutes=grace_minutes)

    candidates = [
        v for v in queue_data.get("videos", [])
        if (
            v.get("status") == "ready"
            and v.get("metadata_received")
            and not clean_str(v.get("youtube_video_id"))
            and (not target_channel or (clean_str(v.get("channel_id")) or "channel1") == target_channel)
        )
    ]

    due_scheduled = []
    unscheduled = []
    future_scheduled = []

    for v in candidates:
        sched_str = clean_str(v.get("scheduled_at"))
        if sched_str:
            sched_dt = parse_ist_datetime(sched_str)
            if sched_dt is None or sched_dt <= cutoff:
                due_scheduled.append((sched_dt or datetime.min.replace(tzinfo=IST), v.get("created_at", ""), v))
            else:
                future_scheduled.append((sched_dt, sched_str, v))
        else:
            unscheduled.append((v.get("created_at", ""), v))

    if due_scheduled:
        due_scheduled.sort(key=lambda item: (item[0], item[1]))
        return due_scheduled[0][2], ""

    if unscheduled:
        unscheduled.sort(key=lambda item: item[0])
        return unscheduled[0][1], ""

    if future_scheduled:
        future_scheduled.sort(key=lambda item: item[0])
        return None, future_scheduled[0][1]

    return None, ""


def format_schedule_report(queue_data, chat_id, channel_id, max_items=25):
    """Build human-readable upcoming schedule text for Telegram /schedule command."""
    chat_id = str(chat_id).strip()
    relevant = [
        v for v in queue_data.get("videos", [])
        if (
            str(v.get("chat_id", "")).strip() == chat_id
            and (clean_str(v.get("channel_id")) or "channel1") == channel_id
            and v.get("status") in ("ready", "uploading", "pending_metadata")
        )
    ]
    if not relevant:
        return f"📭 Channel {channel_id} ke liye abhi koi scheduled/pending video nahi hai."

    scheduled = [v for v in relevant if clean_str(v.get("scheduled_at")) and v.get("status") in ("ready", "uploading")]
    unscheduled_ready = [v for v in relevant if not clean_str(v.get("scheduled_at")) and v.get("status") == "ready"]
    pending_meta = [v for v in relevant if v.get("status") == "pending_metadata"]

    scheduled.sort(key=lambda item: (item.get("scheduled_at", ""), item.get("created_at", "")))
    unscheduled_ready.sort(key=lambda item: item.get("created_at", ""))

    lines = [
        f"📅 AutoTube Upload Schedule ({channel_id})",
        f"Daily Slots (IST): {', '.join(f'{h:02d}:{m:02d}' for h, m in get_schedule_slots_ist())}",
        "",
    ]

    if unscheduled_ready:
        lines.append(f"🕒 FIFO Queue (bina fixed slot): {len(unscheduled_ready)} video(s)")
        for i, v in enumerate(unscheduled_ready[:10], 1):
            title = (clean_str(v.get("title")) or clean_str(v.get("file_name")) or "Untitled")[:50]
            lines.append(f"  {i}. {v.get('job_id')} — {title}")
        if len(unscheduled_ready) > 10:
            lines.append(f"  ...aur {len(unscheduled_ready) - 10} videos")
        lines.append("")

    if scheduled:
        lines.append(f"✅ Scheduled Videos: {len(scheduled)}")
        for i, v in enumerate(scheduled[:max_items], 1):
            title = (clean_str(v.get("title")) or clean_str(v.get("file_name")) or "Untitled")[:50]
            sched_disp = clean_str(v.get("scheduled_at"))[:16]
            lines.append(f"  {i}. [{sched_disp} IST] {v.get('job_id')} — {title}")
        if len(scheduled) > max_items:
            lines.append(f"  ...aur {len(scheduled) - max_items} scheduled videos")
        lines.append("")

    if pending_meta:
        lines.append(f"⏳ Metadata Pending: {len(pending_meta)}")
        for v in pending_meta[:10]:
            lines.append(f"  • {v.get('job_id')} | Msg {v.get('message_id')} | {v.get('file_name')}")

    return "\n".join(lines).strip()


# =========================================================
# TELEGRAM VIDEO PREVIEW UPLOADER (BOT API + TELETHON)
# =========================================================

def format_preview_caption(record):
    status_label = "Scheduled ✅" if record.get("status") == "ready" else "Pending Metadata ⏳"
    lines = [
        f"🎬 Video Preview | {status_label}",
        f"Job ID: {record.get('job_id')}",
        f"Channel: {record.get('channel_id')}",
        f"File: {record.get('file_name')}",
    ]
    if clean_str(record.get("scheduled_at")):
        lines.append(f"Schedule: {clean_str(record.get('scheduled_at'))[:16]} IST")
    if clean_str(record.get("title")):
        lines.append(f"Title: {clean_str(record.get('title'))[:160]}")
    if record.get("youtube_queries"):
        lines.append(f"YT Queries: {', '.join(record['youtube_queries'][:3])[:180]}")
    if record.get("status") == "pending_metadata":
        lines.append("ℹ️ Is video par Reply karke Title, Description aur Hashtags bhejo.")
    caption = "\n".join(lines)
    return caption[:1020]


async def _send_video_with_telethon(chat_id, video_path, caption, width=0, height=0, duration=0):
    from telethon import TelegramClient
    from telethon.tl.types import DocumentAttributeVideo

    api_id = clean_str(os.environ.get("TELEGRAM_API_ID"))
    api_hash = clean_str(os.environ.get("TELEGRAM_API_HASH"))
    bot_token = clean_str(os.environ.get("TELEGRAM_BOT_TOKEN"))

    if not api_id or not api_hash or not bot_token:
        raise RuntimeError(
            "Large video preview (>49 MB) bhejne ke liye TELEGRAM_API_ID aur TELEGRAM_API_HASH chahiye."
        )

    attrs = []
    if duration or width or height:
        attrs.append(
            DocumentAttributeVideo(
                duration=int(duration or 0),
                w=int(width or 0),
                h=int(height or 0),
                supports_streaming=True,
            )
        )

    client = TelegramClient("bot_session_upload", int(api_id), api_hash)
    await client.start(bot_token=bot_token)
    try:
        sent = await client.send_file(
            int(float(chat_id)),
            str(video_path),
            caption=caption[:1020],
            supports_streaming=True,
            attributes=attrs or None,
        )
        file_id = ""
        file_unique_id = ""
        try:
            from telethon.utils import pack_bot_file_id
            file_id = pack_bot_file_id(sent.media) or ""
        except Exception:
            file_id = ""
        if getattr(sent, "document", None) is not None:
            file_unique_id = str(getattr(sent.document, "id", ""))
        return {
            "message_id": str(sent.id),
            "file_id": file_id,
            "file_unique_id": file_unique_id,
            "method": "telethon",
        }
    finally:
        await client.disconnect()


def send_telegram_video_preview(chat_id, video_path, caption, probe_info=None):
    """
    Send MP4 video back to Telegram group as a streamable preview.
    Returns dict: {"message_id": str, "file_id": str, "file_unique_id": str, "method": str}.
    """
    if requests is None:
        raise RuntimeError("requests package missing.")

    token = clean_str(os.environ.get("TELEGRAM_BOT_TOKEN"))
    chat_id = clean_str(chat_id)
    if not token or not chat_id:
        raise RuntimeError("TELEGRAM_BOT_TOKEN ya chat_id missing hai.")

    video_path = Path(video_path)
    if not video_path.exists() or video_path.stat().st_size <= 0:
        raise RuntimeError("Converted MP4 video file empty ya missing hai.")

    probe_info = probe_info or {}
    width = int(probe_info.get("width", 0) or 0)
    height = int(probe_info.get("height", 0) or 0)
    duration = int(probe_info.get("duration", 0) or 0)
    file_size = video_path.stat().st_size

    if file_size <= BOT_API_UPLOAD_LIMIT_BYTES:
        data = {
            "chat_id": chat_id,
            "caption": caption[:1020],
            "supports_streaming": "true",
        }
        if width > 0:
            data["width"] = str(width)
        if height > 0:
            data["height"] = str(height)
        if duration > 0:
            data["duration"] = str(duration)

        try:
            with open(video_path, "rb") as f:
                resp = requests.post(
                    f"https://api.telegram.org/bot{token}/sendVideo",
                    data=data,
                    files={"video": (video_path.name, f, "video/mp4")},
                    timeout=300,
                )
            result_json = resp.json() if resp.content else {}
            if resp.ok and result_json.get("ok"):
                msg = result_json.get("result") or {}
                vid = msg.get("video") or msg.get("document") or {}
                return {
                    "message_id": str(msg.get("message_id", "")),
                    "file_id": clean_str(vid.get("file_id")),
                    "file_unique_id": clean_str(vid.get("file_unique_id")),
                    "method": "bot_api",
                }
            print("Bot API sendVideo failed, trying Telethon:", resp.status_code, resp.text[:300])
        except Exception as bot_err:
            print("Bot API sendVideo exception, trying Telethon:", bot_err)

    # Telethon fallback (supports up to 2 GB)
    return asyncio.run(
        _send_video_with_telethon(chat_id, video_path, caption, width=width, height=height, duration=duration)
    )
