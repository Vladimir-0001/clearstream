"""Day 22 security (docs/SECURITY.md "Day 22: security"): pentest 22's PT-73 to PT-78.

PT-76: a TV's session of the administrator gets a member's view and rights in every route, and no step-up. PT-75: a
qBittorrent stall no longer opens another account's download still coming. PT-73/74/78: the dead-magnet removal
counts the adder's real add, keeps the guard (and the cap) for a magnet kept for someone else, and names the removed
line from the adder's own submission. PT-77: the LAN port answers only its own names."""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.qbit import QbitRequestError
from tests.conftest import ADMIN_PASSWORD
from tests.test_accounts import MEMBER_PASSWORD, create, member
from tests.test_watch_member_view import _put

PACK = "Brothers.Show.S01.1080p.WEB-DL.x264-SBX"  # another account's (member B's) pack, still downloading
THEIRS = "c" * 40
EPISODES = [f"{PACK}/Brothers.Show.S01E0{n}.1080p.WEB-DL.x264-SBX.mp4" for n in (1, 2)]


@pytest.fixture
def theirs(authed: TestClient, media_root, fake_qbit, monkeypatch) -> dict[str, Any]:
    """member B's pack, episode 1 done, 2 at 40 %: episode 2 is hidden from every other member (PT-13)."""
    create(authed)
    rowan = member(authed)
    state = authed.app.state.cs
    with state.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, 'magnet', ?, ?, ?, 'rowan')",
                     (time.time() - 60, f"magnet:?xt=urn:btih:{THEIRS}&dn={PACK}", THEIRS, PACK))
    (media_root / PACK).mkdir()
    for rel in EPISODES:
        (media_root / rel).write_bytes(b"\0\0\0\x18ftypmp42" + b"\0" * 2048)
    _put(fake_qbit, THEIRS, PACK)
    listing = {THEIRS: [{"name": rel, "progress": p} for rel, p in zip(EPISODES, (1.0, 0.4), strict=True)]}

    async def files(info_hash: str) -> list[dict[str, Any]]:
        if info_hash not in listing:
            raise QbitRequestError("endpoint not found: /api/v2/torrents/files")
        return listing[info_hash]

    monkeypatch.setattr(state.qbit, "files", files)
    state.indexer.scan()
    with state.db.connect() as conn:
        ids = [int(conn.execute("SELECT id FROM media WHERE rel_path = ?", (rel,)).fetchone()[0]) for rel in EPISODES]
    return {"rowan": rowan, "admin": authed, "ids": ids, "state": state}


def _tv_of(phone: TestClient, *, token: bool = False) -> TestClient:
    """A TV linked by code to ``phone``'s account (a session of kind "device"), by cookie or Bearer token."""
    tv = TestClient(phone.app)
    d = tv.post("/api/auth/device/start", json={"client": "Clearstream TV (Tizen)"}).json()
    assert phone.post("/api/auth/device/approve", json={"user_code": d["user_code"]}).status_code == 200
    polled = tv.post("/api/auth/device/poll", json={"device_code": d["device_code"], "token": token})
    assert polled.status_code == 200, polled.text
    if token:
        tv.cookies.clear()
        tv.headers["Authorization"] = f"Bearer {polled.json()['token']}"
    else:
        tv.headers["X-CSRF-Token"] = tv.get("/api/auth/session").json()["csrf_token"]
    return tv


def _view(client: TestClient, ids: list[int]) -> dict[str, Any]:
    listed = {i["id"] for i in client.get("/api/media", params={"page_size": 100}).json()["items"]}
    downloads = client.get("/api/torrents").json()["torrents"]
    return {
        "hidden listed": ids[1] in listed,
        "hidden item": client.get(f"/api/media/{ids[1]}").status_code,
        "hidden stream": client.get(f"/api/media/{ids[1]}/stream", headers={"Range": "bytes=0-1023"}).status_code,
        "their download": any(t["hash"] == THEIRS for t in downloads),
        "their magnet": any(s["source"] for s in client.get("/api/torrents/submissions").json()),
        "player reports": "player_reports" in client.get("/api/health").json(),
    }


ADMINS_VIEW = {"hidden listed": True, "hidden item": 200, "hidden stream": 206, "their download": True,
               "their magnet": True, "player reports": True}
MEMBERS_VIEW = {"hidden listed": False, "hidden item": 404, "hidden stream": 404, "their download": False,
                "their magnet": False, "player reports": False}


# ----- PT-76: the administrator's TV is a member's screen


@pytest.mark.parametrize("token", [False, True], ids=["cookie", "bearer"])
def test_pt76_the_administrators_tv_gets_a_members_view_and_rights(theirs, token: bool) -> None:
    phone, ids = theirs["admin"], theirs["ids"]
    tv = _tv_of(phone, token=token)
    assert _view(tv, ids) == MEMBERS_VIEW, "was the administrator's view (pt22 t3_tv_admin.out)"
    # Another account's download: no pause, resume or removal from the TV (was 204).
    assert tv.post(f"/api/torrents/{THEIRS}/pause").status_code == 403
    assert tv.delete(f"/api/torrents/{THEIRS}", params={"delete_files": "false"}).status_code == 403
    # No step-up from a TV: the password isn't even checked (was 401 for a wrong one, 204 for the right one).
    assert tv.post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}).status_code == 403
    assert tv.get("/api/auth/session").json()["admin"] is False
    # The phone that linked it keeps every right, in the same moments.
    assert _view(phone, ids) == ADMINS_VIEW
    assert phone.post(f"/api/torrents/{THEIRS}/pause").status_code == 204
    assert phone.post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}).status_code == 204
    assert phone.get("/api/admin/accounts").status_code == 200


def test_pt76_the_administrators_phone_app_and_browser_keep_every_right(theirs) -> None:
    ids = theirs["ids"]
    for app_login in (True, False):
        signed = TestClient(theirs["admin"].app)
        resp = signed.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD, "app": app_login})
        assert resp.status_code == 200 and resp.json()["admin"] is True
        signed.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
        assert _view(signed, ids) == ADMINS_VIEW, app_login
        assert signed.post("/api/auth/reauth", json={"password": ADMIN_PASSWORD}).status_code == 204
        assert signed.post(f"/api/torrents/{THEIRS}/resume").status_code == 204
    # And a member's own TV is unchanged: their own download, a member's view of the rest.
    brothers_tv = _tv_of(theirs["rowan"])
    assert brothers_tv.get(f"/api/media/{ids[1]}").status_code == 200
    assert brothers_tv.post(f"/api/torrents/{THEIRS}/pause").status_code == 204


def test_pt76_a_tv_and_the_phone_of_the_administrator_never_share_a_continue_watching_read(theirs) -> None:
    """``playback._watching`` shares a running (or just finished) read per account: keyed by account and view, so
    the TV's member view and the phone's administrator view are two reads, never one handed to the other."""
    phone, state = theirs["admin"], theirs["state"]
    tv = _tv_of(phone)
    assert phone.get("/api/playback").status_code == 200
    assert tv.get("/api/playback").status_code == 200
    assert {("admin", True), ("admin", False)} <= set(state._watching_last)


def test_pt76_the_mark_is_the_requests_own(theirs) -> None:
    """The member view is set per request: a TV's request leaves no mark on the next request of the phone."""
    from app.security import MEMBER_VIEW

    phone, ids = theirs["admin"], theirs["ids"]
    tv = _tv_of(phone)
    for _ in range(3):
        assert tv.get(f"/api/media/{ids[1]}").status_code == 404
        assert phone.get(f"/api/media/{ids[1]}").status_code == 200
    assert MEMBER_VIEW.get() is None
    assert theirs["state"].auth.is_admin("admin") is True
    assert MEMBER_PASSWORD


# ----- PT-75: a qBittorrent stall opens nothing that was another account's download still coming


def _reach(client: TestClient, media_id: int) -> dict[str, int]:
    return {"item": client.get(f"/api/media/{media_id}").status_code,
            "playback-info": client.get(f"/api/media/{media_id}/playback-info").status_code,
            "stream": client.get(f"/api/media/{media_id}/stream", headers={"Range": "bytes=0-1023"}).status_code}


SHUT, OPEN = {"item": 404, "playback-info": 404, "stream": 404}, {"item": 200, "playback-info": 200, "stream": 206}


def _listed(client: TestClient, media_id: int) -> bool:
    return media_id in {i["id"] for i in client.get("/api/media", params={"page_size": 100}).json()["items"]}


@pytest.mark.parametrize("answered_first", [True, False], ids=["after-an-answer", "nothing-known-since-start"])
def test_pt75_a_stall_never_opens_another_accounts_download_still_coming(theirs, media_root, answered_first) -> None:
    from tests.test_d17_pt57 import _stalled

    rowan, state, ids = theirs["rowan"], theirs["state"], theirs["ids"]
    create(theirs["admin"], "sister")
    sister = member(theirs["admin"], "sister")
    (media_root / "Loose.Film.2001.mp4").write_bytes(b"\0\0\0\x18ftypmp42" + b"\0" * 2048)  # in no download
    state.indexer.scan()
    with state.db.connect() as conn:
        loose = int(conn.execute("SELECT id FROM media WHERE rel_path = 'Loose.Film.2001.mp4'").fetchone()[0])
    if answered_first:
        assert _reach(sister, ids[1]) == SHUT  # qBittorrent answering: PT-13 hides episode 2
        assert _reach(sister, ids[0]) == OPEN  # episode 1 is complete in the pack
    else:
        state.__dict__.pop("_coming_known", None)  # a fresh start: qBittorrent has never answered
    for how in ("timeout", "down"):
        with _stalled(state, how):
            assert _reach(sister, ids[1]) == SHUT, f"{how}: was 200/200/206 (pt22 t3b_stall_stream.out)"
            assert _reach(rowan, ids[1]) == OPEN, "the owner's own download plays on"
            assert _reach(sister, loose)["stream"] == 206, "a file in no download stays open (day 17's outage film)"
            if how == "down":
                assert not _listed(sister, ids[1]), "the list named the hidden id"
    assert _reach(sister, ids[1]) == SHUT


# ----- PT-77: the LAN port answers only its own names (DNS rebinding)


@pytest.fixture
def lan_app(make_client, settings):
    """Production's LAN settings (docs/OPERATIONS.md "Direct LAN sign-in"), as tests/test_d21_security.py's ``app``."""
    client = make_client(settings.model_copy(update={
        "cookie_secure": True, "allow_http_lan_login": True, "direct_allow": ["192.168.1.0/24"]}))
    client.app.state.cs.auth.create_user("rowan", MEMBER_PASSWORD)
    return client.app


def _door(app, host: str, *, hosts: list[str] | None = None, port: int = 8002) -> TestClient:
    """The app as app/serve.py's ``build`` runs it, reached at ``host`` from the Samsung TV's address."""
    from app import serve

    served = serve.ProxyPortOnly(app, trusted=["127.0.0.1"], proxy_port=8000, allow=["192.168.1.0/24"],
                                 hosts=[] if hosts is None else hosts)
    tv = TestClient(served, base_url=f"http://192.168.1.12:{port}", client=("192.168.1.22", 40000))
    tv.headers["Host"] = host  # whatever name the page or the TV wrote
    return tv


def _signs_in(tv: TestClient) -> int:
    return tv.post("/api/auth/login", json={"username": "rowan", "password": MEMBER_PASSWORD}).status_code


def test_pt77_the_samsung_tv_at_its_address_is_unchanged(lan_app) -> None:
    from tests.test_d21_security import link, phone_signed_in

    tv = _door(lan_app, "192.168.1.12:8002")
    assert _signs_in(tv) == 200
    assert tv.get("/api/media").status_code == 200
    assert tv.get("/api/auth/session").json()["authenticated"] is True
    # The code sign-in (the TV app's), by cookie and by Bearer token.
    linked = link(phone_signed_in(lan_app), _door(lan_app, "192.168.1.12:8002"), token=True)
    bearer = _door(lan_app, "192.168.1.12:8002")
    bearer.headers["Authorization"] = f"Bearer {linked['token']}"
    assert bearer.get("/api/library").status_code == 200


@pytest.mark.parametrize("host", ["192.168.1.12:8002", "192.168.1.12", "192.168.1.13:8002", "[::1]:8002", "localhost:8002",
                                  "nas.local:8002", "nas.LOCAL.:8002", "nas:8002"])
def test_pt77_the_lan_ports_own_names_are_answered(lan_app, host: str) -> None:
    assert _signs_in(_door(lan_app, host)) == 200


@pytest.mark.parametrize("host", ["rebind.attacker.example:8002", "rebind.attacker.example.:8002",
                                  "192.168.1.12.nip.io:8002", "nas.example.ts.net:8002",
                                  "167772164.example:8002", "localhost.attacker.example:8002"])
def test_pt77_any_other_name_gets_421_before_the_app(lan_app, host: str) -> None:
    tv = _door(lan_app, host)
    resp = tv.post("/api/auth/login", json={"username": "rowan", "password": MEMBER_PASSWORD})
    assert resp.status_code == 421, f"was {resp.status_code} (pt22 t1_listener.out: 200 for a rebinding name)"
    assert "set-cookie" not in resp.headers
    assert tv.post("/api/auth/device/start", json={"client": "x"}).status_code == 421


def test_pt77_a_configured_name_is_answered_and_the_https_door_is_untouched(lan_app) -> None:
    assert _signs_in(_door(lan_app, "nas.lan:8002")) == 421
    assert _signs_in(_door(lan_app, "nas.lan:8002", hosts=["nas.LAN."])) == 200
    # The proxy port (the HTTPS proxies' door) checks no Host: its names are the tailnet's and Funnel's.
    from app import serve

    proxied = serve.ProxyPortOnly(lan_app, trusted=["127.0.0.1"], proxy_port=8000, allow=["192.168.1.0/24"], hosts=[])
    https = TestClient(proxied, base_url="http://nas.example.ts.net:8000", client=("127.0.0.1", 1))
    assert https.get("/api/auth/session").status_code == 200


def test_pt77_lan_hosts_reach_the_listener(monkeypatch, settings) -> None:
    """CLEARSTREAM_LAN_HOSTS (config.lan_hosts, empty by default) is what ``serve.build`` hands the direct port."""
    import app.config
    import app.main
    from app import serve
    from app.config import Settings

    monkeypatch.setenv("CLEARSTREAM_LAN_HOSTS", " nas.lan. , nas.home ")
    assert Settings(**settings.model_dump(exclude={"lan_hosts"})).lan_hosts == ["nas.lan", "nas.home"]
    assert settings.lan_hosts == []
    monkeypatch.setattr(app.main, "app_factory", lambda: None)
    monkeypatch.setattr(app.config, "get_settings", lambda: settings.model_copy(update={"lan_hosts": ["nas.home"]}))
    assert serve.build().hosts == frozenset({"nas.home"})
