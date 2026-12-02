# Playback start latency ("always 3-5 s before Play")

Streaming team, 2026-11-20 (round-2 audit). The owner's complaint: pressing Play always takes 3-5 seconds before
the picture moves. This document records how the start was measured, where the time goes, what changed and what
is left. Code: `app/transcode.py`, `app/vod.py`, `app/warmup.py`, `app/routers/media.py`, and the playback engine
in `app/static/app.js` (`warmPlayback`, `openPlayer` → `load`, `greedyFeed`, `handoffLoader`).

## How it was measured

- **Browser runs** (`KIT/streaming/measure.py`, Playwright with Google Chrome): a fresh browser context per run
  opens the Library, opens the title sheet, waits (`dwell`, 4 s "warm" or 0.3 s "cold"), clicks Play/Resume and
  records, from an init script: the click, every `/api/media` and `/api/playback` fetch (start and headers),
  Resource Timing for hls.js XHRs (TTFB, end, size), every `SourceBuffer.appendBuffer` and its `updateend`, media
  events, and `requestVideoFrameCallback` for the first and the first *moving* frame (mediaTime advanced). The
  target metric is click → first moving frame. "Cold" runs resume at a random new offset (data not in the page
  cache). Profiles: desktop 1440×900; iPhone 13 emulation with the greedy cache switched on (the iPhone app's
  path: hls.js, whole-film VOD playlist, device fragment cache); the same with a phone link (CDP: 70 ms RTT,
  25 Mbit/s down, CPU ÷4). Member positions were read before and restored after every batch.
- **The real iPhone**, from the production access log (`docker logs clearstream-app`): request arrival times of
  an actual start plus the player's `start` diagnostic (sent 6 s after the first `playing`).
- **Server phases without a browser** (`KIT/streaming/srvphase.py`): `/hls` → first playlist (hold) → first
  segment, against two sandboxes built from base 8b6ddb3 (`:20026`) and from the checkout (`:20021`), run
  interleaved so both see the same host load.
- `uptime` was recorded with every run. **Load was not low**: 2-9 at the start, then 25-44 from 08:08 on
  (six unrelated niced `scripts/eco/run.mjs` bake jobs at ~90 % CPU each). Runs above load ~15 are inflated by
  CPU starvation of Chrome and are reported separately.

## Before: measurements

Live site, build 8b6ddb3, member account, click → first moving frame (ms):

| Profile | Case | Load | Result |
| --- | --- | --- | --- |
| Desktop Chrome | direct (Night of the Living Dead, MP4) | 7-9 | 398, 480, 530 |
| Desktop Chrome | remux (Nosferatu MKV, event HLS) | 7-12 | 780, 794, 813, 948 |
| Desktop Chrome | transcode (The General, MPEG-4 AVI, NVENC) | 6-11 | 948, 1148 |
| Desktop Chrome | resume at a random point, remux / transcode | 8-14 | 913, 930 / 997 |
| iPhone emulation + greedy | direct (played as remux fragments) | 6 | 697 |
| iPhone emulation + greedy | remux from start | 6-8 | 880, 4664 |
| Any profile | load 25-44 | 25-44 | 2.0-23.8 s (CPU starvation, not design) |

The **real iPhone app** (production log, 2026-11-19 03:53, Hallowmark resumed at 9 min, hls.js over
ManagedMediaSource, greedy cache with 14 fragments stored): click → `playing` ≈ **5.2 s**. From start (04:15,
media 346): ≈ 1.5-1.9 s. So the complaint is real on the phone and on resumes; desktop on a quiet host is ~1 s.

### Phase breakdown

Desktop remux from start (load 7): click → info+position fetched 22 ms → hls.js script 28 ms → `/hls` 11 ms →
first playlist held 107 ms → **second playlist fetch by hls.js** 7 ms → init + 4 segments (2 s each, 70 KB-1.4 MB)
by 396 ms → `playing` 397 ms → first frame 761 ms → moving 794 ms. Transcode: the first playlist was held **909 ms**
(NVENC start plus two 2 s segments), playing 1076, moving 1148.

Real iPhone resume (server arrival times):

| Step | At | Cost |
| --- | --- | --- |
| playback-info + position arrive | 0.07 s | 1 RTT (~70-80 ms on this phone) |
| `/hls` (VOD session, keyframe index from SQLite) | 0.16 s | 1 RTT + 2 ms |
| playlist #1 (154 KB: 1,180 fragments, each with its own `EXT-X-MAP` and token) | 0.29 s | 1 RTT + transfer |
| playlist #2, the same file again, fetched by hls.js | 0.36 s | 1 RTT + 154 KB |
| **first fragment request** (`init00095`) | **1.71 s** | **1.35 s on the phone**: the greedy feed waited for Cache Storage to open *and list the film's whole cache* before its first download, while hls.js parsed the playlist |
| init served | 2.27 s | 559 ms: a new copy encoder starts at the resume keyframe |
| media fragment requested | 2.53 s | 1 RTT (init and media are fetched one after the other) |
| next fragment requested | 4.63 s | **~2 s transferring the first 6 s fragment** (2-5 MB of copied 1080p) |
| `playing` | ≈ 5.2 s | append + decode |

## Causes (every serialized wait and fixed threshold)

1. **Serial round trips before the session**: Play fetched the plan and the resume point that the title sheet had
   fetched seconds earlier (`warmPlayback` only warmed the server's cache), then `/hls`, then the playlist.
2. **The first playlist was fetched twice** (the player's wait loop, then hls.js): +1 RTT, and +154 KB for the
   whole-film VOD playlist.
3. **Greedy feed gate**: `pump()` awaited `ready`, which opened the cache *and enumerated every stored key* before
   the first network request (1.35 s on the phone).
4. **Fixed startup thresholds on the server** (event HLS): the first playlist waited for 3 segments or 6 s past a
   resume (2 segments or 4 s from the start), although hls.js starts on one segment and the encoder runs many times
   faster than playback.
5. **First VOD fragment size**: 6 s fragments (`vod.SEGMENT_SECONDS`), copied at source bitrate; on a phone link the
   first one alone takes 0.5-2 s. Init and media are separate sequential requests.
6. **Encoder start**: ffmpeg + CUDA/NVENC start ≈ 0.55-0.9 s; copy start ≈ 0.3-0.6 s on the NTFS library disk.
7. hls.js was loaded only at Play (108 KB; cached after the first play), and hls.js waited for the MediaSource to
   open before requesting the first fragment (`startFragPrefetch: false`).
8. Warm-up read the first 32 MB of the file even for a resume, which never reads them.
9. Host load: at load 25-44 every phase stretches (Chrome itself is starved); not a design cause.

Not causes: `maxBufferLength` (does not gate the start), `initialLiveManifestSize` (already 1), `startPosition`
(already the resume point), the click handler (8-10 ms) and the session start on the server (2-12 ms).

## Changes

| Cause | Change | Where |
| --- | --- | --- |
| 1 | The title sheet's plan and resume point are handed to the next Play of the same file once, while under 60 s old (`warmStarts`, `takeWarmStart`); the sheet also preloads hls.js. | `warmPlayback`, `openPlayer` |
| 2 | `handoffLoader`: hls.js's first playlist load is answered with the text the player already fetched; later reloads go to the network. | `app.js` `handoffLoader`, `load` |
| 3 | The feed's first download waits only for the cache to open and asks storage for that one fragment (`storedYet`); the full listing finishes in the background. | `greedyFeed` |
| 4 | First event playlist released on one segment covering 2 s past the starting point (`HLS_STARTUP_SECONDS = 2`) or 2 whole segments. | `transcode.HlsSession.startup_ready` |
| 7 | `startFragPrefetch: true`. | `load` |
| 8 | `POST /warm?at=SECONDS` reads the container header plus 32 MB around the resume point's estimated byte (from the stored plan's duration; never probes). | `warmup._read_ends`, `media.warm`, `warmPlayback` |

Round-2 items fixed at the same time (all with tests in `tests/test_streaming_latency.py`):

- **P1, back-seek freeze**: a segment below the prune floor answers **410 Gone** at once (`HlsSession.floor`,
  `HlsSegmentGone`); the engine's hls.js error handler answers a 410 with `load(now())` immediately (CONTRACTS.md).
  The stall watchdog also restarts a seek that has been pending for 10 s.
- A request racing a DELETE answers 404 (was 422 "couldn't be converted").
- Reaper: sleeps until the next session's idle deadline, at most 5 s (`_reap_delay`): a crashed tab's encoder is
  freed at ~75 s instead of up to 90 s (88.5 s measured in the audit).
- Encode cap: a starting session is reserved in `_starting` before its encoder starts, so concurrent starts can no
  longer exceed `max_hls_encodes()`.
- Paused event sessions: hls.js `stopLoad()` 2 s after pause, `startLoad(-1)` on play or seeking (no more playlist
  reloads every second while paused; the 30 s keep-alive probe keeps the server session).
- Platform's requests: `warmup` library passes read SQLite in a thread; ffprobe and the keyframe lookup run on
  `jobs.probe`.

**Decision: "require ~10 s of media after a far seek"** conflicts with the start target, so it was not done: a seek
starts on the first segment like any start, and the buffer then fills ahead (`maxBufferLength` 30 s, the server
keeps 20 segments ready). The 5 s delivery stalls the audit saw came from host load on the Tailscale path.

## After: measurements

Server phases, sandbox before (8b6ddb3) vs after (checkout), interleaved, **load 37-44**, median ms (n = 2-4):

| Case | First playlist held, before → after | /hls → first segment received, before → after |
| --- | --- | --- |
| Remux (copy) resume, event | 568 → 424 (3 → 1 segments listed) | 932 → 765 |
| Remux from start, event | 265 → 222 | 655 → 717 (n = 1 after) |
| Transcode resume, event (NVENC) | 852 → 734 | 1090 → 996 |
| Transcode from start, event | 938 → 867 | 1110 → 1170 |
| VOD (iPhone path) remux / transcode resume | unchanged by design (server path untouched) | 1258 → 1722 / 1146 → 1291 (n = 2-3, noise at load 40) |

The client-side savings are fixed amounts per start and do not depend on load: one fewer round trip for the plan and
position (≈ 70-80 ms on the owner's phone), one fewer playlist fetch (≈ 1 RTT + 154 KB ≈ 120-150 ms on the phone for
a VOD playlist), and the feed's first request no longer waiting for the whole-cache listing (≈ 1.3 s measured on the
phone; emulated with an 800 ms listing in `tests/streaming_latency.cjs`, where the first request now goes out in
under 300 ms). Expected iPhone resume: about 5.2 s → about 3.3 s, still dominated by the first 6 s fragment.

**Not yet measured end to end after the change**: browser before/after runs at load 36-40 took 5-15 s for both
builds (Chrome starved), so they say nothing. Re-run when the host is quiet:
`cd KIT/streaming && ./compare.sh` (needs both sandboxes; before = `clearstream-team-sandbox-before` on :20026).

## Remaining limits and next steps

- **First VOD fragment transfer** (cause 5) is now the largest part of an iPhone start. Options, in order: fetch
  a fragment's init and media in parallel (saves 1 RTT per fragment); a shorter first fragment after the start
  point (needs the VOD fragment grid to allow it without changing every stored film's cache name); progressive
  hand-off of the first fragment's moof/mdat pairs to hls.js.
- The VOD playlist is 154 KB because every fragment has its own `EXT-X-MAP` and the playback token is repeated on
  every URI; a token-less playlist for cookie clients would cut it by about two thirds.
- Encoder start (0.55-0.9 s) is fixed per session; only reuse (warming a session at sheet open) would hide it, at
  the cost of an encoder per open sheet. Not done.
- Event `HLS_STARTUP_SECONDS = 2`: with a 2 s transcode segment, hls.js's first playlist reload comes ~2 s later;
  watch for a short `waiting` after the start on slow links (none was seen in the runs above).
- Not done this round: per-account conversion caps (security), hls.js worker (frontend-perf; needs on-device
  testing of ManagedMediaSource), per-run fragment ids so the device cache never joins two encoders' fragments
  (player's suggestion), trickplay `Renderer` file work off the event loop (platform lint allowlist).
- Tests: `tests/test_streaming_latency.py` (410, DELETE race, reaper delay, encode reservation),
  `tests/test_transcode.py` (startup gate), `tests/streaming_latency.cjs` (playlist hand-off, feed gate, warm start).

## Day 13: the first playlist lists two fragments

The startup rule above (item 4) changed on day 13 for the owner's "jumps, skips and jitter" P0. A first playlist with
one fragment made the player stop at 2.03 s, waiting for hls.js's next live reload (about 4 s later). The event-HLS
first playlist is now served once it lists 4 s past the start point or three whole segments; with only 2 s it is held
at most 1.5 s more (`transcode.HLS_STARTUP_AHEAD`, `HLS_STARTUP_HOLD`). Measured in desktop Chrome: answered in
305 ms instead of 204 ms, and no stop in the next 15 s, where there was a 1.7 s stop before. Details:
[STREAMING.md](STREAMING.md) "Day 13: smooth fragment joins (owner P0)".
