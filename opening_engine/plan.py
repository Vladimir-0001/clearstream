"""Which pieces get a deadline, and when (docs/OPENING-ENGINE.md "The deadline window"). Pure: no libtorrent.

The order is the file's index ranges, then its opening, then a window ahead of the gate's read position. A deadline is
set once and only ever moved earlier: re-sending the same focus every poll must not push it later. Otherwise an
overdue piece would never be overdue, and libtorrent would never ask a second peer for it.
"""

from __future__ import annotations

import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field

STEP_S = 0.040  # stagger between consecutive opening deadlines, so libtorrent asks for them in order
WINDOW_SECONDS = 60.0  # how far ahead of the read position pieces get a deadline
DEFAULT_RATE = 600_000.0  # bytes/s assumed while the app has not said the file's bitrate
# The file's end given a deadline before the app has said where its index is: the last 2 pieces. Day 28 round 4's
# press 15 (a 2 GB MP4 whose moov started 3 pieces before the end) is the app's to place: it sends an MP4's tail past
# mdat (app/partial.py moov_hint, focus_ranges) once the head is in. Merge desk review: an 8 MiB guess for every
# ``index: []`` also delayed every file whose answer is "no index needed" (.ts, an MKV with nothing at its end) and
# every MP4 or MKV until its head landed, by up to 6 MiB of tail before the opening, with Riptide on in production.
TAIL_GUESS_PIECES = 2
REFOCUS_EARLIER = 1.0  # a deadline moves only when the new one is this many seconds earlier
DEFAULT_NEED = 8 * 1024 * 1024  # partial.MIN_START_BYTES


@dataclass(frozen=True)
class Span:
    """Where the streamed file sits in the torrent."""

    offset: int
    size: int
    piece_length: int
    num_pieces: int

    def pieces(self, start: int, end: int) -> range:
        """Pieces covering file bytes [start, end)."""
        a, b = max(0, min(self.size, start)), max(0, min(self.size, end))
        if b <= a:
            return range(0)
        return range((self.offset + a) // self.piece_length, (self.offset + b - 1) // self.piece_length + 1)


@dataclass
class Focus:
    file: int
    index: list[tuple[int, int]] = field(default_factory=list)  # file-relative byte ranges; [] = not parsed yet
    need: int = DEFAULT_NEED
    position: int = 0  # the gate's read offset in the file
    position_at: float = field(default_factory=time.monotonic)
    bitrate: float = DEFAULT_RATE
    playing: bool = False
    guessed: bool = False  # set by the engine on metadata, before the app's first focus

    def at(self, now: float) -> int:
        """The read position now: it moves at the bitrate while the gate serves reads."""
        if not self.playing:
            return self.position
        return self.position + int(self.bitrate * max(0.0, now - self.position_at))


def parse_focus(body: dict[str, object], old: Focus | None) -> Focus:
    """A focus call's JSON (api.py) as a Focus; a missing field keeps the old value. ValueError on bad input."""

    def num(name: str, default: float) -> float:
        value = body.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
            raise ValueError(f"{name} must be a number >= 0")
        return float(value)

    raw_index = body.get("index")
    index: list[tuple[int, int]] = []
    if raw_index is not None:
        if not isinstance(raw_index, list) or len(raw_index) > 64:
            raise ValueError("index must be a list of at most 64 [start, end] pairs")
        for pair in raw_index:
            if (not isinstance(pair, list) or len(pair) != 2
                    or not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in pair)
                    or pair[1] <= pair[0]):
                raise ValueError("index pairs are [start, end] with 0 <= start < end")
            index.append((pair[0], pair[1]))
    elif old is not None and not old.guessed:
        index = old.index
    bitrate = num("bitrate", old.bitrate if old else DEFAULT_RATE) or DEFAULT_RATE
    return Focus(
        file=int(num("file", old.file if old else 0)),
        index=index,
        need=int(num("need", old.need if old else DEFAULT_NEED)),
        position=int(num("position", 0)),
        bitrate=bitrate,
        playing=bool(body.get("playing", False)),
    )


def opening(span: Span, focus: Focus) -> list[int]:
    """The pieces Play waits for, in deadline order: the index (or the tail guess), then the opening. The tail guess:
    the engine's own, on metadata before the app's first focus, is the last 2 pieces (most files' index is known to
    the app from their head within a second, and a fast-start film's tail is wasted: round 4's kit presses fetched
    6 MB more and were ready 1.1 s later with 8 MiB there); the app's ``index: []`` gets the same (merge desk review)."""
    order: list[int] = []
    tail = TAIL_GUESS_PIECES * span.piece_length
    index = focus.index or [(max(0, span.size - tail), span.size)]
    for a, b in index:
        order += [p for p in span.pieces(a, b) if p not in order]
    order += [p for p in span.pieces(0, focus.need) if p not in order]
    return order


def in_opening(span: Span, focus: Focus, have: Sequence[bool], now: float) -> bool:
    """The read position is inside the opening, and some of its pieces (or the index's) are missing."""
    return focus.at(now) < focus.need and any(p < len(have) and not have[p] for p in opening(span, focus))


def plan(span: Span, focus: Focus, have: Sequence[bool], now: float) -> dict[int, float]:
    """Absolute (monotonic) deadline per missing piece: index, then opening, then the window ahead of the reads."""
    order = opening(span, focus)
    deadlines = {p: now + n * STEP_S for n, p in enumerate(order)}
    position = focus.at(now)
    if in_opening(span, focus, have, now):
        # Round 2 (docs/OPENING-ENGINE.md "The opening first"): no window while the index or the opening is missing.
        # libtorrent requests every deadline piece as time-critical, spread over all of them, so a window past the
        # opening shared the one seeder's speed with it: in the kit, 34-37 pieces past the 8 MiB head finished before
        # it, and the head was whole only at 5.3-5.8 s. The window follows once they are in (the next refresh).
        return {p: t for p, t in deadlines.items() if p < len(have) and not have[p]}
    base = now + len(order) * STEP_S if position < focus.need else now
    for p in span.pieces(position, position + int(focus.bitrate * WINDOW_SECONDS)):
        byte = max(0, p * span.piece_length - span.offset)
        deadlines.setdefault(p, max(base, now + (byte - position) / focus.bitrate))
    return {p: t for p, t in deadlines.items() if p < len(have) and not have[p]}


WINDOW_STALE = 120.0  # s: a file's window not being played, not focused again this long, goes (handover.PLAYING_STALE)


def merged(windows: dict[int, Focus], spans: dict[int, Span], have: Sequence[bool], now: float) -> dict[int, float]:
    """Round 2 (docs/OPENING-ENGINE.md "One window per file"): every file's plan, merged by time. Each file's index
    and opening are staggered from ``now``, so two files' openings interleave piece by piece (neither waits for the
    other), and a piece two windows share takes the earlier deadline."""
    out: dict[int, float] = {}
    for file, focus in windows.items():
        for p, t in plan(spans[file], focus, have, now).items():
            out[p] = min(t, out.get(p, t))
    return out


def expire(windows: dict[int, Focus], now: float, unwanted: Collection[int] = ()) -> list[int]:
    """The files whose windows go now: not playing and not focused for WINDOW_STALE, or set to priority 0."""
    return [f for f, w in windows.items()
            if f in unwanted or (not w.playing and not w.guessed and now - w.position_at > WINDOW_STALE)]


class Deadlines:
    """The deadlines set in libtorrent for one torrent, so each refresh sends only what changed."""

    def __init__(self) -> None:
        self.set: dict[int, float] = {}

    def clear(self) -> None:
        self.set.clear()

    def diff(self, wanted: dict[int, float], have: Sequence[bool],
             now: float) -> tuple[list[tuple[int, int]], list[int]]:
        """(pieces to give a deadline, in ms from now; pieces whose deadline to reset). Updates the record."""
        resets = []
        for p in [p for p in self.set if p not in wanted]:
            if p < len(have) and not have[p]:
                resets.append(p)  # behind the read position now: back to a normal piece
            del self.set[p]
        sets = []
        for p, when in sorted(wanted.items(), key=lambda kv: kv[1]):
            known = self.set.get(p)
            if known is None or when < known - REFOCUS_EARLIER:
                sets.append((p, max(0, int((when - now) * 1000))))
                self.set[p] = when
        return sets, resets

    def overdue(self, now: float) -> int:
        return sum(1 for t in self.set.values() if t < now)
