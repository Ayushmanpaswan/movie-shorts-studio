from __future__ import annotations

import array
import hashlib
import json
import os
import re
import statistics
import subprocess
import threading
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import cv2
from faster_whisper import WhisperModel
from scenedetect import ContentDetector, SceneManager, open_video

from app.config import ALLOWED_IMAGE_EXTENSIONS, BGM_DIR, FFMPEG_BIN, FFPROBE_BIN, MODELS_DIR


_BGM_LOCK = threading.Lock()


def ensure_bgm_preset(bgm_mode: str) -> Optional[Path]:
    """Generate and cache a clean 12-second royalty-free ambient BGM loop via FFmpeg."""
    presets = {
        "preset_lofi": "0.18*sin(2*PI*220*t)+0.14*sin(2*PI*261.63*t)+0.12*sin(2*PI*329.63*t)+0.10*sin(2*PI*392*t)*(0.6+0.4*sin(2*PI*0.5*t))",
        "preset_suspense": "0.28*sin(2*PI*55*t)*(0.65+0.35*sin(2*PI*1.5*t))+0.14*sin(2*PI*110*t)+0.08*sin(2*PI*164.8*t)*(0.5+0.5*sin(2*PI*0.25*t))",
        "preset_upbeat": "0.18*sin(2*PI*261.63*t)*(0.5+0.5*sin(2*PI*2*t))+0.16*sin(2*PI*329.63*t)*(0.5+0.5*sin(2*PI*4*t))+0.14*sin(2*PI*392*t)",
    }
    expr = presets.get(bgm_mode)
    if not expr:
        return None
    out_wav = BGM_DIR / f"{bgm_mode}_loop.wav"
    if out_wav.is_file() and out_wav.stat().st_size > 10000:
        return out_wav
    with _BGM_LOCK:
        if out_wav.is_file() and out_wav.stat().st_size > 10000:
            return out_wav
        BGM_DIR.mkdir(parents=True, exist_ok=True)
        tmp_wav = BGM_DIR / f"{bgm_mode}_tmp_{uuid.uuid4().hex[:6]}.wav"
        cmd = [
            FFMPEG_BIN,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc={expr}:s=44100:d=12",
            "-af",
            "lowpass=f=3200,afade=t=in:st=0:d=0.4,afade=t=out:st=11.6:d=0.4,volume=0.8",
            str(tmp_wav),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0 and tmp_wav.is_file():
            tmp_wav.replace(out_wav)
            return out_wav
        tmp_wav.unlink(missing_ok=True)
    return None


@dataclass
class VideoInfo:
    path: str
    filename: str
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    file_size_bytes: int


@dataclass
class ClipSegment:
    index: int
    start: float
    end: float
    title: str


@dataclass
class TranscriptCue:
    start: float
    end: float
    text: str


def parse_timestamp(value: str | float | int) -> float:
    """Parse HH:MM:SS(.ms), MM:SS(.ms), or seconds into float seconds."""
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    text = str(value).strip()
    if not text:
        raise ValueError("Empty timestamp")
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return max(0.0, float(text))
    parts = text.split(":")
    if len(parts) == 2:
        minutes, seconds = parts
        return max(0.0, int(minutes) * 60 + float(seconds))
    if len(parts) == 3:
        hours, minutes, seconds = parts
        return max(0.0, int(hours) * 3600 + int(minutes) * 60 + float(seconds))
    raise ValueError(f"Invalid timestamp format: {value}")


def format_timestamp(seconds: float) -> str:
    """Format seconds into HH:MM:SS."""
    total = max(0, int(round(seconds)))
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_ass_time(seconds: float) -> str:
    """Format seconds as ASS timestamp H:MM:SS.cs."""
    sec = max(0.0, seconds)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def probe_video(video_path: str | Path) -> VideoInfo:
    """Inspect video metadata using ffprobe."""
    path = Path(video_path)
    if not path.is_file():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    cmd = [
        FFPROBE_BIN,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {proc.stderr.strip()}")

    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams", [])
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video_stream:
        raise ValueError("No video stream found in selected file.")

    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    duration = float(data.get("format", {}).get("duration") or video_stream.get("duration") or 0.0)
    if duration <= 0.0:
        tag_dur = (video_stream.get("tags") or {}).get("DURATION") or (data.get("format", {}).get("tags") or {}).get("DURATION")
        if tag_dur:
            try:
                duration = parse_timestamp(tag_dur)
            except Exception:
                duration = 0.0
    if duration <= 0.0:
        cap = cv2.VideoCapture(str(path))
        if cap.isOpened():
            fps_cv = cap.get(cv2.CAP_PROP_FPS) or 0.0
            frames_cv = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0
            cap.release()
            if fps_cv > 0 and frames_cv > 0:
                duration = float(frames_cv / fps_cv)
    width = int(video_stream.get("width") or 1920)
    height = int(video_stream.get("height") or 1080)

    fps_raw = video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "30/1"
    fps = 30.0
    if "/" in fps_raw:
        num, den = fps_raw.split("/", 1)
        if float(den) > 0:
            fps = float(num) / float(den)
    else:
        fps = float(fps_raw)

    return VideoInfo(
        path=str(path.resolve()),
        filename=path.name,
        duration=duration,
        width=width,
        height=height,
        fps=round(fps, 2),
        has_audio=has_audio,
        file_size_bytes=path.stat().st_size,
    )


def compute_kept_intervals(
    duration: float,
    start_at: Optional[str] = None,
    end_at: Optional[str] = None,
    exclude_ranges: Optional[list] = None,
    keep_intervals: Optional[list] = None,
) -> List[Tuple[float, float]]:
    """Compute kept [start, end] intervals from explicit keep_intervals or outer trim + excludes."""
    if keep_intervals:
        explicit: List[Tuple[float, float]] = []
        for item in keep_intervals:
            raw_s = item.start if hasattr(item, "start") else item["start"]
            raw_e = item.end if hasattr(item, "end") else item["end"]
            ks = max(0.0, parse_timestamp(raw_s))
            ke = min(duration, parse_timestamp(raw_e))
            if ke - ks >= 1.0:
                explicit.append((round(ks, 2), round(ke, 2)))
        explicit.sort(key=lambda pair: pair[0])
        if not explicit:
            raise ValueError("No kept video segments remain on the timeline.")
        return explicit

    base_start = parse_timestamp(start_at) if start_at else 0.0
    base_end = min(duration, parse_timestamp(end_at)) if end_at else duration
    if base_end <= base_start:
        raise ValueError("Keep Until (End) time must be greater than Keep From (Start) time.")

    excludes: List[Tuple[float, float]] = []
    for item in exclude_ranges or []:
        raw_s = item.start if hasattr(item, "start") else item["start"]
        raw_e = item.end if hasattr(item, "end") else item["end"]
        ex_s = max(base_start, parse_timestamp(raw_s))
        ex_e = min(base_end, parse_timestamp(raw_e))
        if ex_e - ex_s >= 0.2:
            excludes.append((ex_s, ex_e))

    # Merge overlapping excludes
    excludes.sort(key=lambda pair: pair[0])
    merged_excludes: List[Tuple[float, float]] = []
    for ex_s, ex_e in excludes:
        if not merged_excludes or ex_s > merged_excludes[-1][1]:
            merged_excludes.append((ex_s, ex_e))
        else:
            merged_excludes[-1] = (merged_excludes[-1][0], max(merged_excludes[-1][1], ex_e))

    kept: List[Tuple[float, float]] = []
    cursor = base_start
    for ex_s, ex_e in merged_excludes:
        if ex_s - cursor >= 2.0:
            kept.append((round(cursor, 2), round(ex_s, 2)))
        cursor = max(cursor, ex_e)
    if base_end - cursor >= 2.0:
        kept.append((round(cursor, 2), round(base_end, 2)))

    if not kept:
        raise ValueError("No kept video duration remains after trimming/removing unwanted parts.")
    return kept


def build_fixed_segments(
    duration: float,
    clip_duration: float,
    overlap_seconds: float = 0.0,
    start_at: Optional[str] = None,
    end_at: Optional[str] = None,
    max_clips: int = 0,
    exclude_ranges: Optional[list] = None,
    keep_intervals: Optional[list] = None,
) -> List[ClipSegment]:
    """Slice kept movie intervals into fixed-length segments."""
    kept_intervals = compute_kept_intervals(duration, start_at, end_at, exclude_ranges, keep_intervals)
    step = max(1.0, clip_duration - min(overlap_seconds, clip_duration - 1.0))
    segments: List[ClipSegment] = []
    idx = 1

    for interval_start, interval_end in kept_intervals:
        cursor = interval_start
        while cursor < interval_end - 1.0:
            clip_end = min(interval_end, cursor + clip_duration)
            if clip_end - cursor < 2.0:
                break
            segments.append(
                ClipSegment(
                    index=idx,
                    start=round(cursor, 2),
                    end=round(clip_end, 2),
                    title=f"Part {idx}",
                )
            )
            idx += 1
            if max_clips > 0 and len(segments) >= max_clips:
                return segments
            if clip_end >= interval_end:
                break
            cursor += step

    return segments


def build_custom_segments(duration: float, custom_items: list) -> List[ClipSegment]:
    """Validate and convert user-provided timestamp segments."""
    segments: List[ClipSegment] = []
    for idx, item in enumerate(custom_items, start=1):
        s = parse_timestamp(item.start)
        e = min(duration, parse_timestamp(item.end))
        if e - s < 1.0:
            raise ValueError(f"Custom segment #{idx} has invalid duration ({item.start} -> {item.end}).")
        title = (item.title or "").strip() or f"Clip {idx}"
        segments.append(ClipSegment(index=idx, start=round(s, 2), end=round(e, 2), title=title))
    if not segments:
        raise ValueError("Please add at least one valid timestamp range.")
    return segments


def _intersect_with_kept(raw_ranges: List[Tuple[float, float]], kept_intervals: List[Tuple[float, float]]) -> List[Tuple[float, float]]:
    clipped: List[Tuple[float, float]] = []
    for rs, re_ in raw_ranges:
        for ks, ke in kept_intervals:
            s = max(rs, ks)
            e = min(re_, ke)
            if e - s >= 0.5:
                clipped.append((s, e))
    return clipped


def detect_scene_segments(
    video_path: str,
    duration: float,
    threshold: float = 27.0,
    min_scene_seconds: float = 15.0,
    max_scene_seconds: float = 58.0,
    max_clips: int = 0,
    cancel_check: Optional[Callable[[], bool]] = None,
    start_at: Optional[str] = None,
    end_at: Optional[str] = None,
    exclude_ranges: Optional[list] = None,
    keep_intervals: Optional[list] = None,
) -> List[ClipSegment]:
    """Detect natural scene cuts inside kept intervals and normalize durations to fit Shorts."""
    kept_intervals = compute_kept_intervals(duration, start_at, end_at, exclude_ranges, keep_intervals)
    video = open_video(video_path)
    scene_manager = SceneManager()
    scene_manager.add_detector(ContentDetector(threshold=threshold))
    scene_manager.detect_scenes(video=video, show_progress=False)
    scene_list = scene_manager.get_scene_list()

    if cancel_check and cancel_check():
        raise InterruptedError("Cancelled during scene detection.")

    raw_ranges: List[Tuple[float, float]] = []
    if not scene_list:
        raw_ranges = [(0.0, duration)]
    else:
        for start_tc, end_tc in scene_list:
            s = start_tc.get_seconds()
            e = end_tc.get_seconds()
            if e > s:
                raw_ranges.append((s, e))

    # Keep only portions inside kept_intervals (skipping trimmed/removed parts)
    raw_ranges = _intersect_with_kept(raw_ranges, kept_intervals)

    # Merge tiny contiguous scenes until they reach min_scene_seconds (never merge across an excluded gap)
    merged: List[Tuple[float, float]] = []
    for s, e in raw_ranges:
        if not merged:
            merged.append((s, e))
            continue
        prev_s, prev_e = merged[-1]
        is_contiguous = abs(s - prev_e) < 0.15
        if is_contiguous and (prev_e - prev_s) < min_scene_seconds and (e - prev_s) <= max_scene_seconds:
            merged[-1] = (prev_s, e)
        else:
            merged.append((s, e))

    # Split overly long scenes into <= max_scene_seconds chunks
    segments: List[ClipSegment] = []
    idx = 1
    for s, e in merged:
        cursor = s
        while cursor < e - 1.5:
            chunk_end = min(e, cursor + max_scene_seconds)
            if chunk_end - cursor < 2.0:
                break
            segments.append(
                ClipSegment(
                    index=idx,
                    start=round(cursor, 2),
                    end=round(chunk_end, 2),
                    title=f"Scene {idx}",
                )
            )
            idx += 1
            if max_clips > 0 and len(segments) >= max_clips:
                return segments
            cursor = chunk_end

    return segments


_WHISPER_CACHE: dict[str, WhisperModel] = {}


def get_whisper_model(model_size: str) -> WhisperModel:
    if model_size not in _WHISPER_CACHE:
        _WHISPER_CACHE[model_size] = WhisperModel(
            model_size,
            device="cpu",
            compute_type="int8",
            download_root=str(MODELS_DIR),
        )
    return _WHISPER_CACHE[model_size]


def transcribe_movie_audio(
    video_path: str,
    temp_dir: Path,
    model_size: str = "base",
    language: str = "auto",
    status_cb: Optional[Callable[[str], None]] = None,
) -> List[TranscriptCue]:
    """Extract 16kHz mono WAV and transcribe with faster-whisper."""
    wav_path = temp_dir / "audio_16k.wav"
    if status_cb:
        status_cb("Extracting audio track for AI subtitles...")

    cmd = [
        FFMPEG_BIN,
        "-y",
        "-i",
        video_path,
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(wav_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Audio extraction failed: {proc.stderr[-500:]}")

    if status_cb:
        status_cb(f"Loading Whisper '{model_size}' model & transcribing speech...")

    model = get_whisper_model(model_size)
    lang_arg = None if language in ("", "auto", None) else language
    segments_iter, _info = model.transcribe(
        str(wav_path),
        language=lang_arg,
        vad_filter=True,
        word_timestamps=True,
    )

    cues: List[TranscriptCue] = []
    for seg in segments_iter:
        words = getattr(seg, "words", None) or []
        if words:
            # Group into punchy 3-5 word chunks for Shorts readability
            chunk: list = []
            for w in words:
                chunk.append(w)
                if len(chunk) >= 4 or (w.word and w.word.strip().endswith((".", "!", "?", ","))):
                    text = "".join(item.word for item in chunk).strip()
                    if text:
                        cues.append(TranscriptCue(start=chunk[0].start, end=chunk[-1].end, text=text))
                    chunk = []
            if chunk:
                text = "".join(item.word for item in chunk).strip()
                if text:
                    cues.append(TranscriptCue(start=chunk[0].start, end=chunk[-1].end, text=text))
        else:
            text = (seg.text or "").strip()
            if text:
                cues.append(TranscriptCue(start=seg.start, end=seg.end, text=text))

    try:
        wav_path.unlink(missing_ok=True)
    except OSError:
        pass

    return cues


def detect_smart_face_crop_x(
    video_path: str,
    start: float,
    end: float,
    src_w: int,
    src_h: int,
    target_aspect: float = 9.0 / 16.0,
) -> int:
    """Sample frames in [start, end] to locate the dominant subject/face X coordinate."""
    crop_w = int(src_h * target_aspect)
    crop_w -= crop_w % 2
    if crop_w >= src_w:
        return 0

    default_x = (src_w - crop_w) // 2
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return default_x

    # Use YuNet ONNX face detector if cached locally; otherwise fall back to Haar (cv2 4.x) or motion+feature focus
    yunet_path = MODELS_DIR / "face_detection_yunet_2023mar.onnx"
    yunet = None
    if yunet_path.is_file() and hasattr(cv2, "FaceDetectorYN_create"):
        try:
            yunet = cv2.FaceDetectorYN_create(str(yunet_path), "", (320, 320), 0.6, 0.3, 5000)
        except Exception:
            yunet = None

    face_cascade = None
    if yunet is None and hasattr(cv2, "CascadeClassifier") and hasattr(cv2, "data"):
        cascade_path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
        if os.path.isfile(cascade_path):
            clf = cv2.CascadeClassifier(cascade_path)
            if not clf.empty():
                face_cascade = clf

    centers_x: List[float] = []
    fallback_x: List[float] = []
    sample_count = 7
    span = max(0.5, end - start)
    prev_gray = None

    try:
        for i in range(sample_count):
            t_sec = start + (span * (i + 0.5) / sample_count)
            cap.set(cv2.CAP_PROP_POS_MSEC, t_sec * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue

            scale = min(1.0, 640.0 / max(1, src_w))
            small_w = max(64, int(src_w * scale))
            small_h = max(64, int(src_h * scale))
            small = cv2.resize(frame, (small_w, small_h)) if scale < 1.0 else frame

            if yunet is not None:
                yunet.setInputSize((small_w, small_h))
                _, faces = yunet.detect(small)
                if faces is not None and len(faces) > 0:
                    best = max(faces, key=lambda f: f[2] * f[3])
                    centers_x.append((float(best[0]) + float(best[2]) / 2.0) / scale)
                    continue

            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            if face_cascade is not None:
                faces = face_cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(24, 24))
                if len(faces) > 0:
                    x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
                    centers_x.append((x + w / 2.0) / scale)
                    continue

            # Offline subject-focus fallback: motion energy + corner feature density
            if prev_gray is not None and prev_gray.shape == gray.shape:
                diff = cv2.absdiff(prev_gray, gray)
                _, thresh = cv2.threshold(diff, 18, 255, cv2.THRESH_BINARY)
                moments = cv2.moments(thresh)
                if moments["m00"] > 500:
                    cx = (moments["m10"] / moments["m00"]) / scale
                    fallback_x.append(cx)
            prev_gray = gray

            corners = cv2.goodFeaturesToTrack(gray, maxCorners=40, qualityLevel=0.04, minDistance=12)
            if corners is not None and len(corners) > 0:
                xs = [float(pt[0][0]) / scale for pt in corners]
                fallback_x.append(statistics.median(xs))
    finally:
        cap.release()

    chosen_list = centers_x if centers_x else fallback_x
    if not chosen_list:
        return default_x

    median_cx = statistics.median(chosen_list)
    x_offset = int(round(median_cx - crop_w / 2.0))
    x_offset = max(0, min(src_w - crop_w, x_offset))
    x_offset -= x_offset % 2
    return x_offset


def _ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def write_clip_ass_file(
    ass_path: Path,
    cues: List[TranscriptCue],
    clip_start: float,
    clip_end: float,
    play_res_x: int,
    play_res_y: int,
    subtitle_style: str = "modern_yellow",
    part_label: Optional[str] = None,
    custom_overlays: Optional[List[dict]] = None,
    watermark_text: Optional[str] = None,
) -> bool:
    """Create an ASS subtitle/overlay file for one clip. Returns True if any event was written."""
    # Style presets (ASS BGR color format: &HAABBGGRR)
    if subtitle_style == "clean_white":
        sub_primary = "&H00FFFFFF"
        sub_back = "&H80000000"
        border_style = 1
        outline = 4
    elif subtitle_style == "box_caption":
        sub_primary = "&H00FFFFFF"
        sub_back = "&HB0000000"
        border_style = 3
        outline = 8
    else:  # modern_yellow
        sub_primary = "&H0000E5FF"
        sub_back = "&H90000000"
        border_style = 1
        outline = 5

    font_size = max(28, int(play_res_y * 0.036))
    badge_size = max(24, int(play_res_y * 0.028))
    wm_size = max(20, int(play_res_y * 0.022))
    sub_margin_v = int(play_res_y * 0.14)
    badge_margin_v = int(play_res_y * 0.05)
    wm_margin_v = max(18, int(play_res_y * 0.024))

    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {play_res_x}",
        f"PlayResY: {play_res_y}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: SubStyle,Nirmala UI,{font_size},{sub_primary},&H000000FF,&H00000000,{sub_back},"
        f"-1,0,0,0,100,100,0,0,{border_style},{outline},2,2,50,50,{sub_margin_v},1",
        f"Style: BadgeStyle,Nirmala UI,{badge_size},&H00FFFFFF,&H000000FF,&H00000000,&HA0000000,"
        f"-1,0,0,0,100,100,1,0,3,8,0,8,40,40,{badge_margin_v},1",
        f"Style: WatermarkStyle,Nirmala UI,{wm_size},&H44FFFFFF,&H000000FF,&H80000000,&H00000000,"
        f"-1,0,0,0,100,100,0,0,1,3,1,9,24,28,{wm_margin_v},1",
        f"Style: BoxOverlay,Nirmala UI,{font_size},&H00FFFFFF,&H000000FF,&H00000000,&HB0000000,"
        f"-1,0,0,0,100,100,0,0,3,12,0,5,45,45,45,1",
        f"Style: OutlineOverlay,Nirmala UI,{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H90000000,"
        f"-1,0,0,0,100,100,0,0,1,5,2,5,45,45,45,1",
        f"Style: YellowBannerOverlay,Nirmala UI,{font_size},&H00121212,&H000000FF,&H0000D5FF,&H80000000,"
        f"-1,0,0,0,100,100,0,0,3,14,0,5,45,45,45,1",
        f"Style: NeonGlowOverlay,Nirmala UI,{font_size},&H00FFFFFF,&H000000FF,&H00FFAA00,&H90000000,"
        f"-1,0,0,0,100,100,0,0,1,7,3,5,45,45,45,1",
        f"Style: RedAlertOverlay,Nirmala UI,{font_size},&H00FFFFFF,&H000000FF,&H002828DF,&H80000000,"
        f"-1,0,0,0,100,100,0,0,3,14,0,5,45,45,45,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    events_added = 0
    clip_dur = max(0.5, clip_end - clip_start)

    if part_label:
        lines.append(
            f"Dialogue: 1,0:00:00.00,{format_ass_time(clip_dur)},BadgeStyle,,0,0,0,,{_ass_escape(part_label)}"
        )
        events_added += 1

    clean_wm = (watermark_text or "").strip()
    if clean_wm:
        lines.append(
            f"Dialogue: 1,0:00:00.00,{format_ass_time(clip_dur)},WatermarkStyle,,0,0,0,,{_ass_escape(clean_wm)}"
        )
        events_added += 1

    for cue in cues:
        if cue.end <= clip_start or cue.start >= clip_end:
            continue
        rel_s = max(0.0, cue.start - clip_start)
        rel_e = min(clip_dur, cue.end - clip_start)
        if rel_e - rel_s < 0.12:
            continue
        lines.append(
            f"Dialogue: 0,{format_ass_time(rel_s)},{format_ass_time(rel_e)},SubStyle,,0,0,0,,{_ass_escape(cue.text)}"
        )
        events_added += 1

    color_map = {
        "yellow": "&H0000E5FF",
        "white": "&H00FFFFFF",
        "cyan": "&H00FFFF00",
        "red": "&H004848FF",
        "green": "&H007AE65E",
    }
    size_map = {
        "small": max(24, int(play_res_y * 0.028)),
        "medium": max(32, int(play_res_y * 0.040)),
        "large": max(42, int(play_res_y * 0.055)),
    }
    align_map = {"top": 8, "middle": 5, "bottom": 2}

    style_map = {
        "box": "BoxOverlay",
        "outline": "OutlineOverlay",
        "yellow_banner": "YellowBannerOverlay",
        "neon_glow": "NeonGlowOverlay",
        "red_alert": "RedAlertOverlay",
    }

    for ov in custom_overlays or []:
        text = (ov.get("text") or "").strip()
        if not text:
            continue
        ov_s = max(0.0, float(ov.get("start", 0.0)))
        ov_e = min(clip_dur, float(ov.get("end", clip_dur)))
        if ov_e - ov_s < 0.15:
            continue
        pos = ov.get("position", "middle")
        align = align_map.get(pos, 5)
        margin_v = int(play_res_y * 0.15) if pos in ("top", "bottom") else 0
        bgr = color_map.get(ov.get("color", "yellow"), "&H0000E5FF")
        px = size_map.get(ov.get("size", "medium"), size_map["medium"])
        ov_style = ov.get("style", "box")
        style_name = style_map.get(ov_style, "BoxOverlay")
        safe_font = re.sub(r"[^a-zA-Z0-9 _-]+", "", str(ov.get("font_family") or "Nirmala UI")).strip() or "Nirmala UI"
        if ov_style == "yellow_banner":
            override = f"{{\\an{align}\\fn{safe_font}\\fs{px}\\c&H00121212&}}"
        elif ov_style == "red_alert":
            override = f"{{\\an{align}\\fn{safe_font}\\fs{px}\\c&H00FFFFFF&}}"
        else:
            override = f"{{\\an{align}\\fn{safe_font}\\fs{px}\\c{bgr}}}"
        lines.append(
            f"Dialogue: 2,{format_ass_time(ov_s)},{format_ass_time(ov_e)},{style_name},,0,0,{margin_v},,{override}{_ass_escape(text)}"
        )
        events_added += 1

    if events_added == 0:
        return False

    ass_path.write_text("\n".join(lines), encoding="utf-8")
    return True


def _get_quality_settings(quality: str) -> Tuple[int, int, str, str]:
    """Returns (out_w, out_h, preset, crf) for vertical 9:16 output."""
    if quality == "high":
        return 1080, 1920, "medium", "18"
    if quality == "balanced":
        return 1080, 1920, "superfast", "21"
    return 720, 1280, "superfast", "23"


def _build_fx_filters(fx: Optional[dict], clip_duration: float) -> Tuple[List[str], List[str]]:
    """Return (pre_ass_video_filters, post_ass_video_filters) and audio filters via separate helper."""
    if not fx:
        return [], []

    preset = fx.get("filter_preset", "none")
    brightness = float(fx.get("brightness", 0.0))
    contrast = float(fx.get("contrast", 1.0))
    saturation = float(fx.get("saturation", 1.0))
    speed = float(fx.get("speed", 1.0))
    fade_in_out = bool(fx.get("fade_in_out", False))

    extra_color: List[str] = []
    if preset == "cinematic":
        contrast *= 1.12
        saturation *= 1.08
        extra_color.append("unsharp=3:3:0.45")
    elif preset == "vibrant":
        saturation *= 1.35
        contrast *= 1.08
    elif preset == "warm":
        extra_color.append("colorbalance=rs=.08:gs=.02:bs=-.08")
    elif preset == "cool":
        extra_color.append("colorbalance=rs=-.08:gs=.02:bs=.10")
    elif preset == "bw":
        saturation = 0.0
        contrast *= 1.15
    elif preset == "vintage":
        extra_color.append("colorchannelmixer=.393:.769:.189:0:.349:.686:.168:0:.272:.534:.131")
    elif preset == "sharpen":
        extra_color.append("unsharp=5:5:1.0:5:5:0.0")

    pre_ass: List[str] = []
    if abs(brightness) > 0.005 or abs(contrast - 1.0) > 0.005 or abs(saturation - 1.0) > 0.005:
        pre_ass.append(f"eq=brightness={brightness:.2f}:contrast={contrast:.2f}:saturation={saturation:.2f}")
    pre_ass.extend(extra_color)

    post_ass: List[str] = []
    out_dur = clip_duration / max(0.25, speed)
    if abs(speed - 1.0) > 0.01:
        post_ass.append(f"setpts=PTS/{speed:.3f}")
    if fade_in_out and out_dur > 1.2:
        fade_out_start = max(0.4, out_dur - 0.45)
        post_ass.append(f"fade=t=in:st=0:d=0.45,fade=t=out:st={fade_out_start:.2f}:d=0.45")
    return pre_ass, post_ass


def _build_audio_filters(fx: Optional[dict], clip_duration: float) -> List[str]:
    if not fx:
        return []
    speed = float(fx.get("speed", 1.0))
    volume = float(fx.get("volume", 1.0))
    fade_in_out = bool(fx.get("fade_in_out", False))
    af: List[str] = []
    if abs(speed - 1.0) > 0.01:
        af.append(f"atempo={speed:.3f}")
    if abs(volume - 1.0) > 0.01:
        af.append(f"volume={volume:.2f}")
    out_dur = clip_duration / max(0.25, speed)
    if fade_in_out and out_dur > 1.2:
        fade_out_start = max(0.4, out_dur - 0.45)
        af.append(f"afade=t=in:st=0:d=0.45,afade=t=out:st={fade_out_start:.2f}:d=0.45")
    return af


def generate_filmstrip(video_path: str | Path, cache_dir: Path, count: int = 16) -> Path:
    """Fast-seek N frames across a video and stitch into one horizontal JPEG strip for the CapCut timeline."""
    path = Path(video_path)
    if not path.is_file():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    stat = path.stat()
    key = hashlib.sha1(f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{count}".encode("utf-8")).hexdigest()[:16]
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_jpg = cache_dir / f"strip_{key}.jpg"
    if out_jpg.is_file() and out_jpg.stat().st_size > 500:
        return out_jpg

    info = probe_video(path)
    dur = max(0.5, info.duration)
    n = max(2, min(24, count))
    timestamps = [min(max(0.0, dur - 0.15), (dur * (i + 0.5)) / n) for i in range(n)]

    cmd = [FFMPEG_BIN, "-y"]
    filter_parts = []
    hstack_inputs = []
    for i, ts in enumerate(timestamps):
        cmd.extend(["-ss", f"{ts:.3f}", "-i", str(path)])
        filter_parts.append(f"[{i}:v]scale=112:63:force_original_aspect_ratio=increase,crop=112:63,setsar=1[v{i}]")
        hstack_inputs.append(f"[v{i}]")

    filter_complex = ";".join(filter_parts) + ";" + "".join(hstack_inputs) + f"hstack=inputs={n}[out]"
    cmd.extend(["-filter_complex", filter_complex, "-map", "[out]", "-frames:v", "1", "-q:v", "5", str(out_jpg)])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not out_jpg.is_file():
        raise RuntimeError(f"Filmstrip generation failed: {proc.stderr[-300:]}")
    return out_jpg


def generate_waveform_peaks(video_path: str | Path, cache_dir: Path, buckets: int = 180) -> List[float]:
    """Extract downsampled normalized audio peaks [0..1] for CapCut-style waveform display."""
    path = Path(video_path)
    if not path.is_file():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    stat = path.stat()
    key = hashlib.sha1(f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{buckets}".encode("utf-8")).hexdigest()[:16]
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"wave_{key}.json"
    if cache_file.is_file():
        return json.loads(cache_file.read_text(encoding="utf-8"))

    info = probe_video(path)
    if not info.has_audio:
        peaks = [0.05] * buckets
        cache_file.write_text(json.dumps(peaks), encoding="utf-8")
        return peaks

    cmd = [
        FFMPEG_BIN,
        "-v",
        "quiet",
        "-i",
        str(path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "400",
        "-f",
        "s16le",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    raw = proc.stdout or b""
    even_len = len(raw) - (len(raw) % 2)
    if even_len < 4:
        peaks = [0.08] * buckets
        cache_file.write_text(json.dumps(peaks), encoding="utf-8")
        return peaks

    samples = array.array("h")
    samples.frombytes(raw[:even_len])
    total = len(samples)
    chunk = max(1, total // buckets)
    raw_peaks: List[float] = []
    for i in range(buckets):
        start_i = i * chunk
        end_i = total if i == buckets - 1 else min(total, (i + 1) * chunk)
        if start_i >= end_i:
            raw_peaks.append(0.05)
        else:
            mx = max(abs(v) for v in samples[start_i:end_i])
            raw_peaks.append(mx / 32768.0)

    peak_max = max(raw_peaks) or 1.0
    peaks = [round(max(0.06, min(1.0, p / peak_max)), 3) for p in raw_peaks]
    cache_file.write_text(json.dumps(peaks), encoding="utf-8")
    return peaks


def extract_clip_thumbnail(clip_path: Path, timestamp_sec: float, out_jpg: Path) -> Path:
    """Grab a single JPEG frame from a generated short clip."""
    cmd = [
        FFMPEG_BIN,
        "-y",
        "-ss",
        f"{max(0.0, timestamp_sec):.3f}",
        "-i",
        str(clip_path),
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(out_jpg),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not out_jpg.is_file():
        raise RuntimeError(f"Thumbnail extraction failed: {proc.stderr[-300:]}")
    return out_jpg


def _format_overlay_text(raw_text: str, movie_filename: str, segment: ClipSegment) -> str:
    movie_clean = Path(movie_filename).stem.replace("_", " ").strip()
    return (
        raw_text.replace("{part}", str(segment.index))
        .replace("{title}", segment.title or f"Part {segment.index}")
        .replace("{movie}", movie_clean)
    )


def render_clip(
    video_info: VideoInfo,
    segment: ClipSegment,
    output_path: Path,
    temp_dir: Path,
    crop_mode: str,
    quality: str,
    cues: List[TranscriptCue],
    enable_subtitles: bool,
    subtitle_style: str,
    add_part_label: bool,
    part_label_prefix: str,
    fx_config: Optional[dict] = None,
    global_text_cfg: Optional[dict] = None,
    creator_template: str = "standard",
    add_progress_bar: bool = False,
    watermark_text: Optional[str] = None,
    audio_mode: str = "original",
    custom_audio_path: Optional[str] = None,
    original_audio_volume: float = 0.15,
    bgm_mode: str = "none",
    bgm_audio_path: Optional[str] = None,
    bgm_volume: float = 0.20,
    background_media_path: Optional[str] = None,
) -> None:
    """Cut and format a single short clip with FFmpeg."""
    out_w, out_h, preset, crf = _get_quality_settings(quality)
    duration = max(0.5, segment.end - segment.start)

    if crop_mode == "original" and creator_template == "standard":
        play_x = video_info.width - (video_info.width % 2)
        play_y = video_info.height - (video_info.height % 2)
    else:
        play_x, play_y = out_w, out_h

    part_label = None
    if add_part_label:
        prefix = (part_label_prefix or "Part").strip()
        if segment.title and not segment.title.startswith("Part "):
            part_label = f"{prefix} {segment.index} • {segment.title}"
        else:
            part_label = f"{prefix} {segment.index}"

    raw_overlays = list((fx_config or {}).get("text_overlays") or [])
    if not fx_config and global_text_cfg and (global_text_cfg.get("text") or "").strip():
        raw_overlays.append({
            "text": global_text_cfg["text"],
            "start": 0.0,
            "end": duration,
            "position": global_text_cfg.get("position", "bottom"),
            "color": global_text_cfg.get("color", "yellow"),
            "style": global_text_cfg.get("style", "box"),
            "size": global_text_cfg.get("size", "medium"),
            "font_family": global_text_cfg.get("font_family", "Nirmala UI"),
        })

    custom_overlays = [
        {**ov, "text": _format_overlay_text(str(ov.get("text", "")), video_info.filename, segment)}
        for ov in raw_overlays
    ]
    effective_wm = (watermark_text if watermark_text is not None else ((fx_config or {}).get("watermark_text") or "")).strip() or None
    ass_filename = f"sub_{segment.index:04d}_{uuid.uuid4().hex[:6]}.ass"
    ass_path = temp_dir / ass_filename
    has_ass = False
    if enable_subtitles or add_part_label or custom_overlays or effective_wm:
        relevant_cues = cues if enable_subtitles else []
        has_ass = write_clip_ass_file(
            ass_path=ass_path,
            cues=relevant_cues,
            clip_start=segment.start,
            clip_end=segment.end,
            play_res_x=play_x,
            play_res_y=play_y,
            subtitle_style=subtitle_style,
            part_label=part_label,
            custom_overlays=custom_overlays,
            watermark_text=effective_wm,
        )

    pre_fx, post_fx = _build_fx_filters(fx_config, duration)
    audio_fx = _build_audio_filters(fx_config, duration)
    speed_val = float((fx_config or {}).get("speed", 1.0))
    out_dur = max(0.4, duration / max(0.25, speed_val))

    effective_bg = (
        background_media_path
        if background_media_path is not None
        else ((fx_config or {}).get("background_media_path") or "")
    ).strip()
    has_custom_bg = bool(effective_bg and Path(effective_bg).is_file())
    if crop_mode == "original" and creator_template == "standard" and not (crop_mode == "vertical_custom_bg" or has_custom_bg):
        pass  # play_x, play_y already match source video

    cmd = [
        FFMPEG_BIN,
        "-y",
        "-ss",
        f"{segment.start:.3f}",
        "-i",
        video_info.path,
        "-t",
        f"{duration:.3f}",
    ]
    next_idx = 1
    bg_idx: Optional[int] = None
    if has_custom_bg and (crop_mode == "vertical_custom_bg" or creator_template != "standard"):
        bg_ext = Path(effective_bg).suffix.lower()
        bg_dur = duration + 1.0
        if bg_ext in ALLOWED_IMAGE_EXTENSIONS:
            cmd.extend(["-loop", "1", "-t", f"{bg_dur:.3f}", "-i", effective_bg])
        else:
            cmd.extend(["-stream_loop", "-1", "-t", f"{bg_dur:.3f}", "-i", effective_bg])
        bg_idx = next_idx
        next_idx += 1

    # Build base video chain or filter_complex
    fc_parts: List[str] = []
    v_label = "[vbase]"
    bg_label = "[bg]"
    if bg_idx is not None:
        fc_parts.append(
            f"[{bg_idx}:v]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,"
            f"crop={out_w}:{out_h},setsar=1[bg_dev]"
        )
        bg_label = "[bg_dev]"

    if creator_template == "recap_frame":
        inner_w = int(out_w * 0.92)
        inner_w -= inner_w % 2
        inner_h = int(out_h * 0.56)
        inner_h -= inner_h % 2
        if bg_idx is None:
            fc_parts.append(f"color=c=#0d121d:s={out_w}x{out_h}:d={duration + 1.0:.3f}[bg]")
        fc_parts.append(
            f"[0:v]scale={inner_w}:{inner_h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad=iw+8:ih+8:4:4:color=#27344d[fg]"
        )
        fc_parts.append(f"{bg_label}[fg]overlay=(W-w)/2:(H-h)/2:shortest=1,setsar=1[vbase]")
    elif creator_template == "fact_card":
        inner_w = int(out_w * 0.90)
        inner_w -= inner_w % 2
        inner_h = int(out_h * 0.50)
        inner_h -= inner_h % 2
        if bg_idx is None:
            fc_parts.append(f"color=c=#0b1020:s={out_w}x{out_h}:d={duration + 1.0:.3f}[bg]")
        fc_parts.append(
            f"[0:v]scale={inner_w}:{inner_h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            f"pad=iw+10:ih+10:5:5:color=#00d4ff[fg]"
        )
        fc_parts.append(f"{bg_label}[fg]overlay=(W-w)/2:(H-h)*0.40:shortest=1,setsar=1[vbase]")
    elif creator_template == "reaction_split":
        half_h = (out_h // 2) - ((out_h // 2) % 2)
        if bg_idx is None:
            fc_parts.append(f"color=c=#0a0e17:s={out_w}x{out_h}:d={duration + 1.0:.3f}[bg]")
        fc_parts.append(
            f"[0:v]scale={out_w}:{half_h}:force_original_aspect_ratio=decrease:force_divisible_by=2[fg]"
        )
        fc_parts.append(f"{bg_label}[fg]overlay=(W-w)/2:({half_h}-h)/2:shortest=1,setsar=1[vbase]")
    elif crop_mode == "vertical_custom_bg" and bg_idx is not None:
        fc_parts.append(
            f"[0:v]scale={out_w}:{out_h}:force_original_aspect_ratio=decrease:force_divisible_by=2[fg_scaled]"
        )
        fc_parts.append(f"[bg_dev][fg_scaled]overlay=(W-w)/2:(H-h)/2:shortest=1,setsar=1[vbase]")
    elif crop_mode in ("vertical_blur", "vertical_custom_bg"):
        fc_parts.append("[0:v]split=2[bg_src][fg_src]")
        fc_parts.append(
            f"[bg_src]scale=180:320:force_original_aspect_ratio=increase,"
            f"crop=180:320,boxblur=4:2,scale={out_w}:{out_h}:flags=bilinear[bg_blur]"
        )
        fc_parts.append(
            f"[fg_src]scale={out_w}:{out_h}:force_original_aspect_ratio=decrease:force_divisible_by=2[fg_scaled]"
        )
        fc_parts.append("[bg_blur][fg_scaled]overlay=(W-w)/2:(H-h)/2,setsar=1[vbase]")
    else:
        vf_base: List[str] = []
        if crop_mode == "vertical_center":
            src_ratio = video_info.width / max(1, video_info.height)
            if src_ratio > (9.0 / 16.0):
                crop_w = int(video_info.height * 9.0 / 16.0)
                crop_w -= crop_w % 2
                x_off = max(0, (video_info.width - crop_w) // 2)
                vf_base.extend([f"crop={crop_w}:{video_info.height}:{x_off}:0", f"scale={out_w}:{out_h}"])
            else:
                vf_base.extend([f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase", f"crop={out_w}:{out_h}"])
        elif crop_mode == "vertical_smart_face":
            src_ratio = video_info.width / max(1, video_info.height)
            if src_ratio > (9.0 / 16.0):
                crop_w = int(video_info.height * 9.0 / 16.0)
                crop_w -= crop_w % 2
                x_off = detect_smart_face_crop_x(video_info.path, segment.start, segment.end, video_info.width, video_info.height)
                vf_base.extend([f"crop={crop_w}:{video_info.height}:{x_off}:0", f"scale={out_w}:{out_h}"])
            else:
                vf_base.extend([f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase", f"crop={out_w}:{out_h}"])
        else:
            vf_base.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
        vf_base.append("setsar=1")
        fc_parts.append(f"[0:v]{','.join(vf_base)}[vbase]")

    # Apply pre-ASS FX, ASS subtitles/text overlays, and post-ASS speed/fades
    mid_chain = [*pre_fx]
    if has_ass:
        mid_chain.append(f"ass={ass_filename}")
    mid_chain.extend(post_fx)

    if mid_chain:
        fc_parts.append(f"{v_label}{','.join(mid_chain)}[vmid]")
        v_label = "[vmid]"

    if add_progress_bar:
        fc_parts.append(f"color=c=0x00d4ff:s={play_x}x8:d={out_dur:.3f}[pbar]")
        fc_parts.append(f"{v_label}[pbar]overlay=x='-W+(W*t/{out_dur:.3f})':y=H-8:shortest=1[vout]")
    else:
        fc_parts.append(f"{v_label}null[vout]")

    # Resolve audio inputs (Movie Original + Voiceover + Background Music)
    has_voiceover = bool(
        audio_mode in ("replace_audio", "mix_voiceover")
        and custom_audio_path
        and Path(custom_audio_path).is_file()
    )
    resolved_bgm: Optional[Path] = None
    if bgm_mode == "custom" and bgm_audio_path and Path(bgm_audio_path).is_file():
        resolved_bgm = Path(bgm_audio_path)
    elif bgm_mode in ("preset_lofi", "preset_suspense", "preset_upbeat"):
        resolved_bgm = ensure_bgm_preset(bgm_mode)

    keep_orig_audio = video_info.has_audio and audio_mode not in ("mute", "replace_audio")

    mix_labels: List[str] = []

    if keep_orig_audio:
        orig_parts = list(audio_fx)
        if has_voiceover and audio_mode == "mix_voiceover":
            orig_parts.append(f"volume={max(0.0, min(1.0, original_audio_volume)):.2f}")
        elif resolved_bgm is not None and not orig_parts:
            orig_parts.append("volume=1.00")
        if orig_parts:
            fc_parts.append(f"[0:a]{','.join(orig_parts)}[a_orig]")
            mix_labels.append("[a_orig]")
        else:
            mix_labels.append("[0:a]")

    if has_voiceover:
        cmd.extend(["-stream_loop", "-1", "-i", str(custom_audio_path)])
        vo_idx = next_idx
        next_idx += 1
        fc_parts.append(f"[{vo_idx}:a]atrim=0:{out_dur:.3f},asetpts=PTS-STARTPTS[a_vo]")
        mix_labels.append("[a_vo]")

    if resolved_bgm is not None:
        cmd.extend(["-stream_loop", "-1", "-i", str(resolved_bgm)])
        bgm_idx = next_idx
        next_idx += 1
        bvol = max(0.0, min(1.0, bgm_volume))
        fc_parts.append(f"[{bgm_idx}:a]atrim=0:{out_dur:.3f},asetpts=PTS-STARTPTS,volume={bvol:.2f}[a_bgm]")
        mix_labels.append("[a_bgm]")

    map_audio = None
    if len(mix_labels) >= 2:
        fc_parts.append(f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0[aout]")
        map_audio = "[aout]"
    elif len(mix_labels) == 1:
        lbl = mix_labels[0]
        map_audio = "0:a?" if lbl == "[0:a]" else lbl
    elif audio_mode == "mute":
        cmd.extend(["-f", "lavfi", "-t", f"{out_dur:.3f}", "-i", "anullsrc=r=44100:cl=stereo"])
        sil_idx = next_idx
        map_audio = f"{sil_idx}:a"

    cmd.extend(["-filter_complex", ";".join(fc_parts), "-map", "[vout]"])
    if map_audio:
        cmd.extend(["-map", map_audio, "-c:a", "aac", "-b:a", "128k"])
    else:
        cmd.append("-an")

    cmd.extend(
        [
            "-threads",
            "2",
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            crf,
            "-pix_fmt",
            "yuv420p",
            "-t",
            f"{out_dur:.3f}",
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )

    # Run inside temp_dir so relative ass=sub_XXXX.ass needs no Windows drive escaping
    try:
        proc = subprocess.run(cmd, cwd=str(temp_dir), capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg failed on clip #{segment.index}: {proc.stderr[-600:]}")
    finally:
        if has_ass and ass_path.is_file():
            ass_path.unlink(missing_ok=True)


def package_clips_zip(clip_paths: List[Path], zip_path: Path) -> Path:
    """Bundle all generated short clips into a single ZIP archive (instant store for MP4s)."""
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        for path in clip_paths:
            if path.is_file():
                zf.write(path, arcname=path.name)
    return zip_path
