"""Day 33 P0 (docs/STREAMING.md "Day 33: a reload keeps the place"): a reload while the film plays leaves the viewer's
spot as the watch point, in real Chrome AND WebKit (Playwright), over a real fMP4 HLS film made with ffmpeg.

The page ends its HLS session on `pagehide`; the element then reads 0, and the `visibilitychange` (hidden) that follows
a reload saved the session's start as the newest checkpoint: the reopened player asked for a session from there. WebKit
fires the same two events in the same order (a few ms apart), so both engines had it.

Not collected by pytest (by hand, or in the desk's gate on the desktop; docs/CI.md "Not in CI"):
    python3 tests/d33_reload_playwright.py [chrome|webkit ...]
Exits 1 when a reload goes back. Needs Playwright with its browsers, Google Chrome (Playwright's Chromium has no
H.264) and ffmpeg.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
START = 40  # the saved point, and so the session's start
LENGTH = 90
VIDEO = "#player-dialog video"
MEDIA = {"id": 1, "title": "Fixture.Film.mkv", "rel_path": "Films/Fixture.Film.mkv", "kind": "video", "size": 2e6,
         "mime": "video/x-matroska", "mtime": 1}
INFO = {"mode": "remux", "reason": "x", "duration": LENGTH, "video": {"codec": "h264"}, "convertible": True,
        "downloading": None, "audio": [{"codec": "aac", "channels": 1}]}
DEFAULTS = {
    "/api/auth/session": {"authenticated": True, "setup_required": False, "username": "sbx-member",
                          "csrf_token": "x", "admin": False},
    "/api/follows": [], "/api/follows/new": [], "/api/entertainment/watchlist": [], "/api/playback": [],
    "/api/entertainment/recommendations": {"hero": None, "rows": []},
    "/api/library": {"items": [], "total": 0, "page": 1, "page_size": 24},
    "/api/health": {"counts": {"ok": 0, "warning": 0, "bad": 0, "unreadable": 0, "unchecked": 0}, "total": 0,
                    "version": 1, "checking": None, "items": []},
    "/api/system/status": {"version": "t", "qbittorrent": "ok", "storage": [], "min_free_bytes": 0,
                           "index": {"running": False, "items": 0}, "sources": {"checked": 0, "failing": []},
                           "legal_notice": ""},
    "/api/media/1": MEDIA, "/api/media/1/playback-info": INFO,
}
MIME = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml",
        ".png": "image/png", ".woff2": "font/woff2", ".json": "application/json",
        ".webmanifest": "application/manifest+json"}
# What the page does around the leave, kept in sessionStorage (it survives the reload): the order of the two events and
# every checkpoint written.
LOG = """(() => {
  const push = (text) => { try { const k = '__ev', a = JSON.parse(sessionStorage.getItem(k) || '[]');
    a.push(Math.round(performance.now()) + ' ' + text); sessionStorage.setItem(k, JSON.stringify(a)); } catch {} };
  addEventListener('pagehide', (e) => push('pagehide persisted=' + e.persisted), true);
  document.addEventListener('visibilitychange', () => push('visibilitychange ' + document.visibilityState), true);
  const set = Storage.prototype.setItem;
  Storage.prototype.setItem = function (a, b) {
    if (String(a).startsWith('clearstream:resume')) push('ckpt ' + JSON.parse(b).position.toFixed(1));
    return set.apply(this, arguments);
  };
})();"""
JSON_TYPE = {"Content-Type": "application/json"}


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)  # noqa: S603, S607


class Nas:
    """The NAS as far as this page asks: the watch point, the session ask, the session's files."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.film = work / "film.mp4"
        ffmpeg("-f", "lavfi", "-i", f"testsrc=size=160x90:rate=15:duration={LENGTH}",
               "-f", "lavfi", "-i", f"sine=frequency=440:duration={LENGTH}",
               "-c:v", "libx264", "-profile:v", "baseline", "-pix_fmt", "yuv420p", "-g", "15", "-keyint_min", "15",
               "-sc_threshold", "0", "-b:v", "60k", "-c:a", "aac", "-b:a", "24k", "-shortest", str(self.film))
        self.cuts: dict[int, Path] = {}
        self.point: dict[str, float] = {}
        self.puts: list[float] = []
        self.asks: list[int] = []
        self.reset()

    def reset(self) -> None:
        self.point = {"position": START, "duration": LENGTH, "updated_at": 1}
        self.puts = []
        self.asks = []

    def cut(self, start: int) -> Path:
        """The film from `start` as an fMP4 HLS stream: what the NAS's remux session cuts."""
        if start not in self.cuts:
            out = self.work / f"s{start}"
            out.mkdir()
            ffmpeg("-ss", str(start), "-i", str(self.film), "-c", "copy", "-f", "hls", "-hls_time", "4",
                   "-hls_playlist_type", "vod", "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
                   "-hls_segment_filename", str(out / "seg%d.m4s"), str(out / "index.m3u8"))
            self.cuts[start] = out
        return self.cuts[start]

    def answer(self, route) -> None:
        request = route.request
        found = re.match(r"http://clearstream\.test(/[^?]*)(\?.*)?", request.url)
        if not found:
            route.abort()
            return
        path, query = found.group(1), found.group(2) or ""
        if path == "/" or path.startswith("/static/"):
            file = STATIC / ("index.html" if path == "/" else path[len("/static/"):])
            if file.is_file():
                route.fulfill(status=200, body=file.read_bytes(), headers={
                    "Content-Type": MIME.get(file.suffix, "application/octet-stream"), "Cache-Control": "no-store"})
            else:
                route.fulfill(status=404, body="")
        elif path == "/api/playback/1" and request.method == "PUT":
            body = json.loads(request.post_data)
            self.puts.append(body["position"])
            self.point.update(position=body["position"], updated_at=body["observed_at"])
            route.fulfill(status=204, body="")
        elif path == "/api/playback/1":
            route.fulfill(status=200, body=json.dumps({**self.point, "server_time": time.time()}), headers=JSON_TYPE)
        elif path == "/api/media/1/hls":
            match = re.search(r"start=([\d.]+)", query)
            start = int(float(match.group(1))) if match else 0
            self.asks.append(start)
            self.cut(start)
            route.fulfill(status=200, headers=JSON_TYPE, body=json.dumps({
                "session": f"s{start}", "playlist": f"/api/media/hls/s{start}/index.m3u8", "start": start,
                "timeline": "vod"}))
        elif session := re.match(r"/api/media/hls/s(\d+)(?:/(.+))?$", path):
            self.answer_session(route, int(session.group(1)), session.group(2))
        elif path in DEFAULTS and request.method == "GET":
            route.fulfill(status=200, body=json.dumps(DEFAULTS[path]), headers=JSON_TYPE)
        else:
            route.fulfill(status=404, body='{"detail":"x"}', headers=JSON_TYPE)

    def answer_session(self, route, start: int, name: str | None) -> None:
        if not name:  # the session's DELETE
            route.fulfill(status=204, body="")
        elif name == "stats":
            route.fulfill(status=200, body="{}", headers=JSON_TYPE)
        else:
            file = self.cut(start) / name
            kind = {".m3u8": "application/vnd.apple.mpegurl", ".mp4": "video/mp4"}.get(file.suffix, "video/iso.segment")
            route.fulfill(status=200, body=file.read_bytes(), headers={"Content-Type": kind})


def reload_once(pw, nas: Nas, name: str) -> bool:
    nas.reset()
    launched = pw.chromium.launch(channel="chrome") if name == "chrome" else getattr(pw, name).launch()
    context = launched.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    context.add_init_script(LOG)
    context.route("**/*", nas.answer)
    page.goto("http://clearstream.test/#/watch/1")
    page.wait_for_selector(VIDEO, timeout=20000)
    page.evaluate(f'document.querySelector("{VIDEO}").play().catch(() => {{}})')
    page.wait_for_function(
        f'(() => {{ const v = document.querySelector("{VIDEO}"); return v && !v.paused && v.currentTime > 8; }})()',
        timeout=40000)
    spot = START + page.evaluate(f'document.querySelector("{VIDEO}").currentTime')
    puts, asks = len(nas.puts), len(nas.asks)
    page.reload()
    page.wait_for_selector(VIDEO, timeout=20000)
    time.sleep(2)
    events = page.evaluate('JSON.parse(sessionStorage.getItem("__ev") || "[]")')[-4:]
    saved, asked = nas.puts[puts:], nas.asks[asks:]
    ok = bool(asked) and asked[0] >= int(spot) - 2 and all(p >= spot - 2 for p in saved)
    print(f"{name}: playing at {spot:.1f} s (session began at {START}); after the reload: "
          f"saves {[round(p, 1) for p in saved]}, session asked from {asked}; last events {events}; "
          f"{'ok' if ok else 'FAILED: it went back'}")
    launched.close()
    return ok


def main() -> int:
    if shutil.which("ffmpeg") is None:
        print("no ffmpeg")
        return 2
    work = Path(tempfile.mkdtemp(prefix="cs-d33-"))
    try:
        nas = Nas(work)
        with sync_playwright() as pw:
            results = [reload_once(pw, nas, name) for name in (sys.argv[1:] or ["chrome", "webkit"])]
        return 0 if all(results) else 1
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
