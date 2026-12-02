"""Day 27: does Chrome hold Play's requests back? (docs/STREAMING.md "Day 27: Play's requests and Chrome's request
scheduler")

A real headless Chrome against a plain-HTTP/1.1 server on 127.0.0.1 (as the sandbox and the TVs' LAN port serve the
app), in the state the gate's net logs showed (docs/SANDBOX.md "Day 27: where a slow request waited"):

- Chrome rates the connection 3G (forced here with ``--force-effective-connection-type``; in the sandbox the posters
  from the internet set it, and a phone on a poor network gets there by itself);
- eight posters are on their way from another host (``localhost``, so they take no socket from 127.0.0.1) and take
  ``--slow`` seconds each. On screen they are MEDIUM priority.

At 3G Chrome's ResourceScheduler counts each MEDIUM request three times against a cap of 8 "delayable" ones (below
MEDIUM). It holds every delayable request until the posters are done, over HTTP/2 too (measured on day 27). Then the
page asks for:

- ``hls``: hls.js through app.js's real ``ensureHls`` (copied from app/static/app.js at run time). Judged: it must
  start at once (the fix is ``fetchPriority = "high"``);
- ``video``: a ``<video>`` element's first media request (``el.src = …/stream``, a direct play). Reported, not judged:
  a media element's request is LOW whatever its attributes say (preload, fetchpriority, autoplay were tried);
- ``video-art``: the same after app.js's real ``holdArt(true)``, as ``presentPlayer`` calls it when the player opens.
  Judged: it must start at once, because the posters' requests were cancelled.

For each it prints Chrome's priority for the request (CDP ``initialPriority``) and how long it waited from the ask to
the server seeing it: about ``--slow`` when held, a few milliseconds when not. Exit 1 when a judged one was held.

Not collected by pytest, and not in CI (no browser in the CI image, docs/CI.md). Run from clearstream-nas/:

    TMPDIR=/dev/shm nice -n 19 python3 tests/e2e/play_priority.py [--slow 3] [--ect 3G] [--only hls]
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
APP_JS = ROOT / "app/static/app.js"
HLS_JS = ROOT / "app/static/vendor/hls.light.min.js"
POSTERS = 8
HELD_S = 1.0  # a wait this long, with nothing of the page's own in the way, is the scheduler's
GIF = bytes.fromhex("47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b")
JUDGED = {"hls", "video-art"}


def app_source(start: str, end: str, missing: str | None = None) -> str:
    text = APP_JS.read_text()
    at = text.find(start)
    if at < 0 and missing is not None:
        return missing  # an app.js from before the day-27 change, for the before run
    return text[at:text.index(end, at)]


PAGE = """<!doctype html><meta charset=utf-8><title>priority</title>
<body><dialog id="player-dialog"></dialog><div id="row"></div>
<script>
%(app)s
window.asked = {};
window.posters = () => {
  for (let i = 0; i < %(posters)d; i++) {
    const img = new Image(200, 300);
    img.src = "http://localhost:%(port)d/slow?poster=" + i;
    document.getElementById("row").append(img);
  }
};
window.ask = (kind) => {
  window.asked[kind] = Date.now();
  if (kind === "hls") return void ensureHls().catch(() => {});
  if (kind === "video-art") holdArt(true);
  const el = document.createElement("video");
  el.muted = true; el.src = "/api/media/1/stream?" + kind;
  document.getElementById("player-dialog").append(el);
};
</script>"""


def path_of(kind: str) -> str:
    return "/static/vendor/hls.light.min.js" if kind == "hls" else f"/api/media/1/stream?{kind}"


def serve(slow_s: float) -> tuple[ThreadingHTTPServer, dict[str, float]]:
    seen: dict[str, float] = {}
    hls = HLS_JS.read_bytes()
    app = app_source("let hlsLibrary;", "\nconst GENRES") + "\n" + app_source("let heldArt", "\n// ", "function holdArt() {}")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:
            pass

        def answer(self, body: bytes, kind: str) -> None:
            try:
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the browser closed, or cancelled a poster

        def do_GET(self) -> None:
            seen.setdefault(self.path, time.time() * 1000)
            path = self.path.split("?")[0]
            if path == "/":
                page = PAGE % {"app": app, "posters": POSTERS, "port": self.server.server_address[1]}
                self.answer(page.encode(), "text/html; charset=utf-8")
            elif path == "/slow":
                time.sleep(slow_s)
                self.answer(GIF, "image/gif")
            elif path == "/static/vendor/hls.light.min.js":
                self.answer(hls, "text/javascript")
            elif path == "/api/media/1/stream":
                self.answer(b"\0" * 1024, "video/mp4")  # not a film: only when it was asked for counts
            else:
                self.send_error(404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


def run(kind: str, slow_s: float, ect: str) -> dict:
    server, seen = serve(slow_s)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    path = path_of(kind)
    priorities: dict[str, str] = {}
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=[f"--force-effective-connection-type={ect}"])
            page = browser.new_page()
            cdp = page.context.new_cdp_session(page)
            cdp.send("Network.enable")
            cdp.on("Network.requestWillBeSent", lambda e: priorities.setdefault(
                e["request"]["url"].removeprefix(url).split("?v=")[0], e["request"].get("initialPriority")))
            page.goto(url + "/", wait_until="domcontentloaded")  # the load event would wait for the posters
            page.evaluate("window.posters()")
            deadline = time.time() + slow_s / 2
            while not any(k.startswith("/slow") for k in seen) and time.time() < deadline:
                page.wait_for_timeout(20)
            page.wait_for_timeout(400)  # laid out: on screen, so MEDIUM, and all of them asked for
            page.evaluate(f"window.ask({json.dumps(kind)})")
            deadline = time.time() + slow_s * 3
            while path not in seen and time.time() < deadline:
                page.wait_for_timeout(20)
            asked = page.evaluate(f"window.asked[{json.dumps(kind)}]")
            browser.close()
    finally:
        server.shutdown()
    waited = (seen[path] - asked) / 1000 if path in seen else None
    return {"request": kind, "priority": priorities.get(path), "waited_s": None if waited is None else round(waited, 3),
            "held": waited is None or waited >= HELD_S, "judged": kind in JUDGED, "ect": ect, "posters_s": slow_s}


def main() -> int:
    ap = argparse.ArgumentParser(description="Does Chrome hold Play's requests back? (docs/STREAMING.md)")
    ap.add_argument("--slow", type=float, default=3.0, help="each poster's answer time (3 s)")
    ap.add_argument("--ect", default="3G", help="Chrome's network quality estimate (3G, as in the gate's net logs)")
    ap.add_argument("--only", choices=["hls", "video", "video-art"])
    a = ap.parse_args()
    results = [run(kind, a.slow, a.ect) for kind in ([a.only] if a.only else ["hls", "video", "video-art"])]
    for r in results:
        print(json.dumps(r))
    return 1 if any(r["judged"] and r["held"] for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
