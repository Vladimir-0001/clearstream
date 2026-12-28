"""Native VOD playlists stay finite and can satisfy a seek without the movie prefix."""

import asyncio
import errno
import itertools
import json
import logging
import shutil
import subprocess

import pytest

from app import transcode, vod
from tests import fmp4
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - shared fixture


@pytest.fixture(autouse=True)
async def clean_vod(anyio_backend):
    yield
    await vod.stop_all()


@pytest.mark.anyio
async def test_manifest_is_static_complete_and_uses_movie_clock(tmp_path):
    info = transcode.plan(_probe(MKV), "video/x-matroska") | {"copy_video": False}
    s = await vod.start(tmp_path / "movie.mkv", info, 700, 0, tmp_path)
    body = s.manifest().decode()
    assert "#EXT-X-PLAYLIST-TYPE:VOD" in body and body.endswith("#EXT-X-ENDLIST\n")
    assert "#EXT-X-START:TIME-OFFSET=700.000000,PRECISE=YES" in body
    assert sum(float(line.split(":")[1].split(",")[0]) for line in body.splitlines() if line.startswith("#EXTINF:")) == 1234.5
    assert "init00000.mp4" in body and "init00205.mp4" in body
    assert body == s.manifest().decode()
    assert "#EXT-X-DISCONTINUITY" not in body
    assert not (tmp_path / s.id).exists(), "creating a timeline must not convert the whole movie"


@pytest.mark.anyio
async def test_concurrent_requests_generate_one_fragment_and_eviction_regenerates(tmp_path, monkeypatch):
    info = transcode.plan(_probe(MKV), "video/x-matroska") | {"copy_video": False}
    s = await vod.start(tmp_path / "movie.mkv", info, 0, 0, tmp_path)
    calls = []
    async def convert(session, index):
        calls.append(index)
        await asyncio.sleep(0.01)
        result = (b"init", b"media")
        vod._remember((session.id, index), result)
        return result
    monkeypatch.setattr(vod, "_generate", convert)
    assert await asyncio.gather(vod.file(s, "init00050.mp4"), vod.file(s, "seg00050.m4s")) == [b"init", b"media"]
    assert calls == [50], "a native seek must generate only the requested fragment"
    monkeypatch.setattr(vod, "CACHE_BYTES", 9)
    await vod.file(s, "seg00051.m4s")
    assert (s.id, 50) not in vod._cache
    await vod.file(s, "seg00050.m4s")
    assert calls == [50, 51, 50]
    await vod.stop(s.id)
    assert vod._cache_size == 0 and vod.get(s.id) is None
    with pytest.raises(transcode.HlsSessionNotFound):
        await vod.file(s, "seg00050.m4s")


@pytest.mark.anyio
async def test_someone_starting_a_film_goes_before_other_viewers_download_ahead(tmp_path, monkeypatch):
    info = transcode.plan(_probe(MKV), "video/x-matroska") | {"copy_video": False}
    async def convert(session, index):
        result = (b"init", b"media")
        vod._remember((session.id, index), result)
        return result
    monkeypatch.setattr(vod, "_generate", convert)
    watching = await vod.start(tmp_path / "a.mkv", info, 0, 0, tmp_path)
    for i in range(3):
        await vod.file(watching, f"seg{i:05d}.m4s")
    assert not vod.starting(watching.id)

    new = await vod.start(tmp_path / "b.mkv", info, 0, 0, tmp_path)
    assert vod.starting(watching.id) and not vod.starting(new.id)
    with pytest.raises(transcode.TranscodePending):
        await vod.file(watching, "seg00040.m4s", ahead=True)
    assert await vod.file(watching, "seg00041.m4s") == b"media", "what a viewer is waiting for is never held back"
    assert await vod.file(watching, "seg00041.m4s", ahead=True) == b"media", "a ready fragment costs nothing"
    await vod.file(new, "seg00000.m4s")
    assert vod.starting(watching.id), "priority lasts until the new session has served its first fragments"
    assert await vod.file(new, "seg00009.m4s", ahead=True) == b"media", "the new viewer's own feed is not held back"
    assert await vod.file(watching, "seg00040.m4s", ahead=True) == b"media"

    late = await vod.start(tmp_path / "c.mkv", info, 0, 0, tmp_path)
    late.created -= vod.START_PRIORITY_SECONDS + 1
    assert not vod.starting(watching.id), "an abandoned start stops counting after START_PRIORITY_SECONDS"
    monkeypatch.setattr(vod, "_starting", 1)  # a Play request still reading its keyframe index
    assert vod.starting(watching.id)


def test_native_vod_routes_keep_ranges_auth_and_full_duration(mkv_client, monkeypatch):  # noqa: F811 - pytest fixture
    client, mid = mkv_client
    aheads = []
    async def fake_file(_s, _name, ahead=False, probe=False):  # vod.file's signature (day 15: ``probe``)
        aheads.append(ahead)
        return b"0123456789"
    monkeypatch.setattr(vod, "file", fake_file)
    body = client.get(f"/api/media/{mid}/hls?native_vod=true&start=800").json()
    assert body["start"] == 0 and body["timeline"] == "vod" and body["duration"] == 1234.5
    url = body["playlist"]
    assert "#EXT-X-PLAYLIST-TYPE:VOD" in client.get(url).text
    fragment = url.replace("index.m3u8", "seg00001.m4s")
    r = client.get(fragment, headers={"Range": "bytes=2-5"})
    assert r.status_code == 206 and r.content == b"2345"
    assert r.headers["content-range"] == "bytes 2-5/10"
    assert client.get(fragment, headers={"Range": "bytes=20-"}).status_code == 416
    assert client.get(fragment, headers={"X-Clearstream-Ahead": "1"}).status_code == 200
    assert aheads == [False, False, True], "only the greedy feed's download-ahead is marked"
    # A receiver needs no Safari cookie, but its bearer reads only this session.
    cookies = dict(client.cookies)
    client.cookies.clear()
    assert client.get(fragment).status_code == 200
    assert client.get(fragment.split("?", 1)[0]).status_code == 401
    assert client.get(fragment.replace("playback_token=", "playback_token=wrong")).status_code == 401
    assert client.get(f"/api/media/{mid}?" + fragment.split("?", 1)[1]).status_code == 401
    movie = vod.get(body["session"])
    movie.expires = 0
    assert client.get(fragment).status_code == 401
    client.cookies.update(cookies)
    assert client.delete(url.rsplit("/", 1)[0]).status_code == 204
    assert client.get(url).status_code == 404
    client.cookies.clear()
    assert client.get(fragment).status_code == 401


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
@pytest.mark.parametrize("fps", ["24", "24000/1001"])
@pytest.mark.parametrize("codec", ["h264", "hevc"])
async def test_real_encoding_can_generate_a_middle_fragment_first(tmp_path, fps, codec):
    src = tmp_path / "movie.mkv"
    video_args = (["-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-x265-params",
                   "pools=1:frame-threads=1:log-level=error"] if codec == "hevc" else ["-c:v", "libx264"])
    await asyncio.to_thread(subprocess.run, [shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
        f"testsrc2=size=320x180:rate={fps}", "-f", "lavfi", "-i", "sine=sample_rate=48000",
        "-t", "38", *video_args, "-g", "48", "-c:a", "ac3", str(src)], check=True, capture_output=True)
    info = await transcode.probe(src, "video/x-matroska", hevc=True)
    for copy in (True, False):
        s = await vod.start(src, info | {"copy_video": copy}, 25, 0, tmp_path / "hls")
        assert s.info["copy_video"] is copy
        index = 2
        init, segment = await asyncio.gather(vod.file(s, f"init{index:05d}.mp4"), vod.file(s, f"seg{index:05d}.m4s"))
        assert set(k[1] for k in vod._cache if k[0] == s.id) == {index}
        output = tmp_path / f"fragment-{copy}.mp4"
        output.write_bytes(init + segment)
        data = transcode._run_ffprobe(output)
        assert {st["codec_name"] for st in data["streams"]} == {codec if copy else "h264", "aac"}
        if copy and codec == "hevc":
            video = next(st for st in data["streams"] if st["codec_name"] == "hevc")
            assert video["pix_fmt"] == "yuv420p10le" and b"hvc1" in init
        # fMP4 timestamps describe movie time, not a reset-to-zero chunk. A
        # finite label without these timestamps caused buffering at every cut.
        beginning = float(data["format"]["start_time"])
        ending = float(data["format"]["duration"])
        assert abs(beginning - s.boundaries[index]) < 0.1
        # Copied B-frame decode/presentation reordering extends MP4's reported
        # end; the HLS duration is separately checked before publication.
        assert abs(ending - s.boundaries[index + 1]) < (0.6 if copy else 0.1)
        audio = next(st for st in data["streams"] if st["codec_name"] == "aac")
        assert float(audio["duration"]) >= s.boundaries[index + 1] - 0.1
        packets = await asyncio.to_thread(subprocess.run, [shutil.which("ffprobe"), "-v", "error", "-select_streams", "v:0",
            "-show_packets", "-show_entries", "packet=flags", "-of", "json", str(output)], capture_output=True, check=True)
        assert "K" in json.loads(packets.stdout)["packets"][0]["flags"]
        # Adjacent fragments must also retain absolute time, not reset at a cut.
        following = await vod.file(s, f"seg{index + 1:05d}.m4s")
        next_init = await vod.file(s, f"init{index + 1:05d}.mp4")
        output.write_bytes(next_init + following)
        next_data = transcode._run_ffprobe(output)
        assert abs(float(next_data["format"]["start_time"]) - s.boundaries[index + 1]) < 0.1
        await vod.stop(s.id)


@pytest.mark.parametrize("data", [b"bad", b"\x00\x00\x00\x04moov", b"\x00\x00\x00\xffmoov"])
def test_truncated_fragment_boxes_fail_closed(data):
    with pytest.raises(transcode.TranscodeUnavailable):
        list(vod._boxes(data))


@pytest.mark.anyio
async def test_ambiguous_copy_index_uses_exact_encoding(tmp_path, monkeypatch):
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"fixture")
    def ambiguous(*_args):
        raise ValueError("Unreliable index")
    monkeypatch.setattr(vod, "_copy_index", ambiguous)
    s = await vod.start(src, transcode.plan(_probe(MKV), "video/x-matroska"), 600, 0, tmp_path)
    assert not s.info["copy_video"]
    assert s.boundaries[1] == vod.SEGMENT_SECONDS and s.boundaries[-1] == 1234.5


@pytest.fixture
def stored_indexes(tmp_path, monkeypatch):
    from app.db import Database

    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    monkeypatch.setattr(vod, "_db", db)
    vod._indexes.clear()
    yield db
    vod._indexes.clear()


@pytest.mark.anyio
async def test_slow_index_converts_this_session_and_stores_nothing(tmp_path, monkeypatch, stored_indexes):
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"fixture")
    budgets = []
    def slow(_path, _duration, budget, _prefix):
        budgets.append(budget)
        raise subprocess.TimeoutExpired("ffprobe", budget)
    monkeypatch.setattr(vod, "_copy_index", slow)
    s = await vod.start(src, transcode.plan(_probe(MKV), "video/x-matroska"), 600, 0, tmp_path)
    assert budgets == [vod.PLAY_INDEX_SECONDS]  # Play never waits longer than this for keyframes
    assert not s.info["copy_video"] and s.boundaries[1] == vod.SEGMENT_SECONDS
    assert not vod._indexes  # a slow disk is not a verdict: nothing remembered
    with stored_indexes.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM probe_cache").fetchone()[0] == 0


@pytest.mark.anyio
async def test_index_ahead_is_stored_and_used_by_play_after_a_restart(tmp_path, monkeypatch, stored_indexes):
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"fixture")
    stamp = (src.stat().st_size, src.stat().st_mtime)
    info = transcode.plan(_probe(MKV), "video/x-matroska")
    index = ((0.0, 5.5, 11.0, 1234.5), (0.0, 7.0, 13.0))
    calls = []
    def build(_path, _duration, budget, prefix):
        calls.append((budget, prefix))
        return index
    monkeypatch.setattr(vod, "_copy_index", build)
    assert await vod.index_ahead(src, info, stamp, ("nice",))
    assert calls == [(vod.AHEAD_INDEX_SECONDS, ("nice",))]  # background: more time, low priority
    assert not await vod.index_ahead(src, info, stamp)  # already known
    vod._indexes.clear()  # a restart
    s = await vod.start(src, info, 600, 0, tmp_path, stamp)
    assert len(calls) == 1 and s.info["copy_video"]
    assert s.boundaries == index[0] and s.seeks == index[1]


@pytest.mark.anyio
async def test_a_film_that_cannot_be_copied_is_remembered(tmp_path, monkeypatch, stored_indexes):
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"fixture")
    calls = []
    def ambiguous(*_args):
        calls.append(1)
        raise ValueError("GOPs too long for bounded native fragments")
    monkeypatch.setattr(vod, "_copy_index", ambiguous)
    info = transcode.plan(_probe(MKV), "video/x-matroska")
    for _ in range(2):
        s = await vod.start(src, info, 0, 0, tmp_path)
        assert not s.info["copy_video"]
        vod._indexes.clear()
    assert calls == [1]  # the verdict came from the stored index the second time


REST, REST_MAX = (6 * 3600.0, 24 * 3600.0, 72 * 3600.0), 7 * 86400.0  # #91: the promised rest schedule


@pytest.mark.anyio
async def test_a_background_read_that_runs_out_of_time_rests_the_film(tmp_path, monkeypatch, stored_indexes):
    """#91: an MKV without a keyframe list used to cost a 100% ffprobe for all 300 s on every 30 min pass, for ever,
    and every Play of it waited the full 3 s first. One full-budget timeout now rests the film, also across a restart;
    Play reads the rest and converts at once; the rest grows, stays capped, and a changed file starts clean."""
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"fixture")
    stamp = (src.stat().st_size, src.stat().st_mtime)
    info = transcode.plan(_probe(MKV), "video/x-matroska")
    clock = [1_000_000.0]
    monkeypatch.setattr(vod.time, "time", lambda: clock[0])
    budgets = []
    def slow(_path, _duration, budget, _prefix):
        budgets.append(budget)
        raise subprocess.TimeoutExpired("ffprobe", budget)
    monkeypatch.setattr(vod, "_copy_index", slow)

    def rest_rows():
        with stored_indexes.connect() as conn:
            return [json.loads(r["plan"]) for r in conn.execute(
                "SELECT plan FROM probe_cache WHERE cache_key LIKE '[\"vod-index-rest\",%'")]

    s = await vod.start(src, info, 600, 0, tmp_path, stamp)  # Play before any background pass: tries 3 s
    assert budgets == [vod.PLAY_INDEX_SECONDS] and not s.info["copy_video"]
    assert rest_rows() == []  # the 3 s try at Play never writes a rest
    await vod.stop_all()

    assert not await vod.index_ahead(src, info, stamp)
    assert budgets[1:] == [vod.AHEAD_INDEX_SECONDS]
    assert not await vod.index_ahead(src, info, stamp)  # the next pass skips it
    assert budgets[1:] == [vod.AHEAD_INDEX_SECONDS], "the next pass ran the 300 s ffprobe again"
    assert [(r["tries"], r["until"] - clock[0]) for r in rest_rows()] == [(1, REST[0])]
    vod._indexes.clear()  # a restart
    clock[0] += 3600
    assert not await vod.index_ahead(src, info, stamp)
    assert len(budgets) == 2  # no ffprobe while it rests

    s = await vod.start(src, info, 600, 0, tmp_path, stamp)  # Play of a resting film: no 3 s wait
    assert len(budgets) == 2 and not s.info["copy_video"]
    assert s.boundaries[1] == vod.SEGMENT_SECONDS
    assert [r["tries"] for r in rest_rows()] == [1]  # Play neither writes nor lengthens it
    await vod.stop_all()

    waits = []
    for _ in range(5):  # once each rest is over, one more full read; the rest grows, then stays at the cap
        clock[0] = rest_rows()[0]["until"] + 1
        assert not await vod.index_ahead(src, info, stamp)
        waits.append(rest_rows()[0]["until"] - clock[0])
    assert waits == [*REST[1:], REST_MAX, REST_MAX, REST_MAX]
    assert budgets[2:] == [vod.AHEAD_INDEX_SECONDS] * 5

    changed = (stamp[0] + 1, stamp[1] + 1)  # a replaced file starts clean, with a 3 s try at Play
    s = await vod.start(src, info, 600, 0, tmp_path, changed)
    assert budgets[-1] == vod.PLAY_INDEX_SECONDS


@pytest.mark.anyio
async def test_a_rested_film_that_reads_in_time_is_stored(tmp_path, monkeypatch, stored_indexes):
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"fixture")
    stamp = (src.stat().st_size, src.stat().st_mtime)
    info = transcode.plan(_probe(MKV), "video/x-matroska")
    index = ((0.0, 5.5, 11.0, 1234.5), (0.0, 7.0, 13.0))
    clock = [1_000_000.0]
    monkeypatch.setattr(vod.time, "time", lambda: clock[0])
    outcomes = [subprocess.TimeoutExpired("ffprobe", vod.AHEAD_INDEX_SECONDS), index]
    def read(*_args):
        got = outcomes.pop(0)
        if isinstance(got, Exception):
            raise got
        return got
    monkeypatch.setattr(vod, "_copy_index", read)
    assert not await vod.index_ahead(src, info, stamp)
    clock[0] += REST[0] + 1  # a slow disk that night, a good film: the retry stores it
    assert await vod.index_ahead(src, info, stamp)
    vod._indexes.clear()
    s = await vod.start(src, info, 600, 0, tmp_path, stamp)
    assert s.info["copy_video"] and s.boundaries == index[0] and not outcomes


def _failed_reads(src):
    """#160: reads that fail for a moment (a disk error, a file mid-move, ffprobe dying) say nothing about the film."""
    return [OSError(errno.EIO, "Input/output error", str(src)),
            subprocess.CalledProcessError(1, ["ffprobe", str(src)])]


@pytest.mark.anyio
@pytest.mark.parametrize("which", [0, 1], ids=["oserror", "ffprobe-exit"])
async def test_a_failed_read_is_never_stored_as_no_copy(tmp_path, monkeypatch, stored_indexes, caplog, which):
    """Bugfinder #160: the "no copy" verdict was stored for good after any OSError or ffprobe failure, so one passing
    read error made a copyable film re-encode on every Play until the file changed. Now it rests and reads again."""
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"fixture")
    stamp = (src.stat().st_size, src.stat().st_mtime)
    info = transcode.plan(_probe(MKV), "video/x-matroska")
    index = ((0.0, 5.5, 11.0, 1234.5), (0.0, 7.0, 13.0))
    clock = [1_000_000.0]
    monkeypatch.setattr(vod.time, "time", lambda: clock[0])
    outcomes = [_failed_reads(src)[which], _failed_reads(src)[which], index]
    def read(*_args):
        got = outcomes.pop(0)
        if isinstance(got, Exception):
            raise got
        return got
    monkeypatch.setattr(vod, "_copy_index", read)

    def rows(kind):
        with stored_indexes.connect() as conn:
            return [json.loads(r["plan"]) for r in conn.execute(
                "SELECT plan FROM probe_cache WHERE cache_key LIKE ?", (f'["{kind}",%',))]

    with caplog.at_level(logging.WARNING, logger=vod.log.name):
        s = await vod.start(src, info, 600, 0, tmp_path, stamp, media_id=4242)
    assert not s.info["copy_video"], "this session converts"
    assert rows("vod-index") == [] and rows("vod-index-rest") == [] and not vod._indexes, "nothing kept from Play"
    said = [r for r in caplog.records if "copy index" in r.getMessage()]
    assert said and said[-1].media == 4242 and said[-1].reason, "the log line names the film and the reason"
    assert str(tmp_path) not in said[-1].reason, "no path in the reason"
    await vod.stop_all()

    assert not await vod.index_ahead(src, info, stamp, (), 4242)  # the background read fails too: it rests
    assert rows("vod-index") == [], "a failed read is not a verdict"
    assert [(r["tries"], r["until"] - clock[0]) for r in rows("vod-index-rest")] == [(1, REST[0])]
    clock[0] += REST[0] + 1
    assert await vod.index_ahead(src, info, stamp)  # the disk is fine again: the film gets its index
    vod._indexes.clear()
    s = await vod.start(src, info, 600, 0, tmp_path, stamp)
    assert s.info["copy_video"] and s.boundaries == index[0] and not outcomes


@pytest.mark.anyio
async def test_a_real_verdict_is_still_stored_and_logged_with_its_reason(tmp_path, monkeypatch, stored_indexes,
                                                                        caplog):
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"fixture")
    def invalid(*_args):
        raise ValueError("Invalid keyframes")
    monkeypatch.setattr(vod, "_copy_index", invalid)
    with caplog.at_level(logging.WARNING, logger=vod.log.name):
        s = await vod.start(src, transcode.plan(_probe(MKV), "video/x-matroska"), 0, 0, tmp_path, media_id=7)
    assert not s.info["copy_video"]
    said = [r for r in caplog.records if "Ambiguous" in r.getMessage()]
    assert said and said[-1].media == 7 and said[-1].reason == "ValueError: Invalid keyframes"
    with stored_indexes.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM probe_cache WHERE cache_key LIKE '[\"vod-index\",%'"
                            ).fetchone()[0] == 1, "a real ambiguous index stays a stored verdict"


@pytest.mark.anyio
async def test_a_no_copy_stored_without_a_reason_gets_one_new_look(tmp_path, monkeypatch, stored_indexes):
    """#160, lead 12-26: a "no copy" stored before this fix may come from a passing failure. Rows without a reason
    are read once more; the new verdict (a good index, or a real one with its reason) is then kept as usual."""
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"fixture")
    stamp = (src.stat().st_size, src.stat().st_mtime)
    info = transcode.plan(_probe(MKV), "video/x-matroska")
    key = (str(src), int(stamp[0]), float(stamp[1]), transcode._float(info.get("duration")))
    index = ((0.0, 5.5, 11.0, 1234.5), (0.0, 7.0, 13.0))
    with stored_indexes.connect() as conn:  # as stored before #160: empty boundaries, no reason
        conn.execute("INSERT INTO probe_cache(cache_key, plan, created_at) VALUES(?,?,?)",
                     (vod._index_key(key), json.dumps({"boundaries": [], "seeks": []}), 0.0))
    reads = []
    monkeypatch.setattr(vod, "_copy_index", lambda *_a: reads.append(1) or index)
    assert await vod.index_ahead(src, info, stamp), "the background pass looks again"
    vod._indexes.clear()
    s = await vod.start(src, info, 600, 0, tmp_path, stamp)
    assert s.info["copy_video"] and s.boundaries == index[0] and len(reads) == 1, "copied, and read only once"
    await vod.stop_all()


@pytest.mark.anyio
async def test_a_no_copy_stored_with_its_reason_is_not_read_again(tmp_path, monkeypatch, stored_indexes):
    src = tmp_path / "movie.mkv"
    src.write_bytes(b"fixture")
    stamp = (src.stat().st_size, src.stat().st_mtime)
    info = transcode.plan(_probe(MKV), "video/x-matroska")
    reads = []
    def invalid(*_args):
        reads.append(1)
        raise ValueError("Invalid keyframes")
    monkeypatch.setattr(vod, "_copy_index", invalid)
    assert await vod.index_ahead(src, info, stamp), "read once: a verdict, stored with its reason"
    vod._indexes.clear()
    assert not await vod.index_ahead(src, info, stamp), "nothing left to read"
    s = await vod.start(src, info, 600, 0, tmp_path, stamp)
    assert not s.info["copy_video"] and len(reads) == 1, "a real verdict stays stored"
    await vod.stop_all()


def test_copy_index_moves_seek_requests_away_from_irregular_gop_boundaries(tmp_path, monkeypatch):
    calls = []
    def probe(args, **_kwargs):
        points = [float(value.split("%", 1)[0]) for value in args[args.index("-read_intervals") + 1].split(",")]
        calls.append(points)
        packets = [{"pts_time": str(int(t / 10.427) * 10.427), "flags": "K_"} for t in points]
        return subprocess.CompletedProcess(args, 0, json.dumps({"format": {"start_time": "0"}, "packets": packets}).encode())
    monkeypatch.setattr(vod.subprocess, "run", probe)
    boundaries, seeks = vod._copy_index(tmp_path / "movie.mkv", 1234.5)
    assert len(calls) > 1
    for at, request in zip(boundaries[1:-1], seeks[1:], strict=True):
        assert abs(int(request / 10.427) * 10.427 - at) < 0.001
        assert int(request / 10.427) == int((request - 0.5) / 10.427)


def _track_spans(init: bytes, media: bytes) -> dict[int, tuple[int, int, int]]:
    """Per track: (timescale, first decode time, decode time after the last sample)."""
    return fmp4.track_spans(init, media)  # the shared reader (tests/fmp4.py, day 5)


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
@pytest.mark.parametrize("copy", [False, True])
async def test_fragments_are_exactly_contiguous_for_native_players(tmp_path, copy):
    # Separate encodes per fragment overlapped every cut by an AAC priming frame (21 ms) and part
    # of a video frame; iPhone playback froze at those cuts and audio dropped out. One continuous
    # encoder must make each track end exactly where the next fragment begins.
    src = tmp_path / "movie.mkv"
    await asyncio.to_thread(subprocess.run, [shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
        "testsrc2=size=320x180:rate=24000/1001", "-f", "lavfi", "-i", "sine=sample_rate=48000",
        "-t", "40", "-c:v", "libx264", "-g", "48", "-c:a", "ac3", str(src)], check=True, capture_output=True)
    info = await transcode.probe(src, "video/x-matroska") | {"copy_video": copy}
    s = await vod.start(src, info, 0, 0, tmp_path / "hls")
    assert s.info["copy_video"] is copy
    spans = []
    for index in (1, 2, 3, 4):
        init = await vod.file(s, f"init{index:05d}.mp4")
        spans.append(_track_spans(init, await vod.file(s, f"seg{index:05d}.m4s")))
    assert s.run is not None and s.run.start == 1, "consecutive fragments must share one encoder"
    for before, after in itertools.pairwise(spans):
        assert before.keys() == after.keys() and len(before) == 2
        for track, (scale, _first, end) in before.items():
            assert after[track][1] == end, f"track {track}: gap/overlap {(after[track][1] - end) / scale:+.4f}s"
    for scale, first, _end in spans[0].values():
        assert abs(first / scale - s.boundaries[1]) < 0.1  # movie clock, not a reset-to-zero chunk
    await vod.stop(s.id)
    assert vod._runs == {} and not (tmp_path / "hls" / s.id).exists()


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
async def test_a_seek_restart_never_mixes_fragments_from_two_encoders(tmp_path):
    src = tmp_path / "movie.mkv"
    await asyncio.to_thread(subprocess.run, [shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
        "testsrc2=size=320x180:rate=24000/1001", "-f", "lavfi", "-i", "sine=sample_rate=48000",
        "-t", "60", "-c:v", "libx264", "-g", "48", "-c:a", "ac3", str(src)], check=True, capture_output=True)
    info = await transcode.probe(src, "video/x-matroska") | {"copy_video": False}
    s = await vod.start(src, info, 0, 0, tmp_path / "hls")
    await vod.file(s, "seg00001.m4s")
    first = s.run
    assert (s.id, 1) in vod._cache
    await vod.file(s, "seg00008.m4s")  # beyond what the running encoder will reach soon: a seek
    assert s.run is not first and s.run.start == 8
    # A restarted encoder cuts up to a frame differently; its neighbours must come from it too.
    assert [key[1] for key in vod._cache if key[0] == s.id] == [8]
    await vod.stop(s.id)
