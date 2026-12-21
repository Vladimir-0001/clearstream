# Get & play

## Full startup cache · December 16

For an unfinished download, Play waits for the selected file's full startup buffer. The usual
target is 24 MiB of contiguous verified pieces from the file's first byte. A larger known first
segment raises the target. A shorter file needs its entire contents. The container's opening
index must also be available, even if it is at the other end of the file. A preallocated file
with an empty header cannot start. This rule also applies to an episode inside a season pack,
where the first file byte can fall in the middle of a piece.

The same rule applies to Get & play availability, pack selection and playback-info, including
prefetch. Each passes `full_cache=True`. A probe, a warm copy or a burst of speed cannot
reduce this target. The adaptive estimate described in older sections remains available for
engine experiments. A complete local file does not enter this wait.

The opening engine gets the full request in the first focused poll. It can still schedule
small batches internally. FFprobe starts in parallel when the header is present and the
player can reuse that work. Waiting for a bitrate and rechecking the same piece map would
delay the request without changing the target. Pre-press bandwidth limits stay unchanged.
`stream.opening` counts the target and outlying index ranges, with 100 reserved for ready.
Discovery of additional required bytes can increase the denominator.

### Measurement and checks

For the download stage use `asked_s` on the **ready** outcome of `get and play stages`.
This runs from the server recording the add or join to observing readiness. It excludes
search before the add and player work afterwards. Inspect `head_s`, `index_s`, `gap_s` and
`need_bytes` for individual copies. A partner win records its own outcome on the original
press, so the original copy's head need not have arrived. For end-to-end comparisons keep
press-to-cache-ready, first picture and subsequent stalls separate. A 24 MiB buffer cannot
guarantee uninterrupted playback if the network falls behind.

Offline replay with a pending probe, an 8 MiB prefix, 1 MiB pieces and a simulated fast source
sent the first focus in 1010 ms on 62ac5aa4 and 4 ms with this change. After the probe, the old
answer at 8 MiB was ready. The new answer was 33%, then 95% at 23 MiB and ready at 24 MiB.
These are synthetic poll results. Filling the extra bytes can take longer than the former
3 or 8 MiB early start, especially on a slow source. No live download was used.

Run the focused cases from the app directory in Bash with the project test environment.

```bash
python -m pytest -q tests/test_{full_start_cache,d28_wait_share,playnow_pack_opening,d27_play_paths,d38_ts_library}.py
```

The two targeted runs passed 108 and 110 cases, including both backends, delayed probes,
offset packs, gaps, index ranges, longer first segments, EOF, the existing stream gate and
playback-info. Server release goes through CI, the merge desk and beta. No client update
or migration is required. Reverting the server change restores the previous thresholds.

## Purpose

"Get & play" lets a member press Play on a title that isn't on the NAS. The server finds a release, adds it to
qBittorrent, and the player starts while the file downloads. The local index answers first (Bitmagnet,
[LOCAL-INDEX.md](LOCAL-INDEX.md)), then the public sources.

Day 27: the owner approved a deadline-based "opening engine" for Get & play adds. Its design, its measurements
against qBittorrent and its service skeleton are in [OPENING-ENGINE.md](OPENING-ENGINE.md). The historical
rounds below describe the policies in effect at the time.

Round 3 changed three things:
- **Episodes from season packs.** An episode the local index only had inside a season pack used to wait for the
  public sources, often for nothing. Now the pack is offered for that episode. Only that episode's file is
  fetched, and that file is the one that streams.
- **What members receive.** Members' availability answers no longer carry release names, swarm numbers or
  other accounts' names. Info hashes appear only where the member already knows them or the UI needs them.
- **Outages.** A failed lookup was kept for 10 minutes, so "Try again" could not succeed even after the sources
  came back. Two related fixes: a crash in the lookup is now reported, and one unreadable download no longer
  fails the whole answer.

## How it works

The flow is in `app/static/app.js` (`pressPlay`):
1. **Find a release.** `GET /api/entertainment/releases/...`, from `ReleaseFinder.find` in `app/watch.py`.
   `playCandidates` tries the copies in the server's order (`play_rank`, "Day 27: the partner copy"), the Recommended
   choice first.
2. **Add it.** `POST /api/torrents/from-result` calls `add_result` in `app/routers/torrents.py`. The download is
   sequential, with first and last pieces first, and the add is recorded in `submissions`. A torrent that is
   already in qBittorrent is joined, not added again.
3. **Wait for it.** The page polls `GET /api/entertainment/availability/...` every 2 s, from `availability()` in
   `app/watch.py`. Each unfinished download has a `stream` once its opening is on disk (`ready`). Play then opens
   the player on that file.
4. **Replace slow copies.** A dead copy, or one with nothing arriving after 45 s, is replaced by the next candidate.
   A slow (under 400 KB/s at 45 s) or held copy that is still moving is kept, and one more starts alongside it; when
   both are slow, the third takes the slower one's place. At most 2 at once and 3 in all; a copy with data is kept
   paused, never deleted (PLAY-NOW.md "Stuck, queued and slow copies", "Day 27: the partner copy" below).

### One episode out of a season pack

**Offering the pack** (`Search._derivable`, `_pack_episode`, `_packs_fill`):
- An episode lookup asks the local index for the whole season (`t=tvsearch&imdbid=&season=N`). Bitmagnet returns
  that season's single episodes and its packs.
- A pack becomes a choice for the asked episode when all of these hold:
  - it came from the local index;
  - its name matches as exactly that one season (`kind == "season"`, `seasons == [N]`);
  - its magnet has a 40-hex info hash.
- These choices are added only while fewer than `LOCAL_ENOUGH` (3) usable single-episode copies are known. A single
  file needs no selection step, so singles stay the first pick when there are enough.
- They count towards the local answer being "enough". So an episode that only exists in packs settles from the
  local index, and the public sources no longer hold it up.
- What the choice looks like:
  - `kind: "episode"`, `episodes: [E]`;
  - `size_bytes` is the pack size divided by the number of episodes in the season;
  - `pack: {season, size_bytes}` carries the real size;
  - members read `member_label` "Full HD 1080p · Blu-ray · From the season 2 pack";
  - `torrent_url` is null, so the add always uses the marked magnet below.

**Carrying the episode through the add** (`mark_episode`, `marked_episode`):
- The choice's magnet ends in `&x.ep=S02E03`. BitTorrent clients ignore `x.` parameters.
- `add_result` records the magnet as the submission's `source`. So the audit row says which episode was wanted,
  for adds and for joins, without any change to `torrents.py`.
- The same link works for ready-ahead and Follow, which add through `add_result` too.

**Selecting the file** (`pack_pick`, `select_pack_files`, called from `availability()`):
- Submissions for the download since qBittorrent's `added_on` (minus 120 s) give `PackPick`:
  - the season and the episodes asked for;
  - per account, the episode it asked for last (its own Play wins over ready-ahead or Follow);
  - `created`: the first of those submissions was a marked add, so a Get & play created the download;
  - `whole`: an unmarked add or join asked for the whole pack.
- Once qBittorrent has the file list, each asked episode is matched to a file by name (`episode_file`). Then:
  - **created and not whole:** every other file goes to priority 0 (`torrents/filePrio`), and the asked files
    stay wanted. "First and last pieces first" is switched on if it is off. Sequential download then fetches
    only that file.
  - **someone else's pack:** a pack someone downloads whole is never cut down. The asked file is only made
    wanted, if it wasn't.
  - **created, then someone wants it whole:** every file is wanted again.
- Each selection is sent once per change (`state._pack_selections`). A manual change in qBittorrent stands until
  someone asks for another episode.

**Streaming it:**
- For the asking account, the row stands for that one episode: `season`, `seasons: [N]`, `episodes: [E]`.
- Its `stream` is that file's, from `file_stream`. Nothing ever streams the first unfinished file of the pack.
- A finished episode in a pack that is still fetching other episodes plays from disk.
- For other accounts, a pack someone wants whole stays the whole season, as before.

**When the episode is not in the pack:**
- Episode found nowhere in the file list → the row says `phase: "error"`, "This copy doesn't include this
  episode", with no stream.
- A pack this ask created is also paused, so it doesn't fetch a season nobody asked for.
- `pressPlay` already treats `error` as "cancel this copy and start the next one". The fallback needed no
  front-end change.

**Matching episode files** (`file_episodes`, `episode_file`, `_bare_episodes`):
- Names it reads:
  - `S02E03`, `s2e3`, `s03ep22`;
  - multi-episode files: `S02E03E04`, `S02E03-05`;
  - `2x03`, `2x03-2x04`;
  - fansub style: `S3 - 13`, `S2_[06]`;
  - library layout: `Season 2/E03 - Title.mkv`.
- Names it rejects: `x264`, `1920x1080`, opening songs (`S01OP02`), samples, and extras smaller than the sample
  size.
- Bare numbers (`[GRP] Title - 11.mkv`, `Title-09.mp4`, `02.Title.avi`) are trusted only pack-wide, and only when
  all three hold:
  - no file in the pack names a season;
  - each number belongs to exactly one file;
  - the numbers run from 1 (or 0) without a gap.
  Absolute numbering ("122 Yasak Elma.avi") and production codes ("The_Simpsons_2719") are refused.

**Not waiting for a poll** (`select_when_ready`):
- Ready-ahead and Follow add packs that nobody is polling.
- `select_when_ready(state, info_hash)` applies the selection as soon as the file list arrives, polling every
  second for up to 180 s.
- `start_selection(state, info_hash, link)` starts it for a marked link. It still has to be called from
  `add_result`; see "Remaining work".

### What a member's availability answer carries

The admin's answer is unchanged. For every other account, `member_view()` changes each download row:
- `name` is the catalog title and what the download holds, never the release name. For example "Inception
  (2010)", "Crown of Embers · S2 · E3" or "Crown of Embers · Season 2".
- `seeds` is 0.
- `added_by` is "you" or null, never another account's name.
- `hash` is the real info hash only in three cases:
  - the member already knows it: they passed it in `hashes`, or they added or joined it, which the submissions
    record;
  - it is fetched ahead (`ahead`): Play resumes it through `POST /api/torrents/{hash}/resume`;
  - it is paused: Play resumes that one by hash too.
- In every other case `hash` is the same opaque 24-character id the Downloads page uses (`opaque_id`). The page
  uses `hash` only to compare rows and to resume, so nothing else in `app.js` changed.

Internal callers (Follow, ready-ahead, the episode inventory) get the same rows. They only use fields that are
kept: phase, season, episodes, and the hash of fetched-ahead rows.

### Failed lookups and errors

- `Search.failed()` is true when some source failed and nothing verified was found. Such a lookup is kept for
  `FAILED_CACHE_SECONDS` (20 s) instead of `CACHE_SECONDS` (600 s). Good answers are still kept for 10 minutes.
- An exception inside a lookup now adds the error "Clearstream: The search stopped unexpectedly". The page then
  says the sources aren't answering and offers Try again. Before, it said "None of your sources can supply this
  one".
- In `availability()`, an error other than a qBittorrent one while preparing one download's `stream` (a locked
  database, a file not on disk yet) is logged. That download gets no stream, and the answer is still 200. Before,
  the whole answer failed, and Play polls it every 2 s.

## Decisions

- **The episode rides in the magnet, not in a new API field.** `torrents.py` belongs to another team this round,
  and the audit row already stores the link. The marker also survives restarts, and it covers ready-ahead and
  Follow without changes there. Anyone can forge the marker, but it only affects a download that their own ask
  created. A pack someone else added is never cut down.
- **Packs fill in only while singles are thin.** A single-episode file starts without a selection step and never
  risks a missing file.
- **One row per download, standing for one episode per account.** The page's `downloadFor` matches a pack row to
  any episode of its season. So a row may only claim the episode its stream plays, or Play would start the wrong
  episode.
- **Member hashes: opaque except where Play must resume.** `/resume` takes a real info hash, and anyone may
  resume an unfinished download. Hiding those hashes would leave someone else's paused or fetched-ahead copy
  paused under the viewer.

## Validation

- **Tests:**
  - `tests/test_watch_pack_episode.py` (8): file-name forms, marked links, `pack_pick`, the pack offered without
    waiting, select-and-stream including a second episode from the same pack, the missing-episode fallback,
    joining someone's whole pack, `select_when_ready`;
  - `tests/test_watch_member_view.py` (2): no hash, release name or account name for members; kept hashes;
  - `tests/test_watch_retry.py` (3): failed lookup asked again, crash reported, one bad download.
  - Without the change, 4 of the pack tests fail, the member test fails, and the failed-lookup test fails.
- **Time to a playable episode** (episode only in a local pack, public source taking 8 s, polled the way the web
  app polls): 1.69 s with this change. Before it, the search ran for 16.06 s and still ended with no playable
  choice ("This episode only comes as part of a bigger pack").
- **File names from the local index:** 100 single-season packs read from production Bitmagnet (read-only;
  1,315 video files), checked against `episode_file`:
  - with only SxxEyy and NxNN names: 1,134 files (86%) matched, 84 packs fully;
  - with `ep`, fansub and bare-number forms: 1,222 files (93%) and 90 packs fully;
  - the rest are absolute numbering, production codes and extras (NCOP/NCED, outtakes), all correctly refused;
  - no file was matched to a season other than the pack's.
- **Not tested live:** no download was started (round rules). The `filePrio` and `toggleFirstLastPiecePrio`
  calls follow qBittorrent's Web API v2. That qBittorrent accepts a magnet with `x.ep` rests on libtorrent
  ignoring unknown magnet keys. The first live Get & play from a pack should be watched in qBittorrent: only one
  file should be ticked, with first/last pieces on.

## Limits

- **The wrong file for a few seconds.** Between qBittorrent getting the file list and the next availability poll
  (2 s while Play waits), sequential download fetches the pack's first file. Until `select_when_ready` is wired
  in, a pack added by ready-ahead or Follow downloads from episode 1 until someone opens the title.
- **Joins by ready-ahead and Follow aren't recorded.** Both skip `record_submission` when they join an existing
  download. A second episode they want out of a pack already present is then not selected.
- **A whole pack someone else is downloading** still streams its first unfinished file to anyone who didn't ask
  for an episode. This is older behaviour: `downloadFor` matches a pack row to any episode of its season.
- **Releases someone else is downloading.** A member's chooser no longer marks them "Downloading" (`releaseState`
  matched by hash or release name). Pressing Download joins them as before.
- **Paused and fetched-ahead rows** still carry the real hash for members (see Decisions). So do `local[]` and
  `stream.media`: their file paths (`rel_path`) are library file names, which the library API shows everyone.
- **The web app caches complete answers for 5 minutes** (`releaseChoices`), failed ones included. "Try again" in
  the same tab can still repeat an outage until then. The server side is fixed.

## Remaining work

1. Start the selection from `add_result` (`app/routers/torrents.py`) when a marked magnet is newly added: after
   each `add_magnet(...)` call, `watch.start_selection(state, magnet.info_hash, <the magnet>)`. It returns at once
   for ordinary links and runs `select_when_ready` in the background for marked ones.
2. In `follow._grab` and `readyahead` (`app/follow.py`, `app/readyahead.py`): record joins as kind `joined`, so a
   second episode from the same pack is selected.
3. In `app.js` `releaseChoices`: don't keep answers with `errors` in `responses`, so "Try again" asks again.
4. Accept the opaque id in `POST /api/torrents/{id}/resume` for unfinished downloads. Then paused and fetched-ahead
   rows can drop the real hash too.
5. Per-episode streams for whole packs (`stream.episodes`, and `downloadFor` checking it), so Play on episode 5 of
   someone's season download plays episode 5.

## Downloads (round 3, downloads team)

The downloads team then built "Remaining work" items 1, 2, 4 and 5 above. Details, decisions and tests are in
[DOWNLOADS.md](DOWNLOADS.md) "Round 3". This section says what has changed in the text above.

- **Item 1 (selection after the add): done, for ready-ahead and Follow.** `follow._grab` and `ReadyAhead._fill`
  call `torrents.select_files` after recording the add or join. It waits until qBittorrent lists the magnet, then
  calls `watch.start_selection`.
  - Play's own `from-result` adds don't start it. Their page polls every 2 s and already selects, and two
    selectors could flip "first and last pieces first" back off.
  - So the "Limits" item "a pack added by ready-ahead or Follow downloads from episode 1" no longer holds. The
    first file can still be fetched for up to about 1 s after the file list arrives.
- **Item 2 (record joins): done.** Joins are kind `joined` with `request_id` `follow` or `ready-ahead`.
  - A two-line hook in this file (`submissions_for` reads `request_id`; `pack_pick` treats that `request_id` as
    automatic) keeps such a join from taking the episode the account's own Play is waiting on.
  - The "Joins by ready-ahead and Follow aren't recorded" limit is gone.
- **Item 4 (opaque id in `/resume`): done.** `POST /api/torrents/{id}/resume` takes the opaque id, with the same
  rules. `member_view` keeps the real hash only for downloads the member knows.
  - So "What a member's availability answer carries" above is superseded for paused and fetched-ahead rows: they
    now carry the opaque id, as do the "Paused and fetched-ahead rows" limit and the "Member hashes" decision.
  - Follow, which read primed rows' hashes from a member's answer, maps them back through
    `ReadyAhead.ahead_states()`.
- **Item 5 (per-episode streams for whole packs): done.** `stream.episodes` comes from `partial.stream_option`,
  and `app.js` has `episodeView`, used by `downloadFor` and by `pressPlay`'s wait loop.
  - So the "A whole pack someone else is downloading" limit no longer holds. Play on an episode of such a pack plays
    that episode's file once its opening is there. A finished one plays at once.
- **Item 3 (`releaseChoices` keeping failed answers): done** in the web app. `keepReleases` in `app.js` no longer
  keeps an answer with `errors` (and drops one kept before), so "Try again" asks the server again. The "web app
  caches complete answers for 5 minutes" limit above holds only for answers without errors.

## Pre-deploy review fixes (round 3, review-fix team, 2026-11-21)

An independent review of the round-3 change set (`d9867a0..13bb3c9`) found these before deployment. Each has a
test that fails on 13bb3c9 and passes now.

- **A second episode out of a finished cut-down pack was never selected** (`availability`, `select_when_ready`).
  qBittorrent reports progress over wanted files only, so a pack Get & play cut down to episode 1 reads 100% once
  that file is done. `availability` only picked and selected below 100%, and `select_when_ready` stopped at 100%.
  Play on episode 2 then joined the pack and recorded the join, but nothing ticked episode 2's file, so Play waited
  for ever; ready-ahead's next-episode join had the same gap.
  - Now the pick is read whatever the progress, and the selection is sent whenever an ask has not been sent for
    this add yet (`pack_selected`). A finished pack whose asks were all sent is not asked for its file list on every
    poll (one `torrents/files` call per pack per process).
  - While qBittorrent still calls the pack finished, the row of the account whose episode was just turned on says
    `downloading` for that episode, never `ready`. Otherwise a finished pack's row is as before.
  - `select_when_ready` gives up only when the torrent is gone; a finished one with nothing asked of it is still
    done at once.
  - Tests: `test_a_second_episode_out_of_a_finished_cut_down_pack_is_selected`,
    `test_ready_ahead_join_of_a_finished_cut_down_pack_selects_its_episode` (`tests/test_watch_pack_episode.py`).
- **A pack removed and added again kept its old "already sent" mark** (`_selection`). The mark was the hash alone,
  so after Play cancelled a losing pack, a later Get & play of the same pack and episode sent nothing and
  qBittorrent fetched the whole season. The mark now includes qBittorrent's `added_on`, so each add of the
  download is selected afresh. (It is also keyed by the asked episodes rather than the file indexes, which a
  torrent's file list fixes, so it can be checked before the file list is read.) Test:
  `test_a_pack_removed_and_added_again_is_selected_again`.
- **Two selectors at once could switch "first and last pieces first" back off** (`select_pack_files`). Play's
  poll, ready-ahead and Follow may select the same pack at the same moment from the same torrent read, and
  qBittorrent only offers a toggle. Now one selector per download runs at a time (a per-hash `asyncio.Lock`, held
  across the file-list read, the check and the writes; writes clear the qBittorrent read cache, so the next one
  sees them), and the toggle is sent only when a fresh read still says it is off. Test:
  `test_two_selectors_at_once_switch_first_and_last_pieces_on_once`.
- **A client could pass for ready-ahead** (`app/middleware.py`). `pack_pick` treats a row whose `request_id` is
  `ready-ahead` or `follow` as automatic, and the middleware accepted a client's `X-Request-ID: ready-ahead`. The
  middleware now replaces the reserved ids (`SERVICE_REQUEST_IDS`, any case) with a fresh one. A distinct join
  `kind` would have been the other way, but every attribution, Downloads and cancel query tests
  `kind != 'joined'`, and existing audit rows already carry these request ids. Test:
  `test_a_clients_request_id_never_passes_for_ready_ahead_or_follow` (`tests/test_downloads_packs.py`).
- **Ready-ahead recorded its adds and joins on the event loop** (`ReadyAhead._fill`): the insert waits up to 20 s on
  a busy database. It now runs in `asyncio.to_thread`, as Follow's does. The test asserts it runs off the loop.
- **The TV app offered picture subtitles** (`apps/tv-web`). The server lists them with `unavailable` and no
  language (ids like `i3`). `CS.textSubtitles` drops them from the TV's subtitle list, and `CS.rememberedSubtitle`
  ignores a remembered `"i3"`-style choice. Test: `apps/tv-web/tests/core.test.js` "picture tracks are never
  offered".

Still open from the review: a finished episode in a pack that is fetching another episode leaves the library answer
while the pack downloads (`unfinished_local`) and plays through `stream.episodes` or the chosen file instead; this
is older behaviour. (Fixed in round 4, below.)

## Round 4 (get-and-play team, 2026-11-21)

Four changes, each with a test that fails before it and passes after. Not deployed yet.

### A finished pack episode stays in the library

**Problem.** Play on S02E01 out of a pack cut it down to that file. Once E01 was done, qBittorrent called the pack
100% (it counts wanted files only). Play on S02E02 then turned E02's file on, and the pack was unfinished again.
`unfinished_local` hides every library file inside an unfinished torrent, so E01 left the availability answer's
`local` list, and its resume point with it, until the whole pack was done.

**Change** (`app/watch.py`):
- `finished_files(state, torrents, paths)` reads the file list of each unfinished torrent that holds one of the
  answer's library files. It returns the files qBittorrent reports complete (`progress >= 1`).
- `unfinished_local(..., finished=...)` keeps those files. `availability()` passes them in.
- Only torrents that hold a candidate file are asked, through qBittorrent's shared one-second read cache. Play's
  stream lookup reads the same lists, so polls cost no extra requests in practice.
- A file still downloading stays hidden, as before. When the file list can't be read, the file stays hidden too.

**Test.** `test_a_finished_pack_episode_stays_in_the_library_while_the_pack_fetches_another`
(`tests/test_watch_pack_episode.py`): E01 is watched to 1200 s, then E02 is asked for and the pack goes back to 50%.
- E01 stays in `local` with `position == 1200`, and the episode inventory doesn't call it missing.
- E02, which is on disk and indexed, stays out of `local`, and the pack row streams E02.
- Without the change, `local` is empty.

**Not changed (done in round 5, see "Round 5" below).** The other callers of `unfinished_local` don't pass
`finished` yet: the quick library-only answer (`app/routers/entertainment.py` `library_answer`), the Library page
(`app/routers/library.py`), Follow's new episodes, health, warmup and trickplay. Those files belong to other teams. Until they pass it, the quick answer
leaves E01 out for the moment before the full answer arrives, and the Library page shows it only once the pack is
done. Each caller needs two lines: `done = await watch.finished_files(state, torrents, paths)`, then pass `done`.

### A settled answer ends "More versions may still appear"

**Problem.** Take an episode whose only local copy is a season pack. The pack is playable from the local answer,
but it counts as one viable copy, under `LOCAL_ENOUGH` (3), so the public sources top the answer up. The answer
stayed `complete: false` until they finished, and each public query may take up to `QUERY_TIMEOUT` (30 s). The
chooser showed its spinner and "More versions may still appear" for about 35 s. In the sandbox, with a public
source that never answers, it took 80 s, because each indexer gets two queries one after the other.

**Change:**
- **Server** (`Search.snapshot`): the answer gains `settled: true` once the local result is good enough to play.
  This is the existing `Search.settled` event: the local index found something viable, or the search ended.
- **Shorter public deadline** (`Search._top_up`, `_pack_covers`, `PACK_PUBLIC_SECONDS` = 12 s):
  - When a usable local season pack covers the asked episode, the public sources get 12 s in all. The sources
    still answering are then cancelled, so the answer completes, and is cached, sooner.
  - Each cancelled source gets a `queries` row with the error "Not waited for: a local season pack already has
    this episode", which only the admin's diagnostics show. It is not added to `errors`, so members don't read
    "some sources didn't answer", and it doesn't count towards `failed()`.
  - "More versions" (`more=true`), including a request made while the top-up runs, waits for every source as
    before. So do thin answers with no pack, because a public single-episode file needs no file selection.
- **Web** (`app/static/app.js`):
  - `chooserLive(data, more)` is false for a settled answer that has choices. `renderChoices` uses it, so there is
    no spinner, no "may still appear" and no `aria-busy`.
  - `loadChoices` keeps polling until `complete` and adds late versions in place. It re-renders only when
    `choicesShown` (the shown release keys, packs and error count) changes, so the list doesn't redraw under the
    viewer every 4 s. A quiet poll that fails keeps the settled list instead of showing an error.
  - When the viewer asked for "More versions", the spinner shows until the public sources are done.
  - `releaseChoices` (Play's lookup) is unchanged. It still returns early on a well-shared, quick-starting choice.

**Measured** (sandbox fixture: episode only in a local pack, public source never answering, polled like the web app):

| | First answer | Spinner ends | Answer complete |
|---|---|---|---|
| Before | 1.7 s (`complete: false`) | 80 s | 80.1 s |
| After | 1.6 s (`settled: true`) | 1.6 s | 12.5 s |

**Tests:**
- `tests/test_watch_settled.py` (2):
  - a pack-covered episode is settled at once and completes in under 5 s with the deadline at 2 s (the public
    source takes 8 s), with no member-visible error;
  - an answer with nothing local isn't settled;
  - "More versions" isn't cut off.
- `tests/watch_chooser.cjs` (3): `chooserLive`, `choicesShown`, and how `loadChoices` and `renderChoices` use them.

### Namesake verdicts are kept for a day

**Problem.** `ReleaseFinder._ambiguous` searches the catalog and reads every same-name title's details. That cost up
to about 1.5 s on every first lookup of "Hollowmere" or "Arrival" (LOCAL-INDEX.md "Limits and next steps").

**Change** (`_ambiguous`, `_judge_namesakes`):
- The verdict is kept per `(kind, id)` for `NAMESAKE_SECONDS` (one day), up to `NAMESAKE_ENTRIES` (4096) titles.
- A verdict a failure decided is never kept:
  - the catalog search failed (`ProviderError` → lenient `False`);
  - a namesake's details failed and no other namesake is known to be notable (→ strict `True`);
  - the catalog only partly loaded the search page (`errors` on the page).
- A notable namesake found alongside a failed one is kept: the failure can't change that verdict.

**Tests.** `tests/test_watch_namesakes.py` (5):
- kept: the second lookup asks the catalog nothing, a clean "no namesake" is kept too, verdicts are per kind, and
  the title is asked again a day later;
- not kept, one test for each of the three failures;
- kept when a failed namesake sits next to a notable one.

### A later episode in someone else's whole pack jumps the queue

**Problem.** A member pressed Play on S02E05 of a season pack someone else downloads in full. Get & play joins that
pack and never cuts it down. Sequential download then fetched E01–E04 first, so E05 had to wait for all four.

**Change** (`_select_pack_files`, `TOP_PRIORITY`; `partial.Gate.reading`):
- In someone else's pack, the asked episode's unfinished file goes to qBittorrent's maximal file priority (7). The
  rest of the season stays wanted and follows in order, so nothing is cut down and the pack's total time doesn't
  change.
- No "first and last pieces first" toggle is sent for it, since that setting covers the owner's whole torrent.
- **Never while someone is watching another unfinished file of that pack.** `Gate` now counts open reads per
  file. A file ffmpeg is reading through the gate is being played, and the two would share the bandwidth.
  - Then the asked file is only made wanted, as before, and the selection isn't marked as sent. The next
    availability answer tries again, so the file is raised once that playback has ended.
  - A finished file plays from disk, not through the gate, so it never blocks.
- **Not tested live.** Libtorrent's sequential mode picks top-priority pieces first. qBittorrent's own "first and
  last pieces first" relies on the same thing. Within the raised file, though, pieces may arrive in rarest-first
  order rather than strictly in order. The opening (24 MB, `READY_BYTES`) may therefore take longer than with a
  plain sequential file. It is still far sooner than after four whole episodes. Check this on the first live case:
  qBittorrent's Content tab should show E05 at "Maximum" and the rest at "Normal".

**Tests** (`tests/test_watch_pack_episode.py`):
- `test_a_later_episode_in_someones_whole_pack_jumps_the_queue_unless_another_file_is_playing`: nothing is sent
  while episode 1 plays through the gate. Once it stops, `[(hash, [2], 7)]` is sent, once, and every file stays
  wanted.
- `test_the_gate_knows_which_files_are_being_played`: an open read counts, and a closed one doesn't.
- `test_joining_someones_whole_pack_...` now expects the priority-7 call.

### Pre-deploy review fixes (round 4, review-fix team)

An independent review of `1a6ae8d..084a074` found these; each has a test that fails before and passes after.

- **"More versions" after a cut-off answer** (`Search._top_up`, `Search.snapshot`, `ReleaseFinder.find`). After the
  12 s deadline cancelled public sources, the search ended `public = "done"`, so the answer read `more: null`, was
  cached for 10 min, and `find()` never topped it up: "More versions" could not reach the sources that were cut off.
  A cut answer now ends `public = "cut"`, which reads `more: "available"` and is topped up by a `more=true` request
  like `"skipped"`/`"deferred"`. That top-up runs with `more` set, so it waits for every source (no 12 s cut). It
  keeps only the local index's `queries` rows from the cut answer, so the public sources and the "Not waited for"
  rows aren't listed twice. Test: `test_watch_settled.py::test_more_versions_after_a_cut_off_answer_...` (the cached
  answer is served without asking anyone, then "More versions" on the same episode waits for the 1.5 s source).
- **Priority 7 never lowered** (`_select_pack_files`, `_read_opened`, `_lower`, `PackPick.asked`;
  `partial.Gate.opened`). The "someone plays another file" check ran only when the raise was sent, and nothing
  lowered a file at 7 again. Now:
  - `Gate` calls `opened(pf)` when a file's first read opens. Watch registers `_read_opened`, which puts the files
    this process raised in that torrent (other than the one being read) back to priority 1 at once, under the
    pack's selection lock, and forgets the sent selection so it is raised again once nobody plays another file.
    Lowering was chosen over raising the read file too: no second priority to track and undo.
  - Every `_select_pack_files` call on someone else's pack (each availability answer while it downloads) lowers any
    file at 7 that no longer stands: its episode finished, nobody but ready-ahead/Follow (or a since-deleted
    account) asks for it, or another file of the pack is being played. This also covers files raised before a
    restart, which the in-memory registry (`state._pack_raised`) doesn't know. A file the owner set to "Maximum" by
    hand in such a pack is lowered too; Clearstream is the only one expected to set 7.
  - Only episodes a person pressed Play on are raised (`PackPick.asked`, from non-`AUTOMATIC_KINDS` rows); an
    episode ready-ahead or Follow fetches ahead never jumps the queue.
  - Tests (`test_watch_pack_episode.py`): `test_a_raised_episode_is_lowered_when_someone_starts_playing_...` (raise,
    a read opens on episode 1 → `(hash, [2], 1)` at once, not raised again while it plays, raised once it ends,
    lowered when episode 3 completes, all files at 1); `test_ready_ahead_fetching_an_episode_..._does_not_jump`.
  - Limit: the lowering after completion or a deleted asker happens at the next availability answer for that
    download, not at the moment it finishes. A finished file at 7 has nothing left to fetch, so this costs nothing.

### Validation

- Tests: `tests/test_watch_*.py` 27 passed; their related files (local index, releases, downloads packs, partial,
  library, follow, ready-ahead, catalog, search, performance, recommend, subtitles, trickplay, playback token)
  230 passed; node `tests/*.cjs` 294 passed (`LANG=en_US.UTF-8 TZ=UTC`); `ruff check app tests` clean.
- Nothing was run against production. No download was started: qBittorrent is faked throughout.

### Next steps

1. Done in round 5: every `unfinished_local` caller passes `finished_files` ("Round 5" below).
2. Check the priority-7 queue jump on the first live case, as described above.
3. Tune `PACK_PUBLIC_SECONDS` from production timings. Its 12 s is a first guess.
4. LOCAL-INDEX.md "Limits and next steps" still lists the namesake cache as not done. That doc belongs to another
   team.

## Round 5 (library team, 2026-11-21)

### A finished pack episode is a library file everywhere

**Problem.** Round 4 kept a finished episode of a pack that fetches another episode in the availability answer
only. Every other caller of `unfinished_local` still hid it until the whole pack was done:

- the quick library-only answer (`library_answer`), shown before the full answer arrives;
- the Library page, its progress strips and its Continue watching shelf (`resume`);
- Follow's new episodes on Home;
- health checks, warmup probes and trickplay, which kept postponing the file as "still downloading".

Home's Continue watching row (`/api/playback`) reads the database alone, so it already listed the episode.

**Change.** Each caller passes `finished_files(...)` to `unfinished_local`:

| Caller | Paths asked about |
|---|---|
| `app/routers/entertainment.py` `library_answer` | the title's library matches |
| `app/routers/library.py` (Library page) | every library file (root 0) |
| `app/follow.py` `new_episodes` | per followed show, only unstarted files that arrived since the follow |
| `app/health.py` `run_once` | the one candidate file |
| `app/warmup.py` `probe_library` | every library video, once per pass |
| `app/trickplay.py` `_settled` | the one candidate file |

`finished_files` reads a torrent's file list only when a path lies inside that unfinished torrent. So health and
trickplay make no new qBittorrent call for an ordinary file.

**The quick answer stays quick.** The file-list read shares `LIBRARY_QBIT_WAIT` (0.5 s) with the torrent-list
read: it gets whatever is left of the 0.5 s, and at least 50 ms. When it is late, the file stays out of the quick
answer. The full answer that follows brings it back, as before round 5.

**Shared cache** (`app/watch.py` `_finished_in`, `FINISHED_SECONDS` = 30 s). Each unfinished torrent's finished
files are kept on the app state per hash, with the torrent's progress, state and save path at the time of the read.

- The cached list is reused while those three read the same, for up to 30 s.
- A file can only finish, or a new file be turned on, when the torrent's progress moves. So the list can't go stale
  while it is reused.
- A failed read is not kept. At most 512 downloads are kept.
- Why not a fixed time per hash: a moving pack would report a newly finished episode up to that long late. Round
  4's test, where the pack goes from 100% back to 50%, would also read a stale list.

**Measured** (fake qBittorrent, one pack downloading, Library renders more than a second apart so qBittorrent's
own one-second read cache doesn't help; `tests/test_library_pack_episode.py` and a scratch script):

| Library renders | torrents/info | torrents/files, before round 5 | without the cache | with the cache |
|---|---|---|---|---|
| 10, pack paused or stalled | 10 | 0 (episode hidden) | 10 | 1 |
| 10, pack moving | 10 | 0 (episode hidden) | 10 | 9 |
| Library + quick answer + Follow + full answer in the same second | – | – | 1 | 1 |

A paused, stalled or queued pack costs one file-list read per 30 s, however many pages ask. A moving pack costs one
per torrent-list read (at most one a second). All callers share that read: within one second, qBittorrent's read
cache and in-flight sharing already merge them. In production the Library holds 107 files (read-only count), so
the path scan costs nothing measurable.

**Tests** (`tests/test_library_pack_episode.py`, 8). The setup is round 4's: episode 1 was watched to 1200 s, then
the pack was asked for episode 2 and went back to 50%. Seven of the tests fail with `finished_files` stubbed out to
return nothing (the pre-round-5 behaviour); the eighth is a guard.

- **Quick library answer:** episode 1 is listed at 1200 s; episode 2 isn't.
- **Library page:** episode 1 is in `files` at 1200 s (its progress strip) and is the item's `resume` (the
  Library's Continue watching shelf); episode 2 isn't. Home's `/api/playback` lists it at 1200/3000, and the
  player's resume point is 1200.
- **Read sharing:** five renders of a stalled pack read its file list once. A render, the quick answer and Follow
  in the same second read it once.
- **Follow:** an unwatched episode 1 is a new episode; episode 2 isn't.
- **Trickplay:** `_settled` is true for episode 1 and false for episode 2.
- **Health:** `run_once` checks episode 1 and postpones episode 2.
- **Warmup:** `probe_library` probes episode 1 and skips episode 2.
- **Guard:** a file-list read that takes 2 s doesn't hold up the quick answer; it answers in under 1.5 s with a
  0.3 s wait, and episode 1 stays out until the full answer.

**Validation.**

- `tests/test_library_pack_episode.py` together with its related files passed 134 tests. The related files cover
  the library, the catalog library, follow, health, trickplay, warmup, `test_watch_*`, entertainment, partial and
  ready-ahead.
- `ruff check` is clean on every file changed here.
- Nothing ran against production except one read-only row count.

### Limits

- **A late file-list read.** When the read misses the quick answer's wait, the episode appears only when the full
  answer arrives, as before.
- **Health's torrent list.** Health reads the torrent list once a minute. A file that finished within that minute
  waits for the next read. Its settle time (`SETTLE_SECONDS`, 300 s, from the file's mtime) is longer anyway.
- **Complete is not necessarily on disk.** "Complete" is what qBittorrent's file list reports. A libtorrent write
  cache not yet flushed could in theory leave the last bytes unwritten when health or warmup read the file. Health
  and trickplay wait out the 300 s settle time from the file's mtime first, which covers this in practice. Warmup
  doesn't wait.

### Next steps

1. Optional: show "Episode 2 downloading" on the Library card of a pack that fetches another episode. `active` is
   built from torrent names, so it shows the pack's whole season as downloading.
2. If a moving pack's per-render read ever shows up in qBittorrent load, keep the list for a second or two even
   while the progress moves. It is not needed at the current scale.

## Day 26: a slow catalog never holds Get & play

Promise-2 team, day 26 (docs/TEAM-DAYS.md "Family promises", 2: search → Get & play in seconds). Not deployed when
written; the merge desk adds the commit.

**What broke promise 2 at 10:18 UTC.** `promises.sh --only 1,2` on `clearstream-nas:desk-791dc0d` (d8ded7e + #158)
took 112.6 s from the press to the first frame (log: `~/.local/state/clearstream/team/desk26-privweb/only12-merge2/p2/`).
- The add answered at +1.4 s and the player's `load()` ran at +4.47 s ("video 1 emptied"). The player then asked
  nothing until `/hls` at +113.4 s. The `playback-info` asks at +14.4, +20.9 and +24.4 s were the download refresh
  (every 10 s) and the sheet's warm-up, not the start.
- In every kept run `/hls` is asked in the same millisecond as `load()`. Between the two, `load()` awaits only
  `ensureHls()`, the hls.js script that `preloadPlayerEngine` asks for at the press. So that script was not in until
  about +113 s. The server answers it from memory. play.py dropped every successful `/static/` answer, so the log
  can't say when the request left the browser or where it waited (Chrome, the kit's throttle.py, the app).
- Nothing waited on a catalog or title read. The slow `title/movie/tt10838180` (502 after 27 s) was the search
  sheet's prefetch of the second result. None of today's merges touch `ensureHls`, `app/assets.py` or throttle.py.
- Not reproduced: a 25 s slow catalog (below) didn't hold hls.js. play.py now lists a `/static/` answer that took
  1 s or more (SANDBOX.md "Day 26: a slow catalog"), so a next one shows where it waited.

**What a slow catalog does break: the release lookup's namesake check (#155, PT-88).** Found by reproducing the
10:18 conditions on purpose (the kit's `slow.json`: every upstream catalog fetch 25 s late, tt10838180 failing):
- A lookup judges none of its results until `ReleaseFinder._ambiguous` is in. That check is a catalog search for the
  title's name plus its namesakes' details ("Namesake verdicts are kept for a day", above).
- That search reads the *shared* cache row. Since PT-88 a member's own search fills only the member's row
  (SECURITY.md "Day 26: PT-88"), so the check is a fresh Cinemeta search even right after the member searched the
  same name. Production (f98dee4) found the row the member's search had just written.
- With Cinemeta slow, Get & play's add waited for that search.

**Change** (`watch.py`: `Search._check_ambiguity`, `NAMESAKE_WAIT`):
- The check gets `NAMESAKE_WAIT` (1.5 s). A check not in by then counts as a failed catalog search: matching is
  lenient this once (`ambiguous` false).
- The check goes on in the background (held in `ReleaseFinder._checks`). Its verdict is kept for later lookups by
  the day-long namesake cache, as before.
- Why lenient and not strict: a failed search was already lenient, so a slow one gets the same rule. Strict could
  refuse every bare-named copy and end Get & play on "None of your sources can supply this one". Lenient risks a
  bare-named copy of a notable namesake this once, which an id-backed or year-tagged copy (most film releases)
  rules out anyway.

**Tests.**
- `tests/test_d26_slow_catalog_play.py` (2). A 5 s catalog search with an instant local index: the lookup answers
  `wait=3` with a choice to play in under 2.5 s, and the check's verdict is kept once the search answers. Both fail
  before (no choice at 3 s).
- Kit tests: SANDBOX.md "Day 26: a slow catalog".

**Measured** (this host, load 4-7 while the family streamed; `~/.local/state/clearstream/team/p2slow/`):

| Build | Slow catalog (25 s, `--slow-catalog 25`) | Normal (`promises.sh --only 2 --calm 6`) |
|---|---|---|
| f98dee4 (production) | 5.04 s (`sandbox.sh play`, `r2-f98`) | not re-run (3.80 s on day 23) |
| d8ded7e (tip) | **27.50 s FAIL** (gate); 28.87 s (`sandbox.sh play`, desk-791dc0d) | 4.13 s, 4.21 s (the merge desk) |
| d8ded7e + this change (`clearstream-nas:p2fix-d8ded7e`) | 3.87 s, 3.97 s PASS (2/2) | 3.97 s, 3.92 s, 3.89 s PASS (3/3 fresh sandboxes) |

Every run is counted: no voids. One more run (`--repeat 3`, runs 2 and 3) replayed the file the first run had just
downloaded (0.46 s, 0.12 s), so it isn't a Get & play check and isn't in the table.

**Limits and next steps.**
1. The 112.6 s hls.js wait has no known cause. Next time play.py's `/static/` line and the app's access line (it
   logs `/static/` requests with their duration) show whether the app or the path to it was slow.
2. Since PT-88 the namesake check is a Cinemeta search on every first lookup of a title (up to `NAMESAKE_WAIT`
   added to Get & play on a normal day too). PT-88b passes `account` through, so a member's check reads that
   member's own catalog row (warmed by its own search) and its verdict is kept per member, `(account, kind, id)`.
   The server's own lookups (ready-ahead, Follow: account None) are not capped, because they pick a release
   unattended and a late, lenient verdict could fetch a bare-name episode of a namesake (Ghosts UK for Ghosts US):
   they wait for the verdict, bounded by `SEARCH_TIMEOUT` (PT-88b's review after #160).
3. Under a slow catalog the search itself still waits on Cinemeta (27.5 s at 25 s per fetch). That is before the
   press, so not promise 2's time, but it is a slow search.

## Day 27: Get & play on the TV

Feature team, day 27 (ROADMAP item 3, slice 1). Not deployed when written; the merge desk adds the commit.

**What the family sees.** On the TV app (`/tv/`: the Samsung, and the Hisense's Android TV shell), a title that isn't on
the NAS has **Get & play** as its focused main button, under "Not in your library yet. Get & play plays it while it
downloads, as soon as its opening is in." It is there for a film, for a show not on the NAS (its first episode, "Get &
play · S1 E1"), for a show's next episode that is missing (it was "Next: S2 E4 · not downloaded", which played
nothing), and for a "Not downloaded" card in the episode rail. Search's last head now reads "Not downloaded yet: Get &
play on its page", and OK on such a card opens that page. The first press asks the phone's rights question ("Before
your first new title", "I have the right: Get & play", focused; Back says no). Then the page waits in place: its one
button is **Cancel**, and its note says what the server says the download is doing ("Getting file details.",
"Downloading · 23% of the opening."). When the opening is in, the player opens on the file still downloading.
**Back** during the wait cancels it and stays on the page with Get & play focused; a second Back leaves.

**How it works** (all remote keys; no new screen, no new CSS):
- `apps/tv-web/www/js/app.js`: `getPlay(page, target)` asks the rights question once per account on this TV
  (`cs-tv:rights:<account>`), then the title screen's `get(target)` runs `CS.getPlayRun`. `render()` shows Cancel while
  it waits and the run's words in the note (`said`); `stop()` and `onKey("back")` end it. `alive()` is this press, on
  this page, for this person: another person picked on Who's watching, or a sign-out, ends the wait.
- `apps/tv-web/www/js/core.js` `getPlayRun(o)`: the release lookup with `play=true&order=true` (wait 1.5 s, then 4 s
  steps until `complete` or `play_now`, at most 25 s); the first copy of `play_order` not tried yet goes to
  `POST /api/torrents/from-result` with `attest_rights: true`; then `GET /api/entertainment/availability/...?hashes=`
  every 1.1 s (the web's PLAY_POLL_MS) until that download's `stream.ready`. A paused or fetched-ahead copy is
  resumed first, as the web's `watch`. A copy the server calls an error ("Nobody is sharing this copy right now") is let
  go and the next one tried, 3 copies at most. A refused add (409 name in use, 429 magnet cap, 507 full) tries the next
  and, with none left, says the server's words. No answer at all (the NAS unreachable) is asked again in 2 s.
  `letGo(o)` is the web's: the copy this press started is cancelled when nothing of it is on the NAS, else kept paused
  (`/keep`, removed by the server after 30 min unless played); a download it joined is never touched.
- **Server, two small additions** (the TV's two files are at their byte budgets, so the TV reads the server's answer
  instead of carrying its own copy of app.js's rules):
  - `app/routers/entertainment.py` `play_order(found)`: the web's `playCandidates` order (the Recommended copy, then
    quick starts by size, then 4K, then converted; never unshared, linkless, another year, or a name twice). With
    `order=true` the release answer carries `play_order` (the first 3, `PLAY_COPIES`) and `play_now` (the web's
    `releaseChoices` early take: the first is well shared and starts without converting, up to 1080p). Without
    `order` the answer is unchanged, so the web and Android are untouched.
  - `app/watch.py` `opening_share(stream)`: each availability stream gets `opening`, 0-100, the web's `prepStatus`
    share of the opening Play waits for (`need_bytes`, else 24 MB). Day 28: replaced by `partial.opening_share`, the
    one definition every client shows ("Day 28: the wait's percentage").
- **Privacy (card rule 9).** No new shared state: `play_order` reorders the asking member's own lookup (PT-88b keeps
  those per member), and `opening` is computed on that member's own availability row. Hashes are the ones the member
  already gets (its own adds). No A/B test is needed for either; the wait ending on a person change is tested.

**Tests.**
- `apps/tv-web/tests/getplay27.test.js` (10, every one failing on 938d95a): the whole press by keys (rights question,
  the Recommended copy's add body, the server's words, the player on media 900, the catalog name in the player); Back
  cancels (`/cancel`, no more asks, Get & play focused) and keeps a copy with data (`/keep`); the rights question asked
  once per account, Back says no; a dead copy swapped for the next; the server's words for a refusal and "No copy found
  right now"; `play_now` versus waiting for every source; a show's S1 E1; another person ends the wait; core words.
- Changed words in 5 older tests (apps15, apps17 ×2, followup9, resume10), each now naming Get & play.
- `tests/test_d27_tv_get_play.py` (3): `play_order` is the web's rule; the route carries it only with `order=true`
  (3 at most) and its first is the Recommended copy; `opening_share` is the web's rule.
- The TV suite: 342 pass (`npm test`). Python: these 3 plus test_local_index, the watch tests, test_perf_budget,
  test_d23_strip and the day-26 Get & play tests, 83 pass in the CI image.

**Measured** (sandbox of the merge result, image `clearstream-nas:feat27-8d84d69` = 8d84d69 + this change, the healthy
fake qBittorrent, Google Chrome at 1920×1080 with a webOS user agent, keys only;
`~/.local/state/clearstream/feature-d27/walk/`, 21 screenshots and `walk.log`): from the rights question's OK to the
first frame of The Matrix, about 4.8 s (the player was 0.94 s into the film at +5.7 s). The wait read "Getting file
details." → "Downloading · 3% of the opening." → "Downloading · 23% of the opening." Back from the player: the title
page offers "Resume · from 0:09" and "Downloading · 78 %. You can watch what has downloaded so far." A second title
(The Matrix Reloaded), Back during its wait: Get & play focused again, and the copy, 9% in, paused (`stoppedDL`).
The bytes are in FRONTEND-PERFORMANCE.md "Day 27: tv-web lean for Get & play".

**The promise gate on the merge result** (`promises.sh --image clearstream-nas:feat27-8d84d69 --only 2,6 --calm 6`,
logs `~/.local/state/clearstream/feature-d27/gate-26*`; every run counted, no voids):

| Run | Promise 2 (search → Get & play → first frame, web) | Promise 6 (TV keys) |
|---|---|---|
| normal | PASS, 3.86 s (5.09 s with the rights question) | PASS: player, tour (18 keys), held OK, offline |
| `--slow-catalog 25` | PASS, 4.11 s (5.28 s with the rights question) | PASS: player, tour, held OK, offline |
| normal, again | PASS, 3.94 s (5.11 s with the rights question) | PASS: player, tour, held OK, offline |

**Limits and next steps.**
1. Slice 2: the phone as the TV's keyboard (ROADMAP item 3). Typing a title is still the on-screen keyboard.
2. No version chooser on the TV: an episode only in a season pack says to choose it on the phone.
3. No slow-copy racing (the web starts a second copy beside one slower than 400 KB/s after 45 s): a slow copy on the
   TV waits, in the server's words.
4. The ROADMAP's open owner question, "Get & play in the TV apps", was decided by the lead's brief; the owner can
   veto it (one press from the sofa starts a real download, under the same member rules).
5. On a real TV: not yet run on the Samsung or the Hisense (only the lead installs there).
6. Review (desk): a lookup that the TV took early (`play_now`) is not asked again once all its copies fail; it says
   "Nobody is sharing…". The web asks again when `complete` is false. Fixing this costs about 20 B of core.js, so it
   waits for room. The same listing twice under another name also uses one of the 3 tries (the web's `seenHashes`).
7. Review (desk): fixed before merge.
   - Get & play again on a copy that Back kept paused waited for good: the resume came only once the opening was in.
   - A poll that missed the row turned Back's pause into a cancel.
   - Playing an episode from the rail during a wait was replaced by the waited one when it arrived.
   - An OK on "Play · Loading…" for a title not on the NAS started a download.
   A resume is asked on each poll while the row reads paused or fetched ahead (only another account's ready-ahead
   opening stays "ahead" after it). It stops when the opening is in.
8. Not this PR (follow-up for the lead): the server lets an adder still `/cancel` or `/keep` a download another
   account joined since (`torrents.cancellable`; `tests/test_cancel_guard.py` asserts it). The TV never cancels a copy
   it joined (`mine` is null), but the adder's Back can remove the joiner's wait on the web and on the TV.
   **Closed on day 27** ("Day 27: Back on a shared copy" below).

## Day 27: the wait's words

The user team's F4 (day 27, `~/.local/state/clearstream/user-d27/FINDINGS.md`; principle 5, "how it talks"). Both
sets of words are built in the web client (`app.js` `pressPlay`, `prepStatus`), not on the server, so the change is
there and byte-negative.

**Slow swarm** (150 KB/s, WebKit phone): about 170 s of "Downloading the start…" over "Full HD 1080p · 150 KB/s · 49%
of the opening · copy 1 of 3 · copy 2 of 3 started alongside (copy 1 is slow, 150 KB/s)". It was true, but it talked
about copies and gave no time.
- `prepStatus`: "Downloading the start…" says how long the opening takes: **"48% of the opening, the rest in about
  85 s"**. That is the opening still missing (`need_bytes` less what is in) at the current speed, through `waitAge`
  ("85 s", "3 min"). There is no estimate while nothing is arriving.
- It is said of the opening, not of the whole wait (review n2). "Getting the last pieces the player needs…" may come
  after it, so the first version's "about 85 s to go" promised too much.
- `prepNewsKey` leaves the estimate out of the announcer's comparison (review n2). When the speed flipped to 0 and
  back, the phrase came and went, and each flip was read out as news.
- Review n3: `prepNewsKey`'s replace of "is slow, 150 KB/s" / "was slow; 800 KB/s now" went with those words.
- `copyWords`: while a second copy races a slow one, the line says **"2 copies at once"** (the count going). Once
  Play has moved on to one copy, it says "copy 2 of 3" as before. The step line still says why the second copy
  started, when it starts ("Copy 1 is slow (150 KB/s), so copy 2 of 3 is starting alongside it…"). `alongside` is gone.
- Now: "Full HD 1080p · 150 KB/s · 48% of the opening, the rest in about 85 s · 2 copies at once".

**Nobody sharing** (no-peers, Chrome): "No working copy found. Copy 1: nobody was sharing it (none found in 20 s). Copy
2: … Copy 3: …". `noCopy` now says a reason every copy shares once: **"No working copy found. Nobody was sharing it
(none found in 20 s). Try again later or choose a different version."** Different reasons are still listed copy by
copy (gp_stuck test 3), and so is a single copy's.

**Bytes:** app.js 166,992 → 166,871 served gzip (−121), 136,177 → 136,008 Brotli. The review round (n2, n3 and
DOWNLOADS.md's `play`) took it to 166,865 (−6 more).

**Tests:**
- `tests/d3_sessions_wait.cjs` (4): the estimate is the opening left over the speed, to within 3 s; no "started
  alongside" anywhere on the line; nothing arriving gives no estimate.
- `tests/honest_status.cjs`: the final card for two dead copies, and the estimate on the slow and member lines.
- `tests/playnow_status.cjs`: the opening's words.
- `tests/d3_player_errors.cjs` U7 and R7: the estimate coming and going is no news, while a quarter more of the
  opening is; two racing copies' speeds are no news either.
- All of `tests/*.cjs` passes: 1,627 of 1,627.

**Not done:** the Android app's Get & play wait (`GetPlayRun`) wasn't looked at. Copies that fail for two different
reasons, two each, still list each copy ("Copy 1: X. Copy 2: X. Copy 3: Y.").

## Day 27: the sheet never waits on a slow catalog

Slow catalog team, day 27 (user team F2: `~/.local/state/clearstream/user-d27/FINDINGS.md`, r26 and r27). Not
deployed when written; the merge desk adds the commit.

**What the family saw.** With every catalog fetch 25 s late (the kit's `slow.json`), it took about 50 s from typing to
Get & play. Search showed nothing for 22-28 s. The title sheet then held Get & play for 22-23 s under "Checking your
library…" and said "No synopsis is available for this title." Get & play itself took 7.0 s, so promise 2, timed
from the press, passed. Chrome 1/1, WebKit 1/1.

**Mechanism, checked in the code and in the gate's request log.**
- **Sheet, 22-23 s:** `GET /availability/{kind}/{id}`, both the library half (`library=true`) and the full answer,
  and `GET /releases/…` each awaited `EntertainmentCatalog.detail` (the full title, 25 s) before doing anything.
  `renderPrimary` holds Get & play until the library half answers. A film's library match (`local_matches`), its
  downloads and its release lookup need only its id, name and year, which the member's own search had just given.
- **"No synopsis is available":** `openTitle` draws the search preview at once (`renderTitle(preview, true)`). A
  search preview has no description, and the sheet drew that the same way it draws full details with none.
- **Search, 22-28 s: not the cause the brief suspected.** The search box already answers from the local title index
  and the library first (`/api/entertainment/suggest`, day 24), and the library group answered at +2 s in r27. The
  index holds Browse pages, the library and the member's own searches. A film nobody has browsed or searched (Collateral,
  Kilnfire, a fresh sandbox's The Matrix) is in none of them. Bitmagnet (the local torrent index) is never asked for
  titles: it knows releases (names, IMDb ids, categories), not films with posters, synopses and an adult flag. So the
  catalog search is the only source, and it took one 25 s fetch, plus up to `NAMESAKE_SECONDS` (1.5 s) and
  `DISAMBIGUATE_SECONDS` (2.5 s). Not changed today (limit 1).

**Change.**
- `routers/entertainment.py` `title_soon`, `KNOWN_WAIT` (1.5 s): the catalog's title when it answers within
  KNOWN_WAIT. Past that, or when the catalog fails (not "no such title"), the title as this member already knows it:
  its My List copy, else `TitleIndex.known` (a shared entry, or this member's own searched titles; never another
  member's). With nothing known it waits for the catalog, as before. The catalog's read goes on and fills the member's
  own caches, so the sheet's full title (synopsis, artwork) comes as soon as it answers.
- Used for the library half (films and shows), a film's full availability and a film's release lookup. A show's full
  answer and its episode lookups still wait for the catalog: they need the episode list (the inventory, and
  `listed`, which caps new episode searches, round-5 security).
- The member's read still in flight is joined (`_title_reads`, keyed `(username, kind, id)`, kept only while in
  flight), within what is left of its KNOWN_WAIT. Without it, every availability poll of Play's wait paid KNOWN_WAIT
  again (1.5-1.7 s each in the gate's first run).
- `app.js` `renderTitle`: while the full details load, no synopsis line. "No synopsis is available for this title."
  is said only by full details that have none.
- Privacy (card rule 9): nothing new is shared. `known` reads only shared entries and the asking member's own, and
  never makes or reorders a member's store. `_title_reads` is keyed by member. Member B's ask for a title only A
  searched needs B's own catalog fetch, even while A's read is in flight (test below).

**Tests.**
- `tests/test_d27_slow_catalog_sheet.py`, 6 tests for F2 (plus 3 for F3: DOWNLOADS.md "Day 27"). With a 5 s
  catalog and KNOWN_WAIT 0.3 s, the library half, the full answer and the release lookup each answer in under 2.5 s
  with a choice to play. The catalog's title then lands in the member's cache with one upstream fetch. A failing
  catalog still answers what you own. A title nobody has shown you waits as before. Play's polls join the read
  (one `detail` call, the second ask under KNOWN_WAIT). My List's copy answers. Member A/B with `OWN_ACCOUNTS` 1:
  two `detail` calls and two upstream fetches, B's store never made. Before the change these fail on the behaviour:
  5,009 ms against 2,500, 502 against 200, the second poll 2,011 ms against 2,000. The A/B test fails before only on
  `TitleIndex.known`, which didn't exist; its work counts held before as well.
- `tests/d27_slow_catalog.cjs` (headless Chrome, the real app): no "No synopsis" while the title answer is held,
  then the synopsis when it lands. A title with none still says so. Fails before: "No synopsis is available for this
  title." while it loaded.
- The gate's own tests: SANDBOX.md "Day 27: promise 2 from the first letter".

**Measured** (this host, load 3.4-5.0; logs in `~/.local/state/clearstream/slowcat-d27/`). Promise 2 now reports
first key → first frame beside press → first frame. Both leave out the rights question's ~1.2 s.

| Build | Slow catalog 25 s: first key → first frame | press → first frame | Normal catalog (`--only 1,2`) |
|---|---|---|---|
| 8d84d69 (tip, `sc27tip-8d84d69`) | 57.15 s, **FAIL** ("No synopsis is available" at -24.44 s) | 3.82 s | not run |
| tip + change, no join (`slowcat27-8d84d69`) | 36.15 s, PASS | 5.59 s | not run |
| tip + change (`slowcat27b-8d84d69`) | 34.45 s, 34.48 s, PASS | 3.85 s, 3.90 s | PASS: 1 drop Chrome and WebKit (stop 0.0 s), 2 search 3.60 s (first key 5.58 s) |

Where the 34.5 s goes on tip + change: search 28.07 s (the catalog's search fetch), tap → Get & play offered 1.81 s
(KNOWN_WAIT plus the answer), press → first frame 3.85 s. On the tip the sheet held Get & play 22-23 s (r27).
Every run is counted: 5 gate runs, no voids.

**Limits and next steps.**
1. **Search still waits on the catalog for a film nobody has browsed or searched** (28 s at 25 s per fetch). A fix
   needs a second title source that answers in milliseconds. Candidates, ranked: (a) titles from the local index's
   (Bitmagnet's) text search: IMDb id, a name parsed from the release, year, no poster. Needs the adult category rule,
   per-member answers (PT-88b) and the catalog's results to replace them. (b) A larger shared title index seeded from
   more of Cinemeta's lists. Neither is small.
2. A deep link (`#/title/movie/tt…`) or a title only in another member's searches still waits for the catalog: nothing
   this member was shown knows it.
3. With the fallback, a film's release lookup starts on the search preview's name and year, with no country,
   runtime or popularity. Until the catalog's title lands, an original-language copy of a film not in English counts
   as "not understood", and an English one can lead. The review round below bounds that to the catalog's wait (it
   was the lookup cache's 600 s).
4. The sheet's hidden skeleton text still says "Checking your library…" (screen readers). It is now true within
   KNOWN_WAIT; a title nothing knows still waits on the catalog under it.
5. **Android (day-28 follow-up, the lead's decision; ROADMAP row).** The Android app keeps a complete provisional
   release answer for the life of the title page (`CatalogScreen.kt` `prepare()` and its `prepared`, used by
   `GetPlayRun.kt` `run`). A press after the catalog lands still takes the stripped title's pick, and `GetPlay.button`
   shows its offer. `takesAtOnce` (`GetPlay.kt`) also takes a provisional copy early, where the web and the TV now
   wait. The fix: `provisional` in `Releases` (`GetPlayModels.kt`), not reused and not taken early.
6. **Two asks at once can both be charged for one search.** `would_start` runs before `await search_slot`, so both
   see no search yet (as before day 27). It only charges more, never less.

### Review round (the merge desk, on 6230a80)

The desk's findings: `~/.local/state/clearstream/team/slowcat-review-back.md`. The desk fixed five items itself
(6230a80, SANDBOX.md "Day 27"); these are the team's.

- **M3, a lookup on the title index's title.** `title_soon` now returns the catalog's read still out with a fallback
  from the title index. A My List copy carries the full title and doesn't need it. A film's lookup on the fallback is
  `provisional` (`watch.Search.provisional`):
  - it is kept `FAILED_CACHE_SECONDS` (20 s) at most, not `CACHE_SECONDS` (600 s);
  - it is never the answer to a lookup that has the catalog's title, which asks again;
  - when the catalog's title lands, `ReleaseFinder.landed` gives it to the member's lookup still out (`_adopt`:
    grouping by the film's country, matching by its full name), or drops the member's finished one.
  - Joined while still out by a lookup with the catalog's title, it takes that title too.
  - What it judged before the title landed (namesakes with popularity 0, which is strict; a local answer "settled"
    on English copies) stays judged, which is why it stays provisional.
  - **Limit:** a Get & play pressed in the catalog's wait, for a film not in English, still picks among the copies
    as for an English film. Nothing the NAS holds knows the film's country before the catalog answers.
- **m5, a failed read.** It is kept `READ_FAILED_KEPT` (20 s) while something known answers instead, so Play's polls
  neither ask the catalog again nor wait KNOWN_WAIT. With nothing known it asks the catalog again, as before.
- **n1, reads at sign-out and deletion.** `titleindex._member_caches` drops the account's `_title_reads`.
  - **Pre-existing, for its own PR (rule 9):** the catalog's own fetch still out (`EntertainmentCatalog._refreshes`,
    keyed by the member's row) is not dropped by `forget_account`. A name made again within the catalog's wait joins
    the old account's fetch. Its write is fenced by the generation, so the effect is timing only. `_refresh`'s done
    callback also pops its key without checking that the task is its own. Found because the test's two screens
    (two event loops) crashed on that join.
- **m3, a failed load.** `openTitle`'s catch draws the preview with `unloaded` (not for a 404). Without a synopsis
  of its own the sheet says nothing of one; the toast says the details are unavailable. A 404 ("no details for this
  title") still says "No synopsis is available". Nothing else in `renderTitle` changes (episodes, availability and the
  admin control are drawn as before).
- **Ready-ahead off:** `note` is "" and the disk is not read (DOWNLOADS.md "Day 27").
- **The gate's title asks:** only the sheet's own (SANDBOX.md "Day 27").

Tests:
- `tests/test_d27_slowcat_review.py` (4). Each fails before on 6230a80:
  - a French film's 40-seeder French copy leads once its title lands (before: the 5-seeder English copy for 600 s);
  - after a failed read, 3 polls ask the catalog once in all (before: 2 asks by the first poll);
  - deletion and sign-out drop the account's reads (before: still there);
  - ready-ahead off reads no disk (before: the pause sentence).
- `tests/d27_slow_catalog.cjs`, 2 more: after a 502, no "No synopsis" (fails before); a 404 still says it.
- `tests/test_sandbox_d27_gate.py`, 1 more: another title's prefetch no longer hides the sheet's own title still
  loading (fails before: PASS).

### Review round 2 (the merge desk, on 19efa40)

Findings: `~/.local/state/clearstream/team/slowcat-review-back2.md`.

- **M-A, the browser kept the provisional answer.** `Search.snapshot()` carries `provisional`, and `app.js`
  `keepReleases` keeps no such answer, as it keeps none with `errors`. Otherwise the tab kept it 5 minutes, and Get &
  play a minute after the catalog answered still used the copy the stripped title had picked. 7 B gzip.
- **M-B, the namesake verdict.** A provisional search keeps no namesake verdict (`ReleaseFinder._ambiguous(keep=False)`).
  It still reads one a full-title lookup kept. The stripped title has no popularity, so every namesake with one looked
  notable, and that strict verdict was kept a day (`NAMESAKE_SECONDS`) for the lookup redone with the catalog's title.
  `Search` now takes `provisional` in its constructor, before its task starts.
- **m-A, the routes' search caps.** `starts_search` asks `ReleaseFinder.would_start`, the rule `find` itself uses
  (`_fresh`). The routes' old copy of the rule didn't know a provisional answer's 20 s, nor that a lookup with the
  catalog's title never takes one. Those searches, with their public fan-out, went uncharged to `SEARCHES_PER_USER`
  and took no in-flight slot.
- **m-B, the merge with Get & play on the TV (09c2925).** In `releases()`, `landed` is registered right after `find`,
  before PT-91's strip and the TV's early return. `play_now` is false while the answer is `provisional`. The TV app
  keeps no release answer (`core.js` `getPlayRun` asks again on each press), so `play_now` was its only way to take a
  provisional copy before every source answered. A complete provisional answer is taken by a press on any screen
  during the catalog's wait: limit 3 above.
- **NIT, `call_later`:** a comment says a failed read's drop runs on the loop that started it.
- **NIT, a name re-made after sign-out:** within the catalog's wait it can still adopt the old read's title. That is
  public film data, not the old account's. It goes with the `_refreshes` item (review round above) for day 28.

Tests (each fails before on 19efa40 for the behaviour):
- `tests/test_d27_slowcat_review2.py`, 2 tests:
  - the lookup redone with the catalog's title is no longer strict (before: `ambiguous_title` true, kept a day);
  - a provisional re-ask after its 20 s is charged (before: 1 charge for 2 searches).
- `tests/d27_slow_catalog.cjs`, 2 more: a provisional answer is asked again when the sheet opens again (before: 2
  looks, then 2); a full one is still kept.
- On the merge result only (the desk's resolution, `~/.local/state/clearstream/slowcat-d27/merge-09c2925/`):
  `tests/test_d27_slowcat_tv_merge.py`. A provisional answer's `play_now` is false (before: true), and `landed`
  reaches the TV's lookup.

### Review round 3 (the merge desk, on 3462b62)

Findings: `~/.local/state/clearstream/team/slowcat-review-back3.md`. The lead's decisions: Android is a day-28
follow-up (limit 5 above), and this round stays small.

- **The web waits too.** `app.js` `releaseChoices` (Play's early take) never takes a copy from a provisional answer
  before every source has answered, as the TV's `play_now` doesn't. The web and the TV now agree. A complete
  provisional answer is still taken by a press during the catalog's wait (limit 3). 4 B gzip.
- **`would_start` matches `find`'s top-ups** (`ReleaseFinder._tops_up`, one rule for both):
  - "More versions" on an answer that skipped, deferred or cut the public sources;
  - a real ask on an answer a prefetch deferred them for;
  - a real ask joining a prefetch still out (it sets `public_wanted`), or asking "More versions" of a search that
    wasn't.
  - Each starts or wakes the public fan-out, so each is now charged to `SEARCHES_PER_USER` and takes an in-flight
    slot. The rule before day 27 had the same holes. Two asks at once: limit 6.
- **The timing ratchet:** `tests/d27_slow_catalog.cjs` no longer waits a fixed 300 ms. The tab's release cache is
  tested on app.js's own `releaseChoices`, `keepReleases`, `playCandidates` and `startCost` in a vm with a canned
  `api`, with no timer in the test.
- **The TV merge test runs as a member too,** pinning PT-91's strip with `order=true`.

Tests (each fails before on 3462b62 for the behaviour):
- `tests/d27_slow_catalog.cjs` "review 3": Play's early take passes over a well-shared provisional copy for the answer
  with the catalog's title (before: the provisional "English" copy was taken). The two M-A cases, now in the vm,
  fail on the app.js from before review 2.
- `tests/test_d27_slowcat_review3.py` (2): a real ask topping up a prefetch's deferred answer is charged; so is a real
  ask joining a prefetch still out (before: both uncharged).
- `tests/test_d27_slowcat_tv_merge.py`: admin and member.

## Day 27: Get & play speed (the measured causes)

Speed team, day 27 (2026-11-27), from release ab666cb. Not deployed. This works from the real-download measurement
(`~/.local/state/clearstream/getplay-d27/REPORT.md`, 39 presses): median 53 s to "ready" (62 s with each timeout
counted as 300 s), and 13 % not ready in 5 minutes. Pack episodes averaged 129 s, with 27 % timing out. Each cause's
mechanism was checked first against a **real qBittorrent 5.1.0** (`qbittorrentofficial/qbittorrent-nox:5.1.0-1`, as
production) in a private swarm on the Jetson, never against the kit's fake. The full evidence is in
`~/.local/state/clearstream/getplay-d27-speed/`: `exp-*.json`, `app-*.json`, `held*.json`, `force-*.json` and
`replay.txt`.

**The private swarm.**
- **Containers:** 3 qBittorrent 5.1.0 containers (a seed, a slow seed, a leech) and short-lived driver containers.
  Each is capped `--memory 4g --memory-swap 4g --cpus 4` or less, on an `--internal` docker network (`csd27-net`)
  with no route out. DHT, PeX, LSD and UPnP are off. Peers come only from the magnet's `x.pe`.
- **Data:** a generated 5-episode MP4 "pack" (ffmpeg `testsrc2` + noise, 94 MB per episode, moov at the end,
  512 KiB pieces), under `/storage/clearstream-test/swarm-d27`. The seed was throttled to 2 MB/s.
- **Drivers:** `app*.py` run the app's own code from this tree (`QbitClient.add_magnet`, `watch.select_pack_files`,
  `partial.readiness`/`opening`) in the CI image's venv, against the real leech. `exp.py` makes raw API calls.
- **Cleanup:** removed afterwards (containers, network, images pulled for it, the folder).

### What qBittorrent 5.1.0's Web API lets us ask for

This was read from the 5.1.0 binary's own WebAPI action names, then tried on the swarm.

| Ask | There? | What it does here |
| --- | --- | --- |
| File priority (`torrents/filePrio`, 0/1/6/7) | yes | Per file. Applied **asynchronously** on libtorrent's disk thread. When it lands, every piece's priority is derived from the file priorities again (below). |
| First and last pieces first (`toggleFirstLastPiecePrio`) | yes | Per torrent. It gives the first and last ⌈1 % of the file⌉ pieces of **every wanted file** the top priority, so in a pack it works per file. A later `filePrio` undoes it, though `torrents/info` still says `f_l_piece_prio: true`. |
| Sequential (`toggleSequentialDownload`, `sequentialDownload` at add) | yes | Per torrent. Within a priority, pieces come in order. |
| Force start (`torrents/setForceStart`) | yes | Per torrent, not a setting: `forcedDL`, outside the queue's slots. |
| Queue moves (`topPrio` …), `addPeers`, `banPeers` | yes | `banPeers` is session-wide (the IP filter's ban list), so it is not usable for one press. |
| Anything piece-level (piece priority, libtorrent's `set_piece_deadline`, re-requesting one piece) | **no** | Only reads: `pieceStates`, `pieceHashes`. The owner's "ask for a specific part of a file" can't be expressed. The only lever is file priority plus first/last-piece priority. |

### Cause 1: a pack episode's end came last (fixed)

- **Mechanism: confirmed**, the brief's suspicion with one correction.
  - **Without the fix:** the episode's .torrent was added stopped, the other files were set to priority 0 (as
    `_select_pack_files` does), and it was started. The episode's last piece, its moov, came **last, with the whole
    file, at 49.9 s**, and `f_l_piece_prio` still read true.
  - **With the fix:** toggling the priority off and on 1 s after `filePrio` brought the tail at 6.8 s and "ready"
    (24 MiB plus the moov) at **19.0 s**.
  - **The correction:** toggling *immediately* after `filePrio` does not help. The tail came at 48.9 s and 51.5 s
    (stopped add) and 48.9 s and 49.6 s (magnet add), because the asynchronous file-priority change lands after it.
  - **With a magnet add, a race:** the tail was sometimes already requested before `filePrio` landed, so it arrived
    early anyway (2 of 4 runs). Production's packs, with 10-40 files, have far more top-priority ends, and lost the
    race 5 of 5 times.
- **Change** (`watch._first_last_later` / `_first_last_again`): after any file-priority change of a pack
  (`_select_pack_files`, `_lower`), first and last pieces get the top priority again, by toggling off and on, at 1 s
  and again at 5 s. It runs in the background, under the pack's selection lock, and skips a removed or finished
  download.
- **Test:** `tests/test_d27_getplay_speed.py::test_a_pack_episode_gets_its_index_first_so_it_is_ready_with_its_opening`.
  - The fake models the measured landing: ends lose top priority when a `filePrio` lands, unless switched on after.
  - Before the change, all 40/40 of the episode's pieces had to be in for "ready". After, ≤ 28.
- **Measured** (the app's code on the swarm, pack episode 3, seed at 2 MB/s, the Jetson's load 2.9-5.3 with CI running):

| Build | Runs: press → ready (pieces of 180 in at ready) |
| --- | --- |
| ab666cb | 45.99 s (180), 47.21 s (180), 14.66 s (51: the tail won the race) |
| + this change | **14.69 s (53), 19.21 s (68), 16.94 s (54)** |

- **Limit:** in someone else's whole pack, the asked file is raised to priority 7 (round 4). All its pieces then
  share the top priority, so its end still comes in order. That case is unchanged.
- **The desk's review fixes:**
  - **Only for a pack a Get & play made (m4):** `pick.only` or `pick.created`. Someone else's whole pack (whose
    first/last-piece setting is theirs) is never touched, and a lowering (`_lower`, when someone starts another
    file of the pack) is never followed by a raise that would compete with that playback.
  - **A pack still reading 100 % at 1 s is tried again at 5 s (m3):** the filePrio change that wants another episode
    may not have landed yet.

### Cause 2: one opening piece held by a slow peer (the restart nudge is rejected; never strand a press instead)

- **Mechanism: reproduced.** One fast seed (2 MB/s) and one slow seed (4 KB/s). Without the fix, the slow peer held
  piece 7 from 9 s until the whole file was in (47.0 s), and piece 25 from 20 s in another run. libtorrent hands the
  held blocks to another peer only in end-game, near the file's end. That fits production's 25-275 s holds in
  1-2 GB films.
- **The brief's fix (restart the torrent during Play's wait, `Pieces._unstick`) made it worse, 4 of 4 times:** ready
  at 94.1 s, 96.1 s, 97.6 s and 97.6 s, against 47.0 s, 17.0 s and 46.0 s without.
  - The trace shows why. After the stop/start, 0 peers were connected and nothing arrived for ~60 s, which is
    libtorrent's reconnect delay to peers it has just dropped.
  - The user team's concern (a restart drops a one-seed copy's only peer) holds for every peer. **Not shipped:**
    `_unstick` is unchanged and still restarts only while someone plays the file.
- **Change: never strand a press** (the lead's P0 item 2):
  - `partial.opening` notes when the opening last grew. The stream says `held: true` once it hasn't grown for
    HELD_SECONDS (30 s) while the download moves, however fast. That's in both `stream_option` and `file_stream`.
    The time is kept per file (review nit), so two episodes of one pack looked at in turn keep their own.
  - Play (app.js, the swap loop) treats a held copy as it treats a slow one, without waiting for the 45 s mark: one
    more copy alongside, up to 3 copies.
  - The words are "Copy 1 is stuck, so copy 2 of 3 is starting alongside it…". The detail line doesn't call a held
    copy "slow" (P3).
  - The held copy keeps its data.
- **Tests:**
  - `tests/test_d27_getplay_speed.py`: held at exactly 31 s for a head stopped at 1 s, with no restart; not held while
    the opening grows, with nothing arriving, or once ready.
  - `tests/gp_stuck.cjs` test 4b: copy 2 is started at 32-36 s for a 4 MB/s copy whose opening is held, and it plays.
  - Both fail before the change.
- **app.js bytes:** 166,989 of 167,000 served, 3 under the start (166,992). The added code was paid for by
  shortening 5 developer-console strings.

### Cause 3: a weak Recommended copy (lead decision)

- **Rule** (`releases._healthier`, called by `group`): when the Recommended copy has fewer than 10 seeders, a copy in
  the same tier or the one just below (TIER_ORDER, never a cam), in an understood language, with at least 5× its
  seeders and at least 20, is recommended instead. In the same tier, it becomes that tier's release, and the weak one
  is still listed as an alternate.
- **Mismatch with the evidence:** the two production cases, presses 4 and 19, picked a copy of *unknown* quality
  (72 and 143 seeders) over a 1080p copy with 5-7. "Unknown" is three tiers below 1080p in TIER_ORDER, so the rule as
  decided does not catch those two presses. Whether "unknown" counts as "one tier lower" is the lead's call
  (ROADMAP row).
- **Tests:** two in `tests/test_d27_getplay_speed.py`. They fail before; `tests/test_releases.py` still passes.

### Cause 4: Play's add waits in qBittorrent's queue (force start)

- **Measured on the swarm, with production's queue settings** (read only from production: 3 active downloads,
  5 active torrents, slow torrents not counted). 3 "family" downloads hold the 3 slots:
  - **Today** (`addToTopOfQueue` + `topPrio`): Play's add was downloading by about 2.5 s, but **qBittorrent queued
    one of the 3 family downloads** to make room.
  - **Forced:** Play's add was `forcedDL` by about 2 s, and **no family download was queued**. All 4 share the
    bandwidth.
  - The ~2 s before either is qBittorrent's own add processing, which force start doesn't remove. Production's
    3.2 s median `queued_s` with nothing else active looks like the same.
- **Change** (`qbit.QbitClient.force_start`, `watch._force`, `watch.force_now`): on the first ask of **Play's wait**
  (`plan=true`) that names the copy itself (its own add or join), the copy is tagged `cs-forced` and force-started.
  That happens once, in the background. When its wait ends (ready, finished, dead, or logged unfinished), force start
  is switched off, the tag goes, and the copy goes back to the queue, at its front.
  - A title sheet's ask never forces a copy, even one it tracks (a chooser Download, "Get missing episodes").
  - No qBittorrent setting changes. With `CLEARSTREAM_QBIT_AUTOMATION` off (beta), nothing is forced.
- **The desk's review fixes:**
  - **Never on a stopped copy, either way (M1).** Checked on a real qBittorrent 5.1.0: `setForceStart(false)` *starts*
    a stopped torrent, and so does `true`. A stopped torrent reads `force_start: false`. So `force_now` reads
    `torrents/info` first. It forces only a running, unfinished, unforced copy, and switches off only one still
    forced. `/keep` and `cancel` release the wait's flag (`play_released`). Before, a copy Play kept paused was
    resumed at 600 s and then downloaded whole.
  - **Only Play's wait asks (M2):** a title sheet's ask carries its tracked downloads too.
  - **After a restart (M3):** the waits live in memory, but qBittorrent keeps `forcedDL`. `watch.sweep_forced` runs at
    start-up and in each `keep_sweeper` round (60 s). It switches force start off for every `cs-forced` copy that no
    live wait holds.
  - **Switching off runs as no account (m1):** in an empty context, not the request whose answer ended the wait.
  - **Shutdown (m2):** these calls and the first/last-piece raises are drained (`watch.drain_background`) before
    qBittorrent closes, and their errors are logged, not left unretrieved.
- **Tests** (they fail before): the force test now also asks as a title sheet that tracks the copy; a kept copy is
  never restarted; a restart's sweep releases a forgotten copy and leaves a live one; the switch-off runs as no
  account.
- **Limit:** once switched off at "ready", a copy at the queue's front in a full queue still takes a slot, as today.
  Keeping it forced until it finishes would mean forced seeding, so it isn't done. The TV and Android apps don't ask
  with `plan=true`, so their Play copies aren't forced.

### Cause 6: a member's own finished pack episode (fixed in `cancel`)

- **What happened:** a pack cut down to one episode reads 100 % once that episode is in, so its member's Play
  `cancel` answered 409.
- **Change** (`torrents._cut_down`, `cancellable(cut=…)`, `_others_took_part`): `cancel` accepts such a pack under
  the usual rule (this account's own latest add, within 6 h).
  - It goes, with its files, only when no other account added it, joined it or has a playback position in it.
    Otherwise nothing is touched: the download stays, still seeding (review m5: removing it took a joiner's entry
    and stopped its seeding).
  - **Same 204 either way (rule 9).** What stays (the download, the library episode) is a one-bit sign that someone
    else took part, as with any shared files (SECURITY.md "Day 27: a cut-down pack's cancel").
  - A finished whole download stays the administrator's to delete.
- **Unchanged:** `DELETE ?delete_files=true` on a finished download is still the administrator's alone (the
  library rule).
- **Tests (member A/B, they fail before):** A cancels their own pack, with its files and library row; B can't (409);
  B joined it, or B has a position in it: the files are kept and A's answer is identical; a finished whole download
  still answers 409.

### The replay: what each fix would have done to the 39 presses

`replay.txt`, from `results.jsonl`. These are estimates: a timeout counts as 300 s, and the pack fix's estimate is the
first piece map that had the episode's opening in (maps at 25, 50 and 90 s), an upper bound.

| | Median | Mean | > 5 min |
| --- | --- | --- | --- |
| Measured | 62.1 s | 104.2 s | 5/39 (13 %) |
| Racing the top 3 from the press (only the swaps' known winners can be counted) | 44.1 s | 93.4 s | 5/39 |
| The pack-episode fix | 51.9 s | 80.7 s | **2/39 (5 %)** |
| Both | 44.1 s | 70.0 s | 2/39 |
| Episodes: measured → pack fix → both | 184.4 → 63.7 → 51.5 s | 175.6 → 92.3 → 66.9 s | 3/11 → **0/11** → 0/11 |

- **The pack fix removes 3 of the 5 timeouts** (presses 33, 34, 36: their openings were in by 51-92 s). Racing
  removes none of them in this data, because their alternates were never tried.
- **Racing helps the median.** Every swap cost 19-97 s, and racing would have started the winner at the press.
- **The 2 timeouts left** are press 23 (one real seed at 110 KB/s) and press 37 (one piece held for 5 minutes). They
  are what never-strand and racing are for, but there is no data on their alternates.
- **One-peer winners:** 2 of the 34 winning copies (presses 24 and 35) had ≤ 1 connected peer at their last map. Each
  press ended at "ready", so whether such a copy later stalls is not in this data. The lead's sustainability rule for
  the race needs a longer watch.
- **The targets** (≤ 2 % not playable, median under 15 s) are not reached by these fixes alone. The swarm's ramp
  (10 presses, 30-62 s) remains. Racing, which starts the second copy at the press instead of after 45 s, is the
  lever for it.

### Not done

- **The race from the press** (the lead's design, with the reserve copy and the sustainability check) is not built.
  The replay above is its estimate, and the pack fix came first as the lead asked. Building it needs app.js room, and
  the core is at 11 bytes spare.
- **The kit's fake qBittorrent** (`scripts/sandbox/fakeqbit.py`) does not model a `filePrio` undoing first/last-piece
  priority, so the sandbox can't show cause 1. It should: make the ends lose their top priority when a priority change
  lands, unless switched on again after.
- **Single-episode files before packs** (REPORT.md recommendation 6) was not looked at.

## Day 27: Back on a shared copy

A day-27 P0, found by the privacy team. Member A's Get & play added a copy, and member B's Play on the same title
joined it. When A pressed Back, the page sent `/keep`, the server paused the copy, and B's Play waited for ever. The
privacy side is in SECURITY.md "Day 27: Back on a shared copy".

- **The rule now:** Back (`/keep` and `/cancel`) pauses or removes a copy only when no other account added it, joined
  it since this account's latest add, or has a position on its file (`torrents._others_took_part`; for Back, a
  position saved since that add: merge desk review). A cut-down pack's cancel already followed this rule; the race's
  `race._ours` is stricter (no "since"). Otherwise the copy goes on downloading, and A gets the same 204. The 30-minute keep sweep (`watch.sweep_kept`) follows the same rule.
- **The force-on half:** Back also marked the copy's Play wait released (`play_released`). The wait is one per copy,
  not per account, so B's next force-on undid itself and paused the copy. A shared copy's Back no longer releases the
  wait. A resume (`_restart_claimed`, for the adder's Play again or a joiner's) clears an earlier release, so the new
  wait's force start stays on.
- **Tests:** `tests/test_d27_shared_back.py` (the A/B keep and cancel, the resume after a lone keep, the sweep, and
  the work count with caps at 1). `tests/test_cancel_guard.py` now asserts that the adder's cancel leaves a copy the
  member joined.
- **The merge result's gate** (1f13173 + this change, final image `p0keep-d27b`; `p0keep-d27` was the build before
  the "since" rule). `--only 1,2,3 --calm 6`: 3 of 3 runs on each build, 18 of 18 promises kept, 0 broken, 0 voids, 0
  WebKit wedges. One chrome drop WARN: first fragment 2.2 s after the release (over 2 s), still kept. `--only 2
  --slow-catalog 25`: kept on each build, first key → first frame 34.46 s and 34.56 s. The base gives 34.52 s, so
  that is the catalog's 25 s. Evidence: `~/.local/state/clearstream/p0keep-d27/`.

## Day 27: racing copies from the press

Race team, day 27 (2026-11-27). Round 1 from production 0e9d831; round 2 on the speed fixes (1e3a122 plus the
desk's `speed-review-on-1e3a122.patch`), gated on the merge result with fab476f. Not deployed. **Behind
`CLEARSTREAM_RACE`, off by default.** The owner's idea, with their concern "a good burst from one peer, then he
drops". Built server-side (`app/race.py`), so the page keeps one wait and app.js and the TV app are unchanged
(0 bytes). It builds on "Day 27: Get & play speed" above and doesn't repeat it.

### The flag

- `CLEARSTREAM_RACE=true` turns the race on (`Settings.race`). It is also off wherever `CLEARSTREAM_QBIT_AUTOMATION`
  is false (beta), because the race adds and removes downloads on its own.
- Off, nothing of the race runs. Every hook asks `race.enabled` first. There is no added request, no added
  qBittorrent call and no race state (`test_with_the_flag_off_no_race_code_runs_and_qbittorrent_sees_one_add`).
- So the real-download re-measure can compare on against off on production.

### What a press does with it on

1. **The press's own copy can start a race.** `/from-result` notes a new add (`race.note_add`). The first availability
   ask about it with `plan=true` (the web's Play wait; never a chooser Download) looks for partners
   (`race.pressed`). **No partner, no race:** the press is exactly as with the flag off.
2. **Up to 2 partners**, from this account's own cached lookup (PT-88b), in the play order (`race.partners`):
   - a known tier at most one apart (TIER_ORDER 2160, 1080, 720, sd), in an understood language, with someone sharing it;
   - **"unknown" quality only when far better shared:** at least 20 seeders and 5× the press's copy's (lead decision,
     ROADMAP). It may win only once its file's probe (`_probed_tier`: the video's width, or 16/9 of its height) shows
     at least the press's copy's tier. A lower probe removes it at once;
   - known tiers first, 5+ seeders first, then the play order. Never a cam. Nothing races a press whose own copy is
     "unknown";
   - a season pack's press is matched by its link, whose episode marker names the episode;
   - added through `add_result` with the member's checks (PT-60, PT-68), at the **back** of qBittorrent's queue. They
     are never moved up and never force-started: the speed fixes force only copies the page itself asks about
     (`watch.note_play_stages`), and `sweep_forced` touches only copies tagged `cs-forced`. A partner is neither
     (`test_the_speed_fixes_and_the_race_together_never_force_or_sweep_a_partner`).
   - A copy already in qBittorrent (someone's, or a library file's) is never raced or touched.
3. **The winner** (`race.judge`):
   - **A fast press pays nothing** (round 2): the press's own copy has its opening before any partner, with at least
     2 peers or seeds connected. It plays on the very ask that sees its opening.
   - Otherwise, the first ready copy that looks sustainable: at least 2 peers or seeds connected, and a rate over the
     last 10 s (at least 5 s of samples) above the file's bitrate. The bitrate is the availability answer's own rule
     (probed rate, else size over runtime; 500 KB/s when neither is known).
   - Otherwise, 10 s (`READY_GRACE`) after the first ready copy, or as soon as every copy is ready and each rate is
     known, the fastest ready copy. A press is never stranded.
   - While the race checks the press's own ready copy, its row has no `stream`, so the page says "Downloading…" with
     its speed. That is true.
4. **The losers** (`race._decide`): the runner-up is **paused as the reserve** once its opening is on disk (at most
   120 s more); any other copy is **removed at once with its data**, as Play's cancel does. The reserve goes once the
   winner is 15 min of film ahead of the play position, or 40 % in, or finished.
5. **After the win** (`race._watch`, every 5 s):
   - The winner is slower than its bitrate, with a shrinking lead, for 30 s: the reserve is resumed.
   - The winner has no peers, or under 16 KB/s, for 60 s: the reserve takes over the press. It is resumed and moved to
     the front of the queue; the play position is copied to its file; the row says "Another copy took over · Play
     picks up where you were". The dead copy is paused and kept, as Play keeps a copy on close.
   - **The hand-over copy is force-started** (the lead's call, round 3; `race._force_press`): once it takes over it IS
     the press's copy. It goes through the speed fixes' own `watch.force_now` (tagged `cs-forced`) and is recorded as
     that press's forced wait (`watch.note_play_add`, `forced`). So it is cleared exactly as the press's own copy:
     when its wait ends, by `/keep` or cancel (`play_released`), and by `sweep_forced`. `force_now` skips a stopped
     copy, so it waits up to 3 s for the resume to land. Partners that aren't handed over are never forced.
6. **One wait** (`race.rewrite`, this account's answers only): the partners' rows are left out unless the page asks
   about one, and the page's own copy's row stands for the winner. The web and the TV play the winner through the
   copy they know, and never resume the paused reserve themselves.
7. **The page's own moves still work.** A page adding a copy the race added for it gets it as its own add
   (`race.hand_over`). A press closed before a winner (`cancel`/`keep`, `race.let_go`) ends the race 5 s later unless
   the page took a partner; no Play ask for 30 s ends it too. The race's own copies go.
8. **Shutdown:** the race's tasks are drained with the speed fixes' (`watch.drain_background`).

### Rule 9

- Only this press's own adds are paused or removed (`race._ours`): this account's latest add, and no other account
  added or joined it since. A copy another member joined is left exactly as it is.
- Races are per account. Another account's ask never reads, drives or sees one.
- New state: `state._races`, `state._race_pending` (member) and `race._tasks` (server), in `app/privacy_manifest.py`.

### Tests

`tests/test_d27_race.py`, **14 tests**, using a fake qBittorrent swarm whose copies download at the speed and with
the peers each test sets (the opening is "ready" at 8 MiB). It also answers the speed fixes' force start and tags.
As on the Jetson (below), a stop clears force start, and a start waits `queuedDL` while the non-forced active
downloads fill the slots; force start moves a copy to `forcedDL`.

| Test | What it shows | Fails on |
| --- | --- | --- |
| `…three_copies_race_from_the_press_and_a_one_peer_burst_loses…` | 3 copies; partners at the back, never moved up; one row; a 1-peer 8 MB/s burst loses to a 3-peer copy; the burst copy waits paused as reserve with its opening; the third goes with its data | 0e9d831 |
| `…a_lone_copy_without_a_steady_rate_still_plays_after_the_grace` | never stranded | 0e9d831 |
| `…copies_all_ready_before_their_rate_is_known_wait_for_it` | no winner before rates are known; then the steady copy | round 1's first version (the gate's find) |
| `…a_weak_winner_resumes_the_reserve_and_a_dead_one_hands_the_press_over` | reserve resumed; then the hand-over at the viewer's position, with the server's words; the dead copy kept | 0e9d831 |
| `…closing_the_press_before_a_winner_removes_its_partners` | `keep`: the partners go | 0e9d831 |
| `…unknown_quality_and_far_tiers_never_race` | never sd, never a not-far-better "unknown" | 0e9d831 |
| `…a_far_better_shared_unknown_copy_races…[720]`, `[1080]` | it races; a 720p probe removes it; a 1080p probe lets it win | round 1 (unknown never raced) |
| `…a_fast_first_copy_pays_nothing_for_the_race` | offered on the first ask that sees its opening; one partner stays as reserve | round 1 (the fast path off) |
| `…with_the_flag_off_no_race_code_runs_and_qbittorrent_sees_one_add` | off: no race function called, one add, no other qBittorrent call, no state | round 1 (no flag) |
| `…the_speed_fixes_and_the_race_together_never_force_or_sweep_a_partner` | the press's own copy forced; no partner forced or tagged; `sweep_forced` never touches one | guard: holds on round 1 too |
| `…a_hand_over_on_a_full_queue_is_force_started_tagged_and_cleared…[keep]`, `[sweep]` | one family download holds the only slot; the winner dies; the hand-over copy goes `forcedDL`, tagged `cs-forced`, recorded as the press's forced wait; the family's download keeps its slot; the other partner is never forced; `/keep` then the sweep, or the sweep after the wait, clears force start and tag | round 2 (the force off) |
| `…b_never_sees_drives_or_loses_to_a_s_race` | member A/B: B's ask does no race work; opaque ids; the copy B joined is left alone | 0e9d831 |

Related suites with the change, the speed suite included: 252 passed (`tests/test_d27_getplay_speed.py`,
`test_d2_handoff.py`, cancel guard, play stages, queue, trackers, dead start, pack opening, stream gate, press play,
ready-ahead, PT-3/PT-5, member view, pack episodes, the privacy store scan, releases and others).

### A real qBittorrent 5.1.0 (the Jetson)

A lone `qbittorrent-nox:5.1.0-1`, capped (`--memory 1g --cpus 2`), on an `--internal` network, with the app's own
`QbitClient` (`app/qbit.py`). A 64 MiB torrent was given its first half on disk, as a reserve that stopped at its
opening. Queueing was on, with 1 active download. Everything was removed afterwards: 0 containers, 0 networks, the
folder gone. Output: `~/.local/state/clearstream/race-d27/jetson-qbit.txt`.

| Step | Result |
| --- | --- |
| Hash check of the half-file | `stalledDL`, progress 0.50 |
| Adds at the back (`top=False`) and one at the front | back: positions 3 and 4, behind the press's copy (2); front: 1 |
| The speed fixes' force start on it | `forcedDL`, `force_start` true |
| The race's pause | `stoppedDL`, progress 0.50, **force start cleared**, opening on disk byte for byte; still stopped 5 s later |
| The race's resume | **`queuedDL`, not downloading**: the one slot was taken; `force_start` false |
| topPrio after the resume | position 2 one second later (not 1) |
| Delete with files | gone from the list, its file gone; a delete without files removes the download |

- **What it changes:** a resumed reserve waits for a free slot like any back-of-queue download. That fits "losers
  never take priority" for the weak-winner resume. But on a full queue the **hand-over** (the winner died) may wait
  too, and topPrio didn't move it to the front within a second. **The lead's call (round 3): the hand-over copy is
  force-started** (above). By reasoning from these results, not a new Jetson run: the resume left it `queuedDL`, not
  stopped, so `force_now` (which skips only stopped copies) forces it. A forced copy is outside the queue's slots, as
  the forced `forcedDL` reading above and the speed team's swarm (forced, `forcedDL` within about 2 s, no family
  download queued) show, so it downloads at once without taking a family download's slot. The weak-winner resume
  stays unforced: the reserve waits its turn, as a loser should.

### Run C (round 1): the late hls.js

Round 1's gate broke promise 2 once (18.52 s). The mechanism is **unproven**. The evidence:

- **One request:** `/static/vendor/hls.light.min.js`, asked at +1.23 s, reached the app at +19.3 s and was answered in
  0.6 ms. Every other request from 12 s before the press to 20 s after it (59, taking 0 ms to 8.7 s) reached the app
  within 22 ms of the browser sending it (the browser's start against the app's access log). So not the app's event loop, not the kit's
  `throttle.py` proxy (in the path with `--bandwidth off`), and not the race.
- **Not the page:** the browser logged the request on time (+1.23 s), so the page's main thread wasn't holding it.
  At most 5 requests were in flight, under Chrome's 6 per host, so not the connection pool. The page asks for hls.js
  once (`ensureHls`), so it can't be waiting on a second fetch of the same URL. Playwright's context cache is in
  memory, so not disk.
- **It predates the race:** day 26, production's own image held hls.js about 112 s ("Day 26: a slow catalog", limit
  1). Gate `team/gate-68a263e` (no race) held it 2.0 s. Those are the only other late fetches in the saved promise
  logs. play.py lists `/static/` answers only from 1 s.
- **Not reproduced:** loading the host to 11 is against the card (load under 6). The re-gate below counts every run
  both ways.
- **Next:** Chrome's net log (`--log-net-log`) for the gate's browser, and throttle.py's connection timeline in
  `save-logs`, to see where such a request waits. The re-gate (below) caught the same class once more, with the race
  off.

### The replay: the 39 measured presses

`~/.local/state/clearstream/race-d27/replay.py` on `getplay-d27/results.jsonl`; output in `replay.txt` (round 1's
in `replay-r1.txt`). A timeout counts as 300 s. "Known copies": a copy the page started later races from the press
if these rules make it a partner. "Modelled": 2 partners drawn from the measured copies of the same kind or
category (2,000 draws), assuming independent swarms, which is optimistic.

| | Median | Mean | > 5 min |
| --- | --- | --- | --- |
| Measured | 62.1 s | 104.2 s | 5/39 (13 %) |
| Known copies (unknown copies' probe passes / fails) | 47.6 / 49.0 s | 97.8 / 99.4 s | 5/39 |
| Known copies + the pack fix | 47.6 / 49.0 s | 74.4 / 76.0 s | 2/39 (5 %) |
| Modelled by category | 28.9 s (24.2-29.6) | 57.3 s | 2.8 % |
| Modelled by category + the pack fix | 28.9 s (24.2-29.6) | 39.0 s | 0.1 % |

- **≤ 2 % not playable looks within reach with the pack fix; a median under 15 s doesn't.** The swarm's ramp in the
  copy that wins remains.
- **The unknown-quality rule** reaches presses 4 and 19 (143 and 72 sharing, against 7 and 5): 47.6 s instead of
  49.0 s, if their probes show 1080p. The data has no probe.
- **The fast path** changes no measured press (each opening took 9 s or more after the add, so the rate window was
  full already). It is for sandbox-fast presses.
- **Not modelled:** copies sharing the NAS's line.

### The gate: the merge result, flag off and on

fab476f + the speed fixes + the race, two images: `clearstream-nas:race-d27-off` (the default) and `race-d27-on`
(the same with `CLEARSTREAM_RACE=true`). Every run counted, OFF and ON interleaved, `--calm 6`. Logs:
`~/.local/state/clearstream/race-d27/gate2/`. The race engaged in every ON promise-2 run (3 copies in the sandbox's
lookup).

| Run | 1 Chrome | 1 WebKit | 2 press → frame | 3 | Load at start |
| --- | --- | --- | --- | --- | --- |
| OFF a / ON a | PASS / PASS | PASS / PASS | 4.01 / 3.80 s | PASS / PASS | 3.6 / 4.8 |
| OFF b / ON b | PASS / PASS | PASS / PASS | 4.16 / 3.88 s | PASS / PASS | 3.6 / 4.9 |
| OFF c / ON c | PASS / PASS | **FAIL** / PASS | 4.05 / 4.26 s | PASS / PASS | 5.7 (12.8 at 1) / 5.3 |
| slow catalog OFF a / ON a | | | 4.02 / 4.05 s | | 4.4 / 3.6 |
| slow catalog OFF b / ON b | | | 3.99 / 4.12 s | | 3.3 / 3.1 |

- **ON: 15 of 15 checks kept.** Promise 1: 6/6; promise 2: 5/5; promise 3: 3/3.
- **OFF: 14 of 15.** Promise 1 WebKit broke once.
- **A fast press pays nothing now:** press → first frame was 3.80-4.26 s ON, against 3.99-4.16 s OFF. Round 1 took
  6.3-6.5 s, and the 4.0-5.4 s baseline stands.
- **OFF c's break (race code not running): a request that never reached the app.**
  - WebKit asked for the library film's `seg00001.m4s` at +0.44 s, and it was "still unanswered after 357591 ms".
  - The app has no access line for it. Its HLS session made 2 segments and ended idle 75 s later.
  - It is not the documented start wedge (a seek stuck at readyState 1).
  - It is the same class as round 1's run C: one request from the browser that never or late reached the app, while
    the others did. Both were under load 11-13 from other work.
  - **Unproven** where it waited: the kit's `throttle.py` proxy (1 CPU, in the path even with `--bandwidth off`) or
    the browser's network stack. The proxy's per-connection timeline (`Throttle.conns`) isn't saved by `save-logs`;
    saving it is the next check.

### Limits

- **The player doesn't switch copies mid-film.** After a hand-over the open player stays on the dead file ("Waiting
  for the download · nothing is arriving right now") until the viewer goes back and presses Play, which picks up at
  the same time.
- **The hand-over's force start ends when the press's wait does** (the speed fixes' rule): on the next Play ask that
  sees its opening ready, or after 600 s. Past that, on a full queue, it takes the next free slot from the front.
- **The TV doesn't race:** its wait asks without `plan=true`.
- **Partners come only from this account's cached lookup** (10 min).
- **No end-to-end pack-episode race test.**
- **A held ask sees a partner win only at its whole-answer recompute** (1 s).
- **Rates come from the availability asks** (0.25-1.1 s apart during Play) and the race's own looks (5 s), through
  qBittorrent's 1 s read cache.

### Next steps

1. The real re-measure, `CLEARSTREAM_RACE` on against off (the lead's).
2. `&plan=true` on the TV's wait; a player hand-over at the same time (app.js bytes).
3. Run C's held request is pre-existing (it happens with the flag off) and goes to its own team.

### Racing: before CLEARSTREAM_RACE is turned on (merge desk review, 2026-11-27)

**Day 28:** with the engine on, the partners are engine Play copies now ("Day 28: the race and the warms in the engine"
below); item 8's queue point then no longer holds (the engine has no queue), and its bandwidth point does.

The flag ships off. The review confirmed that off costs nothing:
- every call site in `/from-result`, availability and `watch.availability` is behind `race.enabled`;
- `let_go` returns at once;
- no extra qBittorrent calls, lookups or tasks, and no change to any answer.

Each item below must be fixed, with a test, before the flag goes on anywhere.

1. **Rule 9: "plays" isn't checked** (`race.py` ~442-452 `_ours`). A partner another member streams without joining
   it (B opens the same title; `hand_media`), or one an administrator plays from Downloads, can be removed with its
   data or paused. Also refuse when `torrents._others_took_part(state, race.account, raw)`, in `_remove`, `_shelve`,
   `_wake` and `_switch`; perhaps also `_handed_media`.
   **Closed day 28** (`_ours` counts another account's saved position; not `_handed_media`, see "Day 28: the race's
   safety round"): `test_a_partner_b_streams_without_joining_is_never_paused_or_removed`.
2. **Partners and reserves leak** when a race ends without `_end`. Causes:
   - a restart or deploy mid-race;
   - `_watch`'s exception path (~558-560);
   - eviction past `RACES_KEPT` (~215-217), which can evict a live race;
   - a failed `_remove`.

   A reserve is never recorded as kept, so `sweep_kept` never collects it. Fix:
   - record KEPT when shelving;
   - drop ended races and evict them first;
   - `_end(drop=True)` on eviction and on error;
   - tag partners in qBittorrent (`cs-race`) so start-up can clean them up.

   **Closed day 28** with a journal on disk instead of a tag or a KEPT row (the engine has no tags; a KEPT row would
   let the kept-copy sweep delete a live reserve after 30 min). Eviction already ended ended races first and `_end`ed
   an evicted one on 3db0b06. `test_partners_left_by_a_restart_are_removed_and_nobody_elses_copy_is_touched`,
   `test_a_race_whose_look_fails_removes_its_partners`, `test_the_journal_names_only_the_race_s_own_copies`.
3. **`hand_over` clears another member's join claim** (~173-188; `torrents.py` ~924-925). A's re-add turns into a
   fresh real add, so B's earlier join stops counting and A's page can cancel a copy B uses. Return False unless
   `_ours`. **Closed day 28:** `test_a_page_s_add_of_a_partner_b_joined_stays_a_join_and_never_cancels_b_s_copy`
   (guard: `test_guard_a_page_s_add_of_its_own_race_s_partner_is_still_its_own`).
4. **A hand-over to another account's copy** (~665-683). `_switch` pauses A's winner and points A's press at B's
   paused copy. Bail out when the reserve isn't `_ours`. **Closed day 28** (it was NOT fixed on 3db0b06: `_wake` and
   `_force_press` refused, but `_switch` still paused the winner and repointed the press; the test fails there):
   `test_a_dead_winner_never_hands_over_to_a_reserve_b_watched`.
5. **A shelved reserve can be restarted** (~489-491 against `watch.force_now`). A force-off read before the pause
   lands after it, and qBittorrent 5.1 starts a stopped torrent. `_shelve` calls `watch.play_released(state, digest)`
   (Back's release) before pausing. **Closed day 28** (`play_released` alone doesn't stop a force-off in flight; the
   pause is repeated once the calls in flight land; on the engine, a tunnel change no longer unpauses it):
   `test_a_force_start_switch_off_in_flight_never_restarts_the_shelved_reserve`,
   `test_a_tunnel_change_keeps_a_paused_engine_copy_paused`.
6. **Race task exceptions are never retrieved** (~131-139). Reuse `watch._background`'s callback. The live `_watch`
   loop also makes `drain_background` always wait its 2 s. **Closed day 28:** `test_a_race_task_s_error_is_logged`,
   `test_shutdown_never_waits_on_a_live_race_look`.
7. **Back after a win doesn't reach the winner** (~694-700 `let_go`). Forward to the winner: `play_released`, then
   pause it if `_ours`. **Closed day 28** (worse than listed: Back on a winning page's own copy made the race hand the
   press over to the reserve and force-start it): `test_back_after_a_win_reaches_the_winner` (3 cases).
8. **Load and slots.**
   - Per press: 2 more adds, 3× the stream checks, and a 5 s watch.
   - Partner magnets count toward PT-68's cap.
   - N members pressing at once means N forced copies and 2N partners on one line.
   - Partners queue behind family downloads, so "never take a download slot" holds only while the slots are full.

   **Day 28: measured, not changed** (notes only; "Day 28: the race's safety round", the shared line).
9. **Notes:**
   - the flag-off test checks the kinds of qBittorrent call, not their count;
   - hand-over entries skew the day-22 stage metrics;
   - `_force_press` marks a copy forced even when the call failed.

## Day 27: the greedy layer (before the press)

Greedy team, day 27 (2026-11-27), from integrated tip eea2973. Built behind `CLEARSTREAM_GREEDY` (off by default), not
deployed. Code: `app/greedy.py`; tests: `tests/test_d27_greedy.py`. Evidence: `~/.local/state/clearstream/greedy-d27/`
(`results.jsonl` with every swarm run, `bin/` with the swarm's scripts, and `gate/`). The product choices are ROADMAP "Lead
decisions" rows of 2026-11-27.

### The mechanism, checked first

Tonight's real re-measure (`~/.local/state/clearstream/getplay-d27b/results.jsonl`, 16 presses, read only) splits each
press:
- **The lookup** answered in 0.01-0.48 s. There's nothing to win before the press.
- **Add → first byte** (qBittorrent's processing, metadata, the first peers) took 2.3-16.7 s, median about 6 s.
- **First byte → ready** took the rest: 6-50 s, and more where one opening piece sat with a slow peer (`held`). At 25 s
  most copies had 1-4 MB/s coming in while their first piece was still missing.

So a warm of metadata or peers alone can win at most the ~6 s before the first byte. Only fetching the opening itself
moves the part the press waits for. A warm starts the clock earlier; it doesn't free a held piece (the race and the
deadline engine are for that).

### What it does

**The sheet's warm.**
- **Trigger:** a member's Play lookup of a title (`/releases` with `play=true`, which the opened sheet already sends, or
  `order=true` from the TV) answers with a copy Play would take now (`greedy.eligible`: the first of `play_order`, every
  source answered or a well-shared copy that starts without converting). It is never a season pack's episode.
- **The add:** the copy is added tagged `cs-warm`, into `<save path>/.cs-warm/<slot>` (8 slots in turn). Since the
  presence team (day 27) it is added stopped and then force-started, so it holds none of qBittorrent's 3 download slots
  (the desk's item 6 below); `tend` force-starts one whose call missed.
- **The cap:** it fetches until `downloaded` reaches `CLEARSTREAM_GREEDY_WARM_BYTES` (64 MiB). Then
  `torrents/setDownloadLimit` holds it at 16 KiB/s, which keeps its peers.
- **When it goes:** with its files, 180 s after the member's last ask about the title (`SHEET_TTL`).

**The next episode's warm.**
- `/display` already works out whether the next episode is on the NAS (`next_status`). When it says "missing", the layer
  notes what the member plays (`Greedy.watching`).
- Within 10 minutes of that episode's end (`NEXT_LEAD`), a progress save starts the next episode's warm. Its lookup runs
  as that member (`ReleaseFinder` with the account, `ASKING` set), the same as their own Play would.
- It goes 180 s after the playing episode's last save (`NEXT_IDLE`), when the member stops watching.
- One warm per member: the newest replaces the last.

**The press** (`torrents._warmed`, called by `add_result` before its presence check) adopts its member's own warm. The
data moves into the save path (`setLocation`, a rename on one disk, waited for with fresh reads), the limit is lifted
and the tag removed. Nothing more is added, and the copy is that member's add like any other (`joined: false`, its
audit row, its cancel). Adoption took 0.13-0.45 s on the swarm. Adopted, its force start goes off and it moves to the
front of the queue (`topPrio`), as a Play add: the Play wait then force-starts it under its own `cs-forced` tag.

**Housekeeping.** Start-up removes every `cs-warm` torrent with its files (`greedy.sweep_left`, retried while
qBittorrent doesn't answer), with the flag on or off, wherever Clearstream runs qBittorrent (not beta). Warms are hidden
from every answer whatever the flag (`hidden_tag` is always set). **Rollback:** set `CLEARSTREAM_GREEDY=false` and
restart; the start-up sweep removes what was left. Each round of `tend` also removes a `cs-warm` torrent no warm tracks
(a removal or an add that failed half way). Both remove only a `cs-warm` torrent saved under `<save path>/.cs-warm/`
(`greedy.in_warm_folder`; merge desk review, reachable with the flag off): a family download someone tagged `cs-warm` by
hand in qBittorrent's own UI is never removed with its files. Nothing is kept past an hour (`MAX_AGE`). On beta (`qbit_automation`
false) there is no layer at all (`greedy.of` is None).

### Privacy (card rule 9)

- **No answer shows it.** With the flag on, `QbitClient.hidden_tag` leaves every tagged torrent out of `torrents()`:
  Downloads, availability, the library's downloading rule and the stall fallback all read that. The library scan skips
  dot-folders (`indexer._walk`), so a warm's partial file never becomes a media row. Only `tagged()` reads warms.
- **The adds can't meet one.** In one qBittorrent a copy is one torrent, so two members' warms of the same copy can't
  both be kept. Whichever one is kept, the other member's press time would tell them that someone else had opened the
  title. So the household's newest Play lookup holds the warms (the presence team's rules, day 27; before them, a warm
  existed only while its member was the only one browsing, with a 120 s quiet window):
  - another account's Play lookup (`/releases` with `play` or `order`, not a prefetch; `Greedy.browse`) removes every
    warm, whatever it warmed, and drops every other account's start. The removal runs in the background, so the lookup
    never waits on it;
  - a warm starts at its member's own Play lookup, whoever browsed before, unless another account holds one;
  - an add (`add_result`, the pasted-magnet and upload routes) removes a warm of its own copy, and does the same
    qBittorrent work when there is none (a dummy removal); a server add (ready-ahead, Follow) removes just that copy's;
  - a warm lost to another account's Play lookup starts again 5-20 s later (`RETRY`, jittered), once no other
    account's warm is there, while its member may still press. A start never removes another account's warm.
- **What is left:** one member can tell that someone else opened a title while they had one open, never what. The
  numbers are in SECURITY.md "Day 27: presence channels (owner-permitted, mitigated)".
- **Tests that count work, caps at one** (`SLOTS` 1):
  - B's work, a lookup and a press, is the same whether A warmed this film or another: one removal and B's own warm,
    adopted at the save path, never A's and never a join;
  - another member's prefetch or plain lookup leaves a warm; their Play lookup takes it
    (`tests/test_d27_presence.py` has the presence team's tests);
  - neither the administrator's Downloads and availability nor a member's list a warm. The test also switches the
    hiding off to show its own check would see the warm.
  - `_lost` and `_watching` keep one entry per account, which only ages out, so one member's activity can never push
    another's out.
  - `app/privacy_manifest.py` lists the layer's stores.
- **Re-adding the same copy** right after a removal was accepted by the real qBittorrent 5.1.0 at once, both times
  (`readd` runs), and its press was cold-equivalent (36.4 and 59.4 s).

### Measured on a private swarm (the Jetson)

**The swarm.**
- Three real `qbittorrentofficial/qbittorrent-nox:5.1.0-1` containers on an `--internal` network with no route out:
  a seed at 2 MB/s, a slow seed at 16 KB/s (it reproduces the held opening piece), and the leech.
- DHT, PeX, LSD and UPnP were off. Each container was capped at `--memory 1g --cpus 1`.
- Removed afterwards, network and folder included.

**The film.** A random 400 MB single-file "film" with 1 MiB pieces, added by magnet (metadata included, as the local
index's copies are).

**The driver.** `bin/drive.py` ran this tree's own `QbitClient` and `Greedy` (add, `tend`, `claim`) in the CI image.
Ready means Play's readiness on that file: the first `READY_BYTES` (24 MiB) and the last 1 % on disk. The Jetson's load
was 3.3-8.8 while CI ran.

**Not modelled.** The VPN's latency and peer discovery are missing, so cold add → first byte was 2.6-4.6 s here against
production's ~6 s.

| Press after | Runs: press → ready | Median |
| --- | --- | --- |
| nothing (cold) | 71.63, 62.49, 70.62, 72.25, 71.53, 22.52 s | **71.1 s** |
| a 10 s sheet warm | 18.99*, 40.31, 42.64, 51.35 s | **41.5 s** |
| a 30 s sheet warm | 5.67*, 33.89, 1.40, 6.61 s | **6.1 s** |
| a 90 s warm (the next episode's case: started minutes before the end card) | 5.56, 0.46, 0.35 s | **0.46 s** |
| a 10 s peers-only warm (`CLEARSTREAM_GREEDY_WARM_BYTES=0`) | 61.90*, 70.78 s | 66.3 s (no gain) |

Notes on the table:
- \* These runs came before the adoption fix: their wait for the move read qBittorrent's one-second cached list, which
  added ~0.9 s to the press. All runs are counted.
- **The 33.89 s run:** the opening was in at the press, but one tail piece sat with the slow seed (head 24/24, tail
  3/4). That is the held-piece cause again.
- **What to expect in production:** a sheet warm should win about the time the member spends on the sheet, and more when
  a held piece clears in that time. The next episode's warm should make "Next episode" ready at once, as the 90 s runs
  were. This rests on n = 3-6 per row, on a swarm without the VPN.

### Gate (image `clearstream-nas:greedy-d27`, eea2973 plus this change, flag off)

Every run is counted:

| Run | Result | Load notes |
| --- | --- | --- |
| `--only 1,2,3 --calm 6` a | 3 kept | 2: press → first frame 3.72 s, taken at load 11.4 |
| `--only 1,2,3 --calm 6` b | 3 kept | 2: 3.51 s; 3 taken at load 8.3 |
| `--only 1,2,3 --calm 6` c | **void** | My session was interrupted: SIGTERM before promise 1 ran; nothing was checked |
| `--only 1,2,3 --calm 6` d | 3 kept | 2: 3.70 s; 1 drop/chrome and 1 drop/webkit taken at load 8.2 |
| `--only 2 --calm 6 --slow-catalog 25` | kept | press → first frame 3.69 s; the kit's WARN "first key → first frame 34.93 s" (first key → press 31.24 s) |

- No WebKit start wedge or first-append silence was seen in the three counted runs.
- The slow-catalog WARN is the 25 s catalog rule's own. Other builds under the same rule show first key → frame
  34.1-34.6 s (`race-d27/gate2`, `getplay-d27-speed/gate-review`).

The flag was off for the gate. A sandbox run with it on is next (below).

### Validation

`tests/test_d27_greedy.py`, 11 tests, in the CI image `clearstream-nas:release-66d16c9` (`--ci`):
- **Before** (tip plus only the importable pieces: the module, the flag and the client calls, no hooks): 8 fail, for the
  behavioural reason ("before: a lookup never added anything", no warm for A, nothing looked ahead). The 3 that pass are
  the flag-off proof, the restart sweep and the scan check.
- **After:** 11 pass.
- **The flag off** (`test_with_the_flag_off_…`): a Play lookup adds nothing. The press is exactly `add` + `topPrio` at
  the save path with no tags. Nothing is hidden, and there's no `state._greedy`.
- **Related files:** 343 passed, 0 failed, among them the engine router's signature test (the warm has its own
  `QbitClient.add_tagged`, so the engines' interface is unchanged), `test_platform_privacy_caches`, the torrents,
  ready-ahead, Follow, pack, play-now and day-27 files.

### Limits and next steps (ranked)

1. **A sandbox gate with the flag on** (`CLEARSTREAM_GREEDY=true` through the kit's env), then the owner's beta, before
   production. The kit's fake qBittorrent needs `tags`, `setLocation` and `setDownloadLimit`, as `tests/test_d27_greedy.py`'s
   `GreedyQbit` has.
2. **Season-pack episodes aren't warmed.** Their file selection reads the press's own audit row (`pack_pick`), so a warm
   would fetch the pack's first file. Pack presses are the slowest (129 s on average), so this is the next win. It needs
   the warm to select its episode's file the way `select_when_ready` does.
3. **The trickle starts at a byte count, not at readiness.** A tail piece still held when 64 MiB is in arrives at
   16 KiB/s until the press (the 90 s runs had their tail by then). Limiting only once Play's opening is in would need
   the piece map in `tend`.
4. **The sheet's close isn't seen.** The page sends nothing when the sheet closes, so a warm lives 180 s after the last
   ask. A close beacon would cost app.js bytes.
5. **Two people browsing at once get no warms** (the privacy rule). With a household of a handful it should be rare;
   the activity log could count it once the flag is on.
6. **Jellyfin** mounts `/downloads` too. Whether it skips `.cs-warm` (a hidden folder) wasn't checked.
7. **Bandwidth:** at most one warm per member at a time and none alongside another browser, each ≤ 64 MiB plus
   16 KiB/s. Global transfer speeds (the admin's) include a warm's.


### Greedy: before CLEARSTREAM_GREEDY is turned on (merge desk, 2026-11-27)

**Day 28:** with the engine on and taking warms, a warm is an engine warm ("Day 28: the race and the warms in the
engine" below): items 3, 5 and 6 hold there by construction (a lease instead of the sweep; no queue; any delete takes
a warm's files), and item 7's `greedy_warm_bytes=0` fetches the first piece and the tail guess.

**Status after the presence team (day 27, `tests/test_d27_presence.py`):** items 3, 4, 5 and 6 are fixed, each with a
test that fails before; item 2 is SECURITY.md "Day 27: presence channels (owner-permitted, mitigated)". Items 1 and 7
are open.
- **3:** removals run as no account (`greedy._neutral`); a failed one leaves a tagged row that `tend` removes again
  (`_untracked`, on a fresh look under the lock), and `claim` removes an untracked copy of its hash before the add.
  Tests: `test_a_warm_whose_removal_failed_is_removed_again_and_never_fails_another_member_s_press` (before: 422
  "Fails." on B's press), `test_a_member_whose_changes_qbittorrent_refuses_still_removes_another_s_warm`.
- **4:** `greedy.of` is None without `qbit_automation` (`test_beta_never_runs_the_greedy_layer`).
- **5:** `hidden_tag` whatever the flag, and the start-up sweep whatever the flag (`greedy.service`; rollback above).
  Not a removal at shutdown: start-up covers a restart, a crash and a flag turned off alike. Test: the flag-off test in
  `test_d27_greedy.py`.
- **6:** added stopped, then force-started; adopted, force start goes off and `topPrio` gives it Play's queue place
  (`test_a_warm_is_added_stopped_and_force_started_so_it_holds_no_download_slot`). A forced warm still shares the
  link's bandwidth for its opening (at most `greedy_warm_bytes`, then 16 KiB/s).

1. **Jellyfin (not a blocker; lead, 2026-11-28).** Jellyfin is only an optional compose profile (`profiles:
   [jellyfin]`) and has never been started in production. If someone enables that profile, add a one-file
   `.cs-warm/.ignore` first: compose mounts the downloads folder into Jellyfin read-only at `/media/downloads`, and
   nothing here checked Jellyfin's ignore rules. Clearstream's own Library scan skips dot-folders (`indexer._walk`).
2. **Rule 9:** the known channel recorded in SECURITY.md "Day 27: the greedy layer's known channel". The lead decides
   before it goes on.
3. **A warm can be left hidden and untracked** (`greedy.py` ~299-311 `_drop`). The warm is popped before the delete,
   and a failed delete (`QbitReadOnly` from a beta account's browse, the breaker, a timeout, `GONE_WAIT`) is
   swallowed; so is an add that raises after qBittorrent accepted it (~230). The hidden copy then downloads whole. A
   press of that copy gets "Fails." (422), which shows *what* another member opened. Fix:
   - delete in a neutral context;
   - keep failed hashes and retry them in `tend`;
   - `tend` removes tagged rows not in `_warms` or `_starting`;
   - `claim` also checks `_rows()` for an untracked tagged copy.
4. **Beta (`qbit_automation=false`) with greedy on** (`main.py` ~149-155). `hidden_tag` is set and `offer` spawns, but
   `run_forever` never runs: warms are never limited or expired. `of()` must return None unless automation is on.
5. **Turning the flag off after it was on shows the leftover warms** in Downloads, availability and `/api/torrents`,
   still downloading into `.cs-warm/`. Remove every warm at lifespan shutdown, and document the rollback: one restart
   with the flag on, or delete everything tagged `cs-warm`, before setting it false.
6. **A warm holds one of qBittorrent's 3 active-download slots.** A later ready-ahead or Follow add waits with nothing
   visible ahead of it. Add warms outside the queue limits, or only while a slot stays free.
7. **Minor:**
   - Members' transfer speeds and `system.volume_usage` include warms (`torrents.py` ~365); subtract them, or fix the
     docs.
   - `_adopt` (~282-289) goes on when `MOVE_WAIT` expires, leaving the film in `.cs-warm/`, and can then delete files
     without `shares_files`.
   - Adopting skips PT-60 and PT-68 for the member's own magnet (`torrents.py` ~1017).
   - `_next` calls `releases.find` outside `search_slot` and `starts_search`, so its public fan-out bypasses the caps.
   - `Greedy._tasks` aren't drained at shutdown.
   - `greedy_warm_bytes=0` still downloads at full speed for the first 2 s.
   - NITs: test_playnow_queue's `_add` fake lacks `tags=`; a member's upload named `.cs-warm` gets 409.

## Day 27: the partner copy, held state and the add's force start

Partner team, day 27b (2026-11-27), from the integrated tip f4b6b99. Not deployed. It works from the real-download
re-measure on production 229a4cd (`~/.local/state/clearstream/getplay-d27b/REPORT.md`, 39 presses, sections 2-4).
Each symptom's mechanism was checked in the code before anything was built; item 3's was also checked on a real
qBittorrent 5.1.0 (the Jetson; output in `~/.local/state/clearstream/getplay-d27b-partner/`).

### 1. The partner copy is picked by health (`releases._play_key`, `play_rank`)

- **Mechanism: confirmed, as the brief said.** `playCandidates` (app.js) took the Recommended copy, then sorted every
  other copy by `startCost`, then size. Seeders never counted, so the smallest copy became the partner: 6 of 23
  partners had 1 listed seeder (presses 6, 7, 32, 36, 38, 39). The same sort put a cam or a foreign-audio copy ahead
  of a well-shared one when it was smaller (a test shows a 0.5 GB cam ranked second).
- **Why not server-side ordering alone:** the page re-sorted the whole list itself, so no order the server sent could
  reach it. The only lever left without a page change was hiding copies, which would also hide them from the chooser.
- **Change:**
  - `releases.group` gives every copy in the answer a `play_rank`: the Recommended copy first, then `_play_key`.
  - `_play_key`, in order: watchable audio first, then not a cam, then at least `WEAK_SEEDERS` (10, the healthy-copy
    rule's line) before a weak copy. After that, as before: start cost (no converting, up to 1080p), then size.
    Weak copies go best shared first.
  - `playCandidates` sorts by `play_rank` and no longer sorts by size itself, which paid for most of the page change
    ("Bytes and privacy" below).
  - The TV's `play_order` (`entertainment.play_order`) and the race's partners (`race.partners`, behind
    `CLEARSTREAM_RACE`) follow the same rank, so the rule lives in one place.
- **A third copy replaces the slower of two slow ones** (app.js, the swap loop):
  - Press 29: two copies at 8-170 KB/s, both "moving". The page kept both for 5 minutes and never tried the third,
    which won the baseline's press.
  - Now, when the copy started alongside a slow or held one is judged slow or held too, and the first is still slow
    (under 400 KB/s) or held, the third copy starts "in its place". The slower of the two, by download speed, is let
    go: kept paused with its data (`/keep`), never cancelled. A first copy that has come along since keeps its
    bandwidth: no third copy. At most 2 copies at once and 3 in all, as before.
  - The words: "Copy 2 is slow (30 KB/s), so copy 3 of 3 is starting in its place…", about the copy let go.
- **The race (`app/race.py`, off by default)** replaces this path when it's on: it starts its partners from the press
  in the same `play_rank` order and keeps one wait for the page. With the race on, the page's own alongside and
  third-copy logic still runs on the copy the page knows. The two don't fight: a copy the race added comes back to the
  page as its own add (`race.hand_over`).
- **Tests:** `tests/test_d27b_partner.py` (the rank, and the answer carries it), `tests/gp_stuck.cjs` 4c (both orders:
  copy 2 or copy 1 is the slower), `tests/press_play.cjs` (the page follows `play_rank`, not size; three adds when
  every copy crawls). All fail before. A guard, `gp_stuck.cjs` 4c "no third copy while the first … has come along",
  holds before and after.
- **Changed tests:** `press_play.cjs` "copies that start soonest" became "the server's order"; the rule's cases are in
  Python now. `gp_stuck.cjs` 4 closes at 85 s, before the third copy's turn. `test_d27_tv_get_play.py`'s fixture
  carries ranks.

### 2. `held` no longer survives a cancel and re-add (`partial.forget`)

- **Mechanism: confirmed, more precisely than suspected.**
  - `partial.opening` keeps each file's head and the time it last grew (`gate.openings[hash]["grew"]`).
  - A re-added copy's first look compares its head with the old copy's. When both are 0 (press 26 was stopped 31 s
    in, before piece 0), the head never "grew", so the old time stood. The new copy read `held` as soon as anything
    arrived (920 B/s, 3.5 s after the add in press 27).
  - Nothing removed the entry on cancel; it lives until 64 later downloads push it out.
- **Change:** `torrents.add_result` calls `partial.forget` after every new add (not a join), for Play, ready-ahead,
  Follow and the race. It drops that hash's opening, its stuck-piece clock (`Pieces._first_gap`, `_nudged`), its
  piece map and its probe failures. A lookup or read from the earlier add may still be in progress. The gate
  invalidates its coverage as described below.
- **Tests:** `test_a_copy_cancelled_and_added_again_is_not_held_at_once` goes through the real cancel and re-add: held
  at 31 s; cancelled; re-added an hour later; not held 3.5 s later (before: held); held again after its own 30 s. Also
  `test_a_re_add_forgets_the_stuck_piece_clock_and_the_old_map`.

**14 December follow-up, removal during a read.** A `pieceStates` 404
can come from the old holder during hand-over. The opening engine's
404 still routes to qBittorrent. If the routed call returns 404, discard
the map immediately. A body already in progress gets up to two more
lookups, 250 ms apart, through the current routing decision. No bytes
from the discarded map may be sent in the meantime. A confirmed miss
ends the body at INFO without a hash, filename or traceback. Background
refreshes invalidate immediately and log a missing map at INFO. A
missing map does not put the gate into its freeze fallback.

Each download's lock counts both active and queued lookups. An
`asyncio.Lock` can appear unlocked while its next waiter is waking.
Keeping the same lock through that interval prevents an older 200 from
overwriting a newer 404. A missing map or a new add also advances the
lock's generation. Check it when a lookup returns, after a stuck-piece
restart, and before and after each disk read. If a concurrent refresh
revokes a contiguous range, recheck the map at the first unsent byte.

Run `python -m pytest -q tests/test_d8_words.py tests/test_piece_map_removal.py`
with Python 3.12. On a006d3ba an uncached removal logged an error, an
expired map served 4,096 stale bytes and a refresh retained the stale
map. On 663e7503 a single 404 ended the response even during hand-over.
The revised gate passed the following forced interleavings with fake
transports and generated bytes.

| Scenario | 663e7503 | Revised gate |
|---|---:|---:|
| Direct 404 followed by 200, bytes sent | 0 / 4,096 | 4,096 / 4,096 |
| Engine takes over during a qBittorrent request, bytes sent | 262,144 / 524,288 | 524,288 / 524,288 |
| 404 while draining the first chunk, stale bytes sent | 262,144 | 0 |
| 404 during the second disk read, stale bytes sent | 262,144 | 0 |
| Delayed 200 after a queued refresh and a later 404 | overlapping requests, old map restored | serialized, no map |
| Re-add during a successful lookup or refresh | old map accepted | old map rejected |

**Replacement during the 404 retry.** A new map can describe a different
file at the same path. Before serving each newly verified range, the gate
compares the device and inode of the open descriptor with the current path
off the event loop. If the path disappeared or changed, the response ends
at the last verified byte. Reopening in place would splice two copies into
one response. The generation check still runs between chunks and after
each disk read.

The two-piece regression replaces the file during the retry, calls
`partial.forget` and returns a complete map. On c8136c8c the response
included 262,144 zero bytes from the unlinked copy. The corrected reader
delivers just the first 262,144 verified bytes. The same-file hand-over
above still serves both pieces.

**Validation on 6e7e8aee, x86 desktop, Jetson offline.** The isolated
Python 3.12 CI image passed 135 checks, including privacy and the
hand-over and removal races. All five FFmpeg cases skipped in CI passed
with generated media in the app runtime. An HTTP transport probe matched
a006d3ba for 403, 409, 500, 503 and timeout responses, each with and
without cached coverage. All ten matched on exception, request count,
bytes delivered and freeze state. Ruff passed on all changed Python files.

The sandbox used the cached 2e7cd1d runtime with matching Dockerfile
and dependencies. All 168 tracked application and TV files matched
the checkout by SHA-256. Promise 2 passed all six playback checks with
`--only 2 --slow-catalog 25 --wait-slot 3600`. Times below are seconds
from press to first frame, excluding the rights prompt. Both runs used
generated media on a busy desktop. These browser runs cover round 2,
before the additional file identity check.

| Configuration | Main | Delayed Chrome | Delayed WebKit |
|---|---:|---:|---:|
| Deadline engine, greedy and race enabled | 4.48 | 17.50 | 15.41 |
| Defaults, flags off | 4.99 | 12.17 | 13.66 |

Deploy the NAS app only. No engine image change is needed.

### 3. Play's own add is force-started in the add (`play` on `/from-result`)

- **Mechanism: confirmed.** The speed fixes forced the copy in the background after the first `plan=true` ask, so
  that ask (0.05-0.5 s) saw `queuedDL`. `/from-result` couldn't do it itself: Play's add and a chooser's Download send
  the same body.
- **Change:**
  - The page's Play add sends `play: true` (`addRelease(r, true)`, the same call as the chooser's, which omits it).
  - `/from-result` then adds the copy with qBittorrent 5.1.0's own add fields `forced=true` and `tags=cs-forced`
    (`qbit._forced`). It records the wait as forced (`watch.note_play_add(forced=True)`), so no ask forces it again.
  - Its release is unchanged: `play_released`, the wait's end and `sweep_forced`.
  - Never for a chooser Download, ready-ahead, Follow, the race's partners, the TV or Android (none send `play`). Never
    on beta (`watch.forcing`: `CLEARSTREAM_QBIT_AUTOMATION` off), nor through the opening engine's router, which has
    no force start.
- **Measured on a real qBittorrent 5.1.0** (the Jetson, `--network none`, 1 download slot held by another download,
  6 runs each, `jetson-forced-add.txt`):

| Way | First read after the add | Out of the queue |
| --- | --- | --- |
| Before: add, then setForceStart 0.32 s later (the first ask) | `queuedDL`, not forced | 0.69-1.11 s (median 0.87 s) |
| Now: `forced` and `tags` in the add | `forcedMetaDL`, forced, tagged | at the first read, 3-4 ms |

  - The other download kept its slot in all 12 runs.
  - **The saving is the queue part of `queued_s`: about 0.9 s per press.** The file check after the metadata
    (`checkingResumeData`, still phase `queued`) and the 1 s read cache are unchanged. Production's remaining
    `queued_s` (median 1.9 s) should drop to about 1 s; the next real re-measure says.
- **Tests:** `test_plays_own_add_is_force_started_in_the_add_and_released_when_ready` (fails before: an add without
  `forced`), `test_a_chooser_download_is_never_force_started`, `test_beta_never_forces_plays_add`, and `gp_stuck.cjs`
  4d (the page sends `play`).
- **Limit:** a qBittorrent older than 5.0 ignores the add's `forced`, and the first ask no longer forces it. Production
  and beta run 5.1.0.

### 4. "Ready" and the HLS start agree for an MP4 (`partial.first_segment_bytes`)

- **Press 5:** the winning copy (an MP4 with 4 MiB pieces) read ready with exactly 8 MiB on disk (pieces 0-1, its
  moov) and piece 2 missing and held. `/hls?start=0` answered at once, but its first playlist answered 503 "Playback
  is still buffering" after 8.8 s (HLS_START_TIMEOUT).
- **Why they disagree:** "ready" counts bytes. It wants the opening (15 s at the film's average bitrate, at least
  `MIN_START_BYTES`, 8 MiB) and the index. A copied HLS start counts keyframes: its first segment ends only at the
  first video keyframe at 2 s or later (`HLS_SEGMENT_SECONDS`), and the first playlist waits for that segment. When
  that keyframe lies past the opening (a long GOP, or an opening above the average bitrate), ffmpeg waits at the
  first missing piece through the gate, and the playlist times out.
- **Reproduced with production's ffmpeg 5.1** (the release image, the app's own gate and `start_hls`; a 60 s 720p
  film at 4 Mbit/s, its moov and the given head on disk, 4 MiB pieces):

| GOP | Its first keyframe at 2 s or later | Head on disk | Ready (before) | First playlist |
| --- | --- | --- | --- | --- |
| 2 s | 1.4 MB | 8 MiB | yes | 200 in 0.1 s |
| 10 s | 5.6 MB | 8 MiB | yes | 200 in 1.6 s |
| 20 s | 10.7 MB | 8 MiB | yes | **503 after 8.0 s** |
| 20 s | 10.7 MB | 12 MiB | yes | 200 in 1.6 s |

- **Not confirmed for press 5's own file.** It was cancelled with its data, and production's logs from then are gone
  (the 23:03 deploy restarted the app). Its piece 2 missing at ready fits this class exactly; its GOP is unknown.
- **Change:**
  - `readiness` (and `opening`'s recompute after the probe) wants `opening_bytes`: `start_bytes`, and for an MP4
    never less than `first_segment_bytes`.
  - That is read from the moov once it is on disk (the tracks' `stts`, `stss`, `stsz`, `stsc`, `stco`/`co64`): the end
    of that first keyframe and of the sound up to it, plus `SEGMENT_MARGIN` (256 KiB).
  - Kept per file (`_segments`, in the privacy manifest as household, as `_ranges`). An MKV, an AVI, or an MP4 whose
    moov isn't there yet or can't be read keeps the bytes rule alone.
  - A short-GOP film's need is unchanged (8 MiB in the 2 s case).
- **Tests** (all fail before):
  - `test_a_long_gop_mp4_is_not_ready_before_its_first_segment_can_be_made`: a synthetic 20 s GOP MP4, in CI.
  - `test_a_file_without_a_readable_index_keeps_the_bytes_rule`.
  - `test_ready_means_the_hls_start_answers_its_first_playlist[8, 12]`: the table's 20 s case, with production's
    ffmpeg. Ready only at 12 MiB, and then the playlist answers. CI has no ffmpeg and skips it; run it with
    `scripts/sandbox/pytest-ffmpeg51.sh` without `--ci`.
- **Limits:** MKV copies can have the same gap (their Cues give the keyframes); not built. A resume from a position
  is unchanged: "ready" is about the opening at 0.

### 5. Press 36's `index_s` equal to `head_s` (looked at; nothing changed)

- **Cause, from the code:** `moov_range` finds an MP4's moov by walking the top-level boxes from byte 0. The first
  headers (`ftyp`, then the `mdat` size) are in piece 0, which a slow peer held until about 170 s. So the app could
  know where the moov was only once piece 0 came, though the moov itself (the tail) was on disk by 25 s.
- `index_s` means "the app could see the index on disk", not "the tail arrived". It costs nothing: ffmpeg needs piece
  0 first anyway. The REPORT's guess (the index is noted only with the head) was close.

### 6. The opening engine's slower start in the kit (looked at; the mechanism doesn't fit)

- **The lead's lead:** press → ready was 7.6 s with the engine against 4.1 s with the fake qBittorrent. At first
  bytes the engine reports a ramping 0.4 MB/s, so `start_bytes` might have sized the opening at 24 MB from that speed.
- **What the app's own stage lines show** (phase 2's gate, `~/.local/state/clearstream/engine-phase2-d27/gate/*/
  sandbox-logs/eng27g-app.log`):

| Run | Ready (s after the add) | `need_bytes` at ready | `head_bytes` at ready | `got_bytes` at ready | `gap_s` |
| --- | --- | --- | --- | --- | --- |
| engine 1 / 2 / 3 | 7.6 / 7.4 / 6.5 | 8 MiB each | 8.4 / 13.4 / 9.4 MB | 22.8 / 24.5 / 19.0 MB | 1.3 / 2.0 / 1.8 |
| fake 1 / 2 / 3 | 3.2 / 3.2 / 3.0 | 8 MiB each | 9.2 / 9.2 / 8.4 MB | 6.2 / 6.2 / 6.5 MB | 0.1 / 0.0 / 0.0 |

- **So the opening was 8 MiB, not 24, when it was ready.** The engine had already fetched 19-25 MB, two to three
  times the opening, while the opening itself was still coming. The time went to the piece order, not the size.
- **The "24 MB" in the first-bytes line** is the size before the probe: the film's bitrate is unknown until 6 MiB of
  its head are in (`PROBE_START_BYTES`). The fake's line says "4.8 MB of the 24 MB it needs" too.
- **The speed rule couldn't cause it here:** the kit's film plays at about 262 KB/s (8.4 MB = "you can watch up to
  0:32"), so 0.4 MB/s already passes `SPEED_MARGIN` (301 KB/s), and the need is 8 MiB.
- **Not built.** The next check is the engine's own: which pieces it fetched in the first 7 s, against its deadline
  set (the head, then the index). Its log in those runs doesn't list pieces.
- **A real risk, but a different one:** a momentary speed reading under the film's bitrate × 1.15 makes the need
  jump from 8 to 24 MiB at that ask (on-2's first-bytes line read 0.0 MB/s). It was not seen at ready in these runs.

### Bytes and privacy

- **app.js:** 160,796 of 162,000 served gzip (base 160,827: 31 fewer), 134,095 Brotli (base 134,081: 14 more, of
  1,105 spare).
  - What paid for it: `playCandidates` no longer sorts by size itself, `addRelease` moved next to `pressPlay` and
    takes `play`, `quickCopy` replaced two copies of the "well shared and quick to start" check, and one
    developer-console string got shorter.
- **Rule 9:** no new channel and no new shared state.
  - `play_rank` is computed from the asking member's own lookup answer.
  - `partial.forget` runs only on a new add of a hash nobody has in qBittorrent, so it removes nothing another
    account reads.
  - The add's force start is the copy's own, as the speed fixes' was, one ask earlier.
  - `_segments` (item 4) holds a library file's own facts, the same for every member (`[library file]`, as
    `_ranges`).

### The gate: the merge result (f4b6b99 + this change)

Every run counted, `--calm 6`, logs in `~/.local/state/clearstream/getplay-d27b-partner/gate/`. Two builds:
- v1, the first image;
- v2, the final one, which adds the "first still slow" check and the engine router's qBittorrent-only `forced`.

The base is production's `release-1c271c4`: the same `app/` as f4b6b99.

| Run | 1 Chrome | 1 WebKit | 2 press → frame | 3 | Load at start |
| --- | --- | --- | --- | --- | --- |
| v1 a / b / c | PASS ×3 | PASS ×3 | 5.71 / 7.78 / 4.02 s | PASS ×3 | 4.3 / 6.4 / 4.1 |
| v1 slow catalog (25 s) | | | 3.95 s | | 4.7 |
| **v2 a / b / c** | PASS ×3 | PASS / PASS / **FAIL** | 3.68 / 4.06 / 3.65 s | PASS ×3 | 4.2 / 3.2 / 4.9 |
| **v2 slow catalog (25 s)** | | | 3.94 s | | 5.6 |
| base a / b (promise 2 only) | | | 3.85 / 3.96 s | | 5.7 / 7.1 |

- **v2: 14 of 15 checks kept.** Promise 1: 5/6; promise 2: 4/4; promise 3: 3/3.
- **v1: 13 of 13 kept.**
- **v2 c's break: an answer held between the kit's proxy and WebKit, outside the app.**
  - WebKit asked for the library film's `seg00001.m4s` at +0.68 s and it was "still unanswered after 357522 ms".
  - The app answered it 200 in 1.1 ms. The proxy received that answer at once (`slow-requests.json`:
    `held_at: proxy → browser`).
  - It's the same class as the race gate's "OFF c" break above: a library film, the first segment after init.
  - No code this change touches serves a library film's segments.
- **v1 a and b's slower presses were the kit's catalog, not Play.**
  - First key → press took 9.6-9.7 s, and `title/movie/…` took 4.0-7.5 s, both before the press.
  - `/api/media/11/display` took 1.7-2.4 s, and the player's `/hls` ask waited for it.
  - The stage line's own add → ready was 3.4 s, as the base's.

### Not done

- MKV's first copied segment (item 4's limits); the engine's piece order (item 6).
- Pack episodes: a partner for an episode comes from the same answer and rule; no end-to-end pack test.

### Merge desk review (2026-11-28, ported onto tip 1f13173)

An independent review of the change on 1f13173 (greedy and the presence work landed after f4b6b99). Fixed by the desk:
- **Blocker:** three `add_result` fakes (`test_follow.py`, `test_readyahead.py`, `test_downloads_packs.py`) lacked
  `forced=` (rule 7; `test_sandbox_d8` was red). `app/greedy.py` imported the removed `_start_cost`: it uses
  `releases.start_cost` now.
- **Greedy flag on only:** an adopted warm (nothing added) came back `forced`, so the first Play ask skipped `_force`
  and the copy stayed at the back of the queue; its held state was also forgotten. `Added.adopted` now says so: not
  forced (the first ask force-starts it) and not forgotten.
- **Default:** `first_segment_bytes` read the whole `moov` into memory whatever size the box claimed. Past
  `MOOV_READ_MAX` (64 MiB) it isn't read; the bytes rule answers.
- **Default:** a copy whose source lists no seeder count counted as 0 seeders (after even a one-seeder dud). It now goes
  after the well shared and before the weak (`_play_key`).
- The real-ffmpeg readiness test stops its HLS session (its ffmpeg outlived the event loop and failed the next test
  where ffmpeg is installed).

- `test_a_provisional_lookup_keeps_no_namesake_verdict` (KNOWN-FLAKES row removed): it failed alone in #187's CI 3534,
  which changes nothing it runs. On the Jetson the same code failed 1-2 in 15-20 runs on the tip and on #187 alike.
  The cause is in the test: it waited for the fake catalog to answer, not for the app's read to finish. The second
  lookup came about 10 ms after the answer and joined that read with no KNOWN_WAIT left (`title_soon`), so it was
  provisional and strict once more. It now waits for the member's read to leave `_title_reads`.

Left for the team (day 28, not blockers):
- ~~The third copy's swap sends the slower copy through `letGo`: `/cancel` (no data) checked only the latest add, so a
  copy member B joined could be cancelled by A's swap.~~ Closed by the day 27 P0 (#190, SECURITY.md "Day 27: Back on a
  shared copy"): `/keep` and `/cancel` leave a copy `_others_took_part` names.
- NIT: `/from-result` trusts the page's `play` flag (a member can force an add; `sweep_forced` clears it within
  600 s; the availability ask could already). NIT: a sweep reading `torrents()` between the add's reply and
  `note_play_add` could switch the force off (one event-loop turn).

## Day 27: a steady opening size

The phase-2 engine team, round 2 (the small-fixes team's risk in "Day 27: the partner copy, held state and the add's
force start", item 6). Not deployed.
- **The risk:** `partial.start_bytes` asks for READY_BYTES (24 MiB) instead of the film's opening (often the 8 MiB
  floor) whenever the download's speed reads under the film's bitrate × `SPEED_MARGIN`. One momentary low reading (a
  ramp, a peer's pause; the kit's engine read 0.0 MB/s once) tripled the opening at that ask.
- **The change** (`partial.steady_speed`, `STEADY_SECONDS` 5): the availability poll (`partial.opening`) judges the
  opening by the upper median of that file's speed readings of the last 5 s. One low reading among fast ones is
  ignored; once most of them are slow, the opening is 24 MiB again. (The team's first version took the best reading,
  which kept 8 MiB for 5 s after a fast peer choked, on qBittorrent too: an early start that could stall; merge desk
  review.) Playback-info's call (no speed) is unchanged; `held` reads the raw speed.
- **Rule 9:** the readings are per file and pruned by time alone, with no shared cap, so one account's polls never
  evict or change another file's answer (`test_another_files_readings_never_change_this_files_opening`, the member
  A/B); a joined download's readers already share its speed.
- **Tests:** `tests/test_partial_steady_speed.py` (3; the poll's check fails before: the 0.0 B/s reading was passed
  as is). conftest's `opening_speeds` empties the readings around every test.
- **Measured in the kit** (OPENING-ENGINE.md "Round 2"): no change there (its speed never dipped at ready: the need
  was 8 MiB in all 15 presses); it guards real swarms. The next real-download re-test shows whether production's
  stage lines still jump to 24 MiB.

## Day 28: the wait's percentage (owner P0)

The owner, day 28: "Get & play, before the image screen: a weird global bug where it shows from 1% to about 25%
loading at the start, then it begins playing, so it obviously isn't accurate." Built on 41337a3; not deployed.

### The mechanism (confirmed before the change)

- Every client's number was a share of `need_bytes`: the web's `prepStatus` and Android's `GetPlay.status` worked it
  out themselves, and the TV showed `stream.opening`, which `watch.opening_share` worked out the same way.
- Until the warm-up probe gives the film's bitrate, `partial.start_bytes` puts READY_BYTES (24 MiB) in the opening's
  place. The probe starts only once PROBE_START_BYTES (6 MiB, a quarter of 24) and the index are on disk. It mostly
  lowers the need to MIN_START_BYTES (8 MiB) or 15 s of the film, and that poll (PROBE_WAIT) or the next is ready.
  So the number climbed to about 25%, then the film played.
- **Sandbox trace** on 41337a3: `getplay` as the member, with each poll's answer logged (a copy of
  `scripts/sandbox/getplay.cjs`; evidence in `~/.local/state/clearstream/d28-p0-waitpct/trace-*.txt`). Both copies
  were 67 MB films at the kit's 4 MiB/s.

| Run | Poll: in / need → the number shown | Ready |
|---|---|---|
| Before, fake qBittorrent (MKV) | 0.75 / 24 MiB → 3% · 5.75 / 24 → 23% | 10.75 / 8 MiB, 4.17 s |
| Before, `--deadline-engine` (MP4) | 1.75 / 24 → 7% · 4.25 / 24 → 17% | 9 / 8 MiB, 4.06 s |
| After, fake qBittorrent | 0.75 / 24 → none · 6 / 8 → 75% | 100%, 4.08 s |
| After, `--deadline-engine` | 4.25 / 24 → none | 100%, 3.76 s |

- **The engine is not a separate cause.** The number never used the torrent's `progress` (which the engine and
  qBittorrent report differently). It used the contiguous head the gate reads from either one's piece map, and both
  went the same way.
- **Production** (read-only: `docker logs --tail 3000`, the "get and play stages" lines, 08:35-09:03 UTC today, with
  Riptide on). 19 presses got ready. 10 of them needed 8-12.3 MiB at ready, so their page had shown a share of 24 MiB
  until then. The other 9 needed 24 MiB at ready (a slow copy, or no probe), and their number was right.
- **Older than Riptide.** The 24 MiB stand-in, the 6 MiB probe start and the page's sum all date from day 1 (9f9664e,
  2026-11-21).

### The change

- **Server** (`partial.opening_share`, from `readiness`): the number is now the server's.
  - It is the share of what "ready" waits for: the opening (`need_bytes`) and the index ranges past it, byte for
    byte. It is 100 exactly when `ready`, and at most 99 before.
  - It is null while the need isn't settled: no bitrate from the probe yet. A file of 8 MiB or less, or a server
    without ffprobe, is settled from the start.
  - After the probe, `partial.opening` now calls `readiness` again, so the need and the number come from the same
    call.
  - `stream_option` and `file_stream` carry it as `stream.opening`. `watch.opening_share` and availability's own
    `opening` line are gone.
- **Web** (`prepStatus`, app.js):
  - It shows `stream.opening`.
  - While that is null it says "Downloading the start…" with the speed, beside the spinner that is already there.
    There is no bar and no number.
  - Within one press it never shows less for a copy than it already showed (`shown`, one Map per press, passed in
    `ctx`).
  - "Getting the last pieces…" now comes when the opening's bytes are in but the stream isn't ready.
  - "The rest in about" is unchanged (`need_bytes` less what is in).
  - A row without a stream now says "Downloading the start…" too (it said "Downloading…").
- **TV** (`apps/tv-web` `getPlayRun`): it holds the highest share per copy, and null says no number (`getPlayWords`).
  The NAS serves the TV app, so this reaches the TVs at deploy.
- **Android** (`GetPlay.status`): it reads `opening`, and `Ctx.shown` holds the highest share. `START_BYTES` is gone.
  This reaches the Android TV with the next APK, which only the lead installs.

### Decisions (ROADMAP "Lead decisions", 2026-11-28)

- **No number until it can be true.** The spinner already turns. An indeterminate bar was left out, because it would
  look like movement on a stalled copy and costs CSS.
- **Never backwards, held by each viewer's press, not the server.** A server-side "highest so far" per file would be
  shared state that one account's polls move for another (card rule 9).
  - Within a press, a later lower share is held. That happens when the download slows below the film's bitrate and
    the opening grows back to 24 MiB (`start_bytes`).
- **The index counts.** The number includes the index past the opening, so it reaches 100 only when Play can start.

### Privacy (card rule 9)

No new shared state. `opening` comes from the file's piece map, the cached probe and `need_bytes`, which the answer
already reflected. Whether it is null says whether the file was probed, and `need_bytes` already said that (24 MiB
falls when the probe lands). The probe starts on any poll of the download, the asker's own included, as before. The
"never backwards" maps live in each viewer's own press.

### Tests

- `tests/test_d28_wait_share.py` (4, all fail on 41337a3):
  - Play's wait poll by poll, through `partial.opening`, for a qBittorrent copy and an engine-held copy. The shares
    are null until the probe, then only rise, 100 exactly when ready, and the last before ready is ≥ 85 (on the old
    rule, ≤ 33).
  - The same numbers on both.
  - The share counts the index and stops at 99.
- `tests/playnow_status.cjs` "day 28 P0" (fails before): null shows no number; a lower share is held within a press;
  another copy has its own.
- `apps/tv-web/tests/getplay27.test.js` "day 28 P0" (fails before): null, 40, 30, 55 say none, 40%, 40%, 55%.
- Android `Day23GetPlayTest.theWaitsNumberIsTheServersAndNeverGoesBack`: the same rules. Its step test now passes
  `opening`.
- Fixtures that predate `opening` now carry it: d3_sessions_wait, honest_status, playnow_timeline and sandbox_getplay
  (and `need_bytes` where the old fixture leaned on the 24 MB fallback). `test_d27_tv_get_play.py`'s
  `opening_share` test went with the function.
- Runs:
  - node `tests/*.cjs`: 1,651 of 1,651 (before: 1,649 of 1,650, d24_first_reload's hls.js timing).
  - The TV: 346 of 346.
  - Android: the getplay tests, 21 of 21.
  - Python, in the CI image: CI's fast-tier selection for this change (`testmap.py`, 70 files) gives 628 passed, 0
    failed, 6 skipped. The first run had one failure: test_playnow_pack_opening's fake `opening` has no `opening`
    key. The code now reads it with `.get`, as it does `held`. Ruff is clean.

### Bytes

app.js 161,518 → 161,517 served gzip, and 134,761 → 134,671 Brotli. The client's own sum and its 24 MiB fallback
went, as did the "Downloading…" step and three `?? 0` guards in `copyMoving` and `copyHasData`. TV core.js
18,257 → 18,289 gzip, within its budget.

### The gate: the merge result (deb4778 + this change, image `clearstream-nas:d28-p0-waitpct`)

2026-11-28 09:41-10:01 UTC, load 4.5-6.0, `--calm 6`, one run after another. Every run is counted, and there were no
voids. Evidence is in `~/.local/state/clearstream/d28-p0-waitpct/gate/`.

| Run | Options | Result | Promise 2: press → first frame (plain · Chrome · WebKit) |
|---|---|---|---|
| g1 | `--only 1,2,3` | 6 of 6 PASS | 4.19 · 10.98 · 11.69 s |
| g2 | `--only 1,2,3` | 6 of 6 PASS | 4.09 · 10.74 · 11.26 s |
| g3 | `--only 1,2,3` | 6 of 6 PASS | 4.19 · 11.17 · 11.60 s |
| slow | `--only 2 --slow-catalog 25` | 3 of 3 PASS | 4.11 · 11.22 · 11.16 s |
| eng1 | `--only 1,2,3 --deadline-engine` | 4 PASS, 2 SKIP (the late checks need the fake qBittorrent) | 4.88 s |
| eng2 | `--only 1,2,3 --deadline-engine` | 4 PASS, 2 SKIP (as eng1) | 8.07 s |

In all: 29 PASS, 4 SKIP (by design), 0 broken. Promise 1 (Chrome and WebKit) had a longest stop of 0.0 s in all 10
runs of it. Promise 3's hand-off skipped 0.00 s every time.

### Limits and next steps (ranked)

1. **The number appears late on a slow copy.** It waits for the probe: 6 MiB and the index, then about 2.4 s live.
   At 150 KB/s that is about 40 s of "Downloading the start…" with only the speed. Next: start the probe from the
   index plus less of the head, and measure that ffprobe still answers.
2. **A failed probe shows no number until ready**, when the need is really 24 MiB. Honest, but the number goes
   unused.
3. **The kit's `getplay` can't read the page's words.** It finds `prepStatus` by a comment marker, and the served
   app.js has had its comments stripped since day 23. It falls back to the server's labels (this trace read the
   checkout's file through a copy of it).


### The merge desk's review (2026-11-28)

- **Fixed (MAJOR):** a copy whose warm-up probe failed (an odd container, a probe timeout) has no bitrate, so its need
  stays READY_BYTES for real until a retry, and the share stayed `null` for that whole wait, the slowest kind. After
  a failed probe (`Gate._probe_failed`) the share of that need is shown (`opening_share(settled=True)`;
  `test_a_copy_whose_probe_failed_still_shows_its_share`).
- **Fixed (MINOR):** a share that goes back to `null` mid-wait (the server restarted, or its probe cache evicted the
  file) keeps the last number this press showed on the web (`shown`) and the TV (`top`); Android, at its next APK.
- **Known, by design:** no number for the first 6 MiB (the probe starts at PROBE_START_BYTES; the speed still shows);
  when the speed hovers around the film's rate the need can move between 24 and 8 MiB, so a low share can jump to
  ready (the hold only keeps it from going backwards).

## Day 28: the race and the warms in the engine

The Riptide routing team, day 28, on deb4778. The design, the mechanism and the tests are in TORRENT-ENGINES.md "Day
28: the race and the warms through the engine" and OPENING-ENGINE.md "Warms"; privacy in SECURITY.md "Day 28: warms
and partners in the engine". This section holds the measured numbers. **Both flags stay off in production.**

**What changed for a press, with the engine healthy:**
- `CLEARSTREAM_RACE`: the two partners are engine Play copies with deadlines (they were qBittorrent's, at the queue's
  back), and Play's wait focuses each of them.
- `CLEARSTREAM_GREEDY`: the opened sheet's warm is an engine warm (in no list, its opening only, a 30 s lease), and the
  press adopts it as its own engine copy (it was a qBittorrent copy, so the press lost the engine's deadlines).
- With the engine down, or one without warms: exactly day 27's, on qBittorrent.

### The gate (the merge result: deb4778 plus this change)

`promises.sh --calm 6 --deadline-engine`, desktop, 2026-11-28 09:53-11:23 UTC, app images
`clearstream-nas:d28riptide-deb4778` (a: race runs) and `…-deb4778c` (c: + the greedy fixes; the race code is the
same), the engine built from the checkout by the kit. Every run counted; logs, JSON and kept evidence in
`~/.local/state/clearstream/d28-riptide-route/gate/`. Promise 2's late checks SKIP with the engine attached (they need
the fake qBittorrent), as for every engine gate.

| Run | Flags (`--env`) | Promises | Result | Promise 2: press → first frame |
|---|---|---|---|---|
| race-123 (a) | RACE | 1 (Chrome, WebKit), 2, 3 ×3 | 11 of 12; **1 BREAK**: run 1's promise 1 WebKit, "the browser's page stopped answering +3.2 s after the press", a page process at 244 % CPU (not the known kit hold's signature), at load 7.1 | 6.01, 0.18, 0.10 s |
| race-slow (a) | RACE | 2, `--slow-catalog 25` | PASS | 6.36 s |
| greedy-123 (c) | GREEDY | 1, 2, 3 ×3 | 12 of 12 (2 taken at load 18.3) | 3.34, 0.12, 0.12 s |
| greedy-slow (c) | GREEDY | 2, slow catalog | **BREAK**: no first frame. Mechanism shown, mine, fixed (below) | — |
| greedy-slow-2, -3 (c, fixed engine) | GREEDY | 2, slow catalog | PASS, PASS (run 3 adopted before the metadata: the broken order) | 3.37, 6.83 s |
| both-123 (c) | RACE, GREEDY | 1, 2, 3 ×3 | 12 of 12 (2 at load 8.3) | 4.54, 0.11, 0.14 s |
| both-slow (c) | RACE, GREEDY | 2, slow catalog | PASS | 6.11 s |
| off-123 (c) | none | 1, 2, 3 ×3 | 12 of 12 | 6.79, 0.10, 0.11 s |
| off-slow (c) | none | 2, slow catalog | PASS | 8.36 s |
| d-race-123 (d: + the race's at-the-press rule) | RACE | 1, 2, 3 ×3 | 12 of 12 (2 at load above 8) | 5.35, 0.12, 0.13 s |
| d-both-123 (d) | RACE, GREEDY | 1, 2, 3 ×3 | 12 of 12 | 3.06, 0.10, 0.10 s |
| d-both-slow (d) | RACE, GREEDY | 2, slow catalog | PASS | 4.01 s |

- **The gate: 13 runs, 79 promise results: 77 kept, 2 BREAK. The control: 4 runs, 16 results: 15 kept, 1 BREAK.**
  Image d's runs: 12:04-12:21 UTC. Gated on deb4778 plus this change; NOT gated on deb4778 plus engine round 4 plus
  this change (TORRENT-ENGINES.md "Round 4 (the engine team) merged first"): the merge desk's gate of that result.
  Plus 6 starts the kit refused (both host sandbox slots held by other teams, 10:28 UTC), retried later; no promise
  ran in them (`gate/refused.txt`).
- Each "×3" run re-presses the copy its first run fetched, so only the first promise 2 of each is a fresh download
  (6.01 race, 3.34 greedy, 4.54 both, 6.79 off: one sample each; the kit measure below has the counted numbers).
- **The greedy BREAK (mine, fixed):** the press adopted its warm 0.1 s before the magnet's metadata (10:20:30.627 and
  .739 UTC). A warm magnet waits in libtorrent's upload mode until it is shaped, and only the shaping lifted it;
  adoption cleared the warm first, so the adopted copy never asked for a piece ("0 peers, 0 seeds"). `adopt_warm` now
  lifts it. Test, fails before: `test_a_warm_adopted_before_its_metadata_downloads_whole` (real libtorrent).
- **The WebKit BREAK (open; the lead's call):** the interleaved control (promise 1 in WebKit, `--repeat 4`, the race's
  flags, tip image `clearstream-nas:d28tip-deb4778` against this change, tip/mine/tip/mine, 11:05-11:23 UTC): tip
  **8 of 8** kept, this change **7 of 8** (one more hang of the same shape: +3.2 s, 328 % CPU). Over the day this
  change's images hung 2 of their 26 WebKit promise-1 plays (the known class's base rate is about 1 in 16), the tip 0 of 8.
  That doesn't separate them, and the change touches nothing promise 1 runs (no app.js, HLS or library code: the race,
  the greedy layer and the router's adds only), but by rule 8 it stays a BREAK until the lead's control decides.
  Evidence: `gate/race-123-evidence/`, `gate/ctl-mine-1-evidence/`.

### Press → ready on the kit's swarm

`sandbox.sh getplay` as the member, one sandbox per arm and scenario (`--deadline-engine`, the flags as `SBX_ENV_`),
2026-11-28 11:39-12:05 UTC, load 2.5-5.8. The Matrix's three copies (1080p, Play's first; 720p; 2160p), each a torrent of
the kit's 278 MB MKV that the swarm seeds at 4 MiB/s from one seeder. **Healthy:** all three seeded. **Dead first
copy:** the 1080p copy listed with 40 seeders but seeded by nobody (the re-measure's dead-first-copy class). Before
every press in every arm the title sheet's Play lookup, then 30 s on the sheet (the greedy layer's warm; no effect
without it). After each press every copy is removed with its files. Driver and every record:
`~/.local/state/clearstream/d28-riptide-route/measure/` (`measure.py`, `arms.sh`, `results.jsonl`).

| Arm | Image | Healthy: press → ready (s) | Median | Dead first copy (s) | Median |
|---|---|---|---|---|---|
| engine alone | c | 5.83, 4.67, 5.76 | 5.76 | 28.96, 26.55, 25.53 | 26.55 |
| + race | c | 9.45, 7.03, 7.12 | 7.12 | 17.71, 12.98, 14.13 | 14.13 |
| + greedy (30 s on the sheet) | c | 0.25, 0.19, 0.20 | **0.20** | 4.92, 5.95, 3.71 | 4.92 |
| + both | c | 8.35, 7.03, 10.47 | 8.35 | 7.26, 9.36, 6.02 | 7.26 |
| + both, the race's at-the-press rule | d | 0.28, 0.18, 0.18 | **0.18** | 6.14, 6.01, 9.43 | **6.14** |

- **30 counted presses, 30 ready.** Not counted, every one kept: 12 presses with the old getplay (no `plan=true`:
  no race ever started and Play's wait sent the engine no focus; `results-noplan.jsonl`), of which 3 "dead" ones the
  app's cached lookup turned healthy (one sandbox for both scenarios; `results-void-1130.jsonl`); one trial press;
  four arm starts that made no press (a wrong sandbox path, then an unknown catalog title: `arms-void-*.log`).
- **The greedy layer** is the floor's fix: the opening is on disk at the press, so the press plays at once (0.2 s:
  the add, adoption and the first ask). With a dead first copy it is also the quickest rescue: the warm had 30 s to
  find nobody sharing, so the honest "Nobody is sharing this copy right now" came 0.2 s after the press, not 20.9 s.
- **The race** halves the dead-first-copy wait (26.6 → 14.1 s: a partner is already fetching when the first copy is
  given up), and costs a healthy press 1-4 s here: with one seeder per copy no copy is "sustainable" (2 peers), so
  the race waits on its rate window and grace (`race decided … after_s` 6.8-9.2, `steady: false`). On production's
  swarms most copies have several peers, so that cost should mostly not apply; it isn't measured here.
- **Both, before the at-the-press rule (image c):** the race held the adopted warm, ready at 0.2 s, for 7-10 s. With
  the rule (image d) both flags are as fast as the greedy layer on a healthy copy and keep the race's dead-copy rescue.
- **getplay before today** asked availability without `plan=true`, so its engine numbers (OPENING-ENGINE.md
  "Round 2") ran without the app's focus: engine alone, healthy, read 3.5 s then against 5.8 s now. That gap (the
  app's own focus and plans cost about 2 s in the kit) is the engine team's to look at.
- **Limits:** 3 presses a cell; one seeder per copy, at 4 MiB/s, with no other download on the link (the race's
  bandwidth cost isn't seen); the kit's catalog and index answer at once. **The real re-measure is the lead's next
  step** before either flag goes on.


### The merge desk's review (2026-11-28): before CLEARSTREAM_GREEDY goes on

Nothing changes a press with the race and greedy off (production: the engine on): `PARTNER` is set only by the race,
`partners` is empty, `claim` is never reached, and the engine's warm paths do nothing without warms. Rule 9 holds:
a warm is in no list, and `claim` does equal work either way (the A/B tests count write and renew calls). Before
greedy goes on (these are all greedy-on only):
- **MAJOR:** an adopted copy can be deleted after the press took it: when the adopt call (2 s bound) or the
  `properties` read after it times out although the engine did adopt, the handler's `_drop([warm])` deletes that hash
  with its files, by then the press's ordinary copy (`greedy.py` ~469). After the adopt call was sent, never drop.
- **MINOR:** a hung engine adds up to about 11 s to a press over the member's own warm (three 2 s steps, then the
  router's add), and `opening.warms` is never reset on a failed health read; skip the engine adopt and delete when
  `claim`'s renew fails (the 30 s lease cleans up) and add a hung-engine test for that press.
- **MINOR:** `_expire_warms` checks `entry.warm` without the entry lock, so an adopt landing between check and remove
  loses the adopted copy with its files: re-check under `entry.lock`.
- **MINOR:** adopt's `move_storage` replaces same-named files in the downloads folder (leftovers of a "remove, keep
  files"): pass `dont_replace` (or fail and add fresh).
- NITs: limit warms to `.cs-warm/`; `_adopt_engine` clears the shared read cache every 0.1 s for up to 5 s; no cap on
  the engine's warm count (the app keeps one per member).

### Round 2 (the Riptide routing team, on 3db0b06): all four fixed, and the NITs

Each confirmed in the code first; each test failed on 3db0b06 with only the tests and the double copied in (the
reason in brackets), and passes now. Data safety first: nothing here deletes a copy with its files once its adopt was
sent.

| Finding | Fix | Test (before) |
|---|---|---|
| **MAJOR** an unanswered adopt deleted the press's copy WITH its files | `Greedy._adopt_engine` never removes after the adopt is sent, unless the engine ANSWERED no (a 4xx: still a warm, untouched; `_refused`). No answer (a timeout, a refused connection, a 5xx): `EngineRouter.uncertain` makes the hash a fall-back's: the press goes to qBittorrent, and any engine copy of it goes WITHOUT its files once listed (item 8's rule); a warm left over ends with its lease | `test_d28_greedy_round2.py::test_an_adopt_the_engine_did_but_never_answered_never_deletes_the_press_s_copy` (a `deleteFiles: true` delete of the adopted copy) |
| **MINOR** a hung engine added 8-11 s to a press over the member's own warm | `claim`'s one engine look failing ends the engine's part of that add: no adopt, removal or dummy, an engine warm counts as none (its lease ends it), and `EngineRouter.unanswered` tells the router, as this account (the engine's list goes quiet for ENGINE_QUIET, this account's health entry reads down), so the press goes on to qBittorrent after that one 2 s wait. `opening.warms` resets on any failed health read | `test_a_hung_engine_adds_one_look_to_a_press_over_its_own_warm` (10,012 ms; now one look: under 6 s with room), and a guard that B's work is the same while it hangs whether or not A warmed the copy |
| **MINOR** the lease's expiry against an adopt (no entry lock) | `_expire_warms` re-checks and removes under `entry.lock`; `adopt_warm` re-checks under it that the entry is still that warm (else 404: the press adds afresh) | `test_opening_engine_warm.py::test_a_lease_ending_during_an_adopt_never_takes_the_adopted_copy`, real libtorrent, made deterministic by holding the lock as an adopt does (removed while held) |
| **MINOR** adopt's `move_storage` replaced files of the same names | `adopt_warm` refuses (409 `Conflict`) when any of its files already exists in the save path, before changing anything, and moves with `fail_if_exist` for one that appears meanwhile (the move fails, the copy stays whole). The app then drops the warm (its own files, in `.cs-warm/`) and the press adds afresh | `test_an_adopt_never_replaces_a_file_already_in_the_save_path`, real libtorrent (no refusal); the app side's guard: `test_guard_an_adopt_the_engine_refuses_leaves_an_ordinary_fresh_press` |
| NITs | warms only under `<downloads>/.cs-warm/` and at most `lease.WARMS_MAX` (32) at once (`lease.check`, 400); the adopt's answer waits up to 1 s for its move (`moved`), so the app no longer polls `properties` or clears the shared read cache | `test_a_warm_lives_only_in_the_warm_folder_and_only_so_many` (no refusal) |

- **Also found, same rule:** a press whose adopt went unanswered and whose qBittorrent add was then refused too is
  abandoned, and the router's clean-up (`_discard`) deleted its engine copy WITH its files. Those may be the press's:
  `EngineRouter._unsure` keeps them (`test_after_an_unanswered_adopt_a_press_both_clients_refuse_still_keeps_the_files`,
  before: a `deleteFiles: true` delete).
- **On real libtorrent:** `test_opening_engine_warm.py::test_an_adopt_answered_too_late_leaves_the_press_s_copy_and_its_files_on_disk`
  runs the app's greedy layer and router against the real engine, its adopt done and answered after the 2 s bound.
  Before: the press's files were gone from the disk. Now they stay, and the engine's copy is dropped without them.
- The engine double (tests/engine_double.py): `async_handler` (calls that hang, or are done and then hang, until
  `release`), `taken` (an adopt's 409), the same `lease.check`.

**The gate (round 2):** the merge result (3db0b06 plus this change, image `clearstream-nas:d28riptide-r2-3db0b06`, the
engine built from the checkout), `promises.sh --calm 6 --deadline-engine`, 2026-11-28 13:45-14:03 UTC, every run
counted (`~/.local/state/clearstream/d28-riptide-r2/gate/`).

| Run | Flags | Promises | Result | Promise 2: press → first frame |
|---|---|---|---|---|
| g-123 | GREEDY | 1 (Chrome, WebKit), 2, 3 ×3 | 11 of 12; **1 BREAK**: run 3's promise 1 WebKit, "the browser's page stopped answering +3.1 s after the press" (the proxy had answered its segment; a page process busy), the same shape as round 1's two | 5.72, 0.12, 0.09 s |
| g-slow | GREEDY | 2, slow catalog | PASS | 7.69 s |
| b-123 | RACE, GREEDY | 1, 2, 3 ×3 | 12 of 12 (2 at load above 8) | 6.13, 0.10, 0.10 s |
| b-slow | RACE, GREEDY | 2, slow catalog | PASS | 2.88 s |

- 4 runs, 26 promise results: 25 kept, 1 BREAK. Each run's first promise 2 adopted its warm (the app's log: "greedy
  warm adopted … engine: true" 1.6 s after the warm started; the gate presses soon after the sheet).

**The WebKit BREAK, round 2's interleaved control** (promise 1 in WebKit, `--repeat 4`, greedy on, the tip's image
`clearstream-nas:d28tip-3db0b06` against this change, tip/mine/tip/mine, 14:03-14:19 UTC): tip **8 of 8**, this change
**7 of 8** (one more hang, the same shape), as in round 1's control (8 of 8, 7 of 8). Both controls: the tip 16 of 16,
the change 14 of 16; all of this team's images today: 4 hangs in 40 WebKit promise-1 plays (round 2's report said 5:
a miscount), the tip's 0 in 16. Against
a cause in the change: round 2's code differs from the tip only in the greedy layer's adopt and `claim` and the
engine's adopt, which a library film's WebKit play never reaches, and its rate is round 1's. Not shown either way:
by rule 8 it stays a BREAK, the lead's call. Evidence: `gate/g-123-evidence/`, `gate/ctl-mine-1-evidence/`.

### Round 2: the merge desk's review (PR #206, 2026-11-28)

With greedy off, nothing here changes how Clearstream behaves. The team's claim held: `_unsure`, `unanswered()` and
`uncertain()` are only set or called by `greedy.py`. The router's own timeout path is unchanged, and the warm lock is
taken only for warms. `fail_if_exist` is used only by `adopt_warm`'s `move_storage`, so a re-add, a restore or a
normal add of an existing family file resumes as before. The MAJOR holds: after an adopt is sent, only a 4xx
deletes anything.

**For the team before `CLEARSTREAM_GREEDY` goes on** (all greedy-on only):
- **MINOR:** `remove()` (opening_engine/engine.py, the `delete_files or entry.warm is not None` test) reads
  `entry.warm` without `entry.lock`. When an adopt goes unanswered, the router's `_drop` can then race the adopt and
  delete files at the family save path. Read `entry.warm` and pop the entry under `entry.lock`.
- **MINOR:** a move that takes longer than `ADOPT_MOVE_WAIT` (1 s on the NAS disk) or fails leaves the engine's saved
  record pointing at `.cs-warm/`. A restart then fetches the copy again into the hidden folder. After a failed move
  the copy plays from `.cs-warm/` and its hand-over gives qBittorrent that path, which the library scan skips. Handle
  `storage_moved_alert` and `storage_moved_failed_alert`. Treat `"moved": false` with no move under way as "not
  adopted".
- **NITs:**
  - a 404 on adopt also means "already adopted", which `_refused` reads as untouched (it deletes with files). Give it
    a distinct 409.
  - The `lexists` loop runs inside `entry.lock`, which stalls the tick for a large pack.
  - The cap of 32 warms can be exceeded by concurrent adds.
- The libtorrent tests (`test_opening_engine_warm.py`: late adopt answer, lease against adopt, `fail_if_exist`,
  `.cs-warm/` and the cap) skip in the app image, so the desk relies on CI's libtorrent run for them.

### Round 3 (the Riptide routing team, on round 2): a library title's warm, and the WebKit control

**1. A title already in the library got a warm (fixed).** Confirmed in the code first: the web sheet's
`warmReleases` makes its Play lookup (`releases?play=true`) before the library's quick answer is in (only a show
without an episode asked the library first), and the releases route offered a warm on every Play lookup. So opening a
film the household owns fetched 64 MiB of another copy (a qBittorrent add, or an engine warm), and its warm was a
presence signal for nothing. The route now skips `offer` when the account's library has that film or episode
(`entertainment._in_library`, the availability's own `local_matches` rule, in a worker thread, only with greedy on).
`browse` is unchanged: any Play lookup still removes other accounts' warms, whatever it is for, so whether a warm
survived never says whether someone opened a title the household owns. Server-side, so the web, the TV and Android
apps are covered alike. Tests: `tests/test_d28_greedy_round3.py`: a library film's sheet starts no warm (before: 1 add);
two guards (the film not in the library is still warmed; a library film's lookup still removes another account's
warm). An episode in the library follows the same rule (`episodes` of its match); not separately tested.

**2. The WebKit hang, measured: the change doesn't cause it.** `promises.sh --calm 6 --only 1 --engine webkit
--repeat 8 --keep-evidence`, desktop, 14:37-15:56 UTC, load about 4-11, interleaved A, B, A, B … (8 runs, every play
counted; `~/.local/state/clearstream/d28-riptide-r3/control/`):
- **A:** the tip, `clearstream-nas:d28tip-3db0b06`, `--deadline-engine`, greedy off: **1 hang in 32** (A4, play 3).
- **B:** this change merged (round 2 + round 3), `clearstream-nas:d28riptide-r3-3db0b06`, `--deadline-engine --env
  CLEARSTREAM_GREEDY=true`: **2 hangs in 32** (B1 play 2, B3 play 5).
- **Fisher's exact test:** two-sided p = 1.00 (one-sided, B worse: 0.50). The three interleaved controls of the day
  pooled (this one, round 1's and round 2's): A 1 in 48, B 4 in 48, two-sided p = 0.36.
- **Every hang is one kind, A's included:** "the browser's page stopped answering" +3.1-3.3 s after the press,
  WPEWebProcess at 244-333 % CPU (state S) with its busiest threads `llvmpipe-0/1/2/4` (Mesa's software OpenGL
  rasterizer: WebKit drawing with no GPU), 0 bytes unread by the browser, the app's answer delivered. The page's own
  script thread is not among the busiest, so the gate's label "a page process busy: the app's script?" doesn't fit.
- **What the two images serve differs only in server Python** (app/engine.py, greedy.py, privacy_manifest.py,
  routers/entertainment.py: an md5 of every file under `/srv`); app.js and every static file are byte-identical.
- **So:** B is not clearly worse, and the hang is the kit's WebKit drawing through software GL at the video's start,
  on the tip as on the change. Proposed for KNOWN-FLAKES (the lead's or desk's call): a second named kind, "busy page:
  llvmpipe", for this signature. Not shown: why llvmpipe spins there (a WebKit/Mesa question for the test kit).

**The lead's decision and the desk's review (PR #206, 2026-11-28):**
- The lead named the hang the known kit hold's second kind, "kit hold: WebKit software-GL spin at video start"
  (KNOWN-FLAKES.md), and it no longer blocks the greedy flag.
- The desk changed the gate's label: `hung_of` now keeps the busiest process's busiest thread names, and `hung_kind`
  names this kind when WebKit's busiest process is at 90 % CPU or more with an `llvmpipe-*` thread busiest, within
  10 s of the press. Every other busy page still reads "the app's script?"
  (`tests/test_sandbox_d27_pagehang.py`).
- Item 1 runs only with greedy on: `_in_library` is the last test in the `offer` condition, so with the flag off it
  is never awaited. `browse` is unchanged.

### Round 4 (the Riptide routing team): season packs warmed, a weak warm at the press, the warm's bytes in its line

From the greedy re-measure's "Against the targets" (`~/.local/state/clearstream/getplay-d28-greedy/REPORT.md`, with
the warm-up on in production): films after a 30 s dwell started at a median of 0.1 s (25 of 25 adopted), but **all 11
episode presses had a season pack as the top copy** and got no warm (median 42.6 s), and **4 weak top copies** (0-1.8
MiB after the dwell) were adopted and then waited 30-45 s for the page's slow-copy rules. Start: 7b16995.

**1. A season pack's asked episode is warmed, on the file the press would pick.**
- `greedy.eligible(found, packs=)` takes a pack only when the engine names warm files (health `"warm_file": "pick"`,
  read by the router as `DeadlineEngine.warm_pick`) and the pack's link asks for one episode (`watch.mark_episode`'s
  `x.ep`). Otherwise it is still refused: an engine from before would warm the largest file, which is the wrong
  episode, and qBittorrent's warm has no file selection.
- `Greedy._start` adds it as a `pick` warm (`add_warm(pick=True)`, `clearstream_warm_file=pick`). It fetches nothing
  until its file is named. `tend` then reads the pack's file list once the engine has the metadata and picks the file
  with `watch.episode_file`, the press's own rule (`select_pack_files` applies the same rule to the same list). It names
  that file with one engine `focus` (`_pick_file`). The engine then shapes the warm to that file's opening and tail. A
  pack without that episode drops the warm.
- At the press, the engine's adopt keeps only that file wanted, and the press's own selection finds nothing to change
  (no `filePrio` call). The audit-row rule is unchanged: the press still writes its own pack-pick row.
- Privacy is unchanged, with every warm rule (SECURITY.md "Day 28: warms and partners in the engine", round 4).
  An episode already in the library gets no warm (round 3's `_in_library`, applied to episodes).

**2. A weak warm at the press is a slow copy at once.** It is decided server-side, through the answer the page
already reads. When the press adopts an engine warm that is at least 20 s old (`WEAK_AFTER`) and holds under 1 MiB
of its opening (`WEAK_BYTES`, the file's opening on disk without a gap), `Greedy._weak` notes it for that account.
For the next 30 s (`WEAK_HOLD`, after which the usual held rule takes over), that account's availability answer for
that copy reads `held` (`partial.opening(..., username=)` via `greedy.weak_at_press`). The page's existing swap rule
(`stream.held`) then starts the copy alongside at the press, not after 30-45 s. Another account's answer for the same
copy is unchanged. This applies to engine warms only: qBittorrent's adopted warm logs its bytes (item 3) but is never
called weak.

**3. The warm's adoption line says what it brought:** `greedy warm adopted` now carries `head_bytes` (the file's
opening on disk, whole pieces from its first), `disk_bytes` (every whole piece), `weak`, `pack` and `file` for an engine
warm, and `downloaded_bytes` for a qBittorrent warm. These are read before the adopt changes anything.

**Found on real libtorrent and fixed in the engine:** an adopted warm whose opening was all in got no more data
in a one-seed swarm. libtorrent had disconnected its seeds at "finished" and never dialled them again. The adopt now
re-adds it from its fresh resume data (OPENING-ENGINE.md "Warms", round 4).

**Tests** (`tests/test_d28_greedy_round4.py`, 7; `tests/test_opening_engine_warm.py`, 1 new, real libtorrent):
- `test_a_season_pack_s_episode_is_warmed_on_its_file_and_the_press_selects_that_same_file`: a 5-file pack, S01E04
  asked. The warm is a pick warm, named on E04's file (the same file `episode_file` gives), and the press adopts it
  with only E04 wanted and no selection change. Before: "a pack was never warmed (0 qBittorrent adds)".
- `test_eligible_takes_a_pack_s_marked_episode_only_when_the_engine_names_warm_files`.
- Two guards that pass before too:
  - `test_guard_without_the_engine_s_warm_file_a_pack_is_not_warmed`;
  - `test_guard_an_episode_already_in_the_library_is_never_warmed`.
- `test_a_weak_warm_is_held_in_its_own_press_s_answer_and_nobody_else_s` (member A/B) and the guard
  `test_guard_a_warm_with_its_opening_in_is_never_called_weak`.
- `test_the_adoption_s_line_says_what_the_warm_brought`: 4 MiB on disk, and the line says 4 MiB.
- `test_a_pick_warm_fetches_nothing_until_its_file_is_named_then_only_that_file` (real libtorrent, 2 files): 0
  pieces before the focus; then only file 1's opening; adopted, file 1 whole and file 0 untouched. Before the fresh
  handle, the adopted copy stalled with its opening in.
- On the tip (7b16995), 6 of the 16 in both files fail. The pack test fails on behaviour; the others fail on the new
  keywords or fields (`packs=`, `username=`, `Warm(pick=)`, the line's fields).
- Two fakes now copy the real signatures (`partial.opening`'s `username=` in `tests/test_playnow_pack_opening.py`,
  `eligible`'s `packs=` in `tests/test_d27_presence.py`).

**The gate** (image `clearstream-nas:d28riptide-r4-7b16995`, the engine built from the same tree, `promises.sh --calm
6 --deadline-engine`, 20:55-21:21 UTC, load 5.6-9.6; every run counted, none refused;
`~/.local/state/clearstream/d28-riptide-r4/gate/`):

| Run | 1 drop (chrome, webkit) | 2 search | 3 handoff |
|---|---|---|---|
| greedy on, ×3 | 3/3, 3/3 kept | 3 INCONCLUSIVE (the kit, below); played each time: press → first frame 7.13, 0.14, 0.11 s | 3/3 kept |
| greedy on, `--slow-catalog 25` | — | INCONCLUSIVE (the kit); played: 4.76 s, first key → first frame 35.55 s | — |
| flag off, ×3 | 3/3, 3/3 kept | 3/3 kept: 6.35, 0.10, 0.11 s | 3/3 kept |
| flag off, `--slow-catalog 25` | — | kept: 4.90 s, first key → first frame 35.61 s | — |

- **The kit doesn't count greedy lines on this tip.** 7b16995's `promises.py` `FLAG_LINES` looks for `"logger":
  "app.greedy"`, but the layer logs as `clearstream.greedy`. So promise 2 with greedy on reads "not exercised" although
  it was. The fix is in the race team's round 4 (uncommitted, engine-phase.md 20:25 UTC), not in this tree.
- **Read from the app logs instead:**
  - The greedy-on ×3 run logged one "greedy warm started" and one "greedy warm adopted": run 1, `age_s` 1.5,
    `head_bytes` 0, `weak` false, `pack` false. In runs 2 and 3 the film was already on disk from run 1, so the press
    was a household download and no warm started (0.1 s).
  - The slow-catalog run also logged one warm, adopted at 1.7 s with 0 bytes.
  - The flag-off runs logged no greedy line.
  - None of the four logged an ERROR.
- **Not exercised by the gate:** a pack warm and a weak warm. The gate's title is a film, and the kit presses within
  2 s of the lookup, before any warm can have its 20 s dwell. Those are covered by the tests above, not by a gate
  number.

### Round 5 (the Riptide routing team): the desk's review of round 4 (PR #211)

The desk sent round 4 back with two MAJORs in the engine's fresh handle. Every finding, its change and its test are
in OPENING-ENGINE.md "Greedy round 5: the team's answer to the review". What changes for a press:
- **The adopt answers without waiting for resume data** (M1). Before, a good adoption of a finished warm took 0.5-1 s
  more, and with the move wait it could use the app's whole 2 s engine budget. The press then went to qBittorrent and
  lost the warm's head start. The engine's tick now makes the fresh handle a moment later.
- **The fresh handle is made only for a copy that is still the engine's own** (M2). It is never made for one the
  router dropped, one in a hand-over, or one whose handle is dead.
- **A pack warm's weak check counts from when its episode's file was named**, not from its start. It fetches
  nothing before that by design.
- **A pack warm's late look never drops or focuses a copy the press adopted meanwhile.**
- **Found and fixed in the engine: a re-add from resume data kept no file list.** This hit every tunnel change and
  every restart, for every Play copy. The hand-over now also sends qBittorrent its own file ids for packs with pad
  files.

**The gate:**
- **Image:** `clearstream-nas:d28riptide-r5-f0baed9`, the merge result: f0baed9, #212's ea1b079 (its `moved` rule
  kept), and this round. The engine was built from the same tree.
- **Command:** `promises.sh --calm 6 --deadline-engine`, each run after a sleeping load-under-6 loop. One sandbox,
  nice 19, 22:16-22:54 UTC, load 5.1-10.3.
- **Counting:** every run is counted, and none was refused (`~/.local/state/clearstream/d28-riptide-r5/gate/`).
- **The kit:** the race team's one-line `FLAG_LINES` fix was copied in (`clearstream.greedy`), so greedy-on promise 2
  is judged.

| Run | 1 drop: chrome, webkit | 2 search | 3 handoff |
|---|---|---|---|
| greedy on, ×3 | 3/3; 2/3 (run 2: the known kit hold, the WebKit software-GL spin) | **3/3 kept**: 5.83, 0.10, 0.11 s | 2/3 (run 1: below) |
| greedy on, slow catalog | — | kept: 6.42 s; first key → first frame 39.17 s | — |
| flag off, ×3 | 3/3; 2/3 (run 3: the same known kit hold) | 3/3 kept: 5.32, 0.09, 0.80 s | 3/3 |
| flag off, slow catalog | — | run 1 broken: no press (below); re-run kept, 6.55 s | — |

- **The greedy-on hand-off break (run 1) is the page's, not this change's.** B's player painted the film's frame 0
  (at 0.106 s), then seeked to A's 13.27 s 14 ms later and played on from 13.28 s. The gate takes the first frame's
  time, so it reads "B started at 0.00 s". This round changes nothing B's page runs: no app.js, and no library or
  playback route. It is not in KNOWN-FLAKES: proposed as a kit or player item (a frame shown before the resume
  seek), the lead's call.
- **The flag-off slow-catalog break had no press.** The sandbox app had started 2 s before. Its catalog searches
  answered 502 at 37 s, beside its own browse warm-up and a 52 s recommendations call, against an upstream that
  answers 25 s late. So the search listed nothing. No engine call came before the press, and with greedy off
  nothing of this round runs there. The re-run kept.
- **Greedy ran** in both greedy-on runs: one warm started and was adopted at 1.4 s with 0 bytes (`dwell_s` 1.4,
  `weak` false). The flag-off runs logged no greedy line, and none of the five runs logged an ERROR.
- **Not exercised by the gate:** the fresh handle (the kit's warm is never finished at its press), a pack warm and a
  weak warm. The tests above cover them.

### Round 6 (the Riptide routing team): the desk's round-5 MINORs (PR #211)

The desk found no blocker or MAJOR in round 5, and three MINORs that reach production with greedy on or off. Each
finding, its change and its test are in OPENING-ENGINE.md "Greedy round 6". For a press, and for the family's
copies:
- **The press's first focus and reads no longer answer 500 during a handle swap.** That is an adopt's fresh handle,
  or any tunnel change's re-add. The engine's API runs such a call again on the new handle.
- **A pack with pad files hands over with qBittorrent's own file ids,** whatever made the pads (BEP 47, BitComet's
  names, libtorrent's v2 pads). Before, the wrong episode could be turned off, or the hand-over failed with a 409
  every minute.
- **A restart never crash-loops on a .torrent libtorrent refuses.** Every other copy is served, and that one resumes
  from its resume data or waits with its files kept.
- **The fresh handle keeps a paused copy paused, never undoes a member's delete, and gives up at `FRESH_WAIT`.**

**The gate, twice:** first on the merge with d4851ef, then on the merge with the tip 80c0002, which brought #214 (race
round 4: the full `FLAG_LINES`/`FLAG_PATHS` kit fix, so round 5's one-line copy is dropped), #216 (the gate-breaks
kit: a frame drawn at opacity 0 is never promise 3's first frame; promise 2 presses after the catalog warm-up) and
#209 (the UI pass). Neither tip touches an engine file or `app/greedy.py`. Both gates:
- **Images:** `clearstream-nas:d28riptide-r6-2cdd429` and `-80c0002`, each #211's head 2cdd429 with that tip merged
  and this round. The engine was built from the same tree.
- **Command:** `promises.sh --calm 6 --deadline-engine`, each run after `scripts/sandbox/hostload.py --wait 6
  --wait-max 1200`. One sandbox, nice 19.
- **Counting:** every run is counted, and none was refused (`~/.local/state/clearstream/d28-riptide-r6/gate/` and
  `gate2/`).

| Run | 1 drop: chrome, webkit | 2 search | 3 handoff |
|---|---|---|---|
| **80c0002 (00:51-01:17 UTC)** | | | |
| greedy on, ×3 | 3/3, 1/3 (runs 1 and 2: the known kit hold, the WebKit software-GL spin) | 3/3 kept: 3.18, 0.10, 0.12 s | 3/3 |
| greedy on, slow catalog | — | kept: 3.07 s; first key → first frame 33.77 s | — |
| **greedy on, promise 3 ×4** | — | — | **4/4 kept** (0.01-0.04 s skipped) |
| flag off, ×3 | 3/3, 3/3 | 3/3 kept: 7.14, 0.11, 0.16 s | 3/3 |
| flag off, slow catalog | — | kept: 3.99 s | — |
| **d4851ef (23:40-00:07 UTC)** | | | |
| greedy on, ×3 | 3/3, 3/3 | 3/3 kept: 3.61, 0.14, 0.12 s | 3/3 |
| greedy on, slow catalog | — | kept: 3.00 s | — |
| **greedy on, promise 3 ×4** | — | — | **4/4 kept** (0.00 s skipped each) |
| flag off, ×3 | 3/3, 2/3 (run 2: the known kit hold) | 3/3 kept | 3/3 |
| flag off, slow catalog | — | kept: 6.31 s | — |

- **Promise 3, greedy on:** 8 of 8 kept across the two gates, plus 6 of 6 in the ×3 runs. Tonight's frame-0 break
  (round 5's gate) didn't recur; another team owns that issue.
- **The webkit breaks:** all three are the known kit hold, as the gate names them (2 of 8 greedy-on webkit plays on
  80c0002, 1 of 6 flag-off on d4851ef; 0 of 6 the other way round each time).
- **Greedy ran** in every greedy-on run with promise 2: one warm started and was adopted each time. The flag-off
  runs and the promise-3 runs logged no greedy line (promise 3 plays a library file).
- **No errors:** none of the ten runs logged an ERROR, an engine API 500 or a restart that waited.
- **Load:** some plays were taken above load 8, as the gate marks them. Two greedy-on plays on d4851ef were this
  team's own test run, overlapping the gate, which wasn't repeated.
- **Not exercised by the gate:** a swap under a press (the kit's warm is never finished), pads, and a refused
  .torrent at restart. The real-libtorrent tests cover them.

### Round 7 (the Riptide routing team): the desk's round-6 MAJORs (PR #211)

Two engine MAJORs that reach the family whether greedy is on or off, and three MINORs. Each finding, its change and
its before-and-after test are in OPENING-ENGINE.md "Greedy round 7". For the family's copies:
- **A tunnel change never brings back a copy that a member's delete or a hand-over removed meanwhile,** and every
  other copy is still re-added. Before, one such copy ended the re-adds, so later copies kept a stalled handle, or a
  ghost was added back. A deleted copy's state is always gone, so no restart brings it back.
- **A parked copy's minute retry never touches the live copy the app added again.** Before, it replaced the live
  entry, or ran a warm's start-up removal over a live warm. No retry deletes a file.
- **Smaller:** the API retries only a swapped handle, and the same adopt twice answers ok. A member's stop or file
  choice during a tunnel change is kept. Health counts parked copies.

**The gate, twice, on the newest tip each time:**
- **Gate 1:** on #211's head a6d3764, which holds the tip 80c0002, at 02:13-02:43 UTC.
- **Gate 2:** on the tip 7eed5bf merged in (#215 taken-name, #218 catalog wait), at 03:22-04:03 UTC.
- **After that:** the tip then moved to 9184736 (#219, race round 5: race code and the kit's flag judging, no engine
  or greedy file). This round merges onto it cleanly, and its engine, greedy, race and kit tests pass there (368
  passed; below). It was not gated a third time.
- **Images:** `clearstream-nas:d28riptide-r7-a6d3764` and `-7eed5bf`, the engine built from the same tree.
- **Command:** `promises.sh --calm 6 --deadline-engine`, each run after `hostload.py --wait 6 --wait-max 1200`. One
  sandbox, nice 19; no test of this team's ran during either gate.
- **Counting:** every run is counted (`~/.local/state/clearstream/d28-riptide-r7/gate/` and `gate2/`). One run was
  refused at its sandbox's start, because both of the host's slots were taken by other gates, and its retry ran.

| Run | 1 drop: chrome, webkit | 2 search | 3 handoff |
|---|---|---|---|
| **7eed5bf** | | | |
| greedy on, ×3 | 3/3, 3/3 | 3/3 kept: 5.84, 0.11, 0.10 s | 3/3 |
| greedy on, slow catalog | — | kept: 3.28 s; first key → first frame 33.86 s | — |
| **greedy on, promise 3 ×4** | — | — | **4/4 kept** (0.01 s skipped each) |
| flag off, ×3 | 3/3, 2/3 (run 2: the known kit hold, the WebKit software-GL spin) | 3/3 kept | 3/3 |
| flag off, slow catalog | — | kept: 6.88 s (after one refused start) | — |
| **a6d3764 (80c0002)** | | | |
| greedy on, ×3 | 3/3, 3/3 | 3/3 kept: 4.11, 0.13, 0.12 s | 3/3 |
| greedy on, slow catalog | — | kept: 4.23 s | — |
| **greedy on, promise 3 ×4** | — | — | **4/4 kept** |
| flag off, ×3 | 3/3, 2/3 (run 2: the known kit hold) | 3/3 kept | 3/3 |
| flag off, slow catalog | — | kept: 5.46 s | — |

- **Greedy ran** in every greedy-on run with promise 2: one warm started and was adopted each time.
- **No errors:** none of the ten runs logged an ERROR, an engine API 500 or a copy not added again.
- **Load:** gate 1's greedy-on ×3 ran while another process's unniced browser tests pushed the load to 22. Its 6
  plays above load 8 are marked so, and all were kept.
- **The webkit breaks:** both are flag-off runs, the known kit hold as the gate names it.
- **Not exercised by the gate:** a tunnel change, a delete racing one, and a parked copy. The kit's runs have none of
  these; the real-libtorrent tests above cover them.

### Round 8 (the Riptide routing team): the desk's round-7 MAJOR (PR #211)

At a tunnel change, with greedy on or off, a copy whose re-add libtorrent refuses is never left with a dead handle.
It is added again from its metadata or, failing that, parked and restored a minute later. A member's delete of it
always removes its files, and nothing brings it back. A press adding a hash at the moment of its delete keeps the
press's state. The finding, change and test table is in OPENING-ENGINE.md "Greedy round 8".

**The gate:**
- **Image:** `clearstream-nas:d28riptide-r8-d7430e9`: #211's head d7430e9, which holds production's tip 166f9e9,
  plus this round. The engine was built from the same tree.
- **Command:** `promises.sh --calm 6 --deadline-engine`, each run after `hostload.py --wait 6 --wait-max 1200`. One
  sandbox, nice 19, 04:44-05:12 UTC, in the desk's tip freeze; no test of this team's ran during it.
- **Counting:** every run is counted, and none was refused (`~/.local/state/clearstream/d28-riptide-r8/gate/`).

| Run | 1 drop: chrome, webkit | 2 search | 3 handoff |
|---|---|---|---|
| greedy on, ×3 | 3/3, 3/3 | run 1 kept (7.64 s); runs 2 and 3 "not exercised" (below) | 3/3 |
| greedy on, slow catalog | — | kept: 6.01 s | — |
| **greedy on, promise 3 ×4** | — | — | **4/4 kept** (0.01-0.02 s skipped) |
| flag off, ×3 | 3/3, 3/3 | 3/3 kept: 4.82, 11.71, 0.10 s | 3/3 |
| flag off, slow catalog | — | kept: 7.39 s | — |

- **The two "not exercised":** these come from the tip's kit (#219's FLAG_PATHS). It judges the greedy flag only on a
  play that made a Play lookup, and in runs 2 and 3 the film was already on disk from run 1. Greedy ran in run 1 and
  in the slow catalog: one warm started and was adopted each time.
- **No errors:** none of the five runs logged an ERROR, an engine API 500 or a parked copy.
- **Slower searches, on 166f9e9 with or without greedy:** run 1's first key → press took 12.34 s with greedy on and
  11.66 s with it off (about 2.5 s on earlier tips). The slow-catalog runs took 38.36 and 36.73 s (about 31 s
  before). This round changes nothing on the search path; the tip's catalog-wait (#218) and gate-breaks kit (#216)
  are the changes there. Recorded, not chased.

### Round 9 (the Riptide routing team): a deleted download never comes back (PR #211)

The desk's round-8 MAJOR and MINORs, all about a deleted copy returning to the family's list:
- **A member's delete of a parked copy wins over the minute retry,** even when it lands during the retry's
  qBittorrent call.
- **It wins over a stale hand-over marker too.** The files are kept only when qBittorrent may hold them.
- **The re-add's fallback parks the copy on any error,** and rechecks where the copy's data is.
- **The round-6 swap test is deterministic:** 40 of 40 in a 4-way parallel repeat.
- **Found by that repeat, and fixed:** SIGTERM's shutdown pumped libtorrent's alerts beside the running tick, which
  could lose a copy's resume data at a restart.

The finding, change and test table is in OPENING-ENGINE.md "Greedy round 9".

**The gate:**
- **Image:** `clearstream-nas:d28riptide-r9-e541467`: #211's head e541467, which holds the tip e3f8fd3, plus this
  round. The engine was built from the same tree.
- **Command:** `promises.sh --calm 6 --deadline-engine`, each run after `hostload.py --wait 6 --wait-max 1200`. One
  sandbox, nice 19, 06:48-07:17 UTC, in the desk's freeze; no test of this team's ran during it.
- **Counting:** every run is counted, the re-run included, and none was refused
  (`~/.local/state/clearstream/d28-riptide-r9/gate/`).

| Run | 1 drop: chrome, webkit | 2 search | 3 handoff |
|---|---|---|---|
| greedy on, ×3 | 3/3, 2/3 (run 2: the known kit hold, the WebKit software-GL spin) | run 1 kept (6.20 s); runs 2 and 3 "not exercised" (the film on disk from run 1, as in round 8) | 3/3 |
| greedy on, slow catalog | — | run 1 broken: no press (below); re-run kept, 5.84 s | — |
| **greedy on, promise 3 ×4** | — | — | **4/4 kept** |
| flag off, ×3 | 3/3, 3/3 | 3/3 kept: 5.19, 0.20, 14.46 s | 3/3 |
| flag off, slow catalog | — | kept: 4.98 s | — |

- **The slow-catalog break had no press.** The kit names it: "the app's catalog warm-up stopped before the press
  (movie: the catalog upstream failed)". The app logged three "catalog fetch failed" lines and two 502s, so the
  search listed nothing. The engine was asked nothing, and this round changes nothing on the catalog path. It's the
  same class as round 5's flag-off slow-catalog break. The re-run kept, with greedy's warm started and adopted.
- **Greedy ran** in run 1 and in the slow re-run: one warm started and was adopted each time.
- **No errors:** none of the six runs logged an ERROR, an engine API 500 or an "engine tick failed".

## Day 28: the race's safety round

The race safety team, day 28, on 3db0b06 (the local tip). It closes the desk's items 1-7 in "Racing: before
CLEARSTREAM_RACE is turned on" above and measures item 8. **The flag stays off**; the lead decides. Privacy: SECURITY.md
"Day 28: the race's safety round". The engine's change: OPENING-ENGINE.md item 4's day-28 note. The kit's new swarm
option: SANDBOX.md (`SBX_SWARM_LINE`).

### The mechanisms, checked first (card rule 6)

| Item | On 3db0b06 | Where the brief or the desk differed |
|---|---|---|
| 1 plays | `_ours` read `torrents.ownership()` only | as described |
| 2 leftovers | a restart forgets every race; `_watch`'s error path only set `ended`; a removal of a copy not listed yet, or one that failed, was never tried again | eviction past `RACES_KEPT` already ended ended races first and `_end`ed the evicted one. New: with the engine on, the router's own journal makes an engine partner again in qBittorrent after a restart (`engine._again`), so a leftover can come back |
| 3 `hand_over` | the page's add of a partner B joined was written as A's fresh add, which restarts `ownership()`'s "since" | as described |
| 4 `_switch` | the brief said "looks fixed". It isn't: `_wake` and `_force_press` refuse a reserve that isn't ours, but `_switch` still paused A's winner, marked the press switched and pointed it at that reserve | the test fails on 3db0b06 |
| 5 shelve | the press's own copy as reserve is force-started while its page waits | by the time it is shelved its stage entry has been popped at "ready", so the call in flight is the wait's force-**off** (`_log_stages` → `_force(False)`), which has no "released" check: `play_released` alone would not stop it. On the engine, force start asks nothing and a pause is libtorrent's, but a tunnel change (`_readd_all`) re-added every torrent unpaused |
| 6 errors | `_spawn` made plain tasks; `drain_background` waited its whole 2 s on a live `_watch` loop | as described |
| 7 Back | `let_go` ignored the page's own copy once a winner was decided | worse: when the winner was the page's own copy, Back's pause looked like a dead winner to `_watch`, which handed the press to the reserve and force-started it 60 s later. And when the race had removed the page's own copy, `/keep` answered 409 before `let_go` |

### The change (app/race.py unless named)

- **Item 1:** `_ours(state, race, digest, raw, history=)` also refuses when another account saved a playback position
  on the copy's file (`torrents._others_watched`, as `_others_took_part` counts it): since this account's add for a
  pause (`_shelve`, `_wake`, `_switch`, `_force_press`, `_back`), ever for a removal with data (`_remove`), as Back and
  cancel do. `_mine` reads the copy's list row for it.
- **Item 2:** each partner (after its add and submissions row) and a reserve that is the page's own copy (before its
  pause) is written to `DATA_DIR/race-copies/<hash>.json` (`_note`: hash, account, wall time; 0600, written whole),
  and removed (`_settled`) once the race no longer holds it: removed, won, handed to the page, let go, or someone
  else's. `sweep_left` runs in each round of `watch.keep_sweeper` (at start-up, then every 60 s), whatever the flag,
  for entries no live race holds. It removes a copy with its data, as Play's cancel does (`shares_files`,
  `forget_files`, a `cancel-download` row under the race's account), only when `_leftover` holds: unfinished, still
  that account's alone (`ownership()`, another account's position ever), and nobody, that account too, added, joined
  or saved a position on it since the entry. Anything else is forgotten and left as it is. An unlisted entry is looked
  for again until `LEFT_KEEP` (3 h) passes. `_watch`'s error path now `_end`s the race (its partners go). `_remove`
  keeps the entry when the copy isn't listed yet or the removal failed.
- **Item 3:** `hand_over` is async and returns False unless `_mine`; the page's add then stays a join.
- **Item 4:** `_switch` first checks the reserve: someone else's, and the race drops it, leaves the winner as it is
  and makes no hand-over.
- **Item 5:** `_shelve` calls `watch.play_released`, pauses, waits (at most `FORCE_SETTLE`, 10 s) for the force-start
  calls in flight at that moment (`watch._forcing`), then pauses once more. `opening_engine/engine.py` `_readd_all`
  keeps each torrent's own paused flag.
- **Item 6:** `_spawn` goes through `watch._background` (which now returns its task), so a task's error is logged
  ("background qBittorrent call failed", with the error). The races' looks are in `_loops`; `drain_background` calls
  `race.stop_looks()` first.
- **Item 7:** `let_go(..., back=True)` from `/keep` and cancel (and from `/keep`'s 409 path) on the page's own copy
  after a win ends the race and runs `_back`: the winner is released (`play_released`) and, if `_ours`, paused with a
  `kept-download` row, exactly as `/keep` keeps the page's own copy (Play again resumes it; the kept-copy sweep removes
  it unplayed after 30 min). The reserve goes, unless it is the copy the page itself just kept or cancelled.

### Tests

`tests/test_d28_race_safety.py`, **14 tests** (13 fail on 3db0b06, each on its behaviour; 1 guard passes there), on
tests/test_d27_race.py's fake swarm with each copy's file where the race's media rows are (so positions are found) and
qBittorrent 5.1's setForceStart, which starts a stopped torrent on or off (the Jetson's).

| Test | Item | What fails on 3db0b06 |
|---|---|---|
| `test_a_partner_b_streams_without_joining_is_never_paused_or_removed` | 1 (A/B, caps of 1, B's work counted: 0 calls) | the 2160p copy removed, the 720p paused under B |
| `test_partners_left_by_a_restart_are_removed_and_nobody_elses_copy_is_touched` | 2 | the partner left downloading |
| `test_a_race_whose_look_fails_removes_its_partners` | 2 | the partners left after the error |
| `test_the_journal_names_only_the_race_s_own_copies` | 2 | no journal |
| `test_a_page_s_add_of_a_partner_b_joined_stays_a_join_and_never_cancels_b_s_copy` | 3 | `joined: false`, then A's cancel deletes B's copy |
| `test_guard_a_page_s_add_of_its_own_race_s_partner_is_still_its_own` | 3 (guard) | passes before |
| `test_a_dead_winner_never_hands_over_to_a_reserve_b_watched` | 4 | the press switched to B's reserve |
| `test_a_force_start_switch_off_in_flight_never_restarts_the_shelved_reserve` | 5 | the reserve `downloading` |
| `test_a_tunnel_change_keeps_a_paused_engine_copy_paused` (real libtorrent) | 5 | re-added unpaused |
| `test_a_race_task_s_error_is_logged` | 6 | no log record |
| `test_shutdown_never_waits_on_a_live_race_look` | 6 | the drain runs past 5 s |
| `test_back_after_a_win_reaches_the_winner[partner-won]`, `[partner-won-own-removed]`, `[own-won]` | 7 | the winner downloads on; own-won: the reserve resumed, `forcedDL`, tagged `cs-forced` |

Related suites with the change (CI image `release-52f7ba5`, `--ci --libtorrent`, 2026-11-28 14:08 UTC, load 5.0):
**281 passed, 0 failed, 19 xfailed** in 20 files: test_d27_race, test_d28_race_engine, test_d27_shared_back,
test_cancel_guard, test_d27_ownership, test_d27_presence, test_d28_hold, test_d27_greedy, test_d28_greedy_engine,
test_d27_getplay_speed, test_d22_play_stages, test_d2_handoff, test_engine_contract, test_engine_router,
test_opening_engine_lt, test_opening_engine_warm, test_sandbox_d27_engine (the kit's swarm change), the privacy
manifest's scan, the timing lint, and this file.

### The gate (image `clearstream-nas:d28racesafe-3db0b06`: the merge result, 3db0b06 plus this change)

`promises.sh --deadline-engine --calm 6`, desktop, 2026-11-28 13:42-13:57 UTC; JSON and logs in
`~/.local/state/clearstream/d28-race-safety/gate/`. Every run counted. Promise 2's late checks SKIP with the engine
(they need the fake qBittorrent), as for every engine gate.

| Run | Flags | Promises | Result | Promise 2: press → first frame | Load at start |
|---|---|---|---|---|---|
| race-1 | `CLEARSTREAM_RACE=true` | 1 (Chrome, WebKit), 2, 3 | 4 of 4 kept | 5.38 s | 2.3 |
| race-2 | same | same | 4 of 4 kept | 6.26 s | 5.1 |
| race-3 | same | same | 4 of 4 kept (WARN: Chrome's first fragment 2.2 s after the release) | 4.68 s | 5.2 |
| race-slow | same, `--only 2 --slow-catalog 25` | 2 | kept (first key → frame 36.1 s: the 25 s catalog wait) | 5.49 s | 5.7 |
| off-1 | none | 1, 2, 3 | 4 of 4 kept (promise 1 taken at load 8.1) | 6.42 s | 4.3 |

- **5 runs, 17 promise results: 17 kept, 0 broken.**
- **The race never ran in the gate.** The kit's `--deadline-engine` index offers one copy of the gate's title
  (`releases` for tt0133093 in race-2's sandbox: one 1080p choice, no alternates), so the press has no partner, and
  the app logged no `race …` line. The gate shows the flag costs nothing where it can't race, not the race itself. The
  race runs in the swarm measure below (three copies), and in the tests. A gate that races needs the kit's
  `--deadline-engine` index to offer the measure's three copies (next steps).

### Press → ready on the kit's swarm

The routing team's driver (`measure.py`, copied unchanged; "Day 28: the race and the warms in the engine" above), the
same three copies of the kit's 278 MB MKV, 30 s on the sheet before each press, one sandbox per arm and scenario,
image `d28racesafe-3db0b06`, 2026-11-28 14:00-14:25 UTC, load 2.3-6.8 at the presses (two presses above 6, marked).
Records, the driver and the app's `race …` lines (hashes cut) per sandbox: `~/.local/state/clearstream/d28-race-safety/measure/`.

| Arm | Swarm | Press → ready (s) | Median |
|---|---|---|---|
| engine alone, healthy | 1 seeder, 4 MiB/s per copy | 7.03, 4.65, 3.53 | 4.65 |
| engine + race, healthy | same | 7.30, 8.23, 10.39 | 8.23 |
| engine alone, dead first copy | same | 25.42, 26.52, 26.70 | 26.52 |
| engine + race, dead first copy | same | 16.54, 12.94, 14.15 (6.8) | 14.15 |
| engine alone, healthy | one 2 MiB/s line every copy shares (first try, below) | 6.97, 9.11, 11.36 | 9.11 |
| engine + race, healthy | same | 23.18, 24.07, 20.58 (6.0) | 23.18 |
| engine alone, healthy | `SBX_SWARM_LINE=2097152` (the kit as shipped) | 11.42, 10.22, 10.21 | 10.22 |
| engine + race, healthy | same | 25.26, 24.01, 19.39 | 24.01 |

- **24 counted presses, 24 ready.** The race started in every race-arm press (3 copies) and was decided after
  7.1-25.1 s, never `steady` (one peer per copy, under `SUSTAIN_PEERS`). Each race-arm press then took the new Back
  path when the driver's clean-up cancelled the press's copy (`race ended by Back`, 0.1-0.2 s after the decision).
- **The first two rows agree with the routing team's** (engine alone 5.76 and race 7.12 s medians healthy; dead 26.55
  and 14.13 s): with its own 4 MiB/s per copy, the race costs a healthy press 1-4 s (its rate window and grace, one
  peer) and halves the dead-first-copy wait.
- **Item 8, the shared line: the race slows the press's own copy.** With one line for every copy (the family's NAS
  has one), engine + race took 2.3× the engine alone (24.0 against 10.2 s median): the two partners take two thirds
  of the line until the decision, and with one peer no copy is "steady", so the race waits for its grace too. These
  rows can't split the two causes. On qBittorrent the partners waited in its queue instead; with the engine they
  share the line at once.
- **Several seeders: not measured.** The first line arms ran 3 seeders in the swarm container (a kit option tried
  and removed): all three sit on one IP, and libtorrent (the engine's default) allows one connection per IP, so they
  were one peer, and only that seeder's third of the 6 MiB/s line reached the engine: in effect the 2 MiB/s line,
  which the shipped-kit rows confirm. Several real peers need a seeder container each.
- **Before the flag goes on** (the lead's call): on a shared line a healthy press pays for the race even when its own
  copy is fine. Options: start the partners only once the press's copy looks slow (the page's old swap rule, server
  side); or give partners a share of the line (the engine's per-torrent download limit) until the decision; or count
  "steady" by rate alone on a swarm with one peer. Measured here, not built.

### Limits

- **A member streaming a partner before the player's first saved position** is not yet "watching" it for `_ours`.
  `_handed_media` was weighed and rejected: any member who merely opens the title sheet is handed the ready partners'
  ids, so A's partners would download whole whenever someone else looked at the same title, and A's Downloads would
  show it (a content-level bit: someone opened this title). A position saved, a join or an add all count.
- **After a restart the page's wait no longer has its race**, so its own copy's row stops standing for the winner. A
  reserve that is the page's own copy is removed by `sweep_left` like a partner. Play again finds the winner (the
  account's own download of the title).
- **Back after a win keeps the winner** (paused, `kept-download`), as Back keeps the page's own copy. A cancel of the
  page's own copy keeps the winner too: it has data by then.
- `sweep_left` runs with the flag off too: one look at an empty folder per sweep round (60 s).
- Desk item 9's notes (the flag-off test's call kinds, the stage metrics' hand-over entries, `_force_press` marking a
  copy forced when the call failed) are not done here.

### Next steps (ranked)

1. Decide the shared-line cost before the flag goes on (the measure above: 24.0 against 10.2 s on one 2 MiB/s line):
   delay partners until the press's copy looks slow, or cap them until the decision. **Decided and done: round 3.**
2. The lead's real re-measure of `CLEARSTREAM_RACE` on against off.
3. The kit's `--deadline-engine` index offering three copies of the gate's title, so promise 2 races in the gate; and
   a seeder container per peer, so "steady" (2 peers) can be measured. **Done: round 3.**
4. Desk item 9's notes.

### The merge desk's review (PR #205, 2026-11-28)

Production runs this with the race off. With the flag off, the race does nothing except `sweep_left` reading an empty
folder each round, plus the engine's `_readd_all` change. `let_go(back=True)` returns at once, and so do
`hand_over` and `stop_looks`. Nothing writes a journal until a race runs, so production has none.

The sweep removes a copy only when all of these hold:
- the copy is unfinished;
- the race's account still owns it alone;
- nobody has a submissions row since the journal's `at`;
- no other account has saved a position on it, and no position is newer than `at`.

Files go only when nothing else shares them.

**Fixed by the desk:**
- **MAJOR (race on only), `_back`:** `watch.play_released` ran before the `_ours` check. When member B had joined A's
  winning partner and B's Play wait was force-starting it, A's Back marked B's wait released, so B's own force-on undid
  itself and paused B's copy (the day-27 P0 class). It is now released only inside the `_ours` branch, as `/keep`,
  `_shelve` and `_remove` already do.
  `test_back_after_a_win_never_releases_a_winner_b_joined` fails on e399ad0 and passes now.
- **MINOR (race on only), `sweep_left`:** the race-held set was computed once, before the sweep's awaits. A `_start`
  whose `_note` landed before `race.copies` could lose a partner it had just added. The sweep now checks `_held`
  again just before each delete.
- **MINOR (runs in production), the engine's `_readd_all`:** a copy libtorrent paused itself on an error (a NAS drop,
  a full disk) now comes back running after a tunnel change, as before. Only a copy paused with no error stays paused
  (`st.errc`).
- **MINOR (privacy):** the manifest's `_loops` entry now describes the on-disk journal: the account name, and how
  long each entry is kept, including after an account is deleted. The manifest lists in-memory stores only, so the
  journal note sits there rather than as a key of its own.

**For the team (before the flag goes on):**
- `_shelve` waits on every force call in flight (`watch._forcing`), the family's included, for up to 10 s inline in
  `_look`. Filter it by hash.
- An add made outside Clearstream (the qBittorrent web UI) writes no submissions row. Within `LEFT_KEEP` (3 h), the
  sweep could remove such an add if its hash matches an unlisted journal entry. That needs the race to have run first.
- The sweep can run at the same time as an `_end`-spawned `_remove` on the same copy, writing two `cancel-download`
  rows.
- `_others_watched` returns 0 for a download with no folder of its own (`rel == "."`), as cancel already does.
- No test covers `ses.pause()` (the kill switch), then `_readd_all`, then `ses.resume()`.

Round 3 (below) closes the first and the third: `_shelve` waits only on its own copy's force calls, and one owner per
removal. The rest stand.

### Round 3: the lazy race

The lead's decision (ROADMAP "Lead decisions", 2026-11-28): the race stays off until it costs a healthy press
nothing. Built on round 2 as integrated (#205, tip 1a82e6a, the desk's review included); measured first on round 2's
worktree (3db0b06 + round 2), as the measure below says.

**The rule** (`app/race.py` `_slow`, `observe`). At the press the race is *armed*: its partners are chosen from the
account's lookup, as before, but none is added. The press's own copy plays the moment its opening is in (`judge`:
before any partner, no hold for "sustainable"). The partners start (*woken*, logged `race woken` with the reason)
on the first availability ask that finds the press's own copy:
- `error`, or its opening `held` (the server's 30 s no-growth signal): at once;
- **no bytes:** under 1 MiB (`LAZY_BYTES`) 8 s after the press (`LAZY_BYTES_AT`);
- **slow:** 12 s after the press (`LAZY_RATE_AT`), a rate over the race's window under
  max(512 KiB/s, 2 × the film's bitrate) (`LAZY_RATE_FLOOR`, `LAZY_MARGIN`).

Once woken, the race is round 2's, unchanged.

**The thresholds, from the real re-measure** (`~/.local/state/clearstream/getplay-d28-riptide/results.jsonl`, the
first copy's engine reads at 1, 3, 6-7, 10-11 and 20 s of each of the 37 counted presses; script and table:
`~/.local/state/clearstream/d28-race-safety/lazy/thresholds.py`, `firstcopies.json`):

| Signal | First copies it fires on | Their press → ready | The nearest it spares |
|---|---|---|---|
| no first MiB by 8 s | 4 (0 bytes at 7 s: 3 never sent a byte, 1 crawled after 11 s) | 37.7, 61.3, 86.7, 61.2 s | 1.1 MiB at 7 s (ready 34.2 s) |
| rate at 12 s under max(512 KiB/s, 2 × size / 2 h) | 4 (0.36-0.5 MB/s; a 49 GB remux at 2.8 MB/s against its 6.8) | 52.6, 51.9, 37.7 s, a timeout | 0.62 MB/s (ready 103.3 s, an 8 MiB-piece pack: spared), 0.9 MB/s (ready 26.9 s) |
| an error | 1 (a pack without the asked episode, `error` at 3 s) | 30.0 s | — |

- **9 of 37 presses would start partners, each ready after 29 s or never; none of the 28 others.** The real presses'
  timeout (the MP4 index, press 15) is among them; the race helps it only if a partner's `moov` is at the front.
- **The rule spares 6 slow ones** (40.1-103.3 s), each with its first MiB in by 7 s and 0.6-2.1 MB/s at 10-11 s: the
  re-measure puts them on large pieces and bandwidth spread inside the copy (its item 2), which the race doesn't
  change. Waking on them would cost the line two partners for a copy that keeps up with the film.
- **Not modelled:** how much sooner the 9 would have played. A partner then starts 8-12 s after the press, not at it;
  the swarm measure below gives the kit's number for a dead first copy.
- The re-measure's ages are from the add; the rule's are from the press's add too (`Race.pressed_at`, ``note_add``).

**Tests:** `tests/test_d28_race_lazy.py`, **5 tests** (all fail on 3db0b06, whose race is eager; `test_the_lazy_rule`
there on the missing `_slow`):

| Test | What it shows |
|---|---|
| `test_a_healthy_press_starts_no_partner_and_plays_at_its_opening` | one add; a one-peer 8 MB/s copy plays on the first ask that sees its opening (before: two partners, and the copy held as "not sustainable") |
| `test_a_dead_first_copy_wakes_the_race_after_lazy_bytes_at` | nothing else added for `LAZY_BYTES_AT`; then the partners; `why: no bytes`; the steady 720p wins |
| `test_a_slow_first_copy_wakes_the_race_at_lazy_rate_at` | a 0.2 MB/s copy with its first bytes: partners only at `LAZY_RATE_AT`, `why: slow` |
| `test_the_lazy_rule` | `_slow`'s cases (ready, error, held, too soon, no bytes, under the bitrate's margin, under the floor) |
| `test_guard_b_never_wakes_or_feeds_a_s_lazy_race` | rule 9, member A/B, caps of 1: B's asks never wake A's race; two presses, two adds |

The day-27 race tests keep their meaning: their fixture (`tests/test_d27_race.py` `_quick`) wakes the race at the
first ask (`LAZY_BYTES` never reached), which is the eager race they were written for.

**The gate that races** (item 3; SANDBOX.md "What `--deadline-engine` adds"): with the engine the gate's title is
seeded in 3 copies, and a flag-on promise 2 with none of the flag's own log lines is INCONCLUSIVE.
`tests/test_sandbox_d28_gate_race.py`, 4 tests (fail on 3db0b06). Note what a lazy race does in the gate: the gate's
copies are healthy, so promise 2's race is *armed* and its own copy wins at its opening (`race armed`, `race
decided`, no partner). That is the race a healthy family press runs. The partners' path runs in the dead-first-copy
arm of the measure below and in the tests; a dead first copy in the gate itself would break promise 2 with the flag
off too (the page's 45 s swap).

**One seeder container per peer** (item 4): `SBX_SWARM_PEERS` (SANDBOX.md).

### Round 3: CI 3598's two flakes, and one owner per removal

Both tests failed in CI 3598's parallel arm64 run and passed alone (KNOWN-FLAKES rows and the quarantine: PR #207).

| Test | The mechanism (checked, card rule 6) | Fix |
|---|---|---|
| `test_partners_left_by_a_restart_are_removed_and_nobody_elses_copy_is_touched` | **Not the overlap:** the run's log has ONE audit row (`remove-download`) and the sweep's own log line. The race fixture's media rows (`tests/test_d27_race.py` `_quick`) say `mtime 0`, older than any add, so `shares_files` takes the partner's file for a library file and the removal rightly keeps it. Whether that copy's row existed depended on which availability asks ran before the "restart". A throwaway probe with the row forced in gave `remove-download` every time | the test: the race's media rows get an mtime after their add (a download's own files), before the sweep |
| `test_back_after_a_win_reaches_the_winner[partner-won]` | a loser removed at the decision before qBittorrent listed it stays journalled for the sweep by design (`_remove`: "not listed yet"), and the test read the folder at once | the test: runs the sweep's round and waits for the journal to clear (`_until`), then checks every other copy went |

- **The overlap the desk named is real anyway.** An ended race's `_end` spawns its own `_remove`s; a sweep round at
  the same moment no longer counted that race's copies as held. Each read the partner still listed (the shared
  one-second read) and removed it: two deletes and two `cancel-download` rows.
  `test_the_sweep_and_the_race_s_own_cleanup_remove_a_partner_once` forces both at once and failed with two rows.
  **Fix:** one owner per removal (`race._claim`): the first to claim removes it; the other skips it while that runs
  and for `REMOVED_KEEP` (60 s) after (`state._race_removals`, in the privacy manifest). The right action stays
  `shares_files`'s (PT-1): the partner's partial data goes unless the library or another download shares its files.
- **Round 2's "never removed" checks were vacuous:** `_deletes` read `FakeQbit.calls`, which hold paths only, so it
  always answered `[]`. The fake now records each delete's hash and `deleteFiles`, and every such check is real (the
  torrents' presence checks beside them were real before).
- **The desk's `_shelve` item:** it waited on every force call in flight, the family's included. `watch._force`
  names each task by its hash and `_shelve` waits on its own copy's only:
  `test_shelving_never_waits_on_another_copy_s_force_call` (the item-5 test now runs Play's real switch-off,
  `watch._force`).
- **When #207 lands first:** delete its `@pytest.mark.xfail` line on the restart test (and the Back test's, if one
  was added), and mark the two KNOWN-FLAKES rows fixed by this round.

**The parallel repeat** (the CI image `release-52f7ba5`, `--ci`, with pytest-xdist 3.6.1 and execnet 2.1.1 as
requirements-dev.txt pins them, plus pytest-repeat 0.9.3, mounted for these runs only, 2026-11-28 UTC):

| Run | Tests | Result |
|---|---|---|
| 15:46, round 2's tests on 3db0b06 + round 3 so far, `-n 4 --count 20` | the 3 Back cases, the restart test, the new overlap test | 80 of 80 flaky ones passed; the overlap test 20 of 20 failed (it exposed the vacuous `_deletes`, fixed) |
| 16:06, on the tip + round 3, `-n 4 --count 20` | the 3 Back cases, the restart test, the overlap test, the desk's `test_back_after_a_win_never_releases_a_winner_b_joined` | **120 of 120 passed** |
| 16:08, the related suites on the tip + round 3, `-n 4` (27 files) | below | 379 passed, 1 failed (`test_d27_presence`'s eager-race assertion, updated: "raced" is "armed" now), 19 xfailed; that file again: 11 of 11 |

### Round 3: the gate

`promises.sh --deadline-engine --calm 6`, the race's runs with `--env CLEARSTREAM_RACE=true`, every start counted.
JSON, logs and each run's race lines (hashes cut): `~/.local/state/clearstream/d28-race-safety/gate3/` (first image)
and `gate4/` (final). One start refused (both host slots held by other teams, 14:39 UTC, `gate3/refused.txt`); no
promise ran in it.

| Gate | Image | Run | Results | Promise 2: press → first frame | The race's lines in promise 2 |
|---|---|---|---|---|---|
| first | `d28lazy-3db0b06` (3db0b06 + rounds 2, 3 before the one-owner fix) | race-1, -2, -3 | 12 of 12 kept (race-2's and race-3's promise 1 at load 9.0 and 10.1) | 5.79, 6.04, 4.29 s | armed (2 partners), decided: each run |
| | | race-slow | kept | 5.96 s | armed, decided |
| | | off-1 | 4 of 4 kept | 6.38 s | none |
| final | `d28lazy-1a82e6a` (the merge result: tip 1a82e6a + round 3) | race-1, -2, -3 | 11 of 12 kept; **1 BREAK** (below); race-2's and race-3's promise 1 at load 8.5 | 8.83, 6.92, 4.24 s | armed, decided: each run |
| | | race-slow | kept | 3.95 s | armed, decided |
| | | off-1 | 4 of 4 kept | 6.05 s | none |

- **10 runs, 34 promise results: 33 kept, 1 BREAK.** Every race-on promise 2 shows the race's own lines now (the
  3 seeded copies); a healthy press's race is armed and decided at its own copy's opening, with no partner. The gate's
  new check would have marked any of them INCONCLUSIVE otherwise.
- **The BREAK** (`gate4/race-2.log`, evidence `gate4/race-2-evidence/`): promise 1 in WebKit, "the browser's page
  stopped answering +3.2 s after the press (page.evaluate not back in 60 s; busiest WPEWebProcess 284 % CPU; 0 bytes
  unread by the browser)", the held request `seg00001.m4s` answered by the proxy; "not the known kit hold", at load
  8.5. Promise 1 plays a library file: no race code runs in it (the race's lines in that run are promise 2's). Its
  shape is the routing team's open BREAK of the day ("Day 28: the race and the warms in the engine": +3.2 s, 244 % and
  328 % CPU). By card rule 8 it stays a BREAK until its mechanism is shown. The interleaved control:

  promise 1 in WebKit, `--repeat 4`, the race's flags, tip `d28tip-1a82e6a` (a `git archive` of 1a82e6a) against
  `d28lazy-1a82e6a`, tip/mine/tip/mine, 16:28-16:52 UTC (`gate4/control.txt`, `ctl-*.log`): **tip 8 of 8 kept,
  this change 8 of 8 kept** (one tip play at load 10.5). That doesn't separate them. Over the day this team's images
  hung 1 of their 20 WebKit promise-1 plays (rounds 2 and 3, the control included), the tip 0 of 8; the class's base
  rate is about 1 in 16 (the routing team's count). It stays a BREAK, the lead's call, with its evidence kept.

### Round 3: press → ready on the kit's swarm (the lazy race)

The same driver and copies as round 2's measure above, image `d28lazy-3db0b06` (3db0b06 + rounds 2 and 3, before the
one-owner removal and the `_shelve` filter, which no measured press reached: no race ended with a removal in flight),
2026-11-28 15:48-16:05 UTC, load 2.6-5.8 at the presses. Records: `measure/results.jsonl` (arms `r3-*`), the race's
lines per sandbox: `measure/races-r3*.txt`.

| Arm | Swarm | Press → ready (s) | Median | The race's own lines |
|---|---|---|---|---|
| engine alone, healthy | 1 seeder, 4 MiB/s | 4.75, 4.67, 5.77 | 4.75 | — |
| lazy race, healthy | same | 8.15, 3.54, 4.67 | **4.67** | armed, decided at the copy's opening; never woken, no partner added |
| engine alone, dead first copy | same | 27.79, 25.44, 25.38 | 25.44 | — |
| lazy race, dead first copy | same | 19.96, 19.80, 19.87 | **19.87** | armed, woken ("no bytes", at 8 s), started, decided |
| engine alone, healthy | 3 seeder containers (`SBX_SWARM_PEERS=3`) sharing one 6 MiB/s line | 5.84, 3.52, 10.22 | 5.84 | — |
| lazy race, healthy | same | 8.09, 32.56, 5.75 | 8.09 | armed, decided `steady: true` (3 peers); never woken, no partner added |

- **18 counted presses, 18 ready.** Engine-alone healthy's 3 presses ran beside one 4-worker pytest run of mine
  (15:48-15:50 UTC).
- **Healthy: no slower than the engine alone, by construction.** A healthy lazy press adds nothing: one add, the same
  as the engine alone, and its copy plays at its opening. The medians are 4.67 against 4.75 s; the differences inside
  each arm are the swarm's (3.5-8.2 s across both arms). Round 2's eager race: 8.23 s median, 24.0 s on the 2 MiB/s
  line.
- **The shared line: the same.** No partner was ever added in the lazy arm, so the line was the press's alone. Its
  32.56 s press was the copy's own: its stage line says `gap_s` 27.9 (one opening piece, 14, held for 28 s) at
  4.4 MB/s. The lazy rule doesn't wake on a held piece before the server's 30 s `held` signal, and the engine-alone
  arm can meet the same hold (its 10.22 s press: gap 1.1 s). A wake on a held opening piece is possible, but the real
  presses' `gap_s` has a median of 13.7 s, so a 10 s rule would fire on about half of them: not done, the lead's call.
- **Dead first copy: 19.9 against 25.4 s** (−5.6 s, −22 %). The eager race of round 2 took 14.1 s here: the lazy race
  gives up 8 s (`LAZY_BYTES_AT`) to keep a healthy press free. A `LAZY_BYTES_AT` of 6 s would make it about 18 s, and
  on the real presses would also wake on one 34 s press (1.1 MiB at 7 s); not changed.
- **Several real peers** (item 4) make "steady" reachable in the kit for the first time: every race on 3 peers was
  decided `steady: true`.

### Round 3: the merge desk's review (PR #208, 2026-11-28)

**Production now** has the engine on, greedy on (since 16:54) and the race off. Three changes run there:
- `watch._force` names each force task.
- `sweep_left` runs every 60 s. It returns at its empty journal, so `_claim` and the file check never run.
- The `_race_removals` manifest row.

Nothing else runs without `race.enabled`. A greedy warm is never journalled, so `sweep_left` and `_claim` can't touch
one.

**What the desk checked and found sound:**
- **Units:** bytes, bytes/s, and the bitrate in bytes/s. A missing bitrate falls back to the 512 KiB/s floor.
- **Engine rows:** they carry no `downloaded`, so bytes are worked out as progress × size.
- **"Held":** it needs the copy to be moving, so a merely queued press never triggers it.
- **Healthy presses add no partner:** `test_a_healthy_press…` checks for a single add.
- **`_claim`:** it is released on every path (a `finally`, with no await before the `try`), and its dict empties
  itself after 60 s.
- **The test fixes:**
  - The mtime fix is honest. A file older than the add is a library file, and keeping it is right.
  - FakeQbit's delete capture matches qBittorrent 5.1's form.
- **The quarantines:** both were removed and the KNOWN-FLAKES rows deleted. The fix is recorded in CI.md
  "Day 28: flakes fixed by the merge desk".

**For the team before `CLEARSTREAM_RACE` goes on** (all race-on only):
- **MAJOR: a lazy race can hide the press's own ready copy.** `observe` drops any copy listed nowhere for more than
  10 s, the press's own included.
  - Scenario: the engine router takes a Play add but doesn't list it for 10-20 s (`PENDING_WAIT`). An unwoken race
    then has no copies left, so `judge` never runs.
  - When the row comes back ready, `rewrite` still hides its stream (`race.winner is None`). The page shows
    "Downloading…" until its own 45 s swap, or until `RACE_MAX`.
  - Round 2 had partners that could stand in. Round 3 has none.
  - Fix: when an unwoken race loses its own copy, end it. Keeping the copy instead would read as "slow" and add
    partners for a press that is gone.
  - Test: the press's copy unlisted for 11 s.
- **MINOR: `LAZY_MARGIN` (2× bitrate) calls presses that keep up "slow".** The team's own case is a 3 MB/s remux at
  4 MB/s. On a 4K remux, the partners would then share the VPN line with a press that would have played. Use 1× (the
  rule `sustainable` uses), or require the rate to be under both the bitrate and the floor.
- **MINOR: a removal is delayed, not lost.** A partner re-added within 60 s of its first removal (`REMOVED_KEEP`) is
  skipped by `_remove` and removed by the sweep after the claim expires, about 2 minutes later. Key the claim on the
  journal entry's `at`.
- **MINOR (kit): `flags_quiet`'s p2 window isn't p2's.**
  - `app_log` joins stdout and stderr, so `log.startswith(before)` fails. The `--tail 3000` window moves too. The
    whole log is then judged, so earlier lines can keep a PASS for a flag p2 never ran.
  - It never hides a break: only a PASS is demoted.
  - Fix: `docker logs --since` a time taken before p2.
- **NIT:** `sweep_left`'s `exists()` runs on the event loop.

**CI 3608's two failures, fixed by the desk:**
- **`test_platform_event_loop`:** `sweep_left`'s journal-file `exists()` ran on the event loop. It now goes through
  `asyncio.to_thread`. With an empty journal (the race off) the sweep returns before it.
- **`test_sandbox_d27_env::test_env_reaches_the_sandbox_s_app_and_only_its_up`:** round 3's `flags_quiet` correctly
  made a flag-on promise 2 INCONCLUSIVE when the app logged none of the flag's lines, and the old test's fake app
  logged nothing. `--env` still reaches only `up`.
  - The shared fake `docker` (`tests/test_sandbox_d23.py`) now answers `logs` with `FAKE_APP_LOG`, empty on its first
    read and the lines after that, as a real log grows during promise 2.
  - The env test passes both flags' logger lines.

### Round 4 (the race safety team, on 7b16995): before CLEARSTREAM_RACE goes on

The lazy race is live with the flag off (#208); production runs the engine and the greedy layer. This round closes the
desk's round-3 items and the lead's two kit items, and reads the greedy layer's weak-warm signal. **The flag stays
off**; the lead decides.

**The mechanisms, checked first (card rule 6).**
- **The MAJOR is as the desk read it.** `observe` takes a race copy listed nowhere for 10 s for removed, the press's own
  included; an unwoken race then holds nothing, `judge` never runs, and `rewrite` hides the copy's stream once it is
  listed and ready. `test_a_press_s_own_copy_listed_late_is_never_hidden` (11 s unlisted) fails on 7b16995 with
  "its own copy plays at its opening".
- **The kit's INCONCLUSIVE: not the sheet.** Promise 2 does open a title sheet (`play.py` `search_press`: the
  search card, `#title-dialog`, its Get & play), and the sheet's Play lookup (`releases …play=true`, 0.2 s before the
  press in the gate's own `play.json`) is the greedy layer's path. The cause was the logger's name: `FLAG_LINES` looked
  for `"app.greedy"`, and app/greedy.py logs as `clearstream.greedy` (its own sandboxes' logs show 6 such lines each).
  Fixed, and the path rule the lead asked for added on top.

| # | Item | Change | Test (fails on 7b16995) |
|---|---|---|---|
| 1 | MAJOR: a lazy race hid the press's own copy listed late | an unwoken race whose own copy goes unlisted past `UNLISTED_SECONDS` (10 s, named now) ends: it held nothing else, and the copy's row is the page's again (`observe`) | `tests/test_d28_race_r4.py::test_a_press_s_own_copy_listed_late_is_never_hidden` |
| 2a | MINOR: `LAZY_MARGIN` 2× | 1×, the bitrate `sustainable` judges by; the same 9 of 37 real presses fire (the 49 GB remux at 2.8 MB/s is under its 6.8 MB/s either way) | `test_a_copy_at_its_film_s_bitrate_is_not_slow` |
| 2b | MINOR: a removal claim was the hash's for 60 s | `_claim(state, digest, since)`: keeps when a removal ran; one done before the caller's copy was noted (its `Copy`, its journal `at`) is another copy's | `test_a_partner_added_again_soon_after_its_removal_is_removed_at_once` |
| 2c | MINOR (kit): `flags_quiet`'s window | one `docker logs --since` from just before promise 2 | `tests/test_sandbox_d28_gate_race.py::test_promise_2_reads_its_own_window_of_the_log` |
| 3 | kit: every greedy-on promise 2 INCONCLUSIVE | the right logger, and a flag judged only when promise 2 ran its path (`FLAG_PATHS`, from the play's requests) | `test_a_greedy_on_promise_2_that_warmed_is_kept`, `test_a_flag_whose_path_promise_2_never_ran_is_not_judged` |
| 4 | a near-empty adopted warm counts as slow at once | no race change: the greedy team's `greedy.weak_at_press` (their round 4, engine-phase.md 20:57 UTC) makes that member's own row read `held` for 30 s after the adopt, and the lazy race already wakes on `held` on the press's first ask (`_slow`, round 3). I proposed an `Added.weak` field first (20:25 UTC) and took it out once theirs was named: one signal, theirs | guards (pass on 7b16995 too): `test_guard_a_weak_warm_at_the_press_wakes_the_race_at_once` (the row held at the press: `why: held`, partners at once), `test_guard_an_ordinary_press_is_not_weak` |

- **The NIT** (`sweep_left`'s `exists()` on the event loop) was fixed by the desk in #208.
- **Item 4 lands with the greedy team's round 4:** until then nothing marks a weak warm held, and a press over one waits
  for the round-3 rule (no first MiB by 8 s).
- `test_sandbox_d28_gate_race.py`'s round-3 guard now fails on 7b16995 too (its two reads leave an empty window when
  the log stopped growing): renamed, no longer a guard.

**Tests:** `tests/test_d28_race_r4.py`, 5 tests (3 fail on 7b16995; the 2 item-4 guards pass there);
`tests/test_sandbox_d28_gate_race.py`, 3 new and the renamed one (all 4 fail on 7b16995); the shared fake `docker`
(`tests/test_sandbox_d23.py`) answers a `--since` read with the run's lines; `test_sandbox_d27_env` logs the greedy
layer's real logger name. Related suites in the CI image (`--ci --libtorrent`, `-n 4`, 30 files), 15:26 UTC:
**401 passed, 0 failed, 19 xfailed**. Parallel repeat (pytest-xdist 3.6.1 as requirements-dev.txt pins it, plus
pytest-repeat, mounted for the run only), `-n 4 --count 10` over the round-4, lazy and round-3 flaky tests: **150 of
150 passed**.

**The gate** (image `clearstream-nas:d28lazy4-7b16995`, the merge result: 7b16995 + round 4; `promises.sh
--deadline-engine --calm 6`; 2026-11-28 20:33-23:04 UTC; JSON, logs and each run's flag lines (hashes cut):
`~/.local/state/clearstream/d28-race-safety/gate5/`). Every start counted; none refused. The runner was stopped once
at its 2 h background limit while it waited for a free host slot (no run was cut short) and resumed the last three
(`gate5/rest.sh`). The image still had an `Added.weak` route that nothing sets (taken out after, see item 4): no run's
behaviour depends on it.

| Run | Flags | Promises | Result | Promise 2: press → first frame | Promise 2's flag lines |
|---|---|---|---|---|---|
| race-1, -2, -3 | `CLEARSTREAM_RACE` | 1 (Chrome, WebKit), 2, 3 | 12 of 12 kept (race-2's promise 1 at load 8.7) | 4.34, 6.37, 7.08 s | race armed, decided |
| race-slow | same | 2, `--slow-catalog 25` | kept | 6.11 s | race armed, decided |
| both-1, -2, -3 | `CLEARSTREAM_RACE`, `CLEARSTREAM_GREEDY` | 1, 2, 3 | 12 of 12 kept (both-1's promise 1 at load 9.0) | 3.52, 6.80, 5.46 s | greedy warm started, adopted; race armed, decided |
| both-slow | same | 2, slow catalog | kept | 5.60 s | the same |
| prod-1 | `CLEARSTREAM_GREEDY` (production's flags) | 1, 2, 3 | 4 of 4 kept | 6.03 s | greedy warm started, adopted; no race line |

- **9 runs, 30 promise results: 30 kept, 0 broken, 0 INCONCLUSIVE.** Every greedy-on promise 2 is judged and kept
  now (round 3's kit read them all INCONCLUSIVE); the race's and the greedy layer's own lines are in each flag-on run's
  window.
- With both flags, the press adopted its sheet's warm and its race was decided at the copy's opening, with no partner:
  the healthy press's path. The race's partner path ran in round 3's measure and in the tests; the weak-warm wake
  needs the greedy team's `weak_at_press`, not yet on the tip.
- **The load:** three promise-1 plays above 8 (8.7, 9.0) from other teams' work; my 4-worker test run met another
  team's pytest at 15:30 UTC (1-minute load 19-20, outside any gate run).


### Round 4: the merge desk's review (PR #214, 2026-11-28)

**With the race off (production), nothing here is reachable.** `observe`, `pressed` and `_slow` run only with the
race enabled, and `sweep_left` returns at its empty journal. The kit fix (`FLAG_LINES`, `FLAG_PATHS`, the
`--since` window) runs on the host only. **`CLEARSTREAM_RACE` must stay off until these are fixed:**

- **BLOCKER (race on): the 10 s end never fires with production timings.**
  - The engine lists a Play add late, at 10-20 s. While the press's copy is unlisted it has no samples, so at 8 s
    (`LAZY_BYTES_AT`, from `pressed_at`) `_slow` says "no bytes" and the race wakes and adds partners.
  - At 10 s the press's copy is popped. `woke` is now set, so the new end never fires. When the copy comes back
    ready nothing judges it again, and `rewrite` hides its stream until a partner wins, or until `RACE_MAX`.
  - The same pop hits woken races. The 10 s counts from `c.added`, not from when the copy went missing, so one list
    without the copy pops it at once.
  - `tests/test_d28_race_r4.py` sets `LAZY_BYTES_AT` to 30, which hides this.
  - Fix:
    - track "unlisted since" per copy, and pop only after 10 s of being unlisted the whole time;
    - never pop `race.handle`, and put it back when it is listed again;
    - skip the "no bytes" rule while the press's copy has never been listed;
    - re-run the test at `LAZY_BYTES_AT` 8.
- **MAJOR (race on): the weak-warm wake needs `greedy.weak_at_press`, which lands with #211 (greedy round 5), not
  here.** The guard test passes only because it patches `partial.stream_option`. Land #211 first, or say so.
- **MINOR: when the router rescues the add at 20 s (`PENDING_WAIT`),** the fixed race has already ended at 10 s, so
  it never wakes for the slow press it exists for. Set `UNLISTED_SECONDS` above `PENDING_WAIT`, at about 25 s.
- **MINOR: a short window still delays a removal.** `_release` stamps the removal after `forget_files` and `record`,
  so a re-add in those awaits is swept 60-120 s later. Take `removed_at` right after `qbit.delete`. Converting
  `noted` from monotonic to wall time also mixes clocks.
- **MINOR (kit): "not exercised" now reads KEPT.** A gate meant to clear the race can pass without ever running it.
  For the flag under test, keep it INCONCLUSIVE, or name it in the summary.
- **NIT: `tests/test_sandbox_d27_env.py` no longer tests the flag lines.** Its fake play has no request events, so
  both flags are skipped. Add the Play wait's events to the fake `play.json`.

**Checked and fine:**
- The `--since` window: Unix seconds against Docker's own UTC timestamps.
- `LAZY_MARGIN` at 1×: an unknown bitrate falls back to the 512 KiB/s floor, and the comparison is strictly less
  than.
- The claim is released on every path and expires after 60 s.
- The privacy manifest changed only in wording.

### Round 5 (the race safety team, on #214's head 8795c91): the BLOCKER at production timings

**The flag stays off**; the lead decides.

**Checked first (card rule 6).** The BLOCKER is as the desk read it, and its test fails on 8795c91 at production's
`LAZY_BYTES_AT` (8 s): the press's copy listed nowhere has no samples, so at 8 s "no bytes" woke the race and added
its partners; at 10 s (counted from its add, not from when it went missing) the copy was dropped; `woke` was set, so
round 4's end never fired, and the copy's stream stayed hidden when it came back. **One premise doesn't match the
evidence:** "the engine lists a press's copy 10-20 s late" is the router's worst case (`PENDING_WAIT`, 20 s, after
which it rescues the add into qBittorrent), not what production showed: the morning re-measure read 48 of 48 engine
adds in the engine's list about 1 s after the add (median 1.03 s, max 2.27 s; getplay-d28-riptide/REPORT.md "The
engine path"). The fix is for that worst case.

| # | Item | Change (app/race.py) | Test (fails on 8795c91) |
|---|---|---|---|
| 1 | BLOCKER | the press's own copy is never dropped from its race (its page's cancel, keep or removal lets it go, `let_go`); a copy is taken for removed only after `UNLISTED_SECONDS` listed nowhere on end (`Copy.unlisted_since`, reset whenever it is listed); "no bytes" never wakes the race on a copy never listed (no samples: no evidence of a dead copy). Round 4's end is gone | `tests/test_d28_race_r5.py`: `test_a_press_s_copy_listed_late_never_wakes_the_race_and_plays_at_its_opening` (12 s unlisted from the press), `test_a_woken_race_s_own_copy_missing_for_a_while_still_plays_when_it_comes_back` (the 8 s wake first, then 11 s missing), `test_a_partner_missing_from_one_list_stays_in_its_race` |
| 2 | MINOR: the router's rescue at 20 s | `UNLISTED_SECONDS` 25 s, above `PENDING_WAIT`: a rescued add is still its race's; its first list then reads "no bytes" and wakes the race for the slow press it exists for | the first test above (the race not ended, never woken while unlisted) |
| 3 | MINOR: the removal stamp | taken, and the claim released, right after the delete (before `forget_files` and the audit row), in `_remove` and `sweep_left`; `Copy.noted` is wall time from the start (no monotonic-to-wall conversion) | round 4's `test_a_partner_added_again_soon_after_its_removal_is_removed_at_once` (passes) |
| 4 | MINOR (kit): "not exercised" read KEPT | a flag whose path promise 2 never ran makes it INCONCLUSIVE, never kept (`promises.py` `p2`) | `tests/test_sandbox_d28_gate_race.py::test_a_flag_whose_path_promise_2_never_ran_is_never_kept` |
| 5 | NIT: the env test no longer tested the flag lines | the shared fake kit's promise-2 `play.json` has the Play lookup's and Play wait's requests, as a real one (`tests/test_sandbox_d23.py`) | `test_sandbox_d27_env` judges both flags again |

- **The MAJOR (the weak-warm wake) is a guard, not a dependency.** The race needs nothing from #211: it wakes on its
  own press's row reading `held`, which #211's `greedy.weak_at_press` makes it read. Until #211 lands nothing makes a
  weak warm's row held, and such a press waits for the 8 s rule. The guard
  (`test_guard_a_weak_warm_at_the_press_wakes_the_race_at_once`) patches the row, as #211 will make it; it passes on
  8795c91 and after #211 alike.
- Round 4's `test_a_press_s_own_copy_listed_late_is_never_hidden` stands (its docstring updated): with its 30 s rule
  it now passes for round 5's reason.

**Tests:** `tests/test_d28_race_r5.py`, 3 tests (all fail on 8795c91); the kit test above (fails on 8795c91). Related
suites in the CI image (`--ci --libtorrent`, serial, 31 files): 403 passed, 1 failed (`test_the_lazy_rule`: its
hand-made copy had samples but no "listed" mark; the rule now reads "never listed" as "no samples", which only a listed
copy has), then the race files again: 60 of 60. Parallel repeat (`-n 4 --count 5`, pytest-xdist as
requirements-dev.txt pins it, mounted for the run only) over round 5's, round 4's and round 3's race tests: **65 of 65
passed**.

**The gate** (image `clearstream-nas:d28race5-8795c91`, the merge result: 8795c91 + round 5; `promises.sh
--deadline-engine --calm 6`, each run after the kit's `hostload.py --wait 5 --wait-max 1200`; 2026-11-28 23:48 to
11-29 01:22 UTC; JSON, logs and each run's flag lines (hashes cut): `~/.local/state/clearstream/d28-race-safety/gate6/`).
Every start counted; none refused.

| Run | Flags | Promises | Result | Promise 2: press → first frame | Promise 2's flag lines |
|---|---|---|---|---|---|
| race-1, -2, -3 | `CLEARSTREAM_RACE` | 1 (Chrome, WebKit), 2, 3 | 12 of 12 kept (race-2's promise 1 at load 10.5) | 6.11, 10.20, 8.92 s | race armed, decided (never woken) |
| race-slow | same | 2, `--slow-catalog 25` | kept | 5.32 s | race armed, decided |
| both-1, -2, -3 | `CLEARSTREAM_RACE`, `CLEARSTREAM_GREEDY` | 1, 2, 3 | 12 of 12 kept (promise 1 at load 9.5, 10.1, 12.8) | 5.73, 3.34, 6.11 s | greedy warm started, adopted; race armed, decided |
| both-slow | same | 2, slow catalog | kept | 6.65 s | the same |
| prod-1 | `CLEARSTREAM_GREEDY` (production's flags) | 1, 2, 3 | 4 of 4 kept | 6.47 s | greedy warm started, adopted; no race line |

- **9 runs, 30 promise results: 30 kept, 0 broken, 0 INCONCLUSIVE.**
- Promise 2's 10.20 and 8.92 s (race-2, race-3): their races were never woken, so the press's own copy played at its
  opening, and nothing of the race added to them; the swarm and the host (other teams' work: six promise-1 plays above
  load 8) did.
- As in round 4 the gate's presses are healthy: the partner path (woken races) runs in the tests and in round 3's
  measure.

## Day 28: a failed qBittorrent adoption keeps its files

The qbit-adopt team, on 7b16995 (the local `origin/main`), 2026-11-28 21:26-22:00 UTC. This
is round 2's MAJOR ("Round 2" above: after the adopt was sent, never delete) in the qBittorrent adoption, which round 2
fixed only for the engine. Greedy-on only. With `CLEARSTREAM_GREEDY` off, `claim` is never reached.

### The mechanism (confirmed on 7b16995 before the change)

Round 4 reported that the qBittorrent adopt "still drops a warm together with its files after a set_location error".
Every name in the report exists on the base: `Greedy._adopt`, `QbitClient.set_location`, `Greedy._drop`/`_gone`,
`Greedy._adopt_engine` and `torrents.ownership()`. The report holds, and the bug is wider than it says.
- `_adopt` runs six qBittorrent calls in one `try`: a read, `set_location`, the move wait's fresh reads,
  `set_download_limit`, `force_start` and `remove_tags`.
- On **any** `QbitError` from any of them, it ran `_drop([warm])`, which is `qbit.delete(delete_files=True)` on the
  hash. The call doesn't check where the torrent is now.
- Two of those errors leave the data in the save path, not the warm's dot-folder:
  - a `set_location` whose answer is lost (a read timeout after qBittorrent moved the data);
  - a later step failing after the move finished (a 5xx from `setDownloadLimit`, a lost `removeTags`).
- In both cases the delete removed files from `/downloads`. Those files are the press's own copy, so the member's press
  lost the bytes it had just asked for.
- **Unverified (not checked against qBittorrent's source here):** qBittorrent's move may also keep a same-named file
  that is already in the save path (libtorrent's `dont_replace`) and treat it as the torrent's file. An example is a
  download someone removed with "keep files", which is now in the library. The delete would then remove the library's
  file. The engine-side twin was the desk's MINOR (`move_storage` replacing same-named files). The fix below doesn't
  depend on which of the two qBittorrent does.
- **The engine side, after round 2:** `_adopt_engine` removes nothing once `adopt_warm` is sent, unless the engine
  answered no (a 4xx, `_refused`). It never adds more calls after the adopt.

### The change (`app/greedy.py`)

- `Greedy._adopt` sets `moved` once `set_location` has answered.
- On a failure, the warm goes **with** its files only when qBittorrent answered no before the move (`not moved and
  _refused(exc)`, a 4xx). In that case the data is untouched in `.cs-warm/<slot>`.
- In every other case it goes **without** its files: a `set_location` with no answer, a 5xx, or any step after the
  move. The press then makes an ordinary fresh add at the save path, and qBittorrent checks any data it finds there.
- `Greedy._drop`/`_gone` take `files` (default True, so every other removal is unchanged). With `files=False`, the
  wait looks for the hash among all tagged rows, not only those in the warm folder, because the move may have taken it
  out.
- `torrents.ownership()` isn't needed. The rule never deletes files that might be in the save path, whoever owns a
  same-named file there, so it decides nothing about ownership (card rule 9).

**Decision (PRODUCT.md):** let the warm go without its files, and have the press add afresh.
- *Fast:* the moved bytes are reused after qBittorrent's check, not fetched again.
- *Reliable:* the press never fails, and never loses its copy or anyone's file, because of a warm.
- *Simple:* one rule, the same as round 2's.
- Rejected, **adopt in place:** it needs the very calls that just failed (untag, lift the limit). A copy left in the
  dot-folder would also never reach the library.
- Rejected, **keep it as a warm:** warms are hidden from `_present`, so the press's add of the same hash is refused as
  a duplicate. `tend` would also later expire the warm WITH its files from the save path, the same bug again.
- Rejected, **fail the press loudly and leave the files:** it breaks the Get & play promise for a fault in a head
  start.

### Tests (`tests/test_d28_greedy_qbit_adopt.py`, the CI image `clearstream-nas:release-52f7ba5`)

The fake is `MoveFailsQbit`, which is `GreedyQbit` with one adoption step failing. Its `wiped` list records where
each delete with files took them.

| Test | Before (7b16995) | After |
|---|---|---|
| `test_an_adoption_failing_after_its_move_was_asked_never_deletes_files[lost]`: setLocation moves, then its answer is lost (`httpx.ReadTimeout`) | FAIL: `wiped == ['/downloads']` | pass: one delete with `deleteFiles=false`, then the press's own `add` + `topPrio` at `/downloads`, untagged; no warm kept |
| `…[limit]`: the move is done, then setDownloadLimit answers 500 | FAIL: `wiped == ['/downloads']` | pass, as above |
| guard `test_guard_a_move_qbittorrent_refuses_still_takes_the_warm_s_own_files` (409) | pass | pass: wiped only `/downloads/.cs-warm/<slot>`, then a fresh add |
| guard `test_guard_the_normal_adoption_is_unchanged` | pass | pass: setLocation, setDownloadLimit, setForceStart, topPrio, removeTags; no add, no delete |

No member A/B test was added because no shared state changed. The failure path only runs on the pressing member's
own warm (`claim` adopts only `warm.account == account`). The removal is still one `delete` call, with a different
flag. Another account's warm still goes through `_drop`'s default (`files=True`, in its own folder). The existing
A/B tests in `tests/test_*greedy*` run unchanged (results in the final report's run).

### Limits and next steps (ranked)

1. **A failed removal of a moved warm is never retried.** If qBittorrent also fails the without-files delete, a
   tagged, hidden torrent stays in the save path. `_untracked` and `sweep_left` only look inside `.cs-warm/`, and a
   later add of that copy is refused as a duplicate until someone removes it by hand. Reaching this takes two
   qBittorrent failures in a row.
   - Fix: keep such hashes in a set that `tend` retries without files, and let `claim` remove them before an add.
2. **`_untracked` can still delete a warm mid-move WITH its files**, because it trusts `save_path` inside
   `.cs-warm/`. The move wait gives up after `MOVE_WAIT`, so a slow move can still be in progress.
   - Fix: skip rows whose `state` is `moving`.
3. **Leftover files after an unanswered `set_location` that didn't move.** The warm's opening (at most
   `greedy_warm_bytes`, 64 MiB) is left in `.cs-warm/<slot>`, and nothing sweeps stray files there.
   - Fix: at start-up, a sweep of slot folders that no torrent uses.
4. Check qBittorrent 5.1's `setLocation` against same-named files in the save path. If it keeps them, the successful
   adoption takes a library file as the torrent's own, and a later "remove with files" deletes it.

## Day 28: warm clean-up after a failed adoption

The warm-cleanup team, 2026-11-28 21:45-22:15 UTC. The base was 7b16995 (the local
`origin/main`) with two working trees applied on top: greedy round 4 (`d28-riptide-r4`, which
applied cleanly) and the qbit-adopt fix (PR #212). The qbit-adopt tree didn't apply as a plain patch on top of round 4
(context drift in `greedy.py` and ROADMAP.md), but a three-way merge against 7b16995 had no conflicts. These changes
are for qBittorrent warms only. They don't touch the engine's adopt or `engine._fresh_handle`, and they don't depend on
round 4. Greedy-on only.

The rule throughout: no path removes files outside the warm's own `.cs-warm/<slot>`, whoever owns them. Evidence:
`~/.local/state/clearstream/d28-warm-cleanup/`.

### The open items, checked against the code first, and what was done

1. **A moved warm whose removal without its files failed was never retried.** Confirmed: `_untracked`, `claim`'s
   `rows` and `sweep_left` see only rows whose `save_path` is in `.cs-warm/`. So the hidden, tagged torrent stayed, and
   every later add of its copy got qBittorrent's "Fails." (a 422 to the press).
   - Fixed: `Greedy._kept` holds hashes whose removal without files is still pending (`_gone(files=False)` adds them
     and drops each one qBittorrent no longer lists).
   - `tend` asks again (`_forsake`), only while qBittorrent lists the hash with TAG.
   - `claim` removes such a hash, without files, as the press's one removal, before its add.
   - `_start` never warms a kept copy.
2. **`_untracked` could remove a warm mid-move WITH its files.** Confirmed: a row is reachable whose `state` is
   `moving` while its `save_path` still reads the slot, for example after item 1's failed removal, or after a restart
   in the middle of an adoption. `claim` and start-up's `sweep_left` had the same flaw.
   - Fixed: in all three, a `moving` row goes without its files (`_moving`), and the rounds retry it through item 1.
3. **Leftover files in `.cs-warm/<slot>` after an unanswered `set_location` that moved nothing.** Confirmed, but
   **not built** as a sweep. The app mounts `/downloads` read-only (docker-compose.yml), so it can't delete a file.
   qBittorrent's API deletes only a torrent's own files. The engine, the only other writer, is being reworked in
   round 5.
   - Built instead: a failure before `setLocation` is sent (the new file-list read) moved nothing, so the warm goes
     with its own files (`sent` in `_adopt`).
   - Proposed: an engine call that empties a slot folder the app names as unused. The engine checks the folder is
     `.cs-warm/<n>` (`lease.check`) and that it holds no warm of its own.
4. **qBittorrent 5.1's `setLocation` over same-named files: real** (probe: TORRENT-ENGINES.md "Day 28: qBittorrent's
   move keeps same-named files").
   - Fixed: `_adopt` asks `_taken` (the PT-60 name rule) before the move. A taken name means no move: the warm goes
     with its own files and the press adds afresh.
   - The press now gets the answer it gets with the flag off. For a member's magnet that is the 409
     `ALREADY_ON_DISK`. Before this fix, the adoption made that press succeed by taking over the file.
5. **Bytes a moved warm leaves in `/downloads` when it is dropped without its files and the press never adds again**
   (the desk's item). **Not built: it can't be made provable** with these tools.
   - The only writer that could reclaim the bytes is qBittorrent: re-add the hash at `/downloads`, then delete with
     files. That deletes whatever sits at those names at the moment of the delete, and between any check the app makes
     and that delete, another download can take the same name.
   - A hash-tracked record (the hash, its file names, and each file's inode, size and mtime after the drop) narrows
     that window. It can't close it: qBittorrent can't do "delete only if unchanged", and the app can't write.
   - A magnet re-add also has no file list until peers send metadata, and may fetch more bytes first.
   - What item 4's fix adds: every name such a warm wrote was free just before its move, so the leftover is the warm's
     own bytes only. It is at most one opening (`greedy_warm_bytes`, 64 MiB) per failed adoption, unlisted.
   - Proposed: let the engine do it, or nothing. The engine can open the file, compare what it holds with the record
     and unlink it in one process. That still races another writer of the same name, so it needs the lead's call on
     whether "provable" can mean "the same inode, size and mtime".

### Tests (`tests/test_d28_warm_cleanup.py`, the CI image `clearstream-nas:release-52f7ba5`)

The fake is `CleanupQbit` (qbit-adopt's `MoveFailsQbit`, plus failing removals without files, and a failing file
list). `GreedyQbit` (tests/test_d27_greedy.py) now answers `torrents/files` for its torrents, as qBittorrent does.

| Test | Before (the applied trees) | After |
|---|---|---|
| `test_tend_removes_a_moved_warm_whose_removal_failed_without_its_files_and_its_copy_can_then_be_added` | FAIL: still listed after a round | pass |
| `test_a_press_of_that_copy_removes_the_moved_warm_without_its_files_before_its_add` | FAIL: 422 "duplicate" | pass |
| `test_b_s_press_does_the_same_work_whether_or_not_a_s_stuck_warm_is_of_its_copy` (member A/B, SLOTS 1) | FAIL: (422, 201) | pass: the same work, both added |
| `test_an_untracked_warm_whose_data_is_moving_goes_without_its_files[tend, press, start-up]` | FAIL ×3: `wiped == ['/downloads/.cs-warm/3']` | pass |
| `test_an_adoption_never_moves_a_warm_over_a_name_taken_in_the_save_path` | FAIL: setLocation sent | pass |
| guard `…a_retried_removal_only_takes_rows_still_tagged_as_warms` | pass | pass |
| guard `…after_a_normal_adoption_rounds_remove_nothing` | pass | pass |
| guard `…an_untracked_warm_at_rest_in_its_folder_still_goes_with_its_files[tend, start-up]` | pass | pass |
| guard `…an_adoption_with_other_files_in_the_save_path_is_unchanged` | pass | pass |
| new-path guard `…an_adoption_whose_file_list_fails_moved_nothing_so_takes_only_its_own_files` | FAIL (no look before) | pass |

The after-run used the new file plus `tests/test_*greedy*`, `test_platform_privacy_caches.py` and
`test_d27_presence.py`: 66 passed. The callers' run (`test_opening_engine_warm.py`, `test_d28_race_engine.py`,
`test_torrents.py` and `test_playnow_pack_opening.py`) had 45 passed and 7 skipped, the skips being the CI image's
no-ffmpeg ones. `test_platform_timing.py` with the new file passed: 23 passed in all. ruff is clean.

The privacy manifest has a new entry, `Greedy._kept` (server: no answer reads it, and the A/B test above shows the
work is the same).

**The browser gate** (`claim` and `_adopt` are on the press path). Both runs were on this tree with
`--env CLEARSTREAM_GREEDY=true --calm 6`, 22:08-22:19 UTC, with the 1-minute load at 4.8-8.2. Output:
`~/.local/state/clearstream/d28-warm-cleanup/gate/run.txt`.
- Full run: 5 promises kept (1, 3, 4, 5, 6), 0 broken, and promise 2 INCONCLUSIVE (exit 3). Promise 1 was taken
  above load 8.
- `--only 2 --slow-catalog 25`: 0 broken, promise 2 INCONCLUSIVE. The script exited 1 with 0 broken; the reason
  wasn't found.
- Both INCONCLUSIVEs have the same cause: "CLEARSTREAM_GREEDY on, but the app logged none of its lines: not
  exercised". So the kit never reached the changed code, and the gate shows only that greedy-on presses still play.
  Getting the kit's promise 2 to start a warm is a next item.
- Presses in the per-browser checks: 9.45-10.85 s press → first frame.

### Warm cleanup: the merge desk's review (2026-11-28)

**Ported onto #212 without greedy round 4,** because round 4 was sent back. The team's claim held: nothing in this
change depends on round 4. Two conflict hunks carried round-4 lines, and the desk dropped them:
- the `_weak` field;
- a `got` line that reads round 4's `tagged`.

The team's 13 new tests and every greedy test pass without round 4 (51 passed, 0 skipped).

- **Item 4** is checked before the move is asked (`_taken`, the add's own `_names_land` rule). A taken name moves
  nothing, and the warm goes with its own files from its own folder only.
- **#212's guard test** `test_guard_the_normal_adoption_is_unchanged` raced: the warm's own force start could land
  before the press. It now reads the adoption's calls from its `setLocation` on. The race was the team's find; the
  desk made the fix.
- **The team's slow-catalog gate exit 1 is not a break.** The run held only promise 2, which read INCONCLUSIVE
  because of the kit's greedy logger-name bug, so it kept nothing and exited 1. Nothing broke: press to first frame
  was 2.6 s, 10.9 s (Chrome) and 9.8 s (WebKit).
- **Item 5:** the lead decided not to build a remover. It is a ROADMAP "Lead decisions" row.
## Day 28: ready, then 422 on a fast-start MP4

The probe team, day 28 evening, on 7b16995 (the local `origin/main`). Not deployed. Tests:
`tests/test_d28_fast_start_trailer.py` (8). Evidence: `~/.local/state/clearstream/d28-probe422/`.

**The symptom** (the greedy re-measure, `~/.local/state/clearstream/getplay-d28-greedy/REPORT.md` section 3): ref
0083 reached "ready" in both arms (74.6 s and 63.3 s) on copy a303caa2. That copy was a fast-start MP4: `ftyp` 24 B,
then a 2.97 MB `moov`, 1 MiB pieces, and its whole 25-piece opening on disk. Then `/hls?start=0` answered 422 "Could
not read this file's format". That wording covers any ffprobe failure or timeout, and the log line had rolled away.

### The mechanism (confirmed in the CI image's ffmpeg 5.1.9 and the host's 4.4.2)

- On a seekable input (the gate's HTTP URL), ffmpeg's mov demuxer reads every top-level box header in turn. It stops
  once it has seen a `moov` and an `mdat` **and the box it just read ends at the file's end**.
- A fast-start file whose `mdat` runs to the end (ffmpeg's own `+faststart` output, the kit's films) stops at the
  `mdat`. When **anything follows the `mdat`** (a `free` box, a `udta`), ffprobe seeks to the `mdat`'s end to read the
  next header.
- With only the opening on disk, that read waits in the gate for a piece. With the engine, nothing fetched that piece:
  - the app's focus said the index was `[moov]`;
  - the engine's tail guess runs only for an empty index (`plan.opening`).

  So ffprobe was killed at PROBE_TIMEOUT (20 s): the 422. Readiness (`index_ranges` → `moov_range`) had stopped at the
  `moov`, so "ready" never waited for that header either.
- **Reproduced** (`repro.txt`), with a real 100-minute H.264/AAC fast-start film: a 3.03 MB `moov`, 1 MiB pieces, a
  3 MiB `free` after its `mdat`, and only the first 25 pieces on disk, through the real `Gate` in the release image:

  | Tree | `readiness` with the opening only | ffprobe through the gate |
  |---|---|---|
  | 7b16995, the same film without the `free` | ready | 2 streams in 0.20 s |
  | 7b16995, with the `free` | **ready** | **failed after 20.02 s: "Could not read this file's format"** |
  | the change, with the `free` | not ready; the engine is told `[moov, mdat's end → EOF]` | (forced) `timed out after 20 s`, `waited_at` 0.9547 = the `mdat`'s end |

  A logging stand-in for the gate showed the reads: `GET 0`, then `GET` at the `mdat`'s end (3,145,728 B before the
  file's end), which stalled.
- **Ruled out:**
  - **The wrong path after a hand-over.** Both arms read `holder: engine` and `in_qbit: false` at ready (20% done); the
    hand-over is at completion.
  - **The `moov`'s size against a probe read limit.** The 3.03 MB `moov` probes in 0.2 s without the trailing box.
  - **An option that reads the whole file.** The argv is `-show_format -show_streams`, with no `-count_frames`.
  - **Chapters.** ffmpeg writes a chapter track's samples at the front of `mdat`. Probes of `mp4` and `ipod` files
    with chapters never read past the opening.
- **Not proven for a303caa2 itself:** the copy was removed, and the walk the re-measure logged stopped at the `moov`.
  So this is the confirmed mechanism of the class, not a reading of that file. A non-interleaved file, or chapter
  samples placed at the end by another muxer, would also make ffprobe read past the opening. That is not tested.

### The change

- **`partial._mp4_walk`**: the top-level boxes as the mov demuxer reads them. A box read after the point where ffmpeg
  could have stopped is part of the file's index:
  - its 16-byte header for `free`, `skip`, `wide` and `mdat`, which ffmpeg passes;
  - all of it for any other box (it is parsed), up to MOOV_READ_MAX.

  A fragmented file stops at its first `moof`, as before. `index_ranges` uses the walk, so:
  - **readiness** (`index_ready`, `probe_ready`, `opening_share`) waits for those bytes;
  - **the engine** is told them (`focus_ranges`). While their header isn't on disk yet, `moov_hint` gives the engine
    the tail from there, as it already did for a `moov` after `mdat`.

  A file whose `mdat` runs to the end still reads `[moov]` (guard test).
- **The 422's log line says why.** `TranscodeUnavailable.detail` is filled by `transcode._run_ffprobe` with:
  - `timed out after 20 s`;
  - or ffprobe's last stderr line, with its input (a library path or the gate's token URL) replaced by `<input>`.

  `/hls`'s "hls start refused" line (INFO, `code: unplayable`) carries it as `error`. Through the gate it also carries
  `waited_at`: the share of the file where a read last waited for a piece and wasn't served (`Gate.waited_at`, within
  40 s). playback-info's "media probe failed" WARNING carries `error` too. The member's words are unchanged.
- **The warm-up probe's failure line** ("warm-up probe of a downloading file failed", INFO) carries `error` and
  `waited_at` too. It names the copy by its hash's first 8 characters (`hash`); it used to log the file's name, a title.

### Which copies it hits

- **Engine-held:** every fast-start MP4 with a box after its `mdat`, before the change. The app's `[moov]` index
  displaced the engine's tail guess, so the piece came only by chance (0083: neither arm had it at ready).
- **qBittorrent-held:** only when that header lies outside the last 1% of the file. "First and last pieces first"
  fetches the last ⌈1% ÷ piece⌉ pieces early (PLAY-NOW.md "Streaming threshold"), which covers a small trailing box.
  A longer trailer leaves the header to sequential order. Before the change that was ready, then 422. Now "ready"
  waits for it, as for a `moov` beyond the last 1%: the same pre-existing class, not fixed here.

### Tests and the gate

- `tests/test_d28_fast_start_trailer.py`, in the release image with ffmpeg 5.1:
  - on 7b16995: 7 failed and 1 passed (the guard);
  - with the change: 8 passed.
- Neighbouring files: 271 passed (partial, gate, threshold, engine router, transcode, the /hls log lines). With
  `--libtorrent`: 123 passed (the engine's tests and `test_d28_moov_focus.py`).
- **The gate, on the merge result** (7b16995 + the change, image `clearstream-nas:d28probe-7b16995`), 20:34–21:20 UTC.
  Seven attempts, all counted; evidence in `d28-probe422/gate*.txt`:

  | Run | Flags | Result |
  |---|---|---|
  | 1 (void) | `--only 1,2,3` | refused: both sandbox slots busy (exit 2) |
  | 1 | `--only 1,2,3` | 3 kept; promise 2 taken at load 9.9 |
  | 2 | `--only 1,2,3` | 3 kept |
  | 3 | `--only 1,2,3` | 3 kept; promise 1 taken at load 8.5 |
  | 4 | `--only 2 --slow-catalog 25` | kept, with a WARN: first key → frame 34.37 s, the kit's 30.6 s catalog wait, as in other teams' runs; press → frame 3.79 s |
  | 5 (void) | `--deadline-engine --env CLEARSTREAM_GREEDY=true` | refused: both slots busy |
  | 5 | `--deadline-engine --env CLEARSTREAM_GREEDY=true` | 1 and 3 kept. 2 was **INCONCLUSIVE**: it played (press → frame 6.81 s), but the greedy layer logged no lines (`flags_quiet`). The ui and Riptide r4 teams' runs with the same flags got the same today. |

  0 broken.

### Not done

- No kit-swarm press through the engine with such a file. Since the desk's fix (below), the extra wait at "ready" is
  the piece holding the 16-byte header after mdat, given a deadline ahead of the opening, however long the box. It
  is not measured.
- Other log lines still name files (`transcode`'s "ffmpeg exited with an error" `path`, for one); only this path's two
  lines were changed.
- The whole Python suite was not run (the host's load); CI runs it. The flag-on INCONCLUSIVE had no control run on
  7b16995.

### The merge desk's review (PR #210, 2026-11-28)

**Fixed by the desk:**
- **MAJOR, `moov_hint`:** with the moov already found, the hint was the tail from mdat's end to the file's end, and
  None when that tail was over `MOOV_READ_MAX` (64 MiB).
  - A 300 MB second mdat or `free` after a fast-start mdat meant the engine was never asked for that box's header.
    "Ready" then waited until the download happened to reach it, with no warm-up probe, no bitrate and no "held". It
    was a wait with no end, where before there was a 422 after 20 s.
  - A 40 MiB `free` was fetched whole, ahead of the opening.
  - Now the moov is known, so the hint is the 16-byte header at mdat's end, whatever the box's size. The tail to the
    end is kept only while the moov is still unfound (moov at the end).
  - Tests: `test_a_large_box_after_a_fast_start_mdat_still_asks_the_engine_for_its_header` (fails on the team's
    commit), and a moov-at-the-end guard.
- **MINOR, `MP4_BOXES_WALKED`:** raised from 64 to 4096. Each step is a 16-byte read. A QuickTime file with more than
  64 top-level boxes before a moov at the end read as walked, with no moov, and so was never ready.
- **The size test now uses the clamped size** (`end - position`), not the box's claimed size.

**For the streaming team** (not changed here):
- **The whole-box rule is too wide.** The walk reads every box that isn't `free`/`skip`/`wide`/`mdat` in full.
  ffmpeg reads in full only the types it parses (`moov`, `udta`, `meta`, `uuid`…) and skips an unknown one
  (`junk`, `pnot`) after its header. So a 50 MiB unknown box after mdat holds "ready" for 50 MiB. The fix is an
  allowlist.
- **A small skipped box that crosses a piece boundary.** On HTTP, `avio_skip` reads through, rather than seeks,
  under about 128-256 KiB. So a small `free` that crosses into the next piece is read whole, while readiness waits
  only for its header piece.
- **Fragmented MP4 is unchanged.** ffmpeg reads every `moof` without `sidx` or `mfra`, and the walk stops at the
  first one, so such a file can still read "ready" early.
- **The real-ffmpeg tests skip in CI** (`--ci` has no ffmpeg), so CI checks only the fake box files.
- **Each engine update walks the file up to three times** (`index_ranges`, `moov_hint`, `focus_ranges`). They run
  in a thread. A single walk would do.
- **`waited_at` keeps the last place any reader of the file waited.** It can name a readahead spot that ffmpeg
  dropped.
- **`_probe_error` can still carry names.** An mov "error opening alias" line can carry `dref` names from the file.
- **The index list can exceed the engine's limit.** The walk's ranges plus the hint can reach 65, against
  `parse_focus`'s 64. This is unreachable in practice.

### Round 5: the merge desk's review (PR #219, 2026-11-29)

There is no BLOCKER and no MAJOR, and nothing new is reachable with the race off (`sweep_left` returns at its empty
journal). Each of round 5's claims holds:
- **A rescue under the same hash:** the copy is listed again and judged.
- **The per-copy unlisted clock:** it resets on each listing.
- **A press copy that is never listed:** it never wakes the race, hides no row, and ends after `IDLE_SECONDS`.
- **The removal stamp and the claim:** right on every path.
- **The kit:** only a PASS is ever demoted.

**Fixed by the desk (MINOR, race on): a press copy gone without its `let_go` was a phantom.**
- How it happened: the press's own copy is never dropped now. So a copy removed by someone else kept its last
  samples: the administrator's removal reaches `let_go` as the administrator's, which lets nothing go, and
  qBittorrent can lose a copy. At 8 s "no bytes" (or "slow" at 12 s) then woke the race and added partners for a
  press that no longer existed. `_decide` could even pick the phantom as the reserve over a real partner.
- The fix:
  - `observe` judges the press's copy only when it is listed in that answer;
  - `judge` never takes an unlisted press copy as the winner;
  - `_decide` leaves unlisted copies out of the reserve.
- Test: `test_a_press_s_copy_gone_without_its_let_go_never_wakes_the_race` fails on 3d5b1e2.
- The kit's FLAG_LINES comment and `_release`'s docstring now say round 5's rule.

**Left as is:** an unwoken race whose press copy is gone ends only after `IDLE_SECONDS`, or `RACE_MAX` while the page
keeps asking. With the fix it does nothing meanwhile, and it hides no row: there are no partners.

## Day 28: a press over a name already there

The taken-name team, 2026-11-28 22:21-23:05 UTC, base 7b16995. The full account, tests and limits are in
SECURITY.md "Day 28: a press over a name already there".

**What changed for a press.** A Get & play copy whose files would land on a name already in the downloads folder,
such as a library film or another download's folder, is refused with the 409 `ALREADY_ON_DISK`. This holds whoever
pressed (the administrator too) and whatever the link: a page-sent magnet, a source's .torrent, or a magnet the source
answers with. Ready-ahead, Follow and the race's partners get the same answer, and each skips that copy. Before,
qBittorrent 5.1 took the film as the copy's own (TORRENT-ENGINES.md "Day 28: qBittorrent's move keeps same-named
files"), and a cancel or a clean-up could delete it.

**What the family sees.** The page already moves on to the next copy on a 409 (`pressPlay`'s `refused`), so a press
still plays when any copy has a free name. Only when every copy's name is taken does it say so. A title already in
the library offers its own Play first. No app.js bytes changed.

**The gate,** on an image of this tree (`clearstream-nas:d28takenname-7b16995`), `--calm 6`:

| Run (UTC) | Flags | Result | Promise 2: press → first frame | Load start → end |
|---|---|---|---|---|
| 22:53:46-22:57:38 | off | 3 kept, 0 broken | 4.05 s; chrome 11.20 s, webkit 11.62 s | 5.75 → 5.62 |
| 22:57:47-23:00:23 | `--deadline-engine` (no greedy) | 3 kept, 0 broken, 1 not checked | 6.21 s; chrome and webkit late checks SKIP (they need the fake qBittorrent) | 5.21 → 4.62 |
| 23:00:37-23:03:08 | off, `--only 2 --slow-catalog 25` | 1 kept, 0 broken | 4.07 s; chrome 10.90 s, webkit 11.58 s (first key → frame 35.76 s: the injected 25 s catalog) | 4.05 → 7.20 |

The engine run seeds three copies with three different names, so the race's partners met no clash.

### The merge desk's review (PR #215, 2026-11-28)

**Fixed by the desk (MAJOR): Follow never skipped a refused copy.**
- `_grab` caught the 409 and waited, but never added the copy's key to `skip`. `pick_release` is deterministic, so
  every retry (1 h, 3 h, 6 h, 12 h, 24 h) picked the same refused copy, even when another copy had a free name.
- On a 409 the key now joins the grab's `skip`, as a stalled copy's does.
- `tests/test_follow.py::test_a_copy_refused_for_a_taken_name_is_skipped_next_time` fails on adafacd.

**Open (MAJOR, the core path): a press of a copy whose own files were left behind is now refused.**
- How it happens: Downloads "Remove" (`delete_files=False`, the default), a cancel that kept shared files, or the
  engine's no-files drop takes the torrent out of qBittorrent and leaves its folder.
- What changed: the next Get & play of that title finds the hash gone (`_present` is False), and its own folder
  answers 409. Before, a `torrent_url` press, and every administrator press, re-added over the data, rechecked it,
  and played in seconds.
- What happens now: Play falls to a worse copy, and a finished film the library doesn't recognise downloads twice.
- The fix: exempt a re-add of the same hash when the name is provably its own. That means the submissions audit
  has this hash, `meta.name` matches, and no other hash or older library row claims the name.

**MINORs:**
- **The administrator is told "Only an administrator can add it"** (ALREADY_ON_DISK, app.js, Android). Give them
  their own `detail`: paste or upload to replace.
- **The check is by top-level name, not by file.** Follow and ready-ahead fetch single episodes nested under
  "Show Name/Season 01/…", so every episode after the first is refused although no file overlaps. For a `.torrent`,
  compare full paths.
- **Ready-ahead tries one copy and gives up.** On a 409 it marks the row `failed` (`readyahead.py`), so no next copy
  is tried.
- **Race partners now count in the member's PT-68 cap.** The race is off, so this is latent.
- **TOCTOU, as PT-60:** two adds of the same name within about a second both pass.
- **Engine edge:** an engine-held copy right after an engine restart (no cached rows) can read as not present, so it
  gets a 409 instead of a join.
- **NITs:** each administrator press now makes three qBittorrent list reads; app.js and core.js still say "PT-60"
  and "only an administrator adds it".

**Checked and fine:**
- Joins, adopted warms and the engine hand-over never pass through the check.
- The file checks run off the event loop.
- Paste and upload are untouched.
- `test_d18_security.py` changed only the administrator assertion, and gained a check that paste still works.

### Round 2: the desk's review answered (the taken-name team, 2026-11-28 23:28 to 2026-11-29 00:14 UTC)

Base 59af52a, with only this round's delta on top. The full account and its tests are in SECURITY.md "Day 28: a press
over a name already there", round 2.

- **The MAJOR: the same copy re-pressed over its own leftovers plays again.** The leftovers are those of a Downloads
  Remove that kept the files. A name the info hash itself provably left behind doesn't count (`torrents._left_by`).
  The proof is the audit plus the disk: this hash's add recorded the name; no other hash's did; and every file
  under the name is newer than that add. A name match alone never counts, and another hash of that name is still
  refused. A member's magnet re-add is also kept by its metadata check.
- **Nested episodes:** a source's .torrent is compared file by file (`_files_hit`), so "Show/Season 01/E02" lands
  beside E01.
- **The administrator's words:** their own 409 detail. On the page, when every copy is refused, "You can still add
  it in Downloads.". The page's sentence is one clause shorter for everyone, at −3 gzip bytes.
- **Ready-ahead** tries the next well-shared copy (up to 3) when one is refused for its name (`readyahead._add_free`).

**The gate,** on the merge result: the tip 3e3fd3d (#209, which changes app.js), plus 59af52a's changes, plus this
round (`clearstream-nas:d28takenname-r2-3e3fd3d`). All runs used `--calm 6`:

| Run (UTC) | Flags | Result | Promise 2: press → first frame | Load start → end |
|---|---|---|---|---|
| 23:53:43-23:59:47 | off | 3 kept, 0 broken | 4.09 s; chrome 11.25 s, webkit 11.62 s | 4.89 → 5.74 (promise 1 taken at 11.9) |
| 23:59:54-00:06:33 | `--deadline-engine` | 3 kept, 0 broken, 1 not checked | 6.03 s; chrome and webkit late checks SKIP (fake qBittorrent only) | 5.60 → 5.70 (promise 1 at 8.8) |
| 00:06:40-00:13:11 | `--env CLEARSTREAM_GREEDY=true` | 2 kept (1, 3), 0 broken, **promise 2 INCONCLUSIVE** | 2.86 s; chrome 9.71 s, webkit 9.97 s | 5.65 → 5.42 (promise 2 at 10.0) |

The greedy run's promise 2 is INCONCLUSIVE in the kit's own words: "CLEARSTREAM_GREEDY on, but the app logged none
of its lines: not exercised". #214, which lets the kit judge greedy, isn't on the local tip (3e3fd3d), so the greedy
gate is to be run again once it is. Each load above 8 is the host's: the kit marks those checks, and the family
streams on this box.

### Round 2: the merge desk's review (PR #215, 2026-11-29): sent back

Round 2 fixes round 1's MAJOR, but opens two ways to lose library data. On #215 alone both are blockers. With #217's
`cleanup_keeps_files` (`library=True` for everyone), the automatic clean-ups keep the files and skip
`forget_files`, but two gaps stay open.

- **BLOCKER: a nested-episode add can wipe a whole show's watch history.**
  - `_files_hit` now lets S01E02 into an existing `Family.Show/`.
  - `forget_files` deletes every `media` row under the torrent's root prefix (`Family.Show/`). The `media` foreign
    keys `ON DELETE CASCADE` (`foreign_keys=ON`), so every member's `user_playback`, `media_finished` and health
    rows for the whole show go.
  - It runs after ready-ahead's `_remove`, after the administrator's cancel (`library=False`), and, still with
    #217, after the administrator's own Downloads delete-with-files. qBittorrent removes only E02's files, but the
    show's rows all go.
  - Fix: forget only this torrent's own file paths (from `qbit.files`), never the root prefix. Add a member A/B test
    with E01 in the library and E02 added and removed.
- **BLOCKER (#217 closes it for indexed files): the administrator's Play cancel could delete a library film re-added
  as its own leftovers.**
  - The re-add rechecks from 0 %, so it is unfinished and within `CANCEL_WINDOW`.
  - The administrator's cancel used `library=False`. #217's rule keeps a film the library indexed. An unindexed
    leftover is still deleted with its files, as before.
- **MAJOR: a newer mtime doesn't prove this hash wrote the files.**
  - An accepted add that never wrote anything still leaves its name claim: a magnet whose metadata never came, a
    guard removal, or a removal with files.
  - A later `cp`, an `rsync` without `-t`, or an in-place remux or tag edit at that name then counts as "own". The
    guard keeps the copy, and qBittorrent's recheck overwrites the library data with this hash's pieces.
  - Fix: every file under the name must be in this torrent's file list, at no more than its length, with nothing
    else there.
- **MINORs:**
  - `is_dir()` follows a symlinked top folder, and `os.walk` doesn't check symlinked subfolders or hard links.
    Check the folder with `lstat`, and refuse `st_nlink > 1`.
  - A re-pressed episode still gets a 409, because every episode torrent records the show's folder. That is safe,
    but say so.
  - A member's page-sent magnet re-press over another member's partial leftovers is now 201 with instant progress,
    so SECURITY.md's "the same as before #215" is wrong for magnets.
  - `_files_hit` re-stats each path element per file.
  - `_left_by` scans the whole `submissions` table on each call.
  - A single-file torrent under "Create subfolder" is not checked (as before).
- **NITs:**
  - `_add_free` skips any 409. Match `ALREADY_ON_DISK`.
  - app.js's plural "all 3 copies' names … add it" should read "them".
  - The comment "no press adds it" is stale.

The core path is fine: a non-colliding press does no extra work, and the walk runs in a thread only on a collision.

### Round 3: the desk's review answered (the taken-name team, 2026-11-29 00:31-01:20 UTC)

Base 09a4262, with only this round's delta on top, gated on the merge result with the tip 80c0002. The full account
and its tests are in SECURITY.md "Day 28: a press over a name already there", round 3.

- **Removing a download forgets only its own files' rows** (`forget_files`, `own_files`). One episode's removal no
  longer drops a show's library rows, or with them every member's positions and watched marks.
- **A cancel never deletes files older than the copy's add**, whoever cancels (`_older_on_disk`, `cancel`'s
  `library=True`). A re-add over its own leftovers keeps them.
- **"Its own leftovers" is proven by the torrent's file list.** Every file under the name must be one of its paths,
  no bigger than that file's length, and nothing else may be there: no symlink, no second hard link.
  - A .torrent re-press over exactly its own files still goes through and plays from its data.
  - A named magnet over leftovers is refused, as it was for a member before #215, and Play tries the next copy.
  - A magnet naming nothing is judged once its file list is in.
- **The MINORs and NITs:**
  - a single file under "Create subfolder" is checked;
  - each path is stat'ed once per press, and the audit is read once per press;
  - ready-ahead moves on only after `ALREADY_ON_DISK`;
  - the administrator's sentence says "them" for several copies (0 gzip bytes).

**What Get & play gives up.** A named catalog magnet (Jackett's redirect) re-pressed over its own leftovers now falls
to the next copy instead of re-adding over its data. Before #215 that worked for a `torrent_url` press. A .torrent
re-press still works. Proving a magnet's leftovers needs its file list, which only its metadata brings.

**The gate,** on the merge result: the tip 80c0002 (#209, #214 the kit's greedy fix, #216), plus 09a4262's changes,
plus round 3 (`clearstream-nas:d28takenname-r3-80c0002`). All runs used `--calm 6`:

| Run (UTC) | Flags | Result | Promise 2: press → first frame | Load start → end |
|---|---|---|---|---|
| 01:04:27-01:09:10 | off | 3 kept, 0 broken | 4.31 s; chrome 10.92 s, webkit 11.08 s | 5.74 → 6.09 |
| 01:09:17-01:12:54 | `--deadline-engine` | 3 kept, 0 broken, 1 not checked | 6.87 s; chrome and webkit late checks SKIP (fake qBittorrent only) | 5.84 → 5.66 (promise 1 at 9.1) |
| 01:13:00-01:16:26 | `--env CLEARSTREAM_GREEDY=true` | **3 kept, 0 broken**, promise 2 judged | 2.73 s; chrome 9.54 s, webkit 9.88 s | 5.53 → 4.72 |

With #214 on the tip, the greedy run's promise 2 is judged: round 2's INCONCLUSIVE is gone.

### Round 3: the merge desk's review (PR #215, 2026-11-29)

Round 3 closes round 2's blockers. No delete of `media` rows by `rel_path` prefix is left in `app/`: the indexer's
own delete goes by id.

**Fixed by the desk (MAJOR): a disk error read as "file gone".** `forget_files`' fallback used `os.path.lexists`,
which is False on any OSError (EIO, ESTALE, a dropped mount). So a disk error while a clean-up forgot E02 still
dropped every row under `Family.Show/`, and the cascade every member's positions.
- A row now goes only on `FileNotFoundError` from `os.lstat`.
- With the downloads folder not there, nothing is forgotten until a scan.
- Test: `test_a_disk_error_or_a_missing_disk_never_reads_as_files_gone` fails on 5973317.

**For the team (day 29):**
- **Row clean-up waits for the next scan.** qBittorrent deletes files asynchronously, so for callers without an
  `own_files` list (race, `watch.sweep_kept`, ready-ahead, Follow), the check right after the delete still finds
  the files. A dropped losing copy stays listed as playable for up to about a minute. Read `own_files` before the
  delete there too.
- **A torrent outside the save root.** When qBittorrent's `content_path` or `save_path` isn't under
  `qbit_save_path`, `_relative` falls back to the bare name. So a same-named folder elsewhere forgets
  `downloads/<name>/` rows whose files are listed. Forget nothing then.
- **An engine-handed copy keeps its files after cancel.** qBittorrent's `added_on` is the hand-over time, so the
  files the engine wrote look older (`_older_on_disk`), and a cancel keeps them forever. That is a disk leak (the
  engine is on). Use the engine's own add time, or let the leak sweep take them.
- **NIT:** `readyahead.py` and `follow.py` call `forget_files` on the event loop.
- **To confirm in production:** qBittorrent's `incomplete_files_ext` (`.!qB`) is off. If it's on, every re-press over
  leftovers is refused (safe, but Play moves to the next copy).

## Day 29: the lighter healthy copy

> Since the day-29 P0 fix, `_healthier` and `_lighter` are one rule, `releases._lead`. See "Day 29 P0: one copy-rank
> rule" below. This section is the history.

The owner (2026-12-02): "i've noticed riptide picks bigger files with less seeders sometimes idk if that's a fluke or
not but yea". It's the rule, not a fluke.

### How a copy is chosen (on 6d244b6)

- **The Recommended copy** (`releases.group`):
  - Each quality tier is led by its smallest copy with 5 or more seeders (`_pick_order`). Above 5, the seeder count
    plays no part.
  - The tier comes first: 1080p, then 720p, then 4K (`RESOLUTION_PREFERENCE`). A 1080p copy with 5 seeders beats a
    smaller 720p one with 24.
  - The only exception is `_healthier`. A lead with fewer than 10 seeders gives way to a copy in the same tier or one
    lower that has 5× its seeders and at least 20.
- **Size:** size is never weighed across tiers. `score()` took off points only above 30 GB for a film, and Get & play
  never reads it. Only "Get missing episodes" breaks its last tie by it (`routers.library`).
- **The copies after it** (`_play_key`; the race's partners, the web's `playCandidates`, the TV's `play_order`): well
  shared (10+) first, then start cost, then the smaller file.
- **The race** (`race.partners`): it doesn't favour big files. Partners are at most one tier apart, with 5+ seeders
  first. A partner wins once it's ready and its rate is above its file's bitrate, which a bigger file finds harder.
  The lazy race starts partners only after 8-12 s of a slow first copy.

### Evidence: the real-download measures

The measures are getplay-d27, d27b, d28-greedy, d28-race and d28-riptide: 241 presses on production. They're counted
by `~/.local/state/clearstream/copy-rank-d29/analyse.py`.

- **Bigger and fewer seeders:** in 23 presses (6 titles), the first copy was bigger and had fewer seeders than
  another copy the press also tried. In 13 of them, that copy was over 1.5× the size with 2× the seeders.
- **The pattern:** every one was a 1080p first copy. The other copy was 720p in 20 presses and 4K in 3. The 4K
  presses were all one title: a 17 GB 1080p with 9 seeders against a 4.3 GB 4K with 38.
- **Speed:**

  | Presses | Ready | Median time to ready | Not ready |
  |---|---|---|---|
  | Bigger and fewer seeders | 22 | 68.5 s | 1 |
  | All other presses | 205 | 37.7 s | 13 |

  The titles are confounded (packs and hard titles).
- **Which copy played:** of the 23 presses, the smaller, better-seeded copy played in 11, even though it started 30-46 s
  after the first. The first copy played in 8, a third copy in 3, and none in 1.
- **Seeders and films:** films whose first copy had 5-9 seeders took a median 50.1 s. With 10-19 seeders it was
  30.2 s, and with 20+ it was 33-35 s. So the 10-seeder bar holds.
- **Size and films:** size tracks time to ready even with healthy seeders.

  | First copy's size | Median time to ready | Titles |
  |---|---|---|
  | Under 2 GB | 29.1 s | 24 |
  | 2-4 GB | 40.4 s | 4 |
  | 4-8 GB | 51.8 s | 4 |
  | 8 GB and over | 68.9 s | 2 |

- **What isn't recorded:** production's DB and logs don't record the candidate list of a family press. Only the
  chosen magnet (`submissions`) is kept, so family presses can't be counted.

### The lead decision (2026-12-02, ROADMAP)

In Get & play, starting fast beats the last bit of file size within good quality. It replaces the day-27 guard line
that kept a 2 GB 1080p with 5 seeders over a 1 GB 720p with 24. That line asserted the owner's exact complaint. Its
720p is now 1.5 GB, and the 1 GB case is a new test's.

### Change 1: a weak lead gives way to a lighter healthy copy (`releases._far_healthier`)

- **The rule:** a lead with fewer than 10 seeders (unchanged) gives way to a copy that is either:
  - shared by 5× its seeders and at least 20 (as on day 27); or
  - shared by 3× its seeders and at least 20, on a file at most 60 % of the lead's size (`LIGHTER_TIMES`,
    `LIGHTER_SHARE`).

  As before, the copy is in the same tier or one lower, and never unknown, a cam, another language or another year.
- **The reason:** a smaller file needs fewer bytes for the same seconds of film, so it counts as seeders do.
- **The measured case it catches:** a 2.0 GB 1080p with 6 seeders over a 0.83 GB 720p with 25, which took 61-162 s.
  The evidence for this swap is thin. The 720p won 1 of 3 presses: it died at metadata once and sent 131 B/s once.
  Its 25 seeders may have been the indexer's stale count. That's why the bar stays at 3× and 20.

### Change 2: a heavy lead gives way to a light HD copy (`releases._lighter`)

- **Bitrate** (`releases.bitrate`): a film's or one episode's size over the catalog's runtime (`Title.runtime`,
  "103 min"; `group(runtime=)` from `watch.Search.snapshot`).
  - When the runtime is unknown, production's catalog medians stand in (`FALLBACK_MINUTES`): 103 min for a film (470
    titles) and 49 min for an episode (134 shows). 18 of 622 cached titles have no runtime.
  - A pack episode uses its share of the pack (`_pack_episode`). A whole pack, or several episodes in one file, has
    no bitrate and is never judged.
- **The threshold, from the measures:** the films' first copies (138 presses with a runtime) were ready in a median
  29-30 s up to 4 Mbit/s. Above that it was 47 s at 4-6, 55 s at 6-8 and 69 s at 12 and over, with 179 median seeders
  in the 4-6 bucket. The measured 1080p film copies ran a median 2.24 Mbit/s. So **heavy is over 4.5 Mbit/s**
  (`HEAVY_MBPS`), 2× the typical 1080p.
  - It's one bar for 1080p and 720p, because the time stepped at the same rate whatever the tier: half the 4-6 bucket
    was 720p.
  - The measured 720p copies (7) were too few to give the tier its own typical rate.
- **The rule:** a heavy 1080p or 720p lead gives way to the best-shared copy that:
  - is 1080p or 720p;
  - runs at most half its bitrate and isn't heavy itself (`LIGHT_SHARE`);
  - starts without converting (`start_cost` 0);
  - is shared by at least as many as the lead, from 5 up to 20 needed.
- **Never swapped in:**
  - SD, unknown quality or a cam. Day 27 barred unknown and cams; SD isn't "good quality".
  - 4K. It has a start cost, and the measured 4.3 GB 4K with 38 seeders played in 0 of 3 presses.
- **Seeders:** the lighter copy must be at least as well shared as the lead, so the swap never trades the swarm for
  size. Up to 20 seeders are needed at most, because above that the swarm isn't the bottleneck.
- **The 17 GB case:** a 17 GB 1080p with 9 seeders (75-256 s) gives way to a light 720p with 9+ (test).
  - That title's own lookup may not have had one. Its second copy in the play order was the 0.68 GB copy of unknown
    quality with 157 seeders, which played in 2 of 3 presses but stays barred, and its third was the 4K.
  - So that press may not change. The re-measure will show it.

### Change 3: each press logs the copies it was chosen from (`watch.note_play_candidates`)

- **What's logged:** Play's own add (`/from-result` with `play`, not a join) adds two fields to its existing
  "get and play stages" INFO line:
  - `candidates`: the top 5 of the play order, each as `h` (8 hex of the info hash; empty for a copy known only by
    `torrent_url`), `tier`, `gb` and `seeders`;
  - `chosen_rank`: the chosen copy's place. Neither field is added when no lookup of that account offered the copy.
- **No names:** the line carries no names, as before.
- **Only the account's own lookup:** the copies come from the lookup of the account that pressed (PT-88b, as the
  race's `_lookup`). The line is in the server log only. The privacy manifest's `state._play_stages` row says so.

### Change 4: one size rule

`score()` loses its size term (over 30 GB for a film, 9 for an episode, 15 for several). Get & play never read it,
and "Get missing episodes" now breaks its last tie on quality alone. Size is weighed once, by bitrate, in `_lighter`.

### Tests

| Test (file) | Kind | Before the change |
|---|---|---|
| `test_a_weak_bigger_recommended_copy_gives_way_to_a_lighter_healthy_one` (`test_d27_getplay_speed.py`) | behaviour | fails: `'a 1080p' == 'b 720p'` |
| `test_a_heavy_lead_gives_way_to_a_light_hd_copy` (`test_d29_copy_rank.py`): the 17 GB case, and the runtime fallback | behaviour | fails |
| `test_a_get_and_play_logs_the_copies_it_was_chosen_from` (`test_d29_copy_rank.py`) | behaviour | fails |
| `test_a_press_reads_only_its_own_accounts_lookup` (`test_d29_copy_rank.py`): member B's press never logs member A's lookup | behaviour | fails |
| `test_a_lighter_copy_needs_the_seeders_too` (`test_d27_getplay_speed.py`) | guard | passes |
| `test_a_heavy_lead_keeps_its_place_without_a_good_light_copy` (`test_d29_copy_rank.py`): SD, unknown, cam, 4K, converted, heavy, over half, not heavy, packs | guard | fails, but only because `group(runtime=)` doesn't exist yet |

### Validation (2026-12-02, on 6d244b6 + this change)

- **The whole Python suite in the 6d244b6 CI image:**
  - 3786 passed, 1 failed, 223 skipped and 20 xfailed.
  - The failure was this change's own test: the timing ratchet (`test_platform_timing`) counted a new `time.sleep(0.1)`.
    The test now waits with `wait_until`. It and the ratchet pass, 3 runs of 3.
  - ruff is clean on the changed files.
- **The promise gate** on the merge-result image, promises 1, 2, 3 and 6
  (`~/.local/state/clearstream/copy-rank-d29/gate/`):

  | Run | Result |
  |---|---|
  | Production's flags (engine, greedy, race) | 4 kept, 0 broken. Promise 2's late checks weren't checked: they need the fake qBittorrent. |
  | Flags off, `--isolated-source` | 4 kept, 0 broken. 3 checks were taken above load 8. |
  | Promise 2 only, `--slow-catalog 25`, production's flags | Kept. Press → first frame took 2.89 s. First key → first frame took 33.56 s (a WARN), 27.55 s of it the slowed catalog's answer. |
  | Void | One run before these was refused at sandbox up: both slots were taken. |

- **What the gate doesn't show:** the sandbox's three seeded copies are all the same size, so neither new rule fires in
  it. The gate shows nothing broke; the real-download re-measure is the test of the speed.

### Not done

- **The real-download re-measure:** the lead runs it after the desk ships this.
- **The race:** unchanged. The lazy race already starts partners after 8-12 s of a slow first copy.

### The merge desk's review (PR #324, 2026-12-02)

No blocker. The desk fixed three findings on the branch (each with a test that fails before):

- **A heavy 1080p could end as SD.** `group` ran the seeders rule (`_healthier`) on `_lighter`'s pick, and its "one
  tier lower" counted from that 720p: an 8 GB 1080p (6 seeders), a 1.2 GB 720p (6) and a 0.7 GB SD (40) over 110 min
  recommended the SD. Now the seeders rule runs only when the lighter rule kept the lead.
- **A tiny fake won.** `_lighter`'s pool had no lower bound and the most seeders wins: a 0.15 GB "720p" with 500
  seeders beat a healthy 8 GB 1080p with 200. Now a lighter copy runs at least `LIGHT_FLOOR_MBPS` 0.6 Mbit/s (a real
  0.8 GB 720p film is ~1 Mbit/s). A floor as a share of the lead's bitrate was left out: the owner's 17 GB 1080p
  (~20 Mbit/s) would then never give way to a 1-3 Mbit/s 720p.
- **The candidates line could fail a press.** Only `play_order` was inside its try, and it runs inside the add,
  before the priority and the audit row: now the whole of `note_play_candidates` is. It also reads the running lookup
  before the cached ones (a press during a top-up read the old cached search first).

Left for a next round: `bitrate` reads only a runtime's first number ("1h 50min" reads as 1 min: every copy looks
heavy, none is light enough, and the rule never fires for that title; nothing breaks); `h` is a
hash prefix, which may be base32, not always hex (the manifest says 8-hex); different cuts or dubs are compared by
size alone, as the day-27 rule already allows. `score()` losing its size term doesn't move Get missing episodes in
practice (its only other user, `library.py` pick, uses it as the last tie-break, ties keep smallest-first).

## Day 29 P0: one copy-rank rule

The copy-rank fix team, 2026-12-02, on 3623bf1 (the brief's SHA, the same as `origin/main`).
The owner's complaint was still coming back: "riptide picks bigger files with less seeders sometimes".

### The evidence (the real-download re-measure on production)

`~/.local/state/clearstream/getplay-427ca0b/`: `REPORT.md`, `analysis.md` and `BUG-healthier-picks-remux.md`. There
were 40 presses on app 427ca0b/41d1cfc.

- **The weak-lead rule's 5× arm weighed nothing but seeders.** A US film's 1080p tier was led by a 1.85 GB copy with
  7 seeders: smallest first, and it was a few MB smaller than a 1.86 GB copy with 26. That lead was weak, and the
  only copy in the pool was a 45.86 GB, 48 Mbit/s remux that must be converted (36 ≥ 5 × 7). So the remux became
  Recommended, play rank 0, both times that title was pressed. The 26-seeder copy failed both arms: 26 < 35, and the
  3× arm needed at most 60 % of the lead's size. The report's three-release repro shows it on 3623bf1, and so does
  `tests/test_d29_copy_rank_p0.py`.
- **Pack episodes led with a 1080p that must be converted**, over a 720p that plays as it is with more seeders, in all
  three cases the report lists. The pairs were 1.25 GB with 111 seeders against 0.57 GB with 146; 0.90 GB with 10
  against 0.32 GB with 74; and 0.40 GB with 101 against 0.37 GB with 117. No rule weighed conversion in the lead
  choice: `start_cost` ordered only the copies after the lead. Pack episodes took a median 61.7 s against 23.3 s for
  films. That is press → ready, which the conversion doesn't slow; the conversion costs at the first frame and in CPU,
  which the re-measure couldn't time.

### The rule (`releases._lead`)

**Fast start first, within good quality.** Each tier is led as before: watchable audio, someone sharing it, 5+
seeders, then the smallest file (`_pick_order`). The best tier leads: 1080p, then 720p, then 4K. That **tier lead**
stays Recommended unless it starts slowly and a copy of acceptable quality starts sooner.

1. **Slow** (`_slow`) means one or more of these:
   - `weak`: fewer than 10 seeders;
   - `heavy`: above 4.5 Mbit/s by the catalog's runtime;
   - `converted`: `start_cost` above 0, meaning it is converted at play or is above 1080p.
2. **Acceptable quality:** the lead's tier or the one just below, never unknown quality or a cam (day 27), with
   watchable audio and not another year.
3. **Starts sooner** (`_sooner`): the copy is no slower in any way, and it cures one of the lead's slownesses.
   - **No slower:**
     - as well shared as the lead (5 at least, 20 at most needed);
     - no higher `start_cost`;
     - not heavy, and not below 0.6 Mbit/s (a fake or a cut rip).
   - **Cures one of these:**
     - `healthier`, for a weak lead (`_far_healthier`): 5× its seeders and 20+; or 3× and 20+ on a file at most 60 % of
       its size; or (new) 3× and 20+ on a file of its own tier at most 10 % bigger (`SAME_SIZE`). That's the same
       bytes at the same quality, so the seeders decide.
     - `lighter`, for a heavy lead: at most half its bitrate. HD only.
     - `direct`, for a converted lead: the copy plays as it is and has 10+ seeders itself. HD only.
   - SD is reached only by `healthier`, below a weak 720p, as on day 27.
4. **Of the copies that start sooner,** the first enough shared wins (seeders up to 20: above that the swarm isn't
   the bottleneck). Ties go to the lower start cost, then the better tier, then the most seeders.
5. **One pass from the tier lead.** No swap is counted from another swap's pick, so a heavy 1080p never ends as SD
   (the desk's #324 review).

**So:** a copy that must be converted, or a heavy one, can never replace a lead. A healthy copy that plays as it is
replaces a converted lead of similar quality.

| Case (test) | 3623bf1 | Now |
|---|---|---|
| 1.85 GB/7, 1.86 GB/26, 45.86 GB remux/36 converted | the remux | the 1.86 GB copy (`healthier`, tier lead `weak`) |
| A weak lead and only the remux | the remux | the weak lead stays (the remux is slower to start) |
| A converted 1080p episode against a 720p that plays as it is (the three pairs above) | the 1080p | the 720p (`direct`) |
| A converted 1080p, a direct 1080p with 40 seeders, a direct 720p with 146 | the converted one | the direct 1080p (both are past 20 seeders, so quality decides) |

### Decisions (for ROADMAP "Lead decisions")

- **Exactly 10 seeders is not weak.** Films whose first copy had 10-19 seeders were ready in a median 30.2 s, as with
  20+ (33-35 s). With 5-9 seeders it was 50.1 s ("Day 29: the lighter healthy copy", evidence). The 10-seeder
  episode (0.90 GB 1080p, converted) moves for its conversion, not for its seeders (`test_exactly_10_seeders_is_not_weak`).
- **Conversion counts in the lead choice.** A converted lead gives way to an HD copy that plays as it is, is well
  shared (10+) and is as well shared as the lead (up to 20). Fast before perfect (PRODUCT.md, 2).
- **A weak lead's replacement may never start slower.** It can't have a higher start cost, be heavy, or sit below the
  0.6 Mbit/s floor, whatever its seeders.
- **A copy of the lead's own tier at about its size (up to 10 % bigger) with 3× its seeders and 20+ counts as
  healthier.** Smallest-first had picked a 7-seeder copy for being a few MB smaller.
- The ROADMAP row couldn't be written in this PR: ROADMAP.md was held by the UI team. The proposed row is in the PR
  description, for the desk to add.

### Why the lead won, on the stages line

The press's "get and play stages" line (`watch.note_play_candidates`) now carries two more fields beside
`candidates` and `chosen_rank`:
- `lead_why`: `tier` (the tier lead kept), or the swap's gains (`healthier`, `lighter`, `direct`, joined by `+`);
- `lead_slow`: what made the tier lead slow (`weak`, `heavy`, `converted`, joined by `+`), present only when it was
  slow. `lead_why: tier` together with `lead_slow: weak` means the lead was weak and no copy started sooner.

They come from the Recommended choice's `why` and `slow` in the account's own lookup (the same lookup as
`candidates`: PT-88b). They carry no names. The lookup's JSON carries the two short fields too. No app.js or TV code
reads them, and no bytes were added to app.js.

### Tests (`tests/test_d29_copy_rank_p0.py`)

| Test | Kind | On 3623bf1 |
|---|---|---|
| `test_a_weak_lead_never_gives_way_to_a_converted_heavy_remux` | behaviour | fails: `'c remux' == 'b'` |
| `test_a_converted_lead_gives_way_to_a_healthy_copy_that_plays_as_it_is` | behaviour | fails: `'6946 1080p' == '6946 720p'` |
| `test_the_stages_line_says_why_the_lead_won` | behaviour | fails: `(None, None) == ('direct', 'converted')` |
| `test_exactly_10_seeders_is_not_weak` | decision | fails only on the new `why` field; the 10-seeder lead stays on both |
| `test_guard_the_day_27_weak_lead_swaps_still_happen` | guard | passes |
| `test_guard_a_same_tier_copy_needs_about_the_lead_s_size_and_3x_its_seeders` | guard | passes |
| `test_guard_a_converted_lead_keeps_its_place_without_a_healthy_direct_copy` | guard | passes |

Every older copy-rank test (`test_d27_getplay_speed.py`, `test_d29_copy_rank.py`, `test_releases.py`) passes
unchanged.

### Not done (next, ranked)

1. **The play order after the lead** (`_play_key`) is unchanged. In the remux case the remux is now second (36
   seeders), so it is the race's first partner. A partner wins only once its rate is above its own bitrate, which is
   48 Mbit/s here, so it is unlikely to win. But the race still adds it for its 8-12 s. Weighing heaviness in
   `_play_key` (as start cost) is the next step. It wasn't done here, because it changes the race's partners: that
   needs its own gate and the race re-measure.
2. **Press → first frame** for pack episodes, before and after: the conversion cost the `direct` rule removes is
   paid there, and the re-measure method times only "ready".

Both are day-30 Riptide round 4 (the lead). Their ROADMAP proposal text is in PR #336's summary.

### Round 3: the merge desk's review of #336

No blocker. The desk raised one MAJOR, two MINORs and two NITs.

- **MAJOR, the engine:** the held re-check covered only one order. Fixed under the engine's lock; see
  OPENING-ENGINE.md "Round 11".
- **MINOR, a copy of unknown bitrate** (no size, or a pack) skipped the heavy cap and the 0.6 Mbit/s floor, and
  `direct` let it replace a converted lead. `_sooner` now grants `lighter` and `direct` only for a known bitrate.
  `healthier` still reaches such a copy, as on day 27, for a weak lead.
  Test: `test_a_copy_of_unknown_bitrate_never_replaces_a_converted_lead`, which fails on b7ae1eb (`'b' == 'a'`).
- **MINOR, a later offer:** `claim` cancels only a warm already starting, so a sheet still polling after Play could
  start a fresh warm of the claimed copy. Now `claim` records its account's claimed copy (`Greedy._claimed`: account
  → copy and time, one per account, replaced by its own next), and that account's own `_start` skips the copy for
  `CLAIM_HOLD` (60 s). Nothing reads another account's entry. The manifest classifies it as `member`.
  - `test_a_later_offer_of_the_claimed_copy_never_warms_it_before_the_press_s_add`, a deterministic interleaving: the
    lookup's offer is held back, and after the press's claim the same lookup offers again. It fails on b7ae1eb: the
    warm holds the copy, and the press goes to qBittorrent.
  - `test_a_press_s_claim_holds_only_its_own_account_s_warms_of_that_copy` is the member-A/B test (rule 9). B's
    claim does the same work whether or not A claimed that copy, never evicts A's entry, and the entry ends after
    `CLAIM_HOLD`.
  - **Known limit (by choice):** a Play lookup's poll can't be told from a fresh open: both call `browse` then
    `offer`. So a member who presses Play, removes that download and opens the same copy again within 60 s gets no
    warm. That second press still works; it starts cold. Three earlier privacy tests ran two presses of the same copy
    seconds apart. They reset `_claimed` between their scenarios, as they already reset `_warms` and `_lost`.
- **NITs, `runtime_minutes`:** "1h50" read as 60 (the minutes had no unit), and a string with two runtimes was
  added up. Both are fixed: "1h50" reads as 110, and only the first runtime is read ("90 min / 1h 30min" is 90).
  Cases were added to `test_a_runtime_with_hours_is_read_whole`.

### Round 2: a runtime's hours (`releases.runtime_minutes`)

- **The bug:** `bitrate` (and the race's bitrate in `watch`, the rate a racing copy must beat) read only a runtime's
  first number, so "1h 50min" read as 1 minute and every copy looked 110 times heavier. With the one rule above, the
  lead was marked `heavy`, and every candidate was refused as heavy too. On round 1's head, the remux case under
  "2h 16min" kept the 7-seeder lead with `lead_slow: weak+heavy`. It is the #324 review's note.
- **How big:** production's catalog cache (read-only, `mode=ro`, 2026-12-02 22:2x UTC):
  - 603 of 623 cached titles write "N min" (470 films, 133 shows);
  - 18 have no runtime (12 films, 6 shows);
  - 2 shows write "16S min", an upstream quirk that reads as 16 minutes before and after;
  - **0 write hours.**

  So the bug is latent in production today. It goes live for any catalog source that writes hours.
- **The change:** `runtime_minutes` reads "N min" and plain minutes, h/min forms ("1h 50min", "1h50m", "1 hr 50
  mins", "2h", "1.5h"), "H:MM" and "H:MM:SS", and ISO 8601 ("PT1H50M"). It drops seconds. It returns None when the
  runtime gives no minutes, and `bitrate` then falls back to `FALLBACK_MINUTES` as before. Both `bitrate` and the
  race's bitrate use it.
- **Tests** (`test_d29_copy_rank_p0.py`), both failing on round 1's head 01537f2:

  | Test | On 01537f2 |
  |---|---|
  | `test_a_runtime_with_hours_is_read_whole` | fails: `ImportError` (no `runtime_minutes`) |
  | `test_an_hours_runtime_never_turns_the_lead_choice`: through `_lead`, the remux case and the 17 GB heavy lead under "2h 16min", "PT2H16M" and "2:16" | fails: `('a', 'weak+heavy') == ('b', 'weak')` |

- **Validation (2026-12-02 22:20-23:00 UTC, merge result = tip 3623bf1 + c37f411):**
  - **Whole Python suite** with libtorrent: 3970 passed, 0 failed, 138 skipped, 20 xfailed. ruff is clean.
  - **The gate: promise 2 only**, production's flags, `--calm 6 --wait-slot 1800`, SBX_MAX=2. Only promise 2 was
    re-gated because the play path didn't change. All 5 runs were kept, with no voids. Every run ran beside the
    whole suite, so all were slower than round 1's.

    | Run | Press → first frame |
    |---|---|
    | Round 2 alone | 7.04 s |
    | Interleaved with the live image | live 7.52 s, mine 6.67 s, live 5.87 s, mine 7.13 s |

    It's one pair each way. Over round 1's and round 2's four interleaved pairs, the live median is 6.06 s and this
    change's is 6.28 s, with 2 wins each. The kit's title writes "N min", which reads the same before and after, so
    this round can't change the kit's press. That makes the spread noise, not a slowdown.

## Day 29 P0: the warm that took the press's copy

The same team. Evidence: `~/.local/state/clearstream/getplay-427ca0b/BUG-warm-vs-press.md`,
`bug-app-lines.jsonl` and `engine-log-raw.jsonl`. It was the run's only failure (a pack episode, window C).

### The mechanism (checked first; one step differs from the brief)

1. The Play lookup made greedy start a warm of its top copy. `Greedy._start` resolves the copy's link outside the
   lock (by design: a slow indexer never holds another account's lookup).
2. The press's `/from-result` took 14.4 s here (6.0 s in the second case; normally 0.0-1.0 s). It then ran
   `claim()`, which looks only in `_warms`. The warm wasn't there yet, so `claim()` returned False and the press went
   on to add the copy itself.
3. `_start` took the lock in that gap. Its "already there" look can't see an add in flight, so it added the warm to
   the engine at 20:56:31.729. The press's add reached the engine 4 ms later.
4. **The brief said the engine refused the press's add.** It didn't: a refusal is a 400, and the app would have
   logged "opening engine add failed" and fallen back at once. No such line exists. The engine's held look ran
   outside its lock, so both adds passed it. libtorrent gave the second add the warm's handle, and the engine answered
   "Ok." with no entry (OPENING-ENGINE.md "Round 11"). The app then waited `PENDING_WAIT` (20 s) for a listing that
   never came, while the warm held the swarm's peers.

### The change

- **App (`Greedy.claim`):** a member's press first overtakes that account's own warm still being started: its token
  goes, as `browse` drops another account's, so `_start`'s locked `mine()` check adds nothing. Because the token is
  taken under the lock that `_start` needs, the warm either landed before the claim (and the claim adopts it) or never
  lands. A claim with no member (ready-ahead, Follow) drops nothing.
- **Engine (`Engine.add`, round 11):** the held look is repeated under the lock. A second add of a copy at the same
  moment is refused, as one that comes later already was, so the app sends it to qBittorrent at once instead of after
  20 s.

### Privacy (card rule 9)

There's no new state. `claim` changes only the pressing account's own `_starting` entry, and its look at qBittorrent
and the engine is unchanged (SECURITY.md "Day 27: presence channels", G3: the same work whoever's warm it is).
Another account's start is still dropped only by `browse`, whatever it warms. The test checks that one account's
claim leaves another's start alone.

### Tests

| Test | Kind | On 3623bf1 |
|---|---|---|
| `test_a_press_overtakes_its_own_warm_still_resolving_and_its_copy_is_the_engine_s_play_add` (`test_d29_copy_rank_p0.py`): the lookup's warm resolves behind an event; the press's claim runs; the event is set and the warm's `_start` runs to its end before the press's add | behaviour, deterministic interleaving | fails: the engine double holds the warm, and the press's add goes to qBittorrent ("opening engine add failed") |
| `test_a_press_drops_only_its_own_account_s_start` | behaviour + rule-9 guard | fails: the account's own start stayed |
| `test_the_second_of_two_adds_of_one_copy_at_once_is_refused_never_answered_without_an_entry[warm, play]` (`test_opening_engine_r11.py`, real libtorrent) | behaviour, deterministic interleaving | fails: `DID NOT RAISE` (both orders) |

### Validation (both fixes; 2026-12-02 22:00-22:17 UTC, the merge result = tip 3623bf1 + 0fc94a9)

- **Whole Python suite** in the CI image with the engine's libtorrent (`pytest-ffmpeg51.sh --ci --libtorrent`):
  3968 passed, 0 failed, 138 skipped, 20 xfailed. ruff 0.11.8 is clean on the changed files. The new tests fail on
  3623bf1 as the two tables say (8 failed, 3 guards passed).
- **Perf budget** (`scripts/perf-budget.py` in the image): green. app.js and the TV code are unchanged: 162,103 of
  162,200 gzip, 135,392 of 135,400 Brotli.
- **Promise gate** on image `clearstream-nas:crp0-0fc94a9`, `--calm 6 --wait-slot 1800` (SBX_MAX=2 after 22:00),
  evidence in `~/.local/state/clearstream/copy-rank-p0/gate/`. Every run is counted, and there were no voids:

  | Run | Result |
  |---|---|
  | Production's flags (engine, greedy, race), promises 1, 2, 3, 6, 7, 8 | 6 kept, 0 broken. Promise 2's late checks weren't checked: they need the fake qBittorrent. Press → first frame 4.03 s. |
  | Flags off, the same promises | 6 kept, 0 broken. Press → first frame 4.01 s. |
  | Promise 2, `--slow-catalog 25`, production's flags | Kept. Press → first frame 6.63 s. First key → frame 37.15 s (WARN), 27.57 s of it the slowed catalog. |
  | Promise 2, production's flags, interleaved A/B against the live image `rackett-compat-20261028` | live 6.24 s, mine 5.89 s, live 4.53 s, mine 3.48 s: no slower (mine faster in both pairs) |

- **What the gate can't show:** the kit's three seeded copies are the same size and play as they are, so the new
  rule keeps the tier lead there. Its effect is in the unit tests and in the lead's real-download re-measure.

### Expected effect

In the run's two cases, the press's own copy would have been the engine's at once: no 20 s wait and no warm holding
the swarm. The lead's real-download re-measure after deploy is the test. The app half ships with the app. The engine
half ships with the next engine image, and the app half alone covers the measured case.

## Day 29: the next episode, without stopping (owner P0)

The owner, 2026-12-01: "the auto play next card never shows up on s1 ep 1 of brannock", and "you should never have to
stop watching and find another copy just because an episode pack has one corrupted file". Built on the default branch
after the revert of the prepared-next-episode stack (27085ee, tip 6d244b6). Code: `app/credits.py`, `app/watch.py`,
`app/routers/library.py`, `app/routers/media.py`, `app/static/app.js`. Evidence (production read-only, names hashed):
`~/.local/state/clearstream/p0-next-episode/`.

### What happened (production, read only)

- **The card came 2 minutes into the credits.** The owner's iPhone saved E1 at 3089.7 s of 3243.6 s (12-01 03:04:34
  UTC) and started E2 14 s later. Frames from the file show the credits starting between 3040 s and 3070 s. A
  Paramount logo sits at 3173-3181 s, then a French dubbing card. The credits finder took only the black run that
  lasts to the end, and crew cards with many lines (5-9% dim pixels from their lettering) split the earlier credits
  into short runs. So the keyframe pass found nothing, and the 100 s dense pass found 3179.6 s, after the logo. The
  card waited for that.
- **E2 was never downloaded.** Get & play had cut the season pack down to E1. The pack then read 100%, and E2's file
  sat beside E1: 289 MB long, 1 MB written (the piece it shares with E1's end). The health check called it "The file
  stops at 0:07". The library counted it as finished (only unfinished downloads hid their files), `/display` said the
  next episode was ready, and Next played 7 s of it.
- **Not only S1 E1, and not only Brannock.** Any Get & play of one episode from a season pack leaves its neighbours'
  part-written files like this. A show's first press is usually S1 E1 from a pack, so its E2 is the usual victim. The
  late card hits any episode with a studio logo or busy crew cards in its credits.

### The change

- **The credits' start** (`credits.find_start`): the credits are runs of credits frames, the last one ending within
  20 s of the end, each one starting at most 20 s after the one before (a logo, a busy card). The start is the first
  run of 20 s or more. Brannock S1 E1 now reads 3063.6 s. `credits.VERSION` is 3, so the 217 version-2 answers are
  looked at again; version-1 starts stand. Eight production episodes sampled at random kept their start (moved 0 s).
- **An episode a pack never fetched is not on the NAS** (`watch.parked`): a download at 100% whose `size` is below
  its `total_size` holds its other files out of the library, as an unfinished download does. Its finished files stay
  (`finished_files` asks its file list; with no answer, nothing changes). The library page, availability, Continue
  watching and `/display` all follow. `/display` says such an episode is "missing", never "ready" or "downloading".
  The full availability answer also took a finished download's files by its folder: for a parked pack it now takes
  only the finished ones (`watch.availability`). The kit found that one; the first unit test missed it.
- **Autoplay goes on to Get & play** (`app.js` `playNext`): a missing next episode's card counts down and moves on
  by itself, as a ready one does, once this device has answered the rights question. The 3-unattended limit still
  holds, and autoplay never asks the rights question. No served gzip bytes added (162,162, an equal trim).

What happens near the end of an episode whose next one is missing, with production's flags:
1. Within 10 minutes of the end, the greedy layer warms the next episode's opening (day 27, unchanged). When the copy
   it would take is the household's own pack, it adds nothing: the press joins that pack, whose peers are connected.
2. The card shows at the credits' start and counts down, then Get & play runs as a press: its warm is adopted, or
   the pack is joined and the episode turned on, and the race (`CLEARSTREAM_RACE`) works as for any press.
3. The next episode plays. With the flags off, step 1 is skipped and the press is cold.

### Privacy (card rule 9)

No new shared state. `finished_files` reads a parked pack's file list through each account's own cache
(`keep_look`). Autoplay's Get & play is the member's own press, with its audit row, caps and race.

### Tests

- `tests/test_credits.py::test_the_credits_start_before_a_studio_logo_and_busy_crew_cards`: Brannock S1 E1's real
  210 keyframe samples. Fails before (None), passes after (3063.6 s). Its three guards pass on both.
- `tests/test_d29_next_episode.py`: 3 fail before ("ready" with the empty file), 5 of 5 pass after. Guards: a whole
  finished pack, a pack whose file list doesn't come, an episode the pack did fetch.
- `tests/d15_review_next.cjs`: autoplay's Get & play with the rights answer remembered fails before (the ring never
  fills), passes after. Guard: the third unattended episode, or no rights answer, still waits for a tap.
- The kit's promise 7 (`promises.sh --only 7`, docs/SANDBOX.md "Day 29: promise 7"): a season pack cut down to E01,
  E01 watched to its end, E02 must play by itself within 30 s of E01's end, reach 20 s, with no error card. On the
  tip's image (6d244b6) it fails: E02's leftover file played at once and broke ("The sound is damaged around 0:20").
  With the change it passes: E02's first frame 1.5-1.7 s after E01's end, played to 58 s.
- The whole Python suite in the CI image: 3787 passed, 0 failed (twice). Node: 1686 of 1691 in parallel, the 5 others
  pass alone on the tip and the change (`d24_first_reload`, `d28_ui_responsive` under load 9); TV app 333 of 333.

### The gate (the merge result: tip 6d244b6 plus this change, image `clearstream-nas:p0ne-v3`)

Every run counted (2026-12-02, UTC; evidence `~/.local/state/clearstream/p0-next-episode/`):

| Run | 1 | 2 | 3 | 6 | 7 |
|---|---|---|---|---|---|
| Flags off, 14:20 (fake index in front for the whole gate) | kept ×2 | BROKEN ×3 | kept | kept ×4 | kept |
| Flags off, 14:50 | kept ×2 | BROKEN ×3 | kept | kept ×4 | BROKEN (judge) |
| Production's flags, 15:03 | kept ×2 | kept (3.19 s), late checks skipped | kept | kept ×4 | kept (1.5 s) |
| Flags off, isolated source, 15:11 | | kept ×3 (4.33 s) | | | kept (1.6 s) |
| `--slow-catalog 25`, flags off, isolated | | kept ×3 (4.22 s) | | | |
| `--slow-catalog 25`, production's flags | | kept (6.28 s) | | | |

- **Promise 2's breaks, flags off on the local index:** no first frame. The app's local-index lookup failed in 0.0 s
  ("catalog_local_index failed"), so the press had no copy. The tip's own image breaks the same way at 14:53
  (control, `ctl-tip-p2`). It is this host's local index in the sandbox, not the change; with the fake index
  (isolated source) and with production's flags, promise 2 is kept.
- **Promise 7's 14:50 break** was the judge: E02's heading lands a few ms before E01's `ended`, and the first judge
  wanted it after. E02 played to 57.9 s. Fixed (`judge_next` takes the heading anywhere); all saved runs re-judged.

### Limits and next steps (ranked)

1. **A finished file that is really damaged** (health "bad" on a whole download) still reads "ready". Next: treat a
   current "bad" or "unreadable" verdict as missing in `_next_status`, and keep the press off that copy.
2. **Earlier part-written neighbours** stay on disk until their pack is removed. They are hidden, not deleted.
3. **The TV and Android apps** get the honest "missing" status; their autoplay is unchanged.
4. **The card on a real iPhone** is not measured here (no iPhone on this host).

## Day 29: leaving the wait keeps downloading

Owner P0, seen in person: "people press play it says downloading they exit then go back and it pauses download and
doesn't restart they think it's broken". Base 6d244b6. Not deployed when written.

### What happened

Leaving Get & play's wait paused the download on purpose:
1. The wait closes (Back, the player's close, or another page). On the web this is `pressPlay`'s `finally`, then
   `letGo`. The TV app's `CS.letGo` and Android's `GetPlayRun` do the same.
2. A copy with data on the NAS is sent to `POST /api/torrents/{hash}/keep`.
3. `torrents.keep` paused it (`state.qbit.pause`). With a race, `race._back` paused the winner too.

Nothing resumed it except pressing Play again. Coming back, the title said "Paused on its way to your library · 4%"
and "Its download is paused at 4%", and nothing moved. Then `watch.sweep_kept` deleted it 30 min after the keep, with
its data. This was day 21's deliberate choice (PLAY-NOW.md "Closing keeps what arrived": "Paused, not left
downloading").

None of the other suspects was the cause:
- The engine's hand-over happens only at completion.
- The race's idle end removes only partners, never the press's copy.
- The page doesn't show a stale state: it asks again, and the copy really was paused.
- Day 27's presence rule already keeps one member's Back off another member's copy.

**Production** (read-only: the app database's `audit`, `mode=ro`; accounts and copies as hash prefixes only):
- From 11-25 to 12-02 there were 50 `kept-download` rows. 33 were the test account's (the day-28 real-download
  measurement) and 17 were family or administrator presses, from 4 accounts.
- Of the 17, **10 sat paused for 30 min and were deleted unplayed** (`expire-download`): 990ae141, c9a3a000,
  b5f9c56c, 58dc225a, bc0e4f6e, 8c9d233e, 57b11bf7, dee40096, d1c726cd and 83f89e20, across 3 accounts.
  - Two of them were added again later by the same account, which started from zero: 990ae141 and 8c9d233e.
  - One copy was left twice within a minute by the same account (b5f9c56c), so Play was pressed again and left
    again.
- The app log only covers the time since today's 13:52 restart, so it can't show whether a person opened the title
  page in between.

**Reproduced in the kit** (promise 8, "Day 29: leave and return" in SANDBOX.md; numbered 7 on round 1). Image
`clearstream-nas:release-6d244b6`, 2026-12-02 15:19-15:33 UTC, every run counted; logs in
`~/.local/state/clearstream/p0-resume/` (`before-off.log`, `before-on.log`, `plays-before-*`):

| Flags | Chrome (desktop) | WebKit (iPhone) |
|---|---|---|
| off (`--isolated-source`, fake qBittorrent) | FAIL: on return "Paused on its way to your library · 9%"; a second press played in 1.05 s | FAIL: "· 10%"; played in 1.11 s |
| production's (`--deadline-engine`, greedy, race) | FAIL: "Paused … · 5%"; **no first frame in 180 s** after pressing again | FAIL: "Paused … · 11%"; no first frame |
| production's, first try | INCONCLUSIVE: the kit's leave waited for a % the race doesn't show (fixed: a speed counts too) | INCONCLUSIVE, same |

With production's flags, the owner's whole sentence happens. The second press's `/resume` answered 204, but the
opening engine got no byte from the swarm in 45 s ("Resuming the download… · the download already here: nobody was
sending it after 45 s"). The page's swap then joined the same hash, which didn't move either. The engine's
`pause`/`resume` are plain `handle.pause()`/`handle.resume()` (`opening_engine/engine.py` `Engine.pause`), with no
re-announce. In the kit's one-seeder swarm, the resumed copy never reconnected. Whether real swarms (DHT, PEX)
recover is not measured (see "Limits").

### The change

Leaving keeps the copy downloading. One server change covers the web, the TV and Android, which all send `/keep`.
- `torrents.keep` no longer pauses. It still releases the wait's force start (`play_released`), so the next
  `sweep_forced` (within 60 s) puts the copy back in qBittorrent's queue as an ordinary download. It still records
  `kept-download`, so Play again treats the copy as its own, and still ends the press's race (`race.let_go`).
- `race._back`: a race's winner kept by Back goes on downloading too. Before, it was paused.
- `watch.force_now`: Back landing during a force-on only undoes the force. It no longer pauses the copy again.
- `watch.note_play_stages`: a Play wait that forces a copy clears Back's earlier release. Play again on a copy that
  never paused sends no `/resume`, so `play_resumed` never ran. Without this, the new wait's force start was undone
  at once (`['force on', 'force off']`), and a full queue kept Play again waiting.

Unchanged:
- A copy with nothing on the NAS yet is still cancelled.
- A copy another account added, joined or plays is still left alone (rule 9).
- `sweep_kept` still removes a kept copy that sits paused with nothing since: one kept before this change, or paused
  by hand right after.

On the way back, the title says "Downloading to your library · 31%", and Play waits on the copy as its own. No
app.js or TV bytes changed.

**Decision** (ROADMAP "Lead decisions", 2026-12-02): keep downloading rather than "resume when they come back". The
owner's words say the family expected the download to go on. A copy left alone for 30 min was being deleted anyway,
so resuming on return would still lose it. Cost accepted: a mis-tap left after data arrived downloads the whole film,
which Downloads can remove.

**Privacy (card rule 9).** No new shared state. Back now does the same qBittorrent work whether or not another
member is on the copy: none. Before, the copy was paused when alone and left alone when shared
(`test_member_a_b_back_does_the_same_for_a_and_nothing_to_b_with_caps_at_1`: `alone` is now `[]`, as `shared` was).

### Tests

- `tests/test_d29_leave_keeps_downloading.py` (2 tests):
  - Press, leave, return. The keep sends no `stop`. The copy reads `downloading` after `sweep_forced` releases its
    force, and the title's answer says `downloading` and `kept`. 31 min later the sweep leaves it. Play again forces
    it once (never undone) and reaches ready.
  - On 6d244b6 this test fails on the `stop`. With the change but without the `note_play_stages` line, it fails on
    `['force on', 'force off']`.
  - A guard (passes before too): a kept copy someone paused since is still swept.
- Updated, each asserting the new rule:
  - `test_gp_stuck.py` (3);
  - `test_d27_race.py` (1);
  - `test_d27_getplay_speed.py` (2: a stopped copy is still never started by force start; a force-on during Back is
    undone without a pause);
  - `test_d27_shared_back.py` (2);
  - `test_d28_race_safety.py` (3 cases);
  - `test_sandbox_d23.py` (`--only` takes 1-7).
- Kit: `play --leave`, and promise 8 "leave" in the default gate (SANDBOX.md "Day 29: leave and return";
  `tests/test_sandbox_d29.py`, beside promise 7's).
- The whole Python suite in the CI image (`pytest-ffmpeg51.sh --ci --image clearstream-nas:release-6d244b6`, all
  369 files): 3791 passed, 0 failed, 223 skipped, 20 xfailed. The TV suite (`node --test`): 350 of 350. No app.js,
  TV or mobile file changed.

### The gate (the merge result)

Round 1: image `clearstream-nas:p0resume-6d244b6` (6d244b6 + this change; 6d244b6 was the tip). `promises.sh --calm
6`, 2026-12-02 15:34-16:35 UTC. Every run is counted, with no voids. Logs are in
`~/.local/state/clearstream/p0-resume/`. Promise 8 was numbered 7 then.

| Run | 1 drop | 2 search | 3 handoff | 6 keys | 8 leave |
|---|---|---|---|---|---|
| flags off (`--isolated-source`) | PASS ×2 | PASS ×3 (press → frame 4.01 s) | PASS (0.01 s) | PASS ×4 | PASS ×2 (Chrome 0.49 s, WebKit 0.57 s; return "Downloading to your library · 47%") |
| production's flags (`--deadline-engine`, greedy, race) | PASS ×2 | PASS (4.31 s), late checks SKIP (need the fake) | PASS (0.01 s) | PASS ×4 | PASS ×2 (0.35 s, 0.62 s; return "· 55-61%") |
| `--only 2 --slow-catalog 25 --isolated-source` | | PASS ×3 (4.14 s) | | | |
| the same on 6d244b6 (control) | | PASS ×3 (4.13 s) | | | |
| `--only 2 --slow-catalog 25` (the local index), twice | | **FAIL ×3, twice** | | | |
| the same on 6d244b6 (control) | | **FAIL ×3** | | | |

- **The local index with a slow catalog breaks promise 2 on 6d244b6 too**, the same way: "Your sources aren't
  answering right now, so we couldn't look for this." This change doesn't touch the lookup. It is the kit's known
  limit, not a new finding: the local index doesn't answer inside a sandbox today (#326 made the isolated source the
  default, and `--real-source` reads INCONCLUSIVE). Evidence: `ev-after-slow/`, `ev-control-slow/`.
- Flags: the production run's promise 2 is PASS, not INCONCLUSIVE, so the race's and greedy layer's lines ran.

**Round 2** (rebased onto #323's head b177d0e, with #326's kit). Image `clearstream-nas:p0resume-b177d0e`,
`promises.sh --only 1,2,3,6,8 --wait-slot 3600`, isolated source (the default), 2026-12-02 16:45-18:05 UTC. Logs are
in `~/.local/state/clearstream/p0-resume/r2/`.

| Run | 1 drop | 2 search | 3 handoff | 6 keys | 8 leave |
|---|---|---|---|---|---|
| flags off (`--calm 6`) | PASS ×2 | PASS ×3 (4.04 s) | PASS (0.01 s) | PASS ×4 | PASS ×2 (0.55 s, 0.88 s; return "Downloading to your library · 48-57%") |
| production's flags (`--calm 10`, `SBX_MAX=4`) | PASS ×2 | PASS (3.87 s), late checks SKIP (need the fake) | PASS (0.04 s) | PASS ×4 | PASS ×2 (0.37 s, 0.53 s; return "· 48-52%") |

- One more production-flags run is counted, as no result: it was refused a slot after its 3600 s wait. It was
  started before the lead raised the host's limit to 4 sandboxes, and the others filled the 4 slots.
- Several results were taken at a 1-minute load of 8.7-11.9, which the gate marks.
- Load: the first runs were taken at a 1-minute load of 8.5-10.1 (other teams' gates), which the results mark. The
  later runs were at 1.5-6.

### Limits

- A race the partner won leaves the page's own copy as the race paused it (the reserve), kept. The sheet can then
  list two downloads, one paused. Play again resumes the one it finds, and `sweep_kept` removes the idle reserve
  after 30 min. Not changed here.
- Copies kept paused before the deploy stay paused until Play is pressed, or are swept 30 min after their keep.
- A Play ask still in flight that lands after Back re-forces the kept copy until its wait's 600 s are up
  (`PLAY_STAGES_SECONDS`). It downloads either way.
- **The engine's resume after a pause** (above) is not fixed here: this change only stops Back from pausing. A copy
  paused another way (Downloads' pause, a copy kept before this deploy, `race._switch`'s dead winner) and then
  resumed in the engine may still not restart. Next: re-announce on resume (`handle.force_reannounce()`, and the DHT
  where it is on) and test it on the Jetson's private swarm. Ranked first in the next items.

### The merge desk's review (PR #329, 2026-12-02)

No blocker; shipped as a P0 (today's harm, 10 of 17 left copies deleted unplayed, outweighs the two gaps below).
The desk restored one weakened check (`test_d27_shared_back`: the exact work list again, so a force on then off or a
stop fails it). For the team's next round, ranked:

1. **MAJOR: no cap on left copies, and "waits in qBittorrent's queue" is wrong under production's flags.** Play's
   copies live in the opening engine, which has no queue (`opening_engine/engine.py` ~181 `active_downloads: -1`,
   not auto-managed ~314; `DeadlineEngine.force_start` does nothing, `app/engine.py` ~150). A member who presses
   four titles and leaves each downloads all four at once with the greedy connection settings, beside another
   member's stream on the same VPN line; disk is checked only at the add (a magnet: the 5 GB floor). Next: at most
   ~1 running left copy per account and 2 overall (the oldest beyond paused, with honest words, e.g. "Waiting its
   turn"); at `/keep`, check free space for the copy's remaining bytes; fix the docstrings' queue claim
   (`torrents.keep`, `watch.play_released`).
2. **MAJOR: a stalled left copy stays forever.** `sweep_kept` removes only paused copies (`watch.py` ~1795), and the
   new test asserts a 31-minute idle copy stays. A dead swarm left at 3% reads "Downloading · 3%" for good, holding
   its data and an engine handle. Next: also sweep a left, unplayed, unfinished copy whose `last_activity` is older
   than a window (2-6 h).
3. MINOR: a Play ask in flight just after `/keep` re-forces the copy and wipes the release (`watch.py` ~2614): keep a
   `released_at` and ignore asks within ~3 s. On qBittorrent setups (beta, Jetson) that bypasses the 3 slots for up to
   600 s.
4. MINOR: back after more than `PLAY_STAGES_SECONDS` (600 s), Play again doesn't force the copy (no stage entry, no
   `/resume` → no `top_priority`): on qBittorrent with full slots it reads "queued". Create the entry with
   `note_play_add` when a kept hash is asked about; test a return after the window.
5. NIT: `race._back` leaves the winner forced until the next `sweep_forced` (up to 60 s); say so in its docstring.

Checked and fine: `keep` needs this account's own recent add and `play_released` runs only without other members on
the copy, so no member can keep, release or stop another's; the race's reserve goes through `_remove`, the winner stays
held with a kept-download row, no torrent is left untracked and unpaused; no double force start; the updated tests
assert the new behaviour.

Speed check before the ship (merge desk, 2026-12-02 19:00-19:36 UTC): the gate's promise 2 with production's flags
read 6.64 s on #328+#329, so press → first frame was A/B'd, interleaved, `promises.sh --only 2 --deadline-engine`
(race, greedy), host load 5-9. Live 427ca0b, 10 runs: 3.19 3.62 4.86 5.59 5.94 6.66 6.88 6.90 7.05 7.75 (median
6.27 s). Images with #329, 10 runs: 5.22 5.84 6.00 6.43 6.81 6.84 7.04 7.12 7.40 8.34 (median 6.82 s). #328 alone,
3 runs: 5.74 5.86 6.32; 6d244b6, 3 runs: 5.60 5.79 6.80. The first 6 pairs leaned against #329 (30 of 36); the last
4 interleaved rounds had #329 faster in 3. Within the noise: no regression shown. The extra time, where present, was
before the copy read ready (the availability polls), never after it. Evidence: `~/.local/state/clearstream/gates/
ab-p2/`, `ab-p2b/`, `ab-p2c/` (`summary.txt` in each).

## Day 30: Riptide round 4

The copy-rank team, 2026-12-03, on e82a451 (the default's tip and production's app; engine r11-p0b). The round-3
re-measure on production (`~/.local/state/clearstream/getplay-d12528f/`: `analysis.md`, `results.jsonl`,
`stages-raw.jsonl`, `race-log-raw.jsonl`, `BUG-runtime-1min.md`) had 35 of 35 presses ready, with a median of 17.5 s
(films 14.5 s, pack episodes 23.7 s). The night's triage found the S1 E0 press at 00:50 UTC
(`~/.local/state/clearstream/deploy-logs/prod-logs-before-d12528f-20261203T015616Z.txt`).

### 1. Why pack episodes are slower (measured)

- **Converted leads that stayed:** 3 of the 11 pack episodes (4947, 3792, 8384) led with a 1080p HEVC copy that must be
  converted, at 16-21 seeders. Each had a copy that plays as it is with 12-13 seeders (`results.jsonl`, `top`).
  `direct` asked for as many seeders as the lead, up to 20, so none qualified. Those three pressed slow swarms:
  0.29, 0.77 and 1.0 MB/s, ready in 23.7, 27.2 and 22.1 s.
- **A "1 min" catalog runtime:** 1 series (8936) had one. See item 3.
- **The opening's first piece in a pack:** the stage times put episodes behind films on `gap_s`, the longest wait
  for the opening's first missing piece. Episodes have a median of 11.9 s against films' 7.5 s, and `gap_piece` is 0
  or 1 in 9 of 11. In a season pack the episode's first piece is shared with the previous file's tail. Press 5444, a
  7-file pack with 32 MiB pieces, downloaded at 3-6 MB/s while that piece stayed missing for 59.7 s, with 4 overdue
  deadlines. The race woke only on `held`, at 32 s, and a partner won at 61.9 s.
  - **A wake on "opening not growing while bytes flow" was replayed over the 35 traces, and rejected.** At 12 s, with
    no opening growth for 8 s and 512 KB/s or more arriving, it fires on 14 presses (13-18 for 6-10 s windows), most
    of them healthy films ready in about 14 s. It would add races, and household bandwidth, to about 40 % of presses
    to save time on one. It's left as the next step, below.
- **The 24 MiB need** (`partial.READY_BYTES`) on 6 of 11 episodes is the designed cushion for a download slower than
  its film plays (speed < bitrate × 1.15). Or it fell on fast copies, where it cost under 2 s. It isn't the gap.

### 2. The rule changes (`releases._sooner`, `releases._lead`)

- **`direct` needs at most 10 seeders** (`WEAK_SEEDERS`, was 20): "as well shared" is now 5 at least, 10 at most.
  Films were ready in a median 30.2 s with 10-19 seeders and 33-35 s with 20+ ("Day 29: the lighter healthy copy").
  This holds for every gain: the 20-seeder bar of `_far_healthier` itself is unchanged.
- **A lead both weak and converted** may give way to a heavy copy, up to `WEAK_CONVERTED_MBPS` (2 × 4.5 Mbit/s), when
  that copy plays as it is and is far healthier. This is title 3064: 2.39 GB, 6 seeders, converted (32.2 s, won by
  a partner), against 7.75 GB, 57 seeders, 8.1 Mbit/s over 137 min. A remux-sized copy (65 Mbit/s) stays out, and so
  does a heavy copy for a lead that is only weak or only converted.
- **The stages line:** `lead_mbps` (the Recommended copy's Mbit/s, so a heavy pick shows) and `runtime_ignored`.

### 3. An implausible catalog runtime (`releases.runtime_minutes`, `PLAUSIBLE_MINUTES`)

A film's runtime outside 10-600 minutes, or an episode's outside 3-300, is set aside: `bitrate` falls back to the
catalog medians (`FALLBACK_MINUTES`). The race's bitrate in `watch` then uses the file's own probed rate alone
(`_film_rate`), which is the "file's own duration" once the file is probed. The lookup's stages line says
`runtime_ignored`. BUG-runtime-1min.md's repro now recommends the copy that plays as it is.

**Not done: the library-health flag.** Library health checks files (ffprobe of each library file); a catalog title
has no row there. Flagging it needs a title-level health row and its UI (app.js has no bytes to spare). Until then,
`runtime_ignored` on the stages line counts them.

### 4. An episode no copy has (production 12-03 00:50)

The owner pressed S1 E0 of a 1959 series that the catalog lists and no copy has. Each of three season packs logged
`selected episode files: 0` and turned dead at 1.4 s, with 0 content bytes and 11-21 KB/s of metadata traffic. All
three were kept (`/keep`), not cancelled. The same press joined them again 8 s later. A later press (00:51:03) found
its own episode in one of them, which stayed paused.

| Item | Mechanism (checked) | Change |
|---|---|---|
| (a), (b) the wording | Every copy's reason was "This copy doesn’t include this episode", and the page added "Try again later or choose a different version", with a Try again button | `pressPlay`'s `noCopy`: "No copy has this episode.", with no Try again. Showing it before the press would need each pack's file list at lookup time: not done |
| (c) the paused pack | `select_pack_files` pauses a pack that lacks the asked episode; a later ask that finds its file set the file's priority but never resumed it | Resumed when that step had paused it (`state._pack_paused`, a server-scope set in the privacy manifest). A pause made in Downloads is never lifted |
| (d) `/keep` on 0 bytes | `copyHasData` counted `dlspeed > 0`, which metadata traffic is | It counts content only (`progress`, `stream.fraction`) |
| (e) kept 10 h | `watch._kept` dropped a keep after any later submission, the keeper's own join included. A join is never kept or cancelled by the page, so the three packs were nobody's kept copies | The keeper's own join no longer counts; another account's join or any add still does. `sweep_kept`'s paused and unmoved checks are unchanged |

app.js pays for (b) and (d) with trims of the same behaviour (`x && x.y` written `x?.y`, and `.length > 0` used as
a truth). Net change on 162,660 B gzip: −3 B; Brotli −8 B.

### 5. "Unfinished" presses that were ready (`watch.note_race_won`)

All 4 "unfinished" stages lines in the re-measure were presses whose race a partner won (`race decided`,
`winner_is_own: false`): 4947, 5444 and 6414, plus film 6692. Title 3064 had no line at all. `rewrite` shows the
partner's ready opening as the press's copy, but the press's own copy never got ready, so its line was written by
the 600 s timeout as "unfinished". `race._decide` now logs the press's line "ready" at the decision, with `won_by`
(the partner's 8-hex prefix) and the times its own copy reached.

### Tests (`tests/test_d30_riptide_r4.py`, `tests/d30_riptide_r4.cjs`)

| Test | Kind | On e82a451 |
|---|---|---|
| `test_a_converted_episode_lead_gives_way_to_a_direct_copy_with_10_or_more_seeders` | behaviour | fails: `('4947', 'tier') == ('4947 720p', 'direct')` |
| `test_a_weak_converted_lead_gives_way_to_a_heavy_far_healthier_copy_that_plays_as_it_is` | behaviour | fails: the 6-seeder lead stays |
| `test_an_implausible_catalog_runtime_is_set_aside` | behaviour | fails: `runtime_minutes` takes no kind |
| `test_the_stages_line_shows_the_lead_s_bitrate_and_an_ignored_runtime` | behaviour | fails: no fields |
| `test_a_press_a_race_partner_won_is_logged_ready_at_the_decision` | behaviour | fails: no line at the decision |
| `test_a_pack_paused_for_an_episode_it_lacks_resumes_when_an_ask_finds_its_file` | behaviour | fails: no resume |
| `test_a_kept_copy_its_own_press_joined_again_is_still_swept` | behaviour | fails: nothing swept |
| `d30_riptide_r4.cjs`: a copy with only metadata traffic has no data | behaviour | fails: `true` |
| `d30_riptide_r4.cjs`: an episode no copy has says so, with no "try again later" and no Try again (`noCopy` lifted out of app.js) | behaviour | fails: the old words, with Try again |
| `test_guard_a_real_short_runtime_still_counts` | guard | fails only on the new signature and field |
| `test_guard_a_direct_copy_must_be_well_shared_itself`, `test_guard_the_heavy_allowance_needs_a_lead_both_weak_and_converted_and_stays_bounded`, `test_guard_a_press_its_own_copy_won_is_left_to_its_own_answer`, `test_guard_a_pack_paused_by_someone_else_is_never_resumed_by_the_select_step`, the `.cjs` guard | guard | pass |

### Validation (2026-12-03 11:25-12:02 UTC; the merge result = tip e82a451 + this change)

- **CI's full tier on the Jetson** (`scripts/ci/jetson-pytest.sh --full`): 4035 passed, 1 failed, 136 skipped, 20
  xfailed; ruff 0; node 0. The failure was the day-29 guard below, which this change's decision moved. With it updated,
  that file and the copy-rank, stuck-copy and privacy files pass (66 passed).
- **Node:** the whole web suite, 1743/1743, and the TV suite, 351/351. `d30_riptide_r4.cjs` was rerun after its
  `noCopy` test was added: 4/4.
- **Perf budget:** app.js 162,657 of 162,700 gzip (base 162,660) and 135,724 of 135,780 Brotli (base 135,732).
- **The promise gate** on image `clearstream-nas:crp0-r4`, `--calm 6 --wait-slot 1800`, SBX_MAX=2. Evidence is in
  `~/.local/state/clearstream/riptide-r4/gate/`. Every run is counted; there were no voids and no kit holds.

  | Run | Result |
  |---|---|
  | Production's flags, promises 1, 2, 3, 6, 7, 8 | 6 kept, 0 broken. Promise 2's late checks weren't checked: they need the fake qBittorrent. Press → frame 3.19 s |
  | Flags off, the same promises | 6 kept, 0 broken. 7 checks were taken above load 8 (flagged in the log) |
  | Promise 2, `--slow-catalog 25`, production's flags | Kept. Press → frame 4.67 s. First key → frame 35.43 s (WARN), 27.56 s of it the slowed catalog |
  | Promise 2, production's flags, 5 interleaved pairs against the live image | live 2.78, 7.70, 4.99, 6.94, 6.84 s (median 6.84); this change 6.64, 7.51, 5.93, 3.23, 6.82 s (median 6.64). Faster in 3 of 5 pairs: not slower. Both images split into about 3 s and about 7 s runs |

One older guard changed with the decision: `test_d29_copy_rank_p0.py`'s converted-lead guard listed a 15-seeder copy
that plays as it is as "fewer than the lead's 20". It now qualifies, so that case was removed (the 9-seeder one
still guards the floor).

### Next, ranked

1. **The pack's first piece:** a race wake for an opening that doesn't grow while its copy downloads fast, narrower
   than the replayed rule. For example, only for a pack copy, only after 15 s, only when the missing piece is the
   file's first. The replay showed press 5444 losing 20-30 s and nothing else. Measure it with the race re-measure.
2. **The library-health row** for a catalog runtime set aside (item 3).
3. **Missing episodes before the press** (item 4a): offer an episode only when a copy's file list has it, which
   needs the file lists at lookup time.

### Riptide round 4: the merge desk's review (PR #347; fixed in the desk's follow-up PR)

No blocker. Fixed by the desk: "No copy has this episode." fired on mixed failures (`noCopy`, app.js), because
`told.endsWith("episode")` read only the last copy's reason: a single-episode file with a dead swarm, then a season pack
without the episode, said "No copy has this episode." with no Try again — false, the first copy had it. Now only when
every copy gave that reason (`tests/d30_riptide_r4.cjs`, fails before). Also: app.js's Brotli ceiling 135,780 → 135,860
(#341 + #347 + this fix together measure 135,835; each alone fits), owed to the day-30 lean team with its 500 B.

For the next round: the 20 → 10 seeder bar applies to every swap, not only "direct" (keep `min(lead, HEALTHY_SEEDERS)`
unless the gains include "direct"); `_pack_paused` (watch.py ~1481) can resume a pack a member or the race paused after
the select step's own pause, also from an automatic ready-ahead or Follow join (discard the digest on such a pause);
the 30-minute sweep timer counts from the original keep, not the keeper's later join (watch.py ~1784); `note_race_won`
runs in `observe` without a try; dropping `dlspeed` from `copyHasData` also makes a metadata-only copy "dead" after
180 s (say so here).

## Day 30: Riptide round 5

The Riptide team, 2026-12-03, on 688d265 (production's app; the local `origin/main`; the
task couldn't fetch). Evidence is the round-4 re-measure, `~/.local/state/clearstream/getplay-ce72ca9/`
(`results.jsonl`, `race-log-raw.jsonl`, `analysis.md`) and REPORT.md's last section in `getplay-427ca0b/`: 33 of 34
ready, median 22.0 s; rounds 3 and 4 together 1 of 69 failed (1.4 %). This round's own evidence is in
`~/.local/state/clearstream/riptide-r5/`.

### 1. The one dead press (8384 S1E3, 13:57, dead at 66 s)

What the press saw (`results.jsonl` press 24, `notes` and `copies`): copy 1 (13 seeders) was dead at 19.6 s, with
`phase: error` and `dead: no_peers`, so nobody was connected. Copy 2 (19 seeders) was connected but had no file
details at 46 s, so it was given up at `PLAY_SWAP_AFTER`. Copy 3 was the race's partner `d2558c8b`. Its select step
had logged `selected episode files: files 0` at 13:57:21 and paused it, so when the page added it at 66.3 s it was
dead at once. Play's 3 tries were then spent. Its order was 13, 19, 14, 19 and 49 seeders, so the 49-seeder copy
(rank 4, must be converted) was never tried.

**The 0-file pack was a matcher miss, not a missing episode.** The local index still lists its file list (Bitmagnet's
`torrent_files`, read only): 9 files, `E01. <episode name>.mkv` to `E09. …`, in a `<show> [S01] WEB-DL 1080p` folder.
`watch.file_episodes` reads a season only from `S01E03`-style names or a folder named exactly "Season 1".
`_bare_episodes` reads only bare numbers ("Title - 03", "03.Title", "[03]"). So every episode came back None.
Replayed on the real file list in the CI image: before, episodes 1, 3 and 9 → None; after, files 0, 2 and 8.

| Change | Where |
|---|---|
| An episode-marked number with no season ("E03", "EP03", "Ep 03", "Episode 3") counts as a bare number. It is trusted only as bare numbers are: pack-wide, one per file, 1..N with no gaps or repeats, and never in a pack whose names give a season | `watch._BARE` |
| A pack Play asked one episode of that lacks it says so as `wait.dead: "no_episode"`, apart from the label | `watch.availability` |
| A copy given up with no content whose `wait.dead` is set (`no_peers`: nobody at 20 s; `no_episode`) doesn't use one of Play's tries. At most 2 such free tries, so at most 5 copies; a press where every copy is unshared now says "No working copy found" after about 5 × 20 s instead of 3 × 20 s (the desk's review: a dead copy counts even with data, each copy once, only copies this press tried) | app.js `pressPlay`, `free`, `most()` |
| After two copies given up without their file details (`wait.metadata: false`), the next copy is the best shared of the next three in Play's order, even one that must be converted | app.js `pressPlay`, `starved`, `first()` |

**Why not every metadata death is free (a mismatch with the brief).** The brief asked that a copy dying at metadata
use no try. `tests/gp_stuck.cjs` test 3 is the "Dune" dead swarm: every copy is connected to one peer and never gets
its details. That test pins the 3-copy cap that makes such a press say so within 3 min (`PLAY_MAX_COPIES` was 4, "a
dead swarm took 3 min to say so"). Making all of them free would take that press to about 4.3 min. Only the quick
deaths are free: nobody connected at 20 s, or a 0-file pack (seconds). A connected copy with no details still uses
its try after 45 s, and still counts toward the best-shared switch. The 13:57 press replayed
(`tests/d30_riptide_r5.cjs`): tries tok-1 (free), tok-2, then the 49-seeder tok-5, which plays. Before the change it
tried tok-3, the 0-file pack, at 67 s and failed, as production did at 66 s.

**Mixed cases.** A 0-file death is no "metadata death" (it had its details), so alone it never switches the order.
An episode no copy has now tries 5 packs, not 3, and still says "No copy has this episode." (round 4's words). The
TV app (`apps/tv-web`, its own 3-copy `play_order`) is unchanged.

**Greedy's warms gain too:** `greedy` picks a pack's file with the same `watch.episode_file`, so the 13:57 layout
warms the right file now.

**How wide the matcher change is.** Old against new `_bare_episodes` over 4,000 season packs from the local index
(3+ files, names with a season): 24 packs gained a mapping and none lost one. Every gained mapping was read by eye on
redacted names (`E01 - …`, `…E05.1080p…`, `EP01 [1080p]`, `Episode 01`, `S2 - E01`, `ep01 (848x480)`). Each was
right. The scripts are `diff.py` (the sample) and `probe.py` (the 13:57 pack) in `~/.local/state/clearstream/riptide-r5/`.

### 2. `/from-result`'s steps (`routers/torrents.AddSteps`, `play add steps`)

Round 4's slow add was 5444 S4E2. Its lookup took 14.1 s (public sources), then `/from-result` took 13.4 s. It was the
only `catalog_rackett` add of three that was slow. All 36 local-index adds took at most 0.3 s (median 0.06 s), as
`added_s - add_at` in `results.jsonl` shows. A catalog `.torrent` link comes from Rackett's `/download`
(`CatalogProvider.fetch_torrent`), shared with greedy's warm of the same copy (`_resolved`). So the fetch is the
likely step, but the evidence doesn't prove it. **Not fixed:** each add now logs its steps, and the next re-measure
will name the step.

- **The line:** `play add steps` with `hash` (an 8-hex prefix, or "" when refused before a hash was known), `outcome`
  (`added`, `joined`, or the HTTP status, e.g. `409`), `total_s`, and `steps`. The steps, in seconds, in order:
  - `link`: the catalog's `.torrent` or magnet, or another provider's `.torrent`;
  - `warm`: greedy's `claim`;
  - `listed`: qBittorrent's list, for a join;
  - `names`: the already-on-disk check;
  - `space`: free space;
  - `add`: the client's add;
  - `race`: hand-over or note;
  - `note`: the stages entry;
  - `top`: topPrio;
  - `audit`: the submission row, which may wait up to 20 s on a stalled writer.
- **Names:** no title, file or account in it.
- **The stages line** carries the same seconds as `add_steps`.
- **The press's `get and play stages` line** carries `files`, the episode files its pack selected, so a 0-file pack
  shows on the press's own line. The `selected episode files` line was already there.

### 3. The 5444 series (64 s and 75 s): report only, no fix

From the round-4 snapshots (`results.jsonl`, `snaps`):

- **S4E2** (`9cd19007`, a single 720p file, 1 MiB pieces):
  - The add took 13.4 s and the lookup 14.1 s (item 2).
  - Then **1 seed was connected of 52 listed**, at 0.2-0.6 MB/s, with 22 of 22 deadlines overdue at 53 s.
  - The opening needed 25 pieces; it had 3 at 53 s. Ready at 64 s.
  - **Cause:** a thin swarm behind a slow add. Not a code fault.
- **S4E3** (`0d1e2f3a`, a 7.6 GB season pack of 7 files, mp4):
  - **32 MiB pieces**, and the mp4's index is at the end (`waits_at_from_end: 38`). The opening needs pieces 0-1 and
    the last one.
  - At 51 s it had 29 seeds, 5.2 MB/s and about 190 MB in, yet **0 of its 2 head pieces were done** (both
    downloading) and 5 of 5 deadlines overdue: `held`.
  - Copy 2 (8 MiB pieces, mkv) had 2 of its 4 head pieces at 59 s. The press was ready at 75 s, from a library file.
  - Round 4 saw the same pack held 59.7 s.
  - **Likely cause:** a 32 MiB piece completes only when every one of its 16 KiB blocks has arrived. Spread over many
    peers, one slow peer holds the whole piece. This is a hypothesis: the engine logs no per-block or per-peer facts,
    so it is not confirmed and not fixed.
  - **Next:** log a held deadline piece's slowest peer and its block count, then decide between a race wake for
    held 32 MiB packs and re-requesting the head blocks from faster peers.

### 4. The desk's round-4 notes (`note_race_won`)

- **Done:**
  - `note_race_won` runs inside the race's `observe`, so inside a Play ask. It is now in a `try`, as
    `note_play_candidates` is.
  - A metadata-only copy is "dead" after 180 s (`downloadDead`, `PLAY_DEAD_ON_ARRIVAL`) once `copyHasData` dropped
    `dlspeed` (round 4). That is as designed: nothing of it is on the NAS.
- **Not done (not in this brief; ranked below):**
  - the 20 → 10 seeder bar for every swap;
  - `_pack_paused` resuming a pack someone else paused;
  - the keep sweep's timer after the keeper's own join.

### Tests (`tests/test_d30_riptide_r5.py`, `tests/d30_riptide_r5.cjs`)

| Test | Kind | On 688d265 |
|---|---|---|
| `test_an_episode_marked_pack_in_a_season_folder_selects_its_episode` | behaviour | fails: None |
| `test_a_pack_without_the_episode_says_no_episode_and_its_stages_line_counts_0_files` | behaviour | fails: `dead` None, no `files` |
| `test_a_pack_with_the_episode_is_no_dead_copy_and_counts_1_file` | behaviour | fails: no `files` |
| `test_from_result_logs_each_step_with_a_hash_prefix_and_no_name` | behaviour | fails: no line |
| `test_a_refused_add_logs_its_steps_with_the_status` | behaviour | fails: no line |
| `test_a_race_win_whose_stages_entry_is_broken_never_fails_the_ask` | behaviour | fails: KeyError |
| `test_guard_episode_marked_numbers_are_still_trusted_only_pack_wide` | guard | passes |
| `.cjs`: 13:57 replayed (free tries, then the best shared) | behaviour | fails: tok-1, tok-2, tok-3 |
| `.cjs`: a 0-file pack and a copy nobody shares leave Play its three real tries | behaviour | fails: stops after 3 |
| `.cjs`: the free tries stop at two; an episode no copy has still says so | behaviour | fails: 3 adds, not 5 |
| `.cjs` guard: one copy without details keeps Play's order | guard | passes |

`tests/gp_stuck.cjs` test 3, the "Dune" dead swarm (3 copies, ended under 180 s), is unchanged and passes: the guard
for the free-try limit.

### Bytes

app.js's change is +99 B served gzip (counters, `most()`, `first()`). Seven rewrites with the same behaviour pay
back 19 B. Each is `!!x && x.y === v` written `x?.y === v`, where `v` is never undefined:
- `takeWarmStart`;
- the title bar's `heading`;
- `owned`;
- the three `ours` checks;
- `nextOurs`.

The net is +80 B gzip and +156 B Brotli-10 on 688d265, which leaves the fixes room 5 B over. Helpers for the repeated
`[...racing.keys(), ...others.keys()]` cost gzip more than they saved (+12), so they were reverted.

The budget entry (`perf-budget.json`, 162,960 gzip and 136,080 Brotli) says **LEAD DECISION NEEDED**. It is owed to
the day-30 lean payback row.

### The re-measure's driver

`press.py`, the re-measure's copy of app.js's try rule, needs the same change, or the next re-measure won't
exercise it. A proposed patch (not applied: the driver is the lead's) is in
`~/.local/state/clearstream/riptide-r5/press-py-r5.patch` (FREE_MAX, `most()`, the best-shared pick).

### Validation

2026-12-03, 14:20-16:30 UTC. Load was 3-9 (other teams' gates), and the family was active (not gated on, the
owner's rule).

- **Tests:**
  - `tests/test_d30_riptide_r5.py`: 7/7 in the CI image, and 6 fail / 1 guard passes on an untouched copy of 688d265.
  - With round 4's tests, `test_watch_pack_episode`, `test_d27_race`, `test_perf_budget` and the privacy-manifest scan:
    65/65.
  - `d30_riptide_r5.cjs`: 4/4, and 3 fail / 1 guard passes with `PLAYNOW_SOURCE` set to 688d265's app.js.
  - The whole web node suite: 1760/1760. The TV suite: 351/351.
  - ruff: clean.
- **CI's full tier on the Jetson** (`jetson-pytest.sh --full`): 4078 passed, 1 failed, 138 skipped, 20 xfailed; ruff
  0; node 0. The one failure was `test_perf_budget`: the copy was taken before the budget entry was added, and it
  passes since.
- **The promise gate**, run on the merge result: image `clearstream-nas:team-riptide-r5`, 688d265 plus this change
  (before the `note_race_won` try, which is server-only). Settings: `--calm 6 --wait-slot 3600`, SBX_MAX=2. Evidence
  is in `~/.local/state/clearstream/riptide-r5/gate/`. Every run is counted.

  | Run | Result |
  |---|---|
  | Production's flags (`--deadline-engine`, RACE, GREEDY), promises 1, 2, 3, 6, 7, 8 | 6 kept, 0 broken. Promise 2's late checks weren't checked: they need the fake qBittorrent. Press → frame 3.51 s |
  | Flags off, promises 1-8 | 7 kept, **1 broken: promise 1 in WebKit, "the browser's page stopped answering" +3.1 s after the press** (taken at load 8.8). The gate matched it to the named kit hold, its second kind (llvmpipe threads busiest) |
  | Promise 2, `--slow-catalog 25`, production's flags | Kept. Press → frame 6.69 s; first key → frame 37.34 s, 27.57 s of it the slowed catalog |
  | Promise 2, `--slow-catalog 25`, flags off | Kept. Press → frame 4.14 s; first key → frame 34.76 s |
  | **Interleaved control** for the break: promise 1 in WebKit, 4 plays a side, alternating change, live, change, live | This change: 8 plays, 7 kept, 1 known start wedge (counted apart, kept), **0 hangs**. Live 688d265: 8 plays, 6 kept, **2 of the same hang** (+3.1 and +3.2 s, WebKit at 279-310 %). With the gate's run, 1 in 9 on the change against 2 in 8 on production: it isn't this change's |

- **Perf budget:** app.js 162,955 of 162,960 gzip and 136,076 of 136,080 Brotli (the new entry).

### Next, ranked

1. **The re-measure with the patched driver:** whether presses like 13:57 now play, and `play add steps` for every
   add (item 2's step).
2. **The slow catalog add**, once the step is named. If it is `link`, two options: resolve a Rackett copy's link at
   lookup time for the first two in Play's order (greedy resolves only its warm), or prefer its magnet when it has one.
3. **32 MiB packs held at the head** (item 3): log the held piece's peers and blocks first.
4. **The desk's round-4 notes** not done (item 4).
5. **The TV app's tries:** the same free tries for `apps/tv-web`, if the re-measure shows the web gain.

Round 6 (2026-12-03 evening) checked the re-measure's held first piece of a pack episode. The straddle hypothesis
doesn't hold. Its round 2 changed the engine: an adopted warm is now a sequential Play copy, deadline pieces go back
to the top priority after a file-priority change, and a held opening piece is logged once. All of it is in
[OPENING-ENGINE.md "Day 30: Riptide round 6"](OPENING-ENGINE.md).

## Day 31: Get & play preferences

Settings → Library caretaker → "Get & play preferences" is the owner's "riptide configuration". It is the
administrator's one choice for the household: Balanced (the default), Prefer smaller files, Prefer more sources, Prefer
best quality, and "Prefer copies in <household language>".

The choices are weights on the copy-rank rule above (`releases.group`'s `prefer` and `language`, set from the settings
table at every start and on each change), not a new engine. Balanced is today's rule exactly:
`tests/test_d31_caretaker.py::test_balanced_is_todays_ranking` pins the answers to 5f9a9bd's. The table of effects is in
[LIBRARY-CARETAKER.md](LIBRARY-CARETAKER.md#get--play-preferences-releasesgroup).

## Riptide Neon Slices 2 + 4: piece/pack-aware copy ranking & opening-only sheet-dwell warmup

### Slice 2: piece-size & pack-overhead copy ranking (`app/releases.py`)
- Season/series packs divide their size across episodes (`_pack_episode`), which previously let giant 24–60 GiB packs
  (16–32 MiB pieces, requiring 48–96 MiB just for opening + tail `moov`) outrank comparable single episodes (1–2 MiB
  pieces, ~10–12 MiB opening) and compact 4–8 MiB-piece packs.
- `app/releases.py` estimates BitTorrent piece length (`estimated_piece_bytes`) from total torrent size
  (`torrent_size_bytes`) and adds a pack/piece opening-overhead weight (`effective_start_size`, `_pack_tier`) in
  `_pick_order`, `_play_key`, and `_lead` (for `balanced`/`smaller` modes).
- Single movies (no `pack`, no explicit `>=16 MiB` piece metadata) receive 0 overhead, keeping
  `test_balanced_is_todays_ranking` (`TODAY`) bit-for-bit unchanged. Quality tiers, seed-health floors, and explicit
  `prefer="quality"` / `prefer="seeders"` semantics stay intact.

### Slice 4: opening-only sheet-dwell warmup (`app/config.py`, `app/greedy.py`, `app/watch.py`, `app/routers/entertainment.py`, `app/indexer.py`, `app/static/app.js`)
- **Opening-only cap:** Default `greedy_warm_bytes` drops from 64 MiB to **8 MiB** (`partial.MIN_START_BYTES`), so an
  opening-engine warm keeps only `[0, 8 MiB)` + 2-piece tail/`moov` at non-zero priority, enters end-game mode on the
  opening immediately during the sheet dwell, and stops (`is_finished=True`, 0 B/s) instead of pulling the rest of the
  film while browsing.
- **Active-playback yield:** Sheet warms skip starting and active sheet warms drop on `tend()` whenever any household
  HLS/VOD session is active (`_streams_busy`) or any non-warm download is actively pulling bytes/deadlines
  (`_downloads_busy`). Household-wide content/identity-blind presence bit only; `CLEARSTREAM_GREEDY` kill switch and
  all presence mitigations stay intact.
  - *Hotfix (paused/stopped `opening_engine` torrents):* `_downloads_busy()` skips paused, stopped, errored, missing,
    and upload/seeding states (`stopped*`, `paused*`, `error*`, `missing*`, `uploading`, `*UP`) before checking
    `dlspeed` or `deadlines > 0`, so paused `opening_engine` torrents with lingering deadlines never block warming.
  - *Day 38 (the log names the reason):* a yield logs `greedy warm yielded` (before it starts) or `greedy warm
    stopped, yielded` (a running warm on `tend()`) with `yielded_to`: `playback` (`_streams_busy`), `opening deadline`
    (an opening press waits on deadlines; it wins over a plain download) or `other download` (any other download
    pulling bytes), from `_busy_reason`. Before, every yield said "yielded to active playback". Who yields is
    unchanged; yielding only to a press or playback is an open proposal (ROADMAP.md "Open: a sheet warm yields to any
    download"). Test: `tests/test_d38_greedy_yield_log.py`.
- **Zero-delay warm triggers & prompt cancellation:** `ReleaseFinder.inflight()` + `Greedy.offer_inflight()` start
  warming the instant an account's own in-flight search settles (removing the 1.5–4 s poll gap after `wait=0`);
  `run_forever()` polls `pick_pending()` every `0.25 s` while a season-pack `pick` warm awaits metadata; switching
  titles (`browse(..., key=...)`) or closing a sheet (`DELETE /api/entertainment/warm` from `closeSheet()`) cancels
  only that account's own sheet warm promptly. `SHEET_TTL` tightens from 180 s to 90 s.
- **Warm adoption P0-6 guards:** `_adopt_engine()` names a season-pack `pick` warm's episode file before `adopt_warm`
  if metadata arrived before `tend()`, preventing whole-pack enablement; `MediaIndexer.index_file()` refuses `.cs-warm`
  paths if `move_storage` is still in flight.

### Measured loopback swarm benchmark (libtorrent 2.0.11, `--network=none`, 128 MiB end-moov, 4 MiB pieces, 4×1 MiB/s + 12×8 KiB/s)

| Scenario | Pre-Slice-1 Baseline (`d54f3ab7`, 64 MiB warm) | Slice 1 (`#481`) + 64 MiB Warm | Slice 1 (`#481`) + Slice 4 (8 MiB Opening-Only) | Waste @ Ready |
|---|---:|---:|---:|---:|
| **0 s cold press** | 24.51 s (72 MiB, 4.50×) | 6.28 s avg (5.52 / 7.03 s) | **6.28 s avg** (5.52 / 7.03 s) | **1.00×** (16 MiB) |
| **5 s sheet dwell** | 16.43 s (44 MiB, 2.75×) | 2.09 s avg (2.81 / 1.36 s) | **0.93 s avg** (0.47 / 1.38 s) | **1.00×** (16 MiB) |
| **8 s sheet dwell** | 17.88 s (72 MiB, 4.50×) | 2.14 s avg (3.36 / 0.92 s) | **0.08 s avg** (0.15 / 0.00 s) | **1.00×** (16 MiB) |
| **12 s idle browse (no press)** | pulls up to 64 MiB + tail | 20–32 MiB pulled, still running (`stopped=False`) | **16.0 MiB cap**, 4/4 opening done, **`stopped=True`** | **1.00×** |

## Riptide Neon v2 Slice 2: warmup & pack-episode parity

Closes the three warmup/pack-episode bottlenecks identified in the Riptide Neon v2 plateau audit:

1. **Pack warm tail deadlines (`app/greedy.py`):** *(Reverted by the audit, 2026-12-09: pack warms pass `index=[]`
   again; see "Riptide Neon v2 audit fixes" below.)* `_pick_file()` and `_adopt_engine()` now pass `index=None` instead
   of `index=[]` to `opening.focus(...)`. Passing `index=[]` told `opening_engine/plan.py` that no tail index was
   needed, starving MP4 `moov` and MKV `Tags` during the entire sheet dwell. With `index=None`, pack episode warms
   prioritize the episode's last `TAIL_GUESS_PIECES` (2) pieces alongside its head pieces (matching films) while
   `lease.wanted` and `file_priorities` continue to keep all neighbor episodes at priority 0 (0 byte leaks).
2. **Capped-warm in-place adoption + speed carry-over (`opening_engine/engine.py`):**
   - When a warm hits its opening cap (`is_finished=True`) while live peers remain connected under
     `close_redundant_connections=False`, `adopt_warm()` now skips `_fresh()` (avoiding the handle re-add that dropped
     seeders) and lifts file + piece priorities synchronously in-place, followed by an immediate `_refresh()`.
   - A `WARM_RESUME_GRACE` (`2.5 s`) check in `_tick()` still falls back to `_fresh()` automatically if peers
     disconnect (`num_peers == 0`) or libtorrent transfers zero new payload bytes (`total_payload_download`) after
     uncapping (handling concurrent `remove()` `RuntimeError`, opening-gate `total_wanted_done` shrinks, `pause()`,
     `_swap()`, and `storage_moved_failed_alert` cleanly).
   - `_note_warm_rate()` records the warm's active download rate (and freezes/infers it when capped), carrying it across
     adoption via `WARM_SPEED_GRACE` (`4.0 s`) in `info()` only while live peers remain connected (`num_peers > 0`) and
     clearing immediately once real `download_rate` catches up, peers drop, or the grace expires — eliminating the false
     `dlspeed=0` → `24 MiB` opening-floor snap on already-warmed fast titles without masking slow or stalled swarms.
   - *Warm pre-probe note:* Triggering `Gate.warm()` during sheet dwell is intentionally not done: warm hashes are
     hidden from `EngineRouter._held`, `transcode._partial_raw` is a household-shared cache (probing a browsing-only
     warm would leak cross-account browsing presence under Rule 9), and cancelling a warm deletes its files.
3. **Learned `info_hash -> piece_length` LRU + giant-piece early race wake (`app/releases.py`, `app/race.py`, `app/watch.py`, `opening_engine/engine.py`):**
   - `opening_engine/engine.py:info()` exposes `"piece_size"` (`ti.piece_length()` once metadata arrives, else `0`).
   - `app/releases.py` maintains a strictly bounded in-memory LRU (`PIECE_CACHE_MAX = 512`, validated hex info hashes
     only, zero disk/DB writes) consulted by `estimated_piece_bytes()`, `_pack_tier()`, and `_pack_overhead_bytes()`.
     Populated only from real household downloads (never browsing-only warms).
   - *(Audit 2026-12-09: the wake now also needs a measured rate saying the first piece won't land by `LAZY_BYTES_AT`;
     see "Riptide Neon v2 audit fixes" below.)*
   - `app/race.py:_slow()` wakes race partners immediately (`why="giant piece"`) when metadata reveals a giant piece
     size with `head_bytes == 0` **and** a same-or-better quality tier partner in `race.chosen` has strictly smaller
     `estimated_piece_bytes` (standard `16 MiB` 4K movies never trigger early wake, and lower-tier partners never
     silently downgrade a healthy press), letting a 2–4 MiB same-tier partner beat a 16–32 MiB pack immediately instead
     of waiting `LAZY_BYTES_AT` / `LAZY_RATE_AT` (8–12 s).

## Riptide Neon v2 audit fixes (2026-12-09)

An independent audit of the Neon v2 merges (#497 46e69322, #498 44c56b46, #499 e6a7c036, #503 317bc8ed, CI #504
575118ae) raised six items. Each item was checked on the default branch (2be86241) with a test that was run on the base
first, and the reason it failed was read before any fix. Tests: `tests/test_riptide_neon_audit.py`, plus updates to
`tests/test_d36_neon_v2_slice2.py`, `tests/test_d36_neon_v2_slice3.py` and `tests/test_d23_server.py`.

**This change touches `opening_engine/engine.py`, so the engine image must be rebuilt and deployed and promise 1 re-run.**

| # | Item | Reproduced? | Fail-before reason (on base) | Fix |
|---|------|-------------|------------------------------|-----|
| 1 | A choked warm's old peak passes the fast tier | yes | `info()` reported the carried `warm_speed_grace` as `dlspeed` with nothing marking it as old. One 4 MiB/s reading at ≥ 2 peers gave the 3 MiB fast tier, and `partial.opening()` had no way to tell carried from current (`TypeError` on `carried`). | The engine row now carries `dlspeed_carried`. `partial.steady_speed` records the flag per reading. `partial.current_speed` (the upper median of non-carried readings) is the speed the fast tier judges. The carried speed still feeds the moderate tier (no `24 MiB` snap, which was the point of the carry). |
| 2 | Pack warms put the tail guess before the head | yes | `greedy` sent `index=None`, so `plan` put the 2 tail-guess pieces first. Slice 2 gave a reason (moov/Tags) but no measurement. | Head-first restored: pack warms pass `index=[]`. |
| 3 | `fast_start` releases segment 0 before the deferred sound check, which can restart the run under the same names | yes, library files only | `startup_ready()` returned True at 1 s listed for a library file whose sound check could still switch to the silent/other stage and rewrite `init.mp4`/`seg00000` in place. | `SoundCheck.can_switch()` and `Conversion.sound_may_restart`: while a restart is still possible, the fast-start release waits for `HLS_STARTUP_SECONDS` (the classic rule). Partial (downloading) files never restart (`elsewhere()` is False), so Get & play keeps its 1 s release. |
| 4 | `race._giant_piece_slow` fires before the age/sample guards | yes | `'giant piece'` came back at metadata time (1.2 s, one sample, no rate). | The rule now needs `_rate()` evidence (RATE_SPAN of samples) that the first piece won't land by `LAZY_BYTES_AT`. A healthy giant-piece copy is never abandoned. **Reverted in r3 (below):** the real re-measure showed the wait cost up to 2.7 s, so the rule fires at metadata time again. |
| 5 | `plan.FAST_NEED` copies `partial.FAST_MIN_START_BYTES` by hand | no bug (values equal today) | n/a, the pin passes on base | Pin test (`test_the_engines_opening_floors_are_the_apps`; also `DEFAULT_NEED == MIN_START_BYTES`). The engine image imports no app code, so a single shared source would need a shared module in both images. The pin is the cheaper guard. |
| 6 | `test_d23_server` lost its bound on the save path and `SEEN_ANSWER_WAIT` | test-only | The bounds pass on current code. Mutation proofs: a per-look qbit cap gave `5009 < 4000` (fails), and `SEEN_ANSWER_WAIT = 10` gave `10003 < 2500` (fails). | The bounds are restored in whole ms (no float wall-clock asserts, so the timing lint is happy). `QBIT_WAIT_SECONDS` is stretched to 2.5 s so that one shared cap and two separate caps differ by more than the slack. |

### Round 2 (the desk's review of #509, 2026-12-09)

A fresh review approved the change with fixes. Two findings risked the speed this change is meant to protect:

- **M1: item 1 marked healthy adopts "carried".** Real libtorrent check (now `test_a_healthy_capped_warm_adopted_in_place_passes_the_fast_tier_within_three_seconds`,
  on the Jetson): the seeder sent about 4 MiB/s right after an in-place adopt (+3.5 MiB of payload in 0.5 s). libtorrent's smoothed
  `download_rate` read only 0.59-0.74 MB/s and stayed below the warm's 1.16 MB/s peak for 1 s. Round 1 marked every one of those polls
  carried, so the fast tier had no reading to judge. On the round-1 engine the test fails for this reason. Fix: `carried` now
  needs evidence that the swarm isn't sending. Either every connected peer chokes us, or no payload
  (`total_payload_download`, which steps about every 0.5 s) has arrived `CARRY_PAYLOAD_PROOF` (1 s) after the adopt. The smoothed rate
  alone never sets it. The healthy case judges its reading at the first poll, and the choked test still sets carried. Limit: a
  peer that unchoked us but sends nothing passes the fast tier for at most the first second.
- **M2: item 3 held back every transcoded library film.** `sound_may_restart` now also needs the decoder to have rejected at least one
  of the track's packets. A restart needs 80 % (`SOUND_UNREADABLE_SHARE`) rejected at the 2 s check, and a first second without a
  single error can't reach that. So a healthy transcoded film keeps Slice 3's 1 s release (tested), and a film whose track is being
  rejected is still held. The B1 test's fake ffmpeg now writes its decode errors before segment 0, as ffmpeg does.
- **m1 (reverted in r3, below):** the giant-piece rule measures over its own `GIANT_RATE_SPAN` (3 s) instead of `RATE_SPAN` (5 s). A sluggish giant piece
  now wakes partners about 4 s after the press. 2 s of samples is still no evidence. (`_rate`'s span default is read at call time,
  because tests monkeypatch `RATE_SPAN`.)
- **m2 (not measured):** head-first order moves an end-of-file index (MP4 `moov` at the end; MKV `Cues`/`Tags`, which aren't
  needed to start) from the warm into the Play wait. We have no harness that times the Play wait of a pack with a trailing
  `moov` through the real probe, so neither order was measured. Round 1's head-first decision stands on the missing measurement
  for tail-first. If a trailing-`moov` pack episode shows a slower Play wait, measure both orders on it before changing back.
- **m3:** `opening()` now reads `dlspeed_carried` from the engine row (as it reads peers), and the callers pass no new argument. The
  tier test drives the flag through the row, so on the base it fails for the tier reason (`need_bytes` 3 MiB from a carried peak),
  not with a TypeError.
- **CI 4672 (r1 red, 7 tests):** the `readiness` fakes now accept `fast_speed`, and the `carried` fakes need no change because
  callers no longer pass it. `tests/test_d23_server.py` keeps `_timed` in seconds for `test_d23_review_server.py` and adds
  `_timed_ms` for the two restored bounds.
- **Full tier before push (r2, 4 failures):** two were ours. (a) The slice-2 `FakeHandle` had no `get_peer_info()`; it now
  returns `[]`. (b) The choked test failed because the seeder never really choked. Loopback peers sit in libtorrent's local
  peer class, which ignores unchoke slots, so the seeder unchoked the warm once the adopt made it interested, and about 500 KiB
  arrived. Not carried was the right answer. The test now clears `ignore_unchoke_slots` on the seeder's local class. Then the
  peer stays choked, yet exactly 160 KiB (5 allowed-fast pieces of 32 KiB) still arrives after the adopt. With the engine
  checking chokes only while no payload had moved, that trickle cleared `carried` (fails on that engine for this reason). The
  engine now checks chokes for the whole grace window, so a fully choked swarm stays carried whatever trickles in. The other
  two failures (`test_recommend.py::test_inflight_deleted_and_recreated_account_cannot_write`,
  `test_streaming_slice_c.py::test_r2_handover_toctou_...`) were FLAKY (passed alone) and belong to other teams.

Speed: none of the fixes add a wait on the Get & play path. Item 1 changes the tier only when the speed is carried (the
first polls after adopting a capped warm whose peers went quiet), and a real reading restores the fast tier on the next
poll. Item 3 does not apply to partial files. Item 4 delayed a wake that had no evidence; it was reverted in r3 (below), because
that delay cost up to 2.7 s in the real re-measure.

### Riptide Neon r3 (2026-12-09): after the real re-measure

Source: the #509 matched cold re-measure (`~/.local/state/clearstream/getplay-neon-v2-audit/REPORT.md`, 21 presses
against getplay-neon-v2-full) and the r2 review's follow-ups.

| # | Change | Why | Test (fails before) |
|---|---|---|---|
| 1 | **Item 4 / m1 reverted.** The giant-piece rule fires on its condition alone again (giant piece, empty head, a smaller same-or-better partner), at metadata time, with no rate wait. `GIANT_RATE_SPAN` and `_rate`'s span argument are gone. | In the real run the rule fired only on one 32 MiB pack (5444's 0d1e2f3a). The wait moved its wake from 0.0 s to 3.3-3.4 s on all 3 presses and cost +2.74, +0.39 and +0.35 s, and the partner won every time. Waking costs little and waiting never helped. No cheap guard was found that keeps the wake at 0.0 s: at metadata time nothing else is known about the copy. | `test_the_giant_piece_rule_fires_at_metadata_time_without_waiting_for_a_rate`; slice 2's `test_giant_piece_wakes_race_early_before_lazy_bytes_at` back to its pre-audit form |
| 2 | **Mixed swarm.** After an in-place adopt the engine reports the warm's peak as `dlspeed_carried` from the first poll until the payload counter's clusters after the adopt's burst give the swarm's own rate (r4, below), and always while every peer chokes us. A rate under `CARRY_SHARE` (0.5) of the peak stays carried; from `CARRY_MATCH` (0.8) of it the peak is reported as current; in between, that rate (r5: alone, no longer raised to libtorrent's; libtorrent's rate is kept between the counter's last spans for 10 s after the adopt). The formula is `opening_engine/carry.py` (no libtorrent). | Choked seeds plus one unchoked slow peer: not all choked, and payload arrives, so r2 never marked the peak carried; on the Jetson the swarm sent about 25 kB/s while `info()` reported the 1.16 MB/s peak as current. The app's fast tier latches on its first qualifying reading, so the first second must be carried too (review M1), and a short fall at 1 s only delays the fast tier rather than failing it (review M2). A proven swarm sending a third to two thirds of the peak must not report the peak as current (review follow-up 2). Bytes since the adopt, not per-peer rates: those are libtorrent's smoothed ones, the lag round-2 M1 was about. | `test_the_carry_formula_through_the_apps_fast_tier` (deterministic, every poll through `steady_speed`/`current_speed`/`start_bytes`: healthy fast within 3 s and stays fast; choked and mixed never fast), `test_a_swarm_under_twice_the_films_bitrate_never_reaches_the_fast_tier`, `test_a_swarm_sending_its_warm_peak_reaches_the_fast_tier_within_three_seconds_and_stays`, `test_a_healthy_swarm_on_a_film_near_its_peak_never_asks_for_the_slow_tier`, `test_a_fast_verdict_stands_until_the_swarm_really_slows` (bounds: r4 and r5, below), and r5's swept tests `test_no_swept_counter_shape_reads_fast_under_1_2x_the_films_bitrate`, `test_a_swarm_that_falls_loses_the_fast_tier_within_a_poll`, `test_a_healthy_swept_swarm_goes_fast_soon_and_stays`; real libtorrent: `test_a_mixed_swarm_of_choked_seeds_and_one_slow_peer_marks_its_carried_speed`, the choked test, and `test_a_healthy_capped_warm_adopted_in_place_passes_the_fast_tier_within_three_seconds` |
| 3 | **Sound hold.** `sound_may_restart` holds a library file's fast_start segment 0 from `SOUND_HOLD_ERRORS` (3) rejected packets of the track, not from one. | A TS rip cut mid-frame has one or two leading AC3/AAC packets rejected and then plays fine; with "any error" it lost Slice 3's 1 s release to a 2 s hold. Not a share of a second's packets (r3's first try, 80 %): a 0.9 s segment 0 of an 80-90 % bad track logs only 21-22 errors at the release, and ffmpeg prints "Last message repeated N times" only when a different line comes. A false hold costs at most 1 s. | `test_fast_start_holds_segment_0_while_a_library_files_sound_check_can_restart_the_run` (1 and 2 errors released; 3 held; 0.9 s with 21 errors held; one line plus "Last message repeated 5 times" held) |
| 4a | `partial.stream_option` and `watch` pass `carried=row_carried(torrent)` from the same row their `dlspeed` came from. | `opening()` read the flag from the router's cached listing, and the speed from the caller's listing. | `test_playnow_pack_opening`'s fake accepts `carried` |
| 4b | The slice-3 B1 test waits with `helpers.until` (deadline `PATIENT`). | It spun on `asyncio.sleep(0)`. | |
| 4c | The choked test compares each poll against that poll's own rate. | It compared against the rate at the end. | |

Speed: change 1 removes a 3.3 s wait. Change 2 applies only during the 4 s grace after an in-place adopt: a swarm that
has not yet proven its old peak loses only the fast 3 MiB tier, which it couldn't fill quickly anyway, and keeps the
peak for the moderate tier. Change 3 applies only to library films. `opening_engine/engine.py` changed (change 2): the desk rebuilds the engine image.

#### r3 review (the desk's review of #511, 2026-12-09)

- **M1: the mixed-swarm check missed the first second.** r3 judged the bytes only from `CARRY_PAYLOAD_PROOF` (1 s) on. Before
  that, a mixed swarm reported its peak with `dlspeed_carried` False. `start_bytes` sets `_fast_keys` on the first reading that
  qualifies, and `current_speed` takes the median of uncarried readings, so a poll about 0.3 s after the adopt already earned the
  fast tier. **Now the peak is carried from the first poll until the bytes prove it:** the payload since the adopt must be at
  least `CARRY_SHARE` (0.5) of the peak over `max(CARRY_PAYLOAD_PROOF, time since the adopt - CARRY_COUNTER_STEP)`.
  `CARRY_COUNTER_STEP` is 0.5 s, because `total_payload_download` steps about every 0.5 s. Every peer choking us still marks
  it, whatever trickles in. `now` is read under the same engine lock as the payload counter (nit).
- **M2: 0.5 × the peak by 1 s left no room for a healthy internet swarm.** In r3, falling short at 1 s marked the reading
  carried. Now falling short only delays the fast tier, poll by poll; the moderate tier still gets the peak. The window
  grows with the time since the adopt (minus one counter step), so a swarm that ramps up proves itself a poll or two later
  instead of failing a fixed 1 s test. The grace itself ends after `WARM_SPEED_GRACE` (4 s), or once libtorrent's own rate
  reaches the peak.
- **Test (review's requirement):** each real-libtorrent swarm test now runs every poll's reading through the app's judgement
  (`steady_speed` → `current_speed` → `start_bytes`, helper `_fast_tier` in `tests/test_riptide_neon_audit.py`), for a film
  the peak passes the fast tier by (peak = 3 × its byte rate, on 2 peers). Results: mixed (one 4 MiB/s seed choking, one
  20 KiB/s seed not) never passes, choked never passes, and healthy (4 MiB/s seed, adopted after a 3 s dwell) first passes
  within 1.5 s of the adopt and stays fast. Jetson, e8bd1493, `--repeat 3`: 3 rounds, 0 failed; healthy first passed at
  0 ms and 303 ms (the payload counter had already moved), and mixed stayed carried on every poll (it sent about 60 KiB
  in 2.7 s against a 1.15-1.22 MB/s peak).
- **Not measured: RTT and real-swarm ramp.** The tests run on loopback (no latency, no unchoke rounds, no TCP slow start
  across the internet, no move wait from `greedy.py`). The test containers (`scripts/ci/jetson-pytest.sh`, CI) run
  without `--cap-add NET_ADMIN`, so `tc netem` cannot add latency there. Requirement (b), "a healthy adopted warm still passes the fast tier within about 1.5 s", holds on loopback only;
  the post-deploy Get & play re-measure is the check on a real swarm. What to look for there: presses that adopt a capped warm
  in place and open on the moderate tier although their swarm was fast.
- **m1: sound hold.** `sound_may_restart` now holds segment 0 from `SOUND_HOLD_ERRORS` (3) rejected packets of the track,
  not 80 % of a second's packets. A segment 0 of 0.9 s of an 80-90 % bad AC3 track logs about 21-22 errors at the release,
  under r3's 23, and ffmpeg prints a run of identical lines' "Last message repeated N times" only when a different line
  comes, so the count at the release reads low. One or two rejected leading packets (a TS rip cut mid-frame) keep the 1 s
  release. A false hold costs at most 1 s. Test: same test as row 3 (2 errors released, 3 held, 0.9 s with 21 errors held,
  one line plus "Last message repeated 5 times" held); on r3's rule it fails at the 3-error case.
- **m2:** the round-1 item-4 rows above now say they were reverted in r3.

Second review (of e8bd1493), folded into the same PR:

- **Once proven, the swarm's own bytes, not the peak.** A mixed swarm whose slow peer sends about a third of the peak or
  more proves itself (with the allowed-fast pieces), and r3-review's engine then reported the peak itself, uncarried, so
  it sat in the app's 5 s steady window as a current speed: the stall shape. Now a proven reading is
  `min(peak, max(libtorrent's rate, payload since the adopt / time since it))`. The formula moved to
  `opening_engine/carry.py`, which has no libtorrent, so `test_the_carry_formula_through_the_apps_fast_tier` runs it
  everywhere: a fake swarm (counter steps of 0.5 s, a smoothed rate that climbs over 3 s, lead-ins of 0, 0.3 and 0.5 s)
  through `steady_speed`/`current_speed`/`start_bytes`. On the head's rule it fails for this reason (0.34 × peak reports
  the peak as current from 1.5 s).
- **"Stays fast once proven" really checks now.** The healthy swarm test's assertion was always true (`all()` over
  non-empty slices). It now takes the first fast poll's index and asserts every later poll is fast. Checked by breaking
  the formula (readings drop after 1.5 s): it fails.
- **Cost, stated (corrected by the third review, of 5f21fdba):** the number this bullet first gave was wrong. Dividing
  the bytes since the adopt by the whole time since it read a swarm sending exactly its old peak at 0.58-0.81 × peak,
  and those readings sat in the app's 5 s steady window. Reviewer's model (sends = peak, 0.3 s lead-in), time to the
  first fast reading, live / e8bd1493 / 5f21fdba: film at peak/3.0: 0 / 1.2 / 4.5 s; peak/2.6: 0 / 1.2 s / not within
  4.8 s; peak/3.0 with a 5 s catch-up of libtorrent's rate: 0 / 1.2 s / not within 4.8 s. Missing the fast tier is the
  8 MiB head instead of 3 MiB, about +4 s at 1.2 MB/s. The same low readings dragged `steady_speed` under the slow
  tier's 1.15× line on a film at peak/1.3, which then asked for 24 MiB from about 2.4 s.

Third review (of 5f21fdba), the last engine round for #511 (its formula and bounds are replaced by r4, below; kept as the record of what shipped in #511):

- **A proven reading uses the proof's window.** Once proven, the reading is
  `min(peak, max(libtorrent's rate, payload since the adopt / max(CARRY_PAYLOAD_PROOF, since - CARRY_COUNTER_STEP)))`,
  the same window the proof uses (`carry.window`): one counter step of slack for the lead-in and the 0.5 s steps of
  `total_payload_download`. In the test's model (16 polls 0.3 s apart): a swarm sending exactly its peak after a 0.3 s
  lead-in is first fast at 1.5 s on films at peak/3.0 and peak/2.6, with a 3 s or a 5 s catch-up; a healthy swarm
  (its peak or 4×) on a film at peak/1.3 never asks for the slow tier, at lead-ins of 0-0.5 s. All three checks fail
  on 5f21fdba's rule (first fast at 4.5 s or never; slow from 2.4 s).
- **Judged against the film's bitrate, not fractions of the peak.** A swarm delivering at or below 1× the film's
  bitrate would stall, so it must never qualify for fast. Pinned: up to 1.35× bitrate never fast (films at peak/3.0 and
  peak/2.6, lead-ins 0-0.5 s, catch-up 3 or 5 s, with 160 KiB of allowed-fast pieces; the last never-fast share in a
  sweep was 1.38× on /3.0 and 1.43× on /2.6). Between that and the fast tier's own 2.5×, the window can over-read for a
  poll or two early on (the allowed-fast pieces plus the slack: on /3.0, 0.5-0.66 × peak, which is 1.5-2× bitrate,
  reads fast at the 1.5 s poll, and 0.66 × peak from 1.5 to 3.6 s). At or above 2.5× (2.55× tested), fast is right.
- **Known flicker:** a swarm sending exactly its peak can alternate fast/moderate for a poll or two after its first
  fast reading (0.5 s lead-in on /3.0, 0.3-0.5 s on /2.6), because the counter steps every 0.5 s. The first fast
  reading is what the tests pin; a faster swarm (the usual case) stays fast.
- `WARM_SPEED_GRACE` lives in `carry.py`; the engine and the deterministic test take it from there.

Speed: no new wait on the path. The fast tier is the only thing delayed, and only after an in-place adopt of a capped warm
whose bytes have not yet proven its peak. `opening_engine/engine.py` changed again: the desk rebuilds the engine image.

### Riptide Neon r4 (2026-12-09): the #511 follow-up

The Riptide team, base `9fd22cef` (#511 integrated). Code: `opening_engine/carry.py` (`Ticks`, `reading`),
`opening_engine/engine.py` (`Entry.warm_ticks`, `_note_warm_ticks`, `info()`), `app/partial.py` (`FAST_KEEP_MARGIN`).
Tests: `tests/test_riptide_neon_audit.py`. ENGINE CHANGED.

**The desk's review of 2b7f4dbc (ship with follow-ups), as symptoms.**
- M1: at its 1.5 s poll the window divided about 1.5 s of bytes by about 1 s. With a 400 KiB first burst, films at
  /4-/6 read fast at 0.54-0.76× their bitrate, so a swarm that can't keep up could start on 3 MiB and stall. The
  tests swept only /3 and /2.6 with a 160 KiB burst.
- M2: with a 0.5 s lead-in, a swarm sending exactly its peak on /2.6 went fast at 1.5 s and then moderate on every
  later poll (about +4 s against live when the head is under 3 MiB at 1.5 s). The test ran only lead 0.3.
- Flicker: `start_bytes` dropped a fast verdict on any later reading under 2.5× (`_fast_keys` popped). The 30 s hold
  covers only playback-info's no-speed ask. The need went back to 8 MiB, the wait's percentage and time left jumped,
  and `race.py`'s shelf timing (it reads `need_bytes`) moved.

**Measured first (Jetson, real libtorrent, 4 swarms: 4 MiB/s on 64 KiB pieces, 1.2 MB/s on 64 KiB and 1 MiB pieces,
300 kB/s on 256 KiB; a 6 s trace of every counter move after an in-place adopt, uncommitted probe).**
- `total_payload_download` moves in clusters, one every 0.50 s (libtorrent's tick; gaps 0.41-0.51 s), each spread
  over 10-80 ms of updates.
- The first cluster lands at the adopt itself (0-0.02 s after it) and holds 0.26-1.0 MB. That is the burst: blocks
  already on their way. The next clusters came 0.41-0.46 s after the adopt, so the tick's phase is unrelated to it.
- The adopt's snapshot (`warm_resume_payload`) had no lag: it equals the counter just before the adopt in all 4.
- Loopback has no lead-in: bytes were moving at the first read. A real swarm's lead-in (RTT, an unchoke round) is
  not measured here; the model sweeps 0-0.5 s.
- libtorrent's smoothed rate took 3-5 s to reach the real one (0.41 → 1.03 MB/s over 5 s on the 64 KiB 1.2 MB/s swarm).

**Fix.**
- Engine (`carry.Ticks`): it notes each counter cluster when it sees the counter move, from its own tick (0.1 s while
  an opening is gated) and from `info()`. The rate is the bytes from the first sending cluster to the last one over the
  time between their starts. The adopt's burst cluster (first seen within `CARRY_BURST_WINDOW`, 0.25 s) and the first
  sending cluster's own bytes are left out, so neither the burst nor a lead-in counts.
- Engine (`carry.reading`): no rate yet, or every peer choking: the peak, carried. A rate under `CARRY_SHARE` (0.5)
  of the peak: the peak, carried (the mixed swarm). From `CARRY_MATCH` (0.8) of it: the peak itself, current, because a
  single 0.5 s span is noisy (on the Jetson's traces a swarm at 1.36× its peak read 0.83× at one poll) and reporting
  the raw rate would flip the fast tier. In between: that rate, current.
- App (`start_bytes`): a fast verdict stands while the judged speed keeps `FAST_KEEP_MARGIN` (2×) bitrate on 2 or more
  peers; it goes when the swarm really slows (under 2×), has too few peers, or has no current reading.
  `test_d36_neon_v2_slice1`'s tier table clears the hold between its independent asks.

**What the tests prove (a deterministic model, no libtorrent).** Clusters every 0.5 s from a phase of 0.05, 0.25 or
0.45 s after the adopt, each two updates 30 ms apart; the burst at the adopt; the engine noting at a 0.1 s tick and at
each app poll; app polls every 0.3 s (the reviewer's model) or 1.1 s (app.js's `PLAY_POLL_MS`) for 8 s; libtorrent's
rate catching up over 3 s or 5 s; every poll through `steady_speed`, `current_speed` and `start_bytes`.
- Never fast while delivering under 2× the film's bitrate (0.5×, 1× and 1.9× tested) on films at /2.6, /3, /4, /5 and
  /6, with bursts of 160 KiB, 400 KiB and 1 MiB, lead-ins of 0 and 0.5 s, either catch-up and either poll gap. The
  bound is 2×, not 2.5×: a rate of 0.8× the peak reports the peak, which is 1.25× the rate. 2.6× may be fast (each
  film).
- A swarm sending exactly its peak (lead-ins 0.3, 0.4 and 0.5 s, films /3.0 and /2.6, either catch-up, every phase) is
  fast by 1.5 s, and every later poll keeps the fast opening, through the grace's end and libtorrent's catch-up. A
  steady need means the wait's percentage and time left (head / need) don't jump.
- A swarm at 4× its peak is fast by 1.5 s (0.3 s polls) or by the 2.2 s poll (1.1 s polls), at lead-ins of 0-0.5 s,
  with or without a 400 KiB burst, and stays fast.
- Choked (allowed-fast pieces only) and mixed (20 KiB/s plus a 160 KiB-1 MiB burst) swarms are never fast, and are
  carried throughout the grace.
- On a film at peak/1.3, a swarm at its peak or 4× it never asks for the slow tier.
- Fail-before on 9fd22cef, each new test read for why: the mixed swarm's 1 MiB burst proved the peak and was reported
  as current; /2.6 at 0.5× bitrate with a 1 MiB burst read the peak and went fast; a 0.3 s lead-in on /3.0 (phase
  0.05) read 0.75× the peak and wasn't fast by 1.5 s; the /1.3 film went slow at 0.6 s; a 2.4× reading dropped the
  fast verdict.

**Not proven.** The model's numbers are only as good as its counter shape. Not covered: a poll inside a cluster's
10-80 ms reads that cluster one poll later, and a burst split across two clusters would leak its second part into the
rate (a safety risk: r5 below measured it reading fast at 0.3× bitrate and fixed it). The real lead-in of a remote swarm is not measured. A real swarm whose rate wobbles around 0.8× its peak can flip
between reporting the peak and its own rate; the app's 5 s upper median and the 2× hold absorb a single low reading.


### Riptide r5 (2026-12-09): four clusters, a hold that follows the swarm

The Riptide team, base `0565a7cc` (#514 live as `45931f32`). Code: `opening_engine/carry.py`, `opening_engine/engine.py`
(`info()`, `_note_warm_ticks`, `_tracking`, the loop's tick), `app/partial.py` (`current_speed`). Tests:
`tests/test_riptide_neon_audit.py`, `tests/test_d36_neon_v2_slice1.py`. Harness: the desk's
`~/.local/state/clearstream/team/riptide-514-sweeps/sweep_r5.py` (outside the repo; its README has the commands and
the full tables). **ENGINE CHANGED.**

**Symptoms** (desk sweep of #514, seed 11). The lowest true multiple of the film's bitrate that ever read fast was 1.7×
(basic), 1.2× (jitter), 1.0× (tick5), 0.3× (split) and 0.3× (remote). A 3 MiB fast start on a swarm under the film's
bitrate stalls right after the first picture. After a healthy start fell, Play was still ready on the fast need more
than 1.2 s after the fall in 190 of 6,000 presses (worst about 4.5 s), because the fast hold read the 5 s upper median.

**Fix.**
- `carry.Ticks.rate` needs four sending clusters (`CARRY_SPANS` + 1) after the adopt's burst. It is the minimum of the
  last three spans and the whole run, and 0 once the counter hasn't moved for `CARRY_STALL` (0.7 s). The newest
  cluster is left out while it is under `CARRY_YOUNG` (0.1 s) old, so a cluster still arriving never counts as two.
- Between `CARRY_SHARE` and `CARRY_MATCH` the reading is the counter's rate alone, no longer raised to libtorrent's.
- For `CARRY_TRACK` (10 s) after the adopt, `carry.after_grace` keeps libtorrent's lagging rate after the grace within
  the counter: no lower than the smaller of the last two spans and the whole run, no higher than the larger of the last
  two spans, and 0 once the counter stalls.
- The engine ticks at 0.1 s while any copy is gated or tracked, so libtorrent's 0.5 s clusters are seen whole. Before,
  an ungated 0.5 s tick could land inside a cluster and split it: a lump read fast at 1.12×.
- `partial.current_speed` (the fast tier and its 2× hold) is None while the newest reading is carried, and never above
  the newest reading. A swarm that falls, or a counter that stops, drops the fast tier on that poll.
- At the end of tracking the engine logs one line per adopt: `carry <hash8>: clusters 0.31:412 0.82:690 ...`
  (start s : cumulative KiB, first 24 clusters, then `+N`). It has no file names or titles. The desk's post-deploy
  re-press reads real remote clusters from it.

**v18 against v24.** v18 was this design with three sending clusters (`CARRY_SPANS` = 2). The r5 sweep added a remote
first wave counted over two libtorrent clusters (`remote2` in the desk harness, `remote` with a two-cluster wave in the
team's sweep). v18 read that wave as the swarm's rate. The lead chose v24: a stall after a 3 MiB start is worse than
half a second more before first fast, and d90 stays at about +1.1 s.

Desk harness, seed 11 (25,000 per steady model, 8,000 healthy, 6,000 collapse). v18 is the same tree run with
`--spans 2`, and it reproduces v18's own floors.

| | v24 (this PR) | v18 | #514 (live before) |
|---|---|---|---|
| lowest fast multiple: basic / jitter / tick5 / split / remote | 2.0 / 2.0 / 1.8 / 2.0 / 2.0× | 2.0 / 1.9 / 1.4 / 1.3 / 1.8× | 1.7 / 1.2 / 1.0 / 0.3 / 0.3× |
| `remote2`: lowest fast multiple, fast under 1.2× | 1.8×, 0 of 7,318 | 0.3×, 540 of 7,318 | not run |
| team sweep (5 models × 240): fast under 1.2× | 0 of 1,200 | 20 (remote, 0.22-0.98×) | 162 on 66b6ad3b (lump 54, split 12, remote 96) |
| healthy at the peak, gated tick: first fast median | 2.70 s | 2.23 s | |
| healthy, ready against v18: d50 / d90 / max | +0 / +1.1 / +1.1 s (peak); 2×, 3×, 4× d90 +1.1 s | — | |
| healthy at the peak: flips after fast | 0 | 0 | |
| collapse: fast-ready after the fall, median / max, over 1.2 s | 0.24 / 1.335 s, 1 | 0.25 / 1.335 s | 0.39 / 4.5 s, 190 |

**The 0.9× peak tails are correct.** At 0.9× the peak, 36 of 1,025 gated presses are never fast (v18: 6), and the
worst is ready 5.5 s later than v18. They are films /2.5-/2.8, where 0.9× the peak is 2.25-2.5× the bitrate. The fast
tier asks for 2.5× (`FAST_SPEED_MARGIN`), so these swarms are at or under the rule's line: moderate, or a late fast, is the
right answer. v18 read them fast early because the third span was still inflated by the burst's tail.

**Team sweep** (`tests/test_riptide_neon_audit.py`, models basic, lump, split, remote and jitter, randomized phase,
gaps 0.41-0.51 s, bursts 0-1 MiB, lead-ins 0-1 s, 60/40 cluster spread over 10-80 ms, catch-up 3 or 5 s, polls every
0.3 or 1.1 s).
- 0 of 1,200 presses at 0.2-1.2× bitrate read fast.
- Falls from 4-6× to 0 or 0.6× at 1.5-7 s: no fast poll later than 1.4 s after the fall in 400 runs.
- Healthy presses (1, 2 or 4× the peak, films /3): fast within 4.2 s of the lead-in and stay fast. Medians and p90s are
  1.7/2.2 s at 0.3 s polls and 2.1/2.7 s at 1.1 s polls.
- The peak test's bound moves from 1.5 s to 2.7 s (measured worst). The real-libtorrent healthy test's bound moves to
  2,700 ms. Both are renamed `..._within_three_seconds...`.
- `test_d36_neon_v2_slice1`'s moderate tier is now asked at 1.8× (450 kB/s), under the 2× hold, instead of clearing
  `_fast_keys` before a 2.0× ask: the fast verdict above it ends there, as it would in a real press.

**Engine CPU of the 0.1 s tick.** Measured on the Jetson with real libtorrent, 6 warms and 2 presses: `_tick` takes
2.53-2.55% of one core at 0.1 s against 0.63-0.73% at 0.5 s (2.66 ms per tick). That is about +1.9% of a core, and
only for 10 s after an adopt, or while a gate is engaged. Not material, so it is not limited further.

**Fail-before on 66b6ad3b** (with a shim: `CARRY_TRACK` 99 and an identity `after_grace`), each read for why:
- The floor sweep fails: a lump case at 0.42× bitrate on a /3 film reads fast.
- The fall test keeps fast 3.4 s after the fall.
- The healthy sweep fails on a lump case whose first fast came at 3.38 s.
- The hold test: the 5 s median stays at 950,000 after a 0 reading.
- The cluster log line: `Ticks.line` is missing.

**Not proven.**
- A remote swarm's real clusters. The models are synthetic; the desk's post-deploy re-press logs real ones (above).
- After `CARRY_TRACK`, libtorrent's raw rate is reported again. By then it has caught up (3-5 s) in every model, but
  it is not clamped.
- The split burst is no longer open: `split` and both remote models are swept, with 0 fast cases under 1.2×. The
  ungated `tick5` alias no longer applies to a tracked adopt, because the engine ticks at 0.1 s for its first 10 s.


## Day 37: an empty leftover folder never refuses a press

The 409 team, 2026-12-09, base `76684caa` (#509). Code: `app/routers/torrents.py` (`_names_land`, the new `_vacant`).
Tests: `tests/test_d37_empty_leftover.py`, `tests/test_d37_empty_leftover_warm.py` (round 2). Evidence: `~/.local/state/clearstream/getplay-neon-v2-audit/` (job 15).

**Symptom.** In the #509 COLD re-measure, job 15 (pack series 3461 S1E5, 08:44:54Z) had its top 1080p copy `c8c7e022`
refused by `/from-result` with 409 "Files with these names are already in the downloads folder". The steps line shows
`link`, `warm` and `listed` only, so the refusal came from the magnet name check (`_add_magnet` →
`_magnet_lands_on_existing` → `_names_land`). Play fell back to a 720p copy, and a race partner won at 29.9 s. The
baseline pressed the same title in 6.1 s.

**What was in the way** (read-only: names hidden, counts, sizes and owners only). An **empty folder** sat at the copy's
name: 0 files, 0 subfolders, owner uid 1000 (the containers' user), mtime 2026-12-08 23:28:07Z. That is 41 s after the
baseline's last add of the same copy (job 29, 23:27:26Z). No other info hash in the submissions audit names it. The
downloads folder held 5 such empty top-level folders:
- one from 11-09, with no audit claim;
- one from 12-06 18:57, from a family member's own download;
- the baseline's;
- two made during the audit itself (08:34:52Z, movie copy `579dda87`; 08:41:06Z, episode copy `0e593363`).

**Why folders are left empty.** The downloads disk is NTFS mounted through FUSE (ntfs-3g, `fuseblk`). When a file is
deleted while still open (Play's partial-file reader, the encoder), FUSE renames it to `.fuse_hidden<hex>` in the same
folder and removes it once the last reader closes it. libtorrent's delete-with-files removes the torrent's files and
then its folders. The folder still holds the hidden file at that moment, so the delete fails its last step. Each of the
two audit leftovers matches an engine line `torrent_delete_failed_alert error="Directory not empty"` (08:34:37.692 and
08:41:06.044). The 0e593363 folder's mtime (08:41:06.301) is the moment the reader let go: the same millisecond as the
app's partial-gate `FileNotFoundError` on that file. The folder is then empty, and nothing removes it.

**Second case (job 22, 09:04:31Z).** Episode-next 4947 S3E10's rank-0 copy `0e593363` was refused the same way. Its
race partner add of the same copy failed too (`race partner not added`, reason `HTTPException`), so the race ran with 2
copies, and the fallback was ready at 91.9 s. Its folder is the 08:41:06Z leftover from job 11's teardown: 0 files.

**Which removals leave a folder.** Removing a torrent never left any of its files on disk; only its emptied folder
stayed. Any delete with files can leave one: Play's cancel or Back, the race's loser removal, a Downloads delete, the
probe's teardown (which goes through the same cancel API), and the engine's or qBittorrent's own removal. It happens
when a file of the torrent is still open at that moment. The cause is the filesystem, not one code path, so the fix
sits at the add, where every path meets.

**Who can hit it.** Anyone. Every Back or cancel during playback deletes a file that is still being read, and race
losers are removed the same way. One of the leftovers came from a family member's download. A later press of the same
copy (or any copy whose magnet `dn` is that name) was refused and fell to a worse copy. Ready-ahead and Follow skipped
the copy silently. A re-press right after Back is refused too, as long as the `.fuse_hidden` file is still open. The
persisted app logs (12-04 to 12-09) show one refused Play add: this one.

**Fix.** `_names_land` no longer counts a name whose path is a real folder holding, at any depth, only folders and
FUSE's hidden copies of deleted files (`_vacant`). qBittorrent writing into such a folder can take nothing as a
torrent's own, which is the harm the day-18/28 rule exists to stop. Everything else still refuses:
- a file anywhere in the tree;
- any symlink, including a dangling one or a symlinked folder inside;
- a folder that is itself a symlink;
- a dot-file whose name isn't `.fuse_hidden<hex>`, or a `.fuse_hidden` name that is not a regular file;
- a tree it can't read, or one with more than `VACANT_WALK` (1,000) entries.

An empty folder is passed over only after qBittorrent's list is read and names no other download there
(`_names_taken`, round 2): a download whose files aren't written yet, or were all deleted, still owns its folder. Not
knowing the list counts the folder as taken. Nothing is deleted. The press heals itself whoever left the folder. The
same check covers every member add path: a pasted magnet or a press (`_magnet_lands_on_existing`), an upload
(`_lands_on_existing`) and the qBittorrent warm's move (`greedy._taken`). `_names_land` on its own never exempts a
folder. The engine's adopt and the `.torrent` file-by-file check (`_files_hit`) already looked at files only. A press
that passes one logs `taken-name check: an empty leftover folder is not in the way` once (no name).

**Round 2 (the desk's security review of r1).** r1 put the exemption in `_names_land`, but only the magnet path also
read qBittorrent's list, so the docs' "another listed download still refuses" held for magnets only. The desk's probe:
an admin's pack listed in qBittorrent, its episode files gone, a member's `.torrent` of that name answered 201 and
reached qBittorrent (base: 409), the PT-1/PT-60 shape. Now the upload and the warm move read the list too, which also
closes the base's older gap of an upload named like a listed download that has no folder yet. A torrent naming a
`.fuse_hidden<hex>` element is refused (a file it wrote would make its folder read as empty); only a regular file of
that name counts as FUSE's copy (a fifo or socket refuses). `_vacant` stops reading after 1,000 entries without listing
a whole folder first, and a dangling symlink at the top name counts as something there (`lexists`). Every new r2 test
fails on r1 with 201 (or the warm's `setLocation`), except the fifo/socket guards, which r1 already refused.
The race's partner add goes through the same check, so it heals too. Its `race partner not added` line now also
carries `status` and `taken_name`, which says whether a 409 was a taken-name refusal.

**Fail-before (read).** On `76684caa`, 3 tests fail with the production text. The member gets "…Only an administrator
can add a torrent over them." The administrator gets "…paste its magnet link or upload its .torrent file". Both are the
409 over an empty folder, and over one holding only empty subfolders and a `.fuse_hidden` file. The `VACANT_WALK` test
fails with `AttributeError`. The 9 guard tests pass on the base and with the fix.

Three older security tests used an empty folder to stand in for "a folder already there" while they tested name
matching: PT-60's "+" read as a space (`test_d18_security`), PT-62's control character written as "_" and the
too-long name (`test_d19_security`), and the 200-character cut name (`test_d32_cycle32_pentest`). Each folder now holds
a file, so they keep testing the name rule against real data, which is the harm the rule prevents.

**Not done in #510.**
- The engine's rmdir-only retry: done next, in "Day 37: the engine clears the folders its deletes leave" below.
- The 5 empty folders on production stay. With this change they are harmless, and production is read-only for teams.

## Day 37: the engine clears the folders its deletes leave

The 409 team, 2026-12-09, base `ef36dd93` (#510 integrated). **opening_engine changes: the engine image needs a
rebuild.** Code: `opening_engine/leftover.py` (new), `opening_engine/engine.py` (`_note_folder`, `_live_folder`,
`_sweep_leftovers`, the delete alerts in `_alert`), `app/routers/torrents.py` (the r2 review follow-ups below). Tests:
`tests/test_d37_leftover_engine.py` (pure parts, plus two real-libtorrent swarm tests), `tests/test_d37_followups.py`.

**What it does.** #510 made an emptied folder never refuse a press. This removes such folders, so they stop piling up:
1. Each engine delete with files (`remove`, the start-up removal of a parked copy and of a last run's warm) first notes
   the copy's own top folder: `save_path/<first element of its files' paths>`, only when its files sit in a folder and
   only inside the downloads folder (`leftover.folder_of`). A single-file copy has no folder and notes nothing.
2. libtorrent answers. `torrent_deleted_alert` forgets the note. `torrent_delete_failed_alert` ("Directory not empty")
   moves the folder to a waiting list. The alert names the copy by its best hash, which the engine's key is (a hybrid
   torrent's truncated v2), or by its v1 (round 2: v1 only missed hybrids). A note that gets neither answer is forgotten after 10 minutes.
3. Every `RETRY_EVERY` (30 s) the tick looks at each waiting folder (`leftover.look`): it must be a real folder (not a
   symlink) whose tree, at most 1,000 entries, holds only real folders and regular `.fuse_hidden<hex>` files.
   - Only folders (**empty**; a folder named like `.fuse_hidden<hex>` is a folder too): removed with `os.rmdir`,
     deepest first (`leftover.clear`). Nothing else is ever called, so a file that appears between the look and the
     rmdir makes rmdir fail, and the file stays. Every rmdir goes through open folder descriptors (`os.fwalk`), and
     the top folder is opened with `O_NOFOLLOW` and must have the device and inode the look saw (round 2). Its parent
     is reached from the downloads folder one element at a time, each opened `O_NOFOLLOW` (round 3), so no folder on
     the way, the top or any parent, is followed if it was swapped for a symlink, and nothing outside the downloads
     folder is reached. (The downloads folder itself is opened as configured.)
   - Also a regular `.fuse_hidden` file (**waiting**): a reader still holds a deleted file. Looked at again later.
   - Anything else (a file, a symlink, a fifo or socket, more than 1,000 entries, a tree it can't read): **left** as
     it is and forgotten.
   - **Busy**, treated as waiting, asked under the engine's lock (the one its adds and, since round 3, its warm
     adoptions take) right before the rmdirs: the same copy added again since its delete (a magnet re-press too),
     another engine copy whose files go in that folder or are moving to or from it (libtorrent's save path, the
     recorded one, an adoption's destination, a fresh re-add's), or an engine magnet still without metadata whose name
     is the folder's, or that has no name yet.
     qBittorrent's copies are not looked at: a qBittorrent copy of the same name would have to start writing in the
     instant between the check and the rmdir, and then libtorrent makes the folder again.
   - Still waiting after `GIVE_UP` (6 h, longer than a film watched to the end): left and forgotten.
4. The log has one line per outcome: `delete <key8>: its emptied folder removed|kept|left|gave up`, and one when a
   delete fails: `delete <key8>: its folder is still in use; removed once it is empty`. No names.

**Why this is safe.** It removes only a folder the engine itself just tried to delete, after libtorrent said that
delete failed, and only with `rmdir`, which cannot remove data. The rules are the same as the app's `_vacant`.

**What it does not cover.**
- **The 5 empty folders already on production.** The engine never tried to delete them in this run, so it never notes
  them and leaves them. Since #510 they are harmless. Nobody removes them by hand. The owner may remove them if
  wanted: each is an empty folder.
- **qBittorrent's own deletes** (a Downloads delete of a qBittorrent copy). Only the engine's deletes are noted.
- **A restart.** The waiting list is in memory only, so a folder still waiting at a restart stays.
- The `.cs-warm/<slot>/` folder of a removed warm stays, as before. Only the copy's own folder inside it is removed.

**Fail-before (read).** On `ef36dd93` the pure tests fail with `AttributeError: 'NoneType' object has no attribute
...`, because there is no `opening_engine.leftover`. The real-engine test waits for the failed delete to be noted and
times out ("the failed delete noted as waiting (before day 37: never)"). The swarm tests need libtorrent, so they run
on the Jetson and in CI, not on a machine without it.

**Round 2 (the desk's security review of #512 r1, FIX FIRST).** The clean-up was judged data-safe; the MAJOR was in
follow-up (a), below, now reverted. The minors:
1. A symlink swap between the walk and the rmdirs made r1's `rmdir("Pack/Season 01/Subs")` follow it (the desk's probe
   removed an empty folder outside the copy). Now `clear` works through folder descriptors, as in step 3.
2. The busy check read the engine's copies once, outside the lock adds take, and never saw a magnet re-press. Now it
   runs under that lock right before the rmdirs, and the same key added again is busy.
3. The alert was keyed by v1 only; a hybrid torrent's engine key is its truncated v2. Now either matches.
Nits: an empty folder named like `.fuse_hidden<hex>` is removed (r1's doc said "left"), and a sweep no longer drops a
newer failed delete's record of the same folder. Fail-before on `76916bf2`: the Major's press answers 201 and the warm
adoption sends `setLocation`; a probe calling r1's `clear` with the swap removes `outside/Season 01/Subs`; the other
new tests fail on r1's older signatures (`clear` without the folder's identity, one key per alert, `busy(folder)`).

**Engine warm rows in the merged list (the desk's question).** An engine warm's row carries libtorrent's own
`save_path`, which reads `.cs-warm/<slot>` until libtorrent's move is done, and the engine's state map never says
`moving`. So r1's skip would have missed an engine warm mid-move too. r2 reverted (a), so every row in the merged list
counts, whichever engine holds it. That was not every warm: a qBittorrent warm is tagged `cs-warm` and left out of
the list (`hidden_tag`), and the engine leaves warms out of `info`. Round 3 below counts those too.

### The #510 round-2 review follow-ups (same PR)

- **Minor 1: another account's warm takes a name: kept (r1's change reverted).** `_taken_by_others` counts every
  listed download's name in the save path. r2 said this included another account's greedy warm in `.cs-warm/<slot>/`;
  it did only for an untagged row, as r2's tests used. A real warm is tagged and in no list, so round 3 counts warms
  separately (below). With that, a press
  of a same-named copy with a different hash can drop its own warm and get a 409. r1 skipped a warm "at rest" there.
  The desk's review found that unsafe: once an adoption passes its check and sends `setLocation`, the row still reads
  at rest until qBittorrent starts the move (and the list is cached for 1 s). Two same-named adoptions, or a press
  and an adoption, then both land in one folder, and qBittorrent takes same-named files as its own, so a later delete
  with files removes the other copy's data (day 28). The rare 409 is the safe side, so every listed name counts again.
  Tests: a press named like such a warm, and a second same-named warm's adoption, are both refused (round 3: with
  tagged rows).
- **Minor 2: `guard_metadata` and `.fuse_hidden`.** The docs said a member magnet's named files are checked for FUSE
  look-alikes, but the guard ran only `shares_files`. Now a member magnet whose metadata names a `.fuse_hidden<hex>`
  element (look-alikes included) is removed with its files kept, like any other refused copy. Fail-before: kept.
- **Nits: nested look-alikes and v2-only trees.** Every path element now goes through `_fuse_like`, which tests each
  way libtorrent may write it (`_variants`: control characters as `_`, dropped format characters). Before, only
  top-level names did. A v2-only file tree's elements are read at every depth (`_elements`), not only its top-level
  names. More than 10,000 elements refuses. Fail-before: 201 for both.
- **Pre-existing: a source's `.torrent` and qBittorrent's list.** `_files_hit` compares a provider `.torrent` file by
  file against the disk only. A `.torrent` named like a listed download with no files yet was added beside it. The
  press now also reads qBittorrent's list (`_taken_by_others`) and refuses such a name with 409, for an administrator
  and a member alike. Fail-before: 201.

### Round 3 (the desk's review of #512 r2, SHIP WITH FOLLOW-UPS; merged up to `9fd22cef`, #511 integrated)

**opening_engine changes: the engine image needs a rebuild.** Code: `app/greedy.py` (`warm_rows`, `_own_name`, the
engine adoption's `_taken`), `app/routers/torrents.py` (`_taken_by_others`), `app/engine.py`
(`DeadlineEngine.warm_names`), `opening_engine/engine.py` (`warm_names`, `adopt_warm`, `_live_folder`),
`opening_engine/api.py` (the warm endpoint's `names`), `opening_engine/leftover.py` (`_open_parent`, `clear`'s root).
Tests: `tests/test_d37_round3.py` (new), plus round 3 tests in `tests/test_d37_followups.py`,
`tests/test_d37_empty_leftover_warm.py` and `tests/test_d37_leftover_engine.py`.

**MUST: every warm takes its name.** (Round 4 narrowed this: a warm at rest counts for no one again, and the engine's
`names` is gone. See round 4 below.) r2 counted the rows of the merged list, and no warm is in it: qBittorrent's are
tagged `cs-warm` and `torrents()` leaves them out (`hidden_tag`), and the engine leaves its warms out of `info`. The
engine's adoption also never asked the app's check; the engine's own check (`lexists` per file) sees only files
already written. So a press of another copy of the same name, or another adoption, could land in the folder a warm
was moving into, and a later delete with files takes the other copy's data (day 28). Now:
- `_taken_by_others`, which every member add path asks (a magnet, an upload, a source's `.torrent`) and `greedy._taken`
  asks for both adoptions, also counts `greedy.warm_rows`: every qBittorrent row tagged `cs-warm`, wherever it is (at
  rest in `.cs-warm/<n>/`, moving, or moved but not yet untagged), and every engine warm and every copy adopted from
  one (`Engine.warm_names`). A warm in `.cs-warm/<n>/` counts under the name its move takes there, not as `.cs-warm`.
  The copy's own hashes are never counted (a hybrid's v1 and its engine key both).
- `tagged()` and `torrents()` share one cached read of qBittorrent's list, so a qBittorrent warm is in one or the
  other at any moment: tagged until its move is done and its limits set, listed from its untag on.
- The engine's adoption (`_adopt_engine`) now asks `greedy._taken`, as qBittorrent's does, before `adopt_warm`. A warm
  without metadata yet is checked by its own name (a magnet's `dn`; `_own_name`), in both adoptions.
- The engine's `adopt_warm` also refuses (409) a move when another engine copy (a warm, moving or not, or a listed
  copy) has the same top name; its files may not be written yet.
- `Engine.warm_names` reaches the app as `names` in the warm endpoint's answer (v1-additive; docs/OPENING-ENGINE.md).
  The app asks it on each check whenever the engine is configured, whatever the router last read of its health, so
  warms from before an app restart count until their lease ends.

**What it does not cover.** An engine that doesn't answer within `HEALTH_WAIT` (2 s), or one from before round 3,
adds no warms to the check (logged at info: `taken-name check: the opening engine's warms not read`). Its warms are
then not counted; a hung engine costs that check up to 2 s once, and its client's breaker answers at once after. A
listed download added in the last second (the list is read once a second) is not seen; that is older than this PR.
An administrator's magnet without a `dn` is not name-checked before its add (unchanged; a member's is guarded once
its metadata names its files).

**Privacy.** A member's press now answers 409 when another account's warm (in no list) holds a copy of the same name.
That says a copy of that name is being fetched ahead, the same as a 409 over another account's listed download
already says, and never which account or which copy. The engine's `names` is the app's alone (the engine's token);
no answer to anyone carries it.

**Minor 1: a symlinked parent.** r2 opened the top folder's parent by path, following symlinks: `.cs-warm/1` moved
outside the downloads folder (the same `Pack` inside, so its device and inode still matched) and replaced by a
symlink made r2 empty and remove that tree outside. Now `clear` takes the downloads folder as `root` and reaches the
parent from it element by element with `O_NOFOLLOW`; a path not strictly inside `root`, or with `..`, is refused.

**Minor 2: busy covers a move.** libtorrent's save path reads `.cs-warm/<n>` until an adoption's move ends, so r2's
`_live_folder` saw the folder the warm moves into as free. Now it checks every folder the copy is in or moving between
(libtorrent's save path, the recorded one, `adopted_to`, a fresh re-add's). `adopt_warm` now takes `engine.lock` before
the entry's lock, the lock the sweep asks `busy` and runs the rmdirs under, so a sweep never runs in the middle of an
adoption. A test asserts the wiring: `_sweep_leftovers` passes `_live_folder` and a hold that takes `engine.lock`, and
`adopt_warm` holds `engine.lock` when it takes the entry's.

**Docs.** The two overclaims are fixed: r2's "every listed name counts" (true only of listed rows, and no warm is
listed) and "never through a path" (r2's parent was opened by path). Each now says what the code does.

**CI-4684, the warm-dir flake: test timing, fixed in the test.**
`test_opening_engine_warm::test_a_warm_is_never_a_completion_and_the_next_engine_start_removes_it_with_its_files`
failed once: the warm's folder was missing just after "the opening pieces arrived". The wait was
`all(p[i] for i in (0, 1, 30, 31))` on libtorrent's piece states, where 1 means "requested" and only 2 means
"have" (written and hash-checked). So the wait could return with nothing written yet, before libtorrent created the
folder at its first write. Evidence:
- A probe of the old wait on the Jetson at 16 KiB/s returned with the states `[1, 1, 1, 1]`, and at 2 KiB/s with `[2, 2, 1, 1]`: the wait returns while pieces are
  only requested. The folder was already there in those probes; the failure is the run where it returns before the
  first write, when libtorrent has not created the folder yet.
- Nothing else can remove the folder in that test. #510 changed `app/` only, and this test runs the engine alone.
  #512's sweep acts only on a folder noted at one of the engine's own failed deletes, and this test deletes nothing
  before the assert. The warm's lease is `until=1e12`, so `_expire_warms` can't end it.
- Not a worker killed for memory: an OOM-killed xdist worker shows as a crashed node ("node down", the test
  rerun elsewhere or reported as a crash), not as this assertion; the desk read CI 4684's log and it has no
  worker-crash, `Killed` or signal 9 line. Memory pressure that slows the disk can widen the
  window between "requested" and the first write, but the window itself is in the test's wait: the probes above
  reproduce the early return in a small targeted Jetson run (a few tests, not the 6-worker full suite), by throttled
  rates alone.
The fix waits for state 2 on those pieces, then for the folder (10 s), before the asserts. No KNOWN-FLAKES row.

**Known follow-up (minor 3, not in this PR).** The sweep runs `os.fwalk` and the rmdirs under the engine's RLock. On
ntfs-3g a stalled disk would then hold up adds and adoptions for as long as that walk takes (at most 1,000 entries). A
later change could look and walk outside the lock and keep only a final identity check and the rmdirs under it.

**Fail-before (read).** Each new test run on r2 (31641dd1) fails for the reason it guards:
- the engine adoption tests (test_d37_round3.py): the adoption was made over the other copy's name;
- the press's check test: `_taken_by_others` answered an empty set (no warm counted);
- the tagged-row presses (test_d37_followups.py): 201, not 409;
- the tagged-row adoptions (test_d37_empty_leftover_warm.py): `setLocation` was sent onto the other warm's name;
- the parent-swap test: r2 followed the symlinked parent and removed the empty tree outside the downloads folder;
- the root-bounds test: r2's `clear` has no `root`;
- the mid-move busy and lock-wiring tests (libtorrent, run on the Jetson against r2): "adopted: moving to the
  downloads folder" (r2's `_live_folder` ignores `adopted_to`), and "the engine's lock is held when the entry's is
  taken" `[0] == [1]` (r2's `adopt_warm` takes only the entry's lock).
The guard test (an engine warm with no other copy of its name is still adopted) passes on r2 and here.

### Round 4 (the desk's security review of #512 r3: no P1, one Major; merged up to `45931f32`)

**opening_engine changes: the engine image needs a rebuild** (`adopt_warm`'s name check, and the warm endpoint loses
round 3's unreleased `names`). Code: `app/routers/torrents.py` (`placing`, `placed`, `unplaced`, `_recently_placed`,
`_listed_names`, `_taken_by_others`, the four add paths, and `unplaced` after each removal; the same one line in
`app/race.py`, `app/follow.py`, `app/readyahead.py` and `app/watch.py`), `app/greedy.py` (`warm_rows`, both
adoptions, `_engine`), `app/qbit.py`
(`forget_reads`), `app/privacy_manifest.py`, `opening_engine/engine.py` (`_name_held`; `warm_names` removed). Reverted
to r2: `app/engine.py`, `opening_engine/api.py`, `tests/engine_double.py`. Tests: `tests/test_d37_r4_placement.py`
and `tests/test_d37_r4_engine.py` (new; they replace `tests/test_d37_round3.py`), plus round 4 changes in
`tests/test_d37_followups.py`, `tests/test_d37_empty_leftover_warm.py`, `tests/test_d28_taken_name.py`,
`tests/test_pentest_downloads.py` and `tests/test_opening_engine_warm.py`.

**Major 1: a warm at rest no longer counts.** Round 3 counted every warm, at rest in its own `.cs-warm/<n>` folder
too. A warm starts when a member opens a sheet or Play looks up copies, before any press. So a member's press of a
same-named copy answered 409 over another account's warm, which told them what that account had just browsed
(SECURITY.md rule 10). A member's own warm of another copy also refused their own press. r3's text called this the
same channel as a 409 over a listed download; it was not, because a listed download is always someone's press. Now
the check (`_taken_by_others`, which every add path and both adoptions ask) counts only:
- copies qBittorrent's list shows, the engine's listed copies merged in (unchanged);
- a qBittorrent warm's row moving into the save path, or moved there but still tagged (`greedy.warm_rows`): only an
  adoption, a press, moves a warm;
- copies placed in the last moments that no list shows yet (`placed`, below).
A warm at rest, qBittorrent's or the engine's, counts for no one. The engine's adopt refusal (`Engine._name_held`)
likewise counts only a copy listed in that save path or being adopted into it.

**One placement at a time: what replaces counting warms at rest.** Round 3 counted warms at rest to stop two copies of
one name being placed in one folder: a press landing where a warm's adoption was about to move, or two adoptions
landing in each other's folder. Now each placement takes one app-wide lock (`torrents.placing`) from its name check
through its add or move:
- a member's magnet (`add_magnet`), an upload (`add_torrent_file`), a result's magnet (`_add_magnet`) and a result's
  `.torrent` (`_add_result`);
- qBittorrent's adoption (`greedy._adopt`: the check, then `setLocation`);
- the engine's adoption (`greedy._adopt_engine`: the check, then `adopt_warm`).
Inside the lock the lists are read afresh (`forget_reads` on qBittorrent's client and the engine's), never the 1 s
shared read from before another placement. Before letting go, a placement records its hash and top names (`placed`):
the names a list will show it under, as a listed copy counts. For a `.torrent` that is its `name` (and `name.utf-8`,
`_listed_names`), never each file's first folder: a first cut recorded those, and a pack holding `E01.mkv` refused the
next pack uploaded with an `E01.mkv` of its own (`test_d19_security.py` PT-62 caught it).
The record exists because the lists lag: qBittorrent lists a magnet a moment after it accepts it, and a warm's
`setLocation` doesn't show until its move starts. A record goes when a list shows its hash, when any of
Clearstream's own removals takes the copy (`unplaced` after every `qbit.delete`: Downloads' Remove, Play's cancel, a
race's losers, the metadata guard, follows, ready-ahead, the keep's clean-up), or after `PLACED_HOLD` (30 s: longer
than the router lets an engine-taken Play add go unlisted, `PENDING_WAIT`). Known limit: a copy removed outside
Clearstream (qBittorrent's own UI) before any check saw it listed holds its name for the rest of those 30 s (a 409 that
names nothing; Play tries its next copy). The first cut dropped a record on Downloads' Remove only, so press, cancel,
press another copy of the name was refused for 30 s (`test_pentest_downloads.py` caught it;
`test_a_cancelled_copy_frees_its_name_at_once`). The race (two Play presses of different copies of one name, at
once) was: both checked, then both added. Now one is added and the other gets 409, and Play tries its next copy. An
adoption records its names before `setLocation` or `adopt_warm` is sent, so an answer lost after the move began still
holds the name. Lock order: a press claims its warm (`greedy.claim`, under greedy's own lock) before it takes the
placement lock; an adoption takes the placement lock inside greedy's lock. Nothing takes them the other way round.

**Why the app no longer asks the engine for its warms (the lead's items 2–4).** The lead asked to keep r3's
`warm_names` but fail open: cache its last answer as a stand-in, respect `ENGINE_QUIET`, and never hold its 2 s wait
inside greedy's lock (m1). With at-rest warms out of the count, the engine has nothing left to report that its list
doesn't already show. An engine warm is in no list only while at rest. `adopt_warm` makes it a listed copy
(`warm=None`, `adopted_to` set) in the same locked step, and only the app adopts, under the placement lock and record.
The router's list (`EngineRouter.torrents()`) already fails open: it waits at most `HEALTH_WAIT` (2 s), keeps its last
rows as a stand-in on any failure, and skips the engine for `ENGINE_QUIET` (10 s) after a time-out. So the warm
endpoint's `names` and `DeadlineEngine.warm_names` are removed, and with them m1's wait under greedy's lock. m3's "the
real `Engine.warm_names`" is moot; its other half, the engine's own same-name refusal, is tested (below). An engine
warm adopted before its metadata is checked by its magnet's `dn` (the release's own link), as a qBittorrent warm's
row name is.

**m4: an engine answer that isn't JSON fails open.** `greedy._engine` caught only time-outs. A proxy's HTML page, or a
truncated answer, raised `ValueError` through the press as a 500. Now it is `QbitUnavailable`: no adoption, and the
press adds afresh. Test: `test_an_engine_answer_that_is_not_json_fails_open` (on r3: `JSONDecodeError`, a 500).

**m3: the engine's own same-name refusal, tested.** `Engine._name_held` (its own method now) has stand-in-handle
tests: a listed copy of the name in the save path, another adoption moving there, or an unreadable handle refuses; a
warm at rest, another folder or another name doesn't. A real-libtorrent test makes the adopt raise `Conflict` over a
listed same-name copy, and go through beside a warm of that name at rest. Both need libtorrent, so they run on the
Jetson and in CI.

**Known follow-ups (not in this PR; noted for the desk).**
- m2: a magnet is checked by its `dn` only before its metadata. `guard_metadata`'s check once the files are named reads
  `shares_files` and the look-alikes, not the placement record or the moving warms. A `dn`-less member magnet whose
  metadata names a copy another adoption is moving into is caught only by the disk check, once files exist.
- An administrator's paste and upload skip the name check by design (the override, SECURITY.md "Day 18"). They take
  the placement lock and record what they add, so members' presses see them at once.
- The leftover sweep (`os.fwalk` and up to 1,000 rmdirs) runs under `engine.lock`, and `adopt_warm` holds
  `engine.lock` during its `lexists` per file. On a stalled ntfs-3g disk either holds up the engine's adds and
  adoptions. A later change could walk outside the lock and keep only the identity check and the rmdirs or moves
  inside.
- The engine's own name match is exact-string. The app compares every form libtorrent may write (`_written_names`:
  control characters, format characters, "Create subfolder"). The app's check runs first and is the stronger one.

**Fail-before (read), on r3 (`2cf0e137`) with round 4's tests:**
- the race (`test_two_presses_of_different_copies_of_one_name_never_both_place`): both added (`added + 2`), no 409;
- the at-rest presses: 409 over another account's resting warm (test_d37_followups.py), and over the presser's own
  engine warm of another copy (test_d37_r4_engine.py: "Files with these names are already in the downloads
  folder");
- the at-rest adoptions: no `setLocation` beside a resting qBittorrent warm (test_d37_empty_leftover_warm.py), and no
  `adopt` beside a resting engine warm (test_d37_r4_engine.py; r3's double named it through `names`);
- `greedy.warm_rows` returned the resting row too;
- m4: `JSONDecodeError`, a 500;
- the engine adoption over a listed download of its `dn`: adopted (r3 named a metadata-less engine warm only through
  the engine's `names`, never its own link);
- the placement-record, fresh-read and record-lapse tests: r3 has no `placed` or `placing` (`AttributeError`); the
  behaviour they pin is the race's, above;
- the libtorrent tests (Jetson, on r3: 14 failed, 2 passed): the engine's same-name stand-in tests fail with
  `AttributeError` (r3 has no `Engine._name_held`; it refused through `warm_names`); real libtorrent's adopt beside
  another warm of its name at rest raised `Conflict: another copy of the same name is held` (Major 1 on the engine's
  side), while its adopt over a listed copy of the name is refused on r3 and here (a guard). On this head the same
  targeted run (the r4 tests, `test_opening_engine_warm.py`, `test_d37_leftover_engine.py`,
  `test_engine_contract.py`) passed with no failures; its 14 xfails are the contract's known `FakeOpening` drifts.
The guards (two different names both place; a listed download still refuses; an engine warm with no other copy of its
name is still adopted) pass on r3 and here.

### Round 5 (the desk's security review of #512 r4: SHIP WITH FOLLOW-UPS; merged up to `0aded0cb`)

No P1 and no Major; the review notes are `docs/days/day37-pr512-r4-security-review.md`. Code: `app/routers/torrents.py`
(`placement`, used by the four add paths) and `app/greedy.py` (`refused_for_sure`, `placement`, `_listed`, both
adoptions). No engine change. Tests: `tests/test_d37_r5_refusals.py`, `tests/test_d37_r5_adoptions.py`,
`tests/test_d37_r5_engine_adopt.py` (new), and one fixture line in `tests/test_d37_r4_engine.py`.

**Minor 1: a refusal frees its name at once.** Round 4 recorded a placement before sending it and dropped the record
only when a list showed the copy or a removal took it. An add refused for sure (the client's own `QbitReadOnly`, a
4xx, the engine's 409 or 404, qBittorrent's "Fails.") placed nothing, yet its name stayed taken for 30 s: a read-only
beta account could hold any name for everyone by pasting it, renewably, and a Get & play of a same-named copy 409'd
for 30 s after a failed add. Now every add and both adoptions run inside `torrents.placement`, which records before
sending (an answer lost may still have placed it) and drops the record when `greedy.refused_for_sure` says nothing was
placed: a `QbitRequestError` (the read-only refusal is one) that is not a 5xx. No answer, a time-out (`QbitUnavailable`)
or a 5xx may have placed it, so those keep the record, as in round 4.

**Minor 2: the hold runs from the answer.** `PLACED_HOLD` (30 s) ran from before the add. An engine-taken Play add may
spend the engine's health wait and its add (up to 7 s) before the answer, and the router's pending rescue lists it up
to `PENDING_WAIT` (20 s) after that, so the record could lapse up to 7 s before the copy was listed. `placement` now
stamps the record again once the add or move is answered, so the 30 s runs from the answer. This is better than raising
the hold to 40 s, which would also lengthen how long a copy removed outside Clearstream holds its name.

**Nit: an adoption records the names a list will show.** qBittorrent's adoption recorded `_tops(files)`, each file's
first folder. For a pack with no root folder that is every file (`E01.mkv`, `E02.mkv`), not the name qBittorrent lists
it by. `greedy._listed` records the row's name, plus the single top folder when there is exactly one, and falls back
to the files' tops only when there is no row (an engine warm before its metadata uses its single file or folder).

**Nit: the plumbing-only test now proves behaviour.** On r3
`test_an_engine_warm_is_never_adopted_onto_a_listed_download_of_its_name` failed because it never gave the engine
warm a name (`_named`), not because of r3's code. With that line it is a guard: it passes on r3 (`2cf0e137`) and
here.

**SECURITY.md wording.** The rule-10 paragraph now says each counted copy is "an add Clearstream made" (a Play, paste
or upload, or a ready-ahead or Follow add), not "a press", and that a 409 over one is the same channel rule 10 already
accepts for a listed download. Another member never sees that download in their list (`_shown`).

**Fail-before (read), on r4 (`baf16ddb`) with round 5's tests: 19 failed, 9 passed.**
- The behaviour tests fail for the reason they pin:
  - the read-only paste probe: the next paste of another copy of the name got 409, not 201;
  - a refused Play add: the next press of another copy got 409 ("Files with these names are already…");
  - qBittorrent's adoption refused (`setLocation` 4xx), and the engine's adopt refused with 409 or 404: the hash stayed
    in the record;
  - the clock test (a Play add answered after 25 s): its name was no longer held 29 s after the answer.
- The unit tests of `placement` and `_listed` fail with `AttributeError`: r4 has neither. The pack-without-root case
  is a unit test only, because the behaviour (a press of another copy named like the pack, inside the adoption's
  window) is the same record path the adoption tests already pin.
- The guards pass on r4 too: an answered add holds; an unanswered add keeps its record and the next press gets 409; a
  lost adoption keeps its record; the hold outlasts `PENDING_WAIT`.

### Round 6 (the desk's security review of #512 r5: SHIP WITH FOLLOW-UPS)

No P1 and no Major; the review notes are `docs/days/day37-pr512-r5-security-review.md`. The lead called r6 for the two
Minors, because impatient double presses are real for our users. Code: `torrents.placement` and `_abandoned` in
`app/routers/torrents.py`. Tests: `tests/test_d37_r6_records.py` (new).

**Minor A: a duplicate refusal no longer frees another add's name.** The record is keyed by hash. Two presses of the
same copy both pass `_present` (qBittorrent lists a magnet a moment after taking it), then add one after the other
under `placing`. qBittorrent answers the second "Fails.", which also means "already added", and round 5's drop removed
the first add's freshly stamped record, so the name was free until qBittorrent listed the first copy. Now `placement`
notes the record it found before stamping its own and, on a refusal for sure, puts that one back (or drops the record
when there was none, as in round 5).

**Minor B: an engine add abandoned keeps its name.** Play's add to the engine missed `ADD_WAIT` (5 s), and the
fall-back's add to qBittorrent was refused, so round 5 dropped the record. The engine may still take its late copy:
the router hides it from every list (`_fallen`) and removes it with the files it wrote (never shared ones) once it
shows up (`_discard`).
A same-name press in that gap was placed in the folder the engine was writing, the day-28 shape. Now a refusal keeps
the record while the hash is in the router's `_abandoned`, so the press gets 409 for the hold's 30 s. (An engine that
takes the add later than that is past the hold, as in round 4.)

**Nit (accepted, no change in r6; fixed in round 7):** an add's answer stamps its record again even if one of
Clearstream's removals cleared it while the add was out (`placing` is held, but a removal doesn't take it). That name
can stay taken up to 30 s more: a 409 that names nothing new, no worse than round 4's accepted limit for a copy removed
outside Clearstream. Minor A's put-back does the same (the desk's r6 review, Nit 2).

**Fail-before (read), on r5 (`c5ce59c9`) with round 6's tests: 2 failed, 1 passed.**
- Minor A (`test_a_double_press_refused_as_a_duplicate_keeps_the_first_adds_name`): the press of another copy of the
  name was not refused (`DID NOT RAISE` 409) and reached qBittorrent's add.
- Minor B (`test_an_engine_add_abandoned_keeps_its_name_while_the_engine_may_take_it`, `ADD_WAIT` 0.05 s, the engine
  takes the add and its answer hangs, qBittorrent answers "Fails."): the same-name press was not refused (`DID NOT
  RAISE` 409).
- The guard (a lone refused press still frees its name, round 5's fix) passes on r5 and here.

**The desk's open question, measured (2026-12-09, the Jetson).** Production's image (`qbittorrent-nox:5.1.0-1`) on an
internal Docker network with no route out, so a magnet waits for metadata forever (`metaDL`), as a dead or slow one
does. 5 trials, a fresh random hash each: the first add answered `200 Ok.`; a second add of the same magnet sent right
after answered `200 Fails.` (it is still loading: so yes, "Fails." means "already added" too); the magnet was listed
in `torrents/info` within 4-5 ms of the first answer, already by the time the second add was answered; an add after
it was listed answered `Fails.` as well. So on an idle qBittorrent, Minor A's window (the record dropped, the copy not
yet listed) was a few milliseconds, and every placement reads the lists afresh under `placing`. A loaded or slow
qBittorrent may list later, which is why the record is kept anyway. Probe: a throwaway script driving
`scripts/sandbox/realqbit.py`'s `Client` (the sandbox's `--real-qbit` setup), not committed.

### Round 7 (the desk's security review of #512 r6: SHIP WITH FOLLOW-UPS; merged up to `042c3686`)

No P1 and no Major; the review notes are `docs/days/day37-pr512-r6-security-review.md`. Called because a security PR
must not re-open a hold it already closed. Code: `torrents.placement`. Tests: `tests/test_d37_r7_records.py` (new).

**Minor 1: round 6 brought r4's read-only hold back, for a fallen-back hash.** Round 6 kept a refused add's record
whenever its hash was in the router's `_abandoned`. A hash the router holds as fallen back (`_fallen`: 600 s, and its
`delete` never clears it) that qBittorrent doesn't list goes straight to qBittorrent's client on the next press of it.
A read-only account's paste of it, with any `dn`, raised `QbitReadOnly` there, and `_fall_back_add` (which catches
everything) abandoned the hash, so the record stayed: 409 on that name for everyone for 30 s, renewable by pasting
again. Now `placement` notes whether the hash was abandoned before the add, and keeps the record on a refusal only
when this press made the abandon and the refusal was not read-only. Both conditions are needed: on a fallen-back hash
the read-only press itself makes the abandon. Minor B's case (the engine missed `ADD_WAIT`, qBittorrent refused the
fall-back) is this press's own abandon and is not read-only, so its record stays (r6's test passes).

**Nit 2: a removal's clear stays cleared.** Every removal clears a record outside `placing`, and the add's network
wait is inside `placement`. Round 5's stamp at the answer and round 6's put-back on a refusal both brought back a
record a removal cleared meanwhile. Now `placement` keeps the record object it stamped and puts back or stamps again
only while the record is still that object.

**Nit 3:** SECURITY.md's round 5 line said the read-only hold was closed, which r6 had re-opened for fallen-back hashes;
it now says round 7 closes it, and covers the put-back case. The over-long lines in this section are wrapped.

**Not changed (pre-existing, noted by the desk):** the router abandons on a read-only refusal at all, so `_discard`
runs for someone else's fallen-back hash. It is guarded when qBittorrent lists the hash.

**Fail-before (read), on r6 (`57ed4420`) with round 7's tests: 3 failed, 1 passed.**
- The desk's probe (`test_a_read_only_paste_of_a_fallen_back_hash_holds_no_name`): after the read-only paste of the
  fallen-back hash, a paste of another copy of the name got 409 ("Files with these names are already…").
- A removal while a second add of the copy was out
  (`test_a_record_a_removal_cleared_while_the_add_was_out_stays_cleared`, refused and taken): another copy of the
  name got 409 both ways (the put-back, the stamp).
- The guard (a refusal after this press's own abandon keeps the record, Minor B) passes on r6 and here.

## Day 38: an MPEG-TS copy had no stream

The Riptide fix team, 2026-12-09, base `b0d2b593` (#532 integrated), the lead's #517 (a), a P1 on the core path.
**ENGINE NOT CHANGED** (`opening_engine/` untouched). Code: `app/formats.py` (new), `app/indexer.py`, `app/partial.py`,
`app/subtitles.py`, `app/transcode.py`. Tests: `tests/test_d38_ts_library.py`.

**What happened.** In the #517 re-press, the report's job 31 (`582964ae`, a 1.91 GiB `.ts`, Get & play's #1 copy)
published no need for 47 s, with its opening already on disk; the race rescued the press at 49 s. The library's extension list (`indexer.VIDEO_EXT`) had no `.ts` or
`.m2ts`, while the download side (`partial.VIDEO_SUFFIXES`) and subtitle names had them all along. So:
1. `partial.stream_option` picked the `.ts` file but found no library row, and `index_file` refused to add one: the
   download carried `stream: null`. Play then had no `ready`, no `need_bytes` and no deadlines, and waited blind for
   the whole copy's slow fallback.
2. Once finished, the scan skipped the file too, and `watch` marks a finished download ready only through library rows
   under its folder: the copy stayed "finishing / Adding to your library" for good.
Production had no `.ts` files on 2026-12-09, so no person was stuck; any `.ts` release Get & play chose would have been.
Evidence: `~/.local/state/clearstream/getplay-517-repress/REPORT.md` section 3, and a sandbox repro (a `.ts` vs `.mkv`
magnet of the same film: the `.mkv` got a stream, the `.ts` got `null`).

**Fix: one list.** `app/formats.py` holds every "is this a video" list:
- `VIDEO_MIME`: the library's videos and the stored type. `.ts`/`.m2ts` are `video/mp2t`. `indexer.VIDEO_EXT` is it.
- `DOWNLOAD_SUFFIXES`: what a downloading copy can open, which is every library video except `.ogv`, on purpose: the
  gate's demuxer whitelist (`transcode.GATE_FORMATS`) has no ogg. `partial.VIDEO_SUFFIXES` is it.
- `SUBTITLE_VIDEO_SUFFIXES`: wider on purpose (`.wmv`, `.mpg`, `.mpeg` too), because a sidecar beside such a file still
  names the film. `subtitles.VIDEO_SUFFIXES` is it.
- Left out, because they don't decide "is a video": the per-container read/repair lists (`partial.MKV_SUFFIXES`,
  `MP4_SUFFIXES`, `transcode.FAST_PROBE_SUFFIXES`, `caretaker.REMUX_FORMATS`) and `releases`' name parsing for ranking.
  The kept-copy sweep, greedy warms, read-ahead and the caretaker keep no list of their own (they read the library's
  `kind`), so they follow the library now.

**Tests (fail on `b0d2b593`, each for the right reason).**
- `.ts`, `.m2ts` and `.TS` are classified `("video", "video/mp2t")` and `index_file` adds them. Before: `classify`
  returned `None`.
- A finished `.ts` is found by the scan, so its download turns ready. Before: the scan gave `[]`.
- The real `stream_option` for a downloading `.ts` returns a stream with `ready`, `need_bytes` and `video/mp2t`.
  Before: `None` ("no stream: Play gets no readiness, need or deadlines").
- The drift guard: every list above comes from `app/formats.py`, and every download suffix has a demuxer the gate
  allows. Before: `formats` didn't exist.
- MPEG-TS never plays direct in a browser (`video/mp2t` isn't in `BROWSER_PLAYABLE`; the plan is remux for H.264, also
  with HEVC allowed). This one passed before too: it is a guard.

**Should Get & play rank a TS copy #1? Measured: yes, as now.** On a `--deadline-engine` sandbox (`tsrace`, this
change, the real engine and a local swarm), the same 270 s H.264/AAC film seeded as `.ts` and as `.mkv` under ten
titles, one copy per press, alternating which went first (`getplay --copies 1`), 2026-12-09:

| | press → stream ready (s) | median | mean |
|---|---|---|---|
| `.ts` | 3.80, 8.39, 7.68, 6.46, 4.14 | 6.46 | 6.09 |
| `.mkv` | 3.69, 5.99, 6.79, 7.53, 8.53 | 6.79 | 6.51 |

No difference beyond the spread of five presses each, and every TS press got a stream (none `null`). In the browser,
first frame after ready was 0.13 s (TS) vs 0.10 s (MKV) in Chrome, 0.43 vs 0.36 s in WebKit. So no ranking change is
proposed. Limits: a small 640x360 film and a local swarm. A real 1080p `.ts` is larger than an MKV of the same
bitrate (TS packet overhead, about 2-5%), so the measurement above can't show the effect of size; Get & play's size
and speed signals already price that in.

**Found on the way: a TS copy didn't remux.** Proving the TS path in Chrome showed the copied AAC needed
`aac_adtstoasc`; without it every TS play fell to a full re-encode. Fixed in `app/transcode.py`; details, tests and
the browser proof in STREAMING.md "Day 38: MPEG-TS plays through remux", which also says how a `.ts` plays on each
screen.

## Binge-ahead: the whole next episode before this one ends (day 38)

The P0 team, 2026-12-09/10, stacked on #574 (resting downloads). The owner's repeat ask (12-10): while an episode
plays, the WHOLE next episode should be on the NAS about ten minutes before the end; a next episode at 0% is the wall.
Code: `app/readyahead.py` (`binge_target`, `_fill`, `_tend_whole`, `_yield`, `_whole_from`, `offer`, `unthrottle`),
`app/watch.py` (`note_play_wait`'s poke), `app/routers/torrents.py` (`restart`, `resume_watched`), `app/smartget.py`
(`binge` in the sheet's answer), `app/static/binge.js` (new), `app/static/smart.js`. Tests:
`tests/test_d38_binge_ahead.py`, `tests/d38_binge_offer.cjs`.

**Before.** Ready-ahead (DOWNLOADS.md "Ready-ahead openings") fetched only the next episode's opening (`PRIME_BYTES`,
~200 MiB) once an episode passed halfway, then paused it. Auto-play reached the next episode with ~5% on disk and
the rest arriving at swarm speed: fine on a fast swarm, a wait on a slow one.

**Design.**
- *Which episode.* `binge_target(username)`: the account's latest save, if it is under `BINGE_WINDOW` (900 s) old and
  past halfway (`_past_halfway`: 50% or ≤ 10 min left), names a series episode; the next aired one is the target.
  It is fetched whole only when it is also one of `candidates` (so ratings, consent and "not interested" still rule).
  One per account, one episode ahead.
- *States.* `whole` (the whole episode, full speed) and `yielded` (held to `YIELD_RATE`, 16 KiB/s). Both count as an
  unplayed fetch-ahead everywhere `fetching`/`primed` did (`AHEAD`): Play claims them (`played`), Settings lists them,
  switching off removes them, leaving My List forgets them.
- *Openings wait.* A whole episode bypasses the openings' budget (`FETCHING_MAX`), and while one is in flight new
  openings wait (`_load_fill_state` counts it). An opening already fetching never blocks it.
- *An opening already there.* If the target's opening is `fetching` or `primed`, `_whole_from` moves it to `whole`
  (and resumes a primed one) instead of adding a second copy. In a season pack the episode's file is already the
  selection (`select_files`); for single copies the best copy is added as for an opening.
- *Never steals bandwidth.* While any Play wait, race or growing-file read runs (`_playback_active`), a whole episode
  is held to `YIELD_RATE` with `qbit.set_download_limit` (claimed in SQLite first; peers stay connected, never paused).
  After `CALM` (30 s) without one it takes the bandwidth again (limit 0). A new Play wait pokes ready-ahead at once
  when a whole episode is in flight (`watch.note_play_wait`, `ReadyAhead.yielding`), so it yields within a tick, not
  at the next `TEND_INTERVAL`. Play's claim of a yielded episode lifts the limit (`unthrottle` after `played`, in
  `restart` and `resume_watched`); a limit whose row went any other way is lifted at the next run (`_trickled`).
- *Never slows its own Play (round 2, the desk's MUST).* It yields to everyone else's stream, never to one of
  itself. `_claimed(hash)`: a live Play wait listed this download (by hash, or by the opaque id a member's answer
  shows), a race's press or partner is it, or the Gate reads one of its files. Then it is that person's download:
  the row is dropped, the limit lifted with force (one set before a restart too), and it is never yielded again.
  This is checked first on every tend, and `_whole_from` never upgrades a claimed opening. Before it, a TV or Android
  Play (no `/resume`, so no `played`) on the binge-ahead episode kept it at 16 KiB/s for the press's ~30 s wait, and
  someone watching it before it finished kept it there for good (their own Gate reads counted as "playback").
- *Disk guard.* `_room`: the disk guard isn't low or holding it, and the volume keeps `min_free_bytes` +
  `RESERVE_BYTES` + what is left of the episode. Without room it becomes an ordinary opening (`fetching`), primed and
  paused like any other.
- *Ends.* Done when its file is in (row `done`, kept a day for the hash lookup); an ordinary download once someone
  watches it or presses Play on it (the limit lifted with force, so one from before a restart goes too); dropped as
  a dead swarm if it has less than an opening after `FETCH_TIMEOUT` at full speed.
- *Consent: its own opt-in (round 3, the lead's FINAL).* Binge-ahead has its own switch, apart from openings:
  `user_ready_ahead.binge` (NULL never asked, 0 no or off, 1 yes; `binge_at` when). Only Yes on the once-only card,
  or its own Settings switch ("Have the next episode ready while I watch"), turns it on, each with the rights
  acknowledgement (`PUT /api/ready-ahead/binge {on, attest_rights}`; 422 without it, off needs none). Openings stay
  exactly as before: same switch, same consent wording ("fetches their openings ahead"), and they never fetch a whole
  episode. A whole row needs `binge`; an opening needs openings on (or binge on, for a series, as binge-ahead's
  no-room fallback) (`_flags`/`_wants`). Switching openings off keeps a whole episode while binge-ahead is on;
  switching binge-ahead off clears its episode and keeps the openings.
- *The once-only card.* An account never asked about binge-ahead (`binge` NULL, whatever its openings switch says)
  that has watched an episode of this show past halfway gets `binge: true` in the series sheet's smart-get answer;
  smart.js lazily imports `binge.js`, which shows one calm card: what it does ("Have the next episode ready before
  this one ends?" — the next episode downloads while you watch, so it plays at once), roughly how much space (about
  one episode, usually 1–4 GB), and how to turn it off (Settings). Showing it records "not now" (`binge` 0), so it
  never shows again and is not a second consent wall; Yes records Yes. Decision: the round-2 paragraph that let the
  openings consent cover whole episodes is dropped. People who said yes to openings said yes to ~200 MiB per title,
  not an episode of disk and bandwidth while they watch, so binge-ahead asks for its own yes.
- *Whose Play claims it.* Anyone's. A whole or yielded episode is claimed by any account's Play on it, a wait
  (`_claimed`) or a `/resume` (`played`, round 3): it becomes that person's ordinary download at full speed, the
  same rule `_tend`'s claim already used. Openings keep the owner-only claim from the round-2 security review.

**Deploy note (#581 review MAJOR 2, corrected in round 3).** Binge-ahead starts with `min_free_bytes` (5 GiB) +
`RESERVE_BYTES` (20 GiB) free, plus the rest of the episode, on the DOWNLOADS folder: `has_free_space(s.downloads_dir,
…)` in `note`, `_room` and `_fill`. The "about 12 GB free" in the review was the root filesystem, not that folder. In
production `downloads_dir` is `/downloads`, on its own disk with about 64 GB free (12-10), so binge-ahead ships LIVE.
`tests/test_d38_binge_ahead.py::test_the_free_space_guard_measures_the_downloads_folder` pins the guard to
`downloads_dir` (never `/` or `/data`); the 25 GiB threshold is unchanged.

**Validation.** `tests/test_d38_binge_ahead.py` (37; 27 in round 2, 18 in round 1): the whole fetch and openings waiting, a whole episode beside an
opening in flight, yield on a Play wait and full speed after CALM, the poke, Play's claim lifting the limit, a gone
row's limit lifted, no room / low disk → opening, a primed opening upgraded and resumed, done, `binge_target`'s
window/halfway/last-episode cases, the offer once only, and #574's m-c. 14 fail on the base `a1d10231` for the right
reasons (no `whole` state, no limit, no `binge_target`/`offer`); the 4 fallbacks (no binge, no room, low disk, done)
pass on both, as guards. Round 2 adds 9: Play on the binge-ahead episode itself (its wait by hash and by opaque
id, a race copy, a Gate read; whole and yielded-before-a-restart) drops it at full speed and never yields it again,
and someone watching a yielded episode after a restart gets its limit lifted. All 9 fail on round 1's `8df99933`
(the row stays yielded; the watched path leaves 16 KiB/s). Round 3 adds the separate opt-in (binge-ahead alone fetches only the next episode; openings alone never fetch a whole
one; each switch off keeps the other; openings on still leaves the offer; Yes needs the rights acknowledgement), the
downloads-folder pin, and a probe account pressing Play through the HTTP API on the very episode binge-ahead fetches
(availability with `plan=true` as a member, whole and yielded) and resuming it (`/api/torrents/{opaque id}/resume`):
never `YIELD_RATE`, the row gone, the limit lifted at once. 8 fail on round 2's `f493ef56` for the right reasons
(openings alone fetched a whole episode; openings on hid the offer; no `/binge`; a probe's `/resume` left the
admin's whole row, because `played` only dropped the presser's own rows); the probe's two Play-wait cases and the pin
pass on both, as guards. The round-3 review's ask adds one more: account A switching binge-ahead on and off leaves
account B's switch and B's whole episode alone (it fails if `set_binge`'s deletes lose their `username` scope).
`tests/test_readyahead.py`'s two exact settings answers gain `binge`.
`tests/d38_binge_offer.cjs` renders the card with a stub builder: "not now" (`PUT /binge on:false`) on display, Yes
after it (with `attest_rights`), Not now, a failed Yes, and the card's space and turn-off words.

**Known limits.**
- A limit set before a restart whose row was then deleted while the server was down is not lifted by `_trickled`
  (in memory); a yielded row that survives a restart is (`_lift(force=True)` on CALM). qBittorrent forgets nothing,
  so such a copy keeps 16 KiB/s until it finishes or someone resumes it in Downloads.
- Only Clearstream's own whole episode yields. A pack another account added, joined by ready-ahead, is "done" for
  ready-ahead and not throttled.
- "Watching now" is the latest save under 15 min old: an episode paused longer ages out, and its next episode stays
  an opening.
- The offer shows once per account, on the first series sheet of a show it watched; "Not now" is final there (Settings'
  own binge-ahead switch can still turn it on).
- Slow to yield, by seconds (#581 review minor 5): only a fresh Play wait pokes; a race or a Gate read is seen at the
  next tend (`TEND_INTERVAL`, 10 s). `run_once` holds its lock while `_fill` searches, so a poke can wait for a search
  (13-25 s each). A whole torrent added moments ago is not tended until `ADD_GRACE`. `_whole_from` resumes a primed
  opening at full speed if a stream starts during the fill's searches (the fill is skipped while one runs); the next
  tend yields it.
- Disk accounting is approximate (#581 review minor 6): `_fill`'s check before adding leaves out the episode's own
  size (`_room` counts it at the next tend); a magnet without metadata reports size 0 until it arrives; several whole
  episodes and other downloads in flight are not added together. Each is bounded by the next tend and the 20 GiB
  reserve.
- Another account's Play claims the episode (#581 r3 review): once a different account plays or resumes the
  episode binge-ahead fetched for someone, it stays an ordinary download. Its owner turning binge-ahead off no longer
  removes it. This is intended, since someone is watching it.
- Turning openings off with binge-ahead on also removes a series opening that binge-ahead fell back to (no room for
  the whole episode). The next fill adds it back.

## Astra pack openings

**Engine image rebuild required.** Rebuild with `scripts/ci/build-engine-image.sh` and deploy through the desk.
The app API, playback buffer thresholds, verified-piece checks, race timing, warm caps and player are unchanged.
Rolling back the engine image restores the old speculative deadlines.

On 8 December, Neon v2 logged 35 active cold presses. The median press to ready was 12.19 s,
and the first playlist arrived at 12.47 s. Of 24 episodes, 13 with 1–2 MiB pieces reached ready
at a median 9.81 s and 10 with 8–32 MiB pieces at 21.38 s. One lacked a piece reading.
Those sizes describe the initial copy at ready, even if its partner won. For the 13 and 7 respective
presses with a matching first-copy ready stage and a first-byte reading, median time from bytes to
ready was 4.70 and 14.20 s. These observations motivated the experiment. They cannot isolate
the effect of piece size from swarm health. The 6 s dwell baseline is 11.00 s for all nine active
presses or 9.88 s for the eight that kept the same copy. The drivers measured readiness and
playlist arrival. Neither clock measures a decoded frame.

Before the head arrives, a file ending mid-piece can span three pieces in the last two piece
lengths. At 32 MiB each, the engine could request 96 MiB of speculative tail alongside the head.
For an unknown index at position zero, `opening_engine/plan.py` first guesses the final 2 MiB
when a file starts mid-piece and pieces are at least 8 MiB. This keeps EOF in flight and includes
the previous piece if less than 2 MiB of the file falls in the last one. The rule applies by file
geometry, so it can also affect straddled extras in multi-file releases. Aligned files, smaller
pieces, active readers and seeks keep their previous behavior. The app's full MP4 moov and MKV
SeekHead hints replace the guess on the next focus. A larger index may require another piece then.
An explicit empty index still requests no tail. A guess never grants readiness.

### Recovering an index without a header hint

Review of 406af6df found that the narrow guess could finish before the app could locate
the index. AVI has no missing-header hint, and the MP4 walk with no known moov suppresses
hints longer than 64 MiB. In both cases the planner went into lookahead, which could leave
the header waiting for sequential download. The initial guess is now a first stage only.
Once the pieces covering the first min(3 MiB, requested head) and the final 2 MiB verify,
an unknown index restores the original two-piece-length guess. The gate, deadlines and held
piece diagnostics use the same verified map. Explicit ranges and an explicit empty list
override either guess immediately. This preserves the previous coverage for unknown indexes.
Headers outside even that wider guess still rely on parser hints or sequential delivery.

The real parser and planner regression in `tests/test_astra_pack_tail.py` puts a 986 MiB file
at offset 40 MiB with 32 MiB pieces. On 406af6df, after verifying pieces 1 and 32 the gate
lifted and only lookahead piece 2 had a deadline. The AVI idx1 in piece 31 and the padded
MP4 moov in piece 30 both stayed unreadable. Those two tests and the gate transition test
failed. The ordinary MP4 control passed because it supplied an explicit range. With this
fix, the gate keeps pieces 30 and 31 for the unknown index and only 31 for the explicit
hint. In all three fixtures the real index, probe and playback readiness checks turn true
after fetching the scheduled pieces. A separate sweep of 6,048 combinations of 8/16/32 MiB
pieces, file offsets, lengths and head targets reached the original opening coverage by
fulfilling gated deadlines alone, without a hint or any sequential pieces.

### Private swarm method

**x86 desktop, Jetson offline** (day 39 fallback). Python 3.12 in the pinned x86 CI image,
libtorrent 2.0.11, Docker `--network=none`, two CPUs and 2350 MiB. Use `tests.engine_swarm`
with private generated v1 data and one 12 MiB/s loopback seeder. For piece length P, make files
of 1.25P, 6.25P and 2P, selecting only the middle file. For the film use just 6.25P.
Add with Play, focus at zero with a 3 MiB need and unknown index, then connect. When the
first piece verifies, send a range covering the last 2 MiB (moov model), 64 KiB (Tags model)
or 9 MiB (16 MiB case crossing a boundary). Sample every 25 ms until all head and index
pieces verify. Read libtorrent's total payload downloaded at that instant. Check that completion
has not fired, the gate lifts, and a piece outside the required set arrives or is already present,
with no completed piece outside the selected file's span. This measures synthetic opening time
from connecting the seed, excluding search, magnet metadata, HLS and decoding.

| Geometry and modeled range | Trials per build | Base fc414f29 median s (range) | First revision 406af6df median s (range) | Median payload MiB, base → Astra |
|---|---:|---:|---:|---:|
| 32 MiB pack, moov | 3 | 15.085 (13.567–17.067) | 11.053 (8.057–13.069) | 128 → 64 |
| 16 MiB pack, Tags | 5 | 8.049 (6.531–12.571) | 6.067 (5.046–8.048) | 48.44 → 32 |
| 16 MiB pack, 9 MiB crossing boundary | 3 | 11.066 (9.537–12.048) | 11.051 (10.045–13.030) | 64 → 48 |
| 4 MiB film, moov | 3 | 4.511 (3.526–4.513) | 3.520 (3.516–3.531) | 13 → 13 |
| 2 MiB pack, Tags | 5 | 3.037 (2.525–4.515) | 3.034 (3.029–3.525) | 10 → 10 |

All 38 counted base and first-revision runs passed the completion and selection checks. The first base 2 MiB pilot
waited for only 1.5 MiB of head and was replaced with a run that required all 3 MiB.
The 16 and 32 MiB packs began with pieces 1, 5, 6 and 7 on base and 1 and 7 on Astra.
The controls kept identical opening sets. The film's timing difference illustrates the noise
from scheduling and host load. The oversized index had a slower worst trial with nearly equal
medians. These small samples establish a reduction in speculative traffic on this geometry.
Production speed and playback quality still need a matched run after deployment.

On the base, 10 of 11 cases in `tests/test_astra_pack_tail.py` failed. The plan guessed pieces
5–7 instead of 7, or 6–7 for a one-byte final slice. The unchanged-path guard passed.
All 69 targeted cases passed on Astra, including that file, the planner, MP4 moov and MKV Tags
readiness, multi-piece hints, gate lift, pack priorities, and privacy cache checks. Ruff passed
on the changed Python files.

### Browser gate, first revision 406af6df, 14 December

Ran `scripts/sandbox/promises.sh --only 2 --slow-catalog 25` on the desktop with the default
app image `release-202cff1` (app and sandbox trees identical to fc414f29). The flags-on run
added `--deadline-engine --env CLEARSTREAM_GREEDY=true --env CLEARSTREAM_RACE=true`
and built the engine from this checkout. Both passed, including the deliberately delayed
Chrome and WebKit starts. All timings were marked above load 8. With the rights question
excluded, the main press took 4.85 s on and 4.96 s off. Late Chrome and WebKit took 14.56
and 14.04 s on, 13.18 and 12.45 s off. These are playback checks on synthetic films.

The first flags-on attempt failed before WebKit pressed Play. The session check answered
200, a suggestion was cancelled and the last suggestion returned 401. There were zero
torrent and HLS requests from that browser. The default flags-off control and full fresh
flags-on retry each returned 200 for all eight WebKit suggestions. The cause of the isolated
401 is unknown. No authentication code changed.

### Checks after restoring the wider fallback

**x86 desktop, Jetson offline.** All 83 targeted tests passed with libtorrent required,
including the 15 pack-tail cases, the full Neon opening-gate suite, the parser, privacy
checks and pack continuation. Ruff passed on all three changed Python files.

Repeated the same browser gate with a new engine build and then with flags off.
The main press reached a displayed frame in 5.60 s on and 5.16 s off, excluding the
rights question. Delayed Chrome and WebKit reached it in 14.69 and 13.75 s on, 13.13
and 12.52 s off. Both gates passed. All six traces had zero HTTP 401 responses.
The gate marked these runs above load 8. The two configurations use different download
backends, so their timing difference cannot isolate the planner change.

Repeated the private swarm method above with 19 fresh trials per build, running the
revised engine first and then fc414f29 in the same x86 CI image. All 38 passed the
completion and file-selection checks.

| Geometry and modeled range | Trials per build | Fresh base median s (range) | Revised median s (range) | Median payload MiB, base → revised |
|---|---:|---:|---:|---:|
| 32 MiB pack, moov | 3 | 15.547 (10.562–16.544) | 7.557 (7.555–11.077) | 128 → 64 |
| 16 MiB pack, Tags | 5 | 9.558 (7.544–12.598) | 5.537 (5.032–8.108) | 64 → 32 |
| 16 MiB pack, 9 MiB crossing boundary | 3 | 8.046 (7.553–8.049) | 7.545 (7.024–12.043) | 64 → 48 |
| 4 MiB film, moov | 3 | 4.534 (3.516–4.535) | 3.539 (3.031–4.006) | 13.83 → 13 |
| 2 MiB pack, Tags | 5 | 3.027 (2.528–3.031) | 3.033 (2.557–3.531) | 10 → 10 |

The fresh runs retained the lower payload for hinted large-piece indexes. A crossing
index can take longer if the head must reveal another piece. Its slowest revised run was
12.043 s against 8.049 s on base. Control piece sets were identical and host load varied.
These numbers measure opening pieces for modeled ranges. The no-hint AVI and padded MP4
regressions above check correctness without assuming any speedup.

### Ordering concurrent refreshes

Removing a torrent during a refresh or an alert must leave other openings
with their deadlines in the same tick and preserve their resume files.
The engine checks live handles before applying alerts and serializes their
writes with removal. A cancelled hand-over cannot pause a new Play of the
same hash. Shutdown waits for each surviving handle's own flush even when
a periodic save was already in flight. If a resume write fails, the engine
finishes handling the batch before reporting the error so a later periodic
save cannot authorize a hand-over after a failed flush.
See [handling removal during a tick](OPENING-ENGINE.md#handling-removal-during-a-tick)
for the desk findings, private swarm tests and engine deployment instructions.

The engine tick can be setting fallback deadlines just as the app learns the
index location. A late write from the tick could leave a deadline on the
torrent after the app had removed it from the plan. The [engine notes](OPENING-ENGINE.md#ordering-tick-and-focus-deadlines-after-627)
describe the ordering and the regression test. On 46598055, a forced overlap
left deadlines 30 and 31 on the handle when the app needed only 31. After
serializing the snapshot and writes under the torrent's existing lock, both the
handle and the plan ended with just 31. No playback stall was observed in the
reproduction. This change requires an engine image rebuild through the desk.
It leaves the opening ranges, readiness checks and player unchanged.

**x86 desktop, Jetson offline.** All 89 targeted tests passed in the Python 3.12
CI image with libtorrent required. Ruff passed on both changed Python files.

The first browser attempts ran out of time in the shared queue. Reruns of
`--only 2 --slow-catalog 25` passed for both configurations on app 2e7cd1dc.
With the rebuilt deadline engine, race and greedy enabled, press to displayed
frame took 7.04 s in the main case, 15.06 s in delayed Chrome and 13.96 s in
delayed WebKit. With the flags off the same checks took 5.09, 13.44 and
12.48 s. These clocks exclude the rights prompt. All six completed traces
had zero HTTP 401 responses. The kit flagged load above 8. These are sandbox
playback checks with different backends. They cannot measure the effect of
the lock on production press to ready.

The private swarm method above ran nine cases on 46598055 and then the fix,
followed by ten more per build in reverse build order. All 38 continued into
the selected file. Initial piece sets and median payload were unchanged.

| Geometry and modeled range | Trials per build | 46598055 median s (range) | Serialized median s (range) | Median payload MiB, before → after |
|---|---:|---:|---:|---:|
| 32 MiB pack, moov | 5 | 9.569 (7.581–11.556) | 9.543 (7.570–10.043) | 64 → 64 |
| 16 MiB pack, Tags | 5 | 5.547 (5.030–6.550) | 5.546 (5.030–6.051) | 32 → 32 |
| 16 MiB pack, 9 MiB crossing boundary | 3 | 6.544 (6.529–7.039) | 7.544 (7.527–10.045) | 48 → 48 |
| 4 MiB film, moov | 3 | 3.510 (3.020–3.520) | 4.516 (3.530–4.535) | 13 → 13 |
| 2 MiB pack, Tags | 3 | 3.035 (3.032–3.523) | 3.030 (2.540–3.031) | 10 → 10 |

The film and crossing index each took about a second longer in those three
trials. We repeated each four more times per build, alternating which build
went first in each pair. All 16 additional trials passed. The repeat medians
were 3.276 → 3.043 s for the film and 7.286 → 7.047 s for the crossing index.
Across all seven per build, film time was 3.510 → 3.517 s and the crossing
index was 7.039 → 7.527 s, with median payload still 13 and 48 MiB respectively.
The crossing index remains 0.488 s slower in the pooled sample. The small
sample and reversal between runs leave its cause uncertain. The demonstrated
benefit is removal of the stale deadline in the forced race.

### Production re-measure after #627, 14 December 2026

**The run missed both targets.** Of 36 presses, 34 reached ready within 300 s.
Two failed (5.56%, target at most 2%). Median press to ready was 22.745 s
(target below 15 s). Six reached ready in under 15 s. The ten ready episodes
came from season packs and had a lower median than the 24 ready films.

| Cold presses | Count | Failed | Median ready (s) | Ready p90 (s) | First playlist returned | Median to playlist (s) |
|---|---:|---:|---:|---:|---:|---:|
| All | 36 | 2 | 22.745 | 35.57 | 32 | 23.32 |
| Films | 25 | 1 | 23.99 | 36.38 | 23 | 24.61 |
| Episodes | 11 | 1 | 21.57 | 26.87 | 9 | 21.03 |

The historical clock starts at release lookup and ends at the first client
observation of `stream.ready`. Percentiles use successful observations for
each clock and inclusive interpolation. The driver asks for HLS at ready and
fetches the playlist once. Two presses reported ready but the playlist returned
HTTP 503 `TranscodePending` after 8 s, one film and one 16 MiB-piece episode.
The film's race partner won. The episode's original copy won. No retries or
frames were measured, so playback by five minutes is unknown for those two.
All 34 sessions were closed. The runner explicitly closed the first pending
session and then put session cleanup in a finally block for subsequent probes.

#### Comparisons by title and episode

The full 28 November run counted 37 presses, one failure and a 32.075 s median.
The same 41 jobs were presented in the same order. Five were already present
this time and were skipped. The active sets differ. The table uses only rows
counted in both runs for each comparison, including failures in the counts.

| Reference | Shared presses | Failures, reference → current | Overall median s | Film median s | Episode median s |
|---|---:|---:|---:|---:|---:|
| 28 November | 35 | 1 → 2 | 32.075 → 22.34 | 26.89 → 23.22 | 40.11 → 21.57 |
| Neon v2 cold | 22 | 0 → 1 | 11.205 → 23.15 | 9.78 → 24.76 | 12.39 → 21.57 |

Of 32 titles ready in both November and this run, 22 were faster this time.
Of 21 ready in both Neon and this run, five were faster. Only two of the
22 Neon matches started with the same copy, both episodes. The live Get & play
preference was `quality` when checked. All 11 matched films started with 2160p
copies, versus ten 1080p and one 720p in Neon. Median listed size rose from
1.86 to 79.57 GiB and median advertised seeders fell from 18 to 9. These are
release sizes, not bytes downloaded. On these films median lookup rose from
0.16 to 2.03 s and first add to ready from 7.80 to 19.65 s. The preference was
left unchanged. The previous preference is unknown. Copy selection and swarm
conditions prevent attributing these differences to the engine change.

#### Where the time went

On ready presses median lookup took 740 ms and the first add answered at
815 ms from the press. Measured from the add on ready handles, median metadata
time was 2,200 ms (33 observations), first bytes 6,600 ms (31), index 10,700 ms
(25) and head 15,850 ms (20). Median first bytes to ready was 9,300 ms (31).
The stages overlap and have different sample sizes. A partner won 15 of 34
decided races, so the handle's piece history can describe the initial copy
while another supplies the stream.

- The deadline engine listed all 43 direct probe adds. None was observed in
  qBittorrent. These counts exclude internal race partners.
- One film timed out after four adds. One copy received 2,827,679 bytes and
  its first opening piece stayed missing for 231.4 s, the worst recorded
  `gap_s`. The longest gap among ready handles was 36.1 s. This is a sampled
  wait on the same first missing piece. The engine separately logs a one-time
  warning per piece after ten seconds, which peaked at 10.4 s here.
- One episode exhausted three copies with zero bytes. None was labelled as a
  pack. The other ten episodes used packs. Only three ready episodes had
  observed direct-copy pieces of at least 8 MiB (8, 8 and 16 MiB). The
  run provides little evidence about the large-piece tail change in isolation.

#### Run and safeguards

The run used app 2e7cd1dc and engine 46598055 (image aac703ab8696) from
10:49 to 11:20 UTC, before the #629 engine rollout. A throwaway account
created with `create_user` made one cold press at a time. The probe removed
its own downloads and files after measurement and verified equality of the
two clients' hash sets after all 41 jobs and again after `delete_user`.
All 127 initial entries were restored. Preflight free space stayed at or
above 159.4 GiB. Peak sampled upload was 8.33 Mbit/s. No family requests were
observed in the activity checks. No playback preference or transfer settings
were changed.

The private evidence is in `~/.local/state/clearstream/getplay-astra-627/`.
Run `python3 -I bin/compare.py` there to recompute matched results using
the archived Day 27 sample, November results and Neon job list. The next
controlled test should fix the release and piece geometry while comparing
engine builds, and time playlist retries and the first decoded frame separately.

### When the first event playlist is still buffering

The two pending playlists in the 14 December re-measure were copied MKVs
starting at zero. The requests waited 8002.6 and 8001.9 ms. The episode
had 35,185,787 verified bytes at the front, above its 25,165,824-byte
floor. The film switched to its race partner, so the first copy's head
does not describe the winning copy. The logs do not give the keyframe
positions. The synthetic cases below reproduce one way this happens.

**Why the two answers could disagree.** The opening check used a byte
cushion and the container index. MP4 also had a first-segment check.
An MKV can meet its byte floor with a long interval between video
keyframes. When FFmpeg copies that video it needs a keyframe at least
two seconds into the first segment to close it. The next such keyframe
can be beyond the first gap. The verified-piece gate correctly keeps
FFmpeg waiting there.

For AVC in Matroska, `app/partial.py` reads SimpleBlock headers in the
verified prefix, using the video track number, timestamp scale and signed
offset from the cluster timestamp. FFmpeg measures elapsed time from the
earlier of the first audio packet and the first video keyframe. Only a
later video keyframe can close the segment. Multiple soundtracks with
an unknown selection or missing audio timing keep the usual byte rule. The opening must cover the closing keyframe block and the same
256 KiB read margin used for MP4. If the prefix ends before the closing
keyframe, focus advances one piece at a time. The existing floor remains
in effect. No new Cues download, sparse read or cached guess is required.

The scan stops at 4,096 elements or 128 MiB of file position and reads at
most 32 bytes per element. A probe indicating a required transcode,
unsupported layouts such as BlockGroup, or an exhausted scan keep the
usual byte rule. Readiness is still an estimate of available input.
Encoder load and an actual disk stall can delay the first playlist.

**Client contract.** While the first event playlist is still buffering,
`GET /api/media/hls/{session_id}/index.m3u8` keeps HTTP 503 with
`Retry-After: 1` and `Cache-Control: no-store`. The JSON body identifies
`reason=playlist_pending` and carries a retry message in `detail`. Retry
the same URL on the same session. Each request waits up to eight seconds.
An encoder that has exited on an I/O error before its first segment
cannot catch up. Its playlist and missing segments answer 404 with
`X-Clearstream-Ended: encoder` so the player starts a new session.
A conversion failure before output still gives 422. Session creation
conflicts and native VOD capacity limits keep their own meanings.

Installed web, Apple WebView and TV players already retry 503. Android
EVENT playback for downloads relies on Media3's existing retry handling.
Ship the NAS app and TV assets. No Android or opening engine rebuild
is required. TV now checks the session again after the one-second delay,
so Back during buffering cannot send another GET after the DELETE.

**Reproduction on a006d3ba, x86 desktop, Jetson offline.** Run
`python -m pytest -q tests/test_mkv_playlist_opening.py tests/test_d27b_partner.py`
in Python 3.12 with FFmpeg, ffprobe and libx264. The test generates two
42-second videos with 20-second keyframe intervals and serves them
through the real piece gate with a controlled availability map. Both
initial heads reported ready on base, then hit the eight-second playlist
timeout. The revised check waited for one additional verified piece in
each case. Both first playlists then contained a complete segment.

| Generated case | Initial verified head, bytes | Verified head at ready, bytes | Required bytes including margin |
|---|---:|---:|---:|
| 4 Mbit/s film, 4 MiB pieces | 8,388,608 | 12,582,912 | 10,460,124 |
| 16 Mbit/s episode, 16 MiB pieces | 35,185,787 | 51,963,003 | 40,332,058 |

**Round 2 regressions on 7cd4e5f6.** A third generated MKV has AAC
at 0 s, video at 0.521 s and a keyframe near 2.25 s. FFmpeg already
wrote a 1.750 s first segment with 8 MiB verified. Measuring from video
alone requested 9 MiB. The test checks the segment and the 8 MiB floor
through the same gate.

`test_installed_players_attach_to_one_session_after_pending` sends the
actual server response statuses through the repository's player harnesses.
To check installed clients, mount the a006d3ba versions of
`app/static/app.js` and `apps/tv-web/www/js/app.js` at those paths before
running the test with Node available. With 409 followed by 200, each of
web, Apple native HLS mode and TV requested two sessions. With 503
followed by 200, each attaches after two reads on one session.
The rendered cases in `tests/d33_reload_browser.cjs` and
`tests/d39_tv_player_dpad_browser.cjs` also check for page errors.

On 7cd4e5f6 an I/O exit before output returned 409 for the playlist and
503 for the missing segment. The TV Back test counted a second playlist
GET after cancellation. Both failures have dedicated regression tests.

The offline builder could not install FFmpeg from apt. The sandbox used
the cached 2e7cd1d runtime with the checkout's app and TV files copied
over it. Its Dockerfile and dependency files matched a006d3ba. All 166
tracked app and TV files matched the checkout by SHA-256 inside the image.
Run `scripts/sandbox/promises.sh --only 2 --slow-catalog 25` with the
candidate image, then repeat with `--deadline-engine --env CLEARSTREAM_GREEDY=true --env CLEARSTREAM_RACE=true`.

**Round 2 validation, x86 desktop, Jetson offline.** The Python 3.12
CI image passed 235 checks. Six FFmpeg-dependent cases skipped there.
The app image covered those cases in 13 passing checks. Its only skip
was the Node harness, which passed in CI and with the installed a006d3ba
bundles mounted. All 46 player tests passed in Node. The gzip and Brotli
budgets passed. Web is byte-identical to a006d3ba. Served TV JavaScript
fell from 38,981 to 38,978 bytes gzip and 35,129 to 35,114 bytes Brotli.
Both rendered retry tests passed without page errors. Promise 2 passed
3/3 in each configuration. Two earlier flags-off attempts hit the
300 s per-play limit waiting for a browser slot. The second was stopped
after that timeout. The full rerun used the same image and checks.

These press-to-first-frame times in seconds exclude the rights prompt.
The desktop was busy in both runs. They establish playback with synthetic
media and do not measure a production speed change.

| Configuration | Main | Delayed Chrome | Delayed WebKit |
|---|---:|---:|---:|
| Deadline engine, greedy and race enabled | 7.69 | 15.23 | 14.34 |
| Defaults, flags off | 5.18 | 13.37 | 12.87 |

**Round 3, an encoder that keeps exiting before playback.** A 503 still
waits on the same encoder. When the server answers 404 with
`X-Clearstream-Ended: encoder`, a download can restart twice. If three
encoder stops arrive without a `playing` event, web, Apple native HLS mode
and TV close that session and offer **Try again**. A picture resets the
count. A manual retry starts a fresh attempt at the saved point on web
or the current load position on TV. No conversion, damage report or
replacement download follows from these stops. This limit is independent
of slow responses, ordinary network reconnects and the repair rules for
finished files.

With every first playlist returning that 404, a9a15970 started 44 sessions
per player in ten simulated minutes. The updated players stop at three.
The harnesses then switch to a healthy playlist and exercise a manual
retry. Only that action starts session four. Run
`node --test tests/d5_playback.cjs apps/tv-web/tests/encoder.test.js`.
The rendered regressions in `tests/d33_reload_browser.cjs` and
`tests/d39_tv_player_dpad_browser.cjs` serve the same response header.
Both opened an unsolicited fourth session on a9a15970. Both now focus
**Try again** without page errors, and clicking it plays the generated
clip on web. Both rendered 503 cases still pass.

Deploy the NAS app with its web and TV assets. Existing tabs need a
reload to pick up the restart limit. No engine or Android build is
required. The API keeps the round 2 contract for installed players.

**Round 3 validation, x86 desktop, Jetson offline.** The served web
bundle went from 169,864 to 169,823 bytes gzip and 141,898 to 141,801
bytes Brotli. TV went from 38,978 to 38,910 and 35,114 to 35,080
respectively. Web reuses the existing buffer measurement and start error
panel, with single-use retry intervals inlined at their previous values.
TV initializes optional session fields when needed. No budget increased.

On the first Promise 1 run, Chrome passed and WebKit stopped answering
3.3 s after the press. The kit classified the 203% CPU and busy
`llvmpipe` threads as the [known software GL hang](KNOWN-FLAKES.md).
The same image passed the full rerun, with 0.0 s stopped and 0.0 s of
spinner in both engines. First fragments came 0.7 s after release on
Chrome and 1.7 s on WebKit. The gate runs used `--wait-slot 3600`.
Promise 2 with the 25 s catalog delay passed all six playback checks.
Press-to-frame seconds exclude the rights prompt and use generated media.

| Configuration | Main | Delayed Chrome | Delayed WebKit |
|---|---:|---:|---:|
| Deadline engine, greedy and race enabled | 4.85 | 14.54 | 13.79 |
| Defaults, flags off | 4.86 | 13.09 | 11.91 |

The isolated Node run passed 670 tests. All 13 skipped Chrome cases
passed separately on the desktop. The TV compatibility checks used
the lockfile's Acorn 8.19.0. The same cached runtime method as round 2
verified 166 tracked application and TV files by SHA-256.

**Round 4, a retry panel owns the next start.** When an encoder stops
after playlist preflight but before the first frame, Apple native HLS
can report a network error. The player now checks the current session's
`/stats` first. An encoder exit counts toward the three-start limit.
A duplicate code-2 event for that load does not spend another attempt.
An ordinary outage retains the existing startup and mid-play retry rules.

The player token stays valid behind the error panel, so token checks
alone still let a lock-screen seek start a session. Web and TV now
check whether the viewing can continue at load and recovery entry.
TV also clears the pending remote seek on the third exit and ignores
late playback events until **Try again**. Web checks the load number
on asynchronous replies. The counter still resets on `playing`.

Run `node --test --test-name-pattern='terminal gate' tests/d5_playback.cjs apps/tv-web/tests/encoder.test.js`.
On f548ce21 the DOM tests recorded five sessions for Apple startup
and four each for web and Apple Media Session seeks, a queued TV seek
and a late TV error. Each test checks the session count after 30 more
seconds on the simulated clock. The Apple test uses the native HLS mode
in the harness, without a physical iPhone.

**Round 4 validation, x86 desktop, Jetson offline.** All five cases
stopped at three sessions. The broader player suite initially caught a
duplicate native error consuming two attempts. With one probe per load
the suite passed 690 checks, including the native diagnostic limit.
All 13 Chrome cases skipped in the isolated run passed separately on
the desktop. Two TV runs were stopped when another browser was admitted
during the run. The remaining files passed after reacquiring the slot.
The four rendered playlist and retry checks passed with no page errors.

The served gzip and Brotli budgets passed without a change to the limits.
Web measured 169,765 and 141,748 bytes, down 58 and 53 from round 3.
TV measured 38,897 and 35,051 bytes, down 13 and 29. Single-use web
thresholds keep their previous values inline. TV sets optional player
fields on first use. The sandbox image matched all 166 tracked app and
TV files. Ship the web and TV assets with the NAS app.

The first Promise 1 run passed WebKit. Chrome logged a nonfatal
`bufferStalledError` with 23.7 s buffered. Its spinner was visible to
the harness from 14.186 to 14.196 s. That 10 ms interval failed the
gate even though the summary rounded it to 0.0 s. On the same image
the full rerun passed both browsers with zero measured stops and zero
spinner time. After network release, Chrome received its first fragment
in 1.1 s and WebKit in 2.0 s.

Promise 2 passed all six cases with `--slow-catalog 25`. All Promise
runs used `--wait-slot 3600`. The values below are press-to-first-frame
seconds on generated media, excluding the rights prompt. The host was
busy in both runs. These times measure the sandbox playback checks only.

| Configuration | Main | Delayed Chrome | Delayed WebKit |
|---|---:|---:|---:|
| Deadline engine, greedy and race enabled | 4.53 | 15.70 | 14.12 |
| Defaults, flags off | 5.19 | 13.54 | 11.74 |

**Round 4 merged with 315784a6 (#626).** The Promise results above
belong to 82d4e7b5 before the merge. The combined TV player retains
the account-specific resume key and session generation from #626.
The D-pad harness uses named scenarios for pending playlists and
encoder exits alongside the existing save and clock cases. Run
`node --test tests/d39_tv_player_dpad_browser.cjs` with Chrome.
All 33 cases passed, including credential refresh and pending writes
across Back, account changes and reconnects. The isolated TV suite
passed 472 checks with 12 browser skips. All nine targeted player
checks passed on the combined code.

The first combined TV bundle was 6 bytes over its Brotli limit.
Both the restart decision and queued events now use the same
`inactive()` check, and the one-minute skip uses its unchanged value
inline. The final TV bundle is 39,771 bytes gzip and 35,810 Brotli,
81 bytes larger in each encoding than 315784a6. That leaves 82 and 4
bytes respectively under the unchanged limits. Web is 171,070 bytes
gzip and 142,884 Brotli. Run `python scripts/perf-budget.py` with
Brotli installed.
