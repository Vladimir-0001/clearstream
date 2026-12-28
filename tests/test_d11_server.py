"""Day 11, server team (docs/GPU-ENCODING.md "Day 11: a per-film skip-cuda mark", docs/STREAMING.md "Day 11: server",
docs/SECURITY.md "Day 11: server").

1. A per-film skip-cuda mark: a film whose ``cuda`` run lost its picture (the day-10 watchdog) starts on ``nvenc``
   next time (``transcode.encoders``, the progressive stream too), from memory and, after a restart, from SQLite.
2. A phone whose paused native-VOD ``low`` was parked to give its slot to another screen's re-encode hears why on its
   next ``low`` (``LOW_PARKED``, code "parked"), while that screen still converts; every refused ``low`` now has a
   ``quality_code`` beside its words.
3. A sign-out with the old (pre-move) plain cookie during the move's grace, or before the new token was first seen,
   ends the moved session too (``AuthService.destroy_session``); past the grace it ends nothing.
4. Dismiss and restore on Continue watching wait out a stall as the resume save does (``playback.SAVE_WAIT_MS``) and
   answer the save's 503 with the disk-busy words, not a 500 after the pool's 5 s.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import gpu, security, transcode, vod
from app.db import Database
from app.routers import playback
from tests.test_d7_stall import hold_write_lock
from tests.test_d8_server import COPY, _held, fake_hls, nvenc  # noqa: F401 - shared fixtures
from tests.test_d10_server import _LOSES_PICTURE, _PLAYS, _conversion, _until, _vod
from tests.test_security_d9 import HOST, HTTPS, PLAIN, _ask
from tests.test_security_d10 import _moved, _who
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

H264 = {"copy_video": False, "video": {"codec": "h264", "pix_fmt": "yuv420p"}}  # auto converts it, cuda can decode


# ----- 1. a per-film skip-cuda mark


@pytest.mark.anyio
async def test_a_lost_picture_marks_the_film_and_its_next_start_skips_cuda(anyio_backend, tmp_path: Path,
                                                                          monkeypatch, nvenc) -> None:  # noqa: F811
    monkeypatch.setattr(transcode, "_db", None)
    film = tmp_path / "film.mkv"
    assert await transcode.encoders(H264, film) == [gpu.CUDA, gpu.NVENC, gpu.CPU]
    proc, started = _conversion(tmp_path, [gpu.CUDA, gpu.NVENC, gpu.CPU])
    proc._picture_out = lambda: transcode.mark_cuda_lost(film)  # as start_hls and vod._start pass it
    await proc.start()
    try:
        await _until(lambda: started == [gpu.CUDA, gpu.NVENC])
    finally:
        proc.kill()
        await proc.wait()
    assert transcode.skips_cuda(film), "before: nothing remembered, the next start failed on cuda again"
    assert await transcode.encoders(H264, film) == [gpu.NVENC, gpu.CPU]
    assert await transcode.encoders(transcode.low_plan(COPY), film) == [gpu.NVENC], "a GPU-only low: nvenc alone"
    assert await transcode.encoders(H264, tmp_path / "other.mkv") == [gpu.CUDA, gpu.NVENC, gpu.CPU], "only this film"
    assert gpu._failures == 0 and gpu.status()["encode"], "not counted against the GPU"
    # The mark lasts CUDA_LOST_SECONDS.
    transcode._cuda_lost[str(film)] -= transcode.CUDA_LOST_SECONDS + 1
    assert not transcode.skips_cuda(film) and await transcode.encoders(H264, film) == [gpu.CUDA, gpu.NVENC, gpu.CPU]


@pytest.mark.anyio
async def test_the_mark_is_kept_in_sqlite_and_read_once_per_film(anyio_backend, tmp_path: Path, monkeypatch) -> None:
    db = Database(tmp_path / "state.db")
    db.initialize()
    monkeypatch.setattr(transcode, "_db", db)
    film, old = tmp_path / "film.mkv", tmp_path / "old.mkv"
    transcode.mark_cuda_lost(film)
    key = transcode._cuda_lost_key(film)

    def stored() -> Any:
        with db.connect() as conn:
            return conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (key,)).fetchone()

    await _until(lambda: stored() is not None)  # written off the event loop
    with db.connect() as conn:  # a mark from 31 days ago
        conn.execute("INSERT INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                     (transcode._cuda_lost_key(old), json.dumps({"at": time.time() - 31 * 86400}), 0))
    transcode._cuda_lost.clear()  # a restart: nothing in memory
    assert not transcode.skips_cuda(film)
    transcode.load_cuda_lost(film), transcode.load_cuda_lost(old)
    assert transcode.skips_cuda(film), "before: no stored mark, the first start after a restart failed on cuda"
    assert not transcode.skips_cuda(old), "an expired mark is not brought back"
    reads: list[str] = []
    monkeypatch.setattr(db, "connect", lambda: reads.append("read") or pytest.fail("read twice"))
    transcode.load_cuda_lost(old)
    assert reads == [], "read once per film per process"


def test_route_the_restart_after_a_lost_picture_goes_straight_to_nvenc(mkv_client, monkeypatch,  # noqa: F811
                                                                       nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    started: list[str] = []

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, *,
                  encoder: str = gpu.CPU, **_k: Any) -> list[str]:
        started.append(encoder)
        if encoder == gpu.CUDA:  # writes two segments, then the decoder runs out of surfaces
            return [sys.executable, "-c", _LOSES_PICTURE, str(directory), "1", "400"]
        return [sys.executable, "-c", _PLAYS, str(directory)]

    monkeypatch.setattr(transcode, "hls_args", fake_args)

    def play() -> str:
        return client.get(f"/api/media/{mid}/hls", params={"force": "true", "start": 60}).json()["session"]

    sid = play()
    deadline = time.monotonic() + 10
    while client.get(f"/api/media/hls/{sid}/stats").status_code == 200:  # the watchdog ends it (day 10)
        assert time.monotonic() < deadline
        time.sleep(0.1)
    client.delete(f"/api/media/hls/{sid}")
    assert started == [gpu.CUDA]
    # The player starts again where it was: before, cuda once more (and its picture lost again), then nvenc.
    sid = play()
    assert started == [gpu.CUDA, gpu.NVENC], started
    client.delete(f"/api/media/hls/{sid}")
    # After a restart (memory forgotten) the stored mark is read by the route before the start.
    deadline = time.monotonic() + 5
    while not _stored(client, transcode._cuda_lost_key(next(iter(transcode._cuda_lost)))):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    transcode._cuda_lost.clear(), transcode._cuda_checked.clear()
    sid = play()
    assert started == [gpu.CUDA, gpu.NVENC, gpu.NVENC], started
    client.delete(f"/api/media/hls/{sid}")


def _stored(client: TestClient, key: str) -> bool:
    with client.app.state.cs.db.connect() as conn:
        return conn.execute("SELECT 1 FROM probe_cache WHERE cache_key=?", (key,)).fetchone() is not None


@pytest.mark.anyio
async def test_a_stalled_mark_read_costs_the_start_at_most_its_wait(anyio_backend, tmp_path: Path,
                                                                    monkeypatch) -> None:
    from app.routers import media

    monkeypatch.setattr(media, "CUDA_MARK_WAIT", 0.2)
    stuck = time.sleep  # the read runs in a worker thread, where a blocking wait is what a stalled disk does
    monkeypatch.setattr(transcode, "load_cuda_lost", lambda _p: stuck(1.0))

    class State:
        db = None

    started = time.monotonic()
    await media._cuda_mark(State(), tmp_path / "film.mkv")  # type: ignore[arg-type]
    assert time.monotonic() - started < 0.8


# ----- 2. a phone whose low was parked for another screen is told why


def _signin(client: TestClient) -> str:
    return hashlib.sha256(client.cookies.get(PLAIN).encode()).hexdigest()


@pytest.mark.anyio
async def test_a_paused_low_parked_for_a_re_encode_is_recorded_for_its_screen(anyio_backend, tmp_path: Path,
                                                                             monkeypatch, nvenc) -> None:  # noqa: F811
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    _held("marlo", "tv2")
    phone = _vod(tmp_path, paused=True, account="ellis", owner="phone")
    phone.media_id = 7
    await transcode._make_room(encode=True, account="dad", signin="tv")  # the TV's required re-encode
    assert vod.parked(phone.id) is not None, "parked for the TV (day 9 review)"
    tv = _held("dad", "tv")  # the TV's conversion runs
    # Day 12: a busy GPU's reason is LOW_GPU_BUSY (was LOW_NO_GPU while NVENC works).
    for reason in (transcode.LOW_BUSY, transcode.LOW_KEPT, transcode.LOW_GPU_BUSY):
        assert transcode.screen_reason(reason, "phone", 7) == transcode.LOW_PARKED, "before: no such reason"
    assert transcode.screen_reason(transcode.LOW_GPU_FAILED, "phone", 7) == transcode.LOW_GPU_FAILED, "that decides"
    assert transcode.screen_reason(transcode.LOW_KEPT, "phone", 8) == transcode.LOW_KEPT, "another film: not this"
    assert transcode.screen_reason(transcode.LOW_KEPT, "tablet", 7) == transcode.LOW_KEPT, "only the parked screen"
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False, reason="test"))
    assert transcode.screen_reason(transcode.LOW_NO_GPU, "phone", 7) == transcode.LOW_NO_GPU, "no GPU at all decides"
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))
    tv.encoding = False  # the TV's re-encode is over: the slot went elsewhere since, or is free
    assert transcode.screen_reason(transcode.LOW_KEPT, "phone", 7) == transcode.LOW_KEPT
    assert len(transcode.LOW_PARKED) <= transcode.TEXT_MAX
    assert set(transcode.LOW_CODES.values()) == {"busy", "kept", "parked", "no_gpu", "no_picture", "no_vod",
                                                 "gpu_failed", "not_lower",  # not_lower: day 11 follow-up
                                                 "gpu_busy", "gpu_off",  # day 12
                                                 "gpu_size",  # day 12 follow-up
                                                 "cpu_busy",  # day 18 (tests/test_d18_server.py)
                                                 "uplink_busy", "step_down"}  # #256 steps (test_256_quality_steps.py)


def test_route_the_parked_phone_s_next_low_says_why_with_a_code(mkv_client, fake_hls, monkeypatch,  # noqa: F811
                                                                nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    _held("quill", "tv")  # the TV's re-encode that took the phone's slot
    transcode.low_parked(_signin(client), "tv", mid)  # as _make_room records it
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "auto" and body["quality_reason"] == transcode.LOW_PARKED, "before: LOW_KEPT"
    assert body["quality_code"] == "parked"
    client.delete(f"/api/media/hls/{body['session']}")
    # The TV stops: the phone's next low plays low, and nothing is left to explain.
    transcode._hls.pop("quill-tv")
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "low" and "quality_reason" not in body and "quality_code" not in body
    assert _signin(client) not in transcode._low_parked
    client.delete(f"/api/media/hls/{body['session']}")
    # Another screen's refusal keeps its own words, now with their code.
    _held("marlo", "tv")
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality_reason"] == transcode.LOW_KEPT and body["quality_code"] == "kept"


# ----- 3. a sign-out with the old cookie during the move's grace


def _sign_out(app: Any, cookie: str) -> int:
    me = _ask(app, "/api/auth/session", cookie).json()
    return _ask(app, "/api/auth/logout", cookie, method="POST", Origin=HTTPS,
                X_CSRF_Token=me["csrf_token"]).status_code


def test_a_sign_out_with_the_old_cookie_in_the_grace_ends_the_moved_session(authed) -> None:
    old, new, _ = _moved(authed)  # e.g. a second tab, or a request already under way, still on the old cookie
    assert _who(authed.app, f"{HOST}={new}") == "admin"
    assert _sign_out(authed.app, f"{PLAIN}={old}") == 204
    assert _who(authed.app, f"{HOST}={new}") is None, "before: the moved session stayed signed in"
    assert authed.app.state.cs.auth.get_session(new) is None


def test_a_sign_out_with_the_old_cookie_before_the_new_one_is_seen_ends_it(authed, monkeypatch) -> None:
    monkeypatch.setattr(security, "MOVE_GRACE_SECONDS", 0.0)  # long after the move; its answer was lost
    old, new, _ = _moved(authed)
    assert _sign_out(authed.app, f"{PLAIN}={old}") == 204
    assert authed.app.state.cs.auth.get_session(new) is None, "before: signed in under the new token"


def test_past_the_grace_the_old_cookie_signs_nobody_out(authed) -> None:
    """L1: once the new token was seen and the grace is over, the old value is a toss: it signs nobody in, and a
    direct ``destroy_session`` with it (the route can't be reached: 401) ends nothing either."""
    old, new, _ = _moved(authed)
    assert _who(authed.app, f"{HOST}={new}") == "admin"
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE sessions SET moved_at = moved_at - ?", (security.MOVE_GRACE_SECONDS + 1,))
    me = _ask(authed.app, "/api/auth/session", f"{PLAIN}={old}").json()
    assert me["authenticated"] is False
    authed.app.state.cs.auth.destroy_session(old)
    assert _who(authed.app, f"{HOST}={new}") == "admin", "the owner's browser stays signed in"
    # A plain sign-out of an unmoved session is unchanged.
    authed.app.state.cs.auth.destroy_session(new)
    assert authed.app.state.cs.auth.get_session(new) is None


# ----- 4. dismiss and restore during a disk stall


def _a_resume_point(client: TestClient) -> tuple[str, int]:
    client.app.state.cs.indexer.scan()
    mid = client.get("/api/media?kind=video").json()["items"][0]["id"]
    assert client.put(f"/api/playback/{mid}", json={"position": 600, "duration": 3600}).status_code == 204
    return f"/api/playback/{mid}", mid


def _hidden(client: TestClient, mid: int) -> int:
    with client.app.state.cs.db.connect() as conn:
        return int(conn.execute("SELECT hidden FROM user_playback WHERE media_id=?", (mid,)).fetchone()[0])


@pytest.mark.parametrize("change", ["dismiss", "restore"])
def test_dismiss_and_restore_in_a_stall_answer_the_disk_busy_503(authed: TestClient, monkeypatch,
                                                                 caplog: pytest.LogCaptureFixture,
                                                                 change: str) -> None:
    path, mid = _a_resume_point(authed)
    if change == "restore":
        assert authed.delete(path).status_code == 204 and _hidden(authed, mid) == 1
    send = (lambda: authed.delete(path)) if change == "dismiss" else (lambda: authed.post(f"{path}/restore"))
    monkeypatch.setattr(playback, "SAVE_WAIT_MS", 300)
    holder = hold_write_lock(authed, 1.5)
    caplog.set_level(logging.WARNING)
    started = time.monotonic()
    resp = send()
    took = time.monotonic() - started
    holder.join()
    # Before: the pool's own 5 s wait (here it outlasted the 1.5 s holder: 204), and past 5 s a 500 with a traceback.
    assert resp.status_code == 503, (resp.status_code, took)
    assert resp.headers["Retry-After"] == "5"
    body = resp.json()
    assert body["detail"] == "Your library is busy writing to its disk. Try again in a moment."
    assert body["reason"] == "disk" and body["retry_after"] == 5 and "request_id" in body
    assert 0.25 < took < 1.4, took
    warned = [r for r in caplog.records if r.getMessage() == "continue-watching change not saved: the database stayed busy"]
    assert len(warned) == 1 and warned[0].exc_info is None
    assert _hidden(authed, mid) == (1 if change == "restore" else 0), "nothing changed"
    assert send().status_code == 204, "the app's retry once the disk catches up"
    assert _hidden(authed, mid) == (0 if change == "restore" else 1)


def test_dismiss_waits_out_a_lock_held_for_less_than_its_budget(authed: TestClient, monkeypatch) -> None:
    path, mid = _a_resume_point(authed)
    monkeypatch.setattr(playback, "SAVE_WAIT_MS", 8000)  # longer than the pool's 5 s
    holder = hold_write_lock(authed, 5.5)
    started = time.monotonic()
    resp = authed.delete(path)
    took = time.monotonic() - started
    holder.join()
    assert resp.status_code == 204, "before: database is locked after the pool's 5 s (a 500)"
    assert 5.0 < took < 7.5, took
    assert _hidden(authed, mid) == 1


def test_another_database_error_in_dismiss_is_still_a_server_error(authed: TestClient, monkeypatch) -> None:
    import sqlite3
    from contextlib import contextmanager

    path, _mid = _a_resume_point(authed)
    db = authed.app.state.cs.db
    real = db.connect

    class Broken:
        def __init__(self, conn: Any) -> None:
            self.conn = conn

        def execute(self, sql: str, *args: Any) -> Any:
            if sql.startswith("UPDATE user_playback"):
                raise sqlite3.OperationalError("disk I/O error")
            return self.conn.execute(sql, *args)

    @contextmanager
    def connect():  # type: ignore[no-untyped-def]
        with real() as conn:
            yield Broken(conn)

    monkeypatch.setattr(db, "connect", connect)
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        authed.delete(path)
