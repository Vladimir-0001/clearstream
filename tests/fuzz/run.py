"""Run Clearstream's fuzz harnesses from the command line (day 31; docs/FUZZING.md).

    python -m tests.fuzz.run --list
    python -m tests.fuzz.run --mode ci [--seed 31] [HARNESS...]                 # CI's runs, every harness by default
    python -m tests.fuzz.run --mode deep --seconds 600 --out DIR [HARNESS...]   # deep mode, seconds per harness
    python -m tests.fuzz.run --mode deep --budget 7200 --out DIR [HARNESS...]   # the nightly run (scripts/fuzz/deep.sh)
    python -m tests.fuzz.run --replay FILE --harness NAME                         # one input, with its traceback

Deep mode keeps its corpus in DIR/corpus/HARNESS/, writes each new finding (minimised) to DIR/findings/HARNESS/ID.bin
with ID.txt beside it, and DIR/summary.json. A finding already saved under DIR/findings (or in the repository's
tests/fuzz/regressions/) is a known one: listed, not written again. Exit status: 1 when there is a new finding.

``--budget S`` (day 32): the whole run's wall clock, shared by the harnesses still to run, each given what is left
less RESERVE s per harness (its setup, minimising, teardown), so one that overruns shortens the rest instead of the
run outliving its window. The first night split 2 h by a guessed 12 harnesses; there were 16, and deep.sh's own
deadline killed the 16th (exit 124). summary.json is rewritten after every harness, so a killed run keeps its numbers.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

from tests.fuzz import engine

RESERVE = 45.0  # s per harness still to run, kept back from --budget for setup, minimising and teardown
MIN_SECONDS = 30.0  # a harness given less than this is skipped ("no budget left"), not run for a moment


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("harnesses", nargs="*")
    p.add_argument("--list", action="store_true")
    p.add_argument("--mode", choices=["ci", "deep"], default="ci")
    p.add_argument("--seed", type=int, default=31)
    p.add_argument("--runs", type=int, default=None, help="CI mode: runs per harness (default: each harness's own)")
    p.add_argument("--seconds", type=float, default=300.0, help="deep mode: seconds per harness")
    p.add_argument("--budget", type=float, default=None, help="deep mode: the whole run's seconds, shared out")
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--replay", type=Path, default=None)
    p.add_argument("--harness", default=None)
    a = p.parse_args(argv)
    registry = engine.load_all()
    if a.list:
        for name, h in sorted(registry.items()):
            why = h.needs() if h.needs else None
            print(f"{name:28} ci_runs={h.ci_runs:<6} targets={','.join(h.targets)}{f'  (skipped: {why})' if why else ''}")
        return 0
    if a.replay:
        h = registry[a.harness]
        if h.setup:
            h.setup()
        try:
            exc = engine.run_one(h, a.replay.read_bytes())
        finally:
            if h.teardown:
                h.teardown()
        if exc is None:
            print("passes")
            return 0
        traceback.print_exception(type(exc), exc, exc.__traceback__)
        return 1
    names = a.harnesses or sorted(registry)
    out = a.out
    if out:
        (out / "findings").mkdir(parents=True, exist_ok=True)
    known = {p.stem for p in engine.REGRESSIONS.rglob("*.bin")}
    if out:
        known |= {p.stem for p in (out / "findings").rglob("*.bin")}
    results, new = [], 0
    start = time.monotonic()
    for i, name in enumerate(names):
        h = registry[name]
        seconds = a.seconds
        if a.budget is not None:
            left = len(names) - i
            seconds = (a.budget - (time.monotonic() - start) - RESERVE * left) / left
            if seconds < MIN_SECONDS:
                print(f"{name}: skipped, no budget left ({a.budget:.0f} s spent)", flush=True)
                continue
        def save(f: engine.Finding) -> None:  # at once: a run that dies later keeps what it found
            if out and f.id not in known:
                engine.save_finding(f, out / "findings")

        r = engine.fuzz(h, seed=a.seed, mode=a.mode, runs=a.runs, seconds=seconds,
                        corpus_dir=(out / "corpus" / name) if out else None, log=lambda s: print(s, flush=True),
                        on_finding=save)
        results.append(r)
        for f in r.findings.values():
            fresh = f.id not in known
            new += fresh
            print(f"  {'NEW ' if fresh else 'known'} {f.id} {f.signature}: {f.summary[:160]}")
        print(f"{name}: {r.runs} runs, {r.edges} edges, corpus {r.corpus}, {r.seconds:.1f} s"
              f"{f', skipped: {r.skipped}' if r.skipped else ''}, {len(r.findings)} finding(s)", flush=True)
        if out:
            engine.write_summary(results, out / "summary.json")
    if out:
        engine.write_summary(results, out / "summary.json")
    else:
        print(json.dumps([r.summary() for r in results], indent=1))
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
