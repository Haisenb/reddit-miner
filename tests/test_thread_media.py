"""Thread mode, phase 1b: post images. Detection runs on archive records recorded from the real
API (tests/fixtures/arctic_media_posts.json, authors replaced): a single image post (1xyclzk),
two galleries (1y1u2t0, and 100ffon with captions), a video post (1y34c2q) and an imgur image
that has since been removed (1u4l9e). Image hosts are faked; no test touches the network."""

from __future__ import annotations

import copy
import struct
import time
import zlib

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from reddit_miner import fetch_thread, media, server
from reddit_miner.api import ArcticShiftClient
from reddit_miner.cli import app
from reddit_miner.fetch import FetchInterrupted

from conftest import load_fixture

POSTS = load_fixture("arctic_media_posts.json")
runner = CliRunner()


def png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"".join(b"\x00" + b"\x00\x00\x00" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def jpeg(width: int, height: int) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


class FakeImageHost:
    """Answers image downloads: url -> bytes, a status code, or a redirect."""

    def __init__(self):
        self.files: dict[str, tuple[bytes, str]] = {}
        self.status: dict[str, int] = {}
        self.redirect: dict[str, str] = {}
        self.requests: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        if url in self.redirect:
            return httpx.Response(302, headers={"location": self.redirect[url]})
        if url in self.status:
            return httpx.Response(self.status[url])
        if url in self.files:
            data, mime = self.files[url]
            return httpx.Response(200, content=data, headers={"content-type": mime})
        return httpx.Response(404)


@pytest.fixture
def host(server, monkeypatch):
    fake = FakeImageHost()
    monkeypatch.setattr(media, "TRANSPORT", httpx.MockTransport(fake.handler))
    return fake


def run_post(conn, cfg, server, raw):
    server.posts, server.comments = [raw], []
    client = ArcticShiftClient(cfg)
    try:
        return fetch_thread.run(conn, cfg, client, raw["id"])
    finally:
        client.close()


# ---- detection on recorded archive records -------------------------------------------------

def test_detect_single_image_post():
    items = media.detect(POSTS["1xyclzk"])
    assert len(items) == 1
    item = items[0]
    assert item["kind"] == "image" and item["url"] == "https://i.redd.it/c393f0yk342i1.png"
    assert item["fallback_url"].startswith("https://preview.redd.it/c393f0yk342i1.png")
    assert "&amp;" not in item["fallback_url"]
    assert item["width"] and item["height"] and item["caption"] is None


def test_detect_gallery_keeps_order_and_captions():
    items = media.detect(POSTS["100ffon"])
    order = [i["media_id"] for i in POSTS["100ffon"]["gallery_data"]["items"]]
    assert [i["media_id"] for i in items] == order and len(items) == 7
    assert all(i["kind"] == "gallery" for i in items)
    assert items[0]["caption"] == "Hormuz Island's red beach (ساحل سرخ جزیرۀ هرمز)"
    assert items[6]["caption"] == "Turkmen Sahra (ترکمن صحرا)"
    assert items[0]["url"] == f"https://i.redd.it/{order[0]}.jpg"
    assert items[0]["fallback_url"].startswith("https://preview.redd.it/")
    assert items[2]["width"] == 750 and items[2]["height"] == 500


def test_detect_gallery_without_captions():
    items = media.detect(POSTS["1y1u2t0"])
    assert [i["media_id"] for i in items] == ["3ot785o12y2i1", "f5kc3p822y2i1"]
    assert all(i["caption"] is None for i in items)


def test_detect_video_post_keeps_only_the_thumbnail():
    items = media.detect(POSTS["1y34c2q"])
    assert len(items) == 1 and items[0]["kind"] == "video_thumbnail"
    assert items[0]["url"].startswith("https://external-preview.redd.it/")
    assert (items[0]["width"], items[0]["height"]) == (360, 640)
    assert "v.redd.it" not in str(items)


def test_detect_old_imgur_link_is_upgraded_to_https():
    items = media.detect(POSTS["1u4l9e"])
    assert items == [{"kind": "image", "url": "https://i.imgur.com/6jqRGWn.jpg",
                      "fallback_url": None, "width": None, "height": None, "caption": None,
                      "media_id": None}]


def test_detect_text_posts_and_crossposts():
    assert media.detect({"id": "x", "url": "https://www.reddit.com/r/a/comments/x/", "is_self": True}) == []
    cross = {"id": "y", "url": "/r/a/comments/1xyclzk/", "crosspost_parent_list": [POSTS["1xyclzk"]]}
    assert media.detect(cross)[0]["url"] == "https://i.redd.it/c393f0yk342i1.png"
    plain = {"id": "z", "url": "https://example.com/pics/cat.webp"}
    assert media.detect(plain)[0]["url"] == "https://example.com/pics/cat.webp"


def test_image_size_from_headers():
    assert media.image_size(png(31, 17)) == (31, 17)
    assert media.image_size(jpeg(640, 480)) == (640, 480)
    assert media.image_size(b"GIF89a" + struct.pack("<HH", 12, 9) + b"\x00" * 8) == (12, 9)
    webp = b"RIFF" + b"\x00" * 4 + b"WEBPVP8X" + b"\x00" * 8 + (99).to_bytes(3, "little") \
        + (49).to_bytes(3, "little")
    assert media.image_size(webp) == (100, 50)
    assert media.image_size(b"not an image") is None


# ---- downloading -------------------------------------------------------------------------

def test_single_image_is_downloaded_stored_and_linked(conn, cfg, server, host):
    host.files["https://i.redd.it/c393f0yk342i1.png"] = (png(1200, 814), "image/png")
    info = run_post(conn, cfg, server, POSTS["1xyclzk"])
    (m,) = info["media"]
    assert m["status"] == "ok" and (m["width"], m["height"]) == (1200, 814)
    assert m["local_path"] == "exports/nootopics/analyses/1xyclzk/media/01_image.png"
    assert (cfg.home / m["local_path"]).read_bytes() == png(1200, 814)
    row = conn.execute("SELECT * FROM thread_media WHERE post_id='1xyclzk'").fetchone()
    assert row["url"] == "https://i.redd.it/c393f0yk342i1.png" and row["bytes"] > 0
    md = fetch_thread.write_thread_md(conn, cfg, "1xyclzk").read_text(encoding="utf-8")
    assert "## Images\n\n1. ![Image 1](media/01_image.png) (1200x814, source: " \
           "https://i.redd.it/c393f0yk342i1.png)" in md
    assert md.index("## Post") < md.index("## Images") < md.index("## Comments")
    assert "(no text; see the images below)" in md and "Linked content" not in md
    # a second fetch does not download the same image again
    before = len(host.requests)
    run_post(conn, cfg, server, POSTS["1xyclzk"])
    assert len(host.requests) == before


def test_gallery_download_uses_the_preview_when_the_original_is_gone(conn, cfg, server, host):
    items = media.detect(POSTS["100ffon"])
    for item in items:
        host.files[item["url"]] = (jpeg(750, 500), "image/jpeg")
    host.status[items[1]["url"]] = 404                         # original gone ...
    host.files[items[1]["fallback_url"]] = (jpeg(640, 427), "image/jpeg")   # ... preview kept
    host.status[items[4]["url"]] = 404                         # both gone
    host.status[items[4]["fallback_url"]] = 404
    info = run_post(conn, cfg, server, POSTS["100ffon"])
    statuses = [m["status"] for m in info["media"]]
    assert statuses == ["ok", "ok", "ok", "ok", "gone", "ok", "ok"]
    assert info["media"][1]["downloaded_from"] == items[1]["fallback_url"]
    assert info["media"][1]["width"] == 640
    assert info["media"][4]["error"] == "HTTP 404" and info["media"][4]["local_path"] is None
    assert [m["caption"] for m in info["media"]][:2] == [items[0]["caption"], items[1]["caption"]]
    files = sorted(p.name for p in media.media_dir(cfg, "interestingasfuck", "100ffon").iterdir())
    assert len(files) == 6 and files[0].startswith("01_chdtfm5c3e9a1")
    md = fetch_thread.write_thread_md(conn, cfg, "100ffon").read_text(encoding="utf-8")
    assert "5. Image 5 - Mahneshan Mountaints (ماهنشان) : no longer available" in md
    assert "![Hormuz Island's red beach" in md


def test_video_post_saves_only_the_thumbnail(conn, cfg, server, host):
    thumb = media.detect(POSTS["1y34c2q"])[0]["url"]
    host.files[thumb] = (jpeg(360, 640), "image/jpeg")
    info = run_post(conn, cfg, server, POSTS["1y34c2q"])
    assert [(m["kind"], m["status"]) for m in info["media"]] == [("video_thumbnail", "ok")]
    assert not any("v.redd.it" in url for url in host.requests)
    md = fetch_thread.write_thread_md(conn, cfg, "1y34c2q").read_text(encoding="utf-8")
    assert "Video thumbnail (the video itself is not downloaded)" in md


def test_removed_imgur_image_is_reported_plainly(conn, cfg, server, host):
    host.redirect["https://i.imgur.com/6jqRGWn.jpg"] = "https://i.imgur.com/removed.png"
    host.files["https://i.imgur.com/removed.png"] = (png(161, 81), "image/png")
    info = run_post(conn, cfg, server, POSTS["1u4l9e"])
    (m,) = info["media"]
    assert m["status"] == "gone" and m["status_text"] == "no longer available (removed or deleted)"
    assert m["local_path"] is None and info["stats"]["complete"]
    result = runner.invoke(app, ["thread", "fetch", "https://www.reddit.com/r/pics/comments/1u4l9e/"])
    assert result.exit_code == 0, result.output
    assert "images: 0 of 1 downloaded" in result.output
    assert "1. image: no longer available (removed or deleted)" in result.output


def test_limits_ten_images_and_ten_megabytes(conn, cfg, server, host):
    raw = copy.deepcopy(POSTS["100ffon"])
    template = next(iter(raw["media_metadata"].values()))
    items = []
    for n in range(12):
        mid = f"img{n:02d}abc"
        raw["media_metadata"][mid] = {**template, "id": mid}
        items.append({"id": n, "media_id": mid, "caption": f"#{n + 1}"})
    raw["gallery_data"] = {"items": items}
    for n in range(12):
        host.files[f"https://i.redd.it/img{n:02d}abc.jpg"] = (jpeg(10, 10), "image/jpeg")
    host.files["https://i.redd.it/img00abc.jpg"] = (b"\xff\xd8" + b"\x00" * (media.MAX_BYTES + 10),
                                                    "image/jpeg")
    host.files["https://i.redd.it/img01abc.jpg"] = (b"<html>", "text/html")
    host.status[template["s"]["u"].replace("&amp;", "&")] = 404   # their shared preview, too
    info = run_post(conn, cfg, server, raw)
    statuses = [m["status"] for m in info["media"]]
    assert len(statuses) == 12
    assert statuses[0] == "too_large" and statuses[1] == "not_image"
    assert statuses[2:10] == ["ok"] * 8 and statuses[10:] == ["skipped", "skipped"]
    assert not [u for u in host.requests if "img10" in u or "img11" in u]   # never requested


def test_pause_during_images_resumes_without_downloading_comments_again(conn, cfg, server, host):
    for item in media.detect(POSTS["1y1u2t0"]):
        host.files[item["url"]] = (jpeg(20, 20), "image/jpeg")
    server.posts, server.comments = [POSTS["1y1u2t0"]], []
    client = ArcticShiftClient(cfg)
    calls = {"n": 0}

    def stop_after_first_image():
        calls["n"] += 1
        return bool(conn.execute("SELECT COUNT(*) FROM thread_media").fetchone()[0])

    with pytest.raises(FetchInterrupted):
        fetch_thread.run(conn, cfg, client, "1y1u2t0", should_stop=stop_after_first_image)
    assert conn.execute("SELECT phase FROM thread_posts").fetchone()[0] == "media"
    start = len(server.requests)
    info = fetch_thread.run(conn, cfg, client, "1y1u2t0")
    client.close()
    assert [m["status"] for m in info["media"]] == ["ok", "ok"]
    assert "/api/comments/search" not in [p for p, _ in server.requests[start:]]
    assert len(host.requests) == 2


def test_api_lists_and_serves_images(home, server, host):
    host.files["https://i.redd.it/c393f0yk342i1.png"] = (png(8, 6), "image/png")
    server.posts, server.comments = [POSTS["1xyclzk"]], []
    with TestClient(server_app(home)) as client:
        job = client.post("/api/thread/fetch", json={
            "url": "https://www.reddit.com/r/NooTopics/comments/1xyclzk/x/"}).json()["job"]
        for _ in range(400):
            if client.get(f"/api/jobs/{job['id']}").json()["status"] == "done":
                break
            time.sleep(0.05)
        state = client.get("/api/thread/1xyclzk").json()
        (m,) = state["info"]["media"]
        assert m["src"] == "/api/thread/1xyclzk/media/1" and m["status"] == "ok"
        image = client.get(m["src"])
        assert image.status_code == 200 and image.headers["content-type"] == "image/png"
        assert image.content == png(8, 6)
        missing = client.get("/api/thread/1xyclzk/media/2")
        assert missing.status_code == 404 and "not downloaded" in missing.json()["message"]


def server_app(home):
    return server.create_app(home)
