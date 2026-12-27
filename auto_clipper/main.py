"""Full automated CLI runner for the Zero-API-Key Auto Clipper.

Examples:
    python main.py --dry-run
    python main.py
    python main.py --url "https://www.youtube.com/watch?v=VIDEO_ID" --clips 3 --seconds 45
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any, Callable

# Ensure project root is importable when invoked from any working directory
ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import Settings, load_settings, mark_video_processed, setup_logging
from core.discover import DiscoveredVideo, discover_videos
from core.download import cleanup_download_dir, download_video, extract_wav_audio
from core.render import cleanup_clip_files, render_clip
from core.telegram_bot import (
    format_clip_caption,
    send_completion_summary,
    send_error_alert,
    send_message,
    send_video_to_group,
)
from core.transcribe import get_or_create_transcript
from core.viral_scorer import ViralClip, find_viral_clips

logger = logging.getLogger("auto_clipper.main")


def _format_mmss(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    return f"{total // 60:02d}:{total % 60:02d}"


def _print_dry_run_plan(video_title: str, channel_name: str, url: str, clips: list[ViralClip], transcript_meta: dict[str, Any]) -> None:
    print("\n" + "=" * 78)
    print(f"DRY-RUN PLAN | {video_title}")
    print(f"Channel: {channel_name}")
    print(f"Source : {url}")
    print(f"Transcript: {transcript_meta.get('source', 'unknown')} ({transcript_meta.get('word_count', 0)} words)")
    print("-" * 78)
    if not clips:
        print("  (No clips met scoring criteria.)")
    for clip in clips:
        print(
            f"  #{clip.rank} [{_format_mmss(clip.start)} - {_format_mmss(clip.end)}] "
            f"({clip.duration:.1f}s) | Score: {clip.score:.1f}/100 "
            f"(Hook={clip.hook_score:.1f}, Energy={clip.energy_score:.1f}, "
            f"Pace={clip.pacing_score:.1f}, End={clip.ending_score:.1f}) [{clip.scorer_source}]"
        )
        print(f"     Title   : {clip.title}")
        print(f"     Hook    : {clip.hook_line}")
        print(f"     Tags    : {' '.join(clip.hashtags)}")
    print("=" * 78 + "\n")


def process_single_video(
    video_url: str,
    settings: Settings,
    dry_run: bool = False,
    clip_count: int | None = None,
    min_seconds: int | None = None,
    max_seconds: int | None = None,
    progress_callback: Callable[[str], None] | None = None,
    notify_telegram: bool = True,
    target_chat_id: str | None = None,
    video_meta: DiscoveredVideo | None = None,
    record_state: bool = True,
    style_id: str = "auto",
    style_queue: list[str] | None = None,
) -> dict[str, Any]:
    """Run download -> transcribe -> viral score -> multi-style render -> Telegram delivery."""
    def notify(msg: str) -> None:
        logger.info(msg)
        if progress_callback is not None:
            try:
                progress_callback(msg)
            except Exception:
                pass

    target_clips = clip_count if clip_count is not None else settings.clips_per_video
    vid_hint = video_meta.video_id if video_meta else None

    try:
        # Step 1: Download (subtitles-only during --dry-run to keep previews fast)
        dl = download_video(
            url=video_url,
            settings=settings,
            video_id_hint=vid_hint,
            subtitles_only=dry_run,
        )
        if video_meta is not None:
            if not dl.title or dl.title.startswith("Video ") or dl.title.endswith(".mp4"):
                dl.title = video_meta.title
            if not dl.channel_name or dl.channel_name == "Unknown Creator":
                dl.channel_name = video_meta.channel_name
            if not dl.duration:
                dl.duration = video_meta.duration

        # Step 2: Audio WAV (for energy scoring & Whisper fallback when full video exists)
        wav_path: Path | None = None
        if dl.video_path is not None and dl.video_path.exists():
            wav_path = settings.downloads_dir / dl.video_id / f"{dl.video_id}.16k.wav"
            try:
                wav_path = extract_wav_audio(dl.video_path, wav_path)
            except Exception as exc:
                logger.warning("WAV extraction failed (%s); continuing without RMS energy curve.", exc)
                wav_path = None

        # Step 3: Local word-level transcript (cached subtitle parser or faster-whisper)
        try:
            words, transcript_meta = get_or_create_transcript(
                video_id=dl.video_id,
                subtitle_paths=dl.subtitle_paths,
                video_path=dl.video_path,
                video_duration=dl.duration,
                settings=settings,
                audio_path=wav_path,
            )
        except RuntimeError as exc:
            if dry_run:
                print(
                    f"\n[DRY-RUN] {dl.title} ({dl.channel_name})\n"
                    f"  Source: {dl.url}\n"
                    f"  Note  : No usable YouTube subtitles found; full run will transcribe locally with "
                    f"faster-whisper ({settings.whisper_model}).\n"
                )
                return {
                    "video_id": dl.video_id,
                    "title": dl.title,
                    "channel_name": dl.channel_name,
                    "url": dl.url,
                    "clips_found": 0,
                    "clips_sent": 0,
                    "dry_run": True,
                    "note": str(exc),
                }
            raise

        # Step 4: Zero-API-key viral moment scoring (+ optional local Ollama)
        clips = find_viral_clips(
            words=words,
            video_title=dl.title,
            channel_name=dl.channel_name,
            source_url=dl.url,
            settings=settings,
            audio_wav_path=wav_path,
            clip_count=target_clips,
            min_seconds=min_seconds,
            max_seconds=max_seconds,
        )

        if dry_run:
            _print_dry_run_plan(dl.title, dl.channel_name, dl.url, clips, transcript_meta)
            return {
                "video_id": dl.video_id,
                "title": dl.title,
                "channel_name": dl.channel_name,
                "url": dl.url,
                "clips_found": len(clips),
                "clips_sent": 0,
                "dry_run": True,
            }

        if not clips:
            raise RuntimeError("Viral scorer returned zero clip candidates.")

        if dl.video_path is None:
            raise RuntimeError("Source video file is missing for rendering.")

        notify(f"Found {len(clips)} viral clips for '{dl.title}'. Rendering & delivering to Telegram...")

        # Step 5: Render each clip in its assigned style & deliver to Telegram
        clips_sent = 0
        for idx, clip in enumerate(clips):
            render_res = None
            assigned_style = style_queue[idx] if (style_queue and idx < len(style_queue)) else style_id
            try:
                notify(f"Rendering clip {clip.rank}/{len(clips)} [style={assigned_style}]: {clip.title} ({clip.score:.0f}/100)")
                render_res = render_clip(
                    source_video=dl.video_path,
                    video_id=dl.video_id,
                    clip=clip,
                    settings=settings,
                    style_id=assigned_style,
                )
                caption = format_clip_caption(
                    clip,
                    dl.channel_name,
                    dl.url,
                    style_id=render_res.style_used,
                )
                send_video_to_group(
                    video_path=render_res.output_path,
                    caption=caption,
                    duration=render_res.duration,
                    settings=settings,
                    chat_id=target_chat_id,
                )
                clips_sent += 1
            except Exception as clip_exc:
                logger.error("Failed clip #%d for %s: %s", clip.rank, dl.video_id, clip_exc, exc_info=True)
                if notify_telegram:
                    send_error_alert(
                        context=f"{dl.title} — Clip #{clip.rank} ({assigned_style})",
                        error_message=str(clip_exc),
                        settings=settings,
                        chat_id=target_chat_id,
                    )
            finally:
                if render_res is not None:
                    cleanup_clip_files(render_res, settings)

        if notify_telegram:
            send_completion_summary(
                video_title=dl.title,
                channel_name=dl.channel_name,
                source_url=dl.url,
                clips_sent=clips_sent,
                total_requested=len(clips),
                settings=settings,
                chat_id=target_chat_id,
            )

        if record_state:
            mark_video_processed(
                video_id=dl.video_id,
                title=dl.title,
                channel_name=dl.channel_name,
                url=dl.url,
                clips_sent=clips_sent,
                state_file=settings.processed_state_file,
                status="completed" if clips_sent > 0 else "failed",
            )

        cleanup_download_dir(dl.video_id, settings)

        return {
            "video_id": dl.video_id,
            "title": dl.title,
            "channel_name": dl.channel_name,
            "url": dl.url,
            "clips_found": len(clips),
            "clips_sent": clips_sent,
            "dry_run": False,
        }

    except Exception as exc:
        logger.error("Video pipeline failed for %s: %s", video_url, exc, exc_info=True)
        if not dry_run and notify_telegram:
            send_error_alert(
                context=video_meta.title if video_meta else video_url,
                error_message=str(exc),
                settings=settings,
                chat_id=target_chat_id,
            )
        return {
            "video_id": vid_hint or "",
            "title": video_meta.title if video_meta else video_url,
            "url": video_url,
            "clips_found": 0,
            "clips_sent": 0,
            "error": str(exc),
        }


def run_discovery_pipeline(
    settings: Settings,
    dry_run: bool = False,
    video_count: int | None = None,
    clip_count: int | None = None,
    progress_callback: Callable[[str], None] | None = None,
    notify_telegram: bool = True,
    target_chat_id: str | None = None,
    max_total_clips: int | None = None,
    style: str = "auto",
    clips_per_style: int = 2,
    min_seconds: int | None = None,
    max_seconds: int | None = None,
) -> list[dict[str, Any]]:
    """Discover trending niche videos via yt-dlp and process each end-to-end."""
    from core.style_engine import SHOWCASE4_STYLES, SHOWCASE5_STYLES, STYLE_ORDER

    target_videos = video_count if video_count is not None else settings.daily_video_count
    discovered = discover_videos(settings, count=target_videos)

    if not discovered:
        msg = "No new long-form videos found matching niche queries and duration filters."
        logger.warning(msg)
        if not dry_run and notify_telegram:
            send_message(f"<b>Auto Clipper</b>\n{msg}", settings=settings, chat_id=target_chat_id)
        return []

    if dry_run:
        print(f"\nDiscovered {len(discovered)} candidate video(s) (no API keys used):")
        for idx, v in enumerate(discovered, start=1):
            print(
                f"  {idx}. [{v.video_id}] {v.title} — {v.channel_name} "
                f"({v.duration // 60}m{v.duration % 60:02d}s | {v.view_count:,} views | rank={v.rank_score})"
            )

    # Batch style queues: 'all_styles', 'showcase4', or 'showcase5'
    global_style_queue: list[str] | None = None
    style_norm = (style or "auto").strip().lower()
    if style_norm == "all_styles":
        per_style = max(1, int(clips_per_style))
        global_style_queue = []
        for _ in range(per_style):
            for st in STYLE_ORDER:
                global_style_queue.append(st)
        max_total_clips = len(global_style_queue)
        logger.info("Multi-style batch mode enabled: %d total clips across 4 styles -> %s", len(global_style_queue), global_style_queue)
    elif style_norm == "showcase4":
        global_style_queue = list(SHOWCASE4_STYLES)
        max_total_clips = len(global_style_queue)
        logger.info("Showcase4 batch mode enabled: %d total clips -> %s", len(global_style_queue), global_style_queue)
    elif style_norm == "showcase5":
        global_style_queue = list(SHOWCASE5_STYLES)
        max_total_clips = len(global_style_queue)
        logger.info("Showcase5 batch mode enabled: %d total clips -> %s", len(global_style_queue), global_style_queue)

    results: list[dict[str, Any]] = []
    sent_so_far = 0
    for idx, video in enumerate(discovered, start=1):
        per_video_limit = clip_count if clip_count is not None else settings.clips_per_video
        video_style_queue: list[str] | None = None

        if global_style_queue is not None:
            remaining_styles = global_style_queue[sent_so_far:]
            if not remaining_styles:
                break
            # Distribute styles evenly across remaining videos
            remaining_videos = max(1, len(discovered) - idx + 1)
            take = max(1, (len(remaining_styles) + remaining_videos - 1) // remaining_videos)
            if clip_count is not None and clip_count > take:
                take = min(clip_count, len(remaining_styles))
            video_style_queue = remaining_styles[:take]
            per_video_limit = len(video_style_queue)
        elif max_total_clips is not None:
            remaining = max_total_clips - sent_so_far
            if remaining <= 0:
                break
            per_video_limit = min(per_video_limit, remaining)

        logger.info(
            "Processing discovered video %d/%d: %s (target clips=%d, styles=%s)",
            idx,
            len(discovered),
            video.title,
            per_video_limit,
            video_style_queue or style,
        )
        if progress_callback is not None:
            progress_callback(f"Processing video {idx}/{len(discovered)}: {video.title}")
        res = process_single_video(
            video_url=video.url,
            settings=settings,
            dry_run=dry_run,
            clip_count=per_video_limit,
            min_seconds=min_seconds,
            max_seconds=max_seconds,
            progress_callback=progress_callback,
            notify_telegram=notify_telegram,
            target_chat_id=target_chat_id,
            video_meta=video,
            record_state=not dry_run,
            style_id=style if global_style_queue is None else "auto",
            style_queue=video_style_queue,
        )
        results.append(res)
        sent_so_far += int(res.get("clips_sent", 0))

    return results


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Zero-API-Key Autonomous Multi-Style Video Clipping Pipeline (Telegram Delivery Only)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run discovery, transcript parsing, and viral scoring plan without rendering or sending to Telegram.",
    )
    parser.add_argument(
        "--url",
        type=str,
        default=None,
        help="Process a single video URL instead of auto-discovery.",
    )
    parser.add_argument(
        "--videos",
        type=int,
        default=None,
        help="Override DAILY_VIDEO_COUNT for this run.",
    )
    parser.add_argument(
        "--clips",
        type=int,
        default=None,
        help="Override CLIPS_PER_VIDEO for this run.",
    )
    parser.add_argument(
        "--seconds",
        type=int,
        default=None,
        help="Override max clip duration in seconds (min duration adjusts automatically if needed).",
    )
    parser.add_argument(
        "--max-total-clips",
        type=int,
        default=None,
        help="Stop after delivering this many total clips across all videos in the run.",
    )
    parser.add_argument(
        "--style",
        type=str,
        default="auto",
        choices=[
            "auto",
            "hud_tracker",
            "stage_cutout_rgb",
            "glow_podcast",
            "editorial_broll",
            "text_roll_broll",
            "cinematic_split_cut",
            "kinetic_highlight_box",
            "constant_pressure_blur",
            "shutter_dual_reveal",
            "sandwich_top_bottom",
            "vanish_text_cinema",
            "hud_tracker_shutter",
            "showcase4",
            "showcase5",
            "all_styles",
        ],
        help="Visual style preset ('showcase5' = Halation Blur + Shutter + Sandwich + Vanish + HUD; 'showcase4'; 'all_styles').",
    )
    parser.add_argument(
        "--clips-per-style",
        type=int,
        default=2,
        help="Number of clips to render for each of the 4 styles when --style all_styles is used.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    settings = load_settings()
    setup_logging(settings.log_file)

    logger.info(
        "Auto Clipper started (dry_run=%s, style=%s, use_ollama=%s, whisper_model=%s)",
        args.dry_run,
        args.style,
        settings.use_ollama,
        settings.whisper_model,
    )
    logger.info(
        "Reminder: Only repurpose videos you own or have permission to clip, and keep creator credit intact."
    )

    if not args.dry_run:
        try:
            settings.validate_telegram()
        except ValueError as exc:
            logger.error("Configuration error: %s", exc)
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2

    max_sec = args.seconds
    min_sec = None
    if max_sec is not None:
        max_sec = max(15, min(180, max_sec))
        min_sec = max(12, min(settings.clip_min_seconds, max_sec - 10))

    if args.url:
        style_queue = None
        clip_count = args.clips
        if args.style == "all_styles":
            from core.style_engine import STYLE_ORDER
            style_queue = [st for _ in range(max(1, args.clips_per_style)) for st in STYLE_ORDER]
            clip_count = len(style_queue)
        elif args.style == "showcase4":
            from core.style_engine import SHOWCASE4_STYLES
            style_queue = list(SHOWCASE4_STYLES)
            clip_count = len(style_queue)
        elif args.style == "showcase5":
            from core.style_engine import SHOWCASE5_STYLES
            style_queue = list(SHOWCASE5_STYLES)
            clip_count = len(style_queue)
        res = process_single_video(
            video_url=args.url.strip(),
            settings=settings,
            dry_run=args.dry_run,
            clip_count=clip_count,
            min_seconds=min_sec,
            max_seconds=max_sec,
            notify_telegram=not args.dry_run,
            record_state=not args.dry_run,
            style_id=args.style if args.style not in ("all_styles", "showcase4", "showcase5") else "auto",
            style_queue=style_queue,
        )
        return 0 if not res.get("error") else 1

    results = run_discovery_pipeline(
        settings=settings,
        dry_run=args.dry_run,
        video_count=args.videos,
        clip_count=args.clips,
        notify_telegram=not args.dry_run,
        max_total_clips=args.max_total_clips,
        style=args.style,
        clips_per_style=args.clips_per_style,
        min_seconds=min_sec,
        max_seconds=max_sec,
    )
    total_sent = sum(int(r.get("clips_sent", 0)) for r in results)
    logger.info("Pipeline run finished: %d videos handled, %d clips sent to Telegram.", len(results), total_sent)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
