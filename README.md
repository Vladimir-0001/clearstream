<div align="center">

<img src="app/static/brand/wordmark.svg" alt="Clearstream" width="440">

### Your movies and shows, streaming from your own NAS 🍿

*Netflix-style browsing, one-tap Play, and a library that lives in your house — not on someone else's servers.*

🎬 Movies &nbsp;·&nbsp; 📺 TV &nbsp;·&nbsp; 📱 Phone &nbsp;·&nbsp; 🖥️ Desktop &nbsp;·&nbsp; 📡 Smart TVs &nbsp;·&nbsp; ⚡ GPU-powered

</div>

---

## 🚀 Quick start

You need Docker with Compose v2 (`docker compose version`). Then, in this folder:

```bash
docker compose up -d --build                     # the one command: builds and starts Clearstream
cat volumes/config/clearstream/bootstrap-token   # open http://localhost:8000 and paste this to create your account
```

No `.env`, no `mkdir`, no VPN needed first. The app makes its own folders, and it starts without a VPN. Your own films
play straight away. Downloads stay off until you add a VPN, because nothing downloads outside one.

**Step by step**, including how to open it from another computer, what the setup guide shows, how to play your own
files and how to turn downloads on: [docs/SETUP.md](docs/SETUP.md). Where films come from (a source):
[docs/SOURCES.md](docs/SOURCES.md).

`docker compose ps` shows `clearstream-gluetun` as `Restarting (78)` until you add a VPN. That's on purpose:
gluetun is the VPN, and it refuses to start without one.

## ✨ What it feels like

| | |
| --- | --- |
| 🏠 **A real home screen** | Cinematic hero, handpicked rows, *For you* picks, Continue watching and New episodes. |
| ▶️ **One Play button** | Library copies start at once. Anything else is fetched in the best version and starts by itself once the beginning has arrived. |
| 🚀 **Fast starts, even on long films** | Keyframe indexes are worked out ahead of time, so a three-hour film doesn't make you wait. |
| 🎞️ **A proper player** | Scrub thumbnails, audio and subtitle menus, resume or *Start over*, keyboard shortcuts, Picture in Picture and AirPlay. |
| 🧲 **Download ahead** | The apps keep fetching the film onto your device while you watch, so a busy NAS or a wobbly connection doesn't interrupt the story. |
| ⏭️ **Next episode at the credits** | The end card appears when the closing credits begin, then counts down to the next episode. |
| 🔔 **Follow a show** | New episodes download by themselves in the quality you pick and show up on Home. |
| 🩺 **Library health** | Every file is checked end to end; damaged copies are flagged with a one-tap *Find another copy*. |
| 🔗 **Every screen is a link** | Back closes just the title or player, reload keeps your place, and you can share a title with a link. |
| 👨‍👩‍👧 **Accounts for everyone** | Each person gets their own My List, resume points and recommendations; the admin sees who added what. |
| 📺 **TVs without typing** | Sign a TV in with a short code approved on your phone. |

## 📱 Watch it anywhere

| Where | How |
| --- | --- |
| 🌐 Any browser | Open your Clearstream address and sign in. |
| 📱 iPhone | The Expo Go shell ([mobile/README.md](mobile/README.md)), or add the site to your Home Screen. |
| 🤖 Android, Android TV, Fire TV | Native app in [apps/android](apps/android). |
| 🖥️ Windows, macOS, Linux | Desktop app in [apps/desktop](apps/desktop). |
| 📺 LG and Samsung TVs | Served at `/tv/`; the package on the TV just opens it ([apps/tv-web](apps/tv-web/README.md)). |
| 🟣 Roku | Channel in [apps/roku](apps/roku). |

Each app is scored against Jellyfin on the same platform (Jellyfin = 5, target 6.5+): [apps/README.md](apps/README.md).

## 🧭 How it fits together

```mermaid
flowchart LR
  you([📱 💻 📺 You]) -->|HTTPS| cs[Clearstream<br/>FastAPI + web app]
  cs --> lib[(🎞️ Your library)]
  cs --> gpu[⚡ NVIDIA GPU<br/>decode · scale · encode]
  cs --> meta[🗂️ Cinemeta<br/>artwork & episodes]
  cs --> idx[🔎 Your sources<br/>docs/SOURCES.md]
  cs --> qb[⬇️ qBittorrent]
  qb --> vpn[🔒 Your VPN<br/>gluetun]
  qb --> lib
```

## 🤝 Contributing and governance

Clearstream is deliberately narrow, run on your own hardware with no accounts, no tracking and no hosted service.
[GOVERNANCE.md](GOVERNANCE.md) says what's in scope, what we won't do (an out-of-scope idea gets a polite no and "fork
it and maintain your own") and how decisions are made. [CONTRIBUTING.md](CONTRIBUTING.md) says how to send a change.

## 📚 The docs

| Topic | Read |
| --- | --- |
| 🏁 Speed against Jellyfin and Plex: a small local pilot | [docs/benchmarks/table.md](docs/benchmarks/table.md) |
| 🧲 Greedy playback cache (download ahead) | [docs/GREEDY-CACHE.md](docs/GREEDY-CACHE.md) |
| ⚡ GPU encoding, with CPU fallback | [docs/GPU-ENCODING.md](docs/GPU-ENCODING.md) |
| 📊 Playback stats ("stats for nerds") in the player | [docs/PLAYBACK-STATS.md](docs/PLAYBACK-STATS.md) |
| 🎞️ Scrub thumbnails (and Roku BIF) | [docs/TRICKPLAY.md](docs/TRICKPLAY.md) |
| 🖼️ Title artwork: resized WebP backdrops, cached on disk | [docs/ARTWORK.md](docs/ARTWORK.md) |
| 🚀 Load time and responsiveness measurements | [docs/PERFORMANCE.md](docs/PERFORMANCE.md) |
| ⏭️ Next episode when the credits start | [docs/CREDITS.md](docs/CREDITS.md) |
| 🩺 Library health | [docs/LIBRARY-HEALTH.md](docs/LIBRARY-HEALTH.md) |
| 🤖 Left alone for weeks: what it looks after by itself, and what's still open | [docs/HEADLESS.md](docs/HEADLESS.md) |
| 🧹 Library caretaker: quiet hours, fixing files that skip, duplicates with Undo, Get & play preferences | [docs/LIBRARY-CARETAKER.md](docs/LIBRARY-CARETAKER.md) |
| 🔔 Follow a show | [docs/FOLLOW-SHOWS.md](docs/FOLLOW-SHOWS.md) |
| ⬇️ Downloads page, getting titles, source health | [docs/DOWNLOADS.md](docs/DOWNLOADS.md) |
| 📺 Link a TV with a code (90-day sign-in, Roku Bearer token) | [docs/DEVICE-SIGNIN.md](docs/DEVICE-SIGNIN.md) |
| 🧨 The fuzzer: CI mode on every pull request, deep mode nightly on the Jetson, how to add a harness or a finding | [docs/FUZZING.md](docs/FUZZING.md) |
| 🚀 Set it up, step by step: the one command, opening it, the setup guide, your own films, downloads | [docs/SETUP.md](docs/SETUP.md) |
| 🔎 Where films come from: what a source is, and the options | [docs/SOURCES.md](docs/SOURCES.md) |
| 🧭 The first-run guide's design (developers) | [docs/FIRSTRUN.md](docs/FIRSTRUN.md) |
| 🌐 Reach it from outside (Cloudflare Tunnel, Tailscale) and bring your own VPN, in Settings → Connectors | [docs/CONNECTORS.md](docs/CONNECTORS.md) |
| 🧩 Platform apps and their scorecard | [apps/README.md](apps/README.md) |
| ⏱️ Why Play took 3–5 s on iPhone, and the fixes | [docs/PLAYBACK-LATENCY.md](docs/PLAYBACK-LATENCY.md) |
| 🎬 Browse, search, source health, releases, completion plans | [docs/CATALOG.md](docs/CATALOG.md) |
| 🎞️ Where films come from: the public-domain default and its rights check, your indexer, magnet lists, honest no-VPN/no-source words | [docs/SOURCES.md](docs/SOURCES.md) |
| 🗂️ Local index first: Bitmagnet before public sources, settings, fallback, measurements | [docs/LOCAL-INDEX.md](docs/LOCAL-INDEX.md) |
| ▶️ Get & play: episodes from season packs, members' availability view, retries | [docs/GET-AND-PLAY.md](docs/GET-AND-PLAY.md) |
| 🧲 Torrent engines: the `TorrentEngine` interface, the router, the opening (deadline) engine's adapter and its flag (off by default) | [docs/TORRENT-ENGINES.md](docs/TORRENT-ENGINES.md) |
| ⏱️ Opening engine: deadline-based Get & play (design, prototype, service skeleton; not deployed) | [docs/OPENING-ENGINE.md](docs/OPENING-ENGINE.md) |
| ⏱️ Opening engine: deadline-based Get & play (design, prototype, the service; phase 2: its image, adopt after a restart, curated trackers, the real engine and a contract suite in CI, `sandbox.sh up --deadline-engine`, the production compose change awaiting the owner; not deployed) | [docs/OPENING-ENGINE.md](docs/OPENING-ENGINE.md) |
| 📺 Episodes: which episode Play offers, watched at the credits, S01.E01 names, specials | [docs/EPISODES.md](docs/EPISODES.md) |
| 🧭 Member-facing web UX: sheet, Home, sign-in, navigation | [docs/WEB-UX.md](docs/WEB-UX.md) |

The LG/Samsung TV app ships inside this server (`TV_DIR` in `app/main.py`, `COPY apps/tv-web/www` in the `Dockerfile`).

---

## 🔧 The details

A private movie and TV hub for your NAS. Browse real title metadata, save a watchlist,
find releases through your connected indexes, and play the files in your own library.

## What it does

- A cinematic home screen with editorial movie and TV collections, real artwork and a title spotlight.
- One Play button on every title: library copies play at once; anything else opens the player, fetches the
  recommended version and starts by itself once the beginning has arrived. File sizes and versions stay under
  "Choose a version". Optional per account, "Ready before you press Play" fetches the opening of My List titles and
  next episodes ahead of time so they start at once.
- Real-user flow and whole-movie continuity tests (`tests/e2e/`), results and the bugs they found:
  [docs/CONTINUITY.md](docs/CONTINUITY.md).
- Movie and TV search powered by Cinemeta, without an API key. Genre filtering and sorting by rating,
  year or title. Home selections are handpicked, not live popularity charts.
- Full title pages with synopsis, cast, directors, ratings, trailers and TV episode lists.
- Every screen is a link: the URL holds the page, its filters, sort and page number, and the open title
  or player (`#/movies?genre=Drama&page=2&title=movie/tt0133093&watch=4512`; short forms
  `#/title/movie/{id}` and `#/watch/{media id}` open over Home). Back closes the title sheet or player
  and nothing else, Forward reopens it, and a reload or a shared link restores it; a player reopened
  from a link waits at the resume point instead of starting by itself. Filter changes replace the
  current history entry, so they never add Back steps. Implementation and tests: `parseHash`/`route()`
  in `app/static/app.js`, `tests/routes.cjs`.
- Follow a TV show: new episodes download automatically in your chosen quality (720p/1080p/4K, optional size
  cap), missing ones on request; the episode list marks new, queued and missing episodes, and Home has a New
  episodes row. See [docs/FOLLOW-SHOWS.md](docs/FOLLOW-SHOWS.md).
- Per-account My List (search, filter, sort, edit/remove with undo) and Continue watching, with a
  remove control; resume positions are saved on the NAS for each account.
- One shared library for every account, with each download attributed to the account that added it
  ("Added by" on library items, title pages and downloads, plus an Added-by library filter).
- Administrator Accounts page: create members, reset passwords, disable/enable, sign out devices,
  delete accounts, per-account insights (downloads and size, watching, finished, watch time, list
  size, devices, last seen) and an activity log of downloads added/removed and account changes.
- A local video/audio library, background indexing, sidecar posters, and seekable browser playback.
- Jackett/Prowlarr Torznab connections and imported magnet lists, searchable directly from a title.
- qBittorrent download management, explicit download confirmation, storage reserve checks and audit history.
- Session authentication, CSRF protection, source URL validation and bounded metadata responses.

Metadata discovery and torrent discovery are separate. A movie in the catalog is not a promise
that it exists in your library or connected indexes. Nothing downloads until you request it.
A new install starts with one source, **Internet Archive** (public-domain films;
`CLEARSTREAM_PROVIDERS_ENABLED=internet_archive`); the Linux catalogs stay off. The others: [docs/SOURCES.md](docs/SOURCES.md).

## Run on a NAS

Requires Docker Engine with Compose v2. The steps are in [docs/SETUP.md](docs/SETUP.md). To put Clearstream's
folders on your NAS, copy `.env.example` to `.env` and set `CONFIG_ROOT`, `DATA_ROOT`, `DOWNLOADS_ROOT`,
`CACHE_ROOT`, `PUID`/`PGID` (the user that owns your share: `id` on the NAS) and `TZ`, then run:

```sh
docker compose up -d --build
```

The `init` service makes any missing folder and hands it to `PUID:PGID`. It never changes the owner of a folder that
already holds files: it names it, with the `sudo chown` that fixes it (`docker compose logs init`). Its private
folders (`config/clearstream` and the connectors' `data/secrets/…`) are set to 0700 when they already belong to
`PUID`, files or not. A folder it can't make or change (an NFS share with root_squash, say) is a warning, never a
reason for the app not to start. The downloads
folder is the exception to "missing folders are made": Compose refuses to start when `DOWNLOADS_ROOT` doesn't exist, so
an unplugged drive can't fill the system disk. (The default `volumes/downloads` comes with the repository.)

First-run account setup uses the token in
`volumes/config/clearstream/bootstrap-token`. Existing admin accounts are retained on upgrade.
An environment password hash overrides the database password; quote a scrypt hash with single
quotes in `.env` so Compose does not expand its dollar signs.

The app indexes `/downloads` and optional `CLEARSTREAM_MEDIA_DIRS` paths. The app's download
mount is read-only; qBittorrent writes files. Configure extra mounts in Compose to index other
NAS folders. **Library → Scan library** starts a rescan. MP4/WebM files the browser can decode are
streamed as-is. Other containers and incompatible audio are converted on the fly by the bundled
ffmpeg. H.264 video is only repackaged; HEVC Main/Main 10 is also copied when the browser reports
HEVC support, using the Apple-compatible `hvc1` sample entry. Unsupported audio (including TrueHD,
DTS and surround tracks) becomes stereo AAC-LC. Unsupported video falls back to H.264 encoding.
Converted playback uses segmented HLS: native playback on Apple browsers and the locally bundled
hls.js 1.6.13 (BSD-2-Clause, `app/static/vendor/hls.LICENSE`) on MediaSource browsers. A progressive
MP4 fallback remains for older clients. Resume/seek preserves matching audio/video preroll and reports
the preceding keyframe so the player can skip to the requested time without silent video. The first
manifest includes three segments to avoid exhausting the buffer after that skip. Segments live under
`CACHE_ROOT` (container `/cache`, override with
`CLEARSTREAM_CACHE_DIR`) and are removed when the player closes or goes idle. New downloads are
added with sequential download so files become readable from the start. Optional Jellyfin is
still available for other devices:

```sh
docker compose --profile jellyfin up -d
```

### Updating

From the checkout you installed from:

```sh
deployment/app-update.sh check      # is there a newer version? (restarts nothing)
deployment/app-update.sh update     # update, check it works, and go back by itself if it doesn't
deployment/app-update.sh undo       # back to the version before the last update
```

`update` only fast-forwards your checkout, and it refuses while you have local changes or the disk is short of
space. It keeps the running version as a rollback image, copies the database, and recreates only the app container
(never the VPN or qBittorrent). Then it checks that the app is healthy, that the sign-in page loads, that your
library hasn't shrunk, and that the app logs no new errors in its first minute. If any of that fails, it goes back
to the version before by itself and says so.

## Connect an index or import a list

Open **Sources** (the administrator's menu), enter a source name, then choose:

- **Torznab:** paste the complete API endpoint copied from Jackett/Prowlarr, without query
  parameters, and enter its API key separately. Use an address reachable from the app container;
  `localhost` inside a container refers to that container. Prefer HTTPS outside a trusted network.
- Lists are parsed locally; importing does not contact trackers or start downloads.

What each kind of source is, and which to pick: [docs/SOURCES.md](docs/SOURCES.md).

Saved connections persist in `/config/catalogs.json` with mode 0600. API keys stay server-side.
Searches expose only opaque tokens for torrent files; observed same-origin enclosure links are
eligible for retrieval, without following redirects. Magnets and info hashes are also supported.
Search again if an enclosure token expires or the app restarts. Redirected/off-origin torrent
links are intentionally rejected. Use the indexer's magnet support for those results.

Open a movie or show and choose **Find releases**. Episode searches include the season and episode.
You can edit the query, select a source and page through results. **Sources → Search your sources**
also supports browsing an imported list with an empty query. Downloads require confirmation and
permission to download and share the selected content.

## Data and architecture

- `app/entertainment.py`: validated Cinemeta metadata, editorial collections and persistent cache, with parsed
  titles kept in memory until their cache row changes.
- `app/routers/entertainment.py`: browsing, title details and watchlist API.
- `app/recommend.py`: per-account rotating hero, For you/Discover and Something different. Taste uses library,
  watched titles and My List, balanced with genre/decade diversity, seven-day repeat suppression and explicit Not
  interested feedback.
- `app/display.py`: what to call a library file on screen. The player header and Continue watching
  show the catalog title with the year or "S1 · E2 · Episode title" (and catalog artwork) instead of
  the file name; unknown files keep a cleaned name. `GET /api/media/{id}/display`.
- `app/routers/playback.py`: per-account playback positions and continue-watching API (`DELETE`
  hides an item from Continue watching but keeps its resume point; watching on brings it back).
- `app/routers/admin.py`: administrator account management, insights and the activity log.
- `app/attribution.py`: maps library files to the account whose download produced them.
- `app/providers/`: Torznab/magnet catalogs and optional legacy declarative adapters.
- `app/routers/torrents.py`, `app/qbit.py`: download validation and the qBittorrent boundary.
- `app/indexer.py`, `app/routers/media.py`: local media scanning and byte-range playback.
- `app/static/`: responsive vanilla JavaScript UI; no frontend build step or external fonts.

SQLite stores authentication, media, watchlists, resume positions and metadata cache in
`/data/clearstream.sqlite3`. Schema upgrades add tables without replacing existing data.
Watchlists and resume positions are per account (`user_watchlist`, `user_playback`); on the first
upgrade the previously shared rows are assigned to the administrator. Download submissions record
the submitting account and, once qBittorrent reports it, the download path, so files stay attributed
after the torrent is removed. Downloads added before account tracking show no owner. Member sessions
end when the account is disabled, deleted or its password is reset. Cached
metadata remains usable during upstream outages. The cache is bounded to 1,000 responses;
searches refresh after 30 minutes and details after 24 hours. First discovery loads metadata for
the editorial collection; later visits use the NAS cache. Back up config and data volumes.
Artwork and trailer links belong to their respective owners. Metadata is supplied by
[Cinemeta/Stremio](https://github.com/Stremio/stremio-addon-sdk).

Who can change a download (fixed after the 2026-11-17 live audit, where any member could pause or delete
anyone's download, files included): a download belongs to the account that last added it; Play joining
someone else's download doesn't count, and downloads from before account tracking belong to no one. Only
that account or the administrator may pause, resume or remove it (`403` otherwise), and Downloads hides
those buttons on other rows (`can_manage` in `GET /api/torrents`). Anyone may resume an unfinished
download, because Play on a title someone else's paused or ready-ahead download is fetching resumes it.
Deleting a finished download's files takes them out of the shared library, so only the administrator may;
the owner may still delete an unfinished download's partial data. `GET /api/torrents/submissions` shows a
member only their own history, without magnet links, URLs or hashes; the administrator sees everyone's.
`GET /api/sources/status` is administrator-only. The server publishes no API schema or explorer
(`/openapi.json`, `/docs` and `/redoc` return 404). A malformed `.torrent` upload returns `422` "This isn’t
a valid .torrent file." instead of a 500. Tests: `tests/test_download_permissions.py`,
`tests/download_permissions.cjs`.

SQLite runs in WAL mode with `synchronous=NORMAL`. Library scans read the disk first and write in one short
transaction, and the per-request "last seen" update is skipped rather than failing the request when another writer
holds the lock. A download that finishes triggers a library scan on the next Downloads or title-status poll, so Play
appears within seconds instead of at the next 15-minute scan. The recommended release follows four plain rules
(watchable language, 5+ seeders, best resolution up to 1080p, smallest file). Measurements from a full remote user
flow and the remaining gaps are in [docs/PERFORMANCE.md](docs/PERFORMANCE.md), with the [2026-11-17 backend
fixes](docs/PERFORMANCE.md#backend-speed-and-catalog-fixes-live-audit-2026-11-17) (parsed-metadata index, a thread
pool for long jobs, a qBittorrent circuit breaker).

Legacy JSON adapters remain available for explicitly configured sources using
`CLEARSTREAM_PROVIDERS_ENABLED`; they are independent of movie/TV discovery.

## Tailscale

To expose Clearstream only inside your tailnet, choose a free HTTPS port without replacing
existing Serve routes:

```sh
tailscale serve --bg --https=8451 http://127.0.0.1:8000
```

Use the hostname returned by Tailscale. Existing sessions and admin credentials work through
that address. Readiness is at `/readyz`, liveness at `/healthz`. Use a secure cookie setting when
serving exclusively over HTTPS. Do not expose the qBittorrent Web UI publicly.

## Development checks

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
.venv/bin/ruff check app tests
.venv/bin/mypy app
node --check app/static/app.js
```

Tests use temporary volumes and mocked metadata/qBittorrent responses. They never download real torrents.

## FlareSolverr (optional)

Clearstream itself never calls FlareSolverr, and the default stack doesn't start it. It is there for a Jackett or
Prowlarr you run yourself on Clearstream's `backend` network, at `http://flaresolverr:8191`, with no host port.
Start it with `docker compose --profile flaresolverr up -d`. The stack ships no Jackett: until day 32 this README said
it did.

### Responsive browsing and updates

The UI reuses bounded in-memory catalog/detail results for five minutes and watchlists
for one minute, deduplicates simultaneous requests, and clears its cache on sign-out.
Home shelves render independently; title dialogs show a preview immediately and load
full episode details on demand. A title's actions wait for what you have: Play is a skeleton
until `GET /api/entertainment/availability/...?library=true` (the database, plus at most half a
second for qBittorrent) says what's in the library; download status follows with the full answer. A
press shows "Starting…" at once. When every source fails, the sheet and Play say the sources
aren't answering, with Try again, instead of "not found"; `GET /api/system/status` reports
`sources.failing` alongside `qbittorrent`, and the header shows a warning badge while either is
down. Catalog responses omit episode lists. Server metadata
is persisted in SQLite and served immediately when stale while a single background
refresh runs per title. SQLite cache work runs outside the async request loop.
HTML/CSS/JavaScript and JSON use gzip; media streams bypass compression.
The application shell includes a content-derived asset version, so rebuilding and
restarting the app automatically invalidates old frontend assets:

```sh
docker compose build app
docker compose up -d --no-deps app
python3 deployment/prune-images.py   # old untagged Clearstream images; keeps 2 and every image in use
```
