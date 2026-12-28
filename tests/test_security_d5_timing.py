"""Day 5, security team: pentest PT-14 (docs/SECURITY.md "Day 5: PT-14").

PT-13's 404 for another account's download in progress was byte-identical to the 404 for an id that names nothing,
but not time-identical: the missing id stopped after the row lookup, the hidden one went on to qBittorrent, the
hand-out, the finished-files check and a second query (about 0.7 ms more over localhost, median of 120 probes), so a
member could count hidden ids by timing. Now both take the same steps in the same order: a missing id is checked as
a file in the first download still coming.

Timing a request is noise on a loaded host, so the test compares what the check *does*: every database statement it
runs (with the bound values taken out), every qBittorrent read, and the hand-out and finished-files lookups, in order.
The sandbox measurement of the medians is in SECURITY.md.

Only the checked request's own steps count: under load another task's statements ran on the traced connections
during the check (a "missing" trace that began with someone's BEGIN IMMEDIATE, red twice on 2026-12-27). The
request marks its own context, which asyncio.to_thread and the tasks it starts inherit, and a writer from another
thread runs inside every check to prove nobody else's work is counted.
"""

from __future__ import annotations

import asyncio
import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app import watch
from app.routers import media
from tests.helpers import on_app_loop
from tests.test_security_d4_media import MISSING, theirs  # noqa: F401 - fixture
from tests.test_watch_member_view import RELEASE, THEIRS, family  # noqa: F401 - fixture

# Set inside the checked request only: its database thread and the tasks it starts inherit it, other work does not.
_THE_REQUEST: ContextVar[bool] = ContextVar("d5_the_request", default=False)


def _shape(sql: str) -> str:
    """A statement with its bound values taken out: the same work on another id reads the same."""
    return re.sub(r"\b\d+(\.\d+)?\b", "N", re.sub(r"'[^']*'", "S", " ".join(sql.split())))


@pytest.fixture
def steps(authed, monkeypatch) -> list[str]:
    """What ``media_access`` does, in order, while a test runs it."""
    state, seen = authed.app.state.cs, []
    connect = state.db.connect

    @contextmanager
    def traced() -> Any:
        with connect() as conn:
            if not _THE_REQUEST.get():  # someone else's borrow: not part of the check
                yield conn
                return
            conn.set_trace_callback(lambda sql: seen.append(f"sql {_shape(sql)}"))
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    monkeypatch.setattr(state.db, "connect", traced)
    torrents, handed, finished = state.qbit.torrents, media._handed, watch.finished_files

    async def read(*a: Any, **kw: Any) -> Any:
        if _THE_REQUEST.get():
            seen.append("qbit torrents")
        return await torrents(*a, **kw)

    def hand(*a: Any) -> bool:
        if _THE_REQUEST.get():
            seen.append("handed")
        return handed(*a)

    async def done(*a: Any) -> set[str]:
        if _THE_REQUEST.get():
            seen.append("finished files")
        return await finished(*a)

    async def files(info_hash: str) -> list[dict[str, Any]]:  # as qBittorrent answers (the conftest fake has none)
        if _THE_REQUEST.get():
            seen.append(f"qbit files {info_hash}")
        return [{"name": f"{RELEASE}/{RELEASE}.mkv", "progress": 0.4}]

    monkeypatch.setattr(state.qbit, "torrents", read)
    monkeypatch.setattr(state.qbit, "files", files)
    monkeypatch.setattr(media, "_handed", hand)
    monkeypatch.setattr(watch, "finished_files", done)
    return seen


def _check(client, media_id: int, username: str = "rowan") -> int:
    """Run the per-id check as the routes do (on the app's loop); the status it answers, 200 when it lets through."""
    async def scenario(_: Any) -> int:
        _THE_REQUEST.set(True)
        try:
            await media.media_access(media_id, client.app.state.cs, SimpleNamespace(username=username))
        except HTTPException as refused:
            return refused.status_code
        finally:
            # CI 6324: the warm-up's check of the hidden download (progress 0.4) queued a drop of its finished mark;
            # under load that background DELETE landed inside the next measured run's steps. Each check waits for
            # the writer it started, so its SQL is counted in its own run.
            state = client.app.state.cs
            while (writer := getattr(state, "_finished_writer", None)) is not None and not writer.done():
                await writer
        return 200
    return on_app_loop(client, scenario)


def _settle(client) -> None:
    """Wait out the background finished-marks writer (``media._kick_writer``: a thread that re-queues itself while
    drops are pending). The warm-up's "still downloading" answer queues one, and on a loaded host (#1108 preflight,
    load 23) it ran during the next check, so its ``DELETE FROM media_finished`` was traced as that check's step."""
    state = client.app.state.cs

    async def scenario(_: Any) -> None:
        while (writer := getattr(state, "_finished_writer", None)) is not None and not writer.done():
            await writer
            await asyncio.sleep(0)  # its done callback may start the next one

    on_app_loop(client, scenario)
    writer = getattr(state, "_finished_writer", None)
    assert writer is None or writer.done(), "the finished-marks writer is still running"


def _another_writer(state: Any, wrote: list[int]) -> None:
    """Someone else's write, from another thread, through the same (traced) connect the check uses."""
    with state.db.connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS d5_someone_else (n INTEGER)")
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO d5_someone_else VALUES (?)", (len(wrote),))
        conn.execute("COMMIT")
    wrote.append(1)


def test_a_missing_id_takes_the_same_steps_as_someone_elses_download_in_progress(authed, family, theirs,  # noqa: F811
                                                                                  steps, monkeypatch) -> None:
    _check(authed, MISSING)  # warm: the qBittorrent read cache and the connection pool, as in the pentest
    _check(authed, theirs)
    state = authed.app.state.cs
    # Under load other work writes while the check runs: here, in the middle of every check, every time.
    wrote: list[int] = []
    torrents = state.qbit.torrents

    async def busy(*a: Any, **kw: Any) -> Any:
        other = threading.Thread(target=_another_writer, args=(state, wrote))
        other.start()
        other.join()
        return await torrents(*a, **kw)

    monkeypatch.setattr(state.qbit, "torrents", busy)
    runs = {}
    for name, media_id in (("missing", MISSING), ("hidden", theirs), ("missing again", MISSING)):
        _settle(authed)  # the background writer's statements belong to no check
        steps.clear()
        state._finished_cache.clear()  # the download's file list, kept while its progress reads the same: ask anew
        assert _check(authed, media_id) == 404
        runs[name] = list(steps)
    assert len(wrote) == 3, "the other writer ran inside each check"
    assert runs["hidden"] == runs["missing"] == runs["missing again"], runs
    # It is the whole of the hidden download's path, not two short ones.
    assert runs["missing"].count("qbit torrents") == 1 and "handed" in runs["missing"]
    assert "finished files" in runs["missing"] and f"qbit files {THEIRS}" in runs["missing"]
    assert [s for s in runs["missing"] if s.startswith("sql")] == [
        "sql SELECT * FROM media WHERE id = N",
        "sql SELECT N FROM submissions WHERE username = S AND lower(info_hash) IN (S) UNION ALL SELECT N FROM "
        "user_playback WHERE username = S AND media_id = N AND duration > N AND provisional = N LIMIT N"]  # PT-57


def test_the_missing_ids_membership_query_reads_what_the_hidden_ones_does(authed, family, theirs,  # noqa: F811
                                                                           fake_qbit) -> None:
    """The same statement on the same rows: the download the missing id was checked against, and with nothing
    downloading (nothing hidden to tell apart) a hash nothing has, not an empty IN () answered without reading."""
    state, sent = authed.app.state.cs, []
    member_of = media._member_of

    def spy(st: Any, username: str, media_id: int, hashes: list[str]) -> bool:
        sent.append(hashes)
        return member_of(st, username, media_id, hashes)

    media._member_of = spy
    try:
        assert _check(authed, theirs) == 404 and _check(authed, MISSING) == 404
    finally:
        media._member_of = member_of
    assert sent == [[THEIRS], [THEIRS]]
    del fake_qbit.torrents[THEIRS]
    state.qbit._read_cache.clear()
    media._member_of = spy
    try:
        assert _check(authed, MISSING) == 404
    finally:
        media._member_of = member_of
    assert sent[-1] == [media.NO_HASH]
    with state.db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM submissions WHERE lower(info_hash) = ?", (media.NO_HASH,)).fetchone()


def test_pt13_answers_are_unchanged(authed, family, theirs, fake_qbit) -> None:  # noqa: F811
    """What the check lets through: the administrator, a hand-out, a resume point, a finished file; and a missing id
    is still 404 for everyone (the administrator's comes from the route, as before)."""
    state = authed.app.state.cs
    assert _check(authed, theirs) == 404 and _check(authed, MISSING) == 404
    assert _check(authed, theirs, username="admin") == 200 and _check(authed, MISSING, username="admin") == 200
    assert authed.get(f"/api/media/{MISSING}").status_code == 404  # the administrator's 404: the route's own
    media.hand_media(state, "rowan", [theirs])
    assert _check(authed, theirs) == 200 and _check(authed, MISSING) == 404
    media.hand_media(state, "rowan", [MISSING])  # a handed id whose file has since gone: still no file
    assert _check(authed, MISSING) == 404
    state._handed_media.clear()
    assert _check(authed, theirs) == 404
    fake_qbit.torrents[THEIRS].update(progress=1.0, state="uploading")
    state.qbit._read_cache.clear()
    assert _check(authed, theirs) == 200 and _check(authed, MISSING) == 404


def test_without_qbittorrent_a_missing_id_is_still_404(authed, family, theirs, fake_qbit) -> None:  # noqa: F811
    import httpx

    fake_qbit.fail_with = httpx.ConnectError("connection refused")
    authed.app.state.cs.qbit._read_cache.clear()
    assert _check(authed, theirs) == 200  # the documented PT-13 limit: nothing is known to be downloading
    assert _check(authed, MISSING) == 404
