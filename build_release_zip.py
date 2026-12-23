from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DIST_DIR = BASE_DIR / "dist"
DIST_DIR.mkdir(parents=True, exist_ok=True)

INCLUDE_FILES = [
    "Install.bat",
    "Launch.bat",
    "LaunchApp.vbs",
    "start.bat",
    "Uninstall.bat",
    "README.txt",
    "requirements.txt",
    "run.py",
    "run_app.py",
]

INCLUDE_DIRS = [
    "app",
    "static",
]


def build_zip(include_ffmpeg: bool = False) -> Path:
    zip_name = "MovieShortsStudio_Portable_Full.zip" if include_ffmpeg else "MovieShortsStudio_Setup.zip"
    zip_path = DIST_DIR / zip_name

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        root_prefix = Path("MovieShortsStudio")

        for rel in INCLUDE_FILES:
            src = BASE_DIR / rel
            if src.is_file():
                zf.write(src, arcname=str(root_prefix / rel))

        for dir_name in INCLUDE_DIRS:
            src_dir = BASE_DIR / dir_name
            if not src_dir.is_dir():
                continue
            for item in src_dir.rglob("*"):
                if "__pycache__" in item.parts or item.suffix == ".pyc":
                    continue
                if item.is_file():
                    rel_item = item.relative_to(BASE_DIR)
                    zf.write(item, arcname=str(root_prefix / rel_item))

        if include_ffmpeg:
            for bin_name in ("ffmpeg", "ffprobe"):
                found = shutil.which(bin_name)
                if found and Path(found).is_file():
                    zf.write(found, arcname=str(root_prefix / "bin" / f"{bin_name}.exe"))

    return zip_path


if __name__ == "__main__":
    full = "--with-ffmpeg" in sys.argv
    out = build_zip(include_ffmpeg=full)
    size_mb = out.stat().st_size / (1024 * 1024)
    print(f"Built: {out} ({size_mb:.2f} MB)")
