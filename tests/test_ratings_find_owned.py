"""Day 36 age ratings meet day 34 "find what you own" (#473; docs/PARENTAL.md "What is enforced where"): a library file
the catalog has no id for has no rating, so a person with a level never sees it, and never learns it is there: not in
the Library, not in the search box, and not through whether a search is respelled or answered "did you mean".

A fake Cinemeta; nothing is downloaded. On a merge that takes #473's side, the kid gets the file in each place."""

from __future__ import annotations

from typing import Any

import httpx
from fastapi.testclient import TestClient

from app import titleindex
from tests.test_accounts import create, member
from tests.test_d34_find_owned import INTEL_SHOW, _cinemeta, _own
from tests.test_ratings_routes import _rate

KITES = {"id": "tt0000777", "kind": "movie", "title": "Kites", "year": "2010", "popularity": 5.0}


def _kid(authed: TestClient) -> TestClient:
    create(authed, "kid")
    assert authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"}).status_code == 204
    return member(authed, "kid")


def _names(answer: dict[str, Any]) -> set[str]:
    return {i.get("name") or i.get("title") for group in ("library", "movie", "series") for i in answer[group]}


def test_a_kid_never_sees_or_searches_an_unmatched_library_file(authed: TestClient, media_root: Any,
                                                                upstream: Any) -> None:
    _cinemeta(upstream)
    _own(authed, media_root, "Sintel.mkv")  # no year, no catalog hit: a film only its file names
    kid = _kid(authed)
    admin_items = authed.get("/api/library").json()["items"]  # the Library read teaches the index the unmatched film
    assert "Sintel" in [i["name"] for i in admin_items], "guard: the administrator's Library lists it"
    assert "Sintel" not in [i["name"] for i in kid.get("/api/library").json()["items"]]
    assert kid.get("/api/library", params={"q": "sintel"}).json()["items"] == []
    for typed in ("sint", "sintel"):
        assert "Sintel" not in _names(kid.get("/api/entertainment/suggest", params={"q": typed}).json()), typed
    assert "Sintel" in _names(authed.get("/api/entertainment/suggest", params={"q": "sint"}).json())


def test_whether_a_search_is_respelled_doesnt_tell_a_kid_the_file_is_there(authed: TestClient, media_root: Any,
                                                                            upstream: Any) -> None:
    """The administrator's search for an owned name is never respelled (#473); a kid's is answered as if the file
    weren't there ("Showing results for “Intel”", a show the kid may see), the same answer as for a missing name."""
    _cinemeta(upstream)
    _rate(authed.app.state.cs, INTEL_SHOW[0]["id"], "TV-Y7", "series")  # type: ignore[attr-defined]
    kid = _kid(authed)
    missing = kid.get("/api/entertainment/catalog", params={"kind": "series", "q": "Sintel"}).json()
    assert missing.get("corrected") == "Intel", "guard: a name the NAS doesn't hold is respelled"
    _own(authed, media_root, "Sintel.mkv")
    authed.get("/api/library")
    owned = kid.get("/api/entertainment/catalog", params={"kind": "series", "q": "Sintel"}).json()
    assert owned.get("corrected") == missing.get("corrected"), "the respell stopped: the kid learns a Sintel file is there"
    assert not authed.get("/api/entertainment/catalog", params={"kind": "series", "q": "Sintel"}).json().get("corrected")


def test_did_you_mean_doesnt_tell_a_kid_the_file_is_there(authed: TestClient, media_root: Any,
                                                          upstream: Any) -> None:
    """A search that finds nothing is answered for the nearest name ("Kites", which the kid may see), unless a library
    title matches what was typed. An unmatched file the kid can't see must not stand in for one."""
    for spelling in ("Kited", "kited"):
        for kind in ("movie", "series"):
            upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search={spelling}.json"] = (
                lambda r: httpx.Response(200, json={"metas": []}))
    for spelling in ("Kites", "kites"):
        upstream.routes[f"v3-cinemeta.strem.io/catalog/movie/top/search={spelling}.json"] = (
            lambda r: httpx.Response(200, json={"metas": [{"id": KITES["id"], "name": "Kites", "releaseInfo": "2010"}]}))
    upstream.routes[f"v3-cinemeta.strem.io/meta/movie/{KITES['id']}.json"] = (
        lambda r: httpx.Response(200, json={"meta": {"id": KITES["id"], "name": "Kites", "releaseInfo": "2010"}}))
    state = authed.app.state.cs  # type: ignore[attr-defined]
    authed.get("/api/entertainment/suggest", params={"q": "kit"})  # the app starts its index (on its loop)
    titleindex.of(state)._put(titleindex._fields(KITES))  # as a Browse page teaches it (learn needs a loop)
    _rate(state, KITES["id"], "G")
    kid = _kid(authed)
    missing = kid.get("/api/entertainment/catalog", params={"kind": "movie", "q": "Kited"}).json()
    assert missing.get("corrected") == "Kites", f"guard: the nearest name answers a missing one: {missing}"
    _own(authed, media_root, "Kited.mkv")
    authed.get("/api/library")
    owned = kid.get("/api/entertainment/catalog", params={"kind": "movie", "q": "Kited"}).json()
    assert owned.get("corrected") == "Kites", "no 'did you mean': the kid learns a Kited file is there"
    assert [i["title"] for i in owned["items"]] == ["Kites"]


def test_hidden_owned_file_does_not_suppress_typo_fallback_for_allowed_owned_title(authed: TestClient, media_root: Any,
                                                                                   upstream: Any) -> None:
    """An unmatched (or above-level) owned file matching what was typed must not suppress typo fallback for an owned
    allowed title: otherwise both /suggest and _nearest_page flip when the hidden file is present (1-bit leak)."""
    for spelling in ("Kited", "kited"):
        for kind in ("movie", "series"):
            upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search={spelling}.json"] = (
                lambda r: httpx.Response(200, json={"metas": []}))
    for spelling in ("Kites", "kites"):
        upstream.routes[f"v3-cinemeta.strem.io/catalog/movie/top/search={spelling}.json"] = (
            lambda r: httpx.Response(200, json={"metas": [{"id": KITES["id"], "name": "Kites", "releaseInfo": "2010"}]}))
    upstream.routes[f"v3-cinemeta.strem.io/meta/movie/{KITES['id']}.json"] = (
        lambda r: httpx.Response(200, json={"meta": {"id": KITES["id"], "name": "Kites", "releaseInfo": "2010"}}))
    state = authed.app.state.cs  # type: ignore[attr-defined]
    _own(authed, media_root, "Kites.2010.mkv")
    authed.get("/api/library")
    _rate(state, KITES["id"], "G")
    kid = _kid(authed)
    before_suggest = kid.get("/api/entertainment/suggest", params={"q": "Kited"}).json()
    assert "Kites" in _names(before_suggest), f"guard: typo fallback finds owned G-rated Kites: {before_suggest}"
    before_catalog = kid.get("/api/entertainment/catalog", params={"kind": "movie", "q": "Kited"}).json()
    assert not before_catalog.get("corrected"), f"guard: owned Kites suppresses 'did you mean': {before_catalog}"

    _own(authed, media_root, "Kited.mkv")
    authed.get("/api/library")
    after_suggest = kid.get("/api/entertainment/suggest", params={"q": "Kited"}).json()
    assert "Kites" in _names(after_suggest), f"hidden Kited.mkv suppressed typo fallback for Kites: {after_suggest}"
    assert "Kited" not in _names(after_suggest)
    after_catalog = kid.get("/api/entertainment/catalog", params={"kind": "movie", "q": "Kited"}).json()
    assert after_catalog.get("corrected") == before_catalog.get("corrected"), (
        f"_nearest_page flipped when hidden Kited.mkv was added: {after_catalog}")


def test_hidden_matches_do_not_crowd_out_allowed_suggestions(authed: TestClient) -> None:
    """Six hidden titles with higher popularity must not fill per_group=6 and crowd out a 7th allowed title."""
    state = authed.app.state.cs  # type: ignore[attr-defined]
    authed.get("/api/entertainment/suggest", params={"q": "gal"})  # start index on app loop
    idx = titleindex.of(state)
    hidden = [
        {"id": f"tt000900{i}", "kind": "movie", "title": f"Galaxy {i}", "year": "2020", "popularity": 100.0 - i}
        for i in range(6)
    ]
    allowed = {"id": "tt0009099", "kind": "movie", "title": "Galaxy Kids", "year": "2020", "popularity": 1.0}
    for row in (*hidden, allowed):
        idx._put(titleindex._fields(row))
    idx.library([*hidden, allowed])
    for row in hidden:
        _rate(state, row["id"], "R")
    _rate(state, allowed["id"], "G")
    kid = _kid(authed)
    ans = kid.get("/api/entertainment/suggest", params={"q": "Galaxy"}).json()
    assert [i["title"] for i in ans["movie"]] == ["Galaxy Kids"], f"hidden titles crowded out movie group: {ans}"
    assert [i["name"] for i in ans["library"]] == ["Galaxy Kids"], f"hidden titles crowded out library group: {ans}"
