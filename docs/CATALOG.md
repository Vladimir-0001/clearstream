# Catalog and search: round-2 fixes

This doc covers the catalog team's fixes from the round-2 live audit (2026-11-20), and rounds 3 and 4 below
(round 4: Browse from Cinemeta's popular lists, admin "Wrong artwork"). It explains why each change
was made, the API fields other code depends on, and the tests that cover them. The cross-team interfaces
are listed under "Contracts" below.

## Search sources: Rackett recommended (2026-12-07)

Rackett, the maintainer's own Torznab proxy, is now the recommended indexer in the README, the Sources page and the
first-run guide, as one calm line beside the generic Torznab form. Search, release lookups and the local-index-first
order below are unchanged: Rackett is one more Torznab feed to them. Positioning, setup and the compose-profile
investigation: [SOURCES.md "Rackett, the recommended indexer"](SOURCES.md#rackett-the-recommended-indexer).

## Browse no longer drops titles (P1)

**Finding.** Movies showed "37 movies · Some titles could not be loaded", and four requests returned 33, 33, 35
and 32 titles. `EntertainmentCatalog.detail()` read its in-memory LRU, awaited a SQLite stamp read, and then
called `move_to_end`. Browse asks for 40 films at once, but the LRU held only 32. An entry evicted during the
await raised `KeyError`, and `gather(return_exceptions=True)` discarded it silently. Title sheets, My List saves
and recommendations could hit the same race.

**Change** (`app/entertainment.py`):
- `_remember()` does all LRU bookkeeping synchronously. It re-inserts an entry that was evicted while
  `detail()` awaited and never calls `move_to_end` on a missing key. Every caller of `detail()` gets the fix.
- `DETAILS_KEPT` is now 1024, well above the catalog size. Memory is bounded by episode count instead
  (`EPISODES_KEPT = 40000`), because episode lists make up nearly all of a show's metadata.
- `browse()` loads each title through `_browse_title()`. On any error it falls back to the title's cached row,
  whatever its age, and then to the last good answer for that title (`_browsed`, stored without episodes).
  Totals and pages stay the same from one request to the next. A search enrichment that fails keeps the
  search preview instead of dropping the result.

**Tests.** `tests/test_catalog_browse.py` has three tests that failed before the fix: every title on every
request across concurrent pages, an eviction during the await, and fallback to the last good title.

## Local index first (2026-11-20)

Release lookups, completion plans and typed searches now ask the NAS's own Bitmagnet index first
(`LocalIndexProvider`, `CLEARSTREAM_LOCAL_INDEX_URL`). The public sources behind Rackett run only when the local
answer is thin, when the index fails or is slower than its 2 s budget, or when someone asks for "More versions".
Rackett's own Bitmagnet indexer is skipped while the local index answers, so the same index is never asked twice.
What follows below still describes how the public sources are asked when they are. Design, settings, fallback
rules and before/after numbers are in [LOCAL-INDEX.md](LOCAL-INDEX.md).

- `GET /api/entertainment/releases/...` takes `prefetch` (ask only the local index) and `more` (also ask the
  public sources after a good local answer). Answers carry `more` (`"searching"` | `"available"` | null),
  `confident` and `local` (`"answered"` | `"failed"` | null).
- The completion plan's lookups return as soon as the local index found something usable (`settled`), instead of
  waiting up to 15 s each for the public sources.
- `/api/search` returns the local index's page alone (`scope: "local"`, `more: true`) when it answers within its
  budget. `scope=public` asks the others, without the mirror.
- `/api/catalogs` lists the local index first (`local: true`) with the same health model. It can't be saved over
  or removed there (409). The header badge leaves it out: falling back is not an outage.

## Typed search answers by the 20 s cap (P1)

**Finding.** `/api/search` returned 0 results after 20 s for "sintel" and "night of the living dead 1968",
with the message "results found so far are shown". The live source is a Jackett-style aggregate
(`/indexers/all/`), and an aggregate answers only when its slowest indexer does.

**Change** (`app/providers/catalog.py`, `CatalogProvider.search` → `_search_members`):
- Each indexer behind an aggregate that supports `t=search` and covers the requested categories is queried
  separately with the 20 s budget, the same way release lookups work.
- The search waits with `asyncio.wait(timeout=SEARCH_SECONDS)` and then merges whatever answered. Results are
  ordered most-seeded first and deduplicated by info hash (or by name and size).
- Each indexer gets an even share of the page (`ceil(page_size / members)`), so pages stay consistent.
- Indexers that did not answer add a note to the results: `SearchPage.notes`, shown in `/api/search`
  `errors[]` as "N of M indexers didn’t answer in time; results from the others are shown."
- If nothing answered, the error is "No indexer answered within 20 s. Try again shortly." The timeout text is
  now "Took too long to answer. Check again later." It no longer promises results.
- Plain Torznab endpoints work as before.

**Tests.** `tests/test_catalog_search.py`: merge-at-cap with dedupe and category filtering, the error when
nothing answers, and the `/api/search` note.

**Live check.** I ran one member search, "sintel" (video), on the live build 8b6ddb3: 200 after 20.0 s,
0 results, with the old copy. That reproduces the bug. The fix itself can only be checked live once it is
deployed.

## Source health: slow is not down

**Finding.** One slow search turned a source red and then green again 20 s later. A timeout counted as a
failure. Connections said "Not used yet" after every deploy.

**Change** (`CatalogProvider.record()` / `health()`):
- Each source and each indexer behind it keeps its last 10 outcomes (`ok` | `slow` | `failed`) within a
  30-minute window.
- A timeout, or an answer that took more than 10 s, counts as `slow`.
- `down` requires either 3 bad outcomes in a row, or more than 50% bad outcomes out of at least 4.
  A timeout counts as bad. A slow answer that still came back does not.
- `health()` returns `status`: `unknown` | `ok` | `slow` | `failing` | `down`, along with `slow` and `failing`
  indexer names and `started_at`. `ok` is false only for `down`, so the header badge (`system.py`,
  unchanged) stops flapping.
- Health is still kept in memory. `status: "unknown"` and `started_at` let web say "Not checked since
  restart" instead of "Not used yet". Persisting outcomes would need a DB table owned by platform; this is
  listed under remaining work.

**Tests.** `tests/test_releases.py::test_header_and_connections_read_one_health_model` (updated),
`test_slow_answers_are_slow_not_down`, and `tests/test_catalogs.py::test_sources_report_health_...` (updated).

## Family safety and same-name titles

- **Adult titles.** `normalize()` sets `Title.adult` from upstream flags (`adult`/`isAdult`) and from adult
  genres. It also matches a few unambiguous words: capitals-only "XXX", "porn…", "hentai", "sex tape",
  "XXX parody". The rule is deliberately narrow: "erotic thriller" in a description and the *xXx* films are
  not flagged. Browse, catalog search and recommendations (`rank`, `select_diverse`) drop adult titles.
- **Duplicates.** Browse and search collapse duplicate IMDb ids into one card.
- **"Planet Earth" (owner report).** Cinemeta's search previews have no genres, description or rating, so
  about 20 same-name entries looked identical. For results that share a normalized name, `_disambiguate()`
  looks up full metadata, bounded to 12 titles and 2.5 s; unfinished lookups still fill the cache. It then:
  - moves stubs (no description, genres or rating) behind real titles, keeping relevance order otherwise;
  - sets `disambiguator`, for example "2006 · Documentary series · United Kingdom" or "1986 · Series".
    It is null when the title has no namesake.
- **Artwork.** `entertainment.artwork()` passes through only the upstream URL for the same IMDb id. Nothing
  in the catalog code borrows another title's images. Metahub returns an HTML 404 for some stub ids, and the
  art route already answers those with a redirect or placeholder (platform's `artwork.py`). I could not find
  the "weed documentary" entry. The most likely cause is upstream art mapped to the wrong id; see remaining
  work.

**Tests.** `tests/test_catalog_browse.py::test_search_hides_adult_titles_and_duplicates_and_tells_namesakes_apart`
and `test_adult_heuristics_stay_narrow`.

## Release classification and chooser (`app/releases.py`)

- **Codec reasons.** AV1 and VP9 in MKV are "Converted for browser". The reason says the server re-encodes
  them while you watch, and that iPhone and Safari often can't play AV1 directly. HEVC's reason says Safari
  and iPhone play it directly. AV1/VP9 in WebM are "likely". A release with no stated codec no longer
  claims to be H.264.
- **Order.** `group()` puts the Recommended choice first. The other choices keep the 4K→SD order.
- **`member_label`.** Every release dict has a member-safe label: tier label, then a plain source word, then
  the scope, for example "4K Ultra HD · Blu-ray" or "Full HD 1080p · Streaming · Whole season 2". It never
  includes the release name, group, indexer, codec or seeders.

**Tests.** `tests/test_catalog_releases.py`.

## Completion plan (`GET /api/library/series/{id}/plan`)

- `owned_quality()` parses the tier of each owned episode's file. `downgrades()` lists owned episodes that a
  release also contains at a lower tier.
- Pick order:
  1. never downgrade when something else covers the gaps;
  2. cover the most gaps;
  3. prefer well-shared copies (5 or more seeders);
  4. use the existing score.
  The first series-pack pick skips downgrading packs, which then compete per season.
- Each step has `alternatives` (up to 3 other releases covering the same gaps, such as per-season packs or
  other qualities), plus `downgrades` and `warning`.
- "Some sources were still searching…" moved from `errors` to `notes`, with `incomplete: true`. Web's prefix
  "Some sources could not be checked:" therefore no longer repeats it.

**Tests.** `tests/test_catalog_library.py::test_completion_plan_avoids_and_warns_about_downgrading_owned_episodes`
and `tests/test_library.py` (updated).

## Library Continue watching

`collection()` now selects the in-progress file with the newest `user_playback.updated_at`, the same order
Home uses (`playback.continuing`). Before, it took the first match in file order and could pick an older
episode.

**Test.** `tests/test_catalog_library.py::test_library_continue_watching_picks_the_newest_episode_like_home`.

## Event loop (platform's patch, applied)

- `recommend.recommendations()` and `feedback()` now read the account stamp in `asyncio.to_thread`.
- `library.collection()` runs its SELECT in `asyncio.to_thread`.
- Those three entries were removed from `ALLOWED` in `tests/test_platform_event_loop.py`.
- The `/art` route passes the per-session owner key.
- `/title`, `/catalog` and `/recommendations` call `artwork.prewarm()` with backdrops.

## Contracts (KIT CONTRACTS.md)

These entries are "done" on the catalog side:

- Source health status
- Member-safe release label
- Typed search partial results
- Same-name disambiguator
- Completion plan shape

Web renders the new fields.

## Wrong upstream artwork (owner report, 2026-11-20)

The owner saw "Planet Earth" with a cannabis documentary's artwork and couldn't tell which title it was. The cause
is upstream: metahub serves the poster of "Growing Exposed" for the BBC's Planet Earth (tt0795176) at every size
(small, medium, large). Its backdrop is correct, and nothing in Clearstream borrows another title's art.
`entertainment.WRONG_UPSTREAM_POSTERS` lists such ids. Their poster is dropped, so the card shows its own title
placeholder instead (`tests/test_integration_review.py`). Same-name results also carry the disambiguator above.
Since round 4 an admin marks such images from the title sheet instead ("Admin "Wrong artwork"" below); the list is
kept as seed entries.

## Round 3: search ranking, namesakes, small fixes (2026-11-21)

### Search ranking (QA: "planet earth" buried the BBC series on a phone)

**Finding.** On a phone, "planet earth" showed 12 film cards before TV Shows, where the BBC series (2006,
tt0795176) was. Among films, Cinemeta's order put "Escape from Planet Earth" above the film actually called
"Planet Earth" (1974). Only the 2006 and 1986 series got a disambiguator: the 1974 film showed just "1974",
because labels were decided per kind and no other *film* has that name.

**Change.**
- `entertainment.match(title, query)` compares names the way `same_name()` does (case, punctuation, spacing, a
  leading "The/A/An"): `"exact"`, `"prefix"` (whole words: "Planet Earth II", "Planet Earth: The Future"; not
  "Planet Earthling") or `None`. A year typed at the end ("planet earth 2006") counts when the title's year
  agrees. `same_name()` now also collapses spacing, so "Planet Earth - Live" and "Planet Earth Live" group.
- `browse()` sorts typed-search results exact, then prefix, then the rest, keeping Cinemeta's relevance order
  within each (a stable sort). `_disambiguate()` still moves stubs (no description, genres or rating) behind
  real titles afterwards, so the order is: real exact, real prefix, real rest, then stubs. A `sort` other than
  `default` still re-sorts on top. Every item carries `match`. The display, library and release-namesake callers
  of `browse()` only look for exact names in the first 24 items, so ranking exact names first only helps them.
- Namesakes across kinds: with `disambiguate` (the `/api/entertainment/catalog` route), `browse()` also asks for
  the other kind's results for the same query (`_namesakes`), shared with web's own parallel request for them
  through the cache and `_refresh()`'s in-flight dedupe. It waits at most `NAMESAKE_SECONDS` (1.5 s) after its
  own results; past that, or if that search fails, labels go without cross-kind namesakes. A name a film and a
  show share is looked up and labelled like any other namesake (still bounded by `DISAMBIGUATE_LOOKUPS`).
- Web (`app.js` `searchShown`, used by `loadSearch`): at `max-width: 640px`, a results group that has exact or
  prefix matches shows only those (up to 12); a group with none shows its first 12 as before. Wide screens are
  unchanged. "See all" and the count still cover every result. Typeahead keeps 3 per group, now in match order.
- `WRONG_UPSTREAM_POSTERS` is unchanged: tt0795176 still drops its known-wrong poster (title placeholder).

**Measured** (offline: production's cached "Planet Earth" rows, read-only, through the new `browse()`, no network):
films now run Planet Earth (1974, "1974 · Film"), then the three "Planet Earth: …/II: …" films, then "Escape from
Planet Earth" and the rest. On a phone the Movies group shows 4 cards instead of 12 before TV Shows. TV Shows
starts with the three exact "Planet Earth" series, all labelled ("2006 · Documentary series · United Kingdom",
"1986 · Documentary series · United States", "1995 · Series"), then nine prefix matches. Live, the 1974 film's
label gets its genre and country once its metadata lookup lands.

**Tests.** `tests/test_catalog_ranking.py` (4: ranking with `match`, labels across kinds and the placeholder
poster, the other kind's search failing, `match()` cases); `tests/catalog_web.cjs` (`searchShown`).

### Failed release answers are not cached in the tab

`releaseChoices()` and the chooser's `loadChoices()` both stored every finished answer in `responses` for 5 minutes,
so "Try again" after an outage replayed it. Both now go through `keepReleases(base, data)`: an answer with `errors`
is not stored and drops any older stored answer for that title (the server keeps failed lookups only 20 s itself).
**Test.** `tests/catalog_web.cjs` (2).

### Picture subtitles greyed out

The subtitle menu renders picture subtitles (PGS, VobSub) as `button.player-menu-item[disabled]`. `styles.css`
now has `.player-menu-item:disabled { color: rgb(255 255 255 / 0.5); cursor: default; }`, and the hover highlight
is `:not(:disabled)`. **Test.** `tests/catalog_web.cjs`.

### TV sign-in no longer pre-fills "admin"

`apps/tv-web/www/js/app.js` pre-filled "admin" as the username. Production's admin account really is called
`admin`, so family members were steered onto it and their wrong passwords counted against it. `lastUser()` returns
the last user who signed in on that TV (`cs-tv:user`, written by `signIn()` on success only), or nothing; with
nothing, the sign-in opens on the username field. **Test.** `tests/catalog_web.cjs`; `apps/tv-web` tests 32/32
(ES2016 parse included). Not changed (outside this team's files): `apps/tv-web/README.md` still says "`admin` by
default", and `apps/tv-web/tests/e2e/tv_flow.py` (manual, not CI) types only the password, so on a fresh profile it
now needs to type "admin" and press Next first.

### "More versions may still appear" for ~35 s on a season-pack-only episode (not changed)

For an episode the local index has only as a season pack (Planet Earth S1E1), `watch.Search._viable()` counts the
pack as 1 usable release, below `LOCAL_ENOUGH` (3), so the public sources top it up (`more: "searching"`). The
answer stays `complete: false` until they answer, up to `QUERY_TIMEOUT` (30 s) after the local budget: ~35 s with
the client's 1.5 s first wait and 4 s polls. The client polls until `complete`, and the text is true: more may
appear. The server sends nothing earlier that says the lookup is done, so the client can't stop sooner without
guessing. Needed server change (watch.py, not this team's): either expose `settled` in the snapshot (the event
already exists) so the client can show the pack as the answer and keep polling quietly without the live note, or
give the public top-up a shorter budget when a derivable local pack already answers the episode.

## Round 4: Browse breadth and admin "Wrong artwork" (2026-11-21)

### Browse is Cinemeta's popular lists, paged

**Problem.** Movies and TV were a fixed editorial list of 40 films and 20 shows, with or without a genre.

**Change** (`app/entertainment.py`):
- `browse()` without a query reads Cinemeta's `top` catalog ("Popular"), or that genre's own `top` catalog, from
  `cinemeta-catalogs.strem.io` in pages of 50 (`_catalog_page`). `_popular_titles` asks for the pages a request needs
  together (skip 48 needs pages 0 and 1), leaves out adult titles and repeated ids (a list can shift between two
  pages' fetches), and reads one more page at a time if that still leaves too few. The route still sends 24 a request.
- Cache: a page is an `entertainment_cache` row (the same key `popular()` uses for recommendations, so they share
  rows) plus a parsed copy in memory without episodes (`_pages`, 120 pages). A page of any age is answered at once;
  past `BROWSE_TTL` (6 h; popular lists change daily) it is refetched in the background (`_revalidate`, one fetch
  in flight per page). While Cinemeta fails, a page is retried at most once a minute (`BROWSE_RETRY`) and keeps its
  old content. Only a page never fetched waits on Cinemeta.
- `_fetch` drops `videos` from every `/catalog/` answer before caching it: a page of 50 shows carried every
  episode (608 KB for Comedy); no list shows episodes, and `detail()` fetches them from `/meta/` as before.
- End of list: a page with fewer than 25 metas. Not any short page: live pages in the middle hold 48 (skip=100 and
  skip=200 for movies on 2026-11-21), and an early "fewer than 50" ending cut Browse off at 147 films.
- `has_more`, and a new `total_exact`: a popular list is open-ended, so `total` counts the titles read so far and
  `total_exact` is false until the list ends. Browse goes to skip 500 (the route's limit, `BROWSE_MAX_SKIP`).
- Sorted Browse (rating, year, title): Cinemeta has no sorted lists, so the 200 most popular titles (`SORT_POOL`) are
  sorted and paged; pages never overlap and `total_exact` is true.
- Fallback: when the first page can't be had at all (no cached row, Cinemeta down), Browse answers with the
  editorial `MOVIES`/`SERIES` list as before (`_editorial`), filtered by genre locally. A later page failing ends the
  list there with "More titles couldn’t be loaded. Try again shortly."
- Search (`q`) is unchanged.

**Web** (`app.js` `loadBrowse`, `browseMerge`, `browseStatus`, `renderBrowse`): the Previous/Next pager became one
"Show more" button under the grid; an `IntersectionObserver` presses it when it comes within 800 px of view, and keeps
going while it stays there. Appended cards are added below (no redraw), repeats are skipped, and the grid stops at
240 cards (`BROWSE_MAX_CARDS`) with "Showing the first 240. Choose a genre or search to find more." Posters were
already lazy. A failed "Show more" keeps the cards and turns the button into "Couldn’t load more. Try again" (scrolling
doesn't retry, so it can't loop). The status line says "Popular movies (in Comedy)" while the list is open-ended. The
"In library" badges are unchanged (`markOwned` on appended cards too). Client-side re-sorting was removed: the server
sorts. Browse opens at the top; an old link's `page=N` is ignored. `index.html` was not changed (its Previous button
and page label are hidden from `app.js`).

**Tests.** `tests/test_catalog_popular.py` (7, fake Cinemeta): paging in order, each page asked once, repeat and adult
title left out, a short page in the middle is not the end; a stale page answered at once (< 1 s while Cinemeta hangs)
and replaced after the background fetch, one fetch in flight; a failing refetch keeps the page and is not retried per
request; a genre's own list, no episodes stored, shared with `popular()`; the sorted pool; the editorial fallback and a
later page failing; the route and its skip cap. `tests/catalog_browse.cjs` (5 for Browse): append without redraw,
the 240 cap, a failed "Show more", a stale answer dropped, status text. Existing `tests/test_catalog_browse.py` and
`tests/test_entertainment.py` (fixed-list tests) pass unchanged through the fallback.

**Measured** (sandbox on this host, real Cinemeta, load average 33-38 from other work, so times are noisy):
first fill of a page 0.4-2.6 s (Cinemeta plus parsing); a cached page 15-30 ms typical, with outliers to 0.9 s under
that load. iPhone 13 profile: 24 cards at once, then 48, 72, … 216 cards after nine scrolls, requests skip=0 … 216
each once, no duplicate cards, every poster `loading=lazy`, no console errors.

### Admin "Wrong artwork"

**Problem.** Hiding an upstream poster that shows another title (Planet Earth) meant editing
`WRONG_UPSTREAM_POSTERS` and deploying.

**Change.**
- `PUT /api/entertainment/artwork/{id}` with `{"poster": true|false, "backdrop": true|false}` (either or both) marks
  an image wrong or right again, for everyone; `GET` of the same path returns `{id, poster, backdrop, seeded, by,
  at}` for the control. Admin only (`AdminDep` / `AdminCsrfDep`); members get 403, a missing CSRF token 403. No
  password step-up: `app/stepup.py` keeps that for actions that can't be undone, and this is undone with the same
  control, like the other admin settings. Each mark is written to the admin activity log (`audit`, `artwork.mark`).
- Storage: one `settings` row, `artwork_overrides`, JSON `{imdb id: {"poster": bool, "backdrop": bool, "by", "at"}}`,
  the way the app keeps its other settings (no schema change). `WRONG_UPSTREAM_POSTERS` stays as seed entries
  (`SEED_HIDDEN`): they apply unless an admin clears one, which stores an explicit `false`; marking it again goes back
  to the seed and stores nothing.
- Effect: the catalog's own parses go through `_normal()`, which drops a hidden image (the card and sheet show the
  title's placeholder) and gives a cleared seed its upstream image back. A mark drops every parsed copy of the title
  (detail LRU, Browse's fallback copy, the metadata index, Browse pages) and the title sheet's serialized body, so the
  next answer is parsed again. Stored payloads (My List rows, recommendation slates) pass through `scrub()` on the
  way out. The overrides are read from the settings table once, by the first cache read, in a worker thread.
- No alternative image: Cinemeta's meta has only metahub images for the same IMDb id (poster, background, logo), the
  source that is wrong; so the placeholder it is.
- Web: admins get "Wrong artwork?" at the foot of the title sheet's side column (`artworkControl`), loaded when opened:
  "Poster is wrong" / "Backdrop is wrong", or "Show the poster again". After a mark the tab forgets this title, Browse
  pages, My List and Home, and draws the sheet again with `renderTitle`. `pressPlay`/`openPlayer` are untouched.

**Tests.** `tests/test_catalog_artwork.py` (4): members can't read or mark, no CSRF is refused; a mark reaches another
account's title sheet, Browse and My List (saved before the mark), is stored and logged, survives a restart, and is
undone; the Planet Earth seed still applies, can be cleared and restored; `scrub()` on a stored slate.
`tests/catalog_browse.cjs` (2): what a mark forgets in the tab; the control is admin-only and not in `pressPlay`.

**Sandbox check** (port 20032, `clearstream-r4-catalog`, temp data, removed afterwards): as admin on an iPhone 13
profile, "Poster is wrong" on The Wayfarer removed the sheet's poster; a member's Browse card then showed the title
placeholder, the member's sheet had no control, and the member's GET of the artwork route was 403. "Show the poster
again" brought it back for both.

**Limits.** A My List row saved while an image was hidden keeps no URL for it, so clearing the mark shows it there only
after the title is saved again. Other tabs keep their cached answers up to 5 minutes. The TV app reads the same API, so
it follows the marks.

### Pre-deploy review fixes (round 4, review-fix team)

- **Browse while Cinemeta is down** (`_catalog_page`, `_page_failed`). A never-fetched page waited out the provider
  timeout (12 s) on every request before the editorial fallback. A failed fill of a never-fetched page is now
  remembered for `BROWSE_RETRY` (60 s); in that window the page fails at once, so page 0 goes straight to the
  editorial fallback and a later page to "More titles couldn't be loaded".
- **Empty first page** (`_fetch`, `browse_first_page`). A 200 with no `metas` for the first page of a popular list
  (overall or one of `GENRES`) is a failure, never cached for `BROWSE_TTL` as an empty Browse. A stale row keeps its
  old payload and age; a search or a later page may still be empty.
- **Genre validation** (`known_genre`, route `/api/entertainment/catalog`). `genre` maps case-insensitively onto
  `GENRES` ("sci-fi" is "Sci-Fi"); anything else is 422. Before, every spelling was a new Cinemeta request and cache row.
- **Separate cache budgets** (`_write_cache`, `CACHE_ROWS_META` 1000, `CACHE_ROWS_OTHER` 600). The trim kept the
  newest 1000 rows of any kind, so Browse pages and searches could evict cached titles. Each class now trims among
  itself.
- **Artwork overrides** (`_load_art`, `set_art`). Reads take no lock once the overrides are loaded (set_art replaces
  the dict whole). Writers are serialized by their own `_art_write` lock, so readers never wait on the DB write. If
  reading the stored overrides fails (`sqlite3.Error`), `set_art` raises (the route answers 503) instead of writing
  this one mark over every stored one.
- Tests: `tests/test_catalog_popular.py` (4 new: one fill while down then the fallback at once, recovery after the
  window; an empty first page not cached; budgets; genre case and 422) and `tests/test_catalog_artwork.py` (1 new:
  a failed read never overwrites the stored marks, both kept once readable).

## Round 5: Browse warmed at startup, editorial fallback that doesn't wait (2026-11-21)

### Startup warm-up (`EntertainmentCatalog.warm`, `app/main.py` lifespan)

**Problem.** After a deploy the first Browse of films and of shows waited on Cinemeta for page 0 (0.4-2.6 s measured
in round 4; up to the 12 s provider timeout when Cinemeta is slow).

**Change.**
- The lifespan starts `warm()` as one more background task (with the others, cancelled at shutdown); nothing awaits
  it, so startup and `/readyz` never wait on Cinemeta. `create_app(..., warm_catalog=True)` starts it alone, for tests
  (the conftest apps use `start_background=False`, which starts neither).
- `warm()` waits `WARM_DELAY` (3 s, so it doesn't compete with startup itself), then for films and then shows reads
  page 0 of the popular list in the default order (`_catalog_page(kind, "", 0)`, the exact page a first Browse needs):
  a never-fetched page is filled, a cached fresh page is only parsed into memory (`_pages`), and a page past
  `BROWSE_TTL` is refetched and the refetch awaited before the next kind's. One fetch at a time.
- Cinemeta failing ends the warm-up there (shows aren't asked for once films failed). The failure goes through the
  existing negative cache (`_page_failed` for a never-fetched page, `_page_retry` for a stale one, `BROWSE_RETRY`
  60 s), so the first Browse in that minute goes to the editorial fallback at once instead of asking again.
- `_revalidating` became `{path: task}` so `warm()` can await a stale page's refetch; `_revalidate` also skips a path
  whose refetch task is still running.
- Logged at info: `browse warmed` (kind, seconds) or `browse warm-up stopped: movie catalog unavailable`.

Not warmed: genre pages and the sorted pool (4 pages per kind); they're filled on first use as before. Sorted
Browse's first page needs pages 0-3, and warming 16 genres x 2 kinds would be 32 more requests per deploy.

### Editorial fallback failure memory and deadline (`_editorial`, `_browse_title`)

**Problem.** When the popular list can't be had at all, Browse answers with the editorial `MOVIES`/`SERIES` titles,
looking each one up (`detail`). On a cold cache during a Cinemeta outage those 40 lookups had no failure memory and
no deadline: 6 connections at a time, each up to the 12 s provider timeout, so over a minute, on every Browse.

**Change.**
- `_browse_title`: a lookup that fails is remembered per title for `BROWSE_RETRY` (60 s, `_detail_failed`); in that
  window the title is answered from its cached row (any age) or its last good answer without asking Cinemeta.
- `_editorial`: the lookups run as tasks and the fallback answers with what it has `EDITORIAL_SECONDS` (4 s) after
  its first lookup ends; if none ends by `EDITORIAL_FIRST` (12 s, the provider timeout) it answers with nothing. Lookups still running carry on in the background (kept in `_editorial_jobs`, cancelled by `aclose`) and fill the
  cache; until each ends, later fallbacks answer that title from the cache instead of waiting on it again
  (`_editorial_late`). A title with nothing cached is left out and "Some titles could not be loaded" is shown, as
  before; nothing at all is still the 502 "Movie catalog is unavailable".
- Why counted from the first lookup: a healthy cold fill of the 40 against a fast fake took 0.03-1.8 s on this
  loaded host, and the slow runs were one database stall before the first answer, then all 40 at once; under the
  test suite's load that stall passed 5 s. Two simpler rules were tried and dropped because they cut such fills short
  and made round-4 tests flaky: a 3-5 s deadline from the start, and "nothing answered for 2 s". In an outage the
  cached titles end first, so the wait is about 4 s; with nothing cached and Cinemeta hanging, 12 s once, then the
  failures are remembered for a minute.

### Tests

`tests/test_catalog_warm.py` (6, fake Cinemeta):
- `warm()` fills films' page 0 and refetches the shows' stale page 0, never two fetches at once; the next Browse is
  answered from memory with no request; a second `warm()` with both fresh asks for nothing.
- Cinemeta down: `warm()` asks once (films) and stops; Browse then goes to the editorial list without asking again.
- Through `create_app(warm_catalog=True)` with Cinemeta hanging: the app starts and `/readyz` answers `ready` while
  the warm-up's first request is still waiting (an awaited warm-up would block startup for the 30 s hang); after
  release both pages are stored, asked in order. Without `warm_catalog` and background tasks, no catalog request.
- Title lookups hang (lists 503, 2 titles cached): Browse answers in under 4 s with the 2 cached titles
  (`EDITORIAL_SECONDS` 1 s in the test), the next Browse in under 0.8 s with no new lookup, and once Cinemeta answers
  the full 40.
- Lookups fail fast: the first Browse asks each title once, the second asks none (< 0.5 s), and after the window
  only the failed ones are asked again.

Both editorial tests fail on the round-4 code (the second asked 37 titles again; the first has no deadline). The
round-4 Browse tests in `tests/test_catalog_popular.py`, `tests/test_catalog_browse.py`, `tests/test_entertainment.py`
and `tests/test_catalog_artwork.py` pass unchanged: every `tests/test_catalog_*.py`, `tests/test_catalogs.py`,
`tests/test_entertainment.py` and `tests/test_search_system.py`, 73 passed, twice in a row on the loaded host.

**Measured** (script on this host, real Cinemeta, temp database, load average 31-33): a cold Browse of page 0 took
1.44 s (films) and 1.15 s (shows); `warm()` filled both in 1.67 s and the following Browse of each took under 1 ms.
With Cinemeta unreachable (connection refused), `warm()` gave up in 0.03 s, the first Browse took 1.9 s (40 failed
lookups) and the second 0.07 s.

### "New" row: not built

Cinemeta's manifest (`v3-cinemeta.strem.io/manifest.json`) has `year` catalogs for both kinds (`genre` = a year,
required, 2026 first) and `imdbRating` catalogs; `cinemeta-catalogs.strem.io/top` serves only `top`. A "New" row needs
a place in the web UI (`app.js`, not this team's file this round) and the year catalog's URL on the catalogs host
checked, so it was left for a later round rather than shipped as an API nobody calls.

### Limits

- A cold editorial fill slower than 4 s after its first title (a loaded host) answers with part of the list and
  "Some titles could not be loaded"; the rest fills in the background and the next Browse has it.
- A page 0 never fetched still waits on Cinemeta for its own fill (up to 12 s) on a fresh database when Cinemeta
  hangs; the warm-up absorbs that wait at startup, and its failure is remembered for a minute. Once filled, a page is
  answered at any age.
- The warm-up runs once per start; nothing rewarms on a timer (stale pages refetch in the background on use).

## Day 1: user-team findings (2026-11-21)

The first team day's user team ([TEAM-DAYS.md](TEAM-DAYS.md)) reported five catalog and wording problems on the
live build. All five are fixed below; the members' "Removed account" one was already fixed in the working tree by the
security team's PT-7 change, and a test now pins it.

### "shogun" buried Shōgun (2024)

**Problem.** On a phone, the TV Shows group showed the 1980 *Shogun*, a making-of and two prefix matches. The 2024
series was 5th and appeared only after "See all". Cinemeta's own order puts it first. Our ranking moved it down
because `same_name("Shōgun")` kept the "ō", so it neither equalled nor started with "shogun". The phone layout shows
only exact and prefix matches when there are any (`searchShown`), so the 2024 series dropped out of the group.

**Change.**
- `fold()` decomposes names (NFKD, casefolded) and drops the combining marks. `same_name()` and so `match()` and the
  namesake groups compare folded names: "Shōgun", "Amélie" and "Pokémon" match what people type.
- `by_standing(titles, matches)` runs after `_disambiguate`. Titles that share a folded name and the same match kind
  are reordered among the places they already held, highest Cinemeta `popularity` first. Search previews carry no
  popularity or rating, but `_disambiguate` already looks up the full metadata of every namesake (at most 12, 2.5 s),
  and that metadata has `popularity`. So this costs no extra requests.
- A title whose lookup didn't finish has no popularity. It keeps its search order, behind the titles that have one.
- Nothing moves across names or match kinds: an exact match always stays ahead of a prefix match.

**Measured** on live Cinemeta, series search for "shogun":

| Build | Shōgun (2024) | Shown on a phone |
|---|---|---|
| Before | 5th, match `null` | 1980 *Shogun*, the making-of, two *Shogun Iemitsu* titles |
| After | 1st, `exact` | Shōgun (popularity 1.10) ahead of the 1980 series (0.002) |

### Typo tolerance: "teh office" found nothing

**Problem.** Cinemeta answers `{"metas": []}` for "teh office". For "the ofice" it returns 16 titles about ice and
not one office.

**Change.** In `EntertainmentCatalog._respell`, the fallback runs when no result of a search is named like the query
(`match()` is null for all of them).
- `respelled()` replaces each unknown word with the most frequent known word one edit away. It considers up to 8
  words, and only words of three or more letters that are ASCII. An edit is a swap of neighbouring letters or one
  dropped, added or changed letter.
- The known words are a short list of common title words (`COMMON_WORDS`) plus the words in the names of the titles
  already in memory: Browse pages, parsed title sheets, Browse's last answers. The first answer's own names count
  too. So a real word that Cinemeta found in a title (an unusual name, say) is never "corrected".
- The respelled query is searched once. It replaces the typed results only if a result is named like the fix, or if
  the typed search found nothing at all. So it costs at most one more Cinemeta request, cached like any search.
- A respelled answer also refetches the other kind's search under the new spelling, for the namesake labels.
- The response carries `corrected: "the office"`, or null when the query was not respelled.
- Day 34 (PLAY-NOW.md "Day 34: find what you own"): never when the query names a title in the library (the title index's
  library titles, or a library file's name): "Sintel" was respelled to "Intel" over the film the NAS holds.
- On the web, the search page says **Showing results for “the office”** above the groups, and that group's "See
  all" link opens the respelled query. Typeahead labels the group "TV Shows · for “the office”".
- No dependencies were added. No dictionary was added either: the words come from the catalog itself.
- Day 30 (PLAY-NOW.md "Day 30: clean suggestions"): a kind is respelled only when the other kind has no title named
  like the query either (`named_like`): a show with no films ("Pondly") is not respelled in Movies to "pond"; "the
  ofice" finds ice titles in both kinds, none named like it, so both are respelled as here.

**Measured** on live Cinemeta, with a fresh cache:

| Query | Before | After |
|---|---|---|
| "teh office" | No results | Respelled "the office": The Office (2005, popularity 56.8) first. 1.16 s for both searches. |
| "the ofice" | 16 ice titles, no office | The Office first |
| "teh matrix" (movies) | No results | The Matrix (1999) first |
| "kestrelin" | Kestrelyn (2019) first | Respelled "kestrelyn": the same first title, exact matches first |
| "the office" | — | Not retried: one request |

### Downloads named "the -matrix (1999)"

**Problem.** Downloads names a row with `display_title(release name)`, which cleans the name without a catalog
lookup. A release written "the -matrix 1999 1080p" came out as "the -matrix (1999)". The title sheet shows the
catalog title, "The Matrix (1999)".

**Change.**
- `display.download_title(name, catalog)` looks the cleaned name up in `catalog_names(state)`: the cached titles by
  `releases.normalize()`d name (accents, punctuation and "&" ignored).
- If exactly one title has that name it is used, with the closest year within `YEAR_SLACK` and only shows for
  episode or season labels: "The Matrix (1999)", "Larkspur · S1 · E2".
- It makes no upstream lookups: a title that someone pressed Play or Download on has had its sheet open, so it is
  cached.
- `list_torrents` builds the index in a worker thread, and keeps it for 60 s per catalog (`CATALOG_SECONDS`),
  because the page polls every 3 s.
- When the name is not in the cache, or two titles share it, the cleaned release name stays. That name no longer
  keeps a dash attached to one side of a word ("the -matrix" becomes "the matrix"); "Spider-Man" keeps its hyphen.
- Members see this name as `name` too. The administrator still sees the release name as `name`.

### TV sign-in wording

The Link page and Settings said "On the TV, choose **Sign in with a code**". The TV app has no such button: its
sign-in screen shows the code straight away ("Or sign in on your phone: open …/#link and enter K7Q-4M2").
- Link page: "Open Clearstream on the TV. Its sign-in screen shows a code: enter it here."
- Settings: "open Clearstream on the TV, then choose Link a TV here and enter the code its sign-in screen shows."
- The TV app's own text was already right and is unchanged.

### Downloads summary and "Removed account"

- **Speeds.** A member's Downloads page showed "32 items · 0 active" beside a non-zero download speed. The speeds are
  the whole NAS's. Members now see them only while one of their own downloads (or one they joined) is moving, with
  the tooltip "NAS download and upload speed (everyone's downloads)". The screen-reader labels now read "NAS download
  speed" and "NAS upload speed". The administrator always sees the speeds.
- **"Removed account".** Library sheets showed members "Removed account" as who added a film. The working tree's PT-7
  change already shows members only "you" or nothing. `test_a_removed_accounts_film_names_nobody_to_members` pins the
  case of a deleted account, and checks that the administrator still sees "Removed account".

### Tests (day 1)

- `tests/test_catalog_r5b_search.py` (8 tests):
  - accent folding;
  - Shōgun ranking, and the order kept without popularity;
  - respelling an empty answer and a nothing-like-it answer;
  - no retry for a good search;
  - a respelling that finds no such name is dropped;
  - `respelled()` cases.
- `tests/test_catalog_r5b_names.py` (4 tests):
  - catalog names for downloads;
  - ambiguous and unknown names;
  - the member's and the administrator's `/api/torrents`;
  - a removed account's film shown to members.
- `tests/catalog_r5b_search.cjs` (6 tests):
  - the "Showing results for" line and the "See all" link;
  - no line for a search answered as typed;
  - the TV wording;
  - Downloads speeds for a member who is idle, a member downloading, and the administrator.

### Limits

- The spelling fallback fixes one edit per word. Two typos in one word ("teh offcie") still find nothing. A word
  that is not in the known words and not in any title in memory is only fixed if the fix happens to be known.
- Popularity only reorders namesakes whose full metadata arrived within `DISAMBIGUATE_SECONDS`. On a cold cache with
  slow lookups, the order is Cinemeta's, which put Shōgun first anyway.
- The Browse page (`#/series?q=…`) gets the respelled results but doesn't show the "Showing results for" line. Browse
  paging belongs to another scope.
- A download whose title was never opened on this server (an admin's pasted magnet) keeps its cleaned release name.

### Day 1 review: no respelling while typing

The day-1 respelling fired on words still being typed. "lass" became "last", a common word, and swapped Ted Lasso
for Last Man Standing. Each prefix also cost a second Cinemeta search.
- `_respell` leaves the last word as typed when any title in the first answer has a word starting with it
  (`respelled(..., keep_last=True)`).
- The search box's suggestions send `suggest=1`, and the catalog route then never respells (`browse(respell=False)`).
  Suggestions are no longer cached under the same URL as the results page, so pressing Enter asks the server again;
  the server's Cinemeta cache answers it.
- Tests: `tests/test_catalog_r5b_search.py` (3 new: "lass" keeps Ted Lasso with one search; `keep_last`;
  suggestions searched once) and `tests/catalog_r5b_search.cjs` (1 new). `tests/home_runtime.cjs` now expects the
  typeahead's `searchGroup(key, q, lookups.signal, true)`.

## Day 2: TV searches listed Movies first

The day-2 user team (F7, phone viewport) searched "shogun" and "teh office". Both result pages put the Movies group
first, with the series they meant further down. "teh office" showed "Julefrokosten" (1976) third among the films,
even though a phone keeps only exact and prefix matches in a group that has them.

Two causes:
- **The groups had a fixed order.** Movies, TV Shows, then your library, whatever matched best.
- **A renamed result kept its preview's rank.** Cinemeta's search preview for tt0074724 is named "The Office Party".
  That name is shared with tt0284366, so `_disambiguate` fetched its full metadata, which names it "Julefrokosten".
  `match` had been computed on the preview's name, so the card said "Julefrokosten" but ranked as a prefix match of
  "the office", and the phone's match-only filter kept it.

Changes:
- `app/entertainment.py` `_disambiguate(..., query)`: after the lookups, results are re-sorted by how their full name
  matches the query. Stubs still go last, and the sort is stable, so only a renamed result moves. `browse()` then
  computes `match` from the names shown. "Julefrokosten" now has `match: null` and sorts after the prefix matches.
- `app/static/app.js` `searchOrder(answers)`: TV Shows go first when their best result matches more closely than the
  films' best (exact, then prefix, then none). They also go first when both match equally and the show is more
  popular (Cinemeta's `popularity`, the measure `by_standing` uses for namesakes). Otherwise Movies stay first, and
  your library is always last. "shogun" compares the 2024 series (1.10) with the 1980 film (0.80), so TV Shows go
  first. "the office" compares the US series (56.8) with a 1996 stub film (no popularity), so TV Shows go first.
  "the matrix" compares the film (exact) with series that only partly match, so Movies stay first.
- `loadSearch`: the Movies and TV Shows groups appear together once both have answered, already in that order. A
  group never jumps above another that is on screen. If one is slow, the other appears after `SEARCH_HOLD_MS`
  (1.5 s) in the default order, and the late one fills its place. Your library shows as soon as it answers.
- The typeahead lists its groups in the same order once both catalog groups are in.
- The phone rule (`searchShown`: only matches, when a group has any) is unchanged. With `match` now correct it drops
  "Julefrokosten".

Validation:
- `tests/d2_search.cjs` (6 tests: the order rule, "shogun", "the matrix", the hold, the hold's time limit, the
  typeahead).
- `tests/test_d2_episodes.py::test_a_result_renamed_by_its_full_metadata_is_ranked_by_the_name_shown`.
- Both fail on HEAD and pass now (`on-head.sh --after`).
- `tests/catalog_r5b_search.cjs` (a shared test) now gives its sandboxed page `setTimeout`/`clearTimeout`.
- In sandbox `epc` (iPhone 13), "shogun" and "teh office" list TV Shows first, and "the matrix" lists Movies first.
  The "teh office" films are The Office, The Office Wife, The Office Mix-Up, The Office Girl, The Office
  Retrospective and The Office Party, with no "Julefrokosten".

Limits: the order compares only what the two groups returned. A search answered from a stale cache on one side can
pick the other order than a fresh one would. On a slow catalog, the first group waits up to 1.5 s longer than before.

## Day 6: what a pack spans in "Choose a version"

The day-6 user team (U6-4, phone) opened "Choose a version" for Mr Halfway S3 E2. The only card was a pack tagged
"Seasons 1–3", with no size. The sheet called it "Whole season 3", and the empty state said "Your sources only have Mr
Halfway as a season download". Both were wrong: it was a three-season pack. The heading and the line had been fixed
strings (`Whole season ${target.season}`). The pack card left its size to Details, like the single-episode cards.

Changes (`app/static/app.js`, outside `openPlayer`; player team, day 6 follow-up):
- **`packSpan(release)`** reads what one pack covers from its `kind` and `seasons`, the fields `scopeTag` already used.
  A `season` pack (or a `series` pack listing one season) is "All of season N". A `series` pack listing seasons is
  "Seasons A–B". A `series` pack with no seasons is "Whole series".
- **`packWords(packs, target, what)`** gives the packs' heading, the line under it and the empty state's words:
  - When every pack has the same span, they name it: "Seasons 1–3", "One larger download with every episode of
    seasons 1–3", and "Your sources only have Mr Halfway S3 E2 in a download of seasons 1–3. It’s listed below."
  - When the spans differ, they claim none of them: "Bigger downloads", "a season or more".
  - A film's packs keep "Collections", now with words about films, not episodes.
  - The empty state now names the episode too, which it used to strip.
- **The pack card shows its size** in its meta line when the source reports one ("Widely available · 24.6 GB"). A
  pack is many times one episode, which matters before pressing Download. With no size it shows nothing.
- `scopeTag` now calls a `series` pack of one season "All of season 3", not "Seasons 3–3".

Validation: `tests/d6_followup_sheet.cjs` has 3 tests.
- P1 (`packWords`) covers one season, several seasons, the whole series, a mix, and a film's collections.
- P2 runs the real sheet in headless Chrome (`tests/sheet_browser.js`): Get & play on S3 E2 finds only the pack, then
  Choose a version shows "Seasons 1–3", the empty words above, the tag, and no size. A second sheet, where the pack
  reports 24.6 GB, shows the size on the card.
- On 27205bd P1 fails (no `packSpan`) and P2 fails ("Whole season 3").

Limits: the span is the release's own classification (`releases.py`). A pack whose name gives no seasons is "Whole
series" even if it is a partial one. Seasons are named first–last, so a pack of seasons 1 and 3 reads "Seasons 1–3",
as the tag always has.

## Day 8: words (2026-11-22, words team)

Three findings from the day-8 user team, where the web app said something that wasn't happening. All changes are in
`app/static/app.js`, outside `openPlayer`. Tests: `tests/d8_words.cjs` (9), all failing on 3b37e3c.

### A pack in "Choose a version" and its Download dialog (U8-2)

Mr Halfway → S3 E2 → Get & play ("Only in a bigger pack") → Choose a version. The chooser said "Your episode plays as
soon as its opening has arrived; a finished one plays straight away". Download then opened a dialog that said
"Downloads to your NAS. Watch appears here once the file is ready. This is a multi-season pack…" (29 GB).

**What really happens** (read from `watch.py`, `partial.py`, docs/GET-AND-PLAY.md):
- The chooser's packs (`data.packs`) are real season or series releases. Their magnet has no `x.ep` mark, so the add is
  an unmarked one: `pack_pick` returns nothing. No file is cut, and the asked episode isn't moved up the queue.
- `add_result` adds every download sequentially, first and last pieces first. So the pack comes whole, in torrent
  order, from its first episode.
- Per episode (`partial.episode_streams`), only the file being fetched now or a finished one has a stream. Every
  other episode is `ready: false`.
- So S3 E2 of a seasons 1–3 pack plays once the download reaches it: after seasons 1 and 2 and S3 E1. Play is offered
  once its opening is there (`progressStrip`). "As soon as its opening has arrived" was literally true but read as
  "soon". "Once the file is ready" was false: no download waits for its whole file before Play is offered.

**Now** both say the same thing:
- `packWords` (chooser line): "One larger download with every episode of seasons 1–3. It downloads in order, from its
  first episode: your episode plays once the download has reached it, and one already downloaded plays straight away."
- `confirmDownload` (dialog), for a pack: "Downloads to your NAS. This is a multi-season pack (29 GB), not just one
  episode. It downloads in order, from its first episode: S3 E2 plays once the download has reached it." The size is
  now in the warning itself, as well as in the meta line. A season pack: "This is the whole of season 3 (6 GB)…".
- `confirmDownload`, for a single copy (an episode's own file, a film, a multi-episode file, or a local-index pack
  choice that only fetches its episode): "Downloads to your NAS. Play appears here as soon as its opening has
  arrived." This replaces "Watch appears here once the file is ready".
- The film "Collections" line ("It becomes watchable when the download finishes") is unchanged; see Limits.

### Search's "In your library" listed a download (U8-5)

The suggestions for "matrix" listed "IN YOUR LIBRARY: The Matrix · Movie · 1999" while it was at 50% ("Waiting for
sources"). Its title page said "Not in your library yet · 1 download in progress". `/api/library` lists such a
title with `files: []`, because `routers/library.py` leaves unfinished files out (`unfinished_local`). The results page's
card already added "Downloading" to its meta line, but it stayed under "In your library", and the suggestions said
nothing at all.

**Now** `librarySplit(items)` splits your library's hits into titles with a playable file and downloads in progress
(no file yet):
- **Suggestions** (`attachTypeahead`'s `render`): the titles in your library come first, under "In your library", and
  the downloads follow under their own "Downloading" head. With only a download, there is no "In your library" head.
  The heads are `role="presentation"`, so each downloading option also carries a visually hidden " · Downloading".
- **Results page** (`loadSearch`): the group's grid and count hold only titles in your library. The downloads go under
  a "Downloading" head with its own count, below the grid in the same section. With only a download, the grid says
  "No titles in your library match “matrix”." and the download is listed under it.
- The section's label, order (`searchOrder`) and "See all" (the Library page) are unchanged.

### "Still working…" while the rights question waited (U8-7)

The sheet's Get & play button (`pressing`) turns into "Starting…", and after 3 s into "Still working…" (`stillWorking`).
The first-time rights question opens inside that press, so the button said "Still working…" for as long as the
question sat open, while nothing was working.

**Now** `askingViewer(dialog)` (called by `rightsAcknowledged` when its question opens) tells every busy label
(`stillWorking`) that the app is waiting on the viewer:
- While the question is open, the label reads "Waiting for your answer", and the 3 s timer is stopped.
- Once it is answered, the label goes back to its own words ("Starting…") with a fresh 3 s. A "Still working…" shown
  before the question opened also goes back to the first words.
- When the action ended meanwhile (Cancel puts the button back), the label is left alone.
- A busy label that starts while a question is open starts at "Waiting for your answer".
- `rightsAcknowledged` calls it through `typeof askingViewer === "function"`, because several tests run that function
  without `stillWorking`'s part of the file.

### Validation

- `tests/d8_words.cjs` (9 tests):
  - W1 (2): the real `packWords` and `confirmDownload` say the same thing for a series pack, a season pack and a pack
    without an episode, and the size stays. Single copies say Play comes with the opening.
  - W2 (3): the real typeahead and results page, with The Matrix at 50% (`files: []`) and Kilnfire on disk.
  - W3 (4): `stillWorking` and `askingViewer`, plus the real `pressing` → `rightsAcknowledged` with Cancel.
- All 9 fail on 3b37e3c (`scripts/sandbox/on-head.sh --after --with tests/downloads_dom.js`), and all pass now.
- Shared test updated: `tests/d7_screens.cjs` P1 asserts the new chooser sentence.
- Related tests pass (LANG=en_US.UTF-8 TZ=UTC, `--test-concurrency=1`): catalog_web 5, catalog_r5b_search 7, web_ux 22,
  web_r5_ux 14, d6_followup_sheet 3 (headless Chrome), sheet_browser 3, d7_screens 5, admin_activity 3, d3_sheet 9,
  press_play 22, d2_search 6, global_search 4, d2_playweb 10.

### Limits

- The asked episode in a whole pack still waits for every episode before it. Moving it up the queue for an unmarked
  chooser add (as `TOP_PRIORITY` does for someone else's pack) would be a server change, so we only changed the words.
- "It downloads in order, from its first episode" assumes the pack's files are in episode order, which is usual
  (torrent order is mostly alphabetical). A pack with extras first fetches those first.
- A film collection's Play: `partial.stream_option` streams its largest unfinished video file, which may be another
  film of the collection, and its chooser line says it is watchable only once finished. Neither was checked today.
- Only the rights question pauses "Still working…". Other confirmations don't run inside a busy press today.

## Day 25: newer films answered 502 (Cinemeta's redirect, P0, 2026-11-26)

A member opened a new film's page (IMDb tt8100004). Both
`/api/entertainment/title/movie/tt8100004` and `/api/entertainment/availability/movie/tt8100004` answered 502. The
sheet showed the catalog preview with the error toast "Full details are temporarily unavailable", and Get & play
could not find the film, since availability needs the title's metadata.

**Cause.** Cinemeta now answers newer titles on `v3-cinemeta.strem.io` with `307 Temporary Redirect` to the same path
on `cinemeta-live.strem.io`, which answers 200. Older titles (tt0111161) still answer 200 directly. `_fetch` sends
every request with `follow_redirects=False`, so that a redirect can't point the server somewhere else (SSRF), and it
treated the 307 as an outage. Measured by hand on 2026-11-27 (01:40 UTC):

| Request | Answer |
|---|---|
| v3 `/meta/movie/tt8100004.json`, also `/meta/series/tt8100004.json` | 307 → `https://cinemeta-live.strem.io/meta/movie/tt8100004.json` (200, the meta) |
| v3 `/meta/movie/tt0111161.json`, `/meta/series/tt0903747.json` | 200 directly |
| v3 `/meta/movie/tt99999999999.json` (no such title) | 307 → cinemeta-live, which 307s → `https://v3-cinemeta.strem.io/movie/tt99999999999.json` (404) |
| v3 `/catalog/movie/top/search=dune.json`, `cinemeta-catalogs.strem.io/top/catalog/movie/top.json` and a genre page | 200 directly, no redirect |

`app/providers/catalog.py` fetches torrent indexers and release sources, not Cinemeta; its `follow_redirects=False`
calls are unchanged.

**Fix (`app/entertainment.py`: `_fetch`, `cinemeta_redirect`, `TitleNotFound`; `app/main.py`).**
- `_fetch` follows at most one redirect, only for 301, 302, 307 and 308. `cinemeta_redirect` accepts its `Location`
  only when all of these hold: it is https, its host is in `CINEMETA_HOSTS` (`v3-cinemeta.strem.io`,
  `cinemeta-live.strem.io`), its path is the requested path exactly, and it has no credentials, port, query or
  fragment. Anything else is refused and never requested, as before: the title is "unavailable" (502, or the cached
  row when there is one).
- A second redirect is never followed.
- Both hops hold the same `_limit` slot and keep the client's timeouts and the 4 MB limit. The answer is cached
  under the original key (`/meta/movie/<id>.json`).
- **A title Cinemeta doesn't have is a 404 in plain words**, "Clearstream’s catalog has no details for this title
  yet.", not a 502 (principle 3). That covers a `/meta/` request answered 404, Cinemeta's bounce to
  `/movie/<id>.json` (the second redirect above, read but not followed), and a 200 without the title's meta. A cached
  row still wins over any failure. On the sheet, `openTitle` (app.js) shows that sentence as an information toast
  instead of the error toast. Every caller that catches `ProviderError` (Browse, the next-episode lookups, follows)
  is unchanged, because `TitleNotFound` is a `ProviderError`.

**Tests.** `tests/test_d25_cinemeta_redirect.py` (12), with a fake transport:
- a 307 to cinemeta-live returns the meta, cached under the original key;
- a redirect anywhere else is refused and never requested: another host, http, credentials, a port, another path, a
  query, a scheme-relative URL (7 cases);
- a second redirect is refused;
- Cinemeta's no-such-title bounce is `TitleNotFound`;
- the title and availability routes (library-only and full) answer 200 for a redirected title;
- a missing title is a 404 with the plain sentence, on both routes.

`tests/test_entertainment.py::test_cached_metadata_when_catalog_offline` now expects 404 for an unknown id. Before the
fix, 6 of these failed on c416c90; the 7 refusal cases passed there too, because the old code refused every redirect,
and they now guard that property. After: 25 of 25 pass in the two files, plus 76 in the related catalog, title-cache
and follow files.

**Family promise.** Search → Get & play without a false word: a newer film's sheet now gets its metadata and
availability (`test_the_title_and_availability_routes_work_for_a_redirected_title`), and a missing title no longer
says "temporarily unavailable".

**Limits.**
- The no-such-title rule depends on the bounce shape Cinemeta uses today (`/movie/<id>.json`). Any other second
  redirect stays "unavailable", never a false "no such title".
- A 404 isn't cached, so each open of a missing title asks Cinemeta again, as a 502 did before.
- The availability sheet's own line for a 404 still says "Couldn’t check your library right now." Only the toast
  changed.

## Day 28: trailers play in the app (owner, 2026-11-28)

Owner: "we have good native YouTube trailers, just make them play in app". The title sheet's **Trailer** button used
to open `https://www.youtube.com/watch?v=<id>` in a new tab, leaving the app. Cinemeta gives the id
(`trailers[].source`), and the server sends that watch URL as the title's `trailer`, unchanged.

- **Web:** Trailer opens a dialog over the sheet (`app.js` `openTrailer`, styles `.trailer`): the title's name, ×,
  YouTube's privacy-enhanced player (`youtube-nocookie.com/embed/<id>?autoplay=1&playsinline=1&rel=0&modestbranding=1`)
  and a small "Watch on YouTube" link under it, for when the player is blocked or fails. The frame is created inside
  the tap, so a browser that allows a start with sound after a tap starts it at once. ×, Esc, Back or a tap on the dim
  around it removes the frame, which stops it, and puts the focus back on Trailer. Back has its own history entry,
  so it closes only the trailer, not the sheet. Keyboard: the focus starts on ×, Tab reaches the player and the link,
  and Esc closes. The dialog is 960 px wide at most, and narrower when the window is short, so a phone held sideways
  shows the whole 16:9 picture. **Day 33:** the dialog has no card around the player any more: the 16:9 picture alone, its
  title and × above and the link under it, the player clear (the title's backdrop behind it) until YouTube says it is
  playing, then a fade; a player that never plays or errors becomes one calm line over the backdrop and the link ([UI.md "Day 33: the trailer is its picture"](UI.md#day-33-the-trailer-is-its-picture-2026-12-06-owner-the-preview-looks-ugly-in-its-focus-card-huge-border-around-the-yt-iframe)).
- **iPhone app:** its WebView refused every outside frame. `mobile/src/navigation.ts` `trailerFrame` lets the player
  through (it ships with the next mobile release).
- **Not built:** the TV app and the native Android app have no trailers (the TV app's title page has no Trailer).
  If they get one, Tizen's and the Hisense's web views can likely frame the same player, but nothing here tried it.
- **Not measured:** YouTube's player itself. The kit and the tests have no internet, so nothing here played a real
  trailer, and whether iPhone Safari starts one with sound is untested (the frame is made inside the tap, the
  condition it needs). Security and privacy: [SECURITY.md "Day 28: trailers in the app"](SECURITY.md#day-28-trailers-in-the-app).
- **Bytes:** taken from app.js's room kept for fixes, with no equal trim (ROADMAP "Lead decisions", 2026-11-28).

## Day 28: your library never waits on the catalog

The catalog-wait team, day 28. Under the kit's `--slow-catalog 25` (every Cinemeta fetch 25 s late), the search box's
`/api/library?q=` answered in 16,009-16,011 ms in every run kept under `~/.local/state/clearstream/`. It ran beside
the catalog's own searches (25-37 s), so it was easy to miss.

**The mechanism (confirmed in the code and with a test).** It was not two waits in one request path. Each Library read
(`routers/library.py` `collection`: Home's row, the Library page, the search box's "Your library") first named every
file group from the catalog. A group with no cached title (`cached_titles`) went to `resolve_title`, which waited up
to 8 s for `entertainment.browse` (`asyncio.wait_for(..., 8)`), four groups at a time (`Semaphore(4)`). Only then did
the read filter by `q`. The sandbox's fresh database has five such groups (the Test, HEVC and Long MKV films, Sandbox
Show and Mr Halfway), so 4 + 1 groups took two rounds of 8 s: 16.0 s. A timeout also stored a miss for an hour
(`library:lookup:…`), so the next read in that hour was quick again. In production, 13 of the 24 stored lookups
are misses; 11 of those were past their hour at 23:36 UTC (read-only, counts only). So the first Library read after each hour retries them,
four at a time: about one Cinemeta round trip each on a good link, and 8 s each on a slow one. The web was never the
hold-up: `app.js` `loadSearch` already draws "Your library" as soon as `/api/library` answers, apart from Movies and
TV Shows.

**The fix** (`routers/library.py` `library_titles`, `title_lookup`, `cached_match`):
- A cached title names its group at once, as before.
- Every other group's lookup runs in its own task. The read waits `LIBRARY_TITLE_SECONDS` (1.0 s, the same as Continue
  watching's `LIBRARY_NEXT_WAIT_SECONDS`) for all of them together. A group still unnamed after that shows by its
  file's name and year, as an unmatched file always has.
- A lookup still out carries on (`_lookups`, one per name and year; another read joins it rather than asking again),
  stores its title as before, and names the group on the next read.
- A read that answered before every lookup was in doesn't update the search box's local index
  (`titleindex.library`), which would unflag the titles it couldn't name yet. The next complete read does.
- `resolve_title` itself is unchanged (8 s per lookup, the miss for an hour), so the player's names (`display.py`)
  and the recommendation seeds (`recommend.py`) behave as before.

**Measured.** Tests (`tests/test_d28_catalog_wait.py`, a catalog held until released, 6 unnamed films): the search
box's `/api/library?q=` took 16,023 ms on d4851ef and 1,004 ms with the fix. That is the budget, then the film by its
file's name. Released, the next read names all 6 from the catalog with one search each. A quick catalog names every
film in the first read, as before (a guard). The gate's numbers are under "The gate" below.

**What a member sees now** (PRODUCT.md: seconds, never lies, reliable on a bad connection):
- With the catalog slow or down, Home, the Library and the search box's library results arrive in about a second.
- A film the catalog hasn't named yet shows by its own name, without the catalog's poster, until a later read.
- Movies and TV Shows still wait for the catalog and fail with their own sentence. They are separate requests.
- With a good catalog, nothing changes. Lookups that take longer than the second (two round trips at about 1 s each)
  show one read of plain names, then the poster.

**The gate** (the merge result: d4851ef + this change, image `clearstream-nas:d28catalogwait-d4851ef`, `promises.sh
--calm 6`, 2026-11-29 00:07-00:31 UTC, load 4.7-10.9 at its peaks; logs under
`~/.local/state/clearstream/d28-catalog-wait/gate/`). 4 runs, every promise kept, 0 broken, 0 kit holds:

| Run | Result | `/api/library?q=` |
|---|---|---|
| flags off, `--only 1,2,3` | 3 kept | 9-27 ms (a quick catalog: unchanged) |
| flags off, `--only 2 --slow-catalog 25` | kept (WARN: first key → frame 34.97 s, the catalog's own 25 s search) | 1,006 / 1,007 / 81 ms (was 16,009-16,011) |
| `--deadline-engine`, `--only 1,2,3` | 3 kept; the 2 late checks SKIP (they need the fake qBittorrent) | 13 ms |
| `--deadline-engine --only 2 --slow-catalog 25` | kept (WARN 36.10 s, as above); the late checks SKIP | 1,007 ms |

No fetch failed in those runs (the slow rule answers after its sleep), so the new log line was only exercised by the
tests.

**Limits:**
- Two encodes of one film merge into one card only once the catalog names them, so a read before that shows two cards.
- ~~A lookup that times out still stores a miss for an hour.~~ Fixed in round 2 (below): only the catalog's real
  "no match" stores a miss.

## Remaining work

- ~~**Library lookups after a slow catalog**~~: done in round 2 (the merge desk's review, "Round 2" below).

- **Search, day 1 follow-ups.** Show the respelling on the Browse page, offer "Search instead for 'teh office'", and
  try a second edit on one word if the first finds nothing.
- **Browse breadth** (round 4: done; round 5: page 0 warmed at startup). Possible next steps: a "New" row from
  Cinemeta's `year` catalogs (above); a deadline on a never-fetched page 0's own fill.
- **Persist source health** across restarts. This needs a small table from platform.
- **"Planet Earth" weed-documentary artwork.** Admins now mark such images from the title sheet (round 4). A
  mismatch check (art or genre that doesn't fit the name) is optional and not built.
- **Disambiguator for recommendations.** Typeahead and search results now label namesakes across both kinds
  (round 3); recommendations still don't.
- **Season-pack-only episodes**: the server-side change above, so the chooser stops saying "More versions may
  still appear" for ~35 s.

### The merge desk's review (PR #218, 2026-11-29)

**Fixed by the desk:**
- **MAJOR, shutdown.** Nothing ended the lookups still out. One left running met the catalog's closed client
  (`entertainment.aclose()`), read that as a failed fetch, and stored an hour-long `miss:`, so after a deploy its
  film showed by file name for an hour.
  - `library.drain_lookups()` now cancels them in `main.lifespan`, before the client closes. A cancelled lookup
    stores nothing.
  - Test: `test_shutdown_cancels_the_lookups_still_out_and_stores_no_miss`.
- **MINOR.** A lookup that raised (a locked database) counted as "in", so a read could refresh the suggestion index
  with that title missing. Now only a lookup that returned counts.

**Open, for the team:**
- **MAJOR: a partial answer looks complete, and the page caches it.** On a partial read a film shows under its file
  name, and `q` matches only that name. So "Your library" in the search box drops a film whose catalog title
  differs, and `cachedApi` keeps that answer for 30 s (search box) or 60 s (Home, `findLibraryNext`). A card's `key`
  also changes between reads (`kind:tt…` to `kind:<row id>`). The fix:
  - return `"partial": true`, so the page doesn't cache it and fetches again once about 2 s later;
  - on a partial read, also match `q` against a title already known for that file.
- **MAJOR (the team's own day-29 item): a timeout still stores an hour-long miss.** It can also overwrite a stored
  `tt` id when `detail` times out. On a catalog slower than 8 s the film shows by file name for an hour after the
  catalog recovers. Store a miss only for a real "no match" (or keep it about 60 s after a timeout), and never
  overwrite an id.
- **MINOR: library lookups compete with search and Get & play for the catalog's 6 fetch slots.** `LOOKUPS_AT_ONCE`
  is a new semaphore on each read. Use one module-level semaphore of 2.
- **MINOR: the matching against the title cache runs twice per unnamed group, on the event loop.** Build a dict
  once per read.
- **NIT: the tests replace `_fetch`,** so the 8 s `wait_for` and the miss path are untested.

**Checked and fine:**
- One 1.0 s wait per request, and tasks are never cancelled half-done.
- The household scope is right: every group is looked up before `q` filters, so what A typed changes nothing.
- The log line's host comes from the base URL. Its path kind is one of four words, and its error type comes from
  the exception's class, never its text.
- No blocking IO in the new paths.

### Round 2 (the catalog-wait team, on 07e93be, 2026-11-29)

Each finding was checked against the code first; each fix has a test that fails on 07e93be.

**MAJOR 1: a partial answer looked complete, and the page kept it.** Confirmed. On a partial read, `q` matched only
the file's name, and `cachedApi` kept the answer 30 s (search box) or 60 s (Home, the player's `findLibraryNext`).
- **Named by what the server already holds** (`routers/library.py` `known_titles`). Once a read, off the event loop:
  the film's one cached title of that name and year, as before, or else the cached title of the id an earlier lookup
  stored for it (`library:lookup:…`, read for every group in one query). So "Amélie" from
  `Le.Fabuleux.Destin.2001.mkv` is named, and found by `q`, on a read whose other lookups are still out. A film the
  catalog never named before has no known title, and it still shows by its file's name.
- **The answer says so.** `"naming": true` while any lookup is out. It is not called `partial`, as the desk
  proposed: `availability?library=true` already answers `"partial": true` on every read, and the page keeps that
  answer a minute (`app.js` line 506), so a `partial` check in `cachedApi` would have stopped that caching too.
- **The page** (`app.js`): `cachedApi` never keeps a `naming` answer, so Home, the Library page and the player's next
  episode ask again on their next look. The search box's "In your library" asks once more 2 s on and redraws in place
  (`loadSearch` `run(again)`), with no skeletons and no second "No results" count.
- **Tests:**
  - `test_a_partial_read_says_so_and_names_a_film_by_the_title_already_known`. Before: the film was missing from the
    search box's answer, and there was no flag.
  - `tests/d28_catalog_wait.cjs` (2). The film appears after the one more ask; a `naming` answer is asked again on
    return, and a complete one is still kept (the guard). Both fail on 07e93be's app.js: one ask, then nothing.
- **Bytes** (`scripts/perf-budget.py`): app.js 161,100 served gzip and 134,322 brotli, against 161,101 and 134,331
  before (net −1 and −9). The trims don't change what the code does:
  - `searchGroup` returns the server's answer as it is; its callers read only `items` and whether `corrected` is
    truthy.
  - `openSearchHit` picks its function in one call.
  - `catalogSearchPath` spreads `suggest && {…}`.
  - Four `String(year).slice(0, 4) || null` lose the `|| null`, which their `.filter(Boolean)` made redundant.

  Brotli moved ±100 B per single edit, so the set was chosen by pricing combinations.

**MAJOR 2: a timeout stored an hour-long miss.** Confirmed: `except (ProviderError, TimeoutError): pass` fell
through to the miss, also after a stored id's `detail` timed out.
- Now (`resolve_title`): only the catalog's real "no match" stores the miss (it answered, and no one title
  matched). A timeout or a failed fetch stores nothing, keeps a stored id, and sets an in-memory backoff
  (`state._title_retry`): `RETRY_FIRST` 30 s, doubling to `RETRY_MAX` 300 s, cleared by any answer. A dead catalog is
  asked about each unnamed film at most once in 30 s, then 60, 120…, never every read.
- The 8 s is `LOOKUP_WAIT`, so the tests run the real `wait_for` and the miss path (the desk's NIT).
- **Tests:**
  - `test_an_unanswered_lookup_stores_no_miss_and_waits_a_backoff[hang, fail]`, on an injected clock (`_now`).
    Before: `miss:…` stored.
  - `test_a_stored_title_id_is_never_overwritten_by_a_timeout`. Before: overwritten.
  - The guard `test_guard_the_catalog_s_real_no_match_still_stores_the_miss` (passes before too).

**MINOR: the lookups' share of the catalog.** Each read had its own cap of 4, so reads together could take all 6 of
the catalog's fetch slots from search and Get & play. Now there is one cap of `LOOKUPS_AT_ONCE` = 2 per event loop,
for every read (`_slots`). Test: `test_the_lookups_take_two_of_the_catalog_s_slots_whatever_the_reads` (before: 4).

**MINOR: the title cache was matched twice, on the event loop.** `known_titles` builds a name index once per read in
a thread, and a lookup no longer matches it again (it gets `[]`). The same test counts no second pass.

**Privacy (rule 9).** Two new stores, both in the manifest:
- `state._title_retry`, household: the library's file names, filled the same by every read, never keyed by who read.
- `_slots`, server: no keys.

`known_titles` reads the same household rows the lookups write. B's answer can change because someone's read named a
film earlier, as before (SECURITY.md "Day 28: why a fetch failed"). It never depends on what anyone typed.

**Measured:** the merge gate is under "Round 2's gate" below.

**Round 2's gate.** The merge result is 07e93be (on tip 80c0002) plus this round. Image
`clearstream-nas:d28catalogwait-r2-07e93be`, `promises.sh --calm 6`, 2026-11-29 01:38-01:53 UTC, load up to 11.2.
Logs are under `~/.local/state/clearstream/d28-catalog-wait/gate-r2/`. 4 runs, every promise kept, 0 broken, 0 kit
holds:

| Run | Result | `/api/library?q=` |
|---|---|---|
| production's flags (`--deadline-engine --env CLEARSTREAM_GREEDY=true`), `--only 1,2,3` | 3 kept (promise 2 judged: press → first frame 4.42 s); the 2 late checks SKIP (they need the fake qBittorrent) | 20 ms |
| flags off, `--only 1,2,3` | 3 kept | 12-28 ms |
| production's flags, `--only 2 --slow-catalog 25` | kept (WARN: first key → frame 37.58 s, the catalog's own search); late checks SKIP | 1,006 / 1,008 ms |
| flags off, `--only 2 --slow-catalog 25` | kept (WARN 34.64 s, as above) | 1,002-1,012 ms, then 70 ms |

No catalog fetch failed in these runs (0 `catalog fetch failed` lines in the app's logs).

**The trade-off (measured above).** With the catalog slower than `LOOKUP_WAIT` (8 s), each lookup times out, so no
miss is stored any more. A read made while a lookup is out waits its 1 s budget. Round 1 stored the hour-long miss,
so its later reads were quick, and the film stayed plain for an hour. The fetch itself is shielded and goes on, so it
fills the catalog's row. The lookup after the backoff reads that row and names the film. A dead catalog costs a
lookup every 30 s, doubling to 5 min, for each film it never named.

**Round 2: the desk's test fix (PR #218, 2026-11-29).** In the whole node suite,
`tests/d28_catalog_wait.cjs` "a naming answer is never kept…" failed with `5 !== 4` while it passed alone. This was
the test, not the page:
- `asked()` counts requests, not answers. The guard's next search could start while the 4th ask was still out.
- `cachedApi` keeps that ask as `pending`, and the search to "other" aborts it. So coming back asked a 5th time.

The test now waits for the 4th answer to land before taking `settled`, plus two frames for the answer's handlers to
keep it. That is a resource-timing entry with `responseEnd`.

Probe: 8 copies at a time, twice. The old test failed 4 of 16 (each `5 !== 4`); the new one passed 16 of 16.

Day 29: the 2 s re-ask timer isn't cancelled when the user moves to another search, so a stale re-ask still goes out.
It's harmless, and fixing it costs app.js bytes.

## Day 29: artwork connectors (2026-12-02)

> Day 35: a fifth connection joined the list, the first with no key: **Apple TV movie chart** (off until turned on), the
> regional chart behind the idle screen's "#1 movie on Apple TV in the US". See IDLE.md "The chart" and SECURITY.md
> "Day 35: the idle chart connection".

The owner asked: "is there any site or saas that would let you get more creatives for each film". Then: "these need to
be setup as connectors controllable in settings".

Cinemeta gives each title one poster and one backdrop. The brief said one logo too, but nothing read a logo:
`Title` had no logo field on 6d244b6. TMDB and Fanart.tv offer many images per title, with languages and votes, plus
title logos and episode pictures.

### Settings → Connectors

The administrator's Settings has a Connectors panel (`app/static/connectors.js`). app.js imports it only for the
administrator. It has one card each for TMDB, Fanart.tv, MediUX and OpenSubtitles, and each card has:
- an on/off switch;
- write-only key fields, shown as "Set ••••last4" (a password shows no last four), with Replace and Clear;
- a Test button: one call from the server, answered "Working." or the kind of error.

The routes are under `/api/admin/connectors` (admin; changes need CSRF). The keys are in `app/connectors.py`, a 0600
file, seeded at every start from the `*_FILE` settings: a field from its file follows a changed file, and a field set in
Settings keeps Settings' value (round 3). OpenSubtitles now reads its key and account from here too
(`subfinder.provider_from(settings, store)`), so turning it off stops finding subtitles. Security:
docs/SECURITY.md "Day 29: connectors".

### Picks (`app/artsource.py`)

The rules, as ROADMAP "Lead decisions" rows (2026-12-02):

- **Hero backdrop.** TMDB's textless backdrops, best voted first (votes shrunk toward 5 for few voters), then Fanart.tv's
  backgrounds by likes. Up to 3 are measured for brightness: the mean of a 16x9 grey thumbnail from TMDB's `w300`
  rendition, made by ffmpeg. The first at or over `DARK` (60/255) is chosen; else the brightest measured.
- **Logo.** TMDB's best-voted PNG in the household language, else Fanart.tv's most liked (`hdmovielogo`,
  `hdtvlogo`, then the older kinds), then the same in English. An SVG is never chosen, because it can't be resized here.
- **Card poster.** TMDB's best voted in the household language, else English, else any.
- **Episode pictures.** TMDB's `still_path` per episode, 20 seasons per call, at most 40 seasons.

`EntertainmentCatalog._normal` puts the picks in place of Cinemeta's images: `poster`, `backdrop`, the new `logo`, and
each episode's new `still`. `scrub` does the same for saved payloads (My List, slates). An administrator's "Wrong
artwork" mark still hides whatever is shown. With every connector off, or a title with no picks, Cinemeta's images stay.

### The sweep

`artsource.run_forever` starts 60 s after startup and runs a round every 10 minutes.
- **Which titles.** Up to 60 per round (about 130 TMDB calls), skipping any whose picks are fresh. In order:
  - the household titles (the title index's shared entries: the library first, then Browse by place);
  - then the first 40 of every genre's popular list, films and shows, by rank across genres (`catalog_titles`).

  Home's hero and rows are recommendations drawn from those lists (app/recommend.py). On 2026-12-02 the sandbox's
  hero, "The Night Of", was in none of the household titles, so a household-only sweep never dressed it. The server
  asks for every genre with no account. It never sweeps the pages a member's tastes asked for, because those follow
  the member's watches and My List. Picks are fresh for 30 days. A title no
  connector knows is retried after 7 days, and a failed lookup after 1 hour.
- **Calls.** A film costs 2 TMDB calls plus 1 Fanart.tv call; a show costs 1 more TMDB call per 20 seasons. Rate
  limits: at most 4 TMDB calls a second (TMDB allows about 50) and 1 Fanart.tv call a second. A 429 ends the round.
- **Storage.** Picks are kept in `artpicks.json` beside the title index, at most 4,000 titles.
- **After each round.** The picked images of the first 300 of those titles are pre-encoded into the household art
  folder, about 120 MB of its 256 MB cap (docs/ARTWORK.md "Day 29: our origin only").

A member's search, title sheet or picture never starts a lookup. That keeps the picks household state. Tested in
`test_a_members_browsing_never_starts_or_changes_a_connector_lookup`.

### Round 2: the sweep's first titles

`CLEARSTREAM_ART_SWEEP_FIRST` lists titles each round looks up before any other, as `movie/tt…` or `series/tt…`,
comma separated (`artsource.first_titles`, `sweep_titles`; anything else is ignored). It is set by whoever runs the
server, never by a member's request. The kit sets it for the title a sandbox features, so the blind re-judge's Home
hero has its backdrop and logo within the first round:

```bash
SBX_ENV_CLEARSTREAM_ART_SWEEP_FIRST=series/tt2401256 scripts/sandbox/sandbox.sh up NAME --image IMG ...
```

The sandbox still needs the keys entered in Settings → Connectors (the kit copies no keys). Test:
`test_the_server_s_first_titles_come_before_every_other`.

### MediUX

MediUX publishes no API documentation. Its own client, AURA (github.com/mediux-team/aura), checks a key with
`GET https://images.mediux.io/users/me` and a Bearer token, and reads sets by TMDB id over GraphQL (`movies_by_id`,
`shows_by_id`). The owner's key was refused there on 2026-12-02 (`401 INVALID_CREDENTIALS`), and on api.mediux.pro too.
On the same day, `api.mediux.io` didn't resolve and `mediux.io` answered 530. AURA's README says personal tokens are
not out yet. So the MediUX card stores the key and its Test says "refused", but no MediUX art is fetched. Next: when a
key passes the Test, read `movies_by_id` / `shows_by_id` and add its posters as candidates.

### Measured

- **Live smoke** (`tests/live_d29_connectors.py`, opt-in, never in CI; one call each, 2026-12-02 16:5x UTC): TMDB ok,
  Fanart.tv ok, OpenSubtitles ok, MediUX rejected.
- **A real sweep of 4 titles** (The Matrix, Breaking Bad, Inception, Groundhog Day; trial script in
  `~/.local/state/clearstream/artwork/research/`):
  - 9 TMDB calls and 4 Fanart.tv calls;
  - every title got a TMDB poster, a textless backdrop with brightness 92–188 and a PNG logo;
  - Breaking Bad got 62 episode pictures.

### Tests

- `tests/test_d29_connectors.py` (20), with fake connectors on the mock transport:
  - the store's 0600 file and its seed;
  - the admin's API and a member's 403;
  - Test's error kinds;
  - the rules and roles;
  - the sweep, its genre lists and a 429;
  - the member A/B tests;
  - an uncached picture's instant 307 and its WebP made behind it (round 3);
  - a changed key file re-seeding its field unless Settings set it (round 3);
  - the hero's logo asked at `w=800` (UI round 6, #331), which was a 422 before, and a poster asked at 800 getting
    its 342;
  - a logo's transparency and the brightness measure (with ffmpeg).
- `tests/d29_artwork_web.cjs` (7): the page side.
- Updated for the changed miss and failure: `tests/test_artwork.py`, `tests/test_d26_privacy_catalog.py` (two art
  tests) and `tests/home_runtime.cjs`.

### Bytes

| File | Merged tree (2d6fce9, UI round 6 merged, + this) | Change | Ceiling |
|---|---|---|---|
| app.js, gzip | 162,434 | +120 (2d6fce9: 162,314) | 162,480 |
| app.js, Brotli | 135,709 | +93 (2d6fce9: 135,616) | 135,750 |
| connectors.js (administrator only, its own budget) | 1,451 served | new | — |

The lead accepted these on 12-02; the day-29 lean owes them back (ROADMAP).

### Limits and next

- Picks follow the household language (`CLEARSTREAM_HOUSEHOLD_LANGUAGE`), not each account's. Per-account picks need
  per-account title bodies.
- A title only one member searched keeps Cinemeta's art (by decision, above).
- The TV apps get the TMDB URLs but show no logo or episode picture yet.
- TMDB's terms ask for its notice wherever its pictures show. It is in Settings → About for everyone.
