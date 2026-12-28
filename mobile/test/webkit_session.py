"""Render the real session retry and Search with the app bridge and only synthetic requests.

Run with Python Playwright and WebKit on the desktop. The React Native controls are outside WebKit.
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
import iosshell  # noqa: E402
import iosshot  # noqa: E402

ORIGIN = "https://fixture.invalid"


def respond(route: Route) -> None:
    path = urlparse(route.request.url).path
    if path == "/":
        route.fulfill(path=STATIC / "index.html", content_type="text/html", headers={
            "Content-Security-Policy": "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:",
        })
    elif path.startswith("/static/"):
        route.fulfill(path=STATIC / path.removeprefix("/static/"))
    elif path == "/api/auth/session":
        route.fulfill(json={"authenticated": True, "csrf_token": "fixture", "username": "demo", "admin": False})
    else:
        route.fulfill(json={})


def main() -> None:
    bridge = json.loads(subprocess.check_output(  # noqa: S603
        ["node", "--import", "tsx", "--input-type=module", "-e",  # noqa: S607
         'import {bridgeScript} from "./src/bridge.ts";'
         f'console.log(JSON.stringify(bridgeScript("{ORIGIN}",{iosshell.NATIVE_BOTTOM_INSET})))'],
        cwd=MOBILE, text=True))
    hostslots.browser_slot("iphone-session")
    with sync_playwright() as pw:
        browser = pw.webkit.launch()
        for width, height in [(320, 568), (390, 844), (844, 390)]:
            errors = []
            context = browser.new_context(**iosshell.context_args("iphone-wkapp"))
            page = context.new_page()
            page.set_viewport_size({"width": width, "height": height})
            page.on("pageerror", lambda e, log=errors: log.append(str(e)))
            page.on("console", lambda m, log=errors: log.append(m.text) if m.type == "error" else None)
            page.route("**/*", respond)
            # A rejected request without a synthetic HTTP error in WebKit's console.
            page.add_init_script("""window.ReactNativeWebView = {postMessage: s => window.stateFromApp = JSON.parse(s)};
                const original = window.fetch;
                window.fetch = (url, ...args) => String(url).includes('/api/auth/session') && !window.onlineAgain
                  ? Promise.reject(new TypeError('offline')) : original(url, ...args);""")
            page.goto(ORIGIN + "/#/search?q=Moon")
            page.evaluate(bridge)
            retry = page.locator(".reach-note button")
            retry.wait_for()
            page.wait_for_function("window.stateFromApp?.reachNote === true")
            box = retry.bounding_box()
            assert box
            center = [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2]
            assert page.evaluate(iosshot.HIT_JS, center)["tag"] in ("button", "span")
            # Phone widths keep the dock's space under it; signed out, the whole web view also ends above the Servers
            # pill at every width (src/tabs.ts pillRoom), which test/webkit_pill.py measures.
            if width < 768:
                assert box["y"] + box["height"] <= height - iosshell.NATIVE_BOTTOM_INSET - 12 - 46
            retry.evaluate("el => el.addEventListener('click', () => window.onlineAgain = true, true)")
            retry.tap()
            page.locator("#view-search").wait_for()
            page.wait_for_function("window.stateFromApp.authenticated && !window.stateFromApp.reachNote")
            assert page.evaluate("window.stateFromApp.route") == "search"
            assert not page.locator("#tabbar [aria-current]").count()
            assert not errors, errors
            print(f"{width}px session retry to Search passed, no console errors")
            context.close()
        browser.close()


if __name__ == "__main__":
    main()
