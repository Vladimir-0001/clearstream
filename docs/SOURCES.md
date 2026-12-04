# Where films come from: sources

Clearstream is a smart grabbing service: you search any film, press **Get & play**, and it finds a copy through the
sources you chose, downloads it and plays it while it arrives. A **source** is a place that lists films to download.
Your own files (the library folders) always play, with or without a source.

A fresh install has one source switched on: the **Internet Archive's public-domain and openly licensed films**. You
can keep it or turn it off with one click, and add your own. The first-run guide's page **"Where films come from"** and
**Sources** (the administrator's menu; "Connections" until day 32, round 2) show the same list and the same buttons.
**Settings → Connectors** is a different place: the VPN, outside access and optional keys.

## The kinds of source

| Source | What it is | How to add it |
| --- | --- | --- |
| **Internet Archive** (bundled, on by default) | Public-domain and Creative Commons films from archive.org, fetched through archive.org's own item torrents (which also download straight from archive.org's servers). | Already there. **Turn off** / **Keep this source** on the guide or Sources. |
| **Your own indexer** | A Torznab feed from Jackett, Prowlarr or Rackett: whatever indexers *you* configured there. | Guide → "Add your own indexer", or Sources → Add a source → Indexer. Paste the feed address and API key, press **Test**, then add it. |
| | If your Jackett or Prowlarr needs FlareSolverr (some sites' bot checks): `docker compose --profile flaresolverr up -d` starts it at `http://flaresolverr:8191` on the backend network; Clearstream itself never calls it. | |
| **A magnet list** | A list of magnet links you already have, one per line (or a text file). | Guide → "Add a magnet list", or Sources → Add a source → Magnet list. |
| **Local index** (optional) | Your own Bitmagnet, asked before every other source ([LOCAL-INDEX.md](LOCAL-INDEX.md)). | Not shipped by `docker-compose.yml`. Run Bitmagnet and set `CLEARSTREAM_LOCAL_INDEX_URL`. |

### The local index when nobody set it up

app/config.py defaults `CLEARSTREAM_LOCAL_INDEX_URL` to Bitmagnet's address (`http://gluetun:3333/torznab/api`), but
compose doesn't ship Bitmagnet. (Compose and `.env.example` (Out of the box A's slice) default it to
empty, so a fresh compose install has no local index at all; an existing install, or one run without compose, keeps
the old default, and the rest of this section is for it.) Until day 32 every search and every Get & play asked it first and failed ("Local index isn't answering…
This is usually temporary"). Now:

- At start the app asks it up to three times (`grab.probe_local`). One that is **down without a single answer since the
  start** is *dormant* (`LocalIndexProvider.dormant`): Home and the guide don't count it as a source, and Sources
  says "Not set up: nothing answers at this address, so searches skip it. It's optional…". Lookups and typed searches
  skip it while it is *asleep* (dormant and tried under a minute ago, `LocalIndexProvider.asleep`, `DORMANT_RETRY`); the
  first one after that minute asks it again, and one answer makes it a source again.
- Only **refusals** make it dormant (nothing listening, no such host: every outcome "failed"). A slow index at boot
  times out instead: Sources says "Starting or slow: no answer yet since Clearstream started…"
  (`LocalIndexProvider.never_answered`), and it stays a source (#407 N3).
- A local index that has answered before keeps the old behaviour (the shared health model: slow, failing, down).
- Set `CLEARSTREAM_LOCAL_INDEX_URL=` (empty) to hide it entirely.

## The settings

- `CLEARSTREAM_PROVIDERS_ENABLED` is the administrator's **allowlist** of bundled sources: only these ids are ever
  loaded. Its default (app/config.py and `.env.example`) is now `internet_archive`. Set it empty to load none.
  Other bundled ids: `archlinux_releases`, `linux_distros` (software, not films: they never take part in Get & play).
- The one-click **Turn off** is saved in the database (`settings.sources_off`, `app/grab.py`) and kept across restarts;
  it never loads a source the allowlist doesn't name. Route: `PUT /api/sources/public/{id}` `{"on": bool}`
  (administrator, CSRF).
- **Test** for an indexer: `POST /api/catalogs/test` `{url, api_key}` (administrator, CSRF) runs one small search and
  saves nothing. Answer: `{ok, words}`.
- Production sets `CLEARSTREAM_PROVIDERS_ENABLED=` and `CLEARSTREAM_LOCAL_INDEX_URL` explicitly, so the new defaults
  change nothing there (checked with `docker inspect`, read only, 2026-12-04).

## Rights: what the default source serves (checked 2026-12-04; tightened by #407 B3)

The bundled Internet Archive source (`app/sources/internet_archive.json`) renders its archive.org query per media type
(`media_type_filter.values`, substituted before the search words, so typed text can't change it):

- **Films (`video`, what Get & play asks): only archive.org's curated public-domain film collections.** The query is
  exactly `(WORDS) AND mediatype:(movies) AND collection:(feature_films OR publicdomainmovies OR prelinger)`:
  `feature_films` (archive.org's Feature Films, kept for films believed to be in the public domain),
  `publicdomainmovies`, and `prelinger` (the Prelinger Archives, released by their collector). **No licence the uploader
  declared admits a film**: the lead's decision on #407 (B3), because a self-declared Creative Commons licence on an
  open upload (say, a 2023 film in Community Video marked CC BY) isn't good enough for a default every fresh install
  downloads from. Community Video (`opensource_movies`) is never asked.
- **Other media** (audio, texts, software, images; only Sources' own search asks for them): items with a declared
  Creative Commons or public-domain licence URL, or LibriVox's public-domain audiobooks (`librivoxaudio`).
- No media type (Sources' "All"): the union of the two, the film branch still curated only.

What this does and doesn't guarantee, honestly:

- **Films come from collections archive.org curates as public domain**, not from anyone's say-so on an upload. Each
  result carries its declared licence (`license_name`, `license_url`) and archive.org's item page, and Clearstream's
  rights question is still asked before any download.
- **The curation is archive.org's, not Clearstream's.** archive.org removes items reported as infringing
  ([terms](https://archive.org/about/terms.php)); public-domain status can also differ by country (a film public domain
  in the US may not be elsewhere).
- **Get & play narrows it further**: it only takes a copy whose name is the catalog title *and* whose year matches the
  catalog's (`watch._named` joins archive.org's separate year to the name; a 1990 remake is not the 1968 film). It never
  takes a loose match.
- Openly licensed films outside those collections (Blender's *Big Buck Bunny*, *Sintel*) are no longer found by the
  default source; a magnet list or your own indexer adds them.

What a stranger can try: *Night of the Living Dead* (1968), *Nosferatu* (1922), *His Girl Friday* (1940), *Charade*
(1963), *Plan 9 from Outer Space* (1957), *The General* (1926).

Your own indexer and magnet lists are **your** choice and responsibility: Clearstream marks their results "Rights not
verified" and asks the rights question before each download.

## Honest words when something is missing (day 32)

The server already knows these causes, so it says them (`app/grab.py`), as 4xx answers the page shows (app.js
`friendlyError` turns a 5xx into "The server had a problem"):

| Situation | Before | Now |
| --- | --- | --- |
| No VPN at all, so qBittorrent behind it can't run | "The server had a problem. Try again." (503) | **424** "Downloads need a VPN. Add yours in Settings → Connectors, or play files you already have." Get & play shows it with **Open Settings**. |
| qBittorrent down (a restart, a VPN reconnect), or Clearstream can't tell why | the 503 | unchanged (#407 B1): the **503**, so Get & play tries the next copy and offers **Try again**. Home and the guide say "Downloads aren't working right now: the download client isn't answering" (a member: "…Ask whoever runs Clearstream here"). |
| No working source | "Your sources aren't answering right now… Try again in a moment." | Get & play: "No source to grab from yet." with **Add a source** (administrator). Typed search: **409** "No source to grab from yet. Add one in Sources: the public-domain source is one click." |

Once a VPN is saved in Settings → Connectors, downloads start from there when the host helper is installed;
without the helper, docs/SETUP.md step 6 is the one command that starts the VPN and qBittorrent (Out of the box A's
slice: compose keeps qBittorrent in a `vpn` profile, so a plain `up` never starts it without a VPN).

The 424 is only for the routes that start a download someone asked for (`main.ADDS`: `/api/torrents/magnet`, `/file`,
`/from-result`), and only on **positive evidence of no VPN** (`grab.vpn_missing`, #407 B1). "Can't tell" is always
"down", never "vpn":

- the host helper's VPN card says "unconfigured" (gluetun refused to start without a set-up, or is missing): **vpn**;
- the card shows a VPN (connected, outside Clearstream, starting, degraded): **down**;
- no helper (its card is "unknown", as on production): **vpn** when the install never saw a VPN (`vpn_seen` unset:
  only the download client answering sets it) and the compose's VPN folder has no non-empty gluetun.env
  (`volumes/data/secrets/access/vpn/`, `grab.vpn_file`; without it gluetun refuses to start) and Connectors never
  saved a live VPN (`vpn_live`). A gluetun.env the app can't look at counts as there. Once a VPN was ever seen, only
  the helper's "unconfigured" is "vpn": production (`vpn_seen=1`, gluetun set up by hand outside that folder) says
  "down" on a qBittorrent restart or a gluetun reconnect. Day 32, round 2 replaced the old look ("the `gluetun` name
  resolves on neither of two looks 2 s apart"), which answered "down" on a real fresh install.
- any exception while telling: **down** (S3), never a 500.

The verdict is kept 15 s (`REFUSAL_SECONDS`, S2) and asks nothing of qBittorrent again (the add just failed), so a 424
answers at once. Home's reading (`grab.downloads`) never flips on one slow or failed `version` call: the last good
reading stands until `OFF_AFTER` (2) failures in a row. A "vpn" verdict is evidence, so it needs no second failure
(day 32, round 2): the reading at start has it before the first Home. Only an answer marks `vpn_seen`.

## Home on a new install

While the install can't grab (no working source, or downloads off), the Home answer
(`GET /api/entertainment/recommendations`) carries `setup` instead of a featured title (`hero` is null): the title,
words and links of an "Add something to grab from" or "Downloads are off for now" hero, with **Add a source** /
**Set up the VPN** for the administrator and **Play your files** for everyone. The web app draws it from its own lazy
file (`app/static/dayone.js`, loaded only then). Home never waits on it: the downloads reading is cached 20 s and read
again in the background (`grab.downloads_soon`).

## Get & play and a slow archive.org (#407 S1)

A release lookup waits on a bundled source at most `watch.PUBLIC_PLAY_SECONDS` (4 s; archive.org's own timeout is 12 s).
Past it the lookup goes on without that source: Get & play takes what the other sources found, or says the sources
didn't answer, with Try again. The search itself isn't cancelled (`watch._capped` shields it): it lands in the source's
own cache (`cache_ttl_seconds`, 5 min), so the next press has its answer at once. Your own indexers keep their own
query budget, as before.

## The guide

The first-run guide (docs/SETUP.md) has a page **"Where films come from"** (step 3 of 7): what a source is, every source
with its state, **Turn off** / **Keep this source** for the public-domain one, and two folded forms, "Add your own
indexer" (name, feed address, API key, **Test**, **Add indexer**) and "Add a magnet list". Its changes go through
Connections' own routes; the guide then reads itself again. "Downloads and VPN" now says "Without a VPN you can play your
own files; downloads need one", and the last page is **"Almost ready"** (not "Everything's ready") while downloads are
off or there is no source.

## Day 32, round 2: the real no-VPN install (the "Out of the box C" team)

Round 2 of the stranger walkthrough (on `eb135981`, with #407 and #410) reached the app in 1.2 minutes, then hit one
wall on the core path: Get & play without a VPN said "Your sources couldn't hand over any of the 3 copies just now. Try
again in a moment.", Download said "The server had a problem", and Home, the guide and Health said "the download client
isn't answering. Settings → Health shows why", where Health didn't say why. The server had logged 503
`QbitUnavailable`; the 424 above never fired.

**Why, found by starting the real compose on the Jetson (two causes):**

1. `grab.downloads()` kept the last reading on a first failure, and with no reading yet that was "ok". That "ok" then
   marked `vpn_seen`, so the reading at start (`read_at_start`) told every fresh install it had had a VPN, and every
   verdict after was "down". Only an answer from the download client marks `vpn_seen` now. The unit tests had missed it
   because none ran the start reading against a dead client first; `test_a_failed_first_reading_never_marks_a_vpn_seen`
   does.
2. Without the helper, "vpn" needed the `gluetun` name to fail to resolve on two looks 2 s apart. On a real fresh
   install gluetun exits 78 and restarts, so its name was sometimes there. Now the rule is the files: **never saw a VPN
   and no non-empty gluetun.env in `volumes/data/secrets/access/vpn/`** is "vpn" (`grab.vpn_file`; compose's gluetun
   refuses to start without that file). Production (`vpn_seen=1`, read from its database read-only on 12-04) keeps
   the old rules: "can't tell" is "down", only the helper's "unconfigured" is "vpn". A "vpn" verdict is evidence, so
   Home's reading takes it on the first failure; the first Home leads with "Downloads are off until a VPN is set up",
   not a film the install can't fetch.

**The words everywhere** (all from the server, `grab.VPN_OFF` / `VPN_HOW`):

| Where | Now |
| --- | --- |
| Get & play, Download (`/api/torrents/*` adds) | 424 "Downloads need a VPN. Add yours in Settings → Connectors, or play files you already have." with **Open Settings** (app.js already showed a 424; it never came) |
| Home's hero | "Downloads are off until a VPN is set up" / "Add yours in Settings → Connectors. Your own files play already." (a member: "Ask whoever runs Clearstream here…") |
| Guide, pages 4 and 7 | cards "Downloads folder" and "Download client (VPN)" (they were both "Downloads", one green, one red); page 7 "Downloads are off until a VPN is set up, so Get & play can't fetch films yet." The VPN card's "can't check without the helper" row is left out while the client card already says it |
| Settings → Health | "Downloads (VPN): Downloads are off until a VPN is set up. Add yours in Settings → Connectors…", state "look", no Fix it (nothing to restart). Production keeps "Downloads aren't answering" with its restart |
| Header's service menu | "Downloads are off until a VPN is set up" (was "Downloads are offline"; `/api/system/status` `downloads_stopped` with `vpn_off`; only `vpn_off` hides the client's words, never diskguard's "stopped on an error") |
| VPN card without the helper (guide page 4, Connectors) | "…Downloads still need a VPN: set it up in Settings → Connectors." (was "…set up below", which pointed at nothing in the guide). Where a VPN was seen (production): "…Downloads have worked through a VPN here before." |
| Empty Library | "Put a film file in the downloads folder (volumes/downloads), then press Scan library. Downloads are off until a VPN is set up." (was "Download a film or show to get started"); with downloads working: "Search for a film and press Get & play, or put a film file…" (`/api/library` `stats.empty`) |

**Also in this slice:**
- **One name per place.** The administrator's sources page is **Sources** (menu, heading, "Open Sources", the 409's
  words); **Connectors** stays the Settings card for the VPN, outside access and keys. "Connections" next to
  "Connectors" read as one place. The route stays `#/connections`.
- **The bare `null`** on guide page 2, under Library caretaker and under Library health: `replaceChildren`, unlike
  `h()`, writes a null as the text "null" (a page's list spread into it, `c.preview && …`, `n ? healthMore : null`).
  `test_no_null_reaches_replace_children` checks every `replaceChildren(` line.
- **The once-a-minute traceback.** `watch.keep_sweeper` logged a full ERROR "forced-copy sweep failed" every 60 s while
  the download client was away (14 in 14 minutes on round 2's install). Now one WARNING "the download client isn't
  answering (no VPN set up yet, or it is restarting)…" until it answers, then one INFO. The greedy sweep's own INFO
  line every 30 s is unchanged (INFO, no traceback).
- **First-film ranking.** "Recommended" for *Night of the Living Dead* (1968) was "[colorised, 4k, 60FPS]" (6.4 GB):
  "4k" was the only resolution among the Internet Archive's plain copies, so its tier won. `releases.altered` marks a
  copy tagged colourised, upscaled, frame-interpolated or "AI enhanced" (from any source; a frame rate alone is no tag),
  and, from a bundled public-domain source only, with a known runtime and except under "Prefer best quality", one above
  `HUGE_MBPS` (80 Mbit/s). An indexer's copies are never sized: their ranking is today's (the caretaker guard's hash and
  `test_real_uhd_remuxes_from_an_indexer_keep_their_place`). Such copies sort after the others within a tier, never
  lead the recommendation while a plain copy is left, and go last in Get & play's order. On archive.org's real answer (12-04, the source's own query) the
  Recommended copy is now `notld_201610` (691 MB, the film as made), and the colourised 1.1 GB, the 58 GB and the
  colourised 4K copies come last (`test_get_and_play_prefers_the_film_as_made_at_a_sane_size`, built from that answer).
- **README** opens with the stranger's quick start; the maintainer's production line moved into "📚 The docs".

**The real-compose test** (`scripts/ootb/no-vpn-compose.sh [--dry-run] TREE`, **on a test host only**): it first
refuses (exit 4, every reason printed) any host running Clearstream: a container of compose project `clearstream` or a
left-over `clearstream-ootb`, any container named `clearstream-*`, a compose file under `.config/clearstream`, a
`clearstream-nas:before-*` tag, the owner's server, or `/home/user/.config/clearstream` (#412 review B1: the repo's
project name is production's). Then it starts the compose as its own project (`-p clearstream-ootb`, so a clash fails
instead of adopting containers) with no VPN, every service capped at 4 GB through a temporary second compose file
(nothing left in TREE), its networks cut off from the tailnet and LAN before any container starts (`up --no-start`,
then iptables-legacy REJECT rules through a NET_ADMIN helper, then `up -d`), the shared `clearstream-nas:local` tag
kept and put back. `scripts/ootb/no_vpn_probe.py` runs inside the app
container (no port leaves it) and checks the setup, the 424, Health, the guide's cards and last page and the header,
then writes `vpn_seen=1` as production has it and checks the same add is the 503. The script fails on any sweep
traceback.

| Run (Jetson, 12-04) | Result |
| --- | --- |
| Before the `vpn_seen` fix | 3 of 8 checks failed: 503 on Get & play, Health "aren't answering", header empty. The database had `vpn_seen=1` from the start reading. This run found cause 1 |
| The fixed tree | **8 of 8 pass**: 424 with the VPN words, Health "look" + why, "Downloads folder" / "Download client (VPN)", page 7 and the header say "Downloads are off until a VPN is set up", production's case 503. 0 sweep tracebacks, 1 plain warning in 150 s. Cleanup: no containers, networks or rules left, `clearstream-nas:local` back on `d11dd50` |

Evidence: `~/.local/state/clearstream/ootb-c/` on the desktop, `/storage/clearstream-ootb-c-evidence/` on the Jetson.

**Gates** (on `da867c7b`, desktop, flags on = deadline engine + race + greedy; `gate-ootbc.sh`, a copy of the UI
gate): promise 1 Chrome kept (129 s), promise 1 WebKit kept, promise 6 kept, promise 2 with a 25 s catalog flags on
PASS (press → first frame 6.93 s) and flags off PASS (5.29 s). **The Jetson's full CI tier** (`jetson-pytest.sh
--full` on `da867c7b`): ruff and node clean; pytest 4796 passed, 2 failed, 1 error. Two were flakes (passed alone; one
known). The third, `test_pt85_readyz_while_qbittorrent_resets_asks_once_per_hold`, was this change: the header's
status asked `grab.downloads_soon`, which starts its own qBittorrent reading outside the status's hold (PT-85). The
status and the empty Library now read `grab.downloads_known` (the last reading, never an ask); fixed in the next commit.

**Not done here:** round 2's item 8 (the rights words on the Internet Archive card and in the rights dialog) is
another team's; Discover rows still show current films on an install that can fetch only public domain.

## Checked

- `tests/test_d32_sources.py`: the default allowlist; NOTLD's archive.org item matches by its separate year, the 1990
  remake doesn't; the guide's page, one-click off and on kept in the database and applied at start, 404 for a source
  the allowlist didn't load; member refused; Test saves nothing; no source → 409 words, "Almost ready", Home's
  `setup`; no VPN → 424 VPN words on an add (never the word qBittorrent), Home and the guide say so; a VPN set up with
  the client down → the client's words; a dormant local index skipped and explained, woken by one answer; the start
  probe; no "Ask the lead" or "the family's" left in the Health and Connectors words.
- Live archive.org query (2026-12-04): "Night of the Living Dead" returns `night-of-the-living-dead_1968` (year 1968,
  Public Domain Mark, `feature_films`).
- **The acceptance walk** (2026-12-04, a sandbox of this branch with a fresh database, no keys,
  `CLEARSTREAM_PROVIDERS_ENABLED=internet_archive` and the default local index address with nothing behind it, as a
  stranger's compose install had on day 31): the guide opens at "Step 1 of 7"; "Where films come from" lists the
  Internet Archive with **Turn off** and the local index as "Not set up…"; Test on an unreachable feed answers "It didn't
  answer as an indexer…". Search "Night of the Living Dead" → the 1968 film: **Get & play** offered, 9 verified copies
  from archive.org (`sources: 1`, the dormant local index skipped, no errors). With the fake qBittorrent frozen (no VPN,
  no download client), the press answered **"Downloads need a VPN. Add yours in Settings → Connectors, or play files you
  already have."** with **Open Settings** (a 424), and Home's hero became "Downloads are off for now" (Set up the VPN /
  Play your files). With the source turned off: "Add something to grab from" (Add a source / Play your files); the off
  switch survived a restart. At 390x844 the guide's page fits (no sideways scroll). Recording and screenshots are
  kept locally (`~/.local/state/clearstream/oob-b-d31/`, not in Git). The walk found and fixed one flap: the local index
  read "Not set up" only for a minute after its last try (now `dormant` vs `asleep`, above).
- **The gate** (`promises.sh`, image `clearstream-nas:oobb-0720cb81`, production's environment, the isolated fake index):
  promise 1 PASS in Chrome and WebKit; promise 6 PASS (player, tour, held, offline); promise 2 with
  `--slow-catalog 25`, flags off: PASS (API, Chrome, WebKit; press → first frame 5.43 / 13.24 / 12.00 s); flags on
  (`CLEARSTREAM_RACE`, `CLEARSTREAM_GREEDY`): Chrome and WebKit PASS (13.56 / 11.81 s), the API run INCONCLUSIVE only
  because the race never ran (the isolated index offers one copy of the title: GET-AND-PLAY.md "The race never ran in
  the gate"); its press → first frame 5.06 s matches flags off. The 34-43 s first key → first frame in both is the
  25 s catalog's own search answer, the condition under test, not Play waiting on it.
- Not run here: the full Python suite (the lead moved full suites off the shared desktop; CI on the Jetson runs it). A
  partial local run (about 35%) had one failure, `test_d30_search_clarity.py::…gives_up_at_near_seconds`, which fails
  the same way on the base (`18f1f5e5`) under this machine's Python 3.10.

## Not yet (next steps)

- **Search shows only catalog titles.** Films that exist only in your sources (Big Buck Bunny, Sintel) don't show in the
  main search, and "Sintel" autocorrects to "Intel". Next: a "From your sources" row under the catalog's results (the
  enabled sources' typed search, `GET /api/search`, already exists), and no autocorrect while a source has an exact
  hit. Not small: it touches Search's ranking and the typo correction, so it was left for its own slice.
- A magnet-list entry can't carry an IMDb id, so it never attaches to a title page.
- archive.org items often bundle several formats in one torrent; Play picks the video file, but the download is the
  whole item.

## The merge desk's review of #407 (2026-12-04, on fe38fb82, #406 merged with c66ad412): fix first

**What holds:**
- An explicit empty `CLEARSTREAM_PROVIDERS_ENABLED` means none: `""`, `","` and `" , ,"` all give `[]`, and unset
  gives `['internet_archive']`. Production and beta both set it empty.
- The 4xx words pass `friendlyError`.
- The lints and budgets pass.
- `.env.example` leaves `CLEARSTREAM_LOCAL_INDEX_URL` alone, so Out of the box A's empty value wins. `docs/SETUP.md`
  conflicts between the two PRs, so whichever lands second resolves it.

**Blockers:**
- **B1: production would say "Downloads need a VPN" whenever qBittorrent hiccups** (`app/grab.py:78-100`,
  `app/main.py:326`).
  - Why: `vpn_missing` is true with no `gluetun.env` under `secrets/access/vpn`, no `vpn_live`, and a VPN card that
    reads "unknown". Without the host helper it always reads "unknown", and production has no helper and no
    `secrets/access/`, while running gluetun set up outside Connectors.
  - So a qBittorrent restart, or a gluetun reconnect, during a Get & play press answers 424 "Downloads need a VPN…",
    and `pressPlay` stops without Try again (before, it tried the next copy, then offered "Try again in a moment").
  - Home's hero also turns into "Downloads are off for now / need a VPN" for everyone for 20 s whenever
    `qbit.version()` is slow.
  - Fix:
    - "unknown" (no helper) means "down", not "vpn"; only the helper's "unconfigured", or no gluetun at all, means
      "vpn";
    - keep a retry on the "down" 424;
    - add a test: no helper, no access folder, qBittorrent unavailable gives the down words.
- **B2: CI red.** `tests/test_entertainment.py:129` still asserts `providers_enabled == []`. Assert the new default
  and the empty-string case.
- **B3: "public domain or CC only" relies on the uploader's word** (`app/sources/internet_archive.json:28`).
  - Why: the query admits `licenseurl:(*creativecommons.org* OR *publicdomain*)` from any collection, so a 2023 film
    uploaded to Community Video that declares CC BY is served, and every fresh install's Get & play downloads it.
  - Fix: `AND NOT collection:opensource_movies` on the licence branch, or curated collections only for video. Add a
    test on the rendered `q`, and correct this doc's claim about `opensource_movies`.

**Should-fixes:**
- **S1:** with the source on and no local index, Get & play waits for the slowest public source (archive.org, up to
  12 s). Use a shorter timeout for Get & play, or settle on the first match.
- **S2:** a 424 can arrive about 8 s late, because `qbit.version` (4 s) and `access.view` (4 s) run in the handler.
  Cache the verdict.
- **S3:** an exception in `vpn_missing` turns the 424 into a 500. Wrap it, and fall back to "down".

**Nits:**
- N1: `grab.apply_off` reads the database synchronously in the lifespan.
- N2: an administrator's own declarative source counts as "public".
- N3: a slow local index at boot reads "Not set up".
- N4: `test_catalog` echoes 160 characters of the error.
- N5: the member's "down" hero points at Settings → Health, which a member can't open.

## Round 2: the #407 review's fixes (2026-12-04, on 9a828431)

| Finding | Fix | Test (fails on 9a828431) |
| --- | --- | --- |
| B1 production would say "need a VPN" on a hiccup | "vpn" only on evidence (above); "down" keeps the 503, the next copy and Try again; Home flips only after 2 failed readings | `test_production_without_a_helper_says_down_never_vpn` (base: 424 "Downloads need a VPN"), `test_a_vpn_saved_in_connectors_with_the_client_down_is_down`, `test_home_never_flips_on_one_slow_reading`, `test_vpn_needs_positive_evidence` |
| B2 CI red on the old default | `test_entertainment.py`: the new default, and `""`, `","`, `" , ,"` load none | `test_default_sources_are_the_public_domain_films_and_empty_means_none` |
| B3 films on an uploader's word | films from curated collections only (Rights, above) | `test_films_come_only_from_curated_collections` (the rendered `q`), `test_sources.py::test_api_search_internet_archive` |
| S1 Play waited on archive.org | `PUBLIC_PLAY_SECONDS` 4 s, search shielded (above) | `test_get_and_play_never_waits_long_on_a_bundled_source` |
| S2 a 424 ~8 s late | the verdict kept 15 s, qBittorrent not asked again, the helper asked for at most 2 s | `test_the_why_is_kept_and_never_a_500` |
| S3 a 500 from `vpn_missing` | any exception is "down" | the same test |
| N1 | `apply_off` in a worker thread at start | |
| N2 | `grab.bundled_ids()`: only the ids the app ships are "public" | `test_an_administrators_own_source_is_not_public` |
| N3 | timeouts read "Starting or slow", never "Not set up" | `test_a_slow_local_index_at_boot_is_starting_not_unset` |
| N4 | Test answers in fixed words, never the upstream's error | `test_test_indexer_answers_in_words_and_saves_nothing` |
| N5 | a member's hero: "…Ask whoever runs Clearstream here", no Settings link | `test_a_members_hero_never_points_at_settings` |

**Round 2's checks** (image `clearstream-nas:oobb-09d31e48`, the round's code):

- `promises.sh --only 2 --slow-catalog 25` (the isolated fake index): flags off PASS, press → first frame API 6.39 s,
  Chrome 13.39 s, WebKit 11.95 s; flags on (RACE + GREEDY): Chrome 13.37 s and WebKit 11.70 s PASS, API 5.02 s
  INCONCLUSIVE only for the race not running (one copy in the isolated index), as in round 1.
- **The source on, no local index** (`CLEARSTREAM_PROVIDERS_ENABLED=internet_archive`, `CLEARSTREAM_LOCAL_INDEX_URL=`,
  25 s catalog; `promises.sh` refuses to judge promise 2 without a local index, so by hand with `sandbox.sh play
  "search:Night of the Living Dead"`): the press didn't wait on the slow catalog (the title page took 22.5 s; the press
  didn't): archive.org answered in ~1.4 s and the copy was added **~4.0 s after the press** (`from-result` 201). **No
  first frame**: the kit's fake qBittorrent can't serve archive.org's real multi-file item (Play picked the 4K
  colourised one), showed no progress, and the sandbox's app stopped answering after ~2 min. So press → frame on this
  path is not measured; a real-download measure belongs on the Jetson (no VPN here, and no copyrighted material:
  this film is public domain).
- Found on the way, not fixed here: Play's ranking takes archive.org's 4K colourised upload of Night of the Living Dead
  over the original; a 4K multi-gigabyte item is a slow start for a stranger's first film.

## The merge desk's re-check of round 2 (2026-12-04, on 61edbcf2): fixed by the desk

Round 2 holds: B1 (except B1' below), B2, B3, S1 to S3, N1 to N5, the privacy manifest and the event loop.
107 targeted tests pass, and ruff is clean. The new tests fail on 9a828431 for real reasons once their missing names
are skipped.

On production the re-check read `gluetun` and `qbittorrent` as aliases of `clearstream-gluetun`, no helper, and no
`secrets/access`. Healthy: "ok". A qBittorrent restart or a reconnect inside gluetun: "down".

- **B1' (blocker, fixed): a gone DNS name isn't "no VPN container".** Docker drops a container's name while it is
  stopped, restarting or being recreated. A crash-looping gluetun's restart wait passes 30 s within a minute, so both
  looks 2 s apart fail. On production (no helper, nothing saved) that read "vpn": a family Play got 424 "Add yours in
  Settings → Connectors" with no next copy, and Home told the owner to set up the VPN they have.
  - Fix (`app/grab.py`): a saved setting `vpn_seen`, set when the download client answers (`downloads()`, plus one
    reading at startup). Once set, "vpn" needs the host helper's "unconfigured"; everything else is "down".
  - A fresh install that never had a VPN still reads "vpn".
  - Known trade-off: an install whose administrator removes the VPN on purpose, without the helper, reads "down" with
    its Settings → Health pointer, not "need a VPN".
  - Tests: `test_a_vpn_container_that_is_gone_on_an_install_that_had_one_is_down` (424 before) and
    `test_only_the_client_answering_marks_it`.
- **N6 (fixed): the 424 told a member to open Connectors.** `app/main.py` now gives a member (and the administrator's
  account on a member's session, `MEMBER_VIEW`) `grab.VPN_MEMBER`. Test: `test_a_member_told_no_vpn_hears_who_to_ask`
  (VPN_WORDS before).
- **N7 (fixed): the 4 s cap hit every non-catalog source.** `app/watch.py` caps only `grab.bundled_ids()`, so an
  administrator's own slow source is waited on as before. Production loads none of them, so nothing changes there.
- **N8 (left, minor):** `_grab_fails` has no time limit, so two blips ten minutes apart with no reading between them
  count as two in a row. A success resets it.

### The desk fixes' re-check (on bd029cae): ship, with these folded in

- **S1 (fixed): a failed write of the mark counted as "not answering".** The write sat inside the `try` around
  `qbit.version()`, so a full disk or a locked database added to `_grab_fails`, and Home could say downloads are off
  while qBittorrent was fine. The write now comes after the reading and is suppressed on failure.
- **N1 (fixed): the window after a deploy.** `grab.read_at_start` takes one reading at startup, so the mark is set
  before anyone opens Home (production's first deploy of this, beta).
- **N2 (fixed): a gluetun name resolving no longer marks the install.** A gluetun with no set-up crash-loops, and its
  name is there for moments, which could have marked a stranger's install for good. Only the client answering marks it.
- **N3 (left on purpose):** nothing clears the mark.
- **N4 (fixed):** `watch` imports `grab` at the top; there is no cycle.
- The re-check confirmed that `ACCOUNT` is visible in the 424 handler, can't leak between requests, and that the
  admin and member tests tell the two apart.

## The merge desk's review of #412, Out of the box C (2026-12-04, on 5e269569): fix first

What holds:
- **Production's verdict can't change.** `vpn_seen` is 1 on production, and nothing clears it. With no helper and no
  `secrets/access`, `vpn_missing` is False through `ever_seen`: a failed add is the 503, and Home says "Downloads are
  off for now".
- **A fresh install's failed first reading no longer sets `vpn_seen`.** Only an answered reading marks it.
- **pt85:** `/api/system/status` and the empty Library read only `downloads_known`, never qBittorrent.
- The event loop, the privacy manifest and the 424's words (4xx) are fine.
- Tests: 253 passed, the settings web test 6 of 6, ruff clean. 15 new tests fail on eb135981 for real reasons.

To fix:
- **B1. `scripts/ootb/no-vpn-compose.sh` takes over production if run on the owner's host**
  (`no-vpn-compose.sh:27`, `:33`, `:68`). Its only check is the tree's `name: clearstream`, and that is production's
  compose project on nas: app, qbittorrent, engine, rackett-tailnet and gluetun all carry
  `com.docker.compose.project=clearstream`.
  - What a run there does:
    - `up --no-start` recreates production's containers from the no-VPN tree;
    - the iptables loop rejects `clearstream_backend` traffic to the tailnet and 10.0.0.0/8 (the TV's LAN);
    - `cleanup`'s `down -v --remove-orphans` removes production's engine and rackett-tailnet;
    - the probe's `docker exec clearstream-app` writes `vpn_seen` into production's database.
  - Fix:
    - refuse when any container has `com.docker.compose.project=clearstream` or `clearstream-app` exists, or on
      production's markers (the `config_files` label, `before-*` tags);
    - run compose under its own project name (`-p clearstream-ootb`), so a clash fails instead of adopting containers.
- **S1. `HUGE_MBPS = 80` demotes real UHD remuxes in production's own index** (`app/releases.py:672-684`, `:939`,
  `:958`, `:971`). The review ran the real `group()` from both commits on production's local-index answers for 11
  films, read-only.
  - Recommended never changed.
  - With known runtimes, these drop far down Get & play's order:
    - Back to the Future 2160p remux, 62 GB / 103 min = 80.3 Mbit/s: 9 → 45;
    - Fargo UHD remux, 86 Mbit/s: 8 → 32;
    - Inception UHD BDRemux, 93 GB / 148 min: 6 → 56;
    - Groundhog Day IMAX remux;
    - NOTLD 2160p remuxes;
    - the The Princess Bride, Paper club and Silence of the Lambs remuxes.
  - With the runtime unknown (103 min fallback), every 2160p remux of 62 GB or more is demoted.
  - "Seeders" changes the 2160p tier's lead. 75 GB for a 2 h film is 83 Mbit/s, so it is demoted too.
  - `test_balanced_is_todays_ranking` caps sizes at 20 GiB, so it can't see any of this.
  - Fix:
    - apply the size rule only to copies with no resolution or source tag (tier "unknown": the bare 58 GB archive copy,
      the 223 GB bare "Paper club.1999"), or raise the cut above the UHD disc ceiling (more than 128 Mbit/s);
    - skip it when the runtime is unknown;
    - add a guard case with real remux sizes.
- **S2. The header hides "Downloads are offline" behind any `downloads_stopped` words** (`app/static/app.js:1268`).
  `downloads_stopped` is also diskguard's "N downloads stopped on an error" and "Downloads paused: disk full".
  Production's qBittorrent going down while one torrent is in error would show only "1 download stopped on an error".
  Suppress only for the VPN words, or have the server send its own flag.

Nits:
- **N1:** the empty Library's words can stay on "Downloads are off until a VPN is set up" after a VPN is added, until
  someone opens Home (`routers/library.py:789`, `downloads_known`).
- **N2:** `(48|50|60|120)fps` also matches native high-frame-rate releases (Gemini Man, The Hobbit, Billy Lynn).
- **N3:** `no-vpn-compose.sh` leaves `docker-compose.override.yml` in the tree.
- **N4:** `test_the_real_no_vpn_install_says_vpn_on_get_and_play_and_download` passes on eb135981 too, so it doesn't
  reproduce the bug.
- **N5:** production's VPN card (no helper) says "Downloads still need a VPN: set it up in Settings → Connectors"
  (`access.py:769`) while its VPN works. The old words were similar.

## Round 2 of #412: the review's fixes (Out of the box C, on c89f0791)

- **B1 (fixed):** `scripts/ootb/no-vpn-compose.sh` refuses a host running Clearstream before it touches anything, runs
  as `-p clearstream-ootb`, and keeps its 4 GB caps in a temporary file (N3: no `docker-compose.override.yml` left in
  TREE). `--dry-run` stops after the checks. On the owner's desktop it refused with exit 4, naming every production
  container, the `before-*` tags, the host and `/home/user/.config/clearstream`; production's containers were
  untouched (`~/.local/state/clearstream/ootb-c/desktop-dry-run-refused.txt`). Three tests drive the checks with a fake
  `docker` and `uname`.
- **S1 (the lead's decision, fixed):** production's Get & play order doesn't change. The tag rules stay for every
  source; the size rule applies only to the bundled public-domain sources (`grab.bundled_ids`), and never with the
  runtime unknown. `test_real_uhd_remuxes_from_an_indexer_keep_their_place` takes five real UHD remux sizes (60-95 GB,
  98-169 min: Back to the Future, Inception, Groundhog Day IMAX, Fargo, The Princess Bride) beside smaller copies from a normal
  indexer. For Balanced, Smaller and Seeders, with and without the runtime, the order must equal the order without the
  size rule. On c89f0791 it failed at Back to the Future. archive.org's real answer still recommends the 691 MB original.
- **S2 (fixed):** `/api/system/status` sends `vpn_off`, and app.js hides the client's "Downloads are offline" only for
  that, never behind diskguard's `downloads_stopped` words (`tests/d32_header_vpn.cjs`, which fails on c89f0791's
  app.js).
- **N1 (fixed):** the empty Library's words follow the Library's own qBittorrent read: it answered, so downloads work
  (a VPN was added since). Otherwise they use Home's reading, read again in the background when stale.
- **N2 (fixed):** a frame rate alone is no tag (Gemini Man 60 fps, The Hobbit 48 fps HFR, Billy Lynn 120 fps); only
  "interpolated" counts.
- **N4 (fixed):** `test_the_real_no_vpn_install_says_vpn_on_get_and_play_and_download` now runs as the real compose
  did: the start reading against a dead client, the gluetun name resolving, then the add. On eb135981 it gets the 503.
- **N5 (fixed):** where a VPN was seen (production, no helper), the VPN card says "Downloads have worked through a VPN
  here before." instead of "still need a VPN".
- **Tests:** the ten new or changed tests in `tests/test_d32_out_of_the_box.py` fail on c89f0791 (the two status tests
  on the missing `vpn_off`), and the header node test fails on its app.js.
- **The real compose on the Jetson, again** (this tree, guarded script): the dry run passed there ("no Clearstream
  here"), then `-p clearstream-ootb` ran 8 of 8 checks (the 424, Health says why, the guide's cards and last page, the
  header, production's case the 503), with 0 sweep tracebacks and 1 plain warning in 151 s. No override file was left
  in TREE. Cleanup left no containers, networks or rules, and `clearstream-nas:local` is back on `d11dd50`
  (`~/.local/state/clearstream/ootb-c/jetson-run3-guarded.log`).

## The #412 follow-up: the test script's own safety (Out of the box C, on 1feb4902)

- **A failed `mktemp` could reach `rm -r /`.** `CAPS=$(mktemp -d)/caps.yml` ran after the trap was set: with `set -e`,
  a failed mktemp exited with CAPS left as `/caps.yml`, and the trap removed its dirname, `/` (GNU rm refuses `/`,
  but nothing should rely on that). Now the script makes its folder (`$TMPDIR/clearstream-ootb.XXXXXXXX`, TMPDIR
  absolute) before any trap, and checks it is exactly that shape, a plain folder and not a link. Otherwise it stops
  with exit 5 ("nothing was started"). The trap only ever runs `rm -rf -- "$WORK"` on that checked folder.
- **The environment can't point the run at a real install.** The guard also refuses any variable the compose file
  reads (`DATA_ROOT`, `CONFIG_ROOT`, `CACHE_ROOT`, `DOWNLOADS_ROOT`, `CLEARSTREAM_BIND`, …, plus `COMPOSE_FILE` and
  `COMPOSE_PROJECT_NAME`) when set, except `TZ`, `PUID` and `PGID`. It also refuses a `.env` in TREE (a fresh clone has
  none).
- **The empty Library never asks qBittorrent itself.** Its words use the Library's own read, else Home's last reading
  (`grab.downloads_known`), never `downloads_soon`'s background reading.
- **Tests:** `test_a_failed_or_odd_mktemp_stops_before_any_trap_or_rm` (mktemp failing, or answering `/`, `/etc` or
  nothing: exit 5, no rm, no docker call), `test_the_environment_or_a_dotenv_can_t_point_the_run_at_a_real_install`
  and `test_the_empty_library_never_asks_qbittorrent_itself`. They drive the real script on a fake clean host (fake
  docker, uname, mktemp and a logging rm), with the owner-server path check pointed at a missing folder. All six fail
  on 1feb4902; there the old script runs `rm -r /`, which the fake rm logs and refuses. shellcheck (warning level)
  is clean.
- **Checked:** on the desktop the dry run still refuses (exit 4). On the Jetson the real run passed 8 of 8, with 0
  sweep tracebacks. Its `/tmp/clearstream-ootb.*` folder was gone afterwards, no override file was left, cleanup was
  complete and `clearstream-nas:local` is back on `d11dd50` (`~/.local/state/clearstream/ootb-c/jetson-run4-safety.log`).
  Touched suites: 105 passed (with the timing lint, privacy caches and testmap).

### The merge desk's review of #416 (on 4d20cdb2): fixed on the desk's carrier

- **Path safety holds.** The only writes are `$CAPS` and `probe.json` in the checked temp folder, and the only `rm` is
  that folder. Exits 2 and 4 and the dry run all come before the folder or the trap exist. A dry run on the owner's
  host refused (exit 4) and left nothing behind.
- **The Library change is safe.** The empty Library reads `grab.downloads_known` (the last reading); its only
  qBittorrent request is its own torrent list.
- **S1 (fixed): `COMPOSE_ENV_FILES` got past the refusal.** Compose v2.40 reads env files from anywhere, and a
  `DATA_ROOT` in one moved the app's `/data` bind (checked with a real `docker compose config`). The script now refuses
  every set `COMPOSE_*` variable, which also catches `COMPOSE_PROFILES`. The test fails on 4d20cdb2: exit 5 (past the
  guard) instead of 4.
- **N1 (fixed):** the Library test also checks qBittorrent's request log, so only `/api/v2/torrents/info` may appear.
- **N2 (left):** a signal between `mktemp` and `trap` leaves one empty `clearstream-ootb.*` folder.
- **N3 (left):** the variable grep also matches compose's `$${CLEARSTREAM_VPN` escape and commented lines, which errs on
  the safe side.
