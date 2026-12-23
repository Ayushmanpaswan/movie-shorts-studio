from __future__ import annotations

import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from app.config import JOBS_DIR
from app.models import (
    ApplyEditAllRequest,
    CreateJobRequest,
    EditClipRequest,
    SplitClipRequest,
    TextOverlayInput,
)
from app.video_engine import (
    ClipSegment,
    TranscriptCue,
    build_custom_segments,
    build_fixed_segments,
    detect_scene_segments,
    format_timestamp,
    package_clips_zip,
    probe_video,
    render_clip,
    transcribe_movie_audio,
)
from app.viral_finder import scan_viral_segments, viral_candidates_to_segments


def _slugify(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", text.strip().lower()).strip("_")
    return clean[:40] or "clip"


def _clip_workers(count: int) -> int:
    """Use multi-core parallel FFmpeg workers for fast batch short generation."""
    cores = os.cpu_count() or 4
    return max(1, min(count, min(4, max(2, cores // 2))))


@dataclass
class ClipResult:
    index: int
    filename: str
    title: str
    start: float
    end: float
    orig_start: float
    orig_end: float
    duration: float
    start_formatted: str
    end_formatted: str
    size_bytes: int
    url: str
    edited: bool = False
    edit_params: Optional[dict] = None


@dataclass
class JobState:
    job_id: str
    status: str = "queued"
    progress: float = 0.0
    message: str = "Queued..."
    error: Optional[str] = None
    source_filename: str = ""
    total_clips: int = 0
    completed_clips: int = 0
    clips: List[ClipResult] = field(default_factory=list)
    zip_ready: bool = False
    zip_filename: Optional[str] = None
    zip_size_bytes: int = 0
    output_dir: str = ""
    created_at: float = field(default_factory=time.time)
    cancel_requested: bool = False


class JobManager:
    def __init__(self) -> None:
        self._jobs: Dict[str, JobState] = {}
        self._contexts: Dict[str, dict] = {}
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1)

    def create_job(self, req: CreateJobRequest) -> JobState:
        job_id = uuid.uuid4().hex[:10]
        job_dir = JOBS_DIR / job_id
        clips_dir = job_dir / "clips"
        temp_dir = job_dir / "temp"
        clips_dir.mkdir(parents=True, exist_ok=True)
        temp_dir.mkdir(parents=True, exist_ok=True)

        state = JobState(
            job_id=job_id,
            status="queued",
            progress=1.0,
            message="Job queued, starting...",
            source_filename=Path(req.source_path).name,
            output_dir=str(clips_dir),
        )
        with self._lock:
            self._jobs[job_id] = state

        self._executor.submit(self._run_job, job_id, req, job_dir, clips_dir, temp_dir)
        return state

    def get_job(self, job_id: str) -> Optional[JobState]:
        with self._lock:
            return self._jobs.get(job_id)

    def cancel_job(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return False
            job.cancel_requested = True
            if job.status not in ("completed", "failed", "cancelled"):
                job.message = "Cancelling after current step..."
            return True

    def _update(self, job_id: str, **kwargs) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            for key, value in kwargs.items():
                setattr(job, key, value)

    def _is_cancelled(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            return bool(job and job.cancel_requested)

    def _run_job(
        self,
        job_id: str,
        req: CreateJobRequest,
        job_dir: Path,
        clips_dir: Path,
        temp_dir: Path,
    ) -> None:
        try:
            self._update(job_id, status="probing", progress=3.0, message="Inspecting movie file...")
            info = probe_video(req.source_path)

            if self._is_cancelled(job_id):
                self._update(job_id, status="cancelled", message="Cancelled by user.")
                return

            # 1. Plan segments
            segments: List[ClipSegment] = []
            if req.cutting_mode == "fixed":
                self._update(job_id, status="planning", progress=10.0, message="Calculating fixed-duration clips...")
                segments = build_fixed_segments(
                    duration=info.duration,
                    clip_duration=req.clip_duration,
                    overlap_seconds=req.overlap_seconds,
                    start_at=req.start_at,
                    end_at=req.end_at,
                    max_clips=req.max_clips,
                    exclude_ranges=req.exclude_ranges,
                    keep_intervals=req.keep_intervals,
                )
            elif req.cutting_mode == "custom":
                self._update(job_id, status="planning", progress=10.0, message="Validating custom timestamps...")
                segments = build_custom_segments(info.duration, req.custom_segments)
            elif req.cutting_mode == "scene":
                self._update(
                    job_id,
                    status="analyzing_scenes",
                    progress=8.0,
                    message="Detecting natural scene cuts across kept movie parts...",
                )
                segments = detect_scene_segments(
                    video_path=info.path,
                    duration=info.duration,
                    threshold=req.scene_threshold,
                    min_scene_seconds=req.min_scene_seconds,
                    max_scene_seconds=req.max_scene_seconds,
                    max_clips=req.max_clips,
                    cancel_check=lambda: self._is_cancelled(job_id),
                    start_at=req.start_at,
                    end_at=req.end_at,
                    exclude_ranges=req.exclude_ranges,
                    keep_intervals=req.keep_intervals,
                )
            elif req.cutting_mode == "viral":
                if req.custom_segments:
                    self._update(job_id, status="planning", progress=12.0, message="Preparing selected viral clips...")
                    segments = build_custom_segments(info.duration, req.custom_segments)
                else:
                    self._update(
                        job_id,
                        status="analyzing_scenes",
                        progress=8.0,
                        message="Scanning long video with free Python AI for top viral moments...",
                    )
                    cands = scan_viral_segments(
                        video_path=info.path,
                        target_duration=req.viral_clip_duration,
                        max_clips=req.max_clips if req.max_clips > 0 else 6,
                        keep_intervals=req.keep_intervals,
                        start_at=req.start_at,
                        end_at=req.end_at,
                        exclude_ranges=req.exclude_ranges,
                        analyze_speech=req.viral_analyze_speech,
                        ai_provider=req.viral_ai_provider,
                        api_key=req.viral_api_key,
                        cancel_check=lambda: self._is_cancelled(job_id),
                        status_cb=lambda msg: self._update(job_id, message=msg),
                        temp_dir=temp_dir,
                    )
                    segments = viral_candidates_to_segments(cands)

            if not segments:
                raise ValueError("No clip segments were generated for the given settings.")

            self._update(
                job_id,
                total_clips=len(segments),
                progress=20.0,
                message=f"Prepared {len(segments)} short clips.",
            )

            if self._is_cancelled(job_id):
                self._update(job_id, status="cancelled", message="Cancelled by user.")
                return

            # 2. Optional AI transcription
            cues: List[TranscriptCue] = []
            if req.enable_subtitles:
                if not info.has_audio:
                    self._update(job_id, progress=35.0, message="Movie has no audio track; skipping AI subtitles.")
                else:
                    self._update(
                        job_id,
                        status="transcribing",
                        progress=22.0,
                        message=f"Running local Whisper ({req.whisper_model}) for AI subtitles...",
                    )
                    cues = transcribe_movie_audio(
                        video_path=info.path,
                        temp_dir=temp_dir,
                        model_size=req.whisper_model,
                        language=req.subtitle_language,
                        status_cb=lambda msg: self._update(job_id, message=msg),
                    )
                    self._update(
                        job_id,
                        progress=38.0,
                        message=f"Transcribed {len(cues)} subtitle phrases.",
                    )

            if self._is_cancelled(job_id):
                self._update(job_id, status="cancelled", message="Cancelled by user.")
                return

            # Save context for per-clip timeline re-rendering
            with self._lock:
                self._contexts[job_id] = {
                    "req": req,
                    "info": info,
                    "cues": cues,
                    "job_dir": job_dir,
                    "clips_dir": clips_dir,
                    "temp_dir": temp_dir,
                }

            # 3. Cut & render clips in parallel FFmpeg workers for max speed
            total = len(segments)
            workers = _clip_workers(total)
            self._update(
                job_id,
                status="cutting",
                progress=40.0,
                message=f"Cutting {total} shorts with {workers} parallel workers...",
            )

            global_text_cfg = None
            base_overlays = []
            if (req.global_text or "").strip():
                global_text_cfg = {
                    "text": req.global_text.strip(),
                    "position": req.global_text_position,
                    "color": req.global_text_color,
                    "style": req.global_text_style,
                    "size": req.global_text_size,
                    "font_family": req.global_text_font,
                }
                base_overlays = [{
                    "text": req.global_text.strip(),
                    "start": 0.0,
                    "end": 0.0,
                    "position": req.global_text_position,
                    "color": req.global_text_color,
                    "style": req.global_text_style,
                    "size": req.global_text_size,
                    "font_family": req.global_text_font,
                }]

            def _render_one(seg: ClipSegment) -> tuple[Path, ClipResult]:
                if self._is_cancelled(job_id):
                    raise InterruptedError("Cancelled")
                clip_filename = f"{seg.index:03d}_{_slugify(seg.title)}.mp4"
                out_path = clips_dir / clip_filename
                initial_edit_params = {
                    "creator_template": req.creator_template,
                    "add_progress_bar": req.add_progress_bar,
                    "watermark_text": (req.watermark_text or "").strip() or None,
                    "audio_mode": req.audio_mode,
                    "custom_audio_path": req.custom_audio_path,
                    "original_audio_volume": req.original_audio_volume,
                    "bgm_mode": req.bgm_mode,
                    "bgm_audio_path": req.bgm_audio_path,
                    "bgm_volume": req.bgm_volume,
                    "background_media_path": req.background_media_path,
                    "text_overlays": [{**ov, "end": round(seg.end - seg.start, 2)} for ov in base_overlays],
                }
                render_clip(
                    video_info=info,
                    segment=seg,
                    output_path=out_path,
                    temp_dir=temp_dir,
                    crop_mode=req.crop_mode,
                    quality=req.quality,
                    cues=cues,
                    enable_subtitles=req.enable_subtitles,
                    subtitle_style=req.subtitle_style,
                    add_part_label=req.add_part_label,
                    part_label_prefix=req.part_label_prefix,
                    global_text_cfg=global_text_cfg,
                    creator_template=req.creator_template,
                    add_progress_bar=req.add_progress_bar,
                    watermark_text=req.watermark_text,
                    audio_mode=req.audio_mode,
                    custom_audio_path=req.custom_audio_path,
                    original_audio_volume=req.original_audio_volume,
                    bgm_mode=req.bgm_mode,
                    bgm_audio_path=req.bgm_audio_path,
                    bgm_volume=req.bgm_volume,
                    background_media_path=req.background_media_path,
                )
                return out_path, ClipResult(
                    index=seg.index,
                    filename=clip_filename,
                    title=seg.title,
                    start=seg.start,
                    end=seg.end,
                    orig_start=seg.start,
                    orig_end=seg.end,
                    duration=round(seg.end - seg.start, 2),
                    start_formatted=format_timestamp(seg.start),
                    end_formatted=format_timestamp(seg.end),
                    size_bytes=out_path.stat().st_size,
                    url=f"/api/jobs/{job_id}/clips/{clip_filename}",
                    edit_params=initial_edit_params,
                )

            results_by_index: Dict[int, tuple[Path, ClipResult]] = {}
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_render_one, seg) for seg in segments]
                done_count = 0
                for fut in as_completed(futures):
                    if self._is_cancelled(job_id):
                        for f in futures:
                            f.cancel()
                        self._update(job_id, status="cancelled", message=f"Cancelled after {done_count}/{total} clips.")
                        return
                    out_p, clip_res = fut.result()
                    results_by_index[clip_res.index] = (out_p, clip_res)
                    done_count += 1
                    ordered = [results_by_index[k][1] for k in sorted(results_by_index)]
                    with self._lock:
                        job = self._jobs[job_id]
                        job.clips = ordered
                        job.completed_clips = done_count
                        job.progress = round(40.0 + (52.0 * (done_count / total)), 1)
                        job.message = f"Completed {done_count}/{total} shorts..."

            rendered_paths = [results_by_index[k][0] for k in sorted(results_by_index)]

            # 4. Package all shorts into one ZIP
            self._update(job_id, status="zipping", progress=95.0, message="Packing all shorts into a ZIP bundle...")
            stem = _slugify(Path(info.filename).stem)
            zip_filename = f"{stem}_shorts_bundle.zip"
            zip_path = job_dir / zip_filename
            package_clips_zip(rendered_paths, zip_path)

            self._update(
                job_id,
                status="completed",
                progress=100.0,
                message=f"Done! {len(rendered_paths)} shorts ready to watch & download.",
                zip_ready=True,
                zip_filename=zip_filename,
                zip_size_bytes=zip_path.stat().st_size,
            )

        except InterruptedError:
            self._update(job_id, status="cancelled", message="Cancelled by user.")
        except Exception as exc:
            self._update(job_id, status="failed", error=str(exc), message=f"Error: {exc}")

    def _render_single_clip_edit(
        self,
        job_id: str,
        clip: ClipResult,
        edit_req: EditClipRequest,
        repackage_zip: bool = True,
    ) -> ClipResult:
        with self._lock:
            job = self._jobs.get(job_id)
            ctx = self._contexts.get(job_id)
            if not job or not ctx:
                raise FileNotFoundError("Job or source context not found.")

        req: CreateJobRequest = ctx["req"]
        info = ctx["info"]
        cues = ctx["cues"]
        job_dir: Path = ctx["job_dir"]
        clips_dir: Path = ctx["clips_dir"]
        temp_dir: Path = ctx["temp_dir"]

        orig_span = max(0.5, clip.orig_end - clip.orig_start)
        trim_s = max(0.0, min(orig_span - 0.5, edit_req.trim_start))
        trim_e = orig_span if edit_req.trim_end is None else min(orig_span, max(trim_s + 0.5, edit_req.trim_end))

        new_start = round(clip.orig_start + trim_s, 3)
        new_end = round(clip.orig_start + trim_e, 3)

        seg = ClipSegment(index=clip.index, start=new_start, end=new_end, title=clip.title)
        temp_out = temp_dir / f"edit_{uuid.uuid4().hex[:6]}_{clip.filename}"
        final_out = clips_dir / clip.filename

        use_part_label = req.add_part_label if edit_req.keep_part_label is None else edit_req.keep_part_label
        use_subtitles = req.enable_subtitles if edit_req.keep_subtitles is None else edit_req.keep_subtitles
        use_template = req.creator_template if edit_req.creator_template is None else edit_req.creator_template
        use_pbar = req.add_progress_bar if edit_req.add_progress_bar is None else edit_req.add_progress_bar
        use_wm = req.watermark_text if edit_req.watermark_text is None else edit_req.watermark_text
        use_amode = req.audio_mode if edit_req.audio_mode is None else edit_req.audio_mode
        use_apath = req.custom_audio_path if edit_req.custom_audio_path is None else edit_req.custom_audio_path
        use_avol = req.original_audio_volume if edit_req.original_audio_volume is None else edit_req.original_audio_volume
        use_bmode = req.bgm_mode if edit_req.bgm_mode is None else edit_req.bgm_mode
        use_bpath = req.bgm_audio_path if edit_req.bgm_audio_path is None else edit_req.bgm_audio_path
        use_bvol = req.bgm_volume if edit_req.bgm_volume is None else edit_req.bgm_volume
        use_bgmedia = req.background_media_path if edit_req.background_media_path is None else edit_req.background_media_path

        fx_dict = edit_req.model_dump()
        fx_dict["creator_template"] = use_template
        fx_dict["add_progress_bar"] = use_pbar
        fx_dict["watermark_text"] = use_wm
        fx_dict["audio_mode"] = use_amode
        fx_dict["custom_audio_path"] = use_apath
        fx_dict["original_audio_volume"] = use_avol
        fx_dict["bgm_mode"] = use_bmode
        fx_dict["bgm_audio_path"] = use_bpath
        fx_dict["bgm_volume"] = use_bvol
        fx_dict["background_media_path"] = use_bgmedia
        render_clip(
            video_info=info,
            segment=seg,
            output_path=temp_out,
            temp_dir=temp_dir,
            crop_mode=req.crop_mode,
            quality=req.quality,
            cues=cues,
            enable_subtitles=use_subtitles,
            subtitle_style=req.subtitle_style,
            add_part_label=use_part_label,
            part_label_prefix=req.part_label_prefix,
            fx_config=fx_dict,
            creator_template=use_template,
            add_progress_bar=use_pbar,
            watermark_text=use_wm,
            audio_mode=use_amode,
            custom_audio_path=use_apath,
            original_audio_volume=use_avol,
            bgm_mode=use_bmode,
            bgm_audio_path=use_bpath,
            bgm_volume=use_bvol,
            background_media_path=use_bgmedia,
        )
        temp_out.replace(final_out)

        zip_filename = None
        zip_size = 0
        if repackage_zip:
            with self._lock:
                all_paths = [clips_dir / c.filename for c in job.clips]
                zip_filename = job.zip_filename or f"{_slugify(Path(info.filename).stem)}_shorts_bundle.zip"
            zip_path = job_dir / zip_filename
            package_clips_zip(all_paths, zip_path)
            zip_size = zip_path.stat().st_size

        out_duration = round((new_end - new_start) / max(0.25, edit_req.speed), 2)
        ver = int(time.time() * 1000)
        with self._lock:
            clip.start = new_start
            clip.end = new_end
            clip.duration = out_duration
            clip.start_formatted = format_timestamp(new_start)
            clip.end_formatted = format_timestamp(new_end)
            clip.size_bytes = final_out.stat().st_size
            clip.url = f"/api/jobs/{job_id}/clips/{clip.filename}?v={ver}"
            clip.edited = True
            clip.edit_params = fx_dict
            if repackage_zip and zip_filename:
                job.zip_ready = True
                job.zip_filename = zip_filename
                job.zip_size_bytes = zip_size
            return clip

    def edit_clip(self, job_id: str, filename: str, edit_req: EditClipRequest) -> ClipResult:
        """Re-render a single split clip from source with timeline trim, filters, speed, and text overlays."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job_id not in self._contexts:
                raise FileNotFoundError("Job or source context not found.")
            clip = next((c for c in job.clips if c.filename == filename), None)
            if not clip:
                raise FileNotFoundError(f"Clip '{filename}' not found.")
        return self._render_single_clip_edit(job_id, clip, edit_req, repackage_zip=True)

    def start_apply_edit_all(self, job_id: str, batch_req: ApplyEditAllRequest) -> JobState:
        """Apply one clip's filters, speed, audio, and text overlays across ALL clips in the job."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job_id not in self._contexts:
                raise FileNotFoundError("Job or source context not found.")
            if not job.clips:
                raise ValueError("No generated clips available.")
            job.status = "cutting"
            job.progress = 5.0
            job.completed_clips = 0
            job.total_clips = len(job.clips)
            job.cancel_requested = False
            job.error = None
            job.message = f"Applying edits to all {len(job.clips)} clips..."

        self._executor.submit(self._run_apply_edit_all, job_id, batch_req)
        return job

    def _run_apply_edit_all(self, job_id: str, batch_req: ApplyEditAllRequest) -> None:
        try:
            with self._lock:
                job = self._jobs[job_id]
                ctx = self._contexts[job_id]
                clips_snapshot = list(job.clips)

            total = len(clips_snapshot)
            workers = _clip_workers(total)
            self._update(
                job_id,
                status="cutting",
                progress=5.0,
                message=f"Applying edits to {total} clips ({workers} parallel workers)...",
            )

            def _edit_one(clip: ClipResult) -> None:
                if self._is_cancelled(job_id):
                    raise InterruptedError("Cancelled")
                orig_span = max(0.5, clip.orig_end - clip.orig_start)
                adjusted_overlays: List[TextOverlayInput] = []
                src_dur = batch_req.source_clip_duration or orig_span
                for ov in batch_req.text_overlays:
                    ov_end = orig_span if ov.end >= src_dur - 0.5 else min(orig_span, ov.end)
                    ov_start = min(max(0.0, ov.start), max(0.0, ov_end - 0.2))
                    adjusted_overlays.append(
                        TextOverlayInput(
                            text=ov.text,
                            start=round(ov_start, 2),
                            end=round(ov_end, 2),
                            position=ov.position,
                            color=ov.color,
                            style=ov.style,
                            size=ov.size,
                            font_family=ov.font_family,
                        )
                    )

                per_clip_req = EditClipRequest(
                    trim_start=batch_req.trim_start if batch_req.include_trim else 0.0,
                    trim_end=batch_req.trim_end if batch_req.include_trim else None,
                    filter_preset=batch_req.filter_preset,
                    brightness=batch_req.brightness,
                    contrast=batch_req.contrast,
                    saturation=batch_req.saturation,
                    speed=batch_req.speed,
                    volume=batch_req.volume,
                    fade_in_out=batch_req.fade_in_out,
                    text_overlays=adjusted_overlays,
                    keep_part_label=batch_req.keep_part_label,
                    keep_subtitles=batch_req.keep_subtitles,
                    creator_template=batch_req.creator_template,
                    add_progress_bar=batch_req.add_progress_bar,
                    watermark_text=batch_req.watermark_text,
                    audio_mode=batch_req.audio_mode,
                    custom_audio_path=batch_req.custom_audio_path,
                    original_audio_volume=batch_req.original_audio_volume,
                    bgm_mode=batch_req.bgm_mode,
                    bgm_audio_path=batch_req.bgm_audio_path,
                    bgm_volume=batch_req.bgm_volume,
                    background_media_path=batch_req.background_media_path,
                )
                self._render_single_clip_edit(job_id, clip, per_clip_req, repackage_zip=False)

            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_edit_one, clip) for clip in clips_snapshot]
                done_count = 0
                for fut in as_completed(futures):
                    if self._is_cancelled(job_id):
                        for f in futures:
                            f.cancel()
                        self._update(job_id, status="cancelled", message=f"Batch edit cancelled at {done_count}/{total}.")
                        return
                    fut.result()
                    done_count += 1
                    with self._lock:
                        job.completed_clips = done_count
                        job.progress = round(5.0 + 88.0 * (done_count / total), 1)
                        job.message = f"Applied edits to {done_count}/{total} clips..."

            self._update(job_id, status="zipping", progress=95.0, message="Refreshing ZIP bundle for all edited shorts...")
            clips_dir: Path = ctx["clips_dir"]
            job_dir: Path = ctx["job_dir"]
            info = ctx["info"]
            all_paths = [clips_dir / c.filename for c in clips_snapshot]
            zip_filename = job.zip_filename or f"{_slugify(Path(info.filename).stem)}_shorts_bundle.zip"
            zip_path = job_dir / zip_filename
            package_clips_zip(all_paths, zip_path)

            self._update(
                job_id,
                status="completed",
                progress=100.0,
                message=f"Done! Applied edits to all {total} shorts & refreshed ZIP.",
                zip_ready=True,
                zip_filename=zip_filename,
                zip_size_bytes=zip_path.stat().st_size,
            )
        except Exception as exc:
            self._update(job_id, status="failed", error=str(exc), message=f"Batch edit error: {exc}")

    def reset_clip(self, job_id: str, filename: str) -> ClipResult:
        """Restore a clip back to its original split state."""
        res = self.edit_clip(job_id, filename, EditClipRequest())
        with self._lock:
            res.edited = False
            res.edit_params = None
        return res

    def split_clip(self, job_id: str, filename: str, split_req: SplitClipRequest) -> dict:
        """Break an existing generated clip further into multiple shorter sequential clips."""
        with self._lock:
            job = self._jobs.get(job_id)
            ctx = self._contexts.get(job_id)
            if not job or not ctx:
                raise FileNotFoundError("Job or source context not found.")
            clip_pos = next((i for i, c in enumerate(job.clips) if c.filename == filename), None)
            if clip_pos is None:
                raise FileNotFoundError(f"Clip '{filename}' not found.")
            target = job.clips[clip_pos]

        req: CreateJobRequest = ctx["req"]
        info = ctx["info"]
        cues = ctx["cues"]
        job_dir: Path = ctx["job_dir"]
        clips_dir: Path = ctx["clips_dir"]
        temp_dir: Path = ctx["temp_dir"]

        span = target.end - target.start
        if span < 1.0:
            raise ValueError("Clip must be at least 1.0s long to split further.")

        sub_spans: List[tuple[float, float]] = []
        if split_req.split_mode == "at_time":
            pt = float(split_req.split_at or (span / 2.0))
            if pt < 0.5 or (span - pt) < 0.5:
                raise ValueError("Split point must leave at least 0.5s on both sides.")
            sub_spans = [(0.0, pt), (pt, span)]
        elif split_req.split_mode == "chunk_seconds":
            step = max(2.0, float(split_req.chunk_seconds))
            cur = 0.0
            while cur < span - 0.05:
                nxt = min(span, cur + step)
                if span - nxt < 0.5:
                    nxt = span
                sub_spans.append((cur, nxt))
                cur = nxt
            if len(sub_spans) < 2:
                raise ValueError("Clip is already shorter than the chosen chunk duration.")
        else:
            max_possible = max(2, int(span // 0.5))
            parts = min(split_req.parts_count, max_possible)
            if parts < 2:
                raise ValueError("Clip is too short to split into multiple parts.")
            sub_spans = [(i * span / parts, (i + 1) * span / parts) for i in range(parts)]

        ep = dict(target.edit_params or {})
        use_part_label = req.add_part_label if ep.get("keep_part_label") is None else bool(ep.get("keep_part_label"))
        use_subtitles = req.enable_subtitles if ep.get("keep_subtitles") is None else bool(ep.get("keep_subtitles"))
        use_template = ep.get("creator_template") or req.creator_template
        use_pbar = req.add_progress_bar if ep.get("add_progress_bar") is None else bool(ep.get("add_progress_bar"))
        use_wm = req.watermark_text if ep.get("watermark_text") is None else ep.get("watermark_text")
        use_amode = ep.get("audio_mode") or req.audio_mode
        use_apath = req.custom_audio_path if ep.get("custom_audio_path") is None else ep.get("custom_audio_path")
        use_avol = req.original_audio_volume if ep.get("original_audio_volume") is None else float(ep.get("original_audio_volume"))
        use_bmode = ep.get("bgm_mode") or req.bgm_mode
        use_bpath = req.bgm_audio_path if ep.get("bgm_audio_path") is None else ep.get("bgm_audio_path")
        use_bvol = req.bgm_volume if ep.get("bgm_volume") is None else float(ep.get("bgm_volume"))
        use_bgmedia = req.background_media_path if ep.get("background_media_path") is None else ep.get("background_media_path")
        speed = float(ep.get("speed") or 1.0)

        base_overlays = list(ep.get("text_overlays") or [])
        if not base_overlays and (req.global_text or "").strip():
            base_overlays = [{
                "text": req.global_text.strip(),
                "start": 0.0,
                "end": span,
                "position": req.global_text_position,
                "color": req.global_text_color,
                "style": req.global_text_style,
                "size": req.global_text_size,
                "font_family": req.global_text_font,
            }]

        ver = int(time.time() * 1000)

        def _render_sub(item: tuple[int, tuple[float, float]]) -> tuple[int, ClipResult]:
            k, (rel_s, rel_e) = item
            sub_start = round(target.start + rel_s, 3)
            sub_end = round(target.start + rel_e, 3)
            sub_span = max(0.5, sub_end - sub_start)
            sub_title = f"{target.title}.{k}"
            seg = ClipSegment(index=target.index, start=sub_start, end=sub_end, title=sub_title)

            sub_overlays = []
            for ov in base_overlays:
                ov_s = float(ov.get("start", 0.0))
                ov_e = float(ov.get("end", span))
                if ov_e <= rel_s or ov_s >= rel_e:
                    continue
                sub_overlays.append({
                    **ov,
                    "start": round(max(0.0, ov_s - rel_s), 2),
                    "end": round(min(sub_span, ov_e - rel_s), 2),
                })

            sub_ep = {
                **ep,
                "trim_start": 0.0,
                "trim_end": round(sub_span, 2),
                "text_overlays": sub_overlays,
                "creator_template": use_template,
                "add_progress_bar": use_pbar,
                "watermark_text": use_wm,
                "audio_mode": use_amode,
                "custom_audio_path": use_apath,
                "original_audio_volume": use_avol,
                "bgm_mode": use_bmode,
                "bgm_audio_path": use_bpath,
                "bgm_volume": use_bvol,
                "background_media_path": use_bgmedia,
            }

            sub_filename = f"{target.index:03d}_{_slugify(target.title)}_s{k}_{uuid.uuid4().hex[:4]}.mp4"
            out_path = clips_dir / sub_filename
            render_clip(
                video_info=info,
                segment=seg,
                output_path=out_path,
                temp_dir=temp_dir,
                crop_mode=req.crop_mode,
                quality=req.quality,
                cues=cues,
                enable_subtitles=use_subtitles,
                subtitle_style=req.subtitle_style,
                add_part_label=use_part_label,
                part_label_prefix=req.part_label_prefix,
                fx_config=sub_ep,
                creator_template=use_template,
                add_progress_bar=use_pbar,
                watermark_text=use_wm,
                audio_mode=use_amode,
                custom_audio_path=use_apath,
                original_audio_volume=use_avol,
                bgm_mode=use_bmode,
                bgm_audio_path=use_bpath,
                bgm_volume=use_bvol,
                background_media_path=use_bgmedia,
            )

            return k, ClipResult(
                index=target.index,
                filename=sub_filename,
                title=sub_title,
                start=sub_start,
                end=sub_end,
                orig_start=sub_start,
                orig_end=sub_end,
                duration=round(sub_span / max(0.25, speed), 2),
                start_formatted=format_timestamp(sub_start),
                end_formatted=format_timestamp(sub_end),
                size_bytes=out_path.stat().st_size,
                url=f"/api/jobs/{job_id}/clips/{sub_filename}?v={ver}",
                edited=target.edited,
                edit_params=sub_ep,
            )

        by_part: Dict[int, ClipResult] = {}
        with ThreadPoolExecutor(max_workers=_clip_workers(len(sub_spans))) as pool:
            for k, res_clip in pool.map(_render_sub, enumerate(sub_spans, start=1)):
                by_part[k] = res_clip
        new_clips = [by_part[k] for k in sorted(by_part)]

        with self._lock:
            idx_now = next((i for i, c in enumerate(job.clips) if c.filename == filename), None)
            if idx_now is not None:
                job.clips[idx_now:idx_now + 1] = new_clips
            else:
                job.clips.extend(new_clips)
            for idx_num, c in enumerate(job.clips, start=1):
                c.index = idx_num
            job.total_clips = len(job.clips)
            job.completed_clips = len(job.clips)
            all_paths = [clips_dir / c.filename for c in job.clips]
            zip_filename = job.zip_filename or f"{_slugify(Path(info.filename).stem)}_shorts_bundle.zip"
            clips_snapshot = list(job.clips)

        old_path = clips_dir / filename
        if old_path.is_file():
            try:
                old_path.unlink()
            except Exception:
                pass

        zip_path = job_dir / zip_filename
        package_clips_zip(all_paths, zip_path)
        zip_size = zip_path.stat().st_size

        with self._lock:
            job.zip_ready = True
            job.zip_filename = zip_filename
            job.zip_size_bytes = zip_size

        return {
            "clips": clips_snapshot,
            "added": len(new_clips),
            "zip_size_bytes": zip_size,
        }


job_manager = JobManager()
