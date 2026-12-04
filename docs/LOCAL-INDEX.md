# Local index first

Current deployment route (2026-11-29): `http://gluetun:3333/torznab/api`. Bitmagnet shares Gluetun's VPN
network namespace; `bitmagnet` is not a DNS alias on `clearstream_backend`. The app default, sample environment
and managed Compose now use the namespace owner's service name. See the
[day-28 downloads P0 record](days/day28-downloads-p0.md) for evidence, validation and the parent-only
configuration rollout using the currently deployed image. That rollout is separate from any app/UI release.

Status: built 2026-11-20 on branch `feature-branch` and deployed with
a0f5691 (2026-11-20 19:46 UTC). Round 3 (2026-11-21) diagnosed the slow cold typed queries ("Cold typed queries"
below), made typed search share the local answer cache, and added load limits for "Check again" and hover prefetch
("Load limits"); those are on the branch, not yet deployed.

## Purpose

Getting a movie or series that isn't in the library was slow:
- Season-pack plans averaged 21.5 s (max 45 s in the sandbox, 30 s live).
- The version chooser waited 12–50 s for every source.
- Typed search hit its 20 s cap.

All of it went through Rackett, which fans out to Bitmagnet and to slow public sites (1337x, eztv, unit3d…) with a
120 s request timeout. Bitmagnet, the NAS's own DHT index of about 2M torrents, has nearly everything the family
asks for, and answers in milliseconds once its Postgres is warm.

Clearstream now asks Bitmagnet's own Torznab first, directly on the Docker network. Its answer is shown at once.
The public sources run only to top it up.

## Design

**Provider.** `app/providers/catalog.py`, `LocalIndexProvider`, is a `CatalogProvider` with `local = True`.
- It is built by `build_registry()` from settings, not from `catalogs.json`. Its id is `catalog_local_index`, so
  `/api/torrents/from-result` and `/warm` find it like any other source.
- Results carry magnets (Bitmagnet publishes info hashes, no `.torrent` links).
- Adult items are always dropped, whatever was asked (docs/FAMILY-SAFE.md). Bitmagnet files them under category 8000
  with `<category>xxx</category>`, not Torznab's 6000–6999, so the old 6000-only rule missed them all until day 32.
- Each answer is kept for 5 minutes and in-flight queries are shared (`LOCAL_ANSWER_SECONDS`, in `_torznab`).
  Every episode of a season asks the same query, so a plan's episode lookups cost nothing after the season lookup.
  Release lookups (`find`) and typed searches (`search`) both go through it (round 3; typed search used to bypass
  it). A typed search that outlived its budget and fell back to the public sources keeps running, and the same
  search again is answered from it at once. Failures are never kept. The key is the exact query, page and limit.
- `busy()` counts the queries in flight. Hover prefetch waits while it is busy ("Load limits").
- `mirrors(indexer)` recognises the same index behind an aggregate: Rackett's "Bitmagnet" indexer, matched by id
  or name against `CLEARSTREAM_LOCAL_INDEX_MIRRORS`.

**Release lookups.** `app/watch.py`, `Search._local_first` / `_top_up` / `_query_local`.
- The local index is asked alone, by IMDb id:
  - movies: `t=movie&imdbid=`;
  - shows: `t=tvsearch&imdbid=`, plus `&season=` for a season or an episode.
  - An episode is asked for with its whole season, because Bitmagnet's `ep` filter returns only packs. One answer
    then carries the single files and the season packs.
  - A full page (100) reads a second one.
  - If nothing linked to the id matches, one query by name follows. Unclassified torrents only have a name.
- The answer is judged by the same `match_release` rules as every other source: title, year, IMDb id, season and
  episode, cams, languages.
- When the local answer has `LOCAL_ENOUGH` (3) viable releases, the lookup is complete and the public sources are
  not asked.
  - Viable means verified, not a cam, shared by at least 1 peer, and in English or the title's original language.
  - For a movie or an episode, only single files count.
  - The answer says `more: "available"`; "More versions" (`more=true`) asks the public sources.
- **Thin, failed or slow.** The public sources start in the background when the local index:
  - answered with fewer than 3 viable releases;
  - failed;
  - hasn't answered within its budget (`CLEARSTREAM_LOCAL_INDEX_BUDGET_SECONDS`, 2 s);
  - is `down` by the shared health model, in which case it isn't waited on at all.

  The answer says `more: "searching"` and fills in as they answer. A slow local answer still lands when it arrives.
- **No double query.** Rackett's Bitmagnet indexer is left out of the top-up unless the local index failed or is
  down. If the local index fails after the top-up started without it, the mirror is asked then.
- **Prefetch.** `prefetch=true` asks the local index only. If its answer was thin, the next real lookup tops it up
  (`public = "deferred"`).
- **Settled answers.** `settled` (used by the plan) returns as soon as the local index found anything viable. It
  doesn't wait up to 15 s per lookup on the public sources.
- **Errors.** A local-index failure is kept out of `errors` once the public sources stood in, so members don't
  read "some sources didn't answer". It stays in `queries` for the admin's diagnostics.
- New answer fields:
  - `more`: `"searching"` | `"available"` | null.
  - `local`: `"answered"` | `"failed"` | null.
  - `confident`: the Recommended release has 5+ peers, is matched by IMDb id or a strong name match, is in an
    understood language, names no other year, and isn't a cam.

**Completion plan.** `app/routers/library.py`, `completion_plan`.
- Lookups use `settled=True`.
- After the per-season lookups, the whole-show lookup is read again. A series pack its public top-up found
  meanwhile still beats per-season packs.

**Typed search.** `app/routers/search.py`, `/api/search`.
- The local index gets its budget first. If it answers with results, they are returned alone (`scope: "local"`,
  `more: true`), and the web app asks `scope=public` for the rest, added in place.
- Otherwise the public sources run as before, with the local index joining them if it is still answering. Results
  are de-duplicated by info hash.
- A search without a media type sends Bitmagnet no category: it returns nothing when the category list includes
  7000 (checked live). Adult items are dropped by the family filter instead (docs/FAMILY-SAFE.md).

**Health.** The local index uses the existing model (`CatalogProvider.health()`: ok / slow / failing / down,
CATALOG.md "Source health"). Its `slow` threshold is the 2 s budget, not 10 s.
- `/api/catalogs` lists it first with `local: true`. Connections shows "Local index, asked first · Working". When
  it's slow, failing or down, Connections adds that lookups don't wait more than 2 s for it.
- `PUT` and `DELETE` on its id are refused (409).
- The header badge leaves it out (`system.source_health`): falling back is not an outage.

**Web.** `app/static/app.js`; details in WEB-UX.md.
- Hover or focus intent and title-sheet open prefetch through `warmReleases`.
- The chooser shows "More versions may still appear." while the top-up runs, and a **More versions** button when
  the public sources weren't asked.
- Get & play's rights question is the one confirm, naming the version: "You’ll get: Full HD 1080p · Blu-ray ·
  4.1 GB · Choose another version". While the copy is fetched, the player offers **Choose a different version**.
- The rights attestation is unchanged: it is still asked, and still remembered per account per device
  (`clearstream.rights.<username>`). The chooser's Download dialog starts with the box ticked once that account
  attested.
- The admin keeps every detail: release names, sources, the "How these were matched" diagnostics, and manual
  search.

## Load limits (round 3)

**"Check again" (`refresh=true`).** Checked 2026-11-21. A refresh never skipped the local index: its 5-minute
answer cache still answers, so Bitmagnet is not asked again. A refresh did skip the lookup cache, though. On a thin
local answer (or with `more=true`), every click started a new public top-up across every indexer. The only bound
was the general read limit (600 requests a minute per session).
- Now `app/routers/entertainment.py`, `refresh_allowed`, honours a refresh 4 times a minute per title
  (`REFRESH_PER_TITLE`) and 10 times a minute per user (`REFRESH_PER_USER`), both each member's own since day 27, and
  30 times a minute for the whole household (`REFRESH_PER_SERVER`). The per-title cap used to be shared by all
  users, so one member's presses refused another's (docs/SECURITY.md "Day 27: the manifest's debt").
- Past that, the refresh is answered like a normal lookup: the one in flight, or the cached answer. Members see the
  same list again, never an error.
- Typed search has no refresh path. `scope=public` asks only the public sources. That is the follow-up the web app
  sends after a local answer, and it is bounded only by the read limit, as all typed searches were before the local
  index.

**Hover prefetch (`prefetch=true`).** A dwell on a card sends one local-only lookup, which can cost one Bitmagnet
query. It is capped at three levels.
- **The client** (`warmReleases` in `app/static/app.js`): at most 2 dwells are warmed at once
  (`PREFETCH_CONCURRENT`), and at most 20 release prefetches go out a minute (`PREFETCH_PER_MINUTE`). Past that, a
  dwell does nothing. Opening the title sheet still starts its lookup, so nothing is lost but the head start.
- **The server** (`prefetch_refused`): 30 a minute per user (`PREFETCH_PER_USER`), 120 a minute for the whole
  server (`PREFETCH_PER_SERVER`). No prefetch starts while the local index already has 3 queries in flight
  (`PREFETCH_BUSY`), so real lookups always come first.
- **A refused prefetch** gets `{"prefetch": "skipped", "retry_after": s, "complete": false}` (200, nothing
  started). The client then forgets that card, so a later dwell may try again.
- Prefetches never reach the public sources (unchanged). The sliding windows use the app's existing in-process
  `RateLimiter` with their own keys (`prefetch:user:…`, `prefetch:server`, `refresh:title:…`, `refresh:user:…`).

## Cold typed queries (round 3 diagnosis, 2026-11-21)

**Symptom.** Measured from production after the deploy: a typed Torznab search Postgres hadn't run recently took
6.9 s ("planet earth 2006"), 4.85 s ("the bear s02") or 0.64 s ("dune part two 2024"). Repeats took 0.04–0.08 s.
Past the 2 s budget, typed search fell back to the public sites.

**Cause: TOAST reads, not the plan or Bitmagnet.** Bitmagnet v0.10.0 runs this for a Torznab `t=search` (caught in
`pg_stat_activity`; `pg_stat_statements` is not installed):

```sql
SELECT *, ts_rank_cd(torrent_contents.tsv, $1::tsquery) AS _order_0 FROM "torrent_contents"
WHERE torrent_contents.tsv @@ $2::tsquery ORDER BY "_order_0" DESC LIMIT $3
```

The tsquery is the words joined with `&`. `EXPLAIN (ANALYZE, BUFFERS)` of a cold "doctor who 2005", with
`pg_statio_user_tables` read before and after:

| Step | Time | Reads |
| --- | --- | --- |
| Bitmap index scan on `torrent_contents_content_type_tsv_idx` (387 matches) | 5 ms | 529 hits, 0 reads |
| Bitmap heap scan + `ts_rank_cd` over the 386 rows | 896 ms | heap all hits; 45 TOAST blocks + 3 TOAST-index blocks read |
| Top-N heapsort (69 kB) | <1 ms | none |
| Same query through Torznab, warm | 82 ms end to end | none |

- The plan is fine: the GIN index finds the rows in milliseconds, and the sort is an in-memory top-N heapsort.
- `ts_rank_cd` needs each matching row's whole `tsv`. A multi-file torrent's `tsv` (every file name: season packs,
  box sets) is larger than about 2 kB, so Postgres stores it out of line in `torrent_contents`'s TOAST table
  `pg_toast.pg_toast_16639`. That is about 5 % of rows (183 of 3,694 sampled).
- The prewarm list (`/home/user/bitmagnet/prewarm-search.sh`) holds the heap and the indexes, 100 % cached.
  The TOAST table (401 MB) was 2 % cached and its index (5.5 MB) 96 %. The script only lists relations in `public`,
  and TOAST lives in `pg_toast`.
- Every TOAST block is a random read from the ntfs-3g image on the film HDD (about 20 ms each). A query whose
  matches are mostly packs reads many of them: a cold "house of the dragon" read 454 TOAST blocks in 2.41 s.
  Series and documentary queries ("the bear s02", "planet earth 2006") are slow; a single-file movie query
  ("dune part two 2024") is not.
- Bitmagnet's own work outside Postgres is small: the same query took 82 ms through Torznab once warm. The crawler's
  concurrent writes to the same disk (`torrent_files` inserts waiting on `DataFileRead`, a 4.4 s insert in the log)
  make each miss slower, but they are not the cause.

**Fix (Bitmagnet side, for the lead to apply).** Add the TOAST table and its index to `prewarm-search.sh`. In the
relation query, list them by lookup rather than by name, since the TOAST name follows the table's OID. Then use
`oid::regclass`, which is schema-qualified only when needed, instead of `'public.$rel'`:

```bash
# Relations read by Torznab movie/tvsearch/search requests (captured from the statement log on 2026-11-20), plus
# torrent_contents' TOAST table and index (2026-11-21): ts_rank_cd reads the out-of-line tsv of every multi-file
# match, so cold series searches read 45-454 scattered TOAST blocks (0.9-2.4 s; docs/LOCAL-INDEX.md in clearstream).
...
"${PSQL[@]}" -F ' ' -c "SELECT oid::regclass, pg_relation_size(oid)/8192 FROM pg_class WHERE relname IN ($list) AND relnamespace='public'::regnamespace
  UNION ALL SELECT t.oid::regclass, pg_relation_size(t.oid)/8192 FROM pg_class c JOIN pg_class t ON t.oid = c.reltoastrelid WHERE c.relname = 'torrent_contents' AND c.relnamespace = 'public'::regnamespace
  UNION ALL SELECT i.indexrelid::regclass, pg_relation_size(i.indexrelid)/8192 FROM pg_class c JOIN pg_index i ON i.indrelid = c.reltoastrelid WHERE c.relname = 'torrent_contents' AND c.relnamespace = 'public'::regnamespace" |
while read -r rel blocks; do
  ...
    echo "SELECT pg_prewarm('$rel'::regclass, 'buffer', 'main', $b, $(( e - 1 ))) \\g /dev/null"
```

The `echo` line is the script's own line, with only `'public.$rel'` changed to `'$rel'`.
- The relation query was checked read-only. It returns `pg_toast.pg_toast_16639 51375` and
  `pg_toast.pg_toast_16639_index 705` alongside the public relations.
- The working set grows from 2.7 GB to 3.1 GB of the 4 GB `shared_buffers`. That leaves about 0.9 GB for the
  crawler's churn. Autoprewarm already reloads whatever is in the buffers after a restart.
- The first pass after the change reads about 400 MB from the film HDD in 32 MB chunks, pausing as long as each
  read, so it takes a few minutes. Run it when nobody is watching. Later passes are hits.
- Also update the compose comment's "~2.7 GB" to "~3.1 GB".
- Expected result: a cold typed query then costs what a warm one does, 0.04–0.1 s, because the cold run's only extra
  reads were TOAST blocks. Check after the next pass with `SELECT toast_blks_read FROM pg_statio_user_tables WHERE
  relname = 'torrent_contents'`: it should stop growing while searches run.
- If `torrent_contents` ever outgrows the buffers, the alternatives are a larger `shared_buffers` (the host has
  32 GB, about 15 GB available) or moving the database off the film drive (`deployment/move-bitmagnet-db.sh`).

**Applied 2026-11-21 06:05 UTC** by the lead.
- **Script change:** exactly the change above. The previous script is
  `/home/user/bitmagnet/prewarm-search.sh.before-toast-20261121`, and the compose comment and README.txt there
  now say ~3.1 GB.
- **First pass:** it ran when nobody was watching and took 136 s. Later passes take 0–1 s.
- **Cache:** `pg_buffercache` shows `pg_toast_16639` 100 % cached.
- **Five searches Postgres had not run** ("house of the dragon s01", "the wire season 3", "blue planet ii",
  "succession s04", "band of brothers"): 0.02–0.11 s through Torznab from the app container, against 0.6–6.9 s
  before.

**App side (done).** Typed search now shares the local answer cache ("Provider" above). A cold query that misses the
budget still falls back, but its answer is kept when it lands, so the same search again (paging back, re-submitting,
the next family member) is local and instant. The app cannot avoid the TOAST reads: the ranking is Bitmagnet's, and
Torznab has no option to search without it. Typed search without a media type can't narrow by category either,
because Bitmagnet answers nothing when the list includes 7000.

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `CLEARSTREAM_LOCAL_INDEX_URL` | `http://gluetun:3333/torznab/api` | Bitmagnet's Torznab through its VPN namespace. Empty turns the local index off. |
| `CLEARSTREAM_LOCAL_INDEX_NAME` | `Local index` | Name on Connections and in the admin's diagnostics. |
| `CLEARSTREAM_LOCAL_INDEX_BUDGET_SECONDS` | `2` | Wait before the public sources start anyway; also the "slow" threshold. |
| `CLEARSTREAM_LOCAL_INDEX_TIMEOUT_SECONDS` | `20` | Longest one local query may run. A late answer still lands. |
| `CLEARSTREAM_LOCAL_INDEX_MIRRORS` | `bitmagnet` | Comma-separated ids or names of the same index behind an aggregate (skipped while it answers). |

The app and Gluetun are on `clearstream_backend`; `gluetun` resolves to the namespace in which Bitmagnet listens
on port 3333. This replaces the earlier, now stale `bitmagnet-web` alias assumption. Do not pin the container IP
or change Bitmagnet's VPN/network mode. `CLEARSTREAM_LOCAL_INDEX_MIRRORS=bitmagnet` identifies the aggregate's
indexer, not a hostname, and stays unchanged.

Compose passes the URL explicitly so even an older image gets the reachable endpoint. Its interpolation uses
`${CLEARSTREAM_LOCAL_INDEX_URL-http://gluetun:3333/torznab/api}`: an unset variable gets the default, an empty
variable disables the provider, and a custom URL is preserved. For another topology set an explicit reachable
Torznab endpoint. Existing private deployment files must receive the explicit setting too; updating source
defaults alone cannot change an already running image. See the P0 record before applying production changes.

## Measurements (2026-11-20)

**Setup.**
- Sandbox `clearstream-fastsearch-sandbox`: image `clearstream-nas:fastsearch-sandbox[-before]` built from this
  worktree, on `clearstream_backend`, with copies of the production DB and `catalogs.json`, a fresh admin,
  `CLEARSTREAM_QBIT_URL=http://127.0.0.1:9`, and no library media mounted.
- A sidecar in the sandbox's network namespace serves 127.0.0.1:9 as an empty qBittorrent that refuses every change
  (plans need download status; nothing can be added).
- In the after run, the local index went through a pass-through that starts at most one Bitmagnet request per
  second (coordinator rule while the family was watching) and logs Bitmagnet's own times.
- The client polls exactly like the chooser (`wait=1.5`, then `wait=4`). A plan is `GET /plan` for the whole
  series.
- "Get & play ready" is when `releaseChoices` would stop waiting: a recommended, well-shared, browser-friendly
  copy, or every source done.
- The before run is commit 37d997d. Bitmagnet's tuning finished around the time of the before run.

| Title | First choices (s) | Get & play ready (s) | All sources done (s) | Plan (s) | Plan covers |
| --- | --- | --- | --- | --- | --- |
| Inception | 1.5 → 0.1 | 12.0 → 0.1 | 12.0 → 0.1 | | |
| Hollowmere | 1.5 → 0.3 | 5.6 → 0.3 | 13.1 → 0.3 | | |
| Arrival | 5.6 → 1.0 | 12.5 → 1.0 | 12.5 → 1.0 | | |
| Mad Max: Fury Road | 1.5 → 0.1 | 5.6 → 0.1 | 12.7 → 0.1 | | |
| The Grand Budapest Hotel | 1.5 → 0.0 | 12.4 → 0.0 | 12.4 → 0.0 | | |
| Whiplash | 1.5 → 0.6 | 5.6 → 0.6 | 12.7 → 0.6 | | |
| Spirited Away | 1.5 → 0.1 | 25.2 → 0.1 | 25.2 → 0.1 | | |
| Kilnfire | 1.5 → 0.2 | 5.6 → 0.2 | 12.4 → 0.2 | | |
| The Wire (S01E01) | 9.6 → 0.2 | 38.0 → 0.2* | 38.0 → 0.2* | 15.0 → 0.8 | 60/60 → 60/60 |
| Kestrelyn | 5.6 → 0.2 | 5.6 → 0.2 | 51.1 → 0.2* | 30.1 → 2.8 | 5/5 → 5/5 |
| Fleabag | 1.5 → 0.1 | 1.5 → 0.1 | 26.4 → 0.1* | 15.0 → 0.9 | 12/12 → 12/12 |
| Band of Brothers | 5.7 → 0.1 | 37.0 → 0.1* | 37.0 → 0.1* | 15.0 → 1.0 | 10/10 → 10/10 |
| Succession | 5.6 → 0.1 | 25.7 → 0.1 | 35.5 → 0.1* | 45.1 → 4.9 | 39/39 → 39/39 |
| Hallowmark (19 owned) | 1.6 → 0.3 | >90 → 0.3 | >90 → 0.3 | 0.1 → 0.1 | nothing missing |
| Dark | 9.8 → 1.2 | 44.5 → 1.2* | 44.5 → 1.2* | 15.1 → 15.8 | 26/26 → 26/26 |
| Mindhunter | 1.6 → 0.1 | 17.6 → 0.1 | 27.5 → 0.1* | 15.0 → 1.0 | 19/19 → 19/19 |

**Summary.**
- Medians: movies, first choices 1.5 → 0.14 s and Get & play ready 8.8 → 0.14 s. Series episodes, first choices
  5.6 → 0.15 s.
- Completion plans: mean 21.5 → 3.9 s, median 15.0 → 1.0 s, max 45.1 → 15.8 s, with the same coverage.
- A warm repeat of any lookup answers in 7–74 ms.
- In the after run, Bitmagnet itself answered every id query in 5–70 ms (sidecar log).
- The remaining 0.3–1.2 s on some titles is the existing namesake check (Cinemeta lookups for same-name titles,
  `ReleaseFinder._ambiguous`). Judging waits on it in both paths.

\* These numbers include a public top-up, because the local answer was thin for that episode: no single-episode
files, or nothing linked to the id ("Dark"). In the after run those top-ups were mostly answered from Rackett's own
result cache, filled by the before run 25–40 minutes earlier. They show the flow works, not how fast the public
sites are. Without the cache they take as long as before (12–50 s), but they no longer hold the first answer. The
first-choices column and the plans come from the local index.

"Dark": Bitmagnet links none of its torrents to tt5753856. The name query finds 100 unrelated "Dark" releases, so
the plan falls back to the public sources and takes as long as before.

**Typed search** (`/api/search`, page of 24):

| Query | Before (live, CATALOG.md) | After | Answered by |
| --- | --- | --- | --- |
| sintel | 20.0 s, 0 results | 0.10 s, 6 | local |
| big buck bunny | not measured | 0.19 s, 12 | local |
| the general 1926 | not measured | 0.84 s, 12 | local |
| night of the living dead 1968 | 20 s, 0 results | 22.0 s, 23 | fallback: a cold full-text query took over 2 s; local and public merged |

**Browser check** (Playwright, sandbox, admin, 1440 px, "The Return of the King", not in the library): no page
errors.
- Get & play's wait hint was ready 0.58 s after the sheet opened, and the chooser filled in 0.14 s.
- **More versions** was offered.
- The first-time rights dialog read "You’ll get: Full HD 1080p · Blu-ray · 4.1 GB · Choose another version".

## Tests

- `tests/test_local_index.py` (12):
  - a good local answer comes first and the public sources wait for "More versions";
  - a thin answer is topped up without asking Bitmagnet twice;
  - the local index down falls back to today's path, mirror included, with health `down` on Connections;
  - a slow local index doesn't hold the first answer (fallback after the budget, mirror skipped, health `slow`);
  - prefetch is local-only and the real lookup tops it up;
  - a good prefetch is the answer;
  - member labels carry no release names, groups or indexers, with one entry per info hash;
  - typed search: local first, `scope=public` skips the mirror, fallback when down;
  - Connections lists the local index and refuses replacing or removing it;
  - the completion plan comes from the local index while a public source stalls 8 s;
  - the original language counts as understood ("Dark").
- `tests/test_search_load.py` (8, round 3):
  - a late local answer answers the same typed search again from the cache (one Bitmagnet query, under 0.4 s);
  - the cache is per exact query (typed search pages and release lookups don't share answers);
  - 7 "Check again" clicks on a thin answer start 4 public top-ups, not 7, and the local index is asked once;
  - "Check again" is capped per user across `more=true` too;
  - hover prefetch is capped per user and server-wide, and the real lookup is never refused;
  - no prefetch starts while the local index has 3 queries in flight;
  - neither prefetch nor refresh skips the local index or its cache.
- `tests/hover_prefetch.cjs`: a dwell asks the local index only (`prefetch=true`), once.
- `tests/search_prefetch_caps.cjs` (4, round 3): sweeping 40 cards sends 20 release prefetches; at most 2 dwells
  warm at once; a skipped prefetch is retried by a later dwell; opening the sheet is never capped.
- `tests/press_play.cjs`: a confident answer makes the rights question the one confirm, naming the version, with
  another version one click away; without one the question is unchanged.
- `tests/conftest.py` turns the local index off for every other test (`local_index_url=""`).

## Limits and next steps

- **Thin episodes still wait on the public sites.** Get & play on an episode the local index has only in packs
  still waits for the public top-up, because Play needs a single-episode file. Playing one episode out of a local
  season pack (select one file in qBittorrent) would remove that wait.
- **Namesake check (fixed in round 4).** It cost up to about 1.5 s on the first lookup of a title with same-name
  films, such as "Hollowmere" or "Arrival". `ReleaseFinder._ambiguous` now keeps its verdict per `(kind, id)` for a
  day, never keeping one that came from a failure. Details are in [GET-AND-PLAY.md](GET-AND-PLAY.md) "Round 4".
- **Health is in memory**, like every source's: "Not checked since restart" after a deploy.
- **Unlinked titles.** Bitmagnet's id links depend on its classifier. Titles it never linked fall back to a name
  query, and then to the public sources ("Dark").
- **Hover prefetch load.** Capped since round 3 ("Load limits"). The caps are first guesses: 20 a minute per tab,
  30 per user and 120 for the server. A refused prefetch costs nothing but the head start.
- **Production defaults.** The 2 s budget and `LOCAL_ENOUGH = 3` are first guesses from 16 titles. Watch
  Connections after deploy.
- **Cold typed queries.** Diagnosed in round 3: TOAST reads ("Cold typed queries" above). The fix is a two-line
  change to Bitmagnet's prewarm script, which this repository doesn't own. Until it is applied, cold series
  searches still take 1–7 s and fall back to the public sources, and repeats are now answered from the cache.

## Day 30: what Bitmagnet knows about a copy's swarm

The Riptide × Bitmagnet team, 2026-12-03 ~16:00 UTC, answering the owner's "working in tandem with bitmagnets dht
indexer". Production's database was read **read-only** (`SET default_transaction_read_only = on`, `docker exec
bitmagnet-postgres psql`, no writes, nothing restarted). Hash prefixes only. Evidence:
`~/.local/state/clearstream/riptide-bitmagnet-d30/` (`q.sql`, `bm-ages.txt`, `tried-copies.jsonl`, `ages.py`). The
engine half (a DHT that starts warm) is in [OPENING-ENGINE.md "Day 30"](OPENING-ENGINE.md).

**What Bitmagnet v0.10.0 stores per info-hash** (all 18 tables of the `public` schema):
- **Existence and metadata:** `torrents` (name, size, files), `torrent_files`, `torrent_pieces`, the classifier's
  `torrent_contents` and `torrent_hints`, and tags.
- **Swarm size, once:** `torrents_torrent_sources` (and a copy in `torrent_contents`) has `seeders`, `leechers`,
  `created_at` and `updated_at`. These are its DHT crawler's BEP 33 scrape estimates. 2,694,803 hashes, all from
  source `dht`; 2,566,709 (95 %) have a seeder count, 3 on average.
- **Last seen: in effect, only first seen.** 206,642 (7.7 %) were ever scraped again (`updated_at` more than an hour
  after `created_at`). 82,997 were touched in the last 24 h and 501,701 in the last 7 days. The crawler scrapes a hash
  again only when it meets it again after 30 days (`dht_crawler.rescrape_threshold` 720 h, the default, read with
  `bitmagnet config show`).
- **Peer addresses: none.** No table has an address or port column. The crawler meets peers only to fetch a
  torrent's metadata and keeps none of them.

**What that makes possible for a press:**

| Option | Verdict | Evidence |
|---|---|---|
| (a) seed a new press with known-live peers | **Not possible** | no peer address is stored anywhere |
| (b) rank copies by Bitmagnet's seen-alive data | **Already done for the part with a signal; the rest has none** | see below |
| (c) nothing useful | **Nothing new for a press today** | (a) and (b) |

- **The seeder counts are already Riptide's input.** Every copy of the re-measures' lookups came from
  `catalog_local_index` (Bitmagnet's Torznab), and its `seeders` feed the copy rank (`app/providers/catalog.py`
  reads them; `app/releases.py` `_play_key` and `_far_healthier` rank by them). In 415 of 483 tried copies the app's
  count equals the database's. That count does carry a signal: the copies that won had a median of 33 seeders,
  against 19 for those that didn't.
- **The scrape time carries no signal.** Across 483 tried copies from the day-27 to day-30 re-measures
  (`getplay-*/results.jsonl`), the share that won by how long before the press Bitmagnet last scraped them:

  | Last scraped | Copies | Won |
  |---|---|---|
  | under 3 days | 29 | 72 % |
  | 3-14 days | 78 | 62 % |
  | 14 days or more | 308 | 68 % |

  The other 68 were scraped again after their press, so they are left out. Winners' median scrape age was 19.3 days,
  against 19.6 days for the rest.
- **The 8384 S1E3 failure** (13:57, GET-AND-PLAY's day-30 re-measure): all 8 offered copies were scraped once, at
  discovery, 5-35 days before the press. The 49-seeder copy that was never tried had the oldest count (10-29), and the
  13-seeder lead's dated from 11-05. No Bitmagnet field marks the 49-seeder copy as more alive. Play's tries need a
  rule instead: after two copies die at metadata, try the best-seeded remaining copy. That is the Riptide r5 team's
  change (Play's copy tries, `app.js` `PLAY_MAX_COPIES`). A freshness weight, if Bitmagnet ever had fresh data, would
  plug in where `app/providers/catalog.py` reads `seeders`, before `_play_key`.
- **No prototype was built** (the brief's condition, "clearly cheap and safe", isn't met: there is no data to rank
  by).

**What would give a press fresher swarm data (not done; each is its own decision):**
1. A live scrape of the lookup's top copies through the engine's curated trackers (one UDP packet holds many
   hashes), at lookup time. The warms already announce the top copies, so the trackers learn nothing new. It needs
   the engine's API and a privacy review: the same hashes, the same trackers, presence-level timing at most.
2. Lowering Bitmagnet's `rescrape_threshold` from 30 days: a production change to Bitmagnet's settings, with more
   crawler traffic for 2.7 M hashes, most of which no one will press.
