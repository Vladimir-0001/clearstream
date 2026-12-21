"""Day 28 P0 (docs/GET-AND-PLAY.md "Day 28: the wait's percentage"): the owner's "it shows from 1% to about 25% loading
at the start, then it begins playing". The wait's number was a share of READY_BYTES (24 MiB), the opening's stand-in
until the warm-up probe gives the film's bitrate; the probe runs from PROBE_START_BYTES (6 MiB, 25%) and mostly lowers
the opening to 8 MiB, so Play was ready at the next poll. The server now says the share itself (``stream.opening``,
``partial.opening_share``): none until the opening is settled, then a share of what "ready" waits for, 100 exactly when
it is, the same for a qBittorrent copy and one the opening engine holds."""

from __future__ import annotations

import asyncio

import pytest

from app import partial, transcode
from tests.helpers import PATIENT
from tests.test_engine_router import PIECE, FakeOpening, NotingQbit, _engine_state, _film, _fresh, _magnet

PIECES = 64
RAW = {"format": {"bit_rate": "64000"}}  # 8 kB/s: 15 s of it is under MIN_START_BYTES, so the opening is its floor


def _scaled(monkeypatch) -> None:
    """Production's sizes in 16 KiB pieces: READY_BYTES 24, MIN_START_BYTES 8, PROBE_START_BYTES 6 (of 24 MiB, 8, 6)."""
    monkeypatch.setattr(partial, "READY_BYTES", 24 * PIECE)
    monkeypatch.setattr(partial, "MIN_START_BYTES", 8 * PIECE)
    monkeypatch.setattr(partial, "PROBE_START_BYTES", 6 * PIECE)
    monkeypatch.setattr(partial, "_ranges", {})
    monkeypatch.setattr(transcode, "available", lambda: True)  # the probe decides, as in production


def _wait(tmp_path, monkeypatch, held_by: str, *, full_cache: bool = False) -> list[dict]:
    """Play's wait, one availability poll per piece: the moov (the last piece) first, then the start in order, as a
    sequential download with first and last pieces first. The warm-up probe lands one poll after it starts (2.4 s
    live). Each poll's ``partial.opening`` answer, until ready."""
    qbit, opening = NotingQbit(), FakeOpening()
    digest = ("e" if held_by == "engine" else "f") * 40
    state = _engine_state(qbit, opening)
    tmp_path.mkdir(exist_ok=True)
    pf = _film(tmp_path, digest, PIECES)
    probes: list[str] = []
    polls: list[dict] = []

    async def run() -> None:
        if held_by == "engine":
            await state.qbit.add_magnet(_magnet(digest), save_path="/downloads", category="clearstream", top=True)
            opening.row(digest)
            opening.files[digest] = [{"index": 0, "name": "film.mp4", "size": pf.size, "priority": 1}]
            assert state.qbit.engine_for(digest) is state.qbit.opening
        else:
            assert state.qbit.engine_for(digest) is state.qbit.qbittorrent
        gate = partial.gate_for(state)
        gate.warm = lambda f: probes.append(f.key)  # (returns None: the probe runs on its own)
        have = {PIECES - 1}
        for piece in range(PIECES):
            if probes:
                monkeypatch.setitem(transcode._partial_raw, pf.key, RAW)  # the probe started last poll has answered
            (opening.pieces if held_by == "engine" else qbit.pieces)[digest] = [2 if p in have else 0 for p in range(PIECES)]
            gate.pieces._cache.clear()
            _fresh(state.qbit)
            found = await partial.opening(state, pf, 3_000_000, focus=True, full_cache=full_cache)
            polls.append(found)
            if found["ready"]:
                break
            have.add(piece)
        await gate.close()
        await state.qbit.aclose()

    asyncio.run(asyncio.wait_for(run(), PATIENT))
    return polls


@pytest.mark.parametrize("held_by", ["qbittorrent", "engine"])
def test_get_and_play_keeps_the_full_target_when_the_probe_answers(held_by, tmp_path, monkeypatch) -> None:
    _scaled(monkeypatch)
    polls = _wait(tmp_path, monkeypatch, held_by, full_cache=True)
    assert all(p["need_bytes"] == 24 * PIECE for p in polls)
    assert all(not p["ready"] and p["opening"] < 100 for p in polls[:-1])
    assert polls[-2]["head_bytes"] == 23 * PIECE
    assert polls[-1]["head_bytes"] == 24 * PIECE
    assert polls[-1]["ready"] and polls[-1]["opening"] == 100


@pytest.mark.parametrize("held_by", ["qbittorrent", "engine"])
def test_the_waits_percentage_reaches_100_exactly_when_play_can_start(held_by, tmp_path, monkeypatch) -> None:
    _scaled(monkeypatch)
    polls = _wait(tmp_path, monkeypatch, held_by)
    assert polls[-1]["ready"] and polls[-1]["need_bytes"] == 8 * PIECE, "the probe lowered the opening to its floor"
    # Before: the page divided by the 24-piece stand-in until the probe, so its last number before ready was 25-33%.
    before = polls[-2]
    assert before["head_bytes"] * 100 // (24 * PIECE) <= 33
    shares = [p.get("opening") for p in polls]
    for p, share in zip(polls, shares, strict=True):
        assert (share == 100) == p["ready"], (shares, p)
    # None until the probe settled the opening (never a share of the 24 MiB stand-in), then only upward to 100.
    known = [s for s in shares if s is not None]
    assert shares[: len(shares) - len(known)] == [None] * (len(shares) - len(known)) and len(known) >= 2, shares
    assert known == sorted(known) and known[-1] == 100, shares
    assert known[-2] >= 85, f"the last number before playing is near 100, not about 25: {shares}"


def test_the_same_wait_says_the_same_numbers_on_qbittorrent_and_the_engine(tmp_path, monkeypatch) -> None:
    _scaled(monkeypatch)
    qbit = [(p["opening"], p["ready"]) for p in _wait(tmp_path / "q", monkeypatch, "qbittorrent")]
    monkeypatch.setattr(transcode, "_partial_raw", {})
    engine = [(p["opening"], p["ready"]) for p in _wait(tmp_path / "e", monkeypatch, "engine")]
    assert qbit == engine


def test_the_share_counts_the_index_and_stops_at_99_until_ready(tmp_path, monkeypatch) -> None:
    """The index ranges past the opening count byte for byte, as ``readiness`` waits for them; a share is 99 at most
    while anything is missing (the caller says 100 when ready); before the opening is settled, None."""
    _scaled(monkeypatch)
    pf = _film(tmp_path, "d" * 40, PIECES)
    need, moov = 8 * PIECE, [(pf.size - PIECE, pf.size)]
    none = [0] * PIECES
    assert partial.opening_share(pf, none, 4 * PIECE, need, moov) is None, "before the probe: not settled"
    monkeypatch.setitem(transcode._partial_raw, pf.key, RAW)
    assert partial.opening_share(pf, none, 4 * PIECE, need, moov) == 44  # 4 of 9 pieces
    assert partial.opening_share(pf, none[:-1] + [2], 4 * PIECE, need, moov) == 55  # and the index: 5 of 9
    assert partial.opening_share(pf, none, need, need, moov) == 88  # the opening is in, the index isn't
    assert partial.opening_share(pf, none[:-1] + [2], need, need, moov) == 99  # all in: readiness itself says 100
    monkeypatch.setattr(transcode, "available", lambda: False)  # no ffprobe: the 24 MiB opening is the real one
    monkeypatch.setattr(transcode, "_partial_raw", {})
    assert partial.opening_share(pf, none, 6 * PIECE, 24 * PIECE, []) == 25


def test_a_copy_whose_probe_failed_still_shows_its_share(tmp_path, monkeypatch) -> None:
    """Merge desk review: a probe that failed (an odd container, a timeout) leaves no bitrate, so the need stays
    READY_BYTES for real until a retry, and the share stayed None for the whole, slowest wait (before day 28 it showed
    0-100). After a failed probe, the share of that need is shown."""
    _scaled(monkeypatch)
    qbit, opening = NotingQbit(), FakeOpening()
    digest = "c" * 40
    state = _engine_state(qbit, opening)
    pf = _film(tmp_path, digest, PIECES)

    async def run() -> dict:
        gate = partial.gate_for(state)
        gate.warm = lambda f: None
        gate._probe_failed[pf.key] = __import__("time").monotonic()  # the probe tried and failed
        qbit.pieces[digest] = [2 if p < 6 or p == PIECES - 1 else 0 for p in range(PIECES)]
        gate.pieces._cache.clear()
        _fresh(state.qbit)
        found = await partial.opening(state, pf, 3_000_000, focus=True)
        await gate.close()
        await state.qbit.aclose()
        return found

    found = asyncio.run(asyncio.wait_for(run(), PATIENT))
    assert found["need_bytes"] == 24 * PIECE and not found["ready"]
    assert isinstance(found["opening"], int) and 20 <= found["opening"] <= 30, found["opening"]
