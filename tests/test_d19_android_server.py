"""Day 19 Android fixes, server side (docs/PLAY-NOW.md "Day 19: Android fixes", D19-3).

Device QA froze the NAS at an Up next hand-over; playback-info's qBittorrent read (the piece map of the next episode,
still downloading) ran out of time across the freeze, and the answer said "qBittorrent is unavailable. Check that the
container is running." of a running one. A timeout is now said as one (busy or slow, try again), distinct from a
qBittorrent that can't be reached.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from app import partial
from app.qbit import QbitClient
from app.routers import media
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

UNAVAILABLE = "qBittorrent is unavailable. Check that the container is running."


def _qbit(fail: Exception) -> QbitClient:
    """A real client whose qBittorrent signs in and then fails ``pieceStates`` with [fail]."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        raise fail

    return QbitClient("http://qbit.test", "u", "p", transport=httpx.MockTransport(handler))


@pytest.fixture
def downloading(mkv_client, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """The film's playback-info as for a file a download still writes: its piece map asked of [qbit]."""
    client, mid = mkv_client
    pf = partial.PartialFile("a" * 40, 0, Path("/x.mkv"), 1 << 30, 0, 1 << 20)
    holder: dict[str, QbitClient] = {}

    async def source(_state: Any, _path: Path, _row: Any, *, playing: bool = True) -> tuple[str, str, partial.PartialFile]:
        return "http://127.0.0.1:1/gate", "gate-key", pf

    class Pieces:
        async def get(self, info_hash: str, *_a: Any) -> list[int]:
            return await holder["qbit"].piece_states(info_hash)

        def frozen(self) -> bool:  # day 22 (partial.Pieces.frozen): not known frozen before this look
            return False

    monkeypatch.setattr(media, "_partial_source", source)
    monkeypatch.setattr(partial, "gate_for", lambda _state: type("G", (), {"pieces": Pieces()})())

    def ask(fail: Exception) -> httpx.Response:
        holder["qbit"] = _qbit(fail)
        return client.get(f"/api/media/{mid}/playback-info")

    return ask


def test_a_qbittorrent_timeout_is_said_as_one_with_a_retry_after(downloading) -> None:
    """Fails before the fix (the "unavailable … container is running" words), passes after."""
    got = downloading(httpx.ReadTimeout("read timed out"))
    assert got.status_code == 503
    assert got.json()["detail"] == "qBittorrent didn’t answer in time (it may be busy). Try again in a moment."
    assert got.json()["detail"] != UNAVAILABLE
    assert got.headers["Retry-After"] == "5"
    # A pool that ran out of time is the same: a running qBittorrent, slow.
    assert downloading(httpx.PoolTimeout("pool")).json()["detail"] == media.QBIT_SLOW_WORDS


def test_an_unreachable_qbittorrent_keeps_its_words(downloading) -> None:
    for fail in (httpx.ConnectError("refused"), httpx.ConnectTimeout("no answer to the connect")):
        got = downloading(fail)
        assert got.status_code == 503 and got.json()["detail"] == UNAVAILABLE, fail


def test_a_readable_file_is_unchanged(mkv_client) -> None:  # noqa: F811
    client, mid = mkv_client
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert body["mode"] == "remux" and body["convertible"] and body["duration"] == 1234.5


def test_the_hand_off_plan_still_calls_playback_info_by_name() -> None:
    """The availability plan (search -> Get & play's hand-off) calls ``playback_info`` by name; the route keeps it."""
    import inspect

    params = list(inspect.signature(media.playback_info).parameters)
    # Day 27 review (M1): ``play``, a player's ask after a press. The plan is a look and leaves it at its default.
    # Bugfinder #257 (docs/CHANNELS.md): ``channel``, last and off by default, only marks the file for a TV channel;
    # the answer itself (``_playback_info``) never sees it, so a caller that doesn't know it gets the same answer and
    # saves its place as before (test_257_channels.py::test_a_caller_that_never_sends_channel_plays_and_saves_as_before).
    assert params == ["media_id", "request", "state", "session", "hevc", "play", "channel"]
    assert params[:-1] == list(inspect.signature(media._playback_info).parameters)
    assert inspect.signature(media.playback_info).parameters["play"].default is False
    assert inspect.signature(media.playback_info).parameters["channel"].default is False
    from app.routers import entertainment

    plan = inspect.getsource(entertainment.handoff_plans)
    assert "play=" not in plan, "Get & play's plan says it plays"
    assert "channel=" not in plan, "Get & play's plan says it is a channel"
