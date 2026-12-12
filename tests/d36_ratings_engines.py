#!/usr/bin/env python3
"""Day 36 ratings in Chrome AND WebKit (Playwright): the real web app, every API answer canned, at 390x844, 1280x800 and 1920x1080.

The CI check is tests/d36_ratings_browser.cjs (Chrome, no Playwright). This is the manual gate and the screenshot tool for the
second engine (docs/UI.md "Day 36: ratings"). It checks, per engine and size, with no console or page error: the title page's
badge (rated, then unrated), the rating card at the first frame (inside the player, over neither the head nor the controls,
gone after 4 s, never shown for an unrated title) and the administrator's Settings Ratings card, and shoots each in the dark theme.

    python3 tests/d36_ratings_engines.py --out DIR [--engines chrome,webkit] [--sizes phone,desktop,tv]

Dark-theme shots are ``OUT/ratings-ENGINE-SIZE-NAME.png``. Not part of CI: it prints what it measured and exits 1 on a failed check.
A WebKit build that cannot decode the WebM film gets the card from a dispatched ``playing`` event (said in the output).
"""

from __future__ import annotations

import argparse
import mimetypes
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://clearstream.test"
STATIC = ROOT / "app" / "static"
CHROME = next((p for p in ("/opt/google/chrome/chrome", "/usr/bin/google-chrome") if os.path.exists(p)), None)
WEBM = re.search(r"const WEBM = '([^']+)'", (ROOT / "tests" / "d36_ratings_browser.cjs").read_text()).group(1)
SIZES = {"phone": {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True, "has_touch": True},
         "desktop": {"viewport": {"width": 1280, "height": 800}, "device_scale_factor": 1},
         "tv": {"viewport": {"width": 1920, "height": 1080}, "device_scale_factor": 1}}
ART = "data:image/svg+xml," + quote('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#1b2a44"/><stop offset="1" stop-color="#3a1f3d"/></linearGradient></defs><rect width="1280" height="720" fill="url(#g)"/></svg>')


def film(ident: str, **extra) -> dict:
    return {"id": ident, "kind": "movie", "title": "Harbor Lights", "year": "2016", "rating": "7.4", "runtime": "120 min",
            "description": "A ferry pilot takes one last crossing.", "poster": ART, "backdrop": ART, "genres": ["Drama"], "cast": [], "directors": [],
            "country": "", "episodes": [], "trailer": None, "certification": "", "descriptors": [], **extra}


RATED = film("tt1000001", certification="PG-13", descriptors=["language", "violence"])
BARE = film("tt1000002", title="Quiet Hours")
SESSION = {"authenticated": True, "setup_required": False, "username": "sbx-member", "csrf_token": "x", "admin": False, "ratings": "all", "accounts": []}
MEDIA = {"id": 42, "title": "Harbor.Lights.mkv", "rel_path": "Films/Harbor.Lights.mkv", "kind": "video", "size": 2e9, "mime": "video/mp4", "mtime": 1}
INFO = {"mode": "direct", "reason": "Plays as it is", "duration": 5844, "video": {"codec": "h264"}, "convertible": True, "audio": [{"codec": "aac", "channels": 2}]}
ACCOUNTS = {"accounts": [{"username": "sbx-admin", "role": "admin", "ratings": "all"}, {"username": "kid", "role": "member", "ratings": "kids"},
                         {"username": "mum", "role": "member", "ratings": "all"}], "ratings_pin": True, "ratings_source": True, "errors": [], "unattributed_downloads": 0}
BASE = {"/api/auth/session": SESSION, "/api/follows": [], "/api/follows/new": [], "/api/entertainment/watchlist": [], "/api/playback": [],
        "/api/entertainment/title/movie/tt1000001": RATED, "/api/entertainment/title/movie/tt1000002": BARE,
        "/api/entertainment/recommendations": {"hero": RATED, "for_you": [RATED, BARE], "explore": [], "personalized": True, "stale": False},
        "/api/library": {"items": [], "total": 0, "page": 1, "page_size": 24},
        "/api/system/status": {"version": "test", "qbittorrent": "ok", "storage": [], "min_free_bytes": 0, "index": {"running": False, "items": 0}, "sources": {"checked": 0, "failing": []}},
        "/api/media/42": MEDIA, "/api/media/42/playback-info": INFO, "/api/playback/42": {"position": 0, "duration": 0},
        "/api/media/42/display": {"title": "Harbor Lights", "kind": "movie", "certification": "PG-13", "descriptors": ["language", "violence"]}}
INIT = f"""(() => {{
  const url = 'data:video/webm;base64,{WEBM}', d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  Object.defineProperty(HTMLMediaElement.prototype, 'src', {{ configurable: true, get() {{ return d.get.call(this); }},
    set(v) {{ d.set.call(this, String(v).includes('/stream') ? url : v); }} }});
}})();"""


class World:
    def __init__(self, answers: dict):
        self.answers = {**BASE, **answers}

    def handle(self, route):
        url = urlsplit(route.request.url)
        if f"{url.scheme}://{url.netloc}" != ORIGIN:
            return route.abort()
        if url.path == "/" or url.path.startswith("/static/"):
            file = STATIC / ("index.html" if url.path == "/" else url.path[len("/static/"):])
            if file.is_file():
                return route.fulfill(status=200, body=file.read_bytes(), content_type=mimetypes.guess_type(file.name)[0] or "application/octet-stream")
        if url.path in self.answers:
            return route.fulfill(status=200, json=self.answers[url.path])
        return route.fulfill(status=404, json={"detail": "not here"})


def page_for(browser, size: str, answers: dict, errors: list[str]):
    ctx = browser.new_context(**SIZES[size], color_scheme="dark")
    page = ctx.new_page()
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("console", lambda m: errors.append(f"console: {m.text}") if m.type == "error" and "404" not in m.text else None)
    page.add_init_script(INIT)
    page.route("**/*", World(answers).handle)
    return ctx, page


def overlap(a: dict, b: dict) -> bool:
    return a["x"] < b["x"] + b["width"] and b["x"] < a["x"] + a["width"] and a["y"] < b["y"] + b["height"] and b["y"] < a["y"] + a["height"]


def run(engine: str, sizes: list[str], out: Path) -> int:
    from playwright.sync_api import sync_playwright

    failed: list[str] = []
    errors: list[str] = []

    def check(ok: bool, what: str) -> None:
        print(("  ok   " if ok else "  FAIL ") + what)
        if not ok:
            failed.append(f"{engine}: {what}")

    with sync_playwright() as p:
        browser = (p.chromium.launch(executable_path=CHROME, args=["--autoplay-policy=no-user-gesture-required"]) if engine == "chrome" and CHROME
                   else p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"]) if engine == "chrome" else p.webkit.launch())
        for size in sizes:
            print(f"{engine} {size}")
            shot = lambda page, name, size=size: page.screenshot(path=str(out / f"ratings-{engine}-{size}-{name}.png"))  # noqa: E731
            # 1. the title page: the badge, then none
            ctx, page = page_for(browser, size, {}, errors)
            page.goto(f"{ORIGIN}/#/title/movie/tt1000001")
            page.wait_for_selector("#title-dialog[open] .meta-row [role=img]")
            badge = page.eval_on_selector("#title-dialog .meta-row [role=img]", "e => [e.textContent, e.title]")
            check(badge == ["PG-13", "Rated PG-13: language, violence"], f"title page badge {badge}")
            page.wait_for_timeout(600)
            shot(page, "title-badge")
            ctx.close()
            ctx, page = page_for(browser, size, {}, errors)
            page.goto(f"{ORIGIN}/#/title/movie/tt1000002")
            page.wait_for_selector("#title-dialog[open] .meta-row")
            check(page.locator("#title-dialog .meta-row [role=img]").count() == 0, "an unrated title has no badge")
            ctx.close()
            # 2. the rating card
            ctx, page = page_for(browser, size, {}, errors)
            page.goto(f"{ORIGIN}/#/watch/42")
            page.wait_for_function("document.querySelector('dialog[open] .player-stage video')?.readyState >= 2", timeout=15000)
            played = page.evaluate("(async () => { const v = document.querySelector('dialog[open] .player-stage video'); v.loop = true; try { await v.play(); return true; } catch { return false; } })()")
            if not played:
                print("  note the film could not play here: the card is driven by a dispatched 'playing' event")
                page.evaluate("document.querySelector('dialog[open] .player-stage video').dispatchEvent(new Event('playing'))")
            page.wait_for_selector(".rating-card", timeout=8000)
            page.wait_for_timeout(500)
            info = page.evaluate("""() => { const c = document.querySelector('.rating-card').getBoundingClientRect(), f = document.querySelector('.player-frame').getBoundingClientRect();
              const parts = [...document.querySelectorAll('.player-head > *, .player-controls, .player-center')].map((e) => ({ name: e.className, ...e.getBoundingClientRect().toJSON() })).filter((r) => r.width && r.height);
              return { card: c.toJSON(), frame: f.toJSON(), parts, role: document.querySelector('.rating-card').getAttribute('role'), events: getComputedStyle(document.querySelector('.rating-card')).pointerEvents }; }""")
            card, frame = info["card"], info["frame"]
            check(card["x"] >= frame["x"] and card["x"] + card["width"] <= frame["x"] + frame["width"] and card["y"] >= frame["y"], "the card is inside the player")
            check(not any(overlap(card, part) for part in info["parts"]), "the card is over neither the head nor the controls")
            check(info["role"] == "status" and info["events"] == "none", "role=status, pointer-events none")
            shot(page, "rating-card")
            page.wait_for_function("!document.querySelector('.rating-card')", timeout=8000)
            check(True, "the card is gone after its 4 s")
            ctx.close()
            ctx, page = page_for(browser, size, {"/api/media/42/display": {"title": "Quiet Hours", "kind": "movie"}}, errors)
            page.goto(f"{ORIGIN}/#/watch/42")
            page.wait_for_selector("dialog[open] .player-stage video", state="attached", timeout=15000)
            page.evaluate("document.querySelector('dialog[open] .player-stage video').dispatchEvent(new Event('playing'))")
            page.wait_for_timeout(1500)
            check(page.locator(".rating-card").count() == 0, "no card for an unrated title")
            ctx.close()
            # 3. Settings, Ratings, as the administrator
            ctx, page = page_for(browser, size, {"/api/auth/session": {**SESSION, "admin": True, "username": "sbx-admin"}, "/api/admin/accounts": ACCOUNTS}, errors)
            page.goto(f"{ORIGIN}/#/system")
            page.wait_for_selector("#ratings-kid", timeout=15000)
            check(page.eval_on_selector("#ratings-kid", "e => e.value") == "kids", "Settings shows kid at Kids")
            page.eval_on_selector("#ratings-kid", "e => e.scrollIntoView({block: 'center'})")
            page.wait_for_timeout(500)
            shot(page, "settings-ratings")
            ctx.close()
        browser.close()
    bad = [e for e in errors if e]
    check(not bad, f"no console or page errors ({len(bad)}){': ' + bad[0] if bad else ''}")
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--engines", default="chrome,webkit")
    ap.add_argument("--sizes", default="phone,desktop,tv")
    args = ap.parse_args()
    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    return max(run(e, args.sizes.split(","), out) for e in args.engines.split(","))


if __name__ == "__main__":
    sys.exit(main())
