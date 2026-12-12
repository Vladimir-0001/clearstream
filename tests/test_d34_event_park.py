"""Day 34 P0 (docs/STREAMING.md "Day 34 P0: a reopened app"): an event-HLS session whose page left with the film paused
is kept for its return.

Production, the owner's phone: a film still downloading (Get & play) plays as event HLS. The app switch froze the page
with the film paused; nothing asked the NAS for 75 s (HLS_IDLE_SECONDS), the reaper ended the session, and the return
found a 404: the player threw away its buffer, emptied the element (a black player) and said "Reconnecting…" while a
new encoder started. Native VOD was parked on such a leave (vod.park) and revived by the next request; event HLS was
left as it was ("the NAS can't revive one"). The player's POST …/park now keeps an event session HLS_PARKED_SECONDS.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import transcode
from tests.test_accounts import create, member
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")


def _idle_event_session(client: TestClient, mid: int, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", "import time; time.sleep(60)"])
    return client.get(f"/api/media/{mid}/hls").json()["session"]


def _reaped(sid: str, seconds: float = 6.0) -> bool:
    """Whether the reaper (its own loop on the client's thread) ended the session within ``seconds``."""
    deadline = time.monotonic() + seconds
    while sid in transcode._hls:
        if time.monotonic() > deadline:
            return False
        time.sleep(1)
    return True


def test_a_parked_event_session_outlives_the_idle_rule(mkv_client: tuple[TestClient, int],  # noqa: F811
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    sid = _idle_event_session(client, mid, monkeypatch)
    assert client.post(f"/api/media/hls/{sid}/park").status_code == 204
    transcode._hls[sid].last_access -= transcode.HLS_IDLE_SECONDS + 1  # 76 s of nothing, as a frozen page asks
    assert not _reaped(sid), "the reaper ended a session whose page said it had left with the film paused"
    stats = client.get(f"/api/media/hls/{sid}/stats")
    assert stats.status_code == 200, "its return finds the session (a 404 here emptied the player and reconnected)"


def test_a_session_nobody_parked_is_still_reaped_at_75_s(mkv_client: tuple[TestClient, int],  # noqa: F811
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    sid = _idle_event_session(client, mid, monkeypatch)  # a killed app says nothing: no park
    transcode._hls[sid].last_access -= transcode.HLS_IDLE_SECONDS + 1
    assert _reaped(sid, 15.0), "an orphan (an app killed without a word) must still go at 75 s"


def test_the_park_ends_after_its_hold(mkv_client: tuple[TestClient, int],  # noqa: F811
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    sid = _idle_event_session(client, mid, monkeypatch)
    assert client.post(f"/api/media/hls/{sid}/park").status_code == 204
    session = transcode._hls[sid]
    left = round(session.hold_until - time.monotonic())
    assert transcode.HLS_PARKED_SECONDS - 5 <= left <= transcode.HLS_PARKED_SECONDS
    session.hold_until = time.monotonic() - 1  # the hold ran out
    session.last_access -= transcode.HLS_IDLE_SECONDS + 1
    assert _reaped(sid, 15.0), "a parked session goes when its hold ends, not never"


def test_an_unknown_id_parks_nothing(mkv_client: tuple[TestClient, int],  # noqa: F811
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    sid = _idle_event_session(client, mid, monkeypatch)
    assert client.post("/api/media/hls/not-a-session/park").status_code == 404
    assert transcode._hls[sid].hold_until == 0.0, "an unknown id parks nothing"


def test_another_accounts_session_is_not_parked(mkv_client: tuple[TestClient, int],  # noqa: F811
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    admin, mid = mkv_client
    create(admin)
    rowan = member(admin)  # a second, signed-in account
    try:
        sid = _idle_event_session(admin, mid, monkeypatch)
        assert rowan.post(f"/api/media/hls/{sid}/park").status_code == 404, "a stranger's park is a 404"
        assert transcode._hls[sid].hold_until == 0.0, "and holds nothing"
        assert rowan.get(f"/api/media/hls/{sid}/stats").status_code == 404
        assert transcode._hls[sid].hold_until == 0.0
        assert admin.post(f"/api/media/hls/{sid}/park").status_code == 204
        assert transcode._hls[sid].hold_until > time.monotonic(), "the owner's park holds"
        assert rowan.get(f"/api/media/hls/{sid}/stats").status_code == 404
        assert transcode._hls[sid].hold_until > time.monotonic(), "a stranger's ask is not the owner's return"
        assert rowan.post(f"/api/media/hls/{sid}/back").status_code == 404, "a stranger's return is a 404"
        assert transcode._hls[sid].hold_until > time.monotonic(), "and does not end the owner's park"
    finally:
        rowan.__exit__(None, None, None)


def test_a_return_ends_the_park(mkv_client: tuple[TestClient, int],  # noqa: F811
                                monkeypatch: pytest.MonkeyPatch) -> None:
    """Parked, then back (the page says so), then killed: gone at 75 s, not after the 10 min hold."""
    client, mid = mkv_client
    sid = _idle_event_session(client, mid, monkeypatch)
    assert client.post(f"/api/media/hls/{sid}/park").status_code == 204
    assert transcode._hls[sid].hold_until > time.monotonic()
    assert client.post(f"/api/media/hls/{sid}/back").status_code == 204  # the return: the page is visible again
    session = transcode._hls[sid]
    assert session.hold_until == 0.0, "the page's word that it is back ends the hold"
    session.last_access -= transcode.HLS_IDLE_SECONDS + 1  # then the app is killed: nothing more is said
    assert _reaped(sid, 15.0), "a killed app's session must go at 75 s, not stay held for the park's 10 min"


def test_a_return_after_a_long_freeze_finds_the_session(mkv_client: tuple[TestClient, int],  # noqa: F811
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """The page was frozen far longer than 75 s (a locked phone), then says it is back: that word is also the session's
    last request, so the idle clock starts again and the reaper does not end it before the page's next ask."""
    client, mid = mkv_client
    sid = _idle_event_session(client, mid, monkeypatch)
    assert client.post(f"/api/media/hls/{sid}/park").status_code == 204
    transcode._hls[sid].last_access -= 300  # five minutes of nothing
    assert client.post(f"/api/media/hls/{sid}/back").status_code == 204
    assert not _reaped(sid), "the return's own word ended the session: 75 s of idle had passed under the hold"
    assert client.get(f"/api/media/hls/{sid}/stats").status_code == 200


def test_leftovers_from_the_page_do_not_end_the_park(mkv_client: tuple[TestClient, int],  # noqa: F811
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """Round 3 of #471: a hidden page still asks (hls.js reloading the event playlist, the 30 s keepalive, requests in
    flight when it closed). None of that is a return: the app killed after them is still held the full park."""
    client, mid = mkv_client
    sid = _idle_event_session(client, mid, monkeypatch)
    session = transcode._hls[sid]
    (session.directory / "seg00000.m4s").write_bytes(b"x")  # a fragment the closing page had asked for
    (session.directory / "index.m3u8").write_text("#EXTM3U\n")
    assert client.post(f"/api/media/hls/{sid}/park").status_code == 204
    held = session.hold_until
    assert client.get(f"/api/media/hls/{sid}/seg00000.m4s").status_code == 200  # in flight when the page closed
    client.get(f"/api/media/hls/{sid}/index.m3u8")  # hls.js's reload of the event playlist (any answer: it is a request)
    assert client.get(f"/api/media/hls/{sid}/stats").status_code == 200  # the 30 s keepalive's probe
    assert client.get(f"/api/media/hls/{sid}/stats?playing=1").status_code == 200
    assert session.hold_until == held, "no request is the page's return: only its own word is"
    session.last_access -= transcode.HLS_IDLE_SECONDS + 1  # the app is killed after those
    assert not _reaped(sid), "a park cancelled by leftovers was the original bug: the 404 on the return"


def test_a_second_park_does_not_extend_the_first(tmp_path: Path) -> None:
    session = transcode.HlsSession("p2", 1, tmp_path, None)  # type: ignore[arg-type]
    transcode._hls["p2"] = session
    try:
        assert transcode.park_hls("p2")
        first = session.hold_until
        session.hold_until -= 100  # 100 s of the hold gone
        held = session.hold_until
        assert transcode.park_hls("p2")
        assert session.hold_until == held, "a park that is already holding is not extended (the cap runs from the first)"
        session.touch()  # a request is not a return: the hold stands
        assert session.hold_until == held
        assert transcode.unpark_hls("p2") and session.hold_until == 0.0  # the page's word that it is back
        assert transcode.unpark_hls("nope") is False
        assert transcode.park_hls("p2") and session.hold_until >= first, "a new leave after a return holds afresh"
    finally:
        transcode._hls.pop("p2", None)


def test_park_hls_names_what_it_did(tmp_path: Path) -> None:
    assert transcode.park_hls("nothing") is False
    session = transcode.HlsSession("h", 1, tmp_path, None)  # type: ignore[arg-type]
    transcode._hls["h"] = session
    try:
        assert session.hold_until == 0.0
        assert transcode.park_hls("h") is True and session.hold_until > time.monotonic()
        session.last_access = time.monotonic() - 500
        assert session.ends_at() == session.hold_until, "the later of the two ends"
    finally:
        transcode._hls.pop("h", None)
