"""Day 31, the merge desk's caretaker fix: a file that was never downloaded is never acted on.

Production's first caretaker look (2026-12-04, docs/LIBRARY-CARETAKER.md "Day 31: not downloaded yet") planned to
fetch another copy of five files that were never broken: each was sparse, the full size on disk with almost nothing
written (Kinfall: 20 GB long, 242 MB written), the files of season packs Get & play fetched one episode from, or of
downloads that stopped. Library health's verdict on one (unreadable, truncated) is right about the data; the caretaker
read it as a damaged copy. These tests fail on 016b5557.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import caretaker, health
from tests.test_d31_caretaker import ARRIVAL, CFG, add_file, download, issue, make_state, probes

SIZE = 64 * 1024 * 1024  # over health.NOT_DOWNLOADED_MIN, with 1 KB written


@pytest.fixture(autouse=True)
def ungated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(caretaker.Caretaker, "gated", False, raising=False)


def add_sparse(state: Any, rel: str, *, status: str = "unreadable", issues: list[dict[str, Any]] | None = None,
               ) -> dict[str, Any]:
    """A library file as qBittorrent leaves one it never fetched: its full size, 1 KB written, the rest a hole."""
    path = state.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as out:
        out.write(b"x" * 1024)
        out.truncate(SIZE)
    held = path.stat()
    assert held.st_blocks * 512 < held.st_size // 2, "this filesystem keeps no holes: the test can't run here"
    st = path.stat()
    with state.db.connect() as conn:
        media_id = conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                                "VALUES(0,?,?,?,?,?,?,?)", (rel, path.stem, "video", "video/x-matroska", st.st_size,
                                                            st.st_mtime, time.time())).lastrowid
    result = {"status": status, "issues": issues if issues is not None else [issue("unreadable")],
              "checked_at": time.time(), "version": health.VERSION, "duration": 6000.0, "subtitles": {"languages": []}}
    health.store(state.db, int(media_id), rel, st.st_size, st.st_mtime, result)
    return {"id": int(media_id), "path": path, "rel": rel}


def asked_for(monkeypatch: pytest.MonkeyPatch, state: Any) -> list[str]:
    asked: list[str] = []

    async def replace(self: Any, row: dict[str, Any]) -> int:
        asked.append(str(row["rel_path"]))
        return caretaker._record(state.db, "replace", "queued", row, detail="another copy")

    monkeypatch.setattr(caretaker.Caretaker, "replace", replace)
    monkeypatch.setattr(caretaker, "PAUSE_SECONDS", 0)
    return asked


def test_a_file_never_downloaded_is_never_replaced_but_a_damaged_one_is(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """Production's five: a sparse file with an unreadable verdict gets no "another copy". A written file with the same
    verdict still does. Fail-before: the sparse one was asked for (the pass's one a night)."""
    state = make_state(tmp_path)
    sparse = add_sparse(state, "Kinfall (2018)/Kinfall.2018.2160p.mkv")
    asked = asked_for(monkeypatch, state)
    assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG)) == 0 and asked == []
    assert sparse["path"].is_file()
    add_file(state, "Kilnfire.1995.1080p.mkv", 3000, status="unreadable", issues=[issue("unreadable")])
    assert asyncio.run(caretaker.Caretaker(state).fix_pass(CFG)) == 1 and asked == ["Kilnfire.1995.1080p.mkv"]


def test_a_dedupe_never_keeps_a_copy_never_downloaded_over_a_whole_one(tmp_path: Path,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """The never-downloaded copy ranks "better" (1080p, its check stale "ok"); the whole 720p stays. Fail-before: the
    whole 720p was set aside for a file of holes."""
    state = make_state(tmp_path)
    big = add_sparse(state, "Arrival.2016.1080p.mkv", status="ok", issues=[])
    small = add_file(state, "Arrival (2016) 720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert small["path"].is_file() and big["path"].is_file()
    assert not (state.root / caretaker.HOLD_FOLDER).exists()


def test_a_dedupe_never_keeps_a_copy_qbittorrent_is_still_fetching(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """The "better" copy is in a download qBittorrent hasn't finished: neither kept nor set aside, so the whole copy
    stays until it's done. Fail-before: only the copy set aside was asked about downloads, so the whole 720p went."""
    running = download("Arrival.2016.1080p.mkv", 0.5)
    state = make_state(tmp_path, [running])
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival (2016) 720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0 and small["path"].is_file()
    running["progress"] = 1.0  # finished: now it's a whole copy, and the 720p goes the usual way
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1 and not small["path"].exists()


def test_the_preview_drops_plans_on_files_never_downloaded_at_any_hour(tmp_path: Path) -> None:
    """Production's card showed "get another copy" for five sparse files; the next tick takes them off (and any change
    that would keep one), whatever the hour. A plan on a written file stays."""
    state = make_state(tmp_path)
    sparse = add_sparse(state, "Brannock/Brannock.S01E08.mp4")
    whole = add_file(state, "Larkspur.S01E01.720p.mkv", 3000)
    keeper = add_sparse(state, "Larkspur.S01E01.1080p.mkv", status="ok", issues=[])
    entry = {"what": "replace", "label": "x", "size": SIZE, "detail": "get another copy", "print": [SIZE, 0.0],
             "keeper": None, "keeper_print": None, "shown_at": 0.0, "ready_at": 0.0}
    found = {"started": 0, "swept": True, "until": 0,
             "fixes": [entry | {"key": f"0/{sparse['rel']}"}, entry | {"key": "0/Kilnfire.1995.1080p.mkv"}],
             "copies": [entry | {"key": f"0/{whole['rel']}", "what": "dedupe", "keeper": f"0/{keeper['rel']}"}]}
    state.db.set_setting(caretaker.PREVIEW_KEY, json.dumps(found))
    assert caretaker.drop_not_downloaded(state) == 2
    after = json.loads(state.db.get_setting(caretaker.PREVIEW_KEY))
    assert [e["key"] for e in after["fixes"]] == ["0/Kilnfire.1995.1080p.mkv"] and after["copies"] == []
    assert caretaker.drop_not_downloaded(state) == 0


def test_library_health_says_not_downloaded_yet_and_leaves_it_off_the_list(tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """A bad verdict on a sparse file says "Not downloaded yet" first and is flagged. Its status stays unreadable, so
    Play still goes straight to Get & play. Files to look at leave it out, including a verdict stored before the flag
    (the file on disk decides). A whole file's verdict is never marked. Fail-before: no flag, and it was listed."""
    state = make_state(tmp_path)
    sparse = add_sparse(state, "The.Lake.S01E06.mkv")
    bad = add_file(state, "Kilnfire.1995.1080p.mkv", 3000, status="unreadable", issues=[issue("unreadable")])
    refused = SimpleNamespace(returncode=1, stdout="", stderr="Invalid data found when processing input")
    monkeypatch.setattr(health, "_run", lambda args, timeout: refused)  # ffprobe rejects the data (CI has none)
    checked = health.check(sparse["path"])
    assert checked["status"] == "unreadable" and checked["not_downloaded"] is True
    assert checked["issues"][0]["code"] == "not_downloaded"
    assert checked["issues"][0]["message"] == health.NOT_DOWNLOADED_WORDS
    assert health.check(bad["path"])["status"] == "unreadable"
    assert "not_downloaded" not in health.check(bad["path"])  # 3,000 written bytes: whole, so no flag
    counts, rows, _ = health.summary_rows(state.db, roots=[state.root])
    assert [r["id"] for r in rows] == [bad["id"]]
    assert counts["unreadable"] == 1 and counts["not_downloaded"] == 1
    with state.db.connect() as conn:
        assert health.wont_start(conn, [sparse["id"], bad["id"]]) == {sparse["id"], bad["id"]}
