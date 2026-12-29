"""Day 9, server quality team (docs/STREAMING.md "Day 9: server").

1. Native VOD (Apple's own player) gets ``quality=low`` of a film ``auto`` copies. Before, it answered ``LOW_NO_VOD``. The
   session holds one GPU session for its life (``gpu.Hold``, ``transcode.hold_encode``), counted in
   ``max_hls_encodes``. Its runs (each seek) use that session and never the CPU, and it is freed when the session ends.
2. A ``low`` session the GPU couldn't convert says ``X-Clearstream-Quality: auto`` on its 422/404 answers, so the player
   asks for ``auto`` at once instead of retrying ``low`` behind a "Reconnecting…". The 10-minute failure mark is kept
   in SQLite too.
3. The ``quality`` player report (stepped_down, stepped_up, low_failed; ``kbps``), and ``served_bytes`` /
   ``served_seconds`` in native VOD's ``/stats``.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode, vod
from app.routers import media
from tests.test_d8_review_b import runs  # noqa: F401 - shared fixture
from tests.test_d8_server import CONVERT, COPY, nvenc  # noqa: F401 - shared fixture
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

# A native VOD run: writes its init section and the fragment it was started at (vod inserts -start_number), then
# keeps running like an encoder ahead of the player.
_VOD_RUN = """
import pathlib, sys, time
a = sys.argv
d = pathlib.Path(a[-1]).parent
n = int(a[a.index("-start_number") + 1]) if "-start_number" in a else 0
(d / "init.mp4").write_bytes(b"init")
(d / f"seg{n:05d}.m4s").write_bytes(b"media")
time.sleep(30)
"""
_GPU_FAILS = "import sys; sys.stderr.write('Invalid data found when processing input\\n'); sys.exit(1)"


class _VodRuns(list):
    """Native VOD runs as started: (encoder, the plan's quality). ``fail``: every run exits before output."""
    fail = False


@pytest.fixture
def vod_runs(monkeypatch) -> _VodRuns:
    seen = _VodRuns()

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, *,
                  encoder: str = gpu.CPU, **_k: Any) -> list[str]:
        seen.append((encoder, transcode.quality(info)))
        script = _GPU_FAILS if seen.fail else _VOD_RUN
        return [sys.executable, "-c", script, "-f", "hls", "-hls_time", "6", "-hls_segment_filename", "x",
                str(directory / "index.m3u8")]

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    return seen


def _low_vod(client, mid: int, *, client_id: str = "", **params: Any) -> dict[str, Any]:
    headers = {"X-Clearstream-Client-Id": client_id} if client_id else {}
    return client.get(f"/api/media/{mid}/hls", params={"quality": "low", "native_vod": "true", **params},
                      headers=headers).json()


def _fragment(client, body: dict[str, Any], index: int, **headers: str):
    token = vod._sessions[body["session"]].token
    return client.get(f"/api/media/hls/{body['session']}/seg{index:05d}.m4s", params={"playback_token": token},
                      headers=headers)


# ----- 1. native VOD low of a copied film, on a GPU session held for the session's life


def test_a_hold_is_one_gpu_session_lent_to_one_run_at_a_time(monkeypatch, nvenc) -> None:  # noqa: F811
    held = gpu.hold()
    assert held is not None and gpu._active == 1
    assert gpu.claim(gpu.CUDA, held) and gpu._active == 1, "a run uses the hold, no session of its own"
    assert not gpu.claim(gpu.NVENC, held), "one run at a time"
    gpu.release(gpu.CUDA, held)
    assert gpu._active == 1 and not held.busy, "the session stays held between runs (a seek)"
    held.release(), held.release()
    assert gpu._active == 0, "freed once"
    monkeypatch.setattr(gpu, "_active", gpu.max_sessions())
    assert gpu.hold() is None, "every session in use"
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False))
    assert gpu.hold() is None, "no NVENC"


def test_native_vod_offers_low_of_a_copied_film_and_refuses_it_only_for_want_of_a_gpu(monkeypatch,
                                                                                    nvenc) -> None:  # noqa: F811
    assert transcode.low_refused(COPY, event=False) is None, "before: LOW_NO_VOD"
    assert transcode.hold_encode("other") is not None and transcode.encodes_in_use() == 1
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 1)  # day 19: after the hold (one slot keeps it back)
    assert transcode.low_refused(COPY, event=False) == transcode.LOW_BUSY, "every re-encode in use"
    assert transcode.hold_encode("third") is None and gpu._active == 1, "nothing taken past the cap"
    transcode.drop_hold("other")
    assert gpu._active == 0 and transcode.encodes_in_use() == 0
    monkeypatch.setattr(gpu, "_active", gpu.max_sessions())
    assert transcode.low_refused(COPY, event=False) == transcode.LOW_GPU_BUSY  # day 12 (was LOW_NO_GPU)
    monkeypatch.setattr(gpu, "_active", 0)
    transcode.low_failed("/films/a.mkv")
    assert transcode.low_refused(COPY, event=False, path="/films/a.mkv") == transcode.LOW_GPU_FAILED
    assert transcode.low_refused(CONVERT, event=False) is None


def test_held_vod_sessions_count_against_the_event_encode_cap(monkeypatch, nvenc) -> None:  # noqa: F811
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    # Day 10: hold_encode keeps the last slot (tests/test_d10_server.py), so the second hold is taken directly.
    transcode._gpu_holds.update({"vod-1": gpu.hold(), "vod-2": gpu.hold()})
    with pytest.raises(transcode.TranscodeBusy):
        transcode._room_victim(encode=True, account="rowan", signin="tv")
    assert transcode._room_victim(encode=False, account="rowan", signin="tv") is None, "a copy still starts"
    assert not transcode.encode_fits("rowan", "tv"), "event low is refused too (LOW_BUSY)"


def test_route_native_vod_low_of_a_copied_film_holds_one_gpu_session_for_its_life(mkv_client, vod_runs,  # noqa: F811
                                                                                 nvenc, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(vod, "_movie_timestamps", lambda _init, media, _offset: media)  # the fake's b"media"
    body = _low_vod(client, mid, start=600)
    assert body["timeline"] == "vod" and body["quality"] == "low" and "quality_reason" not in body, body
    movie = vod._sessions[body["session"]]
    assert movie.info[transcode.GPU_ONLY] and movie.boundaries[1] == vod.SEGMENT_SECONDS, "the fixed 6 s grid"
    assert gpu._active == 1 and transcode.encodes_in_use() == 1, "held from the start, before any run"
    # Day 9 review: 98, where the first run starts (OTHER_BACK, 2, before 600 s = fragment 100: the test client is no
    # Apple media engine; 12-28: Apple's goes START_BACK, 3); the fake encoder writes
    # only that one, so asking for 100 waited out WORK_TIMEOUT (90 s) and its answer went unchecked.
    assert _fragment(client, body, 98).status_code == 200
    assert vod_runs[-1] == (gpu.CUDA, "low") and gpu._active == 1, "the first run uses the held session"
    assert _fragment(client, body, 150).status_code == 200  # a seek: a new run
    assert len(vod_runs) == 2 and vod_runs[-1] == (gpu.CUDA, "low") and gpu._active == 1, vod_runs
    assert movie.run is not None and movie.run.start == 150
    assert all(encoder != gpu.CPU for encoder, _q in vod_runs)
    assert client.get(f"/api/media/hls/{body['session']}/stats").json()["quality"] == "low"
    client.delete(f"/api/media/hls/{body['session']}")
    assert gpu._active == 0 and transcode.encodes_in_use() == 0 and not transcode._gpu_holds, "freed at the end"


def test_route_a_session_replaced_for_the_account_s_share_hands_its_hold_on(mkv_client, vod_runs,  # noqa: F811
                                                                          nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    # Distinct client_ids represent distinct tabs/screens (same client_id or legacy same-media supersedes its own ghost).
    first = _low_vod(client, mid, client_id="screen-one-1111")
    second = _low_vod(client, mid, start=300, client_id="screen-two-2222")
    assert gpu._active == 2 and set(transcode._gpu_holds) == {first["session"], second["session"]}
    third = _low_vod(client, mid, start=900, client_id="screen-three-333")  # past the account's two screens: one of them is replaced
    assert third["quality"] == "low" and len(vod._sessions) == 2
    assert gpu._active == 2 and set(transcode._gpu_holds) == set(vod._sessions), "handed on, never a third"
    for sid in list(vod._sessions):
        client.delete(f"/api/media/hls/{sid}")
    assert gpu._active == 0 and not transcode._gpu_holds


def test_route_native_vod_low_with_no_gpu_session_left_to_hold_plays_the_copy(mkv_client, vod_runs, monkeypatch,  # noqa: F811
                                                                              nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "hold_encode", lambda _sid: None)  # another start took it after low_refused
    body = _low_vod(client, mid)
    assert body["quality"] == "auto" and body["quality_reason"] == transcode.LOW_BUSY, body
    movie = vod._sessions[body["session"]]
    assert transcode.quality(movie.info) == "auto" and transcode.GPU_ONLY not in movie.info and gpu._active == 0


# ----- 2. X-Clearstream-Quality: auto when the GPU couldn't convert a low


def test_route_a_vod_low_the_gpu_cannot_convert_tells_the_player_to_play_auto(mkv_client, vod_runs,  # noqa: F811
                                                                              nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    vod_runs.fail = True
    body = _low_vod(client, mid)
    answer = _fragment(client, body, 0)
    assert answer.status_code == 422 and answer.headers.get("x-clearstream-quality") == "auto", answer.headers
    assert {encoder for encoder, _q in vod_runs} == {gpu.CUDA, gpu.NVENC}, "never the CPU"
    token = vod._sessions[body["session"]].token
    stats = client.get(f"/api/media/hls/{body['session']}/stats")
    assert stats.status_code == 404 and stats.headers.get("x-clearstream-quality") == "auto"
    playlist = client.get(body["playlist"])
    assert playlist.status_code == 404 and playlist.headers.get("x-clearstream-quality") == "auto"
    again = _low_vod(client, mid)
    assert again["quality"] == "auto" and again["quality_reason"] == transcode.LOW_GPU_FAILED
    assert token and gpu._active == 0 and not transcode._gpu_holds, "the failed session's hold is freed at once"
    later = client.get(f"/api/media/hls/{body['session']}/seg00120.m4s", params={"playback_token": token})
    assert later.status_code in (404, 422) and len(vod_runs) == 8, "and no new run starts for it"


def test_route_a_vod_low_whose_gpu_went_away_answers_play_auto_not_500(mkv_client, vod_runs, monkeypatch,  # noqa: F811
                                                                       nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    body = _low_vod(client, mid)
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False, reason="switched off after 3 failed GPU starts"))
    answer = _fragment(client, body, 40)
    assert answer.status_code == 422 and answer.headers.get("x-clearstream-quality") == "auto"
    assert vod_runs == [], "no run started, on the CPU or anywhere"


def test_route_an_event_low_the_gpu_cannot_convert_tells_the_player_to_play_auto(mkv_client, runs,  # noqa: F811
                                                                                 nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    runs.fail_encodes = True
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "low"
    playlist = client.get(body["playlist"])
    assert playlist.status_code == 422 and playlist.headers.get("x-clearstream-quality") == "auto", "before: none"
    stats = client.get(f"/api/media/hls/{body['session']}/stats")
    assert stats.status_code == 404 and stats.headers.get("x-clearstream-quality") == "auto"
    # an auto session that can't be converted keeps today's answers: no quality hint
    plain = client.get(f"/api/media/{mid}/hls", params={"force": "true"}).json()
    failed = client.get(plain["playlist"])
    assert failed.status_code == 422 and "x-clearstream-quality" not in failed.headers


@pytest.mark.anyio
async def test_the_gpu_failure_mark_is_kept_across_a_restart(anyio_backend, tmp_path: Path, monkeypatch,
                                                             nvenc) -> None:  # noqa: F811
    from app.db import Database

    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    transcode.use_db(db)
    try:
        transcode.low_failed("/films/a.mkv")
        await asyncio.sleep(0)
        deadline = time.monotonic() + 10
        while transcode._db is db:
            with db.connect() as conn:
                if conn.execute("SELECT 1 FROM probe_cache WHERE cache_key LIKE '%low-failed%'").fetchone():
                    break
            assert time.monotonic() < deadline, "the mark was never stored"
            await asyncio.sleep(0.05)
        transcode._low_failed.clear()  # a restart
        assert transcode.low_refused(COPY, path="/films/a.mkv") is None
        await asyncio.to_thread(transcode.load_low_failed, "/films/a.mkv")
        assert transcode.low_refused(COPY, path="/films/a.mkv") == transcode.LOW_GPU_FAILED, "before: forgotten"
        transcode._store_low_failed("/films/b.mkv", time.time() - transcode.LOW_FAILED_SECONDS - 1)
        transcode.load_low_failed("/films/b.mkv")
        assert transcode.low_refused(COPY, path="/films/b.mkv") is None, "an old mark has run out"
    finally:
        transcode.use_db(None)


# ----- 3. the quality report, and served bytes in native VOD's /stats


QUALITY = {"event": "quality", "quality": "stepped_down", "mode": "remux", "engine": "native", "native": True,
           "position": 812.4, "kbps": 1800, "reason": "slow_link"}


def test_the_quality_report_is_bounded_logged_and_rate_limited(mkv_client, monkeypatch, caplog) -> None:  # noqa: F811
    client, mid = mkv_client
    url = f"/api/media/{mid}/diagnostic"
    with caplog.at_level(logging.INFO, logger="app.routers.media"):
        assert client.post(url, json=QUALITY).status_code == 204, "before: 422, an unknown event"
        assert client.post(url, json=QUALITY | {"quality": "low_failed", "reason": "gpu"}).status_code == 204
    levels = [(r.levelno, r.__dict__.get("diag_quality")) for r in caplog.records if r.msg == "player diagnostic"]
    assert levels == [(logging.INFO, "stepped_down"), (logging.WARNING, "low_failed")], levels
    assert caplog.records[0].__dict__["diag_kbps"] == 1800
    for bad in ({"quality": None}, {"quality": "sideways"}, {"kbps": -1}, {"kbps": 10_000_001},
                {"reason": "x" * 41}):
        assert client.post(url, json=QUALITY | bad).status_code == 422, bad
    assert client.post(url, json={"event": "start", "quality": "stepped_up"}).status_code == 422, "only with quality"
    monkeypatch.setattr(media, "DIAGNOSTICS_PER_MINUTE", 3)
    client.app.state.cs._diagnostics_limiter = None
    answers = [client.post(url, json=QUALITY).status_code for _ in range(4)]
    assert answers == [204, 204, 204, 429], answers


def test_native_vod_stats_count_the_bytes_and_seconds_sent(mkv_client, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    body = client.get(f"/api/media/{mid}/hls", params={"native_vod": "true"}).json()
    sid = body["session"]
    movie = vod._sessions[sid]
    for index in (0, 1):
        vod._cache[(sid, index)] = (b"i" * 100, b"m" * 1000)  # as a run would have left them
    assert client.get(f"/api/media/hls/{sid}/stats").json()["served_bytes"] == 0
    _fragment(client, body, 0)
    client.get(f"/api/media/hls/{sid}/init00001.mp4", params={"playback_token": movie.token})
    _fragment(client, body, 1, range="bytes=0-399")
    stats = client.get(f"/api/media/hls/{sid}/stats").json()
    assert stats["served_bytes"] == 1000 + 100 + 400, "before: no such field"
    expected = movie.boundaries[2] - movie.boundaries[0]
    assert stats["served_seconds"] == pytest.approx(expected, abs=0.001)
