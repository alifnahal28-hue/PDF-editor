"""Desktop & local web launcher for OmniPDF Studio."""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import threading
import time
import webbrowser

from app.server import create_app


def _find_free_port(preferred: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _launch_app_window(url: str) -> None:
    """Open URL in standalone Edge/Chrome --app window if available, else default browser."""
    time.sleep(0.75)
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for exe in candidates:
        if os.path.isfile(exe):
            try:
                subprocess.Popen([exe, f"--app={url}", "--window-size=1440,920"])
                return
            except OSError:
                pass
    webbrowser.open(url)


def main() -> None:
    default_host = os.environ.get("HOST", "127.0.0.1")
    default_port = int(os.environ.get("PORT", "5055"))
    env_no_browser = bool(os.environ.get("PORT") or os.environ.get("OMNIPDF_NO_BROWSER") == "1")

    parser = argparse.ArgumentParser(description="OmniPDF Studio — Full PDF Editor & Watermark Remover")
    parser.add_argument("pdf", nargs="?", default=None, help="Optional PDF file to open on startup")
    parser.add_argument("--host", default=default_host, help="Host address (default: 127.0.0.1 or $HOST)")
    parser.add_argument("--port", type=int, default=default_port, help="Port number (default: 5055 or $PORT)")
    parser.add_argument("--no-browser", action="store_true", default=env_no_browser, help="Start server without launching window")
    args = parser.parse_args()

    port = _find_free_port(args.port)
    url = f"http://{args.host}:{port}"
    app = create_app(initial_pdf_path=args.pdf)

    if not args.no_browser:
        threading.Thread(target=_launch_app_window, args=(url,), daemon=True).start()

    print(f"OmniPDF Studio running at {url}")
    app.run(host=args.host, port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
