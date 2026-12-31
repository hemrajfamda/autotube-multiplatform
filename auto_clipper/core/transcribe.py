"""Subtitle parser (json3/vtt) and local faster-whisper word-timestamp transcription.

Produces unified cached JSON:
    [{"word": str, "start": float, "end": float}, ...]
"""

from __future__ import annotations

import html
import json
import logging
import re
from pathlib import Path
from typing import Any

from config import Settings
from core.download import extract_wav_audio

logger = logging.getLogger("auto_clipper.transcribe")

_TAG_RE = re.compile(r"<[^>]+>")
_INLINE_TS_RE = re.compile(r"<(\d{2}:\d{2}:\d{2}\.\d{3}|\d{2}:\d{2}\.\d{3})>")
_VTT_TIME_RE = re.compile(
    r"(?:(\d{2}):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d{2}):)?(\d{2}):(\d{2})[.,](\d{3})"
)
_BRACKET_NOISE_RE = re.compile(r"^\[(?:music|applause|laughter|संगीत|ताली|हंसी|silence)\]$", re.IGNORECASE)


def _timestamp_to_seconds(ts: str) -> float:
    parts = ts.replace(",", ".").split(":")
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600 + int(m) * 60 + float(s)
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60 + float(s)
    return float(parts[0])


def _clean_token(token: str) -> str:
    text = html.unescape(token).replace("\n", " ").strip()
    text = re.sub(r"\s+", " ", text)
    return text


def _distribute_segment_words(text: str, start: float, end: float) -> list[dict[str, Any]]:
    """Evenly distribute word timestamps inside a subtitle cue weighted by word length."""
    cleaned = _clean_token(_TAG_RE.sub("", text))
    raw_words = [w for w in cleaned.split(" ") if w and not _BRACKET_NOISE_RE.match(w)]
    if not raw_words:
        return []
    duration = max(end - start, 0.05 * len(raw_words))
    weights = [max(len(w), 1) for w in raw_words]
    total_weight = sum(weights)

    words: list[dict[str, Any]] = []
    cursor = start
    for word, weight in zip(raw_words, weights):
        span = duration * (weight / total_weight)
        w_end = cursor + span
        words.append(
            {
                "word": word,
                "start": round(cursor, 3),
                "end": round(max(w_end, cursor + 0.04), 3),
            }
        )
        cursor = w_end
    return words


def parse_json3_subtitles(subtitle_path: Path) -> list[dict[str, Any]]:
    """Parse YouTube json3 timed subtitle file into unified word-level timestamps."""
    try:
        data = json.loads(subtitle_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to parse json3 file %s: %s", subtitle_path.name, exc)
        return []

    events = data.get("events") or []
    words: list[dict[str, Any]] = []

    for idx, event in enumerate(events):
        segs = event.get("segs")
        if not segs:
            continue
        t_start_ms = float(event.get("tStartMs") or 0.0)
        d_dur_ms = float(event.get("dDurationMs") or 0.0)
        ev_start = t_start_ms / 1000.0
        ev_end = (t_start_ms + d_dur_ms) / 1000.0 if d_dur_ms > 0 else ev_start + 2.0

        # If next event starts sooner, cap current event end to avoid bloated final word
        if idx + 1 < len(events):
            next_start = float(events[idx + 1].get("tStartMs") or 0.0) / 1000.0
            if next_start > ev_start:
                ev_end = min(ev_end, next_start)

        has_offsets = any("tOffsetMs" in seg for seg in segs)
        if has_offsets:
            # Build timed tokens directly from YouTube's per-segment offsets
            timed_segs: list[tuple[str, float]] = []
            for seg in segs:
                raw_text = str(seg.get("utf8") or "")
                cleaned = _clean_token(raw_text)
                if not cleaned or _BRACKET_NOISE_RE.match(cleaned):
                    continue
                offset_s = float(seg.get("tOffsetMs") or 0.0) / 1000.0
                timed_segs.append((cleaned, ev_start + offset_s))

            for seg_i, (seg_text, seg_start) in enumerate(timed_segs):
                seg_end = timed_segs[seg_i + 1][1] if seg_i + 1 < len(timed_segs) else ev_end
                if seg_end <= seg_start:
                    seg_end = seg_start + 0.25
                sub_tokens = seg_text.split(" ")
                if len(sub_tokens) == 1:
                    words.append(
                        {
                            "word": sub_tokens[0],
                            "start": round(seg_start, 3),
                            "end": round(max(seg_end, seg_start + 0.05), 3),
                        }
                    )
                else:
                    words.extend(_distribute_segment_words(seg_text, seg_start, seg_end))
        else:
            combined = "".join(str(seg.get("utf8") or "") for seg in segs)
            words.extend(_distribute_segment_words(combined, ev_start, ev_end))

    return _normalize_words(words)


def parse_vtt_subtitles(subtitle_path: Path) -> list[dict[str, Any]]:
    """Parse WebVTT subtitles (including YouTube inline karaoke timestamps) into word list."""
    try:
        content = subtitle_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.warning("Failed to read VTT file %s: %s", subtitle_path.name, exc)
        return []

    blocks = re.split(r"\r?\n\r?\n+", content.strip())
    words: list[dict[str, Any]] = []
    prev_line_text = ""

    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines or lines[0].upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue

        time_idx = -1
        match = None
        for i, line in enumerate(lines[:2]):
            m = _VTT_TIME_RE.search(line)
            if m:
                time_idx = i
                match = m
                break
        if match is None:
            continue

        sh, sm, ss, sms, eh, em, es, ems = match.groups()
        cue_start = (int(sh or 0) * 3600) + (int(sm) * 60) + int(ss) + (int(sms) / 1000.0)
        cue_end = (int(eh or 0) * 3600) + (int(em) * 60) + int(es) + (int(ems) / 1000.0)
        if cue_end <= cue_start:
            continue

        text_lines = lines[time_idx + 1 :]
        if not text_lines:
            continue

        # YouTube auto-VTT repeats the previous line in the next rolling cue
        raw_cue = " ".join(text_lines)
        plain_cue = _clean_token(_TAG_RE.sub("", raw_cue))
        if not plain_cue or plain_cue == prev_line_text:
            continue

        # Use inline <HH:MM:SS.mmm> tags when available
        if _INLINE_TS_RE.search(raw_cue):
            parts = _INLINE_TS_RE.split(raw_cue)
            # parts = [lead_text, ts1, text1, ts2, text2, ...]
            lead = _clean_token(_TAG_RE.sub("", parts[0]))
            cur_time = cue_start
            if lead and not lead.startswith(prev_line_text[-20:] if prev_line_text else "\0"):
                first_ts = _timestamp_to_seconds(parts[1]) if len(parts) > 1 else cue_end
                words.extend(_distribute_segment_words(lead, cur_time, max(first_ts, cur_time + 0.1)))

            for idx in range(1, len(parts), 2):
                ts_val = _timestamp_to_seconds(parts[idx])
                seg_text = parts[idx + 1] if idx + 1 < len(parts) else ""
                next_ts = _timestamp_to_seconds(parts[idx + 2]) if idx + 2 < len(parts) else cue_end
                seg_clean = _clean_token(_TAG_RE.sub("", seg_text))
                if seg_clean:
                    words.extend(_distribute_segment_words(seg_clean, ts_val, max(next_ts, ts_val + 0.08)))
        else:
            # Skip exact prefix overlap from rolling captions
            if prev_line_text and plain_cue.startswith(prev_line_text):
                novel = plain_cue[len(prev_line_text) :].strip()
                if novel:
                    words.extend(_distribute_segment_words(novel, cue_start, cue_end))
            else:
                words.extend(_distribute_segment_words(plain_cue, cue_start, cue_end))

        prev_line_text = plain_cue

    return _normalize_words(words)


def _normalize_words(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate rolling overlaps and enforce monotonic timestamps."""
    normalized: list[dict[str, Any]] = []
    for item in words:
        word = _clean_token(str(item.get("word") or ""))
        if not word or _BRACKET_NOISE_RE.match(word):
            continue
        start = max(0.0, float(item.get("start") or 0.0))
        end = max(start + 0.04, float(item.get("end") or start + 0.1))

        if normalized:
            prev = normalized[-1]
            # Drop duplicate rolling caption tokens appearing almost immediately
            if prev["word"].lower() == word.lower() and abs(start - prev["start"]) < 0.25:
                continue
            if start < prev["start"]:
                start = prev["end"]
                end = max(end, start + 0.04)
            elif prev["end"] > start:
                prev["end"] = round(max(prev["start"] + 0.04, start), 3)

        normalized.append(
            {
                "word": word,
                "start": round(start, 3),
                "end": round(end, 3),
            }
        )
    return normalized


def _is_usable_transcript(words: list[dict[str, Any]], video_duration: int) -> bool:
    """Verify subtitle transcript has realistic coverage before skipping Whisper."""
    if len(words) < 40:
        return False
    if video_duration >= 120:
        # At least ~30 words per minute expected for motivational speech/podcasts
        min_expected = max(40, int((video_duration / 60.0) * 20))
        if len(words) < min_expected:
            return False
    span = words[-1]["end"] - words[0]["start"]
    if span < 15.0:
        return False
    return True


def _resolve_whisper_device(device: str, compute_type: str) -> tuple[str, str]:
    """Auto-select CUDA float16 when available, otherwise CPU int8."""
    resolved_device = device.lower().strip()
    resolved_compute = compute_type.lower().strip()

    if resolved_device == "auto":
        has_cuda = False
        try:
            import ctranslate2

            has_cuda = ctranslate2.get_cuda_device_count() > 0
        except Exception:
            has_cuda = False
        resolved_device = "cuda" if has_cuda else "cpu"

    if resolved_compute == "auto":
        resolved_compute = "float16" if resolved_device == "cuda" else "int8"

    return resolved_device, resolved_compute


_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def is_mostly_english_words(words: list[dict[str, Any]]) -> bool:
    """Return True when transcript words are predominantly Latin/English (not Devanagari script)."""
    if not words:
        return False
    sample = " ".join(str(w.get("word") or "") for w in words[:180])
    dev_count = len(_DEVANAGARI_RE.findall(sample))
    lat_count = len(_LATIN_RE.findall(sample))
    if dev_count == 0:
        return True
    return lat_count >= max(10, dev_count * 3)


def _extract_whisper_words(segments: Any) -> list[dict[str, Any]]:
    words: list[dict[str, Any]] = []
    for segment in segments:
        if segment.words:
            for w in segment.words:
                token = _clean_token(w.word)
                if not token:
                    continue
                words.append(
                    {
                        "word": token,
                        "start": round(float(w.start), 3),
                        "end": round(max(float(w.end), float(w.start) + 0.04), 3),
                    }
                )
        elif segment.text and segment.text.strip():
            words.extend(_distribute_segment_words(segment.text, float(segment.start), float(segment.end)))
    return _normalize_words(words)


def transcribe_with_whisper(
    audio_path: Path,
    settings: Settings,
    force_english: bool = True,
) -> tuple[list[dict[str, Any]], str]:
    """Transcribe local WAV audio with faster-whisper and word-level English timestamps."""
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError(
            "faster-whisper is not installed. Run `pip install -r requirements.txt`."
        ) from exc

    device, compute_type = _resolve_whisper_device(settings.whisper_device, settings.whisper_compute_type)
    logger.info(
        "Running local faster-whisper (model=%s, device=%s, compute_type=%s, force_english=%s) on %s",
        settings.whisper_model,
        device,
        compute_type,
        force_english,
        audio_path.name,
    )

    model = WhisperModel(settings.whisper_model, device=device, compute_type=compute_type)
    segments, info = model.transcribe(
        str(audio_path),
        language=None,
        task="transcribe",
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        beam_size=5,
    )
    detected_lang = str(getattr(info, "language", "unknown") or "unknown").lower()
    normalized = _extract_whisper_words(segments)

    if force_english and (detected_lang != "en" or not is_mostly_english_words(normalized)):
        logger.info(
            "Detected non-English audio (%s); translating to clean English subtitles with Whisper...",
            detected_lang,
        )
        t_segments, _ = model.transcribe(
            str(audio_path),
            language=detected_lang if detected_lang not in ("", "unknown") else None,
            task="translate",
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            beam_size=5,
        )
        translated = _extract_whisper_words(t_segments)
        if translated:
            normalized = translated
            detected_lang = f"{detected_lang}->en"

    logger.info(
        "Whisper complete: %d words transcribed (language: %s)",
        len(normalized),
        detected_lang,
    )
    return normalized, detected_lang


def _transcript_cache_paths(video_id: str, settings: Settings) -> tuple[Path, Path]:
    settings.cache_dir.mkdir(parents=True, exist_ok=True)
    return (
        settings.cache_dir / f"{video_id}.transcript.json",
        settings.cache_dir / f"{video_id}.transcript.meta.json",
    )


def get_or_create_transcript(
    video_id: str,
    subtitle_paths: list[Path],
    video_path: Path | None,
    video_duration: int,
    settings: Settings,
    audio_path: Path | None = None,
    force_english: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return cached word-level English transcript, parse English subtitles, or run faster-whisper."""
    transcript_path, meta_path = _transcript_cache_paths(video_id, settings)

    if transcript_path.exists():
        try:
            cached = json.loads(transcript_path.read_text(encoding="utf-8"))
            if isinstance(cached, list) and cached:
                if not force_english or is_mostly_english_words(cached) or (video_path is None and audio_path is None):
                    meta = {}
                    if meta_path.exists():
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    logger.info("Loaded cached transcript for %s (%d words)", video_id, len(cached))
                    return cached, meta
                logger.info("Cached transcript for %s is non-English; regenerating in English.", video_id)
        except (OSError, json.JSONDecodeError):
            logger.warning("Corrupted transcript cache for %s; regenerating.", video_id)

    # 1. Try existing timed subtitles (English files strictly prioritized)
    ordered_subs = sorted(
        subtitle_paths,
        key=lambda p: (
            0 if (".en." in p.name.lower() or ".en-orig." in p.name.lower() or ".en-" in p.name.lower()) else 1,
            0 if p.suffix.lower() == ".json3" else 1,
            p.name.lower(),
        ),
    )
    fallback_non_en: tuple[list[dict[str, Any]], Path] | None = None
    for sub_path in ordered_subs:
        if not sub_path.exists():
            continue
        suffix = sub_path.suffix.lower()
        if suffix == ".json3":
            parsed = parse_json3_subtitles(sub_path)
        elif suffix == ".vtt":
            parsed = parse_vtt_subtitles(sub_path)
        else:
            continue

        if _is_usable_transcript(parsed, video_duration):
            if force_english and not is_mostly_english_words(parsed):
                if fallback_non_en is None:
                    fallback_non_en = (parsed, sub_path)
                logger.info("Skipping non-English subtitle %s for now (English subtitles required).", sub_path.name)
                continue
            meta = {"source": f"subtitle:{sub_path.name}", "language": "en", "word_count": len(parsed)}
            transcript_path.write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            logger.info("Parsed usable English subtitles %s (%d words) and cached.", sub_path.name, len(parsed))
            return parsed, meta
        logger.info("Subtitle %s was incomplete (%d words); trying next option.", sub_path.name, len(parsed))

    # 2. Fallback to local faster-whisper transcription (with English translation when non-English)
    if audio_path is None:
        if video_path is None or not video_path.exists():
            if fallback_non_en is not None:
                parsed, sub_path = fallback_non_en
                return parsed, {"source": f"subtitle:{sub_path.name}", "word_count": len(parsed)}
            raise RuntimeError(
                f"No usable English subtitles found for {video_id} and no video file available for Whisper fallback."
            )
        wav_path = settings.downloads_dir / video_id / f"{video_id}.16k.wav"
        audio_path = extract_wav_audio(video_path, wav_path)

    words, language = transcribe_with_whisper(audio_path, settings, force_english=force_english)
    if not words:
        raise RuntimeError(f"Transcription produced zero words for video {video_id}.")

    meta = {"source": f"faster-whisper:{settings.whisper_model}", "language": language, "word_count": len(words)}
    transcript_path.write_text(json.dumps(words, ensure_ascii=False, indent=2), encoding="utf-8")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return words, meta
