"""Library health: cheap checks of every library file, stored per file and re-run when it changes."""

import asyncio
import os
import shutil
import sqlite3
import subprocess
import time

import pytest

from app import health, transcode

needs_ffmpeg = pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")


def clip(path, seconds=20, audio=None, extra_audio=None):
    """A small H.264/AAC clip; ``audio`` (seconds) shorter than the video makes the sound stop early."""
    args = [shutil.which("ffmpeg"), "-v", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc2=size=160x90:rate=24:duration={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={audio or seconds}"]
    maps = ["-map", "0:v", "-map", "1:a"]
    if extra_audio is not None:
        args += ["-f", "lavfi", "-i", f"sine=frequency=660:duration={extra_audio}"]
        maps += ["-map", "2:a"]
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([*args, *maps, "-c:v", "libx264", "-g", "48", "-c:a", "aac", str(path)],  # noqa: S603
                   check=True, capture_output=True)
    return path


@needs_ffmpeg
def test_a_good_clip_is_ok(tmp_path):
    result = health.check(clip(tmp_path / "good.mkv"))
    assert result["status"] == "ok", result["issues"]
    assert result["issues"] == [] and result["version"] == health.VERSION and result["checked_at"] > 0
    assert abs(result["duration"] - 20) < 0.5


@needs_ffmpeg
def test_audio_that_stops_early_is_bad_and_located(tmp_path):
    result = health.check(clip(tmp_path / "short-audio.mkv", seconds=30, audio=8))
    assert result["status"] == "bad"
    issue = next(i for i in result["issues"] if i["code"] == "audio_ends")
    assert issue["severity"] == "bad"
    assert abs(issue["at_seconds"] - 8) <= 0.5
    assert issue["message"] == "Audio stops at 0:08 of 0:30"
    assert not any(i["code"] == "video_ends" for i in result["issues"])


@needs_ffmpeg
def test_sound_ending_in_the_credits_is_a_warning_and_in_the_last_minute_is_fine(tmp_path, monkeypatch):
    # Scaled down: a 40 s "film" whose last 2 s count as the final minute and last 10 % as the credits.
    monkeypatch.setattr(health, "TAIL_SECONDS", 2.0)
    monkeypatch.setattr(health, "CREDITS_FRACTION", 0.1)
    credits = health.check(clip(tmp_path / "credits.mkv", seconds=40, audio=37))
    assert credits["status"] == "warning", credits["issues"]
    assert credits["issues"][0]["message"] == "Audio stops at 0:37 of 0:40, near the end (the credits may be silent)"
    assert health.check(clip(tmp_path / "last-minute.mkv", seconds=40, audio=38.8))["status"] == "ok"


@needs_ffmpeg
def test_a_second_audio_track_stopping_early_is_a_warning(tmp_path):
    result = health.check(clip(tmp_path / "commentary.mkv", seconds=24, extra_audio=5))
    assert result["status"] == "warning", result["issues"]
    issue = next(i for i in result["issues"] if i["code"] == "audio_ends")
    assert issue["message"].startswith("Audio track 2 stops at 0:05")


@needs_ffmpeg
def test_a_file_cut_short_is_bad_where_it_stops(tmp_path):
    whole = clip(tmp_path / "whole.mkv", seconds=20)
    half = tmp_path / "half.mkv"
    half.write_bytes(whole.read_bytes()[: whole.stat().st_size // 2])
    result = health.check(half)
    assert result["status"] == "bad"
    issue = next(i for i in result["issues"] if i["code"] == "truncated")
    assert 5 < issue["at_seconds"] < 15 and "the rest is missing" in issue["message"]


@needs_ffmpeg
def test_truncated_garbage_and_empty_files_are_unreadable(tmp_path):
    mp4 = tmp_path / "whole.mp4"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",  # noqa: S603
                    "testsrc2=size=160x90:rate=24:duration=10", "-c:v", "libx264", str(mp4)],
                   check=True, capture_output=True)
    truncated = tmp_path / "truncated.mp4"
    truncated.write_bytes(mp4.read_bytes()[: mp4.stat().st_size // 2])  # the index (moov) is at the end
    garbage = tmp_path / "garbage.mkv"
    garbage.write_bytes(os.urandom(64 * 1024))
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    for path in (truncated, garbage, empty):
        result = health.check(path)
        assert result["status"] == "unreadable", (path.name, result)
        assert result["issues"][0]["severity"] == "bad"
    with pytest.raises(health.CheckFailed):
        health.check(tmp_path / "missing.mkv")


def test_clock_formats_minutes_and_hours():
    assert health.clock(494.4) == "8:14"
    assert health.clock(2882) == "48:02"
    assert health.clock(3723) == "1:02:03"


def test_health_routes_require_a_session_and_csrf(client):
    assert client.get("/api/health").status_code == 401
    assert client.get("/api/media/1/health").status_code == 401
    assert client.post("/api/media/1/health/check").status_code == 401


def test_check_now_requires_csrf(authed):
    resp = authed.post("/api/media/1/health/check", headers={"X-CSRF-Token": "wrong"})
    assert resp.status_code == 403


def _media_id(client, rel_path):
    state = client.app.state.cs
    state.indexer.scan()
    with state.db.connect() as conn:
        return conn.execute("SELECT id FROM media WHERE rel_path=?", (rel_path,)).fetchone()["id"]


def _vanish(authed, monkeypatch, path, media_id):
    from app.routers import media

    real = media._resolve

    def resolve_then_remove(state, m, **kw):
        out = real(state, m, **kw)
        path.unlink()  # removed between finding the file and reading it
        return out

    monkeypatch.setattr(media, "_resolve", resolve_then_remove)


def _drop_row(authed, monkeypatch, path, media_id):
    real, state = health.check, authed.app.state.cs

    def check_then_drop(*args):
        out = real(*args)
        with state.db.connect() as conn:  # the scan removed the row while the file was read
            conn.execute("DELETE FROM media WHERE id = ?", (media_id,))
        return out

    monkeypatch.setattr(health, "check", check_then_drop)


def _locked(*_args):
    raise sqlite3.OperationalError("database is locked")


def _locked_store(authed, monkeypatch, path, media_id):
    monkeypatch.setattr(health, "store", _locked)


def _locked_read(authed, monkeypatch, path, media_id):
    from app.routers import health as health_routes

    monkeypatch.setattr(health_routes, "_library_row", _locked)


def _pool_stopped(authed, monkeypatch, path, media_id):
    from app import jobs

    async def stopped(*_args):
        raise RuntimeError("cannot schedule new futures after shutdown")

    monkeypatch.setattr(jobs, "run", stopped)


def _drive_drops(authed, monkeypatch, path, media_id):
    from app.routers import media

    real, root = media._resolve, path.parents[2]

    def resolve_then_drop(state, m, **kw):
        out = real(state, m, **kw)
        aside = root.parent / "unmounted"  # the drive went away: its mount point is left empty
        aside.mkdir()
        for entry in list(root.iterdir()):
            entry.rename(aside / entry.name)
        return out

    monkeypatch.setattr(media, "_resolve", resolve_then_drop)


@needs_ffmpeg
@pytest.mark.parametrize(("cause", "code", "words"), [
    (_vanish, 404, "no longer in the library"),
    (_drive_drops, 503, "isn’t answering"),
    (_drop_row, 404, "no longer in the library"),
    (_locked_store, 503, "Try again in a minute"),
    (_locked_read, 503, "Try again in a minute"),
    (_pool_stopped, 503, "Try again in a minute"),
])
def test_a_check_that_cannot_finish_answers_in_words(authed, media_root, monkeypatch, cause, code, words):
    """2026-12-25 (docs/LIBRARY-HEALTH.md "A check that can't finish answers in words"): each of these was a bare 500
    "Internal Server Error" before; a person who presses Check gets a plain answer instead."""
    from tests.helpers import screen

    rel = "Films/Good Film (2001)/Good.Film.2001.mkv"
    clip(media_root / rel, seconds=4)
    media_id = _media_id(authed, rel)
    cause(authed, monkeypatch, media_root / rel, media_id)
    loose = screen(authed, raise_server_exceptions=False)  # a bare 500 shows as one instead of raising here
    loose.headers.update(authed.headers)
    loose.cookies = authed.cookies
    resp = loose.post(f"/api/media/{media_id}/health/check")
    assert resp.status_code == code, resp.text
    assert words in resp.json()["detail"]


def _bug_store(exc):
    def raise_it(*_args):
        raise exc
    return raise_it


@needs_ffmpeg
@pytest.mark.parametrize("exc", [sqlite3.OperationalError("no such table: media_health"),
                                 RuntimeError("dictionary changed size during iteration")])
def test_a_bug_in_the_check_stays_a_500_with_its_traceback(authed, media_root, monkeypatch, exc):
    """#957 review S1: only a busy database, the disk or the app stopping answer "Try again in a minute"; any other
    OperationalError or RuntimeError is a bug, which a 503 would hide from the logs and the fuzz suite."""
    from tests.helpers import screen

    rel = "Films/Good Film (2001)/Good.Film.2001.mkv"
    clip(media_root / rel, seconds=4)
    media_id = _media_id(authed, rel)
    monkeypatch.setattr(health, "store", _bug_store(exc))
    loose = screen(authed, raise_server_exceptions=False)
    loose.headers.update(authed.headers)
    loose.cookies = authed.cookies
    assert loose.post(f"/api/media/{media_id}/health/check").status_code == 500


@needs_ffmpeg
def test_routes_check_store_and_summarise(authed, media_root):
    clip(media_root / "Films" / "Good Film (2001)" / "Good.Film.2001.mkv", seconds=12)
    clip(media_root / "Shows" / "Some Show" / "Some.Show.S01E02.mkv", seconds=30, audio=8)
    good = _media_id(authed, "Films/Good Film (2001)/Good.Film.2001.mkv")
    bad = _media_id(authed, "Shows/Some Show/Some.Show.S01E02.mkv")

    assert authed.get(f"/api/media/{good}/health").json() == {"status": "unchecked"}
    assert authed.get("/api/media/999999/health").status_code == 404
    assert authed.post("/api/media/999999/health/check").status_code == 404

    checked = authed.post(f"/api/media/{good}/health/check")
    assert checked.status_code == 200 and checked.json()["status"] == "ok"
    stored = authed.get(f"/api/media/{good}/health").json()
    assert stored["status"] == "ok" and stored["stale"] is False
    assert authed.post(f"/api/media/{bad}/health/check").json()["status"] == "bad"

    summary = authed.get("/api/health").json()
    assert summary["counts"]["ok"] == 1 and summary["counts"]["bad"] == 1
    assert summary["counts"]["unchecked"] == summary["total"] - 2
    [item] = summary["items"]
    assert item["id"] == bad and item["status"] == "bad" and item["media_kind"] == "video"
    assert item["issues"][0]["code"] == "audio_ends" and abs(item["issues"][0]["at_seconds"] - 8) <= 0.5
    assert item["replace"]["kind"] == "series" and item["replace"]["query"]
    assert {"title_id", "season", "episode"} <= set(item["replace"])


@needs_ffmpeg
def test_a_changed_file_is_checked_again(authed, media_root, monkeypatch):
    monkeypatch.setattr(health, "PAUSE_SECONDS", 0)
    state = authed.app.state.cs
    path = clip(media_root / "Films" / "Changing (2010)" / "Changing.2010.mkv", seconds=10)
    old = time.time() - 3600
    os.utime(path, (old, old))
    media_id = _media_id(authed, "Films/Changing (2010)/Changing.2010.mkv")
    monitor = health.service(state)
    first = asyncio.run(monitor.check_media(media_id))
    assert health.stored(state.db, media_id)["checked_at"] == first["checked_at"]

    pokes = []
    state.indexer.listeners.append(lambda: pokes.append(1))
    os.utime(path, (old + 600, old + 600))
    state.indexer.scan()
    assert pokes, "the indexer tells listeners about changed files"
    assert health.stored(state.db, media_id) == {"status": "unchecked", "changed": True}
    assert media_id in [r["id"] for r in health.candidates(state.db, 100)]

    with state.db.connect() as conn:  # only this file is left to check
        others = [r["id"] for r in conn.execute("SELECT id FROM media WHERE id != ?", (media_id,))]
    for other in others:
        health.store(state.db, other, *_row_stamp(state, other), {**first, "checked_at": 1.0})
    assert asyncio.run(monitor.run_once()) == 1
    again = health.stored(state.db, media_id)
    assert again["status"] == "ok" and again["checked_at"] > first["checked_at"]
    assert health.candidates(state.db, 100) == []


@needs_ffmpeg
def test_a_file_finished_between_scans_is_checked_once_per_change(authed, media_root, monkeypatch):
    """Bugfinder #134: a download that finished after the last scan was stored with the file's own mtime, so it stayed
    a candidate and was checked again every few seconds until the next scan."""
    monkeypatch.setattr(health, "PAUSE_SECONDS", 0)
    state = authed.app.state.cs
    path = clip(media_root / "Films" / "Finishing (2011)" / "Finishing.2011.mkv", seconds=10)
    old = time.time() - 3600
    os.utime(path, (old, old))
    media_id = _media_id(authed, "Films/Finishing (2011)/Finishing.2011.mkv")
    monitor = health.service(state)
    first = asyncio.run(monitor.check_media(media_id))
    with state.db.connect() as conn:  # only this file is left to check
        others = [r["id"] for r in conn.execute("SELECT id FROM media WHERE id != ?", (media_id,))]
    for other in others:
        health.store(state.db, other, *_row_stamp(state, other), {**first, "checked_at": 1.0})
    reads = []
    real_check = health.check
    monkeypatch.setattr(health, "check", lambda *a, **k: reads.append(1) or real_check(*a, **k))

    def run_once():
        return asyncio.run(asyncio.wait_for(monitor.run_once(), RUN_ONCE_GUARD))

    os.utime(path, (old + 600, old + 600))  # the download's last write lands after the scan
    asyncio.run(monitor.check_media(media_id))
    assert health.candidates(state.db, 100) == [], "checked: current until a scan records another change"
    assert health.stored(state.db, media_id)["status"] == "ok"
    assert run_once() == 0 and len(reads) == 1

    state.indexer.scan()  # the scan records the version already checked: no second read
    assert run_once() == 0 and len(reads) == 1
    assert health.candidates(state.db, 100) == [] and health.stored(state.db, media_id)["status"] == "ok"

    os.utime(path, (old + 1200, old + 1200))  # a real change after that is checked again, once
    state.indexer.scan()
    assert run_once() == 1 and len(reads) == 2
    assert health.candidates(state.db, 100) == []


@needs_ffmpeg
def test_a_file_rewritten_after_the_scan_is_never_stamped_with_a_half_written_verdict(authed, media_root, monkeypatch):
    """#951 review M1: a file changed after the scan and written just now was checked half-written and the verdict
    stored under the row's old identity, so it was current: playback-info refused Play until the next scan."""
    from app.routers.media import _resolve

    monkeypatch.setattr(health, "PAUSE_SECONDS", 0)
    state = authed.app.state.cs
    path = clip(media_root / "Films" / "Rewritten (2012)" / "Rewritten.2012.mkv", seconds=10)
    old = time.time() - 3600
    os.utime(path, (old, old))
    media_id = _media_id(authed, "Films/Rewritten (2012)/Rewritten.2012.mkv")
    with state.db.connect() as conn:  # only this file is left to check
        others = [r["id"] for r in conn.execute("SELECT id FROM media WHERE id != ?", (media_id,))]
    for other in others:
        health.store(state.db, other, *_row_stamp(state, other),
                     {"status": "ok", "issues": [], "version": health.VERSION, "checked_at": 1.0})
    path.write_bytes(b"\0" * 4096)  # a new copy being written over it, after the scan: half-written, just now
    reads = []
    real_check = health.check
    monkeypatch.setattr(health, "check", lambda *a, **k: reads.append(1) or real_check(*a, **k))
    monitor = health.service(state)

    def cant_start():
        _path, row = _resolve(state, media_id, scan=True)
        return health.scan_cant_start(row["scan_status"], row["scan_result"])

    assert asyncio.run(asyncio.wait_for(monitor.run_once(), RUN_ONCE_GUARD)) == 0 and reads == [], \
        "the background pass waits for the file's own write to settle"
    assert health.stored(state.db, media_id)["status"] == "unchecked" and not cant_start()

    asyncio.run(monitor.check_media(media_id))  # a requested check reads it anyway: the verdict isn't current
    assert reads == [1] and health.stored(state.db, media_id)["status"] == "unchecked"
    assert not cant_start(), "Play isn't refused on a half-written file's verdict"


def _row_stamp(state, media_id):
    with state.db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id=?", (media_id,)).fetchone()
    return row["rel_path"], row["size"], row["mtime"]


def test_files_still_downloading_or_just_written_are_left_alone(authed, media_root, fake_qbit, monkeypatch):
    monkeypatch.setattr(health, "PAUSE_SECONDS", 0)
    checked = []

    async def fake_check(media_id, **_):
        checked.append(media_id)
        return {}

    state = authed.app.state.cs
    folder = media_root / "Downloading.Film.2024"
    folder.mkdir()
    (folder / "Downloading.Film.2024.mkv").write_bytes(b"\0" * 1024)
    old = time.time() - 3600
    os.utime(folder / "Downloading.Film.2024.mkv", (old, old))
    fake_qbit.torrents["ab" * 20] = {"hash": "ab" * 20, "name": "Downloading.Film.2024", "progress": 0.4,
                                     "content_path": "/downloads/Downloading.Film.2024", "state": "downloading"}
    downloading = _media_id(authed, "Downloading.Film.2024/Downloading.Film.2024.mkv")
    with state.db.connect() as conn:
        rows = conn.execute("SELECT id, mtime FROM media").fetchall()
    fresh = [r["id"] for r in rows if r["mtime"] > time.time() - health.SETTLE_SECONDS]
    monitor = health.service(state)
    monkeypatch.setattr(monitor, "check_media", fake_check)
    asyncio.run(monitor.run_once())
    assert downloading not in checked
    assert not set(fresh) & set(checked), "files written in the last few minutes may still be changing"
    assert downloading in monitor._retry


RUN_ONCE_GUARD = 60  # seconds: a stuck ``run_once`` fails the test with a reason instead of hanging the worker


class _Booted:
    """``time`` as ``health`` sees it, with ``monotonic`` pinned to a host booted ``seconds`` ago."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self) -> float:
        return self.seconds


def test_a_library_file_is_checked_on_a_host_booted_half_a_minute_ago(authed, media_root, fake_qbit, monkeypatch):
    """Day 31: ``torrents_at = 0.0`` meant "never asked qBittorrent", so ``now - 0.0 > 60`` was false for the first
    minute after boot, no download list was read, and every library file waited out its retry."""
    monkeypatch.setattr(health, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(health, "time", _Booted(30.0))
    checked = []

    state = authed.app.state.cs

    async def fake_check(media_id, **_):  # stores a result, as check_media does, so the file is no longer a candidate
        checked.append(media_id)
        health.store(state.db, media_id, *_row_stamp(state, media_id), {"status": "ok", "checked_at": 1.0})
        return {}

    path = media_root / "Films" / "Old (2010)" / "Old.2010.mkv"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\0" * 1024)
    old = time.time() - 3600
    os.utime(path, (old, old))
    old_id = _media_id(authed, "Films/Old (2010)/Old.2010.mkv")
    monitor = health.service(state)
    monkeypatch.setattr(monitor, "check_media", fake_check)

    async def bounded() -> None:  # run_once loops while a file is still a candidate: a fake that stores nothing hangs it
        try:
            await asyncio.wait_for(monitor.run_once(), RUN_ONCE_GUARD)
        except asyncio.TimeoutError:
            pytest.fail(f"run_once did not end in {RUN_ONCE_GUARD} s: a file is still a candidate (checked {checked}); "
                        "the fake check must store a result, as check_media does")

    asyncio.run(bounded())
    assert old_id in checked, "its download state was never asked, so it was put off"


def test_background_checks_wait_while_someone_is_watching(authed):
    state = authed.app.state.cs
    assert health.busy(state) is None
    with state.db.connect() as conn:
        media_id = conn.execute("SELECT id FROM media LIMIT 1").fetchone()
        if media_id is None:
            state.indexer.scan()
            media_id = conn.execute("SELECT id FROM media LIMIT 1").fetchone()
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('admin', ?, 10, 100, ?)", (media_id["id"], time.time()))
    assert health.busy(state) == "someone is watching"


def test_time_limits_grow_with_file_size(tmp_path):
    small, big = tmp_path / "small.mkv", tmp_path / "big.mkv"
    small.write_bytes(b"x")
    with big.open("wb") as f:  # sparse: reported size only
        f.truncate(15 * 1024**3)
    assert health._timeout(small, 30) == 30
    assert health._timeout(big, 30) == 90
    assert health._timeout(tmp_path / "gone.mkv", 30) == 30


# ----- healthy copies first (a bad copy no longer wins Play: bugfinder #156 PR 1a, docs/LIBRARY-HEALTH.md)

FOUR_K = "Show/Show.2019.S01E01.2160p.DV.HDR.mkv"  # the reported one: wrong colours, the biggest, part of a season download
HD = "Show/Show.2019.S01E01.1080p.WEB.mkv"
SD = "Show.2019.S01E01.720p.mkv"


def _files(client, media_root, sizes):
    for rel, size in sizes:
        path = media_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * size)
    client.app.state.cs.indexer.scan()
    return {i["rel_path"]: i["id"] for i in client.get("/api/media").json()["items"]}


def _check(client, media_id, status, duration=None, issues=()):
    db = client.app.state.cs.db
    with db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id=?", (media_id,)).fetchone()
    health.store(db, media_id, row[0], row[1], row[2], {"status": status, "issues": list(issues), "checked_at": time.time(),
                                                         "version": health.VERSION,
                                                         **({"duration": duration} if duration else {})})


def _copies(client, username="admin"):
    from app import watch
    from app.entertainment import Episode, Title

    show = Title(id="tt8100001", kind="series", title="Show", episodes=[Episode(season=1, episode=1, title="Pilot")])
    return watch.local_matches(client.app.state.cs.db, show, watch.target_for(show), username)


def _tv_files(client):
    [show] = client.get("/api/library?kind=series").json()["items"]
    return [f["media"]["rel_path"] for f in show["files"]]


def test_a_bad_4k_with_a_saved_place_no_longer_beats_two_healthy_copies(authed, media_root):
    """The reported state: the 4K copy's check found it bad, the person stopped partway in it, two healthy copies are
    here. Every screen's Play picks a healthy copy (the web's localFor tries a bad one last; the TV plays the biggest
    copy /api/library lists) and starts at the person's place, a few seconds early; an ok check restores the order."""
    from app.routers.playback import CONTINUE_AFTER
    from app.watch import CARRY_EARLY

    ids = _files(authed, media_root, ((FOUR_K, 9000), (HD, 3000), (SD, 1000)))
    _check(authed, ids[FOUR_K], "bad")
    place = CONTINUE_AFTER + 1200
    assert authed.put(f"/api/playback/{ids[FOUR_K]}", json={"position": place, "duration": 2700}).status_code == 204
    # Before: the TV plays the biggest copy /api/library lists, Continue watching opens the copy with the
    # saved place. Neither may be the bad 4K any more.
    assert FOUR_K not in _tv_files(authed) and _tv_files(authed)[-1] == HD, "the TV plays the biggest one listed"
    [card] = authed.get("/api/playback").json()
    assert (card["media"]["id"], card["position"]) == (ids[HD], place - CARRY_EARLY)
    # The healthy copy resumes there (a player asks its own file's place)
    assert authed.get(f"/api/playback/{ids[HD]}").json()["position"] == place - CARRY_EARLY
    found = _copies(authed)
    assert [m["media"]["rel_path"] for m in found] == [HD, SD, FOUR_K]  # healthy first, then by size
    assert [bool(m.get("health_bad")) for m in found] == [False, False, True]
    assert [m["position"] for m in found] == [place - CARRY_EARLY] * 2 + [place], "the healthy copies carry the place"
    # A flaky probe: the repeat check comes out ok, and the normal order is back. Nothing was written.
    _check(authed, ids[FOUR_K], "ok")
    assert [m["media"]["rel_path"] for m in _copies(authed)] == [FOUR_K, HD, SD]
    assert not any(m.get("health_bad") for m in _copies(authed))
    assert _tv_files(authed)[-1] == FOUR_K
    assert authed.get("/api/playback").json()[0]["media"]["id"] == ids[FOUR_K]
    assert authed.get(f"/api/playback/{ids[HD]}").json()["position"] == 0


def test_a_lone_bad_copy_stays_and_plays(authed, media_root):
    from app.routers.playback import CONTINUE_AFTER

    only = _files(authed, media_root, ((FOUR_K, 9000),))[FOUR_K]
    assert authed.put(f"/api/playback/{only}", json={"position": CONTINUE_AFTER + 60, "duration": 2700}).status_code == 204
    _check(authed, only, "bad")
    assert [c["media"]["id"] for c in authed.get("/api/playback").json()] == [only]
    assert _tv_files(authed) == [FOUR_K]
    [copy] = _copies(authed)
    assert copy["health_bad"] is True and copy["position"] == CONTINUE_AFTER + 60


def test_a_healthy_copy_with_its_own_place_keeps_it(authed, media_root):
    """Only a copy without a place of its own takes the bad copy's, and Continue watching lists one card."""
    from app.routers.playback import CONTINUE_AFTER

    ids = _files(authed, media_root, ((FOUR_K, 9000), (HD, 3000)))
    assert authed.put(f"/api/playback/{ids[HD]}", json={"position": CONTINUE_AFTER + 30, "duration": 2700}).status_code == 204
    assert authed.put(f"/api/playback/{ids[FOUR_K]}", json={"position": CONTINUE_AFTER + 900, "duration": 2700}
                      ).status_code == 204
    _check(authed, ids[FOUR_K], "bad")
    assert authed.get(f"/api/playback/{ids[HD]}").json()["position"] == CONTINUE_AFTER + 30
    assert [c["media"]["id"] for c in authed.get("/api/playback").json()] == [ids[HD]]


def test_another_cut_does_not_take_the_place(authed, media_root):
    """Lengths more than 10 % apart: another cut. The healthy copy starts at its own place (none: the start)."""
    from app.routers.playback import CONTINUE_AFTER

    ids = _files(authed, media_root, ((FOUR_K, 9000), (HD, 3000)))
    _check(authed, ids[FOUR_K], "bad", duration=2700)
    _check(authed, ids[HD], "ok", duration=3300)
    assert authed.put(f"/api/playback/{ids[FOUR_K]}", json={"position": CONTINUE_AFTER + 600, "duration": 2700}
                      ).status_code == 204
    assert authed.get(f"/api/playback/{ids[HD]}").json()["position"] == 0
    assert [c["media"]["id"] for c in authed.get("/api/playback").json()] == [ids[FOUR_K]]
    assert _tv_files(authed)[-1] == HD  # still the healthy copy first; its own place


def test_next_episode_tries_a_bad_copy_last(authed, media_root):
    one, bad, good = "Show/Show.2019.S01E01.1080p.WEB.mkv", "Show/Show.2019.S01E02.2160p.DV.HDR.mkv", \
        "Show/Show.2019.S01E02.1080p.WEB.mkv"
    ids = _files(authed, media_root, ((one, 3000), (bad, 9000), (good, 3000)))
    first, four_k, hd = ids[one], ids[bad], ids[good]

    def nxt():
        return authed.get(f"/api/media/{first}/display").json()["next"]["media_id"]

    _check(authed, four_k, "bad")
    assert nxt() == hd
    _check(authed, four_k, "ok")
    _check(authed, hd, "bad")
    assert nxt() == four_k


@pytest.mark.parametrize(("position", "source", "target", "expected"), [
    (1000.0, 2700.0, 2700.0, 995.0),  # same length: the same second, a few seconds early
    (1000.0, 2700.0, 2900.0, 995.0),  # 7 % apart: still the same second
    (1000.0, 2700.0, 2815.0, round(1000 * 2815 / 2700, 3)),  # 4.26 %: a PAL speed-up, scaled
    (1000.0, 2815.0, 2700.0, round(1000 * 2700 / 2815, 3)),  # and back
    (1000.0, 2700.0, 3300.0, None),  # 22 % apart: another cut
    (1000.0, 2700.0, None, 995.0),  # a length not known: the same second
    (3.0, 2700.0, 2700.0, 0.0),
    (0.0, 2700.0, 3300.0, 0.0),
])
def test_carry_place_rule(position, source, target, expected):
    from app.watch import carry_place

    assert carry_place(position, source, target) == expected


def _same(a, b):
    from app.watch import copy_of, same_title

    return same_title(copy_of({"rel_path": a}), copy_of({"rel_path": b}))


def test_edition_words_keep_cuts_apart():
    assert _same("Films/Arrival.2016.1080p.mkv", "Arrival.2016.2160p.DV.mkv")
    assert not _same("Arrival.2016.Extended.1080p.mkv", "Arrival.2016.1080p.mkv")
    assert not _same("Show/Show.2019.S01E01.1080p.mkv", "Show/Show.2019.S01E02.1080p.mkv")
    # a series' extended episode is another cut too
    assert not _same("Show/Show.2019.S01E01.Extended.1080p.mkv", "Show/Show.2019.S01E01.1080p.mkv")
    assert _same("Show/Show.2019.S01E01.Extended.2160p.mkv", "Show.2019.S01E01.EXTENDED.720p.mkv")


@pytest.mark.parametrize(("a", "b", "same"), [
    # the same catalog id on both: the same title, whatever the names say
    ("Arrival.2016.tt2543164.1080p.mkv", "Story.of.Your.Life.tt2543164.2160p.mkv", True),
    # different ids: different titles, even with the same name and year
    ("Show.2019.tt1000001.S01E01.mkv", "Show.2019.tt1000002.S01E01.mkv", False),
    # an id on one side only: the same name and the same year
    ("Show.2019.tt1000001.S01E01.1080p.mkv", "Show.2019.S01E01.720p.mkv", True),
    # a show and its remake with the same name: the years differ
    ("Show.1999.S01E01.1080p.mkv", "Show.2019.S01E01.1080p.mkv", False),
    ("Show.1999.S01E01.1080p.mkv", "Show.2019.tt1000001.S01E01.720p.mkv", False),
    # a year missing on one side: not the same, so nothing swaps
    ("Show.S01E01.1080p.mkv", "Show.2019.S01E01.1080p.mkv", False),
    ("Show/Show.S01E01.1080p.mkv", "Show.S01E01.720p.mkv", False),
    # the show's folder says the year
    ("Show (2019)/Season 1/Show.S01E01.1080p.mkv", "Show.2019.S01E01.720p.mkv", True),
    ("Show (1999)/Season 1/Show.S01E01.1080p.mkv", "Show.2019.S01E01.720p.mkv", False),
])
def test_same_title_by_catalog_id_else_name_and_year(a, b, same):
    assert _same(a, b) is same
    assert _same(b, a) is same


@pytest.mark.parametrize(("bad", "healthy", "swaps"), [
    ("Film.2010.1080p.mkv", "Film.2010.GERMAN.720p.mkv", False),  # unknown never swaps to a known language
    ("Film.2010.GERMAN.2160p.mkv", "Film.2010.GERMAN.DL.1080p.mkv", True),  # the same language
    ("Film.2010.GERMAN.2160p.mkv", "Film.2010.1080p.mkv", False),  # known, the healthy one's unknown
    ("Film.2010.GERMAN.2160p.mkv", "Film.2010.FRENCH.1080p.mkv", False),  # another language
    ("Show.2019.S01E01.iTALiAN.2160p.mkv", "Show.2019.S01E01.MULTi.1080p.mkv", False),
    ("French.Kiss.1995.2160p.mkv", "French.Kiss.1995.1080p.mkv", True),  # a language word in the name is no sound
])
def test_never_swaps_by_itself_to_another_language(bad, healthy, swaps):
    from app.watch import copy_of, may_swap, same_title

    a, b = copy_of({"rel_path": bad}), copy_of({"rel_path": healthy})
    assert same_title(a, b)
    assert may_swap(a, b) is swaps


def test_a_bad_copy_in_another_language_keeps_its_place(authed, media_root):
    """The bad copy is German and the healthy one doesn't say: no screen swaps by itself ("Switch copy" offers it)."""
    from app.routers.playback import CONTINUE_AFTER

    german, plain = "Show/Show.2019.S01E01.GERMAN.2160p.mkv", "Show/Show.2019.S01E01.1080p.WEB.mkv"
    ids = _files(authed, media_root, ((german, 9000), (plain, 3000)))
    _check(authed, ids[german], "bad")
    assert authed.put(f"/api/playback/{ids[german]}", json={"position": CONTINUE_AFTER + 600, "duration": 2700}
                      ).status_code == 204
    assert [c["media"]["id"] for c in authed.get("/api/playback").json()] == [ids[german]]
    assert authed.get(f"/api/playback/{ids[plain]}").json()["position"] == 0
    assert german in _tv_files(authed) and _tv_files(authed)[-1] == german
    found = _copies(authed)
    assert [m["media"]["rel_path"] for m in found] == [german, plain]  # by size, as before
    assert found[0]["health_bad"] is True and not found[0].get("health_behind")


def test_healthier_copies_reads_only_the_title(tmp_path):
    """Continue watching with a bad copy in a library of 2,000 titles: only that title's files are read."""
    import sqlite3

    from app import watch

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("CREATE TABLE media (id INTEGER PRIMARY KEY, root_index INT, rel_path TEXT, kind TEXT, "
                       "size INT, mtime REAL);"
                       "CREATE TABLE media_health (media_id INT, rel_path TEXT, size INT, mtime REAL, status TEXT, "
                       "result TEXT);"
                       "CREATE TABLE user_playback (username TEXT, media_id INT, position REAL, duration REAL, "
                       "updated_at REAL, hidden INT DEFAULT 0);"
                       "CREATE TABLE unused_copies (media_id INT, rel_path TEXT, size INT, mtime REAL, at REAL);"
                       "CREATE TABLE user_tracks (username TEXT, media_id INT, copy_kept REAL, copy_passed REAL);")
    rows = [(i, 0, f"Title {i:04d} {1950 + i % 70}/Title.{i:04d}.{1950 + i % 70}.S01E01.1080p.mkv", "video", 1000, 1.0)
            for i in range(1, 2001)]
    rows.append((2001, 0, "Title 0007 1957/Title.0007.1957.S01E01.2160p.mkv", "video", 9000, 1.0))
    conn.executemany("INSERT INTO media VALUES (?,?,?,?,?,?)", rows)
    conn.execute("INSERT INTO media_health VALUES (2001, ?, 9000, 1.0, 'bad', '{}')", (rows[-1][2],))
    conn.execute("INSERT INTO user_playback VALUES ('a', 2001, 600, 2700, 1, 0)")
    parsed = []
    real = watch.copy_of
    watch_copy_of = lambda row: parsed.append(row["rel_path"]) or real(row)  # noqa: E731
    started = time.perf_counter()
    try:
        watch.copy_of = watch_copy_of
        found = watch.healthier_copies(conn, "a", [2001])
    finally:
        watch.copy_of = real
    took = time.perf_counter() - started
    assert {k: (int(v[0]["id"]), v[1]) for k, v in found.items()} == {2001: (7, 600 - watch.CARRY_EARLY)}
    assert len(parsed) < 20, "only the title's files are parsed, not the library"
    print(f"healthier_copies with 2,000 titles: {took * 1000:.1f} ms, {len(parsed)} names parsed")




def test_switch_copy_offers_the_healthy_copies_at_the_same_second(authed, media_root):
    """Bugfinder #156 1b: the player asks which copies it may switch to. Healthy, same sound, biggest first, each at
    the carried second; never this copy, a bad one, another language or another cut."""
    from app.watch import CARRY_EARLY

    german = "Show/Show.2019.S01E01.GERMAN.1080p.mkv"
    ids = _files(authed, media_root, ((FOUR_K, 9000), (HD, 3000), (SD, 1000), (german, 2000)))
    _check(authed, ids[FOUR_K], "bad", duration=2700)
    _check(authed, ids[HD], "ok", duration=2710)
    got = authed.get(f"/api/playback/{ids[FOUR_K]}/copies?at=600").json()
    assert [c["id"] for c in got["copies"]] == [ids[HD], ids[SD]]
    assert [c["at"] for c in got["copies"]] == [600 - CARRY_EARLY] * 2
    assert got["copies"][0]["media"]["id"] == ids[HD] and got["copies"][0]["name_only"] is False  # the player opens it
    assert got["reasons"] == [] and got["kept"] is False
    # The other way round: a bad copy is never offered; another cut (over 10% longer) isn't either
    assert ids[FOUR_K] not in [c["id"] for c in authed.get(f"/api/playback/{ids[SD]}/copies?at=60").json()["copies"]]
    _check(authed, ids[SD], "ok", duration=3300)
    assert [c["id"] for c in authed.get(f"/api/playback/{ids[HD]}/copies?at=60").json()["copies"]] == []
    # A file nobody can play here, or a nonsense second: an empty answer, never an error
    assert authed.get("/api/playback/999999/copies").json() == {"copies": [], "reasons": [], "kept": False}
    assert [(c["id"], c["at"], c["duration"]) for c in authed.get(f"/api/playback/{ids[FOUR_K]}/copies?at=-5"
                                                                   ).json()["copies"]] == [(ids[HD], 0.0, 2710)]


def test_switch_copy_lists_only_copies_the_member_may_open(authed, media_root, monkeypatch):
    """Review: a member's list leaves out a copy media_access would shut for them (another account's download, or a
    stall's rule), and an id they can't open is a 404, as every per-id route."""
    from app.routers import media
    from tests.test_accounts import create, member

    ids = _files(authed, media_root, ((FOUR_K, 9000), (HD, 3000), (SD, 1000)))
    _check(authed, ids[FOUR_K], "bad", duration=2700)
    _check(authed, ids[HD], "ok", duration=2710)
    create(authed, "sister")
    sister = member(authed, "sister")
    real = media._hidden_from

    async def hide_hd(state, username, media_id, row, **kw):
        return media_id == ids[HD] or await real(state, username, media_id, row, **kw)

    monkeypatch.setattr(media, "_hidden_from", hide_hd)
    assert [c["id"] for c in sister.get(f"/api/playback/{ids[FOUR_K]}/copies?at=600").json()["copies"]] == [ids[SD]]
    assert sister.get(f"/api/playback/{ids[HD]}/copies").status_code == 404
    assert [c["id"] for c in authed.get(f"/api/playback/{ids[FOUR_K]}/copies?at=600").json()["copies"]] == [
        ids[HD], ids[SD]]  # the administrator sees every copy


def test_switch_copy_evidence_no_sound_and_cut_short(authed, media_root, monkeypatch):
    """The server's own evidence: the check found no sound track, or a film >10% shorter than both its catalog runtime
    and its other copy. Theatrical next to extended, or an unknown runtime: never short."""
    from app.routers import playback

    film, other = "Film.2010.1080p.mkv", "Film.2010.720p.mkv"
    ids = _files(authed, media_root, ((film, 3000), (other, 1000)))
    _check(authed, ids[film], "ok", duration=5000, issues=[{"code": "no_audio", "severity": "warning"}])
    _check(authed, ids[other], "ok", duration=6600)
    runtime = {"value": None}

    async def known(state, row):
        return runtime["value"]

    monkeypatch.setattr(playback, "_catalog_runtime", known)
    assert authed.get(f"/api/playback/{ids[film]}/copies").json()["reasons"] == ["no_sound"], "runtime unknown"
    runtime["value"] = 5300.0  # the catalog says this length: another cut beside a longer one, not cut short
    assert "short" not in authed.get(f"/api/playback/{ids[film]}/copies").json()["reasons"]
    runtime["value"] = 6600.0
    assert authed.get(f"/api/playback/{ids[film]}/copies").json()["reasons"] == ["no_sound", "short"]
    assert authed.get(f"/api/playback/{ids[other]}/copies").json()["reasons"] == []


def test_switch_copy_by_show_name_alone_is_offered_not_switched(authed, media_root):
    """An episode named without a year (#177): the same show, season and episode by name is offered, while no second
    show of that name is here; it never takes the bad copy's place by itself (Continue watching keeps the bad one)."""
    bad, good = "Plain/Plain.S01E02.1080p.mkv", "Plain/Plain.S01E02.720p.mkv"
    ids = _files(authed, media_root, ((bad, 3000), (good, 1000)))
    _check(authed, ids[bad], "bad", duration=2700)
    _check(authed, ids[good], "ok", duration=2700)
    got = authed.get(f"/api/playback/{ids[bad]}/copies?at=600").json()["copies"]
    assert [(c["id"], c["name_only"]) for c in got] == [(ids[good], True)]
    assert authed.put(f"/api/playback/{ids[bad]}", json={"position": 600, "duration": 2700}).status_code == 204
    assert [c["media"]["id"] for c in authed.get("/api/playback").json()] == [ids[bad]]
    # Two shows of that name (2003 and 2019): which one is unknown, so nothing is offered
    _files(authed, media_root, (("Plain 2003/Plain.2003.S02E01.mkv", 500), ("Plain 2019/Plain.2019.S03E01.mkv", 500)))
    assert authed.get(f"/api/playback/{ids[bad]}/copies?at=600").json()["copies"] == []


def test_switch_copy_passes_the_old_copy_over_for_that_account_alone(authed, media_root):
    """A copy that plays wrong kept coming back: the check came out ok, yet the 4K plays with wrong colours. Whoever
    presses Switch copy gets the other copy from then on (title page, TV list, Continue watching, at their place);
    another account keeps the usual order; Use again brings the copy back."""
    from app.routers.playback import CONTINUE_AFTER
    from app.watch import CARRY_EARLY
    from tests.test_accounts import create, member

    ids = _files(authed, media_root, ((FOUR_K, 9000), (HD, 3000), (SD, 1000)))
    _check(authed, ids[FOUR_K], "ok")
    place = CONTINUE_AFTER + 1200
    assert authed.put(f"/api/playback/{ids[FOUR_K]}", json={"position": place, "duration": 2700}).status_code == 204
    assert _tv_files(authed)[-1] == FOUR_K and _copies(authed)[0]["media"]["rel_path"] == FOUR_K
    # Before this fix the press only opened the other copy: the next Play opened the 4K again
    assert authed.put(f"/api/playback/{ids[FOUR_K]}/copy-kept", json={"kept": False, "passed": True}).status_code == 204
    assert FOUR_K not in _tv_files(authed) and _tv_files(authed)[-1] == HD
    found = _copies(authed)
    assert [m["media"]["rel_path"] for m in found] == [HD, SD, FOUR_K]
    assert found[-1]["health_behind"] is True and found[0]["position"] == place - CARRY_EARLY
    [card] = authed.get("/api/playback").json()
    assert (card["media"]["id"], card["position"]) == (ids[HD], place - CARRY_EARLY)
    create(authed, "member-a")
    member(authed, "member-a")
    assert [m["media"]["rel_path"] for m in _copies(authed, "member-a")] == [FOUR_K, HD, SD], "theirs alone"
    # Use again: the usual order is back, and the player offers a switch only on fresh evidence
    assert authed.put(f"/api/playback/{ids[FOUR_K]}/copy-kept", json={}).status_code == 204
    assert [m["media"]["rel_path"] for m in _copies(authed)] == [FOUR_K, HD, SD]
    assert _tv_files(authed)[-1] == FOUR_K


def test_a_member_s_pass_shows_use_again_on_the_title_page_and_ends_with_the_file(authed, media_root):
    """Round 2 of #1215: a member who switched away and closed the player still undoes it. The title page reads
    ``passed`` on that copy (the row's Use again, which sends kept), for that account alone; the next episode passes it
    over too; a new file at that path (newer mtime) is not the copy passed over; long id lists read in chunks."""
    import asyncio

    from app import watch
    from app.routers import media
    from tests.test_accounts import create, member

    ids = _files(authed, media_root, ((FOUR_K, 9000), (HD, 3000)))
    create(authed, "member-a")
    other = member(authed, "member-a")
    assert other.put(f"/api/playback/{ids[FOUR_K]}/copy-kept", json={"kept": False, "passed": True}).status_code == 204
    found = _copies(authed, "member-a")
    assert [(m["media"]["rel_path"], bool(m.get("passed"))) for m in found] == [(HD, False), (FOUR_K, True)]
    assert not any(m.get("passed") for m in _copies(authed)), "theirs alone"
    # Next episode (media._healthy_first) takes the other copy for them alone
    cs = authed.app.state.cs
    with cs.db.connect() as conn:
        rows = [dict(conn.execute("SELECT * FROM media WHERE id=?", (ids[r],)).fetchone()) for r in (FOUR_K, HD)]
    after = [(r, 1, [1]) for r in rows]
    picked = asyncio.run(media._healthy_first(cs, after, "member-a"))
    assert [r["rel_path"] for r, _s, _e in picked] == [HD, FOUR_K]
    assert [r["rel_path"] for r, _s, _e in asyncio.run(media._healthy_first(cs, after, "admin"))] == [FOUR_K, HD]
    # Long id lists: every chunk is read (BAD_CHUNK ids at a time, three binds each)
    with cs.db.connect() as conn:
        many = [*range(10**6, 10**6 + 2 * watch.BAD_CHUNK + 5), ids[FOUR_K]]
        assert watch.bad_copies(conn, many, "member-a") == {ids[FOUR_K]}
    # Use again from the title page row
    assert other.put(f"/api/playback/{ids[FOUR_K]}/copy-kept", json={"kept": True}).status_code == 204
    assert [(m["media"]["rel_path"], bool(m.get("passed"))) for m in _copies(authed, "member-a")] == [
        (FOUR_K, False), (HD, False)]
    # A new file landing at the same path (the indexer keeps the row) is another copy: the pass no longer holds
    assert other.put(f"/api/playback/{ids[FOUR_K]}/copy-kept", json={"kept": False, "passed": True}).status_code == 204
    with cs.db.connect() as conn:
        conn.execute("UPDATE media SET mtime = ? WHERE id=?", (10**10, ids[FOUR_K]))
    assert [(m["media"]["rel_path"], bool(m.get("passed"))) for m in _copies(authed, "member-a")] == [
        (FOUR_K, False), (HD, False)]


def test_an_administrators_mark_holds_for_everyone_until_use_again(authed, media_root):
    """"Stop using this copy" on the title page: every account's Play takes another copy while the file is unchanged;
    the copy reads ``unused`` (the row's Use again); a member can't set it; a lone copy still plays."""
    from tests.test_accounts import create, member

    ids = _files(authed, media_root, ((FOUR_K, 9000), (HD, 3000)))
    create(authed, "member-a")
    other = member(authed, "member-a")
    assert other.post(f"/api/caretaker/unused/{ids[FOUR_K]}").status_code == 403
    assert authed.post("/api/caretaker/unused/999999").status_code == 404
    assert authed.post(f"/api/caretaker/unused/{ids[FOUR_K]}").json() == {"media_id": ids[FOUR_K], "unused": True}
    for who in ("admin", "member-a"):
        found = _copies(authed, who)
        assert [(m["media"]["rel_path"], bool(m.get("unused"))) for m in found] == [(HD, False), (FOUR_K, True)]
    assert _tv_files(authed) == [HD]
    # A new file at that path (another size) is another copy: the mark no longer holds
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE media SET size = size + 1 WHERE id=?", (ids[FOUR_K],))
    assert [m["media"]["rel_path"] for m in _copies(authed)] == [FOUR_K, HD]
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE media SET size = size - 1 WHERE id=?", (ids[FOUR_K],))
    assert authed.delete(f"/api/caretaker/unused/{ids[FOUR_K]}").json()["unused"] is False
    assert [m["media"]["rel_path"] for m in _copies(authed)] == [FOUR_K, HD] and _tv_files(authed)[-1] == FOUR_K
    # A lone copy set aside still plays
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("DELETE FROM media WHERE id=?", (ids[HD],))
    assert authed.post(f"/api/caretaker/unused/{ids[FOUR_K]}").status_code == 200
    assert _tv_files(authed) == [FOUR_K] and _copies(authed)[0]["unused"] is True


def test_use_again_is_this_account_s_alone(authed, media_root):
    """"Use again" keeps this copy for this account: ``kept`` reads back, an old row's tracks are untouched, the resume
    read lists no tracks for a row that only keeps the copy, and ``kept: false`` forgets it."""
    ids = _files(authed, media_root, ((FOUR_K, 9000), (HD, 3000)))
    assert authed.put(f"/api/playback/{ids[HD]}/copy-kept", json={}).status_code == 204
    assert authed.get(f"/api/playback/{ids[FOUR_K]}/copies").json()["kept"] is False
    assert authed.get(f"/api/playback/{ids[HD]}/copies").json()["kept"] is True
    assert "tracks" not in authed.get(f"/api/playback/{ids[HD]}").json()
    jp = {"language": "jpn", "title": "Japanese", "commentary": False}
    assert authed.put(f"/api/playback/{ids[HD]}/tracks", json={"audio": jp}).status_code == 204
    assert authed.put(f"/api/playback/{ids[HD]}/copy-kept", json={"kept": False}).status_code == 204
    assert authed.get(f"/api/playback/{ids[HD]}/copies").json()["kept"] is False
    assert authed.get(f"/api/playback/{ids[HD]}").json()["tracks"]["audio"] == jp
    with authed.app.state.cs.db.connect() as conn:
        assert {r[0] for r in conn.execute("SELECT username FROM user_tracks")} == {"admin"}
