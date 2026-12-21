"""The partial-file gate while a download arrives (docs/PLAY-NOW.md, "Streaming threshold"): a reader blocked on a
missing piece gets it within WAIT_POLL of qBittorrent having it, and "Play now" is offered on replayed piece
timelines (real piece sizes, 2-10 MB/s) as soon as the opening the container needs is there."""

from __future__ import annotations

import asyncio
import random
import time
import types
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from app import partial, transcode
from app.partial import HAVE, Gate, PartialFile, Pieces, readiness
from tests.test_playnow_stream_threshold import mkvmerge_like

MB = 2**20


class LandingPieces:
    """A piece map in which piece 1 lands ``after`` seconds from the first read (on ``clock``)."""

    def __init__(self, count: int, after: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.after, self.count, self.t0, self.calls, self.clock = after, count, None, 0, clock

    async def piece_states(self, _hash: str) -> list[int]:
        self.calls += 1
        self.t0 = self.clock() if self.t0 is None else self.t0
        landed = self.clock() - self.t0 >= self.after
        return [HAVE, HAVE if landed else 1] + [1] * (self.count - 2)

    async def pause(self, _h: str) -> None:
        pass

    async def resume(self, _h: str) -> None:
        pass


class VirtualClock:
    """The gate's own clock (``partial.time.monotonic`` and ``partial.asyncio.sleep``), moved only by its sleeps.

    docs/CI.md "#695: the quarter-second gate test on a virtual clock": the test measured lag on the wall clock, so
    1.3 s of real waiting per run, and a host I/O stall anywhere in the run (34 s on a loaded runner) counted against
    the 25 s slow-test ceiling. A sleep returns at once with the clock moved to its wake time; one longer than
    ``horizon`` (the 30 s heartbeat, never due in a 2 s scenario) waits until it is cancelled. Delays that do not go
    through ``asyncio.sleep`` (a slow thread, a blocking call) are not seen: the wall-clock guard catches hangs."""

    def __init__(self, horizon: float = 5.0) -> None:
        self.now, self.horizon, self._sleep = 0.0, horizon, asyncio.sleep

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, delay: float, result: object = None) -> object:
        if delay > self.horizon:
            await asyncio.Event().wait()
        self.now += max(delay, 0.0)
        await self._sleep(0)
        return result

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(partial, "time", types.SimpleNamespace(**{**vars(time), "monotonic": self.monotonic}))
        monkeypatch.setattr(partial, "asyncio", types.SimpleNamespace(**{**vars(asyncio), "sleep": self.sleep}))


def test_a_waiting_reader_gets_a_piece_within_a_quarter_second_of_its_arrival(tmp_path: Path, monkeypatch) -> None:
    piece = 64 * 1024
    path = tmp_path / "film.mkv"
    path.write_bytes(b"\1" * 4 * piece)
    clock = VirtualClock()
    clock.install(monkeypatch)
    # Lands just after the old gate's map (read at 0 s, kept 1 s) was read again at 1.0 s: it saw it at 2.0 s.
    fake = LandingPieces(4, after=1.05, clock=clock.monotonic)

    async def scenario() -> float:
        gate = Gate(Pieces(fake))
        try:
            url = await gate.url(PartialFile("e" * 40, 0, path, 4 * piece, 0, piece))
            headers = {"Range": f"bytes={piece}-{2 * piece - 1}"}
            async with httpx.AsyncClient(timeout=30) as client, client.stream("GET", url, headers=headers) as resp:
                async for chunk in resp.aiter_bytes():
                    assert chunk[:1] == b"\1"
                    return clock.now - fake.t0  # the gate's time at the first byte, not the host's
            raise AssertionError("the reader got no bytes")
        finally:
            await gate.close()

    # Wall-clock guard only: a gate that never serves fails here in seconds rather than hanging the worker.
    lag = asyncio.run(asyncio.wait_for(scenario(), 15)) - fake.after
    assert partial.WAIT_POLL <= 0.25
    assert lag <= partial.WAIT_POLL  # before: 0.95 s here, up to 1.5 s
    # The fresher map costs a few piece-map reads per second, and only while someone waits on a piece.
    assert fake.calls <= (fake.after + lag) / partial.WAIT_POLL + 2


def test_a_reader_of_a_stalled_download_waits_and_never_gets_zeros(tmp_path: Path) -> None:
    piece = 64 * 1024
    path = tmp_path / "film.mkv"
    path.write_bytes(b"\0" * 4 * piece)  # preallocated: what reads as zeros has not been downloaded
    fake = LandingPieces(4, after=3600)
    got: list[bytes] = []

    async def scenario() -> None:
        gate = Gate(Pieces(fake))
        url = await gate.url(PartialFile("e" * 40, 0, path, 4 * piece, 0, piece))

        async def read() -> None:
            async with httpx.AsyncClient(timeout=30) as client, client.stream(
                    "GET", url, headers={"Range": f"bytes={piece}-"}) as resp:
                async for chunk in resp.aiter_bytes():
                    got.append(chunk)

        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(read(), 1.0)
        await gate.close()

    asyncio.run(scenario())
    assert got == []  # the stream waits (the player shows buffering); it is never fed bytes that are not there


def _arrivals(size: int, piece: int, rate: float, *, ends: bool, seed: int = 1) -> list[float]:
    """When each piece is on disk, downloading ``rate`` bytes/s: sequential, after (``ends``) the first and last
    1 % at top priority in random order, which is how libtorrent fetches them for qBittorrent's "first and last
    pieces first"."""
    count = -(-size // piece)
    edge = max(1, -(-int(size * 0.01) // piece))
    top = [*range(edge), *range(count - edge, count)] if ends else []
    random.Random(seed).shuffle(top)  # noqa: S311 - a replayed arrival order, not a secret
    order = top + [i for i in range(count) if i not in set(top)]
    at = [0.0] * count
    for rank, index in enumerate(order):
        at[index] = (rank + 1) * piece / rate
    return at


def _offered(pf: PartialFile, at: list[float], speed: float, poll: float = 2.0) -> float:
    """The first availability poll (every ``poll`` s) that says Play."""
    t = 0.0
    while t < 600:
        if readiness(pf, [HAVE if a <= t else 1 for a in at], speed)["ready"]:
            return t
        t += poll
    raise AssertionError("never ready")


CARNIVAL = 1_234_567_890  # Carnival of Souls, the live-tested 1.2 GB release: 2 MB pieces, about 2.1 Mbit/s


@pytest.mark.parametrize(("rate_mb", "ends", "before", "after"), [
    (5, False, 6.0, 2.0),  # sequential: 24 MB took 4.8 s (a 6 s poll); 8 MB takes 1.6 s
    (2, False, 12.0, 4.0),
    (5, True, 8.0, 6.0),  # first and last 1 % first (25 MB in random order) dominates at this size
    (10, True, 4.0, 4.0),  # no change: the first-and-last set is all there by the first poll that could say Play
])
def test_replayed_timelines_offer_play_once_the_film_can_start(tmp_path: Path, monkeypatch, rate_mb, ends, before,
                                                                after) -> None:
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    mkvmerge_like(tmp_path / "film.mkv", CARNIVAL, tags_at_end=False)
    pf = PartialFile("d" * 40, 0, tmp_path / "film.mkv", CARNIVAL, 0, 2 * MB)
    at = _arrivals(CARNIVAL, 2 * MB, rate_mb * MB, ends=ends)
    assert _offered(pf, at, rate_mb * MB) == before  # not probed: the old 24 MB rule
    transcode._partial_raw[pf.key] = {"format": {"duration": str(78 * 60), "bit_rate": str(2_140_000)},
                                      "streams": [{"codec_type": "video"}]}
    assert _offered(pf, at, rate_mb * MB) == after


def test_a_release_with_tags_at_the_end_is_offered_only_once_they_are_there(tmp_path: Path, monkeypatch) -> None:
    """Strictly sequential (no first-and-last priority): the old rule offered Play at 24 MB and ffprobe then waited
    for the Tags, 20 s, and failed ("This file isn't playable yet"). Now it stays "downloading" until they arrive."""
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    size = 400 * MB
    mkvmerge_like(tmp_path / "film.mkv", size)
    pf = PartialFile("d" * 40, 0, tmp_path / "film.mkv", size, 0, 4 * MB)
    at = _arrivals(size, 4 * MB, 10 * MB, ends=False)
    assert _offered(pf, at, 10 * MB, poll=5.0) == 40.0  # the whole file: sequential fetches the Tags last
    at = _arrivals(size, 4 * MB, 10 * MB, ends=True)
    assert _offered(pf, at, 10 * MB) == 4.0  # with first and last pieces first, as Clearstream adds downloads
