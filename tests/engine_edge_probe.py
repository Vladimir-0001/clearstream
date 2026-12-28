"""Owner bug #84 probe (docs/OPENING-ENGINE.md "Had means written"): can Gate read a piece, or a finished file, that
the engine calls had before libtorrent has written it? Not a test (pytest doesn't collect it): run it by hand under CI
load, in the CI image with the real bindings, ``python tests/engine_edge_probe.py SECONDS``.

Presses alternate, per lap of CONFIGS, between the engine as shipped and its off switch
(``CLEARSTREAM_ENGINE_SERVE_UNWRITTEN=1``: libtorrent's "had", as before the fix), on the same tree. In each press a
reader chases the pieces as they turn had, as Gate does: it asks the real Engine's piece map (``piece_states``,
in-process, no HTTP margin: harsher than production) every ``poll`` and reads each new had piece from the file by path,
comparing every byte with the source. It also asks the torrent's progress each time, and the moment that reads 1 (Gate
then reads the file from disk without asking for pieces, app/partial.py ``_find``) it reads every piece it hasn't yet.
When every piece is had, the whole file is hashed; if it differs, again every second for 60 s.

Counted per press (one JSON row to stdout; no titles, no network beyond loopback):
- edge_pieces: pieces read within EDGE of the map answer that first showed them had (the at-risk reads);
- wrong / done_wrong: a piece read wrong after the map / after progress 1; healed: right when read again 1 s later;
- whole_ok, whole_settled_s: the full-file hash at the end, and how long it took to match if it didn't at once;
- held, held_ms: pieces the engine held as unwritten and the ms it held each (its log line).
A press ends when every piece is had, or after STALL seconds with no new had piece (``stalled``; no wall-clock cut).
The runner pauses the container while a desk gate runs; a gap over FROZEN between two looks is that pause
(``frozen_s``), not a stall.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.getcwd())
from tests.engine_swarm import MiB, swarm

SWITCH = "CLEARSTREAM_ENGINE_SERVE_UNWRITTEN"
CONFIGS = [(1, 2, 0.25), (1, 2, 0.01), (4, 8, 0.25), (4, 8, 0.01), (16, 16, 0.25), (16, 16, 0.01)]  # piece, rate MiB, poll s
PIECES = 30
EDGE = 0.1
STALL = 600
SETTLE = 60
FROZEN = 30
HELD = re.compile(r"piece \w+ \d+: had (\d+) ms before it was written")


class Held(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.ms: list[int] = []

    def emit(self, record: logging.LogRecord) -> None:
        if m := HELD.match(record.getMessage()):
            self.ms.append(int(m.group(1)))


def _read(path: Path, start: int, end: int) -> bytes:
    with path.open("rb") as f:
        f.seek(start)
        return f.read(end - start)


def _digest(path: Path) -> bytes:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(MiB):
            h.update(chunk)
    return h.digest()


def press(base: Path, piece_mib: int, rate_mib: int, poll: float, n: int, unfixed: bool) -> dict:
    if unfixed:
        os.environ[SWITCH] = "1"
    else:
        os.environ.pop(SWITCH, None)
    piece = piece_mib * MiB
    size = PIECES * piece - 12345  # a short last piece, like a real file
    row = dict(n=n, arm="unfixed" if unfixed else "fixed", piece_mib=piece_mib, rate_mib=rate_mib, poll=poll,
               edge_pieces=0, read_5ms=0, read_20ms=0, served=0, wrong=0, done_wrong=0, healed=0, still_wrong=0,
               stalled=False)
    held = Held()
    logging.getLogger("opening_engine").addHandler(held)
    logging.getLogger("opening_engine").setLevel(logging.INFO)
    t0 = time.monotonic()
    try:
        with swarm(base, [size], rate=rate_mib * MiB, piece=piece, name=f"Edge.{n}.mkv") as (run, made, _s, _t):
            src = made.files[0]
            key = run.engine.add(torrent=made.torrent, magnet=None, save_path="", category="clearstream", play=True)
            path = run.downloads / made.name
            span = lambda i: (i * piece, min(size, (i + 1) * piece))  # noqa: E731

            def check(i: int, what: str, answered: float, edge: bool) -> None:
                start, end = span(i)
                got = _read(path, start, end)
                read_at = time.monotonic() - answered
                if edge and read_at <= EDGE:
                    row["edge_pieces"] += 1
                    row["read_5ms"] += read_at <= 0.005
                    row["read_20ms"] += read_at <= 0.020
                row["served"] += len(got)
                want = _read(src, start, end)
                if got == want:
                    return
                row[what] += 1
                bad = sum(1 for a, b in zip(got, want, strict=False) if a != b) + abs(len(got) - len(want))
                zeros = got.count(0) == len(got)
                time.sleep(1.0)
                again = _read(path, start, end) == want
                row["healed" if again else "still_wrong"] += 1
                row.setdefault("events", []).append(dict(piece=i, last=i == made.num_pieces - 1, route=what,
                                                         edge=edge, read_ms=round(read_at * 1000, 2), bad_bytes=bad,
                                                         zeros=zeros, healed_1s=again))

            want, seen, done_read = 0, set(), False
            last_new = prev = time.monotonic()
            while len(seen) < made.num_pieces or want < made.num_pieces:
                states = run.engine.piece_states(key)
                answered = time.monotonic()
                if answered - prev > FROZEN:  # the runner paused the container (a desk gate): not a stall
                    last_new += answered - prev
                    row["frozen_s"] = round(row.get("frozen_s", 0) + answered - prev)
                prev = answered
                new = {i for i, s in enumerate(states) if s == 2} - seen
                if new:
                    seen |= new
                    last_new = answered
                elif answered - last_new > STALL:
                    row["stalled"] = True
                    break
                if not done_read and path.exists() and run.engine.info(key, run.engine.entry(key))["progress"] >= 1:
                    done_read, done_at = True, time.monotonic()
                    for i in range(want, made.num_pieces):  # Gate reads the finished file without asking
                        check(i, "done_wrong", done_at, edge=False)
                if not states or want >= made.num_pieces or states[want] != 2 or not path.exists():
                    time.sleep(poll)
                    continue
                while want < made.num_pieces and states[want] == 2:
                    check(want, "wrong", answered, edge=want in new)
                    want += 1
            if not row["stalled"]:
                whole = _digest(src)
                row["whole_ok"] = _digest(path) == whole
                if not row["whole_ok"]:
                    settled = time.monotonic()
                    while time.monotonic() - settled < SETTLE and _digest(path) != whole:
                        time.sleep(1.0)
                    ok = _digest(path) == whole
                    row["whole_settled_s" if ok else "whole_still_wrong_s"] = round(time.monotonic() - settled, 1)
                for ev in row.get("events", []):  # every wrong piece, once more at the end
                    ev["right_at_end"] = _read(path, *span(ev["piece"])) == _read(src, *span(ev["piece"]))
            row["held"] = run.engine.entry(key).unwritten_waits
    finally:
        logging.getLogger("opening_engine").removeHandler(held)
    row["held_ms"] = held.ms
    row["secs"] = round(time.monotonic() - t0, 1)
    with open("/proc/loadavg") as f:
        row["load"] = float(f.read().split()[0])
    with contextlib.suppress(OSError):
        row["mem_mib"] = int(Path("/sys/fs/cgroup/memory.current").read_text()) // MiB
    return row


def main() -> None:
    cap = float(sys.argv[1]) if len(sys.argv) > 1 else 3300
    stop = time.monotonic() + cap
    for n, (pm, rm, poll) in zip(itertools.count(), itertools.cycle(CONFIGS)):
        if time.monotonic() > stop:
            break
        unfixed = (n // len(CONFIGS)) % 2 == 1
        base = Path(tempfile.mkdtemp(prefix="edge."))
        try:
            row = press(base, pm, rm, poll, n, unfixed)
        except Exception as e:  # noqa: BLE001 - a broken press is a row
            row = dict(n=n, arm="unfixed" if unfixed else "fixed", piece_mib=pm, rate_mib=rm, poll=poll,
                       broke=f"{type(e).__name__}: {str(e)[:200]}")
        finally:
            shutil.rmtree(base, ignore_errors=True)
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
