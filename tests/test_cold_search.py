"""Cold search (docs/COLD-SEARCH.md, bugfinder #100): an episode's name in a caption finds its show and episode.

Synthetic shows and names only (no real index is read); a fake Cinemeta for the build. What must hold:

- a caption's episode name is found inside longer text, with "S5 E5", "5x05" or "season 5 episode 5", emoji,
  hashtags and a letter's typo in a long word; loose common words find nothing;
- the season and episode decide between names several shows share, all of which are answered;
- a show's own name never answers another show's same-named episode ("breaking bad", the brief's known fault);
- the route answers only from memory (nothing leaves the server for a search), follows the viewer's ratings before
  anything is counted, and CLEARSTREAM_EPISODE_SEARCH=false turns it off;
- the build asks Cinemeta for list pages and show details only, skips adult shows, and keeps the old index when
  too few shows come back (offline);
- a short build (a list page failed, or Cinemeta was busy) is swapped in only over a smaller index and keeps the old
  time, so it is built again after RETRY, not kept a week; a 429 ends a pass at once, GIVE_UP failures in a row too;
- a library show Cinemeta answered but the index can't keep is not fetched again until the next full build;
- one answer reads one index: a rebuild swapped in between finding and reading a hit never mixes the two (desk #902).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import episodeindex
from app.episodeindex import EpisodeIndex, build_index, read_caption
from tests.test_ratings_routes import ADULT_SHOW, KIDS_SHOW, kid  # noqa: F401 - ``kid`` is a fixture

pytestmark = pytest.mark.usefixtures("fixture_account_cost")

ROWS: list[list[Any]] = [
    ["tt0000001", "Springfield Family", "1989–", None, 3, [
        [5, 5, "Treehouse of Horror IV"], [2, 3, "Treehouse of Horror"], [1, 1, "Simmering Christmas"],
        [3, 1, "Pilot"], [5, 1, "Barbershop Quartet"]]],
    ["tt0000002", "Chemistry Teacher", "2008–2013", None, 1, [
        [5, 14, "Ozymandias"], [3, 10, "Fly"], [1, 1, "Pilot"], [2, 2, "Grilled"], [5, 16, "Felina"]]],
    ["tt0000003", "Lawyer Prequel", "2015–2022", None, 9, [[6, 11, "Chemistry Teacher"], [1, 1, "Uno"]]],
    ["tt0000004", "Paper Company", "2005–2013", None, 4, [
        [4, 13, "Dinner Party"], [3, 11, "Pine Barrens Again"]]],
    ["tt0000005", "Cooking Show", "2020–", None, 50, [[1, 4, "Dinner Party"]]],
    ["tt0000006", "Mob Family", "1999–2007", None, 6, [[3, 11, "Pine Barrens"], [0, 1, "Behind the Scenes"],
                                                       [1, 2, "Episode 2"]]],
    ["tt0000007", "Oxford Detective", "2012–2023", None, 40, [[5, 5, "Quartet"]]],
    ["tt0000008", "Space Western", "2019–", None, 20, [[2, 4, "Chapter 12: The Siege"]]],
    ["tt0000009", "Agents Files", "1993–2018", None, 30, [[2, 25, "Trust No 1"]]],
    ["tt0000010", "Spy Drama", "2011–2020", None, 60, [[1, 3, "Trust No One"]]],
]


# The thresholds count how rare a word is among tens of thousands of names (the real index holds ~69,000): a filler
# show of made-up names gives the few names above the same rarity they have there.
# Common words get about the share of names they have there ("new" in 555 of 69,381), so a common phrase ("New York",
# "Lost in the Woods") is as common here as it is in the real index.
_COMMON = {"new": 555, "york": 40, "lost": 268, "woods": 42, "dont": 361, "night": 464, "shift": 14, "table": 26,
           "hole": 66, "wall": 49, "planet": 62, "earth": 82, "fun": 65, "run": 151, "two": 441, "big": 397}
_COMMON_WORDS = [w for w, n in _COMMON.items() for _ in range(n)]
FILLER: list[Any] = ["tt0009999", "Filler Show", "2000", None, 999, [
    [1 + i // 100, 1 + i % 100, " ".join((f"Qz{i} Vx{i}", *_COMMON_WORDS[i:i + 1]))] for i in range(69000)]]


def _index(rows: list[list[Any]] = ROWS) -> EpisodeIndex:
    index = EpisodeIndex(None)
    index.built, index.ready = build_index([*rows, FILLER]), True
    return index


_BUILT: dict[str, EpisodeIndex] = {}  # rows -> their index, built once (find never changes it)


def _find(query: str, keep: Any = None, rows: list[list[Any]] = ROWS) -> list[tuple[str, int, int]]:
    index = _BUILT.get(key := json.dumps(rows)) or _BUILT.setdefault(key, _index(rows))
    return [(i["id"], i["season"], i["episode"])
            for i in map(index.item, index.find(query, keep or (lambda _identity: True)))]


# ----- reading a caption

@pytest.mark.parametrize(("caption", "season", "episode"), [
    ("Dinner Party (S4 E13) I cant breathe", 4, 13),
    ("s04e13 dinner party", 4, 13),
    ("dinner party 4x13", 4, 13),
    ("season 4 episode 13 dinner party", 4, 13),
    ("Dinner Party", None, None),
])
def test_season_and_episode_are_read_in_every_usual_spelling(caption: str, season: int | None,
                                                            episode: int | None) -> None:
    read = read_caption(caption)
    assert (read.season, read.episode) == (season, episode)
    assert read.words[:2] == ("dinner", "party") or read.words[-2:] == ("dinner", "party")


@pytest.mark.parametrize(("caption", "season", "episode"), [
    ("season five episode sixteen felina", 5, 16),
    ("Season Twenty-One Episode 3 felina", 21, 3),
    ("felina episode 16", None, 16),
    ("felina ep. 16", None, 16),
    ("S5 felina", 5, None),
    ("felina series 5 ep 16", 5, 16),
])
def test_spoken_numbers_and_a_lone_season_or_episode_are_read(caption: str, season: int | None,
                                                               episode: int | None) -> None:
    read = read_caption(caption)
    assert (read.season, read.episode) == (season, episode)
    assert read.words == ("felina",), "the season and episode words are not left behind as name words"


def test_emoji_hashtags_mentions_and_links_are_not_words() -> None:
    read = read_caption("Pine Barrens 😭😭 #sopranos @someone https://example.invalid/x lol")
    assert read.words == ("pine", "barrens", "lol")


# ----- finding

def test_an_episode_name_inside_longer_text_finds_its_show() -> None:
    assert _find("Pine Barrens is unhinged lol")[0] == ("tt0000006", 3, 11)
    assert _find("treehouse of horror iv was the best")[0] == ("tt0000001", 5, 5)


def test_season_and_episode_decide_between_shared_names_and_both_are_shown() -> None:
    found = _find("Dinner Party (S4 E13) I cant breathe")
    assert found[0] == ("tt0000004", 4, 13)
    assert ("tt0000005", 1, 4) not in found[:1], "a name two shows share: the season and episode decide"
    found = _find("Dinner Party S1E4")
    assert found[0] == ("tt0000005", 1, 4)
    alone = _find("Dinner Party")
    assert {alone[0][0], alone[1][0]} == {"tt0000004", "tt0000005"}


def test_roman_numerals_and_numbers_are_the_same_word() -> None:
    assert _find("Treehouse of Horror 4")[0] == ("tt0000001", 5, 5)


def test_a_name_without_its_part_number_finds_the_part_the_season_and_episode_name() -> None:
    assert _find("season 5 episode 5 treehouse of horror")[0] == ("tt0000001", 5, 5)
    assert _find("Treehouse of Horror")[0] == ("tt0000001", 2, 3), "without S/E the name itself wins"
    assert ("tt0000001", 5, 5) not in _find("treehouse of horror v"), "another part number is another episode"


def test_a_chapter_prefix_may_be_left_out() -> None:
    assert _find("the siege s2e4 that ending")[0] == ("tt0000008", 2, 4)
    assert _find("chapter 12 the siege")[0] == ("tt0000008", 2, 4)


def test_a_short_name_inside_a_longer_one_is_not_chosen_by_season_and_episode_alone() -> None:
    found = _find("season 5 episode 5 Barbershop Quartet he remembers his old band")
    assert found[0] == ("tt0000001", 5, 1)
    assert ("tt0000007", 5, 5) not in found


def test_spoken_season_and_episode_find_a_one_word_name() -> None:
    assert _find("season five episode sixteen felina")[0] == ("tt0000002", 5, 16)
    assert _find("felina episode 16")[0] == ("tt0000002", 5, 16)


def test_a_number_word_that_is_also_a_common_word_stays_a_word() -> None:
    found = _find("trust no one")
    assert found[0] == ("tt0000010", 1, 3)
    assert ("tt0000009", 2, 25) not in found


def test_a_typo_in_a_long_rare_name_is_forgiven_but_not_in_a_short_one() -> None:
    assert _find("ozymandas")[0] == ("tt0000002", 5, 14)
    assert _find("grilld cheese everywhere") == []


def test_one_short_or_common_name_counts_only_as_the_whole_caption() -> None:
    assert _find("Fly")[0] == ("tt0000002", 3, 10)
    assert _find("a fly landed on my sandwich") == []
    assert _find("uno dos tres") == []


def test_a_show_named_with_season_and_episode_finds_that_episode() -> None:
    assert _find("springfield family 5x05")[0] == ("tt0000001", 5, 5)


def test_a_shows_own_name_never_answers_another_shows_same_named_episode() -> None:
    assert ("tt0000003", 6, 11) not in _find("chemistry teacher")


def test_specials_and_numbered_names_are_no_words_to_find() -> None:
    assert _find("behind the scenes") == []
    assert _find("episode 2") == []


def test_a_show_the_viewer_may_not_see_is_never_answered() -> None:
    found = _find("Dinner Party", keep=lambda identity: identity != "tt0000004")
    assert [f[0] for f in found] == ["tt0000005"]


def test_nonsense_finds_nothing() -> None:
    for caption in ("", "😭😭😭", "#fyp #foryou", "lol this is so me", "the and of", "a" * 400,
                    "season two episode nine lol this is so me", "episode 5 of my life", "s3 was mid"):
        assert _find(caption) == [], caption


# ----- captions as people post them (bugfinder #121): fixed cases that must never regress. Wrong is worse than
# nothing here: with no exact title match the page shows Episodes first.

CAPTION_ROWS: list[list[Any]] = [
    ["tt0000101", "Track Club", "2010–", None, 5, [
        [1, 1, "Fun Run (1)"], [1, 2, "Fun Run (2)"], [2, 1, "Big Heist Part 1"], [2, 2, "Big Heist Part 2"],
        [3, 1, "Hole in One"], [3, 2, "Table for One"], [3, 3, "Escape from Planet X"],
        [3, 4, "Moonbase Saga Episode IV"], [4, 1, "Moonlight Gambit (1)"], [4, 2, "Moonlight Gambit (2)"]]],
    ["tt0000102", "Night Desk", "2001–", None, 5, [[9, 9, "Night Shift"], [2, 22, "Two Cathedrals"]]],
    ["tt0000103", "Ward Nine", "2015–", None, 80, [[1, 1, "Night Shift"]]],
    ["tt0000104", "Time Doctor", "2005–", None, 2, [[3, 10, "Blink"]]],
    ["tt0000105", "City Cops", "2014–", None, 300, [[4, 2, "Don't Blink"]]],
    ["tt0000106", "Rough Lads", "2017–", None, 400, [[2, 3, "Lost in the Woods"]]],
    ["tt0000107", "Mini Saga", "2016", None, 500, [[1, 3, "Part III"]]],
    ["tt0000108", "Agency Boys", "2004–2011", None, 90, [[2, 5, "New York"]]],
    ["tt0000109", "Avatar Land", "2005–2008", None, 70, [[2, 15, "The Tales of Copper Bay"]]],
    ["tt0000110", "Mountain Town", "1997–", None, 15, [[9, 14, "Season Finale"], [3, 7, "The Wren We Are"]]],
    ["tt0000111", "Lawyer Saga", "2015–2022", None, 9, [[2, 5, "Chicanery"]]],
    ["tt0000112", "Island Mystery", "2004–2010", None, 25, [[4, 5, "The Constant"], [5, 3, "The Plant"]]],
    ["tt0000113", "Coffee Friends", "1994–2004", None, 12, [[2, 3, "The One with the Cop"]]],
    ["tt0000114", "Crime City", "2014–2021", None, 600, [[2, 1, "My Life"]]],
    ["tt0000115", "Space Voyage", "1995–2001", None, 20, [[5, 14, "Demon"]]],
    ["tt0000116", "Archer Town", "2012–2020", None, 10, [[3, 9, "The Demon"]]],
    ["tt0000117", "Diner Days", "1990–1996", None, 30, [[1, 7, "Five at Five"], [2, 3, "Part Twenty"]]],
    ["tt0000118", "Lucky Streak", "1984–1992", None, 200, [[8, 14, "Lucky Streak"]]],
    ["tt0000119", "Card Sharks", "1990–1996", None, 50, [[4, 15, "Lucky Streak"]]],
    ["tt0000120", "Retro Shows", "2021", None, 40, [[1, 11, "Here We Go"]]],
    ["tt0000121", "Family Nest", "1982–1989", None, 60, [[3, 2, "Here We Go Again"]]],
    ["tt0000122", "Bay Patrol", "1989–2001", None, 70, [[2, 2, "Here We Go Again"]]],
    ["tt0000123", "Rock Hall", "2008–2012", None, 100, [[1, 4, "Stairway to Heaven"]]],
]
EVERY_ROW = [*ROWS, *CAPTION_ROWS]


def _caption(query: str) -> list[tuple[str, int, int]]:
    return _find(query, rows=EVERY_ROW)


@pytest.mark.parametrize(("caption", "right", "other"), [
    ("fun run part 2", 1, 2), ("fun run pt 2", 1, 2), ("part 2 fun run", 1, 2),
    ("moonlight gambit 2 was so good", 4, 2), ("moonlight gambit part two had me crying", 4, 2)])
def test_a_part_said_beside_the_name_is_that_part_alone(caption: str, right: int, other: int) -> None:
    found = _caption(caption)
    assert found[0] == ("tt0000101", right, other), caption
    assert ("tt0000101", right, 3 - other) not in found, "the other part is no tie"


@pytest.mark.parametrize(("caption", "never"), [
    ("big heist part 3", ("tt0000101", 2, 2)),
    ("big heist part 3", ("tt0000101", 2, 1)),
    ("treehouse of horror part 5", ("tt0000001", 5, 5)),
    ("treehouse of horror part 4 was better", ("tt0000001", 2, 3)),
    ("treehouse of horror pt v", ("tt0000001", 5, 5)),
    ("the siege chapter 13", ("tt0000008", 2, 4)),
    ("chapter thirteen the siege", ("tt0000008", 2, 4)),
    ("chapter 13 the siege", ("tt0000008", 2, 4)),
])
def test_another_part_or_chapter_number_is_never_this_episode(caption: str, never: tuple[str, int, int]) -> None:
    assert never not in _caption(caption), caption


def test_a_part_or_chapter_number_that_fits_finds_it() -> None:
    assert _caption("treehouse of horror part 4 was better")[0] == ("tt0000001", 5, 5)
    assert _caption("the siege chapter 12")[0] == ("tt0000008", 2, 4)
    assert _caption("chapter twelve the siege")[0] == ("tt0000008", 2, 4)


@pytest.mark.parametrize("caption", ["night shift episode one of the best ever", "the night shift season one of my favs",
                                     "night shift episode twenty one of the greats"])
def test_episode_one_of_the_best_is_no_episode_number(caption: str) -> None:
    read = read_caption(caption)
    assert (read.season, read.episode) == (None, None), caption
    found = _caption(caption)  # two shows share the name, so nothing is fine; another show's S1E1 is wrong
    assert ("tt0000103", 1, 1) not in found and found[:1] in ([], [("tt0000102", 9, 9)]), found


def test_episode_one_of_season_two_is_still_read() -> None:
    read = read_caption("episode one of season two")
    assert (read.season, read.episode) == (2, 1)


@pytest.mark.parametrize(("caption", "hit"), [
    ("the episode two cathedrals was perfect", ("tt0000102", 2, 22)),
    ("that episode two cathedrals", ("tt0000102", 2, 22)),
    ("moonbase saga episode 4", ("tt0000101", 3, 4)),
    ("moonbase saga episode iv is peak", ("tt0000101", 3, 4)),
])
def test_a_names_own_numbers_stay_in_the_name(caption: str, hit: tuple[str, int, int]) -> None:
    assert _caption(caption)[:1] == [hit], caption


@pytest.mark.parametrize("caption", [
    "escape from planet earth was so good", "hole in the wall", "set the table for dinner", "table for two please",
])
def test_a_trailing_x_i_or_one_gives_no_loose_hit(caption: str) -> None:
    assert _caption(caption) == [], caption


def test_a_name_ending_in_x_i_or_one_is_found_whole_or_with_its_number() -> None:
    assert _caption("hole in one")[0] == ("tt0000101", 3, 1)
    assert _caption("table for one s3e2")[0] == ("tt0000101", 3, 2)
    assert _caption("escape from planet x is peak")[0] == ("tt0000101", 3, 3)


def test_a_following_i_or_one_is_a_word_not_a_part() -> None:
    assert _caption("moonlight gambit i love this one")[0][:2] == ("tt0000101", 4)
    assert _caption("fun run part one")[0] == ("tt0000101", 1, 1)


def test_a_leading_the_may_be_left_out() -> None:
    assert _caption("tales of copper bay")[0] == ("tt0000109", 2, 15)
    assert _caption("avatar land tales of copper bay")[0] == ("tt0000109", 2, 15)


def test_a_name_said_whole_beats_a_common_phrase_beside_it() -> None:
    assert _caption("the wren we are season finale")[0] == ("tt0000110", 3, 7)


@pytest.mark.parametrize(("caption", "never"), [
    ("blink dont blink weeping angels", ("tt0000105", 4, 2)),
    ("pine barons paulie and chris lost in the woods", ("tt0000106", 2, 3)),
])
def test_a_generic_phrase_never_stands_in_for_the_real_answer(caption: str, never: tuple[str, int, int]) -> None:
    assert never not in _caption(caption)[:1], caption


@pytest.mark.parametrize("caption", ["wait for the end part 3", "the best pizza in new york",
                                     "my cat knocked the glass off the table for no reason"])
def test_a_caption_with_no_episode_in_it_finds_none(caption: str) -> None:
    assert _caption(caption) == [], caption


def test_a_rare_one_word_name_leads_a_longer_caption() -> None:
    assert _caption("chicanery he defecated through a sunroof")[0] == ("tt0000111", 2, 5)


@pytest.mark.parametrize(("caption", "hit"), [
    ("the constant is the best one desmond and penny", ("tt0000112", 4, 5)),
    ("rewatching the one with the cop tonight", ("tt0000113", 2, 3)),
])
def test_a_rare_long_word_or_a_long_name_inside_other_words_is_found(caption: str, hit: tuple[str, int, int]) -> None:
    assert _caption(caption)[0] == hit, caption


@pytest.mark.parametrize("caption", ["my cat knocked over the plant again", "season 2 episode 7 of my life lol"])
def test_a_short_word_or_a_name_among_other_words_is_no_answer(caption: str) -> None:
    assert _caption(caption) == [], caption


def test_a_name_said_whole_beats_the_same_name_with_a_the() -> None:
    assert _caption("demon")[0] == ("tt0000115", 5, 14)


@pytest.mark.parametrize(("caption", "hit"), [("five at five", ("tt0000117", 1, 7)),
                                              ("part twenty", ("tt0000117", 2, 3))])
def test_a_name_of_number_words_said_whole_is_found(caption: str, hit: tuple[str, int, int]) -> None:
    assert _caption(caption)[:1] == [hit], caption


def test_an_episode_named_like_its_own_show_beats_another_shows_episode_of_that_name() -> None:
    assert _caption("lucky streak")[0] == ("tt0000118", 8, 14)


def test_a_shorter_name_inside_the_longer_name_said_is_no_answer() -> None:
    assert ("tt0000120", 1, 11) not in _caption("here we go again this scene is everything")


def test_a_weighty_name_that_starts_the_caption_is_found() -> None:
    assert _caption("stairway to heaven made me cry")[0] == ("tt0000123", 1, 4)


# ----- the file

def test_the_index_survives_a_restart_and_works_offline(tmp_path: Path) -> None:
    path = tmp_path / "cache" / episodeindex.FILE_NAME
    first = EpisodeIndex(path)
    first.write(ROWS, 1234.0)
    again = EpisodeIndex(path)
    assert not again.ready
    again.load()
    assert again.ready and again.built_at == 1234.0
    assert len(again.built.names) == len(build_index(ROWS).names)
    assert not (tmp_path / "cache" / (episodeindex.FILE_NAME + ".part")).exists()


def test_a_broken_or_old_file_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / episodeindex.FILE_NAME
    path.write_bytes(b"not gzip")
    broken = EpisodeIndex(path)
    broken.load()
    assert not broken.ready
    import gzip
    with gzip.open(path, "wt") as handle:
        json.dump({"v": 0, "shows": ROWS}, handle)
    old = EpisodeIndex(path)
    old.load()
    assert not old.ready


def test_a_later_field_needs_no_new_file_version(tmp_path: Path) -> None:
    """The second PR's summaries go after today's fields, on a show row or an episode row; this reader skips them."""
    later = [[*row[:5], [[*item, "an episode's summary"] for item in row[5]], "a show's summary"] for row in ROWS]
    path = tmp_path / episodeindex.FILE_NAME
    EpisodeIndex(path).write(later, 1.0)
    index = EpisodeIndex(path)
    index.load()
    assert index.ready
    assert index.built.names == build_index(ROWS).names


# ----- the build

def _fake_cinemeta(seen: list[str], shows: dict[str, dict[str, Any]], up: bool = True, *,
                   pages_down_from: int | None = None, status: dict[str, int] | None = None) -> httpx.AsyncClient:
    """Every show on the first list page; ``pages_down_from``: list pages from that skip on fail (503); ``status``: a
    show's details answer that status instead."""
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if not up:
            return httpx.Response(503)
        path = request.url.path
        if "/catalog/series/top/skip=" in path:
            skip = int(path.rsplit("=", 1)[1].removesuffix(".json"))
            if pages_down_from is not None and skip >= pages_down_from:
                return httpx.Response(503)
            metas = [{"id": i, **({"genres": ["Adult"]} if s.get("adult") else {})} for i, s in shows.items()]
            return httpx.Response(200, json={"metas": metas if skip == 0 else []})
        identity = path.rsplit("/", 1)[1].removesuffix(".json")
        if status and identity in status:
            return httpx.Response(status[identity])
        if identity not in shows:
            return httpx.Response(404)
        return httpx.Response(200, json={"meta": shows[identity]})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _meta(name: str, episodes: list[tuple[int, int, str]], **more: Any) -> dict[str, Any]:
    return {"name": name, "releaseInfo": "2001–", "videos": [
        {"season": s, "episode": e, "name": n} for s, e, n in episodes], **more}


def test_the_build_asks_for_list_pages_and_show_details_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(episodeindex, "PAUSE", 0)
    shows = {"tt0000011": _meta("Island Mystery", [(4, 5, "The Constant")]),
             "tt0000012": _meta("Grown Up Show", [(1, 1, "Something Adult Only")], adult=True,
                                genres=["Adult"]),
             "tt0000013": _meta("Library Show", [(2, 3, "Kept In The Library")]),
             FILLER[0]: _meta(FILLER[1], [tuple(e) for e in FILLER[5]])}
    seen: list[str] = []
    index = EpisodeIndex(tmp_path / episodeindex.FILE_NAME)

    async def go() -> list[bool]:
        async with _fake_cinemeta(seen, {k: v for k, v in shows.items() if k != "tt0000013"}) as http:
            ok = await index.build(http, ["tt0000013"], popular=100)
            assert index.library_shows(["tt0000013"]) == [], "Cinemeta said no such show: not asked again every hour"
        async with _fake_cinemeta(seen, shows) as http:
            await index.add(http, index.library_shows(["tt0000013"]))
            assert "tt0000013" not in {s.id for s in index.built.shows}
            return [ok, await index.build(http, ["tt0000013"], popular=100)]

    assert asyncio.run(go()) == [True, True]
    assert all("/catalog/series/top/skip=" in u or "/meta/series/tt" in u for u in seen), seen
    assert not any("tt0000012" in u for u in seen), "an adult show in the list: never even fetched"
    assert sum("tt0000013" in u for u in seen) == 2, "the library show: tried in the build, again in the next build"
    ids = {s.id for s in index.built.shows}
    assert ids == {"tt0000011", "tt0000013", FILLER[0]}
    assert (tmp_path / episodeindex.FILE_NAME).exists()
    assert [index.item(h)["name"] for h in index.find("the constant", lambda _i: True)] == ["The Constant"]


def test_an_offline_rebuild_keeps_the_index_it_had(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(episodeindex, "PAUSE", 0)
    index = _index()
    index.path = tmp_path / episodeindex.FILE_NAME
    before = len(index.built.names)

    async def go() -> bool:
        async with _fake_cinemeta([], {}, up=False) as http:
            return await index.build(http, ["tt0000001"], popular=100)

    assert asyncio.run(go()) is False
    assert len(index.built.names) == before and index.ready


def _many(count: int, first: int = 100) -> dict[str, dict[str, Any]]:
    return {f"tt{first + n:07d}": _meta(f"Show Number {n}", [(1, 1, f"Rare Name Zq{n}")]) for n in range(count)}


def _build(index: EpisodeIndex, seen: list[str], shows: dict[str, dict[str, Any]], library: list[str] | None = None,
           popular: int = 100, **fake: Any) -> bool:
    async def go() -> bool:
        async with _fake_cinemeta(seen, shows, **fake) as http:
            return await index.build(http, library or [], popular=popular)

    return asyncio.run(go())


def test_a_short_first_build_is_used_but_built_again_soon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A list page failed: the shows it got beat none, but its time stays 0, so run() builds again after RETRY."""
    monkeypatch.setattr(episodeindex, "PAUSE", 0)
    index = EpisodeIndex(tmp_path / episodeindex.FILE_NAME)
    assert _build(index, [], _many(20), pages_down_from=episodeindex.PAGE) is False
    assert index.ready and len(index.built.shows) == 20 and index.built_at == 0.0
    # Built again, whole: its own time now, and kept REFRESH.
    assert _build(index, [], _many(30)) is True
    assert len(index.built.shows) == 30 and index.built_at > 0


def test_a_short_build_never_replaces_a_bigger_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(episodeindex, "PAUSE", 0)
    index = EpisodeIndex(tmp_path / episodeindex.FILE_NAME)
    assert _build(index, [], _many(30)) is True
    at = index.built_at
    assert _build(index, [], _many(30), pages_down_from=episodeindex.PAGE) is False, "as many shows, but short"
    assert index.built_at == at
    assert _build(index, [], _many(10)) is False, "a third of what it had"
    assert len(index.built.shows) == 30 and index.built_at == at


@pytest.mark.parametrize(("status", "most"), [(429, episodeindex.AT_ONCE),
                                              (503, episodeindex.GIVE_UP + episodeindex.AT_ONCE)])
def test_a_busy_cinemeta_ends_the_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int,
                                       most: int) -> None:
    """A 429 ends a pass at once, GIVE_UP failures in a row too: the other ~200 shows aren't sent."""
    monkeypatch.setattr(episodeindex, "PAUSE", 0)
    shows = _many(200)
    seen: list[str] = []
    index = EpisodeIndex(tmp_path / episodeindex.FILE_NAME)
    assert _build(index, seen, shows, popular=50, status=dict.fromkeys(shows, status)) is False
    asked = sum("/meta/series/" in u for u in seen)
    assert 1 <= asked <= most, asked
    assert not index.ready


def test_a_show_the_index_cant_keep_is_not_fetched_every_hour(tmp_path: Path,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """Adult, no name, no such id or not an id: refused until the next full build. No answer: tried again."""
    monkeypatch.setattr(episodeindex, "PAUSE", 0)
    shows = {**_many(4), "tt0000041": _meta("Grown Up Show", [(1, 1, "Adult Only")], genres=["Adult"]),
             "tt0000042": _meta("", [(1, 1, "No Show Name")]), "tt0000043": _meta("Back Later", [(1, 1, "Later")])}
    library = ["tt0000041", "tt0000042", "tt0000044", "not-an-id", "tt0000043"]
    listed = {k: v for k, v in shows.items() if k.startswith("tt00001")}
    seen: list[str] = []
    index = EpisodeIndex(tmp_path / episodeindex.FILE_NAME)
    assert _build(index, seen, listed) is True

    async def hour(**fake: Any) -> list[str]:
        async with _fake_cinemeta(seen, shows, **fake) as http:
            missing = index.library_shows(library)
            await index.add(http, missing)
            return missing

    assert asyncio.run(hour(status={"tt0000043": 503})) == library
    assert asyncio.run(hour()) == ["tt0000043"], "only the show that got no answer is asked again"
    assert asyncio.run(hour()) == []
    assert "tt0000043" in {s.id for s in index.built.shows}
    for identity in ("tt0000041", "tt0000042", "tt0000044"):
        assert sum(identity in u for u in seen) == 1, identity
    assert _build(index, seen, shows, library=library) is True
    assert sum("tt0000041" in u for u in seen) == 2, "a full build asks again"
    assert "tt0000043" in {s.id for s in index.built.shows}


# ----- one answer, one index (desk #902 R1)

def test_a_rebuild_swapped_in_mid_answer_never_mixes_two_indexes() -> None:
    index = _index()
    other = build_index([["tt0000077", "Other Show", "2001", None, 1, [[9, 9, "Other Name"]]]])

    def keep(_identity: str) -> bool:
        index.built = other  # a rebuild lands while the worker thread is finding
        return True

    items = index.answer("Dinner Party (S4 E13)", keep)
    assert (items[0]["id"], items[0]["season"], items[0]["episode"]) == ("tt0000004", 4, 13)
    assert {i["name"] for i in items} == {"Dinner Party"}


def test_the_route_reads_each_hit_from_the_index_it_was_found_in(authed: TestClient, kid: TestClient,  # noqa: F811
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's failure: a hit's number read in a newer index lands on a show ``keep`` never checked (a Kids profile
    sees a forbidden show) or past its end (a 500)."""
    _serve(authed, [[KIDS_SHOW, "Kids Show", "2010", None, 1, [[1, 1, "Dinner Party"]]]])
    index: EpisodeIndex = authed.app.state.cs._episodes  # type: ignore[attr-defined]
    swaps = iter([build_index([[ADULT_SHOW, "Adult Show", "2010", None, 1, [[1, 1, "Dinner Party"]]], FILLER]),
                  build_index([])])

    def find(*args: Any, **kwargs: Any) -> list[Any]:
        hits = EpisodeIndex.find(index, *args, **kwargs)
        index.built = next(swaps)  # swapped in after the hits were found, before they are read
        return hits

    monkeypatch.setattr(index, "find", find)
    for viewer in (kid, authed):
        answer = viewer.get("/api/entertainment/episodes", params={"q": "Dinner Party"})
        assert answer.status_code == 200
        assert [i["id"] for i in answer.json()["items"]] == [KIDS_SHOW]
        index.built = build_index([[KIDS_SHOW, "Kids Show", "2010", None, 1, [[1, 1, "Dinner Party"]]], FILLER])


# ----- the route

def _serve(client: TestClient, rows: list[list[Any]] = ROWS) -> None:
    state = client.app.state.cs  # type: ignore[attr-defined]
    state._episodes = _index(rows)


def test_the_route_answers_from_memory_and_nothing_leaves_the_server(authed: TestClient, upstream: Any) -> None:
    _serve(authed)
    upstream.requests.clear()
    answer = authed.get("/api/entertainment/episodes", params={"q": "Dinner Party (S4 E13) I cant breathe"})
    assert answer.status_code == 200
    body = answer.json()
    assert body["ready"] is True
    first = body["items"][0]
    assert {k: first[k] for k in ("id", "kind", "season", "episode", "name", "se")} == {
        "id": "tt0000004", "kind": "series", "season": 4, "episode": 13, "name": "Dinner Party", "se": True}
    assert first["title"] == "Paper Company"
    assert upstream.requests == [], "a search sends nothing out"


def test_before_the_first_build_the_route_answers_at_once_with_nothing(authed: TestClient) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    state._episodes = EpisodeIndex(None)
    assert authed.get("/api/entertainment/episodes", params={"q": "Pine Barrens"}).json() == {
        "items": [], "ready": False}


def test_the_route_follows_the_viewers_ratings(authed: TestClient, kid: TestClient) -> None:  # noqa: F811
    rows = [[KIDS_SHOW, "Kids Show", "2010", None, 1, [[1, 1, "Dinner Party"]]],
            [ADULT_SHOW, "Adult Show", "2010", None, 2, [[4, 13, "Dinner Party"]]],
            ["tt0000099", "Unrated Show", "2010", None, 3, [[2, 2, "Dinner Party"]]]]
    _serve(authed, rows)
    for caption in ("Dinner Party", "Dinner Party S4E13"):
        items = kid.get("/api/entertainment/episodes", params={"q": caption}).json()["items"]
        assert [i["id"] for i in items] == [KIDS_SHOW], caption
    everyone = authed.get("/api/entertainment/episodes", params={"q": "Dinner Party"}).json()["items"]
    assert {i["id"] for i in everyone} == {KIDS_SHOW, ADULT_SHOW, "tt0000099"}


def test_the_off_switch(make_client: Any, settings: Any) -> None:
    from tests.conftest import login

    off = make_client(settings.model_copy(update={"episode_search": False}))
    login(off)
    off.app.state.cs._episodes = _index()  # type: ignore[attr-defined]
    assert off.get("/api/entertainment/episodes", params={"q": "Pine Barrens"}).json() == {
        "items": [], "ready": False}


def test_the_switch_is_on_by_default_and_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import Settings

    assert Settings.model_fields["episode_search"].default is True
    monkeypatch.setenv("CLEARSTREAM_EPISODE_SEARCH", "false")
    assert Settings(admin_username="admin", admin_password_hash="x").episode_search is False  # type: ignore[call-arg]
