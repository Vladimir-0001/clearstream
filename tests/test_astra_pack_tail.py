"""Pre-header deadlines for large, straddled pack files. Readiness still belongs to app.partial."""

from pathlib import Path

import pytest

from opening_engine import plan

MiB = 1024 * 1024


@pytest.mark.parametrize("piece_mib", [8, 16, 32])
@pytest.mark.parametrize("need_mib", [3, 8, 24])
def test_straddled_opening_spends_one_large_piece_on_the_unknown_tail(piece_mib: int, need_mib: int) -> None:
    piece = piece_mib * MiB
    span = plan.Span(offset=piece + piece // 4, size=6 * piece + piece // 4, piece_length=piece, num_pieces=10)
    have = [False] * span.num_pieces
    focus = plan.Focus(file=1, need=need_mib * MiB)
    # File spans pieces 1..7. Byte zero and EOF are enough for the first stage at every tier.
    assert plan.index_pieces(span, focus) == [7]
    assert plan.gate_pieces({1: focus}, {1: span}, have, 0) == {1, 7}
    assert set(plan.plan(span, focus, have, 0)) == {7, *span.pieces(0, focus.need)}

    # The header now reveals a moov spanning more than two pieces and a separate Tags-like target.
    have[1] = have[7] = True
    explicit = plan.parse_focus({"file": 1, "index": [[span.size - 2 * piece, span.size], [2 * piece, 2 * piece + 1]]},
                                focus)
    assert plan.index_pieces(span, explicit) == [5, 6, 7, 3]
    assert {5, 6, 3} <= set(plan.plan(span, explicit, have, 1))
    assert {5, 6, 3} <= (plan.gate_pieces({1: explicit}, {1: span}, have, 1) or set())
    assert plan.index_pieces(span, plan.parse_focus({"file": 1, "index": []}, focus)) == []


def test_short_final_sliver_still_schedules_the_preceding_piece() -> None:
    piece = 16 * MiB
    span = plan.Span(offset=piece + 1, size=6 * piece, piece_length=piece, num_pieces=10)
    assert plan.index_pieces(span, plan.Focus(file=1)) == [6, 7]


def test_keep_existing_guess_for_films_small_pieces_and_playback() -> None:
    for piece, offset, focus in (
        (32 * MiB, 0, plan.Focus(file=0)),
        (16 * MiB, 16 * MiB, plan.Focus(file=1)),
        (4 * MiB, 5 * MiB, plan.Focus(file=1)),
        (8 * MiB, 9 * MiB, plan.Focus(file=1, positions=(0, 4 * MiB))),
        (8 * MiB, 9 * MiB, plan.Focus(file=1, playing=True)),
        (8 * MiB, 9 * MiB, plan.Focus(file=1, position=4 * MiB)),
    ):
        span = plan.Span(offset=offset, size=6 * piece + 1, piece_length=piece, num_pieces=10)
        assert plan.index_pieces(span, focus) == list(span.pieces(span.size - 2 * piece, span.size))
        if not focus.playing and focus.position == 0:
            assert plan.gate_pieces({focus.file: focus}, {focus.file: span}, [False] * 10, 0) == {
                *span.pieces(0, plan.FAST_NEED), *plan.index_pieces(span, focus),
            }


@pytest.mark.parametrize(("name", "distance", "missing"), [
    ("episode.avi", 3, {30, 31}),       # idx1 starts in 31, no AVI header hint
    ("padded.mp4", 65, {30, 31}),       # moov in 30, more than MOOV_READ_MAX from EOF
    ("ordinary.mp4", 3, {31}),          # the explicit moov hint takes precedence
])
def test_real_parser_recovers_a_tail_index_after_the_first_guess(
    tmp_path: Path, name: str, distance: int, missing: set[int],
) -> None:
    from app import partial

    size = 986 * MiB
    start = size - distance * MiB
    path = tmp_path / name
    with path.open("wb") as fh:
        if path.suffix == ".avi":
            fh.write(b"RIFF" + (size - 8).to_bytes(4, "little") + b"AVI ")
            fh.write(b"LIST" + (start - 20).to_bytes(4, "little") + b"movi")
            fh.seek(start)
            fh.write(b"idx1" + (size - start - 8).to_bytes(4, "little"))
        else:
            fh.write((24).to_bytes(4, "big") + b"ftypisom" + bytes(12))
            fh.write((start - 24).to_bytes(4, "big") + b"mdat")
            fh.seek(start)
            fh.write((3 * MiB).to_bytes(4, "big") + b"moov")
            if distance > 3:
                fh.seek(start + 3 * MiB)
                fh.write((size - fh.tell()).to_bytes(4, "big") + b"free")
        fh.truncate(size)

    span = plan.Span(offset=40 * MiB, size=size, piece_length=32 * MiB, num_pieces=35)
    pf = partial.PartialFile("a" * 40, 1, path, size, span.offset, span.piece_length)
    have = [False] * span.num_pieces
    focus = plan.Focus(file=1, need=24 * MiB)
    assert plan.gate_pieces({1: focus}, {1: span}, have, 0) == {1, 32}
    for piece in (1, 32):
        have[piece] = True
    states = [2 if p else 0 for p in have]
    before = partial.readiness(pf, states)
    assert not before["index_ready"] and not before["probe_ready"] and not before["ready"]
    ranges = partial.focus_ranges(pf, states)
    assert ranges == ([(start, size)] if name == "ordinary.mp4" else None)
    focus = plan.parse_focus({"file": 1, "index": None if ranges is None else list(map(list, ranges))}, focus)
    # Without a hint the old PR exhausted lookahead and never scheduled the missing header.
    deadlines = plan.plan(span, focus, have, 1)
    assert set(deadlines) == missing
    gate = plan.gate_pieces({1: focus}, {1: span}, have, 1)
    assert gate is not None and {p for p in gate if not have[p]} == missing
    for piece in deadlines:
        states[piece] = 2
        have[piece] = True
    after = partial.readiness(pf, states)
    assert after["index_ready"] and after["probe_ready"] and after["ready"]
    assert plan.gate_pieces({1: focus}, {1: span}, have, 2) is None


def test_unknown_index_waits_for_both_head_and_tail_before_widening() -> None:
    span = plan.Span(offset=40 * MiB, size=986 * MiB, piece_length=32 * MiB, num_pieces=35)
    focus = plan.Focus(file=1)
    for verified in ({1}, {32}, {1, 32}):
        have = [p in verified for p in range(span.num_pieces)]
        expected = {1, 32} if len(verified) == 1 else {1, 30, 31, 32}
        assert plan.gate_pieces({1: focus}, {1: span}, have, 1) == expected
        assert set(plan.plan(span, focus, have, 1)) == expected - verified
    focus.index = []
    assert plan.gate_pieces({1: focus}, {1: span}, have, 2) is None
    assert not {30, 31} & plan.plan(span, focus, have, 2).keys()
