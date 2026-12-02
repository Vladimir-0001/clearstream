"""Search ranking and same-name labels (QA 2026-11-21, docs/CATALOG.md "Search ranking").

"planet earth" on a phone: the BBC series sat under 12 film cards, "Escape from Planet Earth" ranked above the
film actually called "Planet Earth" (1974), and that film had no disambiguator because no other *film* shares
its name."""

from __future__ import annotations

import httpx

from app.entertainment import Title, match


def _meta(identity: str, name: str, year: str, kind: str, **extra: object) -> dict[str, object]:
    return {"id": identity, "imdb_id": identity, "name": name, "releaseInfo": year, "type": kind, **extra}


MOVIES = [  # Cinemeta's order for "planet earth" (production cache, 2026-11-21), trimmed
    _meta("tt0765446", "Escape from Planet Earth", "2013", "movie"),
    _meta("tt0072000", "Planet Earth", "1974", "movie"),
    _meta("tt3827540", "Invasion Planet Earth", "2019", "movie"),
    _meta("tt12833022", "Planet Earth: A Celebration", "2020", "movie"),
    _meta("tt0193283", "The Last Man on Planet Earth", "1999", "movie"),
]
SERIES = [
    _meta("tt0795176", "Planet Earth", "2006", "series"),
    _meta("tt5491994", "Planet Earth II", "2016", "series"),
    _meta("tt0478073", "Final Days of Planet Earth", "2006", "series"),
    _meta("tt1640066", "Planet Earth", "1986", "series"),
    _meta("tt1108512", "Planet Earth: The Future", "2006", "series"),
]
FULL = {
    "movie/tt0072000": _meta("tt0072000", "Planet Earth", "1974", "movie", genres=["Sci-Fi"],
                             country="United States", description="A pilot film.", imdbRating="5.8"),
    "series/tt0795176": _meta("tt0795176", "Planet Earth", "2006", "series", genres=["Documentary"],
                              country="United Kingdom", description="Emmy Award-winning series.",
                              imdbRating="9.4", poster="https://images.metahub.space/poster/small/tt0795176/img"),
    "series/tt1640066": _meta("tt1640066", "Planet Earth", "1986", "series", description="A PBS series."),
}


def _routes(upstream: object) -> None:
    routes = upstream.routes  # type: ignore[attr-defined]
    routes["v3-cinemeta.strem.io/catalog/movie/top/search=planet earth.json"] = (
        lambda r: httpx.Response(200, json={"metas": MOVIES}))
    routes["v3-cinemeta.strem.io/catalog/series/top/search=planet earth.json"] = (
        lambda r: httpx.Response(200, json={"metas": SERIES}))
    for key, body in FULL.items():
        routes[f"v3-cinemeta.strem.io/meta/{key}.json"] = lambda r, body=body: httpx.Response(200, json={"meta": body})


def test_exact_names_rank_first_then_prefixes_then_the_rest(authed, upstream):
    _routes(upstream)
    movies = authed.get("/api/entertainment/catalog", params={"kind": "movie", "q": "planet earth"}).json()["items"]
    assert [t["id"] for t in movies] == ["tt0072000", "tt12833022", "tt0765446", "tt3827540", "tt0193283"]
    assert [t["match"] for t in movies] == ["exact", "prefix", None, None, None]
    series = authed.get("/api/entertainment/catalog", params={"kind": "series", "q": "planet earth"}).json()["items"]
    assert [t["id"] for t in series] == ["tt0795176", "tt1640066", "tt5491994", "tt1108512", "tt0478073"]


def test_every_same_name_result_is_labelled_across_kinds(authed, upstream):
    _routes(upstream)
    movies = authed.get("/api/entertainment/catalog", params={"kind": "movie", "q": "planet earth"}).json()["items"]
    labels = {t["id"]: t["disambiguator"] for t in movies}
    # Alone among films, but the BBC and PBS series share its name: it is told apart too.
    assert labels["tt0072000"] == "1974 · Sci-Fi film · United States"
    assert labels["tt0765446"] is None  # no namesake anywhere
    series = authed.get("/api/entertainment/catalog", params={"kind": "series", "q": "planet earth"}).json()["items"]
    labels = {t["id"]: t["disambiguator"] for t in series}
    assert labels["tt0795176"] == "2006 · Documentary series · United Kingdom"
    assert labels["tt1640066"].startswith("1986 · Series")
    assert labels["tt5491994"] is None
    bbc = next(t for t in series if t["id"] == "tt0795176")
    assert bbc["poster"] is None  # known-wrong upstream poster: the card shows its title placeholder


def test_the_other_kind_failing_leaves_the_search_working(authed, upstream):
    _routes(upstream)
    del upstream.routes["v3-cinemeta.strem.io/catalog/series/top/search=planet earth.json"]  # 404: unavailable
    movies = authed.get("/api/entertainment/catalog", params={"kind": "movie", "q": "planet earth"}).json()["items"]
    assert movies[0]["id"] == "tt0072000"
    assert all(t["disambiguator"] is None for t in movies)  # no namesake known


def _title(name: str, year: str = "") -> Title:
    return Title(id="tt0000001", kind="movie", title=name, year=year)


def test_match_ignores_case_punctuation_spacing_and_a_leading_article():
    assert match(_title("The Office"), "office") == "exact"
    assert match(_title("Office"), "the office") == "exact"
    assert match(_title("Planet  Earth!"), "planet earth") == "exact"
    assert match(_title("Planet Earth: The Future"), "Planet Earth") == "prefix"
    assert match(_title("Planet Earthling"), "planet earth") is None  # whole words only
    assert match(_title("Escape from Planet Earth"), "planet earth") is None
    assert match(_title("Planet Earth", "2006"), "planet earth 2006") == "exact"
    assert match(_title("Planet Earth", "1986"), "planet earth 2006") is None
    assert match(_title("Glass Meridian 2049", "2017"), "glass meridian 2049") == "exact"
    assert match(_title("Anything"), "   ") is None
