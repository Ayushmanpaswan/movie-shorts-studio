from pathlib import Path
import os
import shutil

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "workspace_data"
UPLOADS_DIR = DATA_DIR / "uploads"
JOBS_DIR = DATA_DIR / "jobs"
MODELS_DIR = DATA_DIR / "whisper_models"
BGM_DIR = DATA_DIR / "bgm_presets"

for directory in (DATA_DIR, UPLOADS_DIR, JOBS_DIR, MODELS_DIR, BGM_DIR):
    directory.mkdir(parents=True, exist_ok=True)


def _resolve_binary(name: str) -> str:
    local_bin = BASE_DIR / "bin" / f"{name}.exe"
    if local_bin.is_file():
        return str(local_bin)

    found = shutil.which(name)
    if found:
        return found

    # Fallback: check WinGet package folder in case user installed FFmpeg without restarting shell
    winget_root = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    if winget_root.is_dir():
        for exe in winget_root.rglob(f"{name}.exe"):
            return str(exe)

    return name


FFMPEG_BIN = _resolve_binary("ffmpeg")
FFPROBE_BIN = _resolve_binary("ffprobe")

ALLOWED_VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".flv", ".wmv", ".ts", ".3gp", ".mpeg", ".mpg", ".vob", ".mts"
}
ALLOWED_IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".bmp"
}
ALLOWED_BACKGROUND_EXTENSIONS = ALLOWED_IMAGE_EXTENSIONS | ALLOWED_VIDEO_EXTENSIONS
ALLOWED_AUDIO_EXTENSIONS = {
    ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus", ".webm"
}
