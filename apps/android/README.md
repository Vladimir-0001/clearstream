# Clearstream for Android (phones, tablets, Android TV / Google TV, Fire TV)

Native Kotlin app for the Clearstream server: one APK with a phone launcher entry and an Android TV
(`LEANBACK_LAUNCHER`) entry with a banner. It signs in, browses the library (home rows, search, title pages
with seasons and episodes), plays library files through the server's full-timeline VOD HLS session with a
**greedy cache** that downloads the whole film to the device in order, saves and resumes progress, and plays
the next episode. Since day 23 its search also finds titles not on the NAS, and Get & play fetches and plays them
([Day 23](#day-23-get--play-from-search)).

**Since day 26 the Android TV entry is the web TV app** (the server's `/tv/`, as on the Samsung) in a full-screen
WebView shell; the native UI below is the phone's. See [Day 26](#day-26-the-tv-app-is-the-web-tv-app).

Status (2026-11-16): first version, verified in a phone emulator (Android 15) and an Android TV emulator
(Android 11, 1080p) against a local Clearstream server. Not yet tried on a physical device or over Tailscale.

- [Install it on your phone or TV (free)](#install-on-a-real-device-free)
- [Build](#build) · [Signed release](#signed-release) · [Tests](#tests) · [Emulator runs](#emulator-runs)
- [How it works](#how-it-works) · [Scorecard](#scorecard-jellyfin--5) · [Validation](#validation-2026-11-16)
- [Limitations and next steps](#limitations-and-next-steps) · [Server requests](#server-requests)

## Install on a real device (free)

The APK is not in Git. A signed release build is kept on nas at
`~/.cache/clearstream-apps/android/artifacts/clearstream-android-0.1.0.apk`
(package `com.clearstream.android`, version 0.1.0, signing certificate SHA-256
`70a75a01a021f123f3f1ee363b6c3cc3a7ff1d198d5f09fd1d9ba76bbcd9e66f`). Rebuild it with [Signed release](#signed-release).

**Android phone or tablet**
1. Get the APK onto the phone: Taildrop (`tailscale file cp clearstream-android-0.1.0.apk <phone>:`), or
   USB with `adb install clearstream-android-0.1.0.apk`, or any file share you already use.
2. Open the file. Android asks to allow installs from that app (Files, Chrome…): allow it once, install.
3. Open Clearstream, type the same server address you use for the web app (for example
   `nas.example.ts.net:8450`; `https://` is tried first, then `http://`), your username and
   password. Tailscale must be on. You stay signed in: the app signs in again by itself when the server's
   12-hour session ends.

**Google TV / Android TV**
- Easiest: install the free **Downloader** app (by AFTVnews) from the Play Store, point it at a URL where the
  APK is reachable from the TV (for example a Taildrop'd copy on a NAS share, or a temporary file server on
  your tailnet), and install. Allow "Install unknown apps" for Downloader when asked.
- Or with a computer on the same network: on the TV enable Developer options (Settings → System → About →
  press "Android TV OS build" 7 times) → USB/Network debugging, then
  `adb connect <tv-ip>:5555` and `adb install clearstream-android-0.1.0.apk`.
- Signing in on a TV: the sign-in screen shows an address like `http://192.168.1.23:8732/ab3k9x`. Open it on
  a phone on the same Wi-Fi and type the server, username and password there (the phone's keyboard instead of
  the remote). The remote form works too.

**Fire TV (Stick / Cube)**
- Settings → My Fire TV → Developer options → "Install unknown apps" → allow **Downloader** (from the Amazon
  Appstore), then download the APK URL in Downloader and install. Or enable ADB debugging and use
  `adb connect <firetv-ip>:5555` + `adb install` as above. (If Developer options are hidden: My Fire TV → About
  → click the device name 7 times.)
- Fire TV needs Tailscale too (Tailscale is in the Amazon Appstore) to reach the server.

Updating: install a newer APK over the old one. It must be signed with the same key (see below), otherwise
Android refuses and you would have to uninstall first (losing the downloaded video and the sign-in).

## Build

Requirements: JDK 17+ (21 used), Android SDK with `platforms;android-35` and `build-tools;36.0.0`
(`~/Android/Sdk` here). The Gradle wrapper downloads Gradle 8.11.1.

```sh
cd clearstream-nas/apps/android
echo "sdk.dir=$HOME/Android/Sdk" > local.properties          # not committed
export GRADLE_USER_HOME=$HOME/.cache/clearstream-apps/android/gradle-home   # keep caches out of the repo
nice -n 19 ionice -c3 ./gradlew testDebugUnitTest assembleDebug        # app/build/outputs/apk/debug/app-debug.apk
nice -n 19 ionice -c3 ./gradlew assembleRelease                         # signed when the keystore exists
./gradlew --stop                                                        # do not leave daemons on the server
```

The debug build installs beside the release build (`com.clearstream.android.debug`).

Versions are pinned to a known-good set: AGP 8.7.3, Kotlin 2.1.0, Compose BOM 2024.12.01, Media3 1.5.1,
OkHttp 4.12, Coil 2.7, minSdk 24, target/compile 35. Newer releases exist (Media3 1.11, AGP 9.x); moving up is
a separate, tested step.

## Signed release

The release key was generated locally and lives **outside the repository** on nas:

| File | Purpose |
| --- | --- |
| `~/.config/clearstream-apps/android/clearstream-release.jks` | RSA 4096 key, alias `clearstream`, valid 10,000 days (mode 600) |
| `~/.config/clearstream-apps/android/keystore.properties` | `storeFile`, `storePassword`, `keyAlias`, `keyPassword` (mode 600) |

`app/build.gradle.kts` reads that properties file (or the path in `CLEARSTREAM_SIGNING`); without it the
release build is unsigned. Never commit either file (`.gitignore` blocks `*.jks`, `*.keystore`,
`keystore.properties`). **Back both files up privately**: every future update must be signed with this key.

To recreate on another machine (new key = existing installs must be uninstalled once):

```sh
keytool -genkeypair -keystore ~/.config/clearstream-apps/android/clearstream-release.jks -alias clearstream \
  -keyalg RSA -keysize 4096 -validity 10000 -dname "CN=Clearstream Android, O=Clearstream"
# then write keystore.properties with the four keys above, chmod 600 both
```

## Tests

`./gradlew testDebugUnitTest` runs 98 JVM unit tests (no device needed; the day-10 Android fixes added 8: saves go one
at a time with the time they were seen, so a frozen server's held saves end on the newest point, and a quiet renewal
that stopped another screen says so (`player/Day10SavesTest`), the title page shows this device's point at once after
Back with its waits bounded, and the TV's menus start on the checked item (`ui/Day10TitleTest`), PLAY-NOW.md "Day 10:
Android fixes"; the day-10 apps team added 10: the session parked as the app
leaves with the film paused and the leave's words (`player/Day10LeaveTest`, the held feed in `greedy/GreedyFeedTest`),
the sign-in named "Clearstream app on Android" and the park request (`api/Day10ApiTest`), and the search finding a
library title under another name (`ui/SearchHitsTest`), PLAY-NOW.md "Day 10: apps"; the day-9 Android fixes added 8: an open menu
keeps the player's controls up (`ui/ControlsHideTest`), a heartbeat's plain 404 renews the session
(`player/Day9AndroidTest`, `api/Day9AndroidApiTest`), progress the server didn't get is kept and sent later, and the
title page shows Resume after watching (`ui/TitleRefreshTest`), PLAY-NOW.md "Day 9: Android fixes"; the day-9 review fixes added 1 in
`player/AudioCarryTest`: a file played directly plays its own default track and says so, PLAY-NOW.md "Day 9 review
fixes (apps)"; the day-9 follow-up added 3 in
`player/AudioCarryTest`: the soundtrack chosen in one episode goes on to the next by its language, PLAY-NOW.md "Day 9
follow-up: apps"; day 9 added 4: Try again after a refused
first start resumes at the refused load's point (`player/RetryTest`), and `next: null` hides the catalog's guess
(`player/ServerNextTest`), PLAY-NOW.md "Day 9: apps"; day 4 added 3 for the server's day-3 signals, see
[PLAY-NOW.md](../../docs/PLAY-NOW.md) "Apps and day-3 signals"; day 6 added 9 for the encoder's stop and the sound note,
`player/EncoderStopTest` among them, PLAY-NOW.md "Day 6", and 2 in `player/PauseKeptTest`: a reload keeps the
viewer's pause, PLAY-NOW.md "Day 6: a paused film stays paused after a restart"; day 7 added 4: a refused session
renewal is the plain card, the damage card's report, its POST, and `player/SpinnerTest`, PLAY-NOW.md "Day 7: apps", and
2 in its review fixes; day 8 added 11: "Play here instead" (`player/ScreensCardTest`, `api/Day8ApiTest`), the start
report, sign-in's disk 503 (`ui/SignInErrorTest`) and the server's next episode (`player/ServerNextTest`), PLAY-NOW.md
"Day 8: apps", and 6 in its review fixes: the take-back's start point and an ended sign-in (`player/ScreensCardTest`),
a stale CSRF token refreshed for the same sign-in (`api/Day8ReviewApiTest`), PLAY-NOW.md "Day 8 review fixes (apps)"). Offline on the desktop: `ANDROID_HOME=~/Android/Sdk
GRADLE_USER_HOME=~/.cache/clearstream-apps/android/gradle-home ./gradlew --offline testDebugUnitTest`:

- `greedy/VodPlanTest`: playlist parsing with per-fragment init sections and token URLs; the plan hash
  matches the web player's `greedyName` for the same playlist (`8i85tk`); cache keys ignore session and
  token but change with plan, audio track, HEVC/force and file mtime; fragment URL parsing; time ranges;
  whole-film LRU eviction plan.
- `greedy/GreedyFeedTest`: downloads every fragment in order, one request at a time, into storage; reopening
  serves stored fragments with zero network requests; a seek drops the prefetch and fetches the target next,
  then continues in order; 503 + Retry-After and dropped connections are retried; a 404 (session ended) pauses
  the feed without failing the player, a new session with a different plan is refused and one with the same
  plan resumes it; a cancelled player load gives up its place; older films are evicted first and with storage
  full only a short run ahead stays in memory and follows the playhead.
- `api/ApiClientTest` (MockWebServer): login keeps the cookie and sends `X-CSRF-Token` on writes; an expired
  session signs in again and retries once; `/hls` asks for `native_vod=true`, 503 carries Retry-After; library
  and Continue Watching JSON parse with unknown fields; unreachable server is status 0; address normalisation.
- `player/ContinuityTest`: resume window (5 s .. 95 %), next-episode choice (specials skipped, missing
  episodes not skipped over, across seasons), remaining-time clock, the independent-segments playlist tag.

## Emulator runs

AVDs (mine, not the `connecteam-*` ones): `clearstream-phone` (Pixel 6, Android 15 Play image) and
`clearstream-tv` (Android TV 1080p, `system-images;android-30;android-tv;x86`). Their data images were
wiped after testing to stay within the disk budget; the next boot recreates them.

```sh
nice -n 19 ionice -c3 ~/Android/Sdk/emulator/emulator -avd clearstream-tv -no-snapshot -no-boot-anim \
  -no-audio -gpu swiftshader_indirect -no-window &
adb reverse tcp:20012 tcp:20012          # the local test server, as http://127.0.0.1:20012 on the device
adb install -r app/build/outputs/apk/debug/app-debug.apk
adb logcat -s CSMetric CSFeed Clearstream   # timings: first_frame (with stage breakdown) and seek
```

Run one emulator at a time and shut it down when done. UI driving used the T3 device tools.

The local server (not production) ran from this worktree on `127.0.0.1:$(appdir port clearstream-android-test)`
(20012) with a throwaway admin password, qBittorrent pointed at a closed port, and synthetic media made with
ffmpeg: an 8-minute 720p H.264 + AC-3 film ("Night of the Living Dead (1968)") and two 2.5-minute episodes
("Larkspur S01E01/E02"), so catalog metadata and artwork resolve. Its script and data live in
`~/.cache/clearstream-apps/android/server/` (outside the repo).

## How it works

```
Title page ──prefetch──> /playback-info, /playback/{id}, /warm
Play ──> /media/{id}/hls?native_vod=true ──> playlist (full film, one fragment per ~6 s, each with its own init)
          │
          ├─ GreedyFeed (one thread): fragment i = init + media, fetched ONE AT A TIME, IN ORDER, from the first
          │  missing fragment at the playhead to the end, then back for gaps a seek skipped
          │      └─ SimpleCacheStore: Media3 SimpleCache (CacheDataSink/CacheDataSource), key = film key + index
          └─ ExoPlayer (HLS) ── GreedyDataSource: playlist from memory, every fragment via feed.get(i)
```

- **Only the feed talks to the encoder.** ExoPlayer never opens its own fragment connections: its
  `DataSource` asks the feed, which answers from memory, from storage, or by fetching that fragment next. A
  request far from the fragment in flight (a seek) aborts the prefetch, exactly as the web player does
  (docs/GREEDY-CACHE.md), so the server sees one in-order stream.
- **Film key** = media id + rounded mtime + session parameters (`a<audio>[h][f]`) + FNV-1a hash of the
  EXTINF durations (same hash as `greedyName` in app.js). The server cuts the same file the same way in every
  session, so stored fragments survive sessions, tokens, server restarts and app restarts.
- **Errors**: 503/502/504 wait for Retry-After (max 10 s); dropped connections back off 0.5 s → 2 s (8 s before day 23). A **404**
  means the session ended (deploy, idle reaper after a long pause): the feed pauses (the player only waits),
  the controller opens a new session at the current position and, if its plan hash matches, hands the new URLs
  to the same feed (`rebase`). Stored fragments keep playing meanwhile. After 2 minutes without a server the
  player shows "Can't reach your Clearstream server".
- **Space**: budget in Settings (default 8 GB on phones, 3 GB on TVs, 1-64 GB), never more than the disk can
  hold minus 512 MB. When a fragment would not fit, the least recently watched *other* films are removed whole.
  If the current film alone does not fit, the feed stops storing and keeps only a short run (~60 % of 96 MB)
  ahead in memory. "Clear downloaded video" empties it. The cache is in app-private storage (removed with
  the app; Android does not purge `filesDir`).
- **Independent fragments**: each server fragment starts on a keyframe with its own init section, but the
  playlist does not say so. The app adds `#EXT-X-INDEPENDENT-SEGMENTS` to the copy it gives ExoPlayer and uses
  `SeekParameters.CLOSEST_SYNC`, so starts and seeks land on a fragment start instead of decoding from the
  previous keyframe up to the exact point (first test: 4 fragments decoded before the first frame of a resume).
- **Start**: the title page prefetches playback-info and the saved position (and asks the NAS to warm the
  file), so Play only opens the session. ExoPlayer starts with 1 s buffered.
- **Fallbacks**: still-downloading files use the server's event HLS (no greedy cache, seeking limited to what
  has arrived); files the server cannot convert, and audio items, play directly from `/stream`. A 422 from
  `/hls` retries once with `force=true` (re-encode). HEVC is copied when the device has a hardware HEVC
  decoder (`hevc=true`), otherwise converted by the server.
- **Auth**: session cookie + `X-CSRF-Token`, cookies persisted. The password is kept encrypted with an
  AES-GCM key in the Android Keystore, so an expired session (401) signs in again silently ("sign in once").
- **Continuity**: progress `PUT /api/playback/{id}` every 10 s while playing and at once on pause, seek away,
  close and end (one save in flight at a time). Resume uses the server's position (5 s .. 95 %). Next episode:
  from the title page context or `/api/media/{id}/display`, then `/api/library/series/{tt}/episodes`; the next
  regular episode is offered only when it is in the library (a missing one is not skipped silently). In the
  last 20 s: "Watch Credits" / "Next Episode" with a filling countdown; autoplay at the end, stopping after 3
  episodes with no button press (same rules as the web player).
- **Phone**: Picture in Picture on leaving mid-film (auto-enter on Android 12+), background audio and
  lock-screen / notification controls through a Media3 `MediaSessionService`, landscape immersive player.
  A tap shows/hides controls (never pauses); double-tap left/right third skips 10 s; drag the bar to scrub.
- **TV**: 10-foot layout, top tabs, focus always visible (aqua ring + lift), first card focused on Home, Play
  focused on title pages. Player: OK = play/pause, ←/→ = 10 s (holding moves the marker in 10/30/60 s steps and
  seeks on release), ↑/↓ = controls, Back hides controls then closes; media keys work. Home leaves pauses.
  Android TV / Google TV "Continue watching" row via Watch Next programs (`clearstream://play/<id>` resumes).
  Sign in from a phone: a one-page form served by the TV on the home network at a random one-time path, only
  while the sign-in screen is open.
- **Look**: docs/BRAND.md colours (ink #0b0b0f, aqua→sky gradient), the wordmark and the C mark (launcher
  icon, adaptive icon, TV banner rendered from `app/static/brand/*.svg`). Errors are plain sentences with one
  next step. Library-health problems show on the title page and episode rows.

Code map (`app/src/main/java/com/clearstream/android/`): `greedy/` (VodPlan, GreedyFeed, FragmentStore,
SimpleCacheStore, GreedyDataSource), `api/` (ApiClient, Models), `player/` (PlaybackController,
PlaybackService, Continuity), `ui/` (screens), `tv/` (PhoneSignIn, WatchNext), `ClearstreamApp.kt` (settings,
credentials, cache), `MainActivity.kt` (navigation, PiP, deep links).

## Scorecard (Jellyfin = 5)

Compared with the Jellyfin Android app (web client in a wrapper with an ExoPlayer-based native player) and
Jellyfin for Android TV (Leanback + ExoPlayer). Jellyfin streams with a normal player buffer (about a minute
ahead), has Quick Connect codes and server discovery for sign-in, offline downloads of whole files as a
separate feature, trickplay thumbnails when the server generates them, Chromecast on phones, and
Android TV home-screen rows. Scores come from the emulator runs below; physical-device and over-Tailscale
behaviour is not yet measured.

| # | Area | Score | Evidence |
| --- | --- | --- | --- |
| 1 | Setup and sign-in | 6 | Address remembered, `https`→`http` tried automatically, signed in once and stayed signed in across relaunch and reinstall (`phone-03`); silent re-login after the 12 h session (`anExpiredSessionSignsInAgainAndRetriesOnce`). TV: sign in from a phone's browser, verified end to end (wrong password shows the error on the phone page; right one signs the TV in: `tv-01`, `tv-08`). Below Jellyfin: no server discovery. |
| 2 | Home and browsing | 6 | Continue watching (landscape, progress, time left), My List, Recently added, Films, Series with catalog artwork (`phone-02/03`, `tv-02`). TV focus ring always visible, first card focused on open (`tv-03`). No recommendation row yet. |
| 3 | Title page | 6.5 | Backdrop, year/runtime/rating/genres, overview, cast, Resume with time left + "From the beginning", My List, versions list, seasons tabs with episode status (ready / downloading / not aired / not in library) and per-episode progress (`phone-06`, `tv-04`), library-health warnings (Jellyfin has none). |
| 4 | Press-to-picture | 6.5 | Emulators, local server, host load average 35-77: cold film 2.12 s (TV), cold episode 3.26 s (phone), autoplayed episode 2.46 s, resume of a stored film 1.70 s (TV). Stage breakdown logged (`CSMetric first_frame`). Over Tailscale not measured yet. |
| 5 | Playback robustness | 6.5 | Server conversion, 503 waits, retries, `force` re-encode on 422. Server killed and restarted mid-film: the feed rebased onto a new session and playback continued (`session rebased` log). With the server stopped, the stored film kept playing and seeking (`tv-06`). Audio-track and text-subtitle menus exist but were not exercised (test media had one audio track and no subtitles). |
| 6 | Greedy cache | 9 | Whole film stored in order as fast as the server sends it ("Saving to this device · 86 %" about a minute into an 8-minute film despite a server restart, `tv-05`; whole episode stored while watching, `phone-08`), lighter band on the scrubber, survives app and server restarts, whole-film LRU under a budget, seeks in the stored part 0.23-0.54 s, keeps playing with the NAS down. Jellyfin: none. |
| 7 | Seeking and controls | 6 | ±10 s buttons, double-tap, drag/tap scrubbing with time preview, D-pad skips with hold acceleration, media keys, speed. No thumbnail preview while scrubbing (server has no trickplay images). |
| 8 | Continuity | 6.5 | Progress saved to the server (Continue watching showed "3:10 left" after a phone session, `phone-03`), resume on any device through the same API, next-episode card and autoplay verified (S1E1 → S1E2, `phone-07/08`), 3-episode autoplay limit, Watch Credits. |
| 9 | Platform integration | 5.5 | Phone: PiP verified (`phone-09`), background playback with a MediaStyle foreground notification and an active media session verified (`dumpsys`); headset/remote media keys. TV: launcher entry + banner verified (`LEANBACK_LAUNCHER` query), Watch Next "Continue watching" row implemented but **not verified** in the emulator. No Cast (Jellyfin has it). |
| 10 | Polish | 6.5 | Brand colours, wordmark, icon and banner; plain-word errors and empty states; immersive landscape player; no zoom artefacts (native); readable 10-foot sizes. Rough edges: system "Viewing full screen" hint on first play, default Media3 notification icon. |

**Overall: 6.6** (66 / 10), nothing below 5.

## Validation (2026-11-16)

- Unit tests: 24/24 pass (`./gradlew testDebugUnitTest`); 27/27 on day 4 (2026-11-21, `--offline`); 39/39 after
  the day-6 review fixes (PLAY-NOW.md "Day 6 review fixes (client)"); 43/43 on day 7 (PLAY-NOW.md "Day 7: apps"), 45/45
  after its review fixes; 56/56 on day 8 (PLAY-NOW.md "Day 8: apps"), 62/62 after its review fixes (PLAY-NOW.md "Day 8
  review fixes (apps)"); 66/66 on day 9 (PLAY-NOW.md "Day 9: apps"); 71/71 after the day-9 follow-up (3 of them
  `AudioCarryTest`, PLAY-NOW.md "Day 9 follow-up: apps"; 2 in `api/HostCookieTest`, the day's `__Host-` cookie work).
- Debug and release builds pass; the release APK is minified (R8) and signed with the key above
  (`apksigner verify`: `CN=Clearstream Android, O=Clearstream`). Release smoke test on the phone emulator: sign
  in (address without scheme), home rows, playback.
- Emulator measurements (`adb logcat -s CSMetric`), local server, host under heavy unrelated load:

  | Device | Case | Result |
  | --- | --- | --- |
  | Phone | First play ever (no prefetch, cold server) | 10.8 s |
  | Phone | Resume, before the independent-segments fix | 8.8 s (playlist at 1.4 s, then 4 fragments decoded) |
  | Phone | Cold episode after fixes (prefetch, independent fragments) | 3.26 s (session 0.73 s, playlist 0.83 s) |
  | Phone | Autoplayed next episode | 2.46 s |
  | Phone | Seek within stored part (×3) | 0.86 / 1.42 / 1.00 s |
  | TV | Cold film from the title page | 2.12 s (info prefetched: 1 ms, session 0.53 s, playlist 0.60 s) |
  | TV | Reopen a fully stored film (resume) | 1.70 s |
  | TV | D-pad seeks within stored part (×5) | 0.23-0.54 s |
  | TV | D-pad seeks with the server stopped (×3) | 0.29-0.32 s |
  | TV | Server killed and restarted mid-film | new session in ~15 s, feed rebased, no player error |
  | Phone (release) | Resume right after a server restart | 31 s, of which `/hls` took 15.9 s server-side |

  The slow cases were server-side: on this I/O-starved host the local server's SQLite was locked for 20 s at
  times (`database is locked` in position saves), once making `playback-info` take 48 s; warm, the same call
  takes 3 ms. That is why saves are now serialised and playback info is prefetched.
- Screenshots (scratchpad, not committed): `phone-01-signin-validation`, `phone-02-home`,
  `phone-03-home-continue-watching`, `phone-04-first-play`, `phone-05-player-saving`,
  `phone-06-series-title-page`, `phone-07-next-episode-card`, `phone-08-autoplayed-e2`, `phone-09-pip`,
  `tv-01-signin-phone-code`, `tv-02-home-focus`, `tv-03-card-focus`, `tv-04-title-page`,
  `tv-05-player-controls`, `tv-06-playing-with-server-down`, `tv-07-settings`, `tv-08-signin-two-column`.

## Limitations and next steps

- Not yet run on a physical phone, Google TV or Fire TV, or over Tailscale. First real-device check: install,
  sign in, play a converted MKV and a copied H.264 file, scrub, lock the phone, PiP, a 10-minute pause (idle
  reaper → rebase), and check the TV's home "Continue watching" row.
- Not exercised in the emulators: audio-track switching (code present), Watch Next row, the still-downloading
  (event HLS) path, the direct-stream path, D-pad use of the budget slider. Subtitle switching was, on day 24
  ([Day 24 P0](#day-24-p0-subtitles-without-a-reload)).
- Fire TV has no Watch Next row; Fire TV launcher integration would need Amazon's own catalog integration.
- No Cast (Media3 Cast extension + a receiver that can reach the tailnet), no scrubbing thumbnails, no
  recommendations row, no server discovery.
- Download is one request at a time (server rule), so throughput is one TCP stream; files that need video
  re-encoding keep the server's encoder busy until the film is stored.
- Phone sign-in on TV sends the password over the home network to the TV in plain HTTP (same trust as typing
  it on the TV); a server-issued pairing code would avoid that (see below).
- Dependencies are pinned to late-2024 releases; upgrade Media3/AGP in a separate change.

## Day 22: Who's watching? on Android TV

A shared TV asks "Who's watching?" (the TV web app's screen and rules) before it shows anyone's rows: at start unless
the person chosen here used it in the last 30 minutes, at the first key after 30 minutes, back to the front after
30 minutes, never in the player, and from Settings → Switch person. Add a person is the code sign-in with a QR code.
The saved password signs in again only as its own account. Download words follow playback-info's day-21 flags. Design,
tests and device QA: [docs/PLAY-NOW.md](../../docs/PLAY-NOW.md) "Day 22: Who's watching? on Android TV and Roku".
Code: `tv/Who.kt`, `tv/Qr.kt`, `ui/WhosScreen.kt`, `ui/AppModel.kt` (`tvStart`, `askWho`, `pickPerson`, `watchAs`).

## Day 23: Get & play from search

Search finds any title, not only the library's: "In your library" first, then the catalog's "Movies" and "TV Shows". A
catalog title opens its page (`ui/CatalogScreen.kt`) with the web's main button: "Play" for a file on the NAS or a
download already under way, else "Get & play". Get & play asks the web's rights question once per account on this
device ("I have the right: Get & play"), adds the copy Play would pick through the web's route, waits in the web's true
words ("Getting the file’s details…", "Downloading the start… · 4.0 MB/s · 50% of the opening"), swaps a copy that won't
come, and plays as soon as the opening is in. Touch on the phone, the remote on a TV (the button and the question's
primary button take the focus). Buffered film also plays through a NAS drop: Media3's retries and the greedy feed's
backoff ask again within 2 s (`player/PlayThrough.kt`). The decisions are plain classes with unit tests
(`getplay/GetPlay.kt`, `getplay/GetPlayRun.kt` behind a port, tested on a fake NAS with a virtual clock). Measured on
the phone emulator against a sandbox: press → picture ≈7.1 s; a 20 s NAS freeze mid-film, no stop. Design, words,
validation and limits: [docs/PLAY-NOW.md](../../docs/PLAY-NOW.md) "Day 23: Get & play on Android". Tests:
`getplay/Day23GetPlayTest` (16), `api/Day23GetPlayApiTest` (3), `player/Day23PlayThroughTest` (3).

## Day 24 P0: subtitles without a reload

**The owner (2026-11-26), on the Hisense Google TV (Android 11, release 23812c3):** "why does it reload when I turn on
the subtitles". `PlaybackController.setSubtitle` rebuilt the media item with only the chosen track side-loaded and
prepared it again (`setSource`), or reopened the server session (`replaceLoad`). Either way the picture went black with
the spinner, and the film came back from the feed's storage.

**Now** every text track is on the media item from the first build, and the menu only changes the track selection
(`player/SubtitleSwitch.kt`). There is no `setMediaItem`, no `prepare`, no seek and no new session, so the picture,
the position (promise 3) and the 10 s position saves (promise 5) carry on.
- **Selection.** `SubtitleSwitch.configurations` attaches every track, with only the chosen one flagged default. Each
  new item clears the last film's override (`parameters(…, playing = null)`). `switch` names the chosen track's group
  exactly (`TrackSelectionOverride`; two English tracks are told apart by id) and sets its language as the preferred
  text language, so the TV's own caption setting can't pick another track. Off is
  `setTrackTypeDisabled(TEXT)`. `settle` (on `onTracksChanged`) corrects a first selection that landed on the other
  track of the same language. `pickSubtitle` (the remembered language, forced tracks under Off) and the saved setting
  are unchanged.
- **A track loads only once chosen.** Media3 1.5.1's own side-loading (`DefaultMediaSourceFactory`, which parses
  subtitles during extraction) gives each attached track a `ProgressiveMediaSource`. That source fetches its file at
  `prepare`, and the film starts only after every one has answered, which on the NAS means a whole-file read per
  embedded track at Play. `SubtitleSwitch.Sources` builds each track as a `SingleSampleMediaSource`. It joins the
  load only once selected (`MergingMediaPeriod` loads enabled children only), and it holds nothing up at prepare.
  `setTreatLoadErrorsAsEndOfStream(true)` makes a failed subtitle the end of that track, never the "can't play"
  card. Each subtitle load has its own retry rules (`SubtitleSwitch.TextPolicy`). An HTTP 4xx ends the track at
  once. A dropped connection or a busy NAS (5xx) is asked again every 2 s, 30 times, about a minute, so a short NAS
  drop doesn't end the track for the rest of the film (Media3's own: 3 tries within about 3 s). Switching away
  doesn't cancel a track's load: it finishes unseen, and choosing that track again reuses it. The WebVTT is decoded
  by the text renderer (`SubtitleSwitch.Renderers`, Media3's legacy decoding). Both APIs are deprecated in Media3. A
  Media3 upgrade must keep "loaded only once chosen".
- **A track the server must read first** (principle 3). `/api/media/{id}/subtitles/{track}.vtt` without `at` waits up
  to 6 s for a cold embedded track (the first time a film's text is read, `app/subtitles.py` `vtt`). If the track still
  isn't whole, it answers the cues read so far, marked `NOTE clearstream-partial` and `no-store`, and expects the
  player to ask again. Android used to keep that partial file, so the cues stopped where the server had read to.
  `SubtitleSwitch.Fetch` now asks again every 2 s (each ask itself waits up to 6 s) while each answer grows. The
  server reads for max(180 s, the file's size at 15 MB/s), so about 533 s for an 8 GB film (`app/subtitles.py`
  `_extraction`). The wait ends at a whole answer, after 15 answers in a row with no new bytes (no new cues for about 2
  minutes; a failed read is a 422 and ends the track at once, so this only covers a long stretch with no dialogue; the
  cues read so far are kept), or at a 25-minute ceiling. Meanwhile the player says "Getting the subtitles ready…".
  Only the chosen track's wait is said, never over other words. It is taken down when that wait ends, however it
  ends (a failed ask included), and on any change of track (`SubtitleSwitch.waitNote`, `changedNote`). The film
  plays throughout; it is one subtitle load, never a reload of the film. Picture subtitles
  are converted by nobody. The track list names them "… – picture subtitles, can’t be shown" (`i<n>`), and their
  `.vtt` is a 404. Chosen anyway, the track ends at once: nothing is shown and there is no error card, as the label
  says.
- **Audio** (`setAudio`) still reloads: the server muxes one soundtrack per session, and the greedy cache key includes
  it (`sessionParams`). It isn't the same small change, so it is a next item (below). Day 25 made it a selection too
  (below, "Day 25: audio without a reload").

**Tests** (`player/Day24SubtitleTest`, 7, on a fake Media3 `Player` that counts every call):
`turningOnSwitchingAndOffNeverReloadTheFilm` (on, another track, Off: zero `setMediaItem`/`prepare`/`stop`/`seekTo`,
the text selection follows), `twoTracksInOneLanguageAreChosenByTheirId`, `everyTrackIsAttachedWhenTheItemIsFirstBuilt`
(day 23 attached only the chosen one), `aNewItemDropsTheLastFilmsOverrideAndKeepsOff`,
`onceTheTracksAreListedTheChosenOneIsSelectedByItsId`, `aPartialAnswerIsAskedAgainUntilTheTrackIsWhole`, and
`aTrackThatStopsGrowingEndsTheWaitWithTheCuesReadSoFar`. The test file doesn't compile against day 23, which had no
selection-only path. Family promises: the position and the saves (3, 5) are what the first test pins: no seek and no
new load. The review's `player/Day24ReviewTest` (8) covers the rest:
- the note: `aWaitThatFailsStillTakesItsNoteDown`, `aTrackSwitchedAwayFromNeitherSaysNorKeepsItsWait`;
- the length of the wait: `anEightGigabyteFilmIsWaitedForPastTheOldTwoHundredSeconds`, `aReadThatGrowsForeverEndsAtTheCeiling`;
- the retries: `aRefusedTrackEndsAtOnce`, `aNasDropIsAskedAgainForAboutAMinute`;
- the wiring: `theSourcesKeepEveryTrackLazyAndAFailureHarmless` builds the real Media3 sources and checks one single
  sample per track, the film without tracks, end-of-stream on failure and `TextPolicy`;
  `theTextRendererDecodesTheWebVttItself` checks legacy decoding and the player's builder.

With the first round's wait (200 s, no `finally`) and Media3's 3 tries put back, 5 of them fail. The rest can't
compile against it. A test-only `android.net.TestUri` gives the JVM tests a real `Uri`. Two day-14 source checks
required Subtitles to reload through `replaceLoad` from `seekBase()`, which was the P0 itself. They now hold Audio to
that and Subtitles to no load at all (`Day14AppsTest.setAudioReloadsThroughLoadJobSetSubtitleOnlySelects`,
`Day14ReviewTest.setAudioReloadsFromTheSeekBaseSetSubtitleTakesNoReloadSpot`). The `player` package's unit tests pass,
215 of 215.

**Measured** (2026-11-26, `clearstream-tv` emulator, Android 11; a sandbox on the deployed image with the kit's
12-minute 1080p MKV, two embedded text tracks; screen recordings read frame by frame for mean luma and the cue):

| | Before: release 23812c3 | After: this change (debug) |
| --- | --- | --- |
| Does the picture blank? | Yes: black with the spinner for 1.26 s (mean luma 103 → 21), a new media item (`CSPlay jump reason=4`) | No: no frame below luma 100 in four recordings (on, switch, Off; playing and paused); no `/hls`, no jump, saves every 10 s went on |
| Menu press → subtitles shown | 1.26 s (film paused; the cue came back with the picture) | Playing: about 1.05 s from the tick to the cue (the cue was due 0.1 s after the press; host load 15–23, emulator clock logged at 2.07×) · Off: the cue gone 0.4 s after the tick |
| Subtitle files fetched | The chosen track, twice | The chosen one, once (143 ms warm, 161 ms cold at Play, never partial on tmpfs). The others aren't fetched until chosen; choosing a track again reuses the loaded one |
| `uptime` load (1 min) | about 5 | 9–23 (other teams' sandboxes and this emulator) |

Start with a remembered language on (a cold track): first frame at 1580 ms, the track's file in before it.

**Not checked on the Hisense.** At 14:49 EST the owner was using the TV: the release app was in front and the last
input was 63 s before. At 15:11 the TV was in its screensaver. The debug build was installed beside the release app,
with `adb reverse` to the sandbox (the TV has no Tailscale, so beta isn't reachable from it). `agent-device open` then
timed out twice ("Daemon request timed out"), so the check stopped. The debug app and the port were removed again,
and the release app was untouched.

**Limits.**
- While paused, the newly chosen track's cue shows when play resumes, about 0.8 s later. The old cue goes at once.
- The partial path (a slow, cold NAS read) wasn't reached on a device: the sandbox reads its film from tmpfs. The
  unit tests cover it.
- In the first after-run, one `e0.vtt` was asked a second time with no reload around it. It didn't recur in the
  logged runs (`CSPlay subtitle file …`, `subtitles … at=`).

**Next.**
1. Audio without a reload: done day 25 (below), by muxing every soundtrack rather than renditions.
2. The device check on the Hisense when it's free.
3. An event-HLS (still-downloading) film's side-loaded cues against the playlist's start offset. Unverified, and
   unchanged by this change.

## Day 25: audio without a reload

**Why.** Day 24 made Subtitles a track selection. Audio still reopened the server session (`setAudio` →
`replaceLoad`): the server muxed one soundtrack per session, and the greedy cache key held it (`sessionParams` `a<N>`),
so a switch blanked the picture with the spinner and refetched the film's fragments. Principle 5: no jitter.

**Now** a native VOD session asks for every soundtrack (`all_audio=true`; the server part, its cost and its rules are
in docs/STREAMING.md "Day 25: every soundtrack in one session"). Where the server carries them (`"audio_tracks":
"all"`), Audio changes the audio selection only (`player/AudioSwitch.kt`). There is no `setMediaItem`, no `prepare`,
no seek and no new session, so the picture, the position (promise 3) and the 10 s saves (promise 5) carry on.
- **Every soundtrack is a track.** Media3 1.5.1's HLS keeps one audio track per muxed chunk and sends the others to a
  discarding output (`HlsSampleStreamWrapper.getMappedTrackOutput`, read from the 1.5.1 bytecode).
  `AudioSwitch.Extractors` wraps Media3's own `DefaultHlsExtractorFactory`. Its `Output` hands the second and later
  soundtracks to the wrapper under `MORE_AUDIO`, a type that gets a queue per track. Their formats still say audio,
  so each is an audio group of its own. Each is numbered in the file's order (`a0`, `a1`, …, as playback-info's
  `audio` lists them), and the item's soundtrack is flagged default, so the first selection lands on it. The flag is
  read once per item (`itemAudio` in `setSource`), so no fragment's format changes after a switch.
- **The switch.** `AudioSwitch.switch` names the chosen group exactly (`TrackSelectionOverride`; two English
  soundtracks are told apart by id). Media3 enables another queue of the same chunk by seeking inside its own buffered
  samples (`HlsSampleStreamWrapper.selectTracks`; disabled queues are emptied only when nothing at all is enabled), so
  the new soundtrack plays from what is already loaded and the picture's buffer is untouched. `settle` (on
  `onTracksChanged`) corrects a first selection that missed. A new item clears the last film's audio override.
- **The fallback.** With one soundtrack (a converted film, a film over the server's 10 % share, a film still
  downloading on event HLS, an older server), or while a load is on its way, `setAudio` reloads exactly as before
  (`seekBase`, `replaceLoad`).
- **One set of fragments.** Such a session's cache key is `aall` (`sessionParams(null, …)`), so the fragments stored
  are the same whichever soundtrack plays, and a switch reuses them.
- The HLS source is built by `AudioSwitch.Sources` (an `HlsMediaSource.Factory` with these extractors and the day-23
  `PlayThrough.Policy`). A file played directly still goes through `DefaultMediaSourceFactory`.

**Tests** (`player/Day25AudioTest`, 9, on the day-24 counting fake `Player`; the file doesn't compile against
2b16c70, which has no selection path):
- `switchingSoundtracksOnASessionWithEveryTrackNeverReloadsTheFilm`: two switches, zero
  `setMediaItem`/`prepare`/`stop`/`seekTo`, the override following by id;
- `aSessionWithOneSoundtrackChangesNothingSoAudioReloadsAsBefore`;
- `onceTheTracksAreListedTheChosenSoundtrackIsSelected`;
- `aNewItemDropsTheLastFilmsAudioOverride`;
- `everySoundtrackGetsAQueueOfItsOwnInTheFilesOrder`: the types and formats the wrapper passes on for
  FragmentedMp4Extractor's calls;
- `theHlsExtractorsAreMediaThreesOwnForTheServersFragments`: a real init section from the server's copy run with
  three soundtracks, sniffed by Media3's factory through the wrapper;
- `aSessionWithEveryTrackStoresOneSetOfFragmentsWhicheverPlays`;
- `nativeVodAsksForEverySoundtrackAndReadsTheAnswer` (MockWebServer: VOD asks, event HLS doesn't);
- `setAudioSelectsBeforeItReloads`.

Media3's real `FragmentedMp4Extractor` can't run in a JVM test here (the stub `SparseArray` answers null), so the
extraction itself is checked on the emulator (below). The day-14 source checks still hold Audio's fallback to
`replaceLoad` from `seekBase()`. The `player` package's unit tests pass, 224 of 224, with `VodPlanTest` and
`ApiClientTest` 243 of 243.

**Measured** (2026-11-26, `clearstream-tv` emulator, Android 11, debug build of this change; a sandbox of the image
built from this tree, `clearstream-nas:audio-d25`. The day-25 test film is 3 minutes of 1080p H.264 with EAC-3 5.1
English and AC-3 5.1 Spanish, which the server carries both of, and its three-soundtrack cut, which the share keeps to
one. Screen recordings were read frame by frame for mean luma and stills. Host load 7–14 from other teams; the
emulator logged clock rates of 1.45–2.68×):

| | Before: the reload (three-soundtrack cut, one-soundtrack session) | After: a selection (two-soundtrack film) |
| --- | --- | --- |
| Does the picture blank? | Yes: 29 frames under luma 60 over 2.4 s (2.18–4.59 s of the recording), a new media item (`CSPlay jump reason=4`) | No: no frame under luma 102 (the menu) in three switches, both ways; no jump |
| Press → the player lists the new soundtrack | after the new session's start | 45 ms (eng → spa) and 24 ms (spa → eng): `audio 1 by selection`, then `audio track a1 selected` |
| Server | a new `/hls` session | none: the last `/hls` start was the app's own, before both switches |
| Stills | 2.38 s | 0.23 s and none, the same as with no switch at all (0.20 s baseline: the loaded emulator) |
| Position | kept (the reload's `seekBase`) | the film played on through both switches (−0:20 → −0:15 within 5 s, still on Spanish) |

**Emulator decoder crashes, not settled.** Across four viewings, the emulator's software codec service
(`omx@1.0-service`) aborted three times on the same state check (`SimpleSoftOMXComponent.cpp:423`). Twice it was the
H.264 decoder: once 23 s after a burst of 10 s seeks with no audio switch nearby, once 9 s after the reload on a
one-soundtrack session. Once it was the AAC decoder on `a0`, Media3's own audio queue, not a relabelled one, 5 s after
two seeks. Each came after seeks or a reload, with the host at load 7–14 and the emulator at clock rates up to 2.68×.
Each time the app took its decoder path (a forced conversion, so one soundtrack). The crashes look like the emulator's
soft codecs under starvation; the Hisense decodes in hardware. But **the same seeks were never run on the 2b16c70
build**, so this is not proven. The lead stopped the emulator: it ran on the production server while the owner
streamed, and emulators now belong on the Jetson. Evidence (logcat, recordings) is in
`~/.local/state/clearstream/d25-audio/` on the server, outside the repo.

**Not checked on a device: a seek while a relabelled soundtrack (`a1`) plays.** Media3 doesn't count that queue as
audio or video when it decides whether a seek stays inside the buffer (`seekInsideBufferUs`), so after such a seek the
queue may be re-read from its oldest kept sample, decoded silently up to the new position. Expected to cost decoding
time, not correctness; the run that would have shown it was the one the crash above ended.

**Limits.**
- Audio still reloads on a converted film, a film over the server's 10 % share, and a film still downloading (event
  HLS). The menu doesn't say which kind a film is; it is faster where it can be.
- The new soundtrack starts from the samples already loaded, so a switch costs no download. Every soundtrack is
  fetched all the time, though (docs/STREAMING.md "Day 25: every soundtrack in one session", Limits).
- Not yet on the Hisense: the lead installs it there.

**Next.**
1. On the Hisense, a release build: switch both ways while playing and paused, **seek ±10 s while on the second
   soundtrack**, and listen for the gap at the switch (nobody listened to the emulator; its runs show the selection
   and the picture, not the sound).
2. On the Jetson's emulator, if it runs there: the same seeks on 2b16c70 and on this build, to settle the soft-codec
   crashes above.
3. Converted films (the server's next step 2), so Audio never reloads.

## Day 26: the TV app is the web TV app

**Why.** The owner (2026-11-26): "the Android TV app sometimes exits randomly… most of the problems are in the Android
app… if we switch over to something more Electron style, or it just displays a version of the website instead, that
would be better", and earlier "the whole TV app is so much prettier than the Android app". Evidence from the Hisense
(Android 11, 1.8 GB RAM, about 180 MB free and 540 MB available, read with `adb shell` on 2026-11-26): no crash in the
crash buffer, last reboot "shutdown,userrequested", and the native app at **214 MB PSS (Java heap 139 MB)**. Low-memory
kills of a heavy app are the likely "random exits". **Lead decision:** the Android TV entry becomes a thin shell around
the web TV app ([`../tv-web`](../tv-web/README.md)) served by the server at `SERVER/tv/`, the way the Samsung app
already is. The **phone entry stays native**, unchanged.

**How it works** (`shell/TvShellActivity.kt`, its logic in `shell/Shell.kt`):
- `LEANBACK_LAUNCHER` now opens `TvShellActivity`; `MainActivity` keeps only the phone `LAUNCHER` (and the old
  `clearstream://play` link). The shell runs in its own task.
- **The address, once.** The first launch shows "Server address" with `http://192.168.1.4:8002` filled in and Connect
  focused, so one OK connects. ▲ reaches the field; OK opens the TV's on-screen keyboard. Typing follows the Samsung
  launcher's rule (`192.168.1.4:8002/tv/` becomes `http://192.168.1.4:8002`). The address is remembered only once the page
  has shown, then every launch goes straight to `SERVER/tv/?launcher=android`.
- **One full-screen WebView.** JavaScript, DOM storage, media playback without a gesture, the page's 1920-wide
  viewport scaled to the screen, text zoom fixed at 100 %, hardware acceleration. The session cookie is the server's
  own origin's: `CookieManager` accepts it, flushes it on leaving, and keeps it across launches. Third-party cookies
  aren't needed (one origin, no CORS: [tv-web's reason](../tv-web/README.md#how-it-works)). Plain HTTP to the LAN works
  through the existing `network_security_config` (cleartext allowed). Only the server's own pages load. Any other
  address is refused, so the shell is never a general browser. The user agent ends `ClearstreamTV/0.1.0 (Android;
  TV)`, so the server's device list says "Chrome on Android TV".
- **Video** is the web app's: hls.js on Media Source in the WebView. The Hisense's WebView is **157.0.8103.50**
  (Google's, multiprocess), well past MSE. The grey play-button poster is replaced with a transparent pixel.
  Full-screen requests (`onShowCustomView`) fill the screen, and Back closes them. The screen stays on while a
  `<video>` plays (checked every 30 s) and only then, so the TV's screensaver still starts on an idle Home.
- **It fails in one line.** A main-frame network error, an HTTP error (a 404 is a server without `/tv/`) or a load
  still not shown after 20 s says "Clearstream isn't answering at 192.168.1.4:8002. Check the address.", with **Retry**
  (focused) and **Change address**.
- **Out of memory.** Android can end the WebView's renderer when memory runs out. An app that doesn't handle
  `onRenderProcessGone` is killed with it, which looks exactly like a random exit. The shell drops that WebView and
  loads the page again (tv-web resumes from the server's saved point), up to 3 times in 2 minutes. After that it says
  "Clearstream stopped on this TV. Retry, or check that … is right." instead of looping.
- **Leaving** (Home button) pauses every `<video>` and pauses the WebView. The page becomes hidden and tv-web parks
  the paused film's session (its day-10 rule), as the native TV app stopped the film on leaving.
- **Memory:** the shell keeps no video, images or caches of its own. The web app's buffer rules apply: hls.js 30 s
  (60 MB), the greedy cache in IndexedDB on disk, and a memory-only run sized by `navigator.deviceMemory` when storage
  is too small ([tv-web "Greedy cache on a TV"](../tv-web/README.md#greedy-cache-on-a-tv)). The native code that runs is
  the application object's light setup (preferences, an OkHttp client). The native player, its `SimpleCache` and its
  playback service are never started on the TV.
- The native app's Android TV "Continue watching" rows would stay forever, stale, and open the native app, so they are
  removed once, on the shell's first start.

**Remote keys** (`ShellKeys.forPage`):

| Remote | Reaches the page as | tv-web does |
| --- | --- | --- |
| ◀ ▶ ▲ ▼, OK, 0-9 | the WebView's own key events (ArrowLeft…, Enter, digits) | move, activate, type |
| Back | a DOM `keydown`/`keyup` Escape (27), sent by the shell | back one screen; at Home "Exit Clearstream?" (Exit / Change server / Cancel). Exit and Change server call the shell's bridge `ClearstreamShell.exit()` / `changeServer()` |
| ▶❚❚ / ▶ / ❚❚ / ■ | MediaPlayPause 179 / MediaPlay 415 / MediaPause 19 / MediaStop 413 | play/pause, play, pause, stop |
| ▶▶ ◀◀ (and skip/step) | MediaFastForward 417 / MediaRewind 412 | ±10 s, batched |
| ⏭ ⏮ | MediaTrackNext 176 / MediaTrackPrevious 177 | next episode |
| CH+ CH−, Info, colour keys | PageUp 33 / PageDown 34, Info 457, 403-406 | three rows up/down, … |

Back goes to the page first. The shell leaves on its own only when no TV page answered (still loading, or not
Clearstream's page). A keyboard's Back still goes to the TV's on-screen keyboard first, which closes itself. Each key
sends its release too, so tv-web's held-key gate (one action per press, day 24, promise 6) works as on the other TVs.
The tv-web side is two lines in `www/js/app.js` (`shell`, `confirmExit`, `exitApp`). The Samsung and LG paths are
unchanged: [tv-web README "Android TV"](../tv-web/README.md#android-tv-day-26).

**Tests.** `shell/TvShellTest` (17 JVM tests): the prompt's suggestion, address rule and wording; the URL; which pages
may load and call the bridge; one failure line, the 20 s overdue load, and the address remembered only after the page
showed; 3 renderer revivals in 2 minutes; Back sent as Escape with its release and repeat flag; D-pad/OK/digits left to
the WebView; every media key's code. The same mapping is checked against tv-web's own `KEY_CODES`/`KEY_NAMES` in
`www/js/core.js` (skipped where `apps/tv-web` isn't beside `apps/android`, as in the Android image build). The manifest
test checks that the TV launcher opens the shell and the phone launcher the native app. tv-web: `tests/android26.test.js`
(6). Results: [Day 26 validation](#day-26-validation).

**Install** (the lead, after review; never before merge). Build the signed APK on nas, where the keystore
is (`~/.config/clearstream-apps/android/`), when the freeze allows a Gradle run there:

```sh
cd clearstream-nas/apps/android
ANDROID_HOME=~/Android/Sdk GRADLE_USER_HOME=~/.cache/clearstream-apps/android/gradle-home \
  flock ~/.local/state/clearstream/team/gradle.lock nice ./gradlew --offline \
  -I ../../scripts/sandbox/gradle-tmpfs.init.gradle assembleRelease; ./gradlew --stop
~/Android/Sdk/build-tools/36.0.0/apksigner verify --print-certs app/build/outputs/apk/release/app-release.apk
#   certificate SHA-256 must be 70a75a01…e66f (above), or the TV refuses the update
adb -s 192.168.1.230:5555 install -r app/build/outputs/apk/release/app-release.apk
```

It installs over the existing release app (same package, same key). The native app's sign-in, settings and stored
video stay on the TV unused. Settings → Apps → Clearstream → Clear storage frees them if the space is needed. On the
TV: open Clearstream, OK on Connect, sign in on the web TV app's screen once (or its code sign-in).

**Limits.**
- Review of #146 (merge desk):
  - Fixed: an address is kept as the WebView reports URLs, with the scheme and host lowercased and no default port.
    Before, `Nas.Local:8002` loaded, but none of its pages counted as the server's, and the 20 s watchdog blanked the
    working page.
  - Fixed: an address with userinfo (`…@host`) is refused.
  - Accepted, with no iframes in tv-web today:
    - the bridge is injected into every frame, and it checks the main frame's URL, not the caller's;
    - `shouldOverrideUrlLoading` doesn't see POST navigations.
    The most either could do is an unwanted exit or address prompt. The fix, if tv-web ever embeds a frame:
    `WebViewCompat.addWebMessageListener` with an origin rule, and an `onPageStarted` guard.
- Not run on a device or an emulator (the freeze, and the lead installs after review). What is unverified on hardware:
  that the Hisense's WebView turns DPAD_CENTER into Enter (Chromium's mapping says it does), the remote's media keys
  reaching the activity, the renderer revival, the screensaver rule, and press-to-picture.
- A server that redirects to another origin (an HTTPS name that sends to another host) is refused and ends as the
  failure line after 20 s.
- The shell doesn't retry on its own when the TV starts before its network does: press Retry.
- No Watch Next row on the TV's home screen from the web app (the native rows are removed).
- The native TV UI is still in the APK (reachable only with `adb shell am start -n
  com.clearstream.android/.MainActivity`). Removing it, and its share of the APK, is a later step once the shell has
  proved itself.
- Fire TV's launcher also reads `LEANBACK_LAUNCHER`, so it gets the shell too. Untested there.

### Day 26 validation

2026-11-26, from a00a63a, during the Holiday freeze: nothing heavy ran on nas (1-minute load there
was 1.9-2.1).
- **Jetson, Android CI image `clearstream-android-ci:gradle-afc87fa22f6d`, `scripts/ci/android.sh`** (offline, with
  `apps/tv-web/www/js/core.js` copied beside it): **452 tests, 0 failed, 149 s** (Jetson load 0.1 at the start, 3.0 at
  the end). `shell/TvShellTest` 16 of 16, none skipped (the tv-web key-table check ran).
- **Fails before:** the same 16 against the base manifest (`LEANBACK_LAUNCHER` still on `MainActivity`):
  `theTvLauncherOpensTheShellAndThePhoneLauncherTheNativeApp FAILED`, 16 completed, 1 failed. The other 15 test new
  code that doesn't exist before.
- **`assembleDebug`** in the same image, offline: built in 179 s. `app-debug.apk` is 22,680,529 bytes, sha256
  `77d15c5f…364461e`. `aapt2 dump badging` reports `launchable-activity: …MainActivity` and
  `leanback-launchable-activity: …shell.TvShellActivity` with the banner. It is debug-signed; the lead builds the
  release one on nas (above).
- **`assembleRelease`** (unsigned, to check R8 with the bridge's keep rule): not confirmed. The Jetson dropped off
  the tailnet minutes after the build started and hadn't come back 12 minutes later. That build ran without the CI
  job's 4 GiB cap.
- **tv-web, nas (node only, light):** `npm test`, **326 of 326** in 2 s. `tests/android26.test.js` 6 of 6.
  Before the `app.js` change, its two bridge tests fail (Exit and Change server didn't reach the bridge). Byte budgets
  (`scripts/perf-budget.py`): app.js 34,970 of 35,300 served gzip, 30,886 of 31,400 Brotli.
- Not run: any device or emulator (the freeze; the lead installs after review). The family-promise gate
  (`promises.sh`) isn't affected by a WebView shell's native code. Promise 6 ("no key ever gets stuck") on Android TV
  now rests on tv-web's held-key gate (`tests/held24.test.js`) plus each forwarded key's release (`TvShellTest
  backGoesToThePageFirstAsEscape`).

## Day 34: the TV's "Continue watching" row (built, off by default)

The web TV app can mirror this person's Continue list into the Android TV Watch Next row through two bridge calls,
`ClearstreamShell.publishContinue(json)` and `clearContinue()`; a press opens `clearstream://tv/play/<id>` in the TV
shell. Build with `./gradlew -PhomeRow=true assembleDebug` to turn it on (`BuildConfig.HOME_ROW`, default false; the
`clearstream://tv/play` link is in `app/src/homeRow/AndroidManifest.xml`, merged only with the flag). The row is
device-wide and is not cleared on exit (docs/SECURITY.md "Day 34").
Logic: `shell/HomeRow.kt`, `tv/WatchNext.sync`, tests `shell/HomeRowTest`. The Hisense (Google TV) showed no row
from an uncertified app in the probe, so it stays off. Design, probe results and next steps:
[docs/TV-HOME-ROW-PROBES.md](../../docs/TV-HOME-ROW-PROBES.md).

## Server requests

None were needed for this version. Useful later (for the lead to schedule):
1. **Device sign-in codes** (like Jellyfin Quick Connect): the TV shows a short code, an already signed-in
   phone or the web app approves it, the server issues a long-lived, revocable device session. Removes typing
   and the password on the TV, and the 12-hour re-login.
2. **`#EXT-X-INDEPENDENT-SEGMENTS`** in the VOD playlist (`app/vod.py`): the app adds it itself today; every
   fragment already starts on a keyframe with its own init section.
3. **Trickplay / scrub thumbnails** (a sprite per film) for preview while scrubbing.
4. **Position saves under load**: `PUT /api/playback` waited 20 s and failed with `database is locked` on the
   test server while the host was saturated; worth checking against production write contention.
