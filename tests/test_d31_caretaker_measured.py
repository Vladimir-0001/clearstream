"""The caretaker against qBittorrent 5.1.0 as measured (the merge desk's review probes, round 4 and 5; docs/LIBRARY-
CARETAKER.md "Re-review of round 4/5"; the measurement: ~/.local/state/clearstream/caretaker-d31/qbit-5.1.0-move-probe.json,
a throwaway container on the Jetson, never production).

``MeasuredQbit``, measured:
- ``setLocation`` → the download says ``state: "moving"`` with the OLD ``save_path``/``content_path`` until the move ends;
- one disk (the default, production's: the hold folder is ``/downloads/.clearstream-removed``): nothing at the
  destination until the move lands (a ~0.3 s rename);
- another disk (``cross=True``): a growing partial at the destination beside the whole old file; the old one goes last;
- a delete with files during a move: the listing goes at once, the move carries on and its file is LEFT at the
  destination (orphaned), not deleted.
ASSUMED, not measured: a delete without files mid-move behaves the same; a failed move (``fail_one``) leaves the file
whole at its old place. The caretaker never sends a second ``setLocation`` while a download is moving, so the fake
raises on one: an invariant, not a guess at qBittorrent's queue.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from app import caretaker
from tests.test_d31_caretaker import (
    ARRIVAL,
    CFG,
    Qbit,
    add_file,
    download,
    held_files,
    issue,
    make_state,
    media_ids,
    probes,
    ungated,  # noqa: F401 - an autouse fixture: the passes act at once here (round 6)
)


class MeasuredQbit(Qbit):
    def __init__(self, root: Path, torrents: list[dict[str, Any]] | None = None, cross: bool = False) -> None:
        super().__init__(root, torrents)
        self.cross = cross
        self.jobs: dict[str, tuple[dict[str, Any], str]] = {}  # hash -> (download, destination), also after a delete
        self.auto = False  # finish each move at once (a same-disk rename that lands before anyone looks)

    async def set_location(self, hashes: list[str], location: str) -> None:
        if self.asked is not None:
            self.asked.set()
        for t in self.listed:
            if t["hash"] not in hashes:
                continue
            if t["hash"] in self.jobs:
                raise AssertionError(f"a second setLocation while {t['name']} is moving")
            self.moved.append((t["hash"], location))
            t["state"] = "moving"
            self.jobs[t["hash"]] = (t, location)
            if self.cross:
                self._local(location).mkdir(parents=True, exist_ok=True)
                self._local(f"{location.rstrip('/')}/{t['name']}").write_bytes(b"part")
        if self.auto:
            self.finish_all()

    def finish_one(self, info_hash: str) -> None:
        t, location = self.jobs.pop(info_hash)
        target = f"{location.rstrip('/')}/{t['name']}"
        self._local(location).mkdir(parents=True, exist_ok=True)
        dst = self._local(target)
        if dst.exists() and self.cross:
            dst.unlink()  # the partial copy becomes the whole file
        src = self._local(t["content_path"])
        if src.exists():
            src.rename(dst)
        t.update(content_path=target, save_path=location, state="stalledUP")

    def finish_all(self) -> None:
        for info_hash in list(self.jobs):
            self.finish_one(info_hash)

    def finish(self) -> None:  # the test file's Qbit API
        self.finish_all()

    def fail_one(self, info_hash: str) -> None:
        t, location = self.jobs.pop(info_hash)
        if self.cross:
            self._local(f"{location.rstrip('/')}/{t['name']}").unlink(missing_ok=True)
        t["state"] = "stalledUP"

    async def delete(self, hashes: list[str], *, delete_files: bool) -> None:
        self.deleted.append((hashes, delete_files))
        for t in [t for t in self.listed if t["hash"] in hashes]:
            self.listed.remove(t)
            if t["hash"] in self.jobs:
                continue  # measured: the move carries on; its file lands at the destination, not deleted
            if delete_files:
                self._local(t["content_path"]).unlink()


def held(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cross: bool = False) -> tuple[Any, dict[str, Any], int,
                                                                                         dict[str, Any]]:
    """Two Arrival copies on the read-only root; the 720p download set aside through qBittorrent, now held."""
    torrent = download("Arrival.2016.720p.mkv")
    state = make_state(tmp_path, [torrent])
    state.qbit = MeasuredQbit(state.root, state.qbit.listed, cross)
    state.qbit.auto = True
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    assert caretaker._action(state.db, action)["state"] == "held"
    state.qbit.auto = False
    return state, small, action, torrent


def moving(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cross: bool = False) -> tuple[Any, dict[str, Any], int,
                                                                                           dict[str, Any]]:
    """The same, but the set-aside outlives MOVE_WAIT: the row stays moving."""
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 1.0)
    torrent = download("Arrival.2016.720p.mkv")
    state = make_state(tmp_path, [torrent])
    state.qbit = MeasuredQbit(state.root, state.qbit.listed, cross)
    add_file(state, "Arrival.2016.1080p.mkv", 3000)
    small = add_file(state, "Arrival.2016.720p.mkv", 1000)
    probes(monkeypatch, ARRIVAL)
    monkeypatch.setattr(caretaker, "_writable", lambda root: False)
    asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG))
    with state.db.connect() as conn:
        action, now = conn.execute("SELECT id, state FROM caretaker_actions WHERE state != 'skipped'").fetchone()
    assert now == "moving"
    return state, small, action, torrent


def test_the_fake_refuses_a_second_set_location_while_moving(tmp_path: Path) -> None:
    torrent = download("Arrival.2016.720p.mkv")
    state = make_state(tmp_path, [torrent])
    qbit = MeasuredQbit(state.root, state.qbit.listed)
    asyncio.run(qbit.set_location([torrent["hash"]], "/downloads/.clearstream-removed/1"))
    assert torrent["state"] == "moving" and torrent["content_path"].endswith("Arrival.2016.720p.mkv")
    with pytest.raises(AssertionError, match="second setLocation"):
        asyncio.run(qbit.set_location([torrent["hash"]], "/downloads/elsewhere"))


@pytest.mark.parametrize("cross", [False, True])
def test_p5_an_undo_slower_than_its_wait_is_never_purged_mid_move(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                  cross: bool) -> None:
    """Round 3's blocker: settle read qBittorrent's stale "still at the held file" and the purge deleted it."""
    monkeypatch.setattr(caretaker, "UNDO_WAIT", 1.0)
    state, small, action, _ = held(tmp_path, monkeypatch, cross)
    caretaker._update(state.db, action, at=time.time() - 30 * 86400)  # past keep_days: the purge would take it
    with pytest.raises(caretaker.UndoError, match="still moving"):
        asyncio.run(caretaker.undo(state, action))
    assert caretaker._action(state.db, action)["state"] == "restoring"
    for _ in range(3):  # ticks while qBittorrent still moves it back
        asyncio.run(caretaker.settle(state))
        asyncio.run(caretaker.purge(state, 14))
        assert caretaker._action(state.db, action)["state"] == "restoring"
    assert state.qbit.deleted == []
    state.qbit.finish_all()
    asyncio.run(caretaker.settle(state))
    asyncio.run(caretaker.purge(state, 14))
    assert caretaker._action(state.db, action)["state"] == "restored"
    assert small["path"].is_file() and held_files(state) == [] and state.qbit.deleted == []


def test_a_person_removing_the_download_mid_undo_still_ends_restored(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """Measured: a delete with files mid-move leaves the file at the destination, here the library place."""
    monkeypatch.setattr(caretaker, "UNDO_WAIT", 1.0)
    state, small, action, torrent = held(tmp_path, monkeypatch)
    caretaker._update(state.db, action, at=time.time() - 30 * 86400)
    with pytest.raises(caretaker.UndoError, match="still moving"):
        asyncio.run(caretaker.undo(state, action))
    asyncio.run(state.qbit.delete([torrent["hash"]], delete_files=True))
    asyncio.run(caretaker.settle(state))
    asyncio.run(caretaker.purge(state, 14))
    state.qbit.finish_all()
    for _ in range(2):
        asyncio.run(caretaker.settle(state))
        asyncio.run(caretaker.purge(state, 14))
    assert caretaker._action(state.db, action)["state"] == "restored"
    assert small["path"].is_file() and held_files(state) == []
    assert state.qbit.deleted == [([torrent["hash"]], True)]  # the person's delete only, none of the caretaker's


def test_a_person_removing_the_download_mid_set_aside_leaves_a_lost_row(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    state, small, action, torrent = moving(tmp_path, monkeypatch)
    asyncio.run(state.qbit.delete([torrent["hash"]], delete_files=False))
    asyncio.run(caretaker.settle(state))
    state.qbit.finish_all()
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "lost"
    assert len(held_files(state)) == 1 and not small["path"].exists()  # it landed in the hold folder, unlisted


def test_s3_a_lost_set_aside_leaves_no_library_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, small, _, torrent = moving(tmp_path, monkeypatch)
    asyncio.run(state.qbit.delete([torrent["hash"]], delete_files=False))
    asyncio.run(caretaker.settle(state))
    state.qbit.finish_all()
    asyncio.run(caretaker.settle(state))
    assert small["id"] not in media_ids(state)


@pytest.mark.parametrize("cross", [False, True])
def test_p2_a_slow_set_aside_stays_moving_then_held(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    cross: bool) -> None:
    """Round 3's S1: settle read the library path qBittorrent still reports and marked a running move failed."""
    state, small, action, torrent = moving(tmp_path, monkeypatch, cross)
    for _ in range(3):
        asyncio.run(caretaker.settle(state))
        asyncio.run(caretaker.purge(state, 0, time.time() + 86400))
        assert caretaker._action(state.db, action)["state"] == "moving"
    state.qbit.finish_all()
    asyncio.run(caretaker.settle(state))
    card = caretaker.lately(state.db)[0][0]
    assert card["state"] == "held" and card["undo"] and small["id"] not in media_ids(state)
    assert asyncio.run(caretaker.purge(state, 0, time.time() + 86400)) == 1
    assert held_files(state) == [] and state.qbit.deleted == [([torrent["hash"]], True)]


def test_p2_a_set_aside_that_fails_is_failed_and_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, small, action, torrent = moving(tmp_path, monkeypatch, cross=True)
    state.qbit.fail_one(torrent["hash"])
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "failed"
    assert small["path"].is_file() and small["id"] in media_ids(state)


@pytest.mark.parametrize("cross", [False, True])
def test_p2b_a_remux_whose_move_outlives_its_wait_ends_failed_with_the_film_in_place(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cross: bool) -> None:
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 1.0)
    torrent = download("Arrival.2016.1080p.mkv")
    state = make_state(tmp_path, [torrent])
    state.qbit = MeasuredQbit(state.root, state.qbit.listed, cross)
    row = add_file(state, "Arrival.2016.1080p.mkv", 3000, status="warning", issues=[issue("decode_errors", "warning")])
    monkeypatch.setattr(caretaker, "_remux", lambda src, dst: dst.write_bytes(src.read_bytes()))
    monkeypatch.setattr(caretaker.health, "check", lambda p, k: {"status": "ok", "issues": [], "duration": 6000.0})
    monkeypatch.setattr(caretaker, "better_or_same", lambda a, b: True)
    with pytest.raises(TimeoutError):
        asyncio.run(caretaker.Caretaker(state).remux(caretaker._current(state.db)[0], row["path"],
                                                     list(state.qbit.listed)))
    with state.db.connect() as conn:
        action = conn.execute("SELECT id FROM caretaker_actions").fetchone()[0]
    for _ in range(6):
        asyncio.run(caretaker.settle(state))
        asyncio.run(caretaker.purge(state, 0, time.time() + 86400))
        state.qbit.finish_all()
    assert caretaker._action(state.db, action)["state"] == "failed"
    assert row["path"].read_bytes() == b"x" * 3000 and held_files(state) == [] and state.qbit.deleted == []
