#!/usr/bin/env python3
"""The poster sampler (app/static/poster-glow.js) in Chrome AND WebKit (Playwright), docs/UI.md "Day 34 P0: a glow that
always answers". WebKit ignores createImageBitmap's resize options, so a sampler that relied on them would read only the
top-left pixels of the poster and colour all four corners alike. A poster that is red on its top half and blue on its
bottom half must give red top corners and blue bottom corners in both engines, and in Chrome made to ignore the resize
options as a WebKit that does (the engine installed for this gate honours them; the reviewer's worry was an older one).

    python3 tests/d34_poster_glow_engines.py [--engines chrome,webkit,chrome-no-resize]

Exits 1 when a corner has the wrong colour. A manual gate like d34_card_glow_engines.py (the CI check is the Chrome
tests/d34_card_glow_always.cjs).
"""

from __future__ import annotations

import argparse
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://clearstream.test"
CHROME = next((p for p in ("/opt/google/chrome/chrome", "/usr/bin/google-chrome") if os.path.exists(p)), None)
PAGE = '<!doctype html><meta charset=utf-8><button id=card class="card has-tint">x</button>'


def poster() -> bytes:
    """185x278 (the width the sampler asks for): red on the top half, blue on the bottom."""
    from PIL import Image

    img = Image.new("RGB", (185, 278))
    for y in range(278):
        colour = (220, 30, 30) if y < 139 else (30, 40, 220)
        for x in range(185):
            img.putpixel((x, y), colour)
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def run(engine: str) -> list[str]:
    from playwright.sync_api import sync_playwright

    art = poster()
    reads: list[str] = []

    def handle(route):
        url = route.request.url
        if url.startswith(f"{ORIGIN}/static/"):
            route.fulfill(status=200, content_type="text/javascript", body=(ROOT / "app" / url[len(ORIGIN) + 1:]).read_bytes())
        elif url.startswith(f"{ORIGIN}/api/entertainment/art"):
            reads.append(url)
            route.fulfill(status=200, content_type="image/png", body=art)
        elif url.rstrip("/") == ORIGIN:
            route.fulfill(status=200, content_type="text/html", body=PAGE)
        else:
            route.abort()

    with sync_playwright() as p:
        chrome = engine.startswith("chrome")
        browser = p.chromium.launch(executable_path=CHROME) if chrome and CHROME else p.chromium.launch() if chrome else p.webkit.launch()
        page = browser.new_page()
        if engine == "chrome-no-resize":  # an engine that takes createImageBitmap's options and does nothing with them
            page.add_init_script("const make = window.createImageBitmap; window.createImageBitmap = (src) => make(src);")
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", handle)
        page.goto(f"{ORIGIN}/")
        got = page.evaluate("""async () => {
            const card = document.getElementById("card"), m = await import("/static/poster-glow.js");
            await m.sample(card, { poster: "https://image.tmdb.org/t/p/w342/red-blue.jpg" });
            return [0, 1, 2, 3].map((i) => card.style.getPropertyValue(`--c${i}`));
        }""")
        browser.close()
    problems = [f"{engine}: page error {e}" for e in errors]
    if len(reads) != 1:
        problems.append(f"{engine}: expected one read of the art route, saw {len(reads)}")
    rgb = [[int(c[i:i + 2], 16) for i in (1, 3, 5)] if c.startswith("#") else None for c in got]
    print(engine, got)
    for i, (name, want) in enumerate((("top-left", "red"), ("top-right", "red"), ("bottom-left", "blue"), ("bottom-right", "blue"))):
        c = rgb[i]
        if c is None:
            problems.append(f"{engine}: {name} has no colour ({got[i]!r})")
        elif want == "red" and not c[0] > c[2] + 40:
            problems.append(f"{engine}: {name} should be red, is {got[i]}")
        elif want == "blue" and not c[2] > c[0] + 40:
            problems.append(f"{engine}: {name} should be blue, is {got[i]}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engines", default="chrome,webkit,chrome-no-resize")
    problems = [p for engine in ap.parse_args().engines.split(",") for p in run(engine)]
    for p in problems:
        print("FAIL", p)
    print("ok" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
