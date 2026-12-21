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
- **The first view of a picture not yet made still loads from its own site** (the 307 above; day 38 streams it
  through the NAS instead, "Day 38: the LAN only"). So that site sees that
  first view. A household title's pictures are made ahead by the sweep, so Home's are served from the NAS.
- **Posters still load from metahub** (round 4; done on day 38 for the web and TV pages): metahub sees the views of
  cards and the search box, as before this change. Day 30 measures the NAS path on HTTP/2 first.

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

## Day 33: the title sheet's backdrop on a 3x phone (2026-12-06)

The sheet's backdrop asked for at most 2x density (`ART_MAX_DPR`), so a 390 px, 3x phone got the 828 px width drawn 1170
px wide. The title sheet now asks for up to 2.8x (`artAttrs(url, sizes, 2.8)`), which picks the 1280 px width on a 3x
phone, and the sheet's art is a band 281 px tall (390 wide), not the whole header (UI.md "Day 33: the phone title hero").
Home's hero and every card keep 2x; a 2x phone still gets 828 px. Cost: the larger WebP width for the sheet's one
picture on a 3x phone.

## Day 33: title logos arrive with the sheet (2026-12-06, perceived speed)

**Why.** The owner: "custom font titles load noticeably slower when inspecting a title card". A title's name is drawn as
its logo artwork on the title sheet and on Home's hero (the day-29 artwork connectors). On a tap the sheet drew at once,
but the logo came late and the heading was an empty box until it did.

**Cause** (measured in a rig, see Results). Three things added up:

1. The logo `<img>` was created only when the sheet rendered, so its request started after the tap.
2. The browse, Home and detail pre-encode hooks named the backdrop only. Of the logos, only the sweep's top 300 titles
   (`app/artsource.py`) were made ahead, so a tap usually found its logo not made.
3. A miss answers `307` to the picture's own URL, and for a TMDB logo that is the `original` PNG: a median 110 KB, up to
   1.73 MB (20 sampled logos; `w500`: median 31 KB, max 97 KB; our WebP at 800 px: median 25 KB, max 79 KB). On Slow 4G
   (1.6 Mbit/s) the 1.7 MB one took 9.6 s.

**What changed.**

- `app/routers/entertainment.py`: the browse (first 12 cards), Home (hero and shelf) and detail hooks name each title's
  `logo` next to its `backdrop`, so the WebP is usually made before the tap. They go through the same per-member
  `artwork.prewarm` as before (not charged to the session budget; `PENDING_MAX` 64 and `CONCURRENT` 4 still cap it).
- `app/artwork.py:fallback` and the route's miss: a TMDB logo not made yet redirects to the same file's `w500` rendition
  (`/t/p/original/` → `/t/p/w500/`), never the original. The encode still starts in the background and the next view gets
  the immutable WebP. Backdrops and every other picture still redirect to their own URL. `w500` upscales a tiny
  original (one sample went from 12.6 KB to 24 KB), still far under the 133 KB median of the originals that mattered.
- `app/static/app.js:logoArt`, `warmLogo`: the logo is a box (`span.title-logo` / `span.hero-logo`) holding the title's
  name from the first frame, with the logo `<img>` (empty `alt`, so a reader hears the name once) lying over it at
  opacity 0. When it loads the box gets `is-loaded`: the picture fades in (0.25 s) and the name fades out. A logo that
  fails or never arrives leaves the name where it was. The box keeps the reserved height (120 px, 72 px on a phone), the
  name sits at the bottom like the logo, and the logo is drawn at the same size as before, so nothing moves. A cached
  logo (`img.complete`) shows without a fade. The sheet and the hero use one URL (`w=1280`, which the server serves at
  its 800 px variant), so a logo fetched for one is cached for the other.
- Prefetch on the signals the app already has: a card's `pointerdown` (press-start of a tap), a mouse's hover dwell
  (`warmOnIntent`, the same dwell that looks up releases) and `warmReleases` when a prefetch is allowed.
  `warmLogo` uses `fetch(url, {redirect: "manual"})`, so a logo that is not made yet gets its `307` and the browser
  does **not** follow it to TMDB: the NAS still starts the encode behind it, so the ask-ahead itself reaches no third
  party. A cold `<img>` that was not asked ahead is still sent to the picture's own site by the same instant `307` as
  before (now to the 500 px file); that is the day-29 behaviour, not a new exposure. One ask per logo is in flight at a
  time (`warming`), so a press after the hover dwell's ask is not a second request.
- `app/static/styles.css`: the logo block (the box, the absolute logo, the fade, the phone height). No `onerror` swap
  any more.

**Decisions and why.**

- Text-first fixed box, crossfade, instead of waiting for the logo: PRODUCT.md "calm, phone-instant": the sheet's
  heading is readable at the first frame and never jumps. A title has no logo until the catalog gives one, so a title
  without one is exactly the plain heading as before.
- `w500` for a miss, not `original`: the smallest TMDB logo rendition that still covers the logo's drawn width on a 3× phone (about 280 css px).
- Formats: kept WebP at 400/800. AVIF is not in the image's ffmpeg 5.1; WebP encoder tweaks (quality 50–70, compression
  level 6, lossless for the PNG's flat colours) moved a 20-logo set's total by 3–8 % (lossless was 45 % bigger), not worth
  the risk to a cache that is already made.
- Not done: asking TMDB for a sized logo from the start (the catalog gives `original`; `w500` is only the miss path) and
  a service worker cache for logos (the immutable response header already makes the second view free).

**Results.** Rig (outside the repo; evidence under `~/.local/state/clearstream/title-logos/`): the real `app/static`
files and canned API answers behind one shaped link (normal: 40 ms RTT, 20 Mbit/s; slow: 150 ms RTT, 1.6 Mbit/s; both
one shared link), a stand-in for the art route that behaves as `artwork.py` (hit: WebP, immutable; miss: instant `307`,
encode started 1.8 s later), Playwright Chromium and WebKit, iPhone 13 viewport (390×844) and a 1440×900 desktop, a
133 KB and a 1.73 MB logo, 2 runs each (median). Tap → logo drawn, in ms (before → after, one tap on a Home card whose
logo was not made; "Home hook" models the prewarm having run by the tap; "not hooked" a title no hook named, so the
`w500` miss path alone):

| Engine | Device | Net | Logo | Tap on a card: before → after (Home hook) → after (not hooked) | Shared link (sheet first): before → after |
|---|---|---|---|---|---|
| Chromium | phone | normal | 133 KB | 179 → 66 → 140 | 884 → 840 |
| Chromium | phone | normal | 1.73 MB | 825 → 111 → 153 | 1536 → 855 |
| Chromium | phone | slow | 133 KB | 1495 → 542 → 715 | 8904 → 7918 |
| Chromium | phone | slow | 1.73 MB | 9608 → 962 → 1073 | 17012 → 8277 |
| Chromium | desktop | normal | 133 KB | 186 → 76 → 140 | 928 → 827 |
| Chromium | desktop | normal | 1.73 MB | 826 → 95 → 150 | 1552 → 854 |
| Chromium | desktop | slow | 133 KB | 1498 → 538 → 712 | 8790 → 8000 |
| Chromium | desktop | slow | 1.73 MB | 9629 → 960 → 1072 | 23092 → 8318 |
| WebKit | phone | normal | 133 KB | 365 → 331 → 272 | 1330 → 1104 |
| WebKit | phone | normal | 1.73 MB | 1017 → 330 → 264 | 1846 → 1268 |
| WebKit | phone | slow | 133 KB | 2174 → 966 → 733 | 10820 → 8278 |
| WebKit | phone | slow | 1.73 MB | 10262 → 1790 → 1286 | 18162 → 8920 |
| WebKit | desktop | normal | 133 KB | 704 → 260 → 235 | 1688 → 1062 |
| WebKit | desktop | normal | 1.73 MB | 1307 → 226 → 224 | 1838 → 1128 |
| WebKit | desktop | slow | 133 KB | 2228 → 968 → 726 | 9716 → 8310 |
| WebKit | desktop | slow | 1.73 MB | 10302 → 1786 → 1274 | 18064 → 8979 |

- Bytes of the logo a tap pays for: 133 KB PNG → 26 KB (`w500`) on a miss or 39 KB (WebP 800) when made; the 1.73 MB PNG
  → 62 KB or 79 KB. Across the 20 samples: median 110 KB → 31 KB / 25 KB; the worst 1.73 MB → 97 KB / 79 KB.
- Layout: Play's position moved 0 px after the sheet first showed and the late layout shift was 0 in every tap case,
  both before and after, except one of 16 desktop hover rows (8.7 px, shift 0.001; five reruns of that exact case gave 0 px
  and 0) (Chromium; the shared-link slow rows show the same 0.0165 phone / 0.001 desktop before and after,
  from the sheet's own backdrop and text, not the logo). The render test (`tests/d33_title_logos.cjs`) asserts the box's
  size and position and Play's position at the first frame and after the logo, on a phone and a laptop viewport.
- Hover (desktop, 800 ms rest on the card, then click) did **not** shorten a miss in the rig (e.g. 712 → 706 ms): the
  ask-ahead is a `redirect: "manual"` fetch, so it starts the encode but cannot pre-download the `w500` file from
  another site. It helps when the logo is already made (it warms the browser cache with the immutable WebP, as the
  press-start does) and starts the encode earlier than the sheet would. Honest limit: the big win is the prewarm hooks
  plus `w500`, not the ask-ahead.
- Caveat: the rig's client code is the real app, but its art route is modelled on measured sizes over plain HTTP/1.1
  (production is HTTP/2 through Cloudflare). The real server logic is covered by pytest and the browser gate. The load
  average was 5.5 at the start of the matrix and 1.4 at the end (`uptime`, 03:51 and 04:21 on 12-06).
- The shared-link rows are dominated by the page's own bundle on the slow link (the sheet draws at about 7 s); the logo's
  gain there is the gap after the sheet: 1.6 s → 0.7 s (133 KB) and 9.8–15.9 s → 1.1 s (1.73 MB) on Chromium.

**Tests.** `tests/test_d33_title_logos.py` (5): `artwork.fallback` cases, the route's `w500` redirect for a cold TMDB logo
and the self redirect for a backdrop, and the browse, Home and detail hooks name the logos (fail before: no `fallback`,
and only backdrops were named). `tests/d33_title_logos.cjs` (5, real headless Chrome): on a phone and a laptop the name is
in the reserved box at the first frame, the logo fades in over it and nothing moves, a failed logo leaves the name in
the same box, a card's press-start asks for the logo with `redirect: "manual"` before the sheet opens, and a hover dwell
asks for it while a pass across the card does not. All five fail on the base. Updated for the new shapes:
`tests/test_d29_connectors.py` (the cold logo's redirect), `d29_artwork_web.cjs`, `d29_ui_r6.cjs`, `d30_area9.cjs`.
Budget (`scripts/perf-budget.py`, merged on the default after #453, review round included): app.js 162,562 → 162,648
served gzip-9 (+86 B; Brotli 135,753 of 135,770; ceilings 162,690 / 135,770), paid for in part by dropping the `onerror` swap
and the sticky bar's alt fallback; styles.css 19,731 → 19,757 (+26 B over the default after the grain, #449; ceiling 19,805; Brotli 16,849 → 16,875 of 16,920).

**Limits / next.** A logo no hook named and a first-ever view still pay the `w500` download (26–62 KB in the rig, 0.7–1.3 s
on Slow 4G); the sweep's top 300 titles cover most of what is browsed. Logos are never pre-fetched for a search result
(search is not hooked). A title whose logo TMDB lacks in English still gets its plain heading.

**Review round (2026-12-06).** (a) `ArtCache.prewarm` looked only in the member's own folder, so a logo the household
sweep had already made (the top 300 titles) was downloaded and encoded again once per member that opened a title; the
disk check in `_make` now also accepts a complete household set (`ArtCache._made`), and a member's views are served from
it as before. Test: `tests/test_d33_title_logos.py::test_a_logo_the_sweep_made_is_not_fetched_again_for_each_member` (fails
before: one fetch and one encode per member). (b) The hero's `text-shadow` is inherited by the hidden name, so a faint ghost
of the name could show behind the logo; `.hero-logo.is-loaded` and `.title-logo.is-loaded` now set `text-shadow:none`.
Test: `tests/d33_title_logos.cjs` (real Chrome, computed style on Home's hero, no console error; fails before). Also the
`warming` dedupe above (test: three presses while the ask is in flight make one request; fails before).

## Day 34: the card glow's colours (2026-12-06, UI)

Every title the server sends carries `tint`, four hex colours (its corners) read from its poster (`app/arttint.py`; design and tests in
docs/UI.md "Day 34: the card glow"). The poster is downloaded a second time only by that worker, through `ArtCache._download`
under the same slots, one at a time, 0.25 s apart, and kept as 27 characters (four hex colours, validated on load, in `Title.tint` and in the client) in `tints.json` beside the art cache.

## Day 38: title logos read on their art (2026-12-11, P0)

**Why.** The owner, on the iPhone app's Home (the same page as mobile web): "that gladiator custom title font is unreadable
against the creative". A logo is drawn in its studio's colours, and nothing checked those colours against the art behind it.

**Cause (measured).** Gladiator's logo (TMDB `fGZCwm7zCFJ75EgpeuH3A5JQBmJ.png`) is black lettering: its opaque pixels
have a mean relative luminance of 0.0. It sat on a dark brown backdrop under the hero's dark scrim. This is not one title.
Of 298 logos sampled from production's `artpicks.json`, 53 (about 1 in 6) average under 0.18, the level where a logo drops
under 4.5:1 contrast on black. 31 average under 0.10.

**Decision.** Calm, readable at a glance (docs/PRODUCT.md). The app has only a dark theme, and logos sit at the bottom of the
hero and sheet, where the scrim is darkest. So every logo is drawn light on a soft dark halo:

- `app.js` `logoArt` (its inner `logoDark`, kept inside so the tests that run `logoArt` alone still can): when the logo
  has loaded, it is drawn once on a 48×16 canvas, and the mean relative luminance of its opaque pixels is taken (each
  channel linearised first; weighting before the gamma counted a bright red as dark). Below `LOGO_DARK` (0.18), the box gets `is-dark-logo`.
- `styles.css`: every logo gets `drop-shadow(0 0 1px …) drop-shadow(0 2px 14px …)`, a dark halo, so a white logo reads
  on a pale sky. A dark logo is drawn `brightness(0) invert(0.94)` (off-white) with the same halo. Saturated colours above
  0.18 (a bright red is 0.21, which is 5:1 on black) keep their colour.
- The image is asked for with `crossorigin="anonymous"`, so the canvas can be read. The route is our origin, and the
  hosts a not-made logo redirects to (image.tmdb.org, assets.fanart.tv) answer `Access-Control-Allow-Origin: *`
  (checked 12-11). It is the same request mode as `warmLogo`'s `fetch`, so it costs no second download.
- If the canvas can't be read (a host that drops CORS, or a broken image), the logo is not shown and the title stays as
  text. The name never disappears behind a logo nobody can read.

Rejected: comparing the logo to the backdrop pixels behind it. The hero's scrim and the sheet's gradient change what is
really behind it, and it would mean a second image read for each title. Rejected: a server-side tone in `artpicks.json`.
That needs a change to the sweep, and titles the sweep hasn't reached would stay unreadable.

**Proof.** `tests/d38_logo_tone_resume_art.cjs` (real Chrome, 390×844, no console error): a near-black logo on dark art
is off-white on the halo in the sheet and on Home's hero. A light logo and a bright red logo keep their colours with the
halo. `tests/d33_title_logos.cjs` still passes. Gladiator's real logo was checked in Chrome at 390×844 on the hero and the
  sheet: off-white, crisp, no console error (see the PR). VM tests that run `logoArt` or the resume card on their own
  (`d16_upnext`, `d17_relaunch`, `d29_ui_r6`, `d29_artwork_web`, `p0_continuity_dismiss`) got an `artAttrs` or canvas stub.

## Day 38: no black resume pictures (2026-12-11, P0)

**Why.** The owner: "it's a black screen thumbnail in the continue watching". The card was "Pick up where you left off"
for Ferris Bueller's Day Off (production media 80914).

**Cause (measured on production).** Two things.

1. `app/previews.py` took the file's frame at a fixed `min(30 s, 10%)`. Ferris is black from about 12 s to 40 s (frame
   luma by time: 5 s 93, 15 s 0, 30 s 0, 45 s 37, 60 s 67, 300 s 124). Its cached picture had a mean luma of 0.89.
   68 of 256 cached previews had a mean luma under 20.
2. The resume card (`continuitySurface`) showed that frame first. The Continue watching row (`libraryCard`) has shown
   the title's catalog art first since day 28 ("a dark frame from the file made Continue watching hard to recognise").

**What changed.**

- `app/previews.py` `pick_point`: the old point is tried first. If its frame is dark (a 16×9 grey mean under
  `DARK_FRAME` 28), the frames at 15%, 25%, 40% and 55% of the film are tried, and the first lit one is taken. If every
  frame is dark, the brightest is taken. There is a 10 s budget, and the old point is kept when the length is unknown.
  The cache key moved to `v2`, so every cached picture is made again once. The browser keeps an old picture for at most an hour (`max-age=3600`), and the service
  worker never caches thumbnails.
- `app.js` `continuitySurface`: the title's backdrop first (through the art route, `sizes` 128px), then the file's
  poster, then its frame, then the film icon. Each one that fails gives way to the next. Other frame users (the hero
  pick-up, next-up cards, the row) already put the backdrop first, and episode rows benefit from the server fix.

Perf budget: app.js +327 B served (+200 B Brotli) on the merge with 6293ff73 (the LAN only), styles.css +55 B (+30 B); `perf-budget.json` app.js entries dated 12-12.

**Results.** Ferris: the point picked is 927 s, luma 93.8, found in 0.73 s inside the container. Re-picking every
production video whose cached picture was dark: 54 of 56 are now lit. Two very dim films stay under 28 (24.7 and 20.5)
on their brightest frame. The slowest pick took 6.9 s, once per file. Tests: `tests/test_preview_frame_pick.py` (a real
encoder: a video that opens with 4 s of black gets a lit thumbnail; fails before at luma 7.8) and the resume cases in
`tests/d38_logo_tone_resume_art.cjs` (art first, then the frame, then the icon; no console error).

## Day 38: the LAN only (2026-12-11, artwork proxy)

**Why.** The owner: a screen in the house should talk to the NAS and nothing else. Until today a picture the NAS had
not made yet was a 307 to TMDB or metahub (day 29 round 3), and posters, episode pictures and continuity cards loaded
from metahub directly (round 4). So those sites saw which titles each screen showed, and the CSP had to admit them.

**What changed.**
- **A miss streams the original through the NAS** (`ArtCache.relay`, `Relay`; the route in
  `app/routers/entertainment.py`). It answers 200 with the image's bytes as they arrive, `no-store` and `nosniff`, never
  a `Location`. The WebP is made behind it from the same fetch, so the next view is served from disk.
  - **One fetch per picture.** Fetches are keyed by (scope, canonical URL), with the scope from `cache.key(u, account)`,
    so a member's views stay that member's (PT-88). Concurrent misses and the encoder join the running fetch. A
    finished fetch is kept `RELAY_KEEP` = 30 s (32 MB in all), so a second width asked for at once reuses it.
  - **Timeouts.** No first byte within `RELAY_FIRST_BYTE` = 6 s, or anything that is not an image (sniffed by magic
    bytes), is a 404 with `no-store`, and the page shows its placeholder. A whole fetch is cut at `RELAY_TOTAL` = 30 s.
    A failure is not fetched again for `RELAY_RETRY` = 60 s, or the lasting-failure TTL when the image itself is the
    cause. At most `RELAY_MAX` = 64 viewer fetches run at once.
  - **Redirects** from upstream are followed only to another allowlisted URL, as before.
- **The page** (`app/static/app.js`). Every outside picture goes through `artSrc` / `artAttrs`: cards and the search
  box (`posterEl`), episode pictures without a file of ours (`artSrc(ep.still)`), continuity cards (`artSrc(d.backdrop,
  480)`), backdrops and logos. The wait's artwork in `openPlayer` already went through the route. `h()` leaves a `src`
  as it is. `quickplay.js` asks for the poster the same way.
- **The TV page** (`apps/tv-web/www/js/app.js`): an `art(url, w)` helper sends its posters and backdrops through the
  same route.
- **The CSP** (`app/main.py`): `img-src` no longer names any catalog image host (`ART_HOSTS`), so a raw URL that slips
  through shows its placeholder instead of contacting that site. `index.html` drops its metahub preconnect.
- **Why not round 3 again.** Round 3 put posters through the NAS and lost ~300 ms on a cold Home's 2nd load, because a
  miss was a 307 hop back to metahub. Now a miss is one hop, streamed, and the measure below was taken before merge.

**Measured: cold Home and #/movies** (2026-12-11, the round-4 kit `~/.local/state/clearstream/artwork/coldhome/` with a
`page` argument; sandboxes `--checkout --no-reload --media ro --releases fake`, a member signed in, 4 loads each in a
fresh browser, Chrome throttled to 25 Mbit/s and 60 ms; interleaved base, day 38, base, day 38; base is cffb27e8; ms
from navigation until the hero picture and the first 8 card pictures were complete):

| Page, load | Hero, base | Hero, day 38 | 8 cards, base | 8 cards, day 38 |
|---|---|---|---|---|
| Home, 1st (the NAS has made nothing) | 1002, 1101 | 807, 1064 | 836, 937 | 917, 1300 |
| Home, 2nd | 548, 1499 | 502, 987 | 773, 1942 | 729, 1291 |
| Home, 3rd, 4th | 495–1121 | 524–915 | 679–1863 | 639–1081 |
| #/movies, 1st | 555, 931 | 542, 561 | 1101, 1164 | 665, 725 |
| #/movies, 2nd–4th | 675–932 | 454–609 | 1086–1416 | 651–819 |

- **Requests:** base asked metahub for 30–31 pictures on every Home load (28–29 `images.`, 2 `live.`) and 56 on every
  #/movies load. Day 38 asked no host but the NAS: 32 pictures on Home, 49 on #/movies.
- **The second pair ran with the host busy** (the node suite ran beside it), so both arms are slower there. Compare
  within a pair: the first pair is the clean one.
- **Faster:** #/movies' cards (651–819 against 1086–1416), since the NAS's WebPs are smaller than metahub's JPEGs, and
  every hero load after the first.
- **Slower: Home's 1st load's 8 cards** (+81 ms clean, +363 ms busy). Nothing was made yet, so all 32 pictures stream
  through the NAS on the kit's HTTP/1.1 door (6 connections) while their WebPs are made. From the 2nd load on, Home's
  cards are as fast or faster. These sandboxes have no connector keys; with keys, the household sweep makes Home's
  pictures ahead, so a real Home's 1st load is mostly hits. Production's door is Cloudflare's HTTP/2, not measured here.
- Raw numbers: `~/.local/state/clearstream/artwork/coldhome/day38/` (`base*.jsonl`, `lan*.jsonl`, one line per load,
  and the kit's `coldhome.py` and `run.sh`).

**Tests.**
- `tests/test_artwork.py`: a miss returns 200 with the original's bytes, no `Location`, `no-store`, `nosniff`, and one
  upstream hit for two widths (`test_a_miss_streams_the_original_through_the_server_never_a_redirect`); concurrent
  misses share one fetch, streamed before the rest arrives, and another member's is its own; an upstream that never
  answers and a non-image are 404s, never retried within the window; a redirect off the allowlist is a 404; the CSP's
  `img-src` names no catalog host.
- Updated from "307" to "200 through the NAS": `test_d29_connectors.py`, `test_d33_title_logos.py`,
  `test_d26_privacy_catalog.py`, `test_d35_ui_pass_batch_a.py`, `d20_title_hero.cjs`, `d29_artwork_web.cjs`,
  `d30_search_clarity.cjs`, `d34_card_glow_always.cjs`, `d35_ui_pass_batch_a.cjs`, `home_runtime.cjs` (no preconnect).
- **Fail before** (the new tests on cffb27e8): 13 Python tests fail for the right reasons (a miss is a 307; no
  `ArtCache.relay`; `img-src` lists the catalog hosts), and 7 node tests (`artSrc` is not defined; the typeahead asks
  for the poster directly; the preconnect is there).
- Perf budget (with brotli): `app.js` and tv-web `app.js` grow by a few bytes; their entries are dated 2026-12-11.

**Not done (native apps and the launcher).** These still load catalog URLs directly; each needs its own change:
- Android: `Components.kt` `Artwork` and the Home row's Watch Next pictures.
- Roku: `apps/roku/source/Api.brs` `csArtwork`.
- tv-web's launcher feed (`core.js` `watchNextJson`): the launcher has no session cookie, so it needs a signed or
  public art route first.
