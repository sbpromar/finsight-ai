"""Desktop launcher: starts the FinSight AI server and opens it in a native window."""
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parent
HOST = "127.0.0.1"


def wait_for_server(server: subprocess.Popen, url: str, timeout: int = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError("Сервер FinSight AI завершился до запуска окна.")
        try:
            with urllib.request.urlopen(f"{url}_stcore/health", timeout=2) as resp:
                if resp.status == 200:
                    return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError(f"Сервер не поднялся за {timeout} секунд.")


def main() -> None:
    import webview

    with socket.socket() as reservation:
        reservation.bind((HOST, 0))
        port = reservation.getsockname()[1]
    url = f"http://{HOST}:{port}/"
    server = subprocess.Popen(
        [
            sys.executable, "-m", "streamlit", "run", "app.py",
            "--server.port", str(port),
            "--server.address", HOST,
            "--server.headless", "true",
        ],
        cwd=ROOT,
    )
    try:
        wait_for_server(server, url)
        webview.create_window(
            "FinSight AI",
            url,
            width=1280,
            height=860,
            min_size=(960, 640),
        )
        webview.start()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


if __name__ == "__main__":
    main()
