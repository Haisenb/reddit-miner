"""Entry point of the installed Windows program, "Reddit Miner.exe" (see packaging/reddit-miner.spec).

It has no console window. Starting it runs the web UI in the background, opens it in the
browser and puts an icon in the notification area (by the clock) with Open, Open data folder
and Quit. Starting it again while it runs just opens the browser again.

Output that would have gone to a console goes to <data folder>/reddit-miner.log. Errors at
start-up are shown in a message box. The command line tool is reddit-miner-cli.exe next to it.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

TITLE = "Reddit Miner"
MB_ICONERROR, MB_ICONINFO, MB_YESNO, MB_ICONQUESTION, IDYES = 0x10, 0x40, 0x04, 0x20, 6
MB_ON_TOP = 0x10000 | 0x40000      # MB_SETFOREGROUND | MB_TOPMOST: never hidden behind windows
LOG_LIMIT = 2 * 1024 * 1024   # start a fresh log file past 2 MB


def message(text: str, flags: int = MB_ICONINFO) -> int:
    return ctypes.windll.user32.MessageBoxW(None, text, TITLE, flags | MB_ON_TOP)


def resource(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    return base / name


def open_log(home: Path):
    """Send print() and logging output to a file, since a windowed program has no console."""
    home.mkdir(parents=True, exist_ok=True)
    path = home / "reddit-miner.log"
    try:
        if path.stat().st_size > LOG_LIMIT:
            path.replace(path.with_suffix(".log.old"))
    except OSError:
        pass
    log = open(path, "a", encoding="utf-8", buffering=1, errors="replace")
    sys.stdout = sys.stderr = log
    print(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} Reddit Miner starting ---")
    return log


def active_jobs(home: Path) -> int:
    from reddit_miner import db
    from reddit_miner.config import load_config
    try:
        conn = db.connect(load_config(home).db_path)
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
        finally:
            conn.close()
    except Exception:   # noqa: BLE001 - only used to decide whether to ask before quitting
        return 0


def serves_folder(url: str, home: Path) -> bool:
    """True when a Reddit Miner at this address is using this data folder."""
    import httpx
    if not url.startswith("http://"):
        return False
    try:
        info = httpx.get(f"{url}/api/health", timeout=1.5).json()
    except (httpx.HTTPError, ValueError):
        return False
    return (info.get("app") == "reddit-miner"
            and Path(info.get("data_folder", "")).resolve() == home.resolve())


def run() -> None:
    import uvicorn
    from PIL import Image
    import pystray

    from reddit_miner.config import home_dir
    from reddit_miner.server import (DEFAULT_PORT, HOST, AlreadyRunning, DataFolderLock,
                                     choose_port, create_app, open_folder)

    home = home_dir()
    open_log(home)

    if serves_folder(f"http://{HOST}:{DEFAULT_PORT}", home):   # already running: show it again
        webbrowser.open(f"http://{HOST}:{DEFAULT_PORT}")
        return
    port = choose_port(DEFAULT_PORT)
    url = f"http://{HOST}:{port}"
    try:
        lock = DataFolderLock(home, url)
    except AlreadyRunning as exc:
        other = (home / "reddit_miner.lock").read_text(encoding="utf-8", errors="ignore").strip()
        if serves_folder(other, home):
            webbrowser.open(other)
        else:
            message(str(exc), MB_ICONERROR)
        return

    server = uvicorn.Server(uvicorn.Config(create_app(home, lock=lock), host=HOST, port=port,
                                           log_level="warning", log_config=None))
    serving = threading.Thread(target=server.run, name="reddit-miner-server", daemon=True)
    serving.start()
    for _ in range(300):              # wait up to 30 s for the server to accept connections
        if server.started or not serving.is_alive():
            break
        time.sleep(0.1)
    if not server.started:
        lock.release()
        message("Reddit Miner could not start its local server.\n\nDetails are in\n"
                f"{home / 'reddit-miner.log'}", MB_ICONERROR)
        return
    print(f"Running at {url} (data folder: {home})")
    webbrowser.open(url)

    def on_open(icon, item):
        webbrowser.open(url)

    def on_folder(icon, item):
        open_folder(home)

    def on_quit(icon, item):
        busy = active_jobs(home)
        if busy and message(
                f"{busy} job{'s are' if busy > 1 else ' is'} still running or waiting. "
                "Quit anyway?\n\nUnfinished jobs show as paused next time and can be resumed.",
                MB_YESNO | MB_ICONQUESTION) != IDYES:
            return
        icon.stop()

    icon = pystray.Icon(
        "reddit-miner", Image.open(resource("reddit-miner.ico")), f"{TITLE} - {url}",
        menu=pystray.Menu(
            pystray.MenuItem("Open Reddit Miner", on_open, default=True),
            pystray.MenuItem("Open data folder", on_folder),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", on_quit)))

    def on_ready(icon):
        icon.visible = True
        icon.notify("Reddit Miner is running. Its icon is here by the clock: "
                    "click it to open, right-click to quit.", TITLE)

    icon.run(setup=on_ready)          # blocks until Quit
    print("Quitting")
    server.should_exit = True
    serving.join(15)
    lock.release()


def main() -> None:
    if len(sys.argv) > 1:
        message("This is the desktop program; it takes no arguments.\n\n"
                "For the command line tool use reddit-miner-cli.exe in the same folder, "
                "for example:\n  reddit-miner-cli.exe stats r/Bookkeeping")
        return
    try:
        run()
    except Exception:   # noqa: BLE001 - show any start-up failure instead of vanishing
        details = traceback.format_exc()
        print(details)
        message("Reddit Miner stopped because of an error:\n\n" + details[-1500:], MB_ICONERROR)
    finally:
        if sys.stdout:
            sys.stdout.flush()
    os._exit(0)   # don't wait on leftover background threads


if __name__ == "__main__":
    main()
