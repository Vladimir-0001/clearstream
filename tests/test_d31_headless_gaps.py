"""The last headless gaps (day 31, the safe-updates team; docs/HEADLESS.md "What's left" #2, #4, #8):

- a full data disk (the database's) says so on Settings' storage line, as the downloads disk does (the soak's pass 2:
  100 % for 10 minutes and no warning);
- the Settings notes go to a file the host helper's ``app_note`` signal reads for phone alerts;
- the opening engine's Play copies pause under the downloads disk's floor (exempt before), unless someone is playing
  one right now, and start again the moment someone does.
"""

from __future__ import annotations

import errno
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import connectors, diskguard, healthnotes
from app.routers import system
from app.storage import VolumeUsage
from tests.test_d31_headless import GB, GuardQbit, _free, _guard_state

ROOT = Path(__file__).resolve().parents[1]


def _volume(name: str, free: int) -> VolumeUsage:
    return VolumeUsage(name=name, path=f"/{name}", total_bytes=100 * GB, used_bytes=100 * GB - free, free_bytes=free)


# ----- 1. a full data disk is said


def test_a_nearly_full_data_disk_shows_on_the_status_page(authed, client, monkeypatch: pytest.MonkeyPatch) -> None:
    """Failed before: storage_note was only the downloads disk's, so a 100 % data disk said nothing."""
    state = client.app.state.cs
    monkeypatch.setattr(state.settings, "data_min_free_bytes", GB)  # the tests' settings keep no floor (0)
    free = {"data": 300 * 1024**2}
    monkeypatch.setattr(system, "usage", lambda name, path: _volume(name, free.get(name, 50 * GB)))
    state._volume_usage = None
    note = authed.get("/api/system/status").json()["storage_note"]
    assert note and "holds Clearstream's database is nearly full (0.3 GB free)" in note
    # a dead key joins the same line (before, the page showed one of the two notes only)
    connectors.refused(connectors.of(state), "fanarttv")
    note = authed.get("/api/system/status").json()["storage_note"]
    assert "database is nearly full" in note and "Fanart.tv key stopped working" in note
    connectors.accepted(connectors.of(state), "fanarttv")
    free["data"] = 2 * GB
    state._volume_usage = None
    assert authed.get("/api/system/status").json()["storage_note"] is None


def test_the_data_note_is_coarse_for_members_and_joins_the_downloads_note() -> None:
    settings = SimpleNamespace(data_min_free_bytes=GB)
    low = [_volume("downloads", 40 * GB), _volume("data", GB // 2)]
    assert "GB free" not in healthnotes.data_note(low, settings, admin=False)
    assert healthnotes.data_note([_volume("data", GB)], settings) is None
    assert healthnotes.data_note([None], settings) is None
    assert healthnotes.joined("A.", None, "B.") == "A. B." and healthnotes.joined(None) is None


# ----- 2. the notes file for the helper's phone alerts


def _notes_state(tmp_path: Path, *, indexer_note: str | None = None, low: bool = False, stopped: int = 0) -> Any:
    guard = SimpleNamespace(stopped_full=stopped, low=low, note=lambda admin=True: "nearly full" if low else None)
    return SimpleNamespace(indexer=SimpleNamespace(note=lambda: indexer_note), _diskguard=guard,
                           settings=SimpleNamespace(data_dir=tmp_path, data_min_free_bytes=GB), db=None)


def test_the_notes_file_has_kinds_and_fixed_words_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(healthnotes, "usage", lambda name, path: _volume(name, GB // 4))
    monkeypatch.setattr("app.connectors.keys_note", lambda state: "Your TMDB key stopped working.")
    state = _notes_state(tmp_path, indexer_note="1,234 files went missing at once…", low=True, stopped=3)
    found = healthnotes.kinds(state)
    assert found == ["library_held", "downloads_stopped", "downloads_disk_low", "data_disk_low", "key_dead"]
    healthnotes.write(tmp_path, found, now=1000.0)
    path = tmp_path / healthnotes.FILE_NAME
    assert path.stat().st_mode & 0o777 == 0o600 and path.stat().st_size == healthnotes.FILE_BYTES
    data = json.loads(path.read_text())
    assert data["at"] == 1000.0 and [n["kind"] for n in data["notes"]] == found
    text = path.read_text()
    assert "1,234" not in text and "TMDB" not in text and "3" not in text.replace("1000.0", "")  # no counts or names


def test_a_full_disk_still_gets_the_notes_written_in_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    healthnotes.write(tmp_path, [], now=1.0)
    real_open = os.open

    def full(path: Any, flags: int, mode: int = 0o777) -> int:
        if str(path).endswith(".part"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_open(path, flags, mode)

    monkeypatch.setattr(healthnotes.os, "open", full)
    healthnotes.write(tmp_path, ["data_disk_low"], now=2.0)
    data = json.loads((tmp_path / healthnotes.FILE_NAME).read_text())
    assert data["at"] == 2.0 and data["notes"][0]["kind"] == "data_disk_low"
    assert not (tmp_path / (healthnotes.FILE_NAME + ".part")).exists()


def test_the_helpers_signal_reads_what_the_app_wrote(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("update_actions_gaps", ROOT / "deployment/host-helper/update_actions.py")
    ua = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ua)
    healthnotes.write(tmp_path, ["downloads_stopped", "key_dead"])
    assert ua.notes(str(tmp_path / "clearstream.sqlite3")) >= {"downloads_stopped", "key_dead"}
    assert ua.NOTES_FILE == healthnotes.FILE_NAME and set(ua.KINDS) == set(healthnotes.WORDS)


# ----- 3. the opening engine's Play copies pause too, unless someone is playing one


class Engine(GuardQbit):
    """The opening engine's client (engine.DeadlineEngine): torrents/pause/resume with the real signatures."""


def _router_state(tmp_path: Path, qbit: GuardQbit, engine: Engine) -> Any:
    state = _guard_state(tmp_path, SimpleNamespace(qbittorrent=qbit, opening=engine))
    state._play_stages, state._races, state._partial_gate = {}, {}, SimpleNamespace(openings={})
    return state


@pytest.mark.anyio
async def test_engine_copies_pause_under_the_floor_unless_someone_is_playing(anyio_backend: str, tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """Failed before: the guard read qBittorrent only, so the engine's copies kept filling the disk."""
    qbit = GuardQbit([{"hash": "q1", "state": "downloading", "progress": 0.3}])
    engine = Engine([{"hash": "e1", "state": "downloading", "progress": 0.2},  # kept on close, nobody watching
                     {"hash": "e2", "state": "stalledDL", "progress": 0.5},  # a player has it open
                     {"hash": "e3", "state": "downloading", "progress": 0.1},  # a press waits for it
                     {"hash": "e4", "state": "stalledUP", "progress": 1.0}])  # finished: never touched
    free = [1 * GB]
    _free(monkeypatch, free)
    state = _router_state(tmp_path, qbit, engine)
    state._partial_gate.openings["e2"] = {}
    state._play_stages["E3"] = {}
    guard = diskguard.DiskGuard(state)
    assert await guard.check() == "low"
    assert engine.paused == [["e1"]] and guard.engine_paused == {"e1"} and qbit.paused == [["q1"]]
    await guard.check()
    assert engine.paused == [["e1"]]  # once
    assert json.loads(state.db.get_setting(diskguard.KEY))["engine"] == ["e1"]  # a restart remembers it
    assert diskguard.DiskGuard(state).engine_paused == {"e1"}
    free[0] = 50 * GB
    assert await guard.check() == "ok"
    assert engine.resumed == [["e1"]] and guard.engine_paused == set()


@pytest.mark.anyio
async def test_a_paused_engine_copy_someone_plays_starts_again_at_once(anyio_backend: str, tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    engine = Engine([{"hash": "e1", "state": "downloading", "progress": 0.2}])
    _free(monkeypatch, [1 * GB])
    state = _router_state(tmp_path, GuardQbit([]), engine)
    guard = diskguard.DiskGuard(state)
    await guard.check()
    assert guard.engine_paused == {"e1"}
    assert await guard.wake() == []  # nobody plays it: no client asked
    assert engine.resumed == []
    state._play_stages["E1"] = {}  # a press on that title waits for this copy now
    assert await guard.wake() == ["e1"]
    assert engine.resumed == [["e1"]] and guard.engine_paused == set()
    assert diskguard.WAKE_SECONDS <= 2.0  # the press waits at most this long for it


class BrokenEngine(Engine):
    async def pause(self, hashes: list[str]) -> None:
        raise RuntimeError("engine gone mid-pause")


@pytest.mark.anyio
async def test_b1_an_engine_failing_mid_pause_never_strands_qbittorrents_pauses(anyio_backend: str, tmp_path: Path,
                                                                                monkeypatch: pytest.MonkeyPatch,
                                                                                caplog: pytest.LogCaptureFixture) -> None:
    """#404 review B1. Failed on ad4230d: the engine's error left check() after qBittorrent's pause and before the
    guard noted it, so nothing ever resumed that download."""
    qbit = GuardQbit([{"hash": "q1", "state": "downloading", "progress": 0.3}])
    engine = BrokenEngine([{"hash": "e1", "state": "downloading", "progress": 0.2}])
    free = [1 * GB]
    _free(monkeypatch, free)
    state = _router_state(tmp_path, qbit, engine)
    guard = diskguard.DiskGuard(state)
    assert await guard.check() == "low"
    assert guard.paused == {"q1"} and json.loads(state.db.get_setting(diskguard.KEY))["paused"] == ["q1"]
    await guard.check()  # N1: the engine's silence is said once, with no traceback
    said = [r for r in caplog.records if "opening engine didn't answer" in r.getMessage()]
    assert len(said) == 1 and said[0].exc_info is None
    free[0] = 50 * GB
    assert await guard.check() == "ok" and qbit.resumed == [["q1"]]


@pytest.mark.anyio
async def test_b2_a_viewer_reading_a_partial_engine_copy_is_never_paused(anyio_backend: str, tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """#404 review B2. Failed on ad4230d: after a restart ``openings`` is empty while the player reconnects and reads
    on; only the gate's open reads (``_reading``) say someone is watching."""
    engine = Engine([{"hash": "e1", "state": "downloading", "progress": 0.2},
                     {"hash": "e2", "state": "downloading", "progress": 0.2}])
    _free(monkeypatch, [1 * GB])
    state = _router_state(tmp_path, GuardQbit([]), engine)
    state._partial_gate = SimpleNamespace(openings={}, _reading={"e1:0": 1, "e2:3": 0})
    guard = diskguard.DiskGuard(state)
    await guard.check()
    assert engine.paused == [["e2"]] and guard.engine_paused == {"e2"}  # e1 is being read: kept going


@pytest.mark.anyio
async def test_b3_saved_engine_pauses_with_the_engine_off_never_wedge_the_guard(anyio_backend: str, tmp_path: Path,
                                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """#404 review B3. Failed on ad4230d: engine copies saved before a restart, the engine flag off after it: resume
    hit no engine, so every minute said cant_tell and qBittorrent's paused downloads never came back."""
    qbit = GuardQbit([{"hash": "q1", "state": "stoppedDL", "progress": 0.3}])
    _free(monkeypatch, [50 * GB])
    state = _guard_state(tmp_path, qbit)  # no engine now (CLEARSTREAM_DEADLINE_ENGINE off)
    state.db.set_setting(diskguard.KEY, json.dumps({"paused": ["q1"], "full": [], "forced": [], "engine": ["e1"]}))
    guard = diskguard.DiskGuard(state)
    assert await guard.check() == "ok"
    assert qbit.resumed == [["q1"]] and guard.engine_paused == set() and not guard.low
    assert await guard.wake() == []


class SilentResumeEngine(Engine):
    async def resume(self, hashes: list[str]) -> None:
        raise RuntimeError("engine away at the resume")


@pytest.mark.anyio
async def test_item1_the_banner_goes_by_what_is_held_not_by_the_engines_retry(anyio_backend: str, tmp_path: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """#404 re-check item 1. Failed on 5a3285b8: room back and qBittorrent resumed, but an engine that didn't answer
    kept ``low`` on, so everyone read "Downloads paused: disk nearly full" with nothing paused."""
    qbit = GuardQbit([{"hash": "q1", "state": "downloading", "progress": 0.3}])
    engine = SilentResumeEngine([{"hash": "e1", "state": "downloading", "progress": 0.2}])
    free = [1 * GB]
    _free(monkeypatch, free)
    guard = diskguard.DiskGuard(_router_state(tmp_path, qbit, engine))
    await guard.check()
    assert guard.note() and guard.stopped() == "Downloads paused: disk nearly full"
    free[0] = 50 * GB
    await guard.check()
    assert qbit.resumed == [["q1"]] and guard.engine_paused == {"e1"} and guard.low  # the engine's resume waits
    assert guard.note() is None and guard.stopped() is None  # nothing is paused that anyone needs told about


@pytest.mark.anyio
async def test_an_engine_that_doesnt_answer_changes_nothing(anyio_backend: str, tmp_path: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    engine = Engine([{"hash": "e1", "state": "downloading", "progress": 0.2}])
    engine.away = True
    _free(monkeypatch, [1 * GB])
    guard = diskguard.DiskGuard(_router_state(tmp_path, GuardQbit([]), engine))
    assert await guard.check() == "low" and engine.paused == [] and guard.engine_paused == set()
