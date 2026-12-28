"""Household facts travel only to the administrator. Every removal needs a fresh review."""
import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from app import caretaker, transcode, watch
from app.entertainment import Title
from app.qbit import QbitClient, QbitUnavailable
from app.routers import media, playback
from tests.test_accounts import create, member
from tests.test_d22_security import _tv_of
from tests.test_d31_caretaker import Qbit

pytestmark = pytest.mark.usefixtures("fixture_account_cost")

URL = "/api/caretaker/library"
DAY = 86400
PRIVATE = "privateviewer"


@pytest.fixture
def shelf(authed, media_root):
    state = authed.app.state.cs
    original = state.qbit
    state.qbit = Qbit(media_root)
    for name in ["Drift.S01E01", "Drift.S01E02", "Drift.S02E01", "Lake", "Dawn", "Fog", "Cove"]:
        (media_root / f"{name}.mkv").write_bytes(b"video" * 500)
    state.indexer.scan()
    with state.db.connect() as conn:
        conn.execute("UPDATE media SET indexed_at=?", (time.time() - 220 * DAY,))
        ids = {r[0][:-4]: r[1] for r in conn.execute("SELECT rel_path,id FROM media")}
    yield state, ids
    state.qbit = original


def point(shelf, name, position, days=200, who=PRIVATE, hidden=0):
    state, ids = shelf
    with state.db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO user_playback(username,media_id,position,duration,updated_at,hidden) "
                     "VALUES(?,?,?,100,?,?)", (who, ids[name], position, time.time() - days * DAY, hidden))


def read(client):
    response = client.get(URL)
    assert response.status_code == 200, response.text
    for marker in [PRIVATE, "secondviewer", "username", "saved_by", "rel_path", "privatepayload", "admin"]:
        assert marker not in response.text.lower()
    return {t["name"]: t for t in response.json()["titles"]}


def test_household_only(authed, shelf):
    create(authed, PRIVATE)
    point(shelf, "Lake", 30, hidden=1)
    point(shelf, "Lake", 40, who="secondviewer")
    point(shelf, "Dawn", 98)
    point(shelf, "Dawn", 100, who="secondviewer")
    state, _ = shelf
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_watchlist VALUES(?,?,?,?,?)",
                     (PRIVATE, "tt1234567", "movie", json.dumps({"title": "Fog", "plot": "privatepayload"}), 1))
    titles = read(authed)
    assert titles["Lake"]["partway"] == 2 and titles["Lake"]["in_use"]
    assert titles["Dawn"]["finished"] == 2 and titles["Dawn"]["suggested"]
    assert titles["Dawn"]["last"] == int((time.time() - 200 * DAY) // DAY)
    assert titles["Fog"]["listed"] and titles["Fog"]["in_use"]
    assert not titles["Fog"]["suggested"] and not titles["Lake"]["suggested"]
    assert titles["Cove"]["last"] is None and titles["Cove"]["size"] == 2500
    assert PRIVATE not in authed.get(URL + "?summary=true").text
    for other in [member(authed, PRIVATE), _tv_of(authed)]:
        assert other.get(URL).status_code == other.get(URL + "?summary=true").status_code == 403
        assert other.post(URL, json={"pick": titles["Cove"]["pick"]}).status_code == 403


def test_seasons_distinct_people_and_next(authed, shelf):
    point(shelf, "Drift.S01E01", 100, days=3)
    show = read(authed)["Drift"]
    assert show["size"] == 7500 and show["in_use"] and not show["suggested"]
    season, later = show["children"]
    assert season["size"] == 5000 and later["size"] == 2500
    assert season["children"][1]["next"] and not season["children"][1]["pick"]
    point(shelf, "Drift.S01E02", 100, days=1)
    point(shelf, "Drift.S02E01", 25, days=1, who="secondviewer")
    show = read(authed)["Drift"]
    assert show["children"][0]["finished"] == 1
    assert show["partway"] == 2 and not show["finished"]
    assert show["children"][1]["children"][0]["partway"] == 1


def test_suggestions_fail_closed(authed, shelf, monkeypatch):
    state, ids = shelf
    with state.db.connect() as conn:
        conn.execute("UPDATE media SET indexed_at=? WHERE id=?", (time.time() - DAY, ids["Lake"]))
    state.qbit.listed = [{"content_path": "/downloads/Dawn.mkv", "progress": 0.1}]
    monkeypatch.setitem(transcode._hls, "d40", SimpleNamespace(media_id=ids["Fog"], last_access=time.monotonic()))
    point(shelf, "Cove", 100, days=120)
    point(shelf, "Drift.S01E01", 1, days=201)
    titles = read(authed)
    assert not any(titles[n]["suggested"] for n in ["Lake", "Dawn", "Fog", "Cove", "Drift"])
    assert titles["Fog"]["in_use"] and titles["Dawn"]["in_use"]
    assert not titles["Drift"]["children"][0]["children"][0]["pick"]
    state.qbit.down = True
    assert not any(t["suggested"] for t in read(authed).values())


def test_review_rechecks_and_undo_restores_last_copy(authed, shelf, media_root):
    state, ids = shelf
    create(authed, PRIVATE)
    point(shelf, "Dawn", 100)
    titles = read(authed)
    assert (media_root / "Dawn.mkv").exists()
    point(shelf, "Lake", 10)
    (media_root / "Cove.mkv").write_bytes(b"new")
    for name in ("Lake", "Cove"):
        assert authed.post(URL, json={"pick": titles[name]["pick"]}).status_code == 409
        assert (media_root / f"{name}.mkv").exists()
    response = authed.post(URL, json={"pick": titles["Dawn"]["pick"], "suggested": True})
    assert response.status_code == 200 and PRIVATE not in response.text
    action = response.json()["action"]
    assert not (media_root / "Dawn.mkv").exists()
    assert list((media_root / caretaker.HOLD_FOLDER).rglob("Dawn.mkv"))
    assert authed.get(URL).json()["held"][0]["id"] == action
    restored = authed.post(f"/api/caretaker/undo/{action}")
    assert restored.status_code == 200 and PRIVATE not in restored.text
    assert (media_root / "Dawn.mkv").exists()
    dawn = read(authed)["Dawn"]
    assert dawn["finished"] == 1 and not dawn["suggested"]


def test_summary_matches_whole_titles_and_stale_reviews_fail(authed, shelf):
    state, ids = shelf
    titles = read(authed)
    expected = [t for t in titles.values() if t["suggested"]]
    assert authed.get(URL + "?summary=true").json() == {"size": sum(t["size"] for t in expected),
                                                        "count": len(expected)}
    before = titles["Drift"]["children"][1]["children"][0]["pick"]
    point(shelf, "Drift.S01E01", 15, days=204)
    assert authed.post(URL, json={"pick": before, "suggested": True}).status_code == 409
    with state.db.connect() as conn:
        conn.execute("UPDATE media SET indexed_at=? WHERE id=?", (time.time(), ids["Fog"]))
        conn.execute("INSERT INTO user_watchlist VALUES(?,?,?,?,?)",
                     (PRIVATE, "tt1234568", "movie", '{"title":"Lake"}', 5))
    for name in ["Lake", "Fog"]:
        assert authed.post(URL, json={"pick": titles[name]["pick"], "suggested": True}).status_code == 409
    state.qbit.down = True
    assert authed.post(URL, json={"pick": titles["Cove"]["pick"]}).status_code == 409
    assert not authed.get(URL).json()["held"]


def test_large_selection_keeps_undo_for_every_file(authed, shelf, media_root):
    state, ids = shelf
    for i in range(1, 11):
        (media_root / f"Island.S01E{i:02}.mkv").write_bytes(b"video")
    state.indexer.scan()
    episodes = read(authed)["Island"]["children"][0]["children"]
    for episode in episodes:
        response = authed.post(URL, json={"pick": episode["pick"]})
        assert response.status_code == 200, response.text
    held = authed.get(URL).json()["held"]
    assert len(held) == len(episodes) == 10 > caretaker.LATELY
    assert authed.post(f"/api/caretaker/undo/{held[-1]['id']}").status_code == 200
    assert (media_root / "Island.S01E01.mkv").exists()
    assert not (media_root / "Island.S01E02.mkv").exists()
    assert len(authed.get(URL).json()["held"]) == 9


def test_queued_save_start_and_completed_pack_are_protected(authed, shelf, monkeypatch):
    state, ids = shelf
    with state.db.connect() as conn:
        conn.execute("INSERT INTO player_starts(username,device,at,media_id,start_playing_ms) VALUES(?,?,?,?,?)",
                     (PRIVATE, "privatepayload", time.time(), ids["Lake"], 5))
    monkeypatch.setattr(state, "_saves", SimpleNamespace(pending_media=lambda: {ids["Cove"]}), raising=False)
    state.qbit.listed = [{"content_path": "/downloads/Dawn.mkv", "progress": 1, "state": "moving"}]
    titles = read(authed)
    for name in ["Cove", "Lake", "Dawn"]:
        assert titles[name]["in_use"] and not titles[name]["suggested"] and not titles[name]["pick"]
    state.qbit.listed = [{"content_path": "/downloads", "progress": 1}]
    assert not any(t["suggested"] for t in read(authed).values())


def test_uncached_regional_show_keeps_list_and_pack(authed, shelf, media_root):
    state, ids = shelf
    folder = media_root / "Season pack"
    folder.mkdir()
    (folder / "The.Office.US.S01E01.mp4").write_bytes(b"film")
    state.indexer.scan()
    with state.db.connect() as conn:
        conn.execute("UPDATE media SET indexed_at=?", (time.time() - 220 * DAY,))
        conn.execute("INSERT INTO user_watchlist VALUES(?,?,?,?,?)",
                     (PRIVATE, "tt1234568", "series", '{"title":"The Office"}', 5))
    show = read(authed)["The Office US"]
    assert show["listed"] and not show["suggested"]
    assert not show["children"][0]["children"][0]["pick"]
    state.qbit.listed = [{"content_path": "/downloads/Season pack", "progress": 1}]
    assert read(authed)["The Office US"]["pack"]


def test_csrf_replay_and_retention(authed, shelf, media_root):
    state, _ = shelf
    point(shelf, "Lake", 100)
    pick = {"pick": read(authed)["Lake"]["pick"]}
    assert authed.post(URL, json=pick, headers={"X-CSRF-Token": ""}).status_code == 403
    assert authed.post(URL, json=pick).status_code == 200
    assert authed.post(URL, json=pick).status_code == 409
    assert asyncio.run(caretaker.purge(state, 7, now=time.time() + DAY)) == 0
    assert asyncio.run(caretaker.purge(state, 7, now=time.time() + 8 * DAY)) == 1
    with state.db.connect() as conn:
        stamp = conn.execute("SELECT stamp FROM caretaker_actions WHERE kind='prune'").fetchone()[0]
        assert PRIVATE not in stamp
    assert not authed.get(URL).json()["held"]
    assert authed.get("/api/caretaker").json()["freed_bytes"] == 2500


DIGEST = "ab" * 20


def finished_download(state):
    state.qbit.listed = [dict(hash=DIGEST, name="Lake.mkv", progress=1, state="stalledUP",
                              content_path="/downloads/Lake.mkv", save_path="/downloads", size=2500)]


def prune_lake(client):
    response = client.post(URL, json={"pick": read(client)["Lake"]["pick"], "suggested": True})
    assert response.status_code == 200, response.text
    return response.json()["action"]


def undo_lake(client, action):
    response = client.post(f"/api/caretaker/undo/{action}")
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("routed", [False, True])
def test_qbit_round_trip_get_and_play(authed, shelf, media_root, monkeypatch, routed):
    from tests.test_d32_caretaker_router import through_router

    state, _ = shelf
    finished_download(state)
    qbit = state.qbit
    if routed:
        through_router(state)
        monkeypatch.setattr(caretaker, "_writable", lambda root: False)
    title = Title(id="tt1234567", kind="movie", title="Lake")

    def availability():
        return asyncio.run(watch.availability(state, title, {DIGEST}, "admin", play=True))

    assert availability()["downloads"][0]["phase"] == "ready"
    action = prune_lake(authed)
    assert not (media_root / "Lake.mkv").exists()
    assert caretaker.HOLD_FOLDER in qbit.listed[0]["content_path"]
    answer = availability()
    assert not answer["downloads"] and not answer["local"]
    undo_lake(authed, action)
    assert qbit.listed[0]["content_path"] == "/downloads/Lake.mkv"
    assert availability()["downloads"][0]["phase"] == "ready"


def test_held_hash_cannot_be_joined(authed, shelf, monkeypatch):
    from app.routers import torrents

    state, _ = shelf
    finished_download(state)
    provider = SimpleNamespace(id="test", allows_magnets=True)
    monkeypatch.setattr(state.registry, "get_enabled", lambda _: provider)
    magnet = f"magnet:?xt=urn:btih:{DIGEST}&dn=Lake"
    action = prune_lake(authed)
    for call in (lambda: torrents.add_result(state, "test", None, magnet),
                 lambda: torrents._joins(state, PRIVATE, DIGEST)):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(call())
        assert refused.value.status_code == 409
    undo_lake(authed, action)
    assert asyncio.run(torrents.add_result(state, "test", None, magnet)).joined


@pytest.mark.parametrize("playing", [True, False])
def test_nested_root_cannot_bypass_protection(authed, shelf, media_root, monkeypatch, playing):
    state, _ = shelf
    nested = media_root / "Nested"
    nested.mkdir()
    file = nested / "Night.mkv"
    file.write_bytes(b"movie")
    monkeypatch.setattr(type(state.settings), "media_roots", property(lambda self: [media_root, nested]))
    monkeypatch.setattr(state.indexer, "roots", state.settings.media_roots)
    state.indexer.scan()
    with state.db.connect() as conn:
        mid = conn.execute("SELECT id FROM media WHERE rel_path='Nested/Night.mkv'").fetchone()[0]
    if playing:
        monkeypatch.setitem(transcode._hls, "night", SimpleNamespace(media_id=mid, last_access=time.monotonic()))
    else:
        state.qbit.listed = [dict(content_path="/downloads/Nested/Night.mkv", progress=0.2)]
    copies = read(authed)["Night"]["children"]
    assert len(copies) == 2 and all(not r["pick"] for r in copies)
    assert file.is_file()


def test_alias_created_after_review_rejects_post(authed, shelf, media_root):
    state, _ = shelf
    pick = read(authed)["Lake"]["pick"]
    (media_root / "Different.mkv").hardlink_to(media_root / "Lake.mkv")
    state.indexer.scan()
    assert authed.post(URL, json={"pick": pick}).status_code == 409
    assert (media_root / "Lake.mkv").is_file()


def test_undo_preserves_provisional(authed, shelf):
    state, _ = shelf
    create(authed, PRIVATE)
    point(shelf, "Lake", 100)
    with state.db.connect() as conn:
        conn.execute("UPDATE user_playback SET provisional=1")
    undo_lake(authed, prune_lake(authed))
    with state.db.connect() as conn:
        assert conn.execute("SELECT provisional FROM user_playback WHERE username=?", (PRIVATE,)).fetchone()[0] == 1


def test_scan_during_qbit_move_keeps_undo(authed, shelf, monkeypatch):
    state, _ = shelf
    create(authed, PRIVATE)
    point(shelf, "Lake", 100)
    finished_download(state)
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 0)
    state.qbit.stall = True
    action = prune_lake(authed)
    assert caretaker._action(state.db, action)["state"] == "moving"
    state.qbit.finish()
    state.indexer.scan()
    asyncio.run(caretaker.settle(state))
    state.qbit.stall = False
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 2)
    undo_lake(authed, action)
    assert read(authed)["Lake"]["finished"] == 1


@pytest.mark.parametrize(("position", "hidden"), [(1, 0), (35, 1), (0, 0)])
def test_next_and_its_finish_survive_a_later_peek(authed, shelf, position, hidden):
    point(shelf, "Drift.S01E01", 100, days=4)
    point(shelf, "Drift.S02E01", position, days=2, hidden=hidden)
    source, following = read(authed)["Drift"]["children"][0]["children"]
    assert following["next"] and not following["pick"]
    assert not source["pick"]


def test_sparse_never_downloaded_excluded(authed, shelf, media_root):
    state, _ = shelf
    before = authed.get(URL + "?summary=true").json()
    with (media_root / "Empty.mkv").open("wb") as file:
        file.truncate(2 ** 30)
    state.indexer.scan()
    with state.db.connect() as conn:
        conn.execute("UPDATE media SET indexed_at=?", (time.time() - DAY * 220,))
    assert authed.get(URL + "?summary=true").json() == before
    assert not read(authed)["Empty"]["pick"]


def test_audit_off_event_loop(authed, shelf, monkeypatch):
    from app.routers import caretaker as router

    calls = []

    def audit(*args):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            calls.append("worker")
        else:
            calls.append("event loop")

    monkeypatch.setattr(router, "record_done", audit)
    prune_lake(authed)
    assert calls == ["worker"]


def test_pre_verification_stamp_restores_without_grant(authed, shelf):
    state, _ = shelf
    create(authed, PRIVATE)
    point(shelf, "Lake", 100)
    action = prune_lake(authed)
    with state.db.connect() as conn:
        stamp = json.loads(conn.execute("SELECT stamp FROM caretaker_actions WHERE id=?", (action,)).fetchone()[0])
        stamp["resume"] = [row[:5] for row in stamp["resume"]]
        conn.execute("UPDATE caretaker_actions SET stamp=? WHERE id=?", (json.dumps(stamp), action))
        # Day 41: a five-item stamp predates account generations, so it was written for an account from before the
        # upgrade (generation 0); a point is never given to a name made again since (docs/SECURITY.md "Day 41").
        conn.execute("UPDATE users SET generation=0 WHERE username=?", (PRIVATE,))
    undo_lake(authed, action)
    with state.db.connect() as conn:
        row = conn.execute("SELECT position,provisional FROM user_playback WHERE username=?", (PRIVATE,)).fetchone()
        assert tuple(row) == (100, 1)


def test_downloads_hide_only_the_holding_folder(authed, fake_qbit):
    torrent = dict(hash=DIGEST, name="Lake.mkv", progress=1, state="stalledUP", size=2500, added_on=1700000000)
    fake_qbit.torrents[DIGEST] = torrent | {"save_path": "/downloads/.clearstream-removed/3"}
    other = "12" * 20
    fake_qbit.torrents[other] = torrent | {"hash": other, "save_path": "/downloads/.clearstream-removed-other"}
    assert [r["hash"] for r in authed.get("/api/torrents").json()["torrents"]] == [other]


@pytest.mark.parametrize("content_path", [False, True])
def test_nested_single_index(authed, shelf, media_root, monkeypatch, content_path):
    state, _ = shelf
    nested = media_root / "Extras"
    nested.mkdir()
    file = nested / "Fixture.mkv"
    file.write_bytes(b"partial")
    monkeypatch.setattr(type(state.settings), "media_roots", property(lambda self: [media_root, nested]))
    monkeypatch.setattr(state.indexer, "roots", state.settings.media_roots)
    state.indexer.scan()
    pick = read(authed)["Fixture"]["pick"]
    assert pick
    download = dict(hash=DIGEST, save_path="/downloads/Extras", name="Fixture.mkv", progress=0.2, state="downloading")
    if content_path:
        download["content_path"] = "/downloads/Extras/Fixture.mkv"
    state.qbit.listed = [download]
    with state.db.connect() as conn:
        assert [r[0] for r in conn.execute("SELECT root_index FROM media WHERE rel_path LIKE '%Fixture.mkv'")] == [1]
    r = authed.post(URL, json={"pick": pick})
    assert (r.status_code, file.exists()) == (409, True)
    assert not read(authed)["Fixture"]["pick"]
    state.qbit.down = True
    assert not read(authed)["Fixture"]["pick"]


@pytest.mark.parametrize("enabled", [True, False])
def test_landed_awaiting_settle(authed, shelf, media_root, monkeypatch, enabled):
    state, ids = shelf
    assert authed.put("/api/caretaker", json={"enabled": enabled}).status_code == 200
    finished_download(state)
    state.qbit.stall = True
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 0)
    action = prune_lake(authed)
    state.qbit.finish()
    state.indexer.scan()
    if not enabled:
        asyncio.run(caretaker.service(state).tick())
    assert not (media_root / "Lake.mkv").exists()
    title = Title(id="tt1234567", kind="movie", title="Lake")
    ans = asyncio.run(watch.availability(state, title, {DIGEST}, "admin", play=True))
    with pytest.raises(HTTPException) as missing:
        media._resolve(state, ids["Lake"])
    assert missing.value.status_code == 404
    assert not ans["downloads"]
    if not enabled:
        assert caretaker._action(state.db, action)["state"] == "held"
        assert authed.get(URL).json()["held"][0]["id"] == action
        state.qbit.stall = False
        undo_lake(authed, action)
        assert (media_root / "Lake.mkv").is_file()
    assert [row["media"]["id"] for row in ans["local"]] == []


@pytest.mark.parametrize("scan", ["none", "during_outage", "previous_failure"])
def test_lost_ack(authed, shelf, monkeypatch, scan):
    state, _ = shelf
    create(authed, PRIVATE)
    point(shelf, "Lake", 100)
    finished_download(state)
    qb = state.qbit
    qb.stall = True
    original = qb.set_location

    async def lost_ack(hashes, location):
        await original(hashes, location)
        raise QbitUnavailable("reply lost")

    with monkeypatch.context() as m:
        m.setattr(qb, "set_location", lost_ack)
        r = authed.post(URL, json={"pick": read(authed)["Lake"]["pick"], "suggested": True})
        assert r.status_code == 503
    qb.finish()
    qb.down = True
    with state.db.connect() as conn:
        if scan == "during_outage":
            conn.execute("UPDATE caretaker_actions SET at=at-? WHERE kind='prune'", (8 * DAY,))
        elif scan == "previous_failure":  # a move recorded as failed by the previous version
            conn.execute("UPDATE caretaker_actions SET state='failed' WHERE kind='prune'")
    if scan != "none":
        state.indexer.scan()
    qb.down = False
    asyncio.run(caretaker.settle(state))
    qb.stall = False
    held = authed.get(URL).json()["held"]
    assert len(held) == 1
    undo_lake(authed, held[0]["id"])
    assert read(authed)["Lake"]["finished"] == 1


@pytest.mark.parametrize("provisional", [False, True])
def test_next_unreachable(authed, shelf, provisional):
    state, ids = shelf
    create(authed, PRIVATE)
    point(shelf, "Drift.S01E01", 100, days=4)
    point(shelf, "Drift.S01E02", 0, days=5)
    point(shelf, "Drift.S02E01", 35, days=2)
    if provisional:
        with state.db.connect() as conn:
            conn.execute("UPDATE user_playback SET provisional=1 WHERE media_id=?", (ids["Drift.S02E01"],))
    state.qbit.listed = [
        dict(
            hash=DIGEST,
            name="Drift.S02E01.mkv",
            content_path="/downloads/Drift.S02E01.mkv",
            progress=0.35,
            state="downloading",
        )
    ]
    cards, _ = asyncio.run(playback._continue_watching(state, PRIVATE))
    source, nxt = read(authed)["Drift"]["children"][0]["children"]
    if not provisional:
        assert not nxt["next"]
        assert any(c.media.id == ids["Drift.S02E01"] and not c.up_next for c in cards)
        return
    assert any(c.media.id == ids["Drift.S01E02"] and c.up_next for c in cards)
    assert (bool(source["pick"]), bool(nxt["pick"]), nxt["next"]) == (False, False, True)


@pytest.mark.parametrize("enabled_when_settled", [True, False])
def test_no_undo_window(authed, shelf, monkeypatch, enabled_when_settled):
    state, _ = shelf
    off = {"enabled": False, "auto_fix": False, "auto_dedupe": False, "keep_days": 3}
    assert authed.put("/api/caretaker", json=off).status_code == 200
    finished_download(state)
    state.qbit.stall = True
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 0)
    action = prune_lake(authed)
    state.qbit.finish()
    state.indexer.scan()
    if enabled_when_settled:
        assert authed.put("/api/caretaker", json={"enabled": True}).status_code == 200
    settled = time.time() + 4 * DAY
    asyncio.run(caretaker.service(state).tick(now=settled))
    assert (caretaker._action(state.db, action)["state"], len(state.qbit.deleted)) == ("held", 0)
    assert authed.get(URL).json()["held"][0]["id"] == action
    assert asyncio.run(caretaker.purge(state, 3, now=settled + 2 * DAY)) == 0
    state.qbit.stall = False
    undo_lake(authed, action)


def test_undo_finishes_with_automatic_care_off(authed, shelf, monkeypatch):
    state, _ = shelf
    assert authed.put("/api/caretaker", json={"enabled": False}).status_code == 200
    create(authed, PRIVATE)
    point(shelf, "Lake", 100)
    finished_download(state)
    action = prune_lake(authed)
    state.qbit.stall = True
    monkeypatch.setattr(caretaker, "UNDO_WAIT", 0)
    assert authed.post(f"/api/caretaker/undo/{action}").status_code == 409
    assert caretaker._action(state.db, action)["state"] == "restoring"
    state.qbit.finish()
    asyncio.run(caretaker.service(state).tick())
    assert caretaker._action(state.db, action)["state"] == "restored"
    assert read(authed)["Lake"]["finished"] == 1
    assert not state.qbit.deleted


def test_unrelated_file(authed, shelf, media_root, monkeypatch):
    state, _ = shelf
    other = media_root / ".Lake.caretaker.mkv"
    other.write_bytes(b"unrelated")
    assert authed.put("/api/caretaker", json={"enabled": False}).status_code == 200
    finished_download(state)
    state.qbit.stall = True
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 0)
    action = prune_lake(authed)
    state.qbit.finish()
    asyncio.run(caretaker.service(state).tick())
    assert caretaker._action(state.db, action)["state"] == "held"
    assert other.is_file() and other.read_bytes() == b"unrelated"


@pytest.mark.parametrize("download", [False, True])
def test_undo_conflict_at_claim(authed, shelf, media_root, monkeypatch, download):
    state, _ = shelf
    if download:
        finished_download(state)
    dst = media_root / "Lake.mkv"
    original = dst.read_bytes()
    action = prune_lake(authed)
    held = media_root / caretaker._action(state.db, action)["hold_rel"]
    claim = caretaker._claim

    def concurrent_arrival(db, aid, frm, to):
        won = claim(db, aid, frm, to)
        if won and to == "restoring":
            assert not dst.exists()
            dst.write_bytes(b"new independent file")
        return won

    with monkeypatch.context() as patch:
        patch.setattr(caretaker, "_claim", concurrent_arrival)
        response = authed.post(f"/api/caretaker/undo/{action}")
    assert (response.status_code, dst.read_bytes()) == (409, b"new independent file")
    assert caretaker._action(state.db, action)["state"] == "held"
    assert held.read_bytes() == original
    assert len(state.qbit.moved) == int(download)
    dst.rename(media_root / "Independent.mkv")
    undo_lake(authed, action)
    assert dst.read_bytes() == original


def test_undo_conflict_after_final_check(authed, shelf, media_root, monkeypatch):
    """The local move itself must refuse a file arriving even after the post-claim check."""
    state, _ = shelf
    dst = media_root / "Lake.mkv"
    original = dst.read_bytes()
    action = prune_lake(authed)
    move = caretaker._rename

    def arrival(src, dest):
        dest.write_bytes(b"late arrival")
        move(src, dest)

    monkeypatch.setattr(caretaker, "_rename", arrival)
    assert authed.post(f"/api/caretaker/undo/{action}").status_code == 409
    assert dst.read_bytes() == b"late arrival"
    row = caretaker._action(state.db, action)
    assert row["state"] == "held" and (media_root / row["hold_rel"]).read_bytes() == original


def test_undo_remux_rechecks_the_file_it_moved(media_root, monkeypatch):
    dst = media_root / "Lake.mkv"
    temp, record = caretaker._new_remux_temp(dst)
    temp.write_bytes(b"remux")
    temp.rename(dst)
    stamp = {"temp": record, "made": caretaker._fingerprint(dst.stat())}
    expected = caretaker._undo_target(dst, "remux", stamp)
    move = caretaker.os.rename

    def arrival(src, dest):
        if src == dst:
            move(src, media_root / "Moved.mkv")
            src.write_bytes(b"independent arrival")
        move(src, dest)

    monkeypatch.setattr(caretaker.os, "rename", arrival)
    with pytest.raises(caretaker.UndoError):
        caretaker._prepare_undo(dst, "remux", stamp, expected)
    assert dst.read_bytes() == b"independent arrival"


def test_remux_temp_reused_inode(media_root):
    """Unlinking the first file frees the inode. A replacement may get exactly that number."""
    path = media_root / "Lake.mkv"
    temp, record = caretaker._new_remux_temp(path)
    before = temp.stat()
    temp.unlink()
    temp.write_bytes(b"independent")
    if temp.stat().st_ino != before.st_ino:
        # Filesystems without immediate reuse: reproduce the recorded identity collision.
        record[2] = temp.stat().st_ino
    caretaker._discard_remux_temp(path, {"temp": record})
    assert temp.is_file() and temp.read_bytes() == b"independent"


def test_remux_temp_swap_after_verify(media_root, monkeypatch):
    path = media_root / "Lake.mkv"
    temp, record = caretaker._new_remux_temp(path)
    original = type(temp).lstat
    swapped = False

    def swap(p, *args, **kwargs):
        nonlocal swapped
        info = original(p, *args, **kwargs)
        if p == temp and not swapped:
            swapped = True
            p.rename(media_root / "Moved.mkv")
            p.write_bytes(b"independent")
        return info

    monkeypatch.setattr(type(temp), "lstat", swap)
    caretaker._discard_remux_temp(path, {"temp": record})
    assert swapped and temp.is_file() and temp.read_bytes() == b"independent"


def test_undo_remux_fallback_arrival_after_link(media_root, monkeypatch):
    dst = media_root / "Lake.mkv"
    temp, record = caretaker._new_remux_temp(dst)
    temp.write_bytes(b"remux")
    temp.rename(dst)
    stamp = {"temp": record, "made": caretaker._fingerprint(dst.stat())}
    expected = caretaker._undo_target(dst, "remux", stamp)
    link = caretaker.os.link
    rename = caretaker.os.rename
    linked = False

    def arrival(src, dest, **kwargs):
        nonlocal linked
        link(src, dest, **kwargs)
        if not linked:
            linked = True
            if dst.exists():
                dst.rename(media_root / "Moved.mkv")
            dst.write_bytes(b"independent arrival")

    # The fixed Undo quarantines by rename even without renameat2. Interpose on either route.
    def after_rename(src, dest):
        nonlocal linked
        rename(src, dest)
        if not linked:
            linked = True
            dst.write_bytes(b"independent arrival")

    monkeypatch.setattr(caretaker.os, "rename", after_rename)
    monkeypatch.setattr(caretaker.ctypes, "CDLL", lambda *a, **kw: SimpleNamespace())
    monkeypatch.setattr(caretaker.os, "link", arrival)
    caretaker._prepare_undo(dst, "remux", stamp, expected)
    assert linked and dst.is_file() and dst.read_bytes() == b"independent arrival"


def test_fallback_keeps_new_source_after_link(media_root, monkeypatch):
    src, dst = media_root / "Lake.mkv", media_root / "Held.mkv"
    src.write_bytes(b"original")
    link = caretaker.os.link

    def swap_after_link(source, target, **kwargs):
        link(source, target, **kwargs)
        src.unlink()
        src.write_bytes(b"independent arrival")

    monkeypatch.setattr(caretaker.ctypes, "CDLL", lambda *a, **kw: SimpleNamespace())
    monkeypatch.setattr(caretaker.os, "link", swap_after_link)
    with pytest.raises(FileExistsError):
        caretaker._rename(src, dst)
    assert src.read_bytes() == b"independent arrival"
    assert dst.read_bytes() == b"original"


def test_fallback_moves_and_refuses_occupied_destination(media_root, monkeypatch):
    src, dst = media_root / "Lake.mkv", media_root / "Held.mkv"
    src.write_bytes(b"original")
    monkeypatch.setattr(caretaker.ctypes, "CDLL", lambda *a, **kw: SimpleNamespace())
    caretaker._rename(src, dst)
    assert not src.exists() and dst.read_bytes() == b"original"
    src.write_bytes(b"independent arrival")
    with pytest.raises(FileExistsError):
        caretaker._rename(src, dst)
    assert src.read_bytes() == b"independent arrival" and dst.read_bytes() == b"original"


def test_remux_temp_ctime_changed(media_root):
    path = media_root / "Lake.mkv"
    temp, record = caretaker._new_remux_temp(path)
    before = temp.stat()
    temp.write_bytes(b"")
    caretaker.os.utime(temp, ns=(before.st_atime_ns, before.st_mtime_ns))
    if temp.stat().st_ctime_ns == before.st_ctime_ns:
        # Coarse or frozen filesystem clock. Simulate an older recorded change time.
        record[-1] -= 1
    caretaker._discard_remux_temp(path, {"temp": record})
    assert temp.is_file()


def test_remux_conflict_during_quarantine_keeps_both_arrivals(media_root, monkeypatch, caplog):
    path = media_root / "Lake.mkv"
    temp, record = caretaker._new_remux_temp(path)
    rename = caretaker.os.rename

    def arrivals(src, dest):
        rename(src, media_root / "Moved.mkv")
        src.write_bytes(b"first arrival")
        rename(src, dest)
        src.write_bytes(b"second arrival")

    monkeypatch.setattr(caretaker.os, "rename", arrivals)
    caretaker._discard_remux_temp(path, {"temp": record})
    assert temp.read_bytes() == b"second arrival"
    assert [p.read_bytes() for p in media_root.glob(".clearstream.quarantine.*")] == [b"first arrival"]
    assert "left a file in quarantine" in caplog.text


def test_incomplete_remux_version_cannot_authorize_undo_or_purge(media_root):
    dst = media_root / "Lake.mkv"
    dst.write_bytes(b"independent")
    stamp = {"made": [dst.stat().st_size, dst.stat().st_mtime]}
    with pytest.raises(caretaker.UndoError):
        caretaker._undo_target(dst, "remux", stamp)
    assert not caretaker._remux_in_place(media_root, {"rel_path": dst.name}, stamp)


def _slow_prune(client, state, monkeypatch):
    assert client.put("/api/caretaker", json={"enabled": False}).status_code == 200
    finished_download(state)
    state.qbit.stall = True
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 0)
    return prune_lake(client)


def test_stale_list(authed, shelf, monkeypatch):
    state, ids = shelf
    _slow_prune(authed, state, monkeypatch)
    original = state.qbit.torrents

    async def finish_after_read(*args, **kwargs):
        snapshot = [dict(t) for t in await original(*args, **kwargs)]
        state.qbit.finish()
        return snapshot

    monkeypatch.setattr(state.qbit, "torrents", finish_after_read)
    title = Title(id="tt1234567", kind="movie", title="Lake")
    answer = asyncio.run(watch.availability(state, title, {DIGEST}, "admin", play=True))
    with pytest.raises(HTTPException) as missing:
        media._resolve(state, ids["Lake"])
    assert missing.value.status_code == 404
    assert not answer["local"] and not answer["downloads"]


def test_undo_lost_ack(authed, shelf, media_root, monkeypatch):
    state, _ = shelf
    create(authed, PRIVATE)
    point(shelf, "Lake", 100)
    assert authed.put("/api/caretaker", json={"enabled": False}).status_code == 200
    finished_download(state)
    action = prune_lake(authed)
    state.qbit.stall = True
    send = state.qbit.set_location

    async def lost(hashes, location):
        await send(hashes, location)
        raise QbitUnavailable("reply lost")

    with monkeypatch.context() as patch:
        patch.setattr(state.qbit, "set_location", lost)
        assert authed.post(f"/api/caretaker/undo/{action}").status_code == 409
    state.qbit.finish()
    state.indexer.scan()
    asyncio.run(caretaker.service(state).tick())
    assert (media_root / "Lake.mkv").is_file()
    assert caretaker._action(state.db, action)["state"] == "restored"
    assert read(authed)["Lake"]["finished"] == 1
    assert not authed.get(URL).json()["held"]


def test_save_path_only(authed, shelf, monkeypatch):
    state, _ = shelf
    action = _slow_prune(authed, state, monkeypatch)
    state.qbit.finish()
    state.qbit.listed[0].pop("content_path")
    assert caretaker.HOLD_FOLDER in state.qbit.listed[0]["save_path"]
    state.indexer.scan()
    asyncio.run(caretaker.service(state).tick())
    assert caretaker._action(state.db, action)["state"] == "held"


def test_completed_downloading(authed, shelf):
    state, ids = shelf
    create(authed, PRIVATE)
    initial = read(authed)["Drift"]["children"][0]["children"]
    earlier = [row["pick"] for row in initial]
    assert all(earlier)
    point(shelf, "Drift.S01E01", 100, days=4)
    point(shelf, "Drift.S01E02", 0, days=5)
    point(shelf, "Drift.S02E01", 100, days=2)
    state.qbit.listed = [dict(hash=DIGEST, name="Drift.S02E01.mkv", content_path="/downloads/Drift.S02E01.mkv",
                              progress=0.35, state="downloading")]
    cards, _ = asyncio.run(playback._continue_watching(state, PRIVATE))
    assert any(c.media.id == ids["Drift.S01E02"] and c.up_next for c in cards)
    first, second = read(authed)["Drift"]["children"]
    source, nxt = first["children"]
    assert (source["pick"], nxt["pick"], nxt["next"]) == (None, None, True)
    assert second["children"][0]["finished"] == 0
    for pick in earlier:
        assert authed.post(URL, json={"pick": pick}).status_code == 409


def test_lost_undo_that_never_started_is_retryable(authed, shelf, monkeypatch):
    state, _ = shelf
    finished_download(state)
    action = prune_lake(authed)

    async def unavailable(*args):
        raise QbitUnavailable("not sent")

    with monkeypatch.context() as patch:
        patch.setattr(state.qbit, "set_location", unavailable)
        assert authed.post(f"/api/caretaker/undo/{action}").status_code == 409
    assert caretaker._action(state.db, action)["state"] == "restoring"
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "held"
    undo_lake(authed, action)


def test_stale_list_only_excludes_the_held_copy(authed, shelf, media_root, monkeypatch):
    state, ids = shelf
    action = _slow_prune(authed, state, monkeypatch)
    title = Title(id="tt1234567", kind="movie", title="Lake")
    before = asyncio.run(watch.availability(state, title, {DIGEST}, "admin", play=True))
    assert before["downloads"][0]["media_ids"] == [ids["Lake"]]
    old = dict(state.qbit.listed[0], state="stalledUP")
    state.qbit.finish()
    asyncio.run(caretaker.settle(state))
    assert caretaker._action(state.db, action)["state"] == "held"
    (media_root / "Lake.mkv").write_bytes(b"replacement")
    state.indexer.scan()
    other = "cd" * 20
    state.qbit.listed = [old, dict(old, hash=other)]
    after = asyncio.run(watch.availability(state, title, {DIGEST, other}, "admin", play=True))
    assert [(d["hash"], d["phase"]) for d in after["downloads"]] == [(other, "ready")]
    assert len(after["local"]) == 1 and after["local"][0]["media"]["id"] != ids["Lake"]


def test_stop_at_download_edge_still_counts_as_partway(authed, shelf):
    state, ids = shelf
    create(authed, PRIVATE)
    point(shelf, "Drift.S01E01", 100, days=4)
    point(shelf, "Drift.S02E01", 97, days=2)
    state.qbit.listed = [dict(hash=DIGEST, name="Drift.S02E01.mkv", content_path="/downloads/Drift.S02E01.mkv",
                              progress=0.97, state="downloading")]
    cards, _ = asyncio.run(playback._continue_watching(state, PRIVATE))
    assert any(c.media.id == ids["Drift.S02E01"] and not c.up_next for c in cards)
    first, second = read(authed)["Drift"]["children"]
    assert not first["children"][1]["next"]
    episode = second["children"][0]
    assert (episode["partway"], episode["finished"], episode["pick"]) == (1, 0, None)


def test_redownload_same_hash_with_different_catalog_title(authed, shelf, media_root):
    state, ids = shelf
    finished_download(state)
    action = prune_lake(authed)
    asyncio.run(state.qbit.delete([DIGEST], delete_files=False))
    # The old file remains in the holding folder. Another download of the same release gets a new id.
    finished_download(state)
    (media_root / "Lake.mkv").write_bytes(b"video" * 500)
    state.indexer.last_run = time.time() - 60  # outside the fixture scan's 20-second cooldown
    title = Title(id="tt1234567", kind="movie", title="Another Name")

    async def polls():
        first = await watch.availability(state, title, {DIGEST}, "admin", play=True)
        await asyncio.gather(*state.indexer._tasks)  # only a scan requested by playback
        second = await watch.availability(state, title, {DIGEST}, "admin", play=True)
        return first, second

    first, answer = asyncio.run(polls())
    assert [[d["phase"] for d in poll["downloads"]] for poll in (first, answer)] == [["finishing"], ["ready"]]
    assert not first["local"]
    with state.db.connect() as conn:
        new_id = conn.execute("SELECT id FROM media WHERE rel_path='Lake.mkv'").fetchone()[0]
    assert new_id != ids["Lake"]
    assert caretaker._action(state.db, action)["state"] == "held"
    assert [m["media"]["id"] for m in answer["local"]] == [new_id]
    assert [(d["phase"], d["media_ids"]) for d in answer["downloads"]] == [("ready", [new_id])]


def test_real_client_lost_undo_reply_before_immediate_settle(authed, shelf, monkeypatch):
    from app import qbit

    state, _ = shelf
    create(authed, PRIVATE)
    point(shelf, "Lake", 100)
    finished_download(state)
    action = prune_lake(authed)
    disk = state.qbit
    disk.stall = True
    now = time.monotonic()
    monkeypatch.setattr(qbit, "time", SimpleNamespace(monotonic=lambda: now))

    async def respond(request):
        if request.url.path == "/api/v2/auth/login":
            return httpx.Response(200, text="Ok.")
        if request.url.path == "/api/v2/torrents/info":
            return httpx.Response(200, json=await disk.torrents())
        assert request.url.path == "/api/v2/torrents/setLocation"
        await disk.set_location([DIGEST], "/downloads")
        raise httpx.ReadTimeout("reply lost", request=request)

    client = QbitClient("http://mock.invalid", "fixture", "unused", transport=httpx.MockTransport(respond))
    state.qbit = client
    try:
        assert authed.post(f"/api/caretaker/undo/{action}").status_code == 409
        assert disk.pending
        asyncio.run(caretaker.settle(state, manual_only=True))
        immediate = caretaker._action(state.db, action)["state"]
        disk.finish()
        now += 2  # the next poll is beyond the client's one-second read cache
        state.indexer.scan()
        asyncio.run(caretaker.settle(state, manual_only=True))
        assert (immediate, caretaker._action(state.db, action)["state"], read(authed)["Lake"]["finished"]) == (
            "restoring", "restored", 1)
    finally:
        state.qbit = disk
        asyncio.run(client.aclose())


def test_stale_save_folder_does_not_leave_play_finishing(authed, shelf, media_root, monkeypatch):
    state, _ = shelf
    folder = media_root / "Films"
    folder.mkdir(exist_ok=True)
    (media_root / "Lake.mkv").rename(folder / "Lake.mkv")
    state.indexer.scan()
    with state.db.connect() as conn:
        conn.execute("UPDATE media SET indexed_at=? WHERE rel_path='Films/Lake.mkv'", (time.time() - 220 * DAY,))
    finished_download(state)
    state.qbit.listed[0].update(content_path="/downloads/Films/Lake.mkv", save_path="/downloads/Films")
    state.qbit.stall = True
    monkeypatch.setattr(caretaker, "MOVE_WAIT", 0)
    prune_lake(authed)
    snapshot = dict(state.qbit.listed[0])
    snapshot.pop("content_path")
    state.qbit.finish()

    async def stale():
        return [snapshot]

    monkeypatch.setattr(state.qbit, "torrents", stale)
    title = Title(id="tt1234567", kind="movie", title="Lake")
    answer = asyncio.run(watch.availability(state, title, {DIGEST}, "admin", play=True))
    assert not answer["local"] and not answer["downloads"]


@pytest.mark.parametrize(("movie_position", "episode_position"), [(97, 97), (45, 97), (45, 45)])
def test_edge_outside_continue_window_does_not_displace_next(authed, shelf, media_root, movie_position, episode_position):
    state, ids = shelf
    create(authed, PRIVATE)
    before = read(authed)["Drift"]["children"][0]["children"]
    point(shelf, "Drift.S01E01", 100, days=4)
    point(shelf, "Drift.S02E01", episode_position, days=2)
    for i in range(50):
        (media_root / f"Feature {i}.mkv").write_bytes(b"video")
    state.indexer.scan()
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username,media_id,position,duration,updated_at) "
                     "SELECT ?,id,?,100,? FROM media WHERE rel_path LIKE 'Feature %'",
                     (PRIVATE, movie_position, time.time() - DAY))
    state.qbit.listed = [dict(hash=DIGEST, name="Drift.S02E01.mkv", content_path="/downloads/Drift.S02E01.mkv",
                              progress=0.97, state="downloading")]
    cards, _ = asyncio.run(playback._continue_watching(state, PRIVATE))
    assert any(c.media.id == ids["Drift.S01E02"] and c.up_next for c in cards)
    first, second = read(authed)["Drift"]["children"]
    source, nxt = first["children"]
    statuses = [authed.post(URL, json={"pick": episode["pick"]}).status_code for episode in before]
    assert (source["pick"], nxt["pick"], nxt["next"], statuses) == (None, None, True, [409, 409])
    assert second["children"][0]["partway"] == 1


# Round 1 (#924): somebody is watching E01 and E02 is already here for them. Autoplay needs it in minutes.
WATCHING = 60 / DAY


def episode_two(client):
    return read(client)["Drift"]["children"][0]["children"][1]


def seeding_episode(state, name="Drift.S01E02", phase="uploading"):
    state.qbit.listed = [dict(hash=DIGEST, name=f"{name}.mkv", progress=1, state=phase, save_path="/downloads",
                              content_path=f"/downloads/{name}.mkv", size=2500)]


def fetched_ahead(state, phase="primed"):
    with state.db.connect() as conn:
        conn.execute("INSERT INTO ready_ahead(username, kind, title_id, season, episode, info_hash, state, created_at) "
                     "VALUES(?,'series','tt7654321',1,2,?,?,?)", (PRIVATE, DIGEST.upper(), phase, time.time() - 600))


@pytest.mark.parametrize(("days", "ahead"), [
    (WATCHING, "primed"), (WATCHING, None), (1, "primed"), (1, "fetching"), (1, "whole"), (1, "yielded")])
def test_the_next_episode_stays_while_somebody_watches(authed, shelf, media_root, days, ahead):
    state, _ = shelf
    seeding_episode(state)
    before = episode_two(authed)
    assert before["pick"] and not before["next"]
    point(shelf, "Drift.S01E01", 60, days=days)
    if ahead:
        fetched_ahead(state, ahead)
    answer = authed.post(URL, json={"pick": before["pick"], "suggested": False})
    assert answer.status_code == 409, answer.text
    assert (media_root / "Drift.S01E02.mkv").exists()
    now = episode_two(authed)
    assert now["next"] and now["in_use"] and now["pick"] is None


@pytest.mark.parametrize(("position", "days"), [(30, WATCHING), (60, 1)])
def test_an_episode_nobody_is_about_to_reach_can_go(authed, shelf, position, days):
    """Early in E01, or stopped yesterday with nothing fetched ahead: E02 is an ordinary copy."""
    state, _ = shelf
    seeding_episode(state)
    point(shelf, "Drift.S01E01", position, days=days)
    now = episode_two(authed)
    assert now["pick"] and not now["next"] and not now["in_use"]


@pytest.mark.parametrize(("phase", "sharing"), [("uploading", True), ("stalledUP", True), ("queuedUP", True),
                                               ("forcedUP", True), ("pausedUP", False), ("stoppedUP", False)])
def test_a_shared_copy_says_so(authed, shelf, phase, sharing):
    state, _ = shelf
    assert episode_two(authed)["sharing"] is False
    seeding_episode(state, phase=phase)
    titles = read(authed)
    season = titles["Drift"]["children"][0]
    assert [e["sharing"] for e in season["children"]] == [False, sharing]
    assert titles["Drift"]["sharing"] is season["sharing"] is sharing
    assert titles["Lake"]["sharing"] is False


@pytest.mark.parametrize("download", [False, True])
@pytest.mark.parametrize("slot", [False, True])
def test_a_linked_holding_folder_is_refused(authed, shelf, media_root, tmp_path, monkeypatch, download, slot):
    """A copy set aside must stay inside the library: a holding folder that is a link leads out of it."""
    state, _ = shelf
    if download:
        finished_download(state)
    outside = tmp_path / "outside"
    outside.mkdir()
    hold = media_root / caretaker.HOLD_FOLDER
    if slot:
        hold.mkdir()
        (hold / "7").symlink_to(outside)
        monkeypatch.setattr(caretaker, "_slot", lambda *_: 7)
    else:
        hold.symlink_to(outside)
    pick = read(authed)["Lake"]["pick"]
    answer = authed.post(URL, json={"pick": pick, "suggested": False})
    assert answer.status_code == 409, answer.text
    assert (media_root / "Lake.mkv").exists() and not list(outside.iterdir())
    if download:
        assert state.qbit.listed[0]["content_path"] == "/downloads/Lake.mkv"


def test_a_linked_slot_is_never_offered(shelf, media_root, tmp_path):
    state, _ = shelf
    outside = tmp_path / "empty"
    outside.mkdir()
    hold = media_root / caretaker.HOLD_FOLDER
    hold.mkdir()
    (hold / "7").symlink_to(outside)
    assert caretaker.free_slot(state, 99) == 99
    (hold / "8").mkdir()
    assert caretaker.free_slot(state, 99) == 8


def test_the_mover_never_follows_a_linked_holding_folder(media_root, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    film = media_root / "Film.mkv"
    film.write_bytes(b"film")
    (media_root / caretaker.HOLD_FOLDER).symlink_to(outside)
    with pytest.raises(caretaker.Leave):
        asyncio.run(caretaker._move(None, {"via": "rename"}, film,
                                    media_root / caretaker.HOLD_FOLDER / "3" / "Film.mkv", ""))
    assert film.exists() and not list(outside.iterdir())
