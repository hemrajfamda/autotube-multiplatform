"""Zero-API-key hybrid viral moment detection engine.

Combines offline linguistic hook analysis, WAV RMS audio energy/emotion
peaks, speaking pacing/density, and standalone ending quality — plus optional
local Ollama re-ranking when USE_OLLAMA=true.
"""

from __future__ import annotations

import json
import logging
import math
import re
import wave
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from config import Settings

logger = logging.getLogger("auto_clipper.viral_scorer")

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

try:
    from scipy.io import wavfile as scipy_wavfile
except ImportError:  # pragma: no cover
    scipy_wavfile = None  # type: ignore[assignment]


SENTENCE_END_CHARS = (".", "!", "?", "।", "॥", "…")

QUESTION_WORDS = {
    "why", "how", "what", "when", "who", "which", "ever", "should", "can", "do",
    "kyu", "kyun", "kyon", "kaise", "kya", "kab", "kaun", "kisko", "kitna",
    "क्यों", "कैसे", "क्या", "कब", "कौन", "कितना", "कितने",
}

CONTRAST_CLAIM_WORDS = {
    "never", "stop", "always", "truth", "secret", "mistake", "lie", "wrong", "real",
    "nobody", "everyone", "biggest", "worst", "best", "warning", "rule", "actually",
    "kabhi", "mat", "ruko", "asli", "sach", "sachai", "raaz", "galti", "farak", "nahi",
    "sirf", "sabse", "galat", "bilkul", "yaad", "suno", "dekho", "samjho",
    "कभी", "मत", "रुको", "असली", "सच", "सच्चाई", "राज़", "राज", "गलती", "फर्क", "नहीं",
    "सिर्फ", "सबसे", "गलत", "याद", "सुनो", "देखो", "समझो", "बंद",
}

MOTIVATION_TRIGGERS = {
    "life", "success", "failure", "fail", "habit", "habits", "focus", "discipline",
    "mindset", "brain", "mind", "time", "money", "fear", "respect", "alone", "lonely",
    "power", "control", "consistency", "regret", "dream", "dreams", "goal", "goals",
    "energy", "winner", "loser", "hard", "pain", "growth", "change", "confidence",
    "zindagi", "safalta", "kamyabi", "kamyab", "aadat", "aadatein", "dimag", "dimagh",
    "man", "mann", "samay", "waqt", "paisa", "paise", "dar", "mehnat", "junoon",
    "lakshya", "sapna", "sapne", "soch", "badal", "badalna", "jeet", "haar", "izzat",
    "akela", "khud", "taqat", "duniya", "log", "rishta", "kaam", "bharosa", "himmat",
    "जिंदगी", "ज़िंदगी", "सफलता", "कामयाबी", "कामयाब", "आदत", "आदतें", "दिमाग",
    "मन", "समय", "वक़्त", "वक्त", "पैसा", "पैसे", "डर", "मेहनत", "जुनून", "लक्ष्य",
    "सपना", "सपने", "सोच", "बदल", "बदलो", "जीत", "हार", "इज़्ज़त", "इज्जत", "अकेला",
    "खुद", "ताकत", "दुनिया", "लोग", "भरोसा", "हिम्मत", "फोकस", "अनुशासन", "संघर्ष",
}

NUMBER_HOOK_WORDS = {
    "one", "two", "three", "four", "five", "seven", "ten", "first", "second",
    "ek", "do", "teen", "char", "paanch", "panch", "das", "pehla", "pehli",
    "एक", "दो", "तीन", "चार", "पांच", "पाँच", "पहला", "पहली",
}

WEAK_OPENERS = (
    "um ", "uh ", "so yeah", "yeah so", "basically ", "actually so",
    "haan toh", "toh matlab", "aur phir", "toh jaise", "achha toh",
)

TRAILING_FILLERS = {
    "um", "uh", "er", "ah", "like", "and", "but", "or", "so", "because", "if", "that",
    "the", "a", "an", "to", "toh", "aur", "lekin", "par", "ki", "ya", "matlab", "kyunki",
    "phir", "fir", "jab", "agar", "jaise", "hai", "hain", "tha", "the", "ho",
    "तो", "और", "लेकिन", "पर", "कि", "या", "मतलब", "क्योंकि", "फिर", "जब", "अगर", "जैसे",
}

HASHTAG_KEYWORD_MAP: dict[str, str] = {
    "discipline": "#Discipline",
    "अनुशासन": "#Discipline",
    "focus": "#Focus",
    "फोकस": "#Focus",
    "mindset": "#Mindset",
    "सोच": "#Mindset",
    "habit": "#Habits",
    "habits": "#Habits",
    "aadat": "#Habits",
    "आदत": "#Habits",
    "success": "#Success",
    "safalta": "#Success",
    "kamyabi": "#Success",
    "सफलता": "#Success",
    "कामयाबी": "#Success",
    "life": "#LifeLessons",
    "zindagi": "#Zindagi",
    "जिंदगी": "#Zindagi",
    "ज़िंदगी": "#Zindagi",
    "time": "#TimeManagement",
    "samay": "#TimeManagement",
    "waqt": "#TimeManagement",
    "समय": "#TimeManagement",
    "money": "#WealthMindset",
    "paisa": "#WealthMindset",
    "पैसा": "#WealthMindset",
    "fear": "#Fearless",
    "dar": "#Fearless",
    "डर": "#Fearless",
    "alone": "#SelfGrowth",
    "akela": "#SelfGrowth",
    "अकेला": "#SelfGrowth",
    "mehnat": "#HardWork",
    "मेहनत": "#HardWork",
    "confidence": "#Confidence",
    "himmat": "#Confidence",
    "हिम्मत": "#Confidence",
    "consistency": "#Consistency",
    "respect": "#SelfRespect",
    "izzat": "#SelfRespect",
    "dimag": "#Psychology",
    "mind": "#Psychology",
    "दिमाग": "#Psychology",
}


@dataclass
class SentenceUnit:
    """A contiguous sentence/clause built strictly from transcript word timestamps."""

    start: float
    end: float
    text: str
    words: list[dict[str, Any]]
    ended_with_punct: bool


@dataclass
class ViralClip:
    """Selected high-retention clip candidate with full scoring breakdown and metadata."""

    rank: int
    start: float
    end: float
    duration: float
    score: float
    hook_score: float
    energy_score: float
    pacing_score: float
    ending_score: float
    title: str
    hook_line: str
    description: str
    hashtags: list[str]
    credit: str
    words: list[dict[str, Any]] = field(default_factory=list)
    scorer_source: str = "local"

    def to_dict(self, include_words: bool = False) -> dict[str, Any]:
        data = asdict(self)
        if not include_words:
            data.pop("words", None)
        return data


@dataclass
class AudioEnergyProfile:
    """Short-frame RMS loudness curve extracted from 16 kHz mono WAV."""

    frame_duration: float
    rms_values: Any  # numpy ndarray or list[float]
    median_rms: float
    p90_rms: float
    p98_rms: float
    mean_rms: float
    std_rms: float


def _normalize_token(token: str) -> str:
    return re.sub(r"[^\w\u0900-\u097F]+", "", token.lower()).strip()


def load_audio_energy_profile(wav_path: Path | None, frame_ms: int = 100) -> AudioEnergyProfile | None:
    """Compute RMS loudness envelope from WAV using numpy/scipy (with stdlib fallback)."""
    if wav_path is None or not wav_path.exists() or wav_path.stat().st_size < 1024:
        return None

    try:
        if scipy_wavfile is not None and np is not None:
            sample_rate, samples = scipy_wavfile.read(str(wav_path))
            if samples.ndim > 1:
                samples = samples.mean(axis=1)
            samples = samples.astype(np.float32)
            max_abs = float(np.max(np.abs(samples))) if samples.size else 1.0
            if max_abs > 1.0:
                samples = samples / 32768.0
            frame_size = max(1, int(sample_rate * frame_ms / 1000))
            num_frames = len(samples) // frame_size
            if num_frames < 5:
                return None
            trimmed = samples[: num_frames * frame_size].reshape(num_frames, frame_size)
            rms = np.sqrt(np.mean(trimmed * trimmed, axis=1) + 1e-12)
            return AudioEnergyProfile(
                frame_duration=frame_ms / 1000.0,
                rms_values=rms,
                median_rms=float(np.median(rms)),
                p90_rms=float(np.percentile(rms, 90)),
                p98_rms=float(np.percentile(rms, 98)),
                mean_rms=float(np.mean(rms)),
                std_rms=float(np.std(rms)) + 1e-6,
            )

        # Stdlib fallback (still zero API keys)
        import struct

        with wave.open(str(wav_path), "rb") as wf:
            sample_rate = wf.getframerate()
            sampwidth = wf.getsampwidth()
            n_channels = wf.getnchannels()
            if sampwidth != 2:
                return None
            frame_size = max(1, int(sample_rate * frame_ms / 1000))
            rms_list: list[float] = []
            while True:
                raw = wf.readframes(frame_size)
                if not raw:
                    break
                count = len(raw) // 2
                if count < frame_size * n_channels // 2:
                    break
                ints = struct.unpack(f"<{count}h", raw)
                if n_channels > 1:
                    ints = ints[::n_channels]
                mean_sq = sum((x / 32768.0) ** 2 for x in ints) / max(len(ints), 1)
                rms_list.append(math.sqrt(mean_sq + 1e-12))

        if len(rms_list) < 5:
            return None
        sorted_rms = sorted(rms_list)
        n = len(sorted_rms)
        mean_val = sum(sorted_rms) / n
        var_val = sum((v - mean_val) ** 2 for v in sorted_rms) / n
        return AudioEnergyProfile(
            frame_duration=frame_ms / 1000.0,
            rms_values=rms_list,
            median_rms=sorted_rms[n // 2],
            p90_rms=sorted_rms[min(n - 1, int(n * 0.90))],
            p98_rms=sorted_rms[min(n - 1, int(n * 0.98))],
            mean_rms=mean_val,
            std_rms=math.sqrt(var_val) + 1e-6,
        )
    except Exception as exc:
        logger.warning("Could not compute audio energy profile from %s: %s", wav_path.name, exc)
        return None


def segment_into_sentences(
    words: list[dict[str, Any]],
    pause_break_sec: float = 0.75,
    soft_break_sec: float = 0.45,
    max_words_per_sentence: int = 24,
) -> list[SentenceUnit]:
    """Group word timestamps into natural sentence units on punctuation or pauses."""
    if not words:
        return []

    sentences: list[SentenceUnit] = []
    bucket: list[dict[str, Any]] = []

    for idx, word_item in enumerate(words):
        bucket.append(word_item)
        token = str(word_item.get("word") or "").strip()
        ended_punct = token.endswith(SENTENCE_END_CHARS)

        gap_after = 0.0
        if idx + 1 < len(words):
            gap_after = float(words[idx + 1]["start"]) - float(word_item["end"])

        is_last = idx == len(words) - 1
        long_pause = gap_after >= pause_break_sec
        soft_split = len(bucket) >= 10 and gap_after >= soft_break_sec
        too_long = len(bucket) >= max_words_per_sentence and (token.endswith((",", ";", ":", "—", "-")) or gap_after >= 0.25 or len(bucket) >= max_words_per_sentence + 6)

        if ended_punct or long_pause or soft_split or too_long or is_last:
            text = " ".join(str(w["word"]).strip() for w in bucket).strip()
            if text:
                sentences.append(
                    SentenceUnit(
                        start=float(bucket[0]["start"]),
                        end=float(bucket[-1]["end"]),
                        text=text,
                        words=list(bucket),
                        ended_with_punct=ended_punct,
                    )
                )
            bucket = []

    return sentences


def _score_hook_strength(sentences: list[SentenceUnit]) -> tuple[float, list[str]]:
    """Score opening hook strength (0-35) and return matched trigger keywords."""
    opening_text = " ".join(s.text for s in sentences[:2]).strip()
    opening_lower = opening_text.lower()
    opening_words_raw = opening_text.split()[:18]
    tokens = [_normalize_token(w) for w in opening_words_raw]
    tokens = [t for t in tokens if t]

    score = 8.0  # Base score for any complete opening sentence
    matched_keywords: list[str] = []

    # Question hook
    if "?" in opening_text or any(t in QUESTION_WORDS for t in tokens[:6]):
        score += 9.0

    # Bold claim / contrast / negation hook
    contrast_hits = [t for t in tokens if t in CONTRAST_CLAIM_WORDS]
    if contrast_hits:
        score += min(9.0, 5.0 + 2.0 * len(set(contrast_hits)))
        matched_keywords.extend(contrast_hits)

    # Number / listicle hook
    if re.search(r"\b\d+\b", opening_text) or any(t in NUMBER_HOOK_WORDS for t in tokens[:10]):
        score += 5.0

    # Motivational trigger words in opening
    trigger_hits = [t for t in tokens if t in MOTIVATION_TRIGGERS]
    if trigger_hits:
        score += min(10.0, 3.5 * len(set(trigger_hits)))
        matched_keywords.extend(trigger_hits)

    # Punctuation punchiness (exclamation or short sharp first sentence)
    first_len = len(sentences[0].text.split())
    if 3 <= first_len <= 13:
        score += 3.0
    if "!" in sentences[0].text:
        score += 2.0

    # Penalize weak conversational openers
    if any(opening_lower.startswith(opener) for opener in WEAK_OPENERS):
        score -= 5.0

    return round(max(0.0, min(35.0, score)), 2), matched_keywords


def _score_audio_energy(
    start: float,
    end: float,
    profile: AudioEnergyProfile | None,
) -> float:
    """Score RMS audio energy, peak emotion, and dynamic range (0-30)."""
    if profile is None:
        # Neutral baseline when audio WAV is unavailable (e.g. subtitle-only dry-run)
        return 15.0

    i0 = max(0, int(start / profile.frame_duration))
    i1 = max(i0 + 1, int(math.ceil(end / profile.frame_duration)))
    segment = profile.rms_values[i0:i1]
    if len(segment) == 0:
        return 12.0

    if np is not None and isinstance(segment, np.ndarray):
        seg_mean = float(np.mean(segment))
        seg_p90 = float(np.percentile(segment, 90))
        seg_med = float(np.median(segment))
        hook_end_idx = max(1, min(len(segment), int(4.0 / profile.frame_duration)))
        hook_mean = float(np.mean(segment[:hook_end_idx]))
    else:
        seg_list = sorted(float(x) for x in segment)
        seg_mean = sum(seg_list) / len(seg_list)
        seg_p90 = seg_list[min(len(seg_list) - 1, int(len(seg_list) * 0.90))]
        seg_med = seg_list[len(seg_list) // 2]
        hook_end_idx = max(1, min(len(segment), int(4.0 / profile.frame_duration)))
        hook_mean = sum(float(x) for x in segment[:hook_end_idx]) / hook_end_idx

    # Relative loudness vs whole video (z-score mapped into 0-12)
    z_mean = (seg_mean - profile.mean_rms) / profile.std_rms
    loudness_pts = max(0.0, min(12.0, 6.0 + z_mean * 4.5))

    # Peak intensity (emphatic punch moments vs p90/p98 baseline, 0-10)
    peak_ratio = seg_p90 / max(profile.p90_rms, 1e-6)
    peak_pts = max(0.0, min(10.0, (peak_ratio - 0.55) * 14.0))

    # Dynamic range (passionate delivery vs flat monotone, 0-5)
    dyn_ratio = (seg_p90 - seg_med) / max(profile.p98_rms - profile.median_rms, 1e-6)
    dyn_pts = max(0.0, min(5.0, dyn_ratio * 8.0))

    # Opening energy (captures strong energetic start, 0-3)
    hook_ratio = hook_mean / max(profile.mean_rms, 1e-6)
    hook_energy_pts = max(0.0, min(3.0, (hook_ratio - 0.7) * 5.0))

    return round(max(0.0, min(30.0, loudness_pts + peak_pts + dyn_pts + hook_energy_pts)), 2)


def _score_pacing_and_density(words: list[dict[str, Any]], duration: float) -> float:
    """Score optimal speaking pacing and low dead-air density (0-20)."""
    if duration <= 0 or not words:
        return 0.0

    wps = len(words) / duration
    # Optimal engaging pace: 2.2 - 3.5 words/sec
    if 2.2 <= wps <= 3.5:
        pace_pts = 13.0
    elif 1.7 <= wps < 2.2:
        pace_pts = 13.0 - (2.2 - wps) * 10.0
    elif 3.5 < wps <= 4.3:
        pace_pts = 13.0 - (wps - 3.5) * 8.0
    elif 1.2 <= wps < 1.7:
        pace_pts = max(3.0, 8.0 - (1.7 - wps) * 10.0)
    else:
        pace_pts = 2.0

    # Measure internal silence ratio (gaps > 0.8s)
    dead_time = 0.0
    for i in range(len(words) - 1):
        gap = float(words[i + 1]["start"]) - float(words[i]["end"])
        if gap > 0.8:
            dead_time += gap
    silence_ratio = min(1.0, dead_time / max(duration, 1.0))
    density_pts = max(0.0, 7.0 * (1.0 - silence_ratio * 2.5))

    return round(max(0.0, min(20.0, pace_pts + density_pts)), 2)


def _score_clean_ending(last_sentence: SentenceUnit, all_sentences: list[SentenceUnit]) -> float:
    """Score standalone clean ending / punchline completeness (0-15)."""
    score = 5.0
    if last_sentence.ended_with_punct:
        score += 5.0
        if last_sentence.text.endswith(("!", "?", "।")):
            score += 1.5
    else:
        score += 2.0

    last_tokens = [_normalize_token(w) for w in last_sentence.text.split()]
    last_tokens = [t for t in last_tokens if t]
    if last_tokens and last_tokens[-1] in TRAILING_FILLERS:
        score -= 5.0

    # Reward crisp closing punchlines (3-16 words)
    if 3 <= len(last_tokens) <= 16:
        score += 2.5
    elif len(last_tokens) < 2:
        score -= 2.0

    # Bonus if clip ends with motivational resonance keyword
    if any(t in MOTIVATION_TRIGGERS for t in last_tokens[-6:]):
        score += 1.5

    # Ensure multiple sentences form a complete mini-story/idea
    if len(all_sentences) >= 3:
        score += 1.0

    return round(max(0.0, min(15.0, score)), 2)


def _build_title_and_hook(sentences: list[SentenceUnit], video_title: str) -> tuple[str, str]:
    """Generate a clean readable Hinglish/English title and hook line without any cloud LLM."""
    from core.captions import transliterate_to_hinglish

    hook_raw = sentences[0].text.strip()
    hook_clean = re.sub(r"\s+", " ", transliterate_to_hinglish(hook_raw)).strip()
    hook_words = hook_clean.split()

    if len(hook_words) <= 10:
        title = hook_clean.rstrip("।.,;:")
    else:
        title = " ".join(hook_words[:9]).rstrip("।.,;:") + "..."

    if len(title) < 8:
        clean_vt = transliterate_to_hinglish(video_title[:55].strip())
        title = f"{clean_vt} — Key Lesson"

    # Keep title tidy and crisp
    if len(title) > 72:
        title = title[:69].rsplit(" ", 1)[0].rstrip(".,;:") + "..."

    return title, hook_clean[:180]


def _build_hashtags(full_text: str, channel_name: str, extra_keywords: list[str]) -> list[str]:
    """Derive relevant Hindi/English motivational hashtags from matched keywords."""
    tags: list[str] = ["#Motivation", "#HindiMotivation"]
    seen = {t.lower() for t in tags}

    all_tokens = [_normalize_token(w) for w in full_text.split()] + [_normalize_token(k) for k in extra_keywords]
    for tok in all_tokens:
        tag = HASHTAG_KEYWORD_MAP.get(tok)
        if tag and tag.lower() not in seen:
            tags.append(tag)
            seen.add(tag.lower())
        if len(tags) >= 6:
            break

    defaults = ["#SelfImprovement", "#SuccessMindset", "#Shorts", "#Reels"]
    for tag in defaults:
        if len(tags) >= 7:
            break
        if tag.lower() not in seen:
            tags.append(tag)
            seen.add(tag.lower())

    return tags


def _try_ollama_rerank(
    candidates: list[ViralClip],
    video_title: str,
    settings: Settings,
) -> list[ViralClip]:
    """Optional zero-cost local Ollama re-ranking & title polish. Silently falls back."""
    if not settings.use_ollama or not candidates:
        return candidates

    try:
        import requests
    except ImportError:
        logger.debug("requests not installed; skipping optional Ollama enhancement.")
        return candidates

    tags_url = f"{settings.ollama_base_url}/api/tags"
    try:
        ping = requests.get(tags_url, timeout=2.0)
        if ping.status_code != 200:
            return candidates
    except Exception:
        logger.debug("Ollama not reachable at %s; using built-in local scorer.", settings.ollama_base_url)
        return candidates

    top_pool = candidates[:15]
    compact_items = [
        {
            "idx": i,
            "local_score": c.score,
            "duration": round(c.duration, 1),
            "text": " ".join(w["word"] for w in c.words)[:480],
        }
        for i, c in enumerate(top_pool)
    ]

    prompt = (
        "You are an expert short-form viral video editor for Hindi/Hinglish/English motivation reels. "
        f"Source video: {video_title}\n"
        "Rank the strongest standalone viral clips from these candidates and write punchy short titles (max 8 words) "
        "and a 1-line hook for each. Return ONLY a JSON object with key 'rankings' containing a list of objects: "
        '[{"idx": int, "bonus": float (-10 to 15), "title": str, "hook": str}].\n\n'
        f"Candidates:\n{json.dumps(compact_items, ensure_ascii=False)}"
    )

    try:
        resp = requests.post(
            f"{settings.ollama_base_url}/api/generate",
            json={
                "model": settings.ollama_model,
                "prompt": prompt,
                "stream": False,
                "format": "json",
            },
            timeout=45.0,
        )
        if resp.status_code != 200:
            return candidates
        payload = resp.json()
        raw_text = str(payload.get("response") or "").strip()
        parsed = json.loads(raw_text)
        rankings = parsed.get("rankings") or []
        if not isinstance(rankings, list):
            return candidates

        updated = 0
        for item in rankings:
            if not isinstance(item, dict):
                continue
            idx = item.get("idx")
            if not isinstance(idx, int) or idx < 0 or idx >= len(top_pool):
                continue
            clip = top_pool[idx]
            try:
                bonus = float(item.get("bonus") or 0.0)
            except (TypeError, ValueError):
                bonus = 0.0
            bonus = max(-10.0, min(15.0, bonus))
            clip.score = round(max(0.0, min(100.0, clip.score + bonus)), 1)
            new_title = str(item.get("title") or "").strip()
            new_hook = str(item.get("hook") or "").strip()
            if 4 <= len(new_title) <= 80:
                clip.title = new_title
            if 6 <= len(new_hook) <= 180:
                clip.hook_line = new_hook
            clip.scorer_source = f"local+ollama:{settings.ollama_model}"
            updated += 1

        if updated:
            logger.info("Ollama (%s) enhanced %d candidate clips locally.", settings.ollama_model, updated)
            candidates.sort(key=lambda c: c.score, reverse=True)
    except Exception as exc:
        logger.debug("Ollama enhancement failed silently (%s); keeping local scores.", exc)

    return candidates


def _select_non_overlapping(candidates: list[ViralClip], count: int, min_gap_sec: float = 0.5) -> list[ViralClip]:
    """Greedily pick highest-scoring clips with zero overlap."""
    selected: list[ViralClip] = []
    for cand in candidates:
        overlaps = any(
            not (cand.end + min_gap_sec <= chosen.start or cand.start >= chosen.end + min_gap_sec)
            for chosen in selected
        )
        if overlaps:
            continue
        selected.append(cand)
        if len(selected) >= count:
            break

    # Assign final ranks by score order
    for rank, clip in enumerate(selected, start=1):
        clip.rank = rank
    return selected


def find_viral_clips(
    words: list[dict[str, Any]],
    video_title: str,
    channel_name: str,
    source_url: str,
    settings: Settings,
    audio_wav_path: Path | None = None,
    clip_count: int | None = None,
    min_seconds: int | None = None,
    max_seconds: int | None = None,
) -> list[ViralClip]:
    """Detect non-overlapping viral moments purely locally (0-100 score)."""
    target_count = clip_count if clip_count is not None else settings.clips_per_video
    min_sec = float(min_seconds if min_seconds is not None else settings.clip_min_seconds)
    max_sec = float(max_seconds if max_seconds is not None else settings.clip_max_seconds)
    if max_sec <= min_sec:
        max_sec = min_sec + 15.0

    sentences = segment_into_sentences(words)
    if not sentences:
        logger.warning("No sentences could be segmented from transcript.")
        return []

    energy_profile = load_audio_energy_profile(audio_wav_path)
    if energy_profile is not None:
        logger.info("Loaded audio energy profile (median=%.4f, p90=%.4f)", energy_profile.median_rms, energy_profile.p90_rms)
    else:
        logger.info("Audio energy profile unavailable; scoring uses neutral energy baseline (15/30).")

    candidates: list[ViralClip] = []
    credit_line = f"{channel_name} | {source_url}"
    n_sentences = len(sentences)

    # Slide over sentence start indices and build valid duration windows
    for i in range(n_sentences):
        win_start = sentences[i].start
        best_for_start: ViralClip | None = None

        for j in range(i, n_sentences):
            win_end = sentences[j].end
            duration = win_end - win_start
            if duration < min_sec:
                continue
            if duration > max_sec:
                break

            window_sents = sentences[i : j + 1]
            window_words = [w for s in window_sents for w in s.words]
            if len(window_words) < 15:
                continue

            hook_s, hook_kws = _score_hook_strength(window_sents)
            energy_s = _score_audio_energy(win_start, win_end, energy_profile)
            pacing_s = _score_pacing_and_density(window_words, duration)
            ending_s = _score_clean_ending(window_sents[-1], window_sents)
            total_s = round(max(0.0, min(100.0, hook_s + energy_s + pacing_s + ending_s)), 1)

            if best_for_start is None or total_s > best_for_start.score:
                title, hook_line = _build_title_and_hook(window_sents, video_title)
                full_text = " ".join(s.text for s in window_sents)
                description = full_text[:160].rstrip() + ("..." if len(full_text) > 160 else "")
                hashtags = _build_hashtags(full_text, channel_name, hook_kws)
                best_for_start = ViralClip(
                    rank=0,
                    start=round(win_start, 3),
                    end=round(win_end, 3),
                    duration=round(duration, 2),
                    score=total_s,
                    hook_score=hook_s,
                    energy_score=energy_s,
                    pacing_score=pacing_s,
                    ending_score=ending_s,
                    title=title,
                    hook_line=hook_line,
                    description=description,
                    hashtags=hashtags,
                    credit=credit_line,
                    words=window_words,
                )

        if best_for_start is not None:
            candidates.append(best_for_start)

    # Fallback: if a very short transcript had no exact window, relax min_sec slightly
    if not candidates and sentences:
        total_dur = sentences[-1].end - sentences[0].start
        if total_dur >= 10.0:
            all_words = [w for s in sentences for w in s.words]
            hook_s, hook_kws = _score_hook_strength(sentences)
            energy_s = _score_audio_energy(sentences[0].start, sentences[-1].end, energy_profile)
            pacing_s = _score_pacing_and_density(all_words, total_dur)
            ending_s = _score_clean_ending(sentences[-1], sentences)
            total_s = round(hook_s + energy_s + pacing_s + ending_s, 1)
            title, hook_line = _build_title_and_hook(sentences, video_title)
            full_text = " ".join(s.text for s in sentences)
            candidates.append(
                ViralClip(
                    rank=1,
                    start=round(sentences[0].start, 3),
                    end=round(sentences[-1].end, 3),
                    duration=round(total_dur, 2),
                    score=total_s,
                    hook_score=hook_s,
                    energy_score=energy_s,
                    pacing_score=pacing_s,
                    ending_score=ending_s,
                    title=title,
                    hook_line=hook_line,
                    description=full_text[:160],
                    hashtags=_build_hashtags(full_text, channel_name, hook_kws),
                    credit=credit_line,
                    words=all_words,
                )
            )

    candidates.sort(key=lambda c: c.score, reverse=True)

    # Pre-filter diverse top pool before optional Ollama call
    pre_diverse = _select_non_overlapping(candidates, count=max(target_count * 3, 15))
    if settings.use_ollama:
        pre_diverse = _try_ollama_rerank(pre_diverse, video_title, settings)

    final_clips = _select_non_overlapping(pre_diverse, count=target_count)
    logger.info(
        "Scored %d candidate windows -> selected %d non-overlapping viral clips.",
        len(candidates),
        len(final_clips),
    )
    return final_clips
