"""Riptide 25 follow-up (docs/GET-AND-PLAY.md "Piece size on the stage line"): each Get & play's stage line carries the
download's piece size (``piece_mib``) and a size bucket (``size_gb``), no title, so real presses'
speed can be read per piece size."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from app import releases, watch

MIB = 1024 * 1024


@pytest.fixture
def lines(monkeypatch):
    monkeypatch.setattr(releases, "_piece_sizes", releases.OrderedDict())
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append  # type: ignore[method-assign]
    watch.log.addHandler(handler)
    level = watch.log.level
    watch.log.setLevel(logging.INFO)
    yield records
    watch.log.removeHandler(handler)
    watch.log.setLevel(level)


def _press(digest: str, size: int, asks: int = 1) -> None:
    state = SimpleNamespace(qbit=None, settings=None)
    watch.note_play_add(state, digest)
    for n in range(asks):
        last = n == asks - 1
        watch.note_play_stages(state, [{"hash": digest, "phase": "ready" if last else "downloading",
                                        "progress": 1.0 if last else 0.1, "size": size, "dlspeed": 1}])


@pytest.mark.parametrize(("piece", "size", "piece_mib", "size_gb"), [
    (256 * 1024, 700_000_000, 0.25, "<1"),
    (2 * MIB, 2_500_000_000, 2.0, "1-4"),
    (4 * MIB, 4_000_000_000, 4.0, "4-8"),
    (8 * MIB, 12_000_000_000, 8.0, "8-16"),
    (16 * MIB, 40_000_000_000, 16.0, "16+"),
])
def test_the_stage_line_names_the_piece_size_and_a_size_bucket(lines, piece, size, piece_mib, size_gb) -> None:
    digest = f"{piece:040x}"[-40:]
    releases.note_piece_size(digest, piece)
    _press(digest, size)
    (line,) = [r for r in lines if r.getMessage() == "get and play stages"]
    assert (line.piece_mib, line.size_gb) == (piece_mib, size_gb)


def test_a_piece_size_learned_after_the_first_ask_still_reaches_the_line(lines) -> None:
    """The ask that answers Play learns the piece size from qBittorrent after it notes the stages: a later ask has it."""
    digest = "ab" * 20
    state = SimpleNamespace(qbit=None, settings=None)
    watch.note_play_add(state, digest)
    watch.note_play_stages(state, [{"hash": digest, "phase": "downloading", "progress": 0.1, "size": 1,
                                    "dlspeed": 1}])
    releases.note_piece_size(digest, 4 * MIB)
    watch.note_play_stages(state, [{"hash": digest, "phase": "ready", "progress": 1.0, "size": 1, "dlspeed": 1}])
    (line,) = [r for r in lines if r.getMessage() == "get and play stages"]
    assert line.piece_mib == 4.0 and line.size_gb == "<1"


def test_an_unknown_piece_size_or_size_leaves_the_fields_out(lines) -> None:
    _press("cd" * 20, 0, asks=2)
    (line,) = [r for r in lines if r.getMessage() == "get and play stages"]
    assert not hasattr(line, "piece_mib") and not hasattr(line, "size_gb")
