# The first-run guide: how it works (developers)

Moved here from docs/SETUP.md on day 32, which is now the install steps for a stranger. The code comments that say
"docs/SETUP.md, \"The first-run setup\"" mean this page.

The owner (2026-12-04): "self sufficient and idiot proof now and more beautiful so open source becomes more viable".
A stranger goes from `docker compose up` to watching without a terminal or an administrator.

## What a new install does

1. **The account.** The set-up page asks for the bootstrap token and a password. It now says where the token is (the
   file `bootstrap-token` in `volumes/config/clearstream`, next to `docker-compose.yml`; any file manager opens it) and
   why it's asked (it proves the server is yours: whoever reaches the page first can't claim it).
2. **The guide.** The bootstrap set-up turns on `firstrun_pending` (the `settings` table), and every identity answer
   then says `firstrun: true` to that administrator (`auth._choices_of`). The web app opens the guide from its own file
   (`app/static/firstrun.js`, about 2 KB, loaded only then; its hook in app.js costs 123 B). Six pages, every word the
   server's (`GET /api/firstrun`, `app/routers/firstrun.py`); seven since day 32:
   - **Welcome:** the language films, shows and subtitles start in (the account's, `PUT /api/auth/language`).
   - **Your library folders:** each folder in `CLEARSTREAM_MEDIA_DIRS` (and the downloads folder) **as the library
     scan last saw it** (`app/indexer.py`, the P0 library guard, #388), read only: missing, disconnected or empty with
     its titles and everyone's places kept (`unavailable`), files held after a big loss (`held`), ready with its file
     count, still being read, or nothing found yet; with the scan's own note (`MediaIndexer.note`) when there is one.
     A new install's empty downloads folder is said as fine. **The guide changes no folder** (the review of #394,
     below).
   - **Where films come from** (day 32, [SOURCES.md](SOURCES.md)): what a source is, every source with its state,
     one click to keep or turn off the public-domain source, and forms to add an indexer (with **Test**) or a magnet
     list. Since 2026-12-07 the indexer form reads "Add your own indexer (Rackett, Jackett, Prowlarr)" and opens with
     one line recommending Rackett, with a **Set up Rackett** link
     ([SOURCES.md "Rackett"](SOURCES.md#rackett-the-recommended-indexer)); it still takes any Torznab feed.
   - **Downloads and VPN:** "Without a VPN you can play your own files; downloads need one" (day 32: it said "A VPN is
     optional"); whether qBittorrent answers, and the VPN card's reading (app/access.py, as the Health
     page has it). The VPN is set up on its card in Settings → Connectors (bring your own); never a command.
   - **Watching away from home:** the Tailscale and Cloudflare Tunnel cards' readings, a way to their cards, or
     **Only at home**.
   - **Optional extras:** each key (TMDB, Fanart.tv, MediUX, OpenSubtitles) with what it adds and what goes without
     it; added in Connectors, all skippable.
   - **Everything's ready** (day 32: **Almost ready** while downloads are off or there is no source): every reading again, as it is now (a health check), and **Find something to watch**,
     which ends the guide on Search with the cursor in its box.
3. **Leaving it.** Next and Back move through it; **Skip setup** and the last button end it (`POST /api/firstrun/done`);
   closing it (× or Esc), or following a link to Connectors, leaves it for the next start (resumable).
4. **Again.** An administrator can open it again from Settings → About → **Run setup again**
   (`POST /api/firstrun/again`).

**Never on an existing install:** an install that had its administrator before (production) never had the setting, so
`firstrun` is false and the guide's file is never asked for. A member never gets it, nor reads `/api/firstrun` (403).

## The review of #394 (2026-12-04): no marker from the guide

The first version offered **Mark as my library**, writing `.clearstream-library` at a healthy folder's top. In the
library guard (#388) that file means the opposite of what the guide assumed: while it is there, the folder's
large-removal hold is **off**, so a later "the drive is there but 30 of 40 films are gone" would have emptied the
library and everyone's places at once (B1). And the guide judged "healthy" from any entry in the folder, writable,
without the scan: a late drive's bare mount point with one download in it, or a folder holding only an empty `Films/`,
read "Ready, mark it" (B2). Now the page is read only and its words are the scan's; the button and its route are gone
until the Headless team's redesign of the marker (identity only). A torrent named `.clearstream-library` in the
downloads folder (S1) goes to that redesign too. `firstrun` follows `administers()` (not a TV's session, not the LAN
port), as `admin` does (N3).

The re-check (S1, N2, folded into the merge-up after #395): after a restart the rows are the last run's, so until the
first scan a root whose drive is now bare or gone said "Ready: 12 files"; "still reading" now comes before "ready". A
missing or disconnected folder says its files are kept only when it had some ("Its 12 files and everyone's places are
kept until it's back"); one that never had any just says what to check. `tests/test_firstrun.py`: a restart on a
bare root reads "still reading", then "empty" after the scan; a folder that never had files promises nothing (both
fail on 6d76d641). On the same merge-up (after #395): the guide's last button puts the cursor in the search box
through `focusWhenSettled` (UI.md "Day 31: focus once the page has settled"; before: its own two-frame loop), and
firstrun.js is served versioned, compressed and stripped like #395's lazy pages (`app/assets.py`,
`tests/test_d31_lazy_assets.py`). `tests/d31_firstrun.cjs` checks the search box has the focus at the end (it fails
when the helper isn't passed). firstrun.js: 1,867 / 1,630 served (budget 1,910 / 1,670); app.js +111 on the default.

## Checked

- `tests/test_firstrun.py`: a new install opens it until done, again on request; an existing install, a member and a
  TV's session never; the folders as the scan saw them: 12 files ready, a bare folder with only an empty folder in it
  "nothing found" (before: ready), a late drive's mount point with one stray download "held" (before: "Ready, mark
  it"), a bare mount point "kept until it's back", a missing folder; no marker route and nothing written; an empty new
  downloads folder reads as fine. The scan, bare-mount and TV tests fail on 08c7ab49 for those reasons.
- `tests/d31_firstrun.cjs` (headless Chrome, laptop and phone): the guide from the session, its focus on its heading,
  within the screen; the language saved, the folders read only (no button changes one), the last page reading
  everything again, Search at the end;
  Skip ends it, Esc leaves it; a member and an existing install never download it.
- **Hands-on, a stranger's fresh install** (2026-12-04): the branch's image with empty config, data and downloads, a
  films folder with one file and an empty shows folder, no qBittorrent; set up from the bootstrap token and walked page
  by page in Chromium and WebKit at 1280x800 and 390x844 (screenshots kept locally). Found and fixed on the way: the
  empty downloads folder read "check the drive is plugged in"; folder names showed lowercase; "Find something to
  watch" left the cursor on the page, not in the search box (the phone's box and the desktop bar's differ). Every page
  fits a phone's width; the last page scrolls inside the guide on a phone. (That walk still had the marker button,
  since removed: see the review above.)

## The merge desk's review of #409, round 1 (2026-12-04): fix first

Reviewed 188ff0a5 (merged with c66ad412: b09f5c0d). The gate on the merge passed (promise 1 in Chrome and WebKit, promise 6).
Lints and 257 sandbox tests pass, and the compose tests pass on the host (25).

What holds:
- Production is untouched. `deploy-app.sh`, `promote.sh` and `app-update.sh` all pass the private compose with
  `-f`. The image tag comes from it, `before-*` and `release-*` are `docker tag`s, and the stale checkout is only the
  project directory (its `.env` and `volumes/` stay gitignored).
- `init` changes the owner only of folders with no files. On the owner's host every root is already 1000:1000.
- `.env.example` leaves `CLEARSTREAM_LOCAL_INDEX_URL=` empty, and the test expects `""`.
- The password is `secrets.token_urlsafe(24)`, stored 0600 and never printed. qBittorrent gets only the PBKDF2 hash.

To fix:
- **B1. The safe update fails on every install made before this PR.** `docker-compose.yml:73` gives the app
  `CLEARSTREAM_QBIT_PASSWORD_FILE=/config/qbit-password`, and only `init` makes that file.
  `deployment/safe-update.py:510` starts the new app with `up -d --no-deps --no-build app`, so `init` never runs.
  `app/config.py`'s secrets check then stops start-up ("cannot read ... No such file or directory"). A day-31 install
  that runs `app-update.sh update`, or presses the helper's Update, crash-loops, rolls back, and can never update.
  - Fix: run `init` before `up` in safe-update (`docker compose run --rm init`), or treat a missing *default*
    password file as not set and fall back to `CLEARSTREAM_QBIT_PASSWORD`.
  - Test: safe-update's sequence on a tree without `qbit-password`.
- **S1.** `app/volumes_init.py:89,93,100`: one failed `mkdir`, `chown` or `chmod` exits `init` non-zero.
  `service_completed_successfully` then blocks the app. Examples: NFS with root_squash, or CIFS. Catch `OSError` per
  folder, warn, carry on.
- **S2.** After Switch, qBittorrent stays in a plain `up` only if the person adds `COMPOSE_PROFILES=vpn` to `.env` by
  hand (SETUP step 6.4). Skip it, and a later `up -d --build` recreates gluetun without qBittorrent: downloads stop
  silently. Have Switch or Save write `COMPOSE_PROFILES=vpn`, or have `init` warn when a gluetun.env exists without
  the profile.
- **S3.** `qbit_password()`: an older install with an existing qBittorrent and no `.env` password gets a new random
  password that qBittorrent doesn't know, and sign-in fails silently. Warn when qBittorrent's settings already exist
  and the password was just generated.
- **N1.** The password's temp file is created 0644, then changed to 0600. Create it with
  `os.open(..., O_CREAT|O_EXCL, 0o600)`.
- **N2.** The qBittorrent settings `init` writes always say `WebUI\Username=admin`. Write `CLEARSTREAM_QBIT_USERNAME`.
- **N3.** "Never re-owns" covers the owner only. Private folders owned by PUID still go to 0700 when they hold files.
  Say so in the README.
- **N4.** `compose.owner.yml` keeps project `clearstream`, production's container names and the
  `rackett-compat-20261028` tag. Add a line to its header: never `up` with it, `config` only.
- **N5.** `compose.owner.yml` and the new OPERATIONS.md text carry the tailnet name and the 100.x.x.x address (both
  were in the repo already). The lead should check that the export denylist covers `deployment/owner/`.

## Round 1 answers (Out of the box A, 2026-12-04, on 17ca4628): each finding, its fix, its proof

- **B1, the safe update on older installs.** Two fixes, either one enough on its own:
  - `app/config.py`: a missing file at the init step's own path (`<config>/qbit-password`,
    `Settings.qbit_password_default_file`) is skipped with a warning, so `CLEARSTREAM_QBIT_PASSWORD` stands, as before
    day 32. A missing file named anywhere else still stops start-up.
  - `deployment/safe-update.py`: when the Compose file has an `init` service, `up()` first runs
    `docker compose run --rm --no-deps -T init` from the image about to run. Its exit decides nothing; the app's own
    checks judge the update.
  - Proof: `test_b1_*` (the first fails on 188ff0a5 with the review's ValidationError), and
    `test_an_update_runs_the_init_step_from_the_new_image_before_recreating_the_app` (safe-update's sequence: init once,
    from the new image, before `up`, still `--no-deps`). On the Jetson, real containers, an install with no
    `qbit-password`: `up -d --no-deps --no-build app` without init came up healthy with 0 restarts. With init first:
    healthy, and the file made only where qBittorrent had no settings yet.
- **S1.** `settle()` catches `OSError` per folder and turns it into a warning naming the folder and the
  `sudo mkdir`/`chown` that fixes it. The password step's `OSError` is a warning too. `main()` returns 0 except for a
  PUID that isn't a number. Proof: `test_s1_*` (a `chown` refused on downloads: one warning, the other folders still
  settle; `main()` exits 0). Both fail on 188ff0a5.
- **S2.** The helper's `apply-vpn` (Switch) adds `COMPOSE_PROFILES=vpn` to the `.env` beside its Compose file when
  that compose keeps qBittorrent in the `vpn` profile (`connector_actions.keep_vpn_profile`). It keeps the other lines
  and the file's mode, and appends to an existing `COMPOSE_PROFILES`. If it can't write, Switch still succeeds and its
  words say to add the line. Without the helper, SETUP step 6's commands now include `echo COMPOSE_PROFILES=vpn >> .env`.
  Proof: `test_switch_keeps_qbittorrent_in_a_plain_up_by_writing_the_profile_to_env`.
- **S3.** With qBittorrent settings already there and no password on file or in `.env`, `qbit_password()` writes
  nothing and warns. The app then keeps `CLEARSTREAM_QBIT_PASSWORD` (B1's fallback). Proof: `test_s3_*`, and case B
  on the Jetson ("qBittorrent already has settings of its own…", the file absent, the app healthy).
- **N1.** The password's temp file is opened `O_CREAT|O_EXCL` with 0600. **N2.** A new qBittorrent gets
  `CLEARSTREAM_QBIT_USERNAME` (compose passes it to init; a name with a newline or backslash falls back to `admin`).
  **N3.** README "Run on a NAS" says private folders go to 0700 when they belong to PUID, files or not, and that a
  folder `init` can't change is a warning. **N4.** `compose.owner.yml`'s header says `config` only, never `up`.
  **N5** is the lead's (the export denylist and `deployment/owner/`). Since the 2026-12-04 release the export keeps
  `deployment/` (updates, host helper) and excludes `deployment/owner/` and `deployment/beta/`.

## The merge desk's re-check of round 1 (2026-12-04, on d97aaf6b): fixed on the desk's carrier

The round holds. B1 holds through the `config.py` fallback: only a missing file at init's own default path falls back;
an unreadable file, a directory there, or any other named file still stops start-up, and only the path is shown. S1,
S3 and N1 to N4 hold.

`keep_vpn_profile` is reachable only from the helper's `apply-vpn` (after the `vpn_managed` gate and `rc == 0`). That
action takes no parameters, watchdog rules can't name it, the Compose file comes from the unit, and the only value
written is the literal `vpn`.

Production is untouched. It deploys with `app-update.sh` (`up --no-deps app` on the private compose), never through
`safe-update.py`, which refuses there anyway. Its compose has no `init` service, its app has no
`CLEARSTREAM_QBIT_PASSWORD_FILE`, and no helper runs there.

The desk carries #409 (branch `feature-branch`) with these fixed:
- **S1: the update that brings `init` skipped it.** `safe-update.py` read the Compose file once, before the
  fast-forward, so the first update from an install made before #409 never ran `init` (the fallback still saved it).
  `up()` now reads the Compose file again. Test: `test_the_update_that_brings_the_init_step_runs_it`
  (`init_runs == []` before).
- **S2: the new Switch test broke on today's default.** #408's `vpn_managed` asks four `docker inspect` lines. Fixed in
  the merge-up: the test answers `MANAGED_FORMAT` the way #408's own tests do.
- **N1: `keep_vpn_profile` mode and symlink.** A 0664 `.env` came back 0644 (umask), and a symlinked `.env` was
  replaced by a copy. It now writes the link's target, sets the mode with `fchmod`, and opens the temp file
  `O_EXCL|O_NOFOLLOW`.
- **N2: `.env` shapes it could get wrong.** A commented, exported or doubled `COMPOSE_PROFILES` is now left alone, and
  Switch answers that it couldn't keep it. Test: `test_the_profile_edit_keeps_mode_and_symlink_and_refuses_shapes_it_could_get_wrong`
  (fails before on the symlink).
- **N3:** SETUP's manual step says to edit an existing `COMPOSE_PROFILES=` line before the `echo` command.
- **N4:** `init` hands the password file over with `fchown` on the open file, never by path.
- **N5 (left):** a dangling symlink at the default password path counts as missing.
- **#410 merge-up re-check (2026-12-04, on df90511b): ship after one docs fix.** The conflict resolutions and the
  auto-merged code hold (259 sandbox tests, 74 on the host). S1, fixed: SETUP.md step 5 still described the six-page
  guide from before #407; it now lists seven pages, "Where films come from", the VPN words and "Almost ready".
  Left for the next Out of the box slice:
  - N1: the first Home visit after a start can show a featured title. Home flips to "Downloads are off" only after two
    failed readings, so Get & play on that title answers the VPN 424 in words. *Fixed by Out of the box C (day 32,
    SOURCES.md "Day 32, round 2"): a "vpn" reading is evidence and needs no second failure, so the reading at start
    has it before the first Home.*
  - N2: a stranger who adds `docker-compose.override.yml` and then installs the helper must list both files in
    `CLEARSTREAM_COMPOSE_FILE`, or Switch refuses safely ("wasn't created from this Compose file").

## Free films after the guide (day 32)

With `CLEARSTREAM_FREE_FILMS=true` (the `.env.example` default) the guide's last page and Home both lead somewhere you
can press Play at once: ten public-domain and open-licence films from the Internet Archive, no VPN, no torrent. Design
and limits: [docs/FREE-FILMS.md](FREE-FILMS.md).

## Not yet (next steps)

- The caretaker card (#379) and the Health card (#377) aren't on the default yet: the last page reads the access cards
  and the folders itself; it can show the Health card's rows once it lands.
- The VPN and outside-access cards say "Can't check … without the host helper" on an install without the helper; the
  guide passes that on as it is.
- The household language (`CLEARSTREAM_HOUSEHOLD_LANGUAGE`) stays an environment setting; the guide sets the
  administrator's own language.
- The bootstrap token is still a file to open (a file manager will do): kept, as it stops whoever reaches the page
  first from claiming the server (docs/SECURITY.md, PT-18).
