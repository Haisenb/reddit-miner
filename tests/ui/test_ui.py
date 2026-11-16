"""Browser tests of the web UI (Playwright). The Arctic Shift API is the in-process fake.

Uses an installed Edge by default, so no browser download is needed. Set RM_BROWSER_CHANNEL
to "chrome", or to "" for the Chromium that Playwright can download. Skipped when Playwright
is not installed or the frontend has not been built.
"""

from __future__ import annotations

import os
import re
import socket
import threading
import time

import pytest

pytest.importorskip("playwright")
import uvicorn  # noqa: E402
from playwright.sync_api import Error as PlaywrightError  # noqa: E402
from playwright.sync_api import expect, sync_playwright  # noqa: E402

from reddit_miner import db, server as server_module  # noqa: E402

pytestmark = pytest.mark.skipif(not (server_module.WEB_DIR / "index.html").is_file(),
                                reason="frontend not built (npm run build in frontend/)")

STRAY = re.compile(r"\b(undefined|NaN|null)\b|\[object ")
FROZEN_NOW = "2026-11-16T13:20:00Z"


@pytest.fixture(scope="session")
def browser():
    channel = os.environ.get("RM_BROWSER_CHANNEL", "msedge")
    with sync_playwright() as p:
        try:
            instance = p.chromium.launch(channel=channel or None, headless=True)
        except PlaywrightError as exc:
            pytest.skip(f"no browser available for the UI tests: {exc}")
        yield instance
        instance.close()


@pytest.fixture
def app_url(home, server):
    """The real FastAPI app on a free local port, talking to the fake archive."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    config = uvicorn.Config(server_module.create_app(home), host="127.0.0.1", port=port,
                            log_level="error")
    live = uvicorn.Server(config)
    thread = threading.Thread(target=live.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not live.started and time.time() < deadline:
        time.sleep(0.05)
    assert live.started, "the UI server did not start"
    yield f"http://127.0.0.1:{port}"
    live.should_exit = True
    thread.join(10)


@pytest.fixture
def page(browser, app_url):
    context = browser.new_context(viewport={"width": 1360, "height": 900})
    context.set_default_timeout(15000)
    tab = context.new_page()
    errors: list[str] = []
    tab.on("pageerror", lambda exc: errors.append(str(exc)))
    tab.goto(app_url)
    yield tab
    context.close()
    assert errors == [], f"JavaScript errors in the page: {errors}"


def fill_new_project(page, since="2026-10-10", until="2026-10-12"):
    page.get_by_label("Subreddit").fill("r/Bookkeeping")
    page.get_by_text("Custom range", exact=True).click()
    page.get_by_label("From", exact=True).fill(since)
    page.get_by_label("To (optional)").fill(until)


def test_start_a_job_and_read_the_threads(page, home):
    expect(page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="No projects yet")).to_be_visible()   # empty state
    fill_new_project(page)
    expect(page.get_by_test_id("range-preview")).to_have_text("10 Oct 2026 to 13 Oct 2026 (UTC)")
    page.get_by_role("button", name="Estimate").click()
    estimate = page.get_by_test_id("estimate")
    expect(estimate).to_contain_text("30")
    expect(estimate).to_contain_text("154")
    page.get_by_role("button", name="Start").click()

    expect(page.get_by_role("heading", name="Run: r/bookkeeping")).to_be_visible()
    expect(page.get_by_test_id("job-status")).to_have_text("Finished")
    expect(page.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "100")
    expect(page.get_by_text("Posts stored", exact=True).locator("..")).to_contain_text("30")
    expect(page.get_by_text("Comments stored", exact=True).locator("..")).to_contain_text("138")
    expect(page.locator("[data-low]")).to_have_count(3)                 # coverage: one bar per day
    expect(page.get_by_test_id("removed-share")).to_contain_text("25 of 30 posts (83.3%)")
    expect(page.get_by_test_id("removed-share")).to_contain_text("removed by moderators")
    page.get_by_role("button", name=re.compile("Show log")).click()
    expect(page.locator("#run-log")).to_contain_text("Finished")

    page.get_by_role("link", name="Threads").click()
    expect(page.get_by_test_id("thread-count")).to_contain_text("threads")
    first = page.locator("tbody tr").first
    first.get_by_role("button").click()
    reader = page.get_by_test_id("reader")
    expect(reader.get_by_role("heading", level=2)).to_be_visible()
    expect(reader.locator("mark").first).to_be_visible()                # matched phrases marked
    first.get_by_role("checkbox").check()
    expect(page.get_by_test_id("pack-count")).to_have_text("Research pack: 1 thread")
    page.get_by_label("Search text").fill("payroll")
    expect(page.get_by_test_id("thread-count")).to_have_text(re.compile(r"^\d+ threads?$"))
    conn = db.connect(home / "reddit_miner.db")
    assert conn.execute("SELECT COUNT(*) FROM pack_items").fetchone()[0] == 1


def test_pause_resume_and_reload_keep_the_job(page, server, home):
    server.gate, server.gate_after = threading.Event(), 12            # hold it mid-download
    fill_new_project(page)
    page.get_by_role("button", name="Start").click()
    status = page.get_by_test_id("job-status")
    expect(status).to_have_text("Running")
    deadline = time.time() + 15
    while len(server.requests) < 12 and time.time() < deadline:
        time.sleep(0.05)
    page.get_by_role("button", name="Pause").click()
    expect(page.get_by_test_id("job-step")).to_have_text("Pausing after the current page")
    server.gate.set()
    expect(status).to_have_text("Paused")
    expect(page.get_by_text("This run is paused")).to_be_visible()
    conn = db.connect(home / "reddit_miner.db")
    partial = conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0]
    assert 0 < partial < 138

    page.reload()                                                     # a refresh changes nothing
    expect(page.get_by_test_id("job-status")).to_have_text("Paused")
    assert conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == partial

    page.get_by_role("button", name="Resume").click()
    expect(page.get_by_test_id("job-status")).to_have_text("Finished")
    expect(page.get_by_role("progressbar")).to_have_attribute("aria-valuenow", "100")
    assert conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == 138


def test_closing_the_browser_does_not_stop_a_job(browser, app_url, server, home):
    server.gate, server.gate_after = threading.Event(), 9
    context = browser.new_context()
    tab = context.new_page()
    tab.goto(app_url)
    fill_new_project(tab)
    tab.get_by_role("button", name="Start").click()
    expect(tab.get_by_test_id("job-status")).to_have_text("Running")
    context.close()                                                   # the window is gone
    server.gate.set()
    conn = db.connect(home / "reddit_miner.db")
    deadline = time.time() + 20
    row = None
    while time.time() < deadline:
        row = conn.execute("SELECT status FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
        if row and row[0] == "done":
            break
        time.sleep(0.1)
    assert row and row[0] == "done"
    assert conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == 138


def test_waiting_job_shows_what_it_waits_for_and_its_queue_position(page, server, home):
    from reddit_miner.config import load_config
    from conftest import make_post
    cfg = load_config(home)
    conn = db.connect(cfg.db_path)
    db.upsert_posts(conn, [make_post("a1", subreddit="Alpha")], cfg, comments_fetched_at=1)
    conn.commit()
    server.gate, server.gate_after = threading.Event(), 4
    fill_new_project(page)
    page.get_by_role("button", name="Start").click()
    expect(page.get_by_test_id("job-status")).to_have_text("Running")
    base = page.url.split("#")[0]
    reply = page.request.post(f"{base}api/jobs", data={"kind": "build", "subreddit": "alpha"})
    assert reply.ok
    page.evaluate("() => window.localStorage.setItem('rm-project', 'alpha')")
    page.reload()
    expect(page.get_by_role("heading", name="Run: r/alpha")).to_be_visible()
    expect(page.get_by_test_id("job-status")).to_have_text("Waiting")
    expect(page.get_by_test_id("job-step")).to_have_text(
        "Waiting for Download of r/bookkeeping to finish (position 1 in the queue)")
    server.gate.set()
    expect(page.get_by_test_id("job-status")).to_have_text("Finished")


def test_date_presets_convert_to_the_right_range_and_request(page):
    page.clock.set_fixed_time(FROZEN_NOW)
    page.reload()
    preview = page.get_by_test_id("range-preview")
    expect(preview).to_have_text("17 Oct 2026 to 16 Nov 2026 (UTC)")   # default: last 30 days
    expected = {"Last 7 days": ("9 Nov 2026 to 16 Nov 2026 (UTC)", 7),
                "Last 15 days": ("1 Nov 2026 to 16 Nov 2026 (UTC)", 15),
                "Last 30 days": ("17 Oct 2026 to 16 Nov 2026 (UTC)", 30),
                "Last 90 days": ("18 Aug 2026 to 16 Nov 2026 (UTC)", 90)}
    page.get_by_label("Subreddit").fill("Bookkeeping")
    for label, (text, days) in expected.items():
        page.get_by_text(label, exact=True).click()
        expect(preview).to_have_text(text)
        with page.expect_request("**/api/estimate") as sent:
            page.get_by_role("button", name="Estimate").click()
        body = sent.value.post_data_json
        assert body["days"] == days and "since" not in body and body["subreddit"] == "Bookkeeping"
        expect(page.get_by_test_id("estimate")).to_be_visible()

    page.get_by_text("Custom range", exact=True).click()
    expect(preview).to_have_text("Pick a start date that is before the end date and not in the future.")
    page.get_by_label("From", exact=True).fill("2026-10-10")
    expect(preview).to_have_text("10 Oct 2026 to 16 Nov 2026 (UTC)")   # no end date: up to now
    page.get_by_label("To (optional)").fill("2026-10-12")
    expect(preview).to_have_text("10 Oct 2026 to 13 Oct 2026 (UTC)")   # the end day is included
    with page.expect_request("**/api/estimate") as sent:
        page.get_by_role("button", name="Estimate").click()
    assert sent.value.post_data_json == {
        "subreddit": "Bookkeeping", "since": "2026-10-10", "until": "2026-10-12",
        "comments_mode": "top-posts", "max_posts": 2000, "max_comments_per_post": 1000,
        "min_post_score": None, "keep_mod_removed": False}


def test_validation_and_plain_errors(page, server):
    page.get_by_role("button", name="Start").click()
    expect(page.get_by_text("Enter a subreddit name, for example Bookkeeping.")).to_be_visible()
    page.get_by_label("Subreddit").fill("not a sub!")
    expect(page.get_by_text("Use 2 to 21 letters, numbers or underscores")).to_be_visible()
    assert server.requests == []                                       # nothing was sent
    server.fail_after = 0
    page.get_by_label("Subreddit").fill("Bookkeeping")
    page.get_by_role("button", name="Estimate").click()
    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("could not be estimated")
    expect(alert).not_to_contain_text("ApiError")
    alert.get_by_role("button", name="Show details").click()
    expect(alert).to_contain_text("failed after")                       # details only on request
    assert "Traceback" not in page.content()


def test_every_screen_has_no_stray_debug_text(page, server):
    base = page.url.split("#")[0]

    def check(name):
        text = page.locator("body").inner_text()
        found = STRAY.search(text)
        assert not found, f"{name}: stray text {found.group(0)!r}"
        if name != "threads with data":                                # thread text is user content
            assert not re.search(r"\b(true|false)\b", text), f"{name}: stray boolean"
        assert len(text) > 150, f"{name}: screen looks empty"

    for route in ("projects", "run", "threads", "signals", "export", "settings"):   # empty states
        page.goto(f"{base}#/{route}")
        expect(page.get_by_role("heading", level=1)).to_be_visible()
        page.wait_for_load_state("networkidle")
        check(f"{route} (empty)")

    page.goto(f"{base}#/projects")
    fill_new_project(page)
    page.get_by_role("button", name="Start").click()
    expect(page.get_by_test_id("job-status")).to_have_text("Finished")
    check("run with data")
    page.get_by_role("link", name="Export").click()
    page.get_by_role("button", name="Export all").click()
    expect(page.get_by_text("Exported", exact=True)).to_have_count(6)
    expect(page.get_by_test_id("copy-next")).to_contain_text("Copy chunk 1 of")
    preview = page.get_by_test_id("export-preview")
    expect(preview).to_contain_text("Total tokens (estimate)")
    expect(page.get_by_label("Compact")).not_to_be_checked()            # small project: off
    before = preview.inner_text()
    page.get_by_label("Compact").check()
    page.get_by_label("Top comments per thread").fill("1")
    expect(preview).not_to_have_text(before)                            # the estimate follows
    with page.expect_request("**/api/jobs") as sent:
        page.get_by_role("button", name="Export all").click()
    assert sent.value.post_data_json["compact"] == 1
    expect(page.get_by_text("All files exported")).to_be_visible()
    check("export with data")
    for route, name in (("threads", "threads with data"), ("signals", "signals with data"),
                        ("settings", "settings with data"), ("projects", "projects with data")):
        page.goto(f"{base}#/{route}")
        page.wait_for_load_state("networkidle")
        check(name)

    page.get_by_role("button", name="Dark theme").click()              # theme toggle
    assert "dark" in (page.locator("html").get_attribute("class") or "")
    expect(page.get_by_role("button", name="Light theme")).to_be_visible()
