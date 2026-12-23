from __future__ import annotations

import json
import math
import subprocess
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import cv2
import numpy as np

from app.config import FFMPEG_BIN, MODELS_DIR
from app.video_engine import (
    ClipSegment,
    VideoInfo,
    compute_kept_intervals,
    format_timestamp,
    probe_video,
)

HOOK_KEYWORDS = {
    # English high-retention hooks & emotional power words
    "secret", "shocking", "wait", "never", "truth", "why", "how", "exposed",
    "twist", "mistake", "nobody", "finally", "crazy", "impossible", "watch",
    "listen", "stopped", "killed", "died", "money", "million", "revenge",
    "escape", "warning", "realized", "happened", "remember", "promise",
    # Hindi & Hinglish power words
    "क्यों", "कैसे", "सच्चाई", "राज़", "राज", "अंत", "धोखा", "कमाल",
    "हैरान", "खतरनाक", "देखो", "सुनो", "रुको", "बदला", "असली", "गलती",
    "kyu", "kaise", "sach", "twist", "dhoka", "inteqam", "dekh", "ruko",
}


@dataclass
class ViralCandidate:
    index: int
    start: float
    end: float
    duration: float
    start_formatted: str
    end_formatted: str
    viral_score: int
    title: str
    reasons: List[str]
    hook_text: str = ""
    audio_score: float = 0.0
    motion_score: float = 0.0
    speech_score: float = 0.0


def _extract_audio_1hz_features(video_path: str, duration: float) -> Tuple[np.ndarray, np.ndarray]:
    """Decode full audio via FFmpeg into 8kHz mono PCM and return 1s (rms, jump_spike) arrays."""
    n_secs = max(1, int(math.ceil(duration)))
    sample_rate = 8000
    cmd = [
        FFMPEG_BIN,
        "-v",
        "quiet",
        "-i",
        video_path,
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "s16le",
        "pipe:1",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0 or not proc.stdout:
        return np.zeros(n_secs, dtype=np.float32), np.zeros(n_secs, dtype=np.float32)

    raw = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    usable = (len(raw) // sample_rate) * sample_rate
    if usable == 0:
        rms_single = float(np.sqrt(np.mean(raw ** 2))) if len(raw) else 0.0
        return np.full(n_secs, rms_single, dtype=np.float32), np.zeros(n_secs, dtype=np.float32)

    frames = raw[:usable].reshape(-1, sample_rate)
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    if len(rms) < n_secs:
        rms = np.pad(rms, (0, n_secs - len(rms)), mode="edge")
    else:
        rms = rms[:n_secs]

    # Sudden excitement / jump above rolling local baseline (6s kernel)
    kernel = min(7, max(3, len(rms)))
    baseline = np.convolve(rms, np.ones(kernel, dtype=np.float32) / kernel, mode="same")
    spikes = np.maximum(0.0, rms - baseline * 1.15)
    return rms, spikes


def _score_visual_window(
    video_path: str,
    start: float,
    end: float,
    yunet=None,
) -> Tuple[float, float]:
    """Sample frames in [start, end] with OpenCV to measure visual motion energy & face focus."""
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return 0.0, 0.0

    motion_vals: List[float] = []
    face_hits = 0
    sampled = 0
    prev_gray = None
    span = max(0.5, end - start)
    num_samples = 5

    try:
        for i in range(num_samples):
            t_sec = start + (span * (i + 0.5) / num_samples)
            cap.set(cv2.CAP_PROP_POS_MSEC, t_sec * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            sampled += 1
            h, w = frame.shape[:2]
            scale = min(1.0, 320.0 / max(1, w))
            small_w = max(48, int(w * scale))
            small_h = max(48, int(h * scale))
            small = cv2.resize(frame, (small_w, small_h)) if scale < 1.0 else frame
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

            if prev_gray is not None and prev_gray.shape == gray.shape:
                diff = cv2.absdiff(prev_gray, gray)
                motion_vals.append(float(np.mean(diff)) / 40.0)
            prev_gray = gray

            if yunet is not None:
                try:
                    yunet.setInputSize((small_w, small_h))
                    _, faces = yunet.detect(small)
                    if faces is not None and len(faces) > 0:
                        face_hits += 1
                except Exception:
                    pass
    finally:
        cap.release()

    motion_score = min(1.0, float(np.mean(motion_vals))) if motion_vals else 0.0
    face_score = (face_hits / max(1, sampled)) if yunet is not None else 0.0
    return motion_score, face_score


def _score_speech_snippet(video_path: str, start: float, end: float, temp_wav: Path, model) -> Tuple[float, str]:
    """Extract clip audio slice and score viral hook density with local faster-whisper."""
    cmd = [
        FFMPEG_BIN,
        "-y",
        "-v",
        "quiet",
        "-ss",
        f"{start:.2f}",
        "-t",
        f"{min(25.0, max(1.0, end - start)):.2f}",
        "-i",
        video_path,
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        str(temp_wav),
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0 or not temp_wav.is_file():
        return 0.0, ""

    segments, _ = model.transcribe(str(temp_wav), vad_filter=True)
    texts = [s.text.strip() for s in segments if s.text.strip()]
    joined = " ".join(texts).strip()
    if not joined:
        return 0.0, ""

    lower = joined.lower()
    words = lower.split()
    hits = sum(1 for kw in HOOK_KEYWORDS if kw in lower)
    q_marks = joined.count("?") + joined.count("!")
    pace = min(1.0, len(words) / max(1.0, (end - start) * 2.2))
    hook_score = min(1.0, 0.35 * pace + 0.25 * min(3, hits) / 3.0 + 0.20 * min(2, q_marks) / 2.0 + 0.20)
    snippet = joined[:110] + ("..." if len(joined) > 110 else "")
    return hook_score, snippet


def _optional_llm_rerank(
    candidates: List[ViralCandidate],
    ai_provider: str,
    api_key: Optional[str],
) -> List[ViralCandidate]:
    """Optional free-tier Gemini / Groq LLM re-ranking & catchy title naming."""
    key = (api_key or "").strip()
    if not key or ai_provider == "local_free" or not candidates:
        return candidates

    summary_rows = [
        {
            "id": i,
            "start": c.start_formatted,
            "end": c.end_formatted,
            "local_score": c.viral_score,
            "audio": round(c.audio_score, 2),
            "motion": round(c.motion_score, 2),
            "hook_text": c.hook_text,
        }
        for i, c in enumerate(candidates[:15])
    ]
    prompt = (
        "You are a viral Reels/Shorts editor. Pick and rank the best candidates by viral potential. "
        "Return ONLY valid JSON array of objects: [{\"id\": int, \"title\": string (max 45 chars), \"score\": int 1-100}]. "
        f"Candidates: {json.dumps(summary_rows, ensure_ascii=False)}"
    )

    try:
        raw_text = ""
        if ai_provider == "gemini_free":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={key}"
            body = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
        elif ai_provider == "groq_free":
            url = "https://api.groq.com/openai/v1/chat/completions"
            body = json.dumps({
                "model": "llama-3.1-8b-instant",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
            }).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw_text = data["choices"][0]["message"]["content"]

        if "```" in raw_text:
            raw_text = raw_text.split("```")[1]
            if raw_text.startswith("json"):
                raw_text = raw_text[4:]
        parsed = json.loads(raw_text.strip())
        if isinstance(parsed, list):
            by_id = {item["id"]: item for item in parsed if isinstance(item, dict) and "id" in item}
            for i, cand in enumerate(candidates):
                if i in by_id:
                    item = by_id[i]
                    if item.get("title"):
                        cand.title = str(item["title"])[:45]
                    if isinstance(item.get("score"), (int, float)):
                        cand.viral_score = max(1, min(100, int(round(0.5 * cand.viral_score + 0.5 * item["score"]))))
                    if "AI Hook Boost" not in cand.reasons:
                        cand.reasons.append("AI Hook Boost")
            candidates.sort(key=lambda c: c.viral_score, reverse=True)
    except Exception:
        # Never fail job/scan on external network/free-tier quota hiccups; keep local Python AI results
        pass

    return candidates


def scan_viral_segments(
    video_path: str,
    target_duration: float = 40.0,
    max_clips: int = 6,
    keep_intervals: Optional[list] = None,
    start_at: Optional[str] = None,
    end_at: Optional[str] = None,
    exclude_ranges: Optional[list] = None,
    analyze_speech: bool = False,
    ai_provider: str = "local_free",
    api_key: Optional[str] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    status_cb: Optional[Callable[[str], None]] = None,
    temp_dir: Optional[Path] = None,
) -> List[ViralCandidate]:
    """Find top viral moments in a long video using local NumPy audio spikes + OpenCV motion + optional Whisper."""
    info: VideoInfo = probe_video(video_path)
    kept = compute_kept_intervals(info.duration, start_at, end_at, exclude_ranges, keep_intervals)

    if status_cb:
        status_cb("Analyzing audio peaks & dramatic moments...")

    rms_1hz, spikes_1hz = (
        _extract_audio_1hz_features(info.path, info.duration)
        if info.has_audio
        else (np.zeros(max(1, int(info.duration))), np.zeros(max(1, int(info.duration))))
    )
    max_rms = float(np.percentile(rms_1hz, 97)) if np.any(rms_1hz > 0) else 1.0
    max_rms = max(1e-5, max_rms)
    max_spike = float(np.percentile(spikes_1hz, 97)) if np.any(spikes_1hz > 0) else 1.0
    max_spike = max(1e-5, max_spike)

    # Generate sliding windows across kept intervals
    raw_windows: List[Tuple[float, float, float]] = []
    win_len = max(4.0, float(target_duration))
    step = max(2.5, win_len * 0.45)

    for iv_s, iv_e in kept:
        iv_span = iv_e - iv_s
        if iv_span < 2.0:
            continue
        if iv_span <= win_len + 1.0:
            w_s, w_e = iv_s, iv_e
            s_i = max(0, int(math.floor(w_s)))
            e_i = min(len(rms_1hz), max(s_i + 1, int(math.ceil(w_e))))
            a_score = float(0.6 * np.mean(rms_1hz[s_i:e_i]) / max_rms + 0.4 * np.max(spikes_1hz[s_i:e_i]) / max_spike)
            raw_windows.append((w_s, w_e, min(1.0, a_score)))
            continue

        cur = iv_s
        while cur < iv_e - 2.0:
            w_e = min(iv_e, cur + win_len)
            if w_e - cur < max(3.0, win_len * 0.45):
                break
            s_i = max(0, int(math.floor(cur)))
            e_i = min(len(rms_1hz), max(s_i + 1, int(math.ceil(w_e))))
            mean_rms = float(np.mean(rms_1hz[s_i:e_i])) / max_rms
            peak_spike = float(np.percentile(spikes_1hz[s_i:e_i], 90)) / max_spike
            a_score = min(1.0, 0.55 * mean_rms + 0.45 * peak_spike)
            raw_windows.append((round(cur, 2), round(w_e, 2), a_score))
            if w_e >= iv_e:
                break
            cur += step

    if not raw_windows:
        return []

    # Pre-select top windows by audio + uniform samples across timeline so visual scan stays fast
    pre_limit = min(len(raw_windows), max(14, max_clips * 4))
    by_audio = sorted(range(len(raw_windows)), key=lambda idx: raw_windows[idx][2], reverse=True)[:pre_limit]
    even_stride = max(1, len(raw_windows) // max(1, min(8, len(raw_windows))))
    even_picks = list(range(0, len(raw_windows), even_stride))
    candidate_indices = sorted(set(by_audio) | set(even_picks))

    yunet = None
    yunet_path = Path(__file__).resolve().parent.parent / "assets" / "face_detection_yunet_2023mar.onnx"
    if yunet_path.is_file() and hasattr(cv2, "FaceDetectorYN_create"):
        try:
            yunet = cv2.FaceDetectorYN_create(str(yunet_path), "", (320, 320), 0.6, 0.3, 5000)
        except Exception:
            yunet = None

    if status_cb:
        status_cb(f"Scanning {len(candidate_indices)} candidate moments with OpenCV motion AI...")

    scored: List[ViralCandidate] = []
    for idx in candidate_indices:
        if cancel_check and cancel_check():
            return []
        w_s, w_e, a_score = raw_windows[idx]
        motion_score, face_score = _score_visual_window(info.path, w_s, w_e, yunet=yunet)

        if info.has_audio:
            base_score = 0.52 * a_score + 0.33 * motion_score + 0.15 * face_score
        else:
            base_score = 0.72 * motion_score + 0.28 * face_score

        reasons: List[str] = []
        if a_score >= 0.55:
            reasons.append("Audio Climax")
        if motion_score >= 0.35:
            reasons.append("High Action")
        if face_score >= 0.40:
            reasons.append("Face Focus")
        if not reasons:
            reasons.append("Steady Scene")

        # Map composite [0..1] onto intuitive 55..98 viral score
        viral_int = max(45, min(99, int(round(50 + base_score * 49))))
        scored.append(
            ViralCandidate(
                index=len(scored) + 1,
                start=w_s,
                end=w_e,
                duration=round(w_e - w_s, 2),
                start_formatted=format_timestamp(w_s),
                end_formatted=format_timestamp(w_e),
                viral_score=viral_int,
                title=f"Viral Moment • {' + '.join(reasons[:2])}",
                reasons=reasons,
                audio_score=round(a_score, 3),
                motion_score=round(motion_score, 3),
            )
        )

    # Sort descending & run Non-Maximum Suppression to keep distinct non-overlapping highlights
    scored.sort(key=lambda c: c.viral_score, reverse=True)
    picked: List[ViralCandidate] = []
    for cand in scored:
        overlaps = False
        for kept_c in picked:
            inter = max(0.0, min(cand.end, kept_c.end) - max(cand.start, kept_c.start))
            if inter > min(cand.duration, kept_c.duration) * 0.20:
                overlaps = True
                break
        if not overlaps:
            picked.append(cand)
        if len(picked) >= max_clips:
            break

    # Optional local faster-whisper speech hook analysis on the picked top clips
    if analyze_speech and info.has_audio and picked:
        if status_cb:
            status_cb("Scoring dialogue hooks with free local Whisper AI...")
        try:
            from faster_whisper import WhisperModel
            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            model = WhisperModel("tiny", device="cpu", compute_type="int8", download_root=str(MODELS_DIR))
            tmp_dir = temp_dir or (MODELS_DIR / "_viral_tmp")
            tmp_dir.mkdir(parents=True, exist_ok=True)
            tmp_wav = tmp_dir / "viral_probe.wav"
            try:
                for cand in picked:
                    if cancel_check and cancel_check():
                        break
                    s_score, snippet = _score_speech_snippet(info.path, cand.start, cand.end, tmp_wav, model)
                    cand.speech_score = round(s_score, 3)
                    cand.hook_text = snippet
                    if s_score >= 0.45:
                        cand.viral_score = min(99, cand.viral_score + int(round(s_score * 8)))
                        if "Strong Hook" not in cand.reasons:
                            cand.reasons.append("Strong Hook")
            finally:
                tmp_wav.unlink(missing_ok=True)
            picked.sort(key=lambda c: c.viral_score, reverse=True)
        except Exception:
            pass

    picked = _optional_llm_rerank(picked, ai_provider=ai_provider, api_key=api_key)

    for i, cand in enumerate(picked, start=1):
        cand.index = i
    return picked


def viral_candidates_to_segments(candidates: List[ViralCandidate]) -> List[ClipSegment]:
    return [
        ClipSegment(
            index=i,
            start=c.start,
            end=c.end,
            title=c.title[:48],
        )
        for i, c in enumerate(candidates, start=1)
    ]


def viral_candidates_to_dicts(candidates: List[ViralCandidate]) -> List[dict]:
    return [asdict(c) for c in candidates]
