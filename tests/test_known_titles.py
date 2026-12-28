"""Bugfinder #108 (docs/KNOWN-TITLES.md): a well-known film Cinemeta's search leaves out is found by its exact name.

Cinemeta's own search never returns "A Trip to the Moon" (1902) or "Big Buck Bunny", though its meta-by-id has both,
so even the exact title steered a blind tester to the wrong film. The bundled app/known_titles.json names them; a
search for one of those names (or another name it goes by, or the name and its year) shows it as the exact match,
from memory: no other request, no wait, and nothing typed leaves the server that didn't before."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import entertainment
from app.entertainment import known_named, known_titles
from tests.test_ratings_routes import kid  # noqa: F401 - the child account fixture

CINEMETA = "v3-cinemeta.strem.io"
CATALOG = "/api/entertainment/catalog"
MOON, BUNNY = "tt0000417", "tt1254207"
ROWS = [
    [MOON, "A Trip to the Moon", "1902", "https://images.metahub.space/poster/small/tt0000417/img",
     ["Le Voyage dans la Lune"]],
    [BUNNY, "Big Buck Bunny", "2008", None, []],
    ["tt0022100", "M", "1931", None, []],
    ["tt0495241", "Saw", "2003", None, []],  # the short; Cinemeta's search has the 2004 feature of that name
]
# What Cinemeta's search answers for "a trip to the moon" (its order): films near the name, never the 1902 one.
NEAR = [{"id": "tt0099901", "imdb_id": "tt0099901", "name": "Trip to the Moon and Back", "releaseInfo": "2019"},
        {"id": "tt0099902", "imdb_id": "tt0099902", "name": "Moon", "releaseInfo": "2009"}]
# Cinemeta's real answers (recorded 2026-12-24, trimmed to id, name, year): "A Trip to the Moon" finds three films of
# that very name (2017, 2021, 2021) and not the 1902 one; "saw" finds Saw (2004) first; nothing is named "M".
LIVE = json.loads(Path(__file__).with_name("known_titles_live.json").read_text(encoding="utf-8"))["answers"]
SAW = "tt0387564"


def _live(kind: str, typed: str) -> list[dict[str, Any]]:
    return [{"id": i, "imdb_id": i, "name": name, "releaseInfo": year} for i, name, year in LIVE[f"{kind}/{typed}"]]


@pytest.fixture(autouse=True)
def bundled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "known_titles.json"
    path.write_text(json.dumps({"version": 1, "titles": ROWS}), encoding="utf-8")
    monkeypatch.setattr(entertainment, "KNOWN_TITLES", path)
    known_titles.cache_clear()
    yield path
    known_titles.cache_clear()


def _answer(upstream: Any, typed: str, metas: list[dict[str, Any]], kind: str = "movie") -> None:
    upstream.routes[f"{CINEMETA}/catalog/{kind}/top/search={typed}.json"] = (
        lambda r: httpx.Response(200, json={"metas": metas}))


def _searched(upstream: Any) -> list[str]:
    # Sorted: the film and namesake searches run side by side, so either may be sent first.
    return sorted(r.url.path.split("/catalog/")[1] for r in upstream.requests if "/top/search=" in r.url.path)


def _search(client: TestClient, q: str, kind: str = "movie") -> dict[str, Any]:
    answer = client.get(CATALOG, params={"kind": kind, "q": q})
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def test_the_exact_title_finds_a_film_search_leaves_out(authed: TestClient, upstream: Any) -> None:
    _answer(upstream, "A Trip to the Moon", NEAR)
    page = _search(authed, "A Trip to the Moon")
    first = page["items"][0]
    assert (first["id"], first["match"]) == (MOON, "exact"), "before: the 2019 film first, the 1902 one nowhere"
    assert first["title"] == "A Trip to the Moon" and first["year"] == "1902"
    assert [t["id"] for t in page["items"]][1:] == ["tt0099901", "tt0099902"]  # Cinemeta's own answer kept
    assert page["corrected"] is None
    assert _searched(upstream) == [f"{k}/top/search=A Trip to the Moon.json" for k in ("movie", "series")]  # the searches sent today (films and namesakes)
    assert not [r for r in upstream.requests if MOON in str(r.url)]  # nothing fetched for it until it's opened


def test_case_accents_punctuation_and_a_leading_article_dont_matter(authed: TestClient, upstream: Any) -> None:
    for typed in ("big buck bunny", "BIG BUCK BUNNY!", "the big buck bunny"):
        _answer(upstream, typed, [])
        assert _search(authed, typed)["items"][0]["id"] == BUNNY, typed


def test_another_name_finds_it_and_is_never_respelled(authed: TestClient, upstream: Any) -> None:
    _answer(upstream, "le voyage dans la lune", [])  # an answer with nothing named so would be retried respelled
    page = _search(authed, "le voyage dans la lune")
    assert [t["id"] for t in page["items"]] == [MOON] and page["corrected"] is None
    assert _searched(upstream) == [f"{k}/top/search=le voyage dans la lune.json" for k in ("movie", "series")]


def test_the_name_and_its_year_find_it_and_another_year_does_not(authed: TestClient, upstream: Any) -> None:
    _answer(upstream, "a trip to the moon 1902", [])
    assert _search(authed, "a trip to the moon 1902")["items"][0]["id"] == MOON
    assert [r["id"] for r in known_named("A Trip to the Moon (1902)")] == [MOON]
    assert known_named("a trip to the moon 1950") == []


def test_only_the_exact_name_and_only_films(authed: TestClient, upstream: Any) -> None:
    assert known_named("a trip to the") == [] and known_named("moon") == []  # no prefix or word matches
    assert len(known_named("m")) == 1 and known_named("mm") == []
    _answer(upstream, "big buck bunny", [], "series")
    assert _search(authed, "big buck bunny", "series")["items"] == []


def test_cinemetas_own_copy_wins_when_it_has_one(authed: TestClient, upstream: Any) -> None:
    own = {"id": BUNNY, "imdb_id": BUNNY, "name": "Big Buck Bunny", "releaseInfo": "2008",
           "poster": "https://images.metahub.space/poster/small/tt1254207/own"}
    _answer(upstream, "big buck bunny", [own])
    items = _search(authed, "big buck bunny")["items"]
    assert [t["id"] for t in items] == [BUNNY] and items[0]["poster"].endswith("/own")


def _answer_live(upstream: Any, typed: str) -> None:
    for kind in ("movie", "series"):  # the film search and its namesakes, as Cinemeta answered them
        _answer(upstream, typed, _live(kind, typed), kind)


def _looked_up(upstream: Any) -> list[str]:
    return sorted(r.url.path.rsplit("/", 1)[1].removesuffix(".json") for r in upstream.requests if "/meta/" in r.url.path)


@pytest.fixture
def shipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(entertainment, "KNOWN_TITLES", Path(entertainment.__file__).with_name("known_titles.json"))
    known_titles.cache_clear()


@pytest.mark.usefixtures("shipped")
def test_live_a_trip_to_the_moon_shows_the_1902_film_after_its_three_namesakes(authed: TestClient,
                                                                               upstream: Any) -> None:
    # The lead's #919 check: the namesake rule of the first head ("a film the search found by that name keeps the
    # bundled one out") hid the 1902 film behind these three, the very failure the tester hit.
    _answer_live(upstream, "A Trip to the Moon")
    page = _search(authed, "A Trip to the Moon")
    own = [t[0] for t in LIVE["movie/A Trip to the Moon"]]
    assert [t["id"] for t in page["items"]] == [*own, MOON]  # Cinemeta's own first; before: MOON missing
    moon = page["items"][-1]
    assert (moon["title"], moon["year"], moon["match"]) == ("A Trip to the Moon", "1902", "exact")
    assert _looked_up(upstream) == sorted(own)  # the three namesakes' lookups, as without the bundle; none for MOON
    assert moon["disambiguator"] is None  # the card shows its year (app.js titleCard: no label, then the year)
    assert page["corrected"] is None


def _meta(upstream: Any, identity: str, name: str, year: str, **full: Any) -> None:
    meta = {"id": identity, "imdb_id": identity, "type": "movie", "name": name, "releaseInfo": year, **full}
    upstream.routes[f"{CINEMETA}/meta/movie/{identity}.json"] = lambda r: httpx.Response(200, json={"meta": meta})


@pytest.mark.usefixtures("shipped")
def test_a_namesake_whose_lookup_is_a_stub_moves_behind_the_bundled_film(authed: TestClient,
                                                                         upstream: Any) -> None:
    # Review of #919 (M2): stubs (no description, genres or rating) move behind every real title, as they always
    # have, and the bundled 1902 film is a real one; the other two namesakes stay ahead of it.
    _answer_live(upstream, "A Trip to the Moon")
    first, second, stubbed = (t[0] for t in LIVE["movie/A Trip to the Moon"])
    _meta(upstream, first, "A Trip to the Moon", "2017", description="A short.", genres=["Short"])
    _meta(upstream, second, "A Trip to the Moon", "2021", description="Another short.", genres=["Short"])
    _meta(upstream, stubbed, "A Trip to the Moon", "2021")
    items = _search(authed, "A Trip to the Moon")["items"]
    assert [t["id"] for t in items] == [first, second, MOON, stubbed]
    assert _looked_up(upstream) == sorted([first, second, stubbed])  # MOON still costs no lookup


def _saw_with_the_bundled_short(upstream: Any) -> None:
    # Review of #919 (M1): the library's and the player's name resolvers search without the tell-apart lookups and
    # want the one film of a name. With the bundled 2003 short beside Saw (2004) they found two and answered neither
    # (the library stored an hour-long miss). Only the search page adds a namesake of another year.
    _answer(upstream, "Saw", _live("movie", "saw"))
    _meta(upstream, SAW, "Saw", "2004", description="A thriller.", genres=["Horror"])


def test_a_yearless_file_name_still_finds_its_one_film_in_the_library(authed: TestClient, upstream: Any) -> None:
    from app.routers.library import resolve_title

    _saw_with_the_bundled_short(upstream)
    cs = authed.app.state.cs  # type: ignore[attr-defined]
    found = authed.portal.call(resolve_title, cs, "movie", "Saw", "", [])  # type: ignore[union-attr]
    assert found is not None and found.id == SAW  # before: None
    assert cs.db.get_setting("library:lookup:movie:saw:") == SAW  # before: "miss:…"
    assert "tt0495241" in {t["id"] for t in _search(authed, "Saw")["items"]}  # the search page still has the short


def test_a_yearless_file_name_still_finds_its_one_film_in_the_player(authed: TestClient, upstream: Any) -> None:
    from app.display import _by_name

    _saw_with_the_bundled_short(upstream)
    cs = authed.app.state.cs  # type: ignore[attr-defined]
    found = authed.portal.call(_by_name, cs, "movie", "Saw", "", [])  # type: ignore[union-attr]
    assert found is not None and found.id == SAW  # before: None


def test_live_saw_keeps_the_2004_film_first_and_the_bundled_2003_one_joins(
        bundled: Path, authed: TestClient, upstream: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # The shipped list has the 2003 short "Saw": it joins after Saw (2004), with its year, and neither costs a
    # tell-apart lookup (the bundled data has the year). The first head kept it out; without the guard in
    # _disambiguate both would be looked up, a wait "saw" never had.
    _answer_live(upstream, "saw")
    bundled.write_text(json.dumps({"titles": []}), encoding="utf-8")
    known_titles.cache_clear()
    without = [t["id"] for t in _search(authed, "saw")["items"]]  # today's page: Cinemeta's answer, ranked
    assert without[0] == SAW and set(without) == {t[0] for t in LIVE["movie/saw"]}
    monkeypatch.setattr(entertainment, "KNOWN_TITLES", Path(entertainment.__file__).with_name("known_titles.json"))
    known_titles.cache_clear()
    items = _search(authed, "saw")["items"]
    assert [t["id"] for t in items] == [SAW, "tt0495241", *without[1:]]  # exact names first, Cinemeta's own ahead
    assert _looked_up(upstream) == []
    assert (items[1]["title"], items[1]["year"], items[1]["disambiguator"]) == ("Saw", "2003", None)


@pytest.mark.usefixtures("shipped")
def test_live_m_shows_the_1931_film_first(authed: TestClient, upstream: Any) -> None:
    _answer_live(upstream, "m")
    page = _search(authed, "m")
    first = page["items"][0]
    assert (first["id"], first["year"], first["match"]) == ("tt0022100", "1931", "exact")  # nothing else named "M"
    assert {t["id"] for t in page["items"][1:]} == {t[0] for t in LIVE["movie/m"]}  # Cinemeta's own all kept
    assert page["corrected"] is None
    assert _looked_up(upstream) == []


def test_the_same_film_under_another_id_stays_out(authed: TestClient, upstream: Any) -> None:
    # Same name and year: Cinemeta's own copy of it, whatever id it carries; only another year is a namesake.
    _answer(upstream, "m", [{"id": "tt0099904", "imdb_id": "tt0099904", "name": "M", "releaseInfo": "1931"}])
    assert [t["id"] for t in _search(authed, "m")["items"]] == ["tt0099904"]
    _answer(upstream, "M", [{"id": "tt0099905", "imdb_id": "tt0099905", "name": "M", "releaseInfo": "1951"}])
    assert [t["id"] for t in _search(authed, "M")["items"]] == ["tt0099905", "tt0022100"]  # a separate search


def test_a_child_never_sees_a_bundled_film_without_a_rating(authed: TestClient, kid: TestClient,  # noqa: F811
                                                           upstream: Any) -> None:
    _answer(upstream, "a trip to the moon", [])
    assert _search(kid, "a trip to the moon")["items"] == []  # unrated: hidden, as every title is for the level
    assert _search(authed, "a trip to the moon")["items"][0]["id"] == MOON


def test_a_broken_list_finds_nothing_and_search_still_works(bundled: Path, authed: TestClient,
                                                            upstream: Any) -> None:
    bundled.write_text("{not json", encoding="utf-8")
    known_titles.cache_clear()
    _answer(upstream, "A Trip to the Moon", NEAR)
    assert [t["id"] for t in _search(authed, "A Trip to the Moon")["items"]] == ["tt0099901", "tt0099902"]
    bundled.write_text(json.dumps({"titles": [["tt0000417"], "x", [1, 2, 3, 4, 5]]}), encoding="utf-8")
    known_titles.cache_clear()
    assert known_titles() == {}  # malformed rows are skipped, not raised


def test_the_shipped_list_names_the_films_the_tester_looked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    shipped = Path(entertainment.__file__).with_name("known_titles.json")
    monkeypatch.setattr(entertainment, "KNOWN_TITLES", shipped)
    known_titles.cache_clear()
    rows = json.loads(shipped.read_text(encoding="utf-8"))["titles"]
    assert len({row[0] for row in rows}) == len(rows)  # one row a film
    assert all(len(row) == 5 and str(row[0]).startswith("tt") and row[1] for row in rows)
    assert [r["id"] for r in known_named("A Trip to the Moon")] == [MOON]
    assert [r["id"] for r in known_named("Big Buck Bunny")] == [BUNNY]
    assert shipped.stat().st_size < 1_000_000  # read once into memory: kept small
