"""The held opening piece, logged once (day 30 Riptide round 6; docs/OPENING-ENGINE.md "Day 30: Riptide round 6").
Pure: no libtorrent.

Round 5's re-measure saw a pack episode's first piece stay the opening's last missing piece for 21-45 s while the copy
ran at 2-21 MB/s, and the engine's log could not say why: it has no per-piece line. This is that line, once per held
piece of a copy, with what libtorrent knew of the piece then. Hash prefixes and numbers only: no name, no peer address.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

HELD_LOG_S = 10.0  # s: an opening piece first missing this long while the copy downloads is logged
BLOCK_STATES = ("none", "requested", "writing", "finished")  # libtorrent's block_info states 0-3


@dataclass
class Held:
    """One file's opening: which piece is its first missing one, since when, and which were logged already."""

    piece: int | None = None
    since: float = 0.0
    logged: set[int] = field(default_factory=set)

    def note(self, piece: int | None, moving: bool, now: float) -> bool:
        """``piece``: the opening's first missing piece now (None: the opening is in). True once per piece, when it
        has been the first missing one for HELD_LOG_S and the copy is downloading (``moving``)."""
        if piece != self.piece:
            self.piece, self.since = piece, now
        if piece is None or not moving or piece in self.logged or now - self.since < HELD_LOG_S:
            return False
        self.logged.add(piece)
        return True


def first_missing(order: Sequence[int], have: Sequence[bool]) -> int | None:
    """The lowest missing piece of an opening (``plan.opening``'s pieces): the one playback reaches first."""
    return min((p for p in order if p < len(have) and not have[p]), default=None)


def blocks(queue: Iterable[dict[str, Any]], piece: int) -> tuple[dict[str, int] | None, set[tuple[str, int]]]:
    """From ``get_download_queue()``: the piece's blocks by state, and the peers its requested blocks wait on (their
    endpoints, only to find their rates). (None, set()): libtorrent has no block of it in flight yet."""
    for row in queue:
        if int(row.get("piece_index", -1)) != piece:
            continue
        counts = dict.fromkeys(BLOCK_STATES, 0)
        holders: set[tuple[str, int]] = set()
        for block in row.get("blocks", []):
            state = int(block.get("state", 0))
            counts[BLOCK_STATES[state] if 0 <= state < len(BLOCK_STATES) else "none"] += 1
            peer = block.get("peer")
            if state == 1 and peer and int(peer[1]):
                holders.add((str(peer[0]), int(peer[1])))
        return counts, holders
    return None, set()


def rates(holders: set[tuple[str, int]], peers: Iterable[tuple[tuple[str, int], int]]) -> list[int]:
    """The holders' download rates to us in kB/s, slowest first (``peers``: (endpoint, payload_down_speed) from
    ``get_peer_info()``). Only the numbers leave: never an address."""
    return sorted(rate // 1000 for endpoint, rate in peers if endpoint in holders)


def line(key: str, *, piece: int, file: int, offset: int, piece_length: int, held_s: float, priority: int,
         overdue_s: float | None, counts: dict[str, int] | None, holder_kbps: list[int], copy_bps: int, peers: int,
         sequential: bool, adopted_warm: bool) -> str:
    """The log line (hash prefix only). ``offset``: the file's offset in the torrent, logged as ``offset %
    piece_length`` (not 0: the file starts mid-piece, its first piece shared with the file before it)."""
    blocks_text = ",".join(f"{k}:{v}" for k, v in counts.items()) if counts is not None else "not-started"
    deadline = "none" if overdue_s is None else f"overdue:{overdue_s:.1f}s" if overdue_s >= 0 else "set"
    return (f"held opening piece {key[:8]}: piece={piece} file={file} offset_mod={offset % piece_length} "
            f"piece_length={piece_length} held_s={held_s:.1f} priority={priority} deadline={deadline} "
            f"blocks={blocks_text} holders_kBps={holder_kbps} copy_kBps={copy_bps // 1000} peers={peers} "
            f"sequential={str(sequential).lower()} adopted_warm={str(adopted_warm).lower()}")
