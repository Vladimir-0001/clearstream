"""Day 21, "the download, shown honestly" (docs/STREAMING.md "Day 21: the download, shown honestly").

1. playback-info's ``downloading`` says the torrent's speed and whether its pieces land (``speed``, ``arriving``), so
   the player's words at the end of what has downloaded can tell a slow piece holding the start from nothing arriving.
2. (The player's half is tests/d21_player.cjs.)
3. The title page's "slower than the film" (the availability answer's ``smooth``) is judged by the file's probed
   rate, not the catalog's runtime: a 4:30 file of 70 MB with a 142 min catalog runtime always looked fast enough.
4. An access line says ``held_ms``, the part of ``duration_ms`` a request was held on purpose (Play's availability
   long poll), so triage stops reading held requests as slow work.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import middleware, partial, transcode, watch
from app.routers import media
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

HASH = "c" * 40

# ----- 1. playback-info's speed and arriving


@pytest.fixture
def downloading(mkv_client, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """The film's playback-info as for a file a download still writes, half its start on disk. ``look["pieces"]``:
    the torrent's piece map; ``look["torrents"]``: qBittorrent's list (an exception: it doesn't answer)."""
    client, mid = mkv_client
    pf = partial.PartialFile(HASH, 0, Path("/x.mkv"), 1 << 30, 0, 1 << 20)
    look: dict[str, Any] = {"pieces": [2] * 10 + [0] * 10, "torrents": [{"hash": HASH.upper(), "dlspeed": 850_000}]}

    async def source(_state: Any, _path: Path, _row: Any, *, playing: bool = True) -> tuple[str, str, partial.PartialFile]:
        return "http://127.0.0.1:1/gate", "gate-key-d21", pf

    class Pieces:
        async def get(self, info_hash: str, first_piece: int = 0, max_age: float = partial.PIECES_TTL) -> list[int]:
            return look["pieces"]

        def frozen(self) -> bool:  # day 22 (partial.Pieces.frozen): qBittorrent answers here
            return False

    async def torrents(category: str | None = None) -> list[dict[str, Any]]:
        await asyncio.sleep(look.get("slow", 0))
        if isinstance(look["torrents"], Exception):
            raise look["torrents"]
        return look["torrents"]

    def readiness(pf: partial.PartialFile, pieces: list[int], speed: float | None = None, *, engine: bool = False,
                  peers: int | None = None, seeds: int | None = None, warm_grace: bool = False,
                  fast_speed: float | None = partial.SAME_SPEED, full_cache: bool = False) -> dict[str, Any]:
        assert full_cache
        return {"ready": True, "head_bytes": pf.size // 2, "head_fraction": 0.5, "index_ready": True,
                "need_bytes": 1, "probe_ready": True}

    state = client.app.state.cs  # type: ignore[attr-defined]
    monkeypatch.setattr(media, "_partial_source", source)
    monkeypatch.setattr(partial, "gate_for", lambda _state: type("G", (), {"pieces": Pieces()})())
    monkeypatch.setattr(partial, "readiness", readiness)
    monkeypatch.setattr(state.qbit, "torrents", torrents)
    state._download_looks = {}

    def ask() -> dict[str, Any]:
        got = client.get(f"/api/media/{mid}/playback-info")
        assert got.status_code == 200, got.text
        return got.json()

    def age(seconds: float) -> None:
        """Every earlier look at the torrent happened ``seconds`` earlier than it did."""
        looks = state._download_looks
        for key in [k for k in looks if k[1] == HASH]:  # day 27: each viewer's own looks, by (account, hash)
            looks[key] = [(at - seconds, n) for at, n in looks[key]]

    return ask, look, age


def test_playback_info_says_the_torrents_speed_and_whether_pieces_land(downloading) -> None:
    """Fails before (``downloading`` was ``fraction`` and ``playable_seconds`` only), passes after."""
    ask, look, age = downloading
    first = ask()["downloading"]
    assert first["fraction"] == 0.5 and first["playable_seconds"] == 1234.5 * 0.5, "the day-20 fields are as before"
    assert first["speed"] == 850_000
    assert first["arriving"] is None, "no earlier look: not known"
    assert ask()["downloading"]["arriving"] is None, "a look a moment ago says nothing (ARRIVING_MIN_S)"
    age(10)
    look["pieces"] = [2] * 10 + [2] + [0] * 9  # one more piece landed (behind a slow one, or at the front)
    assert ask()["downloading"]["arriving"] is True
    age(10)
    look["torrents"] = [{"hash": HASH, "dlspeed": 0}]
    got = ask()["downloading"]
    assert got["arriving"] is False and got["speed"] == 0, "nothing arriving: no piece in 10 s, qBittorrent says 0"
    age(media.ARRIVING_KEEP_S + 1)
    assert ask()["downloading"]["arriving"] is None, "looks older than ARRIVING_KEEP_S are forgotten"


def test_playback_info_without_a_torrent_list_still_answers_with_the_speed_unknown(downloading) -> None:
    ask, look, _age = downloading
    from app.qbit import QbitUnavailable

    look["torrents"] = QbitUnavailable("qBittorrent is unavailable")
    got = ask()
    assert got["mode"] == "remux" and got["downloading"]["speed"] is None
    look["torrents"] = [{"hash": "d" * 40, "dlspeed": 5}]  # listed without this torrent
    assert ask()["downloading"]["speed"] is None
    # A qBittorrent slow to list (a host freeze; its own timeout is 10 s): the speed isn't waited for.
    look.update(torrents=[{"hash": HASH, "dlspeed": 7}], slow=5.0)
    began = time.monotonic()
    got = ask()
    assert time.monotonic() - began < media.MOTION_LIST_WAIT + 1.5 and got["downloading"]["speed"] is None
    assert got["downloading"]["fraction"] == 0.5, "the rest of the answer is whole"


def test_a_finished_films_playback_info_is_unchanged(mkv_client) -> None:  # noqa: F811
    """The family's path: a film on disk has no ``downloading`` (nor any new field)."""
    client, mid = mkv_client
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert "downloading" not in body and body["mode"] == "remux"


# ----- 3. "slower than the film" by the file's probed rate

MOVIE = "/api/entertainment/availability/movie/tt1375666"
SIZE = 70 * 2**20  # the kit's seeded film: 70 MB of 4:30


@pytest.fixture
def film(authed, upstream, fake_qbit, monkeypatch: pytest.MonkeyPatch):
    """Inception (20 min in the catalog here) downloading as a 70 MB file of 4:30: Play's stream for it is found, and the
    gate's warm-up probe has (``probed``) or hasn't read the file."""
    from tests.test_releases import _meta

    meta = _meta("tt1375666", "Inception", "movie", "2010")
    meta["meta"]["runtime"] = "20 min"  # #378 part 2: 4:30 of 142 min would be a "too short" copy
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1375666.json"] = lambda r: httpx.Response(200, json=meta)
    fake_qbit.torrents[HASH] = {"hash": HASH, "name": "Inception.2010.1080p.BluRay.x264-GRP", "state": "downloading",
                                "progress": 0.2, "added_on": int(time.time()), "dlspeed": 0}
    downloads = Path(authed.app.state.cs.settings.downloads_dir)  # type: ignore[attr-defined]
    rel = "Inception.2010.1080p.BluRay.x264-GRP/Inception.mkv"
    pf = partial.PartialFile(HASH, 0, downloads / rel, SIZE, 0, 1 << 20)
    found: list[Path] = []

    async def stream_option(state: Any, torrent: dict[str, Any], username: str, *, film: bool = True,
                            focus: bool = False):
        return {"media": {"id": 1, "rel_path": rel, "size": SIZE}, "position": 0, "duration": 0, "ready": True,
                "fraction": 0.2, "need_bytes": 1}

    async def find(state: Any, path: Path, torrents: list[dict[str, Any]] | None = None):
        found.append(path)
        return pf if path == pf.path else None

    monkeypatch.setattr(partial, "stream_option", stream_option)
    monkeypatch.setattr(partial, "find", find)
    monkeypatch.setitem(transcode._partial_raw, pf.key, {"format": {"duration": "270.0"}})

    def smooth(speed: int, *, probed: bool = True) -> bool | None:
        fake_qbit.torrents[HASH]["dlspeed"] = speed
        if not probed:
            transcode._partial_raw.pop(pf.key, None)
        authed.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]  # the next answer reads it
        got = authed.get(MOVIE)
        assert got.status_code == 200, got.text
        return got.json()["downloads"][0]["stream"].get("smooth")

    return smooth, found


def test_slower_than_the_film_is_judged_by_the_files_probed_rate(film) -> None:
    """Fails before: at 100 kB/s the 70 MB, 4:30 file (259 kB/s of film) was "smooth" by the catalog's runtime
    (8.4 kB/s); it is slower than the film, and the title page now says so."""
    smooth, found = film
    rate = SIZE / 270
    assert smooth(100_000) is False, "100 kB/s is slower than 259 kB/s of film"
    assert found and found[-1].name == "Inception.mkv", "the file Play would stream, by its library path"
    assert smooth(int(rate * partial.SPEED_MARGIN) + 1) is True, "fast enough by the same margin as the opening's"
    assert smooth(int(rate)) is False, "just the film's own rate isn't enough (SPEED_MARGIN)"


def test_before_the_probe_the_catalog_runtime_still_judges(film) -> None:
    smooth, _found = film
    assert smooth(100_000, probed=False) is True, "not probed yet: the catalog's runtime, as before"
    assert smooth(5_000, probed=False) is False


def test_the_files_rate_never_holds_plays_poll_up(film, monkeypatch) -> None:
    """A qBittorrent slow to give the file's details (a host freeze): the runtime judges, within FILM_RATE_WAIT."""
    smooth, _found = film

    async def slow_find(state: Any, path: Path, torrents: list[dict[str, Any]] | None = None):
        await asyncio.sleep(5)
        pytest.fail("not waited for")

    monkeypatch.setattr(partial, "find", slow_find)
    began = time.monotonic()
    assert smooth(100_000) is True, "the catalog's runtime, as before the probe"
    assert time.monotonic() - began < watch.FILM_RATE_WAIT + 1.5


# ----- 4. the access line's held_ms


@pytest.fixture
def access(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO, logger="clearstream.access")
    return caplog


def _lines(records: list[logging.LogRecord], path: str) -> list[logging.LogRecord]:
    return [r for r in records if r.name == "clearstream.access" and r.getMessage() == "request"
            and getattr(r, "path", "") == path]


def test_a_held_availability_ask_says_how_long_it_was_held(authed, upstream, access, monkeypatch) -> None:
    """Fails before (no ``held_ms``: the 1.1 s hold read as 1.1 s of work), passes after: held_ms is most of
    duration_ms, and duration_ms - held_ms is the work."""
    from tests.test_releases import _meta

    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1375666.json"] = lambda r: httpx.Response(
        200, json=_meta("tt1375666", "Inception", "movie", "2010"))
    monkeypatch.setattr(watch, "HOLD_POLL", 0.1)
    # Day 37 (flake team; CI 5389): "the work is the small part" compared wall times, and a stalled worker's 3.3 s
    # outside the hold made the work the big part (4358 ms, 1091 held). Now the held time is checked against the
    # holds themselves (what note_held was given), and the work against a known 1 s look inside the hold, which
    # must never be counted as held: a stall anywhere only adds to the side it falls on.
    noted: list[float] = []
    real_note, real_hashes = watch.note_held, watch._real_hashes

    def note(seconds: float) -> None:
        noted.append(seconds)
        real_note(seconds)

    async def a_slow_look(*args: Any) -> Any:
        if not looked:
            looked.append(True)
            await asyncio.sleep(1.0)  # work inside the hold, not held
        return await real_hashes(*args)

    looked: list[bool] = []
    monkeypatch.setattr(watch, "note_held", note)
    monkeypatch.setattr(watch, "_real_hashes", a_slow_look)
    first = authed.get(MOVIE).json()
    began = time.monotonic()
    held = authed.get(MOVIE, params={"wait": 2.5, "since": first["version"]})
    took = time.monotonic() - began
    assert held.status_code == 200 and held.json()["waited"] >= 2.4 and looked
    [quick, line] = _lines(access.records, MOVIE)[-2:]
    assert not hasattr(quick, "held_ms"), "an ask answered at once says nothing new"
    assert noted and abs(line.held_ms - sum(noted) * 1000) <= 0.2, (line.held_ms, noted)
    # #533 review: and what note_held gets is real sleep time. A sleep never returns early, so a stall can't break
    # this; only the last may be shorter (min(HOLD_POLL, left)).
    assert sum(noted) >= watch.HOLD_POLL * (len(noted) - 1), ("each hold is a whole sleep", noted)
    assert line.held_ms <= line.duration_ms <= took * 1000 + 50, (line.held_ms, line.duration_ms)
    assert line.duration_ms - line.held_ms >= 1000, "the look is work, never held"
    # The JSON line carries it next to duration_ms, for every reader (scripts/sandbox/gpugate.py reads neither).
    from app.logging_setup import JsonFormatter

    shown = json.loads(JsonFormatter().format(line))
    assert shown["held_ms"] == line.held_ms and shown["duration_ms"] == line.duration_ms


def test_held_time_outside_a_request_is_ignored_and_a_folded_lines_slowest_keeps_its_held_part() -> None:
    middleware.note_held(5.0)  # no request: nowhere to count it, and no error

    store = SimpleNamespace()  # app.state

    def Request() -> Any:  # stands in for starlette's Request: what the fold reads of one
        return SimpleNamespace(app=SimpleNamespace(state=store), client=SimpleNamespace(host="100.64.0.11"),
                               method="GET", scope={}, cookies={}, headers={})

    folded: list[dict[str, Any]] = []

    def line(_msg: str, extra: dict[str, Any]) -> None:
        folded.append(extra)

    old = middleware.log.info
    middleware.log.info = line  # type: ignore[method-assign]
    try:
        for _ in range(middleware.ACCESS_FOLD_AFTER):
            assert middleware._access_fold(Request(), 200, 2.0, 0.0)  # type: ignore[arg-type]
        assert not middleware._access_fold(Request(), 200, 1105.0, 1100.0)  # type: ignore[arg-type]  # folded
        assert not middleware._access_fold(Request(), 200, 40.0, 0.0)  # type: ignore[arg-type]
        middleware._flush_access(store, time.monotonic() + middleware.ACCESS_FOLD_WINDOW + 1)
    finally:
        middleware.log.info = old  # type: ignore[method-assign]
    [repeated] = [e for e in folded if "repeats" in e]
    assert repeated["repeats"] == 2 and repeated["slowest_ms"] == 1105.0 and repeated["held_ms"] == 1100.0


def test_a_held_hold_counts_only_its_sleeps() -> None:
    """``note_held`` inside a request's context adds up; the box is per request."""

    async def inner() -> None:
        middleware.note_held(0.5)

    async def run() -> list[float]:
        box = [0.0]
        token = middleware._held_var.set(box)
        try:
            middleware.note_held(0.25)
            middleware.note_held(-1)  # never negative
            await asyncio.create_task(inner())  # a task of the request (its context a copy): counted
        finally:
            middleware._held_var.reset(token)
        return box

    assert asyncio.run(run()) == [0.75]
