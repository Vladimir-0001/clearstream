"""Day 30, UI round 10 area 3 (docs/PLAY-NOW.md "Day 30: clean suggestions"): search reads cleanly.

- A library file named "<Show> s02ep4" is an episode of its show, never a film under its raw name: search listed it
  "<Show> s02ep4 · Movie" (hands-on audit 2026-12-03, ux-audit/20261203/notes.md "SEARCH"; 1 of production's 383
  video files).
- A search that found nothing (respelled word by word too) is answered for the title index's nearest name of that kind,
  from the shared titles and the asking account's own searches only, as a respelled search ("Showing results for");
  none when none is close."""

from __future__ import annotations

import asyncio
import statistics
import time

import httpx
import pytest

from app import titleindex
from app.routers import entertainment as routes
from app.routers.library import file_identity
from app.titleindex import TitleIndex
from tests.test_accounts import create, member
from tests.test_d24_suggest import _ready, _title


def _file(rel_path: str) -> tuple[str, str, str]:
    return file_identity({"rel_path": rel_path, "kind": "video"})


def test_d30_an_ep_numbered_file_is_its_shows_episode_not_a_film() -> None:
    assert _file("Harbor Lights s02ep4.mkv") == ("series", "Harbor Lights", ""), "before: ('movie', 'Harbor Lights s02ep4')"
    assert _file("The.Show.S03EP22.720p.mkv") == ("series", "The Show", "")
    assert _file("Show s1 ep3.mkv") == ("series", "Show", "")


def test_d30_guard_films_with_s_and_e_letters_stay_films() -> None:
    """Guard (passes before too): the wider marker reads no film as a show."""
    assert _file("Se7en.1995.1080p.mkv") == ("movie", "Se7en", "1995")
    assert _file("Seven.Samurai.1954.mkv") == ("movie", "Seven Samurai", "1954")
    assert _file("Sleepless.in.Seattle.1993.mkv") == ("movie", "Sleepless in Seattle", "1993")
    assert _file("Larkspur.S01E03.1080p.WEB.mkv") == ("series", "Larkspur", "")


def test_d30_nearest_names_a_close_title_and_never_invents_one() -> None:
    index = TitleIndex(None)
    index.learn([_title("tt0900001", "Harbor Lights", "2008", "series", popularity=90),
                 _title("tt0900004", "The Night Desk", "2005", "series", popularity=80),
                 _title("tt0900005", "Paper Moons", "1999", popularity=70)])
    assert index.nearest("harbr lights") == ["Harbor Lights"]
    assert index.nearest("the nigt desk", kind="series") == ["The Night Desk"]
    assert index.nearest("the nigt desk", kind="movie") == [], "only names of the kind asked"
    assert index.nearest("zqxjvwpk") == [], "guard: noise is close to nothing, so no chip is made up"
    assert index.nearest("ma") == [], "too short to guess from"


def test_d30_nearest_in_four_thousand_titles_is_quick() -> None:
    index = TitleIndex(None)
    words = ["the", "dark", "star", "night", "love", "planet", "house", "king", "war", "blue"]
    index.learn([_title(f"tt{4000000 + i}", f"{words[i % 10]} {words[i // 10 % 10]} {i}", popularity=i % 97)
                 for i in range(titleindex.MAX_TITLES)])
    times = []
    for q in ["zqxjvwpk", "the drak", "plnet house"] * 3:
        start = time.perf_counter()
        index.nearest(q)
        times.append(time.perf_counter() - start)
    ms = round(statistics.median(times) * 1000)
    assert ms < 1_500, times  # x86: ~10 ms; whole ms with slack (timing lint); only a search that found nothing asks


def _routes(upstream) -> None:
    def found(name: str, metas: list[dict]) -> None:
        for kind in ("movie", "series"):
            upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search={name}.json"] = (
                lambda r, kind=kind: httpx.Response(200, json={"metas": metas if kind == "movie" else []}))
    diaries = [{"id": "tt9999901", "name": "Obscurity Diaries"}]
    found("obscurity diaries", diaries)
    found("Obscurity Diaries", diaries)  # the index's name as written (Cinemeta ignores case; this fake doesn't)
    found("obscurty diaries", [])
    found("zqxjvwpk", [])


def _search(client, q: str, **params: str) -> dict:
    answer = client.get("/api/entertainment/catalog", params={"kind": "movie", "q": q, **params})
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_d30_no_results_search_the_accounts_own_nearest_name_never_another_accounts(authed, upstream):
    """Member A/B (rule 9): A searched "obscurity diaries"; A's typo finds nothing at Cinemeta and is answered for A's
    title, said as a respelled search (``corrected``); B's same typo stays empty (B never saw it), as does the
    administrator's. Suggestions while typing are never respelled, by this either."""
    create(authed)
    create(authed, "sister")
    a, b = member(authed), member(authed, "sister")
    _routes(upstream)
    assert _search(a, "obscurity diaries")["items"]
    _ready(authed.app.state.cs)
    found = _search(a, "obscurty diaries")
    assert [t["title"] for t in found["items"]] == ["Obscurity Diaries"], "before: no results"
    assert found["corrected"] == "Obscurity Diaries"
    for other in (b, authed):
        missing = _search(other, "obscurty diaries")
        assert missing["items"] == [] and not missing["corrected"], "B is offered none of A's searches"
    typed = _search(a, "obscurty diaries", suggest="1")
    assert typed["items"] == [] and not typed["corrected"]


def test_d30_guard_noise_is_answered_with_nothing(authed, upstream):
    """Guard (passes before too): nothing close, so no search is made for a name nobody typed."""
    _routes(upstream)
    assert _search(authed, "obscurity diaries")["items"]
    _ready(authed.app.state.cs)
    found = _search(authed, "zqxjvwpk")
    assert found["items"] == [] and not found["corrected"]


def test_d30_guard_a_failed_search_for_the_nearest_name_keeps_the_empty_answer(authed, upstream):
    """Guard: Cinemeta failing on the nearest name's search is no 502; the typed search's empty answer stands."""
    _routes(upstream)
    assert _search(authed, "obscurity diaries")["items"]
    _ready(authed.app.state.cs)
    for kind in ("movie", "series"):
        upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search=Obscurity Diaries.json"] = (
            lambda r: httpx.Response(503))
    found = _search(authed, "obscurty diaries")
    assert found["items"] == [] and not found["corrected"]


# Review of #355 (should-fix 3): a show's name with no films was respelled in Movies (four real names, 0.80-0.89
# alike), and the page headlined the respell above TV Shows' exact show. Made-up names as alike.
@pytest.mark.parametrize(("show", "film"), [("Pondly", "Pond"), ("Gracker", "Cracker"), ("Andra", "Andre"),
                                            ("Hackles", "Hackers")])
def test_d30_a_show_name_with_no_films_is_never_respelled_in_movies(authed, upstream, show, film):
    def route(kind: str, q: str, metas: list[dict]) -> None:
        upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search={q}.json"] = (
            lambda r: httpx.Response(200, json={"metas": metas}))
    shown = [{"id": "tt0910001", "name": show}]
    films = [{"id": "tt0910002", "name": film}]
    for q in (show.lower(), show):
        route("series", q, shown)
        route("movie", q, [])
    for q in (film.lower(), film):
        route("movie", q, films)
        route("series", q, [])
    assert _search(authed, film.lower())["items"]  # the film is a title this account was shown
    _ready(authed.app.state.cs)
    movies = _search(authed, show.lower())
    assert movies["items"] == [] and not movies["corrected"], f"before: Movies answered for {film!r}"
    assert [t["title"] for t in _search(authed, show.lower(), kind="series")["items"]] == [show]


def test_d30_a_library_title_like_the_typed_one_keeps_the_empty_answer(authed, upstream):
    """Review of #355: no respell while another group (here the library) has the typed name."""
    _routes(upstream)
    assert _search(authed, "obscurity diaries")["items"]
    _ready(authed.app.state.cs)
    authed.app.state.cs._titles.library([_title("tt0910003", "Obscurty Diaries Live", "2020")])
    found = _search(authed, "obscurty diaries")
    assert found["items"] == [] and not found["corrected"]


def test_d30_a_slow_search_for_the_nearest_name_gives_up_at_near_seconds(authed, upstream, monkeypatch):
    """Review of #355: the extra Cinemeta search has a short timeout; past it, the typed search's empty answer."""
    _routes(upstream)
    assert _search(authed, "obscurity diaries")["items"]
    _ready(authed.app.state.cs)
    catalog = authed.app.state.cs.entertainment
    original = catalog.browse

    async def browse(kind, query, genre, skip, sort="default", disambiguate=False, respell=True, account=None,
                     preferred=None):
        if query == "Obscurity Diaries":
            await asyncio.Event().wait()  # never answers
        return await original(kind, query, genre, skip, sort, disambiguate, respell, account, preferred)

    monkeypatch.setattr(catalog, "browse", browse)
    monkeypatch.setattr(routes, "NEAR_SECONDS", 1.0)
    found = _search(authed, "obscurty diaries")
    assert found["items"] == [] and not found["corrected"]


NOISE = [{"id": "tt0920001", "name": "The Ramparts of Ice"}, {"id": "tt0920002", "name": "The Book of Ice Cream"}]


@pytest.mark.parametrize(("show", "film"), [("Pondly", "Pond"), ("Gracker", "Cracker"), ("Andra", "Andre"),
                                            ("Hackles", "Hackers")])
def test_d30_the_word_respell_skips_a_name_the_other_kind_has(authed, upstream, monkeypatch, show, film):
    """Review of #355: Movies' word respell ran though TV Shows had the exact show, and the page headlined it. Now
    ``browse`` asks the respell only when the other kind has no title named like what was typed; Movies' unrelated
    titles don't change that."""
    def route(kind: str, q: str, metas: list[dict]) -> None:
        upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search={q}.json"] = (
            lambda r: httpx.Response(200, json={"metas": metas}))
    route("series", show.lower(), [{"id": "tt0910001", "name": show}])
    route("movie", show.lower(), NOISE)
    catalog = authed.app.state.cs.entertainment
    asked: list[tuple[str, str]] = []

    async def respell(kind, query, titles, account=None, preferred=None):
        asked.append((kind, query))

    monkeypatch.setattr(catalog, "_respell", respell)
    assert [t["title"] for t in _search(authed, show.lower())["items"]] == [t["name"] for t in NOISE]
    assert asked == [], f"before: Movies respelled {show!r}"


def test_d30_a_typo_is_respelled_though_both_kinds_found_unrelated_titles(authed, upstream):
    """Round 3 (the desk's re-check of #355): "the ofice" finds ice titles in both kinds (CATALOG.md "Typo tolerance");
    round 2 took the films' ice for a reason not to respell, and The Office was gone."""
    def route(kind: str, q: str, metas: list[dict]) -> None:
        upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search={q}.json"] = (
            lambda r: httpx.Response(200, json={"metas": metas}))
    route("series", "the ofice", NOISE)
    route("movie", "the ofice", [{"id": "tt0920003", "name": "Ice Age"}])
    route("series", "the office", [{"id": "tt0900004", "name": "The Office", "releaseInfo": "2005"}])
    route("movie", "the office", [])
    page = _search(authed, "the ofice", kind="series")
    assert page["corrected"] == "the office", "before: no respell, ice only"
    assert page["items"][0]["title"] == "The Office"


def test_d30_guard_both_kinds_empty_the_word_respell_is_asked(authed, upstream, monkeypatch):
    """Guard (passes before too): nothing found in either kind, so the respell is asked, as on day 1."""
    for kind in ("movie", "series"):
        upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search=zqxjvwpk.json"] = (
            lambda r: httpx.Response(200, json={"metas": []}))
    catalog = authed.app.state.cs.entertainment
    asked: list[tuple[str, str]] = []

    async def respell(kind, query, titles, account=None, preferred=None):
        asked.append((kind, query))

    monkeypatch.setattr(catalog, "_respell", respell)
    assert _search(authed, "zqxjvwpk")["items"] == []
    assert asked == [("movie", "zqxjvwpk")]


def test_d30_the_nearest_name_ignores_the_other_kinds_unrelated_titles(authed, upstream):
    """Round 3: the twin check in ``_nearest_page`` counted any series as a reason to give up; only a title named like
    what was typed does."""
    _routes(upstream)
    upstream.routes["v3-cinemeta.strem.io/catalog/series/top/search=obscurty diaries.json"] = (
        lambda r: httpx.Response(200, json={"metas": NOISE}))
    assert _search(authed, "obscurity diaries")["items"]
    _ready(authed.app.state.cs)
    found = _search(authed, "obscurty diaries")
    assert found["corrected"] == "Obscurity Diaries", "before: the series' ice stopped it"


def test_a_typed_year_counts_as_named_like_as_match_reads_it() -> None:
    """The desk's re-check of round 3: "bluey 2018" beside TV Shows' exact Bluey (2018) is named like it, so Movies
    isn't respelled to "blue 2018"; match() already read the year. Fails before: named_like({"bluey"}, ...) was False."""
    from app.entertainment import named_like

    assert named_like({"bluey"}, "bluey 2018")
    assert named_like({"bluey"}, "Bluey")
    assert not named_like({"bluey"}, "blue 2018")
    assert not named_like({"2018"}, "bluey 2018")


def _slip_routes(upstream, typed, twin=()):
    for spelling, items in (("cast away", [{"id": "tt0162222", "name": "Cast Away"}]),
                            ("cast awy", typed), ("cast any", [{"id": "tt0162223", "name": "Cast Any"}])):
        for kind in ("movie", "series"):
            metas = items if kind == "movie" else twin if spelling == "cast awy" else []
            upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search={spelling}.json"] = (
                lambda r, rows=metas: httpx.Response(200, json={"metas": rows}))


def test_d47_the_whole_title_beats_a_popular_word_on_enter(authed, upstream):
    _slip_routes(upstream, [{"id": "tt0162224", "name": "Any Day Now"}])
    assert _search(authed, "cast away")["items"][0]["title"] == "Cast Away"
    page = _search(authed, "cast awy")
    assert page["corrected"] == "cast away"
    assert page["items"][0]["title"] == "Cast Away"


def test_d47_an_empty_suggestion_can_recall_only_this_members_title(authed, upstream):
    create(authed)
    a = member(authed)
    _slip_routes(upstream, [])
    assert _search(a, "cast away")["items"]
    page = _search(a, "cast awy", suggest="1")
    assert [t["title"] for t in page["items"]] == ["Cast Away"]
    assert page["items"][0]["match"] is None and page["corrected"] is None
    assert page["total"] == 1
    assert _search(authed, "cast awy", suggest="1")["items"] == []
    assert _search(authed, "cast awy")["corrected"] != "cast away"


@pytest.mark.parametrize("kind", ["movie", "series"])
def test_d47_a_real_title_in_either_group_still_blocks_respelling(authed, upstream, kind):
    exact = [{"id": "tt0162225", "name": "Cast Awy"}]
    _slip_routes(upstream, exact if kind == "movie" else NOISE, exact if kind == "series" else [])
    assert _search(authed, "cast away")["items"]
    assert not _search(authed, "cast awy")["corrected"]


def test_d47_recall_requires_one_visible_spelling_and_a_missing_internal_letter():
    own = titleindex.Own()
    own.learn([_title("tt0162222", "Cast Away"), _title("tt0162223", "Cast Away", "2010")])
    assert own.dropped_letter("cast awy", "movie").title == "Cast Away"
    assert own.dropped_letter("cast awy", "series") is None
    for query in ("cast awa", "cast wy", "lost awy", "cast away", "awy", "cast awx"):
        assert own.dropped_letter(query, "movie") is None
    own.learn([_title("tt0162224", "Cast Awry")])
    assert own.dropped_letter("cast awy", "movie") is None
    assert own.dropped_letter("cast awy", "movie", lambda key: key == "tt0162222").title == "Cast Away"
    assert own.dropped_letter("cast awy", "movie", lambda key: False) is None


def test_d47_the_suggestion_precedes_noise_without_replacing_a_real_match(authed, upstream):
    _slip_routes(upstream, NOISE)
    assert _search(authed, "cast away")["items"]
    page = _search(authed, "cast awy", suggest="1")
    assert [item["title"] for item in page["items"]] == ["Cast Away", *(m["name"] for m in NOISE)]
    assert page["corrected"] is None
    assert not _search(authed, "cast awy", suggest="1", skip="24")["items"]


def test_d47_an_above_level_result_cannot_supply_a_spelling(authed, upstream):
    from tests.test_ratings_find_owned import _kid
    from tests.test_ratings_routes import _rate

    _slip_routes(upstream, NOISE)
    kid = _kid(authed)
    _rate(authed.app.state.cs, "tt0162222", "R")
    assert not _search(kid, "cast away")["items"]
    assert not _search(kid, "cast awy", suggest="1")["items"]
    assert not _search(kid, "cast awy").get("corrected")


def test_d47_an_obsolete_spelling_cannot_label_unrelated_results(authed, upstream):
    _slip_routes(upstream, [])
    authed.get("/api/entertainment/suggest", params={"q": "cast"})
    state = authed.app.state.cs
    create(authed, "reader")
    reader = member(authed, "reader")
    titleindex.of(state).own("reader").learn([_title("tt0162222", "Cast Away")])
    for name in ("cast away", "Cast Away"):
        upstream.routes[f"v3-cinemeta.strem.io/catalog/movie/top/search={name}.json"] = (
            lambda r: httpx.Response(200, json={"metas": NOISE}))
    page = _search(reader, "cast awy")
    assert not page["items"] and not page["corrected"]
