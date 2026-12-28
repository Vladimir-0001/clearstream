"""Bug #89, a press that waited 30 min on a full drive (docs/OPENING-ENGINE.md "A full drive ends the press").

A copy whose writes fail for want of space used to sit in libtorrent's upload mode (qBittorrent: "error") while Play
waited Gate's full 30 minutes with nothing said. Now:
- the engine records the failed write (``file_error_alert``) and, once it has held DISK_ERROR_HOLD, reads ``error``
  with ``error_reason`` "disk_full" (no space, over quota) or "broken" (any other write error);
- it heals by itself: once the drive has room the tick lifts upload mode and the error clears; what is on disk stays;
- the app reads a full drive (the engine's reason, or a qBittorrent error while the disk guard reads the drive low or
  stopped that copy) as "The drive is full": Play ends with those words instead of trying another copy, and a viewer
  plays on to the edge, then the player says so (``stopped: "disk_full"``).

The engine half uses a fake libtorrent handle, so the moments are exact; the real alert, upload mode and heal on a full
tmpfs are measured by hand (the doc's probe)."""

from __future__ import annotations

import logging
import shutil
import threading
import time
from types import SimpleNamespace
from typing import Any

import anyio
import anyio.lowlevel
import pytest

from app import diskguard
from tests.engine_swarm import needs_libtorrent
from tests.playnow_qbit import TimedQbit
from tests.test_d31_headless import GB, GuardQbit, _free, _guard_state
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture

KEY = "cd" * 20
OWN = "ef" * 20  # a copy whose error is its own
ENOSPC, EDQUOT, EIO, ENOMEM = 28, 122, 5, 12
AVAILABILITY = "/api/entertainment/availability/movie/tt1375666"


class Handle:
    """libtorrent's handle, as far as ``info``, ``_disk_error`` and ``_heal_disk`` use it."""

    def __init__(self) -> None:
        import libtorrent as lt

        self.lt = lt
        self.upload_mode, self.error = False, 0
        self.cleared = self.unset = 0

    def info_hash(self) -> str:
        return KEY

    def status(self, flags: Any = None) -> Any:
        lt = self.lt
        return SimpleNamespace(
            has_metadata=False, flags=lt.torrent_flags.upload_mode if self.upload_mode else 0, total_wanted=1000,
            total_wanted_done=400, total_payload_download=400, download_rate=0, upload_rate=0,
            errc=SimpleNamespace(value=lambda: self.error), state=lt.torrent_status.states.downloading, num_peers=3,
            num_seeds=1, name="x", total=1000, save_path="/downloads")

    def clear_error(self) -> None:
        self.cleared += 1
        self.error = 0

    def unset_flags(self, flags: Any) -> None:
        assert flags == self.lt.torrent_flags.upload_mode
        self.unset += 1
        self.upload_mode = False


def _engine(handle: Handle, room: dict[str, bool]) -> tuple[Any, Any]:
    from opening_engine.engine import Entry

    entry = Entry(handle=handle, category="clearstream", added_on=0, play=True)
    engine = SimpleNamespace(lock=threading.Lock(), entries={KEY: entry}, kill=SimpleNamespace(up=True),
                             _room=lambda path, left: room["free"], _intended_file_prios=lambda e, h: [],
                             _intended_wanted_size=lambda ti, prios: 0)
    return engine, entry


def _alert(handle: Any, code: int) -> Any:
    """A file_error_alert as ``_disk_error`` reads it; its ``filename`` must never reach a log line."""
    return SimpleNamespace(handle=handle, error=SimpleNamespace(value=lambda: code, message=lambda: "No space left"),
                           filename=lambda: "/downloads/Secret.Title.2024/secret.mkv")


def _info(engine: Any, entry: Any) -> dict[str, Any]:
    from opening_engine.engine import Engine

    return Engine.info(engine, KEY, entry)


def _held(entry: Any) -> None:
    """The failed write has stopped the copy for DISK_ERROR_HOLD (its clock, moved instead of slept)."""
    from opening_engine.engine import DISK_ERROR_HOLD

    entry.disk_error_since -= DISK_ERROR_HOLD


@needs_libtorrent
def test_a_full_drive_reads_error_with_its_reason_only_once_it_holds(caplog: pytest.LogCaptureFixture) -> None:
    from opening_engine.engine import Engine

    handle, room = Handle(), {"free": False}
    engine, entry = _engine(handle, room)
    caplog.set_level(logging.INFO, "opening_engine")
    assert _info(engine, entry)["state"] == "stalledDL" and "error_reason" not in _info(engine, entry)
    handle.upload_mode = True  # libtorrent's handle_disk_error: ENOSPC puts the copy in upload mode
    assert Engine._disk_error(engine, _alert(handle, ENOSPC)) is True
    assert entry.disk_error == "disk_full"
    info = _info(engine, entry)
    assert info["state"] != "error" and "error_reason" not in info, "one failed write ends no press at once"
    _held(entry)
    info = _info(engine, entry)
    assert info["state"] == "error" and info["error_reason"] == "disk_full"
    since = entry.disk_error_since
    assert Engine._disk_error(engine, _alert(handle, ENOSPC)) is True  # the next block's write fails too
    assert entry.disk_error_since == since and entry.disk_error_at > since, "the same episode: the hold isn't reset"
    (line,) = [r for r in caplog.records]
    assert line.levelname == "WARNING" and line.getMessage().startswith(
        f"copy {KEY[:8]}: the drive is full; downloading stops until there is room")
    assert "Secret" not in line.getMessage() and "/downloads" not in line.getMessage(), "no path, no title"
    room["free"] = True  # space freed: not an error any more, so a press now waits for the heal instead of ending
    assert _info(engine, entry)["state"] != "error"


@needs_libtorrent
def test_over_quota_is_a_full_drive_and_any_other_write_error_is_this_copy_broken() -> None:
    from opening_engine.engine import Engine

    handle, room = Handle(), {"free": False}
    engine, entry = _engine(handle, room)
    handle.error = EDQUOT  # libtorrent errors the copy (EDQUOT isn't one of its upload-mode errors)
    assert Engine._disk_error(engine, _alert(handle, EDQUOT)) and entry.disk_error == "disk_full"
    _held(entry)
    assert _info(engine, entry)["error_reason"] == "disk_full"
    handle2, _ = Handle(), None
    engine2, entry2 = _engine(handle2, {"free": True})
    handle2.error = EIO
    assert Engine._disk_error(engine2, _alert(handle2, EIO)) and entry2.disk_error == "broken"
    _held(entry2)
    info = _info(engine2, entry2)
    assert info["state"] == "error" and info["error_reason"] == "broken", "room on the drive doesn't mend a bad copy"


@needs_libtorrent
def test_out_of_memory_and_a_stale_handle_are_not_the_copys_disk_error() -> None:
    from opening_engine.engine import Engine

    handle = Handle()
    engine, entry = _engine(handle, {"free": False})
    assert Engine._disk_error(engine, _alert(handle, ENOMEM)) is False  # libtorrent only drops that peer
    assert Engine._disk_error(engine, _alert(Handle(), ENOSPC)) is False  # a swapped-out handle's late alert
    engine.entries.clear()
    assert Engine._disk_error(engine, _alert(handle, ENOSPC)) is False  # removed meanwhile
    assert entry.disk_error == ""


@needs_libtorrent
def test_an_error_libtorrent_raised_itself_reads_broken_at_once() -> None:
    """Not a failed write the engine saw (no alert): libtorrent's own error, said as before, with its reason."""
    handle = Handle()
    engine, entry = _engine(handle, {"free": True})
    handle.error = EIO
    info = _info(engine, entry)
    assert info["state"] == "error" and info["error_reason"] == "broken"


@needs_libtorrent
def test_the_tick_heals_a_full_drive_once_there_is_room(caplog: pytest.LogCaptureFixture,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    from opening_engine.engine import DISK_HEAL_AFTER, Engine

    monkeypatch.delenv("CLEARSTREAM_ENGINE_DISK_HEAL", raising=False)
    handle, room = Handle(), {"free": False}
    engine, entry = _engine(handle, room)
    handle.upload_mode = True
    Engine._disk_error(engine, _alert(handle, ENOSPC))
    caplog.set_level(logging.INFO, "opening_engine")
    caplog.clear()  # only the heal's line below, not the stop's warning
    now = time.monotonic()
    Engine._heal_disk(engine, KEY, entry, now + DISK_HEAL_AFTER)
    assert handle.upload_mode and entry.disk_error == "disk_full", "still full: stays stopped"
    room["free"] = True
    Engine._heal_disk(engine, KEY, entry, now)
    assert handle.upload_mode, "a write failed just now: not before DISK_HEAL_AFTER"
    monkeypatch.setenv("CLEARSTREAM_ENGINE_DISK_HEAL", "0")
    Engine._heal_disk(engine, KEY, entry, now + DISK_HEAL_AFTER)
    assert handle.upload_mode, "the off switch leaves it stopped"
    monkeypatch.delenv("CLEARSTREAM_ENGINE_DISK_HEAL")
    Engine._heal_disk(engine, KEY, entry, now + DISK_HEAL_AFTER)
    assert not handle.upload_mode and handle.unset == 1 and handle.cleared == 0 and entry.disk_error == ""
    (line,) = [r.getMessage() for r in caplog.records]
    assert line.startswith(f"copy {KEY[:8]}: room on the drive again after ") and line.endswith("downloading resumes")
    assert _info(engine, entry)["state"] == "stalledDL" and "error_reason" not in _info(engine, entry)


@needs_libtorrent
def test_the_heal_clears_an_over_quota_error_and_never_a_broken_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    from opening_engine.engine import DISK_HEAL_AFTER, Engine

    monkeypatch.delenv("CLEARSTREAM_ENGINE_DISK_HEAL", raising=False)
    handle = Handle()
    engine, entry = _engine(handle, {"free": True})
    handle.error = EDQUOT
    Engine._disk_error(engine, _alert(handle, EDQUOT))
    Engine._heal_disk(engine, KEY, entry, time.monotonic() + DISK_HEAL_AFTER)
    assert handle.error == 0 and handle.cleared == 1 and entry.disk_error == ""
    broken = Handle()
    engine, entry = _engine(broken, {"free": True})
    broken.error = EIO
    Engine._disk_error(engine, _alert(broken, EIO))
    Engine._heal_disk(engine, KEY, entry, time.monotonic() + DISK_HEAL_AFTER)
    assert broken.error == EIO and broken.cleared == 0 and entry.disk_error == "broken"


@needs_libtorrent
def test_a_copy_that_recovered_otherwise_is_just_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    from opening_engine.engine import Engine

    handle = Handle()
    engine, entry = _engine(handle, {"free": False})
    Engine._disk_error(engine, _alert(handle, ENOSPC))  # the alert came, but the copy never stopped (or was resumed)
    Engine._heal_disk(engine, KEY, entry, time.monotonic())
    assert entry.disk_error == "" and handle.unset == 0


@needs_libtorrent
def test_room_means_what_is_left_or_disk_room_whichever_is_less(monkeypatch: pytest.MonkeyPatch) -> None:

    from opening_engine.engine import DISK_ROOM, Engine

    free = {"n": 0}

    def usage(path: str) -> Any:
        if path == "/gone":
            raise FileNotFoundError(path)
        return SimpleNamespace(free=free["n"])

    monkeypatch.setattr(shutil, "disk_usage", usage)
    free["n"] = 9
    assert not Engine._room("/d", 10) and Engine._room("/d", 9)
    free["n"] = DISK_ROOM - 1
    assert not Engine._room("/d", 50 * DISK_ROOM)
    free["n"] = DISK_ROOM
    assert Engine._room("/d", 50 * DISK_ROOM)
    assert not Engine._room("/gone", 1), "can't tell: still full"


def test_the_app_reads_a_full_drive_from_the_engine_or_from_the_disk_guard() -> None:
    state = SimpleNamespace(db=None)
    guard = diskguard.service(state)
    assert diskguard.drive_full(state, {"hash": KEY, "state": "error", "error_reason": "disk_full"})
    assert not diskguard.drive_full(state, {"hash": KEY, "state": "error", "error_reason": "broken"})
    guard.low = True  # the engine's own reason wins over the guard's reading
    assert not diskguard.drive_full(state, {"hash": KEY, "state": "error", "error_reason": "broken"})
    assert diskguard.drive_full(state, {"hash": KEY.upper(), "state": "error"})  # qBittorrent: error, drive low
    assert KEY in guard.full, "#1064 r1: the copy Play read stopped is the guard's to start again"
    assert not diskguard.drive_full(state, {"hash": OWN, "state": "stalledDL"})
    assert not diskguard.drive_full(state, {"hash": OWN, "state": "missingFiles"}), "missing files: this copy's"
    guard.low = False
    assert not diskguard.drive_full(state, {"hash": OWN, "state": "error"}), "an error of its own"
    assert OWN not in guard.full
    guard.full.add(OWN)  # the guard saw the full drive stop it (resumed with the rest once there is room)
    assert diskguard.drive_full(state, {"hash": OWN.upper(), "state": "error"})


def test_a_qbittorrent_error_on_a_full_drive_is_read_now_not_at_the_guards_next_look(tmp_path, monkeypatch) -> None:
    """The guard looks once a minute; a press on a copy that just stopped in "error" reads the drive itself (once per
    FULL_NOW_SECONDS), so it ends within seconds, not after up to CHECK_SECONDS."""
    free = {"n": 10, "calls": 0}

    def usage(path):
        free["calls"] += 1
        return shutil._ntuple_diskusage(100, 100 - free["n"], free["n"])

    monkeypatch.setattr(shutil, "disk_usage", usage)
    state = SimpleNamespace(db=None, settings=SimpleNamespace(downloads_dir=str(tmp_path), min_free_bytes=50))
    guard = diskguard.service(state)
    assert not guard.low and not guard.full, "the guard hasn't looked yet"
    assert diskguard.drive_full(state, {"hash": KEY, "state": "error"}), "under the floor now"
    assert not diskguard.drive_full(state, {"hash": KEY, "state": "stalledDL"}), "only a stopped copy"
    free["n"] = 90
    assert diskguard.drive_full(state, {"hash": KEY, "state": "error"}), "one reading per FULL_NOW_SECONDS"
    assert free["calls"] == 1
    guard.now_at = float("-inf")  # FULL_NOW_SECONDS later
    assert not guard.full_now() and free["calls"] == 2, "room now"
    assert diskguard.drive_full(state, {"hash": KEY, "state": "error"}), "read under the floor since the last look"
    guard.now_low_at = None  # the guard's look took that reading (the tests below run the look itself)
    assert KEY in guard.full, "#1064 r1: read stopped by the full drive, so the guard starts it again"
    assert not diskguard.drive_full(state, {"hash": OWN, "state": "error"}), "room, no low reading: its own error"


OTHER = "ab" * 20


@pytest.mark.anyio
async def test_a_drive_that_fills_and_frees_between_two_looks_resumes_the_copy_it_stopped(
        anyio_backend: str, tmp_path, monkeypatch) -> None:
    """Failed before (#399's narrow case): the drive filled, a press read it full (full_now), then room came back
    before the guard's next look. That look read room only, so the copy stayed stopped in "error" and the next press
    read it as broken and moved to another copy. Now the press's reading is the guard's low reading."""
    qbit = GuardQbit([{"hash": KEY, "state": "downloading", "progress": 0.4}])
    state = _guard_state(tmp_path, qbit)
    free = [50 * GB]
    _free(monkeypatch, free)
    guard = diskguard.service(state)
    assert await guard.check() == "ok"
    free[0] = GB  # the drive fills between two looks: qBittorrent stops the copy
    qbit.list[0]["state"] = "error"
    assert diskguard.drive_full(state, qbit.list[0]), "the press reads the drive now"
    free[0] = 50 * GB  # and frees again before the guard looks
    guard.now_at = float("-inf")
    assert not guard.full_now()
    assert diskguard.drive_full(state, qbit.list[0]), "Play keeps the same copy: still the full drive's"
    assert await guard.check() == "ok"
    assert qbit.resumed == [[KEY]], "resumed at the next look"
    assert not guard.low and not guard.full and guard.now_low_at is None
    qbit.list[0]["state"] = "downloading"
    assert await guard.check() == "ok" and qbit.resumed == [[KEY]], "once"
    qbit.list[0]["state"] = "error"  # a later error with room all along: its own
    assert not diskguard.drive_full(state, qbit.list[0])
    assert await guard.check() == "ok" and qbit.resumed == [[KEY]]


@pytest.mark.anyio
async def test_a_copy_paused_by_a_person_in_that_window_stays_paused(anyio_backend: str, tmp_path, monkeypatch,
                                                                    caplog) -> None:
    """The low reading counts, nothing more: a copy a person (or the caretaker) paused is never the guard's to
    resume, whether the full drive stopped it first or not, and a low reading with no stopped copy changes nothing."""
    qbit = GuardQbit([{"hash": KEY, "state": "downloading", "progress": 0.4},
                      {"hash": OTHER, "state": "stalledDL", "progress": 0.2}])
    state = _guard_state(tmp_path, qbit)
    free = [50 * GB]
    _free(monkeypatch, free)
    guard = diskguard.service(state)
    assert await guard.check() == "ok"
    free[0] = GB
    qbit.list[0]["state"] = "error"
    assert diskguard.drive_full(state, qbit.list[0])
    qbit.list[0]["state"] = "stoppedDL"  # then a person paused it
    qbit.list[1]["state"] = "stoppedDL"  # and the other one, never stopped by the drive
    free[0] = 50 * GB
    with caplog.at_level(logging.INFO, logger=diskguard.log.name):
        assert await guard.check() == "ok"
    assert qbit.resumed == [] and qbit.forced == [], "stays paused"
    assert not guard.low and not guard.full and guard.now_low_at is None
    assert "resumed" not in caplog.text, "no stopped copy: the reading changed nothing"


async def _stopped_by_a_full_drive(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]],
                                   played: set[str]) -> tuple[Any, Any, list[int]]:
    """Both copies fetching, then the drive fills and qBittorrent stops them: the guard's ``full``."""
    qbit = GuardQbit(rows)
    free = [50 * GB]
    _free(monkeypatch, free)
    guard = diskguard.service(_guard_state(tmp_path, qbit))
    monkeypatch.setattr(guard, "_playing", lambda: set(played))
    assert await guard.check() == "ok"
    free[0] = GB
    for row in qbit.list:
        row["state"] = "error"
    assert await guard.check() == "low"
    assert guard.full == {KEY, OTHER}
    return guard, qbit, free


@pytest.mark.anyio
async def test_a_played_copy_the_full_drive_stopped_starts_again_once_the_floor_is_free(
        anyio_backend: str, tmp_path, monkeypatch, caplog) -> None:
    """#150 C (failed before: ``heal`` didn't exist): drill C's viewer stood still with room enough, because a copy
    the full drive stopped waited for the floor + RESUME_MARGIN and the next minute's look. A played one now starts
    again at the floor, within WAKE_SECONDS; one nobody plays still waits for the margin, as before."""
    guard, qbit, free = await _stopped_by_a_full_drive(
        tmp_path, monkeypatch, [{"hash": KEY, "state": "downloading", "progress": 0.3},
                                {"hash": OTHER, "state": "stalledDL", "progress": 0.2}], {KEY})
    assert await guard.heal() == [] and qbit.resumed == [], "still under the floor: nothing yet"
    free[0] = 6 * GB  # over the 5 GB floor, under floor + margin
    with caplog.at_level(logging.INFO, logger=diskguard.log.name):
        assert await guard.heal() == [KEY]
    assert qbit.resumed == [[KEY]] and qbit.forced == [], "the played copy only"
    assert guard.full == {OTHER} and guard.stopped_full == 1 and guard.low
    assert "room again, started again" in caplog.text
    assert await guard.heal() == [] and qbit.resumed == [[KEY]], "once"
    assert await guard.check() == "low" and qbit.resumed == [[KEY]], "the other waits for the margin"
    free[0] = 8 * GB
    assert await guard.check() == "ok" and qbit.resumed == [[KEY], [OTHER]]


@pytest.mark.anyio
async def test_a_forced_played_copy_is_forced_again_and_a_released_one_stays(anyio_backend: str, tmp_path,
                                                                             monkeypatch) -> None:
    """A force-started Play copy goes back to the front of the queue (S5); one a person paused after the drive
    stopped it (``released``) is theirs, played or not; qBittorrent away keeps it for the next try."""
    guard, qbit, free = await _stopped_by_a_full_drive(
        tmp_path, monkeypatch, [{"hash": KEY, "state": "forcedDL", "progress": 0.3, "force_start": True},
                                {"hash": OTHER, "state": "downloading", "progress": 0.2}], {KEY, OTHER})
    assert guard.forced == {KEY}
    guard.released(OTHER)
    free[0] = 6 * GB
    real_resume = qbit.resume

    async def away(hashes: list[str]) -> None:
        raise RuntimeError("qBittorrent away")
    qbit.resume = away
    assert await guard.heal() == [] and guard.full == {KEY}, "kept for WAKE_SECONDS later"
    qbit.resume = real_resume
    assert await guard.heal() == [KEY]
    assert qbit.resumed == [[KEY]] and qbit.forced == [[KEY]]
    assert not guard.full and not guard.forced


@pytest.mark.anyio
async def test_a_copy_paused_while_heal_reads_the_free_space_stays_paused(anyio_backend: str, tmp_path,
                                                                          monkeypatch) -> None:
    """#1064 r1 (the desk; failed before: ``heal`` chose its copies before it awaited the free space, so a pause a
    person sent during that wait was undone by the resume right after it)."""
    guard, qbit, free = await _stopped_by_a_full_drive(
        tmp_path, monkeypatch, [{"hash": KEY, "state": "downloading", "progress": 0.3},
                                {"hash": OTHER, "state": "downloading", "progress": 0.2}], {KEY})
    real_free = guard._free

    async def paused_meanwhile(floor: int, new_errors: bool) -> int | None:
        guard.released(KEY)  # the person's pause lands while heal waits for the reading
        free[0] = 6 * GB
        return await real_free(floor, new_errors)

    monkeypatch.setattr(guard, "_free", paused_meanwhile)
    assert await guard.heal() == []
    assert qbit.resumed == [] and qbit.forced == [], "stays paused"
    assert guard.full == {OTHER}


@pytest.mark.anyio
async def test_a_pause_sent_while_the_resume_is_on_its_way_goes_out_after_it(anyio_backend: str, tmp_path,
                                                                             monkeypatch) -> None:
    """#1064 r1 (the desk; failed before: no ``pausing``, the pause endpoint and the resume ran side by side, so the
    resume could land after the person's pause). Now the pause waits its turn and is the last word."""
    guard, qbit, free = await _stopped_by_a_full_drive(
        tmp_path, monkeypatch, [{"hash": KEY, "state": "downloading", "progress": 0.3},
                                {"hash": OTHER, "state": "downloading", "progress": 0.2}], {KEY})
    free[0] = 6 * GB
    order: list[str] = []
    on_its_way, go = anyio.Event(), anyio.Event()
    real_resume = qbit.resume

    async def slow_resume(hashes: list[str]) -> None:
        on_its_way.set()
        await go.wait()
        order.append("resume")
        await real_resume(hashes)

    qbit.resume = slow_resume

    async def persons_pause() -> None:
        async with guard.pausing(KEY):
            order.append("pause")
            await qbit.pause([KEY])

    async with anyio.create_task_group() as tg:
        tg.start_soon(guard.heal)
        await on_its_way.wait()
        tg.start_soon(persons_pause)
        for _ in range(5):
            await anyio.lowlevel.checkpoint()
        assert order == [], "the pause waits for the resume on its way"
        go.set()
    assert order == ["resume", "pause"], "the person's pause is the last word"
    assert KEY not in guard.full and KEY not in guard.paused and KEY not in guard.forced


@pytest.mark.anyio
async def test_a_resume_that_waits_for_a_pause_leaves_the_copy_to_the_person(anyio_backend: str, tmp_path,
                                                                             monkeypatch) -> None:
    """#1064 r1 (the desk): the other order. A pause already going out holds the turn; the resume behind it looks
    again, finds the copy the person's, and resumes nothing."""
    guard, qbit, free = await _stopped_by_a_full_drive(
        tmp_path, monkeypatch, [{"hash": KEY, "state": "downloading", "progress": 0.3},
                                {"hash": OTHER, "state": "downloading", "progress": 0.2}], {KEY})
    real_free = guard._free
    held, measured, release = anyio.Event(), anyio.Event(), anyio.Event()

    async def measure(floor: int, new_errors: bool) -> int | None:
        got = await real_free(floor, new_errors)
        measured.set()
        return got

    monkeypatch.setattr(guard, "_free", measure)
    free[0] = 6 * GB
    healed: list[list[str]] = []

    async def heal() -> None:
        healed.append(await guard.heal())

    async def persons_pause() -> None:
        async with guard.pausing(KEY):
            held.set()
            await release.wait()
            await qbit.pause([KEY])

    async with anyio.create_task_group() as tg:
        tg.start_soon(persons_pause)
        await held.wait()
        tg.start_soon(heal)
        await measured.wait()
        for _ in range(5):
            await anyio.lowlevel.checkpoint()
        assert healed == [], "the resume waits for the pause"
        release.set()
    assert healed == [[]] and qbit.resumed == [], "the person's now"
    assert guard.full == {OTHER}


@pytest.mark.anyio
async def test_a_new_play_copy_the_full_drive_stops_between_looks_starts_again(anyio_backend: str, tmp_path,
                                                                               monkeypatch) -> None:
    """#1064 r1 (the desk; failed before: a copy that started and hit the full drive between two looks was never
    in ``fetching_seen``, so Play said "drive full" but the guard never started it again once there was room)."""
    qbit = GuardQbit([{"hash": OTHER, "state": "uploading", "progress": 1.0}])
    state = _guard_state(tmp_path, qbit)
    free = [50 * GB]
    _free(monkeypatch, free)
    guard = diskguard.service(state)
    monkeypatch.setattr(guard, "_playing", lambda: {KEY})
    assert await guard.check() == "ok"
    free[0] = GB  # a new Play copy starts and the drive fills before the next look
    qbit.list.append({"hash": KEY, "state": "error", "progress": 0.1})
    assert diskguard.drive_full(state, qbit.list[1]), "Play reads the full drive"
    assert KEY in guard.full
    assert await guard.check() == "low"
    free[0] = 6 * GB  # room again (the floor, under floor + margin): the played copy starts within WAKE_SECONDS
    assert await guard.heal() == [KEY] and qbit.resumed == [[KEY]]


@pytest.mark.anyio
async def test_a_new_copy_stopped_and_room_back_before_the_next_look_starts_again(anyio_backend: str, tmp_path,
                                                                                   monkeypatch) -> None:
    """#1064 r1 (the desk): the same new copy, with the drive filling and freeing between two looks: the look reads
    the press's low reading and starts it again."""
    qbit = GuardQbit([])
    state = _guard_state(tmp_path, qbit)
    free = [50 * GB]
    _free(monkeypatch, free)
    guard = diskguard.service(state)
    assert await guard.check() == "ok"
    free[0] = GB
    qbit.list.append({"hash": KEY, "state": "error", "progress": 0.1})
    assert diskguard.drive_full(state, qbit.list[0])
    free[0] = 50 * GB
    assert await guard.check() == "ok"
    assert qbit.resumed == [[KEY]] and not guard.full
    qbit.list[0]["state"] = "downloading"
    assert await guard.check() == "ok" and qbit.resumed == [[KEY]], "once"


@pytest.mark.anyio
async def test_the_loop_looks_every_wake_seconds_only_while_a_played_copy_is_stopped(
        anyio_backend: str, tmp_path, monkeypatch) -> None:
    """run_forever's pace: WAKE_SECONDS while a played copy waits for room, CHECK_SECONDS otherwise."""
    guard, qbit, free = await _stopped_by_a_full_drive(
        tmp_path, monkeypatch, [{"hash": KEY, "state": "downloading", "progress": 0.3},
                                {"hash": OTHER, "state": "downloading", "progress": 0.2}], {KEY})
    assert guard._stopped_played() == {KEY}
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 1:
            free[0] = 6 * GB  # room comes back while the loop waits
        if len(sleeps) >= 3:
            raise EOFError

    monkeypatch.setattr(diskguard.asyncio, "sleep", sleep)
    with pytest.raises(EOFError):
        await guard.run_forever()
    assert sleeps == [diskguard.WAKE_SECONDS, diskguard.CHECK_SECONDS, diskguard.CHECK_SECONDS]
    assert qbit.resumed == [[KEY]] and guard.full == {OTHER}


def test_playback_info_says_the_download_stopped_on_a_full_drive() -> None:
    from app import partial
    from app.routers.media import _download_motion

    state = SimpleNamespace(db=None)
    pf = SimpleNamespace(info_hash=KEY)
    rows = [{"hash": KEY, "state": "stalledDL", "dlspeed": 0, "num_seeds": 2}]
    assert _download_motion(state, pf, [partial.HAVE], rows) == {"speed": 0, "arriving": None}
    rows[0].update(state="error", error_reason="disk_full")
    assert _download_motion(state, pf, [partial.HAVE], rows) == {
        "speed": 0, "arriving": None, "stopped": "disk_full", "stall": "disk_full"}
    rows[0].update(error_reason="broken")
    assert "stopped" not in _download_motion(state, pf, [partial.HAVE], rows)


@pytest.fixture
def fake_qbit() -> TimedQbit:
    return TimedQbit(list_delay=0.0, dht_meta=None)


def test_play_reads_a_full_drive_as_the_end_not_as_a_broken_copy(net, fake_qbit) -> None:  # noqa: F811
    """Availability says "The drive is full" with ``wait.dead`` "disk_full", which app.js pressPlay ends the press
    on (another copy would fail the same way); a copy broken on its own stays "Download error", which Play replaces."""
    release = net.client.get(URL, params={"wait": 5}).json()["choices"][0]["release"]
    added = net.client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True}).json()
    digest = added["info_hash"]

    def row() -> dict:
        net.client.app.state.cs.qbit._read_cache.clear()
        return next(d for d in net.client.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"]
                    if d["hash"] == digest)

    fake_qbit._settle()
    fake_qbit._settle()
    fake_qbit.torrents[digest].update(state="error", error_reason="disk_full")
    full = row()
    assert full["phase"] == "error" and full["label"] == "The drive is full"
    assert full["wait"]["dead"] == "disk_full"
    fake_qbit.torrents[digest]["error_reason"] = "broken"
    broken = row()
    assert broken["phase"] == "error" and broken["label"] == "Download error"
    assert (broken["wait"] or {}).get("dead") != "disk_full"
    del fake_qbit.torrents[digest]["error_reason"]  # qBittorrent's error, while the guard reads the drive low
    diskguard.service(net.client.app.state.cs).low = True
    assert row()["label"] == "The drive is full"
    guard = diskguard.service(net.client.app.state.cs)
    guard.low, guard.now_low_at = False, time.monotonic()  # a press read it full since the last look; room is back
    assert row()["label"] == "The drive is full", "Play keeps the same copy until the guard's look resumes it"
