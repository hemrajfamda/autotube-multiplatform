"""Word-by-word animated .ass subtitle generator for vertical 9:16 reels."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from config import Settings

logger = logging.getLogger("auto_clipper.captions")

_PUNCT_BREAK = (".", "!", "?", "।", "॥", "…")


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
    """Escape ASS override control characters while preserving Unicode (Hindi/Devanagari)."""
    text = text.replace("\\", "\\\\")
    text = text.replace("{", "(").replace("}", ")")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _normalize_ass_color(color: str, fallback: str = "&H0000D4FF&") -> str:
    """Ensure color is valid ASS &HAABBGGRR& format."""
    c = (color or "").strip()
    if re.match(r"^&H[0-9A-Fa-f]{8}&$", c):
        return c.upper()
    if re.match(r"^&H[0-9A-Fa-f]{6}$", c):
        return (c + "&").upper()
    if re.match(r"^#[0-9A-Fa-f]{6}$", c):
        # Convert HTML #RRGGBB -> ASS &H00BBGGRR&
        rr, gg, bb = c[1:3], c[3:5], c[5:7]
        return f"&H00{bb}{gg}{rr}&".upper()
    return fallback


def group_words_into_chunks(
    words: list[dict[str, Any]],
    words_per_line: int = 4,
    pause_break_sec: float = 0.45,
) -> list[list[dict[str, Any]]]:
    """Group clip words into crisp 3-4 word display chunks."""
    if not words:
        return []

    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    max_words = max(2, min(6, words_per_line))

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
            chunks.append(current)
            current = []

    return chunks


def generate_ass_subtitles(
    words: list[dict[str, Any]],
    output_path: Path,
    settings: Settings,
    clip_offset_sec: float = 0.0,
) -> Path:
    """Create a styled .ass file with active word highlighting in the lower-middle safe zone.

    Args:
        words: Word list with ``{"word": str, "start": float, "end": float}``.
               Timestamps may be absolute (video time) if ``clip_offset_sec > 0``,
               or already clip-relative when ``clip_offset_sec == 0.0``.
        output_path: Destination .ass file path.
        settings: Application Settings carrying font and color styling.
        clip_offset_sec: Value subtracted from word start/end times to make them clip-relative.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    highlight_color = _normalize_ass_color(settings.caption_highlight_color, "&H0000D4FF&")
    primary_color = _normalize_ass_color(settings.caption_primary_color, "&H00FFFFFF&")
    outline_color = _normalize_ass_color(settings.caption_outline_color, "&H00000000&")
    font_name = settings.caption_font.replace(",", " ").strip() or "Montserrat ExtraBold"
    font_size = int(settings.caption_font_size)
    play_x = int(settings.output_width)
    play_y = int(settings.output_height)
    # Lower-middle safe zone (above Reels/Shorts bottom UI & caption bar)
    margin_v = int(round(play_y * 0.22))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_x}
PlayResY: {play_y}
ScaledBorderAndShadow: yes
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: ViralCap,{font_name},{font_size},{primary_color},{highlight_color},{outline_color},&H80000000&,-1,0,0,0,100,100,1,0,1,6,3,2,72,72,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    rel_words: list[dict[str, Any]] = []
    for item in words:
        w = _escape_ass_text(str(item.get("word") or ""))
        if not w:
            continue
        start = max(0.0, float(item.get("start") or 0.0) - clip_offset_sec)
        end = max(start + 0.05, float(item.get("end") or start + 0.1) - clip_offset_sec)
        rel_words.append({"word": w, "start": start, "end": end})

    chunks = group_words_into_chunks(rel_words, words_per_line=settings.caption_words_per_line)
    events: list[str] = []

    for chunk in chunks:
        for active_idx, active_word in enumerate(chunk):
            ev_start = active_word["start"]
            if active_idx + 1 < len(chunk):
                ev_end = max(active_word["end"], chunk[active_idx + 1]["start"])
            else:
                ev_end = active_word["end"] + 0.12

            # Guard against zero/negative duration events
            if ev_end <= ev_start:
                ev_end = ev_start + 0.08

            # Prevent overlap with the start of the next word in chunk
            if active_idx + 1 < len(chunk) and ev_end > chunk[active_idx + 1]["start"] > ev_start:
                ev_end = chunk[active_idx + 1]["start"]

            rendered_parts: list[str] = []
            for j, token_item in enumerate(chunk):
                token_text = token_item["word"]
                # Keep ASCII uppercase punchy without mangling Devanagari/Hindi glyphs
                if token_text.isascii():
                    token_text = token_text.upper()
                if j == active_idx:
                    rendered_parts.append(
                        f"{{\\c{highlight_color}\\fscx108\\fscy108}}{token_text}{{\\c{primary_color}\\fscx100\\fscy100}}"
                    )
                else:
                    rendered_parts.append(token_text)

            dialogue_text = " ".join(rendered_parts)
            events.append(
                f"Dialogue: 0,{_format_ass_time(ev_start)},{_format_ass_time(ev_end)},ViralCap,,0,0,0,,{dialogue_text}"
            )

    full_content = header + "\n".join(events) + "\n"
    # UTF-8 with BOM ensures libass cleanly renders Hindi/Devanagari on Windows & Linux
    output_path.write_text(full_content, encoding="utf-8-sig")
    logger.info("Generated ASS captions: %s (%d events across %d chunks)", output_path.name, len(events), len(chunks))
    return output_path
