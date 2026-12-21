# Scrub thumbnails (trickplay)

Status: implemented 2026-11-16 (server, web player). Day 40 (2026-12-12): the TV web app (LG, Samsung, and
Android TV / Google TV / Fire TV through its WebView shell) shows the frame in its seek bubble, checked on the
Nebula; the Roku channel sets the BIF, not yet run on a Roku. The Android phone's native seek bar has none yet. See
[What each client changes](#what-each-client-changes).

While someone drags the scrubber, or hovers over it with a mouse, the player shows the frame at that time in a
bubble above the bar. The server renders a frame every 10 s of each film once, in the background, as a few
sprite sheets plus a JSON index, and builds Roku's BIF file from them on request. It lifts scorecard line 7
(seeking and controls) of the TV clients in [`apps/README.md`](../apps/README.md); Jellyfin 10.9+ has the same
feature.

Code: [`app/trickplay.py`](../app/trickplay.py) (renderer, cache, queue), endpoints in
[`app/routers/media.py`](../app/routers/media.py), the bubble in `app/static/app.js` (`trickplayTile`,
`scrubTipLeft`, `scrubTimeAt` and the player's `showTip`).

## Format

| | Value | Why |
| --- | --- | --- |
| Interval | 10 s | Jellyfin's and Roku's usual spacing: 720 frames for a 2-hour film |
| Tile | 320×180 JPEG, `-q:v 6` | Roku's HD BIF size; drawn at 192×108 (144×81 on phones), so it stays sharp on 2× screens. Other aspect ratios are letterboxed into the tile (black bars), so every tile has the same place in the grid |
| Sheet | 5×5 tiles = 1600×900 | 250 s of film per sheet. A 1600×900 image decodes to ~5.8 MB of memory; 10×10 sheets (3200×1800, ~23 MB decoded) are risky on TV browsers that hold several at once |
| Size | ~6–10 KB per tile | ~5–7 MB of sheets for a 2-hour film (measured below) |

Frame *i* shows time *i* × 10 s (the web player shows the frame nearest the scrub time) and lives in sheet ⌊*i* / 25⌋ at column *i* mod 5, row ⌊(*i* mod 25) / 5⌋.

### `GET /api/media/{id}/trickplay.json`

```json
{"version": 1, "interval": 10, "width": 320, "height": 180, "columns": 5, "rows": 5, "count": 42,
 "duration": 420.0,
 "sheets": ["/api/media/7/trickplay/3f2a…/0.jpg", "/api/media/7/trickplay/3f2a…/1.jpg"],
 "bif": "/api/media/7/trickplay/3f2a…/hd.bif"}
```

- `200` when rendered. `Cache-Control: private, no-cache` (the index must be re-read when the file changes).
- `202 {"status": "queued" | "rendering" (+ "progress": 0..1) | "waiting" (+ "reason")}` with `Retry-After: 60`
  when not rendered yet. **Asking queues the file ahead of the background sweep.**
- `404` for audio, unknown media, files that could not be rendered (`detail` says why), or when switched off.
- Needs a session (cookie, or `Authorization: Bearer` for device sessions; [DEVICE-SIGNIN.md](DEVICE-SIGNIN.md)).

### `GET /api/media/{id}/trickplay/{key}/{n}.jpg` and `…/hd.bif`

`key` is a hash of the file's root, path, size and modification time, so the URLs change whenever the file does
and are served with `Cache-Control: private, max-age=31536000, immutable`. A stale key answers `404`. Session
auth as above. Not gzipped.

### BIF (Roku)

Roku's trickplay container, built from the sheets the first time it is asked for (ffmpeg `untile` cuts them back
into frames) and then kept beside them:

| Offset | Size | Field |
| --- | --- | --- |
| 0 | 8 | magic `89 42 49 46 0D 0A 1A 0A` |
| 8 | 4 | version, `0` (all integers little-endian uint32) |
| 12 | 4 | number of images *N* |
| 16 | 4 | timestamp multiplier in ms: `10000` here (0 would mean 1000) |
| 20 | 44 | reserved, zero |
| 64 | 8 × (*N* + 1) | index: (timestamp, absolute offset of the JPEG) per image; timestamp × multiplier = ms. The last entry is (`0xFFFFFFFF`, end of data) |
| … | | the JPEGs back to back |

Here entry *i* is (*i*, offset), meaning *i* × 10 s. `trickplay.read_bif` parses it (used by the tests).

## Rendering

- **Keyframes only.** ffmpeg decodes with `-skip_frame nokey`, so only a fraction of the frames are decoded
  (typically one every 2–5 s), then `fps=1/10:start_time=0:round=up` picks, for each 10 s grid time, the last
  keyframe at or before it (`round=up` measured against a clock-burned test file: 0→0, 10→9, 20→18, 30→30; the
  default `near` picked the *next* keyframe, up to a GOP late). A frame can therefore be up to one keyframe
  interval early, never late. The demuxer still reads the whole file once.
- **GPU when NVDEC works.** `gpu.ready()` (app/gpu.py) reports whether NVDEC + `scale_cuda` passed its self-test,
  and `gpu.GPU_DECODE` whether this codec/pixel format can be decoded there. Then: `-hwaccel cuda`, keyframes
  decoded and scaled on the GPU, `hwdownload`, letterbox pad on the CPU. NVDEC only: no NVENC session is used,
  so viewers' encoder slots are untouched. If the GPU run produces nothing, that chunk and the rest of the file
  are rendered on the CPU (`bilinear` scale, 2 threads).
- **Low priority.** Every ffmpeg runs under `nice -n 19 ionice -c 3`.
- **Only while nobody is watching.** Before each file, and every 2 s while ffmpeg runs, the renderer asks
  `health.busy()` (the library-health monitor's rule: a library scan, an HLS/VOD session used in the last 60 s,
  a conversion, or a progress save in the last minute). If someone starts watching, ffmpeg is killed at once.
- **Resumable chunks.** A file is rendered in runs of 30 frames (5 minutes of film) into `<key>.work/`; each
  finished chunk leaves a marker, so an interrupted render continues where it stopped. Missing frames at the very
  end (no keyframe after the last grid time) repeat the previous frame so the index always equals time / 10. When
  all chunks are done, ffmpeg `tile=5x5` assembles the sheets, `index.json` is written, and the folder is
  renamed into place atomically.
- **Order.** Files someone opened (asked for `trickplay.json`), newest request first; then a sweep of the whole
  library, newest files first. Files still downloading (written in the last 5 minutes, or an unfinished torrent)
  wait, as in library health. A file that cannot be rendered (no video, unreadable) gets a failure mark for 7
  days, so it is not retried on every pass.

## Storage and eviction

- `CLEARSTREAM_TRICKPLAY_PATH` (default `CACHE_DIR/trickplay`, i.e. `/data/cache/trickplay`), one folder per file
  version: `index.json`, `0.jpg`…, and `hd.bif` once a Roku asked for it.
- **Budget** `CLEARSTREAM_TRICKPLAY_BUDGET_MB` (default 1024). Least recently used folders go first; "used" is the
  `index.json` modification time, refreshed at most hourly when `trickplay.json` is served.
- **The sweep never evicts.** It only fills free budget, and stops when the next file would not fit. A file
  someone opened may evict the least recently used renders to make room. So a full budget holds the films people
  actually open, not whatever the sweep reached last.
- **Free disk.** Nothing is rendered while the cache disk has less than `CLEARSTREAM_MIN_FREE_BYTES` free (the
  same 5 GB floor downloads keep).
- Partial renders older than 7 days (the file changed or vanished) are removed at startup.

Settings: `CLEARSTREAM_TRICKPLAY_ENABLED` (default `true`; `false` stops the worker and makes the endpoints answer `404`),
`CLEARSTREAM_TRICKPLAY_SWEEP` (default `true`; `false` renders only files people open),
`CLEARSTREAM_TRICKPLAY_BUDGET_MB`, `CLEARSTREAM_TRICKPLAY_PATH`.

## Web player

- The player asks for `trickplay.json` when it opens a finished video (not while it downloads). No answer, a
  `202` or a `404` just means no pictures: the bubble still shows the time.
- **Mouse:** hovering over the bar shows the bubble (frame + time) under the pointer; it hides when the pointer
  leaves. **Touch and drag:** the bubble follows the thumb while dragging and hides on release. Keyboard
  scrubbing shows it too.
- The bubble is a `background-image` of the sheet with a computed `background-size`/`-position`, so moving
  across a sheet costs no network and no image decode. Sheets are loaded once per player through `Image`
  objects; the next sheet is fetched before it is needed, and the bubble keeps the previous frame until a new
  sheet has loaded, so it never flashes empty. It is kept inside the bar at both ends.

## Validation

Automated (`tests/test_trickplay.py`, 20 tests; `tests/trickplay_scrub.cjs`, 14 tests):

- tile fitting (16:9, 2.40:1 letterbox, 4:3 pillarbox), frame positions, cache keys follow size and mtime;
- BIF byte layout and round trip, JPEG splitting;
- LRU eviction honours `keep` and never touches partial renders; failure marks expire;
- ffmpeg arguments for CPU and GPU (keyframes only, `round=up`, `scale_cuda` + `p010le` download for 10-bit);
- a real render with ffmpeg: 65 s → 7 frames, one 1600×900 sheet, BIF of 7 320×180 JPEGs;
- a viewer arriving mid-render stops ffmpeg at once (`Deferred`), keeps finished chunks, and the next render
  resumes with the remaining chunks only;
- a failing GPU decode falls back to the CPU; an unreadable file is `Unavailable`;
- the API: `202` then `200`, sheet and BIF responses with immutable caching and no gzip, stale keys and odd names
  `404`, audio/unknown `404`, failure marks `404`, switched off `404`, session required;
- the queue: an opened file jumps the sweep, `run_once` renders both, the sweep stops at a full budget while an
  opened file evicts, a busy server defers the queue;
- the bubble maths: tile choice and offsets at full and half size, the edges, pointer-to-time mapping.

Headless Chrome, 2026-11-16 (system Chrome via Playwright), against a throwaway local server
(`PORT=$(appdir port clearstream-trickplay-test)` = 20013; CPU only with `CLEARSTREAM_GPU=off`, so the
production GPU was not touched) with synthetic media made by ffmpeg: "The Clock" (7 min, 1280×720 H.264, the
time burned into the picture) and a 1920×800 scope episode.

Results (screenshots and `report.json` stayed in the agent's scratchpad; not committed):

| Check | Result |
| --- | --- |
| First open of "The Clock" | `trickplay.json` → `202 queued`; the file jumps the queue |
| While the player was open, and 60 s after closing it | `202 waiting` ("someone is watching"); nothing rendered |
| Render after the server went idle | the 200 s scope episode and the 7 min film rendered back to back in ~6 s (CPU, keyframes only); `200` on the next poll |
| Index | `count` 43, 2 sheets for 420 s; scope episode 20 frames in one sheet, letterboxed 320×132 inside the 320×180 tiles, each frame exactly on its 10 s mark (keyframes every 5 s) |
| Sizes | sheets 166 KB + 125 KB for 43 tiles (≈6.8 KB/tile) → ≈5 MB for a 2-hour film; BIF 297 KB for 43 frames; 588 KB for the film's folder with its BIF |
| Sheet response | `image/jpeg`, `private, max-age=31536000, immutable`, no gzip |
| BIF | magic correct, 43 images |
| Desktop hover (1440×900) | the bubble shows frame + "2:56" under the pointer (background offset `-384px -324px` = column 2, row 3 at 0.6 scale); hides when the pointer leaves; stays inside the bar at both ends (bar 20–1371 px, bubble 20–212 and 1179–1371) |
| Hover cost | 60 pointer moves across the bar: handler 1.4 ms median, 1.8 ms max (no network after the sheets loaded) |
| Phone drag (390×844, touch through CDP) | the bubble with frame follows the thumb ("4:26"), inside the screen (145–289 of 390 px), hidden on release |
| Console errors | none, apart from the expected `404` of a deliberately wrong TV code |

Device sign-in in the same run: the code link while signed out showed "Sign in to link your TV" and continued to
the confirmation after sign-in; poll `428` before, `200` with cookie and token after approval, `410` on reuse;
the Bearer token read `/api/media` (`200`) and saved progress without a CSRF header (`204`); a typed lower-case
code without the dash was formatted to `HFM-C9C`; Deny gave the TV `403`; a wrong code showed "That code isn't
valid…"; Settings → Devices listed the TV, and its Sign out made the Bearer token fail (`401`).

Cost of keyframe-only decoding, same 7-minute 720p H.264 file (keyframe every 4 s), run by hand:

| Command | Wall | CPU (user) |
| --- | --- | --- |
| keyframes only, CPU (what the renderer runs) | 0.50 s | 0.47 s |
| keyframes only, NVDEC + `scale_cuda` (RTX 2080 SUPER, decode only) | 0.88 s | 0.25 s |
| every frame decoded, CPU (`fps=1/10` without `-skip_frame`) | 7.65 s | 14.42 s |

On this small file the GPU's start-up (~0.5 s) outweighs its gain; on 4K HEVC sources the decode dominates and the
GPU path keeps the CPU free.

## What each client changes

- **`apps/tv-web` (LG, Samsung, Android TV) — done day 40.** The player asks for `trickplay.json` once per
  viewing, 4 s after the picture first plays, so it never sits in front of Get & play or the first frame. It
  does not ask for a download still in progress or when playback-info says `trickplay: false`. On `200`,
  ◀/▶ put the tile for the seek target above the time in the existing bubble (`.scrub-bubble.with-thumb`,
  288×162, `CS.trickplayTile`, the web player's maths). The sheet for the target and the next one in the
  direction of travel load as `Image`s (at most 3 held, `CS.TrickplaySheets`). Opening the OSD preloads the
  sheet around the current position. Until a sheet is in, the bubble keeps the last frame drawn, or shows no
  picture. A `202`, `404` or `401` leaves the bubble exactly as before (a `401` here never signs out), and the
  next opening asks again. Seeks are unchanged: the same session asks and positions with or without thumbnails
  (`apps/tv-web/tests/trickplay40.test.js`, which renders the player and requires no console errors). Android
  TV / Google TV / Fire TV get this through the WebView shell (`apps/android`, day 26). Checked on the Nebula
  (Android TV, WebView): real frames for *Dazed and Confused* while scrubbing.
- **`apps/roku` — done day 40, not yet run on a Roku.** After the first play, the channel asks for
  `trickplay.json` once (`csRequestOnce`, so a `401` keeps the sign-in). On `200` it sets `content.hdBifUrl` and
  `fhdBifUrl` (the same file) to the `bif` URL. The content's `HttpHeaders` already carry the session's
  `Authorization: Bearer` or cookie (`csMediaAuthHeader`), and later sessions (reopens, track switches) keep the
  BIF. A `202` or `404` changes nothing. Two things are unverified until a device test: whether Roku honours a BIF
  URL set after playback has started, and whether every Roku OS version sends the content's `HttpHeaders` with the
  BIF request.
- **`apps/android` phone UI — still to do**: ExoPlayer has no built-in sprite support; show the tile in the seek
  bar's preview (e.g. a custom `TimeBar` listener drawing a `Bitmap` region of the sheet).

## Limitations

- A file is rendered only while nobody watches anything, so the first viewing of a new film usually has no
  thumbnails; the next one does. Busy evenings delay the sweep to quieter hours.
- Frames are keyframes, up to one keyframe interval (typically 2–5 s, at worst ~10 s) before the time shown.
- The whole file is read once per render (keyframe-only decoding saves CPU, not disk reads). On the NAS's NTFS
  disk a 4 GB film takes a few minutes of idle-priority reading.
- The BIF is built from re-encoded sheet tiles (slightly softer than the original frames).
- No per-chapter or per-version selection: one set per file version.
- GPU rendering was not exercised on the production machine in this work (the local check ran CPU only to keep
  the production GPU free); the GPU arguments are unit-tested and were run once by hand (above).
