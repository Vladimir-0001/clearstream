"""Bugfinder #257 (docs/CHANNELS.md): a TV channel's play never touches the person's place, and still counts as a
viewer. Every write a play can cause (PUT /api/playback/{id} -> user_playback, the held point, the save writer, the
ready-ahead/greedy progress, played-again; PUT .../tracks -> user_tracks) sits behind the mark's guard; a normal Play
clears the mark and saves as usual; a channel's start never stops another screen's stream."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import channels, health, saves, transcode
from app.routers import media, playback
from tests.conftest import login
from tests.test_accounts import create, member


@pytest.fixture(autouse=True)
def no_marks() -> Iterator[None]:
    channels.forget()
    yield
    channels.forget()


@pytest.fixture
def starts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """/hls without ffmpeg: each start answers a new session id."""
    made: list[str] = []

    async def start(media_id: int, *args: Any) -> dict[str, Any]:
        made.append(f"s{len(made)}-{media_id}")
        return {"session": made[-1], "playlist": f"/api/media/hls/{made[-1]}/index.m3u8", "timeline": "vod",
                "start": 0.0}

    monkeypatch.setattr(media, "_hls_start", start)
    return made


def _item(client: TestClient) -> int:
    client.app.state.cs.indexer.scan()
    return int(client.get("/api/media?kind=video").json()["items"][0]["id"])


def _rows(client: TestClient) -> tuple[list[Any], list[Any]]:
    with client.app.state.cs.db.connect() as conn:
        return ([tuple(r) for r in conn.execute("SELECT * FROM user_playback ORDER BY username, media_id")],
                [tuple(r) for r in conn.execute("SELECT * FROM user_tracks ORDER BY username, media_id")])


def _seen(client: TestClient, mid: int) -> tuple[Any, ...]:
    watching = client.get("/api/playback").json()
    for card in watching:  # "ago" is the clock's, not the place's
        (card.get("saved_from") or {}).pop("ago", None)
    return (client.get(f"/api/playback/{mid}").json()["position"], watching,
            client.get("/api/playback/next-up").json(), _rows(client))


TRACKS = {"audio": {"id": "a1", "language": "en"}}


def test_a_channel_play_writes_no_place_no_picks_and_nothing_derived(authed, fake_qbit, starts, monkeypatch) -> None:
    mid = _item(authed)
    assert authed.put(f"/api/playback/{mid}", json={"position": 600, "duration": 3600}).status_code == 204
    before = _seen(authed, mid)
    assert before[0] == 600
    writes: list[str] = []
    monkeypatch.setattr(playback, "_held_here", lambda *a, **k: writes.append("held"))
    monkeypatch.setattr(saves.Saves, "submit", lambda *a, **k: writes.append("submit"))
    monkeypatch.setattr(playback, "keep_tracks", lambda *a, **k: writes.append("tracks"))

    assert authed.get(f"/api/media/{mid}/playback-info", params={"channel": 1}).status_code == 200
    assert authed.get(f"/api/media/{mid}/hls", params={"channel": 1, "native_vod": 1}).json()["session"]
    for at in (0, 30, 1800, 3595):  # from the opening to past the credits (a finish)
        assert authed.put(f"/api/playback/{mid}", json={"position": at, "duration": 3600}).status_code == 204
    assert authed.put(f"/api/playback/{mid}/tracks", json=TRACKS).status_code == 204
    assert writes == []
    assert _seen(authed, mid) == before, "place, Continue watching, Next and the rows are as before the channel"


def test_a_channel_play_still_counts_as_a_viewer(authed, fake_qbit, starts, monkeypatch) -> None:
    mid = _item(authed)
    plays: list[int] = []
    monkeypatch.setattr(health, "notify_play", lambda: plays.append(1))
    sid = authed.get(f"/api/media/{mid}/hls", params={"channel": 1}).json()["session"]
    assert plays == [1] and channels.is_channel(sid)


def test_a_normal_play_after_a_channel_saves_as_if_it_never_happened(authed, fake_qbit, starts) -> None:
    mid = _item(authed)
    authed.get(f"/api/media/{mid}/hls", params={"channel": 1})
    assert authed.put(f"/api/playback/{mid}", json={"position": 900, "duration": 3600}).status_code == 204
    assert authed.get(f"/api/playback/{mid}").json()["position"] == 0
    # the press: playback-info?play=1, then its own /hls
    assert authed.get(f"/api/media/{mid}/playback-info", params={"play": 1}).status_code == 200
    assert authed.put(f"/api/playback/{mid}", json={"position": 120, "duration": 3600}).status_code == 204
    assert authed.get(f"/api/playback/{mid}").json()["position"] == 120
    assert authed.put(f"/api/playback/{mid}/tracks", json=TRACKS).status_code == 204
    assert _rows(authed)[1], "the picks are kept again"
    # a plain /hls start (a player that skips the press's look) clears it too
    authed.get(f"/api/media/{mid}/hls", params={"channel": 1})
    authed.get(f"/api/media/{mid}/hls")
    assert authed.put(f"/api/playback/{mid}", json={"position": 240, "duration": 3600}).status_code == 204
    assert authed.get(f"/api/playback/{mid}").json()["position"] == 240


def test_a_caller_that_never_sends_channel_plays_and_saves_as_before(authed, fake_qbit, starts) -> None:
    """An older TV app, the web or Android: playback-info and /hls without ``channel`` answer as with channel=0, set no
    mark, and its place, picks and Continue watching are written as they always were."""
    mid = _item(authed)
    plain = authed.get(f"/api/media/{mid}/playback-info", params={"play": 1})
    assert plain.status_code == 200
    assert plain.json() == authed.get(f"/api/media/{mid}/playback-info", params={"play": 1, "channel": 0}).json()
    authed.get(f"/api/media/{mid}/hls")
    assert authed.put(f"/api/playback/{mid}", json={"position": 300, "duration": 3600}).status_code == 204
    assert authed.put(f"/api/playback/{mid}/tracks", json=TRACKS).status_code == 204
    assert authed.get(f"/api/playback/{mid}").json()["position"] == 300
    assert _rows(authed)[1], "the picks are kept"
    assert [c["media"]["id"] for c in authed.get("/api/playback").json()] == [mid], "Continue watching shows it"


def test_the_mark_is_this_sign_ins_only_and_ends(authed, fake_qbit, starts) -> None:
    mid = _item(authed)
    authed.get(f"/api/media/{mid}/hls", params={"channel": 1})
    phone = TestClient(authed.app)
    login(phone)
    assert phone.put(f"/api/playback/{mid}", json={"position": 300, "duration": 3600}).status_code == 204
    assert phone.get(f"/api/playback/{mid}").json()["position"] == 300, "another screen saves as usual"
    assert authed.put(f"/api/playback/{mid}", json={"position": 900, "duration": 3600}).status_code == 204
    assert authed.get(f"/api/playback/{mid}").json()["position"] == 300, "the TV's own is not written"
    for key in channels._marks:  # an evening later
        channels._marks[key] = 0.0
    assert authed.put(f"/api/playback/{mid}", json={"position": 1500, "duration": 3600}).status_code == 204
    assert authed.get(f"/api/playback/{mid}").json()["position"] == 1500, "a mark ends; the player sends none anyway"


def test_one_accounts_channel_leaves_another_accounts_saves_alone(authed, fake_qbit, starts) -> None:
    """The marks are kept per account: A's channel costs B nothing, and B's plays leave A's mark as it was."""
    mid = _item(authed)
    create(authed, "kid")
    kid = member(authed, "kid")
    authed.get(f"/api/media/{mid}/hls", params={"channel": 1})
    assert kid.put(f"/api/playback/{mid}", json={"position": 300, "duration": 3600}).status_code == 204
    assert kid.get(f"/api/playback/{mid}").json()["position"] == 300, "B saves as if A never asked"
    kid.get(f"/api/media/{mid}/playback-info", params={"play": 1})
    assert authed.put(f"/api/playback/{mid}", json={"position": 900, "duration": 3600}).status_code == 204
    assert authed.get(f"/api/playback/{mid}").json()["position"] == 0, "B's Play didn't clear A's mark"


def test_a_channel_start_never_stops_another_screen() -> None:
    held = [("phone-s", "phone", 0.0, 0.0), ("laptop-s", "laptop", 0.0, 0.0)]
    with channels.starting_channel(), pytest.raises(transcode.AccountLimit):
        transcode.account_room("hls", "ellis", "tv", held, 2)
    own = [*held, ("tv-s", "tv", 1.0, 1.0)]
    with channels.starting_channel():
        assert transcode.account_room("hls", "ellis", "tv", own, 2) == "tv-s", "its own earlier stream may go"


def test_another_screens_start_stops_a_channel_before_any_film() -> None:
    channels.started("tv-s")
    held = [("laptop-s", "laptop", 0.0, 0.0), ("tv-s", "tv", 10.0 ** 9, 10.0 ** 9)]
    assert transcode.account_room("hls", "ellis", "phone", held, 2) == "tv-s"
    assert transcode.choose_victim(held[:1], transcode.PLAYING_SECONDS) == "laptop-s"


def test_a_refused_channel_start_leaves_no_mark(authed, fake_qbit, monkeypatch) -> None:
    """#257 round 1 (N4): a channel's /hls or playback-info that fails (409, 503 ...) played nothing, so it leaves no
    6-hour mark: the next normal save of that file is written. A mark an earlier channel play set stays."""
    mid = _item(authed)

    async def refused(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise HTTPException(409, "busy")

    monkeypatch.setattr(media, "_hls_start", refused)
    assert authed.get(f"/api/media/{mid}/hls", params={"channel": 1}).status_code == 409
    assert not channels._marks, "/hls refused: no mark"
    monkeypatch.setattr(media, "_playback_info", refused)
    assert authed.get(f"/api/media/{mid}/playback-info", params={"channel": 1}).status_code == 409
    assert not channels._marks, "playback-info refused: no mark"
    assert authed.put(f"/api/playback/{mid}", json={"position": 300, "duration": 3600}).status_code == 204
    assert authed.get(f"/api/playback/{mid}").json()["position"] == 300

    monkeypatch.setattr(media, "_hls_start", lambda *a: _session(mid))
    assert authed.get(f"/api/media/{mid}/hls", params={"channel": 1}).status_code == 200  # a channel plays it
    monkeypatch.setattr(media, "_hls_start", refused)
    assert authed.get(f"/api/media/{mid}/hls", params={"channel": 1}).status_code == 409  # a re-tune refused
    assert authed.put(f"/api/playback/{mid}", json={"position": 900, "duration": 3600}).status_code == 204
    assert authed.get(f"/api/playback/{mid}").json()["position"] == 300, "the earlier channel play's mark stays"


def test_a_channel_look_then_a_refused_start_leaves_no_mark(authed, fake_qbit, monkeypatch) -> None:
    """#257 follow-up (desk note 1): ``playback-info?channel=1`` answers (it marks the file), then ``/hls?channel=1``
    is refused. No channel stream of the file ever started, so the mark goes: the next normal save is written, not
    held off for 6 hours."""
    mid = _item(authed)
    assert authed.get(f"/api/media/{mid}/playback-info", params={"channel": 1}).status_code == 200
    assert channels._marks, "the look marks the file"

    async def refused(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise HTTPException(409, "busy")

    monkeypatch.setattr(media, "_hls_start", refused)
    assert authed.get(f"/api/media/{mid}/hls", params={"channel": 1}).status_code == 409
    assert not channels._marks, "a look and a refused start: no mark"
    assert authed.put(f"/api/playback/{mid}", json={"position": 300, "duration": 3600}).status_code == 204
    assert authed.get(f"/api/playback/{mid}").json()["position"] == 300


def test_a_channel_start_that_started_nothing_leaves_no_mark(authed, fake_qbit, monkeypatch) -> None:
    """#257 follow-up (desk note 2): an ``only_low`` refusal answers 200 with no stream session. It played nothing,
    so it takes its mark back, after a channel look too."""
    mid = _item(authed)

    async def nothing(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"only_low": True}

    monkeypatch.setattr(media, "_hls_start", nothing)
    assert authed.get(f"/api/media/{mid}/hls", params={"channel": 1, "only_low": 1}).status_code == 200
    assert not channels._marks, "no session: no mark"
    assert authed.get(f"/api/media/{mid}/playback-info", params={"channel": 1}).status_code == 200
    assert authed.get(f"/api/media/{mid}/hls", params={"channel": 1, "only_low": 1}).status_code == 200
    assert not channels._marks, "a look, then no session: no mark"
    assert authed.put(f"/api/playback/{mid}", json={"position": 300, "duration": 3600}).status_code == 204
    assert authed.get(f"/api/playback/{mid}").json()["position"] == 300


def test_a_channel_ask_for_a_file_that_is_not_there_is_a_4xx_and_marks_nothing(authed, fake_qbit) -> None:
    """#257 round 1 (N6): an unknown id with ``channel=1`` answers 404 (a person-facing 4xx) and sets no mark."""
    _item(authed)
    for path in ("/api/media/999999/playback-info", "/api/media/999999/hls"):
        got = authed.get(path, params={"channel": 1})
        assert got.status_code == 404, path
    assert not channels._marks


async def _session(mid: int) -> dict[str, Any]:
    return {"session": f"s-{mid}", "playlist": f"/api/media/hls/s-{mid}/index.m3u8", "timeline": "vod", "start": 0.0}
