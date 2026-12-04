# Self-healing: what the server fixes by itself

The owner, 2026-12-03: "take what you do as admin work to keep the server just functioning properly and see if they
would apply to another watch in a static watchdog", and earlier, "be able to be admined by a moron by simply clicking
restart when needed".

This page is the inventory of what agents and the owner did by hand to keep production running. Each item is
classified as:
- **(A)** a static watchdog rule;
- **(B)** a Health page "Fix it" button;
- **(C)** work that stays with an agent or the owner.

The rules that run are listed below. Later rounds pick up the rest from the table. The mechanism is in
[OPERATIONS.md](OPERATIONS.md) "Health page: the host helper", and its safety in [SECURITY.md](SECURITY.md) "Day 30:
the host helper".

## How a rule works

One engine (`deployment/host-helper/clearstream_helper.py`, `watchdog`) runs every rule in
`deployment/host-helper/rules.json` once a minute (`clearstream-watchdog.timer`). A rule is data:

| Key | Meaning |
|---|---|
| `when` | conditions, all must hold: a named **signal** (`tunnel_connections`, `docker_free_gb`, `build_cache_gb`, `container_health`, `container_status`, `unit_state`; day 31: `public_first_mb_s`, `tailnet_first_mb_s`, `mount_blocked`), an op and a value; `missing: bad` counts no answer as bad. Checked in order, so a cheap first condition spares a costly one (the disk rule reads free space every minute, and the build cache only once the disk is low). |
| `only_if` | guards that switch the rule off while they don't hold, resetting its count (`tunnel_active`: a tunnel stopped on purpose is not the watchdog's to start) |
| `checks`, `span` | bad on this many checks in a row, over at least this many seconds |
| `requires` | guards that must hold to act; otherwise it waits (`tunnel_settled`, `internet_up`; day 31: `tunnel_idle`, nobody mid-request through the tunnel; `tunnel_quiet`, no request but the probe's own across the whole span; `nobody_watching`, the app's presence count is 0; `vpn_healthy`, Gluetun running and healthy) |
| `action` | one of `WATCHDOG_ACTIONS`: `restart-outside-access`, `prune-build-cache`, `alert` (runs nothing), or (day 31) `start-exited-container` (the watchdog's own: only a stopped app or qBittorrent whose missing drive is back). Never the VPN stack, the app, the engine or a connector (desk review B1). |
| `cooldown`, `per_hour`, `per_day` | seconds between two actions; actions in any hour (at most 6); optional, actions in any 24 h (at most 3; required for `start-exited-container`). Past the cap, one "gave up" alert, then nothing until the signal is fine again. |
| `why`, `title`, `alert`, `gave_up_*` | the event's words on the Health page, and the phone alert's title and text (`{minutes}`, `{per_hour}`) |

Every action is written to the helper's event log. The Health page shows it ("Fixed itself at 21:04: restarted outside
access"), the app copies it into the activity log under "watchdog", and the owner gets a phone alert. A rules file
that names anything else (a command, an unknown signal, guard, container or unit, a cap over 6) is refused whole, and
no rule runs. `install.sh` checks it before installing.

**To add a rule:** add an entry to `rules.json` with its evidence, and a test in `tests/test_d30_host_helper.py` that
runs it against the fake host. A rule that needs a new signal or action needs a code change in the helper, with its
own review.

## The rules that run (day 30, day 31)

| Rule | Signal and threshold | Action | Cool-down, cap | Evidence |
|---|---|---|---|---|
| `outside-access` | the tunnel's registered connections < 1 (or its metrics don't answer), 3 checks over ≥ 150 s; the unit active and up ≥ 180 s; the internet answers (1.1.1.1 or 9.9.9.9 on 443) | `restart-outside-access` (`systemctl --user restart clearstream-cloudflare`) | 15 min, 2 an hour | 11-29 09:39-15:04 UTC: 5 h 25 min with 0 connections while the internet worked (`speed-cf-20261202/REPORT.md`, `tunnel-drops.txt`). 6 restarts by hand since 12-02 (journal). 12-01's 5 blackouts of 5-63 s stay under the span. |
| `docker-disk` | Docker's disk < 15 GB free **and** ≥ 2 GB of build cache, 3 checks over ≥ 120 s | `prune-build-cache` (`docker builder prune --filter until=48h`: never images, so every rollback tag stays) | 6 h, 1 an hour | 7+ cleanups by hand: ~11-15, 11-26, 12-02 13:14 (97 % full, 7.4 GB free; 3.2 GB of build cache older than 48 h among what went), 12-03 11:03, 11:05 (cache trimmed to 2 GB: 19 GB free), 21:50, 22:03 (`RECOVERY-20261202.md` lines 15, 154, 236) |
| `beta-nightly` | `clearstream-beta-nightly.service` is `failed` | `alert` (runs nothing) | 20 h, 1 an hour | failed 4 of 4 nights in the journal: 11-30 and 12-03 (the watch, exit 3), 12-01 and 12-02 (the gate). 2 were false fails, and the cause needs an agent. Day 31: its causes are fixed (OPERATIONS.md "Day 31: beta follows production"); the alert stays for the next one. |
| `outside-access-slow` (day 31) | the public door takes > 2 s to its first MB (or none in 15 s) **while** the tailnet door takes < 0.5 s, on every probe for ≥ 15 min (one probe of both doors every 5 min, kept across runs); the unit active and settled; the internet answers; **nobody mid-request through the tunnel, no request but the probe's across the whole 15 min, and nobody watching** (#382 review S3) | `restart-outside-access` | 4 h, 1 an hour | 12-02 13:52 → 12-03 03:02: a cloudflared ~13 h old served a Play's first frame in 2.79 s against 1.01-1.29 s after a restart; request times 1.7-2× with a worst of 2.3 s, 3 samples (`speed-cf-20261202/summary-ethernet.md`, `curl.jsonl`). Calibration 2026-12-04T00:56Z on a healthy tunnel ~22 h old: first MB 0.73-0.95 s public, 0.013 s tailnet (`~/.local/state/clearstream/d31-first-mb/`). |
| `start-app-after-drive` (day 31) | the app is Exited (or never started) with Docker's "bind source path does not exist" error, **and** that path is there now and not empty, 2 checks over ≥ 60 s | `start-exited-container` (`docker start clearstream-app`, after the helper reads it afresh) | 10 min, 2 an hour, **3 a day** | production's film drive is ntfs-3g, `nofail`, 30 s device timeout; `create_host_path: false` refuses the container when it's late, and Docker's restart policy applies only after a successful start (the day-31 headless inventory and Jetson soak) |
| `start-downloads-after-drive` (day 31) | the same, for qBittorrent, **or** qBittorrent stopped with "cannot join network namespace" (it started before Gluetun: the soak's reboot-order left it Exited for good); **requires** `vpn_healthy` (Gluetun running and healthy: qBittorrent lives in its network), read again when it acts | `start-exited-container` | 10 min, 2 an hour, 3 a day | as above |
| `drive-missing-at-start` (day 31) | the app is Exited with that error and the path is still missing or empty, 5 checks over ≥ 5 min | `alert` ("the media drive is missing; plug it in and Clearstream starts by itself") | 20 h, 1 an hour | as above |

**`start-exited-container`, its limits (day 31; lead decision 2026-12-04, an allowlist change: SECURITY.md "Day 31:
start-exited-container").**
- **The first line of defence is ordering, not this rule.** Make Docker wait for the drive, so the containers never
  start without it: `sudo systemctl edit docker.service`, then add `[Unit]` and
  `RequiresMountsFor=/media/you/YourDrive` (the folder in `fstab`). Docker then starts only once that mount is up. That
  is root's systemd, so it's the owner's step; this rule is the backstop for an install that hasn't done it.
- **Narrow by design:**
  - it only *starts* a container that is stopped, never restarts a running one;
  - only the app and qBittorrent (`STARTABLE`), **one container per rule** (the rule's `container`, which must
    match its `mount_blocked` condition's), so the app's rule never starts qBittorrent;
  - never Gluetun or Bitmagnet: they stay a person's Fix it on a broken Health row, never automatic;
  - only when Docker's own start error names a missing bind source and that path is back with something in it. An
    empty folder is the bare mount point, not the drive.
  - or, for qBittorrent only, when Docker's error is "cannot join network namespace of a non running container"
    (Docker 29: production's 29.0.4, the soak's 29.6.2) or the older "cannot join network of a non running
    container", and Gluetun runs healthy;
  - every bind source must be there, not only the one Docker named (it stops at the first it misses);
  - a source that's there but can't be read (an I/O error) is "unreadable": no start, and its own alert
    (`drive-unreadable-at-start`: "the media drive is connected but can't be read"), not "plug it in".
- **The socket can't ask for it.** It isn't in `ACTIONS`, so only a rule runs it, and the helper reads the containers
  again at the moment it acts (`Host.start_exited`).
- **Limits:** a rule naming it must carry `per_day` ≤ 3 (`rule_errors`). Past the cap, one "still not starting"
  alert. Docker not answering is `cant_tell`, and nothing starts.
- **Tests:** `tests/test_d31_start_after_drive.py`.

**`outside-access-slow`, its limits.**
- 2 s is about 2.5× today's healthy figure, so it acts only on **severe** slowness. 12-03's mild slowdown
  (about 1.7× on bulk requests) stays below it. With 3 degraded samples, a lower line would risk restarting a working
  tunnel while someone uses it from outside.
- A slow tailnet door too means the home line is the fault, not cloudflared, so the rule does nothing.
- A slow tunnel still works, so the rule waits for `tunnel_idle` rather than cut someone off it.
- **How it measures:** the probe fetches the app's own static files (no sign-in, no family data) through each door,
  uncompressed and with a fresh query so no cache answers, on one connection, and stops at 1 MB. That is about 2 MB
  every 5 minutes, about 0.6 GB a day.
- **Where the doors come from:** `~/.config/clearstream/host-helper/doors.env` (`CLEARSTREAM_HELPER_PUBLIC_URL`,
  `CLEARSTREAM_HELPER_TAILNET_URL`), kept out of Git because the public name is the owner's. Empty, the rule
  measures nothing.

## Disk, tier 2: "Clean up" (day 31, a person's press only)

The Storage row on the Health page reads "Can free 4.2 GB" with a **Clean up** button when the helper's dry run finds
1 GB or more. The press runs the helper's fixed `clean-up` action, which measures the plan **again at the press**
(never the app's list) and removes only what these rules allow:
- **In `/dev/shm`, older than 2 days by the newest file inside:**
  - gate evidence (`clearstream-promises-*`) and test browser profiles (`cs-sheet-browser-*`);
  - teams' test outputs (`*pytest*.txt`, `*-node*.txt`);
  - a sandbox's data folder under `clearstream-sbx-<uid>/` whose containers are all gone. This is only when Docker's
    container list was read: if `docker ps` fails, no sandbox folder is planned (#382 review S1).

  It skips anything that isn't the owner's, any link, any folder a process sits in, and a folder of more than 20,000
  entries. Nothing else in `/dev/shm` (beta's data, release trees) and nothing under `~/.local/state` (the evidence
  record) is ever touched.
- **Whole images** of `clearstream-nas` and `clearstream-engine` only (#382 review B1: kept or removed **by image**,
  across all its tags, from `docker image ls --no-trunc`; `docker system df -v` shows one tag per image). Every tag of
  a planned image goes with `docker rmi TAG`, by tag and never forced, and its bytes count once, with its last tag.
  An image is kept if **any** of its tags is kept:
  - any image a container uses, or one Docker gave no usage for;
  - an image also tagged in another repository;
  - the newest 3 `before-*` rollback tags per repository;
  - tags under 3 days old, and `release-*` tags under 14 days;
  - `:local`, and every line (`repo:tag` or a bare tag) of `~/.config/clearstream/host-helper/keep-images.txt`, which
    `install.sh` seeds with the teams' test images (`release-6d244b6`, `release-6d244b6-l`,
    `pdl-688d265-643902c8`), and of the desk's `~/.local/state/clearstream/keep-images.d/*.txt` (open PRs' gate images).

  If Docker's tag list or usage can't be read, no image is planned.
- **Build cache** older than 48 h, as the `docker-disk` rule clears.

The dry run is kept for 10 minutes. On 2026-12-04 it reads 2.27 GB: 2.15 GB of build cache and 14 team image tags
3-4 days old (0.12 GB unique, since they share layers). No folders yet: the oldest gate evidence in `/dev/shm` is
about 35 h old. It is never a watchdog rule (`clean-up` isn't in `WATCHDOG_ACTIONS`), because "unused" image tags and
test folders are an agent's working set, and a person decides when they go.

Already running and kept as it is: the **qBittorrent watchdog** ([OPERATIONS.md](OPERATIONS.md) "qBittorrent
watchdog"). It restarted qBittorrent at least 4 times: 11-21 13:28 by hand, ~16:28, 11-24 21:46 and 11-27 04:21. Its
rule needs the VPN exit check and the tunnel generation, which this engine has no signal for yet. Its restarts show
on the Health page from its `last-restart` file.

**The rules on day 30's state:** `outside-access` ok (4 connections); `docker-disk` ok (42 GB free); `beta-nightly`
**acts at once** (the unit is `failed` now), so the first install sends one alert.

## The inventory (read-only, 2026-12-03, ranked by incidents)

Sources:
- `~/.local/state/clearstream/team/RECOVERY-20261202.md` and `DAY-29-RECORD.md`;
- `deploy-logs/*/REPORT.md`;
- `hates/LEDGER.md`;
- `speed-cf-20261202/`;
- the user journals, which start on 11-29;
- OPERATIONS.md, KNOWN-FLAKES.md, VPN-HEALTH.md, docs/days/.

Times are UTC.

| # | Recurring action | Incidents | Signal | What fixed it | Class | Next step |
|---|---|---|---|---|---|---|
| 1 | Gluetun tunnel restart storms | 11-19 outage (2,055 startup restarts); 13 periodic 11-19 → 21; 11-24; 11-27 04:20; one after the 12-02 reboot | `restarting VPN` in Gluetun's log; `tun0` ifindex changes | the owner: Wi-Fi band lock (11-21), then Ethernet (12-02 23:17) | alert + C | an alert-only rule on tunnel changes > 3 an hour needs a `tun0` signal (the qBittorrent watchdog reads it). Never act on Gluetun automatically. |
| 2 | qBittorrent wedged after a tunnel change | ≥ 4 (above) | 0 DHT nodes and not connected; a new tunnel | `docker restart clearstream-qbittorrent` | A (exists) | port it into the engine once a VPN-exit signal exists |
| 3 | Disk cleanup | 7+ (above); `/dev/shm` held 6 GB of old pytest folders (ledger) | system disk 92-97 % (7-14 GB free) | build cache, images, worktrees, volumes, emulator images | A (build cache: **runs**); B or C (the rest) | the next safe tier: stopped sandbox containers, `/dev/shm/*-pytest*` and `/var/tmp/clearstream-sbx/*` older than 24 h that nothing uses, unused Clearstream image tags (never `before-*`, `rollback-*` or in use). Worktrees and emulator images stay the owner's. |
| 4 | Cloudflare tunnel down or degraded | down 11-29 (5 h 25 min), 11-30 (11 s), 12-01 (5 × 5-63 s); degraded once, 12-02 13:52 → 12-03 03:02 (first frame 2.8 s against 1.1 s, ~26 `stream closed`/h); 6 restarts by hand | 0 registered connections; slow first MB through the public door | `systemctl --user restart clearstream-cloudflare` | A (down: **runs**) | degraded: a probe of the public URL's first MB (> 2 s on 3 probes while the LAN path is fine), acting only when no outside viewer is playing, 30 min cool-down, 4 a day |
| 5 | Beta nightly failed | 4 of 4 nights | the unit `failed` | 2 false fails (code), 2 real gate breaks | alert (**runs**) + C | the false fail on a quiet log is a code fix (RECOVERY line 153) |
| 6 | Stuck or paused downloads | 10 of 17 kept copies paused since 11-25 (fixed in code 12-02); 3 dead swarms (12-03); 6 stale paused engine torrents (12-03) | paused, or 0 peers for > 1 h | code; clean-up by hand still open | B or C | an alert with counts only (ledger line 240's wish). Removing a download is the family's choice. |
| 7 | Artwork failures, re-fetches | 84 in 10 h (11-28/29); ~0.8 GB a night of logo re-fetches | `artwork unavailable` | code (connectors) | C | none |
| 8 | OpenSubtitles failures and quota | every search failed 12-02 23:13 → 12-03 01:56; credentials 12-02; quota 12-03 12:06 | errors on every search | code (#338, #346), the owner's keys | C | an error-rate alert (> 10 in 10 min) needs an app-side signal |
| 9 | Reboot fallout | 11-26 22:16 (beta restart-looped); 12-02 ~11:10-11:41 | the boot list; `/dev/shm` wiped | code (beta.sh) | C | none |
| 10 | Beta sessions lost on refresh | 12-03 17:03, ~20:10 | the owner signs in again | queued for day 31 | C | none |
| 11 | Postdeploy check and the 90 s watch | 46 deploys, 21 of 21 checks each time, the watch always clean, 0 rollbacks | none | already in the deploy scripts | leave | none |
| 12 | The engine's "0 files" after a restart or tunnel change | no restart by hand found | none | fixed in code (2cdd4298, `_with_info`, in the default branch) | C (done) | the rules card's "known live bug until #211 ships" note looks out of date |
| 13 | Bitmagnet down, app unhealthy | neither found; one config miss on 11-29 (a hostname) | none | a compose fix | C | the Health page shows both |

**Day 31 progress on the table:**
- **#3:** tier 2 is a "Clean up" press (above).
- **#4:** severe slowness is rule `outside-access-slow` (above); mild slowness waits for more evidence.
- **#5:** the beta nightly's causes are fixed, and it now takes production's image (OPERATIONS.md "Day 31: beta
  follows production").
- **#10:** beta sign-ins survive a refresh, checked after each one.
- **Still open, in rank order:**
  1. the qBittorrent watchdog into the engine (needs a VPN-exit signal);
  2. a Gluetun tunnel-storm alert (needs a `tun0` signal);
  3. stuck-download counts as an alert;
  4. an OpenSubtitles error-rate alert (needs an app-side signal).

**Not found or not verified:**
- Gluetun's own log: the inventory ran no docker commands, so its counts come from the docs.
- Anything before 11-29: the journals start there.
- How the 11-29 tunnel outage ended.
- What agents did during the Codex period (11-30 → 12-02).
- How long a cloudflared restart interrupts an outside viewer (not measured; the Health page says "a few seconds").

## (B) Fix it buttons on the Health page

Restart Clearstream, the engine or outside access, and clear old build files. Each restart that would stop a film first
says how many are watching, never who or what. Downloads and the VPN (Gluetun, then what lives in its network) have a
Fix it only while their row is broken. It always asks first, saying what stops, and the helper refuses it when its
own reading says they're fine (desk review B1). Tailscale has no button, because tailscaled is root's.

## Review (merge desk, 2026-12-04, on 5044529f): open before merge

An independent review of #377. The token, the socket's modes and uid check, the allowlist, the disk rule (build
cache only), the tunnel rule's guards and the presence count (never who) were verified as fine. Open:

- **Blocker B1: no Gluetun, qBittorrent or Bitmagnet restarts.** `restart-downloads` restarts qBittorrent and
  `restart-vpn` restarts Gluetun and then `VPN_GROUP` (qBittorrent, the engine, Bitmagnet)
  (`clearstream_helper.py` `ACTIONS`, `app/hosthealth.py` `FIXES`); the Downloads row offers Restart even when it
  is fine. Production's rule: never restart gluetun or Bitmagnet; qBittorrent only by the qbit-watchdog or at the
  owner's ask. Drop both actions (or gate them behind a unit env production never sets), make those rows say what
  to do instead, and give the watchdog a `WATCHDOG_ACTIONS` allowlist that `rule_errors` checks, with a test.
- **S1: a killed watchdog run never records its cool-down.** `TimeoutStartSec=120` in
  `clearstream-watchdog.service` against a 600 s prune; `run_rule` sets `last`/`acted` and `store.write` runs only
  after the action. Note them before acting (as `Limits.note` does) and raise the timeout above the longest action.
- **S2: a press waits on the watchdog's lock.** The watchdog holds the blocking flock through its actions and
  alerts; `Helper.handle` takes it blocking while the app gives up at `FIX_WAIT` 5 s, says "isn't running", and the
  action runs later with no activity row. Use `LOCK_NB` (short retry, then "busy") or hold the lock only around
  state reads and writes.
- **S3: `docker system df` every minute while the disk is low.** `DISK_TTL` is per process and each watchdog run
  is a new one; keep the last reading and its time in `watchdog.json`.
- **S4: `recheck` has no limit in the helper.** `fresh=True` clears the disk reading and each connection gets a
  thread; reuse a reading under ~60 s old and serialise `snapshot()`.
- Nits: an overall deadline and a connection cap per socket client; `peer_uid` failing closed; a cool-down on
  every non-measuring action (connectors too); SECURITY.md says "older than a week" (the code: 48 h) and "~600
  lines" (833); one shared restart count for the socket and the watchdog, or document both caps;
  `reader.readline()` past 64 KB raises an uncaught `ValueError` (catch it as unavailable); event ids
  `{second}-{action}` collide.

### Answered (self-healing team, 2026-12-04, on 6f763042)

Each item has a test that fails on 6f763042 and passes now (18 in all; `tests/test_d30_host_helper.py`,
`tests/test_d30_host_health.py`).

- **B1, by the lead's decision rather than dropping the actions** (ROADMAP "Lead decisions" 2026-12-04; SECURITY.md
  "Day 30: the host helper"):
  - **Fix it on a broken row only.** `hosthealth._part` drops `restart-downloads` / `restart-vpn` from any row that
    isn't broken. A healthy Downloads row has no button. The engine row offers `restart-vpn` only when the helper
    sees Gluetun down, and otherwise its own restart.
  - **Always ask first.** `ALWAYS_ASK`: the route answers 409 `confirm`, even with nobody watching. The words say
    what stops, plus the count when someone watches. `health.js` opens Cancel / Restart anyway on any `confirm`.
  - **The helper checks "broken" itself.** `NEEDS_BROKEN`, `Host.downloads_broken` (qBittorrent unhealthy, or the
    qBittorrent watchdog's `bad` > 0) and `vpn_broken` (Gluetun unhealthy). A healthy reading answers "not broken",
    runs nothing and spends no cap. The app says "It looks fine now, so nothing was restarted."
  - **Never automatic.** `WATCHDOG_ACTIONS` in `rule_errors`, so a `rules.json` that names a VPN-stack restart, the
    app or the engine is refused whole.
- **S1:** `run_rule` notes `last`/`acted` (and the shared count) and saves `watchdog.json` **before** acting, and the
  unit's `TimeoutStartSec` is 900 (the prune's 600 s plus measuring).
- **S2:** `Store.lock(wait=LOCK_WAIT)` is non-blocking with a 2 s retry, then "Another fix is still running. Try
  again in a minute." The watchdog still holds the lock through its action, so a press never restarts *while* it
  acts. Right after, the per-action cool-down (noted by both) stops the same restart for 120 s.
- **S3:** `Host.build_cache` keeps its reading with its time in `disk.json` for `DISK_TTL` (600 s) across runs, and a
  prune clears it.
- **S4:** `snapshot()` is serialised, and "fresh" reuses a reading under 60 s old.
- **Nits:**
  - an overall request deadline (3 s) and a cap of 8 clients at once;
  - `peer_uid` fails closed;
  - a cool-down on every non-measuring action, connectors included;
  - one restart count shared by the socket and the watchdog (`Limits` from both);
  - `ask_helper` reads up to 1 MB and turns an oversized answer into "unavailable";
  - event ids carry a random suffix;
  - SECURITY.md's 48 h and line count are corrected.

## Review of round 2 (merge desk, 2026-12-04, on fc15c595): open before merge

An independent review of #382 (a Clean up dry run against this host through a runner allowing only `docker ps` and
`docker system df`; `keepsessions.keep` on throwaway SQLite files; nothing deleted, restarted or deployed). Verified
fine: `keepsessions.py` copies by allowlist only (the owner from `beta.env` plus enabled `beta-*` accounts; `rowan`
and a disabled `beta-x` were not copied), reads only beta's own data, prints no secret, fails safe on schema drift;
`beta.sh`/`nightly.sh` only add a `beta-<sha7>` tag and prune only `beta-*` tags; today's plan breaks no keep rule (14
single-tag images); the plan is recomputed at the press and takes no params; outside-access-slow is off without
`doors.env`, restarts only `clearstream-cloudflare.service`, saves its cool-down first; Health is admin-only with CSRF.
Open:

- **Blocker B1: `release-6d244b6` (and a long-open PR's gate image) is kept only by its age.** The only rule keeping
  `release-*` is under 14 days (`RELEASE_DAYS`); `keep-images.txt` is optional and `install.sh` doesn't create it, so
  from 2026-12-16 a press plans `clearstream-nas:release-6d244b6`. `docker system df -v` shows **one row per image with
  one of its tags**, so press one untags `release-6d244b6` and press two removes `release-6d244b6-l`: the image is
  gone. The test fixture feeds several rows for one image, which real `df -v` never returns, and "Can free" counts an
  untag as freed bytes. List every tag per image (`docker image ls --no-trunc --format '{{.ID}} {{.Repository}}:{{.Tag}}'`),
  apply the keep rules per image ID across all its tags, count bytes only when the last tag goes; seed
  `keep-images.txt` with `release-6d244b6` and `release-6d244b6-l` (or hard-code them); keep open PRs' `release-*-l`
  (the merge desk can write them there); fix the fixture.
- **S1: the sandbox-folder check fails open when `docker ps` fails**: the exit code is ignored, so on a timeout every
  `/dev/shm/clearstream-sbx-1000/*` folder counts as dead and only the 2-day age protects a parked sandbox. A non-zero
  exit adds no folders; a test.
- **S2: any dry-run error takes the whole Health page down**: `cleanup_summary()` runs in `_measure()` without a try
  (e.g. `_walk`'s `os.lstat` on a folder removed after the glob), so status answers "failed" and every Fix it button
  goes. Catch it in `_measure` (→ `None`) and in `_walk`.
- **S3: outside-access-slow can restart the tunnel under a saturated upload while someone watches from outside**: the
  tailnet probe to the host's own name never leaves the machine (0.013 s), so a busy home line only slows the public
  probe; `tunnel_idle` reads the concurrent-requests gauge once, often 0 between HLS segments. Require no requests
  across the span (`cloudflared_tunnel_total_requests` delta minus the probe's own 3), and the app's `watching_now` 0.
- **S4: the "still slow" alert can never be sent**: cooldown 14400 with per_hour 1 always returns `cooldown` before
  `capped`. Alert once when the rule turns bad again in its cool-down, or drop the text.
- Nits: `sessioncheck.py`'s early `return 3` leaves `probe.cookies` (a live beta session, 0600) behind (unlink in a
  `finally`); `keepsessions.py` reports `len(rows)` not rows inserted (`total_changes`); `nightly.sh:20` "Exit 0 when beta
  runs the head"; the delete re-checks link/owner/parent but not age or containers (re-check right before `rmtree`);
  `clearstream-nas:pdl-688d265-643902c8` (the teams' pytest image, in DOWNLOADS.md) is planned from 12-06 (keep it);
  the first-MB probe sends no `X-Request-ID: probe-…`; if the probe files drop below 1 MB together the rule goes quiet.

### Answered (self-healing team, 2026-12-04, on 479f44fa)

On 479f44fa, 8 of `tests/test_d31_self_heal.py`'s tests fail and pass now. Their fixtures had to tolerate the missing
`APP_DB` / `KEEP_DIR` there, or they only errored.

- **B1, keep by image.** `_stale_images` reads every tag from `docker image ls --no-trunc` and the usage from
  `docker system df -v`:
  - the rules apply per image across all its tags, and one kept tag keeps the image;
  - a planned image loses all its tags, and its bytes count once;
  - the keep lists are `keep-images.txt` (seeded by `install.sh` with `release-6d244b6`, `release-6d244b6-l` and
    `pdl-688d265-643902c8`) and the desk's `~/.local/state/clearstream/keep-images.d/*.txt` (path agreed with the
    lead);
  - an unreadable list keeps everything;
  - the fixture now answers as Docker does: one `df -v` row per image, every tag from `image ls`.
- **S1:** a failed `docker ps` plans no sandbox folder.
- **S2:** a dry-run failure is `"cleanup": null` in the snapshot (`_cleanup_or_none`). `_walk` tolerates a folder
  that went. The Storage row says "Clean up can't work out what it would free right now" with no button; every other
  row and Fix it is unchanged.
- **S3:** two new guards on `outside-access-slow`:
  - `tunnel_quiet`: the tunnel's `cloudflared_tunnel_total_requests` is sampled every minute, with the probe's own 3
    per probe counted apart, and must not grow by anyone else's across the whole 15 min;
  - `nobody_watching`: the app's presence count is 0, read-only from its database (`CLEARSTREAM_HELPER_APP_DB` in
    `doors.env`). It reads a count only, never who or what. Unset or unreadable, the rule never acts.
- **S4:** when cool-down × hourly cap is at least an hour (the cap can never be reached), a rule fully bad again
  inside its cool-down after acting sends its "still slow" alert once.
- **Nits:**
  - `sessioncheck.py after` removes the probe's jar on every way out (a `finally`);
  - `keepsessions.py` reports the rows really inserted (`total_changes`);
  - `nightly.sh`'s header says what exit 0 means now;
  - Clean up re-checks a folder's age right before removing it;
  - `pdl-688d265-643902c8` is seeded;
  - the probe sends `X-Request-ID: probe-first-mb-…`;
  - a probe set under 1 MB (at least 256 KB) is timed and scaled to a MB instead of going quiet.

## Re-review (merge desk, 2026-12-04, on 7528db93): open before merge

The independent re-review (fake-runner probes). Passed: B1's allowlist (`WATCHDOG_ACTIONS`, a whole rules file
refused when it names one; "not broken" runs nothing and spends no cap), S1 (a `SystemExit` inside the action still
left the cool-down and count saved; `TimeoutStartSec=900`), S2 (a press answers `busy` after 2 s, nothing run later),
S3 (one `docker system df` across two processes), S4 (eight parallel rechecks, one df), every first-review nit, and
the connector `not_configured` / `access-status` contract (now the team's `snapshot` version, 080beb6f). Open:

- **Blocker A: a failed `docker inspect` reads as "broken", so Fix it can restart a healthy VPN stack.**
  `containers()` ignores the exit code; on a timeout or failure every container is `"missing"`, and `vpn_broken` /
  `downloads_broken` treat "not running" as broken (probe: `(125, "TimeoutExpired")` → `handle("restart-vpn")` ran
  `docker restart --time 20 clearstream-gluetun`). The snapshot shows the same row as "The VPN is down". A Docker
  stall over 15 s (a build, prune or deploy) plus a press restarts Gluetun, qBittorrent, the engine and Bitmagnet:
  the lead's rule allows that only on a row that really is broken. Count broken only from a positive reading (a
  parsed line for that container with status exited/dead/restarting or health unhealthy); a failed reading refuses
  ("can't tell"). Not the exit code alone: inspect exits 1 when one listed container (the beta) is absent.
- **S-B: one failed probe, or a stale file, is "downloads broken".** `bad >= 1` from the qbit-watchdog's file; its
  `last-restart` isn't written by the helper (so the qbit-watchdog may restart qBittorrent again right after); a
  stopped qbit-watchdog leaves `bad > 0` forever. Require `bad >= CHECKS_NEEDED` and the file modified within ~3 min;
  optionally write `last-restart`.
- **S-C: the shared hourly cap silences the watchdog.** On a `Limits` refusal `run_rule` returns `capped` every minute
  with no `gave_up` alert (probe: 6 restarts in `limits.json` → no notification). Take the `gave_up` path once, or keep
  the watchdog's restarts out of the socket's count.
- **S-D (with #378, only where `CLEARSTREAM_COMPOSE_FILE` is set): long connector actions outlive the app's wait.**
  They run in the foreground (`connect-cloudflare` up to 180 s, `test-vpn` ~110 s) while #378's `_act` waits 6 s, then
  shows "run it by hand" with the action still running and no activity row. Per-action waits in #378, or accept and
  run in the background with the page polling `access-status`.
- Nits: SELF-HEALING.md "the two never restart at once" overstates (a press restarts after the lock is released);
  `Store.write`'s fixed `.disk.json.tmp` is now written by two processes (unique temp names); the `NEEDS_BROKEN` inspect
  (15 s) plus `LOCK_WAIT` can pass the app's `FIX_WAIT` (a short inspect timeout there); a press can be shut out
  behind a recheck's df; `restart-downloads` offered for a hung qBittorrent in a running container always answers
  "looks fine now" (safe); a connector `read()` raising `SystemExit` passes `except Exception`; SECURITY.md "about 930
  lines" (957).

### Answered (self-healing team, 2026-12-04, on 5b147d73)

Each item has a test that fails on 5b147d73 and passes now (`tests/test_d30_host_helper.py`,
`tests/test_d30_host_health.py`).

- **A:** "broken" needs a positive reading:
  - `Host.containers()` marks a container Docker didn't answer for as `"unknown"`; it is `"missing"` only on Docker's
    own "No such object";
  - `_broken_container` counts exited, dead, restarting, paused or unhealthy, and raises `CantTell` on unknown;
  - the press answers `cant_tell` and runs nothing; the app says "Couldn't check it just now, so nothing was
    restarted", and the Downloads, Finding films and Test version rows read "Couldn't check just now" with no button.

  The desk's exact probe is `test_a_a_docker_stall_never_restarts_a_healthy_vpn_stack`. On 5b147d73 it doesn't just
  fail: the old code ran `docker restart --time 20 clearstream-gluetun` and then waited forever for a healthy
  Gluetun on the test's frozen clock. Shown with a bounded script, since in pytest it hangs.
- **S-B:** `bad` ≥ the qBittorrent watchdog's `CHECKS_NEEDED` (3), and its file under 120 s old (two of its runs);
  the same count in an older file is `cant_tell`. The helper doesn't write the qBittorrent watchdog's `last-restart`:
  the Health page reads that file as the watchdog's own fix, so a write there would mislabel a press. The
  qBittorrent watchdog's cool-down still guards its own restarts.
- **S-C:** the watchdog no longer consults or adds to the presses' hourly count (only `last`, for the cool-down). A
  rule's own cap reached while its condition holds sends one alert per cap window: `gave_up` clears whenever the rule
  acts. The outside-access alert now says "the auto-fix is paused by the hourly limit".
- **S-D:** connector actions are jobs: "accepted" plus a job id at once, `job-status` to poll, `jobs` in `status`.
  The contract is in SECURITY.md "Connector actions".
- **Nits:**
  - `Store.write` / `add_event` use a per-writer temp name;
  - the press's inspect has a 4 s limit (`PRESS_INSPECT_WAIT`);
  - a press never waits on a recheck: its reading doesn't take the snapshot lock;
  - a connector `read()` raising `SystemExit` answers "failed";
  - the "never restart at once" wording is corrected (S2 above);
  - SECURITY.md's line count is corrected.
  - The hung-qBittorrent "looks fine now" stays (safe; the qBittorrent watchdog owns that case).

## Re-review 3 (merge desk, 2026-12-04, on d65f41bd): no blockers

Passed with fresh probes: A (`(125, "TimeoutExpired")` → `cant_tell`, nothing run, `limits.json` empty; partial
inspect output read correctly; a stalled runner `cant_tell` after 4.0 s; Health rows "Couldn't check just now" with
no button), S-B (`bad` 3 at 119 s restarts, at 121 s `cant_tell`; not writing `last-restart` is sound, since
`_measure` would label a press as the watchdog), S-C for outside-access (presses can't silence it; 3 "still down"
alerts in 200 min), S-D with a fake connector. A throwaway merge with #378 (711f0be2): 110 passed, including #378's
routes driven through this helper's real `handle` with #378's real module.

- **S1, fixed by the desk:** the helper called `connector_actions.run(action, runner)` with #378's default
  `background=True`, so #378 started its own thread and answered "started" at once: `job-status` read `done` while the
  action ran, `_busy` was free (a `restart-app` was accepted mid-connect) and a second press spent its cool-down. The
  helper now calls `run(..., background=False)`, so its job is the only layer; a test pins it and, with #378's real
  `connector_actions.py` beside the helper, 47 helper tests pass with none skipped.
- Nits for a later round: a press's inspect (4 s) plus `LOCK_WAIT` (2 s) can outlast the app's `FIX_WAIT` (5 s)
  (2.5 s, or a deadline before acting); the running job is written by `_job` outside the bounded lock (write it inside
  the `LOCK_WAIT` block); a job left running by a helper restart stays running (mark leftovers failed at start); Health
  shows "The VPN is down" with Fix it for a `missing`/`created` gluetun the helper calls not broken (align them);
  `docker-disk` and `beta-nightly` can never send "gave up" (cool-down before the cap); a `SystemExit` in a job leaves
  no event (catch `(Exception, SystemExit)` in `Host.restart`); for #378, a `SystemExit` from `perform` skips its own
  `_busy` release, and `access.job()` may briefly show the previous `last_action` after a press. The hung-qBittorrent
  "looks fine now" reason is misattributed: its owner is the container's health check (5 × 30 s), not the qbit-watchdog.

## Re-review of round 2's fixes (merge desk, 2026-12-04, on 4e05a7ef): no blockers

Passed: B1 (tags from `image ls --no-trunc`, an image kept by any kept tag, bytes once; the live read-only dry run
plans 14 team tags, 0.12 GB, keeping every running container's image, the newest 3 `before-*`, every `release-*-l`
and `:local`; re-validated at the press), S1, S2, S4, every earlier nit, the mirror of #377 (a three-way merge of
7528db93 → 8c193151 into this branch gives #382's files exactly), and S3: `file:{APP_DB}?mode=ro`, no `immutable`,
`timeout=5`, a single `SELECT COUNT(DISTINCT username) FROM user_playback WHERE updated_at > ?`, nothing logged; WAL
probes read correctly with a live writer and fail closed (the rule never acts) without a writable folder or `-shm`, a
missing table, or `APP_DB` unset; a WAL reader never blocks the app.

- **SF1, fixed by the desk:** an unreadable keep file or folder was skipped, so its images were planned (probe: mode
  000 → `release-6d244b6(-l)` planned), and a missing file let `release-6d244b6` go after 14 days. Now a keep file or
  the folder that exists but can't be read plans no image at all, `KEEP_FLOOR` (`release-6d244b6`,
  `release-6d244b6-l`, `pdl-688d265-643902c8`) is kept with or without a file, and `#` starts a comment anywhere on a
  line (`test_sf1_…`).
- **SF2, fixed by the desk:** the newest-3 rollback sort used a tag's last 16 characters, so a hand-made
  `before-transfer-20261029T2016` outranked newer ones; now the time is read with `(\d{8})T(\d{4,6})Z?$`, `rollback-*`
  counts too, and a rollback tag without a readable time is kept (`test_sf2_…`).
- Nits for a later round: `tunnel_quiet` subtracts 3 per probe even when a probe stops early (have `first_mb` report
  what it sent); `mode=ro` on a WAL database with the app stopped creates `-wal`/`-shm` (harmless, user 0600; say
  so in SECURITY.md); the watchdog unit's comment says `doors.env` holds two URLs (also `CLEARSTREAM_HELPER_APP_DB`); a
  press can answer "busy" for up to ~30 s while the watchdog's first-MB probes hold the lock; `probe.cookies` stays when
  `wait_healthy`/`copy_db` fails before `sessioncheck after`; small races at the press (an unlisted multi-tag image
  can lose one tag; a folder gone after `SBX_ROOT.is_dir()` raises in `clean_up`'s thread); engine compose backups name
  deploy tags Clean up removes after 3 days (a rollback re-tags from `before-*`: say so in OPENING-ENGINE.md).
- **For the merge desk:** write the open PRs' `release-*-l` into `~/.local/state/clearstream/keep-images.d/*.txt`
  before the helper is installed (the age rule keeps them until 14 days).

## Merge-up onto the day-31 default (merge desk, 2026-12-04)

#377 replaces Settings' Services card with the Health card. Since #377 was written, the default added two things to
Services:
- #379's Library caretaker card (lazy `caretaker.js`);
- #401's "Forget them" button for held library files.

`settings.js`'s `health()` now returns three things in order:
- the Health card (`health.js`, which already shows the library note);
- a small "Missing files" panel, only while the indexer offers a Forget. It confirms the count and posts through the
  page's own `api()`. A 409 shows the server's words.
- the caretaker card.

Nothing from Services is lost. Tests on the merge: self-healing, caretaker, guard, lints and budgets 266 passed;
Settings node tests 27/27. app.js's combined Brotli (133,795) has its own budget entry.

## start-exited-container: the merge desk's review (2026-12-04, on eec69b54): fix first

**What holds:**
- It runs only `docker start` (never restart or recreate), and only on a fixed list, `STARTABLE = (APP, QBIT)`.
- **No VPN leak is possible.** qBittorrent is `network_mode: service:gluetun`. Docker refuses the start without a
  running gluetun, the action re-reads gluetun as running and healthy right before it starts qBittorrent, and
  gluetun's kill switch holds if it drops in between.
- Gluetun and Bitmagnet are never touched.
- Limits: a 10 min cooldown, 2 an hour, and at most 3 a day. A looping container can't loop the action.
- It waits for the drive to be back (not a bare mount point). A person's `docker stop` after a good run reads as
  "fine".
- The action is not on the socket's allowlist.

**Findings:**
- **B1: the lead's rule isn't amended.** ROADMAP "Lead decisions" (2026-12-04) says VPN-stack restarts are "never
  automatic", and the branch starts qBittorrent automatically: after its drive returns, and on "cannot join network
  namespace". SELF-HEALING.md:28 contradicts itself. Two fixes, and the choice is the lead's:
  - the narrow version: `STARTABLE = (APP,)`, with the downloads rule as an alert pointing at Settings → Health's
    existing Fix it;
  - a ROADMAP row that amends the VPN-stack rule, naming both qBittorrent cases and their conditions (and saying
    Gluetun and Bitmagnet never).
- **S1: two rules share one action.** `start_exited()` starts every ready container, so the app rule's run also
  starts qBittorrent. That skips qBittorrent's own checks, uses the app rule's caps and words, and allows up to 6
  starts a day. Fix: one container per rule. Add a test with both late.
- **S2: the "gave up" alert's count is wrong.** It says "tried 3 times today" but fires at the hourly cap (2). Say
  it without a count.
- **S3: dangling references.** They cite docs/HEADLESS.md #2, which isn't in this branch or its base.
- **Nits:**
  - N1: only the first missing bind is checked;
  - N2: a failed app start skips qBittorrent in that run;
  - N3: an unreadable mount reads "waiting" forever ("plug it in" while it's there);
  - N4: say Bitmagnet is a Fix it, never automatic;
  - N5: check the "cannot join network namespace" wording against production's Docker version.
- **Tests:** 87 passed. `test_platform_timing` also fails on the base, in files this branch doesn't touch.

### Answered (Headless team, 2026-12-04, a patch on the desk's notes commit 0d4bdc20)

Each item has a test in `tests/test_d31_start_after_drive.py` that fails on eec69b54:
- **S1: one container per rule.** A rule naming `start-exited-container` carries its own `container` (the app or
  qBittorrent). It must match its `mount_blocked` condition's (`rule_errors`), and the action starts only that
  container (`Host.start_exited(name)`). Test: both late; the app's rule starts only the app, and qBittorrent's rule
  starts qBittorrent with its own words and caps.
- **S2:** the "gave up" alerts no longer give a count. They say the watchdog has stopped for now ("its hourly or daily
  limit").
- **S3:** the references cite this page, not HEADLESS.md.
- **N1:** every bind source is checked (`HostConfig.Binds` and `HostConfig.Mounts`), not only the one Docker named.
- **N2:** follows from S1: each rule is its own run, so a failed app start never skips qBittorrent's rule.
- **N3:** an unreadable source is "unreadable", with its own alert rule.
- **N4:** Bitmagnet (with Gluetun) is a person's Fix it, never automatic.
- **N5:** checked against production's Docker, 29.0.4 (`docker version`, read-only). Docker 29 says "cannot join
  network namespace of a non running container" (the soak on 29.6.2 printed exactly that). The older daemons'
  "cannot join network of a non running container" is matched too.

### The re-check of round 2 (4fd5c0fd), fixed on the carrier

- The code matches the lead's decision: only the app and qBittorrent are startable, and `rule_errors` refuses a
  rule naming gluetun or bitmagnet. qBittorrent starts in the two cases only, with gluetun running and healthy read
  afresh at the moment of acting. The caps are per rule. S1–S3 and N1–N5 are fixed.
- **F1 (fixed by the desk):** qBittorrent also binds `/etc/vpn`'s files, which are root-only (0700) on
  production's host. The watchdog runs as the owner's user and got EACCES on them, so a late downloads drive read
  "unreadable" for good: qBittorrent never started, and no alert said so. A `PermissionError` on a bind source other
  than the one Docker named now counts as present, because Docker reads it as root. The named source refusing still
  says "can't be read". `test_f1_a_root_only_bind_the_helper_cant_read_doesnt_stop_qbittorrent` fails on 4fd5c0fd.
- **F2:** the `drive-unreadable-at-start` alert watches the app's drive only. An unreadable downloads drive shows as
  qBittorrent's broken row on Settings → Health (Fix it).
