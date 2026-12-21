"""Clearstream TV end to end in real Chrome at 1920x1080, driven only by remote keys.

    python3 tests/e2e/tv_flow.py --base http://127.0.0.1:PORT --password-file FILE --out DIR [--user admin] [--ua webos]

BASE serves the TV app at /tv/ on the same origin as a Clearstream server (tools/serve.py in front of
tools/local-server.sh, or a server with the proposed /tv/ mount). The library must hold the synthetic
media from tools/make-media.sh. Arrow keys, Enter and Back (webOS 461, Tizen 10009, Escape) simulate
the remote; the on-screen keyboard is driven with arrows to type the username (a fresh browser opens
sign-in on Username; a TV that signed in before opens on Password) and the password. Writes screenshots and
DIR/report.json with timings (press-to-picture, greedy download, instant seeks, reopen from storage).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

UAS = {
    "webos": "Mozilla/5.0 (Web0S; Linux/SmartTV) AppleWebKit/537.36 (KHTML, like Gecko)"
        " Chrome/120.0 Safari/537.36 WebAppManager",
    "tizen": "Mozilla/5.0 (SMART-TV; LINUX; Tizen 6.5) AppleWebKit/537.36 (KHTML, like Gecko)"
        " Chrome/120.0 TV Safari/537.36",
}


class Flow:
    def __init__(self, page: Page, base: str, out: Path) -> None:
        self.page, self.base, self.out = page, base, out
        self.report: dict[str, object] = {"steps": [], "console_errors": []}
        self.n = 0

    # ----- helpers
    def step(self, name: str, **data: object) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] {name} {json.dumps(data) if data else ''}", flush=True)
        self.report["steps"].append({"step": name, **data})

    def shot(self, name: str) -> str:
        self.n += 1
        path = self.out / f"{self.n:02d}-{name}.png"
        self.page.screenshot(path=str(path))
        return str(path)

    def key(self, name: str, times: int = 1, delay: float = 0.12) -> None:
        for _ in range(times):
            self.page.keyboard.press(name)
            time.sleep(delay)

    def tv_key(self, code: int) -> None:
        """A remote key that a desktop keyboard does not have (webOS Back 461, Tizen Back 10009), pressed and released
        like a remote does: without the keyup, the app's PressGate (core.js, day 24) takes the next Back within 750 ms
        for this one held down and drops it."""
        self.page.evaluate("""code => {
            for (const type of ['keydown', 'keyup']) {
                const e = new KeyboardEvent(type, {bubbles: true, cancelable: true});
                Object.defineProperty(e, 'keyCode', {get: () => code});
                document.dispatchEvent(e);
            }
        }""", code)
        time.sleep(0.25)

    def focused(self) -> dict:
        return self.page.evaluate("""() => {
            const el = document.querySelector('.is-focus');
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return {text: el.textContent.trim().slice(0, 80), label: el.getAttribute('aria-label') || '',
                    cls: el.className, x: r.left + r.width / 2, y: r.top + r.height / 2,
                    visible: r.right > 0 && r.left < innerWidth && r.bottom > 0 && r.top < innerHeight};
        }""")

    def assert_focus_visible(self, where: str) -> None:
        f = self.focused()
        assert f and f["visible"], f"no visible focus on {where}: {f}"

    def walk_to(self, predicate_js: str, max_steps: int = 60) -> dict:
        """Move with arrows towards the element matching predicate_js(el) until it has the focus."""
        for _ in range(max_steps):
            target = self.page.evaluate(f"""() => {{
                const pred = {predicate_js};
                const els = Array.from(document.querySelectorAll('.screen.active .f, .modal .f')).filter(pred);
                const cur = document.querySelector('.is-focus');
                if (!els.length) return null;
                if (els.indexOf(cur) >= 0) return {{done: true}};
                const t = els[0].getBoundingClientRect(), c = cur.getBoundingClientRect();
                return {{dx: (t.left + t.width / 2) - (c.left + c.width / 2),
                        dy: (t.top + t.height / 2) - (c.top + c.height / 2)}};
            }}""")
            if target is None:
                raise AssertionError(f"no element matches {predicate_js}")
            if target.get("done"):
                return self.focused()
            if abs(target["dy"]) > 20:
                self.key("ArrowDown" if target["dy"] > 0 else "ArrowUp", delay=0.08)
            else:
                self.key("ArrowRight" if target["dx"] > 0 else "ArrowLeft", delay=0.08)
        raise AssertionError(f"could not reach {predicate_js}: focus {self.focused()}")

    def osk_type(self, text: str) -> None:
        """Type on the on-screen keyboard with arrows + OK; digits with the remote's number keys."""
        for ch in text:
            if ch.isdigit():
                self.page.keyboard.press(ch)  # the remote's number keys (keyCode 48-57)
                time.sleep(0.05)
                continue
            page = "ABC" if ch.isupper() else "abc" if ch.isalpha() or ch in "-_" else "sym"
            current = self.page.evaluate("""() => {
                const k = Array.from(document.querySelectorAll('.screen.active .osk .key')).map(e => e.textContent);
                return k.indexOf('A') >= 0 ? 'ABC' : k.indexOf('a') >= 0 ? 'abc' : 'sym';
            }""")
            if current != page:
                # Page keys: "ABC"/"abc" toggles case (from symbols it goes to ABC); "123 #+=" opens symbols,
                # whose own key then reads "abc".
                toggle = {"ABC": "ABC", "sym": "123 #+="}.get(page, "abc")
                self.walk_to(f"el => el.classList.contains('key') && el.textContent === {json.dumps(toggle)}")
                self.key("Enter")
            self.walk_to(f"el => el.classList.contains('key') && el.textContent === {json.dumps(ch)}")
            self.key("Enter", delay=0.05)

    def wait(self, js: str, timeout: float = 30, what: str = "") -> object:
        end = time.time() + timeout
        while time.time() < end:
            v = self.page.evaluate(js)
            if v:
                return v
            time.sleep(0.2)
        where = self.page.evaluate("""() => {
            const a = document.querySelector('.screen.active'), f = document.activeElement;
            const m = document.querySelector('.modal:not(.hidden)');
            return {screen: a && a.className,
                    focus: f && (f.className + ' ' + (f.textContent || '').slice(0, 40)).trim(),
                    modal: m && (m.textContent || '').slice(0, 80)};
        }""")
        raise AssertionError(f"timed out: {what or js}; now {where}")

    def api(self, path: str) -> object:
        return self.page.evaluate("p => fetch(p, {credentials: 'same-origin'}).then(r => r.json())", path)

    def player_state(self) -> dict:
        return self.page.evaluate("""() => {
            const v = document.querySelector('.screen.player video');
            const m = window.__csTv || {};
            const f = m.feed;
            return {t: v ? v.currentTime : null, paused: v ? v.paused : null, ready: v ? v.readyState : null,
                    last: m.last || null, stored: f ? f.stored : null, complete: f ? f.complete : null,
                    stats: f ? f.stats : null, segments: f ? f.segments.length : null,
                    subs: (document.querySelector('.subs') || {}).textContent || '',
                    title: (document.querySelector('.osd-top h1') || {}).textContent || ''};
        }""")


def run(args: argparse.Namespace) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    password = Path(args.password_file).read_text().strip()
    fragment_requests: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True,
                                     args=["--autoplay-policy=no-user-gesture-required", "--disable-gpu"])
        ctx = browser.new_context(viewport={"width": 1920, "height": 1080},
                                  user_agent=UAS.get(args.ua) if args.ua else None)
        page = ctx.new_page()
        page.set_default_timeout(120000)  # the test machine also runs emulators and builds
        if args.throttle:
            # A phone-grade Tailscale link: 70 ms, 20 Mbit/s down (as docs/STREAMING.md's live tests).
            cdp = ctx.new_cdp_session(page)
            cdp.send("Network.enable")
            cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 70,
                     "downloadThroughput": 20e6 / 8, "uploadThroughput": 10e6 / 8})
            flow_note = "throttled 70 ms / 20 Mbit/s"
        else:
            flow_note = "unthrottled loopback"
        flow = Flow(page, args.base, out)
        flow.report["network"] = flow_note
        page.on("console", lambda m: flow.report["console_errors"].append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: flow.report["console_errors"].append("pageerror: " + str(e)))
        page.on("request", lambda r: fragment_requests.append(r.url)
            if "/api/media/hls/" in r.url and "/seg" in r.url else None)
        saves: list[dict] = []
        flow.report["progress_puts"] = saves
        page.on("response",
            lambda r: saves.append({"t": round(time.time(), 1), "body": r.request.post_data, "status": r.status})
                if r.request.method == "PUT" and "/api/playback/" in r.url else None)

        # 1. Sign in with the on-screen keyboard
        page.goto(args.base + "/tv/", wait_until="domcontentloaded")
        flow.wait("() => document.querySelector('.screen.signin.active .osk')", 20, "sign-in screen")
        flow.assert_focus_visible("sign-in")
        flow.shot("signin")
        editing = "() => (document.querySelector('.screen.signin.active .field.editing .label') || {}).textContent"
        if page.evaluate(editing) == "Username":
            t0 = time.time()
            flow.osk_type(args.user)
            flow.step("typed username with the OSK", chars=len(args.user), seconds=round(time.time() - t0, 1))
            flow.walk_to("el => el.classList.contains('osk-done')")  # "Next"
            flow.key("Enter")
            flow.wait(f"() => ({editing})() === 'Password'", 10, "password field")
        t0 = time.time()
        flow.osk_type(password)
        flow.step("typed password with the OSK", chars=len(password), seconds=round(time.time() - t0, 1))
        flow.shot("signin-typed")  # the password field shows dots only
        flow.walk_to("el => el.classList.contains('osk-done')")  # "Sign in"
        flow.key("Enter")
        flow.wait("() => document.querySelector('.screen.home.active .row .card')", 120, "home rows")
        # Start every run from zero: earlier runs left resume points on this test server.
        reset = page.evaluate("""async () => {
            const s = await (await fetch('/api/auth/session', {credentials: 'same-origin'})).json();
            const lib = await (await fetch('/api/library?page_size=100', {credentials: 'same-origin'})).json();
            let n = 0;
            for (const it of lib.items) for (const f of it.files) {
                await fetch('/api/playback/' + f.media.id, {method: 'PUT', credentials: 'same-origin',
                    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': s.csrf_token},
                    body: JSON.stringify({position: 0, duration: 100, observed_at: Date.now() / 1000})});
                n++;
            }
            return n;
        }""")
        flow.step("reset resume points", files=reset)
        page.reload(wait_until="domcontentloaded")
        flow.wait("() => document.querySelector('.screen.home.active .row .card')", 120, "home rows")
        time.sleep(1.5)
        flow.assert_focus_visible("home")
        rows = page.evaluate("() => Array.from(document.querySelectorAll('.screen.home .row h2'))"
            ".map(h => h.firstChild.textContent)")
        flow.step("home", rows=rows)
        flow.shot("home")

        # 2. Browse: down through rows, right along one, check the focus stays visible
        flow.key("ArrowRight", 2)
        flow.key("ArrowDown")
        flow.assert_focus_visible("home row 2")
        time.sleep(0.6)
        flow.shot("home-browse")
        flow.key("ArrowUp", 6)
        flow.assert_focus_visible("top bar")
        top = flow.focused()
        flow.step("up to the top bar", focus=top["text"])

        # 3. Title page of a film
        flow.walk_to("el => (el.getAttribute('aria-label') || '').indexOf('Night of the Living Dead') === 0")
        time.sleep(0.6)
        flow.shot("home-hero")
        flow.key("Enter")
        flow.wait("() => document.querySelector('.screen.title.active .btn.primary')", 20, "title page")
        time.sleep(1.5)
        flow.assert_focus_visible("title")
        flow.shot("title")

        # 4. Play: press-to-picture, greedy download
        flow.walk_to("el => el.classList.contains('btn') && /Play|Resume/.test(el.textContent)")
        flow.key("Enter")
        flow.wait("() => window.__csTv && window.__csTv.last && "
            "document.querySelector('.screen.player.active')", 40, "first frame")
        st = flow.player_state()
        flow.step("press to picture", ms=st["last"]["pressToPicture"], engine=st["last"]["engine"])
        flow.report["press_to_picture_ms"] = st["last"]["pressToPicture"]
        flow.shot("player-osd")
        g0 = time.time()
        for _ in range(80):  # report progress; a loaded test machine makes the server's ffmpeg slow
            if flow.page.evaluate("() => window.__csTv.feed && window.__csTv.feed.complete"):
                break
            print("   stored", flow.player_state()["stored"], "of", flow.player_state()["segments"], flush=True)
            time.sleep(5)
        flow.wait("() => window.__csTv.feed && window.__csTv.feed.complete", 30, "whole film stored")
        st = flow.player_state()
        flow.report["greedy_whole_film_s"] = round(time.time() - g0 + st["last"]["pressToPicture"] / 1000, 1)
        flow.report["greedy_stats"] = st["stats"]
        flow.step("whole film on this TV", seconds=flow.report["greedy_whole_film_s"],
            fragments=st["segments"], stats=st["stats"])
        storage = page.evaluate("() => (navigator.storage && navigator.storage.estimate"
            " ? navigator.storage.estimate() : Promise.resolve(null))")
        flow.report["storage_estimate"] = storage
        flow.report["cache_budget"] = page.evaluate("() => window.__csTvCache && window.__csTvCache.budget")

        # 5. Seeks: three quick → presses = one +30 s seek; then instant seeks with the server's fragments blocked
        def presses_to(target: float) -> None:
            t = flow.player_state()["t"]
            n = round((target - t) / 10)
            flow.key("ArrowRight" if n > 0 else "ArrowLeft", abs(n), delay=0.05)

        presses_to(40)  # also hides nothing: the OSD stays hidden while seeking
        time.sleep(2)
        flow.key("ArrowRight", 3, delay=0.15)  # (OSD hidden) three presses
        before = flow.player_state()["t"]
        flow.shot("seek-bubble")
        time.sleep(1.5)
        after = flow.player_state()["t"]
        flow.step("3x right = one seek", before=round(before, 1), after=round(after, 1))
        assert 20 < after - before < 40, (before, after)

        page.route("**/api/media/hls/**", lambda route: route.abort()
            if ("/seg" in route.request.url or "/init" in route.request.url) else route.continue_())
        seg_before = len(fragment_requests)
        seeks = []
        for target in (200, 60):
            t_from = flow.player_state()["t"]
            presses_to(target)
            start = time.time()
            # commit after 0.7 s of no presses, then playback continues from storage
            flow.wait(f"() => {{ const v = document.querySelector('.screen.player video');"
                f" return Math.abs(v.currentTime - {target}) < 12 && v.readyState >= 3 && !v.seeking; }}",
                15, "seek done")
            seeks.append({"from": round(t_from, 1), "to": round(flow.player_state()["t"], 1),
                "seconds_incl_0.7s_batch": round(time.time() - start, 2)})
        flow.report["instant_seeks_server_blocked"] = seeks
        flow.report["fragment_requests_while_blocked"] = len(fragment_requests) - seg_before
        flow.step("seeks with server fragments blocked", seeks=seeks)
        page.unroute("**/api/media/hls/**")

        # 6. Audio and subtitle pickers
        flow.key("ArrowDown")
        flow.walk_to("el => el.classList.contains('osd-btn') && el.textContent.indexOf('Subtitles') >= 0")
        flow.key("Enter")
        flow.wait("() => !document.querySelector('.menu').classList.contains('hidden')", 5, "subtitle menu")
        flow.shot("subtitle-menu")
        flow.walk_to("el => el.classList.contains('menu-item') && el.textContent.indexOf('English') >= 0")
        flow.key("Enter")
        flow.wait("() => (document.querySelector('.subs') || {}).textContent", 10, "subtitle text")
        flow.step("subtitles", text=flow.player_state()["subs"])
        flow.shot("subtitles")
        flow.key("ArrowDown")
        flow.walk_to("el => el.classList.contains('osd-btn') && el.textContent.indexOf('Audio') >= 0")
        flow.key("Enter")
        flow.wait("() => !document.querySelector('.menu').classList.contains('hidden')", 5, "audio menu")
        flow.shot("audio-menu")
        t_audio = flow.player_state()["t"]
        flow.walk_to("el => el.classList.contains('menu-item') && el.textContent.indexOf('French') >= 0")
        flow.key("Enter")
        flow.wait(f"() => {{ const v = document.querySelector('.screen.player video');"
            f" return !v.paused && v.currentTime > {t_audio} - 5 && v.readyState >= 3; }}", 40, "playing French audio")
        flow.step("audio switched to French", at=round(flow.player_state()["t"], 1))
        t_ff = flow.player_state()["t"]
        for _ in range(7):
            flow.tv_key(417)  # the remote's fast-forward key: 7 presses = one +70 s seek
        flow.wait(f"() => document.querySelector('.screen.player video').currentTime > {t_ff} + 60", 15, "fast forward")
        flow.tv_key(19)  # pause key
        time.sleep(1)
        flow.step("FF x7 then Pause", at=round(flow.player_state()["t"], 1), paused=flow.player_state()["paused"])
        assert flow.player_state()["paused"]
        flow.tv_key(415)  # play key
        time.sleep(1)
        assert not flow.player_state()["paused"]

        # 7. Leave the player: progress saved to the server
        flow.key("Escape")
        flow.wait("() => document.querySelector('.screen.title.active')", 10, "back to title")
        time.sleep(1.5)
        media_id = page.evaluate("() => (window.__csTv.last || {}).media")
        for _ in range(40):  # the last PUT may still be on its way through a loaded server
            saved = flow.api(f"/api/playback/{media_id}")
            if saved.get("position", 0) > 100:
                break
            time.sleep(0.5)
        flow.step("progress on the server", position=saved.get("position"))
        assert saved.get("position", 0) > 100, (saved, saves[-6:])
        flow.shot("title-resume")
        flow.tv_key(461)  # webOS Back
        flow.wait("() => document.querySelector('.screen.home.active')", 10, "home via webOS Back")
        time.sleep(2)
        rows = page.evaluate("() => Array.from(document.querySelectorAll('.screen.home .row h2'))"
            ".map(h => h.firstChild.textContent)")
        flow.step("home after watching", rows=rows)
        assert rows and rows[0] == "Continue watching", rows
        flow.shot("home-continue")

        # 8. Series: episodes, next episode
        flow.walk_to("el => (el.getAttribute('aria-label') || '').indexOf('Hallowmark') === 0")
        flow.key("Enter")
        flow.wait("() => document.querySelector('.screen.title.active .ep')", 30, "episodes")
        time.sleep(1.5)
        flow.shot("series")
        flow.walk_to("el => el.classList.contains('ep') && el.querySelector('b').textContent.indexOf('1.') === 0")
        flow.shot("series-episode-focus")
        flow.key("Enter")
        flow.wait("() => window.__csTv.last && document.querySelector('.screen.player.active')"
            " && document.querySelector('.screen.player video').currentTime > 0.5", 150, "episode 1 playing")
        first_media = page.evaluate("() => window.__csTv.last.media")
        flow.key("ArrowRight", 12, delay=0.05)  # +120 s of a 150 s episode, one seek
        flow.wait("() => !document.querySelector('.upnext').classList.contains('hidden')", 40, "up next card")
        flow.shot("up-next")
        flow.wait(f"() => window.__csTv.last && window.__csTv.last.media !== {first_media}", 30, "next episode started")
        next_media = page.evaluate("() => window.__csTv.last.media")
        flow.step("next episode", from_media=first_media, to_media=next_media, title=flow.player_state()["title"])
        flow.tv_key(10009)  # Tizen Back
        flow.wait("() => document.querySelector('.screen.title.active')", 10, "back to series via Tizen Back")

        # 9. Search with the OSK
        flow.key("Escape")
        flow.wait("() => document.querySelector('.screen.home.active')", 10, "home")
        flow.key("ArrowUp", 8)
        flow.walk_to("el => el.getAttribute('data-tab') === 'search'")
        flow.key("Enter")
        flow.wait("() => document.querySelector('.screen.search.active .osk')", 10, "search")
        flow.osk_type("car")
        flow.wait("() => Array.from(document.querySelectorAll('.screen.search .card'))"
            ".some(c => (c.getAttribute('aria-label') || '').indexOf('Carnival') === 0)", 20, "search result")
        time.sleep(2)
        flow.shot("search")

        # 10. Settings and the exit dialog
        flow.key("ArrowUp", 8)
        flow.walk_to("el => el.getAttribute('data-tab') === 'settings'")
        flow.key("Enter")
        flow.wait("() => document.querySelector('.screen.settings.active .setting')", 10, "settings")
        time.sleep(1)
        flow.shot("settings")
        flow.key("Escape")
        time.sleep(0.5)
        flow.key("Escape")
        flow.wait("() => document.querySelector('.modal')", 10, "exit dialog")
        flow.shot("exit-dialog")
        flow.key("ArrowRight")
        flow.key("Enter")

        # 11. Reopen: the film starts from storage without fragment requests
        page.reload(wait_until="domcontentloaded")
        flow.wait("() => document.querySelector('.screen.home.active .row .card')", 30, "home after reload")
        time.sleep(1.5)
        flow.walk_to("el => (el.getAttribute('aria-label') || '').indexOf('Continue Night of the Living Dead') === 0")
        seg_before = len(fragment_requests)
        flow.key("Enter")
        flow.wait("() => window.__csTv && window.__csTv.last", 40, "reopen first frame")
        time.sleep(3)
        st = flow.player_state()
        flow.report["reopen_press_to_picture_ms"] = st["last"]["pressToPicture"]
        flow.report["reopen_fragment_requests"] = len(fragment_requests) - seg_before
        flow.step("reopen from storage", ms=st["last"]["pressToPicture"],
            network_fragments=len(fragment_requests) - seg_before,
                  engine=st["last"]["engine"])
        flow.shot("reopen")
        flow.key("Escape")
        time.sleep(1)
        browser.close()
    errors = [e for e in flow.report["console_errors"] if "favicon" not in e]
    flow.report["console_errors"] = errors
    (out / "report.json").write_text(json.dumps(flow.report, indent=2))
    print(json.dumps({k: v for k, v in flow.report.items() if k != "steps"}, indent=2))
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--password-file", required=True)
    ap.add_argument("--user", default="admin", help="typed when sign-in opens on Username (a fresh browser)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--ua", choices=sorted(UAS), default=None)
    ap.add_argument("--throttle", action="store_true", help="70 ms latency, 20 Mbit/s down")
    sys.exit(run(ap.parse_args()))
