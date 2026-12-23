from __future__ import annotations

import os
import shutil
import string
import subprocess
import sys
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from app.config import (
    ALLOWED_AUDIO_EXTENSIONS,
    ALLOWED_BACKGROUND_EXTENSIONS,
    ALLOWED_IMAGE_EXTENSIONS,
    ALLOWED_VIDEO_EXTENSIONS,
    BASE_DIR,
    DATA_DIR,
    JOBS_DIR,
    UPLOADS_DIR,
)
from app.facebook_scheduler import (
    FacebookPreviewRequest,
    FacebookScheduleRequest,
    FacebookVerifyRequest,
    build_schedule_csv,
    build_schedule_preview,
    fb_schedule_manager,
    verify_facebook_page,
)
from app.job_manager import job_manager
from app.models import (
    ApplyEditAllRequest,
    CreateJobRequest,
    EditClipRequest,
    ProbeLocalRequest,
    SplitClipRequest,
    ViralScanRequest,
)
from app.video_engine import extract_clip_thumbnail, format_timestamp, generate_filmstrip, generate_waveform_peaks, probe_video
from app.viral_finder import scan_viral_segments, viral_candidates_to_dicts

STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
ASSET_VERSION = str(int(time.time()))

app = FastAPI(title="Movie Shorts Studio", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def disable_static_cache(request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


def _clean_path(raw: str) -> str:
    return raw.strip().strip('"').strip("'")


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html_file = STATIC_DIR / "index.html"
    if not html_file.is_file():
        return HTMLResponse("<h1>Movie Shorts Studio UI not found</h1>", status_code=404)
    html = html_file.read_text(encoding="utf-8")
    html = html.replace('href="/static/styles.css"', f'href="/static/styles.css?v={ASSET_VERSION}"')
    html = html.replace('src="/static/app.js"', f'src="/static/app.js?v={ASSET_VERSION}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    ico = STATIC_DIR / "app.ico"
    if ico.is_file():
        return FileResponse(str(ico), media_type="image/x-icon")
    return Response(status_code=204)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/fs/list")
def list_filesystem(path: str = Query(default=""), kind: str = Query(default="video")) -> dict:
    """List folders and video or background image/video files on the local PC."""
    home = Path.home()
    shortcuts = []
    for label, target in [
        ("Home", home),
        ("Videos", home / "Videos"),
        ("Pictures", home / "Pictures"),
        ("Downloads", home / "Downloads"),
        ("Desktop", home / "Desktop"),
    ]:
        if target.is_dir():
            shortcuts.append({"label": label, "path": str(target)})

    for letter in string.ascii_uppercase:
        drive = Path(f"{letter}:\\")
        if drive.exists():
            shortcuts.append({"label": f"{letter}: Drive", "path": str(drive)})

    allowed_exts = ALLOWED_BACKGROUND_EXTENSIONS if kind == "bg" else ALLOWED_VIDEO_EXTENSIONS
    default_dir = (
        home / "Pictures"
        if kind == "bg" and (home / "Pictures").is_dir()
        else (home / "Videos" if (home / "Videos").is_dir() else home)
    )
    target_dir = Path(_clean_path(path)) if path.strip() else default_dir
    if not target_dir.is_dir():
        target_dir = home

    entries = []
    try:
        for item in sorted(target_dir.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if item.name.startswith(".") or item.name.startswith("$"):
                continue
            if item.is_dir():
                entries.append({"name": item.name, "path": str(item), "is_dir": True, "size_bytes": 0})
            elif item.is_file() and item.suffix.lower() in allowed_exts:
                try:
                    size = item.stat().st_size
                except OSError:
                    size = 0
                entries.append({"name": item.name, "path": str(item), "is_dir": False, "size_bytes": size})
    except PermissionError:
        pass

    parent_path = str(target_dir.parent) if target_dir.parent != target_dir else ""
    return {
        "current_path": str(target_dir),
        "parent_path": parent_path,
        "shortcuts": shortcuts,
        "entries": entries[:400],
    }


@app.post("/api/browse-file")
def browse_local_file() -> dict:
    """Open a native OS file dialog; falls back to in-app PC browser if unavailable."""
    script = (
        "import tkinter as tk; from tkinter import filedialog; "
        "root = tk.Tk(); root.withdraw(); root.attributes('-topmost', True); "
        "p = filedialog.askopenfilename(title='Select a Movie File', "
        "filetypes=[('Video Files', '*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.ts'), ('All Files', '*.*')]); "
        "print(p or '')"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if proc.returncode != 0:
            return {"cancelled": False, "fallback_to_browser": True, "detail": proc.stderr.strip()}
        selected = proc.stdout.strip()
        if not selected:
            return {"cancelled": True}
        info = probe_video(selected)
        return {
            "cancelled": False,
            "video": {
                **asdict(info),
                "duration_formatted": format_timestamp(info.duration),
            },
        }
    except subprocess.TimeoutExpired:
        return {"cancelled": True}
    except Exception as exc:
        return {"cancelled": False, "fallback_to_browser": True, "detail": str(exc)}


@app.post("/api/probe-local")
def probe_local(req: ProbeLocalRequest) -> dict:
    cleaned = _clean_path(req.file_path)
    if not cleaned:
        raise HTTPException(status_code=400, detail="Please enter a file path.")
    try:
        info = probe_video(cleaned)
        return {
            "video": {
                **asdict(info),
                "duration_formatted": format_timestamp(info.duration),
            }
        }
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/upload")
def upload_movie(file: UploadFile = File(...)) -> dict:
    ext = Path(file.filename or "movie.mp4").suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported video format '{ext}'. Supported: {', '.join(sorted(ALLOWED_VIDEO_EXTENSIONS))}",
        )

    safe_name = f"{uuid.uuid4().hex[:8]}_{Path(file.filename or 'movie.mp4').name}"
    dest = UPLOADS_DIR / safe_name
    try:
        with dest.open("wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        info = probe_video(dest)
        return {
            "video": {
                **asdict(info),
                "duration_formatted": format_timestamp(info.duration),
            }
        }
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Upload/probe failed: {exc}")


@app.post("/api/upload-audio")
def upload_audio(file: UploadFile = File(...)) -> dict:
    ext = Path(file.filename or "voiceover.mp3").suffix.lower()
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported audio format '{ext}'. Supported: {', '.join(sorted(ALLOWED_AUDIO_EXTENSIONS))}",
        )
    safe_name = f"audio_{uuid.uuid4().hex[:8]}_{Path(file.filename or 'voiceover.mp3').name}"
    dest = UPLOADS_DIR / safe_name
    try:
        with dest.open("wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        return {"path": str(dest.resolve()), "filename": Path(file.filename or safe_name).name}
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Audio upload failed: {exc}")


@app.post("/api/upload-background")
def upload_background(file: UploadFile = File(...)) -> dict:
    ext = Path(file.filename or "bg.jpg").suffix.lower()
    if ext not in ALLOWED_BACKGROUND_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported background format '{ext}'. Use JPG, PNG, WEBP, or MP4/MOV/WEBM.",
        )
    safe_name = f"bg_{uuid.uuid4().hex[:8]}_{Path(file.filename or 'bg.jpg').name}"
    dest = UPLOADS_DIR / safe_name
    try:
        with dest.open("wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        resolved = str(dest.resolve())
        media_type = "image" if ext in ALLOWED_IMAGE_EXTENSIONS else "video"
        return {
            "path": resolved,
            "filename": Path(file.filename or safe_name).name,
            "media_type": media_type,
        }
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Background upload failed: {exc}")


@app.get("/api/local-media")
def stream_local_media(path: str = Query(...)) -> FileResponse:
    """Serve user-selected image or video background from local PC."""
    cleaned = _clean_path(path)
    file_path = Path(cleaned)
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Background file not found.")
    if file_path.suffix.lower() not in ALLOWED_BACKGROUND_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported background file type.")
    return FileResponse(str(file_path))


@app.post("/api/viral-scan")
def scan_video_for_viral_clips(req: ViralScanRequest) -> dict:
    """Scan a long video for viral climax/action/hook segments using free local AI (+ optional free LLM key)."""
    cleaned = _clean_path(req.source_path)
    if not Path(cleaned).is_file():
        raise HTTPException(status_code=404, detail="Selected movie file does not exist.")
    try:
        candidates = scan_viral_segments(
            video_path=cleaned,
            target_duration=req.target_duration,
            max_clips=req.max_clips,
            keep_intervals=req.keep_intervals,
            start_at=req.start_at,
            end_at=req.end_at,
            exclude_ranges=req.exclude_ranges,
            analyze_speech=req.analyze_speech,
            ai_provider=req.ai_provider,
            api_key=req.api_key,
        )
        return {
            "ok": True,
            "candidates": viral_candidates_to_dicts(candidates),
            "count": len(candidates),
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Viral scan failed: {exc}")


@app.get("/api/local-video")
def stream_local_video(path: str = Query(...)) -> FileResponse:
    """Stream selected movie to the browser preview player."""
    cleaned = _clean_path(path)
    file_path = Path(cleaned)
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Movie file not found.")
    if file_path.suffix.lower() not in ALLOWED_VIDEO_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported video extension.")
    return FileResponse(str(file_path))


@app.get("/api/filmstrip")
def get_video_filmstrip(path: str = Query(...), count: int = Query(default=16, ge=4, le=24)) -> FileResponse:
    """Return a cached horizontal filmstrip thumbnail JPEG for CapCut-style timeline preview."""
    cleaned = _clean_path(path)
    file_path = Path(cleaned)
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Movie file not found.")
    try:
        strip_path = generate_filmstrip(file_path, DATA_DIR / "filmstrips", count=count)
        return FileResponse(str(strip_path), media_type="image/jpeg")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/waveform")
def get_video_waveform(path: str = Query(...), buckets: int = Query(default=180, ge=40, le=360)) -> dict:
    """Return normalized audio amplitude peaks for the CapCut-style audio track."""
    cleaned = _clean_path(path)
    file_path = Path(cleaned)
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Movie file not found.")
    try:
        peaks = generate_waveform_peaks(file_path, DATA_DIR / "filmstrips", buckets=buckets)
        return {"peaks": peaks}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/jobs")
def create_job(req: CreateJobRequest) -> dict:
    cleaned = _clean_path(req.source_path)
    if not Path(cleaned).is_file():
        raise HTTPException(status_code=404, detail="Selected movie file does not exist.")
    req.source_path = cleaned
    state = job_manager.create_job(req)
    return asdict(state)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return asdict(job)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    ok = job_manager.cancel_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Job not found.")
    return {"ok": True}


@app.post("/api/jobs/{job_id}/apply-edit-all")
def apply_edit_all(job_id: str, req: ApplyEditAllRequest) -> dict:
    try:
        job = job_manager.start_apply_edit_all(job_id, req)
        return asdict(job)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/jobs/{job_id}/clips/{filename}")
def get_clip(job_id: str, filename: str, download: bool = Query(default=False)) -> FileResponse:
    safe_name = Path(filename).name
    clip_path = JOBS_DIR / job_id / "clips" / safe_name
    if not clip_path.is_file():
        raise HTTPException(status_code=404, detail="Clip not found.")
    if download:
        return FileResponse(str(clip_path), filename=safe_name, media_type="video/mp4")
    return FileResponse(str(clip_path), media_type="video/mp4")


@app.post("/api/jobs/{job_id}/clips/{filename}/edit")
def edit_clip(job_id: str, filename: str, req: EditClipRequest) -> dict:
    safe_name = Path(filename).name
    try:
        clip = job_manager.edit_clip(job_id, safe_name, req)
        job = job_manager.get_job(job_id)
        return {
            "ok": True,
            "clip": asdict(clip),
            "zip_size_bytes": job.zip_size_bytes if job else 0,
        }
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/jobs/{job_id}/clips/{filename}/reset")
def reset_clip(job_id: str, filename: str) -> dict:
    safe_name = Path(filename).name
    try:
        clip = job_manager.reset_clip(job_id, safe_name)
        job = job_manager.get_job(job_id)
        return {
            "ok": True,
            "clip": asdict(clip),
            "zip_size_bytes": job.zip_size_bytes if job else 0,
        }
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/jobs/{job_id}/clips/{filename}/split")
def split_generated_clip(job_id: str, filename: str, req: SplitClipRequest) -> dict:
    safe_name = Path(filename).name
    try:
        res = job_manager.split_clip(job_id, safe_name, req)
        return {
            "ok": True,
            "clips": [asdict(c) for c in res["clips"]],
            "added": res["added"],
            "zip_size_bytes": res["zip_size_bytes"],
        }
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/jobs/{job_id}/clips/{filename}/thumbnail")
def get_clip_thumbnail(job_id: str, filename: str, t: float = Query(default=0.5, ge=0.0)) -> FileResponse:
    safe_name = Path(filename).name
    clip_path = JOBS_DIR / job_id / "clips" / safe_name
    if not clip_path.is_file():
        raise HTTPException(status_code=404, detail="Clip not found.")
    thumb_path = JOBS_DIR / job_id / "temp" / f"thumb_{Path(safe_name).stem}.jpg"
    try:
        extract_clip_thumbnail(clip_path, t, thumb_path)
        return FileResponse(
            str(thumb_path),
            filename=f"{Path(safe_name).stem}_cover.jpg",
            media_type="image/jpeg",
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/jobs/{job_id}/clips/{filename}/filmstrip")
def get_clip_filmstrip(job_id: str, filename: str, count: int = Query(default=10, ge=4, le=16)) -> FileResponse:
    safe_name = Path(filename).name
    clip_path = JOBS_DIR / job_id / "clips" / safe_name
    if not clip_path.is_file():
        raise HTTPException(status_code=404, detail="Clip not found.")
    try:
        strip_path = generate_filmstrip(clip_path, JOBS_DIR / job_id / "temp" / "filmstrips", count=count)
        return FileResponse(str(strip_path), media_type="image/jpeg")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/jobs/{job_id}/download-all")
def download_all_zip(job_id: str) -> FileResponse:
    job = job_manager.get_job(job_id)
    if not job or not job.zip_ready or not job.zip_filename:
        raise HTTPException(status_code=404, detail="ZIP bundle is not ready yet.")
    zip_path = JOBS_DIR / job_id / job.zip_filename
    if not zip_path.is_file():
        raise HTTPException(status_code=404, detail="ZIP file missing on disk.")
    return FileResponse(str(zip_path), filename=job.zip_filename, media_type="application/zip")


@app.post("/api/jobs/{job_id}/open-folder")
def open_output_folder(job_id: str) -> dict:
    clips_dir = JOBS_DIR / job_id / "clips"
    if not clips_dir.is_dir():
        raise HTTPException(status_code=404, detail="Output folder not found.")
    try:
        subprocess.Popen(["explorer", str(clips_dir.resolve())])
        return {"ok": True, "path": str(clips_dir.resolve())}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not open folder: {exc}")


@app.post("/api/facebook/verify")
def facebook_verify(req: FacebookVerifyRequest) -> dict:
    try:
        page = verify_facebook_page(req.page_id, req.access_token)
        return {"ok": True, "page": page}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/jobs/{job_id}/facebook-preview")
def facebook_preview_schedule(job_id: str, req: FacebookPreviewRequest) -> dict:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if not job.clips:
        raise HTTPException(status_code=400, detail="No clips generated yet.")
    try:
        items = build_schedule_preview(job.source_filename, job.clips, req)
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/jobs/{job_id}/schedule-csv")
def facebook_export_csv(job_id: str, req: FacebookPreviewRequest) -> Response:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if not job.clips:
        raise HTTPException(status_code=400, detail="No clips generated yet.")
    try:
        csv_text = build_schedule_csv(job.source_filename, job.clips, req)
        return Response(
            content=csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="facebook_schedule_{job_id}.csv"'},
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/jobs/{job_id}/schedule-facebook")
def facebook_start_schedule(job_id: str, req: FacebookScheduleRequest) -> dict:
    job = job_manager.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if not job.clips:
        raise HTTPException(status_code=400, detail="No clips generated yet.")
    try:
        batch = fb_schedule_manager.start_batch(job, req)
        return asdict(batch)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/jobs/{job_id}/facebook-status")
def facebook_schedule_status(job_id: str) -> dict:
    batch = fb_schedule_manager.get_by_job(job_id)
    if not batch:
        raise HTTPException(status_code=404, detail="No Facebook scheduling batch for this job yet.")
    return asdict(batch)
