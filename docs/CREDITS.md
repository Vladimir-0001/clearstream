# Next episode at the credits

The web, TV web, Android and Roku players ask the server for credit markers. Their fallbacks differ.

When an episode's closing credits start, the player shows an **Up next** card naming the next episode, with
**Keep watching** and **Play now** buttons. A ring around Play now fills over 15 s of playback, then the next
episode plays. Before this, a card appeared at a fixed 20 s before the end of the file, usually well into the
credits or after them.

## How the credits are found

TV credits are almost always white text on a pure black background, and a series keeps the same layout
episode after episode. The server (`app/credits.py`) samples the last 7 minutes of the file:

1. **Sampling.** ffmpeg decodes keyframes only (`-skip_frame nokey`) and picks the last keyframe at or before
   every 2 s mark. Each frame is scaled to 64×36, converted to full range (black = 0, whatever the source's
   range or bit depth) and made grey.
2. **A credits frame** has at least 75% *black* pixels (luma < 16) and at most 5% *dim* pixels (16–39).
   Measured on Larkspur: credits frames have 85–99% black and 0–4% dim. A dark scene can be just as black on
   average, but it is full of dim pixels from shadows and grain: 9–30% in the dark final scenes of Larkspur S1E5
   and S1E8. The dim share is what separates them; overall darkness alone started the credits minutes early
   in those episodes.
3. **The credits** are the run of credits frames that lasts to the end of the file:
   - up to 20 s of something else may follow it (a network or Apple TV+ logo);
   - gaps of up to 6 s inside it are allowed (a title card);
   - the run must be at least 20 s long, so a fade to black doesn't count;
   - day 29: up to 20 s of something else may also sit between runs (a studio logo, a crew card whose lettering reads
     as dim), and the credits start at the first run of 20 s or more (GET-AND-PLAY.md "Day 29: the next episode,
     without stopping").

   The answer is the time of its first frame.

When the keyframes give no answer, a denser pass checks the last 100 s for an opening card on black.
Detector v5 also joins runs across dense crew cards and checks for an explicit closing chapter when the
picture gives no answer. See the [twelve pilot checks](PILOT-CREDITS.md) and the
[synthetic episode endings](GETPLAY-EPISODE-END.md). A failed read leaves the result open for retry.

Sampling takes 2–5 s per episode (up to ~17 s on the busy NAS disk), under `nice`/`ionice`.

## When it runs

- **Ahead of time:** `warmup.credits_library` checks every library file that `file_identity` sees as an
  episode, one at a time, only while nobody is watching (`health.busy`), after the probe and keyframe passes.
- **On demand:** `GET /api/media/{id}/credits` → `{"start": 1874.8, "duration": 1953.0}`, or
  `{"start": null}`. The web player first asks when there is a next episode or one pending and
  playback has passed the first minute or fewer than ten minutes remain. It retries an inconclusive answer
  at most once a minute in the final five minutes, stopping with 20 s left. A marker or a guess is final.
- **Cache:** results are kept in `probe_cache`, keyed by file, size and modification time. Bump
  `credits.VERSION` after a rule change to check everything again.

## The player (`app/static/app.js`)

- `upNextFrom(end, creditsAt)` decides when the card shows. It uses the credits time when there is one, unless
  it falls outside the last 15% of the episode, less than 10 s from the end or more than 10 minutes before it.
  With no usable marker, a plausible server estimate (usually 78 s before the end) can offer the next episode
  early. Only a detected marker can start the early countdown. Otherwise the player advances at the end.
- The countdown counts playback time from when the card appeared. It pauses with the video and restarts after
  a seek.
- It moves on once per showing, through the existing `playNext(true)` rules: only to an episode already on
  the NAS or downloading, and at most 3 episodes without anyone touching the player.
- **Keep watching** hides the card for the rest of the episode. Seeking back before the credits hides it too.
- **Play now** reads "Starting…" (and the ring spins) the moment it is tapped. About 30 s before the card
  appears, the player looks up where the next episode is, so the tap usually starts it at once. Before
  this, after a start from Continue watching, the first tap waited silently while the show's availability
  loaded, and further taps were ignored ("cannot interact", owner, 2026-11-17).

### The card's look (2026-11-17)

The first version copied Netflix: two solid grey buttons, "Watch credits / Next episode" with a filling bar.
It floated over the middle of the picture even with the controls hidden. The card is now Clearstream's own:

- **Glass:** translucent dark (`rgb(14 16 22 / 0.42)` with an 18 px backdrop blur) and a hairline border.
- **Contents:** an "Up next · S3 · E6 · Northbound" line over the two buttons.
- **Countdown:** a ring in the brand gradient (`#5eead4` to `#38bdf8`, the wordmark's) around the play icon.
- **Placement:** above the controls while they show, in the bottom corner when they hide (96 px above the
  bottom on short landscape phones). On phones in portrait it spans the width, with the buttons sharing it.
- **One tap:** a tap on the card doesn't bring the controls back. It used to, and the card then slid up out
  from under the finger, so the first tap on Play now missed and needed a second (owner, 2026-11-17). The
  Resumed notice works the same way. While the pointer rests on the card, the controls stay up, so it doesn't
  slide away from under a mouse either.

## Measured (production library, 2026-11-16)

56 files, every copy of every Larkspur and Hallowmark episode in the library; credits found in 54:

| Show | Found | Credits before the end |
| --- | --- | --- |
| Larkspur, 32 episodes (1080p) | 32 | S1–S3: 70–82 s; S4: 86–92 s |
| Larkspur, 5 other copies (720p, AMZN) | 4 | the same as the 1080p copies |
| Hallowmark S1–S2, 19 episodes | 18 | 58–94 s |

Misses fall back to the 20 s card:

- **Larkspur S01E03 (AMZN 10-bit copy):** about 30 s of non-black material follows the credits, longer than the
  20 s allowance. The other copy of the same episode is found.
- **Hallowmark S02E03:** has no black credits in its last 7 minutes.

The keyframe sampling puts the start within about one sample (2 s) of where the black credits begin. The test
`test_real_file_credits_are_found_within_a_sample` builds a clip with 60 s of picture then 30 s of black with a
white bar, and finds 60 s ± 2 s.

## Limits and next steps

- **Over-picture credits** aren't detected; those shows keep the 20 s card.
- **Post-credits scenes** after black credits are still offered as "Up next" at the credits; **Keep
  watching** keeps the episode going.
  - **Version 4 (2026-12-08):** `find_card` now groups adjacent black-with-text runs separated by up to `GAP` (6 s)
    while requiring actual credits-frame duration (`credits_s >= CARD_RUN` for short cards, `>= MIN_RUN / 2` for full
    blocks) so multi-card credits ahead of a post-credits scene start at the first card without false-triggering on
    isolated dark frames. When a long post-credits scene pushes a full credits block (`>= MIN_RUN`, `>= CARD_RUN` of
    lettering frames) past `DENSE` (100 s), `find_post_credits` reuses the already-decoded keyframe pass frames (up to
    `POST_CREDITS_LEFT` = 150 s before the end, never before 85% of runtime, zero extra ffmpeg I/O) without overwriting
    an earlier dense `find_card` match. `GET /api/media/{id}/credits` checks `_still_downloading` first (clearing
    `state._partial_known` immediately on completion), fails closed on qBittorrent timeout/error unless cleared as
    finished, and uses live `path.stat()` when size or `mtime` changed since indexing so in-progress downloads never
    poison `probe_cache`; the web player retries an inconclusive `/credits` answer near the end (`end - t < 300 s`, at
    most every 60 s) and stops once a verdict (`start` or `"guess" in r`) arrives.
- **Shows that are consistent but not black:** a per-show fallback could use the median credits length of the
  show's other episodes when one episode isn't detected. It isn't built: the files would have to be grouped by
  show first.
- **TV players.** [TV web](TV-CREDITS.md) retries an inconclusive answer every 60 s and asks again
  when the download finishes. [Android and Roku](NATIVE-CREDITS.md) allow up to ten attempts per viewing.
  All three stop asking in the final 20 s and ignore the server estimate. Without a usable marker the card
  appears in the final 20 s on Android or 25 s on Roku and TV web.

### Unfinished downloads in the background pass (2026-12-16)

Owner report: Get & play episode endings unreliable. One cause, reproduced with synthetic files
(`tests/test_credits_unfinished.py`):

1. `warmup.probe_library` treats the downloads list as empty while qBittorrent doesn't answer (a restart, the
   VPN reconnecting), so it stores a plan for an episode that is still downloading, under its indexed size and time.
2. `warmup.credits_library` had no downloading check of its own: any episode with a plan was sampled. It read the end
   of the half-written file, found no credits in the missing tail, and kept "no credits" under that stamp.
3. The download finishes. The library keeps the half-written stamp until its next scan (up to 15 minutes), and
   `/credits` trusts it for a file already seen finished (`_known_finished`). It answered the kept verdict, the 78 s
   guess, and the web player stops asking once it has an answer. The credits (244 s before the end in the test) were
   never offered.

Fix (`credits_library` only): it skips an episode that `unfinished_local` reports as downloading, and while
qBittorrent doesn't answer it skips everything on the downloads drive (any of it may be downloading). Such an
episode is looked at by the next pass, or by the player's own ask once it has finished. No thresholds changed, no
extra reads: the pass now reads less.

Still open:

- After a download finishes, `/credits` uses the indexed (half-written) stamp until the next library scan. With no
  wrong verdict under it this only costs one more detection after the rescan.
- A player's ask waits behind a background detection already running (one at a time).
- The web player retries an inconclusive answer only within 300 s of the end, so credits that start earlier in a file
  that finished late can still be found late (web side).
