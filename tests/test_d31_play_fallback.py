"""Day 31 P0, Play never dead-ends (docs/PLAY-NOW.md "Day 31: a copy that can't play"), the server's part. In the
sandbox (2026-12-04, e9de8d04) a season pack's garbage episode, its 0-byte episode and its deleted special each ended
Play on a card within 0.3 s of the press, and an episode whose picture was noise on a card at 3.7 s; the web player
now fetches a fresh copy instead (app.js freshCopy).

The server's part:
1. a press (``playback-info?play=1``) on a finished copy that can't be read lists it in Library health as a spot at
   0:00, for the presser only until a second account or the administrator reports it (``report_played``), and says so in
   plain words (no "damaged or in an unsupported format");
2. availability marks a copy that can't start (``unplayable``: ``health.wont_start``), from Library health's own verdict
   or a spot near the start this account may see, so Play goes straight to Get & play.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from typing import Any

import pytest

from app import health, partial, transcode
from app.entertainment import Episode, Title
from app.routers import media
from app.watch import local_matches, target_for
from tests.test_accounts import create, member
from tests.test_transcode import _probe, mkv_client  # noqa: F401 - fixture

_REAL_FFPROBE = transcode._run_ffprobe  # mkv_client fakes it; the B1 tests run the real one over a faked subprocess
SHOW = Title(id="tt8100001", kind="series", title="Show",
             episodes=[Episode(season=1, episode=1, title="Pilot")])


@pytest.fixture
def unreadable(mkv_client, monkeypatch):  # noqa: F811
    """The library's ``Show.S01E01`` as a finished file ffprobe finds no picture in (random bytes), no download
    writing it."""
    client, mid = mkv_client
    transcode._probe_cache.clear()
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _probe("eac3", vcodec=None, audio=[("eac3", 4)]))

    async def none(_state: Any, _path: Any, torrents: Any = None) -> None:
        return None

    monkeypatch.setattr(partial, "find", none)
    yield client, mid
    transcode._probe_cache.clear()


def _spots(client: Any, mid: int) -> list[Any]:
    with client.app.state.cs.db.connect() as conn:
        return conn.execute("SELECT at_seconds, reporters, confirmed FROM media_damage WHERE media_id = ?",
                            (mid,)).fetchall()


def _marked(client: Any, username: str) -> list[bool]:
    found = local_matches(client.app.state.cs.db, SHOW, target_for(SHOW), username)
    assert found, "the library's Show.S01E01 is the show's copy"
    return [bool(m.get("unplayable")) for m in found]


def test_a_press_on_a_copy_that_cant_be_read_lists_it_for_the_presser(unreadable) -> None:
    authed, mid = unreadable
    create(authed, "rowan")
    create(authed, "sister")
    rowan = member(authed, "rowan")
    assert _marked(authed, "rowan") == [False]
    body = rowan.get(f"/api/media/{mid}/playback-info?play=1").json()
    assert body["mode"] == "unreadable" and body["still_downloading"] is False
    assert body["reason"] == "This copy can’t be played. It’s now listed in Library health, so it can be replaced."
    assert "damaged" not in body["reason"] and "corrupt" not in body["reason"] and "format" not in body["reason"]
    [spot] = _spots(authed, mid)
    assert (spot["at_seconds"], json.loads(spot["reporters"]), spot["confirmed"]) == (0, ["rowan"], 0)
    # Play's next answer for member B goes straight to Get & play; nobody else's Play hears of member B's press (as
    # Library health shows a member's unconfirmed spot: day-4 review, _PLAYED_VISIBLE).
    assert _marked(authed, "rowan") == [True]
    assert _marked(authed, "sister") == [False]
    shown = rowan.get(f"/api/media/{mid}/health").json()
    assert "A player couldn’t start this copy" in [i["message"] for i in shown["issues"]]


def test_a_look_lists_nothing(unreadable) -> None:
    """Guard: a warm-up or prefetch (no ``play``) is no press; nothing is recorded in anyone's name."""
    authed, mid = unreadable
    assert authed.get(f"/api/media/{mid}/playback-info").json()["reason"] == "This copy can’t be played."
    assert _spots(authed, mid) == []


def test_the_administrators_press_lists_it_for_everyone(unreadable) -> None:
    authed, mid = unreadable
    create(authed, "sister")
    authed.get(f"/api/media/{mid}/playback-info?play=1")
    assert _spots(authed, mid)[0]["confirmed"] == 1
    assert _marked(authed, "sister") == [True]


def _checked(client: Any, mid: int, result: dict[str, Any]) -> None:
    db = client.app.state.cs.db
    with db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (mid,)).fetchone()
    health.store(db, mid, row["rel_path"], row["size"], row["mtime"],
                 health._result(result["issues"], unreadable=result.get("unreadable", False)))


@pytest.mark.parametrize(("issues", "unreadable", "wont"), [
    ([health._issue("empty", "bad", "The file is empty (0 bytes)")], True, True),
    ([health._issue("unreadable", "bad", "The file cannot be opened")], True, True),
    ([health._issue("no_video", "bad", "There is no picture in this video file")], False, True),
    ([health._issue("truncated", "bad", "The file stops at 0:12 of 45:00", 12)], False, True),
    # Guards: a copy that plays for minutes first keeps Play (the player's own repair, then a fresh copy, at the spot)
    ([health._issue("truncated", "bad", "The file stops at 12:04 of 45:00", 724)], False, False),
    ([health._issue("decode_errors", "warning", "2 decoding errors", 3)], False, False),
    ([], False, False),
])
def test_library_healths_own_verdict_steers_play(mkv_client, issues, unreadable, wont) -> None:  # noqa: F811
    authed, mid = mkv_client
    _checked(authed, mid, {"issues": issues, "unreadable": unreadable})
    with authed.app.state.cs.db.connect() as conn:
        assert (mid in health.wont_start(conn, [mid], "anyone")) is wont
    assert _marked(authed, "anyone") == [wont]


def test_a_verdict_on_an_older_file_steers_nothing(mkv_client) -> None:  # noqa: F811
    """Guard: a replaced file (another size or mtime) is unchecked again, so a fresh copy in its place plays."""
    authed, mid = mkv_client
    _checked(authed, mid, {"issues": [health._issue("empty", "bad", "empty")], "unreadable": True})
    with authed.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE media SET mtime = mtime + 60 WHERE id = ?", (mid,))
    assert _marked(authed, "anyone") == [False]


def test_s2_a_late_spot_or_a_skipped_glitch_near_the_start_does_not_steer_play(mkv_client) -> None:  # noqa: F811
    """The merge desk's review (S2): only a "couldn't start" report (``start``: the press's own, or the player's
    "unplayable" at the start) within PLAYED_START_SECONDS steers Play; before, any spot in the first 30 s did."""
    authed, mid = mkv_client
    db = authed.app.state.cs.db
    health.report_played(db, mid, 1500, "rowan")
    health.report_played(db, mid, 12, "rowan")  # a glitch the player skipped at 0:12 (before: steered his Play)
    assert _marked(authed, "rowan") == [False]


def test_a_sound_drop_at_the_start_does_not_steer_play(mkv_client) -> None:  # noqa: F811
    authed, mid = mkv_client
    health.report_played(authed.app.state.cs.db, mid, 1, "rowan", sound=True, start=True)
    assert _marked(authed, "rowan") == [False]


def test_a_couldnt_start_report_steers_its_account_then_everyone_once_two_confirm(mkv_client) -> None:  # noqa: F811
    authed, mid = mkv_client
    db = authed.app.state.cs.db
    health.report_played(db, mid, 0, "sister", start=True)
    assert _marked(authed, "sister") == [True] and _marked(authed, "rowan") == [False]
    health.report_played(db, mid, 1, "rowan", start=True)
    assert _marked(authed, "anyone") == [True]


def test_s2_a_spot_already_in_production_never_steers_play_after_the_deploy(mkv_client) -> None:  # noqa: F811
    """The merge desk's review (S2): spots reported before the ``start`` column existed (production's, confirmed,
    within 30 s) must not flip their files to Get & play on deploy."""
    authed, mid = mkv_client
    db = authed.app.state.cs.db
    with db.connect() as conn:  # as production's rows look: no ``start`` (0), confirmed, 0:12 and 0:00
        m = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (mid,)).fetchone()
        for at in (0, 12):
            conn.execute("INSERT INTO media_damage(media_id, at_seconds, rel_path, size, mtime, reported_at, "
                         "reporters, confirmed) VALUES(?,?,?,?,?,?,?,1)",
                         (mid, at, m["rel_path"], m["size"], m["mtime"], time.time(), '["dad"]'))
    assert _marked(authed, "anyone") == [False] and _marked(authed, "dad") == [False]


def _press(authed: Any, mid: int) -> dict[str, Any]:
    return authed.get(f"/api/media/{mid}/playback-info?play=1").json()


@pytest.fixture
def finished(mkv_client, monkeypatch):  # noqa: F811
    client, mid = mkv_client
    transcode._probe_cache.clear()

    async def none(_state: Any, _path: Any, torrents: Any = None) -> None:
        return None

    monkeypatch.setattr(partial, "find", none)
    monkeypatch.setattr(transcode.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(transcode, "_run_ffprobe", _REAL_FFPROBE)
    yield client, mid
    transcode._probe_cache.clear()


@pytest.mark.parametrize("failure", [
    subprocess.TimeoutExpired(["ffprobe"], 20),  # a NAS spinning up, a share hanging past PROBE_TIMEOUT
    OSError(5, "Input/output error"),
    subprocess.CalledProcessError(1, ["ffprobe"], stderr=b"/media/x.mkv: Input/output error\n"),  # an EIO blip
])
def test_b1_a_probe_that_never_judged_the_data_marks_nothing_and_fetches_nothing(finished, monkeypatch,
                                                                                 failure) -> None:
    """The merge desk's review (B1): a probe timeout or an I/O error became "unreadable", so the press listed a healthy
    NAS copy in Library health and Play went to Get & play for 90 days (everyone's, for the administrator's press)."""
    authed, mid = finished

    def fails(*_a: Any, **_k: Any) -> Any:
        raise failure

    monkeypatch.setattr(transcode.subprocess, "run", fails)
    body = _press(authed, mid)
    assert body["mode"] == "unreadable" and body["still_downloading"] is None  # try again, no fresh copy
    assert _spots(authed, mid) == [] and _marked(authed, "anyone") == [False]


def test_b1_guard_ffprobe_rejecting_the_data_is_proof(finished, monkeypatch) -> None:
    authed, mid = finished

    def rejects(*_a: Any, **_k: Any) -> Any:
        raise subprocess.CalledProcessError(1, ["ffprobe"], stderr=b"/media/x.mkv: Invalid data found when processing "
                                                                  b"input\n")

    monkeypatch.setattr(transcode.subprocess, "run", rejects)
    body = _press(authed, mid)
    assert body["still_downloading"] is False and [s["at_seconds"] for s in _spots(authed, mid)] == [0]


def test_s1_a_library_drive_that_dropped_answers_503_not_a_missing_file(mkv_client, tmp_path) -> None:  # noqa: F811
    """The merge desk's review (S1): an unmounted drive leaves its mount point empty, so every file is "missing": a 404
    sent the web player to fetch a fresh copy of something still on the NAS. A missing file on a drive that answers
    is still a 404."""
    authed, mid = mkv_client
    root = authed.app.state.cs.settings.media_roots[0]
    away = tmp_path / "away"
    away.mkdir()
    media._resolved.clear()
    moved = list(root.iterdir())
    for p in moved:
        shutil.move(str(p), away / p.name)
    try:
        assert authed.get(f"/api/media/{mid}/playback-info?play=1").status_code == 503
    finally:
        for p in moved:
            shutil.move(str(away / p.name), root / p.name)
    media._resolved.clear()
    (root / "keep.txt").write_text("the drive answers")
    with authed.app.state.cs.db.connect() as conn:
        rel = conn.execute("SELECT rel_path FROM media WHERE id = ?", (mid,)).fetchone()[0]
    (root / rel).rename(root / (rel + ".gone"))
    try:
        assert authed.get(f"/api/media/{mid}/playback-info?play=1").status_code == 404
    finally:
        (root / (rel + ".gone")).rename(root / rel)


@pytest.mark.parametrize(("returncode", "stderr"), [
    (1, "/media/x.mkv: Input/output error\n"), (1, "/media/x.mkv: Host is down\n"), (-9, ""),  # killed
])
def test_sf1_library_healths_check_records_no_verdict_when_the_disk_failed_ffprobe(tmp_path, monkeypatch, returncode,
                                                                                   stderr) -> None:
    """The merge desk's re-review (SF1): the background check stored "unreadable" for any non-zero exit, and since this
    P0 that verdict sends every account's Play to Get & play."""
    film = tmp_path / "Film (2020).mkv"
    film.write_bytes(b"x" * 1000)
    monkeypatch.setattr(health, "_run", lambda args, timeout: subprocess.CompletedProcess(args, returncode, "", stderr))
    with pytest.raises(health.CheckFailed):
        health.check(film, "video")


def test_sf1_guard_ffprobe_rejecting_the_data_is_still_a_verdict(tmp_path, monkeypatch) -> None:
    film = tmp_path / "Film (2020).mkv"
    film.write_bytes(b"x" * 1000)
    monkeypatch.setattr(health, "_run", lambda args, timeout: subprocess.CompletedProcess(
        args, 1, "", "/media/x.mkv: Invalid data found when processing input\n"))
    assert health.check(film, "video")["status"] == "unreadable"


def test_sf2_a_session_start_whose_probe_never_judged_the_data_answers_503_not_422(finished, monkeypatch) -> None:
    """The merge desk's re-review (SF2): a 422 is the player's proof that a copy is bad (it marks it and fetches a
    fresh one); a probe timeout at the session start answered it too."""
    authed, mid = finished

    def times_out(*_a: Any, **_k: Any) -> Any:
        raise subprocess.TimeoutExpired(["ffprobe"], 20)

    monkeypatch.setattr(transcode.subprocess, "run", times_out)
    assert authed.get(f"/api/media/{mid}/hls").status_code == 503


def test_sf2_an_encoder_that_stopped_on_an_io_error_is_try_again_not_couldnt_be_converted() -> None:
    assert transcode._io_failure(b"[matroska] read error: Input/output error\n")
    assert transcode._io_failure(b"av_interleaved_write_frame(): Connection reset by peer\n")
    assert not transcode._io_failure(b"Invalid data found when processing input\n")



def test_156_a_dolby_vision_only_copy_says_why_so_the_player_offers_another(unreadable, monkeypatch) -> None:
    """#156 1b-ii: a finished profile 5 copy answers ``why: "wrong_colours"`` (from the probe, or from Library health's
    scan) so the player offers Switch copy or Get another copy instead of a dead end."""
    from tests.test_d45_dolby_vision_only import _raw

    authed, mid = unreadable
    transcode._probe_cache.clear()
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _raw())
    body = authed.get(f"/api/media/{mid}/playback-info?play=1").json()
    assert body["mode"] == "unreadable" and body["still_downloading"] is False
    assert body.get("why") == "wrong_colours", "before: no reason, so the player could only auto-fetch"
    # Library health's scan said so: answered before the probe (``scanned``), with the same why.
    verdict = {"issues": [{"code": "wrong_colours", "severity": "bad", "message": "x"}]}
    assert health.scan_why("bad", json.dumps(verdict)) == "wrong_colours"
    assert health.scan_why("unreadable", None) is None and health.scan_why("bad", "{") is None


def test_156_a_copy_that_cant_be_read_carries_no_why(unreadable) -> None:
    authed, mid = unreadable
    body = authed.get(f"/api/media/{mid}/playback-info?play=1").json()
    assert body["mode"] == "unreadable" and "why" not in body, "random bytes are not a colours verdict"
