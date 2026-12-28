"""Round 5b: who holds the SQLite write lock, and nobody fails a request over a cache or bookkeeping write.

QA saw two 500s after 10-11 s (recommendations slate save, title metadata cache write) and production 8 skipped
last-seen updates in one burst. On a copy of the production database with a cold page cache, the cache trim held the
write lock for up to 13.7 s. docs/PERFORMANCE.md "Write-lock holders (round 5b)".
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import app.db as dbmod
import app.entertainment as entertainment
from app.config import Settings
from app.db import Database
from app.entertainment import EntertainmentCatalog
from app.security import SEEN_WAIT_MS, AuthService
from tests.last_seen import last_seen_writes_done
try:
    from tests.test_recommend import install_pool, keys
except ImportError:  # public export: private test tooling, see private_only.txt
    install_pool = keys = None

IDENTITY = "tt0111161"


def upstream_meta() -> dict[str, object]:
    return {"meta": {
        "id": IDENTITY, "imdb_id": IDENTITY, "name": "A Show", "type": "series", "year": "2020",
        "description": "A story.", "genres": ["Drama"], "imdbRating": "8.0",
        "links": [{"name": f"Link {i}", "url": "stremio:///x" * 20} for i in range(50)],
        "behaviorHints": {"defaultVideoId": None}, "popularities": {"moviedb": 12.5}, "trailerStreams": [{"x": 1}],
        "videos": [{"season": 1, "episode": n, "number": n, "name": f"Episode {n}", "title": f"Episode {n}",
                    "released": "2020-01-01T00:00:00.000Z", "firstAired": "2020-01-01T00:00:00.000Z",
                    "overview": "What happens.", "description": "What happens.", "id": f"{IDENTITY}:1:{n}",
                    "tvdb_id": 1234, "rating": "8", "thumbnail": "https://episodes.metahub.space/x/1/1/w780.jpg"}
                   for n in range(1, 40)],
    }}


def make_catalog(path: Path) -> tuple[Database, EntertainmentCatalog, list[str]]:
    db = Database(path)
    db.initialize()
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json=upstream_meta())

    return db, EntertainmentCatalog(httpx.AsyncClient(transport=httpx.MockTransport(answer)), db), asked


def hold_lock(path: Path, seconds: float) -> threading.Thread:
    """Another writer holding the write lock for ``seconds`` (a stalled commit, a long trim)."""
    ready = threading.Event()

    def run() -> None:
        conn = sqlite3.connect(path, isolation_level=None)
        conn.execute("BEGIN IMMEDIATE")
        ready.set()
        time.sleep(seconds)
        conn.execute("ROLLBACK")
        conn.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    ready.wait(5)
    return thread


def stored(db: Database, key: str) -> sqlite3.Row | None:
    with db.connect() as conn:
        row: sqlite3.Row | None = conn.execute("SELECT payload FROM entertainment_cache WHERE key=?", (key,)).fetchone()
    return row


def test_a_cache_write_that_cannot_get_the_lock_still_serves_the_title(tmp_path, monkeypatch, caplog) -> None:
    """Was: OperationalError out of detail() (a 500 after 10-11 s in QA's sandbox)."""
    monkeypatch.setattr(dbmod, "BUSY_TIMEOUT_MS", 300)  # the background write gives up while the lock is still held
    monkeypatch.setattr(entertainment, "CACHE_WRITE_WAIT", 0.2, raising=False)
    db, catalog, asked = make_catalog(tmp_path / "db.sqlite3")
    holder = hold_lock(db.path, 1.5)

    async def check() -> None:
        started = time.monotonic()
        title = await catalog.detail("series", IDENTITY)
        assert time.monotonic() - started < 1.0  # answered while the lock was still held
        assert title.title == "A Show" and len(title.episodes) == 39
        await catalog.aclose()  # the background write has failed by now (300 ms busy timeout)

    with caplog.at_level(logging.WARNING, logger="clearstream.entertainment"):
        asyncio.run(check())
    assert stored(db, f"/meta/series/{IDENTITY}.json") is None
    assert any(r.getMessage() == "metadata cache write skipped" for r in caplog.records)
    holder.join()
    assert asked == [f"/meta/series/{IDENTITY}.json"]
    asyncio.run(catalog.http.aclose())


def test_a_slow_cache_write_finishes_in_the_background(tmp_path, monkeypatch) -> None:
    """The request waits CACHE_WRITE_WAIT at most; the row still lands once the lock is free (was: the request waited
    for the lock, up to the 5 s busy timeout)."""
    monkeypatch.setattr(entertainment, "CACHE_WRITE_WAIT", 0.2, raising=False)
    db, catalog, _ = make_catalog(tmp_path / "db.sqlite3")
    holder = hold_lock(db.path, 0.8)

    async def check() -> float:
        started = time.monotonic()
        await catalog.detail("series", IDENTITY)
        elapsed = time.monotonic() - started
        await catalog.aclose()  # waits for the background write
        return elapsed

    assert asyncio.run(check()) < 0.7
    holder.join()
    assert stored(db, f"/meta/series/{IDENTITY}.json") is not None
    asyncio.run(catalog.http.aclose())


def test_cached_titles_drop_what_nothing_reads(tmp_path) -> None:
    """Every byte of a cache row is read, freed and rewritten under the write lock: links, hints and per-episode
    extras (half of production's 25 MB cache) are no longer stored, and the parsed title is unchanged."""
    db, catalog, _ = make_catalog(tmp_path / "db.sqlite3")

    async def check() -> entertainment.Title:
        title = await catalog.detail("series", IDENTITY)
        await catalog.aclose()
        return title

    title = asyncio.run(check())
    row = stored(db, f"/meta/series/{IDENTITY}.json")
    assert row is not None
    meta = json.loads(row["payload"])["meta"]
    assert not {"links", "behaviorHints", "trailerStreams", "popularities"} & set(meta)
    assert set(meta["videos"][0]) == {"season", "episode", "title", "name", "released", "overview"}
    assert len(row["payload"]) < len(json.dumps(upstream_meta())) / 2
    assert title == entertainment.normalize(upstream_meta()["meta"], "series")  # type: ignore[arg-type]
    asyncio.run(catalog.http.aclose())


def test_the_trim_takes_no_write_lock_under_budget_and_short_ones_over_it(tmp_path, monkeypatch) -> None:
    """Regression for the long holder: the old trim was one DELETE, run on every cache write, that read every row of
    the table to sort it by age (13.7 s holding the write lock on a cold copy of production). Now the counts and the
    oldest keys come from indexes, and only rows over budget are deleted, TRIM_BATCH per transaction."""
    monkeypatch.setattr(dbmod, "SLOW_WRITE_MS", 1e-6)  # record every write transaction
    monkeypatch.setattr(entertainment, "CACHE_ROWS_OTHER", 30)
    monkeypatch.setattr(entertainment, "TRIM_BATCH", 4, raising=False)
    db, catalog, _ = make_catalog(tmp_path / "db.sqlite3")
    dbmod.slow_writes.clear()
    for n in range(30):
        catalog._write_cache(f"/catalog/movie/top/skip={n * 50}.json", {"metas": [{"name": "x" * 2000}]})
    writes = list(dbmod.slow_writes)
    assert len(writes) == 30 and all(w["sql"] == "BEGIN IMMEDIATE" for w in writes)  # the upserts only: no DELETE
    assert all(w["caller"].startswith("entertainment.py:_write_cache") for w in writes)

    dbmod.slow_writes.clear()
    with db.connect() as conn:  # ten more rows than the budget, as if written by an older version
        conn.executemany("INSERT INTO entertainment_cache(key,payload,fetched_at) VALUES(?,'{}',?)",
                         [(f"/catalog/series/top/skip={n}.json", n) for n in range(10)])
    dbmod.slow_writes.clear()
    catalog._trim()
    deletes = [w for w in dbmod.slow_writes if w["caller"].startswith("entertainment.py:_trim")]
    assert len(deletes) == 3  # 10 rows over budget, 4 per transaction
    with db.connect() as conn:
        keys_left = {r[0] for r in conn.execute("SELECT key FROM entertainment_cache")}
        plan = conn.execute("EXPLAIN QUERY PLAN SELECT key, fetched_at FROM entertainment_cache "
                            "WHERE (key >= '/meta/' AND key < '/meta0') = 0 ORDER BY fetched_at LIMIT 3").fetchall()
    assert len(keys_left) == 30 and not any(k.startswith("/catalog/series/") for k in keys_left)  # the oldest went
    assert "COVERING INDEX entertainment_cache_age_key" in str([tuple(r) for r in plan])
    asyncio.run(catalog.http.aclose())


def test_the_debug_log_names_long_write_transactions(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.setattr(dbmod, "SLOW_WRITE_MS", 150)
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    dbmod.slow_writes.clear()
    with caplog.at_level(logging.WARNING, logger="clearstream.db"), db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO settings(key,value) VALUES('a','1')")
        time.sleep(0.25)  # work inside the transaction: the lock is held meanwhile
        conn.execute("COMMIT")
        conn.execute("INSERT INTO settings(key,value) VALUES('b','1')")  # short: not logged
        conn.execute("BEGIN")  # deferred: held from the first write
        conn.execute("UPDATE settings SET value='2' WHERE key='a'")
        time.sleep(0.2)
    # the deferred transaction above was never committed: rolled back when handed back, and still reported
    assert [(w["sql"], w["ms"] >= 150) for w in dbmod.slow_writes] == [
        ("BEGIN IMMEDIATE", True), ("UPDATE settings SET value='2' WHERE key='a'", True)]
    assert sum(r.getMessage() == "slow write transaction" for r in caplog.records) == 2
    monkeypatch.setattr(dbmod, "SLOW_WRITE_MS", 0.0)
    dbmod.slow_writes.clear()
    with db.connect() as conn:  # off: nothing recorded
        conn.execute("BEGIN IMMEDIATE")
        time.sleep(0.05)
        conn.execute("COMMIT")
    assert not dbmod.slow_writes


def test_recommendations_are_served_when_the_slate_save_is_locked(monkeypatch, authed: TestClient, caplog) -> None:
    """Was: 500 after the save's 5 s busy timeout (recommend.py save, BEGIN IMMEDIATE)."""
    from app import recommend

    install_pool(monkeypatch, authed)
    monkeypatch.setattr(recommend, "SAVE_WAIT_MS", 200, raising=False)
    state = authed.app.state.cs  # type: ignore[attr-defined]
    blocker = sqlite3.connect(state.db.path, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        with caplog.at_level(logging.WARNING, logger="app.recommend"):
            started = time.monotonic()
            response = authed.get("/api/entertainment/recommendations")
            elapsed = time.monotonic() - started
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert response.status_code == 200 and len(keys(response.json())) == 21
    assert elapsed < 3
    assert any(r.getMessage() == "recommendations not saved" for r in caplog.records)
    with state.db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM recommendation_slates").fetchone()[0] == 0
    assert authed.get("/api/entertainment/recommendations").status_code == 200  # lock free: saved now
    with state.db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM recommendation_slates").fetchone()[0] == 1


def test_a_burst_of_requests_makes_one_last_seen_attempt(settings: Settings, caplog) -> None:
    """Opening a title sends ~8 requests at once. Each tried the last-seen write; with the lock held, all 8 waited
    250 ms and logged "skipped last-seen update" (production 2026-11-21 13:07:15). Now one request tries."""
    db = Database(settings.db_path)
    db.initialize(settings.admin_username)
    auth = AuthService(settings, db)
    token, _ = auth.create_session(settings.admin_username)
    with db.connect() as conn:  # make the last-seen write due
        conn.execute("UPDATE account_activity SET last_seen_at = 0")
        conn.execute("UPDATE sessions SET last_seen_at = 0")
    # Bugfinder #178: judged by order, not by arrival within 250 ms. A request that came after the first write had
    # given up claimed again and logged a second skip (CI run 6123, a loaded xdist worker). The first write now starts
    # only once all 8 requests have claimed, and one request is made late on purpose, so the burst is one claim.
    claims, all_claimed = [0], threading.Event()
    claim_seen, write_seen = auth._claim_seen, auth._write_seen

    def counted_claim(*args):
        try:
            return claim_seen(*args)
        finally:
            claims[0] += 1  # under the GIL; only the 8 burst threads call it before all_claimed is set
            if claims[0] >= 8:
                all_claimed.set()

    def write_after_all_claimed(*args):
        all_claimed.wait(30)  # bounded: a request that never claims fails the count below, it doesn't hang
        return write_seen(*args)

    auth._claim_seen, auth._write_seen = counted_claim, write_after_all_claimed
    blocker = sqlite3.connect(settings.db_path, isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    barrier = threading.Barrier(8)
    times: list[float] = []

    def request(late: bool) -> None:
        barrier.wait()
        if late:
            time.sleep(SEEN_WAIT_MS / 1000 + 0.05)  # arrives after a write that did not wait would have given up
        started = time.monotonic()
        assert auth.get_session(token) is not None
        times.append(time.monotonic() - started)

    try:
        with caplog.at_level(logging.WARNING, logger="app.security"):
            threads = [threading.Thread(target=request, args=(i == 7,)) for i in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            assert last_seen_writes_done()  # the one write gives up while the lock is still held (counted below)
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
        auth._claim_seen, auth._write_seen = claim_seen, write_seen
    assert len(times) == 8 and all_claimed.is_set()
    assert sum(r.getMessage() == "skipped last-seen update" for r in caplog.records) == 1
    assert sorted(times)[6] < 0.2  # only the one that tried waited for the lock
    assert auth.get_session(token) is not None  # lock free: the failed claim was dropped, so this one writes
    assert last_seen_writes_done()  # its write, not the request's SEEN_ANSWER_WAIT (Bugfinder #178)
    with db.connect() as conn:
        assert conn.execute("SELECT last_seen_at FROM account_activity").fetchone()[0] > 0
        assert conn.execute("SELECT last_seen_at FROM sessions").fetchone()[0] > 0


@pytest.mark.parametrize("busy", [True, False])
def test_last_seen_writes_both_rows_or_neither(settings: Settings, busy: bool) -> None:
    db = Database(settings.db_path)
    db.initialize(settings.admin_username)
    auth = AuthService(settings, db)
    token, _ = auth.create_session(settings.admin_username)
    with db.connect() as conn:
        conn.execute("UPDATE account_activity SET last_seen_at = 0")
        conn.execute("UPDATE sessions SET last_seen_at = 0")
    blocker = sqlite3.connect(settings.db_path, isolation_level=None)
    if busy:
        blocker.execute("BEGIN IMMEDIATE")
    try:
        assert auth.get_session(token) is not None
        assert last_seen_writes_done()  # landed or gave up before the lock is let go (Bugfinder #178)
    finally:
        if busy:
            blocker.execute("ROLLBACK")
        blocker.close()
    with db.connect() as conn:
        seen = (conn.execute("SELECT last_seen_at FROM account_activity").fetchone()[0],
                conn.execute("SELECT last_seen_at FROM sessions").fetchone()[0])
    assert (seen == (0, 0)) if busy else (seen[0] > 0 and seen[1] > 0)
