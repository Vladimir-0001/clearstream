# Real-user flows and whole-movie continuity (2026-11-09)

The owner asked for in-depth testing of how people actually use Clearstream: whole films watched in real time,
stopping and coming back hours later, accidental clicks, and several people watching at once. This replaced
spot checks of 20 seconds. Five rounds were run against production, each one with fixes deployed in between.
They found **thirteen real bugs** (one of them deleted an owner's library file) and an infrastructure bottleneck.

## What is tested

`tests/e2e/` holds a real-browser harness (headless Chromium driving the actual UI on the deployed site), a
scenario runner and a server monitor. pytest does not collect it.

**Quick behaviours** (`behaviors`, about 30 min) check both the app's state and its playback:

1. Accidental plays of 2 s on a series, 10 s on a film and 70 s on another series. They must not appear in
   Continue watching, "Because you watched" or "Recommended for you".
2. Opening a title that is not on the NAS and backing out must start no download.
3. A Play closed after 2 s must leave no download running.
4. An impatient viewer who presses Play, closes, and presses again (twice) must not pile up copies.
5. Halfway through, stopping and coming back after the server's stream session has expired, for an MP4 played
   directly and for an MKV that is converted:
   - the position is saved on close;
   - the title offers Resume;
   - resuming starts within 15 s of where the viewer stopped;
   - resuming does not re-fetch the film (less than 80 MB in the first 30 s).
6. Closing right after a seek keeps the new position.
7. Watching to the end credits: the film leaves Continue watching, and Play starts from the beginning.
8. Removing a title from Continue watching, then watching it again, brings it back.
9. After finishing S1E1, the show offers S1E2.
10. Another family account has its own Continue watching. The same account on a second device offers Resume.

**Whole films in real time**, with five or six viewers at once, as on a busy family evening:

| Scenario | Viewer | Film and format | What happens during the film |
|---|---|---|---|
| `notld` | laptop | Night of the Living Dead, MP4 played directly | 30 s pause, 10 min pause, 20 s network drop, seek back, to the end |
| `carnival` | phone | Carnival of Souls, MKV remuxed to HLS | phone "locked" (page frozen) for 10 min while paused, big seek, rapid scrubbing, to the end |
| `zorkan` | phone | Zor-kan-zor!, 133 min MKV | watch half, close, come back **2 hours later** on a fresh page, finish |
| `larkspur` | phone | Larkspur S1E1 then S1E2 | two episodes back to back |
| `unplanned` | laptop | a film not on the NAS (Charade, 1963) | Play, then the whole film while it downloads |
| `ready` / `uhd` | | a fetched-ahead film; a 4K HEVC film | available, not part of these rounds |

The phone profile is 70 ms and 20 Mbit/s; the laptop profile is 20 ms and 100 Mbit/s. Both run over Tailscale
HTTPS.

**What is recorded:**

- time to picture;
- every buffering pause (no progress for more than 1 s while meant to be playing), with its length and position;
- how long it takes to recover after a seek, a resume or a network drop;
- any time the player pauses by itself;
- media and API errors;
- the bytes each resume fetches;
- a 15-minute stall, which counts as the viewer giving up and fails the run.

`monitor.py` samples I/O pressure, how busy the media disk is, app CPU, ffmpeg processes and load every 5 s.

### Running it

```sh
# Temporary member accounts (an admin creates them), credentials in a 0600 file:
#   {"v1": {"user": "...", "password": "..."}, ... "v8": {...}}
python -I tests/e2e/monitor.py OUT/monitor.jsonl 21600 &
for s in behaviors notld carnival zorkan larkspur unplanned; do
  python -I tests/e2e/flows.py --base https://<host> --creds CREDS.json --scenario $s --out OUT &
done
# OUT/<scenario>.summary.json: pauses, recoveries, failed checks, errors. OUT/<scenario>.events.json: everything.
```

`smoke` exercises every harness action in 2 minutes. Use public-domain films. Afterwards, delete only the
downloads a test account was the *latest real adder* of, never ones it merely joined (see the incident below),
then delete the accounts.

## Results by round

| Round (build) | Quick behaviours | Whole films |
|---|---|---|
| 1 (`7d12873`) | stopped early | stopped after 10 min: streams were being killed |
| 2 (`a5267ae`) | 4 pass / 3 fail, then aborted | stopped: "database is locked" |
| 3 (`5be1d60`) | 19 / 6 | stopped: an owner's file was deleted (incident) |
| 4 (`f824d46`) | 17 / 8 (5 were the harness reading the wrong media id) | NOTLD to the end: 8 pauses, 178 s. Carnival: 311 pauses, 60 min, one 15 min hang. Larkspur: 104 pauses, 34 min. Unplanned: download too slow, gave up. Zor-kan-zor: gave up at 9 min ("NAS busy", the player stopped trying) |
| 5 (`7cfaa6b`, five viewers) | **25 / 25** (one 1.5 s pause) | see below |
| 6 (`7cfaa6b`, three viewers, full server log kept) | not run | see below |

**Round 5** (final build, five viewers plus Zor-kan-zor's return):

| Film | Watched | Time to picture | Buffering |
|---|---|---|---|
| Night of the Living Dead (MP4) | to the end, 111 min | 9.7 s | 4 pauses, 23 s total, longest 8 s |
| Larkspur S1E1 + S1E2 | both to the end, 59 min | 6.5 s / 3.4 s | 4 pauses, 15 s total |
| Charade (whole film) | to the end, 115 min | 1.6 s (already fetched by round 4) | 2 pauses, 12.5 s |
| Carnival of Souls (MKV) | to the end | 3.9 s | **one 15 min hang at 11:06** ("Reconnecting…"); apart from that, 8 pauses, about 4 min |
| Zor-kan-zor! (came back 2 h later) | to the end | resume at the saved point | the comeback half ran on this build: Resume offered, ±15 s, no re-fetch; all 4 checks pass |

**Round 6** (same build, three viewers, every server log line kept):

| Film | Watched | Time to picture | Buffering |
|---|---|---|---|
| Carnival of Souls (MKV): 10 min phone lock, big seek, scrubbing | to the end, 77 min | 9.5 s | **1 pause, 3.1 s** |
| Night of the Living Dead (MP4): pauses, 20 s network drop, seek back | to the end, 110 min | 4.4 s | **0 pauses** |
| Larkspur S1E1 + S1E2 | both to the end, 58 min | 9.4 s / 2.8 s | 2 pauses, 6.5 s |

Round 6 had no HTTP 500s; there were 4 harmless "skipped last-seen update" warnings. Round 5's Carnival hang was
**not reproduced** in round 6. Its server logs had already rotated (the app keeps 3 × 10 MB, which is about an
hour with six viewers), so the cause is unconfirmed. It started 4 minutes after a deploy, with six viewers and
the library probe pass running. Each round-5 scenario also saw one failed resume save (500) while a single
SQLite commit stalled for more than 20 s on the root disk. The next save, 15 s later, succeeded.

Compared with round 4 (old build, same scenarios): Carnival went from 60 min of buffering in a 78 min film to
3 s, and Larkspur from 34 min to 6.5 s. Night of the Living Dead went from 8 pauses to 0.

## Bugs found and fixed

| # | Found in | What a viewer would hit | Fix |
|---|---|---|---|
| 1 | smoke | A playlist request for a session that had just been replaced (after a seek) returned 500 | A missing playlist is 404, "session gone" (`read_playlist`) |
| 2 | round 1 | **With a fifth viewer, someone's film stopped mid-play.** The server allowed 4 sessions and stopped the least recently fetched; that player read the 404s as an unplayable format and re-encoded, which stopped another viewer, and so on | Only idle sessions (no request for 60 s) are reclaimed. The caps are 12 sessions and 2 re-encodes, and "busy" is a 503 instead of an eviction (`_make_room`) |
| 3 | round 1 | Network errors or an ended session sent the player into a CPU-heavy re-encode | The player restarts the same mode at the current position (`recover`). Only a decode error escalates |
| 4 | round 2 | A 10 s accidental play appeared in Continue watching | Titles are listed after 2 min (`CONTINUE_AFTER`). Shorter plays keep their resume point. Since 2026-11-17 the Library's Continue watching row and "Watching" filter use the same rule (`continuing_at`); they used 5 s and disagreed with Home |
| 5 | round 2 | Closing Play within 2 s left both racing copies downloading | Closing before the picture cancels what that press started, including a copy whose add was still in flight |
| 6 | round 2 | **"database is locked" with six viewers** (122 errors in 40 min): title checks failed, resume points were lost, downloads went unrecorded. Library scans re-ran every 20 s during downloads and rewrote every row | Scans write only changed rows; a downloading file is indexed on its own; title polls write only when something changed; resume saves wait up to 20 s |
| 7 | round 2 | A download's audit write failed with a 500 after qBittorrent had already added it, so the player neither tracked nor cancelled it | Recording a download can no longer fail its request |
| 8 | round 3 | **Play deleted an owner's library file** (incident below) | `POST /api/torrents/{hash}/cancel`: only a download this account itself added (latest real add, not a join), within 6 h, unfinished. Joins are reported and audited as `joined`. Play does not fetch when the library check failed |
| 9 | round 3 | After finishing S1E1 the show offered S1E1 again | The next aired episode after the furthest finished one (`primaryTarget`) |
| 10 | round 4 | A torrent that someone had removed could not be cancelled by the account that re-added it | The guard checks the latest real add |
| 11 | round 4 | After 90 s of "busy preparing", the player showed an error and stopped trying | It starts the session over (same mode, backing off) and keeps trying |
| 12 | round 4 | A copy session that failed to start on the stalled disk escalated to a full re-encode, which could not keep up | Starts are retried twice in the same mode before converting |
| 13 | round 4 | Converted streams buffered for most of the film. Their segments were written to and read back from the NAS's NTFS drive | Segments are kept in a 3 GB RAM disk (`CLEARSTREAM_HLS_DIR=/hls`) and pruned 90 segments behind the player |

## Incident: a library file deleted during testing

What happened, in round 3 (and earlier):

1. A "database is locked" failure hid *Night of the Living Dead* from Play's library check.
2. Play therefore fetched copies. One of them was the very torrent the owner's file had come from (the same
   info hash). Play "joined" it, which was an earlier change meant to avoid duplicate errors.
3. Its race cleanup then deleted that torrent with its files.
4. The test harness's own cleanup made the same mistake once: it deleted every hash a test account had touched.

The damage was limited to this one film, which was deleted four times between 19:27 and 19:59 UTC. A test
viewer re-downloaded the identical release, and the file is complete again (1.6 GB). The resume points and
"watched" state for that film were lost for every account, because deleting the library row cascaded. Fixes 6
and 8 above prevent this. A database snapshot taken before round 4 is at
`/data/backup-before-continuity-run4.sqlite3`, inside the app's data volume.

## Infrastructure: the media drive

With several viewers, the media drive (`sda`, a Seagate 2 TB HDD, NTFS) showed **100% busy while serving
0.5 MB/s**:

- **The NTFS driver serializes everything.** NTFS is mounted with `ntfs-3g`, a single-threaded FUSE driver, so
  every read from every viewer queues behind the one before it.
- **Bitmagnet's database lives on the same drive.** Its PostgreSQL runs from an ext4 image file on the drive
  and flushes synchronous writes through the same driver. One PostgreSQL sync took **131 s** during recovery,
  and bitmagnet's own queries took 225-251 s.
- **Converted streams added their own segment I/O** to that queue (fixed by item 13).

What was tried on the host:

- **Pausing bitmagnet for an A/B comparison was not clean.** Its PostgreSQL kept flushing, and freezing it
  failed while its writes were stuck on the disk. Docker then left the PostgreSQL cgroup with a freeze
  requested; it was thawed at once, bitmagnet was unpaused, and both returned to healthy.
- **Moving bitmagnet's database to the second drive is blocked.** The owner chose to move it to
  `/media/user/Projects` (a separate 1 TB HDD), which is mounted read-only. Remounting it read-write with
  `ntfs3` failed: *"volume is dirty and 'force' flag is not set; use chkdsk"*. A dirty NTFS volume was not
  forced writable. `/etc/fstab` and the mount unit were restored from their backups
  (`/etc/fstab.before-projects-rw-20261109`, `mnt-bitmagnet.mount.before-move-20261109`), Projects is
  read-only as before, and bitmagnet is healthy again from the original image after PostgreSQL's crash
  recovery.

**Bitmagnet tuned in place (2026-11-10).** A `chkdsk` is not possible for now, so the owner's fallback was
applied. `/home/user/bitmagnet/compose.yaml` now runs PostgreSQL with `synchronous_commit=off`,
`wal_writer_delay=2000ms`, `checkpoint_timeout=15min` and `max_wal_size=4GB`, and the crawler with
`DHT_CRAWLER_SCALING_FACTOR=1` (was 2). The previous file is kept as `compose.yaml.before-pg-tuning-20261110`,
and its README records the change.

Measured on the idle drive over 60-150 s:

| | Before | After |
|---|---|---|
| Bitmagnet's database image (`loop15`) | 28.6 writes/s | 1.4 writes/s |
| Film drive (`sda`) busy | 86% | 29% |
| Host I/O pressure (avg10) | 38 | 4 |

- **Risk:** a crash can lose the last seconds of crawler index, which is crawled again; it cannot corrupt
  the database.
- **Search still works:** bitmagnet's Torznab returns results after the change.
- **To watch:** its queue now logs about one "job failed to process: missing 2 info hashes" a minute. There is
  nothing to compare it with, because the change recreated the container and its old logs went with it.
- **Revert:** `cp compose.yaml.before-pg-tuning-20261110 compose.yaml && sudo systemctl restart bitmagnet`.

Still available later:

- Once Projects can have a `chkdsk`, move the database there with
  [`deployment/move-bitmagnet-db.sh`](../deployment/move-bitmagnet-db.sh). It is tested up to the read-write
  mount, which is where it stopped.
- Mount the media drive with the kernel `ntfs3` driver. This needs a clean volume and everything that uses the
  drive stopped.

## Next steps

- Keep more app logs (for example `max-size: 50m`) so a rare hang like round 5's can be diagnosed. Re-run
  round 6 with six viewers to try to reproduce it.
- With bitmagnet tuned, re-run round 6 with six
  viewers.
- Exercise iOS Safari's native HLS on a real iPhone.

## Known limitations

- The test browsers run on the same machine as the server. With six viewers they add CPU load (load average
  25-30 on 8 cores) that a real household's phones would not. A pause with plenty of video buffered (for
  example "ahead 13 s") is the test client, not the server. The reports keep the buffer level with each pause
  so the two can be told apart.
- Real phone lock is approximated by freezing the page (timers and network stop). iOS Safari's native HLS is
  not exercised. Chromium uses hls.js.
- Resume points can still miss one 15 s save when a single SQLite commit stalls for more than 20 s on the root
  disk. The next save restores it.
