"""Day 10 review fixes, server (docs/STREAMING.md "Day 10: server", docs/EPISODES.md "Day 10: resuming a show").

4. P3: ``start_hls`` checked the last-slot rule (``leaves_encode_slot``) for an optional ``low`` only after
   ``_make_account_room`` and ``_make_room`` had stopped other screens. When another start got in after
   ``low_refused``, the ``low`` was refused (the copy plays) but an idle encode of another account, or another screen
   of the same account, had been stopped for nothing (the day-3 pattern). The dry run now checks it before anyone is
   stopped; the check in the step that takes the slot stays.
5. P3: ``GET /api/playback`` described every finished episode (up to 500) through the per-title cache, so after a
   restart or every ``display.CACHE_SECONDS`` it could make up to 500 catalog lookups. The finished ones are now
   grouped by show (``file_identity``'s name and year) and one per show is described. The answer is the same.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import display, transcode
from tests.test_d8_server import COPY, _held, nvenc  # noqa: F401 - shared fixtures
from tests.test_d10_resume import EPISODE, _watch

# ----- 4. an optional low refused in the dry run stops nobody


class _Started(Exception):
    """Raised where the encoder chain is chosen: the room step is behind the start."""


def _start_low(tmp_path: Path, account: str, signin: str) -> None:
    asyncio.run(transcode.start_hls(tmp_path / "film.mkv", transcode.low_plan(COPY), 0.0, 0, tmp_path / "hls", 1,
                                    account=account, signin=signin))


@pytest.mark.usefixtures("fresh_playback", "nvenc")
def test_a_low_refused_for_the_last_slot_stops_no_idle_encode_first(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 3)
    # low_refused passed; then the two TVs started (another start got in): the cap is full with an idle encode.
    _held("dad", "tv"), _held("kid", "tv")
    idle = _held("guest", "laptop", playing=False)
    with pytest.raises(transcode.NoFreeGpu, match="kept for a screen"):
        _start_low(tmp_path, "ellis", "phone")
    assert idle.id in transcode._hls, "before: the idle encode was stopped, then the low refused anyway"
    assert idle.id not in transcode._stopped
    assert not transcode._starting and not transcode._starting_by


@pytest.mark.usefixtures("fresh_playback", "nvenc")
def test_a_low_refused_for_the_last_slot_stops_none_of_its_account_s_screens(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 4)
    _held("dad", "tv"), _held("kid", "tv")
    tablet, laptop = _held("ellis", "tablet"), _held("ellis", "laptop")  # the account's two places, both watched
    with pytest.raises(transcode.NoFreeGpu, match="kept for a screen"):
        _start_low(tmp_path, "ellis", "phone")
    assert {tablet.id, laptop.id} <= set(transcode._hls), "before: ellis's tablet was stopped for nothing"
    assert tablet.id not in transcode._stopped


@pytest.mark.usefixtures("fresh_playback", "nvenc")
def test_a_low_that_fits_still_makes_room_as_before(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 4)
    _held("dad", "tv"), _held("kid", "tv")
    old, newer = _held("guest", "laptop", playing=False), _held("guest", "desk", playing=False)
    newer.last_access = old.last_access + 1  # the least recently used idle encode goes first

    async def chain(_info: dict[str, Any], _path: Any = None) -> list[str]:  # day 11: and the film (skip-cuda mark)
        raise _Started

    monkeypatch.setattr(transcode, "encoders", chain)
    with pytest.raises(_Started):  # the dry run let it through: after the stop one slot is still left
        _start_low(tmp_path, "ellis", "phone")
    assert old.id not in transcode._hls and newer.id in transcode._hls
    # And the screen's own watched session counts as free in the dry run, as in low_refused (its new start replaces
    # it): two other re-encodes and this phone's own leave a slot after the low.
    transcode._hls.clear()
    _held("dad", "tv"), _held("kid", "tv"), _held("ellis", "phone")
    with pytest.raises(_Started):
        _start_low(tmp_path, "ellis", "phone")


# ----- 5. Continue watching describes one finished episode per show


def _library(client: TestClient, media_root: Path) -> dict[str, int]:
    """Three shows with many episodes (one with a special), and a film."""
    files = [f"Long Show/Season {s:02d}/Long Show S{s:02d}E{e:02d}.mkv" for s in (1, 2) for e in range(1, 13)]
    files += [f"Other Show (2019)/Other Show (2019) S01E{e:02d}.mkv" for e in range(1, 9)]
    files += ["Other Show (2019)/Other Show (2019) S00E01.mkv"]  # a special: its own card, never a show's finish
    files += [f"Third Show/Third Show S01E{e:02d}.mkv" for e in range(1, 6)]
    files += ["Some Film (2020)/Some Film (2020).mkv"]
    for rel in files:
        path = media_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    client.app.state.cs.indexer.scan()
    ids: dict[str, int] = {}
    for q in ("Long Show", "Other Show", "Third Show", "Some Film"):
        for item in client.get("/api/media", params={"q": q, "page_size": 100}).json()["items"]:
            ids[item["rel_path"].rsplit("/", 1)[-1].removesuffix(".mkv")] = item["id"]
    assert len(ids) == len(files), ids
    return ids


# What dc973e1 answered for the history below (each card's file, position, duration and display), read on that tree.
def _shown(title: str, subtitle: str, kind: str, season: int | None, episode: int | None) -> dict[str, Any]:
    return {"backdrop": None, "episode": episode, "kind": kind, "poster": None, "season": season,
            "subtitle": subtitle, "title": title, "title_id": None}


EXPECTED = [
    ("Other Show (2019) S00E01", 60.0, EPISODE, _shown("Other Show", "S0 E1", "series", 0, 1)),  # day-15 form
    ("Third Show S01E02", 50.0, EPISODE, _shown("Third Show", "S1 E2", "series", 1, 2)),
    ("Some Film (2020)", 600.0, 5400.0, _shown("Some Film", "2020", "movie", None, None)),
]


def test_continue_watching_describes_one_finished_episode_per_show(authed: TestClient, media_root: Path,
                                                                   monkeypatch) -> None:
    ids = _library(authed, media_root)
    minutes = 400.0
    # Long Show: a part-watched S1 E3 long ago, then 20 episodes to the end: no card.
    _watch(authed, ids["Long Show S01E03"], 60, minutes)
    for s, e in [(1, e) for e in range(4, 13)] + [(2, e) for e in range(1, 12)]:
        minutes -= 5
        _watch(authed, ids[f"Long Show S{s:02d}E{e:02d}"], EPISODE, minutes)
    # Other Show: E1-E8 to the end, then the special part-watched (its own card).
    for e in range(1, 9):
        minutes -= 5
        _watch(authed, ids[f"Other Show (2019) S01E{e:02d}"], EPISODE, minutes)
    _watch(authed, ids["Some Film (2020)"], 600, 30, duration=5400)
    # Third Show: E1 finished before E2 was part-watched: E2's card.
    _watch(authed, ids["Third Show S01E01"], EPISODE, 25)
    _watch(authed, ids["Third Show S01E02"], 50, 20)
    _watch(authed, ids["Other Show (2019) S00E01"], 60, 10)

    display._cache.clear()  # after a restart, or once CACHE_SECONDS passed
    described: list[str] = []
    real = display.describe

    async def counting(state: Any, row: Any, cached: Any = None) -> dict[str, Any]:
        described.append(str(dict(row)["rel_path"]))
        return await real(state, row, cached)

    monkeypatch.setattr(display, "describe", counting)
    cards = authed.get("/api/playback").json()
    # Day 16 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): Long Show's card is its next episode,
    # S2 E12 at 0:00, ordered by S2 E11's finish; Other Show's E8 is its last file: nothing next.
    assert [(c["media"]["rel_path"].rsplit("/", 1)[-1].removesuffix(".mkv"), c["position"], c["duration"],
             c["display"]) for c in cards] == [
        *EXPECTED, ("Long Show S02E12", 0.0, EPISODE, _shown("Long Show", "S2 E12", "series", 2, 12))]
    # The 4 rows read as in progress (Long Show S1 E3 among them), and one finished episode per show: 3 (was 29). Day
    # 16: and the one next episode. Day 22 (docs/FRONTEND-PERFORMANCE.md "Day 22: speed budgets", item 3): ``warm()``
    # describes the same rows while qBittorrent answers and the cards reuse its cache, so distinct rows are counted.
    assert len(set(described)) == 4 + 3 + 1, (len(described), described)
