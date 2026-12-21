"""Day 39, picture team (docs/PICTURE.md): an HDR film converted for a screen that can't show HDR is tone mapped to
SDR BT.709 and tagged so. Before, NVENC and libx264 wrote 8-bit pixels still tagged PQ/BT.2020, and every player
showed them washed out (grey blacks, pale skin): Samsung's TV page, Firefox, Chrome without HEVC, the Nebula's forced
H.264 and Apple's re-encode after a refused copy.

1. ``plan`` keeps a 10-bit stream's colour (``transfer``, ``primaries``, ``matrix``); 8-bit plans are unchanged.
2. ``_video_args`` tone maps an HDR plan on every encoder (CPU, nvenc, cuda), resized or not, and leaves SDR as it was.
3. A 10-bit plan stored before day 39 (no ``transfer``) gets its colour from one ffprobe on its first Play, in memory
   and in SQLite, keeping its refusal marks; a failed probe plays the stored plan as before.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import pytest

from app import gpu, transcode
from app.db import Database

pytestmark = pytest.mark.usefixtures("fresh_playback")

MKV = "matroska,webm"
MIME = "video/x-matroska"
PQ = {"color_transfer": "smpte2084", "color_primaries": "bt2020", "color_space": "bt2020nc"}
HLG = {"color_transfer": "arib-std-b67", "color_primaries": "bt2020", "color_space": "bt2020nc"}
SDR10 = {"color_transfer": "bt709", "color_primaries": "bt709", "color_space": "bt709"}


def _raw(width: int = 3840, height: int = 2160, pix: str = "yuv420p10le", colour: dict[str, str] | None = None,
         codec: str = "hevc") -> dict[str, Any]:
    video = {"codec_type": "video", "codec_name": codec, "pix_fmt": pix, "width": width, "height": height,
             "avg_frame_rate": "24000/1001", **(PQ if colour is None else colour)}
    audio = {"codec_type": "audio", "codec_name": "aac", "channels": 2, "tags": {"language": "eng"},
             "disposition": {"default": 1}}
    return {"format": {"format_name": MKV, "duration": "3600.0", "bit_rate": "20000000"}, "streams": [video, audio]}


def _forced(raw: dict[str, Any]) -> dict[str, Any]:
    return transcode.plan(raw, MIME) | transcode.FORCED


def _vf(args: list[str]) -> str:
    return args[args.index("-vf") + 1]


def _tags(args: list[str]) -> dict[str, str]:
    return {flag: args[args.index(flag) + 1] for flag in ("-color_primaries", "-color_trc", "-colorspace",
                                                          "-color_range") if flag in args}


SDR_TAGS = {"-color_primaries": "bt709", "-color_trc": "bt709", "-colorspace": "bt709", "-color_range": "tv"}


# ----- 1. the plan keeps a 10-bit stream's colour


@pytest.mark.parametrize(("colour", "expected"), [(PQ, "smpte2084"), (HLG, "arib-std-b67"), (SDR10, None)],
                         ids=["pq", "hlg", "sdr-10bit"])
def test_plan_keeps_the_colour_of_a_10_bit_stream(colour: dict[str, str], expected: str | None) -> None:
    info = transcode.plan(_raw(colour=colour), MIME)
    assert info["video"]["transfer"] == colour["color_transfer"], "before: no colour in the plan"
    assert info["video"]["primaries"] == colour["color_primaries"]
    assert info["video"]["matrix"] == colour["color_space"]
    assert transcode.hdr(info) == expected


def test_an_8_bit_plan_is_unchanged_and_never_hdr() -> None:
    info = transcode.plan(_raw(1920, 1080, "yuv420p", codec="h264"), MIME)
    assert not {"transfer", "primaries", "matrix"} & set(info["video"])
    assert transcode.hdr(info) is None


def test_a_10_bit_stream_without_colour_tags_is_not_hdr() -> None:
    raw = _raw()
    for key in PQ:
        del raw["streams"][0][key]
    info = transcode.plan(raw, MIME)
    assert info["video"]["transfer"] is None, "probed: the next Play doesn't probe it again"
    assert transcode.hdr(info) is None and not transcode._needs_colour(info)


# ----- 2. the conversion tone maps HDR on every encoder


@pytest.mark.parametrize("size", [(3840, 2160), (1920, 1080)], ids=["4k-resized", "1080p-not-resized"])
@pytest.mark.parametrize("encoder", [gpu.CPU, gpu.NVENC, gpu.CUDA])
def test_an_hdr_conversion_is_tone_mapped_and_tagged_sdr(tmp_path: Path, encoder: str,
                                                         size: tuple[int, int]) -> None:
    args = transcode.hls_args(tmp_path / "a.mkv", _forced(_raw(*size)), 30.0, 0, tmp_path, encoder=encoder)
    vf = _vf(args)
    assert vf.endswith(transcode.TONEMAP), f"before: no tone map, PQ pixels written as SDR: {vf}"
    assert "tonemap=tonemap=mobius" in vf and vf.endswith("format=yuv420p")
    assert _tags(args) == SDR_TAGS, "before: no tags, ffmpeg passed PQ/BT.2020 on from the source"
    assert args[args.index("-filter_threads") + 1] == transcode.TONEMAP_THREADS
    assert args.count("-vf") == 1
    resized = size[0] > transcode.MAX_WIDTH
    if encoder == gpu.CUDA:
        # The GPU decodes and resizes in 10 bits; the tone map gets the frames in system memory.
        assert vf.startswith("scale_cuda="), vf
        assert "format=p010:passthrough=0,hwdownload,format=p010le," in vf
        assert ("w=1920:h=1080" in vf.split(",")[0]) == resized
    else:
        assert vf.startswith("scale=") == resized, vf


@pytest.mark.parametrize("encoder", [gpu.CPU, gpu.NVENC, gpu.CUDA])
def test_hlg_is_tone_mapped_too(tmp_path: Path, encoder: str) -> None:
    args = transcode.hls_args(tmp_path / "a.mkv", _forced(_raw(colour=HLG)), 0.0, 0, tmp_path, encoder=encoder)
    assert _vf(args).endswith(transcode.TONEMAP)


@pytest.mark.parametrize("encoder", [gpu.CPU, gpu.NVENC, gpu.CUDA])
@pytest.mark.parametrize("raw", [_raw(colour=SDR10), _raw(1920, 1080, "yuv420p", codec="h264")],
                         ids=["sdr-10bit", "sdr-8bit"])
def test_sdr_conversions_are_unchanged(tmp_path: Path, encoder: str, raw: dict[str, Any]) -> None:
    info = _forced(raw)
    old = info | {"video": {k: v for k, v in info["video"].items() if k not in transcode.COLOUR_KEYS}}
    args = transcode.hls_args(tmp_path / "a.mkv", info, 30.0, 0, tmp_path, encoder=encoder)
    assert args == transcode.hls_args(tmp_path / "a.mkv", old, 30.0, 0, tmp_path, encoder=encoder)
    assert "tonemap" not in " ".join(args) and not _tags(args) and "-filter_threads" not in args


def test_low_tone_maps_an_hdr_film_too(tmp_path: Path) -> None:
    args = transcode.hls_args(tmp_path / "a.mkv", transcode.low_plan(transcode.plan(_raw(), MIME)), 0.0, 0, tmp_path,
                              encoder=gpu.NVENC)
    assert _vf(args).endswith(transcode.TONEMAP) and _tags(args) == SDR_TAGS


def test_a_copied_hevc_stream_keeps_its_hdr(tmp_path: Path) -> None:
    info = transcode.plan(_raw(), MIME, hevc=True)
    assert info["copy_video"], "an HEVC screen gets the film's own HDR picture"
    args = transcode.hls_args(tmp_path / "a.mkv", info, 0.0, 0, tmp_path, encoder=gpu.NVENC)
    assert "tonemap" not in " ".join(args) and not _tags(args)


# ----- 3. plans stored before day 39


def _old(info: dict[str, Any]) -> dict[str, Any]:
    return info | {"video": {k: v for k, v in info["video"].items() if k not in transcode.COLOUR_KEYS}}


@pytest.fixture
def stored(tmp_path: Path) -> tuple[Database, Path, tuple[int, float], tuple[Any, ...]]:
    db = Database(tmp_path / "state.db")
    db.initialize()
    film = tmp_path / "film.mkv"
    film.write_bytes(b"x" * 4096)
    st = film.stat()
    stamp = (st.st_size, st.st_mtime)
    key = (str(film), stamp[0], float(stamp[1]), MIME, False)
    raw = _raw()
    marked = _old(transcode.plan(raw, MIME, hevc=True)) | {transcode.APPLE_REFUSED: time.time()}
    transcode._store_new_plans(db, key, _old(transcode.plan(raw, MIME)), transcode._sibling_key(key), marked)
    transcode._probe_cache.clear()
    return db, film, stamp, key


def _rows(db: Database, key: tuple[Any, ...]) -> tuple[dict[str, Any], dict[str, Any]]:
    with db.connect() as conn:
        found = [conn.execute("SELECT plan FROM probe_cache WHERE cache_key=?", (transcode._plan_key(k),)).fetchone()
                 for k in (key, transcode._sibling_key(key))]
    return json.loads(found[0]["plan"]), json.loads(found[1]["plan"])


@pytest.mark.anyio
async def test_a_stored_10_bit_plan_gets_its_colour_once(anyio_backend, stored, monkeypatch) -> None:
    db, film, stamp, key = stored
    assert transcode._needs_colour(_rows(db, key)[0])
    probes: list[str] = []
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda path: probes.append(str(path)) or _raw())
    info = await transcode.probe(film, MIME, stamp=stamp, db=db)
    assert transcode.hdr(info) == "smpte2084", "before: the stored plan had no colour and played washed out"
    assert probes == [str(film)]
    plain, hevc = _rows(db, key)
    assert plain["video"]["transfer"] == hevc["video"]["transfer"] == "smpte2084", "both variants stored"
    assert transcode.APPLE_REFUSED in hevc, "the refusal mark stays"
    assert hevc["copy_video"] and not plain["copy_video"]
    # The next process reads the colour from SQLite: no ffprobe.
    transcode._probe_cache.clear()
    info = await transcode.probe(film, MIME, stamp=stamp, db=db, hevc=True)
    assert transcode.hdr(info) == "smpte2084" and probes == [str(film)]


@pytest.mark.anyio
async def test_a_failed_colour_probe_plays_the_stored_plan(anyio_backend, stored, monkeypatch, caplog) -> None:
    db, film, stamp, key = stored

    def broken(_path: Any) -> dict[str, Any]:
        raise RuntimeError("disk asleep")

    monkeypatch.setattr(transcode, "_run_ffprobe", broken)
    with caplog.at_level(logging.WARNING, logger=transcode.log.name):
        info = await transcode.probe(film, MIME, stamp=stamp, db=db)
    assert transcode.hdr(info) is None and info["mode"] == "transcode", "converts as before"
    assert "Colour probe for a stored plan failed" in caplog.text
    assert transcode._needs_colour(_rows(db, key)[0]), "nothing stored: a later process tries again"


@pytest.mark.anyio
async def test_a_stored_8_bit_plan_is_never_probed_again(anyio_backend, tmp_path: Path, monkeypatch) -> None:
    db = Database(tmp_path / "state.db")
    db.initialize()
    film = tmp_path / "film.mkv"
    film.write_bytes(b"x" * 4096)
    st = film.stat()
    stamp = (st.st_size, st.st_mtime)
    key = (str(film), stamp[0], float(stamp[1]), MIME, False)
    raw = _raw(1920, 1080, "yuv420p", codec="h264")
    transcode._store_new_plans(db, key, transcode.plan(raw, MIME), transcode._sibling_key(key),
                               transcode.plan(raw, MIME, hevc=True))
    transcode._probe_cache.clear()
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: pytest.fail("probed an 8-bit stored plan"))
    info = await transcode.probe(film, MIME, stamp=stamp, db=db)
    assert transcode.hdr(info) is None
