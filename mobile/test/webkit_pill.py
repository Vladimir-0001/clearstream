"""Finding #23: the native Servers pill never covers a web control, at any window shape.

The pill is React Native, outside WebKit, so this test rebuilds the app's frames from the shell's own code and
checks real rectangles: the web view is sized as App.tsx sizes it (src/tabs.ts pillRoom), the website renders in
WebKit at that size with the app bridge, and every visible control is measured at the top and the end of the page
against the pill's band. The band is the full window width (a long server badge widens the pill without limit) and
the pill's 44 pt height, at the place TabBar.tsx puts it.

States: the sign-in form, first-run setup and the session retry ("Try again"). Signed in, or with the keyboard up,
the pill is hidden and takes no room (asserted in test/dock.test.ts).

Run on the desktop in a browser slot (it takes one itself):
    DBUS_SESSION_BUS_ADDRESS=disabled: python3 mobile/test/webkit_pill.py
Only synthetic requests to an invalid origin; nothing leaves the machine.
"""

import json
import re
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
PILL_HEIGHT = 44
# name, window width, height, safe-area insets (top, left, right, bottom) as iOS reports them.
WINDOWS = [
    ("iPhone Pro Max landscape", 932, 430, (0, 59, 59, 21)),
    ("iPhone landscape", 844, 390, (0, 47, 47, 21)),
    ("iPhone Plus landscape", 736, 414, (0, 0, 0, 0)),
    ("iPhone SE landscape", 667, 375, (0, 0, 0, 0)),
    ("iPhone 5-size landscape", 568, 320, (0, 0, 0, 0)),
    ("iPad landscape", 1180, 820, (24, 0, 0, 20)),
    ("iPad portrait", 820, 1180, (24, 0, 0, 20)),
    ("iPhone portrait", 390, 844, (47, 0, 0, 34)),
    ("iPhone SE portrait", 375, 667, (20, 0, 0, 0)),
    ("iPhone 5-size portrait", 320, 568, (20, 0, 0, 0)),
]
STATES = {
    "sign-in": {"authenticated": False},
    "first-run": {"authenticated": False, "setup_required": True},
    "retry": None,  # the session request fails: the site's "Try again" note
}
CONTROLS_JS = """() => {
  const vw = innerWidth, vh = innerHeight, out = [];
  for (const el of document.querySelectorAll('button,input,a[href],select,textarea,[role=button]')) {
    if (el.checkVisibility && !el.checkVisibility({visibilityProperty: true, opacityProperty: true})) continue;
    const r = el.getBoundingClientRect();
    const x0 = Math.max(0, r.left), y0 = Math.max(0, r.top), x1 = Math.min(vw, r.right), y1 = Math.min(vh, r.bottom);
    if (x1 - x0 < 1 || y1 - y0 < 1) continue;
    const name = (el.getAttribute('aria-label') || el.textContent || el.name || el.type || '')
      .trim().replace(/\\s+/g, ' ');
    out.push({name: el.tagName.toLowerCase() + ' "' + name.slice(0, 30) + '"', rect: [x0, y0, x1, y1]});
  }
  return out;
}"""


def shell_frames() -> list[dict]:
    """The app's own numbers for every window and state: the pill's visibility, the room under the web view and
    whether the pill moves to the top (the base's wide-retry rule, read from App.tsx while it is still there)."""
    cases = [{"width": w, "height": h, "bottom": ins[3], "reachNote": state == "retry"}
             for _, w, h, ins in WINDOWS for state in STATES]
    script = (
        'import * as t from "./src/tabs.ts";'
        f"const cases = {json.dumps(cases)};"
        "console.log(JSON.stringify(cases.map(c => {"
        "  const page = {authenticated: false, signIn: !c.reachNote, reachNote: c.reachNote};"
        "  const cover = {keyboard: false, immersive: false, error: false, loading: false};"
        "  const visible = t.serversPillVisible(page, cover);"
        "  return {visible, room: t.pillRoom ? t.pillRoom(visible, c.bottom) : 0,"
        "          float: t.DOCK.float, breakpoint: t.DOCK.breakpoint};"
        "})))"
    )
    frames = json.loads(subprocess.check_output(  # noqa: S603
        ["node", "--import", "tsx", "--input-type=module", "-e", script], cwd=MOBILE, text=True))  # noqa: S607
    app = (MOBILE / "App.tsx").read_text()
    # The base put the pill at the top for a wide session retry; App.tsx no longer passes topInset after #23.
    top_rule = re.search(r"topInset=\{page\.reachNote && width >= DOCK\.breakpoint", app) is not None
    for case, frame in zip(cases, frames, strict=True):
        frame["top"] = top_rule and case["reachNote"] and case["width"] >= frame["breakpoint"]
    return frames


def respond(state: dict | None):
    def handle(route: Route) -> None:
        path = urlparse(route.request.url).path
        if path == "/":
            route.fulfill(path=STATIC / "index.html", content_type="text/html")
        elif path.startswith("/static/"):
            file = STATIC / path.removeprefix("/static/")
            route.fulfill(path=file) if file.is_file() else route.fulfill(status=404, body="")
        elif path == "/api/auth/session" and state is not None:
            route.fulfill(json=state)
        elif path.startswith("/api/"):
            route.fulfill(json={})
        else:
            route.abort()
    return handle


def main() -> int:
    frames = iter(shell_frames())
    hostslots.browser_slot("iphone-pill")
    failures, checked = [], 0
    with sync_playwright() as pw:
        browser = pw.webkit.launch()
        for name, width, height, (top, left, right, bottom) in WINDOWS:
            bridge = json.loads(subprocess.check_output(  # noqa: S603
                ["node", "--import", "tsx", "--input-type=module", "-e",  # noqa: S607
                 f'import {{bridgeScript}} from "./src/bridge.ts";'
                 f'console.log(JSON.stringify(bridgeScript("{ORIGIN}",{bottom})))'],
                cwd=MOBILE, text=True))
            for state_name, state in STATES.items():
                frame = next(frames)
                # App.tsx: the web view fills the safe area's top, left and right edges and runs to the window's
                # bottom, less the room kept for the pill.
                view = {"x": left, "y": top, "width": width - left - right, "height": height - top - frame["room"]}
                pill_y = top + frame["float"] if frame["top"] else height - bottom - frame["float"] - PILL_HEIGHT
                band = (0 - view["x"], pill_y - view["y"], width - view["x"], pill_y + PILL_HEIGHT - view["y"])
                errors: list[str] = []
                context = browser.new_context(viewport={"width": view["width"], "height": view["height"]},
                                              device_scale_factor=3, is_mobile=True, has_touch=True)
                page = context.new_page()
                page.on("pageerror", lambda e, log=errors: log.append(str(e)))
                page.route("**/*", respond(state))
                page.add_init_script("""
                    window.ReactNativeWebView = {postMessage: s => window.stateFromApp = JSON.parse(s)};
                    const original = window.fetch;
                    window.fetch = (url, ...args) => window.failSession && String(url).includes('/api/auth/session')
                      ? Promise.reject(new TypeError('offline')) : original(url, ...args);""")
                if state is None:
                    page.add_init_script("window.failSession = true")
                page.goto(ORIGIN + "/")
                page.evaluate(bridge)
                if state is None:
                    page.locator(".reach-note button").wait_for()
                    page.wait_for_function("window.stateFromApp?.reachNote === true")
                else:
                    page.locator(".auth-view:not([hidden]) form button[type=submit]").first.wait_for()
                    page.wait_for_function("window.stateFromApp?.signIn === true")
                page.wait_for_timeout(300)  # the card's entrance settles
                hits = []
                for at in ("top", "end"):
                    page.evaluate("document.scrollingElement.scrollTo(0, %s)"
                                  % ("0" if at == "top" else "document.scrollingElement.scrollHeight"))
                    page.wait_for_timeout(100)
                    for control in page.evaluate(CONTROLS_JS):
                        x0, y0, x1, y1 = control["rect"]
                        if frame["visible"] and x0 < band[2] and x1 > band[0] and y0 < band[3] and y1 > band[1]:
                            hits.append(f"{control['name']} at {at} {[round(v) for v in control['rect']]}")
                # The smaller web view still lets a person reach the state's main button and tap it.
                main_button = page.locator(".reach-note button" if state is None
                                           else ".auth-view:not([hidden]) form button[type=submit]").first
                main_button.scroll_into_view_if_needed()
                box = main_button.bounding_box()
                center = [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2]
                if not (box["y"] >= 0 and box["y"] + box["height"] <= view["height"]
                        and page.evaluate("([x, y, el]) => el.contains(document.elementFromPoint(x, y))",
                                          [*center, main_button.element_handle()])):
                    hits.append(f"main button not reachable {box}")
                checked += 1
                where = "top" if frame["top"] else "bottom"
                label = (f"{name} {width}x{height} {state_name}: web view {view['width']}x{view['height']}, "
                         f"pill {'shown' if frame['visible'] else 'hidden'} at {where} (room {frame['room']})")
                if errors:
                    failures.append(f"{label}: page errors {errors}")
                if hits:
                    failures.append(f"{label}: pill covers {'; '.join(hits)}")
                    print(f"FAIL {label}: pill covers {'; '.join(hits)}")
                else:
                    print(f"ok   {label}")
                context.close()
        browser.close()
    if failures:
        print(f"\n{len(failures)} of {checked} cases fail")
        return 1
    print(f"\nall {checked} cases pass: no web control under the Servers pill")
    return 0


if __name__ == "__main__":
    sys.exit(main())
