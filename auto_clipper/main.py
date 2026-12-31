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
    enqueue_channel: str = "",
    subscribe_handle: str = "@RealMindsetWithMe",
) -> dict[str, Any]:
    """Run download -> transcribe -> viral score -> multi-style render -> Telegram delivery -> optional queue.json."""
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

        # Step 3: Local word-level English transcript (English subtitles or Whisper translate fallback)
        try:
            words, transcript_meta = get_or_create_transcript(
                video_id=dl.video_id,
                subtitle_paths=dl.subtitle_paths,
                video_path=dl.video_path,
                video_duration=dl.duration,
                settings=settings,
                audio_path=wav_path,
                force_english=True,
            )
        except RuntimeError as exc:
            if dry_run:
                print(
                    f"\n[DRY-RUN] {dl.title} ({dl.channel_name})\n"
                    f"  Source: {dl.url}\n"
                    f"  Note  : No usable English subtitles found; full run will transcribe/translate with "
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

        # Step 4: Zero-API-key viral moment scoring (over-sample so we can keep talking-head clips!)
        candidate_pool_size = target_clips if dry_run else min(max(target_clips * 3, 6), 12)
        candidate_clips = find_viral_clips(
            words=words,
            video_title=dl.title,
            channel_name=dl.channel_name,
            source_url=dl.url,
            settings=settings,
            audio_wav_path=wav_path,
            clip_count=candidate_pool_size,
            min_seconds=min_seconds,
            max_seconds=max_seconds,
        )

        # Talking-head / visible speaker face-presence gate
        if not dry_run and dl.video_path is not None and len(candidate_clips) > 0:
            from core.reframe import measure_speaker_face_ratio
            scored_faces: list[tuple[float, ViralClip]] = []
            for cand in candidate_clips:
                face_ratio = measure_speaker_face_ratio(dl.video_path, cand.start, cand.end, samples=8)
                logger.info(
                    "Speaker face check [%.1f-%.1fs, score=%.1f]: face_visible=%.0f%%",
                    cand.start,
                    cand.end,
                    cand.score,
                    face_ratio * 100.0,
                )
                scored_faces.append((face_ratio, cand))
            # Prefer clips with a clear speaking person visible >= 50% of sampled frames
            talking_head = [c for fr, c in scored_faces if fr >= 0.50]
            if len(talking_head) >= target_clips:
                clips = talking_head[:target_clips]
            else:
                # Backfill with highest face-visibility candidates so speakers stay on screen
                ordered = sorted(scored_faces, key=lambda x: (x[0] >= 0.50, round(x[0], 1), x[1].score), reverse=True)
                clips = [c for _, c in ordered[:target_clips]]
            for new_rank, cl in enumerate(clips, start=1):
                cl.rank = new_rank
        else:
            clips = candidate_clips[:target_clips]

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

        from core.queue_bridge import compute_next_slot_ist, enqueue_clip_for_youtube, load_root_queue
        from core.viral_scorer import build_youtube_english_metadata

        # Step 5: Render each clip in its assigned style, deliver to Telegram, and enqueue into queue.json
        clips_sent = 0
        queued_jobs: list[dict[str, str]] = []
        for idx, clip in enumerate(clips):
            render_res = None
            assigned_style = style_queue[idx] if (style_queue and idx < len(style_queue)) else style_id
            try:
                yt_meta = build_youtube_english_metadata(
                    clip=clip,
                    video_title=dl.title,
                    channel_name=dl.channel_name,
                    source_url=dl.url,
                    subscribe_handle=subscribe_handle or "@RealMindsetWithMe",
                )
                preview_slot = ""
                if enqueue_channel:
                    preview_slot = compute_next_slot_ist(load_root_queue(), channel_id=enqueue_channel)

                notify(f"Rendering clip {clip.rank}/{len(clips)} [style={assigned_style}]: {yt_meta['title']} ({clip.score:.0f}/100)")
                render_res = render_clip(
                    source_video=dl.video_path,
                    video_id=dl.video_id,
                    clip=clip,
                    settings=settings,
                    style_id=assigned_style,
                    subscribe_handle=subscribe_handle,
                )
                caption = format_clip_caption(
                    clip,
                    dl.channel_name,
                    dl.url,
                    style_id=render_res.style_used,
                    title_override=yt_meta["title"],
                    description_override=yt_meta["description"],
                    hashtags_override=yt_meta["hashtags"],
                    channel_handle=subscribe_handle if enqueue_channel else None,
                    scheduled_at_hint=preview_slot or None,
                )
                tg_res = send_video_to_group(
                    video_path=render_res.output_path,
                    caption=caption,
                    duration=render_res.duration,
                    settings=settings,
                    chat_id=target_chat_id,
                )
                clips_sent += 1

                if enqueue_channel and isinstance(tg_res, dict) and tg_res.get("file_id"):
                    job_id, sched_at = enqueue_clip_for_youtube(
                        channel_id=enqueue_channel,
                        chat_id=tg_res.get("chat_id") or str(target_chat_id or settings.telegram_chat_id),
                        message_id=tg_res.get("message_id", ""),
                        file_id=tg_res["file_id"],
                        file_unique_id=tg_res.get("file_unique_id", ""),
                        file_name=render_res.output_path.name,
                        title=yt_meta["title"],
                        description=yt_meta["description"],
                        tags=yt_meta["tags"],
                        visibility=yt_meta.get("visibility", "public"),
                        source_video_id=dl.video_id,
                        source_url=dl.url,
                        style_used=render_res.style_used,
                        hook_score=clip.score,
                    )
                    queued_jobs.append({
                        "job_id": job_id,
                        "scheduled_at": sched_at,
                        "title": yt_meta["title"],
                        "style": render_res.style_used,
                    })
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
            "queued_jobs": queued_jobs,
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
            "queued_jobs": [],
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
    enqueue_channel: str = "",
    buffer_target: int = 0,
    daily_clips: int = 0,
    mix_regions: bool = False,
    subscribe_handle: str = "@RealMindsetWithMe",
) -> list[dict[str, Any]]:
    """Discover trending motivational podcasts and build/schedule clips into queue.json."""
    from core.discover import discover_mixed_motivation_videos
    from core.queue_bridge import (
        count_created_today_for_channel,
        count_ready_for_channel,
        get_channel_schedule_stats,
    )
    from core.style_engine import (
        CHANNEL4_ROTATION_STYLES,
        NEW_DUO_STYLES,
        SHOWCASE4_STYLES,
        SHOWCASE5_STYLES,
        STYLE_ORDER,
    )

    # Daily quota + rolling schedule buffer mode (e.g. 10 new clips/day up to 90+ days runway)
    if enqueue_channel and (daily_clips > 0 or buffer_target > 0):
        stats_before = get_channel_schedule_stats(enqueue_channel)
        existing_ready = stats_before["ready_count"]
        created_today = stats_before["created_today"]

        needed_for_daily = max(0, int(daily_clips) - created_today) if daily_clips > 0 else None
        needed_for_buffer = max(0, int(buffer_target) - existing_ready) if buffer_target > 0 else None

        if needed_for_daily is not None and needed_for_buffer is not None:
            needed = min(needed_for_daily, needed_for_buffer)
        elif needed_for_daily is not None:
            needed = needed_for_daily
        else:
            needed = int(needed_for_buffer or 0)

        logger.info(
            "Schedule quota check for %s: ready=%d (buffer=%d, runway=%.1fd), created_today=%d (daily_quota=%d) -> needed=%d",
            enqueue_channel,
            existing_ready,
            buffer_target,
            stats_before["runway_days"],
            created_today,
            daily_clips,
            needed,
        )
        if needed == 0:
            last_slot = stats_before["last_scheduled_at"][:16] or "N/A"
            msg = (
                f"<b>{subscribe_handle} Schedule Up-To-Date</b>\n"
                f"Channel: <b>{enqueue_channel}</b>\n"
                f"Created Today: <b>{created_today}/{daily_clips or created_today}</b>\n"
                f"Total Scheduled (Ready): <b>{existing_ready}</b> videos (~{stats_before['runway_days']} days)\n"
                f"Booked Through: <b>{last_slot} IST</b>\n"
                f"Upload Slots: {stats_before['slots_display']} IST\n\n"
                f"No extra clips needed in this run!"
            )
            logger.info("Quota/buffer already satisfied for %s; skipping run.", enqueue_channel)
            if not dry_run and notify_telegram:
                send_message(msg, settings=settings, chat_id=target_chat_id)
            return []

        max_total_clips = min(max_total_clips, needed) if max_total_clips is not None else needed
        if clip_count is None:
            # Default: 2 clips per podcast video (keeps variety high while meeting 10/day cleanly)
            clip_count = 2
        if mix_regions and video_count is None:
            # Discover enough unique podcasts for 2-3 clips each (plus 1 spare candidate)
            video_count = max(1, (max_total_clips + clip_count - 1) // clip_count)

    target_videos = video_count if video_count is not None else settings.daily_video_count
    if mix_regions:
        discovered = discover_mixed_motivation_videos(settings, count=target_videos)
    else:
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

    # Batch style queues: 'all_styles', 'showcase4', 'showcase5', or 'channel4_auto'
    global_style_queue: list[str] | None = None
    style_norm = (style or "auto").strip().lower()
    if style_norm == "all_styles":
        per_style = max(1, int(clips_per_style))
        global_style_queue = [st for _ in range(per_style) for st in STYLE_ORDER]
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
    elif style_norm == "new_duo":
        global_style_queue = list(NEW_DUO_STYLES)
        max_total_clips = len(global_style_queue)
        logger.info("New-Duo flagship sample mode enabled: %d total clips -> %s", len(global_style_queue), global_style_queue)
    elif style_norm == "channel4_auto":
        total_plan = max_total_clips or max(1, target_videos * (clip_count or settings.clips_per_video))
        offset = count_ready_for_channel(enqueue_channel) if enqueue_channel else 0
        global_style_queue = [
            CHANNEL4_ROTATION_STYLES[(offset + i) % len(CHANNEL4_ROTATION_STYLES)]
            for i in range(total_plan)
        ]
        logger.info("Channel4 pro rotation enabled (%d styles): %d clips -> %s", len(CHANNEL4_ROTATION_STYLES), len(global_style_queue), global_style_queue)

    results: list[dict[str, Any]] = []
    all_queued_jobs: list[dict[str, str]] = []
    sent_so_far = 0
    for idx, video in enumerate(discovered, start=1):
        per_video_limit = clip_count if clip_count is not None else settings.clips_per_video
        video_style_queue: list[str] | None = None

        if max_total_clips is not None and sent_so_far >= max_total_clips:
            break

        if global_style_queue is not None:
            remaining_styles = global_style_queue[sent_so_far:]
            if not remaining_styles:
                break
            remaining_videos = max(1, len(discovered) - idx + 1)
            take = max(1, (len(remaining_styles) + remaining_videos - 1) // remaining_videos)
            if clip_count is not None:
                take = min(clip_count, len(remaining_styles))
            # Respect hard max 3 clips per source podcast for freshness & variety
            take = min(take, 3)
            video_style_queue = remaining_styles[:take]
            per_video_limit = len(video_style_queue)
        elif max_total_clips is not None:
            remaining = max_total_clips - sent_so_far
            if remaining <= 0:
                break
            per_video_limit = min(per_video_limit, remaining, 3)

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
            enqueue_channel=enqueue_channel,
            subscribe_handle=subscribe_handle,
        )
        results.append(res)
        sent_so_far += int(res.get("clips_sent", 0))
        all_queued_jobs.extend(res.get("queued_jobs") or [])

    if enqueue_channel and all_queued_jobs and not dry_run and notify_telegram:
        stats_after = get_channel_schedule_stats(enqueue_channel)
        quota_str = f"{stats_after['created_today']}/{daily_clips}" if daily_clips > 0 else str(stats_after["created_today"])
        last_slot = stats_after["last_scheduled_at"][:16] or "N/A"
        lines = [
            f"<b>{subscribe_handle} Schedule Dashboard ({enqueue_channel})</b>",
            f"Added This Run: <b>{len(all_queued_jobs)}</b> | Today's Quota: <b>{quota_str}</b>",
            f"Source Podcasts Used: <b>{len(results)}</b> (max 2-3 clips/video)",
            f"Total Scheduled (Ready): <b>{stats_after['ready_count']}</b> videos (~<b>{stats_after['runway_days']} days</b> runway)",
            f"Booked Through: <b>{last_slot} IST</b>",
            f"Upload Slots: {stats_after['slots_display']} IST | Uploaded: {stats_after['uploaded_count']}",
            "",
        ]
        if stats_after["ready_count"] < 6:
            lines.append("⚠️ <b>Low Buffer Warning:</b> Schedule has fewer than 6 ready videos!\n")
        for qj in all_queued_jobs:
            lines.append(f"• <code>{qj['job_id']}</code> | {qj['scheduled_at'][:16]} IST | <i>{qj['style']}</i>")
        lines.append("\nCheck full queue anytime with <b>/schedule</b> or <b>/status</b>.")
        send_message("\n".join(lines), settings=settings, chat_id=target_chat_id)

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
            "editorial_depth_hud",
            "focus_box_dark_glow",
            "showcase4",
            "showcase5",
            "new_duo",
            "channel4_auto",
            "all_styles",
        ],
        help="Visual style preset ('channel4_auto' rotates all top styles for @RealMindsetWithMe).",
    )
    parser.add_argument(
        "--clips-per-style",
        type=int,
        default=2,
        help="Number of clips to render for each of the 4 styles when --style all_styles is used.",
    )
    parser.add_argument(
        "--enqueue-channel",
        type=str,
        default="",
        help="Enqueue delivered Telegram clips straight into root queue.json for this channel (e.g. channel4).",
    )
    parser.add_argument(
        "--buffer-target",
        type=int,
        default=0,
        help="Keep this many 'ready' videos stocked in queue.json (e.g. 90 = 30 days at 3/day; 0 disables cap).",
    )
    parser.add_argument(
        "--daily-clips",
        type=int,
        default=0,
        help="Build up to this many new clips per day (IST) for enqueue-channel (e.g. 10).",
    )
    parser.add_argument(
        "--mix-regions",
        action="store_true",
        help="Discover latest motivational podcasts using an English-first global (~70%) + Indian/diverse (~30%) mix.",
    )
    parser.add_argument(
        "--subscribe-handle",
        type=str,
        default="@RealMindsetWithMe",
        help="Handle displayed in the animated end-screen SUBSCRIBE pop-up card.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    settings = load_settings()
    setup_logging(settings.log_file)

    logger.info(
        "Auto Clipper started (dry_run=%s, style=%s, enqueue=%s, daily=%d, buffer=%d, mix=%s)",
        args.dry_run,
        args.style,
        args.enqueue_channel or "none",
        args.daily_clips,
        args.buffer_target,
        args.mix_regions,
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
        elif args.style == "new_duo":
            from core.style_engine import NEW_DUO_STYLES
            style_queue = list(NEW_DUO_STYLES)
            clip_count = len(style_queue)
        elif args.style == "channel4_auto":
            from core.style_engine import CHANNEL4_ROTATION_STYLES
            c_n = clip_count or settings.clips_per_video
            style_queue = [CHANNEL4_ROTATION_STYLES[i % len(CHANNEL4_ROTATION_STYLES)] for i in range(c_n)]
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
            style_id=args.style if args.style not in ("all_styles", "showcase4", "showcase5", "new_duo", "channel4_auto") else "auto",
            style_queue=style_queue,
            enqueue_channel=args.enqueue_channel.strip(),
            subscribe_handle=args.subscribe_handle.strip(),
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
        enqueue_channel=args.enqueue_channel.strip(),
        buffer_target=max(0, int(args.buffer_target or 0)),
        daily_clips=max(0, int(args.daily_clips or 0)),
        mix_regions=bool(args.mix_regions),
        subscribe_handle=args.subscribe_handle.strip(),
    )
    total_sent = sum(int(r.get("clips_sent", 0)) for r in results)
    total_queued = sum(len(r.get("queued_jobs") or []) for r in results)
    logger.info(
        "Pipeline run finished: %d videos handled, %d clips sent to Telegram, %d queued in queue.json.",
        len(results),
        total_sent,
        total_queued,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
