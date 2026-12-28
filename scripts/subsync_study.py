#!/usr/bin/env python3
"""Bug #51 study: how today's sync check does on real subtitles (docs/SUBTITLE-LIVE-FIT.md).

    python3 scripts/subsync_study.py DATA OUT.jsonl [--procs 3] [--seed 51] [--only KIND,...]

DATA holds one folder per real file, named by a hash, with copies only (never production's own files):
    speech.json   {"fps": float, "bits": hex}  the soundtrack's speech steps (subsync.read_speech, RES s each)
    en.srt        the subtitle as published
    en.orig.srt   optional: the subtitle as found, before a fit (then en.sync.json's fit is its truth)
    en.sync.json  optional: the published record
and optionally DATA/groups.json {hash: group}: files of one show or season share a group ("other episode" mates).

Each file becomes seeded cases with a known truth (sub second -> film second):
    asis    the file as found
    pal     re-timed by a frame-rate ratio the check scans for (subsync.ratios), plus a shift
    shift   rate 1, shifted 3-60 s
    cut     footage added (or removed) at a fraction of the cues: 1-8 %, the middle, 92-99 %; 3, 6, 10, 20 and 30 s
    palcut  pal plus a 6, 10 or 20 s cut near either end
    other   the cues of another file: two from its own group (another episode), one from another group
Synthetic cases are made only from files whose truth is known (exact, aligned in place, or fitted with a record).

Each case runs subsync._verdict once (today's production check) and is judged on every cue's start: right
(worst <= 0.5 s), near (<= 1 s), WRONG, missed (no fit, the file is off), kept (no fit, the file is already in time),
unknown (no truth). Cases split by file hash into two halves (crc32(hash[:8]) % 2), kept from the rounds that chose
and checked a rule. Output rows carry the first 8 hash characters only.

--cache keeps each case's verdict; the cache is dropped when _verdict, _anchors or _measure change.
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import random
import sys
import zlib
from collections import Counter, defaultdict
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import subsync as s

CUT_AT = (0.01, 0.02, 0.03, 0.05, 0.08, 0.5, 0.92, 0.95, 0.97, 0.98, 0.99)
CUT_BY = (3.0, 6.0, 10.0, 20.0, 30.0)
PALCUT_AT = (0.02, 0.05, 0.95, 0.98)
PALCUT_BY = (6.0, 10.0, 20.0)
DATA: Path
CACHE: dict = {}
VERSION = hashlib.sha256("".join(inspect.getsource(f) for f in (s._verdict, s._anchors, s._measure)).encode()
                         ).hexdigest()[:12]


def truth_of(h: str):
    """(body, g): the subtitle as found and its cue second -> film second, g None when unknown."""
    d = DATA / h
    rec = json.loads((d / "en.sync.json").read_text()) if (d / "en.sync.json").exists() else {}
    orig, status = (d / "en.orig.srt").exists(), rec.get("status")
    body = (d / ("en.orig.srt" if orig else "en.srt")).read_bytes()
    if not orig and status in ("aligned", "exact"):
        return body, (lambda x: x)
    if orig and status == "aligned" and rec.get("a"):
        a, b, cut, after = rec["a"], rec["b"], rec.get("cut"), rec.get("after") or 0.0
        return body, (lambda x: a * x + (after if cut is not None and x >= cut else b))
    return body, None


def cases(seed: int) -> list[tuple]:
    hashes = sorted(p.name for p in DATA.iterdir() if (p / "speech.json").exists())
    groups = json.loads((DATA / "groups.json").read_text()) if (DATA / "groups.json").exists() else {}
    out = []
    for h in hashes:
        rnd = random.Random(f"{seed}:{h}")  # noqa: S311 - seeded cases, not secrets
        fps = json.loads((DATA / h / "speech.json").read_text())["fps"]
        out.append((h, "asis", None))
        mates = [x for x in hashes if x != h and groups.get(x) is not None and groups.get(x) == groups.get(h)]
        strangers = [x for x in hashes if x != h and x not in mates]
        for m in rnd.sample(mates, min(2, len(mates))) + rnd.sample(strangers, 1):
            out.append((h, "other", m))
        if truth_of(h)[1] is None:
            continue
        rates = s.ratios(fps)[1:]
        for r in rnd.sample(rates, min(3, len(rates))):
            out.append((h, "pal", [r, round(rnd.uniform(-40, 40), 1)]))
        out.append((h, "shift", [1.0, round(rnd.choice((-1, 1)) * rnd.uniform(3, 60), 1)]))
        for c in CUT_AT:
            for d in CUT_BY:
                out.append((h, "cut", [c, rnd.choice((-1, 1)) * d]))
        if rates:
            for c in PALCUT_AT:
                for d in PALCUT_BY:
                    out.append((h, "palcut", [rates[0], round(rnd.uniform(-40, 40), 1), c, rnd.choice((-1, 1)) * d]))
    return out


def _cut(spans, c_frac, d):
    """Footage d s long added (d > 0) or removed (d < 0) just before the cue at c_frac. -> (spans, sub -> body)."""
    cpos = spans[min(len(spans) - 1, int(len(spans) * c_frac))][0] - 0.5
    if d > 0:
        spans = [(x + d, y + d) if x >= cpos else (x, y) for x, y in spans]
    else:
        spans = [(x + d, y + d) if x >= cpos - d else (x, y) for x, y in spans if not cpos <= x < cpos - d]
    return spans, (lambda t: t - d if t >= cpos else t)


def build(case):
    """(spans in the case's sub seconds, truth: sub second -> film second, or None for 'no fit is right')."""
    h, kind, arg = case
    if kind == "other":
        return s.cues(truth_of(arg)[0]), None
    body, g = truth_of(h)
    spans = s.cues(body)
    if kind == "asis":
        return spans, g if g is not None else "unknown"
    if kind == "cut":
        spans, back = _cut(spans, *arg)
    else:
        back = lambda t: t  # noqa: E731
        if kind == "palcut":
            spans, back = _cut(spans, arg[2], arg[3])
        r, b0 = arg[0], arg[1]
        spans = [((x - b0) / r, (y - b0) / r) for x, y in spans]
        back = (lambda t, f=back: f(r * t + b0))  # noqa: E731
    spans = [(x, y) for x, y in spans if x >= 0]  # a real file has no cue before 0
    return spans, (lambda t: g(back(t)))


def judge(spans, truth, fit) -> dict:
    if truth == "unknown":
        return {"label": "unknown"}
    if truth is None:
        return {"label": "WRONG" if fit else "kept"}
    a, b, cut, after = fit if fit else (1.0, 0.0, None, 0.0)
    # Cue starts only: a cue that starts before a cut and ends after it has no single true end.
    errs = [abs(a * x + (after if cut is not None and x >= cut else b) - truth(x)) for x, _ in spans]
    worst = max(errs)
    off = sum(e > 0.5 for e in errs)
    if not fit:
        return {"label": "kept" if worst <= 0.5 else "missed", "worst": round(worst, 2), "off": off}
    return {"label": "right" if worst <= 0.5 else "near" if worst <= 1.0 else "WRONG", "worst": round(worst, 2),
            "off": off}


def key(case) -> str:
    return json.dumps([case[0][:8], case[1], case[2][:8] if case[1] == "other" else case[2]])


def run(case):
    h, kind, arg = case
    spans, truth = build(case)
    d = json.loads((DATA / h / "speech.json").read_text())
    speech, fps = int(d["bits"], 16), d["fps"]
    cached = CACHE.get(key(case))
    if cached is None:
        verdict, found = s._verdict(spans, speech, fps)
        cached = {"verdict": verdict, "fit": found and [found.a, found.b, found.cut, found.after]}
    fit = cached["fit"]
    return {"key": key(case), "h": h[:8], "kind": kind, "arg": arg[:8] if kind == "other" else arg,
            "half": "held-out" if zlib.crc32(h[:8].encode()) % 2 else "chose", "cues": len(spans), "cache": cached,
            "label": judge(spans, truth, fit), "fit": fit and [round(fit[0], 6), round(fit[1], 2)]}


def init(data, cache):
    global DATA, CACHE
    DATA, CACHE = data, cache
    os.nice(19)


def report(rows):
    print(f"{len(rows)} cases, {len({r['h'] for r in rows})} files")
    table = defaultdict(Counter)
    for r in rows:
        table[(r["kind"], r["half"])][r["label"]["label"]] += 1
    for (kind, half), c in sorted(table.items()):
        print(f"{kind:7} {half:9} " + ", ".join(f"{label} {v}" for label, v in sorted(c.items())))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("data", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--procs", type=int, default=3)
    ap.add_argument("--seed", type=int, default=51)
    ap.add_argument("--only", default="")
    ap.add_argument("--cache", type=Path)
    args = ap.parse_args()
    global DATA
    DATA = args.data
    cache = {}
    if args.cache and args.cache.exists():
        stored = json.loads(args.cache.read_text())
        cache = stored["cases"] if stored.get("version") == VERSION else {}
    todo = [c for c in cases(args.seed) if not args.only or c[1] in args.only.split(",")]
    rows = []
    with Pool(args.procs, init, (args.data, cache)) as pool:
        for r in pool.imap_unordered(run, todo, chunksize=4):
            rows.append(r)
    rows.sort(key=lambda r: r["key"])
    with args.out.open("w") as w:
        for r in rows:
            w.write(json.dumps(r) + "\n")
    if args.cache:
        cache.update({r["key"]: r["cache"] for r in rows})
        args.cache.write_text(json.dumps({"version": VERSION, "cases": cache}))
    report(rows)


if __name__ == "__main__":
    main()
