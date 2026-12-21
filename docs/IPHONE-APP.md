# The iPhone app and the server

The iPhone app (`mobile/`, its own [README](../mobile/README.md)) is a native shell around this server's website. Until
day 31 it opened two addresses written into its code, the owner's. Now it opens whatever Clearstream its owner
connects it to. This page covers the server's side of that: what the app asks before it saves an address, and how
Settings hands a phone the address. The app's side is in the mobile README, "Connect the app to your server".

## iPhone app polish (day 31)

The owner, after using the installed app next to the phone browser: it "sucks compared to even the web browser on phone,
it just looks so much less polished"; the whole page, header included, could be pulled down to show an empty grainy
area; the bottom bar was "glued to the bottom instead of our floating bar on mobile web"; and "we can use liquid glass
now for our bottom bar". Then: the native player "is gross and bulky unless we can hide it entirely". Branch
`t3/iphone-app-polish`, app version 1.0.3.

### Why the app drifted: the page was restyled by the app

`mobile/src/presentation.ts` (written 2026-11-15) inserted CSS rules into the site's stylesheet, and the bridge set more
styles inline. They were tuned against the day-28 site and never re-synced with the day 29-30 mobile redesign, so every
website change since then was overridden by an older opinion. Proven in WebKit: with those rules and overrides removed,
the app's page equals the web's at 320, 390 and 430 px. **The page is now the site's own UI, untouched** ("No
presentation overrides" below).

### Difference list (app before vs mobile web, screen by screen)

| Where | Difference in the app | Now |
|---|---|---|
| Home hero | Boxed and inset with rounded corners; an isolated stacking context washed out the chips; the 40 px glow was clipped and noisy | Fixed: the web's full-bleed hero |
| Header | Different height, wordmark rewritten (`.brand-name`), download icon hidden | Fixed: the web's header |
| Shelves and cards | Different type sizes and spacing | Fixed |
| Movies / TV | Different spacing; the Movies/TV toggle (`#browse-kind`) hidden and replaced by a native segment | Fixed: the web's toggle; no native segment |
| Account menu | Restyled; Downloads and status hidden | Fixed: all of the web's items, plus **Servers** (the old ⇄ button's job) before Sign out |
| Settings | Different spacing | Fixed |
| Bottom bar | Flat, edge to edge, glued to the bottom; different tabs, order and icons (Browse); a sixth ⇄ icon | Fixed: the web's floating bar (below) |
| Top | A native modal header duplicating the web's | Fixed: removed; the status bar inset is native, nothing else |
| Page bottom room | `--tabbar-h` forced to 0 | Fixed: the site's own room, plus the phone's home-indicator inset |
| Pull down | The whole page rubber-banded | Fixed ("Overscroll") |
| Title sheet | Essentially the same | Kept (nothing to fix) |

### No presentation overrides (the check that catches the next drift)

- The bridge (`src/bridge.ts`) hides only the web's own `#tabbar` (the app draws it natively), adds the Servers item,
  reports state, and sets `--tabbar-h` to the site's own value plus the phone's missing bottom inset (WKWebView may not
  report `env(safe-area-inset-bottom)` for a page that runs under the bar; the bridge probes it and adds only what is
  missing). No rule is inserted, nothing is restyled.
- **`test/webkit_parity.py`** (by hand: Python Playwright and WebKit, not in CI which has neither) renders the real site in
  WebKit, once as it runs in the app's WebView without our bridge and once with it, under the site's strict CSP, and
  fails on any layout or computed-style difference on Home, Movies, My List and the account menu at 320, 390 and 430.
  It replaced `csp_layout.py` and `visual_fixture.py`, whose assertions encoded the old overrides.
- **`test/dock.test.ts`** (in CI) reads the site's own `index.html`, `styles.css` and `base.css` and fails if the app's
  tabs, icons, order, labels or any dock measurement drift from them, if `presentation.ts`, `insertRule`, a `<style` or a
  native header/segment comes back, or if the shell's overscroll settings change.

### Glass top bar (default off)

Day 34. On phones in portrait the web's top bar is glass over the hero art (docs/UI.md "Day 34: the glass top bar"). The app
shows it with the page, but the shell's `SafeAreaView` pads the top with a native solid band, so the art stops under it. A
build with `EXPO_PUBLIC_GLASS_TOPBAR=1` drops the `"top"` edge and the bridge tells the page the inset
(`window.__clearView.top(n)` sets `--app-safe-top`, which the web's bar pads itself by). Flag off (the default, and every build
so far): the shell is as it was (native top band), but the page inside it still draws the new tint-gradient bar and Home's
collapsing chips, because the app wraps the web: the hero art stops at the band and the bar sits under it, not over the art.
The flag also applies only to a portrait phone (width under 768, taller than wide); on an iPad or in landscape the web keeps
its solid bar, so the shell keeps the native band there too. **Not seen on a phone**: there was no Mac or simulator, so it is checked in jsdom
(`test/navigation.test.ts`: off sets nothing, a bad value clears it) and `tsc`, and by `test/dock.test.ts`'s edges guard. To
try it: build with the flag, open Home, scroll; the status bar's clock and battery sit over the glass, light text on the
bar's dark gradient. The app's WKWebView is the one place the real blur is drawn (the web gates it to iOS/WebKit with
`@supports (-webkit-touch-callout: none)`, over the bar strip only), so check that the bar frosts once the page scrolls.

### Overscroll

Cause: the WebView had no `bounces={false}`, so WKWebView rubber-banded and the `position: fixed` header rode the
bounce. Now `bounces={false}` and `overScrollMode="never"`: the page, header and bar never move off the edges and the
backdrop never shows. **Pull to refresh is not added**: it needs the bounce back (`pullToRefreshEnabled` forces it on),
which is the complaint. Reload stays in the error screen. One surface colour (`BG = #0a0a0c`, the site's `--bg`) sits under
the status bar, behind the page and on the error screen.

### The floating bottom bar, in Liquid Glass

`src/tabs.ts` (the site's tabs and measurements as data, tested against the site) and `src/TabBar.tsx`. Shape, position,
tabs and behaviour are the web's: inset 12 px from the sides and 12 px above the safe area, 60 px high, radius 30; Home,
Movies, TV Shows, My List, Library; one pill glides under the selected tab (250 ms) and fades on pages with no tab; it
fades out for dialogs, the account menu, the player, the keyboard and the error screen, and above 767 px the site's
header nav shows instead. Tabs are accessibility tabs with labels and selected state, 44 pt minimum.

- **iOS 26 and up:** the real material, `GlassView` from `expo-glass-effect` (`glassEffectStyle="regular"`,
  `colorScheme="dark"`), no fill of our own. Inactive tabs use the site's `--text-2` rather than `--text-3`: the fainter
  grey is hard to read over a bright poster seen through glass (a recorded legibility decision).
- **Before iOS 26, and Android:** the web's own solid dock (`rgb(26 26 30 / .95)`, its border and shadow).
- **Reduce Transparency or Increase Contrast on:** an opaque `#1a1a1e` dock; Increase Contrast also gets a stronger edge
  and brighter inactive tabs. Both are watched live (`AccessibilityInfo`).
- **Header: kept as the web's solid bar (decision).** Glass behind a title that scrolls under it would reduce its
  legibility, the owner asked only for the bottom bar, and the header is the website's.
- **Servers when signed out (the merge desk's review of #424, B1).** Signed out, the site's header (and so its account
  menu) is hidden and the dock needs a signed-in page, so Servers would be unreachable: someone who switched to a second
  server they can't sign in to would be stranded. A small native pill (`ServersPill`, the dock's own material, plug icon
  and the item's words, at the dock's place) shows exactly then, once the site's sign-in or first-run form is on show (not while
  the session check runs, so a signed-in phone never sees it flash on a cold start; the bridge reports `signIn`), and steps aside for the keyboard, the player, the error
  screen (which has its own Servers button) and loading. `test/dock.test.ts` ("guard: a signed-out person always has a
  way to Servers") fails if signed-out people lose a way to it. In WebKit the signed-out form's lowest control ends at 450, 500 and 588 pt of a 568, 667
  and 844 pt tall screen (320, 375 and 390 wide), above the pill's top at about 90 pt from the bottom on a notched phone;
  the pill's real look over it is for the owner's TestFlight to confirm.
- **The account menu's Servers label follows the saved servers (N1)** without a reload (`__clearView.servers`, called when
  the badge changes), not only when a page loads.
- `UIDesignRequiresCompatibility` is not set (it would opt the whole app out of Liquid Glass); `dock.test.ts` guards that.

### The player: the website's own, and why not a native one (decision A)

**What the owner hit (builds 6-7, from the owner's two screenshots, described generically).** Apple's controls (a pill with exit
fullscreen, Picture in Picture and AirPlay at the top left, volume at the top right, a centre play with 10 s skips, a
scrubber with times and a menu) drew **under the app's own overlay** (a back chevron, the title and episode label, a
subtitles button) in the same corners: two control layers at once, with the icons colliding. Causes in
`NativePlayer.tsx`: `nativeControls` always on; our 4 s chrome timer independent of Apple's own auto-hide; the overlay
ignored landscape safe areas (`edges=[]`, `left: 16`) so the dark circle buttons sat against the screen edge and, over
the pillarbox bars, vanished (they looked clipped); and no scrim under the title.

**Options.** (A) The web player everywhere. (B) The native engine with Apple's controls fully disabled and the web
player's design redrawn natively.

**Decision: A.** B means rebuilding the web player's whole chrome natively (scrubber, skips, speed, audio and subtitle
menus, up next, credits) and keeping it identical to a website that changes every day; `expo-video` has no AirPlay route
picker with `nativeControls` off, so B loses a feature the web player has; and B cannot be verified without a device,
while the chrome being 100% ours is true of A by construction. So the app no longer has a native player:
`expo-video`, its config plugin and `NativePlayer.tsx`, `player.ts`, `server.ts` and their tests are gone, and the
bridge no longer defines `__clearView.play`, so the site never hands a film over (`app.js` falls back to its own
player with greedy warm-ups on, as in builds 4-5). The web player keeps Picture in Picture and AirPlay through its own
buttons, and sound with the app out of sight comes from `UIBackgroundModes: audio` and `AUDIO_MODE`. The player screen
keeps the landscape lock, with the status bar hidden and no safe-area padding of ours.

**The named check: "two control layers at once".** Before: two layers (above). After: one, the site's, by construction:
no `VideoView`, `nativeControls` or `expo-video` anywhere in the app, enforced by `test/dock.test.ts` ("guard: the app
has no native player"). Not verified here: a real film in the web player inside the app (no iPhone, no film in the
fixture; a landscape render of the player frame with no film proves nothing).

### Verified here, and what only the owner's TestFlight can confirm

Verified: `npm test` (42 of 42), `tsc --noEmit`, `expo install --check`, `expo-doctor` (20 of 20), the iOS export bundles,
and `test/webkit_parity.py` at 320, 390 and 430 px (WebKit on Linux, the engine of WKWebView). Before/after montages
(app before, app after, website) of Home, Home scrolled, Movies, the account menu and a 430 px Home; the "after" ones show
the web's own dock as a stand-in, because Liquid Glass cannot render in WebKit-Linux. No Mac or simulator was available.

Only the owner's phone can confirm: the real Liquid Glass look and its legibility over posters; WKWebView's
`env(safe-area-inset-bottom)` (the bridge's probe is the safeguard); that the grainy banding is gone (not reproducible
on WebKit-Linux; plausibly the clipped 40 px glow inside the old isolated rounded hero, which no longer exists); that
rubber-banding is gone; and in the web player, Picture in Picture, AirPlay, the lock screen and sound out of sight.

### Shipping the native glass controls

Static 1.0.5 shares the dock's Liquid Glass and accessibility policy with connection, QR, server and
recovery controls. The server's player remains in the WebView. The optional glass header still needs
hardware verification. Use the [staged release instructions](../mobile/README.md#static-105--build-12)
to retain external-display support. The dock first shipped in 1.0.3 with `expo-glass-effect` and
`react-native-svg`, removing `expo-video`. Each app version has its own update runtime.

**The server switch and the page's hand-off are gone (day 32, lean).** `app_player` (the setting and the identity
answer's field), `handOff` and `native.js` are deleted: 1.0.3's bridge (`mobile/src/bridge.ts`) has no `play`, so none of
it could run, and `tests/test_d32_app_player.py` and `tests/native_player.cjs` went with it. `CLEARSTREAM_APP_PLAYER` in a
compose file is ignored (the settings read ignores unknown variables), so the desk can delete the line any time.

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

> **Superseded on day 31 by "The player" above: the app no longer has a native player, and on day 32 the page's side
> was deleted** (`handOff`, `native.js`, the `app_player` switch; FRONTEND-PERFORMANCE.md "Day 32: lean"). This section,
> and the review rounds after it, are kept as history: the file names and line numbers below point at code that is gone.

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
  the server's switch (deleted on day 32). **N3:** no save before the first frame. **N4:** a failed save goes again at the
  next tick. **N5:** a `/stats` 404 hands the film back to the page. **N6:** `errorWords` strips addresses and tokens.
  **N7** doesn't hold: openPlayer's first line already routes outside artwork through `/api/entertainment/art` (a
  guard test pins it).

**The server's switch for the app's player (history; deleted on day 32):** it was `CLEARSTREAM_APP_PLAYER`
(`app/config.py`), on until day 31, off by default after. There is no switch now: the page never hands a film to the app.

### The merge desk's re-check of round 2 (on ac1a4b83): fixed on the desk's carrier

Round 2 holds:
- All of round 1's S1–S6 hold, and N2–N7 are done or partly done.
- **The kill switch covered every way into playback** (deleted on day 32, with `handOff`): `config.app_player` went into
  every identity answer, then to `setIdentity`, then to `handOff`.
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
- **N-a** (moot since day 32, the switch is gone): a page left loaded kept the kill switch's old value until it reloaded.
- **N-b:** a Close before the app's sign-in check answers leaves the session to the idle reaper.
- **N-c:** a `/stats` 404 from another screen's take-over counts as a native failure and pins the file to the web
  player.
- **N-d:** `toPage(t)` can save the refused save's older position.
- **N-e:** the native player saves nothing on unmount, for example when switching servers from Picture in Picture.
- **N-f:** in page mode, the paused keepalive isn't sent.

## Day 32: remembered accounts in the app's page

The web page's account sheet now keeps several accounts signed in on one device (SECURITY.md "Day 32: remembered
accounts"). The app needs nothing of its own: the page is the same, and the two cookies it uses (the active session and
the `__Host-cs_accounts` container, both `HttpOnly`, `Secure`, `Path=/`) are ordinary cookies of the server's host in
the web view's cookie store, exactly as the session cookie always was. A tap on a tile is one `POST /api/auth/switch`;
the page does not reload, and goes through the same `showAuth(); setIdentity(); enterApp()` path as a sign-in (the
native hand-off S1 was about is deleted). **Still to try on a real phone:** that the container cookie survives the web view being killed and relaunched (the session cookie
does; the container has the same `Max-Age` rule). Each saved server (the Servers sheet) has its own cookies, so its own
remembered accounts.

## Ungraceful close & reopen lifecycle (Slice 4)

To recover cleanly from iOS WKWebView Jetsam kills, background audio interruptions, and transient Tailscale/cellular
wake drops without dropping the user onto a false error screen or leaving landscape locked on Home (`P0-1`, `P0-2`,
`P1-2`, `P2-1`, `P2-2`):

- **Crash-loop-bounded silent recovery (`App.tsx`, `src/navigation.ts`):** `onContentProcessDidTerminate` and
  `onRenderProcessGone` no longer jump straight to `"Can’t reach <server>"`. Instead, the shell resets `page` to
  `INITIAL` immediately and recovers silently (remounting a clean `WebView` at the last trusted in-origin URL via
  `recoveryUrl`, falling back to `origin + "/#/home"`), bounded by `recordRecoveryAttempt` (at most 3 automatic
  recoveries within 30 s; a 4th crash in the window falls back cleanly to the error screen so a crash loop never spins).
  If termination fires while backgrounded (`appState !== "active"`), the shell sets `pendingRecover` and defers the
  reload until `AppState` returns to `"active"`.
- **Auth & privacy hygiene on `lastTrustedUrl` (`src/navigation.ts`, `App.tsx`):** `nextLastTrustedUrl` and
  `nextLastTrustedUrlFromNav` reset `lastTrustedUrl` back to `origin + "/#/home"` on sign-out (`!authenticated` or
  `signIn`), account switch / empty hash (`""`, `"#"`, `"#/"`), or any `#/setup` / `token=` hash, and never cache hashes
  while signed out or on sign-in/setup. One account's private route or a setup token can never leak into another account
  or survive crash recovery.
- **Stale `page` state & orientation unlock (`App.tsx`):** `page` is reset to `INITIAL` on process termination, manual
  retry/recovery, top-level `onLoadStart` (ignoring trailer subframes), `onError`, and `onHttpError`, so a killed,
  errored, or reloading WebView never re-locks `ScreenOrientation.LANDSCAPE` or hides native chrome on Home. An unmount
  cleanup on `Shell` always calls `ScreenOrientation.unlockAsync()` so switching or removing servers can never leave
  landscape stuck.
- **`AppState` lifecycle & audio session restoration (`App.tsx`, `src/bridge.ts`):**
  - `clearstream:app-suspend` and `clearstream:app-resume` are shell-emitted CustomEvent hooks for the upcoming web slices
    (Slices 2+3).
  - On `active → inactive / background`: clears any pending heartbeat timer and injects `window.__clearView?.onSuspend?.()`
    (origin- and path-guarded), dispatching `clearstream:app-suspend` on `window` so web listeners can synchronously flush
    last-screen state and progress checkpoints before iOS freezes the WebView. Because iOS also fires `active → inactive`
    for transient overlays (Control Center, Face ID, AirPlay picker), web listeners on `clearstream:app-suspend` should
    flush state safely without parking or tearing down active playback (which belongs on `visibilitychange`/`pagehide` or
    true backgrounding).
  - On `inactive / background → active`: re-applies `setAudioModeAsync(AUDIO_MODE)` so phone calls, Siri, or other audio
    apps never leave playback muted; immediately runs a deferred `pendingRecover` reload if Jetsam fired while
    backgrounded; auto-retries a transient `error` screen once cleanly (e.g. Tailscale waking up); and for a live page,
    injects `window.__clearView?.onResume?.()` (dispatching `clearstream:app-resume` on `window`). Only after a real
    background return (`background → [inactive →] active`, tracked via `wasBackgrounded`, never on transient
    `active → inactive → active` overlays) and only on the root app document or `about:blank` (`canWatchdogPing`), the
    shell arms a 2 s ping/pong heartbeat (`window.__clearView?.ping(id)` → `{ type: "pong", id }`, verified by
    `parsePong` against `trustedPage`) that recovers a silently blank/frozen WebView under the same 3-in-30 s crash-loop
    bound.
- **Deployment note:** Pure JS/TS changes inside `mobile/` with no new native modules — eligible for EAS OTA updates on
  `1.0.3` and future TestFlight builds. No presentation overrides or `<style>` injections were added (`dock.test.ts` and
  `test/webkit_parity.py` remain untouched in layout/style parity).

## iPhone review against mobile web, 2026-12-13

Ranked by impact on the family. File and line references below are relative to
`clearstream-nas/` at `9b59f001`, before the fixes. This is a source and desktop
fixture review. No family session or production service was used.

1. **A slow sign-in could strand the viewer or accept a tab tap too early.**
   The website deliberately paints a remembered Home with an inert header and
   dock until the account is confirmed (`app/static/app.js:16965–16969,17023`).
   The shell treated a visible header as signed in (`mobile/src/bridge.ts:34,124`).
   A failed session check with a working HTML response shows Try again
   (`app/static/app.js:17190–17209`), bypassing the native error screen. Neither
   the inert account menu nor the sign-in-only pill could open Servers
   (`mobile/src/tabs.ts:112–127`). **Fixed here.** Observe inert changes,
   reject queued navigation during the snapshot and offer Servers during the
   connection notice. Keep it below Try again on phones and above it on wide
   screens, where the website reserves no dock space.
2. **Cancel could switch servers later.** Add a server discarded the running
   page before the viewer chose anything (`mobile/App.tsx:585–594,614–617`).
   Cancel left a pending hello free to call onConnected
   (`mobile/src/ConnectScreen.tsx:54–63,125–132`). Removing the last server
   left the sheet open in state and a saved empty list fell back to presets
   at restart (`mobile/App.tsx:613`, `mobile/src/servers.ts:72–92`).
3. **Search and Link a TV lit up Home.** The web sets aria-current only on a
   matching destination (`app/static/app.js:1111–1124,1379`). The shell fell
   back to Home for both (`mobile/src/navigation.ts:18–28`,
   `mobile/src/bridge.ts:14`). **Fixed here.** Both routes now leave the
   selection empty, including the short TV link form. Search, Get & play,
   media and progress still belong to the website.
4. **Cold launch could look stuck for 25 seconds.** The splash hid the loading
   indicator until load end, failure or timeout (`mobile/App.tsx:349–361,511–516`).
   The web's own connection message only helps once the page runs.
5. **Release gate.** `mobile/app.json` selects 1.0.5 by app version. The
   [build 11 receipt](../mobile/README.md#app-review-builds-carry-no-presets)
   records 1.0.4 from the separate HDMI change at `1298d22d`. Confirm that
   source and runtime before any update to builds 10 or 11. Do not bump the
   version alone. Keep the preset-free review channel separate
   (`mobile/eas.json:15–22`), and repeat the [demo](APP-STORE-DEMO.md)
   and bundle checks on any binary intended for review.

The floating dock and bounce guards are already present
(`mobile/src/tabs.ts:75–89`, `mobile/App.tsx:502–508`). The solid status band
is still the default (`mobile/App.tsx:94–96,135–137`). Verify the opt-in glass
header on hardware before changing that default. The WebView enables inline
playback, PiP and AirPlay (`mobile/App.tsx:494–498`). The shell sends suspend
and resume events and bounds crash recovery (`mobile/App.tsx:206–253,273–321`).
On an actual phone check cold launch, remembered accounts, scroll past both
edges, search → Get & play, lock and resume, PiP, AirPlay, then continue the
same title on another screen. Linux WebKit cannot certify those device behaviors.

From `mobile/`, run `npm ci`, `npm test`, `npm run typecheck`, then
`SBX_BROWSER_MAX=1 python3 test/webkit_session.py` with desktop Playwright
and WebKit. The test serves local assets, simulates a failed session check,
hit-tests Try again, taps it and checks Search against the bridge and web dock.
Run `test/webkit_parity.py` separately for the existing layout comparison.

Validation on this change: the three new navigation tests failed against
`9b59f001`. All 56 mobile tests, TypeScript, Ruff and the 17 selected Python
3.12 privacy and iPhone helper checks passed. The retry-to-Search render passed
at 320, 390 and 844 px with no console errors.
