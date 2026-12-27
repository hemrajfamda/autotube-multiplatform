"""Zero-API-key multi-style visual compositor, auto style selector, and SFX generator.

Implements 7 visual styles (100% free, local OpenCV + MediaPipe + NumPy SFX):
  - STYLE_1: hud_tracker           (pure black strip, live MediaPipe #E11D2E HUD boxes + coords)
  - STYLE_2: stage_cutout_rgb      (pure black cutout, red/cyan RGB rim glow, captions above head)
  - STYLE_3: glow_podcast          (full-bleed dark podcast, heavy vignette, Ken Burns, red glow)
  - STYLE_4: editorial_broll       (moody speaker + local procedural B-roll cutaways + script/serif)
  - STYLE_5: text_roll_broll       (alternating speaker <-> full-screen kinetic text-roll B-roll)
  - STYLE_6: cinematic_split_cut   (noir high-contrast + alternating 1.00x/1.10x shutter cuts + progress bar)
  - STYLE_7: kinetic_highlight_box (punchy tight captions w/ crimson highlight box + blackout climax card)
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

STYLES_JSON_PATH = BASE_DIR / "prompts" / "styles.json"
STYLE_ORDER = ("hud_tracker", "stage_cutout_rgb", "glow_podcast", "editorial_broll")
SHOWCASE4_STYLES = ("hud_tracker", "text_roll_broll", "cinematic_split_cut", "kinetic_highlight_box")
COMPOSITED_STYLES = (
    "hud_tracker",
    "stage_cutout_rgb",
    "editorial_broll",
    "text_roll_broll",
    "cinematic_split_cut",
    "kinetic_highlight_box",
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

    if style_id == "hud_tracker":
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

    # Gentle fade in/out to avoid clicks
    fade_len = min(int(0.35 * sample_rate), n_samples // 4)
    if fade_len > 0:
        bed[:fade_len] *= np.linspace(0.0, 1.0, fade_len, dtype=np.float32)
        bed[-fade_len:] *= np.linspace(1.0, 0.0, fade_len, dtype=np.float32)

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

    # Fine monochrome film grain (half-res scaled up for speed)
    rng = np.random.default_rng(int(rel_t * 18) + variant * 313)
    grain_s = rng.integers(-6, 7, size=(height // 4, width // 4, 1), dtype=np.int16).astype(np.float32)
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
    # Keep 58% saturation so skin tones & reds stay rich while background goes cinematic moody
    f = gray * 0.42 + f * 0.58
    f = (f - 122.0) * 1.18 + 114.0
    f[:, :, 0] *= 1.03  # subtle cool shadow tint
    return np.clip(f, 0, 255).astype(np.uint8)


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
) -> Path:
    """Composite visual styles frame-by-frame via OpenCV + MediaPipe straight into FFmpeg."""
    if cv2 is None or np is None:
        raise RuntimeError("OpenCV and NumPy are required for multi-style compositing.")

    out_w = int(settings.output_width)
    out_h = int(settings.output_height)
    out_fps = int(settings.output_fps)
    duration = max(1.0, clip_end - clip_start)
    outro_sec = 1.15 if style_id == "hud_tracker" else (0.75 if style_id in ("editorial_broll", "text_roll_broll") else 0.55)
    total_frames = int(round(duration * out_fps))
    windows = text_roll_windows or []

    cap = cv2.VideoCapture(str(source_video))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open source video: {source_video}")

    src_fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920)
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080)
    cap.set(cv2.CAP_PROP_POS_MSEC, clip_start * 1000.0)

    # Initialize MediaPipe Face Detection & optional Selfie Segmentation
    face_det = None
    seg_model = None
    if mp is not None and hasattr(mp, "solutions"):
        try:
            face_det = mp.solutions.face_detection.FaceDetection(model_selection=1, min_detection_confidence=0.45)
        except Exception:
            face_det = None
        if style_id in ("stage_cutout_rgb", "hud_tracker"):
            try:
                seg_model = mp.solutions.selfie_segmentation.SelfieSegmentation(model_selection=1)
            except Exception:
                seg_model = None

    from core.render import escape_ffmpeg_filter_path
    ass_escaped = escape_ffmpeg_filter_path(ass_path)

    # Build single-pass FFmpeg encoder receiving raw BGR24 frames on stdin
    cmd: list[str] = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "bgr24",
        "-s", f"{out_w}x{out_h}", "-r", str(out_fps),
        "-i", "-",
        "-ss", f"{clip_start:.3f}", "-t", f"{duration:.3f}",
        "-i", str(source_video),
    ]
    if sfx_wav is not None and sfx_wav.exists():
        cmd.extend(["-i", str(sfx_wav)])
        audio_filter = (
            f"[1:a]aresample=48000,loudnorm=I={settings.target_lufs:.1f}:TP=-1.5:LRA=11[voice];"
            f"[2:a]aresample=48000,volume=0.58[sfx];"
            f"[voice][sfx]amix=inputs=2:duration=first:dropout_transition=1,"
            f"afade=t=in:st=0:d=0.14,afade=t=out:st={max(0.0, duration - 0.35):.3f}:d=0.35[a_out]"
        )
    else:
        audio_filter = (
            f"[1:a]aresample=48000,loudnorm=I={settings.target_lufs:.1f}:TP=-1.5:LRA=11,"
            f"afade=t=in:st=0:d=0.14,afade=t=out:st={max(0.0, duration - 0.35):.3f}:d=0.35[a_out]"
        )

    cmd.extend([
        "-filter_complex",
        f"[0:v]ass='{ass_escaped}'[v_out];{audio_filter}",
        "-map", "[v_out]", "-map", "[a_out]",
        "-c:v", "libx264", "-preset", "fast", "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-r", str(out_fps),
        "-c:a", "aac", "-b:a", settings.audio_bitrate, "-ac", "2",
        "-movflags", "+faststart",
        str(output_mp4),
    ])

    logger.info("Compositing %s (%dx%d @ %dfps, %.1fs)...", style_id, out_w, out_h, out_fps, duration)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    # Smooth tracking state
    smooth_cx = src_w / 2.0
    smooth_face_box: tuple[float, float, float, float] | None = None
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
    strip_feather[:, -hf_px:, 0] *= np.linspace(1.0, 0.0, hf_px, dtype=np.float32)[None, :]

    cutout_w, cutout_h = 840, 660
    cutout_x0 = (out_w - cutout_w) // 2
    cutout_y0 = int(out_h * 0.44)
    yy_o, xx_o = np.ogrid[:cutout_h, :cutout_w]
    oval_dist = ((xx_o - cutout_w / 2.0) / (cutout_w * 0.46)) ** 2 + ((yy_o - cutout_h * 0.56) / (cutout_h * 0.52)) ** 2
    oval_mask = np.clip(1.0 - (oval_dist - 0.65) / 0.35, 0.0, 1.0).astype(np.float32)

    yy_r, xx_r = np.ogrid[:out_h, :out_w]
    dist_r = np.sqrt(((xx_r - out_w * 0.5) / (out_w * 0.65)) ** 2 + ((yy_r - out_h * 0.5) / (out_h * 0.48)) ** 2)
    base_radial = np.clip(1.0 - dist_r * 0.78, 0.06, 1.0).astype(np.float32) ** 1.45

    # Precompute subtle scanline multiplier for upgraded hud_tracker
    scanlines = np.ones((strip_h, 1, 1), dtype=np.float32)
    scanlines[::4, 0, 0] = 0.90

    # Precompute transition edge times for whip-dip SFX/blackout sync
    window_edges = [t_edge for ws, we in windows for t_edge in (ws, we) if t_edge < duration - 0.1]

    try:
        for out_idx in range(total_frames):
            rel_t = out_idx / max(out_fps, 1)
            target_src_idx = int(round(rel_t * src_fps))
            while src_frame_idx < target_src_idx:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                last_frame = frame
                src_frame_idx += 1

            if last_frame is None:
                break

            # Detect face every 3rd frame for speed + smooth tracking
            if face_det is not None and (out_idx % 3 == 0 or smooth_face_box is None):
                small_rgb = cv2.cvtColor(cv2.resize(last_frame, (480, max(2, int(480 * src_h / src_w)))), cv2.COLOR_BGR2RGB)
                res = face_det.process(small_rgb)
                if res and res.detections:
                    best = max(res.detections, key=lambda d: d.location_data.relative_bounding_box.width * d.location_data.relative_bounding_box.height)
                    bb = best.location_data.relative_bounding_box
                    fx = bb.xmin * src_w
                    fy = bb.ymin * src_h
                    fw = bb.width * src_w
                    fh = bb.height * src_h
                    fcx = fx + fw / 2.0
                    smooth_cx = 0.25 * fcx + 0.75 * smooth_cx
                    if smooth_face_box is None:
                        smooth_face_box = (fx, fy, fw, fh)
                    else:
                        sx, sy, sw, sh = smooth_face_box
                        smooth_face_box = (0.3 * fx + 0.7 * sx, 0.3 * fy + 0.7 * sy, 0.3 * fw + 0.7 * sw, 0.3 * fh + 0.7 * sh)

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

            # Dramatic BLACKOUT opening (0.00-0.38s) across all composited styles
            if rel_t < 0.14:
                canvas[:] = 0
            elif rel_t < 0.42:
                canvas = (canvas.astype(np.float32) * ((rel_t - 0.14) / 0.28)).astype(np.uint8)
            elif rel_t > duration - 0.38 and style_id != "hud_tracker":
                canvas = (canvas.astype(np.float32) * max(0.0, (duration - rel_t) / 0.38)).astype(np.uint8)

            if proc.stdin is not None:
                proc.stdin.write(canvas.tobytes())
    finally:
        cap.release()
        if face_det is not None:
            face_det.close()
        if seg_model is not None:
            seg_model.close()
        if proc.stdin is not None:
            proc.stdin.close()

    stderr_out = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
    ret = proc.wait()
    if ret != 0 or not output_mp4.exists() or output_mp4.stat().st_size == 0:
        raise RuntimeError(f"FFmpeg composite encode failed for {style_id} (code={ret}): {stderr_out[-1000:]}")

    return output_mp4
