"""Bugfinder #101 (docs/LIBRARY-HEALTH.md "A moved or renamed file"): a film renamed or moved on the drive keeps every
account's place, track choice and health check. Before this, the scan saw one file deleted and another added, and
ON DELETE CASCADE took everything that belonged to the first.
"""

from __future__ import annotations

import os
import random
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import health, moved
from app import indexer as indexer_mod
from app.db import Database
from app.indexer import MARKER, MediaIndexer
from tests.conftest import login

OLD = time.time() - 86400  # files that have been there a while: fingerprints are taken only of settled ones
PEOPLE = ("first", "second")


def _film(root: Path, rel: str, seed: int, size: int = 5000) -> Path:
    """A file whose bytes depend on ``seed`` alone, last changed a day ago."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(random.Random(seed).randbytes(size))  # noqa: S311 - test bytes
    os.utime(path, (OLD, OLD))
    return path


def _films(root: Path, count: int) -> list[Path]:
    return [_film(root, f"Films/Film {i:02d} (2020)/Film {i:02d} (2020).mkv", i, 5000 + i) for i in range(count)]


def _library(tmp_path: Path, *roots: Path, prints: bool = True) -> tuple[Database, MediaIndexer]:
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    idx = MediaIndexer(db, list(roots))
    idx.scan()
    if prints:
        idx.take_prints()
    return db, idx


def _id(db: Database, rel: str, root: int = 0) -> int | None:
    with db.connect() as conn:
        row = conn.execute("SELECT id FROM media WHERE root_index=? AND rel_path=?", (root, rel)).fetchone()
    return row[0] if row else None


def _place(db: Database, media_id: int, *, position: float = 600.0) -> None:
    now = time.time()
    with db.connect() as conn:
        rel, size, mtime = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id=?", (media_id,)).fetchone()
        for n, who in enumerate(PEOPLE):
            conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                         "VALUES(?, ?, ?, 7200, ?)", (who, media_id, position + n, now))
            conn.execute("INSERT INTO user_tracks(username, media_id, audio, subtitle, updated_at) "
                         "VALUES(?, ?, 'eng', 'eng', ?)", (who, media_id, now))
        conn.execute("INSERT INTO media_health(media_id, rel_path, size, mtime, version, status, result, checked_at) "
                     "VALUES(?, ?, ?, ?, 1, 'ok', '{}', ?)", (media_id, rel, size, mtime, now))


def _positions(db: Database) -> dict[int, list[float]]:
    out: dict[int, list[float]] = {}
    with db.connect() as conn:
        for media_id, position in conn.execute("SELECT media_id, position FROM user_playback ORDER BY username"):
            out.setdefault(media_id, []).append(position)
    return out


def _tracks(db: Database) -> set[int]:
    with db.connect() as conn:
        return {r[0] for r in conn.execute("SELECT media_id FROM user_tracks")}


def _rels(db: Database) -> set[tuple[int, str]]:
    with db.connect() as conn:
        return {(r[0], r[1]) for r in conn.execute("SELECT root_index, rel_path FROM media")}


def _rename(path: Path, rel: str, root: Path) -> Path:
    new = root / rel
    new.parent.mkdir(parents=True, exist_ok=True)
    path.rename(new)
    return new


A = "Films/Film 00 (2020)/Film 00 (2020).mkv"
NEW = "Films/A Better Name (2020)/A Better Name (2020).mkv"


def test_a_renamed_film_keeps_its_id_and_everyones_place(tmp_path: Path) -> None:
    root = tmp_path / "drive"
    paths = _films(root, 6)
    db, idx = _library(tmp_path, root)
    was = _id(db, A)
    _place(db, was)
    _rename(paths[0], NEW, root)
    idx.scan()
    assert _positions(db) == {was: [600.0, 601.0]} and _tracks(db) == {was}
    assert _id(db, NEW) == was and _id(db, A) is None
    with db.connect() as conn:
        assert conn.execute("SELECT title FROM media WHERE id=?", (was,)).fetchone()[0].startswith("A Better Name")
        # its health check goes on counting for the file it was made of
        assert conn.execute("SELECT rel_path FROM media_health WHERE media_id=?", (was,)).fetchone()[0] == NEW
        assert conn.execute("SELECT COUNT(*) FROM media_print WHERE media_id=?", (was,)).fetchone()[0] == 1
    assert idx.note() is None and idx.forget_offer() is None


def test_renamed_twice_and_back(tmp_path: Path) -> None:
    root = tmp_path / "drive"
    paths = _films(root, 6)
    db, idx = _library(tmp_path, root)
    was = _id(db, A)
    _place(db, was)
    at = paths[0]
    for rel in (NEW, "Other/x.mkv", A):
        at = _rename(at, rel, root)
        idx.scan()
        assert _id(db, rel) == was
    assert _positions(db) == {was: [600.0, 601.0]} and len(_rels(db)) == 6


def test_a_renamed_folder_is_no_mass_loss(tmp_path: Path) -> None:
    """All 12 films move with their folder: found again at once, nothing held, nothing to forget."""
    root = tmp_path / "drive"
    _films(root, 12)
    db, idx = _library(tmp_path, root)
    ids = {rel: _id(db, rel) for _, rel in _rels(db)}
    for media_id in ids.values():
        _place(db, media_id, position=media_id * 10)
    before = _positions(db)
    (root / "Films").rename(root / "Movies")
    stats = idx.scan()
    assert stats.removed == 0 and idx.held == {} and idx.note() is None
    assert _positions(db) == before
    assert {rel: _id(db, rel.replace("Films/", "Movies/", 1)) for rel in ids} == ids


def test_a_film_moved_to_another_drive_keeps_its_place(tmp_path: Path) -> None:
    """Copied over and deleted here: another drive, another time stamp, the same film."""
    one, two = tmp_path / "one", tmp_path / "two"
    paths = _films(one, 6)
    _film(two, "Films/Else (2021).mkv", 99, 9000)
    db, idx = _library(tmp_path, one, two)
    was = _id(db, A)
    _place(db, was)
    new = two / NEW
    new.parent.mkdir(parents=True)
    new.write_bytes(paths[0].read_bytes())  # the time stamp is now's
    paths[0].unlink()
    idx.scan()
    assert _id(db, NEW, 1) == was and _positions(db) == {was: [600.0, 601.0]}


def test_a_drive_emptied_into_another_with_its_marker_there(tmp_path: Path) -> None:
    """Every film goes to a new drive. With the marker still in the old folder its drive is there, so they're found;
    without it the old folder may be a bare mount point, and its rows stay as before."""
    for marked in (True, False):
        base = tmp_path / str(marked)
        one, two = base / "one", base / "two"
        paths = _films(one, 4)
        two.mkdir()
        if marked:
            (one / MARKER).touch()
        db, idx = _library(base, one, two)
        was = _id(db, A)
        _place(db, was)
        for path in paths:
            _rename(path, str(path.relative_to(one)), two)
        idx.scan()
        assert _positions(db) == {was: [600.0, 601.0]}
        assert _id(db, A, 1 if marked else 0) == was


def test_a_missing_drive_moves_nothing(tmp_path: Path) -> None:
    """The first drive is unplugged and the second has a copy of its film: the first drive's row and place stay."""
    one, two = tmp_path / "one", tmp_path / "two"
    _films(one, 4)
    _film(two, "Films/Else (2021).mkv", 99, 9000)
    db, idx = _library(tmp_path, one, two)
    was = _id(db, A)
    _place(db, was)
    one.rename(tmp_path / "unplugged")
    _film(two, NEW, 0)  # the same bytes as film 0
    for bare in (False, True):
        if bare:
            one.mkdir()
        idx.scan()
        assert _id(db, A) == was and _positions(db) == {was: [600.0, 601.0]}


def test_a_deleted_copy_hands_its_places_to_the_one_that_stays(tmp_path: Path) -> None:
    root = tmp_path / "drive"
    paths = _films(root, 6)
    _film(root, "Copies/Film 00.mkv", 0)
    db, idx = _library(tmp_path, root)
    was, other = _id(db, A), _id(db, "Copies/Film 00.mkv")
    _place(db, was)
    paths[0].unlink()
    idx.scan()
    assert _id(db, A) is None and _id(db, "Copies/Film 00.mkv") == other
    assert _positions(db) == {other: [600.0, 601.0]} and _tracks(db) == {other}


def test_a_deleted_copy_nobody_watched_just_goes(tmp_path: Path) -> None:
    root = tmp_path / "drive"
    paths = _films(root, 6)
    _film(root, "Copies/Film 00.mkv", 0)
    db, idx = _library(tmp_path, root)
    other = _id(db, "Copies/Film 00.mkv")
    _place(db, other)
    paths[0].unlink()
    assert idx.scan().removed == 1
    assert _positions(db) == {other: [600.0, 601.0]} and idx.note() is None


def test_two_copies_with_places_are_never_merged(tmp_path: Path) -> None:
    root = tmp_path / "drive"
    paths = _films(root, 6)
    _film(root, "Copies/Film 00.mkv", 0)
    db, idx = _library(tmp_path, root)
    was, other = _id(db, A), _id(db, "Copies/Film 00.mkv")
    _place(db, was, position=100)
    _place(db, other, position=900)
    paths[0].unlink()
    for _ in range(3):
        assert idx.scan().removed == 0
    assert _positions(db) == {was: [100.0, 101.0], other: [900.0, 901.0]}
    assert "can't tell" in idx.note() and idx.forget_offer()[0] == 1 and idx.forget_places() == 1


def test_another_film_of_the_same_size_is_another_film(tmp_path: Path) -> None:
    root = tmp_path / "drive"
    paths = _films(root, 6)
    db, idx = _library(tmp_path, root)
    was = _id(db, A)
    _place(db, was)
    paths[0].unlink()
    _film(root, NEW, 1234)  # as long as film 0, other bytes
    assert idx.scan().removed == 1
    assert _positions(db) == {} and _id(db, NEW) not in (None, was)


def _doubt(tmp_path: Path, *, prints: bool = True, copies: int = 1, place: bool = True,
           ) -> tuple[Database, MediaIndexer, int, Path]:
    """Film 0 gone, and ``copies`` new files that could be it."""
    root = tmp_path / "drive"
    paths = _films(root, 6)
    db, idx = _library(tmp_path, root, prints=prints)
    was = _id(db, A)
    if place:
        _place(db, was)
    paths[0].unlink()
    for n in range(copies):
        _film(root, f"New/{n}.mkv", 0)
    return db, idx, was, root


@pytest.mark.parametrize("case", [{"copies": 2}, {"prints": False}])
def test_in_doubt_the_old_row_stays_until_the_administrator_says(tmp_path: Path, case: dict[str, int]) -> None:
    """Two new files that both are the old one, or a film moved before its fingerprint was taken: nobody can tell, so
    nothing is dropped, scan after scan, and "Forget them" says someone has a place in it."""
    db, idx, was, _ = _doubt(tmp_path, **case)
    for _ in range(3):
        assert idx.scan().removed == 0
        idx.take_prints()
    assert _positions(db) == {was: [600.0, 601.0]} and _id(db, A) == was
    assert idx.note() == ("1 missing file was moved or deleted, and Static can't tell which, so it's kept, with "
                          "everyone's place in it. If they're really gone, press “Forget them” (administrators).")
    count, token = idx.forget_offer()
    assert count == 1 and idx.forget_places() == 1
    assert idx.forget(token, count) == 1
    assert _positions(db) == {} and idx.note() is None and idx.forget_offer() is None


def test_a_film_nobody_watched_leaves_no_copy_that_cant_play(tmp_path: Path) -> None:
    """Moved before its fingerprint was taken, as a fresh download is: no place to lose, so the old name just goes."""
    db, idx, _, _ = _doubt(tmp_path, prints=False, place=False)
    assert idx.scan().removed == 1
    assert _id(db, A) is None and _id(db, "New/0.mkv") and idx.note() is None and idx.forget_offer() is None


def test_a_film_nobody_watched_that_is_now_two_just_goes(tmp_path: Path) -> None:
    """Both new files are certainly it, and there's no place to carry: no doubt to ask anyone about."""
    db, idx, _, _ = _doubt(tmp_path, copies=2, place=False)
    assert idx.scan().removed == 1
    assert _id(db, A) is None and _id(db, "New/0.mkv") and _id(db, "New/1.mkv") and idx.note() is None


def test_a_doubt_ends_when_the_file_is_back(tmp_path: Path) -> None:
    db, idx, was, root = _doubt(tmp_path, copies=2)
    idx.scan()
    assert idx.unsure
    _film(root, A, 0)
    idx.scan()
    assert not idx.unsure and idx.note() is None and _positions(db) == {was: [600.0, 601.0]}


def test_two_old_rows_for_one_new_file(tmp_path: Path) -> None:
    """Two copies deleted, one new file: it's the watched one's if only one was; with places in both, neither moves."""
    for both in (False, True):
        base = tmp_path / str(both)
        root = base / "drive"
        paths = _films(root, 8)
        copy = _film(root, "Copies/Film 00.mkv", 0)
        db, idx = _library(base, root)
        was, other = _id(db, A), _id(db, "Copies/Film 00.mkv")
        _place(db, was)
        if both:
            _place(db, other, position=900)
        _rename(paths[0], NEW, root)
        copy.unlink()
        idx.scan()
        if both:
            assert _positions(db) == {was: [600.0, 601.0], other: [900.0, 901.0]}
            assert _id(db, A) == was and _id(db, "Copies/Film 00.mkv") == other
        else:
            assert _id(db, NEW) == was and _positions(db) == {was: [600.0, 601.0]}


def test_a_folder_without_its_marker_is_no_new_home(tmp_path: Path) -> None:
    """The second folder's marker is gone: it may not be the real drive, so nothing moves there for good."""
    one, two = tmp_path / "one", tmp_path / "two"
    paths = _films(one, 6)
    _film(two, "Films/Else (2021).mkv", 99, 9000)
    (two / MARKER).touch()
    db, idx = _library(tmp_path, one, two)
    was = _id(db, A)
    _place(db, was)
    (two / MARKER).unlink()
    _rename(paths[0], NEW, two)
    idx.scan()
    assert _id(db, A) == was and _positions(db) == {was: [600.0, 601.0]}


def test_renamed_only_in_its_letters_case(tmp_path: Path) -> None:
    root = tmp_path / "drive"
    paths = _films(root, 6)
    db, idx = _library(tmp_path, root)
    was = _id(db, A)
    _place(db, was)
    _rename(paths[0], A.lower(), root)
    idx.scan()
    assert _id(db, A.lower()) == was and _positions(db) == {was: [600.0, 601.0]}


def test_a_drive_that_ignores_case_still_finds_the_old_name(tmp_path: Path) -> None:
    """NTFS and exFAT: after "film.mkv" -> "Film.mkv" the old path still opens. One file, so one film. (A hard link
    stands in for the second name; only the new name is in the scan's list.)"""
    new = _film(tmp_path, "Film.mkv", 0)
    os.link(new, tmp_path / "film.mkv")
    st = new.stat()
    old = moved.Row(0, "film.mkv", "video", st.st_size, st.st_mtime, 7, 1.0)
    now = moved.Row(0, "Film.mkv", "video", st.st_size, st.st_mtime)

    def found(other: moved.Row) -> moved.Found:
        return moved.match([old], [other], path=lambda row: tmp_path / row.rel, prints={}, placed={7}, changed=())

    assert found(now).moves == [(old, now)]
    _film(tmp_path, "Another.mkv", 0)
    assert found(moved.Row(0, "Another.mkv", "video", st.st_size, st.st_mtime)).moves == []


def test_a_file_moved_while_the_scan_reads_is_not_forgotten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It goes to a folder the scan had already read: this scan sees it nowhere, the next one finds it."""
    root = tmp_path / "drive"
    paths = _films(root, 6)
    (root / "Aaa").mkdir()
    db, idx = _library(tmp_path, root)
    was = _id(db, A)
    _place(db, was)
    real = os.walk

    def walk(top, *args, **kwargs):
        listed = list(real(top, *args, **kwargs))
        if paths[0].exists():
            paths[0].rename(root / "Aaa" / "moved.mkv")
            later = time.time() + 5  # clearly after the scan began, however coarse the drive's clock
            os.utime(paths[0].parent, (later, later))
            listed = [(folder, dirs, [f for f in files if f != paths[0].name]) for folder, dirs, files in listed]
        return iter(listed)

    monkeypatch.setattr(indexer_mod.os, "walk", walk)
    assert idx.scan().removed == 0
    assert _positions(db) == {was: [600.0, 601.0]}
    idx.scan()
    assert _id(db, "Aaa/moved.mkv") == was and _positions(db) == {was: [600.0, 601.0]}


def test_a_film_on_its_way_to_the_bin_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The caretaker holds the file and will move the places itself: the scan doesn't touch that row."""
    root = tmp_path / "drive"
    paths = _films(root, 6)
    db, idx = _library(tmp_path, root)
    was = _id(db, A)
    _place(db, was)
    _rename(paths[0], NEW, root)
    monkeypatch.setattr(indexer_mod, "pending_prunes", lambda conn: {was})
    idx.scan()
    assert _id(db, A) == was and _positions(db) == {was: [600.0, 601.0]}


# --- the fingerprint ---

def test_a_fingerprint_reads_the_ends_and_the_middle(tmp_path: Path) -> None:
    size = 3 * 1024 * 1024
    film = _film(tmp_path, "a.mkv", 1, size)
    base = moved.fingerprint(film, size)
    assert base and base == moved.fingerprint(film, size)
    for at in (0, size // 2, size - 1):
        data = bytearray(film.read_bytes())
        data[at] ^= 0xFF
        other = tmp_path / "b.mkv"
        other.write_bytes(data)
        assert moved.fingerprint(other, size) != base


def test_no_fingerprint_for_a_file_that_isnt_all_there(tmp_path: Path) -> None:
    empty = tmp_path / "empty.mkv"
    empty.touch()
    assert moved.fingerprint(empty, 0) is None
    sparse = tmp_path / "sparse.mkv"
    with sparse.open("wb") as handle:
        handle.truncate(moved.SPARSE_MIN * 2)
    assert moved.fingerprint(sparse, moved.SPARSE_MIN * 2) is None
    size = moved.PIECE * 40
    gap = _film(tmp_path, "gap.mkv", 3, size)
    with gap.open("r+b") as handle:
        handle.seek(size - moved.PIECE)
        handle.write(bytes(moved.PIECE))  # the end was never written
    assert moved.fingerprint(gap, size) is None
    with pytest.raises(moved.Changed):
        moved.fingerprint(gap, size + 1)
    os.mkfifo(tmp_path / "pipe.mkv")
    with pytest.raises(moved.Changed):
        moved.fingerprint(tmp_path / "pipe.mkv", 10)


def test_which_files_get_a_fingerprint(tmp_path: Path) -> None:
    root = tmp_path / "drive"
    paths = _films(root, 4)
    fresh = _film(root, "Films/Still downloading.mkv", 50)
    os.utime(fresh)
    db, idx = _library(tmp_path, root, prints=False)
    assert moved.take_prints(db, [root]) == 4  # not the one written just now
    assert moved.take_prints(db, [root]) == 0  # once
    _film(root, A, 77)
    os.utime(paths[0], (OLD + 60, OLD + 60))
    assert moved.take_prints(db, [root]) == 0  # the row is of the old file still
    idx.scan()
    assert moved.take_prints(db, [root]) == 1  # a changed file: a new one


def test_places_come_first_and_the_time_is_limited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "drive"
    _films(root, 4)
    db, _ = _library(tmp_path, root, prints=False)
    watched = _id(db, A)
    _place(db, watched)
    order: list[str] = []
    real = moved.fingerprint
    monkeypatch.setattr(moved, "fingerprint", lambda p, s: order.append(p.name) or real(p, s))
    assert moved.take_prints(db, [root], seconds=-1) == 0
    assert moved.take_prints(db, [root]) == 4 and order[0] == Path(A).name


# --- the drive is the viewers' first (the lead's P0, 2026-12-26) ---

def _someone(client: TestClient, how: str) -> None:
    """Someone starts to watch, as the app sees it."""
    state = client.app.state.cs
    if how == "plays a film":
        with health._direct_lock:
            health._direct_streams[1] = 1
    elif how == "plays on another device":  # only its saved position tells
        _place(state.db, _id(state.db, "Films/Film 00 (2020)/Film 00 (2020).mkv"))
    elif how == "watches a download":
        state._partial_gate = SimpleNamespace(_reading={"a" * 40: 1})
    else:
        state._play_waits = {"b" * 40: {"first": time.monotonic() + 60}}


@pytest.mark.parametrize("how", ["plays a film", "plays on another device", "watches a download", "opens a download"])
def test_a_viewer_stops_the_fingerprints_within_one_file(client: TestClient, media_root: Path, how: str,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(health, "_direct_streams", {})
    _films(media_root, 6)
    idx = client.app.state.cs.indexer
    idx.scan()
    read: list[str] = []
    real = moved.fingerprint

    def fingerprint(path: Path, size: int) -> str | None:
        read.append(path.name)
        if len(read) == 2:
            _someone(client, how)  # in the middle of a file
        return real(path, size)

    monkeypatch.setattr(moved, "fingerprint", fingerprint)
    idx.take_prints()
    assert len(read) == 2  # the file it was in, and no other
    idx.take_prints()
    assert len(read) == 2  # still watching: the next round begins none
    with idx.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM media_print").fetchone()[0] == 2  # what was read is kept
        conn.execute("DELETE FROM user_playback")
    health._direct_streams.clear()
    client.app.state.cs._partial_gate = None
    client.app.state.cs._play_waits = {}
    idx.take_prints()
    assert len(read) == len(set(read)) >= 6  # they left: it goes on with the rest, none read twice


def test_nobody_watching_every_file_is_read_at_the_lowest_priority(client: TestClient, media_root: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    _films(media_root, 6)
    idx = client.app.state.cs.indexer
    idx.scan()
    nice: list[int] = []
    real = moved.fingerprint
    monkeypatch.setattr(moved, "fingerprint",
                        lambda p, s: nice.append(os.getpriority(os.PRIO_PROCESS, 0)) or real(p, s))
    mine = os.getpriority(os.PRIO_PROCESS, 0)
    idx.take_prints()
    assert len(nice) >= 6 and set(nice) == {19}
    assert os.getpriority(os.PRIO_PROCESS, 0) == mine  # only the reader's own thread
    with idx.db.connect() as conn:
        left = conn.execute("SELECT COUNT(*) FROM media WHERE rel_path LIKE 'Films/Film %' "
                            "AND id NOT IN (SELECT media_id FROM media_print)")
        assert left.fetchone()[0] == 0


# --- "Forget them" ---

def test_forget_says_how_many_have_someones_place(client: TestClient, media_root: Path) -> None:
    login(client)
    paths = _films(media_root, 8)
    idx = client.app.state.cs.indexer
    idx.scan()
    assert client.get("/api/system/status").json()["index"]["forget_places"] == 0
    _place(idx.db, _id(idx.db, A))
    for path in paths[:4]:
        path.unlink()
    idx.scan()  # 4 of 10 gone at once: held for the administrator
    index = client.get("/api/system/status").json()["index"]
    assert (index["forget"], index["forget_places"]) == (4, 1)


# --- a film renamed or moved while it was still downloading ---

SIZE = 12 * 1024 * 1024  # over moved.SPARSE_MIN


def _part(root: Path, rel: str) -> tuple[Path, bytes]:
    """A download with its first megabyte there, and all of what it will be."""
    data = random.Random(99).randbytes(SIZE)  # noqa: S311 - test bytes
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(data[:1024 * 1024])
        handle.truncate(SIZE)
    os.utime(path, (OLD, OLD))
    return path, data


def _finish(path: Path, data: bytes) -> None:
    with path.open("r+b") as handle:  # in place, as a download client writes it
        handle.write(data)
    os.utime(path, (OLD + 600, OLD + 600))


def _plays(client: TestClient, media_id: int, data: bytes) -> bool:
    got = client.get(f"/api/media/{media_id}/stream", headers={"Range": "bytes=0-65535"})
    return got.status_code == 206 and got.content == data[:65536]


@pytest.mark.parametrize("ending", ["back", "forget"])
def test_renamed_while_downloading_and_finished_after(client: TestClient, media_root: Path, ending: str) -> None:
    """It had no fingerprint yet, so nobody can tell it's the same film, not even once it's whole: it plays under its
    new name all along, and the places stay. The old name back, or the administrator's word, settles it."""
    login(client)
    _films(media_root, 8)
    path, data = _part(media_root, "Films/Part (2021).mkv")
    idx = client.app.state.cs.indexer
    idx.scan()
    idx.take_prints()
    was = _id(idx.db, "Films/Part (2021).mkv")
    _place(idx.db, was)
    path = _rename(path, "Films/Whole (2021).mkv", media_root)
    for step in ("downloading", "finished", "a day later"):
        if step == "finished":
            _finish(path, data)
        assert idx.scan().removed == 0
        idx.take_prints()
        now = _id(idx.db, "Films/Whole (2021).mkv")
        assert now not in (None, was) and _plays(client, now, data), step
        assert _positions(idx.db) == {was: [600.0, 601.0]} and _tracks(idx.db) == {was}, step
        index = client.get("/api/system/status").json()["index"]
        assert (index["forget"], index["forget_places"]) == (1, 1), step
    if ending == "back":
        _rename(path, "Films/Part (2021).mkv", media_root)
        idx.scan()
        assert _positions(idx.db) == {was: [600.0, 601.0]} and _plays(client, was, data)
        assert _id(idx.db, "Films/Whole (2021).mkv") is None
    else:
        count, token = idx.forget_offer()
        assert idx.forget(token, count) == 1
        assert _positions(idx.db) == {} and _plays(client, now, data)
    assert idx.note() is None and idx.forget_offer() is None


def test_finished_where_it_was_then_renamed(tmp_path: Path) -> None:
    """The usual download: its fingerprint is taken once it's whole, and from then on it's followed."""
    root = tmp_path / "drive"
    _films(root, 6)
    path, data = _part(root, "Films/Part (2021).mkv")
    db, idx = _library(tmp_path, root)
    was = _id(db, "Films/Part (2021).mkv")
    _place(db, was)
    _finish(path, data)
    idx.scan()
    idx.take_prints()
    _rename(path, "Films/Whole (2021).mkv", root)
    idx.scan()
    assert _id(db, "Films/Whole (2021).mkv") == was and _positions(db) == {was: [600.0, 601.0]}
    assert idx.note() is None
