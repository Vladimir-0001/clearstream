#!/usr/bin/env python3
"""Where a line and column of a served JS file is in its source (docs/FRONTEND-PERFORMANCE.md "Day 47: lean").

The server sends JS stripped (app/strip.py): no comments or indentation, a closing bracket's line joined to the one
above (day 29) and, in the web app.js, a line after a statement's ";" joined to it (day 47, ~4,300 served lines for
~12,100 source lines), then each "/static/NAME" in it versioned ("?v=" and 20 hex characters, app/assets.py). A
phone's stack trace names the served line and column; this rebuilds the served file from the files in ``--static``
exactly as app/assets.py Assets does and answers with the source's. It runs offline on a checkout (stdlib only, no
source maps are served or written). Paste the frame as the trace shows it, or just LINE:COLUMN:

    python3 scripts/served-where.py 'at go (https://host/static/app.js?v=05dbfc9b76904f9a8e87:812:40)'
    python3 scripts/served-where.py 812:40 --file app.js
    python3 scripts/served-where.py 'https://host/static/system.js?v=5f76d9f5e9f77118610f&again=1:1:1'

(on the day-47 release: app/static/app.js:2785:29 and app/static/system.js:5:1). A URL is parsed whole, so it names
the file and other query parameters (a retried import's "again=N") are read past; one that isn't "/static/NAME" is
refused, and only a bare LINE:COLUMN falls back to ``--file`` (default app.js).

The "?v=" in the frame is checked against the rebuilt file's version; a different one means the trace came from
another release: run this on that release's files (e.g. ``git archive <tag> app | tar -x -C DIR`` and ``--static
DIR/app/static``). Lines and columns count from 1; columns in UTF-16 units, as browsers report them. A column that
isn't on its line (0, past the end, or inside a surrogate pair) is refused. Sources are read as raw bytes, so a file
served as written keeps its "\r\n" lines.
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import functools
import hashlib
import importlib.util
import re
import sys
from bisect import bisect_right
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

NAS = Path(__file__).resolve().parent.parent
# A frame ends in "URL:LINE:COLUMN" (Chrome "at f (URL:12:34)", Safari/Firefox "f@URL:12:34"), or is a bare "12:34".
BARE = re.compile(r"\s*(?P<line>\d+):(?P<column>\d+)\s*")
TAIL = re.compile(r":(?P<line>\d+):(?P<column>\d+)\)?\s*$")
URL = re.compile(r'/static/([^\s"\'()<>?]+)(?:\?v=[\w.-]+)?')  # app/assets.py Assets.version_urls
BREAK = re.compile("\r\n|[\n\r\u2028\u2029]")  # the line terminators JS (and so a stack trace) counts


def _module(path: Path):
    spec = importlib.util.spec_from_file_location("served_where_strip", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _names(assets_py: Path, static: Path) -> list[str]:
    """The names app/assets.py Assets serves, in its order (a file's "/static/" URLs name the ones before it)."""
    for node in ast.parse(assets_py.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", "") for t in node.targets] == ["STATIC_NAMES"]:
            launch = sorted(f"launch/{p.name}" for p in (static / "launch").glob("*.png"))
            return [*ast.literal_eval(node.value), "manifest.webmanifest", *launch]
    raise SystemExit(f"no STATIC_NAMES in {assets_py}")


class Served:
    """``name`` as app/assets.py serves it from ``static``, and the way back from a served offset to the source's."""

    def __init__(self, static: Path, name: str) -> None:
        app = static.parent
        strip = _module(app / "strip.py")
        if not hasattr(strip, "joins"):
            raise SystemExit("this release's app/strip.py is from before day 47's join, which this doesn't rebuild. "
                             "Its served lines already dropped comments and blank lines, so a served line number "
                             "isn't the source's. Each served line holds one source line's code (plus closers day 29 "
                             "joined onto it): search that release's app/static for the served line's text")
        names = _names(app / "assets.py", static)
        if name not in names or not name.endswith(".js"):
            raise SystemExit(f"{name} is not one of the scripts app/assets.py serves")
        versions: dict[str, str] = {}
        for each in names:
            body = (static / each).read_bytes()
            unsure = None
            if strip.strippable(each):
                body, unsure = strip.strip(body, each)
            if each.endswith((".css", ".js")):
                text = body.decode()
                # Each "/static/" URL in it: where it starts and ends, and what it is served as (versioned by the
                # names before this one only: a file's URL of itself keeps its text).
                urls = [(m.start(), m.end(), f"/static/{m[1]}?v={versions[m[1]]}" if m[1] in versions else m[0])
                        for m in URL.finditer(text)]
                served = URL.sub(lambda m, it=iter(urls): next(it)[2], text)
                body = served.encode()
            versions[each] = hashlib.sha256(body).hexdigest()[:20]
            if each == name:
                break
        self.version = versions[name]
        self.urls = [(start, end, len(url)) for start, end, url in urls]
        # The bytes as written: read_text() would turn "\r\n" and a lone "\r" into "\n", and a file with either is
        # served as written (strip.strip's guard), so its served lines and columns are the raw file's.
        self.source = (static / name).read_bytes().decode("utf-8")
        self.stripped, self.served = text, served
        # Each emitted lexeme's offset in ``stripped`` and in the source (strip.py _Out.marks); none when the file is
        # served as written (then an offset is the source's).
        self.starts: list[int] = []
        self.lexemes: list[tuple[int, int]] = []
        if strip.strippable(name) and not unsure:
            out = strip._Out(tight=True, join=strip.joins(name))
            out.marks = []
            if strip.strip_js(self.source, out=out) != text:
                raise SystemExit("rebuilding the stripped file with marks gave other bytes than strip.strip()")
            at, part_start = 0, []
            for part in out.parts:
                part_start.append(at)
                at += len(part)
            for index, source_offset in out.marks:
                self.starts.append(part_start[index])
                self.lexemes.append((source_offset, len(out.parts[index])))

    def to_stripped(self, offset: int) -> int:
        """A served offset in the text before "/static/" URLs were versioned (inside one: where that URL starts)."""
        shift = 0
        for start, end, length in self.urls:
            if offset < start + shift:
                break
            if offset < start + shift + length:
                return start
            shift += length - (end - start)
        return offset - shift

    def to_source(self, offset: int) -> int:
        offset = self.to_stripped(offset)
        if not self.starts:
            return offset
        k = max(bisect_right(self.starts, offset) - 1, 0)
        source_offset, length = self.lexemes[k]
        return source_offset + min(offset - self.starts[k], length)


@functools.lru_cache(maxsize=4)
def _line_starts(text: str) -> list[int]:
    return [0] + [m.end() for m in BREAK.finditer(text)]


def _units(text: str) -> int:
    """Length in UTF-16 code units, the unit JS (and so a stack trace) counts columns in."""
    return sum(2 if ord(c) > 0xFFFF else 1 for c in text)


def offset_of(text: str, line: int, column: int) -> int:
    """The offset in ``text`` of 1-based ``line`` and UTF-16 ``column``; one that isn't on that line is refused (a
    column never runs on into the next line)."""
    starts = _line_starts(text)
    if not 1 <= line <= len(starts):
        raise SystemExit(f"line {line} is not one of the served file's {len(starts)} lines")
    start = starts[line - 1]
    end = BREAK.search(text, start)
    stop = end.start() if end else len(text)
    length = _units(text[start:stop])
    if not 1 <= column <= max(length, 1):
        raise SystemExit(f"column {column} is not on served line {line}, which is {length} UTF-16 units long: "
                         "the frame is from another file or release")
    at, units = start, 1
    while units < column:
        units += 2 if ord(text[at]) > 0xFFFF else 1
        at += 1
    if units != column:
        raise SystemExit(f"column {column} of served line {line} is the second half of a surrogate pair, which no "
                         "browser reports: the frame is from another file or release")
    return at


def position_of(text: str, offset: int) -> tuple[int, int, str]:
    """1-based line, UTF-16 column and the line's text, at ``offset``."""
    starts = _line_starts(text)
    line = bisect_right(starts, offset)
    start = starts[line - 1]
    end = BREAK.search(text, start)
    column = 1 + _units(text[start:offset])
    return line, column, text[start:end.start() if end else len(text)]


def parse_frame(frame: str, file: str | None = None) -> tuple[str, list[str] | None, int, int]:
    """The served name, the URL's ``v`` values (None for a bare LINE:COLUMN), line and column of a pasted frame.

    A URL is parsed whole (``urlsplit``), so other query parameters, such as the ``again=N`` a retried import adds
    (app.js "Try again"), are read past rather than taken for part of the name or the line. A URL that isn't a
    "/static/NAME" is refused: only a bare LINE:COLUMN falls back to ``file`` (default app.js)."""
    bare = BARE.fullmatch(frame)
    if bare:
        return file or "app.js", None, int(bare["line"]), int(bare["column"])
    tail = TAIL.search(frame)
    if not tail:
        raise SystemExit(f"no LINE:COLUMN at the end of {frame!r}")
    url = re.split(r"[\s(@]", frame[:tail.start()])[-1]
    parts = urlsplit(url)
    path = unquote(parts.path)
    if "/static/" not in path or path.endswith("/static/"):
        raise SystemExit(f"{url!r} is not a /static/NAME URL the server serves; paste the whole frame, or just "
                         "LINE:COLUMN with --file")
    name = path.split("/static/", 1)[1]
    if file and file != name:
        raise SystemExit(f"the frame names {name}, not --file {file}")
    return name, parse_qs(parts.query, keep_blank_values=True).get("v", []), int(tail["line"]), int(tail["column"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("frame", help='a stack-trace frame ("…/static/app.js?v=…:LINE:COLUMN") or LINE:COLUMN')
    parser.add_argument("--file", help="the served name when the frame has none (default app.js)")
    parser.add_argument("--static", type=Path, default=NAS / "app" / "static",
                        help="the app/static folder of the release that served it (default: this checkout's)")
    args = parser.parse_args(argv)
    name, versions, line, column = parse_frame(args.frame, args.file)
    served = Served(args.static, name)
    rc = 0
    if versions is None:
        pass  # a bare LINE:COLUMN: nothing to check
    elif not versions:
        print(f"warning: the trace's {name} URL has no ?v=, so which release served it can't be checked",
              file=sys.stderr)
    elif versions != [served.version]:
        print(f"warning: the trace's {name}?v={'&v='.join(versions)} is not {args.static}'s ({served.version}): it "
              "came from another release; run this on that release's files (--static)", file=sys.stderr)
        rc = 1
    offset = served.to_source(offset_of(served.served, line, column))
    source_line, source_column, text = position_of(served.source, offset)
    where = args.static / name
    with contextlib.suppress(ValueError):
        where = where.resolve().relative_to(NAS)
    print(f"served {name}?v={served.version} {line}:{column} -> {where}:{source_line}:{source_column}")
    excerpt = text if len(text) <= 160 else text[max(0, source_column - 80):source_column + 80]
    print(f"{source_line:>7} | {excerpt}")
    print(" " * 10 + " " * (min(source_column, 81) - 1 if len(text) > 160 else source_column - 1) + "^")
    return rc


if __name__ == "__main__":
    sys.exit(main())
