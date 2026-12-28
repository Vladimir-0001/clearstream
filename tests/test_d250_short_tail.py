"""Bugfinder #250/#251 (docs/STREAMING.md "December 27: the empty last piece"). A conversion's grid listed a last
fragment of whatever was left after the last 6 s line: media 89 (3702.144 s) got a 0.144 s fragment 617, a run
started there wrote a 24-byte piece with no frame, and the phone got 422 every 4-8 s. Now no cut is listed within
TAIL_SECONDS of the end (the copy index's rule) and the encoder makes no keyframe after the last listed boundary,
so it writes no piece nobody listed."""
import math
import re
import shutil
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest

from app import vod
from app.routers.media import ENDED
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture


def _session(tmp_path: Path, duration: float) -> vod.VodSession:
    boundaries = vod._grid(duration)
    return vod.VodSession("s", tmp_path / "a.mkv", {"duration": duration}, 0, tmp_path, boundaries, 0.0,
                          boundaries[:-1])


@pytest.mark.parametrize(("duration", "count", "last"), [
    (3702.144, 617, (3696.0, 3702.144)),  # media 89: the 0.144 s tail joins the piece before it
    (3600.02, 600, (3594.0, 3600.02)),  # a tail under one frame (24 fps: 0.042 s)
    (3600.0, 600, (3594.0, 3600.0)),  # no tail: the plain 6 s grid, as before
    (3604.0, 601, (3600.0, 3604.0)),  # a tail of 4 s stays its own piece
    (2.5, 1, (0.0, 2.5)),  # a clip shorter than one piece
])
def test_grid_lists_no_fragment_shorter_than_the_tail_rule(duration, count, last):
    grid = vod._grid(duration)
    assert len(grid) - 1 == count and grid[-2:] == last and grid[0] == 0.0
    pieces = [b - a for a, b in pairwise(grid)]
    assert all(p == vod.SEGMENT_SECONDS for p in pieces[:-1])
    assert pieces[-1] < vod.SEGMENT_SECONDS + vod.TAIL_SECONDS
    assert duration < vod.TAIL_SECONDS or pieces[-1] > vod.TAIL_SECONDS or pieces[-1] == vod.SEGMENT_SECONDS


def _old_grid(duration: float) -> tuple[float, ...]:
    """The grid before the fix, as a release finds it on a phone: a 6 s line, then whatever was left."""
    return (*(float(t) for t in range(0, math.ceil(duration), 6)), duration)


@pytest.mark.usefixtures("fresh_playback")
def test_release_moment_the_old_playlist_s_piece_617_ends_cleanly(mkv_client, tmp_path):  # noqa: F811
    """The lead's release question: a phone still holds media 89's OLD playlist (618 pieces, the last 0.144 s) when the
    server restarts on the new grid, then asks for piece 617. Sessions live in memory only, so its id is unknown after
    the restart: a 404 with the ended words (the player's feed ends on a 404 and starts a new session, on the new grid),
    never the 422 it looped on. And a session on the new grid answers the same 404 for 617: past its last piece."""
    client, _mid = mkv_client
    old = _old_grid(3702.144)
    assert len(old) - 1 == 618 and math.isclose(old[-1] - old[-2], 0.144), "the old grid had a piece 617"
    sid = "0123456789abcdef01234567"
    assert vod.get(sid) is None and vod.parked(sid) is None, "a restart keeps no session"
    for name in ("init00617.mp4", "seg00617.m4s", "index.m3u8"):
        answer = client.get(f"/api/media/hls/{sid}/{name}")
        assert (answer.status_code, answer.json()["detail"]) == (404, ENDED), name
    new = _session(tmp_path, 3702.144)
    vod._sessions[new.id] = new
    try:
        for name in ("init00617.mp4", "seg00617.m4s"):
            answer = client.get(f"/api/media/hls/{new.id}/{name}")
            assert answer.status_code == 404, f"{name}: past the new grid's last piece, not a 422"
    finally:
        vod._sessions.pop(new.id, None)


def test_media_89_playlist_ends_on_a_6_144_s_piece(tmp_path):
    text = _session(tmp_path, 3702.144).manifest().decode()
    infs = re.findall(r"#EXTINF:([0-9.]+),", text)
    assert len(infs) == 617 and infs[-1] == "6.144000"
    assert "#EXT-X-TARGETDURATION:7" in text and "seg00617" not in text and "seg00616.m4s" in text


@pytest.mark.parametrize(("boundaries", "begin", "expected"), [
    ((0.0, 6.0, 12.144), 0.0, "expr:if(lt(t,9.000),gte(t,n_forced*6),0)"),
    ((0.0, 6.0, 12.144), 6.0, "expr:if(lt(t,3.000),gte(t,n_forced*6),0)"),
    ((0.0, 6.0, 12.0), 0.0, "expr:if(lt(t,9.000),gte(t,n_forced*6),0)"),
])
def test_keyframes_stop_after_the_last_listed_boundary(boundaries, begin, expected):
    assert vod._grid_keyframes(boundaries, begin) == expected


def _real_ffmpeg() -> str | None:
    path = shutil.which("ffmpeg")
    if not path:
        return None
    try:
        out = subprocess.run([path, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=20)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return None
    return path if out.returncode == 0 and "libx264" in out.stdout else None


SOURCES = {  # name: (duration, lavfi video graph); two grid pieces each, the last one up to 9 s
    "media-89-like 0.144 s tail": (12.144, "testsrc2=s=160x90:r=24:d=12.144"),
    "tail under a frame": (12.02, "testsrc2=s=160x90:r=24:d=12.02"),
    "no tail": (12.0, "testsrc2=s=160x90:r=24:d=12.0"),
    "30 fps, 8.9 s last piece (GOP 250 = 8.3 s)": (14.9, "testsrc2=s=160x90:r=30:d=14.9"),
    "60 fps, scene change in the last piece": (
        14.9, "testsrc2=s=160x90:r=60:d=12[a];mandelbrot=s=160x90:r=60,trim=duration=2.9,setpts=PTS-STARTPTS[b];"
              "[a][b]concat=n=2:v=1"),
}


@pytest.mark.skipif(_real_ffmpeg() is None, reason="needs a real ffmpeg with libx264")
@pytest.mark.parametrize("name", list(SOURCES))
@pytest.mark.parametrize("index", [0, 1])
def test_a_real_run_writes_only_the_listed_pieces_and_keeps_the_last_frames(tmp_path, name, index):
    ffmpeg = _real_ffmpeg()
    duration, graph = SOURCES[name]
    src = tmp_path / "src.mkv"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", graph, "-f", "lavfi", "-i",  # noqa: S603
                    f"sine=d={duration}", "-c:v", "libx264", "-preset", "ultrafast", "-g", "1000",
                    "-c:a", "aac", "-shortest", str(src)], check=True, timeout=60)
    grid = vod._grid(duration)
    assert len(grid) == 3  # two pieces: 0-6 and 6-end
    begin = grid[index]
    out = tmp_path / "out"
    out.mkdir()
    # The conversion's CPU encoder settings (transcode.py: veryfast + zerolatency when not ultrafast): scene cuts on.
    subprocess.run([ffmpeg, "-v", "error", "-ss", f"{begin:.3f}", "-i", str(src), "-c:v", "libx264",  # noqa: S603
                    "-preset", "veryfast", "-tune", "zerolatency",
                    "-force_key_frames", vod._grid_keyframes(grid, begin), *vod.GRID_ONLY_KEYFRAMES, "-c:a", "aac",
                    "-f", "hls", "-hls_time", str(vod.SEGMENT_SECONDS), "-hls_segment_type", "fmp4",
                    "-hls_playlist_type", "vod", "-start_number", str(index),
                    "-hls_segment_filename", str(out / "seg%05d.m4s"), str(out / "p.m3u8")],
                   check=True, timeout=60)
    written = sorted(int(p.stem[3:]) for p in out.glob("seg*.m4s"))
    assert written == list(range(index, len(grid) - 1)), "no piece nobody listed"
    infs = [float(x) for x in re.findall(r"#EXTINF:([0-9.]+),", (out / "p.m3u8").read_text())]
    assert math.isclose(begin + sum(infs), duration, abs_tol=0.1), "the last listed piece keeps the final frames"
