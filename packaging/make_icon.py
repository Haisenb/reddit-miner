"""Makes packaging/reddit-miner.ico from the UI's favicon (frontend/public/favicon.svg).

Each size is rendered from the SVG by a headless browser (Playwright, a dev dependency) so the
small sizes stay sharp, then Pillow writes the multi-size .ico. Run it after changing the
favicon:  .venv\\Scripts\\python.exe packaging\\make_icon.py
"""

import io
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SVG = ROOT / "frontend" / "public" / "favicon.svg"
OUT = ROOT / "packaging" / "reddit-miner.ico"
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]


def main() -> None:
    svg = SVG.read_text(encoding="utf-8")
    frames = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge")   # Edge is on every Windows PC
        for size in SIZES:
            page = browser.new_page(viewport={"width": size, "height": size})
            page.set_content(f"<html><body style='margin:0;background:transparent'>"
                             f"<div style='width:{size}px;height:{size}px'>"
                             f"{svg.replace('<svg ', f'<svg width={size} height={size} ', 1)}"
                             f"</div></body></html>")
            png = page.screenshot(omit_background=True, clip={"x": 0, "y": 0,
                                                               "width": size, "height": size})
            frames.append(Image.open(io.BytesIO(png)).convert("RGBA"))
            page.close()
        browser.close()
    big = frames[-1]
    big.save(OUT, format="ICO", sizes=[(s, s) for s in SIZES],
             append_images=frames[:-1])
    print(f"Wrote {OUT} ({OUT.stat().st_size:,} bytes, sizes {SIZES})")


if __name__ == "__main__":
    main()
