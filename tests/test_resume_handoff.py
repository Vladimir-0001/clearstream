"""Read an acknowledged save on either side of the writer retiring its in-memory point."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from app import db, saves
from app.routers import playback
from tests.conftest import login
from tests.helpers import screen


@pytest.fixture
def video(authed):
    authed.app.state.cs.indexer.scan()
    mid = authed.get("/api/media?kind=video").json()["items"][0]["id"]
    return f"/api/playback/{mid}", mid


def _after_first_read(monkeypatch, key, action):
    """Finish the real single-row SELECT, then run action before its caller sees that row."""
    execute = db._Connection.execute
    captured = []

    def intercept(conn, sql, params=()):
        cursor = execute(conn, sql, params)
        query = "selectposition,duration,updated_atfromuser_playback"
        if not captured and params == key and "".join(sql.lower().split()).startswith(query):
            row = cursor.fetchone()
            captured.append(row[0])
            action()
            return SimpleNamespace(fetchone=lambda: row)
        return cursor

    monkeypatch.setattr(db._Connection, "execute", intercept)
    return captured


@pytest.fixture
def stalled(authed, video, monkeypatch):
    """Seed 10 s, then hold the real writer while the journal can still acknowledge saves."""
    path, mid = video
    state = authed.app.state.cs
    key = (state.settings.admin_username, mid)
    writer = playback._saves(state)
    now = time.time()

    def put(position, at):
        body = {"position": position, "duration": 5400, "observed_at": at}
        assert authed.put(path, json=body).status_code == 204

    put(10, now - 600)
    assert writer.flush(5)
    release = threading.Event()
    write = writer._write

    def held(key, point):
        if not release.wait(15):
            return TimeoutError("resume read waited for the writer")
        return write(key, point)

    monkeypatch.setattr(writer, "_write", held)
    try:
        yield path, key, writer, release, put, now
    finally:
        release.set()
        assert writer.flush(5)


@pytest.mark.parametrize("short_play", [False, True], ids=["get", "keep"])
def test_commit_during_resume_read(authed, stalled, monkeypatch, short_play):
    """A 204 with 10 s stored, then 119 s journaled (or a meaningful point for the short-play guard)."""
    path, key, writer, release, put, now = stalled
    target = 420 if short_play else 119
    put(target, now - 300)
    point = writer.pending(key, 0)
    assert point and point.journaled and not point.written.is_set()
    assert authed.get(path).json()["position"] == target  # before commit, writer still blocked
    if not short_play:
        assert authed.get("/api/playback").json() == []

    def commit():
        release.set()
        assert writer.flush(5)
        assert point.written.is_set() and point.error is None and writer.pending(key) is None

    captured = _after_first_read(monkeypatch, key, commit)
    if short_play:
        put(20, now)  # must not overwrite the meaningful place when its write lands during _kept_point
        assert writer.flush(5)
    else:
        assert authed.get(path).json()["position"] == target
    assert captured == [10]
    assert authed.get(path).json()["position"] == target  # after commit


@pytest.mark.parametrize("short_play", [False, True], ids=["get", "keep"])
@pytest.mark.parametrize("retire", [False, True], ids=["pending", "already-committed"])
def test_save_arrives_after_an_empty_sample(authed, stalled, monkeypatch, short_play, retire):
    path, key, writer, release, put, now = stalled
    other = screen(authed)
    login(other)
    pending = writer.pending
    sampled, resume = threading.Event(), threading.Event()

    def pause_first(k, generation=None):
        point = pending(k, generation)
        if k == key and not sampled.is_set():
            assert point is None
            sampled.set()
            assert resume.wait(10)
        return point

    def commit():
        release.set()
        assert writer.flush(5) and pending(key, 0) is None

    monkeypatch.setattr(writer, "pending", pause_first)
    with ThreadPoolExecutor(max_workers=1) as pool:
        read = pool.submit(put, 20, now) if short_play else pool.submit(authed.get, path)
        try:
            assert sampled.wait(5)
            body = {"position": 420, "duration": 5400, "observed_at": now - 300}
            assert other.put(path, json=body).status_code == 204
            point = pending(key, 0)
            assert point and point.journaled and not point.written.is_set()
            assert other.get(path).json()["position"] == 420
            if retire:  # even the second sample will be empty, with a commit between the two
                captured = _after_first_read(monkeypatch, key, commit)
        finally:
            resume.set()
        result = read.result(timeout=5)
        if retire:
            assert captured == [10]
        if not short_play:
            assert result.json()["position"] == 420
    release.set()
    assert writer.flush(5)
    assert authed.get(path).json()["position"] == 420


@pytest.mark.parametrize("short_play", [False, True], ids=["get", "keep"])
def test_continuous_replacement_is_bounded_and_preserves_the_save(authed, stalled, monkeypatch, short_play):
    path, key, writer, release, put, now = stalled
    put(420, now - 300)
    point = writer.pending(key, 0)
    assert point and point.journaled and not point.written.is_set()
    execute = db._Connection.execute
    reads = 0
    current = point

    def replace_each_read(conn, sql, params=()):
        nonlocal reads, current
        cursor = execute(conn, sql, params)
        if params == key and "".join(sql.lower().split()).startswith("selectposition,duration,updated_atfromuser_playback"):
            reads += 1
            if reads <= 2048:  # finite even on the unbounded implementation
                current = saves.Point(420 + reads, 5400, point.updated_at, lambda conn: None)
        return cursor

    with monkeypatch.context() as patch:
        patch.setattr(db._Connection, "execute", replace_each_read)
        patch.setattr(writer, "pending", lambda k, generation: current if (k, generation) == (key, 0) else None)
        patch.setattr(writer, "submit", lambda *args: pytest.fail("unstable read submitted a short save"))
        response = authed.put(path, json={"position": 20, "duration": 5400}) if short_play else authed.get(path)
    assert 1 <= reads <= 3
    assert response.status_code == 503 and response.headers["Retry-After"] == "1"
    assert "position" not in response.json()
    assert writer.pending(key, 0) is point and not point.written.is_set()
    release.set()
    assert writer.flush(5)
    assert authed.get(path).json()["position"] == 420


@pytest.fixture
def stored(authed, video, monkeypatch):
    """Simulate queue changes on an idle writer. Keep SQLite and pending's key/generation filtering real."""
    path, mid = video
    state = authed.app.state.cs
    key = (state.settings.admin_username, mid)
    writer = playback._saves(state)
    stamp = time.time() - 60
    assert authed.put(path, json={"position": 10, "duration": 5400, "observed_at": stamp}).status_code == 204
    assert writer.flush(5)
    with monkeypatch.context() as patch:
        patch.setattr(writer, "_newest", {})
        yield path, key, stamp, writer._newest


@pytest.mark.parametrize("change, expected", [("tie", 30), ("newer", 25), ("delete", 0), ("late retry", 25)])
def test_retired_point_cannot_undo_a_rewind_or_deletion(authed, stored, monkeypatch, change, expected):
    path, key, stamp, pending = stored
    point = saves.Point(420, 5400, stamp, lambda conn: None)
    pending[key] = point
    assert authed.get(path).json()["position"] == 420  # still pending wins an equal timestamp

    def retire():
        del pending[key]
        point.written.set()
        with authed.app.state.cs.db.connect() as conn:
            if change == "delete":
                conn.execute("DELETE FROM user_playback WHERE username=? AND media_id=?", key)
            else:
                at = stamp if change == "tie" else stamp + 2
                conn.execute("UPDATE user_playback SET position=?,updated_at=? WHERE username=? AND media_id=?",
                             (expected, at, *key))
        if change == "late retry":
            pending[key] = saves.Point(350, 5400, stamp + 1, lambda conn: None)

    captured = _after_first_read(monkeypatch, key, retire)
    assert authed.get(path).json()["position"] == expected
    assert captured == [10]


def test_only_this_accounts_generation_and_title_can_supply_a_pending_point(authed, stored):
    path, (name, mid), stamp, pending = stored
    for key, generation in [((name, mid), 1), ((name, mid + 1), 0), (("other", mid), 0)]:
        pending[key] = saves.Point(420, 5400, stamp + 1, lambda conn: None, generation=generation)
    assert authed.get(path).json()["position"] == 10
    pending[(name, mid)] = saves.Point(420, 5400, stamp - 1, lambda conn: None)
    assert authed.get(path).json()["position"] == 10  # a delayed save cannot undo a newer committed rewind


@pytest.mark.parametrize("phone_then", [600.0, 610.0, 120.0], ids=["same-place", "played-on", "jumped-back"])
def test_paused_screen_back_never_undoes_a_newer_place(authed, video, phone_then):
    """Bugfinder #237: a phone paused at 10:00, the laptop (another sign-in) watches on to 40:00; the phone comes back
    and saves its 10:00 again with a fresh stamp. The newer 40:00 stays. A move of the phone's own still wins."""
    path, mid = video
    state = authed.app.state.cs
    laptop = screen(authed)
    login(laptop)
    now = time.time()

    def saved():
        assert playback._saves(state).flush(5)
        return authed.get(path).json()["position"]

    assert authed.put(path, json={"position": 600, "duration": 5400, "observed_at": now - 120}).status_code == 204
    assert saved() == 600
    assert laptop.put(path, json={"position": 2400, "duration": 5400, "observed_at": now - 60}).status_code == 204
    assert saved() == 2400
    assert authed.put(path, json={"position": phone_then, "duration": 5400, "observed_at": now}).status_code == 204
    assert saved() == (2400 if phone_then == 600 else phone_then)
