"""Day 19 tools 2 (docs/SANDBOX.md "Day 19: tools 2", item 3): no literal invisible or format characters in the app's
source. The Edit and Write tools can turn a typed escape into the character itself (day 19: a U+200E crept into a new
server test that way, docs/STREAMING.md "Day 19: server 2"), and in a Python set, a regular expression or a JS string
it is invisible in review and changes what the code does. This file is ASCII on purpose: every character it checks
for is built with ``chr``.

Flagged: Unicode format characters (category Cf: the bidi marks and isolates, zero-width space and joiners, the word
joiner, a byte order mark, a soft hyphen), line and paragraph separators, every space but the ASCII one (no-break and
narrow no-break spaces, the U+2000 block, U+3000), control characters but tab, newline and carriage return, private
use, surrogates and unassigned code points (U+FFFF among them). Escapes (``\\u00a0`` in JS, ``chr(0x200E)`` in Python)
are the house style since day 9 and never flagged; neither are visible non-ASCII characters (an ellipsis, an accent).
"""

from __future__ import annotations

import unicodedata
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCANNED = ("app",)
TEXT = {".py", ".js", ".mjs", ".css", ".html", ".json", ".svg", ".webmanifest", ".txt", ".md"}
SKIPPED = {"vendor", "__pycache__"}  # hls.js as published (minified, third party); compiled files
ALLOWED_CONTROLS = {chr(9), chr(10), chr(13)}

# Literal ones already in the tree on day 19, all in app.js user-facing words that mean them: a no-break space between
# a number and its unit ("12 s ready", "Mbit/s") and a word joiner inside "Mbit/s" so it never wraps. Some are in
# comments that quote the old words. They were there before day 19 (e9f4245), and the house style is the escape, so
# these counts may only go down: an Edit that moves one keeps its count, a new one fails. Owner of app.js's lines:
# the player team (``openPlayer``) and whoever owns ``mbps``; see the lead's list in the day-19 record.
KNOWN = {("app/static/app.js", 0x00A0): 6, ("app/static/app.js", 0x2060): 2}


def invisible(ch: str) -> bool:
    cat = unicodedata.category(ch)
    if cat == "Cc":
        return ch not in ALLOWED_CONTROLS
    if cat == "Zs":
        return ch != " "
    return cat in ("Cf", "Zl", "Zp", "Co", "Cs", "Cn")


def scan(root: Path, tops: tuple[str, ...] = SCANNED) -> tuple[dict[tuple[str, int], list[str]], list[str], int]:
    """Every invisible character under ``tops``: {(path, code point): ["path:line:col"]}, the text files that are
    not UTF-8, and how many files were read."""
    found: dict[tuple[str, int], list[str]] = defaultdict(list)
    undecodable, read = [], 0
    for top in tops:
        for path in sorted((root / top).rglob("*")):
            if not path.is_file() or path.suffix.lower() not in TEXT or SKIPPED & set(path.relative_to(root).parts):
                continue
            rel = path.relative_to(root).as_posix()
            try:
                text = path.read_text("utf-8")  # a byte order mark stays in the text as U+FEFF
            except UnicodeDecodeError:
                undecodable.append(rel)
                continue
            read += 1
            for n, line in enumerate(text.split(chr(10)), 1):
                for col, ch in enumerate(line, 1):
                    if invisible(ch):
                        found[(rel, ord(ch))].append(f"{rel}:{n}:{col}")
    return found, undecodable, read


def _describe(cp: int) -> str:
    return f"U+{cp:04X} {unicodedata.name(chr(cp), 'unnamed')}"


def test_no_new_literal_invisible_characters_in_the_app_source() -> None:
    found, undecodable, read = scan(ROOT)
    assert read > 50, f"only {read} files read under {SCANNED}: the scan found nothing to check"
    assert not undecodable, f"not UTF-8: {undecodable}"
    new = []
    for (rel, cp), where in sorted(found.items()):
        known = KNOWN.get((rel, cp), 0)
        if len(where) > known:
            new.append(f"{_describe(cp)}: {len(where)} in {rel} (known {known}): {', '.join(where[:8])}")
    assert not new, ("literal invisible characters (write them as escapes: JS backslash-u00a0, Python chr(0xA0)):\n"
                     + "\n".join(new))
    for (rel, cp), known in KNOWN.items():
        if len(found.get((rel, cp), [])) < known:
            print(f"note: {rel} has {len(found.get((rel, cp), []))} {_describe(cp)}, fewer than the {known} known: "
                  f"lower KNOWN in {Path(__file__).name}")


def test_the_scan_sees_each_kind_and_leaves_escapes_and_visible_characters_alone(tmp_path: Path) -> None:
    bad = {0x200E: "left-to-right mark", 0x200F: "right-to-left mark", 0x202E: "right-to-left override",
           0x2066: "left-to-right isolate", 0x200B: "zero-width space", 0x200D: "zero-width joiner",
           0x2060: "word joiner", 0xFEFF: "byte order mark", 0x00AD: "soft hyphen", 0x00A0: "no-break space",
           0x202F: "narrow no-break space", 0x2009: "thin space", 0x3000: "ideographic space",
           0x2028: "line separator", 0x0001: "a control character", 0x001B: "escape", 0xE000: "private use",
           0xFFFF: "a noncharacter"}
    app = tmp_path / "app" / "static"
    app.mkdir(parents=True)
    for i, cp in enumerate(bad):
        (app / f"f{i}.js").write_text(f'const s = "a{chr(cp)}b";' + chr(10), "utf-8")
    (tmp_path / "app" / "bom.py").write_text(chr(0xFEFF) + "x = 1" + chr(10), "utf-8")
    fine = ('const a = "12' + chr(92) + 'u00a0s"; // an escape' + chr(10) + 'const b = "Loading' + chr(0x2026)
            + ' caf' + chr(0xE9) + ' ' + chr(0x1F3AC) + '";' + chr(9) + chr(13) + chr(10))
    (app / "fine.js").write_text(fine, "utf-8")
    (tmp_path / "app" / "static" / "vendor").mkdir()
    (tmp_path / "app" / "static" / "vendor" / "lib.min.js").write_text(chr(0x200B), "utf-8")
    (tmp_path / "app" / "latin1.css").write_bytes(b"a{content:'\xe9'}")
    found, undecodable, read = scan(tmp_path)
    seen = {cp for (_, cp) in found}
    assert seen == set(bad), f"missed: {[_describe(c) for c in set(bad) - seen]}, extra: {seen - set(bad)}"
    assert found[("app/bom.py", 0xFEFF)] == ["app/bom.py:1:1"], "a byte order mark at the start counts"
    assert not any(rel.endswith("fine.js") for rel, _ in found), "escapes and visible non-ASCII are fine"
    assert not any("vendor" in rel for rel, _ in found), "third-party files are left alone"
    assert undecodable == ["app/latin1.css"]
    assert read == len(bad) + 2
