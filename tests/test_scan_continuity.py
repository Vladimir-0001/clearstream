"""Play can publish a single file while a slower library walk is already past its folder."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.indexer import MediaIndexer
from tests.test_d31_library_root_guard import _counts, _db, _library, _places


@pytest.mark.parametrize("refresh", [False, True], ids=["first-open", "reappeared"])
def test_open_after_listing_keeps_the_same_id_and_everyones_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refresh: bool,
) -> None:
    root = tmp_path / "downloads"
    _library(root, 8)  # enough other files to allow an ordinary single-file removal
    path = root / "Opening.mkv"
    if refresh:
        path.write_bytes(b"old")
    db = _db(tmp_path)
    index = MediaIndexer(db, [root])
    # An unchanged wall clock must not make a refresh look like the older row.
    monkeypatch.setattr("app.indexer.time.time", lambda: 1_800_000_000.0)
    index.scan()
    path.unlink(missing_ok=True)
    walk = index._walk
    opened = []

    def after_listing(directory: Path) -> tuple[list[Path], list[str]]:
        listing = walk(directory)
        assert path not in listing[0]
        path.write_bytes(b"new opening")
        assert index.index_file(0, path)
        _places(db)
        with db.connect() as conn:
            opened.append(conn.execute("SELECT id FROM media WHERE rel_path=?", (path.name,)).fetchone()[0])
        return listing

    with monkeypatch.context() as patch:
        patch.setattr(index, "_walk", after_listing)
        result = index.scan()
    assert result.removed == 0
    assert _counts(db) == {"media": 9, "user_playback": 9, "user_tracks": 9, "media_health": 9}
    with db.connect() as conn:
        row = conn.execute("SELECT id, size FROM media WHERE rel_path=?", (path.name,)).fetchone()
        assert tuple(row) == (opened[0], len(b"new opening"))
    assert index._recent_removed(0) == 0
    assert index.scan().upserted == 0
    path.unlink()
    assert index.scan().removed == 1
    assert index._recent_removed(0) == 1


@pytest.mark.parametrize("known", [False, True], ids=["first-open", "new-size"])
def test_open_after_stat_keeps_fresher_metadata(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, known: bool) -> None:
    root = tmp_path / "downloads"
    path = _library(root, 1)[0]
    db = _db(tmp_path)
    index = MediaIndexer(db, [root])
    if known:
        index.scan()
    path.write_bytes(b"opening")
    save_held = index._save_held

    def before_commit() -> None:
        save_held()
        path.write_bytes(b"a longer opening")
        assert index.index_file(0, path)

    monkeypatch.setattr(index, "_save_held", before_commit)
    result = index.scan()
    with db.connect() as conn:
        assert conn.execute("SELECT size FROM media").fetchone()[0] == len(b"a longer opening")
    assert result.upserted == 0


def test_a_rolled_back_removal_does_not_spend_the_daily_allowance(tmp_path: Path) -> None:
    root = tmp_path / "downloads"
    files = _library(root, 8)
    db = _db(tmp_path)
    index = MediaIndexer(db, [root])
    index.scan()
    files[0].unlink()
    with db.connect() as conn:
        conn.execute("CREATE TRIGGER interrupted BEFORE DELETE ON media BEGIN SELECT RAISE(ABORT, 'interrupted'); END")
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        index.scan()
    assert _counts(db)["media"] == 8
    assert index._recent_removed(0) == 0
    with db.connect() as conn:
        conn.execute("DROP TRIGGER interrupted")
    assert index.scan().removed == 1
    assert index._recent_removed(0) == 1
