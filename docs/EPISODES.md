# Episodes: what Play offers and what the list says

Current P0: [Brannock S1 E1 webapp Up next](days/archive/day29/day29-brannock-up-next.md) documents the ready-file fallback,
failing reproduction, size decision and qualification state.

Status: round 5b (episodes team, 2026-11-21). Not deployed. Production runs d100c7c.

## Purpose

The owner said "episode stuff is broken" without details. This round looked for what was broken for series end to
end, using production history (read-only):
- the app database's `user_playback`, `media`, `submissions` and catalog cache;
- `docker logs clearstream-app` since the 12:22 UTC restart.

It then fixed the top problems, with tests. Counts and paths only; no account names.

## What was broken, ranked

| # | Problem | Evidence | Fixed in |
|---|---|---|---|
| 1 | Kestrelyn's episodes were "Not in your library". The title sheet offered Get & play on all five although they are on the NAS. | Files are named `Kestrelyn/Season 1/Kestrelyn.S01.E01.2.31.54.1080p.BluRay.x264-QFX.mkv`. The release parser reads a separated `S01.E01` as a season pack, so `_local_match` found no episode. Sandbox (a copy of the database): before, "Get & play S1 E1" and 5× "Not downloaded"; after, "Resume S1 E5" and 5 in the library. | `app/watch.py` `_local_match` |
| 2 | The show's Play resumed the wrong episode. It picked the first unfinished episode in file order, not the one the viewer was at. | One account watched Larkspur from S2 to the end. On the copy of its rows as of 2026-11-18 02:06, Play said "Resume S1 E2" (an old 19% peek) with season 1 open, instead of S4 E2. On 2026-11-18 at 22:15 that account reopened S3 E4 at its credits, then hid it from Continue watching. | `app.js` `primaryTarget`; `watch.py` `local_matches` sends `played_at` and `hidden` |
| 3 | Moving on at the credits left an episode "in progress". | Up next moves on 15 s after the credits start. When the credits are longer than 5% of the runtime, the saved point is under `FINISHED_AT` (95%). 2 of that account's 24 Larkspur S2–S4 episodes were saved at 91.2% and 92.9%, 118–164 s before the end. They stayed in Continue watching (hidden by hand later) and drove #2. | `app.js` `watchPoint`, used by the player's `writeCheckpoint` |
| 4 | A special numbered differently was invisible. Mr. Halfway's special is `S00E01 - The Visitor` on disk and S00E02 "The Visitor" in the catalog. | The file matched no listed episode. The listed special said "Not downloaded · Get & play". Sandbox after the fix: "In library · Play". | `watch.py` `catalog_episodes`, used by `local_matches` and the Library page (`app/routers/library.py`) |
| 5 | Continue watching listed several cards for one show. | Copy as of 2026-11-18: three Larkspur cards (S3 E4, S2 E3, S1 E2). After the fix: one, the newest. | `app.js` `loadContinue` |
| 6 | The episode list didn't say what you'd watched. Watched and half-watched episodes all read "In library", and the season picker always opened on season 1. | Larkspur, as above: season 1 open for someone in season 4. | `app.js` `episodeSeen` and `renderEpisodes` ("Watched", "22 min left"; opens on Play's season until the viewer picks one) |

Checked and not broken:
- **The round-5 episode check** (`releases` answers 422 when the title doesn't list the season and episode). The
  title sheet's episode list and the check read the same cached catalog entry (`EntertainmentCatalog.detail`, kept a
  day, then refetched in the background). So the sheet can't show an episode the check refuses:
  - specials and every other listed episode pass;
  - a new episode passes as soon as the refetched entry lists it, which is also when the sheet first shows it;
  - an entry with no episodes allows any number.

  The one way a client asked for an unlisted episode was a library special with a different number (#4). It now
  asks for the catalog's number.
- **Multi-episode files** (`S01E01-E02`, `S02.E03.E04`): both episodes read as here, and Play and Up next go to the
  episode after the file's last one.
- **Season packs** (round 3/4/5): only the asked file is wanted, someone else's whole pack gets a priority raise,
  and finished episodes stay playable. The existing tests pass (`test_watch_pack_episode.py`,
  `test_library_pack_episode.py`). There were no live pack plays in the logs since the restart.
- **Production logs since 12:22 UTC:**
  - 3 `availability/series` and 2 `releases/series` requests, all 200;
  - no 4xx/5xx on episode paths;
  - 39 playback saves, all 204.

## Decisions

- **The library parse, not the release parser** (#1). `_local_match` joins `S01.E01` into `S01E01` before
  `match_release`, for series and library file names only.
  - A library file is one episode, while a release name like `Show.S01.E01-E05` is a different question.
  - `app/releases.py` belongs to another team.
  - The same form occurs in 63 of 1,430 pack files (4.4%) in the round-3 sample of the local index. Search
    results named that way are still classified as season packs (next steps).
- **"Where the viewer is" means the episode played last** (#2), among episodes that were finished, or part-watched
  and not hidden.
  - A peek under `RESUME_AFTER` (120 s) doesn't count. Neither does a special.
  - That episode part-watched: resume it. Finished: the next aired one. The whole show watched: S1 E1.
  - Answers without `played_at` (an older server) keep the old rule, but never resume a hidden episode.
- **Past the credits is watched** (#3). Only when the server found the credits and they pass `upNextFrom`'s
  plausibility check (at least 10 s and at most 10 min before the end).
  - That check is the same one that drives autoplay. Without credits the point is saved as before.
  - Seeking back before the credits saves the real point again.
  - It was done in the client because `app/routers/playback.py` isn't this team's file. Rows already stored
    under 95% stay as they are.
- **A special is matched by title only when it is unambiguous** (#4):
  - the file is one episode of season 0;
  - exactly one listed special's title (at least 4 characters, not "Episode 3"-style) appears as whole words in the
    file name.

  Regular seasons keep the file's numbers.
- **One Continue watching card per show** (#5) is a client filter. `/api/playback` is unchanged, so Library and
  admin views see every row. Hiding the shown card brings the next-newest unfinished episode of that show back on
  the next load, which is honest: it is unfinished.

## Validation

- **pytest:**
  - `tests/test_episodes_library.py`: 7 passed. With this round's `watch.py`/`library.py` hunks reverted, 5 fail.
    The other two guard the 422 check.
  - The related files (display, follow, ready-ahead, `test_watch_*`, library, library pack, catalog library,
    continue threshold, round-5 releases security, local index, releases) together with the new file: 154 passed,
    0 failed.
- **node:**
  - `tests/episodes_web.cjs`: 11 passed. Against HEAD's `app.js`, 8 of its first 10 fail (the two that pass are
    behaviour HEAD already had). The 11th was added after that run.
  - `tests/next_episode.cjs` is unchanged and passes 16/16.
  - The full `tests/*.cjs` under `LANG=en_US.UTF-8 TZ=UTC`: 354 of 355 passed. The one failure was
    `greedy_cache.cjs` "space runs out…", a timing test on the loaded host; it passes 11/11 on its own, twice.
  - The Continue watching filter sits inside `loadContinue`, so `frontend_perf.cjs`'s stubbed harness for that
    function still works.
- **ruff:** clean on `app` and `tests`. mypy reports no new errors in `library.py`; the 6 there predate this round.
- **Sandbox:**
  - the checkout under uvicorn on the appdir port `clearstream-r5-episodes` (20040);
  - a copy of the production database, a throwaway admin and member, and one account's playback rows copied onto
    the member;
  - a fake empty qBittorrent and no outbound network;
  - headless Chrome on the title sheets of Larkspur, Kestrelyn, Mr. Halfway and Hallowmark, and on Home, before (HEAD's
    files) and after.

  The results are in the table above. The sandbox, its database copy and its password files were deleted afterwards.

## Limits

- **Absolute numbering** (anime: `One Piece - 1085.mkv`) still doesn't match a catalog season and episode. Nobody in
  the library has such a show today. A fix would map the Nth file to the Nth listed episode, using the catalog's
  order, only pack-wide (as `_bare_episodes` does).
- **The last episode of a show** has no Up next, so its credits aren't fetched. Closing it during the credits can
  still save under 95%.
- **Stored rows at 91–93%** stay unfinished until they are replayed. Play no longer picks them, and Continue watching
  shows only the newest per show.
- **A library episode the catalog doesn't list** (other than a title-matched special) plays from its row, but
  "Choose a version" for it gets the 422 "This title doesn't list that episode".

## Next steps, ranked

1. `app/routers/playback.py` (`continuing`): leave an episode out of Continue watching when a later episode of the
   same show was played after it. This is the server-side form of #5, and it also fixes the Library's shelf and
   the TV app.
2. `app/releases.py` `_markers`: read `S05.E01` (a `_SXX` token followed by an `_EYY` token) as an episode, so such
   search results aren't offered as season packs. This is about 4 lines plus a test.
3. Fetch the credits for every series episode, not only ones with a next episode (limit 2).
4. Ready-ahead re-added the same dead release every day for a week (`submissions` 81–91: a Hindi-dubbed
   Crown of Embers S01E02 that never primed). It needs a language preference in its pick, and a longer back-off after
   repeated timeouts. Owned by the ready-ahead code.
5. Absolute numbering (limit 1).

## Day 2: user-team findings (2026-11-21)

The day-2 user team (sandbox, phone viewport) found two episode problems. The episodes-catalog team fixed both. The
third finding, F7, is in [CATALOG.md](CATALOG.md#day-2-tv-searches-listed-movies-first).

### F2: a show the catalog doesn't know played its newest file first

"Sandbox Show" (S01E01–E03 on disk, no catalog match) listed its files as E03, E01, E02, which is database row order.
Its card's Play started S01E03 (media 78532), and the player showed "Sandbox Show" with no episode. The library's
answer only parsed episodes through a catalog match (`_local_match`), so a local-only show's files had `season: null`.
The card then fell back to `group.files[0]`.

- `app/routers/library.py` `collection()`: for a series without a catalog title, each file's season and episodes
  come from its name (`watch.file_episodes`, the day-1 pack parser: `S01E03`, `1x03`, `Season 1/E03`). Every show's
  files are then sorted by `episode_order()`: regular episodes by season and number, then specials (season 0), then
  files whose name gives no episode, each by path. Catalog shows were in row order too, with the special first for
  Mr Halfway.
- `app/static/app.js` `libraryPlayFile(group)`: the show card's Play and the files sheet's main Play use the title
  sheet's rule (`primaryTarget`). It plays the episode last played (resumed), or the one after it once that one is
  finished, else the first episode. The episodes on disk stand in for the catalog's list. When no file names its
  episode, or the next one isn't on disk, the old fallback applies (`group.resume`, then the first file).
- `app/display.py` `describe()`: a show's file that the catalog doesn't know gets the subtitle "S1 · E3" (or
  "S1 · E3–4") and `season`/`episode` from its name. `title_id` stays null, so the player still offers no catalog
  next episode. A catalog match replaces this subtitle with its own, as before. `display.py` is outside this team's
  listed scope, but the player's heading comes only from it, so the change was small and made there.

Decision: the card follows the title sheet's rule for catalog shows too, not only local ones. Before, a catalog
show's card resumed the newest unfinished episode and otherwise played the first file. It offered S1 · E1 after the
viewer had finished S1 · E5. It now offers E6 when E6 is on disk, as the sheet does.

### F4: two episode counts on one sheet

Mr Halfway's header said "26 episodes in your library · nothing missing", and Availability said "27 episodes
ready". The header counted the summary's regular episodes. Availability counted every distinct file episode, which
included the special "The Visitor" (S00E02, listed under Specials).

- `app/routers/library.py` `summary()`: new `specials_ready`, the specials on disk. Specials still never count as
  episodes or as missing.
- `app/static/app.js`: `libraryEpisodes(avail)` gives `{ episodes, specials }`. It reads the full answer's summary
  once it's in, and before that the files' distinct episodes. `episodeCount()` says it as "26 episodes + 1 special".
  The sheet's header, its Availability line and the Library card's "… ready" all use them. They now read
  "26 episodes + 1 special in your library · nothing missing" and "26 episodes + 1 special ready".

### Validation (day 2)

- `tests/test_d2_episodes.py` (5 tests), `tests/d2_episodes.cjs` (6), `tests/d2_search.cjs` (6; F7). All fail on
  HEAD 4c2b8db and pass in the working tree (`scripts/sandbox/on-head.sh --after`). HEAD had no `specials_ready` or
  `libraryPlayFile`, listed E03 first, gave the subtitle "", and ranked "Julefrokosten" as a prefix match.
- Related suites: 200 passed in `test_d2_episodes`, `test_episodes_library`, `test_catalog_*`, `test_catalogs`,
  `test_display`, `test_library`, `test_library_pack_episode`, `test_releases` and `test_sources`. All 424 node tests
  pass. `ruff check app tests` is clean.
- Sandbox `epc` (`sandbox.sh up epc --checkout`, iPhone 13 viewport). Sandbox Show's card read "Play S1 E1". Its sheet
  listed S01E01, S01E02, S01E03, with Play on E01, and the player showed "Sandbox Show · S1 · E1" (media 78533).
  For Mr Halfway, 26 episodes and the special were added as hard links to a sandbox test video. The header then read
  "26 episodes + 1 special in your library · nothing missing", and Availability "26 episodes + 1 special ready".
- Shared assertion updated: `tests/test_library.py` (`summary()` now has `specials_ready: 0`).

### Limits (day 2)

- A local-only show has no next-episode card in the player. That needs the show's file list in the player
  (`openPlayer`'s `series`), which belongs to the player team.
- An episode the catalog lists but that isn't on disk is never offered by the card. It falls back to resuming or to
  the first file. The title sheet's Play offers Get & play for it instead.
- The files sheet still labels each row with the file's title ("Sandbox Show S01E01"), not "S1 · E1".

## Day 8: server: the next episode in `/display`, and two shows of one name (2026-11-22)

Server team, day 8 (`app/display.py` `episodes_after`, `app/routers/media.py` `display_info` and `_next_episode`,
`app/routers/library.py` `show_folder`, `overlapping`, `split_unmatched`).

**Why.** The web player found the next library file itself (`findLibraryNext`, day 7), and only for a show the catalog
doesn't know. The TV and phone apps had no way to find it. The library also grouped unmatched shows by name and year
alone (`collection`'s group key), so two different shows of one name and year became one card with every episode
twice.

**`next` in `GET /api/media/{id}/display`.** Every answer now carries `next`: `null`, or (an example)

```json
{"media_id": 412, "season": 1, "episode": 2, "last": 2, "title": "Kestrelyn", "subtitle": "S1 · E2 · Stay Very Still"}
```

- **Which file.** The show's library file after this one, in episode order: the lowest season, then the first
  episode, past this file's last episode (a multi-episode file "S01E01-E02" is followed by E03). A special
  (season 0) or a file whose name gives no episode is never next, and a special has no next.
- **The same show.**
  - A matched show: every library file the library page groups under that catalog title. That means files of this
    file's name and year, or of the catalog's own name, that resolve to the same title (`resolve_title`, the library
    page's lookups, cached). For example `Kestrelyn.S01E04.720p.HDTV.x264/…` is next after `Kestrelyn/Season 1/…E03…`.
    Episode numbers are read as the library page reads them (`_local_match`, `catalog_episodes`).
  - An unmatched show: the files of its name and year, numbered from their names (`file_episodes`). When two
    folders hold the same episode, only this file's own folder counts (the review: its own card, "Day 8 review fixes
    (server A)" below).
- **Not downloading.** A file still downloading is never next, as on the library page (`unfinished_local`, with a
  pack's finished episodes kept). qBittorrent gets `QBIT_WAIT_SECONDS` (0.5 s). Without it, nothing is known to be
  downloading.
- **`title` and `subtitle`** are what that file's own `/display` says, so the TV can show "Next: S1 · E2 · …" in the
  player's words.
- It is worked out on every call, not kept with `describe`'s 10-minute cache, so an episode that finished
  downloading mid-film is next at once.
- **Cost:** one read of the library's video rows, `file_identity` on each, and the library page's lookups for the
  few groups of this show's name.

**Two shows of one name (`split_unmatched`).** After the grouping and the catalog merge, an unmatched show's group
whose folders hold the same episode (`overlapping`) becomes one group per folder (`show_folder`: the file's folder, or
the one above a "Season N" folder). Any other group stays as it was. Folders that don't overlap, such as one season
pack per folder, stay one show, as the web player's day-7 review rule had it. That is why the folder goes in the key
only on overlap and not always. With the folder always in the key, `Pack Show S01 1080p/` and `Pack Show S02 1080p/`
would have been two cards.

**Validation.** `tests/test_d8_server.py` section 2 has 7 tests:
- Kestrelyn through the matched path (its title sheet opened first), with the next in another folder named
  differently. Mr Halfway, whose special is never next.
- An unmatched show across seasons and specials, and a multi-episode file.
- Two "Home Videos" in overlapping folders: two cards of two files, each with its own folder's next.
- Season packs in their own folders: one card, and S1E1's next is S2E1.
- An E02 still downloading: E01's next is E03.

All 7 fail on 3b37e3c (`on-head.sh`). `tests/test_display.py`, `test_d2_episodes.py`, `test_episodes_library.py`,
`test_library.py`, `test_library_pack_episode.py` and `test_catalog_library.py` pass.

**Limits.**
- The web player still uses its own `findLibraryNext` (inside `openPlayer`, the player team's). It can read `next`
  instead. That is proposed for the player team.
- Next is the library's next file, not the catalog's next episode. A gap (E02 missing) makes E03 next. The title
  sheet's Get & play is still how a missing episode is fetched.
- Files whose names give no episode number never take part. A show the catalog matches only through `_by_name` (a
  re-release year) finds its files of the same name and year, and of the catalog's own name.
- `display._cache` (per media id and path, 10 minutes) is process-wide. Tests that reuse ids must clear it:
  `tests/test_d8_server.py` does.

## Day 8 review fixes (server A): copies of a weekly episode, and `next`'s time limit (2026-11-22)

`app/routers/library.py` `_folder_episodes` (new), `overlapping`, `show_parts` (new), `split_unmatched`;
`app/display.py` `episodes_after`; `app/routers/media.py` `display_info`, `NEXT_WAIT_SECONDS`.

**1. A weekly show with one episode downloaded twice.** A weekly show arrives one release folder per episode
(`Show S01E01 720p WEB/`, `Show S01E02 720p WEB/`, …). With E01 downloaded twice (two releases), two folders held
E01, so `overlapping` was true and `split_unmatched` gave every folder its own card. `episodes_after` used only the
file's own folder, so `next` was None for every episode on the TV, Android and Roku. The reviewer's repro was E01 in
two releases plus E02 and E03: 4 cards of 1 file, where it was 1 card before day 8.

Now:
- **Only folders of two or more episodes count** in `overlapping` (`_folder_episodes`: the season and episode numbers
  each folder holds; a two-episode file counts as two). One-episode folders on the same episode are copies, and the
  group stays one show. Two folders that each hold a season, or part of one, and share an episode still split.
- **`show_parts`** says which part each file of a group that splits is in. A folder of two or more episodes is its
  own part. The one-episode folders beside them (weekly releases) are one part together, not one card each. A file
  whose name gives no episode goes with its folder. `split_unmatched` keys its groups by these parts.
  `episodes_after` uses the same parts, so the card and `next` always agree.
- The duplicate isn't hidden. The card lists both copies of E01, as before day 8. Next after either copy is E02.

**3. `next` has a time limit.** `display_info` waited for `_next_episode` with no overall limit. In a catalog outage
or a disk stall, its lookups could take about 28 s: the catalog's `detail` (8 s), `same_show`'s `resolve_title`
calls (10 s), and the next file's own `describe`. Every client waits for `/display` to show the heading and the
lock-screen title. Now `_next_episode` gets `NEXT_WAIT_SECONDS` (2.5 s) through `asyncio.wait_for`. After that,
`next` is None and a debug line says "next episode lookup took too long". The heading answers at once. The clients
already treat None as "no next on the NAS". The work is cancelled, not left running. A lookup `resolve_title`
finishes is kept in the settings table as before, and the next open asks again. No extra cache was added, so an
episode that finishes downloading mid-film is still next at once.

**Validation.** `tests/test_d8_review_a.py`, sections 1 and 3, has 4 tests:
- The repro (two copies of E01, E02, E03, one folder each): 1 card of 4 files. Before the fix it was 4 cards of 1.
  Either copy of E01 is followed by E02, E02 by E03, and E03 has none.
- Two whole-season folders of one name ("Mum", "Dad") still split, each with its own folder's next. The two
  one-episode folders beside them (E05, E06) form one card, and E05's next is E06. Before the fix that was 4 cards.
- The rule alone: copies, a season with a one-episode copy beside it, two overlapping two-episode folders, a
  two-episode file, and `show_parts`' answer.
- A `describe` of the next file that takes 5 s, with the limit at 0.3 s: `/display` answers in 0.33 s with its heading
  and `next: null`, and logs the debug line. Before the fix it took 5 s. Without the delay, `next` is unchanged.

All 4 fail on bfbbab2 (`on-head.sh --after`) and pass in the working tree. The production image (Python 3.12, `--ci`)
passes `test_d8_review_a.py` and `test_d8_server.py`: 44 passed and 1 skipped. Locally, `test_d8_server.py` (its
seven section-2 tests unchanged), `test_display.py`, `test_library.py`, `test_library_pack_episode.py`,
`test_episodes_library.py`, `test_d2_episodes.py` and `test_catalog_library.py` pass.

**Limits.**
- A weekly show and a different show of the same name and year, with one season folder, still merge. Only one folder
  holds two or more episodes, so nothing overlaps. Telling them apart needs the catalog.
- In a group that splits, all one-episode folders are one card, even when they belong to different shows of the name.
- When the limit cuts `next` off, the TV and phone apps get no "Next" for that open. The web player still finds the
  next file itself (`findLibraryNext`).

## Day 10: resuming a show (2026-11-22)

Show-resume team, day 10. Not deployed when written; production runs e07ca43.

### What the user team saw (U10-4, U10-8, the TV title page)

In the day-10 sandbox, Mr Halfway's season 1 files are 20 s long and season 2's are 3 minutes (`--media
dual-audio`). The viewer watched S1 E3 to the end (19:11 UTC), then S2 E2 and S2 E3 to the credits, then S2 E1 to
0:43 (19:17). After that:
- the TV title page offered "Play S1 · E1";
- the web sheet offered "Get & play S1 E4";
- Continue watching had no card for the show.

Neither resumed S2 E1. The cause was one rule. A point under 120 s was a "peek" whatever the runtime
(`CONTINUE_AFTER`, `RESUME_AFTER`), and 0:43 of a 3-minute episode is 24 % of it. So the web sheet went by the episode
played last before it, S1 E3 (finished), and offered S1 E4. The server listed nothing. The TV title page had no rule
of its own: it played the library's `resume` (empty for the same reason), else the first file.

Two more TV findings, at 1280×720:
- The "S1 · E1" in the teal Play button was grey (`--dim`) on teal.
- The focus started on the E1 card and the show's name was scrolled off the top. The user team clicked the show's
  card with the Magic Remote's pointer at (142, 559). The title page then drew its E1 card under the still pointer,
  the browser sent `mouseover`, and the app moved the focus there. Scrolling to the focused card hid the name.

U10-8: the "Playing on too many screens" card said "Your other screen (Chrome on Linux)" when the account's two other
screens were both Chrome on Linux.

### The rule (web and TV alike)

The show's main button goes by the episode played last (`played_at`), as round 5b decided:
- If that episode is part-watched, the button resumes it: "Resume S2 E1 · 0:43" on the web, "Resume S2 · E1 · from
  0:40" on the TV (the TV starts 3 s before the point, `CS.resumePoint`).
- If it was watched to the end, the button offers the aired episode after it: "Play S2 E4", or "Get & play S2 E4"
  when there's no copy.
- With nothing watched, or the whole show watched, it offers S1 E1.
- A peek, a part-watched episode hidden from Continue watching, and a special don't count.

The brief worded it as "the most recently watched unfinished episode, else the episode after the most recently
finished one". Read literally, an unfinished episode from any time would win over a later finished one. That brings
back round 5b's Larkspur problem (#2 above: "Resume S1 E2", an old peek, for someone in season 4). So "most recently
watched" applies to both cases. In the user team's case both readings give S2 E1.

**What changed:**
- **A short file counts from 10 % of its runtime** (`app/routers/playback.py` `CONTINUE_SHARE`, `continuing_at`).
  The threshold is now `min(120 s, 10 % of the runtime)`. From 20 minutes up nothing changes. Production has no file
  under 20 minutes today (58 playback rows, read-only), so the change doesn't touch the family's current rows. It does
  matter for short shows (cartoons of 11 minutes) and the sandbox. The same rule is in `app.js` `isResumable` (Resume
  labels, the episode list's "min left", `primaryTarget`) and in the TV's `core.js` `showTarget`. The library's
  `resume` uses `continuing_at`, so it follows.
- **Continue watching: one card per show, server side** (`continuing`). This was next step #1 of round 5b. A show's
  card is its episode played last, and only while that episode is unfinished. An episode left behind is dropped once
  a later episode of the show was played (finished or not), and so is the show's card when the latest episode was
  watched to the end. Before, every unfinished episode was listed. The web filtered its own row (`loadContinue`), but
  the TV, Android and Roku apps listed every episode. Hidden rows stay out, so hiding the card brings back the
  next-newest unfinished episode, as on the title sheet.
  - The finished rows are read only from the oldest listed row on (at most 500), and only for files that
    `file_identity` calls a series.
  - A show is told apart by its catalog `title_id`, else by its name.
  - A special, or a file without an episode number, is its own card, as a film is.
- **The web sheet's button says where it resumes** (`renderTitle` → `renderPrimary`): "Resume S2 E1 · 0:43"; the
  tooltip still says "Continue from 0:43". `primaryTarget` itself is unchanged.
- **The TV title page uses the same rule** (`apps/tv-web/www/js/core.js` `showTarget`; `app.js` `bestFile`,
  `screen("title")`'s `render` and `renderEpisodes`). It reads the library's `played_at`, `hidden`, `position` and
  `duration`, plus the catalog's episodes from `/api/library/series/{id}/episodes`. Without the catalog, the files on
  disk stand in for the list. The episode list opens on the season of Play's episode.
  - When that episode isn't on this NAS, the main button reads "Next: S2 · E4 · not downloaded". It plays nothing: a
    TV can't download. Pressing it, and the note under it, say "S2 · E4 isn't in your library yet. Download it from
    Clearstream on your phone or computer."
- **TV at 720p** (`apps/tv-web/www/css/tv.css`, `app.js` pointer handlers):
  - The button's sub-label is in the button's own dark ink (`#06221f`, weight 600). Focused (white), the focus
    colour still applies.
  - A page opened by `show()` follows the pointer again only once it has moved (`pointerHover`: a `mousemove` at
    other coordinates than the last `mousemove`/`mousedown`). The first focus is then the page's own: Play, with the
    name in view.
- **U10-8** (`app/routers/media.py` `screen_taken`, the function behind the card): when the account has more than one
  other live sign-in of the same name as the screen that took over (the asking screen not counted), the card adds what
  tells them apart:
  - the title it plays, if it still plays: "Your other screen (Chrome on Linux, playing Mr Halfway S2 · E1) took
    this screen's place at 19:16 …";
  - else when it signed in: "…, signed in 3 hours ago".

  Every lookup is restricted to this account, so no other account's details appear. The title comes from
  `display.describe`, already cached by that screen's own `/display` and limited to 1.5 s. A note over
  `transcode.TEXT_MAX` drops the addition first, then the name. The brief named `_replaced_note`. That function
  already tells namesakes apart ("started 16 s ago", day 6). The card's words come from `screen_taken`, so the change
  is there.

### Validation

- **Fails before, passes after** (the HEAD 8996f13 tree from `on-head.sh --keep`, then the working tree):
  - `tests/test_d10_resume.py`: 5/5 fail on HEAD, 5/5 pass.
  - `tests/d10_resume.cjs`: 3 of 4 fail on HEAD, 4/4 pass. The 4th is a guard: the next episode after a finished
    one, which HEAD already did.
  - `apps/tv-web/tests/resume10.test.js`: 8/8 fail on HEAD, 8/8 pass.

  The focus test compares labels, not elements: a failing `assert.equal` on two fake-DOM nodes prints both trees and
  ran for 15 minutes.
- **Python 3.12** (`pytest-ffmpeg51.sh --ci --image clearstream-nas:release-e07ca43`): `test_d10_resume.py`,
  `test_continue_threshold.py` and `test_d7_screens.py` give 18 passed.
- **Related, locally:** 75 passed in `test_continue_threshold`, `test_d7_screens`, `test_security_d8`,
  `test_catalog_library`, `test_library`, `test_episodes_library`, `test_d2_episodes`, `test_display`,
  `test_d6_server` and `test_d10_resume`.
- **node:** `d2_episodes` 6, `d2_playweb` 10, `d2_reviewfix` 6, `d3_sheet` 9, `next_episode` 16 and `mobile_player` 67
  all pass. In `episodes_web.cjs`, 10 of 11 pass. Its "every saved checkpoint goes through watchPoint" can't find
  `const writeCheckpoint = (force = false) => {` inside `openPlayer`, which another team is editing today; that is
  not this team's change. The TV tests `followup9` 13, `next8` 4, `next9` 2, `player` 14, `core` 24, `compat` 12
  (ES2016 parse) and `screens8` 6 all pass.
- **Sandbox** (`sandbox.sh up r10resume --checkout --media dual-audio`, headless Chrome). The user team's history
  was seeded through the API: S1 E3 20/20, S2 E2 and S2 E3 180/180, then S2 E1 43/180.
  - Home's Continue watching: "Mr Halfway S2 · E1 · Second Thoughts · 3 min left".
  - The web sheet's button: "Resume S2 E1 · 0:43".
  - The TV title page at 1280×720, opened both by a pointer click at the user team's point (142, 559) and by arrow
    keys and OK: "Resume S2 · E1 · from 0:40" (later runs a few seconds less, after each run's own playback).
  - The focus was on that button, the name's top was at 127 px (it had been off screen), and Season 2 was open.
  - The unfocused sub-label read `rgb(6, 34, 31)`. OK played S2 E1, "Mr Halfway S2 · E1 · Second Thoughts", from
    the point.

  The sandbox was taken down afterwards (containers, database copy, credentials and media removed).

### Limits

- The server card follows the finished episode only by dropping the show's card. It doesn't list the next episode
  (S2 E4) as "Up next" in Continue watching. That needs the catalog's episode order on the server.
- The TV can't fetch a missing next episode; it says how to get it.
- The 10 % share applies to films under 20 minutes too: a 10-minute short counts from 1:00.
- The TV title page's "7 episodes" counts files, specials included (the web says "6 episodes + 1 special"). This was
  not changed: it is outside this item.

### Next steps, ranked

1. "Up next" cards in Continue watching for a show whose latest episode was finished and whose next one is on disk.
   This means `continuing` reading the catalog order, as `primaryTarget` does.
2. The TV header's episode count, through `libraryEpisodes`' rule (episodes + specials).
3. Android's title screen: check it against the same rule (`apps/android`, apps team).

### Review fixes (day-10 review, P3)

**Up to 500 lookups per Continue watching** (finding 5). `continuing` described every finished episode it read (up
to 500) through `display.describe`. That cache is per file and lasts `CACHE_SECONDS` (600 s). So after a restart, or
every 10 minutes, one `GET /api/playback` could make up to 500 catalog lookups. Now `load` groups the finished
episodes by `file_identity`'s name and year, newest first, and `latest` describes one per show. `describe` finds
the title by name and year only, so the newest episode that names a show names it for every episode in the group.
A group that isn't a series after all stops at its first episode. Only a special, or a file without an episode
number (no show key), moves on to the group's next episode. Two groups that resolve to one catalog title still
merge, by `max`.

Tests: `tests/test_d10_review_server.py` section 5. The fixture has three shows (29 finished episodes, a special)
and a film. The cards (file, position, duration, display) equal what dc973e1 answered for the same history. The
describe calls go from 33 to 7: the 4 listed rows and 3 finished episodes. The test fails on dc973e1 on the count
only.

Limit: a group whose episodes `describe` would name differently takes its newest episode's answer. That happens
when a catalog lookup times out for some episodes only, or when per-file cache entries are from before a catalog
change.

## Day 16: the next episode in Continue watching (2026-11-24)

Owner P0 team, day 16. Not deployed when written; production runs 2214a85.

### What the owner reported

"when watching show let's say user finishes season two episode 3 but then the player is closed gracefully at the end
of episode and tab is exited then next episode at 0:00 is not added to watching or anything you must find the show in
library then find your season and remember episode extremely frustrating".

Two things in `app/routers/playback.py` `continuing` (GET /api/playback) caused it:
- Day 10's rule (U10-4, above) dropped a show whose episode watched last was watched to the end. The day-10 thinking
  was that the show's Play offers the next one. But that needs the viewer to find the show first.
- The finished-episodes query ran only when some unfinished point was listed. With nothing else in progress, nothing
  was known about finished episodes at all.

So after S2 E3 ended, no screen said where the viewer was.

### The rule

When the episode watched last in a show was watched to the end, and no later point of that show is listed, Continue
watching lists the show's **next episode**. The next episode is the one `/display`'s `next_status` names
(`media._next_episode`, docs/STREAMING.md "Day 14: server"). It is the catalog's next regular episode, or for a show
the catalog doesn't know, the library's next file. There is still one card per show.

| The next episode | GET /api/playback | GET /api/playback/next-up (new) |
| --- | --- | --- |
| On the NAS (`ready`), or downloading and this account may play it (`media_id` set; PT-13's rule, D16b-2) | A normal card for that file at 0:00, with `up_next` | — |
| Aired, not on the NAS (`missing`); not aired (`upcoming`); no air date (`unknown`); another account's download (`downloading`, no `media_id`) | — | An entry; catalog shows only |
| None (the show's last episode, or an unmatched show's last file) | — | — |

- **Position.** A card starts at 0:00. It keeps the file's own point if that point is in progress (S2 E4 left at 10:00
  before S2 E3 was watched again), or if it is at a download's edge (the day-14 rule).
- **Order.** `played_at` is the finish time, so the card sorts by when the episode before it ended.
- **Runtime.** `duration` is the file's own saved point if it has one, else its stored playback plan (never a probe),
  else the finished episode's runtime. It is never 0, so the "min left" and the bar on an older app make sense.
- **`up_next`** (additive) is `{season, episode, episode_title, state, progress, released, words, status_words}`.
  For example: `words` "Next: S2 E4 · Naranja", and `status_words` "Still downloading: 40% so far", "Not on your NAS
  yet", "Airs Mar 4, 2099", "Air date unknown", or "".
- **A next-up entry** is `{title, show, season, episode, episode_title, state, progress, released, words,
  status_words, after_media_id, played_at, display}`. `title` is the catalog title (the web opens its page).
  `after_media_id` is the episode that was watched to the end.
- **Limits on what is looked at.** Only finishes from the last `NEXT_UP_SECONDS` (60 days) count, for the newest
  `NEXT_UP_SHOWS` (12) shows. All the lookups together get `NEXT_WAIT_SECONDS` (2.5 s, as `/display`). Past that, the
  list is answered without these cards, as before day 16.
- **Not changed.** Specials and files with no episode number stay their own cards. Day 10's one card per show stays:
  a newer point of the show wins over its next episode. Day 14's download-edge rule stays: an edge point is no finish.

Why a separate `next-up` read: GET /api/playback is a JSON list, and every installed app parses each element as a card
with a `media` it plays. An entry without a file inside that list would break them. The web asks for both lists at
once. The server answers both from one lookup: `_watching` shares a read that is still running for the account. A
finished read is never reused, so a finished download or a save shows up at the next read. A read that started before
a save, hide or restore is not shared (`_forget`).

### Hide

- **A 0:00 card** (any app; the installed ones send DELETE for the card's file). `DELETE /api/playback/{id}` stores a
  hidden point at 0:00, stamped `updated_at` 0. That keeps the card away until the file is watched past 30 s (the save
  rule since day 1). Undo (`/restore`) brings it back. Because the stamp is 0, any save of the file is newer and lands.
  The point is stored only for a file the account may reach (`media.media_access`). The reason: under PT-13, a point
  opens a file that is still downloading to its account. For any other id, the answer is the same 204 and nothing
  changes.
- **A next-up entry.** The web sends DELETE for `after_media_id`, which hides the episode watched to the end. The
  show's next card is skipped while its latest finish is hidden. Watching that episode again un-hides it (the save
  rule).

### Screens

- **Web** (`app.js`). Home's `loadContinue` and the Library's shelf both use `continueCards`. A 0:00 card says "Next:
  S2 E4 · Title", with no bar and no "min left". Its aria label is "Play Larkspur, Next: S2 E4 · Title". A next-up entry
  is `nextUpCard`: pressing it opens the title page, whose Play offers Get & play S2 E4 (`primaryTarget` reads the
  same `next_status`). The Library's shelf adds next episodes after its own resume cards, skipping a show it already
  lists. `/api/playback/next-up` is in `HOME_READS`, so writes forget it. An older server without the route leaves
  the row as before.
- **TV web** (`apps/tv-web/www/js/app.js` `continueCard`). Same words, no bar.
- **Android.** `ContinueItem.upNext` (`api/Models.kt`). The caption is `HomeTab.continueCaption`, called from
  `Screens.kt`; the Home card caption lives in `Screens.kt`, not in `HomeTab.kt`.
- **Roku** (`source/Api.brs` `csContinueItems`). Same words.
- **Installed apps without these changes** already get a playable card for S2 E4 at 0:00. Its subtitle is "S2 E4 ·
  Title" (the file's `display`). The caption is "25 min left" (TV and Roku) or "25:00 left" (Android), from the
  finished episode's runtime, with an empty bar. They don't show next-up entries (missing or upcoming episodes) until
  day 17.

### Validation

- `tests/test_d16_upnext.py`: 11 tests, all passing; 10 fail on cb65dd4 (`scripts/sandbox/on-head.sh`). The 11th, the
  PT-13 Hide guard, passes before and after, as a guard should. Covered:
  - the owner's exact case: S2 E2 and S2 E3 watched to the end, the last save at 1499.5 of 1500, then GET
    /api/playback lists S2 E4 at 0 with "Next: S2 E4" (was `[]`);
  - one card per show, and the hand-off: S2 E4 played to 5:00 on another screen gives one card at 5:00;
  - an older point of the next episode is kept;
  - Hide, Undo, and watching again;
  - Kestrelyn E03 gives "missing" in next-up, then a ready card once E04 is indexed;
  - the show's last episode gives nothing;
  - an episode not aired yet: "Airs Mar 4, 2099";
  - a member: another account's download is a next-up entry, and their own copy is a card;
  - Hide on a file the member may not reach stores nothing;
  - two reads at once share one lookup.
- The same files on Python 3.12 in `clearstream-nas:release-2214a85` (`pytest-ffmpeg51.sh --ci`): 41 passed.
- Cost on production (read-only counts, 2026-11-23 22:24 UTC, load 1.5). The library has 111 video files. The
  per-show file scan `episodes_after` runs takes 0.3 ms. One account has finishes in the last 60 days (25 episodes);
  the others have none. So at most 12 shows are looked up, each one a sub-millisecond scan plus cached catalog
  reads.
- `tests/d16_upnext.cjs`: 7 tests, run on app.js's own code with a fake DOM; 6 fail on cb65dd4. They cover the card
  words, no bar, a press plays S2 E4 with its display, a next-up card opens the title page, order and dedupe, Hide's
  two ids, an older server, the hand-off guard (an ordinary card keeps its bar, "min left" and Resume), and the
  Library's dedupe.
- Apps: `apps/tv-web/tests/upnext16.test.js` (2 tests), Android `Day16UpNextTest` (2 tests, parse and caption), and
  Roku "continue next episode" (in `scripts/test.sh`, 210/210).
- Shared assertions updated, because they encoded "no card after a finish":
  - `test_d10_resume.py`: "watched to the end" now lists S2 E3;
  - `test_d10_review_server.py`: Long Show's S2 E12 at 0:00, and describe calls go from 7 to 9 (the one next episode,
    twice; the second is describe's cache);
  - `test_d14_followup_server.py`: E02 at 0:00 after E01's file is complete;
  - `test_d15_server.py`: E02 at its download's-edge point;
  - `tests/frontend_perf.cjs`: a `continueCards` stub.

### Limits

- The Library's own `resume` (library.py `resume_target`) still has nothing for a show after a finish. Only its shelf
  adds the next card, read from /api/playback. The title page's Play already offered the next episode.
- A next-up entry needs a catalog title. A show the catalog doesn't know has no missing or upcoming entry: its next
  file is either on the NAS (a card) or not known.
- A hidden 0:00 point on the next file keeps that card hidden until the file is watched past 30 s, even after the
  episode before it is watched again.
- The installed apps can't show next-up entries. Their 0:00 card's runtime is the finished episode's when the file has
  no stored plan.

### Next steps, ranked

1. Day 17, apps: show `/api/playback/next-up` entries on the TV, Android and Roku. Each opens the title page, whose
   Play gets the episode.
2. library.py `resume_target`: name the next episode too, so the "watching" filter and the title page agree with
   Home without a second read.
3. A device check of the owner's flow on the phone and laptop with production data: finish an episode, close, then
   open Home on the other screen.

### Day 16 review: Continue watching

An independent review of the P0 found three problems; all three are fixed and tested in
`tests/test_d16_review_upnext.py`.

1. **The event loop was blocked.** Each `GET /api/playback` (every app's Home) looked up the next episode of up to
   12 shows. Each lookup (`display.episodes_after`) loaded every video row and ran `file_identity` + `normalize` on
   each one, on the event loop: ~65 ms a show for 5,000 rows, so ~0.8 s a read. The semaphore didn't help (the work
   was CPU) and the 2.5 s wait couldn't interrupt it, so no HLS segment went to any screen in the meantime. On top of
   that, each read asked qBittorrent up to 13 times and the catalog twice per show.
   - `display.series_groups` loads and groups the library once, and the caller runs it in a thread.
     `episodes_after(..., groups=None)` groups in a thread itself when it isn't given groups, so `/display`'s
     `next_status` no longer groups on the loop either.
   - `playback._next_cards` groups once per read and asks qBittorrent once per read, both inside the 2.5 s wait. It
     passes `groups`, `torrents` and `title` to `media._next_episode` (new keyword-only arguments; each is asked as
     before when it isn't given). `_next_status` is unchanged.
   - `playback._torrents_once` is the shared ask. `_downloading` uses it too, so a read asks qBittorrent at most once.
   - Measured (local Python 3.10, load 3.9): with 40,000 extra episode rows and three next cards, the longest gap of
     a 10 ms heartbeat on the app's event loop was **23 ms**, and the read took 0.70 s. With the fix reverted it was
     **600 ms**, and the read took 2.6 s (load 5.8). One read with three shows: `_series_rows` ran 1 time instead of
     3, and qBittorrent was asked 1 time instead of 4.
   - No cache across reads. A key built from the row count and the newest id would miss a renamed file, and grouping
     in a thread costs ~65 ms per 5,000 rows, once per read.
2. **One failing lookup failed the whole list.** `_next_cards` caught only the timeout. A busy database while
   grouping, an error in one show's lookup, the files query, or `_runtime` (`media_roots[root_index]` after a root is
   removed) made the family's Home row a 500. Before day 16, none of these could. Now each show's lookup and each
   card is wrapped on its own: a failure leaves that show out and logs it at info level. A failed files query drops
   only the playable next cards. `_runtime` returns 0 on an error, so the card takes the finished episode's runtime.
   The timeout is now logged at info level as well.
3. **Hiding a next-episode card counted as a finish in the admin stats.** `dismiss` stores a point at 0 of 0, and
   `admin.py`'s `SUM(position >= duration * 0.95)` counted `0 >= 0` as finished. The query now requires
   `duration > 0`. The account details' Watching list also showed that point as a title watched, stamped 0 (1970); it
   now leaves out hidden points at 0 stamped 0. Other finished-checks on the server were checked and already guard
   `duration`: playback.py's `done` query, `edge` (`position < duration`), library.py 288/294, recommend.py
   (`position > 60`). The clients guard `duration > 0` as well (app.js, the TV's core.js, Android, Roku).

Tests: the 7 tests in `tests/test_d16_review_upnext.py`. With the fix reverted in a scratch copy, 6 of them fail; the
seventh, the family's path, passes both ways. That one is
`test_the_next_card_then_the_hand_off_still_resume_where_the_viewer_was`: S2 E3 is finished on one screen, S2 E4
shows at 0:00, is played to 5:00, and the other screen resumes at 5:00. The owner's scenario in
`test_d16_upnext.py` still passes unchanged.

Limits: per read, each show still asks `cached_titles` (in a thread) and `episodes_after` still looks up the catalog
title for itself. Both are cheap when cached (the entertainment client keeps details for a day). Each read still
groups the whole library once in a thread; a library of hundreds of thousands of rows would want a cache keyed by
the library's scan generation.

## Day 17: the Library's resume names the next episode (2026-11-24)

Server team, day 17. Not deployed when written; production runs 2e5d8ef.

### The problem

Day 16 made Continue watching list S2 E4 after S2 E3 was watched to the end. The Library's own `resume` for the show
(`GET /api/library`, `library.py` `resume_target`) still said nothing (day 16 "Limits"). That `resume` drives:
- the Library's "watching" filter (`status=watching` filters on it);
- the Library shelf's own cards (app.js `loadLibrary`; the next-episode cards came only from a second read of
  /api/playback);
- the installed Android app's title page (`DetailScreen.pick`: `item.resume` is the file Play opens) and the TV
  app's fallback (`bestFile`).

So after the owner's case (S2 E3 finished), Home said "Next: S2 E4" and the Library didn't list the show as watching.

### The rule

When `resume_target` finds no candidate for a show after a finish, the show resumes at the card Continue watching
lists for it. The Library doesn't work out the next episode itself.
- **One helper for both:** `playback.next_episode_points(state, username)` returns Continue watching's cards that
  carry `up_next`, keyed by the next file's id, as `{position, duration, up_next}`. It goes through `_watching`, so a
  read still running for the account is shared. The web asks /api/library and /api/playback at once, so normally one
  lookup answers both.
- **Same rules as Home, by construction:** Hide (a hidden next file, or a hidden finish), `NEXT_UP_SECONDS` (60 days),
  `NEXT_UP_SHOWS` (12), a download's edge, PT-13 (another account's download is never named), the show's last
  episode.
- **Same shape as before, plus `up_next`.** `resume` is still one of the show's `files` (or `downloading`) entries.
  Its `position` and `duration` are the card's (0:00, or the file's own in-progress point; the runtime is never 0),
  and `up_next` is the card's ("Next: S2 E4 · Title"). The web shelf's `continueCard` already reads `up_next`: no
  bar, no "min left", and the shelf's own dedupe by title id keeps one card per show. Android's
  `DetailScreen.pick` takes `resume` as the file Play opens; at position 0 its label should read "Play S2 E4" (read
  in the code, not run on a device today).
- **A next episode with no file for this account** (missing, not aired, another account's download): `resume` stays
  None, as before. Continue watching's `next-up` entry says where it is.
- **Asked only when needed.** Only for a show with no candidate and a library file finished within
  `NEXT_UP_SECONDS` (`finished_lately`), once per Library read. The Library waits at most `LIBRARY_NEXT_WAIT_SECONDS`
  (1 s). On a timeout or an error (a busy database), `resume` is None, as on day 16, and the line is logged at info
  level. The web draws the Library without waiting for the lookup anyway (`LIBRARY_NEXTS_MS`).

### Validation

- `tests/test_d17_server.py`, item 1: 7 tests. On dfb2c32 (`scripts/sandbox/on-head.sh`) 6 fail. The seventh, "a
  missing next episode names no file", is a guard and passes both ways.
  - The owner's case: S2 E2 and S2 E3 finished (the last save 0.5 s from the end), then the Library's `resume` is S2 E4
    at 0, "Next: S2 E4", runtime 1500. It is equal to Home's card, and the show is in `status=watching`. Before: None.
  - **The family's path (hand-off):** S2 E3 is finished on one screen. The Library offers S2 E4 at 0:00. S2 E4 is
    played to 5:00, and then both the Library and Home resume it at 5:00 (its own point, no `up_next`).
  - An older point of S2 E4 (10:00) is kept; Hide and Undo; the season's last episode gives None.
  - A failing lookup (`RuntimeError`) and a slow one (5 s against a 0.05 s wait) leave `resume` None and answer at
    once. A show in progress never asks.
- A shared assertion was updated: `tests/test_d15_server.py`
  `test_an_episode_at_the_download_s_edge_is_the_show_s_target` now expects the Library to agree with Home
  (`{E02: 1500}`). It encoded day 16's limit (`{}`).
- Related, passing (local Python 3.10): test_d16_upnext, test_d16_review_upnext, test_d10_resume, test_d15_server,
  test_d14_followup_server and test_d10_review_server, together with the other day-17 files: 160 passed. CI mode
  (`pytest-ffmpeg51.sh --ci --image clearstream-nas:release-2e5d8ef`, Python 3.12): test_d17_server,
  test_d17_security, test_d15_server, test_d16_security and test_d16_upnext, **68 passed**.

### Limits

- A Library read with a recent finish now waits for Continue watching's lookup (normally milliseconds, cached
  catalog; at most 1 s). Without the web's parallel /api/playback (Android, TV), it is a lookup of its own.
- `resume` names a next file only when it is one of the show's own Library entries. A next file the catalog grouped
  under another card isn't named; it still shows on Home.
- The installed TV app picks its Play target with `CS.showTarget` first, so `resume` changes only its fallback.

### Next steps, ranked

1. Apps: show `up_next.words` on the title page's Play ("Play S2 E4") from `resume`, without a second read.
2. Cache the grouped library by scan generation (day 16's review limit), now that two reads use it.

### Review fixes (server review-fix team, day 17)

- **The Library reuses a read that just finished** (review item 3). Every Library read with a finish in the last 60
  days used to wait (up to 1 s) for a whole Continue-watching rebuild, because `_watching` shared only a read still
  running. It now keeps each account's last finished result, with the `_forget` generation it started at.
  `next_episode_points` reuses that result for `WATCHING_REUSE_SECONDS` (8 s). A save, hide or restore bumps the
  generation, so the next read is answered afresh. `GET /api/playback` and `/next-up` are always answered afresh, as
  before (`test_d16_upnext`'s "a finished read is never reused" still holds).
  - Measured in `tests/test_d17_review_server.py`: one `GET /api/playback` and two Library reads build Continue
    watching **once** (was 3).
- **The resume's `played_at` is the finish** (review minor). The resume-to-next carried the next file's own
  `played_at`, often 0. It now carries the finish's time, as the Continue watching card does
  (`next_episode_points` gains `played_at`). The Library's newest-played order then agrees with Home.
- **During a qBittorrent stall** the Library's resume follows Continue watching's card. The card now survives a long
  stall for a member (docs/SECURITY.md "PT-57", review fixes), so the resume does too.
- The family path is covered by `test_a_ten_minute_stall_keeps_a_member_s_next_card_and_the_hand_off`. The member's
  Next card and the Library's resume appear 10 minutes into a stall (timeout and down). The phone then plays S2 E4 to
  5:00 during the stall, and the laptop resumes at 5:00 with one card.
- Limit: a Library read within 8 s of a Continue watching read can show a next episode up to 8 s old. A download
  finishing in that window shows at the next read.

## Day 17: finished at the credits (2026-11-24)

Web + finish-rule team, day 17 (user team U17-5, P2). Not deployed when written; production runs 2e5d8ef.

### The problem

The user team closed S2 E3 in the player's Up next card at 170.7 of 180.1 s (94.8 %). Home then said "Resume S2 E3 ·
1 min left" instead of "Next: S2 E4". The server counts a finish only past `FINISHED_AT` (95 %). The Up next card
(app.js `upNextFrom`) appears earlier:
- at the episode's closing credits, when they start 10 to 600 s before the end;
- otherwise in the last 20 s;
- only on episodes over 120 s.

The web player already saves the end once past known credits (`watchPoint`), but not in the 20-second case (the
user team's file had no credits found), and the installed apps don't do it at all. Production, read-only: credits
are found on 60 episodes, one of them starting before the 95 % line (5.6 % left). It's rare today, but such a close
brings the owner's day-16 P0 back.

### The rule (`playback.py` `_finish_point`, called by `save`)

A save of an episode at or after where the player offers the next one is stored just past the 95 % line
(`duration × FINISHED_AT + 0.01`, never past the end). "Where the player offers the next one" is the known credits
start (`credits.cached`, never a new detection), when it is usable by `upNextFrom`'s numbers (`CREDITS_MIN_LEFT` 10 s,
`CREDITS_MAX_LEFT` 600 s); otherwise the last `UP_NEXT_SECONDS` (20 s). It applies to episodes over
`UP_NEXT_MIN_RUNTIME` (120 s) only.
- **Why the stored point and not each reader.** Continue watching, `GET /api/playback/ID`, the Library's `resume`,
  `finished_lately`, `next-up`, and the web, TV, Android and Roku apps each apply the 95 % rule themselves. Moving the
  point makes all of them agree with no client change and no app update. The moved point is still inside the credits
  (at most 9.4 s on in the owner's case; never past the end).
- **95 % stays the fallback:** in each of these cases the point is stored as sent:
  - a point already past 95 %;
  - films;
  - files of 120 s or less;
  - credits that are implausible (too early, or too close to the end);
  - a save more than 600 s from the end;
  - an unknown file, or a busy cache.
- **Cost.** Only a save in an episode's last 600 s that is short of 95 % looks anything up. It reads the media row
  (`_resolve`, its stat cached for `RESOLVE_TTL`) and does one probe-cache read (memory first). It never reads the
  film.
- The stamp rule still holds. An older save (`observed_at`) changes nothing, so a late close from before a rewind
  doesn't bring the finish back.

### Validation

- `tests/test_d17_finish.py`: 6 tests. With `scripts/sandbox/on-head.sh`, 3 fail on HEAD (dfb2c32): the owner's flow,
  the 20-second card, and "at the credits". The 3 guards (the 95 % fallback, films and short files, an older save)
  pass both ways.
  - **The owner's flow and the hand-off:** S2 E3 closed at 170.7/180.1 with credits at 160 s. Continue watching is
    `[(S2 E4, "Next: S2 E4")]`; before, it was `[(S2 E3, None)]`. The stored point is between 171.095 and 171.115.
    S2 E4 is then played to 1:00 on another screen, and one card resumes at 60 s.
  - 10 s before 25-minute credits (1390/1500, 92.7 %) is still in progress. At the credits (1400), it is the next
    episode.
- Related, passing (local Python 3.10, rc 0, 64 tests): test_d17_finish, test_d16_upnext, test_d16_review_upnext,
  test_d17_server, test_d10_resume and test_d14_followup_server (the only other test using `FINISHED_AT`). CI mode
  (`pytest-ffmpeg51.sh --ci --image clearstream-nas:release-2e5d8ef`, Python 3.12): test_d17_finish, test_d16_upnext
  and test_d14_followup_server, **27 passed** (load 11.5).

### Limits

- A viewer who keeps watching the credits and moves to another screen resumes at most about 9 s later in them, at the
  moved point.
- Credits the server never detected count only in the fixed last 20 s. On a long episode that window is past 95 %
  anyway, so nothing changes there.
- The player's own 95 % checks (end card, `lastPlayed`) are unchanged. They read the moved point after the next fetch.

### Next steps, ranked

1. A sandbox re-run of the user team's a4 (close in the Up next card at 170.7 s), checking Home's card on the phone
   and laptop.
2. Let the installed apps send `watchPoint`'s end-at-credits themselves, so the point needs no move.

### Review fix: never finished before 85 % (server review-fix team, day 17)

The review found that the credits rule allowed credits up to 600 s before the end (`CREDITS_MAX_LEFT`). A 25-minute
episode with a long black run detected at 15:00 was therefore "finished" at 60 %. Its stored point was rewritten to
95 %, so the real one was lost, and Home moved on to the next episode.
- `_finish_point` now also requires the save to be at or past `FINISH_FLOOR` (85 %) of the runtime. Below that line
  the point is stored as sent, with no lookup at all.
- Every case in the day-17 tests sits above the line: the owner's 94.8 %, the 20-second card's 91.6 % and the
  25-minute credits at 93.3 %.
- Tests: `tests/test_d17_review_server.py` `test_early_credits_never_finish_an_episode_at_60_percent`. With credits at
  900/1500 s, a save at 905 s stays at 905 s (it used to become 1425) and Continue watching says Resume S2 E3. A save
  at 1290 s (86 %) is still a finish ("Next: S2 E4"). It fails without the floor. `test_d17_finish.py`: 6 passed,
  unchanged.
- Limit: the player's Up next card (app.js `upNextFrom`, player team) still appears at such early credits. A viewer
  who closes there now resumes at their real point rather than moving on. `upNextFrom` could take the same floor.

## Day 18: the Next card during a stall

Server team, day 18 (`app/routers/media.py` `_next_episode`, `_reachable_first`, `_hidden_from`'s signature;
`app/routers/playback.py` `_continue_watching`). Not deployed when written. Tests: `tests/test_d18_server.py`
items 2 and 3 (6). Item 1 (a CPU lower quality) is in docs/STREAMING.md "Day 18: server".

### 3. The member's own copy is the Next card's during a stall

**The problem.** With no answer from qBittorrent, `_next_episode` knows nothing is downloading (`torrents` is empty),
so the next episode's first copy by path became both `next` and `next_status.media_id`. When a show's next episode is
in two downloads (the administrator's pack, a member's own), the first by path may be the other account's. Continue
watching's PT-57 rule (`playback._next_cards`) then leaves the card out, because nothing says that copy is ready or
the member's. The member's own copy would have been fine, so "Next: S1 E4" went missing for the whole stall.

**The change.** `_reachable_first(state, username, after)`: when qBittorrent gave no list (or an empty one) and the
asker isn't the administrator, the copies of each episode are reordered so the ones the member reaches without
qBittorrent come first. Those are another library root's, one known finished (`_known_finished`), one cleared lately
(`_finished_kept`, the durable `media_finished`), or one inside the member's own download (`_own_download`). These are
the same four that `_next_cards` lets through during a stall. Within each group the order is still by path, and the
order of episodes is unchanged (`after` is sorted by season, first episode, path; the sort is stable). It reads the
database only when an episode has several copies, in a thread. A busy database keeps the order by path (logged).
- An empty list from a qBittorrent that answered means every file is finished, so any copy is fine; the order then
  only prefers such copies.
- With neither copy reachable, nothing changes: PT-57 still leaves the card out (test below).
- The title page's `next` (`/display`) uses the same function, so it names the same copy.

### 2. Continue watching asks qBittorrent once for its provisional points

`_hidden_from` takes `torrents`, qBittorrent's list a caller already has (None: its ask had no answer, which takes
the same stall branch as a failed ask here). Not given (`...`), it asks as before, with the same wait. Continue
watching's `unreachable()` now awaits the read's shared `torrents_of()` once (the same future `_downloading` and
`_next_cards` use) and passes it to every provisional point's check. Before, each provisional point asked again. With
two such points that was 2 asks, now 1, measured by counting `state.qbit.torrents` calls in the test. The answers are
the same. The list isn't asked at all when every provisional point is on a file `_hidden_from` answers without
qBittorrent (another root's, or one known finished). Otherwise a stall's wait (`QBIT_WAIT_SECONDS`) would be added to
a hand-off card's read that never waited before.

Coordination: the security team edits `_hidden_from`'s body today (PT-60, `_owning`). This change adds only the
parameter and the three lines at its first ask, before their code.

### Validation

- `tests/test_d18_server.py`:
  - `test_a_stall_keeps_the_next_card_on_the_member_s_own_copy`: S1 E3 finished, S1 E4 in the administrator's pack
    (first by path) and in the member's own download. Ten minutes into a stall the laptop's Continue watching lists
    "Next: S1 E4" on the member's copy, and `/display`'s `next` names it. It was `[]` on HEAD. **The hand-off:** the
    phone plays that E4 to 5:00 during the stall, and the laptop's card resumes at 5:00.
  - `test_a_stall_without_a_reachable_copy_still_lists_nothing`: PT-57 holds.
  - `test_reachable_first_orders_copies_only_within_one_episode`: reachable copies first per episode, by path within,
    episodes in order; with one copy each, nothing is read.
  - `test_hidden_from_uses_a_given_list_and_reads_none_as_the_stall`: a given list makes no ask, None adds the id to
    `unsure` (PT-57), not given asks.
  - `test_continue_watching_asks_qbittorrent_once_for_its_provisional_points`: 2 asks on HEAD, 1 now. The member's
    own point lists (the hand-off card), and another account's doesn't.
  - `test_a_provisional_point_on_a_known_finished_file_asks_nothing`: no ask, and the card lists.
  - CI mode (Python 3.12) with test_d17_review_server and test_d17_pt57: in docs/STREAMING.md "Day 18: server".
- Related and passing (Python 3.10): test_d17_review_server, test_d17_pt57, test_d16b_server, test_d16_upnext,
  test_d16_review_upnext, test_d17_finish, test_d2_handoff, test_d6_handoff, test_press_play, test_d14_server,
  test_episodes_library, test_d10_playback, test_transcode, test_gpu and test_vod: **203 passed, 1 skipped** (again
  after the known-finished guard, load 14–17).

### Limits

- During a stall the member's own copy is shown as "ready" (nothing says it is still coming), as a single copy was
  before. It opens for them (their own download), through the partial-file gate.
- `media._next_status`'s per-copy `_hidden_from` (when qBittorrent answered and several copies are downloading) still
  asks qBittorrent once per copy. It could pass its `torrents` now (one line, in a function this team didn't own today).
- `health._unreachable` makes the same per-row asks as `unreachable()` did (`app/routers/health.py`, not this team's).

## Day 20: Pick up here (2026-11-25)

The owner's first pick from the feature roadmap ([ROADMAP.md](ROADMAP.md) item 1, slice 1). It grows the one
experience the owner commended (PRODUCT.md P4: phone to laptop "not losing any time"): today the hand-off works, but
the next screen has to be told. Now it already knows. The owner chose the look per screen: "a looks better on laptop
and b looks better on tv".

### What each screen does

- **Laptop and desktop web (option A).** When another screen of this account saved the newest point in Continue
  watching between 30 seconds and 30 minutes ago, and the film isn't finished, Home opens with that film as the hero:
  "FROM YOUR IPHONE · 4 MIN AGO" (the review's words, below), the title (and the episode, for a show), a progress bar with "1:12:04 · 1 h 34 min
  left", **Continue here** and **Not now**.
  - Continue here is one press. It opens the player as a Continue watching card does (`openPlayer(media, button,
    null, {known})`): the player asks the server for the point, so a point saved anywhere meanwhile still wins
    (tests/d17_relaunch.cjs "a point saved on the laptop meanwhile wins").
  - Not now brings the normal hero back (the picks' hero, else one from the library). That film isn't offered again
    for the same sitting: until a point saved more than 30 minutes after the dismissed one. It is kept per account in
    `localStorage` (`clearstream.pickup-not-now`: the account, the media id and the point's time) and forgotten at
    sign-out (`forgetHomeSnapshot`).
  - The minutes count on while Home stays open, and past 30 minutes the normal hero comes back by itself.
- **TV web app (option B).** No banner. The film is the first Continue watching card, focused, with a "From your
  iPhone · 4 min ago" badge (aqua) and "1:12:04 · OK continues here" under its name. OK plays it as any Continue
  card does (the TV's player asks the server for the point). The focus is taken only once per pick-up, and never from
  a card the viewer is already on. The badge's minutes count on; past 30 minutes it is an ordinary card again.
- **Phone and tablet web: quiet (my choice).** No pick-up hero below 768 px wide or on a touch-only screen
  (`PICKUP_SCREENS`, `(min-width: 768px) and (hover: hover)`). The feature team's mockups drew only the laptop and TV
  for slice 1 (the phone's own mockups are slice 2, "Play on…"). On a phone, Continue watching is the first row under
  the hero anyway, and the iPhone app's Home snapshot must never draw a pick-up the server hasn't confirmed.

The pick-up is shown only when it is true:
- it comes from the server's answer, never from a remembered snapshot;
- it is never this screen's own point (`here`);
- this screen hasn't played anything since: only the newest point counts, so if the laptop played something after
  the phone did, the laptop is the fresher screen and nothing is offered;
- never for a finished film (95 %), a 0:00 point, or a show's next episode (`up_next`, nothing of it was played);
- never for a point older than 30 minutes, counted from the answer's own `ago` (a cached answer counts its age too).

### Server (app/routers/playback.py, app/db.py)

- `user_playback` gains two nullable columns: `saved_by`, the `sessions` rowid of the sign-in that saved the point
  (the devices list already uses that id; not a secret), and `saved_from`, that sign-in's name at the time ("Clearstream
  app on iPhone", "Chrome on Windows", "Clearstream TV (tizen)"). **Additive** (`_COLUMNS`): old points keep both
  NULL and offer no pick-up. `save()` fills them in the same single statement as the point (an `INSERT … SELECT` with
  a `LEFT JOIN sessions`), so a save still writes once or not at all (the 503 rule of day 10). An older save that
  loses to a newer point changes neither.
- `GET /api/playback` items carry `saved_from: {screen, here, ago}` (additive; None for a point from before day 20
  and for a next-episode card): `screen` in the family's words (`screen_name`: "iPhone", "Windows PC", "Samsung TV",
  "LG TV", "Android TV", "Android device", "Mac", "Chromebook"; "" when the sign-in's name says no more than "a browser",
  shown as "another screen"); `here`, whether the asking sign-in saved it itself; `ago`, the seconds since the point
  was saved, when the answer was made.
- `here` is answered per sign-in after the shared read (`_watching` shares one read between the account's sign-ins,
  so `_for_signin` copies the cards, never changes them): one indexed read of the asking sign-in's rowid, only when a
  card has a saving sign-in. A busy database, a request without a session digest or a sign-in not found answers
  `here: true`, so nothing is offered that may not be true. The saving sign-in's own id never leaves the server.
- No new background work, no new route, nothing about the player changes.

Why a sign-in id and not a device id: a browser has no stable device identity we may read, and the sign-in already is
what the family's devices list shows. A rowid can come back after the newest session is deleted; that makes a new
sign-in see an old point as its own, which only hides a pick-up (never a false one).

### Web (app/static/app.js, styles.css)

- `loadHome` calls `pickUp(current)` with Continue watching's read (`cachedApi("/api/playback")` shares the one
  request). `pickupFrom` decides, `renderPickup` draws the hero (`.hero.is-pickup`), `pickupGone` brings the normal
  hero back. `loadHome` and `featureFromLibrary` never draw the picks' hero over a pick-up; a pick-up that comes after
  the picks' hero replaces it.
- Styles: `#home-hero.is-pickup .pickup-where` (`--brand-aqua`), `.pickup-progress`, `.pickup-bar` (the brand
  gradient). No periwinkle; the accent team's token move applies to it as to the rest.
- Nothing new is loaded (no new static file, so the service worker's versioned asset list is unchanged), and nothing
  of the pick-up goes into the iPhone app's Home snapshot.

### TV web (apps/tv-web/www/js)

- `core.js` `pickupOf(rows, answeredAt)` and `pickupWords(pick, now)` (pure, ES2016), `PICKUP_MAX_MS`.
- `app.js`: Home's `load` notes when `/api/playback` answered; `render` picks the first card, `continueCard(row,
  pick)` draws it through `pickupCard` (badge, caption, aria-label "Continue Dune: Part Two here. From your iPhone ·
  4 min ago"), focuses it once and updates the badge every 30 s. `tv.css`: `.card .badge.pickup` in `--aqua`.

### Validation

- **Sandbox, two screens of one account** (`sandbox.sh up pu20 --checkout --db fresh`; headless Chrome, the phone
  as an iPhone context signed in as the app, the laptop as a Windows Chrome context, a third context as a webOS TV;
  load 3.1 at every run):

  | Run | Point saved on the phone | Home opened → pick-up hero | Continue here → playing | Played from |
  |---|---|---|---|---|
  | 1 | 0:30 | 79 ms | 116 ms | 30.0 s |
  | 2 | 0:31 | 113 ms | 86 ms | 31.0 s |
  | 3 | 0:32 | 98 ms | 91 ms | 32.0 s |

  The times are in-page (`performance.now()` from navigation start to the `is-pickup` class; from the press to the
  video's first `playing` event). The phone's own Home showed no pick-up; the TV's first card was focused with "From
  your iPhone · just now". (A 60 s direct-play file on a local sandbox: the press-to-playing time is the hand-off's
  own cost, not a remote stream's start.)
- **Tests:**
  - `tests/test_d20_pickup.py` (6): the screen names; the phone's point offered to the laptop and not to the phone,
    then the other way round after the laptop plays on, and an older save changing neither; a pre-day-20 point and a
    signed-out saving sign-in; a busy database, no digest and an unknown sign-in answering `here`, the shared card
    unchanged; the columns added to a day-19 database with its point kept. 6 passed on Python 3.10, and 6 passed in
    the production image (`pytest-ffmpeg51.sh --ci --image clearstream-nas:release-0cac6cc`).
  - `tests/d20_pickup.cjs` (9): the hero's words, progress and buttons; Continue here as one press with only
    `{known}` (the server's point); every "only when it's true" rule; "another screen", "just now" and the counting
    minutes; a show's episode line; Not now, per account and per sitting, and its sign-out forget; phones quiet; the
    real `loadHome` in both orders (pick-up first, picks first); the brand tokens.
  - `apps/tv-web/tests/pickup20.test.js` (6): the badge, caption, aria-label and focus; OK starting at the server's
    point (`start=` from `/api/playback/ID`, less the TV's usual 3 s); the rules; the counting badge and its end;
    the focus never taken from a card the viewer is on; the CSS.
  - Kept green (the family's path): `tests/d17_relaunch.cjs`, `d2_handoff.cjs`, `next_episode.cjs`, `d16_upnext.cjs`,
    `episodes_web.cjs`, `d20_title_hero.cjs` with d20_pickup: 75 passed; TV web `npm test`: 274 passed; Python
    test_d20_pickup, test_d10_resume, test_d17_server, test_d16_review_upnext, test_d17_pt57, test_d14_followup_server,
    test_d17_finish, test_d12_server, test_no_invisible_chars, test_performance, test_sandbox_d8, test_d18_security
    (Get & play from a search result), test_d2_handoff, test_accounts: 139 passed.

### Limits and next

- Screen names come from the sign-in's name, so they are approximate: a Windows tablet is a "Windows PC", any
  Android phone or tablet an "Android device", Roku (it signs in with a browser-like name) "another screen". Renaming
  a screen is later work.
- A shared living-room TV: answered and built. The owner chose "Who's watching?" (ROADMAP.md "Lead decisions";
  PLAY-NOW.md "Day 20: Who's watching?"): the TV's "From your iPhone" badge shows only once a person has picked
  themselves and is still using the TV (`who.here`); after 30 minutes unused the next key, click or wheel asks again.
- ~~The TV's badge had no 30-second quiet bound.~~ Fixed the same day by the lead: `CS.pickupOf` offers nothing for
  a point saved under `PICKUP_QUIET_MS` (30 s) ago, so a TV opened while the phone still plays shows no badge
  (`pickup20.test.js`). Unlike the web, the TV doesn't ask again 30 s later; its Home refresh picks it up.
- The pick-up needs a save from day 20's server: the first point after the deploy. Older apps saving points (the
  installed Android app, Roku) still record their sign-in, since the server reads it, not the app.
- Android TV, Roku and the Windows app's native shells don't show the TV badge yet (the Windows app is the web page,
  so it shows option A). Slice 2, "Play on…", is the next step.
- Not now lives in this browser only: dismissing on the laptop's browser doesn't dismiss it in the Windows app.

### Review fixes (day 20, team "TV and pick-up")

An independent review of the slice found three things that weren't true or weren't enforced. Each has a test that
fails on the code before and passes after.

1. **"Playing on your iPhone" was present tense for a point paused or left up to 30 minutes ago** (app.js
   `renderPickup`). The hero now says **"From your iPhone · 4 min ago"** ("From another screen" when the name says
   nothing): the TV badge's words, true whether the phone paused, stopped or was locked. Decided against "Paused on
   your iPhone": the server can't tell a pause from a stop or a phone put away (PRODUCT.md P3, "true words or no words").
2. **ROADMAP item 1's "never while that screen is still playing" wasn't enforced.** With the phone playing, the laptop
   offered Continue here, and both screens then played and saved. Now `pickupFrom` offers nothing for a point saved
   less than `PICKUP_QUIET_MS` (30 s) ago. A playing screen saves its point every 5 s (web, iPhone), 10 s (Android,
   Roku) or 15 s (TV web), so 30 s is two saves of the slowest: a point that has been still that long was paused or
   left. So that the core path still works when the phone is paused just before the laptop opens, `pickupLater`
   asks the server again once the point could have been still for 30 s (a fresh answer: the cached one is dropped,
   never just counted older), and keeps asking while that screen keeps saving. The 30 s must be in the server's own
   answer (`saved_from.ago`): Home opened again within the read's 60 s cache never turns an answer that saw the point
   moving into a pick-up; it asks afresh at once. It asks only while this Home is the page
   and the tab is in sight; never on phones, for this screen's own point, or for what could never be a pick-up.
   Cost: one `GET /api/playback` per ~30 s while a laptop sits on Home beside a phone that plays.
3. **`here` was per sign-in, not per screen** (playback.py `_for_signin`). Signing out and in again on the same
   laptop, or "Add a person" as oneself on the TV, made a new sign-in, and the screen was offered its own film as
   another screen's. Now a point saved by a sign-in with the asking one's own name ("Chrome on Windows", "Clearstream
   TV (tizen)") is `here` too. `_saved` keeps the saving sign-in's name for that comparison; it never leaves the
   server (the answer is still `{screen, here, ago}`). Two screens with one name (two Windows laptops in Chrome) offer
   each other nothing: a missed pick-up, never a false one.

Also on the TV: the Magic Remote's click, press and wheel now count as use and ask Who's watching? when it is due
(PLAY-NOW.md "Day 20: Who's watching?", review fix).

Tests: `tests/d20_pickup.cjs` 10 (new: "never while that screen may still be playing"; 5 failed before: the words and
the 5-second point offered), `tests/test_d20_pickup.py` 8 (new: a new sign-in of the same screen, and the same screen
name by unit; both failed before), 8 passed in the production image (`pytest-ffmpeg51.sh --ci --image
clearstream-nas:release-0cac6cc`).

## Day 24: credits on 10-bit and dark endings (owner's P0, 2026-11-26)

**The report (08:10 UTC):** "the auto credits detection isn't working on the next episode toast on the show Mr
Halfway on season one episode one and two so far." Production's cache said `{"start": null}` for all 26 Mr Halfway
episodes (the AMZN 1080p 10-bit HEVC season pack), so the card came only in the last 20 s.

### Why it failed (read-only on production)

- **Not the 10-bit luma.** `scale=…:out_range=full,format=gray` maps the 10-bit limited-range black to 0 (credits
  cards measured black 0.98–0.99, min 0), as on the 8-bit files.
- **The credits aren't black to the end.** Each episode's credits open with 6–22 s of white lettering on black
  ("Directed by", "Produced by", "Written & Created by"), then run ~40 s over dim coloured stills (rain and bokeh:
  black 0.05–0.14, dim 0.4–0.5 at 64×36), then ~12 s of company logos. The rule (a black run lasting to within 20 s
  of the end) never matched: up to 50 s of non-black follows the black.
- **Sparse keyframes.** These x265 files have a keyframe every ~10.4 s (keyint 250 at 23.976 fps) wherever the
  picture doesn't cut. Keyframe-only sampling repeats one stale frame for 10 s, and in S1 E2 no keyframe at all
  falls on its 6 s of black cards (1433–1438 s): the keyframe at 1438.6 s is already the bokeh fading in.

Where the credits really start, by eye from single frames saved to /dev/shm: S1 E1 1505 s ("Directed by Nash
Edgerton" on black; story at 1500 s), S1 E2 ~1433 s ("Produced by" on black at 1436 s), all 56–72 s before the end.

### The change (`app/credits.py`)

1. **The keyframe pass is unchanged** (`find_start` over the last 420 s). When it finds credits, that's the answer and
   nothing else is read, so the 62 files found today keep their starts exactly.
2. **When it finds nothing, a dense pass** decodes the last `DENSE` = 100 s with `-skip_frame noref -skip_loop_filter
   all`, one sample a second (`_args(…, dense=True)`). That's every reference frame, not only keyframes: 7–12 s
   wall per 1080p HEVC episode under nice/ionice, 28 s for a 2160p one. Its samples go through `find_start` again,
   then through `find_card`.
3. **`find_card`, the opening card:** the last run of credits frames (`is_credits_frame`, unchanged) at least
   `CARD_RUN` = 5 s long, with lettering in it (`has_text`: a pixel ≥ `TEXT` = 48; cards measured 68–89, a fade to
   black 0–2), starting between `END_LOGO` (20 s) and `CARD_LEFT` = 90 s before the end.
4. **`VERSION` = 2, lazily.** `cached` still accepts a start found by version 1 (`KEEP_FOUND`): step 1 gives the same
   answer, so it isn't read again. A version-1 "none" is unknown, so it's detected again **on play** (the player's
   `/credits` ask, after the first minute). The background pass (`warmup.credits_library`) now skips any file that any
   version has answered (`credits.looked_at`), so the bump never sweeps the film drive: only the 30 old "none" files
   can be read again, one each time someone plays it. Someone already watching gets the new answer from the next
   player that asks (the next episode, or a reopen); a player open since before the deploy keeps its first answer.

### The fallback: an offer at the measured typical length

The owner's hunch: "modern shows try to limit each episode's credits to about a minute". Measured on production's
cache (2026-11-26), `duration − start` over the 62 rows with a start:

| | Files | Median | IQR | p10–p90 | Range |
| --- | --- | --- | --- | --- | --- |
| TV episodes | 62 | 78 s | 72–90 s | 68–100 s | 30–172 s |
| Films | 0 | — | — | — | — |

No film has a found start (the one film row, Night of the Living Dead, is "none"). Only 3 % of found credits are
60 s or shorter: "about a minute" holds as a rough order, but most found credits run longer. By show: Larkspur 70–92 s
(36 files), Hallowmark 58–94 s (18), Kestrelyn 152–172 s (5), Quiet Verdict 100 s (2). Mr Halfway's, now found,
are 60–72 s.

When detection gives a verdict of no credits (not a failed read), `GET /api/media/{id}/credits` adds
`"guess": duration − GUESS` (`GUESS` = 78 s, the median; `credits.guess`, only for files over 156 s). The web player
(`upNextFrom(end, creditsAt, guess)`) then shows the Up next card there instead of in the last 20 s.

**How it differs from found credits:**
- The ring fills by the file's real end, and the next episode starts at the end, as the 20 s card always did. There
  is no 15 s countdown, so nothing moves on early.
- `watchPoint` and the server's finish rule (`playback._finish_point`) ignore the guess: a save inside it is the
  point as played, never "watched".
- A guess later than the last 20 s, or before the 85 % floor, isn't used.

It can sit over the last seconds of a scene: Mr Halfway's credits would have been 6–18 s after a 78 s guess. That
is why it's an offer only (PRODUCT.md P1, P3). Proposed as a ROADMAP "Lead decisions" row (2026-11-26).

### Measured: before and after, the same files (2026-11-26 ~03:15 server time, load 2–4)

The new `detect` run from the worktree with ffmpeg inside `clearstream-app` (read-only, `nice -n 19 ionice -c3`).

| Files | v1 (production) | v2 |
| --- | --- | --- |
| Mr Halfway S1 E1–E6 | none | 1505.5, 1432.5, 1487.4, 1344.4, 1348.0, 1376.9 s: 66, 64, 63, 65, 64, 63 s before the end |
| Mr Halfway S2 E1–E11 | none | 72, 61, 60, 68, 61, 61, 61, 61, 61, 61, 61 s before the end |
| Mr Halfway S3 E1–E9 | none | 61, 61, 61, 61, 61, 61, 61, 61, 64 s before the end |
| GoT S01E01 2160p | none | 3630.1 s (72 s before the end; by eye: story at 3628 s, black at 3631 s, "Guest Starring" at 3640 s) |
| Hallowmark S02E03, Larkspur S01E03 (AMZN 10-bit), Night of the Living Dead | none | none (guess offered) |
| 12 found files: Larkspur S01E03, S02E01, S03E07, S04E08, S01E02 720p, S01E04 AMZN; Hallowmark S01E01, S01E05, S02E10; Kestrelyn E01; Quiet Verdict S01E01; Mr Halfway S00E01 | found | identical (Δ 0.0 s), keyframe pass only, 0.7–4.8 s |

By eye: S1 E1 1505.5 s against 1505 s; S1 E2 1432.5 s against the black cards from 1433 s.

### Tests

- `tests/test_credits.py`, 7 new, all failing before:
  - synthetic Mr-Halfway frames (card, fade, stills) for `find_card`;
  - the dense pass only after an empty keyframe pass;
  - the dense sampler's arguments;
  - a real 10-bit x265 clip with keyframes 25 s apart and a 6 s card, found within 1 s;
  - a version-1 start kept and a version-1 none detected again on ask;
  - `guess` only with a verdict;
  - the background pass leaving older answers to play.
- `tests/d24_credits.cjs`, 3, the real `openPlayer`. The guess card shows at 78 s, fills to 50 % halfway and moves on
  only at `ended` (this one failed before); found credits keep the 15 s countdown; no verdict keeps the last 20 s.
- `tests/next_episode.cjs`, +3 for `upNextFrom` with a guess.

Family promises: "nothing ends early unless true" is covered by `d24_credits.cjs` ("an offer only: nothing moved on
before the file ended"), and a saved position is never lost by the watch-point rule's unchanged tests
(`tests/d18_player.cjs` U3, `tests/test_d17_finish.py`).

### Limits and next

- The TV apps (Android `EndCard.kt`, Roku, TV web `core.js`) ignore `guess` (an additive field) and keep the last
  20 s when nothing is found. They do get the new starts.
- The dense pass reads the last 100 s of a no-credits file once (a few hundred MB at most). It runs one file at a time
  (`_slots`) and only on play.
- A text card on black of 5 s or more, in the last 90 s, in a show whose credits roll over the picture would be taken
  for the credits (a false start with the visible, cancellable 15 s countdown). None of the 92 files did this.
- Larkspur S01E03 (AMZN 10-bit) and Hallowmark S02E03 still have no found start (CREDITS.md "Measured"); they get the
  guess.
