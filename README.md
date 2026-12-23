# Movie Shorts Studio

A free, local desktop & web studio for turning long movies or videos into 9:16 vertical Shorts/Reels/TikToks using **FastAPI**, **FFmpeg**, **OpenCV**, **PySceneDetect**, **NumPy**, and **faster-whisper**.

## Features

- **CapCut-Style Pre-Trim Timeline**: Visual filmstrip + audio waveform scrubbing, `S` split, `Q`/`W` edge trim, `Del` ripple delete, undo, and restore removed segments before cutting.
- **4 Smart Cutting Modes**:
  - **AI Viral Finder (`🔥 AI Viral Finder`)**: Free local Python AI (`NumPy` 1Hz audio climax spikes + `OpenCV` motion & face focus + optional local `faster-whisper` Hindi/English dialogue hook scoring, with optional free Gemini/Groq API boost).
  - **Fixed Seconds**: Split into uniform 30s/45s/58s/90s parts with optional overlap.
  - **Scene Detection**: Natural camera transition cutting via PySceneDetect.
  - **Custom Timestamps**: Manual or bulk-pasted timestamp ranges.
- **9:16 Vertical Framing & Custom Device Background**:
  - Blur Background, Smart Subject/Face Crop, Center Crop, Original, and **9:16 Device Background** (upload or browse any image/looping video from your PC).
- **Creator Templates, Audio Mixer & Mic Recorder**:
  - **Templates**: Standard, Movie Recap / Review Frame, Fact Card, Commentary Split + animated progress bar + `@Handle` watermark.
  - **Voiceover & BGM**: Built-in browser mic voice recorder (`MediaRecorder`), custom voiceover upload/mix, Mute (silent AAC), built-in royalty-free BGM synth presets (`Lo-Fi Chill`, `Suspense`, `Upbeat`), or custom BGM upload.
- **Hindi & English Text Styling + Clip Timeline Studio**:
  - Windows Devanagari (`Nirmala UI`, `Nirmala Text`) + English fonts (`Impact`, `Arial Black`, `Bahnschrift`, `Georgia`, etc.) with 5 ASS styles (`Dark Box`, `Outline`, `Yellow Highlight Banner`, `Neon Glow`, `Red Alert`).
  - Per-clip **Timeline Studio**, **Apply Edit to ALL Clips**, **Further Split/Break** (`Equal Parts`, `Every N Seconds`, `At Playhead`), and free offline Whisper AI subtitles.
- **Bulk ZIP Export & Facebook Page Batch Scheduler**:
  - Download all generated shorts in one ZIP bundle, export Meta Business Suite CSV, or auto-schedule via Facebook Graph API v22.0.
- **Windows Desktop App Installer**:
  - Includes `Install.bat`, `LaunchApp.vbs`, `run_app.py`, and `build_release_zip.py` to install a standalone Desktop shortcut (`%LOCALAPPDATA%\MovieShortsStudio`).

## Quick Start (Windows)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8765
```

Then open `http://127.0.0.1:8765/` in your browser (requires **FFmpeg** installed on `PATH` or bundled under `bin/`).

Alternatively, run `Install.bat` (or extract the release ZIP from `build_release_zip.py`) to install the standalone Windows Desktop app.
