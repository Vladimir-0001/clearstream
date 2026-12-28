"""Day 41 (docs/REVISION-2026-12-13.md findings 4 and 3; docs/STREAMING.md "Day 41: Hide, Undo and an account's
lifetime", docs/SECURITY.md "Day 41: a queued save belongs to one account's lifetime").

Finding 4: Hide and Undo waited for a queued save of the same point (``Saves.settle``) but ignored its False. A save
held on the disk while the database itself was free let Hide answer 204, and the save then landed after it and brought
the dismissed title back. Now an expired ordering wait answers the existing retryable 503 and changes nothing.

Finding 3: a queued save and the playback read-back named the account only by its name. A member deleted and created
again with the same name while a save waited on the disk got the old account's point: written into the new account
(the commit checked only that some account of that name existed) and read back from memory meanwhile. Queued work now
carries the account's generation (``users.generation``, from a counter that never repeats) and is compared at read
and at commit.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.routers import playback
from tests.helpers import wait_until
from tests.test_accounts import create, member
from tests.test_d14_server import named_afresh  # noqa: F401 - fixture
from tests.test_d32_caretaker_router import ungated  # noqa: F401 - autouse: the caretaker's pass acts at once
from tests.test_episodes_library import net  # noqa: F401 - fixture: Kestrelyn and Mr Halfway on the NAS
from tests.test_ratings import rated  # noqa: F401 - fixture

# These races need fresh accounts and real verification. Cost and upgrade policy
# have their own tests without this fixture (including test_security_secrets).
pytestmark = pytest.mark.usefixtures("fixture_account_cost")


def _video(client: TestClient) -> tuple[str, int]:
    client.app.state.cs.indexer.scan()
    mid = client.get("/api/media?kind=video").json()["items"][0]["id"]
    return f"/api/playback/{mid}", int(mid)


def _row(state: Any, mid: int, username: str = "admin") -> dict[str, Any] | None:
    with state.db.connect() as conn:
        row = conn.execute("SELECT position, hidden FROM user_playback WHERE media_id=? AND username=?",
                           (mid, username)).fetchone()
    return None if row is None else dict(row)


def _from_before_the_upgrade(conn: sqlite3.Connection, name: str) -> None:
    """``name`` as an account made by the release before (generation 0). On that release itself every account is."""
    try:
        conn.execute("UPDATE users SET generation=0 WHERE username=?", (name,))
    except sqlite3.OperationalError as exc:
        if "no such column: generation" not in str(exc):
            raise


def _answer(call: Callable[[], httpx.Response]) -> httpx.Response:
    """The route's answer, or the 500 the release before gave (the test client raises the server's exception)."""
    try:
        return call()
    except sqlite3.OperationalError as exc:
        return httpx.Response(500, text=f"500 ({exc})")


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """The save writer held on the disk (its write waits for this event) while the database itself stays free."""
    release, real = threading.Event(), playback._write_point

    def stuck(conn: Any, params: tuple[Any, ...]) -> None:
        release.wait(10)
        real(conn, params)

    monkeypatch.setattr(playback, "_write_point", stuck)
    yield release
    release.set()


# ----- finding 4: Hide and Undo stay honest while a save waits


@pytest.mark.parametrize("earlier", [True, False], ids=["a-point-on-disk", "no-row-yet"])
def test_hide_while_a_save_waits_answers_503_and_the_title_stays_hidden_after_the_retry(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch, held: threading.Event, earlier: bool) -> None:
    """Before: the ordering wait expired, Hide wrote hidden=1 and answered 204, then the waiting save (600 s further
    on) landed with hidden=0: the title was back in Continue watching."""
    state = authed.app.state.cs
    monkeypatch.setattr(playback, "SAVE_WAIT_MS", 400)
    path, mid = _video(authed)
    if earlier:
        held.set()
        assert authed.put(path, json={"position": 100, "duration": 3600}).status_code == 204
        assert state._saves.settle(("admin", mid), 5)
        held.clear()
    assert authed.put(path, json={"position": 700, "duration": 3600}).status_code == 204  # journaled, waiting
    resp = authed.delete(path)
    assert resp.status_code == 503, "the save still waiting would undo this Hide"
    assert resp.headers["Retry-After"] == "5" and resp.json()["reason"] == "disk"
    assert _row(state, mid) == ({"position": 100, "hidden": 0} if earlier else None), "a 503 changed nothing"
    held.set()
    assert state._saves.settle(("admin", mid), 5)
    assert authed.delete(path).status_code == 204, "the app's retry once the save landed"
    assert _row(state, mid) == {"position": 700, "hidden": 1}
    assert all(c["media"]["id"] != mid for c in authed.get("/api/playback").json())


def test_undo_while_a_save_waits_answers_503_then_restores(authed: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                          held: threading.Event) -> None:
    state = authed.app.state.cs
    monkeypatch.setattr(playback, "SAVE_WAIT_MS", 400)
    path, mid = _video(authed)
    held.set()
    assert authed.put(path, json={"position": 600, "duration": 3600}).status_code == 204
    assert state._saves.settle(("admin", mid), 5)
    assert authed.delete(path).status_code == 204
    held.clear()
    assert authed.put(path, json={"position": 610, "duration": 3600}).status_code == 204  # within 30 s: stays hidden
    resp = authed.post(f"{path}/restore")
    assert resp.status_code == 503, "Undo answered before the save it follows"
    assert _row(state, mid) == {"position": 600, "hidden": 1}
    held.set()
    assert state._saves.settle(("admin", mid), 5)
    assert authed.post(f"{path}/restore").status_code == 204
    assert _row(state, mid) == {"position": 610, "hidden": 0}


def test_hide_with_a_free_writer_is_unchanged(authed: TestClient) -> None:
    state = authed.app.state.cs
    path, mid = _video(authed)
    assert authed.put(path, json={"position": 600, "duration": 3600}).status_code == 204
    assert authed.delete(path).status_code == 204
    assert _row(state, mid) == {"position": 600, "hidden": 1}
    assert authed.post(f"{path}/restore").status_code == 204
    assert _row(state, mid) == {"position": 600, "hidden": 0}


# ----- finding 3: a queued save belongs to one account's lifetime


def _gone_and_back(authed: TestClient, name: str = "sister") -> TestClient:
    """The administrator deletes ``name`` and creates it again: a new account with the old name, signed in."""
    authed.app.state.cs.auth.delete_user(name)
    create(authed, name)
    return member(authed, name)


def test_an_account_made_again_never_reads_nor_gets_the_old_ones_waiting_point(authed: TestClient,
                                                                             held: threading.Event) -> None:
    """Before: the new account's player resumed at 20:34, the old account's place held on the disk (``pending`` by
    name), and once the disk let it the point was written into the new account (the commit checked only that an
    account of that name existed)."""
    state = authed.app.state.cs
    create(authed, "sister")
    old = member(authed, "sister")
    path, mid = _video(authed)
    assert old.put(path, json={"position": 1234, "duration": 3600}).status_code == 204  # journaled, held on the disk
    new = _gone_and_back(authed)
    assert new.get(path).json()["position"] == 0, "the new account read the old one's place"
    held.set()
    assert state._saves.settle(("sister", mid), 5)
    assert _row(state, mid, "sister") is None, "the old account's point was written into the new one"
    assert new.get(path).json()["position"] == 0
    assert new.put(path, json={"position": 60, "duration": 3600}).status_code == 204  # its own saves work as ever
    assert state._saves.settle(("sister", mid), 5)
    assert _row(state, mid, "sister") == {"position": 60, "hidden": 0}


def test_a_restart_inside_the_stall_replays_the_old_point_to_nobody(make_client, settings, held: threading.Event,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """The journal's record carries the generation too: a restart replays the old account's point, the name is deleted
    and made again while the disk still holds it, and the new account neither reads it back nor gets it."""
    from app import saves
    from tests.conftest import login

    monkeypatch.setattr(saves, "EXIT_FLUSH", 0.2)  # the restart comes long before the stall ends
    first = make_client(settings)
    login(first)
    create(first, "sister")
    path, mid = _video(first)
    assert member(first, "sister").put(path, json={"position": 1234, "duration": 3600}).status_code == 204
    first.__exit__(None, None, None)  # the deploy's restart, the disk still stalled
    again = make_client(settings)
    login(again)
    state = again.app.state.cs
    assert member(again, "sister").get(path).json()["position"] == 1234  # replayed: the same account reads it back
    new = _gone_and_back(again)
    assert new.get(path).json()["position"] == 0, "the replayed point was read back by the new account"
    held.set()
    assert state._saves.settle(("sister", mid), 5)
    assert first.app.state.cs._saves.settle(("sister", mid), 5)  # the stopped server's writer too
    assert _row(state, mid, "sister") is None, "the replayed point was written into the new account"


def test_a_record_from_before_the_generation_still_replays_for_its_account(authed: TestClient) -> None:
    """Compatibility: a journal line written by the release before (no ``generation``) is the generation every
    account had then (0), so an account that is still the same gets it; one made since does not."""
    import json

    state = authed.app.state.cs
    for name in ("sister", "cousin"):
        create(authed, name)
    with state.db.connect() as conn:
        _from_before_the_upgrade(conn, "sister")
    path, mid = _video(authed)
    now = time.time()

    def line(name: str, position: float) -> str:
        params = [name, mid, position, 3600, now, 0, None, name, 0, name]
        return json.dumps({"key": [name, mid], "position": position, "duration": 3600, "updated_at": now,
                           "params": params})

    journal = playback._saves(state).journal
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(line("sister", 700) + "\n" + line("cousin", 800) + "\n")
    assert playback.replay_saves(state) == 2
    assert member(authed, "sister").get(path).json()["position"] == 700
    assert member(authed, "cousin").get(path).json()["position"] == 0, "a line from before cousin was made"
    assert state._saves.flush(5)
    assert _row(state, mid, "sister") == {"position": 700, "hidden": 0}
    assert _row(state, mid, "cousin") is None


def test_the_new_accounts_hide_is_neither_held_up_nor_undone_by_the_old_ones_point(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch, held: threading.Event) -> None:
    """Before: the new account's Hide waited for the old account's point (settle by name) and answered 503 for a save
    that wasn't hers; and once it landed, it was her row."""
    state = authed.app.state.cs
    monkeypatch.setattr(playback, "SAVE_WAIT_MS", 400)
    create(authed, "sister")
    path, mid = _video(authed)
    assert member(authed, "sister").put(path, json={"position": 1234, "duration": 3600}).status_code == 204
    new = _gone_and_back(authed)
    assert new.delete(path).status_code == 204, "the new account's Hide waited for the old account's save"
    held.set()
    assert state._saves.settle(("sister", mid), 5)
    assert _row(state, mid, "sister") == {"position": 0, "hidden": 1}, "the old point landed on the new account"


def test_the_new_accounts_save_is_never_dropped_for_the_old_ones_newer_stamp(authed: TestClient,
                                                                            held: threading.Event) -> None:
    """Before: the new account's first save, seen a moment before the old account's last one (``observed_at``, a
    phone's clock), was 'older than the point waiting' for that name and answered at once without being written."""
    state = authed.app.state.cs
    create(authed, "sister")
    path, mid = _video(authed)
    assert member(authed, "sister").put(path, json={"position": 1234, "duration": 3600}).status_code == 204
    new = _gone_and_back(authed)
    seen = time.time() - 20
    assert new.put(path, json={"position": 60, "duration": 3600, "observed_at": seen}).status_code == 204
    assert new.get(path).json()["position"] == 60
    held.set()
    assert state._saves.settle(("sister", mid), 5)
    assert _row(state, mid, "sister") == {"position": 60, "hidden": 0}, "the new account's save was dropped"


def test_the_administrators_saves_are_unchanged(authed: TestClient, held: threading.Event) -> None:
    """The administrator has no ``users`` row: generation 0, read back and written as before."""
    state = authed.app.state.cs
    path, mid = _video(authed)
    assert authed.put(path, json={"position": 321, "duration": 3600}).status_code == 204
    assert authed.get(path).json()["position"] == 321
    held.set()
    assert state._saves.settle(("admin", mid), 5)
    assert _row(state, mid) == {"position": 321, "hidden": 0}


def test_a_name_made_again_gets_a_generation_never_used_before(authed: TestClient, held: threading.Event) -> None:
    """An account made between the two accounts doesn't make the new one's identity the old one's: the old account's
    point, queued on the disk, never lands in the new account's account; then the numbers themselves."""
    state = authed.app.state.cs

    def generation(name: str) -> int:
        with state.db.connect() as conn:
            return int(conn.execute("SELECT generation FROM users WHERE username=?", (name,)).fetchone()[0])

    create(authed, "sister")
    path, mid = _video(authed)
    assert member(authed, "sister").put(path, json={"position": 1234, "duration": 3600}).status_code == 204
    create(authed, "cousin")
    state.auth.delete_user("sister")
    create(authed, "sister")
    held.set()
    assert state._saves.settle(("sister", mid), 5)
    assert _row(state, mid, "sister") is None, "the old sister's queued point landed in the new sister's account"
    create(authed, "aunt")
    state.auth.delete_user("aunt")
    first = generation("cousin")
    create(authed, "aunt")
    assert first >= 1 and generation("aunt") > generation("sister") > first


def test_undo_never_gives_a_deleted_accounts_point_to_the_name_made_again(tmp_path, monkeypatch) -> None:
    """Caretaker Undo: the set-aside's snapshot of the resume points was read, the account deleted (its scrub of the
    stamps ran before the stamp was written), and then the stamp written with its point. Undo checked only the name,
    so the account made again got the old one's point. The snapshot carries each member's generation now."""
    import asyncio

    from app import caretaker
    from tests.test_d32_caretaker_router import CFG, accounts, finished_pair, points, progress, through_router

    state, small, _got = finished_pair(tmp_path, monkeypatch)
    auth = accounts(state, "kid", "mum")
    through_router(state)
    progress(state, small["id"], "kid", 5734.0, 1000.0)
    progress(state, small["id"], "mum", 5800.0, 2000.0)
    real = caretaker._resume_points

    def then_deleted(db: Any, media_id: int) -> list[list[Any]]:
        snapshot = real(db, media_id)
        auth.delete_user("kid")  # between the snapshot and the stamp's write
        return snapshot

    monkeypatch.setattr(caretaker, "_resume_points", then_deleted)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    auth.create_user("kid", "another long password")
    asyncio.run(caretaker.undo(state, action))
    assert points(state, small["rel"]) == {"mum": (5800.0, 2000.0)}, "the new kid got the old kid's place"


def test_undo_still_gives_back_a_stamp_written_before_the_generation(tmp_path, monkeypatch) -> None:
    """Compatibility: a stamp from the release before has five items per point; an account from before the upgrade
    (generation 0) still gets its point back."""
    import asyncio
    import json

    from app import caretaker
    from tests.test_d32_caretaker_router import CFG, accounts, finished_pair, points, progress, through_router

    state, small, _got = finished_pair(tmp_path, monkeypatch)
    accounts(state, "mum")
    through_router(state)
    progress(state, small["id"], "mum", 5800.0, 2000.0)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    with state.db.connect() as conn:
        _from_before_the_upgrade(conn, "mum")
        stamp = json.loads(conn.execute("SELECT stamp FROM caretaker_actions WHERE id=?", (action,)).fetchone()[0])
        stamp["resume"] = [p[:5] for p in stamp["resume"]]
        conn.execute("UPDATE caretaker_actions SET stamp=? WHERE id=?", (json.dumps(stamp), action))
    asyncio.run(caretaker.undo(state, action))
    assert points(state, small["rel"]) == {"mum": (5800.0, 2000.0)}


def test_undo_reads_a_six_item_stamp_as_provisional_without_a_generation(tmp_path, monkeypatch) -> None:
    """Round 10 (the restack onto #634): the default's stamps have six items per point, the sixth the verification
    bit (``provisional``). Day 41 adds the generation as a seventh. A six-item stamp is therefore read as provisional,
    generation 0: an account from before the upgrade gets its point back with its verification bit as stamped."""
    import asyncio
    import json

    from app import caretaker
    from tests.test_d32_caretaker_router import CFG, accounts, finished_pair, points, progress, through_router

    state, small, _got = finished_pair(tmp_path, monkeypatch)
    accounts(state, "mum")
    through_router(state)
    progress(state, small["id"], "mum", 5800.0, 2000.0)
    assert asyncio.run(caretaker.Caretaker(state).dedupe_pass(CFG)) == 1
    action = caretaker.lately(state.db)[0][0]["id"]
    with state.db.connect() as conn:
        _from_before_the_upgrade(conn, "mum")
        stamp = json.loads(conn.execute("SELECT stamp FROM caretaker_actions WHERE id=?", (action,)).fetchone()[0])
        assert [len(p) for p in stamp["resume"]] == [7], "a day-41 stamp holds provisional and the generation"
        stamp["resume"] = [[*p[:5], 0] for p in stamp["resume"]]
        conn.execute("UPDATE caretaker_actions SET stamp=? WHERE id=?", (json.dumps(stamp), action))
    asyncio.run(caretaker.undo(state, action))
    assert points(state, small["rel"]) == {"mum": (5800.0, 2000.0)}
    with state.db.connect() as conn:
        assert {r[0] for r in conn.execute("SELECT provisional FROM user_playback WHERE username='mum'")} == {0}


# ----- pentest cycle 34 (docs/SECURITY.md "Day 41"): PT-108 and PT-109 through the routes the pentest used, PT-111


def test_pt108_through_the_admin_routes_nothing_of_the_old_account_reaches_the_new_one(
        authed: TestClient, held: threading.Event) -> None:
    """PT-108 (cycle 34's repro): the account deleted with ``DELETE /api/admin/accounts/{name}`` during a stalled write
    and the name made again. Before: the new account read 4321 s back, the point landed in its user_playback, the
    title stood in its Continue watching, and that landed row opened the old account's download to it
    (``media._member_of``)."""
    from app.routers import media

    state = authed.app.state.cs
    create(authed, "pt34old")
    old = member(authed, "pt34old")
    path, mid = _video(authed)
    assert old.put(path, json={"position": 4321, "duration": 6000}).status_code == 204  # journaled, held on the disk
    assert authed.delete("/api/admin/accounts/pt34old").status_code == 204
    create(authed, "pt34old")  # a different person, same name
    new = member(authed, "pt34old")
    assert new.get(path).json()["position"] == 0, "the new account read the deleted account's waiting point"
    held.set()
    assert state._saves.settle(("pt34old", mid), 5)
    assert _row(state, mid, "pt34old") is None, "the deleted account's point landed in the new account"
    assert all(int(i["media"]["id"]) != mid for i in new.get("/api/playback").json()), "in its Continue watching"
    assert not media._member_of(state, "pt34old", mid, [media.NO_HASH]), "the old download opened to the new account"


def test_pt109_the_new_accounts_hide_answers_503_while_its_own_save_waits_then_holds(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch, held: threading.Event) -> None:
    """PT-109 (cycle 34's third test): the new account saves 2000 s and hides while the disk holds both points. Before:
    Hide answered 204, then the queued save landed with hidden=0 and the title came back. Now the 503 changes
    nothing, the old account's 3000 s never lands, and the app's retry hides it for good."""
    state = authed.app.state.cs
    monkeypatch.setattr(playback, "SAVE_WAIT_MS", 400)
    create(authed, "pt34old")
    old = member(authed, "pt34old")
    path, mid = _video(authed)
    assert old.put(path, json={"position": 3000, "duration": 6000}).status_code == 204
    assert authed.delete("/api/admin/accounts/pt34old").status_code == 204
    create(authed, "pt34old")
    new = member(authed, "pt34old")
    assert new.put(path, json={"position": 2000, "duration": 6000}).status_code == 204  # the new person watches
    hide = new.delete(path)
    assert hide.status_code == 503 and hide.headers["Retry-After"] == "5", "Hide answered while its save waited"
    assert _row(state, mid, "pt34old") is None, "a 503 changed nothing"
    held.set()
    assert state._saves.settle(("pt34old", mid), 5)
    assert _row(state, mid, "pt34old") == {"position": 2000, "hidden": 0}, "the old account's 3000 s landed"
    assert new.delete(path).status_code == 204, "the app's retry"
    assert _row(state, mid, "pt34old") == {"position": 2000, "hidden": 1}
    assert all(int(i["media"]["id"]) != mid for i in new.get("/api/playback").json()), "the title came back"


def test_pt111_account_create_and_delete_answer_503_while_the_database_is_held(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """PT-111: with another writer holding the lock past the busy wait, POST /api/admin/accounts answered 500 after
    ~10 s and the delete 500 after ~5 s. Now the retryable 503 with Retry-After, nothing changed, and the retry
    once the lock is free does it."""
    from app import db as dbmod
    from tests.test_d6_login import hold_write_lock

    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_MS", 200)
    state = authed.app.state.cs
    create(authed, "pt34gone")
    holder = hold_write_lock(authed, 3.0)
    made = _answer(lambda: authed.post("/api/admin/accounts",
                                       json={"username": "pt34new", "password": "a-long-enough-password-41"}))
    gone = _answer(lambda: authed.delete("/api/admin/accounts/pt34gone"))
    still_held = holder.is_alive()
    holder.join()
    assert still_held, "the requests outlasted the held lock: the test proves nothing"
    for resp in (made, gone):
        assert resp.status_code == 503, f"answered {resp.status_code}: {resp.text}"
        assert resp.headers["Retry-After"] == "5"
    assert not state.auth.account_exists("pt34new") and state.auth.account_exists("pt34gone"), "a 503 changed nothing"
    assert authed.post("/api/admin/accounts",
                       json={"username": "pt34new", "password": "a-long-enough-password-41"}).status_code == 201
    assert authed.delete("/api/admin/accounts/pt34gone").status_code == 204
    assert state.auth.account_exists("pt34new") and not state.auth.account_exists("pt34gone")


# ----- Day 41 user team P1: Hide on an episode takes the whole show out of Continue watching


def test_p1_a_hidden_episode_takes_its_show_away_until_it_is_played_again(authed: TestClient, media_root) -> None:
    from tests.test_d10_resume import _cards, _show, _watch

    ids = _show(authed, media_root)
    _watch(authed, ids["S02E01"], 627, 30, duration=1500)  # beta-user2: VIP S2 E1 at 10:27, 18 min left
    _watch(authed, ids["S02E02"], 600, 20, duration=1500)
    _watch(authed, ids["Resume Film (2020)"], 600, 10, duration=5400)
    assert _cards(authed) == ["Resume Film (2020).mkv", "Resume Show S02E02.mkv"]
    assert authed.delete(f"/api/playback/{ids['S02E02']}").status_code == 204
    # Was ["Resume Film (2020).mkv", "Resume Show S02E01.mkv"]: the show back one episode earlier on every screen.
    assert _cards(authed) == ["Resume Film (2020).mkv"], "the hidden show came back one episode earlier"
    assert authed.post(f"/api/playback/{ids['S02E02']}/restore").status_code == 204
    assert _cards(authed) == ["Resume Film (2020).mkv", "Resume Show S02E02.mkv"], "Undo brings back what was there"
    assert authed.delete(f"/api/playback/{ids['S02E02']}").status_code == 204
    _watch(authed, ids["S02E01"], 640, 1, duration=1500)  # played again: listed, as the episode played last
    assert _cards(authed) == ["Resume Show S02E01.mkv", "Resume Film (2020).mkv"]


def test_p1_a_hidden_episode_after_a_finish_lists_no_next_episode(authed: TestClient, media_root) -> None:
    from tests.test_d10_resume import _cards, _show, _watch

    ids = _show(authed, media_root)
    _watch(authed, ids["S01E03"], 1500, 30, duration=1500)  # watched to the end: S2 E1 is the show's next card
    assert _cards(authed) == ["Resume Show S02E01.mkv"]
    _watch(authed, ids["S02E02"], 600, 20, duration=1500)  # then a later episode, hidden
    assert authed.delete(f"/api/playback/{ids['S02E02']}").status_code == 204
    # Was ["Resume Show S02E01.mkv"]: S1 E3's next episode stood in for the hidden card.
    assert _cards(authed) == []
    _watch(authed, ids["S02E03"], 1500, 5, duration=1500)  # a later finish moves the show on again
    assert _cards(authed) == []  # S2 E3 is the show's last episode: nothing next, and the hidden one stays out


# ----- Day 41 round 2 (the desk's review of c478d9a3): P1-a to P2-c


@pytest.mark.parametrize("change", ["undo", "hide", "hide-placeholder"])
def test_r2_p1a_a_hide_or_undo_held_while_the_name_is_made_again_changes_nothing_of_the_new_account(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    """P1-a: Hide and Undo checked the generation at the ordering wait (``settle``) and then wrote by name. The old
    account's request held there while the name was deleted and made again flipped the new account's flag (her hidden
    title back, or her visible one gone), or gave her a hidden 0:00 placeholder. Now the write is for the request's
    generation only and nothing of the new account changes. Round 5: the request's account is gone by the time it
    answers, so the response guard (``middleware.AccountGuard``) answers 401 where round 2 answered 204."""
    state = authed.app.state.cs
    create(authed, "sister")
    old = member(authed, "sister")
    path, mid = _video(authed)
    if change != "hide-placeholder":  # Hide on a point of her own takes the UPDATE path, a next episode the INSERT
        assert old.put(path, json={"position": 1234, "duration": 3600}).status_code == 204
        assert state._saves.settle(("sister", mid), 5)
        if change == "undo":
            assert old.delete(path).status_code == 204
    writer = playback._saves(state)
    real, made = writer.settle, []

    def made_again_meanwhile(key: Any, timeout: float, *generation: int | None) -> bool:
        if not made:  # the old request is past sign-in and held here: the name goes and comes back
            made.append(True)

            def own_point() -> None:
                if change != "hide-placeholder":
                    with state.db.connect() as conn:  # the new account's own point: hidden (Undo) or listed (Hide)
                        conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at, "
                                     "hidden) VALUES('sister', ?, 600, 3600, ?, ?)",
                                     (mid, time.time(), 1 if change == "undo" else 0))

            _made_again(state, own_point)
        return real(key, timeout, *generation)

    monkeypatch.setattr(writer, "settle", made_again_meanwhile)
    resp = old.post(f"{path}/restore") if change == "undo" else old.delete(path)
    _settled()
    assert made and resp.status_code == 401, resp.text  # was 204 until round 5's response guard
    expected = {"undo": {"position": 600, "hidden": 1}, "hide": {"position": 600, "hidden": 0},
                "hide-placeholder": None}[change]
    assert _row(state, mid, "sister") == expected, "the old account's request changed the new account's point"


def test_r2_p1b_a_read_in_flight_for_the_old_account_is_never_shared_with_the_name_made_again(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """P1-b: a Continue watching read still running was shared by (name, view). The old account's read, held on a slow
    database while the name was deleted and made again, answered the new account's: the old account's 700 s card.
    Removing or making an account now starts that name's reads afresh. Round 5: the old read answers 401 (its account
    is gone when it answers) where round 2 answered the old account's own card."""
    import asyncio

    create(authed, "sister")
    old = member(authed, "sister")
    path, mid = _video(authed)
    assert old.put(path, json={"position": 700, "duration": 3600}).status_code == 204
    assert authed.app.state.cs._saves.settle(("sister", mid), 5)
    reading, watching = playback._continue_watching, playback._watching
    entered, second, release = threading.Event(), threading.Event(), threading.Event()
    calls: list[str] = []

    async def slow_first(state: Any, username: str) -> Any:
        got = await reading(state, username)  # the old account's read, made before it is removed
        if not entered.is_set():
            entered.set()
            await asyncio.to_thread(release.wait, 10)  # and still running (a slow disk) when the name comes back
        return got

    async def counted(state: Any, username: str, reuse: float = 0.0) -> Any:
        calls.append(username)
        if len(calls) == 2:  # the new account's read reached the sharing check (no await before it)
            second.set()
        return await watching(state, username, reuse)

    monkeypatch.setattr(playback, "_continue_watching", slow_first)
    monkeypatch.setattr(playback, "_watching", counted)
    answers: dict[str, Any] = {}
    first = threading.Thread(target=lambda: answers.__setitem__("old", old.get("/api/playback")))
    first.start()
    assert entered.wait(10)
    assert authed.delete("/api/admin/accounts/sister").status_code == 204
    create(authed, "sister")
    new = member(authed, "sister")
    then = threading.Thread(target=lambda: answers.__setitem__("new", new.get("/api/playback")))
    then.start()
    assert second.wait(10)
    release.set()
    first.join(10)
    then.join(10)
    assert answers["old"].status_code == 401, answers["old"].text  # was the old account's own card until round 5
    assert answers["new"].status_code == 200
    assert answers["new"].json() == [], "the new account got the old account's card from a read in flight"


def test_r2_p1c_hide_on_the_latest_episode_takes_the_show_off_the_librarys_watching_shelf(
        authed: TestClient, media_root) -> None:
    """P1-c: Hide reached Continue watching but not the Library. Two episodes watched, the latest hidden:
    ``/api/library?status=watching`` still named the older one at 500 s (the web shelf renders ``resume``), and the
    show stood in the "watching" filter. Undo brings back the latest episode, as it was."""
    from tests.test_d10_resume import _show, _watch

    ids = _show(authed, media_root)
    _watch(authed, ids["S02E01"], 500, 30, duration=1500)
    _watch(authed, ids["S02E02"], 600, 20, duration=1500)

    def watching() -> list[int]:
        items = authed.get("/api/library", params={"status": "watching"}).json()["items"]
        return [int(g["resume"]["media"]["id"]) for g in items]

    assert watching() == [ids["S02E02"]]
    assert authed.delete(f"/api/playback/{ids['S02E02']}").status_code == 204
    assert watching() == [], "the Library's shelf still resumes the show one episode earlier"
    assert authed.post(f"/api/playback/{ids['S02E02']}/restore").status_code == 204
    assert watching() == [ids["S02E02"]], "Undo brings back exactly what was there"
    _watch(authed, ids["S02E01"], 520, 1, duration=1500)  # played again: back, at the episode played last
    assert watching() == [ids["S02E01"]]


def test_r2_p2a_account_removal_is_one_transaction_with_its_sessions(authed: TestClient,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-a: the sessions were ended (and committed) first, then the rest of the removal in a transaction of its own.
    A writer taking the lock in between gave the 503 with the account still there and its people signed out. Now the
    sessions end in the removal's own transaction: either all of it happened, or none (and they stay signed in)."""
    from app import db as dbmod
    from tests.test_d6_login import hold_write_lock

    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_MS", 200)
    state = authed.app.state.cs
    create(authed, "sister")
    sister = member(authed, "sister")
    holders: list[threading.Thread] = []

    def lock_taken_at_once(digests: set[str] | None) -> None:  # another writer wins the race the moment they end
        if digests and not holders:
            holders.append(hold_write_lock(authed, 3.0))

    state.auth.revoke_listeners.append(lock_taken_at_once)
    try:
        resp = _answer(lambda: authed.delete("/api/admin/accounts/sister"))
    finally:
        state.auth.revoke_listeners.remove(lock_taken_at_once)
        for holder in holders:
            holder.join(10)
    assert holders, "the sessions never ended: the test proves nothing"
    exists, signed_in = state.auth.account_exists("sister"), sister.get("/api/playback").status_code == 200
    assert exists == signed_in, f"account there: {exists}, still signed in: {signed_in} (answer {resp.status_code})"
    assert resp.status_code in (204, 503), resp.text


def test_r2_p2b_a_show_hidden_before_fifty_hidden_films_stays_hidden(authed: TestClient, media_root) -> None:
    """P2-b: the hidden points were read 50 at most, before the show filter. With more than 50 films hidden since,
    the show's hidden episode fell off the list and the show came back one episode earlier."""
    from tests.test_d10_resume import _cards, _show, _watch

    for i in range(51):
        film = media_root / f"Hidden Film {i:02d} (2001)" / f"Hidden Film {i:02d} (2001).mkv"
        film.parent.mkdir(parents=True, exist_ok=True)
        film.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    ids = _show(authed, media_root)
    _watch(authed, ids["S02E01"], 500, 60, duration=1500)
    _watch(authed, ids["S02E02"], 600, 50, duration=1500)
    assert authed.delete(f"/api/playback/{ids['S02E02']}").status_code == 204
    films = [i["id"] for i in authed.get("/api/media", params={"q": "Hidden Film", "page_size": 100}).json()["items"]]
    assert len(films) == 51
    now = time.time()
    with authed.app.state.cs.db.connect() as conn:  # 51 films part-watched and hidden since
        conn.executemany("INSERT INTO user_playback(username, media_id, position, duration, updated_at, hidden) "
                         "VALUES('admin', ?, 600, 5400, ?, 1)", [(fid, now - 600 + n) for n, fid in enumerate(films)])
    playback._forget(authed.app.state.cs, "admin")
    assert _cards(authed) == [], "the hidden show came back once 50 films were hidden after it"


def test_r2_p2b_two_episodes_with_one_stamp_never_bring_each_other_back(authed: TestClient, media_root) -> None:
    """P2-b: two episodes saved with the same ``observed_at`` (an app's batch after a reconnect). Hiding the one on the
    card brought the other back: the hidden point shadowed only episodes played strictly before it. A tie is the
    hidden one's now, here and in the Library, and Undo brings back the same card."""
    from tests.test_d10_resume import _cards, _show

    ids = _show(authed, media_root)
    seen = time.time() - 600
    for name in ("S02E01", "S02E02"):
        assert authed.put(f"/api/playback/{ids[name]}",
                          json={"position": 500, "duration": 1500, "observed_at": seen}).status_code == 204
    shown = _cards(authed)
    assert len(shown) == 1
    card = ids[shown[0].removesuffix(".mkv").replace("Resume Show ", "")]
    assert authed.delete(f"/api/playback/{card}").status_code == 204
    assert _cards(authed) == [], "the other episode with the same stamp brought the show back"
    assert authed.get("/api/library", params={"status": "watching"}).json()["items"] == []
    assert authed.post(f"/api/playback/{card}/restore").status_code == 204
    assert _cards(authed) == shown, "Undo brings back the same card"


def test_r2_p2c_a_lost_counter_never_hands_out_a_removed_accounts_generation(authed: TestClient,
                                                                            held: threading.Event) -> None:
    """P2-c: the next generation was 1 + the larger of the counter and the highest in ``users``. With the counter row
    lost, removing the account with the highest one and making the name again gave the new account the removed one's
    number, so a point still queued for the removed account was the new one's again."""
    from app import security

    state = authed.app.state.cs

    def generation(name: str) -> int | None:  # None on the release before, which had no generation
        with state.db.connect() as conn:
            return dict(conn.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()).get("generation")

    create(authed, "cousin")
    create(authed, "sister")
    removed = generation("sister")
    path, mid = _video(authed)
    assert member(authed, "sister").put(path, json={"position": 700, "duration": 3600}).status_code == 204  # queued
    with state.db.connect() as conn:  # the counter row lost (the release before had none)
        conn.execute("DELETE FROM settings WHERE key=?", (getattr(security, "_GENERATION_KEY", ""),))
    assert authed.delete("/api/admin/accounts/sister").status_code == 204
    create(authed, "sister")
    held.set()
    assert state._saves.settle(("sister", mid), 5)
    assert _row(state, mid, "sister") is None, "the removed account's queued point landed in the name made again"
    assert generation("sister") > removed, "the name made again got the removed account's generation"


# ----- Day 41 round 3 (the desk's review of 2593564e): P1 Continue and Library across generations, P2 tie-break, speed


def _generation(state: Any, name: str) -> int:
    with state.db.connect() as conn:
        return int(dict(conn.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()).get("generation", 0))


@pytest.mark.parametrize("read", ["fresh", "shared"])
@pytest.mark.parametrize("route", ["/api/playback", "/api/playback/next-up"])
def test_r3_p1_a_request_let_in_before_the_name_was_made_again_gets_401_and_nothing_of_the_new_account(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch, route: str, read: str) -> None:
    """P1 (playback.py ``_watching``/``_read_watching``): the old account's request, past sign-in when the name was
    removed and made again, read Continue watching by name: the new account's 815 s card, HTTP 200 (``fresh``), or it
    joined the new account's read still running (``shared``). Now the read and its share key are bound to the
    request's account generation, and a stale one answers 401 before anything is returned."""
    import asyncio
    import contextvars

    from app import security

    state = authed.app.state.cs
    create(authed, "sister")
    old = member(authed, "sister")
    path, mid = _video(authed)
    real = playback._watching
    seen: dict[str, Any] = {}

    async def made_again_meanwhile(state_: Any, username: str, reuse: float = 0.0) -> Any:
        if seen:  # only the old request's own read is the race
            return await real(state_, username, reuse)
        seen["old"] = True

        def own_point() -> None:
            with state.db.connect() as conn:  # the new account's own point
                conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at, hidden) "
                             "VALUES('sister', ?, 815, 3600, ?, 0)", (mid, time.time()))
            playback._forget(state, "sister")

        _made_again(state, own_point)  # the old request is past sign-in: the name goes and comes back
        # the new account's read, started first and still running when the old one asks; since round 6 the name is
        # made again only once the old request is done (the drain), so there is no new account to read for yet
        if read == "shared" and _MAKING and not _MAKING[-1][0].is_alive():
            bound = getattr(security, "ACCOUNT_GENERATION", None)
            ctx = contextvars.copy_context()
            if bound is not None:
                ctx.run(bound.set, ("sister", _generation(state, "sister")))
            seen["new"] = asyncio.get_running_loop().create_task(real(state_, username, reuse), context=ctx)
            await asyncio.sleep(0)  # it registers its read (``_watching_kept``) and waits on the database
        try:
            return await real(state_, username, reuse)
        finally:
            if "new" in seen:
                seen["new_answer"] = (await seen["new"])[0]

    monkeypatch.setattr(playback, "_watching", made_again_meanwhile)
    resp = old.get(route)
    _settled()
    assert seen, "the race never ran: the test proves nothing"
    # the point as JSON: a bare "815" also matched the 401's random request id (hex) one run in a few hundred
    assert '"position":815' not in resp.text.replace(" ", ""), (
        f"the old account's request got the new account's 815 s point: {resp.text[:300]}")
    assert resp.status_code == 401, resp.text
    if "new_answer" in seen:
        assert [(int(i.media.id), i.position) for i in seen["new_answer"]] == [(mid, 815)], "the new read is its own"
    new = member(authed, "sister")
    monkeypatch.setattr(playback, "_watching", real)
    assert [(int(i["media"]["id"]), i["position"]) for i in new.get("/api/playback").json()] == [(mid, 815)]


def _library_resume(client: TestClient, q: str, typing: bool) -> list[Any]:
    answer = client.get("/api/library", params={"q": q, "page_size": 48, **({"typing": 1} if typing else {})})
    assert answer.status_code == 200, answer.text
    return [(g["resume"] or {}).get("position") for g in answer.json()["items"]]


def test_r3_p1_a_typed_search_never_answers_the_name_made_again_from_the_old_accounts_build(
        authed: TestClient) -> None:
    """P1 (library.py ``collection``'s typed reuse): the build was kept by name for LIBRARY_Q_SECONDS. The name removed
    and made again inside that window, the new account's Quick Play search answered the old account's build: her 815 s
    point. The build is now kept with the account's generation and its playback changes."""
    from tests.test_d37_library_typing_build import _films

    state = authed.app.state.cs
    ids = _films(authed)
    create(authed, "sister")
    old = member(authed, "sister")
    harbor = ids["Harbor Lights (2010)"]
    assert old.put(f"/api/playback/{harbor}", json={"position": 815, "duration": 3600}).status_code == 204
    assert state._saves.settle(("sister", harbor), 5)
    assert _library_resume(old, "harbor", typing=True) == [815]  # the old account's build, kept for its typing
    assert authed.delete("/api/admin/accounts/sister").status_code == 204
    create(authed, "sister")
    new = member(authed, "sister")
    assert _library_resume(new, "harbor", typing=True) == [None], "the new account got the old account's build"
    assert _library_resume(new, "harbor", typing=False) == [None]


def test_r3_p1_a_save_hide_or_undo_shows_in_the_next_typed_search(authed: TestClient) -> None:
    """P1 (library.py): the typed reuse ignored playback changes, so for LIBRARY_Q_SECONDS after a Hide the typed
    search still resumed the hidden title, and after Undo or a save it named the point before."""
    from tests.test_d37_library_typing_build import _films

    state = authed.app.state.cs
    harbor = _films(authed)["Harbor Lights (2010)"]
    path = f"/api/playback/{harbor}"
    assert authed.put(path, json={"position": 300, "duration": 3600}).status_code == 204
    assert state._saves.settle(("admin", harbor), 5)
    assert _library_resume(authed, "harbor", typing=True) == [300]
    assert authed.delete(path).status_code == 204
    assert _library_resume(authed, "harbor", typing=True) == [None], "Hide stayed unshown in the typed search"
    assert authed.post(f"{path}/restore").status_code == 204
    assert _library_resume(authed, "harbor", typing=True) == [300], "Undo stayed unshown in the typed search"
    assert authed.put(path, json={"position": 420, "duration": 3600}).status_code == 204
    assert state._saves.settle(("admin", harbor), 5)
    assert _library_resume(authed, "harbor", typing=True) == [420], "the save stayed unshown in the typed search"


def test_r3_p2_two_episodes_with_one_stamp_resume_the_same_episode_on_home_and_in_the_library(
        authed: TestClient, media_root) -> None:
    """P2 (library.py ``resume_target``): after Undo of two episodes saved at one moment, Home named the higher media
    id (its rows are ``updated_at DESC, media_id DESC``) and the Library the first one it listed: E2 against E1."""
    from tests.test_d10_resume import _cards, _show

    ids = _show(authed, media_root)
    seen = time.time() - 600
    for name in ("S02E01", "S02E02"):
        assert authed.put(f"/api/playback/{ids[name]}",
                          json={"position": 500, "duration": 1500, "observed_at": seen}).status_code == 204
    home = ids[_cards(authed)[0].removesuffix(".mkv").replace("Resume Show ", "")]
    assert home == max(ids["S02E01"], ids["S02E02"])
    assert authed.delete(f"/api/playback/{home}").status_code == 204
    assert authed.post(f"/api/playback/{home}/restore").status_code == 204

    def library() -> list[int]:
        items = authed.get("/api/library", params={"status": "watching"}).json()["items"]
        return [int(g["resume"]["media"]["id"]) for g in items]

    assert [ids[c.removesuffix(".mkv").replace("Resume Show ", "")] for c in _cards(authed)] == [home]
    assert library() == [home], "the Library resumes the other episode with the same stamp"


def test_r3_p2_four_hundred_hidden_episodes_cost_one_lookup_a_show_and_keep_the_next_episode_card(
        authed: TestClient, media_root, monkeypatch: pytest.MonkeyPatch) -> None:
    """P2 (playback.py ``_read_watching``): each hidden point was described on its own (a catalog lookup each). With 400
    hidden episodes the Library took 1.37 s (0.76 s before), made 425 catalog calls (75), and its wait for Continue
    watching's next episodes (LIBRARY_NEXT_WAIT_SECONDS) ran out: the next-episode card was missing. The hidden points
    are now grouped by show first, as the finishes are. A lookup here costs LIBRARY_NEXT_WAIT_SECONDS / 100 (a slow
    catalog), so 400 of them, four at a time, outlast that wait."""
    import asyncio

    from app import display
    from app.routers import library
    from tests.test_d10_resume import _show, _watch

    for season in range(1, 21):
        for episode in range(1, 21):
            path = media_root / "Hidden Show" / f"Season {season:02d}" / f"Hidden Show S{season:02d}E{episode:02d}.mkv"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    ids = _show(authed, media_root)
    _watch(authed, ids["S01E03"], 1500, 30, duration=1500)  # watched to the end: S2 E1 is the show's next card
    hidden = [i["id"] for i in authed.get("/api/media", params={"q": "Hidden Show", "page_size": 100}).json()["items"]]
    page = 2
    while len(hidden) % 100 == 0 and len(hidden) < 400:
        hidden += [i["id"] for i in authed.get("/api/media", params={"q": "Hidden Show", "page_size": 100,
                                                                      "page": page}).json()["items"]]
        page += 1
    assert len(hidden) == 400
    calls: list[int] = []
    real, cost = display.describe, library.LIBRARY_NEXT_WAIT_SECONDS / 100

    async def slow_catalog(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        await asyncio.sleep(cost)
        return await real(*args, **kwargs)

    monkeypatch.setattr(display, "describe", slow_catalog)
    state = authed.app.state.cs

    def measured() -> tuple[int, int, list[Any]]:
        playback._forget(state, "admin")  # each read afresh (no reuse of the one before)
        before, t0 = len(calls), time.monotonic()
        items = authed.get("/api/library", params={"q": "Resume Show"}).json()["items"]
        ms = round((time.monotonic() - t0) * 1000)
        playback._forget(state, "admin")
        before_home = len(calls)
        assert authed.get("/api/playback").status_code == 200
        del before
        return ms, len(calls) - before_home, [(g["resume"] or {}).get("up_next") for g in items]

    ms_none, lookups_none, cards_none = measured()
    assert cards_none[0], f"no next-episode card without hidden episodes either: {cards_none}"
    now = time.time()
    with state.db.connect() as conn:  # 400 episodes part-watched and hidden since the finish
        conn.executemany("INSERT INTO user_playback(username, media_id, position, duration, updated_at, hidden) "
                         "VALUES('admin', ?, 600, 1500, ?, 1)", [(i, now - 900 + n) for n, i in enumerate(hidden)])
    ms_hidden, lookups_hidden, cards_hidden = measured()
    assert lookups_hidden <= lookups_none + 4, f"{lookups_hidden} lookups with 400 hidden, {lookups_none} without"
    assert cards_hidden == cards_none, "the next-episode card went missing with 400 hidden episodes"
    assert ms_hidden < ms_none + 750, f"the Library took {ms_hidden} ms with 400 hidden, {ms_none} ms without"


# ----- Day 41 round 4 (the desk's review of b3144f6d): every per-account read, at every await point


_MAKING: list[tuple[threading.Thread, list[BaseException]]] = []


_RELEASES: list[threading.Event] = []  # a removal paused in its commit gap (``_deleted_in_the_gap``) goes on


def _made_again(state: Any, then: Callable[[], None] | None = None, name: str = "sister", *, remove: bool = True,
                retire: bool = False) -> None:
    """``name`` removed now, then made again on a thread of its own, as the administrator's own request does, and
    ``then`` run once it exists. Day 41 round 6 (docs/SECURITY.md "Day 41 round 6: a name is drained before it is used
    again"): the making waits until every request of the removed account (and the threads they started) has finished,
    so called from inside such a request it can't finish there. This returns once the account is made, or once its
    making is held by the request that called it (``AuthService.holding``); ``_settled`` waits for the rest. On the
    release before round 6 the making never waits: the request goes on with the new account in place, the race.
    ``remove``: False when the name was removed already (or is being removed: ``_deleted_in_the_gap``). ``retire``:
    the records of a removed account renamed first, as the administrator's route did before round 6."""
    from app import attribution
    from tests.test_accounts import MEMBER_PASSWORD

    errors: list[BaseException] = []
    done = threading.Event()

    def make() -> None:
        try:
            if retire:
                attribution.retire_owner(state.db, name)
            state.auth.create_user(name, MEMBER_PASSWORD)
            if then is not None:
                then()
        except BaseException as exc:  # noqa: BLE001 - reported by ``_settled``
            errors.append(exc)
        finally:
            done.set()

    thread = threading.Thread(target=make, name=f"made-again-{name}", daemon=True)
    # Listed before the removal: the removal ends the calling request (the drain's ``RequestLease.cancel``), which can
    # answer, and its test reach ``_settled``, while this thread is still between the removal and the making.
    _MAKING.append((thread, errors))
    if remove:
        try:
            state.auth.delete_user(name)
        except BaseException as exc:
            errors.append(exc)
            raise
    thread.start()
    auth = state.auth

    def made_or_held() -> bool:  # held: by the drain, until the running requests (and removals) of the old account end
        return done.is_set() or (name in getattr(auth, "_creating", ()) and (
            getattr(auth, "holding", lambda _: 0)(name) or name in getattr(auth, "_deleting", {})))

    wait_until(made_or_held, timeout=5)


def _settled(timeout: float = 30.0) -> None:
    """Every ``_made_again`` finished, and without an error (a removal paused in its gap let go first)."""
    for release in _RELEASES:
        release.set()
    _RELEASES.clear()
    while _MAKING:
        thread, errors = _MAKING.pop(0)
        # a making listed by ``_made_again`` whose removal is still running (its request already answered) starts soon
        assert wait_until(lambda t=thread, e=errors: t.ident is not None or bool(e), timeout=timeout), \
            "the removal never ended"
        if thread.ident is not None:
            thread.join(timeout)
        assert not thread.is_alive(), "the name was never made again: the drain never ended"
        if errors:
            raise errors[0]


@pytest.fixture(autouse=True)
def _making_settled() -> Any:
    _MAKING.clear()
    _RELEASES.clear()
    yield
    _settled()


class _PauseLock:
    """``AuthService._valid_lock`` as it is, except that the removal's thread waits, before taking it, the first time
    it does so with the account's row already gone: between the removal's commit and its count (``removals``)."""

    def __init__(self, state: Any, name: str, paused: threading.Event, release: threading.Event) -> None:
        self.real, self.state, self.name = state.auth._valid_lock, state, name
        self.paused, self.go, self.thread = paused, release, None

    def _gap(self) -> None:
        if threading.current_thread() is not self.thread or self.paused.is_set():
            return
        with self.state.db.connect() as conn:
            if conn.execute("SELECT 1 FROM users WHERE username = ?", (self.name,)).fetchone():
                return
        self.paused.set()
        self.go.wait(10)

    def acquire(self, *args: Any, **kwargs: Any) -> bool:
        self._gap()
        return self.real.acquire(*args, **kwargs)

    def release(self) -> None:
        self.real.release()

    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.real.release()

    def locked(self) -> bool:
        return self.real.locked()


def _deleted_in_the_gap(state: Any, name: str = "sister") -> None:
    """P1 (round 6): ``name`` removed on a thread of its own, held between its commit (the row and its sessions gone)
    and the count a running request compares (``removals``). Returns once it is held there; ``_settled`` lets it go."""
    paused, release = threading.Event(), threading.Event()
    lock = _PauseLock(state, name, paused, release)
    errors: list[BaseException] = []

    def remove() -> None:
        try:
            state.auth.delete_user(name)
        except BaseException as exc:  # noqa: BLE001 - reported by ``_settled``
            errors.append(exc)

    thread = threading.Thread(target=remove, name=f"removed-in-the-gap-{name}", daemon=True)
    lock.thread = thread
    state.auth._valid_lock = lock
    _RELEASES.append(release)
    _MAKING.append((thread, errors))
    try:
        thread.start()
        assert paused.wait(5), "the removal never reached its commit gap"
    finally:
        state.auth._valid_lock = lock.real  # the paused thread goes on through the wrapper it already holds


def _replaced_meanwhile(state: Any, mids: list[int], then: Callable[[], None] | None = None, *,
                        gap: bool = False) -> None:
    """The member's name removed and made again (``_made_again``), its new account with its own point on each of
    ``mids``: 815.25 s of 1600.5 s, numbers nothing else in these tests says; then ``then``. ``gap``: the removal held
    between its commit and its count meanwhile (``_deleted_in_the_gap``)."""

    def points() -> None:
        now = time.time()
        with state.db.connect() as conn:
            conn.executemany("INSERT INTO user_playback(username, media_id, position, duration, updated_at, hidden) "
                             "VALUES('sister', ?, 815.25, 1600.5, ?, 0)", [(mid, now) for mid in mids])
        playback._forget(state, "sister")
        if then is not None:
            then()

    if gap:
        _deleted_in_the_gap(state)
    _made_again(state, points, remove=not gap)


def _at_each_connection(authed: TestClient, monkeypatch: pytest.MonkeyPatch, setup: Callable[[], TestClient],
                        ask: Callable[[TestClient], httpx.Response], mids: list[int],
                        after: Callable[[], None] | None = None) -> list[int]:
    """The request ``ask`` (by the old account from ``setup``) once for each database connection it borrows, the
    account replaced (``_replaced_meanwhile``) just before the k-th: every await point between its reads. Each answer
    is 401 or names nothing of the new account. The answers' codes, until a request borrowed fewer than k."""
    state = authed.app.state.cs
    db = state.db
    real = type(db).connect
    codes: list[int] = []
    for k in range(1, 400):
        old = setup()
        playback._forget(state, "sister")
        seen = {"n": 0, "replaced": False, "busy": False}
        lock = threading.Lock()

        def counted(self: Any, real: Any = real, seen: dict[str, Any] = seen, k: int = k,
                    lock: threading.Lock = lock) -> Any:
            if self is db and not seen["busy"]:
                with lock:
                    seen["n"] += 1
                    due = seen["n"] == k
                    if due:
                        seen["busy"] = True
                if due:
                    try:
                        _replaced_meanwhile(state, mids)
                    finally:
                        seen["busy"], seen["replaced"] = False, True
            return real(self)

        monkeypatch.setattr(type(db), "connect", counted)
        try:
            resp = ask(old)
        finally:
            monkeypatch.setattr(type(db), "connect", real)
        # Round 6, as in ``_at_each_step``: a request ended at the removal answers while its worker thread may still
        # be inside ``_replaced_meanwhile``; the run settles once that is done.
        assert wait_until(lambda seen=seen: not seen["busy"], timeout=30), f"connection {k}: the swap never finished"
        _settled()
        if not seen["replaced"]:
            assert authed.delete("/api/admin/accounts/sister").status_code == 204
            break
        assert resp.status_code in (200, 204, 401), f"connection {k}: {resp.status_code} {resp.text[:300]}"
        assert "815.25" not in resp.text and "1600.5" not in resp.text, (
            f"replaced before connection {k}: the old account's request answered {resp.status_code} with the new "
            f"account's point: {resp.text[:400]}")
        if after is not None:
            after()
        codes.append(resp.status_code)
        assert authed.delete("/api/admin/accounts/sister").status_code == 204
    else:
        pytest.fail("the request never ran out of connections")
    return codes


ROUTES = {
    "home": lambda c: c.get("/api/playback"),
    "next-up": lambda c: c.get("/api/playback/next-up"),
    "library": lambda c: c.get("/api/library", params={"q": "Resume"}),
    "library-typed": lambda c: c.get("/api/library", params={"q": "Resume", "typing": 1}),
    "library-watching": lambda c: c.get("/api/library", params={"status": "watching"}),
}


@pytest.mark.parametrize("route", [*ROUTES, "resume-point"])
def test_r4_p1_the_account_replaced_at_any_await_point_answers_401_or_nothing_of_the_new_account(
        authed: TestClient, media_root, monkeypatch: pytest.MonkeyPatch, route: str) -> None:
    """P1 (playback.py ``_next_cards``, ``position``; the class): round 3 checked the account generation after the
    first rows only. ``_next_cards.files()`` then read the next episode's point by name, and ``GET /api/playback/{id}``
    read the persisted point and tracks by name: the name removed and made again meanwhile, /api/playback, the
    Library and the resume point answered 200 with the new account's 815 s point and 1600 s runtime. Here the account
    is replaced before each database connection the request borrows, one run each, so every await point is tried."""
    from tests.test_d10_resume import _show

    ids = _show(authed, media_root)
    mids = sorted(ids.values())

    def setup() -> TestClient:
        create(authed, "sister")
        old = member(authed, "sister")
        seen = time.time()
        for mid, point, duration, ago in ((ids["S01E03"], 1500, 1500, 1800), (ids["Resume Film (2020)"], 600, 5400,
                                                                                 600)):
            assert old.put(f"/api/playback/{mid}", json={"position": point, "duration": duration,
                                                          "observed_at": seen - ago}).status_code == 204
            assert authed.app.state.cs._saves.settle(("sister", mid), 5)
        return old

    ask = ROUTES.get(route) or (lambda c: c.get(f"/api/playback/{ids['S02E01']}"))
    first = setup()  # the old account's own answer, unraced: S2 E1 is its next episode
    assert ask(first).status_code == 200
    assert authed.delete("/api/admin/accounts/sister").status_code == 204
    codes = _at_each_connection(authed, monkeypatch, setup, ask, mids)
    assert 401 in codes, f"no run replaced the account after the request was let in: {codes}"


def test_r4_p1_a_track_pick_sent_before_the_name_was_made_again_lands_nowhere(
        authed: TestClient, media_root, monkeypatch: pytest.MonkeyPatch) -> None:
    """The class audit (playback.py ``keep_tracks``): a pick was written by name. The old account's request, let in
    before the name was removed and made again, wrote its soundtrack into the new account's tracks."""
    from tests.test_d10_resume import _show

    ids = _show(authed, media_root)
    state = authed.app.state.cs
    film = ids["Resume Film (2020)"]

    def setup() -> TestClient:
        create(authed, "sister")
        return member(authed, "sister")

    def picked() -> None:
        with state.db.connect() as conn:
            rows = conn.execute("SELECT audio FROM user_tracks WHERE username='sister'").fetchall()
        assert not rows, f"the old account's pick landed on the new account: {[r[0] for r in rows]}"

    codes = _at_each_connection(
        authed, monkeypatch, setup,
        lambda c: c.put(f"/api/playback/{film}/tracks", json={"audio": {"language": "ja", "title": "old pick"}}),
        [film], after=picked)
    assert 204 in codes or 401 in codes, codes


def test_r4_p2_equal_stamps_with_one_episode_still_downloading_resume_the_same_episode_everywhere(
        authed: TestClient, media_root, fake_qbit) -> None:
    """P2 (playback.py ``_read_watching``'s merge of the downloading rows): two episodes saved at one moment, E2 at
    the download's edge (97 %, still coming). The merge sorted by stamp alone (stable: E1 first), so Home resumed E1
    while the Library, by media id, resumed E2.

    Round 9: media ids follow the scan's filesystem order (on CI S02E02 got 3 and S02E01 got 4), so the test no longer
    assumes E2 has the higher id. The tie breaks on media id, so the episode with the higher id is the one at the
    download's edge, saved after the other in the same moment. That is the order the stable stamp sort got wrong."""
    from tests.test_d10_resume import _show
    from tests.test_d14_followup_server import _downloading

    ids = _show(authed, media_root)
    (low_name, low), (edge_name, edge) = sorted(((n, ids[n]) for n in ("S02E01", "S02E02")), key=lambda p: p[1])
    assert edge > low
    seen = time.time() - 600
    for mid, point in ((low, 500), (edge, 1455)):
        assert authed.put(f"/api/playback/{mid}",
                          json={"position": point, "duration": 1500, "observed_at": seen}).status_code == 204
    _downloading(authed, fake_qbit, f"Resume Show/Season 02/Resume Show {edge_name}.mkv", 0.5)
    playback._forget(authed.app.state.cs, "admin")
    home = [int(c["media"]["id"]) for c in authed.get("/api/playback").json()]
    items = authed.get("/api/library", params={"status": "watching"}).json()["items"]
    library = [int(g["resume"]["media"]["id"]) for g in items]
    assert library == [edge], f"the Library resumes {library} ({low_name}={low}, {edge_name}={edge})"
    assert home == [edge], f"Home resumes {home}, the Library {library}"


def test_r4_p2_sixty_hidden_specials_keep_another_shows_next_episode_card(
        authed: TestClient, media_root, monkeypatch: pytest.MonkeyPatch) -> None:
    """P2 (playback.py ``_read_watching``): a special (season 0) names no show, so ``latest`` described the hidden
    ones one by one. With 60 hidden specials at LIBRARY_NEXT_WAIT_SECONDS / 50 a lookup (20 ms), the Library's wait
    for the next episodes ran out and an unrelated show's next-episode card was missing. Specials are now left out
    before the catalog lookup."""
    import asyncio

    from app import display
    from app.routers import library
    from tests.test_d10_resume import _show, _watch

    for episode in range(1, 61):
        path = media_root / "Extras Show" / "Season 00" / f"Extras Show S00E{episode:02d}.mkv"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    ids = _show(authed, media_root)
    _watch(authed, ids["S01E03"], 1500, 30, duration=1500)  # watched to the end: S2 E1 is the show's next card
    specials = [i["id"] for i in authed.get("/api/media", params={"q": "Extras Show", "page_size": 100}).json()["items"]]
    assert len(specials) == 60
    real, cost = display.describe, library.LIBRARY_NEXT_WAIT_SECONDS / 50

    async def slow_catalog(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(cost)
        return await real(*args, **kwargs)

    state = authed.app.state.cs
    now = time.time()
    with state.db.connect() as conn:  # 60 specials part-watched and hidden since the finish
        conn.executemany("INSERT INTO user_playback(username, media_id, position, duration, updated_at, hidden) "
                         "VALUES('admin', ?, 600, 1500, ?, 1)", [(i, now - 900 + n) for n, i in enumerate(specials)])
    monkeypatch.setattr(display, "describe", slow_catalog)
    playback._forget(state, "admin")
    items = authed.get("/api/library", params={"q": "Resume Show"}).json()["items"]
    cards = [(g["resume"] or {}).get("up_next") for g in items]
    assert cards and cards[0], f"the next-episode card went missing with 60 hidden specials: {cards}"


def test_r4_p2_a_removed_accounts_short_play_never_joins_the_new_accounts_into_a_start_over(
        authed: TestClient) -> None:
    """P2 (playback.py ``_started_over``): the run of refused short saves was kept by name and file. The old account
    played 5-20 s against its 2400 s place; removed and made again, the new account played 25-40 s against its own
    2400 s place, the two runs joined into one 35 s run (a start over) and its 2400 s place became 40 s."""
    state = authed.app.state.cs
    path, mid = _video(authed)
    base = time.time() - 300

    def account() -> TestClient:
        create(authed, "sister")
        client = member(authed, "sister")
        assert client.put(path, json={"position": 2400, "duration": 3600,
                                      "observed_at": time.time() - 1200}).status_code == 204
        assert state._saves.settle(("sister", mid), 5)
        return client

    def short(client: TestClient, position: float, at: float) -> None:
        assert client.put(path, json={"position": position, "duration": 3600,
                                      "observed_at": base + at}).status_code == 204
        assert state._saves.settle(("sister", mid), 5)

    old = account()
    short(old, 5, 0)
    short(old, 20, 15)
    assert _row(state, mid, "sister")["position"] == 2400  # a short play keeps the place (day 30)
    assert authed.delete("/api/admin/accounts/sister").status_code == 204
    new = account()
    short(new, 25, 20)
    short(new, 40, 35)
    assert _row(state, mid, "sister")["position"] == 2400, "the old account's run made the new one's a start over"


def test_r4_watching_gen_starts_over_and_never_revives_a_kept_read(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Desk note (playback.py ``_forget``): ``_watching_gen`` kept a counter for every name ever saved under, removed
    accounts too. It now starts over past WATCHING_GENS_MAX, and a Continue watching read kept from before a change
    is never taken for current afterwards (each change takes a number above any given before)."""
    state = authed.app.state.cs
    monkeypatch.setattr(playback, "WATCHING_GENS_MAX", 3, raising=False)
    path, mid = _video(authed)
    assert authed.get("/api/playback").json() == []  # kept: the administrator's read before any change
    assert authed.put(path, json={"position": 300, "duration": 3600}).status_code == 204
    assert state._saves.settle(("admin", mid), 5)
    for n in range(5):  # other accounts' changes, more than it holds
        playback._forget(state, f"gone{n}")
    assert len(state._watching_gen) <= 3, f"{len(state._watching_gen)} accounts kept"
    assert [(int(i["media"]["id"]), i["position"]) for i in authed.get("/api/playback").json()] == [(mid, 300)], (
        "the read kept before the save was taken for current")


# ----- Day 41 round 5 (the desk's re-check of 726a52a3): availability, the ratings window, keeps, every step


def _at_each_step(admin: TestClient, monkeypatch: pytest.MonkeyPatch, setup: Callable[[], TestClient],
                  ask: Callable[[TestClient], httpx.Response], swap: Callable[[], None], markers: tuple[str, ...],
                  after: Callable[[], None] | None = None) -> list[int]:
    """Round 4's ``_at_each_connection`` swapped only before a connection was borrowed: it missed cache reads, the
    gaps between awaits and the ratings filter. Here ``swap`` runs at the k-th step of the request ``ask`` (by the
    old ``sister`` from ``setup``), one run each: every connection borrowed, before and after every
    ``asyncio.to_thread`` and every Starlette worker-thread hop (``anyio.to_thread.run_sync``), and just after the
    sign-in was read (``deps.require_session``). Each answer is 401 or names none of ``markers``. The codes."""
    import asyncio

    import anyio.to_thread

    from app import deps

    state = admin.app.state.cs
    db = state.db
    real_connect, real_to_thread = type(db).connect, asyncio.to_thread
    real_run_sync, real_require = anyio.to_thread.run_sync, deps.require_session
    codes: list[int] = []
    for k in range(1, 800):
        old = setup()
        playback._forget(state, "sister")
        seen: dict[str, Any] = {"n": 0, "replaced": False, "busy": False, "where": ""}
        lock = threading.Lock()

        def step(where: str, seen: dict[str, Any] = seen, k: int = k, lock: threading.Lock = lock) -> None:
            with lock:
                if seen["busy"] or seen["replaced"]:
                    return
                seen["n"] += 1
                if seen["n"] != k:
                    return
                seen["busy"] = True
            try:
                swap()
            finally:
                seen["busy"], seen["replaced"], seen["where"] = False, True, where

        def connect(self: Any, step: Callable[[str], None] = step) -> Any:
            if self is db:
                step("connect")
            return real_connect(self)

        async def to_thread(func: Any, /, *args: Any, step: Callable[[str], None] = step, **kwargs: Any) -> Any:
            step(f"before to_thread {getattr(func, '__name__', func)}")
            result = await real_to_thread(func, *args, **kwargs)
            step(f"after to_thread {getattr(func, '__name__', func)}")
            return result

        async def run_sync(func: Any, *args: Any, step: Callable[[str], None] = step, **kwargs: Any) -> Any:
            step(f"before run_sync {getattr(func, '__name__', func)}")
            result = await real_run_sync(func, *args, **kwargs)
            step(f"after run_sync {getattr(func, '__name__', func)}")
            return result

        def require_session(*args: Any, step: Callable[[str], None] = step, **kwargs: Any) -> Any:
            session = real_require(*args, **kwargs)
            step("after the sign-in was read")
            return session

        with monkeypatch.context() as m:
            m.setattr(type(db), "connect", connect)
            m.setattr(asyncio, "to_thread", to_thread)
            m.setattr(anyio.to_thread, "run_sync", run_sync)
            m.setattr(deps, "require_session", require_session)
            resp = ask(old)
        # Round 6: a request ended at the removal (AccountGuard's cancel) answers while its worker thread may still
        # be inside ``swap``; the run settles once that swap is done.
        assert wait_until(lambda seen=seen: not seen["busy"], timeout=30), f"step {k}: the swap never finished"
        _settled()
        if not seen["replaced"]:
            assert admin.delete("/api/admin/accounts/sister").status_code == 204
            break
        text = resp.text.replace(" ", "")
        assert resp.status_code in (200, 204, 401), f"step {k} ({seen['where']}): {resp.status_code} {resp.text[:300]}"
        leaked = [marker for marker in markers if marker in text]
        assert not leaked, (f"replaced at step {k} ({seen['where']}): the old account's request answered "
                            f"{resp.status_code} with the new account's {leaked}: {resp.text[:500]}")
        if after is not None:
            after()
        codes.append(resp.status_code)
        assert admin.delete("/api/admin/accounts/sister").status_code == 204
    else:
        pytest.fail("the request never ran out of steps")
    return codes


AVAILABILITY_ROUTES = {
    "availability-quick": lambda c: c.get("/api/entertainment/availability/movie/tt1375666", params={"library": 1}),
    "availability-full": lambda c: c.get("/api/entertainment/availability/movie/tt1375666"),
    "availability-held": lambda c: c.get("/api/entertainment/availability/movie/tt1375666",
                                         params={"wait": 1, "since": "0"}),
}
MARKERS = ("815.25", "1600.5", "tt8100001")  # the new account's point and runtime, and its own next episode's show


@pytest.fixture
def household(fresh_playback: Any, net: Any, media_root: Any, upstream: Any,  # noqa: F811
              monkeypatch: pytest.MonkeyPatch) -> Any:
    """Round 4's next-up fixture was empty, so it couldn't prove isolation. Here the old ``sister`` has a next-up entry
    (Kestrelyn S1 E4, not on the NAS), a Continue card, a next-episode card (Resume Show S2 E1), a film part-watched
    and Inception part-watched (600 s of 5400 s) that the availability answers resume; the new account has its own
    815.25 s point on each and a finished Mr Halfway S1 E2 (its next-up: S1 E3, not on the NAS)."""
    from tests.test_d10_resume import _show
    from tests.test_d14_server import _file
    from tests.test_episodes_library import CH_DIR, CH_FILES, KESTRELYN, INB_DIR, INB_FILES, _local, _media
    from tests.test_releases import _meta

    monkeypatch.setattr(playback, "NEXT_WAIT_SECONDS", 30.0)
    admin = net.client
    state = admin.app.state.cs
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1375666.json"] = lambda r: httpx.Response(
        200, json=_meta("tt1375666", "Inception", "movie", "2010"))
    _file(media_root, "Inception (2010)/Inception.2010.1080p.BluRay.x264.mkv")
    ids = _show(admin, media_root)  # scans the Inception file too
    _local(admin, KESTRELYN)
    files = _media(admin)
    film = next(i for name, i in files.items() if name.startswith("Inception."))
    kestrelyn, halfway = files[CH_FILES[2]], files[INB_FILES[2].rsplit("/", 1)[-1]]
    assert CH_DIR and INB_DIR
    points = ((kestrelyn, 1500, 1500, 1800), (ids["S01E03"], 1500, 1500, 1700), (ids["Resume Film (2020)"], 600, 5400,
                                                                                  600), (film, 600, 5400, 500))
    mids = sorted({kestrelyn, ids["S01E03"], ids["S02E01"], ids["Resume Film (2020)"], film})

    def setup() -> TestClient:
        create(admin, "sister")
        old = member(admin, "sister")
        seen = time.time()
        for mid, point, duration, ago in points:
            assert old.put(f"/api/playback/{mid}", json={"position": point, "duration": duration,
                                                          "observed_at": seen - ago}).status_code == 204
            assert state._saves.settle(("sister", mid), 5)
        return old

    def finished_halfway() -> None:
        with state.db.connect() as conn:
            conn.execute("INSERT INTO user_playback(username, media_id, position, duration, updated_at, hidden) "
                         "VALUES('sister', ?, 1500, 1500, ?, 0)", (halfway, time.time()))
        playback._forget(state, "sister")

    def swap(gap: bool = False, then: Callable[[], None] | None = None) -> None:
        def made() -> None:
            finished_halfway()
            if then is not None:
                then()

        _replaced_meanwhile(state, mids, made, gap=gap)

    from types import SimpleNamespace

    return SimpleNamespace(admin=admin, state=state, ids=ids, film=film, mids=mids, setup=setup, swap=swap,
                           kestrelyn=KESTRELYN)


@pytest.mark.parametrize("route", [*ROUTES, "resume-point", *AVAILABILITY_ROUTES])
def test_r5_the_account_replaced_at_any_step_answers_401_or_nothing_of_the_new_account(
        household: Any, monkeypatch: pytest.MonkeyPatch, named_afresh: Any, route: str) -> None:  # noqa: F811
    """P1 (entertainment.py ``library_answer`` / ``title_availability`` -> ``watch.local_matches``): the account
    swapped just before ``local_matches`` read the point by name, and the quick and full availability answers carried
    the new account's 815.25 s of 1600.5 s. The class: every per-account route, swapped at every step of the request
    (connections, awaits, worker hops, just after the sign-in), with a non-empty next-up on both sides."""
    h = household
    ask = ROUTES.get(route) or AVAILABILITY_ROUTES.get(route) or (
        lambda c: c.get(f"/api/playback/{h.ids['S02E01']}"))
    first = h.setup()  # the old account's own answers, unraced
    assert ask(first).status_code == 200
    assert h.kestrelyn in first.get("/api/playback/next-up").text, "the fixture's next-up is empty"
    assert first.get("/api/playback").json(), "the fixture's Continue watching is empty"
    if route in AVAILABILITY_ROUTES:
        assert "5400" in ask(first).text, f"the availability answer resumes nothing: {ask(first).text[:400]}"
    h.swap()  # the markers are what the new account itself is answered
    _settled()
    new = member(h.admin, "sister")
    assert "tt8100001" in new.get("/api/playback/next-up").text and "815.25" in new.get("/api/playback").text
    assert h.admin.delete("/api/admin/accounts/sister").status_code == 204
    codes = _at_each_step(h.admin, monkeypatch, h.setup, ask, h.swap, MARKERS)
    assert 401 in codes, f"no run replaced the account after the request was let in: {codes}"


def test_r5_a_handoff_plan_never_carries_the_new_accounts_resume_point(
        household: Any, monkeypatch: pytest.MonkeyPatch, named_afresh: Any) -> None:  # noqa: F811
    """P1 (entertainment.py ``handoff_plans`` -> ``playback.position``): Play's ready answer with ``plan=true`` carries
    the resume point. The account swapped at any step of it: 401 or nothing of the new account."""
    from app.routers import entertainment
    from app.routers import media as media_routes
    from tests.test_d2_handoff import _answer

    h = household
    ready = {"hash": "c" * 40, "phase": "downloading", "label": "Downloading", "progress": 0.5, "dlspeed": 1,
             "media_ids": [h.film], "stream": {"media": {"id": h.film, "size": 2**31}, "ready": True,
                                               "fraction": 0.5}}

    async def availability(state: Any, title: Any, hashes: set[str], username: str, *, play: bool = False) -> Any:
        return _answer(dict(ready))

    async def info(**_: Any) -> dict[str, Any]:
        return {"mode": "direct"}

    monkeypatch.setattr(entertainment, "title_availability", availability)
    monkeypatch.setattr(media_routes, "playback_info", info)

    def ask(c: TestClient) -> httpx.Response:
        return c.get("/api/entertainment/availability/movie/tt1375666", params={"plan": 1})

    first = h.setup()
    plans = ask(first).json()["plans"]
    assert plans[str(h.film)]["progress"]["position"] == 600, plans
    assert h.admin.delete("/api/admin/accounts/sister").status_code == 204
    codes = _at_each_step(h.admin, monkeypatch, h.setup, ask, h.swap, MARKERS)
    assert 401 in codes, codes


def test_r5_p2_continue_answers_no_restricted_card_of_an_account_removed_after_the_check(
        rated: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """P2 (playback.py ``_continue_watching``): round 4 asked whether the account was still the same before the
    ratings filter. The account removed (its level cleared, ``ratings.forget``) right after that check, the filter
    found no level and the kids account's Continue kept the R-rated film, the unrated film and the TV-MA show. The
    check is now the last step, after the filter."""
    import asyncio
    from types import SimpleNamespace

    from app import ratings, security
    from tests.test_ratings import ADULT_FILM, ADULT_SHOW, KIDS_FILM, KIDS_SHOW, UNRATED_FILM, level

    state = rated.app.state.cs
    create(rated, "kid")
    level(rated, "kid", "kids")
    generation = _generation(state, "kid")

    async def read(state: Any, username: str) -> tuple[list[Any], list[Any]]:
        return ([SimpleNamespace(display={"title_id": t}) for t in (KIDS_FILM, ADULT_FILM, UNRATED_FILM)],
                [SimpleNamespace(title={"id": t}) for t in (KIDS_SHOW, ADULT_SHOW)])

    real = playback.still_account

    async def checked_then_removed(state: Any, username: str, generation: int | None) -> None:
        await real(state, username, generation)
        state.auth.delete_user(username)
        ratings.forget(state, username)

    monkeypatch.setattr(playback, "_read_watching", read)
    monkeypatch.setattr(playback, "still_account", checked_then_removed)

    async def as_the_kid() -> Any:
        security.ACCOUNT_GENERATION.set(("kid", generation))
        return await playback._continue_watching(state, "kid")

    items, coming = asyncio.run(as_the_kid())
    assert [i.display["title_id"] for i in items] == [KIDS_FILM], "a restricted card was answered"
    assert [n.title["id"] for n in coming] == [KIDS_SHOW]


def _guarded_continue(monkeypatch: pytest.MonkeyPatch, then: Callable[[], None]) -> dict[str, int]:
    """``playback._continue_watching`` replaced by one that runs ``then`` and answers nothing, without its own account
    check: only the response guard is left. How often the guard asked the database. Round 6: the removal would end the
    request first (the drain's ``RequestLease.cancel``, tested by the ``test_r6_*``); that is switched off here, so the
    guard behind it is still tested on its own."""
    from app import middleware, security

    asks = {"n": 0}
    real = middleware._account_row_exists

    def counted(*args: Any) -> bool:
        asks["n"] += 1
        return real(*args)

    async def continuing(state: Any, username: str) -> tuple[list[Any], list[Any]]:
        lease = security.REQUEST_LEASE.get()
        assert lease is not None, "the request holds no lease"
        lease.cancel = None
        then()
        return [], []

    monkeypatch.setattr(middleware, "_account_row_exists", counted)
    monkeypatch.setattr(playback, "_continue_watching", continuing)
    return asks


def test_r5_the_response_guard_answers_401_for_an_account_removed_during_its_request(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The class, at its root (middleware.py ``AccountGuard``): any member's answer that would leave after its account
    was removed during the request (a route that forgot to ask) is the 401 its next request gets."""
    state = authed.app.state.cs
    create(authed, "sister")
    old = member(authed, "sister")
    asks = _guarded_continue(monkeypatch, lambda: state.auth.delete_user("sister"))
    resp = old.get("/api/playback")
    assert resp.status_code == 401, f"{resp.status_code} {resp.text[:200]}"
    assert resp.json()["detail"] == "Authentication required" and asks["n"] == 1


def test_r5_the_response_guard_passes_the_administrator_errors_and_never_asks_without_a_removal(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    state = authed.app.state.cs
    create(authed, "sister")
    create(authed, "cousin")
    sister = member(authed, "sister")
    asks = _guarded_continue(monkeypatch, lambda: None)
    assert sister.get("/api/playback").status_code == 200 and asks["n"] == 0, "asked with no account removed"
    once = [lambda: state.auth.delete_user("cousin")]
    _guarded_continue(monkeypatch, lambda: once and once.pop()())  # member C removed during the first request only
    assert authed.get("/api/playback").status_code == 200, "the administrator has no row and is never removed"
    assert asks["n"] == 0
    assert sister.get("/api/playback").status_code == 200, "another account removed: this one is still the same"
    assert asks["n"] == 0  # its request noted the count after member C's removal

    def removed_then_refused() -> None:
        state.auth.delete_user("sister")
        raise HTTPException(409, "refused")

    _guarded_continue(monkeypatch, removed_then_refused)
    assert sister.get("/api/playback").status_code == 409, "an error answer is passed as it is"


DIGEST = "d41" + "5" * 37


def _keeper(authed: TestClient, *, make: bool = True) -> tuple[Any, int]:
    """A member's keep (Back) of a pack ``PACK.S01``, 120 s old, as ``routers/torrents`` writes it (an audit row
    ``kept-download``: the hash, the download's name), with an episode of it at the top of the downloads folder.
    ``make``: make the account first (else it exists already)."""
    state = authed.app.state.cs
    if make:
        create(authed, "sister")
    with state.db.connect() as conn:
        conn.execute("INSERT INTO audit(created_at, username, action, target, detail) "
                     "VALUES(?, 'sister', 'kept-download', 'PACK.S01', ?)", (time.time() - 120, DIGEST))
        mid = int(conn.execute("INSERT INTO media(root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                               "VALUES(0, 'PACK.S01/PACK.S01E02.mp4', 'Episode', 'video', 'video/mp4', 1, 0, 0)"
                               ).lastrowid)
    return state, mid


def test_r5_p2_the_name_made_again_never_ends_the_removed_accounts_keep(authed: TestClient) -> None:
    """P2 (watch.py ``note_played_again``, attribution.py ``retire_owner``): the keep's audit row stayed on the name.
    The account removed and made again, the new account's save in the kept pack ended the removed account's keep
    (``kept_held`` emptied) and ready-ahead could start the copy. Keeps are now retired with their account."""
    from app import watch

    state, mid = _keeper(authed)
    assert DIGEST in watch.kept_held(state, {DIGEST})
    assert authed.delete("/api/admin/accounts/sister").status_code == 204  # retires the account's records
    create(authed, "sister")
    watch.note_played_again(state, "sister", mid, time.time(), _generation(state, "sister"))
    assert DIGEST in watch.kept_held(state, {DIGEST}), "the name made again ended the removed account's keep"


def test_r5_p2_a_save_let_in_before_the_name_was_made_again_never_ends_the_new_accounts_keep(
        authed: TestClient) -> None:
    """P2 (the callback bound to the generation that saved): a save of the removed account, still in flight while the
    name was made again and the new account kept the same pack, never ends the new account's keep."""
    from app import watch

    state = authed.app.state.cs
    create(authed, "sister")
    gone = _generation(state, "sister")
    state.auth.delete_user("sister")
    create(authed, "sister")
    state, mid = _keeper(authed, make=False)  # the new account's own keep, after the name was made again
    watch.note_played_again(state, "sister", mid, time.time(), gone)
    assert DIGEST in watch.kept_held(state, {DIGEST}), "the removed account's save ended the new account's keep"
    watch.note_played_again(state, "sister", mid, time.time(), _generation(state, "sister"))
    assert watch.kept_held(state, {DIGEST}) == set(), "the new account's own play ends its keep"


def test_r5_the_point_reads_behind_hide_and_get_refuse_a_replaced_account(authed: TestClient) -> None:
    """The re-audit (playback.py ``_kept_point``, ``_has_point``): both read the point by name. Asked for a removed
    generation they now raise StaleAccount (401) instead of choosing by the new account's rows."""
    state = authed.app.state.cs
    _, mid = _video(authed)
    create(authed, "sister")
    gone = _generation(state, "sister")
    _replaced_meanwhile(state, [mid])
    _settled()
    with pytest.raises(playback.StaleAccount):
        playback._has_point(state, "sister", mid, gone)
    with state.db.connect() as conn, pytest.raises(playback.StaleAccount):
        playback._kept_point(state, conn, "sister", mid, gone)
    assert playback._has_point(state, "sister", mid, _generation(state, "sister")) is True


def test_r5_keep_tracks_requires_its_owner() -> None:
    """Desk: ``keep_tracks``' owner defaulted to None, which skipped the generation check for any new caller."""
    with pytest.raises(TypeError):
        playback.keep_tracks(None, "sister", 1, None, None)  # type: ignore[call-arg]


def test_r5_p3_watching_changes_reads_the_floor_and_the_numbers_under_one_lock(authed: TestClient) -> None:
    """P3 (playback.py ``watching_changes``): the floor and the per-account numbers were read without ``_GENS_LOCK``,
    so a starting-over ``_forget`` could pair an old floor with a fresh clock. A reader now waits for the lock."""
    state = authed.app.state.cs
    got: list[int] = []
    with playback._GENS_LOCK:
        reader = threading.Thread(target=lambda: got.append(playback.watching_changes(state, "admin")), daemon=True)
        reader.start()
        reader.join(1.0)
        assert reader.is_alive() and not got, "read while a change held the lock"
    reader.join(5.0)
    assert len(got) == 1


# ----- day 41 round 6: a name is drained before it is used again (docs/SECURITY.md "Day 41 round 6")

R6_ROUTES = {
    "home": ROUTES["home"],
    "next-up": ROUTES["next-up"],
    "session": lambda c: c.get("/api/auth/session"),
    "availability-quick": AVAILABILITY_ROUTES["availability-quick"],
}


@pytest.mark.parametrize("gap", [False, True], ids=["made-again", "commit-gap"])
@pytest.mark.parametrize("route", [*R6_ROUTES])
def test_r6_the_account_replaced_at_any_step_or_inside_its_removal_answers_nothing_of_the_new_account(
        household: Any, monkeypatch: pytest.MonkeyPatch, named_afresh: Any, route: str,  # noqa: F811
        gap: bool) -> None:
    """P1 (security.py ``delete_user``): the removal committed, then counted (``removals``). Paused between the two,
    the name made again and the old request's answer went out with 200 and the new account's 815.25 of 1600.5: the
    guard compared a count the removal had not raised yet. P1 (routers/auth.py ``session_info``): /api/auth/session
    reads the sign-in itself, outside ``session_for``, and answered the new account's language. The shared cause:
    the name was made again while a request of the removed account still ran. Now ``create_user`` waits for those
    requests (ended at the removal) and for the removal itself, so the new account can't exist inside them."""
    from app import language

    h = household
    ask = R6_ROUTES[route]
    state = h.state
    markers: tuple[str, ...] = MARKERS
    then: Callable[[], None] | None = None
    setup = h.setup
    if route == "session":
        markers = (*MARKERS, '"language":"fi"')

        def then() -> None:  # the new account's own language: Finnish, which nothing else in these tests picks
            language.choose(state.db, "sister", "fi")

        def setup() -> TestClient:
            old = h.setup()
            language.forget("sister")
            return old

    first = setup()
    assert ask(first).status_code == 200
    assert '"language":"en"' in first.get("/api/auth/session").text.replace(" ", "")
    h.swap(then=then)
    _settled()
    new = member(h.admin, "sister")
    assert '"language":"fi"' in new.get("/api/auth/session").text.replace(" ", "") if route == "session" else True
    assert "815.25" in new.get("/api/playback").text
    assert h.admin.delete("/api/admin/accounts/sister").status_code == 204
    codes = _at_each_step(h.admin, monkeypatch, setup, ask, lambda: h.swap(gap=gap, then=then), markers)
    if not (route == "session" and gap):  # in the gap the sign-in it read is still the old account's own: 200
        assert 401 in codes, f"no run ended the request: {codes}"


def _hls_request(old: TestClient) -> Any:
    from starlette.requests import Request

    token = next(old.cookies.get(n) for n in ("__Host-cs_session", "cs_session") if old.cookies.get(n))
    name = "__Host-cs_session"  # over https; a plain cookie of a session signed in after the switch is refused
    return Request({"type": "http", "scheme": "https", "method": "GET", "path": "/api/media/hls/s0/index.m3u8",
                    "query_string": b"", "client": ("100.64.1.9", 1), "server": ("nas", 443),
                    "headers": [(b"host", b"nas.example.ts.net"),
                                (b"cookie", f"{name}={token}".encode())]})


def test_r6_p2_a_sign_in_removed_while_hls_trusts_it_is_never_trusted(authed: TestClient,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """P2 (media.py ``_hls_access``): the sign-in read, then the account removed (and made again) before the trust
    entry was written: the removal's listener had nothing to forget yet, so the removed sign-in stayed trusted for
    HLS_AUTH_TTL. Now an ending noted meanwhile reads the sign-in again: 401, and nothing is trusted."""
    from app import deps
    from app.routers import media
    from tests.test_accounts import MEMBER_PASSWORD

    state = authed.app.state.cs
    create(authed, "sister")
    old = member(authed, "sister")
    req = _hls_request(old)
    monkeypatch.setattr(media, "_callers", lambda session_id, request, state, username: None)
    media._hls_authorized.clear()
    assert media._hls_access("s0", req, state) == "sister"  # the sign-in works for HLS as it is
    media._hls_authorized.clear()
    real, once = deps.require_session, [True]

    def read_then_replaced(request: Any, state: Any) -> Any:
        session = real(request, state)
        if once and once.pop():
            state.auth.delete_user("sister")
            state.auth.create_user("sister", MEMBER_PASSWORD)
        return session

    monkeypatch.setattr(media, "require_session", read_then_replaced)
    with pytest.raises(Exception) as refused:
        media._hls_access("s0", req, state)
    assert getattr(refused.value, "status_code", None) == 401, refused.value
    assert not media._hls_authorized, "the removed sign-in is trusted for HLS"


def test_r6_p2_the_old_accounts_save_never_ends_the_new_accounts_keep_whatever_the_order(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """P2 (watch.py ``note_played_again`` -> ``note_asked_again``): the save's generation was checked, then the
    account removed and made again and the new one kept the same pack, then the old save ended "the keep" as of now:
    the new account's keep, 30 s old, was released. The ask now ends only the keep it found (its own, 120 s old)."""
    from app import watch
    from tests.test_accounts import MEMBER_PASSWORD

    state, mid = _keeper(authed)
    gone = _generation(state, "sister")
    real, once = watch.kept_held, [True]

    def replaced_meanwhile(state: Any, digests: set[str]) -> set[str]:
        if once and once.pop():
            state.auth.delete_user("sister")
            state.auth.create_user("sister", MEMBER_PASSWORD)
            with state.db.connect() as conn:  # the new account's own keep of the same copy
                conn.execute("INSERT INTO audit(created_at, username, action, target, detail) "
                             "VALUES(?, 'sister', 'kept-download', 'PACK.S01', ?)", (time.time() - 30, DIGEST))
        return real(state, digests)

    monkeypatch.setattr(watch, "kept_held", replaced_meanwhile)
    watch.note_played_again(state, "sister", mid, time.time(), gone)
    assert not once, "the save never reached the keep"
    assert DIGEST in real(state, {DIGEST}), "the removed account's save released the new account's keep"


def test_r6_p2_a_keep_let_in_before_the_name_was_made_again_never_lands_on_the_new_account(
        household: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """P2 (torrents.py ``keep``): Back's keep, let in for the old account, wrote its ``kept-download`` audit row by
    name after the name was made again: the new account held a keep it never made (Downloads, ready-ahead and Play's
    wait leave the copy alone for it). Now the name is made again only after that request, and its row is retired."""
    from app.routers import torrents

    h = household

    async def found(state: Any, info_hash: str) -> dict[str, Any]:
        return {"name": "PACK.S01"}

    monkeypatch.setattr(torrents, "_find", found)
    monkeypatch.setattr(torrents, "cancellable", lambda *a, **k: True)
    monkeypatch.setattr(torrents, "_others_took_part", lambda *a, **k: True)
    monkeypatch.setattr(torrents.race, "let_go", lambda *a, **k: None)

    def kept() -> int:
        with h.state.db.connect() as conn:
            return int(conn.execute("SELECT count(*) FROM audit WHERE username='sister' AND action='kept-download'"
                                    ).fetchone()[0])

    def ask(c: TestClient) -> httpx.Response:
        return c.post(f"/api/torrents/{DIGEST}/keep")

    first = h.setup()
    assert ask(first).status_code == 204 and kept() == 1  # the keep, unraced, is the account's own
    assert h.admin.delete("/api/admin/accounts/sister").status_code == 204 and kept() == 0

    def after() -> None:
        assert kept() == 0, "the new account holds the removed account's keep"

    codes = _at_each_step(h.admin, monkeypatch, h.setup, ask, lambda: _made_again(h.state, retire=True), (), after)
    assert 401 in codes, codes


def test_r6_p3_a_stream_refused_at_its_start_never_runs_its_body(authed: TestClient) -> None:
    """P3 (middleware.py ``AccountGuard``): a member's StreamingResponse whose account was removed during the request
    answered 401, but its generator had already been entered (a file opened, a transcode started). The refusal now
    comes at the response's start, before the body is asked for."""
    from fastapi.responses import StreamingResponse

    from app.deps import SessionDep, StateDep

    entered = threading.Event()

    async def body() -> Any:
        entered.set()
        yield b"the old account's bytes"

    async def endpoint(session: SessionDep, state: StateDep) -> StreamingResponse:
        state.auth.delete_user(session.username)
        return StreamingResponse(body(), media_type="application/octet-stream")

    # the module's ``from __future__ import annotations`` leaves strings FastAPI cannot resolve from a local import
    endpoint.__annotations__ = {"session": SessionDep, "state": StateDep, "return": StreamingResponse}
    authed.app.add_api_route("/api/test-d41-stream", endpoint, methods=["GET"])
    create(authed, "sister")
    old = member(authed, "sister")
    resp = old.get("/api/test-d41-stream")
    assert resp.status_code == 401, f"{resp.status_code} {resp.text[:200]}"
    assert not entered.is_set(), "the refused stream's body ran"


def test_r6_a_refusal_the_removals_end_lands_on_still_answers_401(authed: TestClient,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """The removal does two things at once: ``_still_account`` says no, and the request is ended (``cancel``). When the
    end landed on the refusal's own first send, the 401 was cancelled with it and the request answered nothing at all
    ("No response returned" from the middleware above; round 6's /api/auth/session sweep, 3 runs in 3). The refusal
    is sent shielded."""
    from app import middleware, security

    create(authed, "sister")
    old = member(authed, "sister")

    async def removed_and_ended(scope: Any) -> bool:  # the end is queued now and lands at the next send
        lease = security.REQUEST_LEASE.get()
        assert lease is not None and lease.cancel is not None
        lease.cancel()
        return False

    monkeypatch.setattr(middleware, "_still_account", removed_and_ended)
    resp = old.get("/api/playback")
    assert resp.status_code == 401, f"{resp.status_code} {resp.text[:200]}"
    assert resp.json()["detail"] == "Authentication required"


def test_r6_an_end_landing_as_the_answer_leaves_still_answers_in_full(authed: TestClient,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """The other order: the account is asked while still there (``_still_account`` says yes), and the removal ends the
    request just then. The gzip layer outside holds an answer's start until its body comes, so the end landed on the
    body's send with nothing on the wire, while the guard took the start as sent and never answered 401 either: no
    answer at all ("No response returned"; round 6's /api/auth/session made-again case, 3 runs in 3 after the
    shield). The guard now holds the start itself and sends it with the first body in one shielded step: the account
    was still that generation when asked, so its own answer leaves whole, and the end stops nothing half-sent."""
    from app import middleware, security

    create(authed, "sister")
    old = member(authed, "sister")

    async def ended_while_still_there(scope: Any) -> bool:
        lease = security.REQUEST_LEASE.get()
        assert lease is not None and lease.cancel is not None
        lease.cancel()
        return True

    monkeypatch.setattr(middleware, "_still_account", ended_while_still_there)
    resp = old.get("/api/playback")
    assert resp.status_code == 200, f"{resp.status_code} {resp.text[:200]}"
    assert resp.json() == []  # whole: member S's own (empty) Continue, parsed to its end


def test_r6_making_a_name_waits_for_its_removed_accounts_request_then_says_try_again(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The drain's bound: a request of the removed account still running past NAME_DRAIN_SECONDS (a thread stuck on
    the disk) and the administrator's create answers 422, try again in a moment, and makes nothing. Once it finishes,
    the name is made."""
    from app import security

    state = authed.app.state.cs
    monkeypatch.setattr(security, "NAME_DRAIN_SECONDS", 0.2)
    create(authed, "sister")
    lease = security.RequestLease()
    token = security.REQUEST_LEASE.set(lease)
    try:
        assert state.auth._hold("sister", _generation(state, "sister"))
    finally:
        security.REQUEST_LEASE.reset(token)
    assert state.auth.holding("sister") == 1
    state.auth.delete_user("sister")
    resp = authed.post("/api/admin/accounts", json={"username": "sister", "password": "member-password-123"})
    assert resp.status_code == 422 and resp.json()["detail"] == security.NAME_STILL_IN_USE, resp.text
    with state.db.connect() as conn:
        assert conn.execute("SELECT 1 FROM users WHERE username='sister'").fetchone() is None
    lease.leave()
    assert state.auth.holding("sister") == 0
    create(authed, "sister")


def test_r6_a_request_thread_cancelled_before_it_started_gives_its_hold_back() -> None:
    """An ended request's ``asyncio.to_thread`` cancels its pool future too. One that no thread had started never
    runs (so never leaves in its own ``finally``): the executor gives the count back, or the name stays held for good
    and every make-again of it answers try again (round 6's own tests hit it 4 runs in 5)."""
    from app import security

    pool = security.LeaseExecutor(max_workers=1)
    gate = threading.Event()
    try:
        blocker = pool.submit(gate.wait)  # no request: the one thread is busy, so the next future waits unstarted
        lease = security.RequestLease()
        token = security.REQUEST_LEASE.set(lease)
        try:
            queued = pool.submit(lambda: None)
            ran = pool.submit(lambda: None)
        finally:
            security.REQUEST_LEASE.reset(token)
        assert lease._busy == 3
        assert queued.cancel()
        assert lease._busy == 2
        gate.set()
        blocker.result(timeout=5)
        ran.result(timeout=5)
        assert wait_until(lambda: lease._busy == 1, timeout=5)  # the started thread gave its count back once, in run
        lease.leave()
        assert lease.done()
    finally:
        gate.set()
        pool.shutdown(wait=True)


@pytest.mark.parametrize("ending", ["signed-out", "removed"])
def test_r7_a_second_worker_hitting_hls_trust_inside_its_publishers_gap_is_never_trusted(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch, ending: str) -> None:
    """r5 item 3 (media.py ``_hls_access``): worker A reads the sign-in, the sign-in ends (the listener has no entry
    to forget yet), A publishes its trust entry and only then sees the ending. Worker B, asking for the next segment
    inside that gap, hit the entry: no sign-in read, no hold on the name, and ``_callers`` let it in by the name. Now
    an entry is trusted only while no sign-in ended since it was read (and while its generation may hold the name):
    both workers answer 401 and nothing is trusted."""
    from app import deps
    from app.routers import media

    state = authed.app.state.cs
    create(authed, "sister")
    old = member(authed, "sister")
    req = _hls_request(old)
    monkeypatch.setattr(media, "_callers", lambda session_id, request, state, username: None)
    real, once = deps.require_session, [True]

    def read_then_ended(request: Any, state: Any) -> Any:
        session = real(request, state)
        if once and once.pop():
            if ending == "removed":
                state.auth.delete_user("sister")
            else:
                state.auth.end_session(session.digest)
        return session

    second: dict[str, Any] = {}

    class Gap(dict):  # A's entry is published: B asks right then, before A's own check
        def __setitem__(self, key: str, value: Any) -> None:
            super().__setitem__(key, value)
            if second:
                return
            second["asked"] = True

            def worker() -> None:
                try:
                    second["answer"] = media._hls_access("s0", req, state)
                except Exception as exc:  # noqa: BLE001 - the answer is the point
                    second["answer"] = getattr(exc, "status_code", exc)

            b = threading.Thread(target=worker, name="hls-worker-b")
            b.start()
            b.join(10)

    monkeypatch.setattr(media, "_hls_authorized", Gap())
    monkeypatch.setattr(media, "require_session", read_then_ended)
    with pytest.raises(Exception) as refused:
        media._hls_access("s0", req, state)
    assert getattr(refused.value, "status_code", None) == 401, refused.value
    assert second.get("answer") == 401, f"the second worker was trusted inside the gap: {second}"
    assert not media._hls_authorized, "the ended sign-in is trusted for HLS"


def test_r7_an_hls_trust_hit_holds_the_name_as_a_read_sign_in_does(authed: TestClient,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """r5 item 3: a segment let in by a trusted entry is a running request of that name too. It holds the name
    (``AuthService._hold``) until it finishes, so making the name again waits for it (round 6's drain)."""
    from app import security
    from app.routers import media

    state = authed.app.state.cs
    create(authed, "sister")
    req = _hls_request(member(authed, "sister"))
    monkeypatch.setattr(media, "_callers", lambda session_id, request, state, username: None)
    media._hls_authorized.clear()
    assert media._hls_access("s0", req, state) == "sister"  # the entry is written
    monkeypatch.setattr(media, "require_session", lambda request, state: pytest.fail("the entry was not used"))
    lease = security.RequestLease()
    token = security.REQUEST_LEASE.set(lease)
    try:
        assert media._hls_access("s0", req, state) == "sister"
    finally:
        security.REQUEST_LEASE.reset(token)
    assert state.auth.holding("sister") == 1, "a trusted segment holds nothing of its name"
    lease.leave()
    assert state.auth.holding("sister") == 0


def test_r7_p2_a_level_set_the_moment_the_name_exists_again_is_kept(authed: TestClient,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """P2 (admin.py ``create_account``): the account was committed, then ``ratings.forget`` ran. An administrator's
    level saved in between (the row and memory) was forgotten from memory, and the child read as unrestricted until
    the next reload: a parental-control hole. Now what memory holds for the name goes before the account exists."""
    from app import ratings
    from tests.test_accounts import MEMBER_PASSWORD

    state = authed.app.state.cs
    create(authed, "sister")
    state.auth.delete_user("sister")
    real = state.auth._insert_user

    def exists_then_restricted(username: str, hashed: str) -> None:
        real(username, hashed)
        ratings.set_level(state, username, "kids")  # the PATCH, landing the moment the account exists

    monkeypatch.setattr(state.auth, "_insert_user", exists_then_restricted)
    resp = authed.post("/api/admin/accounts", json={"username": "sister", "password": MEMBER_PASSWORD})
    assert resp.status_code == 201, resp.text
    assert ratings.level_of(state, "sister") == "kids", "the level saved as the account was made reads as unrestricted"
    ratings.of(state).levels_loaded = False
    assert ratings.level_of(state, "sister") == "kids"


# ----- Day 41 round 8 (the desk's block of b0843d76): a name's forget runs only while its state is pinned ------------
class _FirstCreateEntry:
    """``AuthService._names``, running ``then`` once at the first entry made by ``create_user`` (``_create``): the moment
    after its first check that the name is free, before it holds the name (``_creating``)."""

    def __init__(self, inner: Any, then: Callable[[], None]) -> None:
        self.inner, self.then = inner, then

    def __enter__(self) -> Any:
        import sys

        if self.then is not None and sys._getframe(1).f_code.co_name == "_create":
            then, self.then = self.then, None
            then()
        return self.inner.__enter__()

    def __exit__(self, *exc: Any) -> Any:
        return self.inner.__exit__(*exc)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def _kids_in_memory_and_after_a_reload(state: Any, why: str) -> None:
    from app import ratings

    assert ratings.level_of(state, "sister") == "kids", why
    ratings.of(state).levels_loaded = False
    assert ratings.level_of(state, "sister") == "kids", "the saved level changed"


def test_r8_overlapping_creates_never_forget_the_level_of_the_account_that_won(authed: TestClient,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """r6 P2 (security.py ``create_user``): create B found the name free, then paused before holding it. Create A
    committed, an administrator set its level to kids, then B held the name, forgot what memory had for it (the level)
    and only then found the duplicate (422). The row said kids, memory said unrestricted until the next reload. Now B
    asks again once it holds the name, before any forget."""
    from functools import partial

    from app import ratings
    from app.routers import admin
    from tests.test_accounts import MEMBER_PASSWORD

    state = authed.app.state.cs

    def a_wins_and_is_restricted() -> None:
        state.auth.create_user("sister", MEMBER_PASSWORD, forget=partial(admin._forget_name, state))
        ratings.set_level(state, "sister", "kids")

    monkeypatch.setattr(state.auth, "_names", _FirstCreateEntry(state.auth._names, a_wins_and_is_restricted))
    resp = authed.post("/api/admin/accounts", json={"username": "sister", "password": MEMBER_PASSWORD})
    assert resp.status_code == 422, resp.text
    assert "already taken" in resp.json()["detail"]
    _kids_in_memory_and_after_a_reload(state, "the losing create cleared the winner's level from memory")


def test_r8_a_late_delete_cleanup_never_clears_the_replacement_accounts_level(authed: TestClient,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """Older than r7 (admin.py ``delete_account``): the delete forgot the name's level after its hold on the name ended.
    A create waiting for that hold made the name again, an administrator set kids, then the late forget cleared it from
    memory. Now the forget runs inside the removal, while the name is still held."""
    from functools import partial

    from app import ratings
    from app.routers import admin
    from tests.test_accounts import MEMBER_PASSWORD

    state = authed.app.state.cs
    create(authed, "sister")
    real = state.auth.delete_user

    def removed_then_made_again(username: str, **kwargs: Any) -> None:
        real(username, **kwargs)
        assert not state.auth._deleting, "the hold on the name outlived the removal"
        state.auth.create_user(username, MEMBER_PASSWORD, forget=partial(admin._forget_name, state))
        ratings.set_level(state, username, "kids")

    monkeypatch.setattr(state.auth, "delete_user", removed_then_made_again)
    assert authed.delete("/api/admin/accounts/sister").status_code == 204
    _kids_in_memory_and_after_a_reload(state, "the delete's late cleanup cleared the new account's level")


def test_r8_a_second_delete_finding_no_account_forgets_nothing(authed: TestClient) -> None:
    """The same class, a second press: a delete that passed its check while the account existed, then found it already
    removed, still forgot the name's level after its hold, over an account made meanwhile. Now a removal that finds no
    account answers 404 and forgets nothing."""
    from functools import partial

    from app import ratings
    from app.routers import admin
    from tests.test_accounts import MEMBER_PASSWORD

    state = authed.app.state.cs
    create(authed, "sister")
    state.auth.delete_user("sister")  # the first press
    real = state.auth.delete_user
    state.auth._member = lambda username: None  # the second press passed its check before the first removed it

    def then_made_again(username: str, **kwargs: Any) -> None:
        try:
            real(username, **kwargs)
        finally:
            del state.auth._member
            state.auth.create_user(username, MEMBER_PASSWORD, forget=partial(admin._forget_name, state))
            ratings.set_level(state, username, "kids")

    state.auth.delete_user = then_made_again
    try:
        assert authed.delete("/api/admin/accounts/sister").status_code == 404
    finally:
        del state.auth.delete_user
        state.auth.__dict__.pop("_member", None)
    with state.db.connect() as conn:
        assert conn.execute("SELECT 1 FROM users WHERE username = 'sister'").fetchone(), "the new account went"
    _kids_in_memory_and_after_a_reload(state, "the second press cleared the new account's level")
