#!/usr/bin/env python3
"""Makes the desktop app's icons from the brand's own SVGs (docs/BRAND.md).

- build/icon.ico: the exe, taskbar, Start menu and installer icon. 48 px and up use the mark
  (app/static/brand/mark.svg, the C with its two stream cuts); 16-32 px use the small mark
  (app/static/favicon.svg, a plain C), as BRAND.md says, because the cuts blur that small.
  Entries up to 64 px are 32-bit BMPs, larger ones PNGs (Windows Vista and later).
- src/assets/thumbar-*.png: the taskbar thumbnail buttons, from the player's own glyphs
  (app/static/index.html i-play, i-pause, i-back-10, i-fwd-10), white, at 1x/1.5x/2x.

Rendering uses headless Google Chrome (or $CHROME); assembly uses Pillow. Run from apps/desktop:
    TMPDIR=/dev/shm nice -n 19 python3 build-tools/make-icons.py
The results are committed, so a normal build never needs Chrome or Pillow.
"""
import io
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent.parent  # apps/desktop
REPO = HERE.parent.parent
CHROME = os.environ.get("CHROME", "google-chrome")
ICO_SIZES = [16, 20, 24, 32, 40, 48, 64, 96, 128, 256]
SMALL_MAX = 32  # up to this size the plain C (favicon.svg)

GLYPHS = {
    # The player's sprite symbols (app/static/index.html), drawn as the web's .icon class draws them.
    "play": '<path d="M7 4.5v15a1 1 0 0 0 1.5.86l12.5-7.5a1 1 0 0 0 0-1.72L8.5 3.64A1 1 0 0 0 7 4.5z" '
            'fill="#fff" stroke="none"/>',
    "pause": '<rect x="6" y="4.5" width="4" height="15" rx="1" fill="#fff" stroke="none"/>'
             '<rect x="14" y="4.5" width="4" height="15" rx="1" fill="#fff" stroke="none"/>',
    "back": '<path d="M3 12a9 9 0 1 0 3-6.7"/><path d="M3 3v5h5"/>{ten}',
    "forward": '<path d="M21 12a9 9 0 1 1-3-6.7"/><path d="M21 3v5h-5"/>{ten}',
}
TEN = ('<text x="12" y="15.6" text-anchor="middle" font-size="8.5" font-weight="700" fill="#fff" stroke="none" '
       'font-family="Segoe UI, Inter, Arial, sans-serif">10</text>')


def render(svg_text: str, px: int, work: Path) -> Image.Image:
    """One SVG drawn by Chrome at px x px on a transparent background."""
    page = work / "page.html"
    page.write_text(f'<!doctype html><html><body style="margin:0;background:transparent">'
                    f'<div style="width:{px}px;height:{px}px">{svg_text}</div></body></html>')
    out = work / "shot.png"
    out.unlink(missing_ok=True)
    subprocess.run([CHROME, "--headless=new", "--password-store=basic", "--disable-gpu", "--no-first-run",  # noqa: S603
                    "--hide-scrollbars", f"--user-data-dir={work / 'profile'}", "--force-device-scale-factor=1",
                    "--default-background-color=00000000",
                    f"--window-size={px},{px + 200}",  # headless viewport is shorter
                    f"--screenshot={out}", page.as_uri()], check=True, capture_output=True, timeout=120)
    return Image.open(out).convert("RGBA").crop((0, 0, px, px))


def sized(svg_path: Path) -> str:
    text = svg_path.read_text()
    return text.replace("<svg ", '<svg width="100%" height="100%" ', 1)


def bmp_entry(img: Image.Image) -> bytes:
    """A 32-bit BGRA DIB with an all-zero AND mask, as an ICO entry stores it."""
    w, h = img.size
    header = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    px = img.tobytes("raw", "BGRA")
    rows = [px[y * w * 4:(y + 1) * w * 4] for y in range(h)]
    xor = b"".join(reversed(rows))
    mask_row = ((w + 31) // 32) * 4
    return header + xor + b"\0" * (mask_row * h)


def write_ico(images: dict, path: Path) -> None:
    entries = []
    for size in sorted(images):
        img = images[size]
        if size <= 64:
            data = bmp_entry(img)
        else:
            buf = io.BytesIO()
            img.save(buf, "PNG", optimize=True)
            data = buf.getvalue()
        entries.append((size, data))
    offset = 6 + 16 * len(entries)
    head = struct.pack("<HHH", 0, 1, len(entries))
    table, blobs = b"", b""
    for size, data in entries:
        dim = 0 if size >= 256 else size
        table += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
        blobs += data
    path.write_bytes(head + table + blobs)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="cs-icons-", dir=os.environ.get("TMPDIR")) as tmp:
        work = Path(tmp)
        big = render(sized(REPO / "app/static/brand/mark.svg"), 1024, work)
        small = render(sized(REPO / "app/static/favicon.svg"), 1024, work)
        images = {s: (small if s <= SMALL_MAX else big).resize((s, s), Image.LANCZOS) for s in ICO_SIZES}
        write_ico(images, HERE / "build/icon.ico")

        assets = HERE / "src/assets"
        assets.mkdir(exist_ok=True)
        for name, body in GLYPHS.items():
            for scale, suffix in ((1, ""), (1.5, "@1.5x"), (2, "@2x")):
                # At 16 px the "10" is a smudge: the arrow alone there, the tooltip says how far.
                inner = body.format(ten=TEN if scale > 1 else "")
                svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="100%" height="100%" '
                       'fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
                       f'{inner}</svg>')
                px = int(16 * scale)
                render(svg, 512, work).resize((px, px), Image.LANCZOS).save(
                    assets / f"thumbar-{name}{suffix}.png", optimize=True)
    print("wrote build/icon.ico and src/assets/thumbar-*.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
