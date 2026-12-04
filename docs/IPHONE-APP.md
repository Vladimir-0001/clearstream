# The iPhone app and the server

The iPhone app (`mobile/`, its own [README](../mobile/README.md)) is a native shell around this server's website. Until
day 31 it opened two addresses written into its code, the owner's. Now it opens whatever Clearstream its owner
connects it to. This page covers the server's side of that: what the app asks before it saves an address, and how
Settings hands a phone the address. The app's side is in the mobile README, "Connect the app to your server".

## `GET /api/app/hello`: "is this a Clearstream?"

No sign-in, like `/healthz`. The answer is `{"app": "clearstream", "version": "1.0.0"}` and nothing else: no library,
accounts, set-up or address. The app asks it before saving an address, so a typo or another site reads "That's not a
Clearstream server" instead of loading a stranger's page into the app. It goes through the rate limiter like every other
route (it isn't in `SKIP_LIMIT_PATHS`) and is listed in the security fuzzer's `PUBLIC_GET`.

An app talking to a server from before this route gets a 404. The app then falls back to the page itself (see the
mobile README), so an older server still connects.

## Settings → Devices → Connect your phone

A button beside **Link a TV**. Its press imports `app/static/phone.js` (864 B served; nothing on a start or on Settings'
first draw), which asks `GET /api/app/pair?address=<location.origin>` and draws the answer in a dialog: the QR code,
the address under it, three steps and one line, all in the server's words (`PAIR_WORDS`).

- **The code holds only the address**, never a token or a sign-in. Signing in still happens in the app's web view,
  with the account's password, as in a browser. Anyone who sees the code learns only an address they could type.
- **Which address:** the one this page was opened at, which is the one this phone can reach. The server draws it only
  if it answers at that address: the request's own Host, or one of `CLEARSTREAM_PUBLIC_ORIGINS`. Anything else
  (another host, a path, a query, a `user:password@`, a malformed port) is a 400 with "This page's address can't be
  shown as a code."
- **Signed in only:** `/api/app/pair` takes the session, like the rest of Settings.
- **Not in the app's own web view** (`ReactNativeWebView`): the app already knows the address it's showing.

### The QR encoder (`app/qr.py`)

There was no QR library in the server or its image, and a new package would mean a new image layer and a new
dependency to vet. `app/qr.py` is a small encoder (byte mode, error correction M, versions 1-10, up to 213 bytes;
longer raises `ValueError`) following ISO/IEC 18004 as Project Nayuki's reference encoder lays it out. The server sends
the modules as rows of `0`/`1`; `phone.js` draws them as one SVG path with a 4-module light border.

**How it's checked:** `tests/qr_reference.json` holds the `qrcode` npm package's matrices (1.5.4, byte mode, level M,
from `mobile/node_modules`) for three addresses at versions 2, 3 and 7, each with all 8 masks: 24 matrices, all equal
to `app/qr.py`'s. Version 7 is the first with the version blocks. During development the same check also passed for
versions 2 to 10 (64 matrices). The mask chosen automatically can differ from npm's on some inputs (the two score the
finder-like penalty slightly differently); every mask is a valid code, and the test checks the choice is one of the 8.

## Validation (2026-12-04)

- `tests/test_d31_phone_qr.py` (Python, 18 cases): the reference matrices, version 10's limit, hello with no sign-in
  and no-store, pair needs a sign-in, draws this server's own address with the server's words, refuses 10 kinds of
  wrong address, and accepts a `PUBLIC_ORIGINS` entry.
- `tests/test_d31_lazy_assets.py`: phone.js is versioned, compressed and stripped like the other lazy pages, and
  imported by settings.js, never app.js. `tests/test_d23_strip.py` lists it among the stripped bodies.
- `tests/d31_phone_qr.cjs` (headless Chrome): a start and Settings' draw never ask for phone.js; the press sends the
  page's origin and draws one square per dark module in a 4-module border; a 400 shows the server's words and draws
  nothing; inside the app's web view there is no button. On the base, the first test fails for the right reason (no
  button); the third passes there as well (it's a guard).
- Bytes (`scripts/perf-budget.py`): app.js unchanged; settings.js +98 served (6,135 -> 6,233), lazy; phone.js 864
  served, 700 Brotli (budgets 910 and 750).
- Family-promise gate on an image of this branch on the default tip 62095cb2, so the merge result
  (`clearstream-nas:team-phoneqr-379a-62095cb`), 19:00-19:06 UTC, load under 6:
  - promise 1 with production's flags on (deadline engine, greedy, race): PASS in Chrome (longest stop 0.0 s, 30.1 s
    buffered at the cut) and WebKit (0.0 s, 31.0 s);
  - promise 1 with the flags off: PASS in Chrome (0.0 s, 30.0 s) and WebKit (0.0 s, 31.7 s);
  - promise 6 (flags on): PASS on all four (player, tour, held, offline): no key changed nothing, and Back went
    somewhere every time.
  Evidence: `~/.local/state/clearstream/phoneqr-gate-62095cb/`. A first run, on an image of an older base by mistake,
  passed the same way (`phoneqr-gate/`).
- Python, in the CI image (`pytest-ffmpeg51.sh --ci`): the new file, `test_d31_lazy_assets.py`, `test_d23_strip.py`,
  `test_performance.py`, `test_security_fuzz.py` and `test_auth.py`, 106 passed. Node on the tip: `tests/*.cjs`
  1,921 of 1,924 in one parallel run. `d28_ui_responsive` passes on its own. `d31_settings_axe` (laptop and phone)
  fails the same way on the untouched default branch (waiting for a "Services" card), so it comes from before this
  change. TV web: 363 of 363.

## The app's own player: the page's side (day 32)

From the app's build 6 (1.0.2) a film plays in Apple's player inside the app, with Picture in Picture by itself, the
lock screen and AirPlay. The app's side and the whole message flow are in the mobile README, "Native player". The
server's side is small and changes nothing for a browser:

- **`openPlayer`'s `handOff` (app.js).** The web player still does every start. At the point it would give Safari's
  `<video>` the ready playlist or direct file, inside build 6 (the bridge's `__clearView.play` exists) it imports
  `native.js` and gives it the source and its own state instead, then closes without ending the session. A browser,
  an older app build, an audio track or a file the app already failed on (`state.webPlay`) plays in the web player.
- **`greedyWanted` (app.js):** off inside build 6, so a library film reaches Apple's HLS (`nativeHls`) rather than
  hls.js with the download-ahead cache. Builds 4 and 5 keep greedy as before.
- **`native.js` (lazy, versioned and stripped like the other pages, `app/assets.py`):** the web player's server work,
  from what the app's player reports: the watch point (`PUT /api/playback/{id}`: every 5 s while playing, at once on
  pause, seek, end and close, saves in order), `GET /api/media/hls/{id}/stats?playing=true` every 10 s while playing,
  `DELETE` of the session on close, the `start` diagnostic with `engine: "app"` (ask → the app's first frame), the
  subtitle list and pick (sent to the app with each track's WebVTT, windows merged while a track is still being read),
  the next episode, and the web player again on a failure.
- **No new route, field or credential.** The stream URL is the one the server already gives: a whole film's playlist
  with its `playback_token` (made for AirPlay), or a cookie-authenticated converted or direct stream.

The validation is in the mobile README's "Native player" section and its release receipt.

## The merge desk's review of #418, the app's own player (2026-12-04, on c230d878): fix first

What holds:
- **Browsers and builds 4–5 never take the native path.** The only signal is `globalThis.__clearView?.play`, which only
  the app's own bridge injects, and `runtimeVersion: appVersion` keeps 1.0.2's bundle off older builds.
- **The bridge pins every stream to the paired server.** Page → app needs the main frame at the server's `/`, a `src`
  on that origin under `/api/media/`, no credentials, and bounded fields. `javascript:`, `data:` and `//host` are
  refused. App → page checks the origin and path, and `heard` checks types.
- **No token goes anywhere new.** Whole-film playlists go over exactly as the server gave them; other streams use the
  cookie (`sharedCookiesEnabled`, the server's host).
- **What matches the web player:** the 5 s save, the 10 s still-watching and the 1 s placement rule.
- **Perf:** app.js stays within the lead-accepted growth, and native.js is lazy and within its budget.
- **Tests:** 42 pytest, `native_player.cjs` 8/8, and all 104 harness files (1,099 tests) pass. Seven tests fail on
  8fbfe821 for real reasons. Mobile jest didn't run, because `mobile/node_modules` isn't installed here.

To fix:
- **S1. The next episode and the title are often missing** (`native.js:11`, `:16`). `upNext` and the title are read
  once, at hand-off, but the web player fills them in later from `/display` (`app.js:8191–8210`). After a warm start,
  that late answer is dropped.
  - Reproduced with a harness probe (`/display` resolving after `answer()`): the film was handed over with
    `next = null` and the file's name, and nothing happened after `ended`. The 30 s `nextAgain` re-ask is lost the
    same way.
  - Fix: pass getters (or re-ask `/display` in native.js), and send the app the updated `next` and title.
- **S2. Nothing falls back if Apple's player never starts** (`native.js:124`, `app.js:9165`). `app.play()` returns true
  once `postMessage` doesn't throw. A rejected message, or an AVPlayer that never reaches its first frame (a hung
  playlist request), leaves a spinner and Close. Also, a throw inside `m.default` isn't caught by `.then(ok, fail)`.
  - Fix: a start watchdog (no `first` within N s → `failed`: stop the app's player, set `webPlay`, reopen the web
    player), and `.then(ok).catch(fail)`.
- **S3. Saves and still-watching stop when the web view is suspended or killed** (`App.tsx:134`, `:356`,
  `native.js:80`). Locked or in PiP, WebKit's content process is usually suspended. If iOS kills it, the error page
  shows while the film plays on: no saves and no `DELETE` on Close.
  - Fix: the app keeps the last `t` and re-sends `pause`/`close` when the page is back (after a reload too), or saves
    through the cookie itself.
- **S4. A paused converted film is ended by the server after 75 s** (`native.js:80`). `transcode.py:62-65` expects a
  paused player to probe every 30 s, but native.js sends `/stats` only while playing.
  - Fix: a `/stats` interval while paused.
- **S5. Subtitles still being read are re-sent whole every 15 s** (`native.js:59`, `player.ts:35/88`). Every 240 s
  window is kept and re-sent, so on a long film or a windows-only track the message passes 2 MB, `parsePlayer` drops
  it, and the subtitles freeze. After a seek, new cues can take up to 15 s.
  - Fix: merge and dedupe like `mergeSubs`, and send only new cues.
- **S6. The next-episode and watched-mark rules drift from the web player** (`native.js:21`, `:41`).
  - `unattended` resets only on Next; the web player resets it on any touch (`app.js:12012`).
  - Autoplay waits for `duration - 5`, not the credits plus a 15 s countdown.
  - `watchPoint` is called without `creditsAt`, so closing in the credits leaves the episode in Continue watching.

Nits:
- **N1:** trailer iframes can probably post bridge messages, since `trustedPage` checks the main frame's URL. Check
  `frameInfo.isMainFrame` if react-native-webview exposes it.
- **N2:** add a server-side flag gating `handOff`, so the native path can be turned off without an app release (build
  6 is already with testers).
- **N3:** gate saves on `first`, so nothing saves before the resume point is placed.
- **N4:** retry a failed save.
- **N5:** `/stats` answers are ignored ("another screen took its place").
- **N6:** keep expo-video's error text out of diagnostics if it can hold the playlist URL.
- **N7:** no lock-screen artwork for Get & play films (external artwork fails `serverUrl`).

**Still to try on a real phone:** PiP, the lock screen, the cookie reaching AVPlayer (`SameSite=strict`), and press →
first frame.

### Round 2: the fixes (on 6eb18315)

- **S1.** handOff passes `/display`'s promise; an answer after the hand-off sends the app a `meta` message with the
  title (when the caller had none) and the next episode (the catalog's for a show it knows, else `readDisplayNext`'s
  ready file). Near the end the NAS is asked again every 30 s (nextAgain) while the next one isn't a file yet.
- **S2.** The app says `taken` at once; no `taken` within 3 s, no first frame within `START_MIN_MS`, Apple's failure,
  or a `native.js` that can't load or throws (`.catch`) all bring the web player back at the point reached. The page
  asks the app to `stop` first and waits for its `stopped` (its last save and the session's end), at most 3 s.
- **S3 (the lead's decision).** The app makes the film's server calls itself (`mobile/src/server.ts`), with the shared
  cookie and the CSRF token it reads from `/api/auth/session`; the page makes them only for events the app marks
  `page` (its check failed or a save was refused). One owner, never both.
- **S4.** The app asks `/stats?playing=false` every 30 s while paused (`transcode.HLS_IDLE_SECONDS` is 75).
- **S5.** A track still being read goes to the app one window per message (`add`), which the app merges and dedupes
  (`mergeCues`, capped at 20,000 cues); a whole track replaces them; a seek asks at once.
- **S6.** A touch in the app's player resets `state.unattended`; the credits (`/credits`, once) give the end card's
  point (Next shows from there), its 15 s countdown and the watched mark (the app's `watchPoint`, the web player's rule,
  its floor read from app.js in the test).
- **N1** holds already: react-native-webview gives `onMessage` the posting frame's own URL
  (`message.frameInfo.request.URL`), so a trailer frame fails the page check (a guard test pins it). **N2:**
  `CLEARSTREAM_APP_PLAYER` (above). **N3:** no save before the first frame. **N4:** a failed save goes again at the
  next tick. **N5:** a `/stats` 404 hands the film back to the page. **N6:** `errorWords` strips addresses and tokens.
  **N7** doesn't hold: openPlayer's first line already routes outside artwork through `/api/entertainment/art` (a
  guard test pins it).

**The server's switch for the app's player:** `CLEARSTREAM_APP_PLAYER` (`app/config.py`, on by default). Off, every
identity answer says `app_player: false`, app.js hands no film to the app and greedy comes back for build 6; nothing
in the app needs to change.

### The merge desk's re-check of round 2 (on ac1a4b83): fixed on the desk's carrier

Round 2 holds:
- All of round 1's S1–S6 hold, and N2–N7 are done or partly done.
- **The kill switch covers every way into playback:** `config.app_player` goes into every identity answer, then to
  `setIdentity`, then to `handOff`. Production's `.env` doesn't set it, so it is on.
- **The app's server calls:** the origin is fixed per film, the paths are fixed, the ids are validated, and the
  cookie is the web view's own. `PUT /api/playback/{id}` and `DELETE /api/media/hls/{id}` need CSRF.
- **Tests:** `native_player.cjs` 15/15 (13 fail on 6eb18315 for real reasons), the harness 1,106/1,106, and mobile
  57/57.

Fixed by the desk:
- **B1. CI would go red.** `mobile/test/player.test.ts` read `app/static/app.js` (`UP_NEXT_FLOOR`), outside the
  mobile suite's globs, and `test_ci_testmap` refuses that: an app.js change mustn't run the mobile suite. The floor
  is now compared in `tests/native_player.cjs`, which reads app.js already.
- **S1. A save could land in the wrong account after a switch mid-film.** Sign-in and sign-out don't reload the page.
  The app's next save then carried B's cookie with A's CSRF token and got a 403, which handed the save to the page,
  and the page saved A's position with B's token into **B's Continue watching**. A `/stats` 404 (another account's
  session) reopened A's film in the web player **as B**.
  - native.js now remembers the account at hand-off. If it changes, the page stops the app's player and never saves,
    reopens or follows the film.
  - No app build is needed: the page side catches both paths.
  - Test: `#418 re-check S1` (fails on ac1a4b83: the page saved).
- **S2. A late `taken` meant two players.** If the app took the film after the 3 s watchdog had opened the web
  player, the `stop` could be dropped and both played. A `taken` after the hand-back is now answered with `stop`.
  - Test: `#418 re-check S2`.
- native.js is 3,109 B served and 2,918 B Brotli. Its budget gets the usual measured-plus-50-B entry, owed to the lean
  row.

Left as notes:
- **N-a:** a page left loaded keeps the kill switch's old value until it reloads or someone signs in again. Reload the
  app after flipping `CLEARSTREAM_APP_PLAYER`.
- **N-b:** a Close before the app's sign-in check answers leaves the session to the idle reaper.
- **N-c:** a `/stats` 404 from another screen's take-over counts as a native failure and pins the file to the web
  player.
- **N-d:** `toPage(t)` can save the refused save's older position.
- **N-e:** the native player saves nothing on unmount, for example when switching servers from Picture in Picture.
- **N-f:** in page mode, the paused keepalive isn't sent.
