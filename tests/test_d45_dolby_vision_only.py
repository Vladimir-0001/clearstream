"""Day 45 (docs/PICTURE.md "Dolby Vision without HDR10"): a TV episode pressed with Get & play played with badly wrong
colours on every client. Its file was HEVC Main 10, Dolby Vision profile 5 (``dv_bl_signal_compatibility_id`` 0: no
HDR10 base layer, no colour tags), so the day 39 HDR check saw SDR and scaled it as is: green and purple.

1. Choosing: a release named DV/DoVi/Dolby Vision with no HDR/HDR10/HDR10+ word is only picked by hand
   (``manual_only``, with a plain warning), below every copy that shows right; DV with HDR10 is unchanged.
2. The plan keeps the Dolby Vision record (``dovi``); ``probe`` refuses a profile 5 picture (a copy that can't play:
   playback-info's "unreadable", a conversion's 422); a plan stored before day 45 is probed again once.
3. The press: a downloading copy whose warm-up probe shows profile 5 is dead (``wait.dead`` "wrong_colours"), so Play
   swaps to the next copy (``_film_rate``).
4. Library health flags a finished profile 5 file ("wrong_colours"), Play refuses it and the caretaker replaces it.

Mocked ffprobe answers only: no real file.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import caretaker, health, partial, releases, transcode
from app.db import Database
from app.releases import Target, group, match_release
from app.watch import _film_rate

pytestmark = pytest.mark.usefixtures("fresh_playback")

MIME = "video/x-matroska"
SHOW = Target("series", "tt0000001", "Show", "2020", "United States")
GB = 2**30
P5 = {"side_data_type": "DOVI configuration record", "dv_version_major": 1, "dv_version_minor": 0, "dv_profile": 5,
      "dv_level": 9, "rpu_present_flag": 1, "el_present_flag": 0, "bl_present_flag": 1,
      "dv_bl_signal_compatibility_id": 0}
P81 = P5 | {"dv_profile": 8, "dv_bl_signal_compatibility_id": 1}
PQ = {"color_transfer": "smpte2084", "color_primaries": "bt2020", "color_space": "bt2020nc"}


def _raw(side: dict[str, Any] | None = P5, colour: dict[str, str] | None = None,
         duration: str = "2640.0") -> dict[str, Any]:
    video = {"index": 0, "codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p10le", "width": 3840,
             "height": 1740, "avg_frame_rate": "24000/1001", **(colour or {})}
    if side is not None:
        video["side_data_list"] = [side]
    audio = {"index": 1, "codec_type": "audio", "codec_name": "eac3", "channels": 6, "tags": {"language": "eng"},
             "disposition": {"default": 1}}
    return {"format": {"format_name": "matroska,webm", "duration": duration, "bit_rate": "16000000"},
            "streams": [video, audio]}


# ----- 1. choosing


def _quality(name: str) -> Any:
    found = match_release(name, SHOW)
    assert not isinstance(found, releases.Rejection), found
    return found.quality


@pytest.mark.parametrize("name", ["Show.S01E02.2160p.WEB-DL.DV.H265-GRP", "Show.S01E02.2160p.WEB.DoVi.x265-GRP",
                                  "Show.S01E02.2160p.Dolby.Vision.x265-GRP"])
def test_a_name_with_dolby_vision_only_is_dv_only(name: str) -> None:
    quality = _quality(name)
    assert quality.hdr == "Dolby Vision" and quality.dv_only, "before: no dv_only"


@pytest.mark.parametrize("name", ["Show.S01E02.2160p.WEB-DL.DV.HDR10+.H265-GRP", "Show.S01E02.2160p.WEB.DoVi.HDR.x265",
                                  "Show.S01E02.2160p.HDR.DV.x265-GRP", "Show.S01E02.2160p.WEB.DV.HDR10Plus.x265",
                                  "Show.S01E02.2160p.WEB.HDR10.x265-GRP", "Show.S01E02.1080p.WEB.x264-GRP"])
def test_dolby_vision_with_hdr10_or_no_dolby_vision_is_not_dv_only(name: str) -> None:
    assert _quality(name).dv_only is False


def _rel(name: str, tier: str, gb: float, seeders: int, dv_only: bool = False) -> dict[str, Any]:
    res = {"2160": 2160, "1080": 1080, "720": 720}[tier]
    return {"title": name, "tier": tier, "size_bytes": int(gb * GB), "seeders": seeders, "languages": [],
            "english": True, "kind": "episode", "compat": {"level": "likely"},
            "quality": {"resolution": res, "hdr": "Dolby Vision" if dv_only else None, "dv_only": dv_only},
            "confidence": {"level": "id", "year_differs": False}}


def _ranked(choices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    listed = [r for c in choices for r in (c["release"], *c["alternates"])]
    return sorted(listed, key=lambda r: r["play_rank"])


def test_a_dolby_vision_only_copy_goes_below_every_copy_that_shows_right() -> None:
    # The press: the DV-only copy was the best shared 4K; the others are fewer-shared or smaller.
    dv = _rel("dv", "2160", 4.0, 60, dv_only=True)
    choices = group([dv, _rel("hdr", "2160", 5.0, 3), _rel("hd", "1080", 1.5, 8), _rel("sd", "720", 0.6, 2)],
                    runtime="44 min")
    ranked = _ranked(choices)
    assert ranked[-1]["title"] == "dv", "before: the DV-only copy ranked above copies that show right"
    assert dv["manual_only"] == releases.DV_ONLY_WARNING, "still selectable by hand, with a plain warning"
    assert not any(r.get("manual_only") for r in ranked[:-1])
    assert next(c for c in choices if c.get("recommended"))["release"] is not dv


def test_the_warning_joins_another_manual_reason() -> None:
    dv = _rel("dv", "2160", 4.0, 60, dv_only=True) | {"english": False, "language": "French"}
    group([dv, _rel("hd", "1080", 1.5, 8)], runtime="44 min")
    assert dv["manual_only"] == f"French · {releases.DV_ONLY_WARNING}"


def test_dolby_vision_only_alone_stays_the_one_copy_offered() -> None:
    dv = _rel("dv", "2160", 4.0, 60, dv_only=True)
    choices = group([dv], runtime="44 min")
    assert _ranked(choices) == [dv] and dv["manual_only"] == releases.DV_ONLY_WARNING


# ----- 2. the plan and probe


def test_the_plan_keeps_the_dolby_vision_record() -> None:
    p5 = transcode.plan(_raw(), MIME)
    assert p5["video"]["dovi"] == {"profile": 5, "compat": 0}, "before: no dovi in the plan"
    assert transcode.wrong_colours(p5) and transcode.raw_wrong_colours(_raw())
    p81 = transcode.plan(_raw(P81, PQ), MIME)
    assert p81["video"]["dovi"] == {"profile": 8, "compat": 1}
    assert not transcode.wrong_colours(p81) and not transcode.raw_wrong_colours(_raw(P81, PQ))
    plain = transcode.plan(_raw(None, PQ), MIME)
    assert plain["video"]["dovi"] is None and not transcode.wrong_colours(plain)
    assert not transcode.raw_wrong_colours(None) and not transcode.raw_wrong_colours({"streams": []})


def test_profile_5_without_a_compatibility_id_is_still_wrong() -> None:
    no_id = {k: v for k, v in P5.items() if k != "dv_bl_signal_compatibility_id"}
    assert transcode.raw_wrong_colours(_raw(no_id))
    assert not transcode.raw_wrong_colours(_raw({k: v for k, v in P81.items()
                                                 if k != "dv_bl_signal_compatibility_id"}))


def _film(tmp_path: Path) -> tuple[Path, tuple[int, float]]:
    film = tmp_path / "episode.mkv"
    film.write_bytes(b"x" * 4096)
    st = film.stat()
    return film, (st.st_size, st.st_mtime)


@pytest.mark.anyio
async def test_probe_refuses_a_profile_5_picture(anyio_backend, tmp_path: Path, monkeypatch) -> None:
    film, stamp = _film(tmp_path)
    db = Database(tmp_path / "state.db")
    db.initialize()
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _raw())
    for apple in (False, True):
        with pytest.raises(transcode.TranscodeUnavailable) as caught:
            await transcode.probe(film, MIME, stamp=stamp, db=db, hevc=apple)
        assert str(caught.value) == transcode.WRONG_COLOURS, "before: played as SDR, green and purple"
        assert not caught.value.transient, "a verdict on the data: the copy is marked and replaced"
    # Profile 8.1 (an HDR10 base) plays as HDR, as before.
    (tmp_path / "other").mkdir()
    other, stamp2 = _film(tmp_path / "other")
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _raw(P81, PQ))
    info = await transcode.probe(other, MIME, stamp=stamp2, db=db)
    assert transcode.hdr(info) == "smpte2084"


@pytest.mark.anyio
async def test_a_plan_stored_before_day_45_is_probed_again_once(anyio_backend, tmp_path: Path, monkeypatch) -> None:
    film, stamp = _film(tmp_path)
    db = Database(tmp_path / "state.db")
    db.initialize()
    key = (str(film), stamp[0], float(stamp[1]), MIME, False)
    raw = _raw()

    def old(info: dict[str, Any]) -> dict[str, Any]:
        return info | {"video": {k: v for k, v in info["video"].items() if k != "dovi"}}

    transcode._store_new_plans(db, key, old(transcode.plan(raw, MIME)), transcode._sibling_key(key),
                               old(transcode.plan(raw, MIME, hevc=True)))
    transcode._probe_cache.clear()
    probes: list[str] = []
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda path: probes.append(str(path)) or raw)
    with pytest.raises(transcode.TranscodeUnavailable):
        await transcode.probe(film, MIME, stamp=stamp, db=db)
    assert probes == [str(film)], "before: the stored plan had no dovi and played green and purple"
    transcode._probe_cache.clear()
    with pytest.raises(transcode.TranscodeUnavailable):
        await transcode.probe(film, MIME, stamp=stamp, db=db, hevc=True)
    assert probes == [str(film)], "stored: the next process reads it from SQLite"


# ----- 3. the press: a downloading copy probed as profile 5 is dead


@pytest.mark.anyio
@pytest.mark.parametrize(("raw", "wrong"), [(_raw(), True), (_raw(P81, PQ), False), (None, False)],
                         ids=["profile-5", "profile-8.1", "not-probed-yet"])
async def test_film_rate_says_a_profile_5_download_would_look_wrong(anyio_backend, tmp_path: Path, monkeypatch,
                                                                    raw: dict[str, Any] | None, wrong: bool) -> None:
    pf = SimpleNamespace(key="k", info_hash="ab" * 20, piece_size=0)

    async def find(_state: Any, _path: Path, _torrents: list[Any] | None = None) -> Any:
        return pf

    monkeypatch.setattr(partial, "find", find)
    monkeypatch.setattr(partial, "byte_rate", lambda _pf, _raw: 1000.0)
    monkeypatch.setattr(transcode, "partial_raw", lambda _key: raw)
    state = SimpleNamespace(settings=SimpleNamespace(downloads_dir=str(tmp_path)))
    stream = {"media": {"rel_path": "Show/episode.mkv"}}
    assert await _film_rate(state, {}, stream) == (1000.0, wrong)
    assert await _film_rate(state, {}, None) == (None, False)


# ----- 4. Library health and the caretaker


def test_health_flags_a_finished_profile_5_file_and_the_caretaker_replaces_it(tmp_path: Path, monkeypatch) -> None:
    film = tmp_path / "episode.mkv"
    film.write_bytes(b"x" * 4096)

    def run(raw: dict[str, Any]) -> Any:
        return lambda args, _timeout: subprocess.CompletedProcess(args, 0, json.dumps(raw), "")

    # duration 0: the check stops after the stream checks (no packet reads), which is all this needs
    monkeypatch.setattr(health, "_run", run(_raw(duration="0")))
    result = health._check(film, "video", None)
    codes = [i["code"] for i in result["issues"]]
    assert "wrong_colours" in codes, "before: a profile 5 file counted as healthy"
    issue = next(i for i in result["issues"] if i["code"] == "wrong_colours")
    assert issue["severity"] == "bad" and issue["message"] == health.WRONG_COLOURS_WORDS
    assert caretaker.repair_plan({"status": "bad", "issues": [issue]}) == "replace"
    assert "wrong_colours" in health.WONT_START and "wrong_colours" in health.SCAN_CANT_START

    monkeypatch.setattr(health, "_run", run(_raw(P81, PQ, duration="0")))
    assert "wrong_colours" not in [i["code"] for i in health._check(film, "video", None)["issues"]]
