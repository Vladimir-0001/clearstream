"""Day 4, review-fix team: the server side of the day-4 review (docs/SECURITY.md "Day 4: review fixes",
docs/IOS-PLAYBACK.md "Day 4: review fixes", docs/LIBRARY-HEALTH.md "Day 4: review fixes").

1. PT-13's member check (``media_access``) waited on qBittorrent for every per-id request: a hung one now costs at most
   ``QBIT_WAIT_SECONDS`` (then open, as when it is down), and a file found in no unfinished download is not asked
   about again while its indexed size and mtime stay the same.
2. A tolerant conversion tries the file's next soundtrack (``other``) before a silent track, and tells the player
   which it plays (the /hls answer's ``audio``, the playlist's X-Clearstream-Audio).
3. ``stopped_screen`` records are used once, within ``STOPPED_SCREEN_SECONDS``.
4. A spot one account's player reported is shown to that account and the administrator only, until a second account
   (or the administrator) reports it; the administrator can clear a file's spots.
5. The plan carries the probed frame rate (``video.fps``), for the player's frozen-picture watch.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import health, transcode
from tests.test_accounts import create, member
from tests.test_watch_member_view import family  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")

SITA = "Films/Sita Sings the Blues/Sita.Sings.the.Blues.mp4"


def _id(client: Any, rel_path: str = SITA) -> int:
    state = client.app.state.cs
    state.indexer.scan()
    with state.db.connect() as conn:
        return int(conn.execute("SELECT id FROM media WHERE rel_path = ?", (rel_path,)).fetchone()["id"])


# ----- 1. a hung qBittorrent


def test_a_hung_qbittorrent_does_not_hold_a_members_stream_of_a_finished_film(authed, family, monkeypatch) -> None:  # noqa: F811
    state = authed.app.state.cs
    sita = _id(authed)
    asked: list[float] = []

    async def hung(category: str | None = None) -> list[dict[str, Any]]:
        asked.append(time.monotonic())
        await asyncio.sleep(10)
        return []

    monkeypatch.setattr(state.qbit, "torrents", hung)
    began = time.monotonic()
    got = family.get(f"/api/media/{sita}/stream", headers={"range": "bytes=0-3"})
    took = time.monotonic() - began
    assert got.status_code == 206 and took < 3, f"{got.status_code} after {took:.1f} s (it waited the full 10 s)"
    assert len(asked) == 1


def test_a_file_in_no_download_is_not_asked_about_again(authed, family, fake_qbit, monkeypatch) -> None:  # noqa: F811
    from app.routers import media as media_router

    # CI Turbo Slice 1: this test checks the ``_known_finished`` cache invariant, not the 0.5 s stall timeout
    # (which the test above covers). Under parallel ARM load request #1 (login + torrents/info) could exceed
    # 0.5 s, fall open via ``_hidden_in_stall`` without caching, and trigger a second qbit ask on request #2.
    monkeypatch.setattr(media_router, "QBIT_WAIT_SECONDS", 5.0)
    state = authed.app.state.cs
    sita = _id(authed)
    calls = []
    torrents = state.qbit.torrents

    async def counted(category: str | None = None) -> list[dict[str, Any]]:
        calls.append(1)
        return await torrents(category)

    monkeypatch.setattr(state.qbit, "torrents", counted)
    for _ in range(5):
        assert family.get(f"/api/media/{sita}/stream", headers={"range": "bytes=0-3"}).status_code == 206
    assert len(calls) == 1, "one answer for a finished film, not one per range request"
    # A file indexed afresh (a new download writing it changes its size or mtime) is asked about again.
    with state.db.connect() as conn:
        conn.execute("UPDATE media SET mtime = mtime + 60 WHERE id = ?", (sita,))
    family.get(f"/api/media/{sita}/health")
    assert len(calls) == 2


# ----- 2. the next soundtrack, and the player told


def _plan(tracks: int) -> dict[str, Any]:
    streams: list[dict[str, Any]] = [{"codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p", "width": 640,
                                      "height": 360, "avg_frame_rate": "24000/1001"}]
    streams += [{"codec_type": "audio", "codec_name": "aac", "channels": 2, "profile": "LC"}] * tracks
    return transcode.plan({"format": {"format_name": "matroska,webm", "duration": "60"}, "streams": streams},
                          "video/x-matroska")


def test_a_file_with_a_second_soundtrack_tries_it_before_silence(tmp_path: Path) -> None:
    assert transcode.audio_stages(_plan(1)) == ("decode", "coerce", "silent")
    two = _plan(2)
    assert transcode.audio_stages(two) == ("decode", "coerce", "other", "silent")
    for index, other in ((0, "0:a:1?"), (1, "0:a:0?")):
        args = transcode.hls_args(tmp_path / "a.mkv", two, 30, index, tmp_path / "s", audio_stage="other")
        maps = [args[i + 1] for i, a in enumerate(args) if a == "-map"]
        assert maps == ["0:v:0?", other] and args[args.index("-af") + 1] == transcode.TOLERANT_AUDIO
    assert transcode.audio_note(SimpleNamespace(stage="silent")) == "silent"
    assert transcode.audio_note(SimpleNamespace(stage="other")) == "other"
    assert transcode.audio_note(SimpleNamespace(stage="decode")) is None and transcode.audio_note(None) is None


def test_the_playlist_says_when_the_conversion_plays_a_silent_track(authed, tmp_path: Path) -> None:
    for stage, header in (("silent", "silent"), ("other", "other"), ("decode", None)):
        directory = tmp_path / stage
        directory.mkdir()
        (directory / "index.m3u8").write_text("#EXTM3U\n#EXT-X-ENDLIST\n")
        process = SimpleNamespace(stage=stage, returncode=None)
        session = transcode.HlsSession(f"s{stage}", 1, directory, process, requested=0)  # type: ignore[arg-type]
        transcode._hls[session.id] = session
        got = authed.get(f"/api/media/hls/{session.id}/index.m3u8")
        assert got.status_code == 200 and got.headers.get("x-clearstream-audio") == header, stage
        transcode._hls.pop(session.id)


# ----- 3. stopped-screen records


def test_a_stopped_screen_record_is_used_once_and_expires(tmp_path: Path, monkeypatch) -> None:
    for name in ("a", "b"):
        session = transcode.HlsSession(name, 1, tmp_path, None, account="sbx", signin=f"phone-{name}")  # type: ignore[arg-type]
        transcode._hls[name] = session
        transcode.stopped(name, "account")
    assert transcode.stopped_screen("phone-a") is not None
    assert transcode.stopped_screen("phone-a") is None, "read by the start that stopped it, once"
    clock = time.monotonic() + transcode.STOPPED_SCREEN_SECONDS + 1
    monkeypatch.setattr(transcode.time, "monotonic", lambda: clock)
    assert transcode.stopped_screen("phone-b") is None, "a stale record names nothing (it said 'idle for 3 hours')"


# ----- 4. who sees a player-reported spot


def _report(client: Any, media_id: int, at: float) -> int:
    body = {"event": "damaged", "mode": "remux", "reason": "skipped", "trigger": "frozen", "damaged_at": at}
    return client.post(f"/api/media/{media_id}/diagnostic", json=body).status_code


def _spots(client: Any, media_id: int) -> list[str]:
    """The spots the title page names ("This copy may glitch around 10:00, 33:20 (…)"), as this account sees them."""
    issues = client.get(f"/api/media/{media_id}/health").json().get("issues", [])
    said = [i["message"] for i in issues if i["code"] == "played_damage"]
    return said[0].split(" around ")[1].split(" (")[0].split(", ") if said else []


def _listed(client: Any, media_id: int) -> bool:
    return any(item["id"] == media_id for item in client.get("/api/health").json()["items"])


def test_one_accounts_report_warns_only_that_account_until_a_second_confirms(authed, media_root) -> None:
    sita = _id(authed)
    create(authed, "sister")
    create(authed, "cousin")
    sister, cousin = member(authed, "sister"), member(authed, "cousin")
    assert _report(sister, sita, 600) == 204
    assert _spots(sister, sita) == ["10:00"] and _listed(sister, sita), "the reporter sees it"
    assert _spots(authed, sita) == ["10:00"] and _listed(authed, sita), "so does the administrator"
    assert _spots(cousin, sita) == [] and not _listed(cousin, sita), "nobody else, yet"
    assert _report(sister, sita, 610) == 204  # the same account again: still one account
    assert _spots(cousin, sita) == []
    assert _report(cousin, sita, 605) == 204  # a second account: shown to everyone
    create(authed, "aunt")
    aunt = member(authed, "aunt")
    assert _spots(aunt, sita) == ["10:00"] and _listed(aunt, sita)
    # The administrator's own report is shown to everyone at once.
    assert _report(authed, sita, 2000) == 204
    assert _spots(aunt, sita) == ["10:00", "33:20"]


def test_the_administrator_clears_a_files_spots(authed, media_root) -> None:
    sita = _id(authed)
    create(authed, "sister")
    sister = member(authed, "sister")
    assert _report(authed, sita, 300) == 204
    assert sister.delete(f"/api/media/{sita}/health/played").status_code == 403
    assert _spots(sister, sita) == ["5:00"]
    assert authed.delete(f"/api/media/{sita}/health/played").status_code == 204
    assert _spots(sister, sita) == [] and _spots(authed, sita) == [] and not _listed(authed, sita)


def test_a_report_without_a_username_is_seen_by_the_administrator_only(authed, media_root) -> None:
    sita = _id(authed)
    state = authed.app.state.cs
    assert health.report_played(state.db, sita, 90)
    assert health.stored(state.db, sita)["issues"][0]["at_seconds"] == 90
    assert "issues" not in health.stored(state.db, sita, "sister")


# ----- 5. the probed frame rate


def test_the_plan_carries_the_frame_rate() -> None:
    assert _plan(1)["video"]["fps"] == 23.976
    still = transcode.plan({"format": {"format_name": "mov,mp4", "duration": "60"}, "streams": [
        {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p", "avg_frame_rate": "0/0",
         "r_frame_rate": "1/5"}]}, "video/mp4")
    assert still["video"]["fps"] == 0.2
    assert transcode.plan({"format": {"duration": "1"}, "streams": [{"codec_type": "video", "codec_name": "h264"}]},
                          "video/mp4")["video"]["fps"] is None
