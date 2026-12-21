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
# Before the app locates the index, guess two piece lengths by default. Day 28 round 4's
# press 15 (a 2 GB MP4 whose moov started 3 pieces before the end) is the app's to place: it sends an MP4's tail past
# mdat (app/partial.py moov_hint, focus_ranges) once the head is in. Merge desk review: an 8 MiB guess for every
# ``index: []`` also delayed every file whose answer is "no index needed" (.ts, an MKV with nothing at its end) and
# every MP4 or MKV until its head landed, by up to 6 MiB of tail before the opening, with Riptide on in production.
TAIL_GUESS_PIECES = 2
LARGE_PIECE = 8 * 1024 * 1024
PACK_TAIL_BYTES = 2 * 1024 * 1024
REFOCUS_EARLIER = 1.0  # a deadline moves only when the new one is this many seconds earlier
DEFAULT_NEED = 8 * 1024 * 1024  # partial.MIN_START_BYTES
FAST_NEED = 3 * 1024 * 1024  # partial.FAST_MIN_START_BYTES (Stage 1 pre-probe / initial-guess gate)
MAX_DRIFT_SECONDS = 10.0  # cap dead-reckoning ahead of last reported read (e.g. paused/SIGSTOPped ffmpeg)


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
    # File-relative byte ranges needed before playback opens: None = unknown (engine guesses the tail);
    # [] = known no tail index needed (no tail guess).
    index: list[tuple[int, int]] | None = None
    need: int = DEFAULT_NEED
    position: int = 0  # the gate's read offset in the file
    position_at: float = field(default_factory=time.monotonic)
    bitrate: float = DEFAULT_RATE
    playing: bool = False
    guessed: bool = False  # set by the engine on metadata, before the app's first focus
    bitrate_known: bool = False  # True once the caller named a probed bitrate (else pre-probe focus)
    # Tier-2 seek index (e.g. MKV Cues): excluded from opening()/gate_pieces() so initial 0:00 Play pays zero
    # slowdown, then prioritized right after the opening completes (or during mid-file seeks).
    seek_index: list[tuple[int, int]] = field(default_factory=list)
    # Extra concurrent reader cursors on this file (empty when a single viewer is reading).
    positions: tuple[int, ...] = ()

    def at(self, now: float) -> int:
        """The read position now: moves at the bitrate while the gate serves reads, capped at MAX_DRIFT_SECONDS
        past the last reported read so a paused/SIGSTOPped reader never drifts past missing lookahead pieces."""
        if not self.playing:
            return self.position
        elapsed = min(MAX_DRIFT_SECONDS, max(0.0, now - self.position_at))
        return self.position + int(self.bitrate * elapsed)

    def all_at(self, now: float) -> list[int]:
        """All active read positions now (primary cursor plus any extra concurrent viewers on this file)."""
        drift = int(self.bitrate * min(MAX_DRIFT_SECONDS, max(0.0, now - self.position_at))) if self.playing else 0
        base = self.positions or (self.position,)
        return [p + drift for p in base]


def _parse_ranges(raw: object, name: str) -> list[tuple[int, int]]:
    if not isinstance(raw, list) or len(raw) > 64:
        raise ValueError(f"{name} must be a list of at most 64 [start, end] pairs")
    out: list[tuple[int, int]] = []
    for pair in raw:
        if (not isinstance(pair, list) or len(pair) != 2
                or not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in pair)
                or pair[1] <= pair[0]):
            raise ValueError(f"{name} pairs are [start, end] with 0 <= start < end")
        out.append((pair[0], pair[1]))
    return out


def parse_focus(body: dict[str, object], old: Focus | None) -> Focus:
    """A focus call's JSON (api.py) as a Focus; a missing field keeps the old value. ValueError on bad input."""

    def num(name: str, default: float) -> float:
        value = body.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
            raise ValueError(f"{name} must be a number >= 0")
        return float(value)

    index: list[tuple[int, int]] | None
    if "index" in body:
        raw_index = body["index"]
        index = None if raw_index is None else _parse_ranges(raw_index, "index")
    elif old is not None and not old.guessed:
        index = old.index
    else:
        index = None
    if "seek_index" in body:
        raw_seek = body["seek_index"]
        seek_index = [] if raw_seek is None else _parse_ranges(raw_seek, "seek_index")
    elif old is not None and not old.guessed:
        seek_index = list(old.seek_index)
    else:
        seek_index = []
    raw_positions = body.get("positions")
    positions: tuple[int, ...] = ()
    if raw_positions is not None:
        if (not isinstance(raw_positions, list) or len(raw_positions) > 16
                or not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in raw_positions)):
            raise ValueError("positions must be a list of at most 16 ints >= 0")
        positions = tuple(raw_positions)
    raw_bitrate = body.get("bitrate")
    explicit_bitrate = raw_bitrate is not None and num("bitrate", 0) > 0
    bitrate = num("bitrate", old.bitrate if old else DEFAULT_RATE) or DEFAULT_RATE
    bitrate_known = explicit_bitrate or (old is not None and not old.guessed and old.bitrate_known)
    return Focus(
        file=int(num("file", old.file if old else 0)),
        index=index,
        need=int(num("need", old.need if old else DEFAULT_NEED)),
        position=int(num("position", 0)),
        bitrate=bitrate,
        playing=bool(body.get("playing", False)),
        bitrate_known=bitrate_known,
        seek_index=seek_index,
        positions=positions,
    )


def _unique_pieces(span: Span, ranges: Sequence[tuple[int, int]]) -> list[int]:
    order: list[int] = []
    seen: set[int] = set()
    for a, b in ranges:
        for p in span.pieces(a, b):
            if p not in seen:
                seen.add(p)
                order.append(p)
    return order


def index_pieces(span: Span, focus: Focus, have: Sequence[bool] = ()) -> list[int]:
    """Tier-1 index pieces required before playback can open (or a tail guess when ``focus.index`` is None).
    An explicit empty list ``focus.index == []`` means known no tail index is needed (no tail guess)."""
    if focus.index is None:
        tail = TAIL_GUESS_PIECES * span.piece_length
        # A straddled episode can spend three whole pieces (96 MiB at 32 MiB) on the guess before
        # the head reveals the actual moov or SeekHead. Keep EOF in flight, including the previous
        # piece if the final slice is tiny. Explicit hints below always replace the guess in full.
        if (span.piece_length >= LARGE_PIECE and span.offset % span.piece_length
                and not focus.playing and focus.position == 0 and not focus.positions):
            # AVI has no missing-header hint, and a padded MP4 may exceed the hint limit.
            # Once the first stage verifies, an unknown index needs the original wider guess
            # before we can leave the opening gate. Use the same threshold at every need tier.
            head = span.pieces(0, min(focus.need, FAST_NEED))
            end = span.pieces(span.size - PACK_TAIL_BYTES, span.size)
            if not all(p < len(have) and have[p] for p in (*head, *end)):
                tail = PACK_TAIL_BYTES
        ranges: Sequence[tuple[int, int]] = [(max(0, span.size - tail), span.size)]
    else:
        ranges = focus.index
    return _unique_pieces(span, ranges)


def opening(span: Span, focus: Focus, have: Sequence[bool] = ()) -> list[int]:
    """The pieces Play waits for, in deadline order: the Tier-1 index (or the tail guess when ``focus.index``
    is None), then the opening ``[0, focus.need)``. An explicit ``index: []`` means known no tail index is needed."""
    order = index_pieces(span, focus, have)
    seen = set(order)
    for p in span.pieces(0, focus.need):
        if p not in seen:
            seen.add(p)
            order.append(p)
    return order


def in_opening(span: Span, focus: Focus, have: Sequence[bool], now: float) -> bool:
    """The actual read position is inside the opening, and some of its pieces (or the index's) are missing.
    Uses actual ``focus.position`` (never dead-reckoned ``focus.at(now)``) so high-bitrate 4K streams waiting on
    piece 0 do not cross ``need`` between 2 s Gate focus updates and thrash lookahead deadlines."""
    return focus.position < focus.need and any(p < len(have) and not have[p] for p in opening(span, focus, have))


def _stage_pieces(span: Span, w: Focus, need: int, have: Sequence[bool]) -> list[int]:
    staged = Focus(file=w.file, index=w.index, need=need, position=w.position, positions=w.positions,
                   position_at=w.position_at, bitrate=w.bitrate, playing=w.playing, guessed=w.guessed)
    return [p for p in opening(span, staged, have) if 0 <= p < len(have)]


def gate_pieces(windows: dict[int, Focus], spans: dict[int, Span], have: Sequence[bool], now: float) -> set[int] | None:
    """Pieces the opening focus gate keeps wanted (every other piece sits at priority 0), or None when the torrent
    should not be gated. Active only while no window is playing or past its opening, and at least one window still has
    missing opening/index pieces. Keeps libtorrent in end-game mode on the opening instead of spraying bandwidth across
    later pieces. Whenever ``need`` exceeds a tighter stage (``FAST_NEED`` 3 MiB, then ``DEFAULT_NEED`` 8 MiB) —
    whether guessed, pre-probe, or cold-start ramping with container bitrate already known — stages that tighter
    target + index first so headers, the 2 MiB probe, and fast openings finish in end-game without spray, then widens
    in place to ``DEFAULT_NEED`` and finally full ``need``."""
    if not windows:
        return None
    if any(w.playing or w.position >= w.need for w in windows.values()):
        return None
    if not any(in_opening(spans[f], w, have, now) for f, w in windows.items()):
        return None
    keep: set[int] = set()
    for f, w in windows.items():
        span = spans[f]
        staged = False
        for stage_need in (FAST_NEED, DEFAULT_NEED):
            if w.need > stage_need:
                stage = _stage_pieces(span, w, stage_need, have)
                if any(not have[p] for p in stage):
                    keep.update(stage)
                    staged = True
                    break
        if staged:
            continue
        keep.update(p for p in opening(span, w, have) if 0 <= p < len(have))
    return keep or None


def plan(span: Span, focus: Focus, have: Sequence[bool], now: float) -> dict[int, float]:
    """Absolute (monotonic) deadline per missing piece: Tier-1 index + opening first; once the opening is in (or on a
    mid-file seek), Tier-2 seek_index plus the lookahead window ahead of every active read cursor."""
    if in_opening(span, focus, have, now):
        # Round 2 (docs/OPENING-ENGINE.md "The opening first"): no window while the index or the opening is missing.
        # libtorrent requests every deadline piece as time-critical, spread over all of them, so a window past the
        # opening shared the one seeder's speed with it: in the kit, 34-37 pieces past the 8 MiB head finished before
        # it, and the head was whole only at 5.3-5.8 s. The window follows once they are in (the next refresh).
        order = opening(span, focus, have)
        return {p: now + n * STEP_S for n, p in enumerate(order) if p < len(have) and not have[p]}
    deadlines: dict[int, float] = {}
    # Tier-1 index (e.g. moov/Tags) if still missing; during a mid-file seek (focus.position >= focus.need), never
    # compete [0, focus.need) at 0 ms against the seek target.
    tier1 = index_pieces(span, focus, have)
    for n, p in enumerate(tier1):
        deadlines[p] = now + n * STEP_S
    # Tier-2 seek_index (e.g. MKV Cues): prioritized right after opening completes (or during mid-file seeks) so
    # seeks inside already-downloaded MKV bytes never time out waiting for EOF Cues.
    seek_order = _unique_pieces(span, focus.seek_index)
    for n, p in enumerate(seek_order):
        deadlines.setdefault(p, now + (len(tier1) + n) * STEP_S)
    base = now + len(opening(span, focus, have)) * STEP_S if focus.position < focus.need else now
    for position in focus.all_at(now):
        for p in span.pieces(position, position + int(focus.bitrate * WINDOW_SECONDS)):
            byte = max(0, p * span.piece_length - span.offset)
            t = max(base, now + (byte - position) / focus.bitrate)
            if p not in deadlines or t < deadlines[p]:
                deadlines[p] = t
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
