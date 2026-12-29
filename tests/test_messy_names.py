"""Real libraries have messy names. 32 of them, collected before anyone looked at the parser, and what each reads as.

The rules (docs/EPISODES.md): a file whose own name says nothing takes its folder's title; a folder such as TV or
Movies is never a title; "Seinfeld/S4/411.mkv" is season 4, episode 11; an uncertain name stays unmatched, because a
wrong title is worse than none; and nothing the folder says ever makes two files copies of one film."""

from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from app import caretaker, display
from app.entertainment import Title
from app.routers import library
from app.routers.library import UNKNOWN_SHOW, cached_match, file_identity, known_titles, nameless, resolve_title
from app.watch import _local_match, library_episodes, target_for


def read(path: str) -> tuple[str, str, str, int | None, set[int]]:
    season, episodes = library_episodes(path)
    return *file_identity({"rel_path": path, "kind": "video"}), season, set(episodes)


def film(name: str, year: str = "") -> tuple[str, str, str, None, set[int]]:
    return "movie", name, year, None, set()


MESSY = {
    "Movies/The Matrix.mkv": film("The Matrix"),
    "Movies/heat.avi": film("heat"),
    "Movies/Inception.2010.1080p.BluRay.x264-SPARKS.mkv": film("Inception", "2010"),
    "Movies/The.Grand.Budapest.Hotel.2014.PROPER.REPACK.720p.WEB-DL.DD5.1.H264-GRP.mkv":
        film("The Grand Budapest Hotel", "2014"),
    "Movies/[YTS.MX] Hollowmere (2019) [2160p] [4K] [WEB] [5.1].mp4": film("Hollowmere", "2019"),
    "Movies/www.SomeSite.org - Dune Part Two 2024 HDRip.mkv": film("Dune Part Two", "2024"),
    "Movies/2003 A Field Almanac.mkv": film("2003 A Field Almanac"),
    "Movies/1917.2019.1080p.mkv": film("1917", "2019"),
    "Movies/Glass Meridian 2049.mkv": film("Glass Meridian 2049"),
    "Movies/Se7en.mkv": film("Se7en"),
    "Movies/Dune (1984).mkv": film("Dune", "1984"),
    "Movies/Le Fabuleux Destin d'Amélie Poulain.mkv": film("Le Fabuleux Destin d'Amélie Poulain"),
    "Movies/千と千尋の神隠し.mkv": film("千と千尋の神隠し"),
    "Movies/Das Leben der Anderen 2006 GERMAN DL 1080p.mkv": film("Das Leben der Anderen", "2006"),
    "Movies/lotr 1.avi": film("lotr 1"),
    "Movies/Terminator2.mkv": film("Terminator2"),
    "Movies/Alien/movie.mkv": film("Alien"),
    "Movies/Fargo (1996)/VTS_01_1.mkv": film("Fargo", "1996"),
    "Movies/Jaws (1975)/Jaws.1975.720p.mkv": film("Jaws", "1975"),
    "Movies/Jaws (1975)/sample.mkv": film("sample"),
    "Movies/Jaws (1975)/Extras/Making of.mkv": film("Making of"),
    "Movies/Jaws (1975)/Jaws-trailer.mkv": film("Jaws-trailer"),
    "downloads/breaking.bad.s01e01.720p.hdtv.x264.mkv": ("series", "breaking bad", "", 1, {1}),
    "downloads/Breaking Bad - 1x02.mkv": ("series", "Breaking Bad", "", 1, {2}),
    "downloads/The Office US S02E03.mkv": ("series", "The Office US", "", 2, {3}),
    "downloads/Kestrelyn.Episode.2.mkv": film("Kestrelyn Episode 2"),
    "downloads/one piece - 001 [SubsPlease].mkv": film("one piece - 001"),
    "TV/The Wire/Season 1/01 - The Target.mkv": ("series", "The Wire", "", 1, {1}),
    "TV/Season 1/S01E01.mkv": ("series", UNKNOWN_SHOW, "", 1, {1}),
    "TV/Season 1/Episode 2.mkv": ("series", UNKNOWN_SHOW, "", 1, {2}),
    "TV/Seinfeld Complete/S4/411.mkv": ("series", "Seinfeld", "", 4, {11}),
    "VID_20190714_183022.mp4": film("VID 20190714 183022"),
}


@pytest.mark.parametrize("path", MESSY)
def test_the_32_messy_names(path: str) -> None:
    assert read(path) == MESSY[path]


@pytest.mark.parametrize("path,season,episodes,show", [
    ("Seinfeld/S4/Seinfeld 411.mkv", 4, {11}, "Seinfeld"),
    ("Seinfeld/Season 4/Seinfeld.411.The.Contest.mkv", 4, {11}, "Seinfeld"),
    ("Seinfeld - The Complete Series/Season 04/0411 The Contest.mkv", 4, {11}, "Seinfeld"),
    ("The Simpsons/Season 12/1203.mkv", 12, {3}, "The Simpsons"),
    ("Seinfeld/Complete/S4/S04E11.mkv", 4, {11}, "Seinfeld"),
])
def test_a_season_and_episode_run_together(path: str, season: int, episodes: set[int], show: str) -> None:
    assert read(path) == ("series", show, "", season, episodes)


@pytest.mark.parametrize("path", [
    "One Piece/Season 4/137.mkv",  # not season 4's own number: episode 137
    "Show/Season 4/400.mkv",  # no episode 0
    "Show/Season 20/2010 Special.mkv",  # a year
    "Seinfeld/Season 4/Friends 411.mkv",  # another name than the folder's
    # These may count from the show's start: a guess would show a wrong episode, or lay it over the real one.
    "Show/Season 1/101.mkv",
    "Show/Season 1/Show 101 [720p].mkv",
    "Show/Season 1/Show - 112.mkv",
    "Show/Season 1/Show - 0101.mkv",
    "Show/Season 4/Show - 411.mkv",
    "Show/Season 10/Show_-_1001.mkv",
])
def test_a_number_that_is_not_the_seasons_own_is_left_alone(path: str) -> None:
    assert library.library_path(path).as_posix() == path


def test_a_long_shows_101st_episode_is_not_its_first() -> None:
    assert [read(f"Luther/Season 1/{n}.mkv")[4] for n in ("01", "101")] == [{1}, {101}]
    assert caretaker.copy_key("Luther/Season 1/101.mkv", "video") != caretaker.copy_key("Luther/Season 1/01.mkv", "video")


@pytest.mark.parametrize("season", ["Season 1", "Series 1", "series.01", "S1"])
def test_every_season_folder_leaves_the_show_its_name(season: str) -> None:
    for file in ("101.mkv", "E03.mkv", "S01E03.mkv"):
        paths = [f"TV/{show}/{season}/{file}" for show in ("Luther", "Broadchurch")]
        assert [read(path)[:2] for path in paths] == [("series", "Luther"), ("series", "Broadchurch")]
        keys = [caretaker.copy_key(path, "video") for path in paths]
        assert None not in keys and keys[0] != keys[1]
        assert [library.show_folder({"rel_path": path})[1] for path in paths] == ["TV/Luther", "TV/Broadchurch"]
    title = Title(id="tt1474684", kind="series", title="Luther", year="2010")
    match = _local_match(f"TV/Luther/{season}/E03.mkv", target_for(title))
    assert match is not None and (match.seasons, match.episodes) == ([1], [3])


def test_the_run_together_file_is_the_catalogs_episode() -> None:
    title = Title(id="tt0098904", kind="series", title="Seinfeld", year="1989")
    for path in ("TV/Seinfeld Complete/S4/411.mkv", "TV/Seinfeld/Season 4/Seinfeld 411.mkv"):
        match = _local_match(path, target_for(title))
        assert match is not None and (match.seasons, match.episodes) == ([4], [11]), path


@pytest.mark.parametrize("folder", ["Movies", "My Movies", "Kids Movies", "Downloads", "TV Shows", "Film", "Extras",
                                    "Alien Collection"])
def test_a_shelf_is_never_a_films_title(folder: str) -> None:
    kind, name, year = file_identity({"rel_path": f"{folder}/movie.mkv", "kind": "video"})
    assert (kind, name, year) == ("movie", "movie", "")


@pytest.mark.parametrize("path,show", [
    ("Show.S01.720p/Show.S01E02.720p.mkv", "Show"),  # the show's own name happens to be a shelf's word
    ("Show S01E02.mkv", "Show"),
    ("TV/Shows/Show S01E02.mkv", "Show"),
    ("Seinfeld S01 Complete/Video S01E02.mkv", "Seinfeld"),
    ("Seinfeld.S04.1080p.WEB/TV S04E01.mkv", "Seinfeld"),
])
def test_a_file_that_calls_itself_a_shelfs_word_takes_a_better_name_only_from_its_folder(path: str, show: str) -> None:
    assert file_identity({"rel_path": path, "kind": "video"}) == ("series", show, "")


@pytest.mark.parametrize("folder", ["TV", "TV Shows", "tv.series", "Shows", "Movies", "Downloads", "Videos", "Media"])
def test_a_shelf_is_never_a_shows_title(folder: str) -> None:
    for path in (f"{folder}/Season 1/S01E01.mkv", f"{folder}/S01E01.mkv", f"{folder}/Season 1/Complete/S01E01.mkv"):
        assert file_identity({"rel_path": path, "kind": "video"}) == ("series", UNKNOWN_SHOW, ""), path


def test_shows_and_films_whose_real_name_sounds_like_a_shelf() -> None:
    assert read("TV/Home Movies/Season 1/S01E01.mkv")[1] == "Home Movies"
    assert read("TV/Extras/Season 1/S01E01.mkv")[1] == "Extras"
    assert read("Movies/Kids (1995)/movie.mkv")[1:3] == ("Kids", "1995")
    assert read("Movies/Movie Movie (1978)/Movie Movie (1978).mkv")[1:3] == ("Movie Movie", "1978")


def test_a_folder_with_the_year_names_its_film() -> None:
    assert read("Movies/Night Watch (1950)/nw.mp4") == film("Night Watch", "1950")
    assert read("Movies/Dune (1984)/dune.mkv") == film("Dune", "1984")
    # Something else in a film's folder keeps its own name.
    assert read("Movies/Dune (1984)/Interview.mkv") == film("Interview")
    assert read("Movies/Night Watch/nw.mp4") == film("nw")


# --- nothing here may ever make two different files "copies": the caretaker deletes copies ---------------------------


@pytest.mark.parametrize("paths", [
    ("Fargo (1996)/VTS_01_1.mkv", "Fargo (1996)/VTS_01_2.mkv"),
    ("Alien (1979)/cd1.avi", "Alien (1979)/cd2.avi"),
    ("Alien (1979)/movie.mkv", "Alien (1979)/video.mkv"),
    ("Dune (1984)/dune.mkv", "Dune (1984)/movie.mkv"),
    ("TV/Season 1/S01E01.mkv", "Shows/Season 1/S01E01.mkv"),
    ("S01E01.mkv", "Downloads/S01E01.mkv"),
])
def test_what_only_the_folder_says_never_makes_copies(paths: tuple[str, str]) -> None:
    assert [caretaker.copy_key(p, "video") for p in paths] == [None, None]


def test_the_first_part_alone_takes_the_folders_title() -> None:
    assert read("Fargo (1996)/VTS_01_1.mkv")[1] == "Fargo" and read("Fargo (1996)/VTS_01_2.mkv")[1] == "VTS 01 2"
    assert read("Alien (1979)/cd1.avi")[1] == "Alien" and read("Alien (1979)/cd2.avi")[1] == "cd2"


def test_files_that_name_themselves_are_still_copies() -> None:
    one, two = (caretaker.copy_key(p, "video") for p in ("a/Dune.1984.1080p.mkv", "b/Dune (1984).mkv"))
    assert one is not None and one == two


# --- an uncertain name gets no match ---------------------------------------------------------------------------------


NIGHT_WATCH = Title(id="tt0403358", kind="movie", title="Night Watch", year="2004")
OLD_NIGHT_WATCH = Title(id="tt0042788", kind="movie", title="Night Watch", year="1950")


class Settings:
    def __init__(self) -> None:
        self.kept: dict[str, str] = {}

    def get_setting(self, key: str) -> str | None:
        return self.kept.get(key)

    def set_setting(self, key: str, value: str) -> None:
        self.kept[key] = value

    def connect(self) -> Any:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE settings (key TEXT, value TEXT)")
        conn.executemany("INSERT INTO settings VALUES (?, ?)", self.kept.items())
        return conn


def make_state(*answers: Title) -> Any:
    asked: list[str] = []

    async def browse(kind: str, query: str, genre: str, skip: int) -> Any:
        asked.append(query)
        return {"items": [t.model_dump() for t in answers if t.kind == kind]}

    async def detail(kind: str, title_id: str) -> Title:
        return next(t for t in answers if t.id == title_id)

    return SimpleNamespace(db=Settings(), asked=asked, entertainment=SimpleNamespace(browse=browse, detail=detail))


def test_a_film_without_a_year_is_not_the_one_the_cache_happens_to_hold() -> None:
    cached = [NIGHT_WATCH]
    assert cached_match("movie", "Night Watch", "", cached) is None
    assert cached_match("movie", "Night Watch", "2004", cached) == NIGHT_WATCH
    assert known_titles(make_state(), [{"kind": "movie", "name": "Night Watch", "year": ""}], cached) == [None]
    state = make_state(NIGHT_WATCH, OLD_NIGHT_WATCH)
    assert asyncio.run(display._by_name(state, "movie", "Night Watch", "", cached)) is None
    assert asyncio.run(resolve_title(state, "movie", "Night Watch", "", cached)) is None


def test_a_film_without_a_year_is_the_catalogs_only_one_of_that_name() -> None:
    assert asyncio.run(resolve_title(make_state(NIGHT_WATCH), "movie", "Night Watch", "", [])) == NIGHT_WATCH
    assert asyncio.run(display._by_name(make_state(NIGHT_WATCH), "movie", "Night Watch", "", [])) == NIGHT_WATCH
    # Once the catalog has said which one it is, the answer is kept, and a later read needs no catalog.
    state = make_state(NIGHT_WATCH)
    state.db.set_setting("library:lookup:movie:night watch:", NIGHT_WATCH.id)
    group = {"kind": "movie", "name": "Night Watch", "year": ""}
    assert known_titles(state, [group], [NIGHT_WATCH, OLD_NIGHT_WATCH]) == [NIGHT_WATCH]


def test_a_show_without_a_year_still_matches_its_one_cached_title() -> None:
    show = Title(id="tt0098904", kind="series", title="Seinfeld", year="1989")
    assert cached_match("series", "seinfeld", "", [show]) == show


def test_a_file_nobody_named_is_never_looked_up() -> None:
    state = make_state(Title(id="tt0000001", kind="movie", title="Movie", year="2000"),
                       Title(id="tt0000002", kind="series", title=UNKNOWN_SHOW, year="2001"))
    cached = [Title(id="tt0000002", kind="series", title=UNKNOWN_SHOW, year="2001")]
    for kind, name in (("movie", "movie"), ("movie", "VTS 01 1"), ("series", UNKNOWN_SHOW)):
        assert nameless(kind, name, "")
        assert asyncio.run(resolve_title(state, kind, name, "", cached)) is None
        assert asyncio.run(display._by_name(state, kind, name, "", cached)) is None
        assert known_titles(state, [{"kind": kind, "name": name, "year": ""}], cached) == [None]
    assert state.asked == []
