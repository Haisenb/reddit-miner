"""Thread mode: find a post's images in the archive record and download them.

Detection, in this order:
  1. galleries: gallery_data.items (order and captions) + media_metadata (sizes, type);
  2. videos (v.redd.it and other video posts): only the preview image, never the video;
  3. a direct image link (i.redd.it, i.imgur.com, any URL ending in jpg/png/webp/gif);
  4. otherwise preview.images, as a fallback.
A crosspost with no media of its own uses its parent's. At most MAX_IMAGES are downloaded,
each up to MAX_BYTES, at the configured polite rate, with no Reddit login. The largest size
is the original (i.redd.it/<media id>.<ext>); the archive's preview URL is the fallback.
"""

from __future__ import annotations

import html
import re
import sqlite3
import struct
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import httpx

from . import __version__
from .config import Config
from .db import now_ts
from .fetch import FetchInterrupted

# Tests replace this with an httpx.MockTransport so the suite never touches the network.
TRANSPORT: httpx.BaseTransport | None = None

MAX_IMAGES = 10
MAX_BYTES = 10 * 1024 * 1024
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
DIRECT_HOSTS = ("i.redd.it", "i.imgur.com", "preview.redd.it", "external-preview.redd.it")
MIME_EXT = {"image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png", "image/webp": "webp",
            "image/gif": "gif"}

STATUS_TEXT = {
    "ok": "downloaded",
    "gone": "no longer available (removed or deleted)",
    "too_large": "larger than 10 MB, not downloaded",
    "not_image": "the address did not return an image",
    "failed": "could not be downloaded",
    "skipped": "not downloaded (more than 10 images in this post)",
}


def _sleep(seconds: float) -> None:
    if seconds > 0:
        time.sleep(seconds)


def _clean(url: str | None) -> str | None:
    if not url:
        return None
    url = html.unescape(str(url)).strip()
    if url.startswith("http://") and ("imgur.com" in url or "redd.it" in url):
        url = "https://" + url[len("http://"):]
    return url if url.startswith("https://") or url.startswith("http://") else None


def _int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _preview_source(raw: dict) -> dict | None:
    images = ((raw.get("preview") or {}).get("images") or [])
    if not images:
        return None
    first = images[0] or {}
    source = first.get("source") or {}
    sizes = sorted(first.get("resolutions") or [], key=lambda r: _int(r.get("width")) or 0)
    best = source if source.get("url") else (sizes[-1] if sizes else {})
    url = _clean(best.get("url"))
    if not url:
        return None
    return {"url": url, "width": _int(best.get("width")), "height": _int(best.get("height"))}


def _is_direct_image(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path.lower()
    if path.endswith(".gifv"):
        return False
    return path.endswith(IMAGE_EXTS) or (host in ("i.redd.it",) and "." in path)


def _has_media(raw: dict) -> bool:
    url = _clean(raw.get("url_overridden_by_dest") or raw.get("url")) or ""
    return bool(raw.get("gallery_data") or raw.get("is_video") or raw.get("preview")
                or (url and _is_direct_image(url)))


def detect(raw: dict) -> list[dict]:
    """The post's images, in display order. Each: kind, url, fallback_url, width, height,
    caption, media_id. kind is image | gallery | video_thumbnail | preview."""
    if not _has_media(raw):
        parents = raw.get("crosspost_parent_list") or []
        if parents and isinstance(parents[0], dict) and _has_media(parents[0]):
            raw = parents[0]
        else:
            return []

    found: list[dict] = []
    gallery = (raw.get("gallery_data") or {}).get("items") or []
    metadata = raw.get("media_metadata") or {}
    if gallery and metadata:
        for item in gallery:
            media_id = str(item.get("media_id") or "")
            meta = metadata.get(media_id) or {}
            if item.get("is_deleted") or meta.get("status") not in (None, "valid"):
                found.append({"kind": "gallery", "url": f"https://i.redd.it/{media_id}",
                              "fallback_url": None, "width": None, "height": None,
                              "caption": item.get("caption") or None, "media_id": media_id,
                              "missing": True})
                continue
            if meta.get("e") not in ("Image", "AnimatedImage"):
                continue      # a video inside a gallery: not downloaded
            source = meta.get("s") or {}
            sizes = sorted(meta.get("p") or [], key=lambda p: _int(p.get("x")) or 0)
            fallback = _clean(source.get("u") or source.get("gif")) or \
                (_clean(sizes[-1].get("u")) if sizes else None)
            ext = MIME_EXT.get(str(meta.get("m") or "").lower())
            original = f"https://i.redd.it/{media_id}.{ext}" if ext and media_id else None
            found.append({"kind": "gallery", "url": original or fallback,
                          "fallback_url": fallback if original else None,
                          "width": _int(source.get("x")), "height": _int(source.get("y")),
                          "caption": item.get("caption") or None, "media_id": media_id})
    else:
        url = _clean(raw.get("url_overridden_by_dest") or raw.get("url")) or ""
        host = (urlsplit(url).hostname or "").lower() if url else ""
        preview = _preview_source(raw)
        video = bool(raw.get("is_video")) or host == "v.redd.it" or \
            str(raw.get("post_hint") or "").endswith(":video")
        if video:
            if preview:
                found.append({"kind": "video_thumbnail", **preview, "fallback_url": None,
                              "caption": None, "media_id": None})
        elif url and _is_direct_image(url):
            found.append({"kind": "image", "url": url,
                          "fallback_url": preview["url"] if preview else None,
                          "width": preview["width"] if preview else None,
                          "height": preview["height"] if preview else None,
                          "caption": None, "media_id": None})
        elif preview:
            found.append({"kind": "preview", **preview, "fallback_url": None, "caption": None,
                          "media_id": None})
    seen: set[str] = set()
    unique = []
    for item in found:
        if item["url"] and item["url"] not in seen:
            seen.add(item["url"])
            unique.append(item)
    return unique


# ---- image size from the file header (no imaging library needed) ---------------------------

def image_size(data: bytes) -> tuple[int, int] | None:
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", data[16:24])
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return struct.unpack("<HH", data[6:10])
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            chunk = data[12:16]
            if chunk == b"VP8X":
                w = int.from_bytes(data[24:27], "little") + 1
                h = int.from_bytes(data[27:30], "little") + 1
                return w, h
            if chunk == b"VP8 ":
                w, h = struct.unpack("<HH", data[26:30])
                return w & 0x3FFF, h & 0x3FFF
            if chunk == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB,
                              0xCD, 0xCE, 0xCF):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return w, h
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    except (struct.error, IndexError):
        return None
    return None


# ---- downloading ---------------------------------------------------------------------------

class _Fetcher:
    def __init__(self, rate: float):
        self.rate = rate
        self._last = 0.0
        self.http = httpx.Client(timeout=30, follow_redirects=True, transport=TRANSPORT,
                                 headers={"User-Agent": f"reddit-miner/{__version__}"})

    def close(self) -> None:
        self.http.close()

    def get(self, url: str) -> dict:
        """One polite download. Returns status, and data/mime on success."""
        if self.rate > 0:
            _sleep(self._last + 1.0 / self.rate - time.monotonic())
        self._last = time.monotonic()
        try:
            with self.http.stream("GET", url) as reply:
                final = str(reply.url)
                if "removed.png" in final or "/removed." in final:
                    return {"status": "gone", "error": "the image host says it was removed"}
                if reply.status_code in (403, 404, 410):
                    return {"status": "gone", "error": f"HTTP {reply.status_code}"}
                if reply.status_code >= 400:
                    return {"status": "failed", "error": f"HTTP {reply.status_code}"}
                mime = (reply.headers.get("content-type") or "").split(";")[0].strip().lower()
                if not mime.startswith("image/"):
                    return {"status": "not_image", "error": f"content type {mime or 'unknown'}"}
                length = _int(reply.headers.get("content-length"))
                if length is not None and length > MAX_BYTES:
                    return {"status": "too_large", "error": f"{length:,} bytes"}
                data = bytearray()
                for block in reply.iter_bytes():
                    data.extend(block)
                    if len(data) > MAX_BYTES:
                        return {"status": "too_large", "error": "over 10 MB"}
                return {"status": "ok", "data": bytes(data), "mime": mime, "final_url": final}
        except httpx.HTTPError as exc:
            return {"status": "failed", "error": f"{exc.__class__.__name__}: {exc}"}


def media_dir(cfg: Config, sub: str, post_id: str) -> Path:
    return cfg.exports_dir / sub / "analyses" / post_id / "media"


def fetch_media(conn: sqlite3.Connection, cfg: Config, raw: dict, post_id: str, sub: str, *,
                echo: Callable[[str], None] = lambda s: None,
                progress: Callable[[int, int], None] | None = None,
                should_stop: Callable[[], bool] | None = None) -> list[dict]:
    """Detect and download the post's images; one row per image in thread_media.

    An image that is already downloaded from the same address is not downloaded again.
    should_stop is asked after each image; when it is true, FetchInterrupted is raised (every
    finished image is saved, so a new run carries on with the next one).
    """
    items = detect(raw)
    out = media_dir(cfg, sub, post_id)
    existing = {r["position"]: dict(r) for r in conn.execute(
        "SELECT * FROM thread_media WHERE post_id=?", (post_id,))}
    conn.execute("DELETE FROM thread_media WHERE post_id=? AND position>?", (post_id, len(items)))
    conn.commit()
    if not items:
        return []
    echo(f"Images: {len(items)} found"
         + (f", the first {MAX_IMAGES} will be downloaded" if len(items) > MAX_IMAGES else "")
         + ".")
    fetcher = _Fetcher(cfg.rate_limit_per_sec)
    try:
        for position, item in enumerate(items, 1):
            old = existing.get(position)
            if old and old["url"] == item["url"] and old["status"] == "ok" and old["local_path"] \
                    and (cfg.home / old["local_path"]).is_file():
                if progress:
                    progress(position, len(items))
                continue
            row = {"post_id": post_id, "position": position, "kind": item["kind"],
                   "url": item["url"], "fallback_url": item.get("fallback_url"),
                   "downloaded_from": None, "local_path": None, "width": item.get("width"),
                   "height": item.get("height"), "caption": item.get("caption"), "mime": None,
                   "bytes": None, "status": "skipped", "error": None, "updated_at": now_ts()}
            if position <= MAX_IMAGES and item.get("missing"):
                row.update(status="gone", error="the gallery lists this image as removed")
            elif position <= MAX_IMAGES:
                result = fetcher.get(item["url"])
                used = item["url"]
                if result["status"] != "ok" and item.get("fallback_url"):
                    retry = fetcher.get(item["fallback_url"])
                    if retry["status"] == "ok":
                        result, used = retry, item["fallback_url"]
                row.update(status=result["status"], error=result.get("error"))
                if result["status"] == "ok":
                    ext = MIME_EXT.get(result["mime"], "img")
                    stem = re.sub(r"[^A-Za-z0-9]+", "", item.get("media_id") or "") or "image"
                    out.mkdir(parents=True, exist_ok=True)
                    path = out / f"{position:02d}_{stem}.{ext}"
                    path.write_bytes(result["data"])
                    size = image_size(result["data"])
                    if size:
                        row["width"], row["height"] = size
                    row.update(downloaded_from=used, mime=result["mime"],
                               bytes=len(result["data"]),
                               local_path=path.relative_to(cfg.home).as_posix())
            conn.execute(
                "INSERT OR REPLACE INTO thread_media (post_id, position, kind, url, fallback_url, "
                "downloaded_from, local_path, width, height, caption, mime, bytes, status, "
                "error, updated_at) VALUES (:post_id, :position, :kind, :url, :fallback_url, "
                ":downloaded_from, :local_path, :width, :height, :caption, :mime, :bytes, "
                ":status, :error, :updated_at)", row)
            conn.commit()
            label = item["kind"].replace("_", " ")
            if row["status"] == "ok":
                echo(f"  image {position}: {label}, {row['width']}x{row['height']}, "
                     f"{row['bytes']:,} bytes")
            else:
                echo(f"  image {position}: {label} {STATUS_TEXT[row['status']]}"
                     + (f" ({row['error']})" if row["error"] else "") + f": {item['url']}")
            if progress:
                progress(position, len(items))
            if should_stop and should_stop() and position < len(items):
                raise FetchInterrupted()
    finally:
        fetcher.close()
    return list_media(conn, post_id)


def list_media(conn: sqlite3.Connection, post_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM thread_media WHERE post_id=? ORDER BY position", (post_id,))]
