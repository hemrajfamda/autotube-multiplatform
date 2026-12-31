"""Editorial mixed-scale kinetic typography .ass caption generator (Hinglish/English).

Matches the stacked modern reel caption aesthetic:
  - Template A: Small bold white sans lead nestled tightly above a HUGE bold white hero word
  - Template B: 3-tier asymmetric stack (small top-left, HUGE center hero, small bottom-right)
  - Template C: Mixed-font color-pop stack (white sans -> italic sans -> LARGE crimson RED italic serif)

All Devanagari text is automatically transliterated to clean, readable Hinglish (Roman script).
No harsh black outlines — uses a soft blurred shadow layer for floating editorial readability.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from config import Settings

logger = logging.getLogger("auto_clipper.captions")

_PUNCT_BREAK = (".", "!", "?", "।", "॥", "…")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")

# Exact Hinglish/English spellings for common Hindi podcast & motivation words
_HINGLISH_LEXICON: dict[str, str] = {
    # Connectors & common words
    "मैं": "main", "मैंने": "maine", "मेरा": "mera", "मेरी": "meri", "मेरे": "mere",
    "हम": "hum", "हमारा": "hamara", "हमारी": "hamari", "हमारे": "humare",
    "तुम": "tum", "तुम्हारा": "tumhara", "तुम्हारी": "tumhari", "तुम्हारे": "tumhare",
    "आप": "aap", "आपका": "aapka", "आपकी": "aapki", "आपके": "aapke",
    "वो": "woh", "वह": "woh", "यह": "yeh", "ये": "ye", "वे": "we",
    "इस": "is", "उस": "us", "इन": "in", "उन": "un", "इसका": "iska", "उसका": "uska",
    "है": "hai", "हैं": "hain", "था": "tha", "थी": "thi", "थे": "the", "हूँ": "hoon", "हूं": "hoon",
    "हो": "ho", "होगा": "hoga", "होगी": "hogi", "होंगे": "honge", "होता": "hota", "होती": "hoti", "होते": "hote",
    "कर": "kar", "करना": "karna", "करनी": "karni", "करने": "karne", "करो": "karo",
    "करता": "karta", "करती": "karti", "करते": "karte", "किया": "kiya", "की": "ki", "के": "ke", "का": "ka",
    "को": "ko", "में": "mein", "से": "se", "पर": "par", "पे": "pe", "ने": "ne",
    "और": "aur", "या": "ya", "तो": "toh", "भी": "bhi", "ही": "hi", "नहीं": "nahi", "नही": "nahi", "ना": "na",
    "अगर": "agar", "जब": "jab", "तब": "tab", "फिर": "phir", "लेकिन": "lekin", "मगर": "magar",
    "क्यों": "kyun", "क्योंकि": "kyunki", "कैसे": "kaise", "क्या": "kya", "कब": "kab", "कौन": "kaun", "कहाँ": "kahan",
    "यहाँ": "yahan", "वहाँ": "wahan", "जहाँ": "jahan", "अब": "ab", "अभी": "abhi", "आज": "aaj", "कल": "kal",
    "एक": "ek", "दो": "do", "तीन": "teen", "चार": "char", "पाँच": "paanch", "पांच": "paanch", "दस": "das",
    "सब": "sab", "सभी": "sabhi", "कुछ": "kuch", "कोई": "koi", "बहुत": "bahut", "ज़्यादा": "zyada", "ज्यादा": "zyada",
    "कम": "kam", "सिर्फ": "sirf", "सिर्फ़": "sirf", "बस": "bas", "बिल्कुल": "bilkul", "हमेशा": "hamesha",
    "कभी": "kabhi", "सबसे": "sabse", "मतलब": "matlab", "साथ": "saath", "लिए": "liye", "लिये": "liye",
    "तरह": "tarah", "वजह": "wajah", "चीज़": "cheez", "चीज": "cheez", "चीज़ें": "cheezein", "बात": "baat", "बातें": "baatein",
    "रहा": "raha", "रही": "rahi", "रहे": "rahe", "गया": "gaya", "गई": "gayi", "गए": "gaye",
    "आता": "aata", "आती": "aati", "आते": "aate", "आया": "aaya", "जाता": "jaata", "जाती": "jaati", "जाते": "jaate",
    "जाना": "jaana", "आना": "aana", "देना": "dena", "लेना": "lena", "बनाना": "banana", "बनता": "banta", "बनना": "banna",
    "सकता": "sakta", "सकती": "sakti", "सकते": "sakte", "चाहिए": "chahiye", "पड़ता": "padta", "पड़ती": "padti",
    "लगता": "lagta", "लगती": "lagti", "मिला": "mila", "मिलता": "milta", "मिलती": "milti",
    "अच्छा": "accha", "अच्छी": "acchi", "अच्छे": "acche", "बुरा": "bura", "बड़ा": "bada", "बड़ी": "badi", "बड़े": "bade",
    "छोटा": "chhota", "छोटी": "chhoti", "छोटे": "chhote", "नया": "naya", "नई": "nayi", "पुराना": "purana",
    "खुद": "khud", "अपना": "apna", "अपनी": "apni", "अपने": "apne", "लोग": "log", "लोगों": "logon", "आदमी": "aadmi",
    "इंसान": "insaan", "दुनिया": "duniya", "देश": "desh", "घर": "ghar", "काम": "kaam", "नाम": "naam",
    "पैसा": "paisa", "पैसे": "paise", "समय": "samay", "वक़्त": "waqt", "वक्त": "waqt", "दिन": "din", "रात": "raat",
    "साल": "saal", "बार": "baar", "पहले": "pehle", "बाद": "baad", "अंदर": "andar", "बाहर": "bahar", "ऊपर": "upar", "नीचे": "neeche",
    # Motivation / podcast vocabulary
    "जिंदगी": "zindagi", "ज़िंदगी": "zindagi", "ज़िन्दगी": "zindagi", "जीवन": "jeevan",
    "सफलता": "safalta", "कामयाबी": "kamyabi", "कामयाब": "kamyab", "सफल": "safal",
    "मेहनत": "mehnat", "संघर्ष": "sangharsh", "कोशिश": "koshish", "आदत": "aadat", "आदतें": "aadatein",
    "सोच": "soch", "दिमाग": "dimag", "मन": "man", "दिल": "dil", "ध्यान": "dhyan",
    "लक्ष्य": "lakshya", "सपना": "sapna", "सपने": "sapne", "जीत": "jeet", "हार": "haar", "डर": "dar",
    "हिम्मत": "himmat", "ताकत": "taqat", "भरोसा": "bharosa", "विश्वास": "vishwas", "इज़्ज़त": "izzat", "इज्जत": "izzat",
    "असली": "asli", "सच": "sach", "सच्चाई": "sachai", "राज़": "raaz", "गलती": "galti", "फर्क": "fark", "फ़र्क": "fark",
    "रास्ता": "raasta", "मंज़िल": "manzil", "कहानी": "kahani", "अकेला": "akela", "अकेले": "akele",
    "जुनून": "junoon", "दर्द": "dard", "खुशी": "khushi", "बदल": "badal", "बदलो": "badlo", "बदलना": "badalna",
    "सुनो": "suno", "देखो": "dekho", "समझो": "samjho", "याद": "yaad", "रखो": "rakho", "रुको": "ruko", "उठो": "utho",
    "अर्जुन": "Arjun", "कृष्ण": "Krishna", "महाभारत": "Mahabharat", "भगवान": "Bhagwan", "गीता": "Gita",
    # Common English loanwords written in Devanagari by YouTube hi-orig captions
    "स्पेशली": "specially", "स्पेशल": "special", "टाइप": "type", "फोकस": "focus", "माइंडसेट": "mindset",
    "डिसिप्लिन": "discipline", "कंसिस्टेंसी": "consistency", "मोटिवेशन": "motivation", "मोटिवेशनल": "motivational",
    "लाइफ": "life", "लाइफ़": "life", "सक्सेस": "success", "फेलियर": "failure", "फेल": "fail",
    "बिजनेस": "business", "करियर": "career", "एनर्जी": "energy", "पावर": "power", "पावरफुल": "powerful",
    "कॉन्फिडेंस": "confidence", "प्रॉब्लम": "problem", "रिजल्ट": "result", "टैलेंट": "talent",
    "पॉडकास्ट": "podcast", "वीडियो": "video", "स्टोरी": "story", "पॉइंट": "point", "फैक्ट": "fact",
    "लेवल": "level", "रूटीन": "routine", "हैबिट": "habit", "गोल": "goal", "ड्रीम": "dream",
    "माइंड": "mind", "ब्रेन": "brain", "टाइम": "time", "मनी": "money", "फियर": "fear",
    "ग्रोथ": "growth", "चेंज": "change", "कंट्रोल": "control", "हार्ड": "hard", "वर्क": "work",
    "रिस्पेक्ट": "respect", "अलोन": "alone", "पीपल": "people", "पर्सन": "person", "वर्ल्ड": "world",
    "ट्रुथ": "truth", "सीक्रेट": "secret", "मिस्टेक": "mistake", "रूल": "rule", "गेम": "game",
    "सिस्टम": "system", "स्टार्ट": "start", "स्टॉप": "stop", "नेवर": "never", "ऑलवेज": "always",
    "रियल": "real", "राइट": "right", "रॉन्ग": "wrong", "बिग": "big", "बेस्ट": "best", "फर्स्ट": "first",
    "सेम": "same", "डिफरेंट": "different", "इम्पोर्टेन्ट": "important", "एक्चुअली": "actually",
    "बेसिकली": "basically", "डेफिनेटली": "definitely", "सिम्पल": "simple", "सीरियस": "serious",
    "फ्यूचर": "future", "पास्ट": "past", "प्रेजेंट": "present", "मोमेंट": "moment", "आइडिया": "idea",
    "जर्नी": "journey", "विनर": "winner", "लूज़र": "loser", "किंग": "king", "वारियर": "warrior",
    "हीरो": "hero", "सेलिब्रिटी": "celebrity", "एक्टर": "actor", "इंटरव्यू": "interview", "स्पीच": "speech",
    "कंपनी": "company", "कंटेंट": "content", "फिगर": "figure", "लर्न": "learn", "लर्निंग": "learning",
    "पेन": "pain", "गैन": "gain", "एटीट्यूड": "attitude", "ईगो": "ego", "पेशेंस": "patience",
}

_DEV_CONSONANTS: dict[str, str] = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    "ड़": "d", "ढ़": "dh", "ळ": "l",
}
_DEV_NUKTA_MAP: dict[str, str] = {
    "क": "q", "ख": "kh", "ग": "gh", "ज": "z", "ड": "r", "ढ": "rh", "फ": "f",
}
_DEV_VOWELS: dict[str, str] = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo",
    "ऋ": "ri", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o", "ॲ": "ae",
}
_DEV_MATRAS: dict[str, str] = {
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u",
    "ृ": "ri", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o", "ॅ": "ae",
}

# Power/emotional keywords that trigger the crimson RED italic serif hero treatment (Image 3 style)
_HERO_POWER_WORDS = {
    "never", "stop", "truth", "secret", "mistake", "power", "focus", "discipline", "mindset",
    "success", "failure", "fail", "win", "winner", "lose", "life", "zindagi", "time", "waqt",
    "money", "paisa", "fear", "dar", "dream", "dreams", "sapne", "pain", "dard", "alone",
    "respect", "izzat", "love", "hate", "control", "change", "badal", "mehnat", "safalta",
    "kamyabi", "jeet", "haar", "sach", "raaz", "galti", "fark", "asli", "taqat", "himmat",
    "bharosa", "lakshya", "junoon", "soch", "dimag", "dil", "aadat", "focus", "consistency",
    "company", "million", "billion", "legend", "hero", "king", "warrior", "fire", "aag",
    "tolerant", "different", "people", "future", "regret", "peace", "strength", "energy",
    "confidence", "growth", "freedom", "purpose", "destiny", "passion", "brave", "fearless",
    "impossible", "possible", "believe", "trust", "silence", "action", "effort", "sacrifice",
}

_STOP_CONNECTORS = {
    "a", "an", "the", "to", "of", "in", "on", "at", "by", "for", "and", "or", "is", "are",
    "was", "were", "be", "it", "if", "so", "as", "we", "he", "she", "i", "you", "my", "your",
    "hai", "hain", "ko", "ke", "ki", "ka", "se", "par", "pe", "me", "mein", "aur", "ya", "toh",
    "bhi", "hi", "na", "ye", "yeh", "woh", "vo", "is", "us", "ne", "ek", "kuch", "jab", "tab",
}


def _transliterate_devanagari_word(word: str) -> str:
    """Convert a single Devanagari word to natural Hinglish Roman spelling."""
    if word in _HINGLISH_LEXICON:
        return _HINGLISH_LEXICON[word]

    out: list[str] = []
    n = len(word)
    i = 0
    while i < n:
        ch = word[i]
        nxt = word[i + 1] if i + 1 < n else ""

        if ch in _DEV_VOWELS:
            out.append(_DEV_VOWELS[ch])
            i += 1
            continue

        if ch in _DEV_CONSONANTS:
            base = _DEV_CONSONANTS[ch]
            if nxt == "़":  # nukta modifier
                base = _DEV_NUKTA_MAP.get(ch, base)
                i += 1
                nxt = word[i + 1] if i + 1 < n else ""

            out.append(base)
            if nxt == "्":  # halant suppresses inherent vowel
                i += 2
                continue
            if nxt in _DEV_MATRAS:
                out.append(_DEV_MATRAS[nxt])
                i += 2
                continue
            if nxt in ("ं", "ँ"):
                out.append("an")
                i += 2
                continue
            if nxt == "ः":
                out.append("ah")
                i += 2
                continue

            # Schwa deletion at word end (e.g. कमल -> kamal)
            if i + 1 < n:
                out.append("a")
            i += 1
            continue

        if ch in ("ं", "ँ"):
            out.append("n")
        elif ch == "ः":
            out.append("h")
        elif ch in ("।", "॥"):
            out.append(".")
        elif ch == "़" or ch == "्":
            pass
        elif ord(ch) >= 0x0966 and ord(ch) <= 0x096F:  # Devanagari digits
            out.append(str(ord(ch) - 0x0966))
        elif not _DEVANAGARI_RE.match(ch):
            out.append(ch)
        i += 1

    result = "".join(out)
    # Collapse awkward triple vowels
    result = re.sub(r"([aeiou])\1{2,}", r"\1\1", result)
    return result


def transliterate_to_hinglish(text: str) -> str:
    """Convert any Devanagari characters in text strictly into Hinglish Roman script."""
    if not text or not _DEVANAGARI_RE.search(text):
        return text

    parts = re.split(r"(\s+)", text)
    converted: list[str] = []
    for part in parts:
        if not part or part.isspace() or not _DEVANAGARI_RE.search(part):
            converted.append(part)
            continue
        # Preserve surrounding punctuation
        m = re.match(r"^([^\u0900-\u097F\w]*)(.*?)([^\u0900-\u097F\w]*)$", part)
        if m:
            prefix, core, suffix = m.groups()
            suffix = suffix.replace("।", ".").replace("॥", ".")
            converted.append(f"{prefix}{_transliterate_devanagari_word(core)}{suffix}")
        else:
            converted.append(_transliterate_devanagari_word(part))
    return "".join(converted)


def _format_ass_time(seconds: float) -> str:
    """Format seconds into ASS timestamp H:MM:SS.cc (centiseconds)."""
    s = max(0.0, float(seconds))
    total_cs = int(round(s * 100))
    cs = total_cs % 100
    total_sec = total_cs // 100
    sec = total_sec % 60
    total_min = total_sec // 60
    minute = total_min % 60
    hour = total_min // 60
    return f"{hour}:{minute:02d}:{sec:02d}.{cs:02d}"


def _escape_ass_text(text: str) -> str:
    """Transliterate to Hinglish and escape ASS override control characters."""
    text = transliterate_to_hinglish(text)
    text = text.replace("\\", "\\\\")
    text = text.replace("{", "(").replace("}", ")")
    text = text.replace("।", ".").replace("॥", ".")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _normalize_ass_color(color: str, fallback: str = "&H001E1EFF&") -> str:
    """Ensure color is valid ASS &HAABBGGRR& format."""
    c = (color or "").strip()
    if re.match(r"^&H[0-9A-Fa-f]{8}&$", c):
        return c.upper()
    if re.match(r"^&H[0-9A-Fa-f]{6}$", c):
        return (c + "&").upper()
    if re.match(r"^#[0-9A-Fa-f]{6}$", c):
        rr, gg, bb = c[1:3], c[3:5], c[5:7]
        return f"&H00{bb}{gg}{rr}&".upper()
    return fallback


def group_words_into_chunks(
    words: list[dict[str, Any]],
    words_per_line: int = 3,
    pause_break_sec: float = 0.42,
) -> list[list[dict[str, Any]]]:
    """Group clip words into tight 2-4 word editorial caption lockups."""
    if not words:
        return []

    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    max_words = max(2, min(4, words_per_line))

    for idx, word_item in enumerate(words):
        current.append(word_item)
        token = str(word_item.get("word") or "").strip()
        gap_after = 0.0
        if idx + 1 < len(words):
            gap_after = float(words[idx + 1]["start"]) - float(word_item["end"])

        is_last = idx == len(words) - 1
        should_break = (
            len(current) >= max_words
            or token.endswith(_PUNCT_BREAK)
            or gap_after >= pause_break_sec
            or is_last
        )
        if should_break:
            # Avoid leaving an orphan 1-word connector if we can merge it cleanly
            if len(current) == 1 and chunks and len(chunks[-1]) < 4 and gap_after < 0.6:
                chunks[-1].extend(current)
            else:
                chunks.append(current)
            current = []

    return chunks


def _pick_hero_index(chunk: list[dict[str, Any]]) -> int:
    """Select the strongest non-connector word inside a chunk as the big hero word."""
    best_idx = len(chunk) - 1
    best_score = -1.0
    for i, item in enumerate(chunk):
        raw = re.sub(r"[^a-zA-Z0-9]", "", item["word"]).lower()
        score = len(raw) * 1.2
        if raw in _HERO_POWER_WORDS:
            score += 20.0
        if raw in _STOP_CONNECTORS:
            score -= 10.0
        # Slight preference for middle/ending hero positions (matches ref images)
        if i == len(chunk) - 1:
            score += 2.0
        if score > best_score:
            best_score = score
            best_idx = i
    return best_idx


def _clean_display_word(word: str, lowercase: bool = True) -> str:
    w = word.strip(".,;:!?\"'()[]{}")
    if not w:
        w = word.strip()
    return w.lower() if lowercase else w


def _build_editorial_lines(
    chunk: list[dict[str, Any]],
    chunk_idx: int,
    hero_idx: int,
    sans_font: str,
    serif_font: str,
    red_hex: str,
    white_hex: str,
) -> tuple[str, str, int]:
    """Build (visible_text_markup, shadow_text_markup, template_id) matching reference images.

    Template 0 (Images 1 & 4): small lead above HUGE white bold sans hero
    Template 1 (Image 2): 3-tier asymmetric (top lead, HUGE hero, bottom connector)
    Template 2 (Image 3): white sans -> white italic sans -> LARGE crimson RED italic serif
    """
    hero_clean = re.sub(r"[^a-zA-Z0-9]", "", chunk[hero_idx]["word"]).lower()
    is_power = hero_clean in _HERO_POWER_WORDS

    if is_power or (chunk_idx % 3 == 2 and len(chunk) >= 2):
        template = 2
    elif len(chunk) >= 3 and 0 < hero_idx < len(chunk) - 1:
        template = 1
    else:
        template = 0

    hero_word = _clean_display_word(chunk[hero_idx]["word"], lowercase=True)
    # Keep hero font size balanced so long words never clip outside 1080px width
    hero_len = max(len(hero_word), 3)
    if hero_len <= 5:
        hero_fs = 158
        red_fs = 138
    elif hero_len <= 7:
        hero_fs = 142
        red_fs = 124
    elif hero_len <= 10:
        hero_fs = 118
        red_fs = 104
    else:
        hero_fs = 96
        red_fs = 86

    # Pop-in transition tags for editorial polish
    if template == 2 and len(chunk) >= 2:
        # Image 3 style: white sans / white italic sans / HUGE RED italic Serif
        before_words = [_clean_display_word(w["word"]) for w in chunk[:hero_idx]]
        after_words = [_clean_display_word(w["word"]) for w in chunk[hero_idx + 1 :]]
        top_part = " ".join(before_words).strip()
        tail_part = " ".join(after_words).strip()

        lines_fg: list[str] = []
        lines_sh: list[str] = []
        if top_part:
            tokens_top = top_part.split()
            if len(tokens_top) >= 2:
                line1 = " ".join(tokens_top[:-1])
                line2 = tokens_top[-1]
                lines_fg.append(f"{{\\fn{sans_font}\\fs58\\b1\\i0\\fsp-2\\1c{white_hex}}}{line1}")
                lines_fg.append(f"{{\\fn{sans_font}\\fs64\\b1\\i1\\fsp-2\\1c{white_hex}}}    {line2}")
                lines_sh.append(f"{{\\fn{sans_font}\\fs58\\b1\\i0\\fsp-2}}{line1}")
                lines_sh.append(f"{{\\fn{sans_font}\\fs64\\b1\\i1\\fsp-2}}    {line2}")
            else:
                lines_fg.append(f"{{\\fn{sans_font}\\fs64\\b1\\i1\\fsp-2\\1c{white_hex}}}{top_part}")
                lines_sh.append(f"{{\\fn{sans_font}\\fs64\\b1\\i1\\fsp-2}}{top_part}")

        lines_fg.append(f"{{\\fn{serif_font}\\fs{red_fs}\\b1\\i1\\fsp-1\\1c{red_hex}}}{hero_word}")
        lines_sh.append(f"{{\\fn{serif_font}\\fs{red_fs}\\b1\\i1\\fsp-1}}{hero_word}")

        if tail_part:
            lines_fg.append(f"{{\\fn{sans_font}\\fs52\\b1\\i0\\fsp-2\\1c{white_hex}}}      {tail_part}")
            lines_sh.append(f"{{\\fn{sans_font}\\fs52\\b1\\i0\\fsp-2}}      {tail_part}")

        return r"\N".join(lines_fg), r"\N".join(lines_sh), 2

    if template == 1 and len(chunk) >= 3:
        # Image 2 style: small left lead / HUGE hero / small right tail
        top_part = " ".join(_clean_display_word(w["word"]) for w in chunk[:hero_idx])
        tail_part = " ".join(_clean_display_word(w["word"]) for w in chunk[hero_idx + 1 :])
        fg = (
            f"{{\\fn{sans_font}\\fs54\\b1\\i0\\fsp-2\\1c{white_hex}}}{top_part}          \\N"
            f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\i0\\fsp-4\\1c{white_hex}}}{hero_word}\\N"
            f"{{\\fn{sans_font}\\fs52\\b1\\i0\\fsp-2\\1c{white_hex}}}              {tail_part}"
        )
        sh = (
            f"{{\\fn{sans_font}\\fs54\\b1\\i0\\fsp-2}}{top_part}          \\N"
            f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\i0\\fsp-4}}{hero_word}\\N"
            f"{{\\fn{sans_font}\\fs52\\b1\\i0\\fsp-2}}              {tail_part}"
        )
        return fg, sh, 1

    # Image 1 & 4 style: small tight lead above HUGE bold white sans hero
    others = [_clean_display_word(w["word"]) for idx, w in enumerate(chunk) if idx != hero_idx]
    lead_part = " ".join(others).strip()
    if lead_part:
        # Match Image 4 ("Be more" / "tolerant") clean capitalization on first word occasionally
        if chunk_idx % 2 == 0 and lead_part[0].isascii():
            lead_disp = lead_part[0].upper() + lead_part[1:]
        else:
            lead_disp = lead_part
        fg = (
            f"{{\\fn{sans_font}\\fs58\\b1\\i0\\fsp-2\\1c{white_hex}}}{lead_disp}\\N"
            f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\i0\\fsp-4\\1c{white_hex}}}{hero_word}"
        )
        sh = (
            f"{{\\fn{sans_font}\\fs58\\b1\\i0\\fsp-2}}{lead_disp}\\N"
            f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\i0\\fsp-4}}{hero_word}"
        )
    else:
        fg = f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\i0\\fsp-4\\1c{white_hex}}}{hero_word}"
        sh = f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\i0\\fsp-4}}{hero_word}"
    return fg, sh, 0


def _render_hud_tracker_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
) -> list[str]:
    """STYLE_1 (Images 3 & 4): Giant red condensed NOBODY or sweeping white script 'One advice'."""
    events: list[str] = []
    red_hex = "&H002D1EFF&"  # #FF1E2D
    white_hex = "&H00FFFFFF&"
    center_y = int(round(play_y * 0.49))

    for idx, chunk in enumerate(chunks):
        ev_start = chunk[0]["start"]
        ev_end = (
            min(chunk[-1]["end"] + 0.18, chunks[idx + 1][0]["start"])
            if idx + 1 < len(chunks)
            else chunk[-1]["end"] + 0.28
        )
        if ev_end <= ev_start:
            ev_end = ev_start + 0.22
        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)
        hero_idx = _pick_hero_index(chunk)
        hero_raw = _clean_display_word(chunk[hero_idx]["word"], lowercase=False)
        hero_upper = hero_raw.upper()
        hero_len = max(len(hero_upper), 3)
        others = [_clean_display_word(w["word"], lowercase=True) for j, w in enumerate(chunk) if j != hero_idx]
        other_str = " ".join(others).strip()

        if idx % 3 == 1 and len(chunk) >= 2:
            # Image 4 style: HUGE white calligraphic script + crisp small white sans tucked beside it
            script_word = hero_raw[:1].upper() + hero_raw[1:].lower()
            s_fs = 290 if hero_len <= 5 else (235 if hero_len <= 8 else 185)
            lead_txt = other_str.lower()
            anim = f"{{\\an5\\pos({pos_x},{center_y - 10})\\fad(65,45)\\fscx94\\fscy94\\t(0,95,\\fscx100\\fscy100)}}"
            fg = (
                f"{{\\fnPinyon Script\\fs{s_fs}\\b0\\i0\\1c{white_hex}}}{script_word}"
                f"  {{\\fnMontserrat\\fs52\\b1\\i0\\fsp-1\\1c{white_hex}}}{lead_txt}"
            )
            sh = (
                f"{{\\fnPinyon Script\\fs{s_fs}\\b0\\i0}}{script_word}"
                f"  {{\\fnMontserrat\\fs52\\b1\\i0\\fsp-1}}{lead_txt}"
            )
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{{\\an5\\pos({pos_x},{center_y - 10})\\1c&H000000&\\1a&H55&\\blur16\\fad(65,45)}}{sh}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
        else:
            # Image 3 style: GIANT ultra-condensed #FF1E2D uppercase impact word (NOBODY)
            d_fs = 310 if hero_len <= 6 else (250 if hero_len <= 9 else 195)
            anim = f"{{\\an5\\pos({pos_x},{center_y})\\fad(55,40)\\fscx95\\fscy95\\t(0,90,\\fscx100\\fscy100)}}"
            glow = f"{{\\an5\\pos({pos_x},{center_y})\\1c{red_hex}\\1a&HAA&\\blur20\\fad(55,40)}}"
            main_txt = f"{{\\fnAnton\\fs{d_fs}\\b0\\i0\\fsp2\\1c{red_hex}}}{hero_upper}"
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{glow}{{\\fnAnton\\fs{d_fs}\\b0\\i0\\fsp2}}{hero_upper}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{main_txt}")
            if other_str:
                sub_y = center_y - int(d_fs * 0.44)
                sub_txt = f"{{\\fnMontserrat\\fs46\\b1\\fsp3\\1c{white_hex}}}{other_str.upper()}"
                events.append(f"Dialogue: 2,{ts0},{ts1},EditorialFG,,0,0,0,,{{\\an5\\pos({pos_x},{sub_y})\\fad(55,40)}}{sub_txt}")
    return events


def _render_stage_cutout_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
) -> list[str]:
    """STYLE_2 (Image 2): Stacked 2-line caption directly ABOVE speaker head."""
    events: list[str] = []
    red_hex = "&H001409E5&"  # #E50914
    white_hex = "&H00FFFFFF&"
    top_y = int(round(play_y * 0.345))

    for idx, chunk in enumerate(chunks):
        ev_start = chunk[0]["start"]
        ev_end = (
            min(chunk[-1]["end"] + 0.22, chunks[idx + 1][0]["start"])
            if idx + 1 < len(chunks)
            else chunk[-1]["end"] + 0.32
        )
        if ev_end <= ev_start:
            ev_end = ev_start + 0.25
        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)

        display_words = [_clean_display_word(w["word"], lowercase=False).upper() for w in chunk]
        if len(display_words) >= 3:
            line1 = " ".join(display_words[: max(1, len(display_words) // 2)])
            line2 = " ".join(display_words[max(1, len(display_words) // 2) :])
        elif len(display_words) == 2:
            line1, line2 = display_words[0], display_words[1]
        else:
            line1, line2 = "", display_words[0]

        l2_len = max(len(line2), 4)
        l2_fs = 164 if l2_len <= 10 else (136 if l2_len <= 15 else 112)
        anim = f"{{\\an5\\pos({pos_x},{top_y})\\fad(75,50)\\fscx94\\fscy94\\t(0,110,\\fscx100\\fscy100)}}"
        red_glow = f"{{\\an5\\pos({pos_x},{top_y + 42})\\1c{red_hex}\\1a&HA0&\\blur16\\fad(75,50)}}"

        if line1:
            fg = (
                f"{{\\fnPlayfair Display\\fs52\\b0\\i0\\fsp4\\1c{white_hex}}}{line1}\\N"
                f"{{\\fnAnton\\fs{l2_fs}\\b0\\i0\\fsp1\\1c{red_hex}}}{line2}"
            )
        else:
            fg = f"{{\\fnAnton\\fs{l2_fs}\\b0\\i0\\fsp1\\1c{red_hex}}}{line2}"

        events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{red_glow}{{\\fnAnton\\fs{l2_fs}\\b0\\i0\\fsp1}}{line2}")
        events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
    return events


def _render_glow_podcast_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
    sans_font: str,
    serif_font: str,
) -> list[str]:
    """STYLE_3 (Image 5 + Glow Podcast): Bottom-center stacked off-white + red neon glow."""
    events: list[str] = []
    red_hex = "&H002D1EFF&"  # #FF1E2D neon red
    white_hex = "&H00F5F5F5&"
    pos_y = int(round(play_y * 0.675))

    for idx, chunk in enumerate(chunks):
        ev_start = chunk[0]["start"]
        ev_end = (
            min(chunk[-1]["end"] + 0.22, chunks[idx + 1][0]["start"])
            if idx + 1 < len(chunks)
            else chunk[-1]["end"] + 0.30
        )
        if ev_end <= ev_start:
            ev_end = ev_start + 0.25
        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)
        hero_idx = _pick_hero_index(chunk)
        hero_clean = re.sub(r"[^a-zA-Z0-9]", "", chunk[hero_idx]["word"]).lower()
        is_power = hero_clean in _HERO_POWER_WORDS or (idx % 2 == 1)

        hero_word = _clean_display_word(chunk[hero_idx]["word"], lowercase=True)
        h_len = max(len(hero_word), 3)
        hero_fs = 154 if h_len <= 6 else (128 if h_len <= 9 else 102)
        others = [_clean_display_word(w["word"], lowercase=True) for j, w in enumerate(chunk) if j != hero_idx]
        lead_part = " ".join(others).strip()

        anim = f"{{\\an5\\pos({pos_x},{pos_y})\\fad(85,55)\\fscx93\\fscy93\\t(0,115,\\fscx100\\fscy100)}}"
        if is_power:
            # Red outer-glow emotional/metaphor keyword
            glow_tag = f"{{\\an5\\pos({pos_x},{pos_y})\\1c{red_hex}\\1a&H78&\\blur20\\fad(85,55)}}"
            if lead_part:
                sh = f"{{\\fn{sans_font}\\fs54\\b1\\fsp-2}}{lead_part}\\N{{\\fn{sans_font}\\fs{hero_fs}\\b1\\fsp-4}}{hero_word}"
                fg = f"{{\\fn{sans_font}\\fs54\\b1\\fsp-2\\1c{white_hex}}}{lead_part}\\N{{\\fn{sans_font}\\fs{hero_fs}\\b1\\fsp-4\\1c{red_hex}}}{hero_word}"
            else:
                sh = f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\fsp-4}}{hero_word}"
                fg = f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\fsp-4\\1c{red_hex}}}{hero_word}"
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{glow_tag}{sh}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
        else:
            # Image 5 ('their / looks') clean white stacked editorial lockup
            fg_markup, sh_markup, _ = _build_editorial_lines(chunk, idx, hero_idx, sans_font, serif_font, red_hex, white_hex)
            shadow_tags = f"{{\\an5\\pos({pos_x},{pos_y})\\1c&H000000&\\1a&H58&\\blur16\\fad(85,55)}}"
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{shadow_tags}{sh_markup}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg_markup}")
    return events


def _render_editorial_broll_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
    sans_font: str,
    serif_font: str,
) -> list[str]:
    """STYLE_4 (Image 1 — 'Billionaire's / Brain'): Sweeping white script + tucked bold sans & crimson italic serif."""
    events: list[str] = []
    crimson_hex = "&H002904D9&"  # #D90429
    white_hex = "&H00FFFFFF&"
    pos_y = int(round(play_y * 0.56))

    for idx, chunk in enumerate(chunks):
        ev_start = chunk[0]["start"]
        ev_end = (
            min(chunk[-1]["end"] + 0.24, chunks[idx + 1][0]["start"])
            if idx + 1 < len(chunks)
            else chunk[-1]["end"] + 0.34
        )
        if ev_end <= ev_start:
            ev_end = ev_start + 0.25
        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)
        hero_idx = _pick_hero_index(chunk)
        hero_raw = _clean_display_word(chunk[hero_idx]["word"], lowercase=False)
        hero_len = max(len(hero_raw), 3)
        others = [_clean_display_word(w["word"], lowercase=False) for j, w in enumerate(chunk) if j != hero_idx]
        lead_str = " ".join(others).strip()

        anim = f"{{\\an5\\pos({pos_x},{pos_y})\\fad(95,60)\\fscx93\\fscy93\\t(0,120,\\fscx100\\fscy100)}}"
        sh_tags = f"{{\\an5\\pos({pos_x},{pos_y})\\1c&H000000&\\1a&H5C&\\blur16\\fad(95,60)}}"

        if idx % 2 == 0:
            # Image 1 exact 'Billionaire's / Brain' lockup
            script_word = hero_raw[:1].upper() + hero_raw[1:].lower()
            s_fs = 235 if hero_len <= 6 else (190 if hero_len <= 9 else 155)
            lead_disp = (lead_str[:1].upper() + lead_str[1:]) if lead_str else ""
            if lead_disp:
                fg = (
                    f"{{\\fn{sans_font}\\fs58\\b1\\i0\\fsp-2\\1c{white_hex}}}        {lead_disp}\\N"
                    f"{{\\fnPinyon Script\\fs{s_fs}\\b0\\i0\\1c{white_hex}}}{script_word}"
                )
                sh = (
                    f"{{\\fn{sans_font}\\fs58\\b1\\i0\\fsp-2}}        {lead_disp}\\N"
                    f"{{\\fnPinyon Script\\fs{s_fs}\\b0\\i0}}{script_word}"
                )
            else:
                fg = f"{{\\fnPinyon Script\\fs{s_fs}\\b0\\i0\\1c{white_hex}}}{script_word}"
                sh = f"{{\\fnPinyon Script\\fs{s_fs}\\b0\\i0}}{script_word}"
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{sh_tags}{sh}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
        else:
            # Editorial crimson italic serif takeaway paired with bold sans
            r_fs = 136 if hero_len <= 7 else (112 if hero_len <= 10 else 92)
            lead_low = lead_str.lower()
            if lead_low:
                fg = (
                    f"{{\\fn{sans_font}\\fs56\\b1\\i0\\fsp-2\\1c{white_hex}}}{lead_low}\\N"
                    f"{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1\\1c{crimson_hex}}}{hero_raw.lower()}"
                )
                sh = (
                    f"{{\\fn{sans_font}\\fs56\\b1\\i0\\fsp-2}}{lead_low}\\N"
                    f"{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1}}{hero_raw.lower()}"
                )
            else:
                fg = f"{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1\\1c{crimson_hex}}}{hero_raw.lower()}"
                sh = f"{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1}}{hero_raw.lower()}"
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{sh_tags}{sh}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
    return events


def _is_inside_windows(t_mid: float, windows: list[tuple[float, float]]) -> bool:
    return any(ws <= t_mid <= we for ws, we in windows)


def _render_text_roll_broll_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
    sans_font: str,
    serif_font: str,
    text_roll_windows: list[tuple[float, float]] | None = None,
) -> list[str]:
    """STYLE_5 (User's Text-Roll B-Roll!): Alternates tight speaker captions & FULL-SCREEN kinetic text-roll slams."""
    events: list[str] = []
    windows = text_roll_windows or []
    red_hex = "&H002D1EFF&"   # #FF1E2D
    white_hex = "&H00FFFFFF&"
    off_white = "&H00EAEAEA&"
    speaker_y = int(round(play_y * 0.65))
    center_y = int(round(play_y * 0.50))

    for idx, chunk in enumerate(chunks):
        ev_start = chunk[0]["start"]
        ev_end = (
            min(chunk[-1]["end"] + 0.20, chunks[idx + 1][0]["start"])
            if idx + 1 < len(chunks)
            else chunk[-1]["end"] + 0.30
        )
        if ev_end <= ev_start:
            ev_end = ev_start + 0.25
        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)
        t_mid = (ev_start + ev_end) / 2.0
        hero_idx = _pick_hero_index(chunk)
        hero_raw = _clean_display_word(chunk[hero_idx]["word"], lowercase=False)
        hero_len = max(len(hero_raw), 3)
        others = [_clean_display_word(w["word"], lowercase=True) for j, w in enumerate(chunk) if j != hero_idx]
        lead_str = " ".join(others).strip()

        if _is_inside_windows(t_mid, windows):
            # FULL-SCREEN TEXT-ROLL B-ROLL CARD: huge dramatic typographic slam with overshoot roll!
            anim = (
                f"{{\\an5\\move({pos_x},{center_y + 28},{pos_x},{center_y},0,150)"
                f"\\fad(55,40)\\fscx84\\fscy84\\t(0,125,\\fscx103\\fscy103)\\t(125,210,\\fscx100\\fscy100)}}"
            )
            if idx % 2 == 0:
                d_fs = 235 if hero_len <= 6 else (188 if hero_len <= 9 else 148)
                glow = (
                    f"{{\\an5\\move({pos_x},{center_y + 28},{pos_x},{center_y},0,150)"
                    f"\\1c{red_hex}\\1a&H80&\\blur22\\fad(55,40)}}"
                )
                if lead_str:
                    fg = (
                        f"{{\\fn{sans_font}\\fs60\\b1\\fsp1\\1c{white_hex}}}{lead_str.upper()}\\N"
                        f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2\\1c{red_hex}}}{hero_raw.upper()}"
                    )
                    sh = (
                        f"{{\\fn{sans_font}\\fs60\\b1\\fsp1}}{lead_str.upper()}\\N"
                        f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2}}{hero_raw.upper()}"
                    )
                else:
                    fg = f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2\\1c{red_hex}}}{hero_raw.upper()}"
                    sh = f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2}}{hero_raw.upper()}"
                events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{glow}{sh}")
                events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
            else:
                # Script + serif mixed big kinetic quote card
                s_fs = 215 if hero_len <= 6 else (175 if hero_len <= 9 else 140)
                script_word = hero_raw[:1].upper() + hero_raw[1:].lower()
                sh_tag = (
                    f"{{\\an5\\move({pos_x},{center_y + 28},{pos_x},{center_y},0,150)"
                    f"\\1c&H000000&\\1a&H50&\\blur18\\fad(55,40)}}"
                )
                if lead_str:
                    fg = (
                        f"{{\\fn{serif_font}\\fs72\\b1\\i1\\fsp0\\1c{off_white}}}{lead_str}\\N"
                        f"{{\\fnPinyon Script\\fs{s_fs}\\b0\\1c{white_hex}}}{script_word}"
                    )
                    sh = (
                        f"{{\\fn{serif_font}\\fs72\\b1\\i1\\fsp0}}{lead_str}\\N"
                        f"{{\\fnPinyon Script\\fs{s_fs}\\b0}}{script_word}"
                    )
                else:
                    fg = f"{{\\fnPinyon Script\\fs{s_fs}\\b0\\1c{white_hex}}}{script_word}"
                    sh = f"{{\\fnPinyon Script\\fs{s_fs}\\b0}}{script_word}"
                events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{sh_tag}{sh}")
                events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
        else:
            # SPEAKER SEGMENT: clean tight compact lower-chest editorial lockup
            hero_fs = 126 if hero_len <= 6 else (106 if hero_len <= 9 else 88)
            hero_col = red_hex if (_clean_display_word(chunk[hero_idx]["word"], lowercase=True) in _HERO_POWER_WORDS) else white_hex
            anim = f"{{\\an5\\pos({pos_x},{speaker_y})\\fad(75,45)\\fscx95\\fscy95\\t(0,100,\\fscx100\\fscy100)}}"
            sh_tag = f"{{\\an5\\pos({pos_x},{speaker_y})\\1c&H000000&\\1a&H58&\\blur14\\fad(75,45)}}"
            if lead_str:
                fg = (
                    f"{{\\fn{sans_font}\\fs48\\b1\\fsp-1\\1c{off_white}}}{lead_str}\\N"
                    f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\fsp-3\\1c{hero_col}}}{hero_raw.lower()}"
                )
                sh = (
                    f"{{\\fn{sans_font}\\fs48\\b1\\fsp-1}}{lead_str}\\N"
                    f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\fsp-3}}{hero_raw.lower()}"
                )
            else:
                fg = f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\fsp-3\\1c{hero_col}}}{hero_raw.lower()}"
                sh = f"{{\\fn{sans_font}\\fs{hero_fs}\\b1\\fsp-3}}{hero_raw.lower()}"
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{sh_tag}{sh}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
    return events


def _render_cinematic_split_cut_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
    sans_font: str,
    serif_font: str,
) -> list[str]:
    """STYLE_6 (Noir Documentary): Sleek tight centered white + crimson italic serif editorial lines."""
    events: list[str] = []
    red_hex = "&H001409E5&"  # #E50914
    white_hex = "&H00FFFFFF&"
    pos_y = int(round(play_y * 0.635))

    for idx, chunk in enumerate(chunks):
        ev_start = chunk[0]["start"]
        ev_end = (
            min(chunk[-1]["end"] + 0.20, chunks[idx + 1][0]["start"])
            if idx + 1 < len(chunks)
            else chunk[-1]["end"] + 0.30
        )
        if ev_end <= ev_start:
            ev_end = ev_start + 0.25
        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)
        hero_idx = _pick_hero_index(chunk)
        hero_raw = _clean_display_word(chunk[hero_idx]["word"], lowercase=True)
        h_len = max(len(hero_raw), 3)
        others = [_clean_display_word(w["word"], lowercase=True) for j, w in enumerate(chunk) if j != hero_idx]
        lead_str = " ".join(others).strip()

        anim = f"{{\\an5\\pos({pos_x},{pos_y})\\fad(75,50)\\fscx95\\fscy95\\t(0,110,\\fscx100\\fscy100)}}"
        sh_tag = f"{{\\an5\\pos({pos_x},{pos_y})\\1c&H000000&\\1a&H50&\\blur15\\fad(75,50)}}"
        if idx % 2 == 0:
            r_fs = 128 if h_len <= 7 else (106 if h_len <= 10 else 88)
            if lead_str:
                fg = (
                    f"{{\\fn{sans_font}\\fs46\\b1\\fsp2\\1c{white_hex}}}{lead_str.upper()}\\N"
                    f"{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1\\1c{red_hex}}}{hero_raw}"
                )
                sh = (
                    f"{{\\fn{sans_font}\\fs46\\b1\\fsp2}}{lead_str.upper()}\\N"
                    f"{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1}}{hero_raw}"
                )
            else:
                fg = f"{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1\\1c{red_hex}}}{hero_raw}"
                sh = f"{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1}}{hero_raw}"
        else:
            d_fs = 126 if h_len <= 6 else (104 if h_len <= 9 else 86)
            if lead_str:
                fg = (
                    f"{{\\fn{sans_font}\\fs48\\b1\\fsp-1\\1c{white_hex}}}{lead_str}\\N"
                    f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2\\1c{white_hex}}}{hero_raw.upper()}"
                )
                sh = (
                    f"{{\\fn{sans_font}\\fs48\\b1\\fsp-1}}{lead_str}\\N"
                    f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2}}{hero_raw.upper()}"
                )
            else:
                fg = f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2\\1c{white_hex}}}{hero_raw.upper()}"
                sh = f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2}}{hero_raw.upper()}"
        events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{sh_tag}{sh}")
        events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
    return events


def _render_kinetic_highlight_box_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
    sans_font: str,
    climax_windows: list[tuple[float, float]] | None = None,
) -> list[str]:
    """STYLE_7 (Impact Highlight Box): Tight stacked captions with crimson BorderStyle=3 box on hero word + blackout climax card."""
    events: list[str] = []
    red_hex = "&H002D1EFF&"  # #FF1E2D
    white_hex = "&H00FFFFFF&"
    off_white = "&H00EAEAEA&"
    pos_y = int(round(play_y * 0.65))
    center_y = int(round(play_y * 0.50))
    windows = climax_windows or []

    for idx, chunk in enumerate(chunks):
        ev_start = chunk[0]["start"]
        ev_end = (
            min(chunk[-1]["end"] + 0.18, chunks[idx + 1][0]["start"])
            if idx + 1 < len(chunks)
            else chunk[-1]["end"] + 0.45
        )
        if ev_end <= ev_start:
            ev_end = ev_start + 0.24
        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)
        t_mid = (ev_start + ev_end) / 2.0
        hero_idx = _pick_hero_index(chunk)
        hero_word = _clean_display_word(chunk[hero_idx]["word"], lowercase=False).upper()
        h_len = max(len(hero_word), 3)
        others = [_clean_display_word(w["word"], lowercase=False).upper() for j, w in enumerate(chunk) if j != hero_idx]
        lead_str = " ".join(others).strip()

        is_climax = (idx == len(chunks) - 1) or _is_inside_windows(t_mid, windows)
        if is_climax:
            # Dramatic ending full-screen blackout quote card (safe 2-line wrap + responsive sizing)
            if lead_str:
                fg = (
                    f"{{\\fn{sans_font}\\fs58\\b1\\fsp2\\1c{off_white}}}{lead_str}\\N"
                    f"{{\\fnAnton\\fs{170 if h_len <= 7 else (138 if h_len <= 11 else 108)}\\b0\\fsp2\\1c{red_hex}}}{hero_word}"
                )
                sh = (
                    f"{{\\fn{sans_font}\\fs58\\b1\\fsp2}}{lead_str}\\N"
                    f"{{\\fnAnton\\fs{170 if h_len <= 7 else (138 if h_len <= 11 else 108)}\\b0\\fsp2}}{hero_word}"
                )
            else:
                d_fs = 186 if h_len <= 7 else (142 if h_len <= 11 else 110)
                fg = f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2\\1c{white_hex}}}{hero_word}"
                sh = f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2}}{hero_word}"
            anim = (
                f"{{\\an5\\move({pos_x},{center_y + 22},{pos_x},{center_y},0,140)"
                f"\\fad(70,180)\\fscx88\\fscy88\\t(0,130,\\fscx100\\fscy100)}}"
            )
            glow = (
                f"{{\\an5\\move({pos_x},{center_y + 22},{pos_x},{center_y},0,140)"
                f"\\1c{red_hex}\\1a&H85&\\blur20\\fad(70,180)}}"
            )
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{glow}{sh}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
            continue

        # 100% libass-safe stacked lockup: separate crisp EditorialFG lead line + HighlightBox crimson bar on hero word
        hero_fs = 88 if h_len <= 8 else (74 if h_len <= 12 else 62)
        if lead_str:
            lead_y = pos_y - int(hero_fs * 0.92)
            lead_anim = f"{{\\an5\\pos({pos_x},{lead_y})\\fad(50,35)}}"
            lead_sh = f"{{\\an5\\pos({pos_x},{lead_y})\\1c&H000000&\\1a&H50&\\blur12\\fad(50,35)}}"
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{lead_sh}{{\\fn{sans_font}\\fs48\\b1\\fsp1}}{lead_str}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{lead_anim}{{\\fn{sans_font}\\fs48\\b1\\fsp1\\1c{white_hex}}}{lead_str}")

        box_anim = (
            f"{{\\an5\\pos({pos_x},{pos_y + 8})\\fad(50,35)\\fscx93\\fscy93"
            f"\\t(0,95,\\fscx100\\fscy100)\\1c{white_hex}\\3c{red_hex}\\4c{red_hex}\\xbord18\\ybord10}}"
        )
        events.append(f"Dialogue: 2,{ts0},{ts1},HighlightBox,,0,0,0,,{box_anim}{{\\fnAnton\\fs{hero_fs}\\b0\\fsp2}}{hero_word}")
    return events


def _render_constant_pressure_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
    sans_font: str,
    blur_windows: list[tuple[float, float]] | None = None,
) -> list[str]:
    """STYLE_8: Sleek tight speaker captions ONLY outside blur windows (Pillow halation text renders inside!)."""
    events: list[str] = []
    windows = blur_windows or []
    white_hex = "&H00FFFFFF&"
    warm_hex = "&H0098C8FF&"  # soft warm amber-white (#FFC898)
    pos_y = int(round(play_y * 0.69))

    for idx, chunk in enumerate(chunks):
        ev_start = chunk[0]["start"]
        ev_end = (
            min(chunk[-1]["end"] + 0.18, chunks[idx + 1][0]["start"])
            if idx + 1 < len(chunks)
            else chunk[-1]["end"] + 0.25
        )
        if ev_end <= ev_start:
            ev_end = ev_start + 0.22
        t_mid = (ev_start + ev_end) / 2.0
        # Inside blur windows, Pillow renders authentic CONSTANT PRESSURE halation knockout typography!
        if _is_inside_windows(t_mid, windows):
            continue

        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)
        hero_idx = _pick_hero_index(chunk)
        hero_raw = _clean_display_word(chunk[hero_idx]["word"], lowercase=False).upper()
        h_len = max(len(hero_raw), 3)
        others = [_clean_display_word(w["word"], lowercase=False).upper() for j, w in enumerate(chunk) if j != hero_idx]
        lead_str = " ".join(others).strip()
        h_fs = 104 if h_len <= 7 else (84 if h_len <= 11 else 68)
        anim = f"{{\\an5\\pos({pos_x},{pos_y})\\fad(60,40)\\fscx95\\fscy95\\t(0,95,\\fscx100\\fscy100)}}"
        sh_tag = f"{{\\an5\\pos({pos_x},{pos_y})\\1c&H000000&\\1a&H4A&\\blur14\\fad(60,40)}}"
        if lead_str:
            fg = (
                f"{{\\fn{sans_font}\\fs42\\b1\\fsp2\\1c{white_hex}}}{lead_str}\\N"
                f"{{\\fnMontserrat Black\\fs{h_fs}\\b0\\fsp-1\\1c{warm_hex}}}{hero_raw}"
            )
            sh = (
                f"{{\\fn{sans_font}\\fs42\\b1\\fsp2}}{lead_str}\\N"
                f"{{\\fnMontserrat Black\\fs{h_fs}\\b0\\fsp-1}}{hero_raw}"
            )
        else:
            fg = f"{{\\fnMontserrat Black\\fs{h_fs}\\b0\\fsp-1\\1c{warm_hex}}}{hero_raw}"
            sh = f"{{\\fnMontserrat Black\\fs{h_fs}\\b0\\fsp-1}}{hero_raw}"
        events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{sh_tag}{sh}")
        events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
    return events


def _render_shutter_dual_reveal_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
    sans_font: str,
    shutter_windows: list[tuple[float, float]] | None = None,
) -> list[str]:
    """STYLE_9: Tight speaker captions when open; giant crimson/white slams when shutters pinch closed."""
    events: list[str] = []
    windows = shutter_windows or []
    red_hex = "&H002D1EFF&"
    white_hex = "&H00FFFFFF&"
    speaker_y = int(round(play_y * 0.64))
    center_y = int(round(play_y * 0.50))

    for idx, chunk in enumerate(chunks):
        ev_start = chunk[0]["start"]
        ev_end = (
            min(chunk[-1]["end"] + 0.22, chunks[idx + 1][0]["start"])
            if idx + 1 < len(chunks)
            else chunk[-1]["end"] + 0.36
        )
        if ev_end <= ev_start:
            ev_end = ev_start + 0.24
        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)
        t_mid = (ev_start + ev_end) / 2.0
        hero_idx = _pick_hero_index(chunk)
        hero_raw = _clean_display_word(chunk[hero_idx]["word"], lowercase=False).upper()
        h_len = max(len(hero_raw), 3)
        others = [_clean_display_word(w["word"], lowercase=False).upper() for j, w in enumerate(chunk) if j != hero_idx]
        lead_str = " ".join(others).strip()

        if _is_inside_windows(t_mid, windows):
            d_fs = 215 if h_len <= 6 else (172 if h_len <= 9 else 136)
            anim = (
                f"{{\\an5\\move({pos_x},{center_y + 20},{pos_x},{center_y},0,130)"
                f"\\fad(50,45)\\fscx86\\fscy86\\t(0,115,\\fscx103\\fscy103)\\t(115,190,\\fscx100\\fscy100)}}"
            )
            glow = (
                f"{{\\an5\\move({pos_x},{center_y + 20},{pos_x},{center_y},0,130)"
                f"\\1c{red_hex}\\1a&H82&\\blur20\\fad(50,45)}}"
            )
            if lead_str:
                fg = (
                    f"{{\\fn{sans_font}\\fs52\\b1\\fsp3\\1c{white_hex}}}{lead_str}\\N"
                    f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2\\1c{red_hex if idx % 2 == 0 else white_hex}}}{hero_raw}"
                )
                sh = (
                    f"{{\\fn{sans_font}\\fs52\\b1\\fsp3}}{lead_str}\\N"
                    f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2}}{hero_raw}"
                )
            else:
                fg = f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2\\1c{red_hex}}}{hero_raw}"
                sh = f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2}}{hero_raw}"
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{glow}{sh}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
        else:
            h_fs = 112 if h_len <= 7 else (92 if h_len <= 10 else 76)
            anim = f"{{\\an5\\pos({pos_x},{speaker_y})\\fad(60,40)\\fscx95\\fscy95\\t(0,95,\\fscx100\\fscy100)}}"
            sh_tag = f"{{\\an5\\pos({pos_x},{speaker_y})\\1c&H000000&\\1a&H50&\\blur14\\fad(60,40)}}"
            if lead_str:
                fg = (
                    f"{{\\fn{sans_font}\\fs44\\b1\\fsp1\\1c{white_hex}}}{lead_str}\\N"
                    f"{{\\fnAnton\\fs{h_fs}\\b0\\fsp1\\1c{white_hex}}}{hero_raw}"
                )
                sh = (
                    f"{{\\fn{sans_font}\\fs44\\b1\\fsp1}}{lead_str}\\N"
                    f"{{\\fnAnton\\fs{h_fs}\\b0\\fsp1}}{hero_raw}"
                )
            else:
                fg = f"{{\\fnAnton\\fs{h_fs}\\b0\\fsp1\\1c{white_hex}}}{hero_raw}"
                sh = f"{{\\fnAnton\\fs{h_fs}\\b0\\fsp1}}{hero_raw}"
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{sh_tag}{sh}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
    return events


def _render_sandwich_top_bottom_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
    sans_font: str,
    serif_font: str,
) -> list[str]:
    """STYLE_10 (User Request): Video plays in center window; styled text sits ABOVE and BELOW simultaneously!"""
    events: list[str] = []
    red_hex = "&H002D1EFF&"
    white_hex = "&H00FFFFFF&"
    off_white = "&H00EAEAEA&"
    top_y = int(round(play_y * 0.24))   # ABOVE the centered video frame (Y=620..1260)
    bot_y = int(round(play_y * 0.77))   # BELOW the centered video frame

    # Group into pairs so TOP holds the lead/context line while BOTTOM punches the climax line!
    for idx, chunk in enumerate(chunks):
        ev_start = chunk[0]["start"]
        ev_end = (
            min(chunk[-1]["end"] + 0.24, chunks[idx + 1][0]["start"])
            if idx + 1 < len(chunks)
            else chunk[-1]["end"] + 0.40
        )
        if ev_end <= ev_start:
            ev_end = ev_start + 0.25
        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)

        hero_idx = _pick_hero_index(chunk)
        hero_raw = _clean_display_word(chunk[hero_idx]["word"], lowercase=False).upper()
        h_len = max(len(hero_raw), 3)
        full_line = " ".join(_clean_display_word(w["word"], lowercase=False) for w in chunk).strip()

        # TOP band: previous phrase echo (or current lead phrase on chunk 0) for continuous reading!
        if idx > 0:
            prev_text = " ".join(_clean_display_word(w["word"], lowercase=False) for w in chunks[idx - 1]).strip()
            top_txt = prev_text
        else:
            top_words = [_clean_display_word(w["word"], lowercase=False) for j, w in enumerate(chunk) if j != hero_idx]
            top_txt = " ".join(top_words).strip() or full_line

        if len(top_txt) > 32:
            top_txt = top_txt[:30].rsplit(" ", 1)[0]

        top_anim = f"{{\\an5\\pos({pos_x},{top_y})\\fad(80,60)}}"
        top_fg = f"{{\\fn{serif_font}\\fs54\\b1\\i1\\fsp1\\1c{off_white}}}{top_txt}"
        top_sh = f"{{\\an5\\pos({pos_x},{top_y})\\1c&H000000&\\1a&H58&\\blur14\\fad(80,60)}}{{\\fn{serif_font}\\fs54\\b1\\i1\\fsp1}}{top_txt}"
        events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{top_sh}")
        events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{top_anim}{top_fg}")

        # BOTTOM band: punchy live spoken hero + tight lead underneath video
        b_fs = 152 if h_len <= 7 else (124 if h_len <= 11 else 98)
        others = [_clean_display_word(w["word"], lowercase=False).upper() for j, w in enumerate(chunk) if j != hero_idx]
        lead_str = " ".join(others).strip()
        bot_anim = f"{{\\an5\\pos({pos_x},{bot_y})\\fad(55,40)\\fscx93\\fscy93\\t(0,105,\\fscx100\\fscy100)}}"
        glow = f"{{\\an5\\pos({pos_x},{bot_y})\\1c{red_hex}\\1a&H92&\\blur18\\fad(55,40)}}"
        if lead_str:
            bfg = (
                f"{{\\fn{sans_font}\\fs46\\b1\\fsp2\\1c{white_hex}}}{lead_str}\\N"
                f"{{\\fnAnton\\fs{b_fs}\\b0\\fsp2\\1c{red_hex}}}{hero_raw}"
            )
            bsh = (
                f"{{\\fn{sans_font}\\fs46\\b1\\fsp2}}{lead_str}\\N"
                f"{{\\fnAnton\\fs{b_fs}\\b0\\fsp2}}{hero_raw}"
            )
        else:
            bfg = f"{{\\fnAnton\\fs{b_fs}\\b0\\fsp2\\1c{red_hex}}}{hero_raw}"
            bsh = f"{{\\fnAnton\\fs{b_fs}\\b0\\fsp2}}{hero_raw}"
        events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{glow}{bsh}")
        events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{bot_anim}{bfg}")
    return events


def _render_vanish_text_cinema_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
    sans_font: str,
    serif_font: str,
    vanish_windows: list[tuple[float, float]] | None = None,
) -> list[str]:
    """STYLE_11: Speaker talks minimally -> vanishes 100% -> HUGE multi-font obsidian editorial text B-roll!"""
    events: list[str] = []
    windows = vanish_windows or []
    red_hex = "&H002D1EFF&"
    white_hex = "&H00FFFFFF&"
    off_white = "&H00E8E8E8&"
    speaker_y = int(round(play_y * 0.67))
    center_y = int(round(play_y * 0.50))

    for idx, chunk in enumerate(chunks):
        ev_start = chunk[0]["start"]
        ev_end = (
            min(chunk[-1]["end"] + 0.22, chunks[idx + 1][0]["start"])
            if idx + 1 < len(chunks)
            else chunk[-1]["end"] + 0.35
        )
        if ev_end <= ev_start:
            ev_end = ev_start + 0.24
        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)
        t_mid = (ev_start + ev_end) / 2.0
        hero_idx = _pick_hero_index(chunk)
        hero_raw = _clean_display_word(chunk[hero_idx]["word"], lowercase=False)
        h_len = max(len(hero_raw), 3)
        others = [_clean_display_word(w["word"], lowercase=False) for j, w in enumerate(chunk) if j != hero_idx]
        lead_str = " ".join(others).strip()

        if _is_inside_windows(t_mid, windows):
            # FULL-SCREEN PURE TEXT B-ROLL (speaker completely hidden!)
            mode = idx % 3
            anim = (
                f"{{\\an5\\move({pos_x},{center_y + 26},{pos_x},{center_y},0,150)"
                f"\\fad(55,40)\\fscx85\\fscy85\\t(0,120,\\fscx103\\fscy103)\\t(120,200,\\fscx100\\fscy100)}}"
            )
            if mode == 0:
                d_fs = 178 if h_len <= 7 else (142 if h_len <= 10 else 112)
                glow = f"{{\\an5\\move({pos_x},{center_y + 26},{pos_x},{center_y},0,150)\\1c{red_hex}\\1a&H86&\\blur22\\fad(55,40)}}"
                if lead_str:
                    fg = (
                        f"{{\\fn{sans_font}\\fs56\\b1\\fsp3\\1c{off_white}}}{lead_str.upper()}\\N"
                        f"{{\\fnMontserrat Black\\fs{d_fs}\\b0\\fsp-2\\1c{white_hex}}}{hero_raw.upper()}"
                    )
                    sh = f"{{\\fn{sans_font}\\fs56\\b1\\fsp3}}{lead_str.upper()}\\N{{\\fnMontserrat Black\\fs{d_fs}\\b0\\fsp-2}}{hero_raw.upper()}"
                else:
                    fg = f"{{\\fnMontserrat Black\\fs{d_fs}\\b0\\fsp-2\\1c{white_hex}}}{hero_raw.upper()}"
                    sh = f"{{\\fnMontserrat Black\\fs{d_fs}\\b0\\fsp-2}}{hero_raw.upper()}"
                events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{glow}{sh}")
                events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
            elif mode == 1:
                s_fs = 230 if h_len <= 6 else (184 if h_len <= 9 else 148)
                script_word = hero_raw[:1].upper() + hero_raw[1:].lower()
                sh_tag = f"{{\\an5\\move({pos_x},{center_y + 26},{pos_x},{center_y},0,150)\\1c&H000000&\\1a&H50&\\blur16\\fad(55,40)}}"
                if lead_str:
                    fg = (
                        f"{{\\fn{serif_font}\\fs66\\b1\\i1\\fsp1\\1c{red_hex}}}{lead_str.lower()}\\N"
                        f"{{\\fnPinyon Script\\fs{s_fs}\\b0\\1c{white_hex}}}{script_word}"
                    )
                    sh = f"{{\\fn{serif_font}\\fs66\\b1\\i1\\fsp1}}{lead_str.lower()}\\N{{\\fnPinyon Script\\fs{s_fs}\\b0}}{script_word}"
                else:
                    fg = f"{{\\fnPinyon Script\\fs{s_fs}\\b0\\1c{white_hex}}}{script_word}"
                    sh = f"{{\\fnPinyon Script\\fs{s_fs}\\b0}}{script_word}"
                events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{sh_tag}{sh}")
                events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
            else:
                r_fs = 158 if h_len <= 7 else (126 if h_len <= 10 else 102)
                glow = f"{{\\an5\\move({pos_x},{center_y + 26},{pos_x},{center_y},0,150)\\1c{red_hex}\\1a&H82&\\blur20\\fad(55,40)}}"
                if lead_str:
                    fg = (
                        f"{{\\fn{sans_font}\\fs54\\b1\\fsp2\\1c{white_hex}}}{lead_str.upper()}\\N"
                        f"{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1\\1c{red_hex}}}{hero_raw.lower()}"
                    )
                    sh = f"{{\\fn{sans_font}\\fs54\\b1\\fsp2}}{lead_str.upper()}\\N{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1}}{hero_raw.lower()}"
                else:
                    fg = f"{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1\\1c{red_hex}}}{hero_raw.lower()}"
                    sh = f"{{\\fn{serif_font}\\fs{r_fs}\\b1\\i1\\fsp-1}}{hero_raw.lower()}"
                events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{glow}{sh}")
                events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
        else:
            # Clean minimal speaker caption so the vanish-to-text contrast feels HUGE
            line_txt = " ".join(_clean_display_word(w["word"], lowercase=True) for w in chunk)
            anim = f"{{\\an5\\pos({pos_x},{speaker_y})\\fad(60,40)}}"
            sh_tag = f"{{\\an5\\pos({pos_x},{speaker_y})\\1c&H000000&\\1a&H48&\\blur12\\fad(60,40)}}"
            fg = f"{{\\fn{sans_font}\\fs54\\b1\\fsp-1\\1c{white_hex}}}{line_txt}"
            events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{sh_tag}{{\\fn{sans_font}\\fs54\\b1\\fsp-1}}{line_txt}")
            events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
    return events


def _render_hud_tracker_shutter_events(
    chunks: list[list[dict[str, Any]]],
    pos_x: int,
    play_y: int,
    sans_font: str,
    echo_windows: list[tuple[float, float]] | None = None,
) -> list[str]:
    """STYLE_12: Favorite HUD face-tracker captions + post-speech blurred echo climax card."""
    windows = echo_windows or []
    main_chunks: list[list[dict[str, Any]]] = []
    echo_chunks: list[list[dict[str, Any]]] = []
    for ch in chunks:
        t_mid = (ch[0]["start"] + ch[-1]["end"]) / 2.0
        if _is_inside_windows(t_mid, windows):
            echo_chunks.append(ch)
        else:
            main_chunks.append(ch)

    events = _render_hud_tracker_events(main_chunks, pos_x, play_y)
    # Climax echo card: bold luminous stacked quote holding cleanly after the final line lands!
    red_hex = "&H002D1EFF&"
    white_hex = "&H00FFFFFF&"
    center_y = int(round(play_y * 0.50))
    for ch in echo_chunks:
        ev_start = ch[0]["start"]
        ev_end = ch[-1]["end"] + 0.45
        ts0, ts1 = _format_ass_time(ev_start), _format_ass_time(ev_end)
        hero_idx = _pick_hero_index(ch)
        hero_raw = _clean_display_word(ch[hero_idx]["word"], lowercase=False).upper()
        h_len = max(len(hero_raw), 3)
        others = [_clean_display_word(w["word"], lowercase=False).upper() for j, w in enumerate(ch) if j != hero_idx]
        lead_str = " ".join(others).strip()
        d_fs = 188 if h_len <= 7 else (146 if h_len <= 11 else 112)
        anim = (
            f"{{\\an5\\move({pos_x},{center_y + 20},{pos_x},{center_y},0,140)"
            f"\\fad(65,180)\\fscx88\\fscy88\\t(0,120,\\fscx100\\fscy100)}}"
        )
        glow = f"{{\\an5\\move({pos_x},{center_y + 20},{pos_x},{center_y},0,140)\\1c{red_hex}\\1a&H7E&\\blur22\\fad(65,180)}}"
        if lead_str:
            fg = (
                f"{{\\fn{sans_font}\\fs54\\b1\\fsp3\\1c{white_hex}}}{lead_str}\\N"
                f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2\\1c{red_hex}}}{hero_raw}"
            )
            sh = f"{{\\fn{sans_font}\\fs54\\b1\\fsp3}}{lead_str}\\N{{\\fnAnton\\fs{d_fs}\\b0\\fsp2}}{hero_raw}"
        else:
            fg = f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2\\1c{white_hex}}}{hero_raw}"
            sh = f"{{\\fnAnton\\fs{d_fs}\\b0\\fsp2}}{hero_raw}"
        events.append(f"Dialogue: 0,{ts0},{ts1},EditorialShadow,,0,0,0,,{glow}{sh}")
        events.append(f"Dialogue: 1,{ts0},{ts1},EditorialFG,,0,0,0,,{anim}{fg}")
    return events


def generate_ass_subtitles(
    words: list[dict[str, Any]],
    output_path: Path,
    settings: Settings,
    clip_offset_sec: float = 0.0,
    style_id: str = "glow_podcast",
    text_roll_windows: list[tuple[float, float]] | None = None,
    max_duration_sec: float | None = None,
) -> Path:
    """Create style-specific Hinglish/English .ass captions across all 12 visual styles."""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    sans_font = "Montserrat"
    serif_font = "Playfair Display"
    white_hex = "&H00FFFFFF&"
    red_hex = "&H001E1EFF&"
    play_x = int(settings.output_width)
    play_y = int(settings.output_height)
    pos_x = play_x // 2

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_x}
PlayResY: {play_y}
ScaledBorderAndShadow: yes
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: EditorialFG,{sans_font},96,{white_hex},{red_hex},&H00000000&,&H00000000&,-1,0,0,0,100,100,-2,0,1,0,0,5,54,54,0,1
Style: EditorialShadow,{sans_font},96,&H00000000&,&H00000000&,&H00000000&,&H00000000&,-1,0,0,0,100,100,-2,0,1,0,0,5,54,54,0,1
Style: HighlightBox,{sans_font},66,{white_hex},{red_hex},&H002D1EFF&,&H002D1EFF&,-1,0,0,0,100,100,0,0,3,8,0,5,18,18,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    rel_words: list[dict[str, Any]] = []
    for item in words:
        w = _escape_ass_text(str(item.get("word") or ""))
        if not w:
            continue
        start = max(0.0, float(item.get("start") or 0.0) - clip_offset_sec)
        end = max(start + 0.06, float(item.get("end") or start + 0.14) - clip_offset_sec)
        if max_duration_sec is not None:
            if start >= max_duration_sec - 0.05:
                continue
            end = min(end, max(start + 0.04, max_duration_sec - 0.04))
        rel_words.append({"word": w, "start": start, "end": end})

    chunks = group_words_into_chunks(rel_words, words_per_line=3, pause_break_sec=0.42)
    style_key = (style_id or "glow_podcast").strip().lower()

    if style_key == "hud_tracker":
        events = _render_hud_tracker_events(chunks, pos_x, play_y)
    elif style_key == "stage_cutout_rgb":
        events = _render_stage_cutout_events(chunks, pos_x, play_y)
    elif style_key == "editorial_broll":
        events = _render_editorial_broll_events(chunks, pos_x, play_y, sans_font, serif_font)
    elif style_key == "text_roll_broll":
        events = _render_text_roll_broll_events(chunks, pos_x, play_y, sans_font, serif_font, text_roll_windows)
    elif style_key == "cinematic_split_cut":
        events = _render_cinematic_split_cut_events(chunks, pos_x, play_y, sans_font, serif_font)
    elif style_key == "kinetic_highlight_box":
        events = _render_kinetic_highlight_box_events(chunks, pos_x, play_y, sans_font, climax_windows=text_roll_windows)
    elif style_key == "constant_pressure_blur":
        events = _render_constant_pressure_events(chunks, pos_x, play_y, sans_font, blur_windows=text_roll_windows)
    elif style_key == "shutter_dual_reveal":
        events = _render_shutter_dual_reveal_events(chunks, pos_x, play_y, sans_font, shutter_windows=text_roll_windows)
    elif style_key == "sandwich_top_bottom":
        events = _render_sandwich_top_bottom_events(chunks, pos_x, play_y, sans_font, serif_font)
    elif style_key == "vanish_text_cinema":
        events = _render_vanish_text_cinema_events(chunks, pos_x, play_y, sans_font, serif_font, vanish_windows=text_roll_windows)
    elif style_key == "hud_tracker_shutter":
        events = _render_hud_tracker_shutter_events(chunks, pos_x, play_y, sans_font, echo_windows=text_roll_windows)
    elif style_key in ("editorial_depth_hud", "focus_box_dark_glow"):
        # Rendered natively inside style_engine.py with true depth layering / vertical red gradient glow
        events = []
    else:
        events = _render_glow_podcast_events(chunks, pos_x, play_y, sans_font, serif_font)

    # Ensure zero ASS Dialogue lines bleed into the 2.2s subscribe pop-up outro card
    if max_duration_sec is not None:
        cap_t = max(0.2, float(max_duration_sec) - 0.04)
        cap_str = _format_ass_time(cap_t)
        def _parse_ass_sec(ts: str) -> float:
            hh, mm, ss = ts.split(":")
            return int(hh) * 3600 + int(mm) * 60 + float(ss)
        clamped: list[str] = []
        for ev in events:
            if not ev.startswith("Dialogue:"):
                clamped.append(ev)
                continue
            parts = ev.split(",", 3)
            if len(parts) >= 4:
                s_sec = _parse_ass_sec(parts[1])
                e_sec = _parse_ass_sec(parts[2])
                if s_sec >= cap_t:
                    continue
                if e_sec > cap_t:
                    parts[2] = cap_str
                    ev = ",".join(parts)
            clamped.append(ev)
        events = clamped

    full_content = header + "\n".join(events) + "\n"
    output_path.write_text(full_content, encoding="utf-8-sig")
    logger.info(
        "Generated %s Hinglish ASS captions: %s (%d chunks, %d events)",
        style_key,
        output_path.name,
        len(chunks),
        len(events),
    )
    return output_path
