"""Get & play one episode out of a local season pack (docs/GET-AND-PLAY.md).

An episode the local index only had inside a season pack waited for the public sources, because Play needs a
single-episode file. Now the pack is offered for that episode, added with only that episode's file wanted once
qBittorrent has the file list, and its Play streams that file. A fake qBittorrent; nothing is downloaded."""

from __future__ import annotations

import asyncio
import functools
import time
from typing import Any

import httpx
import pytest

from app.watch import (
    PackPick,
    episode_file,
    file_episodes,
    mark_episode,
    marked_episode,
    pack_pick,
    select_pack_files,
    select_when_ready,
    start_selection,
)
from tests.conftest import FakeQbit
from tests.test_accounts import create, member
from tests.test_local_index import net  # noqa: F401 - the local-index fixture
from tests.test_releases import _meta

PACK = "Crown.of.Embers.S02.1080p.BluRay.x264-GRP"
SHOW = "v3-cinemeta.strem.io/meta/series/tt8100006.json"
EPISODES = [{"season": 2, "episode": e, "title": f"Episode {e}", "released": "2012-04-01T00:00:00.000Z"}
            for e in (1, 2, 3)]
RELEASES = "/api/entertainment/releases/series/tt8100006"
AVAILABILITY = "/api/entertainment/availability/series/tt8100006"
QBIT_ONLY = {"/api/v2/torrents/files", "/api/v2/torrents/properties", "/api/v2/torrents/pieceStates",
             "/api/v2/torrents/filePrio", "/api/v2/torrents/toggleFirstLastPiecePrio"}


class PackQbit(FakeQbit):
    """FakeQbit plus the file list, file priorities and piece map of a torrent."""

    def __init__(self) -> None:
        super().__init__()
        self.files: dict[str, list[dict[str, Any]]] = {}
        self.priorities: list[tuple[str, list[int], int]] = []
        self.toggled: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path not in QBIT_ONLY:
            return super().handler(request)
        if f"SID={self.sid}" not in request.headers.get("cookie", ""):
            return httpx.Response(403)
        form = dict(httpx.QueryParams(request.content.decode())) if request.method == "POST" else {}
        if path.endswith("/files"):
            return httpx.Response(200, json=self.files.get(request.url.params["hash"], []))
        if path.endswith("/properties"):
            return httpx.Response(200, json={"piece_size": 16384})
        if path.endswith("/pieceStates"):
            return httpx.Response(200, json=[2] * 8)
        if path.endswith("/filePrio"):
            ids, priority = [int(i) for i in form["id"].split("|")], int(form["priority"])
            self.priorities.append((form["hash"], ids, priority))
            for f in self.files.get(form["hash"], []):
                if f["index"] in ids:
                    f["priority"] = priority
            return httpx.Response(200)
        self.toggled.append(form["hashes"])
        if form["hashes"] in self.torrents:  # a toggle, as in qBittorrent
            torrent = self.torrents[form["hashes"]]
            torrent["f_l_piece_prio"] = not torrent.get("f_l_piece_prio")
        return httpx.Response(200)


@pytest.fixture
def fake_qbit() -> PackQbit:
    return PackQbit()


@pytest.fixture
def show(net, upstream):  # noqa: F811 - the imported fixture
    upstream.routes[SHOW] = lambda r: httpx.Response(200, json=_meta("tt8100006", "Crown of Embers", "series",
                                                                     "2011–2019", videos=EPISODES))
    net.local = [(PACK, 30, "5000")]  # the local index has season 2 only as a pack
    return net


def _pack_choice(data: dict[str, Any]) -> dict[str, Any]:
    return next(r for c in data["choices"] for r in [c["release"], *c["alternates"]] if r.get("pack"))


def _files(names: list[str], size: int = 3000) -> list[dict[str, Any]]:
    return [{"index": i, "name": f"{PACK}/{n}", "size": 100 if "sample" in n else size, "progress": 0.0,
             "priority": 1} for i, n in enumerate(names)]


def _torrent(fake: PackQbit, digest: str, *, state: str = "metaDL", added: float | None = None) -> None:
    fake.torrents[digest] = {
        "hash": digest, "name": PACK, "state": state, "progress": 0.0, "added_on": int(added or time.time()),
        "save_path": "/downloads", "content_path": f"/downloads/{PACK}", "size": 0, "dlspeed": 0,
        "f_l_piece_prio": False,
    }


def _fresh(client) -> None:
    client.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]  # its one-second read cache


def test_episode_names_in_pack_files() -> None:
    assert file_episodes("Show.S02E03.1080p.mkv") == (2, {3})
    assert file_episodes("show s2e3 720p.mkv") == (2, {3})
    assert file_episodes("Show.S02E03E04.mkv") == (2, {3, 4})
    assert file_episodes("Show.S02E03-05.mkv") == (2, {3, 4, 5})
    assert file_episodes("Show - 2x03 - Title.mkv") == (2, {3})
    assert file_episodes("Show.1x02-1x03.avi") == (1, {2, 3})
    assert file_episodes("Season 2/E03 - The Title.mkv") == (2, {3})
    assert file_episodes("Show.2012.1080p.DDP5.1x264.mkv") == (None, set())  # a codec, not an episode
    assert file_episodes("Show.1920x1080.mkv") == (None, set())
    files = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E03.sample.mkv", "Crown.of.Embers.S02E03.mkv",
                    "Crown.of.Embers.S02E30.mkv", "info.nfo"])
    assert episode_file(files, 2, 3)["index"] == 2  # the episode, not its sample or E30
    assert episode_file(files, 2, 2) is None and episode_file(files, 1, 3) is None
    # Forms seen in the local index's own season packs (docs/GET-AND-PLAY.md "Validation").
    assert file_episodes("Walker, Texas Ranger s03ep22.avi") == (3, {22})
    assert file_episodes("[A-Kei] Shingeki no Kyojin S3 - 13 [v2][720p][x264][767EC713].mp4") == (3, {13})
    assert file_episodes("Otome_Game_Sekai_S2_[06].mkv") == (2, {6})
    assert file_episodes("S01OP02-Bursty Greedy Spider.mkv") == (None, set())  # an opening song, not episode 2
    bare = _files([f"[EMBER] Tasokare Hotel - {n:02d}.mkv" for n in (1, 2, 3, 4)] + ["NCOP.mkv"])
    assert episode_file(bare, 1, 3)["index"] == 2 and episode_file(bare, 1, 5) is None
    absolute = _files([f"{n} Yasak Elma.avi" for n in (112, 113, 114)])
    assert episode_file(absolute, 3, 12) is None and episode_file(absolute, 3, 113) is None  # not this season's


def test_marked_magnets_round_trip() -> None:
    link = mark_episode("magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Pack", 2, 3)
    assert link.endswith("&x.ep=S02E03") and marked_episode(link) == (2, 3)
    assert marked_episode(mark_episode(link, 2, 5)) == (2, 5)  # one mark, replaced
    assert marked_episode("magnet:?xt=urn:btih:" + "a" * 40) is None
    assert start_selection(None, "a" * 40, "magnet:?xt=urn:btih:" + "a" * 40) is None  # ordinary: nothing started


def test_what_was_asked_of_a_pack() -> None:
    link = "magnet:?xt=urn:btih:" + "a" * 40

    def row(at: float, kind: str, episode: int | None, user: str = "rowan") -> dict[str, Any]:
        return {"created_at": at, "kind": kind, "username": user,
                "source": mark_episode(link, 2, episode) if episode else link}

    raw = {"added_on": 1000}
    assert pack_pick(raw, [row(1001, "provider-magnet", None)]) is None  # an ordinary pack download
    pick = pack_pick(raw, [row(10, "provider-magnet", None), row(1001, "provider-magnet", 3),
                           row(1002, "ready-ahead", 4), row(1003, "joined", 5, "sister")])
    assert pick is not None and (pick.season, pick.episodes, pick.only) == (2, [3, 4, 5], True)  # row 10: older add
    assert pick.latest == {"rowan": 3, "sister": 5}  # ready-ahead's next episode doesn't take member B's stream
    whole = pack_pick(raw, [row(1001, "provider-magnet", 3), row(1002, "joined", None, "sister")])
    assert whole is not None and whole.created and whole.whole and not whole.only  # member S wants the season
    joined = pack_pick(raw, [row(1001, "provider-magnet", None, "admin"), row(1002, "joined", 3)])
    assert joined is not None and not joined.created and not joined.only


def test_a_local_season_pack_is_offered_for_its_episode_without_waiting_on_public_sources(show) -> None:
    show.public_delay = 8.0  # a public source that would hold the answer for 8 s
    started = time.monotonic()
    data = show.client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 1.5}).json()
    assert time.monotonic() - started < 3
    release = _pack_choice(data)
    assert release["kind"] == "episode" and release["episodes"] == [3] and release["torrent_url"] is None
    assert marked_episode(release["magnet_url"]) == (2, 3)
    assert release["member_label"].endswith("From the season 2 pack")
    assert release["size_bytes"] == 2 * 2**30 // 3 and release["pack"]["size_bytes"] == 2 * 2**30
    assert data["packs"][0]["release"]["magnet_url"].find("x.ep") == -1  # the pack itself stays the whole pack
    # A whole-season lookup offers the pack as a pack, never as an episode.
    season = show.client.get(RELEASES, params={"season": 2, "wait": 5}).json()
    assert not any(r.get("pack") for c in season["choices"] for r in [c["release"], *c["alternates"]])


def test_get_and_play_fetches_and_streams_only_that_episodes_file(show, fake_qbit, media_root) -> None:
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    added = client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True})
    assert added.status_code == 201 and added.json()["info_hash"] == digest
    _torrent(fake_qbit, digest)

    # No file list yet: it stands for episode 3 only and nothing is selected or streamed.
    row = client.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    assert (row["phase"], row["season"], row["episodes"], row["stream"]) == ("preparing", 2, [3], None)
    assert fake_qbit.priorities == []

    fake_qbit.files[digest] = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E02.mkv",
                                      "Crown.of.Embers.S02E03.mkv", "Crown.of.Embers.S02E03.sample.mkv", "GRP.nfo"])
    fake_qbit.torrents[digest].update(state="downloading", dlspeed=10**7)
    (media_root / PACK).mkdir()
    (media_root / PACK / "Crown.of.Embers.S02E03.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 2996)
    _fresh(client)
    body = client.get(AVAILABILITY, params={"hashes": digest}).json()
    row = body["downloads"][0]
    assert fake_qbit.priorities == [(digest, [0, 1, 3, 4], 0)]  # everything but episode 3 is skipped
    assert fake_qbit.toggled == [digest]  # first and last pieces first, as a single-file Play
    assert row["episodes"] == [3] and row["stream"]["ready"] is True
    assert row["stream"]["media"]["rel_path"] == f"{PACK}/Crown.of.Embers.S02E03.mkv"
    assert next(e for e in body["episodes"] if e["episode"] == 1)["status"] == "missing"  # not coming
    assert next(e for e in body["episodes"] if e["episode"] == 3)["status"] == "downloading"

    # Asked again: the selection is sent once, not on every poll.
    _fresh(client)
    client.get(AVAILABILITY, params={"hashes": digest})
    assert len(fake_qbit.priorities) == 1

    # Episode 2 out of the same pack: joined, and its file is wanted too; this account's Play now streams it.
    other = mark_episode(release["magnet_url"], 2, 2)
    assert client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": other, "attest_rights": True}).json()["joined"] is True
    (media_root / PACK / "Crown.of.Embers.S02E02.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 2996)
    _fresh(client)
    row = client.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    assert fake_qbit.priorities[-1] == (digest, [1], 1)
    assert row["episodes"] == [2] and row["stream"]["media"]["rel_path"].endswith("S02E02.mkv")


def test_a_pack_without_the_episode_says_so_and_stops(show, fake_qbit) -> None:
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True})
    _torrent(fake_qbit, digest, state="downloading")
    fake_qbit.files[digest] = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E02.mkv"])
    row = client.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    # Play reads the error phase, cancels this copy and starts the next one; no wrong episode is offered.
    assert (row["phase"], row["label"], row["stream"]) == ("error", "This copy doesn’t include this episode", None)
    assert fake_qbit.priorities == [] and fake_qbit.torrents[digest]["state"] == "stoppedDL"


def test_the_selection_can_be_applied_as_soon_as_the_file_list_arrives(show, fake_qbit) -> None:
    """select_when_ready: for packs nobody is polling (ready-ahead, Follow), started right after the add."""
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True})
    _torrent(fake_qbit, digest)
    state = client.app.state.cs
    run = functools.partial(select_when_ready, state, digest, timeout=0.3, interval=0.1)
    assert client.portal.call(run) is False and fake_qbit.priorities == []  # still no file list
    fake_qbit.files[digest] = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E03.mkv"])
    _fresh(client)
    assert client.portal.call(run) is True and fake_qbit.priorities == [(digest, [0], 0)]


def test_joining_someones_whole_pack_keeps_every_file_and_streams_the_asked_episode(show, fake_qbit, media_root):
    """A pack someone downloads in full: Get & play of one episode joins it, never unticks the rest, and its Play
    streams the asked episode rather than the first unfinished file (episode 1)."""
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    plain = release["magnet_url"].split("&x.ep=")[0]
    assert client.post("/api/torrents/magnet", json={"magnet": plain, "attest_rights": True}).status_code == 201
    _torrent(fake_qbit, digest, state="downloading", added=time.time() - 60)
    fake_qbit.files[digest] = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E02.mkv",
                                      "Crown.of.Embers.S02E03.mkv"])
    create(client)
    rowan = member(client)
    joined = rowan.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True})
    assert joined.json()["joined"] is True
    (media_root / PACK).mkdir()
    (media_root / PACK / "Crown.of.Embers.S02E03.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 2996)
    _fresh(client)
    row = rowan.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    # Someone's whole season stays whole; only the asked episode jumps the sequential queue (round 4).
    assert fake_qbit.priorities == [(digest, [2], 7)] and fake_qbit.toggled == []
    assert row["hash"] == digest and row["episodes"] == [3]
    assert row["stream"]["media"]["rel_path"] == "Crown of Embers · S2 · E3"  # a member's: named (round-5 security)
    # The administrator's view of the same pack: the whole season, as before.
    _fresh(client)
    admin_row = client.get(AVAILABILITY).json()["downloads"][0]
    assert admin_row["episodes"] == [] and admin_row["seasons"] == [2]


def _get_and_play(client, fake_qbit, episode: int = 3, *, added: float | None = None) -> tuple[dict[str, Any], str]:
    """A Get & play of one episode out of the local pack, with its file list in qBittorrent."""
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": mark_episode(release["magnet_url"], 2, episode),
        "attest_rights": True})
    _torrent(fake_qbit, digest, state="downloading", added=added)
    fake_qbit.files[digest] = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E02.mkv",
                                      "Crown.of.Embers.S02E03.mkv", "GRP.nfo"])
    return release, digest


def _finish(fake_qbit, digest: str) -> None:
    """qBittorrent counts wanted files only: a pack cut down to one episode reads 100% once that file is done."""
    fake_qbit.torrents[digest].update(progress=1.0, state="stalledUP")
    for f in fake_qbit.files[digest]:
        if f["priority"]:
            f["progress"] = 1.0


def test_a_second_episode_out_of_a_finished_cut_down_pack_is_selected(show, fake_qbit) -> None:
    """Pre-deploy review: once episode 3 was done the pack read 100%, so Play on episode 2 joined it, the join was
    recorded, and nothing ever ticked episode 2's file: Play waited for ever."""
    client = show.client
    release, digest = _get_and_play(client, fake_qbit)
    client.get(AVAILABILITY, params={"hashes": digest})
    assert fake_qbit.priorities == [(digest, [0, 1, 3], 0)]
    _finish(fake_qbit, digest)
    _fresh(client)
    row = client.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    assert len(fake_qbit.priorities) == 1 and row["phase"] in {"ready", "finishing"}  # done as asked
    lists = fake_qbit.calls.count("/api/v2/torrents/files")
    _fresh(client)
    client.get(AVAILABILITY, params={"hashes": digest})
    assert fake_qbit.calls.count("/api/v2/torrents/files") == lists  # all sent: no file list on every poll

    assert client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": mark_episode(release["magnet_url"], 2, 2),
        "attest_rights": True}).json()["joined"] is True
    _fresh(client)
    row = client.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    assert fake_qbit.priorities[-1] == (digest, [1], 1)  # episode 2 is fetched now
    assert (row["phase"], row["episodes"]) == ("downloading", [2])  # not "ready" for an episode not yet here


def test_ready_ahead_join_of_a_finished_cut_down_pack_selects_its_episode(show, fake_qbit) -> None:
    """select_when_ready gave up on any download at 100%, so ready-ahead's join for the next episode of a
    cut-down pack was recorded but never selected."""
    client = show.client
    release, digest = _get_and_play(client, fake_qbit)
    client.get(AVAILABILITY, params={"hashes": digest})
    _finish(fake_qbit, digest)
    state = client.app.state.cs
    from app.routers.torrents import record_submission

    record_submission(state, "admin", "joined", mark_episode(release["magnet_url"], 2, 2), digest, PACK,
                      release["provider"], None, "ready-ahead")
    _fresh(client)
    run = functools.partial(select_when_ready, state, digest, timeout=0.3, interval=0.1)
    assert client.portal.call(run) is True
    assert fake_qbit.priorities[-1] == (digest, [1], 1)
    # Nothing asked of a finished download: done at once, as before.
    fake_qbit.torrents["b" * 40] = {**fake_qbit.torrents[digest], "hash": "b" * 40}
    _fresh(client)
    assert client.portal.call(functools.partial(select_when_ready, state, "b" * 40, timeout=5, interval=0.1))


def test_a_pack_removed_and_added_again_is_selected_again(show, fake_qbit) -> None:
    """Pre-deploy review: the sent selection was remembered by hash alone, so after Play cancelled a losing pack, a
    later Get & play of the same pack and episode sent nothing and qBittorrent fetched the whole season."""
    client = show.client
    release, digest = _get_and_play(client, fake_qbit, added=time.time() - 60)
    client.get(AVAILABILITY, params={"hashes": digest})
    assert fake_qbit.priorities == [(digest, [0, 1, 3], 0)]
    assert client.post(f"/api/torrents/{digest}/cancel").status_code < 300  # Play drops it: removed with its data
    assert digest not in fake_qbit.torrents
    _get_and_play(client, fake_qbit, added=time.time() - 30)  # the same pack and episode, added again
    _fresh(client)
    client.get(AVAILABILITY, params={"hashes": digest})
    assert fake_qbit.priorities[-1] == (digest, [0, 1, 3], 0)  # every other file skipped again
    assert len(fake_qbit.priorities) == 2 and fake_qbit.toggled == [digest, digest]


def test_two_selectors_at_once_switch_first_and_last_pieces_on_once(show, fake_qbit) -> None:
    """Play's poll, ready-ahead and Follow can select the same pack at once from the same torrent read: two
    toggles turned "first and last pieces first" back off."""
    client = show.client
    _, digest = _get_and_play(client, fake_qbit)
    state = client.app.state.cs
    raw = dict(fake_qbit.torrents[digest])  # both read before either selected

    async def both() -> None:
        three = PackPick(season=2, episodes=[3], latest={}, created=True, whole=False)
        three_two = PackPick(season=2, episodes=[3, 2], latest={}, created=True, whole=False)
        await asyncio.gather(select_pack_files(state, raw, three), select_pack_files(state, raw, three),
                             select_pack_files(state, raw, three_two))

    client.portal.call(both)
    assert fake_qbit.toggled == [digest] and fake_qbit.torrents[digest]["f_l_piece_prio"] is True
    assert fake_qbit.priorities == [(digest, [0, 1, 3], 0), (digest, [1], 1)]  # each change sent once


def test_a_finished_pack_episode_stays_in_the_library_while_the_pack_fetches_another(show, fake_qbit, media_root):
    """Round 4: episode 1 out of a cut-down pack was watched, then Play asked the same pack for episode 2. qBittorrent
    then calls the pack unfinished, and unfinished_local hid episode 1 (and its resume point) from the library until
    the whole pack was done. A file qBittorrent reports complete now stays; the one still downloading doesn't."""
    client = show.client
    release, digest = _get_and_play(client, fake_qbit, episode=1)
    (media_root / PACK).mkdir()
    for n in (1, 2):
        (media_root / PACK / f"Crown.of.Embers.S02E0{n}.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 2996)
    row = client.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    first = row["stream"]["media"]  # indexed while it streamed
    assert first["rel_path"].endswith("S02E01.mkv")
    assert client.put(f"/api/playback/{first['id']}", json={"position": 1200, "duration": 3000}).status_code == 204
    _finish(fake_qbit, digest)
    assert client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": mark_episode(release["magnet_url"], 2, 2),
        "attest_rights": True}).json()["joined"] is True
    _fresh(client)
    client.get(AVAILABILITY, params={"hashes": digest})  # episode 2's file is turned on
    assert fake_qbit.priorities[-1] == (digest, [1], 1)
    fake_qbit.torrents[digest].update(progress=0.5, state="downloading")  # qBittorrent now counts episode 2
    _fresh(client)
    body = client.get(AVAILABILITY, params={"hashes": digest}).json()
    local = {m["media"]["rel_path"]: m for m in body["local"]}
    assert f"{PACK}/Crown.of.Embers.S02E01.mkv" in local  # still playable from the library
    assert local[f"{PACK}/Crown.of.Embers.S02E01.mkv"]["position"] == 1200  # and resumable
    assert f"{PACK}/Crown.of.Embers.S02E02.mkv" not in local  # still downloading: not a library episode yet
    assert next(e for e in body["episodes"] if e["episode"] == 1)["status"] != "missing"
    row = body["downloads"][0]
    assert row["episodes"] == [2] and row["stream"]["media"]["rel_path"].endswith("S02E02.mkv")


def test_a_later_episode_in_someones_whole_pack_jumps_the_queue_unless_another_file_is_playing(show, fake_qbit):
    """Round 4: sequential download fetched episodes 1 and 2 of someone's season download before the episode 3 a member
    pressed Play on. The asked file now goes to qBittorrent's top priority; never while someone plays another
    unfinished file of that pack through the gate (they would share its bandwidth), and then once they stop."""
    from app import partial

    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    plain = release["magnet_url"].split("&x.ep=")[0]
    assert client.post("/api/torrents/magnet", json={"magnet": plain, "attest_rights": True}).status_code == 201
    _torrent(fake_qbit, digest, state="downloading", added=time.time() - 60)
    fake_qbit.files[digest] = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E02.mkv",
                                      "Crown.of.Embers.S02E03.mkv"])
    fake_qbit.files[digest][0]["progress"] = 0.3  # the owner's sequential download is on episode 1
    gate = partial.gate_for(client.app.state.cs)
    gate._reading[f"{digest}:0"] = 1  # and the owner is watching it right now
    create(client)
    rowan = member(client)
    rowan.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True})
    _fresh(client)
    row = rowan.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    assert fake_qbit.priorities == [] and row["episodes"] == [3]  # not while episode 1 plays
    gate._reading.clear()  # that playback ended
    _fresh(client)
    rowan.get(AVAILABILITY, params={"hashes": digest})
    assert fake_qbit.priorities == [(digest, [2], 7)]  # episode 3 first; 1 and 2 follow
    assert [f["priority"] for f in fake_qbit.files[digest]] == [1, 1, 7]  # nothing cut down
    _fresh(client)
    rowan.get(AVAILABILITY, params={"hashes": digest})
    assert len(fake_qbit.priorities) == 1  # sent once


def _raise_episode_3(client, fake_qbit) -> tuple[str, Any]:
    """Someone else's whole season download, the member's Play on episode 3 of it, and that file raised."""
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    plain = release["magnet_url"].split("&x.ep=")[0]
    assert client.post("/api/torrents/magnet", json={"magnet": plain, "attest_rights": True}).status_code == 201
    _torrent(fake_qbit, digest, state="downloading", added=time.time() - 60)
    fake_qbit.files[digest] = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E02.mkv",
                                      "Crown.of.Embers.S02E03.mkv"])
    fake_qbit.files[digest][0]["progress"] = 0.3
    create(client)
    rowan = member(client)
    rowan.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True})
    return digest, rowan


def test_a_raised_episode_is_lowered_when_someone_starts_playing_another_file_and_when_it_finishes(
        show, fake_qbit, tmp_path) -> None:
    """Review of round 4: the busy check ran only when the raise was sent, so someone who started watching episode 1
    afterwards shared its bandwidth with an episode-3 file left at priority 7, and nothing ever lowered it."""
    from app import partial

    client = show.client
    digest, rowan = _raise_episode_3(client, fake_qbit)
    _fresh(client)
    rowan.get(AVAILABILITY, params={"hashes": digest})
    assert fake_qbit.priorities == [(digest, [2], 7)]
    state = client.app.state.cs
    gate = partial.gate_for(state)
    pf = partial.PartialFile(digest, 0, tmp_path / "e01.mkv", 3000, 0, 1024)

    async def open_read() -> None:  # what a read opening through the gate does, without a real ffmpeg
        from app import watch

        gate._open(pf)
        await asyncio.gather(*list(watch._lowering))

    client.portal.call(open_read)  # the owner starts watching episode 1
    assert fake_qbit.priorities[-1] == (digest, [2], 1)  # back to normal at once
    _fresh(client)
    rowan.get(AVAILABILITY, params={"hashes": digest})
    assert len(fake_qbit.priorities) == 2  # not raised again while episode 1 plays
    gate._reading.clear()  # that playback ended
    _fresh(client)
    rowan.get(AVAILABILITY, params={"hashes": digest})
    assert fake_qbit.priorities[-1] == (digest, [2], 7)  # raised again
    fake_qbit.files[digest][2]["progress"] = 1.0  # episode 3 is in
    _fresh(client)
    rowan.get(AVAILABILITY, params={"hashes": digest})
    assert fake_qbit.priorities[-1] == (digest, [2], 1)  # nothing stays at the top priority
    assert [f["priority"] for f in fake_qbit.files[digest]] == [1, 1, 1]


def test_ready_ahead_fetching_an_episode_of_someones_pack_does_not_jump_its_queue(show, fake_qbit) -> None:
    """Only an episode a person pressed Play on is raised: ready-ahead and Follow fetch ahead, nobody waits on it."""
    client = show.client
    digest, rowan = _raise_episode_3(client, fake_qbit)
    with client.app.state.cs.db.connect() as conn:  # the member's join was ready-ahead's
        conn.execute("UPDATE submissions SET request_id='ready-ahead' WHERE username='rowan'")
    _fresh(client)
    row = rowan.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    assert row["episodes"] == [3] and (digest, [2], 7) not in fake_qbit.priorities
    assert [f["priority"] for f in fake_qbit.files[digest]] == [1, 1, 1]


def test_the_gate_knows_which_files_are_being_played(tmp_path) -> None:
    """What the queue jump above asks: a read through the gate counts while it is open, and only then."""
    from app.partial import HAVE, Gate, PartialFile, Pieces

    class Missing:
        async def piece_states(self, _hash: str) -> list[int]:
            return [HAVE, 0]  # the second piece never arrives: the read stays open, like a playing ffmpeg

    path = tmp_path / "e01.mkv"
    path.write_bytes(b"\0" * 2048)

    async def scenario() -> None:
        gate = Gate(Pieces(Missing()))
        url = await gate.url(PartialFile("a" * 40, 4, path, 2048, 0, 1024))
        assert gate.reading("a" * 40) == set()
        async with httpx.AsyncClient() as client, client.stream("GET", url, timeout=10) as response:
            await response.aiter_bytes().__anext__()
            assert gate.reading("a" * 40) == {4} and gate.reading("b" * 40) == set()
        for _ in range(50):
            if not gate.reading("a" * 40):
                break
            await asyncio.sleep(0.05)
        assert gate.reading("a" * 40) == set()  # closed: no longer playing
        await gate.close()

    asyncio.run(scenario())
