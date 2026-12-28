"""Program and script files are never downloaded (bugfinder #167, docs/OPENING-ENGINE.md "December 25: program
files"). No libtorrent here.

On 12-25 a copy held a 1.2 GB Windows program named after the film, next to a short decoy video. qBittorrent has a
skip list for such files, but the engine had none, so the program landed in the library, which is shared to the
household's Windows machines. The engine now sets every program or script file to priority 0 once the file list is
known and before any data is asked for: on a fresh add, an adopt, a restart, a handle swap and the hand-over.

A name counts by its last ending, in any letter case, so ``film.mkv.exe`` and ``FILM.EXE`` both count. Trailing dots
and spaces are dropped first, as Windows drops them (``film.exe.`` opens as ``film.exe``).
"""

from __future__ import annotations

from typing import Any

PROGRAM = frozenset(["exe", "scr", "bat", "cmd", "com", "pif", "lnk", "msi", "ps1", "vbs", "js", "jse", "wsf", "hta",
                     "jar", "apk", "dll", "reg"])


def is_program(name: str) -> bool:
    """Whether a file name (or a path, either slash) is a program or script, by its last ending."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1].rstrip(". ").lower()
    head, dot, ending = base.rpartition(".")
    return bool(dot) and ending in PROGRAM


def program_ids(torrent: bytes) -> list[int]:
    """libtorrent file indexes of the program files in a .torrent, in libtorrent's order (as
    ``handover.bencoded_pads`` counts them: a v1 file list, one file, or a v2 file tree with its pad slots).
    []: none, or a torrent this can't read."""
    from opening_engine.adopt import bdecode

    try:
        info = bdecode(torrent).get(b"info")
        if not isinstance(info, dict):
            return []
        files = info.get(b"files")
        if isinstance(files, list):
            out = []
            for i, f in enumerate(files):
                path = f.get(b"path") if isinstance(f, dict) else None
                name = path[-1] if isinstance(path, list) and path and isinstance(path[-1], bytes) else b""
                if is_program(name.decode("utf-8", "replace")):
                    out.append(i)
            return out
        if b"length" in info:
            name = info.get(b"name")
            return [0] if isinstance(name, bytes) and is_program(name.decode("utf-8", "replace")) else []
        tree, piece = info.get(b"file tree"), int(info.get(b"piece length") or 0)
        if not isinstance(tree, dict) or piece <= 0:
            return []
        out, at = [], 0

        def walk(node: dict[bytes, Any]) -> None:
            nonlocal at
            for name in sorted(node):
                child = node[name]
                if name == b"" and isinstance(child, dict) and b"length" in child:
                    continue
                leaf = child.get(b"") if isinstance(child, dict) else None
                if isinstance(leaf, dict) and b"length" in leaf:
                    if is_program(name.decode("utf-8", "replace")):
                        out.append(at)
                    at += 1
                    if int(leaf[b"length"]) % piece:
                        at += 1  # the pad libtorrent adds after it
                elif isinstance(child, dict):
                    walk(child)

        walk(tree)
        return out
    except (ValueError, AttributeError, IndexError, TypeError, KeyError):
        return []
