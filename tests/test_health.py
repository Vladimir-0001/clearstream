"""Library health: cheap checks of every library file, stored per file and re-run when it changes."""

import asyncio
import os
import shutil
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


def _row_stamp(state, media_id):
    with state.db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id=?", (media_id,)).fetchone()
    return row["rel_path"], row["size"], row["mtime"]


def test_files_still_downloading_or_just_written_are_left_alone(authed, media_root, fake_qbit, monkeypatch):
    monkeypatch.setattr(health, "PAUSE_SECONDS", 0)
    checked = []

    async def fake_check(media_id):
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

    async def fake_check(media_id):  # stores a result, as check_media does, so the file is no longer a candidate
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
