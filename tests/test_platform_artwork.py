"""Artwork misses never hold a request or the event loop (round-2 audit #2, docs/ARTWORK.md)."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest

from app import artwork, jobs
from app.config import Settings

HAVE_FFMPEG = shutil.which("ffmpeg") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg is not installed")
BACKDROP = "https://images.metahub.space/background/medium/tt1375666/img"


@pytest.fixture(scope="module")
def jpeg(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg is not installed")
    out = tmp_path_factory.mktemp("art") / "backdrop.jpg"
    subprocess.run(  # noqa: S603 - fixed encoder arguments and a temporary test file
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720",
         "-frames:v", "1", "-y", str(out)], check=True, capture_output=True, timeout=30,
    )
    return out.read_bytes()


def art_cache(tmp_path: Path, data: bytes, delay: float = 0.0, seen: list[str] | None = None) -> artwork.ArtCache:
    async def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(str(request.url))
        await asyncio.sleep(delay)
        return httpx.Response(200, content=data)

    return artwork.ArtCache(httpx.AsyncClient(transport=httpx.MockTransport(handler)), tmp_path / "art")


@needs_ffmpeg
def test_a_miss_answers_at_once_and_encodes_in_the_background(tmp_path: Path, jpeg: bytes) -> None:
    cache = art_cache(tmp_path, jpeg, delay=1.0)  # a slow artwork host

    async def scenario() -> float:
        started = time.monotonic()
        with pytest.raises(artwork.ArtUnavailable):
            await cache.get(BACKDROP, 828)  # the route turns this into 307 to the original
        answered = time.monotonic() - started
        await asyncio.gather(*cache._making.values())
        assert (await cache.get(BACKDROP, 828)).is_file()
        return answered

    assert asyncio.run(scenario()) < 0.5
    assert cache.fetches == 1


@needs_ffmpeg
def test_file_work_after_the_encode_runs_off_the_event_loop(tmp_path: Path, jpeg: bytes,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """``is_file``/``stat``/``os.replace``/``unlink`` on ntfs-3g took seconds each: none may run on the loop."""
    cache = art_cache(tmp_path, jpeg)
    on_loop: list[str] = []
    loop_thread: list[int] = []

    def watch(owner: object, name: str) -> None:
        original = getattr(owner, name)

        def wrapper(*args: object, **kwargs: object) -> object:
            touched = [str(a) for a in args if isinstance(a, str | Path)]
            if loop_thread and threading.get_ident() == loop_thread[0] and any(str(cache.directory) in t
                                                                                 for t in touched):
                on_loop.append(name)
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)

    for name in ("is_file", "stat", "unlink", "write_bytes", "mkdir", "exists"):
        watch(Path, name)
    for name in ("replace", "unlink", "stat", "scandir"):
        watch(os, name)

    async def scenario() -> None:
        loop_thread.append(threading.get_ident())
        await cache.make(BACKDROP, 480)

    asyncio.run(scenario())
    assert sorted(p.name.split("-")[1] for p in cache.directory.iterdir()) == ["1280.webp", "1920.webp",
                                                                               "480.webp", "828.webp"]
    assert on_loop == []


def test_download_and_encode_share_a_global_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = art_cache(tmp_path, b"\xff\xd8\xff" + b"0" * 100, delay=0.05)

    async def fake_render(*_args: object) -> None:
        await asyncio.sleep(0.05)

    monkeypatch.setattr(cache, "_render", fake_render)

    async def scenario() -> None:
        urls = [f"https://images.metahub.space/background/medium/tt{i:07d}/img" for i in range(12)]
        assert cache.prewarm([*urls, *urls, None, "https://evil.example/x.jpg"]) == 12
        await asyncio.gather(*cache._making.values())

    asyncio.run(scenario())
    assert cache.fetches == 12
    assert cache.peak == artwork.CONCURRENT == 4


def test_query_strings_do_not_make_new_cache_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    cache = art_cache(tmp_path, b"\xff\xd8\xff", delay=0.3, seen=seen)  # still fetching on the 2nd ask

    async def fake_render(*_args: object) -> None:
        return None

    monkeypatch.setattr(cache, "_render", fake_render)
    assert cache.key(BACKDROP + "?v=1") == cache.key(BACKDROP + "?v=2#x") == cache.key(BACKDROP)
    assert artwork.canonical("https://Images.Metahub.Space/a/b?x=1") == "https://images.metahub.space/a/b"

    async def scenario() -> None:
        for suffix in ("?v=1", "?v=2", "?cache=bust"):
            with pytest.raises(artwork.ArtUnavailable):
                await cache.get(BACKDROP + suffix, 480)
        await asyncio.gather(*cache._making.values())

    asyncio.run(scenario())
    assert seen == [BACKDROP]  # one fetch, of the URL without its query


def test_each_session_has_a_budget_of_new_images(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = art_cache(tmp_path, b"\xff\xd8\xff", delay=1)
    monkeypatch.setattr(artwork, "SESSION_NEW_IMAGES", 2)
    urls = [f"https://images.metahub.space/background/medium/tt{i:07d}/img" for i in range(4)]

    async def scenario() -> None:
        for url in urls[:3]:
            with pytest.raises(artwork.ArtUnavailable):
                await cache.get(url, 480, owner="session-a")
        assert len(cache._making) == 2  # the third new image wasn't started
        with pytest.raises(artwork.ArtUnavailable):
            await cache.get(urls[3], 480, owner="session-b")
        assert len(cache._making) == 3  # another session still has its own budget
        for task in cache._making.values():
            task.cancel()

    asyncio.run(scenario())


def test_ffmpeg_runs_at_low_priority() -> None:
    args = artwork.encode_args(Path("/x/src"), "jpeg_pipe", [(480, Path("/x/a.webp"))])
    if shutil.which("nice"):
        assert Path(args[0]).name == "nice" and args[1:3] == ["-n", str(jobs.NICE)]
    assert "ffmpeg" in Path(args[args.index("-hide_banner") - 1]).name
    assert args[args.index("-protocol_whitelist") + 1] == "file" and args.index("-protocol_whitelist") < args.index("-i")


def test_probe_pool_is_separate_from_the_job_pool() -> None:
    import threading as t

    async def names() -> tuple[str, str]:
        return await jobs.probe(lambda: t.current_thread().name), await jobs.run(lambda: t.current_thread().name)

    probe_name, job_name = asyncio.run(names())
    assert probe_name.startswith("clearstream-probe") and job_name.startswith("clearstream-job")


def test_art_cache_defaults_to_the_data_volume_not_cache_dir(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", cache_dir=tmp_path / "ntfs-cache")
    assert artwork.directory(settings) == tmp_path / "data" / "cache" / "art"
    settings = Settings(data_dir=tmp_path / "data", art_cache_dir=tmp_path / "ram" / "art")
    assert artwork.directory(settings) == tmp_path / "ram" / "art"


POSTER = "https://images.metahub.space/poster/small/tt1375666/img"


@needs_ffmpeg
def test_posters_are_made_at_the_poster_widths_only(tmp_path: Path, jpeg: bytes) -> None:
    cache = art_cache(tmp_path, jpeg)

    async def scenario() -> None:
        assert (await cache.make(POSTER, 342)).is_file()
        # Day 29: not a poster width: the nearest made one (was the original, fetched again on every view).
        assert (await cache.get(POSTER, 1280)).name.endswith("-342.webp")
        with pytest.raises(artwork.ArtUnavailable):
            await cache.get(BACKDROP, 185)  # its nearest, 480, isn't made yet: a miss

    asyncio.run(scenario())
    assert sorted(p.name.split("-")[1] for p in cache.directory.iterdir()) == ["185.webp", "342.webp"]


def test_posters_have_their_own_session_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = art_cache(tmp_path, b"\xff\xd8\xff", delay=1)
    monkeypatch.setattr(artwork, "SESSION_NEW_IMAGES", 1)
    monkeypatch.setattr(artwork, "SESSION_NEW_POSTERS", 2)
    posters = [f"https://images.metahub.space/poster/small/tt{i:07d}/img" for i in range(3)]

    async def scenario() -> None:
        with pytest.raises(artwork.ArtUnavailable):
            await cache.get(BACKDROP, 480, owner="s")
        for url in posters:
            with pytest.raises(artwork.ArtUnavailable):
                await cache.get(url, 185, owner="s")
        assert len(cache._making) == 3  # 1 backdrop + 2 posters; the third poster was over budget
        for task in cache._making.values():
            task.cancel()

    asyncio.run(scenario())
