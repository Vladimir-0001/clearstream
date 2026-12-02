"""Day 26 (docs/PLAY-NOW.md "Day 26: what Get & play waits for"): each Get & play's stage line says which part of the
opening came last, the file's index at its end or a piece of its head, and whether the swarm or the piece order spent
the seconds.

Production's presses (2026-11-26/27) took 19-110 s from first bytes to "ready" where ``need_bytes / speed`` is 2-9 s,
for MP4s with their index at the start as much as for MKVs and MP4s with it at the end. The line could not say why.
These swarms are simulated second by second through the real ``partial.opening`` and ``watch.note_play_stages``."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import partial, transcode, watch
from app.partial import HAVE, PartialFile
from tests.test_playnow_stream_threshold import PIECE, mkvmerge_like

DIGEST = "d2" * 20
PIECES = 100


@pytest.fixture(autouse=True)
def _small(monkeypatch):
    monkeypatch.setattr(partial, "READY_BYTES", 24 * PIECE)
    monkeypatch.setattr(partial, "MIN_START_BYTES", 8 * PIECE)
    monkeypatch.setattr(partial, "PROBE_START_BYTES", 6 * PIECE)
    monkeypatch.setattr(transcode, "_partial_raw", transcode.OrderedDict())
    monkeypatch.setattr(partial, "_ranges", {})


class Swarm:
    """qBittorrent's piece map for one download: ``arrive[p]`` is the second piece ``p`` lands (None: not yet)."""

    def __init__(self, arrive: dict[int, float]) -> None:
        self.arrive, self.now = arrive, 0.0

    async def piece_states(self, info_hash: str) -> list[int]:
        return [HAVE if (t := self.arrive.get(p)) is not None and t <= self.now else 1 for p in range(PIECES)]


def _press(tmp_path: Path, arrive: dict[int, float], seconds: int) -> logging.LogRecord | None:
    """Simulate one Get & play: an availability ask a second, from the add to ``seconds`` (or "ready")."""
    path = tmp_path / "film.mkv"
    mkvmerge_like(path, PIECES * PIECE)
    swarm = Swarm(arrive)
    state = SimpleNamespace(qbit=swarm, settings=None)
    gate = partial.gate_for(state)
    gate.warm = lambda pf: None  # no ffprobe: these swarms check the bytes, not the probe
    pf = PartialFile(DIGEST, 0, path, PIECES * PIECE, 0, PIECE)
    watch.note_play_add(state, DIGEST)
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append  # type: ignore[method-assign]
    watch.log.addHandler(handler)
    level = watch.log.level
    watch.log.setLevel(logging.INFO)
    try:
        for second in range(seconds + 1):
            swarm.now = float(second)
            gate.pieces._cache.clear()  # a fresh map each simulated second
            found = asyncio.run(partial.opening(state, pf, 4_000_000))
            got = sum(PIECE for t in arrive.values() if t is not None and t <= second)
            watch._play_stages(state)[DIGEST]["added"] = time.monotonic() - second
            watch.note_play_stages(state, [{"hash": DIGEST, "phase": "downloading", "progress": got / (PIECES * PIECE),
                                            "size": PIECES * PIECE, "dlspeed": 4_000_000,
                                            "stream": {"ready": found["ready"], "fraction": found["head_fraction"],
                                                       "need_bytes": found["need_bytes"]}}])
            if records:
                return records[0]
    finally:
        watch.log.removeHandler(handler)
        watch.log.setLevel(level)
    return None


def _in_order(first: int, upto: int, start: float, per_second: int) -> dict[int, float]:
    return {p: start + (p - first) // per_second for p in range(first, upto)}


def test_a_late_tail_index_is_named_as_what_the_opening_waited_for(tmp_path: Path) -> None:
    # Sequential from the first byte at 8 pieces a second (the head's 24 in 3 s), but the last piece, where the Tags
    # are, lands at 30 s: a slow peer holds it. Play is ready at 30 s, not 3.
    arrive = _in_order(0, PIECES - 1, 1.0, 8) | {PIECES - 1: 30.0}
    line = _press(tmp_path, arrive, 60)
    assert line is not None and line.outcome == "ready"
    assert (line.head_s, line.index_s, line.asked_s) == (3.0, 30.0, 30.0)
    assert line.got_bytes == PIECES * PIECE > 4 * line.need_bytes, "the swarm sent far more: the order cost it"
    assert not hasattr(line, "gap_s") or line.gap_s < 3


def test_a_slow_head_piece_is_named_with_how_long_it_held_the_opening(tmp_path: Path) -> None:
    # The first and last pieces first (the Tags are in at 1 s), then in order, but piece 5 sits with a slow peer
    # until 25 s while the rest races on: the head, not the index, came last.
    arrive = {0: 1.0, PIECES - 1: 1.0} | _in_order(1, PIECES - 1, 1.0, 8) | {5: 25.0}
    line = _press(tmp_path, arrive, 60)
    assert line is not None and line.outcome == "ready"
    assert (line.index_s, line.head_s, line.asked_s) == (1.0, 25.0, 25.0)
    assert (line.gap_piece, line.gap_s) == (5, 23.0)  # the first gap from 1 s (piece 0 came then) to 24 s
    assert line.head_bytes >= line.need_bytes
    assert not {"gap_at", "gap_piece_now", "added"} & set(vars(line)), "no bookkeeping in the line"


def test_an_opening_that_never_came_still_says_how_far_it_got(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(watch, "PLAY_STAGES_SECONDS", 10.0)
    arrive = _in_order(0, 12, 1.0, 4)  # 12 pieces, then nothing: half of the 24-piece opening
    line = _press(tmp_path, arrive, 12)
    assert line is not None and line.outcome == "unfinished"
    assert (line.head_bytes, line.gap_piece) == (12 * PIECE, 12)
    assert not hasattr(line, "index_s") and not hasattr(line, "head_s")


def test_the_kits_fake_qbittorrent_can_hold_one_piece_back(tmp_path: Path) -> None:
    # docs/SANDBOX.md "Day 26: a late piece": SBX_QBIT_LATE_PIECE=last:30 (or N:30) in a sandbox.
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "sandbox"))
    import fakeqbit

    src = tmp_path / "sources"
    src.mkdir()
    (src / "movie.mkv").write_bytes(b"M" * 4 * 1024 * 1024)
    clock = SimpleNamespace(t=1_000_000.0)
    e = fakeqbit.Engine(tmp_path / "downloads", src, clock=lambda: clock.t, late_piece="last:10")
    digest = "e1" * 20
    e.add(urls=[f"magnet:?xt=urn:btih:{digest}&dn=Film.2024"], save_path=str(e.root), seq=True, fl=True)

    def run(seconds: float) -> None:
        for _ in range(int(seconds / 0.25)):
            clock.t += 0.25
            e.tick()

    run(5.0)  # details after 1 s, then 4 MiB/s: everything but the held piece is in
    pieces = list(e.get(digest)["pieces"])
    assert pieces[-1] == 1 and set(pieces[:-1]) == {2}, "the last piece is held while the order goes past it"
    run(6.5)
    assert set(e.get(digest)["pieces"]) == {2}, "and lands once its peer lets go"


def test_a_copy_pressed_again_keeps_the_earlier_presss_line(caplog) -> None:
    # Production 11-27: one copy was given up at 45 s at 01:47 and added again by a press at 01:55; the second add
    # overwrote the first press's stages, so neither wait was ever logged.
    caplog.set_level(logging.INFO, logger="app.watch")
    state, digest = SimpleNamespace(), "c6" * 20
    row = {"hash": digest, "phase": "downloading", "progress": 0.0, "dlspeed": 0, "stream": None}
    watch.note_play_add(state, digest)
    watch.note_play_stages(state, [row | {"dlspeed": 120_000}])
    watch.note_play_add(state, digest)
    watch.note_play_stages(state, [row | {"progress": 0.01, "stream": {"ready": True, "need_bytes": 8}}])
    lines = [r for r in caplog.records if r.getMessage() == "get and play stages"]
    assert [r.outcome for r in lines] == ["unfinished", "ready"]
    assert lines[0].speed == 120_000, "the speed Play saw when it gave the copy up"
