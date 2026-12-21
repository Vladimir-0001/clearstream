# Remote user-flow performance (2026-10-29)

A full phone-style flow against the live deployment (https://nas.example.ts.net):
browse, search for an obscure film, choose a release, download, play, and seek.

## Method

- The owner's iPhone was online on Tailscale (direct over cellular, measured RTT 41 ms with
  `tailscale ping`). iOS cannot act as an exit node, so the phone link was emulated instead:
  Google Chrome (headless, Playwright) with a 390x844 mobile viewport and Chrome DevTools network
  throttling of 70 ms latency, 20 Mbit/s down and 5 Mbit/s up.
- Chrome plays through hls.js. Safari's native HLS path (what the iPhone uses) was not exercised.
- Signed in as the administrator with a temporary session that was deleted afterwards.
- Title: Zor-kan-zor! (1986, tt8100019).

## Results

| Step | Measured | Notes |
|---|---|---|
| Home, first real title card | 0.5 s | Posters above the fold painted at 0.56 s. 600 KB total. |
| Search "Zor-kan-zor" | 1.2 s | Correct film first; the result list is padded with unrelated popular films. |
| Title details open | 0.06 s | Instant. |
| Release choices after "Download to watch" | ~1 s | 4 verified releases from 1337x. Bitmagnet showed a raw "Indexer returned HTTP 502" while it restarted. |
| Confirm download to first progress | 12.6 s | POST /api/torrents/from-result waits while Rackett resolves the 1337x link to a magnet. No feedback in the meantime. |
| 2.5 GB download | ~5 min | ~10 MB/s through the VPN with 7-11 seeders. |
| Download complete to Play visible | **823 s before the fix** | Nothing rescanned on completion, and the 15-minute scan failed with "database is locked". |
| Resume, to first moving frames | 2.6 s (4.7 s from a cold start) | AC3 audio converted, H.264 video copied. |
| Seek to 1:00:00 with the scrubber | 4.8 s | New transcode session at the target time. |

## Problems found and fixed

1. **Library scan held the SQLite write lock while walking the disk.** `MediaIndexer.scan` opened a
   transaction, then stat'ed every file and looked up posters on the NTFS downloads share. From the
   first upsert on, every other writer waited; after the 5 s busy timeout they failed with
   "database is locked". 64 of 71 such errors in the previous 24 h came from the per-request
   last-seen update in `AuthService.get_session`, which turned ordinary requests, including HLS
   playlist and segment fetches, into HTTP 500s. Now the scan collects rows first and writes them in
   one short `BEGIN IMMEDIATE` transaction.
2. **Last-seen bookkeeping could fail a request.** The update now uses a 250 ms busy timeout and is
   skipped (logged as a warning) when the database is locked.
3. **Commits fsynced on a stalled root disk.** Connections now use `synchronous=NORMAL`, the standard
   setting for WAL: commits no longer fsync, only checkpoints do. A power cut can lose the most
   recent commits but cannot corrupt the database.
4. **A finished download stayed unplayable until the next periodic scan.** `GET /api/torrents`
   (Downloads page) now starts a scan when a torrent completed after the last scan, as the title
   status endpoint already did. Both go through `MediaIndexer.scan_soon()`, which allows at most
   one triggered scan every 20 s.

Tests: `tests/test_security_resilience.py` and `tests/test_indexer_trigger.py` (all 3 fail against the
previous code). Full suite: 244 passed, 3 skipped.

## Host conditions observed

- I/O pressure on the host was 87-100% (`/proc/pressure/io` full avg300 86.7) with 94% iowait during
  part of the test. The main writer was the Gitea Actions runner (dind) running `cargo test` for
  Rackett on the 99%-full encrypted root disk. The desktop offload rsync
  (`/var/lib/desktop-offload-20261028`) was paused (SIGSTOP) and not involved. The disk stalls come
  and go: the first home load took 0.5 s, the next attempt did not finish its load event in 30 s.
- Clearstream's database lives on that root disk (`volumes/data`). The fixes above reduce how often
  a stall turns into an error, but a long checkpoint or commit stall can still delay writes. One
  playback-position save returned 500 after 5.3 s during the test.

## Recommendation rule (changed)

The weighted score let an 80-point penalty for non-English audio bury the original-language
release: for Zor-kan-zor the 11 GB, 3-seeder DTS release was recommended over a 2.5 GB, 11-seeder
1080p release with the original Russian audio. The recommendation is now four plain rules
(`group` in `app/releases.py`):

1. Skip cams, releases nobody is sharing, and audio in neither English nor the film's own language
   (taken from the first production country; US/UK/unknown means English only).
2. If some releases have 5+ seeders, only consider those.
3. Take the best resolution up to 1080p; 4K only when nothing else is left.
4. Of those, the smallest file, because it starts soonest.

Each quality card is led by its release under the same ordering. The old `score` remains only as a
tie-breaker in the library completion plan.

## Remaining gaps to a streaming-service feel (not changed)

- ~~No play while downloading~~: done, see [STREAMING.md](STREAMING.md).
- **Twelve silent seconds after confirming a download** while the magnet is resolved; the confirm
  dialog plus rights checkbox is a second step between choosing and watching.
- `/api/entertainment/title/movie/tt22504932` returns 502 on every search for this title (upstream
  metadata for one result card), and indexer errors are shown verbatim.
- Startup waits for three 2 s segments; seeks start a new session (4.8 s). Lower is possible for
  copied video.

## Rollback

`docker tag clearstream-nas:before-sqlite-stall-20261029 clearstream-nas:rackett-compat-20261028`
then `docker compose up -d --no-deps app` in the source directory.

## Transfer and responsiveness audit (2026-10-29, evening)

The starting point is deployed PR #1 at `c31cbac`. Its full baseline suite passed
261 tests (3 skipped). This update incorporates that playback work and fixes the
review findings before integration; PR #1 alone is not suitable for deployment.

### Findings and changes

- A cold, signed-out browser transferred about 512 KB of encoded UI assets: font
  351,777 bytes, HLS 108,072, app JS 37,220, styles 13,338. The HLS script blocked
  HTML parsing even at login. It now loads once, on demand, only for converted
  playback without native HLS; failures permit a retry and player cancellation
  prevents orphan session creation. Direct and native playback need no library.
- Asset hashing replaced only the literal `?v=3`, leaving JS/styles on fixed
  versions. `app/assets.py` builds content fingerprints for every bundled asset,
  including CSS/font and JS/HLS dependencies. Current fingerprint URLs receive
  one year of immutable public caching; bare/stale versions revalidate. HTML
  remains `no-cache`, authenticated APIs `no-store`. Conditional asset reads
  return 304. UI bytes are held in memory at startup to avoid disk contention.
- Inter's Latin subset is 105,416 bytes instead of 352,240 on disk (70% smaller).
  It preserves variable weights; other scripts use the original licensed font.
  Both URLs are fingerprinted and the preload matches the CSS font URL.
- Merely rendering/scrolling visible cards started title and indexer searches.
  Limiting the number of short `wait=0` requests did not limit the long provider
  searches they spawned. This behavior is removed; 200 ms of pointer/focus intent
  warms one deduplicated search. Hidden/data-saving tabs do no speculative work.
- Downloads used a 3 s interval that overlapped slow requests. Polling now schedules
  after completion, aborts on navigation, ignores obsolete responses, pauses while
  hidden, backs off errors to 30 s, and queues a single refresh after mutations.
- qBittorrent torrents/transfer reads are shared for one second and coalesced across
  consumers, then enriched separately for each account. Writes invalidate reads;
  a generation fence prevents an old read from refilling the new cache. Failures
  are retried, not cached. The Downloads route fetches both inputs concurrently.
- Catalog display metadata no longer blocks playback startup. Partial playback-info
  polling cannot overlap and stops making requests when the download completes;
  extra HLS keepalive playlist requests occur only while paused.
- Review found library title resolution doing SQLite work on the async event loop;
  its setting reads/writes now run in worker threads. Disconnected partial-file
  readers now cancel immediately; gate shutdown cancels all readers and is called
  during app shutdown.
- Review found the HLS event playlist retains an entire film, contrary to the
  earlier 40 MB-per-player assumption. The 1 GB tmpfs could fill mid-film. Removed
  that mount: sessions use the existing dedicated cache volume, are throttled ahead
  of playback, and cleaned on close/idle/startup. Disk storage must accommodate
  complete converted films; rolling segment retention is future work.

### Validation and deployment

Regression checks exercise asset dependency invalidation and 304s, private API
headers, raw-read coalescing/expiry/mutation races/error retries, off-loop database
access, disconnected readers, no visibility prefetch, intent deduplication, HLS
loader retry, serialized polling, stale completion rejection, and hidden-tab resume.
Run `python -m pytest`, `node --test tests/*.cjs`, `node --check app/static/app.js`
and Ruff as configured in `.github/workflows/ci.yml` (from repository root).
The workflow supplies the missing exact-commit server check required by the merge
broker; it does not bypass a pending/missing check on the earlier PR.

Font regeneration (development tool only; keep the existing license):

```sh
python3 -m fontTools.subset app/static/fonts/InterVariable.woff2 \
  --output-file=app/static/fonts/InterLatin.woff2 --flavor=woff2 \
  --unicodes=U+0000-00FF,U+2000-206F,U+20A0-20CF --no-hinting --layout-features='*'
```

Production runbook and deployment evidence: [OPERATIONS.md](OPERATIONS.md).
Cache behavior follows [MDN's HTTP caching guidance](https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Caching)
and [Starlette static file semantics](https://www.starlette.io/staticfiles/).

### Limits

Timing on the local Tailscale host is not a cellular/iPhone benchmark. No device-level
Safari test is claimed. Media payloads dominate transfer while watching and are not
cached publicly or transcoded at lower quality by this change. Existing catalog
stale-while-revalidate and session-only response caches remain in use. Active HLS
sessions end when the app container restarts; saved positions remain. Browser tabs
already open at deployment refresh to obtain the new UI. Old hashed query URLs
revalidate against current code; this deployment does not retain historical bundles.

### Python 3.12 CI finding

The first server run exposed a shutdown ordering difference: Python 3.12 waits for accepted connections in `Server.wait_closed()`. The gate must cancel and join its readers **before** awaiting the server close. Reproduced with a missing-piece reader in the production Python 3.12 image; the shutdown regression has a 3 s deadline. The local Python 3.10 run alone did not reveal this.

Candidate browser check: cold encoded UI assets 156,255 bytes versus 510,407 baseline (69.4% less); warm reload transferred 0 asset bytes. Candidate timings on loopback are not comparable with the baseline Tailscale origin. Real FFmpeg HLS smoke in the release image produced three valid segments and an audio/video initialization file.

Production confirmation (20:16 UTC): the same 156,255 encoded UI asset bytes (69.4% less) and zero warm asset transfer were observed on the public origin after deploying merged `d4b000b`. See the [release receipt](OPERATIONS.md#confirmed-release-2026-10-29-2016-utc) for image identity, checks, authenticated endpoint results and rollback.

## Database connections and event-loop stalls (live audit 2026-11-17)

The 2026-11-17 live audit ("Fix first" #3 and #4) still found "database is locked" 500s on login,
`PUT /api/playback` (p95 17 s, max 28 s), download resume and delete, and 59-139 skipped last-seen
updates in under 30 minutes. It also found whole-site freezes of 8-33 s (`GET /`, served from memory,
took 14 s) that lined up with write stalls on the 96%-full root disk.

### Causes

- **A new SQLite connection for every operation.** `Database.connect()` opened a connection and closed
  it at the end of each `with` block. When the last connection to a WAL database closes, SQLite
  checkpoints the WAL into the database, fsyncs and deletes it, and the next open rebuilds the WAL
  index under an exclusive lock. So almost every write paid a checkpoint and an fsync, and on a stalled
  disk other writers queued behind it until their busy timeout ran out.
- **Blocking work on the event loop.** Several `async` handlers ran SQLite writes directly on the event
  loop: the download routes (add, resume, cancel, delete: audit writes with busy timeouts of up to 20 s,
  plus `statvfs`), the admin account pages, `/api/system/status`, the follow routes and the follow
  service's background pass. While one of them waited for the lock, every request waited.
- **Synchronous logging.** Each log line was written to stdout in the calling thread, often the event
  loop. Docker's default json-file driver writes it to the root disk. When that write stalls, so does
  the app.

### Changes

- `app/db.py` keeps a small pool of long-lived connections (up to 8 idle; a burst opens more, and they
  close when handed back). The WAL and its index stay alive, so a commit is an append to the WAL.
  `with db.connect() as conn:` works as before: autocommit, an explicit `BEGIN` needs a `COMMIT`, and an
  exception or a missing `COMMIT` rolls back. Nested or concurrent borrowers (threads, coroutines)
  each get their own connection. On hand-back the pool finishes the borrower's unfinished statements
  (an open `SELECT` would pin the next borrower to an old snapshot and make its writes fail with
  `SQLITE_BUSY_SNAPSHOT`), rolls back any open transaction, and resets `busy_timeout` and
  `row_factory`, which some callers change. Settings are unchanged: WAL, `synchronous=NORMAL`,
  a 5 s busy timeout, foreign keys on. One is new: a 64 MB `journal_size_limit`, because the WAL now
  persists. `Database.close()` runs at app shutdown, and assigning a new `db.path` also closes the old
  connections.
- Login (`AuthService.create_session`) does its three writes in one `BEGIN IMMEDIATE` transaction and
  waits up to 20 s for another writer, as resume saves do, instead of failing.
- The SQLite and disk calls in those `async` handlers, and in the follow service's pass, now run in
  `asyncio.to_thread`. Sync (`def`) handlers such as `PUT /api/playback` and login already ran in the
  thread pool.
- `app/logging_setup.py` formats each record in the caller (the request ID comes from its context)
  and puts the finished line on a queue. One writer thread writes to stdout. If stdout stays stalled
  until 10,000 lines are waiting, new lines are dropped (counted in `_QueueHandler.dropped`) rather
  than blocking. App shutdown and interpreter exit wait up to 2 s for the queue to drain. The JSON
  fields are unchanged.
- `docker-compose.yml`: the shared logging anchor now sets `mode: non-blocking` with a 4 MB
  `max-buffer-size`, so Docker never blocks a container's stdout on a slow disk. This takes effect only
  when a container is recreated (`docker compose up -d app`). A restart keeps the old log options.

### Measured effect

Measured on this host's root disk (ext4, 96% full, the disk the production database lives on),
comparing the previous `db.py` with the new one:

| Workload | Before | After |
| --- | --- | --- |
| One writer, 300 single-row writes | median 7.9-9.0 ms, p95 24-35 ms | median 0.02 ms, p95 0.03 ms |
| 24 threads x 40 writes at once | 0.49-0.54 s total, p95 53-61 ms | 0.10-0.17 s total, p95 2-12 ms |

Neither run hit "database is locked", because the disk was not stalling at the time. The per-write
checkpoint and fsync made each write slow. On a stalled disk, that same step held other writers up.

### Tests

`tests/test_db_pool.py` covers these cases:

- The connection and its WAL outlive each operation.
- Nested borrowers get separate connections.
- 24 writer threads doing 40 writes each never see "database is locked".
- An exception and a missing `COMMIT` both roll back.
- An unfinished `SELECT` does not leave the next borrower on an old snapshot. This test fails without
  the cursor clean-up.
- A raised `busy_timeout` does not stay on the pooled connection.
- `close()`, a new path and app shutdown close every connection.
- A download delete that waits 2.5 s on the database lock no longer delays `/healthz`. This took over
  2 s before the change.
- Logging does not wait for a stalled stdout and still writes the same JSON fields.
- A full log queue drops lines instead of blocking.

### Limits

- The disk itself is still the bottleneck. A checkpoint (every 1,000 WAL pages) still fsyncs, and a
  long stall can still delay a write past its busy timeout. The audit's other remedy, moving `/data`
  and Docker's data off the full root disk, is a host change and is not part of this fix.
- Not every SQLite call in an `async` function has moved off the loop. Other fixes cover the catalog,
  library and recommendation code and the playback routers. Other reads, such as the ready-ahead
  service's, are short with the pool, but can still wait on a stalled disk.
- Lines that Docker or the app drops during a long stall are lost. Once the disk recovers, queued
  lines (errors included) are written, as long as the queue had room for them.

## Backend speed and catalog fixes (live audit, 2026-11-17)

The live audit of 2026-11-17 ("Speed (remaining) → Backend" and several catalog rows) found request work
repeating expensive parsing, sharing threads with jobs that run for minutes, and waiting on slow or absent
services. What changed:

| Finding | Change | Where |
|---|---|---|
| `cached_titles()` re-parsed the whole metadata cache (350 titles, 4.4 MB of JSON) on every `/api/library` call, 526 ms median in production, on the event loop | The catalog keeps every parsed title in memory (`EntertainmentCatalog.cached_titles`). `_write_cache` marks the keys it writes or trims, and the next call re-reads only those rows. `/api/library` now calls it from a worker thread | `app/entertainment.py`, `app/routers/library.py` |
| `detail()` parsed a show's JSON (up to 1.4 MB) up to three times per title sheet | The last 32 parsed titles are kept, keyed by cache key and `fetched_at`. A repeat call reads only `fetched_at`; a refreshed row has a new stamp and is parsed again | `app/entertainment.py` |
| Credits detection (up to 600 s), health checks, Roku BIF packing and cold warm reads used the 12-thread default executor that request handlers share | They run on their own 4-thread pool (`app/jobs.py`). A busy pool delays the next background job, never a request | `app/credits.py`, `app/health.py`, `app/warmup.py`, `app/routers/media.py` |
| The cache trim after each metadata write scanned and sorted the whole table | Index `entertainment_cache_age` on `fetched_at`, created by the schema script at start-up (replaced in round 5b by the covering `entertainment_cache_age_key`: see "Write-lock holders") | `app/db.py` |
| qBittorrent `version()` was asked on every status request; with qBittorrent down each call waited out the 5 s connect timeout and tried to log in again; availability asked for each download's files one at a time | The version is remembered while qBittorrent keeps answering (asked again after a quiet minute, a re-login or an outage). After a failed connection every call fails at once for 30 s (`BREAKER_SECONDS`); slow answers do not trip it. `files()` and `properties()` share the 1 s read cache, and availability checks "Play now" for every download at once (4 at a time) | `app/qbit.py`, `app/watch.py` |
| "Get season 1" and "Get missing episodes" waited 80 s and then reported 0 found while matches existed: one `wait_for` around the whole plan dropped every partial result, and each lookup waited for its slowest source | Each lookup waits at most 15 s (`LOOKUP_SECONDS`) and uses what its sources answered; the plan stops starting lookups after 45 s (`PLAN_SECONDS`). Searches keep running in the background, so "check again" finds more. The plan says "Some sources were still searching; check again shortly for more." | `app/routers/library.py` |
| `/api/search` waited up to 130 s, a source's own budget for challenge solving | A typed search waits at most 20 s (`SEARCH_SECONDS`) per source; other sources' results show regardless. Release lookups and downloads keep the source's full budget | `app/providers/catalog.py` |
| Home and Library disagreed on Continue watching (120 s versus 5 s) | One rule, `continuing_at()`: listed from 2 minutes (`CONTINUE_AFTER`, chosen in [CONTINUITY.md](CONTINUITY.md) so a mis-tap is not listed) until 95% (`FINISHED_AT`). The resume point itself is kept from any position | `app/routers/playback.py`, `app/routers/library.py` |
| Cast lists showed "O&apos;Dea" | Names, descriptions, cast, directors, genres and episode text are HTML-unescaped when metadata is parsed | `app/entertainment.py` |
| Every card in "Something different" was captioned "Something different" | Each card says what sets it apart: its genre new to this account and decade ("Western · 1990s"), or "Highly rated · Animation" (8.0 and up) | `app/recommend.py` |

### Measured effect

A copy of the production database (691 cache rows; 350 titles, 4.5 MB; the largest show 1.4 MB with 1,242
episodes) on the desktop host, load average about 15, Python 3.10. Process CPU time, median of 15 runs:

| Operation | Before | After |
|---|---|---|
| `cached_titles()`, every Library load and Continue watching call | 58.5 ms | under 0.1 ms (the first call after start-up still costs ~60 ms) |
| Title sheet, three `detail()` calls for the 1.4 MB show | 34.8 ms | 3.8 ms (14.4 ms the first time) |
| Cache trim query | 7.4 ms (full scan and sort) | 0.03 ms |

Production measured 526 ms for the same `cached_titles()` work, about nine times this host's figure, so the
saving there should be proportionally larger. Benchmark scripts are not kept in the repository; they timed the
functions directly against a scratch copy.

### Limits

- The in-memory index costs memory for every cached title with its episodes, as each Library request
  already did briefly. It follows writes made through `EntertainmentCatalog`; a row edited directly in SQLite
  is seen after the next write to that key or a restart.
- A completion plan can still run up to 45 s while sources are slow; it shows nothing until it finishes
  (no streamed progress yet).
- A typed search against one slow aggregate source (for example Rackett with a slow member) returns that
  source's error after 20 s rather than the members that answered. Querying each member separately, as release
  lookups do, would return partial results; not done here.
- The Library's preferred file for Play (`resume`) follows the 2-minute rule too: a file watched for less than
  that is no longer preferred, though the player still resumes it. The admin "in progress" count
  (`routers/admin.py`) and Fetch ahead (`readyahead.py`) still use 5 s.

## Load time and responsiveness fixes (live audit, 2026-11-17)

The live audit of 2026-11-17 measured a slow Home hero on phones, a deep link that loaded all of Home under
its sheet, layout shift on the Library, and several main-thread and compositor costs. These are the fixes in
the web app (`app/static/app.js`, `styles.css`, `base.css`, `index.html`) and the server.

### Load time

- **Backdrops** are served as resized WebP from a same-origin cache with `srcset`. See
  [ARTWORK.md](ARTWORK.md). Home hero on an iPhone profile: 695,668 B before, 89,574 B after.
- **A shared title link** (`#/title/movie/…`, or `?title=` / `?watch=` on Home) no longer loads Home underneath
  the sheet. `route()` sets `state.homeDeferred` and `showDeferredHome()` loads Home once neither the sheet nor
  the player is open (their `close` events and the end of `syncOverlays`). Before: 13 API calls including
  recommendations, and 2.25 MB of images. After: 11 calls (the sheet's own) and 173 KB.
- **Library layout shift.** Continue watching was inserted above the toolbar after the page had drawn. It now
  arrives in the same `replaceChildren` as the library grid, at the top of it. CLS (desktop / phone):
  0.134 / 0.144 before, 0.004 / 0 after.
- **Preconnect** to `images.metahub.space`, where posters still come from.

### Runtime

- **My List filter.** `renderWatchlist()` keeps one card per saved title (`watchlistCards`, per account) and
  only re-orders or drops existing nodes; the search box is debounced by 150 ms; Edit toggles a class without
  touching the grid. Script, style and layout time per keystroke with 39 titles and 4× CPU throttling: 108 ms
  before, 5.8 ms after (the audit's 632 ms was on its own profile).
- **Forced synchronous layout.** Route changes scroll to the top and focus `#main` in the next animation frame,
  after the new page is built. The title sheet resets its scroll in the next frame instead of right after
  `showModal()`. Shelf arrows use an `IntersectionObserver` on the rail's first and last card (re-targeted by a
  `MutationObserver` when skeletons are replaced) instead of reading `scrollLeft`/`scrollWidth` on every scroll.
- **Compositor.** Poster badges use a solid translucent background, and `dialog::backdrop` a plain dim, instead
  of `backdrop-filter` blur. The skeleton sheen is a `::after` moved with `transform` instead of an animated
  `background-position`.
- **Hover prefetch** (the title's metadata after a 300 ms dwell) runs only for `pointerType === "mouse"` and
  keyboard focus, not for a finger passing over cards.
- **Aborted lookups.** Typeahead aborts the lookups of a query that a newer one replaced, and the Library aborts
  the request a newer filter or page replaced. `cachedApi()` now restarts the request for a caller that had
  joined one which its first caller aborted, so the full results page never inherits a typeahead's abort.

### How it was measured

Headless Chromium (Playwright) against the real static files, before (`HEAD`) and after, with every API and
image request answered by a mock (`page.route`), an iPhone 13 profile for phone pages and 1280×900 for desktop.
CLS is summed from `layout-shift` entries without recent input; My List cost is the CDP `Performance` metrics
(script + layout + style recalc) while typing "the lord". These are lab numbers on the desktop host, not a
real iPhone on a cellular network.

### Tests

`tests/home_runtime.cjs` (srcset and host list, deferred Home, rail arrows, My List order and keyed cards,
toast duration, abort handling, Continue watching placement, compositor CSS, touch menu),
`tests/hover_prefetch.cjs` (touch and pen don't prefetch), `tests/test_artwork.py`, and
`tests/test_entertainment.py::test_watchlist_is_newest_first_and_undo_restores_the_place`.

## Event-loop freezes and save tails (round-2 live audit, 2026-11-20, platform team)

The host's root disk stalls for seconds and `/cache` is an ntfs-3g FUSE mount. Any disk or SQLite call made
directly in an `async def` therefore froze *every* request for the length of the stall: 6.3 s after an artwork
encode, 7.4 s and 3.3 s on a My List save.

### Changes

| Finding | Change | Test |
| --- | --- | --- |
| P1 artwork miss froze the app ~6 s; misses p50 2.8 s / p95 15 s | `app/artwork.py`: miss → 307 to the original at once + background encode; all file steps in `asyncio.to_thread`; global cap 4 (incl. `.src`); `nice -n 10`; query strings stripped; per-session budget; cache moved to `DATA_DIR/cache/art` (`CLEARSTREAM_ART_CACHE_DIR`). Details: docs/ARTWORK.md | `tests/test_platform_artwork.py` |
| Previews stat media files on NTFS on the loop | `app/previews.py`: `stat`, cache check, temp file, rename, prune in worker threads; ffmpeg niced | `tests/test_previews.py`, lint |
| P1 watchlist PUT/DELETE ran `BEGIN IMMEDIATE` on the loop | `routers/entertainment.py` `save_title`/`remove_title`: stamp read and the write transaction in `asyncio.to_thread` (the per-account `asyncio.Lock` still serialises them) | `tests/test_platform_blocking.py` |
| `credits.py` cache read/write on the loop | `credits_start`: in-memory hit first, SQLite lookup/store in `asyncio.to_thread` | `tests/test_platform_blocking.py` |
| No guard against new offenders | **CI lint** `tests/test_platform_event_loop.py`: AST scan of `app/` for `db.connect()`/`get_setting`/…, `open()`, `os.stat`/`replace`/…, `Path.stat`/`is_file`/`exists`/…, `shutil.*`, `subprocess.run`, `time.sleep` directly inside `async def` (nested `def`/`lambda` are fine). Known offenders are in `ALLOWED` with their owner; a second test fails on stale entries, so the list only shrinks | itself (incl. a sample of the audited patterns) |
| SQLite autocheckpoint inside whichever commit crossed 1,000 pages (save tails 1.3–2.8 s) | `app/db.py`: pooled connections set `wal_autocheckpoint=0`; a daemon thread runs `wal_checkpoint(PASSIVE)` every 30 s on its own connection and `TRUNCATE` (no busy wait) once nothing has been borrowed for 30 s; stopped by `close()` | `tests/test_platform_db.py` |
| `/api/system/status` ran `statvfs` on NTFS every poll (p95 786 ms) | `routers/system.py` `volume_usage()`: disk figures reused for 30 s | `tests/test_platform_blocking.py` |
| DB files 0644 (session hashes) | `Database.secure_files()`: db created `O_EXCL` 0600; db/-wal/-shm/-journal chmodded 0600 at every start | `tests/test_platform_db.py` |
| 648 KB title sheet serialized + gzip-9 on every open | `routers/entertainment.py` `title_response()` (agreed with catalog): JSON bytes and a gzip-6 copy kept per `Title` object (the catalog reuses the object while its `fetched_at` is unchanged), LRU of 64; the gzip middleware passes the pre-encoded body through; `Vary: Accept-Encoding` | `tests/test_platform_title_cache.py` |
| ffprobe on the default pool | `jobs.probe()`: a dedicated 4-thread pool; streaming switched `transcode.probe` and `_seek_start` to it, player agreed for subtitle `tracks` | `tests/test_platform_artwork.py` |

Allowlisted at the time of writing (owners asked on the board with patches): `readyahead.py` (downloads),
`recommend.py` and `routers/library.py collection` (catalog), `warmup.py` and `trickplay.py` (streaming),
`subtitles.py _extract_all` (player), and `main.py` lifespan (startup, before serving; permanent). The lint
sees direct calls only: a sync helper that borrows a connection, called from `async def` (as `credits.cached`
was), is not caught.

### Measured

- Commit latency, 4,000 single-row commits of 4 KB on this host's root disk (`scratchpad bench_ckpt.py`, same
  `Database` class): SQLite autocheckpoint p50 0.03 ms, **p99 1.74 ms, max 44.2 ms**; with the background
  checkpointer p50 0.03 ms, **p99 0.07 ms, max 9.2 ms**. On the stalling NAS disk the old tail is the
  multi-second checkpoint fsync; it now happens in the checkpointer thread.
- Artwork miss: the route answers in well under 0.5 s while the artwork host takes 1 s (test); previously the
  response waited for download + encode (live p50 2.8 s, p95 15 s).
- Title sheet, 480-episode series (624 KB JSON), in-process through the full middleware stack: first open
  55.9 ms, repeat opens 12.0 ms; the serialize + gzip step it removes measured 66.5 ms per open in isolation
  (`jsonable_encoder` + `json.dumps` + gzip-9).
- Artwork miss on the team sandbox (new code; its `/data` *and* `/cache` are both on the ntfs-3g drive, so the
  art cache was on NTFS: a worse case than production, whose `/data` is ext4), two uncached backdrops, `/healthz`
  polled every 100 ms meanwhile (`scratchpad art_probe.py`): the miss answered 307 in 36 ms and 174 ms, the WebP
  was ready 1.7 s and 2.2 s later, a hit took 30–44 ms; `/healthz` p95 68 ms / 296 ms, max 70 ms / 554 ms (the
  host was loaded by seven other teams). The live audit's freeze was 6.3 s with no request completing.
  Production was not probed with a miss: on the old code that would freeze the family's streams.

### Limits

- The title-sheet cache keys on object identity: if the catalog ever mutates a `Title` in place, the old bytes
  would be served until it is replaced. It doesn't today.
- `TRUNCATE` holds the write lock briefly while it runs; it only runs after 30 s with no borrowed connection.
- Requests no longer checkpoint at all, so the WAL relies on the checkpointer thread; it catches every error
  and retries next round (logged as "background checkpoint failed"). A long-running reader can hold PASSIVE back;
  the WAL is shrunk to `journal_size_limit` (64 MB) after a checkpoint completes.

## Write-lock holders (round 5b, 2026-11-21, platform team)

QA found "database is locked" again. Production at 13:07:15 UTC logged 8 "skipped last-seen update" warnings in
one burst, and a playback PUT and an HLS playlist took about 1.6 s. In QA's sandbox, on a copy of the production
database, `GET /api/entertainment/recommendations` (slate `save()`, `BEGIN IMMEDIATE`) and
`GET /api/entertainment/title/movie/…` (`_fetch` → `_write_cache`) returned 500 after 10-11 s. A lock probe saw
one writer hold the lock for 6.7 s. The goal was to name the holders, keep write transactions short, and make
sure a failed cache or bookkeeping write never fails a request.

### How the holders were found

- **Instrumentation** (`app/db.py`, off by default). Setting `CLEARSTREAM_DB_SLOW_WRITE_MS=<ms>` (or
  `app.db.SLOW_WRITE_MS` in a test) logs `slow write transaction` with `ms`, `caller` (the innermost three
  `app/` frames) and the first statement. A `BEGIN IMMEDIATE` transaction is timed from when `BEGIN` returns,
  so its own wait is not counted, until `COMMIT` or `ROLLBACK`. A deferred `BEGIN` is timed from its first
  write. A write in autocommit mode is timed for the statement, and that time includes any wait for the
  lock. Checkpoints are timed too: `TRUNCATE` holds the write lock. The latest 500 entries are kept in
  `app.db.slow_writes`. When it is off, the cost is one module-global check per statement.
- **Replay** (scratchpad `plat5/harness.py`, not in the repo). A fresh copy of the production database
  (sqlite backup API, read-only on the source; 29 MB, 813 cache rows, 25.4 MB of payload, largest row
  1.39 MB) on the same root disk. The real code runs concurrently for 100 s:
  - `EntertainmentCatalog` against real Cinemeta: Browse pages for 10 genres × 2 kinds × 2 offsets, and
    detail for the 60 largest cached titles. Every row was made stale, as production's 24-96 h old rows are.
  - `recommend.recommendations(refresh=True)` every 8 s.
  - `AuthService.get_session` in bursts of 8, with `SEEN_INTERVAL` 1.5 s so that every burst writes.
  - `Attribution.load`, which runs on release lookups, with moved torrents, so each call writes.
  - The playback router's upsert with its 20 s wait, every second.
  - The checkpointer every 4 s, with a 14 s quiet gap so it goes idle.

  A separate process tried `BEGIN IMMEDIATE` every 10 ms and recorded each window the lock was held for
  more than 100 ms. One run used a warm page cache. A `COLD=1` run evicted the copy's pages every second
  (`posix_fadvise DONTNEED`), as memory pressure does on this loaded host (load average 13-17).

**Holder named:** `entertainment.py:_write_cache`, its trim `DELETE … WHERE key IN (SELECT key … ORDER BY
fetched_at DESC LIMIT -1 OFFSET ?)`. It ran inside every cache write and walked the `fetched_at` index. For each
row it read the table row to get `key`, so the whole table was read every time, even when nothing was over budget
(production: 378 of 1,000 titles and 435 of 600 pages). On the cold run its longest lock window was **13.7 s**,
and that window opened with the same cache write, 30 ms before its trim statement (the upsert just before it). In total it held the lock for 55 s out of 100 s. The
second holder was the upsert of large rows (up to 1.39 MB: a show's full episode list, and old Browse pages that
still carried every episode). Each rewrite frees and re-reads the old overflow chain under the lock. The other
long "writes" in the log (playback saves, last-seen) were waiters: they started inside a trim's window.

The playback save, slate save, last-seen and attribution writes are all small. The one long hold left after the
fix was a 2.2 s window on the warm run. A tiny playback upsert ran inside a 4.3 s PASSIVE checkpoint while the
host disk was slow (that is disk I/O, not app code). No transaction in `watch.py`, `partial.py` or `subtitles.py`
showed up as a holder.

### Changes

| Problem | Change | Test (`tests/test_platform_locks.py`) |
| --- | --- | --- |
| Trim read the whole table under the write lock on every cache write | `entertainment._trim()`: runs after the upsert has committed, as a separate step. Counts come from indexes (the primary key for `/meta/` rows, `count(*)` for all), so nothing is locked while the cache is under budget. Over budget, the oldest keys come from the new covering index `entertainment_cache_age_key (fetched_at, key)`, which replaces `entertainment_cache_age`, and rows are deleted `TRIM_BATCH` (10) per `BEGIN IMMEDIATE`, by `key` and `fetched_at`, so a row rewritten meanwhile survives | `test_the_trim_takes_no_write_lock_under_budget_and_short_ones_over_it` (the old code ran a DELETE on every write: fails before) |
| Cache write failure became a 500 after 10-11 s; requests waited up to the 5 s busy timeout for an optional write | `_fetch` starts the write in a worker thread and waits at most `CACHE_WRITE_WAIT` (1 s) for it. The write goes on in the background and is never cancelled, and `aclose()` waits for writes still running. A failure is logged (`metadata cache write skipped`) and the fetched data is served. `_write_cache` uses `BEGIN IMMEDIATE`, so the wait happens before the lock is taken and the lock is held only for the upsert. JSON is serialized before the lock | `test_a_cache_write_that_cannot_get_the_lock_still_serves_the_title`, `test_a_slow_cache_write_finishes_in_the_background` |
| Rows up to 1.39 MB, of which about half is unused | `lean_meta()`: drops `links`, `behaviorHints`, `trailerStreams` and `popularities`. Episodes keep only what `normalize()` reads (`season`, `episode`, `title`, `name`, `released`, `overview`). Browse pages also drop `videos`. JSON is stored compact. Old rows shrink when they are next refreshed | `test_cached_titles_drop_what_nothing_reads` (the parsed `Title` is identical) |
| Slate save under lock → 500 | `recommend._try_save`: `save()` and `retain()` wait at most `SAVE_WAIT_MS` (2 s). On `OperationalError` they log `recommendations not saved` and the computed slate is still returned; the next visit saves | `test_recommendations_are_served_when_the_slate_save_is_locked` (500 before) |
| A burst of ~8 requests all tried the last-seen write, each waited 250 ms, and 8 warnings were logged | `AuthService.get_session`: one request per session and stale stamp claims the write (`_claim_seen`); the others skip it silently, and a failed write drops its claim. Both rows are written in one `BEGIN IMMEDIATE`, so there is one wait instead of two and both rows or neither are written. The session `SELECT` is finished (`fetchall`) before the write, because a pending `SELECT` keeps an old snapshot and its write fails at once with `SQLITE_BUSY_SNAPSHOT` | `test_a_burst_of_requests_makes_one_last_seen_attempt` (8 warnings before), `test_last_seen_writes_both_rows_or_neither` |
| No way to see who holds the lock | `CLEARSTREAM_DB_SLOW_WRITE_MS` debug log (above) | `test_the_debug_log_names_long_write_transactions` |

Settings checked and unchanged: WAL, `synchronous=NORMAL`, 5 s default busy timeout, `wal_autocheckpoint=0`
with the background checkpointer. Every write path touched here runs in a worker thread
(`asyncio.to_thread` or a sync route); `tests/test_platform_event_loop.py` still passes.

### Measured (same harness, 100 s each, copy of production's database)

| | Before, cold | After, cold | Before, warm | After, warm |
| --- | --- | --- | --- | --- |
| Longest write-lock window | **13,720 ms** | **701 ms** | 151 ms | 2,205 ms (inside a 4.3 s checkpoint, disk slow) |
| Lock held > 100 ms, total | 52.9 s (65 windows) | 5.3 s (20) | 0.4 s (3) | 4.5 s (5) |
| Errors ("database is locked") | 3 requests failed (recommendations, playback save after 24 s, Browse page) | 0 | 0 | 0 |
| Skipped last-seen updates | 72 | 0 | 0 | 1 |
| Playback save p95 / max | 1,570 / 23,959 ms | 400 / 681 ms | 70 / 181 ms | 52 / 2,213 ms |
| Session lookup p95 / max | 3,094 / 9,523 ms | 268 / 462 ms | 165 / 289 ms | 114 / 343 ms |
| Title detail p95 / max | 1,466 / 9,805 ms | 231 / 508 ms | 116 / 482 ms | 39 / 90 ms |
| Browse page p95 / max | 4,041 / 9,055 ms | 659 / 1,922 ms | 904 / 1,016 ms | 388 / 1,075 ms |
| Recommendations p50 / max | 1,072 / 8,255 ms | 1,315 / 3,042 ms | 744 / 1,323 ms | 251 / 1,317 ms |

Cache size on the production copy after slimming every row: 25.4 MB → 7.1 MB. The largest row went from
1.39 MB to 648 KB. All 378 cached titles parse to an identical `Title`. The two warm runs differ mostly because
of host load: the after run hit a slow-disk period, during which checkpoints took 0.9-4.3 s.

### Limits and next steps

- The production 13:07:15 window (about 1.6 s, just after more than 2 minutes with no API traffic) is not
  pinned to a caller. The cache rows written around then were written after it ended. Enabling
  `CLEARSTREAM_DB_SLOW_WRITE_MS=500` on production for a day would name it. It is an environment variable in
  `docker-compose.yml` and needs the container recreated; that is the lead's or owner's call.
- A slow disk still makes small commits wait while a checkpoint syncs (the 2.2 s warm window). Moving `/data`
  off the 75%-full root disk remains the structural fix (see the 2026-11-17 section).
- Old fat rows shrink only when they are next refreshed (Browse pages 30 min to 24 h, titles 24 h).
- `SAVE_WAIT_MS` and `CACHE_WRITE_WAIT` trade a skipped save for latency. After a skipped slate save, the next
  visit shows the last saved slate, or computes a new one if there is none.

## Day 6: slow sign-in (U6-3, 2026-11-22, platform team)

The owner's 19.2 s sign-in (03:19:26 UTC) was the root disk again. For about 26 s the ext4 journal on the root SSD
held up every write on the host: journald, the T3 server and Clearstream's session write. The password hash, the
thread pools, the CPU and the rate limits were ruled out. The evidence, the sandbox reproduction (480 sign-ins: p50
0.24 s, p99 6.8 s, max 11.4 s, every slow one inside a stall) and the kernel wait channels (`do_get_write_access`,
`wait_transaction_locked`) are in [SECURITY.md "Day 6: slow sign-in"](SECURITY.md#day-6-slow-sign-in-u6-3-platform-team).

The app change: a sign-in is now one write transaction, also when the request carries an old session
(`create_session(replaces=...)`). Before, a lock held for more than 5 s failed it with a 500; now it waits within
the 20 s budget. Measuring stalls next time:
- **journald lag**: compare receive time with `_SOURCE_REALTIME_TIMESTAMP` (`journalctl -o json`). A lag of several
  seconds across unrelated services means the host stalled, not the app.
- **in the sandbox**: `SBX_ENV_CLEARSTREAM_DB_SLOW_WRITE_MS=200 sandbox.sh up ...` logs every write transaction
  that holds the lock longer than that, with who ran it.

## Day 7: server (2026-11-22, server team)

Items 5, 7 and 8 of the day-7 server brief. The correctness side of item 5 and items 1–4 are in
[SECURITY.md "Day 7: server"](SECURITY.md#day-7-server). Tests: `tests/test_d7_server.py` (the item 5 tests) and
`tests/d7_server.cjs` test 4.

### The idle checkpoint no longer holds the write lock through a sync

`Database.checkpoint` ran `wal_checkpoint(TRUNCATE)` once nothing had been borrowed for 30 s. TRUNCATE takes
SQLite's write lock first, then copies the WAL into the database, syncs it, and truncates the WAL. On the root
A400 SSD a sync can stall for 3–29 s (day 6, U6-3). Every writer that turned up meanwhile, which after an idle
spell is typically a sign-in, waited out its 5 s `busy_timeout` and failed with "database is locked".

**Change** (`app/db.py` `checkpoint`, `_wal_size`):
- The idle round runs PASSIVE first. PASSIVE copies and syncs without the write lock.
- TRUNCATE runs only when PASSIVE copied every frame and nobody borrowed a connection since the round began.
  "Since the round began" matters: a stalled PASSIVE can outlast `IDLE_AFTER`. Under the lock there is then only
  the truncation.
- Otherwise the round counts as PASSIVE and the next idle round tries again.
- An idle server whose WAL is already empty does nothing. Before, it took the write lock every 30 s for a no-op
  TRUNCATE.
- `checkpoints` still counts one entry per round.

**Measured.** A slow-disk approximation: `LD_PRELOAD` of a scratchpad shim that makes every `fsync`/`fdatasync`
take 3 s. The kit's `scripts/sandbox/sbx_stall.c`, from the tools team today, is the shared version. The database
was in `/dev/shm`, so the root disk wasn't touched. 8 MB WAL; a pooled write (`busy_timeout` 5 s) arrives while
the idle checkpoint runs. The script was a throwaway in the day's scratchpad (`d7server/ckpt_bench2.py`, not in the
repository); the two checkpoint tests in `tests/test_d7_server.py` keep the rule.

| Write arrives | d5f98e5 | after |
| --- | --- | --- |
| 0.1 s into the checkpoint | **"database is locked" after 5.2–7.0 s** (2 runs) | ok after 0.00 s (2 runs) |
| 4 s into the checkpoint | ok after 8.0 s | ok after 0.00 s |

Without the shim (64 MB WAL in `/dev/shm`, a writer every 2 ms, 3 runs each), the longest writer wait was 54–191 ms
before and 9–59 ms after.

**Tests:**
- The idle round runs PASSIVE then TRUNCATE (seen on the checkpoint connection), and nothing at all once the WAL
  is empty.
- A reader's old snapshot leaves frames behind, so there is no TRUNCATE; the next round, without the reader, does
  it.
- Both fail on d5f98e5. `tests/test_platform_db.py` passes unchanged.

**Found, not changed:** after any complete checkpoint, the first write that restarts the WAL syncs the WAL header
(SQLite's `syncHeader`). So a sign-in after an idle spell still pays one sync. With the shim it was 3.0 s, before
and after this change. Avoiding it would mean never checkpointing completely, or `synchronous=OFF`. Neither is
right for account data. Moving `/data` off the A400 (the owner's question from day 6) is still the real fix.

### No worker thread for the app state

`deps.get_state`, `require_csrf`, `require_admin` and `require_admin_csrf` are async now. Before, FastAPI ran each
in the anyio thread pool (40 threads), one hop per dependency per request. With the pool full of SQLite calls
waiting out a stall, a route that touches no disk waited for a thread. Measured with the pool held at one busy
thread for 3 s, an async route that needs only the state: **3.06 s before, 0.004 s after**
(the same measurement is the test `test_a_route_that_needs_only_the_state_never_waits_for_a_worker_thread`).
`require_session` reads SQLite and stays sync.

### "Still signing in…" (item 7)

`authenticate` in `app/static/app.js`: past `SLOW_SIGNIN_MS` (3 s) with the request still outstanding, the
button says "Still signing in…" ("Still creating the account…" on the setup form). The spinner stays.
- The answer, or a failure, ends the timer, so a quick answer never shows it.
- The red error line (`role=alert`) stays for errors.
- **Test** (`d7_server.cjs` 4): a held answer still says "Signing in…" at 2 s and "Still signing in…" by 5 s, then
  "Sign in" once it is answered. An answer at 0.3 s never says "Still". Fails on d5f98e5.
- **Limit:** a screen reader on the button may not announce the changed words. The button is `aria-busy`
  throughout.

### Rackett search: 20.1 s for 6 results (item 8)

Read `app/providers/catalog.py` (`search`, `_search_members`) and `app/routers/search.py`. The 20.1 s is the
existing cap, not a missing one:
- A typed search asks each indexer behind Rackett on its own and waits at most `SEARCH_SECONDS` (20 s).
- Whatever answered by then is merged, most seeded first. The rest are cancelled, recorded `slow` in source
  health, and named in a note: "N of M indexers didn’t answer in time; results from the others are shown."
- So "6 results in 20.1 s" means at least one indexer didn't answer within 20 s, and the 6 came from those that
  did.
- The web app is already honest about it. The local index answers within its 2 s budget and is shown at once
  ("More versions may still appear."). The public part is a second request (`scope=public`), added in place when
  it lands, with the note above as a warning line. `tests/test_catalog_search.py` covers the cap, the merge and
  the note.
- Nobody waits 20 s at an empty screen unless the local index had nothing.

**Proposal, not done:** a grace budget for typed search. Once some indexer has answered with results, wait at most
about 5 s more for the others, then answer with the note. That would cut this case from 20 s to the fastest
answer plus 5 s. It also drops the results of indexers that answer in 6–20 s, and which indexers those are hasn't
been measured. The deploy check didn't log per-indexer times, and production's logs have no search line. So it
isn't clearly right yet. First record each indexer's answer time in source health. The `record()` calls are already
there; add the duration. Then choose the grace from a week of data. No live measurement was made: a typed search
fans out to the public sites through the VPN, and the brief kept this to reading and the sandbox.

## Day 7: sign-in during a disk stall (2026-11-22, stall team)

The tools team reproduced the owner's "database is locked" on cue with the disk-stall shim
([SANDBOX.md "A stalled disk"](SANDBOX.md#a-stalled-disk-up---disk-stall-sandboxsh-stall-play---steps-stalls)):
in a 25 s write stall, the first of three sign-ins got 200 after 24.4 s and the other two got 500 after 20.2 s.
The first one takes SQLite's write lock and holds it while its commit waits on the disk. The others wait for the
lock, and day 6's 20 s `busy_timeout` ran out first. Tests: `tests/test_d7_stall.py` (7) and `tests/d7_stall.cjs` (2).

### A sign-in that can't be saved says so (item 1)

**Changes:**
- `app/security.py` `create_session`: the session write waits `SESSION_WRITE_WAIT_MS` (27 s, was 20 s) for the
  write lock. If `BEGIN IMMEDIATE` still finds it taken, it raises `SessionWriteBusy`. Only SQLITE_BUSY counts
  (`_busy`: the error code on Python 3.11+, the message on 3.10). Any other database error stays a 500.
- `app/routers/auth.py` `login` turns `SessionWriteBusy` into **503** with `Retry-After: 5` and the sign-in error
  fields (`_guard_error`): `{"detail": "Your NAS is busy writing to its disk. Try again in a moment.",
  "retry_after": 5, "reason": "disk", "request_id": …}`. It logs the warning "sign-in not saved: the database stayed
  busy" with `waited_s` and `kind` only (no name, password or token).
- `app/static/app.js` `authenticate`: a 503 with `reason: "disk"` shows the server's words on the red error line,
  not "The server had a problem. Try again." The password stays in the field and the button is ready again. A 503
  without that reason (a proxy, say) still says the server had a problem.
- **Nothing half-made.** The old session's delete (day 6's rotation), the new session and the activity row are one
  transaction, and the busy error comes from its `BEGIN`, before any of them. `Database.connect` rolls back
  anything left open anyway. So after a 503 there is no new session and no cookie, the old session still signs in,
  and no revoke listener has run (its playback tokens live on). The next sign-in rotates it as before.

**Why 27 s and not 20 s or 30 s.** Every sign-in in the shim's stall is a waiter except the first, so the budget
decides how long a stall the waiters survive.
- At 20 s, any stall longer than about 20.5 s failed every waiter, at 20.2 s, and the person then had to press Sign
  in again into a stall that was nearly over. At 27 s they get through on their own when the stall ends, a few
  seconds later than the 20 s failure would have come.
- The ceiling is the Roku app: `csHttp` gives up after 30 s (`apps/roku/source/Http.brs`) and says "The server took
  too long to answer.". The password check before the write takes 0.2–0.5 s, more with five at once (4 hashes at a
  time), so 27 s leaves 2–3 s. A test pins the budget at least 2 s under Roku's limit, read from that file.
- The web app, the TV page (no request timeout) and Android (90 s read timeout) wait longer than that.

**Measured** (sandbox `--db fresh --disk-stall`, `sandbox.sh stall`, N sign-ins 0.3 s apart from 0.5 s into the stall,
alternating the sandbox's two accounts, the sign-in rate limit raised for the sandbox; host load average 11–22).
Before: the deployed image (`bbbbad2`, 20 s). After: `--checkout --no-reload`. Times are each sign-in's own, from its
request to its answer.

| Stall | Sign-ins | Before (20 s) | After (27 s) |
| --- | --- | --- | --- |
| none | 1 | 200 in 0.17 s | 200 in 0.19 s |
| 10 s | 1 | 200 in 9.5 s | 200 in 9.5 s |
| 10 s | 3 | 3 × 200 in 8.9–9.5 s | 3 × 200 in 8.8–9.5 s |
| 10 s | 5 | 5 × 200 in 8.4–9.6 s | 5 × 200 in 8.2–9.4 s |
| 25 s | 1 | 200 in 24.9 s | 200 in 24.5 s |
| 25 s | 3 | 200 in 24.5 s, **2 × 500 in 20.2–20.3 s** | 3 × 200 in 24.0–24.5 s |
| 25 s | 5 | 200 in 24.6 s, **4 × 500 in 20.3–20.5 s** | 5 × 200 in 23.4–24.5 s |
| 29 s | 5 | (not run: 500s as at 25 s) | 2 × 200 (28.5 s, the lock holder, and 27.1 s), 3 × **503** in 27.3 s |
| 35 s | 5 | (not run) | 200 in 34.5 s (the lock holder), 4 × **503** in 27.2 s |

Every 503 carried `Retry-After: 5` and the words above. The log had no traceback and one warning per 503
(`waited_s: 27.0`). The fifth sign-in in the 29 s stall arrived 2 s in, so it needed 27.0 s and just made it.

**Limits:**
- **The lock holder has no limit.** SQLite has no timeout for a write that waits on the disk. In the 35 s stall
  the first sign-in answered after 34.5 s, past the Roku app's 30 s. The Roku then says the server took too long,
  while the server goes on to make the session (and end the old one, if the Roku sent one), so the Roku has to
  sign in again. A browser just waits.
- **What the apps show for this 503** (read in `apps/`, not changed: the apps team's):
  - TV page (`apps/tv-web` `signIn`): the server's detail, so the right words.
  - Android (`AppModel` sign-in): "The server answered 503: Your NAS is busy writing to its disk. Try again in a
    moment." True, if technical. It also goes on to the next candidate address, which signs in again into the same
    stall.
  - Roku (`csErrorText`): **"The server is busy preparing this. Trying again..."**, which is untrue. `csLogin` does
    not try again, and nothing is being prepared. Reported to the lead.
- `setup` and `device/poll` call `create_session` too, without this handling: they still answer 500 in a stall
  longer than 27 s. `device/poll` deletes the approved code as it reads it, before the session write, so the TV
  then can't finish that sign-in and needs a new code. Reported to the lead (the auth routes' owner). Fixed in
  review: see "Day 7 review fixes (server)" below.
- The 27 s waiters each hold a worker thread (5 of 40 in the run above).

### A killed conversion closes its pipe (item 2)

`app/subtitles.py` `_convert` reads ffmpeg's output as it comes and stops at `MAX_VTT_BYTES` (pentest PT-4). Then it
kills the child. The child's stdout was left paused, because asyncio stops reading a pipe once 128 KiB is buffered.
The pipe's end was never read, so its transport never closed. That held one file descriptor per capped conversion
until garbage collection. When collection came after the event loop had closed (in the tests), the transport's
`__del__` raised "Event loop is closed". That was the tools team's day-7 transport leak.

**Change:** `_end_pipe`, called in `_convert`'s `finally` on every path. It reads what is left in the dead child's
pipe and throws it away (at most about 64 KiB, so milliseconds), which reaches the pipe's end, and the transport
closes inside the loop. If something else still holds the pipe open after 2 s (`PIPE_DRAIN_SECONDS`), it closes
the transport itself, through asyncio's private `_transport`, because `Process` has no public close.

**Tests** (in `tests/test_d7_stall.py`, without the test-side reading that `test_pentest_limits.py` added today): an
endless child stopped at a 1 MiB cap leaves **no file descriptor open** after `asyncio.run` returns (d5f98e5: one,
the pipe), and nothing unraisable on `gc.collect()` (d5f98e5: "Event loop is closed"). A conversion that finishes
still returns its output. A child that left a grandchild holding the pipe (`sh -c 'sleep 3 & exec …'`) is closed
after the drain time (0.3 s in the test), with no descriptor left and in under 2.5 s, not the grandchild's 3 s.
The drain in `test_pentest_limits.py` now just reads an empty pipe, and can be removed.

**Fails before, passes after** (`scripts/sandbox/on-head.sh --after --with tests/conftest.py tests/test_d7_stall.py
tests/d7_stall.cjs`): 6 of 7 Python tests fail on d5f98e5 (the finished-conversion guard passes there), and
`d7_stall.cjs` 1 fails there (2 passes there: a reasonless 503 was already generic). All pass after.

## Day 7 review fixes (server)

The timing side of the review fixes. The rest, and the PT-18 ingress fix, are in
[SECURITY.md "Day 7 review fixes (server)"](SECURITY.md#day-7-review-fixes-server). Tests:
`tests/test_d7_review_server.py`.

### Python 3.12 waited for a grandchild before ending the pipe (CI failure)

`subtitles._convert`'s `finally` did kill, then `await proc.wait()`, then `_end_pipe`. On Python 3.12 (production
and CI), `Process.wait()` also waits for the child's pipes to close. A grandchild still holding stdout then held
the wait until it exited, and `_end_pipe`'s 2 s limit never got a chance. On 3.10 (the host's `.venv`), `wait()`
returns at the child's exit.

**Change:** kill, then `_end_pipe` (read to the end, or close the transport after `PIPE_DRAIN_SECONDS`), then a wait
bounded by `PIPE_DRAIN_SECONDS`. Once the pipe is closed, the exit comes at once.

**Measured,** `test_a_pipe_a_grandchild_still_holds_is_closed_after_the_drain_time` (0.3 s drain, a 3 s grandchild,
bound 2.5 s):

| | release image `clearstream-nas:release-bbbbad2` (3.12) | `.venv` (3.10) |
| --- | --- | --- |
| 08b6800 | **3.0 s, fails** | passes |
| after | 0.40 / 0.41 / 0.40 s (3 runs) | 0.40 s |

The bound was not widened: there is 2.1 s to spare.

### A sign-in's waits in a stall

- **Device poll.** An approved code's poll used to take the write lock twice: once to delete the code (default 5 s
  wait), then for the session (27 s). Now it is a plain read, then the one session transaction that also deletes the
  code. So one wait.
- **Old-cost rehash.** It waited the default 5 s before the session's 27 s, about 33 s in a 29 s stall. Now it waits
  `REHASH_WAIT_MS` (250 ms), then skips. The worst case before the answer is the password check (one 2^16
  derivation, ~0.5 s) + the new hash (~0.5 s) + 0.25 s + 27 s, about 28.3 s, under the Roku app's 30 s.
  Measured in the test (lock held 3.5 s, session budget 1 s): 503 in under 2.8 s, against 200 after 3.5 s on
  08b6800.
- **First Play of a film.** `_store_new_plan` waited up to 5 s for the process-wide plans lock that a report stuck
  in a stall held. Now it doesn't wait (measured under 0.5 s with the lock held; 08b6800: 5 s).

### The idle TRUNCATE: kept (measured with the shim)

The reviewer asked whether the idle round should use `wal_checkpoint(RESTART)` instead of TRUNCATE, since
`journal_size_limit` already caps the WAL's size.

**Measured** with the kit's shim (`scripts/sandbox/sbx_stall.c`, built into the scratchpad and `LD_PRELOAD`ed into a
throwaway Python process, its database in a scratchpad folder). 200 rows (1.6 MB WAL) were written, then the idle
round: a PASSIVE that copied every frame, then the checkpoint, inside a 3 s stall of that folder's writes and syncs.

| Checkpoint inside the stall | TRUNCATE | RESTART |
| --- | --- | --- |
| after a PASSIVE that copied every frame (what `checkpoint` does) | 0 ms, WAL 0 bytes | 0–2 ms, WAL left at 1.65 MB |
| with frames left to copy (what `checkpoint` never runs) | 1.90 s | 1.91 s |

**Decision:** keep TRUNCATE.
- After the day-7 PASSIVE-first change, nothing under TRUNCATE's lock writes or syncs. SQLite skips the copy and
  the database sync when every frame is already back. What is left is the `-shm` header (memory-mapped) and one
  `ftruncate` of the WAL.
- RESTART is no faster there. It leaves the WAL at its size, so `_wal_size() == 0` can never say "nothing to do"
  again, and every idle round would take the lock, as before day 7.
- With RESTART, the size limit is applied by the next writer's commit (SQLite truncates to `journal_size_limit`
  then), which moves a truncate into a request.
- **Limit.** The shim doesn't hold `ftruncate`. On ext4 a truncate of the WAL to 0 is a journalled metadata change,
  and in a real jbd2 stall it may wait. That is unmeasured. If a stall log ever shows `PRAGMA
  wal_checkpoint(TRUNCATE)` as a slow write (`SLOW_WRITE_MS`), switch the idle round to RESTART and accept the
  every-30 s lock.
- **Narrow window, unchanged.** A writer that borrows a connection after the `still_idle` check and before the
  TRUNCATE has its frames copied (and synced) under the lock. That is a few microseconds wide.

## Day 8: server: a TV's sign-in polls in a disk stall, and indexer answer times (2026-11-22)

### A pending or declined poll in a stall (day 7 "Remaining" 6)

`app/devicecode.py` `DeviceCodes.poll`, `PollBusy`, `POLL_WRITE_WAIT_MS`; `app/routers/auth.py` `device_poll`.

**Before.** Day 7 made the approved poll's session write wait 27 s and then answer 503 with the disk's words. The
other polls still took the write lock with the default 5 s `busy_timeout`. A pending poll had to record `last_poll`
for the "too fast" check, and a declined or expired code had to be deleted. In a longer stall they answered 500
"database is locked". The TV polls every 3 s, so it then showed a server error.

**Now.**
- **Declined, expired or unknown** codes are answered from the poll's first read, which takes no lock: 403 "Sign-in
  was declined." or 410. The row is deleted if the lock comes within `POLL_WRITE_WAIT_MS` (1 s). Otherwise a later
  poll deletes it, or `start`'s sweep of expired codes does. A declined code polled again after the stall still
  says 403, then 410 once it is gone, as before.
- **Pending:** the `last_poll` write waits `POLL_WRITE_WAIT_MS` for the lock. Without it, the poll raises `PollBusy`.
  The route answers as the approved path does (`_disk_busy`): **503**, `Retry-After: 5`, `{"detail": "Your NAS is
  busy writing to its disk. Try again in a moment.", "reason": "disk", "retry_after": 5}`, and the warning "sign-in
  not saved: the database stayed busy" with `kind: "device-poll"`. Nothing is written, and the code waits on for the
  next poll.
- **Why 1 s and not 5 s or 27 s.** The pending poll's write only feeds the rate check, and the TV asks again in 3 s
  anyway. Waiting longer only stacks its polls up behind the stalled disk. The approved poll keeps its 27 s: that
  write is the sign-in itself.
- **Why answer the declined poll at once instead of 503.** The read already knows the answer, and 403 is what tells
  the TV to stop polling and say so. A 503 would keep it polling a code that will never sign in.

**Validation.** `tests/test_d8_server.py` section 3 has 4 tests, with another connection holding the write lock for
1.5 s, the default wait cut to 0.5 s and the poll's to 0.3 s:
- pending → 503 with `Retry-After: 5` and the disk's words in under 1.2 s, then 428 after the stall;
- declined → 403 in under 1.2 s, 403 again after the stall, then 410;
- unknown → 410 at once;
- a guard: outside a stall, 428, 429 "too fast", approval, 200 once, then 410.

The first three fail on 3b37e3c (500 "database is locked"), and the guard passes there. `tests/test_device_signin.py`
and `tests/test_d7_stall.py` pass. Not measured with the sandbox's disk-stall shim (the tools team's
`--disk-stall`): the lock holder in the tests is the same thing the shim causes, a writer that holds the lock.

### Per-indexer answer times in source health (day 7 "Remaining", the Rackett 20 s cap)

`app/providers/catalog.py` `CatalogProvider._torznab`, `timed`, `answer_times`, `health`, `TIMES_KEPT`.

**Why.** Rackett's members answer release lookups inside the public top-up's 20 s (`watch.PUBLIC_SECONDS`), and typed
searches inside `SEARCH_SECONDS` (20 s). Whether 20 s is right could not be told: health only said ok, slow or down,
and a query the cap cut off recorded nothing at all.

**Now.** Each Torznab query of a source (key `""`) or of one indexer behind an aggregate is timed in `_torznab`'s
`finally`. Its end is one of:
- `answered`;
- `failed`;
- `timeout` (the source's own read timeout);
- `cut`: the caller stopped waiting (the top-up's cap, a typed search's members). Its seconds are how long it was
  waited for.

The newest `TIMES_KEPT` (50) per key are kept in memory, and each one is also logged as `indexer answered` with
`source`, `indexer`, `seconds`, `ended` and `results`. The log lines are the record that lasts (`docker logs`), for
tuning later. `health()` gains `answer_times`, shown by Connections (`GET /api/catalogs`) and in the header's model.
It has one row per key within `HEALTH_WINDOW` of its newest query, slowest median first. The shape is below; the
numbers are made up, not production's:

```json
{"indexer": "Bitmagnet", "queries": 12, "answered": 10, "median_s": 6.4, "p90_s": 17.9, "max_s": 19.2,
 "unanswered": 2, "waited_s": 20.0, "failed": 0, "checked_at": 1795340062.4}
```

`unanswered` counts the `timeout` and `cut` queries. Those only say "longer than `waited_s`", so the median and p90
are over answers alone. To tune the cap, read `p90_s` against the cap and how many were cut. The health verdicts
(`status`, `slow`, `failing`) are unchanged: a cut query is no outcome of its own, as before. The cap is unchanged.

**Validation.** `tests/test_d8_server.py` section 4 has 3 tests:
- three indexers behind a mock aggregate (fast, slow, broken), one of the slow one's queries cut by `wait_for`: the
  counts, the cut wait, the order and the log lines, with the health verdict unchanged;
- the percentiles and the window on fixed numbers;
- `GET /api/catalogs` carries the rows.

All 3 fail on 3b37e3c. `tests/test_catalogs.py`, `test_catalog_search.py`, `test_local_index.py` and
`test_releases.py` pass.

**Limits.**
- In memory: a restart empties `answer_times`. The log lines stay.
- The local index's own answers are timed too (as source `catalog_local_index`). Its shared in-flight answers are
  timed once, by the query that asked first.
- Nobody has read production's numbers yet. They gather from the next deploy on.
- Connections shows the field in the API only. It is not drawn on the page yet.

## Day 8: words: a qBittorrent timeout in the gate is a warning (2026-11-22, words team)

User team U8-8: in a sandbox playback, qBittorrent's `pieceStates` call timed out under load. The partial-file gate
logged it at ERROR, with a 60-line traceback ("partial-file gate request failed"), though the viewer saw nothing.
- **Change** (`app/partial.py`, `Gate._handle`): a `QbitUnavailable` (qBittorrent timed out, unreachable or
  restarting) is now a WARNING without a traceback: "partial-file gate request failed: qBittorrent didn't answer",
  with the reason in `error`. A `pieceStates` 404 revokes the map at once. A read retries through the current
  holder up to twice before ending at INFO. A background refresh logs a missing map at INFO.
  Unexpected errors still log at ERROR with a traceback.
- **When reading logs:** a few of these warnings during heavy IO are expected. Many in a row mean qBittorrent itself
  is struggling (see OPERATIONS.md "qBittorrent watchdog"). An ERROR from the gate is still a bug.
- **Tests:** `tests/test_d8_words.py` reads through a real gate whose piece map ask fails. The timeout test fails
  on 3b37e3c (ERROR with exc_info); the RuntimeError test passes before and after (ERROR with its traceback kept).
  Both pass on the 3.10 venv and in `clearstream-nas:release-ae38a2b` (Python 3.12), with `tests/test_partial.py`
  (9 passed).

## Day 10: a resume save during a disk stall (2026-11-22, server follow-up team)

D10-2: a resume-point save (`PUT /api/playback/{id}`) that waited all of its 20 s lock wait behind a writer stuck on
the stalled disk answered 500, with a traceback in the log (`sqlite3.OperationalError: database is locked` at
`routers/playback.py` line 102, in `save`). Nothing was lost on the NAS, but the log said "server bug" and the
answer said "server problem" for what was a slow disk.

- **Change** (`app/routers/playback.py`, `save`): the same pattern as the sign-in's (day 7, "Day 7: sign-in during a
  disk stall"). A `database is locked` (`security._busy`, the SQLITE_BUSY code on 3.12, the words on 3.10) now
  answers **503** with `Retry-After: 5` and the sign-in's words, `{"detail": "Your NAS is busy writing to its disk.
  Try again in a moment.", "retry_after": 5, "reason": "disk", "request_id": …}` (`routers/auth.py` `DISK_BUSY`,
  `DISK_BUSY_RETRY_SECONDS`), and logs one WARNING without a traceback: "resume point not saved: the database stayed
  busy", with `waited_s` and `media_id`. Any other database error is still a 500 with its traceback.
- **Nothing half-written:** the save is one autocommit statement, so a 503 means the saved point is the one from
  before. The wait is now `playback.SAVE_WAIT_MS` (still 20 000 ms, so tests can shorten it).
- **Why the wait stays 20 s and not the sign-in's 27 s:** a sync handler holds a worker thread while it waits, and a
  stall is when every screen's saves (every 10-15 s each) pile up. A sign-in has nothing to fall back on; a resume
  point does, since every app but Roku keeps it and sends it again (below).
- **Why the retry can't go back in time:** `save` stamps the point with `observed_at` (when the app saw it, in the
  NAS's clock: apps calibrate it from GET's `server_time`), or now when it is left out, and never later than now.
  The upsert only replaces a point stamped the same or older (`WHERE excluded.updated_at >= user_playback.updated_at`).
  So a retry of the minute-10 point arriving after the TV saved minute 20 changes nothing.

### Measured (sandbox, `--disk-stall`, `stall srvfu 30`, three saves 0.3 s apart, then one after)

| | e07ca43 (deployed image) | working tree (`--checkout --no-reload`) |
| --- | --- | --- |
| Save before the stall took hold | 204 in 3 ms | 204 in 3 ms |
| Save that holds the lock through the stall | 204 in 29.7 s | 204 in 29.7 s |
| Save waiting behind it | **500 in 20.0 s**, traceback at playback.py:102 | **503 in 20.0 s**, `Retry-After: 5`, the words above, one WARNING (`waited_s` 20.0), no traceback |
| Save after the stall | 204 in 2 ms (position 500 kept) | 204 in 4 ms (position 500 kept) |

### What each app does with the 503 (read, not changed: `apps/` belongs to the apps team)

| App | Keeps the point | Sends it again |
| --- | --- | --- |
| Web (`app.js`, `openPlayer` `flushProgress`) | yes: `pending` and the `localStorage` checkpoint | at the next save while playing (15 s on); after closing, only when that title is opened on this browser again (the local point is newer, so it resumes there and is saved) |
| TV web (`apps/tv-web` `flush`) | yes: `s.pending` and `resume:USER:ID` | the same as the web app |
| Android (`PlaybackController.send`, `Unsent`) | yes: any status but 404/422 (and no answer at all) is kept | after the next save that goes through, and on app start (`sendUnsent`), with `observed_at` |
| Roku (`PlayerScreen.brs` `saveProgress`) | **no**: `m.lastSaved` moves before the answer | only as the next periodic save 10 s of play later; a pause or close save in a stall is lost |

`observed_at` is in seconds since the epoch, in the NAS's clock, a number above 0 (or null, which means now). The
Android app's unsent points send `point.at + clockOffset`, which matches.

- **Tests:** `tests/test_d10_playback.py` (7). The 503 test fails on 8996f13 (with the lock held 1.5 s and the save's
  wait patched to 0.3 s, the old fixed 20 s waits it out: 204); the budget and both `client_name` tests fail there too
  (`on-head.sh --after`: fails on HEAD, passes in the working tree). The shorter-lock, late-retry and other-error tests
  pass before and after (guards). 7 passed on the 3.10 venv and in `clearstream-nas:release-e07ca43` (Python 3.12).
- **Limits:** the web and TV apps retry a closed player's point only when that title is played again on the same
  device, so in the meantime other screens and Continue watching show the older point. Roku drops it.

### Server display: the Android app on a TV

`security.client_name` now says "Android TV" when an Android User-Agent carries the app's "; TV" item
(`Clearstream-Android/0.1.0 (Android 12; BRAVIA; TV)`, apps/android `ApiClient.agentFor`), so the app's sign-in is
"Clearstream app on Android TV" in Signed-in devices (it was "Clearstream app on Android"). Only a whole "; TV" item
counts, so a model such as "TVBox X1" stays "Android". Tests: two in `tests/test_d10_playback.py`.
