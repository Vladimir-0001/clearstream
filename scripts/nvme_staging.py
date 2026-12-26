"""Opt-in, offline storage diagnostic. Run from clearstream-nas as in docs/NVME-STAGING.md."""

import asyncio
import errno
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from shutil import disk_usage
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app import caretaker, partial
from app.db import Database
from app.engine import EngineRouter
from app.indexer import MediaIndexer
from app.qbit import QbitUnavailable
from app.routers import media, playback
from opening_engine import adopt, handover

WORK = Path("/mnt/static-nvme/work")
RAM = Path("/dev/shm")  # noqa: S108 - verified tmpfs parent for a private mkdtemp
SAVE = "/downloads"
KEY = "a" * 40
NAME = "Orbit.mp4"


def check_mounts() -> None:
    for path, expected in ((WORK, [str(WORK.parent), "ext4", "StaticFast"]), (RAM, [str(RAM), "tmpfs"])):
        fields = "TARGET,FSTYPE,LABEL" if path == WORK else "TARGET,FSTYPE"
        row = subprocess.check_output(  # noqa: S603
            ["/usr/bin/findmnt", "-rn", "-o", fields, "-T", str(path)], text=True
        ).split()
        if path.resolve(strict=True) != path or row != expected:
            raise SystemExit(f"Refusing unexpected mount for {path}")
    if not WORK.is_dir() or WORK.stat().st_uid != os.geteuid() or WORK.stat().st_mode & 0o077:
        raise SystemExit("Need private, owned work directory")
    if len({p.stat().st_dev for p in (WORK, RAM, Path("/"))}) != 3:
        raise SystemExit("Need distinct work, tmpfs and system filesystems")
    if min(disk_usage(p).free for p in (WORK, RAM)) < 8 * 1024 * 1024:
        raise SystemExit("Need 8 MiB free on both scratch filesystems")


def ffmpeg(*args: str) -> bytes:
    return subprocess.check_output(  # noqa: S603
        ["/usr/bin/ffmpeg", "-nostdin", "-v", "error", "-threads", "1", *args], timeout=30
    )


@contextmanager
def fixture_db(path: Path) -> Iterator[Database]:
    with closing(Database(path)) as db:
        with patch.object(db, "start_checkpointer"):  # No background service for the fixture.
            db.initialize()
        yield db


async def ownership(state: SimpleNamespace, src: Path) -> None:
    row = dict(hash=KEY, save_path=SAVE, content_path=f"{SAVE}/{NAME}", state="downloading", progress=0.5)
    state.qbit.files.return_value = [dict(name=NAME, index=0, size=src.stat().st_size, progress=0.5)]
    state.qbit.properties.return_value = {"piece_size": 16384}
    pf = await partial.find(state, src, [row])
    assert pf and pf.path == src
    # A split incomplete directory: content outside the root, or below it but different from save_path.
    for folder in ("/scratch", "/downloads/temp"):
        split = dict(row, content_path=f"{folder}/{NAME}")
        assert await partial.find(state, src, [split]) is None
        assert await partial.find(state, src.parent / "temp" / NAME, [split]) is None

    router = EngineRouter(state.qbit, AsyncMock())
    router._held.add(KEY)
    try:
        await router.set_location([KEY], "/downloads/final")
    except QbitUnavailable:
        state.qbit.set_location.assert_not_awaited()
    else:
        raise AssertionError("engine-held move accepted")
    assert not handover.due(completed=True, playing=True, idle_s=1, retry_ok=True)
    local = adopt.Local(KEY, resume={b"save_path": SAVE.encode()}, meta={"handover": "skip"})
    assert adopt.decide(local, None, qbit_known=False).action == "wait"
    assert adopt.decide(local, None, qbit_known=True).action == "resume"
    assert adopt.decide(local, row, qbit_known=True).action == "finish_handover"
    q = Mock(spec=handover.Qbit)
    done = dict(row, state="stalledUP", progress=1)
    q.info.side_effect = [None, done, done]
    handover.hand_over(q, handover.Job(KEY, b"fixture", local.save_path, "", [], "skip"))
    fields = q.add.call_args.args[1]
    assert fields["savepath"] == SAVE and fields["useDownloadPath"] == "false"
    assert adopt.decide(local, done, qbit_known=True).action == "forget"
    assert caretaker._where(state, [dict(done, state="moving")], KEY) is None
    print("Mock client: shared path found, split path missed, engine move refused, handoff keeps /downloads")


async def cross_device(state: SimpleNamespace, src: Path, dst: Path, data: bytes) -> None:
    try:
        caretaker._rename(src, dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    else:
        raise AssertionError("expected a real cross-device rename failure")
    # Exercise the existing move observer with synthetic destination snapshots only.
    reader = media._iter_file(src, 0, len(data))
    first = await anext(reader)
    assert len(first) < len(data)
    dst.write_bytes(first)
    for fault in (errno.ENOSPC, None):
        state.qbit.set_location.side_effect = OSError(fault, "injected full destination") if fault else None
        try:
            await caretaker._qbit_move(state, KEY, "/downloads/final", dst, src, wait=0.05)
        except TimeoutError:
            assert fault is None  # accepted but interrupted with both paths still present
        except OSError as exc:
            assert fault and exc.errno == fault
        else:
            raise AssertionError("partial destination accepted")
        assert src.read_bytes() == data and dst.read_bytes() == first
    # A normal video suffix is enough for the indexer even with only the first chunk.
    with fixture_db(state.db.path.with_name("partial.db")) as snapshot:
        assert MediaIndexer(snapshot, [dst.parent]).scan().upserted == 1
    print("BLOCKER: a visible partial destination was indexed during the simulated interruption")
    dst.write_bytes(data)
    assert dst.read_bytes() == data and src.read_bytes() == data
    assert first + b"".join([block async for block in reader]) == data
    print("ext4 → tmpfs: EXDEV, injected ENOSPC and interrupted request, intact source and open range read")


def seek(path: Path, seconds: float) -> bytes:
    frame = ffmpeg("-ss", str(seconds), "-i", str(path), "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
    assert len(frame) == 160 * 90 * 3
    return frame


async def probe(work: Path, target: Path, db: Database) -> None:
    root = work / "active"
    root.mkdir()
    src, dst = root / NAME, target / NAME
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=10:d=24", "-c:v", "mpeg4", "-q:v", "3", "-threads", "1", str(src))
    data = src.read_bytes()
    settings = SimpleNamespace(media_roots=[root], downloads_dir=root, qbit_save_path=SAVE)
    state = SimpleNamespace(settings=settings, db=db, qbit=AsyncMock())
    await ownership(state, src)
    assert MediaIndexer(db, [root]).index_file(0, src)
    with db.connect() as conn:
        mid = conn.execute("SELECT id FROM media").fetchone()[0]
        conn.execute("INSERT INTO user_playback(username,media_id,position,duration,updated_at) VALUES(?,?,9,24,1)",
                     ("fixture", mid))
    frame = seek(src, 9)
    await cross_device(state, src, dst, data)

    # Positive control: simulate a restart with identical library-relative names on another filesystem.
    db.close()
    settings.media_roots = [target]
    settings.downloads_dir = target
    indexer = MediaIndexer(db, [target])
    indexer.scan()
    with db.connect() as conn:
        rows, edge = playback.continue_candidates(conn, "fixture")
        (point,) = playback.continue_window(rows, edge, set(), set())
    path, _ = media._resolve(state, point["id"])
    assert point["id"] == mid and point["position"] == 9 and path == dst
    assert seek(path, point["position"]) == frame != seek(path, 0)
    offset = len(data) // 2
    assert b"".join([b async for b in media._iter_file(path, offset, 4096)]) == data[offset:offset + 4096]
    print("Stable root 0 + relative path: same ID, Continue at 9 s, matching decoded frame and byte seek")

    # Negative control: the same movie in a new subdirectory after a completed move.
    other = target / "final" / NAME
    other.parent.mkdir()
    other.write_bytes(data)
    dst.unlink()
    indexer.scan()
    with db.connect() as conn:
        new = conn.execute("SELECT id FROM media WHERE rel_path=?", (f"final/{NAME}",)).fetchone()[0]
        assert new != mid and not playback.continue_candidates(conn, "fixture")[0]
    print("BLOCKER: changing the relative path created a new ID and lost the Continue candidate")


if __name__ == "__main__":
    if sys.argv[1:] != ["--run"] or not __debug__:
        raise SystemExit("Use python -B -m scripts.nvme_staging --run with assertions enabled")
    check_mounts()
    with (TemporaryDirectory(dir=WORK, prefix="nvme-probe-") as scratch,
          TemporaryDirectory(dir=RAM, prefix="nvme-probe-") as ram):
        os.environ["TMPDIR"] = scratch
        with fixture_db(Path(scratch) / "fixture.db") as database:
            asyncio.run(probe(Path(scratch), Path(ram), database))
