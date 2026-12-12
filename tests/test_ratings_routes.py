"""Day 36 review M3/M4 and the lows (docs/PARENTAL.md): every list that names a title follows a person's ratings
level, every route that starts something for a title refuses one above it, and what runs in the background for a
person (follows, Smart Auto-get, ready-ahead) is paused for their shows above it.

End to end through the routes a phone, a TV and the web app call. ``app.ratings`` is imported only inside the
fixtures, so on a tree without age ratings each test fails on what a child is shown or allowed, not on an import.
"""

from __future__ import annotations

import asyncio
import importlib
import time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.entertainment import MOVIES, SERIES, Title
from app.releases import normalize
from tests.conftest import FakeQbit
from tests.test_accounts import create, member
from tests.test_d24_suggest import _ready
from tests.test_entertainment import seed

KIDS_FILM, ADULT_FILM = MOVIES[0], MOVIES[2]
KIDS_SHOW, ADULT_SHOW = SERIES[0], SERIES[1]
SITA = "a" * 40
RANGE = {"Range": "bytes=0-9"}


def _rate(state: Any, identity: str, cert: str, kind: str = "movie") -> None:
    try:
        ratings = importlib.import_module("app.ratings")
    except ImportError:  # a tree without age ratings: nothing is rated, and the assertions say what a child sees
        return
    if kind == "series":
        details = {"content_ratings": {"results": [{"iso_3166_1": "US", "rating": cert, "descriptors": []}]}}
    else:
        details = {"release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [
            {"certification": cert, "descriptors": [], "type": 3}]}]}}
    ratings.of(state).take(kind, identity, details)


@pytest.fixture
def kid(authed: TestClient, upstream: Any) -> TestClient:
    """A child with the "Kids" level, beside the administrator (``authed``); a kids' film and show and an adult
    film and show rated."""
    seed(upstream)
    state = authed.app.state.cs  # type: ignore[attr-defined]
    _rate(state, KIDS_FILM, "G")
    _rate(state, ADULT_FILM, "R")
    _rate(state, KIDS_SHOW, "TV-Y7", "series")
    _rate(state, ADULT_SHOW, "TV-MA", "series")
    create(authed, "kid")
    authed.patch("/api/admin/accounts/kid", json={"ratings": "kids"})
    return member(authed, "kid")


@pytest.fixture
def named(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The title every library file is matched to (``display.describe``, as the player names it): set per test."""
    from app import display
    from app.routers import media

    found: dict[str, Any] = {"title_id": ADULT_FILM}
    monkeypatch.setattr(media, "_level_titles", {}, raising=False)  # round 3's per-file cache: each test's own match
    monkeypatch.setattr(media, "LEVEL_TITLE_SECONDS", 0.0, raising=False)  # a test changes the match between asks

    async def describe(state: Any, row: Any, cached: Any = None) -> dict[str, Any]:
        return dict(found)

    monkeypatch.setattr(display, "describe", describe)
    return found


def _files(client: TestClient) -> dict[str, int]:
    client.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    answer = client.get("/api/media", params={"page_size": 50})
    assert answer.status_code == 200, answer.text
    return {item["kind"]: item["id"] for item in answer.json()["items"]}


# --- M3: the lists ---------------------------------------------------------------------------------------------
def test_the_file_catalog_hides_a_file_above_the_level_and_music_and_counts_after(
        authed: TestClient, kid: TestClient, named: dict[str, Any]) -> None:
    every = _files(authed)
    assert set(every) == {"video", "audio"}
    answer = kid.get("/api/media", params={"page_size": 50}).json()
    assert answer["items"] == [] and answer["total"] == 0, "before: the R film's file and its path were listed"
    named["title_id"] = KIDS_FILM
    answer = kid.get("/api/media", params={"page_size": 50}).json()
    assert [i["id"] for i in answer["items"]] == [every["video"]] and answer["total"] == 1  # music: unrated, hidden
    named["title_id"] = None  # a file no title matches: unrated, hidden
    assert kid.get("/api/media").json()["items"] == []
    assert len(authed.get("/api/media").json()["items"]) == 2  # no level: everything


def test_music_is_refused_as_it_is_hidden(authed: TestClient, kid: TestClient, named: dict[str, Any]) -> None:
    track = _files(authed)["audio"]
    assert kid.get(f"/api/media/{track}/stream", headers=RANGE).status_code == 403, "before: hidden yet playable"
    assert authed.get(f"/api/media/{track}/stream", headers=RANGE).status_code in (200, 206)


def test_downloads_hide_a_finished_download_above_the_level(authed: TestClient, kid: TestClient, fake_qbit: FakeQbit,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import torrents

    fake_qbit.torrents[SITA] = {"hash": SITA, "name": "Sita.Sings.the.Blues.2008.1080p.WEB-DL.x264-GRP",
                                "state": "stalledUP", "progress": 1.0, "size": 10240,
                                "added_on": int(time.time()) - 60, "completion_on": 1,
                                "content_path": "/downloads/Films/Sita Sings the Blues"}
    catalog: dict[str, list[Title]] = {}
    monkeypatch.setattr(torrents, "catalog_names", lambda state, account=None: catalog)

    def titled(identity: str) -> None:
        catalog.clear()
        catalog[normalize("Sita Sings the Blues")] = [Title(id=identity, kind="movie", title="Sita Sings the Blues",
                                                            year="2008")]
        torrents.invalidate_downloads_view()

    titled(ADULT_FILM)
    assert [t["title"] for t in authed.get("/api/torrents").json()["torrents"]] == ["Sita Sings the Blues (2008)"]
    rows = kid.get("/api/torrents").json()["torrents"]
    assert rows == [], "before: an R film's finished download was listed with its title and media id"
    titled(KIDS_FILM)
    assert [t["title"] for t in kid.get("/api/torrents").json()["torrents"]] == ["Sita Sings the Blues (2008)"]
    catalog.clear()  # a name the catalog can't match: unrated, hidden (it isn't the child's own download)
    assert kid.get("/api/torrents").json()["torrents"] == []


def _follow(client: TestClient, username: str, *shows: str) -> None:
    with client.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        for show in shows:
            conn.execute("INSERT INTO user_follows(username, title_id, title, quality, created_at) VALUES(?,?,?,?,?)",
                         (username, show, f"Show {show}", "1080", time.time()))


def test_followed_shows_and_new_episodes_follow_the_level(authed: TestClient, kid: TestClient,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    from app.follow import FollowService

    _follow(authed, "kid", ADULT_SHOW, KIDS_SHOW)  # followed before the level was set
    assert [f["title_id"] for f in kid.get("/api/follows").json()] == [KIDS_SHOW], "before: the TV-MA show was listed"
    assert kid.get(f"/api/follows/{ADULT_SHOW}").status_code == 403
    assert kid.get(f"/api/follows/{KIDS_SHOW}").json()["following"] is True

    async def arrived(self: Any, username: str, title_id: str | None = None, **_: Any) -> list[dict[str, Any]]:
        return [{"title_id": ADULT_SHOW, "title": "Grown-up show"}, {"title_id": KIDS_SHOW, "title": "Kids show"}]

    monkeypatch.setattr(FollowService, "new_episodes", arrived)
    monkeypatch.setattr(FollowService, "new_shows", lambda self, username: arrived(self, username))
    for params in ({}, {"group": "show"}):  # Home's "New episodes" asks ?group=show
        assert [e["title_id"] for e in kid.get("/api/follows/new", params=params).json()] == [KIDS_SHOW], params


def test_get_missing_is_refused_above_the_level(authed: TestClient, kid: TestClient) -> None:
    _follow(authed, "kid", ADULT_SHOW, KIDS_SHOW)
    refused = kid.post(f"/api/follows/{ADULT_SHOW}/missing")
    assert refused.status_code == 403, "before: the back-catalog of a TV-MA show was fetched"
    assert "Ask a grown-up" in refused.json()["detail"]
    assert kid.post(f"/api/follows/{KIDS_SHOW}/missing").status_code == 200


def test_a_did_you_mean_never_names_a_hidden_title(authed: TestClient, kid: TestClient, upstream: Any) -> None:
    def found(name: str, metas: list[dict[str, Any]]) -> None:
        for kind in ("movie", "series"):
            upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search={name}.json"] = (
                lambda r, kind=kind: httpx.Response(200, json={"metas": metas if kind == "movie" else []}))
    diaries = [{"id": "tt9999901", "name": "Obscurity Diaries"}]  # no rating known: hidden for the child
    found("obscurity diaries", diaries)
    found("Obscurity Diaries", diaries)
    found("obscurty diaries", [])

    def search(client: TestClient, q: str) -> dict[str, Any]:
        answer = client.get("/api/entertainment/catalog", params={"kind": "movie", "q": q})
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    assert search(kid, "obscurity diaries")["items"] == []
    _ready(authed.app.state.cs)  # type: ignore[attr-defined]
    typo = search(kid, "obscurty diaries")
    assert typo["items"] == [] and not typo.get("corrected"), "before: “Showing results for Obscurity Diaries”"
    assert search(authed, "obscurity diaries")["items"]


# --- the routes that start something --------------------------------------------------------------------------
def test_every_way_to_start_a_file_above_the_level_is_refused(authed: TestClient, kid: TestClient,
                                                             named: dict[str, Any]) -> None:
    video = _files(authed)["video"]
    for path in (f"/api/media/{video}/hls", f"/api/media/{video}/playback-info", f"/api/media/{video}/stream"):
        refused = kid.get(path, headers=RANGE)
        assert refused.status_code == 403, (path, refused.status_code)
        assert refused.json()["detail"].endswith("Ask a grown-up to change your ratings in Settings."), path
    named["title_id"] = KIDS_FILM
    assert kid.get(f"/api/media/{video}/playback-info").status_code == 200


def test_a_copy_not_offered_for_an_allowed_title_is_neither_added_nor_warmed(kid: TestClient) -> None:
    made_up = {"provider": "yts", "torrent_url": "https://example.test/grown-up.torrent", "title": "Grown-up film",
               "attest_rights": True}
    refused = kid.post("/api/torrents/from-result", json=made_up)
    assert refused.status_code == 403, refused.text
    assert kid.post("/api/torrents/warm", json={"provider": "yts", "torrent_url": made_up["torrent_url"]}
                    ).status_code == 403


# --- M4: what runs in the background for a person ---------------------------------------------------------------
def test_follows_of_a_show_above_the_level_are_paused_in_the_background(authed: TestClient, kid: TestClient,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    from app.follow import FollowService, service

    _follow(authed, "kid", ADULT_SHOW, KIDS_SHOW)
    asked: list[str] = []

    async def context(self: Any, title_id: str, follows: list[dict[str, Any]]) -> None:
        asked.append(title_id)

    async def nothing(self: Any, torrents: Any) -> None:
        return None

    state = authed.app.state.cs  # type: ignore[attr-defined]

    async def no_torrents() -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(FollowService, "_context", context)
    monkeypatch.setattr(FollowService, "_tend", nothing)
    monkeypatch.setattr(state.qbit, "torrents", no_torrents)
    asyncio.run(service(state).run_once())
    assert asked == [KIDS_SHOW], "before: the TV-MA show was still searched for the child"
    authed.patch("/api/admin/accounts/kid", json={"ratings": "all"})  # raised: resumed, nothing to undo
    asked.clear()
    asyncio.run(service(state).run_once())
    assert sorted(asked) == sorted([ADULT_SHOW, KIDS_SHOW])


def test_smart_auto_get_and_ready_ahead_skip_a_show_above_the_level(authed: TestClient, kid: TestClient) -> None:
    from app import readyahead, smartget

    state = authed.app.state.cs  # type: ignore[attr-defined]
    smart = smartget.service(state)
    smart.set_config(True, 4)
    for show in (ADULT_SHOW, KIDS_SHOW):
        smart.choose("kid", show, True)
    assert smart.effective("kid", ADULT_SHOW) is False, "before: Smart Auto-get kept fetching the TV-MA show"
    assert smart.effective("kid", KIDS_SHOW) is True
    ahead = readyahead.service(state)
    ahead.set_enabled("kid", True)
    grown, young = (Title(id=ADULT_SHOW, kind="series", title="Grown-up show"),
                    Title(id=KIDS_SHOW, kind="series", title="Kids show"))
    assert ahead._still_wanted("kid", grown) is False, "before: ready-ahead opened the TV-MA show's next episode"
    assert ahead._still_wanted("kid", young) is True
