from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "workspace_data"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "app.log"


def _redirect_stdio_for_pythonw() -> None:
    """pythonw.exe has None stdout/stderr; redirect to app.log so uvicorn never crashes."""
    if sys.stdout is None or sys.stderr is None:
        log_handle = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_handle
        if sys.stderr is None:
            sys.stderr = log_handle


def _is_our_server_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("status") == "ok"
    except Exception:
        return False


def _find_free_port(start_port: int = 8765) -> int:
    for port in range(start_port, start_port + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return start_port


def _find_app_browser() -> str | None:
    """Locate Microsoft Edge or Google Chrome for native --app desktop window mode."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return path
    return shutil.which("msedge") or shutil.which("chrome")


def _wait_until_ready(port: int, timeout_sec: float = 20.0) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if _is_our_server_running(port):
            return True
        time.sleep(0.2)
    return False


def _launch_app_window(url: str) -> subprocess.Popen | None:
    browser_exe = _find_app_browser()
    if not browser_exe:
        webbrowser.open(url)
        return None

    profile_dir = LOG_DIR / "app_window_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        browser_exe,
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        "--window-size=1420,900",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    return subprocess.Popen(cmd)


def main() -> None:
    _redirect_stdio_for_pythonw()
    os.chdir(BASE_DIR)

    default_port = 8765
    if _is_our_server_running(default_port):
        url = f"http://127.0.0.1:{default_port}"
        _launch_app_window(url)
        return

    port = _find_free_port(default_port)
    url = f"http://127.0.0.1:{port}"

    config = uvicorn.Config(
        "app.main:app",
        host="127.0.0.1",
        port=port,
        reload=False,
        log_config=None,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    if not _wait_until_ready(port, timeout_sec=20.0):
        print(f"Server failed to start on {url}", file=sys.stderr)
        server.should_exit = True
        return

    proc = _launch_app_window(url)
    if proc is not None:
        proc.wait()
        server.should_exit = True
        thread.join(timeout=5.0)
    else:
        # Fallback if neither Edge nor Chrome was found: keep server alive until closed
        while thread.is_alive():
            time.sleep(1.0)


if __name__ == "__main__":
    main()
