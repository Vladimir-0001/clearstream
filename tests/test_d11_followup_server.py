"""Day 11 follow-up, server (docs/STREAMING.md "Day 11 follow-up: server").

1. U11-3: ``low`` of a small film the copy plays was no smaller (283 KB per 2 s, ~1.13 Mbit/s, against a 1.08 Mbit/s
   file), so Auto's step-down cost 12 s of black for nothing. ``low`` of a copied film is now refused with
   ``LOW_NOT_LOWER`` (code "not_lower") unless its most is at most 70 % of the file's own rate, and playback-info says
   so up front (``low_code``). Family films at 5-10 Mbit/s keep ``low``.
2. U11-4: the too-many-screens card called a screen that had asked nothing for over a minute (a laptop lid closed
   mid-film) "playing". Past ``TAKER_QUIET_SECONDS`` without a request it now says it *was* playing and how long the
   NAS hasn't heard from it; the day-10 namesake words stay.
3. U11-8: ``low`` of a mono film was 3 dB quieter than the copy (-24.1 against -21.1 dBFS): ``-ac 2`` spreads mono over
   both sides at -3 dB. A mono soundtrack is now copied to both sides at its own level (``MONO_TO_STEREO``).
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import gpu, transcode, vod
from app.routers import media
from tests.test_accounts import create
from tests.test_d7_screens import CHROME, SAFARI, _screen
from tests.test_d8_server import CONVERT, COPY, fake_hls, nvenc  # noqa: F401 - shared fixtures
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

DURATION = 1234.5  # tests.test_transcode._probe's


def _bytes(mbit: float, duration: float = DURATION) -> int:
    """A file of ``mbit`` Mbit/s over ``duration`` seconds."""
    return int(mbit * 1e6 * duration / 8)


# ----- 1. U11-3: a lower quality only when it is clearly lower


def test_low_of_a_small_copied_film_is_refused_as_not_lower(monkeypatch, nvenc) -> None:  # noqa: F811
    # The user team's film: 1.08 Mbit/s. Before: low was given (and came out at 1.13 Mbit/s).
    assert transcode.low_refused(COPY, account="rowan", signin="phone", size=_bytes(1.08)) == transcode.LOW_NOT_LOWER
    assert transcode.LOW_CODES[transcode.LOW_NOT_LOWER] == "not_lower"
    assert len(transcode.LOW_NOT_LOWER) <= transcode.TEXT_MAX
    # The margin: low's most (1.17 Mbit/s) at most 70 % of the file's rate, so from about 1.67 Mbit/s up.
    assert transcode.low_refused(COPY, size=_bytes(1.6)) == transcode.LOW_NOT_LOWER
    assert transcode.low_refused(COPY, size=_bytes(1.8)) is None
    # Family films at 5-10 Mbit/s keep low, and native VOD decides alike.
    for mbit in (5, 10):
        assert transcode.low_refused(COPY, size=_bytes(mbit)) is None
        assert transcode.low_refused(COPY, size=_bytes(mbit), event=False) is None
    assert transcode.low_refused(COPY, size=_bytes(1.08), event=False) == transcode.LOW_NOT_LOWER
    # It never changes for this film, so it decides before the converters (and isn't turned into LOW_PARKED).
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False))
    assert transcode.low_refused(COPY, size=_bytes(1.08)) == transcode.LOW_NOT_LOWER
    assert transcode.screen_reason(transcode.LOW_NOT_LOWER, "phone", 1) == transcode.LOW_NOT_LOWER


def test_what_decides_nothing_keeps_today_s_answer(nvenc) -> None:  # noqa: F811
    assert transcode.low_refused(COPY) is None, "no size given (a downloading file): as before"
    assert transcode.low_refused(COPY, size=68) is None, "68 bytes over 20 minutes: a wrong size, not a film"
    assert transcode.low_refused(COPY | {"duration": None}, size=_bytes(1.08)) is None, "no duration: as before"
    # A film auto converts plays the converter's output, whose rate the file's doesn't tell: low as before.
    assert transcode.low_refused(CONVERT, size=_bytes(1.08)) is None
    assert transcode.low_refused(COPY | transcode.FORCED, size=_bytes(1.08)) is None
    assert transcode.low_refused(COPY | {"video": None}, size=_bytes(1.08)) == transcode.LOW_NO_PICTURE


@pytest.fixture
def sized_client(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> Any:
    """``mkv_client`` with a (sparse) file of a chosen rate: ``make(mbit)`` -> (client, media id)."""
    root = Path(authed.app.state.cs.settings.downloads_dir)  # type: ignore[attr-defined]
    monkeypatch.setattr(transcode, "available", lambda: True)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _probe(MKV))

    def make(mbit: float) -> tuple[TestClient, int]:
        name = f"Small.Film.{int(mbit * 100)}.2017.1080p.H264.mkv"
        with (root / name).open("wb") as f:
            f.write(b"\x1a\x45\xdf\xa3")
            f.truncate(_bytes(mbit))  # sparse: costs no disk
        authed.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
        transcode._probe_cache.clear()
        found = authed.get("/api/media", params={"q": f"Small Film {int(mbit * 100)}"}).json()["items"]
        return authed, found[0]["id"]

    return make


def test_route_low_of_a_small_copied_film_plays_the_copy_with_not_lower(sized_client, fake_hls, nvenc) -> None:  # noqa: F811
    client, small = sized_client(1.08)
    info = client.get(f"/api/media/{small}/playback-info").json()
    assert info.get("low_code") == "not_lower", info
    body = client.get(f"/api/media/{small}/hls", params={"quality": "low"}).json()
    # Before: "quality": "low", and a GPU re-encode no smaller than the copy.
    assert body["quality"] == "auto", body
    assert (body["quality_reason"], body["quality_code"]) == (transcode.LOW_NOT_LOWER, "not_lower")
    assert info["low_reason"] == transcode.LOW_NOT_LOWER
    assert [i["copy_video"] for i in fake_hls] == [True], "the copy, with no re-encode tried"
    vod_body = client.get(f"/api/media/{small}/hls", params={"quality": "low", "native_vod": "true"}).json()
    assert (vod_body["quality"], vod_body.get("quality_code")) == ("auto", "not_lower")
    assert [transcode.quality(m.info) for m in vod._sessions.values()] == ["auto"]
    # A 6 Mbit/s film still steps down.
    client, big = sized_client(6)
    assert "low_code" not in client.get(f"/api/media/{big}/playback-info").json()
    body = client.get(f"/api/media/{big}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "low" and "quality_reason" not in body


# ----- 2. U11-4: a screen not heard from is not called playing


def _taken_after_quiet(authed: TestClient, mid: int, quiet: float, namesake: bool = True) -> dict[str, Any]:
    """The phone's card after a Chrome screen took its place and then asked nothing for ``quiet`` seconds."""
    create(authed)
    phone, desk_b = _screen(authed, SAFARI), _screen(authed, CHROME)
    url = f"/api/media/{mid}/hls?native_vod=true&force=true"
    p = phone.get(url).json()["session"]
    other = _screen(authed, CHROME if namesake else SAFARI.replace("iPhone", "iPad"))
    assert other.get(url).status_code == 200
    vod._sessions[p].last_fragment -= vod.PLAYING_SECONDS + 1  # the phone paused
    b = desk_b.get(url).json()["session"]  # desk B takes the phone's place
    assert phone.get(url).status_code == 409
    vod._sessions[b].last_access -= quiet  # its lid closed this long ago
    return phone.get("/api/media/screens/taken").json()


def test_a_screen_not_heard_from_was_playing(mkv_client) -> None:  # noqa: F811
    authed, mid = mkv_client
    try:
        taken = _taken_after_quiet(authed, mid, 25)
        text = taken["text"]
        # Before: "Your other screen (Chrome on Linux, playing Show S1 · E1) took this screen's place just now: ...
        # Play here instead to stop it there, or watch here once one of your screens stops."
        assert text.startswith("Your other screen (Chrome on Linux, was playing Show S1 · E1) took this screen's "
                               "place just now: "), text
        assert re.search(r"Your NAS hasn't heard from it for 2[5-9] s\. Play here instead to watch here\.$", text), text
        assert "once one of your screens stops" not in text and len(text) <= transcode.TEXT_MAX
        assert taken["holds"] is True and 25 <= taken["quiet"] < 30
        # The web player's "at <clock time>" rewrite still finds the spot (app.js TAKEN_WHEN).
        assert re.search(r"took this screen's place (just now|\d+ s ago)(?=:)", text)
    finally:
        vod._sessions.clear()
        vod._reaper = None


def test_a_screen_heard_from_lately_is_still_playing(mkv_client) -> None:  # noqa: F811
    authed, mid = mkv_client
    try:
        taken = _taken_after_quiet(authed, mid, media.TAKER_QUIET_SECONDS - 5)  # one heartbeat late: still playing
        assert taken["text"].startswith("Your other screen (Chrome on Linux, playing Show S1 · E1) took"), taken
        assert taken["text"].endswith("Play here instead to stop it there, or watch here once one of your screens "
                                      "stops.") and "quiet" not in taken
    finally:
        vod._sessions.clear()
        vod._reaper = None


def test_a_screen_with_no_namesake_not_heard_from_for_minutes(mkv_client) -> None:  # noqa: F811
    authed, mid = mkv_client
    try:
        text = _taken_after_quiet(authed, mid, 130, namesake=False)["text"]
        assert text.startswith("Your other screen (Chrome on Linux) took this screen's place just now: "), text
        assert text.endswith("Your NAS hasn't heard from it for 2 minutes. Play here instead to watch here."), text
    finally:
        vod._sessions.clear()
        vod._reaper = None


def test_a_waiting_request_or_a_stream_is_not_silence() -> None:
    movie = vod.VodSession.__new__(vod.VodSession)
    vars(movie).update(owner="desk", account="rowan", last_access=time.monotonic() - 60, pending={})
    vod._sessions["m"] = movie
    try:
        assert 59 < media._quiet_for("desk", "rowan") < 62
        assert media._quiet_for("desk", "marlo") is None, "only the account's own sessions"
        movie.pending = {3: object()}  # a fragment still being made for its request
        assert media._quiet_for("desk", "rowan") is None
        movie.pending = {}
        transcode._seats.append(transcode.StreamSeat("rowan", "desk", started=True))  # a progressive stream
        assert media._quiet_for("desk", "rowan") is None
    finally:
        vod._sessions.pop("m", None)
        transcode._seats.clear()


# ----- 3. U11-8: a mono film's low is as loud as its copy


def _value(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


@pytest.mark.parametrize("encoder", [gpu.CPU, gpu.NVENC, gpu.CUDA])
def test_low_of_a_mono_film_copies_it_to_both_sides(tmp_path: Path, encoder: str) -> None:
    mono = transcode.plan(_probe(MKV, audio=[("aac", 1)]), "video/x-matroska")
    args = transcode.hls_args(tmp_path / "a.mkv", mono | transcode.LOW, 0, 0, tmp_path, encoder=encoder)
    # Before: "-af aresample=async=1:first_pts=0" alone, and -ac 2 put mono on each side at -3 dB.
    assert _value(args, "-af") == f"{transcode.TOLERANT_AUDIO},pan=stereo|c0=c0|c1=c0"
    assert (_value(args, "-ac"), _value(args, "-b:a")) == ("2", "128k")
    # Stereo and surround keep FFmpeg's own mix (the copy of 5.1 is converted the same way, so they match).
    for channels in (2, 6):
        other = transcode.plan(_probe(MKV, audio=[("aac", channels)]), "video/x-matroska")
        assert _value(transcode.hls_args(tmp_path / "a.mkv", other | transcode.LOW, 0, 0, tmp_path,
                                         encoder=encoder), "-af") == transcode.TOLERANT_AUDIO
    # The silent stage has no soundtrack to filter.
    silent = transcode.hls_args(tmp_path / "a.mkv", mono | transcode.LOW, 0, 0, tmp_path, encoder=encoder,
                                audio_stage="silent")
    assert "-af" not in silent


def _tool(name: str) -> str:
    return shutil.which(name) or name


def _mean_db(path: Path, channel: int) -> float:
    out = subprocess.run([_tool("ffmpeg"), "-hide_banner", "-nostdin", "-i", str(path), "-af",  # noqa: S603
                          f"pan=mono|c0=c{channel},volumedetect", "-f", "null", "-"],
                         capture_output=True, timeout=60, check=True).stderr.decode()
    return float(re.search(r"mean_volume: (-?[\d.]+) dB", out)[1])  # type: ignore[index]


@pytest.mark.skipif(not transcode.available(), reason="needs ffmpeg")
@pytest.mark.parametrize("stage", ["decode", "coerce"])
def test_a_real_low_of_a_mono_film_is_as_loud_as_the_copy(tmp_path: Path, stage: str) -> None:
    film = tmp_path / "mono.mkv"
    # The sandbox's films: a 440 Hz sine (mono) at -21.1 dBFS, as the user team measured the copy.
    subprocess.run([_tool("ffmpeg"), "-v", "error", "-nostdin", "-f", "lavfi", "-i",  # noqa: S603
                    "testsrc2=size=320x180:rate=24:duration=6", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=48000:duration=6", "-c:v", "libx264", "-preset", "ultrafast",
                    "-threads", "2", "-c:a", "aac", "-b:a", "128k", str(film)], check=True, timeout=120)
    info = transcode.plan(transcode._run_ffprobe(film), "video/x-matroska")
    assert info["copy_video"] and info["audio"][0]["channels"] == 1
    out = tmp_path / "hls"
    out.mkdir()
    subprocess.run(transcode.hls_args(film, info | transcode.LOW, 0, 0, out, audio_stage=stage),  # noqa: S603
                   check=True, capture_output=True, timeout=180)
    joined = tmp_path / "joined.mp4"
    joined.write_bytes((out / "init.mp4").read_bytes() + b"".join(s.read_bytes() for s in sorted(out.glob("seg*.m4s"))))
    source = _mean_db(film, 0)
    left, right = _mean_db(joined, 0), _mean_db(joined, 1)
    # Before: -24.1 dB on each side against the copy's -21.1.
    assert abs(left - source) <= 0.5 and abs(right - source) <= 0.5, (source, left, right)
