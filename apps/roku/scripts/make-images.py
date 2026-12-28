"""Regenerate the channel's images from the brand SVGs (docs/BRAND.md).

    python3 scripts/make-images.py      # needs google-chrome (headless) and Pillow

Wordmark, icons and splash are rendered from app/static/brand/*.svg with headless Chrome; scrims and the
spinner are drawn with Pillow. Output: images/*.png (committed; small).
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent.parent
BRAND = HERE.parent.parent / "app" / "static" / "brand"
OUT = HERE / "images"
TILE = "#0b0b0f"


def chrome(html: str, width: int, height: int, out: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "page.html"
        page.write_text(html)
        subprocess.run(  # noqa: S603
            ["google-chrome", "--headless=new", "--password-store=basic", "--no-sandbox", "--disable-gpu",  # noqa: S607
             "--hide-scrollbars", f"--user-data-dir={tmp}/profile",
             f"--window-size={max(width, 1000)},{max(height, 700)}",
             f"--screenshot={out}", "--default-background-color=00000000", page.as_uri()],
            check=True, capture_output=True, timeout=60)
    img = Image.open(out).convert("RGBA").crop((0, 0, width, height))
    img.save(out)


def page(body: str, background: str = "transparent") -> str:
    return (f"<!doctype html><html><body style='margin:0;background:{background};overflow:hidden'>{body}"
            "</body></html>")


def main() -> int:
    OUT.mkdir(exist_ok=True)
    mark = (BRAND / "mark.svg").read_text()
    wordmark = (BRAND / "wordmark.svg").read_text()
    # Wordmark (7.6:1) for screen headers.
    chrome(page(f"<div style='width:456px;height:60px'>{wordmark.replace('<svg ', '<svg width=456 height=60 ')}</div>"),
           456, 60, OUT / "wordmark.png")
    # Channel icons: the mark beside the wordmark on the brand tile.
    for name, (w, h) in {"icon_focus_fhd": (540, 405), "icon_focus_hd": (336, 210), "icon_side_hd": (108, 69)}.items():
        mark_size = int(h * 0.42)
        word_w = int(w * 0.8)
        word_h = int(word_w / 7.6)
        body = (f"<div style='position:relative;width:{w}px;height:{h}px'>"
                f"<div style='position:absolute;left:{(w - mark_size) // 2}px;top:{int(h * 0.16)}px'>"
                f"{mark.replace('<svg ', f'<svg width={mark_size} height={mark_size} ')}</div>"
                f"<div style='position:absolute;left:{(w - word_w) // 2}px;"
                f"top:{int(h * 0.16) + mark_size + int(h * 0.08)}px'>"
                f"{wordmark.replace('<svg ', f'<svg width={word_w} height={word_h} ')}</div></div>")
        chrome(page(body, TILE), w, h, OUT / f"{name}.png")
    for name, (w, h) in {"splash_fhd": (1920, 1080), "splash_hd": (1280, 720)}.items():
        word_w = int(w * 0.36)
        body = (f"<div style='width:{w}px;height:{h}px;display:flex;align-items:center;justify-content:center'>"
                f"{wordmark.replace('<svg ', f'<svg width={word_w} height={int(word_w / 7.6)} ')}</div>")
        chrome(page(body, TILE), w, h, OUT / f"{name}.png")
    # Scrims: the page colour fading over artwork, left-to-right and bottom-up.
    left = Image.new("RGBA", (450, 8))
    for x in range(450):
        a = int(255 * (1 - x / 449) ** 1.4)
        for y in range(8):
            left.putpixel((x, y), (11, 11, 15, a))
    left.save(OUT / "scrim_left.png", optimize=True)
    bottom = Image.new("RGBA", (8, 300))
    for y in range(300):
        a = int(255 * (y / 299) ** 1.2)
        for x in range(8):
            bottom.putpixel((x, y), (11, 11, 15, a))
    bottom.save(OUT / "scrim_bottom.png", optimize=True)
    # Spinner: an aqua-to-sky arc on transparent.
    size, scale = 96, 4
    big = Image.new("RGBA", (size * scale, size * scale))
    draw = ImageDraw.Draw(big)
    steps = 120
    for i in range(steps):
        t = i / steps
        start = -90 + 270 * t
        rgb = (int(a + (b - a) * t) for a, b in zip((94, 234, 212), (56, 189, 248), strict=True))
        colour = (*rgb, int(60 + 195 * t))
        draw.arc((8 * scale, 8 * scale, (size - 8) * scale, (size - 8) * scale), start, start + 270 / steps + 1,
                 fill=colour, width=8 * scale)
    big.resize((size, size), Image.LANCZOS).save(OUT / "spinner.png", optimize=True)
    people()
    return 0


def people() -> None:
    """Day 22: Who's watching?'s round tiles (WhosScreen): the raised grey circle, and the focused one in the brand
    gradient (aqua to sky, left to right) inside a white ring, as the TV web app's .person tiles."""
    size, scale = 208, 4
    s = size * scale
    plain = Image.new("RGBA", (s, s))
    ImageDraw.Draw(plain).ellipse((6 * scale, 6 * scale, s - 6 * scale, s - 6 * scale), fill=(31, 31, 40, 255))
    plain.resize((size, size), Image.LANCZOS).save(OUT / "person.png", optimize=True)
    on = Image.new("RGBA", (s, s))
    ring = ImageDraw.Draw(on)
    ring.ellipse((0, 0, s - 1, s - 1), fill=(255, 255, 255, 255))
    grad = Image.new("RGBA", (s, s))
    for x in range(s):
        t = x / (s - 1)
        colour = (*(int(a + (b - a) * t) for a, b in zip((94, 234, 212), (56, 189, 248), strict=True)), 255)
        ImageDraw.Draw(grad).line((x, 0, x, s), fill=colour)
    mask = Image.new("L", (s, s))
    ImageDraw.Draw(mask).ellipse((8 * scale, 8 * scale, s - 8 * scale, s - 8 * scale), fill=255)
    on.paste(grad, (0, 0), mask)
    on.resize((size, size), Image.LANCZOS).save(OUT / "person_on.png", optimize=True)


if __name__ == "__main__":
    sys.exit(main())
