"""Day 47 P1: the download engine restarting mid-play must not end the film early.

The P0 release proof restarted qBittorrent (a release; a crash does the same) while a copy still downloading was
playing. The partial-file gate answered qBittorrent's absence by closing ffmpeg's input in the middle of the body.
ffmpeg read that as the end of the file and wrote ``#EXT-X-ENDLIST``; hls.js ended the browser's MediaSource
("MediaSource readyState: ended") and the web player froze on a still picture, 2 of 3 runs, until the person pressed
Play. A two-second engine blip was enough. A playing read that has already served bytes now waits for the engine as it
waits for a missing piece; start and probe reads keep the fast failure (``test_r2_bonus_gate_skips_retry_on_timeout``).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path

import httpx
import pytest

from app import partial
from app.qbit import QbitAuthError, QbitTorrentGone, QbitUnavailable
from tests.helpers import until

PIECE = 1024
DATA = bytes(range(256)) * 16  # 4 pieces
NOTHING_HELD = {"reading": {}, "readers": {}, "handlers": 0}


def _timeout() -> Exception:
    exc = QbitUnavailable("qBittorrent request timed out")
    exc.__cause__ = httpx.ReadTimeout("timed out")
    return exc


class RestartingEngine:
    """Piece 0 is downloaded; then the engine is away for ``away`` asks (timeouts and the open breaker's refusals,
    as relp-app.log showed); then it is back with every piece."""

    def __init__(self, away: int, error=None) -> None:
        self.calls = 0
        self.away = away
        self.error = error

    async def piece_states(self, _hash: str) -> list[int]:
        self.calls += 1
        if self.calls == 1:
            return [partial.HAVE, 0, 0, 0]
        if self.calls <= 1 + self.away:
            if self.error is not None:
                raise self.error()
            raise _timeout() if self.calls % 2 else QbitUnavailable("qBittorrent is not responding; trying again shortly")
        return [partial.HAVE] * 4


def _open_reads(gate: partial.Gate) -> dict:
    """What the gate still holds for open reads (empty once every read has ended)."""
    return {"reading": dict(gate._reading), "readers": {k: len(v) for k, v in gate._readers.items()},
            "handlers": len([t for t in gate._handlers if not t.done()])}


async def _settled(gate: partial.Gate) -> dict:
    """What the gate holds once its reads have ended (or after 5 s, so the test's assert says what stayed)."""
    with contextlib.suppress(TimeoutError):
        await until(lambda: _open_reads(gate) == NOTHING_HELD)
    return _open_reads(gate)


def _ms_since(began: float) -> int:
    return round((time.monotonic() - began) * 1000)


def _read(tmp_path: Path, engine, *, playing: bool = True, data: bytes = DATA, after: dict | None = None) -> bytes:
    path = tmp_path / "downloading.mkv"
    path.write_bytes(data)

    async def scenario() -> bytes:
        gate = partial.Gate(partial.Pieces(engine))
        url = await gate.url(partial.PartialFile("9" * 40, 0, path, len(DATA), 0, PIECE), playing=playing)
        try:
            async with httpx.AsyncClient() as client:
                return (await client.get(url, timeout=30)).content
        finally:
            if after is not None:
                after.update(await _settled(gate))
            await gate.close()

    return asyncio.run(scenario())


@pytest.fixture(autouse=True)
def _fresh_maps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every ask reaches the engine (no cached map); the gate keeps its real WAIT_POLL and restart backoff."""
    monkeypatch.setattr(partial, "PIECES_TTL", 0)


def test_a_playing_read_waits_through_an_engine_restart_and_delivers_every_byte(tmp_path: Path) -> None:
    """Fail-before: the read closed after piece 0 (httpx.RemoteProtocolError: the body ended early): ffmpeg's input
    ended, it wrote ENDLIST and the player froze."""
    engine = RestartingEngine(away=4)
    assert _read(tmp_path, engine) == DATA
    assert engine.calls >= 6, "it asked again until the engine was back"


def test_a_two_second_blip_does_not_end_the_film(tmp_path: Path) -> None:
    """play2 of the proof: the engine was away about 2 s (three quick refusals): the stream still ended."""
    assert _read(tmp_path, RestartingEngine(away=3, error=lambda: QbitUnavailable("unreachable"))) == DATA


def test_an_auth_error_mid_play_still_fails_fast(tmp_path: Path) -> None:
    """Control: a refused login is not an engine restart: the read ends rather than hanging for 30 min."""
    with pytest.raises(httpx.HTTPError):
        _read(tmp_path, RestartingEngine(away=50, error=lambda: QbitAuthError("forbidden")))


class GoneEngine:
    """Piece 0 is downloaded; then the engine answers but no longer knows the torrent (it was removed)."""

    def __init__(self) -> None:
        self.calls = 0

    async def piece_states(self, _hash: str) -> list[int]:
        self.calls += 1
        if self.calls == 1:
            return [partial.HAVE, 0, 0, 0]
        raise QbitTorrentGone("torrent not found: pieceStates")


class BackWithout404s:
    """A restart as qBittorrent does it: piece 0 downloaded, then away (refused) for ``away`` asks, then up again but
    404 for ``loading`` asks until its torrents are loaded, then every piece."""

    def __init__(self, away: int, loading: int) -> None:
        self.calls, self.away, self.loading = 0, away, loading

    async def piece_states(self, _hash: str) -> list[int]:
        self.calls += 1
        if self.calls == 1:
            return [partial.HAVE, 0, 0, 0]
        if self.calls <= 1 + self.away:
            raise QbitUnavailable("qBittorrent unreachable: ConnectError")
        if self.calls <= 1 + self.away + self.loading:
            raise QbitTorrentGone("torrent not found: pieceStates")
        return [partial.HAVE] * 4


def test_the_hold_has_a_limit_then_the_read_ends_and_nothing_is_held(tmp_path: Path, monkeypatch) -> None:
    """Point 1: an engine that never comes back. The read waits ENGINE_AWAY_SECONDS (120 s; 1 s here), then ends:
    the response closes short (ffmpeg's input ends, the player's damage path takes over) and the gate keeps no open
    read, reader or handler for it."""
    monkeypatch.setattr(partial, "ENGINE_AWAY_SECONDS", 1)
    engine, held = RestartingEngine(away=10**9), {}
    began = time.monotonic()
    with pytest.raises(httpx.HTTPError):
        _read(tmp_path, engine, after=held)
    took = _ms_since(began)
    assert 1_000 <= took < 8_000, f"waited the limit, then ended: {took} ms"
    assert held == NOTHING_HELD, held
    assert engine.calls >= 3, "it asked again while it waited"


def test_a_person_who_closes_during_the_hold_ends_it_at_once(tmp_path: Path) -> None:
    """Point 2: the player closed (or seeked away: ffmpeg killed) while the gate waits for the engine. The read ends
    at once, the gate releases it and stops asking the engine."""
    path = tmp_path / "downloading.mkv"
    path.write_bytes(DATA)
    engine = RestartingEngine(away=10**9)

    async def scenario() -> tuple[dict, dict, int, int]:
        gate = partial.Gate(partial.Pieces(engine))
        url = await gate.url(partial.PartialFile("9" * 40, 0, path, len(DATA), 0, PIECE), playing=True)
        try:
            async with httpx.AsyncClient() as client, client.stream("GET", url, timeout=30) as resp:
                chunks = resp.aiter_bytes()  # held open: leaving an ``async for`` closes the response
                got = len(await chunks.__anext__())
                assert got == PIECE, "piece 0 served"
                await until(lambda: engine.calls >= 3, timeout=10)  # the gate is now waiting for the engine
                during = _open_reads(gate)
            after, asked = await _settled(gate), engine.calls
            await asyncio.sleep(3)  # longer than the backoff's 2 s: a read still waiting would have asked again
            return during, after, asked, engine.calls
        finally:
            await gate.close()

    during, after, asked, later = asyncio.run(scenario())
    assert during["readers"] == {partial.PartialFile("9" * 40, 0, path, len(DATA), 0, PIECE).key: 1}, during
    assert after == NOTHING_HELD, after
    assert later == asked, f"no more asks after the close ({asked} -> {later})"


def test_a_torrent_removed_mid_play_still_ends_fast(tmp_path: Path) -> None:
    """Point 3: the engine answers, but the torrent is gone (pieceStates 404). That is no restart: the read ends after
    the two retries, without waiting."""
    engine, held = GoneEngine(), {}
    began = time.monotonic()
    try:
        body = _read(tmp_path, engine, after=held)
    except httpx.HTTPError:
        body = b""
    assert len(body or b"") < len(DATA)
    assert engine.calls <= 4, engine.calls
    assert _ms_since(began) < 3_000
    assert held == NOTHING_HELD, held


def test_a_restarted_engine_answering_404_while_it_loads_its_torrents_is_waited_for(tmp_path: Path) -> None:
    """qBittorrent's API answers before its torrents are loaded again: 404 for a few asks right after it was away.
    Mid-film that is the restart, not a removal (fail-before of this guard: the read ended on the third 404)."""
    engine = BackWithout404s(away=1, loading=3)
    assert _read(tmp_path, engine) == DATA


def test_a_short_file_still_ends_without_waiting(tmp_path: Path) -> None:
    """Point 3: a bad copy (the file on disk shorter than the torrent says) ends the read at its end, at once."""
    began = time.monotonic()
    try:
        body = _read(tmp_path, RestartingEngine(away=0), data=DATA[: 2 * PIECE])
    except httpx.HTTPError:
        body = b""
    assert len(body) <= 2 * PIECE
    assert _ms_since(began) < 3_000


def test_a_real_end_of_film_still_ends(tmp_path: Path) -> None:
    """Point 4: a copy whose pieces all arrive reads to its last byte and the response completes (ffmpeg's real end,
    the player's ``ended`` and auto-next: tests/d47_ended_browser.cjs B3), with nothing held after."""
    held = {}
    began = time.monotonic()
    assert _read(tmp_path, RestartingEngine(away=0), after=held) == DATA
    assert _ms_since(began) < 3_000
    assert held == NOTHING_HELD, held
