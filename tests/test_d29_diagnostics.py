"""Day 29 (owner: tapping Options 5-6 times opens the player's diagnostics; docs/PLAYBACK-STATS.md "Day 29"):
playback-info's ``downloading`` says what downloads the copy (``holder``): the opening engine or qBittorrent, read
from the router as everything else does (``partial.engine_holds``). The player's half is tests/d29_pip.cjs."""

from __future__ import annotations

from typing import Any

import pytest

from tests.test_d21_download import HASH, downloading  # noqa: F401 - fixture
from tests.test_transcode import mkv_client  # noqa: F401 - fixture


def test_playback_info_says_what_downloads_the_copy(downloading, mkv_client, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Fails before (no ``holder``), passes after."""
    ask, _look, _age = downloading
    client, _mid = mkv_client
    qbit = client.app.state.cs.qbit  # type: ignore[attr-defined]
    assert ask()["downloading"]["holder"] == "qbittorrent", "no engine router (the flag off): qBittorrent"
    opening = object()
    routed: dict[str, Any] = {HASH: opening}
    monkeypatch.setattr(qbit, "opening", opening, raising=False)
    monkeypatch.setattr(qbit, "engine_for", lambda info_hash: routed.get(info_hash), raising=False)
    assert ask()["downloading"]["holder"] == "engine", "the router gives this torrent to the opening engine"
    routed.clear()
    assert ask()["downloading"]["holder"] == "qbittorrent", "a torrent the router leaves to qBittorrent"


def test_only_the_admin_hears_the_household_stream_count(authed) -> None:
    """Day 29 review: the panel row left in the P0, but ``/stats`` still told every member how many screens the house
    plays (``streams``/``encoding``). Fails before (a member's answer has both), passes after."""
    from tests.test_accounts import create, member
    from tests.test_d15_server import _cleanup, _session

    create(authed)
    rowan = member(authed)
    mine, theirs = _session("admin"), _session("rowan")
    try:
        admin = authed.get(f"/api/media/hls/{mine.id}/stats").json()
        assert {"streams", "encoding"} <= admin.keys() and admin["streams"] >= 2, admin
        own = rowan.get(f"/api/media/hls/{theirs.id}/stats")
        assert own.status_code == 200, own.text
        assert not {"streams", "encoding"} & own.json().keys(), own.json()
        assert "served" in own.json(), "the member still gets their own session's stats"
    finally:
        _cleanup()
