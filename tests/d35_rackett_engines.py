#!/usr/bin/env python3
"""Rackett recommended in Chrome AND WebKit (Playwright): the Sources page and the first-run guide, every API answer canned.

The CI check is tests/test_d35_rackett_line.py (pytest); tests/d35_rackett_line.cjs is the desk's Chrome check. This is the manual gate for the second engine
(docs/SOURCES.md "Rackett, the recommended indexer"): the one Rackett line on Sources and in the guide's indexer form,
its link, that it fits a phone and a laptop, and no console or page error, in Chrome and in Safari's engine (Playwright's
WebKit on Linux, which is not iOS: docs/SANDBOX.md "Day 10"), with a screenshot of each.

    python3 tests/d35_rackett_engines.py [--static DIR] [--out DIR] [--engines chrome,webkit]

Exit 0 when every check holds, 1 otherwise; each check prints PASS/FAIL with what it measured.
"""

from __future__ import annotations

import argparse
import mimetypes
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://clearstream.test"
CHROME = next((p for p in ("/opt/google/chrome/chrome", "/usr/bin/google-chrome") if os.path.exists(p)), None)
QUICK_START = "https://github.com/Vladimir-0001/rackett#quick-start"
LINE = "No indexer yet? Rackett is Clearstream’s companion search source: one Torznab address for all your torrent sites. Set up Rackett"
ADMIN = {"authenticated": True, "setup_required": False, "username": "sbx-admin", "csrf_token": "x", "admin": True,
         "language": "en", "languages": ["en"]}
STEPS = [{"id": s, "title": f"Title {s}", "text": f"Text {i}"}
         for i, s in enumerate(["account", "library", "sources", "downloads", "outside", "keys", "ready"])]
GUIDE = {"steps": STEPS, "pending": True, "libraries": [], "downloads": {"state": "ok", "words": "Connected."}, "vpn": None,
         "outside": [], "keys": [], "working": 1, "grab": {"state": "ok", "words": "Get & play asks Internet Archive."},
         "sources": [{"id": "internet_archive", "name": "Internet Archive", "public": True, "on": True, "local": False,
                      "kind": "public", "words": "Public-domain films."}]}
EMPTY = {
    "/api/follows": [], "/api/follows/new": [], "/api/entertainment/watchlist": [], "/api/playback": [],
    "/api/entertainment/recommendations": {"hero": None, "rows": []},
    "/api/library": {"items": [], "total": 0, "page": 1, "page_size": 24},
    "/api/system/status": {"version": "test", "qbittorrent": "ok", "storage": [], "min_free_bytes": 0,
                           "index": {"running": False, "items": 0}, "sources": {"checked": 0, "failing": []}, "legal_notice": ""},
    "/api/catalogs": [], "/api/providers": [], "/api/firstrun": GUIDE,
}
SOURCES_JS = """() => {
  const p = document.querySelector('#catalog-rackett'), a = p?.querySelector('a'), r = p?.getBoundingClientRect();
  return p && { count: document.querySelectorAll('#catalog-rackett').length, text: p.textContent, href: a.href, target: a.target,
    fits: r.left >= 0 && r.right <= innerWidth && document.documentElement.scrollWidth <= innerWidth };
}"""
GUIDE_JS = """() => {
  const d = [...document.querySelectorAll('dialog.firstrun-modal[open] details')].find((x) => /indexer/.test(x.querySelector('summary').textContent));
  if (!d) return null;
  d.open = true;
  const p = d.querySelector('form > p'), a = p?.querySelector('a'), r = p?.getBoundingClientRect(), box = d.closest('dialog').getBoundingClientRect();
  return p && { summary: d.querySelector('summary').textContent, text: p.textContent, href: a.href, target: a.target,
    fits: r.width > 0 && r.left >= box.left && r.right <= box.right };
}"""


def run(engine: str, static: Path, out: Path) -> list[tuple[str, bool, str]]:
    from playwright.sync_api import sync_playwright

    results: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str) -> None:
        results.append((f"{engine} {name}", ok, detail))

    def handler(session):
        def handle(route):
            url = urlsplit(route.request.url)
            if f"{url.scheme}://{url.netloc}" != ORIGIN:
                return route.abort()
            path = url.path
            if path == "/" or path.startswith("/static/"):
                file = static / ("index.html" if path == "/" else path[len("/static/"):])
                if file.is_file():
                    kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                    return route.fulfill(status=200, body=file.read_bytes(), content_type=kind)
            if path == "/api/auth/session":
                return route.fulfill(status=200, json=session)
            if path in EMPTY:
                return route.fulfill(status=200, json=EMPTY[path])
            return route.fulfill(status=404, json={"detail": "not here"})
        return handle

    with sync_playwright() as p:
        if engine == "chrome":
            browser = p.chromium.launch(executable_path=CHROME) if CHROME else p.chromium.launch()
        else:
            browser = p.webkit.launch()
        try:
            for size, width, height in (("phone", 390, 844), ("laptop", 1280, 800)):
                for where, session, hash_ in (("sources", ADMIN, "#/connections"), ("guide", {**ADMIN, "firstrun": True}, "#/home")):
                    errors: list[str] = []
                    page = browser.new_page(viewport={"width": width, "height": height})
                    page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
                    page.on("console", lambda m, errors=errors: errors.append(m.text) if m.type == "error" and "404" not in m.text else None)
                    page.route("**/*", handler(session))
                    page.goto(f"{ORIGIN}/{hash_}")
                    if where == "sources":
                        page.wait_for_function(SOURCES_JS, timeout=15000)
                        got = page.evaluate(SOURCES_JS)
                        check(f"{size} sources: one line, its words, its link", got["count"] == 1 and got["text"] == LINE
                              and got["href"] == QUICK_START and got["target"] == "_blank", str(got))
                    else:
                        page.wait_for_selector("dialog.firstrun-modal[open] h2", timeout=15000)
                        for _ in range(2):
                            page.locator("dialog.firstrun-modal[open] button", has_text="Next").click()
                        page.wait_for_function(GUIDE_JS, timeout=15000)
                        got = page.evaluate(GUIDE_JS)
                        check(f"{size} guide: Rackett first, the line, its link",
                              got["summary"] == "Add your own indexer (Rackett, Jackett, Prowlarr)" and got["text"] == LINE
                              and got["href"] == QUICK_START and got["target"] == "_blank", str(got))
                    check(f"{size} {where}: fits the screen", got["fits"], str(got["fits"]))
                    page.wait_for_timeout(1000)
                    check(f"{size} {where}: no console or page errors", not errors, str(errors))
                    page.screenshot(path=str(out / f"{engine}-{where}-{size}.png"), full_page=False)
                    page.close()
        finally:
            browser.close()
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--static", type=Path, default=ROOT / "app" / "static")
    ap.add_argument("--out", type=Path, default=Path(os.environ.get("TMPDIR", "/tmp")) / "d35-rackett-shots")
    ap.add_argument("--engines", default="chrome,webkit")
    args = ap.parse_args()
    args.out.mkdir(mode=0o700, parents=True, exist_ok=True)
    results = [r for engine in args.engines.split(",") for r in run(engine.strip(), args.static, args.out)]
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
    print(f"shots in {args.out}")
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
