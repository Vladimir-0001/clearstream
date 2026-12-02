"""Warms: the greedy layer's openings held before the press (day 28; docs/OPENING-ENGINE.md "Warms"). No libtorrent.

The app's greedy layer (app/greedy.py, CLEARSTREAM_GREEDY) fetches the opening of the copy Play would take while a
member's title sheet is open. On qBittorrent that is a tagged torrent in ``<save path>/.cs-warm/<slot>`` that the app
hides from every list. In this engine it is a WARM, v1-additive (health ``"warm": WARM_API``):

- added by ``torrents/add`` with ``clearstream_warm=<lease s>`` and ``clearstream_warm_bytes=<n>``;
- in no list: ``torrents/info`` skips it with or without ``hashes``, and health's ``torrents`` doesn't count it (the
  app's router merges this engine's list into every answer, so a warm listed here would show in Downloads);
- only its largest file's first ``bytes`` and that file's tail guess are wanted (every other piece at priority 0): it
  can never grow into a full download, and no download limit is needed;
- removed WITH its files when its lease runs out (``clearstream/warm`` renews it), on any delete, and at the
  engine's next start (it is kept on disk only so that start can remove its files); never handed over;
- ``clearstream/adopt`` makes it an ordinary Play copy at the press: its storage moves to the press's save path, every
  piece wanted again, listed and kept from then on.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from opening_engine import plan

WARM_API = 1  # health's "warm": the engine takes warms (absent: an engine from before them)
WARM_FILE = "pick"  # round 4, health's "warm_file": a warm's file may be the app's to name (absent: the largest only)
LEASE_MAX = 600.0  # s: no lease is longer, whatever the app asks
WARM_BYTES_MAX = 512 * 1024 * 1024  # a warm's opening is never more than this (the app's greedy_warm_bytes cap)
FOLDER = ".cs-warm"  # the downloads folder's warm folder (app/greedy.py FOLDER): a warm is saved nowhere else
WARMS_MAX = 32  # warms the engine holds at once (the app keeps one per member)


@dataclass
class Warm:
    until: float  # monotonic: removed with its files after this
    bytes: int  # the largest file's first bytes it fetches
    shaped: bool = False  # its piece priorities are set (at the add for a .torrent, at the metadata for a magnet)
    keep: frozenset[int] = frozenset()  # once shaped: its wanted pieces, the only ones given a deadline (``only``)
    # Round 4 (a season pack's episode): ``pick``, the add's ``clearstream_warm_file=pick``: which file is the app's to
    # say (its own episode rule, the press's), so the warm waits unshaped, asking for no piece, until a focus names
    # it; ``file`` then (else the largest file). Adopted, only that file stays wanted (the press's own selection).
    pick: bool = False
    file: int | None = None

    def only(self, deadlines: dict[int, float]) -> dict[int, float]:
        """A warm's deadlines, kept to its wanted pieces: libtorrent raises a piece with a deadline to the top
        priority, so the guessed window (8 MiB, then the read-ahead) would otherwise fetch past the opening."""
        return {p: t for p, t in deadlines.items() if p in self.keep}

    def expired(self, now: float) -> bool:
        return now >= self.until

    @property
    def to_shape(self) -> bool:
        """Not shaped yet, and its file known (a ``pick`` warm waits for the app's focus naming it)."""
        return not self.shaped and (not self.pick or self.file is not None)


def number(raw: str, name: str, top: float) -> float:
    """A form field as a number in (0, top]; ValueError (the API's 400) otherwise."""
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number") from None
    if not 0 < value <= top:
        raise ValueError(f"{name} must be above 0 and at most {int(top)}")
    return value


def ask(lease: str, warm_bytes: str, now: float, file: str = "") -> Warm | None:
    """The add's warm fields as a Warm, or None for an ordinary add (``clearstream_warm`` absent or empty).
    ``file``: ``clearstream_warm_file`` (round 4): "pick" (the app names the file by a focus), or empty."""
    if not lease:
        return None
    if file not in ("", "pick"):
        raise ValueError('clearstream_warm_file is "pick" or empty')
    return Warm(now + number(lease, "clearstream_warm", LEASE_MAX),
                int(number(warm_bytes or str(plan.DEFAULT_NEED), "clearstream_warm_bytes", WARM_BYTES_MAX)),
                pick=file == "pick")


def check(save_path: str, downloads: str, warms: int) -> None:
    """Round 2 (desk NITs): a warm's save path is inside the downloads folder's ``FOLDER`` (the app's
    ``<save path>/.cs-warm/<slot>``, which the library never scans), and the engine holds at most WARMS_MAX warms (the
    app keeps one per member). ValueError (the API's 400) otherwise."""
    rel = os.path.relpath(os.path.realpath(save_path), os.path.realpath(downloads))
    if rel.split(os.sep)[0] != FOLDER:
        raise ValueError(f"a warm's save path is under {FOLDER}/")
    if warms >= WARMS_MAX:
        raise ValueError("too many warms")


def wanted(span: plan.Span, warm: Warm) -> set[int]:
    """The pieces a warm fetches: its file's first ``warm.bytes`` and the tail the engine guesses holds the index."""
    head = set(span.pieces(0, warm.bytes))
    tail = set(span.pieces(max(0, span.size - plan.TAIL_GUESS_PIECES * span.piece_length), span.size))
    return head | tail


def priorities(num_pieces: int, keep: set[int]) -> list[int]:
    """libtorrent's piece priorities for a warm: 4 (its default) for ``keep``, 0 for every other piece."""
    return [4 if p in keep else 0 for p in range(num_pieces)]
