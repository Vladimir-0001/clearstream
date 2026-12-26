"""#124 (docs/PLAYBACK-LATENCY.md "Plan store off the Play path"): a real first Play on 2026-12-25 (iPhone, Get & play)
waited 5.9 s in playback-info's "probe" step, 5.85 s of it one write of the new plan's row (the DELETE that trims
probe_cache) in a disk stall. Play now waits PLAN_STORE_WAIT_S at most for that write: past it, it answers with the
plan and the other variant's refuse_copy marks (read without writing), and the store finishes on its own thread under
the plans lock, so a clear made meanwhile still wins. Each test holds the trim for 5 s, as the stalled disk did.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app import transcode
from tests.test_d6_review_server import _DB
from tests.test_d39_picture import MIME, _raw

pytestmark = pytest.mark.usefixtures("fresh_playback")

HOLD_S = 5.0  # the stalled write on 2026-12-25 took 5.85 s
ANSWER_S = 2.0  # well under the hold: Play didn't wait for it
VIEWER = {"hevc": True, "apple": True, "account": "viewer"}  # an iPhone whose engines refused this file's copy


class _Held:
    def __init__(self, db: _DB) -> None:
        self.db, self.entered, self.release = db, threading.Event(), threading.Event()
        db.hook = self._hook

    def _hook(self, sql: str, params: Any) -> None:
        if sql.lstrip().startswith("DELETE FROM probe_cache"):  # _put_plan's trim, the evidence's slow statement
            self.entered.set()
            self.release.wait(HOLD_S)


def _drain() -> None:
    """Wait for the stores Play didn't wait for (the plan-store thread runs one at a time)."""
    pool = getattr(transcode, "_plan_store_pool", None)
    if pool is not None:
        pool.submit(lambda: None).result(timeout=HOLD_S * 3)


@pytest.fixture
def held(tmp_path: Path) -> Iterator[_Held]:
    held = _Held(_DB(tmp_path / "plans.db"))
    yield held
    held.release.set()
    _drain()


@pytest.fixture
def film(tmp_path: Path) -> tuple[Path, tuple[int, float]]:
    path = tmp_path / "film.mkv"
    path.write_bytes(b"x" * 4096)
    st = path.stat()
    return path, (st.st_size, st.st_mtime)


def _mark_sibling(db: _DB, key: tuple[Any, ...]) -> None:
    """The other hevc variant is stored with one account's refuse_copy mark (it must reach this answer)."""
    sibling = transcode._sibling_key(key)
    stored = transcode.plan(_raw(codec="hevc"), MIME, hevc=sibling[-1])
    transcode._store_plan(db, sibling, stored | {transcode.APPLE_REFUSED_BY: {"viewer": time.time()}})


def _marks(plan: dict[str, Any] | None) -> dict[str, Any]:
    return dict((plan or {}).get(transcode.APPLE_REFUSED_BY) or {})


def _refused(info: dict[str, Any]) -> bool:
    """That account's iPhone gets a re-encode, not the copy its engines refused (the mark took effect)."""
    return info.get("apple_reencode") is not None and info["copy_video"] is False


async def _timed(coro: Any) -> tuple[dict[str, Any], float]:
    started = time.monotonic()
    result = await coro
    return result, time.monotonic() - started


@pytest.mark.anyio
async def test_a_finished_files_first_play_doesnt_wait_for_a_stalled_plan_write(
        anyio_backend, held, film, monkeypatch) -> None:
    path, stamp = film
    key = (str(path), int(stamp[0]), float(stamp[1]), MIME, True)
    _mark_sibling(held.db, key)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _raw(codec="hevc"))
    info, took = await _timed(transcode.probe(path, MIME, stamp=stamp, db=held.db, **VIEWER))
    assert held.entered.is_set(), "the write did stall"
    assert took < ANSWER_S, f"Play waited {took:.1f} s for the plan's row (before: the whole {HOLD_S:.0f} s hold)"
    assert _refused(info), "the refuse_copy mark is in the answer all the same"
    held.release.set()
    await asyncio.to_thread(_drain)
    assert "viewer" in _marks(transcode._load_plan(held.db, key)), "stored, with the mark, under the lock"


@pytest.mark.anyio
async def test_a_downloading_files_first_play_doesnt_wait_for_a_stalled_plan_write(
        anyio_backend, held, film, monkeypatch) -> None:
    """The real case: Get & play's warm-up had ffprobe's answer already; only the store was slow."""
    path, _stamp = film

    async def warmed(_source: str, _key: str) -> dict[str, Any]:
        return _raw(codec="hevc")

    monkeypatch.setattr(transcode, "probe_partial", warmed)
    key = ("dl-81285", 0, 0.0, MIME, True)
    _mark_sibling(held.db, key)
    info, took = await _timed(transcode.probe(path, MIME, source="http://gate/x", key="dl-81285",
                                                    db=held.db, **VIEWER))
    assert held.entered.is_set(), "the write did stall"
    assert took < ANSWER_S, f"Play waited {took:.1f} s for the plan's row (before: the whole {HOLD_S:.0f} s hold)"
    assert _refused(info), "the refuse_copy mark is in the answer all the same"
    held.release.set()
    await asyncio.to_thread(_drain)
    assert "viewer" in _marks(transcode._load_plan(held.db, key)), "stored, with the mark, under the lock"


@pytest.mark.anyio
async def test_a_clear_during_the_stalled_store_isnt_undone(anyio_backend, held, film, monkeypatch) -> None:
    """The store keeps the plans lock from its sibling read to its write: a clear made meanwhile waits for it and
    then clears both rows; the store can't write back the mark it read before the clear."""
    path, stamp = film
    key = (str(path), int(stamp[0]), float(stamp[1]), MIME, True)
    _mark_sibling(held.db, key)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _raw(codec="hevc"))
    info, took = await _timed(transcode.probe(path, MIME, stamp=stamp, db=held.db, **VIEWER))
    assert took < ANSWER_S and _refused(info)
    clearing = asyncio.ensure_future(asyncio.to_thread(transcode.clear_refused, path, stamp, MIME, held.db))
    await asyncio.sleep(1.0)
    assert not clearing.done(), "the clear waits for the store's lock"
    held.release.set()
    assert await asyncio.wait_for(clearing, HOLD_S * 3)
    await asyncio.to_thread(_drain)
    for k in (key, transcode._sibling_key(key)):
        assert not _marks(transcode._load_plan(held.db, k)), "cleared, and not written back"


@pytest.mark.anyio
async def test_a_quick_store_is_still_waited_for(anyio_backend, tmp_path, film, monkeypatch) -> None:
    """No stall: Play's answer is the stored plan, as before (the row is there when probe returns)."""
    db = _DB(tmp_path / "quick.db")
    path, stamp = film
    key = (str(path), int(stamp[0]), float(stamp[1]), MIME, True)
    monkeypatch.setattr(transcode, "_run_ffprobe", lambda _p: _raw(codec="hevc"))
    info = await transcode.probe(path, MIME, stamp=stamp, db=db, **VIEWER)
    assert info["copy_video"] is True, "no mark: the copy (so the tests above see the mark's effect, not the file's)"
    assert transcode._load_plan(db, key) is not None and transcode._load_plan(db, transcode._sibling_key(key))


def test_the_wait_is_short() -> None:
    assert 0 < transcode.PLAN_STORE_WAIT_S <= 0.5
