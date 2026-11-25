"""Screenshots of the four thread-mode steps, light and dark (not a test; run it by hand).

    python tests/ui/take_thread_screenshots.py --home <data folder> --post <post id>
        --out docs/screenshots/thread [--analysis N]

Starts the real app on the data folder (it must not be open in another reddit-miner) and
shows the post's newest analysis (or --analysis N). Each picture is checked for stray debug
text such as "undefined" or "null".
"""

from __future__ import annotations

import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

from take_screenshots import STRAY, start_app

STEPS = {"1-fetch": "1. Fetch the post", "2-scan": "2. Scan", "3-run": "3. Run",
         "4-report": "4. Report"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--post", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--analysis", type=int, default=None)
    parser.add_argument("--channel", default="msedge")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    base, live, thread = start_app(args.home)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel=args.channel or None, headless=True)
            for theme in ("light", "dark"):
                context = browser.new_context(viewport={"width": 1440, "height": 1000},
                                              device_scale_factor=1)
                context.add_init_script(
                    f"localStorage.setItem('rm-theme', '{theme}');")
                page = context.new_page()
                page.goto(f"{base}/#/thread?post={args.post}")
                page.get_by_role("heading", name="4. Report").wait_for(timeout=20000)
                if args.analysis:
                    page.get_by_role("button", name=f"Show {args.analysis}").click()
                    page.get_by_role("heading", name="4. Report").wait_for(timeout=20000)
                page.get_by_role("button", name="Show the scan and the options").click()
                page.get_by_test_id("answer-summary").wait_for(timeout=20000)
                page.wait_for_timeout(800)              # images and lazy content
                text = page.inner_text("body")
                found = STRAY.search(text)
                if found:
                    raise SystemExit(f"stray debug text on the page: {found.group(0)!r}")
                for name, heading in STEPS.items():
                    page.get_by_role("heading", name=heading, exact=True).evaluate(
                        "h => { h.scrollIntoView(); document.querySelector('#main')"
                        ".scrollTop -= 24; }")
                    page.wait_for_timeout(300)
                    path = args.out / f"5-{name}-{theme}.png"
                    page.screenshot(path=str(path))
                    print(path)
                context.close()
            browser.close()
    finally:
        live.should_exit = True
        thread.join(5)


if __name__ == "__main__":
    main()
