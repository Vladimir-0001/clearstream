"""The app's page must be the site's own mobile web UI (docs/IPHONE-APP.md "No presentation overrides").

Renders the real site in Playwright WebKit (the engine of the iPhone's WKWebView), once as the site runs inside the app's
WebView without our bridge and once with the app's bridge injected, under the site's strict CSP and with synthetic APIs, and fails on any difference in
the layout or styling of what is on show, at 320, 390 and 430 px. It replaces the day-30 csp_layout.py and
visual_fixture.py, whose assertions encoded the 2026-11-15 overrides this check exists to keep out.

    python3 test/webkit_parity.py [OUTDIR]     (Python Playwright + its WebKit; not in CI, which has neither)

No requests leave the machine and no credentials are used. Screenshots go to OUTDIR (default: a fresh temp directory).
Not covered, and only the owner's TestFlight can show: the native Liquid Glass dock, WKWebView's env(safe-area-inset-*),
rubber-banding, and the real device's rendering.
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image
from playwright.sync_api import sync_playwright

mobile = Path(__file__).resolve().parents[1]
static = mobile.parent / "app/static"
origin = "https://fixture.invalid"
INSET = 34  # a notched iPhone's home-indicator inset, handed to the bridge as the shell does
bridge = json.loads(subprocess.check_output(
    ["node", "--import", "tsx", "--input-type=module", "-e",
     f'import {{bridgeScript}} from "./src/bridge.ts";console.log(JSON.stringify(bridgeScript({json.dumps(origin)},{INSET},null)))'],
    cwd=mobile, text=True))
art = Path(tempfile.mkdtemp(prefix="webkit-parity-art-"))
out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="webkit-parity-shots-"))
out.mkdir(parents=True, exist_ok=True)


def gradient(path, a, b, size):
    img = Image.new("RGB", size)
    px = img.load()
    for y in range(size[1]):
        for x in range(size[0]):
            t = (x / size[0] + y / size[1]) / 2
            px[x, y] = tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))
    img.save(path, "JPEG", quality=85)


films = [("tt01", "Sample One", 2014), ("tt02", "Sample Two", 2010), ("tt03", "Sample Three", 2021), ("tt04", "Sample Four", 1982)]
for i, (ident, _, _) in enumerate(films):
    gradient(art / f"{ident}-poster.jpg", (30 + 40 * i, 60, 120), (200, 90 + 30 * i, 60), (200, 300))
    gradient(art / f"{ident}-background.jpg", (20, 40 + 30 * i, 90), (230, 140, 60 + 40 * i), (640, 360))
titles = [dict(id=i, title=n, kind="movie", year=y, rating=8.1, runtime="120 min", genres=["Sci-Fi", "Drama", "Mystery"],
               poster=f"/fixture/{i}-poster.jpg", backdrop=f"/fixture/{i}-background.jpg",
               description="A short description of a sample film.") for i, n, y in films]


def route(r):
    path = urlparse(r.request.url).path
    if path == "/":
        r.fulfill(body=(static / "index.html").read_text(), content_type="text/html", headers={
            "Content-Security-Policy": "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'"})
    elif path.startswith("/static/"):
        p = static / path[len("/static/"):]
        types = {"js": "text/javascript", "css": "text/css", "png": "image/png", "svg": "image/svg+xml", "woff2": "font/woff2"}
        if p.is_file():
            r.fulfill(path=str(p), content_type=types.get(p.suffix[1:], "application/octet-stream"))
        else:
            r.fulfill(status=404, body="")
    elif path.startswith("/fixture/"):
        r.fulfill(path=str(art / Path(path).name), content_type="image/jpeg")
    elif path.startswith("/api/"):
        data = {}
        if path == "/api/auth/session":
            data = dict(authenticated=True, csrf_token="fixture", username="demo", admin=True)
        elif path == "/api/entertainment/catalog":
            data = dict(items=titles, total=len(titles), errors=[], has_more=False)
        elif path.startswith("/api/entertainment/recommendations"):
            data = dict(hero=titles[0], for_you=titles[1:], explore=titles, because=None, stale=False)
        elif path == "/api/entertainment/watchlist":
            data = titles[2:]
        elif path == "/api/playback":
            data = []
        r.fulfill(json=data)
    else:
        r.abort()


# What the page shows, as layout and as every computed style, for the parts the overrides used to touch.
SNAPSHOT = """() => {
  const keys = ['#appbar', '#appbar .appbar-inner', '#appbar .brand', '#appbar .brand-wordmark', '#appbar .search', '#appbar .avatar-btn',
    '#home-hero', '#home-hero .hero-art', '#home-hero .hero-scrim', '#home-hero .hero-title', '#home-hero .btn-primary',
    '.hero-content', '.meta-row', '.chips', '.shelf-head', '.shelf-head h2', '.rail', '.card', '.poster', '.card-title', '.page-header h1', '.menu', '.menu-item'];
  const layout = [], styles = {};
  for (const el of document.querySelectorAll('#appbar *, #home-hero *, #main *')) {
    const b = el.getBoundingClientRect();
    if (!b.width && !b.height) continue;
    layout.push([el.tagName + (el.id ? '#' + el.id : '') + '.' + [...el.classList].join('.'), Math.round(b.x * 2) / 2, Math.round(b.y * 2) / 2, Math.round(b.width * 2) / 2, Math.round(b.height * 2) / 2]);
  }
  for (const k of keys) {
    const el = document.querySelector(k);
    if (!el) continue;
    const cs = getComputedStyle(el);
    styles[k] = Object.fromEntries([...cs].map(p => [p, cs.getPropertyValue(p)]));
  }
  return { layout, styles, scrollWidth: document.documentElement.scrollWidth, innerWidth };
}"""


def run(browser, width, app):
    ctx = browser.new_context(
        viewport=dict(width=width, height=740), device_scale_factor=3, has_touch=True, is_mobile=True,
        user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", route)
    # The site knows it is in the app (html.in-app, no text selection, as in the Home Screen web app) from this object, so
    # both runs have it; the only difference between them is the bridge.
    page.add_init_script("window.ReactNativeWebView={postMessage:()=>{}}")
    page.goto(origin + "/#/home", wait_until="networkidle")
    page.wait_for_timeout(1200)
    if app:
        page.evaluate(bridge)
        page.wait_for_timeout(300)
    shots = {}
    for name, step in [("home", None), ("movies", "location.hash='/movies'"), ("watchlist", "location.hash='/watchlist'"), ("menu", "location.hash='/home'")]:
        if step:
            page.evaluate(step)
            page.wait_for_timeout(900)
        if name == "menu":
            page.locator(".avatar-btn").click()
            page.wait_for_timeout(500)
        shots[name] = page.evaluate(SNAPSHOT)
        page.screenshot(path=str(out / f"{'app' if app else 'web'}-{width}-{name}.png"))
        if name == "menu":
            page.keyboard.press("Escape")
    page.evaluate("location.hash='/home'")
    page.wait_for_timeout(500)
    facts = page.evaluate("() => ({ styled: [...document.querySelectorAll('[style]')].map(e => e.id || e.tagName) })")
    if app:
        facts = page.evaluate("""() => ({
          styled: [...document.querySelectorAll('[style]')].map(e => e.id || e.tagName),
          dock: getComputedStyle(document.getElementById('tabbar')).display,
          tabbarH: document.documentElement.style.getPropertyValue('--tabbar-h'),
          servers: document.getElementById('menu-servers')?.nextElementSibling?.id,
          rules: [...document.styleSheets].reduce((n, s) => n + s.cssRules.length, 0) })""")
    ctx.close()
    return shots, facts, errors


try:
    with sync_playwright() as p:
        browser = p.webkit.launch()
        for width in (320, 390, 430):
            web, web_facts, _ = run(browser, width, False)
            app, facts, errors = run(browser, width, True)
            assert facts["dock"] == "none", "the web's own dock must be hidden: the shell draws it natively"
            # The site's own script styles some elements; the bridge may add only the dock and the root's --tabbar-h.
            extra = sorted(set(facts["styled"]) - set(web_facts["styled"]))
            assert extra in (["tabbar"], ["HTML", "tabbar"]), extra
            assert facts["servers"] == "logout-btn", "the Servers item sits before Sign out"
            # A WebKit with no safe-area env() takes the whole inset on top of the site's own dock room.
            assert facts["tabbarH"] == f"calc(72px + {INSET}px)", facts["tabbarH"]
            for name in web:
                assert app[name]["scrollWidth"] == app[name]["innerWidth"], (width, name, "sideways scroll")
                if name == "menu":
                    # The account menu gains the Servers item: compare what is above it, and the styles of what it is made of.
                    keep = lambda rows: [r for r in rows if "menu-servers" not in r[0]]
                    # The extra item makes the menu taller, so only its size-derived values may differ.
                    sized = ("grid-template-rows", "height", "width", "block-size", "inline-size", "perspective-origin", "transform-origin", "--tabbar-h")
                    for sel, css in web[name]["styles"].items():
                        diff = {k: (css[k], app[name]["styles"][sel][k]) for k in css
                                if k not in sized and app[name]["styles"][sel].get(k) != css[k]}
                        assert not diff, (width, name, sel, diff)
                    continue
                assert app[name]["layout"] == web[name]["layout"], (width, name, "layout",
                    [(a, b) for a, b in zip(app[name]["layout"], web[name]["layout"]) if a != b][:5])
                for sel, css in web[name]["styles"].items():
                    diff = {k: (css[k], app[name]["styles"][sel][k]) for k in css if k != "--tabbar-h" and app[name]["styles"][sel].get(k) != css[k]}
                    assert not diff, (width, name, sel, diff)
            print(f"{width}px: PASS the app's page is the web's page ({len(web['home']['layout'])} elements, home/movies/watchlist/menu)")
        browser.close()
    print(f"Screenshots: {out}")
finally:
    shutil.rmtree(art, ignore_errors=True)
