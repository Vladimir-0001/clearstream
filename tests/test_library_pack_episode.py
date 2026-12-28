"""Round 5: an episode complete in a season pack that is fetching another episode is a library file everywhere,
not only in the availability answer (docs/GET-AND-PLAY.md "Round 5"). Get & play cut a pack down to episode 1,
it was watched to 1200 s, then Play asked the same pack for episode 2: qBittorrent calls the pack unfinished again.
The quick library answer, the Library page (and its Continue watching shelf), Follow's new episodes, health,
warmup and trickplay hid episode 1 until the whole pack was done. A fake qBittorrent; nothing is downloaded."""

from __future__ import annotations

import functools
import math
import os
import time
from typing import Any

from app import health, trickplay, warmup
from app.watch import mark_episode
from tests import test_local_index, test_watch_pack_episode
from tests.test_watch_pack_episode import AVAILABILITY, PACK, _finish, _fresh, _get_and_play

# Round 4's fixtures: the local index, a show whose season 2 it has only as a pack, and a qBittorrent with file lists.
net, show, fake_qbit = test_local_index.net, test_watch_pack_episode.show, test_watch_pack_episode.fake_qbit

E01, E02 = f"{PACK}/Crown.of.Embers.S02E01.mkv", f"{PACK}/Crown.of.Embers.S02E02.mkv"
FILES = "/api/v2/torrents/files"


def _pack_fetching_episode_2(client, fake_qbit, media_root, *, watched: bool = True) -> tuple[str, dict[str, int]]:
    """Episode 1 done (and watched to 1200 s unless ``watched`` is False), episode 2 turned on and downloading."""
    release, digest = _get_and_play(client, fake_qbit, episode=1)
    (media_root / PACK).mkdir()
    for n in (1, 2):
        (media_root / PACK / f"Crown.of.Embers.S02E0{n}.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 2996)
    client.get(AVAILABILITY, params={"hashes": digest})
    state = client.app.state.cs
    state.indexer.scan()  # both files on disk and indexed: episode 2 is preallocated
    with state.db.connect() as conn:
        ids = {r["rel_path"]: r["id"] for r in conn.execute("SELECT id, rel_path FROM media WHERE rel_path LIKE ?",
                                                            (f"{PACK}/%",))}
    if watched:
        assert client.put(f"/api/playback/{ids[E01]}", json={"position": 1200, "duration": 3000}).status_code == 204
    _finish(fake_qbit, digest)
    assert client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": mark_episode(release["magnet_url"], 2, 2),
        "attest_rights": True}).json()["joined"] is True
    _fresh(client)
    client.get(AVAILABILITY, params={"hashes": digest})  # episode 2's file is turned on
    assert fake_qbit.priorities[-1] == (digest, [1], 1)
    fake_qbit.torrents[digest].update(progress=0.5, state="downloading")  # qBittorrent now counts episode 2
    _fresh(client)
    return digest, ids


def _show_item(client) -> dict[str, Any]:
    items = client.get("/api/library", params={"kind": "series"}).json()["items"]
    return next(g for g in items if any(f["media"]["rel_path"] == E01 for f in g["files"]) or g["name"].startswith(
        "Crown of Embers"))


def test_the_quick_library_answer_keeps_a_finished_pack_episode(show, fake_qbit, media_root) -> None:
    client = show.client
    _pack_fetching_episode_2(client, fake_qbit, media_root)
    body = client.get(AVAILABILITY, params={"library": "true"}).json()
    local = {m["media"]["rel_path"]: m for m in body["local"]}
    assert body["partial"] is True
    assert E01 in local and local[E01]["position"] == 1200  # playable and resumable at once
    assert E02 not in local  # still downloading: not a library episode yet


def test_the_quick_library_answer_does_not_wait_on_a_slow_file_list(show, fake_qbit, media_root, monkeypatch):
    """The file-list read shares the quick answer's qBittorrent wait: a slow one leaves episode 1 out (the full
    answer that follows brings it back), and never holds the answer up."""
    import asyncio

    from app.routers import entertainment as routes

    client = show.client
    _pack_fetching_episode_2(client, fake_qbit, media_root)
    state = client.app.state.cs
    getattr(state, "_finished_cache", {}).clear()  # nothing read yet
    real = state.qbit.files

    async def slow(digest: str) -> list[dict[str, Any]]:
        await asyncio.sleep(2)
        return await real(digest)

    monkeypatch.setattr(state.qbit, "files", slow)
    monkeypatch.setattr(routes, "LIBRARY_QBIT_WAIT", 0.3)
    started = time.monotonic()
    body = client.get(AVAILABILITY, params={"library": "true"}).json()
    assert time.monotonic() - started < 1.5
    assert {m["media"]["rel_path"] for m in body["local"]} == set()


def test_the_library_page_lists_and_resumes_a_finished_pack_episode(show, fake_qbit, media_root) -> None:
    client = show.client
    _, ids = _pack_fetching_episode_2(client, fake_qbit, media_root)
    item = _show_item(client)
    files = {f["media"]["rel_path"]: f for f in item["files"]}
    assert E01 in files and files[E01]["position"] == 1200  # its progress strip
    assert E02 not in files
    # The Library's Continue watching shelf is built from ``resume``.
    assert item["resume"] is not None and item["resume"]["media"]["id"] == ids[E01]
    assert item["resume"]["position"] == 1200
    # Home's Continue watching row lists it too, at its resume point.
    row = next(r for r in client.get("/api/playback").json() if r["media"]["id"] == ids[E01])
    assert row["position"] == 1200 and row["duration"] == 3000
    assert client.get(f"/api/playback/{ids[E01]}").json()["position"] == 1200  # the player resumes there


def test_library_renders_share_the_file_list_reads(show, fake_qbit, media_root) -> None:
    """Measured: qBittorrent file-list reads per Library render. Each render here is more than a second after the
    last (the one-second read cache is cleared), as when people browse."""
    client = show.client
    digest, _ = _pack_fetching_episode_2(client, fake_qbit, media_root)
    calls = fake_qbit.calls.count
    before = calls(FILES)
    for _ in range(5):  # the pack is stalled: its progress doesn't move
        _show_item(client)
        _fresh(client)
    assert calls(FILES) - before == 1  # read once for five renders (without the cache: five)
    # Within one render's second, the Library, the quick answer and Follow's new episodes share it too.
    fake_qbit.torrents[digest]["progress"] = 0.6  # moving again
    before = calls(FILES)
    _show_item(client)
    client.get(AVAILABILITY, params={"library": "true"})
    client.get("/api/follows/new")
    assert calls(FILES) - before == 1


def test_follow_lists_a_new_episode_finished_in_a_pack_that_fetches_another(show, fake_qbit, media_root) -> None:
    client = show.client
    assert client.put("/api/follows/tt8100006", json={"attest_rights": True}).status_code < 300
    with client.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE user_follows SET created_at=?", (time.time() - 86400,))
    _, ids = _pack_fetching_episode_2(client, fake_qbit, media_root, watched=False)
    items = client.get("/api/follows/new").json()
    assert [(i["season"], i["episode"], i["media"]["id"]) for i in items] == [(2, 1, ids[E01])]


def _settled_rows(client, ids: dict[str, int]) -> dict[str, dict[str, Any]]:
    """The two pack files, older than health's settle time (as a pack file finished a while ago is)."""
    old = time.time() - health.SETTLE_SECONDS - 60
    state = client.app.state.cs
    with state.db.connect() as conn:
        conn.execute(f"UPDATE media SET mtime=? WHERE id IN ({ids[E01]}, {ids[E02]})", (old,))  # noqa: S608
        return {r["rel_path"]: dict(r) for r in conn.execute(
            "SELECT id, root_index, rel_path, kind, mime, size, mtime FROM media WHERE id IN (?, ?)",
            (ids[E01], ids[E02]))}


def test_trickplay_treats_a_finished_pack_episode_as_a_library_file(show, fake_qbit, media_root) -> None:
    client = show.client
    _, ids = _pack_fetching_episode_2(client, fake_qbit, media_root)
    rows = _settled_rows(client, ids)
    service = trickplay.service(client.app.state.cs)
    assert client.portal.call(service._settled, rows[E01]) is True
    assert client.portal.call(service._settled, rows[E02]) is False  # still downloading


def test_health_checks_a_finished_pack_episode_and_waits_for_the_one_downloading(
        show, fake_qbit, media_root, monkeypatch) -> None:
    client = show.client
    _, ids = _pack_fetching_episode_2(client, fake_qbit, media_root)
    _settled_rows(client, ids)
    monitor = health.service(client.app.state.cs)
    checked: list[int] = []

    async def check(media_id: int, **_: Any) -> dict[str, Any]:
        checked.append(media_id)
        monitor._retry[media_id] = math.inf  # stands in for the stored result
        return {}

    monkeypatch.setattr(monitor, "check_media", check)
    monkeypatch.setattr(health, "busy", lambda state: None)
    monkeypatch.setattr(health, "PAUSE_SECONDS", 0)
    with client.app.state.cs.db.connect() as conn:
        conn.execute("UPDATE media SET mtime=? WHERE rel_path NOT LIKE ?", (time.time() - 3600, f"{PACK}/%"))
    client.portal.call(monitor.run_once)
    assert ids[E01] in checked and ids[E02] not in checked
    assert monitor._retry[ids[E02]] < math.inf  # waits for the download, to be checked once it is done


def test_warmup_probes_a_finished_pack_episode(show, fake_qbit, media_root, monkeypatch) -> None:
    from app import transcode

    client = show.client
    _, ids = _pack_fetching_episode_2(client, fake_qbit, media_root)
    probed: list[str] = []

    async def probe(path, mime, **_: Any) -> dict[str, Any]:
        probed.append(os.path.basename(str(path)))
        return {}

    monkeypatch.setattr(transcode, "probe", probe)
    monkeypatch.setattr(transcode, "_load_plan", lambda db, key: None)
    monkeypatch.setattr(warmup, "PROBE_PAUSE", 0)
    client.portal.call(functools.partial(warmup.probe_library, client.app.state.cs))
    assert "Crown.of.Embers.S02E01.mkv" in probed
    assert "Crown.of.Embers.S02E02.mkv" not in probed  # probed through the partial-file gate when played
