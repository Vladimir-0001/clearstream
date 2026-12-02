"""The packaged launcher as a TV loads it: from file://, with a webOS user agent and remote keys.

    python3 tests/e2e/launcher_flow.py --server 127.0.0.1:PORT --password-file FILE --out DIR

Types the server address with the remote's number keys and the launcher's keys, connects (image probe,
then navigation to SERVER/tv/?launcher=webos), signs in, then uses the app's Exit dialog → "Change
server", which must bring back the launcher with Exit first. Also records what the browser reports for
native HLS and Media Source, and that a cross-origin API call from file:// fails (why the app is hosted).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
WEBOS_UA = "Mozilla/5.0 (Web0S; Linux/SmartTV) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36 WebAppManager"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", required=True)
    ap.add_argument("--password-file", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report: dict[str, object] = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--autoplay-policy=no-user-gesture-required"])
        page = browser.new_context(viewport={"width": 1920, "height": 1080}, user_agent=WEBOS_UA).new_page()
        page.set_default_timeout(120000)
        page.goto((ROOT / "launcher" / "index.html").as_uri())
        page.wait_for_selector("#form:not(.hidden)")
        # Cross-origin from file:// (what a bundled app would do): blocked without CORS on the server.
        report["file_origin_api_call"] = page.evaluate(
            "url => fetch(url + '/api/auth/session', {credentials: 'include'}).then(r => 'status ' + r.status, e => 'blocked: ' + e.message)",
            "http://" + args.server)
        report["mse"] = page.evaluate("() => !!window.MediaSource")
        report["native_hls"] = page.evaluate("() => document.createElement('video').canPlayType('application/vnd.apple.mpegurl')")
        page.screenshot(path=str(out / "launcher-1-empty.png"))
        host, _, port = args.server.partition(":")
        for ch in host + ":" + port:
            if ch.isdigit():
                page.keyboard.press(ch)  # remote number keys
            else:  # "." and ":" from the launcher's keys
                for _ in range(40):
                    state = page.evaluate("""ch => {
                        const el = Array.from(document.querySelectorAll('.key')).find(k => k.textContent === ch);
                        const cur = document.querySelector('.is-focus');
                        if (cur === el) return {done: true};
                        const a = el.getBoundingClientRect(), b = cur.getBoundingClientRect();
                        return {dx: a.left - b.left, dy: a.top - b.top};
                    }""", ch)
                    if state.get("done"):
                        page.keyboard.press("Enter")
                        break
                    page.keyboard.press("ArrowDown" if state["dy"] > 10 else "ArrowUp" if state["dy"] < -10 else
                                        "ArrowRight" if state["dx"] > 0 else "ArrowLeft")
            time.sleep(0.05)
        report["typed"] = page.evaluate("() => document.getElementById('value').textContent")
        page.screenshot(path=str(out / "launcher-2-typed.png"))
        # Down to Connect and press OK.
        for _ in range(10):
            if page.evaluate("() => document.querySelector('.is-focus') === document.getElementById('connect')"):
                break
            page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        page.wait_for_url("**/tv/?launcher=webos", wait_until="domcontentloaded")
        report["opened"] = page.url
        page.wait_for_selector(".screen.signin.active, .screen.home.active")
        if page.query_selector(".screen.signin.active"):
            page.evaluate("pw => fetch('/api/auth/login', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({username: 'admin', password: pw})})",
                          Path(args.password_file).read_text().strip())
            page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".screen.home.active .card")
        # webOS Back at Home: Exit dialog with "Change server".
        page.evaluate("""() => { const e = new KeyboardEvent('keydown', {bubbles: true}); Object.defineProperty(e, 'keyCode', {get: () => 461}); document.dispatchEvent(e); }""")
        page.wait_for_selector(".modal")
        report["exit_buttons"] = page.evaluate("() => Array.from(document.querySelectorAll('.modal .btn')).map(b => b.textContent)")
        page.screenshot(path=str(out / "launcher-3-exit-dialog.png"))
        page.keyboard.press("ArrowRight")
        page.keyboard.press("Enter")  # Change server → history.back() to the launcher
        page.wait_for_url("file://**", wait_until="domcontentloaded")
        page.wait_for_selector("#exit:not(.hidden)")
        report["back_in_launcher_focus"] = page.evaluate("() => document.querySelector('.is-focus').textContent")
        page.screenshot(path=str(out / "launcher-4-returned.png"))
        browser.close()
    (out / "launcher-report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    assert report["typed"] == args.server, report["typed"]
    assert report["exit_buttons"] == ["Exit", "Change server", "Cancel"], report["exit_buttons"]
    assert report["back_in_launcher_focus"] == "Exit"
    return 0


if __name__ == "__main__":
    sys.exit(main())
