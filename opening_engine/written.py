"""Owner bug #84, the last piece (docs/OPENING-ENGINE.md "Had means written"): proof that a piece libtorrent calls had
is in the file, once its download queue can no longer say.

The engine holds a had piece while it is still in libtorrent's download queue (``Engine.piece_states``). That queue
stops telling the truth when the torrent turns into a seed: the last piece's hash passing calls ``torrent::finished``
-> ``completed`` -> ``maybe_done_flushing``, which drops the piece picker (src/torrent.cpp:8370, 8491, 8467), and with
no picker ``get_download_queue`` is empty (:7401), while that piece's last blocks may still be on their way to the
disk. So a piece that turned had while the torrent seeds (``status().is_seeding``) is held here until one of:

- hash, the release rule: the bytes in the file hash to ``hash_for_piece``. It proves the bytes themselves.
- flush, only where the hash can't be computed (a v2-only torrent, or a piece reaching into a file not kept whole, whose
  bytes sit in libtorrent's part file): a ``cache_flushed_alert`` posted after the piece was seen had. libtorrent's
  fences (``flush_cache``, ``async_release_files``) wait for every disk job queued before them, so the writes have
  landed by then. The alerts carry no time, so the engine counts its own ``pop_alerts`` batches: a piece seen had
  during batch M is credited only by an alert popped in batch M + 2 or later, which was posted after the look; the
  engine asks for that flush itself at the end of batch M + 1 (drain first).
- the cap: WRITTEN_CAP without either, it is released as before the fix, with one warning line. A finished film never
  stays one byte short.

A hash mismatch after a credited flush is damage, not timing: one warning line of its own, the piece is released as
libtorrent has it, and nothing rechecks it automatically. No libtorrent import: the engine passes what it read."""

from __future__ import annotations

import hashlib
import logging
import os
import threading
from typing import Any

log = logging.getLogger("opening_engine")

WRITTEN_CAP = 5.0  # s a piece had at the seed transition waits for proof before it is released unproven
LISTED = 10  # pieces named in one cap line


class Written:
    """One handle's pieces that turned had while the torrent seeds, until each is proven written. Every method runs
    under ``lock``; the engine never takes its own locks while holding it."""

    def __init__(self, handle: Any, key8: str) -> None:
        self.lock = threading.Lock()
        self.handle, self.key8 = handle, key8
        self.open: set[int] | None = None  # pieces not had (or still queued) at the last look; None: never looked
        self.pending: dict[int, tuple[float, int]] = {}  # piece -> (monotonic time seen had, alert batch then)
        self.check: dict[int, str] = {}  # piece -> "flush" (no hash possible) or "again" (mismatch, rehash on flush)
        self.flushed: set[int] = set()  # pending pieces a flush alert has credited
        self.ask: int | None = None  # flush_cache wanted at the end of an alert batch after this one
        self.round: list[float] | None = None  # [start, by hash, by flush, by cap, damaged] until pending empties
        self.settled = False  # finished, nothing queued or pending at the last look: the tick stops looking

    def see(self, had: list[bool], queue: set[int], seeding: bool, payload: int, mark: int, now: float) -> bool:
        """One look: ``had`` read before ``queue``, ``seeding`` after it, ``mark`` (the alert batch) last. True when
        a piece became pending, so a flush is wanted and the hash thread has work."""
        if not seeding:
            # The queue tells the truth (the engine holds queued had pieces). Pending pieces stay pending: a picker
            # made again after a seed (a priority raised) says nothing about writes before it.
            self.open = {i for i, p in enumerate(had) if not p} | queue
            return False
        if self.open is not None:
            base: Any = self.open
        elif not payload:
            base = ()  # loaded already seeded, nothing downloaded this run: written before this run
        else:
            base = range(len(had))  # seeding at the first look after this run downloaded: unseen history, prove all
        new = [i for i in base if i < len(had) and had[i] and i not in self.pending]
        self.open = {i for i, p in enumerate(had) if not p}
        for i in new:
            self.pending[i] = (now, mark)
        if new:
            self.ask = mark if self.ask is None else max(self.ask, mark)
            if self.round is None:
                self.round = [now, 0, 0, 0, 0]
        return bool(new)

    def cap(self, now: float) -> None:
        """Pieces past WRITTEN_CAP without proof: released as libtorrent has them, one line naming each and why."""
        late = [i for i, (since, _) in self.pending.items() if now - since >= WRITTEN_CAP]
        if not late:
            return
        named = ", ".join(f"{i} ({self._why(i)})" for i in late[:LISTED])
        more = f" and {len(late) - LISTED} more" if len(late) > LISTED else ""
        log.warning("pieces %s: released after %d s without proof they are written: %s%s",
                    self.key8, round(WRITTEN_CAP), named, more)
        for i in late:
            self._release(i, 3, now)

    def _why(self, i: int) -> str:
        c = self.check.get(i)
        if c == "flush":
            return "no hash possible, no flush alert"
        if c == "again":
            return "hash mismatch, no flush alert since"
        return "flushed, not hashed yet" if i in self.flushed else "not hashed yet"

    def flushed_at(self, batch: int, now: float) -> bool:
        """A ``cache_flushed_alert`` for this handle popped in alert batch ``batch``. True when pieces wait on a
        hash (wake the hash thread)."""
        for i, (_, mark) in list(self.pending.items()):
            if batch < mark + 2:
                continue  # maybe posted before the look: proves nothing about this piece's writes
            self.flushed.add(i)
            c = self.check.pop(i, None)
            if c == "flush":
                self._release(i, 2, now)
        return any(i not in self.check for i in self.pending)

    def next_piece(self, focus: list[int]) -> tuple[tuple[int, int], int, bool] | None:
        """The pending piece to hash next: the nearest at or after a reader's position first, then in order. Returns
        (rank, piece, already flushed) or None."""
        best = None
        for i in self.pending:
            if i in self.check:
                continue
            ahead = [i - p for p in focus if i >= p]
            rank = (0, min(ahead)) if ahead else (1, i)
            if best is None or rank < best[0]:
                best = (rank, i, i in self.flushed)
        return best

    def result(self, i: int, proof: bool | None, was_flushed: bool, batch: int, now: float) -> None:
        """The hash thread's answer for piece ``i``: True written, False not (yet), None can't be computed.
        ``was_flushed``: a flush was credited before the bytes were read."""
        if i not in self.pending or i in self.check:
            return  # released meanwhile (the cap)
        if proof is True:
            self._release(i, 1, now)
        elif proof is None:
            if i in self.flushed:
                self._release(i, 2, now)
            else:
                self.check[i] = "flush"  # the flush asked for at the transition credits it
        elif was_flushed:
            log.warning("piece %s %d: does not match its hash after a flush; damage, not timing. Released as "
                        "libtorrent has it; no recheck", self.key8, i)
            self._release(i, 4, now)
        elif i not in self.flushed:
            self.check[i] = "again"
            self.ask = batch if self.ask is None else max(self.ask, batch)
        # else: credited while it was read, so read again (it stays unchecked)

    def _release(self, i: int, how: int, now: float) -> None:
        self.pending.pop(i, None)
        self.check.pop(i, None)
        self.flushed.discard(i)
        r = self.round
        if r is None:
            return
        r[how] += 1
        if not self.pending:
            log.info("pieces %s: %d had while seeding, proven written in %d ms: %d by hash, %d by flush; %d released "
                     "unproven after %d s, %d damaged", self.key8, sum(r[1:]), round((now - r[0]) * 1000), r[1],
                     r[2], r[3], round(WRITTEN_CAP), r[4])
            self.round = None


def piece_proof(ti: Any, i: int, prios: list[int], save_path: str, pad_flag: int) -> bool | None:
    """Do piece ``i``'s bytes in the files hash to its v1 hash? None when that can't be computed: a v2-only torrent,
    a piece reaching into a file not kept whole (priority 0: its bytes are in libtorrent's part file), a file that
    is not there, or any error."""
    try:
        if not ti.info_hashes().has_v1():
            return None
        fs = ti.files()
        sha = hashlib.sha1(usedforsecurity=False)  # BitTorrent v1's piece hash
        for s in ti.map_block(i, 0, ti.piece_size(i)):
            f, size = s.file_index, s.size
            if fs.file_flags(f) & pad_flag:
                sha.update(bytes(size))
                continue
            if f < len(prios) and prios[f] == 0:
                return None
            fd = os.open(os.path.join(save_path, fs.file_path(f)), os.O_RDONLY)
            try:
                data = os.pread(fd, size, s.offset)
            finally:
                os.close(fd)
            if len(data) < size:
                return False  # the file does not reach that far yet
            sha.update(data)
        return sha.digest() == bytes(ti.hash_for_piece(i))
    except FileNotFoundError:
        return None
    except Exception:  # noqa: BLE001 - no proof is not a failure: the flush or the cap decides
        log.debug("piece %d: no hash proof", i, exc_info=True)
        return None
