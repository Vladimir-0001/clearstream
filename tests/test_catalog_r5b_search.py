"""Day 1 user-team search findings (docs/CATALOG.md "Day 1").

"shogun" put the 1980 series, a making-of and obscure titles above Shōgun (2024), which on a phone sat behind
"See all" because "Shōgun" did not count as the name typed; "teh office" found nothing at all."""

from __future__ import annotations

from collections import Counter

import httpx

from app.entertainment import COMMON_WORDS, Title, match, respelled, same_name

CINEMETA = "v3-cinemeta.strem.io"
CATALOG = "/api/entertainment/catalog"


def _meta(identity: str, name: str, year: str, kind: str = "series", **extra: object) -> dict[str, object]:
    return {"id": identity, "imdb_id": identity, "name": name, "releaseInfo": year, "type": kind, **extra}


# Cinemeta's "shogun" series results (2026-11-21), in the order the old ranking left them: the exact ASCII names
# first, then Shōgun (2024), which didn't match at all.
SHOGUN = [
    _meta("tt0080274", "Shogun", "1980"),
    _meta("tt33203997", "Shogun: The Making of Shogun", "2024"),
    _meta("tt39294234", "Shogunned", "2025"),
    _meta("tt0099999", "Shogun", "2011"),  # an obscure namesake
    _meta("tt2788316", "Shōgun", "2024"),
]
SHOGUN_FULL = {  # what the title lookups say (Cinemeta's own figures for the two real ones)
    "tt0080274": _meta("tt0080274", "Shogun", "1980", genres=["Drama"], imdbRating="8.1", popularity=0.0017,
                       description="An English navigator in feudal Japan."),
    "tt0099999": _meta("tt0099999", "Shogun", "2011", genres=["Animation"], description="A short."),
    "tt2788316": _meta("tt2788316", "Shogun", "2024–2026", genres=["Drama"], imdbRating="8.6", popularity=1.0951,
                       description="Lord Yoshii Toranaga fights for his life."),
}


def _shogun(upstream) -> None:
    routes = upstream.routes
    routes[f"{CINEMETA}/catalog/series/top/search=shogun.json"] = lambda r: httpx.Response(200, json={"metas": SHOGUN})
    routes[f"{CINEMETA}/catalog/movie/top/search=shogun.json"] = lambda r: httpx.Response(200, json={"metas": [
        _meta("tt0083069", "Shogun", "1980", "movie")]})
    for identity, body in SHOGUN_FULL.items():
        routes[f"{CINEMETA}/meta/series/{identity}.json"] = lambda r, b=body: httpx.Response(200, json={"meta": b})


def test_names_compare_without_accents():
    assert same_name("Shōgun") == same_name("SHOGUN") == "shogun"
    assert same_name("Amélie") == "amelie" and same_name("Pokémon: The Movie") == "pokemon the movie"
    assert match(Title(id="tt2788316", kind="series", title="Shōgun", year="2024"), "shogun") == "exact"
    assert match(Title(id="tt0211915", kind="movie", title="Amelie"), "Amélie") == "exact"


def test_shogun_2024_ranks_first_and_counts_as_the_name_typed(authed, upstream):
    _shogun(upstream)
    items = authed.get(CATALOG, params={"kind": "series", "q": "shogun"}).json()["items"]
    # Every exact name first, the popular 2024 series ahead of the 1980 one and the obscure namesake; then the
    # prefix match, then the rest.
    assert [t["id"] for t in items] == ["tt2788316", "tt0080274", "tt0099999", "tt33203997", "tt39294234"]
    assert [t["match"] for t in items] == ["exact", "exact", "exact", "prefix", None]
    assert items[0]["disambiguator"].startswith("2024")  # told apart from its namesakes


def test_titles_without_a_popularity_keep_the_search_order(authed, upstream):
    _shogun(upstream)
    for identity in SHOGUN_FULL:
        upstream.routes.pop(f"{CINEMETA}/meta/series/{identity}.json")  # lookups fail: previews only
    items = authed.get(CATALOG, params={"kind": "series", "q": "shogun"}).json()["items"]
    assert [t["id"] for t in items][:3] == ["tt0080274", "tt0099999", "tt2788316"]  # Cinemeta's order, all exact


OFFICE = [_meta("tt0386676", "The Office", "2005–2013"), _meta("tt0290978", "The Office", "2001–2003"),
          _meta("tt31187479", "The Office Movers", "2024–")]
ICE = [_meta("tt39123061", "The Ramparts of Ice", "2026"), _meta("tt19759666", "The Book of Ice Cream", "2022")]


def _office(upstream, typed: str, answer: list[dict[str, object]]) -> None:
    routes = upstream.routes
    routes[f"{CINEMETA}/catalog/series/top/search={typed}.json"] = lambda r: httpx.Response(200, json={"metas": answer})
    routes[f"{CINEMETA}/catalog/series/top/search=the office.json"] = lambda r: httpx.Response(200, json={
        "metas": OFFICE})
    for query in (typed, "the office"):  # no films by either name
        routes[f"{CINEMETA}/catalog/movie/top/search={query}.json"] = lambda r: httpx.Response(200, json={"metas": []})


def _searched(upstream) -> list[str]:
    return [r.url.path.split("search=")[1] for r in upstream.requests if "/catalog/series/top/search=" in r.url.path]


def test_a_search_that_finds_nothing_is_retried_respelled(authed, upstream):
    _office(upstream, "teh office", [])
    page = authed.get(CATALOG, params={"kind": "series", "q": "teh office"}).json()
    assert page["corrected"] == "the office"
    assert [t["title"] for t in page["items"]][:2] == ["The Office", "The Office"]
    assert page["items"][0]["match"] == "exact"  # ranked against the respelled name
    assert _searched(upstream) == ["teh office.json", "the office.json"]  # one retry, no more


def test_results_named_nothing_like_the_query_are_retried_too(authed, upstream):
    _office(upstream, "the ofice", ICE)  # Cinemeta's answer for "the ofice": ice, not offices
    page = authed.get(CATALOG, params={"kind": "series", "q": "the ofice"}).json()
    assert page["corrected"] == "the office" and page["items"][0]["id"] == "tt0386676"


def test_a_good_search_is_never_retried(authed, upstream):
    _office(upstream, "the office", OFFICE)
    page = authed.get(CATALOG, params={"kind": "series", "q": "the office"}).json()
    assert page["corrected"] is None
    assert _searched(upstream) == ["the office.json"]


def test_a_respelling_that_finds_no_such_name_keeps_the_typed_results(authed, upstream):
    _office(upstream, "the ofice", ICE)
    upstream.routes[f"{CINEMETA}/catalog/series/top/search=the office.json"] = lambda r: httpx.Response(200, json={
        "metas": ICE})
    page = authed.get(CATALOG, params={"kind": "series", "q": "the ofice"}).json()
    assert page["corrected"] is None and [t["id"] for t in page["items"]] == ["tt39123061", "tt19759666"]


def test_respelled_fixes_one_letter_and_leaves_known_words():
    known = Counter({w: 50 for w in COMMON_WORDS})
    known.update(["kestrelyn", "matrix", "toxic"])
    assert respelled("teh office", known) == "the office"
    assert respelled("Teh Office", known) == "The Office"  # capitals kept as typed
    assert respelled("kestrelin", known) == "kestrelyn"  # a changed letter
    assert respelled("matirx 1999", known) == "matrix 1999"  # numbers stay
    assert respelled("the offfice", known) == "the office"  # an extra letter
    assert respelled("toxic avenger", known) is None  # nothing one edit from "avenger": no retry
    assert respelled("the office", known) is None
    assert respelled("xq", known) is None  # too short to guess


# Day-1 review (docs/CATALOG.md "Day 1 review"): a word still being typed is no misspelling.
LASSO = [_meta("tt10986410", "Ted Lasso", "2020–")]
LAST = [_meta("tt1489409", "Last Man Standing", "2011–2021"), _meta("tt3581920", "The Last of Us", "2023–")]


def test_a_last_word_still_being_typed_is_not_respelled(authed, upstream):
    routes = upstream.routes
    routes[f"{CINEMETA}/catalog/series/top/search=lass.json"] = lambda r: httpx.Response(200, json={"metas": LASSO})
    routes[f"{CINEMETA}/catalog/series/top/search=last.json"] = lambda r: httpx.Response(200, json={"metas": LAST})
    for query in ("lass", "last"):
        routes[f"{CINEMETA}/catalog/movie/top/search={query}.json"] = lambda r: httpx.Response(200, json={"metas": []})
    page = authed.get(CATALOG, params={"kind": "series", "q": "lass"}).json()
    # Before the fix: "lass" became "last" (a common word) and Ted Lasso gave way to Last Man Standing.
    assert page["corrected"] is None and [t["title"] for t in page["items"]] == ["Ted Lasso"]
    assert _searched(upstream) == ["lass.json"]  # no second Cinemeta search for a prefix


def test_keep_last_leaves_only_the_last_word_as_typed():
    known = Counter({w: 50 for w in COMMON_WORDS})
    assert respelled("teh lass", known, keep_last=True) == "the lass"
    assert respelled("lass", known) == "last" and respelled("lass", known, keep_last=True) is None


def test_suggestions_while_typing_are_never_respelled(authed, upstream):
    _office(upstream, "teh office", [])
    page = authed.get(CATALOG, params={"kind": "series", "q": "teh office", "suggest": "1"}).json()
    assert page["corrected"] is None and page["items"] == []
    assert _searched(upstream) == ["teh office.json"]  # before the fix: a second search for "the office"
