"""Day 27 (docs/GET-AND-PLAY.md "Day 27: a steady opening size"): one low speed reading no longer grows Play's opening
from 8 MiB to 24 (``partial.steady_speed``, ``STEADY_SECONDS``). The download has to stay slower than the film plays
for that long first. Readings are per file: one account's polls never change another file's answer (rule 9)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import partial, transcode
from app.partial import PartialFile, start_bytes, steady_speed

MiB = 2**20


@pytest.fixture(autouse=True)
def _probe_store(monkeypatch):
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())


def _film(tmp_path: Path, digest: str) -> PartialFile:
    pf = PartialFile(digest, 0, tmp_path / f"{digest[:4]}.mkv", 2 * 2**30, 0, 2 * MiB)
    # a 2.2 Mbit/s web release: 15 s is 4 MB, so the opening is the 8 MiB floor while the download outruns it
    transcode._partial_raw[pf.key] = {"format": {"duration": "7200", "bit_rate": "2200000"},
                                      "streams": [{"codec_type": "video"}]}
    return pf


def test_one_low_reading_keeps_the_8_mib_opening_and_a_steady_slow_download_gets_24(tmp_path):
    pf = _film(tmp_path, "a" * 40)
    fast, low = 4 * MiB, 0.0  # on-2's first-bytes line in the kit read 0.0 MB/s once
    assert start_bytes(pf, steady_speed(pf.key, fast, now=100.0)) == partial.MIN_START_BYTES
    assert start_bytes(pf, steady_speed(pf.key, low, now=101.0)) == partial.MIN_START_BYTES  # was READY_BYTES
    # Desk review: most readings slow (a fast peer that choked): the old 24 MiB cushion at once, not 5 s later
    assert start_bytes(pf, steady_speed(pf.key, low, now=102.0)) == partial.READY_BYTES
    assert start_bytes(pf, steady_speed(pf.key, low, now=104.9)) == partial.READY_BYTES
    assert start_bytes(pf, steady_speed(pf.key, fast, now=106.0)) == partial.READY_BYTES  # one fast reading among slow
    assert start_bytes(pf, steady_speed(pf.key, fast, now=108.0)) == partial.MIN_START_BYTES  # fast again: 8 MiB
    assert steady_speed(pf.key, None) is None  # playback-info's call (no speed) still asks for no more


def test_another_files_readings_never_change_this_files_opening(tmp_path):
    """Rule 9's member A/B: A waits on one film, B on another; B's slow readings move nothing of A's."""
    a, b = _film(tmp_path, "a" * 40), _film(tmp_path, "b" * 40)
    seen_a = [start_bytes(a, steady_speed(a.key, s, now=t)) for s, t in ((4 * MiB, 0.0), (0.0, 6.0))]
    partial._speeds.clear()
    mixed = []
    for s, t in ((4 * MiB, 0.0), (0.0, 6.0)):
        steady_speed(b.key, 9 * MiB if t == 0.0 else 0.0, now=t)  # B's poll just before A's
        mixed.append(start_bytes(a, steady_speed(a.key, s, now=t)))
    assert mixed == seen_a == [partial.MIN_START_BYTES, partial.READY_BYTES]
    steady_speed(a.key, 1.0, now=100.0)  # each file's readings go with time alone, no shared cap
    assert set(partial._speeds) == {a.key}


def test_the_availability_poll_judges_the_opening_by_the_steady_speed(tmp_path, monkeypatch):
    pf = _film(tmp_path, "c" * 40)
    asked: list[float | None] = []

    def readiness(pf_: PartialFile, pieces: list[int], speed: float | None = None, *, engine: bool = False,
                  peers: int | None = None, seeds: int | None = None, warm_grace: bool = False,
                  fast_speed: float | None = partial.SAME_SPEED, full_cache: bool = False) -> dict:
        asked.append(speed)
        need = start_bytes(pf_, speed)
        return {"ready": False, "head_bytes": 0, "head_fraction": 0.0, "index_ready": False, "need_bytes": need,
                "probe_ready": False}

    async def piece_states(_h: str) -> list[int]:
        return [0] * 8

    # The real Gate (day 28 round 4: a hand-made one lacked an attribute PR #202 gave the gate, and failed there)
    state = SimpleNamespace(qbit=SimpleNamespace(piece_states=piece_states, pause=None, resume=None))
    monkeypatch.setattr(partial, "readiness", readiness)

    async def polls() -> list[int]:
        gate = partial.gate_for(state)
        gate.warm = lambda _pf: None  # no ffprobe here: the speed decides
        try:
            return [(await partial.opening(state, pf, s))["need_bytes"] for s in (4 * MiB, 0.0)]
        finally:
            await gate.close()

    assert asyncio.run(polls()) == [partial.MIN_START_BYTES, partial.MIN_START_BYTES]
    assert asked == [4 * MiB, 4 * MiB]  # the second poll's 0.0 B/s was judged as the steady 4 MiB/s
