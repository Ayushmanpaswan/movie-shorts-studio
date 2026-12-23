import json
import socket
import threading
import time
import urllib.request
import webbrowser

import uvicorn


def _is_our_server_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("status") == "ok"
    except Exception:
        return False


def _find_free_port(start_port: int = 8765) -> int:
    for port in range(start_port, start_port + 15):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return start_port


def _open_browser_soon(url: str) -> None:
    time.sleep(1.3)
    webbrowser.open(url)


if __name__ == "__main__":
    default_port = 8765
    if _is_our_server_running(default_port):
        url = f"http://127.0.0.1:{default_port}"
        print(f"Movie Shorts Studio is already running at {url}. Opening browser...")
        webbrowser.open(url)
    else:
        port = _find_free_port(default_port)
        url = f"http://127.0.0.1:{port}"
        print("========================================================")
        print("  Movie Shorts Studio (100% Free & Local)")
        print(f"  Running at: {url}")
        print("  Keep this window open while editing videos.")
        print("========================================================")
        threading.Thread(target=_open_browser_soon, args=(url,), daemon=True).start()
        uvicorn.run("app.main:app", host="127.0.0.1", port=port, reload=False)
