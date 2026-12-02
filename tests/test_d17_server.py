"""Day 17, server team (docs/EPISODES.md "Day 17: the Library's resume names the next episode"; docs/STREAMING.md
"Day 17: server").

1. ``GET /api/library``'s ``resume`` for a show (``library.resume_target``) was None after the episode watched last was
   watched to the end, while Continue watching (day 16) listed the next one. It now names the same file, from the same
   lookup (``playback.next_episode_points``), with ``up_next``.
3. A film ``auto`` converts at or under 854x480: ``low`` never scales up, so it was the same picture under the same cap
   (the kit's 360p HEVC film: 1.13 against 1.2 Mbit/s) and still offered. Now ``LOW_NOT_LOWER`` when ``rates.low`` is
   LOW_SAME (the player's 0.8) of ``rates.auto`` or more, in playback-info and on /hls.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import transcode
from app.routers import library, playback
from tests.test_d8_server import fake_hls, nvenc  # noqa: F401 - shared fixtures
from tests.test_d14_server import named_afresh  # noqa: F401 - shared fixture
from tests.test_d16_streaming import KIT_FILM, _raw
from tests.test_d16_upnext import EPISODE, SHOW, _cards, _kestrelyn, _show, _watch
from tests.test_episodes_library import CH_FILES, net  # noqa: F401 - fixture
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")


def _group(client: TestClient, q: str = SHOW, status: str = "all") -> dict[str, Any] | None:
    r = client.get("/api/library", params={"q": q, "status": status})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len(items) <= 1, items
    return items[0] if items else None


def _resume(client: TestClient, q: str = SHOW) -> tuple[int, float, str | None] | None:
    group = _group(client, q)
    assert group is not None
    resume = group["resume"]
    return resume and (resume["media"]["id"], resume["position"], (resume.get("up_next") or {}).get("words"))


# ----- 1. the Library's resume names the next episode


def test_the_owner_s_s2_e3_finished_the_library_resumes_at_s2_e4(authed: TestClient, media_root,
                                                                 named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E02"], EPISODE, 60)
    _watch(authed, ids["S02E03"], EPISODE - 0.5, 5)  # the player's last save at the credits' end, then the tab left
    group = _group(authed)
    resume = group["resume"]
    print("day 17: the Library's resume after S2 E3 ended:", resume and (resume["media"]["rel_path"], resume["position"],
                                                                         resume.get("up_next")))
    assert resume is not None, "before day 17: None (Home said S2 E4, the Library nothing)"
    assert (resume["media"]["id"], resume["position"], resume["season"], resume["episodes"]) == (
        ids["S02E04"], 0, 2, [4])
    assert resume["up_next"]["words"] == "Next: S2 E4" and resume["up_next"]["state"] == "ready"
    assert resume["duration"] == EPISODE, "never 0: the shelf's bar and \"min left\" divide by it"
    # The same card Home's Continue watching lists, so the two rows agree.
    card = _cards(authed)[0]
    assert (card["media"]["id"], card["position"], card["up_next"]) == (resume["media"]["id"], resume["position"],
                                                                        resume["up_next"])
    # The Library's "watching" filter lists the show (it filters on ``resume``).
    assert _group(authed, status="watching") is not None


def test_the_family_path_next_episode_then_the_hand_off(authed: TestClient, media_root,
                                                        named_afresh) -> None:  # noqa: F811
    """Search -> play -> move screens: S2 E3 finished on the phone, the laptop's Library offers S2 E4 at 0:00, S2 E4 is
    played there to 5:00, and the phone's Library and Home both resume it at 5:00 (no ``up_next``: its own point)."""
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E03"], EPISODE, 10)
    assert _resume(authed) == (ids["S02E04"], 0, "Next: S2 E4")
    _watch(authed, ids["S02E04"], 300, 1)
    assert _resume(authed) == (ids["S02E04"], 300, None)
    assert [(c["media"]["id"], c["position"], c.get("up_next")) for c in _cards(authed)] == [(ids["S02E04"], 300, None)]


def test_an_older_point_of_the_next_episode_is_kept_in_the_library(authed: TestClient, media_root,
                                                                   named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E04"], 600, 60)
    _watch(authed, ids["S02E03"], EPISODE, 10)
    assert _resume(authed) == (ids["S02E04"], 600, "Next: S2 E4")


def test_hide_and_the_last_episode_leave_no_resume(authed: TestClient, media_root, named_afresh) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E03"], EPISODE, 10)
    assert authed.delete(f"/api/playback/{ids['S02E04']}").status_code == 204  # Hide on the next card
    assert _resume(authed) is None and _group(authed, status="watching") is None
    assert authed.post(f"/api/playback/{ids['S02E04']}/restore").status_code == 204  # Undo
    assert _resume(authed) == (ids["S02E04"], 0, "Next: S2 E4")
    _watch(authed, ids["S02E04"], EPISODE, 1)  # the season's last on the NAS: nothing is next
    assert _resume(authed) is None


def test_a_missing_next_episode_names_no_file(net, named_afresh) -> None:  # noqa: F811
    """Kestrelyn E03 finished, E04 not on the NAS: no file to resume (Continue watching's next-up entry says it)."""
    client, ids = _kestrelyn(net)
    _watch(client, ids[CH_FILES[2]], EPISODE, 5)
    assert _resume(client, "Kestrelyn") is None


def test_a_failing_or_slow_lookup_leaves_the_library_as_before(authed: TestClient, media_root, named_afresh,  # noqa: F811
                                                               monkeypatch) -> None:
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E03"], EPISODE, 10)
    calls = []

    async def boom(state: Any, username: str) -> dict[int, dict[str, Any]]:
        calls.append(username)
        raise RuntimeError("database is locked")

    monkeypatch.setattr(playback, "next_episode_points", boom)
    assert _resume(authed) is None
    assert len(calls) == 1, "asked once per read"

    async def slow(state: Any, username: str) -> dict[int, dict[str, Any]]:
        await asyncio.sleep(5)
        return {}

    monkeypatch.setattr(playback, "next_episode_points", slow)
    monkeypatch.setattr(library, "LIBRARY_NEXT_WAIT_SECONDS", 0.05)
    started = time.monotonic()
    assert _resume(authed) is None
    assert time.monotonic() - started < 3, "the Library waits LIBRARY_NEXT_WAIT_SECONDS, not the lookup"


def test_no_lookup_without_a_recent_finish(authed: TestClient, media_root, named_afresh, monkeypatch) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E03"], 600, 10)  # in progress: its own resume, nothing to look up
    calls = []
    real = playback.next_episode_points

    async def counted(state: Any, username: str) -> dict[int, dict[str, Any]]:
        calls.append(username)
        return await real(state, username)

    monkeypatch.setattr(playback, "next_episode_points", counted)
    assert _resume(authed) == (ids["S02E03"], 600, None)
    assert calls == []


# ----- 3. a converted film at or under 480p: Lower is not lower


RIP_1080 = transcode.plan(_raw(video_rate="1500000", height=1080), "video/x-matroska")  # a common x265 rip


def test_the_kit_s_360p_converted_film_has_no_lower_quality() -> None:
    most = transcode.rates(KIT_FILM)
    assert not KIT_FILM["copy_video"] and most["low"] >= transcode.LOW_SAME * most["auto"]
    assert transcode.low_not_lower(KIT_FILM, None), "before day 17: False (copies only)"
    assert transcode.low_refused(KIT_FILM) == transcode.LOW_NOT_LOWER, "before day 17: None (always offered)"


def test_a_converted_film_whose_low_is_clearly_smaller_keeps_it() -> None:
    most = transcode.rates(RIP_1080)
    assert most["low"] < transcode.LOW_SAME * most["auto"]
    assert not transcode.low_not_lower(RIP_1080, None) and transcode.low_refused(RIP_1080) is None
    unknown = transcode.plan(_raw(file_rate=None), "video/x-matroska")  # no source rate: no ``rates.auto``
    assert transcode.rates(unknown)["auto"] is None and transcode.low_refused(unknown) is None, "as before"


@pytest.mark.parametrize("rate", [150_000, 400_000, 685_085, 900_000, 1_200_000, 2_000_000, 5_000_000])
@pytest.mark.parametrize("height", [360, 1080])
def test_the_server_s_not_lower_is_the_player_s_skipped_step_down(rate: int, height: int) -> None:
    """app.js: ``lowSame = rates.auto > 0 && rates.low >= LOW_SAME * rates.auto`` skips Auto's step down; the server's
    ``not_lower`` is the same test on the same numbers, so neither claims a Lower the other won't use."""
    info = transcode.plan(_raw(video_rate=str(rate), height=height), "video/x-matroska")
    most = transcode.rates(info)
    player_skips = bool(most["auto"]) and most["low"] >= 0.8 * most["auto"]
    assert transcode.low_not_lower(info, None) is player_skips


def test_playback_info_and_hls_say_not_lower_for_the_kit_film(mkv_client, fake_hls, nvenc,  # noqa: F811
                                                              monkeypatch) -> None:
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _raw())
    transcode._probe_cache.clear()
    info = client.get(f"/api/media/{mid}/playback-info").json()
    assert info["mode"] == "transcode" and info["rates"] == transcode.rates(KIT_FILM), "rates unchanged"
    assert (info.get("low_code"), info.get("low_reason")) == ("not_lower", transcode.LOW_NOT_LOWER), info
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "auto" and body["quality_code"] == "not_lower", "before: a low session"
    assert [transcode.quality(i) for i in fake_hls] == ["auto"] and fake_hls[0]["copy_video"] is False
    # The film's own Auto plays as before.
    plain = client.get(f"/api/media/{mid}/hls").json()
    assert plain["quality"] == "auto" and "quality_code" not in plain


def test_a_1080p_converted_film_still_steps_down(mkv_client, fake_hls, nvenc, monkeypatch) -> None:  # noqa: F811
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _raw(video_rate="1500000", height=1080))
    transcode._probe_cache.clear()
    assert "low_code" not in client.get(f"/api/media/{mid}/playback-info").json()
    body = client.get(f"/api/media/{mid}/hls", params={"quality": "low"}).json()
    assert body["quality"] == "low" and "quality_code" not in body
