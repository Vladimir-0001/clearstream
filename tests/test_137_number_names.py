"""#137 (docs/COLD-SEARCH.md "Episodes named only by their number"): a show whose episodes have no real names on
Cinemeta ("Episode 6") was found by name but never by season and episode: "show s2e6" showed nothing, while the same
words found a show whose episodes have names. The index left those episodes out entirely, and so did the file it
writes back after a library show is added. They are now kept, reachable by number only. Names here are made up."""

from __future__ import annotations

import asyncio
import gzip
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import episodeindex
from app.episodeindex import EpisodeIndex, build_index
from tests.test_cold_search import _find

NUMBERED: list[list[Any]] = [
    ["tt0000137", "Pocket Diary", "2016–2019", None, 70, [
        [1, 1, "Episode 1"], [1, 2, "Episode 2"], [1, 6, "Episode 6"], [2, 1, "Episode #2.1"], [2, 6, "Episode 6"],
        [0, 1, "Episode 1"]]],
    ["tt0000138", "Moor Razors", "2013–2022", None, 80, [
        [1, 1, "Episode 1.1"], [1, 2, "Episode 1.2"], [1, 6, "TBA"], [2, 1, "The Real Name"]]],
    ["tt0000002", "Chemistry Teacher", "2008–2013", None, 1, [[5, 14, "Ozymandias"], [1, 1, "Pilot"]]],
]


@pytest.mark.parametrize(("caption", "hit"), [
    ("pocket diary s2e6", ("tt0000137", 2, 6)),
    ("pocket diary 2x06", ("tt0000137", 2, 6)),
    ("pocket diary season 2 episode 6", ("tt0000137", 2, 6)),
    ("that pocket diary s2e6 scene omg", ("tt0000137", 2, 6)),
    ("moor razors season 1 episode 1", ("tt0000138", 1, 1)),
    ("omg moor razors season 1 episode 1 is so good", ("tt0000138", 1, 1)),
    ("moor razors s1e1 tommy", ("tt0000138", 1, 1)),
    ("moor razors s1e6", ("tt0000138", 1, 6)),
    ("chemistry teacher s5e14", ("tt0000002", 5, 14)),
])
def test_137_a_show_named_with_season_and_episode_finds_a_number_named_episode(caption: str, hit: Any) -> None:
    """Fails before: nothing for the first eight, as the episodes weren't in the index."""
    assert _find(caption, rows=NUMBERED)[:1] == [hit]


def test_137_premiere_and_finale_reach_them_too() -> None:
    assert _find("pocket diary season 1 premiere", rows=NUMBERED)[:1] == [("tt0000137", 1, 1)]
    assert _find("pocket diary season 1 finale", rows=NUMBERED)[:1] == [("tt0000137", 1, 6)]
    assert _find("pocket diary series finale", rows=NUMBERED)[:1] == [("tt0000137", 2, 6)]


@pytest.mark.parametrize("caption", [
    "pocket diary", "episode 6", "episode 1", "tba", "pocket diary s9e1", "pocket diary s0e1", "s2e6",
])
def test_137_their_number_names_are_no_words_to_find(caption: str) -> None:
    """The show alone, its "Episode 6" said bare, a number it doesn't have, a special: no episode."""
    assert _find(caption, rows=NUMBERED) == []


def test_137_a_named_episode_keeps_its_place_and_its_name() -> None:
    assert _find("the real name", rows=NUMBERED)[:1] == [("tt0000138", 2, 1)]
    built = build_index(NUMBERED)
    assert built.named == 3 and len(built.names) == 11, "named first, eight by number after, the special left out"
    diary = [show.id for show in built.shows].index("tt0000137")
    assert built.names[built.at[(diary, 2, 6)]] == "Episode 6" and (diary, 0, 1) not in built.at


def test_137_the_file_keeps_them_after_a_rewrite(tmp_path: Path) -> None:
    """``rows`` is what a library add writes back: before, every "Episode 6" was dropped from the file for good."""
    first = EpisodeIndex(tmp_path / episodeindex.FILE_NAME)
    first.write(NUMBERED, 1.0)
    first.load()
    again = EpisodeIndex(tmp_path / "again.json.gz")
    again.write(first.rows(), 1.0)
    again.load()
    kept = {(row[0], s, e) for row in again.rows() for s, e, _name in row[5]}
    assert ("tt0000137", 2, 6) in kept and ("tt0000138", 1, 1) in kept and len(kept) == 11


# ----- an index file written before the fix (the one a server already holds): built again once, while nobody watches

def _old_file(path: Path, built: float, without: str = "") -> None:
    """What an app before #137 left: v 1, no form, and no "Episode 6" (its rewrite after a library add dropped them)."""
    rows = [[*row[:5], [e for e in row[5] if not episodeindex._PLACEHOLDER.match(e[2].lower())]] for row in NUMBERED
            if row[0] != without]
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump({"v": 1, "built": built, "shows": rows}, handle)


def _state(http: Any) -> Any:
    return SimpleNamespace(entertainment=SimpleNamespace(http=http))


def _cinemeta(seen: list[str]) -> httpx.AsyncClient:
    metas = {row[0]: {"name": row[1], "releaseInfo": row[2], "videos": [
        {"season": s, "episode": e, "name": n} for s, e, n in row[5]]} for row in NUMBERED}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if "/catalog/series/top/skip=" in request.url.path:
            first = request.url.path.endswith("skip=0.json")
            return httpx.Response(200, json={"metas": [{"id": i} for i in metas] if first else []})
        return httpx.Response(200, json={"meta": metas[request.url.path.rsplit("/", 1)[1].removesuffix(".json")]})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_137_an_old_file_answers_at_once_and_is_built_again_once_nobody_watches(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: a file built an hour ago was kept for REFRESH (7 days) and "s2e6" found nothing all that time."""
    monkeypatch.setattr(episodeindex, "PAUSE", 0)
    monkeypatch.setattr(episodeindex, "_library_shows", lambda _state: [])
    watching = [True]
    monkeypatch.setattr(episodeindex, "_watching", lambda _state: watching[0])
    path = tmp_path / episodeindex.FILE_NAME
    _old_file(path, time.time() - 3600)
    index = EpisodeIndex(path)
    index.load()
    keep = lambda _i: True  # noqa: E731
    assert index.ready and [index.item(h)["name"] for h in index.find("chemistry teacher s5e14", keep)][:1] \
        == ["Ozymandias"], "the old file answers at once"
    assert index.find("pocket diary s2e6", keep) == [], "the old file has no Episode 6 to find"
    seen: list[str] = []

    async def go() -> list[float]:
        async with _cinemeta(seen) as http:
            waits = [await index.one_pass(_state(http))]
            assert seen == [], "someone watches: nothing fetched, the old index answers"
            watching[0] = False
            waits.append(await index.one_pass(_state(http)))
            waits.append(await index.one_pass(_state(http)))
            return waits

    assert asyncio.run(go()) == [episodeindex.WATCH_WAIT, episodeindex.LIBRARY_EVERY, episodeindex.LIBRARY_EVERY]
    assert sum("/meta/series/" in u for u in seen) == 3, "built once, not again on the next pass"
    assert [(index.item(h)["season"], index.item(h)["episode"]) for h in index.find("pocket diary s2e6", keep)][:1] \
        == [(2, 6)]
    again = EpisodeIndex(path)
    again.load()
    assert again.form == episodeindex.FORM and time.time() - again.built_at < 60, "the file now says what it holds"
    assert again.find("pocket diary s2e6", keep)


def test_137_a_library_add_keeps_an_old_file_due(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An add rewrites the old index's own rows: still without "Episode 6", so the file stays due for its build."""
    monkeypatch.setattr(episodeindex, "PAUSE", 0)
    path = tmp_path / episodeindex.FILE_NAME
    _old_file(path, time.time() - 3600, without="tt0000002")  # a library show it doesn't hold yet
    index = EpisodeIndex(path)
    index.load()

    async def go() -> None:
        async with _cinemeta([]) as http:
            await index.add(http, ["tt0000002"])

    asyncio.run(go())
    assert "tt0000002" in {s.id for s in index.built.shows}
    again = EpisodeIndex(path)
    again.load()
    assert again.form == 1 and again.built_at == 0.0


def test_137_a_current_file_is_not_built_again_early(tmp_path: Path) -> None:
    path = tmp_path / episodeindex.FILE_NAME
    EpisodeIndex(path).write(NUMBERED, 1234.0)
    index = EpisodeIndex(path)
    index.load()
    assert index.form == episodeindex.FORM and index.built_at == 1234.0
