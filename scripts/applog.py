#!/usr/bin/env python3
"""Read the app's persisted log (app.log and its rotated copies), oldest line first (day 32).

    scripts/applog.py [--dir DIR] [--since 12h|90m|2026-12-05T04:00Z] [--until ...] [--level WARNING] [--status 500]
                      [--tracebacks] [--grep TEXT] [--tail N] [--count]

DIR defaults to $CLEARSTREAM_LOG_DIR, else ./volumes/data/logs. It only reads: the lines stay as the app wrote
them (JSON, one per line; the same fields `docker logs` shows). ``--status 500`` keeps access lines with status >= 500;
``--tracebacks`` keeps lines that carry an ``exc``; ``--level`` is a minimum. Lines that aren't JSON are kept only
without a filter. Exit 0 with output, 1 when no line matched, 2 for a usage error or no log file.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def printable(line: str) -> str:
    """A line for a terminal: a text line (not JSON, which escapes them already) may carry an ESC or other control
    character that a terminal would act on. Each becomes ``?``."""
    return _CONTROL.sub("?", line)


def parse_when(text: str, now: datetime) -> datetime:
    m = re.fullmatch(r"(\d+)([mhd])", text)
    if m:
        unit = {"m": "minutes", "h": "hours", "d": "days"}[m.group(2)]
        return now - timedelta(**{unit: int(m.group(1))})
    when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def log_files(folder: Path) -> list[Path]:
    """app.log.N (oldest = highest N) first, then app.log."""
    rotated = sorted((p for p in folder.glob("app.log.*") if p.suffix[1:].isdigit()), key=lambda p: -int(p.suffix[1:]))
    return rotated + ([folder / "app.log"] if (folder / "app.log").is_file() else [])


def matches(line: str, args: argparse.Namespace, since: datetime | None, until: datetime | None) -> bool:
    filtering = any((since, until, args.level, args.status, args.tracebacks))
    try:
        rec = json.loads(line)
        if not isinstance(rec, dict):
            raise ValueError
    except ValueError:
        return not filtering and (not args.grep or args.grep in line)
    if since or until:
        try:
            ts = datetime.fromisoformat(str(rec["ts"]))
        except (KeyError, ValueError):
            return False
        if (since and ts < since) or (until and ts > until):
            return False
    if args.level and LEVELS.get(str(rec.get("level")), 0) < LEVELS[args.level]:
        return False
    if args.status and not (isinstance(rec.get("status"), int) and rec["status"] >= args.status):
        return False
    if args.tracebacks and "exc" not in rec:
        return False
    return not args.grep or args.grep in line


def main(argv: list[str] | None = None, now: datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dir", default=os.environ.get("CLEARSTREAM_LOG_DIR") or "volumes/data/logs")
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--level", choices=sorted(LEVELS))
    ap.add_argument("--status", type=int, metavar="CODE")
    ap.add_argument("--tracebacks", action="store_true")
    ap.add_argument("--grep")
    ap.add_argument("--tail", type=int, metavar="N")
    ap.add_argument("--count", action="store_true")
    args = ap.parse_args(argv)
    if args.tail is not None and args.tail < 0:
        print("applog: --tail takes a number of lines, 0 or more", file=sys.stderr)
        return 2
    now = now or datetime.now(timezone.utc)
    try:
        since = parse_when(args.since, now) if args.since else None
        until = parse_when(args.until, now) if args.until else None
    except ValueError:
        print("applog: --since/--until take 12h, 90m, 2d or an ISO time", file=sys.stderr)
        return 2
    files = log_files(Path(args.dir))
    if not files:
        print(f"applog: no app.log in {args.dir}", file=sys.stderr)
        return 2
    kept: deque[str] = deque(maxlen=args.tail or None)
    total = 0
    for path in files:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.rstrip("\n")
                if line and matches(line, args, since, until):
                    total += 1
                    kept.append(line)
    if args.count:
        print(total)
    else:
        for line in kept:
            print(printable(line))
    return 0 if total else 1


if __name__ == "__main__":
    raise SystemExit(main())
