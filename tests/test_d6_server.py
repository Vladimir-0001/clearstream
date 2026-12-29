"""Day 6, server team (docs/LIBRARY-HEALTH.md, docs/IOS-PLAYBACK.md and docs/STREAMING.md, each "Day 6").

1. U5-6: ``/api/health``'s counts said ``"warning": 0`` above a ``played_damage`` warning row (an unchecked file a
   player reported): such a file now counts as a warning, as its row says, for whoever's view it is (a member: the
   spots that member may see; the administrator: all), over every file, not only the listed ones; ``checked`` says how
   many files have a check, which the counts no longer give.
2. U5-4: two screens of one name stopped within the same minute both read "started under a minute ago": seconds.
3. VOD: Apple's player asks for its start fragment, then the two before it; a session's first encoder starts there
   (``vod.START_BACK``, three since 12-28: Safari asks for three back), so an Apple start costs one encoder.
4. The administrator's ``playback-info`` says when a live ``copy_refused`` mark was made (``copy_refused``), for the
   title page's "Copy again for Apple"; nobody gets the plan's raw mark field.
"""

from __future__ import annotations

import asyncio
import bisect
import itertools
import shutil
import subprocess
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import health, transcode, vod
from app.routers import media
from tests.test_accounts import create, member
from tests.test_d4_conversion import _signins, _stopped
from tests.test_d4_player import film, report  # noqa: F401 - shared fixture
from tests.test_d5_applehevc import CHROME_MAC, IPHONE_APP, films  # noqa: F401 - shared fixture
from tests.test_vod import _track_spans, clean_vod  # noqa: F401 - shared fixture

# ----- 1. U5-6: health counts


def _ok(authed: TestClient, media_id: int) -> None:
    state = authed.app.state.cs  # type: ignore[attr-defined]
    with state.db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id=?", (media_id,)).fetchone()
    health.store(state.db, media_id, row["rel_path"], row["size"], row["mtime"],
                 {"status": "ok", "issues": [], "checked_at": time.time(), "version": health.VERSION})


def test_u5_6_an_unchecked_file_a_player_reported_counts_as_the_warning_its_row_is(authed, film) -> None:  # noqa: F811
    before = authed.get("/api/health").json()
    assert before["counts"]["warning"] == 0 and before["checked"] == 0
    assert report(authed, film, 2829.4) == 204  # the administrator's report
    summary = authed.get("/api/health").json()
    [item] = summary["items"]
    assert item["status"] == "warning" and item["checked_at"] is None
    assert summary["counts"]["warning"] == 1, "the row says warning: so do the counts (production: 0)"
    assert summary["counts"]["unchecked"] == before["counts"]["unchecked"] - 1
    assert summary["total"] == before["total"]
    assert summary["checked"] == 0, "it is still not checked: 'N of M files checked' must not count it"


def test_u5_6_each_view_counts_the_spots_it_is_shown(authed, film) -> None:  # noqa: F811
    create(authed, "sister")
    create(authed, "cousin")
    sister, cousin = member(authed, "sister"), member(authed, "cousin")
    assert report(sister, film, 600) == 204  # one account's word: shown to her and the administrator only
    counts = {who: c.get("/api/health").json() for who, c in (("admin", authed), ("sister", sister),
                                                                ("cousin", cousin))}
    assert {who: s["counts"]["warning"] for who, s in counts.items()} == {"admin": 1, "sister": 1, "cousin": 0}
    assert {who: len(s["items"]) for who, s in counts.items()} == {"admin": 1, "sister": 1, "cousin": 0}
    assert authed.post(f"/api/media/{film}/health/played/confirm", json={"at_seconds": 600}).status_code == 204
    assert cousin.get("/api/health").json()["counts"]["warning"] == 1, "confirmed: everyone is warned and counts it"


def test_u5_6_the_counts_cover_files_past_the_listed_ones(authed, film, monkeypatch) -> None:  # noqa: F811
    _ok(authed, film)
    assert report(authed, film, 95) == 204
    monkeypatch.setattr(health, "PROBLEMS_MAX", 0)  # the list stops before this file
    summary = authed.get("/api/health").json()
    assert summary["items"] == []
    assert summary["counts"]["ok"] == 0 and summary["counts"]["warning"] == 1
    assert summary["checked"] == 1


# ----- 2. U5-4: same-minute screens


@pytest.mark.anyio
@pytest.mark.parametrize(("started", "words"), [(16.4, "started 16 s ago"), (59.9, "started 59 s ago"),
                                                (0.3, "started just now"), (61, "started 1 minute ago")])
async def test_u5_4_screens_of_one_name_within_a_minute_are_told_apart_in_seconds(anyio_backend, started: float,
                                                                                  words: str) -> None:
    state = _signins(("phone", "browser", "Chrome on Android", 3 * 86400), ("tablet", "browser", "Chrome on Android", 60))
    _stopped("phone", started=started, idle=2)
    note = (await media._replaced_note(state, [("hls", "phone")]))["replaced"]
    assert note == (f"Started here. Playback on your other screen (Chrome on Android, {words}) was stopped: one "
                    "account can play on 2 screens at once.")
    assert len(note) <= transcode.TEXT_MAX


@pytest.mark.anyio
async def test_u5_4_a_sign_in_under_a_minute_old_is_named_in_seconds_too(anyio_backend) -> None:
    state = _signins(("phone", "browser", "Chrome on Android", 45.2), ("tablet", "browser", "Chrome on Android", 60))
    transcode._stopped_screens.clear()  # native VOD records no film start
    note = (await media._replaced_note(state, [("vod", "phone")]))["replaced"]
    assert "(Chrome on Android, signed in 45 s ago)" in note, note


@pytest.mark.anyio
async def test_u5_4_the_longest_name_still_fits(anyio_backend) -> None:
    long = "A" * 200
    state = _signins(("phone", "browser", long, 3 * 86400), ("tablet", "browser", long, 60))
    _stopped("phone", started=59, idle=1)
    note = (await media._replaced_note(state, [("hls", "phone")]))["replaced"]
    assert len(note) <= transcode.TEXT_MAX and "started 59 s ago" in note


# ----- 3. VOD: the first encoder starts START_BACK (3) fragments back


async def _film(tmp_path, seconds: int = 60):
    src = tmp_path / "movie.mkv"
    await asyncio.to_thread(subprocess.run, [shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
        "testsrc2=size=320x180:rate=24000/1001", "-f", "lavfi", "-i", "sine=sample_rate=48000",
        "-t", str(seconds), "-c:v", "libx264", "-g", "48", "-c:a", "ac3", str(src)], check=True, capture_output=True)
    return src


def _count_runs(monkeypatch) -> list[int]:
    starts: list[int] = []
    real = vod._start_run

    async def counted(session, index, *args, **kwargs):
        starts.append(index)
        return await real(session, index, *args, **kwargs)

    monkeypatch.setattr(vod, "_start_run", counted)
    return starts


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
@pytest.mark.parametrize("copy", [False, True])
async def test_apples_start_then_two_back_costs_one_encoder(tmp_path, monkeypatch, copy: bool) -> None:
    src = await _film(tmp_path)
    info = await transcode.probe(src, "video/x-matroska") | {"copy_video": copy}
    starts = _count_runs(monkeypatch)
    s = await vod.start(src, info, 31, 0, tmp_path / "hls", apple=True)  # a resume point, Apple's media engine
    assert s.info["copy_video"] is copy
    first = bisect.bisect_right(s.boundaries, s.start) - 1
    assert first >= 2
    spans = {}
    for index in (first, first - 2, first - 1, first, first + 1):  # what Apple's player asked for (day-5 log)
        init = await vod.file(s, f"init{index:05d}.mp4")
        spans[index] = _track_spans(init, await vod.file(s, f"seg{index:05d}.m4s"))
    assert starts == [first - vod.START_BACK], f"one encoder, from START_BACK fragments back: {starts}"
    assert s.run.start == first - 3 and s.run.keep == {first - 3}, "the asked ones were served; the third stays kept"
    for a, b in itertools.pairwise(range(first - 2, first + 2)):  # one encoder: exactly contiguous
        for track, (scale, _first, end) in spans[a].items():
            assert spans[b][track][1] == end, f"{a}->{b} track {track}: {(spans[b][track][1] - end) / scale:+.4f}s"
    # Day 3's placement: each fragment on the movie clock where the playlist puts it.
    for index, tracks in spans.items():
        for scale, begin, _end in tracks.values():
            assert abs(begin / scale - s.boundaries[index]) < 0.1, index
    await vod.stop(s.id)


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
async def test_safaris_start_then_three_back_costs_one_encoder(tmp_path, monkeypatch) -> None:
    """12-28 production (12:32): Safari asked for the resume fragment's init, then went three back (34, then 31, 32,
    33, 34). With two back, 31 was before the run (32): a second encoder from 31, ~19 s to the picture on a CPU AV1
    resume instead of ~8 (docs/STREAMING.md "12-28: Safari goes three back")."""
    src = await _film(tmp_path)
    info = await transcode.probe(src, "video/x-matroska") | {"copy_video": False}
    starts = _count_runs(monkeypatch)
    s = await vod.start(src, info, 31, 0, tmp_path / "hls", apple=True)
    first = bisect.bisect_right(s.boundaries, s.start) - 1
    assert first >= 3
    await vod.file(s, f"init{first:05d}.mp4")
    for index in range(first - 3, first + 2):
        await vod.file(s, f"init{index:05d}.mp4")
        await vod.file(s, f"seg{index:05d}.m4s")
    assert starts == [first - 3], f"one encoder, from three back: {starts}"
    assert s.run.start == first - 3 and not s.run.keep, "every kept fragment was served"
    await vod.stop(s.id)


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
@pytest.mark.parametrize("apple", [False, True])
async def test_a_forward_players_resume_waits_two_back_only_apples_three(tmp_path, monkeypatch, apple: bool) -> None:
    """#1211 review: the TVs (tv-web's hls.js), Android and Roku ask native VOD without exact_start and only go
    forward (5, 6, 7). Three back would make each of their resumes wait one more fragment; they keep OTHER_BACK (2),
    as before 12-28. Only Apple's media engine (``transcode.apple_client``) goes START_BACK (3)."""
    src = await _film(tmp_path)
    info = await transcode.probe(src, "video/x-matroska") | {"copy_video": False}
    starts = _count_runs(monkeypatch)
    s = await vod.start(src, info, 31, 0, tmp_path / "hls", apple=apple)
    first = bisect.bisect_right(s.boundaries, s.start) - 1
    for index in (first, first + 1, first + 2):  # tv-web's order
        await vod.file(s, f"init{index:05d}.mp4")
        await vod.file(s, f"seg{index:05d}.m4s")
    assert starts == [first - (vod.START_BACK if apple else vod.OTHER_BACK)] == [first - (3 if apple else 2)]
    await vod.stop(s.id)


@pytest.mark.anyio
@pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")
async def test_only_a_first_start_at_a_resume_point_goes_back(tmp_path, monkeypatch) -> None:
    src = await _film(tmp_path)
    info = await transcode.probe(src, "video/x-matroska") | {"copy_video": False}
    starts = _count_runs(monkeypatch)
    s = await vod.start(src, info, 0, 0, tmp_path / "hls")  # from the beginning
    await vod.file(s, "seg00003.m4s")
    assert starts == [3], "no resume point: where it is asked, as before"
    await vod.stop(s.id)
    starts.clear()
    s = await vod.start(src, info, 31, 0, tmp_path / "hls")
    await vod.file(s, "seg00002.m4s")  # not the start's fragment (5) first: no guess
    assert starts == [2]
    await vod.file(s, "seg00009.m4s")  # a seek: where it is asked
    assert starts == [2, 9] and s.run.start == 9
    await vod.stop(s.id)


# ----- 4. copy_refused, for the administrator's "Copy again for Apple"

REFUSED = {"event": "copy_refused", "mode": "remux", "native": True, "engine": "native", "position": 264}


def test_the_administrators_playback_info_says_when_a_copy_was_refused(films) -> None:  # noqa: F811
    client, ids = films
    show = ids["Mr.Halfway"]
    create(client, "sister")
    sister = member(client, "sister")
    info = client.get(f"/api/media/{show}/playback-info?hevc=true", headers={"User-Agent": CHROME_MAC}).json()
    assert info["copy_refused"] is None, "not marked"
    assert client.post(f"/api/media/{show}/diagnostic", json=REFUSED,
                       headers={"User-Agent": IPHONE_APP}).status_code == 204  # the administrator's: everyone's
    for hevc, ua in itertools.product(("true", "false"), (CHROME_MAC, IPHONE_APP)):  # either variant, any browser
        info = client.get(f"/api/media/{show}/playback-info?hevc={hevc}", headers={"User-Agent": ua}).json()
        marks = info["copy_refused"]
        assert abs(marks.pop("at") - time.time()) < 60 and marks == {"everyone": True, "accounts": 1}, (hevc, ua)
        assert transcode.APPLE_REFUSED not in info
    theirs = sister.get(f"/api/media/{show}/playback-info?hevc=true", headers={"User-Agent": IPHONE_APP}).json()
    assert "copy_refused" not in theirs and transcode.APPLE_REFUSED not in theirs, "the administrator's only"
    assert theirs["apple_reencode"] == "refused", "the mark still works for them"
    assert client.delete(f"/api/media/{show}/copy-refused").status_code == 204
    info = client.get(f"/api/media/{show}/playback-info?hevc=true", headers={"User-Agent": CHROME_MAC}).json()
    assert info["copy_refused"] is None, "cleared: the control goes"


def test_one_members_own_mark_is_offered_as_hers_alone(films) -> None:  # noqa: F811
    client, ids = films
    show = ids["Mr.Halfway"]
    create(client, "sister")
    sister = member(client, "sister")
    assert sister.post(f"/api/media/{show}/diagnostic", json=REFUSED, headers={"User-Agent": IPHONE_APP}).status_code == 204
    marks = client.get(f"/api/media/{show}/playback-info?hevc=true", headers={"User-Agent": CHROME_MAC}).json()
    marks = marks["copy_refused"]
    assert marks is not None and marks["everyone"] is False and marks["accounts"] == 1, marks
    assert client.delete(f"/api/media/{show}/copy-refused").status_code == 204
    after = client.get(f"/api/media/{show}/playback-info?hevc=true", headers={"User-Agent": CHROME_MAC}).json()
    assert after["copy_refused"] is None
    assert "apple_reencode" not in sister.get(f"/api/media/{show}/playback-info?hevc=true",
                                              headers={"User-Agent": IPHONE_APP}).json(), "hers is cleared too"


def test_an_expired_mark_is_not_offered(films) -> None:  # noqa: F811
    client, ids = films
    show = ids["Mr.Halfway"]
    state = client.app.state.cs  # type: ignore[attr-defined]
    path, row = media._resolve(state, show)
    stamp, mime = (int(row["size"]), float(row["mtime"])), str(row["mime"])
    old = time.time() - 31 * 86400
    for key in transcode._stored_keys(path, stamp, mime):
        plan: dict[str, Any] = transcode._load_plan(state.db, key) or {}
        transcode._store_plan(state.db, key, plan | {transcode.APPLE_REFUSED: old,
                                                     transcode.APPLE_REFUSED_BY: {"sister": old}})
    transcode._probe_cache.clear()
    assert transcode.refused_marks(path, stamp, mime, state.db) is None
    info = client.get(f"/api/media/{show}/playback-info?hevc=true", headers={"User-Agent": CHROME_MAC}).json()
    assert info["copy_refused"] is None
