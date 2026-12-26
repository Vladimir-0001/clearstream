"""Day 3 review fixes, server side (docs/PLAY-NOW.md "Day 3: review fixes"; docs/SECURITY.md PT-3).

8. A greedy phone on native VOD looked idle while it played: its download-ahead fetches (X-Clearstream-Ahead) don't
   count as playing, so a third screen stopped it rather than a paused TV. The player's 10 s ``/stats`` call now says
   ``playing=1`` while the picture moves, which counts (for the account's own session only).
9. A third screen's start could stop one of the account's own sessions and then find the server full (503): the film
   stopped for nothing. A dry run (``transcode._room_check``) now refuses before anyone is stopped.
10. ``_replaced_note``: the stopped screen's name is capped, the note stays within what the player shows, and a
    database failure costs only the note, never the start.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import transcode, vod
from app.routers import media
from tests.helpers import Screen, on_app_loop
from tests.test_accounts import MEMBER_PASSWORD, create, member
from tests.test_transcode import MKV, _probe, mkv_client  # noqa: F401 - fixture

INFO = transcode.plan(_probe(MKV), "video/x-matroska") | {"copy_video": False}
pytestmark = pytest.mark.usefixtures("fresh_playback")
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile Safari/604.1"


@pytest.fixture
async def stopped(anyio_backend):
    yield
    await vod.stop_all()
    await transcode.stop_all_hls()


@pytest.fixture
def cpu(monkeypatch):
    """Production's numbers: two re-encodes on the server."""
    monkeypatch.setattr(transcode, "hls_args", lambda *_a, **_k: [sys.executable, "-c", "import time; time.sleep(30)"])
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)


async def _start(tmp_path: Path, account: str, screen: str, *, copy: bool = False) -> transcode.HlsSession:
    return await transcode.start_hls(tmp_path / "a.mkv", INFO | {"copy_video": copy}, 0, 0, tmp_path / "hls", 1,
                                     account=account, signin=screen)


# ----- 9: a start that can't get a slot stops nobody


@pytest.mark.anyio
async def test_a_third_screen_that_cant_convert_stops_none_of_its_account(tmp_path, cpu, stopped):
    phone = await _start(tmp_path, "rowan", "phone", copy=True)  # copied video: no re-encode slot
    tv = await _start(tmp_path, "rowan", "tv")  # re-encodes
    other = await _start(tmp_path, "marlo", "tv")  # the server's other re-encode slot, within marlo's share
    now = time.monotonic()
    for s in (phone, tv, other):
        s.last_fragment = s.last_access = now  # everyone watching; the phone started first
    with pytest.raises(transcode.TranscodeBusy, match="busy converting other films"):  # 503
        await _start(tmp_path, "rowan", "laptop")
    # Before: the phone (member B's first) was stopped for the laptop, which then got 503 anyway.
    assert set(transcode._hls) == {phone.id, tv.id, other.id}
    assert not transcode._stopped and not transcode._replaced
    # Where there is room it still replaces as before (a copied third screen: no re-encode slot needed).
    laptop = await _start(tmp_path, "rowan", "laptop", copy=True)
    assert phone.id not in transcode._hls and laptop.replaced == [("hls", "phone")]


def test_the_dry_run_raises_what_the_real_run_would_and_changes_nothing(monkeypatch) -> None:
    monkeypatch.setattr(transcode, "max_hls_encodes", lambda: 2)
    proc = type("P", (), {"returncode": None})()
    now = time.monotonic()
    made = []
    for sid, account, screen, encoding in (("p", "ellis", "phone", False), ("t", "ellis", "tv", True),
                                           ("o", "dad", "tv", True)):
        s = transcode.HlsSession(sid, 1, Path("/nonexistent"), proc, encoding=encoding, account=account, signin=screen)
        s.last_access = s.last_fragment = now
        transcode._hls[sid] = s
        made.append(s)
    try:
        with pytest.raises(transcode.TranscodeBusy):
            transcode._room_check("ellis", "laptop", encode=True)
        transcode._room_check("ellis", "laptop", encode=False)  # a copy fits (member M's phone would go)
        made[1].last_access = now - transcode.HLS_ACTIVE_SECONDS - 1  # member M's TV left idle: its slot frees
        transcode._room_check("ellis", "laptop", encode=True)
        assert set(transcode._hls) == {"p", "t", "o"} and not transcode._stopped and not transcode._replaced
    finally:
        for s in made:
            transcode._hls.pop(s.id, None)


# ----- 8: a greedy phone that plays isn't idle


def _signin(authed: TestClient, user_agent: str) -> TestClient:
    screen = Screen(authed.app, headers={"user-agent": user_agent}).__enter__()   # day 22: never shuts the app down
    resp = screen.post("/api/auth/login", json={"username": "rowan", "password": MEMBER_PASSWORD})
    assert resp.status_code == 200, resp.text
    screen.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return screen


def test_route_a_greedy_phone_playing_for_5_minutes_isnt_chosen_as_idle_over_a_paused_tv(mkv_client):  # noqa: F811
    authed, mid = mkv_client
    create(authed)
    create(authed, "marlo")
    phone, tv, laptop = _signin(authed, IPHONE), member(authed), member(authed)
    stranger = member(authed, "marlo")
    url = f"/api/media/{mid}/hls?native_vod=true&force=true"

    async def scenario(app):
        phone_start = (await app.get(url, as_=phone)).json()
        tv_start = (await app.get(url, as_=tv)).json()
        p, t = vod._sessions[phone_start["session"]], vod._sessions[tv_start["session"]]
        now = time.monotonic()
        # 5 minutes on: the greedy phone fetched only download-ahead since its start (X-Clearstream-Ahead, which is not
        # "playing"); the TV was paused 100 s ago, past native VOD's 90 s.
        p.last_fragment, t.last_fragment = now - 300, now - 100
        # Someone else's request naming the phone's session counts for nothing.
        # Day 10 (tests/test_d10_server.py): it answers 404 too, as for an id that never was.
        assert (await app.get(f"/api/media/hls/{p.id}/stats?playing=1", as_=stranger)).status_code == 404
        assert p.last_fragment == pytest.approx(now - 300, abs=1)
        # The phone's own player, playing: its 10 s check (app.js stoppedCheck) says so.
        assert (await app.get(f"/api/media/hls/{p.id}/stats?playing=1", as_=phone)).status_code == 200
        assert p.last_fragment > now - 1
        # The stats overlay's plain call (and a paused player's) changes nothing.
        t_before = t.last_fragment
        assert (await app.get(f"/api/media/hls/{t.id}/stats", as_=tv)).status_code == 200
        assert t.last_fragment == t_before
        third = (await app.get(url, as_=laptop)).json()
        assert "replaced" in third
        assert phone_start["session"] in vod._sessions, "the phone was playing: before, it was the one stopped"
        assert tv_start["session"] not in vod._sessions

    try:
        on_app_loop(authed, scenario)
    finally:
        vod._sessions.clear()
        vod._reaper = None
        for screen in (phone, tv, laptop, stranger):
            screen.__exit__(None, None, None)


def test_route_playing_counts_for_an_event_session_too(authed, tmp_path):
    directory = tmp_path / "event"
    directory.mkdir()
    proc = type("P", (), {"returncode": None, "encoder": "libx264"})()
    event = transcode.HlsSession("e1", 1, directory, proc, account=authed.app.state.cs.settings.admin_username,
                                 requested=0)
    event.last_fragment = 0.0
    transcode._hls[event.id] = event
    try:
        assert authed.get("/api/media/hls/e1/stats?playing=1").status_code == 200
        assert event.last_fragment > 0.0
        assert authed.get("/api/media/hls/nothing/stats?playing=1").status_code == 404  # unknown: as before
    finally:
        transcode._hls.pop(event.id, None)


# ----- 10: the note says what stopped, within bounds


class _State:
    def __init__(self, db) -> None:
        self.db = db


class _Conn:
    def __init__(self, row) -> None:
        self.row = row

    def __enter__(self):
        return self

    def __exit__(self, *_a) -> None:
        return None

    def execute(self, *_a):
        row = self.row
        if isinstance(row, Exception):
            raise row
        return type("Cursor", (), {"fetchone": staticmethod(lambda: row)})()


class _Db:
    def __init__(self, row) -> None:
        self.row = row

    def connect(self) -> _Conn:
        return _Conn(self.row)


@pytest.mark.anyio
async def test_the_replaced_note_caps_the_name_and_survives_the_database(anyio_backend) -> None:
    long = "Very Long Television Name " * 20  # a device's own name, as long as anyone made it
    note = (await media._replaced_note(_State(_Db({"client": long, "kind": "device"})), [("hls", "x")]))["replaced"]
    assert len(note) <= transcode.TEXT_MAX
    assert f"({long[:media.REPLACED_NAME_MAX - 1].rstrip()}…)" in note, note
    short = (await media._replaced_note(_State(_Db({"client": "TV", "kind": "device"})), [("hls", "x")]))["replaced"]
    assert short == "Started here. Playback on your other screen (TV) was stopped: one account can play on 2 screens at once."
    import sqlite3

    broken = _State(_Db(sqlite3.OperationalError("database is locked")))
    assert await media._replaced_note(broken, [("hls", "x")]) == {}
