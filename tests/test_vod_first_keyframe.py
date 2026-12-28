"""A copied film whose first video keyframe is shown after 0.000 s keeps its fragments on the index's clock.

See docs/STREAMING.md "December 24: the first keyframe". The index stores ``boundaries[0] = 0.0`` (the playlist's
start) even when the film's first keyframe is shown at 0.021 s (the clock clip, and about 12% of the library). A copy
run from fragment 0 placed its pieces from 0.0, 21 ms early: past ``_read_fragment_media``'s 20 ms tolerance, so every fragment
took the next fragment's first GOP and the iPhone showed words and picture 2 s apart. Synthetic fMP4 pieces stand in
for FFmpeg's HLS muxer during a copy run (one piece per 2 s source GOP), as in tests/test_vod_fragments.py.
"""

import asyncio
import hashlib
import itertools
import json
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

from app import transcode, vod
from app.db import Database
from tests.test_vod import _track_spans
from tests.test_vod_fragments import FakeEncoder, init_section, piece, video_span

DURATION = 24.0
DELAY = 0.083  # reorder delay at every keyframe: the muxer's first composition offset in each piece
LEADS = (0.0, 0.021, 0.043, 0.083)
# sha256 over every fragment (init + media) a from-0 run serves for a film starting at 0.000 s, computed with the
# code before December 24: such films (the other ~88%) must get the same bytes.
GOLDEN_AT_ZERO = "587e01e5577cbc871c298a78a0a0a63dff1c7ab51b676bd23b7687d5074d4b07"


@pytest.fixture(autouse=True)
async def clean_vod(anyio_backend):
    yield
    await vod.stop_all()
    transcode._stopped.clear()


def keyframes(lead: float) -> list[float]:
    return [lead + 2 * k for k in range(12)]


def film(tmp_path, lead: float):
    """A 24 s copied film: keyframes every 2 s from ``lead``, fragments of three GOPs (boundaries 0.0, lead+6, ...)."""
    boundaries = (0.0, lead + 6, lead + 12, lead + 18, DURATION)
    seeks = (0.0, 7.0, 13.0, 19.0)
    session = vod.VodSession("s38", tmp_path / "Clock.mkv", {"copy_video": True}, 0, tmp_path, boundaries, 0.0,
                             seeks, media_id=29)
    session.lead = lead  # what ``_start`` sets from the index (a plain attribute before December 24)
    vod._sessions[session.id] = session
    vod._runs[session.id] = None
    return session


def write_run(tmp_path, session, start: int):
    """A copy run from fragment ``start``: FFmpeg's clock starts at its first piece; the playlist lists each piece's
    duration, display time to display time."""
    lead = session.lead
    directory = tmp_path / f"run{start}"
    directory.mkdir()
    (directory / "init.mp4").write_bytes(init_section())
    playlist = ["#EXTM3U", "#EXT-X-PLAYLIST-TYPE:EVENT", '#EXT-X-MAP:URI="init.mp4"']
    first = 3 * start
    shown = keyframes(lead)
    for k in range(first, 12):
        decode = 2.0 * (k - first)
        (directory / f"gop{k - first:06d}.m4s").write_bytes(piece(decode, [DELAY, 0.208, 0.125], decode))
        following = shown[k + 1] if k + 1 < 12 else DURATION
        playlist += [f"#EXTINF:{following - shown[k]:.6f},", f"gop{k - first:06d}.m4s"]
    playlist.append("#EXT-X-ENDLIST")
    (directory / "index.m3u8").write_text("\n".join([*playlist, ""]))
    run = vod._Run(start, directory, FakeEncoder(returncode=0), copy=True, high=start - 1, tidied=start - 1)
    session.run = run
    return run


def moofs(fragment) -> int:
    return sum(kind == b"moof" for kind, *_ in vod._boxes(fragment[1]))


@pytest.mark.anyio
@pytest.mark.parametrize("lead", LEADS)
async def test_a_run_from_the_start_cuts_every_fragment_at_its_own_keyframes(tmp_path, lead):
    # Before December 24, lead 0.021 gave moof counts [4, 3, 3, 2]: fragment 0 took the 6.021 s GOP, fragment 1 began at
    # 8.021 s, and the iPhone's picture ran 2 s ahead of its words.
    session = film(tmp_path, lead)
    write_run(tmp_path, session, 0)
    fragments = [await vod._from_run(session, i) for i in range(4)]
    assert [moofs(f) for f in fragments] == [3, 3, 3, 3]
    for i, fragment in enumerate(fragments):
        assert video_span(*fragment)[0] == pytest.approx(lead + 6 * i, abs=0.002)


@pytest.mark.anyio
@pytest.mark.parametrize("lead", LEADS)
async def test_a_run_from_mid_film_joins_a_run_from_the_start_without_a_gap_or_overlap(tmp_path, lead):
    session = film(tmp_path, lead)
    write_run(tmp_path, session, 0)
    early = [await vod._from_run(session, i) for i in (0, 1)]
    write_run(tmp_path, session, 2)  # a seek: a new encoder from fragment 2
    late = [await vod._from_run(session, i) for i in (2, 3)]
    fragments = [*early, *late]
    assert [moofs(f) for f in fragments] == [3, 3, 3, 3]
    starts = [video_span(*f)[0] for f in fragments]
    assert starts == pytest.approx([lead + 6 * i for i in range(4)], abs=0.002)
    assert starts[2] - starts[1] == pytest.approx(6.0, abs=1e-6), "fragment 1 ends where the new run's first begins"


@pytest.mark.anyio
async def test_a_film_starting_at_zero_gets_the_same_bytes_as_before(tmp_path):
    session = film(tmp_path, 0.0)
    write_run(tmp_path, session, 0)
    digest = hashlib.sha256()
    for i in range(4):
        init, media = await vod._from_run(session, i)
        digest.update(init)
        digest.update(media)
    assert digest.hexdigest() == GOLDEN_AT_ZERO


@pytest.mark.parametrize("lead", LEADS)
def test_the_index_keeps_the_first_keyframes_time(lead):
    indexed = vod._keyframes_to_index(keyframes(lead), DURATION)
    boundaries, seeks = indexed
    assert boundaries[0] == 0.0, "the playlist still starts at 0.0"
    assert indexed == (boundaries, seeks), "still equal to the plain (boundaries, seeks) pair"
    assert indexed.lead == lead
    short = vod._keyframes_to_index([lead, lead + 2], 5.0)
    assert short == ((0.0, 5.0), (0.0,)) and short.lead == lead


@pytest.fixture
def db(tmp_path, monkeypatch):
    database = Database(tmp_path / "state.db")
    database.initialize()
    monkeypatch.setattr(vod, "_db", database)
    vod._indexes.clear()
    yield database
    vod._indexes.clear()


def stored_plan(db, key) -> dict:
    with db.connect() as conn:
        row = conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (vod._index_key(key),)).fetchone()
    return json.loads(row["plan"])


def store_old_row(db, key, boundaries, seeks) -> None:
    """A row as stored before December 24: no ``lead``."""
    with db.connect() as conn:
        conn.execute("INSERT INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                     (vod._index_key(key), json.dumps({"boundaries": boundaries, "seeks": seeks}), 0.0))


def test_a_stored_index_keeps_the_first_keyframes_time(db, tmp_path):
    key = (str(tmp_path / "Clock.mkv"), 1000, 1.0, DURATION)
    vod._store_index(key, vod._keyframes_to_index(keyframes(0.021), DURATION))
    loaded = vod._load_index(key)
    assert loaded.lead == 0.021
    assert loaded == vod._keyframes_to_index(keyframes(0.021), DURATION)


@pytest.mark.anyio
async def test_an_index_stored_before_day_38_is_read_again_once(db, tmp_path, monkeypatch):
    # Fragments are never stored (each session's own /hls directory, an in-memory LRU); the probe_cache row is the
    # only index that outlives a restart. Without ``lead`` it would keep every already-indexed film 2 s off.
    path, stamp = tmp_path / "Clock.mkv", (1000, 1.0)
    key = (str(path), *stamp, DURATION)
    plain = vod._keyframes_to_index(keyframes(0.043), DURATION)
    store_old_row(db, key, list(plain[0]), list(plain[1]))
    assert vod._load_index(key).lead is None
    calls = []
    monkeypatch.setattr(vod, "_film_lead", lambda *args: calls.append(args) or 0.043)
    indexed = await vod._index(path, DURATION, stamp, 3.0)
    assert indexed.lead == 0.043 and indexed == plain
    assert stored_plan(db, key)["lead"] == 0.043
    assert vod._indexes[key].lead == 0.043
    again = await vod._index(path, DURATION, stamp, 3.0)
    assert again.lead == 0.043 and len(calls) == 1


@pytest.mark.anyio
async def test_a_slow_disk_plays_on_the_old_clock_and_leaves_the_row_for_later(db, tmp_path, monkeypatch):
    path, stamp = tmp_path / "Clock.mkv", (1000, 1.0)
    key = (str(path), *stamp, DURATION)
    plain = vod._keyframes_to_index(keyframes(0.043), DURATION)
    store_old_row(db, key, list(plain[0]), list(plain[1]))

    def slow(*args):
        raise subprocess.TimeoutExpired("ffprobe", 3.0)

    monkeypatch.setattr(vod, "_film_lead", slow)
    indexed = await vod._index(path, DURATION, stamp, 3.0)
    assert indexed.lead == 0.0 and indexed == plain
    assert "lead" not in stored_plan(db, key)
    assert key not in vod._indexes


@pytest.mark.anyio
async def test_a_film_without_a_copy_index_is_not_read_again(db, tmp_path, monkeypatch):
    path, stamp = tmp_path / "Clock.mkv", (1000, 1.0)
    key = (str(path), *stamp, DURATION)
    vod._store_index(key, vod._NO_COPY, "ValueError: Invalid keyframes")
    assert vod._load_index(key) == vod._NO_COPY

    def never(*args):
        raise AssertionError("a converted film has no first keyframe to read")

    monkeypatch.setattr(vod, "_film_lead", never)
    assert await vod._index(path, DURATION, stamp, 3.0) == vod._NO_COPY


@pytest.mark.anyio
async def test_the_background_pass_repairs_old_rows_and_skips_new_ones(db, tmp_path, monkeypatch):
    path, stamp = tmp_path / "Clock.mkv", (1000, 1.0)
    key = (str(path), *stamp, DURATION)
    plain = vod._keyframes_to_index(keyframes(0.021), DURATION)
    store_old_row(db, key, list(plain[0]), list(plain[1]))
    calls = []
    monkeypatch.setattr(vod, "_film_lead", lambda *args: calls.append(args) or 0.021)
    info = {"copy_video": True, "duration": DURATION}
    assert await vod.index_ahead(path, info, stamp) is True
    assert stored_plan(db, key)["lead"] == 0.021
    vod._indexes.clear()
    assert await vod.index_ahead(path, info, stamp) is False, "a row with lead is not read again"
    assert len(calls) == 1


def probe_answer(monkeypatch, *, stdout: str = "", error: Exception | None = None):
    def run(argv, **kwargs):
        if error is not None:
            raise error
        return subprocess.CompletedProcess(argv, 0, stdout=stdout.encode(), stderr=b"")

    monkeypatch.setattr(vod.subprocess, "run", run)


@pytest.mark.parametrize(("packet", "lead"), [
    ({"pts_time": "0.021000", "flags": "K_"}, 0.021),
    ({"pts_time": "0.083000", "flags": "K__"}, 0.083),
    ({"pts_time": "0.021000", "flags": "__"}, 0.0),  # not a keyframe: the index's own clock
    ({"pts_time": "0.000000", "flags": "K_"}, 0.0),
    ({"pts_time": "0.500000", "flags": "K_"}, 0.0),  # beyond any lead an index could have dropped
    ({"pts_time": "N/A", "flags": "K_"}, 0.0),
    ({"flags": "K_"}, 0.0),
])
def test_one_ffprobe_packet_gives_the_first_keyframes_time(tmp_path, monkeypatch, packet, lead):
    probe_answer(monkeypatch, stdout=json.dumps({"packets": [packet]}))
    assert vod._probe_lead(tmp_path / "Clock.mkv", 3.0) == lead


@pytest.mark.parametrize("error", [subprocess.CalledProcessError(1, "ffprobe"), OSError("gone")])
def test_an_unreadable_first_packet_keeps_the_index_clock(tmp_path, monkeypatch, error):
    probe_answer(monkeypatch, error=error)
    assert vod._probe_lead(tmp_path / "Clock.mkv", 3.0) == 0.0
    probe_answer(monkeypatch, stdout="not json")
    assert vod._probe_lead(tmp_path / "Clock.mkv", 3.0) == 0.0
    probe_answer(monkeypatch, stdout=json.dumps({"packets": []}))
    assert vod._probe_lead(tmp_path / "Clock.mkv", 3.0) == 0.0


def test_a_slow_first_packet_is_no_verdict(tmp_path, monkeypatch):
    probe_answer(monkeypatch, error=subprocess.TimeoutExpired("ffprobe", 3.0))
    with pytest.raises(subprocess.TimeoutExpired):
        vod._probe_lead(tmp_path / "Clock.mkv", 3.0)
    with pytest.raises(subprocess.TimeoutExpired):
        vod._probe_lead(tmp_path / "Clock.mkv", 0.0)


@pytest.mark.anyio
async def test_a_slow_index_is_still_copied_when_the_first_packet_runs_out_of_time(db, tmp_path, monkeypatch):
    # Merge desk r1 on #864: a slow NAS whose ffprobe index takes 2.8 s of Play's 3 s left the lead probe 0.2 s. Its
    # timeout must not throw away a good index (that converted the film on every Play until warmup): copy it, play
    # this session on the index's clock, store no ``lead`` and read just that on a later Play.
    path, stamp = tmp_path / "Clock.mkv", (1000, 1.0)
    key = (str(path), *stamp, DURATION)
    late = [0.0]  # seconds the fake NAS has spent
    real_monotonic = vod.time.monotonic
    monkeypatch.setattr(vod.time, "monotonic", lambda: real_monotonic() + late[0])
    monkeypatch.setattr(vod, "_fast_copy_index", lambda *args: None)  # no moov/Cues: the ffprobe index
    lead_calls = []

    def run(argv, *, timeout, **kwargs):
        if "-show_format" in argv:  # the keyframe index: 2.8 s on this disk
            late[0] += 2.8
            points = argv[argv.index("-read_intervals") + 1].split(",")
            packets = [{"pts_time": f"{max(k for k in keyframes(0.021) if k <= float(p.split('%')[0])):.6f}",
                        "flags": "K_"} for p in points]
            payload = {"format": {"start_time": "0.000000"}, "packets": packets}
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload).encode(), stderr=b"")
        lead_calls.append(timeout)  # one ffprobe packet: a process start needs more than what is left
        if timeout < 0.5:
            raise subprocess.TimeoutExpired("ffprobe", timeout)
        payload = {"packets": [{"pts_time": "0.021000", "flags": "K_"}]}
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(payload).encode(), stderr=b"")

    monkeypatch.setattr(vod.subprocess, "run", run)
    indexed = await vod._index(path, DURATION, stamp, vod.PLAY_INDEX_SECONDS)
    assert indexed is not None and indexed != vod._NO_COPY, "copied, not converted"
    assert indexed == ((0.0, 6.021, 12.021, 18.021, DURATION), (0.0, 7.0, 13.0, 19.0))
    assert indexed.lead is None, "unknown: this session plays from 0.0 (``_start``)"
    assert len(lead_calls) == 1 and lead_calls[0] < 0.5
    assert stored_plan(db, key) == {"boundaries": [0.0, 6.021, 12.021, 18.021, DURATION],
                                    "seeks": [0.0, 7.0, 13.0, 19.0]}, "no lead key: the row stays repairable"
    again = await vod._index(path, DURATION, stamp, vod.PLAY_INDEX_SECONDS)
    assert again == indexed and again.lead == 0.021, "the next Play reads just the first packet, with its own time"
    assert len(lead_calls) == 2 and lead_calls[1] >= 0.5
    assert stored_plan(db, key)["lead"] == 0.021


@pytest.mark.anyio
async def test_an_unreadable_first_keyframe_never_fails_play_for_a_stored_film(db, tmp_path, monkeypatch, caplog):
    path, stamp = tmp_path / "Clock.mkv", (1000, 1.0)
    key = (str(path), *stamp, DURATION)
    plain = vod._keyframes_to_index(keyframes(0.043), DURATION)
    store_old_row(db, key, list(plain[0]), list(plain[1]))

    def broken(*args):
        raise struct.error("unpack requires a buffer of 8 bytes")

    monkeypatch.setattr(vod, "_film_lead", broken)
    indexed = await vod._index(path, DURATION, stamp, 3.0)
    assert indexed == plain and indexed.lead == 0.0
    assert "lead" not in stored_plan(db, key) and key not in vod._indexes
    assert "First keyframe time unreadable" in caplog.text


async def real_film(tmp_path) -> Path:
    """40 s of H.264 (keyframes every 48 frames) whose video starts at 0.021 s while its audio starts at 0.000, as
    MKV remuxes of TV episodes often do."""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    plain, shifted = tmp_path / "plain.mkv", tmp_path / "Clock.mkv"
    for argv in ([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24000/1001", "-f", "lavfi",
                  "-i", "sine=sample_rate=48000", "-t", "40", "-c:v", "libx264", "-g", "48", "-c:a", "ac3", str(plain)],
                 [ffmpeg, "-v", "error", "-itsoffset", "0.021", "-i", str(plain), "-i", str(plain), "-map", "0:v",
                  "-map", "1:a", "-c", "copy", str(shifted)]):
        await asyncio.to_thread(subprocess.run, argv, check=True, capture_output=True)
    return shifted


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
async def test_a_real_film_starting_at_21_ms_plays_each_fragment_from_its_own_boundary(tmp_path):
    src = await real_film(tmp_path)
    assert vod._probe_lead(src, 10.0) == pytest.approx(0.021)
    indexed = await asyncio.to_thread(vod._copy_index, src, 40.0, 10.0)
    assert indexed.lead == pytest.approx(0.021), "the MKV's own keyframe list gives the first keyframe's time"
    info = await transcode.probe(src, "video/x-matroska") | {"copy_video": True}
    s = await vod.start(src, info, 0, 0, tmp_path / "hls")
    assert s.info["copy_video"] is True and s.lead == pytest.approx(0.021)
    spans = []
    for index in range(4):
        init = await vod.file(s, f"init{index:05d}.mp4")
        spans.append(_track_spans(init, await vod.file(s, f"seg{index:05d}.m4s")))
    assert s.run is not None and s.run.start == 0, "one encoder from the film's start"
    video = next(track for track, (scale, *_rest) in spans[0].items() if scale != 48000)
    for index, tracks in enumerate(spans):
        scale, begin, _end = tracks[video]
        # Before December 24 fragment 1 began a whole GOP (2 s) late: fragment 0 had taken its first keyframe.
        assert abs(begin / scale - max(s.boundaries[index], 0.021)) < 0.1, (index, begin / scale, s.boundaries)
    for before, after in itertools.pairwise(spans):
        assert after[video][1] == before[video][2], "no gap or overlap where one fragment meets the next"
    await vod.stop(s.id)
