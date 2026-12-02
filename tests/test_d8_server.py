"""Day 8, server team (docs/STREAMING.md, docs/EPISODES.md, docs/PERFORMANCE.md, docs/LIBRARY-HEALTH.md "Day 8: server").

1. U6-5: ``quality=low`` on ``GET /api/media/{id}/hls``: a 480p, 1 Mbit/s re-encode for a slow link, on event HLS and
   native VOD, on every encoder; the answer says which quality it plays, and why when ``low`` was not given.
2. ``next`` in ``/display``: the show's next episode on the NAS, matched by the catalog or not (the web player found
   it itself, only for unmatched shows; the TV and phone apps couldn't); two unmatched shows of one name and year in
   overlapping folders are two cards.
3. A TV's pending or denied sign-in poll in a disk stall: it waited the default 5 s for the write lock and answered
   500; now a denied (or expired) one answers at once from its read, and a pending one 503 with the disk's words.
4. Per-indexer answer times in source health (``health()["answer_times"]``, Connections' ``GET /api/catalogs``),
   including the queries a 20 s cap cut off, so the cap can be tuned with data. The cap itself is unchanged.
5. The administrator's ``/api/health`` counts the players' ``left_reload`` and refused ``pip`` reports per account
   and device (``player_reports``); a member's doesn't carry them. (The page's half: tests/d8_server.cjs.)
6. Stored problem results of files checked before their download was complete (PT-16's old effect) are removed at
   start, so those files read "unchecked" and are checked again once complete; nothing else is touched.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any

import pytest

from app import db as dbmod
from app import devicecode, display, gpu, health, transcode, vod
from tests.helpers import screen
from tests.test_d5_applehevc import IPHONE_APP, films  # noqa: F401 - shared fixture
from tests.test_d7_stall import hold_write_lock
from tests.test_episodes_library import (  # noqa: F401 - fixture
    CH_DIR,
    CH_FILES,
    KESTRELYN,
    INB_DIR,
    INB_FILES,
    HALFWAY,
    _local,
    _media,
    net,
)
from tests.test_security_d6 import household  # noqa: F401 - shared fixture
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

COPY = transcode.plan(_probe(MKV), "video/x-matroska")  # 1080p H.264: auto copies it
CONVERT = transcode.plan(_probe(MKV, vcodec="hevc", pix="yuv420p10le", height=2160), "video/x-matroska")
UHD_COPY = transcode.plan(_probe(MKV, vcodec="hevc", pix="yuv420p10le", height=2160), "video/x-matroska", hevc=True)


@pytest.fixture
def nvenc(monkeypatch) -> None:
    """NVENC detected and working, no GPU session in use (production's GPU)."""
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=True, decode=True, reason="test"))
    monkeypatch.setattr(gpu, "_active", 0)


def _value(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


# ----- 1. the low profile's arguments


@pytest.mark.parametrize("encoder", [gpu.CPU, gpu.NVENC, gpu.CUDA])
@pytest.mark.parametrize("mobile", [False, True])
def test_low_fits_480p_at_1_mbit_on_every_encoder_with_auto_s_keyframes(tmp_path: Path, encoder: str,
                                                                       mobile: bool) -> None:
    keyframes = 6 if mobile else 2
    args = transcode.hls_args(tmp_path / "a.mkv", COPY | transcode.LOW, 0, 0, tmp_path, encoder=encoder,
                              keyframes=keyframes, mobile=mobile)
    auto = transcode.hls_args(tmp_path / "a.mkv", COPY | transcode.FORCED, 0, 0, tmp_path, encoder=encoder,
                              keyframes=keyframes, mobile=mobile)
    assert _value(args, "-c:v") != "copy" and "w=854:h=480:force_original_aspect_ratio=decrease" in _value(args, "-vf")
    assert (_value(args, "-maxrate"), _value(args, "-bufsize")) == ("1M", "2M")
    assert _value(args, "-force_key_frames") == _value(auto, "-force_key_frames") == f"expr:gte(t,n_forced*{keyframes})"
    assert (_value(args, "-c:a"), _value(args, "-b:a"), _value(args, "-ac")) == ("aac", "128k", "2")
    # Day 4's damage tolerance, as the forced re-encode has it.
    assert "-max_error_rate" in args and _value(args, "-af") == transcode.TOLERANT_AUDIO
    if encoder == gpu.CUDA:
        assert _value(args, "-vf").startswith("scale_cuda=") and _value(args, "-vf").endswith("format=nv12:passthrough=0")
    if encoder == gpu.CPU:
        assert (_value(args, "-preset"), _value(args, "-threads")) == ("veryfast", "2")
    # auto is unchanged: 1080p box, no 1 Mbit/s cap, 192k audio
    assert "-vf" not in auto or "w=" not in _value(auto, "-vf"), "a 1080p film fits auto's box as it is"
    assert _value(auto, "-b:a") == "192k" and ("-maxrate" not in auto or _value(auto, "-maxrate") == "8M")


def test_a_small_film_is_never_scaled_up(tmp_path: Path) -> None:
    small = transcode.plan(_probe(MKV), "video/x-matroska")
    small["video"] = small["video"] | {"width": 640, "height": 360}
    args = transcode.hls_args(tmp_path / "a.mkv", small | transcode.LOW, 0, 0, tmp_path, encoder=gpu.NVENC)
    assert "-vf" not in args and _value(args, "-maxrate") == "1M"
    cuda = transcode.hls_args(tmp_path / "a.mkv", small | transcode.LOW, 0, 0, tmp_path, encoder=gpu.CUDA)
    assert _value(cuda, "-vf") == "scale_cuda=format=nv12:passthrough=0"


# ----- 1. when low is given


class _Encoder:
    """A running encoder as far as the session tables look (stop_hls kills and waits for it)."""
    returncode: int | None = None
    encoder = gpu.CPU

    def kill(self) -> None:
        self.returncode = -9

    async def wait(self) -> int:
        return -9


def _held(account: str, signin: str, *, encoding: bool = True, playing: bool = True) -> transcode.HlsSession:
    session = transcode.HlsSession(f"{account}-{signin}", 1, Path("/nonexistent"), _Encoder(),  # type: ignore[arg-type]
                                   encoding=encoding, account=account, signin=signin)
    if not playing:
        session.last_access -= transcode.HLS_ACTIVE_SECONDS + 1
        session.last_fragment -= transcode.PLAYING_SECONDS + 1
    transcode._hls[session.id] = session
    return session


def test_a_film_auto_converts_always_gets_low(monkeypatch) -> None:
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False))  # on the CPU too: it costs less than auto there
    _held("marlo", "tv"), _held("quill", "tv")  # the server's two re-encodes are in use
    assert transcode.low_refused(CONVERT, account="rowan", signin="phone") is None
    assert transcode.low_refused(COPY | transcode.FORCED, account="rowan", signin="phone") is None


def test_a_copy_gets_low_when_a_slot_is_free_or_only_idle_ones_are_held(monkeypatch, nvenc) -> None:
    # Day 10: three slots, since an optional low never takes the last one (tests/test_d10_server.py).
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 3)
    assert transcode.low_refused(COPY, account="rowan", signin="phone") is None
    _held("marlo", "tv")
    assert transcode.low_refused(COPY, account="rowan", signin="phone") is None
    _held("quill", "tv", playing=False)  # idle: any start may stop it
    assert transcode.low_refused(COPY, account="rowan", signin="phone") is None
    _held("rowan", "phone")  # this screen's own re-encode: its new start replaces it
    assert transcode.low_refused(COPY, account="rowan", signin="phone") is None


def test_a_copy_keeps_auto_when_low_would_stop_someone_s_film(monkeypatch, nvenc) -> None:
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    _held("marlo", "tv"), _held("marlo", "phone")  # marlo holds both, past its share of 1: a share victim
    assert transcode.low_refused(COPY, account="rowan", signin="phone") == transcode.LOW_BUSY
    transcode._hls.clear()
    _held("marlo", "tv"), _held("quill", "tv")  # both within their share, playing
    assert transcode.low_refused(COPY, account="rowan", signin="phone") == transcode.LOW_BUSY
    transcode._hls.clear()
    _held("rowan", "tv"), _held("rowan", "laptop")  # this account's own two other screens convert
    assert transcode.low_refused(COPY, account="rowan", signin="phone") == transcode.LOW_BUSY
    # native VOD (day 9: offered there too, on a held GPU session): refused while every re-encode is in use
    assert transcode.low_refused(COPY, account="rowan", signin="phone", event=False) == transcode.LOW_BUSY


def test_a_copy_needs_a_free_gpu_session_for_low_and_a_file_without_picture_has_none(monkeypatch, nvenc) -> None:
    assert transcode.low_refused(UHD_COPY) is None and transcode.low_refused(COPY) is None
    monkeypatch.setattr(gpu, "_active", gpu.max_sessions())  # every GPU session in use: low would run on the CPU
    assert transcode.low_refused(COPY) == transcode.LOW_GPU_BUSY  # day 12: its own reason (tests/test_d12_server.py)
    assert transcode.low_refused(CONVERT, event=False) is None, "auto converts it on the CPU then too"
    monkeypatch.setattr(gpu, "_active", 0)
    monkeypatch.setattr(gpu, "_status", gpu.Status(encode=False))  # no NVENC
    monkeypatch.setattr(transcode, "CPU_LOW_PIXEL_RATE", 0)  # day 18: nor a CPU that takes it (test_d18_server.py)
    assert transcode.low_refused(UHD_COPY) == transcode.LOW_NO_GPU
    assert transcode.low_refused(COPY) == transcode.LOW_NO_GPU
    audio_only = transcode.plan(_probe(MKV, vcodec=None), "audio/x-matroska")
    assert transcode.low_refused(audio_only) == transcode.LOW_NO_PICTURE
    for words in (transcode.LOW_BUSY, transcode.LOW_NO_GPU, transcode.LOW_NO_PICTURE, transcode.LOW_NO_VOD,
                  transcode.LOW_GPU_FAILED):
        assert len(words) <= transcode.TEXT_MAX


# ----- 1. the route


_FAKE_HLS = """
import pathlib, sys
d = pathlib.Path(sys.argv[1])
(d / "init.mp4").write_bytes(b"init")
(d / "seg00000.m4s").write_bytes(b"segment-0")
(d / "seg00001.m4s").write_bytes(b"segment-1")
(d / "index.m3u8").write_text("#EXTM3U\\n#EXT-X-MAP:URI=\\"init.mp4\\"\\n#EXTINF:2.0,\\nseg00000.m4s\\n")
import time; time.sleep(30)
"""


@pytest.fixture
def fake_hls(monkeypatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def fake_args(path: Path, info: dict[str, Any], start: float, audio: int, directory: Path, **_k: Any) -> list[str]:
        seen.append(info)
        return [sys.executable, "-c", _FAKE_HLS, str(directory)]

    monkeypatch.setattr(transcode, "hls_args", fake_args)
    return seen


def test_route_event_hls_low_plays_low_and_says_so(mkv_client, fake_hls, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "low" and "quality_reason" not in body
    assert transcode.quality(fake_hls[-1]) == "low" and fake_hls[-1]["copy_video"] is False
    assert transcode._hls[body["session"]].quality == "low" and transcode._hls[body["session"]].encoding
    assert client.get(f"/api/media/hls/{body['session']}/stats").json()["quality"] == "low"
    plain = client.get(f"/api/media/{mid}/hls").json()
    assert plain["quality"] == "auto" and "quality_reason" not in plain and fake_hls[-1]["copy_video"] is True
    assert client.get(f"/api/media/hls/{plain['session']}/stats").json()["quality"] == "auto"
    assert client.get(f"/api/media/{mid}/hls", params={"quality": "high"}).status_code == 422


def test_route_low_refused_keeps_the_copy_and_says_why(mkv_client, fake_hls, monkeypatch, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    _held("marlo", "tv"), _held("quill", "tv")
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "auto" and body["quality_reason"] == transcode.LOW_BUSY
    assert fake_hls[-1]["copy_video"] is True and {"marlo-tv", "quill-tv"} <= set(transcode._hls), "nobody stopped"


def test_route_a_low_start_refused_after_all_plays_the_copy(mkv_client, fake_hls, monkeypatch, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    real = transcode.start_hls

    async def refuse_encodes(path, info, *a, **k):
        if not info["copy_video"]:
            raise transcode.TranscodeBusy("The NAS is busy converting other films right now; try again in a moment")
        return await real(path, info, *a, **k)

    monkeypatch.setattr(transcode, "start_hls", refuse_encodes)
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "auto" and body["quality_reason"] == transcode.LOW_BUSY and "session" in body
    # a film auto converts too: auto would be refused the same way, so the refusal is the answer
    assert client.get(f"/api/media/{mid}/hls", params={"quality": "low", "force": "true"}).status_code == 503


def test_route_native_vod_low_converts_on_its_6_s_grid(mkv_client, nvenc) -> None:  # noqa: F811
    client, mid = mkv_client
    # A film auto converts (force); day 9: one auto copies gets low there too (tests/test_d9_quality.py).
    copy = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "native_vod": "true"}).json()
    assert copy["quality"] == "low" and "quality_reason" not in copy
    assert transcode.quality(vod._sessions[copy["session"]].info) == "low"
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low", "native_vod": "true", "force": "true"}).json()
    assert body["timeline"] == "vod" and body["quality"] == "low"
    movie = vod._sessions[body["session"]]
    assert transcode.quality(movie.info) == "low" and movie.info["copy_video"] is False
    assert movie.boundaries[1] - movie.boundaries[0] == vod.SEGMENT_SECONDS
    stats = client.get(f"/api/media/hls/{body['session']}/stats", params={"playback_token": movie.token})
    assert stats.json()["quality"] == "low"
    auto = client.get(f"/api/media/{mid}/hls", params={"native_vod": "true"}).json()
    assert auto["quality"] == "auto" and "quality_reason" not in auto


# ----- 1. a real conversion


def _tool(name: str) -> str:
    return shutil.which(name) or name


def _run(*args: str, timeout: float) -> bytes:
    return subprocess.run(args, check=True, capture_output=True, timeout=timeout).stdout  # noqa: S603 - fixed tools


def _probed(path: Path) -> dict[str, Any]:
    return json.loads(_run(_tool("ffprobe"), "-v", "error", "-show_format", "-show_streams", "-of", "json",
                           str(path), timeout=30))


@pytest.mark.skipif(not transcode.available(), reason="needs ffmpeg")
def test_a_real_low_conversion_is_480p_under_its_cap(tmp_path: Path) -> None:
    film = tmp_path / "noisy.mkv"
    # 8 s of 1280x720 noise: the hardest picture there is for a bitrate cap.
    _run(_tool("ffmpeg"), "-v", "error", "-nostdin", "-f", "lavfi", "-i",
         "testsrc2=size=1280x720:rate=24,noise=alls=60:allf=t", "-f", "lavfi", "-i",
         "sine=frequency=440:sample_rate=48000", "-t", "8", "-c:v", "libx264", "-preset", "ultrafast",
         "-threads", "2", "-c:a", "aac", "-ac", "2", str(film), timeout=120)
    info = transcode.plan(_probed(film), "video/x-matroska")
    assert info["copy_video"], "auto would copy it"
    out = tmp_path / "hls"
    out.mkdir()
    _run(*transcode.hls_args(film, info | transcode.LOW, 0, 0, out), timeout=180)
    segments = sorted(out.glob("seg*.m4s"))
    joined = tmp_path / "joined.mp4"
    joined.write_bytes((out / "init.mp4").read_bytes() + b"".join(s.read_bytes() for s in segments))
    probed = _probed(joined)
    video = next(s for s in probed["streams"] if s["codec_type"] == "video")
    audio = next(s for s in probed["streams"] if s["codec_type"] == "audio")
    assert (video["codec_name"], video["width"], video["height"]) == ("h264", 852, 480)  # 16:9, even
    assert (audio["codec_name"], audio["channels"]) == ("aac", 2)
    seconds = float(probed["format"]["duration"])
    video_bytes = sum(s.stat().st_size for s in segments)
    # 1 Mbit/s video + 128 kbit/s audio, with room for the VBV's first second and the boxes
    assert video_bytes * 8 / seconds < 1.5e6, video_bytes * 8 / seconds
    assert len(segments) >= 3, "2 s segments, as auto's"


# ----- 2. next in /display


def _file(media_root: Path, rel: str) -> None:
    path = media_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)


def _ids(client) -> dict[str, int]:
    return {i["rel_path"]: i["id"] for i in client.get("/api/media", params={"page_size": 100}).json()["items"]}


@pytest.fixture(autouse=True)
def _named_afresh():
    """display.describe keeps its answers per (media id, path) for 10 minutes, across tests: a test's files (the same
    ids and paths in every database) would be named as an earlier test named them."""
    display._cache.clear()
    yield
    display._cache.clear()


def _next(client, media_id: int) -> dict[str, Any] | None:
    return client.get(f"/api/media/{media_id}/display").json()["next"]


def test_a_catalog_show_names_its_next_episode_on_the_nas(net) -> None:  # noqa: F811
    client = net.client
    _local(client, KESTRELYN)  # its title sheet was opened: the catalog knows it (describe matches it from the cache)
    _local(client, HALFWAY)
    ids = _media(client)
    assert client.get(f"/api/media/{ids[CH_FILES[0]]}/display").json()["title_id"] == KESTRELYN, "the matched path"
    nxt = _next(client, ids[CH_FILES[0]])
    own = client.get(f"/api/media/{ids[CH_FILES[1]]}/display").json()  # the heading E02's own player shows
    # Day 15: ``next.subtitle`` keeps the day-8 form for the installed apps (display.day8_label), plus the name alone.
    assert nxt == {"media_id": ids[CH_FILES[1]], "season": 1, "episode": 2, "last": 2, "title": "Kestrelyn",
                   "subtitle": display.day8_label(own["subtitle"]), "episode_title": display.episode_name(own["subtitle"])
                   } and own["subtitle"].startswith("S1 E2") and nxt["subtitle"].startswith("S1 · E2")
    assert _next(client, ids[CH_FILES[2]]) is None, "E04 isn't on the NAS"
    # Mr Halfway: E01's next is E02; E02 has none (the special is never next)
    one, two = (ids[name.rsplit("/", 1)[-1]] for name in INB_FILES[1:])
    assert _next(client, one)["media_id"] == two and _next(client, two) is None
    shown = client.get(f"/api/media/{one}/display").json()
    assert (shown["title_id"], shown["season"], shown["episode"]) == (HALFWAY, 1, 1), "describe is unchanged"


def test_a_catalog_show_s_next_may_be_in_another_folder_named_differently(net, media_root) -> None:  # noqa: F811
    client = net.client
    _local(client, KESTRELYN)
    _file(media_root, "Kestrelyn.S01E04.720p.HDTV.x264/Kestrelyn.S01E04.720p.HDTV.x264.mkv")
    client.app.state.cs.indexer.scan()
    ids = _media(client)
    assert _next(client, ids[CH_FILES[2]])["media_id"] == ids["Kestrelyn.S01E04.720p.HDTV.x264.mkv"]


def test_an_unmatched_show_names_its_next_episode(net, media_root) -> None:  # noqa: F811
    client = net.client
    for n in (1, 2, 3):
        _file(media_root, f"Sandbox Show/Season 01/Sandbox Show S01E0{n}.mkv")
    _file(media_root, "Sandbox Show/Season 02/Sandbox Show S02E01.mkv")
    _file(media_root, "Sandbox Show/Specials/Sandbox Show S00E01.mkv")
    client.app.state.cs.indexer.scan()
    ids = _ids(client)
    first = ids["Sandbox Show/Season 01/Sandbox Show S01E01.mkv"]
    assert _next(client, first) == {"media_id": ids["Sandbox Show/Season 01/Sandbox Show S01E02.mkv"], "season": 1,
                                    "episode": 2, "last": 2, "title": "Sandbox Show", "subtitle": "S1 · E2",
                                    "episode_title": ""}  # day 15: the day-8 form kept here, and the name alone
    assert _next(client, ids["Sandbox Show/Season 01/Sandbox Show S01E03.mkv"])["media_id"] == \
        ids["Sandbox Show/Season 02/Sandbox Show S02E01.mkv"], "the next season"
    assert _next(client, ids["Sandbox Show/Season 02/Sandbox Show S02E01.mkv"]) is None
    assert _next(client, ids["Sandbox Show/Specials/Sandbox Show S00E01.mkv"]) is None, "a special has no next"


def test_a_multi_episode_file_s_next_comes_after_its_last(net, media_root) -> None:  # noqa: F811
    client = net.client
    _file(media_root, "Pack Show/Pack Show S01E01-E02.mkv")
    _file(media_root, "Pack Show/Pack Show S01E02.mkv")
    _file(media_root, "Pack Show/Pack Show S01E03.mkv")
    client.app.state.cs.indexer.scan()
    ids = _ids(client)
    assert _next(client, ids["Pack Show/Pack Show S01E01-E02.mkv"])["media_id"] == ids["Pack Show/Pack Show S01E03.mkv"]


def test_two_unmatched_shows_of_one_name_are_two_cards_with_their_own_next(net, media_root) -> None:  # noqa: F811
    client = net.client
    for n in (1, 2):
        _file(media_root, f"Home Videos/Season 01/Home Videos S01E0{n}.mkv")
    for n in (1, 4):
        _file(media_root, f"Grandpa Tapes/Home Videos S01E0{n}.mkv")
    client.app.state.cs.indexer.scan()
    ids = _ids(client)
    cards = [i for i in client.get("/api/library", params={"kind": "series", "q": "Home Videos"}).json()["items"]]
    assert sorted(len(c["files"]) for c in cards) == [2, 2], "was one card of four files, E01 twice"
    assert all(len({f["media"]["rel_path"].split("/")[0] for f in c["files"]}) == 1 for c in cards)
    assert _next(client, ids["Home Videos/Season 01/Home Videos S01E01.mkv"])["media_id"] == \
        ids["Home Videos/Season 01/Home Videos S01E02.mkv"]
    assert _next(client, ids["Grandpa Tapes/Home Videos S01E01.mkv"])["media_id"] == \
        ids["Grandpa Tapes/Home Videos S01E04.mkv"], "its own folder's, not the other show's E02"


def test_season_packs_in_their_own_folders_stay_one_show(net, media_root) -> None:  # noqa: F811
    client = net.client
    _file(media_root, "Pack Show S01 1080p/Pack Show S01E01.mkv")
    _file(media_root, "Pack Show S02 1080p/Pack Show S02E01.mkv")
    client.app.state.cs.indexer.scan()
    ids = _ids(client)
    [card] = client.get("/api/library", params={"kind": "series", "q": "Pack Show"}).json()["items"]
    assert len(card["files"]) == 2
    assert _next(client, ids["Pack Show S01 1080p/Pack Show S01E01.mkv"])["media_id"] == \
        ids["Pack Show S02 1080p/Pack Show S02E01.mkv"]


def test_an_episode_still_downloading_is_never_next(net, media_root, monkeypatch) -> None:  # noqa: F811
    client = net.client
    for n in (1, 2, 3):
        _file(media_root, f"Sandbox Show/Season 01/Sandbox Show S01E0{n}.mkv")
    client.app.state.cs.indexer.scan()
    ids = _ids(client)
    state = client.app.state.cs
    coming = {"hash": "a" * 40, "name": "Sandbox Show S01E02.mkv", "progress": 0.4,
              "content_path": f"{state.settings.qbit_save_path}/Sandbox Show/Season 01/Sandbox Show S01E02.mkv"}

    async def torrents(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return [coming]

    monkeypatch.setattr(state.qbit, "torrents", torrents)
    assert _next(client, ids["Sandbox Show/Season 01/Sandbox Show S01E01.mkv"])["media_id"] == \
        ids["Sandbox Show/Season 01/Sandbox Show S01E03.mkv"], "E02 is still coming: E03 is the next on the NAS"


# ----- 3. device sign-in polls in a disk stall


@pytest.fixture
def tv(authed):
    other = screen(authed)   # day 22: never restarts or shuts down the app (tests/helpers.py "Screen")
    yield other
    other.__exit__(None, None, None)


@pytest.fixture
def short_waits(monkeypatch) -> None:
    """The default lock wait 0.5 s (5 s in production) and the poll's own 0.3 s (1 s), so a 1.5 s hold is "longer"."""
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_MS", 500)
    monkeypatch.setattr(devicecode, "POLL_WRITE_WAIT_MS", 300, raising=False)  # new on day 8


def _start(tv) -> dict[str, Any]:
    resp = tv.post("/api/auth/device/start", json={"client": "Clearstream TV (webOS)"})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _poll(tv, code: str) -> tuple[Any, float]:
    started = time.monotonic()
    resp = tv.post("/api/auth/device/poll", json={"device_code": code})
    return resp, time.monotonic() - started


def test_a_pending_poll_in_a_stall_says_the_disk_is_busy_and_then_waits_on(authed, tv, short_waits, caplog) -> None:
    d = _start(tv)
    holder = hold_write_lock(authed, 1.5)
    caplog.set_level(logging.WARNING)
    resp, took = _poll(tv, d["device_code"])
    # Was: 500 "database is locked" after the default lock wait.
    assert resp.status_code == 503, resp.text
    assert resp.headers["Retry-After"] == "5"
    assert (resp.json()["detail"], resp.json()["reason"]) == ("Your NAS is busy writing to its disk. Try again in a "
                                                             "moment.", "disk")
    assert took < 1.2, took
    assert any(getattr(r, "kind", "") == "device-poll" for r in caplog.records)
    holder.join()
    again, _ = _poll(tv, d["device_code"])
    assert again.status_code == 428 and again.json()["status"] == "pending", "the code waits on, untouched"


def test_a_denied_poll_in_a_stall_answers_declined_at_once(authed, tv, short_waits) -> None:
    d = _start(tv)
    assert authed.post("/api/auth/device/deny", json={"user_code": d["user_code"]}).status_code == 200
    holder = hold_write_lock(authed, 1.5)
    resp, took = _poll(tv, d["device_code"])
    assert resp.status_code == 403 and resp.json()["detail"] == "Sign-in was declined.", resp.text  # was 500
    assert took < 1.2, took
    holder.join()
    # The delete couldn't run in the stall: the next poll says it again and removes it, as a denied read always did.
    assert _poll(tv, d["device_code"])[0].status_code == 403
    assert _poll(tv, d["device_code"])[0].status_code == 410


def test_an_unknown_code_in_a_stall_is_expired_at_once(authed, tv, short_waits) -> None:
    holder = hold_write_lock(authed, 1.5)
    resp, took = _poll(tv, "x" * 43)
    holder.join()
    assert resp.status_code == 410 and took < 1.2, (resp.text, took)


def test_polls_out_of_a_stall_are_unchanged(authed, tv) -> None:
    d = _start(tv)
    assert _poll(tv, d["device_code"])[0].status_code == 428
    assert _poll(tv, d["device_code"])[0].status_code == 429, "too fast, as before"
    assert authed.post("/api/auth/device/approve", json={"user_code": d["user_code"]}).status_code == 200
    time.sleep(devicecode.MIN_POLL_GAP)
    assert _poll(tv, d["device_code"])[0].status_code == 200
    assert _poll(tv, d["device_code"])[0].status_code == 410, "once"


# ----- 4. per-indexer answer times in source health


def _index(http) -> Any:
    from app.providers.catalog import CatalogConfig, CatalogProvider

    return CatalogProvider(http, CatalogConfig(id="catalog_index", name="Index", url="http://index.example/api"))


def test_each_query_s_answer_time_is_kept_and_logged_even_when_a_cap_cuts_it(caplog) -> None:
    import asyncio

    import httpx

    delays = {"fast": 0.05, "slow": 0.4, "broken": 0.0}

    async def response(request):
        who = request.url.path.split("/")[-3] if "/indexers/" in request.url.path else "fast"
        await asyncio.sleep(delays[who])
        if who == "broken":
            return httpx.Response(500)
        return httpx.Response(200, text="<rss><channel/></rss>")

    caplog.set_level(logging.INFO, logger="app.providers.catalog")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(response), timeout=12) as http:
            provider = _index(http)
            provider.config = provider.config.model_copy(update={"url": "http://index.example/api/v2.0/indexers/all/results/torznab"})
            for _ in range(3):
                await provider.find({"t": "movie"}, timeout=5, indexer="fast")
            await provider.find({"t": "movie"}, timeout=5, indexer="slow")
            with pytest.raises(asyncio.TimeoutError):  # the top-up's 20 s cap, in small
                await asyncio.wait_for(provider.find({"t": "movie"}, timeout=5, indexer="slow"), 0.1)
            with pytest.raises(Exception):  # noqa: B017 - the source's own error, whatever its words
                await provider.find({"t": "movie"}, timeout=5, indexer="broken")
            return provider

    provider = asyncio.run(run())
    rows = {r["indexer"]: r for r in provider.health()["answer_times"]}
    assert set(rows) == {"fast", "slow", "broken"}
    fast, slow, broken = rows["fast"], rows["slow"], rows["broken"]
    assert (fast["queries"], fast["answered"], fast["unanswered"]) == (3, 3, 0) and 0.04 < fast["median_s"] < 0.4
    assert (slow["queries"], slow["answered"], slow["unanswered"]) == (2, 1, 1)
    assert 0.35 < slow["max_s"] < 1.5 and 0.05 < slow["waited_s"] < 0.4, "the cut one: longer than it was waited for"
    assert (broken["answered"], broken["failed"]) == (0, 1)
    assert provider.health()["answer_times"][0]["indexer"] == "slow", "slowest median first"
    lines = [r for r in caplog.records if r.getMessage() == "indexer answered"]
    assert sorted(r.ended for r in lines) == ["answered"] * 4 + ["cut", "failed"]  # type: ignore[attr-defined]
    assert all(r.source == "catalog_index" and isinstance(r.seconds, float) for r in lines)  # type: ignore[attr-defined]
    # health's verdicts are unchanged by the times: a cut query is no outcome of its own
    assert provider.health()["status"] in {"ok", "slow", "failing"} and "broken" not in provider.health()["slow"]


def test_the_percentiles_and_the_window() -> None:
    from app.providers import catalog

    provider = _index(None)
    now = time.time()
    kept: deque[tuple[float, float, str]] = provider.times.setdefault("", deque(maxlen=catalog.TIMES_KEPT))
    for n, seconds in enumerate([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 19.0]):
        kept.append((now - 10 + n, seconds, "answered"))
    provider.times[""].appendleft((now - catalog.HEALTH_WINDOW - 60, 99.0, "answered"))  # too old to describe it
    provider.times[""].append((now, 20.0, "cut"))
    [row] = provider.answer_times()
    assert (row["indexer"], row["queries"], row["answered"]) == ("", 11, 10)
    assert (row["median_s"], row["p90_s"], row["max_s"], row["unanswered"], row["waited_s"]) == (6.0, 19.0, 19.0, 1, 20.0)


def test_connections_shows_the_answer_times(authed, upstream) -> None:
    import httpx

    upstream.routes["index.example/api"] = lambda request: httpx.Response(200, text="<rss><channel></channel></rss>")
    authed.put("/api/catalogs", json={"id": "catalog_index", "name": "Index", "url": "http://index.example/api"})
    authed.get("/api/search", params={"provider": "catalog_index", "q": "x"})
    health = next(c for c in authed.get("/api/catalogs").json() if c["id"] == "catalog_index")["health"]
    [row] = health["answer_times"]
    assert row["indexer"] == "" and row["answered"] == 1 and row["median_s"] is not None


# ----- 5. left_reload and refused pip, per device

LEFT = {"event": "left_reload", "mode": "remux", "engine": "mms", "position": 554.8, "reason": "decode",
        "trigger": "hidden", "code": 3, "waited_ms": 0}
PIP = {"event": "pip", "mode": "remux", "engine": "mms", "position": 61.5}


def _diag(client, mid: int, body: dict[str, Any]) -> int:
    return client.post(f"/api/media/{mid}/diagnostic", json=body, headers={"User-Agent": IPHONE_APP}).status_code


def _device(client) -> str:
    state = client.app.state.cs
    token = client.cookies.get(state.settings.cookie_name)
    with state.db.connect() as conn:
        return conn.execute("SELECT client FROM sessions WHERE token_hash = ?",
                            (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()["client"]


def test_reloads_and_refused_pip_are_counted_per_device_for_the_administrator(household) -> None:  # noqa: F811
    admin, who, ids = household
    sister, mallory, mid = who["sister"], who["mallory"], ids["H264"]
    for _ in range(3):
        assert _diag(sister, mid, LEFT) == 204
    assert _diag(sister, mid, PIP | {"pip": "refused", "error": "NotAllowedError: no"}) == 204
    for step in ("requested", "entered", "left"):  # Picture in Picture's other steps are no trouble
        assert _diag(sister, mid, PIP | {"pip": step}) == 204
    assert _diag(sister, mid, {"event": "start", "mode": "remux"}) == 204
    assert _diag(mallory, mid, PIP | {"pip": "refused", "error": "NotAllowedError: no"}) == 204
    reports = admin.get("/api/health").json()["player_reports"]
    assert [(r["account"], r["device"], r["left_reload"], r["pip_refused"]) for r in reports] == [
        ("mallory", _device(mallory), 0, 1), ("sister", _device(sister), 3, 1)], "newest first"
    assert all(r["last_at"] >= r["first_at"] > 0 for r in reports)
    assert "player_reports" not in sister.get("/api/health").json(), "the administrator's only"


def test_a_report_in_a_disk_stall_is_still_204_and_simply_not_counted(household, monkeypatch) -> None:  # noqa: F811
    admin, who, ids = household
    monkeypatch.setattr(health, "REPORT_WRITE_WAIT_MS", 100)
    holder = hold_write_lock(admin, 1.0)
    assert _diag(who["sister"], ids["H264"], LEFT) == 204  # was never a 500: the count gives up after its 100 ms
    holder.join()
    assert admin.get("/api/health").json()["player_reports"] == []


# ----- 6. results stored from files still downloading


def _bad(state, mid: int, checked_at: float, status: str = "bad") -> None:
    with state.db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (mid,)).fetchone()
    health.store(state.db, mid, row["rel_path"], row["size"], row["mtime"],
                 {"version": health.VERSION, "status": status, "checked_at": checked_at,
                  "issues": [{"code": "decode_errors", "severity": status, "message": "34770 decoding errors"}]})


def _torrent(state, name: str, *, progress: float, completion_on: float = -1) -> dict[str, Any]:
    return {"hash": name.encode().hex()[:40].ljust(40, "0"), "name": name, "progress": progress,
            "completion_on": completion_on, "state": "downloading" if progress < 1 else "uploading",
            "content_path": f"{state.settings.qbit_save_path}/{name}", "save_path": state.settings.qbit_save_path}


@pytest.fixture
def downloads(authed, media_root, fake_qbit):
    names = ["Still.Coming.2024.mkv", "Done.Later.2024.mkv", "Done.Before.2024.mkv", "No.Torrent.2024.mkv",
             "Fine.2024.mkv", "Pack.S01/Pack.S01E01.mkv"]
    for name in names:
        _file(media_root, name)
    state = authed.app.state.cs
    state.indexer.scan()
    ids = _ids(authed)
    checked = health.PT16_SINCE - 3600  # stored before PT-16 (day-8 review: later results are never looked at)
    for name in names:
        _bad(state, ids[name], checked, "ok" if name.startswith("Fine") else "bad")
    for t in (_torrent(state, "Still.Coming.2024.mkv", progress=0.4),
              _torrent(state, "Done.Later.2024.mkv", progress=1, completion_on=checked + 600),  # finished after
              _torrent(state, "Done.Before.2024.mkv", progress=1, completion_on=checked - 600),  # finished before
              _torrent(state, "Fine.2024.mkv", progress=0.5),
              _torrent(state, "Pack.S01", progress=0.7)):
        fake_qbit.torrents[t["hash"]] = t
    return authed, state, ids


def test_results_of_files_checked_while_downloading_are_removed_once(downloads) -> None:
    import asyncio

    client, state, ids = downloads
    monitor = health.HealthMonitor(state)
    assert asyncio.run(monitor.clear_unfinished()) == 3
    status = {name: health.stored(state.db, mid)["status"] for name, mid in ids.items() if "/" not in name
              or name.startswith("Pack")}
    assert status == {"Still.Coming.2024.mkv": "unchecked", "Done.Later.2024.mkv": "unchecked",
                      "Pack.S01/Pack.S01E01.mkv": "unchecked",  # a pack still coming: checked again once complete
                      "Done.Before.2024.mkv": "bad",  # checked after its download completed: a true result
                      "No.Torrent.2024.mkv": "bad",  # in no download: its history is unknown, kept
                      "Fine.2024.mkv": "ok"}  # only problem results are touched
    assert asyncio.run(health.HealthMonitor(state).clear_unfinished()) == 0, "idempotent"


def test_without_qbittorrent_nothing_is_removed_and_it_is_asked_again(downloads, fake_qbit) -> None:
    import asyncio

    import httpx

    _client, state, ids = downloads
    fake_qbit.fail_with = httpx.ConnectError("refused")
    monitor = health.HealthMonitor(state)
    assert asyncio.run(monitor.clear_unfinished()) is None and monitor.cleared is None
    assert health.stored(state.db, ids["Still.Coming.2024.mkv"])["status"] == "bad"


def test_a_result_stored_after_the_read_is_never_removed(downloads) -> None:
    _client, state, ids = downloads
    rows = health._problem_rows(state.db)
    mid = ids["Still.Coming.2024.mkv"]
    _bad(state, mid, time.time())  # a new check landed between the read and the removal
    assert health.clear_results(state.db, rows, [mid]) == 0
    assert health.stored(state.db, mid)["status"] == "bad"


def test_the_rule_alone() -> None:
    rows = [{"media_id": 1, "checked_at": 100.0, "rel_path": "A/a.mkv"},
            {"media_id": 2, "checked_at": 100.0, "rel_path": "B.mkv"},
            {"media_id": 3, "checked_at": 100.0, "rel_path": "C.mkv"},
            {"media_id": 4, "checked_at": 100.0, "rel_path": "AB/x.mkv"}]
    torrents = [{"name": "A", "content_path": "/dl/A", "progress": 1, "completion_on": 150},
                {"name": "B.mkv", "content_path": "/dl/B.mkv", "progress": 1, "completion_on": 0},  # no time: kept
                {"name": "C.mkv", "content_path": "/dl/C.mkv", "progress": 1, "completion_on": 50}]
    assert health.unfinished_checks(rows, torrents, "/dl") == [1], "AB/ is not inside A/"
