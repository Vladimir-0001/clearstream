"""Day 24, the stall at an episode's start (docs/STREAMING.md "Day 24: the stall at an episode's start").

Kestrelyn S1E1, a remux with a keyframe every 10 s, froze 10 s in for 10 s on beta and in a sandbox. Its first
playlist listed one 10.01 s segment: that was HLS_STARTUP_AHEAD (4 s) past the start, so the day-13 rule answered at
once, and hls.js played the one segment out before it reloaded the playlist. HLS_STARTUP_AHEAD now counts only with
HLS_STARTUP_LISTED (2) segments listed; one long segment is held for the next, at most HLS_STARTUP_HOLD (the day-13
bound). The players' half (hls.js reloading two target durations late) is tests/d24_first_reload.cjs.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import transcode
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture


def _session(directory: Path, start: float = 0.0, target: float = 0.0) -> transcode.HlsSession:
    return transcode.HlsSession("s", 1, directory, None, start=start, target=target)  # type: ignore[arg-type]


def _segments(directory: Path, *seconds: float) -> None:
    lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:10", '#EXT-X-MAP:URI="init.mp4"']
    for i, length in enumerate(seconds):
        (directory / f"seg{i:05d}.m4s").write_bytes(b"x")
        lines += [f"#EXTINF:{length:.6f},", f"seg{i:05d}.m4s"]
    (directory / "index.m3u8").write_text("\n".join(lines) + "\n")


def test_one_long_copied_gop_is_held_for_the_next_segment(tmp_path: Path) -> None:
    session = _session(tmp_path)
    _segments(tmp_path, 10.01)  # Kestrelyn S1E1's first segment, as its sandbox session wrote it
    assert not session.startup_ready(), "one 10 s segment: played out before the player's first reload (the stall)"
    assert session.startup_since is not None
    session.startup_since -= transcode.HLS_STARTUP_HOLD - 0.2
    assert not session.startup_ready()
    session.startup_since -= 0.2
    assert session.startup_ready(), "bounded: a slow disk still starts HLS_STARTUP_HOLD later, as on day 13"
    _segments(tmp_path, 10.01, 10.01)
    assert _session(tmp_path).startup_ready(), "two: at once"


def test_a_resume_inside_a_long_gop_is_held_too(tmp_path: Path) -> None:
    _segments(tmp_path, 10.0)
    assert not _session(tmp_path, start=80.0, target=84.0).startup_ready(), "6 s past it, in one segment"
    _segments(tmp_path, 10.0, 10.0)
    assert _session(tmp_path, start=80.0, target=84.0).startup_ready()


def test_short_segments_start_as_before(tmp_path: Path) -> None:
    # 2 s keyframes (most web releases, "All Eyes Open", every re-encode): two segments are the 4 s already.
    _segments(tmp_path, 2.0, 2.0)
    assert _session(tmp_path).startup_ready()
    _segments(tmp_path, 1.0, 1.0, 1.0)
    assert _session(tmp_path).startup_ready(), "three whole segments, however short"
    near = _session(tmp_path)
    _segments(tmp_path, 10.0)
    now = time.monotonic()
    assert near.startup_ready(now + transcode.HLS_STARTUP_HOLD), "day-13 review: no hold into the request's deadline"


_LONG_GOP_HLS = """
import pathlib, sys, time
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
head = "#EXTM3U\\n#EXT-X-TARGETDURATION:10\\n#EXT-X-PLAYLIST-TYPE:EVENT\\n#EXT-X-MAP:URI=\\"init.mp4\\"\\n"
(d / "seg00000.m4s").write_bytes(b"segment-0")
(d / "index.m3u8").write_text(head + "#EXTINF:10.010000,\\nseg00000.m4s\\n")
time.sleep(0.4)
(d / "seg00001.m4s").write_bytes(b"segment-1")
(d / "index.m3u8").write_text(head + "#EXTINF:10.010000,\\nseg00000.m4s\\n#EXTINF:10.010000,\\nseg00001.m4s\\n")
time.sleep(30)
"""


def test_the_first_playlist_of_a_long_gop_film_lists_two_segments(
        mkv_client: tuple[TestClient, int], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811 - fixture
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", _LONG_GOP_HLS, str(_a[-1])])
    body = client.get(f"/api/media/{mid}/hls").json()
    try:
        asked = time.monotonic()
        first = client.get(body["playlist"])
        assert first.status_code == 200
        assert "seg00001.m4s" in first.text, "before: answered with seg00000 alone (10 s), the player froze at 10 s"
        assert time.monotonic() - asked < transcode.HLS_STARTUP_HOLD + 1.5, "held only for the next segment"
    finally:
        client.delete(f"/api/media/hls/{body['session']}")
