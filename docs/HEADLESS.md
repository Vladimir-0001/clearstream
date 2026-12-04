# Headless: what breaks when nobody is watching (day 31)

The owner, 2026-12-03: "we are kinda like making it self sufficient and idiot proof now and more beautiful so open
source becomes more viable", and, after 12-24 hours of an agent running it almost headlessly: "i already started to
see the problem rolling in ... we haven dont much for robustness and headless dumb admin configuration".

The goal is a Clearstream install that runs for weeks with nobody (no agent, no admin) touching it. It notices its
own problems, fixes the safe ones by itself, and tells the owner in plain words about the rest.

- What it does by itself today: [OPERATIONS.md](OPERATIONS.md) "What Clearstream looks after by itself".
- The host helper's rules: [SELF-HEALING.md](SELF-HEALING.md) (#377/#382).

## How this was found

- **Production, read-only (2026-12-04 ~03:40 UTC).** Sources:
  - `docker inspect` (restart policies, log options, restart counts, OOM);
  - `docker logs --tail 3000` of the app, engine, qBittorrent, gluetun and Bitmagnet;
  - the database opened `mode=ro`;
  - `df`, `/etc/fstab` and the compose file.

  The raw logs stay private under `~/.local/state/clearstream/headless-d31/`, because they hold the family's
  requests.
- **The record of the unattended stretch.** RECOVERY-20261202 (disk at 97 %, an engine image re-pointed), SELF-HEALING.md's inventory.
- **A chaos soak on the Jetson.** It ran the default branch's app (79425af1's tree, built for arm64) with a real
  qBittorrent 5.1 inside a VPN stand-in's network namespace, as qBittorrent lives inside gluetun's. Small tmpfs disks
  made a full disk quick and harmless, and the library was three generated films plus two on the downloads disk.
  - **Probes:** every 30 s, health, readiness, Settings' status, the library, Continue watching, and a 1 MB Play
    range of a downloaded film and of a library film. Every 5 min it also saved a resume point on every file.
  - **Faults:** a scripted schedule, twice.
  - **Scripts:** `~/.local/state/clearstream/headless-d31/soak/` (`stack.sh`, `soak.py`); results in
    `soak/run-*/`.
  - **Not covered:** the opening engine (no arm64 image), a real VPN provider, a Docker daemon restart (the Jetson
    runs CI and the owner's other projects).

**Agent machinery is out of scope here.** Hundreds of worktrees, CI and team images, build cache, gate evidence and
pytest output in `/dev/shm`, the beta nightly: these filled production's disk while agents worked, but a stranger's
install has none of them. They belong to SELF-HEALING.md's Clean up.

## The inventory (ranked by harm to an unattended install)

| # | What degrades over days or weeks | What Clearstream did (before day 31) | Would anyone notice? | Now |
|---|---|---|---|---|
| 1 | **A library drive missing at start.** Production's film drive is ntfs-3g with `nofail` and a 30 s device timeout, so a late drive leaves its mount point as an empty folder. | `indexer.scan` skipped only a root that wasn't a folder. An empty one counted every file as gone, and `ON DELETE CASCADE` deleted every account's resume points, track choices and health rows. | Only the family: the library and Continue watching are empty for good. | **Fixed (P0 #387):** empty roots keep their rows, mass removals wait 6 h, and Settings says so. |
| 2 | **A drive late at boot keeps the app down.** The compose binds with `create_host_path: false`, so a missing source refuses the container. | Docker's restart policy only applies after a successful start, so the app and qBittorrent stay Exited after the drive mounts. | Only the family ("the app won't open"). | Open. First line: order Docker after the mount (`RequiresMountsFor=`); backstop: the helper action `start-exited-container` (lead-approved, follows #377/#382). |
| 3 | **A download bigger than the free space.** Production's film drive is at 91 % (185 GB free). | New adds were refused under 5 GB free (`_require_space`); running downloads were not watched. qBittorrent stops a torrent on a file error and leaves it stopped. | Nobody: a download sits "stuck". | **Fixed:** `diskguard.py` pauses downloads under the floor, resumes them with room, and Settings says so. |
| 4 | **qBittorrent wedged after the VPN reconnects.** 0 DHT nodes, metadata never arrives (11-21: 15 h). | The qBittorrent watchdog restarted it, but only when `am.i.your-provider.net` confirmed a your-provider exit. | With another provider: nobody. | **Fixed:** the egress check is provider-neutral. |
| 5 | **The VPN container restarts and qBittorrent keeps its dead namespace.** | Nothing in the repo. Production's own entrypoint (an `/etc/vpn` host file) stops qBittorrent so Docker restarts it; a stranger has no such file. The watchdog gave up when the WebUI didn't answer. | Nobody: downloads stop. Play of finished films goes on. | **Fixed:** the watchdog restarts qBittorrent when Gluetun is healthy and started after it. |
| 6 | **Logs.** | Every service had the 3 × 10 MB cap except **gluetun**, whose Docker log was kept forever. It writes about 12 lines per failed health check and restart: 315 restarts in the last 3,000 lines (11-29), 2,055 on 11-19. | Nobody, until the disk. | **Fixed:** the anchor on gluetun, plus a lint test. Production gets it at the gluetun move. |
| 7 | **The system disk** (Docker images, the database). | Every `up -d --build` leaves the old image untagged and nothing removes it. On a full system disk, SQLite writes fail ("Your NAS is busy writing", lost saves). | Nobody until sign-in fails. | **Fixed for images:** `prune-images.py`. Build cache: #377's `docker-disk` rule. |
| 8 | **A connector key dies** (an expired or revoked OpenSubtitles, TMDB or Fanart.tv key). | Subtitles paused 6 h after each 401, forever; artwork lookups failed quietly. | Nobody: subtitles or artwork just stop. | **Fixed:** the Connectors card says refused, and Settings names the key. |
| 9 | **The database.** | 29 MB after about 5 weeks, the WAL at 0.3 MB (`journal_size_limit`, checkpoints), 16 % free pages; `probe_cache` pruned; `audit`, `submissions` and `recommendation_feedback` grow by about 1k rows a month. | n/a | Fine for years; a `VACUUM` in quiet hours isn't worth it yet. |
| 10 | **"database is locked".** | 7 skipped last-seen updates in 1.7 h, by design. | No | Fine. |
| 11 | **The catalog or indexer rate-limits or goes down.** | Outage streaks per source show in Settings (`sources.failing`); the subtitle sweep backs off on 429 (what the provider says, up to 24 h). | Settings shows it. | Fine. |
| 12 | **The tunnel or Tailscale goes down or slow.** | #377's `outside-access` and `outside-access-slow` rules (the owner's install). Tailscale is root's daemon. | The Health page (#377). | Owned by #377/#382. |
| 13 | **Clock drift.** | The host's NTP (production synchronised). Sessions and resume stamps use the server's own clock. | No | Fine; nothing to add. |
| 14 | **Container restarts and OOM.** | `restart: unless-stopped` everywhere; the engine capped at 1 GB. Production: 0 OOM. Bitmagnet restarted 9 times at the 12-02 reboot, waiting for its database, then settled. | The Health page (#377) shows unhealthy rows. | Fine. |
| 15 | **A host reboot.** | The 12-02 reboot came back on its own in under a minute (all containers at 11:41:45). Docker starts containers by restart policy, not by compose's `depends_on`. | n/a | See 2 and 5. |
| 16 | **A half-finished update.** | `app-update.sh` is the owner's (it checks the owner's Rackett mapping); a stranger runs `docker compose up -d --build`, with no rollback but the untagged images, which 7 now keeps two of. | Only if it fails to start. | **Fixed (day 31):** `app-update.sh update` checks health and a smoke test, and rolls back by itself (OPERATIONS.md "Updating safely"). |
| 17 | **Stuck jobs.** | The HLS reaper (75 s idle), native VOD parking, the job pools' own limits, the caretaker's quiet hours (#379). | n/a | Fine. |
| 18 | **An arm64 NAS** (Raspberry Pi, Jetson). | `requirements.lock` carried only the x86-64 wheels' hashes, so the image didn't build. | The person installing. | **Fixed:** aarch64 hashes for brotli and pydantic-core (the other 19 wheels are pure Python). Built on the Jetson with `--require-hashes`. |

## The Jetson soak (2026-12-04)

Two passes on the Jetson (arm64), the same scripted faults, probes every 30 s; counts are probes in the fault's
window. Raw: `~/.local/state/clearstream/headless-d31/soak/` (`run-1-base/` and `run/` on the Jetson, under
`/storage/clearstream-test/headless-d31/`).

- **Pass 1, the base:** 79425af1's tree, 2026-12-04 03:47–05:47 UTC.
- **Pass 2, the fixes:** #388's head with #390 (S1–S4), the small-library follow-up and the forced-fill holder
  raised, 05:50–08:05 UTC. Its downloads disk is 1 GB with a 600 MB floor, so the 60 s guard can act before a
  6 MB/s download fills it.

| Fault | Pass 1 (base) | Self-healed? | Pass 2 (fixes) |
|---|---|---|---|
| **vpn-drop**: the VPN stand-in restarts, so qBittorrent keeps a dead network namespace | qBittorrent unreachable 30/30 for 15 min. Play of library and downloaded films stayed 206, the library stayed 5, saves stayed 204. | **No** (healed only by the soak's `docker restart`) | The same. The fix is the host's qbit-watchdog (#390: restart when Gluetun is healthy and newer), which this stack doesn't run. |
| **qbit-wedge**: qBittorrent frozen 10 min | "qBittorrent is slow to answer" 14/14. Play, library and saves fine. | Yes, once it was unfrozen | The same |
| **download-fills-disk**: a 750 MB ISO onto the downloads disk | 100 % full in about 2 min. qBittorrent went to `error` and **stayed there 20 min**; Settings said qBittorrent "ok" 41/41 and nothing else. Play of downloaded films 206. | **No; it degraded quietly** | **Paused at 72 %** (275 MB free under the 600 MB floor), so the disk never filled. The torrent sat in `stoppedDL`, not `error`. Settings: "The downloads disk is nearly full (0.3 GB free), so downloads are paused…". Play 206. |
| **downloads-full**: a file fills the disk | Void: the holder's 64 MB memory cap killed the fill | n/a | Filled to 63 % (the 640 MB holder's cap), under the floor: the guard went low and the note showed. Play, library and saves fine. |
| **data-full**: the app's own disk (the database) filled to 100 % | Void (the same holder cap) | n/a | 100 % for 10 min: health, Play and Continue watching fine, saves 204, **no warning shown**. Open (what's left #8). |
| **app-restart** | 12/12 probes good | Yes | The same |
| **library-missing**: the app recreated with the library folder empty (a drive late at boot) | **Library 5 → 2, Continue watching 5 → 2**: the 3 library films and their places were deleted. They came back with new ids when the drive returned; the places came back only because the soak saves them again. | **No: lost** | **Library 5, Continue watching 5** throughout. Play of the missing film 404 (it's gone for now), 206 again once the drive was back. |
| **library-missing-plus-new** (F6b): the same, with one new download in the bare folder | not run in pass 1 | n/a | Nothing forgotten (library 6 = 5 + the new file; places kept). One probe failed while the container was recreated. |
| **reboot-order**: the app, then qBittorrent before the VPN, then the VPN | qBittorrent's start failed ("cannot join network namespace of a non running container"), and it **stayed Exited for good**: unreachable 20/20. | **No** | The same: Exited, unreachable 20/20 and 8/8 after (no helper in this stack). The fix is `start-exited-container`'s namespace case (stacked on #382). |

**What the soak showed beyond the inventory:**
- A Gluetun container restart leaves qBittorrent dead for good. The answer is #390's watchdog rule.
- qBittorrent started before the VPN stays Exited. The answer is the `start-exited-container` extension, on the
  branch stacked on #382.
- A full data disk breaks nothing at once but says nothing either (what's left #8).
- Play from disk survived every fault in both passes.

## What's left, ranked

1. **A drive late at boot keeps the app down (2).** Two lines of defence:
   - Document `RequiresMountsFor=` for Docker. On production that is root's systemd, so it's the owner's step.
   - Add the helper action `start-exited-container` on #377/#382 (lead decision 2026-12-04):
     - only the app or qBittorrent, only Exited with a bind-source error and the source now there and not empty;
     - qBittorrent only with gluetun healthy;
     - a cool-down, at most 3 a day, an alert each time, `cant_tell` → nothing.
2. **Alerts for the new notes.** *Built (the safe-updates team, day 31):* the app writes `health-notes.json`, and
   the helper's `app_note` signal with five alert-only rules phones the owner (OPERATIONS.md "Phone alerts for the
   Settings notes"). They go live when `update_actions.join` lands in the helper after #377/#382.
3. **The transcode and thumbnail caches aren't trimmed by the guard**, by measure: production's `/cache` holds
   0.7 GB in all (thumbnails 634 MB, subtitles 37 MB, art 21 MB). Thumbnails already stop under the floor
   (`trickplay.py`), and HLS segments live on their own budgeted tmpfs (`/hls`, `HLS_BUDGET_SHARE`). Trimming would
   free little and cost a re-render.
4. **The opening engine's own disk use under pressure.** *Fixed (day 31):* its copies still fetching pause under the
   floor too, unless someone is playing one right now, and one that a press then wants starts again within 2 s
   (`diskguard._pause_engine`, `wake`).
5. **A stranger's update path** (16). *Fixed (day 31):* `app-update.sh check|update|undo` (`safe-update.py`), proved
   on the Jetson with a real good update, two real failed ones and an undo (OPERATIONS.md "Updating safely"). The
   Health page's card follows #377/#382.
6. **The VPN-stack host files** (`/etc/vpn`: qBittorrent's entrypoint and resolv.conf, gluetun's
   post-rules) made optional, and a forwarded port that reaches qBittorrent (CONNECTORS.md limits 3-4).
7. **`CLEARSTREAM_MEDIA_DIRS` reordered** shifts root indexes, so rows follow the position, not the folder.
8. **A full data disk** (the database's) said nothing in the soak's pass 2 (100 % for 10 min). Play and saves kept
   working, but sign-in and new records will fail once SQLite can't grow. *Fixed (day 31):* Settings' storage line says
   so under 1 GB free (`CLEARSTREAM_DATA_MIN_FREE_BYTES`; `healthnotes.data_note`), and the note phones the owner.

## #390 review: answered (2026-12-04)

The merge desk's four should-fixes, each with a test that fails on 407abee0 (`tests/test_d31_headless.py`):

- **S1: no daily cap on the watchdog's restarts.** `restart_qbit` in `qbit-watchdog.sh` allows at most `DAY_CAP` (6)
  restarts in any 24 h, counted in `restarts`. Past that, one urgent (`--priority 1`) alert, and no restarts until
  the count falls. Test: `test_restarts_stop_at_six_a_day_with_one_urgent_alert` (10 flapping runs: 6 restarts, 7
  alerts, 1 urgent).
- **S2: `last-restart` written before `docker restart`.** It's now written only after the restart worked. A failed
  restart (Gluetun recreated, so qBittorrent's namespace container is gone) sends an urgent "qBittorrent needs
  recreating" alert, at most every 6 h. The script still exits 0, and it tries again next run. Test:
  `test_a_failed_restart_says_qbittorrent_needs_recreating_and_spends_no_cooldown`.
- **S3: the disk guard paused Play copies.** `FETCHING` drops `forcedDL`/`forcedMetaDL`. A torrent with `force_start`
  or the `cs-forced` tag is never paused, nor a copy a Play waits for (`watch._play_stages`), a race's copies, or one a
  player has opened (`partial`'s openings). Test: `test_a_copy_someone_is_playing_is_never_paused` (8 copies under the
  floor; only the ordinary one is paused, once).
- **S4: every errored download counted.** Only one that was fetching at the last look near the floor (within the floor
  + 2 x 2 GB) or that the guard paused counts. Test: `test_only_downloads_the_full_disk_stopped_are_counted`.

## #390 re-review: answered (2026-12-04, a patch on 71010fe6 through the lead)

**The lead's extra check failed.** Settings said qBittorrent "ok" while it sat in `error` on a full disk (the soak's
41 of 41), because the status reads only `qbit.version()`.

- **The header says so.** The disk guard reads qBittorrent's list once a minute anyway (the shared read). It keeps
  how many downloads the full disk stopped and how many stopped on an error of their own (`DiskGuard.stopped`).
  `/api/system/status` carries that as `downloads_stopped`, and app.js `serviceIssues` shows it (+12 B):
  - "N downloads stopped: disk full" (the administrator) or "Downloads stopped: disk full" (a member);
  - "Downloads paused: disk nearly full" while the guard holds them;
  - "N downloads stopped on an error" (the administrator only).

  `qbittorrent` stays "ok" while it answers. A non-"ok" value makes every open page poll every 10 s, and a download
  stuck in `missingFiles` for days would keep that going.
- **A disk that fills between two looks.** What fetched is noted at every look, not only near the floor. A download
  that went to `error` since the last look, with the disk low now, was stopped by the disk. It's resumed with room
  though the guard never paused it.
- **qBittorrent's own disk.** Near the floor, or after a new error, the guard also reads qBittorrent's
  `free_space_on_disk` (`QbitClient.free_space`, the sync answer) and uses the lesser of the two. It logs "qBittorrent
  reports its downloads disk nearly full" when that's under the floor. A save path on another volume now trips it.
- **S5: a Play copy stopped by the full disk.** Forced copies are noted too, and resumed and force-started again with
  room. They're still never paused (S3).
- **Tests:** `tests/test_d31_headless.py`. 5 new ones fail on 71010fe6: fills between two looks; qBittorrent's own
  disk, logged; S5; an error of its own is the administrator's line; the status page through the app.

## #399 review: answered (2026-12-04, a patch on 7266413f through the lead)

- **B1: a Play copy whose Play ended was re-forced for good.** The full disk stopped it, and its Play then ended
  (Back, or `sweep_forced` turning force start off and dropping `cs-forced`). Room returned, and it was force-started
  again without the tag. Nothing ever turned that off, and the guard then never paused it, so it was the copy that
  refilled the disk.
  - Now `forced` is pruned at every look to rows Play still holds (force start on, or the `cs-forced` tag:
    `_play_held`), so a copy whose Play ended resumes in the queue like any download. The same applies to an
    adopted greedy warm-up.
  - Test: the reviewer's probe.
- **S1: a pause made after the error was overridden.** It now wins. `DiskGuard.released` drops the copy from what the
  guard resumes or re-forces. It's called from the Pause route, from `watch.play_released` (Play's Back, and the race
  putting a copy to sleep) and from the race's switch away from a copy, as `sweep_kept` already skips `paused`.
- **N1: a disk that filled and freed within minutes left its downloads "stopped on an error".** A low reading up to
  `RECENT_LOW` (5 min) old now still makes a download that errored since the last look the disk's, so it's resumed,
  and force-started again if Play still holds it.
- **Tests:** `tests/test_d31_headless.py`, 3 new; all fail on 7266413f for the behavioural reason. With the privacy
  manifest, perf-budget and the kept-copy suites: 50/50. The race and torrents suites: 109/0.

### The desk's re-check of the #399 round (2026-12-04, on 6cd1ea72), fixed on the carrier

- **B1:** Back with `/keep`, and the race keeping its winner downloading, go through `watch.play_released`, which
  called `released()`. A Play copy the full disk had stopped then sat in `error` for good, because the guard had
  dropped it (Day 29: leaving the wait keeps downloading). Now `play_released` calls `DiskGuard.let_go`, which only
  ends force start, so the copy is resumed in the queue when room returns. The paths that really pause call
  `released()`: the Pause route, the race's switch-away and its reserve (`_shelve`). Test:
  `test_399_a_play_copy_let_go_while_the_disk_was_full_is_resumed_in_the_queue` (fails on 6cd1ea72).
- **N1:** the 5-minute "recent low" counts only while the guard is still low. After a resume, a download's own
  error isn't called "disk full".
- **N2:** a `released()` since the last save is written at the next look, before anything else, so a restart
  honours a person's Pause.

## #404 safe updates: the merge desk's reviews (2026-12-04)

The reviews ran on ad4230d6, then 5a3285b8, then f98d22cc. Each round's findings, as sent to the team through the lead.

### Review of ad4230d6: fix first

**What holds:**
- **Every compose command names `app`:** `config`, `ps -a -q app`, `build app`, `pull app`, `up -d --no-deps
  --no-build app`, `stop app`, `run --rm --no-deps … app`. There is no `down`, `--remove-orphans`, `prune` or
  project name. A compose file without `app` is refused.
- **The two-argument `app-update.sh` path** is unchanged apart from the `case` that catches the new verbs.
- **The database copy and restore under WAL are sound.** The copy is SQLite's online backup inside the app,
  converted to a single file and stored 0600 in `/data`. The restore goes through the backup API, then
  `wal_checkpoint(TRUNCATE)`. "Schema changed" is a hash of `sqlite_master`.
- **Refusals and limits:** a diverged, dirty or detached checkout is refused. Every command runs in a process group
  with a timeout (TERM, then KILL), and the helper caps a run at 3600 s.

**Blockers (production code: the disk guard's new pause of engine Play copies):**
- **B1** (`diskguard.py:135`): an engine pause that raised after `qbit.pause` left `check()` before `paused` was
  recorded, so qBittorrent's downloads stayed paused for good.
- **B2** (`diskguard.py:101-113`): `_playing()` counted `gate.openings` but not `gate._reading`. A viewer whose
  player reconnected after a restart had their engine copy paused and never woken.
- **B3** (`diskguard.py:223`): a saved `engine_paused` with the engine off after a restart raised, giving
  `cant_tell` every minute.

**Should-fixes:**
- **S1:** there was no in-progress record, so a kill mid-update left status, undo and update acting on the previous
  update.
- **S2:** the restore didn't check that the app had stopped.
- **S3:** `check` didn't take the lock.
- **S4:** the update actions shared `CLEARSTREAM_COMPOSE_FILE` with the connector actions. The lead's decision: give
  them their own `CLEARSTREAM_SAFE_UPDATE=1`.
- **S5:** there was no production guard, so on the owner's host it could build over the live tag (the Nov 4
  regression).
- **S6:** only the first compose file was used, and the override was dropped.
- **S7:** a second undo after a failed one couldn't succeed.

**Nits:** N1–N6 (a traceback every 2 s while the engine is away; the `--tail 3000` error baseline; the message on a
stopped app; `room()` on Docker Desktop; `FORBIDDEN` substring matches; `health-notes.json` written every minute).

### Re-check of 5a3285b8: ship

- **B1–B3 and S1–S7 are fixed.** The 14 new tests fail on ad4230d6, each for the reason its finding names.
- **S5 traced against production's real values** (read-only): the app's
  `com.docker.compose.project.config_files` is `/home/user/.config/clearstream/docker-compose.yml`, and there are
  15 `clearstream-nas:before-*` tags.
  - A run from the repo checkout is refused (a different compose file).
  - A run with the private file is refused (the `before-*` tags).
  - A run without `CLEARSTREAM_SAFE_UPDATE` is refused, and the helper's actions are never joined.
  - Every refusal happens before anything is tagged, built, merged, snapshotted or recreated.

**Three low items:**
1. The banner followed `low`, which stayed on while an engine didn't answer.
2. `check` on the owner's host said "An update is ready".
3. `in_progress` was written only after `prepare()`.

### Delta f98d22cc: checks out

- **The banner:** the words go by `_held()` (copies paused or stopped by the full disk, or the disk under the floor
  now).
- **`check` on the owner's host:** it says "managed by hand" and fetches nothing.
- **`in_progress`:** it is written before `prepare()` and put back on a refusal. `undo` repairs a tag or checkout
  that a mid-build kill moved, reporting `repaired`. That runs only after `switch()`'s owner's-host refusal.
- **The gate stands:** app.js is unchanged since it ran. Promise 1 (both browsers) and promise 6 were kept on
  5a3285b8.

**Next on this branch:** the merge-up after #399. `app/routers/system.py` and SECURITY.md conflict, and the
diskguard and watch code must keep the desk's #399 fixes (`let_go`, the recent-low window only while low, saving
after `released()`). Then the gate on the merge result.
