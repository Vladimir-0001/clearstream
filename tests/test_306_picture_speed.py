"""#306: episode pictures took 5-14 s each while a title page opened (docs/ARTWORK.md "#306").

The time went to exact-frame 4K HEVC decoding on one CPU thread (3.6-14.7 s a point on this PC), once per brightness
point and again for the picture, all behind one slot that a six-second clip could also hold. Pictures now decode
keyframes only, clips have their own slot, and a file without findable keyframes falls back to the exact frame."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app import previews


class Encoder:
    """Stands in for ffmpeg: waits until the test lets it finish."""

    def __init__(self, code: int = 0) -> None:
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.code = code
        self.returncode: int | None = None

    async def wait(self) -> int:
        self.started.set()
        await self.finish.wait()
        self.returncode = self.code if self.returncode is None else self.returncode
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9
        self.finish.set()


def _input_options(args: list[str]) -> list[str]:
    return args[:args.index("-i")]


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "episode.mkv"
    path.write_bytes(b"synthetic source; never decoded")
    monkeypatch.setattr(previews.transcode, "available", lambda: True)
    monkeypatch.setattr(previews.transcode, "probe", AsyncMock(return_value={"video": {"codec": "hevc"}, "duration": 0}))
    monkeypatch.setattr(previews, "_render_slots", asyncio.Semaphore(1))
    monkeypatch.setattr(previews, "_clip_slots", asyncio.Semaphore(1), raising=False)
    return path


def test_the_brightness_check_decodes_keyframes_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[list[str]] = []

    def run(args: list[str], **_: object) -> subprocess.CompletedProcess[bytes]:
        seen.append(list(args))
        return subprocess.CompletedProcess(args, 0, stdout=bytes([200] * 144))

    monkeypatch.setattr(previews.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(previews.subprocess, "run", run)
    assert previews._frame_luma(tmp_path / "x.mkv", 30.0) == 200
    assert "-skip_frame" in _input_options(seen[0]) and "nokey" in _input_options(seen[0])


@pytest.mark.parametrize("clip", [False, True], ids=["picture", "clip"])
def test_a_picture_decodes_keyframes_and_a_clip_every_frame(
    source: Path, tmp_path: Path, clip: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    async def spawn(*args: str, **_: object) -> Encoder:
        calls.append(list(args))
        Path(args[-1]).write_bytes(b"encoded")
        process = Encoder()
        process.finish.set()
        return process

    monkeypatch.setattr(previews.asyncio, "create_subprocess_exec", spawn)
    done = asyncio.run(previews.render(source, "video/x-matroska", tmp_path / "cache", clip=clip))
    assert done.is_file() and len(calls) == 1
    assert ("-skip_frame" in _input_options(calls[0])) is not clip


def test_a_clip_being_made_never_holds_a_picture_up(source: Path, tmp_path: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        processes: list[Encoder] = []
        spawned = asyncio.Queue[Encoder]()

        async def spawn(*args: str, **_: object) -> Encoder:
            Path(args[-1]).write_bytes(b"encoded")
            process = Encoder()
            processes.append(process)
            spawned.put_nowait(process)
            return process

        monkeypatch.setattr(previews.asyncio, "create_subprocess_exec", spawn)
        clip = asyncio.create_task(previews.render(source, "video/x-matroska", tmp_path / "cache", clip=True))
        clip_encoder = await spawned.get()
        await clip_encoder.started.wait()
        picture = asyncio.create_task(previews.render(source, "video/x-matroska", tmp_path / "cache"))
        try:
            picture_encoder = await asyncio.wait_for(spawned.get(), 2)  # before: queued behind the clip
            picture_encoder.finish.set()
            assert (await picture).suffix == ".jpg"
            assert not clip.done()
        finally:
            for process in processes:
                process.finish.set()
            await asyncio.gather(clip, picture, return_exceptions=True)

    asyncio.run(scenario())


def test_a_file_without_findable_keyframes_falls_back_to_the_exact_frame(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    async def spawn(*args: str, **_: object) -> Encoder:
        calls.append(list(args))
        if "-skip_frame" not in args:
            Path(args[-1]).write_bytes(b"encoded")  # the keyframe try writes nothing, as ffmpeg does then
        process = Encoder()
        process.finish.set()
        return process

    monkeypatch.setattr(previews.asyncio, "create_subprocess_exec", spawn)
    done = asyncio.run(previews.render(source, "video/x-matroska", tmp_path / "cache"))
    assert done.read_bytes() == b"encoded"
    assert ["-skip_frame" in call for call in calls] == [True, False]
    assert not list((tmp_path / "cache").glob("render-*"))


def test_a_keyframe_try_that_runs_out_of_time_still_gets_the_exact_frame(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seeking to a keyframe far past the point can outlast RENDER_TIMEOUT; the exact frame is still tried."""
    calls: list[list[str]] = []

    class Stuck(Encoder):
        async def wait(self) -> int:
            if self.returncode is None:
                raise asyncio.TimeoutError  # what wait_for raises once RENDER_TIMEOUT runs out
            return self.returncode

    async def spawn(*args: str, **_: object) -> Encoder:
        calls.append(list(args))
        if "-skip_frame" in args:
            return Stuck()
        Path(args[-1]).write_bytes(b"encoded")
        process = Encoder()
        process.finish.set()
        return process

    monkeypatch.setattr(previews.asyncio, "create_subprocess_exec", spawn)
    done = asyncio.run(previews.render(source, "video/x-matroska", tmp_path / "cache"))
    assert done.read_bytes() == b"encoded"
    assert ["-skip_frame" in call for call in calls] == [True, False]
    assert not list((tmp_path / "cache").glob("render-*"))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_real_file_gets_its_keyframe_picture(tmp_path: Path) -> None:
    film = tmp_path / "film.mp4"
    subprocess.run([shutil.which("ffmpeg") or "ffmpeg", "-hide_banner",  # noqa: S603 - fixed arguments
                    "-loglevel", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=320x180:rate=10:duration=12", "-c:v", "libx264", "-g", "40", "-preset",
                    "ultrafast", str(film)], check=True, timeout=60)
    assert previews._frame_luma(film, 5.0) is not None
    done = asyncio.run(previews.render(film, "video/mp4", tmp_path / "cache"))
    assert done.read_bytes()[:2] == b"\xff\xd8"
