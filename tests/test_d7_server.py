"""Day 7, server team (docs/SECURITY.md "Day 7: server", docs/PERFORMANCE.md "Day 7: server").

1. The diagnostics the client teams need: ``left_reload`` (a failure while the page was out of sight loaded the film
   again) and ``pip`` (with a bounded ``pip`` step), bounded and rate-limited like every report; a damage report's
   ``trigger: "sound"`` is kept with the spot, and the title page's words say the sound may drop out there.
2. ``subtitle_streams`` read ``_probe_cache`` from a worker thread: the cache is read on the event loop now.
3. ``DELETE …/copy-refused`` said 204 when the stored plans couldn't be changed: now 503 and words that say so (this
   process's copy is cleared all the same).
4. A plan variant stored (or read back) after a ``copy_refused`` mark was unmarked: an Apple client asking for that
   variant got the copy again.
5. ``deps.get_state`` was a sync dependency (an anyio worker thread per request, so a full thread pool held up even
   the routes that never touch the disk); the idle TRUNCATE checkpoint copied the WAL back while holding the write
   lock.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio.to_thread
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import db as dbmod
from app import deps, health, transcode
from app.routers import media
from tests.test_d5_applehevc import HEVC_MKV, IPHONE_APP, films  # noqa: F401 - shared fixture
from tests.test_d6_review_server import _DB, COPIED_HEVC, MIME, PATH, STAMP, _Conn, _LoopOnly
from tests.test_security_d6 import _info, _report, _stored, household  # noqa: F401 - shared fixture

PIP = {"event": "pip", "mode": "remux", "engine": "mms", "position": 61.5}


def _diag(client: TestClient, mid: int, body: dict[str, Any]) -> int:
    return client.post(f"/api/media/{mid}/diagnostic", json=body, headers={"User-Agent": IPHONE_APP}).status_code


def _records(caplog: pytest.LogCaptureFixture, event: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "player diagnostic" and getattr(r, "diag_event", "") == event]


# ----- 1. left_reload, pip, and the sound's damage

def test_left_reload_is_accepted_and_logged_as_no_fault(household, caplog) -> None:  # noqa: F811
    _, who, ids = household
    caplog.set_level(logging.INFO, logger="app.routers.media")
    body = {"event": "left_reload", "mode": "remux", "engine": "mms", "position": 554.8, "reason": "decode",
            "trigger": "hidden", "code": 3, "error": "MediaError: PIPELINE_ERROR_DECODE", "waited_ms": 0}
    assert _diag(who["sister"], ids["Mr.Halfway"], body) == 204
    [record] = _records(caplog, "left_reload")
    assert record.levelno == logging.INFO, "the device's, not the film's"
    assert (record.diag_trigger, record.diag_reason, record.diag_code) == ("hidden", "decode", 3)  # type: ignore[attr-defined]
    assert health.stored(who["admin"].app.state.cs.db, ids["Mr.Halfway"])["status"] == "unchecked", "nothing kept"  # type: ignore[attr-defined]


@pytest.mark.parametrize("step, level", [("requested", logging.INFO), ("entered", logging.INFO),
                                         ("left", logging.INFO), ("refused", logging.WARNING)])
def test_pip_steps_are_accepted_and_a_refusal_is_a_warning(household, caplog, step, level) -> None:  # noqa: F811
    _, who, ids = household
    caplog.set_level(logging.INFO, logger="app.routers.media")
    error = "NotAllowedError: The request is not allowed by the user agent" if step == "refused" else ""
    assert _diag(who["sister"], ids["Mr.Halfway"], PIP | {"pip": step, "error": error}) == 204
    [record] = _records(caplog, "pip")
    assert record.levelno == level and record.diag_pip == step and record.diag_error == error  # type: ignore[attr-defined]


@pytest.mark.parametrize("body", [
    PIP,  # a pip report says which step
    PIP | {"pip": "maybe"},  # only the four steps
    {"event": "start", "mode": "remux", "pip": "entered"},  # and only with the pip event
    PIP | {"pip": "refused", "error": "x" * 161},  # the error's words are bounded as every report's
    {"event": "left_reload", "trigger": "t" * 17},
    {"event": "left_reload", "reason": "r" * 41},
    {"event": "left_reload", "waited_ms": -1},
    {"event": "left_reload", "damaged_at": 12},  # a reload names no damaged spot
])
def test_the_new_reports_are_bounded(household, body) -> None:  # noqa: F811
    _, who, ids = household
    assert _diag(who["sister"], ids["Mr.Halfway"], body) == 422


def test_the_new_reports_share_the_accounts_rate_limit(household) -> None:  # noqa: F811
    _, who, ids = household
    codes = [_diag(who["sister"], ids["Mr.Halfway"], PIP | {"pip": "entered"} if i % 2 else
                   {"event": "left_reload", "trigger": "back", "waited_ms": 1200})
             for i in range(media.DIAGNOSTICS_PER_MINUTE + 1)]
    assert codes[:-1] == [204] * media.DIAGNOSTICS_PER_MINUTE and codes[-1] == 429


def test_an_unknown_id_is_the_same_404_for_the_new_reports(household) -> None:  # noqa: F811
    _, who, _ids = household
    assert _diag(who["sister"], 999_999, PIP | {"pip": "entered"}) == 404
    assert _diag(who["sister"], 999_999, {"event": "left_reload"}) == 404


def _damaged(client: TestClient, mid: int, at: float, trigger: str) -> None:
    body = {"event": "damaged", "mode": "remux", "damaged_at": at, "reason": "skipped", "trigger": trigger}
    assert _diag(client, mid, body) == 204


def _played_words(client: TestClient, mid: int) -> dict[str, str]:
    resp = client.get(f"/api/media/{mid}/health")
    assert resp.status_code == 200, resp.text
    return {i["code"]: i["message"] for i in resp.json().get("issues", []) if i["code"].startswith("played_")}


def test_a_sound_damage_report_is_kept_as_the_sounds(household) -> None:  # noqa: F811
    admin, who, ids = household
    film = ids["H264"]
    _damaged(who["sister"], film, 59.4, "sound")
    assert _played_words(who["sister"], film) == {
        "played_sound": "The sound may drop out around 0:59 (a player lost the sound there)"}
    [spot] = health.played_details(admin.app.state.cs.db, [film])[film]  # type: ignore[attr-defined]
    assert spot["sound"] is True and spot["reporters"] == 1
    assert _played_words(who["mallory"], film) == {}, "one account's word still warns only that account"
    # A report about the picture near it: the spot is a glitch, not the sound's only.
    _damaged(who["mallory"], film, 70, "decode")
    assert _played_words(admin, film) == {
        "played_damage": "This copy may glitch around 0:59 (a player couldn’t play through it)"}


def test_sound_and_picture_spots_are_told_apart_on_one_file(household) -> None:  # noqa: F811
    admin, _who, ids = household
    film = ids["H264"]
    _damaged(admin, film, 59, "sound")
    _damaged(admin, film, 600, "frozen")
    _damaged(admin, film, 1200, "sound")
    assert _played_words(admin, film) == {
        "played_damage": "This copy may glitch around 10:00 (a player couldn’t play through it)",
        "played_sound": "The sound may drop out around 0:59, 20:00 (a player lost the sound there)"}
    summary = admin.get("/api/health").json()
    [row] = [r for r in summary["items"] if r["id"] == film]
    assert [p["sound"] for p in row["played"]] == [True, False, True]
    assert summary["counts"]["warning"] >= 1


def test_the_sound_column_is_added_to_an_older_database(tmp_path: Path) -> None:
    file = tmp_path / "old.sqlite3"
    with sqlite3.connect(file) as conn:  # media_damage as days 4 to 6 made it
        conn.execute("CREATE TABLE media_damage (media_id INTEGER NOT NULL, at_seconds INTEGER NOT NULL, "
                     "rel_path TEXT NOT NULL, size INTEGER NOT NULL, mtime REAL NOT NULL, reports INTEGER NOT NULL "
                     "DEFAULT 1, reported_at REAL NOT NULL, reporters TEXT NOT NULL DEFAULT '[]', confirmed INTEGER "
                     "NOT NULL DEFAULT 0, PRIMARY KEY(media_id, at_seconds))")
        conn.execute("INSERT INTO media_damage VALUES (1, 554, 'a.mkv', 1, 1.0, 1, 1.0, '[]', 0)")
    db = dbmod.Database(file)
    db.initialize()
    try:
        with db.connect() as conn:
            assert [tuple(r) for r in conn.execute("SELECT at_seconds, sound FROM media_damage")] == [(554, 0)]
    finally:
        db.close()


# ----- 2. subtitle_streams: the cache on the event loop, only SQLite in the thread

def test_the_subtitle_routes_read_the_cache_on_the_event_loop(household, monkeypatch) -> None:  # noqa: F811
    admin, _who, ids = household
    show = ids["Mr.Halfway"]
    # The shared day-5 fixture deliberately stores legacy plans. Give their
    # subtitle summaries the same file identity a current local probe captures.
    state = admin.app.state.cs
    path, row = media._resolve(state, show)
    generation = transcode.subtitle_generation(path)
    assert generation is not None
    st = path.stat()
    stamp = st.st_size, st.st_mtime
    transcode.keep_subtitle_streams(path, stamp, str(row["mime"]), state.db, HEVC_MKV, generation)
    _info(admin, show)  # its plans in memory, as after any Play
    media._subtitle_tracks.clear()
    cache = _LoopOnly(transcode._probe_cache)
    _LoopOnly.off_loop = []
    monkeypatch.setattr(transcode, "_probe_cache", cache)
    with monkeypatch.context() as hit:
        hit.setattr(transcode, "_load_plan", lambda *_: pytest.fail("a memory hit must not need SQLite"))
        assert admin.get(f"/api/media/{show}/subtitles").status_code == 200
    assert admin.get(f"/api/media/{show}/subtitles/0.vtt").status_code in (404, 422)
    assert _LoopOnly.off_loop == [], f"_probe_cache read from {_LoopOnly.off_loop}"


def test_legacy_subtitle_summary_is_verified_off_the_loop_once(household, monkeypatch) -> None:  # noqa: F811
    admin, _who, ids = household
    show = ids["Mr.Halfway"]
    _info(admin, show)
    calls = []

    def headers(path: Path) -> dict[str, Any]:
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        calls.append(path)
        return HEVC_MKV

    monkeypatch.setattr(transcode, "_run_ffprobe", headers)
    for cold in (False, False, True):
        media._subtitle_tracks.clear()
        if cold:
            transcode._probe_cache.clear()
        assert admin.get(f"/api/media/{show}/subtitles").status_code == 200
        assert len(calls) == 1


def test_subtitle_streams_takes_the_cached_streams_or_reads_sqlite_only(tmp_path: Path) -> None:
    plans = _DB(tmp_path / "plans.db")
    assert transcode.subtitle_streams(PATH, STAMP, MIME, plans) is None
    kept = [{"index": 2, "codec_type": "subtitle", "codec_name": "subrip"}]
    assert transcode.subtitle_streams(PATH, STAMP, MIME, plans, kept) == kept, "the loop's answer, no SQLite"
    transcode._store_plan(plans, transcode._stored_keys(PATH, STAMP, MIME)[1], COPIED_HEVC | {"subtitle_streams": kept})
    assert transcode.subtitle_streams(PATH, STAMP, MIME, plans) == kept


# ----- 3. a failed clear of copy_refused says so

class _FailingPlans:
    """The app's database, with the stored plans' statements starting ``fail`` raising."""

    def __init__(self, db: Any, fail: str) -> None:
        self._db, self._fail = db, fail

    @contextlib.contextmanager
    def connect(self) -> Iterator[Any]:
        def hook(sql: str, params: Any) -> None:
            if sql.startswith(self._fail):
                raise sqlite3.OperationalError("database is locked")

        with self._db.connect() as conn:
            yield _Conn(conn, hook)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)


@pytest.mark.parametrize("fail", ["SELECT plan FROM probe_cache", "INSERT OR REPLACE INTO probe_cache"])
def test_a_clear_that_couldnt_be_saved_is_an_honest_error(household, monkeypatch, caplog, fail) -> None:  # noqa: F811
    admin, who, ids = household
    show = ids["Mr.Halfway"]
    _info(who["sister"], show)
    _report(who["sister"], show)
    assert _info(who["sister"], show).get("apple_reencode") == "refused"
    state = admin.app.state.cs  # type: ignore[attr-defined]
    caplog.set_level(logging.INFO, logger="app.routers.media")
    monkeypatch.setattr(state, "db", _FailingPlans(state.db, fail))
    resp = admin.delete(f"/api/media/{show}/copy-refused")
    monkeypatch.undo()
    assert resp.status_code == 503, "not 204: the stored marks are still there"
    assert resp.headers["retry-after"] == str(media.COPY_AGAIN_RETRY_SECONDS)
    assert resp.json()["detail"] == media.COPY_AGAIN_NOT_STORED
    assert "mark comes back when the server restarts" in resp.json()["detail"]
    assert any(transcode.APPLE_REFUSED_BY in p for p in _stored(admin, show)), "SQLite kept the mark, as it says"
    assert _info(who["sister"], show).get("apple_reencode") is None, "this process's copy is cleared all the same"
    said = [r for r in caplog.records if "couldn't be changed" in r.getMessage()]
    assert said and said[0].levelno == logging.WARNING and said[0].error == "OperationalError: database is locked"  # type: ignore[attr-defined]
    assert not any(r.getMessage() == "copy_refused mark cleared" for r in caplog.records)
    # Pressed again once the database answers: cleared for good.
    assert admin.delete(f"/api/media/{show}/copy-refused").status_code == 204
    assert not any(transcode.APPLE_REFUSED_BY in p for p in _stored(admin, show))


def test_clear_refused_raises_when_the_plans_cant_be_changed(tmp_path: Path) -> None:
    plans = _DB(tmp_path / "plans.db")
    for key in transcode._stored_keys(PATH, STAMP, MIME):
        transcode._store_plan(plans, key, COPIED_HEVC)
    transcode.refuse_copy(PATH, STAMP, MIME, plans, account="sister")

    def broken(sql: str, params: Any) -> None:
        if sql.startswith("INSERT"):
            raise sqlite3.OperationalError("disk I/O error")

    plans.hook = broken
    with pytest.raises(transcode.PlanStoreError) as caught:
        transcode.clear_refused(PATH, STAMP, MIME, plans)
    assert caught.value.stage == "write"
    plans.hook = lambda sql, params: None
    assert transcode.clear_refused(PATH, STAMP, MIME, plans) is True


# ----- 4. a variant stored, or read back, after a mark carries it

def _forget_variant(admin: TestClient, mid: int, hevc: bool) -> None:
    """The ``hevc`` variant's stored plan is gone (pruned past PROBE_STORE_ENTRIES), and the server restarted."""
    state = admin.app.state.cs  # type: ignore[attr-defined]
    path, row = media._resolve(state, mid)
    key = (str(path), int(row["size"]), float(row["mtime"]), str(row["mime"]), hevc)
    with state.db.connect() as conn:
        conn.execute("DELETE FROM probe_cache WHERE cache_key = ?", (transcode._plan_key(key),))
    transcode._probe_cache.clear()


def test_a_variant_stored_after_a_mark_is_stored_marked(household, monkeypatch) -> None:  # noqa: F811
    admin, who, ids = household
    show = ids["Mr.Halfway"]
    _info(who["sister"], show)
    _report(who["sister"], show)
    _forget_variant(admin, show, hevc=True)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _path: HEVC_MKV)  # probed afresh, as after the prune
    info = _info(who["sister"], show)
    assert info.get("apple_reencode") == "refused", "the account's own refusal still converts its iPhone"
    stored = _stored(admin, show)
    assert all(p is not None and "sister" in p.get(transcode.APPLE_REFUSED_BY, {}) for p in stored), stored
    assert _info(who["mallory"], show).get("apple_reencode") is None, "and only that account's"


@pytest.mark.skipif(not transcode.available(), reason="needs ffmpeg/ffprobe: without them the title info says "
                    "'direct' and never reads the plan back (CI's runner has neither)")
def test_a_variant_whose_mark_wasnt_written_is_read_back_marked(household, monkeypatch) -> None:  # noqa: F811
    """The day-6 limit: one variant's write fails, the other's succeeds; after a restart the unwritten one was read
    back from SQLite unmarked."""
    admin, who, ids = household
    show = ids["Mr.Halfway"]
    _info(who["sister"], show)
    state = admin.app.state.cs  # type: ignore[attr-defined]
    real = state.db

    class _SecondWriteFails:
        @contextlib.contextmanager
        def connect(self) -> Iterator[Any]:
            def hook(sql: str, params: Any) -> None:
                if sql.startswith("INSERT OR REPLACE INTO probe_cache") and params[0].endswith("true]"):
                    raise sqlite3.OperationalError("disk I/O error")

            with real.connect() as conn:
                yield _Conn(conn, hook)

        def __getattr__(self, name: str) -> Any:
            return getattr(real, name)

    monkeypatch.setattr(state, "db", _SecondWriteFails())
    _report(who["sister"], show)
    monkeypatch.undo()
    marked = ["sister" in (p or {}).get(transcode.APPLE_REFUSED_BY, {}) for p in _stored(admin, show)]
    assert marked == [True, False], "the hevc=false variant written, the hevc=true one not"
    transcode._probe_cache.clear()  # a restart
    assert _info(who["sister"], show).get("apple_reencode") == "refused"


def test_a_cleared_mark_isnt_carried_to_a_new_variant(household, monkeypatch) -> None:  # noqa: F811
    admin, who, ids = household
    show = ids["Mr.Halfway"]
    _info(who["sister"], show)
    _report(who["sister"], show)
    assert admin.delete(f"/api/media/{show}/copy-refused").status_code == 204
    _forget_variant(admin, show, hevc=True)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _path: HEVC_MKV)
    assert _info(who["sister"], show).get("apple_reencode") is None
    assert not any(transcode.APPLE_REFUSED_BY in (p or {}) for p in _stored(admin, show))


def test_an_expired_mark_on_the_other_variant_isnt_carried() -> None:
    old = time.time() - transcode.APPLE_REFUSED_SECONDS - 60
    sibling = {"copy_video": False, transcode.APPLE_REFUSED: old, transcode.APPLE_REFUSED_BY: {"sister": old}}
    plan = {"copy_video": True, "video": {"codec": "hevc"}}
    assert transcode._with_sibling_marks(plan, sibling) == plan
    now = time.time()
    merged = transcode._with_sibling_marks(plan | {transcode.APPLE_REFUSED_BY: {"sister": now - 10}},
                                           {transcode.APPLE_REFUSED_BY: {"sister": now, "cousin": now}})
    assert set(merged[transcode.APPLE_REFUSED_BY]) == {"sister", "cousin"}
    assert merged[transcode.APPLE_REFUSED_BY]["sister"] == pytest.approx(now)


# ----- 5. no worker thread for the app state; the idle checkpoint copies the WAL without the write lock

def _state_only_app() -> TestClient:
    app = FastAPI()
    app.state.cs = object()

    @app.get("/state")
    async def state_only(state: deps.StateDep) -> dict[str, bool]:
        return {"ok": state is not None}

    return TestClient(app)


def test_a_route_that_needs_only_the_state_never_waits_for_a_worker_thread() -> None:
    """Every worker thread busy (a disk stall: 40 SQLite calls waiting): before, even an async route that reads only
    the app state waited for one, because ``get_state`` ran in the thread pool."""
    client = _state_only_app()
    release = threading.Event()

    async def one_thread() -> None:
        anyio.to_thread.current_default_thread_limiter().total_tokens = 1

    with client:
        client.portal.call(one_thread)  # type: ignore[union-attr]
        client.portal.start_task_soon(anyio.to_thread.run_sync, release.wait)  # type: ignore[union-attr]
        time.sleep(0.2)  # it holds the one thread
        timer = threading.Timer(3.0, release.set)
        timer.start()
        try:
            started = time.monotonic()
            assert client.get("/state").json() == {"ok": True}
            took = time.monotonic() - started
        finally:
            release.set()
            timer.cancel()
    assert took < 1.0, f"waited {took:.1f} s for a worker thread"


@pytest.mark.parametrize("name", ["get_state", "require_csrf", "require_admin", "require_admin_csrf"])
def test_the_pure_dependencies_run_on_the_event_loop(name: str) -> None:
    import inspect

    assert inspect.iscoroutinefunction(getattr(deps, name)), f"{name} takes a worker thread per request"


def _big_wal(file: Path, mb: int) -> dbmod.Database:
    db = dbmod.Database(file)
    db.initialize()
    db.stop_checkpointer()  # checkpoints only when the test says
    with db.connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS filler(x BLOB)")
        conn.execute("BEGIN")
        for _ in range(mb * 4):
            conn.execute("INSERT INTO filler VALUES (randomblob(262144))")
        conn.execute("COMMIT")
    return db


def test_the_idle_truncate_copies_the_wal_back_before_it_takes_the_write_lock(tmp_path: Path, monkeypatch) -> None:
    """The idle checkpoint runs PASSIVE first (it copies the WAL into the database and syncs it without the write
    lock), and TRUNCATE only once nothing is left to copy, so the write lock is held for the truncation alone."""
    db = _big_wal(tmp_path / "wal.sqlite3", 8)
    try:
        monkeypatch.setattr(dbmod, "IDLE_AFTER", 0.0)
        modes: list[str] = []

        class _Seen(sqlite3.Connection):
            def execute(self, sql: str, *args: Any) -> Any:  # type: ignore[override]
                if "wal_checkpoint" in sql:
                    modes.append(sql.split("(")[1].rstrip(")"))
                return super().execute(sql, *args)

        db._checkpoint_conn = sqlite3.connect(db.path, timeout=0, isolation_level=None, check_same_thread=False,
                                              factory=_Seen)
        db.checkpoint()
        assert modes == ["PASSIVE", "TRUNCATE"], modes
        wal = db.path.with_name(db.path.name + "-wal")
        assert wal.stat().st_size == 0
        modes.clear()
        db.checkpoint()  # idle, the WAL already empty: nothing to do, no write lock taken at all
        assert modes == [], modes
    finally:
        db.close()


def test_the_idle_truncate_waits_while_a_writer_left_frames_behind(tmp_path: Path, monkeypatch) -> None:
    """PASSIVE couldn't copy everything (a reader holds an old snapshot): no TRUNCATE this round, so the write lock
    is never held while frames are copied."""
    db = _big_wal(tmp_path / "wal.sqlite3", 2)
    try:
        monkeypatch.setattr(dbmod, "IDLE_AFTER", 0.0)
        reader = sqlite3.connect(db.path, isolation_level=None)
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM filler").fetchone()  # a snapshot before the next write
        writer = sqlite3.connect(db.path, isolation_level=None)
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("INSERT INTO filler VALUES (randomblob(262144))")
        writer.close()
        before = dict(db.checkpoints)
        db.checkpoint()
        assert db.checkpoints["TRUNCATE"] == before["TRUNCATE"], "frames left to copy: no TRUNCATE"
        reader.execute("COMMIT")
        reader.close()
        db.checkpoint()
        assert db.checkpoints["TRUNCATE"] == before["TRUNCATE"] + 1
    finally:
        db.close()
