"""Caching, contention, and cancellation regressions for the transfer audit."""
from __future__ import annotations

import asyncio
import re
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from app.assets import Assets
from app.main import STATIC_DIR
from app.partial import Gate, PartialFile
from app.qbit import BREAKER_SECONDS, VERSION_FRESH_SECONDS, QbitClient, QbitUnavailable
from app.routers.library import resolve_title


def test_shell_versions_all_dependencies_and_only_current_urls_are_immutable(client: TestClient) -> None:
    shell = client.get("/")
    assert shell.headers["cache-control"] == "no-cache"
    assert 'src="/static/vendor/hls' not in shell.text
    urls = re.findall(r'(?:href|src)="(/static/[^\"]+)"', shell.text)
    assert urls
    for url in urls:
        assert re.search(r"\?v=[a-f0-9]{20}$", url)
        response = client.get(url)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
        for bare in (url.split("?")[0], url.split("?")[0] + "?v=old"):
            assert client.get(bare).headers["cache-control"] == "no-cache"
        assert client.get(url, headers={"If-None-Match": response.headers["etag"]}).status_code == 304
    assert client.get("/static/missing.js?v=abc").status_code == 404
    assets = Assets(STATIC_DIR)
    css = client.get(assets.url("base.css")).text
    assert assets.url("fonts/InterLatin.woff2") in css
    assert assets.url("fonts/InterVariable.woff2") in css
    assert assets.url("vendor/hls.light.min.js") in client.get(assets.url("app.js")).text
    assert client.get("/api/auth/session").headers["cache-control"] == "no-store"


def test_asset_changes_invalidate_dependents(tmp_path: Path) -> None:
    directory = tmp_path / "static"
    shutil.copytree(STATIC_DIR, directory)
    before = Assets(directory)
    for name in before.versions:
        path = directory / name
        original = path.read_bytes()
        # Day 23: a space is stripped from JS and CSS before it is served, so their change is a token.
        path.write_bytes(original + (b"\n;" if name.endswith((".js", ".css")) else b" "))
        after = Assets(directory)
        assert after.url(name) != before.url(name)
        if name.startswith("fonts/"):
            assert after.url("base.css") != before.url("base.css")
        if name.startswith("vendor/"):
            assert after.url("app.js") != before.url("app.js")
        path.write_bytes(original)


def test_qbit_reads_coalesce_expire_invalidate_and_do_not_cache_errors(monkeypatch) -> None:
    async def scenario() -> None:
        calls = 0
        clock = [100.0]
        monkeypatch.setattr("app.qbit.time.monotonic", lambda: clock[0])
        # Use the same clock as the event loop without real sleeps.
        fail = False

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            if request.url.path.endswith("login"):
                return httpx.Response(200, text="Ok.")
            if request.method == "POST":
                return httpx.Response(200)
            calls += 1
            if fail:
                raise httpx.ConnectError("offline")
            return httpx.Response(200, json=[{"hash": "a" * 40, "generation": calls}])

        qbit = QbitClient("http://qbit", "user", "password", transport=httpx.MockTransport(handler))
        try:
            results = await asyncio.gather(*(qbit.torrents() for _ in range(20)))
            assert calls == 1 and results[0] == results[-1]
            results[0][0]["generation"] = -1
            assert (await qbit.torrents())[0]["generation"] == 1
            clock[0] += 2
            await qbit.torrents()
            assert calls == 2
            await qbit.pause(["a" * 40])
            await qbit.torrents()
            assert calls == 3
            clock[0] += 2
            fail = True
            for _ in range(2):
                with pytest.raises(QbitUnavailable):
                    await qbit.torrents()
            assert calls == 4  # the failed connection opened the breaker: the second call never left
            clock[0] += BREAKER_SECONDS + 1
            fail = False
            await qbit.torrents()
            assert calls == 5  # the failure was not cached
        finally:
            await qbit.aclose()

    asyncio.run(scenario())


def test_qbit_down_fails_fast_and_version_is_remembered(monkeypatch) -> None:
    """With qBittorrent down every status call waited out the connect timeout and logged in again, and each
    status refresh asked for the version (audit 2026-11-17)."""
    async def scenario() -> None:
        clock = [100.0]
        monkeypatch.setattr("app.qbit.time.monotonic", lambda: clock[0])
        seen: list[str] = []
        down = False

        async def handler(request: httpx.Request) -> httpx.Response:
            if down:
                raise httpx.ConnectError("refused")
            seen.append(request.url.path)
            if request.url.path.endswith("login"):
                return httpx.Response(200, text="Ok.")
            if request.url.path.endswith("version"):
                return httpx.Response(200, text="v5.1.0")
            return httpx.Response(200, json=[])

        qbit = QbitClient("http://qbit", "user", "password", transport=httpx.MockTransport(handler))
        try:
            assert [await qbit.version() for _ in range(5)] == ["v5.1.0"] * 5
            assert seen.count("/api/v2/app/version") == 1
            clock[0] += VERSION_FRESH_SECONDS - 1
            await qbit.torrents()  # qBittorrent keeps answering: the version stays known
            clock[0] += VERSION_FRESH_SECONDS - 1
            assert await qbit.version() == "v5.1.0" and seen.count("/api/v2/app/version") == 1
            clock[0] += VERSION_FRESH_SECONDS  # nothing heard for a minute: ask again (a liveness check)
            await qbit.version()
            assert seen.count("/api/v2/app/version") == 2

            down = True
            clock[0] += 2
            with pytest.raises(QbitUnavailable):
                await qbit.torrents()
            down = False  # back up, but the breaker holds for a while
            seen.clear()
            for call in (qbit.version, qbit.torrents, qbit.transfer_info):
                with pytest.raises(QbitUnavailable, match="not responding"):
                    await call()
            with pytest.raises(QbitUnavailable):
                await qbit.add_magnet("magnet:?xt=urn:btih:" + "a" * 40, save_path="/downloads", category="x")
            assert seen == []
            clock[0] += BREAKER_SECONDS
            assert await qbit.version() == "v5.1.0"  # asked again: the version is not trusted across an outage
            assert seen == ["/api/v2/app/version"]
        finally:
            await qbit.aclose()

    asyncio.run(scenario())


def test_slow_answers_do_not_open_the_breaker(monkeypatch) -> None:
    async def scenario() -> None:
        attempts = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            if request.url.path.endswith("login"):
                return httpx.Response(200, text="Ok.")
            attempts += 1
            raise httpx.ReadTimeout("slow")

        qbit = QbitClient("http://qbit", "user", "password", transport=httpx.MockTransport(handler))
        try:
            for _ in range(2):
                with pytest.raises(QbitUnavailable, match="timed out"):
                    await qbit.torrents()
            assert attempts == 2
        finally:
            await qbit.aclose()

    asyncio.run(scenario())


def test_pre_mutation_reads_cannot_repopulate_the_cache() -> None:
    async def scenario() -> None:
        started, release = asyncio.Event(), asyncio.Event()
        reads = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal reads
            if request.url.path.endswith("login"):
                return httpx.Response(200, text="Ok.")
            if request.method == "POST":
                return httpx.Response(200)
            reads += 1
            number = reads
            if number == 1:
                started.set()
                await release.wait()
            return httpx.Response(200, json=[{"number": number}])

        qbit = QbitClient("http://qbit", "u", "p", transport=httpx.MockTransport(handler))
        try:
            first = asyncio.create_task(qbit.torrents())
            await started.wait()
            await qbit.pause(["a" * 40])
            assert (await qbit.torrents())[0]["number"] == 2
            release.set()
            await first
            assert (await qbit.torrents())[0]["number"] == 2
        finally:
            await qbit.aclose()

    asyncio.run(scenario())


def test_library_resolution_runs_database_operations_off_event_loop() -> None:
    async def scenario() -> None:
        loop_thread = threading.get_ident()

        class DB:
            def get_setting(self, _key):
                assert threading.get_ident() != loop_thread

            def set_setting(self, _key, _value):
                assert threading.get_ident() != loop_thread

        class Catalog:
            async def browse(self, *_args):
                return {"items": []}

        assert await resolve_title(SimpleNamespace(db=DB(), entertainment=Catalog()), "movie", "Missing", "", []) is None

    asyncio.run(scenario())


def test_partial_gate_releases_disconnected_and_shutdown_readers(tmp_path: Path) -> None:
    path = tmp_path / "film.mkv"
    path.write_bytes(b"\0" * 100)

    async def scenario() -> None:
        class Missing:
            async def get(self, *_args):
                return [0]

        gate = Gate(Missing())
        url = urlsplit(await gate.url(PartialFile("a" * 40, 0, path, 100, 0, 1024)))

        async def connect():
            reader, writer = await asyncio.open_connection(url.hostname, url.port)
            writer.write(f"GET {url.path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
            await writer.drain()
            await reader.readuntil(b"\r\n\r\n")
            return writer

        first = await connect()
        assert gate._handlers
        first.close()
        await first.wait_closed()
        for _ in range(100):
            if not gate._handlers:
                break
            await asyncio.sleep(0.01)
        assert not gate._handlers
        second = await connect()
        await asyncio.wait_for(gate.close(), 3)
        assert not gate._handlers
        second.close()
        await second.wait_closed()

    asyncio.run(scenario())


def test_long_jobs_run_on_their_own_threads(authed: TestClient, tmp_path: Path, monkeypatch) -> None:
    """Credits detection (up to 600 s), health checks and warm reads held the request threads (audit 2026-11-17)."""
    from app import credits, health, warmup

    threads: dict[str, str] = {}

    def record(name: str, value=None):
        threads[name] = threading.current_thread().name
        return value

    monkeypatch.setattr(credits, "detect_ending", lambda *_args, **_kw: (record("credits"), False))
    monkeypatch.setattr(warmup, "_read_ends", lambda _path: record("warm"))
    monkeypatch.setattr(health, "check", lambda *_args: record("health", health._result([])))
    state = authed.app.state.cs
    state.indexer.scan()
    with state.db.connect() as conn:
        media_id = conn.execute("SELECT id FROM media WHERE kind='video'").fetchone()["id"]
    credits._memory.clear()
    warmup._warmed.clear()
    authed.portal.call(credits.credits_start, state.db, tmp_path / "episode.mkv", 1800.0, (1, 1.0))
    authed.portal.call(warmup.warm_file, tmp_path / "episode.mkv")
    authed.portal.call(health.service(state).check_media, media_id)
    assert set(threads) == {"credits", "warm", "health"}
    assert all(name.startswith("clearstream-job") for name in threads.values()), threads
