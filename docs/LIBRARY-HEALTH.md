# Library health

Every library file is checked automatically and cheaply, so a damaged or incomplete download is flagged
for replacement instead of being discovered mid-film. Code: `app/health.py` (checks, storage, background
monitor) and `app/routers/health.py` (API). Tests: `tests/test_health.py`.

The motivating case: the playback fuzzer (`scripts/vod_fuzz.py`) found that the Hallowmark episode "Vesper"
has an audio track that ends at 8:13 of a 48-minute file. Nothing in the app noticed. The health check now
reports it as **bad: "Audio stops at 8:13 of 48:21"**.

## What is checked

`health.check(path, kind)` runs a few bounded `ffprobe`/`ffmpeg` reads. It never decodes the whole file.
Every subprocess runs under `nice -n 19` and `ionice -c 2 -n 7` when those tools exist. The lowest
best-effort class is used rather than the idle class, which can starve a check indefinitely on a disk that
is never idle.

| Check | How | Issue codes | Severity |
|---|---|---|---|
| Opens as media | `ffprobe -show_format -show_streams`. A non-zero exit or no streams means unreadable. | `unreadable`, `empty` | status `unreadable` |
| Has the right streams | A video file needs a picture stream (cover art is ignored). An audio file needs sound. | `no_video`, `no_audio` | bad |
| Video without sound | No audio stream at all. | `no_audio` | warning |
| Has a duration | Format duration, or the longest stream duration. | `no_duration` | bad |
| Not tiny | Average bitrate below 50 kbit/s (video) or 8 kbit/s (audio-only) for the stated duration. | `too_small` | bad |
| Every stream reaches the end | Packet headers in the last 10 s (`-read_intervals`, absolute end time). A missing stream is **located**: 8 coarse probes plus one at end−60 s, then a binary search with 4 s reads, then one read for the exact last packet. | `audio_ends`, `video_ends`, `truncated` | see below |
| No gaps | At 10/50/90 % of the runtime, every stream must have packets in the next 2 s. | `audio_gap`, `video_gap` | bad (warning for a secondary audio track) |
| Decodes cleanly | A 2 s decode (`ffmpeg -v error -ss T -t 2 -i … -f null -`) at 10/50/90 %, using only the streams present there. Error lines are counted. Lines from the null muxer itself (`[null @ …]`, harmless timestamp complaints after a seek) are ignored. | `decode_errors` | warning; bad at 10 or more errors, or errors in every sample |

How severe an early stream end is:

- All expected streams stop early: `truncated`, bad ("The file stops at 12:04 of 48:21; the rest is missing").
- A stream ends within the last 60 s: fine. Encodes often trim trailing silence.
- A stream ends within the last 5 % of the runtime: warning ("Audio stops at 2:06:58 of 2:11:55, near the end
  (the credits may be silent)"). Two library films do this: Hollowmere (4K) and Fuller's Landing (YIFY). Each
  file's own metadata confirms the audio track is shorter than the video.
- Earlier than that: bad. The exception is a secondary audio track (another language or commentary) while the
  main (default) track is complete, which is a warning.

Result shape (stored as JSON and returned by the API):

```json
{
  "status": "bad",
  "issues": [{"code": "audio_ends", "severity": "bad", "message": "Audio stops at 8:13 of 48:21", "at_seconds": 493.1}],
  "checked_at": 1763262000.0,
  "version": 1,
  "duration": 2900.982,
  "size": 649054006
}
```

`status` is the worst of the issues: `ok` | `warning` | `bad` | `unreadable`. `at_seconds` is present when the
problem has a position. `version` is `health.VERSION`. Bump it whenever the checks change, and every file is
checked again by the background sweep.

### Why the reads look the way they do

- ffprobe's `-read_intervals START%+LEN` counts `LEN` from where the seek *lands* (a cluster or keyframe that
  can be seconds before `START`), so a short window could end before `START`. Health always passes an
  absolute end, `START%END`.
- FFmpeg with a stream that has no more packets reads on to the end of the file looking for one, even with an
  input `-t`. On "Vesper" a 2 s sample took 30+ s. Each decode sample is therefore preceded by a cheap packet
  probe at that point, and only the streams present there are decoded. The probe doubles as gap detection.
- The end read is 10 s, not 60 s: a 4K remux carries about 75 MB per 10 s, and a cold 64 s read of one took
  over 20 s on the library disk.

## Cost

Measured on 2026-11-16 inside the production container on the library disk (NTFS over FUSE), all 78 library
files, read-only, one at a time. The app had just restarted and was running its own startup scan and probes:

- 71 files got a verdict in 523 s in total, a mean of 7.4 s.
- 1–2.7 GB 1080p films and episodes: 1–11 s, usually 1–6 s. The same 1.25 GB film took 8–18 s in an earlier
  cold run while the host's load average was about 11.
- 4K files (6–20 GB): 5–68 s. Two timed out (a 20 GB 4K remux, and a 0.5 GB episode right after the restart),
  so they produced no verdict and are retried later.
- A file with a stream ending early pays for the search: about 20 extra packet probes of 0.1–0.5 s each.
  "Vesper" took 3–10 s in total.
- A garbage or truncated-MP4 file is rejected by the first ffprobe in well under a second.

Verdicts on that run: 73 ok, 2 warnings (Hollowmere and Fuller's Landing, silent credits), 1 bad ("Vesper"),
2 not checked (timeouts). No false positives: each flagged file was confirmed against its container metadata.

Timeouts: 30 s per packet probe, 45 s per decode sample, scaled with file size: one step per 5 GB, up to
4x for files of 20 GB and more (`_timeout`), so a cold 4K remux gets a verdict instead of staying unchecked. A timeout, a missing tool or a missing file raises
`CheckFailed`. That produces no verdict and stores nothing, so a slow disk never marks a good file as broken.

## Storage

Table `media_health` (in `app/db.py`), one row per media id. `ON DELETE CASCADE` removes the row with its media row.

| Column | Meaning |
|---|---|
| `media_id` | `media.id` |
| `rel_path`, `size`, `mtime` | the file as it was when checked (stat taken just before the check) |
| `version` | `health.VERSION` used |
| `status`, `result`, `checked_at` | verdict, full JSON result, time |

A stored result is current only while `rel_path`, `size` and `mtime` equal the media row, which the indexer
keeps up to date. A file that changed shows as `unchecked` and is checked again.

## Scheduling

`HealthMonitor` (`health.service(state)`) is started in the app lifespan next to the warm-up prober. It is
registered as an indexer listener: `MediaIndexer.listeners`, called after a scan wrote changed rows or after
`index_file`.

- **New and changed files first.** The candidate query orders never-checked or changed files by
  `indexed_at DESC` before files that only carry an old `VERSION`. A new download is picked up as soon as the
  indexer records it.
- **One file at a time**, with a 5 s pause between files. After a pass it sleeps until the indexer pokes it,
  until the next retry is due, or for at most an hour.
- **Not while the disk is busy.** `health.busy()` returns a reason and the monitor waits 60 s and asks again.
  The reasons: a library scan is running; an HLS or native-HLS (VOD) session was touched in the last 60 s; a
  progressive conversion holds a slot; or any account saved a playback position in the last 60 s (the player
  saves every 15 s, which also covers direct play). There is no lower-level disk I/O signal in the app.
- **Not while downloading.** Files in the downloads root that belong to an unfinished qBittorrent torrent
  (`watch.unfinished_local`, as in the warm-up prober) are skipped and retried after 5 minutes. When
  qBittorrent cannot be reached, the downloads root is skipped entirely. Any file modified in the last
  5 minutes is also skipped, because it may still be changing.
- Files whose check could not run (`CheckFailed`, or the file vanished) are retried after 6 hours.
- `POST /api/media/{id}/health/check` runs immediately and ignores the busy signal. Checks never run
  concurrently. Since day 7 (docs/SECURITY.md "Day 7: PT-16 to PT-19") it refuses a file still downloading, and
  a member's request is limited (below).

## API

All routes need a session. The POST also needs the `X-CSRF-Token` header.

`GET /api/media/{id}/health` returns the stored result (above) plus `"stale": true|false`, where `stale` means
it was produced by an older `VERSION`. It returns `{"status": "unchecked"}` when the file was never checked,
or `{"status": "unchecked", "changed": true}` when the file changed since. Unknown id: 404.

`POST /api/media/{id}/health/check` checks now and returns the fresh result. Unknown id or missing file: 404.
When the check could not run: 503 with a reason. Day 7: a file still downloading (`watch.unfinished_local`) is
409 "This file is still downloading…", for everyone. A member whose file has a current result (unchanged file,
this `VERSION`) gets that stored result back without a new check; a member's fresh checks are limited to 6 per
10 minutes (`MEMBER_CHECKS`, `MEMBER_CHECK_WINDOW` in `app/routers/health.py`), then 429 with `Retry-After`. The
administrator's checks always run. A member's `GET /api/health` leaves out, from `items`, the counts, `total`,
`checked` and `checking`, the downloads in progress that member can't open (PT-13's rule).

`GET /api/health` returns the library summary (example):

```json
{
  "counts": {"ok": 72, "warning": 2, "bad": 1, "unreadable": 0, "unchecked": 3},
  "total": 78,
  "version": 1,
  "checking": null,
  "items": [{
    "id": 27089,
    "title": "Hallowmark",
    "subtitle": "S2 · E6 · Vesper",
    "media_kind": "video",
    "rel_path": "Hallowmark …/Season 2/Hallowmark - S02E06 - Vesper.mkv",
    "size": 649054006,
    "status": "bad",
    "issues": [{"code": "audio_ends", "severity": "bad", "message": "Audio stops at 8:13 of 48:21", "at_seconds": 493.1}],
    "checked_at": 1763262000.0,
    "replace": {"kind": "series", "title_id": "…", "season": 2, "episode": 6, "query": "Hallowmark"}
  }]
}
```

- `items` lists every current result that is not `ok`, worst first (unreadable, bad, warning), then by title.
  It is capped at 500.
- `rel_path` and `played` are in the administrator's answer only (day 5, "Day 5" below); a member's items name
  the file by catalog title and subtitle only.
- `checking` is the media id being checked right now, or null.
- Titles come from `app.display.describe`, the same catalog matching the library uses. `replace` carries what
  the UI needs to find another copy: `kind` (`movie`, `series` or `audio`) and `title_id` open the title page,
  or feed `GET /api/entertainment/releases/{kind}/{title_id}?season=&episode=`. `title_id` is null when the
  catalog does not recognise the file; `query` is then the cleaned name to search for. For multi-episode files,
  `episode` is the file's last episode, as in `display.describe`.

## Known limitations

- Sampling, not verification. Corruption between the sample points (a smeared minute in the middle) is only
  found if it falls in a 2 s sample or removes a stream at 10/50/90 %. A full decode would catch it but costs
  minutes per film.
- A stream that ends 10–60 s early, or a gap shorter than the space between sample points, is not reported.
- The end check trusts the container's duration. If a muxer set the duration from a subtitle track that runs
  past the picture, the file could be reported as truncated.
- Very large 4K remuxes could exceed the fixed 30 s probe timeout on a cold, busy disk (one 20 GB file timed
  out in the first full run). Limits now scale with size; a file that still times out stays `unchecked`
  and is retried every 6 hours.
- Decode-error thresholds were calibrated on this library (no false positives across 78 files). Unusual codecs
  may print benign `-v error` lines and show as warnings.
- The busy signal knows about Clearstream's own playback, scans and conversions only. Other programs using the
  disk (qBittorrent downloading, a Samba copy) do not pause the sweep. Low CPU and I/O priority keeps its
  impact small.
- Checks of files in extra library roots (not the downloads root) do not consult qBittorrent. Only the
  5-minute settle rule protects files being copied there.
- Results reach the owner in the app only (no phone notification for a newly damaged file yet).

## Where the owner sees it

- **Settings → Library health**: how many files are checked, how many are damaged or might have a
  problem, what is being checked now, and one row per problem file with its plain-English issue
  ("Audio stops at 8:13 of 48:21"). **Find another copy** opens the title page when the catalog knows
  the file (`replace.title_id`), otherwise **Search for it** searches by name. **Check again** re-runs the
  check and refreshes the list.
- **Title page**: a damaged local copy carries a warning under "In your library" with **Find another
  copy**, which opens the version chooser for that film or episode. In the chooser, "Already in your
  library" becomes "Your copy has a problem … choose a version below to replace it".
- **Player**: opening a copy known to be damaged or unreadable shows "This copy has a problem: …" in the
  status pill.
- The summary is cached for 2 minutes in the page (`libraryHealth()` in `app/static/app.js`).
- Validation: a synthetic film whose audio stops at 0:40 of 3:00 was reported `bad` / `audio_ends`
  with `at_seconds: 40.0`. Real Chrome showed it in Settings (desktop and 390 px phone widths) and the
  player showed the note.

## Day 4: spots a player couldn't play through (2026-11-21)

The checks sample a film at three points; a viewer's player sees all of it. When the web player's repair of a damaged
spot ends on "This copy is damaged", or it skips past one ([IOS-PLAYBACK.md](IOS-PLAYBACK.md) "Day 4"), it posts
`event: "damaged"` with `damaged_at` (seconds) to `POST /api/media/{id}/diagnostic`, which already logged player
faults (rate limited per account, `DIAGNOSTICS_PER_MINUTE`, 30). The spot is now kept, so the title page warns before
the next Play.

- **Validation** (`PlaybackDiagnostic`): `damaged_at` is a finite number from 0 to 1,000,000, given with `damaged` and
  only with it (422 otherwise); an unknown media id is 404. The route's member-media rule (security team, day 4)
  applies as to every per-id route.
- **Storage**: table `media_damage` (`app/db.py`): `media_id`, `at_seconds`, the file's `rel_path`/`size`/`mtime`
  when reported, `reports`, `reported_at`. `health.report_played`: a report within `PLAYED_MERGE_SECONDS` (30) of a
  known spot counts towards it and keeps the earlier time (where a player stopped can be a buffer late); at most
  `PLAYED_SPOTS_MAX` (5) spots a file (more are answered but not kept); a spot nobody reports again for
  `PLAYED_KEEP_SECONDS` (90 days) is forgotten; a changed file (path, size or mtime) starts clean.
- **Reading** (`health.with_played`): `GET /api/media/{id}/health` and `GET /api/health` add an issue
  `{"code": "played_damage", "severity": "warning", "message": "This copy may glitch around 47:09 (a player couldn’t
  play through it)", "at_seconds": 2829}`. An ok file becomes `warning` (and counts as one in `counts`); a worse
  verdict stays; a file never checked is `warning` with `"unchecked": true`, still counted as unchecked, and listed in
  `items` with `checked_at: null`. The title page's health note and the chooser's "Your copy has a problem" show it
  through the existing `healthProblem`/`healthLine` path; the Settings list shows it as "Possible problem".
- **Why a warning**: one device's report is real evidence (its repair failed or it skipped), but the copy may play on
  another device; "may glitch" is what is known. The player's own timeline marks (`healthMarks`) read only bad and
  unreadable results, so a player-reported spot shows on the title page and in Settings, not on the timeline.
- **Tests**: `tests/test_d4_player.py` (6): the title page's and the file's answers, a checked ok/bad file, merging and
  the five-spot cap, a replaced file, validation, the shared rate limit. All fail on ee5d6bc (the event was refused).
- **Limits**: any signed-in account can report a spot for a file it can reach (at most five, warnings only, 30 reports
  a minute); "Check again" does not clear them (the samples rarely cover the spot), so a false one lasts until the
  file changes or 90 days pass. No delete route yet (review fixes below: confirmation by a second account, and an
  administrator's delete).

### Day 4: review fixes (2026-11-21)

Review-fix team. One account's player (a bad link, a device the frozen-picture rule misreads, or on purpose) could
warn the whole household off a healthy film. Now:

- `media_damage` has `reporters` (JSON list of usernames, at most 8) and `confirmed` (`app/db.py`; added by the
  column migration to a database made by the day-4 build; production never had the table). `health.report_played`
  takes the reporting username and whether it is the administrator.
- A spot is shown to everyone once **two different accounts** reported it, or the **administrator** did; before that
  only to the accounts that reported it and to the administrator (`_PLAYED_VISIBLE`, used by `stored` and
  `summary_rows`; the routes pass the viewer).
- `DELETE /api/media/{id}/health/played` (administrator, CSRF): forgets every spot of the file (204). API only; no
  button yet.
- Tests: `tests/test_d4_review.py` (the reporter, the administrator and a third account's views; confirmation by a
  second account and by the administrator; the delete, refused to a member). `tests/test_d4_player.py` unchanged (its
  reports are the administrator's, confirmed at once).
- Limits: the five-spot cap is per file, so one account can still fill it with unconfirmed spots that block others'
  new ones (they still merge into those spots, which confirms them).

## Day 5: the administrator's spot list, and a cap per account (2026-11-22)

Admin-health team. Day 4 kept the spots players couldn't play through, with an administrator-only delete but no
button, and one account could fill a file's five spots (and many files) with unconfirmed ones.

- **Settings → Library health lists each player-reported spot** under its film (administrator only; the panel is in
  the Server group, which members never get): the time, how many accounts reported it (a count, never the names),
  how many reports, the latest report ("last 2 hours ago"), and whether everyone is warned ("Everyone is warned") or
  only its reporters ("Only the accounts that reported it are warned"). **Confirm** (unconfirmed spots only) warns
  every account; **Clear** forgets that one spot. Both use `api()` (CSRF header; the step-up retry if a route ever
  asks for it), toast only after the server said 204, and re-read the list. Films with spots are listed even past the
  list's first 30 rows. Code: `showHealth`'s `spotRow`/`spots` in `app/static/app.js`, `.health-spot*` in
  `styles.css`.
- **API** (`app/routers/health.py`):
  - The administrator's `GET /api/health` items carry `played`: `[{"at_seconds": 2829, "reporters": 1, "reports": 1,
    "confirmed": false, "reported_at": 1763700000.0}]`, earliest first (`health.played_details`, current spots only).
  - `POST /api/media/{id}/health/played/confirm` `{"at_seconds": 2829}` (administrator, CSRF, PT-13's per-id rule):
    204, or 404 when the file has no current spot at exactly that time (cleared, forgotten, or the file changed).
  - `DELETE /api/media/{id}/health/played?at=2829` forgets one spot; without `at`, every spot of the file (day 4).
  - Not behind step-up (`RecentAuthDep`): unlike deleting an account or files, either action is undone by the next
    player report or the other button. `test_every_per_id_media_route_carries_the_check` now counts 21.
- **Per-account cap** (`health.report_played`, `PLAYED_ACCOUNT_FILE_MAX` = 3, `PLAYED_ACCOUNT_MAX` = 20,
  `PLAYED_ACCOUNT_WINDOW` = 30 days): a member's report that would be a new spot is not kept when that account
  already holds 3 unconfirmed spots in the file, or 20 unconfirmed spots across the library reported in the last 30
  days. Past the 20, its report near another account's spot is counted (and it sees that spot) but does not confirm it
  for everyone; a third account in good standing still does. Reports near the account's own spots still count. A spot
  that is confirmed (by a second account or the administrator) no longer counts towards anyone's cap; the
  administrator is not capped. The player is answered 204 as before (it has nothing to do differently).
  - Why drop rather than "keep for the reporter only": an unconfirmed spot already shows to its reporter only; the
    harm was the slot it takes in the file's five, which refused other accounts' new spots. Dropping frees it. The
    reporter loses its own reminder past the cap, which only an account with 3 open spots in one film or 20 across
    the library hits.
- **Members' `GET /api/health` no longer carries `rel_path`** (the day-4 server review): title, subtitle, kind, size,
  status, issues and `replace` (whose `query` is the catalog's title, or the cleaned name the library shows).
  Nothing in the web app read it.
- **Tests**: `tests/test_d5_health.py` (6: the per-file cap and its exemptions, a confirmed spot freeing a place, the
  20-spot cap and the no-confirm rule and the 30-day window, the administrator's list and members' names-only answer,
  Confirm with its refusals (member 403, no CSRF 403, wrong time 404, bad body 422, changed file 404), Clear of one
  spot or all). All 6 fail on fb5f97f (`scripts/sandbox/on-head.sh`). `tests/d5_health_admin.cjs` (4, real headless
  Chrome through `tests/sheet_browser.js`): the administrator's rows and buttons, Confirm posting the exact spot and
  Clear deleting only `?at=600` with the list re-read, a failed Confirm showing the server's words and no success
  toast, no panel for a member, no sideways scroll at 390 px. 3 fail on fb5f97f; the member test holds there too
  (a guard). Related files: `test_d4_review.py`, `test_d4_player.py`, `test_health.py`, `test_security_d4_media.py`
  (count 20 → 21): 42 passed with `test_d5_health.py`.
- **Limits**: the caps are per account, so two accounts together can still fill a file (3 + 2), but two accounts can
  already confirm each other's spots. A dropped report is only in the diagnostic log line. The list shows how many
  accounts, not which (PT-7's rule on account names); the database has the names if the owner needs them. The
  administrator's `GET /api/health` reads the spot details for up to 500 listed files in one query.
- **Review fix (day 5, F8)**: Confirm and Clear redraw the list, which took the focus with the pressed button. The
  focus now goes to that spot's next button (Clear, once confirmed), else the next spot's first button, else the
  file's heading (`tabindex=-1`), and only when the focus was lost meanwhile. `tests/d5_review.cjs` R6 (headless
  Chrome). `test_every_per_id_media_route_carries_the_check` now counts 22 (the administrator's
  `DELETE /api/media/{id}/copy-refused`, docs/IOS-PLAYBACK.md "Day 5: review fixes").

## Day 6: the counts match the rows (U5-6, 2026-11-22)

Server team, day 6. Production's `/api/health` answered `"warning": 0` while one of its items was a `warning` (a
`played_damage` spot on a film never checked). Settings said "0 of 14 files checked · none damaged" above that row,
with no "1 with possible problems". `summary_rows` moved a file from `ok` to `warning` only when its check said ok,
and only for files in the listed rows (`PROBLEMS_MAX`). An unchecked file with spots stayed counted as unchecked.

- **Counts** (`app/health.py` `summary_rows`, one SQL query): a file with a current spot that this view may see
  (`_PLAYED_CURRENT` and `_PLAYED_VISIBLE`) counts as `warning` when its check found nothing worse, or when it has no
  current check, which is what its row says (`with_played`). This covers every file, not only the listed ones. Whose
  view: a member counts the spots that member is shown (confirmed ones and their own), and the administrator counts
  all of them, as the items do.
- **`checked`** (new in `GET /api/health`): the files with a current check. Because an unchecked file can now count
  as a warning, the counts no longer give "N of M files checked". Settings reads `checked`, and falls back to the old
  sum for an older server (`app.js` `showHealth`). So the production case now reads "0 of 14 files checked · none
  damaged · 1 with possible problems".
- `summary_rows` returns `(counts, rows, checked)`. Its only caller is `routers/health.py` `summary`.

**Validation.**
- `tests/test_d6_server.py` (U5-6, 3 tests): the unchecked file with a spot counts as 1 warning and 0 checked. One
  member's unconfirmed spot counts for her and the administrator, not her cousin, until it is confirmed. A file past
  `PROBLEMS_MAX` is still counted.
- `tests/d6_server.cjs` 5 checks the Settings line in headless Chrome.
- All fail on 27205bd (`scripts/sandbox/on-head.sh`). `tests/test_d4_player.py`'s "not checked: counted as
  unchecked, as before" was updated to the new rule (warning 1, checked 0).

**Limits.** A stale check (an older `VERSION`) still counts as checked, as before. The title page's note reads the
items, which were already right.

## Day 7: the sound's spots, and the focus after the last Clear (2026-11-22)

Server team, day 7.

- **The sound's spots.** A player's damage report with `trigger: "sound"` is now stored as the sound's
  (`media_damage.sound`). A file whose spots are all the sound's says "The sound may drop out around 0:59 (a
  player lost the sound there)" (issue `played_sound`) instead of "This copy may glitch". One report about the
  picture near it makes the spot a glitch again. The administrator's `played` list carries `sound` per spot. Details
  and tests: [SECURITY.md "Day 7: server"](SECURITY.md#day-7-server), item 1.
- **U6-7, the focus after the last Clear.** The user team saw it on day 6 (scratchpad `ut6/admin2.txt`): clearing a
  file's last spot takes the file off the list, so its row and its buttons are gone, and the focus fell to the page
  (`<body>`).
  - `showHealth` now remembers the order of the files listed before. Once the file has gone, the focus moves to
    the next file's heading, or else to the one before it. When the list is empty, it moves to the summary line
    ("10 of 10 files checked · none damaged"), which can now take the focus.
  - The page's scroll position is kept across the redraw, and the focus moves without scrolling, then only as far
    as needed to keep it in view.
  - Before, the redraw left the page where the browser put it.
  - **Tests:** `tests/d7_server.cjs` 2 and 3. In the middle of the list the focus goes to the next file, and the
    page stays within the removed row's height of where it was. The last file in the list goes to the file before
    it, and the only file goes to the summary. Both fail on d5f98e5, where the focus is on `<body>`.

## Day 8: server: player reports per device, and results stored from unfinished files (2026-11-22)

### Reloads after leaving the app, and refused Picture in Picture, per device

`app/health.py` `count_report`, `player_reports`, `REPORT_EVENTS`; `app/db.py` table `player_reports`;
`app/routers/media.py` `playback_diagnostic` and `_count_report`; `app/routers/health.py` `summary`;
`app/static/app.js` `playerReportsList` (new), with one line in `loadSystem`'s `showHealth`.

**Why.** Day 7 had the players report `left_reload` (a failure while the page was out of sight loaded the film again)
and Picture in Picture's steps (`pip`). They went to the log only, so a device that kept reloading, or refused Picture
in Picture, showed up only to someone reading logs.

**Now.**
- A `left_reload` report, and a `pip` report whose step is `refused`, are counted in `player_reports`. The key is the
  account and the device, where the device is the sign-in's name in the devices list ("Safari on iPhone", "TV",
  "Clearstream app on iPhone"). The row keeps a count, `first_at` and `last_at`. The other `pip` steps (requested,
  entered, left) are no trouble and aren't counted. The log line is unchanged.
- The count is a convenience. Its write waits `REPORT_WRITE_WAIT_MS` (250 ms) for the lock and is dropped in a disk
  stall, logged as "player report not counted". The report still answers 204.
- The administrator's `GET /api/health` gains `player_reports`: the 20 newest account-and-device rows,
  `{account, device, left_reload, pip_refused, first_at, last_at}`. A member's answer has no such field.
- Settings → Library health lists them under the files, "Devices whose player reported trouble:", one row per device:
  "Safari on iPhone · rowan", then "3 films loaded again after the app was left · Picture in Picture refused 1 time ·
  last 2 minutes ago". A zero is never written out, and with no reports nothing is added.
- The migration is the new table only (`CREATE TABLE IF NOT EXISTS`). The rollback image ignores it.

**Validation.**
- `tests/test_d8_server.py` section 5 has 2 tests: counts per account and device, newest first, only `refused` among
  the `pip` steps, and none for a member; a report in a 1 s lock hold still gets 204 and is not counted.
- `tests/d8_server.cjs` has 2 tests in real Chrome: the rows' words, and nothing added without reports.
- Both of section 5's tests fail on 3b37e3c, and so does the first browser test. The "nothing added" browser test is
  a guard that passes there.

**Limits.** Kept for good, with no Clear: `last_at` says how recent a row is. The device name is the sign-in's, so
two iPhones in one account with the same browser share a row.

### Results stored from files that were still downloading (PT-16's old effect)

`app/health.py` `_problem_rows`, `unfinished_checks`, `clear_results`, `HealthMonitor.clear_unfinished`, and
`run_forever`, which calls it once per start.

**Why.** Before day 7, a check on demand ran on an unfinished file and stored its missing parts as damage. One example
was the pentest's "34770 decoding errors". The result stays "current" while the file's indexed size and mtime match it.
Day 7 stopped new ones, except while qBittorrent can't be reached, but kept the old ones.

**What is known, and the rule.** Whether a file was unfinished when it was checked can be told from qBittorrent:
- the download holding the file is **still unfinished**, or
- its **`completion_on` is after the result's `checked_at`**.

`unfinished_checks` applies exactly that, and only to **problem** results (bad, unreadable, warning) of the downloads
folder that are still current. Those results are deleted, each only as it was read (`checked_at`), so a result stored
meanwhile stays. The file then reads "unchecked", and the background pass checks it again once its download is
complete. Nothing else is touched:
- an `ok` result;
- a file in no download qBittorrent lists, whose history is unknown (kept, not guessed);
- a finished download without a completion time;
- the other library roots;
- the spots players reported (`media_damage`).

It runs at every start, before the first pass, once qBittorrent answers (the review made it run once, and keep
complete files: "Day 8 review fixes (server A)" below). Without qBittorrent it waits for the next
round. It is idempotent: a deleted result isn't found again, and a result stored after completion never matches.

**A pack's episode.** qBittorrent's `completion_on` is the whole download's. An episode finished earlier in a pack
still coming is removed too and checked again. That costs one more check (1.2–1.6 s), never a wrong result kept.

**Production, read only** (`SELECT` on the live file, 2026-11-22): 104 ok, 2 warning, 3 bad, all current, all in the
downloads folder. The candidates are media 78526 ("3 decoding errors in short samples", checked 5 minutes after its
last write, on 11-21 13:38), 27089 and 34004 (checked 11-16, 12–13 days after their files' last write). Which of them the
pass removes depends on qBittorrent's `completion_on` for their downloads, which wasn't read: it is the owner's
qBittorrent, and the brief keeps it read only. The pass logs "removed health results stored while the file was still
downloading" with the count and the ids.

**Validation.** `tests/test_d8_server.py` section 6 has 4 tests:
- six files: still coming, finished after the check, finished before it, in no download, an `ok` one, and a pack's
  episode. Exactly the first, the second and the pack's are removed, and a second pass removes 0;
- qBittorrent down: nothing removed, and the pass is asked again;
- a result stored after the read is never removed;
- the rule alone, where `AB/x.mkv` is not inside download `A`.

All 4 fail on 3b37e3c. `tests/test_health.py` and `test_d5_health.py` pass.

## Day 8 review fixes (server A): the cleanup of unfinished results runs once, and keeps complete files (2026-11-22)

`app/health.py` `PT16_SINCE`, `CLEARED_KEY`, `unfinished_checks` (new `finished` argument),
`HealthMonitor.clear_unfinished`, and the comment in `run_forever`.

**Why.** `unfinished_checks` judged completion per download, and `clear_unfinished` ran it at every start. That had
two effects:
- A complete episode in a pack still downloading lost its true "bad" result at every restart. So did a complete file
  in a dead download stuck at 99.99%. Each time the background pass read the file from the film drive again, and
  stored the same result.
- A result checked after day 7 (PT-16), when checks already refuse unfinished files, was removed whenever its pack
  finished after the check.

**Now.**
- **A complete file keeps its result.** `clear_unfinished` asks `watch.finished_files` which stored paths qBittorrent
  reports complete inside an unfinished download. Only the downloads holding a stored problem result are asked, with
  the shared cache. `unfinished_checks` skips those paths. That is sound because the result is current: the file's
  size and mtime are unchanged since its check, so a file complete now was complete then.
- **Only results stored before PT-16.** `PT16_SINCE` is the day-7 deploy, 2026-11-22 09:05 UTC (merge ae38a2b).
  Results with a later `checked_at` are never looked at.
- **Once, not at every start.** After a run with qBittorrent answering, `CLEARED_KEY` (`health:unfinished_cleared`,
  in the settings table) holds the time it ran. Later starts find it, answer 0 and ask nothing. Without qBittorrent
  nothing is removed or marked, and the next round (or start) tries again.

**Validation.** `tests/test_d8_review_a.py` section 2 has 5 tests:
- A pack still downloading, with E01 complete and E02 at 20%, and a single file at 40%, all checked the day before
  PT-16. E02's result and the single file's are removed. E01 keeps "bad"; it was removed before the fix.
- A second start removes nothing and doesn't sweep again. A result stored after the first run stays "bad".
- qBittorrent down: nothing removed or marked, and the next start does the cleanup.
- Results stored after `PT16_SINCE` are never removed.
- The rule alone: a dead download at 99.99% keeps its complete file and removes its unfinished one. A post-PT-16
  result is skipped. Without the file list the rule behaves as before.

All 5 fail on bfbbab2 (`on-head.sh --after`) and pass in the working tree. They also pass in the production image
(Python 3.12, `--ci`). `tests/test_d8_server.py` section 6 still passes. One line in its `downloads` fixture changed:
its results are now stored an hour before `PT16_SINCE` rather than an hour ago, because later ones are never looked
at. `test_health.py` and `test_d5_health.py` pass.

**Production, read only** (`SELECT` on the live file, and `stat` of the three files, 2026-11-22). The 3 bad rows are
all current, all in the downloads folder, and all checked before `PT16_SINCE`, so none is excluded by time. Their
files' `stat` (metadata only, no reads):

| media | file | checked | last write | allocated / size |
|---|---|---|---|---|
| 78526 | Quiet Lodger (2026) 1080p | 11-21 13:38 | 11-21 13:33 | 100% of 1.69 GB |
| 27089 | Hallowmark S02E06, in a two-season pack | 11-16 12:59 | 11-03 04:12 | 100% of 649 MB |
| 34004 | Kinfall (2018) 2160p | 11-16 12:53 | 11-04 00:29 | **1.2%** (243 MB of 20.0 GB, sparse) |

- **34004** is a partial download: most of its 20 GB was never written. Its "bad" result describes missing data. If
  its download is still in qBittorrent, the fixed rule removes it once, as the old one did. After that the
  background pass leaves the file alone until it is complete. If the download is gone from qBittorrent, the result
  is kept.
- **78526 and 27089** look complete: fully allocated, and qBittorrent here doesn't preallocate, as 34004 shows. If
  their downloads are unfinished (Hallowmark's pack still fetching another episode, or a dead 99.99%), the old rule
  removed their results at every start, and the fixed rule keeps them. If a download is finished, both rules keep the
  result, unless its `completion_on` is after the check. That is possible for the Hallowmark pack.
- The exact answer needs qBittorrent's `progress`, `completion_on` and file list for these three downloads. They
  weren't read, because the brief keeps qBittorrent untouched.

**Limits.**
- A file list qBittorrent fails to send counts as "not complete". During that one run, such a pack's complete files
  lose their result, and each costs one more check.
- A finished pack whose `completion_on` is after a pre-PT-16 check still loses its complete episodes' results, once.
  Per-file completion times aren't known.
- `PT16_SINCE` is this install's deploy time. A new install has no results from before it, so the cleanup only sets
  its marker.

## Day 28: subtitles (2026-11-29)

The owner: "subtitles are not available on a number of films and titles that should be added to library health". The
whole day-28 subtitle work, with beta's survey (25 of 284 files without usable English subtitles), is in
[PLAY-NOW.md](PLAY-NOW.md) "Day 28: subtitles". Library health's part:

- **What each result keeps.** A video's result carries `subtitles` (`health.subtitle_facts`):
  - `languages`: full text subtitles, embedded, beside it, or found for it;
  - `forced`: languages with forced tracks only;
  - `unknown`: text tracks with no language;
  - `pictures`: PGS/VobSub tracks, which the players can't show.
  It is read from the check's own ffprobe and a listing of the file's folder.
- **No re-check of the library.** `VERSION` stays 1. Results stored before day 28 get `subtitles` from the sweep's own
  pass (`HealthMonitor.subtitle_pass`, `add_subtitles`), one file at a time, only while nobody watches (`busy`), with
  `PAUSE_SECONDS` between files. It uses the stored playback plan's streams, else a header-only ffprobe
  (`-select_streams s`) at low priority. That is no decode, so beta's 284 files take about 24 minutes of mostly idle
  pauses.
- **What `/api/health` says.** It adds `subtitles` (`subtitle_gaps`):
  - `missing`: files lacking full subtitles in any member's language (`member_languages`: every account's
    app/language.py language);
  - `languages`: `{code: files missing it}`;
  - `pictures_only`, `looked_at`;
  - `can_find`: a subtitle provider is set up;
  - the files themselves, by catalog name.
  Which account wants which language is never said, and since round 2 the whole `subtitles` section goes to the
  administrator only (a member gets none of it).
- **What Settings shows the administrator.** "N without English subtitles" in the summary line, and one row per file
  ("No English subtitles"; round 2 dropped the picture-subtitles hint for bytes, and `pictures` stays in the answer).
  **Find subtitles** shows once a provider is set up. A missing subtitle is not damage: the damage counts, the title page's
  warnings and the player's marks are unchanged.
- **Finding them.** With a provider set up (app/subfinder.py), `find_pass` fetches what is missing after each pass,
  within the day's downloads (20), each file at most every 24 h. It runs from the sweep only, never from a member's
  playing (SECURITY.md "Day 28").
