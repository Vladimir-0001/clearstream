"""#185 (docs/STREAMING.md "#185: a TV's leftover stream"): a TV app that crashed or lost power mid-film never ended its
stream, and the encode ran on, unwatched, to the 75 s idle limit. The TV now sends its own id on a start (the next Play
on that TV ends it, apps/tv-web/tests/client185.test.js), and a switch of profile on the TV ends what the people it
switched away from left running there, never what the same account plays on another TV."""

from __future__ import annotations

from collections.abc import Callable, Collection
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import transcode, vod
from app.config import Settings
from tests.test_d20_security import MEMBER, MEMBER_PASSWORD, lan
from tests.test_d20_whos import family_tv, link, people, switch
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture (the module's own imports need it)
from tests.test_ungraceful_reopen_backend import COPY_INFO, _fake_conversion, _fast_vod_index


@pytest.mark.anyio
@pytest.mark.usefixtures("fresh_playback")
async def test_end_screens_ends_only_the_named_sign_ins_and_keeps_parked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_conversion(monkeypatch)
    _fast_vod_index(monkeypatch)
    root = tmp_path / "hls"
    # The member on this TV (sign-in "tv-1") left an event-HLS film and a native one running.
    left_e = await transcode.start_hls(tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, 10, account="ellis", signin="tv-1")
    left_v = await vod.start(tmp_path / "b.mkv", COPY_INFO, 0.0, 0, root, owner="tv-1", media_id=11, account="ellis")
    # The same account on another TV ("tv-2"), and someone else with the same digest string can't be named.
    other_tv = await vod.start(tmp_path / "a.mkv", COPY_INFO, 0.0, 0, root, owner="tv-2", media_id=10, account="ellis")
    other_e = await transcode.start_hls(tmp_path / "c.mkv", COPY_INFO, 0.0, 0, root, 12, account="ellis", signin="tv-2")
    # A film this TV left with Home (parked): it runs nothing and stays for its own resume.
    parked = await vod.start(tmp_path / "d.mkv", COPY_INFO, 0.0, 0, root, owner="tv-1", media_id=13, account="dad")
    vod._parked[parked.id] = vod._sessions.pop(parked.id)

    assert await transcode.end_screens({("ellis", "tv-1"), ("dad", "tv-1")}) == 2
    assert set(transcode._hls) == {other_e.id}
    assert set(vod._sessions) == {other_tv.id}
    assert parked.id in vod._parked
    assert left_e.id not in transcode._hls and left_v.id not in vod._sessions
    assert await transcode.end_screens(set()) == 0
    assert set(vod._sessions) == {other_tv.id}


@pytest.fixture
def app(make_client: Callable[[Settings], TestClient], settings: Settings):
    client = make_client(settings.model_copy(update={
        "cookie_secure": True, "allow_http_lan_login": True, "direct_allow": ["192.168.1.0/24"]}))
    client.app.state.cs.auth.create_user(MEMBER, MEMBER_PASSWORD)
    return client.app


def _jar(tv: TestClient) -> list[str]:
    jar = tv.cookies.get("cs_tv", path="/api/auth/tv")
    assert jar
    return jar.split(".")


def test_a_profile_switch_ends_the_film_left_on_this_tv_not_on_another_tv(
    app, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended: list[set[tuple[str, str]]] = []

    async def record(left: Collection[tuple[str, str]]) -> int:
        ended.append(set(left))
        return 0

    monkeypatch.setattr(transcode, "end_screens", record)
    auth = app.state.cs.auth
    admin_phone, member_phone, tv = family_tv(app)  # the TV is on the member
    other_tv = lan(app, "192.168.1.29")
    link(member_phone, other_tv)  # the member's second TV: its own device sign-in
    people(other_tv)  # the TV lists after a link, which files the sign-in in its jar
    other_digest = auth.signin_digest(_jar(other_tv)[0])
    admin_tok, member_tok = _jar(tv)
    member_digest = auth.signin_digest(member_tok)
    assert member_digest != other_digest

    admin = next(p for p in people(tv) if p["name"] == "admin")
    assert switch(tv, admin["id"]).json()["username"] == "admin"
    assert ended == [{(MEMBER, member_digest)}]  # the member's film on THIS TV, never the other TV's
    assert all((MEMBER, other_digest) not in e for e in ended)

    member = next(p for p in people(tv) if p["name"] == MEMBER)
    assert switch(tv, member["id"]).json()["username"] == MEMBER
    assert ended[-1] == {("admin", auth.signin_digest(admin_tok))}
    assert all((MEMBER, other_digest) not in e for e in ended)
    assert admin_phone.get("/api/auth/session").json()["username"] == "admin"  # the phones are untouched


def test_a_profile_switch_really_stops_the_left_session(app, monkeypatch: pytest.MonkeyPatch) -> None:
    """The route to the real end_screens: a stand-in film of the member on this TV ends at the switch, one of the
    member on another TV runs on."""
    auth = app.state.cs.auth
    _, member_phone, tv = family_tv(app)
    other_tv = lan(app, "192.168.1.29")
    link(member_phone, other_tv)
    people(other_tv)
    stopped: list[str] = []

    async def fake_stop(session_id: str, *_a, **_k) -> None:
        stopped.append(session_id)
        transcode._hls.pop(session_id, None)

    class S:
        def __init__(self, sid: str, signin: str) -> None:
            self.id, self.account, self.signin = sid, MEMBER, signin

    monkeypatch.setattr(transcode, "stop_hls", fake_stop)
    here, there = auth.signin_digest(_jar(tv)[1]), auth.signin_digest(_jar(other_tv)[0])
    monkeypatch.setitem(transcode._hls, "here", S("here", here))
    monkeypatch.setitem(transcode._hls, "there", S("there", there))
    admin = next(p for p in people(tv) if p["name"] == "admin")
    assert switch(tv, admin["id"]).status_code == 200
    assert stopped == ["here"]
    assert "there" in transcode._hls
