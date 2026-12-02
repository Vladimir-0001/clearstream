"""Database and disk work stays off the event loop in platform-owned handlers (round-2 audit #9, perf notes)."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import credits
from app.routers import system


def on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def watch_connections(monkeypatch: pytest.MonkeyPatch, db: Any) -> list[bool]:
    """Record, for every pooled connection borrowed, whether it was borrowed on the event loop thread."""
    calls: list[bool] = []
    original = db.connect

    @contextlib.contextmanager
    def connect() -> Iterator[Any]:
        calls.append(on_event_loop())
        with original() as conn:
            yield conn

    monkeypatch.setattr(db, "connect", connect)
    return calls


def test_watchlist_writes_run_off_the_event_loop(authed: TestClient, upstream, monkeypatch: pytest.MonkeyPatch) -> None:
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt0111161.json"] = lambda _r: __import__("httpx").Response(
        200, json={"meta": {"id": "tt0111161", "imdb_id": "tt0111161", "name": "The Shawshank Redemption",
                            "type": "movie", "year": "1994"}})
    state = authed.app.state.cs
    from app import readyahead

    async def forget(*_a: Any) -> None:  # downloads' ReadyAhead.forget is still on the lint allowlist
        return None

    monkeypatch.setattr(readyahead.service(state), "forget", forget)
    calls = watch_connections(monkeypatch, state.db)
    assert authed.put("/api/entertainment/watchlist/movie/tt0111161").status_code == 204
    assert [t["id"] for t in authed.get("/api/entertainment/watchlist").json()] == ["tt0111161"]
    assert authed.delete("/api/entertainment/watchlist/movie/tt0111161").status_code == 204
    assert authed.get("/api/entertainment/watchlist").json() == []
    assert calls and not any(calls), "a watchlist handler borrowed a database connection on the event loop"


def test_credits_cache_lookups_run_off_the_event_loop(tmp_path: Path) -> None:
    calls: list[bool] = []

    class FakeDb:
        @contextlib.contextmanager
        def connect(self) -> Iterator[Any]:
            calls.append(on_event_loop())

            class Conn:
                def execute(self, *_a: Any) -> Any:
                    class Rows:
                        def fetchone(self) -> dict[str, str]:
                            return {"plan": json.dumps({"start": 1234.0})}
                    return Rows()
            yield Conn()

    credits._memory.clear()
    start = asyncio.run(credits.credits_start(FakeDb(), tmp_path / "ep.mkv", 1500.0, (1, 2.0)))
    assert start == 1234.0
    assert calls == [False]
    assert asyncio.run(credits.credits_start(FakeDb(), tmp_path / "ep.mkv", 1500.0, (1, 2.0))) == 1234.0
    assert calls == [False]  # the second answer comes from memory


def test_system_status_measures_disks_at_most_every_30_s(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    measured: list[str] = []
    real = system.usage

    def counting(name: str, path: Path) -> Any:
        measured.append(name)
        return real(name, path)

    monkeypatch.setattr(system, "usage", counting)
    for _ in range(3):
        body = authed.get("/api/system/status").json()
        assert {v["name"] for v in body["storage"]} >= {"downloads", "data", "config"}
    assert measured.count("data") == 1
    state = authed.app.state.cs
    state._volume_usage = (state._volume_usage[0] - system.STORAGE_TTL - 1, state._volume_usage[1])
    authed.get("/api/system/status")
    assert measured.count("data") == 2  # measured again once the figures are 30 s old
