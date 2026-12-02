# Greedy playback cache

Status: implemented 2026-11-15. On by default in the app: the Expo shell, and since
2026-11-16 also the page installed to the iPhone Home Screen (`navigator.standalone` /
`display-mode: standalone`). A browser tab opts in under Settings → Player.

The first production diagnostic (2026-11-16) showed the owner watching from the Home Screen
web app (Safari user agent, no browser chrome) with `engine: native, greedy: false`: the
earlier "app only" check looked only for the Expo bridge, so the greedy path never ran there.

## Why

Clearstream is reached over Tailscale from phones and laptops. The link's throughput
comes and goes, and the NAS has CPU spikes (downloads, indexing, other viewers' encodes),
so a stream that only keeps 30–60 s ahead stalls whenever either dips. The owner chose
two differentiators against Jellyfin and Netflix:
- library health ([LIBRARY-HEALTH.md](LIBRARY-HEALTH.md));
- a greedy cache that collects as much of the film as it can, as fast as it can, while
  conditions are good.

## How it works

All of it lives in the shared web player, `app/static/app.js`, in the "Greedy cache"
section. The app is a WebView around the same page.

1. **Session.** A finished file always plays as the server's full-timeline VOD HLS
   (`/api/media/{id}/hls?native_vod=true`; see `app/vod.py`), on every platform.
   Files the browser could play directly are switched to the copied ("remux")
   stream, so the video is copied and only audio is converted.
2. **Feed** (`greedyFeed`).
   - Fetching: it parses the playlist and downloads fragments **one at a time, in
     order**, starting from the first fragment not yet stored at or after the playhead.
   - Order matters. The server's encoder serves the fragment after its newest one at
     once, and a request far from it counts as a seek (restarted encoder). Parallel
     requests could also make one request tidy keyframe pieces another is still
     joining.
   - Retries: a 503 ("still preparing") is retried after `Retry-After`, and a
     dropped connection with backoff. A 404 means the session ended (deploy, idle
     reaper): the player reloads at the same point, and the stored fragments are
     reused.
   - Pacing: the server's pacer pauses an encoder that is 8 fragments past the newest
     request. The feed keeps requesting, so the encoder runs at full speed until the
     film is done.
3. **Storage.** One Cache Storage cache per film
   (`clearstream-frag:<media id>-<mtime>-<audio/hevc/force>-<hash of the fragment
   durations>`).
   - The fragment plan is the same for every session of the same file, so stored
     fragments survive reloads, server restarts and closing the app.
   - An index in `localStorage` (`clearstream.cache.index`) records bytes and last
     use per film.
   - The newest fragments are also kept in a small memory map.
4. **Player.**
   - hls.js plays the session with a custom fragment loader (`greedyLoader`) that
     asks the feed. Playlists use hls.js's own loader.
   - On iPhone this is WebKit's ManagedMediaSource (iOS 17.1+); on desktops it is
     Media Source.
   - hls.js keeps only 30 s (90 MB) in memory, because depth comes from storage.
   - A seek is a plain `currentTime` change. In the stored part it is instant; elsewhere
     the feed drops the prefetch in flight (when hls.js aborts its load) and fetches the
     target next.
5. **Scrubber.** Stored ranges are drawn as a lighter band on the progress bar
   (`--cached` on `.player-seek`).

## Space

- **Budget:** Settings → Player → "Space for downloaded video", 1–32 GB, default 4 GB.
- **Eviction:** when a fragment would exceed the budget, the least recently watched
  other films are removed whole.
- **Full:** if the current film alone fills the budget, or the browser's quota refuses a
  write, the feed stops storing. It keeps only a short run ahead in memory (about 60% of
  96 MB) and follows playback.
- **Clear downloaded video** removes everything. The app asks for persistent storage
  (`navigator.storage.persist()`), so iOS is less likely to purge it.
- An index entry without its cache, or the reverse, is discarded, because its size is
  unknown.

## When it is not used

- Files that are still downloading. They use the partial-file event path.
- Audio items.
- Files the server cannot convert.
- Browsers without Media Source (iPhones before iOS 17.1). Apple's native HLS player
  is used as before.
- The setting is Off, or "In the app, not in a browser tab" in a Safari or desktop tab.
- **Failed starts:** a fatal media error before the first frame plays that file the
  normal way.
  - Once any greedy stream has played on the device, a failure is treated as the
    file's problem and nothing is remembered.
  - Before that, the first failure on an iPhone retries without AirPlay's alternative
    source. Two failed starts switch greedy off for that browser version
    (`clearstream.cache.failed`).
  - Changing the setting clears these marks.

## AirPlay

ManagedMediaSource data cannot be sent to a receiver. With greedy on, the player adds
the session's HLS playlist as an alternative `<source>` and enables remote playback, so
WebKit can hand the receiver that URL, which carries its playback token. The receiver
still has to reach the tailnet address (Tailscale on the Apple TV).

## Validation (2026-11-15)

- `node --test tests/greedy_cache.cjs`, 8 tests:
  - default on in the app and off in a browser, and the failed-device flag;
  - cache names stay stable across sessions and tokens;
  - sequential in-order download into storage, with no refetch on reopen;
  - a seek aborts the prefetch and fetches the target next;
  - a released loader no longer pulls the download back;
  - 503 retry, and a 404 calls `onDead` once;
  - space: older films evicted first, then a short in-memory run that follows
    `position()`;
  - the hls.js loader serves from the feed and releases on abort.
  - Full suite `node --test tests/*.cjs`: 72/72.
- Real Chrome (headless, H.264) against a local server with a synthetic 4-minute MKV
  (copied video, AC-3 to AAC):

  | Check | Result |
  | --- | --- |
  | First frame | 2.55 s |
  | Whole film stored | within 15 s (80 entries, 196 MB) |
  | NAS fragments blocked, seek to 3:20 | 0.64 s |
  | NAS fragments blocked, seek back to 0:30 | 0.63 s |
  | Playback while offline | continued, audio decoded |
  | New sessions during those seeks | 0 |
  | Reopen: first frame | 0.17 s |
  | Reopen: network fragment requests | 0 |

- Real Chrome with a 7-minute MPEG-4 Part 2 + AC-3 MKV (video re-encoded):

  | Check | Result |
  | --- | --- |
  | First frame | 2.46 s |
  | Seek into the undownloaded part (5:30) | 1.28 s |
  | Seek back into the stored part | 0.68 s |
  | Server sessions | 1 |
  | Stored ranges on the scrubber | 0–16% and 79–100% |

- Found on the way: the server copied MP3 audio into HLS fMP4, which hls.js and Chrome
  reject; Apple's HLS spec does not list MP3 in fMP4 either. `transcode.hls_args` now
  converts MP3 to AAC for HLS (`test_hls_converts_mp3_audio_that_progressive_copies`).
  Before this, old AVI rips with MP3 audio could not play on the hls.js path.

## Picture in Picture and first picture (2026-11-16)

**PiP froze after 45–60 s with the audio still playing** (owner, Expo Go on iOS 18.7,
Larkspur S03E02, `engine: mms`, `greedy: true`). The server log showed the page going
hidden at 20:29:17. The feed kept fetching until 20:29:38, then made no request at
all until the owner reopened the app at 20:30:21. iOS pauses the web view's
JavaScript about 20 s after the app leaves the screen. Picture in Picture keeps
playing what is already in the ManagedMediaSource buffer, and on screen hls.js keeps
that buffer to `maxMaxBufferLength: 60` seconds. Once the buffer ran out, the picture
froze while the audio played on.

Fix: the player switches hls.js to `GREEDY_DEEP_BUFFER` (900 s) whenever the video is
in Picture in Picture or the page is hidden. It switches back to `GREEDY_BUFFER`
(30/60 s) on return. The fragments come from device storage, so the deeper buffer
fills within the seconds JavaScript still runs. If iOS refuses more (a quota error),
hls.js lowers `maxMaxBufferLength` itself instead of failing.

This is a mitigation. PiP now lasts as long as iOS lets the buffer grow, not
indefinitely. Playback that survives any length in the background needs Apple's own
player fetching on its own, which means the native-HLS path or a real iOS build
with background audio. Expo Go's settings cannot be changed.

**What delays the first picture.** Timings for the same Play, from the access log:

| Step | Time |
| --- | --- |
| Play → `playback-info`/`display` answered | 1.2 s |
| `/hls` session: keyframe index, then "Ambiguous … using exact interval encoding" | 12.5 s |
| Playlist → first `init00000` request (hls.js setup, opening the feed's storage) | ~1 s |
| First fragment encoded (GPU) | 1.3 s |
| First picture | ≈ 17 s after Play |

The greedy cache's own share is about 1 s. Most of the wait is the server's keyframe
index. Earlier attempts on the same evening waited the full 20 s budget each time,
while a 128 s library scan held the disk. That is fixed by storing indexes and
capping Play's index wait at 3 s (`docs/IOS-PLAYBACK.md`, "Long films").

A **resumed** greedy start had a second cost: the feed began downloading at fragment
0. The server treats a request before its encoder's start as a seek, so the encoder
restarted at 0 and then again at the fragment hls.js asked for. The player now calls
`feed.position(localStart)` before `feed.start()`.

## Start priority (2026-11-16)

Several viewers downloading ahead share one library disk and one GPU, so one
viewer's download-ahead could slow another person's first picture. Pressing Play
now goes first:

- The feed marks a download as `X-Clearstream-Ahead: 1` when the player is not
  waiting for that fragment and it is past the next one at the play position.
  Fragments the player is waiting for are never marked.
- `vod.starting()` is true while a Play request is still preparing its session
  (keyframe index, first encoder). It stays true until the new session has served
  `STARTED_FRAGMENTS` (2) media fragments, or for at most `START_PRIORITY_SECONDS`
  (15 s), so an abandoned start does not hold anyone back.
- Meanwhile `vod.file(..., ahead=True)` answers marked requests from other sessions
  with 503 and `Retry-After: 1`, unless the fragment is already prepared. The
  feed's existing retry waits and asks again.
- What anyone is watching is unaffected: their buffer is 30 s or more ahead of
  the screen, and the hold lasts a few seconds.

Tests: `test_someone_starting_a_film_goes_before_other_viewers_download_ahead`
(`tests/test_vod.py`), the route check in
`test_native_vod_routes_keep_ranges_auth_and_full_duration`, and "downloads ahead
are marked…" in `tests/greedy_cache.cjs`.

## Live audit changes that touch this path (2026-11-17)

Details in [STREAMING.md](STREAMING.md#start-speed-and-player-fixes-live-audit-2026-11-17). For the greedy path:
`GREEDY_BUFFER` and `GREEDY_DEEP_BUFFER` are unchanged (the `maxBufferLength` raised from 12 to 30 s is the
non-greedy hls.js path). A closed tab now ends its session at once (`DELETE` with `fetch` `keepalive` on
`pagehide`), while native-VOD sessions keep their 180 s idle timeout. Subtitles, scrub thumbnails and the health
note wait for the first frame, so they no longer compete with the first fragments.

## Not yet verified / limitations

- **Not yet verified on the physical iPhone:**
  - ManagedMediaSource in Expo Go's WKWebView;
  - Cache Storage quota;
  - AirPlay through the alternative source;
  - Picture in Picture and background playback beyond the deep buffer (above).
    ManagedMediaSource lets WebKit pause fetching (`endstreaming`), and hls.js then
    waits for `startstreaming`. Since day 25 only the deep buffer takes that pause; under the 30 s cap the player
    buffers on, held at the cap ([STREAMING.md "Day 25: the WebKit start wedge and its
    buffer"](STREAMING.md#day-25-the-webkit-start-wedge-and-its-buffer)). That section's front eviction was later
    found to be a WebKit playhead race, now caught by a fresh load ([STREAMING.md "Day 25 P0: WebKit's playhead
    race"](STREAMING.md#day-25-p0-webkits-playhead-race)).

  Server logs show what the phone did: `player diagnostic` lines carry `engine`,
  `greedy` and `cached_fragments`, and a `greedy_failed` event when it fell back.
- **Web performance:** the owner asked to focus the greedy path on apps; browsers
  default to off. A desktop app wrapping the same page could default it on, as the
  iPhone shell does.
- **Throughput:** the download is one request at a time, so on a high-latency link it
  is bounded by one TCP stream. Parallel fetches would need server changes (tidying
  and restart rules in `app/vod.py`).
- **Server CPU:** for files whose video must be re-encoded, the greedy feed keeps the
  encoder busy until the film is done. A copied stream costs only audio encoding.
- **Seams:** fragments from different server encoders can sit side by side in storage
  (after seeks). Media Source handles the tiny seams at those joins; Apple's native
  player did not, which is why `app/vod.py` purges other runs server-side.
