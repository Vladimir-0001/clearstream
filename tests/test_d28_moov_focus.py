"""Day 28 round 4 (the Riptide re-measure's press 15, never ready; docs/OPENING-ENGINE.md "Day 28 round 4"): an MP4
whose ``moov`` starts outside the engine's 2-piece tail guess. The app now tells the engine the tail past ``mdat``
while it can't read the ``moov``'s header yet (``partial.focus_ranges``), and the engine's own guess is the last
8 MiB, not 2 pieces (``plan.TAIL_GUESS_BYTES``). The real engine's side is in test_opening_engine_lt.py."""

from __future__ import annotations

import asyncio
from pathlib import Path

from app import partial
from opening_engine import plan
from tests.test_engine_router import PATIENT, PIECE, FakeOpening, NotingQbit, _engine_state, _focuses, _magnet

MiB = 1024 * 1024


def _late_moov(path: Path, pieces: int, piece: int, moov_from_end: int) -> tuple[partial.PartialFile, int]:
    """An MP4: ftyp, a long mdat, then a moov starting ``moov_from_end`` pieces before the file's end (press 38's box
    walk: the 4th piece from the end). Returns the file and where its mdat ends (the moov's start)."""
    size = pieces * piece
    start = size - moov_from_end * piece + piece // 3
    with path.open("wb") as fh:
        fh.write((24).to_bytes(4, "big") + b"ftypisom" + b"\x00" * 12)
        fh.write((start - 24).to_bytes(4, "big") + b"mdat")
        fh.seek(start)
        fh.write((size - start).to_bytes(4, "big") + b"moov" + b"\x00" * 8)
        fh.truncate(size)
    return partial.PartialFile("4" * 40, 0, path, size, 0, piece), start


def test_the_tail_past_mdat_is_the_index_hint_while_the_moovs_header_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(partial, "_ranges", {})
    pf, start = _late_moov(tmp_path / "film.mp4", 16, PIECE, 4)
    pieces = [2] * 6 + [0] * 7 + [2, 2, 2]  # press 38: the last 3 pieces in, the 4th from the end not
    assert partial.moov_range(pf, pieces) is None and partial.index_ranges(pf, pieces) is None  # readiness waits
    assert partial.focus_ranges(pf, pieces) == [(start, pf.size)]
    assert pf.piece(start) == 12  # the 4th piece from the end: what the engine never asked for
    # once its header is on disk, the exact range, as before
    pieces[12] = 2
    assert partial.focus_ranges(pf, pieces) == [(start, pf.size)] == partial.index_ranges(pf, pieces)


def test_no_hint_before_the_walk_passes_mdat_or_for_a_fast_start_file(tmp_path, monkeypatch):
    """Guard: the hint never stands in for an index it can't place."""
    monkeypatch.setattr(partial, "_ranges", {})
    pf, _start = _late_moov(tmp_path / "film.mp4", 16, PIECE, 4)
    assert partial.focus_ranges(pf, [0] * 16) is None  # not even the first piece: unknown -> engine guesses
    assert partial.focus_ranges(pf, None) is None
    fast = tmp_path / "fast.mp4"  # moov before mdat: moov_range finds it from the head
    with fast.open("wb") as fh:
        fh.write((24).to_bytes(4, "big") + b"ftypisom" + b"\x00" * 12)
        fh.write((4096).to_bytes(4, "big") + b"moov" + b"\x00" * 4088)
        fh.write((16 * PIECE - 24 - 4096).to_bytes(4, "big") + b"mdat")
        fh.truncate(16 * PIECE)
    ff = partial.PartialFile("5" * 40, 0, fast, 16 * PIECE, 0, PIECE)
    assert partial.focus_ranges(ff, [2] + [0] * 15) == [(24, 24 + 4096)]


def test_plays_wait_sends_the_engine_the_tail_past_mdat(tmp_path, monkeypatch):
    """Press 15: Play's wait sent ``index: []`` for an MP4 whose moov header was missing, the engine guessed the last
    2 pieces, and the moov's first piece never got a deadline. Fails before: ``index`` was []."""
    from tests.helpers import until

    monkeypatch.setattr(partial, "_ranges", {})
    qbit, opening = NotingQbit(), FakeOpening()
    pf, start = _late_moov(tmp_path / "film.mp4", 16, PIECE, 4)
    pf = partial.PartialFile("8" * 40, 0, pf.path, pf.size, 0, PIECE)
    state = _engine_state(qbit, opening)

    async def run() -> None:
        await state.qbit.add_magnet(_magnet(pf.info_hash), save_path="/downloads", category="clearstream", top=True)
        opening.row(pf.info_hash)
        opening.files[pf.info_hash] = [{"index": 0, "name": "film.mp4", "size": pf.size, "priority": 1}]
        opening.pieces[pf.info_hash] = [2] * 6 + [0] * 7 + [2, 2, 2]
        gate = partial.gate_for(state)
        gate.warm = lambda _pf: None
        await partial.opening(state, pf, 3_000_000, focus=True)
        sent = await until(lambda: _focuses(opening), timeout=PATIENT)
        assert sent[0]["index"] == [[start, pf.size]]
        await gate.close()
        await state.qbit.aclose()

    asyncio.run(run())


def test_the_engines_own_tail_guess_stays_the_last_2_pieces():
    """The engine's fallback (``index=None``, unknown) stays the last 2 pieces, while an explicit ``index=[]``
    (known no tail needed, e.g. .ts or a clean MKV) fetches no tail pieces at all. Press 15's moov, 3 pieces before
    the end, is placed by the app's ``moov_hint`` (the tests above) once the head is in."""
    span = plan.Span(offset=0, size=2_161_327_993 + 6 * MiB, piece_length=2 * MiB,
                     num_pieces=(2_161_327_993 + 6 * MiB + 2 * MiB - 1) // (2 * MiB))
    wanted = plan.plan(span, plan.Focus(file=0, index=None, need=8 * MiB), [False] * span.num_pieces, now=0.0)
    last = span.num_pieces - 1
    assert {p for p in wanted if p > 8} == set(span.pieces(span.size - 2 * span.piece_length, span.size))
    assert last - 3 not in wanted  # the moov's first piece: the app's hint asks for it
    known_empty = plan.plan(span, plan.Focus(file=0, index=[], need=8 * MiB), [False] * span.num_pieces, now=0.0)
    assert {p for p in known_empty if p > 8} == set(), "known-empty index=[] must not append tail pieces"
    # the engine's own guess on metadata, before the app's first focus, stays the last 2 pieces: the 8 MiB one there
    # cost the kit's fast-start film 6 MB and 1.1 s (round 4's interleaved kit presses)
    own = plan.plan(span, plan.Focus(file=0, need=8 * MiB, guessed=True), [False] * span.num_pieces, now=0.0)
    assert {p for p in own if p > 8} == set(span.pieces(span.size - 2 * span.piece_length, span.size))
    big = plan.Span(offset=0, size=512 * MiB, piece_length=16 * MiB, num_pieces=32)
    tail = {p for p in plan.plan(big, plan.Focus(file=0, need=8 * MiB), [False] * 32, now=0.0) if p > 0}
    assert tail == {30, 31}  # 16 MiB pieces: the last 2
