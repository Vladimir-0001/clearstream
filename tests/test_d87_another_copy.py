"""Bugfinder #87: another copy of a title already on the server (docs/ANOTHER-COPY.md).

The two copies share one place; the keep-both record holds before the download finishes and survives a restart; the
caretaker never sets aside a copy someone is partway through or chose to keep; a full drive is said before any
download; the off switch records and offers nothing.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import caretaker, watch
from app.config import Settings
from app.db import Database
from app.routers.playback import CONTINUE_AFTER
from tests.conftest import FakeQbit, login
from tests.test_d31_caretaker import (
    ARRIVAL,
    CFG,
    add_file,
    held_files,
    make_state,
    media_ids,
    probes,
    ungated,  # noqa: F401 - its autouse fixture: the passes act at once
)

BIG = "Films/Arrival.2016.1080p.mkv"
SMALL = "Arrival.2016.720p.mkv"
RESULT = {
    "provider": "internet_archive",
    "torrent_url": "https://archive.org/download/night_of_the_living_dead/night_of_the_living_dead_archive.torrent",
    "license_name": "Public Domain Mark", "attest_rights": True,
}


def _place(state, username: str, media_id: int, position: float, ago: float = 86400) -> None:
    with state.db.connect() as conn:
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) VALUES(?,?,?,?,?)",
                     (username, media_id, position, 6000, time.time() - ago))


# ----- the caretaker, with auto_dedupe on (CFG)


def test_caretaker_keeps_a_copy_someone_is_partway_through(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody chose to keep two copies, yet a person has an unfinished place in the lesser one: it stays, with its
    place, on every night it is still unfinished."""
    state = make_state(tmp_path)
    big = add_file(state, BIG, 3000)
    small = add_file(state, SMALL, 1000)
    _place(state, "a", small["id"], 2400)
    probes(monkeypatch, ARRIVAL)
    assert CFG["auto_dedupe"] is True
    for _ in range(2):
        assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert media_ids(state) == {big["id"], small["id"]} and held_files(state) == []
    with state.db.connect() as conn:
        assert conn.execute("SELECT position FROM user_playback WHERE media_id=?", (small["id"],)).fetchone()[0] == 2400
    # Finished: the usual tidy goes on (its marks move to the copy kept).
    with state.db.connect() as conn:
        conn.execute("UPDATE user_playback SET position=5900 WHERE media_id=?", (small["id"],))
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    assert media_ids(state) == {big["id"]}


def test_caretaker_keeps_both_copies_chosen_even_after_a_restart(tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """The keep-both record is written when the copy is asked for (before its file exists) and is read from the
    database by a fresh process: no copy of the title is set aside, finished or not."""
    state = make_state(tmp_path)
    big = add_file(state, BIG, 3000)
    assert watch.keep_both_copies(state.db, big["id"])  # the ask: the new copy is still downloading
    restarted = Database(state.db.path)
    restarted.initialize()
    state.db = restarted
    small = add_file(state, SMALL, 1000)  # the download finished
    _place(state, "a", small["id"], 5900)
    probes(monkeypatch, ARRIVAL)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert media_ids(state) == {big["id"], small["id"]} and held_files(state) == []


def test_a_film_without_a_year_is_never_recorded(tmp_path: Path) -> None:
    state = make_state(tmp_path)
    plain = add_file(state, "Home movie.mkv", 10)
    assert watch.keep_both_copies(state.db, plain["id"]) is False
    with state.db.connect() as conn:
        assert watch.kept_copies(conn) == set()


# ----- the add: room first, record before the download finishes, off switch, qBittorrent down


def _two_copies(media_root: Path) -> None:
    for rel, size in ((BIG, 3000), (SMALL, 1000)):
        path = media_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * size)


def _ids(client: TestClient) -> dict[str, int]:
    return {i["rel_path"]: i["id"] for i in client.get("/api/media").json()["items"]}


def test_another_copy_is_recorded_when_asked(authed: TestClient, fake_qbit: FakeQbit, media_root: Path) -> None:
    _two_copies(media_root)
    authed.app.state.cs.indexer.scan()
    big = _ids(authed)[BIG]
    resp = authed.post("/api/torrents/from-result", json=RESULT | {"another_of": big, "size_bytes": 1000})
    assert resp.status_code == 201, resp.text
    with authed.app.state.cs.db.connect() as conn:
        assert watch.kept_copies(conn) == {watch.copy_key_of(conn, big)}


def test_a_full_drive_is_said_before_anything_downloads(authed: TestClient, fake_qbit: FakeQbit, media_root: Path,
                                                        ) -> None:
    _two_copies(media_root)
    authed.app.state.cs.indexer.scan()
    resp = authed.post("/api/torrents/from-result",
                       json=RESULT | {"another_of": _ids(authed)[BIG], "size_bytes": 2**49})
    assert resp.status_code == 507 and "isn't room" in resp.json()["detail"]
    assert not fake_qbit.added
    with authed.app.state.cs.db.connect() as conn:
        assert watch.kept_copies(conn) == set()


def test_qbittorrent_down_says_so_and_records_nothing(authed: TestClient, fake_qbit: FakeQbit,
                                                      media_root: Path) -> None:
    _two_copies(media_root)
    authed.app.state.cs.indexer.scan()
    big = _ids(authed)[BIG]
    fake_qbit.fail_with = httpx.ConnectError("qBittorrent restarting")
    resp = authed.post("/api/torrents/from-result", json=RESULT | {"another_of": big, "size_bytes": 1000})
    fake_qbit.fail_with = None
    assert resp.status_code == 424 and "play files you already have" in resp.json()["detail"], resp.text
    with authed.app.state.cs.db.connect() as conn:
        assert watch.kept_copies(conn) == set()
    # The page still opens and still plays the copy on the server.
    assert authed.get(f"/api/playback/{big}").status_code == 200


def test_off_switch_records_and_offers_nothing(make_client: Callable[[Settings], TestClient], settings: Settings,
                                               fake_qbit: FakeQbit, media_root: Path) -> None:
    client = make_client(settings.model_copy(update={"another_copy": False}))
    login(client)
    _two_copies(media_root)
    client.app.state.cs.indexer.scan()
    resp = client.post("/api/torrents/from-result", json=RESULT | {"another_of": _ids(client)[BIG],
                                                                   "size_bytes": 2**49})
    assert resp.status_code == 201, resp.text  # an ordinary download: no room check of its own, no record
    with client.app.state.cs.db.connect() as conn:
        assert watch.kept_copies(conn) == set()
    assert watch.another_copy_on(client.app.state.cs) is False


# ----- one title, one place


def test_two_copies_share_one_place_and_one_state(authed: TestClient, media_root: Path) -> None:
    _two_copies(media_root)
    authed.app.state.cs.indexer.scan()
    ids = _ids(authed)
    big, small = ids[BIG], ids[SMALL]
    assert watch.keep_both_copies(authed.app.state.cs.db, big)
    # Partway on the small copy: the big one (never played) starts there.
    body = {"position": CONTINUE_AFTER + 600, "duration": 6000}
    assert authed.put(f"/api/playback/{small}", json=body).status_code == 204
    assert authed.get(f"/api/playback/{big}").json()["position"] == CONTINUE_AFTER + 600
    # Carry on on the big copy: the small copy's older place goes; Continue watching shows the title once.
    later = {"position": CONTINUE_AFTER + 900, "duration": 6000, "observed_at": time.time() + 5}
    assert authed.put(f"/api/playback/{big}", json=later).status_code == 204
    rows = authed.get("/api/playback").json()
    assert [r["media"]["id"] for r in rows] == [big]
    assert authed.get(f"/api/playback/{small}").json()["position"] == CONTINUE_AFTER + 900
    # Finishing either copy finishes the title.
    done = {"position": 5900, "duration": 6000, "observed_at": time.time() + 10}
    assert authed.put(f"/api/playback/{small}", json=done).status_code == 204
    assert authed.get("/api/playback").json() == []
    with authed.app.state.cs.db.connect() as conn:
        held = conn.execute("SELECT media_id FROM user_playback WHERE username='admin'").fetchall()
    assert [r[0] for r in held] == [small]


def test_copies_nobody_chose_keep_their_own_places(authed: TestClient, media_root: Path) -> None:
    """Without a keep-both record nothing changes: two copies are two files, as before #87."""
    _two_copies(media_root)
    authed.app.state.cs.indexer.scan()
    ids = _ids(authed)
    body = {"position": CONTINUE_AFTER + 600, "duration": 6000}
    assert authed.put(f"/api/playback/{ids[SMALL]}", json=body).status_code == 204
    assert authed.get(f"/api/playback/{ids[BIG]}").json()["position"] == 0


def test_title_page_marks_kept_copies_with_the_newest_place(tmp_path: Path) -> None:
    items = [
        {"media": {"rel_path": BIG, "size": 3000}, "position": 0, "duration": 0, "played_at": None, "hidden": False},
        {"media": {"rel_path": SMALL, "size": 1000}, "position": 2400, "duration": 6000, "played_at": 100.0,
         "hidden": False},
        {"media": {"rel_path": "Other.Film.2001.mkv", "size": 5}, "position": 0, "duration": 0, "played_at": None,
         "hidden": False},
    ]
    key = watch._copy_key_json(BIG, "video")
    watch.share_place(items, {key})
    assert items[0]["kept_copy"] and items[1]["kept_copy"] and "kept_copy" not in items[2]
    assert items[0]["position"] == 2400 and items[0]["shared_place"] and "shared_place" not in items[1]


# ----- desk round 1: a short play never removes a long place (M1); another cut keeps its own place (M2)


def _row(state, username: str, media_id: int) -> tuple | None:
    with state.db.connect() as conn:
        row = conn.execute("SELECT position, duration FROM user_playback WHERE username=? AND media_id=?",
                           (username, media_id)).fetchone()
    return None if row is None else tuple(row)


def test_a_few_seconds_on_the_other_copy_keep_the_long_place(authed: TestClient, media_root: Path) -> None:
    """M1: the small copy is at 4200 of 6000 (yesterday); the big copy's first save is 10 s (Start over, an old
    client, a resume that failed). The long place stays, and both copies still answer it."""
    _two_copies(media_root)
    authed.app.state.cs.indexer.scan()
    ids = _ids(authed)
    big, small = ids[BIG], ids[SMALL]
    assert watch.keep_both_copies(authed.app.state.cs.db, big)
    _place(authed.app.state.cs, "admin", small, 4200)
    assert authed.put(f"/api/playback/{big}", json={"position": 10, "duration": 6000}).status_code == 204
    assert _row(authed.app.state.cs, "admin", small) == (4200, 6000)
    assert authed.get(f"/api/playback/{small}").json()["position"] == 4200
    assert authed.get(f"/api/playback/{big}").json()["position"] == 4200


def test_tidy_never_removes_a_long_place_for_a_short_one(tmp_path: Path) -> None:
    state = make_state(tmp_path)
    big = add_file(state, BIG, 3000)
    small = add_file(state, SMALL, 1000)
    assert watch.keep_both_copies(state.db, big["id"])
    _place(state, "a", small["id"], 4200)
    _place(state, "a", big["id"], 10, ago=1)
    with state.db.connect() as conn:
        assert watch.tidy_copy_points(conn, "a", big["id"]) == 0
    assert _row(state, "a", small["id"]) == (4200, 6000)
    # Past the line on the newer copy: the older place goes (one place per title).
    with state.db.connect() as conn:
        conn.execute("UPDATE user_playback SET position=4500 WHERE media_id=?", (big["id"],))
        assert watch.tidy_copy_points(conn, "a", big["id"]) == 1
    assert _row(state, "a", small["id"]) is None


def test_another_edition_keeps_its_own_place(tmp_path: Path) -> None:
    """M2: Extended (or Part 2) shares the plain film's title key but is another cut: never a sibling."""
    state = make_state(tmp_path)
    big = add_file(state, BIG, 3000)
    extended = add_file(state, "Arrival.2016.Extended.Cut.720p.mkv", 1000)
    assert watch.keep_both_copies(state.db, big["id"])
    with state.db.connect() as conn:
        assert watch.kept_siblings(conn, big["id"]) == []
        assert watch.kept_siblings(conn, extended["id"]) == []
    assert watch.edition_words("Kill.Bill.Vol.2.2004.mkv") != watch.edition_words("Kill.Bill.Vol.1.2004.mkv")
    assert watch.edition_words("Glass.Meridian.1982.Directors.Cut.mkv") == {"directors"}


def test_copies_of_different_lengths_keep_their_own_places(tmp_path: Path) -> None:
    """M2: same name, 300 s apart (a production pair): no shared place, nothing tidied."""
    state = make_state(tmp_path)
    big = add_file(state, BIG, 3000)
    small = add_file(state, SMALL, 1000)
    assert watch.keep_both_copies(state.db, big["id"])
    _place(state, "a", small["id"], 4200)
    with state.db.connect() as conn:
        assert watch.shared_point(conn, "a", big["id"], 6300) is None
        assert watch.shared_point(conn, "a", big["id"], 6030)[0] == 4200  # within 60 s: one cut
        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at) "
                     "VALUES('a',?,4500,6300,?)", (big["id"], time.time()))
        assert watch.tidy_copy_points(conn, "a", big["id"]) == 0
    assert _row(state, "a", small["id"]) == (4200, 6000)


def test_a_glance_or_an_old_place_does_not_hold_a_copy_forever(tmp_path: Path) -> None:
    state = make_state(tmp_path)
    small = add_file(state, SMALL, 1000)
    _place(state, "a", small["id"], 10)  # a few seconds' look
    _place(state, "b", small["id"], 2400, ago=200 * 86400)  # partway, long ago
    with state.db.connect() as conn:
        assert watch.partway(conn, small["id"]) is False
        conn.execute("UPDATE user_playback SET updated_at=? WHERE username='b'", (time.time() - 86400,))
        assert watch.partway(conn, small["id"]) is True


def test_a_sharper_copy_of_another_edition_still_keeps_the_original(authed: TestClient, fake_qbit: FakeQbit,
                                                                      media_root: Path, tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """Round 2: the picker can choose an EXTENDED copy; the caretaker's key ignores edition words and its length
    check allows 5%, so the keep-both mark must be saved anyway, or the person's copy is set aside overnight."""
    _two_copies(media_root)
    authed.app.state.cs.indexer.scan()
    resp = authed.post("/api/torrents/from-result", json=RESULT | {"another_of": _ids(authed)[BIG], "size_bytes": 1000,
                                                                   "title": "Arrival 2016 EXTENDED 720p"})
    assert resp.status_code == 201, resp.text
    with authed.app.state.cs.db.connect() as conn:
        marks = watch.kept_copies(conn)
    # The same marks on the caretaker's own library, once the download lands (5800 s: within its 5%).
    state = make_state(tmp_path)
    big = add_file(state, BIG, 3000)
    extended = add_file(state, "Arrival.2016.EXTENDED.720p.mkv", 1000, duration=5800.0)
    with state.db.connect() as conn:
        for key in marks:
            conn.execute("INSERT INTO kept_copies(key, media_id, at) VALUES (?,?,?)", (key, big["id"], time.time()))
    probes(monkeypatch, ARRIVAL | {"Arrival.2016.EXTENDED.720p.mkv": {"tier": 720, "audio": ["en"]}})
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 0
    assert media_ids(state) == {big["id"], extended["id"]} and held_files(state) == []
