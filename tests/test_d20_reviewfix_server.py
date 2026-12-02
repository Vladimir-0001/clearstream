"""Day 20 review fixes, server and security (docs/STREAMING.md and docs/SECURITY.md "Day 20: review fixes").

1. PT-68's cap (``torrents.GUARD_CAP``) was 10: a member checking a 13-episode season in Get missing episodes (one
   ``/from-result`` magnet per row within seconds, each waiting for its details at once) got 429 from row 11. Now 30.
2. Each subtitle ask on a downloading film made a gate token (``partial.Gate.url``); the gate keeps TOKENS_MAX and drops
   the oldest, which became the playing picture's own. Now one non-playing token per file.
3. ``media._hls_access``'s trust was keyed by the token alone: a LAN-only session (PT-65) that opened /hls on the LAN
   port was taken through HTTPS for HLS_AUTH_TTL. Now the door is part of the key.
4. The TV's jar was named "cs_tv" whatever ``cookie_name`` said, and the link it dropped past TV_PEOPLE_MAX stayed
   signed in, out of the TV's list.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import partial
from app.config import Settings
from app.partial import HAVE, Gate, PartialFile, Pieces
from app.routers import media, torrents
from tests.test_d18_security import _from_result, _magnet, _until, pack  # noqa: F401 - fixture
from tests.test_d20_security import MEMBER, MEMBER_PASSWORD, as_host_cookie, cookie, https, lan, phone_signed_in
from tests.test_d20_whos import link, people
from tests.test_watch_member_view import _put


def _digest(n: int) -> str:
    return f"{n + 7000:040x}"  # never the fixture's, nor tests/test_d20_pt68.py's


def _words(n: int) -> str:
    return f"You have {n} downloads still looking for their details. Try again once one has started."


# ----- 1. a season of magnets from Get missing episodes passes the cap


def test_review_a_members_13_episode_season_from_get_missing_episodes_is_all_added(pack, fake_qbit,  # noqa: F811
                                                                                    monkeypatch) -> None:
    """The sheet's adds: one /from-result magnet per row, in a row, none with its details yet. Before: rows 11-13 got
    429 (cap 10). The cap still holds past 30, with its words and Retry-After."""
    rowan, admin = pack["member"], pack["admin"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.05)
    episodes = [f"magnet:?xt=urn:btih:{_digest(i)}&dn=Family.Show.S01E{i + 1:02d}" for i in range(13)]
    body = {"id": "catalog_fam", "name": "Family list", "magnets": episodes}
    assert admin.put("/api/catalogs", json=body).status_code == 204
    for i, magnet in enumerate(episodes):
        r = _from_result(rowan, magnet)
        assert r.status_code == 201, (i + 1, r.text)
        _put(fake_qbit, _digest(i), f"Family.Show.S01E{i + 1:02d}", state="metaDL")
    for i in range(13, torrents.GUARD_CAP):
        assert _magnet(rowan, _digest(i), f"Pasted.{i}").status_code == 201
        _put(fake_qbit, _digest(i), f"Pasted.{i}", state="metaDL")
    r = _magnet(rowan, _digest(99), "One.More")
    assert (r.status_code, r.json()["detail"]) == (429, _words(30)), "still bounded: 30, not the flood's 394"
    assert r.headers["retry-after"] == "60"


# ----- 2. subtitle asks can't evict the playing picture's gate token


class _AllThere:
    async def piece_states(self, _hash: str) -> list[int]:
        return [HAVE] * 8


def test_review_subtitle_asks_on_a_downloading_film_keep_the_playing_token(tmp_path: Path, monkeypatch) -> None:
    """The playing ffmpeg's URL, then 200 subtitle asks (one every ~5 s for 16 min): before, the 65th dropped the
    playing token and a seek or restart with that URL got 404. Each ask now gets the same non-playing URL."""
    path = tmp_path / "Film.mkv"
    path.write_bytes(b"\x1aE" * 2048)
    pf = PartialFile("e" * 40, 0, path, path.stat().st_size, 0, 1024)

    async def scenario() -> None:
        gate = Gate(Pieces(_AllThere()))
        state = type("State", (), {"_partial_gate": gate})()

        async def found(_state, _path, _torrents=None):  # partial.find's full signature (test_sandbox_d8 contract)
            return pf

        monkeypatch.setattr(partial, "find", found)
        row = {"root_index": 0, "kind": "video"}
        playing = await gate.url(pf)
        asked = {await media._subtitle_source(state, path, row) for _ in range(200)}
        assert len(asked) == 1, f"one non-playing token for the file, not one per ask: {len(asked)}"
        warm = await gate.url(pf, playing=False)  # the warm-up probe's read shares it
        assert {warm} == asked and warm != playing
        assert len(gate._files) == 2
        async with httpx.AsyncClient() as client:
            assert (await client.head(playing)).status_code == 200, "the playing picture's URL still opens"
            assert (await client.head(warm)).status_code == 200
        # The playing token's own rule is unchanged: every playback start gets a fresh one.
        assert await gate.url(pf) != playing
        await gate.close()

    asyncio.run(scenario())


# ----- 3 and 4: the LAN port (production's LAN settings, as tests/test_d20_security.py)


@pytest.fixture
def lan_app(make_client: Callable[[Settings], TestClient], settings: Settings):
    client = make_client(settings.model_copy(update={
        "cookie_secure": True, "allow_http_lan_login": True, "direct_allow": ["192.168.1.0/24"]}))
    client.app.state.cs.auth.create_user(MEMBER, MEMBER_PASSWORD)
    return client.app


def test_review_hls_trust_from_the_lan_port_is_not_taken_through_https(lan_app, monkeypatch) -> None:
    """A member signed in on the LAN port (PT-65: that session works only there) asks an /hls file there; its token,
    read off the LAN and sent to the HTTPS address within HLS_AUTH_TTL, was taken (the trust keyed by token alone)."""
    monkeypatch.setattr(media, "_hls_authorized", {})
    tv = lan(lan_app)
    signed = tv.post("/api/auth/login", json={"username": MEMBER, "password": MEMBER_PASSWORD})
    assert signed.status_code == 200
    token = cookie(signed, "cs_session")
    path = "/api/media/hls/" + "f" * 32 + "/index.m3u8"
    assert tv.get(path).status_code == 404, "signed in on the LAN: past the sign-in check (no such session)"
    assert len(media._hls_authorized) == 1
    stolen = as_host_cookie(lan_app, token)
    assert stolen.get(path).status_code == 401, "was 404: the LAN door's trust let the token in through HTTPS"
    assert tv.get(path).status_code == 404, "the LAN port itself goes on as before"


def test_review_the_tv_jar_is_named_from_the_cookie_name(make_client: Callable[[Settings], TestClient],
                                                         settings: Settings) -> None:
    """A sandbox with its own cookie name on this host (cookies ignore ports) neither reads nor deletes
    production's jar; with the default name it is cs_tv, as before."""
    client = make_client(settings.model_copy(update={
        "cookie_secure": True, "allow_http_lan_login": True, "direct_allow": ["192.168.1.0/24"],
        "cookie_name": "cs_sbx_session"}))
    app = client.app
    tv = lan(app)
    link(phone_signed_in(app), tv)
    resp = tv.get("/api/auth/tv/people")
    jars = [v for v in resp.headers.get_list("set-cookie") if "_tv=" in v]
    assert len(jars) == 1 and jars[0].startswith("cs_sbx_tv="), jars
    assert "Path=/api/auth/tv" in jars[0]
    # Production's jar, sent along by the browser, is not this app's: neither read nor cleared.
    other = lan(app)
    other.headers["Cookie"] = f"cs_tv={tv.cookies.get('cs_sbx_tv', path='/api/auth/tv')}"
    resp = other.get("/api/auth/tv/people")
    assert resp.json()["people"] == []
    assert not any(v.startswith("cs_tv=") for v in resp.headers.get_list("set-cookie"))
    # Over HTTPS the __Host- form of the same name.
    secure = https(app, "100.64.1.3")
    link(phone_signed_in(app), secure)
    jars = [v for v in secure.get("/api/auth/tv/people").headers.get_list("set-cookie") if "_tv=" in v]
    assert len(jars) == 1 and jars[0].startswith("__Host-cs_sbx_tv=") and "Path=/" in jars[0], jars


def test_review_past_eight_people_the_longest_linked_leaves_and_is_signed_out(lan_app) -> None:
    """Nine people link the TV: the first leaves the jar (TV_PEOPLE_MAX) and, now, their TV session ends too (it stayed
    signed in, out of the list, for up to 90 days)."""
    auth = lan_app.state.cs.auth
    tv = lan(lan_app)
    names = [f"person{i}" for i in range(9)]
    for name in names:
        auth.create_user(name, "person-password-123")
    first_id = None
    for name in names:
        link(phone_signed_in(lan_app, name, "person-password-123"), tv)
        listed = people(tv)
        first_id = first_id or listed[0]["id"]
    assert [p["name"] for p in listed] == names[1:], "eight people, the longest linked gone"
    with lan_app.state.cs.db.connect() as conn:
        left = conn.execute("SELECT username FROM sessions WHERE rowid = ?", (first_id,)).fetchone()
        devices = [r[0] for r in conn.execute("SELECT username FROM sessions WHERE kind = 'device'")]
    assert left is None, "was kept: signed in, out of the TV's list"
    assert sorted(devices) == sorted(names[1:])
