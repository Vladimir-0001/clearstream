"""Day 47 engine restart mid-play (docs/STREAMING.md "Day 47: engine restart mid-play"), in Playwright's WebKit (the
iPhone's engine) and Chrome: the checks in tests/d47_ended_browser.cjs (real Chrome, CI), as a manual gate.

    python3 tests/d47_ended_engines.py [chrome|webkit ...] [--static DIR]   (Playwright + ffmpeg; not in CI)

The page's own hls.js instance raises "bufferAppendError … MediaSource readyState: ended" (not fatal) while a copy
still downloading plays. hls.js re-attaches the element before the page's listener runs (recoverMediaError), so the
element reads paused at 0:00 with no "pause" event.
B1  playing: it plays on by itself past the spot, quietly, with no new session (base: paused for good)
B2  the viewer paused first: it stays paused, with no new session and no words
--static DIR runs the same checks on another tree's app/static (fail-before). No request leaves the machine."""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import d34_card_glow_engines as base

DURATION = 90
MEDIA = {"id": 1, "title": "Fixture.Film.mkv", "rel_path": "Films/Fixture.Film.mkv", "kind": "video", "size": 2e6,
         "mime": "video/x-matroska", "mtime": 1}
INFO = {"mode": "remux", "reason": "Plays after a remux", "duration": DURATION, "video": {"codec": "h264"}, "convertible": True,
        "downloading": {"fraction": 0.5, "playable_seconds": DURATION}, "audio": [{"codec": "aac", "channels": 1}]}
VIDEO = "#player-dialog video"
CAPTURE = """(() => {
  let H;
  Object.defineProperty(window, 'Hls', { configurable: true, get: () => H, set(v) {
    H = v;
    const attach = v && v.prototype && v.prototype.attachMedia;
    if (attach && !attach.d47) { v.prototype.attachMedia = function (m) { window.__d47hls = this; return attach.call(this, m); }; v.prototype.attachMedia.d47 = true; }
  } });
})();"""
RAISE = """(sel) => {
  const h = window.__d47hls, H = window.Hls, v = document.querySelector(sel);
  window.__d47emptied = false;
  v.addEventListener('emptied', () => { window.__d47emptied = true; }, { once: true });
  h.trigger(H.Events.ERROR, { type: H.ErrorTypes.MEDIA_ERROR, details: H.ErrorDetails.BUFFER_APPEND_ERROR, fatal: false,
    sourceBufferName: 'video', error: new Error('video SourceBuffer error. MediaSource readyState: ended'),
    frag: { start: Math.floor(v.currentTime) + 4, duration: 4 } });
}"""


class Films:
    def __init__(self, root: Path):
        self.root, self.cuts = root, {}
        self.film = root / "film.mp4"
        self.ff("-f", "lavfi", "-i", f"testsrc=size=160x90:rate=15:duration={DURATION}", "-f", "lavfi", "-i",
                f"sine=frequency=440:duration={DURATION}", "-c:v", "libx264", "-profile:v", "baseline", "-pix_fmt", "yuv420p",
                "-g", "15", "-keyint_min", "15", "-sc_threshold", "0", "-b:v", "60k", "-c:a", "aac", "-b:a", "24k", "-shortest",
                str(self.film))

    @staticmethod
    def ff(*args):
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, capture_output=True)  # noqa: S603, S607

    def cut(self, start: int) -> Path:
        if start not in self.cuts:
            out = self.root / f"s{start}"
            out.mkdir()
            self.ff("-ss", str(start), "-i", str(self.film), "-c", "copy", "-f", "hls", "-hls_time", "4", "-hls_playlist_type", "vod",
                    "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4", "-hls_segment_filename",
                    str(out / "seg%d.m4s"), str(out / "index.m3u8"))
            self.cuts[start] = out
        return self.cuts[start]


class Nas(base.World):
    def __init__(self, static: Path, films: Films):
        super().__init__(static, {"hero": None, "rows": []}, {})
        self.films, self.asks = films, []

    def handle(self, route):
        url = urlsplit(route.request.url)
        path = url.path
        if path == "/api/media/1":
            return route.fulfill(json=MEDIA)
        if path == "/api/media/1/playback-info":
            return route.fulfill(json=INFO)
        if path == "/api/playback/1":
            if route.request.method == "PUT":
                return route.fulfill(status=204)
            return route.fulfill(json={"position": 0, "duration": DURATION, "updated_at": 1, "server_time": 1})
        if path == "/api/media/1/hls":
            start = int(float(parse_qs(url.query).get("start", ["0"])[0] or 0))
            self.asks.append(start)
            self.films.cut(start)
            return route.fulfill(json={"session": f"s{start}", "playlist": f"/api/media/hls/s{start}/index.m3u8", "start": start,
                                       "timeline": "vod"})
        if path.startswith("/api/media/hls/s"):
            parts = path[len("/api/media/hls/s"):].split("/", 1)
            if len(parts) == 1:
                return route.fulfill(status=204)
            if parts[1] == "stats":
                return route.fulfill(json={})
            file = self.films.cut(int(parts[0])) / parts[1]
            if not file.is_file():
                return route.fulfill(status=404, json={"detail": "no"})
            kind = "application/vnd.apple.mpegurl" if file.suffix == ".m3u8" else "video/mp4" if file.suffix == ".mp4" else "video/iso.segment"
            return route.fulfill(status=200, body=file.read_bytes(), content_type=kind)
        return super().handle(route)


def ended_under(browser, static: Path, films: Films, pause_first: bool) -> dict:
    nas, errors = Nas(static, films), []
    ctx = browser.new_context(**base.DESKTOP)
    try:
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(CAPTURE)
        page.route("**/*", nas.handle)
        page.goto(f"{base.ORIGIN}/#/watch/1")
        page.wait_for_selector(VIDEO, state="attached")
        page.evaluate("(sel) => { const v = document.querySelector(sel); v.muted = true; return v.play().catch(() => {}); }", VIDEO)
        page.wait_for_function("(sel) => { const v = document.querySelector(sel); return v && !v.paused && v.currentTime > 6 && !!window.__d47hls; }",
                               arg=VIDEO, timeout=30000)
        if pause_first:
            page.evaluate("(sel) => document.querySelector(sel).pause()", VIDEO)
            page.wait_for_timeout(1000)
        asked, spot = len(nas.asks), page.evaluate("(sel) => document.querySelector(sel).currentTime", VIDEO)
        page.evaluate(RAISE, VIDEO)
        page.wait_for_timeout(6000)
        got = page.evaluate("""(sel) => { const v = document.querySelector(sel), n = document.querySelector('#player-dialog .player-note, #player-dialog .player-error');
          return { paused: v.paused, time: v.currentTime, note: n ? n.textContent.trim() : '', emptied: window.__d47emptied }; }""", VIDEO)
        return {**got, "spot": spot, "asks": nas.asks[asked:], "errors": errors}
    finally:
        ctx.close()


def main() -> int:
    from playwright.sync_api import sync_playwright

    args, static = sys.argv[1:], base.ROOT / "app/static"
    if "--static" in args:
        i = args.index("--static")
        static, args = Path(args[i + 1]), args[:i] + args[i + 2:]
    bad = 0
    with tempfile.TemporaryDirectory(prefix="cs-d47-") as tmp, sync_playwright() as pw:
        films = Films(Path(tmp))
        for engine in args or ["chrome", "webkit"]:
            browser = pw.webkit.launch() if engine == "webkit" else pw.chromium.launch(executable_path=base.CHROME)
            try:
                b1 = ended_under(browser, static, films, pause_first=False)
                ok1 = b1["emptied"] and not b1["paused"] and b1["time"] > b1["spot"] + 2 and not b1["asks"] and "again" not in b1["note"] and not b1["errors"]
                print(("ok   " if ok1 else "FAIL ") + f"{engine} B1 playing: paused={b1['paused']} {b1['spot']:.1f}s -> {b1['time']:.1f}s "
                      f"re-attached={b1['emptied']} asks={b1['asks']} note={b1['note']!r} errors={len(b1['errors'])}")
                b2 = ended_under(browser, static, films, pause_first=True)
                ok2 = b2["paused"] and not b2["asks"] and "again" not in b2["note"] and not b2["errors"]
                print(("ok   " if ok2 else "FAIL ") + f"{engine} B2 viewer paused: paused={b2['paused']} re-attached={b2['emptied']} "
                      f"asks={b2['asks']} note={b2['note']!r} errors={len(b2['errors'])}")
                bad += (not ok1) + (not ok2)
            finally:
                browser.close()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
