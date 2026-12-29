""""Wrong title?" (app/titlepick.py, docs/EPISODES.md): an administrator says which film or show a file really is.

What must hold: a child never sees a corrected title above their level, not even in an answer that was being made
while it was corrected; new episodes take their show's title; a rescan or a move keeps it; undo takes it back; and
no file is renamed, no place moves and no two files become copies of each other."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import caretaker, display, health, subfinder, subsync, titlepick
from app.entertainment import Title
from app.indexer import MediaIndexer
from app.releases import normalize
from app.routers import library as library_routes
from app.routers import media as media_routes
from app.routers.library import file_identity
from app.watch import local_matches, row_match, target_for
from tests.conftest import FakeQbit
from tests.test_accounts import create, member
from tests.test_d28_subtitles import FakeProvider, _no_ffprobe
from tests.test_entertainment import metadata
from tests.test_ratings_routes import (
    ADULT_FILM,
    ADULT_SHOW,
    KIDS_FILM,
    KIDS_SHOW,
    RANGE,
    SITA,
    kid,  # noqa: F401 (a fixture)
)

UNRATED_FILM = "tt9900001"
NAMES = {KIDS_FILM: "Paper Boats", ADULT_FILM: "Cold Harbor", UNRATED_FILM: "Nobody Rated This",
         KIDS_SHOW: "Puddle Street", ADULT_SHOW: "Night Desk"}


@pytest.fixture(autouse=True)
def fresh_titles() -> Iterator[None]:
    titlepick._state = titlepick._State(generation=titlepick.generation() + 1)
    yield
    titlepick._state = titlepick._State(generation=titlepick.generation() + 1)


@pytest.fixture
def admin(authed: TestClient, kid: TestClient, upstream: Any) -> TestClient:  # noqa: F811
    for identity, name in NAMES.items():
        kind = "series" if identity in (KIDS_SHOW, ADULT_SHOW) else "movie"
        meta = metadata(identity, name, kind)
        if kind == "series":
            meta["meta"]["videos"] = [{"season": 1, "episode": n, "title": f"Part {n}", "released": "2024-01-01"}
                                      for n in range(1, 5)]
        upstream.routes[f"v3-cinemeta.strem.io/meta/{kind}/{identity}.json"] = (
            lambda request, meta=meta: httpx.Response(200, json=meta))
    return authed


def add(client: TestClient, media_root: Path, *paths: str) -> list[int]:
    """New video files, each a little bigger than the last, scanned in; their ids."""
    for path in paths:
        (media_root / path).parent.mkdir(parents=True, exist_ok=True)
        (media_root / path).write_bytes(path.encode() * 2000)
    scan(client)
    return [file_id(client, path) for path in paths]


def scan(client: TestClient) -> None:
    client.app.state.cs.indexer.scan()  # type: ignore[attr-defined]


def rows(client: TestClient) -> list[dict[str, Any]]:
    with client.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        return [dict(row) for row in conn.execute("SELECT * FROM media WHERE kind='video' ORDER BY rel_path")]


def file_id(client: TestClient, path: str) -> int:
    return next(int(row["id"]) for row in rows(client) if row["rel_path"] == path)


def read_as(client: TestClient, path: str) -> tuple[str, str, str]:
    return file_identity(next(row for row in rows(client) if row["rel_path"] == path))


def pick(client: TestClient, ids: list[int], kind: str = "", identity: str = "") -> dict[str, Any]:
    answer = client.put("/api/title-pick", json={"ids": ids} | ({"kind": kind, "id": identity} if identity else {}))
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def undo(client: TestClient, ids: list[int]) -> dict[str, Any]:
    answer = client.post("/api/title-pick/undo", json={"ids": ids})
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def library(client: TestClient) -> dict[str, Any]:
    """What the Library page lists: name -> the title's id (None = a file no title matches)."""
    answer = client.get("/api/library", params={"page_size": 48})
    assert answer.status_code == 200, answer.text
    return {item["name"]: (item.get("title") or {}).get("id") for item in answer.json()["items"]}


def continuing(client: TestClient) -> list[str]:
    """The names on Continue watching's cards."""
    return [(card.get("display") or {}).get("title", card["media"]["title"])
            for card in client.get("/api/playback").json()]


# --- who may, and what the page is told ------------------------------------------------------------------------
def test_only_an_administrator_reads_or_changes_a_title(admin: TestClient, media_root: Path) -> None:
    [one] = add(admin, media_root, "Films/Quiet.River.2010.1080p.mkv")
    create(admin, "grown")
    grown = member(admin, "grown")
    assert grown.get("/api/title-pick", params={"ids": one}).status_code == 403
    assert grown.put("/api/title-pick", json={"ids": [one], "kind": "movie", "id": KIDS_FILM}).status_code == 403
    assert grown.post("/api/title-pick/undo", json={"ids": [one]}).status_code == 403
    token = admin.headers.pop("X-CSRF-Token")
    assert admin.put("/api/title-pick", json={"ids": [one], "kind": "movie", "id": KIDS_FILM}).status_code == 403
    admin.headers["X-CSRF-Token"] = token
    assert read_as(admin, "Films/Quiet.River.2010.1080p.mkv") == ("movie", "Quiet River", "2010")


def test_a_choice_that_makes_no_sense_changes_nothing_and_says_why(admin: TestClient, media_root: Path,
                                                                   upstream: Any) -> None:
    first, _second = add(admin, media_root, "Shows/Some Show/Some.Show.S01E01.mkv", "Shows/Some Show/Some.Show.S01E02.mkv")
    before = rows(admin)
    said = admin.put("/api/title-pick", json={"ids": [first], "kind": "movie", "id": KIDS_FILM})
    assert said.status_code == 409 and "several episodes" in said.json()["detail"]
    assert admin.put("/api/title-pick", json={"ids": [first], "kind": "movie"}).status_code == 422
    assert admin.put("/api/title-pick", json={"ids": [first], "kind": "movie", "id": "../x"}).status_code == 422
    assert admin.put("/api/title-pick", json={"ids": []}).status_code == 422
    assert admin.put("/api/title-pick", json={"ids": [999999]}).status_code == 404
    assert admin.get("/api/title-pick", params={"ids": "999999"}).status_code == 404
    upstream.routes["v3-cinemeta.strem.io/meta/series/tt9900077.json"] = lambda request: httpx.Response(500)
    said = admin.put("/api/title-pick", json={"ids": [first], "kind": "series", "id": "tt9900077"})
    assert said.status_code in (404, 424), "the page hides the words of a 5xx"
    assert rows(admin) == before and read_as(admin, "Shows/Some Show/Some.Show.S01E01.mkv")[1] == "Some Show"


# --- a film --------------------------------------------------------------------------------------------------
def test_a_film_takes_the_chosen_title_everywhere_and_undo_takes_it_back(admin: TestClient,
                                                                         media_root: Path) -> None:
    path = "Films/Quiet.River.2010.1080p.mkv"
    [one] = add(admin, media_root, path)
    assert admin.put(f"/api/playback/{one}", json={"position": 50, "duration": 100}).status_code == 204
    asked = admin.get("/api/title-pick", params={"ids": one}).json()["groups"]
    assert asked == [{"id": one, "kind": "movie", "name": "Quiet River", "year": "2010", "folder": "Films",
                      "files": 1, "file": "Quiet.River.2010.1080p.mkv", "pick": None}]
    before = rows(admin)

    answer = pick(admin, [one], "movie", KIDS_FILM)
    assert answer["groups"][0]["pick"] == {"kind": "movie", "id": KIDS_FILM, "title": "Paper Boats", "year": "2024"}
    assert library(admin)["Paper Boats"] == KIDS_FILM and "Quiet River" not in library(admin)
    assert admin.get(f"/api/media/{one}/display").json()["title"] == "Paper Boats"
    assert continuing(admin) == ["Paper Boats"], "Continue watching"
    assert admin.get(f"/api/playback/{one}").json()["position"] == 50, "nobody's place moves"
    assert rows(admin) == before and (media_root / path).is_file(), "no file is renamed"
    scan(admin)
    assert read_as(admin, path) == ("movie", f"Paper Boats/{KIDS_FILM}", "2024"), "a rescan keeps it"

    undo(admin, [one])
    assert read_as(admin, path) == ("movie", "Quiet River", "2010")
    assert "Quiet River" in library(admin) and "Paper Boats" not in library(admin)
    assert admin.get(f"/api/media/{one}/display").json()["title"] == "Quiet River"
    assert admin.get(f"/api/playback/{one}").json()["position"] == 50


def test_none_of_these_shows_the_files_own_name(admin: TestClient, media_root: Path, upstream: Any) -> None:
    upstream.routes["v3-cinemeta.strem.io/catalog/movie/top/search=Quiet River.json"] = lambda request: httpx.Response(
        200, json={"metas": [metadata(ADULT_FILM, "Quiet River")["meta"] | {"year": "2010"}]})
    [one] = add(admin, media_root, "Films/Quiet.River.2010.1080p.mkv")
    assert ADULT_FILM in library(admin).values(), "our own guess"
    pick(admin, [one])
    listed = library(admin)
    assert listed["Quiet.River.2010.1080p"] is None and ADULT_FILM not in listed.values()
    shown = admin.get(f"/api/media/{one}/display").json()
    assert shown["title_id"] is None and shown["title"] == "Quiet.River.2010.1080p"


def test_a_title_page_finds_its_corrected_file_and_the_wrong_one_lets_it_go(admin: TestClient,
                                                                            media_root: Path) -> None:
    [one] = add(admin, media_root, "Films/Cold.Harbor.2024.1080p.mkv")
    state = admin.app.state.cs  # type: ignore[attr-defined]
    right = Title(id=KIDS_FILM, kind="movie", title="Paper Boats", year="2024")
    wrong = Title(id=ADULT_FILM, kind="movie", title="Cold Harbor", year="2024")

    def files(title: Title) -> list[int]:
        return [match["media"]["id"] for match in local_matches(state.db, title, target_for(title), "admin")]

    assert (files(wrong), files(right)) == ([one], [])
    pick(admin, [one], "movie", KIDS_FILM)
    assert (files(wrong), files(right)) == ([], [one])
    undo(admin, [one])
    assert (files(wrong), files(right)) == ([one], [])


def test_a_corrected_file_is_never_offered_as_somebodys_copy(admin: TestClient, media_root: Path) -> None:
    one, two = add(admin, media_root, "Films/Quiet.River.2010.1080p.mkv", "Films/Paper.Boats.2024.720p.mkv")
    third, = add(admin, media_root, "More/Paper.Boats.2024.1080p.mkv")
    assert [{row["id"] for row in group} for group in caretaker.groups(rows(admin))] == [{two, third}]
    pick(admin, [one], "movie", KIDS_FILM)
    assert [{row["id"] for row in group} for group in caretaker.groups(rows(admin))] == [{two, third}]
    pick(admin, [two], "movie", KIDS_FILM)
    assert caretaker.groups(rows(admin)) == [], "a hand-picked title never makes two files copies"


# --- a show --------------------------------------------------------------------------------------------------
def test_a_new_episode_takes_the_corrected_title_too(admin: TestClient, media_root: Path) -> None:
    ids = add(admin, media_root, "Shows/Nite Dsk/Nite.Dsk.S01E01.mkv", "Shows/Nite Dsk/Nite.Dsk.S01E02.mkv")
    answer = pick(admin, ids[:1], "series", ADULT_SHOW)
    assert [group["files"] for group in answer["groups"]] == [2], "the choice is the show's, not one episode's"
    add(admin, media_root, "Shows/Nite Dsk/Nite.Dsk.S01E03.mkv",
        "Shows/Nite Dsk/Nite.Dsk.S01E04.1080p.WEB-GRP/Nite.Dsk.S01E04.1080p.WEB-GRP.mkv",
        "Elsewhere/Nite.Dsk.S01E05.mkv", "Shows/Nite Dsk/Other.Thing.S01E01.mkv")
    named = {row["rel_path"].rsplit("/", 1)[-1]: file_identity(row)[1] for row in rows(admin)}
    right = f"Night Desk/{ADULT_SHOW}"
    assert named["Nite.Dsk.S01E03.mkv"] == right and named["Nite.Dsk.S01E04.1080p.WEB-GRP.mkv"] == right
    assert named["Nite.Dsk.S01E05.mkv"] == "Nite Dsk", "another folder may hold another show"
    assert named["Other.Thing.S01E01.mkv"] == "Other Thing", "another name is another show"
    title = Title(id=ADULT_SHOW, kind="series", title="Night Desk", year="2024")
    third = next(row for row in rows(admin) if "S01E03" in row["rel_path"])
    match = row_match(third, target_for(title))
    assert match is not None and (match.seasons, match.episodes) == ([1], [3]), "the number stays the file's own"
    listed = admin.get(f"/api/library/series/{ADULT_SHOW}/episodes").json()["episodes"]
    assert {ep["episode"] for ep in listed if ep["status"] == "ready"} == {1, 2, 3, 4}


def test_the_shows_title_waits_for_the_next_episode_when_all_were_removed(admin: TestClient,
                                                                         media_root: Path) -> None:
    path = "Shows/Nite Dsk/Nite.Dsk.S01E01.mkv"
    ids = add(admin, media_root, path)
    pick(admin, ids, "series", ADULT_SHOW)
    (media_root / path).unlink()
    scan(admin)
    assert all("Nite" not in row["rel_path"] for row in rows(admin))
    scan(admin)
    [new] = add(admin, media_root, "Shows/Nite Dsk/Nite.Dsk.S01E02.mkv")
    assert read_as(admin, "Shows/Nite Dsk/Nite.Dsk.S01E02.mkv")[1] == f"Night Desk/{ADULT_SHOW}"
    undo(admin, [new])
    add(admin, media_root, "Shows/Nite Dsk/Nite.Dsk.S01E03.mkv")
    assert {file_identity(row)[1] for row in rows(admin) if "Nite" in row["rel_path"]} == {"Nite Dsk"}


def test_two_different_answers_for_one_folder_leave_the_guess(admin: TestClient, media_root: Path) -> None:
    """Two folders corrected differently, then put together: nobody can tell which one a new episode belongs to."""
    a, b = "Shows/A/Nite.Dsk.S01E01.mkv", "Shows/B/Nite.Dsk.S01E02.mkv"
    first, second = add(admin, media_root, a, b)
    pick(admin, [first], "series", ADULT_SHOW)
    pick(admin, [second], "series", KIDS_SHOW)
    with admin.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE media SET rel_path='Shows/A/Nite.Dsk.S01E02.mkv' WHERE id=?", (second,))
        titlepick.refresh(conn)
    (media_root / b).rename(media_root / "Shows/A/Nite.Dsk.S01E02.mkv")
    add(admin, media_root, "Shows/A/Nite.Dsk.S01E03.mkv")
    said = {row["rel_path"][-7:-4]: file_identity(row)[1] for row in rows(admin) if "Nite" in row["rel_path"]}
    assert said == {"E01": f"Night Desk/{ADULT_SHOW}", "E02": f"Puddle Street/{KIDS_SHOW}", "E03": "Nite Dsk"}


def test_a_moved_film_keeps_its_title(admin: TestClient, media_root: Path) -> None:
    [one] = add(admin, media_root, "Films/Quiet.River.2010.1080p.mkv")
    pick(admin, [one], "movie", KIDS_FILM)
    with admin.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("UPDATE media SET rel_path='Kept/River.mkv' WHERE id=?", (one,))
        titlepick.refresh(conn)
    assert read_as(admin, "Kept/River.mkv")[1] == f"Paper Boats/{KIDS_FILM}"


# --- another copy of the same title (bug #118) ---------------------------------------------------------------
BOATS = ("movie", f"Paper Boats/{KIDS_FILM}", "2024")
RIVER = "Films/Quiet.River.2010.1080p.mkv"


def gone(client: TestClient, media_root: Path, *paths: str) -> None:
    with pytest.MonkeyPatch.context() as patch:  # a few files a day may go (docs/LIBRARY-HEALTH.md): not the point here
        patch.setattr(MediaIndexer, "_removable", lambda self, root, missing, size, now: missing)
        for path in paths:
            (media_root / path).unlink()
        scan(client)
        scan(client)  # a file missing twice leaves the library
    assert not {row["rel_path"] for row in rows(client)} & set(paths)


def restarted(client: TestClient) -> None:
    titlepick._state = titlepick._State(generation=titlepick.generation() + 1)
    with client.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        titlepick.refresh(conn)


@pytest.mark.parametrize("copy", [
    RIVER, "Films/Quiet.River.2010.2160p.WEB-DL.x265-OTHER.mkv", "Quiet River (2010)/Quiet River (2010).mkv",
    "Films/Quiet.River.2010.Extended.Cut.BluRay.720p/quiet.river.2010.extended.cut.bluray.720p.mkv",
    "Quiet River (2010) [1080p]/movie.mkv"])
def test_a_replaced_film_keeps_the_corrected_title(admin: TestClient, media_root: Path, copy: str) -> None:
    [one] = add(admin, media_root, RIVER)
    pick(admin, [one], "movie", KIDS_FILM)
    gone(admin, media_root, RIVER)
    restarted(admin)
    add(admin, media_root, copy)
    assert read_as(admin, copy) == BOATS
    assert library(admin).get("Paper Boats") == KIDS_FILM
    restarted(admin)
    assert read_as(admin, copy) == BOATS


def test_a_second_copy_takes_the_title_and_undo_from_either_takes_it_back(admin: TestClient, media_root: Path) -> None:
    other = "Other/Quiet.River.2010.2160p.mkv"
    [one] = add(admin, media_root, RIVER)
    pick(admin, [one], "movie", KIDS_FILM)
    [two] = add(admin, media_root, other)
    assert read_as(admin, other) == read_as(admin, RIVER) == BOATS
    for asked in (two, one):
        said = undo(admin, [asked])
        assert {group["id"] for group in said["groups"]} == {one, two}, "the page hears of both"
        assert read_as(admin, other) == read_as(admin, RIVER) == ("movie", "Quiet River", "2010")
        gone(admin, media_root, other)
        [two] = add(admin, media_root, other)
        assert read_as(admin, other)[1] == "Quiet River", "nothing is left of an undone correction"
        undo(admin, [one])
        gone(admin, media_root, other)
        pick(admin, [one], "movie", KIDS_FILM)
        [two] = add(admin, media_root, other)
        assert read_as(admin, other) == BOATS


def test_undoing_the_new_copy_ends_it_for_the_deleted_one_too(admin: TestClient, media_root: Path) -> None:
    second, third = "Films/Quiet.River.2010.720p.mkv", "Films/Quiet.River.2010.480p.mkv"
    [one] = add(admin, media_root, RIVER)
    pick(admin, [one], "movie", KIDS_FILM)
    gone(admin, media_root, RIVER)
    [two] = add(admin, media_root, second)
    assert read_as(admin, second) == BOATS
    undo(admin, [two])
    add(admin, media_root, RIVER, third)
    assert {read_as(admin, path)[1] for path in (RIVER, second, third)} == {"Quiet River"}


def test_changing_the_corrected_copy_changes_its_copies_but_not_the_other_way(admin: TestClient,
                                                                              media_root: Path) -> None:
    other = "Other/Quiet.River.2010.2160p.mkv"
    [one] = add(admin, media_root, RIVER)
    pick(admin, [one], "movie", KIDS_FILM)
    [two] = add(admin, media_root, other)
    said = pick(admin, [one], "movie", ADULT_FILM)
    assert {group["id"] for group in said["groups"]} == {one, two}
    assert read_as(admin, other)[1] == read_as(admin, RIVER)[1] == f"Cold Harbor/{ADULT_FILM}"
    pick(admin, [two], "movie", KIDS_FILM)
    assert read_as(admin, RIVER)[1] == f"Cold Harbor/{ADULT_FILM}", "said about the other copy only"
    assert read_as(admin, other) == BOATS
    [three] = add(admin, media_root, "Third/Quiet.River.2010.480p.mkv")
    assert read_as(admin, "Third/Quiet.River.2010.480p.mkv")[1] == "Quiet River", "two answers: our guess stays"
    assert three


def test_none_of_these_stays_with_the_next_copy(admin: TestClient, kid: TestClient,  # noqa: F811
                                                media_root: Path) -> None:
    [one] = add(admin, media_root, RIVER)
    pick(admin, [one])
    gone(admin, media_root, RIVER)
    [two] = add(admin, media_root, "Films/Quiet.River.2010.720p.mkv")
    assert read_as(admin, "Films/Quiet.River.2010.720p.mkv") == ("movie", f"Quiet.River.2010.720p/none{two}", "")
    assert sees(kid, two) == [False] * 4


def test_the_correction_does_not_spread_to_another_film(admin: TestClient, media_root: Path) -> None:
    others = ["Films/Loud.River.2010.1080p.mkv", "Films/Quiet.River.1999.1080p.mkv", "Films/Quiet.River.1080p.mkv",
              "Films/Quiet.River.2010.Part.2.1080p.mkv", "Films/Quiet.River.2010.CD2.mkv",
              "Films/Quiet.River.2010.Trailer.mkv", "Films/Quiet.River.2010.The.Making.Of.1080p.mkv",
              "Films/Quiet.River.S01E01.mkv"]
    add(admin, media_root, others[0])
    [one] = add(admin, media_root, RIVER)
    pick(admin, [one], "movie", KIDS_FILM)
    add(admin, media_root, *others[1:])
    gone(admin, media_root, RIVER)
    add(admin, media_root, "Films/Loud.River.2010.720p.mkv")
    assert {path: read_as(admin, path)[1] for path in others if "Paper" in read_as(admin, path)[1]} == {}


def test_a_name_without_a_year_counts_in_its_own_folder_only(admin: TestClient, media_root: Path) -> None:
    [one] = add(admin, media_root, "Films/Harvest.1080p.mkv")
    pick(admin, [one], "movie", KIDS_FILM)
    gone(admin, media_root, "Films/Harvest.1080p.mkv")
    add(admin, media_root, "Films/Harvest.2160p.mkv", "Films/Harvest/Harvest.720p.mkv", "Elsewhere/Harvest.1080p.mkv")
    assert read_as(admin, "Films/Harvest.2160p.mkv") == read_as(admin, "Films/Harvest/Harvest.720p.mkv") == BOATS
    assert read_as(admin, "Elsewhere/Harvest.1080p.mkv")[1] == "Harvest"


def test_names_our_reading_cannot_tell_apart_are_not_copies(admin: TestClient, media_root: Path) -> None:
    """Two films, and two shows of one folder, whose names have no Latin letter: they read alike once simplified."""
    film, another = "Films/秋の空.2010.1080p.mkv", "Films/夏の海.2010.1080p.mkv"
    show, second = "Shows/秋の空.S01E01.mkv", "Shows/夏の海.S01E01.mkv"
    ids = add(admin, media_root, film, show)
    pick(admin, [ids[0]], "movie", KIDS_FILM)
    pick(admin, [ids[1]], "series", KIDS_SHOW)
    add(admin, media_root, another, second, "Films/秋の空.2010.720p.mkv", "Shows/秋の空.S01E02.mkv")
    assert read_as(admin, "Films/秋の空.2010.720p.mkv") == BOATS
    assert read_as(admin, "Shows/秋の空.S01E02.mkv")[1] == f"Puddle Street/{KIDS_SHOW}"
    assert (read_as(admin, another)[1], read_as(admin, second)[1]) == ("夏の海", "夏の海")


def test_two_files_of_one_name_and_only_one_corrected(admin: TestClient, media_root: Path) -> None:
    """They read alike and somebody corrected one: the other may be the film its name says, and so may the next."""
    other = "Other/Quiet.River.2010.720p.mkv"
    one, two = add(admin, media_root, RIVER, other)
    pick(admin, [one], "movie", KIDS_FILM)
    assert (read_as(admin, RIVER), read_as(admin, other)[1]) == (BOATS, "Quiet River")
    restarted(admin)
    add(admin, media_root, "Third/Quiet.River.2010.480p.mkv")
    assert read_as(admin, "Third/Quiet.River.2010.480p.mkv")[1] == "Quiet River"
    gone(admin, media_root, other)
    assert read_as(admin, RIVER) == BOATS
    pick(admin, [one, file_id(admin, "Third/Quiet.River.2010.480p.mkv")], "movie", KIDS_FILM)
    add(admin, media_root, other)
    assert read_as(admin, other) == BOATS, "every file of that name is corrected alike now"
    assert two


def test_one_corrected_file_in_a_season_pack_stays_one(admin: TestClient, media_root: Path) -> None:
    """The pack holds a film; its correction comes back with it and touches no episode, and the other way round."""
    pack = "Shows/Night.Desk.S01.1080p"
    film = f"{pack}/Quiet.River.2010.1080p.mkv"
    episodes = [f"{pack}/Night.Desk.S01E0{n}.1080p.mkv" for n in (1, 2, 3)]
    first, *_ = add(admin, media_root, film, *episodes)
    pick(admin, [first], "movie", KIDS_FILM)
    gone(admin, media_root, film, episodes[2])
    add(admin, media_root, film, episodes[2])
    assert read_as(admin, film) == BOATS
    assert {read_as(admin, path)[1] for path in episodes} == {"Night Desk"}
    pick(admin, [file_id(admin, episodes[0])], "series", KIDS_SHOW)
    gone(admin, media_root, film)
    add(admin, media_root, film, f"{pack}/Loud.River.2010.1080p.mkv")
    assert read_as(admin, film) == BOATS
    assert read_as(admin, f"{pack}/Loud.River.2010.1080p.mkv")[1] == "Loud River"
    assert {read_as(admin, path)[1] for path in episodes} == {f"Puddle Street/{KIDS_SHOW}"}


def test_a_lone_episode_that_is_a_film_comes_back_as_that_film(admin: TestClient, media_root: Path) -> None:
    path, copy = "Shows/Nite Dsk/Nite.Dsk.S00E01.mkv", "Shows/Nite Dsk/Nite.Dsk.S00E01.720p.mkv"
    [one] = add(admin, media_root, path)
    pick(admin, [one], "movie", KIDS_FILM)
    gone(admin, media_root, path)
    add(admin, media_root, copy, "Shows/Nite Dsk/Nite.Dsk.S01E01.mkv")
    assert read_as(admin, copy) == BOATS
    assert read_as(admin, "Shows/Nite Dsk/Nite.Dsk.S01E01.mkv")[1] == "Nite Dsk"


def test_a_shows_correction_follows_it_into_another_packs_folder(admin: TestClient, media_root: Path) -> None:
    old, new = "Nite.Dsk.S01.1080p.WEB-GRP/Nite.Dsk.S01E01.mkv", "Nite.Dsk.S01.720p.HDTV-XYZ/Nite.Dsk.S01E01.mkv"
    other = "Other.Thing.S01.720p/Other.Thing.S01E01.mkv"
    ids = add(admin, media_root, old, other)
    pick(admin, [ids[0]], "series", ADULT_SHOW)
    gone(admin, media_root, old)
    [two] = add(admin, media_root, new)
    assert read_as(admin, new)[1] == f"Night Desk/{ADULT_SHOW}"
    assert read_as(admin, other)[1] == "Other Thing"
    undo(admin, [two])
    add(admin, media_root, old)
    assert read_as(admin, old)[1] == read_as(admin, new)[1] == "Nite Dsk"


def test_a_child_never_meets_the_new_copy_under_the_wrong_title(admin: TestClient, kid: TestClient,  # noqa: F811
                                                                media_root: Path) -> None:
    """From the moment its row exists, before anything refreshed the corrections, both ways."""
    boats = "Films/Paper.Boats.2024.1080p.mkv"
    one, two = add(admin, media_root, RIVER, boats)
    pick(admin, [one], "movie", KIDS_FILM)
    pick(admin, [two], "movie", ADULT_FILM)
    gone(admin, media_root, RIVER, boats)
    copies = ["New/Quiet.River.2010.720p.mkv", "New/Paper.Boats.2024.720p.mkv"]
    said = []
    before = titlepick.refresh

    def looked(conn: Any) -> None:
        said.append({row["rel_path"]: file_identity(row)[1] for row in rows(admin) if row["rel_path"] in copies})
        before(conn)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(titlepick, "refresh", looked)
        river, harbor = add(admin, media_root, *copies)
    assert said and all(name in (f"Paper Boats/{KIDS_FILM}", f"Cold Harbor/{ADULT_FILM}")
                        for names in said for name in names.values()), said
    assert sees(kid, river) == [True] * 4
    assert sees(kid, harbor)[1:] == [False] * 3
    assert set(library(kid)) == {"Paper Boats"} and library(kid)["Paper Boats"] == KIDS_FILM
    undo(admin, [river])
    assert sees(kid, river) == [False] * 4


def test_a_copy_on_its_way_reads_as_the_corrected_title(admin: TestClient, kid: TestClient,  # noqa: F811
                                                        media_root: Path, fake_qbit: FakeQbit,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """"Get another copy": the download has no library file yet, only the name somebody corrected."""
    from app.routers import torrents

    known = {normalize("Quiet River"): [Title(id=KIDS_FILM, kind="movie", title="Quiet River", year="2010")],
             normalize("Nite Dsk"): [Title(id=KIDS_SHOW, kind="series", title="Nite Dsk", year="")]}
    monkeypatch.setattr(torrents, "catalog_names", lambda state, account=None: known)
    film, episode = add(admin, media_root, RIVER, "Nite.Dsk.S01.1080p/Nite.Dsk.S01E01.mkv")

    def coming(name: str) -> None:
        fake_qbit.torrents.clear()
        fake_qbit.torrents[SITA] = {"hash": SITA, "name": name, "state": "downloading", "progress": 0.2, "size": 10240,
                                    "added_on": int(time.time()) - 60, "completion_on": 0,
                                    "content_path": f"/downloads/{name}"}
        torrents.invalidate_downloads_view()
        admin.app.state.cs.qbit.forget_reads()  # type: ignore[attr-defined]

    def listed(client: TestClient) -> list[str]:
        return [row["title"] for row in client.get("/api/torrents").json()["torrents"]]

    with admin.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        conn.execute("INSERT INTO submissions(created_at,kind,source,info_hash,name,provider,username) VALUES(?,?,?,?,?,?,?)",
                     (time.time(), "magnet", "test", SITA, "Quiet.River.2010.2160p.WEB-DL", "test", "kid"))
    coming("Quiet.River.2010.2160p.WEB-DL")
    assert listed(admin) == ["Quiet River (2010)"]
    pick(admin, [film], "movie", ADULT_FILM)
    assert listed(admin) == ["Cold Harbor (2024)"]
    assert listed(kid) == [] and kid.get("/api/torrents/submissions").json() == []
    undo(admin, [film])
    assert listed(admin) == ["Quiet River (2010)"]
    pick(admin, [episode], "series", ADULT_SHOW)
    for name in ("Nite.Dsk.S01E02.720p.mkv", "Nite.Dsk.S01.720p"):
        coming(name)
        assert [title.split(" · ")[0] for title in listed(admin)] == ["Night Desk"], name
        assert listed(kid) == []


def test_corrections_from_before_this_rule_get_it_too(admin: TestClient, media_root: Path) -> None:
    [one] = add(admin, media_root, RIVER)
    pick(admin, [one], "movie", KIDS_FILM)
    db = admin.app.state.cs.db  # type: ignore[attr-defined]
    with db.connect() as conn:  # the table as it was before this rule
        for column in ("copies", "passed"):
            conn.execute(f"ALTER TABLE title_pick DROP COLUMN {column}")
    titlepick._state = titlepick._State(generation=titlepick.generation() + 1)
    db.initialize()
    gone(admin, media_root, RIVER)
    add(admin, media_root, "Films/Quiet.River.2010.720p.mkv")
    assert read_as(admin, "Films/Quiet.River.2010.720p.mkv") == BOATS


ODD_NAMES = [
    RIVER, "Films/quiet river (2010) [720p].mkv", "Quiet River (2010)/film.mkv", "Films/Quiet.River.2011.mkv",
    "Films/Quiet.River.2010.Part.2.mkv", "Films/Quiet.River.mkv", "Films/Quiet River/Quiet.River.mkv", "Quiet.River.mkv",
    "Films/The.Keeper's.Son.1999.mkv", "Films/The Keeper’s Son 1999.mkv", "Films/Amélie.2001.mkv", "Films/Amelie.2001.mkv",
    "Films/千と千尋の神隠し.2001.mkv", "Films/千年女優.2001.mkv", "Films/2003.A.Field.Almanac.1968.mkv", "Films/1917.2019.mkv",
    "Nite.Dsk.S01E01.mkv", "Nite.Dsk.S01.1080p/Nite.Dsk.S01E01.mkv", "TV/Nite Dsk/Season 1/Nite.Dsk.S01E02.mkv",
    "TV/Nite Dsk/Season 1/E03.mkv", "TV/Nite Dsk (2010)/Nite.Dsk.2010.S01E01.mkv", "TV/Nite.Dsk.S02/Nite.Dsk.S02E01.mkv",
    "TV/Nite Dsk - Season 5 1080p/E07 Title.mkv", "TV/Nite Dsk/S4/411.mkv", "TV/Other/Season 1/Nite.Dsk.S01E01.mkv",
]


def test_looking_only_where_a_match_can_be_misses_none() -> None:
    files = [{"id": n, "root_index": n % 2, "rel_path": path, "kind": "video"}
             for n, path in enumerate(path for path in ODD_NAMES for _ in range(2))]
    read = [(row, titlepick._raw(row)) for row in files]
    films, shows = [titlepick._copy_key(*one) for one in read], [titlepick._key(*one) for one in read]
    for film, show in zip(films, shows, strict=True):
        same = [row["id"] for row, key in zip(files, films, strict=True) if film and key == film]
        found = titlepick._alike(files, [film] if film else [], ())
        assert set(same) <= {row["id"] for row, _ in found}, film
        same = [row["id"] for row, key in zip(files, shows, strict=True) if key == show and read[row["id"]][1][0] == "series"]
        assert set(same) <= {row["id"] for row, _ in titlepick._alike(files, (), [show])}, show


def test_one_corrected_film_does_not_make_every_other_file_slow(admin: TestClient, media_root: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    others = [f"Films/Other.Film.{n}.{1960 + n}.1080p.mkv" for n in range(30)]
    others += [f"TV/Night Desk/Season 1/Night.Desk.S01E{n:02}.mkv" for n in range(1, 30)]
    one, *_ = add(admin, media_root, RIVER, *others)
    pick(admin, [one], "movie", KIDS_FILM)
    add(admin, media_root, "Films/Quiet.River.2010.720p.mkv")
    slow: list[str] = []
    for step in ("_copy_key", "_key"):
        real = getattr(titlepick, step)
        monkeypatch.setattr(titlepick, step, lambda row, raw, real=real: slow.append(row["rel_path"]) or real(row, raw))
    for row in (files := rows(admin)):
        titlepick.of(row)
    with admin.app.state.cs.db.connect() as conn:  # type: ignore[attr-defined]
        titlepick.refresh(conn)
    assert len(files) > 60 and RIVER in slow and not set(slow) & set(others)


# --- a child's level -----------------------------------------------------------------------------------------
def sees(child: TestClient, media_id: int) -> list[bool]:
    """Every way a child could meet the file: Library, the file list, its name, its picture and sound."""
    listed = child.get("/api/library", params={"page_size": 48}).json()["items"]
    files = child.get("/api/media", params={"page_size": 50}).json()["items"]
    return [any(item["kind"] == "movie" for item in listed), media_id in [item["id"] for item in files],
            child.get(f"/api/media/{media_id}/display").status_code == 200,
            child.get(f"/api/media/{media_id}/stream", headers=RANGE).status_code in (200, 206)]


def test_a_childs_level_follows_the_corrected_title_at_once_both_ways(
        admin: TestClient, kid: TestClient, media_root: Path) -> None:  # noqa: F811
    [one] = add(admin, media_root, "Films/Quiet.River.2010.1080p.mkv")
    assert sees(kid, one) == [False] * 4, "no title matches it: unrated, hidden"
    for _ in range(2):  # every answer below is cached when the next correction lands
        pick(admin, [one], "movie", KIDS_FILM)
        assert sees(kid, one) == [True] * 4
        pick(admin, [one], "movie", ADULT_FILM)
        assert sees(kid, one) == [False] * 4
    pick(admin, [one], "movie", KIDS_FILM)
    assert sees(kid, one) == [True] * 4
    pick(admin, [one], "movie", UNRATED_FILM)
    assert sees(kid, one) == [False] * 4, "a rating nobody knows stays hidden"
    pick(admin, [one], "movie", KIDS_FILM)
    pick(admin, [one])
    assert sees(kid, one) == [False] * 4, "none of these: no title, no rating"
    pick(admin, [one], "movie", KIDS_FILM)
    undo(admin, [one])
    assert sees(kid, one) == [False] * 4


def test_a_title_that_cannot_be_looked_up_stays_hidden(admin: TestClient, kid: TestClient, media_root: Path,  # noqa: F811
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    from app.providers.base import ProviderError

    [one] = add(admin, media_root, "Films/Paper.Boats.2024.1080p.mkv")
    pick(admin, [one], "movie", ADULT_FILM)

    async def down(kind: str, identity: str) -> Title:
        raise ProviderError("down")

    monkeypatch.setattr(admin.app.state.cs.entertainment, "detail", down)  # type: ignore[attr-defined]
    display._cache.clear()
    assert sees(kid, one) == [False] * 4


def midway(admin: TestClient, kid: TestClient, media_root: Path) -> tuple[int, Any, list[bool]]:  # noqa: F811
    """A damaged film a child may see, by its corrected title; and the call that corrects it, once, to one they may
    not. Nothing of the answers before is kept."""
    [one] = add(admin, media_root, "Films/Quiet.River.2010.1080p.mkv")
    pick(admin, [one], "movie", KIDS_FILM)
    assert kid.put(f"/api/playback/{one}", json={"position": 50, "duration": 100}).status_code == 204
    state = admin.app.state.cs  # type: ignore[attr-defined]
    row = next(row for row in rows(admin) if row["id"] == one)
    health.store(state.db, one, row["rel_path"], row["size"], row["mtime"], {
        "status": "bad", "issues": [{"code": "decode_errors", "severity": "error", "message": "2 errors; replace it"}],
        "checked_at": 1.0, "version": health.VERSION})
    assert continuing(kid) == ["Paper Boats"]
    assert [item["title"] for item in kid.get("/api/health").json()["items"]] == ["Paper Boats"]
    with state.db.connect() as conn:
        titlepick.choose(conn, [one], None)
        titlepick.choose(conn, [one], titlepick.Pick("movie", KIDS_FILM, "Paper Boats", "2024"))
    landed: list[bool] = []

    def correct() -> None:
        if not landed:
            landed.append(True)
            with state.db.connect() as conn:
                titlepick.choose(conn, [one], titlepick.Pick("movie", ADULT_FILM, "Cold Harbor", "2024"))

    return one, correct, landed


def says_nothing(answer: httpx.Response, landed: list[bool], ask: str) -> None:
    assert landed, "the correction must land inside this request"
    assert "Paper Boats" not in answer.text and "Cold Harbor" not in answer.text and "Quiet" not in answer.text
    assert "Quiet" not in answer.headers.get("content-disposition", "")
    if "{id}" in ask:
        assert answer.status_code == 403
    else:
        assert answer.status_code == 200


@pytest.mark.parametrize("ask", ["/api/library", "/api/media", "/api/media/{id}/display", "/api/media/{id}/stream",
                                 "/api/playback", "/api/health"])
def test_an_answer_being_made_while_a_title_is_corrected_shows_a_child_nothing(
        admin: TestClient, kid: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        ask: str) -> None:
    """The correction lands after the old title was fetched and before the answer is sent."""
    one, correct, landed = midway(admin, kid, media_root)
    # The two places a title is settled: the Library page's, and everyone else's.
    one_title, page_titles = library_routes.resolve_title, library_routes.library_titles

    async def resolve_title(state: Any, kind: str, name: str, *args: Any) -> Any:
        title = await one_title(state, kind, name, *args)
        if titlepick.tag(name) == KIDS_FILM:
            assert title is not None and title.id == KIDS_FILM
            correct()
        return title

    async def library_titles(state: Any, groups: list[dict[str, Any]], *args: Any) -> Any:
        named = await page_titles(state, groups, *args)
        if any(group["title"] is not None and group["title"].id == KIDS_FILM for group in groups):
            correct()
        return named

    monkeypatch.setattr(library_routes, "resolve_title", resolve_title)
    monkeypatch.setattr(library_routes, "library_titles", library_titles)
    answer = kid.get(ask.format(id=one), headers=RANGE if "stream" in ask else {})
    says_nothing(answer, landed, ask)


@pytest.mark.parametrize("ask", ["/api/media", "/api/health"])
def test_a_title_corrected_while_the_files_are_read_is_not_judged_by_the_one_kept(
        admin: TestClient, kid: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        ask: str) -> None:
    """Every title is known from the request before, so nothing is looked up: only the read of the files waits."""
    _one, correct, landed = midway(admin, kid, media_root)
    assert kid.get("/api/media").json()["total"] == 1
    to_thread = asyncio.to_thread

    async def then_correct(work: Any, *args: Any, **kwargs: Any) -> Any:
        done = await to_thread(work, *args, **kwargs)
        if work.__qualname__ == "level_rows.<locals>.read" and not landed:
            assert media_routes._level_titles, "the title is known already"
            correct()
        return done

    monkeypatch.setattr(media_routes.asyncio, "to_thread", then_correct)
    says_nothing(kid.get(ask), landed, ask)


@pytest.mark.parametrize(("ask", "step"), [
    ("/api/health", "summary_rows"), ("/api/media/{id}", "_resolve"), ("/api/media/{id}/display", "_resolve"),
    ("/api/media/{id}/display", "_next_episode"), ("/api/media/{id}/stream?download=true", "_resolve")])
def test_a_title_corrected_after_the_child_was_let_in_is_not_named(
        admin: TestClient, kid: TestClient, media_root: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        ask: str, step: str) -> None:
    """The old title let them in; what the answer names is the new one."""
    one, correct, landed = midway(admin, kid, media_root)
    owner: Any = health if step == "summary_rows" else media_routes
    before = getattr(owner, step)

    def corrected(*args: Any, **kwargs: Any) -> Any:
        correct()
        return before(*args, **kwargs)

    monkeypatch.setattr(owner, step, corrected)
    says_nothing(kid.get(ask.format(id=one)), landed, ask)


def test_downloads_follow_the_corrected_title_for_a_child(admin: TestClient, kid: TestClient,  # noqa: F811
                                                          fake_qbit: FakeQbit, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import torrents

    scan(admin)
    fake_qbit.torrents[SITA] = {"hash": SITA, "name": "Sita.Sings.the.Blues.2008.1080p.WEB-DL.x264-GRP",
                                "state": "stalledUP", "progress": 1.0, "size": 10240,
                                "added_on": int(time.time()) - 60, "completion_on": 1,
                                "content_path": "/downloads/Films/Sita Sings the Blues"}
    known = {normalize("Sita Sings the Blues"): [Title(id=KIDS_FILM, kind="movie", title="Sita Sings the Blues",
                                                       year="2008")]}
    monkeypatch.setattr(torrents, "catalog_names", lambda state, account=None: known)
    torrents.invalidate_downloads_view()

    def listed(client: TestClient) -> list[str]:
        return [row["title"] for row in client.get("/api/torrents").json()["torrents"]]

    one = file_id(admin, "Films/Sita Sings the Blues/Sita.Sings.the.Blues.mp4")
    assert listed(kid) == ["Sita Sings the Blues (2008)"]
    pick(admin, [one], "movie", ADULT_FILM)
    assert listed(kid) == [], "its name says a kids' film and the administrator an adult one"
    assert listed(admin) == ["Cold Harbor (2024)"]
    pick(admin, [one])
    assert listed(kid) == []
    pick(admin, [one], "movie", KIDS_FILM)
    assert listed(kid) == ["Paper Boats (2024)"]


# --- what was looked up under the wrong title ------------------------------------------------------------------
class Guess(FakeProvider):
    """Finds subtitles by the title only (``exact`` False), or by the file itself."""

    def __init__(self, exact: bool = False) -> None:
        super().__init__()
        self.exact = exact

    async def search(self, wanted: subfinder.Wanted) -> list[subfinder.Found]:
        self.searched.append(wanted)
        return [subfinder.Found(language="en", ref="en-1", exact=self.exact)]


@pytest.fixture
def subtitled(admin: TestClient, media_root: Path) -> tuple[TestClient, int, Path]:
    path = "Films/Quiet.River.2010.1080p.mkv"
    [one] = add(admin, media_root, path)
    (media_root / path).write_bytes(b"\1" * 200_000)
    scan(admin)
    one = file_id(admin, path)
    row = next(row for row in rows(admin) if row["id"] == one)
    health.store(admin.app.state.cs.db, one, path, row["size"], row["mtime"],  # type: ignore[attr-defined]
                 {"status": "ok", "issues": [], "checked_at": time.time(), "version": health.VERSION,
                  "subtitles": {"languages": [], "forced": [], "unknown": 0, "pictures": 0}})
    return admin, one, media_root / path


def find(client: TestClient, media_id: int, provider: FakeProvider) -> list[str]:
    with _no_ffprobe():
        kept = asyncio.run(health.find_for(client.app.state.cs, media_id, provider))  # type: ignore[attr-defined]
    return list(kept or [])


def names(path: Path) -> list[str]:
    return [srt.name for srt in subfinder.fetched(path)]


def test_subtitles_found_under_the_wrong_title_are_looked_for_again(subtitled: tuple[TestClient, int, Path]) -> None:
    client, one, path = subtitled
    db = client.app.state.cs.db  # type: ignore[attr-defined]
    assert find(client, one, Guess()) == ["en"] and names(path) == ["en.srt"]
    subfinder.mark_searched(db, one)
    subfinder.mark_searched(db, one + 1000)
    pick(client, [one], "movie", KIDS_FILM)
    assert names(path) == [], "they belong to another film"
    marks = subfinder._read(db, subfinder.SEARCHED_KEY)
    assert str(one) not in marks and str(one + 1000) in marks
    again = Guess()
    assert find(client, one, again) == ["en"]
    assert again.searched[0].imdb_id == KIDS_FILM, "asked under the right title"
    pick(client, [one], "movie", KIDS_FILM)
    assert names(path) == ["en.srt"], "the same title again changes nothing"


def test_subtitles_picked_by_hand_or_matched_by_the_file_stay(subtitled: tuple[TestClient, int, Path]) -> None:
    client, one, path = subtitled
    find(client, one, Guess(exact=True))
    pick(client, [one], "movie", KIDS_FILM)
    assert names(path) == ["en.srt"], "matched by the file itself, whatever it is called"
    for srt in subfinder.fetched(path):
        srt.unlink()
    find(client, one, Guess())
    assert client.put(f"/api/playback/{one}/tracks", json={"subtitle": {"id": "fen", "language": "en"}}
                      ).status_code == 204
    pick(client, [one], "movie", ADULT_FILM)
    assert names(path) == ["en.srt"], "somebody chose it"


def test_a_search_under_the_old_title_that_ends_late_keeps_nothing(subtitled: tuple[TestClient, int, Path]) -> None:
    client, one, path = subtitled

    class Late(Guess):
        async def download(self, found: subfinder.Found) -> bytes:
            await asyncio.to_thread(pick, client, [one], "movie", KIDS_FILM)
            return await super().download(found)

    assert find(client, one, Late()) == [] and names(path) == []


def another(path: Path, body: bytes, exact: bool = False) -> Path:
    """The kept subtitle replaced by another download, as "Try another subtitle" leaves it."""
    [srt] = subfinder.fetched(path)
    subsync.swap(srt, body, {"exact": exact, "ref": "en-2"}, keep_previous=True)
    assert subsync.undo_stamp(srt) is not None
    return srt


def test_the_earlier_subtitle_of_the_old_title_goes_too(subtitled: tuple[TestClient, int, Path]) -> None:
    client, one, path = subtitled
    find(client, one, Guess())
    srt = another(path, b"1\n00:00:03,000 --> 00:00:04,000\nAnother\n")
    pick(client, [one], "movie", KIDS_FILM)
    assert [p.name for p in srt.parent.iterdir() if p.name.startswith("en.")] == []
    assert find(client, one, Guess()) == ["en"]
    assert subsync.undo_stamp(srt) is None, "nothing of the other film to bring back"


def test_a_subtitle_matched_by_the_file_keeps_no_earlier_guess(subtitled: tuple[TestClient, int, Path]) -> None:
    client, one, path = subtitled
    find(client, one, Guess())
    body = b"1\n00:00:03,000 --> 00:00:04,000\nAnother\n"
    srt = another(path, body, exact=True)
    pick(client, [one], "movie", KIDS_FILM)
    assert srt.read_bytes() == body and subsync.undo_stamp(srt) is None


@pytest.mark.parametrize("chosen", [False, True])
def test_another_subtitle_asked_under_the_old_title_is_not_swapped_in(
        subtitled: tuple[TestClient, int, Path], monkeypatch: pytest.MonkeyPatch, chosen: bool) -> None:
    client, one, path = subtitled
    find(client, one, Guess())
    [srt] = subfinder.fetched(path)
    before = srt.read_bytes()
    if chosen:
        assert client.put(f"/api/playback/{one}/tracks", json={"subtitle": {"id": "fen", "language": "en"}}
                          ).status_code == 204

    class Late(Guess):
        async def search(self, wanted: subfinder.Wanted) -> list[subfinder.Found]:
            return [subfinder.Found(language="en", ref="en-2", exact=False)]

        async def download(self, found: subfinder.Found) -> bytes:
            await asyncio.to_thread(pick, client, [one], "movie", KIDS_FILM)
            return b"1\n00:00:03,000 --> 00:00:04,000\nThe other film\n"

    monkeypatch.setattr(subfinder, "provider_from", lambda *args: Late())
    with _no_ffprobe(), pytest.raises(subsync.Changed):
        asyncio.run(health.another_for(client.app.state.cs, one, "en"))  # type: ignore[attr-defined]
    assert names(path) == (["en.srt"] if chosen else [])
    assert not chosen or srt.read_bytes() == before


@pytest.mark.parametrize("answers", [0, 1])
@pytest.mark.parametrize("chosen", [False, True])
def test_a_title_corrected_during_the_search_says_the_subtitles_just_changed(
        subtitled: tuple[TestClient, int, Path], monkeypatch: pytest.MonkeyPatch, chosen: bool, answers: int) -> None:
    """The kept subtitle may be gone when the answers come back. It said "There are no earlier English subtitles"."""
    client, one, path = subtitled
    find(client, one, Guess())
    if chosen:
        assert client.put(f"/api/playback/{one}/tracks", json={"subtitle": {"id": "fen", "language": "en"}}
                          ).status_code == 204
    downloads: list[str] = []

    class Late(Guess):
        async def search(self, wanted: subfinder.Wanted) -> list[subfinder.Found]:
            await asyncio.to_thread(pick, client, [one], "movie", KIDS_FILM)
            return [subfinder.Found(language="en", ref="en-2", exact=True)][:answers]

        async def download(self, found: subfinder.Found) -> bytes:
            downloads.append(found.ref)
            return b"1\n00:00:03,000 --> 00:00:04,000\nThe other film\n"

    monkeypatch.setattr(subfinder, "provider_from", lambda *args: Late())
    with _no_ffprobe():
        said = client.get(f"/api/media/{one}/subtitles/another.vtt?at=0", headers={"Sec-Fetch-Site": "same-origin"})
    assert (said.status_code, said.json()["detail"]) == (
        422, "The subtitles just changed. Try again in a moment.")
    assert names(path) == (["en.srt"] if chosen else []) and downloads == []
