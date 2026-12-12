# Clearstream TV: LG webOS, Samsung Tizen, Android TV and TV browsers

A dedicated 10-foot app for Clearstream: 1920×1080 layout, big type, remote-control (D-pad)
navigation with an always-visible focus, Netflix-like home rows, a TV title page with
seasons and episodes, and a TV player with an on-screen display (OSD), audio and subtitle
pickers, next episode, and the **greedy cache** (the film is collected onto the TV while
it plays).

Status (2026-11-16): working in Chrome at 1080p driven only by remote keys (sign-in,
browse, search, title page, playback through the VOD HLS session with the greedy cache,
progress saved and resumed, next episode). The webOS `.ipk` builds. The Tizen `.wgt` is
built unsigned (signing needs the owner's Samsung certificate). Not yet run on a real TV
or an emulator (see [Limitations](#limitations)). It needs one small server change to be
served by production (`/tv/`, see [Server requests](#server-requests)). Until then the
included proxy serves it.

Part of the platform-apps effort: [`../README.md`](../README.md) (scorecard rules, Jellyfin = 5).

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

- **Sign-in.** Username (remembered, `admin` by default) and password, an alphabetical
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
  instant" when the target is stored), Play/Pause, ∓10 s, Audio, Subtitles, Start over,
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
  on the LAN (production's direct address is `http://192.168.1.5:8000/`, see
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
#   open http://127.0.0.1:20009/tv/ in Chrome at 1920x1080 and use the arrow keys, Enter, Esc

# End to end (real Chrome, keys only; screenshots + report.json):
python3 tests/e2e/tv_flow.py --base http://127.0.0.1:20009 \
  --password-file ~/.cache/clearstream-apps/tv-web/run/admin-password --out /tmp/tv-shots [--ua webos|tizen] [--throttle]
python3 tests/e2e/launcher_flow.py --server 127.0.0.1:20009 --password-file ... --out /tmp/tv-shots
python3 tests/e2e/insecure_context.py --port 20009 --password-file ...   # plain HTTP on a LAN name
python3 tests/e2e/restart_flow.py --base http://127.0.0.1:20009 --password-file ... --out /tmp/tv-shots \
  --restart "STOP-COMMAND" --start "tools/local-server.sh"
#   STOP-COMMAND must match only the server, e.g. pkill -f "^$HOME/.cache/clearstream-apps/tv-web/venv/bin/python -m uvicorn"
#   (an unanchored pattern also matches the shell that runs the test)

# Packages (into dist/, gitignored):
npm install --prefix ~/.cache/clearstream-apps/tv-web/tools @webos-tools/cli   # 89 MB, once
sh tools/package-webos.sh        # dist/com.clearstream.tv_0.1.0_all.ipk
sh tools/package-tizen.sh        # dist/Clearstream.wgt (signed, with Tizen CLI) or Clearstream-unsigned.wgt
python3 tools/make-icons.py      # re-render launcher icons from www/img/mark.svg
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
4. In the app, type the server's LAN address, e.g. `192.168.1.5:8000`, with the remote's number
   keys and the `.` key, then Connect.
5. Developer Mode sessions expire (the app shows the remaining time, about 1000 hours on
   current firmware, 50 hours on older); open Developer Mode and press **Extend** before
   then, or the developer apps are removed. Debugging: `ares-inspect --device tv --app com.clearstream.tv --open`.

## Install on a Samsung TV (Tizen)

Free Samsung account, Tizen Studio on a computer on the same network.

**The family's TV (2026-11-24):** a Samsung 75" Crystal UHD (UN75U7900HDXZA, Tizen) at 192.168.1.114
(found by SSDP; `curl http://192.168.1.114:8001/api/v2/` shows its model and `developerMode`). The server
answers TVs at http://192.168.1.4:8002/ (docs/OPERATIONS.md "Direct LAN sign-in"). Until the app is installed,
the TV's own Internet browser can open http://192.168.1.4:8002/tv/. Tizen Studio 6.1's CLI is installed on the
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
address once (`http://192.168.1.4:8002` filled in), then opens `SERVER/tv/?launcher=android`. The design, keys, memory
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

1. **The server's LAN address** (production: `http://192.168.1.5:8000/`, needs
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
3. **Trickplay thumbnails** for the scrubber preview: e.g. `GET /api/media/{id}/trickplay.jpg`
   (a sprite of 10 s frames, 320×180) plus `trickplay.json` (interval, columns), generated
   once per file by ffmpeg. The OSD already has the bubble to put the frame in.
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
| 7 | Seeking and controls | **6** | ∓10 s, batched presses (one server seek), acceleration on held keys, scrub target with time, delta and "On this TV · instant", FF/RW/Play/Pause/Stop/Next media keys, Magic Remote pointer. No frame thumbnails (Jellyfin 10.9 has trickplay): server request 3. |
| 8 | Continuity | **6.5** | Progress saved to the server (`observed_at` on the server's clock, every 15 s and on pause/seek/close, local checkpoint if the PUT fails), Resume on every device, Continue watching row (the web app's), next episode with a 10 s Up-next countdown (E1 → E2 verified), Start over. Jellyfin has the same set. |
| 9 | Platform integration | **5.5** | webOS Back (461) and Tizen Back (10009) handled with `disableBackHistoryAPI`, Tizen media/colour/number keys registered, exit dialog and platform exit, channel keys page rows, Magic Remote pointer and wheel, 1280×720 and 1920×1080 scaling. No launcher/Smart Hub rows (needs LG/Samsung partner APIs). |
| 10 | Polish | **6.5** | Brand gradient and wordmark (`docs/BRAND.md`), 30–84 px type, fades and slides, plain-word errors ("Can't reach the Clearstream server…", "Not in your library yet…"), empty states, launcher reachability message. No real-TV check of sizes at viewing distance yet. |
| | **Overall** | **6.5** | (5 + 7 + 6 + 7 + 7 + 8.5 + 6 + 6.5 + 5.5 + 6.5) / 10. Meets the 6.5 target with nothing below 5, on browser evidence only; a real-TV run could move lines 4, 6 and 10 either way. The two server requests (device sign-in, trickplay) are the cheapest gains: line 1 → 7 and line 7 → 7 make 6.75. |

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

## Next steps

1. Lead: schedule server request 1 (`/tv/` mount), then point a TV at the LAN address.
2. Owner: install on the LG / Samsung TV (steps above) and report how it feels; measure the
   TV's storage offer (Settings → "Storage the TV offers") and press-to-picture over the LAN.
3. Server requests 2 (device sign-in) and 3 (trickplay), then show frames in the scrub bubble.
4. Run once in the webOS emulator / Tizen emulator when disk allows.
