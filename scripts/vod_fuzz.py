"""Playback fuzzer for native HLS (iPhone) fragments.

Plays the server side of many "press Play / resume / seek" sequences against real library files
with the real ``app.vod`` code, and checks every fragment the way a picky native player would:

* both audio and video present;
* audio audible wherever the source is audible at the same moment (catches "no audio on load");
* each track exactly contiguous with the previous fragment of the same encoder;
* audio and video starting together, and near the playlist boundary;
* the joined fragments decoding without FFmpeg errors.

Run inside the app container (it needs the media roots, FFmpeg and the app package):

    docker exec -w /srv -e PYTHONPATH=/srv clearstream-app \
        python scripts/vod_fuzz.py --files 6 --cases 4 --seed 1

``--ids 327,27088`` targets specific media rows; ``--json`` prints machine-readable results.
Exit status 1 when any check fails. It reads media and writes only under a scratch directory
in the HLS RAM disk, which it removes.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from app import transcode, vod
from app.config import Settings

SILENT_DB = -70.0  # mean volume at or below this counts as silence
AUDIBLE_DB = -45.0  # source louder than this must not come out silent


def _child(data: bytes, parent: tuple, kind: bytes):
    return next((box for box in vod._boxes(data, parent[1], parent[2]) if box[0] == kind), None)


def spans(init: bytes, media: bytes) -> dict[str, tuple[float, float]]:
    """Per track kind ("vide"/"soun"): first decode time and end, in seconds."""
    moov = next(box for box in vod._boxes(init) if box[0] == b"moov")
    tracks, defaults = {}, {}
    for box in vod._boxes(init, moov[1], moov[2]):
        if box[0] == b"trak":
            tkhd = _child(init, box, b"tkhd")
            mdia = _child(init, box, b"mdia")
            mdhd, hdlr = _child(init, mdia, b"mdhd"), _child(init, mdia, b"hdlr")
            track = int.from_bytes(init[tkhd[1] + (20 if init[tkhd[1]] == 1 else 12):][:4], "big")
            scale = int.from_bytes(init[mdhd[1] + (20 if init[mdhd[1]] == 1 else 12):][:4], "big")
            tracks[track] = (scale, init[hdlr[1] + 8:hdlr[1] + 12].decode(errors="replace"))
        elif box[0] == b"mvex":
            for trex in vod._boxes(init, box[1], box[2]):
                if trex[0] == b"trex":
                    defaults[int.from_bytes(init[trex[1] + 4:trex[1] + 8], "big")] = int.from_bytes(
                        init[trex[1] + 12:trex[1] + 16], "big")
    out: dict[str, list[float]] = {}
    for moof in vod._boxes(media):
        if moof[0] != b"moof":
            continue
        for traf in vod._boxes(media, moof[1], moof[2]):
            if traf[0] != b"traf":
                continue
            tfhd, tfdt = _child(media, traf, b"tfhd"), _child(media, traf, b"tfdt")
            flags = int.from_bytes(media[tfhd[1] + 1:tfhd[1] + 4], "big")
            track = int.from_bytes(media[tfhd[1] + 4:tfhd[1] + 8], "big")
            at = tfhd[1] + 8 + (8 if flags & 1 else 0) + (4 if flags & 2 else 0)
            default = int.from_bytes(media[at:at + 4], "big") if flags & 8 else defaults.get(track, 0)
            width = 8 if media[tfdt[1]] == 1 else 4
            start = int.from_bytes(media[tfdt[1] + 4:tfdt[1] + 4 + width], "big")
            total = 0
            for trun in vod._boxes(media, traf[1], traf[2]):
                if trun[0] != b"trun":
                    continue
                tflags = int.from_bytes(media[trun[1] + 1:trun[1] + 4], "big")
                count = int.from_bytes(media[trun[1] + 4:trun[1] + 8], "big")
                at = trun[1] + 8 + (4 if tflags & 1 else 0) + (4 if tflags & 4 else 0)
                step = 4 * sum(bool(tflags & bit) for bit in (0x100, 0x200, 0x400, 0x800))
                for _ in range(count):
                    total += int.from_bytes(media[at:at + 4], "big") if tflags & 0x100 else default
                    at += step
            scale, kind = tracks[track]
            first, end = start / scale, (start + total) / scale
            if kind in out:
                out[kind] = [min(out[kind][0], first), max(out[kind][1], end)]
            else:
                out[kind] = [first, end]
    return {kind: (a, b) for kind, (a, b) in out.items()}


def mean_volume(args: list[str]) -> float | None:
    """Mean volume in dB of the first audio stream FFmpeg reads with ``args`` (None: no audio)."""
    run = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", *args, "-vn", "-af", "volumedetect",  # noqa: S603, S607
                          "-f", "null", "-"], capture_output=True, text=True, timeout=120, check=False)
    found = re.search(r"mean_volume:\s*(-?[\d.]+|-inf) dB", run.stderr)
    if not found:
        return None
    return -200.0 if found[1] == "-inf" else float(found[1])


def decode_errors(path: Path) -> list[str]:
    run = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-f", "null", "-"],  # noqa: S603, S607
                         capture_output=True, text=True, timeout=300, check=False)
    return [line for line in run.stderr.splitlines() if line.strip()][:5]


async def sequence(s: vod.VodSession, start: int, length: int, source: Path, audio: int, scratch: Path,
                   problems: list[str], warnings: list[str]) -> dict:
    """Request ``length`` consecutive fragments from ``start`` like a native player, and check them."""
    source_path = source
    count = len(s.boundaries) - 1
    indexes = list(range(start, min(count, start + length)))
    prev: dict[str, float] = {}
    pieces: list[bytes] = []
    init0 = None
    started = time.monotonic()
    first_ms = None
    for i in indexes:
        init = await vod.file(s, f"init{i:05d}.mp4")
        media = await vod.file(s, f"seg{i:05d}.m4s")
        if first_ms is None:
            first_ms = (time.monotonic() - started) * 1000
        found = spans(init, media)
        label = f"#{i}"
        if set(found) != {"vide", "soun"}:
            a, b = s.boundaries[i], s.boundaries[i + 1]
            window = ["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}"]
            source = mean_volume([*window, "-i", str(source_path), "-map", f"0:a:{audio}"])
            if source is None:  # the file itself has no audio here: a damaged download, not playback
                warnings.append(f"{label}: source file has no audio at {a:.0f}s")
            else:
                problems.append(f"{label}: tracks {sorted(found)} although the source has audio ({source:.0f} dB)")
            continue
        va, aa = found["vide"][0], found["soun"][0]
        if abs(aa - va) > 0.12:
            problems.append(f"{label}: audio starts {1000 * (aa - va):+.0f} ms from video")
        if abs(va - s.boundaries[i]) > 0.15:
            problems.append(f"{label}: starts {va:.3f}s, playlist says {s.boundaries[i]:.3f}s")
        for kind, (a, _b) in found.items():
            if kind in prev and abs(a - prev[kind]) > 0.0015:
                problems.append(f"{label}: {kind} gap/overlap {1000 * (a - prev[kind]):+.1f} ms")
        prev = {kind: b for kind, (_a, b) in found.items()}
        if init0 is None:
            init0 = init
        elif init != init0:  # a new encoder (seek inside the sequence) starts a new join
            prev = {}
        pieces.append(media)
    if init0 is None:
        return {"first_ms": first_ms}
    joined = scratch / f"seq{start}.mp4"
    joined.write_bytes(init0 + b"".join(pieces))
    for err in decode_errors(joined):
        problems.append(f"decode #{start}+: {err[:120]}")
    a, b = s.boundaries[indexes[0]], s.boundaries[indexes[-1] + 1]
    out_db = mean_volume(["-i", str(joined)])
    src_db = mean_volume(["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(source), "-map", f"0:a:{audio}"])
    if out_db is None:
        if src_db is None:
            warnings.append(f"#{start}+: source file has no audio here")
        else:
            problems.append(f"#{start}+: no decodable audio")
    elif src_db is not None and src_db > AUDIBLE_DB and out_db <= SILENT_DB:
        problems.append(f"#{start}+: SILENT audio ({out_db:.0f} dB) where the source is {src_db:.0f} dB")
    elif src_db is not None and out_db < src_db - 12:
        problems.append(f"#{start}+: audio {out_db:.0f} dB vs source {src_db:.0f} dB")
    return {"first_ms": round(first_ms or 0), "out_db": out_db, "src_db": src_db}


async def fuzz_file(row: tuple, settings: Settings, rng: random.Random, cases: int, scratch: Path) -> dict:
    root_index, rel, size, mtime, mime, media_id = row
    path = Path(settings.media_roots[root_index]) / rel
    info = await transcode.probe(path, mime or "video/x-matroska")
    audio = max(0, next((i for i, a in enumerate(info.get("audio") or []) if a.get("default")), 0))
    result = {"id": media_id, "file": path.name[:60], "copy_video": info.get("copy_video"), "cases": []}
    duration = transcode._float(info.get("duration")) or 0
    # Always: from the start, and a resume point; then random starts with a seek inside.
    starts = [0.0, rng.uniform(0.05, 0.9) * duration] + [rng.uniform(0, 0.95) * duration for _ in range(cases)]
    for start_at in starts:
        problems: list[str] = []
        warnings: list[str] = []
        s = await vod.start(path, info, start_at, audio, scratch / "hls", (int(size), float(mtime)))
        try:
            first = next(i for i, b in enumerate(s.boundaries[1:]) if b > s.start)
            case = {"start": round(start_at, 1), "fragment": first, "copy": s.info["copy_video"]}
            case |= await sequence(s, first, 4, path, audio, scratch, problems, warnings)
            seek = rng.randrange(0, len(s.boundaries) - 1)
            case["seek"] = seek
            await sequence(s, seek, 3, path, audio, scratch, problems, warnings)
        except Exception as exc:  # noqa: BLE001 - every failure is a finding
            problems.append(f"error: {type(exc).__name__}: {exc}"[:200])
            case = {"start": round(start_at, 1)}
        finally:
            await vod.stop(s.id)
        case["problems"] = problems
        case["warnings"] = sorted(set(warnings))
        result["cases"].append(case)
    return result


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--files", type=int, default=6)
    parser.add_argument("--cases", type=int, default=3, help="random starts per file (plus start and resume)")
    parser.add_argument("--seed", type=int, default=int(time.time()))
    parser.add_argument("--ids", default="", help="comma-separated media ids instead of a random sample")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    rng = random.Random(args.seed)  # noqa: S311 - test sampling, not security
    db = sqlite3.connect(f"file:{settings.db_path}?mode=ro", uri=True)
    rows = db.execute("SELECT root_index, rel_path, size, mtime, mime, id FROM media WHERE kind='video'").fetchall()
    if args.ids:
        wanted = {int(x) for x in args.ids.split(",")}
        rows = [r for r in rows if r[5] in wanted]
    else:
        rows = rng.sample(rows, min(args.files, len(rows)))
    scratch = settings.hls_cache_dir / ".vod-fuzz"
    shutil.rmtree(scratch, True)
    scratch.mkdir(parents=True)
    results = []
    try:
        for row in rows:
            try:
                results.append(await fuzz_file(row, settings, rng, args.cases, scratch))
            except Exception as exc:  # noqa: BLE001
                failure = {"problems": [f"setup: {exc}"[:200]]}
                results.append({"id": row[5], "file": Path(row[1]).name[:60], "cases": [failure]})
            if not args.json:
                r = results[-1]
                bad = [c for c in r["cases"] if c.get("problems")]
                status = "FAIL" if bad else "ok  "
                print(f"{status} {r['id']:>6} copy={r.get('copy_video')!s:5} {r['file']}", flush=True)
                for c in bad:
                    for p in c["problems"][:6]:
                        print(f"        start {c.get('start')}s: {p}", flush=True)
                notes = sorted({w for c in r["cases"] for w in c.get("warnings", [])})
                if notes:
                    more = f" (+{len(notes) - 1} more)" if len(notes) > 1 else ""
                    print(f"        source defect: {notes[0]}{more}")
    finally:
        await vod.stop_all()
        shutil.rmtree(scratch, True)
    failed = sum(bool(c.get("problems")) for r in results for c in r["cases"])
    total = sum(len(r["cases"]) for r in results)
    if args.json:
        print(json.dumps({"seed": args.seed, "failed": failed, "cases": total, "results": results}, indent=1))
    else:
        print(f"seed {args.seed}: {total - failed}/{total} cases clean")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
