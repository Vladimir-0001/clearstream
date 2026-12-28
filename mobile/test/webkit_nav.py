"""Finding #24: a signed-in page always shows exactly one navigation, at every window shape.

The dock is React Native, outside WebKit; the site's header nav is inside it. This test sizes the web view as App.tsx
does (the window less the safe-area sides its SafeAreaView pads), asks the shell's own src/tabs.ts whether the dock
shows at that size, renders the real site signed in with the app bridge in WebKit at that size, and counts the
navigation a person can see: the dock, the site's header nav (.primary-nav) or the site's own tab bar (#tabbar, which
the bridge hides). Exactly one must show. Before the fix an 844 pt landscape iPhone showed none: the page was 750 wide
(no header nav) while the dock went by the window's 844 (no dock).

Run on the desktop in a browser slot (it takes one itself):
    DBUS_SESSION_BUS_ADDRESS=disabled: python3 mobile/test/webkit_nav.py
Only synthetic requests to an invalid origin; nothing leaves the machine.
"""

import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Route, sync_playwright

MOBILE = Path(__file__).resolve().parents[1]
STATIC = MOBILE.parent / "app/static"
sys.path.insert(0, str(MOBILE.parent / "scripts/sandbox"))
import hostslots  # noqa: E402

ORIGIN = "https://fixture.invalid"
SESSION = {"authenticated": True, "setup_required": False, "username": "sbx-member", "csrf_token": "x", "admin": False}
# name, window width, height, safe-area insets (top, left, right, bottom) as iOS reports them.
WINDOWS = [
    ("iPhone Pro Max landscape", 932, 430, (0, 59, 59, 21)),
    ("iPhone landscape", 844, 390, (0, 47, 47, 21)),
    ("iPhone Plus landscape", 736, 414, (0, 0, 0, 0)),
    ("iPhone SE landscape", 667, 375, (0, 0, 0, 0)),
    ("iPad landscape", 1180, 820, (24, 0, 0, 20)),
    ("iPad portrait", 820, 1180, (24, 0, 0, 20)),
    ("iPhone portrait", 390, 844, (47, 0, 0, 34)),
    ("iPhone 5-size portrait", 320, 568, (20, 0, 0, 0)),
]
NAV_JS = """() => {
  const seen = el => {
    if (!el.checkVisibility({visibilityProperty: true, opacityProperty: true})) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 1 && r.height >= 1 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
  };
  const tabbar = document.getElementById('tabbar');
  return {
    width: innerWidth,
    header: [...document.querySelectorAll('.primary-nav a')].filter(seen).map(a => a.textContent.trim()),
    tabbar: !!tabbar && seen(tabbar),
  };
}"""


def node(script: str):
    return json.loads(subprocess.check_output(  # noqa: S603
        ["node", "--import", "tsx", "--input-type=module", "-e", script],  # noqa: S607
        cwd=MOBILE, text=True))


def respond(route: Route) -> None:
    path = urlparse(route.request.url).path
    if path == "/":
        route.fulfill(path=STATIC / "index.html", content_type="text/html")
    elif path.startswith("/static/"):
        file = STATIC / path.removeprefix("/static/")
        if file.is_file():
            route.fulfill(path=file)
        else:
            route.fulfill(status=404, body="")
    elif path.startswith("/api/auth/session"):
        route.fulfill(json=SESSION)
    elif path.startswith("/api/"):
        route.fulfill(json={})
    else:
        route.abort()


def main() -> int:
    hostslots.browser_slot("iphone-nav")
    failures = []
    with sync_playwright() as pw:
        browser = pw.webkit.launch()
        for name, width, height, (top, left, right, bottom) in WINDOWS:
            shell = node(
                'import {bridgeScript} from "./src/bridge.ts"; import * as t from "./src/tabs.ts";'
                f"const w = t.pageWidth({width}, {{left: {left}, right: {right}}}, false);"
                "console.log(JSON.stringify({width: w, dock: t.dockVisible("
                "{authenticated: true, modal: false, menu: false, player: false},"
                "{keyboard: false, immersive: false, error: false}, w),"
                f'bridge: bridgeScript("{ORIGIN}", {bottom})}}))')
            view = {"width": width - left - right, "height": height - top}
            ctx = browser.new_context(viewport=view, device_scale_factor=2, is_mobile=True, has_touch=True)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            page.route("**/*", respond)
            page.add_init_script("window.ReactNativeWebView = {postMessage: s => window.stateFromApp = JSON.parse(s)};")
            page.goto(ORIGIN + "/#/home")
            page.evaluate(shell["bridge"])
            page.wait_for_function("window.stateFromApp?.authenticated === true", timeout=15000)
            page.wait_for_timeout(4500)  # the site's Static intro ends at 3.8 s (app/static/intro.js)
            seen = page.evaluate(NAV_JS)
            ctx.close()
            shown = [kind for kind, on in (("dock", shell["dock"]), ("header nav", bool(seen["header"])),
                                           ("web tab bar", seen["tabbar"])) if on]
            line = f"{name} {width}x{height}: page {seen['width']} pt, navigation shown: {', '.join(shown) or 'none'}"
            print(line, flush=True)
            if seen["width"] != shell["width"]:
                failures.append(f"{name}: the page is {seen['width']} pt but the dock was decided at {shell['width']}")
            if len(shown) != 1 or errors:
                failures.append(line + (f"; page errors: {errors}" if errors else ""))
        browser.close()
    if failures:
        print("FAIL:\n  " + "\n  ".join(failures))
        return 1
    print(f"all {len(WINDOWS)} window shapes show exactly one navigation")
    return 0


if __name__ == "__main__":
    sys.exit(main())
