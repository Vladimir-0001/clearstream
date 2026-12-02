"""Library scans: short write transactions, and a finished download becomes playable right away."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import Database
from app.indexer import MediaIndexer, find_poster
from tests.conftest import FakeQbit


def test_scan_reads_the_disk_without_holding_the_write_lock(
    tmp_path: Path, media_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    (media_root / "Films" / "Another.Film.2001.mkv").write_bytes(b"\x00" * 64)  # several files to visit
    writes_during_scan: list[bool] = []

    def slow_find_poster(path: Path, root: Path) -> str | None:
        # Per-file disk work (stat, poster lookup) is slow on a stalled share. Another writer
        # (a session touch, a progress save) must not be locked out while it happens.
        other = sqlite3.connect(db.path, timeout=0, isolation_level=None)
        try:
            other.execute("INSERT INTO settings(key, value) VALUES('probe', '1') ON CONFLICT(key) DO UPDATE SET value='2'")
            writes_during_scan.append(True)
        except sqlite3.OperationalError:
            writes_during_scan.append(False)
        finally:
            other.close()
        return find_poster(path, root)

    monkeypatch.setattr("app.indexer.find_poster", slow_find_poster)
    stats = MediaIndexer(db, [media_root]).scan()
    assert len(writes_during_scan) >= 2 and all(writes_during_scan)
    assert stats.upserted == stats.scanned > 0


def test_finished_download_triggers_a_library_scan(authed: TestClient, fake_qbit: FakeQbit, media_root: Path) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    state.indexer.scan()
    state.indexer.last_run = time.time() - 60  # the last periodic scan was a while ago
    (media_root / "Zor-kan-zor.1986.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    fake_qbit.torrents["a" * 40] = {
        "hash": "a" * 40, "name": "Zor-kan-zor.1986.mkv", "state": "stalledUP", "progress": 1.0,
        "size": 68, "completion_on": int(time.time()) - 5, "save_path": "/downloads", "added_on": 1,
    }
    assert authed.get("/api/torrents").status_code == 200
    deadline = time.time() + 10
    while time.time() < deadline:
        titles = [m["title"] for m in authed.get("/api/media").json()["items"]]
        if any("Zor" in t for t in titles):
            break
        time.sleep(0.1)
    assert any("Zor" in t for t in titles)
