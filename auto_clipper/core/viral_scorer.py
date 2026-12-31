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
    "dopamine", "burnout", "resilience", "anxiety", "overthinking", "procrastination",
    "accountability", "purpose", "ego", "gratitude", "solitude", "ambition", "potential",
    "sacrifice", "momentum", "neuroscience", "psychology", "trauma", "clarity", "patience",
}

STRONG_ENGLISH_HOOK_PHRASES: tuple[str, ...] = (
    "most people", "nobody tells you", "nobody talks about", "the hardest truth",
    "the real reason", "the biggest mistake", "the secret to", "stop doing",
    "if you want to", "if you're struggling", "if you feel lost", "here's what",
    "here is what", "you don't need", "don't ever", "change your life",
    "what separates", "when you realize", "before you quit", "listen carefully",
    "ask yourself", "the truth is", "one thing", "three things", "five things",
)

PODCAST_INTRO_AD_PENALTIES: tuple[str, ...] = (
    "welcome back", "in this episode", "before we start", "before we begin",
    "today's sponsor", "brought to you by", "sponsored by", "use code",
    "discount code", "link in the description", "link in bio", "subscribe to",
    "thanks for having me", "thank you so much for coming", "my guest today",
    "free trial", "check out our", "sign up at", "follow me on",
)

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

    # Strong English motivational podcast hook phrases
    if any(phrase in opening_lower for phrase in STRONG_ENGLISH_HOOK_PHRASES):
        score += 6.0

    # Penalize weak conversational openers
    if any(opening_lower.startswith(opener) for opener in WEAK_OPENERS):
        score -= 5.0

    # Heavily penalize podcast intros, guest welcomes, and sponsor/ad reads
    if any(bad in opening_lower for bad in PODCAST_INTRO_AD_PENALTIES):
        score -= 14.0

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


_MILD_SLANG_RE = re.compile(r"\b(sala|saala|saali|sali|bakwas|bewakoof|ullu|kamina|kamine|harami|bkl|mc|bc|wtf|shit|damn|fuck\w*)\b", re.IGNORECASE)
_NOISE_TITLE_RE = re.compile(
    r"(\|\s*part\s*\d+|part\s*\d+|\(202\d\)|\[202\d\]|\b202\d\b|best motivational speech|motivation video|"
    r"motivational speech in hindi|watch this everyday|full video|official|hd|4k|#\w+)",
    re.IGNORECASE,
)


def _scrub_clean_text(text: str) -> str:
    cleaned = _MILD_SLANG_RE.sub("", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" |—-.,;:")
    return cleaned


_DANGLING_END_WORDS = {
    "a", "an", "the", "and", "or", "but", "to", "of", "in", "on", "at", "by", "for", "with",
    "from", "as", "is", "are", "was", "were", "be", "get", "got", "how", "why", "what", "when",
    "never", "always", "your", "my", "our", "his", "her", "their", "this", "that", "very", "just", "not",
}


def _clean_smart_title_case(text: str) -> str:
    """Title-case text while preserving natural apostrophe contractions/possessives ('s, 't, 're)."""
    titled = text.title()
    return re.sub(r"'([A-Z])\b", lambda m: f"'{m.group(1).lower()}", titled)


def _strip_dangling_tail(text: str) -> str:
    """Remove trailing prepositions/verbs left behind after character-limit truncation."""
    words = (text or "").split()
    while len(words) > 3 and words[-1].lower().strip(".,;:|&") in _DANGLING_END_WORDS:
        words.pop()
    return " ".join(words).rstrip(" |—-,&")


def _extract_speaker_and_topic(video_title: str, channel_name: str = "") -> tuple[str, str]:
    """Extract clean English speaker name and core topic from a source video title."""
    from core.captions import transliterate_to_hinglish

    raw_vt = (video_title or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    vt = _scrub_clean_text(transliterate_to_hinglish(raw_vt))
    # Drop trailing noise phrases & emojis while preserving straight apostrophes
    vt = re.sub(r"[^\x20-\x7E]+", " ", vt)
    vt = _NOISE_TITLE_RE.sub(" ", vt)
    parts = [p.strip(" |—-:") for p in re.split(r"[|—\-:]+", vt) if len(p.strip(" |—-:")) >= 3]
    topic = parts[0] if parts else _scrub_clean_text(channel_name) or "Daily Mindset"
    speaker = ""
    if len(parts) >= 2:
        for p in parts[1:]:
            if 2 <= len(p.split()) <= 4 and not re.search(r"\b(hindi|english|speech|video|life|change)\b", p, re.IGNORECASE):
                speaker = p
                break
    if not speaker and channel_name:
        ch_raw = (channel_name or "").replace("’", "'").replace("‘", "'")
        ch = re.sub(r"[^\x20-\x7E]+", " ", transliterate_to_hinglish(ch_raw)).strip()
        ch = re.sub(r"\b(official|clips|motivation|podcast|shows|channel|tv|hindi)\b", "", ch, flags=re.IGNORECASE).strip(" |—-:")
        if 1 <= len(ch.split()) <= 4:
            speaker = ch
    topic = re.sub(r"\s+", " ", topic).strip()
    if len(topic) > 48:
        topic = topic[:45].rsplit(" ", 1)[0].strip()
    topic = _strip_dangling_tail(topic)
    return (
        _clean_smart_title_case(speaker) if speaker else "",
        _clean_smart_title_case(topic) if topic else "Daily Mindset",
    )


_ENGLISH_HOOK_TEMPLATES = (
    "Never Quit on Your Dreams",
    "The Mindset Shift That Changes Everything",
    "Discipline Beats Motivation Every Day",
    "This Harsh Truth Will Wake You Up",
    "Stay Focused When Nobody Believes in You",
    "Build Your Future One Hard Day at a Time",
    "One Rule That Separates Winners From Everyone",
    "Stop Making Excuses & Take Action Now",
)


def _pick_english_hook_phrase(full_text: str, seed_text: str) -> str:
    """Pick a punchy 100% English motivational title hook matching transcript theme."""
    low = (full_text or "").lower()
    if any(w in low for w in ("fail", "failure", "haar", "mistake", "galti")):
        return "Why Failure Is Your Greatest Teacher"
    if any(w in low for w in ("money", "paisa", "rich", "billion", "wealth")):
        return "The Truth About Money & Hard Work"
    if any(w in low for w in ("fear", "dar", "afraid", "scared")):
        return "How to Kill Fear & Take Control"
    if any(w in low for w in ("alone", "akela", "lonely", "nobody")):
        return "Walk Alone & Become Unstoppable"
    if any(w in low for w in ("focus", "dhyan", "distract", "habit", "aadat")):
        return "Master Focus & Change Your Life"
    if any(w in low for w in ("discipline", "consistency", "mehnat", "hard work")):
        return "Discipline Beats Motivation Every Day"
    if any(w in low for w in ("pressure", "pain", "dard", "stress", "challenge")):
        return "Stay Strong Under Constant Pressure"
    if any(w in low for w in ("impossible", "asambhav", "dream", "sapna", "sapne")):
        return "Nothing Is Impossible With This Mindset"
    if any(w in low for w in ("success", "safalta", "kamyabi", "win", "jeet")):
        return "The Real Secret Behind Success"
    idx = sum(ord(c) for c in (seed_text or "mindset")) % len(_ENGLISH_HOOK_TEMPLATES)
    return _ENGLISH_HOOK_TEMPLATES[idx]


def _build_title_and_hook(sentences: list[SentenceUnit], video_title: str) -> tuple[str, str]:
    """Generate a clean 100% English YouTube title extension & readable hook line (zero API keys)."""
    from core.captions import transliterate_to_hinglish

    full_text = " ".join(s.text for s in sentences)
    hook_raw = sentences[0].text.strip()
    hook_clean = _scrub_clean_text(transliterate_to_hinglish(hook_raw))
    speaker, topic = _extract_speaker_and_topic(video_title)

    # Prefer natural English topic extension derived directly from the source video title
    eng_hook = _pick_english_hook_phrase(full_text, video_title + hook_clean)
    if topic and len(topic) >= 6 and topic.lower() not in ("daily mindset", "motivation"):
        # Blend source video's clean title extension with speaker credit
        candidate = f"{topic} | {speaker}" if speaker and speaker.lower() not in topic.lower() else f"{eng_hook} | {topic}"
    elif speaker:
        candidate = f"{eng_hook} | {speaker}"
    else:
        candidate = eng_hook

    # Ensure crisp English ASCII title with Shorts hashtag
    candidate = re.sub(r"[^\x20-\x7E]+", " ", candidate)
    candidate = re.sub(r"\s+", " ", candidate).strip(" |—-,")
    if len(candidate) > 74:
        candidate = candidate[:71].rsplit(" ", 1)[0].rstrip(" |—-,")

    title = f"{candidate} #shorts #motivation"
    if len(title) > 98:
        title = title[:95].rsplit(" ", 1)[0]

    # Hook line stays clean (English/Hinglish quote summary without slang)
    if not hook_clean:
        hook_clean = eng_hook
    return title, hook_clean[:180]


def _build_hashtags(full_text: str, channel_name: str, extra_keywords: list[str]) -> list[str]:
    """Derive 100% English motivational hashtags for YouTube Shorts discovery."""
    tags: list[str] = ["#shorts", "#motivation", "#mindset", "#RealMindsetWithMe"]
    seen = {t.lower() for t in tags}

    all_tokens = [_normalize_token(w) for w in full_text.split()] + [_normalize_token(k) for k in extra_keywords]
    for tok in all_tokens:
        tag = HASHTAG_KEYWORD_MAP.get(tok)
        if tag and tag.lower() not in seen and "hindi" not in tag.lower():
            tags.append(tag)
            seen.add(tag.lower())
        if len(tags) >= 7:
            break

    defaults = ["#discipline", "#success", "#selfimprovement", "#inspiration", "#motivational"]
    for tag in defaults:
        if len(tags) >= 9:
            break
        if tag.lower() not in seen:
            tags.append(tag)
            seen.add(tag.lower())

    return tags


def build_youtube_english_metadata(
    clip: ViralClip,
    video_title: str,
    channel_name: str,
    source_url: str,
    subscribe_handle: str = "@RealMindsetWithMe",
) -> dict[str, Any]:
    """Build complete 100% English YouTube Shorts metadata (title, description, tags, hashtags)."""
    from core.captions import transliterate_to_hinglish

    speaker, topic = _extract_speaker_and_topic(video_title, channel_name)
    full_text = " ".join(str(w.get("word", "")) for w in clip.words)
    eng_hook = _pick_english_hook_phrase(full_text, video_title)

    # Build UNIQUE punchy English title per clip (using clip theme hook + speaker + source topic)
    speaker_disp = speaker if speaker else (topic if len(topic) <= 24 else "Mindset")
    if clip.rank <= 1 and topic and len(topic) >= 6:
        base_title = f"{topic} | {speaker}" if speaker and speaker.lower() not in topic.lower() else f"{eng_hook} | {topic}"
    else:
        # Rotate unique hook templates per clip rank so multi-clip batches never duplicate titles
        alt_hook = _pick_english_hook_phrase(full_text, f"{video_title}:{clip.rank}:{int(clip.start)}")
        if alt_hook == eng_hook and clip.rank > 1:
            alt_hook = _ENGLISH_HOOK_TEMPLATES[(clip.rank + int(clip.start)) % len(_ENGLISH_HOOK_TEMPLATES)]
        base_title = f"{alt_hook} | {speaker_disp}"

    title = base_title.replace("’", "'").replace("‘", "'")
    title = re.sub(r"[^\x20-\x7E]+", " ", transliterate_to_hinglish(title)).strip()
    title = _scrub_clean_text(title)
    left, sep, right = title.partition(" | ")
    if len(title) > 74:
        max_left = max(24, 71 - len(sep) - len(right)) if sep else 71
        if len(left) > max_left:
            if len(eng_hook) <= max_left:
                left = eng_hook
            else:
                left = left[:max_left].rsplit(" ", 1)[0]
    left = _strip_dangling_tail(left)
    _dangling_re = re.compile(
        r"\s+\b(?:to|for|of|in|on|at|with|and|or|from|into|by|that|which|find|stop|get|be|make|become|your|my|the|a|an)\s*$",
        re.IGNORECASE,
    )
    for _ in range(3):
        cleaned_left = _dangling_re.sub("", left).strip()
        if cleaned_left == left:
            break
        left = cleaned_left
    if len(left) < 12 and eng_hook:
        left = eng_hook
    title = f"{left}{sep}{right}" if sep and right else left
    title = f"{title} #shorts #motivation"
    if len(title) > 98:
        title = title[:95].rsplit(" ", 1)[0]

    hashtags = [h for h in clip.hashtags if h.startswith("#") and h.isascii()]
    for req in ("#shorts", "#motivation", "#mindset", "#discipline", "#success", "#RealMindsetWithMe"):
        if req.lower() not in {x.lower() for x in hashtags}:
            hashtags.append(req)
    hashtags_line = " ".join(hashtags[:10])

    # Build clean 100% English YouTube description
    speaker_line = f"Featured insight inspired by {speaker}." if speaker else f"Powerful mindset takeaway on {topic}."
    clean_credit = re.sub(r"[^\x20-\x7E]+", " ", transliterate_to_hinglish(channel_name or "Original Creator")).strip()
    description = (
        f"{eng_hook}.\n\n"
        f"{speaker_line}\n"
        f"Remember: small daily discipline compounds into extraordinary results. Save this short and rewatch it whenever you need focus.\n\n"
        f"Subscribe to {subscribe_handle} for daily motivation, discipline & mindset shorts.\n\n"
        f"Original Credit: {clean_credit}\n"
        f"Source: {source_url}\n\n"
        f"{hashtags_line}"
    )

    # YouTube tags array (no '#' prefix, <400 total chars)
    raw_tags: list[str] = [
        "shorts",
        "youtubeshorts",
        "motivation",
        "motivational",
        "mindset",
        "discipline",
        "success",
        "selfimprovement",
        "inspiration",
        "realmindsetwithme",
    ]
    if speaker:
        raw_tags.append(speaker.lower())
    if topic:
        for w in re.findall(r"[a-zA-Z]{4,}", topic.lower())[:4]:
            if w not in raw_tags:
                raw_tags.append(w)
    for h in hashtags:
        clean_t = h.lstrip("#").lower()
        if clean_t and clean_t not in raw_tags:
            raw_tags.append(clean_t)

    return {
        "title": title,
        "description": description,
        "tags": raw_tags[:18],
        "hashtags": hashtags[:10],
        "visibility": "public",
    }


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
