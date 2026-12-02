"""Day 12 review fixes, server (docs/STREAMING.md "Day 12: server", docs/SECURITY.md "Day 12: PT-38 to PT-40").

1. PT-39's record of a refused low's copy was keyed by the gate URL of a downloading film, which carries a fresh token
   on every call: it never matched, so each refused low of a downloading film still started a copy. Now keyed by the
   torrent file (``PartialFile.key``).
2. An ``only_low`` ask refused at its last step after ``start_hls`` had stopped this screen's own session (the account's
   ACCOUNT_STREAMS) answered with no session: the player kept a dead one. It now gets the copy, as before day 12.
3. NVENC's parameter codes alone ("invalid param (8)") count as GPU failures again: only a size/capability phrase makes
   them the file's. 4. A real GPU failure beside a size refusal counts.
"""

from __future__ import annotations

import asyncio
import secrets
from pathlib import Path
from typing import Any

import pytest

from app import gpu, partial, transcode
from app.partial import Gate, PartialFile
from app.routers import media
from tests.test_d8_server import _held, fake_hls, nvenc  # noqa: F401 - shared fixtures
from tests.test_d12_security import CUDA_TAIL, NVENC_TAIL, _listed, copies, gpu_on  # noqa: F401 - shared fixtures
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")


# ----- 1. PT-39 for a downloading film


class _Pieces:
    async def piece_states(self, _hash: str) -> list[int]:
        return [partial.HAVE]


def test_the_gate_mints_a_new_url_per_call(tmp_path: Path) -> None:
    """Why ``source`` can't key anything: two asks for one downloading file get two gate URLs."""
    pf = PartialFile("c" * 40, 0, tmp_path / "Film.mkv", 100, 0, 65536)

    async def two() -> tuple[str, str]:
        gate = Gate(partial.Pieces(_Pieces()))
        try:
            return await gate.url(pf), await gate.url(pf)
        finally:
            await gate.close()

    first, second = asyncio.run(two())
    assert first != second


class _Gate:
    """The app's gate for the test: a fresh token per call, as ``partial.Gate.url`` (no listening server needed)."""

    async def url(self, pf: PartialFile, *, playing: bool = True) -> str:
        return f"http://127.0.0.1:9/{secrets.token_urlsafe(24)}{pf.path.suffix.lower()}"


@pytest.fixture
def downloading(mkv_client: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, int]:  # noqa: F811
    """mkv_client's film, still downloading: ``partial.find`` knows it, and every ask gets its own gate URL."""
    client, mid = mkv_client

    async def find(_state: Any, path: Path, _torrents: Any = None) -> PartialFile:  # partial.find's signature
        return PartialFile("d" * 40, 0, path, 68, 0, 65536)

    monkeypatch.setattr(partial, "find", find)
    monkeypatch.setattr(partial, "gate_for", lambda _state: _Gate())
    return client, mid


def test_a_repeated_refused_low_of_a_downloading_film_gets_the_screen_s_copy_again(downloading, copies) -> None:  # noqa: F811
    client, mid = downloading
    first = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert first["quality"] == "auto" and first["quality_reason"], "refused: no GPU"
    _listed(first["session"])
    for n in range(1, 40):
        r = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "start": n})
        assert r.status_code == 200, f"ask {n}: {r.status_code} (before: 20 copies, then 429s)"
        assert r.json()["session"] == first["session"]
    assert len(copies) == 1, f"40 refused asks of a downloading film, {len(copies)} encoder starts"
    assert len(media._refused_copies) == 1, "one record, not one dead entry per ask"
    assert all(k[-1] == "d" * 40 + ":0" for k in media._refused_copies), "keyed by the torrent file"


# ----- 2. only_low refused after this screen's own session was stopped


def test_route_only_low_refused_after_its_own_session_was_stopped_gets_the_copy(
        mkv_client, fake_hls, nvenc, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 3)
    mine = client.get(f"/api/media/{mid}/hls").json()["session"]  # this screen plays the copy
    account = transcode._hls[mine].account
    _held(account, "the-tv", encoding=False)  # the account's other screen: ACCOUNT_STREAMS (2) in use
    real_stop = transcode.stop_hls

    async def stop_then_gpu_taken(session_id: str) -> None:
        await real_stop(session_id)
        monkeypatch.setattr(gpu, "_active", gpu.max_sessions())  # another screen takes the last GPU session meanwhile

    monkeypatch.setattr(transcode, "stop_hls", stop_then_gpu_taken)
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "only_low": "true", "start": 60}).json()
    assert mine not in transcode._hls, "the low start made room by stopping this screen's own copy"
    assert body.get("session") in transcode._hls, f"before: no session, the player kept a dead one ({body})"
    assert body["quality"] == "auto" and body["quality_code"] and fake_hls[-1]["copy_video"] is True
    assert "the-tv" in {s.signin for s in transcode._hls.values()}, "the other screen plays on"


def test_route_only_low_refused_with_its_own_session_untouched_still_starts_nothing(
        mkv_client, fake_hls, nvenc, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Guard: day 12's answer stands when nothing of this screen's was stopped."""
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 3)
    mine = client.get(f"/api/media/{mid}/hls").json()["session"]
    real = transcode.start_hls

    async def gpu_taken(*a: Any, **k: Any) -> Any:
        monkeypatch.setattr(gpu, "_active", gpu.max_sessions())
        return await real(*a, **k)

    monkeypatch.setattr(transcode, "start_hls", gpu_taken)
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "only_low": "true", "start": 60}).json()
    assert "session" not in body and body["quality"] == "auto" and mine in transcode._hls
    assert len(fake_hls) == 1


# ----- 3. NVENC's option codes alone count; 4. a real GPU failure beside a refusal counts


@pytest.mark.parametrize("stderr", [
    "[h264_nvenc @ 0x1] InitializeEncoder failed: invalid param (8): Invalid Level.",
    "[h264_nvenc @ 0x1] InitializeEncoder failed: unsupported param (12): Unsupported tuning info.",
    "[hevc_nvenc @ 0x1] NV_ENC_ERR_INVALID_PARAM",
])
def test_an_option_error_alone_counts_and_switches_nvenc_off(gpu_on: None, stderr: str) -> None:  # noqa: F811
    for _ in range(gpu.FAILURE_LIMIT):
        assert gpu.failed(gpu.NVENC, stderr) is True
    assert gpu._failures == gpu.FAILURE_LIMIT and not gpu.status()["encode"], "before: never counted"


@pytest.mark.parametrize("stderr", [
    CUDA_TAIL + "[AVHWDeviceContext @ 0x1] cuCtxCreate(...) failed -> CUDA_ERROR_NO_DEVICE: no CUDA-capable device\n",
    NVENC_TAIL + "[h264_nvenc @ 0x1] OpenEncodeSessionEx failed: unsupported device (2)\n",
])
def test_a_real_gpu_failure_beside_a_size_refusal_counts(gpu_on: None, stderr: str) -> None:  # noqa: F811
    for _ in range(gpu.FAILURE_LIMIT):
        gpu.failed(gpu.CUDA, stderr)
    assert gpu._failures == gpu.FAILURE_LIMIT and not gpu.status()["encode"], "before: taken for the file's"


def test_the_size_refusals_alone_still_never_count(gpu_on: None) -> None:  # noqa: F811
    for _ in range(gpu.FAILURE_LIMIT + 1):
        gpu.failed(gpu.CUDA, CUDA_TAIL)
        assert gpu.failed(gpu.NVENC, NVENC_TAIL) is True
    assert gpu._failures == 0 and gpu.status()["encode"]


# ----- 5. the lead's item: playback-info's no_gpu doesn't race the GPU detection


def test_playback_info_says_no_gpu_on_the_first_ask_while_detection_is_still_running(
        mkv_client, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The hand-off plan (tests/test_d6_handoff.py) is the first ``playback_info`` after start-up: ``probe`` had only
    started the detection, so the plan said nothing and the player's own ask a moment later said ``no_gpu``."""
    import time

    client, mid = mkv_client

    def slow_detect() -> gpu.Status:
        time.sleep(0.3)  # the test encodes (production) or the settings check, on a loaded host
        return gpu.Status(reason="no NVIDIA device (test)")

    monkeypatch.setattr(gpu, "detect", slow_detect)
    monkeypatch.setattr(transcode, "CPU_LOW_PIXEL_RATE", 0)  # day 18: nor a CPU that takes it (test_d18_server.py)
    first = client.get(f"/api/media/{mid}/playback-info").json()
    second = client.get(f"/api/media/{mid}/playback-info").json()
    assert first.get("low_code") == "no_gpu", f"before: {first.get('low_code')} (detection still running)"
    assert first == second
