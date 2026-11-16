"""Capture screenshots of every screen for review (not a test; run it by hand).

    python tests/ui/take_screenshots.py --home . --out docs/screenshots [--live-run Bookkeeping]

Starts the real app on the given data folder. With --live-run it also starts a real download
through the interface (last 30 days), pauses and resumes it, and waits for it to finish, so
the pictures show real data from the live archive. Without it, the existing data is shown.
"""

from __future__ import annotations

import argparse
import re
import socket
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

from reddit_miner import server as server_module

STRAY = re.compile(r"\b(undefined|NaN|null)\b|\[object ")


def start_app(home: Path) -> tuple[str, uvicorn.Server, threading.Thread]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    live = uvicorn.Server(uvicorn.Config(server_module.create_app(home), host="127.0.0.1",
                                         port=port, log_level="error"))
    thread = threading.Thread(target=live.run, daemon=True)
    thread.start()
    while not live.started:
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", live, thread


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path, default=Path("docs/screenshots"))
    parser.add_argument("--live-run", default="", help="subreddit to download for real")
    parser.add_argument("--project", default="bookkeeping",
                        help="the project shown in the pictures")
    parser.add_argument("--estimate", default="Bookkeeping",
                        help="subreddit used for the New project estimate picture")
    parser.add_argument("--also-export", default="",
                        help="a second (large) project whose Export screen is captured too")
    parser.add_argument("--channel", default="msedge")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel or None, headless=True)

        def new_page(url: str):
            context = browser.new_context(viewport={"width": 1440, "height": 900},
                                          device_scale_factor=1)
            context.grant_permissions(["clipboard-read", "clipboard-write"], origin=url)
            context.set_default_timeout(20000)
            page = context.new_page()
            page.on("pageerror", lambda exc: problems.append(f"JavaScript error: {exc}"))
            page.goto(url)
            return page

        def shot(page, name: str, check_booleans: bool = True) -> None:
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(350)
            text = page.locator("body").inner_text()
            found = STRAY.search(text)
            if found:
                problems.append(f"{name}: stray text {found.group(0)!r}")
            if check_booleans and re.search(r"\b(true|false)\b", text):
                problems.append(f"{name}: stray boolean text")
            overflow = page.evaluate(
                "() => document.documentElement.scrollWidth > window.innerWidth + 1")
            if overflow:
                problems.append(f"{name}: page is wider than the window (horizontal scroll)")
            page.screenshot(path=str(args.out / f"{name}.png"), full_page=False)
            print(f"saved {name}.png", flush=True)

        def go(page, base: str, route: str) -> None:
            page.goto(f"{base}#/{route}")
            expect(page.get_by_role("heading", level=1)).to_be_visible()

        # ---- empty states, on a brand-new data folder ----------------------------------------
        with tempfile.TemporaryDirectory() as empty_home:
            url, live, thread = start_app(Path(empty_home))
            page = new_page(url)
            for route in ("projects", "run", "threads", "export"):
                go(page, url, route)
                shot(page, f"empty-{route}")
            page.context.close()
            live.should_exit = True
            thread.join(10)

        # ---- real data -----------------------------------------------------------------------
        url, live, thread = start_app(args.home.resolve())
        page = new_page(url)

        page.evaluate("(name) => window.localStorage.setItem('rm-project', name)",
                      (args.live_run or args.project).lower())
        page.reload()
        go(page, url, "projects")
        page.get_by_label("Subreddit").fill(args.live_run or args.estimate)
        page.get_by_text("Last 30 days", exact=True).click()
        page.get_by_role("button", name="Estimate").click()
        expect(page.get_by_test_id("estimate")).to_be_visible(timeout=240000)
        shot(page, "01-projects-new-with-estimate")
        if args.live_run:
            page.get_by_role("button", name="Start").click()
            status = page.get_by_test_id("job-status")
            expect(status).to_have_text("Running", timeout=240000)
            expect(page.get_by_test_id("job-step")).to_have_text("Downloading comments",
                                                                 timeout=300000)
            page.wait_for_timeout(25000)
            page.get_by_role("button", name=re.compile("Show log")).click()
            shot(page, "02-run-in-progress")
            page.get_by_role("button", name="Pause").click()
            expect(status).to_have_text("Paused", timeout=120000)
            shot(page, "03-run-paused")
            page.reload()
            expect(page.get_by_test_id("job-status")).to_have_text("Paused")
            page.get_by_role("button", name="Resume").click()
            expect(page.get_by_test_id("job-status")).to_have_text("Running", timeout=120000)
            print("resumed; waiting for the download to finish", flush=True)
            expect(page.get_by_test_id("job-status")).to_have_text("Finished", timeout=1200000)

        go(page, url, "projects")
        shot(page, "04-projects-list")
        go(page, url, "run")
        expect(page.get_by_test_id("removed-share")).to_be_visible()
        shot(page, "05-run-finished")
        page.get_by_test_id("removed-share").scroll_into_view_if_needed()
        shot(page, "06-run-coverage-and-removed-share")

        go(page, url, "threads")
        expect(page.locator("tbody tr").first).to_be_visible()
        shot(page, "07-threads-table", check_booleans=False)
        page.get_by_label("Search text").fill("payroll")
        page.get_by_label("Signal type").select_option("workaround")
        page.wait_for_timeout(600)
        rows = page.locator("tbody tr")
        rows.nth(0).get_by_role("checkbox").check()
        rows.nth(1).get_by_role("checkbox").check()
        rows.nth(0).get_by_role("button").click()
        expect(page.get_by_test_id("reader").locator("mark").first).to_be_visible()
        shot(page, "08-threads-search-filter-reader", check_booleans=False)

        go(page, url, "signals")
        expect(page.get_by_label("Complaint")).to_be_visible()
        page.get_by_role("button", name="Test sample").click()
        expect(page.get_by_test_id("signals-result")).to_be_visible()
        shot(page, "09-signals")
        page.get_by_test_id("signals-result").scroll_into_view_if_needed()
        shot(page, "10-signals-test-on-a-sample")

        go(page, url, "export")
        page.get_by_role("button", name="Export all").click()
        expect(page.get_by_text("Exported", exact=True)).to_have_count(6, timeout=120000)
        page.wait_for_timeout(4200)          # let the "exported" toast go away
        shot(page, "11-export")
        page.get_by_test_id("copy-next").click()
        expect(page.get_by_test_id("copy-next")).to_contain_text("Copy chunk 2 of")
        copied = page.evaluate("() => navigator.clipboard.readText()")
        print(f"clipboard holds {len(copied):,} characters; starts with: {copied[:60]!r}",
              flush=True)
        page.get_by_test_id("copy-next").scroll_into_view_if_needed()
        shot(page, "12-export-copy-for-llm")
        page.wait_for_timeout(4200)          # let the "copied" toast go away

        if args.also_export:
            page.evaluate("(name) => window.localStorage.setItem('rm-project', name)",
                          args.also_export.lower())
            page.reload()
            go(page, url, "export")
            expect(page.get_by_test_id("export-preview")).to_contain_text("Total tokens",
                                                                          timeout=60000)
            shot(page, "20-export-large-project-compact-on")
            page.get_by_label("Compact").uncheck()
            expect(page.get_by_test_id("export-preview")).to_contain_text("That is a lot",
                                                                          timeout=60000)
            page.get_by_test_id("export-preview").scroll_into_view_if_needed()
            shot(page, "21-export-large-project-compact-off")
            page.get_by_label("Compact").check()
            page.evaluate("(name) => window.localStorage.setItem('rm-project', name)",
                          (args.live_run or args.project).lower())
            page.reload()

        go(page, url, "settings")
        expect(page.get_by_label("Requests per second")).to_be_visible()
        shot(page, "13-settings")
        page.get_by_role("button", name="Regenerate salt").click()
        expect(page.get_by_role("heading", name="Regenerate the salt?")).to_be_visible()
        shot(page, "14-settings-salt-warning")
        page.get_by_role("button", name="Cancel", exact=True).click()

        page.get_by_role("button", name="Dark theme").click()
        shot(page, "15-settings-dark")
        go(page, url, "threads")
        expect(page.locator("tbody tr").first).to_be_visible()
        rows = page.locator("tbody tr")
        rows.nth(0).get_by_role("button").click()
        expect(page.get_by_test_id("reader").get_by_role("heading", level=2)).to_be_visible()
        shot(page, "16-threads-dark", check_booleans=False)
        go(page, url, "run")
        expect(page.get_by_test_id("removed-share")).to_be_visible()
        shot(page, "17-run-dark")
        page.get_by_role("button", name="Light theme").click()

        page.set_viewport_size({"width": 1024, "height": 768})      # a small laptop window
        go(page, url, "projects")
        shot(page, "18-projects-small-window")
        go(page, url, "threads")
        expect(page.locator("tbody tr").first).to_be_visible()
        shot(page, "19-threads-small-window", check_booleans=False)

        page.context.close()
        live.should_exit = True
        thread.join(15)
        browser.close()

    print("\nPROBLEMS:" if problems else "\nNo stray text, JavaScript errors or overflow found.")
    for problem in problems:
        print(" -", problem)


if __name__ == "__main__":
    main()
