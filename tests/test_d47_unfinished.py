"""Day 47 PR B (docs/PLAY-NOW.md "Day 47: an unfinished copy isn't yours yet"): a copy that never finished downloading
stops counting as in your library: the Library leaves it out, the title page doesn't list it as here (it names its
episodes in ``unfinished`` so the page can say why Play gets it again), and "already in the library" says no.

Live, 12-26 (read-only): 16 files mostly unwritten, held by no download, still listed as ready. Few allocated blocks
alone never hides a file (a network share or FUSE disk can report few or none for a whole file): it takes both proofs
from Library health's current verdict, its read failed (unreadable/bad) and that same check found it mostly unwritten
(the day-31 ``not_downloaded`` mark). The safety net: more than RECHECK_CAP_FILES such files that are also over
RECHECK_CAP_SHARE of the library's videos hide nothing.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from app import health, watch
from app.entertainment import Episode, Title
from app.follow import FollowService
from app.routers import entertainment, library
from app.routers.entertainment import _in_library
from app.watch import local_matches, owned_copies, target_for
from tests.test_d47_play_from_disk import OLD_ISSUES, _verdict, finished  # noqa: F401 - fixture
from tests.test_health import FOUR_K, HD, _files
from tests.test_transcode import mkv_client  # noqa: F401 - fixture

SHOW = Title(id="tt8100001", kind="series", title="Show", episodes=[Episode(season=1, episode=1, title="Pilot")])


def _unfinished(client: Any, ids: Any = None) -> set[int]:
    with client.app.state.cs.db.connect() as conn:
        return health.unfinished(conn, ids)


def _listed(client: Any) -> set[int]:
    """Media ids on the Library's cards (a fresh read: the per-account build is dropped first)."""
    setattr(client.app.state.cs, library.LIBRARY_BUILDS, None)
    r = client.get("/api/library")
    assert r.status_code == 200, r.status_code
    return {int(f["media"]["id"]) for item in r.json()["items"] for f in item.get("files") or []}


def test_both_proofs_make_a_copy_unfinished(finished) -> None:  # noqa: F811 - fixture
    client, mid = finished
    assert _unfinished(client) == set(), "never checked"
    _verdict(client, mid, OLD_ISSUES)
    assert _unfinished(client) == set(), "a failed read alone (the 34004 verdict) is no proof it never finished"
    _verdict(client, mid, [], flagged=True)
    assert _unfinished(client) == set(), "the mark on an ok verdict: few blocks alone (a share) hides nothing"
    _verdict(client, mid, OLD_ISSUES, flagged=True)
    assert _unfinished(client) == {mid}
    assert _unfinished(client, [mid]) == {mid}
    assert _unfinished(client, []) == set()
    assert _unfinished(client, [*range(10_000, 12_000), mid]) == {mid}, "over SQLite's 999 bound variables: chunked"
    _verdict(client, mid, [], unreadable=True, flagged=True)
    assert _unfinished(client) == {mid}, "unreadable + mark counts too"


def test_a_verdict_on_an_older_version_of_the_file_is_no_proof(finished) -> None:  # noqa: F811 - fixture
    client, mid = finished
    state = client.app.state.cs
    db = state.db
    (Path(state.settings.downloads_dir) / "Music" / "track.mp3").unlink()  # the fixture's one non-video file
    state.indexer.scan()
    with db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (mid,)).fetchone()
    health.store(db, mid, row["rel_path"], row["size"], row["mtime"] - 60,
                 {**health._result(OLD_ISSUES), "not_downloaded": True})
    assert _unfinished(client) == set(), "the file changed since (it may have finished): its old verdict says nothing"


def test_the_safety_net_hides_nothing_when_too_many_look_unfinished(finished, monkeypatch, caplog) -> None:  # noqa: F811 - fixture
    client, mid = finished
    _verdict(client, mid, OLD_ISSUES, flagged=True)
    monkeypatch.setattr(health, "RECHECK_CAP_FILES", 0)  # 1 file of 1 video: over both caps
    monkeypatch.setattr(health, "_NET_SAID", [-1e9])
    with caplog.at_level(logging.WARNING, logger=health.log.name):
        assert _unfinished(client) == set()
        assert _unfinished(client, [mid]) == set()
    assert sum("unfinished copies not hidden" in r.getMessage() for r in caplog.records) == 1, "one line in 10 min"
    monkeypatch.setattr(health, "RECHECK_CAP_SHARE", 1.0)  # over the file count, not over the share: they count
    assert _unfinished(client) == {mid}


def test_the_title_page_and_already_have_it_stop_counting_an_unfinished_copy(finished) -> None:  # noqa: F811 - fixture
    client, mid = finished
    state = client.app.state.cs
    db = state.db

    def have_it() -> bool:
        return client.portal.call(_in_library, state, SHOW, 1, 1, "admin")

    assert [m["media"]["id"] for m in local_matches(db, SHOW, target_for(SHOW), "admin")] == [mid]
    assert have_it()
    _verdict(client, mid, OLD_ISSUES)
    assert have_it(), "one proof: still yours (Play's own rule decides at the press)"
    _verdict(client, mid, OLD_ISSUES, flagged=True)
    gone: list[dict[str, Any]] = []
    assert local_matches(db, SHOW, target_for(SHOW), "admin", unfinished=gone) == []
    assert gone == [{"season": 1, "episodes": [1]}], "the page names the episode, never the file"
    assert local_matches(db, SHOW, target_for(SHOW), "admin") == [], "callers without the list: left out the same"
    assert not have_it(), "Get & play's greedy layer fetches it again"


def test_the_library_leaves_an_unfinished_copy_out_unless_a_download_still_holds_it(finished, monkeypatch) -> None:  # noqa: F811 - fixture
    client, mid = finished
    state = client.app.state.cs
    assert mid in _listed(client)
    _verdict(client, mid, OLD_ISSUES)
    assert mid in _listed(client), "one proof: listed as before"
    _verdict(client, mid, OLD_ISSUES, flagged=True)
    assert mid not in _listed(client), "before: listed as ready, a card Play couldn't play"
    coming = {"hash": "a" * 40, "name": "Show.S01E01.1080p.WEB.H264-GRP.mkv", "progress": 0.4, "state": "downloading",
              "content_path": f"{state.settings.qbit_save_path}/Show.S01E01.1080p.WEB.H264-GRP.mkv"}

    async def torrents(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return [coming]

    async def files(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return [{"name": coming["name"], "progress": 0.4, "size": 9 << 20, "priority": 1}]

    monkeypatch.setattr(state.qbit, "torrents", torrents)
    monkeypatch.setattr(state.qbit, "files", files)
    setattr(state, library.LIBRARY_BUILDS, None)
    body = client.get("/api/library").json()
    files = {int(f["media"]["id"]) for item in body["items"] for f in item.get("files") or []}
    held = {int(d["media"]["id"]) for item in body["items"] for d in item.get("downloading") or []}
    assert mid in held, "still downloading: listed as coming, as before (day 14)"
    assert mid not in files, "coming, never ready"


def test_a_hidden_copy_is_read_again_and_comes_back_once_it_reads_fine(finished, monkeypatch) -> None:  # noqa: F811 - fixture
    """The way back for the same bytes (a share back, a read that failed for a while): nothing else checks a current
    verdict again, so a hidden copy's is read again once over UNFINISHED_RECHECK_SECONDS old. A changed file (the
    download finished) is a candidate anyway (test 2)."""
    client, mid = finished
    state = client.app.state.cs
    with state.db.connect() as conn:
        row = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (mid,)).fetchone()
        others = [int(r[0]) for r in conn.execute("SELECT id FROM media WHERE id != ?", (mid,))]
    for other in others:  # every other file checked just now: only the hidden copy can be a candidate
        with state.db.connect() as conn:
            o = conn.execute("SELECT rel_path, size, mtime FROM media WHERE id = ?", (other,)).fetchone()
        health.store(state.db, other, o["rel_path"], o["size"], o["mtime"], health._result([]))

    def hidden_at(checked_at: float) -> None:
        result = {**health._result(OLD_ISSUES), "not_downloaded": True, "checked_at": checked_at}
        health.store(state.db, mid, row["rel_path"], row["size"], row["mtime"], result)

    hidden_at(time.time() - 60)
    assert mid not in _listed(client)
    assert health.candidates(state.db, 20) == [], "read a minute ago: not again yet"
    hidden_at(time.time() - health.UNFINISHED_RECHECK_SECONDS - 60)
    assert [int(r["id"]) for r in health.candidates(state.db, 20)] == [mid], "over 6 h old: read again"
    monkeypatch.setattr(health, "check", lambda *_a, **_k: health._result([]))  # the test's sample doesn't decode
    result = asyncio.run(health.service(state).check_media(mid))
    assert result["status"] == "ok" and not result.get("not_downloaded"), "the bytes read fine now"
    assert _unfinished(client) == set()
    assert mid in _listed(client), "listed again on the next page, by itself"
    assert health.candidates(state.db, 20) == []


# --------------------------------------------------------------------------- round 2 of #1053 (desk review r1)

def test_too_small_alone_is_no_proof_a_copy_never_finished(finished) -> None:  # noqa: F811 - fixture
    """A complete low-bitrate film reads as "small for its length", and a share reports few blocks: still yours."""
    client, mid = finished
    _verdict(client, mid, [health._issue("too_small", "bad", "Small for its length")], flagged=True)
    assert _unfinished(client) == set(), "too_small + the mark: nothing shows content missing"
    assert mid in _listed(client)
    _verdict(client, mid, [health._issue("too_small", "bad", "x"), health._issue("truncated", "bad", "y")],
             flagged=True)
    assert _unfinished(client) == {mid}, "cut short: real damage"
    _verdict(client, mid, [health._issue("decode_errors", "warning", "z")], flagged=True)
    assert _unfinished(client) == set(), "a warning is no failed read"


PACK = "Show.S01.1080p.WEB.H264-GRP"
EP1 = "Show.S01E01.1080p.WEB.H264-GRP.mkv"


def _in_a_pack(client: Any, monkeypatch: Any, ep1_done: float) -> int:
    """The test's episode moved into a season pack qBittorrent is still fetching (episode 2 at 20 %)."""
    state = client.app.state.cs
    root = Path(state.settings.downloads_dir)
    (root / PACK).mkdir()
    (root / EP1).rename(root / PACK / EP1)
    state.indexer.scan()
    [mid] = [i["id"] for i in client.get("/api/media", params={"q": "Show"}).json()["items"]]
    save = state.settings.qbit_save_path
    pack = {"hash": "b" * 40, "name": PACK, "progress": 0.6, "state": "downloading", "save_path": save,
            "content_path": f"{save}/{PACK}"}

    async def torrents(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return [pack]

    async def files(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return [{"name": f"{PACK}/{EP1}", "progress": ep1_done, "size": 9 << 20, "priority": 1},
                {"name": f"{PACK}/Show.S01E02.1080p.WEB.H264-GRP.mkv", "progress": 0.2, "size": 9 << 20, "priority": 1}]

    monkeypatch.setattr(state.qbit, "torrents", torrents)
    monkeypatch.setattr(state.qbit, "files", files)
    state._finished_cache = {}
    _verdict(client, mid, OLD_ISSUES, flagged=True)
    return mid


def test_a_file_qbittorrent_calls_complete_stays_in_a_pack_still_downloading(finished, monkeypatch) -> None:  # noqa: F811 - fixture
    """The desk's r1 case: a confirmed-complete episode inside a pack still fetching others disappeared. qBittorrent's
    word that the file is complete wins over a verdict, on the Library and in both title-page answers alike."""
    client, _ = finished
    state = client.app.state.cs
    mid = _in_a_pack(client, monkeypatch, 1.0)
    assert _unfinished(client) == {mid}, "the verdict alone would hide it"
    assert mid in _listed(client), "Library: listed as ready"
    local, unfinished, hidden = asyncio.run(owned_copies(state, SHOW, target_for(SHOW), "admin",
                                                         asyncio.run(state.qbit.torrents())))
    assert ([m["media"]["id"] for m in local], unfinished, hidden) == ([mid], [], set())
    quick = asyncio.run(entertainment.library_answer(state, SHOW, "admin"))
    assert [m["media"]["id"] for m in quick["local"]] == [mid] and not quick.get("unfinished")


def test_follow_and_already_have_it_take_qbittorrents_word_too(finished, monkeypatch) -> None:  # noqa: F811 - fixture
    """Round 3 of #1053 (desk r1, point 1): the same confirmed-complete episode in a pack still fetching others. Follow's
    New episodes listed nothing and the greedy layer's "already have it" said no, because ``local_matches`` left the
    copy out before either could ask qBittorrent. Both now ask through ``owned_copies``."""
    client, _ = finished
    state = client.app.state.cs
    mid = _in_a_pack(client, monkeypatch, 1.0)
    assert client.portal.call(_in_library, state, SHOW, 1, 1, "admin"), "already have it: no fetch again"
    service = FollowService(state)
    monkeypatch.setattr(service, "follows", lambda *_a, **_k: [{"title_id": SHOW.id, "created_at": 0.0}])

    async def detail(*_a: Any, **_k: Any) -> Title:
        return SHOW

    monkeypatch.setattr(state.entertainment, "detail", detail)
    new = client.portal.call(service.new_episodes, "admin")
    assert [(e["season"], e["episode"], int(e["media"]["id"])) for e in new] == [(1, 1, mid)], "New episodes lists it"
    # an episode still coming in the same pack stays out of both (the fix is qBittorrent's word, not a looser rule)
    async def coming(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return [{"name": f"{PACK}/{EP1}", "progress": 0.3, "size": 9 << 20, "priority": 1}]

    monkeypatch.setattr(state.qbit, "files", coming)
    state._finished_cache = {}
    assert not client.portal.call(_in_library, state, SHOW, 1, 1, "admin")
    assert client.portal.call(service.new_episodes, "admin") == []


def test_a_file_still_coming_in_a_pack_is_listed_as_coming(finished, monkeypatch) -> None:  # noqa: F811 - fixture
    client, _ = finished
    mid = _in_a_pack(client, monkeypatch, 0.3)
    setattr(client.app.state.cs, library.LIBRARY_BUILDS, None)
    body = client.get("/api/library").json()
    assert mid not in {int(f["media"]["id"]) for item in body["items"] for f in item.get("files") or []}
    assert mid in {int(d["media"]["id"]) for item in body["items"] for d in item.get("downloading") or []}


def test_the_healthy_copy_keeps_the_hidden_ones_place_everywhere(authed, media_root) -> None:
    """The desk's r1 case: the filter ran before the hand-over, so a healthy replacement lost the 595 s point in the
    Library and both title-page answers (Home kept it). The place goes over first, then the unfinished copy leaves."""
    from app.routers.playback import CONTINUE_AFTER
    from app.watch import CARRY_EARLY

    ids = _files(authed, media_root, ((FOUR_K, 9000), (HD, 3000)))
    place = CONTINUE_AFTER + 595
    assert authed.put(f"/api/playback/{ids[FOUR_K]}", json={"position": place, "duration": 2700}).status_code == 204
    _verdict(authed, ids[FOUR_K], OLD_ISSUES, flagged=True)
    state = authed.app.state.cs
    found = local_matches(state.db, SHOW, target_for(SHOW), "admin")
    assert [(m["media"]["id"], m["position"]) for m in found] == [(ids[HD], place - CARRY_EARLY)]
    setattr(state, library.LIBRARY_BUILDS, None)
    [show] = authed.get("/api/library?kind=series").json()["items"]
    assert [(f["media"]["id"], f["position"]) for f in show["files"]] == [(ids[HD], place - CARRY_EARLY)]
    quick = asyncio.run(entertainment.library_answer(state, SHOW, "admin"))
    assert [(m["media"]["id"], m["position"]) for m in quick["local"]] == [(ids[HD], place - CARRY_EARLY)]
    full = asyncio.run(watch.availability(state, SHOW, set(), "admin"))
    assert [(m["media"]["id"], m["position"]) for m in full["local"]] == [(ids[HD], place - CARRY_EARLY)]


def test_the_library_counts_only_the_cards_it_shows(finished) -> None:  # noqa: F811 - fixture
    """The desk's r1 case: with 0 cards the Library still said 1 file / 9 MiB and showed no empty words."""
    client, mid = finished
    state = client.app.state.cs
    db = state.db
    (Path(state.settings.downloads_dir) / "Music" / "track.mp3").unlink()  # the fixture's one non-video file
    state.indexer.scan()
    with db.connect() as conn:
        videos = [int(r[0]) for r in conn.execute("SELECT id FROM media WHERE kind = 'video'")]
    for video in videos:
        _verdict(client, video, OLD_ISSUES, flagged=True)
    assert _unfinished(client) == set(videos) and mid in videos
    setattr(client.app.state.cs, library.LIBRARY_BUILDS, None)
    body = client.get("/api/library").json()
    assert body["items"] == []
    assert (body["stats"]["files"], body["stats"]["size"]) == (0, 0)
    assert body["stats"]["empty"], "the empty Library's words, as for an empty disk"


def test_a_hidden_copy_whole_on_disk_again_is_read_again(finished, monkeypatch) -> None:  # noqa: F811 - fixture
    """The way back for a copy repaired in place (size and mtime kept, so no scan sees it): each sweep stats the hidden
    copies, and one whose blocks are whole now is read again at once instead of after 6 h."""
    client, mid = finished
    state = client.app.state.cs
    _verdict(client, mid, OLD_ISSUES, flagged=True)
    monkeypatch.setattr(health, "sparse", lambda _st: True)
    assert health.recheck_hidden(state) == 0, "still mostly unwritten: left as it is"
    assert _unfinished(client) == {mid}
    monkeypatch.setattr(health, "sparse", lambda _st: False)
    assert health.recheck_hidden(state) == 1
    with state.db.connect() as conn:
        assert conn.execute("SELECT version FROM media_health WHERE media_id = ?", (mid,)).fetchone()[0] == 0
    assert mid in {int(r["id"]) for r in health.candidates(state.db, 20)}, "read again on this sweep"
    monkeypatch.setattr(health, "check", lambda *_a, **_k: health._result([]))
    asyncio.run(health.service(state).check_media(mid))
    assert _unfinished(client) == set() and mid in _listed(client), "back by itself"
