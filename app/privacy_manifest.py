# A table: one entry and its reason per line or two, read down the page.
# ruff: noqa: E501
"""Every store more than one request can reach, and whose it is (day 27; docs/SECURITY.md "Privacy checklist").

tests/test_platform_privacy_caches.py scans app/ for module-level containers that functions change, ``lru_cache``s,
attributes set on the AppState, containers of long-lived objects and the SQLite tables, and fails when one is missing
here or an entry here names nothing that still exists. Day 26 needed four privacy rounds because such caches kept
turning up one layer down (PT-88); this list is the record, so the next one is classified when it is written.

Scopes:
- ``member``: one account's data, kept apart per account; ``test`` names the member-A/B test that proves it.
- ``household``: shared by design, what every member is shown or can reach anyway (the library, Browse/Home slates,
  the title index). Entries tagged ``[library file]`` are a library file's own facts (its probe, keyframes,
  subtitles, thumbnails): the same for every member, but warmed by whoever played it, so a member's first use after
  another's is faster. That extends the lead's 2026-11-27 household decision from the library list to playing a
  library file; the lead confirms or splits it (ROADMAP "Lead decisions").
- ``server``: no member data (configuration, locks, tasks, metrics), or counts kept per account that never answer
  another account (caps and limiters keyed by the account or sign-in).
- ``none``: reachable by one request at a time only (startup, a legacy migration).
- ``member-unproven``: looks member-sensitive and isn't proven per member. Allowed only for the keys in DEBT.

An entry covers what its store holds (``_members`` covers each Member's parsed titles).
"""

from __future__ import annotations

SCOPES = {"member", "household", "server", "none", "member-unproven"}

D26 = "tests/test_d26_privacy_catalog.py::"
D27 = "tests/test_d27_privacy_debt.py::"
SCREENS = "tests/test_screens.py::"
GREEDY = "tests/test_d27_greedy.py::"
PRESENCE = "tests/test_d27_presence.py::"
D29 = "tests/test_d29_connectors.py::"

STORES: dict[str, dict[str, object]] = {
    # ------------------------------------------------------------------ the catalog (Cinemeta) and its caches
    "table:entertainment_cache": {
        "scope": "member", "test": [D26 + "test_b_first_search_of_a_term_a_searched_is_its_own_fetch",
                                    D26 + "test_b_first_title_sheet_or_save_of_a_title_a_opened_is_its_own_fetch"],
        "reason": "PT-88: a member's searches and titles in its own rows (member_key); shared rows for household titles "
                  "and the server's own lookups, which a member's saved titles still read (PT-88b, SECURITY.md)"},
    "app/entertainment.py:EntertainmentCatalog._members": {
        "scope": "member", "test": [D26 + "test_b_first_open_costs_the_same_work_whether_or_not_a_opened_it",
                                    D26 + "test_b_opens_never_evict_a_s_copies"],
        "reason": "account -> its parsed titles, each with its own recency and budget (PT-88)"},
    "app/routers/library.py:state.<LIBRARY_BUILDS in collection>": {
        "scope": "member",
        "test": ["tests/test_d37_library_typing_build.py::test_b_first_typed_search_costs_a_build_whether_or_not_a_typed",
                 "tests/test_d37_library_typing_build.py::test_a_level_change_builds_again",
                 "tests/test_d41_save_identity.py::test_r3_p1_a_typed_search_never_answers_the_name_made_again_from_the"
                 "_old_accounts_build"],
        "reason": "#507 review m4: account -> its own library build (with its played marks and level filter) for "
                  "LIBRARY_Q_SECONDS, read back only by its own ?typing=1 search; keyed by account, level and admin, no "
                  "cap, so no account's build evicts another's; day 41 r3: reused only for the same account generation "
                  "and playback-change count, so a name made again never reads the removed account's build; #248: "
                  "and the library's stock (count, newest id, newest indexed_at), so a film added meanwhile builds again"},
    "app/routers/library.py:state.<LIBRARY_BUILDING in collection>": {
        "scope": "member",
        "test": ["tests/test_lib248_typing.py::test_b_typed_read_never_waits_for_a_s_build",
                 "tests/test_lib248_typing.py::test_a_failed_build_lets_the_letter_waiting_for_it_build_its_own"],
        "reason": "#248: account -> (key, future) of its library build running now, so its next typed letters wait "
                  "for it instead of building again; same key as LIBRARY_BUILDS, one entry an account, removed when "
                  "the build ends (failed too), so no account ever waits for another's build"},
    "state._title_bodies": {
        "scope": "member", "test": [D26 + "test_b_first_open_costs_the_same_work_whether_or_not_a_opened_it",
                                    D26 + "test_b_opens_never_evict_a_s_copies"],
        "reason": "account -> its serialized title sheets (PT-88)"},
    "state._title_reads": {
        "scope": "member",
        "test": ["tests/test_d27_slow_catalog_sheet.py::test_member_b_never_gets_a_title_only_member_a_searched",
                 "tests/test_d27_slowcat_review.py::test_deleting_or_signing_out_an_account_drops_its_reads_still_out"],
        "reason": "day 27: (account, kind, id) -> its own catalog title read still out (routers.entertainment.title_soon), "
                  "or failed for READ_FAILED_KEPT s; another member's never shortens its wait; dropped at sign-out"},
    "app/entertainment.py:EntertainmentCatalog._refreshes": {
        "scope": "member", "test": D26 + "test_b_first_title_sheet_or_save_of_a_title_a_opened_is_its_own_fetch",
        "reason": "in-flight Cinemeta fetches by row key; a member's key is its own row, never joined to another's"},
    "app/entertainment.py:EntertainmentCatalog._details": {
        "scope": "household",
        "reason": "titles parsed from the shared rows: household titles and the server's lookups (members' own: _members)"},
    "app/entertainment.py:EntertainmentCatalog._index": {
        "scope": "member",
        "test": [D26 + "test_what_b_opened_never_reaches_a_s_library_matches_or_download_names"],
        "reason": "cached_titles(account): the shared rows plus that account's own (PT-88b); callers pass the viewer or "
                  "nobody (library, recommendation seeds, playback, health, Downloads names). Content per viewer; one "
                  "index of every member's rows, so its rebuilds show how much others opened, not what"},
    "app/entertainment.py:EntertainmentCatalog._generation": {
        "scope": "server",
        "reason": "per account: how often its part was forgotten, so a fetch in flight then writes no row (PT-88b); "
                  "a counter no answer reads (test_d26_privacy_catalog.py::test_a_fetch_in_flight_when_the_account_goes_writes_no_row)"},
    "app/entertainment.py:EntertainmentCatalog._stale": {
        "scope": "server", "reason": "which cache keys changed since _index was built; never answers a request itself"},
    "app/entertainment.py:EntertainmentCatalog._browsed": {
        "scope": "household", "reason": "Browse's last good answer per title: the lists every member is shown"},
    "app/entertainment.py:EntertainmentCatalog._pages": {
        "scope": "household", "reason": "Browse's upstream pages (kept shared by decision, SECURITY.md PT-88)"},
    "app/entertainment.py:EntertainmentCatalog._page_retry": {
        "scope": "household", "reason": "Browse page path -> its next background refetch"},
    "app/entertainment.py:EntertainmentCatalog._page_failed": {
        "scope": "household", "reason": "Browse page path -> until when its failure answers at once"},
    "app/entertainment.py:EntertainmentCatalog._revalidating": {
        "scope": "household", "reason": "Browse page path -> its background refetch"},
    "app/entertainment.py:EntertainmentCatalog._detail_failed": {
        "scope": "household", "reason": "the editorial fallback's failed lookups (Browse/Home slates), by title path"},
    "app/entertainment.py:EntertainmentCatalog._editorial_late": {
        "scope": "household", "reason": "editorial fallback lookups that outlived a deadline (Browse/Home slates)"},
    "app/entertainment.py:EntertainmentCatalog._editorial_jobs": {
        "scope": "household", "reason": "the editorial fallback's running lookups (Browse/Home slates)"},
    "app/entertainment.py:EntertainmentCatalog._hidden": {
        "scope": "server", "reason": "the administrator's 'Wrong artwork' marks over the seed entries"},
    "app/entertainment.py:EntertainmentCatalog._art_stored": {
        "scope": "server", "reason": "the stored 'Wrong artwork' marks, read once"},
    "app/entertainment.py:EntertainmentCatalog._writes": {
        "scope": "server", "reason": "cache writes still running past their wait; no keys"},
    "app/entertainment.py:_title_aloud()": {
        "scope": "household", "reason": "#130: a library title's name -> its words as said; called only with titles every "
        "member is shown, never with a search (entertainment.hearing reads the search once and keeps nothing)"},
    "app/entertainment.py:known_titles()": {
        "scope": "server", "reason": "#108: the bundled app/known_titles.json, read once; public catalog names only, "
        "never anything typed"},
    "app/titleindex.py:TitleIndex.entries": {
        "scope": "household", "reason": "the search box's shared titles: Browse pages and the library only (day 24)",
        "test": "tests/test_d24_suggest.py::test_d24_the_seed_reads_browse_pages_only_never_search_answers_or_title_sheets"},
    "app/titleindex.py:TitleIndex.unmatched": {
        "scope": "household", "reason": "library titles the catalog has no id for (day 34): the Library listing every "
        "account sees, as the library flag on entries is; no account's own search or watch",
        "test": "tests/test_d34_find_owned.py::test_d34_an_owned_title_is_one_to_every_account_that_may_see_the_library"},
    "app/titleindex.py:TitleIndex.accounts": {
        "scope": "member", "reason": "account -> its own searched titles, suggested to it only",
        "test": ["tests/test_d24_suggest.py::test_d24_one_accounts_search_is_suggested_to_it_never_to_another",
                 "tests/test_d24_suggest.py::test_d24_one_accounts_opens_and_searches_never_change_another_accounts_order"]},
    "app/titleindex.py:TitleIndex._tasks": {"scope": "server", "reason": "the index's background saves; no keys"},
    "app/episodeindex.py:EpisodeIndex._tasks": {"scope": "server", "reason": "the episode index's background build; no keys"},
    "app/episodeindex.py:EpisodeIndex._refused": {"scope": "household", "reason": "library show ids Cinemeta answered but the episode index can't keep, not fetched again until the next full build; no accounts, no search text"},
    # ------------------------------------------------------------------ day 32: what the install can grab (app/grab.py)
    "state._grab_downloads": {"scope": "server", "reason": "the download client's reading (ok, no VPN, down) and when "
                              "it was taken: the server's own state, the same for every account; never a request"},
    "state._grab_reading": {"scope": "server", "reason": "the background task re-reading _grab_downloads"},
    "state._grab_fails": {"scope": "server", "reason": "failed download-client readings in a row (#407 B1), the server's"},
    "state._grab_refused": {"scope": "server", "reason": "why the download client last refused an add (vpn or down) and "
                            "when: the server's own state, the same for every account (#407 S2)"},
    "state._titles": {"scope": "household", "reason": "the TitleIndex itself (its entries are classified above)"},
    "state._episode_claims": {"scope": "server", "reason": "next-ready PR 2: (title, season, episode) -> which service "
                               "(ready-ahead or smart) is searching or just added it, so only one starts it; no "
                               "account, never read by any response"},
    "state._episodes": {"scope": "household", "reason": "cold search's EpisodeIndex (docs/COLD-SEARCH.md): public Cinemeta episode names of popular shows and the household library's shows (their ids are in its cache file); no search text, no accounts"},
    "state._switch_lock": {"scope": "server", "reason": "a lock: one VPN Switch at a time (admin only, no data)"},
    "state._row_openings": {"scope": "server", "reason": "#322: (info hash, film) -> when looked and the library id "
                            "whose opening is here; no account (each row is still filtered by who may see it)"},
    "state._row_looks": {"scope": "server", "reason": "#322: the running looks behind _row_openings, by the same key"},
    "app/artwork.py:ArtCache._making": {
        "scope": "member", "test": D26 + "test_b_gets_no_backdrop_a_search_pre_encoded",
        "reason": "encodes running, by ArtCache.key(url, account): each member's own copy (PT-88)"},
    "app/artwork.py:ArtCache._failed": {
        "scope": "member", "test": D26 + "test_b_gets_no_backdrop_a_search_pre_encoded",
        "reason": "failed encodes, by the same per-account key as _making"},
    "app/artwork.py:ArtCache._budget": {
        "scope": "server", "reason": "per-sign-in encode budget: timestamps only, one sign-in's never spends another's"},
    "app/artwork.py:ArtCache._relays": {
        "scope": "member", "test": "tests/test_artwork.py::test_concurrent_misses_share_one_upstream_fetch_streamed_as_it_arrives",
        "reason": "upstream fetches running now, by (member's image key, canonical URL): a fetch "
                                     "one member started is never another's shortcut (PT-88, day 38)"},
    "app/artwork.py:ArtCache._kept": {
        "scope": "member", "test": "tests/test_artwork.py::test_concurrent_misses_share_one_upstream_fetch_streamed_as_it_arrives",
        "reason": "finished fetches kept a moment (RELAY_KEEP) under the same per-member key"},
    "app/artwork.py:ArtCache._relay_failed": {
        "scope": "member", "test": "tests/test_artwork.py::test_concurrent_misses_share_one_upstream_fetch_streamed_as_it_arrives",
        "reason": "failed upstream fetches, by the same per-member key, until they may be retried"},
    "state._art_cache": {"scope": "member", "test": D26 + "test_b_gets_no_backdrop_a_search_pre_encoded",
                         "reason": "the ArtCache itself (its files are named per account, PT-88)"},
    "state._art_members": {"scope": "member", "test": [D26 + "test_a_re_created_name_starts_with_no_images",
                                                            D26 + "test_b_gets_no_backdrop_a_search_pre_encoded"],
                           "reason": "account -> its art salt (account_activity.created_at), so a name made again "
                                     "starts with no images; forgotten with the account (PT-88b)"},
    # Day 29: artwork connectors (docs/SECURITY.md "Day 29: connectors"). The picks are filled only by the server's own
    # sweep over household titles; a member's request never starts, joins or changes a lookup (D29 tests).
    "app/artsource.py:ArtSources.picks": {
        "scope": "household",
        "reason": "imdb id -> the connectors' picks for a household title (library, Browse) or one in every genre's "
                  "popular top 40, which the server asks for itself; written only by the sweep "
                  "(" + D29 + "test_a_members_browsing_never_starts_or_changes_a_connector_lookup)"},
    "app/artsource.py:ArtSources.calls": {
        "scope": "server", "reason": "counts of the sweep's upstream calls per service; no title, no account"},
    "state._artsources": {"scope": "household", "reason": "the ArtSources itself (its picks are classified above)"},
    # Day 34: the card glow (docs/UI.md "Day 34: the card glow"). A poster's four glow colours, read once by the server's
    # own worker; a colour says nothing a member is not shown anyway (the picture), so it is household state.
    "app/arttint.py:Tints._by": {
        "scope": "household",
        "reason": "poster url -> its four glow colours (27 characters) or a TTL-bounded missing marker (none:<epoch>) "
                  "after an upstream 404/410, filled only by the worker"},
    "app/arttint.py:Tints._want": {"scope": "household", "reason": "poster urls waiting for the worker; no account"},
    "app/arttint.py:calm()": {"scope": "household", "reason": "tint string -> calmed tint, a pure function of a poster colour; no account"},
    "app/arttint.py:Tints._retry": {"scope": "household", "reason": "poster url -> when to try it again; no account"},
    "state._tints": {"scope": "household", "reason": "the Tints itself (its table is classified above)"},
    # Day 36: age ratings and "Ratings allowed" (docs/PARENTAL.md). A title's certification is what its own page says
    # to everyone; a person's level is household data the administrator sets and only that person's requests read.
    "app/ratings.py:Ratings.entries": {
        "scope": "household", "reason": "imdb id -> its certification and descriptors from TMDB, filled only by the "
                                        "server's own sweep and artwork lookups; no account in key or value"},
    "app/ratings.py:Ratings.levels": {
        "scope": "member", "reason": "account -> its level; a request reads only its own account's (and the "
                                     "administrator's list sees all), so one person's level never changes another's list",
        "test": "tests/test_ratings.py::test_a_levels_filtering_is_per_person"},
    "app/ratings.py:Ratings.grants": {
        "scope": "member", "reason": "account -> digests of the copies its own release lookups offered it (a restricted "
                                     "person's Get & play and Download may add only these); never read for another account",
        "test": "tests/test_ratings.py::test_the_download_ways_in_are_closed_unless_an_allowed_title_offered_the_copy"},
    "state._ratings": {"scope": "household", "reason": "the Ratings itself (its tables are classified above)"},
    # Still only in cinemas (docs/GET-AND-PLAY.md). A film's cinema and digital dates live in Ratings.entries (household,
    # above). Nothing here holds an account or a title, and no request makes a network call because of it.
    "app/ratings.py:Ratings.wanted": {
        "scope": "household", "reason": "one sweep round's copy of cinema._wanted (film ids whose dates it asks for first)"},
    "app/cinema.py:_wanted": {
        "scope": "household", "reason": "film id -> when a release lookup last ran for it (whoever asked), read only by the "
                                        "server's own ratings sweep to fetch that film's dates first; shown to nobody. What "
                                        "it causes, a film's dates, is household like an artwork lookup's certification"},
    "app/cinema.py:_exempt": {
        "scope": "household", "reason": "film id -> (until, the library holds a healthy copy someone watched past half): "
                                        "the lead's rule lifts the words for the whole household, like the library itself; "
                                        "no account in key or value"},
    "app/cinema.py:_checking": {"scope": "server", "reason": "film ids whose library check is running in a worker thread"},
    "app/cinema.py:_logged": {"scope": "server", "reason": "film id -> the day its one log line was written (no title)"},
    "app/cinema.py:_fired": {
        "scope": "server", "reason": "film id -> (cinema age, digital gap, copies pushed down) until the sweep writes the "
                                     "line; no title, no account"},
    "app/cinema.py:enabled": {"scope": "server", "reason": "the CLEARSTREAM_CINEMA_ONLY switch, set once at startup"},
    "app/cinema.py:exempt_check": {"scope": "server", "reason": "the library check function, set once at startup"},
    "app/connectors.py:Store._data": {
        "scope": "server", "reason": "the administrator's connector switches and keys (0600 file); no member data"},
    "app/connectors.py:Store.tested": {
        "scope": "server", "reason": "each connector's last Test result (ok or an error kind) for the administrator"},
    "state._connectors": {"scope": "server", "reason": "the connectors Store itself (classified above)"},
    # Day 35: the idle screen's regional chart (docs/IDLE.md "The chart"). Apple's public Top Movies for one country,
    # keyed by the country code alone; nothing of the asking member is in a key, a request or a value.
    "app/charts.py:Charts._by": {
        "scope": "household", "reason": "country code -> (expiry, the chart's matched catalog titles with their ranks): "
                                        "public chart data, the same for every viewer; no account in key or value"},
    "app/charts.py:Charts._jobs": {
        "scope": "household", "reason": "country code -> the one read of that chart in flight (joined, never per account)"},
    "state._charts": {"scope": "household", "reason": "the Charts itself (its tables are classified above)"},
    # Day 31: the ways in and the VPN (docs/SECURITY.md "Day 31: access and VPN connectors").
    "app/access.py:_seen": {
        "scope": "server",
        "reason": "door (cloudflare, tailnet) -> when a visit last came in by it and the address it named: the "
                  "server's own ways in for the administrator's Connectors page; no account, path or title "
                  "(tests/test_d31_access_connectors.py::test_the_door_record_holds_no_account_or_path)"},
    "state._access": {"scope": "server", "reason": "the connectors' files (0600 secrets, the administrator's choices)"},
    "state._lookup_limiter": {
        "scope": "member", "test": D27 + "test_b_check_again_is_never_refused_for_a_s_presses",
        "reason": "'Check again' and new-search buckets per member (refresh:title:<title>@<account>, day 27), plus "
                  "refresh:server, a count of the household's presses that names no title or account"},
    # ------------------------------------------------------------------ release lookups (Get & play, search)
    "app/watch.py:ReleaseFinder._cache": {
        "scope": "member", "test": [D26 + "test_b_release_lookup_costs_the_same_with_or_without_a_s"],
        "reason": "release lookups keyed (account, kind, id, season, episode), 16 per member (PT-88b); the server's "
                  "own (Follow, ready-ahead) under account None"},
    "app/watch.py:ReleaseFinder._inflight": {
        "scope": "member", "test": [D26 + "test_b_release_lookup_costs_the_same_with_or_without_a_s"],
        "reason": "release lookups under way, the same per-member key: B never joins A's (PT-88b)"},
    "app/watch.py:ReleaseFinder._namesakes": {
        "scope": "member", "test": D27 + "test_b_namesake_checks_never_spare_or_push_out_a_s",
        "reason": "namesake verdicts keyed (account, kind, id) from the member's own catalog row (PT-88b), each "
                  "account in its own budget (NAMESAKE_MEMBER 256; the server's NAMESAKE_ENTRIES, day 27)"},
    "app/routers/entertainment.py:state.<attr in searching>": {
        "scope": "member", "test": [D26 + "test_b_release_lookup_costs_the_same_with_or_without_a_s"],
        "reason": "the route's and plans' running release searches: keys of _inflight, per member (PT-88b); their "
                  "count feeds a server-wide cap of 8, which shows how much others search, not what"},
    "app/sourcehealth.py:SourceHealth.readings": {
        "scope": "server",
        "reason": "Rackett's per-source health readings polled by the server every 5 min (day 34); administrator-only, "
                  "no member data"},
    "state._sourcehealth": {
        "scope": "server",
        "reason": "the app's Rackett source-health poller (app/sourcehealth.py, day 34); no member data"},
    "app/providers/catalog.py:CatalogProvider._typed": {
        "scope": "member", "test": ["tests/test_d34_fast_search.py::test_b_identical_search_never_takes_a_s_late_answer"],
        "reason": "typed searches' member queries and their late answers by (ASKING, indexer, query), each member in "
                  "its own LATE_MEMBER (day 34); None: the server's. Its server-wide count of late answers per indexer "
                  "(LATE_PER_INDEXER) says how busy an indexer is, never what anyone searched"},
    "app/providers/catalog.py:LocalIndexProvider._answers": {
        "scope": "member", "test": [D26 + "test_b_typed_search_asks_the_local_index_whether_or_not_a_searched_the_same"],
        "reason": "the local index's recent answers, per member through the ASKING context (PT-88b); None: the server's"},
    "app/indexfiles.py:_kept": {
        "scope": "member", "test": ["tests/test_d378_real_copy.py::test_b_lookup_of_a_list_a_read_asks_the_index_itself"],
        "reason": "#378 part 2: the local index's file lists by (ASKING, hash), each member in its own KEEP_MEMBER; "
                  "None: the server's"},
    "app/indexfiles.py:_quiet": {
        "scope": "server",
        "reason": "#378 part 2: when the local index's GraphQL last failed or was slow, by its address; no member data"},
    "app/providers/declarative.py:TTLCache._data": {
        "scope": "member", "test": D27 + "test_b_public_source_search_costs_the_same_with_or_without_a_s",
        "reason": "each source's pages by (ASKING, query), each member in its own MEMBER_PAGES (day 27); None: the "
                  "server's"},
    "app/providers/declarative.py:DeclarativeProvider._locks": {
        "scope": "member", "test": D27 + "test_b_public_source_search_never_joins_a_s_in_flight",
        "reason": "one fetch per (ASKING, query) at a time: B never waits on A's fetch or reads its answer (day 27)"},
    "app/providers/catalog.py:CatalogProvider._resolved": {
        "scope": "member", "test": D27 + "test_b_release_tokens_never_reach_spare_or_push_out_a_s",
        "reason": "resolved downloads by token, a token being one search's own; each searcher's in its own "
                  "RESOLVED_MEMBER (day 27; the server's RESOLVED_MAX)"},
    "app/providers/catalog.py:CatalogProvider.download_refs": {
        "scope": "member", "test": D27 + "test_b_release_tokens_never_reach_spare_or_push_out_a_s",
        "reason": "searcher (ASKING) -> its tokens -> their download URLs, each in its own REFS_MEMBER (day 27)"},
    "app/providers/catalog.py:CatalogProvider.outcomes": {
        "scope": "server", "reason": "source health by source key (ok, slow, failed), for the administrator"},
    "app/providers/catalog.py:CatalogProvider.times": {
        "scope": "server", "reason": "source answer times by source key, for the administrator"},
    "app/providers/catalog.py:CatalogProvider._indexers": {
        "scope": "server", "reason": "the indexer list a catalog source offers, refreshed on a TTL"},
    "app/providers/linux_distros.py:LinuxDistroProvider._cache": {
        "scope": "server", "reason": "the built-in public distro list, one answer for every query"},
    "app/providers/__init__.py:ProviderRegistry.providers": {"scope": "server", "reason": "configured sources"},
    "app/providers/__init__.py:ProviderRegistry.enabled": {"scope": "server", "reason": "enabled source ids"},
    # ------------------------------------------------------------------ downloads (qBittorrent)
    "state._finished_cache": {
        "scope": "member", "test": [D27 + "test_b_library_reads_a_download_as_if_nobody_had_looked",
                                    D27 + "test_b_pack_progress_and_file_lists_cost_the_same_with_or_without_a_s"],
        "reason": "a download's finished files by (qbit.ACCOUNT, hash), 30 s, each account in its own LOOKS_MEMBER "
                  "(day 27, watch.keep_look); None: the server's own work"},
    "state._files_cache": {
        "scope": "member", "test": [D27 + "test_b_library_reads_a_download_as_if_nobody_had_looked",
                                    D27 + "test_b_pack_progress_and_file_lists_cost_the_same_with_or_without_a_s"],
        "reason": "a download's file list (PT-60) by (account, hash), kept as _finished_cache is"},
    "state._pack_progress_cache": {
        "scope": "member", "test": D27 + "test_b_pack_progress_and_file_lists_cost_the_same_with_or_without_a_s",
        "reason": "a pack's per-file progress by (account, hash), kept as _finished_cache is"},
    "state._download_looks": {
        "scope": "member", "test": D27 + "test_b_playback_info_never_says_arriving_from_a_s_looks",
        "reason": "playback-info's looks at a download by (account, hash): 'arriving' compares a viewer's own (day 27)"},
    "app/qbit.py:QbitClient._read_cache": {
        "scope": "server",
        "reason": "qBittorrent's whole-list reads (one second), the same ask for every account; one download's reads "
                  "(files, properties) per qbit.ACCOUNT (day 27). One 128-entry list: volume, not content"},
    "app/qbit.py:QbitClient._reads": {"scope": "server", "reason": "qBittorrent reads in flight, keyed like _read_cache"},
    "app/qbit.py:QbitClient._read_tasks": {"scope": "server", "reason": "qBittorrent read tasks; no keys"},
    "app/qbit.py:QbitClient._parsed": {"scope": "server", "reason": "each shared read's JSON, parsed once (PT-68)"},
    # The opening engine's router (app/engine.py; only with CLEARSTREAM_DEADLINE_ENGINE). DeadlineEngine is a QbitClient:
    # its reads are the entries above. The routes filter the merged list per account as they filter qBittorrent's.
    "app/engine.py:EngineRouter._held": {
        "scope": "server", "reason": "the hashes the engine holds: where calls go, never an answer; no account"},
    "app/engine.py:EngineRouter._both": {
        "scope": "server",
        "reason": "the held hashes qBittorrent lists complete and seeding too (the hand-over done); no account"},
    "app/engine.py:EngineRouter._rows": {
        "scope": "server", "reason": "the engine's last full list, as state._coming_known; filtered per account when read"},
    "app/engine.py:EngineRouter._health": {
        "scope": "member",
        "test": ["tests/test_engine_router.py::test_b_play_add_asks_the_engines_health_whether_or_not_a_just_pressed_play"],
        "reason": "the engine's health per account for HEALTH_TTL: A's Play add never spares B's ask; no size cap"},
    "app/engine.py:EngineRouter._pending": {
        "scope": "member",
        "reason": "Play adds the engine took, not listed yet: hash, time, the adder and its re-add as the adder; never an "
        "answer, gone at the next list",
        "test": ["tests/test_engine_router.py::"
                 "test_a_play_add_the_engine_took_and_never_listed_is_re_added_to_qbittorrent_as_the_adder"]},
    "app/engine.py:EngineRouter._fallen": {
        "scope": "server", "reason": "hashes whose Play add fell back to qBittorrent, until an expiry: where calls go"},
    "app/engine.py:EngineRouter._dropping": {
        "scope": "server", "reason": "late engine copies being removed (one at a time per hash); no account"},
    "app/engine.py:EngineRouter._tasks": {"scope": "server", "reason": "the router's rescues and drops in flight"},
    # Round 3 (TORRENT-ENGINES.md "Round 3").
    "app/engine.py:EngineRouter._abandoned": {
        "scope": "server", "reason": "fallen-back hashes qBittorrent refused too, until _fallen's expiry; no account"},
    "app/engine.py:EngineRouter._removed": {
        "scope": "member",
        "reason": "engine copies a member removed, with the remover and when: followed into qBittorrent as that "
        "member unless another account added or joined it since; never an answer",
        "test": ["tests/test_engine_router.py::"
                 "test_a_removal_during_a_hand_over_follows_the_copy_into_qbittorrent_unless_someone_wants_it"]},
    "app/engine.py:EngineRouter._following": {
        "scope": "server", "reason": "removals being followed into qBittorrent (one at a time per hash); no account"},
    "app/engine.py:EngineRouter._lost": {
        "scope": "server", "reason": "day 47: held downloads the engine stopped listing, with their last engine row, "
        "until LOST_KEEP or a client lists them; filtered per account when read, as _rows"},
    "app/engine.py:EngineRouter._unsure": {
        "scope": "server", "reason": "day 28 round 2: hashes whose warm's adopt went unanswered, while _fallen holds them, "
        "so their files are never deleted; no account, never an answer"},
    "state._coming_known": {
        "scope": "server", "reason": "qBittorrent's last full list, for a stall (PT-75); filtered per account when read"},
    "state._handed_media": {
        "scope": "member", "reason": "account -> media ids its own availability answers handed it",
        "test": "tests/test_security_d4_media.py::"
                "test_a_member_gets_the_same_404_as_no_file_for_someone_elses_download_in_progress"},
    "state._play_waits": {"scope": "member", "reason": "account -> the downloads it is waiting to play",
                          "test": "tests/test_security_d3_front.py::test_another_members_play_wait_is_not_this_members"},
    "state._availability_holds": {
        "scope": "server", "reason": "open held asks per account: a cap, counts only"},
    "state._play_stages": {"scope": "server", "reason": "Get & play stage times by hash, and day 29 the press's top 5 "
                                                        "copies (hash prefix, tier, GB, seeders; no names), day 30 the "
                                                        "pack's selected-file count and the add's step seconds, for a "
                                                        "log line only"},
    "state._races": {
        "scope": "member", "test": ["tests/test_d27_race.py::test_b_never_sees_drives_or_loses_to_a_s_race",
                                    PRESENCE + "test_b_s_presses_never_end_a_s_race_or_push_out_its_pending_add"],
        "reason": "day 27: each press's race of copies, under its account; only that account's asks read or drive it; "
                  "RACES_KEPT per account, ended races dropped first, but one its own account's repeat press may still "
                  "take up stays REJOIN_SECONDS (#380) (presence channels: never another's presses)"},
    "state._race_pending": {
        "scope": "member", "test": ["tests/test_d27_race.py::test_b_never_sees_drives_or_loses_to_a_s_race",
                                    PRESENCE + "test_b_s_presses_never_end_a_s_race_or_push_out_its_pending_add"],
        "reason": "day 27: Play adds by hash, raced only when the same account's Play wait asks about them; "
                  "PENDING_KEPT per account"},
    "state._race_let_go": {
        "scope": "member", "test": "tests/test_380_repeat_press.py::test_b_s_press_never_takes_up_a_s_let_go_add",
        "reason": "#1285 r1: Play adds by hash whose page let go before its first ask, with the press's row; only the "
                  "same account's repeat press of that row takes one up, dropped after REJOIN_SECONDS"},
    "state._race_early": {
        "scope": "member", "test": "tests/test_336_link_warm.py::test_b_s_press_never_adopts_or_drops_a_s_early_copy",
        "reason": "#336: Play presses still fetching their own link, each with its early partner copy (one at most) "
                  "until the account's own race adopts it; PENDING_KEPT per account, dropped after PENDING_SECONDS"},
    "state._link_warm_pages": {
        "scope": "member", "test": "tests/test_336_link_warm.py::test_b_s_page_never_counts_against_a_s_warm_links",
        "reason": "#336: the account's lookup key -> when and which links its opened page warmed (LOOKUP_COPIES "
                  "per PAGE_SECONDS); PAGES_KEPT, oldest first out; never in an answer"},
    "state._link_warm_closes": {
        "scope": "member", "test": "tests/test_336_link_warm.py::test_b_closing_a_page_never_stops_a_s_warm",
        "reason": "#336: account -> how many title pages it closed (a count only), so a page closed within "
                  "LOOKUP_DELAY warms nothing"},
    "state._on_disk_refused": {
        "scope": "member", "test": ["tests/test_380_repeat_press.py::test_b_s_press_never_takes_a_s_on_disk_refusal"],
        "reason": "#380: an account's Play refusals over names already on disk (hash prefix, rank, tier, size class), "
                  "kept ON_DISK_WAIT for the copy that account's press takes next; one log line, never an answer"},
    "state._race_dropping": {
        "scope": "member", "test": "tests/test_race_hide_dropping.py::test_alice_s_drop_never_hides_the_copy_from_bob",
        "reason": "F1: (account, hash) -> how many removals of that account's race copy (or the sweep's of its "
                  "leftover) are running; only that account's answer leaves the copy out, until they end or fail"},
    "state._race_sent": {
        "scope": "server", "test": "tests/test_race_hide_dropping.py::test_a_sent_delete_hides_the_copy_from_everyone",
        "reason": "F1 r2: hashes whose removal passed its ownership check and is deleting now, out of every answer "
                  "until it ended or failed; no account, no title"},
    "state._race_removals": {"scope": "server", "reason": "day 28 round 3: hash -> a race copy's removal in flight "
                                                          "(None) or when it was done, kept 60 s (one owner: the race "
                                                          "or the sweep; round 4: the copy's, by when it was noted); "
                                                          "no account, never in an answer"},
    "app/fakes.py:_SIGNED": {"scope": "server", "reason": "#997: copy hashes whose softer fake signs were already "
                                                          "logged once, bounded (_JUDGED_MAX); no title, no account, "
                                                          "never in an answer"},
    "app/race.py:_loops": {"scope": "server", "reason": "day 28: the races' running looks, cancelled at shutdown "
                                                        "(_tasks, every race task, is filled by watch._background now). "
                                                        "On disk, not here: the copies' journal DATA_DIR/race-copies, "
                                                        "one 0600 file per copy (hash, the pressing account's name, "
                                                        "when), read only by sweep_left; each goes when its race or "
                                                        "the sweep settles the copy, one never listed after LEFT_KEEP "
                                                        "(3 h), so a deleted account's within 3 h (its copies left "
                                                        "alone: retire_owner renames their owner rows)"},
    "state._pack_locks": {"scope": "server", "reason": "one file selector per download at a time"},
    "state._pack_selections": {
        "scope": "server", "reason": "per download, the file selection last sent to qBittorrent (not an answer)"},
    "state._pack_raised": {"scope": "server", "reason": "per download, the files this process raised in priority"},
    "state._pack_paused": {"scope": "server", "reason": "day 30: packs this process paused for lacking the asked "
                                                        "episode, resumed by an ask that finds its file there; no "
                                                        "answer reads it, and the resume is the asking press's own"},
    "state._person_paused": {"scope": "server", "reason": "day 38: hashes a person paused in Downloads (also in "
                                                          "table:settings), which the resting sweep leaves stopped; "
                                                          "names no account or title, and no answer reads it"},
    "state._resting_said": {"scope": "server", "reason": "day 38: hashes whose restart was logged once; no answer reads it"},
    "state._kept_asked": {"scope": "server", "reason": "day 38 r2: per hash, when a resume asked again for a copy Back "
                                                       "kept (also in table:settings); names no account or title, and "
                                                       "no answer reads it"},
    "state._pause_misses": {"scope": "server", "reason": "day 38 r2: per hash, listings in a row that lacked a person's "
                                                         "paused download; no answer reads it"},
    "state._sweep_tries": {"scope": "server", "reason": "day 38 r2: per hash, when the resting sweep started it (at most "
                                                        "3 an hour); no answer reads it"},
    "state._play_woken": {"scope": "server", "reason": "day 38: per hash, when Play last started its stopped copy (a "
                                                       "10 s gap); the wake is the asking account's own"},
    "state._front_limiter": {"scope": "server", "reason": "front:<account> buckets: a per-account cap"},
    "state._ready_ahead": {"scope": "server", "reason": "the ready-ahead service itself (its rows: table:ready_ahead)"},
    "state._diskguard": {"scope": "server", "reason": "day 31: the downloads disk guard; it pauses every account's "
                                                      "downloads alike under the free-space floor and resumes only "
                                                      "those it paused; its note names no account or title"},
    "app/diskguard.py:DiskGuard.fetching_seen": {"scope": "server", "reason": "day 31 (#390 S4): downloads fetching "
                                                                              "at the last look, so only those the "
                                                                              "full disk stopped count"},
    "app/diskguard.py:DiskGuard.forced_seen": {"scope": "server", "reason": "#390 re-review S5: of those, the "
                                                                            "force-started (Play) copies"},
    "app/diskguard.py:DiskGuard.errored_seen": {"scope": "server", "reason": "#390 re-review: downloads qBittorrent "
                                                                             "had stopped at the last look"},
    "app/diskguard.py:DiskGuard.full": {"scope": "server", "reason": "#390 re-review: downloads the full disk "
                                                                     "stopped, resumed with room (also in "
                                                                     "table:settings); a member hears no count"},
    "app/diskguard.py:DiskGuard.forced": {"scope": "server", "reason": "#390 re-review S5: Play copies to "
                                                                       "force-start again with room"},
    "app/diskguard.py:DiskGuard.paused": {"scope": "server", "reason": "day 31: the downloads the disk guard paused "
                                                                       "(also in table:settings), to resume exactly "
                                                                       "those; no answer reads it"},
    "app/diskguard.py:DiskGuard.engine_paused": {"scope": "server", "reason": "day 31 (safe updates): the opening "
                                                                              "engine's copies paused under the floor, "
                                                                              "every account's alike (also in "
                                                                              "table:settings); no answer reads it"},
    "state._follow": {"scope": "server", "reason": "the follow service itself (its rows: table:user_follows)"},
    "state._smartget": {"scope": "server", "reason": "day 32: the smart Auto-get service (its rows: table:user_smart)"},
    "app/smartget.py:SmartGet._seen": {"scope": "member", "reason": "day 32: account -> when its watching was last "
                                                                   "looked at (the service's own bookkeeping)",
                                       "test": "tests/test_smartget.py::test_one_accounts_shows_stay_its_own"},
    "app/smartget.py:SmartGet._more": {"scope": "member", "reason": "day 32: accounts with fetches left for the next "
                                                                   "pass (bookkeeping)",
                                       "test": "tests/test_smartget.py::test_one_accounts_shows_stay_its_own"},
    "app/smartget.py:SmartGet._quiet": {"scope": "member", "reason": "day 32: accounts with fetches left for the "
                                                                    "quiet hours (bookkeeping)",
                                        "test": "tests/test_smartget.py::test_one_accounts_shows_stay_its_own"},
    "app/smartget.py:SmartGet._capped": {"scope": "member", "reason": "day 32: account -> when its night's cap frees "
                                                                     "a grab again (bookkeeping, skips its pass)",
                                         "test": "tests/test_smartget.py::test_one_accounts_shows_stay_its_own"},
    "app/readyahead.py:ReadyAhead._caption_retry": {
        "scope": "server", "reason": "per-hash deadline for checking late indexing, dropped with the download"},
    "app/readyahead.py:ReadyAhead._missing": {
        "scope": "server", "reason": "hash -> when qBittorrent's list first left it out (the service's own bookkeeping)"},
    "app/readyahead.py:ReadyAhead._trickled": {
        "scope": "server", "reason": "day 38: info hashes binge-ahead held to YIELD_RATE, lifted when claimed or gone (the "
                                     "service's own bookkeeping; never read by any response)"},
    "app/readyahead.py:ReadyAhead._whole_grew": {
        "scope": "server", "reason": "next-ready PR 2: info hash -> (bytes in, when they last grew) for whole next episodes, "
                                     "so a stuck one stops counting toward the one-per-person limit; never read by any response"},
    "app/readyahead.py:ReadyAhead._progress_poked": {
        "scope": "server", "reason": ("account -> (media_id, when, stage) throttle for playback-progress pokes (stage: next-ready's 3 minutes in, "
                   "halfway); never read by any response or another account")},
    "app/routers/library.py:_lookups": {
        "scope": "household", "test": "tests/test_d28_catalog_wait.py::test_a_s_library_search_starts_the_lookups_any_read_starts",
        "reason": "day 28: the library's catalog lookups in flight by file name (every member's library), the same whoever "
                  "reads it and whatever they type; B joining A's shows only that someone read the Library (SECURITY.md)"},
    "app/routers/library.py:_slots": {"scope": "server", "reason": "round 2: per event loop, the lookups' one cap of 2; no keys"},
    "state._title_retry": {
        "scope": "household",
        "reason": "round 2: the library's file names (kind:name:year) whose lookup the catalog didn't answer -> next try; "
                  "the same files for every member, filled by every read alike, never keyed by who read"},
    "state._owned_names": {
        "scope": "household",
        "reason": "day 34 (review of #473): the library's file names for 30 s, which the respell guard reads (never "
                  "respell a title you own); the same files for every member, never keyed by who searched",
        "test": "tests/test_d34_find_owned.py::test_d34_a_query_that_names_a_library_title_is_never_respelled"},
    "app/routers/torrents.py:_view": {
        "scope": "server", "reason": "the Downloads page's database read, filtered per viewer when answered (PT-71)"},
    "app/routers/torrents.py:_files": {
        "scope": "server", "reason": "the library's files by download for the Downloads page, filtered per viewer"},
    "app/routers/torrents.py:_resumed": {
        "scope": "server", "reason": "hash -> when /resume restarted it, to read its activity honestly"},
    "app/routers/torrents.py:_waiting": {"scope": "server", "reason": "running metadata guards: (app, member) counts"},
    "app/routers/torrents.py:_adding": {"scope": "server", "reason": "magnet adds past the cap check: per-member counts"},
    "app/routers/torrents.py:_guarding": {"scope": "server", "reason": "running metadata guard tasks; no keys"},
    "app/routers/torrents.py:_selecting": {"scope": "server", "reason": "running select-when-listed tasks; no keys"},
    "app/routers/torrents.py:_guard_lists": {"scope": "server", "reason": "per loop and client: the guards' lists"},
    # Day 37 round 4 (docs/GET-AND-PLAY.md "Day 37", round 4): one placement at a time.
    "app/routers/torrents.py:_Placement.placed": {
        "scope": "server",
        "reason": "hash -> the top names a copy was just placed under, until a list shows it (PLACED_HOLD at most): the "
                  "taken-name check's stand-in for qBittorrent's list, read as that list is; no account, never an answer"},
    "app/routers/torrents.py:_Placement.added": {
        "scope": "server",
        "reason": "#1285 r1: hash -> when a copy's add here answered (PLACED_HOLD at most): a press that read the list "
                  "before that joins it instead of adding it again; no account, never an answer"},
    "state._placement": {"scope": "server", "reason": "the placement lock (one per event loop) and its record above"},
    "app/watch.py:_fetchings": {
        "scope": "server", "reason": "the latest downloads lists' indexes (PT-71), the same lists for every caller"},
    "app/watch.py:_lowering": {"scope": "server", "reason": "running priority lowerings; no keys"},
    "app/watch.py:_selections": {"scope": "server", "reason": "running select-when-ready tasks; no keys"},
    # ------------------------------------------------------------------ playing a download still coming in
    "state._partial_gate": {
        "scope": "household", "reason": "the gate that serves downloads still coming in (its parts are below)"},
    "app/partial.py:Gate.openings": {
        "scope": "server",
        "reason": "info hash -> an opening's head, index, need and gap bytes for the stage log line (#162, 64 kept); "
                  "no answer reads it"},
    "app/partial.py:Gate._waits": {
        "scope": "server",
        "reason": "day 28 evening: file key -> the byte a reader of it last waited at, and when (OPENINGS_KEPT kept, "
                  "dropped once served); only the /hls refusal's and the probe failure's log lines read it (waited_at), "
                  "no answer does; no account"},
    "app/partial.py:Gate._files": {
        "scope": "server", "reason": "unguessable token -> the file one request was given: read by that token only"},
    "app/partial.py:Gate._accounts": {
        "scope": "server", "reason": "unguessable token -> the account that made it (release channels): by token only"},
    "app/partial.py:Gate._handlers": {"scope": "server", "reason": "the gate's running handlers; no keys"},
    "app/partial.py:Gate._reading": {
        "scope": "household", "reason": "open reads per file of a download both may play (access checked first)"},
    "app/partial.py:Gate._token_reads": {
        "scope": "server", "reason": "unguessable token -> active open-read count; pins active tokens against eviction"},
    "app/partial.py:Gate._probing": {
        "scope": "household", "reason": "warm-up probes per file of a download both may play (access checked first)"},
    "app/partial.py:Gate._probe_failed": {
        "scope": "household", "reason": "failed warm-up probes per file of a download both may play"},
    # Day 27: the opening engine's deadline window per file (Gate.focus; only for a download the engine holds). Set by
    # playback reads (access checked first) and by Play's wait for the asker's own copy; never read by an answer.
    "app/partial.py:Gate._focus_next": {
        "scope": "household", "reason": "per file: the deadline window not yet sent to the opening engine"},
    "app/partial.py:Gate._focusing": {
        "scope": "household", "reason": "per file: the one focus call in flight to the opening engine"},
    "app/partial.py:Gate._focused": {
        "scope": "household", "reason": "per file: when the window was last asked for and its read offset (FOCUS_EVERY)"},
    "app/partial.py:Gate._readers": {
        "scope": "household",
        "reason": "per file: active playing readers' ranges and cursors for the opening engine's window"},
    "app/partial.py:Gate._windows": {
        "scope": "household",
        "reason": "per download: which file holds a per-torrent engine's one window (item 9); never an answer"},
    "app/partial.py:Pieces._cache": {
        "scope": "household", "reason": "piece maps per download both may play: the same pieces for each"},
    "app/partial.py:Pieces._locks": {
        "scope": "server", "reason": "per-download map lock, queued user count and invalidation generation"},
    "app/partial.py:Pieces._first_gap": {"scope": "household", "reason": "per download: where its first gap is"},
    "app/partial.py:Pieces._nudged": {"scope": "server", "reason": "per download: when it was last restarted"},
    "app/partial.py:Pieces._failed": {"scope": "server", "reason": "qBittorrent's last unanswered piece-map ask"},
    "state._partial_known": {
        "scope": "household", "reason": "per file of a download: its last look (complete, coming, unanswered)"},
    "app/partial.py:_ranges": {"scope": "household", "reason": "[library file] (path, size) -> its index ranges"},
    "app/partial.py:_speeds": {
        "scope": "household", "reason": "per file of a download: its own speed readings of the last 5 s (steady_speed), "
        "the speed every reader of that download is shown; pruned by time, no account"},
    "app/partial.py:_segments": {
        "scope": "household", "reason": "[library file] (path, size) -> its first copied segment's bytes (day 27b)"},
    "app/partial.py:_container_rates": {
        "scope": "household",
        "reason": "[library file] (path, size) -> bytes/s parsed from MP4 mvhd or MKV Info header; no account"},
    "app/partial.py:_fast_keys": {
        "scope": "household",
        "reason": "per file of a download: timestamp of last Tier-1 fast-engine qualification so playback-info "
                  "(speed=None) agrees with availability; pruned by time alone, no shared cap or account"},
    "app/partial.py:_heads": {
        "scope": "household",
        "reason": "per file of a download: (time, verified head bytes, downloaded bytes) of its last 20 s of "
                  "readiness looks, the rate every reader of that download is shown; pruned by time alone, no "
                  "shared cap or account"},
    "app/partial.py:_granted": {
        "scope": "household",
        "reason": "per file of a download: when and on what head the bitrate rule last offered Play, so "
                  "playback-info agrees with availability; pruned by time alone, no shared cap or account"},
    "app/partial.py:_rule_failed": {
        "scope": "server",
        "reason": "one flag: whether the head rule has already logged its first error trace; no member data"},
    # ------------------------------------------------------------------ playback, streaming and screens
    "app/transcode.py:_hls": {
        "scope": "member", "reason": "event-HLS sessions by unguessable id; every route checks the session's account. Each holds its caller's random client id (web window or, since #185, the TV's `cs-tv:client-id`), never logged, used only to replace that caller's own leftover; a TV profile switch ends only that TV's sign-ins (transcode.end_screens)",
        "test": "tests/test_d10_server.py::test_another_account_cannot_end_park_or_read_a_session"},
    "app/transcode.py:_newest_start": {
        "scope": "member", "reason": "#185 r2: per screen (account, sign-in digest, random client id), the newest start's number and when it came, so an older start of that screen is refused; bounded (NEWEST_START_KEPT), in memory, never logged or answered",
        "test": "tests/test_d185_stale_start.py::test_fence_forgets_after_its_window_and_keeps_a_bounded_table"},
    "app/transcode.py:_starting": {"scope": "server", "reason": "sessions whose encoder is starting -> re-encode flag"},
    "app/transcode.py:_starting_by": {
        "scope": "member", "reason": "starting sessions -> their account and sign-in (counted toward its share)",
        "test": "tests/test_d10_server.py::test_another_account_cannot_end_park_or_read_a_session"},
    "app/transcode.py:_hls_reaper": {"scope": "server", "reason": "the session reaper task"},
    "app/transcode.py:_ended_accounts": {
        "scope": "member", "reason": "ended session -> its account: another account's ask answers 404 like no id",
        "test": "tests/test_d10_server.py::test_another_account_cannot_end_park_or_read_a_session"},
    "app/channels.py:_marks": {
        "scope": "member", "reason": "#257: (account, sign-in, file) a TV channel plays -> expiry; read per account only",
        "test": "tests/test_257_channels.py::test_one_accounts_channel_leaves_another_accounts_saves_alone"},
    "app/channels.py:_played": {
        "scope": "member", "reason": "#257: (account, sign-in, file) a TV channel stream started; read per account only",
        "test": "tests/test_257_channels.py::test_a_channel_look_then_a_refused_start_leaves_no_mark"},
    "app/channels.py:_sessions": {
        "scope": "server", "reason": "#257: stream session ids a channel started (unguessable ids, no account or title)"},
    "app/channels.py:_aheads": {
        "scope": "server", "reason": "#257 batch 8: ahead session ids no player has asked yet (unguessable ids, no account or title)"},
    "app/vod.py:_sessions": {
        "scope": "member", "reason": "native VOD sessions by unguessable id, checked against the account; the caller's random client id as in _hls (#185)",
        "test": "tests/test_d10_server.py::test_another_account_cannot_end_park_or_read_a_session"},
    "app/vod.py:_parked": {
        "scope": "member", "reason": "parked native VOD sessions, resumed by their own account only",
        "test": "tests/test_d10_server.py::test_another_account_cannot_end_park_or_read_a_session"},
    "app/vod.py:_starting_by": {
        "scope": "member", "reason": "native VOD starts -> their account and sign-in (counted toward its share)",
        "test": "tests/test_d10_server.py::test_another_account_cannot_end_park_or_read_a_session"},
    "app/vod.py:_runs": {"scope": "server", "reason": "running encoders' bytes on /hls, for the disk budget"},
    "app/vod.py:_starting": {"scope": "server", "reason": "how many native VOD starts are under way"},
    "app/vod.py:_reaper": {"scope": "server", "reason": "the native VOD reaper task"},
    "app/vod.py:_loop": {"scope": "server", "reason": "PR A: the server's event loop, so a worker thread ends a film on it"},
    "app/vod.py:_retiring": {
        "scope": "server",
        "reason": "in-flight _end() teardown tasks from synchronous vod.revive() and shielded vod._start() cleanup",
    },
    "app/vod.py:_db": {"scope": "server", "reason": "the database handle, set at startup"},
    "app/vod.py:_indexes": {"scope": "household", "reason": "[library file] keyframe indexes by file and version"},
    "app/vod.py:_opening_cached()": {"scope": "household", "reason": "[library file] a black opening's length by file and version"},
    "app/vod.py:_cache": {"scope": "household", "reason": "[library file] native fragments by file and number"},
    "app/vod.py:_cache_size": {"scope": "server", "reason": "bytes held by vod._cache"},
    "app/vod_diagnostics.py:_Limiter._keys": {
        "scope": "server",
        "test": "tests/test_vod_diagnostics.py::test_member_b_log_eviction_and_rate_limit_never_change_either_members_playback_work",
        "reason": "private (session ID, fragment, reason) -> rejection-log suppression time, not anonymous data; "
                  "128 keys/60 s, never emitted or read by a playback answer/work decision. Shared eviction changes "
                  "only diagnostic output; the A/B test shrinks both caps to 1 and proves identical HTTP/media work"},
    "app/vod_diagnostics.py:_Limiter._events": {
        "scope": "server",
        "test": "tests/test_vod_diagnostics.py::test_member_b_log_eviction_and_rate_limit_never_change_either_members_playback_work",
        "reason": "at most 20 monotonic timestamps for a process-wide rejection-log rate cap, no member key or value; "
                  "one member can suppress another's diagnostic, never its playback answer or work (A/B test, caps 1)"},
    "app/routers/media.py:_hls_authorized": {
        "scope": "member", "reason": "playback token -> its account and sign-in, checked on every segment (PT-79)",
        "test": "tests/test_d23_security.py::test_pt79_the_administrators_tv_cant_read_another_accounts_hls_files"},
    "app/routers/media.py:_refused_copies": {
        "scope": "member", "reason": "a refused low's copy by (sign-in, film, ...): handed back to that sign-in only",
        "test": "tests/test_d7_screens.py::test_another_accounts_re_encode_is_never_given_back_and_records_expire"},
    "app/transcode.py:_replaced": {
        "scope": "household", "reason": "the household's shared screens: which sign-in's screen was replaced, when"},
    "app/transcode.py:_replaced_by": {
        "scope": "household", "reason": "the household's shared screens: the card says who took it, by design (U7-3)"},
    "app/transcode.py:_taking_back": {
        "scope": "household", "reason": "the household's shared screens: a 'Play here instead' tap, by sign-in"},
    "app/transcode.py:_screens_account": {
        "scope": "household", "reason": "sign-in -> its account, for the shared-screen records above"},
    "app/transcode.py:_stopped": {
        "scope": "household", "reason": "sessions stopped for another screen -> why (shown on the stopped screen)"},
    "app/transcode.py:_stopped_screens": {
        "scope": "household", "reason": "a stopped screen's film and idle time, read once by the start that stopped it"},
    "app/transcode.py:_low_parked": {
        "scope": "household", "reason": "a parked phone's sign-in -> who took its quality, when, which film"},
    "app/transcode.py:_seats": {"scope": "server", "reason": "the server's stream seats"},
    "app/transcode.py:_gpu_holds": {"scope": "server", "reason": "session id -> its GPU hold"},
    "app/transcode.py:_low_ended": {"scope": "server", "reason": "sessions whose GPU low could not go on"},
    "app/transcode.py:_low_failed": {"scope": "household", "reason": "[library file] films whose GPU-only low failed"},
    "app/transcode.py:_cuda_lost": {"scope": "household", "reason": "[library file] films whose CUDA run lost the picture"},
    "app/transcode.py:_gpu_lost": {"scope": "household", "reason": "[library file] films whose GPU run died mid-film"},
    "app/transcode.py:_gpu_died": {"scope": "household",
                                   "reason": "[library file] films whose GPU run last died mid-film unnamed"},
    "app/transcode.py:_cuda_checked": {"scope": "household", "reason": "[library file] films whose stored mark was read"},
    "app/transcode.py:_db": {"scope": "server", "reason": "the database handle, set at startup"},
    "app/transcode.py:_probe_cache": {"scope": "household", "reason": "[library file] ffprobe plans by file and version"},
    "app/transcode.py:_partial_raw": {
        "scope": "household", "reason": "[library file] probes of a download still coming in, by file (access checked)"},
    "app/transcode.py:_partial_running": {
        "scope": "household", "reason": "[library file] those probes in flight, joined (access checked first)"},
    "app/transcode.py:_probe_running": {
        "scope": "household", "reason": "[library file] finished-file ffprobe runs in flight, joined (access checked first)"},
    "app/transcode.py:_lost_pids": {"scope": "server", "reason": "encoder pids whose status was lost"},
    "app/transcode.py:_segment_options_flag": {"scope": "server", "reason": "which FFmpeg option names this build has"},
    "app/transcode.py:_cpu_scale": {"scope": "server", "reason": "learned CPU cost of a low"},
    "app/transcode.py:_cpu_slow": {"scope": "server", "reason": "the last CPU low that fell behind"},
    "app/transcode.py:_cpu_usage": {"scope": "server", "reason": "CPU usage samples"},
    "app/transcode.py:_cpu_runs": {"scope": "server", "reason": "running CPU lows' cost"},
    "app/transcode.py:_cpu_big": {"scope": "server", "reason": "which running CPU lows are 4K-sized (one at a time)"},
    "app/transcode.py:_warm_ends": {"scope": "server", "reason": "a warm start's kept sessions' end task"},
    "app/transcode.py:_warm_pairs": {"scope": "server", "reason": "a warm start's session -> the session it plays beside"},
    "app/transcode.py:_warm_starting": {"scope": "server", "reason": "warm starts under way -> sign-in, what they keep"},
    "app/gpu.py:_status": {"scope": "server", "reason": "the GPU's detected status"},
    "app/gpu.py:_detection": {"scope": "server", "reason": "the GPU detection task"},
    "app/gpu.py:_active": {"scope": "server", "reason": "GPU sessions running"},
    "app/gpu.py:_failures": {"scope": "server", "reason": "GPU failures in a row"},
    "app/gpu.py:_deaths": {"scope": "server", "reason": "GPU runs that died mid-film in a row"},
    "app/gpu.py:_recheck_at": {"scope": "server", "reason": "when the GPU is checked again"},
    "app/gpu.py:_data_dir": {"scope": "server", "reason": "configured persistent data_dir for CUDA_CACHE_PATH; no member data"},
    "state._hls_start_limiter": {"scope": "server", "reason": "HLS starts per sign-in: a cap (PT-41)"},
    "state._hls_account_limiter": {"scope": "server", "reason": "HLS starts per account: a cap (PT-41, PT-43)"},
    "state._diagnostics_limiter": {"scope": "server", "reason": "diagnostics reports per account: a cap"},
    "state._health_check_limiter": {"scope": "server", "reason": "member file checks per account: a cap"},
    "state._health_fix_limiter": {"scope": "server", "reason": "day 30: Settings → Health's fixes per administrator: a cap"},
    "state._health_recheck_limiter": {"scope": "server", "reason": "day 30: Health's Check again per administrator: a cap"},
    "state._health_status_at": {"scope": "server", "reason": "day 37: when the helper last answered Health (a time only)"},
    "app/routers/media.py:_resolved": {
        "scope": "household", "reason": "[library file] media id -> its resolved path on disk, 60 s"},
    "app/routers/media.py:_subtitle_tracks": {
        "scope": "household", "reason": "[library file] subtitle tracks by file generation and index stamp"},
    "app/routers/media.py:_background": {"scope": "server", "reason": "background index tasks; no keys"},
    "app/routers/media.py:_member_presses": {
        "scope": "member", "reason": "day 38: account -> its Get subtitles press times today (the cap); no titles, "
                                     "read only for that account's own press",
        "test": "tests/test_d38_get_subtitles.py::test_a_member_s_press_finds_and_plays_them_unlogged_and_capped"},
    "app/routers/playback.py:_picks": {
        "scope": "member", "reason": "batch 7: account and file -> each screen's highest subtitle pick number (random "
                                     "page names), 15 min, memory only; no titles or tracks",
        "test": "tests/test_d38_get_subtitles.py::test_an_off_pressed_after_get_stays_off_whatever_lands_first"},
    "app/routers/media.py:_caption_tasks": {
        "scope": "server", "reason": "running caption jobs for cancellation on shutdown, no keys"},
    "app/routers/media.py:_ahead_tasks": {
        "scope": "server", "reason": "bounded running tasks deduplicated by account generation, source episode and language"},
    "state._caption_find_after": {
        "scope": "server", "reason": "bounded find-ahead throttle per account generation, source episode and language"},
    "state._subtitle_warm": {
        "scope": "household", "reason": "[library file] header inventory, queue, per-file cooldown and one search slot. No viewer verdicts"},
    "state._caption_edges": {
        "scope": "member", "reason": "verified previous file ids by account generation and catalog show, separate budget per account",
        "test": "tests/test_subtitle_warm.py::test_previous_selection_only_on_catalog_edge"},
    "state._finished_media": {"scope": "household", "reason": "[library file] media id -> its finished sighting"},
    "state._finished_written": {"scope": "household", "reason": "[library file] finished sightings written lately"},
    "state._finished_pending": {"scope": "household", "reason": "[library file] finished sightings not written yet"},
    "state._finished_drops": {"scope": "household", "reason": "[library file] finished marks to delete, by media id"},
    "state._finished_dropped": {"scope": "household", "reason": "[library file] media ids whose finished mark went"},
    "state._deleting_files": {
        "scope": "household",
        "reason": "[library file] root-0 download paths being deleted with their files, guarded until forget_files commits",
    },
    "state._finished_writer": {"scope": "server", "reason": "the finished-sighting writer task"},
    "state._watching_gen": {
        "scope": "member", "reason": "account -> its Continue watching generation",
        "test": "tests/test_d17_pt57.py::test_a_stall_save_on_another_account_s_download_is_not_listed_in_continue_watching"},
    "state._watching_clock": {
        "scope": "server", "reason": "day 41 round 4: (last change number, number of an account not listed) for "
                                     "state._watching_gen; no account names",
        "test": "tests/test_d41_save_identity.py::test_r4_watching_gen_starts_over_and_never_revives_a_kept_read"},
    "state._watching_kept": {
        "scope": "member", "reason": "(account, library) -> its Continue watching read in flight",
        "test": "tests/test_d17_pt57.py::test_a_stall_save_on_another_account_s_download_is_not_listed_in_continue_watching"},
    "state._watching_last": {
        "scope": "member", "reason": "(account, library) -> its last Continue watching answer",
        "test": "tests/test_d17_pt57.py::test_a_stall_save_on_another_account_s_download_is_not_listed_in_continue_watching"},
    "state._falls": {
        "scope": "member", "reason": "#204: (account, generation, file, sign-in) -> when its fall to the opening began",
        "test": "tests/test_d47_keep_place_server.py::test_b_another_account_s_saves_never_touch_a_s_fall"},
    "state._session_points": {
        "scope": "member", "reason": "#204: (account, generation, file, sign-in) -> its newest written point and when",
        "test": "tests/test_d47_keep_place_server.py::test_b_another_account_s_saves_never_touch_a_s_fall"},
    "state._short_runs": {
        "scope": "member", "reason": "day 30: (account, generation, file) -> its run of short saves a kept place refused",
        "test": "tests/test_d30_resume_place.py::test_b_another_account_s_short_run_never_counts_toward_a_s_start_over"},
    "state._saves": {
        "scope": "member", "reason": "the resume-point writer, keyed by account and film",
        "test": "tests/test_d23_review_server.py::test_replay_skips_a_journal_another_account_owns"},
    "app/saves.py:Saves._queue": {
        "scope": "member", "reason": "resume points not yet written, keyed by account and film",
        "test": "tests/test_d23_review_server.py::test_replay_skips_a_journal_another_account_owns"},
    "app/saves.py:Saves._newest": {
        "scope": "member", "reason": "the newest unwritten point per account and film",
        "test": "tests/test_d23_review_server.py::test_replay_skips_a_journal_another_account_owns"},
    "app/saves.py:Saves._drop": {"scope": "server", "reason": "retired journal files to remove"},
    "app/saves.py:_live": {"scope": "server", "reason": "live writers, flushed at shutdown"},
    "state._trickplay": {"scope": "household", "reason": "the trickplay service itself (its parts are below)"},
    "app/trickplay.py:TrickplayService.wanted": {
        "scope": "household", "reason": "[library file] media ids someone opened, rendered for everyone"},
    "app/trickplay.py:TrickplayService._retry": {"scope": "household", "reason": "[library file] renders to retry later"},
    "app/trickplay.py:TrickplayService.current": {"scope": "household", "reason": "[library file] the render under way"},
    "app/trickplay.py:_bif_locks": {"scope": "server", "reason": "per-directory locks deduplicating concurrent build_bif() calls; no account"},
    "state._health": {"scope": "household", "reason": "the file health monitor itself (its parts are below)"},
    "app/health.py:HealthMonitor._retry": {"scope": "household", "reason": "[library file] files whose check is skipped"},
    "app/health.py:HealthMonitor._unscanned": {"scope": "household", "reason": "[library file] files checked before the next scan recorded their change (bugfinder #134)"},
    "app/health.py:HealthMonitor._fit_retry": {
        "scope": "household", "reason": "[library file] subtitle path, file identity and retry deadline after a fit storage failure"},
    "app/health.py:HealthMonitor._soon": {
        "scope": "household",
        "reason": "[library file] bug #3: media ids whose found subtitles wait for a fit, watched first; no account",
    },
    "app/health.py:_slow_at": {"scope": "server", "reason": "bug #3: when playback last waited too long, so fits hold; no account"},
    "app/health.py:_NET_SAID": {
        "scope": "server", "reason": "day 47 PR B: when the unfinished-copies safety net last logged its line; no account"},
    "app/jobs.py:_fit_pool": {"scope": "server", "reason": "bug #3: the subtitle fit's own single thread, ended at shutdown; no account"},
    "app/subsync.py:_live": {"scope": "server", "reason": "bug #3: the running fit's ffmpeg processes, killed at shutdown; no account"},
    "app/subsync.py:_blind": {"scope": "server", "reason": "bug #3: whether /proc read counts are unreadable here (paced by a duty cycle); no account"},
    "app/subsync.py:_parent_death()": {"scope": "server", "reason": "bug #3: the setpriv prefix that kills a fit's ffmpeg with the app"},
    "app/health.py:_direct_streams": {"scope": "server", "reason": "active /stream direct-play reader counts by media id so health.busy() yields to direct play; no account"},
    "app/health.py:_play_waiters": {"scope": "server", "reason": "per-loop wakeup events notified when playback starts so background renders cancel immediately; no account"},
    "app/credits.py:_gpu_rest_until": {
        "scope": "server", "reason": "#122: until when credits scans keep off the GPU after a GPU pass failed; a time"},
    "app/credits.py:_memory": {
        "scope": "household", "reason": "[library file] where a film's credits start and whether they run to its end"},
    "app/display.py:_cache": {
        "scope": "household", "reason": "a library row's display title and art (named from _index, see its entry)"},
    "app/routers/media.py:_level_titles": {
        "scope": "household", "reason": "[library file] a library file's matched title id, the one display._cache names "
                                        "for every member (day 36 round 3: a ratings level's Library check)"},
    "app/display.py:_cache_titles": {"scope": "server", "reason": "which corrected titles _cache was made with: a counter"},
    "app/routers/media.py:_level_corrected": {
        "scope": "server", "reason": "which corrected titles _level_titles was made with: a counter"},
    "app/titlepick.py:_state": {
        "scope": "household", "reason": "[library file] table:title_pick as read: the title an administrator chose for a "
                                        "library file, the same for every member who may see the file"},
    "app/display.py:_catalog": {
        "scope": "member", "test": [D26 + "test_what_b_opened_never_reaches_a_s_library_matches_or_download_names"],
        "reason": "the Downloads page's names index, one per viewer, from cached_titles(viewer) (PT-88b)"},
    # ------------------------------------------------------------------ the greedy layer (day 27, off by default)
    "state._greedy": {"scope": "server", "reason": "the greedy layer itself, only with CLEARSTREAM_GREEDY (its parts below)"},
    "app/greedy.py:Greedy._warms": {
        "scope": "member", "test": [GREEDY + "test_b_never_meets_a_s_warm_and_b_s_work_is_the_same_whatever_a_warmed",
                                    GREEDY + "test_a_play_lookup_warms_the_top_copy_out_of_sight_and_the_press_adopts_it"],
        "reason": "account -> its one warm copy, in no answer (QbitClient.hidden_tag) and only adopted by its own press; "
                  "another account's Play lookup removes it whatever it warmed, in the background, and an add of the "
                  "same copy does the same work as one without (SECURITY.md 'Day 27: presence channels')"},
    "app/greedy.py:Greedy._lost": {
        "scope": "member", "test": [PRESENCE + "test_b_s_warm_lost_to_a_s_lookup_starts_again_once_a_s_is_gone",
                                    PRESENCE + "test_b_s_lookup_and_press_are_the_same_whether_or_not_a_has_a_next_warm"],
        "reason": "account -> its own warm another account's Play lookup removed, started again RETRY later once no "
                  "other account's warm is there; one per account, never evicted by another's"},
    "app/greedy.py:Greedy._weak": {
        "scope": "member", "test": ["tests/test_d28_greedy_round4.py::"
                                    "test_a_weak_warm_is_held_in_its_own_press_s_answer_and_nobody_else_s"],
        "reason": "round 4: account -> the copy its own press adopted as a weak warm, for 30 s: only that account's "
                  "answer reads it held; one per account, replaced by its own next, never evicted by another's"},
    "app/greedy.py:Greedy._removing": {"scope": "server", "reason": "removals a Play lookup left running; no keys"},
    "app/greedy.py:Greedy._kept": {
        "scope": "server", "reason": "day 28 warm-cleanup: hashes of moved warms whose removal without files failed, "
                                     "asked again by the rounds; no answer reads it, and a press of such a copy does "
                                     "the same work as one of any other copy (tests/test_d28_warm_cleanup.py::"
                                     "test_b_s_press_does_the_same_work_whether_or_not_a_s_stuck_warm_is_of_its_copy)"},
    "app/greedy.py:Greedy._watching": {
        "scope": "member",
        "test": GREEDY + "test_near_an_episode_s_end_its_missing_next_one_is_warmed_and_goes_when_playing_stops",
        "reason": "account -> the episode it plays whose next one is missing (its own /display and saves); its lookup "
                  "is that member's own (ReleaseFinder's account, ASKING); one per account, never evicted by another's"},
    "app/greedy.py:Greedy._starting": {
        "scope": "server", "reason": "account -> the token of its warm being added; another account's Play lookup "
                                     "drops every token but its own, whatever they warm (no answer reads it)"},
    "app/greedy.py:Greedy._claimed": {
        "scope": "member", "test": ["tests/test_d29_copy_rank_p0.py::"
                                    "test_a_press_s_claim_holds_only_its_own_account_s_warms_of_that_copy"],
        "reason": "day 29 P0: account -> the copy its own press last claimed, and when: only that account's own warm "
                  "start skips that copy for CLAIM_HOLD; one per account, replaced by its own next, never evicted by "
                  "another's, and the claim's work is the same (G3)"},
    "app/greedy.py:Greedy._tasks": {"scope": "server", "reason": "the layer's background adds and lookups"},
    "app/greedy.py:Greedy._locks": {"scope": "server", "reason": "the layer's lock, per loop"},
    "app/warmup.py:_warmed": {"scope": "household", "reason": "[library file] files read into the page cache lately"},
    "app/warmup.py:_waiting": {"scope": "server", "reason": "warm reads queued"},
    "app/warmup.py:_warm_locks": {"scope": "server", "reason": "the warm read lock, per loop"},
    "app/subtitles.py:_inflight": {"scope": "household", "reason": "[library file] whole-track reads in flight"},
    "app/subtitles.py:_gates": {"scope": "server", "reason": "per-loop read limits"},
    "app/subtitles.py:_started_by": {
        "scope": "member", "reason": "account -> its unfinished whole-file reads: a per-account cap",
        "test": "tests/test_security_r5_subtitles.py::"
                "test_an_account_may_have_two_new_whole_reads_unfinished_then_gets_a_busy_answer"},
    "app/subtitles.py:_track_memo": {"scope": "household", "reason": "[library file] a file's text tracks"},
    "app/subtitles.py:_embedded_inflight": {"scope": "household", "reason": "[library file] in-flight embedded-track probes by file version"},
    "app/subtitles.py:_windows": {"scope": "household", "reason": "[library file] subtitle windows read lately, by track"},
    "app/subtitles.py:_window_tasks": {"scope": "server", "reason": "running window reads; no keys"},
    "app/subtitles.py:_window_slots": {"scope": "server", "reason": "the window read limit, per loop"},
    "app/subtitles.py:_choosing": {"scope": "server", "reason": "per-loop locks for choosing a read"},
    "app/subtitles.py:_failed": {"scope": "household", "reason": "[library file] failed whole-track reads, retry time"},
    "app/subtitles.py:_failures": {"scope": "household", "reason": "[library file] failed whole-track reads in a row"},
    "app/subtitles.py:_alone": {"scope": "household", "reason": "[library file] files whose all-tracks read failed"},
    "app/subtitles.py:_sidecar_locks": {"scope": "server", "reason": "one sidecar conversion per file at a time"},
    # ------------------------------------------------------------------ accounts, sign-in and the server itself
    "app/security.py:AuthService._valid": {"scope": "server", "reason": "session digest -> last validated (no titles)"},
    "app/security.py:AuthService._checked": {"scope": "server", "reason": "session digest -> last password check"},
    "app/security.py:AuthService._seen_claims": {"scope": "server", "reason": "session -> its last-seen stamp write"},
    "app/security.py:AuthService._dead": {"scope": "server", "reason": "token digests known to name no session (PT-24)"},
    "app/security.py:AuthService._leftovers": {"scope": "server", "reason": "leftover token digests (PT-24)"},
    "app/security.py:AuthService._followed": {"scope": "server", "reason": "old token digest -> its new one (day 11)"},
    "app/security.py:AuthService._legacy_open_until": {"scope": "server", "reason": "the plain-cookie window (PT-35)"},
    "app/security.py:AuthService.revoke_listeners": {"scope": "server", "reason": "callbacks on a sign-out"},
    "app/security.py:AuthService.park_listeners": {"scope": "server", "reason": "callbacks on a session being parked"},
    "app/security.py:AuthService._held": {"scope": "server", "reason": "day 41 r6: username -> its running requests "
                                          "(drained before the name is made again); no titles, emptied as they end"},
    "app/security.py:AuthService._removed": {"scope": "server", "reason": "day 41 r6: username -> the last removed "
                                             "account's generation; no titles"},
    "app/security.py:AuthService._creating": {"scope": "server", "reason": "day 41 r6: usernames being made now"},
    "app/security.py:AuthService._visitor_from": {
        "scope": "server", "reason": "the public demo only: visitor -> the door's made-up address, to count per address"},
    "app/security.py:AuthService._deleting": {"scope": "server", "reason": "day 41 r6: usernames being removed now"},
    "app/security.py:_TRACKED_LOOPS": {"scope": "server", "reason": "day 41 r6: event loops whose worker threads carry "
                                       "the request's lease; no keys"},
    "app/ratelimit.py:RateLimiter._hits": {
        "scope": "server", "reason": "buckets by the caller's key; each limiter's keys are classified where it lives"},
    "app/ratelimit.py:LoginGuard._pairs": {"scope": "server", "reason": "wrong passwords by (username, address)"},
    "app/ratelimit.py:LoginGuard._accounts": {"scope": "server", "reason": "wrong passwords by username"},
    "app/ratelimit.py:LoginGuard._familiar": {"scope": "server", "reason": "last good sign-in by (username, address)"},
    "app/ratelimit.py:LoginGuard._alerted": {"scope": "server", "reason": "when a username's ceiling was reported"},
    "app/devicecode.py:DeviceCodes._failures": {"scope": "server", "reason": "TV code guesses by client"},
    "app/main.py:_pages.pages()": {
        "scope": "server",
        "reason": "the page and its worker per kind of visitor (the store app, the demo): two yes/no keys, the same "
                  "files for everybody, nobody's data"},
    "app/middleware.py:allowed_networks()": {"scope": "server", "reason": "the configured LAN networks"},
    "state._refusal_lines": {"scope": "server", "reason": "refusal log lines by key and address"},
    "state._refusal_places": {"scope": "server", "reason": "refusal log keys per address"},
    "state._refusal_flushed_at": {"scope": "server", "reason": "when refusals were last written"},
    "state._refusal_timer": {"scope": "server", "reason": "the refusal flush timer"},
    "app/routers/system.py:state.<name in _shared>": {
        "scope": "server", "reason": "the status page's qBittorrent and disk asks in flight, one per server"},
    "state._status_failures": {"scope": "server", "reason": "failed qBittorrent status asks in a row"},
    "state._status_held": {"scope": "server", "reason": "the failed status answer, briefly"},
    "state._status_version": {"scope": "server", "reason": "qBittorrent's version"},
    "state._status_items": {"scope": "server", "reason": "how many library files there are"},
    "state._volume_usage": {"scope": "server", "reason": "disk free space, 30 s"},
    "app/config.py:get_settings()": {"scope": "server", "reason": "the configuration"},
    "app/config.py:Settings.providers_enabled": {"scope": "server",
                                                "reason": "the configuration (day 39: the demo empties it at start-up)"},
    "app/grab.py:bundled_ids()": {"scope": "server", "reason": "the source ids the app ships (app/sources/*.json)"},
    "app/health.py:_low_priority()": {"scope": "server", "reason": "the low-priority command prefix"},
    "app/assets.py:_ENCODED": {"scope": "server", "reason": "compressed static files by digest"},
    "app/assets.py:_STRIPPED": {"scope": "server", "reason": "stripped static files by name and digest"},
    "app/assets.py:FreshFiles.prepared": {"scope": "server", "reason": "served static files"},
    "app/db.py:Database._idle": {"scope": "server", "reason": "the connection pool"},
    "app/db.py:Database.checkpoints": {"scope": "server", "reason": "WAL checkpoint counts"},
    "app/db.py:slow_writes": {"scope": "server", "reason": "slow write timings for tests and sandbox reports"},
    "app/indexer.py:MediaIndexer._tasks": {"scope": "server", "reason": "the indexer's tasks"},
    "app/indexer.py:MediaIndexer.listeners": {"scope": "server", "reason": "callbacks after an index pass"},
    "app/indexer.py:MediaIndexer.unavailable": {"scope": "server", "reason": "day 31 P0: which media roots the last "
                                                                            "scan found missing or empty (no account)"},
    "app/indexer.py:MediaIndexer.empty_roots": {"scope": "server", "reason": "#401 S6: root indexes the last scan "
                                                                            "found empty with no rows"},
    "app/indexer.py:MediaIndexer.walk_failed": {"scope": "server", "reason": "#401 review: root indexes the last scan "
                                                                            "couldn't fully read (never offered to "
                                                                            "Forget)"},
    "app/indexer.py:MediaIndexer._ts_verdicts": {"scope": "household", "reason": "[library file] day 38 follow-up "
                                                 "to #543: whether each media-root .ts/.m2ts file is MPEG-TS, by "
                                                 "its size and mtime; the scan's own, no account in it"},
    "app/indexer.py:MediaIndexer.held": {"scope": "household", "reason": "[library file] day 31 P0: library files a "
                                                                         "scan missed in bulk, kept 6 h or until the "
                                                                         "administrator's Forget (also in "
                                                                         "table:settings); only their count is said"},
    "app/indexer.py:MediaIndexer.unsure": {"scope": "household", "reason": "[library file] missing library files the "
                                                                           "last scan couldn't place, kept for whoever "
                                                                           "has a place in them; only their count is "
                                                                           "said"},
    "app/logging_setup.py:_listener": {"scope": "server", "reason": "the log queue listener"},
    "app/logging_setup.py:_file_handler": {"scope": "server", "reason": "day 32: the rotated log file's writer. The file holds client addresses and route templates (never a path, name, title, hash or session id) for 7 days: docs/SECURITY.md \"Day 32: the persisted log\""},
    "app/logging_setup.py:_file_listener": {"scope": "server", "reason": "the file's own writer thread (day 32): so a stalled data disk never holds stdout"},
    "app/logging_setup.py:_file_tap": {"scope": "server", "reason": "feeds the file's queue with scrubbed lines (PersistedFormatter)"},
    "app/logging_setup.py:_uvicorn_tap": {"scope": "server", "reason": "copies uvicorn's own errors, scrubbed, to that file's queue"},
    "app/logging_setup.py:_file_note": {"scope": "server", "reason": "why the log file is off (an error class), for the administrator's status"},
    "app/logging_setup.py:ErrorTally._kinds": {"scope": "server", "reason": "day 39: counts of recent warning/error kinds (module, level, code line, exception class; never a message, name, title or path) for the administrator's problem report, at most 40, admin-only: docs/OPERATIONS.md \"Report a problem\""},
    # ------------------------------------------------------------------ SQLite tables
    "table:users": {"scope": "server", "reason": "accounts (the administrator's to manage)"},
    "table:sessions": {"scope": "server", "reason": "sign-ins by token digest, looked up by the presented token only"},
    "table:settings": {"scope": "server", "reason": "server settings"},
    "table:device_codes": {"scope": "server", "reason": "TV sign-in codes, stored as digests"},
    "table:user_ratings": {"scope": "member", "reason": "day 36: each account's level (Kids ... Everything), set by the "
                                                       "administrator, read by that account's own requests",
                           "test": "tests/test_ratings.py::test_a_levels_filtering_is_per_person"},
    "table:user_watchlist": {"scope": "member", "reason": "My List rows by account",
                             "test": "tests/test_accounts.py::test_watchlist_and_progress_are_per_account"},
    "table:user_playback": {"scope": "member", "reason": "resume points by account",
                            "test": "tests/test_accounts.py::test_watchlist_and_progress_are_per_account"},
    "table:watchlist": {"scope": "none", "reason": "legacy shared list, moved into the administrator's rows at start",
                        "test": "tests/test_accounts.py::test_legacy_shared_data_moves_to_the_administrator"},
    "table:playback": {"scope": "none", "reason": "legacy shared points, moved into the administrator's rows at start",
                       "test": "tests/test_accounts.py::test_legacy_shared_data_moves_to_the_administrator"},
    "table:submissions": {"scope": "member", "reason": "who added which download; a member sees its own name only",
                          "test": "tests/test_pentest_members.py::test_members_see_you_and_no_other_accounts_name"},
    "table:ready_ahead": {"scope": "member", "reason": "ready-ahead openings by account",
                          "test": "tests/test_download_permissions.py::test_someone_elses_ready_ahead_opening_stays_theirs"},
    "table:user_ready_ahead": {"scope": "member", "reason": "each account's ready-ahead opt-in, read by its account",
                               "test": D27 + "test_b_never_sees_or_changes_a_s_follows_or_ready_ahead"},
    "table:user_language": {"scope": "member", "reason": "day 28: each account's language (day 30: and subtitle look), read "
                                                        "and set by its account; Library health sees the set of languages, never whose",
                            "test": "tests/test_d28_subtitles.py::test_b_never_sees_or_changes_a_s_language"},
    "table:user_avatar": {"scope": "member", "reason": "day 30 P0: the picture each account chose, read and set by "
                                                      "that account only",
                          "test": "tests/test_d30_avatar.py::test_nobody_sets_or_reads_another_accounts_picture"},
    "table:user_tracks": {"scope": "member", "reason": "day 28 round 2: the soundtrack and subtitles each account "
                                                      "picked in a file, and (bugfinder #156 1b) when it chose to "
                                                      "keep that copy or switched away from it, read only by that "
                                                      "account",
                          "test": "tests/test_d28_subtitles.py::test_b_never_sees_or_changes_a_s_tracks"},
    "app/subtitle_ads.py:_cache": {"scope": "household", "reason": "[library file] cleaned subtitle answers, by "
                                                                   "their own digest"},
    "app/subfinder.py:_ROOT": {"scope": "server", "reason": "day 28: the folder found subtitles are kept in (config)"},
    "app/language.py:_known": {"scope": "member", "reason": "day 28: table:user_language's rows, remembered by account",
                               "test": "tests/test_d28_subtitles.py::test_b_never_sees_or_changes_a_s_language"},
    "table:user_follows": {"scope": "member", "reason": "shows each account follows, read by its account",
                           "test": D27 + "test_b_never_sees_or_changes_a_s_follows_or_ready_ahead"},
    "table:follow_grabs": {"scope": "household", "reason": "followed episodes the service fetched (shared library)"},
    "table:title_pick": {"scope": "household", "reason": "\"Wrong title?\": the right title of a library file, set by an "
                                                      "administrator for everyone (shared library)"},
    "table:user_smart": {"scope": "member", "reason": "day 32: what smart Auto-get keeps per account and show (its "
                                                    "switch, furthest episode), read by its account",
                         "test": "tests/test_smartget.py::test_one_accounts_shows_stay_its_own"},
    "table:user_awake": {"scope": "member", "reason": "#110: each account's Go back place and time (the last press "
                                                    "before an autoplay chain), read by its account",
                         "test": "tests/test_asleep.py::test_one_account_never_sees_anothers"},
    "table:smart_accounts": {"scope": "member", "reason": "day 32: an account's one yes or \"Not now\" to smart "
                                                         "Auto-get (its rights acknowledgement), read by its account",
                             "test": "tests/test_smartget.py::test_one_accounts_shows_stay_its_own"},
    "table:smart_grabs": {"scope": "member", "reason": "day 32: what smart Auto-get fetched for an account, for its "
                                                      "nightly caps and the sheet's line (kept 30 days); never read "
                                                      "by another account",
                          "test": "tests/test_smartget.py::test_one_accounts_shows_stay_its_own"},
    "table:recommendation_feedback": {
        "scope": "member", "reason": "dismissed and shown titles by account",
        "test": "tests/test_recommend.py::test_real_accounts_do_not_share_feedback_and_delete_cleans_it"},
    "table:recommendation_slates": {
        "scope": "member", "reason": "each account's recommendation slate",
        "test": "tests/test_recommend.py::test_dismiss_undo_small_pool_and_account_isolation"},
    "table:account_activity": {
        "scope": "household", "reason": "sign-in times per account, for the administrator's Activity page only"},
    "table:audit": {"scope": "household", "reason": "who did what, for the administrator's Activity page only"},
    "table:player_reports": {"scope": "household", "reason": "reloads and refused PiP per device, for the administrator"},
    "table:player_starts": {"scope": "household", "reason": "start times per device, for the administrator"},
    "table:media": {"scope": "household", "reason": "the library"},
    "app/intro.py:Service.pending": {"scope": "server", "reason": "bounded work queue of library IDs only"},
    "app/intro.py:Service.failed": {"scope": "server", "reason": "bounded retry times of library IDs only"},
    "app/intro.py:Service.library": {"scope": "server", "reason": "library pass plans of library IDs only, one per season, ordered by watch times derived from every account's user_playback and legacy playback rows"},
    "table:media_intro": {"scope": "household", "reason": "[library file] bounded opening evidence and markers"},
    "table:media_finished": {"scope": "household", "reason": "[library file] finished sightings of library files"},
    "table:kept_copies": {"scope": "household", "reason": "the library: titles someone asked to keep two copies of, "
                                                         "by the caretaker's copy key; no account (docs/ANOTHER-COPY.md)"},
    "table:unused_copies": {"scope": "household", "reason": "the library: copies an administrator marked not to use, "
                                                           "for the household; no account (docs/LIBRARY-HEALTH.md)"},
    "table:fake_copies": {"scope": "household", "reason": "hashes of copies found to be fakes, with why and when; "
                                                         "no title, no account (app/fakes.py, P0 #167)"},
    "table:fake_overrides": {"scope": "household", "reason": "hashes of fakes someone added by hand anyway, and when; "
                                                             "never listed again; no title, no account (#997)"},
    "table:media_health": {"scope": "household", "reason": "[library file] each file's last check"},
    "table:media_print": {"scope": "household", "reason": "[library file] each file's fingerprint, to know it again "
                                                          "after a rename; no account in it"},
    "table:media_damage": {"scope": "household", "reason": "[library file] spots a player couldn't play through"},
    # Day 31, the Library caretaker (docs/LIBRARY-CARETAKER.md; SECURITY.md "Day 31: the Library caretaker"). Its
    # settings and its quiet-hour counters (24 hours with anyone present, never who: caretaker:config, caretaker:quiet)
    # are rows of table:settings; tests/test_d31_caretaker.py::test_quiet_hours_are_the_same_whoever_was_present.
    "table:caretaker_actions": {
        "scope": "member", "reason": "[library file] copies the caretaker remuxed, set aside or asked again for, for the "
                                     "administrator's Settings card (members get 403). Day 32: an action's stamp also holds "
                                     "each account's resume point on a copy set aside (``resume``: username, position), "
                                     "only so Undo can give it back; security.delete_user scrubs the account's entries "
                                     "(security._forget_resume_points) and Undo gives back only to accounts that exist. Day 41: "
                                     "each entry also holds the account's generation, and Undo gives back only to that "
                                     "same generation (a name removed and made again gets nothing)",
        "test": ["tests/test_d40_library_use.py::test_household_only",
                 "tests/test_d40_library_use.py::test_review_rechecks_and_undo_restores_last_copy",
                 "tests/test_d32_caretaker_router.py::test_an_account_deleted_before_undo_gets_no_resume_point_back_nor_does_a_name_made_again",
                 "tests/test_d41_save_identity.py::test_undo_never_gives_a_deleted_accounts_point_to_the_name_made_again",
                 "tests/test_d32_caretaker_router.py::test_undo_gives_a_point_only_to_accounts_that_exist_even_if_the_stamp_still_names_a_deleted_one"]},
    "app/caretaker.py:Caretaker._skip": {"scope": "server", "reason": "media id -> when the caretaker looks at a file it "
                                         "couldn't read again; never answers a request"},
    "state._caretaker": {"scope": "server", "reason": "the caretaker's background task"},
    "app/caretaker.py:Caretaker._facts": {"scope": "household", "reason": "[library file] (id, size, mtime) -> a copy's "
                                          "picture size and soundtrack languages, for the administrator's tidying"},
    "app/caretaker.py:Caretaker._decided": {"scope": "server", "reason": "library groups the caretaker can't tidy until "
                                            "a copy changes (ids, sizes, mtimes); never answers a request"},
    "app/releases.py:preferences": {"scope": "server", "reason": "the administrator's Get & play preference for the "
                                    "household (configuration, the same for every account)"},
    "app/releases.py:_piece_sizes": {
        "scope": "household",
        "reason": "bounded in-memory LRU (info_hash -> observed piece_length bytes) learned from household torrent "
                  "metadata (never browsing warms); used by estimated_piece_bytes to avoid mis-ranking giant packs"},
    "table:probe_cache": {"scope": "household", "reason": "[library file] ffprobe plans across restarts"},
    # Day 32, family-safe sources (docs/FAMILY-SAFE.md): "Show adult results" is a row of table:settings
    # (family.show_adult), the administrator's own configuration: it changes what only an administrator's Sources
    # search shows, never a member's answer (tests/test_family_safe.py::test_members_never_see_adult_results_even_on).
    # No cache: each search reads it, and only counts of what was left out are logged.
    # Day 32, free films (docs/FREE-FILMS.md): the fetches in flight, by film (the public-domain list in
    # app/freefilms.py). They hold a film's progress and a failure's words, never who pressed Play: one fetch serves
    # whoever asks, and every member sees the same list.
    "app/freefilms.py:state.<RUNS in runs>": {"scope": "server", "reason": "free-film fetches by film id: progress and "
                                              "failure words, no account in them (two presses are one fetch)"},
    # Static Play on (docs/SCREENS-API.md): a member's open screens and the one command in flight to each, in memory
    # for seconds. Every entry carries its account and generation and every read filters by both, so no member (nor
    # the administrator) lists, reaches or acks another's screen; a command is never stored past its ~6 s answer.
    "state._screens": {"scope": "member", "test": [SCREENS + "test_another_member_and_the_administrator_see_and_"
                                                   "reach_nothing_of_each_other",
                                                   SCREENS + "test_screens_privacy_scope_is_the_member"],
                       "reason": "the relay holding each member's open screens (below)"},
    "app/routers/screens.py:ScreenRelay.screens": {
        "scope": "member", "test": [SCREENS + "test_another_member_and_the_administrator_see_and_reach_nothing_of_each_other",
                                    SCREENS + "test_a_new_account_of_the_same_name_never_sees_the_old_ones_screens"],
        "reason": "private screen id -> (account, generation, sign-in digest, generic name, what it plays and where); "
                  "listed and reached only by that account's own sign-ins"},
    "app/routers/screens.py:ScreenRelay.receipts": {
        "scope": "member", "test": [SCREENS + "test_declined_ack_answers_409_and_only_the_target_may_ack",
                                    SCREENS + "test_an_unacked_command_times_out_504_and_nothing_lingers"],
        "reason": "receipt -> the one command in flight to a member's own screen; answered only by that screen, gone "
                  "when answered or after ~6 s"},
}

# The member-unproven stores: follow-up work, each for its own PR (card rule 9), ranked by family harm (what one
# member can learn of another's searching, opening and downloading, and how easily). Only shrinks.
DEBT: list[str] = [
    # Release lookups, the local index's answers and cached_titles were made per member by PT-88b (#165). The last 12
    # were paid on day 27 (docs/SECURITY.md "Day 27: the manifest's debt"): the public sources' pages, namesake
    # verdicts, download tokens, the four Downloads caches and "Check again" per member, each with the
    # tests/test_d27_privacy_debt.py test its entry names; the follows and ready-ahead tables proven per account.
]
