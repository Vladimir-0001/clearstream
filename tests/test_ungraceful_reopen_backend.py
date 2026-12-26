"""Slice 1 (ungraceful close & reopen backend): ghost-session reclamation, parked Event-HLS eviction/throttling,
and Get-&-play race reopen keepalive.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import gpu, health, race, transcode, vod
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

COPY_INFO: dict[str, Any] = {
    "video": {"codec": "h264", "width": 1920, "height": 1080},
    "audio": "aac",
    "audio_streams": [],
    "copy_video": True,
    "copy_audio": True,
    "duration": 600.0,
    "width": 1920,
    "height": 1080,
}
ENCODE_INFO: dict[str, Any] = COPY_INFO | {"copy_video": False}


class _FakeEncoder:
    """In-process stand-in for ``gpu.Encoder`` / ``transcode.Conversion`` that records signals and kills."""

    def __init__(self, encoder: str = gpu.CPU) -> None:
        self.encoder = encoder
        self.returncode: int | None = None
        self.stderr_tail = ""
        self.stage = transcode.AUDIO_STAGES[0]
        self.signals: list[int] = []
        self.killed = False
        self.waited = False

    def send_signal(self, sig: int) -> None:
        if self.returncode is None:
            self.signals.append(sig)

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        self.waited = True
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


def _fake_conversion(monkeypatch: pytest.MonkeyPatch) -> list[_FakeEncoder]:
    created: list[_FakeEncoder] = []

    async def start(self: Any) -> _FakeEncoder:
        proc = _FakeEncoder()
        created.append(proc)
        return proc

    async def _no_flag() -> None:
        return None

    async def _no_chain(*_a: Any, **_k: Any) -> list[str]:
        return [gpu.CPU]

    monkeypatch.setattr(transcode.Conversion, "start", start)
    monkeypatch.setattr(transcode, "ensure_segment_options_flag", _no_flag)
    monkeypatch.setattr(transcode, "encoders", _no_chain)
    return created


def _fast_vod_index(monkeypatch: pytest.MonkeyPatch) -> None:
    boundaries = tuple(float(i * 6) for i in range(101))
    seeks = boundaries[:-1]

    async def fake_index(*_a: Any, **_k: Any) -> tuple[tuple[float, ...], tuple[float, ...]]:
        return boundaries, seeks

    monkeypatch.setattr(vod, "_index", fake_index)


# ----- 1. Ghost-session supersede: same-(signin, media_id) and same-(signin, client_id)


@pytest.mark.anyio
async def test_event_hls_same_signin_media_id_supersedes_ghost_under_account_streams(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    procs = _fake_conversion(monkeypatch)
    root = tmp_path / "hls"
    first = await transcode.start_hls(
        tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, 42, account="ellis", signin="phone"
    )
    assert len(transcode._hls) == 1
    assert transcode.ACCOUNT_STREAMS >= 2

    second = await transcode.start_hls(
        tmp_path / "a.mkv", COPY_INFO, 30.0, 0, root, 42, account="ellis", signin="phone"
    )
    assert first.id not in transcode._hls, "reopen on same (signin, media_id) must supersede ghost under ACCOUNT_STREAMS"
    assert procs[0].killed and procs[0].waited
    assert second.id in transcode._hls and len(transcode._hls) == 1
    assert not transcode._replaced, "self-ghost supersede must never record a replacement lockout"
    assert not transcode._stopped, "self-ghost supersede must never mark stopped-by-account"
    assert second.replaced == []


@pytest.mark.anyio
async def test_vod_same_signin_media_id_supersedes_ghost_under_account_streams(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_vod_index(monkeypatch)
    root = tmp_path / "hls"
    first = await vod.start(
        tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=42, account="ellis"
    )
    assert len(vod._sessions) == 1
    second = await vod.start(
        tmp_path / "a.mkv", COPY_INFO, 60.0, 0, root, owner="phone", media_id=42, account="ellis"
    )
    assert first.id not in vod._sessions and first.closed
    assert second.id in vod._sessions and len(vod._sessions) == 1
    assert not transcode._replaced and not transcode._stopped and second.replaced == []


@pytest.mark.anyio
async def test_client_id_supersedes_cross_media_and_cross_pool_ghosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    procs = _fake_conversion(monkeypatch)
    _fast_vod_index(monkeypatch)
    root = tmp_path / "hls"
    cid = "tab-alpha-1234"

    # Event-HLS movie 10 -> Event-HLS movie 20 (same client_id, cross-media)
    e1 = await transcode.start_hls(
        tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, 10, account="ellis", signin="phone", client_id=cid
    )
    e2 = await transcode.start_hls(
        tmp_path / "b.mkv", COPY_INFO, 0.0, 0, root, 20, account="ellis", signin="phone", client_id=cid
    )
    assert e1.id not in transcode._hls and procs[0].killed
    assert e2.id in transcode._hls and e2.client_id == cid

    # Event-HLS movie 20 -> Native VOD movie 30 (same client_id, cross-pool)
    v1 = await vod.start(
        tmp_path / "c.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=30, account="ellis", client_id=cid
    )
    assert e2.id not in transcode._hls and procs[1].killed
    assert v1.id in vod._sessions and v1.client_id == cid

    # Native VOD movie 30 -> Event-HLS movie 40 (same client_id, cross-pool)
    e3 = await transcode.start_hls(
        tmp_path / "d.mkv", COPY_INFO, 0.0, 0, root, 40, account="ellis", signin="phone", client_id=cid
    )
    assert v1.id not in vod._sessions and v1.closed
    assert e3.id in transcode._hls and len(transcode._hls) == 1 and len(vod._sessions) == 0


@pytest.mark.anyio
async def test_multi_device_and_multi_tab_isolation_and_warm_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_conversion(monkeypatch)
    _fast_vod_index(monkeypatch)
    root = tmp_path / "hls"

    # Two tabs with distinct client_ids under the same sign-in stay isolated (Event-HLS & VOD).
    e_tab1 = await transcode.start_hls(
        tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, 10, account="ellis", signin="phone", client_id="tab-one-1111"
    )
    e_tab2 = await transcode.start_hls(
        tmp_path / "b.mkv", COPY_INFO, 0.0, 0, root, 20, account="ellis", signin="phone", client_id="tab-two-2222"
    )
    assert {e_tab1.id, e_tab2.id} == set(transcode._hls)

    # Distinct sign-ins (phone vs tv) never supersede each other even on the same media_id.
    v_phone = await vod.start(
        tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=10, account="ellis", client_id="dev-shared-01"
    )
    v_tv = await vod.start(
        tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, owner="tv", media_id=10, account="ellis", client_id="dev-shared-01"
    )
    assert {v_phone.id, v_tv.id} == set(vod._sessions)

    # warm=True must NOT supersede the active foreground stream on Event-HLS or VOD.
    await transcode.stop_hls(e_tab2.id)
    e_tab1.requested = 2
    e_warm = await transcode.start_hls(
        tmp_path / "a.mkv", COPY_INFO, 12.0, 0, root, 10,
        account="ellis", signin="phone", warm=True, client_id="tab-one-1111",
    )
    assert {e_tab1.id, e_warm.id} == set(transcode._hls), "warm=True must not kill active Event-HLS stream"

    v_phone.served = 2
    v_warm = await vod.start(
        tmp_path / "a.mkv", COPY_INFO, 12.0, 0, root,
        owner="phone", media_id=10, account="ellis", warm=True, client_id="dev-shared-01",
    )
    assert {v_phone.id, v_tv.id, v_warm.id} == set(vod._sessions), "warm=True must not kill active VOD stream"

    # warm=True on a DIFFERENT media_id still respects ACCOUNT_STREAMS (does not keep unrelated media).
    await vod.stop(v_warm.id)
    v_other_warm = await vod.start(
        tmp_path / "z.mkv", COPY_INFO, 0.0, 0, root,
        owner="phone", media_id=99, account="ellis", warm=True, client_id="dev-shared-01",
    )
    assert v_phone.id not in vod._sessions and {v_tv.id, v_other_warm.id} == set(vod._sessions)


def test_route_client_id_header_sanitized_and_never_logged(
    mkv_client: tuple[TestClient, int],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", "import time; time.sleep(60)"])
    valid_cid = "client_Tab-98765432"

    with caplog.at_level(logging.DEBUG):
        r1 = client.get(f"/api/media/{mid}/hls", headers={"X-Clearstream-Client-Id": valid_cid})
        assert r1.status_code == 200
        s1 = r1.json()["session"]
        assert transcode._hls[s1].client_id == valid_cid

        # Second non-warm request with the same X-Clearstream-Client-Id supersedes s1.
        r2 = client.get(f"/api/media/{mid}/hls", params={"start": 10}, headers={"X-Clearstream-Client-Id": valid_cid})
        assert r2.status_code == 200
        s2 = r2.json()["session"]
        assert s1 not in transcode._hls and s2 in transcode._hls
        assert transcode._hls[s2].client_id == valid_cid

        # Malformed headers are ignored safely and never stored.
        for bad in ("short", "has space 1234", "a" * 65, "semi;colon123"):
            rb = client.get(f"/api/media/{mid}/hls", headers={"X-Clearstream-Client-Id": bad})
            assert rb.status_code == 200
            sb = rb.json()["session"]
            assert transcode._hls[sb].client_id == ""

    logged = "\n".join(rec.getMessage() + " " + repr(rec.__dict__) for rec in caplog.records)
    assert valid_cid not in logged, "raw X-Clearstream-Client-Id must never appear in logs"


# ----- 2. vod._start() supersede before MAX_HLS_SESSIONS cap & vod.revive() self-ghost supersede


@pytest.mark.anyio
async def test_vod_start_supersedes_own_ghost_before_max_hls_sessions_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_vod_index(monkeypatch)
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 3)
    root = tmp_path / "hls"

    other1 = await vod.start(tmp_path / "1.mkv", COPY_INFO, 0.0, 0, root, owner="o1", media_id=1, account="dad")
    other2 = await vod.start(tmp_path / "2.mkv", COPY_INFO, 0.0, 0, root, owner="o2", media_id=2, account="sister")
    ghost = await vod.start(
        tmp_path / "3.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=10, account="ellis", client_id="tab-cap-1234"
    )
    assert len(vod._sessions) == 3

    # Reopen at global MAX_HLS_SESSIONS cap with same client_id (even different movie) supersedes own ghost (no 503).
    reopened = await vod.start(
        tmp_path / "4.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=20, account="ellis", client_id="tab-cap-1234"
    )
    assert ghost.id not in vod._sessions and ghost.closed
    assert {other1.id, other2.id, reopened.id} == set(vod._sessions)

    # Also works without client_id when reopening the same (account, owner, media_id).
    await vod.stop(reopened.id)
    legacy_ghost = await vod.start(
        tmp_path / "5.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=55, account="ellis"
    )
    legacy_reopen = await vod.start(
        tmp_path / "5.mkv", COPY_INFO, 20.0, 0, root, owner="phone", media_id=55, account="ellis"
    )
    assert legacy_ghost.id not in vod._sessions and legacy_ghost.closed
    assert {other1.id, other2.id, legacy_reopen.id} == set(vod._sessions)

    # Guard: a caller with NO ghost at global cap still gets TranscodeBusy (503).
    with pytest.raises(transcode.TranscodeBusy):
        await vod.start(tmp_path / "6.mkv", COPY_INFO, 0.0, 0, root, owner="new", media_id=99, account="uncle")


@pytest.mark.anyio
async def test_vod_revive_supersedes_own_ghost_blocker_and_never_other_screen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fast_vod_index(monkeypatch)
    root = tmp_path / "hls"

    # Case A: ACCOUNT_STREAMS full with tv + phone's own ghost (same client_id) -> revive supersedes phone's ghost.
    orig = await vod.start(
        tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=10, account="ellis", client_id="tab-rev-1234"
    )
    assert await vod.park(orig.id) is True
    tv = await vod.start(tmp_path / "b.mkv", COPY_INFO, 0.0, 0, root, owner="tv", media_id=20, account="ellis")
    phone_ghost = await vod.start(
        tmp_path / "c.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=30, account="ellis", client_id="tab-rev-1234"
    )
    revived = vod.revive(orig.id, account="ellis")
    assert revived is not None and revived.id == orig.id
    assert phone_ghost.id not in vod._sessions and phone_ghost.closed
    assert {tv.id, orig.id} == set(vod._sessions)
    await asyncio.gather(*list(vod._retiring))

    # Case B: Guard — different client_id under same sign-in is NOT superseded by revive.
    assert await vod.park(orig.id) is True
    other_tab = await vod.start(
        tmp_path / "d.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=40, account="ellis", client_id="tab-other-99"
    )
    assert vod.revive(orig.id, account="ellis") is None
    assert {tv.id, other_tab.id} == set(vod._sessions)

    # Case C: Guard — two other screens (tv + ipad) at ACCOUNT_STREAMS -> revive returns None, touches neither.
    await vod.stop(other_tab.id)
    ipad = await vod.start(tmp_path / "e.mkv", COPY_INFO, 0.0, 0, root, owner="ipad", media_id=50, account="ellis")
    assert vod.revive(orig.id, account="ellis") is None
    assert {tv.id, ipad.id} == set(vod._sessions)

    # Case D: Global MAX_HLS_SESSIONS cap with same owner's ghost -> revive supersedes it.
    await vod.stop(ipad.id)
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 2)
    same_owner_cap = await vod.start(
        tmp_path / "f.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=60, account="ellis", client_id="tab-rev-1234"
    )
    assert len(vod._sessions) == 2
    revived2 = vod.revive(orig.id, account="ellis")
    assert revived2 is not None and revived2.id == orig.id
    assert same_owner_cap.id not in vod._sessions and same_owner_cap.closed
    assert {tv.id, orig.id} == set(vod._sessions)
    await asyncio.gather(*list(vod._retiring))


@pytest.mark.anyio
async def test_vod_revive_respects_is_ghost_for_mixed_client_id_and_different_media(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1: revive() must reuse transcode.is_ghost() so mixed client_id or different legacy media_id never cross-kills."""
    _fast_vod_index(monkeypatch)
    root = tmp_path / "hls"

    # Legacy parked session (no client_id, media_id=10).
    legacy = await vod.start(tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=10, account="ellis")
    assert await vod.park(legacy.id) is True
    tv = await vod.start(tmp_path / "tv.mkv", COPY_INFO, 0.0, 0, root, owner="tv", media_id=99, account="ellis")

    # Mixed client_id: active Tab 2 has client_id even on same media_id -> legacy revive must NOT kill it.
    tab2_same_media = await vod.start(
        tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=10, account="ellis", client_id="tab-two-2222"
    )
    assert vod.revive(legacy.id, account="ellis") is None
    assert {tv.id, tab2_same_media.id} == set(vod._sessions)

    # Legacy different media_id (no client_id on either, media_id 10 vs 20) -> revive must NOT kill Tab 2's other film.
    await vod.stop(tab2_same_media.id)
    other_film = await vod.start(tmp_path / "b.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=20, account="ellis")
    assert vod.revive(legacy.id, account="ellis") is None
    assert {tv.id, other_film.id} == set(vod._sessions)

    # Legacy SAME media_id (no client_id on either, media_id 10 == 10) -> revive supersedes same-film ghost.
    await vod.stop(other_film.id)
    same_film = await vod.start(tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=10, account="ellis")
    revived = vod.revive(legacy.id, account="ellis")
    assert revived is not None and revived.id == legacy.id
    assert same_film.id not in vod._sessions and same_film.closed
    await asyncio.gather(*list(vod._retiring))


@pytest.mark.anyio
async def test_vod_revive_refuses_move_hold_while_ghost_hold_is_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B2: synchronous revive() must never move a busy gpu.Hold while the ghost's encoder is still running."""
    _fast_vod_index(monkeypatch)
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True))
    monkeypatch.setattr(gpu, "max_sessions", lambda: 1)
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    root = tmp_path / "hls"
    low_info = transcode.low_plan(COPY_INFO)

    orig = await vod.start(
        tmp_path / "a.mkv", low_info, 0.0, 0, root, owner="phone", media_id=10, account="ellis", client_id="tab-low-1234"
    )
    assert await vod.park(orig.id) is True
    tv = await vod.start(tmp_path / "tv.mkv", COPY_INFO, 0.0, 0, root, owner="tv", media_id=20, account="ellis")
    ghost = await vod.start(
        tmp_path / "b.mkv", low_info, 0.0, 0, root, owner="phone", media_id=30, account="ellis", client_id="tab-low-1234"
    )
    ghost_hold = transcode._gpu_holds[ghost.id]
    ghost_hold.busy = True  # active encoder run still holds GPU

    # With ghost_hold.busy=True and no other GPU slot free, revive() refuses cleanly without mutating state.
    assert vod.revive(orig.id, account="ellis") is None
    assert orig.id in vod._parked and ghost.id in vod._sessions
    assert transcode._gpu_holds.get(ghost.id) is ghost_hold and orig.id not in transcode._gpu_holds

    # Once ghost's encoder is idle (busy=False), revive() cleanly moves the hold and retires ghost.
    ghost_hold.busy = False
    revived = vod.revive(orig.id, account="ellis")
    assert revived is not None and revived.id == orig.id
    assert transcode._gpu_holds.get(orig.id) is ghost_hold and ghost.id not in transcode._gpu_holds
    assert {tv.id, orig.id} == set(vod._sessions)
    await asyncio.gather(*list(vod._retiring))


@pytest.mark.anyio
async def test_vod_revive_refuses_move_hold_when_ghost_start_run_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 3 Major 2: revive() must refuse synchronous move_hold() while _start_run(g) is in flight."""
    _fast_vod_index(monkeypatch)
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True))
    monkeypatch.setattr(gpu, "max_sessions", lambda: 1)
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    root = tmp_path / "hls"
    low_info = transcode.low_plan(COPY_INFO)

    orig = await vod.start(
        tmp_path / "a.mkv", low_info, 0.0, 0, root, owner="phone", media_id=10, account="ellis", client_id="tab-run-1234"
    )
    assert await vod.park(orig.id) is True
    tv = await vod.start(tmp_path / "tv.mkv", COPY_INFO, 0.0, 0, root, owner="tv", media_id=20, account="ellis")
    ghost = await vod.start(
        tmp_path / "b.mkv", low_info, 0.0, 0, root, owner="phone", media_id=30, account="ellis", client_id="tab-run-1234"
    )
    ghost_hold = transcode._gpu_holds[ghost.id]
    assert not ghost_hold.busy and ghost.run is None

    # 1. Pending fragment task in flight -> refuse move_hold().
    dummy = asyncio.create_task(asyncio.sleep(0))
    ghost.pending[0] = dummy
    assert vod.revive(orig.id, account="ellis") is None
    assert transcode._gpu_holds.get(ghost.id) is ghost_hold
    ghost.pending.clear()
    await dummy

    # 2. run_lock held (inside _start_run before Conversion.start) -> refuse move_hold().
    async with ghost.run_lock:
        assert vod.revive(orig.id, account="ellis") is None
        assert transcode._gpu_holds.get(ghost.id) is ghost_hold

    # 3. Session id reserved in vod._runs -> refuse move_hold().
    vod._runs[ghost.id] = 1024
    try:
        assert vod.revive(orig.id, account="ellis") is None
        assert transcode._gpu_holds.get(ghost.id) is ghost_hold
    finally:
        vod._runs.pop(ghost.id, None)

    # Once completely idle, revive() cleanly moves the hold and retires ghost.
    revived = vod.revive(orig.id, account="ellis")
    assert revived is not None and revived.id == orig.id
    assert transcode._gpu_holds.get(orig.id) is ghost_hold and {tv.id, orig.id} == set(vod._sessions)
    await asyncio.gather(*list(vod._retiring))


@pytest.mark.anyio
async def test_vod_start_cancellation_does_not_leak_popped_ghosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1: CancelledError while retiring the first popped session must still retire all remaining popped sessions."""
    _fast_vod_index(monkeypatch)
    root = tmp_path / "hls"
    tv = await vod.start(tmp_path / "tv.mkv", COPY_INFO, 0.0, 0, root, owner="tv", media_id=1, account="ellis")
    ghost = await vod.start(
        tmp_path / "g.mkv", COPY_INFO, 0.0, 0, root, owner="phone", media_id=2, account="ellis", client_id="tab-can-1234"
    )
    # Add a second ghost of the same caller directly so two sessions are popped together.
    extra_ghost = await vod.start(
        tmp_path / "g2.mkv", COPY_INFO, 0.0, 0, root, owner="phone2", media_id=3, account="ellis", client_id="tab-can-1234"
    )
    extra_ghost.owner = "phone"  # same (account, owner, client_id) as ghost -> both popped in vod._start()
    vod._sessions[tv.id] = tv  # keep tv live too

    real_end = vod._end
    first_entered = asyncio.Event()
    release_first = asyncio.Event()

    async def slow_first_end(sess: vod.VodSession) -> None:
        if not first_entered.is_set():
            first_entered.set()
            await release_first.wait()
        await real_end(sess)

    monkeypatch.setattr(vod, "_end", slow_first_end)
    task = asyncio.create_task(
        vod.start(
            tmp_path / "new.mkv", COPY_INFO, 0.0, 0, root,
            owner="phone", media_id=4, account="ellis", client_id="tab-can-1234",
        )
    )
    await first_entered.wait()
    task.cancel()
    release_first.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.gather(*list(vod._retiring))
    assert ghost.closed and extra_ghost.closed
    assert ghost.id not in vod._sessions and extra_ghost.id not in vod._sessions
    assert tv.id in vod._sessions


# ----- 3. Parked Event-HLS: immediate eviction, SIGSTOP/SIGCONT, monitor respect, and health.busy()


@pytest.mark.anyio
async def test_parked_event_hls_reclaimed_immediately_throttled_and_excluded_from_health_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    procs = _fake_conversion(monkeypatch)
    root = tmp_path / "hls"
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 1)
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 1)

    session = await transcode.start_hls(
        tmp_path / "a.mkv", ENCODE_INFO, 0.0, 0, root, 7, account="ellis", signin="phone"
    )
    proc = procs[0]
    assert health.busy() == "someone is watching"

    # Active unparked session is NOT reclaimable before HLS_ACTIVE_SECONDS.
    with pytest.raises(transcode.TranscodeBusy):
        transcode._room_victim(encode=True, account="dad", signin="tv")

    # Park it: immediate SIGSTOP, excluded from health.busy(), immediately reclaimable in _room_victim().
    assert transcode.park_hls(session.id) is True
    assert session.parked() is True
    assert session.paused is True
    assert proc.signals == [signal.SIGSTOP]
    assert health.busy() is None, "parked Event-HLS session must not block health.busy() for 10 min"

    victim = transcode._room_victim(encode=True, account="dad", signin="tv")
    assert victim == (session, False), "parked Event-HLS must be immediately reclaimable without HLS_ACTIVE_SECONDS"

    # Monitor tick while parked must keep ffmpeg paused (never SIGCONT even when lead <= HLS_LEAD_SEGMENTS // 2).
    if session.monitor is not None:
        session.monitor.cancel()
        with pytest.raises(asyncio.CancelledError):
            await session.monitor
    # Run one monitor loop iteration by ending the process during sleep.
    orig_sleep = asyncio.sleep

    async def stop_after_tick(_delay: float) -> None:
        proc.returncode = 0
        await orig_sleep(0)

    monkeypatch.setattr(transcode.asyncio, "sleep", stop_after_tick)
    await transcode._monitor_hls(session, "a.mkv")
    assert session.paused is True and proc.signals == [signal.SIGSTOP]

    # Reset returncode to test unpark SIGCONT and clean kill/reap on stop_hls while SIGSTOPped.
    proc.returncode = None
    assert transcode.unpark_hls(session.id) is True
    assert session.parked() is False and session.paused is False
    assert proc.signals == [signal.SIGSTOP, signal.SIGCONT]
    assert health.busy() == "someone is watching"

    # Re-park (SIGSTOP) and stop_hls -> killed and reaped cleanly with no leaked SIGSTOPped process.
    assert transcode.park_hls(session.id) is True
    assert proc.signals == [signal.SIGSTOP, signal.SIGCONT, signal.SIGSTOP]
    await transcode.stop_hls(session.id)
    assert session.id not in transcode._hls and proc.killed and proc.waited


@pytest.mark.anyio
async def test_parked_event_hls_encode_does_not_block_low_refused_leaves_slot_or_gpu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M2: parked Event-HLS encodes must not block leaves_encode_slot(), low_refused(), or NVENC gpu._active."""
    _fast_vod_index(monkeypatch)
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True))
    monkeypatch.setattr(gpu, "max_sessions", lambda: 1)
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    root = tmp_path / "hls"

    class _GpuProc(_FakeEncoder):
        def __init__(self) -> None:
            super().__init__(encoder=gpu.NVENC)
            gpu._active += 1

        def kill(self) -> None:
            if not self.killed:
                gpu._active = max(0, gpu._active - 1)
            super().kill()

    async def start_gpu(self: Any) -> _GpuProc:
        return _GpuProc()

    async def _no_flag() -> None:
        return None

    async def _gpu_chain(*_a: Any, **_k: Any) -> list[str]:
        return [gpu.NVENC]

    monkeypatch.setattr(transcode.Conversion, "start", start_gpu)
    monkeypatch.setattr(transcode, "ensure_segment_options_flag", _no_flag)
    monkeypatch.setattr(transcode, "encoders", _gpu_chain)

    parked_ev = await transcode.start_hls(
        tmp_path / "a.mkv", ENCODE_INFO, 0.0, 0, root, 7, account="ellis", signin="phone"
    )
    assert gpu._active == 1
    assert transcode.leaves_encode_slot() is False
    assert transcode.low_refused(COPY_INFO, account="dad", signin="tv", event=False) == transcode.LOW_GPU_BUSY

    # Park the GPU Event-HLS encode -> leaves_encode_slot() & low_refused() unblock and _room_victim() reclaims it.
    assert transcode.park_hls(parked_ev.id) is True
    assert transcode.leaves_encode_slot() is True
    assert transcode.low_refused(COPY_INFO, account="dad", signin="tv", event=False) is None
    assert transcode._room_victim(encode=True, account="dad", signin="tv") == (parked_ev, False)

    # Native VOD low reclaims the parked Event-HLS GPU encode before hold_encode() and succeeds.
    low_vod = await vod.start(
        tmp_path / "b.mkv", transcode.low_plan(COPY_INFO), 0.0, 0, root, owner="tv", media_id=9, account="dad"
    )
    assert parked_ev.id not in transcode._hls
    assert low_vod.id in vod._sessions and low_vod.id in transcode._gpu_holds

    # Also verify caller's own unparked encoding Event-HLS ghost is stopped before hold_encode() in vod._start().
    await vod.stop(low_vod.id)
    own_ev = await transcode.start_hls(
        tmp_path / "c.mkv", ENCODE_INFO, 0.0, 0, root, 11, account="ellis", signin="phone", client_id="tab-m2-1234"
    )
    assert gpu._active == 1
    own_vod = await vod.start(
        tmp_path / "c.mkv", transcode.low_plan(COPY_INFO), 0.0, 0, root,
        owner="phone", media_id=11, account="ellis", client_id="tab-m2-1234",
    )
    assert own_ev.id not in transcode._hls
    assert own_vod.id in vod._sessions and own_vod.id in transcode._gpu_holds


@pytest.mark.anyio
async def test_vod_start_dry_run_does_not_reclaim_parked_hls_when_nvenc_or_slots_cannot_fit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 3 Major 1: vod._start() must not kill parked Event-HLS encodes if hold_encode() still cannot succeed."""
    _fast_vod_index(monkeypatch)
    _fake_conversion(monkeypatch)
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True))
    monkeypatch.setattr(gpu, "max_sessions", lambda: 1)
    monkeypatch.setattr(gpu, "_active", 1)  # NVENC full from an unparked GPU stream
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 4)
    root = tmp_path / "hls"

    # Case 1: NVENC is full with an unparked stream; another user's parked CPU encode must NOT be killed for nothing.
    parked_cpu = await transcode.start_hls(
        tmp_path / "cpu.mkv", ENCODE_INFO, 0.0, 0, root, 7, account="ellis", signin="phone"
    )
    assert transcode.park_hls(parked_cpu.id) is True
    with pytest.raises(transcode.NoFreeGpu):
        await vod.start(
            tmp_path / "b.mkv", transcode.low_plan(COPY_INFO), 0.0, 0, root, owner="tv", media_id=9, account="dad"
        )
    assert parked_cpu.id in transcode._hls, "parked CPU Event-HLS must not be killed when NVENC stays full"

    # Case 2: NVENC is free, but leaves_encode_slot() stays False (cap=2, 1 unparked active + 1 parked) -> untouched.
    monkeypatch.setattr(gpu, "max_sessions", lambda: 4)
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    unparked = await transcode.start_hls(
        tmp_path / "live.mkv", ENCODE_INFO, 0.0, 0, root, 8, account="sister", signin="ipad"
    )
    assert unparked.id in transcode._hls and not unparked.parked()
    with pytest.raises(transcode.NoFreeGpu):
        await vod.start(
            tmp_path / "c.mkv", transcode.low_plan(COPY_INFO), 0.0, 0, root, owner="tv", media_id=10, account="dad"
        )
    assert parked_cpu.id in transcode._hls, "parked Event-HLS must not be killed when leaves_encode_slot() stays False"


@pytest.mark.anyio
async def test_gpu_encoder_fallback_pause_and_real_sigstopped_subprocess_reap(tmp_path: Path) -> None:
    """M3 + real SIGSTOP reap: send_signal() returns False mid-fallback, applies on _spawn(), and stop_hls() reaps."""
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    enc = gpu.Encoder([gpu.CPU], lambda _e: sleeper, lambda: False, label="test")
    # Mid-fallback (no live child yet): send_signal returns False and _pause_process does NOT set session.paused=True.
    enc._proc = SimpleNamespace(returncode=1)  # type: ignore[assignment]
    session = transcode.HlsSession("fb1", 1, tmp_path / "fb1", enc)
    session.directory.mkdir()
    transcode._hls[session.id] = session
    assert transcode._pause_process(session) is False
    assert session.paused is False and enc._paused is True

    # Spawn a real child subprocess while enc._paused=True -> child immediately gets SIGSTOP.
    await enc.start()
    assert enc._proc is not None and enc._proc.returncode is None
    # Unpark/resume clears enc._paused and delivers SIGCONT.
    transcode._resume_process(session)
    assert enc._paused is False and session.paused is False

    # Park again (delivers real SIGSTOP to live child), then stop_hls() kills and reaps with zero zombie.
    assert transcode.park_hls(session.id) is True
    assert session.paused is True and enc._paused is True
    await transcode.stop_hls(session.id)
    assert session.id not in transcode._hls
    assert enc.returncode == -9


@pytest.mark.anyio
async def test_hls_file_wakes_parked_session_on_index_m3u8(tmp_path: Path) -> None:
    """Minor 3: requesting unwritten index.m3u8 on a parked Event-HLS session wakes ffmpeg via _resume_process."""
    proc = _FakeEncoder()
    directory = tmp_path / "wake_idx"
    directory.mkdir()
    session = transcode.HlsSession("wake1", 1, directory, proc)  # type: ignore[arg-type]
    session.requested = 0  # skip _startup_wait and exercise the unwritten index.m3u8 wait loop
    transcode._hls[session.id] = session
    assert transcode.park_hls(session.id) is True
    assert proc.signals == [signal.SIGSTOP]

    orig_send = proc.send_signal

    def write_on_sigcont(sig: int) -> None:
        orig_send(sig)
        if sig == signal.SIGCONT:
            (directory / "index.m3u8").write_text("#EXTM3U\n")

    proc.send_signal = write_on_sigcont  # type: ignore[method-assign]
    got_session, got_path = await transcode.hls_file(session.id, "index.m3u8")
    assert got_session is session and got_path == directory / "index.m3u8"
    assert proc.signals == [signal.SIGSTOP, signal.SIGCONT] and session.paused is False


def test_hls_back_notifies_health_play(
    mkv_client: tuple[TestClient, int],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Minor 2: POST /api/media/hls/{sid}/back calls health.notify_play() when unparking a live Event-HLS session."""
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", "import time; time.sleep(60)"])
    notified: list[int] = []
    real_notify = health.notify_play

    def record_notify() -> None:
        notified.append(1)
        real_notify()

    monkeypatch.setattr(health, "notify_play", record_notify)
    sid = client.get(f"/api/media/{mid}/hls").json()["session"]
    notified.clear()
    assert client.post(f"/api/media/hls/{sid}/park").status_code == 204
    assert notified == []
    assert client.post(f"/api/media/hls/{sid}/back").status_code == 204
    assert notified == [1]


# ----- 4. Get & play race reopen keepalive


@pytest.mark.anyio
async def test_race_reopen_keepalive_refreshes_live_race_and_leaves_orphaned_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(race.time, "monotonic", lambda: clock[0])

    state = SimpleNamespace()
    live_hash = "a" * 40
    partner_hash = "b" * 40
    r = race.Race(account="ellis", kind="movie", identity="tt1234", handle=live_hash, started=950.0, asked=950.0)
    r.copies[live_hash] = race.Copy(live_hash, partner=False)
    r.copies[partner_hash] = race.Copy(partner_hash, partner=True)
    race._races(state)[live_hash] = r

    # 1. Reopen plan=True call with empty asked refreshes race.asked via pressed().
    race.pressed(state, "ellis", "movie", "tt1234", set())
    assert round(r.asked) == 1000
    await race._look(state, r)
    assert r.ended is False, "reopen keepalive must prevent _look() from killing live race partners"

    # 2. Advance clock past IDLE_SECONDS - 1; observe(..., play=True) with empty asked refreshes race.asked.
    clock[0] = 1029.0
    downloads = [{"hash": live_hash, "phase": "downloading", "stream": None}]
    torrents = [{"hash": live_hash, "downloaded": 1024, "size": 10_000, "num_seeds": 5, "num_leechs": 1}]
    race.observe(state, "ellis", "movie", "tt1234", set(), downloads, torrents, {}, play=True)
    assert round(r.asked) == 1029

    # 3. Normal browsing (play=False) does NOT refresh race.asked.
    clock[0] = 1045.0
    race.observe(state, "ellis", "movie", "tt1234", set(), downloads, torrents, {}, play=False)
    assert round(r.asked) == 1029

    # 4. Another account calling pressed/observe(play=True) never refreshes member M's race.
    race.pressed(state, "dad", "movie", "tt1234", set())
    race.observe(state, "dad", "movie", "tt1234", set(), downloads, torrents, {}, play=True)
    assert round(r.asked) == 1029

    # 5. Unlisted press copy is NOT refreshed by pressed(); decided winner is NOT refreshed by observe(play=True).
    r.copies[live_hash].unlisted_since = 1030.0
    clock[0] = 1046.0
    race.pressed(state, "ellis", "movie", "tt1234", set())
    assert round(r.asked) == 1029
    r.copies[live_hash].unlisted_since = None
    r.winner = live_hash
    race.observe(state, "ellis", "movie", "tt1234", set(), downloads, torrents, {}, play=True)
    assert round(r.asked) == 1029
    r.winner = None

    # 6. Explicitly orphaned race is NOT refreshed on reopen and ends in _look().
    r.orphaned = 1000.0
    r.asked = 950.0
    clock[0] = 1045.0
    removed: list[str] = []

    async def fake_remove(_st: Any, _race: race.Race, digest: str) -> None:
        removed.append(digest)

    monkeypatch.setattr(race, "_remove", fake_remove)
    race.pressed(state, "ellis", "movie", "tt1234", set())
    race.observe(state, "ellis", "movie", "tt1234", set(), downloads, torrents, {}, play=True)
    assert round(r.asked) == 950
    await race._look(state, r)
    await asyncio.sleep(0)
    assert r.ended is True and partner_hash in removed
