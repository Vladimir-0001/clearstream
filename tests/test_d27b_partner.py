"""Day 27b (docs/GET-AND-PLAY.md "Day 27: the partner copy, held state and the add's force start"): the real-download
re-measure on production 229a4cd (~/.local/state/clearstream/getplay-d27b/REPORT.md, 39 presses) found a partner
copy picked by size alone (6 of 23 had one listed seeder), ``held`` surviving a cancel and re-add of the same hash
(press 27), and Play's force start landing one ask late (``queued_s`` median 1.9 s). Fakes model what production and
the Jetson's real qBittorrent 5.1.0 did; nothing is downloaded. The page's side (the third copy, ``play`` on its add)
is tests/gp_stuck.cjs 4c and 4d."""

from __future__ import annotations

import shutil
import time
import types
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import partial, transcode, watch
from app.releases import group
from app.routers.entertainment import play_order
from tests.helpers import wait_until
from tests.test_local_index import URL as RELEASES_URL
from tests.test_d27_getplay_speed import (  # noqa: F401 - the imported fixtures
    AVAILABILITY,
    EPISODE_PIECES,
    PACK,
    PIECE,
    RELEASES,
    LandingQbit,
    _fresh,
    _mp4,
    _pack_choice,
    _small,
    net,
    show,
)

# ------------------------------------------------------------------ 1: the partner is picked by health


def _rel(name: str, tier: str, gb: float, seeders: int | None, *, english: bool = True,
         external: bool = False) -> dict[str, Any]:
    return {"title": name, "tier": tier, "size_bytes": int(gb * 2**30), "seeders": seeders, "languages": [],
            "english": english, "magnet_url": f"magnet:?xt=urn:btih:{name}", "availability": {"level": "good"},
            "compat": {"level": "external" if external else "browser"}, "quality": {"resolution": 1080},
            "confidence": {"year_differs": False}}


def test_the_partner_is_a_well_shared_copy_not_the_smallest_one_seeder() -> None:
    """Production press 6: a held 4 MB/s copy (66 listed) got a partner with 1 listed seeder; press 19's partner sent
    nothing in 245 s. The page tried the copies after the Recommended one by start cost and size alone. Now the order
    is the server's (``play_rank``): watchable audio and not a cam, then at least WEAK_SEEDERS (the healthy-copy rule's
    line) before a weak copy, then start cost and size as before; weak ones best shared first."""
    choices = group([
        _rel("rec 1080p", "1080", 2.0, 66),
        _rel("dud 1080p", "1080", 1.0, 1),  # smaller: before, it was the partner
        _rel("shared 1080p", "1080", 3.0, 40),
        _rel("few 1080p", "1080", 0.8, 4),
        _rel("converted 1080p", "1080", 2.5, 30, external=True),
        _rel("small 720p", "720", 0.7, 12),
        _rel("cam", "cam", 0.5, 300),
        _rel("dubbed 1080p", "1080", 0.6, 90, english=False),
    ])
    order = [r["title"] for r in play_order({"choices": choices})]
    assert order == ["rec 1080p", "small 720p", "shared 1080p", "converted 1080p", "few 1080p", "dud 1080p",
                     "cam", "dubbed 1080p"], order
    ranks = sorted((r["play_rank"], r["title"]) for c in choices for r in (c["release"], *c["alternates"]))
    assert [t for _, t in ranks] == order, "every copy carries its place, the Recommended one first"


def test_a_copy_with_no_seeder_count_goes_after_the_well_shared_and_before_the_weak() -> None:
    """Desk review: a source that lists no seeder count (None) counted as 0 seeders, so its copy went after every
    listed one, even a one-seeder dud. Nothing says it is weak: it goes between."""
    choices = group([
        _rel("rec 1080p", "1080", 2.0, 66),
        _rel("dud 1080p", "1080", 0.5, 1),
        _rel("unlisted 1080p", "1080", 0.9, None),
        _rel("shared 1080p", "1080", 3.0, 40),
    ])
    order = [r["title"] for r in play_order({"choices": choices})]
    assert order == ["rec 1080p", "shared 1080p", "unlisted 1080p", "dud 1080p"], order


def test_the_web_lookup_answer_carries_each_copys_place(net) -> None:  # noqa: F811
    """The web's ``playCandidates`` sorts by ``play_rank`` (it no longer sorts by size itself), so every copy in the
    answer carries one, and the TV's ``play_order`` is the same order."""
    data = net.client.get(RELEASES_URL, params={"wait": 5, "play": "true", "order": "true"}).json()
    copies = [r for c in data["choices"] for r in (c["release"], *c["alternates"])]
    assert copies and all(isinstance(r.get("play_rank"), int) for r in copies)
    assert sorted(r["play_rank"] for r in copies) == list(range(len(copies)))
    recommended = next(c["release"] for c in data["choices"] if c.get("recommended"))
    assert recommended["play_rank"] == 0
    assert data["play_order"] == play_order(data)[:3]


# ------------------------------------------------------------------ 2: held survives a cancel and re-add


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0


def _press(client, fake_qbit, media_root, *, play: bool = False) -> str:
    """Get & play of episode 3 out of a 3-episode MP4 pack, as tests/test_d27_getplay_speed.py's, the add marked as
    Play's own (``play``) or not. A real qBittorrent 5.1.0 applies the add's ``forced`` and ``tags`` (checked on the
    Jetson): so does this one."""
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    body = {"provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True}
    assert client.post("/api/torrents/from-result", json=body | ({"play": True} if play else {})).status_code == 201
    form = dict(httpx.QueryParams(fake_qbit.added[-1]["body"].decode()))
    size = EPISODE_PIECES * PIECE
    names = ["Crown.of.Embers.S02E01.mp4", "Crown.of.Embers.S02E02.mp4", "Crown.of.Embers.S02E03.mp4"]
    fake_qbit.files[digest] = [{"index": i, "name": f"{PACK}/{n}", "size": size, "progress": 0.0, "priority": 1}
                               for i, n in enumerate(names)]
    forced = form.get("forced") == "true"
    fake_qbit.torrents[digest] = {
        "hash": digest, "name": PACK, "state": "forcedDL" if forced else "downloading", "progress": 0.0,
        "added_on": int(time.time()), "save_path": "/downloads", "content_path": f"/downloads/{PACK}",
        "size": 3 * size, "dlspeed": 4_000_000, "f_l_piece_prio": True, "num_seeds": 5, "num_leechs": 0,
        "force_start": forced, "tags": form.get("tags", ""),
    }
    _mp4(media_root / PACK / names[2], size)
    partial.gate_for(client.app.state.cs).warm = lambda pf: None  # no ffprobe: the bytes decide here
    return digest


def _stream(client, digest: str) -> dict[str, Any]:
    _fresh(client)
    partial.gate_for(client.app.state.cs).pieces._cache.clear()  # a fresh piece map each ask
    row = client.get(AVAILABILITY, params={"hashes": digest, "plan": "true"}).json()["downloads"][0]
    return row.get("stream") or {}


@pytest.fixture
def fake_qbit() -> LandingQbit:
    return LandingQbit()


def test_a_copy_cancelled_and_added_again_is_not_held_at_once(show, fake_qbit, media_root, monkeypatch) -> None:  # noqa: F811
    """Production press 27: a copy cancelled with its files and added again an hour later read ``held`` 3.5 s after the
    new add, so Play started a needless second copy. Its opening's "grew" time was the old copy's: the head was 0 at
    the cancel and 0 again at the re-add, so it never "grew". Now a new add of a hash starts with no held state."""
    clock = Clock()
    monkeypatch.setattr(partial, "time", types.SimpleNamespace(**{**vars(time), "monotonic": lambda: clock.t}))
    client = show.client
    fake_qbit.per_read = 0  # nothing of the opening arrives, at 4 MB/s: one piece held
    digest = _press(client, fake_qbit, media_root)
    assert _stream(client, digest)["held"] is False
    clock.t += 31
    assert _stream(client, digest)["held"] is True, "held after 30 s (the day-27 rule, unchanged)"
    assert client.post(f"/api/torrents/{digest}/cancel").status_code == 204
    assert digest not in fake_qbit.torrents
    clock.t += 3600  # an hour later, Play on the same copy again
    assert _press(client, fake_qbit, media_root) == digest
    clock.t += 3.5
    assert _stream(client, digest)["held"] is False, "before: held 3.5 s after the new add (the old copy's time)"
    clock.t += 30.0
    assert _stream(client, digest)["held"] is True, "the new copy's own 30 s (from its first look) still count"


def test_a_re_add_forgets_the_stuck_piece_clock_and_the_old_map() -> None:
    """The same for the stuck-piece check (``Pieces._unstick``'s first gap and its time, the last nudge) and the shared
    piece map: an old copy's would count against the new one. Only that hash's are dropped."""
    state = types.SimpleNamespace(qbit=None, settings=None)
    gate = partial.gate_for(state)
    old, other = "a" * 40, "b" * 40
    for digest in (old, other):
        gate.openings[digest] = {"head": 0, "grew": {0: (0, 1.0)}}
        gate.pieces._first_gap[digest] = (0, 1.0)
        gate.pieces._nudged[digest] = 1.0
        gate.pieces._cache[digest] = (1.0, [2, 2, 0])
        gate._probe_failed[f"{digest}:0"] = 1.0
    partial.forget(state, old.upper())
    assert old not in gate.openings and old not in gate.pieces._first_gap and old not in gate.pieces._nudged
    assert old not in gate.pieces._cache and f"{old}:0" not in gate._probe_failed
    assert other in gate.openings and other in gate.pieces._first_gap and other in gate.pieces._cache
    assert f"{other}:0" in gate._probe_failed
    partial.forget(types.SimpleNamespace(), old)  # no gate yet: nothing to do, and none is made


# ------------------------------------------------------------------ 3: force start in Play's own add


def test_plays_own_add_is_force_started_in_the_add_and_released_when_ready(show, fake_qbit, media_root) -> None:  # noqa: F811
    """REPORT.md "Did queued_s drop to about 0": force start switched on in the background after the first Play ask,
    so that ask (at 0.05-0.5 s) still saw qBittorrent's queue. Now Play's own add (``play``) is force-started and
    tagged in the add itself: no ask ever forces it, and its wait's end releases it as before."""
    client = show.client
    digest = _press(client, fake_qbit, media_root, play=True)
    form = dict(httpx.QueryParams(fake_qbit.added[-1]["body"].decode()))
    assert (form.get("forced"), form.get("tags")) == ("true", watch.FORCED_TAG), "before: an add without force start"
    assert watch._play_stages(client.app.state.cs)[digest]["forced"] is True
    first = client.get(AVAILABILITY, params={"hashes": digest, "plan": "true"}).json()["downloads"][0]
    assert first["phase"] != "queued", "the first ask already sees it forced, not waiting in the queue"
    ready = wait_until(lambda: _stream(client, digest).get("ready"), step=0.03)
    assert ready
    assert wait_until(lambda: fake_qbit.forced == [(digest, "false")]), "never forced again by an ask; released"
    assert wait_until(lambda: fake_qbit.torrents[digest].get("tags") == ""), "untagged once released"


def test_a_chooser_download_is_never_force_started(show, fake_qbit, media_root) -> None:  # noqa: F811
    """A chooser's Download (and the TV's and Android's adds, which don't say ``play``) is added as before: no force
    start in the add. The day-27 first-ask rule still applies only to Play's wait (plan=true)."""
    client = show.client
    _press(client, fake_qbit, media_root)
    form = dict(httpx.QueryParams(fake_qbit.added[-1]["body"].decode()))
    assert "forced" not in form and "tags" not in form


def test_beta_never_forces_plays_add(show, fake_qbit, media_root, monkeypatch) -> None:  # noqa: F811
    """With CLEARSTREAM_QBIT_AUTOMATION off (beta), Clearstream changes nothing in qBittorrent on its own."""
    client = show.client
    monkeypatch.setattr(client.app.state.cs.settings, "qbit_automation", False)
    digest = _press(client, fake_qbit, media_root, play=True)
    form = dict(httpx.QueryParams(fake_qbit.added[-1]["body"].decode()))
    assert "forced" not in form
    assert not watch._play_stages(client.app.state.cs)[digest].get("forced")


# ------------------------------------------------------------------ 4: "ready" and the HLS start agree

MIB = 1 << 20
BIG_PIECE = 4 * MIB  # press 5's copy: 4 MiB pieces, ready with pieces 0-1 (8 MiB) and its moov


def _box(kind: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return (8 + len(body)).to_bytes(4, "big") + kind + body


def _full(kind: bytes, *ints: int, wide: int = 4) -> bytes:
    """A full box (version 0) of 4-byte fields (``wide`` bytes for co64's)."""
    return _box(kind, b"\0\0\0\0", *(n.to_bytes(wide if kind == b"co64" and i > 0 else 4, "big")
                                     for i, n in enumerate(ints)))


def _long_gop_mp4(path: Path, *, gop_s: int = 20, rate: int = 500_000) -> tuple[int, int]:
    """An MP4 laid out as a release is (ftyp, the mdat, the moov at the end): 24 fps video at ``rate`` bytes/s with a
    keyframe every ``gop_s`` s, and 48 kHz AAC in one chunk a second after each second of picture. Returns the end of
    the picture's first keyframe at or after 2 s (where a copied segment ends) and of the sound up to it."""
    fps, seconds, frame = 24, 60, rate // 24
    audio_chunk, per = 47 * 400, 47  # ~1 s of 1024-sample AAC frames, 400 bytes each
    ftyp = _box(b"ftyp", b"isom", b"\0\0\x02\0", b"isom")
    at = len(ftyp) + 8
    video_chunks, audio_chunks = [], []
    for second in range(seconds):
        video_chunks.append(at)
        at += fps * frame
        audio_chunks.append(at)
        at += audio_chunk
    mdat_size = at - len(ftyp)
    keys = [1 + k * fps * gop_s for k in range(seconds // gop_s)]
    video = _box(b"trak", _box(b"mdia", _full(b"mdhd", 0, 0, fps, seconds * fps, 0),
                                _full(b"hdlr", 0, int.from_bytes(b"vide", "big"), 0, 0, 0),
                                _box(b"minf", _box(b"stbl", _full(b"stts", 1, seconds * fps, 1),
                                                   _full(b"stss", len(keys), *keys),
                                                   _full(b"stsz", 0, seconds * fps, *([frame] * seconds * fps)),
                                                   _full(b"stsc", 1, 1, fps, 1),
                                                   _full(b"stco", len(video_chunks), *video_chunks)))))
    sound = _box(b"trak", _box(b"mdia", _full(b"mdhd", 0, 0, 48_000, seconds * 48_000, 0),
                                _full(b"hdlr", 0, int.from_bytes(b"soun", "big"), 0, 0, 0),
                                _box(b"minf", _box(b"stbl", _full(b"stts", 1, seconds * per, 1024),
                                                   _full(b"stsz", 400, seconds * per),
                                                   _full(b"stsc", 1, 1, per, 1),
                                                   _full(b"stco", len(audio_chunks), *audio_chunks)))))
    moov = _box(b"moov", _full(b"mvhd", 0, 0, 1000, seconds * 1000), video, sound)
    with path.open("wb") as fh:
        fh.write(ftyp + mdat_size.to_bytes(4, "big") + b"mdat")
        fh.seek(at)
        fh.write(moov)
    first = keys[1]  # the sample number of the first keyframe at 2 s or later
    picture = video_chunks[(first - 1) // fps] + ((first - 1) % fps + 1) * frame
    heard = int((first - 1) / fps * 48_000 // 1024) + 1  # the last sound sample at or before that keyframe's time
    chunk, within = divmod(heard - 1, per)
    return picture, audio_chunks[chunk] + (within + 1) * 400


def _partial(path: Path, head: int) -> tuple[partial.PartialFile, list[int]]:
    """The file as a 4 MiB-piece download with its first ``head`` bytes and its last piece (the moov) on disk."""
    size = path.stat().st_size
    pieces = -(-size // BIG_PIECE)
    have = set(range(head // BIG_PIECE)) | {pieces - 1}
    return partial.PartialFile("e5" * 20, 0, path, size, 0, BIG_PIECE), [2 if p in have else 0 for p in range(pieces)]


def test_a_long_gop_mp4_is_not_ready_before_its_first_segment_can_be_made(tmp_path, monkeypatch) -> None:
    """Production press 5: "ready" with 8 MiB on disk (15 s at the average bitrate, at least MIN_START_BYTES) and its
    piece 2 missing; the HLS start's first playlist then answered 503 for 8 s. A copied segment ends only at a
    keyframe, so the start needs the bytes through the first keyframe at 2 s or later: 10.5 MB here, past 8 MiB.
    "ready" now waits for them, read from the moov (the real ffmpeg check is the next test)."""
    monkeypatch.setattr(partial, "READY_BYTES", 24 * MIB)
    monkeypatch.setattr(partial, "MIN_START_BYTES", 8 * MIB)
    film = tmp_path / "Long.Gop.2021.1080p.WEB.mp4"
    picture, heard = _long_gop_mp4(film)
    monkeypatch.setitem(transcode._partial_raw, f"{'e5' * 20}:0", {"format": {"bit_rate": str(500_000 * 8)}})
    pf, pieces = _partial(film, 8 * MIB)
    found = partial.readiness(pf, pieces, 4_000_000)
    assert picture > 8 * MIB and found["index_ready"]
    assert found["need_bytes"] == max(picture, heard) + partial.SEGMENT_MARGIN
    assert found["ready"] is False, "before: ready with 8 MiB, which the HLS start can't use"
    pf, pieces = _partial(film, 12 * MIB)
    assert partial.readiness(pf, pieces, 4_000_000)["ready"] is True
    # A 2 s GOP keeps the bytes rule: 8 MiB, ready as before.
    short = tmp_path / "Short.Gop.2021.1080p.WEB.mp4"
    _long_gop_mp4(short, gop_s=2)
    pf, pieces = _partial(short, 8 * MIB)
    found = partial.readiness(pf, pieces, 4_000_000)
    assert (found["need_bytes"], found["ready"]) == (8 * MIB, True)


def test_a_moov_claiming_more_than_the_read_limit_keeps_the_bytes_rule(tmp_path, monkeypatch) -> None:
    """Desk review: the first-keyframe check read the whole moov into memory, whatever size the box claimed (a broken
    or hostile file: gigabytes). Past MOOV_READ_MAX it isn't read; the bytes rule answers."""
    monkeypatch.setattr(partial, "READY_BYTES", 24 * MIB)
    monkeypatch.setattr(partial, "MIN_START_BYTES", 8 * MIB)
    monkeypatch.setattr(partial, "MOOV_READ_MAX", 1024)  # smaller than this film's real index
    film = tmp_path / "Long.Gop.2021.1080p.WEB.mp4"
    _long_gop_mp4(film)
    monkeypatch.setitem(transcode._partial_raw, f"{'e5' * 20}:0", {"format": {"bit_rate": str(500_000 * 8)}})
    pf, pieces = _partial(film, 8 * MIB)
    found = partial.readiness(pf, pieces, 4_000_000)
    assert (found["need_bytes"], found["ready"]) == (8 * MIB, True), found


def test_a_file_without_a_readable_index_keeps_the_bytes_rule(tmp_path, monkeypatch) -> None:
    """An MKV, or an MP4 whose moov isn't there yet or can't be read: 0, the bytes rule alone, as before."""
    film = tmp_path / "f.mp4"
    _mp4(film, 64 * PIECE)
    pf = partial.PartialFile("e6" * 20, 0, film, 64 * PIECE, 0, PIECE)
    assert partial.first_segment_bytes(pf, [2] * 64) == 0, "a moov with no tracks"
    long_gop = tmp_path / "g.mp4"
    _long_gop_mp4(long_gop)
    pf, pieces = _partial(long_gop, 8 * MIB)
    pieces[-1] = 0
    assert partial.first_segment_bytes(pf, pieces) == 0, "its moov not on disk yet (and not kept as known)"
    pieces[-1] = 2
    assert partial.first_segment_bytes(pf, pieces) > 8 * MIB
    mkv = tmp_path / "f.mkv"
    mkv.write_bytes(b"\0" * 1024)
    assert partial.first_segment_bytes(partial.PartialFile("e7" * 20, 0, mkv, 1024, 0, PIECE), [2]) == 0


FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")


class _Map:
    def __init__(self, pieces: list[int]) -> None:
        self.pieces = pieces

    async def piece_states(self, info_hash: str) -> list[int]:
        return self.pieces


@pytest.mark.skipif(not (FFMPEG and FFPROBE and transcode.available()), reason="real FFmpeg/ffprobe not installed")
@pytest.mark.usefixtures("fresh_playback")
@pytest.mark.parametrize("head_mib", [8, 12])
@pytest.mark.anyio
async def test_ready_means_the_hls_start_answers_its_first_playlist(tmp_path, head_mib, monkeypatch) -> None:
    """With production's ffmpeg (scripts/sandbox/pytest-ffmpeg51.sh without --ci; CI has none and skips it): a 20 s
    GOP film at 4 Mbit/s, its moov and 8 or 12 MiB on disk, read through the gate as a download is. Whenever readiness
    says ready, the copied HLS start answers its first playlist within HLS_START_TIMEOUT. Before: ready at 8 MiB, and
    the playlist answered 503 after 8.0 s (12 MiB: 1.6 s)."""
    import asyncio
    import json
    import subprocess

    monkeypatch.setattr(partial, "READY_BYTES", 24 * MIB)
    monkeypatch.setattr(partial, "MIN_START_BYTES", 8 * MIB)
    film = tmp_path / "Long.Gop.2021.720p.WEB.mp4"
    await asyncio.to_thread(subprocess.run, [
        FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
        "testsrc2=s=1280x720:r=24:d=60", "-f", "lavfi", "-i", "sine=f=440:r=48000:d=60", "-c:v", "libx264", "-preset",
        "ultrafast", "-g", "480", "-keyint_min", "480", "-sc_threshold", "0", "-b:v", "4M", "-maxrate", "4M", "-bufsize",
        "8M", "-c:a", "aac", "-b:a", "128k", str(film)], check=True, timeout=300)
    pf, pieces = _partial(film, head_mib * MIB)
    state = types.SimpleNamespace(qbit=_Map(pieces), settings=None)
    url = await partial.gate_for(state).url(pf)
    raw = json.loads((await asyncio.to_thread(subprocess.run, [
        FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", url],
        capture_output=True, check=True, timeout=60)).stdout)
    monkeypatch.setitem(transcode._partial_raw, pf.key, raw)
    found = partial.readiness(pf, pieces, 4_000_000)
    assert found["ready"] is (head_mib == 12), found
    if not found["ready"]:
        return  # Play keeps waiting (or races another copy): no start is offered that can't answer
    info = transcode.plan(raw, "video/mp4")
    assert info["copy_video"]
    session = await transcode.start_hls(film, info, 0, 0, tmp_path / "hls", 1, source=url)
    try:
        await transcode.hls_file(session.id, "index.m3u8")  # raises TranscodePending (the 503) when it can't
    finally:
        await transcode.stop_hls(session.id)  # desk review: its ffmpeg never outlives the test's event loop
