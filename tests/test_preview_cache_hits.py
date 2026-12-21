"""Exercise real preview scheduling with local files and event-gated encoder substitutes."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app import previews


class ObservedSlots(asyncio.Semaphore):
    """Keep the real one-slot semaphore; expose when a caller reaches its occupied slot."""

    def __init__(self) -> None:
        super().__init__(1)
        self.queued = asyncio.Event()

    async def acquire(self) -> bool:
        if self.locked():
            self.queued.set()
        return await super().acquire()


class Encoder:
    """No subprocess: wait until the test permits completion, or render's cleanup kills us."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.returncode: int | None = None
        self.killed = False
        self.reaped = False

    async def wait(self) -> int:
        self.started.set()
        await self.finish.wait()
        if self.returncode is None:
            self.returncode = 0
        self.reaped = True
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self.finish.set()


def cached_path(source: Path, directory: Path, *, clip: bool) -> Path:
    stat = source.stat()
    key = hashlib.sha256(f"{source}:{stat.st_size}:{stat.st_mtime_ns}:{previews.CACHE_VERSION}".encode()).hexdigest()
    return directory / f"preview-{key}.{'mp4' if clip else 'jpg'}"


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "synthetic-source.mp4"
    path.write_bytes(b"synthetic source; never decoded")
    return path


@pytest.fixture
def no_encoder(monkeypatch: pytest.MonkeyPatch) -> tuple[AsyncMock, AsyncMock]:
    monkeypatch.setattr(previews.transcode, "available", lambda: True)
    probe = AsyncMock(side_effect=AssertionError("cache hit must not probe"))
    spawn = AsyncMock(side_effect=AssertionError("cache hit must not spawn"))
    monkeypatch.setattr(previews.transcode, "probe", probe)
    monkeypatch.setattr(previews.asyncio, "create_subprocess_exec", spawn)
    return probe, spawn


@pytest.mark.parametrize("clip", [False, True], ids=["jpg", "mp4"])
def test_cached_hit_finishes_while_unrelated_encoder_slot_is_held(
    source: Path, tmp_path: Path, clip: bool, monkeypatch: pytest.MonkeyPatch,
    no_encoder: tuple[AsyncMock, AsyncMock],
) -> None:
    directory = tmp_path / "cache"
    directory.mkdir()
    destination = cached_path(source, directory, clip=clip)
    destination.write_bytes(b"already published preview")

    async def scenario() -> None:
        slots = ObservedSlots()
        monkeypatch.setattr(previews, "_render_slots", slots)
        await slots.acquire()  # An unrelated render holds the global encoder slot.
        task = asyncio.create_task(previews.render(source, "video/mp4", directory, clip=clip))
        queued = asyncio.create_task(slots.queued.wait())
        try:
            # Either the real render returns its cache hit, or it tries the occupied slot.
            # No elapsed-time assertion: the old code deterministically takes the latter branch.
            await asyncio.wait({task, queued}, return_when=asyncio.FIRST_COMPLETED)
            assert task.done(), "cached preview waited for the unrelated encoder slot"
            assert task.result() == destination
            assert slots.locked()
            assert not slots.queued.is_set()
            for mock in no_encoder:
                mock.assert_not_awaited()
        finally:
            slots.release()
            queued.cancel()
            await asyncio.gather(task, queued, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("same_key", [False, True], ids=["distinct-misses", "coalesced-miss"])
def test_cache_misses_wait_and_keep_one_encoder(
    source: Path, tmp_path: Path, same_key: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = tmp_path / "cache"
    second = source if same_key else tmp_path / "other.mp4"
    if not same_key:
        second.write_bytes(b"another synthetic source")
    monkeypatch.setattr(previews.transcode, "available", lambda: True)
    probe = AsyncMock(return_value={"video": {"codec": "h264"}, "duration": 60})
    monkeypatch.setattr(previews.transcode, "probe", probe)

    async def scenario() -> None:
        slots = ObservedSlots()
        monkeypatch.setattr(previews, "_render_slots", slots)
        processes: list[Encoder] = []
        spawned = asyncio.Queue[Encoder]()

        async def spawn(*args: str, **kwargs: object) -> Encoder:
            assert all(process.returncode is not None for process in processes), "encoders overlapped"
            Path(args[-1]).write_bytes(b"synthetic encoded output")
            process = Encoder()
            processes.append(process)
            spawned.put_nowait(process)
            return process

        monkeypatch.setattr(previews.asyncio, "create_subprocess_exec", spawn)
        await slots.acquire()
        first = asyncio.create_task(previews.render(source, "video/mp4", directory))
        await slots.queued.wait()
        probe.assert_not_awaited()
        assert not processes
        slots.queued.clear()
        slots.release()
        process = await spawned.get()
        await process.started.wait()
        other = asyncio.create_task(previews.render(second, "video/mp4", directory))
        await slots.queued.wait()
        assert len(processes) == 1
        assert probe.await_count == 1
        process.finish.set()
        if not same_key:
            next_process = await spawned.get()
            await next_process.started.wait()
            next_process.finish.set()
        results = await asyncio.gather(first, other)
        assert results == [cached_path(path, directory, clip=False) for path in (source, second)]
        assert len(processes) == probe.await_count == (1 if same_key else 2)
        assert not slots.locked()
        assert not list(directory.glob("render-*"))

    asyncio.run(scenario())


@pytest.mark.parametrize("stage", ["queued", "encoding"])
def test_cancellation_releases_slot_and_cleans_encoder_output(
    source: Path, tmp_path: Path, stage: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = tmp_path / "cache"
    monkeypatch.setattr(previews.transcode, "available", lambda: True)
    probe = AsyncMock(return_value={"video": {"codec": "h264"}})
    monkeypatch.setattr(previews.transcode, "probe", probe)

    async def scenario() -> None:
        slots = ObservedSlots()
        monkeypatch.setattr(previews, "_render_slots", slots)
        process = Encoder()
        spawn = AsyncMock(return_value=process)
        monkeypatch.setattr(previews.asyncio, "create_subprocess_exec", spawn)
        if stage == "queued":
            await slots.acquire()
        task = asyncio.create_task(previews.render(source, "video/mp4", directory))
        if stage == "queued":
            await slots.queued.wait()
        else:
            await process.started.wait()
            assert len(list(directory.glob("render-*"))) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        if stage == "queued":
            slots.release()
            probe.assert_not_awaited()
            spawn.assert_not_awaited()
        else:
            assert process.killed and process.reaped and process.returncode == -9
        assert not slots.locked()
        assert not list(directory.glob("render-*"))
        assert not list(directory.glob("preview-*"))
        # A cancelled waiter must not consume the next slot either.
        async with slots:
            assert slots.locked()

    asyncio.run(scenario())


@pytest.mark.parametrize("clip", [False, True], ids=["jpg", "mp4"])
@pytest.mark.parametrize("cached", [False, True], ids=["miss", "hit"])
def test_missing_ffmpeg_keeps_existing_unavailable_contract(
    source: Path, tmp_path: Path, clip: bool, cached: bool, monkeypatch: pytest.MonkeyPatch,
    no_encoder: tuple[AsyncMock, AsyncMock],
) -> None:
    directory = tmp_path / "cache"
    directory.mkdir()
    if cached:
        cached_path(source, directory, clip=clip).write_bytes(b"already published preview")
    monkeypatch.setattr(previews.transcode, "available", lambda: False)
    with pytest.raises(previews.PreviewUnavailable, match="require ffmpeg"):
        asyncio.run(previews.render(source, "video/mp4", directory, clip=clip))
    for mock in no_encoder:
        mock.assert_not_awaited()
