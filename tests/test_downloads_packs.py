"""Downloads round 3 (docs/DOWNLOADS.md "Season packs" and "Resuming by opaque id").

- A season pack Follow or ready-ahead adds for one episode is cut down to that episode as soon as qBittorrent has
  its file list, with nobody polling the title.
- Their joins are recorded (kind "joined"), so a second episode they want out of a pack already there is
  selected, without taking the episode the account's own Play streams.
- /resume takes the opaque id members see, so paused and fetched-ahead rows no longer carry the real hash.
- A whole season pack says, per episode, what Play on that episode plays (stream.episodes).

A fake qBittorrent; nothing is downloaded."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from app import follow, readyahead
from app.routers import torrents as torrent_routes
from app.routers.torrents import opaque_id
from app.watch import mark_episode, pack_pick, submissions_for
from tests import test_follow as tf
from tests.test_accounts import create, member
from tests.test_follow import fs  # noqa: F401 - the follow fixture
from tests.test_local_index import net  # noqa: F401 - the local-index fixture
from tests.test_watch_pack_episode import (  # noqa: F401 - the show fixture
    AVAILABILITY,
    PACK,
    RELEASES,
    PackQbit,
    _files,
    _fresh,
    _pack_choice,
    _torrent,
    show,
)

MKV = b"\x1a\x45\xdf\xa3" + b"\x00" * 2996
EPISODES = [f"Crown.of.Embers.S02E0{e}.mkv" for e in (1, 2, 3, 4)]


class AddingQbit(PackQbit):
    """PackQbit that lists a magnet once it is added (in metaDL), with ``next_files`` as its file list."""

    def __init__(self) -> None:
        super().__init__()
        self.next_files: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v2/torrents/add" and f"SID={self.sid}" in request.headers.get("cookie", ""):
            link = parse_qs(request.content.decode()).get("urls", [""])[0]
            digest = link.split("btih:")[1][:40].lower()
            _torrent(self, digest)
            self.files[digest] = [dict(f) for f in self.next_files]
        return super().handler(request)


@pytest.fixture
def fake_qbit() -> AddingQbit:
    return AddingQbit()


def _wait_for(check, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "the background selection never ran"
        time.sleep(0.05)


def _grab(client, release: dict[str, Any], episode: int, username: str = "admin") -> None:
    """Follow's grab of ``release`` for one episode, on the app's event loop."""
    svc = follow.service(client.app.state.cs)
    ctx = {"title": SimpleNamespace(id="tt8100006"), "follows": [{"username": username}], "rows": {}}
    client.portal.call(svc._grab, ctx, release, [{"season": 2, "episode": episode}])


def test_a_pack_follow_adds_for_one_episode_is_cut_down_with_nobody_polling(show, fake_qbit) -> None:  # noqa: F811
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    fake_qbit.next_files = _files(EPISODES)
    _grab(client, release, 3)
    assert digest in fake_qbit.torrents  # added, not joined
    # No availability request at all: the selection started from the add itself.
    _wait_for(lambda: fake_qbit.toggled)  # the selection's last step (it reads the torrent again first)
    assert fake_qbit.priorities == [(digest, [0, 1, 3], 0)]  # only episode 3 stays wanted
    assert fake_qbit.toggled == [digest]  # first and last pieces first
    assert not any(c.endswith("/api/entertainment/availability") for c in fake_qbit.calls)


def test_ordinary_links_start_no_background_selection(show, fake_qbit) -> None:  # noqa: F811
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    plain = {**release, "magnet_url": release["magnet_url"].split("&x.ep=")[0]}
    fake_qbit.next_files = _files(EPISODES)
    _grab(client, plain, 3)
    assert not torrent_routes._selecting
    time.sleep(0.3)
    assert fake_qbit.priorities == []  # a whole pack stays whole


def test_a_follow_join_selects_its_episode_without_taking_the_viewers_stream(show, fake_qbit, media_root) -> None:  # noqa: F811
    """Member B pressed Get & play on episode 3 of a pack. His Follow then wants episode 4 out of the same pack: the
    join is recorded, the episode-4 file is wanted too, and member B's Play still streams episode 3."""
    client = show.client
    create(client)
    rowan = member(client)
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    fake_qbit.next_files = _files(EPISODES)
    assert rowan.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True}).status_code == 201
    fake_qbit.torrents[digest].update(state="downloading", added_on=int(time.time()) - 5)
    (media_root / PACK).mkdir()
    for name in EPISODES:
        (media_root / PACK / name).write_bytes(MKV)
    _fresh(client)
    assert rowan.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]["episodes"] == [3]
    assert fake_qbit.priorities == [(digest, [0, 1, 3], 0)]

    _grab(client, {**release, "magnet_url": mark_episode(release["magnet_url"], 2, 4)}, 4, username="rowan")
    rows = submissions_for(client.app.state.cs.db, {digest})[digest]
    assert [(r["kind"], r["username"], r["request_id"]) for r in rows][-1] == ("joined", "rowan", "follow")
    _wait_for(lambda: len(fake_qbit.priorities) > 1)
    assert fake_qbit.priorities[-1] == (digest, [3], 1)  # episode 4's file is wanted again
    _fresh(client)
    row = rowan.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    # A member's stream is named by the catalog, not the release path (round-5 security review).
    assert row["episodes"] == [3] and row["stream"]["media"]["rel_path"] == "Crown of Embers · S2 · E3"
    # The join never made member B the owner twice over, nor Follow the owner.
    assert torrent_routes.latest_adds(client.app.state.cs, digest)[digest]["username"] == "rowan"


def test_ready_ahead_records_its_joins(authed, fake_qbit, monkeypatch) -> None:
    state = authed.app.state.cs
    svc = readyahead.service(state)
    show_title = SimpleNamespace(kind="series", id="tt8100006", episodes=[])
    digest = "ab" * 20
    link = mark_episode(f"magnet:?xt=urn:btih:{digest}&dn={PACK}", 2, 4)
    fake_qbit.torrents[digest] = {"hash": digest, "name": PACK, "progress": 0.3, "state": "downloading",
                                  "added_on": int(time.time()) - 60}
    selected = []

    async def candidates(username):
        return [(show_title, 2, 4)]

    async def find(title, season, episode, **_):
        return {"choices": [{"recommended": True, "alternates": [], "release": {
            "title": PACK, "provider": "local", "magnet_url": link, "availability": {"level": "good"}}}]}

    async def add_result(state_, provider, torrent_url, magnet_url, title="", *, top=False, member=None, forced=False):
        return torrent_routes.Added(digest, PACK, "provider-magnet", magnet_url, provider, joined=True)

    async def have(*_):
        return False

    monkeypatch.setattr(svc, "candidates", candidates)
    monkeypatch.setattr(svc, "_have", have)
    monkeypatch.setattr(state.releases, "find", find)
    monkeypatch.setattr(torrent_routes, "add_result", add_result)
    monkeypatch.setattr(torrent_routes, "select_files", lambda state_, added: selected.append(added.source))
    monkeypatch.setattr(readyahead, "has_free_space", lambda *_: True)
    on_loop, record = [], torrent_routes.record_submission

    def recording(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)  # waited on a busy database on the event loop, freezing every request
        except RuntimeError:
            on_loop.append(False)
        return record(*args, **kwargs)

    monkeypatch.setattr(torrent_routes, "record_submission", recording)
    assert authed.put("/api/ready-ahead", json={"enabled": True, "attest_rights": True}).status_code == 200
    authed.portal.call(svc.run_once)
    assert on_loop == [False]  # recorded in a thread
    rows = submissions_for(state.db, {digest})[digest]
    assert [(r["kind"], r["username"], r["request_id"], r["source"]) for r in rows] == [
        ("joined", "admin", "ready-ahead", link)]
    assert selected == [link]
    # Ready-ahead's join counts as automatic: it never takes the episode the account's own Play asked for.
    play = {"created_at": time.time() - 30, "kind": "joined", "username": "admin", "request_id": "x" * 32,
            "source": mark_episode(link, 2, 3)}
    pick = pack_pick(fake_qbit.torrents[digest], [play, *rows])
    assert pick is not None and pick.latest == {"admin": 3} and pick.episodes == [3, 4]


def test_a_clients_request_id_never_passes_for_ready_ahead_or_follow(show, fake_qbit) -> None:  # noqa: F811
    """Pre-deploy review: a client could send X-Request-ID "ready-ahead", and its own Play was then recorded as an
    automatic join, which pack_pick lets the account's earlier ask keep the stream over."""
    from app.middleware import SERVICE_REQUEST_IDS
    from app.watch import AUTOMATIC_KINDS

    assert AUTOMATIC_KINDS <= SERVICE_REQUEST_IDS
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    fake_qbit.next_files = _files(EPISODES)
    assert client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True}).status_code == 201
    for spoof in ("ready-ahead", "Ready-Ahead"):
        resp = client.post("/api/torrents/from-result", headers={"X-Request-ID": spoof}, json={
            "provider": release["provider"], "magnet_url": mark_episode(release["magnet_url"], 2, 4),
            "attest_rights": True})
        assert resp.json()["joined"] is True and resp.headers["X-Request-ID"] != spoof
    rows = submissions_for(client.app.state.cs.db, {digest})[digest]
    assert not {r["request_id"].lower() for r in rows} & SERVICE_REQUEST_IDS
    pick = pack_pick(fake_qbit.torrents[digest], rows)
    assert pick is not None and pick.latest == {"admin": 4}  # the account's own Play: it streams episode 4
    ordinary = client.get("/healthz", headers={"X-Request-ID": "abc12345-trace"})
    assert ordinary.headers["X-Request-ID"] == "abc12345-trace"  # other client ids still pass through


# --------------------------------------------------------------------------- resume by opaque id

THEIRS = "d" * 40


@pytest.fixture
def paused_family(authed, fake_qbit, upstream):
    """The administrator's paused download of a film, and a member."""
    from tests.test_releases import _meta
    from tests.test_watch_member_view import FILM, RELEASE, _put

    upstream.routes[FILM] = lambda r: httpx.Response(200, json=_meta("tt1375666", "Inception", "movie", "2010"))
    create(authed)
    rowan = member(authed)
    magnet = f"magnet:?xt=urn:btih:{THEIRS}&dn={RELEASE}"
    assert authed.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).status_code == 201
    _put(fake_qbit, THEIRS, RELEASE, state="stoppedDL")
    return rowan


def _ahead(state, username: str, digest: str, status: str = "primed", kind: str = "movie",
           title_id: str = "tt1375666") -> None:
    with state.db.connect() as conn:
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, "
                     "created_at) VALUES(?, ?, ?, NULL, NULL, ?, ?, ?)",
                     (username, kind, title_id, digest, status, time.time()))


def _ahead_rows(state) -> list[tuple[str, str]]:
    with state.db.connect() as conn:
        return [(r["username"], r["info_hash"]) for r in conn.execute("SELECT * FROM ready_ahead")]


def test_a_members_play_resumes_someones_paused_copy_by_its_opaque_id(authed, paused_family, fake_qbit) -> None:
    from tests.test_watch_member_view import AVAILABILITY as FILM_AVAILABILITY

    row = paused_family.get(FILM_AVAILABILITY).json()["downloads"][0]
    assert row["phase"] == "paused" and row["hash"] == opaque_id(THEIRS)  # no real hash for a paused row now
    assert paused_family.post(f"/api/torrents/{row['hash']}/resume").status_code == 204
    assert fake_qbit.torrents[THEIRS]["state"] == "downloading"
    assert any(c.endswith("/topPrio") for c in fake_qbit.calls)  # what someone asked for goes first


def test_a_fetched_ahead_row_is_opaque_and_its_resume_leaves_the_owners_opening(authed, paused_family,
                                                                                fake_qbit) -> None:
    from tests.test_watch_member_view import AVAILABILITY as FILM_AVAILABILITY

    state = authed.app.state.cs
    _ahead(state, "admin", THEIRS)
    row = paused_family.get(FILM_AVAILABILITY).json()["downloads"][0]
    assert row["ahead"] is True and row["primed"] is True and row["hash"] == opaque_id(THEIRS)
    assert paused_family.post(f"/api/torrents/{row['hash']}/resume").status_code == 204
    assert _ahead_rows(state) == [("admin", THEIRS)]  # the owner's opening stays the owner's
    # The owner's own resume (by real hash, as before) turns it into an ordinary download.
    assert authed.post(f"/api/torrents/{THEIRS}/resume").status_code == 204
    assert _ahead_rows(state) == []


def test_resume_claims_the_opening_before_qbittorrent_resumes_it(authed, paused_family, fake_qbit,
                                                                  monkeypatch) -> None:
    """Day 26 (#154 review): /resume resumed first and claimed after, so ready-ahead's pause could land between the
    two and stop a Play that had just started. Now the row is gone before qBittorrent hears the resume."""
    state = authed.app.state.cs
    _ahead(state, "admin", THEIRS)
    seen: list[list[tuple[str, str]]] = []
    resume = state.qbit.resume

    async def spy(hashes: list[str]) -> None:
        seen.append(_ahead_rows(state))
        await resume(hashes)

    monkeypatch.setattr(state.qbit, "resume", spy)
    assert authed.post(f"/api/torrents/{THEIRS}/resume").status_code == 204
    assert seen == [[]], "claimed before the resume"


def test_removing_a_download_drops_its_ready_ahead_row(authed, paused_family, fake_qbit) -> None:
    """Day 26 (#154 review): the row outlived the torrent by ready-ahead's 120 s missing-grace, so a Get & play
    adding the same release again was tended, and paused, as the old opening."""
    state = authed.app.state.cs
    _ahead(state, "admin", THEIRS)
    assert authed.delete(f"/api/torrents/{THEIRS}").status_code == 204
    assert THEIRS not in fake_qbit.torrents and _ahead_rows(state) == []


def test_resume_by_opaque_id_keeps_the_permission_rules(authed, paused_family, fake_qbit) -> None:
    fake_qbit.torrents[THEIRS].update(progress=1.0, state="pausedUP")
    _fresh(authed)
    # A finished download only shares again: the owner's choice, by hash or by opaque id.
    # Not yours and not there read the same (round-5 security review, tests/test_security_r5_members.py).
    assert paused_family.post(f"/api/torrents/{opaque_id(THEIRS)}/resume").status_code == 404
    assert paused_family.post(f"/api/torrents/{THEIRS}/resume").status_code == 404
    assert paused_family.post(f"/api/torrents/{opaque_id('e' * 40)}/resume").status_code == 404  # not there
    assert paused_family.post("/api/torrents/r123/resume").status_code == 422  # neither a hash nor an id
    assert paused_family.post(f"/api/torrents/{opaque_id(THEIRS).upper()}/resume").status_code == 422
    paused_family.headers.pop("X-CSRF-Token")
    assert paused_family.post(f"/api/torrents/{opaque_id(THEIRS)}/resume").status_code == 403  # CSRF
    assert fake_qbit.torrents[THEIRS]["state"] == "pausedUP"
    assert authed.post(f"/api/torrents/{opaque_id(THEIRS)}/resume").status_code == 204  # the owner may


def test_follow_claims_a_primed_opening_by_its_real_hash_for_a_member(authed, fs, fake_qbit) -> None:  # noqa: F811
    """Follow reads availability as the follower. For a member, an opening someone else fetched ahead now comes
    back with its opaque id, and Follow still resumes and records it by its real hash."""
    fs.title = tf.show([(1, 1, tf.day(0))])
    create(authed)
    rowan = member(authed)
    assert rowan.put(f"/api/follows/{tf.SHOW}", json={"attest_rights": True}).status_code < 300
    digest = "ab" * 20
    fake_qbit.torrents[digest] = {"hash": digest, "name": "Breaking.Bad.S01E01.1080p.WEB-DL-GRP", "progress": 0.05,
                                  "state": "stoppedDL", "content_path": "/downloads/x", "added_on": int(time.time())}
    _ahead(fs.state, "admin", digest, kind="series", title_id=tf.SHOW)
    fs.run()
    assert fake_qbit.torrents[digest]["state"] == "downloading"
    assert tf.grabs(fs.state)[(1, 1)]["info_hash"] == digest
    assert fs.added == []  # claimed, not fetched again


def test_follow_claim_of_a_primed_opening_restarts_the_no_source_clock(authed, fs, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Day 26 review: Follow resumed a primed opening paused for days without /resume, so its first quiet poll read
    "Not available". Its claim now starts NO_SOURCE_AFTER afresh (torrents.note_resumed)."""
    monkeypatch.setattr(torrent_routes, "STARTED", 0.0)
    monkeypatch.setattr(torrent_routes, "_resumed", {})
    fs.title = tf.show([(1, 1, tf.day(0))])
    create(authed)
    rowan = member(authed)
    assert rowan.put(f"/api/follows/{tf.SHOW}", json={"attest_rights": True}).status_code < 300
    digest = "ab" * 20
    days_ago = int(time.time()) - 3 * 86400
    fake_qbit.torrents[digest] = {"hash": digest, "name": "Breaking.Bad.S01E01.1080p.WEB-DL-GRP", "progress": 0.05,
                                  "state": "stoppedDL", "content_path": "/downloads/x", "added_on": days_ago}
    _ahead(fs.state, "admin", digest, kind="series", title_id=tf.SHOW)
    fs.run()
    assert fake_qbit.torrents[digest]["state"] == "downloading"
    quiet = {"hash": digest.upper(), "state": "stalledDL", "progress": 0.05, "downloaded": 10**6, "num_seeds": 0,
             "num_leechs": 0, "num_complete": 0, "added_on": days_ago, "last_activity": days_ago}
    assert not torrent_routes.is_stuck(quiet, time.time())
    assert torrent_routes.is_stuck(quiet, time.time() + torrent_routes.NO_SOURCE_AFTER + 5)


# --------------------------------------------------------------------------- per-episode streams of a whole pack


def test_a_whole_pack_says_what_play_on_each_episode_plays(show, fake_qbit, media_root) -> None:  # noqa: F811
    """Someone downloads season 2 whole: episode 1 is done, episode 2 is being fetched, 3 and 4 not yet. Play on
    episode 1 plays it from disk, on episode 2 the file being fetched, and 3 and 4 have no stream yet; before,
    every episode's Play started episode 2."""
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    plain = release["magnet_url"].split("&x.ep=")[0]
    assert client.post("/api/torrents/magnet", json={"magnet": plain, "attest_rights": True}).status_code == 201
    fake_qbit.torrents[digest].update(state="downloading", progress=0.4, dlspeed=10**7)
    files = _files([*EPISODES, "Crown.of.Embers.S02E04.sample.mkv"])
    files[0]["progress"] = 1.0
    files[1]["progress"] = 0.5
    fake_qbit.files[digest] = files
    (media_root / PACK).mkdir()
    for name in EPISODES[:2]:
        (media_root / PACK / name).write_bytes(MKV)
    create(client)
    rowan = member(client)
    _fresh(client)
    row = rowan.get(AVAILABILITY).json()["downloads"][0]
    assert (row["seasons"], row["episodes"]) == ([2], [])  # the whole season, as before
    assert row["stream"]["media"]["rel_path"] == "Crown of Embers · S2 · E2"  # the file being fetched now (named)
    per = {e["episode"]: e for e in row["stream"]["episodes"]}
    assert sorted(per) == [1, 2, 3, 4] and {e["season"] for e in per.values()} == {2}  # no sample
    assert per[1]["ready"] is True and per[1]["media"]["rel_path"] == "Crown of Embers · S2 · E1"
    assert per[1]["fraction"] == 1.0
    assert per[2]["media"] == row["stream"]["media"] and "episodes" not in per[2]
    assert per[3] == {"season": 2, "episode": 3, "ready": False} and "media" not in per[4]
    assert fake_qbit.priorities == []  # reading it changes nothing


def test_a_single_episode_download_has_no_per_episode_list(show, fake_qbit, media_root) -> None:  # noqa: F811
    client = show.client
    digest = "f" * 40
    name = "Crown.of.Embers.S02E03.1080p.WEB-DL-GRP"
    assert client.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{digest}&dn={name}",
                                                     "attest_rights": True}).status_code == 201
    _torrent(fake_qbit, digest, state="downloading")
    fake_qbit.torrents[digest].update(name=name, content_path=f"/downloads/{name}", progress=0.2)
    fake_qbit.files[digest] = [{"index": 0, "name": f"{name}/{name}.mkv", "size": 3000, "progress": 0.2,
                                "priority": 1}]
    (media_root / name).mkdir()
    (media_root / name / f"{name}.mkv").write_bytes(MKV)
    _fresh(client)
    row = client.get(AVAILABILITY).json()["downloads"][0]
    assert row["episodes"] == [3] and row["stream"]["ready"] is True and "episodes" not in row["stream"]
