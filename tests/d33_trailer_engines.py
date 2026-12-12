#!/usr/bin/env python3
"""Day 33 trailer frame in Chrome AND WebKit (Playwright), laptop and phone size, the real web app, every answer canned.

The CI check is tests/d33_trailer_frame.cjs (Chrome, no Playwright needed). This is the manual gate for the second engine
(docs/UI.md "Day 33: the trailer is its picture"): Safari's engine (Playwright's WebKit on Linux, which is not iOS:
docs/SANDBOX.md "Day 10") must show the same frame, with the YouTube player stood in for by a local page that speaks the
player's protocol (it answers "listening" with onStateChange 1 after 0.8 s). No request leaves the machine.

    python3 tests/d33_trailer_engines.py [--static DIR] [--out DIR] [--prefix NAME] [--engines chrome,webkit]

``--static`` serves another app/static (the code before this change, for the "before" shots). Exit 0 when every check holds,
1 otherwise; every check prints ``PASS``/``FAIL`` with its measured values. The shots go to ``--out`` (created 0700) as
``PREFIX-ENGINE-KIND-loading.png`` (the player not yet playing), ``-playing.png`` and ``-silent.png`` (a player that never
speaks: after 8 s the backdrop stays with one calm line and the "Watch on YouTube" link, never a black box).
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://clearstream.test"
CHROME = next((p for p in ("/opt/google/chrome/chrome", "/usr/bin/google-chrome") if os.path.exists(p)), None)
TITLE = {"id": "tt0369339", "kind": "movie", "title": "Collateral", "year": "2004", "description": "A cab driver.",
         "poster": None, "backdrop": "https://image.example/backdrop.jpg", "rating": "", "runtime": "", "genres": [],
         "cast": [], "directors": [], "country": "", "popularity": 5, "adult": False,
         "trailer": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "episodes": [], "disambiguator": None}
DEFAULTS = {
    "/api/auth/session": {"authenticated": True, "setup_required": False, "username": "sbx-member", "csrf_token": "x", "admin": False},
    "/api/follows": [], "/api/follows/new": [], "/api/entertainment/watchlist": [], "/api/playback": [],
    "/api/entertainment/recommendations": {"hero": None, "rows": []},
    "/api/library": {"items": [], "total": 0, "page": 1, "page_size": 24},
    "/api/health": {"counts": {"ok": 0, "warning": 0, "bad": 0, "unreadable": 0, "unchecked": 0}, "total": 0, "version": 1, "checking": None, "items": []},
    "/api/system/status": {"version": "test", "qbittorrent": "ok", "storage": [], "min_free_bytes": 0, "index": {"running": False, "items": 0}, "sources": {"checked": 0, "failing": []}, "legal_notice": ""},
    f"/api/entertainment/title/movie/{TITLE['id']}": TITLE,
    f"/api/entertainment/availability/movie/{TITLE['id']}": {"local": [], "downloads": [], "downloads_error": None, "network": None, "indexing": False, "checked_at": 0, "version": "v1", "summary": None},
}
ART = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 90"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
       '<stop offset="0" stop-color="#2a6f97"/><stop offset="1" stop-color="#c9184a"/></linearGradient></defs>'
       '<rect width="160" height="90" fill="url(#g)"/><circle cx="110" cy="40" r="24" fill="#fff" opacity=".25"/></svg>')
# The player's stand-in: black, answers the page's "listening" like YouTube's player and starts "playing" after 0.8 s.
PLAYER = """<!doctype html><meta charset=utf-8><body style="margin:0;background:#000;height:100vh;overflow:hidden">
<div style="position:absolute;inset:0;background:linear-gradient(120deg,#0b3d2e,#d9a441 60%,#f3e9d2)"></div>
<script>addEventListener('message',()=>setTimeout(()=>parent.postMessage(JSON.stringify({event:'onStateChange',info:1,channel:'widget',id:1}),'*'),800))</script>"""
# A player that never speaks (blocked, offline, embedding off): the page must keep the backdrop and say so calmly.
SILENT = "<!doctype html><meta charset=utf-8><body style=\"margin:0;background:#000\">"
PROBE = """() => {
  const d = document.querySelector('dialog.trailer[open]'), f0 = d.querySelector('iframe'), frame = d.querySelector('.trailer-frame') || f0.parentElement, f = f0 || frame;
  const r = (e) => { const b = e.getBoundingClientRect(); return [b.x, b.y, b.width, b.height].map((n) => Math.round(n * 10) / 10); };
  const cs = (e) => getComputedStyle(e);
  const pad = (e) => ['Top', 'Right', 'Bottom', 'Left'].map((s) => parseFloat(cs(e)['padding' + s]) + parseFloat(cs(e)['border' + s + 'Width']));
  const p = document.createElement('div'); p.style.borderRadius = 'var(--radius-lg)'; document.body.append(p);
  const wanted = cs(p).borderTopLeftRadius; p.remove();
  const m = d.querySelector('.trailer-note'), img = frame.querySelector('img');
  return { note: m ? m.textContent : null, noteBox: m ? r(m) : null, hasIframe: !!frame.querySelector('iframe'), img: img ? r(img) : null,
    link: [...d.querySelectorAll('a')].map((a) => a.textContent), dialog: r(d), frame: r(frame), iframe: r(f), opacity: f === frame ? null : Number(cs(f).opacity), radius: cs(frame).borderTopLeftRadius, wanted,
    card: cs(d).backgroundColor, pad: [d, d.firstElementChild, frame, f].map(pad).flat().reduce((a, b) => a + b, 0),
    vw: innerWidth, vh: innerHeight };
}"""


def serve(page, static: Path, errors: list[str], player: str = PLAYER):
    def handle(route):
        u = urlsplit(route.request.url)
        if u.hostname == "www.youtube-nocookie.com":
            return route.fulfill(status=200, body=player, content_type="text/html")
        if u.netloc != "clearstream.test":
            return route.abort()
        if u.path == "/api/entertainment/art":
            return route.fulfill(status=200, body=ART, content_type="image/svg+xml")
        if u.path.startswith("/api/"):
            body = DEFAULTS.get(u.path)
            return route.fulfill(status=200 if body is not None else 404, body=json.dumps(body or {}), content_type="application/json")
        rel = "index.html" if u.path in ("/", "/index.html") else u.path.removeprefix("/static/")
        f = static / rel
        if f.is_file():
            return route.fulfill(status=200, body=f.read_bytes(), content_type=mimetypes.guess_type(f.name)[0] or "application/octet-stream",
                                 headers={"Cache-Control": "no-store"})
        return route.fulfill(status=404, body="")
    page.route("**/*", handle)
    # WebKit rejects `allow-presentation` in the frame's sandbox list (an old, harmless console error, not this change's); the
    # 404s are API paths this page doesn't answer.
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "sandbox" not in m.text
                and not m.text.startswith("Failed to load resource") else None)
    page.on("pageerror", lambda e: errors.append(str(e)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--static", type=Path, default=ROOT / "app" / "static")
    ap.add_argument("--out", type=Path, default=Path.home() / ".local/state/clearstream/team/ytpreview33")
    ap.add_argument("--prefix", default="02-after")
    ap.add_argument("--engines", default="chrome,webkit")
    args = ap.parse_args()
    from playwright.sync_api import sync_playwright
    args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    bad = 0

    def check(name: str, ok: bool, got) -> None:
        nonlocal bad
        bad += not ok
        print(("PASS" if ok else "FAIL"), name, got)

    with sync_playwright() as pw:
        for engine in args.engines.split(","):
            for kind in ("desktop", "phone"):
                browser = (pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"]) if engine == "chrome" else pw.webkit.launch())
                ctx = browser.new_context(**(pw.devices["iPhone 13"] if kind == "phone" else {"viewport": {"width": 1280, "height": 800}}))
                page = ctx.new_page()
                errors: list[str] = []
                serve(page, args.static, errors)
                page.goto(f"{ORIGIN}/#/title/movie/{TITLE['id']}")
                page.wait_for_selector("#title-dialog[open] .hero-actions")
                page.click("#title-dialog[open] .hero-actions >> text=Trailer")
                page.wait_for_selector("dialog.trailer[open] iframe")
                tag = f"{engine}-{kind}"
                first = page.evaluate(f"({PROBE})()")
                page.screenshot(path=str(args.out / f"{args.prefix}-{tag}-loading.png"))
                time.sleep(2.0)
                page.screenshot(path=str(args.out / f"{args.prefix}-{tag}-playing.png"))
                last = page.evaluate(f"({PROBE})()")
                check(f"{tag}: the player fills its frame, and the frame is the dialog's whole width",
                      all(abs(a - b) <= 1 for a, b in zip(first["iframe"], first["frame"], strict=True))
                      and abs(first["frame"][0] - first["dialog"][0]) <= 1 and abs(first["frame"][2] - first["dialog"][2]) <= 1,
                      (first["iframe"], first["frame"], first["dialog"]))
                check(f"{tag}: no card, border or padding", first["pad"] == 0 and first["card"] == "rgba(0, 0, 0, 0)", (first["pad"], first["card"]))
                check(f"{tag}: the picture has the sheet's corner radius", first["radius"] == first["wanted"], (first["radius"], first["wanted"]))
                check(f"{tag}: clear until the player says it plays, shown after", first["opacity"] == 0 and last["opacity"] == 1,
                      (first["opacity"], last["opacity"]))
                check(f"{tag}: on screen, with its gutters", first["frame"][0] >= 15 and first["frame"][0] + first["frame"][2] <= first["vw"] - 15,
                      (first["frame"], first["vw"]))
                check(f"{tag}: no console error", not errors, errors[:3])
                dim = page.evaluate("""() => { for (const sh of document.styleSheets) for (const r of sh.cssRules) if (r.selectorText === '.trailer::backdrop') return r.style.backgroundColor; return null; }""")
                check(f"{tag}: the page behind is fully dimmed (no ghost text)", dim in ("rgb(0, 0, 0)", "#000", "black"), dim)
                browser.close()
                # A player that never speaks: the backdrop stays, one calm line and the link, no black rectangle.
                browser = (pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"]) if engine == "chrome" else pw.webkit.launch())
                ctx = browser.new_context(**(pw.devices["iPhone 13"] if kind == "phone" else {"viewport": {"width": 1280, "height": 800}}))
                page = ctx.new_page()
                errors = []
                serve(page, args.static, errors, SILENT)
                page.goto(f"{ORIGIN}/#/title/movie/{TITLE['id']}")
                page.wait_for_selector("#title-dialog[open] .hero-actions")
                page.click("#title-dialog[open] .hero-actions >> text=Trailer")
                page.wait_for_selector("dialog.trailer[open] iframe")
                page.wait_for_selector("dialog.trailer .trailer-note", timeout=12000)
                page.wait_for_function("() => { const n = document.querySelector('dialog.trailer .trailer-note'); return n && n.getBoundingClientRect().height > 0 && !document.querySelector('dialog.trailer iframe'); }", timeout=5000)
                page.screenshot(path=str(args.out / f"{args.prefix}-{tag}-silent.png"))
                s = page.evaluate(f"({PROBE})()")
                check(f"{tag}: a silent player is replaced by one calm line over the backdrop, with the link",
                      bool(s["note"]) and not s["hasIframe"] and s["img"] is not None and s["link"][-1] == "Watch on YouTube"
                      and all(abs(a - b) <= 1 for a, b in zip(s["noteBox"], s["frame"], strict=True)), (s["note"], s["hasIframe"], s["link"]))
                check(f"{tag}: no console error (silent)", not errors, errors[:3])
                browser.close()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
