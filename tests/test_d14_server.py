"""Day 14, server team (docs/STREAMING.md "Day 14: server").

1. ``&warm=1`` (day-13 client review P2): at the account's two streams (a phone and a TV), the web player's seamless
   quality switch started its new session by stopping this screen's own playing session (``account_room`` replaces
   the asking screen's own first), so the stream it played on died mid-switch. A warm start now leaves that session
   out of the account's count; it ends at the switch (the player's DELETE) or ``WARM_KEEP_SECONDS`` later. Event HLS
   and native VOD; where the server can't hold both, the start goes on as before.
2. ``/display``'s ``next_status``: whether the episode right after this one is on the NAS, downloading (with its
   progress) or missing, so Next, Autoplay and every app can say "on its way" without the title page (D13-15).
3. The library answer's ``downloading``: a title still downloading names its playable media id (and progress), so a
   title page can offer Play without Continue watching (Android D13-2 follow-up).
4. The administrator's ``/api/health`` carries ``start_timings``: per account and device, the medians of the web
   player's day-13 start timings over the last 7 days, so an iPhone start reads without logs.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from app import display, health, transcode, vod
from tests.test_accounts import create
from tests.test_d7_screens import SAFARI, _screen
from tests.test_d8_server import _held, fake_hls  # noqa: F401 - shared fixture
from tests.test_episodes_library import CH_DIR, CH_FILES, KESTRELYN, _local, _media, net  # noqa: F401 - fixture
from tests.test_transcode import mkv_client  # noqa: F401 - shared fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
CHROME_TV = "Mozilla/5.0 (SMART-TV; Linux; Tizen 7.0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/94.0 TV Safari/537.36"


def _bound(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    # raising=False: these tests also run on the code before day 14 (scripts/sandbox/on-head.sh), which has no bound.
    monkeypatch.setattr(transcode, "WARM_KEEP_SECONDS", seconds, raising=False)


def _until(check: Any, seconds: float = 5.0) -> bool:
    """Wait (on this thread; the app's loop runs in its portal thread) until ``check()`` holds."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return bool(check())


# ----- 1. &warm=1: event HLS


def test_a_warm_switch_at_the_account_s_share_keeps_its_own_playing_session(
        mkv_client, fake_hls, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    client, mid = mkv_client
    _bound(monkeypatch, 60.0)
    mine = client.get(f"/api/media/{mid}/hls").json()["session"]  # this screen plays the copy
    account = transcode._hls[mine].account
    _held(account, "the-tv", encoding=False)  # the account's other screen: ACCOUNT_STREAMS (2) in use
    body = client.get(f"/api/media/{mid}/hls", params={"start": 60, "warm": "true"}).json()
    assert mine in transcode._hls, "before: the switch's own start stopped the stream it plays on"
    assert body["session"] in transcode._hls and body["session"] != mine
    assert "the-tv" in {s.signin for s in transcode._hls.values()}, "the other screen plays on"
    assert "replaced" not in body, "no other screen was stopped, so nothing is said"
    # The switch's load ends the old one (the player's DELETE), as every load does.
    assert client.delete(f"/api/media/hls/{mine}").status_code == 204
    assert set(s.signin for s in transcode._hls.values() if s.account == account) == {"the-tv",
                                                                                       transcode._hls[body["session"]].signin}


def test_without_warm_the_start_still_replaces_this_screen_s_own_session(mkv_client, fake_hls) -> None:  # noqa: F811
    """Guard: a plain start (every older client, a seek, a new film) keeps the day-3 rule."""
    client, mid = mkv_client
    mine = client.get(f"/api/media/{mid}/hls").json()["session"]
    account = transcode._hls[mine].account
    _held(account, "the-tv", encoding=False)
    new = client.get(f"/api/media/{mid}/hls", params={"start": 60}).json()["session"]
    assert mine not in transcode._hls and new in transcode._hls
    assert len([s for s in transcode._hls.values() if s.account == account]) == transcode.ACCOUNT_STREAMS


def test_the_kept_session_ends_after_the_bound_when_the_player_never_ended_it(
        mkv_client, fake_hls, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    client, mid = mkv_client
    _bound(monkeypatch, 1.0)
    mine = client.get(f"/api/media/{mid}/hls").json()["session"]
    account = transcode._hls[mine].account
    _held(account, "the-tv", encoding=False)
    new = client.get(f"/api/media/{mid}/hls", params={"start": 60, "warm": "true"}).json()["session"]
    assert mine in transcode._hls, "kept while the switch fills"
    # Day-14 review: the switch's load plays the new session (the bound ends the old one only once it did).
    assert client.get(f"/api/media/hls/{new}/seg00000.m4s").status_code == 200
    assert _until(lambda: mine not in transcode._hls), "a lost DELETE: the old stream ends after the bound"
    assert new in transcode._hls and "the-tv" in {s.signin for s in transcode._hls.values()}
    assert len([s for s in transcode._hls.values() if s.account == account]) == transcode.ACCOUNT_STREAMS


def test_a_dropped_switch_leaves_the_old_stream_playing(mkv_client, fake_hls,  # noqa: F811
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    client, mid = mkv_client
    _bound(monkeypatch, 0.3)
    mine = client.get(f"/api/media/{mid}/hls").json()["session"]
    account = transcode._hls[mine].account
    _held(account, "the-tv", encoding=False)
    new = client.get(f"/api/media/{mid}/hls", params={"start": 60, "warm": "true"}).json()["session"]
    assert client.delete(f"/api/media/hls/{new}").status_code == 204  # a seek during the fill drops the new session
    assert _until(lambda: new not in getattr(transcode, "_warm_ends", {})), "the bound has passed"
    assert mine in transcode._hls, "the film plays on as it was"


def test_a_warm_switch_on_a_full_server_replaces_its_own_session_as_before(
        mkv_client, fake_hls, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The server's places are all in use (this screen's and the account's TV): the start can't run beside the old
    stream, so it goes on as without warm: this screen's own session goes, the TV's stays, and no 503."""
    client, mid = mkv_client
    monkeypatch.setattr(transcode, "MAX_HLS_SESSIONS", 2)
    mine = client.get(f"/api/media/{mid}/hls").json()["session"]
    tv = _held(transcode._hls[mine].account, "the-tv", encoding=False)
    r = client.get(f"/api/media/{mid}/hls", params={"start": 60, "warm": "true"})
    assert r.status_code == 200, r.text
    assert mine not in transcode._hls and r.json()["session"] in transcode._hls and tv.id in transcode._hls


def test_warm_keeps_only_this_screen_s_session_of_this_film() -> None:
    _held("rowan", "phone", encoding=False).media_id = 7
    _held("rowan", "tv", encoding=False).media_id = 7
    other = transcode.HlsSession("old-film", 8, _held("x", "y").directory, _held("x", "z").process,  # type: ignore[arg-type]
                                 account="rowan", signin="phone")
    transcode._hls[other.id] = other
    assert transcode.warm_keep("rowan", "phone", 7) == {"rowan-phone"}
    assert transcode.warm_keep("rowan", "", 7) == set() and transcode.warm_keep("", "phone", 7) == set()


# ----- 1. &warm=1: native VOD


def test_a_warm_native_vod_switch_keeps_its_own_session_until_the_bound(
        mkv_client, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    authed, mid = mkv_client
    _bound(monkeypatch, 1.0)
    create(authed)
    phone, tv = _screen(authed, SAFARI), _screen(authed, CHROME_TV)
    url = f"/api/media/{mid}/hls?native_vod=true&force=true"
    try:
        old = phone.get(url).json()["session"]
        assert tv.get(url).status_code == 200  # the account's two streams
        r = phone.get(url + "&start=60&warm=true")
        assert r.status_code == 200, r.text
        new = r.json()["session"]
        assert old in vod._sessions, "before: the switch's own start stopped the stream it plays on"
        assert new in vod._sessions and len({s.owner for s in vod._sessions.values()}) == 2, "the TV plays on"
        vod._sessions[new].served, vod._sessions[new].last_fragment = 1, time.monotonic()  # day-14 review: it played
        assert _until(lambda: old not in vod._sessions), "ended after the bound (no DELETE came)"
        assert new in vod._sessions
        assert len([s for s in vod._sessions.values() if s.account == "rowan"]) == transcode.ACCOUNT_STREAMS
    finally:  # each client runs its own event loop: shutting the app down must not wait on another loop's reaper
        vod._sessions.clear()
        vod._reaper = None
        for c in (phone, tv):
            c.__exit__(None, None, None)


# ----- 2. /display's next_status


@pytest.fixture
def named_afresh():
    """display.describe keeps its answers per (media id, path) for 10 minutes, across tests (as tests/test_d8_server)."""
    display._cache.clear()
    yield
    display._cache.clear()


def _file(root: Any, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)


def _downloading(client: Any, fake_qbit: Any, rel: str, progress: float, name: str | None = None) -> None:
    """qBittorrent lists a download of this library path (root 0), ``progress`` done."""
    save = client.app.state.cs.settings.qbit_save_path
    digest = f"{len(fake_qbit.torrents) + 1:040x}"
    fake_qbit.torrents[digest] = {"hash": digest, "name": name or rel.rsplit("/", 1)[-1], "progress": progress,
                                  "state": "downloading", "save_path": save, "content_path": f"{save}/{rel}"}
    client.app.state.cs.qbit._read_cache.clear()  # qBittorrent's reads are shared for a second


def _finished(client: Any, fake_qbit: Any) -> None:
    fake_qbit.torrents.clear()
    client.app.state.cs.qbit._read_cache.clear()


def _status(client: Any, media_id: int) -> dict[str, Any] | None:
    body = client.get(f"/api/media/{media_id}/display").json()
    assert "next_status" in body, "before day 14 /display said nothing of the episode after this one"
    return body["next_status"]


def test_next_status_says_ready_then_missing_for_a_catalog_show(net, named_afresh) -> None:  # noqa: F811
    client = net.client
    _local(client, KESTRELYN)  # the catalog knows it
    ids = _media(client)
    ready = _status(client, ids[CH_FILES[0]])
    assert ready is not None and (ready["state"], ready["season"], ready["episode"], ready["media_id"]) == (
        "ready", 1, 2, ids[CH_FILES[1]])
    missing = _status(client, ids[CH_FILES[2]])  # E03: the catalog has E04 and E05, the NAS neither
    assert missing == {"season": 1, "episode": 4, "title": "The Common Good", "state": "missing",
                       "media_id": None, "progress": None, "released": "2019-05-07T00:00:00.000Z"}
    assert client.get(f"/api/media/{ids[CH_FILES[2]]}/display").json()["next"] is None, "next is unchanged"


def test_next_status_says_downloading_with_progress_and_next_stays_the_next_on_the_nas(
        net, named_afresh, fake_qbit) -> None:  # noqa: F811
    client = net.client
    _local(client, KESTRELYN)
    ids = _media(client)
    _downloading(client, fake_qbit, f"{CH_DIR}/{CH_FILES[1]}", 0.4)  # E02 is still coming
    body = client.get(f"/api/media/{ids[CH_FILES[0]]}/display").json()
    assert body["next_status"]["state"] == "downloading" and body["next_status"]["episode"] == 2
    assert body["next_status"]["progress"] == 0.4 and body["next_status"]["media_id"] == ids[CH_FILES[1]]
    assert body["next"]["media_id"] == ids[CH_FILES[2]], "next is still the next episode on the NAS (day 8)"


def test_next_status_names_a_download_whose_file_isn_t_indexed_yet(net, named_afresh, fake_qbit) -> None:  # noqa: F811
    client = net.client
    _local(client, KESTRELYN)
    ids = _media(client)
    _downloading(client, fake_qbit, "Kestrelyn.S01E04.1080p.WEB.H264-GRP/Kestrelyn.S01E04.1080p.WEB.H264-GRP.mkv",
                 0.25, name="Kestrelyn.S01E04.1080p.WEB.H264-GRP")
    coming = _status(client, ids[CH_FILES[2]])
    assert coming is not None
    assert (coming["state"], coming["episode"], coming["progress"], coming["media_id"]) == ("downloading", 4, 0.25, None)


def test_next_status_of_an_unmatched_show_and_of_its_last_file(net, named_afresh, media_root) -> None:  # noqa: F811
    client = net.client
    for n in (1, 2):
        _file(media_root, f"Sandbox Show/Season 01/Sandbox Show S01E0{n}.mkv")
    client.app.state.cs.indexer.scan()
    ids = {i["rel_path"]: i["id"] for i in client.get("/api/media", params={"page_size": 100}).json()["items"]}
    first, second = (ids[f"Sandbox Show/Season 01/Sandbox Show S01E0{n}.mkv"] for n in (1, 2))
    assert _status(client, first) == {"season": 1, "episode": 2, "title": "", "state": "ready", "media_id": second,
                                      "progress": 1.0, "released": "", "subtitle_ready": False}
    assert _status(client, second) is None, "nothing is known to come after the show's last file"


def test_a_member_hears_an_episode_is_on_its_way_but_gets_no_id_for_someone_else_s_download(
        net, named_afresh, fake_qbit) -> None:  # noqa: F811
    client = net.client
    _local(client, KESTRELYN)
    ids = _media(client)
    create(client)
    member = _screen(client, SAFARI)
    try:
        _downloading(client, fake_qbit, f"{CH_DIR}/{CH_FILES[1]}", 0.4)
        coming = _status(member, ids[CH_FILES[0]])
        assert coming is not None and coming["state"] == "downloading" and coming["media_id"] is None, (
            "PT-13: the member can't open another account's download")
    finally:
        member.__exit__(None, None, None)


# ----- 3. the library answer's downloading


def _card(client: Any, q: str) -> dict[str, Any]:
    [card] = client.get("/api/library", params={"q": q}).json()["items"]
    return card


def test_a_film_still_downloading_names_its_playable_media_id(net, media_root, fake_qbit) -> None:  # noqa: F811
    client = net.client
    rel = "Sandbox Film (2020)/Sandbox.Film.2020.1080p.WEB.H264-GRP.mkv"
    _file(media_root, rel)
    client.app.state.cs.indexer.scan()
    film = {i["rel_path"]: i["id"] for i in client.get("/api/media", params={"page_size": 100}).json()["items"]}[rel]
    _downloading(client, fake_qbit, rel, 0.3)
    card = _card(client, "Sandbox Film")
    assert card["files"] == [], "a file still downloading is no library file (as before)"
    assert "downloading" in card, "before day 14 the page had no media id to play"
    [coming] = card["downloading"]
    assert coming["media"]["id"] == film and coming["progress"] == 0.3
    assert (coming["position"], coming["duration"]) == (0, 0)
    _finished(client, fake_qbit)
    assert _card(client, "Sandbox Film")["downloading"] == [], "finished: it is in files again"


def test_an_episode_in_a_pack_has_its_own_progress(net, media_root, fake_qbit, monkeypatch) -> None:  # noqa: F811
    client = net.client
    for n in (1, 2):
        _file(media_root, f"Pack Show S01/Pack Show S01E0{n}.mkv")
    client.app.state.cs.indexer.scan()
    _downloading(client, fake_qbit, "Pack Show S01", 0.5, name="Pack Show S01")
    state = client.app.state.cs

    async def files(info_hash: str) -> list[dict[str, Any]]:  # qbit.QbitClient.files's signature
        return [{"name": "Pack Show S01/Pack Show S01E01.mkv", "progress": 0.9},
                {"name": "Pack Show S01/Pack Show S01E02.mkv", "progress": 0.1}]

    monkeypatch.setattr(state.qbit, "files", files)
    card = _card(client, "Pack Show")
    assert [(f["episodes"], f["progress"]) for f in card["downloading"]] == [([1], 0.9), ([2], 0.1)]


def test_a_member_s_library_names_no_one_else_s_download(net, media_root, fake_qbit) -> None:  # noqa: F811
    client = net.client
    rel = "Sandbox Film (2020)/Sandbox.Film.2020.1080p.WEB.H264-GRP.mkv"
    _file(media_root, rel)
    client.app.state.cs.indexer.scan()
    _downloading(client, fake_qbit, rel, 0.3)
    create(client)
    member = _screen(client, SAFARI)
    try:
        assert _card(member, "Sandbox Film")["downloading"] == [], "PT-13: not theirs to open"
    finally:
        member.__exit__(None, None, None)


# ----- 4. start timings on the administrator's health page


def _start(client: Any, mid: int, **timings: int) -> None:
    r = client.post(f"/api/media/{mid}/diagnostic", json={"event": "start", "mode": "hls", **timings})
    assert r.status_code == 204, r.text


def test_the_health_page_has_per_device_medians_of_the_start_timings(mkv_client) -> None:  # noqa: F811
    authed, mid = mkv_client
    create(authed)
    phone = _screen(authed, SAFARI)
    try:
        for answer, first, playing in ((100, 300, 900), (200, 400, 1200), (900, 2000, 5000)):
            _start(phone, mid, start_answer_ms=answer, start_first_ms=first, start_playing_ms=playing)
        _start(phone, mid, start_second_ms=80)  # a report with one timing only
        _start(phone, mid)  # and one with none: nothing kept
        body = authed.get("/api/health").json()
        assert "start_timings" in body, "before day 14 the timings were in the log only"
        [iphone] = body["start_timings"]
        assert iphone["account"] == "rowan" and iphone["device"] == "Safari on iPhone" and iphone["starts"] == 4
        assert (iphone["start_answer_ms"], iphone["start_first_ms"], iphone["start_second_ms"],
                iphone["start_playing_ms"]) == (200, 400, 80, 1200)
        assert "start_timings" not in phone.get("/api/health").json(), "the administrator's only"
    finally:
        phone.__exit__(None, None, None)


def test_start_timings_keep_7_days_and_a_bounded_number_per_account(authed, monkeypatch) -> None:
    db = authed.app.state.cs.db
    now = time.time()
    assert health.start_medians(db) == [], "no table yet: an empty list, not an error"
    health.record_start(db, "rowan", "Safari on iPhone", {"start_answer_ms": 50}, now=now - 8 * 86400)
    health.record_start(db, "rowan", "Safari on iPhone", {"start_answer_ms": 70}, now=now)
    [only] = health.start_medians(db, now=now)
    assert (only["starts"], only["start_answer_ms"]) == (1, 70), "a start over 7 days old doesn't count"
    monkeypatch.setattr(health, "START_ROWS_PER_ACCOUNT", 3)
    for n in range(5):
        health.record_start(db, "mallory", f"Browser {n}", {"start_playing_ms": n}, now=now + n)
    with db.connect() as conn:
        kept = conn.execute("SELECT device FROM player_starts WHERE username = 'mallory' ORDER BY at").fetchall()
        assert [r[0] for r in kept] == ["Browser 2", "Browser 3", "Browser 4"], "an account's newest only"
        assert conn.execute("SELECT COUNT(*) FROM player_starts WHERE username = 'rowan'").fetchone()[0] == 1
    listed = health.start_medians(db, per_account=2, now=now + 10)
    assert [e["device"] for e in listed if e["account"] == "mallory"] == ["Browser 4", "Browser 3"]


_OLD_REQUEST = 37 * 3600


@pytest.mark.parametrize(("age", "change", "expected"), [
    pytest.param(_OLD_REQUEST, {}, "missing", id="abandoned-metadata"),
    pytest.param(_OLD_REQUEST, {"state": "stalledDL"}, "missing", id="abandoned-stalled"),
    pytest.param(_OLD_REQUEST, {"num_seeds": 1}, "downloading", id="connected-seed"),
    pytest.param(_OLD_REQUEST, {"num_leechs": 1}, "downloading", id="connected-peer"),
    pytest.param(_OLD_REQUEST, {"added_on": 0}, "downloading", id="unknown-age"),
    pytest.param(0, {}, "downloading", id="fresh-metadata"),
    pytest.param(_OLD_REQUEST, {"dlspeed": 1}, "downloading", id="receiving"),
    pytest.param(_OLD_REQUEST, {"downloaded": 10}, "downloading", id="bytes-on-disk"),
    pytest.param(_OLD_REQUEST, {"progress": 0.1}, "downloading", id="partial"),
    pytest.param(_OLD_REQUEST, {"state": "stoppedDL"}, "downloading", id="stopped"),
])
def test_next_does_not_wait_on_an_empty_abandoned_request(
        net, named_afresh, fake_qbit, age, change, expected):  # noqa: F811
    client = net.client
    _local(client, KESTRELYN)
    mid = _media(client)[CH_FILES[2]]
    name = "Kestrelyn.S01E04.1080p.WEB.H264-GRP"
    _downloading(client, fake_qbit, name, 0)
    raw = next(t for t in fake_qbit.torrents.values() if t["name"] == name)
    # Collection can precede this request by more than the three-minute stuck threshold.
    raw.update(state="metaDL", added_on=time.time() - age, num_complete=2)
    raw.update(change)
    following = _status(client, mid)
    assert (following["episode"], following["state"], following["media_id"]) == (4, expected, None)
    assert raw["hash"] in fake_qbit.torrents
    if expected == "missing":
        _downloading(client, fake_qbit, name.replace("1080", "720"), 0.25)
        assert _status(client, mid)["progress"] == 0.25


def test_another_members_fileless_request_cannot_trigger_a_new_fetch(net, named_afresh, fake_qbit):  # noqa: F811
    client = net.client
    _local(client, KESTRELYN)
    mid = _media(client)[CH_FILES[2]]
    create(client)
    member = _screen(client, SAFARI)
    try:
        name = "Kestrelyn.S01E04.1080p.WEB.H264-GRP"
        _downloading(client, fake_qbit, name, 0)
        raw = next(t for t in fake_qbit.torrents.values() if t["name"] == name)
        raw.update(state="metaDL", added_on=time.time() - 3600)
        following = _status(member, mid)
        assert following["state"] == "downloading" and following["media_id"] is None
    finally:
        member.__exit__(None, None, None)
