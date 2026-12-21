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

**Production runs watchdog-only since 12-09; the socket and Fix it buttons follow this PR** (the merge desk's
production review of the helper, "Day 37: the desk's production review" below).

Whether a stranger's install really runs itself is measured by [the leave-alone soak](SOAK.md): a fresh install
from the OSS export with this watchdog, on the test host. Nobody touches it for 14 days, and it gets one probe a day.

## How a rule works

One engine (`deployment/host-helper/clearstream_helper.py`, `watchdog`) runs every rule in
`deployment/host-helper/rules.json` once a minute (`clearstream-watchdog.timer`). A rule is data:

| Key | Meaning |
|---|---|
| `when` | conditions, all must hold: a named **signal** (`tunnel_connections`, `docker_free_gb`, `build_cache_gb`, `container_health`, `container_status`, `unit_state`; day 31: `public_first_mb_s`, `tailnet_first_mb_s`, `mount_blocked`), an op and a value; `missing: bad` counts no answer as bad. Checked in order, so a cheap first condition spares a costly one (the disk rule reads free space every minute, and the build cache only once the disk is low). |
| `only_if` | guards that switch the rule off while they don't hold, resetting its count (`tunnel_active`: a tunnel stopped on purpose is not the watchdog's to start) |
| `checks`, `span` | bad on this many checks in a row, over at least this many seconds |
| `requires` | guards that must hold to act; otherwise it waits (`tunnel_settled`, `internet_up`; day 31: `tunnel_idle`, nobody mid-request through the tunnel; `tunnel_quiet`, no request but the probe's own across the whole span; `nobody_watching`, the app's presence count is 0; `vpn_healthy`, Gluetun running and healthy) |
| `action` | one of `WATCHDOG_ACTIONS`: `restart-outside-access`, `prune-build-cache`, `alert` (runs nothing), or (day 31) `start-exited-container` (the watchdog's own: it only *starts* a stopped app, qBittorrent or (day 37) engine whose missing drive is back). Never a restart of the VPN stack, the app or the engine, and never a connector (desk review B1). |
| `cooldown`, `per_hour`, `per_day` | seconds between two actions; actions in any hour (at most 6); optional, actions in any 24 h (at most 3; required for `start-exited-container`). Past the cap, one "gave up" alert, then nothing until the signal is fine again. |
| `why`, `title`, `alert`, `gave_up_*` | the event's words on the Health page, and the phone alert's title and text (`{minutes}`, `{per_hour}`) |

Every action is written to the helper's event log. The Health page shows it ("Fixed itself at 21:04: restarted outside
access"), the app copies it into the activity log under "watchdog", and the owner gets a phone alert. A rules file
that names anything else (a command, an unknown signal, guard, container or unit, a cap over 6) is refused whole, and
no rule runs. `install.sh` checks it before installing.

**To add a rule:** add an entry to `rules.json` with its evidence, and a test in `tests/test_d30_host_helper.py` that
runs it against the fake host. A rule that needs a new signal or action needs a code change in the helper, with its
own review.

## The rules that run (day 30, day 31, day 39)

| Rule | Signal and threshold | Action | Cool-down, cap | Evidence |
|---|---|---|---|---|
| `outside-access` | the tunnel's registered connections < 1 (or its metrics don't answer), 3 checks over ≥ 150 s; the unit active and up ≥ 180 s; the internet answers (1.1.1.1 or 9.9.9.9 on 443) | `restart-outside-access` (`systemctl --user restart clearstream-cloudflare`) | 15 min, 2 an hour | 11-29 09:39-15:04 UTC: 5 h 25 min with 0 connections while the internet worked (`speed-cf-20261202/REPORT.md`, `tunnel-drops.txt`). 6 restarts by hand since 12-02 (journal). 12-01's 5 blackouts of 5-63 s stay under the span. |
| `docker-disk` | Docker's disk < 15 GB free **and** ≥ 2 GB of build cache, 3 checks over ≥ 120 s | `prune-build-cache` (`docker builder prune --filter until=48h`: never images, so every rollback tag stays) | 6 h, 1 an hour | 7+ cleanups by hand: ~11-15, 11-26, 12-02 13:14 (97 % full, 7.4 GB free; 3.2 GB of build cache older than 48 h among what went), 12-03 11:03, 11:05 (cache trimmed to 2 GB: 19 GB free), 21:50, 22:03 (`RECOVERY-20261202.md` lines 15, 154, 236) |
| `beta-nightly` | `clearstream-beta-nightly.service` is `failed` | `alert` (runs nothing) | 20 h, 1 an hour | failed 4 of 4 nights in the journal: 11-30 and 12-03 (the watch, exit 3), 12-01 and 12-02 (the gate). 2 were false fails, and the cause needs an agent. Day 31: its causes are fixed (OPERATIONS.md "Day 31: beta follows production"); the alert stays for the next one. |
| `outside-access-slow` (day 31) | the public door takes > 2 s to its first MB (or none in 15 s) **while** the tailnet door takes < 0.5 s, on every probe for ≥ 15 min (one probe of both doors every 5 min, kept across runs); the unit active and settled; the internet answers; **nobody mid-request through the tunnel, no request but the probe's across the whole 15 min, and nobody watching** (#382 review S3) | `restart-outside-access` | 4 h, 1 an hour | 12-02 13:52 → 12-03 03:02: a cloudflared ~13 h old served a Play's first frame in 2.79 s against 1.01-1.29 s after a restart; request times 1.7-2× with a worst of 2.3 s, 3 samples (`speed-cf-20261202/summary-ethernet.md`, `curl.jsonl`). Calibration 2026-12-04T00:56Z on a healthy tunnel ~22 h old: first MB 0.73-0.95 s public, 0.013 s tailnet (`~/.local/state/clearstream/d31-first-mb/`). |
| `start-app-after-drive` (day 31) | the app is Exited (or never started) with Docker's "bind source path does not exist" error, **and** that path is there now and not empty, 2 checks over ≥ 60 s | `start-exited-container` (`docker start clearstream-app`, after the helper reads it afresh) | 10 min, 2 an hour, **3 a day** | production's film drive is ntfs-3g, `nofail`, 30 s device timeout; `create_host_path: false` refuses the container when it's late, and Docker's restart policy applies only after a successful start (the day-31 headless inventory and Jetson soak) |
| `start-downloads-after-drive` (day 31) | the same, for qBittorrent, **or** qBittorrent stopped with "cannot join network namespace" (it started before Gluetun: the soak's reboot-order left it Exited for good); **requires** `vpn_healthy` (Gluetun running and healthy: qBittorrent lives in its network), read again when it acts | `start-exited-container` | 10 min, 2 an hour, 3 a day | as above |
| `vpn-storm` (day 37) | more than 3 new VPN tunnels in the last hour (`vpn_tunnel_changes_1h`, read from the host's `/proc`, never inside Gluetun) | `alert` (runs nothing; never acts on Gluetun) | 6 h, 1 an hour | the 11-21 storm (4 reconnects in 44 min) and the 11-19 outage (2,055 restarts) alert; 11-20's (at most 2 an hour), 11-24's and 11-27's stay quiet. See "Day 37: the VPN tunnel-storm alert". |
| `drive-missing-at-start` (day 31) | the app is Exited with that error and the path is still missing or empty, 5 checks over ≥ 5 min | `alert` ("the media drive is missing; plug it in and Clearstream starts by itself") | 20 h, 1 an hour | as above |
| `boot-heal-failed` (day 39) | the cold-boot self-heal's verdict (`/run/clearstream-boot-heal/state.json`, signal `boot_heal`) is `failed`: after 15 min of tries the Projects drive isn't mounted or `bitmagnet.service` isn't active; 1 check | `alert` (runs nothing; the self-heal itself retries every 15 min), with its reason; "back after the restart" once a run is `fine` or `healed` | 6 h, 1 an hour | the 12-11 boot: Projects dirty after a hard reset, ntfs3 refused it, `mnt-bitmagnet.mount` and Bitmagnet failed "dependency" and stayed down until an agent mounted them by hand. See OPERATIONS.md "Cold boot self-heal (day 39)". |
| `bitmagnet-down` (day 39) | `bitmagnet` or `bitmagnet-postgres` not running (signal `bitmagnet`: `down`; quiet when neither is installed or Docker doesn't answer), 15 checks over ≥ 15 min; only while `vpn_healthy` | `alert` ("search index is down" / "…is back") | 6 h, 1 an hour | as above: nothing said Bitmagnet was down on 12-11; the Health page shows search's source, but nobody was looking |

**`start-exited-container`, its limits (day 31; lead decision 2026-12-04, an allowlist change: SECURITY.md "Day 31:
start-exited-container").**
- **The first line of defence is ordering, not this rule.** Make Docker wait for the drive, so the containers never
  start without it: `sudo systemctl edit docker.service`, then add `[Unit]` and
  `RequiresMountsFor=/media/you/YourDrive` (the folder in `fstab`). Docker then starts only once that mount is up. That
  is root's systemd, so it's the owner's step; this rule is the backstop for an install that hasn't done it.
- **Narrow by design:**
  - it only *starts* a container that is stopped, never restarts a running one;
  - only the app, qBittorrent and (day 37) the engine (`STARTABLE`), **one container per rule** (the rule's `container`, which must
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

The Storage row on the Health page reads "Can free up to 4.2 GB" with a **Clean up** button when the helper's dry run
finds 1 GB or more. The press runs the helper's fixed `clean-up` action, which measures the plan **again at the press**
(never the app's list) and removes only what these rules allow:
- **In `/dev/shm`, folders their creator marked with `.clearstream-cleanable`, older than 2 days by the newest file
  inside** (day 37, "Clean up removes only marked folders" below: a name alone never counts, and no loose file goes):
  - gate evidence (`clearstream-promises-*`) and test browser profiles (`cs-sheet-browser-*`);
  - a sandbox's data folder under `clearstream-sbx-<uid>/` whose containers are all gone. This is only when Docker's
    container list was read: if `docker ps` fails, no sandbox folder is planned (#382 review S1).

  It skips anything that isn't the owner's, any link, any folder a process sits in or holds a file open in, any folder
  with a lock held on anything in it, and a folder of more than 20,000 entries. Nothing else in `/dev/shm` (beta's data, release trees) and nothing under `~/.local/state` (the evidence
  record) is ever touched.
- **Whole images** of `clearstream-nas` and `clearstream-engine` only (#382 review B1: kept or removed **by image**,
  across all its tags, from `docker image ls --no-trunc`; `docker system df -v` shows one tag per image). Every tag of
  a planned image goes with `docker rmi TAG`, by tag and never forced, and its bytes count once, with its last tag.
  An image is kept if **any** of its tags is kept:
  - any image a container uses, or one Docker gave no usage for;
  - an image also tagged in another repository;
  - the newest 3 `before-*` rollback tags per repository, and every `before-*`/`rollback-*` tag made in the
    last 7 days, by the time in its name (day 37: a rollback tag points at the image a deploy replaced, built
    long before, so the image's own age never kept it), or whose time can't be read or lies in the future (kept
    until it is 7 days in the past);
  - tags under 3 days old, and `release-*` tags under 14 days;
  - `:local`, and every line (`repo:tag` or a bare tag) of `~/.config/clearstream/host-helper/keep-images.txt`, which
    `install.sh` seeds with the teams' test images (`release-6d244b6`, `release-6d244b6-l`,
    `pdl-688d265-643902c8`), and of the desk's `~/.local/state/clearstream/keep-images.d/*.txt` (open PRs' gate images).

  If Docker's tag list or usage can't be read, no image is planned.
- **Build cache** older than 48 h, as the `docker-disk` rule clears. The figure is what that prune can free
  (day 37, `prunable_cache`), not `docker system df`'s Reclaimable: see "Two symptoms" below.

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
| 1 | Gluetun tunnel restart storms | 11-19 outage (2,055 startup restarts); 13 periodic 11-19 → 21; 11-24; 11-27 04:20; one after the 12-02 reboot | `restarting VPN` in Gluetun's log; `tun0` ifindex changes | the owner: Wi-Fi band lock (11-21), then Ethernet (12-02 23:17) | alert (day 37: **built**, `vpn-storm`) + C | done: the alert-only rule `vpn-storm` (> 3 new tunnels an hour) and the Health page's VPN connection row. Never act on Gluetun automatically. |
| 2 | qBittorrent wedged after a tunnel change | ≥ 4 (above) | 0 DHT nodes and not connected; a new tunnel | `docker restart clearstream-qbittorrent` | A (exists) | port it into the engine once a VPN-exit signal exists |
| 3 | Disk cleanup | 7+ (above); `/dev/shm` held 6 GB of old pytest folders (ledger) | system disk 92-97 % (7-14 GB free) | build cache, images, worktrees, volumes, emulator images | A (build cache: **runs**); B or C (the rest) | the next safe tier: stopped sandbox containers, `/dev/shm/*-pytest*` and `/var/tmp/clearstream-sbx/*` older than 24 h that nothing uses, unused Clearstream image tags (never `before-*`, `rollback-*` or in use). Worktrees and emulator images stay the owner's. |
| 4 | Cloudflare tunnel down or degraded | down 11-29 (5 h 25 min), 11-30 (11 s), 12-01 (5 × 5-63 s); degraded once, 12-02 13:52 → 12-03 03:02 (first frame 2.8 s against 1.1 s, ~26 `stream closed`/h); 6 restarts by hand | 0 registered connections; slow first MB through the public door | `systemctl --user restart clearstream-cloudflare` | A (down: **runs**) | degraded: a probe of the public URL's first MB (> 2 s on 3 probes while the LAN path is fine), acting only when no outside viewer is playing, 30 min cool-down, 4 a day |
| 5 | Beta nightly failed | 4 of 4 nights | the unit `failed` | 2 false fails (code), 2 real gate breaks | alert (**runs**) + C | the false fail on a quiet log is a code fix (RECOVERY line 153) |
| 6 | Stuck or paused downloads | 10 of 17 kept copies paused since 11-25 (fixed in code 12-02); 3 dead swarms (12-03); 6 stale paused engine torrents (12-03) | paused, or 0 peers for > 1 h | code; clean-up by hand still open | B or C | an alert with counts only (ledger line 240's wish). Removing a download is the family's choice. |
| 7 | Artwork failures, re-fetches | 84 in 10 h (11-28/29); ~0.8 GB a night of logo re-fetches | `artwork unavailable` | code (connectors) | C | none |
| 8 | OpenSubtitles failures and quota | every search failed 12-02 23:13 → 12-03 01:56; credentials 12-02; quota 12-03 12:06 | errors on every search | code (#338, #346), the owner's keys | C | an error-rate alert (> 10 in 10 min) needs an app-side signal |
| 9 | Reboot fallout | 11-26 22:16 (beta restart-looped); 12-02 ~11:10-11:41; **12-10/12-11: 3 hard resets, Projects drive dirty, Bitmagnet and ssh down**; **12-12 19:43Z: an 11.4 h stop, the boot self-heal `healed` Bitmagnet, keyring locked so headless Chrome hangs ([Day 40](days/DAY-40.md))** | the boot list; `/dev/shm` wiped | code (beta.sh); **day 39: `deployment/boot-heal/` (systemd, owner install)** | boot self-heal + alert (day 39: **built**, `boot-heal-failed`) + C | the owner's install step and the next real reboot (OPERATIONS.md "Cold boot self-heal") |
| 10 | Beta sessions lost on refresh | 12-03 17:03, ~20:10 | the owner signs in again | queued for day 31 | C | none |
| 11 | Postdeploy check and the 90 s watch | 46 deploys, 21 of 21 checks each time, the watch always clean, 0 rollbacks | none | already in the deploy scripts | leave | none |
| 12 | The engine's "0 files" after a restart or tunnel change | no restart by hand found | none | fixed in code (2cdd4298, `_with_info`, in the default branch) | C (done) | the rules card's "known live bug until #211 ships" note looks out of date |
| 13 | Bitmagnet down, app unhealthy | one config miss on 11-29 (a hostname); **12-11 after the hard reset (its image's drive didn't mount)** | none | a compose fix; **day 39: the cold-boot self-heal starts it** | alert (day 39: **built**, `bitmagnet-down`) + C | the Health page shows both |

**Day 31 progress on the table:**
- **#3:** tier 2 is a "Clean up" press (above).
- **#4:** severe slowness is rule `outside-access-slow` (above); mild slowness waits for more evidence.
- **#5:** the beta nightly's causes are fixed, and it now takes production's image (OPERATIONS.md "Day 31: beta
  follows production").
- **#10:** beta sign-ins survive a refresh, checked after each one.
- **Still open, in rank order:**
  1. ~~the qBittorrent watchdog into the engine~~ built on day 37 where the VPN fixes are on ("qBittorrent's
     watchdog in the helper", below); production keeps its timer;
  2. ~~a Gluetun tunnel-storm alert (needs a `tun0` signal)~~ built on day 37 (`vpn-storm`, below);
  3. stuck-download counts as an alert;
  4. an OpenSubtitles error-rate alert (needs an app-side signal);
  5. ~~a qBittorrent-only restart for installs without the VPN fixes~~ **decided day 37 (the lead): one switch.**
     No second, qBittorrent-only opt-in: one switch is simpler for a stranger to understand, and qBittorrent sits
     inside the VPN stack's network, so restarting it is a VPN-stack fix anyway. Instead `install.sh` asks one plain
     question on a first install ("Day 37: one switch", below).

**Not found or not verified:**
- Gluetun's own log: the inventory ran no docker commands, so its counts come from the docs.
- Anything before 11-29: the journals start there.
- How the 11-29 tunnel outage ended.
- What agents did during the Codex period (11-30 → 12-02).
- How long a cloudflared restart interrupts an outside viewer (not measured; the Health page says "a few seconds").
- The old qbit-watchdog timer can't tell a Gluetun recreate from a real tunnel change: tun0's index starts again at 3
  in every new Gluetun container, so a recreate can make `tun-handled` look stale (production 12-09: 4 against 3, a
  false fast restart pending; the desk set it to 3). The helper's key, Gluetun's StartedAt with the index, covers this
  where the VPN fixes are on (#542 review).

## Day 39: after a power cut (`boot-heal-failed`, `bitmagnet-down`)

Three hard resets on 12-10 and 12-11 left the Projects NTFS drive dirty. ntfs3 refused it, and Bitmagnet (its image
lives there) stayed down for the rest of the boot, with no signal. The fix is a boot-time self-heal outside the helper
(`deployment/boot-heal/`, systemd units installed by the owner; OPERATIONS.md "Cold boot self-heal (day 39)"). The
helper only reads its verdict and Bitmagnet's containers:
- signal `boot_heal`: `state` from `/run/clearstream-boot-heal/state.json` (`CLEARSTREAM_HELPER_BOOT_HEAL` points it
  elsewhere; tests use a missing file), `None` when there is none, so a box without the self-heal stays quiet;
- signal `bitmagnet`: `running` when both containers run, `down` when either exists and doesn't, `absent` when
  neither exists, `None` when Docker doesn't answer.
Both rules are `alert` only. The self-heal does the starting; the helper never touches a mount or Bitmagnet.

## Day 37: the VPN tunnel-storm alert (`vpn-storm`)

**What the person sees.** When the VPN reconnects more than 3 times in an hour, one phone alert: "The VPN keeps
reconnecting, so downloads keep pausing. Films already downloaded play as normal. On Wi-Fi, a wired connection usually
fixes this. If it keeps happening on a wired connection, the VPN service itself may be having trouble." (#531 review 2,
in the lead's words: it stays true for both causes, because a cable fixes 11-21's Wi-Fi storms
but not an upstream outage like 11-19's.) The Health page gains a **VPN connection** row ("Keeps downloads private"):
- "Steady", or "Steady (reconnected 2 times in the last hour)";
- over 3: needs a look, "It reconnected 5 times in the last hour, so downloads keep pausing. On Wi-Fi, a wired
  connection usually fixes this. If it keeps happening on a wired connection, the VPN service itself may be having
  trouble.";
- never a button: the fix is the person's network, not a restart;
- no row while the VPN is down (Downloads already says so), with no VPN set up, or when the helper can't tell.

**Alert-only, by design.** It never restarts, recreates or runs anything in Gluetun. Restarting Gluetun during a
storm adds one more reconnect; both 11-19→21's storms ended when the owner changed the network (a Wi-Fi band lock on
11-21, Ethernet on 12-02).

**The signal: a new tunnel.** The qBittorrent watchdog reads tun0's interface index with `docker exec
clearstream-gluetun`, but #528 m1 bans exec into Gluetun while the VPN fixes are off (production). So the helper
reads the same number from the host:
1. `docker inspect --format '{{.State.Pid}}|{{.State.StartedAt}}' clearstream-gluetun` (a read);
2. `/proc/PID/comm` must start with `gluetun` (production: `gluetun-entrypo`), so a PID from another PID namespace
   is never read as Gluetun's;
3. `/proc/PID/net/igmp` lists Gluetun's network namespace's interfaces with their index; tun0's is the tunnel.
   Checked on production read-only as uid 1000: `3 tun0`, the same 3 as the qBittorrent watchdog's `tun` file.
   Both files are read through one handle on `/proc/PID`, so they are of the same process. An install that renames
   Gluetun's `VPN_INTERFACE` sets the same name as `CLEARSTREAM_HELPER_VPN_INTERFACE` in `helper.env`; otherwise the
   row reads the VPN as down and hides. The helper never reads Gluetun's own environment, which holds the VPN's keys.

The tunnel's identity is `StartedAt#ifindex`: a Gluetun restart makes a new namespace where the index can repeat,
and the first tunnel of a new start is no change.
The watchdog measures once a minute and keeps, in `vpn-tunnel.json`, the times of new tunnels for 24 h and the
current tunnel's identity (Gluetun's start time and the interface's number); nothing else.
The first tunnel seen is no change, and the same tunnel back after a gap (no tun0) isn't one either. The Health
page's snapshot reads that file without measuring, and treats it as missing once it is over 10 minutes old.

**It says it can't tell rather than guess:** no Gluetun container, Docker not answering, inspect output that isn't
`PID|STARTED` (a PID of ASCII digits only), a PID with no `/proc` folder, a PID that isn't Gluetun's (the soak's
Docker-in-Docker) or an unreadable file all give no reading, and a rule with no reading stays quiet.

**The evidence, replayed** (docs/VPN-HEALTH.md's Gluetun restart times, UTC, sampled a minute apart:
`tests/test_d37_vpn_storm.py`):

| When | New tunnels | Most in an hour | Alert |
|---|---|---|---|
| 11-19 outage, **a synthetic replay** (the real one, 16:07-19:40, retried every 6 s, 2,055 times: VPN-HEALTH.md "Separate event") | the replay: one every 5 min from 06:00 for 8 h | 12 | 06:15, then 12:15 (the 6 h cool-down) |
| 11-20 16:39 → 11-21 00:29 | 7 | 2 (17:32, 17:40; 23:22, 00:08) | none: the qBittorrent watchdog's job |
| 11-21 15:04, 15:13, 15:32, 15:48 | 4 in 44 min | 4 | one, at 15:48 |
| 11-24; 11-27 04:20 | 1 each | 1 | none |

**Limits.**
- Sampled once a minute: two reconnects within one minute count once. A storm still crosses 3 within the hour.
- It depends on the watchdog timer running; a stopped timer means no row rather than a stale "Steady".
- Under Docker-in-Docker (the Jetson soak) the PIDs are the inner daemon's, so it reads nothing there. The tests
  fake `/proc`; production's read was checked by hand.
- 3 an hour is the inventory's line. 11-20's 2 an hour stayed quiet on purpose: qBittorrent's watchdog handles a
  single reconnect.
- **Deliberate recreates don't count** (#531 review 3; the lead's decision). A deploy that recreates Gluetun, a Switch
  (`apply-vpn`), a reboot or `docker compose up` gives Gluetun a new start time (`StartedAt`), and the first tunnel
  of a new start is no change: only new tunnels within one container start count. Every storm in VPN-HEALTH.md was
  Gluetun restarting its tunnel inside one container start, so all of them still count. The cost: a container that
  crash-loops sends no phone alert at all (no rule watches Gluetun's health): the Health page's Downloads row shows
  Gluetun unhealthy when a reading catches it, and qBittorrent's watchdog restarts qBittorrent (#536 review).
- An upstream outage (11-19's) can show as many restarts or as none: while Gluetun's startup check retries, tun0 may
  never come up, which reads as "down" (no row; the Downloads row says the VPN isn't connected).

## (B) Fix it buttons on the Health page

Restart Clearstream or outside access, and clear old build files. Each restart that would stop a film first says how
many are watching, never who or what. Downloads and the VPN (Gluetun, then what lives in its network) have a Fix it
only while their row is broken. Since day 37, everything that restarts Gluetun or a container in its network
(`IN_VPN_NETNS`: qBittorrent, the engine, Bitmagnet) is off unless the person opts in (`helper.env`), and so is
Switch's recreate of the VPN (#528 round 2). It always asks first, saying what stops, and the helper refuses it when its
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

## Day 37: the desk's production review (2026-12-09, on fbcebcbc): answered

The merge desk read `deployment/host-helper` against live production before installing it. Production runs the
watchdog only until this lands; the socket and the Health page's Fix it buttons follow it. Each answer has a test in
`tests/test_d37_host_helper_safety.py` that fails on fbcebcbc and passes after.

**Majors.**
- **M1: `restart-vpn` (and `restart-downloads`) ran `docker restart clearstream-gluetun`.** Production's rule is that
  no agent and no button restarts the VPN stack. Both actions are now off unless the helper's unit carries
  `CLEARSTREAM_HELPER_VPN_FIXES=1` (in `~/.config/clearstream/host-helper/helper.env`, which production doesn't
  have; since "Day 37: one switch", `install.sh` writes it only on a first install's yes or `--vpn-fixes=yes`). Off, a press answers `not_configured` ("Restarting the VPN or downloads from
  here is turned off on this server.") before any reading or cap, `Host.restart` refuses them whoever calls, and the
  snapshot lists them in `fixes_off`. The Health page then shows the broken Downloads row with no button and says
  "Restarting it from here is turned off on this server: restarting the server computer brings it back." (Round 2:
  `restart-engine` and Switch joined them, and the words became "If it stays like this, restart the server
  computer.", only on a row that isn't working.)
  A stranger's install can turn them on; that is an OSS follow-up for the install docs.
- **M2: Clean up removed `/dev/shm` entries matched by globs, and could `docker rmi` an image a stopped container
  used.** Now:
  - no glob: one `os.listdir` of `/dev/shm` and of `clearstream-sbx-UID`, each name matched whole (`fullmatch`)
    against the fixed kinds; a folder kind must be a folder and a file kind a regular file, never a link;
  - each planned entry carries its device and inode; the moment before removing it the helper reads it again (same
    exact path, same device and inode, still the owner's, nobody in it, still stale) and skips it otherwise;
  - images: the in-use set comes from Docker's own list (`docker ps -a -q`, then `docker inspect {{.Image}}`), not
    `system df`'s count; unreadable means no image is planned. The moment before removing, the plan is made again and
    each tag must still name the same image ID (`docker image inspect {{.Id}}`); then `docker rmi TAG`, never forced.
    The newest 3 `before-*` rollbacks and the keep files stay kept as before.
- **M3: `access-status` ran `docker exec` into Gluetun to hash the WireGuard key, ungated.** The exec now runs only
  where `CLEARSTREAM_COMPOSE_FILE` is set (where the connectors act), which production never sets. Without it the
  status still names the provider and type, from `docker inspect`'s fixed fields.

**Minors.**
- **A watchdog `--dry-run`:** `python3 clearstream_helper.py watchdog --dry-run` evaluates every rule from the saved
  state and prints one JSON line each (`{"rule", "outcome", "would_act"}`, outcome `would:ACTION` when it would act).
  Its runner refuses every restart, start, prune, rmi, exec and alert. (Round 2, M-B: it did save measurements and
  probe both doors; now it runs on a throwaway copy of the state and never fetches.)
- **Daily caps per action across rules** (`ACTION_PER_DAY`): `restart-outside-access` 6, `prune-build-cache` 4,
  `start-exited-container` 9, kept in `limits.json` (`watchdog_day`). An all-day Cloudflare outage used to allow about
  48 tunnel restarts; now 6, then one alert ("stopped trying until tomorrow. Settings → Health still has Fix it.").
- **The hourly cap counts every action**, prunes and clean-ups too: "6 fixes in the last hour already".
- **`uninstall.sh` keeps the person's files:** it removes only the files `install.sh` copied, and says which settings
  it kept (`doors.env`, `keep-images.txt`, `helper.env`, the token).
- **The engine joins `STARTABLE` (decided with evidence).** A read-only `docker inspect` of production's engine: it
  binds the downloads folder on the media drive and `/etc/vpn/resolv.conf`, its network is Gluetun's
  (`container:…`), restart policy `unless-stopped`. So a late drive or a reboot order leaves it Exited exactly as
  qBittorrent, and fast starts stop. The new rule `start-engine-after-drive` copies the downloads rule (requires
  `vpn_healthy`, 10 min, 2 an hour, 3 a day); `rule_errors` refuses a rule for a container in Gluetun's network
  without `requires: vpn_healthy`. This widens the lead's 2026-12-04 decision (app and qBittorrent): flagged to the
  lead; SECURITY.md "Day 37: the host helper's production review".
- **OPERATIONS.md** said `update_actions` was live; it isn't joined to the helper yet, and now says so.

### Round 2 (the desk's review of e34793af, notes 3200e8b3): answered

Each answer has a test in `tests/test_d37_host_helper_safety.py` that fails on e34793af and passes after.

**Majors.**
- **M-A: `restart-engine` restarted a container in Gluetun's network outside the switch.** The switch now covers every
  restart of Gluetun or of a container in its network. `ACTION_TARGET` names each restart's container, and
  `VPN_STACK_FIXES` is derived from it (`restart-vpn`, `restart-downloads`, `restart-engine`), so a new restart can't
  be left out. With the fixes off:
  - the socket answers `not_configured` and `Host.restart` refuses, whoever calls;
  - the snapshot lists the action in `fixes_off`, and the Health page's Fast starts row shows no button;
  - a row that isn't working adds "If it stays like this, restart the server computer."; a Working row only loses
    its button.
- **M-B: `watchdog --dry-run` wrote state and fetched through both doors.** The old dry Host passed the real Host's
  methods through. So `door_probe` downloaded the first MB through each door and wrote `probe.json`, and
  `sample_requests` and `build_cache` wrote `requests.json` and `disk.json`, all outside the state lock. Now:
  - the state's files are copied under the lock into a throwaway folder;
  - the dry run is a real `Host` (`_DryHost`) over that copy and a `_DryRunner`;
  - the runner's `first_mb` never fetches: it returns the last saved figure for that door;
  - every save lands in the copy, which is deleted afterwards.
  The test checks that the state folder is byte-identical afterwards and that no first-MB fetch was made.

**Minors (lead decisions).**
- **m1: the VPN stack needs the opt-in everywhere.** Two more things now need `CLEARSTREAM_HELPER_VPN_FIXES=1` as well
  as `CLEARSTREAM_COMPOSE_FILE`:
  - the `docker exec` into Gluetun (`live_key_hash`, used by `access-status` and test-vpn's key check, which then
    fails closed with `key_unchecked`);
  - Switch (`apply-vpn`'s `compose up --force-recreate gluetun qbittorrent`). The helper refuses it at the socket and
    in `Host.restart`, and `connector_actions.perform` refuses it too.
  `fixes_off` lists `apply-vpn` as well.
- **m2:** Clean up's last `lstat` before removal compares (device, inode) with the plan, not only the kind.
- **m3:** `rule_errors` refuses two `start-exited-container` rules naming one container, so a container's caps are
  its own.

**Nits.**
- One list for "in Gluetun's network": `IN_VPN_NETNS` (qBittorrent, the engine, Bitmagnet). `VPN_GROUP` is gone.
- The action row above now says the watchdog only *starts* the app, qBittorrent or the engine, and never restarts
  them.
- Clean up reads the busy folders once per pass, and the image plan once before the removals, instead of once per
  entry or per image. Each tag is still re-checked by ID just before its `rmi`.
- `FIX_OFF` is one calm sentence that says what to do (PRODUCT.md "How it talks"). The Health page is the
  administrator's, so restarting the server computer is a fair thing to ask there.

### Follow-ups to #528 round 2 and #531 (the desk's notes 1e38bdc0 and 92e1484d): answered

One PR after #531, stacked on it. Tests: `tests/test_d37_r2_followups.py`, `tests/test_d37_vpn_storm.py`
(`test_r531_*`) and `tests/d31_access_panel.cjs`. Each test of a change fails on #531's head (f3a34a7d); the
dry-run-leaves-the-tunnel-file and outside-VPN tests guard behaviour that was already right.

**#528 round 2's follow-ups.**
1. **The Connectors VPN card with the helper's VPN switch off** (a Compose file set, no `helper.env` opt-in: a
   stranger's install). It said "Testing and switching need the host helper" and "Couldn't check that this key isn't
   the one in use", and a press got a 409 with the same words. Now the card reads the snapshot's `fixes_off`:
   - it carries `off`: "Switching the VPN from here is turned off on this server, and so is the key check a WireGuard
     test needs. docs/CONNECTORS.md says how to turn them on.";
   - no Switch; Test only for a set-up with no key to check (OpenVPN);
   - both presses answer 409 with those words;
   - a VPN set up outside Clearstream keeps its own words.
2. **`_DryRunner` is an allowlist of reads** (`READS`: docker inspect, image inspect, image ls, ps, system df;
   `systemctl --user show`; `tailscale status --json`). Everything else, stop, kill, rm, pull, system prune and
   systemctl reload included, is refused and recorded. Only `get`, `reachable` and `disk` pass through as methods.
3. **The comment at `connector_actions.py`** now names the one exception: the watchdog's `start-exited-container`
   may still `docker start` an already-stopped qBittorrent or engine while Gluetun runs healthy.

**Nits.**
- `rule_errors` names a list or object where a name belongs as an error instead of raising `TypeError: unhashable`
  (`_named`).
- The dry run's docs said it "fetches nothing". It downloads nothing; it still makes the readings the real run makes
  (the internet check's TCP connect, cloudflared's loopback metrics). OPERATIONS.md and SECURITY.md now say so.
- The dry run no longer creates the live `lock` file: `Store.lock(create=False)`, and with no lock file yet it copies
  without one (every save is a rename).

**#531's follow-ups.**
1. The "11-19 outage" replay row is labelled synthetic, with the real outage's window and retry rate.
2. The alert, its gave-up text and the Health row name both causes: Wi-Fi (a cable fixes it) and the VPN
   service (the lead's words: "If it keeps happening on a wired connection, the VPN service itself may be having
   trouble.").
3. Deliberate recreates (a new Gluetun start) don't count; only new tunnels within one container start do (the
   lead's decision; it replaced a Limits note that they counted).
4. New tests: a dry run leaves the live `vpn-tunnel.json` alone; a PID with no `/proc` folder and garbled inspect
   output read as can't tell.
- Nits: the PID must be `isdecimal()` and `isascii()`; one directory handle for both `/proc` reads; the docs say
  what `vpn-tunnel.json` keeps (the times and the current tunnel's identity); the interface's name is
  `CLEARSTREAM_HELPER_VPN_INTERFACE` (default `tun0`) for an install that renames Gluetun's.

**The desk's early review of these follow-ups.**
- Test's refusal, like Switch's, gives the "switching is off" reason only for Clearstream's own VPN; an outside
  WireGuard VPN (whose key can't be checked) keeps "Testing needs the host helper…".
- CONNECTORS.md's "turn it on" steps also name `CLEARSTREAM_COMPOSE_FILE`: Switch needs both.
- The interface's name may run straight into the colon in `/proc/PID/net/igmp` (names of 10 or more characters), so
  it's matched before whitespace or `:`.
- `CLEARSTREAM_HELPER_VPN_INTERFACE` must be a name Linux allows (`[A-Za-z0-9_.-]`, at most 15 characters); anything
  else is logged to the helper's journal and `tun0` is read instead.

## Day 37: two symptoms from production's Health page (the desk, 2026-12-09 ~19:00Z): fixed

The desk read these with read-only scripts against the installed helper (fbcebcbc) and the app (5a4d4214). Tests:
`tests/test_d37_cleanup_rollbacks_storage.py` (6, A; each failing on 2cada736) and
`tests/test_d37_storage_row_build_cache.py` (10, B and C; each failing on 03099f0b). The second points Clean up at
its own folder and refuses any real path outside it; run it in the py3.12 container, never on a host. (A first draft
ran Clean up on the desktop's real `/dev/shm` and emptied a live gate sandbox's data folder.)

- **A. Clean up would have removed recent rollback tags.** Its dry run planned 64 `before-*` tags dated 12-03 to
  12-08 (58 `clearstream-nas`, 6 `clearstream-engine`): 0.58 GB. The desk didn't press it. The cause: a rollback
  tag was kept only if it was one of the newest 3, or if its **image** was under 3 days old, and a `before-*` tag
  names the image a deploy replaced, which was built days or weeks before. Now every `before-*`/`rollback-*` tag
  whose name carries a time in the last 7 days (`ROLLBACK_DAYS`, UTC) is kept, whatever the image's age; a time
  that isn't a real date keeps the tag, as a name without one already did. So does a time in the future (a clock
  set wrong, or a hand-made tag): it is kept until it is 7 days in the past, then only the newest-3 rule holds.
- **B. The storage row named the wrong disk and offered a fix that couldn't help.** It said "Getting full: 22 GB free".
  That was the free space of the volume with the fewest bytes free: the system disk, at 10.4 % free and above its
  line. The drive under its 10 % line was /downloads (1.9 TB, 94.8 GB free). The row also offered Clean up, which
  frees only Docker's disk, so a press left the row at "look". Now the words come from the drive that crossed its
  line and name it ("The downloads drive is getting full: 95 GB free."). When several drives are over their line,
  the one with the lowest share free is named. "Almost full" (under `MIN_FREE_BYTES`) names the drive with the
  fewest bytes free. Clean up and Clear build files are offered only while Docker's own disk is under its line, on a
  "look" row and on an "almost full" one alike (#538 review: "almost full" never offered a fix, even for the database
  on Docker's disk).
- **C. The build cache it promised wasn't freeable.** Clean up's dry run and the snapshot counted `docker system df`'s
  Reclaimable figure, 1.727 GB. Yet the prune Clean up runs (`docker builder prune --force --filter until=48h`) freed
  0 B, before and after alike. Every unshared record older than 48 h had a newer child, and BuildKit removes a record
  only after its children are gone. The helper now reads the records (`docker system df -v`, the BuildCache list)
  and counts a record only when all of these hold:
  - it is unshared;
  - it is not in use;
  - it was last used 48 h or more ago;
  - every record built on it is counted too.

  An unreadable time, or unreadable output, counts nothing. On this host's cache at 18:5xZ the figure is 0 B,
  matching the desk's measured prune. The same figure feeds the `docker-disk` rule's `build_cache_gb`, which before
  could prune every 6 h and free nothing. The card reads "Can free up to 4.2 GB", since a figure measured before the
  press is an upper bound. After a press, "freed about …" counts the prune's own "Total:" line, never the estimate
  (#538 review: a prune that freed 0 B was reported as 1.7 GB freed).


## Day 37 B: the storage row names each full drive

The lead's follow-up to B above (on #540). Production's row said the downloads drive was getting full, but a person
couldn't tell what to do about it, and when the system disk was also tight only one drive was named. Now:

- **Each drive gets its own number.** The films drive (the `downloads` volume) and the other one over its line (an
  app drive, or "the system disk": Docker's disk from the helper's reading) are each named with their own free
  space. "Almost full" (under `MIN_FREE_BYTES`) wins over "getting full" on each side.
- **Both are named when both trip.** Same level: "The downloads drive (95 GB free) and the disk with Clearstream’s
  database (20 GB free) are both getting full." Different levels: "The downloads drive is almost full (3.0 GB free),
  and the system disk is getting full (20 GB free)."
- **The films drive alone gets calm advice and no button:** "The downloads drive is getting full: 95 GB free. Remove
  films you’re done with, or add a drive." Clean up frees only Docker's disk, and the row never offers to delete
  library content: which films go is the person's choice.
- **A button says what it frees.** When both are over their line and Docker's disk is tight, the button stays and the
  row adds "Clean up frees space on the system disk only." (or "Free up space …" for the build-cache prune).
- **"Clean up can’t work out what it would free right now."** no longer trails a films-drive-only row, where the
  button couldn't help (#540 review nit). It still shows while Docker's disk is tight and on the "ok" row (day 31 S2).
- The "ok" row is unchanged: "… free for films", with its "Can free up to …" fix.

Tests: `tests/test_d37_storage_row_words.py` (the exact words: films only, system only, both, no helper, never
"delete"), the updated B cases in `tests/test_d37_storage_row_build_cache.py` and
`tests/test_d37_cleanup_rollbacks_storage.py`, and `tests/d37_storage_row.cjs`: the same three rows rendered in
Settings → Health at a 390 px phone width, each fitting without a sideways scroll, a button only where it helps,
and no console error. The browser test runs on the desk's desktop only:
`LANG=en_US.UTF-8 TZ=UTC node --test tests/d37_storage_row.cjs`.

**Round 2 (the desk's #552 review, 4627d06d, `docs/days/day37-552-review.md`):**
- **Major: one disk is named once.** On the usual OSS install, downloads, data and config share one disk, and Docker
  uses it too. The row named that disk twice, with the same number, and said "Clean up frees space on the system disk
  only", which was false there. Now an app drive on the films drive's own disk (`VolumeUsage.device`, its st_dev) is
  not named a second time. Docker's disk counts as the films disk only when the helper's device number for it matches
  (round 3; round 2 matched by size, see below). In that case the row names the films drive once, keeps the Clean up
  button (it does free that disk), and drops "system disk only". The same holds without the helper.
- **Minor 1: library drives are films drives.** `media1..N` (the films library, `app/routers/system.py`) are treated
  like `downloads`: named "A films library drive" (round 3: "Films library drive N"), given the films advice, and never offered a button that can't free
  them.
- **Minor 2: the render test fails on console.error too.** `d37_storage_row.cjs` installs its own `console.error`
  wrapper before the page's scripts run (`Page.addScriptToEvaluateOnNewDocument`) and asserts there are no page or
  console errors. It also has a self-check that a `console.error` is caught, and adds the one-disk and library-drive
  rows. The shared `tests/sheet_browser.js` is unchanged here: the lead has the flake team fix its `errors()` once,
  in its own PR, and the local wrapper can go once that lands.
- **Nit 1:** "Clean up can't work out …" now comes before the films advice, never after it.
- Nit 2 (the "system disk" named only in the button note) is gone with the Major. Nit 3 (`ruff format`) is not taken:
  CI enforces `ruff check`, and the file keeps the codebase's line style.

Tests added to `tests/test_d37_storage_row_words.py`: one disk getting full and almost full, with the helper and
without it; Docker's disk matched by its size; a library drive alone and with the system disk; two films drives;
"can't work out" before the advice.

**Round 3 (the desk's #552 r2 review; the lead calls it a safety problem):** round 2 treated Docker's disk as the
films disk when their sizes were within 1 %. Two separate disks of one size, such as a 1 TB system SSD and a 1 TB USB
downloads drive, were then merged: the row dropped "Clean up frees space on the system disk only" next to a Clean up
button that can't free the downloads drive.
- Now the helper reports Docker's disk as a device number: `"device"` in its disk reading, the st_dev of the path it
  measured (`/var/lib/docker`, else `/`). The app compares that with the films drive's `VolumeUsage.device`.
- A device that isn't known means two disks, which keeps "system disk only": an older helper, a films drive without
  one, or a value that isn't a number. On btrfs, subvolumes have their own st_dev, so a one-disk btrfs install also
  reads as two disks: wordier, never wrong about what Clean up frees.
- The app reads films folders through bind mounts, and a bind mount's st_dev is the host disk's, so the two numbers
  are comparable.
- Tests, in `test_d37_storage_row_words.py`:
  - `test_r3_two_disks_of_one_size_are_two_disks` fails before: the 1 % rule dropped the sentence;
  - a matching device names the disk once;
  - an unknown device on either side is two disks;
  - a device that isn't a number counts as unknown;
  - the helper reports st_dev of the path it measured;
  - `test_r3_24_drives_of_one_size_name_the_full_one`: the owner's question about a 200+ TB server behind a SAS HBA,
    where 12-24 identical drives are normal. 24 volumes of 20 TB, each on its own device, one of them full: the row
    names that drive.
- **Library drives by number.** "A films library drive" can't say which of 23 drives is full, so a library drive is
  now named "Films library drive N" (media1..N, the order the settings list them in).
- Not taken from the optional nits: naming both films drives when both are full (this row names one by design, from
  day 37 B), and a docs line about data_dir left on overlay (left for the follow-up).

## Day 37 (b): qBittorrent's watchdog in the helper (the lead's approval)

Where `helper.env` turns the VPN fixes on (`CLEARSTREAM_HELPER_VPN_FIXES=1`; a stranger's install that opts in, the
Jetson), the helper's minute watchdog runs `deployment/qbit-watchdog`'s rules itself: the same caps, its own event
log and phone alerts, the Health page's events and the activity log ("restarted downloads"). Production has the VPN
fixes off: its helper marks nothing and its timer runs unchanged. Tests: `tests/test_d37_qbit_watchdog_helper.py`
(32; run them in the py3.12 container).

**The three rules** (`rules.json`, action `restart-stuck-downloads`: `docker restart --time 20 clearstream-qbittorrent`,
never Gluetun or Bitmagnet):

| Rule | When | Checks | Cool-down | Requires |
|---|---|---|---|---|
| `downloads-no-network` | 0 DHT nodes and not connected, qBittorrent up 30 min | 3 (2 min) | 30 min | Gluetun healthy, qBittorrent's egress |
| `downloads-new-tunnel` | the VPN made a new tunnel ≥ 60 s ago, after qBittorrent started; no network; up 5 min | 1 | 5 min | Gluetun healthy, qBittorrent's egress |
| `downloads-orphaned` | qBittorrent started before the Gluetun that runs now; no network (or unknown); up 5 min | 1 | 5 min | Gluetun healthy |

All three need `only_if: vpn_fixes_on, qbit_timer_retired`; `rule_errors` refuses a rule with this action without
them, without `vpn_healthy` and `qbit_egress` (only the orphaned case may drop the egress check: nothing can answer
from a gone namespace), or without `qbit_up_s >= 300`. At most one restart a run, whichever rule asks first, and 6 a
day across the three (`ACTION_PER_DAY`, the timer's `DAY_CAP`). The socket can't run it: it is not in `ACTIONS`.

**The signals.**
- **qBittorrent's network** (`qbit_no_network`): the app writes `qbit-network.json` beside its database once a minute
  (0600; `{version, at, dht, conn}` from its own qBittorrent client, nothing else), and the helper reads it, fresh
  for 150 s. **A deviation from the approval:** the lead asked for `dht` and `conn` on the app's `/health/parts`. No
  such route exists, and an HTTP route can't tell the helper from any signed-in browser; the file is the same
  pattern as `health-notes.json`, and the helper still never holds qBittorrent's password.
- **New tunnel** (`vpn_tunnel_new_s`): the `vpn-storm` signal's last change (`/proc`, no exec), counted only when it
  came after qBittorrent started, so once per tunnel.
- **Orphaned** (`qbit_orphaned`): both containers' start times from the `docker inspect` the helper already runs.
- **The guard** (`qbit_egress`, the timer's signal 3): `docker exec clearstream-qbittorrent curl` to the timer's
  `EGRESS_URL`; a 2xx/3xx can only have come through the VPN (qBittorrent lives behind Gluetun's firewall). Asked
  only once a rule is otherwise ready to act. A dry run refuses every exec, so it stops at `waiting:qbit_egress`.

**One runner, both ways.** Each run with the VPN fixes on, a rule naming the action, `CLEARSTREAM_HELPER_APP_DB` set
and a fresh `qbit-network.json` (the helper can see qBittorrent's network; #541 review 3), the helper touches
`helper-owns` in the timer's state folder (`~/.local/state/clearstream/qbit-watchdog/`). Without the file it marks
nothing, so an install whose `helper.env` leaves the database empty keeps the timer. The timer's script, seeing
it under 180 s old, touches `deferred` and exits before reading anything. The helper acts only while the timer unit
is not active or `deferred` is under 180 s old. So an old timer script that doesn't know the handshake stays the only
runner (the helper waits), and a stopped helper hands back to the timer within 3 minutes.

**The handback carries no stale state** (#541 review 4). Standing aside, the timer also writes `0` to its `bad`
count, so it starts counting afresh when it takes over. The helper's restarts write the timer's `last-restart` and
append to its `restarts`, so the timer's cool-down and its 6-a-day cap count the helper's restarts too.

**After #541 r2 (the desk's follow-ups).** Health shows a helper restart once: the timer-style event built from
`last-restart` is dropped when the helper's own `restart-stuck-downloads` event is within 2 minutes of it. While
`helper-owns` is fresh, `downloads_broken` (the Restart downloads press) reads `qbit-network.json` itself, since the
timer's `bad` stays 0 while it stands aside; with no fresh file it can't tell. The helper's daily cap is the larger of
its own count and the timer's 24 h `restarts` list, which holds both runners' restarts. `last-restart` is written
through a temp file and `os.replace`.

**Reading the file** (#541 reviews 1-2). The app's container writes that folder, so the helper opens the file with
`O_NOFOLLOW | O_NONBLOCK | O_NOCTTY`, only as a regular file, and reads at most 1024 bytes: a link, a FIFO or a huge file reads
as unknown and can't hang a run that holds the state lock. Only `version: 1` is trusted. The app writes it atomically or not at all
(temp file and `os.replace`; on a full disk the old file stays and goes stale). A stale file is "can't tell", never
"wedged": no rule fires on it, and the Restart downloads press answers that it can't tell (the lead, #541).

**The replays** (docs/VPN-HEALTH.md's times, a minute apart): 11-20's 22:42 tunnel, restarted at 22:43 (the timer took
1-2 min; by hand it took 15 h); 11-21's 15:32 and 15:48 tunnels, one restart each; 11-20's 17:32/17:40 tunnels that
qBittorrent survived, none; a wedge with no new tunnel, after 3 checks; a Gluetun restart that orphaned it, at once
(no exec).

**Limits.**
- Production is unchanged until its helper turns the VPN fixes on. That is the lead's call, and the timer's
  retirement there is the desk's.
- The app must be running to write the file; with no fresh file only the orphaned rule can act.
- A `docker restart` that fails (Gluetun recreated, so qBittorrent's namespace container is gone) is logged and
  alerted as failed; the timer's "needs recreating" wording is not ported.

## Day 37: one switch (the lead's decision)

**The rule.** The VPN stack's automatic fixes are one switch, `CLEARSTREAM_HELPER_VPN_FIXES=1` in
`~/.config/clearstream/host-helper/helper.env`. It turns on these together:
- the Downloads, Fast starts and VPN restart buttons;
- Switch, together with `CLEARSTREAM_COMPOSE_FILE`;
- qBittorrent's watchdog in the helper ("Day 37 (b)", above).

There is no second, qBittorrent-only switch ("Still open" 5). One switch is simpler for a stranger, and qBittorrent
sits inside the VPN stack's network.

**The installer asks once.** On a first install (no trace of an earlier one, and not production) with a person at a
terminal, `deployment/host-helper/install.sh` asks:

> When downloads or the VPN get stuck, may Clearstream restart them for you? (recommended) [Y/n]

Enter or yes writes the line (helper.env, 0600, other lines such as the soak's `DOCKER_HOST` kept). No leaves it off.
- **An update never asks** and never changes the switch. Round 2 below says what counts as an update and as
  production. Production has the helper installed with no helper.env, so its fixes stay off.
- **Without a person at a terminal** (stdin or stdout not a terminal, or CI set), it doesn't ask either. It says the
  fixes are off and how to turn them on.
- **Later:** `install.sh --vpn-fixes=yes` or `--vpn-fixes=no` turns the switch on or off on any install.
  `--check --vpn-fixes=yes` says what it would do.

**Off, Health says so calmly.** A Downloads, Fast starts or VPN row that isn't working shows no restart button. Its
words end: "If it stays like this, restart the server computer. To let Clearstream restart it for you, run
deployment/host-helper/install.sh --vpn-fixes=yes in Clearstream’s folder on the server." (`app/hosthealth.py`
`FIX_OFF`, round 2's wording). The
row's words now wrap anywhere (`overflow-wrap:anywhere` in health.js), so the long command fits a phone.

**Tests:**
- `tests/test_d37_vpn_fixes_switch.py` runs install.sh for real in a throwaway HOME, with stand-in `id`, `systemctl`
  and `sleep`, and a pty for the terminal cases. It covers:
  - the question shows once, and Enter means yes;
  - no keeps the fixes off;
  - no terminal means no question;
  - an update never asks and keeps production unset, or keeps a switch that is on;
  - yes and no later keep other lines;
  - `--check` changes nothing;
  - an unknown option stops;
  - the written line is what the helper's `vpn_fixes_on()` reads;
  - the qBittorrent "lost the network" row's words with the fixes off.
- `tests/d37_vpn_fixes_off.cjs` renders that row at 390 px: no button, no sideways scroll, no console error. It's a
  browser gate, so it runs on the desk's desktop only.
- `tests/test_d37_host_helper_safety.py` asserts the new words.

**Round 2 (the desk's #554 review, b8eec0fd, `docs/days/day37-554-review.md`).**
- **First install, decided from every trace (FAIL 1).** It's an update, so no question, if any of these exists: the
  helper's folder (with helper.env, doors.env or keep-images.txt), the token, or any of the three units. `uninstall.sh`
  keeps some of these, so a reinstall after it is an update, and pressing Enter there can't turn the fixes on. It
  never asks where production's markers are: a container whose Compose `config_files` label is under
  `~/.config/clearstream/`, or a `before-*` image tag. There, only an explicit `--vpn-fixes` changes the switch.
  `--check` prints "would ask: …" exactly when a real run would ask.
- **Ask only a person at a terminal (2).** It asks only when stdin and stdout are both a terminal and `CI` is empty,
  so `install.sh | tee log` never hides a question in a pipe.
- **The line as systemd reads it (3).** Both removing and reporting match `^[[:space:]]*CLEARSTREAM_HELPER_VPN_FIXES[[:space:]]*=`.
  "On" is the last such line, with spaces and one pair of quotes stripped, equal to 1. helper.env keeps its mode, and a
  new one is 0600. A helper.env that is a symlink is refused (exit 1, nothing changed).
- **Wording (4).** "If it stays like this, restart the server computer. To let Clearstream restart it for you, run
  deployment/host-helper/install.sh --vpn-fixes=yes in Clearstream’s folder on the server." The command is relative to
  Clearstream's folder, and the sentence now says so.
- **Console errors (MAJOR).** The lead asked for this to be done locally: `d37_vpn_fixes_off.cjs` wraps
  `console.error` through `Page.addScriptToEvaluateOnNewDocument`, and a self-check test proves the wrapper catches
  one. `sheet_browser.js` is left for the flake team's single fix.
- **The wrap check (Minor).** It also asserts that the words take more than one line, counted from their line boxes.
- **Rollback (Minor).** OPERATIONS.md says to run `install.sh --vpn-fixes=no` first. It also now says that production
  has the helper but no helper.env, and SECURITY.md's two stale "not installed on production" lines are corrected.
- **Round 3 (the lead):**
  - A helper.env that is a link is refused before anything is copied or written, and `--check --vpn-fixes=…` refuses
    it too. Before this, a refused run left the files and units copied.
  - The tests stub `docker`, so the production check never reads a real engine.
  - The stale "no helper installed yet" lines above were rewritten.
  - Left for a follow-up: `export VAR=1` lines, and stripping a quote from one side only.
- **New tests (`test_d37_vpn_fixes_switch.py`, `test_r2_*`):**
  - each of the 8 traces counts as an update;
  - `--check` says "would ask" exactly when a real run asks;
  - both production markers (a stand-in `docker`) never ask, and `--vpn-fixes=yes` still works there;
  - a piped stdout never asks, and neither does CI;
  - four spellings of the line are reported on and removed by `no`;
  - the mode is kept;
  - a symlinked helper.env is refused.

## Day 37: Clean up fails closed (the g519a incident)

**What happened (12-09 19:02Z).** A draft test called `Host.clean_up()` with the plain fake runner and left the
helper's `SHM` and `SBX_ROOT` at their defaults (`/dev/shm`, `/dev/shm/clearstream-sbx-<uid>`). It ran on the desktop
host as the ordinary user. The fake runner lists no containers and its clock is in 2027, so every sandbox folder looked
stale and orphaned, and Clean up removed the live gate sandbox `g519a`'s data; the desk restarted the gate. The code did
exactly what it does in production; it was pointed at the real host.

**The guard** (`clean_roots_refusal`, `entry_in_clean_roots` in `deployment/host-helper/clearstream_helper.py`):
- Clean up refuses to run at all (no folders, no images, no build cache) unless `SHM` is an absolute, real directory
  (not `/`, not a link) and `SBX_ROOT` is a direct child of it. It answers "not cleaning up: ..." instead.
- Under pytest (`PYTEST_CURRENT_TEST` set), both roots must also resolve inside a pytest temp folder (a `pytest-of-`
  path component, which holds under `TMPDIR=/dev/shm` too). A test that forgets to redirect them is refused.
- Each entry is removed only when its folder's real path is exactly `SHM` or `SBX_ROOT` (one level, never through a
  link), on top of the existing device-and-inode re-check.

**Tests** (`tests/test_d37_cleanup_guard.py`, py3.12 container only): the incident itself (defaults, plain runner:
refused, nothing removed, no `docker rmi` or prune); roots of `/`, relative, empty, a link, not a child, and a real
folder outside every test folder (`/var/tmp`, made and removed by its exact path): refused with the stale entry still
there; redirected roots still clean up; the one-level, real-folder entry check. Every test stubs rmtree and unlink to
raise, so a broken guard fails the test instead of removing anything.

**The desk's hold on Clean up** lifts only after this is integrated and a production dry run lists nothing outside
the app's own marked entries.

## Day 37: Clean up removes only marked folders

The lead's rule after the g519a incident: Clean up removes only what the app's own tools made, proven by a marker,
never by a name alone; never anything with a live lock or an open handle; never anything younger than its age floor.

**The marker.** `.clearstream-cleanable`, directly inside the folder: a regular file (never a link, folder or FIFO)
of the folder's owner (`CLEAN_MARKER`, `Host._marked`). Its writers:
- `scripts/sandbox/sandbox.sh up`: each sandbox data folder, right after it is made;
- `scripts/sandbox/promises.py`: its default evidence folder `/dev/shm/clearstream-promises-<time>` only, never a
  folder given with `--out`;
- `tests/sheet_browser.js`: its browser profile (`cs-sheet-browser-*`), which lands on `/dev/shm` only under
  `TMPDIR=/dev/shm` and is removed by the test itself unless it crashed.

The marker's text names its own folder (`<st_dev>:<st_ino>`; see m2 below). Each writer makes the marker first, right after the folder and before anything else goes in (the lead), so a
half-built folder is still recognisably the tool's own. It is written beside the marker and renamed in, so it is never
half-written.

**What it looks at, exactly.** Only direct entries of `/dev/shm` whose whole name matches one of the fixed kinds
(`SHM_DIRS`: the gate's evidence folders, the test browser's profiles, …), and sandbox folders directly in
`/dev/shm/clearstream-sbx-<uid>` whose containers are all gone. Nothing in `/tmp`, no loose files, and never by a glob.
Of those, it removes only marked ones (below) that are not in use and are old enough. A paused gate sandbox between
runs has no container, so it passes the "containers gone" test. Its marker and the age floor decide, so a sandbox under
2 days old is never removed.

A folder made before this change carries no marker and Clean up never removes it: those are left for a person (or
the tool that made them) to remove. The loose `*pytest*.txt` and `*-node*.txt` files can carry no marker, so Clean up
no longer removes any file.

**In use means kept.** A folder is skipped when, at the plan and again just before removal:
- a process's working folder, open file (`/proc/*/fd`) or mapped file (`/proc/*/maps`) is in it (the user's own
  processes; the helper reads what it can);
- a lock (flock, POSIX or OFD, from `/proc/locks`) is held on the folder or anything in it. If `/proc/locks` can't be
  read, no folder goes;
- the newest file in it is under 2 days old (`STALE_DAYS`).

**The desk's #545 review Minors, folded in:**
1. The entry check now requires the entry's folder path to be its real path (no link anywhere in it). Removal opens
   the root with `O_DIRECTORY|O_NOFOLLOW`, checks it is the same folder (device and inode) as at the start of the
   pass, checks the entry's device and inode in it, and removes through open folders only (`remove_folder_at`; a link
   inside is unlinked, never followed). The host runs Python 3.10, where `shutil.rmtree` has no `dir_fd`.
2. "Under test" also means `pytest` is loaded (collection, a clean-env subprocess, an ad-hoc script).
3. Under test, Clean up refuses a real Docker runner ("a test gave it the real Docker"), so a test that redirects the
   folders but forgets the fake runner never runs `docker rmi` or prune.
4. While the helper owns the qBittorrent job, a network reading without a DHT count or status is "can't tell"
   (`_qbit_no_network`), never "fine".

Not taken: the warm/cold split of Health's status wait stays as integrated (desk nit: one 6 s cap would also do). With
`pytest --basetemp` outside a `pytest-of-` folder, Clean up refuses (fails closed), so such a run fails loudly
instead of cleaning anything.

**The production check before the hold lifts.** A read-only listing of what Clean up would remove now, with Docker's
reads only and nothing saved in the helper's state (the desk runs it on production):

```bash
python3 -I ~/.config/clearstream/host-helper/clearstream_helper.py clean-up-plan
```

It prints `folders` (each with its exact path, bytes and `marked`, Clean up's own marker check), `images` (tags and
bytes), `build_cache: true` (a real press also runs `docker builder prune --filter until=48h`) and `refused_commands`
(empty: it asked for reads only), and `left_alone`: every entry of those kinds by name that it never removes, each with
why ("not marked", "a link", "not a folder", "another user's"; a sandbox folder is listed whether or not its containers
run). A press logs the same list to the helper's journal (`clean-up left alone (not marked): <path>`), and its words
end with "N left alone (not Clean up's)". Its "N old test folders" counts the folders actually removed, not the plan.
Its stdout is the JSON only: the "connector actions" log line is not printed for
this command. Every listed folder must be `marked: true`.

**The production hold.** The desk's "don't press Clean up" hold lifts only when both hold: this PR is integrated, and
a production `clean-up-plan` lists only `marked: true` folders.

**Old unmarked folders: no tidying by hand yet (the lead).** After this lands, the desk lists each `left_alone` path
with its owner, its age, and whether a container or a process uses it, and sends the list to the lead. The lead
decides path by path, and removal is by that exact path only, never a glob.

**The desk's marker review (8c615f2d, `docs/days/day37-cleanup-marker-review.md`), fixed:**
- **M1, never across a mount.** A bind or FUSE mount inside a marked folder was walked into and a file deleted
  through it. Now `_walk` keeps the folder when any entry is on another device than the folder, and `remove_folder_at`
  stops with `EXDEV` at an entry or opened folder on another device. That alone missed a bind mount of a folder from
  the **same** filesystem (same `st_dev`; the desk's #547 review M1), so round 3 also reads the mount table
  (`/proc/self/mountinfo`): a folder with a mount point at it or anywhere under it is never planned or removed, the
  table is read again for each folder just before it goes, and an unreadable table means no folder goes.
- **m1, the opened folder itself is checked.** The device/inode check used `lstat`, and a folder swapped in between it
  and the open was removed. Now `remove_folder_at(..., expect=(dev, ino))` compares the folder it opened (`fstat`)
  and reads its marker through that open folder (`dir_fd`); either failing removes nothing.
- **m2, a copied or hard-linked marker doesn't count** (the lead: yes to dev:ino contents, no creator or time). The
  marker's text is its own folder's device and inode, `<st_dev>:<st_ino>` in decimal (`marker_text`). All three writers
  write it beside the marker and rename it in, so it appears whole. A copy (`cp -a`, `rsync -a`) names the folder it
  came from. The marker must also have one name (`st_nlink == 1`, so `cp -al` fails) and sit on the folder's device.
  It is read through the open folder, never past a link, and a FIFO never blocks the read.
- **m3, an unreadable folder anywhere keeps the whole folder.** `os.walk` skipped it silently, and removal then
  stopped half-way.
- **m4, depth cap.** `MAX_DEPTH` = 64 levels: a deeper folder is never planned, and removal is iterative (no
  RecursionError, one open folder per level up to the cap) and stops with `ELOOP` past it.
- **m5, what the busy check can't see.** `_busy_paths` reads only `/proc` entries the helper can read: the helper
  user's own processes. A process of another user (root, or one inside a container with its own user) holding a file
  in a folder doesn't keep it. Clean up's kinds are made by the helper user's own tools, and the lock check
  (`/proc/locks`, which lists every user's locks) still applies.
- Not taken: a `Runner` subclass whose `run` calls `super().run` gets past the under-test guard (test-only; the guard
  is a backstop behind the redirected folders).

**Tests** (`tests/test_d37_cleanup_marker.py`, py3.12 container only): an unmarked look-alike (gate, browser,
sandbox `g519a`) is kept; a marked folder is removed; a marked folder with a live flock or POSIX lock is kept (busy
paths switched off, so only the lock keeps it); with an open handle (the real `/proc` read) it is kept; the age floor;
a link, folder or FIFO marker doesn't count; loose files are never removed; unreadable locks remove nothing; the
locks list parser skips waiters; the creators write the marker; a root swapped for a link after the plan removes
nothing, with the path check on and bypassed; a link inside a removed folder is never followed; the real-Docker
refusal; pytest detection without its env variable; `clean-up-plan` lists only marked folders and runs reads only.
Fail-before: on #545's helper the look-alike, lock, handle, marker-kind, loose-file, swap, real-Docker and locks
tests fail. The existing Clean up tests now make marked folders (`_made(..., marked=True)` by default).

## Day 37: Health's cold status wait

The desk's 6 cold samples of the helper's status call on production (12-09, 10 minutes apart, nothing else calling):
0.555, 3.322, 0.748, 0.713, 0.636, 0.695 s; the 3.3 s came during a browser gate plus a deploy at load above 8. The
app now waits `STATUS_WAIT_COLD` = 6 s when it has had no answer within the helper's 5 s reuse window (the helper will
measure afresh) and keeps 4 s for a warm call (`app/routers/hosthealth.py` `_snapshot`;
`tests/test_d37_health_cold_wait.py`).

## Day 37: status answers at once

The desk installed the helper on production at 20:33Z (95ee4321). The first app→helper status call after the restart
took 13.0 s and the next 0.03 s, so Health read "can't reach" after every helper restart. A plain status measured
everything itself whenever its kept figures had expired, so one call every 10 minutes paid the same wait. Timed part by
part (this desktop, under load): the containers, tunnel, tailscale, `/proc` and `/dev/shm` reads took 0.01-0.1 s each.
`disk()` took 12.6 s, all of it the build cache's `docker system df -v`. Clean up's dry run took 20.3 s, its image list.

Now a plain status (`snapshot()`, not fresh) never waits on those two:
- it measures the cheap parts live (containers, tunnel, tailscale, Docker's free space by statvfs);
- the build cache and the dry run come from `disk.json` and `cleanup.json` at any age;
- when one is past its TTL or missing, one background thread (`refresh_slow_later`, "slow-readings", one at a time)
  measures it again and saves it, and the next status reads it.

Right after a first install, with nothing saved yet, status says build cache `None` and `cleanup: {"measuring": true}`
(#547 round 3; before, 0 and `None`, which read as "nothing to clear" and "Clean up can't work out…"). The storage row
then offers no Clean up button and, while Docker's disk is tight, adds "Clean up is still working out what it can
free." "Check again" (`recheck`, fresh) still measures everything on the call, as before, and never reuses a plain
status's quick reading. The watchdog's own disk rule, a separate process,
still measures when its kept reading has expired.

In `tests/test_d37_status_answers_at_once.py`, the first status after startup must answer in under 0.75 s.
An event holds the background readings until the test checks that response. The test then releases the worker,
waits for it to finish and checks the figures on the next status. When readings expire, status returns the
last saved figures and refreshes them in the background. Only one refresh runs at a time.
"Check again" still measures. `test_status_measures…` in `tests/test_d30_host_helper.py` now reads the build cache on
the second status.

## Day 37: Clean up round 3 (the desk's #547 review, 41fab3ce)

The desk's review is `docs/days/day37-547-review.md`. Production's "don't press Clean up" hold stays until this is
integrated and a production `clean-up-plan` lists only `marked: true` folders.

- **M1, a bind mount from the same filesystem** (see "The desk's marker review" above). `mount_points()` reads field 5
  of `/proc/self/mountinfo` and decodes the kernel's octal escapes (`\040` for a space). `_stale_entry` refuses a folder
  whose real path is a mount point or contains one. `_stale_plan` reads the table once; `clean_up` reads it again for
  each folder. If the table can't be read, nothing goes (as with `/proc/locks`).
- **The lead's addition: the walk checks too.** `remove_folder_at` reads the top folder's mount id (`mnt_id:` in
  `/proc/self/fdinfo/<fd>`) and refuses any folder it opens on another mount id. That catches a same-filesystem bind
  mount made after the table was read. It also reads the table once at its start and refuses when the folder, or any
  entry in it (a bind-mounted file included), is a mount point. An unreadable mount id or table removes nothing.
- **Where the real-mount tests run.** The two kernel bind-mount tests (`test_m1_a_real_bind_mount_inside_is_kept` and
  `test_r3_lead_a_real_bind_mount_made_after_the_table_read_stops_the_removal`) bind a folder from the same filesystem.
  Mounting needs `CAP_SYS_ADMIN`, and Docker drops that capability even for root. So in CI's container, which runs as
  root without it, they **skip** ("mounts aren't allowed here"). They do run in the py3.12 container started with
  `docker run --cap-add SYS_ADMIN --security-opt apparmor=unconfined …` (how this round ran them). Unprivileged tests
  that fake the table and the mount id cover the same paths everywhere.
- **Minor 1, "Check again" reused a status's quick reading.** The kept snapshot records whether it was quick; a recheck
  reuses only a full one.
- **Minor 2, saved readings could be mislabelled or stale:**
  - with nothing measured yet, the build cache is `None` (not 0) and `cleanup` is `{"measuring": true}` (not `None`,
    which means its dry run failed); the Health row's words are above;
  - a failed background dry run is saved (`cleanup.json` `{"failed": <time>}`), so the next status says "Clean up can't
    work out what it would free right now" instead of serving the last good figure forever;
  - a quick status serves a kept figure only while it is under `CLEANUP_STALE` (3 × `CLEANUP_TTL`, 30 minutes) old,
    and "measuring" after that;
  - a generation counter: a Clean up press or a prune bumps it (`_forget`), and a background reading begun before
    that is not saved (it would advertise bytes already freed);
  - the background thread is recorded only once it has started, so a failed start never blocks the next one.
  - each saved reading carries its time: `cleanup.at` (as before) and now `disk.build_cache_at`; after a press or a
    prune both are dropped, the next status says "measuring" and measures them again behind.
- **Nit 1, the plan's stdout is JSON only.** Log lines during `clean-up-plan` go to stderr (an import-time one
  too), and an error prints `{"error": "<type>"}` on stdout (the traceback on stderr) with exit code 1.
- **Nit 2, the marker goes last.** `remove_folder_at` removes the marker just before the folder itself, so a removal
  that stops part-way leaves a folder that still reads as Clean up's own.

Tests (py3.12 container only): in `tests/test_d37_cleanup_marker.py` the mount-table parse with escapes; a mount from
the same filesystem inside, at, or deep inside a marked folder keeps it while a sibling whose name starts the same
goes; an unreadable table removes nothing; a mount made after the plan is seen before the removal; a removal stopped
part-way keeps the marker; a folder on another mount id, a file that is a mount point, and an unreadable mount id or
table each stop the removal; a real bind mount with the table blinded is stopped by the mount id; the plan's stdout JSON with a log line and on an error; an import-time log line goes to
stderr. In `tests/test_d37_status_answers_at_once.py`: "Check again" right after a status measures; a failing
background dry run is said, not served as an old figure; a figure past `CLEANUP_STALE` is "measuring"; a background
reading from before a prune is not saved; a thread that never started doesn't block the next; after a press the
readings are measured again and carry their time; the Health row's "still working out" words.

## Day 38: resting downloads (P0, 2026-12-09)

**What the owner hit.** Auto-play went to the next episode of a TV show. Its card sat at 0%, and Play's wait said "This
download is paused", with no reason and no button.

**Mechanism.** qBittorrent's share limits are ratio 0 with action Stop: no seeding, by design, and left alone. A season
pack cut down to one episode stops (`stoppedUP`) as soon as that episode finishes. Ready-ahead's or Follow's later
selection of the next episode only sets file priorities. That turns the pack into `stoppedDL` and nothing starts it. A
joined Play only put the copy first. On production at 12-09 ~01:00Z, eight downloads were `stoppedDL`: six ready-ahead
openings that Clearstream primed and paused on purpose, and two Follow packs (6cb8bcb7…, 29c1091f…) stopped this way.
The 00:56Z deploy stopped nothing. Every one of those stops came from qBittorrent's share-limit Stop.

**The heal (app/watch.py, "day 38 P0" section).**
- `resting(raw, files)` decides whether a download is resting:
  - it is stopped (`PAUSED_STATES`);
  - some wanted file is finished;
  - every unfinished wanted file is "not begun": its downloaded bytes are at most `REST_BEGUN` (2%) of it, or
    `REST_PIECES` (2) pieces, whichever is more. A file shares a piece with each neighbour, so a finished neighbour
    gives it up to one piece at each end. Production's dry run (below) found a Follow pack with 16 MiB pieces whose
    next episode held 0.7 of a piece, which is 2.1% of 541 MiB, so the flat 2% of round 1 missed it (lead-approved
    round 2). The piece size comes from the files' `piece_range` and sizes. Without `piece_range`, the flat 2% alone.

  The lead's brief said "completion_on > 0", but qBittorrent resets `completion_on` once the download is unfinished
  again, so the rule reads the files instead (lead-approved deviation). A download stopped part-way through a wanted
  file (past 2%) is not resting: with no ask behind it, the sweep can't tell it from a pause made outside
  Clearstream. The selection and Play are asks, so they start it (below).
- `held_by_clearstream` lists what Clearstream stopped on purpose. Nothing starts these:
  - the disk guard's holds (`disk`);
  - a race's reserve copies, live or in the race journal (`race`);
  - a pack lacking the asked episode (`no-episode`);
  - a ready-ahead opening, fetching or primed (`ahead`);
  - Play's kept copy (`kept`, `kept_held`): the latest audit row naming it is "kept-download" (Back kept it), and
    nobody asked for it again since. A new Play press or Downloads' resume is that ask: `_restart_claimed` stores the
    time in the settings key `downloads.kept_asked` (`note_asked_again`), and the keep ends;
  - a person's pause in Downloads (`person`). This is now remembered in the settings key `downloads.person_paused`:
    the pause endpoint adds the hash, and every resume (`torrents._restart_claimed`) removes it. The sweep forgets
    the pause of a download that is gone only after `PAUSE_GONE_ROUNDS` (3) real listings in a row lack it. An empty
    listing is qBittorrent away or reloading: that round prunes nothing and starts nothing (review M1).

  Play's own wait (`play=True`) ignores `person` and `ahead`: Play is an ask to watch now, as its `/resume` always
  was. It never ignores `kept`.

  A member's hold pauses nothing (`torrents._hide`), so it needs no entry.
- **The selection.** `_select_pack_files` starts a stopped pack right after it turns on or raises a file
  (`start_resting`, reason "selection"): resting, or stopped part-way, because the selection is an ask for that file.
  It doesn't start one that is held, or one the disk guard says has too little disk.
- **The reconcile sweep.** `sweep_resting` runs in `keep_sweeper` once at start-up and then every round, skipped while
  the download client is away. It starts every resting download that nothing holds. So the first round after a deploy
  heals what earlier releases left stopped. Each start is logged once per hash: "started a resting download again",
  with its reason. It runs only where `qbit_automation` is on (never on beta).
  - At most `SWEEP_TRIES` (3) sweep starts of one download per hour, then one warning: something outside Clearstream
    (qBittorrent's own page) that keeps stopping it wins, instead of the two fighting every round (review m1).
  - A qBittorrent error while reading a pack's files ends that round (the next round tries again), and a sweep that
    fails on a client error logs one warning line, not a traceback (review m3, m4).
- **Play.** Play's wait (`availability(plan=true)`) wakes the person's own asked copy (added or joined) when it is
  stopped and not done: `wake_for_play` calls `torrents.restart` in the background, at most every `WAKE_GAP` (10 s) per
  download. That is the same path as `/resume`, so PT-1 holds: a member who resumes a download they joined still gets
  no pause or removal rights over it. If the disk guard holds the copy, or the disk is low, the row carries
  `wait.held = "disk"` and nothing is started.
  - **A joiner's Play starts a download another member paused** (lead-accepted, round 2). It matches the `/resume`
    rights a joiner already has, and Play is an explicit ask to watch now. A joiner still can't pause or remove it.
  - **Back's keep wins over the wait it left** (review B1). A Play wait poll still in flight when the person pressed
    Back never starts the kept copy and never undoes Back's release: the wake skips a released copy, and
    `note_play_stages` doesn't force or un-release a released entry whose copy is paused. A new Play press is a fresh
    ask: its `/resume` starts the copy and ends the keep (`note_asked_again`), and its own wait then wakes it as usual.

**Tests.** `tests/test_d38_resting_downloads.py` (10), two Back tests in `tests/test_d27_getplay_speed.py` (next to
`test_a_copy_play_kept_paused_is_never_restarted_by_its_force_start`, which stays on Play's `plan=true` poll and now
also asserts no start), and `tests/d38_resting_wait.cjs` (real Chrome, 2). Round 2 (review of #574): the empty and
partial listings keep a pause, the hourly cap, the big-piece rule, Back then a `plan=true` poll (stays stopped and
released), Back then a new press (starts, keep ended). Fail-before on 52e9151: all of these fail (the empty listing
resumed the paused pack, the sweep restarted it every round, the 2.1% episode was "begun", the poll restarted the
kept copy). The edge of the files rule: a stopped pack whose wanted episode is at 30% is left by the sweep, and choosing another episode starts
it. Play on a copy stopped at 30% starts it too (the joined test). Fail-before of that edge on PR1's first head
(52e9151): the selection left it `stoppedDL`. Fail-before on the base (559b741f), all 8 others fail for the right
reasons:
- the sweep never starts the resting pack;
- the next-episode selection leaves the pack `stoppedUP`;
- Play's wait never starts a joined stopped copy;
- the disk hold isn't reported (`held` is None);
- two unit tests of the new helpers fail on missing functions;
- the Chrome wait reads "Resuming the download…" (then "This download is paused") for both cases.

**Dry run before deploy (review M2, 12-09 ~03:00Z, read-only).** The first sweep's choice, computed on production
with a read-only qBittorrent client and a read-only database (holds: person pauses, ahead rows, keeps, race journal;
93 GB free). 138 listed, 6 stopped and unfinished:
- it would start the two Follow packs 29c1091f… (next episode at 0.5%) and 6cb8bcb7… (2.1%, the shared big piece);
- it leaves the four stopped part-way: 2b087c45… (73%), 453a580f… (24%, one file), 8c9d233e… (54%), e3c91bfc… (23%).

The first run, an hour earlier, also found 08ad112d…: a TV season pack whose next episode ready-ahead had just
selected, stopped at 1.3% (its shared piece), with a joined Play waiting on it. That is this P0, live. The lead
resumed it by hand (one API resume, ~02:50Z); it finished that episode and stopped again (`stoppedUP`, done).

**After deploy (read-only check).** List the torrents in qBittorrent read-only. Pass: the two Follow packs 6cb8bcb7…
and 29c1091f… have left `stoppedDL` (`downloading`, `stalledDL` or done), the app log has one "started a resting
download again" line each with reason "qBittorrent stopped it…", and the six primed ready-ahead openings are still
stopped. If a primed opening was started, its ready_ahead row was not `fetching`/`primed`, which is a bug in
`held_by_clearstream`.

**Known limits.**
- A download stopped part-way through a wanted file (past 2% and past its two shared pieces) is never started by
  the sweep, because it may be a pause from outside Clearstream. A selection or Play starts it.
- The first sweep after the deploy can't tell a resting pack from one a person paused in Downloads before this
  release (review M2, accepted): those pauses weren't recorded. The dry run above lists exactly what it starts.
- The `no-episode` hold (a pack Clearstream paused because it lacks the asked episode) is kept in memory only, so a
  restart forgets it (review m2). If such a pack is also resting, the sweep may start it: that fetches only the files
  its selection already wants, and the next ask that finds the episode missing pauses it again.
- A person's pause from before this release was not recorded. Such a download could only be resting if it was also
  past its finished files, and that pause would have shown as stopped mid-file anyway.

### Day-38 follow-ups (the desk's #574 review and the lead's M3, shipped in the binge-ahead PR)

Code: `app/watch.py`, `app/routers/playback.py`. Tests: `tests/test_d38_keep_followups.py`,
`tests/test_d38_binge_ahead.py` (m-c). All three keep tests fail on the base `a1d10231` for the right reasons.
- **M3 / F1 (lead, FINAL): a keep from Back holds until the person plays that title again.** `note_played_again`
  runs after each committed save (`routers/playback.save`): a save by the keeper in a file of the download they kept
  (the file sits under the keep's `target`, the download's name), observed `KEEP_GRACE` (30 s) or more after the
  keep, ends it (`note_asked_again`). Then ready-ahead's next-episode selection in that pack, and Play's wait, may
  start it again. Back's own last save, at the keep, and other accounts' saves don't count. The audit lookup is
  bounded to `KEPT_LOOKBACK` (30 days).
- **m-a: Back racing a queued wake.** `_play_wake` checks again before it starts anything: a copy Back released
  (`released`) or kept (`kept_held`) since the wait's poll is left alone.
- **m-b: a Play wait meeting a copy kept earlier said nothing.** A poll `KEEP_GRACE` after the keep is a new press's
  wait: the availability loop wakes the copy with `again=True`, which ends the keep as the press's /resume does. A
  poll inside the grace is still Back's own and leaves it.
- **m-c: `REST_PIECES` too generous on small files.** The shared-piece allowance counts only when a neighbouring file
  has finished, and at most `REST_SHARE` (10%) of the file (`_not_begun`): a 40 MiB file next to 16 MiB pieces at 70%
  is begun.
- **Nits.** `_forget_gone_pauses` runs in a thread (its settings write was on the event loop); `_kept_asked` is read
  and changed under `_KEPT_LOCK` (resumes and saves touch it from worker threads).

**Known limits.** A save that matches a keep only through a renamed folder (the keep's `target` no longer in the
file's path) doesn't end the keep; a new press does.

#### Round 2 (the desk's #581 r1 review)
- *A keep ends only at its own download's files.* `note_played_again` matched the keep's `target` (the download's
  name) as any folder in the saved file's path, so a pack named like a generic "Season 1" ended its keep at a save in
  another show's "Season 1". Now the file must be the download itself or sit under it at the top of the downloads
  folder (`media.root_index` 0 and `rel_path == target` or `target/…`, as `file_stream` maps a download's files).
  Test: `tests/test_d38_keep_followups.py::test_a_save_in_another_shows_folder_of_the_same_name_leaves_the_keep`
  (fails on `8df99933`).
- *Most saves pay nothing.* The audit lookup (indexed by action and time; only keeps older than `KEEP_GRACE`) runs
  first, and a save that meets no keep returns before reading the media row (review minor 7).
- *The asked-again snapshot is written inside `_KEPT_LOCK`*, so two threads cannot write their snapshots out of order
  (review minor 9).
