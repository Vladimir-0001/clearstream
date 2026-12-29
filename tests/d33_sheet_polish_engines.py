#!/usr/bin/env python3
"""Day 33 sheet polish in Chrome AND WebKit (Playwright), phone size, the real web app with every API answer canned.

The CI check is tests/d33_sheet_polish_browser.cjs (Chrome, no Playwright needed). This is the manual gate for the second
engine (docs/UI.md "Day 33: the series sheet, polished"): the same four findings, in Chrome and in Safari's engine
(Playwright's WebKit on Linux, which is not iOS: docs/SANDBOX.md "Day 10"), with a screenshot of each state.

    python3 tests/d33_sheet_polish_engines.py [--static DIR] [--out DIR] [--engines chrome,webkit]

``--static`` serves another app/static (the code before this change, for the "before" shots). Exit 0 when every check
holds, 1 otherwise; every check is printed ``PASS``/``FAIL`` with the measured values, so a failing "before" run reads
the reason. The shots go to ``--out`` (created 0700) as ``ENGINE-NAME.png``.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://clearstream.test"
CHROME = next((p for p in ("/opt/google/chrome/chrome", "/usr/bin/google-chrome") if os.path.exists(p)), None)

SHOW = {
    "id": "tt0903747", "kind": "series", "title": "Breaking Bad", "year": "2008",
    "description": "A teacher turns to a new trade. It goes on from here.", "poster": None, "backdrop": None,
    "genres": ["Crime"], "cast": ["Bryan Cranston"], "directors": [], "runtime": "49 min",
    "episodes": [{"season": 1, "episode": n, "title": f"Episode {n}", "released": f"2008-01-0{n}",
                  "overview": "Walt and Jesse attempt to tie up loose ends. The desperate situation gets more complicated "
                              "with the flip of a coin. Skyler becomes suspicious."} for n in range(1, 8)]
    + [{"season": 2, "episode": 1, "title": "Seven Thirty-Seven", "released": "2009-03-08", "overview": "Words."}],
}
MEDIA = {"id": 1, "title": "S01E01.mp4", "kind": "video", "mime": "video/mp4", "size": 1e9, "mtime": 1e9,
         "rel_path": "S01E01.mp4", "has_poster": False, "browser_playable": True}
AVAIL = {"partial": False, "local": [{"season": 1, "episodes": [1], "media": MEDIA}], "downloads": [], "downloads_error": None,
         "network": None, "indexing": False, "checked_at": 0, "version": "v1",
         "summary": {"seasons": 2, "ready": 1, "specials_ready": 0, "missing": 7, "downloading": 0, "upcoming": 0,
                     "unknown": 0, "total": 8, "complete": False}}
FILM = {"id": "tt8100021", "kind": "movie", "title": "Lone Attic", "year": "1990", "poster": None}
DEFAULTS = {
    "/api/auth/session": {"authenticated": True, "setup_required": False, "username": "sbx-member", "csrf_token": "x", "admin": False},
    "/api/follows": [], "/api/follows/new": [], "/api/entertainment/watchlist": [], "/api/playback": [],
    "/api/entertainment/recommendations": {"hero": None, "rows": []},
    "/api/library": {"items": [], "total": 0, "page": 1, "page_size": 24},
    "/api/health": {"counts": {"ok": 0, "warning": 0, "bad": 0, "unreadable": 0, "unchecked": 0}, "total": 0, "version": 1, "checking": None, "items": []},
    "/api/system/status": {"version": "test", "qbittorrent": "ok", "storage": [], "min_free_bytes": 0, "index": {"running": False, "items": 0}, "sources": {"checked": 0, "failing": []}, "legal_notice": ""},
    f"/api/entertainment/title/series/{SHOW['id']}": SHOW,
    f"/api/entertainment/availability/series/{SHOW['id']}": AVAIL,
    f"/api/follows/{SHOW['id']}": {"following": False},
    "/api/entertainment/suggest": {"movie": [FILM], "series": [], "library": [], "ready": True},
    "/api/entertainment/catalog": {"items": [], "has_more": False, "total": 0, "total_exact": True, "errors": [], "corrected": None},
    "/api/entertainment/title/movie/tt8100021": {**FILM, "description": "A boy.", "backdrop": None, "genres": [], "cast": [], "directors": [], "runtime": "", "episodes": []},
    "/api/entertainment/availability/movie/tt8100021": {"local": [], "downloads": [], "downloads_error": None, "network": None, "indexing": False, "checked_at": 0, "version": "v1", "summary": None},
}
SMART_ASKED = {"available": True, "account": False, "asked": False, "on": False, "line": "", "note": ""}
SMART_YES = {"available": True, "account": True, "asked": True, "on": False, "line": "", "note": ""}


class World:
    def __init__(self, static: Path, smart: dict):
        self.static, self.smart = static, smart

    def handle(self, route):
        url = urlsplit(route.request.url)
        if f"{url.scheme}://{url.netloc}" != ORIGIN:
            return route.abort()
        path = url.path
        if path == "/" or path.startswith("/static/"):
            file = self.static / ("index.html" if path == "/" else path[len("/static/"):])
            if file.is_file():
                kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                return route.fulfill(status=200, body=file.read_bytes(), content_type=kind)
        if path == f"/api/smart-get/{SHOW['id']}":
            return route.fulfill(status=200, json=self.smart)
        if path in DEFAULTS:
            return route.fulfill(status=200, json=DEFAULTS[path])
        return route.fulfill(status=404, json={"detail": "not here"})


PHONE = {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True, "has_touch": True}
BAR_ALPHA = """() => {
  const bar = document.querySelector('#title-dialog .episode-toolbar');
  const m = /rgba?\\(([^)]*)\\)/.exec(getComputedStyle(bar).backgroundColor);
  if (!m) return 0;
  const parts = m[1].split(/[ ,\\/]+/).filter(Boolean);
  return parts.length > 3 ? Number(parts[3]) : 1;
}"""
STICK = """async () => {
  const d = document.querySelector('#title-dialog'), bar = d.querySelector('.episode-toolbar');
  d.scrollTop = bar.offsetTop + 400;
  await new Promise((r) => setTimeout(() => requestAnimationFrame(() => requestAnimationFrame(r)), 400));
  const top = bar.getBoundingClientRect().top, under = d.querySelector('.sheet-bar').getBoundingClientRect().bottom;
  return Math.abs(top - under) < 2;
}"""
FITS = """() => [...document.querySelectorAll('#title-dialog .episode-toolbar select')].filter((s) => s.offsetParent).map((s) => {
  const cs = getComputedStyle(s), c = document.createElement('canvas').getContext('2d');
  c.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
  const text = s.selectedOptions[0].textContent;
  return { text, need: Math.ceil(c.measureText(text).width), room: Math.floor(s.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight)) };
})"""


def run(engine: str, static: Path, out: Path) -> list[tuple[str, bool, str]]:
    from playwright.sync_api import sync_playwright

    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str) -> None:
        results.append((f"{engine}: {name}", bool(ok), detail))

    def page_for(browser, smart, hash_, width=390):
        ctx = browser.new_context(**{**PHONE, "viewport": {"width": width, "height": 844}})
        errors: list[str] = []
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "404" not in m.text else None)
        world = World(static, smart)
        page.route("**/*", world.handle)
        page.goto(f"{ORIGIN}/{hash_}")
        page.wait_for_selector("main > section:not(#view-login):not([hidden])")
        return ctx, page, errors

    def shot(page, name: str) -> None:
        page.screenshot(path=str(out / f"{engine}-{name}.png"))

    with sync_playwright() as p:
        if engine == "chrome":
            browser = p.chromium.launch(executable_path=CHROME) if CHROME else p.chromium.launch()
        else:
            browser = p.webkit.launch()
        try:
            # 1 + 3: the sticky bar, the pickers, the two controls
            ctx, page, errors = page_for(browser, SMART_YES, f"#/title/series/{SHOW['id']}")
            page.wait_for_function("document.querySelector('#title-dialog .episode-toolbar .season-completion')?.textContent")
            page.wait_for_selector("#title-dialog .smart-row input")
            page.wait_for_timeout(500)
            shot(page, "1-sheet-top")
            rest = page.evaluate(BAR_ALPHA)
            stuck = page.evaluate(STICK)
            alpha = page.evaluate(BAR_ALPHA)
            shot(page, "2-sheet-scrolled-bar")
            check("the bar sticks under the sheet bar", stuck, f"stuck={stuck}")
            check("the stuck bar is solid", alpha >= 0.97, f"background alpha {alpha} (0.35 before)")
            fits = page.evaluate(FITS)
            check("both pickers read in full", len(fits) == 2 and all(f["need"] <= f["room"] for f in fits), json.dumps(fits))
            page.evaluate("document.querySelector('#title-dialog').scrollTop = 0")
            page.wait_for_timeout(500)
            check("at rest the bar stays see-through", page.evaluate(BAR_ALPHA) <= 0.4, f"at rest {page.evaluate(BAR_ALPHA)}; first seen {rest}")
            page.evaluate("document.querySelector('#title-dialog').scrollTop = document.querySelector('#title-dialog').scrollHeight")
            page.wait_for_timeout(500)
            shot(page, "3-sheet-bottom-controls")
            button = [t.strip() for t in page.eval_on_selector_all("#title-dialog .hero-actions button", "e => e.map(x => x.textContent)") if "Auto-get" in t]
            tick = page.inner_text("#title-dialog .smart-row label").strip()
            every = page.inner_text("#title-dialog")
            check("one name for the two controls", button == ["Auto-get"] and tick.startswith("Auto-get")
                  and "Keep this show ready" not in every, f"button {button}, tick {tick!r}")
            check("no console errors (sheet)", not errors, str(errors))
            ctx.close()

            # 1b: Chrome with a scrollbar is a 375 px sheet
            ctx, page, errors = page_for(browser, SMART_YES, f"#/title/series/{SHOW['id']}", width=375)
            page.wait_for_function("document.querySelector('#title-dialog .episode-toolbar .season-completion')?.textContent")
            page.wait_for_timeout(400)
            shot(page, "1b-sheet-375")
            fits = page.evaluate(FITS)
            check("both pickers read in full at 375 px", len(fits) == 2 and all(f["need"] <= f["room"] for f in fits), json.dumps(fits))
            ctx.close()

            # 2: the smart question
            ctx, page, errors = page_for(browser, SMART_ASKED, f"#/title/series/{SHOW['id']}")
            page.wait_for_function("document.querySelector('#title-dialog .smart-row')?.textContent.includes('?')")
            page.evaluate("document.querySelector('#title-dialog .smart-row').scrollIntoView({block: 'center'})")
            page.wait_for_timeout(400)
            shot(page, "4-smart-ask")
            text = " ".join(page.inner_text("#title-dialog .smart-row").split())
            check("the question is short and keeps the rights note", len(text) <= 160 and "NAS" not in text
                  and "right to download" in text, f"{len(text)} characters: {text}")
            check("no console errors (question)", not errors, str(errors))
            ctx.close()

            # 4: stale search text
            ctx, page, errors = page_for(browser, SMART_YES, "#/home")
            page.click("#global-q")
            page.fill("#global-q", "lone attic")
            page.wait_for_selector("#search-suggest:not([hidden]) .suggest-option")
            page.click("#search-suggest .suggest-option")
            page.wait_for_selector("#title-dialog[open]")
            page.evaluate("document.querySelector('#title-dialog .dialog-close').click()")
            page.wait_for_function("!document.querySelector('#title-dialog[open]')")
            page.wait_for_timeout(500)
            shot(page, "5-home-after-suggestion")
            value = page.evaluate("[...document.querySelectorAll('#global-q, #search-page-q')].find((i) => i.offsetParent)?.value")
            check("Home's search box is empty after a suggestion's sheet closes", value == "", f"box reads {value!r}")
            check("no console errors (search)", not errors, str(errors))
            ctx.close()
        finally:
            browser.close()
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--static", default=str(ROOT / "app" / "static"))
    ap.add_argument("--out", default="/dev/shm/d33-sheet-shots")
    ap.add_argument("--engines", default="chrome,webkit")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    bad = 0
    for engine in a.engines.split(","):
        for name, ok, detail in run(engine, Path(a.static), out):
            bad += not ok
            print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
