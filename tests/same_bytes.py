"""Compare big files by hash, never by a byte diff (docs/SANDBOX.md "Test helpers", owner bug #84). Not a test file.

``assert (path).read_bytes() == seed`` on a few MiB is fine while it holds, but a red one hands pytest two multi-MiB
``bytes`` to explain; at raised verbosity (``-vv``) pytest builds a full diff of them, and on 24 Dec a 6 MiB engine
restart red hung a suite for over an hour. ``same_bytes(got, want)`` reads both in chunks, compares SHA-256 digests,
and on a mismatch fails with one short line: both sizes and digests, and the first few differing 64 KiB ranges (taken
in the same read as the digests, and marked when ``got`` reads zeros there: not written yet).

No ``assert`` on the content is left for pytest to rewrite, the frames that held the content are hidden from the
traceback, and both sides may be a ``Path`` (read in chunks) or ``bytes``.

``within=`` (seconds; a ``Path`` ``got`` only) is for a file a downloader has just called done: libtorrent 2.0 can
mark a piece had (hashed from its buffer) a moment before the disk thread has written it into the file (docs/
OPENING-ENGINE.md "had" before written). The compare looks again every second until the bytes are exactly right or
``within`` has passed, prints how long the bytes took to settle, and fails if they are still wrong then, naming the
ranges first seen and those still differing: "written late" and "wrong bytes on disk" read apart in the red itself.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Iterator
from pathlib import Path

Bytes = bytes | bytearray | Path  # a file is read in chunks, never whole

CHUNK = 64 * 1024
RANGES = 8  # differing ranges listed in a failure; the count says how many more there were


def _chunks(side: Bytes) -> Iterator[bytes]:
    if not isinstance(side, Path):
        view = memoryview(side)
        for at in range(0, len(view), CHUNK):
            yield bytes(view[at:at + CHUNK])
        return
    with side.open("rb") as f:
        while block := f.read(CHUNK):
            yield block


def _size(side: Bytes) -> int:
    return side.stat().st_size if isinstance(side, Path) else len(side)


def _compare(got: Bytes, want: Bytes) -> tuple[str, str, list[tuple[int, int]], bool]:
    """One pass over both sides: their SHA-256 digests, every differing ``[start, end)`` range at 64 KiB granularity
    (adjacent ones merged; a size difference is a range from the shorter side's end), and whether ``got`` read as
    zeros in every differing chunk it has (a block not yet written). The ranges come from the same read as the
    digests: in two passes, a file still being written healed between them and a red named no range (#84, 24 Dec)."""
    hg, hw = hashlib.sha256(), hashlib.sha256()
    ranges: list[tuple[int, int]] = []
    zeros = True
    at = 0
    a, b = _chunks(got), _chunks(want)
    while True:
        x, y = next(a, b""), next(b, b"")
        if not x and not y:
            return hg.hexdigest(), hw.hexdigest(), ranges, zeros and bool(ranges)
        hg.update(x)
        hw.update(y)
        if x != y:
            zeros = zeros and x.count(0) == len(x)
            end = at + max(len(x), len(y))
            if ranges and ranges[-1][1] == at:
                ranges[-1] = (ranges[-1][0], end)
            else:
                ranges.append((at, end))
        at += max(len(x), len(y))


def differing(got: Bytes, want: Bytes) -> list[tuple[int, int]]:
    """Every differing ``[start, end)`` range at 64 KiB granularity (adjacent ones merged); a size difference is a
    range from the shorter side's end."""
    return _compare(got, want)[2]


def _shown(ranges: list[tuple[int, int]]) -> str:
    more = f" (+{len(ranges) - RANGES} more)" if len(ranges) > RANGES else ""
    return ", ".join(f"{s}-{e}" for s, e in ranges[:RANGES]) + more


def same_bytes(got: Bytes, want: Bytes, what: str = "", within: float = 0.0) -> None:
    """Fail the test unless ``got`` and ``want`` hold the same bytes; the message stays a line long at any size."""
    __tracebackhide__ = True
    started = time.monotonic()
    got_hash, want_hash, ranges, zeros = _compare(got, want)
    first = f"differing byte ranges {_shown(ranges)}{' (got reads zeros there)' if zeros else ''}"
    waits = within > 0 and isinstance(got, Path)
    took = 0.0
    while got_hash != want_hash and waits and took < within:
        time.sleep(1.0)
        got_hash, _, again, _ = _compare(got, want)
        took = time.monotonic() - started
    if waits:
        print(f"{what or 'same_bytes'}: the bytes settled {took:.1f} s after done" if got_hash == want_hash else
              f"{what or 'same_bytes'}: the bytes still differ {took:.1f} s after done")
    if got_hash == want_hash:
        return
    later = f"; {took:.1f} s later: still differing at {_shown(again)}" if waits else ""
    raise AssertionError(
        f"{what + ': ' if what else ''}bytes differ: got {_size(got)} B sha256 {got_hash[:16]}, want {_size(want)} B "
        f"sha256 {want_hash[:16]}; {first}{later}")
