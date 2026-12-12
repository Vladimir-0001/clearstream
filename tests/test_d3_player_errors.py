"""Day 3, player errors (docs/IOS-PLAYBACK.md "Day 3: player errors"), the server's part of U5.

``/playback-info`` answered ``{"mode": "unreadable", "reason": "This file isn't playable yet. It may still be
downloading."}`` for a finished library file that no download was writing (the user team's "Sandbox Garbage Film").
"May still be downloading" is now said only for a file an unfinished download is writing; a finished one "can't be
read (it may be damaged or in an unsupported format)", and when the download client doesn't answer the words say both.
``still_downloading`` tells the player which (True, False, or None for unknown).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app import partial, transcode
from app.qbit import QbitError
from app.routers import media
from tests.test_transcode import _probe, mkv_client  # noqa: F401 - fixture


@pytest.fixture
def garbage(mkv_client, monkeypatch):  # noqa: F811
    """A library file ffprobe finds no video in (what it says of random bytes, or a mostly-zero partial file)."""
    client, mid = mkv_client
    transcode._probe_cache.clear()
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _probe("eac3", vcodec=None, audio=[("eac3", 4)]))
    yield client, mid
    transcode._probe_cache.clear()


def test_a_finished_file_that_cant_be_read_says_so(garbage, monkeypatch) -> None:
    client, mid = garbage

    async def none(_state: Any, _path: Path, torrents: Any = None) -> None:
        return None  # the download client knows of no unfinished download writing it

    monkeypatch.setattr(partial, "find", none)
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert body["mode"] == "unreadable" and not body["convertible"]
    # Day 31 P0 (docs/PLAY-NOW.md "Day 31: a copy that can't play"): what is true and what happens next, no jargon
    assert body["reason"] == "This copy can’t be played."  # a look (no `play`) lists nothing in Library health
    assert body["still_downloading"] is False
    assert "downloading" not in body["reason"]


def test_unknown_when_the_download_client_does_not_answer(garbage, monkeypatch) -> None:
    client, mid = garbage

    async def down(_state: Any, _path: Path, torrents: Any = None) -> None:
        raise QbitError("qBittorrent is not reachable")

    monkeypatch.setattr(partial, "find", down)
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert body["still_downloading"] is None
    assert body["reason"] == "This copy can’t be played right now. If it is still downloading, try again in a moment."


def test_a_file_a_download_is_still_writing_keeps_may_still_be_downloading(garbage, monkeypatch) -> None:
    client, mid = garbage
    pf = partial.PartialFile("a" * 40, 0, Path("/x.mkv"), 1 << 30, 0, 1 << 20)

    async def source(_state: Any, _path: Path, _row: Any, *, playing: bool = True) -> tuple[str, str, partial.PartialFile]:
        return "http://127.0.0.1:1/gate", "gate-key", pf

    class Pieces:
        async def get(self, *_a: Any) -> list[int]:
            return [2] * 10

        def frozen(self) -> bool:  # day 22 (partial.Pieces.frozen): qBittorrent answers here
            return False

    monkeypatch.setattr(media, "_partial_source", source)
    monkeypatch.setattr(partial, "gate_for", lambda _state: type("G", (), {"pieces": Pieces()})())
    monkeypatch.setattr(partial, "readiness", lambda *_a, **_k: {"ready": True, "head_fraction": 0.01})
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert body["mode"] == "unreadable"
    assert body["reason"] == "This file isn’t playable yet. It may still be downloading."
    assert body["still_downloading"] is True


def test_a_readable_file_is_unchanged(mkv_client) -> None:  # noqa: F811
    client, mid = mkv_client  # ffprobe finds H.264 video in an MKV
    body = client.get(f"/api/media/{mid}/playback-info").json()
    assert body["mode"] == "remux" and "still_downloading" not in body


# U2's repair: the player's forced re-encode (`force=true`) converts the audio too. In the sandbox the damaged film's
# re-encode still failed at once, "PIPELINE_ERROR_DECODE: Failed to send audio packet for decoding": its broken AAC
# packets were copied as they were.
def test_a_forced_reencode_converts_the_audio_as_well(tmp_path: Path) -> None:
    info = transcode.plan(_probe("matroska,webm", audio=[("aac", 2)]), "video/x-matroska")
    copied = transcode.hls_args(tmp_path / "a.mkv", info, 0, 0, tmp_path)
    assert copied[copied.index("-c:v") + 1] == "copy" and copied[copied.index("-c:a") + 1] == "copy"
    forced = transcode.hls_args(tmp_path / "a.mkv", info | transcode.FORCED, 0, 0, tmp_path)
    assert forced[forced.index("-c:v") + 1] != "copy" and forced[forced.index("-c:a") + 1] == "aac"
    progressive = transcode.ffmpeg_args(tmp_path / "a.mkv", info | transcode.FORCED, 12, 0)
    assert progressive[progressive.index("-c:a") + 1] == "aac"


def test_the_hls_route_forces_both(mkv_client, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    seen: list[dict[str, Any]] = []

    async def fake_start(path: Path, info: dict[str, Any], *a: Any, **k: Any) -> Any:
        seen.append(info)
        raise transcode.TranscodeBusy("stop here")

    monkeypatch.setattr(transcode, "start_hls", fake_start)
    assert client.get(f"/api/media/{mid}/hls", params={"force": "true"}).status_code == 503
    assert client.get(f"/api/media/{mid}/hls").status_code == 503
    assert [(i["copy_video"], i.get("copy_audio", True)) for i in seen] == [(False, False), (True, True)]
