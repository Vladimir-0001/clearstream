"""Day 31 P0 (docs/LIBRARY-HEALTH.md "A missing drive never empties the library"): a scan never forgets a root's files
because its drive is gone. A drive late at boot leaves its mount point an empty folder; before this, the scan deleted
every media row of that root, and ON DELETE CASCADE took every account's resume point, track choice and health row.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import indexer as indexer_mod
from app.db import Database
from app.indexer import CONFIRM_SECONDS, MARKER, ForgetRefused, MediaIndexer
from tests.conftest import login

PERSONAL = ("user_playback", "user_tracks", "media_health")


def _library(root: Path, films: int) -> list[Path]:
    paths = []
    for i in range(films):
        f = root / "Films" / f"Film {i:02d} (2020)" / f"Film {i:02d} (2020).mkv"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * (100 + i))
        paths.append(f)
    return paths


def _db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    return db


def _places(db: Database) -> None:
    """Every account's own rows on every file: a resume point, a track choice, a health check."""
    now = time.time()
    with db.connect() as conn:
        for (media_id, rel) in conn.execute("SELECT id, rel_path FROM media").fetchall():
            conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                         "VALUES('member', ?, 600, 7200, ?)", (media_id, now))
            conn.execute("INSERT INTO user_tracks(username, media_id, audio, subtitle, updated_at) "
                         "VALUES('member', ?, 'eng', 'eng', ?)", (media_id, now))
            conn.execute("INSERT INTO media_health(media_id, rel_path, size, mtime, version, status, result, "
                         "checked_at) VALUES(?, ?, 1, 1, 1, 'ok', '{}', ?)", (media_id, rel, now))


def _counts(db: Database) -> dict[str, int]:
    with db.connect() as conn:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608 - fixed names
                for t in ("media", *PERSONAL)}


def test_an_empty_mount_point_keeps_the_library_and_everyones_places(tmp_path: Path) -> None:
    """The drive is missing at start: its mount point is an empty folder. Nothing is forgotten (failed before)."""
    root = tmp_path / "drive"
    _library(root, 12)
    db = _db(tmp_path)
    MediaIndexer(db, [root]).scan()
    _places(db)
    before = _counts(db)
    assert before == {"media": 12, "user_playback": 12, "user_tracks": 12, "media_health": 12}
    shutil.move(root, tmp_path / "unplugged")
    root.mkdir()  # the bare mount point
    late = MediaIndexer(db, [root])
    stats = late.scan()
    assert stats.removed == 0
    assert _counts(db) == before
    assert late.unavailable == {0: "empty"}
    assert "disconnected" in (late.note() or "")  # #401 S6 (revised): a root with rows that turns up empty warns
    # The drive is back: the same rows, the same ids, the places intact, and the note gone.
    root.rmdir()
    shutil.move(tmp_path / "unplugged", root)
    stats = late.scan()
    assert (stats.removed, stats.upserted) == (0, 0)
    assert _counts(db) == before
    assert late.unavailable == {} and late.note() is None


def test_a_root_never_scanned_with_files_can_start_empty(tmp_path: Path) -> None:
    """Guard: a new, empty folder with no rows is just an empty library, not a missing drive."""
    root = tmp_path / "new"
    root.mkdir()
    idx = MediaIndexer(_db(tmp_path), [root])
    assert idx.scan().removed == 0
    assert getattr(idx, "unavailable", {}) == {}
    assert getattr(idx, "note", lambda: None)() in (None, "The downloads folder is empty for now.")  # #401 S6


def test_an_empty_extra_library_keeps_its_rows_while_downloads_go_on(tmp_path: Path) -> None:
    """Two roots: the extra library's drive is gone, the downloads folder still scans and prunes normally."""
    downloads, extra = tmp_path / "downloads", tmp_path / "films"
    dl = _library(downloads, 3)
    _library(extra, 20)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [downloads, extra])
    idx.scan()
    _places(db)
    shutil.rmtree(extra)
    extra.mkdir()
    dl[0].unlink()  # one download deleted by hand: forgotten at once
    stats = idx.scan()
    assert stats.removed == 1
    assert _counts(db) == {"media": 22, "user_playback": 22, "user_tracks": 22, "media_health": 22}
    assert idx.unavailable == {1: "empty"}


def test_many_files_missing_at_once_are_held_until_a_later_scan_confirms(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """A share partly there: 15 of 40 files missing (between HOLD_SHARE and CONFIRM_ONLY_SHARE) are kept, and
    forgotten only when a scan CONFIRM_SECONDS later (the monotonic clock) still misses them (failed before: all 15
    went on the first scan)."""
    root = tmp_path / "drive"
    films = _library(root, 40)
    db = _db(tmp_path)
    clock = [1_000_000.0]
    monkeypatch.setattr(indexer_mod.time, "monotonic", lambda: clock[0])
    idx = MediaIndexer(db, [root])
    idx.scan()
    _places(db)
    for f in films[:15]:
        f.unlink()
    assert idx.scan().removed == 0
    assert _counts(db)["user_playback"] == 40
    assert "15 files went missing" in (idx.note() or "") and "Forget them" in (idx.note() or "")
    clock[0] += CONFIRM_SECONDS / 2
    assert idx.scan().removed == 0
    clock[0] += CONFIRM_SECONDS / 2
    assert idx.scan().removed == 15
    assert _counts(db) == {"media": 25, "user_playback": 25, "user_tracks": 25, "media_health": 25}
    assert idx.held == {} and idx.note() is None


def test_b1_a_bare_mount_point_with_one_new_download_never_forgets_on_time(tmp_path: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """The merge desk's review, B1: the drive mounts late, the bind mount stays on the bare directory, and the first
    Get & play download lands there, so the root isn't empty and all 40 rows are "missing". Failed before: a scan
    6 h + 1 s later forgot all 40 (media 1, every place gone). Now nothing goes on time, and on a folder never marked
    there's no Forget either (#401 S3) until the owner marks it as the drive."""
    downloads, root = tmp_path / "downloads", tmp_path / "drive"
    downloads.mkdir()
    _library(root, 40)
    db = _db(tmp_path)
    clock = [1_000_000.0]
    monkeypatch.setattr(indexer_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(indexer_mod.time, "time", lambda: clock[0])  # the first version timed holds on time.time
    idx = MediaIndexer(db, [downloads, root])
    idx.scan()
    _places(db)
    shutil.rmtree(root)
    (root / "Downloads").mkdir(parents=True)
    (root / "Downloads" / "New Film (2024).mkv").write_bytes(b"y" * 200)  # the bare directory's one new file
    assert idx.scan().removed == 0
    clock[0] += CONFIRM_SECONDS + 1
    assert idx.scan().removed == 0
    clock[0] += 10 * CONFIRM_SECONDS
    assert idx.scan().removed == 0
    assert _counts(db) == {"media": 41, "user_playback": 40, "user_tracks": 40, "media_health": 40}
    note = idx.note() or ""
    assert "40 files went missing" in note and "may be late or missing" in note and MARKER in note
    assert idx.forget_offer() is None  # never marked: no button (#401 S3)
    (root / MARKER).write_text("")  # the owner: this folder is the drive; a marker alone never lets them go
    assert idx.scan().removed == 0
    count, token = idx.forget_offer()
    assert count == 40 and idx.forget(token, count) == 40  # the administrator: they're really gone
    assert _counts(db) == {"media": 1, "user_playback": 0, "user_tracks": 0, "media_health": 0}


@pytest.mark.parametrize("films", [2, 3, 9])
def test_a_small_library_on_a_bare_mount_point_with_one_new_download_keeps_everything(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, films: int) -> None:
    """Day 31 follow-up (the soak's F6b): B1's case on a small library. Failed on f7a8eb94: under HOLD_MIN (10) there
    was no hold, so 3 of 3 missing were forgotten at the first scan, with every place. Now half a root or more is held
    for the marker at any size."""
    downloads, root = tmp_path / "downloads", tmp_path / "drive"
    downloads.mkdir()
    _library(root, films)
    db = _db(tmp_path)
    clock = [1_000_000.0]
    monkeypatch.setattr(indexer_mod.time, "monotonic", lambda: clock[0])
    idx = MediaIndexer(db, [downloads, root])
    idx.scan()
    _places(db)
    shutil.rmtree(root)
    (root / "Downloads").mkdir(parents=True)
    (root / "Downloads" / "New Film (2024).mkv").write_bytes(b"y" * 200)
    assert idx.scan().removed == 0
    clock[0] += 10 * CONFIRM_SECONDS
    assert idx.scan().removed == 0
    assert _counts(db) == {"media": films + 1, "user_playback": films, "user_tracks": films, "media_health": films}
    assert MARKER in (idx.note() or "") and idx.forget_offer() is None
    (root / MARKER).write_text("")  # the owner: the files really are gone, this folder is the drive
    idx.scan()
    count, token = idx.forget_offer()
    assert idx.forget(token, count) == films


@pytest.mark.parametrize(("films", "deleted"), [(2, 1), (3, 1), (8, 2)])
def test_one_file_of_a_tiny_library_or_under_half_still_goes_at_once(tmp_path: Path, films: int,
                                                                     deleted: int) -> None:
    """Guard (passes before too): a fresh install's first deletion (one film of two) and under half of a small root go
    at once; no row waits for the marker (SMALL_MIN). (Its only film deleted leaves the root empty: the P0's empty-root
    rule keeps it, as LIBRARY-HEALTH.md says.)"""
    root = tmp_path / "drive"
    paths = _library(root, films)
    idx = MediaIndexer(_db(tmp_path), [root])
    idx.scan()
    for f in paths[:deleted]:
        f.unlink()
    assert idx.scan().removed == deleted
    assert getattr(idx, "held", {}) == {}


def test_half_of_a_small_library_deleted_waits_for_the_administrator(tmp_path: Path) -> None:
    """2 of 4 deleted by hand reads like a half-there drive: kept until the administrator says so (Forget; a library
    folder marked as the drive, #401 S3)."""
    downloads, root = tmp_path / "downloads", tmp_path / "drive"
    downloads.mkdir()
    paths = _library(root, 4)
    (root / MARKER).write_text("")
    idx = MediaIndexer(_db(tmp_path), [downloads, root])
    idx.scan()
    for f in paths[:2]:
        f.unlink()
    assert idx.scan().removed == 0
    assert "Forget them" in (idx.note() or "")
    count, token = idx.forget_offer()
    assert idx.forget(token, count) == 2


def test_b1_downloads_on_a_bare_mount_point_never_thin_a_hold_out(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's re-review: the shares were of the root's current size, so each new download on the bare mount point
    grew it while the missing count stayed: at the 42nd download (about 7 h) one scan removed all 40. Now a hold's
    shares are of the root's size when it began."""
    root = tmp_path / "drive"
    _library(root, 40)
    db = _db(tmp_path)
    clock = [1_000_000.0]
    monkeypatch.setattr(indexer_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(indexer_mod.time, "time", lambda: clock[0])
    idx = MediaIndexer(db, [root])
    idx.scan()
    _places(db)
    shutil.rmtree(root)
    (root / "Downloads").mkdir(parents=True)
    for n in range(130):  # a download every 10 minutes for almost a day
        (root / "Downloads" / f"New {n:03d} (2024).mkv").write_bytes(b"y" * (200 + n))
        clock[0] += 600
        assert idx.scan().removed == 0, n
    assert _counts(db)["user_playback"] == 40 and _counts(db)["media"] == 170


def test_s1_a_folder_the_walk_cannot_read_removes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's review, S1: os.walk skipped an unreadable folder silently, so a show's 8 episodes (below the hold
    thresholds) went at once. The folder fails to list (as for a permission or I/O error, also when CI runs as root)."""
    import os

    root = tmp_path / "drive"
    _library(root, 40)
    show = root / "Shows" / "Show"
    show.mkdir(parents=True)
    for e in range(8):
        (show / f"Show S01E{e + 1:02d}.mkv").write_bytes(b"e" * 50)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [root])
    idx.scan()
    real_scandir = os.scandir

    def scandir(path: object = ".") -> object:
        if Path(os.fspath(path)) == show.resolve():
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert idx.scan().removed == 0
    assert _counts(db)["media"] == 48


def test_s2_a_file_listed_but_unreadable_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's review, S2: a file whose stat() failed (a bad sector) dropped out of what the scan saw and went."""
    root = tmp_path / "drive"
    films = _library(root, 40)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [root])
    idx.scan()
    real_stat, bad = Path.stat, films[3]

    def stat(self: Path, *args: object, **kwargs: object) -> object:
        if self == bad:
            raise OSError(5, "Input/output error")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert idx.scan().removed == 0
    assert _counts(db)["media"] == 40


def test_a_dead_mount_is_unavailable_not_a_failed_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Python 3.12's is_dir() raises on ENOTCONN/EIO: the root is unavailable and the other roots still update."""
    dead, live = tmp_path / "dead", tmp_path / "live"
    _library(dead, 12)
    _library(live, 2)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [dead, live])
    idx.scan()
    real_is_dir = Path.is_dir

    def is_dir(self: Path) -> bool:
        if self == dead:
            raise OSError(107, "Transport endpoint is not connected")
        return real_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    (live / "New (2024).mkv").write_bytes(b"n" * 10)
    stats = idx.scan()
    assert stats.removed == 0 and stats.upserted == 1
    assert _counts(db)["media"] == 15 and "disconnected" in (idx.note() or "")


def test_held_files_that_come_back_are_never_forgotten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "drive"
    films = _library(root, 40)
    db = _db(tmp_path)
    clock = [1_000_000.0]
    monkeypatch.setattr(indexer_mod.time, "monotonic", lambda: clock[0])
    idx = MediaIndexer(db, [root])
    idx.scan()
    _places(db)
    moved = tmp_path / "away"
    moved.mkdir()
    for f in films[:30]:
        shutil.move(f, moved / f.name)
    idx.scan()
    for f in films[:30]:
        shutil.move(moved / f.name, f)
    clock[0] += CONFIRM_SECONDS + 1
    assert idx.scan().removed == 0
    assert _counts(db)["user_playback"] == 40 and idx.held == {}


def test_a_marker_never_lets_a_big_removal_go(tmp_path: Path) -> None:
    """The lead's probe (the marker redesign): the marker is placed on day one, then 30 of 40 files vanish while the
    drive is there. Failed on 2cac6c0b: the marker switched the hold off and all 30 went, with every place."""
    root = tmp_path / "drive"
    films = _library(root, 40)
    (root / MARKER).write_text("")
    db = _db(tmp_path)
    idx = MediaIndexer(db, [root])
    idx.scan()
    _places(db)
    for f in films[:30]:
        f.unlink()
    assert idx.scan().removed == 0
    assert _counts(db)["user_playback"] == 40


def test_a_drive_seen_with_its_marker_and_now_without_is_not_the_drive(tmp_path: Path) -> None:
    """The marker says which folder is the real drive: once seen, the same folder without it (the bare mount point,
    with one new download landed there) keeps every row, and the note says so. No Forget is offered for it (#401 B2):
    the marker put back is what lets the root be read again. (A library root: root 0, the downloads folder, never
    uses the marker, #401 N1.)"""
    downloads, root = tmp_path / "downloads", tmp_path / "drive"
    downloads.mkdir()
    _library(root, 3)
    (root / MARKER).write_text("")
    db = _db(tmp_path)
    idx = MediaIndexer(db, [downloads, root])
    idx.scan()
    shutil.rmtree(root)
    (root / "Downloads").mkdir(parents=True)
    (root / "Downloads" / "New Film (2024).mkv").write_bytes(b"y")
    assert idx.scan().removed == 0
    assert idx.unavailable == {1: "unmarked"} and MARKER in (idx.note() or "")
    assert _counts(db)["media"] == 4  # the lead (#401 re-review): unmarked keeps every row, and still adds the new one
    assert idx.forget_offer() is None
    with pytest.raises(ForgetRefused):
        idx.forget("anything", 3)
    assert _counts(db)["media"] == 4


@pytest.mark.parametrize("kind", ["folder", "link", "bytes"])
def test_only_a_regular_empty_file_is_a_marker(tmp_path: Path, kind: str) -> None:
    """A download named .clearstream-library (a folder, or a file with bytes) or a link is never the administrator's
    marker, so its later absence never makes the root "unmarked"."""
    downloads, root = tmp_path / "downloads", tmp_path / "drive"
    downloads.mkdir()
    _library(root, 3)
    target = root / MARKER
    if kind == "folder":
        target.mkdir()
    elif kind == "link":
        (tmp_path / "elsewhere").write_text("")
        target.symlink_to(tmp_path / "elsewhere")
    else:
        target.write_bytes(b"a download")
    idx = MediaIndexer(_db(tmp_path), [downloads, root])
    idx.scan()
    assert idx._marked_roots() == set()
    shutil.rmtree(target) if kind == "folder" else target.unlink()
    idx.scan()
    assert idx.unavailable == {}


def test_a_few_deleted_files_still_go_at_once(tmp_path: Path) -> None:
    """Guard (passed before too): deleting a film or two is forgotten on the next scan, as always."""
    root = tmp_path / "drive"
    films = _library(root, 40)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [root])
    idx.scan()
    for f in films[:3]:
        f.unlink()
    assert idx.scan().removed == 3
    assert getattr(idx, "held", {}) == {}


def test_settings_status_says_so_in_plain_words(tmp_path: Path) -> None:
    """A library folder (not the downloads folder) found empty: the note warns in plain words."""
    downloads, root = tmp_path / "downloads", tmp_path / "drive"
    downloads.mkdir()
    _library(root, 3)
    idx = MediaIndexer(_db(tmp_path), [downloads, root])
    idx.scan()
    assert idx.note() == "The downloads folder is empty for now."  # no warning (#401 S6)
    shutil.rmtree(root)
    root.mkdir()
    idx.scan()
    note = idx.note()
    assert note and "disconnected" in note and "places are kept" in note


def _held_library(root: Path, films: int, gone: int, tmp_path: Path) -> tuple[MediaIndexer, Database, list[Path]]:
    paths = _library(root, films)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [root])
    idx.scan()
    _places(db)
    for f in paths[:gone]:
        f.unlink()
    assert idx.scan().removed == 0
    return idx, db, paths


def test_forget_is_the_administrators_word_through_settings(client: TestClient, media_root: Path) -> None:
    """POST /api/library/forget: the administrator with the CSRF token, the page's token and its count; it removes
    exactly the rows shown, at once. Failed on #401's head (it took no token or count and acted at the next scan)."""
    token = login(client)
    _library(media_root, 4)
    idx = client.app.state.cs.indexer
    idx.scan()
    assert client.get("/api/system/status").json()["index"]["forget"] == 0
    for f in sorted(media_root.glob("Films/Film 0*/*.mkv"))[:2]:
        f.unlink()
    idx.scan()  # 2 of 6 missing: past a quarter of the folder in a day, held for the administrator (#401 S2)
    status = client.get("/api/system/status").json()["index"]
    assert status["forget"] == 2 and status["forget_token"]
    body = {"token": status["forget_token"], "count": 2}
    assert client.post("/api/library/forget", json=body, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.post("/api/library/forget", json={**body, "count": 1}).status_code == 409  # not what was shown
    answer = client.post("/api/library/forget", json=body, headers={"X-CSRF-Token": token})
    assert answer.status_code == 200 and answer.json() == {"forgotten": 2}
    with idx.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM media WHERE root_index = 0").fetchone()[0] == 4


def test_401_b1_a_forget_never_waits_for_later(tmp_path: Path) -> None:
    """#401 B1: pressed while the drive is missing, Forget does nothing then, and nothing later: when an empty mount
    point appears afterwards, all 40 stay (failed on #401's head: a pending forget deleted all 40 then)."""
    root = tmp_path / "drive"
    _library(root, 40)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [root])
    idx.scan()
    shutil.move(root, tmp_path / "unplugged")
    idx.scan()
    assert idx.forget_offer() is None
    with pytest.raises(ForgetRefused):
        idx.forget("stale", 40)
    root.mkdir()  # the bare mount point
    (root / "New (2024).mkv").write_bytes(b"y")
    for _ in range(3):
        idx.scan()
    assert _counts(db)["media"] == 41


def test_401_b1_forget_takes_exactly_what_was_shown(tmp_path: Path) -> None:
    """15 held when the page showed them; 20 more vanish before the press: Forget removes the 15 and no more
    (failed on #401's head: the next scan removed 35)."""
    root = tmp_path / "drive"
    idx, db, paths = _held_library(root, 40, 15, tmp_path)
    count, token = idx.forget_offer()
    assert count == 15
    for f in paths[15:35]:
        f.unlink()
    idx.scan()
    assert idx.forget(token, count) == 15
    assert _counts(db)["media"] == 25


def test_401_b1_forget_waits_for_a_running_scan_and_never_races_it(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    from app import indexer as indexer_module

    root = tmp_path / "drive"
    idx, db, _ = _held_library(root, 40, 15, tmp_path)
    count, token = idx.forget_offer()
    monkeypatch.setattr(indexer_module, "FORGET_WAIT", 0)
    with idx._lock, pytest.raises(ForgetRefused) as refused:  # a scan is running
        idx.forget(token, count)
    assert refused.value.code == "busy" and _counts(db)["media"] == 40


def test_401_b2_no_forget_for_an_empty_or_missing_drive(tmp_path: Path) -> None:
    """#401 B2: the late-drive case (an empty mount point) offers nothing to forget (failed on #401's head: the button
    showed, and one tap deleted the whole folder)."""
    root = tmp_path / "drive"
    _library(root, 40)
    idx = MediaIndexer(_db(tmp_path), [root])
    idx.scan()
    shutil.rmtree(root)
    root.mkdir()
    idx.scan()
    assert idx.unavailable == {0: "empty"} and idx.forget_offer() is None


def test_401_b2_a_drive_gone_or_files_back_at_the_press_forgets_nothing(tmp_path: Path) -> None:
    root = tmp_path / "drive"
    idx, db, paths = _held_library(root, 40, 15, tmp_path)
    count, token = idx.forget_offer()
    paths[0].write_bytes(b"back")
    with pytest.raises(ForgetRefused) as refused:
        idx.forget(token, count)
    assert refused.value.code == "changed"
    paths[0].unlink()
    shutil.move(root, tmp_path / "away")  # the drive drops between the page and the press
    with pytest.raises(ForgetRefused) as refused:
        idx.forget(token, count)
    assert refused.value.code == "unavailable" and _counts(db)["media"] == 40


def test_401_s1_a_hold_survives_a_restart(tmp_path: Path) -> None:
    """#401 S1: the hold (its rows and the root's size when it began) is kept in the database: a restart while
    downloads land on a bare mount point can't thin a small library's hold out (failed on #401's head)."""
    root = tmp_path / "drive"
    _library(root, 3)
    db = _db(tmp_path)
    first = MediaIndexer(db, [root])
    first.scan()
    shutil.rmtree(root)
    (root / "Downloads").mkdir(parents=True)
    (root / "Downloads" / "New 1 (2024).mkv").write_bytes(b"y")
    first.scan()
    assert first.held
    again = MediaIndexer(db, [root])  # the app restarted
    for i in range(2, 9):
        (root / "Downloads" / f"New {i} (2024).mkv").write_bytes(b"y")
    again.scan()
    assert again.held[0][1] == first.held[0][1] and again.held[0][2] == 3
    assert _counts(db)["media"] == 3 + 8


def test_401_s2_small_removals_cant_add_up_past_a_quarter_a_day(tmp_path: Path) -> None:
    """#401 S2: 6 of 40 go at once; 6 more the same day would pass 25 % of the root in 24 h, so they wait for the
    administrator (failed on #401's head: each batch under the threshold went)."""
    root = tmp_path / "drive"
    paths = _library(root, 40)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [root])
    idx.scan()
    for f in paths[:6]:
        f.unlink()
    assert idx.scan().removed == 6
    for f in paths[6:12]:
        f.unlink()
    assert idx.scan().removed == 0
    assert "Forget them" in (idx.note() or "")
    count, token = idx.forget_offer()
    assert count == 6 and idx.forget(token, count) == 6


def test_401_n1_the_downloads_folder_never_learns_a_marker(tmp_path: Path) -> None:
    """#401 N1 (lead decision): root 0 is qBittorrent's save path, so a marker there (a download could put one) is never
    learned, and its later absence never makes the downloads folder "unmarked" (failed on #401's head)."""
    downloads = tmp_path / "downloads"
    _library(downloads, 3)
    (downloads / MARKER).write_text("")
    idx = MediaIndexer(_db(tmp_path), [downloads])
    idx.scan()
    assert idx._marked_roots() == set()
    (downloads / MARKER).unlink()
    idx.scan()
    assert idx.unavailable == {}


def test_401_b2_one_confirmation_per_root(tmp_path: Path) -> None:
    """Two roots with holds: the offer is one root's rows (its own count and token), the next root's after that
    (failed on #401's head: one press took every root's)."""
    downloads, root = tmp_path / "downloads", tmp_path / "drive"
    first, second = _library(downloads, 6), _library(root, 8)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [downloads, root])
    idx.scan()
    for f in first[:2] + second[:3]:
        f.unlink()
    idx.scan()  # each past a quarter of its folder: held for the administrator
    assert "2 files went missing" in (idx.note() or "") and "Another library folder" in (idx.note() or "")  # N6
    count, token = idx.forget_offer()
    assert count == 2 and idx.forget(token, count) == 2
    count, token = idx.forget_offer()
    assert count == 3 and idx.forget(token, count) == 3
    assert idx.forget_offer() is None and _counts(db)["media"] == 9


def test_401_n3_a_member_cant_forget(authed: TestClient, client: TestClient, media_root: Path) -> None:
    from tests.test_accounts import create, member

    _library(media_root, 4)
    idx = client.app.state.cs.indexer
    idx.scan()
    for f in sorted(media_root.glob("Films/Film 0*/*.mkv"))[:2]:
        f.unlink()
    idx.scan()
    count, token = idx.forget_offer()
    create(authed)
    other = member(client)
    assert other.get("/api/system/status").json()["index"]["forget"] == 0  # not offered to a member either
    assert other.post("/api/library/forget", json={"token": token, "count": count}).status_code == 403
    assert idx.forget_offer() == (count, token)


# ----- #401 combined review (806d56e2 + 15abe9ac)


def _marked_library(tmp_path: Path, films: int) -> tuple[MediaIndexer, Database, Path, list[Path]]:
    downloads, root = tmp_path / "downloads", tmp_path / "drive"
    downloads.mkdir()
    paths = _library(root, films)
    (root / MARKER).write_text("")
    db = _db(tmp_path)
    idx = MediaIndexer(db, [downloads, root])
    idx.scan()
    return idx, db, root, paths


def test_401c_b1_a_file_it_cant_look_at_is_never_forgotten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's probe: 25 of 40 missing and held; they come back inside a folder Clearstream can't read. Only "no
    such file" is gone: the press refuses and removes nothing (failed on 15abe9ac: lexists said False on the
    permission error, so 25 rows went while all 40 files were on disk). CI runs as root, so the folder's refusal is
    os.lstat's PermissionError."""
    idx, db, root, paths = _marked_library(tmp_path, 40)
    moved = {p.name: p for p in paths[:25]}
    for p in moved.values():
        shutil.move(p, tmp_path / p.name)
    idx.scan()
    count, token = idx.forget_offer()
    for name, p in moved.items():
        shutil.move(tmp_path / name, p)
    real = indexer_mod.os.lstat

    def lstat(path, *args, **kwargs):  # os.lstat's own signature
        if Path(path).name in moved:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)
    monkeypatch.setattr(indexer_mod.os, "lstat", lstat)
    with pytest.raises(ForgetRefused) as refused:
        idx.forget(token, count)
    assert refused.value.code == "unavailable" and _counts(db)["media"] == 40


def test_401c_b1_a_folder_the_scan_couldnt_read_is_never_offered(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    idx, db, root, paths = _marked_library(tmp_path, 40)
    for p in paths[:25]:
        p.unlink()
    idx.scan()
    assert idx.forget_offer() is not None
    real = idx._walk
    monkeypatch.setattr(idx, "_walk", lambda r, *rows: (real(r, *rows)[0], [str(r / "Films")] if r == root.resolve() else []))
    idx.scan()  # this scan couldn't read a folder of the drive
    assert idx.forget_offer() is None


def test_401c_s1_a_hold_whose_files_came_back_ends(tmp_path: Path) -> None:
    """A cap-made hold whose files all come back ends, and what's missing now is judged afresh: no frozen hold of
    nothing ("0 files went missing", no button), failed on 15abe9ac."""
    root = tmp_path / "drive"
    paths = _library(root, 40)
    idx = MediaIndexer(_db(tmp_path), [root])
    idx.scan()
    for f in paths[:6]:
        f.unlink()
    idx.scan()
    away = []
    for f in paths[6:12]:
        shutil.move(f, tmp_path / f.name)
        away.append(f)
    idx.scan()
    assert idx.held
    for f in away:
        shutil.move(tmp_path / f.name, f)
    for f in paths[37:40]:
        f.unlink()  # meanwhile 3 other films are deleted: still past the day's quarter, but none of the held ones
    idx.scan()
    note = idx.note() or ""
    assert "0 files" not in note and "3 files went missing" in note
    assert idx.forget_offer()[0] == 3  # a button for what is missing now, not a frozen hold of nothing


def test_401c_s2_waves_just_under_half_wait_for_the_administrator(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """49 of 100, then 25 of the 51 left, each released after its 6 h: the second would make 74 of 100 in a day, so it
    waits for the administrator (failed on 15abe9ac: 49 % waves took 86 of 100 in 18 h)."""
    root = tmp_path / "drive"
    paths = _library(root, 100)
    db = _db(tmp_path)
    clock = [1_000_000.0]
    monkeypatch.setattr(indexer_mod.time, "monotonic", lambda: clock[0])
    idx = MediaIndexer(db, [root])
    idx.scan()
    for f in paths[:49]:
        f.unlink()
    assert idx.scan().removed == 0
    clock[0] += CONFIRM_SECONDS + 1
    assert idx.scan().removed == 49
    for f in paths[49:74]:
        f.unlink()
    assert idx.scan().removed == 0
    clock[0] += CONFIRM_SECONDS + 1
    assert idx.scan().removed == 0
    assert "until you confirm" in (idx.note() or "") and _counts(db)["media"] == 51


def test_401c_s3_most_of_a_folder_never_marked_has_no_button(tmp_path: Path) -> None:
    """Lead decision: a hold of half a folder or more that was never marked may be a late drive: no Forget, and the
    note says how to confirm (mark the folder as the drive). On the downloads folder (root 0, never marked) there's
    no Forget for it at all."""
    downloads, root = tmp_path / "downloads", tmp_path / "drive"
    paths = _library(root, 10)
    down = _library(downloads, 10)
    idx = MediaIndexer(_db(tmp_path), [downloads, root])
    idx.scan()
    for f in paths[:6] + down[:6]:
        f.unlink()
    idx.scan()
    assert idx.forget_offer() is None
    assert "may be late or missing" in (idx.note() or "")
    (root / MARKER).write_text("")
    idx.scan()
    count, _ = idx.forget_offer()
    assert count == 6  # the marked folder's; the downloads folder's 6 stay held without a button


def test_401c_a_known_mark_on_the_downloads_folder_is_its_identity(tmp_path: Path) -> None:
    """#401 N1 (revised): the downloads folder (root 0) uses the marker like any other root once learned, so its
    marker gone reads "unmarked" (the late drive), rows kept, and the marker back reads it again."""
    downloads = tmp_path / "downloads"
    _library(downloads, 40)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [downloads])
    idx.scan()
    db.set_setting("library.marked", json.dumps([str(downloads)]))  # learned once (a real marker), now gone
    idx.scan()
    assert idx.unavailable == {0: "unmarked"} and _counts(db)["media"] == 40
    (downloads / MARKER).write_text("")
    idx.scan()
    assert idx.unavailable == {}


def test_401d_an_unmarked_downloads_folder_still_indexes_new_files_and_removes_none(tmp_path: Path) -> None:
    """The lead's decision (#401 re-review): "unmarked" protects removals only, never additions. Production's films
    and Get & play's downloads share root 0: with its marker gone, a new download still appears, and nothing goes,
    not even a file really deleted meanwhile. The note names the folder and says when to put the marker back.
    Fail-before (89ebf4a9): the new file never appeared while unmarked."""
    downloads = tmp_path / "downloads"
    films = _library(downloads, 40)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [downloads])
    idx.scan()
    db.set_setting("library.marked", json.dumps([str(downloads)]))  # learned once, the marker now gone
    films[0].unlink()  # really deleted while unmarked: kept until the marker is back
    new = downloads / "Arrival (2016)" / "Arrival.2016.1080p.mkv"
    new.parent.mkdir(parents=True)
    new.write_bytes(b"x" * 500)
    stats = idx.scan()
    assert idx.unavailable == {0: "unmarked"} and stats.removed == 0 and idx.forget_offer() is None
    with db.connect() as conn:
        rels = {r[0] for r in conn.execute("SELECT rel_path FROM media")}
    assert "Arrival (2016)/Arrival.2016.1080p.mkv" in rels and len(rels) == 41  # the new one in, the deleted one kept
    note = idx.note() or ""
    assert note.startswith(f"The library marker ({MARKER}) in downloads is missing. Put it back once your files show")
    (downloads / MARKER).write_text("")
    idx.scan()
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM media").fetchone()[0] == 40  # marked again: the one deletion goes


def test_401c_s5_busy_is_503_and_changed_is_409(client: TestClient, media_root: Path,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    login(client)
    _library(media_root, 4)
    idx = client.app.state.cs.indexer
    idx.scan()
    for f in sorted(media_root.glob("Films/Film 0*/*.mkv"))[:2]:
        f.unlink()
    idx.scan()
    count, token = idx.forget_offer()
    monkeypatch.setattr(indexer_mod, "FORGET_WAIT", 0)
    with idx._lock:
        assert client.post("/api/library/forget", json={"token": token, "count": count}).status_code == 503
    assert client.post("/api/library/forget", json={"token": "stale", "count": count}).status_code == 409


def test_401c_s6_only_a_downloads_folder_with_no_rows_is_empty_for_now(tmp_path: Path) -> None:
    """#401 S6 (revised): a new, empty downloads folder (no rows) is "empty for now", no warning, no Forget; one with
    rows that turns up empty is the late or missing drive and warns."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    db = _db(tmp_path)
    idx = MediaIndexer(db, [downloads])
    idx.scan()
    assert idx.note() == "The downloads folder is empty for now." and idx.forget_offer() is None
    paths = _library(downloads, 3)
    idx.scan()
    assert idx.note() is None
    for f in paths:
        f.unlink()
    shutil.rmtree(downloads / "Films")
    idx.scan()
    assert "disconnected" in (idx.note() or "") and _counts(db)["media"] == 3


def test_401c_n1_n2_bad_or_future_records_are_dropped_or_read_as_now(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "drive"
    _library(root, 40)
    db = _db(tmp_path)
    now = [2_000_000_000.0]
    monkeypatch.setattr(indexer_mod.time, "time", lambda: now[0])
    db.set_setting("library.held", json.dumps({str(root): {"rows": "x", "base": "y"}, "other": 5}))
    db.set_setting("library.removed", json.dumps({str(root): [[now[0] + 10 * 86400, 7], ["bad"], [1, -3]],
                                                  "x": "y"}))
    idx = MediaIndexer(db, [root])
    idx.scan()  # nothing raised
    assert idx.held == {} and idx._recent_removed(0) == 7  # a future time reads as now
    now[0] += 25 * 3600
    assert idx._recent_removed(0) == 0  # and it ends a day later, as any other


def _press(idx: MediaIndexer) -> None:
    """The administrator's Forget as either version of the API offers it, so the probes below are behavioural on
    793751d4 too (#401 N7): there, forget() took nothing and acted at the next scan."""
    if hasattr(idx, "forget_offer"):
        offer = idx.forget_offer()
        if offer:
            with contextlib.suppress(ForgetRefused):
                idx.forget(offer[1], offer[0])
    else:
        idx.forget()


def test_401_n7_b1_a_press_while_the_drive_is_missing_removes_nothing_later(tmp_path: Path) -> None:
    """Guard (passes on 793751d4 too: there a missing root dropped its hold, so nothing was pending)."""
    root = tmp_path / "drive"
    _library(root, 40)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [root])
    idx.scan()
    for f in sorted(root.glob("Films/*/*.mkv"))[:25]:
        f.unlink()
    idx.scan()
    shutil.move(root, tmp_path / "unplugged")
    idx.scan()
    _press(idx)
    root.mkdir()
    (root / "New (2024).mkv").write_bytes(b"y")
    idx.scan()
    idx.scan()
    assert _counts(db)["media"] == 41


def test_401_n7_b1_a_press_takes_no_more_than_was_held(tmp_path: Path) -> None:
    """Failed on 793751d4: 12 held, 8 more vanished, the press took 20 at the next scan."""
    root = tmp_path / "drive"
    paths = _library(root, 40)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [root])
    idx.scan()
    for f in paths[:12]:
        f.unlink()
    idx.scan()
    held = len(next(iter(idx.held.values()))[1])
    for f in paths[12:20]:
        f.unlink()
    _press(idx)
    idx.scan()
    assert _counts(db)["media"] == 40 - held


def test_401_n7_b2_a_press_on_an_empty_mount_point_removes_nothing(tmp_path: Path) -> None:
    """Failed on 793751d4: one press on the late-drive case deleted all 40 rows and their places."""
    root = tmp_path / "drive"
    _library(root, 40)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [root])
    idx.scan()
    shutil.rmtree(root)
    root.mkdir()
    idx.scan()
    _press(idx)
    idx.scan()
    assert _counts(db)["media"] == 40


@pytest.mark.parametrize(("verdict", "learned"), [(True, False), (None, False), (False, True)])
def test_401c_n1_the_downloads_folder_learns_a_marker_only_when_no_torrent_lists_it(
        tmp_path: Path, verdict: bool | None, learned: bool) -> None:
    """#401 N1 (revised, lead decision): root 0 is qBittorrent's save path, so its marker is learned only when
    qBittorrent says no torrent lists that file (True: a download carries it, ignored; None: qBittorrent couldn't be
    asked, no new mark this scan; False: learned)."""
    downloads = tmp_path / "downloads"
    _library(downloads, 10)
    (downloads / MARKER).write_text("")
    idx = MediaIndexer(_db(tmp_path), [downloads])
    asked = []
    idx.marker_listed = lambda path: asked.append(path) or verdict
    idx.scan()
    assert asked == [downloads / MARKER]
    assert (idx._marked_roots() == {str(downloads)}) is learned


def test_401c_n1_a_real_marker_on_the_downloads_folder_works_end_to_end(tmp_path: Path) -> None:
    """Production's case: the films live in the downloads folder (root 0). With a real marker (no torrent lists it),
    the late drive reads "unmarked", and most of the folder gone offers Forget (S3)."""
    downloads = tmp_path / "downloads"
    paths = _library(downloads, 10)
    (downloads / MARKER).write_text("")
    db = _db(tmp_path)
    idx = MediaIndexer(db, [downloads])
    idx.marker_listed = lambda path: False
    idx.scan()
    for f in paths[:6]:
        f.unlink()
    idx.scan()
    count, token = idx.forget_offer()
    assert count == 6 and idx.forget(token, count) == 6
    shutil.move(downloads, tmp_path / "unplugged")
    downloads.mkdir()
    (downloads / "New (2024).mkv").write_bytes(b"y")
    idx.scan()
    assert idx.unavailable == {0: "unmarked"} and _counts(db)["media"] == 5  # kept 4, and the new download added


def test_401c_n1_qbittorrent_is_asked_about_the_marker(client: TestClient, fake_qbit, media_root: Path) -> None:
    """app/main.py ``marker_listed``: a single-file torrent whose content is the marker is "listed"; nothing listing
    it is not; called from the scan's worker thread, with the app's loop."""
    import asyncio

    from app.main import marker_listed

    state = client.app.state.cs
    loop = client.portal.call(asyncio.get_running_loop)
    marker = media_root / MARKER
    save = state.settings.qbit_save_path.rstrip("/")
    assert marker_listed(state, loop, marker) is False
    fake_qbit.torrents["ab" * 20] = {"hash": "ab" * 20, "name": MARKER, "state": "uploading", "progress": 1,
                                     "save_path": save, "content_path": f"{save}/{MARKER}", "category": "",
                                     "tags": ""}
    state.qbit._read_cache.clear()
    assert marker_listed(state, loop, marker) is True


def test_a_whole_drive_with_the_download_folder_on_it_lists_each_film_once(tmp_path: Path) -> None:
    """install.sh's drive: the library is the whole drive, and downloads go into its Static folder."""
    drive = tmp_path / "drive"
    _library(drive, 3)
    _library(drive / "Static", 2)
    for junk in ("$RECYCLE.BIN", "System Volume Information", "lost+found"):
        (drive / junk).mkdir()
        (drive / junk / "Deleted Film (2020).mkv").write_bytes(b"x" * 200)
    db = _db(tmp_path)
    MediaIndexer(db, [drive / "Static", drive]).scan()
    with db.connect() as conn:
        rows = dict(conn.execute("SELECT root_index, COUNT(*) FROM media GROUP BY root_index").fetchall())
        assert not conn.execute("SELECT 1 FROM media WHERE rel_path LIKE '%Deleted%'").fetchall()
    assert rows == {0: 2, 1: 3}


EVERYTHING = (*PERSONAL, "playback", "media_finished", "media_intro", "media_damage")


def _everything(db: Database) -> None:
    """_places, and the rest that hangs on a file's row: finished marks, intro and credits, damage."""
    _places(db)
    with db.connect() as conn:
        for (media_id,) in conn.execute("SELECT id FROM media").fetchall():
            for table in EVERYTHING[len(PERSONAL):]:
                values = {"media_id": media_id}
                for _, name, kind, notnull, default, _ in conn.execute(f"PRAGMA table_info({table})"):
                    if notnull and default is None and name != "media_id":
                        values[name] = "x" if kind.upper().startswith("TEXT") else 1
                conn.execute(f"INSERT INTO {table}({','.join(values)}) "
                             f"VALUES({','.join('?' * len(values))})", tuple(values.values()))


def _rows(db: Database) -> dict[str, list[tuple]]:
    with db.connect() as conn:
        return {"media": [tuple(r) for r in conn.execute("SELECT id, root_index, rel_path FROM media ORDER BY id")],
                **{t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY media_id")]  # noqa: S608
                   for t in EVERYTHING}}


def _from_before(tmp_path: Path, films: int = 6) -> tuple[MediaIndexer, Database, Path, list[Path]]:
    """An install from before the nested-folder rule: the library is a drive, the downloads folder is on it, and the
    films in it (and one in the drive's lost+found) have a row for each, with everybody's places on them."""
    drive = tmp_path / "drive"
    _library(drive, films)
    nested = _library(drive / "Static", 9)
    (drive / "lost+found").mkdir()
    (drive / "lost+found" / "Rescued Film (2020).mkv").write_bytes(b"x" * 200)
    db = _db(tmp_path)
    idx = MediaIndexer(db, [drive / "Static", drive])
    for root_index, root in enumerate((drive / "Static", drive)):
        for f in sorted(root.rglob("*.mkv")):
            assert idx.index_file(root_index, f)
    _everything(db)
    return idx, db, drive, nested


def test_a_library_from_before_the_nested_rule_keeps_every_row_and_everyones_places(tmp_path: Path) -> None:
    """The desk on #896: a film listed twice before lost its second row, with the places on it. No row goes."""
    idx, db, _, _ = _from_before(tmp_path)
    before = _rows(db)
    assert [len(before[t]) for t in ("media", *EVERYTHING)] == [9 + 16] * (1 + len(EVERYTHING))
    for _ in range(3):
        assert idx.scan().removed == 0
    assert _rows(db) == before
    assert not idx.held
    assert idx.forget_offer() is None and idx.note() is None  # nothing to alarm anyone about, or to forget


def test_forget_them_takes_the_films_that_are_gone_and_never_a_row_from_before(tmp_path: Path) -> None:
    """The lead on #896: the rows from before mustn't wait in a hold for "Forget them" to wipe their places."""
    idx, db, drive, _ = _from_before(tmp_path, films=30)
    before = _rows(db)
    gone = sorted((drive / "Films").rglob("*.mkv"))[:12]
    for f in gone:
        f.unlink()
    assert idx.scan().removed == 0
    offer = idx.forget_offer()
    assert offer and offer[0] == 12, "the 12 that are gone, not the 10 the rule leaves out"
    assert idx.forget(offer[1], offer[0]) == 12
    lost = {r[0] for r in before["media"] if r[1] == 1 and drive / r[2] in gone}
    assert len(lost) == 12
    now = _rows(db)
    assert now["media"] == [r for r in before["media"] if r[0] not in lost]
    assert idx.scan().removed == 0 and idx.forget_offer() is None
    with db.connect() as conn:
        for table in EVERYTHING:
            kept = {i for (i,) in conn.execute(f"SELECT media_id FROM {table}")}  # noqa: S608
            assert kept == {r[0] for r in now["media"]}, table


def test_beside_rows_from_before_a_new_film_is_listed_once_and_a_deleted_one_goes(tmp_path: Path) -> None:
    idx, db, drive, nested = _from_before(tmp_path)
    new = drive / "Static" / "Films" / "Film 00 (2020)" / "New Film (2021).mkv"
    new.write_bytes(b"x" * 300)
    (drive / "lost+found" / "Another (2021).mkv").write_bytes(b"x" * 300)
    before = {r[0] for r in _rows(db)["media"]}
    assert idx.scan().removed == 0
    now = _rows(db)["media"]
    assert before <= {r[0] for r in now}
    assert [(r[1], r[2]) for r in now if r[0] not in before] == [(0, new.relative_to(drive / "Static").as_posix())]
    nested[7].unlink()  # a size no other film has (tests/test_moved_files.py: one that may have moved is kept)
    assert idx.scan().removed == 2  # its row in each folder
    assert not [r for r in _rows(db)["media"] if r[2].endswith(nested[7].name) and "Static" in r[2]]


def test_a_library_folder_inside_the_downloads_folder_is_read_as_before(tmp_path: Path) -> None:
    """Only the downloads folder's own rows know an unfinished download, so nothing on it is left to another root."""
    downloads = tmp_path / "downloads"
    _library(downloads, 2)
    _library(downloads / "Kept", 2)
    db = _db(tmp_path)
    MediaIndexer(db, [downloads, downloads / "Kept"]).scan()
    with db.connect() as conn:
        rows = dict(conn.execute("SELECT root_index, COUNT(*) FROM media GROUP BY root_index").fetchall())
    assert rows == {0: 4, 1: 2}
