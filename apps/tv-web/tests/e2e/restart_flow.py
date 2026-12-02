"""Server restart in the middle of a film: playback keeps going from the TV's store, then the feed
reconnects to a new session and keeps collecting.

    python3 tests/e2e/restart_flow.py --base http://127.0.0.1:PROXY --password-file FILE --out DIR \
        --restart "pkill -f 'uvicorn.*--port 20008'" --start "tools/local-server.sh"

Clears this browser's store first, plays the film, kills the server once ~10 fragments are stored,
keeps it down for 15 s, starts it again and records: playback position before/during/after the
outage, whether the picture stalled, and fragments stored after the restart.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright


def wait_js(page, js: str, timeout: float = 120) -> None:
    """Poll with evaluate: the page's CSP (script-src 'self') blocks Playwright's wait_for_function."""
    end = time.time() + timeout
    while not page.evaluate(js):
        if time.time() > end:
            raise AssertionError("timed out: " + js)
        time.sleep(0.3)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--password-file", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--restart", required=True, help="shell command that stops the test server")
    ap.add_argument("--start", required=True, help="shell command that starts it again (backgrounded here)")
    ap.add_argument("--title", default="Night of the Living Dead")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rep: dict[str, object] = {"timeline": []}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True, args=["--autoplay-policy=no-user-gesture-required"])
        page = browser.new_context(viewport={"width": 1920, "height": 1080}).new_page()
        page.set_default_timeout(120000)
        page.goto(args.base + "/tv/", wait_until="domcontentloaded")
        page.wait_for_selector(".screen.signin.active, .screen.home.active")
        page.evaluate("""pw => fetch('/api/auth/login', {method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify({username: 'admin', password: pw})})""",
                      Path(args.password_file).read_text().strip())
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".screen.home.active .card")
        page.evaluate("() => window.__csTvCache && window.__csTvCache.store && window.__csTvCache.store.clear()")
        # Start the film from 0 with keys: find its card, OK, then Start over / Play.
        page.evaluate("""t => { const c = Array.from(document.querySelectorAll('.screen.home .card')).find(c => (c.getAttribute('aria-label') || '').indexOf(t) === 0);
            c._activate(); }""", args.title)
        page.wait_for_selector(".screen.title.active .btn.primary")
        time.sleep(1)
        page.evaluate("""() => { const b = Array.from(document.querySelectorAll('.screen.title .btn')).find(b => /Start over/.test(b.textContent))
            || document.querySelector('.screen.title .btn.primary'); b._activate(); }""")
        wait_js(page, "() => window.__csTv && window.__csTv.feed && window.__csTv.feed.stored >= 10")

        def sample(label: str) -> dict:
            s = page.evaluate("""() => { const v = document.querySelector('.screen.player video'), f = window.__csTv.feed;
                const c = window.__csTvCache && window.__csTvCache.store, film = f && c && c.index[f.name];
                return {t: +v.currentTime.toFixed(1), paused: v.paused, ready: v.readyState, stored: film ? film.have.length : null,
                        note: (document.querySelector('.player-note:not(.hidden)') || {}).textContent || ''}; }""")
            s["label"], s["at"] = label, round(time.time(), 1)
            rep["timeline"].append(s)
            print(json.dumps(s), flush=True)
            return s

        sample("before")
        subprocess.run(args.restart, shell=True, check=False)
        down_at = time.time()
        for _ in range(5):
            time.sleep(3)
            sample("server down")
        page.screenshot(path=str(out / "restart-during-outage.png"))
        subprocess.Popen(args.start, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        rep["outage_s"] = round(time.time() - down_at, 1)
        for _ in range(12):
            time.sleep(5)
            last = sample("server back")
        page.screenshot(path=str(out / "restart-after.png"))
        browser.close()
    tl = rep["timeline"]
    during = [s for s in tl if s["label"] == "server down"]
    rep["played_through_outage"] = during[-1]["t"] > during[0]["t"] + 8 and not any(s["paused"] for s in during)
    rep["stored_after_restart"] = tl[-1]["stored"] - during[-1]["stored"]
    (out / "restart-report.json").write_text(json.dumps(rep, indent=2))
    print(json.dumps({k: v for k, v in rep.items() if k != "timeline"}, indent=2))
    return 0 if rep["played_through_outage"] and rep["stored_after_restart"] > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
