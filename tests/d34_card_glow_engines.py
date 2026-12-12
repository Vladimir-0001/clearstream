#!/usr/bin/env python3
"""Day 34 card glow in Chrome AND WebKit (Playwright): the real web app, every API answer canned, synthetic posters.

The CI check is tests/d34_card_glow.cjs (Chrome, no Playwright). This is the manual gate and the screenshot tool for the
second engine (docs/UI.md "Day 34: the card glow"): a Home with two rows (dark posters, then bright ones), the pointer
over one card, a phone press, a remote-focused card, every state shot.

    python3 tests/d34_card_glow_engines.py --out DIR [--static DIR] [--tint] [--label NAME] [--engines chrome,webkit]
        [--shots hover,phone,focus] [--prefix 03]

``--static`` serves another app/static (the base's, for the "before" shots). ``--tint`` puts the server's tint on each
card (app/arttint.py, computed from the same synthetic poster the page shows). Shots are ``OUT/PREFIX-LABEL-ENGINE-*.png``.
Not a test: it prints what it measured and exits 0 unless the page threw.
"""

from __future__ import annotations

import argparse
import io
import json
import mimetypes
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
ORIGIN = "http://clearstream.test"
VENV_PY = os.environ.get("D34_VENV_PYTHON", "/home/user/.cache/clearstream-apps/trickplay/venv/bin/python")
CHROME = next((p for p in ("/opt/google/chrome/chrome", "/usr/bin/google-chrome") if os.path.exists(p)), None)

# name, (top colour, bottom colour) of a 2:3 poster; the first row is dark, the second bright, then colourful ones.
DARK = [("Midnight Harbor", (6, 10, 22), (18, 40, 78)), ("Ashfall", (12, 12, 14), (34, 30, 30)),
        ("Nocturne", (14, 6, 24), (60, 20, 70)), ("The Quiet Hours", (4, 14, 12), (16, 52, 44)),
        ("Blackwater", (3, 3, 5), (10, 12, 20)), ("Ember", (22, 6, 4), (92, 30, 10)),
        ("Undertow", (5, 12, 26), (10, 30, 50)), ("Last Light", (10, 8, 6), (70, 52, 30))]
BRIGHT = [("Sunday Best", (250, 246, 232), (240, 220, 160)), ("Citrus", (255, 190, 40), (255, 120, 20)),
          ("Snow Day", (236, 244, 252), (190, 214, 238)), ("Neon Rain", (230, 40, 150), (40, 200, 230)),
          ("Pine", (44, 150, 90), (14, 70, 50)), ("Crimson Tide", (200, 28, 40), (90, 10, 30)),
          ("Daybreak", (255, 214, 150), (250, 150, 130)), ("Paper Moon", (255, 255, 255), (230, 230, 226))]


def poster(top: tuple[int, int, int], bottom: tuple[int, int, int], seed: int) -> bytes:
    """A 342x513 JPEG: a vertical gradient with a lit shape and a title bar, like a real one-sheet."""
    import colorsys

    from PIL import Image, ImageDraw, ImageFilter

    w, h = 342, 513
    img = Image.new("RGB", (w, h))
    px = img.load()

    def drift(c: tuple[int, int, int], amount: float) -> tuple[float, float, float]:
        """The colour with its hue turned by `amount` of a turn (greys stay grey): the poster's other side."""
        hh, ss, vv = colorsys.rgb_to_hsv(*(v / 255 for v in c))
        return tuple(v * 255 for v in colorsys.hsv_to_rgb((hh + amount) % 1, ss, vv))

    right_top, right_bottom = drift(top, 0.07 + 0.02 * (seed % 3)), drift(bottom, -0.09 - 0.02 * (seed % 4))
    for y in range(h):
        t = y / (h - 1)
        for x in range(w):  # four corners, bilinear: a real one-sheet's light is rarely one colour
            s = x / (w - 1)
            px[x, y] = tuple(round((top[i] * (1 - s) + right_top[i] * s) * (1 - t) + (bottom[i] * (1 - s) + right_bottom[i] * s) * t)
                             for i in range(3))
    d = ImageDraw.Draw(img)
    light = tuple(min(255, c + 70) for c in bottom)
    cx, cy = 90 + (seed * 37) % 160, 150 + (seed * 53) % 120
    d.ellipse((cx - 70, cy - 70, cx + 70, cy + 70), fill=light)
    d.rectangle((20, h - 110, w - 20, h - 92), fill=tuple(max(0, c - 40) if sum(top) > 600 else min(255, c + 90) for c in bottom))
    d.rectangle((60, h - 80, w - 60, h - 70), fill=tuple(max(0, c - 40) if sum(top) > 600 else min(255, c + 60) for c in bottom))
    img = img.filter(ImageFilter.GaussianBlur(1.2))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=82)
    return out.getvalue()


def catalog(with_tint: bool):
    posters: dict[str, bytes] = {}
    items = []
    for n, (name, top, bottom) in enumerate(DARK + BRIGHT):
        ident = f"tt{9000100 + n}"
        data = poster(top, bottom, n)
        posters[f"/posters/{ident}.jpg"] = data
        item = {"id": ident, "kind": "movie" if n % 3 else "series", "title": name, "year": str(1990 + n), "rating": f"{6 + (n % 4)}.{n % 9}",
                "runtime": "110 min", "description": "A film.", "poster": f"{ORIGIN}/posters/{ident}.jpg", "backdrop": None,
                "genres": [], "cast": [], "directors": [], "country": "", "episodes": [], "trailer": None, "reason": "Because you watched"}
        items.append(item)
    if with_tint:  # the app's own code, in the app's own environment (it has no PIL; this script has no pydantic)
        code = "import sys,json; sys.path.insert(0,sys.argv[1]); from app import arttint; " \
               "print(json.dumps([arttint.tint_from_image(open(f,'rb').read()) for f in sys.argv[2:]]))"
        files = []
        for ident, data in ((i["id"], posters[f"/posters/{i['id']}.jpg"]) for i in items):
            f = Path(os.environ.get("TMPDIR", "/tmp")) / f"d34-{ident}.jpg"
            f.write_bytes(data)
            files.append(str(f))
        tints = json.loads(subprocess.run([VENV_PY, "-c", code, str(ROOT), *files], capture_output=True, text=True, check=True).stdout)  # noqa: S603
        for item, tint, f in zip(items, tints, files, strict=True):
            Path(f).unlink()
            if tint:
                item["tint"] = tint
    hero = {**items[0], "backdrop": None}
    return {"hero": hero, "for_you": items[:8], "explore": items[8:], "personalized": True, "stale": False}, posters


ANSWERS = {
    "/api/auth/session": {"authenticated": True, "setup_required": False, "username": "sbx-member", "csrf_token": "x", "admin": False},
    "/api/follows": [], "/api/follows/new": [], "/api/entertainment/watchlist": [], "/api/playback": [],
    "/api/library": {"items": [], "total": 0, "page": 1, "page_size": 24},
    "/api/health": {"counts": {"ok": 0, "warning": 0, "bad": 0, "unreadable": 0, "unchecked": 0}, "total": 0, "version": 1, "checking": None, "items": []},
    "/api/system/status": {"version": "test", "qbittorrent": "ok", "storage": [], "min_free_bytes": 0, "index": {"running": False, "items": 0}, "sources": {"checked": 0, "failing": []}, "legal_notice": ""},
}

PHONE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 3, "is_mobile": True, "has_touch": True}
DESKTOP = {"viewport": {"width": 1440, "height": 900}, "device_scale_factor": 1}
TV = {"viewport": {"width": 1920, "height": 1080}, "device_scale_factor": 1}


class World:
    def __init__(self, static: Path, home: dict, posters: dict[str, bytes]):
        self.static, self.home, self.posters = static, home, posters
        self.requests: list[str] = []

    def handle(self, route):
        url = urlsplit(route.request.url)
        if f"{url.scheme}://{url.netloc}" != ORIGIN:
            return route.abort()
        path = url.path
        if path in self.posters:
            return route.fulfill(status=200, body=self.posters[path], content_type="image/jpeg")
        if path == "/" or path.startswith("/static/"):
            file = self.static / ("index.html" if path == "/" else path[len("/static/"):])
            if file.is_file():
                kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                return route.fulfill(status=200, body=file.read_bytes(), content_type=kind)
        if path == "/api/entertainment/recommendations":
            return route.fulfill(status=200, json=self.home)
        if path in ANSWERS:
            return route.fulfill(status=200, json=ANSWERS[path])
        self.requests.append(path)
        return route.fulfill(status=404, json={"detail": "not here"})


def open_home(browser, world: World, profile: dict, errors: list[str]):
    ctx = browser.new_context(**profile)
    page = ctx.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "404" not in m.text else None)
    page.route("**/*", world.handle)
    page.goto(f"{ORIGIN}/#/home")
    page.wait_for_selector("#home-shelves .card")
    page.wait_for_function("[...document.querySelectorAll('#home-shelves .poster img')].every((i) => i.complete)")
    page.wait_for_timeout(600)
    return ctx, page


def shelf_clip(page, card_selector: str, pad_x: int = 140, pad_top: int = 90, pad_bottom: int = 110) -> dict:
    """A screenshot rectangle around a card and its row, in page coordinates, kept inside the viewport."""
    box = page.eval_on_selector(card_selector, "e => { const r = e.getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height}; }")
    vw = page.viewport_size["width"]
    x0, x1 = max(0, box["x"] - pad_x), min(vw, box["x"] + box["w"] + pad_x)
    y0 = max(0, box["y"] - pad_top)
    return {"x": x0, "y": y0, "width": x1 - x0, "height": min(page.viewport_size["height"] - y0, box["h"] + pad_top + pad_bottom)}


def run(engine: str, static: Path, out: Path, label: str, prefix: str, with_tint: bool, shots: set[str]) -> int:
    from playwright.sync_api import sync_playwright

    home, posters = catalog(with_tint)
    world = World(static, home, posters)
    errors: list[str] = []
    name = lambda part: str(out / f"{prefix}-{label}-{engine}-{part}.png")  # noqa: E731
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=CHROME) if engine == "chrome" and CHROME else p.chromium.launch() if engine == "chrome" else p.webkit.launch()
        try:
            if "hover" in shots:
                ctx, page = open_home(browser, world, DESKTOP, errors)[:2]
                page.evaluate("document.querySelector('#home-shelves').scrollIntoView()")
                page.wait_for_timeout(300)
                page.screenshot(path=name("0-home-rest"))
                for row, tag in ((0, "dark"), (1, "bright")):
                    for which, pick in (("a", 2), ("b", 5)):
                        sel = f"#home-shelves .shelf:nth-of-type({row + 1}) .card:nth-of-type({pick})"
                        if page.query_selector(sel) is None:
                            sel = f"#home-shelves .shelf:nth-of-type({row + 1}) .rail > :nth-child({pick}) .card, #home-shelves .shelf:nth-of-type({row + 1}) .rail > .card:nth-child({pick})"
                        page.hover(sel)
                        page.wait_for_timeout(700)
                        page.screenshot(path=name(f"hover-{tag}-{which}"))
                        page.screenshot(path=name(f"hover-{tag}-{which}-crop"), clip=shelf_clip(page, sel))
                page.mouse.move(2, 2)
                ctx.close()
            if "named" in shots:  # the coloured dark posters (navy, plum, green, rust) and a few bright ones, by card index
                ctx, page = open_home(browser, world, DESKTOP, errors)[:2]
                page.evaluate("document.querySelector('#home-shelves').scrollIntoView()")
                page.wait_for_timeout(300)
                cards = page.locator("#home-shelves .rail .card")
                for index, tag in ((0, "navy"), (2, "plum"), (3, "green"), (5, "rust"), (11, "neon"), (9, "citrus")):
                    card = cards.nth(index)
                    card.hover()
                    page.wait_for_timeout(700)
                    page.screenshot(path=name(f"hover-{tag}"), clip=shelf_clip(page, "#home-shelves .card:hover"))
                page.mouse.move(2, 2)
                ctx.close()
            if "focus" in shots:  # the keyboard or a TV remote (arrow keys) on a card, at a laptop's size and a TV's
                for tag, profile in (("focus", DESKTOP), ("tv", TV)):
                    ctx, page = open_home(browser, world, profile, errors)[:2]
                    page.evaluate("document.querySelector('#home-shelves').scrollIntoView()")
                    page.keyboard.press("Tab")
                    page.focus("#home-shelves .rail .card >> nth=8")  # the bright row's first card
                    for _ in range(2):
                        page.keyboard.press("ArrowRight")
                        page.wait_for_timeout(120)
                    page.wait_for_timeout(700)
                    sel = "#home-shelves .card:focus-visible"
                    if page.query_selector(sel):
                        page.screenshot(path=name(f"{tag}-key-bright"), clip=shelf_clip(page, sel))
                        page.screenshot(path=name(f"{tag}-key-bright-full"))
                    page.focus("#home-shelves .rail .card >> nth=0")
                    page.keyboard.press("ArrowRight")
                    page.wait_for_timeout(700)
                    if page.query_selector(sel):
                        page.screenshot(path=name(f"{tag}-key-dark"), clip=shelf_clip(page, sel))
                    ctx.close()
            if "phone" in shots:  # no hover: the card under the finger lights while it is pressed, nothing at rest
                ctx, page = open_home(browser, world, PHONE, errors)[:2]
                page.evaluate("document.querySelector('#home-shelves').scrollIntoView()")
                page.wait_for_timeout(400)
                page.screenshot(path=name("phone-rest"))
                for tag, nth in (("bright", 9), ("dark", 2)):
                    sel = page.locator("#home-shelves .rail .card").nth(nth)
                    sel.scroll_into_view_if_needed()
                    page.wait_for_timeout(300)
                    box = sel.bounding_box()
                    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                    page.mouse.down()
                    page.wait_for_timeout(700)
                    page.screenshot(path=name(f"phone-press-{tag}"))
                    page.mouse.move(2, 2)
                    page.mouse.up()
                    page.wait_for_timeout(300)
                ctx.close()
        finally:
            browser.close()
    print(json.dumps({"engine": engine, "label": label, "errors": errors, "unanswered": sorted(set(world.requests))}))
    return 1 if errors else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--static", default=str(ROOT / "app" / "static"))
    ap.add_argument("--label", default="after")
    ap.add_argument("--prefix", default="00")
    ap.add_argument("--tint", action="store_true")
    ap.add_argument("--engines", default="chrome,webkit")
    ap.add_argument("--shots", default="hover,focus,phone")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    out.chmod(0o700)
    return max(run(e, Path(a.static), out, a.label, a.prefix, a.tint, set(a.shots.split(","))) for e in a.engines.split(","))


if __name__ == "__main__":
    sys.exit(main())
