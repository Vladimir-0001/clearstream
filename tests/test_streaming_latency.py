"""Playback start latency and event-session robustness (docs/PLAYBACK-LATENCY.md, live audit round 2)."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import transcode
from tests.test_transcode import _FAKE_HLS, mkv_client  # noqa: F401 - fixture

# An encoder that writes 0..N segments, then keeps running.
_MANY = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
lines = ["#EXTM3U", '#EXT-X-MAP:URI="init.mp4"']
for i in range(6):
    (d / f"seg{i:05d}.m4s").write_bytes(b"segment-%d" % i)
    lines += ["#EXTINF:2.0,", f"seg{i:05d}.m4s"]
(d / "index.m3u8").write_text("\\n".join(lines) + "\\n")
time.sleep(30)
"""


def _start(client: TestClient, mid: int, monkeypatch: pytest.MonkeyPatch, script: str) -> dict[str, str]:
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", script, str(_a[-1])])
    return client.get(f"/api/media/{mid}/hls").json()


def test_segment_below_prune_floor_is_gone_at_once(mkv_client: tuple[TestClient, int],  # noqa: F811
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    # Round-2 audit P1: a back-seek past the pruned window waited 5 s per request and answered 503 forever,
    # so the player sat at 0:00. Below the floor the answer is 410 at once (CONTRACTS.md).
    client, mid = mkv_client
    body = _start(client, mid, monkeypatch, _MANY)
    base = body["playlist"].rsplit("/", 1)[0]
    try:
        assert client.get(body["playlist"]).status_code == 200
        session = transcode._hls[body["session"]]
        session.requested = transcode.HLS_KEEP_BEHIND + 4  # the player is far past the start
        session.prune()
        assert session.floor == 4
        began = time.monotonic()
        gone = client.get(f"{base}/seg00002.m4s")
        assert gone.status_code == 410 and time.monotonic() - began < 1.0
        assert client.get(f"{base}/seg00005.m4s").status_code == 200  # still kept
        assert body["session"] in transcode._hls  # the session itself lives on
    finally:
        client.delete(f"/api/media/hls/{body['session']}")


def test_delete_racing_a_held_request_is_not_found(mkv_client: tuple[TestClient, int],  # noqa: F811
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    # A DELETE (seek, close) while the first playlist was held answered 422 "couldn't be converted".
    client, mid = mkv_client
    body = _start(client, mid, monkeypatch, "import time; time.sleep(30)")  # never produces anything
    held: list[int] = []
    waiter = threading.Thread(target=lambda: held.append(client.get(body["playlist"]).status_code))
    waiter.start()
    time.sleep(0.5)
    assert client.delete(f"/api/media/hls/{body['session']}").status_code == 204
    waiter.join(10)
    assert held == [404]


def test_reaper_wakes_when_the_next_session_goes_idle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A crashed tab held its encoder for 88 s: idle after 75 s, but the reaper looked only every 15 s.
    now = time.monotonic()
    session = transcode.HlsSession("idle", 1, tmp_path, None, last_access=now - 74.0)  # type: ignore[arg-type]
    monkeypatch.setitem(transcode._hls, "idle", session)
    assert 0.9 < transcode._reap_delay(now) < 1.1
    session.last_access = now
    assert transcode._reap_delay(now) == transcode.REAP_MAX_SLEEP
    session.last_access = now - 500
    assert transcode._reap_delay(now) == pytest.approx(0.05)


@pytest.mark.anyio
async def test_concurrent_starts_cannot_exceed_the_encode_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Two Plays at once both passed the cap check before either registered (found by reading the code).
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 1)
    monkeypatch.setattr(transcode, "_hls", {})
    monkeypatch.setattr(transcode, "_starting", {})
    started = asyncio.Event()

    class SlowEncoder:
        def __init__(self, *_a: object, **_k: object) -> None:
            self.encoder, self.returncode, self.stderr_tail = "cpu", None, ""

        async def start(self) -> SlowEncoder:
            started.set()
            await asyncio.sleep(0.2)  # the GPU/ffmpeg start takes time; another Play arrives meanwhile
            return self

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            return -9

    async def chain(_info: object) -> list[str]:
        return ["cpu"]

    monkeypatch.setattr(transcode.gpu, "Encoder", SlowEncoder)
    monkeypatch.setattr(transcode, "Conversion", SlowEncoder)  # start_hls's encoder since day 4 (audio stages)
    monkeypatch.setattr(transcode.gpu, "chain", chain)
    info = {"copy_video": False, "audio": [], "video": {"codec": "hevc"}}
    first = asyncio.create_task(transcode.start_hls(tmp_path / "a.mkv", info, 0, 0, tmp_path / "hls", 1))
    await started.wait()
    with pytest.raises(transcode.TranscodeBusy):
        await transcode.start_hls(tmp_path / "b.mkv", info, 0, 0, tmp_path / "hls", 2)
    session = await first
    assert transcode.hls_count() == (1, 1)
    session.monitor.cancel()
    transcode._hls.clear()
