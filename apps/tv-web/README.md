# Static TV: LG webOS, Samsung Tizen, Android TV and TV browsers

A dedicated 10-foot app for Static: 1920×1080 layout, big type, remote-control (D-pad)
navigation with an always-visible focus, Netflix-like home rows, a TV title page with
seasons and episodes, and a TV player with an on-screen display (OSD), audio and subtitle
pickers, next episode, and the **greedy cache** (the film is collected onto the TV while
it plays).

The TV interface runs at `/tv/`. The Samsung launcher is signed for
device testing. See [TV store releases](../../docs/TV-STORES.md) for the Samsung
hosted-app restriction and the Google TV build. The original proxy remains useful
for local development.

See the [platform scorecard](../README.md) for the original Chrome and webOS checks.

## How it works

```
 TV (packaged launcher, file://)            Clearstream server (one origin)
 ┌──────────────────────────────┐   probe   ┌────────────────────────────────────────┐
 │ launcher/: server address,   │ ────────► │ /tv/        this app (www/)            │
 │ remembered; opens SERVER/tv/ │ navigate  │ /api/...    same API as the web app    │
 └──────────────────────────────┘ ────────► │ /api/media/hls/...  VOD HLS fragments  │
                                            └────────────────────────────────────────┘
```

- **Why the app is served by the server, not bundled in the package.** The server signs in
  with an `HttpOnly`, `SameSite=Strict` session cookie plus an `X-CSRF-Token` header, and
  sends no CORS headers (`app/routers/auth.py`, `app/deps.py`, `app/main.py`). A packaged
  app runs from `file://`, so every API call would be cross-site: the browser blocks the
  responses (no `Access-Control-Allow-Origin`) and never sends a `SameSite=Strict` cookie.
  Measured: from the packaged launcher page, `fetch(SERVER/api/auth/session)` fails with
  "Failed to fetch" (`tests/e2e/launcher_flow.py`, `file_origin_api_call`). Loading the UI
  from the server's own origin makes the cookie, CSRF header and HLS playback tokens work
  exactly as in the web app, with no server security change. Jellyfin's webOS app works the
  same way (it loads the server's web client); the difference is that this UI is a
  dedicated TV interface. Updates also reach every TV without reinstalling.
- **The packaged launcher** (`launcher/`) asks for the server address once (the remote's
  number keys type digits), checks that the server answers (an `<img>` probe, which needs
  no CORS), and opens `SERVER/tv/?launcher=webos|tizen`. Next launch it goes straight there.
  The app's Exit dialog offers "Change server", which returns to the launcher.
- **The app** (`www/`): `js/core.js` holds the logic without the DOM (keys, spatial
  navigation, the greedy feed and its IndexedDB store, seek batching, resume, next episode,
  subtitles), tested with `node --test`. `js/app.js` is the UI. `vendor/hls.light.min.js` is
  hls.js 1.6.13 (copied from `app/static/vendor/`).
- **No build step, old TVs.** webOS 4.x runs Chromium 53, Tizen 4 Chromium 56. Everything
  is plain ES2016 (no `async`/`await`; generators run through a 15-line `task()` helper),
  flexbox only (no CSS grid or `gap`), and no newer DOM APIs. `tests/compat.test.js` parses
  every script with acorn at `ecmaVersion: 2016` (hls.js parses as ES5) and rejects newer
  APIs and CSS. Fetches that must be cancelled use `XMLHttpRequest` (`fetch` cannot be
  aborted before Chromium 66).
- **Server CSP.** The page has no inline scripts or `style=""` attributes (the server's CSP
  is `script-src 'self'; style-src 'self'`). The proxy sends the same CSP on `/tv/`, so the
  tests run under it.

### Remote control

| Key | Anywhere | Player, controls hidden | Player, controls shown |
| --- | --- | --- | --- |
| ◀ ▶ ▲ ▼ | move the focus (spatial: nearest in that direction, next row first, rows remember their position) | ◀ ▶ seek ∓10 s (presses add up, held keys speed up to 30 s, then 60 s); ▲ ▼ show the controls | move between scrubber and buttons; on the scrubber ◀ ▶ pick a time |
| OK | activate | play/pause and show the controls | the focused control; on the scrubber: seek now / play-pause |
| Back (webOS 461, Tizen 10009, Esc, Backspace) | back one screen; at Home: Exit dialog | leave the player (position saved) | close a menu, else leave |
| ▶︎ ❚❚ ▶︎❚❚ ■ | | play, pause, play/pause, stop | same |
| ◀◀ ▶▶ | | ∓10 s per press, batched like the arrows | same |
| ⏭ (Tizen MediaTrackNext) | | next episode | |
| CH+ / CH− | three rows up/down | | |
| 0–9 | type digits in the sign-in, search and launcher keyboards | | |
| Magic Remote pointer / mouse | point to focus, click to activate, wheel scrolls rows | | |

Quick presses are **batched into one seek** (commit 0.7 s after the last press): the server
treats a request far from its newest fragment as a seek and restarts its encoder, so five
presses of ▶ are one +50 s seek, not five restarts.

### Screens

- **Sign-in.** Username (the last one that signed in on this TV; empty on a fresh TV, so
  sign-in opens on Username) and password, an alphabetical
  on-screen keyboard (a remote has no touch typing; abc / ABC / symbols pages, Space,
  delete, Clear, Next / Sign in), the remote's number keys, a USB or Bluetooth keyboard, or
  "Use the TV's keyboard" (the TV's own input method, which on LG includes voice).
  "Sign in automatically on this TV" (off by default) keeps the credentials on the TV so the
  12-hour server session renews itself: see [Security notes](#security-notes). If the
  server offers the proposed device sign-in, a short code to approve on the phone appears
  here automatically ([Server requests](#server-requests)).
- **Home.** Top bar (Home, Search, Films, Series, My List, Settings, clock), a hero that
  shows the focused title (backdrop, year, runtime, genres, rating, overview), and rows:
  Continue watching (wide cards with progress, OK plays at once), My List, New in your
  library, Series, Films, Recommended for you / Popular, Something different. Library rows
  render first; the recommendation rows join when the catalog answers.
- **Grids** for Films, Series and My List.
- **Search.** On-screen keyboard plus live results (350 ms after the last key): matches in
  the library first, then catalog titles under "Not downloaded yet: Get & play on its page" (day 27). Day 30: when the
  catalog answered a respelled name (`corrected`), "Showing results for “…”" above the groups.
- **Title page.** Backdrop, title, meta line, overview, cast and director; Play / Resume
  (with the episode and time), Start over, Versions (several files), My List; library
  health warnings (`/api/media/{id}/health`); for series, season chips and an episode rail
  with thumbnails, progress bars, overviews and "Not downloaded" / "Coming …" for missing
  ones. **Get & play (day 27)**: a title not on the NAS (a film, a show's first episode, a missing next episode, a
  "Not downloaded" episode card) offers Get & play, as the phone does: the rights question once per account on this
  TV, the server's Recommended copy, the wait on this page in the server's words with Cancel focused (Back cancels and
  stays), then the player on the file still downloading. Details, decisions and measurements:
  [GET-AND-PLAY.md "Day 27: Get & play on the TV"](../../docs/GET-AND-PLAY.md#day-27-get--play-on-the-tv); tests
  `tests/getplay27.test.js`.
  A title still downloading plays what has arrived (Play, or Resume from the phone's point) when
  the Library lists that download for this account, a ready-ahead opening included, in the
  server's words ("Ready to play", "Paused", …); day 26, the owner's P0:
  [DOWNLOADS.md "Day 26: the TV plays a download"](../../docs/DOWNLOADS.md#day-26-the-tv-plays-a-download).
  Opening a title warms the file on the server (`POST /api/media/{id}/warm`), as the web app does.
- **Player.** Full-screen video; OSD with title and episode, a scrubber with the stored part
  of the film drawn as a lighter band, a target marker and a bubble ("1:07 · On this TV ·
  instant" when the target is stored; since day 40 also the frame at the target, from the server's scrub thumbnails,
[docs/TRICKPLAY.md](../../docs/TRICKPLAY.md#what-each-client-changes)), Play/Pause, ∓10 s, Audio, Subtitles, Start over,
  Next episode, and a status line ("3:12 ahead on this TV · 196 MB · hls.js + greedy
  cache"). Subtitles are WebVTT from the server rendered in large type, in the account's look from Settings (size
  S/M/L, background none/shadow/box; day 30, [UI.md "Day 30: the TV catches up"](../../docs/UI.md)). Near the end of an
  episode, an "Up next" card counts down 10 s (Next episode / Watch credits).
  Day 9: a measured slow link says so ("Your connection is slower than this film needs (350 kbit/s of 1.2 Mbit/s)…"),
  Auto steps down once to the NAS's lower quality after 15 s of such waiting within a minute, and a Quality button
  (Auto / Lower) is the way back ([PLAY-NOW.md](../../docs/PLAY-NOW.md) "Day 9: apps"). A Lower the NAS can't start,
  Auto's or the viewer's, goes on at the film's own quality at the same spot and the menu says Auto ("Day 9 review
  fixes (apps)").
- **Settings.** Account with the person's picture (day 30, as on Who's watching) and sign-out (it also forgets this account's soundtrack picks per show and its kept picture), greedy cache on/off, space for downloaded video
  (Automatic, 0.5–8 GB), what is stored now, what the TV offers, Clear downloaded video,
  player engine (hls.js or the TV's own HLS player), the last press-to-picture time, version.

## Greedy cache on a TV

Same design as the web app's ([`docs/GREEDY-CACHE.md`](../../docs/GREEDY-CACHE.md)), ported
into `www/js/core.js` (`createFeed`, `greedyLoader`):

- Playback always uses the server's full-timeline **VOD HLS session**
  (`/api/media/{id}/hls?native_vod=true`), played by hls.js on Media Source (webOS and Tizen
  both have MSE). A custom hls.js fragment loader asks the feed for each fragment.
- The feed downloads fragments **one at a time, in order**, as fast as the server and the link
  allow: from the playhead to the end, then the part before the playhead (a resumed film),
  so the whole film ends up on the TV. A seek far from the fragment in flight aborts it and
  fetches the target next. 503 is retried after `Retry-After`, dropped connections with
  backoff, and a 404 (server restarted, session reaped) starts a new session at the same
  point while stored fragments keep playing.
- **Storage: IndexedDB**, not Cache Storage. A TV usually reaches the server over plain HTTP
  on the LAN (production's direct address is `http://192.168.1.13:8000/`, see
  `docs/OPERATIONS.md`), which is not a secure context: Cache Storage and
  `navigator.storage` do not exist there. IndexedDB works on both HTTP and HTTPS. One record
  per fragment, and a film record listing its fragments, written in one transaction. Cache
  names are stable across sessions (file id, mtime, audio track, hash of the fragment plan),
  so stored fragments survive server restarts and app restarts.
- **Budget.** "Automatic" = up to **2 GB**, never more than 60% of what the browser offers
  (after other data); a chosen size (0.5–8 GB) is honoured up to 90% of the offer. Offer
  measured with `navigator.storage.estimate()` where it exists, else the older
  `navigator.webkitTemporaryStorage.queryUsageAndQuota` (old Chromium, also over HTTP).
  Unknown quota: the choice is trusted and a `QuotaExceededError` stops the store. Least
  recently watched films are evicted first. Under 128 MB is not worth storing: the feed then
  keeps a run ahead **in memory only** (128–320 MB by `navigator.deviceMemory`).
- hls.js itself keeps only 30 s (60 MB) in its buffer, because depth comes from storage.

TV storage (to verify on hardware): LG webOS TVs give web apps a share of a few GB of free
flash; Samsung Tizen similar. The budget logic adapts to whatever the browser reports;
the measured headless-Chrome values are below.

## Run, test, package

Requirements: Node ≥ 18 (`node --test`), Python 3 with Playwright (e2e only), and for a
local server the repo's Python requirements and ffmpeg. Nothing is installed into the repo:
`npm install` here adds only `acorn` (gitignored `node_modules/`).

```sh
cd clearstream-nas/apps/tv-web
npm install                      # acorn, for the old-Chromium syntax test
npm test                         # node --test tests/*.test.js: 362 tests on day 30 (+11 in catchup30.test.js, the account's subtitle look and picture, search's respelled line, Home's spill); 342 tests on day 27 (+10 in getplay27.test.js, Get & play from the TV); 139 tests on day 10 (day 10: +4 in leave10.test.js, the session parked as the TV leaves the app with the film paused and the leave's words on return; +8 in resume10.test.js, the show's Play by the web sheet's rule, its episode readable on the teal button, and the first focus on Play under a still pointer (clearstream-nas/docs/EPISODES.md "Day 10: resuming a show"); day 9 review fixes: +2 in quality9 and followup9.test.js, a Lower the viewer chose that the NAS refuses, and Sign out forgetting the account's soundtrack picks; day 9 follow-up: +12 in followup9.test.js, the user team's search heads and badges, the soundtrack carried to the next episode, the player's words and clock, Resume on the title page; day 9: +10 in quality9 and next9.test.js, a lower quality on a slow link and the server's next: null; day 8: +12 in screens8, signin8 and next8.test.js, Play here instead, device sign-in in a disk stall, the server's next episode; day 7: +8 in day7.test.js, outside pauses and the damage report; day-6 review fixes: +3 in encoder.test.js), 9 of them pause.test.js (day 6, U6-1: a paused film stays paused after a restart; docs/PLAY-NOW.md) (acorn for compat.test.js: NODE_PATH=~/.cache/clearstream-apps/tv-web/tools/node_modules)

# Local server with synthetic media (own venv, nice 19, port from appdir):
python3 -m venv ~/.cache/clearstream-apps/tv-web/venv && \
  ~/.cache/clearstream-apps/tv-web/venv/bin/pip install -r ../../requirements.txt
sh tools/make-media.sh           # synthetic films/episodes (ffmpeg) under ~/.cache/clearstream-apps/tv-web/run/media
tools/local-server.sh &          # admin password in ~/.cache/clearstream-apps/tv-web/run/admin-password
python3 -I tools/serve.py --upstream http://127.0.0.1:20008 --port 20009 &   # /tv/ + proxy
#   sign-in works over plain HTTP from this machine: for a loopback browser at a loopback address serve.py sends the
#   server its own Origin (day 39); a TV on the LAN, another port or another site still meets the server's strict check
#   open http://127.0.0.1:20009/tv/ in Chrome at 1920x1080 and use the arrow keys, Enter, Esc

# End to end (real Chrome, keys only; screenshots + report.json):
python3 tests/e2e/tv_flow.py --base http://127.0.0.1:20009 \
  --password-file ~/.cache/clearstream-apps/tv-web/run/admin-password --out /tmp/tv-shots [--ua webos|tizen] [--throttle] \
  [--user admin]   # typed when sign-in opens on Username (a fresh browser); then Next, then the password
python3 tests/e2e/launcher_flow.py --server 127.0.0.1:20009 --password-file ... --out /tmp/tv-shots
python3 tests/e2e/insecure_context.py --port 20009 --password-file ...   # plain HTTP on a LAN name
python3 tests/e2e/wall_flow.py --base http://127.0.0.1:20009 --password-file ... --out /tmp/tv-shots
#   day 40: "Still downloading" walls, then lifts by itself once the file finishes (see "Day 40: the wall lifts")
python3 tests/e2e/restart_flow.py --base http://127.0.0.1:20009 --password-file ... --out /tmp/tv-shots \
  --restart "STOP-COMMAND" --start "tools/local-server.sh"
#   STOP-COMMAND must match only the server, e.g. pkill -f "^$HOME/.cache/clearstream-apps/tv-web/venv/bin/python -m uvicorn"
#   (an unanchored pattern also matches the shell that runs the test)

# Packages (into dist/, gitignored):
npm install --prefix ~/.cache/clearstream-apps/tv-web/tools @webos-tools/cli   # 89 MB, once
sh tools/package-webos.sh        # dist/com.clearstream.tv_0.1.0_all.ipk
sh tools/package-tizen.sh        # dist/Clearstream.wgt (signed, with Tizen CLI) or Clearstream-unsigned.wgt
node ../../scripts/static-identity.cjs  # rebuild the shared icons with FFmpeg and librsvg
```

## Install on an LG TV (webOS)

Free LG account and the TV on the same network as a computer with Node.

1. On the TV, install **Developer Mode** from the LG Content Store, open it and sign in
   with the LG developer account (free at webostv.developer.lge.com). Turn **Dev Mode
   Status** on (the TV restarts), then turn **Key Server** on. Note the TV's IP and the
   passphrase shown.
2. On the computer: `npm install -g @webos-tools/cli` (or use the copy above), then
   `ares-setup-device` → add: name `tv`, the TV's IP, port 9922, user `prisoner`.
   `ares-novacom --device tv --getkey` and enter the passphrase.
3. `ares-install --device tv dist/com.clearstream.tv_0.1.0_all.ipk`, then
   `ares-launch --device tv com.clearstream.tv` (or start it from the TV's launcher).
4. In the app, type the server's LAN address, e.g. `192.168.1.13:8000`, with the remote's number
   keys and the `.` key, then Connect.
5. Developer Mode sessions expire (the app shows the remaining time, about 1000 hours on
   current firmware, 50 hours on older); open Developer Mode and press **Extend** before
   then, or the developer apps are removed. Debugging: `ares-inspect --device tv --app com.clearstream.tv --open`.

## Install on a Samsung TV (Tizen)

Free Samsung account, Tizen Studio on a computer on the same network.

**The family's TV (2026-11-24):** a Samsung 75" Crystal UHD (UN75U7900HDXZA, Tizen) at 192.168.1.22
(found by SSDP; `curl http://192.168.1.22:8001/api/v2/` shows its model and `developerMode`). The server
answers TVs at http://192.168.1.12:8002/ (docs/OPERATIONS.md "Direct LAN sign-in"). Until the app is installed,
the TV's own Internet browser can open http://192.168.1.12:8002/tv/. Tizen Studio 6.1's CLI is installed on the
server at `~/tizen-studio` (with the TV extension tools and the Samsung certificate extension), so steps 2 and
5 below run there; steps 1 and 4 need the owner (the remote, and the Samsung account sign-in).

1. On the TV: Apps → press **1 2 3 4 5** on the remote → Developer mode **On**, enter the
   computer's IP, restart the TV.
2. Install **Tizen Studio** (with the CLI) and, in its Package Manager, **Samsung TV
   Extensions** and **Samsung Certificate Extension**.
3. Device Manager (or `sdb connect TV_IP`): connect to the TV and note its DUID.
4. Certificate Manager → new **Samsung** certificate profile (signs in with the Samsung
   account), choose TV, add the TV's DUID to the distributor certificate. Name it
   `clearstream`.
5. `PROFILE=clearstream TIZEN=~/tizen-studio/tools/ide/bin/tizen sh tools/package-tizen.sh`
   → `dist/Clearstream.wgt`; then `tizen install -n dist/Clearstream.wgt -t <device name from sdb devices>`.
   (Or sign the unsigned widget: unzip it into a folder and run
   `tizen package -t wgt -s clearstream -- FOLDER`.)
6. Start Clearstream from the TV's Apps and enter the server address as on LG.

`config.xml` asks for `internet`, `tv.inputdevice` (media keys) and `application.launch`,
allows navigation to any address (`<tizen:allow-navigation>*`, since the owner types it),
and targets Tizen 3.0+.

## Android TV (day 26)

Since day 26 the Android TV app is this app too. Its TV entry is a full-screen WebView shell that asks for the server
address once (`http://192.168.1.12:8002` filled in), then opens `SERVER/tv/?launcher=android`. The design, keys, memory
rules, install and limits are in [`../android/README.md` "Day 26"](../android/README.md#day-26-the-tv-app-is-the-web-tv-app).
The phone app stays native.

What this app does for it (`www/js/app.js`, `shell`): with `launcher=android` **and** the shell's bridge
`window.ClearstreamShell` present, the Exit dialog's **Exit** calls `ClearstreamShell.exit()` and **Change server**
calls `ClearstreamShell.changeServer()`, because a WebView opened on this page has no launcher page to go back to.
Without the bridge (the same URL in a browser) it behaves as the launchers do. Samsung (`tizen`) and LG (`webos`)
are unchanged. The shell sends Back as Escape (27) and the media keys with the codes in `KEY_CODES`, so the key table
above applies as it is. Tests: `tests/android26.test.js` (6; the harness's `tv()` takes `search` and `globals` for it).

## Reaching the server from the TV

TVs cannot run Tailscale. Options, best first:

1. **The server's LAN address** (production: `http://192.168.1.13:8000/`, needs
   `CLEARSTREAM_ALLOW_HTTP_LAN_LOGIN=true`, already documented in `docs/OPERATIONS.md`, so the
   session cookie is accepted over HTTP from a LAN client). Plain HTTP on a trusted LAN; the
   app works fully there (IndexedDB cache, no secure-context APIs needed).
2. A **Tailscale subnet router** on the LAN (any always-on machine advertising the LAN, or
   the TV's network advertised to the tailnet) plus the server's tailnet IP. The `ts.net`
   HTTPS names need MagicDNS, which the TV does not have, unless the router's DNS forwards
   them.
3. A LAN HTTPS reverse proxy with a trusted certificate and local DNS (as in
   `docs/OPERATIONS.md`). Gives a secure context; not required.

## Server requests

Day 27, Get & play: the release lookup's `order=true` (`play_order`, `play_now`) and each availability stream's
`opening` are the server's, for this app (GET-AND-PLAY.md "Day 27"). The original list, from day 1 (items 1 and 2
are built since):

1. **Serve the TV app at `/tv/` (required for production).** Mount
   `apps/tv-web/www` as static files at `/tv/` (and redirect `/tv` → `/tv/`), with the same
   security headers and CSP as `/`. In `app/main.py`, beside the existing `/static` mount:
   `app.mount("/tv", StaticFiles(directory=TV_DIR, html=True), name="tv")` with
   `TV_DIR = Path(__file__).parent.parent / "apps/tv-web/www"`, and copy that folder into the
   image in the `Dockerfile`. `Cache-Control: no-cache` for `index.html`. No auth change, no
   CORS. Until then, `tools/serve.py` does exactly this in front of the server
   (`python3 -I tools/serve.py --upstream http://127.0.0.1:8000 --host 0.0.0.0 --port PORT`;
   the TV then uses `LAN_IP:PORT`).
2. **Device sign-in (no typing on the TV).** Proposed contract, which the app already polls
   for and shows when present:
   - `POST /api/auth/device/start` `{client}` → `200 {device_code, user_code: "K7Q-4M2",
     verification_uri, interval: 3, expires_in: 600}` (unauthenticated, rate limited like login).
   - The web app (signed in) gets a page `/#link?code=K7Q-4M2` → `POST /api/auth/device/approve
     {user_code}` (CSRF) binds the code to that account.
   - `POST /api/auth/device/poll {device_code}` → `428` while pending, `403` denied,
     `410` expired, `200 SessionInfo` + the session cookie once approved.
   - Device sessions should last longer (e.g. 90 days sliding) and be listed/revocable under
     Account. With this, "Sign in automatically on this TV" (stored credentials) can go away.
3. ~~**Trickplay thumbnails**~~ — done: the server has served `trickplay.json` and sprite sheets since 2026-11-16,
   and the seek bubble shows them since day 40 ([docs/TRICKPLAY.md](../../docs/TRICKPLAY.md)).
4. Optional: `starlette` logs `RuntimeError: No response returned` when a client aborts a
   fragment request mid-flight (seen when the feed cancels a prefetch on a seek); harmless,
   but noisy in the server log.

## Scorecard

Jellyfin's webOS and Tizen apps = **5** on every line (they wrap jellyfin-web, the server's
web client, in TV layout: Quick Connect codes for sign-in, direct play or server
transcoding, trickplay thumbnails since 10.9, no device cache). Target ≥ 6.5 overall,
nothing below 5. Evidence from `tests/` runs on 2026-11-16 (screenshots listed under
[Validation](#validation)). Measurements are headless Chrome 1080p on the same machine as
the test server, so they are not TV hardware numbers.

| # | Area | Score | Evidence |
| --- | --- | --- | --- |
| 1 | Setup and sign-in | **5** | Server address typed once with number keys and remembered (`launcher_flow.py`); username remembered; alphabetical OSK, remote digits, USB keyboard, the TV's own keyboard; a 24-character password took 16–20 s by arrow keys in the test. Optional automatic sign-in. Jellyfin's Quick Connect code is better than any keyboard, so this is level until the device sign-in server request lands (client side is ready). |
| 2 | Home and browsing | **7** | Dedicated D-pad focus model: ring + glow + scale on exactly one element, nearest-row vertical moves, rows remember their position, rail keeps focus at the left edge, hero follows the focus; no native scrolling, so no jank from scroll anchoring. Library rows first, recommendations stream in. `tv_flow.py` asserts a visible focus on every screen. Jellyfin's TV layout is the desktop web client with focus added (focus sometimes lost, heavy on old TVs). |
| 3 | Title page | **6** | Backdrop, meta, overview, cast, Resume with episode and time, Start over, Versions, My List, library-health warnings, seasons and an episode rail with thumbnails, progress and missing/coming states (screenshots `title`, `series`). Jellyfin shows more media info (codecs, chapters, cast photos). |
| 4 | Press-to-picture | **7** | Play → moving picture, local server: 0.60–0.92 s typical on loopback (1.25 s once); **1.62 s throttled to 70 ms / 20 Mbit/s** (a phone-grade Tailscale link); under extreme machine load (load average 60–70, test server at nice 19) 5.7 s and once 34 s. Reopening a stored film: 0.27–0.38 s with zero fragment requests. Jellyfin: 2–5 s. Not measured over real Tailscale or on a TV. |
| 5 | Playback robustness | **7** | Server VOD HLS for every file (any codec converts), all audio tracks (switch keeps position), text subtitles, feed retries 503/5xx/dropped links, 404 → new session at the same point with stored fragments reused. **Server killed mid-film for 15 s: playback never paused, then the feed reconnected and stored the remaining 29 fragments within ~15 s** (`restart_flow.py`); playback continued with every fragment request blocked (`tv_flow.py`). TV hardware decoders and the native-HLS fallback not verified on a TV. |
| 6 | Greedy cache | **8.5** | 4-minute film (79 MB, 40 fragments) stored whole in 10.6–16 s on loopback and **42.7 s at 20 Mbit/s** (the link's minimum is 32 s); IndexedDB, verified over plain HTTP on a LAN name (no Cache Storage or `navigator.storage` there; quota read through `webkitTemporaryStorage`); seeks to 3:17 and back to 0:57 with the server's fragments **blocked**: playback continued ~0.1 s after the 0.7 s key batch; reopen 0 network fragments; resumed films are back-filled from the start. Budget adapts to the browser's offer (Chrome reported 1.9–2.2 GB → 1.2–1.3 GB automatic). Jellyfin has none (5). Real TV quota not yet measured. |
| 7 | Seeking and controls | **7** | ∓10 s, batched presses (one server seek), acceleration on held keys, scrub target with time, delta and "On this TV · instant", FF/RW/Play/Pause/Stop/Next media keys, Magic Remote pointer. Since day 40 the bubble shows the frame at the target (Jellyfin 10.9's trickplay); seen on the Nebula, not yet on an LG or Samsung. Was 6. |
| 8 | Continuity | **6.5** | Progress saved to the server (`observed_at` on the server's clock, every 15 s and on pause/seek/close, local checkpoint if the PUT fails), Resume on every device, Continue watching row (the web app's), next episode with a 10 s Up-next countdown (E1 → E2 verified), Start over. Jellyfin has the same set. |
| 9 | Platform integration | **5.5** | webOS Back (461) and Tizen Back (10009) handled with `disableBackHistoryAPI`, Tizen media/colour/number keys registered, exit dialog and platform exit, channel keys page rows, Magic Remote pointer and wheel, 1280×720 and 1920×1080 scaling. No launcher/Smart Hub rows (needs LG/Samsung partner APIs). |
| 10 | Polish | **6.5** | Brand gradient and wordmark (`docs/BRAND.md`), 30–84 px type, fades and slides, plain-word errors ("Can't reach the Clearstream server…", "Not in your library yet…"), empty states, launcher reachability message. No real-TV check of sizes at viewing distance yet. |
| | **Overall** | **6.6** | (5 + 7 + 6 + 7 + 7 + 8.5 + 7 + 6.5 + 5.5 + 6.5) / 10. Meets the 6.5 target with nothing below 5, on browser evidence only; a real-TV run could move lines 4, 6 and 10 either way. Line 7 rose to 7 with the day-40 thumbnails; device sign-in (line 1 → 7) is the cheapest gain left. |

## Validation

2026-11-16, on the desktop (shared with production and other agents; load average 40–70
during runs). Screenshots are under
`~/.cache/clearstream-apps/tv-web/shots/` (not committed).

- `npm test`: 32/32 (core logic: keys, spatial navigation incl. short rows, rails, server
  address, formatting, entity decoding, resume and clock calibration, next episode from
  metadata or file names, seek batching and acceleration, playlist plan and stable names,
  budgets, feed order / one-at-a-time / reopen without network / back-fill before the
  playhead / seek abort / 503 / 404 / network retries / eviction / memory-only run /
  quota errors, hls.js loader, WebVTT, device sign-in polling; compatibility: ES2016 parse of
  app, core, launcher and hls.js, no post-Chromium-53 APIs or CSS, no inline script/style,
  packaging metadata, no CSS class that is also a screen name).
- `tests/e2e/tv_flow.py` (real Chrome, 1920×1080, keys only, webOS user agent), all steps
  passed: OSK sign-in, home rows, top bar, film title page, play (1151 ms to picture; 596 ms in the
  previous identical run), whole film stored (16.3 s), 3 quick → presses = one +30 s seek, seeks with the server's
  fragments blocked (0.81–0.82 s including the 0.7 s batch, 0 fragment requests), English
  subtitles shown, switch to French audio at the same point, FF ×7 (key 417) = one +70 s
  seek, Pause (19) / Play (415), Back → progress on the server (130 s), webOS Back (461) →
  Home with Continue watching first, Hallowmark title page with seasons/episodes, E1 → Up
  next → E2 autoplay, Tizen Back (10009), search "car" with the OSK, Settings, Exit dialog,
  reload → Continue watching → film from storage in 405 ms with 0 fragment requests.
  Screenshots `final-webos/01-signin.png` … `20-reopen.png` (`final-webos-pre-css-fix/` is the
  earlier run, before a CSS class collision that clipped the Settings top bar was fixed).
- Same flow with a Tizen user agent, **throttled to 70 ms / 20 Mbit/s** (`--throttle`): all
  steps passed; picture in 1616 ms, whole film stored in 42.7 s, blocked-server seeks
  0.81–0.82 s, reopen 375 ms with 0 fragment requests. Screenshots `final-tizen-throttled/`.
- `tests/e2e/insecure_context.py` (`http://tv.lan:PORT`, a LAN name, so not a secure
  context): `isSecureContext` false, `caches` and `navigator.storage` undefined,
  `webkitTemporaryStorage` present (quota 1.96 GB → budget 1.18 GB); playback through the
  greedy cache stored 10 fragments into IndexedDB within seconds.
- `tests/e2e/restart_flow.py`: test server killed with 11 of 40 fragments stored and
  restarted after 15.2 s; the video never paused (position 2.8 → 17.3 s during the outage),
  stored count 11 → 18 → 34 → 40 within 15 s of the restart, playback continued.
  Screenshots `restart/`.
- `tests/e2e/launcher_flow.py` (launcher from `file://`, webOS UA): address typed with
  number keys, connect → `/tv/?launcher=webos`, Exit dialog shows Exit / Change server /
  Cancel, Change server returns to the launcher with Exit focused; `file://` API call
  blocked (why the app is hosted); this Chrome has MSE and no native HLS.
  Screenshots `launcher/launcher-1-empty.png` … `launcher-4-returned.png`.
- `.ipk`: `dist/com.clearstream.tv_0.1.0_all.ipk` (36 KB) built by `ares-package` 89 MB CLI.
  `.wgt`: `dist/Clearstream-unsigned.wgt` (43 KB).

## Security notes

- "Sign in automatically on this TV" stores the username and password in the TV's
  `localStorage` for the server's origin (base64, not encryption). Any script on that
  origin could read it; the server's CSP (`script-src 'self'`) limits that to the
  server's own code. It is off by default and "Sign out" forgets it. The device sign-in
  request replaces it.
- LAN HTTP is unencrypted (see `docs/OPERATIONS.md`, "Direct LAN sign-in").
- The launcher navigates only to the address the owner typed.

## Limitations

- **Not run on a TV or an emulator.** The webOS emulator needs VirtualBox and the Tizen
  emulator Tizen Studio (several GB); the disk had 9.5 GB free shared by several agents, so
  both were skipped. Old-Chromium compatibility is checked statically (acorn ES2016 + API
  lint), not by running Chromium 53. To check on a TV: install as above, then
  `ares-inspect` (LG) or Tizen Studio's web inspector.
- Real TV storage quota, hardware decoder behaviour with hls.js (HEVC is never requested:
  the server converts to H.264), and the native-HLS fallback are unverified. If hls.js fails
  to start, the app switches to the TV's own player once and remembers it (Settings → Player).
- `tools/serve.py` is a stand-in for the `/tv/` mount, not a production service.
- Catalog-only titles (recommendations, My List items not in the library) cannot be
  downloaded from the TV; the title page says to use a phone or computer.
- Files still downloading play through the server's event HLS session without the greedy
  cache (as in the web app); seeking there starts a new session.
- Sign-in still means typing a password once (or every 12 hours without automatic sign-in).

## Day 36: ratings on the TV

The server now sends `certification` and `descriptors` on titles, idle slides and `/api/media/{id}/display`, `asks` on `GET /tv/people`, and takes `{id, password?}` on `POST /tv/switch`. The TV shows them with true words or no words: an unrated title shows nothing and no rating is ever invented.

- **Title page**: a small rating badge sits by the year and runtime. The descriptors are in its `aria-label` only ("Rated PG-13: Violence, Language"). It is not focusable, so the D-pad order is unchanged.
- **Rating card**: at the first `playing`, and again after a pause of more than 30 minutes, a card shows top-left under the film's heading (certification large, descriptors small) for about 4 s, then fades. It never pauses or delays playback, is not focusable and does not cover the controls (it sits below the heading; the player note moves down while it shows). Reduced motion: no fade. Skipped when unrated. If `/display` answers after playback has started, the card appears then.
- **Who's watching? unlock**: a person with `asks` opens a "Enter the password or PIN to switch" screen that reuses the sign-in keyboard (PIN digits or the full administrator password, "Show what I type", Back erases first). The server's own `detail` is shown on 401, 403 and 429; a wrong key clears the field. People without `asks` switch as before.
- **Refusals**: a 403 for a restricted person shows the server's plain-English words on opening a title, Play and Get & play.
- **Tests**: `NODE_PATH=$HOME/.cache/clearstream-apps/tv-web/tools/node_modules node --test tests/ratings36.test.js` (22 render-style tests on the virtual clock). The whole suite and the ES2016 check run with the other tests in `tests/`.
- **Not verified**: a real LG or Samsung TV (checked in desktop Chrome at 1920x1080 against a fake server only).

## Day 40: the Nebula's jump-back and replay after a reload

During the scrub-thumbnail check on the Nebula (12-12, film 80920), two things looked like bugs. Each turned out to be
someone in the family using the TV's own remote while the team drove it. Neither is a bug in the app or the shell. The
evidence comes from the server's access log (`/data/logs/app.log` in `clearstream-app`, the Nebula's address only), the
team's DevTools log and the code. All times are UTC.

| Time | What happened |
| --- | --- |
| 08:40 to 09:08:44 | The Nebula was already playing a film. Its player saved its position (`PUT /api/playback/{id}`) every 15 s and polled stream stats every 10 s. The 429s that DevTools showed before the reload came from this session. |
| 09:08:46.9 | The team reloaded the page through DevTools (`Page.reload`). The page URL was `/tv/?launcher=android`, with no `play=`. Home loaded at 09:08:48. |
| 09:08:56.5 | The player opened: position, `playback-info` and a new HLS session. This was 8 s after Home loaded; the team's next device action was at 09:09:16. |
| 09:09:49 | The team found the music stream unmuted, although they had muted it at 09:07. The app and the shell have no unmute code. |
| 09:10:09.8 | The team pressed right once. The target was about 1:06:40, so sheets 16 and 17 were fetched. |
| 09:10:27.06 | Sheet 14 was fetched. The team pressed nothing between 09:10:11 and 09:10:34. The bubble showed 1:04:48 (the team's 09:10:39 screenshot) and was committed 0.7 s later. This is the "jump back". |
| 09:48:45 | The film played to its end, saved from "Clearstream TV (android)". |

- **Replay after the reload.** Only two things open the player. One is `play=ID`: it is in the shell's first load only (`TvShellActivity` clears it), and `ClearstreamTv.play` comes from a home-row press. The other is a press on a card. With no `play=`, the 09:08:56 start was a press of OK on the Continue card, which has the focus by default.
  - Test: `tests/homerow34.test.js` "a reload without play=ID stays on Home…". After a 90 s wait it is still on Home with no stream; Play and Play/Pause on Home start nothing; only OK plays.
- **The jump back.** Every seek target comes from a key or an on-screen button: left/right, fast-forward/rewind, or ±10 s (`acc.nudge`, `app.js`).
  - `renderBar` asks for the target's sheet plus the next sheet in the direction of travel. A fetch of sheet 14 while the target is 1:04:48 (sheet 15) therefore means a target behind the playhead, which only a left, rewind or −10 press creates.
  - There was no new HLS session or reload from 09:08:56 to 09:12:30. It was a plain seek, not a recovery jumping to an old point.
  - The trickplay change (#608) only draws the bubble. It doesn't move the target.
- **Lesson for TV test teams.** Before reloading or driving a family TV, look for its live heartbeat. Run `docker exec clearstream-app grep '"client": "TV-IP"' /data/logs/app.log | tail`. A `PUT /api/playback/{media_id}` in the last minute means someone is watching: use desktop Chrome with tv-web instead. The team's "nothing is playing" note at 09:08 was wrong, and its reload cut into a film.

## Day 40: a focused card is never cut at a pane's edge

The owner, on the Nebula (P0): on Search, the result nearest the keyboard "gets cut off when selected" on its left side.

- **Cause.** A focused card grows (`.card.f.is-focus`: `scale(1.08)`) and wears a 6 px ring (`box-shadow` spread). The
  Search results pane (`.search-right`, `overflow: hidden`) clipped at its own left edge (x 930), and its grid had no
  left padding. The left column's card therefore lost 8 px of its grown picture and its whole ring on that side:
  14 px in all, measured in Chrome at 1920x1080 on beta and in the test.
- **Fix (`www/css/tv.css`).** The pane now starts at x 880 with 50 px of left padding (room for the ring and most of
  the glow). The cards stay at x 930 in the same four columns, and the keyboard's column ends at x 876.
- **Same class elsewhere.** The test walks every place a focused card sits at a clipping box's edge. Home's rails had
  18 px of room above the cards, but a grown 354 px card plus its ring needs 20.2 px. The ring's top was cut by 2.2 px
  in every row. The rails now have 24 px, with a matching negative margin so the rows don't move. The Films, Series
  and My List grids and a series' episode rail were already whole.
- **Test.** `tests/edgefocus40.test.js` runs the real app in headless Chrome against a fake server
  (`../../tests/sheet_browser.js`). It drives the app with remote keys only. At each step it checks that the focused
  card's box plus its ring (read from the computed `box-shadow`) lies inside every ancestor whose `overflow` isn't
  visible, and that there are no console errors. It covers Search (left column first, then every column and four
  rows), Home (three rows, first card and three to the right), the Films, Series and My List grids (both end columns,
  two rows) and an episode rail. On the code before this change, Search fails (`search-right:left 14.0 px`) and so
  does Home (`rail-viewport:top 2.2 px`). Use `TV_WWW=<another tree>/www` to point it at other code.
- **Before and after.** Screenshots from desktop Chrome on beta, not a TV. Their paths are in the PR.

## Day 40: every episode has its picture and its synopsis

The owner (P0): "10foot ui no thumbnails on episodes you don't have downloaded and or no synopsis".

- **Cause (client only).** `/api/library/series/{id}/episodes` already sends each episode's catalog `still` and
  `overview`. `renderEpisodes` in `www/js/app.js` used a picture only for a downloaded episode (its own frame,
  `/api/media/{id}/thumbnail`). For an episode not here it drew an empty box, put "Not downloaded" (or "Coming …") in
  place of the synopsis, and dimmed the whole card to 50 %.
- **Fix (`www/js/app.js`, `www/css/tv.css`), same as web.** An episode not here shows its catalog still through the
  art proxy (`art(e.still, 480)`). The status ("Not downloaded", "Coming Mar 14 2027", or the runtime) moves to its own
  one-line row under the title, and the synopsis shows whenever the catalog has one, two lines at most. Only the picture dims (70 %),
  and it comes back to full when the card has the focus; the words stay readable.
- **Placeholder.** When the catalog has no still, or the still fails to load, the card shows a calm placeholder: the
  show's backdrop at 30 % on a dark gradient with a small film mark. No broken-image box, no empty grey.
- **Test.** `tests/epmeta40.test.js` runs the real app in headless Chrome against a fake server
  (`../../tests/sheet_browser.js`), driven by remote keys only. M1: a season with two episodes downloaded, one not here
  with a still, one not here without one. M2: a season with nothing downloaded and an episode still to come. M3: a still
  that answers 404. It checks the picture that actually loaded and shows, the placeholder, the on-screen synopsis and
  status lines, and no console errors. On the code before this change all three fail on the bug (no picture, no
  synopsis, no placeholder). Run it with
  `NODE_PATH=$HOME/.cache/clearstream-apps/tv-web/tools/node_modules node --test tests/epmeta40.test.js`;
  `TV_WWW=<another tree>/www` points it at other code and `TV_SHOTS=<dir>` saves 1920x1080 screenshots.
- **Budgets.** `perf-budget.json` has dated 2026-12-12 entries for tv-web `app.js` and `tv.css` (raw and brotli),
  at the measured size plus 50 B.
- **Before and after.** Screenshots from desktop Chrome at 1920x1080 against the fake server, not a TV. Their paths
  are in the PR.
- **Follow-up.** A show with no copy in the library had no episode rail on the TV at all. Fixed in the next section.

## Day 40: a show not in the library lists its episodes

A show found in Search (or on My List, or in a Home row) that has no copy on the NAS opened with Get & play and
nothing under it. The web lists that show's seasons and episodes, and the owner browses that way.

- **Cause (client only).** `render()` in `www/js/app.js` drew the episode rail only for a library show
  (`group && group.kind === "series"`). The title detail the page already fetches
  (`/api/entertainment/title/series/{id}`) carries the catalog's `episodes`, each with `still` and `overview`, the
  same list the web's season picker reads.
- **Fix (`www/js/app.js`).** A show not in the library draws the rail too, once the page is ready (its title
  fetched), opening on Get & play's season. `renderEpisodes` takes no library group: no files, and the catalog's
  `episodes` stand in for the library's list (also when that list fails to load for a library show). No new request,
  so Get & play's path is unchanged. Specials (season 0) get no chip, as before.
- **Nothing here, nothing dimmed.** When none of the show is on the NAS, no season chip and no card is dimmed, and
  no card says "Not downloaded": the web's day 37 rule (a show with nothing here doesn't repeat that on every row).
  An episode not aired yet still says "Coming Mar 14 2027". OK on an aired episode is that episode's Get & play
  (the rights note first, once per person, as the main button).
- **Test.** `tests/libless40.test.js`, same harness as above, remote keys only: Search, "far" typed, the catalog's card,
  OK. L1: the seasons (no specials chip), the opening season, each episode its still or the placeholder and its
  synopsis, nothing dimmed, no "Not downloaded". L2: season 2, the episode to come says when, and OK on S2 E1 asks
  `/api/entertainment/releases/series/{id}?season=2&episode=1&...`. On #615's code both fail on the bug: "episode
  cards drawn: 0" and no episode rail.
- **Before and after.** Desktop Chrome at 1920x1080 against the fake server, not a TV. Paths are in the PR.

## Day 40: the wall lifts when the download finishes

The owner, on the 10-foot app (P0): "it plays then walls and says it's not downloaded yet until I close the stream and
resume the episode when we actually do".

- **Evidence (production, 12-12, the Nebula, media 80918).** Get & play opened the episode while it was still
  downloading. `playback-info` gave `downloading.playable_seconds` ≈ 383. The file finished about 47 s after the open.
  The TV still paused at 6:21 on "Still downloading". Closing and resuming fetched a fresh `playback-info`, now without
  `downloading`, so it played.
- **Cause.** The player set its cap (`s.limit`) from `playback-info` once, at open, and never asked again. The web
  player already re-asks every 10 s while downloading (`app/static/app.js`); the TV did not.
- **Fix (`www/js/app.js`, `dlAsk`).** No server change.
  - While a cap is set, the player re-asks `playback-info` every 10 s. It also asks at once when it
    hits the wall, since the file may have finished since the last ask.
  - No `downloading` in the answer: the cap is gone and the refresh stops. A larger `playable_seconds`: the cap moves
    up.
  - At the wall, a lifted cap, or one at least 10 s past the playhead, clears the note and
    plays on, with no close and resume. A viewer's own pause stays paused.
  - `download_unknown` (qBittorrent didn't answer) is no news: the cap holds. A truly missing part still walls with
    the same words and its new limit.
- **Tests.**
  - `tests/wall40.test.js` (5 tests, the app in the harness). It covers: finishes after the wall (lifts and plays on,
    no wall past the old limit, the refresh stops); finishes before the wall (no wall); still downloading (the limit
    follows, and a real wall keeps its words); a quiet qBittorrent (the cap holds); and the viewer's pause (stays).
    Four fail on the code before this change.
  - `tests/e2e/wall_flow.py` (real Chrome at 1920x1080 against `tools/local-server.sh`). The film is whole there, so
    Playwright plays the download: `playback-info` carries `downloading: {playable_seconds: 20}` until the wall, then
    none. The test server's qBittorrent is a closed port, so its real answers say `download_unknown`; the route drops
    that, as an answering qBittorrent would.
- **Results (desktop Chrome, not a TV).** With the fix: walled at 0:18 with "Still downloading. You can watch up to
  0:20.", then playing 5.1 s after the file finished, past 0:28 with no note (exit 0). On the code before: still
  walled at 0:18 after 30 s (exit 1).
- **Limits.** Auto-resume needs at least 10 s more on disk than the playhead; with less, the wall stays and its words
  show the new limit. If the file finished between two asks, the note can show for a moment at the wall before the
  immediate ask lifts it.

## Day 40: TV warm-ups

The owner (P0): "also fix warms in 10 foot ui we have so so much more warms on big committed screens people actually read
synopsis and click around". Before this change the TV warmed one thing: the library file a title page opened on, from 0:00.
A card the focus rested on, a Continue card, a title not on the NAS, and the episode the focus rested on (or the one after it)
warmed nothing, so Play and Get & play started cold. The web app warms a sheet when it opens; the TV now warms more than that,
because on a TV people rest on a card and read.

All of it is in `www/js/app.js` (`warm`). No server change: it uses requests the web app already makes.

| What the person does | What is warmed | Request |
|---|---|---|
| Focus rests on a card for 0.7 s | A Continue card: its file at the point Play continues from (`CS.resumePoint`). A library card: Play's file from its start. A next-up card for an episode not on the NAS: that episode. A catalog card: the title's copy, asked of the local index only (a show's first aired episode) | `POST /api/media/{id}/warm?at=S`, or `GET /api/entertainment/releases/...&wait=0&prefetch=true` |
| Focus rests on an episode for 1 s | The episode's file at its point if it's here, else that episode from the local index. If it's here and the next aired episode isn't, that next episode too (binge-ahead) | the same two |
| A title page is open (the synopsis is being read) | Get & play's own lookup for what its button would get, started at once and re-asked every 60 s (the server keeps a sheet warm for 90 s after an ask), for at most 10 minutes | `GET /api/entertainment/releases/...?play=true&wait=0`; before this person has answered the rights question, `...&wait=0&prefetch=true` only |
| Leaves that title page without pressing Get & play | The copy is let go | `DELETE /api/entertainment/warm` |

**Caps, so scrolling through a rail never floods the indexer or qBittorrent.**

- A pass is not a dwell: moving on before 0.7 s (1 s for an episode) warms nothing.
- At most 2 warm-ups in flight at once, and at most 12 a minute; a dwell over the cap is simply skipped.
- Each card or episode is warmed once per 5 minutes; the counters reset when the person changes.
- Nothing warms while signed out, with the page hidden, or in the player, so warm-ups yield to real playback.
  The title page's keep-alive stops when its screen isn't showing.
- `play=true` (which may start a download on a server with `CLEARSTREAM_GREEDY=true`) is sent only from an open title
  page, only after this person has answered the rights question, and only as the web's sheet warm already does. Its
  server-side yields (one greedy copy per account, and it gives way to playback) are unchanged.
- No qBittorrent setting changes.

**Tests.** `tests/warm40.test.js` has seven fake-DOM tests (`tests/tv_harness.js`): dwell vs. pass, the cap (12 a minute,
2 in flight with answers that never come), a Continue card's point (`at=597`), the title page's keep-alive and its cancel,
the rights rule and a press keeping the copy, quiet conditions, and an episode warmed at its point plus the next one asked
for. Each one fails on the code before this change. A real-Chrome test (headless, 1920x1080, `../../tests/sheet_browser.js`,
remote keys and real time) shows a 0.25 s pass warming nothing, a dwell warming that card, and 14 dwells in about 12 s warming
12. On the code before this change it fails (`actual: []`); use `TV_WWW=<another tree>/www` to point it at other code.
`tests/getplay27.test.js` now counts Get & play's own lookups (`order=true`) separately from warm-ups.

**Perf budget.** `www/js/app.js` is 38,894 B served (gzip) and 35,079 B Brotli, on top of #615-#617. Its budget was
raised from 37,725 to 38,944 B gzip and from 34,057 to 35,129 B Brotli, the measured size plus 50 B (`perf-budget.json`).

### Day 40 warm-ups: before and after

Desktop Chrome (headless, 1920x1080, a webOS user agent) on a sandbox with `CLEARSTREAM_GREEDY=true`,
`CLEARSTREAM_RACE=true` and the deadline engine, sandbox swarm seeds. Each run opens a movie's title page from Search,
stays on it 30 s (reading the synopsis), presses Get & play, and times the press to the first playing frame. Every title
was a different movie, never played before on that sandbox.

| Code | Runs (press to first frame) | Median |
|---|---|---|
| Before (the base, no TV warm-ups) | 4.40, 4.50, 4.63, 5.97, 6.76, 25.4 s (the 25.4 s run was under a load of ~126) | about 5.3 s |
| After (this change) | 0.53, 0.54, 0.65, 0.65, 0.76, 1.4 s | about 0.65 s |

In every "after" run the page had sent `releases/movie/ID?play=true&wait=0` before the press, so the copy was already
coming down when the button was pressed.

**Caveat: warm-ups yield to playback.** The server's greedy warm gives way while any stream was touched in the last 60 s
(`transcode.HLS_ACTIVE_SECONDS`) or another download is pulling. Then a title page's warm waits; it is re-asked every
60 s, so it starts once playback is idle. Runs taken back to back, within 60 s of the previous run's stream, measured
5.1-5.9 s for that reason; the table's runs had a 90 s gap. This is the intended order: the family's live streams first.

## Day 41: a missing next episode

The user team on beta-202cff1 found this. VIP S2 E4-E6 weren't on the NAS. S2 E3 ended, and S2 E7 started with no
word. Two paths jumped the gap:

- `/display`'s `next` is the next *finished file*, not the next episode.
- The library's own guess (`nextEpisodeFile`) took the next file on the list.

What the player does now:

- **It plays on only into the real next episode.** `CS.nextOrGap(d, mediaId, byMedia)` reads `/display`'s
  `next_status` (docs/EPISODES.md). It keeps `next` only when `next` *is* that episode. When the real next one is
  ready under another id, it plays that one. When it is `missing`, `downloading` or `upcoming`, it returns a `gap`
  instead. `CS.nextInOrder` gives the library's guess the same rule: the same season's following episode, or the next
  season's E1, never a later one. An older server without `next_status` keeps `next` as before.
- **Up next and the end card name the missing episode** (`CS.gapWords`). For example: "S2 E4 isn't in your library
  yet. Get & play plays it while it downloads." Or "…is still downloading · 40 %", or "…hasn't aired yet." The
  buttons are:
  - **Get & play S2 E4**, which opens the show's page and asks for that episode's releases;
  - **Skip to S2 E7**, which plays the later file on the NAS, and only when pressed;
  - **Watch credits** (at the end) or **Keep watching** (from the Next button).
- **The countdown only runs for a Get & play this account may make.** That means a rights account
  (`rights:<user>`) and fewer than two full episodes without input. The second episode asks
  **Still watching?** before another download or local episode starts. A skip never counts down.
  See [episode counting and remote controls](../../docs/EPISODES.md#still-watching).
- **The Next button and key** show the choice when there is a gap, never S2 E7.
- **Near the end the player asks `/display` once more**, since binge-ahead may have fetched the missing episode by
  then. A gap that has become ready plays as normal.

Tests: `tests/gap41.test.js` (7 tests). They are rendered through the app's own screens with `tv_harness`. Each one
fails on fc414f29 and passes here.

## Day 41: Back shows what was just watched

The user team on beta-202cff1 also found this one. Back from an episode left the title page and Home naming the
episode before it.

- **Repro A.** S2 E1 stopped at 10:19. Every refresh GET answered 429. The page said "Play S2 E1" (the last point it
  held), and the show showed "+ My List" (the 429 read as an empty list).
- **Repro B.** S2 E2 watched to 5:15. The library and `/api/playback` GETs Back made raced the close's own PUT. The
  page said "Resume S2 E1 · 10:26", and Home's Continue watching showed E1. Home also waited 14 s for a slow
  `/api/library` before drawing anything.

The fix:

- **The player keeps the point it saved as it closed** (`P.left`: user, media id, title id, position, duration,
  `played_at`, `at`). For `CS.LEFT_MS` (10 minutes), and only for that person (`CS.leftFresh`), it stands in for
  older answers:
  - On the title page, `CS.withLeft(group, left)` puts it on a copy of the show's library group, so the main button
    resumes the episode just watched. A newer library `played_at` wins.
  - On Home, `CS.rowsWithLeft(rows, left)` updates or adds that episode's Continue row (newest, so the show's older
    episode drops). A finished episode (95 %) or a barely started one (under 5 s) loses its row. An answer newer than
    the close wins.
- **An unanswered GET (429, error) changes nothing.** The title page keeps My List, the episode list and the point it
  last knew. Home keeps My List (`results[2] || self.watchlist`). An *answered* empty list is still the truth.
- **Back to Home draws its rows when `/api/playback` and the watchlist answer.** It doesn't wait for the library,
  except on the first load.

The web app (phone and desktop) had the same race. The player's close redrew Home's Continue row at once from the list
the page held, and nothing asked again after the close's PUT landed. Now `save(true)` and the player's `destroy()`
return the flush's promise. Once the NAS acknowledges the point, the dialog's close handler asks Home's Continue row,
and the open title sheet, again. That PUT also forgot Home's cached reads (`forgetHome`).

Tests (each fails on fc414f29 and passes here):

- `tests/stale41.test.js`: Repro A, Repro B, Home with a never-answering library and a 429 watchlist, and the core
  helpers. All rendered with `tv_harness`.
- `../../tests/d41_back_fresh_browser.cjs`: real Chrome, a real HLS film. The NAS holds every PUT until the test lets
  it through. On the base, Home stayed at 0:10 (11.1 %) after watching to 0:24.

## Day 41: a lost session picks itself up

**What happened.** On 12-12 the Nebula was playing a stored film (media 80810, hls.js). A production deploy restarted the
app at 17:51:39Z, and a restart forgets every HLS session. The TV's heartbeat (`GET /api/media/hls/<session>/stats?playing=1`
every 10 s) got a plain 404 55 times over 9 minutes. The TV ignored them: only a 404 *with* `X-Clearstream-Stopped` (another
screen took over) or `X-Clearstream-Ended` meant anything to it. It played what it held, and the film ended on Home when
that ran out. The evidence is in `~/.local/state/clearstream/deploy-logs/prod-logs-before-13be83a-20261212T182648Z.txt`.

**Reproduced in a sandbox first.** This is `sandbox.sh play d41tv "file:Sandbox Long MKV" --device tv --steps
"wait:120,restart,wait:300"` on the base: the app was restarted at 122.7 s, and all 31 heartbeats after that got a 404.
No new session was asked for in the 300 s that followed. The same run on the fix (2026-12-14, `--only` this branch's
`app.js` and `core.js`): after the restart at 122.8 s, exactly 2 heartbeats got a 404 (141.0 s and 151.0 s). At 151.0 s a
fresh session started with "Picking it up again where you are…", and the first frame came back at 147.06 s of the film.
It played on to 428 s with every save landing.

**Now** (`www/js/core.js` `CS.sessionBeat`, `GONE_BEATS`; `www/js/app.js` `sessionGone`):

- Two plain 404s in a row for the same session (`GONE_BEATS = 2`, 20 s apart) mean the server lost it. One 404 alone
  could be a NAS still starting. The beat calls `onGone(id)`.
- `sessionGone` opens a fresh session where the picture is (`load(now())`) and shows the web player's calm words:
  "Picking it up again where you are…". The note goes away once the picture plays. It sends no DELETE, because the
  server has nothing to delete. It runs once per load, like `restartStopped`.
- Any answer other than a plain 404 starts the count again, so a single 404 between good answers does nothing.
- While paused, the heartbeat doesn't ask, so nothing restarts. The pick-up comes after Play.
- Another screen's stop (a 404 with `X-Clearstream-Stopped`) still restarts at once with no words (day 3).
- A network failure is an unreachable server, not a lost session: it is not counted.
- No server change. A plain 404 for an unknown session is what the server has always answered.

**The web players.** desktop Chrome (hls.js) has recovered from this since day 19 (`goneAsk`/`pickUp`), and the iPhone
app's greedy feed recovers through `onDead` ("Reconnecting…"). Apple's own player (Safari on an iPhone, `!hlsClient`) had
the same gap as the TV. It is fixed the same way: `docs/IOS-PLAYBACK.md` "Day 41: a lost session picks itself up".

### Day 41: a network blip during Get & play retries quietly

**What happened.** On beta (`beta-202cff1`), a TV pressed Get & play and its first release lookup
(`releases/...&play=true&order=true&wait=1.5`) failed with `net::ERR_NETWORK_CHANGED`. The page showed "Can’t reach the
Clearstream server." and nothing retried: the press was over, and the person had to press Get & play again. The user
team's shots are `~/.local/state/clearstream/team/d41-user/009-tv-getplay-3s.png` and `010-tv-getplay-13s.png`. The same
blip during playback was fine (hls.js retries fragments).

**Cause.** `CS.getPlayRun` guarded the add (`from-result`) and the availability polls against a dropped connection, but
not the release lookups. One rejection ended the whole run.

**Now.** Every call in `getPlayRun` (the lookups, the add, the polls) goes through `again`:

- A dropped connection (no HTTP status) is asked again quietly after 1 s, and the wait's own words stay up.
- Only a second drop in a row shows api's words ("Can’t reach the Clearstream server."). After that it asks every 2 s,
  and the words go when an answer comes.
- The release lookup gives up on drops at its 25 s end. Then the words stay and Get & play can be pressed again.
- An error with a status (the server's 409/429/507, a failed lookup) is unchanged: the server's words, as before.

**Tests.**

- `tests/session41.test.js` (7 tests with the review's, the whole TV app in `tests/tv_harness.js`):
  - The lost-session pick-up, on hls.js and on the TV's own player.
  - One 404 between good answers.
  - Paused.
  - Another screen's stop.
  - `CS.sessionBeat`'s count.
- `tests/blip41.test.js` (7 tests with the review's): one dropped lookup, one dropped add plus one dropped poll, a connection that stays
  down, and the 25 s give-up.

On the base, the lost-session tests fail (no second session) and 3 of the 4 blip tests fail ("Can’t reach…" shown, the
press over). The guards pass on both: one 404 between good answers, a stop with its header, and the 25 s give-up.

**Review (#624).** The desk's review found four races. Each now has a test that fails on `a6288418` for the review's
reason, and a fix:

- **Back during a quiet retry wait.** A dropped add, then Back 500 ms later, still asked `/from-result` again (and a
  dropped lookup or poll asked again too). A profile switch in the wait could have acted for another person. `again`
  now checks `alive()` and the lookup's end after every wait, and asks nothing more if either fails. Tests: the three
  "Back during the quiet wait" tests in `tests/blip41.test.js` (on the base: "asked again after Back: 2").
- **A heartbeat 404 that lands after a pause.** The beat asks only while the picture moves, but its answer can arrive
  after a pause. A lost session's second 404 then started a fresh session and showed the words over a paused film.
  `CS.sessionBeat` now ignores a plain 404 that lands while `playing()` is false and keeps the count, so the first beat
  after Play decides. Test: "a lost session's 404 that lands after a pause…" in `tests/session41.test.js`.

**Review (#624, round 2).** The desk's re-check of `637dbb23` found one more, now fixed with a test that fails on
`637dbb23` first:

- **A dropped availability poll, then Back, then another title.** `again` threw after its wait (Back had ended the
  press), but the poll's own catch still called `say()`. The title page kept those words in `said`, and the next title
  opened in that second showed "Can’t reach the Clearstream server." under its buttons. The catch now checks `alive()`
  first and ends the press silently. Test: "Back after a dropped availability poll, then another title…" in
  `tests/blip41.test.js` (on the base: `said` was the stale error).

## Day 41: round 2

The desk's review of #625 (35354f58) found the issues below, each with a repro. Every fix has a test that fails on
35354f58 and passes here. All of them are rendered through the app's own screens or in real Chrome, never with
source regexes.

**P1, privacy.**

- **A session that ended, or a sign-in as anyone else, keeps nothing of the last person.**
  - Before: after a 401, the sign-in form went straight to `account()`. While the server answered 429, the next
    person saw the last person's Continue row and My List.
  - Now: `account()` remembers whose rows it holds (`heldFor`). A different user name calls `forgetPerson()`
    first, and so does an ended session. `forgetPerson()` drops Home's rows, the library, `homeRow` and the point
    just watched (`P.left`).

**P2.**

- **Resume after a failed refresh.** The close's PUT clears the local checkpoint, and the player's own open read
  only local storage. So after a failed GET, the page said "Resume 10:19" and the player started at 0:00. Now
  `pickPoint` also reads `P.left`, the point the player saved as it closed. A 429 never puts an older point back.
- **A TV clock behind the server.** An unanswered ask has no `server_time`. The offset the close saved by
  (`left.offset`) stands in, so a TV 5 minutes slow doesn't read its own point as coming from the future.
- **Hidden stays hidden.** Home's Hide sets `left.hidden`, and `CS.rowsWithLeft` never brings that episode back,
  even after Undo expires and the next answer is an empty list.
- **A finished episode next to a stale list.** Finishing S2 E2 while an old answer still lists S2 E1: Continue
  watching doesn't offer E1.
- **The fallback never jumps a missing episode across seasons.** `CS.nextInOrder(files, id, catalog)` offers the
  next season's E1 only once the show's listed episodes have nothing later in this season. Before, with S2 E4 listed
  but not on the NAS and `/display` unanswered, S2 E3 went on to S3 E1.
- **The end card opens what it names.** When the end card's `/display` refresh moves Skip from S2 E7 to S2 E5, the
  button is redrawn, so it says what it opens.
- **A busy NAS during an unattended Get & play.** `getPlayRun` honors a 429's `Retry-After` (1–300 s, or 2 s without
  one) and stops after `GET_MISS_MAX` (5) unanswered asks in a row. Before, it made 61 asks in 2 minutes with nobody
  pressing anything. The words already on the page stay.
- **The cards fit at 1920x1080.** With three or four buttons in one row, Up next cut "Get & play S2 E4" (a 227 px
  label in a 179 px button), and the end card's buttons sat outside its panel. In `tv.css`, the rows now wrap and the
  buttons keep their full labels. The arrows already move by position (`CS.pickNext`), so Up and Down cross the rows.

**P3.**

- **The countdown runs out after an unchanged refresh.** An unchanged `/display` refresh during the Get & play
  countdown no longer stops it.
- **The Up next tests go through the end card.** `tests/gap41.test.js` now does.
- **The budget's why lines match pinned Brotli 1.2.1.** In `perf-budget.json`, each budget is the measured size plus
  50 B.

The web app's half of the review, the ordering of Home's and the sheet's reads, is in docs/STREAMING.md "Day 41:
round 2".

Tests:

- `tests/review41.test.js` (10 tests). All 10 fail on 35354f58.
- `../../tests/d41_tv_cards_fit_browser.cjs` (F1, F2). Real Chrome at 1920x1080 measures every button of each card.
  On 35354f58, "Get & play S2 E4" is cut (227 of 179 px) and "Watch again" sits outside the end card. Set
  `CS_TV_SHOTS=<dir>` to save screenshots.
- `tests/gap41.test.js` (7 tests, now through the end card).

Results on the merged tree (this branch merged with the default 2e7cd1dc, #624):

- The TV suite: 491 passed, 0 failed.
- The Day 41 Chrome tests: d41_tv_cards_fit 2/2, d41_web_order 2/2, d41_back_fresh 1/1 and #624's d41_player 9/9.
- The Brotli 1.2.1 perf budget is clean.
- The full web suite (all `tests/*.cjs`, 2315 tests) had 4 failures under load (load average 9 to 19). The cause
  of one was real: `frontend_perf`'s cached-Home check wants `if (isAbort(ex)) return;` in `loadContinue`, so the
  ordering guard's `stale()` return moved to its own line (now 10/10). The other three passed when re-run alone:
  d31_typo_box 3/3, d34_grain_seam 5/5 and d41_back_fresh (one test; it passed on re-run after timing out
  waiting for the player at load 9; round 3 runs it repeatedly under load).
- Promise gates on the merged image: promise 1 on WebKit passed; promise 2 with `--slow-catalog 25` passed with
  the flags off (press to first frame 12.38 s). With GREEDY and the deadline engine on, the first run broke on a
  `/api/entertainment/title` request that never answered (6 never answered, 3 steps taken above load 8). The re-run
  on 8e526805 passed: press to first frame 5.21 s in the API step, 14.17 s in Chrome and 13.44 s in WebKit, all
  taken at load 19.4.

The merge with #624 kept #624's `getPlayRun` retry for a GET that never got an answer. Round 2's Retry-After cap
applies to a status answer (429, 5xx).

## Day 41: round 3

The desk's review of #625 r2 (0ce41628) found the issues below. Every fix has a test that fails on 0ce41628 and passes
here. The failure reason quoted is the one the base actually gives. The round-1 and round-2 tests stay green.

**P1, privacy.** Both predate #625, but they sit in the code it changes.

- **A delayed Undo never lands in the next viewer's Continue.** Hide and Undo now capture `lib.gen`. A Hide, Restore
  or error answer that arrives after a sign-out or a change of viewer does nothing. On the base: "A's card is in bee's
  Continue: S2 E2 · Part 2 · 40 min left".
- **A 401 clears the screen at once.** `forgetPerson()` now also empties Home's rows. Before, after a 401 with the
  people lookup held, the old Continue and My List stayed up until that lookup answered (30 s or more). On the base:
  "A's Continue is still on screen".
- **A 401 to the last person's ask signs nobody else out.** `api()` remembers who asked and calls `signedOut()` only
  when that is still the signed-in user. On the base: "bee was signed out by A's old answer".

The web half (Next Up surviving an account change) is in docs/STREAMING.md "Day 41: round 3".

**P2.**

- **A peek at the next episode keeps the show's card.** `CS.rowsWithLeft` drops a barely started point (under 5 s)
  before it filters out the show's older episodes. Leaving S2 E1 at 10:26, previewing S2 E2 for 2 s and pressing Back
  used to remove the show's only Continue card. On the base: "the show's only Continue card went".
- **The 429 cap lets the download go.** When `getPlayRun` hits `GET_MISS_MAX`, it calls `letGo(o)` before it gives up,
  so an unattended download is cancelled on Back instead of left running. On the base: "the download this press
  started is still running, unwatched".
- **Resume plays the point it names.** `savedPoint` carries the progress it showed. Resume passes it as `seen`, and the
  player's position GET falls back to it when it gets no answer. On the base: "the button said 10:00; the player asked
  start=312".
- **The title's own episode list.** With the inventory busy (429), the end of S2 E3 uses the title's listed episodes
  (`tp.entry.title`), so a listed but missing S2 E4 is offered rather than S3 E1. On the base: "Up next offers S3 E1
  past the missing S2 E4".
- **Two Home loads for one viewer.** `load()` numbers each load (`seq`). An answer from an older load never draws over
  a newer one, so a late 5:15 can't replace 10:00. On the base: "the older answer replaced the newer: S2 E2 · Part 2 ·
  40 min left".

**P3.** Up next's and the end card's heading is clamped to two lines (`tv.css`). A 200-character episode title had
pushed Up next's top from +24.8 px to −67.2 px.

Tests:

- `tests/review41r3.test.js` (8 tests): all 8 fail on 0ce41628. They run through the app's own screens with a
  virtual clock and every answer held by hand.
- `../../tests/d41_tv_cards_fit_browser.cjs` F3 (real Chrome, 1920x1080): the card's top is off screen on 0ce41628.
- **The end-card test, proved by mutation.** The round-2 end-card test (`gap41.test.js` test 4) can't fail on round 1,
  because round 1's end card was right; the finding was a coverage gap. So two mutations of round 2's own end card
  show what it catches. M1 gives the end card no Get & play. M2 starts Get & play after Watch credits. Round 2's test
  fails under both, and round 1's version passes both. The end card's real fixes already fail on round 1: review41
  "the end card opens what it names" and d41_tv_cards_fit F2.
- **The budget's why lines, measured.** `../../tests/test_d41_budget_notes.py` measures the newest note of each file
  this PR changes with `scripts/perf-budget.py`'s own code, for both the history and Brotli columns. Each note now
  carries the file's sha256 prefix, so a later change's file skips cleanly. On 35354f58 it fails twice ("TV app.js
  note says 40,375, file measures 40,418"; core.js 21,525 vs 21,543). On 0ce41628 it fails twice: the web app.js note
  missed 8e526805's byte (170,035 vs 170,036), and the Brotli note said 142,060 for 142,088.
- Round 2's TV fixes were also mutated one at a time on 0ce41628, running the full TV suite each time. The suite
  caught 10 of 12. The two it missed, Restore clearing `hidden` and the `heldFor` check, have no test of their own
  yet (next steps).

Results (this branch, merged with the default 46598055):

- TV suite 499/499. Chrome: d41_tv_cards_fit 3/3, d41_web_order 2/2, d41_web_nextup 1/1, d41_avail_order 2/2,
  d41_player 9/9, frontend_perf 10/10. Budget notes 8/8. `scripts/perf-budget.py` with Brotli 1.2.1: OK.
- `d41_back_fresh` (one test, not "2/2"). Under load (TV-suite loop plus two busy-loop node processes) it lost about
  1 click in 5 at load 9–13. The player opens 110–170 ms after a click that lands, so a timeout meant a lost click:
  the press could land on a Continue button that Home redrew before the release. The test now clicks once the
  Continue row has held still for 500 ms. Result: 3/3 unloaded, and 10/10 under load (load 21.6–45.6).
- Promise 2, `--slow-catalog 25`, image built from this tree. Flags off: kept. Press to first frame 4.98 s,
  Chrome 13.39 s, WebKit 12.48 s (taken at load 12). Flags on (`CLEARSTREAM_GREEDY=true --deadline-engine`): kept,
  5.91 s / 16.33 s / 13.20 s.

## Day 41: round 4

The desk's re-check of #625 r3 (bc7e8ce2) held A's answers, timers and queued writes past the end of A's session
and found six account-isolation P1s and five P2s. Some predate this PR, but they contradict its isolation claim.
Round 3 had patched each path with its own check, so round 4 fixes the class instead.

**One session generation.** `lib.gen` starts at 1 and goes up on every sign-in (`account()`) and every sign-out
(`forgetPerson()`, which `signedOut()` calls). `api()` stamps each request with the generation it was asked in:
`opts.gen` for a queued write or a timer that belongs to an earlier moment (Undo's restore, the recommendations
refresh), otherwise the current one.

- A request whose generation has passed is never sent.
- An answer that lands after its generation has passed **never settles**. Its `then`, `catch` and `finally` never run,
  so nothing is drawn, no follow-up write goes out (the player's `flushAfter`, Get & play's `/cancel`), and its 401
  signs nobody out. The check runs at each step: the response, its body (`res.text()` / `res.json()`) and a network
  error.
- A 401 for the current generation calls `signedOut()`. That starts the next generation, so the answer below never
  settles either.
- `/api/auth/` calls all pass `noAuthRedirect`. They are asked in the generation they serve: `askWho`'s and
  `signIn`'s asks start after the bump that ends the last person, so they are never stale to themselves.
- `account()` also clears `lib.loading`. Otherwise a same-person sign-in (Who's watching picking the person already
  shown) would leave `loadLibrary()` returning a promise that never settles, and Home would never draw.

**Sign-out clears what is on screen.** `forgetPerson()` now also closes the Info box (Hold OK), cancels the hero's
pending preview (`heroTimer`) and drops the focus, so OK during the people lookup activates nothing of A's. My List
and Home's rows were already emptied there (round 3).

**Checks the rule makes redundant are gone.** Hide, Undo's restore, `loadLibrary`'s `lib.loading` reset, Home's
library re-draw and the player's own generation all relied on per-path checks. A stale request never settles, so
those checks never fire and were removed: that is how round 4 fits the round-3 budgets. Two stay because their
condition is not a request: `loadLibrary`'s check after its page loop, and Home's `seq` (an older load of the same
person).

P2s:

- **An older Home load's 429** no longer sets the shared `playbackFailed`. Each load records its own failure and sets
  it only after the `seq` check, so a newer 10:00 (35 min left) is drawn.
- **An older load's recommendations** no longer replace a newer load's (the `seq` check after `yield recs`). The
  60 s refresh timer carries its load's generation, so it asks nothing after a switch.
- **A late 401 of the same username** (A signs out and in again) is from an earlier generation, so it never settles
  and A stays signed in. It is matched to the session, not the name.
- **Resume through two 429s.** The title page's Resume passes the point it named as `seen`, even when that point is
  the library's (`file.position`), so the player starts at 9:57, not 0:00. `seen` carries no `server_time`, so the
  next save is stamped by this TV's clock, not two minutes back.

Tests (`tests/isolation41r4.test.js`, 14 tests, through the app's own screens with every answer held by hand):

- **The matrix.** Each of A's asks or timers is held, A's session ends, bee signs in on a busy server (every ask 429),
  and the held one is released. Rows: Home's load (each of its asks), the recommendations timer, the player's
  periodic and closing saves, Play on a loading title page (each of its asks), My List, a Get & play add, and the
  hero preview or Info box. Each asserts that none of A's data is drawn, no write carries bee's CSRF token, and
  nothing of A's plays.
- **The P2s** (five tests): the older 429, older recommendations, the same-name 401, Resume through 429s, and the
  save stamp after it.
- **Two kept tests** for round 2's fixes that had none: Restore clears `hidden`, so Hide then Undo keeps the card
  even when Continue is asked again; and `heldFor`, so a sign-in form opened from A's Home (no session end) shows bee
  none of A's rows. Both pass on bc7e8ce2 by design, because those fixes are already there.
- On bc7e8ce2, 12 tests fail, each with the review's symptom (for example, "bee's hero shows A's: VIP…",
  "A's title on bee's grid: …Your list is empty.VIP" and "the button said 10:00; the player asked start=0").

The web half (the same generation in `app/static/app.js`) is in docs/STREAMING.md "Day 41: round 4".

Results (this branch, merged with the default 907665ed):

- TV `tests/*.test.js`: 513/513.
- Chrome: `tests/d41_web_isolation_browser.cjs` 2/2, `tests/d36_ratings_browser.cjs` 9/9 (its R4 deep-equals a
  whole recorded request, so `sheet_browser`'s new `headers` is non-enumerable).
- Full node suite (`tests/*.cjs apps/desktop/test/*.test.js`, `--test-timeout=120000`): 2,367 tests. The only reds
  are `tests/d26_privacy_web.cjs`'s 7, which fail the same on bc7e8ce2, and two Chrome tests that time out under
  load and pass alone (`d30_r11_area12` 4/4, `d34_grain_seam` 5/5).
- Perf budget with Brotli, no budget raised: TV `app.js` served 40,856 of 40,858 B, Brotli 36,795 of 36,938 B; web
  `app.js` served 170,077 of 170,085 B, Brotli 142,003 of 142,062 B.
- Promise 2 `--slow-catalog 25`, image `clearstream-nas:d41-episodes-r4`: kept with flags off (press → first frame
  5.00 s; Chrome 13.28 s; WebKit 12.65 s) and with flags on (`CLEARSTREAM_GREEDY=true --deadline-engine`: 4.70 s;
  Chrome 14.57 s; WebKit 13.20 s, taken at load 9.3).

## Day 41: round 5

The desk's re-check of #625 r4 (b658b375) found four of round 3's P1s still reproducing with new timing, plus two P2s.
Round 4 had one generation, but each path still checked it at its own steps, and the failure paths were missed. Round
5 checks the generation once, at the end of `api()`, for every outcome.

**#626's credential version, mirrored.** #626 r8 (`feature-branch`) adds
`sessionGeneration` to this file for late auth errors, profile selection and refresh. Round 5 uses that same variable
instead of round 4's `lib.gen`, with the same declaration line (`let username = "", me = {}, sessionGeneration = 0;`),
so the two PRs merge into one mechanism. It follows #626's rule: `account()` starts a new session when the username
**or** the CSRF token changes, and `forgetAccount()` starts one on every sign-out. The CSRF token is read from
`me.csrf_token`, as #626 does. `newSession()` bumps the generation and drops whatever waited on the last session:
`lib.loading`, the held people lookup (`who.asking`), and the title page's Get & play op and queued press.

Merge note for #626: its `newSession()` also calls `clearExitSave()`. Keep both bodies in the merged function.

**Failures count too (P1, TV app.js:196-206).** `api()` now ends with
`.then(ours((v) => v), ours((e) => { throw e; }))`, so a rejected `res.json()` / `res.text()` or a network error from
an earlier session never settles, exactly like a success. Before, a body read that failed after bee signed in ran A's
error path in bee's session. A's queued save went out as a PUT with bee's token, and A's queued Play opened at 597 s
under bee, with a warm POST.

**Queued work keeps its generation.**

- The player stamps each session with `key` (`resume:<user>:<media>`) and `gen` when it opens. The local checkpoint
  is written under that key, and the flush's PUT passes `gen`. A save of A's that is queued behind a held one is
  never sent as bee, and A's checkpoint stays under A's key for A's next sign-in ("A saved position is never lost").
- **Get & play (P1, TV app.js:1812-1823 / core.js:828).** The op's `api` is bound to the generation it started in.
  A switch during the 1.1 s poll delay used to make `letGo()` send `/cancel` as bee. It now sends nothing, and the
  copy stays A's. `newSession()` also clears the op, so bee's title page starts clean.

**P2s.**

- **A 401 while the people lookup is held (TV app.js:1406).** `newSession()` clears `who.asking`. The next ask makes
  a fresh lookup, so the TV shows the sign-in form instead of sitting on Home with nobody.
- **Two warm-ups in flight at the switch (TV app.js:2164).** The warm-up state is keyed by generation, not username,
  and a new generation resets `W.live` to 0. An old warm-up never settles, so it can no longer hold bee's slots.

Tests:

- **`tests/isolation41r5.test.js`** (4 tests, through the app's own screens). The P1 matrix holds a save, or the
  title page's point ask and watchlist ask, and makes its body read fail, either late (the whole answer after bee
  signs in) or cut (the head in A's session, the body failing in bee's). Then the people lookup 401, and the two
  warm-up slots. All four fail on b658b375 with the review's symptoms.
- **`tests/getplay27.test.js`**: its privacy test now asserts that nothing is sent for A's copy after the switch.
  b658b375 sent `/cancel` as bee.
- **`tests/tv_harness.js`**: `reply(status, body, headers, broken)` answers with a body whose read fails. `broken`
  is either `true` or a promise (the read fails once that promise settles). `setUser` starts a new session when the
  name changes.

The web half (the session check, a delayed Library render, and the reach stops) is in docs/STREAMING.md "Day 41:
round 5".

Results (this branch, b658b375 plus round 5):

- TV `tests/*.test.js`: 517/517.
- Web node tests (125 files, everything that doesn't launch Chrome) all pass, including `tests/d41_web_session_r5.cjs`
  3/3 and `tests/d26_privacy_web.cjs` 9/9.
- Perf budget with Brotli. TV `app.js` is 40,939 B served, after 36 B of trims. That is 81 B over the round-4 ceiling,
  so the ceiling was raised to 40,989 (the measured size plus 50 B), with the reason in `perf-budget.json`. Brotli
  needs no raise: 36,935 of 36,938 B. TV `core.js` is unchanged: 21,943 of 21,993 B. Web `app.js` raises nothing:
  170,083 of 170,085 B served, 142,035 of 142,062 B Brotli.
- No browser gate or Chrome test ran this round. They wait for the lead's go.

## Day 41: round 6

The desk's re-check of #625 r5 (aedefca3) found four paths that broke one rule: every exit of a request checks its
session, aborts included, and that check never swallows a reset or a cleanup. One was on the TV; three were on the web
(docs/STREAMING.md "Day 41: round 6").

**A profile pick held across a 401 (P2, TV app.js:179-181, 1494-1502, 1560-1568).** Hold a switch, let a playback read
answer 401 (the session ends), then answer the switch 404. The switch belongs to a session that is gone, so it never
answers (round 5's rule), and its `finally` never cleared the picker's `picking` or the profile key's `busy`. Every
later pick sent nothing. The default branch passed this, because it had no generation. `newSession()` now also clears
`screens.whos.picking` and `screens.whoskey.busy`, next to `lib.loading`, `who.asking` and the title page's Get & play
op and queued press. A stale answer still never settles; what it would have reset is reset by the new session.

Tests:

- **`tests/isolation41r6.test.js`** (2 tests, through the app's own screens): a profile, and a profile with a key. Hold
  the switch, answer playback 401, answer the switch 404, then pick again. Both fail on aedefca3: "the picker still says
  a pick is out" and "the profile key still says it is busy".

Results (this branch, aedefca3 plus round 6):

- TV `tests/*.test.js`: 519/519.
- Web node tests (126 files, everything that doesn't launch Chrome) all pass, including `tests/d41_web_session_r6.cjs`
  4/4.
- Perf budget with Brotli, nothing raised. TV `app.js` 40,955 of 40,989 B served, 36,873 of 36,938 B Brotli. TV
  `core.js` unchanged. Web `app.js` 170,078 of 170,085 B served, 142,000 of 142,062 B Brotli (5 B smaller than round 5).
- No browser gate or Chrome test ran. The desk runs the gate after its review.

## Day 41: round 7

Round 7 is web only (docs/STREAMING.md "Day 41: round 7"). In round 6 a sign-out's answer always reopened the sign-in
form, which threw away a newer sign-in made on the form a 401 had opened. Now the sign-out does its full wipe and
reopens the form only if nothing has started since. Otherwise it removes only the signed-out account's points, its
tiles, and its name, and leaves the newer form, sign-in or account as it is. TV files are untouched.

Results (this branch, 5a3c80fd plus round 7):

- Web `tests/d41_web_session_r6.cjs`: 10/10. On 5a3c80fd the 6 new tests fail and the 4 from round 6 pass.
- Web node tests (126 files, none of them launch Chrome): all pass, 1,023 tests.
- TV `tests/*.test.js`: 519/519.
- Perf budget with Brotli, nothing raised:
  - Web `app.js`: 170,041 of 170,085 B served, 141,956 of 142,062 B Brotli (37 B and 44 B smaller than round 6).
  - TV `app.js`: unchanged at 40,955 / 36,873 B.
- No browser gate or Chrome test ran. The desk runs the gate after its review.

## Day 41: round 8

Round 8 is web only (docs/STREAMING.md "Day 41: round 8"). The desk's review of round 7 found two more sign-in races.
In the first, a late sign-out deleted B's new cookie. In the second, a switch that failed during "Sign out of all"
left A's Home on screen. Rounds 5 to 7 patched each race with session-number checks. This round changes the approach:
sign-in, set-up, switch, sign-out, "Someone else…" and the session check after a failed switch now go through
`authApi()`. It sends them one at a time, in the order they were asked, so a late sign-out answer can no longer happen.
TV files are untouched.

Results (this branch, 368b3f0f plus round 8):

- Web `tests/d41_web_session_r8.cjs` (new, cookie-aware fake NAS): 5/5. All 5 fail on 368b3f0f.
- Web `tests/d41_web_session_r6.cjs`: 10/10. On 368b3f0f the 4 changed S4/S5 tests fail, because they now require B's
  sign-in to go out after the sign-out answers.
- Web node tests (127 files, none of them launch Chrome): all pass, 1,028 tests.
- TV `tests/*.test.js`: 519/519.
- Perf budget with Brotli, nothing raised:
  - Web `app.js`: 170,085 of 170,085 B served (0 to spare), 142,031 of 142,062 B Brotli. That is 44 B and 75 B more
    than round 7's 170,041 / 141,956, which the lead asked to keep. The queue fits the file budget but not round 7's
    size.
  - TV `app.js`: unchanged at 40,955 / 36,873 B.
- Promise gates on head 7f97ff7a (round 8 merged with default 58cb846d), each run alone as a systemd unit with no real downloads: promise 1 in Chrome kept (439 s); promise 2 with `--slow-catalog 25` kept with race, greedy and the deadline engine on (482 s) and with them off (553 s).

## Day 41: round 9

Round 9 is web code plus the #626 merge (docs/STREAMING.md "Day 41: round 9"). The desk kept round 8's sign-in queue
and found two P1s:

- **The queue had no time limit.** `authApi` now aborts a request after 45 s, which is past the NAS's 27 s disk wait.
  The abort covers the answer's body too. The person sees "Can't reach Clearstream" and can try again, and the next
  queued request goes out.
- **A sign-out after a queued sign-in could leave Home on screen.** A sign-out now ends on the sign-in form, with the
  person's data wiped, whenever someone is still signed in when it answers.

The branch merges default 315784a6 (#626). On the TV, `newSession` and the 401 check now combine both sides. On the
web, a guard from #626 that read the removed `generation` was dropped; `stale()` covers that case.

Results (this branch, after the merge):

- Web `tests/d41_web_session_r9.cjs` (new): 4/4. All 4 fail on 11e30e5a.
- Web node tests (128 files, none of them launch Chrome): all pass, 1,032 tests.
- TV `tests/*.test.js`: 528/528.
- Perf budget with Brotli, over #626's 171,170 / 143,013:
  - Web `app.js` is 171,408 / 143,120 B: +238 gz and +107 br. That is under the +276 gz ceiling and 17 B over the
    +221 gz target.
  - TV `app.js` is 41,642 / 37,451 B and `core.js` is 21,973 / 20,341 B.
  - `tv.css` is unchanged.
- Promise gates on head 6857996a (round 9, containing default 315784a6), each run alone as a systemd unit with no real downloads: promise 1 kept in Chrome (1,108 s) and WebKit (468 s); promise 2 with `--slow-catalog 25` kept with race, greedy and the deadline engine on (493 s) and with them off (645 s).

## Day 41: round 10

CI on #625 r9 (c768f499) passed 6,766 tests and failed one: the timing lint's `js_settimeout_under_1s` count went
from 19 to 20. The new hit was `tests/d41_back_fresh_browser.cjs`, where round 3's "the Continue row has held still
for 500 ms" check raced a MutationObserver against a 500 ms `setTimeout`. That check now polls instead. A
MutationObserver notes when the shelf last changed, and `waitFor` reads it until the shelf has been still for 500 ms,
with a 10 s deadline. The count is back to 19 and the baseline is unchanged. No app code changed.

- `tests/test_platform_timing.py` on the fix: 4/4.
The branch also merges default 6e7e8aee (#632 web exit saves R6, #634 TV resume ownership across playlist retries),
conflict-free. The size budgets are re-measured on that tree, each the measured size plus 50 B with a sha256-pinned
note that `tests/test_d41_budget_notes.py` checks:

- Web `app.js`: 171,279 served, 143,087 Brotli. That is 129 B served and 33 B Brotli smaller than round 9, so the budgets drop to
  171,329 and 143,137.
- TV `app.js`: 41,718 served, 37,527 Brotli. #634's resume-ownership work adds 26 B; the budgets are 41,768 and
  37,577.
- TV `core.js` is unchanged at 21,973 served and 20,341 Brotli; the budgets stay 22,023 and 20,391.

Checks on the merged tree:

- `tests/test_platform_timing.py`: `js_settimeout_under_1s` = 19, baseline unchanged.
- `tests/test_d41_budget_notes.py` and `tests/test_perf_budget.py` (with Brotli): 25/25 together with the timing lint.
- `scripts/perf-budget.py` with Brotli: every asset within budget.
- Ruff: clean on every changed Python file.
- `tests/d41_back_fresh_browser.cjs` in real Chrome, run alone as a systemd unit three times on round 10's fix and
  three times on the merged tree: 6/6.

## Day 41: round 11

The desk's review of #625 r10 (735d298c) found two P2s, both in test code. They are fixed here; no app code or
static bundle changed, so the budgets are as round 10 set them.

- `tests/d41_back_fresh_browser.cjs`: round 10's "the Continue row holds still" observer was never disconnected,
  so it kept firing on every later Home redraw. It is now disconnected, and `window.__shelfWatch` and
  `window.__shelfMoved` are deleted. This happens in a `finally`, so it covers both the row holding still and a
  timeout. The test asserts the observer is gone before it clicks.
- `tests/sheet_browser.js` `waitFor`: the deadline was checked only after `evaluate()` returned a falsy value. A
  stalled page could run past it, and a true that came back late still passed. Each evaluate now races the time
  left. The wait fails once the deadline passes, even if a true comes back after it.
  - Probe (scratch, real Chrome): the page's answer comes after 6 s and the deadline is 1.5 s. The new helper fails
    at 1,501 ms; round 10's helper passed after 6,018 ms.

Checks:

- `tests/test_platform_timing.py`: passes; `js_settimeout_under_1s` stays at 19.
- Ruff: no Python file changed in this round.
- `tests/d41_back_fresh_browser.cjs` in real Chrome, run alone as a systemd unit three times: 3/3.
- Every test file that loads `tests/sheet_browser.js` (93 files) plus the three d41 runs, one at a time as a
  systemd unit: 581 pass, 1 fail. The failure was `tests/d34_card_glow.cjs` (1 of 15). Rerun alone three times,
  it passed 15/15 each time, so it was a flake and not the new deadline.

## Day 41: round 12

The desk's review of #625 r11 (504aed5a) confirmed both round 11 fixes and found one P2, in test code. No app code or
static bundle changed, so the budgets are as round 10 set them.

- `tests/d41_back_fresh_browser.cjs`: round 11's cleanup awaited `b.evaluate(unwatch)` with no time limit. A
  stalled renderer held back the timeout error, and the `b.close()` after it, until the page woke. The desk's probe
  used a 1,500 ms deadline and a 3,000 ms stall: `waitFor` rejected at 1,501 ms, but the error came through at
  3,001 ms. The wait now lives in `holdStill(b, selector, …)`. Its cleanup races a 1 s limit (`UNWATCH_LIMIT`; no
  sub-1 s timer, so the timing lint stays at 19) and swallows its own failure, so the original error is the one thrown.
- Regression test, same file: "holdStill: a stalled page holds back neither the timeout error nor the close". In real
  Chrome, the page's main thread spins for 8 s, starting 1 s in, while `holdStill` waits with a 3 s deadline. The
  error must come between 3,950 ms (the cleanup really stalled) and 5,500 ms, and `b.close()` must finish within 8 s.

Checks:

- `tests/test_platform_timing.py`: passes; `js_settimeout_under_1s` stays at 19.
- Ruff: no Python file changed in this round. `tests/sheet_browser.js` did not change either.
- `tests/d41_back_fresh_browser.cjs` in real Chrome, run alone as a systemd unit three times: 2/2 each time (the
  Back test and the stall test).
- Fail-before: the stall test run against a scratch copy with round 11's cleanup fails. The error came at
  9,000 ms, when the page woke.

## Day 41: round 13

CI run 5089 failed #625 r12 (15316847) on the node step. Two cases in `tests/d41_web_session_r6.cjs`, "S3 (fetch)"
and "S3 (body)", threw `TypeError: input.addEventListener is not a function` at `attachTypeahead`. pytest and ruff
passed. The failure was deterministic: 8 pass, 2 fail.

Cause: the test harness's slice boundary, not the app. S3 runs one slice of `app/static/app.js` in a `vm` context
whose `$` returns stub elements, and those stubs have no `addEventListener`. The slice ran from
`const librarySearchPath` to the comment `// Day 34: an owned title`. In d9bfe743 that comment sat 22 lines further on,
at line 2827. The default merge for round 10 (6e7e8aee: #632, #634) moved the comment's block to line 7120, so the
slice grew by about 4,300 lines. It then took in the top-level calls
`attachTypeahead($("#global-search"), $("#global-q"), $("#search-suggest"))` (and the search page's), and those
calls hit the stubs. How app.js looks up the element did not change: it is still `$("#global-q")`. Rounds 10–12 all
carried the failure, because the test has not changed since round 8 and app.js has not changed since the merge.

- Fix: the slice now ends at `// Full results page.`, the comment straight after `openSearchHit` (the slice's last
  function). S3 gets the same five definitions it had before the merge and no top-level code.

Checks:

- `node --test tests/d41_web_session_r6.cjs`: 10/10 (r12: 8 pass, 2 fail).
- The full CI node suite on the round's tree, run as one systemd unit at concurrency 1: `node --check app/static/app.js`
  passes, and `node --test tests/*.cjs apps/desktop/test/*.test.js` gives 2,499/2,500. The one failure,
  `d30_r10_suggest_dock.cjs`, failed its own precondition ("the list reaches the dock at this size") under suite
  load. Run alone, it passed 3/3.
- Real Chrome, the typeahead on `#global-q` and `#search-page-q`. `d35_ui_pass_bc.cjs`, `d34_find_owned_browser.cjs`,
  `d37_search_overlay.cjs` and `d30_r10_suggest_dock.cjs` ran together, three times, as one systemd unit: 21/21 each
  time. These include typing into `#global-q` and waiting for `#search-suggest` to show its options.
- `tests/test_platform_timing.py`: passes; `js_settimeout_under_1s` stays at 19.
- No app code, static bundle, or Python changed, so ruff and the budgets are unchanged from round 10.

## Day 41: round 15

Round 14 merged default d8096ab7 into the branch (16a9e1e9). Round 15 merges default 22f116ff, which includes
#636 (Astra UI, deployed 23:30Z) and #638 (Library listeners trimmed). The desk's merge-result gate passed pytest,
tv-web, node, and P1 on Chrome and WebKit. One check failed: the merged web `app/static/app.js` measured 143,168 B
served-br against the 143,137 ceiling, 31 B over.

- Trim (the ceiling is not raised). Two of this PR's own spots are now written more briefly, with the same behavior:
  - `dismissPick`'s session number is now named `gen`, so its Undo passes `{ method: "DELETE", gen }`.
  - `refreshAvailability` declares `seq` and `stale` in one `const`.

  The served-br size is now 143,056 B (−112 B). Brotli doesn't scale with byte count: other single folds tried this
  round, such as `loadContinue`'s `seq`/`stale` and showAuth's resets as one loop, made the file larger together, so
  they were left out.
- `perf-budget.json`: new web `app.js` rows on the merged tree (sha256 99f20e2c9e7d): 171,256 served → budget 171,306
  (was 171,329), and 143,056 Brotli-10 → budget 143,106 (was 143,137). Both rows are the measured size plus 50 B.

Checks:

- `scripts/perf-budget.py` with brotli 1.2.1 exits 0. Web app.js is 143,056 / 143,106 served-br; TV app.js is
  37,521 / 37,577.
- pytest: `test_d41_budget_notes` (the web rows now match the file), `test_perf_budget`, `test_platform_timing`
  (`js_settimeout_under_1s` stays 19) and `test_d41_lean`.
- node, as one systemd unit: every `tests/d41*.cjs`, every test that slices `refreshAvailability` or `dismissPick`,
  `home_runtime.cjs`, and the TV d41 set with `strip23`.

## Next steps

1. Lead: schedule server request 1 (`/tv/` mount), then point a TV at the LAN address.
2. Owner: install on the LG / Samsung TV (steps above) and report how it feels; measure the
   TV's storage offer (Settings → "Storage the TV offers") and press-to-picture over the LAN.
3. Server request 2 (device sign-in). (Request 3, frames in the scrub bubble, shipped day 40.)
4. Run once in the webOS emulator / Tizen emulator when disk allows.

## TV subtitle timing

The TV used to redraw text only on `timeupdate` and `seeked`. It could miss an entire short cue
between two position reports. It also restored the subtitle ID without the nudge saved for that
file. Loading the same track now reads `tracks.subtitle.shift` in seconds. Positive values show
words earlier, as on the web. Selecting the same track preserves the shift. Switching tracks,
matching by language alone or choosing Off clears it. Off fetches no VTT.

The overlay uses the film clock, including the HLS session start. It schedules one timer for
the next nearby cue boundary and checks the clock again when it fires. HTML video provides
continuous time. On the Android plane the page interpolates for up to one 250 ms report interval
while playing. Pause, buffering and seeks stop interpolation. Loading a VTT also redraws a
paused frame. Only the overlay uses the estimate. Progress saves, seeks and the web player
are unchanged. This ships with the TV page and needs no shell update.

Run `node --test tests/plane38.test.js` here. The tests render the TV player with a virtual
clock and simulated shell reports. Against 962b1c87 four assertions failed. The saved nudge
and two between-report cues were missing and selecting the same track lost its shift.
The original 11 tests passed with that change.

For the Chrome 142 check, route requests to a local fixture, play a 126 s HLS clock film with
the TV page and observe changes to the visible subtitle text. Subtract each known cue start
from the player's film clock at that change. Compare the embedded WebVTT with a copy offset by
one second and corrected by subsync. Both have the same 78 cue times. Sample 14 onsets from
zero and six after a 64 s event-session resume, excluding the cue already on screen at resume.

| Track | Previous TV median | New TV median | New TV maximum | Web median |
| --- | ---: | ---: | ---: | ---: |
| Embedded | 116.46 ms | 0.92 ms | 9.21 ms | 7.13 ms |
| Corrected | 124.65 ms | 0.88 ms | 62.73 ms | 10.41 ms |

With a saved 500 ms advance, five corrected cues went from a median 50 ms late on 962b1c87 to
494 ms early. Chrome reported no page or console errors. These are DOM update times in a
sandbox. They exclude display latency and device-specific delays on a physical TV.

The TV app grows by 397 B served and 348 B with Brotli-10. The TV app entries in
`perf-budget.json` allow 50 B above the measured 42,115 and 37,875 B respectively.

### Keeping captions correct through Next, Pause and the end card

An explicit Off in the player now follows both a pressed Next and automatic episode
changes. It also travels through the Get & play handoff for a missing next episode.
A conflicting saved track on the next file stays saved. The TV skips its VTT and
keeps the Subtitles menu available. Choosing a track ends the override. Opening a
title independently still honors that file’s saved choice, then the show's local
choice and the account rule.

While pausing the Android video plane, the page holds the current line until the
shell reports the paused frame. That report can arrive without an event. A paused
reload redraws as soon as its start is known. Each subtitle selection has a request
number, so turning a track off and back on cannot let an old response or an old
failure replace the new line. A current failure clears the line and timer. Reaching
the end also clears them, including when a VTT arrives after the end card.

Run `node --test tests/plane38.test.js` from this directory. The player renders
against a virtual clock, a fake API and simulated shell reports. Nine of the new
tests failed on 63f82948. All 21 pass on the follow-up, including the current failure
control. In the separate Chrome 142 check the actual TV page rendered a 40 px line at
2.100 s between shell reports, kept it through Pause and still showed it after a
silent 2.150 s confirmation. There were no page or console errors. The Android
bridge was simulated. No physical TV or live account was used.

This is a TV page update. The web player and installed shell are unchanged. The TV
script grew 134 B served and 98 B with Brotli-10. The new limits allow 50 B above
42,249 and 37,973 B respectively.

#### Restoring a saved shift after Next

The player resolves a saved Off from the server or the TV before the subtitle
list arrives. Next carries that choice even if the outgoing file has no text
tracks. On the next file, Off skips automatic selection. The first manual pick
can still recover that file’s shift if the track ID matches exactly. The overlay
and the PUT use the same value. Choosing Off again on this file or choosing a
different ID ends that opportunity. On Android the bridge also tells the page
whether it accepted a report’s position. An older tick cannot repaint a held
caption while Pause awaits confirmation.

Run `node --test tests/plane38.test.js` here. On 64186121 four tests failed.
Both restored Off cases fetched English, the first selection wrote zero instead
of +0.5 s, and a stale tick cleared the paused line. All 23 tests pass with the
fix. The selected English cue now draws at 9.650 s and the PUT preserves +0.5 s.
The same-language fallback and explicit Off controls both write zero.
The TV app measures 42,295 B served and 38,016 B with Brotli-10. TV core
measures 21,978 and 20,380 B. Both fit the existing limits.
