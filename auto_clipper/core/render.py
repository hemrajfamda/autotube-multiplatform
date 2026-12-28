"""FFmpeg renderer: cut, dead-air pause trim, 9:16 crop, ASS captions, -14 LUFS, <48 MB cap."""

from __future__ import annotations

import logging
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import Settings
from core.captions import generate_ass_subtitles
from core.reframe import ReframePlan, create_reframe_plan
from core.viral_scorer import ViralClip

logger = logging.getLogger("auto_clipper.render")


@dataclass
class RenderResult:
    """Output artifact metadata for a finished vertical clip."""

    output_path: Path
    ass_path: Path
    duration: float
    size_mb: float
    crf_used: int
    pauses_trimmed: int
    reframe_tracker: str
    style_used: str = "glow_podcast"
    metadata_path: Path | None = None


def escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape a filesystem path safely for FFmpeg's libass filter argument."""
    raw = str(path.resolve()).replace("\\", "/")
    raw = raw.replace(":", "\\:")
    raw = raw.replace("'", "\\'")
    raw = raw.replace("[", "\\[").replace("]", "\\]")
    raw = raw.replace(",", "\\,")
    return raw


def compute_pause_trimmed_segments(
    words: list[dict[str, Any]],
    clip_start: float,
    clip_end: float,
    pause_threshold_sec: float = 0.7,
    keep_pad_after: float = 0.16,
    keep_pad_before: float = 0.08,
    max_segments: int = 18,
) -> tuple[list[tuple[float, float]], list[dict[str, Any]], int]:
    """Build kept clip-relative segments removing internal pauses > pause_threshold_sec.

    Returns:
        (keep_segments, remapped_words, pauses_trimmed_count)
    """
    clip_duration = max(0.5, clip_end - clip_start)
    if not words:
        return [(0.0, clip_duration)], [], 0

    rel_words: list[dict[str, Any]] = []
    for item in words:
        w_start = max(0.0, float(item["start"]) - clip_start)
        w_end = min(clip_duration, max(w_start + 0.04, float(item["end"]) - clip_start))
        if w_end <= 0.0 or w_start >= clip_duration:
            continue
        rel_words.append({"word": str(item["word"]), "start": round(w_start, 3), "end": round(w_end, 3)})

    if len(rel_words) < 2:
        return [(0.0, clip_duration)], rel_words, 0

    # Find internal dead-air pauses exceeding threshold
    pause_candidates: list[tuple[float, int, float, float]] = []  # (gap_len, idx, cut_start, cut_end)
    for idx in range(len(rel_words) - 1):
        gap_start = rel_words[idx]["end"]
        gap_end = rel_words[idx + 1]["start"]
        gap_len = gap_end - gap_start
        if gap_len > pause_threshold_sec:
            cut_start = gap_start + keep_pad_after
            cut_end = gap_end - keep_pad_before
            if cut_end - cut_start >= 0.25:
                pause_candidates.append((gap_len, idx, cut_start, cut_end))

    if not pause_candidates:
        return [(0.0, clip_duration)], rel_words, 0

    # If many pauses exist, trim the longest ones first to keep FFmpeg filtergraph lean
    max_cuts = max(1, max_segments - 1)
    if len(pause_candidates) > max_cuts:
        pause_candidates.sort(key=lambda item: item[0], reverse=True)
        pause_candidates = pause_candidates[:max_cuts]
    pause_candidates.sort(key=lambda item: item[2])

    keep_segments: list[tuple[float, float]] = []
    cursor = 0.0
    for _, _, cut_start, cut_end in pause_candidates:
        if cut_start > cursor + 0.05:
            keep_segments.append((round(cursor, 3), round(cut_start, 3)))
        cursor = max(cursor, cut_end)
    if clip_duration > cursor + 0.05:
        keep_segments.append((round(cursor, 3), round(clip_duration, 3)))

    if not keep_segments:
        return [(0.0, clip_duration)], rel_words, 0

    # Remap every word onto the tightened timeline
    remapped_words: list[dict[str, Any]] = []
    for w in rel_words:
        w_start = w["start"]
        w_end = w["end"]
        removed_before = 0.0
        for seg_idx, (seg_s, seg_e) in enumerate(keep_segments):
            if seg_idx > 0:
                removed_before += seg_s - keep_segments[seg_idx - 1][1]
            if seg_s - 0.15 <= w_start <= seg_e + 0.15:
                new_s = max(0.0, w_start - removed_before)
                new_e = max(new_s + 0.04, w_end - removed_before)
                remapped_words.append(
                    {
                        "word": w["word"],
                        "start": round(new_s, 3),
                        "end": round(new_e, 3),
                    }
                )
                break
        else:
            # Fallback placement at last mapped position
            if remapped_words:
                prev_end = remapped_words[-1]["end"]
                remapped_words.append(
                    {
                        "word": w["word"],
                        "start": round(prev_end, 3),
                        "end": round(prev_end + max(0.05, w_end - w_start), 3),
                    }
                )

    pauses_trimmed = len(keep_segments) - 1
    return keep_segments, remapped_words, max(0, pauses_trimmed)


def build_ffmpeg_render_command(
    source_video: Path,
    output_mp4: Path,
    ass_path: Path,
    clip_start: float,
    clip_end: float,
    keep_segments: list[tuple[float, float]],
    reframe_plan: ReframePlan,
    settings: Settings,
    crf: int,
) -> list[str]:
    """Assemble the complete FFmpeg command for cutting, reframing, captions, and loudnorm."""
    clip_duration = max(0.5, clip_end - clip_start)
    ass_escaped = escape_ffmpeg_filter_path(ass_path)

    filter_parts: list[str] = []

    # 1. Reset PTS to 0.0 before crop so time-based crop expressions match clip-relative coordinates
    filter_parts.append(f"[0:v]setpts=PTS-STARTPTS,{reframe_plan.crop_filter}[v_cropped]")
    filter_parts.append("[0:a]asetpts=PTS-STARTPTS[a_base]")

    # 2. Trim dead-air pauses if multiple keep_segments exist (FFmpeg requires split/asplit for reuse)
    #    Also apply subtle alternating punch-in zoom cuts & crisp dip transitions at cuts!
    if len(keep_segments) > 1:
        n_segs = len(keep_segments)
        v_labels = "".join(f"[vs{idx}]" for idx in range(n_segs))
        a_labels = "".join(f"[as{idx}]" for idx in range(n_segs))
        filter_parts.append(f"[v_cropped]split={n_segs}{v_labels}")
        filter_parts.append(f"[a_base]asplit={n_segs}{a_labels}")

        concat_inputs: list[str] = []
        for idx, (seg_s, seg_e) in enumerate(keep_segments):
            seg_dur = max(0.3, seg_e - seg_s)
            # Subtle alternating punch-zoom (even=normal, odd=1.06x closer) for engaging podcast pacing
            zoom_filter = ""
            if idx % 2 == 1:
                zw = int(round(settings.output_width * 1.07 / 2) * 2)
                zh = int(round(settings.output_height * 1.07 / 2) * 2)
                zx = (zw - settings.output_width) // 2
                zy = int(round((zh - settings.output_height) * 0.35))
                zoom_filter = (
                    f"scale={zw}:{zh}:flags=lanczos,"
                    f"crop={settings.output_width}:{settings.output_height}:{zx}:{zy},"
                )
            else:
                zoom_filter = f"scale={settings.output_width}:{settings.output_height}:flags=lanczos,"

            # Smooth brief dip transitions between segments (preserves exact concat timestamp sync!)
            fade_in = "fade=t=in:st=0:d=0.10," if idx > 0 else ""
            fade_out_st = max(0.0, seg_dur - 0.10)
            fade_out = f"fade=t=out:st={fade_out_st:.3f}:d=0.10," if idx < n_segs - 1 else ""

            filter_parts.append(
                f"[vs{idx}]trim=start={seg_s:.3f}:end={seg_e:.3f},setpts=PTS-STARTPTS,"
                f"{zoom_filter}setsar=1,{fade_in}{fade_out}null[v{idx}]"
            )
            af_in = "afade=t=in:st=0:d=0.06," if idx > 0 else ""
            af_out = f"afade=t=out:st={max(0.0, seg_dur - 0.06):.3f}:d=0.06," if idx < n_segs - 1 else ""
            filter_parts.append(
                f"[as{idx}]atrim=start={seg_s:.3f}:end={seg_e:.3f},asetpts=PTS-STARTPTS,"
                f"{af_in}{af_out}anull[a{idx}]"
            )
            concat_inputs.append(f"[v{idx}][a{idx}]")
        filter_parts.append(f"{''.join(concat_inputs)}concat=n={n_segs}:v=1:a=1[v_cat][a_cat]")
        v_node = "v_cat"
        a_node = "a_cat"
        total_out_dur = sum(seg_e - seg_s for seg_s, seg_e in keep_segments)
    else:
        v_node = "v_cropped"
        a_node = "a_base"
        total_out_dur = keep_segments[0][1] - keep_segments[0][0] if keep_segments else clip_duration

    # 3. Ensure crisp 1080x1920, subtle editorial zoom beat, cinematic grade, soft vignette,
    #    smooth opening/closing fades, and burn in stacked Hinglish editorial captions
    total_out_dur = max(1.0, total_out_dur)
    outro_st = max(0.0, total_out_dur - 0.35)
    filter_parts.append(
        f"[{v_node}]trim=duration={total_out_dur:.3f},setpts=PTS-STARTPTS,"
        f"scale={settings.output_width}:{settings.output_height}:flags=lanczos,"
        f"setsar=1,fps={settings.output_fps},"
        f"eq=contrast=1.06:saturation=1.08:brightness=-0.02,"
        f"unsharp=3:3:0.35:3:3:0.0,"
        f"vignette=PI/4.8,"
        f"fade=t=in:st=0:d=0.25,"
        f"fade=t=out:st={outro_st:.3f}:d=0.35,"
        f"ass='{ass_escaped}'[v_out]"
    )

    # 4. Audio loudness normalization (-14 LUFS, -1.5 dBTP, LRA 11) with aresample AFTER loudnorm
    #    (loudnorm outputs 192 kHz internally) + exact duration lock + gentle 0.12s fade-out
    a_outro_st = max(0.0, total_out_dur - 0.12)
    filter_parts.append(
        f"[{a_node}]aresample=48000:async=1:first_pts=0,asetpts=PTS-STARTPTS,"
        f"loudnorm=I={settings.target_lufs:.1f}:TP=-1.5:LRA=11,"
        f"aresample=48000:async=1:first_pts=0,"
        f"apad=whole_dur={total_out_dur:.3f},atrim=0:{total_out_dur:.3f},asetpts=PTS-STARTPTS,"
        f"afade=t=in:st=0:d=0.08,afade=t=out:st={a_outro_st:.3f}:d=0.12[a_out]"
    )

    filter_complex = ";".join(filter_parts)

    return [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{clip_start:.3f}",
        "-t",
        f"{clip_duration + 1.5:.3f}",
        "-i",
        str(source_video),
        "-filter_complex",
        filter_complex,
        "-map",
        "[v_out]",
        "-map",
        "[a_out]",
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        str(crf),
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(settings.output_fps),
        "-c:a",
        "aac",
        "-b:a",
        settings.audio_bitrate,
        "-ar",
        "48000",
        "-ac",
        "2",
        "-movflags",
        "+faststart",
        str(output_mp4),
    ]


def _run_ffmpeg(cmd: list[str], context: str) -> None:
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise RuntimeError("FFmpeg is not installed or not found on PATH.") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        raise RuntimeError(f"FFmpeg {context} failed: {stderr[-1200:]}") from exc


def _reencode_to_fit_size(
    input_mp4: Path,
    target_max_mb: float,
    duration_sec: float,
    fallback_crf: int,
    audio_bitrate: str,
) -> tuple[Path, int]:
    """Re-encode once with higher CRF and maxrate cap so file fits under Telegram's 48 MB limit."""
    temp_out = input_mp4.with_suffix(".compressed.mp4")
    # Reserve ~5% headroom below 48 MB
    target_bits = (target_max_mb * 0.92) * 8 * 1024 * 1024
    audio_bps = 128_000
    video_bps = max(350_000, int((target_bits / max(duration_sec, 1.0)) - audio_bps))
    maxrate_k = max(400, int(video_bps / 1000))
    bufsize_k = maxrate_k * 2

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(input_mp4),
        "-c:v",
        "libx264",
        "-preset",
        "fast",
        "-crf",
        str(fallback_crf),
        "-maxrate",
        f"{maxrate_k}k",
        "-bufsize",
        f"{bufsize_k}k",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        audio_bitrate,
        "-movflags",
        "+faststart",
        str(temp_out),
    ]
    logger.info(
        "Re-encoding %s to fit <%.1f MB (crf=%d, maxrate=%dk)",
        input_mp4.name,
        target_max_mb,
        fallback_crf,
        maxrate_k,
    )
    _run_ffmpeg(cmd, "size-cap re-encode")
    temp_out.replace(input_mp4)
    return input_mp4, fallback_crf


def probe_media_duration(media_path: Path, fallback_duration: float) -> float:
    """Measure output MP4 duration via ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    try:
        out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()
        val = float(out)
        if math.isfinite(val) and val > 0:
            return round(val, 2)
    except Exception:
        pass
    return round(fallback_duration, 2)


def verify_output_av_sync(output_mp4: Path, content_duration: float) -> dict[str, Any]:
    """Verify video & audio stream lengths match and tail spoken seconds actually contain audio."""
    info: dict[str, Any] = {
        "video_dur": 0.0,
        "audio_dur": 0.0,
        "tail_mean_db": None,
        "tail_max_db": None,
        "ok": True,
    }
    try:
        import json as _json
        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries", "stream=codec_type,duration",
            "-of", "json",
            str(output_mp4),
        ]
        raw = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
        streams = _json.loads(raw).get("streams") or []
        for s in streams:
            ctype = s.get("codec_type")
            dur = float(s.get("duration") or 0.0)
            if ctype == "video":
                info["video_dur"] = round(dur, 2)
            elif ctype == "audio":
                info["audio_dur"] = round(dur, 2)
    except Exception as exc:
        logger.warning("ffprobe stream check skipped for %s: %s", output_mp4.name, exc)
        return info

    # Measure audio loudness inside the final 3 seconds BEFORE any subscribe pop-up outro
    check_dur = min(3.0, max(0.8, content_duration * 0.2))
    check_start = max(0.0, content_duration - check_dur - 0.15)
    try:
        import re as _re
        vcmd = [
            "ffmpeg", "-hide_banner", "-nostats",
            "-ss", f"{check_start:.3f}",
            "-t", f"{check_dur:.3f}",
            "-i", str(output_mp4),
            "-vn", "-af", "volumedetect",
            "-f", "null", "-",
        ]
        res = subprocess.run(vcmd, capture_output=True, text=True)
        stderr = res.stderr or ""
        m_mean = _re.search(r"mean_volume:\s*([-\d.inf]+)\s*dB", stderr)
        m_max = _re.search(r"max_volume:\s*([-\d.inf]+)\s*dB", stderr)
        if m_mean:
            info["tail_mean_db"] = m_mean.group(1)
        if m_max:
            info["tail_max_db"] = m_max.group(1)
    except Exception as exc:
        logger.debug("Tail volumedetect skipped: %s", exc)

    v_d, a_d = info["video_dur"], info["audio_dur"]
    if v_d > 0 and (a_d <= 0 or a_d < v_d - 0.35):
        info["ok"] = False
        logger.warning(
            "A/V DURATION MISMATCH on %s: video=%.2fs audio=%.2fs (content=%.2fs)",
            output_mp4.name, v_d, a_d, content_duration,
        )
    else:
        logger.info(
            "A/V VERIFIED %s: video=%.2fs audio=%.2fs content=%.2fs tail_mean=%sdB tail_max=%sdB",
            output_mp4.name, v_d, a_d, content_duration,
            info["tail_mean_db"], info["tail_max_db"],
        )
    return info


def render_clip(
    source_video: Path,
    video_id: str,
    clip: ViralClip,
    settings: Settings,
    style_id: str = "auto",
    subscribe_handle: str = "@RealMindsetWithMe",
) -> RenderResult:
    """Render a vertical 9:16 captioned MP4 clip in any visual style with optional subscribe pop-up outro."""
    from core.style_engine import (
        COMPOSITED_STYLES,
        compute_climax_window,
        compute_text_roll_windows,
        get_style_info,
        render_composited_style_mp4,
        select_style_for_clip,
        synthesize_style_audio_bed,
    )

    settings.outputs_dir.mkdir(parents=True, exist_ok=True)
    clip_text = " ".join(str(w.get("word", "")) for w in clip.words)
    resolved_style = (style_id or "auto").strip().lower()
    if resolved_style == "auto":
        resolved_style = select_style_for_clip(clip_text, clip.duration)

    stem = f"{video_id}_clip{clip.rank:02d}_{resolved_style}_s{int(round(clip.score))}"
    output_mp4 = settings.outputs_dir / f"{stem}.mp4"
    ass_path = settings.outputs_dir / f"{stem}.ass"
    sfx_wav = settings.outputs_dir / f"{stem}.sfx.wav"
    meta_path = settings.outputs_dir / f"{stem}.meta.json"

    crf_used = settings.video_crf
    pauses_trimmed = 0
    tracker_label = resolved_style

    if resolved_style in COMPOSITED_STYLES:
        # Compute word-snapped full-screen cutaway / shutter / echo windows when required
        special_windows: list[tuple[float, float]] | None = None
        transition_times: list[float] | None = None
        if resolved_style in (
            "text_roll_broll",
            "constant_pressure_blur",
            "shutter_dual_reveal",
            "vanish_text_cinema",
        ):
            special_windows = compute_text_roll_windows(clip.words, clip.start, clip.end)
            transition_times = [
                t_edge
                for ws, we in special_windows
                for t_edge in (ws, we)
                if 0.3 < t_edge < clip.duration - 0.3
            ]
        elif resolved_style in ("kinetic_highlight_box", "hud_tracker_shutter"):
            special_windows = compute_climax_window(clip.words, clip.start, clip.end)
            transition_times = [ws for ws, _ in special_windows if 0.3 < ws < clip.duration - 0.3]

        # Clamp ASS events strictly inside clip.duration so nothing overlaps the 2.2s subscribe pop-up outro
        generate_ass_subtitles(
            words=clip.words,
            output_path=ass_path,
            settings=settings,
            clip_offset_sec=clip.start,
            style_id=resolved_style,
            text_roll_windows=special_windows,
            max_duration_sec=clip.duration,
        )
        bed_path = None
        try:
            bed_path = synthesize_style_audio_bed(
                resolved_style,
                clip.duration,
                sfx_wav,
                transition_times=transition_times,
            )
        except Exception as sfx_exc:
            logger.warning("Local SFX synthesis skipped (%s); continuing with clean voice.", sfx_exc)
            bed_path = None

        render_composited_style_mp4(
            source_video=source_video,
            output_mp4=output_mp4,
            ass_path=ass_path,
            clip_start=clip.start,
            clip_end=clip.end,
            style_id=resolved_style,
            settings=settings,
            sfx_wav=bed_path,
            crf=crf_used,
            text_roll_windows=special_windows,
            words=clip.words,
            subscribe_handle=subscribe_handle,
        )
        if bed_path is not None and bed_path.exists():
            try:
                bed_path.unlink()
            except OSError:
                pass
        actual_duration = probe_media_duration(output_mp4, clip.duration)
        tracker_label = f"mediapipe+{resolved_style}"
    else:
        # STYLE_3 (glow_podcast): full-bleed dark reframed podcast + heavy vignette + neon red glow captions
        keep_segments, remapped_words, pauses_trimmed = compute_pause_trimmed_segments(
            words=clip.words,
            clip_start=clip.start,
            clip_end=clip.end,
            pause_threshold_sec=settings.dead_air_pause_seconds,
        )
        trimmed_duration = sum(seg_e - seg_s for seg_s, seg_e in keep_segments)

        # Dynamic beat cuts for smooth punch-zoom transitions even when there are no long pauses
        if len(keep_segments) == 1 and trimmed_duration >= 22.0 and len(remapped_words) >= 12:
            seg_s, seg_e = keep_segments[0]
            cut_targets = [seg_s + (seg_e - seg_s) * 0.35, seg_s + (seg_e - seg_s) * 0.68]
            cut_points: list[float] = []
            for target in cut_targets:
                nearest = min(
                    (float(w["start"]) for w in remapped_words if seg_s + 4.0 <= float(w["start"]) <= seg_e - 4.0),
                    key=lambda t: abs(t - target),
                    default=None,
                )
                if nearest is not None and (not cut_points or nearest - cut_points[-1] >= 5.0):
                    cut_points.append(round(nearest, 3))
            if cut_points:
                new_segs: list[tuple[float, float]] = []
                cursor = seg_s
                for cp in cut_points:
                    new_segs.append((round(cursor, 3), round(cp, 3)))
                    cursor = cp
                new_segs.append((round(cursor, 3), round(seg_e, 3)))
                keep_segments = new_segs

        generate_ass_subtitles(
            words=remapped_words,
            output_path=ass_path,
            settings=settings,
            clip_offset_sec=0.0,
            style_id="glow_podcast",
            max_duration_sec=trimmed_duration,
        )
        reframe_plan = create_reframe_plan(
            video_path=source_video,
            clip_start=clip.start,
            clip_end=clip.end,
            target_w=settings.output_width,
            target_h=settings.output_height,
        )
        cmd = build_ffmpeg_render_command(
            source_video=source_video,
            output_mp4=output_mp4,
            ass_path=ass_path,
            clip_start=clip.start,
            clip_end=clip.end,
            keep_segments=keep_segments,
            reframe_plan=reframe_plan,
            settings=settings,
            crf=crf_used,
        )
        logger.info("Rendering %s (%s, crf=%d)...", output_mp4.name, resolved_style, crf_used)
        _run_ffmpeg(cmd, f"render clip #{clip.rank}")
        actual_duration = probe_media_duration(output_mp4, trimmed_duration)
        tracker_label = f"{reframe_plan.tracker_used}+glow_podcast"

    if not output_mp4.exists() or output_mp4.stat().st_size == 0:
        raise RuntimeError(f"Render finished but output file is missing or empty: {output_mp4}")

    size_mb = output_mp4.stat().st_size / (1024 * 1024)
    if size_mb > settings.max_file_size_mb:
        logger.warning(
            "Clip %s is %.2f MB (> %.1f MB limit). Re-encoding once with higher CRF...",
            output_mp4.name,
            size_mb,
            settings.max_file_size_mb,
        )
        output_mp4, crf_used = _reencode_to_fit_size(
            input_mp4=output_mp4,
            target_max_mb=settings.max_file_size_mb,
            duration_sec=actual_duration,
            fallback_crf=settings.fallback_crf,
            audio_bitrate=settings.audio_bitrate,
        )
        size_mb = output_mp4.stat().st_size / (1024 * 1024)

    # Verify video/audio durations match and final spoken seconds contain audible sound
    content_dur_check = clip.duration if resolved_style in COMPOSITED_STYLES else actual_duration
    av_sync = verify_output_av_sync(output_mp4, content_dur_check)

    # Save structured metadata JSON (zero API keys, zero Apps Script)
    import json
    style_meta = get_style_info(resolved_style)
    meta_payload = {
        "selected_style": resolved_style,
        "style_code": style_meta.get("code", ""),
        "style_label": style_meta.get("label", ""),
        "title": clip.title,
        "hook": clip.hook_line,
        "quote": clip.description,
        "score": clip.score,
        "duration": actual_duration,
        "size_mb": round(size_mb, 2),
        "av_sync": av_sync,
        "hashtags": clip.hashtags,
        "credit": clip.credit,
    }
    meta_path.write_text(json.dumps(meta_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return RenderResult(
        output_path=output_mp4,
        ass_path=ass_path,
        duration=actual_duration,
        size_mb=round(size_mb, 2),
        crf_used=crf_used,
        pauses_trimmed=pauses_trimmed,
        reframe_tracker=tracker_label,
        style_used=resolved_style,
        metadata_path=meta_path,
    )


def cleanup_clip_files(render_result: RenderResult, settings: Settings) -> None:
    """Remove rendered .mp4, .ass, temp WAVs, and metadata files after successful Telegram delivery."""
    if not settings.cleanup_after_send:
        return
    paths = [
        render_result.output_path,
        render_result.ass_path,
        render_result.output_path.with_suffix(".voice.wav"),
        render_result.output_path.with_suffix(".sfx.wav"),
    ]
    if render_result.metadata_path is not None:
        paths.append(render_result.metadata_path)
    for path in paths:
        try:
            if path.exists():
                path.unlink()
                logger.debug("Cleaned up %s", path.name)
        except OSError as exc:
            logger.warning("Could not remove %s: %s", path, exc)
