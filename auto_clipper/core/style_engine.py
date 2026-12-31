"""Zero-API-key multi-style visual compositor, auto style selector, and SFX generator.

Implements 12 visual styles (100% free, local OpenCV + MediaPipe + Pillow + NumPy SFX):
  - STYLE_1:  hud_tracker            (pure black strip, live MediaPipe #E11D2E HUD boxes + coords)
  - STYLE_2:  stage_cutout_rgb       (pure black cutout, red/cyan RGB rim glow, captions above head)
  - STYLE_3:  glow_podcast           (full-bleed dark podcast, heavy vignette, Ken Burns, red glow)
  - STYLE_4:  editorial_broll        (moody speaker + local procedural B-roll cutaways + script/serif)
  - STYLE_5:  text_roll_broll        (alternating speaker <-> full-screen kinetic text-roll B-roll)
  - STYLE_6:  cinematic_split_cut    (noir high-contrast + alternating 1.00x/1.10x shutter cuts + progress bar)
  - STYLE_7:  kinetic_highlight_box  (punchy tight captions w/ crimson highlight box + blackout climax card)
  - STYLE_8:  constant_pressure_blur (halation frosted-glass knockout text over blurred speaker bokeh)
  - STYLE_9:  shutter_dual_reveal    (two-box barndoor shutters opening/closing onto dark text voids)
  - STYLE_10: sandwich_top_bottom    (center speaker video window + styled text ABOVE & BELOW video)
  - STYLE_11: vanish_text_cinema     (speaker vanishes completely -> full-screen editorial text -> returns)
  - STYLE_12: hud_tracker_shutter    (favorite HUD face-tracker + two-box opening + blurred echo card)
"""

from __future__ import annotations

import json
import logging
import math
import subprocess
import wave
from pathlib import Path
from typing import Any

from config import BASE_DIR, Settings

logger = logging.getLogger("auto_clipper.style_engine")

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

try:
    import mediapipe as mp
except ImportError:  # pragma: no cover
    mp = None  # type: ignore[assignment]

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]

STYLES_JSON_PATH = BASE_DIR / "prompts" / "styles.json"
STYLE_ORDER = ("hud_tracker", "stage_cutout_rgb", "glow_podcast", "editorial_broll")
SHOWCASE4_STYLES = ("hud_tracker", "text_roll_broll", "cinematic_split_cut", "kinetic_highlight_box")
SHOWCASE5_STYLES = (
    "constant_pressure_blur",
    "shutter_dual_reveal",
    "sandwich_top_bottom",
    "vanish_text_cinema",
    "hud_tracker_shutter",
)
NEW_DUO_STYLES = (
    "editorial_depth_hud",
    "focus_box_dark_glow",
)
CHANNEL4_ROTATION_STYLES = (
    "editorial_depth_hud",
    "focus_box_dark_glow",
    "constant_pressure_blur",
    "hud_tracker_shutter",
    "editorial_depth_hud",
    "vanish_text_cinema",
    "focus_box_dark_glow",
    "shutter_dual_reveal",
    "sandwich_top_bottom",
    "kinetic_highlight_box",
)
HIGH_FPS_STYLES = (
    "editorial_depth_hud",
    "focus_box_dark_glow",
)
DEFAULT_SUBSCRIBE_HANDLE = "@RealMindsetWithMe"
COMPOSITED_STYLES = (
    "hud_tracker",
    "stage_cutout_rgb",
    "editorial_broll",
    "text_roll_broll",
    "cinematic_split_cut",
    "kinetic_highlight_box",
    "constant_pressure_blur",
    "shutter_dual_reveal",
    "sandwich_top_bottom",
    "vanish_text_cinema",
    "hud_tracker_shutter",
    "editorial_depth_hud",
    "focus_box_dark_glow",
)


def load_styles_registry(path: Path = STYLES_JSON_PATH) -> dict[str, Any]:
    """Load local style definitions from prompts/styles.json."""
    if not path.exists():
        return {"styles": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to load styles registry (%s): %s", path, exc)
        return {"styles": {}}


def get_style_info(style_id: str) -> dict[str, Any]:
    """Return metadata dict for a given style ID."""
    registry = load_styles_registry()
    styles = registry.get("styles") or {}
    key = (style_id or "glow_podcast").strip().lower()
    if key in styles:
        return styles[key]
    return {
        "id": key,
        "code": "STYLE_3",
        "label": "Full-Bleed Dark Podcast + Neon Red Glow",
        "description": "",
    }


def select_style_for_clip(text: str, duration: float = 30.0) -> str:
    """Auto-select a visual style from transcript speech structure (zero API keys)."""
    registry = load_styles_registry()
    styles = registry.get("styles") or {}
    tokens = set(re_split_words(text))

    best_style = "glow_podcast"
    best_score = -1.0
    for style_id in STYLE_ORDER:
        info = styles.get(style_id) or {}
        triggers = {str(t).lower() for t in (info.get("triggers") or [])}
        overlap = len(tokens & triggers)
        score = float(overlap) * 2.5

        if style_id == "hud_tracker" and "?" in text:
            score += 3.0
        elif style_id == "stage_cutout_rgb" and duration <= 28.0:
            score += 2.0
        elif style_id == "glow_podcast" and duration >= 30.0:
            score += 1.5
        elif style_id == "editorial_broll" and any(w in tokens for w in ("brain", "mind", "billionaire", "discipline", "focus", "habit", "money", "wall", "door", "company")):
            score += 2.5

        if score > best_score:
            best_score = score
            best_style = style_id

    return best_style


def re_split_words(text: str) -> list[str]:
    import re
    return [w for w in re.split(r"[^a-zA-Z0-9]+", (text or "").lower()) if w]


def _snap_to_word_boundary(target_t: float, rel_boundaries: list[float], min_t: float, max_t: float) -> float:
    """Snap a clip-relative target timestamp to the nearest valid word boundary."""
    candidates = [b for b in rel_boundaries if min_t <= b <= max_t]
    if not candidates:
        return max(min_t, min(max_t, target_t))
    return min(candidates, key=lambda b: abs(b - target_t))


def compute_text_roll_windows(
    words: list[dict[str, Any]],
    clip_start: float,
    clip_end: float,
) -> list[tuple[float, float]]:
    """Compute alternating full-screen Text-Roll B-Roll windows snapped to word boundaries.

    Cadence: Speaker (0-5.5s) -> Text-Roll (~3.2s) -> Speaker (~6.0s) -> Text-Roll (~3.5s)
    -> Speaker -> Climax Text-Roll ending (if clip length allows).
    """
    duration = max(1.0, float(clip_end) - float(clip_start))
    if duration < 10.0:
        return []

    rel_starts: list[float] = []
    for item in words:
        ws = float(item.get("start") or 0.0) - clip_start
        if 0.0 <= ws <= duration:
            rel_starts.append(round(ws, 3))

    windows: list[tuple[float, float]] = []
    cursor = 5.4
    roll_idx = 0
    while cursor + 2.6 < duration - 2.4:
        roll_dur = 3.2 if roll_idx == 0 else 3.5
        w_start = _snap_to_word_boundary(cursor, rel_starts, max(3.6, cursor - 1.1), min(duration - 3.6, cursor + 1.1))
        raw_end = w_start + roll_dur
        w_end = _snap_to_word_boundary(raw_end, rel_starts, w_start + 2.2, min(duration - 2.2, raw_end + 1.0))
        if w_end - w_start >= 2.0 and (not windows or w_start - windows[-1][1] >= 3.2):
            windows.append((round(w_start, 3), round(w_end, 3)))
        cursor = w_end + 5.8
        roll_idx += 1

    # Add a dramatic climax Text-Roll card for the ending (~2.8s)
    if duration >= 14.0:
        climax_target = max(duration - 2.9, (windows[-1][1] + 2.6) if windows else duration * 0.72)
        if climax_target < duration - 1.4:
            c_start = _snap_to_word_boundary(climax_target, rel_starts, climax_target - 0.9, duration - 1.3)
            if not windows or c_start - windows[-1][1] >= 2.0:
                windows.append((round(c_start, 3), round(duration, 3)))

    return windows


def compute_climax_window(
    words: list[dict[str, Any]],
    clip_start: float,
    clip_end: float,
    target_sec: float = 2.7,
) -> list[tuple[float, float]]:
    """Compute a single word-snapped ending blackout climax window for kinetic_highlight_box."""
    duration = max(1.0, float(clip_end) - float(clip_start))
    if duration < 8.0:
        return []

    rel_starts: list[float] = []
    for item in words:
        ws = float(item.get("start") or 0.0) - clip_start
        if 0.0 <= ws <= duration:
            rel_starts.append(round(ws, 3))

    target = max(duration * 0.65, duration - target_sec)
    c_start = _snap_to_word_boundary(target, rel_starts, max(duration * 0.55, target - 1.2), duration - 1.2)
    return [(round(c_start, 3), round(duration, 3))]


def _add_sub_hit(bed: Any, hit_t: float, sample_rate: int, amp: float = 0.16, dur: float = 0.52, f_start: float = 115.0, f_end: float = 36.0) -> None:
    n_samples = len(bed)
    i0 = int(max(0.0, hit_t) * sample_rate)
    seg_len = min(int(dur * sample_rate), n_samples - i0)
    if seg_len <= 0:
        return
    lt = np.linspace(0.0, seg_len / sample_rate, seg_len, endpoint=False, dtype=np.float32)
    freq = (f_start - f_end) * np.exp(-lt * 4.5) + f_end
    env = np.exp(-lt * 5.2)
    bed[i0 : i0 + seg_len] += amp * np.sin(2.0 * np.pi * freq * lt) * env


def _add_whoosh(bed: Any, center_t: float, sample_rate: int, amp: float = 0.11, dur: float = 0.34) -> None:
    """Synthesize a crisp filtered noise whip-whoosh for Text-Roll B-Roll transitions."""
    n_samples = len(bed)
    i0 = int(max(0.0, center_t - dur * 0.55) * sample_rate)
    seg_len = min(int(dur * sample_rate), n_samples - i0)
    if seg_len <= 16:
        return
    rng = np.random.default_rng(int(center_t * 1000) + 17)
    noise = rng.standard_normal(seg_len).astype(np.float32)
    # Simple moving-average smoothing to give warm cinematic air rather than harsh hiss
    kernel = np.ones(19, dtype=np.float32) / 19.0
    smooth = np.convolve(noise, kernel, mode="same")
    lt = np.linspace(0.0, 1.0, seg_len, endpoint=False, dtype=np.float32)
    env = np.sin(np.pi * lt) ** 1.7
    bed[i0 : i0 + seg_len] += amp * smooth * env


def synthesize_style_audio_bed(
    style_id: str,
    duration_sec: float,
    output_wav: Path,
    sample_rate: int = 48000,
    transition_times: list[float] | None = None,
) -> Path | None:
    """Synthesize a subtle, 100% free local audio bed/SFX WAV tailored to each style."""
    if np is None or style_id == "glow_podcast" or duration_sec < 1.0:
        return None

    output_wav.parent.mkdir(parents=True, exist_ok=True)
    n_samples = int(duration_sec * sample_rate)
    t = np.linspace(0.0, duration_sec, n_samples, endpoint=False, dtype=np.float32)
    bed = np.zeros(n_samples, dtype=np.float32)

    # Universal punchy blackout opener sub-hit
    _add_sub_hit(bed, 0.06, sample_rate, amp=0.14, dur=0.55, f_start=120.0, f_end=38.0)

    if style_id in ("hud_tracker", "editorial_depth_hud"):
        # Subtle dark pulsing synth drone + crisp tech lock-on ticks
        drone = 0.045 * np.sin(2.0 * np.pi * 55.0 * t) + 0.025 * np.sin(2.0 * np.pi * 82.41 * t)
        pulse = 0.55 + 0.45 * np.sin(2.0 * np.pi * 0.45 * t)
        bed += drone * pulse
        for tick_t in np.arange(0.35, duration_sec - 1.2, 4.2):
            i0 = int(tick_t * sample_rate)
            seg_len = min(int(0.09 * sample_rate), n_samples - i0)
            if seg_len > 0:
                lt = np.linspace(0.0, seg_len / sample_rate, seg_len, endpoint=False, dtype=np.float32)
                env = np.exp(-lt * 38.0)
                bed[i0 : i0 + seg_len] += 0.075 * np.sin(2.0 * np.pi * 1480.0 * lt) * env
    elif style_id == "focus_box_dark_glow":
        # Moody dark cinema drone + subtle heartbeat/climax sub hits
        drone = 0.042 * np.sin(2.0 * np.pi * 46.25 * t) + 0.018 * np.sin(2.0 * np.pi * 92.50 * t)
        bed += drone * (0.60 + 0.40 * np.sin(2.0 * np.pi * 0.35 * t))
        for hit_t in np.arange(4.0, duration_sec - 1.5, 6.2):
            _add_sub_hit(bed, float(hit_t), sample_rate, amp=0.11, dur=0.52, f_start=98.0, f_end=35.0)
    elif style_id == "stage_cutout_rgb":
        # Clean minimal low pulse + subtle climax bass thump around 62% mark
        _add_sub_hit(bed, duration_sec * 0.62, sample_rate, amp=0.15, dur=0.60, f_start=105.0, f_end=36.0)
    elif style_id == "editorial_broll":
        # Subtle warm cinematic pad + gentle low hits on cutaway intervals (~3.6s)
        pad = 0.032 * np.sin(2.0 * np.pi * 65.41 * t) + 0.02 * np.sin(2.0 * np.pi * 98.0 * t)
        bed += pad
        for hit_t in np.arange(3.4, duration_sec - 1.5, 4.6):
            _add_sub_hit(bed, float(hit_t), sample_rate, amp=0.11, dur=0.45, f_start=86.0, f_end=40.0)
    elif style_id == "text_roll_broll":
        # Subtle dark tension bed + whoosh/sub-hit SFX synced to every Text-Roll B-Roll switch!
        drone = 0.036 * np.sin(2.0 * np.pi * 58.27 * t) + 0.022 * np.sin(2.0 * np.pi * 87.31 * t)
        bed += drone * (0.65 + 0.35 * np.sin(2.0 * np.pi * 0.32 * t))
        for tt in (transition_times or []):
            _add_whoosh(bed, float(tt), sample_rate, amp=0.14, dur=0.34)
            _add_sub_hit(bed, float(tt), sample_rate, amp=0.16, dur=0.48, f_start=125.0, f_end=34.0)
    elif style_id == "cinematic_split_cut":
        # Noir low sub-pulse + crisp shutter tick SFX on alternating camera cuts (~4.2s)
        drone = 0.034 * np.sin(2.0 * np.pi * 49.0 * t)
        bed += drone * (0.5 + 0.5 * np.sin(2.0 * np.pi * 0.5 * t))
        for cut_t in np.arange(4.2, duration_sec - 0.8, 4.2):
            _add_whoosh(bed, float(cut_t), sample_rate, amp=0.075, dur=0.16)
            i0 = int(float(cut_t) * sample_rate)
            seg_len = min(int(0.055 * sample_rate), n_samples - i0)
            if seg_len > 0:
                lt = np.linspace(0.0, seg_len / sample_rate, seg_len, endpoint=False, dtype=np.float32)
                env = np.exp(-lt * 55.0)
                bed[i0 : i0 + seg_len] += 0.08 * np.sin(2.0 * np.pi * 920.0 * lt) * env
    elif style_id == "kinetic_highlight_box":
        # Crisp bass pulse on beats + dramatic climax slam synced to ending blackout card
        drone = 0.028 * np.sin(2.0 * np.pi * 61.74 * t)
        bed += drone
        for tt in (transition_times or []):
            _add_whoosh(bed, float(tt), sample_rate, amp=0.15, dur=0.36)
            _add_sub_hit(bed, float(tt), sample_rate, amp=0.19, dur=0.75, f_start=135.0, f_end=32.0)
    elif style_id == "constant_pressure_blur":
        # Barndoor opening slide + warm moody sub-drone + airy blur-halation whooshes on transitions
        _add_whoosh(bed, 0.42, sample_rate, amp=0.13, dur=0.58)
        drone = 0.036 * np.sin(2.0 * np.pi * 55.0 * t) + 0.022 * np.sin(2.0 * np.pi * 110.0 * t)
        bed += drone * (0.6 + 0.4 * np.sin(2.0 * np.pi * 0.28 * t))
        for tt in (transition_times or []):
            _add_whoosh(bed, float(tt), sample_rate, amp=0.16, dur=0.42)
            _add_sub_hit(bed, float(tt), sample_rate, amp=0.15, dur=0.55, f_start=110.0, f_end=36.0)
    elif style_id == "shutter_dual_reveal":
        # Heavy matte shutter opening whoosh + deep slams whenever dual boxes close/open
        _add_whoosh(bed, 0.46, sample_rate, amp=0.15, dur=0.62)
        drone = 0.032 * np.sin(2.0 * np.pi * 49.0 * t)
        bed += drone * (0.55 + 0.45 * np.sin(2.0 * np.pi * 0.35 * t))
        for tt in (transition_times or []):
            _add_whoosh(bed, float(tt), sample_rate, amp=0.15, dur=0.38)
            _add_sub_hit(bed, float(tt), sample_rate, amp=0.18, dur=0.52, f_start=128.0, f_end=33.0)
    elif style_id == "sandwich_top_bottom":
        # Clean soft documentary bed + gentle opening shutter air
        _add_whoosh(bed, 0.38, sample_rate, amp=0.10, dur=0.48)
        bed += 0.022 * np.sin(2.0 * np.pi * 65.41 * t)
    elif style_id == "vanish_text_cinema":
        # Moody tension pulse + crisp diagonal wipe whooshes & bass drops on every vanish cut
        _add_whoosh(bed, 0.35, sample_rate, amp=0.12, dur=0.44)
        drone = 0.034 * np.sin(2.0 * np.pi * 58.27 * t) + 0.020 * np.sin(2.0 * np.pi * 87.31 * t)
        bed += drone * (0.65 + 0.35 * np.sin(2.0 * np.pi * 0.30 * t))
        for tt in (transition_times or []):
            _add_whoosh(bed, float(tt), sample_rate, amp=0.15, dur=0.32)
            _add_sub_hit(bed, float(tt), sample_rate, amp=0.16, dur=0.46, f_start=118.0, f_end=35.0)
    elif style_id == "hud_tracker_shutter":
        # Barndoor shutter reveal + dark HUD synth drone + lock-on ticks + echo climax hit
        _add_whoosh(bed, 0.48, sample_rate, amp=0.14, dur=0.60)
        drone = 0.044 * np.sin(2.0 * np.pi * 55.0 * t) + 0.024 * np.sin(2.0 * np.pi * 82.41 * t)
        bed += drone * (0.55 + 0.45 * np.sin(2.0 * np.pi * 0.45 * t))
        for tick_t in np.arange(0.95, max(1.0, duration_sec - 2.6), 4.2):
            i0 = int(tick_t * sample_rate)
            seg_len = min(int(0.09 * sample_rate), n_samples - i0)
            if seg_len > 0:
                lt = np.linspace(0.0, seg_len / sample_rate, seg_len, endpoint=False, dtype=np.float32)
                bed[i0 : i0 + seg_len] += 0.072 * np.sin(2.0 * np.pi * 1480.0 * lt) * np.exp(-lt * 38.0)
        for tt in (transition_times or []):
            _add_whoosh(bed, float(tt), sample_rate, amp=0.15, dur=0.38)
            _add_sub_hit(bed, float(tt), sample_rate, amp=0.18, dur=0.72, f_start=132.0, f_end=32.0)

    # Gentle fade in/out to avoid clicks without silencing the ending beat early
    fade_in_len = min(int(0.18 * sample_rate), n_samples // 4)
    fade_out_len = min(int(0.15 * sample_rate), n_samples // 4)
    if fade_in_len > 0:
        bed[:fade_in_len] *= np.linspace(0.0, 1.0, fade_in_len, dtype=np.float32)
    if fade_out_len > 0:
        bed[-fade_out_len:] *= np.linspace(1.0, 0.0, fade_out_len, dtype=np.float32)

    pcm = np.clip(bed * 32767.0, -32767, 32767).astype(np.int16)
    with wave.open(str(output_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())

    return output_wav


def _draw_dotted_line(img: Any, pt1: tuple[int, int], pt2: tuple[int, int], color: tuple[int, int, int], thickness: int = 1, gap: int = 10) -> None:
    x1, y1 = pt1
    x2, y2 = pt2
    dist = math.hypot(x2 - x1, y2 - y1)
    if dist < 2:
        return
    steps = int(dist / gap)
    for i in range(0, steps, 2):
        s_ratio = i / max(steps, 1)
        e_ratio = min(1.0, (i + 1) / max(steps, 1))
        sx = int(x1 + (x2 - x1) * s_ratio)
        sy = int(y1 + (y2 - y1) * s_ratio)
        ex = int(x1 + (x2 - x1) * e_ratio)
        ey = int(y1 + (y2 - y1) * e_ratio)
        cv2.line(img, (sx, sy), (ex, ey), color, thickness, cv2.LINE_AA)


def _draw_corner_box(img: Any, x1: int, y1: int, x2: int, y2: int, color: tuple[int, int, int], corner_len: int = 24, thickness: int = 2) -> None:
    cv2.line(img, (x1, y1), (x1 + corner_len, y1), color, thickness)
    cv2.line(img, (x1, y1), (x1, y1 + corner_len), color, thickness)
    cv2.line(img, (x2, y1), (x2 - corner_len, y1), color, thickness)
    cv2.line(img, (x2, y1), (x2, y1 + corner_len), color, thickness)
    cv2.line(img, (x1, y2), (x1 + corner_len, y2), color, thickness)
    cv2.line(img, (x1, y2), (x1, y2 - corner_len), color, thickness)
    cv2.line(img, (x2, y2), (x2 - corner_len, y2), color, thickness)
    cv2.line(img, (x2, y2), (x2, y2 - corner_len), color, thickness)


def _make_editorial_broll_frame(width: int, height: int, rel_t: float, variant: int) -> Any:
    """Procedurally generate moody editorial B-roll cutaway frames (100% free, zero stock API)."""
    canvas = np.zeros((height, width, 3), dtype=np.uint8)
    cy, cx = height // 2, width // 2
    yy, xx = np.ogrid[:height, :width]

    if variant % 3 == 0:
        # Architectural doorway / expanding light shaft ('brick wall -> see a door')
        glow_w = 180 + int(35 * math.sin(rel_t * 2.2))
        glow_h = 620
        door_x1 = cx - glow_w // 2
        door_x2 = cx + glow_w // 2
        door_y1 = cy - glow_h // 2 - 40
        door_y2 = cy + glow_h // 2 - 40
        # Soft radial dark crimson-slate ambient light
        dist = np.sqrt((xx - cx) ** 2 + ((yy - cy) * 0.7) ** 2)
        radial = np.clip(1.0 - dist / (width * 0.95), 0.0, 1.0) ** 2.2
        canvas[:, :, 0] = (radial * 36).astype(np.uint8)
        canvas[:, :, 1] = (radial * 24).astype(np.uint8)
        canvas[:, :, 2] = (radial * 68).astype(np.uint8)
        # Bright architectural doorway beam
        cv2.rectangle(canvas, (door_x1, door_y1), (door_x2, door_y2), (210, 210, 220), -1)
        canvas = cv2.GaussianBlur(canvas, (51, 51), 0)
        cv2.rectangle(canvas, (door_x1, door_y1), (door_x2, door_y2), (235, 232, 240), 2)
        # Perspective floor lines
        cv2.line(canvas, (door_x1, door_y2), (0, height), (80, 80, 95), 1, cv2.LINE_AA)
        cv2.line(canvas, (door_x2, door_y2), (width, height), (80, 80, 95), 1, cv2.LINE_AA)
    elif variant % 3 == 1:
        # Glass blueprint / neural concept grid overlay
        dist = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
        radial = np.clip(1.0 - dist / (height * 0.6), 0.0, 1.0) ** 1.8
        canvas[:, :, 0] = (radial * 34).astype(np.uint8)
        canvas[:, :, 1] = (radial * 30).astype(np.uint8)
        canvas[:, :, 2] = (radial * 28).astype(np.uint8)
        drift = int((rel_t * 28) % 90)
        for gx in range(0, width, 90):
            cv2.line(canvas, (gx, 0), (gx, height), (52, 52, 62), 1)
        for gy in range(drift, height, 90):
            cv2.line(canvas, (0, gy), (width, gy), (52, 52, 62), 1)
        # Subtle geometric arcs & nodes
        r_anim = int(210 + 25 * math.sin(rel_t * 1.8))
        cv2.circle(canvas, (cx, cy), r_anim, (130, 130, 145), 1, cv2.LINE_AA)
        cv2.circle(canvas, (cx, cy), int(r_anim * 0.62), (45, 30, 210), 1, cv2.LINE_AA)
        pts = [
            (cx + int(r_anim * math.cos(a + rel_t * 0.6)), cy + int(r_anim * math.sin(a + rel_t * 0.6)))
            for a in (0.0, 1.57, 3.14, 4.71)
        ]
        for i in range(len(pts)):
            cv2.circle(canvas, pts[i], 5, (230, 230, 240), -1, cv2.LINE_AA)
            _draw_dotted_line(canvas, pts[i], pts[(i + 1) % len(pts)], (140, 140, 160), 1, 12)
    else:
        # Dark moody cinema macro light leak & subtle crimson horizon
        glow = np.exp(-((yy - int(height * 0.48)) ** 2) / (2.0 * (220.0 ** 2)))
        wave_x = 0.5 + 0.5 * np.sin((xx / width) * 3.14 + rel_t * 1.4)
        mask = (glow * wave_x).astype(np.float32)
        canvas[:, :, 0] = (mask * 20).astype(np.uint8)
        canvas[:, :, 1] = (mask * 12).astype(np.uint8)
        canvas[:, :, 2] = (mask * 95).astype(np.uint8)
        cv2.line(canvas, (100, int(height * 0.5)), (width - 100, int(height * 0.5)), (90, 90, 100), 1, cv2.LINE_AA)

    # Subtle monochrome film grain
    rng = np.random.default_rng(int(rel_t * 15) + variant * 1000)
    grain = rng.integers(-8, 9, size=(height // 2, width // 2, 1), dtype=np.int16)
    grain_full = cv2.resize(grain.astype(np.float32), (width, height), interpolation=cv2.INTER_NEAREST)[:, :, None]
    out = np.clip(canvas.astype(np.float32) + grain_full, 0, 255).astype(np.uint8)
    return out


def _apply_dark_top_bottom_scrim(frame: Any, top_frac: float = 0.28, bottom_frac: float = 0.36) -> Any:
    """Apply smooth top & bottom dark gradient vignette (matching Image 1 Elon portrait)."""
    h, w = frame.shape[:2]
    mask = np.ones((h, 1, 1), dtype=np.float32)
    top_px = int(h * top_frac)
    bot_px = int(h * bottom_frac)
    if top_px > 0:
        mask[:top_px, 0, 0] = np.linspace(0.08, 1.0, top_px, dtype=np.float32) ** 1.4
    if bot_px > 0:
        mask[h - bot_px :, 0, 0] = np.linspace(1.0, 0.04, bot_px, dtype=np.float32) ** 1.6
    return np.clip(frame.astype(np.float32) * mask, 0, 255).astype(np.uint8)


def _crop_to_aspect(frame: Any, center_x: float, out_w: int, out_h: int) -> Any:
    """Crop a landscape/arbitrary frame around center_x and resize cleanly to (out_w, out_h)."""
    h, w = frame.shape[:2]
    target_ratio = out_w / max(out_h, 1)
    src_ratio = w / max(h, 1)
    if src_ratio > target_ratio:
        crop_h = h
        crop_w = max(2, int(round(crop_h * target_ratio)))
        x0 = int(round(max(0.0, min(float(w - crop_w), center_x - crop_w / 2.0))))
        crop = frame[:, x0 : x0 + crop_w]
    else:
        crop_w = w
        crop_h = max(2, int(round(crop_w / target_ratio)))
        y0 = max(0, (h - crop_h) // 2)
        crop = frame[y0 : y0 + crop_h, :]
    return cv2.resize(crop, (out_w, out_h), interpolation=cv2.INTER_LINEAR)


def _make_text_roll_canvas(width: int, height: int, rel_t: float, variant: int, base_radial: Any) -> Any:
    """Render a sleek dark textured full-screen Text-Roll B-Roll canvas (zero stock API)."""
    canvas = np.zeros((height, width, 3), dtype=np.float32)
    if variant % 2 == 0:
        # Deep crimson-charcoal moody studio backdrop
        canvas[:, :, 0] = base_radial * 18.0
        canvas[:, :, 1] = base_radial * 13.0
        canvas[:, :, 2] = base_radial * 54.0
    else:
        # Cool slate-graphite cinema backdrop
        canvas[:, :, 0] = base_radial * 34.0
        canvas[:, :, 1] = base_radial * 27.0
        canvas[:, :, 2] = base_radial * 26.0

    # Moving soft diagonal light sheen across the dark canvas
    yy_s = np.linspace(0.0, 1.0, height // 4, dtype=np.float32)[:, None]
    xx_s = np.linspace(0.0, 1.0, width // 4, dtype=np.float32)[None, :]
    phase = (rel_t * 0.42) % 1.8 - 0.4
    sheen_small = np.exp(-(((xx_s * 0.8 + yy_s * 0.5) - phase) ** 2) / 0.035) * 18.0
    sheen = cv2.resize(sheen_small, (width, height), interpolation=cv2.INTER_LINEAR)[:, :, None]
    canvas += sheen

    # Light crisp film grain (keeps MP4 size compact ~8-12 MB for Telegram while staying cinematic)
    rng = np.random.default_rng(int(rel_t * 10) + variant * 313)
    grain_s = rng.integers(-3, 4, size=(height // 4, width // 4, 1), dtype=np.int16).astype(np.float32)
    grain = cv2.resize(grain_s, (width, height), interpolation=cv2.INTER_NEAREST)
    if grain.ndim == 2:
        grain = grain[:, :, None]
    out = np.clip(canvas + grain, 0, 255).astype(np.uint8)

    # Editorial hairline rules & subtle corner framing ticks
    line_col = (55, 42, 165) if variant % 2 == 0 else (95, 95, 108)
    cv2.line(out, (96, 250), (width - 96, 250), line_col, 1, cv2.LINE_AA)
    cv2.line(out, (96, height - 250), (width - 96, height - 250), line_col, 1, cv2.LINE_AA)
    _draw_corner_box(out, 64, 190, width - 64, height - 190, (70, 70, 82), 34, 1)
    # Subtle animated center horizon accent bar
    bar_w = int(120 + 60 * math.sin(rel_t * 2.6))
    cx = width // 2
    cv2.line(out, (cx - bar_w // 2, 250), (cx + bar_w // 2, 250), (46, 29, 225), 2, cv2.LINE_AA)
    cv2.line(out, (cx - bar_w // 2, height - 250), (cx + bar_w // 2, height - 250), (46, 29, 225), 2, cv2.LINE_AA)
    return out


def _zoom_center_crop(img: Any, out_w: int, out_h: int, scale: float, y_bias: float = 0.42) -> Any:
    """Apply crisp zoom around upper-middle speaker zone."""
    if scale <= 1.001:
        return img
    zw = max(out_w, int(round(out_w * scale)))
    zh = max(out_h, int(round(out_h * scale)))
    zimg = cv2.resize(img, (zw, zh), interpolation=cv2.INTER_LINEAR)
    x0 = (zw - out_w) // 2
    y0 = int(round((zh - out_h) * y_bias))
    return zimg[y0 : y0 + out_h, x0 : x0 + out_w]


def _apply_noir_grade(frame: Any) -> Any:
    """High-contrast moody noir grade with subtle cool shadows & retained skin tones."""
    f = frame.astype(np.float32)
    gray = (0.114 * f[:, :, 0] + 0.587 * f[:, :, 1] + 0.299 * f[:, :, 2])[:, :, None]
    f = gray * 0.42 + f * 0.58
    f = (f - 122.0) * 1.18 + 114.0
    f[:, :, 0] *= 1.03
    return np.clip(f, 0, 255).astype(np.uint8)


_FONT_CACHE: dict[int, Any] = {}
_FONT_PATH_CANDIDATES = (
    "/usr/local/share/fonts/editorial/Montserrat-Black.ttf",
    "/usr/local/share/fonts/editorial/ArchivoBlack.ttf",
    "/usr/local/share/fonts/editorial/Montserrat-ExtraBold.ttf",
    "/usr/local/share/fonts/editorial/Montserrat-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)


def _find_display_font(size: int) -> Any:
    """Load wide ultra-bold display font via Pillow (Montserrat Black / Archivo Black fallback)."""
    if ImageFont is None:
        return None
    if size in _FONT_CACHE:
        return _FONT_CACHE[size]
    for fp in _FONT_PATH_CANDIDATES:
        if Path(fp).exists():
            try:
                fnt = ImageFont.truetype(fp, size=size)
                _FONT_CACHE[size] = fnt
                return fnt
            except Exception:
                continue
    try:
        fnt = ImageFont.load_default()
        _FONT_CACHE[size] = fnt
        return fnt
    except Exception:
        return None


def _build_phrase_spans(
    words: list[dict[str, Any]] | None,
    clip_start: float,
    clip_end: float,
) -> list[tuple[float, float, list[str]]]:
    """Group clip words into tight 2-line uppercase Hinglish spans for Pillow halation knockout cards."""
    if not words:
        return []
    from core.captions import _escape_ass_text

    rel: list[dict[str, Any]] = []
    duration = max(1.0, clip_end - clip_start)
    for item in words:
        raw = _escape_ass_text(str(item.get("word") or "")).strip(".,;:!?\"'()[]{}")
        if not raw:
            continue
        ws = max(0.0, float(item.get("start") or 0.0) - clip_start)
        we = min(duration, max(ws + 0.08, float(item.get("end") or ws + 0.20) - clip_start))
        rel.append({"word": raw.upper(), "start": ws, "end": we})

    spans: list[tuple[float, float, list[str]]] = []
    buf: list[dict[str, Any]] = []
    for idx, w in enumerate(rel):
        buf.append(w)
        char_len = sum(len(x["word"]) for x in buf)
        is_last = idx == len(rel) - 1
        if len(buf) >= 2 or char_len >= 14 or is_last:
            toks = [x["word"] for x in buf]
            if len(toks) == 1:
                lines = [toks[0]]
            elif len(toks) == 2:
                lines = [toks[0], toks[1]]
            else:
                # Balanced 2-line split (e.g. CONSTANT / PRESSURE feel)
                lines = [" ".join(toks[:-1]), toks[-1]] if len(toks[-1]) >= len(toks[0]) else [toks[0], " ".join(toks[1:])]
            ev_s = buf[0]["start"]
            ev_e = (rel[idx + 1]["start"] if not is_last else duration)
            spans.append((ev_s, max(ev_s + 0.18, ev_e), lines))
            buf = []
    return spans


def _build_halation_mask_layers(
    width: int,
    height: int,
    lines: list[str],
) -> tuple[Any, Any, Any]:
    """Render tight 2-line uppercase mask + warm outer bloom + soft dark shadow via Pillow."""
    key_h, key_w = height, width
    mask_img = Image.new("L", (key_w, key_h), 0)
    draw = ImageDraw.Draw(mask_img)

    # Auto-fit wide bold font so longest line occupies ~86% of screen width cleanly
    longest = max((len(ln) for ln in lines), default=6)
    max_target_w = int(key_w * 0.86)
    fs = 190 if longest <= 8 else (148 if longest <= 12 else (118 if longest <= 16 else 92))
    while fs > 58:
        font = _find_display_font(fs)
        if font is None:
            break
        max_w = max(draw.textbbox((0, 0), ln, font=font)[2] for ln in lines)
        if max_w <= max_target_w:
            break
        fs -= 8

    font = _find_display_font(fs)
    line_heights: list[int] = []
    line_widths: list[int] = []
    for ln in lines:
        bb = draw.textbbox((0, 0), ln, font=font)
        line_widths.append(bb[2] - bb[0])
        line_heights.append(max(int(fs * 0.88), bb[3] - bb[1]))

    gap = -int(fs * 0.08)  # Tight cinematic leading matching CONSTANT / PRESSURE
    total_h = sum(line_heights) + gap * max(0, len(lines) - 1)
    y_cursor = (key_h - total_h) // 2
    for idx, ln in enumerate(lines):
        x_pos = (key_w - line_widths[idx]) // 2
        draw.text((x_pos, y_cursor), ln, fill=255, font=font)
        y_cursor += line_heights[idx] + gap

    mask = np.asarray(mask_img, dtype=np.float32) / 255.0
    bloom = cv2.GaussianBlur(mask, (45, 45), 0)
    shadow = cv2.GaussianBlur(mask, (31, 31), 0)
    return mask, bloom, shadow


def _apply_halation_knockout(
    sharp_frame: Any,
    phrase_lines: list[str],
    cache: dict[tuple[str, ...], tuple[Any, Any, Any]],
) -> Any:
    """Apply CONSTANT PRESSURE look: heavy bokeh blur + dark vignette + glowing video-filled uppercase letters."""
    h, w = sharp_frame.shape[:2]
    # Silky trailer bokeh blur (downscale 1/4 -> blur -> upscale is fast AND ultra-creamy)
    small = cv2.resize(sharp_frame, (max(2, w // 4), max(2, h // 4)), interpolation=cv2.INTER_AREA)
    small_blur = cv2.GaussianBlur(small, (31, 31), 0)
    bokeh = cv2.resize(small_blur, (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32)

    # Dark moody left/edge vignette matching user's reference frame
    yy, xx = np.ogrid[:h, :w]
    left_grad = np.clip((xx / max(w, 1)) * 1.15 + 0.12, 0.16, 1.0).astype(np.float32)
    radial = np.clip(1.0 - (((xx - w * 0.62) / (w * 0.72)) ** 2 + ((yy - h * 0.50) / (h * 0.62)) ** 2) * 0.55, 0.22, 1.0).astype(np.float32)
    bg = bokeh * (0.48 * left_grad * radial)[:, :, None]
    # Subtle warm amber tint in dark shadows
    bg[:, :, 2] = np.clip(bg[:, :, 2] * 1.18 + 6.0, 0, 255)
    bg[:, :, 1] = np.clip(bg[:, :, 1] * 0.96, 0, 255)
    bg[:, :, 0] = np.clip(bg[:, :, 0] * 0.80, 0, 255)

    if Image is None or not phrase_lines:
        return np.clip(bg, 0, 255).astype(np.uint8)

    key = tuple(phrase_lines)
    if key not in cache:
        if len(cache) > 24:
            cache.clear()
        cache[key] = _build_halation_mask_layers(w, h, phrase_lines)
    mask, bloom, shadow = cache[key]

    # Inside the letters: luminous pearlescent-warm frosted glass backlit directly by live bokeh video!
    lifted = np.clip(bokeh * 1.45 + 32.0, 0, 255)
    # Warm gold/amber chromatic glow on left edges, bright pearlescent white on right edges (exact photo vibe!)
    gx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :, None]
    white_tint = np.array([232.0, 240.0, 255.0], dtype=np.float32)[None, None, :]
    amber_tint = np.array([105.0, 148.0, 245.0], dtype=np.float32)[None, None, :]
    glass_fill = np.clip(lifted * 0.44 + (amber_tint * (1.0 - gx * 0.72) + white_tint * (gx * 0.72)) * 0.62, 0, 255)

    # RGB chromatic halation bloom bleeding gently around letter edges
    halo_r = np.roll(bloom, -5, axis=1)
    halo_b = np.roll(bloom, 5, axis=1)
    halo = np.zeros_like(bg)
    halo[:, :, 2] = halo_r * 135.0  # warm amber-red halation
    halo[:, :, 1] = bloom * 88.0
    halo[:, :, 0] = halo_b * 58.0

    # Compose: darkened bokeh -> soft contact shadow -> warm halation -> glowing knockout letters
    m3 = mask[:, :, None]
    s3 = shadow[:, :, None]
    out = bg * (1.0 - s3 * 0.52) + halo * (1.0 - m3 * 0.65)
    out = out * (1.0 - m3) + glass_fill * m3
    return np.clip(out, 0, 255).astype(np.uint8)


def _apply_barndoor_shutter(
    canvas: Any,
    open_progress: float,
    mode: str = "horizontal",
    accent_bgr: tuple[int, int, int] = (46, 29, 225),
) -> Any:
    """Two matte dark cinema panels ('do dabbe') sliding open/shut smoothly with glowing rim & shadow!"""
    p = max(0.0, min(1.0, float(open_progress)))
    if p >= 0.995:
        return canvas
    # Smooth ease-out cubic so panels glide open cinematically
    eased = 1.0 - (1.0 - p) ** 3
    h, w = canvas.shape[:2]
    out = canvas.copy()
    shadow_w = 28

    if mode == "horizontal":
        # Top & bottom matte boxes sliding vertically apart from the center line
        cy = h // 2
        gap = int(round((h / 2.0) * eased))
        top_edge = max(0, cy - gap)
        bot_edge = min(h, cy + gap)
        if top_edge > 0:
            # Soft shadow cast onto video right underneath top shutter
            s_end = min(h, top_edge + shadow_w)
            if s_end > top_edge:
                grad = np.linspace(0.32, 1.0, s_end - top_edge, dtype=np.float32)[:, None, None]
                out[top_edge:s_end, :] = (out[top_edge:s_end, :].astype(np.float32) * grad).astype(np.uint8)
            out[:top_edge, :] = 0
            cv2.line(out, (0, top_edge), (w, top_edge), accent_bgr, 2)
        if bot_edge < h:
            s_start = max(0, bot_edge - shadow_w)
            if bot_edge > s_start:
                grad = np.linspace(1.0, 0.32, bot_edge - s_start, dtype=np.float32)[:, None, None]
                out[s_start:bot_edge, :] = (out[s_start:bot_edge, :].astype(np.float32) * grad).astype(np.uint8)
            out[bot_edge:, :] = 0
            cv2.line(out, (0, bot_edge), (w, bot_edge), accent_bgr, 2)
    else:
        # Left & right vertical matte boxes sliding horizontally apart from center
        cx = w // 2
        gap = int(round((w / 2.0) * eased))
        left_edge = max(0, cx - gap)
        right_edge = min(w, cx + gap)
        if left_edge > 0:
            s_end = min(w, left_edge + shadow_w)
            if s_end > left_edge:
                grad = np.linspace(0.32, 1.0, s_end - left_edge, dtype=np.float32)[None, :, None]
                out[:, left_edge:s_end] = (out[:, left_edge:s_end].astype(np.float32) * grad).astype(np.uint8)
            out[:, :left_edge] = 0
            cv2.line(out, (left_edge, 0), (left_edge, h), accent_bgr, 2)
        if right_edge < w:
            s_start = max(0, right_edge - shadow_w)
            if right_edge > s_start:
                grad = np.linspace(1.0, 0.32, right_edge - s_start, dtype=np.float32)[None, :, None]
                out[:, s_start:right_edge] = (out[:, s_start:right_edge].astype(np.float32) * grad).astype(np.uint8)
            out[:, right_edge:] = 0
            cv2.line(out, (right_edge, 0), (right_edge, h), accent_bgr, 2)
    return out


def _apply_diagonal_wipe(canvas: Any, edge_dist: float, duration_w: float = 0.22) -> Any:
    """Fast sleek diagonal shadow wipe masking speaker <-> pure text B-roll transitions."""
    if edge_dist >= duration_w:
        return canvas
    h, w = canvas.shape[:2]
    p = max(0.0, min(1.0, edge_dist / duration_w))
    # Sweeps a crisp angled dark shutter across the frame
    band = int(w * (1.0 - p) * 0.85)
    pts = np.array([
        [0, 0],
        [min(w, band + 180), 0],
        [max(0, band - 180), h],
        [0, h],
    ], dtype=np.int32)
    out = canvas.copy()
    cv2.fillPoly(out, [pts], (0, 0, 0))
    # Thin glowing red edge line riding the wipe front
    cv2.line(out, (min(w, band + 180), 0), (max(0, band - 180), h), (46, 29, 225), 3, cv2.LINE_AA)
    return out


def _build_subscribe_popup_card(width: int, height: int, handle: str) -> tuple[Any, Any]:
    """Build RGBA (bgr, alpha) floating glass SUBSCRIBE pop-up card for @RealMindsetWithMe."""
    card_w = min(840, int(width * 0.78))
    card_h = 330
    if Image is not None and ImageDraw is not None:
        img = Image.new("RGBA", (card_w, card_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        # Outer dark glass card with crimson border
        draw.rounded_rectangle(
            (10, 10, card_w - 10, card_h - 10),
            radius=36,
            fill=(14, 14, 18, 240),
            outline=(255, 30, 45, 225),
            width=4,
        )
        # Bright crimson SUBSCRIBE pill button
        btn_w, btn_h = 390, 92
        bx0 = (card_w - btn_w) // 2
        by0 = 46
        draw.rounded_rectangle(
            (bx0, by0, bx0 + btn_w, by0 + btn_h),
            radius=46,
            fill=(255, 30, 45, 255),
        )
        # Tiny white play triangle inside pill
        tri_x = bx0 + 54
        tri_y = by0 + btn_h // 2
        draw.polygon([(tri_x, tri_y - 16), (tri_x, tri_y + 16), (tri_x + 26, tri_y)], fill=(255, 255, 255, 255))

        btn_font = _find_display_font(44)
        handle_font = _find_display_font(48)
        sub_font = _find_display_font(24)

        sub_txt = "SUBSCRIBE"
        if btn_font is not None:
            bb = draw.textbbox((0, 0), sub_txt, font=btn_font)
            tw = bb[2] - bb[0]
            th = bb[3] - bb[1]
            draw.text((bx0 + 96 + (btn_w - 118 - tw) // 2, by0 + (btn_h - th) // 2 - 4), sub_txt, fill=(255, 255, 255, 255), font=btn_font)

        h_txt = (handle or DEFAULT_SUBSCRIBE_HANDLE).strip()
        if handle_font is not None:
            h_size = 48 if len(h_txt) <= 18 else 38
            hf = _find_display_font(h_size)
            bb = draw.textbbox((0, 0), h_txt, font=hf)
            tw = bb[2] - bb[0]
            draw.text(((card_w - tw) // 2, 168), h_txt, fill=(255, 255, 255, 255), font=hf)

        tag_txt = "DAILY MINDSET & MOTIVATION"
        if sub_font is not None:
            bb = draw.textbbox((0, 0), tag_txt, font=sub_font)
            tw = bb[2] - bb[0]
            draw.text(((card_w - tw) // 2, 244), tag_txt, fill=(215, 215, 225, 235), font=sub_font)

        arr = np.asarray(img, dtype=np.uint8)
        bgr = arr[:, :, [2, 1, 0]].copy()
        alpha = (arr[:, :, 3].astype(np.float32) / 255.0)[:, :, None]
        return bgr, alpha

    # OpenCV fallback if Pillow is unavailable
    bgr = np.full((card_h, card_w, 3), 16, dtype=np.uint8)
    cv2.rectangle(bgr, (8, 8), (card_w - 8, card_h - 8), (45, 30, 255), 4)
    cv2.rectangle(bgr, (card_w // 2 - 180, 48), (card_w // 2 + 180, 134), (45, 30, 255), -1)
    cv2.putText(bgr, "SUBSCRIBE", (card_w // 2 - 125, 108), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3, cv2.LINE_AA)
    cv2.putText(bgr, (handle or DEFAULT_SUBSCRIBE_HANDLE), (card_w // 2 - 220, 210), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 3, cv2.LINE_AA)
    cv2.putText(bgr, "DAILY MINDSET & MOTIVATION", (card_w // 2 - 210, 272), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (215, 215, 225), 2, cv2.LINE_AA)
    alpha = np.ones((card_h, card_w, 1), dtype=np.float32) * 0.94
    return bgr, alpha


# =====================================================================
# FLAGSHIP STYLES: editorial_depth_hud & focus_box_dark_glow
# =====================================================================

_TYPO_FONT_CACHE: dict[tuple[str, int], Any] = {}
_ANTON_FONT_PATHS = (
    "/usr/local/share/fonts/editorial/Anton.ttf",
    "/usr/local/share/fonts/editorial/ArchivoBlack.ttf",
    "/usr/local/share/fonts/editorial/Montserrat-Black.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)
_SCRIPT_FONT_PATHS = (
    "/usr/local/share/fonts/editorial/PinyonScript.ttf",
    "/usr/local/share/fonts/editorial/PlayfairDisplay-Italic.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-BoldItalic.ttf",
)
_SANS_FONT_PATHS = (
    "/usr/local/share/fonts/editorial/Montserrat-Bold.ttf",
    "/usr/local/share/fonts/editorial/Montserrat-ExtraBold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)
_MONO_FONT_PATHS = (
    "/usr/local/share/fonts/editorial/JetBrainsMono.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
)

_DEPTH_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "so", "as", "at", "by", "for",
    "in", "of", "on", "to", "up", "is", "am", "are", "was", "were", "be", "been",
    "it", "its", "this", "that", "these", "those", "with", "from", "into", "about",
    "they", "them", "their", "we", "our", "you", "your", "he", "she", "him", "her",
    "have", "has", "had", "do", "does", "did", "will", "would", "can", "could",
    "should", "just", "very", "like", "then", "than", "when", "what", "who",
})
_SCRIPT_ACCENT_WORDS = frozenset({
    "one", "truth", "focus", "time", "life", "mind", "never", "always", "fear",
    "power", "real", "pain", "dream", "win", "self", "why", "only", "you", "soul",
    "hope", "work", "calm", "fire", "love", "free", "wait", "stop", "now",
})


def _load_font_from_paths(paths: tuple[str, ...], size: int) -> Any:
    if ImageFont is None:
        return None
    key = (paths[0], int(size))
    if key in _TYPO_FONT_CACHE:
        return _TYPO_FONT_CACHE[key]
    for fp in paths:
        if Path(fp).exists():
            try:
                fnt = ImageFont.truetype(fp, size=max(10, int(size)))
                _TYPO_FONT_CACHE[key] = fnt
                return fnt
            except Exception:
                continue
    try:
        fnt = ImageFont.load_default()
    except Exception:
        fnt = None
    _TYPO_FONT_CACHE[key] = fnt
    return fnt


def _compute_audio_rms_per_frame(wav_path: Path, out_fps: int, total_frames: int) -> Any:
    """Compute normalized per-frame RMS energy (0.0-1.0) directly from exact voice WAV."""
    if np is None or total_frames <= 0 or not wav_path.exists():
        return np.zeros(max(1, total_frames), dtype=np.float32) if np is not None else [0.0]
    try:
        with wave.open(str(wav_path), "rb") as wf:
            sr = wf.getframerate()
            n_ch = wf.getnchannels()
            sw = wf.getsampwidth()
            raw = wf.readframes(wf.getnframes())
        if sw != 2 or not raw:
            return np.zeros(total_frames, dtype=np.float32)
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if n_ch > 1:
            samples = samples.reshape(-1, n_ch).mean(axis=1)
        win = max(1, int(round(sr / max(out_fps, 1))))
        rms = np.zeros(total_frames, dtype=np.float32)
        for idx in range(total_frames):
            i0 = idx * win
            i1 = min(len(samples), i0 + win)
            if i1 > i0:
                rms[idx] = float(np.sqrt(np.mean(samples[i0:i1] ** 2)))
        peak = float(np.percentile(rms, 97)) if len(rms) > 4 else float(rms.max() or 1.0)
        if peak > 1e-5:
            rms = np.clip(rms / peak, 0.0, 1.0)
        return rms
    except Exception:
        return np.zeros(total_frames, dtype=np.float32)


def _extract_face_info(detection: Any, src_w: int, src_h: int) -> dict[str, Any]:
    """Extract bounding box + MediaPipe FaceDetection keypoints in decoded frame coordinates."""
    loc = detection.location_data
    bb = loc.relative_bounding_box
    fx = float(bb.xmin * src_w)
    fy = float(bb.ymin * src_h)
    fw = float(bb.width * src_w)
    fh = float(bb.height * src_h)
    kps: list[tuple[float, float]] = []
    if hasattr(loc, "relative_keypoints") and loc.relative_keypoints:
        for kp in loc.relative_keypoints:
            kps.append((float(kp.x * src_w), float(kp.y * src_h)))
    # MediaPipe FaceDetection keypoint indices:
    # 0=right_eye, 1=left_eye, 2=nose_tip, 3=mouth_center, 4=right_ear, 5=left_ear
    right_eye = kps[0] if len(kps) > 0 else (fx + fw * 0.32, fy + fh * 0.36)
    left_eye = kps[1] if len(kps) > 1 else (fx + fw * 0.68, fy + fh * 0.36)
    nose = kps[2] if len(kps) > 2 else (fx + fw * 0.50, fy + fh * 0.56)
    mouth = kps[3] if len(kps) > 3 else (fx + fw * 0.50, fy + fh * 0.74)
    right_ear = kps[4] if len(kps) > 4 else (fx + fw * 0.05, fy + fh * 0.45)
    left_ear = kps[5] if len(kps) > 5 else (fx + fw * 0.95, fy + fh * 0.45)
    return {
        "box": (fx, fy, fw, fh),
        "right_eye": right_eye,
        "left_eye": left_eye,
        "nose": nose,
        "mouth": mouth,
        "right_ear": right_ear,
        "left_ear": left_ear,
    }


def _clean_caption_word(raw: str) -> str:
    import re as _re
    s = _re.sub(r"[^A-Za-z0-9'’\-]+", "", str(raw or "")).strip()
    return s


def _build_editorial_depth_beats(
    words: list[dict[str, Any]] | None,
    clip_start: float,
    clip_end: float,
) -> list[dict[str, Any]]:
    """Group frame-accurate words into kinetic hero-word depth beats for editorial_depth_hud."""
    if not words:
        return []
    duration = max(1.0, float(clip_end) - float(clip_start))
    rel: list[dict[str, Any]] = []
    for item in words:
        txt = _clean_caption_word(str(item.get("word") or ""))
        if not txt:
            continue
        ws = max(0.0, float(item.get("start") or 0.0) - clip_start)
        we = min(duration, max(ws + 0.05, float(item.get("end") or ws + 0.12) - clip_start))
        if ws >= duration - 0.05:
            continue
        rel.append({"word": txt, "start": ws, "end": we})

    if not rel:
        return []

    # Group into crisp 1-3 word beats so giant hero word stays punchy & readable behind head
    groups: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for w in rel:
        if cur:
            gap = w["start"] - cur[-1]["end"]
            prev_is_strong = cur[-1]["word"].lower() not in _DEPTH_STOPWORDS and len(cur[-1]["word"]) >= 4
            if gap > 0.34 or len(cur) >= 3 or (len(cur) >= 2 and prev_is_strong and w["word"].lower() not in _DEPTH_STOPWORDS):
                groups.append(cur)
                cur = []
        cur.append(w)
    if cur:
        groups.append(cur)

    beats: list[dict[str, Any]] = []
    script_used = 0
    for gi, grp in enumerate(groups):
        b_start = grp[0]["start"]
        b_end = groups[gi + 1][0]["start"] if gi + 1 < len(groups) else duration
        b_end = max(b_start + 0.18, min(duration, b_end))
        # Pick strongest word in group as massive hero behind speaker
        hero_idx = max(
            range(len(grp)),
            key=lambda i: (
                0 if grp[i]["word"].lower() in _DEPTH_STOPWORDS else 1,
                len(grp[i]["word"]),
            ),
        )
        hero_raw = grp[hero_idx]["word"]
        hero_l = hero_raw.lower()
        connectors_before = " ".join(x["word"].upper() for x in grp[:hero_idx]).strip()
        connectors_after = " ".join(x["word"].upper() for x in grp[hero_idx + 1 :]).strip()
        connector = f"{connectors_before} {connectors_after}".strip()
        # Use sweeping white calligraphy accent 2-3 times per clip on key emotional words
        use_script = (
            (hero_l in _SCRIPT_ACCENT_WORDS and script_used < 3 and gi > 0 and gi % 3 == 1)
            or (script_used < 2 and len(hero_raw) in (3, 4, 5) and hero_l not in _DEPTH_STOPWORDS and gi > 2 and gi % 6 == 0)
        )
        if use_script:
            script_used += 1
            mode = "script"
            color_rgb = (255, 255, 255)
        else:
            mode = "hero"
            # Alternate vivid deep red (#E50914) and pure crisp white (#FFFFFF)
            color_rgb = (229, 9, 20) if (gi % 2 == 0) else (255, 255, 255)
        beats.append({
            "start": b_start,
            "end": b_end,
            "hero": hero_raw.upper() if mode == "hero" else hero_raw.capitalize(),
            "connector": connector,
            "mode": mode,
            "color_rgb": color_rgb,
        })
    return beats


def _render_depth_text_rgba(
    width: int,
    height: int,
    hero_text: str,
    connector_text: str,
    mode: str,
    color_rgb: tuple[int, int, int],
) -> tuple[Any, Any]:
    """Render massive hero word + optional white pill connector onto RGBA layer (BGR + alpha)."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    text_str = hero_text or "FOCUS"

    if mode == "script":
        font_sz = 230
        fnt = _load_font_from_paths(_SCRIPT_FONT_PATHS, font_sz)
        while fnt is not None and font_sz > 110:
            bbox = draw.textbbox((0, 0), text_str, font=fnt)
            if bbox[2] - bbox[0] <= width - 70:
                break
            font_sz -= 14
            fnt = _load_font_from_paths(_SCRIPT_FONT_PATHS, font_sz)
    else:
        # Ultra-bold condensed Anton stretched wide across letterbox window (matching NOBODY ref)
        font_sz = 380
        fnt = _load_font_from_paths(_ANTON_FONT_PATHS, font_sz)
        while fnt is not None and font_sz > 130:
            bbox = draw.textbbox((0, 0), text_str, font=fnt)
            if bbox[2] - bbox[0] <= width - 38 and bbox[3] - bbox[1] <= height - 60:
                break
            font_sz -= 16
            fnt = _load_font_from_paths(_ANTON_FONT_PATHS, font_sz)

    if fnt is not None:
        bbox = draw.textbbox((0, 0), text_str, font=fnt)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        tx = (width - tw) // 2 - bbox[0]
        ty = (height - th) // 2 - bbox[1] - 42
        # Subtle shadow behind giant white/red letters for richer separation
        if mode == "script":
            draw.text((tx + 3, ty + 5), text_str, font=fnt, fill=(0, 0, 0, 140))
        draw.text((tx, ty), text_str, font=fnt, fill=(color_rgb[0], color_rgb[1], color_rgb[2], 255))

    # Build foreground connector tag layer (drawn lightly over hero letters if red)
    fg_img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    if connector_text:
        fg_draw = ImageDraw.Draw(fg_img)
        c_font = _load_font_from_paths(_SANS_FONT_PATHS, 34)
        if c_font is not None:
            cb = fg_draw.textbbox((0, 0), connector_text, font=c_font)
            cw, ch = cb[2] - cb[0], cb[3] - cb[1]
            cx = (width - cw) // 2 - cb[0]
            cy = int(height * 0.14)
            is_red_bg = mode == "hero" and color_rgb[0] > 180 and color_rgb[1] < 60
            if is_red_bg:
                pad_x, pad_y = 20, 8
                rx0, ry0 = (width - cw) // 2 - pad_x, cy + cb[1] - pad_y
                rx1, ry1 = (width + cw) // 2 + pad_x, cy + cb[3] + pad_y
                fg_draw.rounded_rectangle((rx0, ry0, rx1, ry1), radius=6, fill=(255, 255, 255, 245))
                fg_draw.text((cx, cy), connector_text, font=c_font, fill=(10, 10, 12, 255))
            else:
                fg_draw.text((cx + 2, cy + 2), connector_text, font=c_font, fill=(0, 0, 0, 180))
                fg_draw.text((cx, cy), connector_text, font=c_font, fill=(245, 245, 248, 245))

    arr_back = np.array(img, dtype=np.uint8)
    arr_fg = np.array(fg_img, dtype=np.uint8)
    back_bgr = arr_back[:, :, [2, 1, 0]].copy()
    back_a = (arr_back[:, :, 3:4].astype(np.float32) / 255.0)
    fg_bgr = arr_fg[:, :, [2, 1, 0]].copy()
    fg_a = (arr_fg[:, :, 3:4].astype(np.float32) / 255.0)
    return (back_bgr, back_a), (fg_bgr, fg_a)


def _build_two_tier_chunks(
    words: list[dict[str, Any]] | None,
    clip_start: float,
    clip_end: float,
) -> list[dict[str, Any]]:
    """Build punchy 3-5 word English two-tier chunks for focus_box_dark_glow."""
    if not words:
        return []
    duration = max(1.0, float(clip_end) - float(clip_start))
    rel: list[dict[str, Any]] = []
    for item in words:
        txt = _clean_caption_word(str(item.get("word") or ""))
        if not txt:
            continue
        ws = max(0.0, float(item.get("start") or 0.0) - clip_start)
        we = min(duration, max(ws + 0.05, float(item.get("end") or ws + 0.12) - clip_start))
        if ws >= duration - 0.05:
            continue
        rel.append({"word": txt.upper(), "start": ws, "end": we})
    if not rel:
        return []

    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for w in rel:
        if cur and (len(cur) >= 5 or w["start"] - cur[-1]["end"] > 0.40 or sum(len(x["word"]) + 1 for x in cur) + len(w["word"]) > 28):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)

    out: list[dict[str, Any]] = []
    for ci, ch in enumerate(chunks):
        c_start = ch[0]["start"]
        c_end = chunks[ci + 1][0]["start"] if ci + 1 < len(chunks) else duration
        c_end = max(c_start + 0.25, min(duration, c_end))
        toks = [x["word"] for x in ch]
        if len(toks) <= 2:
            hero = " ".join(toks)
            sub = ""
        elif len(toks) == 3:
            hero = " ".join(toks[:2])
            sub = toks[2]
        elif len(toks) == 4:
            hero = " ".join(toks[:2])
            sub = " ".join(toks[2:])
        else:
            hero = " ".join(toks[:3])
            sub = " ".join(toks[3:])
        out.append({"start": c_start, "end": c_end, "hero": hero, "sub": sub})
    return out


def _render_two_tier_caption_rgba(width: int, hero_text: str, sub_text: str) -> tuple[Any, Any]:
    """Render #FF1A1A dark-red vertical-gradient + outer red glow hero line + white supporting line."""
    cap_h = 310
    img = Image.new("RGBA", (width, cap_h), (0, 0, 0, 0))
    hero = (hero_text or "").upper().strip()
    sub = (sub_text or "").upper().strip()

    if hero:
        h_size = 112
        hfnt = _load_font_from_paths(_ANTON_FONT_PATHS, h_size)
        probe = ImageDraw.Draw(img)
        while hfnt is not None and h_size > 58:
            hb = probe.textbbox((0, 0), hero, font=hfnt)
            if hb[2] - hb[0] <= width - 92:
                break
            h_size -= 6
            hfnt = _load_font_from_paths(_ANTON_FONT_PATHS, h_size)

        if hfnt is not None:
            hb = probe.textbbox((0, 0), hero, font=hfnt)
            hw, hh = hb[2] - hb[0], hb[3] - hb[1]
            hx = (width - hw) // 2 - hb[0]
            hy = 62 - hb[1]

            # Build alpha mask of hero text for true vertical red gradient & soft outer glow
            mask_im = Image.new("L", (width, cap_h), 0)
            ImageDraw.Draw(mask_im).text((hx, hy), hero, font=hfnt, fill=255)
            mask_arr = np.array(mask_im, dtype=np.float32) / 255.0

            # Outer red glow pass via fast OpenCV Gaussian blur
            glow_a = cv2.GaussianBlur(mask_arr, (31, 31), 9.0)
            glow_a = np.clip(glow_a * 0.85, 0.0, 1.0)
            canvas_rgba = np.zeros((cap_h, width, 4), dtype=np.float32)
            # Glow color: vivid crimson #FF1A1A (RGB)
            canvas_rgba[:, :, 0] += 255.0 * glow_a
            canvas_rgba[:, :, 1] += 22.0 * glow_a
            canvas_rgba[:, :, 2] += 22.0 * glow_a
            canvas_rgba[:, :, 3] = np.maximum(canvas_rgba[:, :, 3], glow_a * 215.0)

            # True vertical gradient inside letter glyph: #FF3B3B top -> #FF1414 mid -> #8C0000 bottom
            y0_g = max(0, hy + hb[1])
            y1_g = min(cap_h, y0_g + max(1, hh))
            grad_t = np.zeros((cap_h, 1), dtype=np.float32)
            grad_t[y0_g:y1_g, 0] = np.linspace(0.0, 1.0, max(1, y1_g - y0_g), dtype=np.float32)
            grad_t[y1_g:, 0] = 1.0
            r_col = 255.0 - 90.0 * grad_t
            g_col = 52.0 * (1.0 - grad_t) ** 1.4
            b_col = 38.0 * (1.0 - grad_t) ** 1.8

            inv_m = 1.0 - mask_arr
            canvas_rgba[:, :, 0] = canvas_rgba[:, :, 0] * inv_m + r_col * mask_arr
            canvas_rgba[:, :, 1] = canvas_rgba[:, :, 1] * inv_m + g_col * mask_arr
            canvas_rgba[:, :, 2] = canvas_rgba[:, :, 2] * inv_m + b_col * mask_arr
            canvas_rgba[:, :, 3] = np.maximum(canvas_rgba[:, :, 3], mask_arr * 255.0)
            img = Image.fromarray(np.clip(canvas_rgba, 0, 255).astype(np.uint8), mode="RGBA")
            sub_y_anchor = min(cap_h - 68, y1_g + 22)
        else:
            sub_y_anchor = 175
    else:
        sub_y_anchor = 120

    if sub:
        s_size = 44
        sfnt = _load_font_from_paths(_SANS_FONT_PATHS, s_size)
        draw = ImageDraw.Draw(img)
        while sfnt is not None and s_size > 26:
            sb = draw.textbbox((0, 0), sub, font=sfnt)
            if sb[2] - sb[0] <= width - 110:
                break
            s_size -= 3
            sfnt = _load_font_from_paths(_SANS_FONT_PATHS, s_size)
        if sfnt is not None:
            sb = draw.textbbox((0, 0), sub, font=sfnt)
            sw = sb[2] - sb[0]
            sx = (width - sw) // 2 - sb[0]
            sy = sub_y_anchor - sb[1]
            # Crisp dark drop shadow behind white supporting line
            draw.text((sx + 2, sy + 3), sub, font=sfnt, fill=(0, 0, 0, 215))
            draw.text((sx, sy), sub, font=sfnt, fill=(255, 255, 255, 255))

    arr = np.array(img, dtype=np.uint8)
    bgr = arr[:, :, [2, 1, 0]].copy()
    alpha = (arr[:, :, 3:4].astype(np.float32) / 255.0)
    return bgr, alpha


def _init_dust_particles(count: int = 85, seed: int = 42) -> list[tuple[float, float, float, float, float]]:
    """Deterministic falling white dust/streak particles: (x0, y0, speed_y, length, alpha)."""
    rng = np.random.default_rng(seed)
    particles = []
    for _ in range(count):
        particles.append((
            float(rng.uniform(0.0, 1.0)),
            float(rng.uniform(0.0, 1.0)),
            float(rng.uniform(0.05, 0.24)),
            float(rng.uniform(1.0, 32.0)),  # mix of tiny dust specks & angled falling streaks
            float(rng.uniform(0.18, 0.62)),
        ))
    return particles


def _draw_dust_overlay(canvas: Any, rel_t: float, particles: list[tuple[float, float, float, float, float]]) -> None:
    """Draw low-opacity falling white dust & angled streak particles matching dark-glow ref."""
    h, w = canvas.shape[:2]
    layer = np.zeros_like(canvas)
    for x0, y0, sy, length, alpha in particles:
        px = int(((x0 + rel_t * 0.015 * (1.0 if sy > 0.14 else -0.6)) % 1.0) * w)
        py = int(((y0 + rel_t * sy) % 1.0) * h)
        col_v = int(255 * alpha)
        if length <= 4.0:
            cv2.circle(layer, (px, py), max(1, int(length * 0.6)), (col_v, col_v, col_v), -1, cv2.LINE_AA)
        else:
            dx = int(length * 0.22)
            dy = int(length)
            cv2.line(layer, (px, py), (px - dx, py + dy), (col_v, col_v, col_v), 1, cv2.LINE_AA)
    cv2.addWeighted(canvas, 1.0, layer, 0.55, 0.0, dst=canvas)


def _draw_editorial_node_hud(
    canvas: Any,
    bx1: int,
    by1: int,
    bx2: int,
    by2: int,
    win_y0: int,
    win_h: int,
    out_w: int,
    rel_t: float,
    kps_canvas: dict[str, tuple[int, int]],
) -> None:
    """Render ultra-clean #E50914 face tracking box + inner alignment bar + white dotted node graph."""
    hud_red = (20, 9, 229)  # BGR for #E50914
    dim_red = (24, 14, 165)
    white_soft = (232, 232, 238)
    win_y1 = win_y0 + win_h

    # Subtle outer face box & crisp L-shaped red corner brackets
    cv2.rectangle(canvas, (bx1, by1), (bx2, by2), dim_red, 1, cv2.LINE_AA)
    _draw_corner_box(canvas, bx1 - 10, by1 - 10, bx2 + 10, by2 + 10, hud_red, 26, 2)

    # Vertical inner alignment column down face center (signature look from ref image)
    fcx = (bx1 + bx2) // 2
    col_w = max(18, int((bx2 - bx1) * 0.16))
    cv2.rectangle(canvas, (fcx - col_w, by1 + 6), (fcx + col_w, by2 - 6), hud_red, 1, cv2.LINE_AA)

    # Subtle red corner brackets framing the horizontal letterbox window
    _draw_corner_box(canvas, 34, win_y0 + 18, out_w - 34, win_y1 - 18, dim_red, 28, 1)

    # Compute live tracked node vertices
    top_node = (fcx, max(win_y0 - 44, by1 - 54))
    left_pt = kps_canvas.get("right_ear", (bx1, (by1 + by2) // 2))
    right_pt = kps_canvas.get("left_ear", (bx2, (by1 + by2) // 2))
    left_anchor = (max(88, bx1 - 175), min(win_y1 - 65, by1 + int((by2 - by1) * 0.62)))
    right_anchor = (min(out_w - 135, bx2 + 135), min(win_y1 - 65, by1 + int((by2 - by1) * 0.64)))

    # Ultra-thin white dotted/dashed node connectors
    _draw_dotted_line(canvas, (fcx, by1), top_node, (195, 195, 205), 1, 8)
    _draw_dotted_line(canvas, left_pt, left_anchor, (180, 180, 190), 1, 8)
    _draw_dotted_line(canvas, right_pt, right_anchor, (180, 180, 190), 1, 8)
    _draw_dotted_line(canvas, top_node, left_pt, (130, 130, 145), 1, 10)
    _draw_dotted_line(canvas, top_node, right_pt, (130, 130, 145), 1, 10)

    # Tiny crisp square vertices
    for pt in (top_node, left_anchor, right_anchor):
        cv2.rectangle(canvas, (pt[0] - 3, pt[1] - 3), (pt[0] + 3, pt[1] + 3), white_soft, -1)
    # Small corner reticle around top node
    _draw_corner_box(canvas, top_node[0] - 18, top_node[1] - 16, top_node[0] + 18, top_node[1] + 16, hud_red, 9, 1)

    # Live dynamic monospace coordinate readouts
    mono_fnt = cv2.FONT_HERSHEY_PLAIN
    cv2.putText(canvas, f"x: {top_node[0]}  y: {top_node[1]}", (top_node[0] - 58, top_node[1] - 24), mono_fnt, 1.15, white_soft, 1, cv2.LINE_AA)
    cv2.putText(canvas, f"x: {left_anchor[0]}  y: {left_anchor[1]}", (max(18, left_anchor[0] - 26), left_anchor[1] - 12), mono_fnt, 1.05, (210, 210, 218), 1, cv2.LINE_AA)
    cv2.putText(canvas, f"x: {right_anchor[0]}  y: {right_anchor[1]}", (max(18, min(out_w - 165, right_anchor[0] - 42)), right_anchor[1] - 12), mono_fnt, 1.05, (210, 210, 218), 1, cv2.LINE_AA)


def _apply_focus_eye_box_hud(
    canvas: Any,
    eye_box: tuple[int, int, int, int],
    rel_t: float,
    rms_val: float,
    frame_idx: int,
) -> None:
    """Draw white camera viewfinder FOCUS box around eyes with scanlines + micro glitch + peak glow INSIDE ONLY."""
    h, w = canvas.shape[:2]
    x1, y1, x2, y2 = eye_box
    x1 = max(24, min(w - 140, x1))
    y1 = max(48, min(h - 140, y1))
    x2 = max(x1 + 110, min(w - 24, x2))
    y2 = max(y1 + 64, min(h - 48, y2))

    roi = canvas[y1:y2, x1:x2].astype(np.float32)
    rh, rw = roi.shape[:2]
    if rh < 10 or rw < 10:
        return

    # 1. Subtle horizontal scanlines inside bounding box ONLY
    sl = np.ones((rh, 1, 1), dtype=np.float32)
    sl[::3, 0, 0] = 0.78
    sl[1::3, 0, 0] = 1.06
    roi *= sl

    # 2. Soft glowing highlight bloom synced to live audio RMS peaks
    glow_strength = 0.08 + 0.28 * (rms_val ** 1.6)
    roi = roi * (1.0 + glow_strength) + (18.0 * glow_strength)

    # 3. Occasional micro digital glitch blocks (white/gray pixel shifts on audio peaks!)
    if rms_val > 0.56 or (frame_idx % 23 in (0, 1)):
        rng = np.random.default_rng(frame_idx * 97 + 13)
        n_blocks = 3 + int(rms_val * 6)
        for _ in range(n_blocks):
            bh = int(rng.integers(max(4, rh // 14), max(8, rh // 4)))
            bw = int(rng.integers(max(18, rw // 7), max(32, rw // 2)))
            by = int(rng.integers(0, max(1, rh - bh)))
            bx = int(rng.integers(0, max(1, rw - bw)))
            shift_val = float(rng.uniform(190.0, 255.0))
            alpha_g = float(rng.uniform(0.18, 0.52) * max(0.55, rms_val))
            roi[by : by + bh, bx : bx + bw] = roi[by : by + bh, bx : bx + bw] * (1.0 - alpha_g) + shift_val * alpha_g
        # Subtle 1-row horizontal RGB tear inside eye box
        ty = int(rng.integers(4, max(6, rh - 6)))
        sh_px = int(rng.integers(-14, 15))
        if sh_px != 0:
            roi[ty : min(rh, ty + 4)] = np.roll(roi[ty : min(rh, ty + 4)], sh_px, axis=1)

    canvas[y1:y2, x1:x2] = np.clip(roi, 0, 255).astype(np.uint8)

    # Crisp thin white camera viewfinder border + left/right crosshair ticks
    white = (245, 245, 250)
    cv2.rectangle(canvas, (x1, y1), (x2, y2), white, 2, cv2.LINE_AA)
    mid_y = (y1 + y2) // 2
    cv2.line(canvas, (x1 - 11, mid_y), (x1 + 11, mid_y), white, 2, cv2.LINE_AA)
    cv2.line(canvas, (x2 - 11, mid_y), (x2 + 11, mid_y), white, 2, cv2.LINE_AA)
    # Tracked-out uppercase "FOCUS" label on top-left corner
    label = "F O C U S"
    cv2.putText(canvas, label, (x1 + 2, max(28, y1 - 14)), cv2.FONT_HERSHEY_SIMPLEX, 0.72, white, 2, cv2.LINE_AA)


def _apply_grunge_charcoal_outro(width: int, height: int, title_text: str, handle: str, progress: float) -> Any:
    """Minimal dark charcoal grunge frame with subtle film scratches + wide-tracked uppercase title."""
    frame = np.full((height, width, 3), 18, dtype=np.float32)
    rng = np.random.default_rng(int(progress * 18) + 77)
    grain = rng.integers(-6, 7, size=(height // 4, width // 4, 1), dtype=np.int16).astype(np.float32)
    frame += cv2.resize(grain, (width, height), interpolation=cv2.INTER_NEAREST)[:, :, None]
    out = np.clip(frame, 0, 255).astype(np.uint8)
    # Subtle vertical film scratches
    for _ in range(3):
        sx = int(rng.integers(60, width - 60))
        cv2.line(out, (sx, 0), (sx + int(rng.integers(-6, 7)), height), (38, 38, 42), 1)
    # Wide-tracked minimal uppercase title + handle
    pil_im = Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil_im)
    t_fnt = _load_font_from_paths(_SANS_FONT_PATHS, 38)
    h_fnt = _load_font_from_paths(_MONO_FONT_PATHS, 26)
    tracked = " ".join(list((title_text or "STAY FOCUSED").upper()[:18]))
    if t_fnt is not None:
        tb = draw.textbbox((0, 0), tracked, font=t_fnt)
        draw.text(((width - (tb[2] - tb[0])) // 2, height // 2 - 42), tracked, font=t_fnt, fill=(238, 238, 242))
    if handle and h_fnt is not None:
        hb = draw.textbbox((0, 0), handle, font=h_fnt)
        draw.text(((width - (hb[2] - hb[0])) // 2, height // 2 + 26), handle, font=h_fnt, fill=(229, 9, 20))
    res_bgr = cv2.cvtColor(np.array(pil_im), cv2.COLOR_RGB2BGR)
    fade = min(1.0, progress / 0.22) * min(1.0, max(0.0, (1.0 - progress) / 0.25))
    return (res_bgr.astype(np.float32) * fade).astype(np.uint8)


def _probe_source_video_info(source_video: Path) -> tuple[int, int, float, float]:
    """Probe (width, height, fps, duration_sec) from source video via ffprobe."""
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height,r_frame_rate:format=duration",
        "-of", "json",
        str(source_video),
    ]
    try:
        raw = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
        data = json.loads(raw)
        stream = (data.get("streams") or [{}])[0]
        w = int(stream.get("width") or 1920)
        h = int(stream.get("height") or 1080)
        rate = str(stream.get("r_frame_rate") or "30/1")
        if "/" in rate:
            num, den = rate.split("/", 1)
            fps = float(num) / max(float(den), 1.0)
        else:
            fps = float(rate)
        dur = float((data.get("format") or {}).get("duration") or 0.0)
        if not math.isfinite(fps) or fps <= 1.0:
            fps = 30.0
        return w, h, fps, max(0.0, dur)
    except Exception:
        return 0, 0, 0.0, 0.0


def _prepare_exact_voice_wav(
    source_video: Path,
    output_wav: Path,
    clip_start: float,
    exact_dur: float,
    target_lufs: float,
    sample_rate: int = 48000,
) -> Path:
    """Extract & normalize clip voice to an exact-length 48kHz stereo PCM WAV without loudnorm truncation.

    Key fixes over inline single-pass loudnorm+amix:
      1. Reads +1.5s extra lookahead headroom so loudnorm never drops trailing spoken words at EOF.
      2. Places aresample=48000:async=1:first_pts=0 AFTER loudnorm (loudnorm outputs 192 kHz internally!).
      3. Uses asetpts=PTS-STARTPTS to eliminate YouTube AAC/Opus start-offset drift.
      4. Fades out gently over only the last 0.12s so every spoken syllable stays loud & clear.
    """
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    input_dur = max(exact_dur + 1.5, exact_dur)
    fade_out_st = max(0.0, exact_dur - 0.12)

    filter_candidates = [
        (
            "loudnorm",
            f"aresample={sample_rate}:async=1:first_pts=0,asetpts=PTS-STARTPTS,"
            f"loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11,"
            f"aresample={sample_rate}:async=1:first_pts=0,"
            f"apad=whole_dur={exact_dur:.3f},atrim=0:{exact_dur:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d=0.08,afade=t=out:st={fade_out_st:.3f}:d=0.12",
        ),
        (
            "dynaudnorm",
            f"aresample={sample_rate}:async=1:first_pts=0,asetpts=PTS-STARTPTS,"
            f"dynaudnorm=f=150:g=15:p=0.92:m=10:s=12,alimiter=limit=0.92,"
            f"aresample={sample_rate}:async=1:first_pts=0,"
            f"apad=whole_dur={exact_dur:.3f},atrim=0:{exact_dur:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d=0.08,afade=t=out:st={fade_out_st:.3f}:d=0.12",
        ),
    ]

    last_err = ""
    for label, af_chain in filter_candidates:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{clip_start:.3f}",
            "-i", str(source_video),
            "-t", f"{input_dur:.3f}",
            "-vn", "-map", "0:a:0",
            "-af", af_chain,
            "-ar", str(sample_rate),
            "-ac", "2",
            "-c:a", "pcm_s16le",
            str(output_wav),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0 and output_wav.exists() and output_wav.stat().st_size > 2048:
            try:
                with wave.open(str(output_wav), "rb") as wf:
                    wav_dur = wf.getnframes() / max(float(wf.getframerate()), 1.0)
                if wav_dur >= exact_dur - 0.15:
                    logger.info("Prepared exact voice WAV (%s): %.2fs (target=%.2fs)", label, wav_dur, exact_dur)
                    return output_wav
                logger.warning("Voice WAV (%s) short (%.2fs < %.2fs); trying fallback.", label, wav_dur, exact_dur)
            except Exception:
                return output_wav
        else:
            last_err = (res.stderr or "").strip()[-400:]
            logger.warning("Voice WAV extraction (%s) failed: %s", label, last_err)

    raise RuntimeError(f"Failed to extract full clip audio track ({last_err})")


def _read_exact_bytes(stream: Any, n_bytes: int) -> bytes:
    """Read exactly n_bytes from a binary pipe (handles partial reads safely)."""
    buf = bytearray()
    while len(buf) < n_bytes:
        chunk = stream.read(n_bytes - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def render_composited_style_mp4(
    source_video: Path,
    output_mp4: Path,
    ass_path: Path,
    clip_start: float,
    clip_end: float,
    style_id: str,
    settings: Settings,
    sfx_wav: Path | None = None,
    crf: int = 23,
    text_roll_windows: list[tuple[float, float]] | None = None,
    words: list[dict[str, Any]] | None = None,
    subscribe_handle: str = DEFAULT_SUBSCRIBE_HANDLE,
) -> Path:
    """Composite visual styles frame-by-frame via FFmpeg/OpenCV + MediaPipe + Pillow with locked A/V sync."""
    if cv2 is None or np is None:
        raise RuntimeError("OpenCV and NumPy are required for multi-style compositing.")

    out_w = int(settings.output_width)
    out_h = int(settings.output_height)
    out_fps = 60 if style_id in HIGH_FPS_STYLES else int(settings.output_fps)
    duration = max(1.0, clip_end - clip_start)
    clean_handle = (subscribe_handle or "").strip()
    popup_sec = (1.8 if style_id == "editorial_depth_hud" else 2.2) if clean_handle else 0.0
    outro_sec = 1.2 if style_id in ("hud_tracker", "hud_tracker_shutter", "editorial_depth_hud") else (0.75 if style_id in ("editorial_broll", "text_roll_broll", "vanish_text_cinema", "constant_pressure_blur", "focus_box_dark_glow") else 0.55)
    windows = text_roll_windows or []
    phrase_spans = _build_phrase_spans(words, clip_start, clip_end) if style_id == "constant_pressure_blur" else []
    halation_cache: dict[tuple[str, ...], tuple[Any, Any, Any]] = {}
    depth_beats = _build_editorial_depth_beats(words, clip_start, clip_end) if style_id == "editorial_depth_hud" else []
    depth_layer_cache: dict[int, tuple[tuple[Any, Any], tuple[Any, Any]]] = {}
    two_tier_chunks = _build_two_tier_chunks(words, clip_start, clip_end) if style_id == "focus_box_dark_glow" else []
    two_tier_cache: dict[int, tuple[Any, Any]] = {}
    dust_particles = _init_dust_particles(count=95, seed=107) if style_id == "focus_box_dark_glow" else []

    # Probe exact source geometry & duration via ffprobe (fallback to OpenCV)
    src_w, src_h, src_fps, src_dur = _probe_source_video_info(source_video)
    if src_dur > 0 and clip_start + duration > src_dur:
        clamped = max(1.0, src_dur - clip_start)
        logger.warning("Clamping clip duration %.2fs -> %.2fs to match source video end (%.2fs).", duration, clamped, src_dur)
        duration = clamped
        clip_end = clip_start + duration

    total_frames = max(1, int(round(duration * out_fps)))
    exact_content_dur = total_frames / max(float(out_fps), 1.0)
    popup_frames = int(round(popup_sec * out_fps))
    total_out_duration = (total_frames + popup_frames) / max(float(out_fps), 1.0)

    # Pre-extract exact-length, loudnorm-normalized 48kHz stereo voice WAV (zero cutoff / drift!)
    voice_wav = output_mp4.with_suffix(".voice.wav")
    _prepare_exact_voice_wav(
        source_video=source_video,
        output_wav=voice_wav,
        clip_start=clip_start,
        exact_dur=exact_content_dur,
        target_lufs=settings.target_lufs,
        sample_rate=48000,
    )
    audio_rms = _compute_audio_rms_per_frame(voice_wav, out_fps, total_frames) if style_id == "focus_box_dark_glow" else None

    # Prefer frame-accurate FFmpeg rawvideo decoder so lips/captions never drift from keyframe snap
    dec_proc: subprocess.Popen[bytes] | None = None
    cap = None
    if src_w <= 0 or src_h <= 0:
        cap = cv2.VideoCapture(str(source_video))
        if not cap.isOpened():
            if voice_wav.exists():
                voice_wav.unlink(missing_ok=True)
            raise RuntimeError(f"Could not open source video: {source_video}")
        src_fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
        src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920)
        src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080)
        cap.set(cv2.CAP_PROP_POS_MSEC, clip_start * 1000.0)
        dec_w, dec_h = src_w, src_h
    else:
        dec_h = min(720, src_h)
        dec_h = max(2, (dec_h // 2) * 2)
        dec_w = max(2, (int(round(src_w * (dec_h / max(src_h, 1)))) // 2) * 2)
        dec_cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-ss", f"{clip_start:.3f}",
            "-i", str(source_video),
            "-t", f"{exact_content_dur + 0.5:.3f}",
            "-vf", f"scale={dec_w}:{dec_h}",
            "-r", str(out_fps),
            "-an",
            "-f", "rawvideo", "-pix_fmt", "bgr24",
            "-",
        ]
        try:
            dec_proc = subprocess.Popen(dec_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except Exception as dec_exc:
            logger.warning("FFmpeg frame decoder unavailable (%s); falling back to OpenCV seek.", dec_exc)
            dec_proc = None
            cap = cv2.VideoCapture(str(source_video))
            if not cap.isOpened():
                if voice_wav.exists():
                    voice_wav.unlink(missing_ok=True)
                raise RuntimeError(f"Could not open source video: {source_video}")
            cap.set(cv2.CAP_PROP_POS_MSEC, clip_start * 1000.0)
            dec_w, dec_h = src_w, src_h

    # Frame coordinates used by face detection / cropping match decoded frame dimensions
    frame_w, frame_h = dec_w, dec_h

    # Initialize MediaPipe Face Detection & optional Selfie Segmentation
    face_det = None
    seg_model = None
    if mp is not None and hasattr(mp, "solutions"):
        try:
            face_det = mp.solutions.face_detection.FaceDetection(model_selection=1, min_detection_confidence=0.45)
        except Exception:
            face_det = None
        if style_id in ("stage_cutout_rgb", "hud_tracker", "editorial_depth_hud", "focus_box_dark_glow"):
            try:
                seg_model = mp.solutions.selfie_segmentation.SelfieSegmentation(model_selection=1)
            except Exception:
                seg_model = None

    from core.render import escape_ffmpeg_filter_path
    ass_escaped = escape_ffmpeg_filter_path(ass_path)

    # Single-pass FFmpeg encoder receiving raw BGR24 frames + exact-length 48kHz stereo voice (+ optional SFX)
    cmd: list[str] = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24",
        "-s", f"{out_w}x{out_h}", "-r", str(out_fps),
        "-i", "-",
        "-i", str(voice_wav),
    ]
    if sfx_wav is not None and sfx_wav.exists():
        cmd.extend(["-i", str(sfx_wav)])
        audio_filter = (
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,asetpts=PTS-STARTPTS[voice];"
            f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo,volume=0.28,"
            f"apad=whole_dur={exact_content_dur:.3f},atrim=0:{exact_content_dur:.3f},asetpts=PTS-STARTPTS[sfx];"
            f"[voice][sfx]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95,"
            f"apad=whole_dur={total_out_duration:.3f},atrim=0:{total_out_duration:.3f},asetpts=PTS-STARTPTS[a_out]"
        )
    else:
        audio_filter = (
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"apad=whole_dur={total_out_duration:.3f},atrim=0:{total_out_duration:.3f},asetpts=PTS-STARTPTS[a_out]"
        )

    cmd.extend([
        "-filter_complex",
        f"[0:v]ass='{ass_escaped}'[v_out];{audio_filter}",
        "-map", "[v_out]", "-map", "[a_out]",
        "-c:v", "libx264", "-preset", "fast", "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-r", str(out_fps),
        "-c:a", "aac", "-b:a", settings.audio_bitrate, "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        str(output_mp4),
    ])

    logger.info(
        "Compositing %s (%dx%d @ %dfps, %.2fs + %.2fs outro, decoder=%s)...",
        style_id, out_w, out_h, out_fps, exact_content_dur, popup_sec,
        "ffmpeg-exact" if dec_proc is not None else "opencv-seek",
    )
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    # Smooth tracking state (in decoded frame coordinates)
    src_w, src_h = frame_w, frame_h
    frame_bytes = frame_w * frame_h * 3
    smooth_cx = src_w / 2.0
    smooth_face_box: tuple[float, float, float, float] | None = None
    smooth_face_info: dict[str, Any] | None = None
    last_frame = None
    src_frame_idx = -1
    cached_mask = None

    # Precompute feathered masks & radial backdrop
    strip_h = 640
    strip_y0 = (out_h - strip_h) // 2 + 20
    strip_feather = np.ones((strip_h, out_w, 1), dtype=np.float32)
    vf_px = 58
    strip_feather[:vf_px, :, 0] = np.linspace(0.0, 1.0, vf_px, dtype=np.float32)[:, None]
    strip_feather[-vf_px:, :, 0] = np.linspace(1.0, 0.0, vf_px, dtype=np.float32)[:, None]
    hf_px = 70
    strip_feather[:, :hf_px, 0] *= np.linspace(0.0, 1.0, hf_px, dtype=np.float32)[None, :]
    strip_feather[:, -hf_px:, 0] *= np.linspace(0.0, 1.0, hf_px, dtype=np.float32)[None, :]

    cutout_w, cutout_h = 840, 660
    cutout_x0 = (out_w - cutout_w) // 2
    cutout_y0 = int(out_h * 0.44)
    yy_o, xx_o = np.ogrid[:cutout_h, :cutout_w]
    oval_dist = ((xx_o - cutout_w / 2.0) / (cutout_w * 0.46)) ** 2 + ((yy_o - cutout_h * 0.56) / (cutout_h * 0.52)) ** 2
    oval_mask = np.clip(1.0 - (oval_dist - 0.65) / 0.35, 0.0, 1.0).astype(np.float32)

    yy_r, xx_r = np.ogrid[:out_h, :out_w]
    dist_r = np.sqrt(((xx_r - out_w * 0.5) / (out_w * 0.65)) ** 2 + ((yy_r - out_h * 0.5) / (out_h * 0.48)) ** 2)
    base_radial = np.clip(1.0 - dist_r * 0.78, 0.06, 1.0).astype(np.float32) ** 1.45
    # Heavy moody edge vignette for focus_box_dark_glow (deep black corners + bottom subtitle void)
    dist_v = np.sqrt(((xx_r - out_w * 0.5) / (out_w * 0.56)) ** 2 + ((yy_r - out_h * 0.38) / (out_h * 0.46)) ** 2)
    heavy_vignette = np.clip(1.0 - np.clip(dist_v - 0.25, 0.0, 1.2) * 0.92, 0.04, 1.0).astype(np.float32)[:, :, None]

    # Precompute subtle scanline multiplier for upgraded hud_tracker
    scanlines = np.ones((strip_h, 1, 1), dtype=np.float32)
    scanlines[::4, 0, 0] = 0.90

    # Precompute transition edge times for whip-dip SFX/blackout sync
    window_edges = [t_edge for ws, we in windows for t_edge in (ws, we) if t_edge < exact_content_dur - 0.1]
    det_stride = 2 if style_id in HIGH_FPS_STYLES else 3

    try:
        for out_idx in range(total_frames):
            rel_t = out_idx / max(out_fps, 1)
            if dec_proc is not None and dec_proc.stdout is not None:
                raw_buf = _read_exact_bytes(dec_proc.stdout, frame_bytes)
                if len(raw_buf) == frame_bytes:
                    last_frame = np.frombuffer(raw_buf, dtype=np.uint8).reshape((frame_h, frame_w, 3)).copy()
                # If source ended a frame or two early, hold last_frame so video matches exact audio length
            elif cap is not None:
                target_src_idx = int(round(rel_t * src_fps))
                while src_frame_idx < target_src_idx:
                    ok, frame = cap.read()
                    if not ok or frame is None:
                        break
                    last_frame = frame
                    src_frame_idx += 1

            if last_frame is None:
                last_frame = np.zeros((frame_h, frame_w, 3), dtype=np.uint8)

            # Detect face & keypoints every Nth frame for smooth gimbal-like tracking
            if face_det is not None and (out_idx % det_stride == 0 or smooth_face_box is None):
                small_rgb = cv2.cvtColor(cv2.resize(last_frame, (480, max(2, int(480 * src_h / src_w)))), cv2.COLOR_BGR2RGB)
                res = face_det.process(small_rgb)
                if res and res.detections:
                    best = max(res.detections, key=lambda d: d.location_data.relative_bounding_box.width * d.location_data.relative_bounding_box.height)
                    info = _extract_face_info(best, src_w, src_h)
                    fx, fy, fw, fh = info["box"]
                    fcx = fx + fw / 2.0
                    alpha_cx = 0.22 if style_id in HIGH_FPS_STYLES else 0.25
                    smooth_cx = alpha_cx * fcx + (1.0 - alpha_cx) * smooth_cx
                    if smooth_face_box is None or smooth_face_info is None:
                        smooth_face_box = (fx, fy, fw, fh)
                        smooth_face_info = info
                    else:
                        sx, sy, sw, sh = smooth_face_box
                        k_a = 0.28
                        smooth_face_box = (
                            k_a * fx + (1.0 - k_a) * sx,
                            k_a * fy + (1.0 - k_a) * sy,
                            k_a * fw + (1.0 - k_a) * sw,
                            k_a * fh + (1.0 - k_a) * sh,
                        )
                        new_info: dict[str, Any] = {"box": smooth_face_box}
                        for key_name in ("right_eye", "left_eye", "nose", "mouth", "right_ear", "left_ear"):
                            nx, ny = info[key_name]
                            ox, oy = smooth_face_info[key_name]
                            new_info[key_name] = (k_a * nx + (1.0 - k_a) * ox, k_a * ny + (1.0 - k_a) * oy)
                        smooth_face_info = new_info

            canvas = np.zeros((out_h, out_w, 3), dtype=np.uint8)

            if style_id == "hud_tracker":
                # Upgraded STYLE_1: centered feathered speaker strip + crisp #E11D2E HUD + scanline texture
                strip_crop_h = min(src_h, int(round(src_w * (strip_h / out_w))))
                strip_crop_w = min(src_w, int(round(strip_crop_h * (out_w / strip_h))))
                sx0 = int(max(0, min(src_w - strip_crop_w, smooth_cx - strip_crop_w / 2.0)))
                sy0 = int(max(0, (src_h - strip_crop_h) * 0.28))
                strip = cv2.resize(last_frame[sy0 : sy0 + strip_crop_h, sx0 : sx0 + strip_crop_w], (out_w, strip_h))
                strip = cv2.convertScaleAbs(strip, alpha=1.12, beta=-12)
                blended = (strip.astype(np.float32) * strip_feather * scanlines).astype(np.uint8)
                canvas[strip_y0 : strip_y0 + strip_h, :] = blended

                hud_red = (46, 29, 225)  # BGR for #E11D2E
                dim_red = (35, 22, 165)
                if smooth_face_box is not None:
                    fx, fy, fw, fh = smooth_face_box
                    bx1 = int((fx - sx0) * (out_w / strip_crop_w))
                    by1 = int(strip_y0 + (fy - sy0) * (strip_h / strip_crop_h))
                    bw = int(fw * (out_w / strip_crop_w))
                    bh = int(fh * (strip_h / strip_crop_h))
                    bx2, by2 = bx1 + bw, by1 + bh
                else:
                    bx1, by1, bx2, by2 = out_w // 2 - 115, strip_y0 + 135, out_w // 2 + 115, strip_y0 + 425

                bx1, bx2 = max(40, bx1), min(out_w - 40, bx2)
                by1, by2 = max(strip_y0 + 20, by1), min(strip_y0 + strip_h - 20, by2)
                cv2.rectangle(canvas, (bx1, by1), (bx2, by2), dim_red, 1)
                _draw_corner_box(canvas, bx1 - 12, by1 - 12, bx2 + 12, by2 + 12, hud_red, 22, 2)

                # Subtle animated horizontal scan sweep inside speaker strip
                sweep_y = strip_y0 + int((rel_t * 145) % strip_h)
                cv2.line(canvas, (40, sweep_y), (out_w - 40, sweep_y), (28, 18, 95), 1)

                # Eye / upper-head reticle
                eye_y = by1 + int((by2 - by1) * 0.36)
                cv2.rectangle(canvas, (bx1 + 18, eye_y - 26), (bx2 - 18, eye_y + 26), hud_red, 1)

                # Outer frame HUD corner markers + top status line
                _draw_corner_box(canvas, 36, strip_y0 + 18, out_w - 36, strip_y0 + strip_h - 18, dim_red, 36, 1)
                cv2.putText(canvas, f"TRK // {rel_t:05.2f}s", (44, strip_y0 - 16), cv2.FONT_HERSHEY_PLAIN, 1.35, (140, 140, 152), 1, cv2.LINE_AA)

                node_top = (out_w // 2 + int(45 * math.sin(rel_t * 1.1)), strip_y0 - 46)
                node_left = (max(80, bx1 - 160), by2 - 20)
                node_right = (min(out_w - 110, bx2 + 160), eye_y + 15)
                _draw_dotted_line(canvas, (bx1 + (bx2 - bx1) // 2, by1), node_top, (185, 185, 195), 1, 9)
                _draw_dotted_line(canvas, (bx1, by2 - 20), node_left, (170, 170, 180), 1, 9)
                _draw_dotted_line(canvas, (bx2, eye_y), node_right, (170, 170, 180), 1, 9)
                cv2.circle(canvas, node_top, 3, (235, 235, 240), -1)
                cv2.circle(canvas, node_left, 3, (235, 235, 240), -1)
                cv2.circle(canvas, node_right, 3, (235, 235, 240), -1)

                cv2.putText(canvas, f"x:{node_top[0]} y:{node_top[1]}", (node_top[0] - 42, node_top[1] - 12), cv2.FONT_HERSHEY_PLAIN, 1.35, (180, 180, 190), 1, cv2.LINE_AA)
                cv2.putText(canvas, f"x:{bx1} y:{by1}", (node_left[0] - 20, node_left[1] - 10), cv2.FONT_HERSHEY_PLAIN, 1.25, (165, 165, 175), 1, cv2.LINE_AA)
                cv2.putText(canvas, f"x:{bx2} y:{eye_y}", (node_right[0] - 45, node_right[1] - 10), cv2.FONT_HERSHEY_PLAIN, 1.25, (165, 165, 175), 1, cv2.LINE_AA)

                if rel_t >= duration - outro_sec:
                    fade_alpha = max(0.0, (duration - rel_t) / outro_sec)
                    canvas = (canvas.astype(np.float32) * fade_alpha).astype(np.uint8)

            elif style_id == "stage_cutout_rgb":
                crop_src = _crop_to_aspect(last_frame, smooth_cx, cutout_w, cutout_h)
                if duration * 0.55 <= rel_t <= duration * 0.85:
                    z_prog = min(1.0, (rel_t - duration * 0.55) / 0.35)
                    crop_src = _zoom_center_crop(crop_src, cutout_w, cutout_h, 1.0 + 0.06 * z_prog, y_bias=0.5)

                if seg_model is not None and (out_idx % 2 == 0 or cached_mask is None):
                    rgb_cut = cv2.cvtColor(crop_src, cv2.COLOR_BGR2RGB)
                    seg_res = seg_model.process(rgb_cut)
                    if seg_res is not None and seg_res.segmentation_mask is not None:
                        raw_m = np.clip((seg_res.segmentation_mask - 0.35) / 0.30, 0.0, 1.0).astype(np.float32)
                        cached_mask = cv2.GaussianBlur(raw_m, (15, 15), 0)
                    else:
                        cached_mask = oval_mask
                elif cached_mask is None:
                    cached_mask = oval_mask

                mask = cached_mask.copy()
                bf_px = 70
                mask[-bf_px:, :] *= np.linspace(1.0, 0.0, bf_px, dtype=np.float32)[:, None]

                edge_dil = cv2.dilate((mask > 0.35).astype(np.uint8), np.ones((19, 19), np.uint8))
                rim_ring = np.clip(edge_dil.astype(np.float32) - mask, 0.0, 1.0)
                rim_blur = cv2.GaussianBlur(rim_ring, (25, 25), 0)
                rim_layer = np.zeros_like(crop_src, dtype=np.float32)
                rim_left = np.roll(rim_blur, -6, axis=1)
                rim_right = np.roll(rim_blur, 6, axis=1)
                rim_layer[:, :, 2] = rim_left * 235.0
                rim_layer[:, :, 0] = rim_right * 195.0
                rim_layer[:, :, 1] = rim_right * 165.0

                fg_graded = cv2.convertScaleAbs(crop_src, alpha=1.08, beta=-6).astype(np.float32)
                m3 = mask[:, :, None]
                comp = np.clip(rim_layer * (1.0 - m3 * 0.85) + fg_graded * m3, 0, 255).astype(np.uint8)
                canvas[cutout_y0 : cutout_y0 + cutout_h, cutout_x0 : cutout_x0 + cutout_w] = comp

            elif style_id == "editorial_broll":
                cycle_pos = rel_t % 4.6
                is_broll = rel_t >= 2.8 and cycle_pos >= 3.35
                if is_broll:
                    broll_variant = int(rel_t // 4.6)
                    canvas = _make_editorial_broll_frame(out_w, out_h, rel_t, broll_variant)
                else:
                    frame_v = _crop_to_aspect(last_frame, smooth_cx, out_w, out_h)
                    canvas = _zoom_center_crop(frame_v, out_w, out_h, 1.0 + 0.04 * (rel_t / max(duration, 1.0)), y_bias=0.4)
                    canvas = cv2.convertScaleAbs(canvas, alpha=1.07, beta=-10)
                    canvas = _apply_dark_top_bottom_scrim(canvas, top_frac=0.30, bottom_frac=0.38)

                if rel_t >= 2.8 and (abs(cycle_pos - 3.35) < 0.14 or cycle_pos < 0.14):
                    dist_edge = min(abs(cycle_pos - 3.35), cycle_pos) if cycle_pos < 1.0 else abs(cycle_pos - 3.35)
                    canvas = (canvas.astype(np.float32) * min(1.0, 0.35 + dist_edge * 4.5)).astype(np.uint8)

            elif style_id == "text_roll_broll":
                # STYLE_5: alternating speaker <-> full-screen kinetic Text-Roll B-Roll!
                active_idx = -1
                for wi, (ws, we) in enumerate(windows):
                    if ws <= rel_t <= we:
                        active_idx = wi
                        break

                if active_idx >= 0:
                    canvas = _make_text_roll_canvas(out_w, out_h, rel_t, active_idx, base_radial)
                else:
                    # Punch in gently tighter on later speaker turns to feel like a real multi-cam edit
                    turns_done = sum(1 for _, we in windows if rel_t > we)
                    base_zoom = 1.0 + (0.07 if turns_done % 2 == 1 else 0.0) + 0.03 * (rel_t / max(duration, 1.0))
                    frame_v = _crop_to_aspect(last_frame, smooth_cx, out_w, out_h)
                    canvas = _zoom_center_crop(frame_v, out_w, out_h, base_zoom, y_bias=0.38)
                    canvas = cv2.convertScaleAbs(canvas, alpha=1.10, beta=-10)
                    canvas = _apply_dark_top_bottom_scrim(canvas, top_frac=0.22, bottom_frac=0.42)

                # Snappy blackout whip-dip with crisp micro edge-flash right at every Speaker <-> Text-Roll cut
                if window_edges:
                    nearest_edge = min(abs(rel_t - te) for te in window_edges)
                    if nearest_edge < 0.13:
                        if nearest_edge < 0.045:
                            # Crisp blackout snap frame
                            canvas = (canvas.astype(np.float32) * 0.14).astype(np.uint8)
                        else:
                            alpha = min(1.0, 0.14 + (nearest_edge - 0.045) / 0.085 * 0.86)
                            canvas = (canvas.astype(np.float32) * alpha).astype(np.uint8)

            elif style_id == "cinematic_split_cut":
                # STYLE_6: Noir high-contrast grade + alternating 1.00x/1.10x shutter cuts + crimson progress bar
                cut_period = 4.2
                cut_idx = int(rel_t // cut_period)
                cut_local = rel_t % cut_period
                scale = 1.10 if (cut_idx % 2 == 1) else 1.00
                scale += 0.025 * (cut_local / cut_period)
                frame_v = _crop_to_aspect(last_frame, smooth_cx, out_w, out_h)
                canvas = _zoom_center_crop(frame_v, out_w, out_h, scale, y_bias=0.36)
                canvas = _apply_noir_grade(canvas)
                canvas = _apply_dark_top_bottom_scrim(canvas, top_frac=0.24, bottom_frac=0.42)

                # Thin corner cinema ticks
                _draw_corner_box(canvas, 44, 108, out_w - 44, out_h - 140, (125, 125, 138), 28, 1)

                # Brief crisp shutter-dip at camera cut boundaries
                if cut_idx > 0 and cut_local < 0.12:
                    canvas = (canvas.astype(np.float32) * (0.18 + 0.82 * (cut_local / 0.12))).astype(np.uint8)
                elif cut_local > cut_period - 0.08:
                    canvas = (canvas.astype(np.float32) * (0.35 + 0.65 * ((cut_period - cut_local) / 0.08))).astype(np.uint8)

                # Sleek animated bottom crimson progress bar
                prog = min(1.0, max(0.0, rel_t / max(duration, 1.0)))
                bar_y = out_h - 54
                cv2.rectangle(canvas, (72, bar_y), (out_w - 72, bar_y + 5), (55, 55, 62), -1)
                fill_x = 72 + int((out_w - 144) * prog)
                cv2.rectangle(canvas, (72, bar_y), (fill_x, bar_y + 5), (20, 9, 229), -1)

            elif style_id == "kinetic_highlight_box":
                # STYLE_7: Vibrant high-contrast speaker + dramatic full-screen blackout climax card
                in_climax = any(ws <= rel_t <= we for ws, we in windows)
                if in_climax:
                    canvas = _make_text_roll_canvas(out_w, out_h, rel_t, 0, base_radial)
                else:
                    beat_idx = int(rel_t // 5.0)
                    beat_local = rel_t % 5.0
                    z_scale = 1.0 + (0.06 if beat_idx % 2 == 1 else 0.0) + 0.02 * (beat_local / 5.0)
                    frame_v = _crop_to_aspect(last_frame, smooth_cx, out_w, out_h)
                    canvas = _zoom_center_crop(frame_v, out_w, out_h, z_scale, y_bias=0.38)
                    canvas = cv2.convertScaleAbs(canvas, alpha=1.14, beta=-6)
                    canvas = _apply_dark_top_bottom_scrim(canvas, top_frac=0.18, bottom_frac=0.40)
                    # Subtle beat-cut flash
                    if beat_idx > 0 and beat_local < 0.09:
                        canvas = cv2.addWeighted(canvas, 0.86, np.full_like(canvas, 255), 0.14 * (1.0 - beat_local / 0.09), 0)

                if windows:
                    c_start = windows[0][0]
                    if abs(rel_t - c_start) < 0.14:
                        alpha = min(1.0, 0.12 + abs(rel_t - c_start) / 0.14 * 0.88)
                        canvas = (canvas.astype(np.float32) * alpha).astype(np.uint8)

            elif style_id == "constant_pressure_blur":
                # STYLE_8 (EXACT match to CONSTANT PRESSURE photo!): barndoor open + live speaker <-> blurred bokeh halation glass text
                frame_v = _crop_to_aspect(last_frame, smooth_cx, out_w, out_h)
                in_blur = any(ws <= rel_t <= we for ws, we in windows)
                if in_blur:
                    # Active 2-line Hinglish uppercase phrase matching spoken timing
                    active_lines: list[str] = []
                    for ps, pe, plines in phrase_spans:
                        if ps <= rel_t <= pe:
                            active_lines = plines
                            break
                    if not active_lines and phrase_spans:
                        active_lines = phrase_spans[-1][2]
                    canvas = _apply_halation_knockout(frame_v, active_lines, halation_cache)
                else:
                    turns_done = sum(1 for _, we in windows if rel_t > we)
                    z_scale = 1.0 + (0.06 if turns_done % 2 == 1 else 0.0) + 0.025 * (rel_t / max(duration, 1.0))
                    canvas = _zoom_center_crop(frame_v, out_w, out_h, z_scale, y_bias=0.38)
                    canvas = cv2.convertScaleAbs(canvas, alpha=1.10, beta=-10)
                    canvas = _apply_dark_top_bottom_scrim(canvas, top_frac=0.22, bottom_frac=0.38)

                # Soft quick blur-whip transition right on speaker <-> halation switches
                if window_edges:
                    nearest_e = min(abs(rel_t - te) for te in window_edges)
                    if nearest_e < 0.14:
                        alpha = 0.25 + 0.75 * (nearest_e / 0.14)
                        canvas = (canvas.astype(np.float32) * alpha).astype(np.uint8)

                # Slow two-box HORIZONTAL barndoor opening ("do dabbe dheere-dheere open")
                if rel_t < 0.90:
                    canvas = _apply_barndoor_shutter(canvas, rel_t / 0.90, mode="horizontal", accent_bgr=(120, 175, 255))

            elif style_id == "shutter_dual_reveal":
                # STYLE_9: Two matte cinema shutter panels opening & pinching closed for glowing void text!
                frame_v = _crop_to_aspect(last_frame, smooth_cx, out_w, out_h)
                canvas = _zoom_center_crop(frame_v, out_w, out_h, 1.03 + 0.03 * (rel_t / max(duration, 1.0)), y_bias=0.38)
                canvas = cv2.convertScaleAbs(canvas, alpha=1.08, beta=-12)
                canvas = _apply_dark_top_bottom_scrim(canvas, top_frac=0.22, bottom_frac=0.40)

                # Compute smooth shutter openness: 0.0 = closed void (text plays!), 1.0 = fully open speaker
                open_p = 1.0
                if rel_t < 0.95:
                    open_p = rel_t / 0.95
                else:
                    close_pad = 0.34
                    for ws, we in windows:
                        if ws <= rel_t <= we:
                            open_p = 0.0
                            break
                        if ws - close_pad <= rel_t < ws:
                            open_p = min(open_p, (ws - rel_t) / close_pad)
                        elif we < rel_t <= we + close_pad and we < duration - 0.1:
                            open_p = min(open_p, (rel_t - we) / close_pad)
                if open_p <= 0.02:
                    canvas = _make_text_roll_canvas(out_w, out_h, rel_t, 0, base_radial)
                else:
                    canvas = _apply_barndoor_shutter(canvas, open_p, mode="horizontal", accent_bgr=(46, 29, 225))

            elif style_id == "sandwich_top_bottom":
                # STYLE_10 (User Request): Dark moody editorial canvas + CENTER video window + text ABOVE & BELOW!
                canvas = np.zeros((out_h, out_w, 3), dtype=np.float32)
                canvas[:, :, 0] = base_radial * 16.0
                canvas[:, :, 1] = base_radial * 14.0
                canvas[:, :, 2] = base_radial * 24.0
                canvas = canvas.astype(np.uint8)

                win_w, win_h = 960, 620
                wx0 = (out_w - win_w) // 2
                wy0 = (out_h - win_h) // 2
                # Subtle drop shadow behind video frame
                cv2.rectangle(canvas, (wx0 - 6, wy0 - 6), (wx0 + win_w + 6, wy0 + win_h + 6), (8, 8, 12), -1)

                # Face-tracked sharp speaker cropped cleanly into the center cinema box
                vid_box = _crop_to_aspect(last_frame, smooth_cx, win_w, win_h)
                beat_z = 1.0 + (0.05 if int(rel_t // 5.5) % 2 == 1 else 0.0) + 0.02 * (rel_t / max(duration, 1.0))
                vid_box = _zoom_center_crop(vid_box, win_w, win_h, beat_z, y_bias=0.36)
                vid_box = cv2.convertScaleAbs(vid_box, alpha=1.10, beta=-6)
                if rel_t < 0.85:
                    vid_box = _apply_barndoor_shutter(vid_box, rel_t / 0.85, mode="horizontal", accent_bgr=(46, 29, 225))
                canvas[wy0 : wy0 + win_h, wx0 : wx0 + win_w] = vid_box
                # Sleek thin frame around center video window + subtle corner ticks
                cv2.rectangle(canvas, (wx0, wy0), (wx0 + win_w, wy0 + win_h), (68, 68, 80), 2)
                _draw_corner_box(canvas, wx0 - 12, wy0 - 12, wx0 + win_w + 12, wy0 + win_h + 12, (46, 29, 225), 34, 2)
                # Subtle editorial hairline dividers separating TOP text / VIDEO / BOTTOM text
                cv2.line(canvas, (110, wy0 - 52), (out_w - 110, wy0 - 52), (55, 55, 68), 1, cv2.LINE_AA)
                cv2.line(canvas, (110, wy0 + win_h + 52), (out_w - 110, wy0 + win_h + 52), (55, 55, 68), 1, cv2.LINE_AA)

            elif style_id == "vanish_text_cinema":
                # STYLE_11 (User Request): Speaker talks -> VANISHES 100% -> pure editorial text -> returns!
                active_idx = -1
                for wi, (ws, we) in enumerate(windows):
                    if ws <= rel_t <= we:
                        active_idx = wi
                        break

                if active_idx >= 0:
                    canvas = _make_text_roll_canvas(out_w, out_h, rel_t, active_idx, base_radial)
                else:
                    turns_done = sum(1 for _, we in windows if rel_t > we)
                    z_scale = 1.0 + (0.08 if turns_done % 2 == 1 else 0.0) + 0.025 * (rel_t / max(duration, 1.0))
                    frame_v = _crop_to_aspect(last_frame, smooth_cx, out_w, out_h)
                    canvas = _zoom_center_crop(frame_v, out_w, out_h, z_scale, y_bias=0.38)
                    canvas = cv2.convertScaleAbs(canvas, alpha=1.10, beta=-10)
                    canvas = _apply_dark_top_bottom_scrim(canvas, top_frac=0.22, bottom_frac=0.40)

                if window_edges:
                    nearest_e = min(abs(rel_t - te) for te in window_edges)
                    if nearest_e < 0.22:
                        canvas = _apply_diagonal_wipe(canvas, nearest_e, duration_w=0.22)

            elif style_id == "hud_tracker_shutter":
                # STYLE_12: Favorite HUD face-tracker + slow two-box vertical barndoor opening + blurred echo climax
                in_echo = any(ws <= rel_t <= we for ws, we in windows)
                if in_echo:
                    frame_v = _crop_to_aspect(last_frame, smooth_cx, out_w, out_h)
                    canvas = _apply_halation_knockout(frame_v, [], halation_cache)
                else:
                    strip_crop_h = min(src_h, int(round(src_w * (strip_h / out_w))))
                    strip_crop_w = min(src_w, int(round(strip_crop_h * (out_w / strip_h))))
                    sx0 = int(max(0, min(src_w - strip_crop_w, smooth_cx - strip_crop_w / 2.0)))
                    sy0 = int(max(0, (src_h - strip_crop_h) * 0.28))
                    strip = cv2.resize(last_frame[sy0 : sy0 + strip_crop_h, sx0 : sx0 + strip_crop_w], (out_w, strip_h))
                    strip = cv2.convertScaleAbs(strip, alpha=1.12, beta=-12)
                    blended = (strip.astype(np.float32) * strip_feather * scanlines).astype(np.uint8)
                    canvas[strip_y0 : strip_y0 + strip_h, :] = blended

                    hud_red = (46, 29, 225)
                    dim_red = (35, 22, 165)
                    if smooth_face_box is not None:
                        fx, fy, fw, fh = smooth_face_box
                        bx1 = int((fx - sx0) * (out_w / strip_crop_w))
                        by1 = int(strip_y0 + (fy - sy0) * (strip_h / strip_crop_h))
                        bw = int(fw * (out_w / strip_crop_w))
                        bh = int(fh * (strip_h / strip_crop_h))
                        bx2, by2 = bx1 + bw, by1 + bh
                    else:
                        bx1, by1, bx2, by2 = out_w // 2 - 115, strip_y0 + 135, out_w // 2 + 115, strip_y0 + 425
                    bx1, bx2 = max(40, bx1), min(out_w - 40, bx2)
                    by1, by2 = max(strip_y0 + 20, by1), min(strip_y0 + strip_h - 20, by2)
                    cv2.rectangle(canvas, (bx1, by1), (bx2, by2), dim_red, 1)
                    _draw_corner_box(canvas, bx1 - 12, by1 - 12, bx2 + 12, by2 + 12, hud_red, 22, 2)
                    sweep_y = strip_y0 + int((rel_t * 145) % strip_h)
                    cv2.line(canvas, (40, sweep_y), (out_w - 40, sweep_y), (28, 18, 95), 1)
                    eye_y = by1 + int((by2 - by1) * 0.36)
                    cv2.rectangle(canvas, (bx1 + 18, eye_y - 26), (bx2 - 18, eye_y + 26), hud_red, 1)
                    _draw_corner_box(canvas, 36, strip_y0 + 18, out_w - 36, strip_y0 + strip_h - 18, dim_red, 36, 1)
                    cv2.putText(canvas, f"HUD // LOCK {rel_t:05.2f}s", (44, strip_y0 - 16), cv2.FONT_HERSHEY_PLAIN, 1.35, (150, 150, 165), 1, cv2.LINE_AA)
                    node_top = (out_w // 2 + int(45 * math.sin(rel_t * 1.1)), strip_y0 - 46)
                    node_left = (max(80, bx1 - 160), by2 - 20)
                    node_right = (min(out_w - 110, bx2 + 160), eye_y + 15)
                    _draw_dotted_line(canvas, (bx1 + (bx2 - bx1) // 2, by1), node_top, (185, 185, 195), 1, 9)
                    _draw_dotted_line(canvas, (bx1, by2 - 20), node_left, (170, 170, 180), 1, 9)
                    _draw_dotted_line(canvas, (bx2, eye_y), node_right, (170, 170, 180), 1, 9)
                    cv2.circle(canvas, node_top, 3, (235, 235, 240), -1)
                    cv2.circle(canvas, node_left, 3, (235, 235, 240), -1)
                    cv2.circle(canvas, node_right, 3, (235, 235, 240), -1)
                    cv2.putText(canvas, f"x:{node_top[0]} y:{node_top[1]}", (node_top[0] - 42, node_top[1] - 12), cv2.FONT_HERSHEY_PLAIN, 1.35, (180, 180, 190), 1, cv2.LINE_AA)
                    cv2.putText(canvas, f"x:{bx1} y:{by1}", (node_left[0] - 20, node_left[1] - 10), cv2.FONT_HERSHEY_PLAIN, 1.25, (165, 165, 175), 1, cv2.LINE_AA)
                    cv2.putText(canvas, f"x:{bx2} y:{eye_y}", (node_right[0] - 45, node_right[1] - 10), cv2.FONT_HERSHEY_PLAIN, 1.25, (165, 165, 175), 1, cv2.LINE_AA)

                if rel_t < 0.95:
                    canvas = _apply_barndoor_shutter(canvas, rel_t / 0.95, mode="vertical", accent_bgr=(46, 29, 225))
                if windows:
                    c_start = windows[0][0]
                    if abs(rel_t - c_start) < 0.14:
                        alpha = min(1.0, 0.16 + abs(rel_t - c_start) / 0.14 * 0.84)
                        canvas = (canvas.astype(np.float32) * alpha).astype(np.uint8)

            elif style_id == "editorial_depth_hud":
                # STYLE_13: Editorial Depth-Text & Node-Tracking HUD (matching NOBODY ref)
                win_h = 700
                win_y0 = (out_h - win_h) // 2
                crop_h = min(src_h, int(round(src_w * (win_h / out_w))))
                crop_w = min(src_w, int(round(crop_h * (out_w / win_h))))
                sx0 = int(max(0, min(src_w - crop_w, smooth_cx - crop_w / 2.0)))
                sy0 = int(max(0, (src_h - crop_h) * 0.24))
                strip = cv2.resize(last_frame[sy0 : sy0 + crop_h, sx0 : sx0 + crop_w], (out_w, win_h), interpolation=cv2.INTER_LINEAR)

                # Slightly desaturated, crisp high-contrast editorial grading on speaker
                sf = strip.astype(np.float32)
                luma = (0.114 * sf[:, :, 0] + 0.587 * sf[:, :, 1] + 0.299 * sf[:, :, 2])[:, :, None]
                sf = luma * 0.22 + sf * 0.78
                sf = np.clip((sf - 118.0) * 1.14 + 114.0, 0, 255)
                graded_strip = sf.astype(np.uint8)

                # MediaPipe Selfie Segmentation (run every 2nd frame at 60fps & smoothly blend)
                if seg_model is not None:
                    if out_idx % 2 == 0 or cached_mask is None:
                        seg_rgb = cv2.cvtColor(cv2.resize(strip, (384, max(2, int(384 * win_h / out_w)))), cv2.COLOR_BGR2RGB)
                        seg_res = seg_model.process(seg_rgb)
                        if seg_res and seg_res.segmentation_mask is not None:
                            m_raw = cv2.resize(seg_res.segmentation_mask.astype(np.float32), (out_w, win_h), interpolation=cv2.INTER_LINEAR)
                            m_soft = np.clip((m_raw - 0.34) / 0.34, 0.0, 1.0)
                            m_soft = cv2.GaussianBlur(m_soft, (7, 7), 0)[:, :, None]
                            if cached_mask is None or cached_mask.shape != m_soft.shape:
                                cached_mask = m_soft
                            else:
                                cached_mask = 0.55 * m_soft + 0.45 * cached_mask
                    fg_mask = cached_mask if cached_mask is not None else np.zeros((win_h, out_w, 1), dtype=np.float32)
                else:
                    yy_m, xx_m = np.ogrid[:win_h, :out_w]
                    d_m = ((xx_m - out_w * 0.5) / (out_w * 0.32)) ** 2 + ((yy_m - win_h * 0.58) / (win_h * 0.55)) ** 2
                    fg_mask = np.clip(1.0 - (d_m - 0.55) / 0.45, 0.0, 1.0).astype(np.float32)[:, :, None]

                # Layer 1: Pure dark letterbox canvas (#040406) so massive hero text pops cleanly
                lb = np.full((win_h, out_w, 3), (6, 4, 4), dtype=np.float32)

                # Layer 2: Massive Hero Typography BEHIND speaker head & shoulders
                active_beat_idx = -1
                for bi, bt in enumerate(depth_beats):
                    if bt["start"] <= rel_t < bt["end"]:
                        active_beat_idx = bi
                        break
                fg_pill_layer = None
                if active_beat_idx >= 0:
                    if active_beat_idx not in depth_layer_cache:
                        bt = depth_beats[active_beat_idx]
                        depth_layer_cache[active_beat_idx] = _render_depth_text_rgba(
                            out_w, win_h, bt["hero"], bt["connector"], bt["mode"], bt["color_rgb"]
                        )
                    (back_bgr, back_a), (fg_bgr, fg_a) = depth_layer_cache[active_beat_idx]
                    # Subtle crisp micro-slide on word entry (zero lag)
                    dt = rel_t - depth_beats[active_beat_idx]["start"]
                    if dt < 0.09:
                        shift_y = int(round((1.0 - dt / 0.09) * 14.0))
                        if shift_y > 0:
                            back_bgr_s = np.roll(back_bgr, shift_y, axis=0)
                            back_a_s = np.roll(back_a, shift_y, axis=0)
                            back_a_s[:shift_y] = 0.0
                        else:
                            back_bgr_s, back_a_s = back_bgr, back_a
                    else:
                        back_bgr_s, back_a_s = back_bgr, back_a
                    lb = lb * (1.0 - back_a_s) + back_bgr_s.astype(np.float32) * back_a_s
                    fg_pill_layer = (fg_bgr, fg_a)

                # Layer 3: Rotoscoped crisp foreground speaker IN FRONT of giant hero word!
                lb = lb * (1.0 - fg_mask) + graded_strip.astype(np.float32) * fg_mask

                # Soft top/bottom fade into pure #000000 letterbox edges
                lb_u8 = np.clip(lb, 0, 255).astype(np.uint8)
                canvas[win_y0 : win_y0 + win_h, :] = lb_u8

                # Optional connecting white highlight pill layer
                if fg_pill_layer is not None:
                    fg_bgr, fg_a = fg_pill_layer
                    roi = canvas[win_y0 : win_y0 + win_h, :].astype(np.float32)
                    canvas[win_y0 : win_y0 + win_h, :] = np.clip(roi * (1.0 - fg_a) + fg_bgr.astype(np.float32) * fg_a, 0, 255).astype(np.uint8)

                # Layer 4: Computer-vision #E50914 face box, inner vertical bar & white node graph
                kps_canvas: dict[str, tuple[int, int]] = {}
                if smooth_face_box is not None:
                    fx, fy, fw, fh = smooth_face_box
                    bx1 = int((fx - sx0) * (out_w / crop_w))
                    by1 = int(win_y0 + (fy - sy0) * (win_h / crop_h))
                    bx2 = int(bx1 + fw * (out_w / crop_w))
                    by2 = int(by1 + fh * (win_h / crop_h))
                    if smooth_face_info is not None:
                        for key_name in ("right_eye", "left_eye", "nose", "mouth", "right_ear", "left_ear"):
                            kx, ky = smooth_face_info[key_name]
                            kps_canvas[key_name] = (
                                int((kx - sx0) * (out_w / crop_w)),
                                int(win_y0 + (ky - sy0) * (win_h / crop_h)),
                            )
                else:
                    bx1, by1, bx2, by2 = out_w // 2 - 125, win_y0 + 165, out_w // 2 + 125, win_y0 + 475
                bx1, bx2 = max(48, bx1), min(out_w - 48, bx2)
                by1, by2 = max(win_y0 + 16, by1), min(win_y0 + win_h - 16, by2)
                _draw_editorial_node_hud(canvas, bx1, by1, bx2, by2, win_y0, win_h, out_w, rel_t, kps_canvas)

            elif style_id == "focus_box_dark_glow":
                # STYLE_14: Cinematic Dark-Glow Focus Box Edit (matching FOCUS eye-box ref)
                # Tight portrait framing centered smoothly on speaker's head & eyes
                target_ratio = out_w / max(out_h, 1)
                src_ratio = src_w / max(src_h, 1)
                if src_ratio > target_ratio:
                    crop_h = src_h
                    crop_w = max(2, int(round(crop_h * target_ratio)))
                    x0_c = int(round(max(0.0, min(float(src_w - crop_w), smooth_cx - crop_w / 2.0))))
                    y0_c = 0
                else:
                    crop_w = src_w
                    crop_h = max(2, int(round(crop_w / target_ratio)))
                    x0_c = 0
                    y0_c = max(0, (src_h - crop_h) // 2)
                full_v = cv2.resize(last_frame[y0_c : y0_c + crop_h, x0_c : x0_c + crop_w], (out_w, out_h), interpolation=cv2.INTER_LINEAR)

                # Isolate speaker via SelfieSegmentation for dark #000000 backdrop + warm golden rim light
                if seg_model is not None:
                    if out_idx % 2 == 0 or cached_mask is None:
                        seg_rgb = cv2.cvtColor(cv2.resize(full_v, (288, 512)), cv2.COLOR_BGR2RGB)
                        seg_res = seg_model.process(seg_rgb)
                        if seg_res and seg_res.segmentation_mask is not None:
                            m_raw = cv2.resize(seg_res.segmentation_mask.astype(np.float32), (out_w, out_h), interpolation=cv2.INTER_LINEAR)
                            m_soft = np.clip((m_raw - 0.30) / 0.38, 0.0, 1.0)
                            m_soft = cv2.GaussianBlur(m_soft, (11, 11), 0)[:, :, None]
                            if cached_mask is None or cached_mask.shape != m_soft.shape:
                                cached_mask = m_soft
                            else:
                                cached_mask = 0.55 * m_soft + 0.45 * cached_mask
                    fg_m = cached_mask if cached_mask is not None else np.ones((out_h, out_w, 1), dtype=np.float32)
                else:
                    fg_m = np.ones((out_h, out_w, 1), dtype=np.float32)

                # Moody high-contrast golden-shadow grade on speaker
                ff = full_v.astype(np.float32)
                ff = np.clip((ff - 105.0) * 1.24 + 92.0, 0, 255)
                # Warm golden highlight push on lit skin/hair (keeps shadows deep black)
                hl = np.clip((ff.max(axis=2, keepdims=True) - 110.0) / 145.0, 0.0, 1.0)
                ff[:, :, 2] = np.clip(ff[:, :, 2] + hl[:, :, 0] * 28.0, 0, 255)  # R
                ff[:, :, 1] = np.clip(ff[:, :, 1] + hl[:, :, 0] * 14.0, 0, 255)  # G
                ff[:, :, 0] = np.clip(ff[:, :, 0] - hl[:, :, 0] * 12.0, 0, 255)  # B

                # Golden rim-light contour extracted from segmentation mask edge (when seg active)
                if seg_model is not None and cached_mask is not None:
                    m_u8 = (fg_m[:, :, 0] * 255).astype(np.uint8)
                    kernel_r = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
                    rim = cv2.subtract(cv2.dilate(m_u8, kernel_r), cv2.erode(m_u8, kernel_r))
                    rim_f = (cv2.GaussianBlur(rim.astype(np.float32) / 255.0, (15, 15), 0))[:, :, None]
                    # Bias rim light softly toward top hair/shoulders
                    top_bias = np.linspace(1.0, 0.15, out_h, dtype=np.float32)[:, None, None]
                    rim_gold = np.zeros_like(ff)
                    rim_gold[:, :, 0] = 48.0
                    rim_gold[:, :, 1] = 152.0
                    rim_gold[:, :, 2] = 255.0
                    ff = np.clip(ff + rim_gold * rim_f * top_bias * 0.65, 0, 255)

                # Darken background toward near-pure black (#000000) & apply heavy vignette
                bg_dark = ff * 0.07
                comp = bg_dark * (1.0 - fg_m) + ff * fg_m
                comp *= heavy_vignette
                canvas = np.clip(comp, 0, 255).astype(np.uint8)

                # Falling white dust / particle streaks behind/around speaker
                _draw_dust_overlay(canvas, rel_t, dust_particles)

                # Eye-locked FOCUS camera viewfinder box with scanlines + micro glitch + RMS glow INSIDE ONLY
                rms_val = float(audio_rms[out_idx]) if (audio_rms is not None and out_idx < len(audio_rms)) else 0.25
                if smooth_face_info is not None:
                    re_x, re_y = smooth_face_info["right_eye"]
                    le_x, le_y = smooth_face_info["left_eye"]
                    fx, fy, fw, fh = smooth_face_info["box"]
                    # Map decoded-frame coords -> full_v (out_w x out_h)
                    re_cx = (re_x - x0_c) * (out_w / crop_w)
                    le_cx = (le_x - x0_c) * (out_w / crop_w)
                    eye_mid_y = ((re_y + le_y) * 0.5 - y0_c) * (out_h / crop_h)
                    eye_span = max(abs(le_cx - re_cx), fw * (out_w / crop_w) * 0.45)
                    box_w = max(320, min(int(out_w * 0.78), int(eye_span * 2.15)))
                    box_h = max(145, min(280, int(box_w * 0.40)))
                    eye_mid_x = (re_cx + le_cx) * 0.5
                    ex1 = int(eye_mid_x - box_w * 0.5)
                    ey1 = int(eye_mid_y - box_h * 0.52)
                    ex2 = ex1 + box_w
                    ey2 = ey1 + box_h
                else:
                    ex1, ey1, ex2, ey2 = out_w // 2 - 250, int(out_h * 0.27), out_w // 2 + 250, int(out_h * 0.40)
                _apply_focus_eye_box_hud(canvas, (ex1, ey1, ex2, ey2), rel_t, rms_val, out_idx)

                # Two-tier kinetic English captions (#FF1A1A gradient glow hero + white supporting line)
                active_ci = -1
                for ci, ch in enumerate(two_tier_chunks):
                    if ch["start"] <= rel_t < ch["end"]:
                        active_ci = ci
                        break
                if active_ci >= 0:
                    if active_ci not in two_tier_cache:
                        ch = two_tier_chunks[active_ci]
                        two_tier_cache[active_ci] = _render_two_tier_caption_rgba(out_w, ch["hero"], ch["sub"])
                    c_bgr, c_a = two_tier_cache[active_ci]
                    dt = rel_t - two_tier_chunks[active_ci]["start"]
                    if dt < 0.12:
                        p = dt / 0.12
                        fade_c = min(1.0, p * 1.25)
                        scale_c = 0.90 + 0.14 * min(1.0, p / 0.65) if p < 0.65 else 1.04 - 0.04 * ((p - 0.65) / 0.35)
                    else:
                        fade_c, scale_c = 1.0, 1.0
                    ch_h, ch_w = c_bgr.shape[:2]
                    if abs(scale_c - 1.0) > 0.008:
                        nw = max(4, int(round(ch_w * scale_c)))
                        nh = max(4, int(round(ch_h * scale_c)))
                        rc = cv2.resize(c_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
                        ra = cv2.resize(c_a[:, :, 0], (nw, nh), interpolation=cv2.INTER_LINEAR)[:, :, None] * fade_c
                    else:
                        rc, ra = c_bgr, c_a * fade_c
                        nw, nh = ch_w, ch_h
                    dst_y0 = int(out_h * 0.72) - (nh - ch_h) // 2
                    dst_x0 = (out_w - nw) // 2
                    x1_c, y1_c = min(out_w, dst_x0 + nw), min(out_h, dst_y0 + nh)
                    sx0_c, sy0_c = max(0, -dst_x0), max(0, -dst_y0)
                    dx0_c, dy0_c = max(0, dst_x0), max(0, dst_y0)
                    rw_c, rh_c = x1_c - dx0_c, y1_c - dy0_c
                    if rw_c > 0 and rh_c > 0:
                        roi_c = canvas[dy0_c:y1_c, dx0_c:x1_c].astype(np.float32)
                        c_roi = rc[sy0_c : sy0_c + rh_c, sx0_c : sx0_c + rw_c].astype(np.float32)
                        a_roi = ra[sy0_c : sy0_c + rh_c, sx0_c : sx0_c + rw_c]
                        canvas[dy0_c:y1_c, dx0_c:x1_c] = np.clip(roi_c * (1.0 - a_roi) + c_roi * a_roi, 0, 255).astype(np.uint8)

            # Dramatic BLACKOUT opening for non-barndoor styles; gentle outro fade for all
            shutter_openers = ("constant_pressure_blur", "shutter_dual_reveal", "sandwich_top_bottom", "hud_tracker_shutter", "editorial_depth_hud")
            if style_id not in shutter_openers:
                if rel_t < 0.14:
                    canvas[:] = 0
                elif rel_t < 0.42:
                    canvas = (canvas.astype(np.float32) * ((rel_t - 0.14) / 0.28)).astype(np.uint8)
            if rel_t > duration - 0.38 and style_id not in ("hud_tracker", "editorial_depth_hud"):
                canvas = (canvas.astype(np.float32) * max(0.0, (duration - rel_t) / 0.38)).astype(np.uint8)

            if proc.stdin is not None:
                proc.stdin.write(canvas.tobytes())

        # Outro card: dark charcoal film-scratch title for editorial_depth_hud, subscribe pop-up for others
        if popup_frames > 0 and proc.stdin is not None and style_id == "editorial_depth_hud":
            for p_idx in range(popup_frames):
                prog = p_idx / max(popup_frames - 1, 1)
                frame_out = _apply_grunge_charcoal_outro(out_w, out_h, "MASTER YOUR MIND", clean_handle, prog)
                proc.stdin.write(frame_out.tobytes())
        elif popup_frames > 0 and proc.stdin is not None:
            card_bgr, card_alpha = _build_subscribe_popup_card(out_w, out_h, clean_handle)
            ch, cw = card_bgr.shape[:2]
            # Soft moody blurred dark backdrop using final speaker frame if available
            if last_frame is not None:
                tail_crop = _crop_to_aspect(last_frame, smooth_cx, out_w, out_h)
                small_t = cv2.resize(tail_crop, (max(2, out_w // 4), max(2, out_h // 4)), interpolation=cv2.INTER_AREA)
                blur_t = cv2.GaussianBlur(small_t, (27, 27), 0)
                base_bg = (cv2.resize(blur_t, (out_w, out_h)).astype(np.float32) * 0.28).astype(np.uint8)
            else:
                base_bg = np.zeros((out_h, out_w, 3), dtype=np.uint8)

            for p_idx in range(popup_frames):
                pt = p_idx / max(out_fps, 1)
                # Spring overshoot pop-in (0.72 -> 1.05 -> 1.00) over first 0.36s
                if pt < 0.18:
                    scale = 0.72 + (1.05 - 0.72) * (pt / 0.18)
                elif pt < 0.36:
                    scale = 1.05 - 0.05 * ((pt - 0.18) / 0.18)
                else:
                    scale = 1.0 + 0.012 * math.sin((pt - 0.36) * 3.0)

                fade = 1.0
                if pt < 0.16:
                    fade = pt / 0.16
                elif pt > popup_sec - 0.38:
                    fade = max(0.0, (popup_sec - pt) / 0.38)

                nw = max(4, int(round(cw * scale)))
                nh = max(4, int(round(ch * scale)))
                rc = cv2.resize(card_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
                ra = cv2.resize(card_alpha[:, :, 0], (nw, nh), interpolation=cv2.INTER_LINEAR)[:, :, None] * fade
                x0 = (out_w - nw) // 2
                y0 = (out_h - nh) // 2
                x1, y1 = min(out_w, x0 + nw), min(out_h, y0 + nh)
                sx0, sy0 = max(0, -x0), max(0, -y0)
                dx0, dy0 = max(0, x0), max(0, y0)
                rw, rh = x1 - dx0, y1 - dy0

                frame_out = base_bg.copy()
                if pt > popup_sec - 0.38:
                    frame_out = (frame_out.astype(np.float32) * fade).astype(np.uint8)
                if rw > 0 and rh > 0:
                    roi = frame_out[dy0:y1, dx0:x1].astype(np.float32)
                    c_roi = rc[sy0 : sy0 + rh, sx0 : sx0 + rw].astype(np.float32)
                    a_roi = ra[sy0 : sy0 + rh, sx0 : sx0 + rw]
                    frame_out[dy0:y1, dx0:x1] = np.clip(roi * (1.0 - a_roi) + c_roi * a_roi, 0, 255).astype(np.uint8)

                proc.stdin.write(frame_out.tobytes())
    finally:
        if dec_proc is not None:
            try:
                if dec_proc.stdout is not None:
                    dec_proc.stdout.close()
                if dec_proc.poll() is None:
                    dec_proc.terminate()
                    dec_proc.wait(timeout=5)
            except Exception:
                try:
                    dec_proc.kill()
                except Exception:
                    pass
        if cap is not None:
            cap.release()
        if face_det is not None:
            face_det.close()
        if seg_model is not None:
            seg_model.close()
        if proc.stdin is not None:
            proc.stdin.close()

    stderr_out = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
    ret = proc.wait()
    if voice_wav.exists():
        try:
            voice_wav.unlink()
        except OSError:
            pass
    if ret != 0 or not output_mp4.exists() or output_mp4.stat().st_size == 0:
        raise RuntimeError(f"FFmpeg composite encode failed for {style_id} (code={ret}): {stderr_out[-1000:]}")

    return output_mp4
