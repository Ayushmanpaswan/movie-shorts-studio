from __future__ import annotations

import csv
import io
import json
import mimetypes
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import BaseModel, Field

GRAPH_API_BASE = "https://graph.facebook.com/v22.0"


class FacebookVerifyRequest(BaseModel):
    page_id: str = Field(..., min_length=1)
    access_token: str = Field(..., min_length=10)


class FacebookPreviewRequest(BaseModel):
    schedule_mode: str = Field(default="interval", pattern="^(interval|daily_slots)$")
    start_datetime: str = Field(..., description="ISO local datetime YYYY-MM-DDTHH:MM")
    interval_hours: float = Field(default=6.0, ge=0.25, le=168.0)
    daily_slots: str = Field(default="10:00, 15:00, 20:00")
    caption_template: str = Field(default="{movie} - {title} #movies #reels #shorts")
    max_posts: int = Field(default=0, ge=0, le=500)


class FacebookScheduleRequest(FacebookPreviewRequest):
    page_id: str = Field(..., min_length=1)
    access_token: str = Field(..., min_length=10)
    post_type: str = Field(default="reels", pattern="^(reels|video)$")


@dataclass
class ScheduledClipStatus:
    index: int
    filename: str
    title: str
    scheduled_time_iso: str
    scheduled_unix: int
    caption: str
    status: str = "pending"  # pending | uploading | scheduled | failed
    fb_video_id: Optional[str] = None
    error: Optional[str] = None


@dataclass
class FacebookBatchState:
    batch_id: str
    job_id: str
    status: str = "queued"  # queued | running | completed | failed
    total: int = 0
    completed: int = 0
    failed: int = 0
    message: str = "Starting Facebook scheduling..."
    items: List[ScheduledClipStatus] = field(default_factory=list)


def _graph_get(url: str) -> dict:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(_extract_fb_error(body, exc.code)) from exc


def _graph_post_form(url: str, params: dict) -> dict:
    encoded = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(_extract_fb_error(body, exc.code)) from exc


def _extract_fb_error(body: str, status_code: int) -> str:
    try:
        parsed = json.loads(body)
        err = parsed.get("error", {})
        msg = err.get("message") or body
        code = err.get("code")
        return f"Facebook API ({status_code}, code {code}): {msg}" if code else f"Facebook API ({status_code}): {msg}"
    except Exception:
        return f"Facebook API ({status_code}): {body[:300]}"


def verify_facebook_page(page_id: str, access_token: str) -> dict:
    """Verify Page ID and Page Access Token using Graph API."""
    pid = urllib.parse.quote(page_id.strip())
    qs = urllib.parse.urlencode({"fields": "id,name", "access_token": access_token.strip()})
    data = _graph_get(f"{GRAPH_API_BASE}/{pid}?{qs}")
    return {"id": data.get("id"), "name": data.get("name")}


def compute_schedule_times(
    count: int,
    start_datetime_str: str,
    schedule_mode: str,
    interval_hours: float,
    daily_slots: str,
) -> List[datetime]:
    """Generate future local datetimes for N clips respecting Meta's 10m..30d window."""
    base_dt = datetime.fromisoformat(start_datetime_str)
    now = datetime.now()
    min_allowed = now + timedelta(minutes=12)
    max_allowed = now + timedelta(days=29, hours=12)

    if base_dt < min_allowed:
        base_dt = min_allowed.replace(second=0, microsecond=0)

    times: List[datetime] = []
    if schedule_mode == "daily_slots":
        parsed_slots = []
        for token in daily_slots.split(","):
            token = token.strip()
            if ":" not in token:
                continue
            hh, mm = token.split(":", 1)
            parsed_slots.append((int(hh), int(mm)))
        if not parsed_slots:
            raise ValueError("Provide at least one daily time slot like '10:00, 15:00, 20:00'.")
        parsed_slots.sort()

        day_cursor = base_dt.date()
        while len(times) < count:
            for hh, mm in parsed_slots:
                candidate = datetime(day_cursor.year, day_cursor.month, day_cursor.day, hh, mm, 0)
                if candidate >= base_dt:
                    times.append(candidate)
                    if len(times) >= count:
                        break
            day_cursor = day_cursor + timedelta(days=1)
    else:
        step = timedelta(hours=interval_hours)
        for i in range(count):
            times.append(base_dt + (step * i))

    for idx, dt in enumerate(times, start=1):
        if dt > max_allowed:
            raise ValueError(
                f"Clip #{idx} falls on {dt.strftime('%Y-%m-%d %H:%M')}, which is beyond Facebook's ~30-day scheduling limit. "
                "Reduce interval or set Max Posts per batch."
            )
    return times


def format_caption(template: str, movie_name: str, clip_title: str, part_num: int) -> str:
    clean_movie = Path(movie_name).stem.replace("_", " ").strip()
    return (
        template.replace("{movie}", clean_movie)
        .replace("{title}", clip_title)
        .replace("{part}", str(part_num))
    )


def upload_and_schedule_reel(
    page_id: str,
    access_token: str,
    video_path: Path,
    scheduled_unix: int,
    description: str,
    title: str,
) -> str:
    """Upload a short MP4 and schedule it as a Facebook Page Reel via Graph API."""
    pid = urllib.parse.quote(page_id.strip())
    token = access_token.strip()

    # Phase 1: Start upload session
    start_res = _graph_post_form(
        f"{GRAPH_API_BASE}/{pid}/video_reels",
        {"upload_phase": "start", "access_token": token},
    )
    video_id = start_res.get("video_id")
    upload_url = start_res.get("upload_url")
    if not video_id or not upload_url:
        raise RuntimeError(f"Facebook did not return video_id/upload_url: {start_res}")

    # Phase 2: Binary upload to rupload.facebook.com
    file_size = video_path.stat().st_size
    file_bytes = video_path.read_bytes()
    upload_req = urllib.request.Request(
        upload_url,
        data=file_bytes,
        headers={
            "Authorization": f"OAuth {token}",
            "offset": "0",
            "file_size": str(file_size),
            "Content-Type": "application/octet-stream",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(upload_req, timeout=300) as resp:
            up_data = json.loads(resp.read().decode("utf-8"))
            if not up_data.get("success", True):
                raise RuntimeError(f"Binary upload failed: {up_data}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(_extract_fb_error(body, exc.code)) from exc

    # Phase 3: Finish & set SCHEDULED state
    finish_res = _graph_post_form(
        f"{GRAPH_API_BASE}/{pid}/video_reels",
        {
            "access_token": token,
            "video_id": video_id,
            "upload_phase": "finish",
            "video_state": "SCHEDULED",
            "scheduled_publish_time": str(scheduled_unix),
            "description": description,
            "title": title[:255],
        },
    )
    if not finish_res.get("success", True):
        raise RuntimeError(f"Could not finalize scheduled Reel: {finish_res}")
    return str(video_id)


def upload_and_schedule_page_video(
    page_id: str,
    access_token: str,
    video_path: Path,
    scheduled_unix: int,
    description: str,
    title: str,
) -> str:
    """Upload and schedule a standard Facebook Page Video via multipart POST."""
    pid = urllib.parse.quote(page_id.strip())
    token = access_token.strip()
    boundary = f"----MovieShortsBoundary{uuid.uuid4().hex}"

    fields = {
        "access_token": token,
        "published": "false",
        "scheduled_publish_time": str(scheduled_unix),
        "description": description,
        "title": title[:255],
    }
    parts: List[bytes] = []
    for k, v in fields.items():
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                f"{v}\r\n"
            ).encode("utf-8")
        )

    mime_type = mimetypes.guess_type(video_path.name)[0] or "video/mp4"
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="source"; filename="{video_path.name}"\r\n'
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode("utf-8")
    )
    parts.append(video_path.read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    req = urllib.request.Request(
        f"https://graph-video.facebook.com/v22.0/{pid}/videos",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            res = json.loads(resp.read().decode("utf-8"))
            if "id" not in res:
                raise RuntimeError(f"Unexpected video schedule response: {res}")
            return str(res["id"])
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(_extract_fb_error(err_body, exc.code)) from exc


def build_schedule_preview(movie_name: str, clips: list, req: FacebookPreviewRequest) -> List[dict]:
    """Compute preview items (time + caption) for all clips without uploading."""
    target_clips = clips[: req.max_posts] if req.max_posts > 0 else clips
    times = compute_schedule_times(
        count=len(target_clips),
        start_datetime_str=req.start_datetime,
        schedule_mode=req.schedule_mode,
        interval_hours=req.interval_hours,
        daily_slots=req.daily_slots,
    )
    rows = []
    for clip, dt in zip(target_clips, times):
        rows.append({
            "index": clip.index,
            "filename": clip.filename,
            "title": clip.title,
            "scheduled_time_iso": dt.strftime("%Y-%m-%d %H:%M"),
            "caption": format_caption(req.caption_template, movie_name, clip.title, clip.index),
        })
    return rows


def build_schedule_csv(movie_name: str, clips: list, req: FacebookPreviewRequest) -> str:
    """Build a CSV schedule plan for Meta Business Suite or manual tracking."""
    target_clips = clips[: req.max_posts] if req.max_posts > 0 else clips
    times = compute_schedule_times(
        count=len(target_clips),
        start_datetime_str=req.start_datetime,
        schedule_mode=req.schedule_mode,
        interval_hours=req.interval_hours,
        daily_slots=req.daily_slots,
    )
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Part", "Filename", "Scheduled Date", "Scheduled Time", "Duration (s)", "Caption"])
    for clip, dt in zip(target_clips, times):
        caption = format_caption(req.caption_template, movie_name, clip.title, clip.index)
        writer.writerow([
            clip.index,
            clip.filename,
            dt.strftime("%Y-%m-%d"),
            dt.strftime("%H:%M"),
            clip.duration,
            caption,
        ])
    return output.getvalue()


class FacebookScheduleManager:
    def __init__(self) -> None:
        self._batches: Dict[str, FacebookBatchState] = {}
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1)

    def start_batch(self, job, req: FacebookScheduleRequest) -> FacebookBatchState:
        target_clips = job.clips[: req.max_posts] if req.max_posts > 0 else list(job.clips)
        if not target_clips:
            raise ValueError("No generated clips available to schedule.")

        times = compute_schedule_times(
            count=len(target_clips),
            start_datetime_str=req.start_datetime,
            schedule_mode=req.schedule_mode,
            interval_hours=req.interval_hours,
            daily_slots=req.daily_slots,
        )

        batch_id = uuid.uuid4().hex[:10]
        items: List[ScheduledClipStatus] = []
        for clip, dt in zip(target_clips, times):
            items.append(
                ScheduledClipStatus(
                    index=clip.index,
                    filename=clip.filename,
                    title=clip.title,
                    scheduled_time_iso=dt.strftime("%Y-%m-%d %H:%M"),
                    scheduled_unix=int(dt.timestamp()),
                    caption=format_caption(req.caption_template, job.source_filename, clip.title, clip.index),
                )
            )

        batch = FacebookBatchState(
            batch_id=batch_id,
            job_id=job.job_id,
            status="running",
            total=len(items),
            message=f"Scheduling {len(items)} clips to Facebook Page...",
            items=items,
        )
        with self._lock:
            self._batches[job.job_id] = batch

        self._executor.submit(self._run_batch, job.job_id, Path(job.output_dir), req)
        return batch

    def get_by_job(self, job_id: str) -> Optional[FacebookBatchState]:
        with self._lock:
            return self._batches.get(job_id)

    def _run_batch(self, job_id: str, clips_dir: Path, req: FacebookScheduleRequest) -> None:
        batch = self.get_by_job(job_id)
        if not batch:
            return

        for idx, item in enumerate(batch.items, start=1):
            with self._lock:
                item.status = "uploading"
                batch.message = f"Uploading & scheduling {idx}/{batch.total}: {item.filename} ({item.scheduled_time_iso})..."

            clip_path = clips_dir / item.filename
            try:
                if req.post_type == "video":
                    fb_id = upload_and_schedule_page_video(
                        page_id=req.page_id,
                        access_token=req.access_token,
                        video_path=clip_path,
                        scheduled_unix=item.scheduled_unix,
                        description=item.caption,
                        title=item.title,
                    )
                else:
                    fb_id = upload_and_schedule_reel(
                        page_id=req.page_id,
                        access_token=req.access_token,
                        video_path=clip_path,
                        scheduled_unix=item.scheduled_unix,
                        description=item.caption,
                        title=item.title,
                    )
                with self._lock:
                    item.status = "scheduled"
                    item.fb_video_id = fb_id
                    batch.completed += 1
            except Exception as exc:
                with self._lock:
                    item.status = "failed"
                    item.error = str(exc)
                    batch.failed += 1
            time.sleep(0.5)

        with self._lock:
            batch.status = "completed" if batch.failed == 0 else ("failed" if batch.completed == 0 else "completed")
            batch.message = f"Finished: {batch.completed} scheduled, {batch.failed} failed."


fb_schedule_manager = FacebookScheduleManager()
