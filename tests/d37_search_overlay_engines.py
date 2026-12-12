#!/usr/bin/env python3
"""Day 37 search over Home, in Chrome AND WebKit (Playwright), at 320, 390 and 430 px phones (docs/UI.md "Day 37: search
owns the screen"). The real web app, every API answer canned, nothing leaves the machine.

The owner, on the iPhone app: the genre pills drew over the search suggestions and Home's Continue card competed with
them. With the box focused and "mr" typed, this checks at each width and engine:

  H  hit-testing: every point over the open suggestions finds the suggestions (no Home element above them)
  B  the backdrop is on: a scrim over Home (blurred, or dimmed where backdrop-filter is missing) carrying the grain
  C  the title's colour splash still shows through it (the band under the list holds clearly red pixels)
  T  a tap on the backdrop leaves search (box blurred, list closed, scrim gone) and opens nothing behind it
  Q  so does a tap straight after the last key, while its lookup is still pending
  E  no console error

    python3 tests/d37_search_overlay_engines.py [--static DIR] [--out DIR] [--engines chrome,webkit]

``--static`` serves another app/static (the base's, for the fail-before run and the "before" shots). ``--out`` writes a
390 px screenshot per engine. A manual gate (CI has no Playwright); tests/d37_search_overlay.cjs is CI's Chrome check.
Exits 1 on any failure.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://clearstream.test"
NOW = time.time()
# A strongly red backdrop, as the owner's screenshot had: the phone hero's glow is this art, blurred.
HERO_ART = (b'<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><defs><radialGradient id="g" cx="40%" cy="40%">'
            b'<stop offset="0" stop-color="#ff3030"/><stop offset="1" stop-color="#7a0010"/></radialGradient></defs>'
            b'<rect width="1280" height="720" fill="url(#g)"/><circle cx="900" cy="300" r="180" fill="#ffb0a0"/></svg>')
POSTER = (b'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450"><rect width="300" height="450" fill="#234"/>'
          b'<circle cx="150" cy="180" r="80" fill="#6af"/></svg>')
HERO = {"id": "tt0000001", "kind": "series", "title": "Red Planet Hour", "year": "2020", "rating": "8.1", "runtime": "45 min",
        "description": "A show.", "poster": f"{ORIGIN}/art/p0.svg", "backdrop": f"{ORIGIN}/art/hero.svg", "genres": ["Sci-Fi"],
        "cast": [], "directors": [], "country": "", "episodes": [], "trailer": None, "reason": "Popular"}
PICKS = [{**HERO, "id": f"tt00001{n:02d}", "title": f"Pick {n}", "backdrop": None, "poster": f"{ORIGIN}/art/p{n}.svg"} for n in range(1, 9)]
HITS = {"movie": [{"id": "tt100", "kind": "movie", "title": "Mr. Nobody", "year": "2009", "poster": None, "match": "prefix", "popularity": 5}],
        "series": [{"id": "tt200", "kind": "series", "title": "Mr. Robot", "year": "2015", "poster": None, "match": "prefix", "popularity": 9},
                   {"id": "tt201", "kind": "series", "title": "Mr Halfway", "year": "2018", "poster": None, "match": "prefix", "popularity": 4},
                   {"id": "tt202", "kind": "series", "title": "Mr. Sunshine", "year": "2011", "poster": None, "match": "prefix", "popularity": 2}],
        "library": []}
MEDIA = {"id": 7, "title": "Show.S01E05.mkv", "kind": "video", "mime": "video/x-matroska", "size": 1, "mtime": 1}
CONTINUE = [{"media": MEDIA, "position": 400, "duration": 1300, "played_at": NOW - 240,
             "display": {"title": "Cartoon Show", "subtitle": "S1 E5 · An Episode", "kind": "series", "title_id": "tt0000009"}}]
ANSWERS = {
    "/api/auth/session": {"authenticated": True, "setup_required": False, "username": "sbx-member", "csrf_token": "x", "admin": False},
    "/api/follows": [], "/api/follows/new": [], "/api/entertainment/watchlist": [], "/api/playback": CONTINUE,
    "/api/library": {"items": [], "total": 0, "page": 1, "page_size": 24},
    "/api/entertainment/recommendations": {"hero": HERO, "for_you": PICKS, "explore": PICKS[::-1], "personalized": True, "stale": False},
    "/api/entertainment/suggest": HITS,
    "/api/health": {"counts": {"ok": 0, "warning": 0, "bad": 0, "unreadable": 0, "unchecked": 0}, "total": 0, "version": 1, "checking": None, "items": []},
    "/api/system/status": {"version": "test", "qbittorrent": "ok", "storage": [], "min_free_bytes": 0, "index": {"running": False, "items": 0},
                           "sources": {"checked": 0, "failing": []}, "legal_notice": ""},
}
WIDTHS = (320, 390, 430)

# In the page: the open list's area, sampled on a grid; what is on top at each point, and what the backdrop is.
PROBE = """() => {
  const list = document.querySelector('#search-suggest'), r = list.getBoundingClientRect();
  const misses = [];
  for (let y = r.top + 4; y < r.bottom - 4; y += 12) for (let x = r.left + 4; x < r.right - 4; x += 12) {
    const el = document.elementFromPoint(x, y);
    if (!list.contains(el)) misses.push(`${Math.round(x)},${Math.round(y)} ${el?.tagName}.${el?.className}`);
  }
  const scrim = document.querySelector('.search-scrim'), cs = scrim && getComputedStyle(scrim);
  return { open: !list.hidden, rect: [r.left, r.top, r.width, r.height], misses: misses.slice(0, 5), missCount: misses.length,
           scrim: cs ? { display: cs.display, opacity: cs.opacity, backdrop: cs.backdropFilter || cs.webkitBackdropFilter || 'none',
                         image: cs.backgroundImage, color: cs.backgroundColor, z: cs.zIndex } : null };
}"""


def handler(static: Path, unanswered: list[str]):
    def handle(route):
        url = urlsplit(route.request.url)
        if f"{url.scheme}://{url.netloc}" != ORIGIN:
            return route.abort()
        path = url.path
        if path == "/api/entertainment/art":  # the art proxy (artAttrs): the page asks for every http(s) art through it
            path = urlsplit(parse_qs(url.query).get("u", [""])[0]).path
        if path == "/art/hero.svg":
            return route.fulfill(status=200, body=HERO_ART, content_type="image/svg+xml")
        if path.startswith("/art/"):
            return route.fulfill(status=200, body=POSTER, content_type="image/svg+xml")
        if path == "/" or path.startswith("/static/"):
            file = static / ("index.html" if path == "/" else path[len("/static/"):])
            if file.is_file():
                return route.fulfill(status=200, body=file.read_bytes(), content_type=mimetypes.guess_type(file.name)[0] or "application/octet-stream")
        if path == "/api/entertainment/catalog":
            kind = parse_qs(url.query).get("kind", ["movie"])[0]
            return route.fulfill(status=200, json={"items": HITS.get(kind, []), "corrected": None})
        if path in ANSWERS:
            return route.fulfill(status=200, json=ANSWERS[path])
        unanswered.append(path)
        return route.fulfill(status=404, json={"detail": "not here"})
    return handle


def tinted(rgb: tuple[int, int, int]) -> bool:
    """The colour splash shows: the pixel is clearly red (the hero art's hue), not a flat grey/black."""
    r, g, b = rgb
    return r >= 40 and r - max(g, b) >= 24


def run(engine: str, static: Path, out: Path | None, label: str) -> list[str]:
    from playwright.sync_api import sync_playwright
    problems: list[str] = []

    def check(ok: bool, what: str) -> None:
        print(("ok   " if ok else "FAIL ") + f"[{engine}] {what}")
        if not ok:
            problems.append(f"[{engine}] {what}")

    with sync_playwright() as p:
        browser = (p.chromium if engine == "chrome" else p.webkit).launch()
        try:
            for width in WIDTHS:
                unanswered: list[str] = []
                errors: list[str] = []
                ctx = browser.new_context(viewport={"width": width, "height": 844}, device_scale_factor=2, is_mobile=engine == "chrome",
                                          has_touch=True, color_scheme="dark")
                page = ctx.new_page()
                page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" and "404" not in m.text else None)
                page.route("**/*", handler(static, unanswered))
                page.goto(f"{ORIGIN}/#/home")
                page.wait_for_selector(".view-home .home-chips .chip, .view-home .home-chips button", timeout=15000)
                page.wait_for_selector(".continue-wrap", timeout=15000)
                page.wait_for_timeout(700)  # the hero's art and glow
                # At rest: while Home's entry animation runs the view is its own stacking context (the owner sees it settled).
                page.wait_for_function("(() => { const v = getComputedStyle(document.querySelector('#view-home'));"
                                       " return v.opacity === '1' && v.transform === 'none'; })()")
                page.click("#global-q")
                page.keyboard.type("mr", delay=60)
                page.wait_for_selector("#search-suggest:not([hidden]) [role=option]", timeout=10000)
                page.wait_for_timeout(450)  # the backdrop's fade
                probe = page.evaluate(PROBE)
                check(probe["open"], f"{width}px suggestions open")
                check(probe["missCount"] == 0, f"{width}px H nothing over the suggestions ({probe['missCount']} points covered: {probe['misses']})")
                s = probe["scrim"]
                on = bool(s) and s["display"] != "none" and float(s["opacity"]) > 0.9
                check(on and ("blur" in s["backdrop"] or s["color"] not in ("rgba(0, 0, 0, 0)", "transparent")),
                      f"{width}px B backdrop over Home (blur or dim): {s}")
                check(on and "grain" in (s["image"] if s else ""), f"{width}px B the backdrop carries the grain")
                # C: the hero's red glow, under the backdrop, still shows below the list.
                shot = page.screenshot()
                from io import BytesIO

                from PIL import Image
                img = Image.open(BytesIO(shot)).convert("RGB")
                r = probe["rect"]
                top = int((r[1] + r[3] + 10) * 2)  # a band 10-160 px under the list, the hero's glow behind the backdrop
                band = [img.getpixel((x, y)) for y in range(top, min(img.height, top + 300), 20) for x in range(0, img.width, 8)]
                red = max(band, key=lambda px: px[0] - max(px[1], px[2]))
                check(tinted(red), f"{width}px C colour splash shows through under the list: reddest {red}")
                if out:
                    page.screenshot(path=str(out / f"d37-{label}-{engine}-{width}.png"))
                # T: a tap on the backdrop leaves search and opens nothing under it.
                if on:
                    page.mouse.click(width / 2, 800)  # near the foot: a late answer can grow the list under a nearer point
                    page.wait_for_timeout(400)
                    after = page.evaluate("() => ({ focused: document.activeElement?.id, open: !document.querySelector('#search-suggest').hidden,"
                                          " scrim: getComputedStyle(document.querySelector('.search-scrim')).display, hash: location.hash,"
                                          " dialog: !!document.querySelector('dialog[open]') })")
                    check(after["focused"] != "global-q" and not after["open"] and after["scrim"] == "none"
                          and after["hash"] == "#/home" and not after["dialog"], f"{width}px T a tap on the backdrop leaves search: {after}")
                # Q: a tap straight after the last key (the lookup still pending) leaves search for good (desk review of r2).
                page.fill("#global-q", "")
                page.click("#global-q")
                page.keyboard.type("mr", delay=30)
                page.mouse.click(width / 2, 800)
                page.wait_for_timeout(1000)  # past SUGGEST_WAIT_MS and the lookups
                quick = page.evaluate("() => ({ focused: document.activeElement?.id, open: !document.querySelector('#search-suggest').hidden,"
                                      " scrim: getComputedStyle(document.querySelector('.search-scrim')).display })")
                check(quick["focused"] != "global-q" and not quick["open"] and quick["scrim"] == "none", f"{width}px Q a quick tap away leaves search: {quick}")
                check(not errors, f"{width}px E no console errors {errors[:3]}")
                ctx.close()
        finally:
            browser.close()
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--static", default=str(ROOT / "app" / "static"))
    ap.add_argument("--out")
    ap.add_argument("--label", default="after")
    ap.add_argument("--engines", default="chrome,webkit")
    a = ap.parse_args()
    out = Path(a.out) if a.out else None
    if out:
        out.mkdir(mode=0o700, parents=True, exist_ok=True)
    problems = [p for e in a.engines.split(",") for p in run(e, Path(a.static), out, a.label)]
    print(json.dumps({"problems": len(problems)}))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
