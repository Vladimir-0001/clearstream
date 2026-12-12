"""Day 34 find what you own, in Playwright's WebKit (the iPhone's engine): the same page checks as
tests/d34_find_owned_browser.cjs (real Chrome, CI), with the API answered by this file, as a manual gate:

    python3 tests/d34_find_owned_webkit.py [OUTDIR]      (Python Playwright + its WebKit; not in CI, which has neither)

R  the results page: your own film is the first group at phone, desktop and TV widths, no console errors
   (the late-answer and tap checks are Chrome's, which can hold an answer back)
H  Home's "Your library" row holds the film the catalog has no title for, its card naming it
No request leaves the machine. Screenshots (dark) go to OUTDIR when given."""
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

static = Path(__file__).resolve().parents[1] / "app/static"
origin = "http://clearstream.test"
out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
OWN = {"key": "movie:100", "kind": "movie", "name": "Sintel", "year": "2010", "title": None, "file_count": 1, "size": 1000000,
       "mtime": 1e9, "added_by": None, "summary": {"ready": 1, "missing": 0},
       "files": [{"media": {"id": 100, "title": "Sintel.2010.mkv", "kind": "video", "mime": "video/x-matroska", "size": 1000000,
                            "mtime": 1e9, "rel_path": "Sintel.2010.mkv", "has_poster": False}}]}
hit = {"id": "tt1", "kind": "movie", "title": "Single Street", "year": "2011", "poster": None, "description": "", "genres": []}
SHOW = {**hit, "id": "tt2", "kind": "series", "title": "Sintel Wanderers"}
MIME = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml", ".png": "image/png",
        ".woff2": "font/woff2", ".json": "application/json", ".webmanifest": "application/manifest+json"}
DEFAULTS = {
    "/api/auth/session": {"authenticated": True, "setup_required": False, "username": "sbx-member", "csrf_token": "x", "admin": False},
    "/api/follows": [], "/api/follows/new": [], "/api/entertainment/watchlist": [], "/api/playback": [],
    "/api/entertainment/recommendations": {"hero": None, "for_you": [{**hit, "id": "tt5", "title": "A Pick"}], "explore": [],
                                           "personalized": True, "stale": False},
    "/api/system/status": {"version": "test", "qbittorrent": "ok", "storage": [], "min_free_bytes": 0,
                           "index": {"running": False, "items": 0}, "sources": {"checked": 0, "failing": []}, "legal_notice": ""},
}
problems = []


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what)
    if not ok:
        problems.append(what)


def page_for(browser, width, height, mobile):
    context = browser.new_context(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile,
                                  color_scheme="dark")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "404" not in m.text else None)

    def route(r):
        url = urlparse(r.request.url)
        path = url.path
        if url.netloc != "clearstream.test":
            return r.abort()
        if path == "/" or path.startswith("/static/"):
            file = static / ("index.html" if path == "/" else path[len("/static/"):])
            if file.is_file():
                return r.fulfill(body=file.read_bytes(), content_type=MIME.get(file.suffix, "application/octet-stream"))
            return r.fulfill(status=404, body="")
        query = parse_qs(url.query)
        if path == "/api/library":
            body = {"items": [OWN], "total": 1, "page": 1, "page_size": 24}
        elif path == "/api/entertainment/catalog":
            body = {"items": [hit] if query.get("kind") == ["movie"] else [SHOW], "corrected": None}
        elif path in DEFAULTS:
            body = DEFAULTS[path]
        else:
            return r.fulfill(status=404, body=json.dumps({"detail": "Not found"}), content_type="application/json")
        r.fulfill(body=json.dumps(body), content_type="application/json", headers={"Cache-Control": "no-store"})

    context.route("**/*", route)
    return context, page, errors


with sync_playwright() as p:
    browser = p.webkit.launch()
    for name, width, height, mobile in [("phone", 390, 844, True), ("desktop", 1280, 800, False), ("tv", 1920, 1080, False)]:
        context, page, errors = page_for(browser, width, height, mobile)
        page.goto(f"{origin}/#/search?q=Sintel")
        page.wait_for_selector('#search-results .search-group[aria-label="In your library"]:not([hidden]) .collection-film', timeout=10000)
        page.wait_for_selector('#search-results .search-group[aria-label="Movies"] .card:not(.is-skeleton)', timeout=10000)
        order = page.eval_on_selector_all("#search-results .search-group", "els => els.filter(e => !e.hidden).map(e => e.getAttribute('aria-label'))")
        check(order[:1] == ["In your library"], f"{name}: your film is the first group ({order})")
        tile = page.eval_on_selector("#search-results .collection-film .poster-fallback", "e => e.textContent.trim()")
        check(tile == "Sintel", f"{name}: the picture-less tile names the film ({tile!r})")
        check(page.eval_on_selector("#search-results .search-respelled", "e => e.hidden"), f"{name}: nothing respelled")
        if out:
            out.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(out / f"webkit-search-{name}.png"))
        check(not errors, f"{name}: no console errors ({errors})")
        context.close()
    context, page, errors = page_for(browser, 390, 844, True)
    page.goto(f"{origin}/#/home")
    page.wait_for_selector('#home-shelves .shelf[aria-label="Your library"] .card', timeout=10000)
    check("Sintel" in page.inner_text('#home-shelves .shelf[aria-label="Your library"] .card'), "home: the Your library row holds the film")
    if out:
        page.screenshot(path=str(out / "webkit-home-phone.png"))
    check(not errors, f"home: no console errors ({errors})")
    browser.close()
sys.exit(1 if problems else 0)
