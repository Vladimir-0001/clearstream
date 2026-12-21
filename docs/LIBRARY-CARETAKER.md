# Library caretaker

Day 31 (2026-12-03/04), slice 1. The library keeps itself playable and tidy, and nobody has to ask. The owner said:

> "one of the no fuss admin things is file fixing like we don't want files that are gonna skip and jump nobody does so
> have the server learn normal use case and adjust to when normal downtime window is expected and auto dedupe prefers
> full files at higher quality and preferd cs default language … i also don't want it to be locked down it should be
> easly customized in settings but not necessary for simple use maybe even add riptide configuration or quick settings
> like prefer size prefer seeders prefer x"

Code: `app/caretaker.py` (the service), `app/routers/caretaker.py` (`/api/caretaker`, administrator only),
`app/static/caretaker.js` (the Settings card, lazy), and `app/releases.py` (`PREFERENCES`, `prefer`, `group`'s
`prefer`/`language`). Tests: `tests/test_d31_caretaker.py`. It builds on [LIBRARY-HEALTH.md](LIBRARY-HEALTH.md).

## What happens by itself

Every 5 minutes the caretaker looks once (`Caretaker.tick`):

1. It notes whether anyone is present (below), whatever its settings are.
2. When it is on, it deletes the set-aside copies whose Undo time has run out (`purge`).
3. In the quiet hours, and only while nobody is watching (`health.busy`), it fixes files and then tidies duplicates.
   It does at most 3 actions per look, with a 5 s pause between them.

It starts with the other qBittorrent automation, so beta runs without it. The Get & play preferences take effect at
every start, beta included (`main.lifespan`).

### Quiet hours

- **What is counted.** One presence bit per hour: was anyone active (a player session, a saved position, any account
  seen in the last 5 minutes)? These go into 24 counters, one per UTC hour: hours seen and hours with someone present.
  Every day the counters decay by 27/28, so the last few weeks count most.
- **First start.** The first start reads the times in `player_starts` and `user_playback` from the last 28 days.
  Each hour that had a start or a save counts once. A binge's hundred saves in one hour is still one hour.
- **The window.** The quiet hours are the 4 hours in a row with the lowest share of present hours (`window`). Among
  equal windows it takes the one nearest 03:00.
- **Before it has learned.** Until every hour has been seen on 7 days, the default is 03:00–07:00 in the household's
  time. The container runs on UTC (production's `TZ` is `Etc/UTC`). So the first time the administrator's Settings
  card opens, it sends the browser's UTC offset once (`utc_offset`).
- **Override.** The administrator can set their own hours (Customize → "Use my own quiet hours"). They are kept in
  UTC hours, so after a daylight-saving change they are an hour off until set again.

### Files that skip or jump (`fix_pass`, `repair_plan`)

The evidence comes from Library health's stored result, the spots players reported (`media_damage`, the ones everyone
may see), and a new timestamp look (`timestamps`). The timestamp look reads the first video stream's packet decode
times at 10/50/90 % at low priority, once per file, and is stored as `$.timestamps` in the file's health result, the
way `$.subtitles` is.

| Evidence | Plan |
|---|---|
| Picture or sound missing: `bad` empty, unreadable, no duration, truncated, too small, stream ends or gaps, many decode errors | **replace**: fetch another copy |
| The data is there, but a few decode errors (warning), a player-reported spot, or decode times going backwards | **remux**, if the file is `.mkv`/`.mp4`/`.m4v`/`.webm` and has not been remuxed before; otherwise replace |
| Warnings that don't make a film skip (silent credits, a second soundtrack's gap, no sound track in a video that has none) | nothing |

- **remux.** FFmpeg runs `-fflags +genpts -map 0 -c copy` into a dot-named file beside the original. The indexer
  never lists dot names. The new file goes through Library health's full `check`. It is swapped in only when it is
  no worse: same or better status, no new issue, length within 1 %, and nobody started playing meanwhile. The
  original goes to the holding folder with Undo, as below. The library row is refreshed (`index_file`), so the file
  is checked again.
- **replace.** It fetches a copy the way Follow does: `follow.pick_release`, well shared, not another year, not the
  same release name. The copy is added as the administrator's download, with the submission kind `caretaker`.
  Limits: one in any 20 hours (counted in the database, so a restart doesn't reset it), and the same file is not asked
  for again within 7 days. On a read-only library (production) a remux can't be written, so its plan becomes another
  copy. Once the new copy is checked whole,
  the duplicate pass sets the broken one aside, because "complete" ranks first.

### Duplicates (`dedupe_pass`)

- **Same title.** Two files are the same title when their names say the same film and year, or the same show,
  season and exact episodes (`copy_key`: `library.file_identity` plus `watch.file_episodes`). A film without a
  year in its name is never grouped.
- **Same cut.** The copies must also be about the same length: within 5 % for a film and 15 % for an episode
  (`same_cut`). An extended cut is not a duplicate.
- **Checks first.** Every copy needs a current Library health result. A group is left alone until all its copies
  are checked.
- **Ranking.** Copies are ranked by the administrator's order (`rank`). The default is:
  1. complete;
  2. higher resolution (2160/1080/720/SD, by width or height);
  3. the most of the household's languages as audio or full subtitles (`health.member_languages`: every account's
     language, never which account);
  4. more picture: more data per second (`picture`, day 31);
  5. smaller.

  The library id breaks a last tie.
- **Keeping one.** When no copy is complete, nothing moves, and the fix pass comes first.

Production on 12-03, read-only: 387 videos. By name, about 10 groups have more than one copy, with about 12 GB in the
extra copies. That is a rough name match done for this doc; `copy_key` is stricter. 367 of the 387 files are still
listed by a stopped download in qBittorrent.

### Set aside, never deleted at once (`set_aside`, `undo`, `purge`)

This keeps the rule "no automatic clean-up deletes a file the library points at" (ROADMAP Lead decisions, 2026-11-28):

- The copy moves into `<library root>/.clearstream-removed/<action id>/`. The indexer skips dot folders. There are two
  routes (`_route`, round 2):
  - **qBittorrent moves it** when a finished download lists that file alone (`set_location`). Production mounts
    `/downloads` read-only in the app (OPERATIONS.md, SECURITY.md), but qBittorrent can write there, and the download
    keeps pointing at its file, so Downloads never shows an error. Nothing is removed from qBittorrent.
  - **The app renames it** when no download lists it. This happens only on a writable root, and only when the file
    is on the root's own disk. It is always a rename, never a copy.
  - Otherwise the copy stays. One "can't be set aside here" row is kept per file, and the card counts these files in
    one line.
- Its library row goes (only its own). Each account's resume point moves to the copy that was kept; where an account
  has one on both copies, the newer one wins.
- Undo is the administrator's own act and moves the file back by the same route. From then on the caretaker leaves
  that file alone (no dedupe, remux or new copy) until the administrator presses **Tidy again** (round 2, B1).
- `purge` deletes a copy `keep_days` after it was set aside (today's setting: 14 by default, 3–60 in Settings, 1–90 in
  the API).
  - A copy qBittorrent moved goes with its download (`delete_files=True`), but only while that download's file is the
    one in the holding folder.
  - A root that isn't mounted is left for later.
- Undo checks the destination before and after claiming the action. A new arrival leaves the held copy
  available for another try. Only a remux may have a file in the way. The caretaker verifies the recorded
  file version, moves it to a private name and verifies it again before discarding it. An old stamp with
  only size and modification time cannot authorize deleting the output or purging its held original.

### Never what someone is watching (`kept_because`)

A copy stays as it is when any of these is true:

- the administrator put it back with Undo (until Tidy again);
- a player session has it now;
- any account saved a position on it in the last 6 hours;
- a download that lists it is unfinished;
- that download has no folder of its own;
- it is one of several files in a download (a season pack: slice 1 leaves packs alone, round 2, S6);
- it is in two downloads;
- qBittorrent can't be asked;
- right before the move (round 2, B2 and S5), it is the same file as the copy kept (the same `st_dev`/`st_ino`:
  nested roots, a folder mounted twice, a hard link), or either file on disk no longer matches its checked size and
  mtime.

The remux checks "playing" and the file on disk again right before the swap. Before each file, both passes check
again that it is still the quiet hours, that nobody is watching and that no account is active. The ffprobes are
capped at 20 a pass and 120 a night (round 2, S4).

## Settings → Library caretaker (administrator)

The card sits in the Server group, after Services. `settings.js` lazy-imports `caretaker.js` there, so app.js didn't
grow. Members never load it, and the API answers them 403.

- **Default view:** the switch "Look after the library by itself" (on by default); the quiet hours in one line
  ("Usually quiet 03:00–07:00; maintenance runs then", or "Learning when your household is quiet…"); and "What it did
  lately" (8 rows, with Undo while it can be undone, and Tidy again on a file that was put back). Under them, one
  line: "3.0 GB set aside: removed copies wait 14 days for Undo, then are deleted." Then "Freed X so far." once
  copies have been purged, and "N extra copies can't be set aside: Clearstream can't move them where they are."
- **Customize** (closed): your own quiet hours, how long removed copies are kept, "Which copy to keep" (an ordered
  list with Move up), "Fix files that skip or jump", "Remove extra copies".
- **Get & play preferences** (closed; the owner's "riptide configuration"): Balanced (the default), Prefer smaller
  files, Prefer more sources, Prefer best quality, and "Prefer copies in <household language>".

### Get & play preferences (`releases.group`)

These are weights on the existing ranking, not a new engine. They are server-wide: search sessions and their rankings
are shared between accounts, so a per-account ranking would split them. That is why the language is the household's.

| Choice | Effect |
|---|---|
| Balanced | Today's rule, unchanged. `test_balanced_is_todays_ranking` pins `group()`'s answers for 60 varied sets to 5f9a9bd's, by digest. |
| Prefer smaller files | 720p before 1080p for the Recommended tier. Within a tier, still the smallest. |
| Prefer more sources | Within a tier, the most seeders first. Get & play's order tries the most shared first. |
| Prefer best quality | The best resolution (4K first), the biggest file of it. A slow lead never gives way to a lower tier. |
| Prefer copies in our language | A copy tagged with the household's language counts as watchable and goes first in its tier. English adds nothing, because an untagged copy already counts as English. |

## Validation (2026-12-04 UTC)

- `tests/test_d31_caretaker.py`: 31 passed in CI's image (`--ci`), and 33 with FFmpeg 5.1 (`pytest-ffmpeg51.sh`
  without `--ci`). The two FFmpeg tests are a real remux with swap and Undo, and timestamps going backwards in a
  joined TS. On 5f9a9bd the file fails to import (`cannot import name 'caretaker'`).
- Alongside it, the privacy manifest, releases, copy rank, catalog ranking, d28 clean-up, accounts and perf budget
  tests: 145 passed, 2 skipped (the FFmpeg ones under `--ci`).
- FFmpeg 5.1 prints `126000,` (a trailing comma), where 4.4 prints `126000`. Matroska's first packets after a seek have
  no decode time on both. `broken_times` reads the first field and counts missing times only after the first timed
  packet.
- Hands-on: a checkout sandbox, Chromium at 1280 px and 390 px, as the administrator:
  - the card, both disclosures, a preference change, Move up, and an Undo whose file was gone (the toast "The
    removed copy is gone.");
  - no horizontal overflow, and no console errors but that 409;
  - the member page drew no card, never requested `caretaker.js`, and got 403 from `/api/caretaker`.

  Screenshots are in `~/.local/state/clearstream/caretaker-d31/`, not in Git. The first run showed the default as
  "22.00–02.00". That is the UTC container's 03:00, which led to `utc_offset`. It also showed oversized radio buttons
  (the global radio style), so the preference became a select.
- Node suite, whole: 1,854 of 1,859 passed while the host load was about 14 from other teams. The 5 failures were
  player-harness timing tests (`d24_first_reload`, `d28_ui_responsive`, `d30_r11_area12`). On a rerun alone, a
  different 2 failed. `d28_ui_responsive` and `d24_first_reload` then passed 2 of 2 both on base and on this tree.
  None of them touch settings.js's Server group.

## Known limits and next steps

- **Health page.** The self-healing admin team's lazy Health page can mount the card's default export
  (`caretakerPanel({ h, api, panel, toast })` in `caretaker.js`) as it is. "What it did lately" also fits there as a
  feed (`GET /api/caretaker` → `lately`).
- **Quiet hours for other work.** Only the caretaker's own work waits for the quiet hours. Library health's old-version
  sweep and the subtitle fit pass (a whole-file read) could ask `caretaker.quiet` + `in_window` too.
- **Season packs** are left alone in slice 1. Next: set aside one episode of a pack by setting its file priority
  to 0 and moving it, or wait until every file in the pack is a duplicate.
- **Remux on production** can't happen: the app can't write to `/downloads`. It would need the self-healing team's
  host helper or a qBittorrent-side step.
- **No re-check of torrents.** A qBittorrent recheck could repair disk-level damage in a file that is still listed.
  It isn't tried; the plan goes straight to another copy.
- **Per-account Get & play preferences** need per-account ordering after the shared ranking (`entertainment.play_order`).
- **Real night on production.** A merged build's first quiet window should be watched: `caretaker set a copy aside`
  and `caretaker kept a copy` in the logs, and the card.

## Review (merge desk, 2026-12-04, on 652089d2): open before merge

A strict independent review of #379, with throwaway probes against the real code. Verified fine: no delete
path outside the purge (moves are `os.rename` only; EXDEV raises, no copy-and-delete), the keeper checks, the
remux temp file in the same folder and the play check right before the swap, resume points kept by the
(root_index, rel_path) UPSERT, admin-only routes with CSRF and `extra="forbid"`, quiet-hours privacy (counters
only), the idempotent migration, and Balanced byte-identical (the 60-set hash recomputed on 2fec566d). Open:

- **Blocker B1: Undo doesn't stick.** Undo re-indexes the copy; once Library health checks it, the next quiet night
  ranks the group the same way and sets it aside again (probed), and 14 days later it can be purged. Remux Undo
  likewise: the path stays in `remuxed`, so the next plan is `replace`. Keep a `restored` row for (root_index,
  rel_path) as a standing reason to leave that file alone in `kept_because` and `fix_pass` until the administrator
  clears it.
- **Blocker B2: keeper and loser can be the same file.** With nested roots (`media_roots=[downloads,
  downloads/Films]`) or a folder bind-mounted at two paths, one file has two rows; the tie sets the only copy aside
  and the purge deletes it (probed). `config.py` dedupes roots by exact path only. Right before `set_aside`, stat
  both: skip on the same `(st_dev, st_ino)`, or unless the keeper is a regular file whose size and mtime match its
  row (this also covers S5). Hardlinks lose nothing but the card says "freed".
- **S1: a remux swap that fails between its two renames** leaves the library path empty, the original in
  `.clearstream-removed/N/`, the action `failed` with no hold and no Undo, invisible (ENOSPC probed; a kill leaves a
  `moving` row). In the `except`, rename the held file back when `path` is missing; at start-up reconcile `moving`.
- **S2: one failed move stops the pass every tick.** EXDEV/EROFS raises out of `dedupe_pass`, logs a new `failed`
  row each tick and never reaches later groups; on root 0 the torrent is removed from qBittorrent before the move.
  Catch per loser and skip it; check the root is writable and on the hold folder's device before releasing downloads.
- **S3: in a non-English household a dead copy in its language leads its tier.** `mine()` sorts ahead of the
  understood / zero-seeder / weak fields (`releases.py` `_pick_order`, `_play_key`): with French, the 1080 tier's lead
  was a 0-seeder French copy and the pick fell to 720 English (probed). Move `mine` after those fields.
- **S4: the passes don't re-check the quiet window or presence inside their loops**; the first night's fix_pass
  ffprobes every unchecked file (`limit` counts fixes only) and can run past 07:00; only `health.busy` stops it
  (not browsing, Get & play or direct `/stream`). Check `in_window` and `_seen_lately` per row; cap probes per tick.
- **S5: "changed since its check" compares the database only** (`_current`); nothing stats the file before a move.
  The stat in B2 fixes it.
- **S6: one duplicate episode removes a whole season pack from Downloads** (`qbit.delete([pack], False)`, probed).
  Skip a loser whose download is a multi-file torrent until every file in it is a duplicate.
- Nits: purge marks an unmounted root's file `purged` (skip when the root isn't a directory); `purge_after` is fixed
  at set-aside while the card says "wait {keep_days} days"; purge on wall-clock time; "Freed X" counts held copies;
  a killed remux leaves the hidden `.X.caretaker.mkv` (clean at start-up; fsync before the rename);
  `replaced_tonight` is in memory and resets at UTC midnight; JS `Math.round(-3.5)` vs Python `round` for half-hour
  zones, and `utc_offset` captured once (DST); sidecar `.srt` files left behind; `_move_progress`'s `UPDATE OR
  IGNORE` drops a newer resume point and the cascade drops finished/damage rows, not restored by Undo; direct
  `/stream` play registers no session; the 422 says "isn't one we know" for a known key with a bad value.
- Not determined: production's media roots (overlap or read-only: how exposed B2/S2 are) and household language
  (S3); whether health stores `unreadable` for a disconnected root (a nightly `replace`?).

### Round 2 (the caretaker team, 2026-12-04, on 0e0710e5)

Production, read-only (counts and facts only):
- one media root, `/downloads`;
- mounted **read-only** in the app (fuseblk, `ro`; deliberate, OPERATIONS.md and SECURITY.md);
- no nested or overlapping roots;
- household language `en`.

So B2 was not reachable on production. S2 was reachable on every single move: round 1 would have removed the download
from qBittorrent and then failed the rename with EROFS. Round 2 therefore moves through qBittorrent itself.

- **B1** (`left_alone`, `kept_because`, `fix_pass`, `tidy_again`, `POST /api/caretaker/again/{id}`): a `restored` row
  leaves that file alone for every pass. The card offers "Tidy again".
  `test_undo_sticks_through_later_nights_until_tidy_again` and `test_a_remux_undo_sticks_too`.
- **B2 and S5** (`same_file`, `changed`, `_identity`): both files are stat'ed right before the move; the same
  `(st_dev, st_ino)`, or a size or mtime that no longer matches its check, means nothing moves. The fix pass stats
  too. `test_the_same_file_twice_is_never_set_aside` (nested roots and a hard link) and
  `test_a_file_changed_on_disk_since_its_check_stays`.
- **S1** (`remux`, `reconcile`):
  1. the action is recorded before FFmpeg starts;
  2. the fresh file is fsynced;
  3. the original leaves first and is held, so Undo exists;
  4. then the fresh file is renamed in;
  5. any failure puts the original back;
  6. at start-up, `reconcile` returns a copy left `moving` and removes only a verified remux temporary file.

  `test_a_remux_swap_that_fails_puts_the_original_back` (ENOSPC) and `test_reconcile_after_a_kill_puts_a_moved_copy_back`.
- **S2** (`_route`, `Leave`, `_skip_once`): qBittorrent moves its own files and nothing is removed from it; the move
  comes first; a read-only or other-disk target gives one `skipped` row; any failure is caught per copy.
  `test_a_copy_that_cant_be_set_aside_is_said_once_and_the_pass_goes_on` and
  `test_dedupe_keeps_copies_in_unfinished_downloads_and_moves_finished_ones_through_qbittorrent`.
- **S3** (`releases.group`): the language comes after "watchable, alive, well shared" in both the tier order and Get
  & play's order. `test_the_households_language_never_outranks_a_live_copy`. Balanced in English is still the
  5f9a9bd digest.
- **S4** (`_still`, `PROBES_PER_TICK`, `PROBES_PER_NIGHT`): `test_the_passes_stop_when_the_quiet_hours_end_or_someone_comes`.
- **S6:** packs are skipped (the decision, ROADMAP row of 2026-12-04). `test_a_season_pack_stays_in_downloads`.
- **Nits:**
  - **Done:**
    - the purge skips a root that isn't there;
    - the purge uses today's `keep_days`, as the card says;
    - "Freed" counts only purged copies, and held copies are a separate number;
    - a verified remux temporary file is removed at start-up, and the fresh file is fsynced,
    - the replace limit is kept in the database;
    - the half-hour offset uses JS rounding;
    - `utc_offset` is sent again after a clock change;
    - the newer resume point wins;
    - the 422 says "That value doesn't fit the … setting";
    - the row words moved to the server (`caretaker.SAID`), which paid back the round's bytes: caretaker.js is 2,529
      gzip (round 1: 2,628).
  - **Left, with reasons:**
    - sidecar `.srt` files stay beside where the file was;
    - Undo doesn't bring back the finished and damage rows that cascaded away (a fresh check re-creates the health
      result);
    - direct `/stream` play registers no session, which the 6-hour resume rule covers for the players that save;
    - purge on wall-clock time.

Checks:
- `tests/test_d31_caretaker.py`: 41 passed and 2 skipped in CI's image, and 43 passed with FFmpeg 5.1.
- The neighbouring set (privacy manifest, releases, copy rank, catalog ranking, d28 clean-up, accounts, perf budget):
  155 passed and 2 skipped.
- The round's 10 new tests all fail on 0e0710e5. For S3, S5 and S6 that is the behaviour itself; B1, S1 and S4 also
  call APIs renamed this round.
- Hands-on in a checkout sandbox at 1280 and 390 px: Tidy again cleared its row, the skipped line showed, and a
  member still got 403 with no `caretaker.js` request.

## Re-review of round 2 (merge desk, 2026-12-04, on 09a2fcba): open before merge

Seven fault-injection probes against the real `app/caretaker.py` (a scratch copy; nothing in production touched).
Passed: B2 (`(st_dev, st_ino)` plus both stamps right before every move, either route; a failed stat moves nothing;
both containers see the same `/downloads`), S2, S3 (English byte-identical; other languages after watchable, alive,
well-shared), S4-S6 except S-d; B1 passes except N2; S1 passes except S-a and S-c. The qBittorrent route: `setLocation`
to `/downloads/.clearstream-removed/<id>` only for a finished single-file torrent of exactly that file; done when the
file is at the hold path and gone from the library path; the purge deletes with files only a held, expired copy whose
torrent still points at the held file; nothing restarts qBittorrent. Open:

- **Blocker N1 (production): a skipping file can beat the copy fetched to replace it, so the fetch repeats weekly.**
  Dedupe counts a copy complete with broken timestamps or warning-level `decode_errors`/`played_damage`; on the
  read-only root every skipping file takes "fetch another copy", the fresh copy ties on complete, tier and language,
  and the smaller one wins (probe P4: the fresh `WEB` copy was set aside). Complete only when
  `repair_plan(result, spots, False, suffix, timestamps_broken)` is `None`.
- **Blocker N2 (production): Undo during the five-minute purge deletes the copy being restored.** The purge runs each
  tick outside the caretaker's lock and Undo isn't under it; the purge, holding an earlier list, still sees the
  torrent at the held file and deletes it with its files (probe P5: row `purged`, Undo `TimeoutError`, file gone);
  the rename route has the same race. Undo: `UPDATE … SET state='restoring' WHERE id=? AND state='held'` and require
  one row changed; purge: `state='purging' WHERE state='held'` before deleting; run Undo under the lock.
- **S-a: a qBittorrent move that outlives 300 s, or fails in reconcile, strands the copy** as `failed` in the hold
  folder: no Undo, never purged (P2; P2b for remux on a writable root drops the only copy from the library; P6
  reconcile with qBittorrent down). Keep it `moving` and resolve it each tick by the torrent's hash: in the hold
  folder → `held`; back in place → `failed`.
- **S-b: Undo after a person removed the download (or qBittorrent lost the move) can never succeed** and the copy is
  never purged: `setLocation` on an unknown torrent, a 300 s wait, an uncaught `TimeoutError` → 500 (a 524 through
  Cloudflare). Look the torrent up first and require its file is the held one; else rename back on a writable root,
  else a 409 ("its download was removed in qBittorrent").
- **S-c (writable roots only): a crash between marking the remux `held` and the swap purges the original** after 15
  days (P1; reconcile looks at `moving` only; the hidden temp stays). Purge a remux's held original only when the
  library path exists and matches the `made` stamp; reconcile `held` remux rows with an empty library path.
- **S-d: dedupe re-probes from the first group every tick**, re-probing groups that can never be tidied (left alone,
  packs, read-only skips); the 120-a-night cap is spent by the fix pass first, so later groups are never reached.
  Cache probe facts per (id, size, mtime) and skip decided groups until something changes.
- Nits: playing a held torrent's file from Downloads may re-index the hidden copy (`indexer.py` doesn't skip dot
  folders); Downloads lists the held torrent as finished, so "remove with files" there ends its Undo; `setLocation`
  turns off automatic torrent management and Undo doesn't restore it; empty `.clearstream-removed/N` folders stay on
  the read-only root; a re-index error after the move back leaves the row `held`; "Tidy again" on a remux plans
  another copy (say so); `skipped` never goes down; "part of a season download" is said for a film with a sample or
  .nfo; after a crash between swap and stamp, Undo says "Another file is in its place".

### Round 3 (the caretaker team, 2026-12-04, on fb7e2fd0)

- **N1** (`dedupe_pass`): a copy is complete only when `repair_plan(result, spots, False, suffix, timestamps_broken)`
  is None. A copy with broken timestamps, warning-level decode errors or a player-reported spot never beats the copy
  fetched to replace it. `test_a_skipping_copy_never_beats_the_copy_fetched_to_replace_it` covers all three, P4's
  case included.
- **N2** (`_claim`, `_moves`): every change to a held copy is a conditional transition. Undo moves `held` →
  `restoring`, the purge moves `held` → `purging`, and each acts only if it won. Undo, the purge and `settle` also
  take turns on one short lock (`Caretaker.moves`). It is not the passes' lock, so an Undo never waits minutes behind
  a remux. `test_undo_racing_the_purge_never_loses_the_copy` (P5's interleaving: the purge arrives while Undo waits on
  qBittorrent) and `test_undo_and_the_purge_act_only_on_a_transition_they_won` (either route).
- **S-a** (`settle`, each tick and at start-up; `reconcile` now calls it):
  - A qBittorrent move that outlives `MOVE_WAIT` stays `moving`, and its library row stays.
  - Each tick it is resolved by the download's hash: held file → `held` (Undo); back in place → `failed`; download gone
    → `lost` if the file is held, else `failed`; qBittorrent unreachable → asked again.
  - A remux's original that reaches the holding folder by a slow move is sent back.
  - An Undo whose move back outlives its wait stays `restoring`, and `settle` finishes it.

  `test_a_slow_qbittorrent_move_stays_moving_and_settle_finishes_it`.
- **S-b** (`undo`): a qBittorrent copy is looked up first. If its download is gone, or no longer at the held file:
  - on a writable root, the file is renamed back;
  - otherwise the answer is a 409 at once ("This copy's download was removed in the downloader, so it can't be put
    back."), and the row becomes **`lost`**. A lost row has no Undo and is never purged: its file now belongs to the
    downloader, and the person who removed the download can delete it there. The card says "Its download was removed
    in the downloader".

  The purge does the same for an expired copy whose download is gone on a read-only root.
  `test_undo_after_its_download_was_removed_answers_at_once` (with a 600 s `MOVE_WAIT`, it answers in under 30 s).
- **S-c** (`settle`, `_remux_in_place`): a held remux original whose library place is empty is put back, and the row
  is failed. The purge deletes a remux's original only while the remuxed file it made (`made`) is in place.
  The caretaker records a checked temporary output before the swap and its published version just after
  the swap. A crash between publication and recording leaves both files for inspection.
  `test_a_crash_between_the_remux_renames_puts_the_original_back`.
- **S-d** (`Caretaker._facts`, `Caretaker._decided`): probes are kept by (id, size, mtime). A group that can't be
  tidied (another cut, no whole copy, left alone, a pack, two downloads, the same file, can't be set aside here) is
  skipped until one of its copies changes. Reasons that pass by tomorrow (playing, still downloading, downloads unknown)
  don't settle a group. `test_groups_that_cant_be_tidied_arent_probed_again_until_they_change`.
- **Nits:**
  - **Done:**
    - `index_file` never lists a file in a dot folder, as the scan never does
      (`test_the_indexer_never_lists_a_held_copy`);
    - a failed re-index after Undo no longer leaves the row held;
    - the skipped count covers only files still in the library;
    - `made` is filled in after a crash.
  - **Left, recorded here:**
    - `setLocation` turns off qBittorrent's automatic torrent management for that download, and Undo doesn't turn it
      back on;
    - Downloads lists a held copy's download as finished, and removing it there with its files ends that copy's Undo
      (the row becomes `lost` at the next Undo or purge);
    - empty `.clearstream-removed/N` folders stay on a read-only root (qBittorrent doesn't remove them);
    - "Tidy again" on a remux plans another copy, because the file still skips;
    - "part of a season download" is also said for a film whose download has a sample or `.nfo` beside it, so slice 1
      leaves that film alone too.

Checks:
- `tests/test_d31_caretaker.py`: 49 passed and 2 skipped in CI's image, and 51 passed with FFmpeg 5.1.
- With the neighbouring set (privacy manifest, releases, copy rank, catalog ranking, d28 clean-up, accounts, perf
  budget, media, indexer trigger): 195 passed, 2 skipped.
- On 09a2fcba, 7 of the round's 8 new tests fail for the reason each names. The race test fails there with P5's
  result: the purge deletes, then Undo raises `TimeoutError`. The transition test passes there and is labelled a guard.
- Balanced in English is still the 5f9a9bd digest.
- No UI change this round: caretaker.js, settings.js and app.js are as the desk left them. caretaker.js is 2,538 B
  gzip against its 2,588 budget.
- The privacy manifest classifies `Caretaker._facts` (household, `[library file]`) and `Caretaker._decided` (server).

## Re-review of round 3 (merge desk, 2026-12-04, on 119a6898): open before merge

Fault-injection probes on a scratch copy, with a fake qBittorrent that moves the way the real one does: a
`setLocation` shows state `moving` and keeps the old `content_path`/`save_path` until the move job ends. Passed: N1 (P4
on the qBittorrent route: the skipping copy goes, the fresh one stays, a second night does nothing), N2 on the rename
route (40 random interleavings of Undo, two purges and settle: restored in place or purged with the hold empty; no
deadlock between `moves` and `_lock`), P6, S-c (P1), S-d (a stale cache can't make a changed file the keeper), the
indexer's dot rule, privacy, the Balanced digest. Open:

- **Blocker: N2 is not closed on the qBittorrent route (production).** `settle` and the purge trust where qBittorrent
  says the file is, and a running move still reports the old place. Undo's move back outlives `MOVE_WAIT` → the row stays
  `restoring` → next tick qBittorrent still reports the held file (state `moving`) → `settle` sets `held` → a row past
  `keep_days` is claimed `purging` → `delete(hash, delete_files=True)`, which (by our reading of `removeTorrent`) lets the
  move finish and deletes the files at the new place: the library file. A same-tick variant: `tick` fetched the list
  before waiting behind Undo's lock, then settle and purge act on it after the move back lands (probe: library file
  deleted, row `purged`). Even without the purge, a `held` row whose file is back breaks Undo's stickiness and a later
  Undo says `lost`. Fix: `_where` answers None ("ask again") for a torrent whose `state == "moving"`; `restoring → held`
  only when the disk agrees (held file present, library place empty); the purge takes its own torrent list after it
  takes `moves` and skips any moving torrent.
- **S1: a slow set-aside move is still stranded as `failed` (P2).** Still moving at the next tick, qBittorrent reports
  the library path, so `settle` decides "back in place" and marks `failed`; the move then lands in the hold folder: no
  Undo, never purged, a library row for a file that can't play. The existing slow-move test never runs `settle` while
  the move is stalled. Same fix (moving = ask again; decide by the disk); `failed` only when the library file is there
  and the held file isn't.
- **S2 (writable roots, not production): a remux can leave the library place empty (P2b)**: the original's move times
  out, the temp is deleted, `settle` marks `failed` mid-move, then the original lands in the hidden folder. Same rule.
- **S3: a `lost` row keeps its file forever without saying so (P3)**: no Undo, `held_bytes` 0, the file stays in
  `.clearstream-removed/N`; nobody can delete it from qBittorrent once removed there, and the app can't write a read-only
  root. Say where it is and that it takes space, and count lost rows in the space figure.
- Nits: after a crash `purging`, rename-route `restoring` and a qBittorrent `restoring` whose download is gone are never
  resolved (settle: `purging` → `held`, `restoring` by the disk); a remux original whose remuxed file was replaced is held
  forever silently; the dot rule also applies to Get & play's on-demand `index_file`, so a torrent folder starting with a
  dot can no longer play while downloading; `_decided` doesn't notice torrent, health, spot or keep-order changes; a slow
  move back holds Undo's request up to `MOVE_WAIT` (a Cloudflare 524).
- **Not determined; check on the Jetson's qBittorrent, never production:** how a running move reports in
  `torrents/info`, and what delete-with-files does mid-move (`setLocation` on a large torrent, poll, delete).

### Round 4 (the caretaker team, 2026-12-04, on 3deb4a87)

**qBittorrent 5.1.0 measured on the Jetson** (production's image, `qbittorrentofficial/qbittorrent-nox:5.1.0-1`). The
setup: a throwaway container, offline, capped at 4 GB and 4 CPUs, under `/storage/clearstream-test`, removed after.
Production's qBittorrent was never touched. The probe script and its JSON are in
`~/.local/state/clearstream/caretaker-d31/` (`qbit_move_probe.py`, `qbit-5.1.0-move-probe.json`).

- **A `setLocation` on the same disk** (one mount, as production's holding folder is) is a rename, done in about 0.3 s.
  While it runs, `torrents/info` says `state: "moving"` with the **old** `save_path` and `content_path`.
- **A move to another disk** (24 GB, 63 s) says `moving` with the old paths for the whole move. The new file grows
  beside the whole old one, and the old one goes only when the move ends; then the new paths and `stalledUP` show.
- **Delete with files during a move:** the download leaves the list at once, the move **carries on to its end**, and
  the file is then **left at the move's destination**, not deleted (final: old gone, new there, not listed). So a
  purge during a move would not delete the library file; it would leave the download removed and the file orphaned.
  It is still never allowed.

What changed:
- **`_where`** answers "ask again" (None) for a download in state `moving`.
- **`settle`** and the purge take their own list from qBittorrent once they have the moves lock, so a list from before
  an Undo's move can't be used. Each verdict also needs the disk to agree:
  - held = the held file is there and the library place is empty;
  - back = the reverse;
  - anything else, such as a partly copied file, means ask again next tick.
- **Undo** waits `UNDO_WAIT` (20 s, inside Cloudflare's 100 s) and answers "still moving it back"; the row stays
  `restoring` until `settle` sees it land.
- **Blocker:** `test_a_slow_undo_never_lets_the_purge_delete_the_copy_coming_back` (the reviewer's scenario on a fake
  that reports the old place and leaves a partial file while moving) and `test_the_purge_never_deletes_a_moving_download`.
- **S1:** a slow set-aside is never failed mid-move; `test_a_slow_qbittorrent_move_stays_moving_and_settle_finishes_it`
  now runs `settle` during the stalled move.
- **S2:** `test_a_slow_remux_move_on_a_writable_root_never_empties_the_library_place`.
- **S3:** a lost row says where its file stays and how big it is ("…its file (2.3 GB) stays in the downloads folder
  under .clearstream-removed/12; delete it there to free space"). The card's space line (`caretaker.space`, written by
  the server; caretaker.js lost its own copy: 2,334 B gzip) counts lost bytes in a sentence of their own.
  `test_a_lost_copy_says_where_its_file_is_and_counts_in_the_space`.
- **Nits:**
  - `settle` resolves a `purging` row cut short (nothing left → purged, else held) and a rename-route `restoring` row
    by the disk (`test_settle_mends_a_purge_or_an_undo_cut_short_by_a_restart`);
  - the indexer skips only the caretaker's own folder, so a download in a dot folder still plays while it downloads;
  - `_decided` keys now include each copy's check, timestamps, spots, downloads, left-alone state and the keep order.
- **Left:** a remux original whose remuxed file was replaced by something else is held and never purged (its `made`
  no longer matches); the card shows it as held.

Checks:
- `tests/test_d31_caretaker.py`: 54 passed and 2 skipped in CI's image, and 56 passed with FFmpeg 5.1.
- With the neighbouring set: 200 passed, 2 skipped.
- On 119a6898, all 7 of the round's new or changed tests fail. Four fail only on the new `settle`/`purge` signatures,
  so they were run again over round 3's logic through throwaway adapters for the new signatures. All 5 tests run that
  way fail as the desk described:
  - `settle` closes a row still moving;
  - `restoring` becomes `held` mid-move;
  - the purge deletes a moving download.
- The Balanced digest is unchanged.
- caretaker.js is 2,334 B gzip.
- Hands-on at 1280 and 390 px: the lost row and the server's space line read as above, Tidy again and Undo answered,
  nothing overflowed, and a member still got 403 with no `caretaker.js`.

## Re-review of round 4 (merge desk, 2026-12-04, on 6dd928ab): no blockers

Probes with a fake qBittorrent matching 5.1.0 as measured on the Jetson (`MeasuredQbit`: same disk a rename with
nothing at the destination until it lands, state `moving` with the old paths, delete-with-files mid-move orphans the
file at the destination, a failed-move path, one job per hash). Round 3's blocker is closed: P5 (same and cross disk)
ends `restored`; the same-tick variant ends `restored` wherever the move lands; 60 random interleavings of Undo ×1-2,
purge ×2, settle ×2 and qBittorrent finishing at random points always end `restored` (file in the library) or `purged`
(file gone, unlisted); the purge can't orphan or delete a file being restored. P2/P2b pass. The indexer refuses only
`.clearstream-removed` (".hack//SIGN" plays while downloading again). Crash mends pass. caretaker.js: the space text
moved to the server (`c.summary`), nothing dropped (sizes ≥ 10 GB now show one decimal). Balanced digest unchanged.

- **S-A: a `lost` row is never checked against the disk again**, so its sentence goes stale: the owner deletes the
  file and the row and the space line still count it; and a person removing the download while a slow Undo moves it
  back makes the row `lost` though the move then lands the file in the library. `settle` also checks `lost` rows: held
  file gone and library place empty → deleted (out of `lost_bytes`); held file gone and library file there → restored.
- **S-B: after a "still moving it back" Undo, the card still offers Undo** (`caretaker.js`: the 409 path re-enables
  the button without redrawing; a second click says "can't be undone any more"). Refetch the card on any Undo error.
- Nits: N1 a person removing the download during a slow set-aside strands the copy in the hold folder as `failed`
  (re-check `failed` qbit rows by the disk; a held file that appears later → `lost`); N2 the rename route marks
  `failed` even when the rename back failed (decide by `path.exists()`); N3 a deferred remux rollback can stamp the
  original as `made` (stamp only when the held file exists); N4 the `_decided` key leaves out the household's
  languages; N5 Undo's worst case is ~40 s, two queued past 80 s (a 524); N6 `moving` rows are hidden and some
  `moving`/`restoring` rows can hang forever (a "stuck" wording after N days).
- **The fake as a shared fixture:** yes, as a mode of the test file's `Qbit`, from `MeasuredQbit` (the reviewer's
  `test_probe_r4.py`); label as assumed what wasn't measured (delete without files mid-move, a move queued behind
  another, a qBittorrent restart mid-move).
- **Note for shipping:** `DEFAULTS` has `enabled: True` and `auto_dedupe: True`, so after a deploy the caretaker acts
  on production's library in its first quiet window.

### Round 5 (the caretaker team, 2026-12-04, on f5252800)

- **First night: a look only** (the lead's decision; ROADMAP Lead decisions 2026-12-04; `planning`, `_plan`,
  `preview_card`, `PREVIEW_KEY`):
  - `enabled`, `auto_fix` and `auto_dedupe` stay on by default.
  - The first quiet window after install (from its first working tick to the window's end) sets nothing aside, fixes
    nothing and fetches nothing. It notes what it would have done, once per file.
  - The card shows a closed "Tonight it would set aside N copies (X GB) · Review" with the list (50 items at most,
    then "and N more"), for about 20 hours after the window ends, and says how to keep every copy.
  - The second window acts unless "Remove extra copies" was turned off. The look is recorded once.
  - Tests: `test_the_first_quiet_night_only_looks_and_the_second_acts` and
    `test_turning_remove_extra_copies_off_after_the_look_stops_it`.
- **The fixture** (`Qbit`'s measured mode, `stall = True`): the reviewer's `test_probe_r4.py` wasn't reachable from
  this worktree, so the mode was rebuilt from the review's description of `MeasuredQbit` and from round 4's Jetson
  numbers.
  - Measured: `moving` with the old paths; `same_disk` shows nothing at the destination until the move lands; across
    disks the copy grows beside the old file; a delete with files mid-move unlists the download and leaves its file
    where the move lands.
  - ASSUMED, labelled in its docstring: a delete without files mid-move; a second move while one runs; a failed move
    or a restart mid-move (`fail`).
  - `test_the_measured_fake_keeps_a_deleted_downloads_file_where_its_move_lands` pins the measured part.
- **S-A** (`settle`): a `lost` row is checked against the disk each tick. Its file gone → `deleted` ("Its file was
  deleted in the downloader"; out of the space figure). Back at its library place → restored. I used `deleted`
  rather than the suggested `cleared`, because `cleared` already reads "Put back", which would not be true here.
  `test_a_lost_copy_is_checked_against_the_disk`.
- **S-B** (`caretaker.js`, `SAID`): after any failed Undo the card is fetched again, so a row moving back reads
  "Moving it back…" with no Undo until `settle` resolves it. `test_the_card_offers_no_undo_while_moving_it_back`.
- **N1:** a failed qBittorrent set-aside from the last 7 days whose file later lands in the holding folder becomes
  `held`, or `lost` if its download is gone (`test_a_failed_move_that_lands_later_is_held_or_lost`).
- **N2:** a rename back that fails leaves the row `moving` (`test_a_rename_back_that_fails_stays_moving`).
- **N3:** `made` is stamped only while the original is held.
- **N4:** the household's languages are in the decided-groups key.
- **Left:** N5 (Undo's worst case of about 40 s, about 80 s with two in a row) and N6 (rows `moving` or `restoring`
  for days have no "stuck" wording yet).

Checks:
- `tests/test_d31_caretaker.py`: 61 passed and 2 skipped in CI's image, and 63 passed with FFmpeg 5.1.
- With the neighbouring set: 207 passed, 2 skipped.
- On 6dd928ab, 6 of the round's 7 new tests fail for the reason each names (the first night acted, "Putting it back…",
  failed instead of held, failed instead of moving, no preview). The fixture test passes there: it tests the fake.
- caretaker.js is 2,378 B gzip (budget 2,384) and 2,095 B Brotli (budget 2,095).
- The Balanced digest is unchanged.
- Hands-on at 1280 and 390 px (checkout sandbox, seeded rows): the "Tonight it would set aside 2 copies (5.0 GB) ·
  Review" disclosure lists the copies and the fix with its note; a row moving back reads "Moving it back…" with no
  Undo; nothing overflowed; no page errors. Screenshots are in `~/.local/state/clearstream/caretaker-d31/r5/`.

## Re-review of round 5 (merge desk, 2026-12-04, on 8bbb9841): no blockers

Nothing moves on night 1 (`auto_fix` only previews too: no remux, no replace; it runs read-only timestamp probes);
`caretaker:preview` is stamped once in the database and survives restarts; the second window acts; turning "Remove
extra copies" off stops it. The round-4 measured probes pass unchanged (75/75); S-A, S-B, N1-N4 fixed; the Balanced
digest unchanged; caretaker.js +44 B gzip for a `<details>` and the refetch. Open:

- **S1: the preview can show part of what night 2 does, or nothing.** The look ends with the window; dedupe shares
  the 120 probes a night with the fix pass, and `_facts` is in memory only. Probes: a budget of 2 previewed 1 copy and
  night 2 set aside 2; a budget spent before any group gave no card and night 2 set aside 2; a first tick at 05:59 in a
  02:00-06:00 window looked for 60 s. Keep `planning` until one plan sweep finishes every group (no probe-budget or
  `_still` break), store `swept: true` in `caretaker:preview`, show "found nothing to set aside" after a sweep that
  found nothing; optionally act on night 2 only on the previewed copies.
- **S2 (writable roots): a failed remux whose original lands later with its download gone becomes `lost` and says
  "delete it there"**: with no swap and the place empty, that file is the film's only copy. For `kind == "remux"` with
  the place empty, rename the original back (then `failed`); if that fails, say "move it back to <rel>", never "delete".
- **S3: the N1 → `lost` path (and round 4's `moving` → `lost`) leaves the library row pointing at an empty place**,
  with resume points not moved to the kept copy until the next scan. For a dedupe going `lost`, do `_aside_done`'s row
  delete and progress move too.
- Nits: the Undo refetch has no rejection handler (the button stays disabled); "deleted in the downloader" should be
  "deleted from the removed-copies folder"; `deleted` is final even on an unmounted (empty) bind mount (require the
  `.clearstream-removed` folder to exist); a different file at the same path reads "Put back"; N1 → `held` doesn't
  re-check the kept copy; preview items in the past tense on a "would" card; fixes listed when "Fix files" is off.
- **The fixture:** both fakes match the four measured behaviours; `MeasuredQbit` is more faithful (same disk by
  default, which is production; per-hash `finish_one`/`fail_one`; tolerates a vanished source; a second setLocation
  replaces). The team's `same_disk` defaults to False and no committed test sets it, so production's path is tested
  only by the desk's probes. Commit `MeasuredQbit` as `tests/test_d31_caretaker_measured.py` (or same-disk default
  plus per-hash finish/fail in `Qbit`), make a second setLocation while moving an `AssertionError`, and port p5 (both
  disks), purge-vs-person-delete-mid-Undo, person-delete-mid-set-aside, p2 (both disks), p2-fails and p2b with
  `UNDO_WAIT`/`MOVE_WAIT` 1.0 (~10 s). `test_probe_r4.py` as is fails the timing lint (~10 lines), its 60 random
  interleavings take ~75 s and depend on real time (use seeded `asyncio.sleep(0)` yields), and five tests assert
  nothing. Not measured yet (extend `qbit_move_probe.py` on the Jetson): a second setLocation mid-move, two downloads
  moving at once.

### Round 6 (the caretaker team, 2026-12-04, on 51023008)

- **S1: the look first, then only what it showed** (the lead's decision; ROADMAP Lead decisions 2026-12-04).
  - **Code:** `planning`, `swept`, `plan_entry`, `_done`, `_prune`, `preview_card`, `window_end`, `load_facts` and
    `save_facts`.
  - **The plan:** every planned change is an entry in `caretaker:preview` with its file's fingerprint (size, mtime)
    and `ready_at`, the end of the quiet window it was first shown in.
  - **The sweep:** the look goes on across quiet windows until one pass reaches every group, with no probe-budget or
    quiet-window break (`swept`). Acting starts in the window after that.
  - **Acting:** a change runs only while its entry is shown, ready and its file unchanged. A copy found later, or
    whose file changed, is shown first and runs no sooner than the next window. A finished pass drops entries no
    longer planned.
  - **Probes:** the look has its own budget (`PLAN_PROBES_PER_NIGHT`, 240), so the fix pass can't starve it. Probe
    answers persist (`caretaker:facts`, kept only for current files), as the plan does.
  - **The card:**
    - while looking: "So far it would set aside N copies (X GB) · Review" ("still looking…; it changes nothing until
      it has seen all of it");
    - once swept: "Tonight it would …";
    - a sweep that found nothing: "It looked through the library: nothing to set aside or fix.";
    - with "Remove extra copies" off: "It found N extra copies…" and that none will be set aside;
    - fixes are listed only while "Fix files" is on, and items read "would keep the 1080p copy".
  - **Tests:**
    - `test_night_two_acts_on_exactly_what_was_shown_and_a_new_copy_is_shown_first` (the lead's: preview 1, night 2
      acts on exactly 1, a new copy previewed first);
    - `test_the_look_goes_on_until_it_has_seen_every_group` (a look budget of 2 with the fix pass's spent, and a window
      closing mid-look);
    - `test_a_shown_copy_whose_file_changed_is_shown_again_first`;
    - `test_the_plan_and_the_probes_survive_a_restart`;
    - `test_a_look_that_found_nothing_says_so`.
- **S2** (`_gone_while_held`): a remux original held after its download was removed, with the library place empty,
  is the film's only copy. It is renamed back where the root is writable (then failed). Otherwise it is `lost`, its
  words say "this is the film's only copy: move it from … back to …", it never says "delete", and it isn't counted in
  the space to free. `test_a_remux_original_whose_download_went_is_never_called_deletable`.
- **S3:** a set-aside that ends `lost` (from `moving` or `failed`) goes through `_aside_done`: its library row goes
  and its resume points move to the kept copy. `test_a_set_aside_that_ends_lost_frees_its_library_row`; the desk's
  `test_s3_a_lost_set_aside_leaves_no_library_row` loses its xfail mark and passes.
- **Nits:**
  - **Done:**
    - the Undo refetch has a rejection handler (the button comes back);
    - "deleted from the removed-copies folder";
    - `deleted` needs the root's `.clearstream-removed` folder to exist, so an unmounted root never closes a row;
    - a different file at the copy's place (another size) never reads "Put back"
      (`test_lost_rows_close_only_on_a_mounted_root_and_restore_only_the_same_file`);
    - preview items in the "would" tense;
    - fixes listed only while on.
  - **Left:** N1 → `held` still doesn't re-check the kept copy.
- **Tests and the gate:** `Caretaker.gated` (on in production) makes a change wait for its entry. The passes' own
  tests turn it off with an autouse fixture (`ungated`, shared with `test_d31_caretaker_measured.py`), and the look's
  tests turn it on.

Checks:
- `test_d31_caretaker.py` with `test_d31_caretaker_measured.py`: 80 passed and 2 skipped in CI's image, and 82 passed
  with FFmpeg 5.1.
- With the neighbouring set: 226 passed, 2 skipped.
- On 51023008, all 9 of the round's new tests fail. The lead's test fails with "2 == 1" (night 2 set aside 2 after a
  preview of 1); one fails only on the new `PLAN_PROBES_PER_NIGHT` name.
- The Balanced digest is unchanged.
- caretaker.js is 2,384 B gzip (budget 2,428) and 2,103 B Brotli (budget 2,145).
- No browser run this round: the card's new words are the server's, and the only page change is the Undo refetch's
  rejection handler.

## Re-review of round 6 (merge desk, 2026-12-04, on 27bfa208): one blocker (it never acts), no data loss

No path moves, remuxes, replaces or purges a copy that wasn't shown first: new and changed copies (size or mtime) and
"Tidy again" are shown first; the purge only works on held rows; a restart mid-window keeps the plan and `until`
(stored); remux and replace pass `plan_entry`, which is False until swept; time zones are UTC on both sides.
`Caretaker.gated`: the only assignment in `app/` is the class default; production builds the caretaker only through
`caretaker.service()` → `Caretaker(state)` (`main.py`); the `ungated` fixture is function-scoped and reaches only the two
caretaker test modules. S2 (never "delete" the only copy; `_rename` won't overwrite) and S3 (`_aside_done` on lost) fixed.

- **Blocker B1: the look can never finish.** Inside the copy loop `complete = row["status"] in (...) and
  repair_plan(...) is None` reuses the pass-wide `complete` that decides `swept` and `_prune`, so the sweep's result
  is the last copy's. Probe P1: Arrival with a good 1080p and a 720p with a `decode_errors` warning (looked at last):
  after 5 quiet nights `swept` is still False, the card says "still looking", nothing is set aside and the fix pass
  never runs (`plan_entry` needs `swept`). Probe P2: a presence flicker gave `swept: True` with Arrival's extra copy
  never shown (night 2 left it alone, but the card said 1 copy where there were 2). Rename the inner variable; add P1.
- **S1: a quiet window that moves can let a change run the same night it was shown.** `ready_at = window_end(now)`:
  shown at 03:00 in a 02-06 window, the window becomes 03-07, a tick at 06:30 sets it aside 3.5 h after it was shown in
  one quiet stretch. The learned window moves by itself (`note()` hourly; the switch from default to learned at
  `LEARN_DAYS`). `ready_at = max(window_end(now), now + 12 h)` (and `until`), or require a tick outside quiet hours.
- **S2: an entry identifies the copy set aside, not the one kept.** Shown "would keep the 1080p"; the 1080p deleted and
  a 2160p arrives; night 2 sets the 720p aside and records "kept the 2160p", never shown. Store the kept copy's key and
  fingerprint in the entry; show the item again when either changed.
- **S3: fix entries are never cleared** (`_done`/`_prune` run only for dedupe): after a gated remux the card says
  "Tonight it would fix 1 file" for ever, and a queued replace stays listed, so after `REPLACE_AGAIN_DAYS` a second
  replace runs at once. `_done(db, plan, row)` after a fix runs; prune the fixes after a full fix pass.
- **S4: "It looked through the library" can be false**: with "Remove extra copies" off the first tick stores `swept`
  without opening a group; with "Fix files" off too the card says nothing to set aside or fix. Don't store `swept` from
  the dedupe-off branch, or record what was covered and say "found nothing" only after a real sweep.
- Nits: write `plan or (self.gated and not plan_entry(...))` so the switch can never make the look act; a group skipped
  for a failed probe counts as covered (fails safe, can give a wrong "found nothing"); `plan_probed`/`probed_tonight`
  reset at UTC midnight (up to 480 look probes in one window for UTC+4 to +6); turning a setting back on acts that
  night on old ready entries never shown as "Tonight it would…" (reset `ready_at` on a toggle).

### Round 7 (the caretaker team, 2026-12-04, on 6bf64d91)

- **B1** (`dedupe_pass`): the per-copy "whole" flag no longer overwrites the pass's own `complete`, which decides
  `swept` and `_prune`. With a fixable lesser copy looked at last the look now ends; a presence flicker can't mark it
  done either. `test_a_fixable_lesser_copy_looked_at_last_still_ends_the_look` (P1; the copy isn't remuxed first,
  because the fix pass skips copies planned to be set aside) and `test_a_presence_flicker_never_marks_the_look_done`
  (P2).
- **S1** (`ready_from`, the lead's decision): `ready_at`, and a look's `until`, are
  `max(the quiet window's end, shown + 12 h)` (`SHOWN_FOR`). A change never runs the night it was shown, however the
  learned window moves. `test_a_change_shown_tonight_never_runs_tonight_even_if_the_window_moves`.
- **S2** (`plan_entry`): an entry holds the kept copy's key and fingerprint too. If either copy changed (the keeper
  replaced, upgraded or gone), it goes back to shown-not-ready, naming the new keeper.
  `test_a_keeper_that_changed_after_the_preview_is_shown_again`.
- **S3** (`fix_pass`): a fix that ran leaves the card (`_done`), and fixes no longer needed leave it after a pass that
  covered every file (`_prune`). A repeat "get another copy" after `REPLACE_AGAIN_DAYS` is shown again first.
  `test_a_fix_leaves_the_card_once_done_and_a_repeat_is_shown_again`.
- **S4** (`_sweep`, `planning(kind)`, `swept(kind)`, `preview_card`): copies and fixes each have their own look
  (`swept`/`until`, `fix_swept`/`fix_until`).
  - With "Remove extra copies" off no look at copies is stored or claimed; the card says "“Remove extra copies” is
    off."
  - "Nothing to set aside" comes only after looks that really happened.
  - "Or fix" appears only when fixes were looked at too.
  - If some groups couldn't be read, the card says how many instead of "nothing".

  `test_no_look_is_claimed_while_remove_extra_copies_is_off`.
- **The lead's class test:** `test_seven_nights_every_action_was_shown_first_with_both_copies_unchanged`.
  - **The setup:** seven nights with the window drifting (02, 03, 03, 04, 02, 01, 03 UTC); a duplicate found on night
    3; its keeper upgraded on night 4; "Remove extra copies" off on night 5 and back on for night 6.
  - **The assertions, every night:** each copy set aside was shown on an earlier night with the same fingerprint for
    it and for the copy kept, and the card lists exactly the copies still planned.
- **Nits:**
  - **Done:**
    - `plan or (self.gated and not ready)`: the look never acts, whatever the switch;
    - groups that couldn't be read are counted and said;
    - the probe budgets reset per quiet window (keyed by its end), not at UTC midnight;
    - turning a setting back on re-shows its changes for 12 h (`reshow`);
    - the fix pass skips copies the plan will set aside.
  - **Left:** a group whose probe failed still counts as covered (it fails safe, and the card now says so).

Checks:
- Both caretaker test files: 87 passed and 2 skipped in CI's image, and 89 passed with FFmpeg 5.1.
- With the neighbouring set: 233 passed, 2 skipped.
- On 27bfa208, all 7 of the round's new tests fail (the presence-flicker test only once it creates the plan as the
  tick does; it reproduces P2 there).
- The Balanced digest is unchanged; caretaker.js didn't change (2,384 B gzip).

## Re-review of round 7 (merge desk, 2026-12-04, on 070e3ce8): no blockers; it acts, only on what it showed

P1: the look finishes on night 1 (`swept`, `fix_swept`), a 05:30 tick does nothing, night 2 sets aside exactly the 720p
shown and doesn't remux it first. P2: a presence flicker leaves `swept` False until a later tick covers both copies.
P3: shown at 05:54, the window moved three times that day, nothing acted until 17:57 (shown + 12 h). P4/P9: a kept
copy rewritten or deleted is shown again with the new keeper and acted on only the night after. P5: a fix runs on night
2 and leaves the list. P6: with "Remove extra copies" off nothing claims a look. The 7-night simulation is not vacuous
(nights 2 and 6 act; each action is checked against an earlier night's fingerprints of both copies; card = plan).

- **S1, closed by the desk:** turning a setting back on was untested (`save()` re-shows with the real clock; the
  simulation's nights run days ahead of it, so its "back on for night 6" step tested nothing). The code was right (the
  reviewer's P8 through the real `save()`: `ready_at` = now + 12.0 h);
  `test_turning_remove_extra_copies_back_on_waits_twelve_hours_again` now pins it on the test's clock.
- Nits left for slice 2: night 1's card can list the same copy under "set aside" and "fix" (`leaving` is built before
  that tick's look; nothing is remuxed: night 2 skips and drops the fix entry; drop fix items whose key is in the
  copies list); `reshow` and a pass can overwrite each other's plan within milliseconds (take the caretaker's lock in
  `reshow`, or check `toggled_at` in `plan_entry`); probe budgets keyed by `window_end` reset when the window moves.

## Day 31: not downloaded yet (the merge desk's safety fix, after the first look on production)

**What production's first look found (2026-12-04 07:03Z).** It found 4 sound duplicates (Larkspur S1 E1/E2/E3/E8). It
also planned "get another copy" for 5 files that were never broken: Kinfall (2018) 4K, Brannock S1 E2, S1 E8,
S2 E1, and The Body S1 E6. Each was **sparse**. qBittorrent creates every file of a download at its full size and
writes pieces as they come. So a season pack's other episodes, which Get & play didn't need, and a download that
stopped, stay gigabytes long with almost nothing written. Kinfall was 20 GB long with 242 MB written; The Body
S1E6 was 560 MB long with 0.1 MB written. ffprobe agreed ("moov atom not found", zeros from byte 0). Library health's
verdicts were right about the data, but these aren't damaged copies. From the next quiet window the caretaker would
have fetched one a night as an admin download, then set the "broken" one aside. Production's library held 18 such
files.

**The rule now:**
- A copy is **not downloaded yet** (`health.not_downloaded`) when it is a regular file of at least 8 MB with fewer
  than 90% of its bytes allocated on disk.
  - Why 90%: a finished video file has at least its size in blocks. Video doesn't compress, so even a compressing
    filesystem keeps it well above 90%. A file under that can't be whole.
  - A file that can't be read counts as not sparse, so the I/O rules decide.
- `caretaker.unfinished` treats a copy as unfinished when it is not downloaded yet, when a qBittorrent download that
  lists it isn't finished, or when downloads are unknown (in the downloads folder).
- An unfinished copy:
  - is **never replaced, remuxed or set aside**;
  - is **never the copy kept in a group**. It is left out of the group, so it can't push a whole copy out. A group
    left with one copy has nothing to do.
- Right before anything is set aside, `_identity` checks both files again.
- Every tick, at any hour, takes plans on such files off the card (`drop_not_downloaded`). That covers the copy
  itself and any change that would keep it.
- A file a live download lists is still moved only through qBittorrent's `setLocation` (the existing `_route`). A
  season pack's files stay where they are ("part of a season download").

**Library health:**
- A bad verdict on such a file is flagged `not_downloaded`, with "Not downloaded yet: most of this file was never
  fetched" first.
- Its status stays as it was, so Play still goes straight to Get & play (`wont_start`, the Play P0).
- Files to look at leave it out, counted as `not_downloaded`. The file on disk decides for a verdict stored before
  the flag existed.
- Only a bad verdict is marked, so a filesystem that reports no blocks can't make a whole file "missing".

**Tests:** `tests/test_d31_caretaker_not_downloaded.py`. All five fail on 016b5557. Four fail on behaviour: the
sparse file was asked for, the whole copy was set aside for a sparse one, the whole copy was set aside for one
qBittorrent was still fetching, and health had no flag. The fifth fails on the missing card sweep.

**Not in this fix (day 32, the caretaker's slice 2):** whether the indexer lists never-downloaded pack files at all.
The lead's leaning is to keep listing them as "not downloaded yet", with Play going through Get & play.

## Day 31: at the same resolution, more picture wins (the lead, after production's first look)

**What the first look showed.** Production's card planned to set aside Brannock S1 E8's 3.5 GB 1080p copy and keep
the 1.17 GB one, and to set aside Larkspur S1 E3's 628 MB 1080p copy and keep the pack's 355 MB one. Both said "kept the
copy in your language". The household is English-only: 6 accounts, none with its own language, household default
`en`. Every copy had English audio, so language was a tie. **The smaller file decided** (step 4 of the old order).
`_why` named language only because it compared every language a copy had, Portuguese audio and 25 subtitle tracks
the household doesn't speak included. The owner's words were "full files at higher quality", so at the same
resolution the copy with more picture should stay.

**The order now:** complete, then higher resolution, then the household's languages, then **more picture**
(`picture`: data per second, size over length), then smaller. A Portuguese speaker in the house would still keep a
copy with Portuguese audio, because language comes first. `_why` now runs the same tests as `rank`, so the words say
what decided ("kept the copy with more picture"). Settings' order list gains "More picture". A stored order without
it no longer fits, so it falls back to the default (production has none stored).

**Tests:** `test_production_s_brannock_…` and `test_production_s_larkspur_e3_…`, plus the keep-order test. They fail on
b174ca1f.

## Day 32: the router has no `set_location` (the first real window, 12-05 07:01 UTC)

**What happened.** The caretaker's first acting window planned three 720p → 1080p set-asides, shown more than 12 h
before. All three ended `caretaker couldn't set a copy aside … reason=AttributeError` (media 2, 12, 15, 20 ms apart).
No traceback was logged: the reason line held only the class name.

**Safety (read-only, 07:3x UTC).** Nothing moved. Both files of each pair were at their library paths with the size
and mtime the database holds; there was no `.clearstream-removed` folder; the three action rows were `failed` with no
`hold_rel` and `done_at` set; no `moving` or `held` row. The failure came before any change, because
`set_aside` records the action, then calls `_move`, and the move raised on its first line.

**The cause (proved, not guessed).** Production's `state.qbit` is an `EngineRouter` (`app/main.py`: the opening
engine is on). A finished single-file download is moved by qBittorrent (`_route`: `via: qbit`), through
`state.qbit.set_location`. `QbitClient` has that method; **`EngineRouter` never had it** (it implements the
`TorrentEngine` protocol, and `set_location` is not in it, because the engine's v1 API is frozen). Greedy already
unwraps the router (`getattr(state.qbit, "qbittorrent", …)`); the caretaker did not. Every caretaker test used a bare
fake qBittorrent, so none could see it. `test_a_set_aside_moves_a_finished_download_through_the_engine_router`
fails on c2066eed with `AttributeError: 'EngineRouter' object has no attribute 'set_location'` (read from the
exception, not from the log line) and the reason line the production log shows.

**Same hole, other places.** Everything that moves a qBittorrent copy calls `set_location`: `_move` (the set-aside, and
Undo's move back) and three sends-back in `settle` for a remux's original, where `contextlib.suppress(Exception)`
would have hidden the same AttributeError. One method fixes them all.

**The fix.**
- `EngineRouter.set_location` (`app/engine.py`): qBittorrent's call. A hash only the opening engine holds (it hands a
  finished copy over to qBittorrent) is refused with `QbitUnavailable` before anything moves; its caller fails the
  action cleanly (the action row is recorded as `failed`, with no `hold_rel`; no hold folder; the library row and the
  file stay) and tries again at the next window. It is not added to the
  `TorrentEngine` protocol, like `version` and `transfer_info`: the engine has no such call.
- **Logging** (`app/caretaker.py`: `_log_failure`). A failed set-aside or fix logs only the media ID, the class
  (`reason`) and, for an OS error, its errno name (`errno`). Never free text from the exception: a scrub can only remove
  the names it knows (the desk's #431 review), so none is logged (day 32 follow-up, below). At debug a
  `caretaker failure trace` line adds the last four frames as `file:line function` (no message, no source line, no
  value). No title or path in either.

**Retry timing (the claim here did not hold in production; see "Day 32 follow-up: the shown clock").** The first
version of this section said a failed set-aside keeps its plan entry and so is retried at the next window with no new
12 h wait. After the deploy's restart the three entries were shown afresh with `ready_at` 12 h on. The cause and the
rule are below.

**Tests:** `tests/test_d32_caretaker_router.py`. The first and the second fail on c2066eed with the `AttributeError`
above; the log test is new behaviour.

**How to check after the next window** (read-only):
`docker logs --tail 3000 clearstream-app | grep clearstream.caretaker | grep -v "left a file for later"`.
Good: `caretaker set a copy aside` ×3 (media 2, 12, 15), no `couldn't set a copy aside`. A new failure now says why
in `reason` (the class) and `errno`. In the database (`mode=ro`): `SELECT state, count(*) FROM caretaker_actions WHERE kind='dedupe' GROUP BY state` shows
`held` rows with a `hold_rel`; the three old `failed` rows (ids 2, 3, 4) stay as history. On disk the 720p files are
under `/downloads/.clearstream-removed/<action id>/`, qBittorrent's downloads point there, and Undo (Settings) puts
each back.

**Limits.** A finished download only the engine lists (before its hand-over) fails each window until qBittorrent has
it; one failed row per try. The engine's hand-over is the owner of that, so the caretaker waits.

## Day 32 follow-up: the shown clock (a failed try or a restart must not restart the 12 h wait)

**What happened.** #431 shipped at 08:20 UTC. At 08:23 the three swaps (media 2, 12, 15) were shown again with
`ready_at` 12 h later (`SHOWN_FOR`), past the learned quiet window (07:00-11:00 UTC), so the next try slipped to 12-06
07:00. The pre-restart logs were gone, so the cause is from the code and the plan the database holds (`mode=ro`: the
three entries' prints matched the files as they were, so nothing about the files or keepers had changed; an older
entry for another copy kept its original 07:01 shown time).

**The cause.** A plan entry keeps its `shown_at` only while it stays in the plan. `plan_entry` creates an entry when
none exists, and `_prune` deletes every entry whose key the pass did not put in `seen`, after a pass that was
`complete and gated`. `dedupe_pass` and `fix_pass` put a copy in `seen` only when they **judged** it. Three ways it
went by without a judgement, each leaving the entry out of `seen`:
1. a copy tried and failed is skipped for `RETRY_FAILED` (6 h, in memory): the next tick's pass skipped its group, did
   not see it, and pruned its entry; the tick after the restart (the skip is in memory and the restart cleared it)
   judged it again and showed it as new: 12 h from then. This is what production did;
2. "downloads unknown": while qBittorrent can't be asked (it starts with the app) every download copy is not judged,
   and the pass pruned every shown change;
3. a copy in a `PASSING` state (playing, held for a keeper's watching…) is kept for tonight without being judged:
   the same prune.
The fix pass's own skip, and its failed timestamp look, had the same hole. A restart on its own does not touch the
stored plan (it only clears the in-memory 6 h skip, so a failed copy is tried again at the next tick it is ready); the
deploy hurt because it came after a failed try and before the next window.

**The rule (code: `dedupe_pass` and `fix_pass`, `seen`).** *A shown change leaves the plan only when a pass judged it
and found it gone; it never leaves because the pass did not look at it.* Not judged, so kept in `seen` (entry and
`shown_at` stay):
- a copy skipped after a failed try, or whose probe or timestamp look failed (the whole group in the swap pass);
- a **group with any copy left out** for "downloads unknown" or "still downloading" (review of #432: the copy left out
  may be the kept one, and a group of three re-ranks without its best): **every copy of the group** is put in `seen` and
  the group waits that pass. A copy never downloaded (`NOT_DOWNLOADED`) is not this: it drops out of its group as before
  and its own card entry goes (`drop_not_downloaded`);
- a copy in a `PASSING` state (playing, held for a keeper's watching…).

Judged, so it may leave: a copy `kept_because` a non-passing reason (left alone, a held download...), one that can't be
moved here (`Leave`), a group that is now one copy, another cut, or a swap that was done. A pass that did not reach
every group (its limit, the hours ending, a busy library) prunes nothing.

What shows an entry afresh, with a new 12 h clock (`plan_entry`): either file's print (size, mtime) changed, **the kept
copy changed** (its print or which copy is kept), or the entry is missing (done, Undone and tidied again, or never
planned). It does not leave the card by that: it is the same card, shown again.

**Tests (`tests/test_d32_caretaker_router.py`).** Failing on e90d9ca9 (each asserts the clock after the pass that used
to prune: `{}` ≠ the shown entry): `test_a_failed_set_aside_keeps_its_shown_clock_through_the_window_and_a_restart`,
`test_downloads_unknown_for_a_tick_never_resets_the_shown_clock`, `test_a_copy_that_is_playing_keeps_its_shown_clock`.
Review round (fail on 494402be): `test_a_kept_copy_still_downloading_keeps_the_swaps_shown_clock` (the kept 1080p goes
back into a running download: the entry became `{}`), `test_a_group_of_three_with_one_copy_in_flight_keeps_every_shown_clock`
(the middle copy was re-shown with a new clock), `test_a_failed_timestamp_look_in_the_fix_pass_keeps_the_fixs_shown_clock`.
Guards (pass before and after): `test_a_real_change_still_shows_a_swap_afresh_and_a_swap_no_longer_planned_leaves`
(the copy's file changes: shown again; its better copy is gone: leaves) and
`test_a_changed_keeper_shows_the_swap_afresh_with_a_new_clock`.
Also in this change: `test_a_refused_undo_and_a_refused_settle_send_back_move_nothing_through_the_router` (Undo
refused by the router: nothing moves, the row stays `held`, then it goes), and the log test
`test_a_failure_logs_only_the_class_the_errno_and_the_media_id`.

**How to check after the next deploy** (read-only): the plan's `shown_at` of the three entries is unchanged across a
restart (`SELECT value FROM settings WHERE key='caretaker:preview'`, read the entries' `shown_at` and `ready_at`: they
were set at the first show, long before 12 h ago); the first quiet-window tick then tries them.

**Limits.** A swap shown again because its file or keeper really changed waits 12 h again, by design. A copy a pass
cannot judge for days keeps its card, however stale, until the reason ends (a card for a copy that can't act is
harmless; a ROADMAP line tracks showing it as waiting). A group with a copy in flight does nothing that pass, even for
its other copies: a 3-copy group waits for the third.

## Day 32: a copy judged not whole on one account's report (action 8, 12-05 22:11 UTC)

**What happened.** In the override window the caretaker set aside media 80102 (3.49 GB, 1080p, English, full length) and
kept media 80185 (1.17 GB, 1080p, English, full length) with the reason "kept the complete copy". Both copies are the
same resolution tier and language, so by the keep order (complete, resolution, household language, more picture,
smaller) the only thing that could decide for the small copy was `complete`: the big one was judged not complete. Read
today, 80102 is healthy (health `ok`, timestamps fine, full length), and its qBittorrent torrent is intact (finished,
stopped, `save_path` in the hold folder), so the move through `set_location` did not break it. Moving a finished
download through qBittorrent is the day-31 design; the torrent follows its file.

**Cause (the confirmed defect).** `_spots` asked `health._played_spots` for the administrator's view
(`viewer=None`), which returns every reported spot, including a spot one account reported that no second account
or the administrator confirmed. The day-4 review rule is the opposite: a spot is shown to everyone only once two
accounts, or the administrator, reported it, so one account's report cannot warn everyone off a healthy file. The
caretaker counted such a spot as damage (`repair_plan` returns remux/replace for any spot), so the copy lost
`complete` and lost the keep order's first rule to a copy with a third of the picture. On 12-05 production three more
copies were read this way (one account's report each); two copies had confirmed spots.

**What cannot be proven.** Setting a copy aside erases its `media_health` and `media_damage` rows (ON DELETE CASCADE
from `media`), so the exact condition that made 80102 not complete was gone before anyone looked. The unconfirmed spot
is the one defect the code shows; a transient decode warning on that probe is the other possibility. The action's
stamp recorded no verdict, which is why this had to be inferred.

**The fix.**
- Only confirmed spots count (`NO_VIEWER`: no named viewer, so `_played_spots` returns the confirmed ones). A
  confirmed spot still makes a copy not whole, as before.
- The action's stamp now keeps the verdict that decided it: `stamp["verdict"] = {"set_aside": {...}, "kept": {...}}`,
  each with `complete`, `status`, the issue `codes`, `spots` and `timestamps_broken` (codes and numbers only, no free
  text, no titles). The "caretaker set a copy aside" log line carries it as `verdict`. Read it with
  `SELECT stamp FROM caretaker_actions WHERE id = ?`.

- One warning of decoding errors is not yet damage. When a copy's only defect is a warning-level `decode_errors` (a
  few errors in short samples; no spot, timestamps fine), the dedupe pass looks again before ranking
  (`decodes_again`: a fresh Library health check of that file). The look is in the night's probe budget
  (`PROBES_PER_NIGHT` / the look's own); with none left, or if it can't be made (a check that fails or times out), the
  copy is not judged that pass: nothing is set aside on a guess, a failed look waits `RETRY_FAILED` like a failed
  probe, and the card counts it as not read. Only if the errors repeat (any severity) is the copy not whole; a clean
  second look keeps it whole. The answer is kept with the copy's probes (`save_facts`, per file version), so a
  restart does not look again. A bad-severity verdict (10 or more errors, or errors at every sample point) is not
  second-guessed. The fix pass (remux) is unchanged: it still acts on the warning. The verdict records
  `decode_repeat` (`true`/`false`/absent when no second look was needed).

**Tests.** `test_one_warning_of_decoding_errors_does_not_demote_a_clean_full_copy_unless_a_second_look_repeats_it`
(and its bad-severity guard `test_a_bad_severity_decoding_verdict_is_never_second_guessed` and
`test_a_second_look_that_cannot_be_made_judges_nothing_and_is_not_repeated_all_night`),
`test_one_accounts_unconfirmed_damage_report_does_not_make_the_better_copy_not_whole` (fails on the base:
the clean smaller copy is kept, "kept the complete copy") and
`test_a_confirmed_spot_still_makes_a_copy_not_whole_and_the_action_records_why` (guard for the confirmed case, and the
stamp's verdict).

**Is there a working restore path? Yes, usually one step; here is when it refuses.** Settings' caretaker card shows "Undo" on every set-aside row that is
`held` (`caretaker.js`, `lately`'s `undo`), which calls `POST /api/caretaker/undo/{id}` (administrator, CSRF;
`routers/caretaker.undo` -> `caretaker.undo`). For a download qBittorrent owns it moves the file back by
`set_location` to the save path (the torrent follows), re-indexes the copy, and leaves it alone from then on until
"Tidy again". Manual fallback if the page is unreachable: the file is in `<root>/.clearstream-removed/<action id>/`
and the same API call does the rest. Sandbox test:
`test_the_administrators_undo_route_puts_a_set_aside_download_back_in_one_step_and_it_stays` (action 8's shape: a
finished qBittorrent download set aside through the router, Undo through the route handler, file and torrent back,
card says restored, the next pass leaves it, and the torrent itself reports the save path). Undo is refused with a
reason, never half-done:
- "try again in a minute" while the downloader can't be reached or is in the middle of a move (its reported place is
  the old one until the move ends);
- `lost` when the download is gone from the downloader and the library root is read-only: nothing can move the file back,
  the file is the downloader's now, and Undo is gone for good (the row is never purged either);
- `restoring` (answer: "still moving it back, look again in a few minutes") when a long move back outlasts Undo's wait:
  `settle` finishes it by the disk, and Undo is not offered meanwhile;
- when another file sits in its place, the removed copy is gone, or the action was purged or already undone ("can't
  be undone any more").

**Recommendation for action 8.** Undo it through the caretaker's own Undo (the file and torrent are intact in the hold
folder). After the fix, dedupe will not set 80102 aside again for one account's report (it counts only confirmed spots; the
fix pass's narrower single-account rule is below).

**Limits.** A copy that really is damaged on one account's report stays unflagged until a second account or the
administrator confirms it (the day-4 rule; the viewer's own player still skips it for them). The second look costs one
full Library health check per such copy (once per file version, inside the night's probe budget), and two
transient warnings in a row would still demote a copy; the stamp's verdict shows which happened.

**The fix pass counts one more report than dedupe (day 32, the lead; narrowed after the desk's review).** Dedupe
(`_spots`) counts confirmed spots only (above). The fix pass (`_fix_spots`) counts the confirmed ones, and in
addition a spot reported by **one account alone** only when ALL of these hold:
- it is a "can't be played at all" report: a spot in the first seconds (`PLAYED_START_SECONDS`), flagged `start`,
  not the sound's;
- and either the **server's own evidence** made it (`media_damage.server_start`: playback-info's press on a finished,
  unreadable file, `routers/media.py`, `report_played(server=True)`), **or** the file's Library health already
  implies a glitch (`caretaker.doubted`: warning-level `decode_errors`/`played_damage`, any bad-severity issue, or
  broken timestamps). A harmless warning (silent credits, a second soundtrack, no audio track) does not count;
- and fewer than `SINGLE_FIXES_PER_NIGHT` (3) such fixes ran in the last 20 hours (counted from the actions' stamp,
  `single`, so restarts don't reset it).
A player's own "unplayable" at the start (`start` without `server_start`, which one device that can't decode a codec
can post) on a file health calls ok is a spot like any other: it waits for a second account or the administrator, so
it can never chain remux, replace and a dedupe set-aside of a copy the family plays fine. A single account's mid-film
spot, or a sound-only one, waits as before. Without the server-evidenced path a household of one (which can't confirm
anything) would never get the day-31 "This copy can't be played" press acted on overnight.
The fix's `single` tag goes into the action's stamp when the action is recorded, not after it ran, so a crash
mid-fix still counts toward the night's cap.
`delete_user` removes the deleted account from every spot's `reporters`, so its reports stop driving anything: an
unconfirmed spot left with no name goes; a confirmed one stays confirmed (with the other names, or none: the
administrator's confirmation adds no name, and two accounts' confirmation is not undone by one leaving). A row whose
`reporters` can't be read is skipped and never blocks the deletion. Tests:
`test_a_one_account_household_cant_play_report_gets_the_copy_fixed_overnight`,
`test_a_players_own_unplayable_report_waits_unless_library_health_already_doubts_the_file`,
`test_one_accounts_reports_drive_only_a_few_fixes_a_night`,
`test_a_single_accounts_mid_film_spot_still_waits_for_confirmation_in_the_fix_pass`,
`test_a_deleted_accounts_reports_stop_driving_the_fix_pass`.

### Day 32 (the desk, after Undo of action 8): resume points, the empty hold folder, three-copy groups

The desk's Undo of action 8 brought the copy back as a new library row (media 80236; the old row, 80102, was deleted
by the set-aside) and showed two gaps.

**Resume points.** The set-aside moves each account's resume point to the copy kept; Undo left them there, so the
restored copy started everyone at 0:00. Now `_aside_done` keeps the points it moves in the action's stamp
(`resume`: account, position, duration, time, hidden) and Undo gives them to the restored copy
(`_give_back_resume_points`; an account that already has a point on it keeps that one; the kept copy keeps its own).
Only actions set aside after this change carry `resume`: action 8 does not, its accounts' points stay on the kept
copy (a one-off copy of those rows to 80236 is the desk's to do by hand, if wanted). Test: `test_undo_gives_the_resume_points_back_to_the_restored_copy`.

**The empty hold folder.** Production mounts `/downloads` read-only in the app (`ro` flag set, `W_OK` false), so the
app's `rmdir` of `.clearstream-removed/<action>` after Undo or a purge can never work; only qBittorrent writes there
and it has no way to remove a folder. Instead of one folder per action, a qBittorrent-routed set-aside now takes over
the lowest empty hold folder no live action uses (`free_slot`, kept in the stamp's `slot`), else its own id. The
folders are bounded by the most copies ever held at once. Where the app can write (a rename route), `rmdir` still
removes the folder at once. Test: `test_the_empty_hold_folder_undo_cannot_remove_is_used_again_not_left_to_pile_up`.
The folder that action 8 left, if still there, is reused by the next set-aside. A failed `rmdir` is never an error: one
debug line (`caretaker left an empty hold folder`, the errno name only), and the Undo or purge goes on.

Privacy of the resume points kept for Undo (the desk's re-check): the stamp's `resume` holds usernames and positions, so
it is member data. `security.delete_user` scrubs the account's entries from every stamp in the same transaction that
deletes its `user_playback` rows (`security._forget_resume_points`), and Undo gives points back only to the
administrator and accounts that exist now, so a name created again inherits nothing (the give-back checks too, for a
stamp the scrub missed). An account that went on watching the copy kept gets that newer point, not the snapshot.
The give-back is one write transaction (the stamp read again, the accounts checked, the rows inserted), so a deletion
that lands in between wins; the points leave the stamp when they are given back, and when an action can't be undone
any more (purged, deleted, lost, also when `lost` is set by Undo's or the purge's claim). The scrub lives in `security.py`, not the caretaker, because the CI test map counts a
lazy import of the caretaker as an edge to most of the app (`tests/test_ci_testmap.py`); a stamp it can't parse is
skipped, so one bad row never stops an account's deletion.
`table:caretaker_actions` in `privacy_manifest.py` says so, with the two tests. Known limits: if the re-index in Undo
fails, the next scan lists the file but the give-back is lost (the points stay with the copy kept); `free_slot` counts a
deleted or queued action's folder as live, which only costs a new folder (a safe leak).

**Three-copy groups with one copy left alone (B1).** The new rules (confirmed-only spots, the second decode look) act
on the ranking only. A copy put back with Undo is still never set aside: the best copy is kept, the other loser is set
aside, the restored copy stays and the group settles. Test:
`test_a_three_copy_group_with_one_copy_left_alone_settles_and_never_touches_it`. A pack file ("part of a season
download") is likewise never a loser. A restored copy that now outranks the copy kept before it makes that copy the
loser on the next pass (its set-aside moves its points back by the same rule).

## Day 40: in use and Free up space

**Library → Manage library** opens an administrator-only review. Each film or show has one line with the
size and the household's use. Expand a show for seasons, then episodes. Search by title, sort by size,
watch date, use or title, and combine the minimum size, last watch and use filters. A check beside a show
or season selects its eligible files. The range picker includes only whole files within the range. A file
holding multiple episodes stays together. Review shows the exact choices, including choices from another
filter, before **Set aside**. No item is selected when the review opens.

**Settings → Library caretaker** offers one **Free up** suggestion when there are eligible titles. It opens
the same review, limited to those titles. A title must have gone 183 days without a watch, addition or
index change to any copy. That also excludes new additions with old modification times. A single in-use or
protected file excludes the whole title. The suggestion never schedules work or changes the quiet-hours
passes. A person can still choose an eligible episode separately in Manage library.

**Undo** is available in the review's **Set aside** list for every held file from this feature, including
older files beyond Settings' eight recent actions. Each move uses the caretaker's existing route, holding
folder and retention setting. The space is still occupied until the caretaker runs its normal purge after
the Undo interval. A slow move may finish on a later caretaker check. The full Undo interval starts
when the copy becomes available to put back. Switching the caretaker off pauses purge. Checks still
finish manual moves and Undo requests. Putting a copy back leaves it alone until **Tidy again**. The existing protection for season downloads applies even when a pack has finished. An
episode inside one cannot be moved independently.

### How the review works

- The two new handlers use the caretaker's administrator and CSRF dependencies, including the TV and LAN
  limits. GET `/api/caretaker/library?summary=true` returns only title count and bytes. GET without that
  parameter returns the review tree, held actions and retention settings. Neither Home nor the normal
  Library request builds this tree. Only the administrator's button imports `library-use.js`.
- `app/library_use.py` groups video rows using the Library's identity, cached matches and folder splits.
  It never asks an external catalog or builds everyone's Continue cards. It uses indexed reads of saved
  points and successful player starts by media id, and the title index of My List. Only request-local
  sets distinguish people across files. Answers contain counts, whole UTC days and household flags. No
  names, save positions, devices, list payloads, attribution, paths or per-person histories are carried
  over from those records.
- Finished means reaching playback's finish line. For a show or season it means finishing every distinct
  episode held locally. Continue and review both check whether a download has actually finished the file,
  including an individual episode in a pack. While the file is incomplete a point at its full duration
  cannot advance the show. A stop just short of the end still counts as partway through. When one
  episode could displace another's next card, review uses Continue's two queries for that viewer.
  Both reads exclude unreachable saves, merge ordinary progress with stops near the end of an
  unfinished download and take the newest 50. Even a single-title recheck includes films in that
  limit. Older partial saves still protect their own files. A person with progress on a subset
  counts once as partway through. Even a hidden
  positive save below the finish line protects its file. A brief peek below Continue watching’s threshold
  or a hidden partial does not replace the latest finish. For recent provisional episode points the
  review runs Continue’s reachability check with the same download list. A point the viewer cannot
  reach never displaces their next card. The review protects both the finish that supplies a card and
  the next episode itself. Continue and review use the same catalog or local episode ordering rule.
  A missing catalog episode can still have a next card. List matches use the known
  title id or a conservative normalized name match. Same-name titles may be kept together.
- A review checks `kept_because` with one snapshot of active players, pending saves, recent playback and
  indexed download paths. Unknown downloads protect the downloads root. POST `/api/caretaker/library`
  rechecks one file at a time under the caretaker locks, including its reviewed fingerprint, current
  household facts, download state and the file on disk. The original suggestion must still qualify when
  selected there. A stale choice is refused. A slow move can still be moving when the request returns.
- The review checks physical file identity across titles and roots before limiting a move to one title.
  It applies the caretaker’s device and inode check and Library health’s sparse-file threshold. An alias,
  a hard link, an unreadable path or a never-downloaded file has no pick and contributes no suggested bytes.
  A nested root can be the only one listing an extra. The caretaker resolves its path against the
  downloads root and checks the downloader’s content path or save folder and name. A file managed
  by the downloader cannot be renamed through the nested root, even if that root is writable.
- A manual move is recorded as `prune`. A lost downloader reply leaves the move pending until a check
  can confirm the outcome on disk. The indexer leaves the media id for the caretaker to remove during
  a move or the recovery period for a previous failed move. Get & play checks the original path of
  those pending copies and omits one that has already moved. When matching a finished download by
  path, it checks the action and hash again. A stale download list cannot bring back the missing media
  id or leave Play waiting for it to be indexed. If a download is removed and the same release is
  downloaded again, Play requests a scan when the replacement exists at the original path and has
  no index entry yet. The next poll after indexing can play the new media id even with the same hash.
  If another hash also claims that path, the older held download cannot borrow the replacement's file.
  Partial indexes on caretaker actions keep these lookups separate from the full action history.
  Saving the points and removing the library
  row share a transaction with respect to account deletion. The private Undo stamp preserves the
  provisional flag even without a surviving duplicate. Older stamps without this flag restore unverified
  points. The existing deletion scrub and Undo checks still apply. The stamp is never sent to the page.
- The downloader keeps a finished copy in `.clearstream-removed` until Undo or expiry. Get & play and
  Downloads omit it even if the request tracks its exact hash. Adding that hash returns 409 so Play
  can try a different copy. Undo moves the file back and makes the download usable again. If the
  downloader reports only the save folder and name, both playback and the caretaker combine them
  for the same path check. A lost move reply invalidates the downloader client's cached reads, including
  any in flight when the move began. Undo stays in `restoring` until the disk and downloader
  agree. The next check restores progress after a successful move or offers Undo again if the file
  stayed set aside. The audit write for a manual move runs on a worker thread.

### Resolving file conflicts during recovery and Undo

A slow move or restart can put a different file at a familiar path. Only remux actions create temporary
outputs. Each reserves a unique hidden sibling. The caretaker records its name, device, inode, size and
nanosecond modification and change times. It keeps a descriptor open while FFmpeg writes and records
the resulting version from that descriptor. A prune never tries to clean up a remux output.

Local cleanup, remux Undo, local expiry and the hard-link move fallback share one deletion helper.
It checks the full version and keeps the file open so its inode cannot be recycled. It then renames
the file to a random `.clearstream.quarantine.*` name in the same directory. Linux changes the change
time on link and rename. The helper checks all five fields against the open file again after each
operation and requires the other four fields to match the original record throughout. Only a verified
private name can be unlinked. If verification fails, the helper tries to restore the name without
overwriting another arrival. It logs a conflict and keeps the file if restoration is unsafe.

An interrupted write, an older incomplete stamp or a change to the file can prevent verification.
Inspect any retained hidden sibling before moving it. When an unverified output occupies the library
path, move it somewhere safe before retrying Undo. The caretaker keeps the held original in the meantime.

If another file arrives while Undo claims its action, the request returns 409 and leaves the original
held. Move the other file out of the way before trying Undo again. On Linux local renames use
`renameat2(RENAME_NOREPLACE)`, so a later arrival also wins without losing either file. The downloader
has its own move operation. A conflict detected after the claim prevents sending the move to it.

Setup uses the normal app deployment and database initialization. No new service or configuration is
needed. See [the Day 40 receipt](days/day40-library-in-use.md) for checks and remaining limits.
