"""Smart 9:16 vertical speaker face-tracking reframer using OpenCV + MediaPipe.

Samples frames inside a clip window, detects hard scene cuts, smooths active
speaker X coordinates with an exponential moving average (EMA), and falls back
gracefully to center cropping when no face is visible or MediaPipe is absent.
"""

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("auto_clipper.reframe")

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


@dataclass
class ReframePlan:
    """Crop geometry and FFmpeg filter expression for a clip segment."""

    src_width: int
    src_height: int
    crop_width: int
    crop_height: int
    crop_y: int
    default_crop_x: int
    keyframes: list[tuple[float, int, bool]]  # (clip_rel_sec, crop_x, is_scene_cut)
    crop_filter: str
    tracker_used: str
    head_y_ratio: float = 0.35
    face_detected_ratio: float = 0.0


def _make_even(value: int) -> int:
    value = max(2, int(value))
    return value - (value % 2)


def compute_crop_dimensions(src_w: int, src_h: int, target_w: int = 1080, target_h: int = 1920) -> tuple[int, int, int]:
    """Compute even-sized (crop_w, crop_h, crop_y) matching target aspect ratio."""
    target_ratio = target_w / target_h
    src_ratio = src_w / max(src_h, 1)

    if src_ratio > target_ratio:
        # Wide landscape video (e.g. 16:9 -> crop left/right horizontally)
        crop_h = _make_even(src_h)
        crop_w = _make_even(round(crop_h * target_ratio))
        crop_w = min(crop_w, _make_even(src_w))
        crop_y = 0
    else:
        # Already vertical or taller than target -> crop top/bottom gently
        crop_w = _make_even(src_w)
        crop_h = _make_even(round(crop_w / target_ratio))
        crop_h = min(crop_h, _make_even(src_h))
        crop_y = max(0, (src_h - crop_h) // 2)

    return crop_w, crop_h, crop_y


def probe_video_dimensions(video_path: Path) -> tuple[int, int, float]:
    """Return (width, height, fps) using OpenCV with FFprobe fallback."""
    if cv2 is not None:
        cap = cv2.VideoCapture(str(video_path))
        if cap.isOpened():
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            fps = float(cap.get(cv2.CAP_PROP_FPS) or 30.0)
            cap.release()
            if w > 0 and h > 0:
                return w, h, fps

    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,r_frame_rate",
        "-of",
        "json",
        str(video_path),
    ]
    try:
        out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
        info = json.loads(out)
        stream = (info.get("streams") or [{}])[0]
        w = int(stream.get("width") or 1920)
        h = int(stream.get("height") or 1080)
        rate_str = str(stream.get("r_frame_rate") or "30/1")
        if "/" in rate_str:
            num, den = rate_str.split("/", 1)
            fps = float(num) / max(float(den), 1.0)
        else:
            fps = float(rate_str)
        return w, h, fps
    except Exception as exc:
        logger.warning("Could not probe video dimensions for %s (%s); assuming 1920x1080@30.", video_path.name, exc)
        return 1920, 1080, 30.0


def smooth_speaker_track(
    raw_samples: list[tuple[float, float | None, bool]],
    src_w: int,
    crop_w: int,
    ema_alpha: float = 0.19,
    deadband_px: int = 24,
    max_keyframes: int = 28,
) -> list[tuple[float, int, bool]]:
    """Convert raw (rel_time, face_center_x_or_none, is_scene_cut) into smooth crop_x keyframes.

    Uses gimbal-style deadband + EMA smoothing + velocity clamping within each shot,
    holds framing through brief face dropouts, and snaps cleanly on hard scene cuts.
    """
    max_x = max(0, src_w - crop_w)
    center_x = max_x // 2

    if not raw_samples or max_x == 0:
        return [(0.0, center_x, True)]

    adaptive_deadband = max(deadband_px, int(crop_w * 0.032))
    max_step_px = max(32.0, crop_w * 0.14)  # Prevents whip-pans during fast head turns

    smoothed: list[tuple[float, int, bool]] = []
    current_x: float = float(center_x)

    # Seed initial position from the first detected face within the first 2.5 seconds
    for t, face_x, is_cut in raw_samples:
        if t > 2.5 or (is_cut and t > 0.1):
            break
        if face_x is not None:
            current_x = max(0.0, min(float(max_x), face_x - crop_w / 2.0))
            break

    for t, face_x, is_cut in raw_samples:
        if face_x is not None:
            target_x = max(0.0, min(float(max_x), face_x - crop_w / 2.0))
            delta = target_x - current_x
            if is_cut:
                # Snap immediately on hard multi-cam scene cuts
                current_x = target_x
            elif abs(delta) > adaptive_deadband:
                step = ema_alpha * delta
                # Velocity clamp for cinematic tripod/gimbal feel
                if step > max_step_px:
                    step = max_step_px
                elif step < -max_step_px:
                    step = -max_step_px
                current_x = max(0.0, min(float(max_x), current_x + step))
        elif is_cut:
            # No face visible on a new shot -> snap softly back to center framing
            current_x = float(center_x)
        # Brief dropout without a scene cut -> hold lock instead of snapping to center

        smoothed.append((round(t, 3), int(round(current_x)), is_cut))

    # Simplify keyframes while preserving all scene cuts and noticeable pans
    simplified: list[tuple[float, int, bool]] = [smoothed[0]]
    min_pan_delta = max(24, int(max_x * 0.045))
    for item in smoothed[1:]:
        prev_t, prev_x, _ = simplified[-1]
        cur_t, cur_x, is_cut = item
        if is_cut or (abs(cur_x - prev_x) >= min_pan_delta and (cur_t - prev_t) >= 0.4):
            simplified.append(item)

    if simplified[-1][0] < smoothed[-1][0]:
        simplified.append((smoothed[-1][0], simplified[-1][1], False))

    # Cap total keyframes to avoid deeply nested FFmpeg expressions
    if len(simplified) > max_keyframes:
        cuts = [kf for kf in simplified if kf[2]]
        non_cuts = [kf for kf in simplified if not kf[2]]
        keep_non_cuts = max(0, max_keyframes - len(cuts))
        if keep_non_cuts > 0 and non_cuts:
            step = max(1, len(non_cuts) / keep_non_cuts)
            sampled = [non_cuts[int(i * step)] for i in range(keep_non_cuts) if int(i * step) < len(non_cuts)]
        else:
            sampled = []
        simplified = sorted(set(cuts + sampled + [simplified[0], simplified[-1]]), key=lambda k: k[0])

    return simplified


def build_ffmpeg_crop_expression(keyframes: list[tuple[float, int, bool]], default_x: int) -> str:
    """Build a compact FFmpeg X expression supporting smooth pans and hard scene-cut snaps."""
    if not keyframes:
        return str(default_x)
    if len(keyframes) == 1:
        return str(keyframes[0][1])

    # Collapse consecutive identical x values to keep FFmpeg filter expressions compact
    xs = [k[1] for k in keyframes]
    if max(xs) - min(xs) <= 12:
        return str(int(round(sum(xs) / len(xs))))

    deduped: list[tuple[float, int, bool]] = [keyframes[0]]
    for i in range(1, len(keyframes) - 1):
        prev_x = deduped[-1][1]
        cur_t, cur_x, cur_cut = keyframes[i]
        next_x = keyframes[i + 1][1]
        if cur_x == prev_x and cur_x == next_x and not cur_cut:
            continue
        deduped.append((cur_t, cur_x, cur_cut))
    deduped.append(keyframes[-1])
    keyframes = deduped

    # Build nested piecewise expression from right to left
    # Use time `t` (clip-relative seconds)
    expr = str(keyframes[-1][1])
    for i in range(len(keyframes) - 2, -1, -1):
        t0, x0, _ = keyframes[i]
        t1, x1, next_is_cut = keyframes[i + 1]
        if t1 <= t0:
            continue
        if next_is_cut or x0 == x1:
            segment = f"{x0}"
        else:
            dt = round(t1 - t0, 3)
            dx = x1 - x0
            segment = f"{x0}+({dx})*(t-{round(t0, 3)})/{dt}"
        expr = f"if(lt(t,{round(t1, 3)}),{segment},{expr})"

    return expr


def _detect_best_face_center_x(
    detections: list[tuple[float, float, float, float]],
    frame_w: int,
    prev_center_x: float | None,
) -> float | None:
    """Pick the active speaker face X-center from (x_center_px, width_px, height_px, score) list."""
    if not detections:
        return None
    if len(detections) == 1:
        return detections[0][0]

    best_score = -1.0
    best_x = detections[0][0]
    for cx, fw, fh, conf in detections:
        area_ratio = (fw * fh) / max(float(frame_w * frame_w), 1.0)
        # Strong active-speaker hysteresis: keep locking onto tracked speaker
        # unless another face is significantly larger or closer to center.
        continuity = 1.0
        if prev_center_x is not None:
            dist_norm = abs(cx - prev_center_x) / max(float(frame_w), 1.0)
            if dist_norm <= 0.14:
                continuity = 1.28  # Lock firmly onto current speaker
            else:
                continuity = max(0.45, 1.0 - dist_norm * 0.65)
        rank = (area_ratio * 100.0 + conf * 1.5) * continuity
        if rank > best_score:
            best_score = rank
            best_x = cx
    return best_x


def create_reframe_plan(
    video_path: Path,
    clip_start: float,
    clip_end: float,
    target_w: int = 1080,
    target_h: int = 1920,
    sample_fps: float = 5.0,
) -> ReframePlan:
    """Analyze clip frames and produce a smart 9:16 FFmpeg crop plan."""
    src_w, src_h, src_fps = probe_video_dimensions(video_path)
    crop_w, crop_h, crop_y = compute_crop_dimensions(src_w, src_h, target_w, target_h)
    default_x = max(0, (src_w - crop_w) // 2)

    # No horizontal panning needed if already 9:16 or vertical
    if src_w - crop_w <= 16 or cv2 is None or np is None:
        crop_filter = f"crop={crop_w}:{crop_h}:{default_x}:{crop_y}"
        return ReframePlan(
            src_width=src_w,
            src_height=src_h,
            crop_width=crop_w,
            crop_height=crop_h,
            crop_y=crop_y,
            default_crop_x=default_x,
            keyframes=[(0.0, default_x, True)],
            crop_filter=crop_filter,
            tracker_used="center-fallback" if src_w - crop_w > 16 else "native-vertical",
        )

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        crop_filter = f"crop={crop_w}:{crop_h}:{default_x}:{crop_y}"
        return ReframePlan(
            src_width=src_w,
            src_height=src_h,
            crop_width=crop_w,
            crop_height=crop_h,
            crop_y=crop_y,
            default_crop_x=default_x,
            keyframes=[(0.0, default_x, True)],
            crop_filter=crop_filter,
            tracker_used="center-fallback",
        )

    # Initialize MediaPipe Face Detection (or Haar cascade fallback if unavailable)
    mp_detector = None
    haar_detector = None
    tracker_used = "center-fallback"

    if mp is not None and hasattr(mp, "solutions") and hasattr(mp.solutions, "face_detection"):
        try:
            mp_detector = mp.solutions.face_detection.FaceDetection(
                model_selection=1,  # Full-range model ideal for podcast wide/medium shots
                min_detection_confidence=0.45,
            )
            tracker_used = "mediapipe"
        except Exception as exc:
            logger.warning("MediaPipe init failed (%s); falling back to OpenCV Haar.", exc)

    if mp_detector is None:
        try:
            cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
            haar_detector = cv2.CascadeClassifier(cascade_path)
            if not haar_detector.empty():
                tracker_used = "opencv-haar"
            else:
                haar_detector = None
        except Exception:
            haar_detector = None

    raw_samples: list[tuple[float, float | None, bool]] = []
    step_frames = max(1, int(round(src_fps / max(sample_fps, 1.0))))
    start_frame = max(0, int(round(clip_start * src_fps)))
    end_frame = max(start_frame + 1, int(round(clip_end * src_fps)))

    cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    prev_small_gray = None
    prev_face_cx: float | None = None
    faces_found = 0
    head_y_ratios: list[float] = []

    try:
        frame_idx = start_frame
        while frame_idx <= end_frame:
            ok, frame = cap.read()
            if not ok or frame is None:
                break

            if (frame_idx - start_frame) % step_frames == 0:
                rel_t = (frame_idx - start_frame) / max(src_fps, 1.0)

                # Hard scene cut detection via downscaled grayscale frame difference
                small_gray = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (96, 54))
                is_cut = len(raw_samples) == 0
                if prev_small_gray is not None:
                    diff = float(np.mean(np.abs(small_gray.astype(np.float32) - prev_small_gray.astype(np.float32))))
                    if diff > 28.0:
                        is_cut = True
                        prev_face_cx = None
                prev_small_gray = small_gray

                # Detect faces (track X center + vertical head eye-line ratio)
                detections: list[tuple[float, float, float, float]] = []
                head_y_by_cx: list[tuple[float, float]] = []
                if mp_detector is not None:
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    results = mp_detector.process(rgb)
                    if results and results.detections:
                        for det in results.detections:
                            bbox = det.location_data.relative_bounding_box
                            fw = max(0.0, bbox.width) * src_w
                            fh = max(0.0, bbox.height) * src_h
                            cx = (bbox.xmin + bbox.width / 2.0) * src_w
                            eye_y_ratio = max(0.08, min(0.85, bbox.ymin + bbox.height * 0.35))
                            score = float(det.score[0]) if det.score else 0.5
                            if fw >= src_w * 0.03:
                                detections.append((cx, fw, fh, score))
                                head_y_by_cx.append((cx, eye_y_ratio))
                elif haar_detector is not None:
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    scale = 640.0 / max(src_w, 1)
                    if scale < 1.0:
                        gray_small = cv2.resize(gray, (640, int(src_h * scale)))
                    else:
                        gray_small = gray
                        scale = 1.0
                    rects = haar_detector.detectMultiScale(gray_small, scaleFactor=1.15, minNeighbors=5, minSize=(28, 28))
                    for (x, y, w, h) in rects:
                        inv = 1.0 / scale
                        cx = (x + w / 2.0) * inv
                        eye_y_ratio = max(0.08, min(0.85, ((y + h * 0.35) * inv) / max(src_h, 1)))
                        detections.append((cx, w * inv, h * inv, 0.7))
                        head_y_by_cx.append((cx, eye_y_ratio))

                best_cx = _detect_best_face_center_x(detections, src_w, prev_face_cx)
                if best_cx is not None:
                    faces_found += 1
                    prev_face_cx = best_cx
                    nearest_y = min(head_y_by_cx, key=lambda item: abs(item[0] - best_cx))[1]
                    head_y_ratios.append(nearest_y)

                raw_samples.append((rel_t, best_cx, is_cut))

            frame_idx += 1
    finally:
        cap.release()
        if mp_detector is not None:
            mp_detector.close()

    keyframes = smooth_speaker_track(raw_samples, src_w=src_w, crop_w=crop_w)
    x_expr = build_ffmpeg_crop_expression(keyframes, default_x)

    if faces_found == 0:
        tracker_used = "center-fallback (no face detected)"

    avg_head_y = round(sum(head_y_ratios) / len(head_y_ratios), 3) if head_y_ratios else 0.35
    face_ratio = round(faces_found / max(len(raw_samples), 1), 3)

    # Wrap expression in single quotes when it contains commas so FFmpeg filtergraph parses cleanly
    if "," in x_expr:
        crop_filter = f"crop={crop_w}:{crop_h}:'{x_expr}':{crop_y}"
    else:
        crop_filter = f"crop={crop_w}:{crop_h}:{x_expr}:{crop_y}"

    logger.info(
        "Reframe plan ready: %s | %dx%d -> %dx%d | samples=%d, faces=%d (%.0f%%), head_y=%.2f, keyframes=%d",
        tracker_used,
        src_w,
        src_h,
        crop_w,
        crop_h,
        len(raw_samples),
        faces_found,
        face_ratio * 100.0,
        avg_head_y,
        len(keyframes),
    )

    return ReframePlan(
        src_width=src_w,
        src_height=src_h,
        crop_width=crop_w,
        crop_height=crop_h,
        crop_y=crop_y,
        default_crop_x=default_x,
        keyframes=keyframes,
        crop_filter=crop_filter,
        tracker_used=tracker_used,
        head_y_ratio=avg_head_y,
        face_detected_ratio=face_ratio,
    )


def measure_speaker_face_ratio(
    video_path: Path,
    clip_start: float,
    clip_end: float,
    samples: int = 10,
) -> float:
    """Return fraction (0.0-1.0) of evenly spaced frames inside clip where a clear human face is visible."""
    if cv2 is None or not video_path.exists():
        return 1.0  # Do not block clipping if OpenCV is absent in test environment

    duration = max(1.0, float(clip_end) - float(clip_start))
    n_samples = max(3, int(samples))
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return 0.0

    mp_detector = None
    haar_detector = None
    if mp is not None and hasattr(mp, "solutions"):
        try:
            mp_detector = mp.solutions.face_detection.FaceDetection(
                model_selection=1,
                min_detection_confidence=0.48,
            )
        except Exception:
            mp_detector = None
    if mp_detector is None:
        cascade_path = getattr(cv2.data, "haarcascades", "") + "haarcascade_frontalface_default.xml"
        if cascade_path:
            haar_detector = cv2.CascadeClassifier(cascade_path)

    hits = 0
    checked = 0
    try:
        for i in range(n_samples):
            frac = (i + 0.5) / n_samples
            ts = float(clip_start) + duration * frac
            cap.set(cv2.CAP_PROP_POS_MSEC, ts * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            checked += 1
            h, w = frame.shape[:2]
            scale = min(1.0, 480.0 / max(w, 1))
            small = cv2.resize(frame, (max(2, int(w * scale)), max(2, int(h * scale)))) if scale < 1.0 else frame
            found = False
            if mp_detector is not None:
                rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
                res = mp_detector.process(rgb)
                if res and res.detections:
                    for det in res.detections:
                        bb = det.location_data.relative_bounding_box
                        # Require meaningful visible speaker face (not a tiny crowd background speck)
                        if bb.width * bb.height >= 0.008:
                            found = True
                            break
            elif haar_detector is not None:
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                rects = haar_detector.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(28, 28))
                found = len(rects) > 0
            if found:
                hits += 1
    finally:
        cap.release()
        if mp_detector is not None:
            mp_detector.close()

    if checked == 0:
        return 0.0
    return round(hits / checked, 3)

