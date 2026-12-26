"""Day-22 review fixes, server (docs/SECURITY.md "Day 22: security" and docs/STREAMING.md "Day 22: server", "Review
fixes").

SHOULD-1/SHOULD-3: a qBittorrent stall decides by the last full list the qBittorrent client itself received (its
``on_torrents``), whoever asked; never by a caller's list. With nothing known since the start, a finished sighting
of any age whose path, size and mtime still match keeps a film open. NIT-4: one save writer per server, and points
still waiting are written before the server stops. NIT-8: a point waiting when its account is removed writes nothing.
SHOULD-2 (PT-74): a dead magnet another member joined is removed one metadata wait after the newest join.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import saves
from app.main import build_state, create_app
from app.routers import media, playback
from tests.conftest import login
from tests.test_accounts import create, member
from tests.test_d22_security import OPEN, PACK, SHUT, _listed, _reach, theirs  # noqa: F401 - fixture
from tests.test_watch_member_view import _put

FILM = "Admins.Film.2010.1080p.WEB-DL.x264-SBX"  # the administrator's Get & play download, finished
FILM_HASH = "f" * 40
FILM_FILE = f"{FILM}/{FILM}.mp4"


@pytest.fixture
def film(theirs, media_root, fake_qbit) -> dict[str, Any]:  # noqa: F811
    """The family's shape: a film the administrator got through Get & play (a recorded submission with the folder
    qBittorrent said it landed in), finished and seeding, never watched by a member; and member B's pack still coming.
    member S is the member opening the film."""
    state = theirs["state"]
    with state.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username, rel_path) "
                     "VALUES(?, 'magnet', ?, ?, ?, 'admin', ?)",
                     (time.time() - 86400, f"magnet:?xt=urn:btih:{FILM_HASH}&dn={FILM}", FILM_HASH, FILM, FILM))
    (media_root / FILM).mkdir()
    (media_root / FILM_FILE).write_bytes(b"\0\0\0\x18ftypmp42" + b"\0" * 4096)
    _put(fake_qbit, FILM_HASH, FILM, state="stalledUP")
    fake_qbit.torrents[FILM_HASH]["progress"] = 1.0
    state.indexer.scan()
    with state.db.connect() as conn:
        row = dict(conn.execute("SELECT id, rel_path, size, mtime FROM media WHERE rel_path = ?",
                                (FILM_FILE,)).fetchone())
    create(theirs["admin"], "sister")
    return {**theirs, "sister": member(theirs["admin"], "sister"), "film": row}


def _restart(state: Any) -> None:
    state.__dict__.pop("_coming_known", None)  # a fresh start: nothing known of qBittorrent's answers
    state.__dict__.pop("_finished_memory", None)
    state.qbit._read_cache.clear()


# ----- SHOULD-1: the last answer is the client's, whoever asked


def test_a_finished_get_and_play_film_stays_open_in_a_stall_after_a_restart(film) -> None:
    """Before: only a member's request path recorded qBittorrent's answer, so after a restart the administrator's
    Downloads page (and every background service) asked and answered, the stall came, and the film was 404 for
    member S on item, playback-info and stream, and missing from her list."""
    from tests.test_d17_pt57 import _stalled

    state, sister, ids, fid = film["state"], film["sister"], film["ids"], film["film"]["id"]
    _restart(state)
    assert film["admin"].get("/api/torrents").status_code == 200  # qBittorrent answers the administrator
    assert getattr(state, "_coming_known", None) is not None, "the answer wasn't kept (was: a member's paths only)"
    for how in ("timeout", "down"):
        with _stalled(state, how):
            assert _reach(sister, fid) == OPEN, f"{how}: the finished film was shut"
            assert _reach(sister, ids[1]) == SHUT, f"{how}: rowan's episode still coming stays hidden"
            if how == "down":
                assert _listed(sister, fid) and not _listed(sister, ids[1])


def test_with_nothing_known_an_old_finished_sighting_still_matching_keeps_the_film_open(film) -> None:
    """Stalled since the start: a sighting older than FINISHED_KEPT_SECONDS counts while the file's path, size and
    mtime are still the ones qBittorrent cleared (before: 30 days and then shut). A changed stamp stays shut."""
    from tests.test_d17_pt57 import _stalled

    state, sister, ids, row = film["state"], film["sister"], film["ids"], film["film"]
    old = time.time() - media.FINISHED_KEPT_SECONDS - 10 * 86400
    with state.db.connect() as conn:
        conn.execute("INSERT INTO media_finished(media_id, rel_path, size, mtime, seen_at) VALUES(?, ?, ?, ?, ?)",
                     (row["id"], row["rel_path"], row["size"], row["mtime"] - 1, old))  # written since: stale
    _restart(state)
    with _stalled(state, "down"):
        assert _reach(sister, row["id"]) == SHUT, "a file written since its sighting is not known finished"
        with state.db.connect() as conn:
            conn.execute("UPDATE media_finished SET mtime = ? WHERE media_id = ?", (row["mtime"], row["id"]))
        assert _reach(sister, row["id"]) == OPEN, "was 404/404/404: the sighting was 40 days old"
        assert _listed(sister, row["id"]) and not _listed(sister, ids[1])
        assert _reach(sister, ids[1]) == SHUT


# ----- SHOULD-3: never a caller's list


def test_a_callers_list_never_replaces_the_last_answer(film) -> None:
    state = film["state"]
    _restart(state)
    assert film["admin"].get("/api/torrents").status_code == 200
    known = list(state._coming_known)
    assert [rel for _d, rel in known] == [PACK]
    assert asyncio.run(media._downloading_for_others(state, [])) == []  # health._unreachable's list, empty
    assert state._coming_known == known, "a caller's list replaced what is still coming"


def test_the_client_tells_each_full_answer_once() -> None:
    heard: list[int] = []
    answer = [{"hash": "a" * 40, "progress": 0.5}]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/auth/login"):
            return httpx.Response(200, text="Ok.")
        return httpx.Response(200, json=answer)

    async def run() -> None:
        from app.qbit import QbitClient

        client = QbitClient("http://qbit", "u", "p", transport=httpx.MockTransport(handler))
        client.on_torrents = lambda torrents: heard.append(len(torrents))
        await asyncio.gather(*(client.torrents() for _ in range(3)))  # one shared answer
        await client.torrents(category="films")  # a category's list is not the whole of what is coming
        client._read_cache.clear()
        await client.torrents()
        await client.aclose()

    asyncio.run(run())
    assert heard == [1, 1]


# ----- NIT-4: the save writer's lifecycle


def test_two_first_saves_make_one_writer(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    state, made = authed.app.state.cs, []
    state.__dict__.pop("_saves", None)
    real = saves.Saves

    class Slow(real):  # the first save's writer takes a moment to make (a busy host)
        def __init__(self, db: Any, on_written: Any, busy: Any, journal: Any = None, rebuild: Any = None,
                     retired: tuple[Any, ...] = ()) -> None:
            time.sleep(0.05)
            made.append(self)
            super().__init__(db, on_written, busy, journal, rebuild, retired)

    monkeypatch.setattr(saves, "Saves", Slow)
    start, got = threading.Barrier(4), []

    def first() -> None:
        start.wait()
        got.append(playback._saves(state))

    threads = [threading.Thread(target=first) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(made) == 1, f"{len(made)} writers"
    assert all(g is got[0] for g in got)


def _stored(state: Any, mid: int, username: str = "admin") -> dict[str, Any] | None:
    with state.db.connect() as conn:
        row = conn.execute("SELECT position FROM user_playback WHERE media_id=? AND username=?",
                           (mid, username)).fetchone()
    return None if row is None else dict(row)


def _video(client: TestClient) -> tuple[str, int]:
    client.app.state.cs.indexer.scan()
    mid = client.get("/api/media?kind=video").json()["items"][0]["id"]
    return f"/api/playback/{mid}", int(mid)


def test_a_point_still_waiting_is_written_before_the_server_stops(settings, fake_qbit, upstream,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """Before: the server stopped (and closed its pool) with the point still in memory; only the process's exit hook
    might write it, after logging had flushed."""
    state = build_state(settings, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                        http_transport=httpx.MockTransport(upstream.handler))
    real = playback._write_point

    def stuck(conn: Any, params: tuple[Any, ...]) -> None:
        time.sleep(1.5)  # the disk holds the write past the answer
        real(conn, params)

    with TestClient(create_app(state=state, start_background=False)) as client:
        login(client)
        path, mid = _video(client)
        monkeypatch.setattr(playback, "_write_point", stuck)
        assert client.put(path, json={"position": 700, "duration": 3600}).status_code == 204
        assert _stored(state, mid) is None
    assert _stored(state, mid) == {"position": 700}


# ----- NIT-8: a removed account's waiting point


def test_a_point_waiting_when_its_account_is_removed_writes_nothing(authed: TestClient,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    create(authed)
    rowan = member(authed)
    path, mid = _video(authed)
    state, held = authed.app.state.cs, threading.Event()
    real = playback._write_point

    def stuck(conn: Any, params: tuple[Any, ...]) -> None:
        held.wait(5)
        real(conn, params)

    monkeypatch.setattr(playback, "_write_point", stuck)
    assert rowan.put(path, json={"position": 300, "duration": 3600}).status_code == 204
    state.auth.delete_user("rowan")
    held.set()
    assert state._saves.settle(("rowan", mid), 5)
    assert _stored(state, mid, "rowan") is None, "the removed account's point came back"
    assert authed.put(path, json={"position": 40, "duration": 3600}).status_code == 204  # the administrator's
    assert state._saves.settle(("admin", mid), 5)
    assert _stored(state, mid) == {"position": 40}


# ----- NIT-5: one deadline for a removal from Continue watching


def test_a_removal_waits_one_save_budget_in_all(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A save of the point stuck on the disk (the settle waits it out) and another writer holding the lock: the
    removal answers 503 after one SAVE_WAIT_MS in all (before: the settle's, then the lock's own, twice that)."""
    from tests.test_d7_stall import hold_write_lock

    monkeypatch.setattr(playback, "SAVE_WAIT_MS", 800)
    path, mid = _video(authed)
    real, held = playback._write_point, threading.Event()

    def stuck(conn: Any, params: tuple[Any, ...]) -> None:
        held.wait(5)
        real(conn, params)

    monkeypatch.setattr(playback, "_write_point", stuck)
    assert authed.put(path, json={"position": 900, "duration": 3600}).status_code == 204
    holder = hold_write_lock(authed, 3.0)
    started = time.monotonic()
    resp = authed.delete(path)
    took = time.monotonic() - started
    held.set()
    holder.join()
    assert resp.status_code == 503
    assert 0.7 < took < 1.3, f"{took:.2f} s (was the settle's 0.8 s and then the lock's own 0.8 s)"
