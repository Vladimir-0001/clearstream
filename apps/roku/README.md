# Clearstream for Roku

A sideloadable Roku channel (BrightScript + SceneGraph) for the Clearstream server. Started 2026-11-16, part of
the [platform apps](../README.md); Jellyfin for Roku is the comparison (Jellyfin = 5 on every line).

**Status:** the channel builds cleanly and its screens and server calls work in the brs-node emulator. **It has not
run on a Roku yet**, so video playback itself (the Video node with the server's HLS) is still unchecked, and every
scorecard line is capped at 5. To test it on a real device, the owner needs to put a Roku into Developer Mode
(free, see [Sideload](#sideload-to-a-roku)).

## What it does

| Screen | Behaviour |
| --- | --- |
| Sign in | Server address, username and password, each entered with Roku's on-screen keyboard (`StandardKeyboardDialog`). The free Roku mobile app's keyboard types into these boxes too. `http://` is added for you. Everything is remembered in the registry, so you sign in once. When the session expires, the channel signs in again with the remembered password and retries, without showing a screen. |
| Home | A hero (backdrop, title, overview) for the focused card, then rows: **Continue watching** (wide cards with a progress bar; OK resumes at once), **My List**, **New in your library**, **For you** / **Discover**, **Something different**. Your own rows appear first; recommendations, which come from the internet and can be slow, are added when they arrive. Up from the first row reaches **Search · Refresh · Sign out**; `*` (Options) jumps there too. When you come back from the player, only Continue watching is reloaded, so the other rows keep their place. |
| Search | Roku `MiniKeyboard`, search as you type (0.6 s pause). Results: **In your library**, then **Films** and **Shows** from the catalog. |
| Title | Backdrop, title, year · runtime · IMDb rating · genres, overview. Buttons: **Resume 2:30** / **Play S1 · E3**, **Play from start**, **+ My List / On My List**. Shows: a season list and episodes with name, synopsis, a progress bar, and "Watched", "Not in library", "Downloading" or "Coming soon". A library-health warning ("Damaged copy: ...") when the server's checks found a problem. Opening the page asks the server to warm the file (`POST /warm`), as the web app does. Titles you don't have yet say so in plain words (downloading from the TV is not offered yet). |
| Player | Roku's native `Video` node plays the server's full-timeline VOD HLS session (`/api/media/{id}/hls?native_vod=true`). It uses the built-in trickplay bar, FF/RW, left/right scrubbing and instant replay. Since day 40 the channel hands Roku the server's BIF (`hdBifUrl`/`fhdBifUrl`, asked once after the first play), so the bar can show frames; not yet seen on a Roku ([docs/TRICKPLAY.md](../../docs/TRICKPLAY.md#what-each-client-changes)). `*` (Options) or Up opens **Audio and subtitles**. Progress is saved every 10 s, on pause, on Back and at the end. A dropped session is reopened at the same point, up to 4 times; while the NAS doesn't answer at all, the channel keeps the session and the spot and asks again every 2 s with no limit (day 23, [below](#day-23-play-through-a-nas-drop)); a film the viewer paused stays paused there ("Ready. Paused at 3:12.", day 7, not yet seen on a device). Before the credits end, **Next: S1 · E3** counts down from 10 s (OK plays it now, Back keeps watching). |

### Design decisions

- **Playback is server-side HLS only.** Roku plays HLS natively, so the channel always asks for the VOD session
  the server already builds for Apple's native player (`app/vod.py`). The playlist, init sections and fragments
  carry their own `playback_token`, so the Video node needs no cookie for the stream. It is still sent
  (`content.httpHeaders = ["Cookie: ..."]`) because subtitle files need the session. The Video node fetches
  fragments in order, one stream at a time, as the shared rules require.
- **HEVC only when the Roku can decode it.** `roDeviceInfo.CanDecodeVideo({codec: "hevc", profile: "main10"})`
  decides `hevc=true`. When it is true, the server copies HEVC instead of converting it, which saves NAS CPU.
- **Audio tracks.** A server session carries one audio track, so choosing another track opens a new session at the
  current position (`audio=N`) and stops the old one. **Subtitles** are the server's text tracks as WebVTT
  (`/api/media/{id}/subtitles/{track}.vtt`), listed in `content.subtitleTracks` and switched with
  `subtitleTrack` and `globalCaptionMode`.
- **Faster start (press-to-picture).** The session request runs in parallel with `playback-info` and the subtitle
  list. The stream is attached once all three answers are in, because subtitle tracks must be on the content before
  it plays. With a saved position known, Play skips the position lookup. The title page warms the file
  beforehand.
- **Threads.** Every HTTP call runs in an `ApiTask`, because `roUrlTransfer` is not allowed on the render thread.
  Large list responses (recommendations, library, watchlist) are reduced to flat row items on the Task thread
  (`csShape`), so the render thread copies and walks only what it draws. Without this, brs-node aborted with a
  render-thread rendezvous timeout under load. On a device it would show as jank.
- **Focus.** Cards draw their own aqua focus frame and grow 4 %, so focus is always visible and on brand. Screens
  move focus to a child group (menu, buttons, fields) and never to the screen node itself; brs-node dropped key
  presses for a screen node that held focus.
- **Brand** ([docs/BRAND.md](../../docs/BRAND.md)): `#0b0b0f` tile, aqua→sky accent, wordmark and mark rendered
  from `app/static/brand/*.svg` by `scripts/make-images.py` (icons, splash, wordmark, scrims, spinner).
- **Errors in plain words** (`csErrorText`), e.g. "Can't reach the server. Check that this Roku can reach its
  address." or "That username and password didn't work."

### Reaching the server from a Roku

A Roku cannot run Tailscale, and `*.ts.net` names only resolve on tailnet devices. Options, best first:

1. **Home-network address over plain HTTP** (same LAN as the server): e.g. `http://192.168.1.17:8000`. The
   server needs its port published on the LAN, and [Direct LAN sign-in](../../docs/OPERATIONS.md#direct-lan-sign-in)
   (`CLEARSTREAM_ALLOW_HTTP_LAN_LOGIN=true`) so the cookie is not marked `Secure`. The channel sends the cookie
   itself and ignores `Secure`, so sign-in works either way, but the password and session then cross the LAN
   unencrypted. Use it only on a trusted home network.
2. **HTTPS on the LAN**: a trusted HTTPS name that local DNS resolves to the server's LAN IP, behind a LAN HTTPS
   proxy (also in OPERATIONS.md). The channel verifies certificates against Roku's bundle
   (`common:/certs/ca-bundle.crt`), so a public-CA certificate works.
3. **Tailscale subnet router**: a tailnet device on the Roku's LAN advertises a route, and the router sends
   `100.64.0.0/10` to it. The `ts.net` name still needs local DNS (split DNS) to resolve. This takes the most
   setup; do it only if the Roku is not on the server's LAN.

## Build, test, sideload

Free tools only, installed **outside the repo** (about 300 MB):

```sh
mkdir -p ~/.cache/clearstream-apps/roku/tools && cd ~/.cache/clearstream-apps/roku/tools
echo '{"private":true}' > package.json
npm install brighterscript @rokucommunity/bslint roku-deploy brs-node
```

| Command (from `apps/roku`) | What it does |
| --- | --- |
| `scripts/build.sh` | `bsc` compile and validate plus `bslint`; fails on any warning. Writes `out/clearstream-roku.zip` (about 165 KB) |
| `scripts/test.sh` | Unit tests of `source/Api.brs` in brs-node. With `CS_SERVER=http://127.0.0.1:PORT CS_PASS_FILE=...` it also runs the API client against that server |
| `python3 scripts/drive.py out/clearstream-roku.zip SCRIPT OUTDIR` | Runs the channel in brs-node and drives it like a remote (ECP key presses, typed text) with PNG screenshots |
| `ROKU_HOST=... ROKU_PASSWORD_FILE=... node scripts/device.mjs deploy` | Sideloads the zip to a Roku in Developer Mode; `screenshot` saves the TV screen |
| `python3 scripts/make-images.py` | Regenerates `images/` from the brand SVGs (needs Chrome and Pillow) |
| `scripts/patch-brs-node.sh` | Test-harness patch for brs-node (run by `test.sh`); see [Validation](#validation) |

Run builds with `nice -n 19 ionice -c3` on the production machine. `out/` is ignored by git.

### Local test server

Never use the production account. Start a throwaway server from the worktree with synthetic media (this is how
the results below were produced):

```sh
PORT=$(~/.local/bin/appdir port clearstream-roku-test)   # 20011
# config/data/downloads/cache folders in a scratch dir; CLEARSTREAM_ADMIN_PASSWORD_HASH from
# app.security.hash_password(<throwaway>); CLEARSTREAM_QBIT_URL=http://127.0.0.1:9 (no downloads)
uvicorn --factory app.main:create_app --host 127.0.0.1 --port $PORT
# media: ffmpeg -nostdin -y testsrc2 720p H.264 + two AC-3 tracks (eng, fra) + an SRT subtitle:
#   "Night of the Living Dead (1968).mkv" (4 min), "Larkspur.S01E01/E02.720p.WEB.mkv" (90 s each)
```

### Sideload to a Roku

1. On the Roku remote press **Home ×3, Up ×2, Right, Left, Right, Left, Right**. Enable the installer, choose a
   password (user `rokudev`), and let it restart. This is free; no Roku developer account is needed.
2. `scripts/build.sh`, then either open `http://ROKU_IP` in a browser and upload `out/clearstream-roku.zip`, or
   run `ROKU_HOST=ROKU_IP ROKU_PASSWORD_FILE=~/.roku-dev-password node scripts/device.mjs deploy`.
3. Logs: `telnet ROKU_IP 8085` shows `print` output, including `CS_METRIC press_to_picture_ms=...` at the first
   frame and `CS_VIDEO_ERROR ...` on playback errors. The server logs a `player diagnostic` line with
   `engine: roku` at the first frame of every play.

## Validation

All runs on 2026-11-16, in brs-node 2.7.0 (the open-source BrightScript/SceneGraph engine), against the local test
server above.

- **Compile and lint:** `scripts/build.sh` passes `bsc` 0.73.8 with `bslint` 0.8.47: 0 errors, 0 warnings.
- **Tests:** `scripts/test.sh` passes **67/67**: 33 unit tests, plus 34 API-client checks against the local server.
  Day 4 (2026-11-21): 39 unit tests (6 new for the server's day-3 signals, see
  [PLAY-NOW.md](../../docs/PLAY-NOW.md) "Apps and day-3 signals"); the API checks were not rerun. Day 6: 57 unit
  tests (18 new for the encoder's stop and the unreadable-sound note, PLAY-NOW.md "Day 6"); after the day-6 review
  fixes, 64 (PLAY-NOW.md "Day 6 review fixes (client)"). Day 7: 78 (11 for a paused film kept paused through a new
  session, 3 for the damage card's report; PLAY-NOW.md "Day 7: apps"), 86 after its review fixes. Day 8: 98 (8 for
  "Play here instead", 4 for the server's next episode; PLAY-NOW.md "Day 8: apps"), 100 after its review fixes (the
  server's next episode resumes its saved point; PLAY-NOW.md "Day 8 review fixes (apps)"). Day 9: 105 (3 for a
  take-back that keeps its sign-in and says it ended, 2 for the server's `next: null`; PLAY-NOW.md "Day 9: apps").
  After the day-9 follow-up: 118 (10 for the soundtrack carried to the next episode by its language, PLAY-NOW.md "Day 9
  follow-up: apps"; 3 from the day's `__Host-` cookie work).
  - Unit tests cover server address normalisation, cookie parsing, time formatting, resume rule, error words,
    HLS query, URL encoding, row shaping, ready episodes, next episode across seasons, the main button's choice
    (resume half-watched, else the episode after the last finished, the largest copy of a film), health
    warnings and audio labels.
  - API-client checks:
    - **Sign-in:** a wrong password and an unreachable server each get their message in plain words; the
      session is stored in the registry and the cookie authenticates.
    - **Browsing:** library, availability and warm (CSRF POST), health.
    - **Player data:** playback-info has 2 audio tracks; the subtitle VTT is fetched with the cookie, as the
      Video node's HttpHeaders do.
    - **VOD HLS session:** the playlist works without a cookie and starts at the resume point
      (`TIME-OFFSET=30`); the first fragment and the init section download with the playback token.
    - **Session end:** the stop is a CSRF DELETE. An ended session answers 404 to a request with the cookie and
      401 to one without; both make the player reconnect.
    - **Progress:** a save (PUT) reads back, and the title appears in Continue watching.
    - **My List and episodes:** add and remove from My List, two ready episodes, the next episode.
    - **Search:** catalog and library.
    - **Session expiry:** an expired cookie gets a 401; the channel signs in silently and the retry succeeds.
    - **Other:** the player diagnostic and sign-out.
- **Measured against the local server (loopback; not over Tailscale, not on a device):** creating the VOD
  session took 8–75 ms. The first 6 s fragment (676 KB, remux) took 325–361 ms.
- **Driven like a remote in brs-node** (`scripts/drive.py`, ECP key presses, typed text):
  - Sign-in by typing into the keyboard dialog, then Home with real catalog artwork.
  - The top menu, Search returning library and catalog results.
  - A show page with seasons and episodes, and a film page with **Resume 2:30 / Play from start / + My List**.
  - My List add and remove from the title page.
  - A deep link (`-k contentId=tt0063350,mediaType=movie`, as Roku search or ECP `/launch` would send) opens
    the film page straight away, with Resume 2:30.
  - Play: the server log shows playback-info, subtitles and the `native_vod` session; Back sends
    `DELETE /api/media/hls/{id}`, and the title page reloads availability. Server log excerpt:

    ```
    GET  /api/entertainment/title/series/tt8100002 200
    GET  /api/entertainment/availability/series/tt8100002 200
    POST /api/media/2/warm 204
    GET  /api/media/2/health 200
    GET  /api/media/2/playback-info 200
    GET  /api/media/2/subtitles 200
    GET  /api/media/2/hls 200          (native_vod=true)
    DELETE /api/media/hls/faa295aa154aa1f08817f06a 204   (Back)
    GET  /api/playback 200             (Home refreshes Continue watching)
    ```
- **Screenshots** (1920×1080, brs-node) were kept in the agent's scratchpad and are not committed: sign-in,
  keyboard, home with Continue watching, home menu, series page with episodes, film page with Resume, search,
  player loading, a title that is not in the library, and the deep-linked film page.

### Emulator limits found (not channel bugs)

- brs-node's HTTP is a browser-style XMLHttpRequest polyfill. It refuses a `Cookie` request header and hides
  `Set-Cookie`. A Roku does neither (`AddHeader("Cookie", ...)` and `GetResponseHeadersArray()` work), so
  `scripts/patch-brs-node.sh` lifts both limits in the cached tool copy for the tests. The channel itself is
  unchanged.
- brs-node reports a refused connection as a bodiless HTTP 503 (a Roku reports a negative cURL code). Both are
  treated as "can't reach the server".
- The brs-node `Video` node does not fetch HLS, so first frame, buffering, seeking, track switching, the
  next-episode countdown and progress saves during playback cannot be exercised there.
- Under that load the local test server once answered the recommendations request with a 500 (`database is
  locked` in `app/recommend.py`, with the server at idle I/O priority). The channel left that row out and kept the
  others; this was a test-environment condition, not a production finding.
- The machine ran at load average 25–75 during testing (other agents' emulators). brs-node's task threads then
  answered seconds late; one run hit its render-rendezvous timeout before payloads were shaped on the Task thread.

## Scorecard (Jellyfin for Roku = 5)

Rules from [apps/README.md](../README.md): a line without on-device evidence counts as 5 at most. Nothing has run
on a Roku yet, so **every line is capped at 5, and two lines are honestly below 5.** "After device check" is
what the evidence suggests once a Roku confirms it. It is not counted.

| # | Area | Score | Evidence today | After device check |
| --- | --- | --- | --- | --- |
| 1 | Setup and sign-in | **4** | Keyboard flow driven in brs-node, values remembered in the registry, silent re-login tested. Jellyfin has LAN server discovery and **Quick Connect** (approve a code from a signed-in device), which beats typing a password with a remote. | 4; 6.5 with the device-code server request |
| 2 | Home and browsing | **5** | Rows that Jellyfin lacks (recommendations, My List). Focus is drawn by the cards. Screenshots in brs-node; device frame rate not measured. | 6 |
| 3 | Title page | **5** | Artwork, overview, seasons and episodes with status, Resume / Play from start, My List, health warning, warm-up. No version picker (plays the largest copy); Jellyfin has one. | 5.5 |
| 4 | Press-to-picture | **5** | The session overlaps the metadata calls, the file is warmed, and resume skips the lookup. On loopback the session took 8–75 ms and the first fragment 0.33–0.36 s. Not measured on a Roku over the LAN. | 6 (to measure: `CS_METRIC press_to_picture_ms`) |
| 5 | Playback robustness | **5** | Server conversion, every audio track (new session), text subtitles, reconnect after a 404 or 401 (×4), 503 retry. Unverified: whether Roku's player accepts the server's **per-fragment `EXT-X-MAP`** cleanly. | 5–6 |
| 6 | Greedy cache | **5** | **None, the same as Jellyfin.** The Video node controls its own buffer, and no API sets its size. A channel's `tmp:` is small and in RAM, and `cachefs:` has no guaranteed size and can be evicted, so storing a whole film is not possible. See [Greedy cache on Roku](#greedy-cache-on-roku). | 5; maybe 6 with the proxy experiment |
| 7 | Seeking and controls | **4** | Roku's built-in trickplay (FF/RW ×3 speeds, ±10 s steps, instant replay). Since day 40 the channel sets the server's BIF, as Jellyfin 10.9+ does for its Roku client; the score stays 4 until a Roku shows the frames. | 6 once seen on a device |
| 8 | Continuity | **5** | Saves every 10 s, on pause, on Back and at the end. Resume, a next-episode countdown, Continue watching shared with the web (API tested). Saves during real playback are not seen yet. | 6 |
| 9 | Platform integration | **5** | Deep links (`contentId` + `mediaType`) open the title or play a file (title page checked in brs-node); `roInput` handles links while the channel is running. No Roku Search feed or "Continue Watching" integration; both need a published channel, and Jellyfin has neither. | 5 |
| 10 | Polish | **5** | Brand tile, gradient wordmark, icons and splash; plain-words empty and error states; large type for 10-foot viewing. Not seen on a TV yet. | 6 |
| | **Overall** | **4.8** | Target ≥ 6.5 with nothing below 5: **not met.** It needs a Roku for verification, plus the two server requests (lines 1 and 7). | about 5.8 (6.3 with both server requests) |

## Greedy cache on Roku

What is possible, from Roku's documented APIs. None of this is measured on a device yet:

- **Video node buffer:** set by the OS. The `Video` node has buffering status fields, but no buffer-size or
  look-ahead control. HLS on Roku typically buffers tens of seconds ahead, so a CPU spike or a link dip longer than
  that will stall, as Jellyfin does.
- **Channel storage:**
  - `tmp:` is RAM-backed scratch, typically tens of MB, and is cleared when the channel exits.
  - `cachefs:` persists between launches, but its size depends on the device, is not guaranteed, and the OS may
    evict it.
  - Neither holds a whole film (1–4 GB). A few minutes ahead (about 30–90 MB at 2–6 Mbit/s) could fit.
- **The only greedy path is a loopback proxy.** A Task would run a small HTTP server with `roStreamSocket` on
  `127.0.0.1` and serve a rewritten playlist to the Video node. It would fetch fragments from the server in order,
  one at a time and as fast as the link allows, into a ring buffer in `tmp:`/`cachefs:`, and serve them locally.
  This would be Roku's equivalent of the web player's `greedyFeed`, giving minutes, not the whole film. Unknowns
  that need a device:
  - whether the Video node accepts an `http://127.0.0.1` HLS source on current Roku OS;
  - socket throughput in BrightScript;
  - how much `tmp:` the device allows.

  It is the first experiment once a Roku is available.

## Day 22: Who's watching?

The channel keeps the people who linked it in its registry (`[{name, token}]`, each a code sign-in's Bearer token,
`POST /api/auth/device/poll` with `token: true`) and asks "Who's watching?" (`WhosScreen`) at start unless the person
chosen here used it in the last 30 minutes, after 30 minutes without a key, and from Home's **Switch person**. Add a
person (`AddPersonScreen`) shows the address and the code (no QR code). **Sign out** takes only this person off. Tokens
go as `Authorization: Bearer`; the saved password never signs in for a token person. An encoder stop while the NAS
can't ask its download client (`download_unknown`) is never "damaged". What differs from the TV web app and why, and
the tests: [docs/PLAY-NOW.md](../../docs/PLAY-NOW.md) "Day 22: Who's watching? on Android TV and Roku". Not yet run on
a Roku. Images: `images/person*.png` (`scripts/make-images.py`, `people()`).

## Day 23: play through a NAS drop

Family promise 1 on Roku ([docs/STREAMING.md](../../docs/STREAMING.md) "Day 23: Roku plays through a NAS drop"). A Video
node in `state = "error"` has already stopped (Roku's rule; no retry, timeout or buffer setting exists), so the
channel's part is what follows. A `/stats` probe with its own 4 s limit tells a NAS that doesn't answer from a session
that ended. While the NAS is silent: no DELETE, no new session, a probe every 2 s with no limit (Back leaves), and
"Can't reach your NAS right now. Going on from 10:00 when it answers..." once the node's film had run out
(`downloadedSegment`: the last arrived segment's end minus `position`; silent on the first miss when it held more
than 2 s). When the NAS answers with the session still there, the same session plays again from the frame reached.
The rule is `csDropAct` in `source/Api.brs`; tests in `tests/source/Day23Tests.brs` (27). Not yet run on a Roku:
`CS_VIDEO_ERROR ... ahead=` in the telnet log shows whether Roku stops before its buffer ends.

## Server requests

No server changes are in this PR. These would raise the scorecard:

1. **Device-code sign-in (line 1).** Two new endpoints:
   - `POST /api/auth/device/start`: returns `{device_code, user_code: "K7Q-4MP", verify_url, interval, expires_in}`.
   - `POST /api/auth/device/poll {device_code}`: returns `pending` until approved, then sets the session cookie
     and returns the CSRF token, like `/login`.

   The web app gains a page, `#/link`, where a signed-in user types the 6-character code (or scans a QR code that
   carries it) and approves "Sign in this Roku as <name>". The TV then shows the code and a QR code instead of
   three keyboard dialogs. The codes are short-lived and rate-limited, and each is used once. Jellyfin's Quick
   Connect is the model. The tvOS and webOS/Tizen apps would use it too.
2. ~~**BIF trickplay thumbnails (line 7).**~~ Done: the server builds the BIF from its scrub thumbnails
   (`trickplay.json` → `bif`, since 2026-11-16), and the channel sets `content.hdBifUrl`/`fhdBifUrl` since day 40
   ([docs/TRICKPLAY.md](../../docs/TRICKPLAY.md)).
3. **Nice to have:**
   - a `GET /api/media/{id}/hls` option for a single `EXT-X-MAP` (if the device check shows per-fragment maps
     cause a hiccup at fragment joins);
   - `display.duration` in `/api/playback` rows, so Continue watching can show minutes left without
     `playback-info`.

## Known limitations

- **Not run on a Roku** (see the scorecard). Playback, trickplay (including the day-40 BIF frames), subtitles, track switching, the next-episode
  overlay and progress saves during playback are untested.
- **No downloads from the TV:** titles not in the library say so; add them from the web or phone app. A title that
  is still downloading cannot be played on the Roku yet (the web app can, through the event-playlist path).
- **The password is kept in the channel's registry** so the channel can sign in again silently when the session
  expires. The registry is private to this channel on the device, but not encrypted. Signing out clears it.
- **Options key:** Roku OS may reserve `*` during playback for its own caption menu. Up opens the same track menu.
- **Row labels** are cut short when a row's first card is narrow (seen in brs-node; to check on a device).
- **Unit tests use a small runner, not Rooibos.** Rooibos needs a bsc plugin and a SceneGraph test scene; that is
  the next step for component tests on a device.

## Next steps

1. On a Roku: sideload; measure press-to-picture (`CS_METRIC`) on the LAN; check the per-fragment `EXT-X-MAP`
   HLS, seeking, audio switch, subtitles, the next-episode countdown and saves; take screenshots with
   `device.mjs screenshot`; then re-score.
2. Prototype the loopback greedy proxy and measure how many minutes it holds.
3. After the server request lands: a device-code sign-in screen (code and QR code). On the first Roku run, check that the BIF frames show while scrubbing.
4. Add a version picker on the title page, and play downloads that are still in progress through the
   event-playlist path.

## Layout

```
manifest, bsconfig.json, bslint.json
source/       main.brs (screen, deep links), Api.brs (pure helpers, tested), Http.brs (HTTP + session, Task
              threads), Screen.brs (requests, navigation, rows for screen components)
components/   MainScene (screen stack), tasks/ApiTask, screens/{SignIn,Home,Search,Title,Player}Screen,
              items/{Poster,Episode}Item
images/       brand icons, splash, wordmark, scrims, spinner (from scripts/make-images.py)
scripts/      build.sh, test.sh, drive.py, device.mjs, make-images.py, patch-brs-node.sh
tests/source/ Tests.brs (brs-node runner: unit + API-client tests)
```
