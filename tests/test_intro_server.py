"""Offline server checks, including the actual intro_worker.py / ffmpeg process boundary."""
import asyncio
import importlib
import json
import os
import time
from unittest.mock import AsyncMock, Mock

import pytest

from app import diskguard, ffjail, health, intro, qbit, subtitle_warm, transcode
from tests import test_intro_chapters as audio
from tests.helpers import screen


def index(state, path):
    assert state.indexer.index_file(0, path)
    with state.db.connect() as conn:
        return conn.execute("SELECT id FROM media WHERE rel_path=?", (path.name,)).fetchone()[0]


@pytest.fixture
def show(authed, media_root, monkeypatch):
    state = authed.app.state.cs
    monkeypatch.setattr(transcode, "cpu_spare", lambda: 2)
    path = media_root / "Test.S01E01.mkv"
    path.write_bytes(b"file")
    return state, path, index(state, path)


def run(state, mid):
    return asyncio.run(intro.analyze(state, mid, asyncio.Event()))


def cache(state, mid):
    episode = intro._candidate(state, mid)[1]
    intro._store(state, episode, {}, [5, 28, "YWJjZA=="], {"new": [6, 27]})
    return episode


def test_disabled_read_only_auth_restart_and_cascade(authed, show):
    state, _, mid = show
    url = f"/api/media/{mid}/intro"
    assert health.service(state).intros is None
    cache(state, mid)
    assert not state.settings.skip_intro and authed.get(url).json() is None
    state.settings.skip_intro = True
    assert screen(authed).get(url).status_code == 401
    state.db.close()
    got = authed.get(url)
    assert "no-store" in got.headers["cache-control"]
    assert got.json() == {"start": 6, "end": 27}
    assert authed.post(url).status_code == 405
    assert intro._candidate(state, mid) is None
    with state.db.connect() as conn:
        conn.execute("DELETE FROM media WHERE id=?", (mid,))
        assert not conn.execute("SELECT 1 FROM media_intro").fetchone()


@pytest.mark.parametrize("swap", [True, False])
def test_same_size_replaced_or_rewritten_in_place(show, swap):
    state, path, mid = show
    episode = cache(state, mid)
    st = path.stat()
    if swap:  # a new inode is a new file even with the old size and mtime
        new = path.with_suffix(".new")
        new.write_bytes(b"else")
        new.replace(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    else:  # an in-place rewrite moves the mtime; ctime is left out on purpose (docs/INTRO-MATCH.md, Storage)
        path.write_bytes(b"else")
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1))
    assert intro.marker(state, mid) is None
    assert intro._candidate(state, mid)[1].generation != episode.generation
    with pytest.raises(OSError):
        intro._pin(episode)


def test_during_decode_replacement_does_not_publish(show, monkeypatch):
    state, path, mid = show

    async def replace(*_):
        path.write_bytes(b"changed")
        return ([5, 28, "YWJjZA=="], {"new": [6, 27]}), False

    monkeypatch.setattr(intro, "_run", replace)
    run(state, mid)
    with state.db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM media_intro").fetchone()


@pytest.mark.parametrize("why", ["disk", "busy", "cpu", "unknown", "partial", "play", "missing"])
def test_pressure_and_unfinished_abstain(show, monkeypatch, why):
    state, path, mid = show
    if why == "disk":
        diskguard.service(state).low = True
    elif why == "busy":
        monkeypatch.setattr(health, "busy", lambda _: "watching")
    elif why == "cpu":
        monkeypatch.setattr(transcode, "cpu_spare", lambda: .5)
    elif why == "play":
        subtitle_warm.foreground(state)
    elif why == "missing":
        path.unlink()
    elif why == "unknown":
        monkeypatch.setattr(state.qbit, "torrents", AsyncMock(side_effect=TimeoutError))
    else:
        monkeypatch.setattr(state.qbit, "torrents", AsyncMock(return_value=[
            {"content_path": f"{state.settings.qbit_save_path}/{path.name}", "hash": "a"*40, "progress": .5}]))
    child = AsyncMock()
    monkeypatch.setattr(intro, "_run", child)
    if why in {"missing", "unknown"}:
        with pytest.raises((OSError, TimeoutError)):
            run(state, mid)
    else:
        run(state, mid)
    child.assert_not_called()


def test_warm_offer_and_bounded_dedup(authed, show):
    state, _, mid = show
    worker = health.service(state).intros = intro.Service(state)
    assert authed.post(f"/api/media/{mid}/warm").status_code == 204
    authed.portal.call(asyncio.wait_for, worker.wake.wait(), 2)
    assert list(worker.pending) == [mid]
    for num in range(100):
        worker.offer(num)
        worker.offer(num)
    worker.offer(5)
    assert len(worker.pending) == intro.MAX_SEEDS and list(worker.pending)[-1] == 5


def test_health_recent_download_only(show, monkeypatch):
    state, _, mid = show
    monitor = health.service(state)
    monitor.intros = intro.Service(state)
    rows = [{"id": mid+i, "mtime": time.time()-age, "root_index": 0, "rel_path": "Test.S01E01.mkv", "kind": "video"}
            for i, age in enumerate((3600, 90000))]
    monkeypatch.setattr(health, "candidates", lambda *_: [rows.pop()] if rows else [])
    monkeypatch.setattr(health, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(monitor, "check_media", AsyncMock(return_value={"status": "ok"}))
    monkeypatch.setattr(monitor, "subtitle_pass", AsyncMock(return_value=0))
    assert asyncio.run(monitor.run_once()) == 2
    assert list(monitor.intros.pending) == [mid]


@pytest.mark.parametrize("signal", ["seek", "play", "shutdown"])
def test_foreground_kills_real_process_and_never_stores(show, monkeypatch, tmp_path, signal):
    state, _, mid = show
    worker = health.service(state).intros = intro.Service(state)
    slow = tmp_path / "slow.py"
    slow.write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setattr(intro, "WORKER", slow)
    create = asyncio.create_subprocess_exec
    spawned = asyncio.Event()
    children = []

    async def launch(*args, **kwargs):
        proc = await create(*args, **kwargs)
        children.append(proc)
        spawned.set()
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)

    async def interrupt():
        with health.watch_play() as worker.stop:
            job = asyncio.create_task(intro.analyze(state, mid, worker.stop))
            await asyncio.wait_for(spawned.wait(), 3)
            if signal == "seek":
                subtitle_warm.foreground(state)
            elif signal == "play":
                health.notify_play()
            else:
                job.cancel()
            if signal == "shutdown":
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(job, 1)
            else:
                await asyncio.wait_for(job, 1)
            assert children[0].returncode == -9

    asyncio.run(interrupt())
    assert intro._candidate(state, mid)


def test_distinct_episodes_inodes_seasons_and_cap(show, monkeypatch):
    state, path, mid = show
    paths = [path.with_name(name + ".mkv") for name in
             ("Test.S01E02", "Test.S01E01.alt", "Test.S02E03", "Test.S00E01", "Test.S01E03E04", "Test.S01E05")]
    paths[0].hardlink_to(path)
    for p in paths[1:]:
        p.write_bytes(b"file")
    ids = [index(state, p) for p in paths]
    assert all(intro._candidate(state, m) is None for m in ids[3:5])
    for m in ids[:3]:
        cache(state, m)
    assert not intro._peers(state, intro._candidate(state, mid)[1])
    monkeypatch.setattr(intro, "MAX_ROWS", 2)
    cache(state, ids[-1])
    with state.db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM media_intro").fetchone()[0] == 2


def test_library_sized_cap_keeps_answers_and_ages_only_old_raw_evidence(show, monkeypatch):
    """A home library never reaches the row cap (the pass stopped at 504 rows with 427 files on disk, 12-24):
    past ``MAX_FINGERPRINTS`` the oldest raw evidence goes, never a row or its answer; abstentions stay empty."""
    assert intro.MAX_ROWS - intro.SEASON_CAP >= 40_000
    assert intro.MAX_FINGERPRINTS * 20_000 <= 41_000_000  # the worker's MAX_RAW per fingerprint
    state, path, mid = show
    paths = [path.with_name(f"Other{i}.S01E01.mkv") for i in range(3)]
    for p in paths:
        p.write_bytes(b"file")
    ids = [mid, *(index(state, p) for p in paths)]
    monkeypatch.setattr(intro, "MAX_FINGERPRINTS", 2)
    for m in ids[:3]:
        cache(state, m)
    intro._store(state, intro._candidate(state, ids[3])[1], {}, None, {})  # an abstention: empty, not evidence
    with state.db.connect() as conn:
        rows = dict(conn.execute("SELECT media_id, fingerprint FROM media_intro").fetchall())
    assert sorted(rows) == sorted(ids)
    assert [rows[m] for m in ids] == [None, b"abcd", b"abcd", b""]
    assert all(intro.marker(state, m) for m in ids[:3])


@audio.needs_ffmpeg
def test_synthetic_audio_to_api_and_negative_cache(authed, media_root, monkeypatch):
    state = authed.app.state.cs
    state.settings.skip_intro = True
    monkeypatch.setattr(transcode, "cpu_spare", lambda: 2)
    theme = audio._music(42, 22)
    starts = {}
    # Day-1 library survey: no file names its intro chapter, so the audio match alone must answer (E02, E04 have
    # no chapters); a named chapter that agrees (E01, E03) changes nothing.
    for i, start in enumerate((6, 16, 27, 11), 1):
        samples = audio._concat(audio._music(300+i, start), theme, audio._music(400+i, 40))
        chapters = audio._intro_chapters(start, start+22, start+62) if i % 2 else None
        path = audio._mux(media_root, f"Show.S01E0{i}", samples, chapters)
        mid = index(state, path)
        assert run(state, mid) == "done"
        assert intro._candidate(state, mid) is None
        if i < 3:
            assert intro.marker(state, mid) is None
        starts[mid] = start
    for mid, start in starts.items():
        answer = authed.get(f"/api/media/{mid}/intro").json()
        assert start <= answer["start"] < answer["end"] <= start+22


@audio.needs_ffmpeg
def test_repeated_recap_before_true_intro_is_not_a_marker(authed, media_root, monkeypatch):
    """Even a three-episode clique fails when the opening chapter disagrees."""
    state = authed.app.state.cs
    monkeypatch.setattr(transcode, "cpu_spare", lambda: 2)
    recap = audio._music(42, 22)
    for i in (1, 2, 3):
        samples = audio._concat(audio._music(100+i, 6), recap, audio._music(300+i, 60))
        chapters = [(0, 6, "Cold open"), (6, 28, "Previously on"), (28, 50, "Intro"), (50, 88, "Story")]
        path = audio._mux(media_root, f"Show.S01E0{i}", samples, chapters)
        run(state, index(state, path))
    with state.db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM media_intro WHERE fingerprint IS NOT NULL AND start IS NULL").fetchone()[0] == 3


def test_failed_worker_stores_no_marker_and_waits_a_week(show, monkeypatch, tmp_path):
    state, _, mid = show
    monkeypatch.setattr(intro, "WORKER", tmp_path / "unavailable.py")
    strikes = {}
    assert asyncio.run(intro.analyze(state, mid, asyncio.Event(), None, strikes)) == "fault"
    assert intro._candidate(state, mid) and list(strikes) == [mid], "a first fault is only remembered in memory"
    assert asyncio.run(intro.analyze(state, mid, asyncio.Event(), None, strikes)) == "fault"
    assert intro.marker(state, mid) is None and not strikes
    assert intro._candidate(state, mid) is None, "remembered across restarts"
    with state.db.connect() as conn:
        conn.execute("UPDATE media_intro SET created_at=created_at-?", (intro.RETRY_STORED + 1,))
    assert intro._candidate(state, mid)



def stored(state):
    with state.db.connect() as conn:
        return conn.execute("SELECT count(*) FROM media_intro").fetchone()[0]


@pytest.mark.parametrize("ending, week", [
    ("raise SystemExit(1)", True), ("os.abort()", True), ("time.sleep(60)", True),
    ("os.kill(os.getpid(), signal.SIGTERM)", False), ("os.kill(os.getpid(), signal.SIGKILL)", False),
    ("os.kill(os.getpid(), signal.SIGHUP)", False)])
def test_only_the_files_own_failure_waits_a_week(show, monkeypatch, tmp_path, ending, week):
    """An error exit, a crash or our timeout is the file's own; a kill nobody here sent (shutdown, OOM killer, a
    person) costs only the in-memory backoff, so the file is read again at the next quiet moment."""
    state, _, mid = show
    script = tmp_path / "worker.py"
    script.write_text(f"import os, signal, sys, time\nsys.stdin.read()\n{ending}\n")
    monkeypatch.setattr(intro, "WORKER", script)
    monkeypatch.setattr(intro, "READ_TIMEOUT", 5)  # room for a loaded CI start
    strikes = {mid: intro._candidate(state, mid)[1].generation}  # its second fault
    assert asyncio.run(intro.analyze(state, mid, asyncio.Event(), None, strikes)) == ("fault" if week else "failed")
    assert stored(state) == week and (intro._candidate(state, mid) is None) == week


@pytest.mark.parametrize("why", ["gone", "changed", "drive", "unreadable", "stop"])
def test_harmless_stops_after_a_failed_read_never_wait_a_week(show, monkeypatch, why):
    """A failed read the worker blames on the file stores nothing, even on its second fault, when the file went
    away, changed, its drive dropped or stopped reading (EIO) meanwhile; a stop (Play, seek) gives way."""
    state, path, mid = show
    stop = asyncio.Event()
    strikes = {mid: intro._candidate(state, mid)[1].generation}

    async def child(*_):
        if why == "gone":
            path.unlink()
        elif why == "changed":
            path.write_bytes(b"changed")
        elif why == "drive":
            monkeypatch.setattr(intro, "_candidate", Mock(side_effect=OSError("drive went away")))
        elif why == "unreadable":
            monkeypatch.setattr(os, "pread", Mock(side_effect=OSError(5, "Input/output error")))
        else:
            stop.set()
            return None, False
        return None, True

    monkeypatch.setattr(intro, "_run", child)
    if why in {"gone", "drive", "unreadable"}:
        with pytest.raises(OSError):
            asyncio.run(intro.analyze(state, mid, stop, None, strikes))
    else:
        assert asyncio.run(intro.analyze(state, mid, stop, None, strikes)) == ("yield" if why == "stop" else "failed")
    assert not stored(state)


def season(state, media_root, names):
    ids = {}
    for name in names:
        path = media_root / f"{name}.mkv"
        path.write_bytes(b"file")
        ids[name] = index(state, path)
    return ids


def test_opened_show_plans_its_season_next_episodes_first(authed, media_root):
    state = authed.app.state.cs
    ids = season(state, media_root, ["Show.S01E01", "Show.S01E02", "Show.S01E03", "Show.S01E04", "Show.S01E05",
                                     "Show.S02E01", "Other.S01E04", "Show.S01E02E03", "Show.S00E01"])
    want = ["Show.S01E03", "Show.S01E04", "Show.S01E05", "Show.S01E02", "Show.S01E01"]
    assert intro._plan(state, ids["Show.S01E03"]) == [ids[n] for n in want]
    assert intro._plan(state, ids["Show.S01E02E03"]) == []


def test_season_gives_way_then_continues_and_failures_back_off(authed, media_root, monkeypatch):
    state = authed.app.state.cs
    monkeypatch.setattr(transcode, "cpu_spare", lambda: 2)
    ids = season(state, media_root, [f"Show.S01E0{i}" for i in range(1, 5)])
    worker = intro.Service(state)
    seen = []
    outcomes = {ids["Show.S01E03"]: "yield"}

    async def analyze(_state, mid, _stop, _again=None, _strikes=None):
        seen.append(mid)
        return outcomes.pop(mid, "failed" if mid == ids["Show.S01E04"] else "done")

    monkeypatch.setattr(intro, "analyze", analyze)
    assert asyncio.run(worker._season(ids["Show.S01E02"])) is False
    assert seen == [ids["Show.S01E02"], ids["Show.S01E03"]]
    seen.clear()
    assert asyncio.run(worker._season(ids["Show.S01E02"])) is True
    assert seen == [ids[f"Show.S01E0{i}"] for i in (2, 3, 4, 1)]
    seen.clear()
    assert asyncio.run(worker._season(ids["Show.S01E02"])) is True
    assert ids["Show.S01E04"] not in seen and ids["Show.S01E04"] in worker.failed


def test_one_bad_file_backs_off_alone_and_the_season_goes_on(authed, media_root, monkeypatch):
    state = authed.app.state.cs
    ids = season(state, media_root, [f"Show.S01E0{i}" for i in range(1, 5)])
    worker = intro.Service(state)
    seen = []
    errors = {ids["Show.S01E02"]: PermissionError(), ids["Show.S01E03"]: asyncio.TimeoutError(),
              ids["Show.S01E04"]: FileNotFoundError()}

    async def analyze(_state, mid, _stop, _again=None, _strikes=None):
        seen.append(mid)
        if mid in errors:
            raise errors[mid]
        return "done"

    monkeypatch.setattr(intro, "analyze", analyze)
    assert asyncio.run(worker._season(ids["Show.S01E01"])) is True
    assert seen == [ids[f"Show.S01E0{i}"] for i in (1, 2, 3, 4)], "the files after a bad one still run"
    assert set(worker.failed) == {ids["Show.S01E02"], ids["Show.S01E03"]}, "a vanished file is done, not retried"
    assert worker.stop is None


@pytest.mark.parametrize("library", [True, False])
def test_qbittorrent_down_gives_way_and_keeps_the_season(authed, media_root, monkeypatch, library):
    state = authed.app.state.cs
    monkeypatch.setattr(transcode, "cpu_spare", lambda: 2)
    monkeypatch.setattr(state.qbit, "torrents", AsyncMock(side_effect=qbit.QbitUnavailable("down")))
    ids = season(state, media_root, [f"Show.S01E0{i}" for i in range(1, 5)])
    worker = intro.Service(state)
    child = AsyncMock()
    monkeypatch.setattr(intro, "_run", child)
    plan = [ids[f"Show.S01E0{i}"] for i in range(1, 5)]
    worker.library = [plan, [ids["Show.S01E04"]]]
    gap, seed = (intro.LIBRARY_GAP, plan) if library else (0.0, None)
    assert asyncio.run(worker._season(plan[0], gap, seed)) is False, "no verdict while qBittorrent is down"
    assert not worker.failed, "no file backs off: nothing about the files is known"
    assert worker.library[0] is plan, "the season stays first, for the next quiet moment"
    child.assert_not_called()


def test_worker_gets_no_app_environment(show, monkeypatch, tmp_path):
    state, _, mid = show
    monkeypatch.setenv("CLEARSTREAM_TEST_APP_KEY", "secret")
    monkeypatch.setenv(ffjail.READ_ENV, "/media")
    probe = tmp_path / "env.py"
    probe.write_text("import json, os, sys\nsys.stdin.read()\nprint(json.dumps(dict(os.environ)))\n")
    monkeypatch.setattr(intro, "WORKER", probe)
    env, own = asyncio.run(intro._run(intro._candidate(state, mid)[1], {}, asyncio.Event()))
    assert not own
    assert "CLEARSTREAM_TEST_APP_KEY" not in env
    assert env["PATH"] == os.environ["PATH"] and env[ffjail.READ_ENV] == "/media", "the ffmpeg jail still applies"
    assert env["HOME"] == "/tmp" and "PYTHONPATH" not in env


def test_high_bitrate_files_abstain_without_reading_the_audio(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(intro.WORKER.parent))
    worker = importlib.import_module("intro_worker")
    tools = []
    probe = {"format": {"duration": "100", "start_time": "0"}, "streams": [{"start_time": "0"}]}

    def read(_fd, tool, _args, _limit):
        tools.append(tool)
        return json.dumps(probe).encode() if tool == "ffprobe" else b"\0\0\0\0"

    monkeypatch.setattr(worker, "read", read)
    path = tmp_path / "episode.mkv"
    path.touch()
    # 16 Mb/s for 100 s is 200 MB; a sparse file of that size takes no disk.
    for size, duration, reads_audio in ((150_000_000, "100", True), (250_000_000, "100", False),
                                        (1_000, None, False), (1_000, "0", False)):
        os.truncate(path, size)
        probe["format"]["duration"] = duration
        tools.clear()
        fd = os.open(path, os.O_RDONLY)
        try:
            entry = worker.extract(fd)
        finally:
            os.close(fd)
        assert (entry is not None) is reads_audio and tools == ["ffprobe", "ffmpeg"][:1 + reads_audio]


def test_native_resume_preempts_before_new_encoder(make_client, settings, monkeypatch):
    settings.skip_intro = True
    client = make_client(settings)
    state = client.app.state.cs
    worker = health.service(state).intros = intro.Service(state)
    worker.stop = asyncio.Event()
    client.get("/api/media/hls/expired/seg-9.m4s")
    assert not worker.stop.is_set()
    monkeypatch.setattr(intro.vod, "parked", lambda sid: Mock(authorized=lambda _: False) if sid == "held" else None)
    client.get("/api/media/hls/held/seg-9.m4s")
    assert worker.stop.is_set()
