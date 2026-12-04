# Title artwork: resized, same-origin backdrops

Status: implemented 2026-11-17 for the live audit's "Fix first" #6 (`docs/AUDIT-2026-11-17-LIVE.md`).

## Why

The catalog (Cinemeta, see `app/entertainment.py`) gives each title a backdrop on `images.metahub.space`: a
1920×1080 JPEG of 0.55–1.0 MB. The Home hero, the title sheet, the "New episodes" cards and some Continue
watching cards showed that file as is. On a phone with Slow 4G the Home hero appeared after 14.6 s, and a shared
title link after 14.9 s. A deep link loaded about 2.2 MB of images before anything else.

## How it works

`GET /api/entertainment/art?u=<catalog image URL>&w=<480|828|1280|1920>` (`app/artwork.py`, route in
`app/routers/entertainment.py`):

1. **Allowlist.** `u` must be `https`, on one of `ART_HOSTS` in `app/entertainment.py` (the same hosts the
   catalog's `artwork()` filter and the page's CSP already admit), with no user name and no port. Anything else
   is a 400 and nothing is fetched. A redirect from upstream is followed only to another allowlisted URL, at
   most three hops (the same pattern as `fetch_remote_torrent`). Upstream bodies over 8 MB are refused.
2. **Fetch once, make every width.** The first request for an image downloads it and runs one ffmpeg process
   that decodes it once and writes all four widths as WebP (`libwebp`, quality 70, Lanczos scaling). Images are
   never upscaled: a 640 px source stays 640 px at every width. Concurrent requests for the same image share
   that one download. At most four downloads plus encodes run at a time across the whole server
   (`CONCURRENT`), and ffmpeg runs under `nice -n 10` with two threads. The query string and fragment are
   dropped before fetching and hashing (`canonical()`), so `?v=1`, `?v=2` … are one entry and one fetch.
3. **ffmpeg sees only images.** The input format is pinned from the file's magic bytes (`jpeg_pipe`,
   `png_pipe` or `webp_pipe`), so a file that is really a playlist or another container is refused rather than
   probed (ffmpeg's HLS demuxer can otherwise open other files), and `-protocol_whitelist file` keeps it to the
   local source file. `-max_pixels 40000000` refuses decompression bombs. ffmpeg was already in the image for playback and thumbnails, so no new dependency.
4. **Disk cache.** Files live in `CLEARSTREAM_ART_CACHE_DIR`, default `DATA_DIR/cache/art` (`/data/cache/art` in
   Compose). Until round 2 they lived in `CACHE_DIR/art`, which on the NAS is `/cache/art` on the ntfs-3g drive
   (this document used to say `/data/cache/art`, which was only true when `CACHE_DIR` is unset). Files are named
   by a hash of the URL and the width. Every file step (cache check, writing the source, the rename into place,
   clean-up, trim) runs in a worker thread. The cache is capped at 256 MB (`CACHE_MAX_BYTES`). When it passes the cap it is trimmed to 80%, least
   recently used first. A hit refreshes a file's age at most once a day.
5. **Serving.** `image/webp` with `Cache-Control: private, max-age=31536000, immutable`, so a browser asks once
   per image and width. The route needs a signed-in session, like the rest of `/api/`. It is excluded from the
   gzip middleware, because WebP doesn't compress further.
6. **Miss.** An image that isn't cached yet is answered at once with `307` to the original URL (`no-store`), and
   its encode starts in the background. The next request (the next viewer, or this viewer's next visit) gets the
   WebP. Each session may start at most 60 new images per 10 minutes (`SESSION_NEW_IMAGES`, once the route passes
   `owner=artwork.owner_key(session)`), and at most 64 images wait or run at once (`PENDING_MAX`); past either,
   a miss just gets the original.
7. **Failure.** If the image can't be made (upstream error, not an image, ffmpeg missing or failing), the route
   answers the same `307`. A failed image isn't retried for 10 minutes.
8. **Pre-encode.** `artwork.prewarm(state, urls)` queues background encodes of backdrops a viewer is about to
   see (CONTRACTS.md "Artwork pre-encode hook"); catalog calls it from title details, recommendations and
   browse once agreed.

The web app (`artAttrs()` in `app.js`) rewrites only URLs on those same hosts, and gives the browser a `srcset`
of the four widths with a `sizes` hint, so it picks the width for the screen:

| Where | `sizes` | Typical pick |
| --- | --- | --- |
| Home hero | `100vw` | iPhone (390 px, 3×): 1280 w. Laptop (1440 px, 2×): 1920 w |
| Title sheet backdrop | `(max-width: 700px) 100vw, min(1000px, 100vw - 32px)` | phone 1280 w, desktop 1920 w |
| Wide cards (New episodes, Continue watching without a local poster) | `(max-width: 600px) 75vw, 340px` | 828 w |

Posters stay as they are: they come straight from `images.metahub.space` (`poster/small`, about 40 KB each),
and `index.html` now has a `<link rel="preconnect">` to that host so the first poster doesn't wait for a new
connection. The player's "Getting it ready" backdrop (`pressPlay`) still uses the original URL, because the
player code belongs to another change.

## Results

Measured with headless Chromium against the real static files and a mocked API (iPhone 13 profile):

| | Before | After |
| --- | --- | --- |
| Home hero image | 695,668 B JPEG | 89,574 B WebP (1280 w); 41,118 B at 828 w on a 2× phone |
| A shared title link: images before the sheet is usable | 2,247,485 B | 173,456 B |

Sizes for a real Inception backdrop (1920×1080, 695,668 B): 480 w 16,056 B, 828 w 41,118 B, 1280 w 89,574 B,
1920 w 185,782 B. One ffmpeg run for all four took about 1.4 s wall time on the desktop host, once per image.

## Tests

`tests/test_artwork.py`: non-allowlisted, `http`, user-info, port and look-alike hosts get 400 and cause no
upstream request; a session is required; the route resizes to the right dimensions, serves `image/webp` with
the immutable header and no gzip, writes all widths from one download and serves later widths from disk;
small sources aren't upscaled; a non-image falls back to the original and isn't refetched; a redirect to a
private address is refused; the input format is pinned; the LRU trim. `tests/home_runtime.cjs` checks the
page's `srcset` and that the page's host list equals the server's.

## Limits

- The first viewer of an image that wasn't pre-encoded gets the full-size original (0.55–1.0 MB) instead of
  the WebP, without waiting for the server. Later views get the cached file.
- After the move off `/cache`, the old `/cache/clearstream/art` folder (about 21 MB, 292 files on 2026-11-20)
  is no longer used and can be deleted by hand; the new cache refills as titles are viewed or pre-encoded.
- WebP only, no AVIF. AVIF would save a little more but encodes far more slowly; every browser the app
  targets shows WebP.
- No blurred placeholder yet. The hero keeps its skeleton until the image arrives.
- The cache lives on the data volume. On the NAS that is the same disk as the films; files are small and
  written once, so this was judged acceptable.
- The TV app (`apps/tv-web`) still loads backdrops directly.

## Round 2: misses no longer freeze the app (2026-11-20, platform)

The round-2 live audit (#2, P1) found that after an encode, `is_file`, `stat`, `os.replace` and `unlink` ran on
the event loop against `/cache/art` on the ntfs-3g FUSE disk. One controlled miss froze every request, other
viewers' HLS segments included, for 6.3 s; misses themselves took p50 2.8 s and p95 15 s.

| Change | Where |
| --- | --- |
| All file work after (and before) the encode in `asyncio.to_thread` (`_prepare`, `_publish`, `_cleanup`, `_hit`, `trim`) | `app/artwork.py` |
| Miss → immediate 307 to the original, encode in the background (`ArtCache.get`); `make()` waits (tests/tools) | `app/artwork.py` |
| Global cap of 4 downloads+encodes; `.src` written inside it (security N6) | `CONCURRENT`, `_make` |
| `nice -n 10`, `-threads 2`, `-protocol_whitelist file` | `encode_args`, `jobs.low_priority()` |
| Query strings dropped from fetch and key | `canonical()` |
| Per-session new-image budget, bounded queue | `SESSION_NEW_IMAGES`, `PENDING_MAX` |
| Cache moved off NTFS: `CLEARSTREAM_ART_CACHE_DIR`, default `DATA_DIR/cache/art` | `app/config.py`, `artwork.directory()` |
| Pre-encode hook for catalog | `artwork.prewarm()` |
| Same review for previews: media-file `stat`, cache check, temp file, rename and prune off the loop; ffmpeg niced | `app/previews.py` |

**Posters** (frontend-perf's request, 2026-11-20): a URL whose path contains `/poster/` is made only at
`POSTER_WIDTHS` (185 and 342 px), backdrops only at 480–1920; a width outside an image's own set gets the 307.
Posters have their own per-session budget (`SESSION_NEW_POSTERS`, 200 per 10 minutes), since one Home visit
shows about 40. The route accepts `ACCEPTED_WIDTHS` once catalog switches its width check (requested).

**Why 307 rather than streaming the first width.** Streaming the first width still makes the first viewer wait
for the upstream download and the decode (the p50 2.8 s / p95 15 s), and it would hold an HTTP response open
through an encode that can fail. The original is already allowlisted, CSP-admitted and served by the image CDN
in a few hundred ms, and the route already answered 307 on failure, so the web app needs no change. The cost is
bytes: the first view of an image not yet pre-encoded downloads the 0.55–1.0 MB original instead of a 40–185 KB
WebP. Pre-encoding on details/recommendations/browse is what makes that rare.

Measured on the team sandbox (art cache on ntfs-3g there): a miss answers 307 in 36–174 ms, the WebP is ready
1.7–2.2 s later, and `/healthz` polled every 100 ms meanwhile stayed at p95 68–296 ms (max 554 ms on a loaded
host) against the 6.3 s freeze the audit measured. Details in docs/PERFORMANCE.md.

Tests: `tests/test_platform_artwork.py` (a miss answers in < 0.5 s while upstream takes 1 s; no cache-directory
file call runs on the event-loop thread; peak concurrency is exactly 4 for 12 queued images; query variants
cause one fetch; the session budget; `nice` and `-protocol_whitelist`; default cache location; the probe pool),
and the updated `tests/test_artwork.py`. The first two fail on the 8b6ddb3 code (checked by running them against
it). The event-loop lint (`tests/test_platform_event_loop.py`) also covers this module.

## Round 4: images marked wrong (2026-11-21, catalog)

An admin can mark a title's poster or backdrop as showing another title from the title sheet ("Wrong artwork?").
The catalog then sends `null` for that image to everyone, so the card and sheet show the title's own placeholder and
neither the browser nor `/api/entertainment/art` fetches it. Upstream offers no alternative image for the same title
(every Cinemeta image is metahub's, keyed by the IMDb id). Already-encoded WebP copies stay in the art cache until the
LRU trim drops them. Details: docs/CATALOG.md "Round 4".

## Day 29: our origin only (2026-12-02, artwork connectors)

**Why.** Two costs of loading pictures from another site:
- **Play waited on posters.** On a line Chrome rates 3G or slower, it held a film's stream behind about 12 search posters
  still loading from `images.metahub.space`: 15.2–15.9 s (`~/.local/state/clearstream/d28-race-repeat/README.md`).
- **Privacy.** The other site saw which titles a member looked at.

Checked against the code on 6d244b6. Backdrops already came through this route, except a miss, which was a 307 to the
original. Posters (cards, search box, title page) and the press's waiting picture loaded straight from the other site.

**What changed.**
- **The page** (as of round 4, the lead's decision "strictly not slower").
  - Backdrops go through this route, as before (`artAttrs`'s `srcset`). So do title logos (the title page's, by
    `artAttrs(title.logo).src`; the Home hero's, UI round 6) and the wait's artwork (`openPlayer`), which is also the
    video's `poster`.
  - **Posters and small pictures load direct, as before this change:** cards, the search box, the title page's
    poster-as-backdrop and episode pictures. They stay direct until the NAS path is measured on HTTP/2, on the beta
    through the tailnet after merge (ROADMAP, a day-30 row).
    - Round 3 sent them through the NAS too (`h()`). A cold Home's 2nd load then lost about 300 ms on the hero (the
      table below), so round 4 took that out.
    - `index.html` keeps its preconnect to metahub for them.
  - The page no longer keeps its own host list. The server's `ART_HOSTS` is the one allowlist, and anything else gets
    a 400 there.
- **The nearest width** (`ArtCache._check`). A width outside an image's role set is answered at the nearest width
  it is made at: the largest not over it, else its smallest. So `w=1280` serves a poster at 342 px, a logo at 800 px
  and an episode picture at 300 px. Until now such a width got the original, fetched again on every view.
- **A miss is an instant 307, as before this change** (round 3, the lead's decision on the desk's review). An
  uncached picture answers 307 to its own site with `no-store` at once, and its WebP is made behind it. The next
  request is served from the NAS. The same holds for a failure, a spent session budget and too many encodes pending.
  - Round 1 made the browser wait while the NAS fetched the original: 8 at once, up to 8 MB, with a 404 placeholder
    on a failure.
  - That made every first view of a picture depend on the NAS. The lead put speed on the core path ahead of
    origin-only for pictures not yet made.
  - Test: `test_an_uncached_picture_redirects_at_once_and_the_next_comes_from_the_nas`.
- **The members' files stay per member** (PT-88), and the lead asked for the reason. With one shared cache, a
  member's first request for a picture someone else had viewed would answer 200 from the NAS instead of 307. That is
  how PT-88 (day 26) found a member could tell which titles another had searched or opened. So a member's own views
  are made under that member's name. What every member is shown anyway is made once for everyone, in the household
  folder below.
- **Roles** (`artwork.role`):
  - a Cinemeta `/poster/` URL is a poster;
  - a TMDB URL names its role by its rendition: `w500` poster, `original` logo, `w300` episode picture, `w1280`
    backdrop;
  - a Fanart.tv `.png` is a logo and its `.jpg` a backdrop.

  Logos are WebP with transparency (`yuva420p`; `test_a_logo_keeps_its_transparency`).
- **The household folder** (`art/household/`, cap `HOUSEHOLD_MAX_BYTES` = 256 MB). Each sweep round
  (app/artsource.py) pre-encodes the picks for household titles into it, one at a time:
  - only the sweep writes or trims it;
  - a member's read never refreshes a file's age;
  - the members' trim never reaches it.

  So every member's first view of a household title's art is a hit, and no member's views change what another gets
  (privacy checklist item 5; `test_household_pictures_are_one_set_no_member_touches_or_trims`).
- **Play still cancels pictures on its way** (`holdArt` in `presentPlayer`, day 27). The same-origin pictures share the
  page's connection, which over HTTP/2 (Cloudflare) no longer queues behind a separate CDN connection.

**Measured: a cold Home** (round 3, 2026-12-03 00:2x UTC, `~/.local/state/clearstream/artwork/coldhome/`).
- **Setup:** two kit sandboxes per image, with the real library read-only, no connector keys and a member signed in.
  Each sandbox had 4 loads, each in a fresh browser. Chrome was throttled to 25 Mbit/s with 60 ms latency.
- **Images:** base is the default 2d6fce9; r3 is this change.
- **Measures:** ms from navigation until the hero picture, and the first 8 card pictures, were complete.

| Load | Hero, base | Hero, r3 | 8 cards, base | 8 cards, r3 |
|---|---|---|---|---|
| 1st (the NAS has made nothing) | 1007, 1001 | 742, 804 | 788, 677 | 742, 858 |
| 2nd (WebPs still being made behind 307s) | 481, 469 | 755, 799 | 724, 636 | 755, 799 |
| 3rd, 4th | 461–514 | 477–520 | 630–729 | 558–749 |

- **Third-party requests:** base asked metahub for 32 pictures on every load. r3 asked for 14 on the 1st load and
  none on the 4th.
- **Not faster everywhere:** the 2nd load is about 300 ms slower for the hero. On the kit's plain HTTP/1.1 door, all
  33 pictures share Chrome's 6 connections to the NAS, where base sent the posters to metahub's own connections, and
  307s for pictures still being made add a hop.
- **Not measured:**
  - Production's door is Cloudflare's HTTP/2, where the pictures share one connection without that queue.
  - With connectors on, the sweep pre-makes household titles' pictures, so these sandboxes, which have no keys, are
    the worst case.

**Round 4: posters direct again, measured the same way** (2026-12-03, sandboxes interleaved base, r4, base, r4; ms):

| Load | Hero, base | Hero, r4 | 8 cards, base | 8 cards, r4 |
|---|---|---|---|---|
| 1st | 974, 983 | 946, 973 | 861, 763 | 786, 787 |
| 2nd | 488, 530 | 471, 559 | 657, 690 | 698, 773 |
| 3rd, 4th | 462–517 | 455–502 | 622–641 | 606–669 |

- **Requests:** both made the same ones on every load, 30–31 to metahub and 1 backdrop to the NAS.
- **Result:** the 2nd load's hero matches base (mean 515 ms against 509). The cards' spread overlaps base's (606–773
  against 622–861).

**Disk.** Two caps: the members' 256 MB, as before (production held 213 MB on 2026-12-02), plus the household's
256 MB.

**Not done.**
- The TV, Roku and Android apps still load `poster` and `backdrop` URLs directly. Those are now TMDB's where a
  connector picked one: TMDB `w500` posters and `w1280` backdrops, smaller than Cinemeta's 1920 px JPEGs.
- **The first view of a picture not yet made still loads from its own site** (the 307 above). So that site sees that
  first view. A household title's pictures are made ahead by the sweep, so Home's are served from the NAS.
- **Posters still load from metahub** (round 4): metahub sees the views of cards and the search box, as before this
  change. Day 30 measures the NAS path on HTTP/2 first.

## Day 30: failures that last (2026-12-03, infra)

**Why.** An image that failed was not retried for `FAILURE_TTL` (600 s), the same as the sweep's `ROUND_EVERY`
(app/artsource.py). So every round downloaded the same oversize TMDB logos again, up to `MAX_SOURCE_BYTES` (8 MB)
each, before "Artwork is too large". On 12-03 production logged 69 "too large" in 7.5 h (03:48–11:16 UTC) and 34
ffmpeg refusals over `MAX_PIXELS` (40 MP), each a full download. The lead counted 97 tries overnight, up to about
0.8 GB.

**What changed** (`app/artwork.py`). `ArtUnavailable(lasting=True)` marks a failure caused by the image itself: over
`MAX_SOURCE_BYTES`, not a JPEG or PNG, or ffmpeg's "exceeds specified max pixel count". Such an image isn't tried
again for `LASTING_FAILURE_TTL` (a day): TMDB's file paths never change their bytes, so a retry would fail the same
way. Upstream errors (a status, a timeout, a network error), a slow encode and other ffmpeg failures keep the
10-minute retry. `_failed` now holds when each key may be tried again. The route still answers 307 to the original
meanwhile, as before. The failures are in memory, so a restart tries each once more.

Not done: asking TMDB for a sized logo (`w500`) instead of `original`. `w500` already names the poster role in
`TMDB_ROLES`, and 500 px is under the 800 px hero logo, so it would need its own role change and judging.

Tests: `tests/test_d30_artwork_lasting.py`: too large and over 40 MP fetched once a day, not every round; a 503 still
retried after 10 minutes (a guard).
