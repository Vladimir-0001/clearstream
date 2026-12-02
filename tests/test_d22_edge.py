"""Day 22, edge truth (docs/STREAMING.md "Day 22: edge truth"): the NAS's side of the player telling the truth at a
download's edge when qBittorrent freezes.

U22-3: after a freeze (the sandbox's fake qBittorrent `docker pause`d) playback-info kept answering
``download_unknown`` in 0.01 s for 29 s after qBittorrent answered again, so the player said "your NAS is slow to
answer" for half a minute too long. The 0.01 s answers were the qBittorrent client's breaker: a connect timeout in the
freeze opened it for BREAKER_SECONDS (30 s), and every ask failed at once without reaching qBittorrent. Now one ask
every BREAKER_TRIAL_SECONDS goes through, so qBittorrent's return is heard within seconds.
U22-2: a subtitle ask near a still-growing edge took 1.8-2.75 s (0.02-0.10 s elsewhere): each fresh read there waited
out ffmpeg's two read timeouts before it answered. It answers once the read has stopped past the playhead within
EDGE_ROOM of how far the download reaches.
(The player's half is tests/d22_edge.cjs.)
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import partial, subtitles, transcode
from app.qbit import BREAKER_SECONDS, BREAKER_TRIAL_SECONDS, QbitClient, QbitUnavailable
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

HASH = "e" * 40
NAME = "Show.S01E01.1080p.WEB.H264-GRP.mkv"


def _client(world: dict[str, Any], size: int = 1000) -> QbitClient:
    """A real QbitClient over a fake qBittorrent: ``world["down"]`` makes every connection time out (a frozen host)."""
    async def handler(request: httpx.Request) -> httpx.Response:
        if world["down"]:
            raise httpx.ConnectTimeout("frozen")
        world["asks"].append(request.url.path)
        path = request.url.path
        if path.endswith("/auth/login"):
            return httpx.Response(200, text="Ok.")
        if path.endswith("/app/version"):
            return httpx.Response(200, text="v5.1.0")
        if path.endswith("/torrents/info"):
            return httpx.Response(200, json=[{"hash": HASH, "progress": 0.5, "dlspeed": 4096, "save_path": "/downloads",
                                              "content_path": f"/downloads/{NAME}"}])
        if path.endswith("/torrents/files"):
            return httpx.Response(200, json=[{"index": 0, "name": NAME, "size": size, "progress": 0.5}])
        if path.endswith("/torrents/properties"):
            return httpx.Response(200, json={"piece_size": 16384})
        if path.endswith("/torrents/pieceStates"):
            return httpx.Response(200, json=[partial.HAVE])
        return httpx.Response(404)

    return QbitClient("http://qbit", "user", "password", transport=httpx.MockTransport(handler))


def _seconds_pass(qbit: QbitClient, seconds: float) -> None:
    """The breaker's clock moves on ``seconds`` (its own stamps, not the event loop's clock), past the 1 s read cache."""
    qbit._tried_at = getattr(qbit, "_tried_at", 0.0) - seconds  # (getattr: the check against the old client)
    qbit._down_until -= seconds
    qbit._read_cache.clear()


def _set_down(qbit: QbitClient, world: dict[str, Any], down: bool) -> None:
    """qBittorrent freezes (or thaws) a second or more after the last read (the read cache's second has passed)."""
    world["down"] = down
    qbit._read_cache.clear()


def test_the_breaker_lets_one_trial_through_and_closes_when_it_answers() -> None:
    """Before: after a connect timeout every call failed at once for BREAKER_SECONDS, qBittorrent back or not."""
    async def scenario() -> None:
        world: dict[str, Any] = {"down": False, "asks": []}
        qbit = _client(world)
        try:
            assert (await qbit.torrents())[0]["hash"] == HASH
            _set_down(qbit, world, True)
            with pytest.raises(QbitUnavailable):
                await qbit.torrents()  # the connect timeout opens the breaker
            world["down"] = False  # qBittorrent answers again
            world["asks"].clear()
            _seconds_pass(qbit, BREAKER_TRIAL_SECONDS / 2)
            with pytest.raises(QbitUnavailable, match="not responding"):
                await qbit.torrents()  # within the trial's wait: fails fast, nothing asked
            assert world["asks"] == []
            _seconds_pass(qbit, BREAKER_TRIAL_SECONDS / 2 + 0.1)
            assert (await qbit.torrents())[0]["hash"] == HASH, "the trial call reaches qBittorrent"
            assert await qbit.version() == "v5.1.0"  # and the breaker is closed: every call asks again
            assert "/api/v2/torrents/info" in world["asks"]
        finally:
            await qbit.aclose()

    asyncio.run(scenario())


def test_a_failed_trial_keeps_the_breaker_open_and_fast() -> None:
    """A trial that also times out opens the breaker again: the calls after it fail fast, as before."""
    async def scenario() -> None:
        world: dict[str, Any] = {"down": True, "asks": []}
        qbit = _client(world)
        try:
            with pytest.raises(QbitUnavailable):
                await qbit.torrents()
            _seconds_pass(qbit, BREAKER_TRIAL_SECONDS + 0.1)
            with pytest.raises(QbitUnavailable, match="timed out"):
                await qbit.torrents()  # the trial, still frozen
            with pytest.raises(QbitUnavailable, match="not responding"):
                await qbit.version()
            assert qbit._down_until - qbit._tried_at == pytest.approx(BREAKER_SECONDS)
        finally:
            await qbit.aclose()

    asyncio.run(scenario())


def test_playback_info_drops_download_unknown_once_qbittorrent_answers_after_a_freeze(
        mkv_client, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The route, with the real client over the fake: frozen -> ``download_unknown`` with the download as last known;
    qBittorrent back -> the next ask past BREAKER_TRIAL_SECONDS knows again (before: unknown for BREAKER_SECONDS)."""
    client, mid = mkv_client
    state = client.app.state.cs  # type: ignore[attr-defined]
    size = (Path(state.settings.downloads_dir) / NAME).stat().st_size
    world: dict[str, Any] = {"down": False, "asks": []}
    qbit = _client(world, size)
    monkeypatch.setattr(state, "qbit", qbit)
    partial.gate_for(state).pieces.qbit = qbit

    def info() -> dict[str, Any]:
        got = client.get(f"/api/media/{mid}/playback-info")
        assert got.status_code == 200, got.text
        return got.json()

    first = info()
    assert first["downloading"]["fraction"] > 0 and "download_unknown" not in first
    _set_down(qbit, world, True)
    frozen = info()
    assert frozen.get("download_unknown") is True and frozen["downloading"]["fraction"] == first["downloading"]["fraction"]
    world["down"] = False  # thawed
    _seconds_pass(qbit, BREAKER_TRIAL_SECONDS + 0.1)
    thawed = info()
    assert "download_unknown" not in thawed, f"still unknown {BREAKER_TRIAL_SECONDS + 0.1:.1f} s after the thaw: {thawed}"
    assert thawed["downloading"]["speed"] == 4096


# ---------- U22-2: a subtitle ask near a still-growing edge answers at once

needs_ffmpeg = pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")


def _near_edge(src: Path, folder: Path, at: float, reach):
    """A fresh ask at ``at`` through a gate that stops serving at half the 5:00 film (the download's edge, ~2:29): how
    long the answer took, the answer, and when the window's own run ended (cut) and how."""
    from tests.test_d21_subtitles import _stall_gate, _stored

    limit = src.stat().st_size // 2

    async def run():
        url, server = await _stall_gate(src, limit)
        try:
            begun = time.monotonic()
            body = await subtitles.vtt(src, "e0", folder / "cache", at=at, stored=_stored, source=url, reach=reach)
            answered = time.monotonic() - begun
            window = subtitles._windows[next(reversed(subtitles._windows))][-1]
            await asyncio.wait({window.task}, timeout=10)
            return answered, body, time.monotonic() - begun, window
        finally:
            for task in list(subtitles._window_tasks):
                task.cancel()
            subtitles._windows.clear()
            server.close()

    return asyncio.run(run())


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    if not transcode.available():
        pytest.skip("real FFmpeg/ffprobe not installed")
    from tests.test_d21_subtitles import _mkv

    return _mkv(tmp_path_factory.mktemp("film"))


@needs_ffmpeg
def test_an_ask_near_a_growing_edge_answers_once_the_read_stops_there(film, tmp_path):
    """The download reaches about where the read stops (2:30). Before: every fresh ask there waited out ffmpeg's two
    read timeouts for the cut (1.85 s here; 1.8-2.75 s in the sandbox), under "Loading…". Now the answer goes once the
    read has been still EDGE_STALLED past the playhead, with every line read and the edge where it got to; the run's
    own cut follows as before."""
    from tests.test_d21_subtitles import _copy, _covers, _edge

    for at in (130.0, 140.0):
        folder = tmp_path / str(int(at))
        folder.mkdir()
        answered, body, ended, window = _near_edge(_copy(film, folder), folder, at, lambda: 150.0)
        assert answered < ended - 0.6, f"at {at}: answered {answered:.2f} s, the run ended {ended:.2f} s (before: at its end)"
        assert b"Line at 140.5" in body and b"Line at 145.5" in body, body.decode()[-300:]
        edge = _edge(body)
        assert edge is not None and 145.5 <= edge <= window.end + 0.01, (edge, window.end)
        assert all(b <= edge + 0.01 for _a, b in _covers(body)), f"nothing covered past the edge: {_covers(body)}"
        assert window.cut and 145 < window.end < 152, "the run's own cut follows (day 21)"


@needs_ffmpeg
def test_an_ask_near_the_edge_with_no_reach_known_waits_for_the_cut_as_before(film, tmp_path):
    """The family's path: the reach not known (no map, no plan) is day 21's rule: the answer waits for the cut and says
    the edge where the run stopped, every line up to it."""
    from tests.test_d21_subtitles import _copy, _edge

    answered, body, ended, window = _near_edge(_copy(film, tmp_path), tmp_path, 140.0, lambda: None)
    assert window.cut
    assert _edge(body) == pytest.approx(window.end, abs=0.01)
    assert b"Line at 145.5" in body
