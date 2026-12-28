#!/usr/bin/env python3
"""Read-only helpers for moving production to a new server (docs/SERVER-MOVE.md).

Every subcommand opens the database read-only (``mode=ro``) and never writes to it; ``backup`` writes only its
destination. Lists that name files or titles go to a private file (mode 600) given on the command line; the terminal
only gets counts and sizes, so the output is safe to paste into a report.

  recent    DB OUT [--days 21 | --since YYYY-MM-DD] [--now EPOCH]
                                               titles used in the window -> OUT (id, bytes, reasons, rel path);
                                               --since is a fixed start (local midnight), --days a rolling one
  verify    LIST ROOT                          every file of a ``recent`` list is under ROOT at its size; no marker
  backup    DB DEST                            online SQLite backup -> DEST (600), integrity_check, sha256
  counts    DB                                 row counts that must survive the move (compare old vs new)
  would-remove DB ROOT [--out FILE]           rows of the downloads root (root 0) whose file is not under ROOT: what
                                               a scan may remove once the marker is back; must be 0 first
  qbit-pick QBIT_DIR COPY_ROOT OUT [--container-downloads /downloads]
                                               resume files of torrents whose content is fully on the new copy ->
                                               OUT, relative to QBIT_DIR (an rsync --files-from list)

Python 3.10 standard library only, so it runs on a bare host.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

# Tables whose rows hang off media(id) by ON DELETE CASCADE, plus the title-keyed ones. A drop in any of these
# after the move is lost progress (docs/SERVER-MOVE.md "Q1").
COUNTED = ("media", "user_playback", "user_tracks", "media_intro", "playback", "media_finished", "media_health",
           "media_damage", "user_watchlist", "watchlist", "user_follows", "users", "sessions")


def ro(db: str) -> sqlite3.Connection:
    # as_uri() quotes "?", "#" and spaces in the path, which would otherwise end or change the URI. The database is
    # mode 600 and owned by the app's user, so this needs sudo (or that user) to open it.
    return sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)


def private_writer(path: str):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    return os.fdopen(fd, "w")


def show_key(name: str) -> str:
    """A folder or title reduced to its show/film name, so every season folder of one show groups together."""
    n = name.lower().replace(".", " ").replace("_", " ")
    n = re.split(r"\b(s\d{1,2}(e\d+)?|season \d+|complete|(19|20)\d{2}|\d{3,4}p|\[|\()", n)[0]
    return re.sub(r"[^a-z0-9]", "", n)


def tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def cmd_recent(a: argparse.Namespace) -> int:
    conn = ro(a.db)
    have = tables(conn)
    cut = since_epoch(a.since) if a.since else a.now - a.days * 86400
    media = {r[0]: (r[1], r[2] or 0, r[3] or 0) for r in
             conn.execute("SELECT id, rel_path, size, mtime FROM media WHERE root_index = 0")}
    group = {mid: show_key(rel.split("/", 1)[0]) for mid, (rel, _, _) in media.items()}
    groups = set(group.values())
    why: dict[str, set[str]] = collections.defaultdict(set)

    def by_media(sql: str, reason: str) -> None:
        for (mid,) in conn.execute(sql, (cut,)):
            if mid in media:
                why[group[mid]].add(reason)

    if "user_playback" in have:
        by_media("SELECT media_id FROM user_playback WHERE updated_at >= ?", "watched")
    if "player_starts" in have:
        by_media("SELECT media_id FROM player_starts WHERE at >= ?", "started")
    for mid, (_rel, _size, mtime) in media.items():
        if mtime >= cut:
            why[group[mid]].add("downloaded")
    if "submissions" in have:
        for (rel,) in conn.execute("SELECT rel_path FROM submissions WHERE created_at >= ? AND rel_path <> ''", (cut,)):
            if (k := show_key(str(rel).split("/", 1)[0])) in groups:
                why[k].add("downloaded")
    for tbl in ("user_watchlist", "watchlist"):
        if tbl in have:
            for (payload,) in conn.execute(f"SELECT payload FROM {tbl}"):  # noqa: S608 - fixed names
                try:
                    k = show_key(json.loads(payload).get("title", ""))
                except (ValueError, AttributeError):
                    continue
                if k in groups:
                    why[k].add("saved")
    if "user_follows" in have:
        for (title,) in conn.execute("SELECT title FROM user_follows"):
            if (k := show_key(title or "")) in groups:
                why[k].add("followed")
    # "Next in a series someone is on": a show with any recent use moves whole, every season folder of it.
    chosen = sorted((m for m in media if group[m] in why), key=lambda m: media[m][0])
    size = sum(media[m][1] for m in chosen)
    total = sum(v[1] for v in media.values())
    with private_writer(a.out) as f:
        for m in chosen:
            f.write(f"{m}\t{media[m][1]}\t{','.join(sorted(why[group[m]]))}\t{media[m][0]}\n")
    reasons = collections.Counter(r for g in why for r in why[g])
    print(json.dumps({
        "since": a.since or None, "days": None if a.since else a.days,
        "shows_chosen": len(why), "shows_total": len(groups),
        "files_chosen": len(chosen), "files_total": len(media),
        "share_of_rows_copied": round(len(chosen) / max(1, len(media)), 3),
        "gb_chosen": round(size / 1e9, 1), "gb_total": round(total / 1e9, 1), "reasons": reasons,
        "copy_min_at_1gbit": round(size / 112e6 / 60), "copy_min_at_70MBps": round(size / 70e6 / 60)}))
    return 0


def since_epoch(day: str) -> float:
    """Local midnight at the start of YYYY-MM-DD (the host's time zone, like the owner's calendar)."""
    return time.mktime(time.strptime(day, "%Y-%m-%d"))


MARKER = ".clearstream-library"


def cmd_would_remove(a: argparse.Namespace) -> int:
    """app/indexer.py: once ROOT has its marker again, a scan treats every root-0 row whose file it can't find as
    missing. Few go at once, a large share is held (6 h, or the administrator's Forget). Before the marker goes back,
    this must say 0: nothing a scan could remove. A file counts as there when it is a regular file under ROOT (a link
    only when it stays inside ROOT), like the scan's walk."""
    conn = ro(a.db)
    root = Path(a.root).resolve()
    rows = missing = 0
    gone: list[str] = []
    for (rel,) in conn.execute("SELECT rel_path FROM media WHERE root_index = 0"):
        rows += 1
        p = root / rel
        try:
            ok = p.is_file() and (not p.is_symlink() or p.resolve().is_relative_to(root))
        except OSError:
            ok = True  # unreadable: the scan keeps the row too
        if not ok:
            missing += 1
            gone.append(rel)
    if a.out:
        with private_writer(a.out) as f:
            f.writelines(f"{rel}\n" for rel in gone)
    print(json.dumps({"ok": missing == 0, "rows": rows, "would_remove": missing,
                      "marker_present": (root / MARKER).exists()}))
    return 0 if missing == 0 else 1


def cmd_verify(a: argparse.Namespace) -> int:
    root = Path(a.root)
    files = missing = wrong_size = 0
    total = 0
    with open(a.list, encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 4 or not parts[1].isdigit():
                continue
            files += 1
            total += int(parts[1])
            p = root / parts[3]
            if not p.is_file():
                missing += 1
            elif p.stat().st_size != int(parts[1]):
                wrong_size += 1
    marker = (root / MARKER).exists()
    ok = files > 0 and missing == 0 and wrong_size == 0 and not marker
    print(json.dumps({"ok": ok, "files": files, "missing": missing, "wrong_size": wrong_size,
                      "gb": round(total / 1e9, 1), "marker_present": marker}))
    return 0 if ok else 1


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def cmd_backup(a: argparse.Namespace) -> int:
    if os.path.exists(a.dest):
        print(json.dumps({"error": "destination exists; give a new path"}))
        return 2
    src = ro(a.db)
    fd = os.open(a.dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    dst = sqlite3.connect(a.dest)
    src.execute("PRAGMA busy_timeout = 5000")
    src.backup(dst)
    src.close()
    integrity = dst.execute("PRAGMA integrity_check").fetchone()[0]
    dst.close()
    os.chmod(a.dest, 0o600)
    print(json.dumps({"integrity": integrity, "bytes": os.path.getsize(a.dest), "sha256": sha256(a.dest)}))
    return 0 if integrity == "ok" else 1


def cmd_counts(a: argparse.Namespace) -> int:
    conn = ro(a.db)
    have = tables(conn)
    out = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in COUNTED if t in have}  # noqa: S608
    out["integrity"] = conn.execute("PRAGMA quick_check").fetchone()[0]
    print(json.dumps(out))
    return 0


def bdecode(b: bytes, i: int = 0):
    c = b[i:i + 1]
    if c == b"i":
        j = b.index(b"e", i)
        return int(b[i + 1:j]), j + 1
    if c in (b"l", b"d"):
        i += 1
        items = []
        while b[i:i + 1] != b"e":
            v, i = bdecode(b, i)
            items.append(v)
        if c == b"l":
            return items, i + 1
        return dict(zip(items[::2], items[1::2], strict=False)), i + 1
    j = b.index(b":", i)
    n = int(b[i:j])
    return b[j + 1:j + 1 + n], j + 1 + n


def content_paths(resume: dict, torrent: dict | None) -> tuple[str, list[tuple[str, int | None]]]:
    """(save path, [(file relative to it, its length in bytes or None)]) for one torrent."""
    save = (resume.get(b"qBt-savePath") or resume.get(b"save_path") or b"").decode("utf-8", "replace")
    info = (torrent or {}).get(b"info") or {}
    name = (resume.get(b"qBt-name") or b"").decode("utf-8", "replace")
    name = name or info.get(b"name", b"").decode("utf-8", "replace")
    files: list[tuple[str, int | None]] = []
    if info.get(b"files"):
        top = info.get(b"name", b"").decode("utf-8", "replace")
        for f in info[b"files"]:
            files.append(("/".join([top, *(p.decode("utf-8", "replace") for p in f[b"path"])]), f.get(b"length")))
    elif info.get(b"name"):
        files.append((info[b"name"].decode("utf-8", "replace"), info.get(b"length")))
    return save, files or [(name, None)]


def present(path: Path, length: int | None) -> bool:
    """The file is there at the torrent's length (a half-copied or still-downloading file is not), or, with no
    .torrent to give a length, merely there."""
    try:
        return path.is_file() and (length is None or path.stat().st_size == length)
    except OSError:
        return False


def cmd_qbit_pick(a: argparse.Namespace) -> int:
    backup = next(Path(a.qbit_dir).rglob("BT_backup"), None)
    if backup is None:
        print(json.dumps({"error": "no BT_backup under the qBittorrent folder"}))
        return 2
    root = Path(a.copy_root)
    base = Path(a.qbit_dir)
    keep, skip, unknown = [], 0, 0
    for fr in sorted(backup.glob("*.fastresume")):
        try:
            resume, _ = bdecode(fr.read_bytes())
            tf = fr.with_suffix(".torrent")
            torrent = bdecode(tf.read_bytes())[0] if tf.exists() else None
        except (ValueError, IndexError, KeyError):
            unknown += 1
            continue
        save, files = content_paths(resume, torrent)
        top = a.container_downloads.rstrip("/")
        if save.rstrip("/") != top and not save.startswith(top + "/"):  # "/downloads2" is not under "/downloads"
            unknown += 1
            continue
        rel = save[len(top):].lstrip("/")
        files = [(f, n) for f, n in files if f]
        if not files:  # no name known (e.g. a magnet without metadata): never claim its content is present
            unknown += 1
            continue
        if all(present(root / rel / f, n) for f, n in files):
            keep.extend(str(p.relative_to(base)) for p in (fr, fr.with_suffix(".torrent")) if p.exists())
        else:
            skip += 1
    with private_writer(a.out) as f:
        f.write("\n".join(keep) + ("\n" if keep else ""))
    print(json.dumps({"torrents_move": sum(k.endswith(".fastresume") for k in keep), "torrents_leave": skip,
                      "unreadable_or_elsewhere": unknown, "files_listed": len(keep),
                      "bt_backup": str(backup.relative_to(base))}))
    return 0


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("recent")
    r.add_argument("db")
    r.add_argument("out")
    w = r.add_mutually_exclusive_group()
    w.add_argument("--days", type=float, default=21)
    w.add_argument("--since", default="", help="fixed start date YYYY-MM-DD (local midnight)")
    r.add_argument("--now", type=float, default=time.time())
    v = sub.add_parser("verify")
    v.add_argument("list")
    v.add_argument("root")
    b = sub.add_parser("backup")
    b.add_argument("db")
    b.add_argument("dest")
    c = sub.add_parser("counts")
    c.add_argument("db")
    wr = sub.add_parser("would-remove")
    wr.add_argument("db")
    wr.add_argument("root")
    wr.add_argument("--out", default="")
    q = sub.add_parser("qbit-pick")
    q.add_argument("qbit_dir")
    q.add_argument("copy_root")
    q.add_argument("out")
    q.add_argument("--container-downloads", default="/downloads")
    a = p.parse_args(argv)
    return {"recent": cmd_recent, "verify": cmd_verify, "backup": cmd_backup, "counts": cmd_counts,
            "qbit-pick": cmd_qbit_pick, "would-remove": cmd_would_remove}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
