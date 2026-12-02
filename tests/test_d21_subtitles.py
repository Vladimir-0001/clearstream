"""Day 21 player 2 (docs/STREAMING.md "Day 21: player 2"): a downloading film's subtitles up to the download's edge.

U21-1 (user team ut21): in the last 15 s before the edge the player said "Loading Spanish subtitles…" for 9.3-9.5 s
while the film played, and the line at 3:30 never came. The window read through the partial-file gate waited at the
edge for the next piece: its last cue never counted (a running read's last cue may be half-written), the answer
covered only to 3:20 while the film was there to 3:35, and every ask past 3:20 waited WINDOW_FIRST (4.0-4.1 s).
"""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from app import subtitles, transcode
from tests.helpers import run_settled as _run  # day 22: the loop ends after ffmpeg's transports (helpers.py 6)

needs_ffmpeg =pytest.mark.skipif(not transcode.available(), reason="real FFmpeg/ffprobe not installed")


def _stamp(seconds: float) -> str:
    hours, rest = divmod(seconds, 3600)
    return f"{int(hours):02d}:{int(rest // 60):02d}:{rest % 60:06.3f}".replace(".", ",")


def _mkv(folder: Path, seconds: int = 300) -> Path:
    """A small MKV with one SRT track, a line every 5 s that names its own time, interleaved through the file."""
    starts = [i * 5 + 0.5 for i in range(seconds // 5)]
    srt = folder / "film.srt"
    srt.write_text("\n".join(f"{i + 1}\n{_stamp(a)} --> {_stamp(a + 2.5)}\nLine at {a:.1f}\n"
                             for i, a in enumerate(starts)))
    out = folder / "film.mkv"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=8",  # noqa: S603
                    "-i", str(srt), "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-g", "16",
                    "-b:v", "300k", "-c:s", "srt", str(out)], check=True, capture_output=True)
    return out


async def _stall_gate(path: Path, limit: int, tail: int = 64 * 1024) -> tuple[str, asyncio.AbstractServer]:
    """The partial-file gate at a download's edge: bytes before ``limit`` (and the file's last ``tail`` bytes, the
    index, as a release's last pieces come early) are served; a read reaching a missing byte waits for good."""
    size = path.stat().st_size
    data = path.read_bytes()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        start, end = 0, size
        if found := re.search(r"(?im)^range: bytes=(\d*)-(\d*)", head):
            start = int(found[1]) if found[1] else size - int(found[2])
            end = int(found[2]) + 1 if found[1] and found[2] else size
        writer.write((f"HTTP/1.1 206 Partial Content\r\nAccept-Ranges: bytes\r\nContent-Length: {end - start}\r\n"
                      f"Content-Range: bytes {start}-{end - 1}/{size}\r\nConnection: close\r\n\r\n").encode())
        position = start
        try:
            while position < end:
                if limit <= position < size - tail:
                    await asyncio.sleep(3600)  # the next piece never comes (0 B/s)
                stop = min(end, limit) if position < limit else end
                writer.write(data[position:stop])
                await writer.drain()
                position = stop
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/token.mkv", server


def _edge(body: bytes) -> float | None:
    found = re.search(rb"^NOTE clearstream-edge ([\d.]+)$", body, re.M)
    return float(found[1]) if found else None


def _covers(body: bytes) -> list[tuple[float, float]]:
    return [(float(a), float(b)) for a, b in re.findall(rb"^NOTE clearstream-covers ([\d.]+) ([\d.]+)$", body, re.M)]


def _starts(body: bytes) -> list[float]:
    return [start for start, _block in subtitles._blocks(body, whole=True)]


def _stored():
    return (1, 1.0), [{"index": 1, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "eng"}}]


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    if not transcode.available():
        pytest.skip("real FFmpeg/ffprobe not installed")
    return _mkv(tmp_path_factory.mktemp("film"))


def _copy(film: Path, folder: Path) -> Path:
    """The film under a path of its own: windows are kept per file."""
    out = folder / "film.mkv"
    shutil.copyfile(film, out)
    return out


def _check_edge(body: bytes, low: float) -> float:
    edge = _edge(body)
    assert edge is not None and 120 < edge < 180, f"the answer says where the download ends: {edge}"
    starts = _starts(body)
    last_line = max(a for a in (i * 5 + 0.5 for i in range(60)) if a < edge - 0.5)
    assert last_line in starts, f"the last line before the edge ({last_line}) is in the answer: {starts[-3:]}"
    assert all(start <= edge for start in starts)
    assert any(a <= low and b >= edge - 0.01 for a, b in _covers(body)), _covers(body)
    return edge


@needs_ffmpeg
def test_playing_on_to_a_downloads_edge_every_line_up_to_it_comes_at_once(film, tmp_path):
    """The user team's run: subtitles picked at 1:00, played on to the edge. The window read then ends at the edge
    (before, it waited there for good), and an ask near it is answered at once from that read, with the last line
    before the edge, the cover up to it and where it is."""
    src = _copy(film, tmp_path)
    limit = src.stat().st_size // 2  # about half the film is downloaded

    async def run():
        url, server = await _stall_gate(src, limit)
        try:
            first = await subtitles.vtt(src, "e0", tmp_path / "cache", at=60.0, stored=_stored, source=url)
            window = subtitles._windows[next(reversed(subtitles._windows))][-1]
            await asyncio.wait({window.task}, timeout=10)  # the film plays on toward the edge meanwhile
            began = time.monotonic()
            near = await subtitles.vtt(src, "e0", tmp_path / "cache", at=140.0, stored=_stored, source=url)
            return first, window.done, near, time.monotonic() - began
        finally:
            for task in list(subtitles._window_tasks):
                task.cancel()
            server.close()

    first, done, near, took = _run(run())
    assert b"Line at 60.5" in first
    assert done, "the read ended at the edge (before: it waited there for the next piece)"
    assert took < 0.5, f"answered in {took:.2f} s"
    _check_edge(near, 140.0)


@needs_ffmpeg
def test_a_pick_near_a_downloads_edge_then_the_players_next_ask(film, tmp_path):
    """Subtitles picked 15 s before the edge: the first answer comes within about 2 s with every line up to the edge
    and where it is, and the player's next ask (it asks again while under SUB_AHEAD s are held) is answered at once. Before, that ask, past the last line counted, waited WINDOW_FIRST (4.0-4.1 s in the sandbox) and
    never got the last line."""
    src = _copy(film, tmp_path)
    limit = src.stat().st_size // 2

    async def run():
        url, server = await _stall_gate(src, limit)
        try:
            began = time.monotonic()
            first = await subtitles.vtt(src, "e0", tmp_path / "cache", at=135.0, stored=_stored, source=url)
            took = time.monotonic() - began
            await asyncio.sleep(3.5)  # the film plays on; the player asks every 1.5 s meanwhile
            again = time.monotonic()
            second = await subtitles.vtt(src, "e0", tmp_path / "cache", at=146.0, stored=_stored, source=url)
            return first, took, second, time.monotonic() - again
        finally:
            for task in list(subtitles._window_tasks):
                task.cancel()
            server.close()

    first, took, second, took2 = _run(run())
    # Its read stops at the edge and ends 2 * EDGE_READ_TIMEOUT later: the first answer waits for that and says so.
    assert took < 2.5 and b"Line at 135.5" in first, f"answered in {took:.2f} s"
    edge = _check_edge(first, 135.0)
    assert took2 < 0.5, f"the ask past the last whole line answered in {took2:.2f} s (before: 4 s)"
    assert _check_edge(second, 146.0) == edge


@needs_ffmpeg
def test_a_finished_films_window_is_never_cut(film, tmp_path):
    """A library file (no gate) reads its whole window as before: no edge, no read timeout."""
    src = _copy(film, tmp_path)

    async def run():
        return await subtitles.vtt(src, "e0", tmp_path / "cache", at=60.0)

    body = _run(run())   # day 22: vtt's whole read is still running here (its ffmpeg left open on Python 3.10)
    assert _edge(body) is None and 175.5 in _starts(body)


def test_only_a_gate_read_has_a_read_timeout(tmp_path, monkeypatch):
    """The read timeout is for the gate's URL (a download) only: a library file on a slow disk is never cut short."""
    seen: list[list[str]] = []

    async def create_subprocess_exec(program, *args, stdin=None, stdout=None, stderr=None, limit=2 ** 16, **kwds):
        seen.append([str(program), *map(str, args)])
        raise OSError("no ffmpeg here")

    monkeypatch.setattr(subtitles.asyncio, "create_subprocess_exec", create_subprocess_exec)

    async def read(path):
        window = subtitles._Window(52.0, 292.0)
        with pytest.raises(OSError):
            await subtitles._read_window_now("/usr/bin/ffmpeg", path, 0, window, low=False)

    asyncio.run(read("http://127.0.0.1:9/token.mkv"))
    asyncio.run(read(tmp_path / "film.mkv"))
    gate, library = seen
    at = gate.index("-rw_timeout")
    assert gate[at + 1] == str(int(subtitles.EDGE_READ_TIMEOUT * 1e6)) and at < gate.index("-i")
    assert "-rw_timeout" not in library


def _cut_reads(monkeypatch, edge: float) -> list[float]:
    """A fake gate read that stops at ``edge``, as ffmpeg's read timeout ends it there."""
    monkeypatch.setattr(subtitles.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    reads: list[float] = []

    async def read_window(exe, path, number, window, low):
        reads.append(window.start)
        cues = [a for a in range(int(window.start) + 1, int(edge), 10)]
        window.raw += b"WEBVTT\n\n" + b"".join(f"{_stamp(a).replace(',', '.')} --> {_stamp(a + 2).replace(',', '.')}"
                                                f"\nLine {a}\n\n".encode() for a in cues)
        window.read_to, window.end, window.cut = edge, edge, True
        subtitles._settle(window.group, failed=False)

    monkeypatch.setattr(subtitles, "_read_window", read_window)
    return reads


def test_asks_past_a_cut_window_reuse_it_briefly_then_read_again(tmp_path, monkeypatch):
    """Asks near the edge (the player's, as it plays toward it) share one read for EDGE_AGAIN s; later ones, and one
    within a second of its end (the film plays there), read again: the download may have moved."""
    reads = _cut_reads(monkeypatch, 215.0)
    src = tmp_path / "film.mkv"
    src.write_bytes(b"\0" * 4096)
    url = "http://127.0.0.1:9/token.mkv"

    async def run():
        first = await subtitles.vtt(src, "e0", tmp_path / "cache", at=200.0, stored=_stored, source=url)
        second = await subtitles.vtt(src, "e0", tmp_path / "cache", at=212.0, stored=_stored, source=url)
        for window in subtitles._windows[next(reversed(subtitles._windows))]:
            window.finished -= subtitles.EDGE_AGAIN + 0.1
        third = await subtitles.vtt(src, "e0", tmp_path / "cache", at=213.0, stored=_stored, source=url)
        # The film plays at the end of what the fresh read holds: the download moved on, so it is read again.
        await subtitles.vtt(src, "e0", tmp_path / "cache", at=214.5, stored=_stored, source=url)
        return first, second, third

    first, second, third = asyncio.run(run())
    assert reads == [192.0, 205.0, 206.5], "the 2nd ask reused the cut read; the 3rd (later) and 4th (at its end) read"
    assert _edge(first) == _edge(second) == _edge(third) == 215.0
    assert (200, 215) in [(round(a), round(b)) for a, b in _covers(first)]
    assert b"Line 213" in second, "the reused read's lines are in the answer"


async def _failing_gate(path: Path, limit: int, tail: int = 64 * 1024) -> tuple[str, asyncio.AbstractServer]:
    """The partial-file gate failing mid-read (qBittorrent didn't answer and no piece map was known: ``Gate._stream``
    raises and the connection closes): bytes up to ``limit`` (and the index at the end), then the body ends short of
    its Content-Length."""
    size = path.stat().st_size
    data = path.read_bytes()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        start, end = 0, size
        if found := re.search(r"(?im)^range: bytes=(\d*)-(\d*)", head):
            start = int(found[1]) if found[1] else size - int(found[2])
            end = int(found[2]) + 1 if found[1] and found[2] else size
        writer.write((f"HTTP/1.1 206 Partial Content\r\nAccept-Ranges: bytes\r\nContent-Length: {end - start}\r\n"
                      f"Content-Range: bytes {start}-{end - 1}/{size}\r\nConnection: close\r\n\r\n").encode())
        try:
            writer.write(data[start:end] if start >= size - tail else data[start:max(start, min(end, limit))])
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/token.mkv", server


@needs_ffmpeg
def test_a_gate_that_fails_mid_read_is_not_called_the_downloads_edge(film, tmp_path):
    """Review fix 3 (docs/STREAMING.md "Day 21: review fixes"): any read through the gate that ended short of its
    window was cut there and said ``NOTE clearstream-edge``, also when the gate failed (its body ended short: ffmpeg
    says "Stream ends prematurely"). Now only a quiet stop (the gate waiting for a missing piece) is the edge: this
    window ends where its read got to, with no edge said, and an ask past it reads again."""
    src = _copy(film, tmp_path)
    limit = src.stat().st_size // 2

    async def run():
        url, server = await _failing_gate(src, limit)
        try:
            first = await subtitles.vtt(src, "e0", tmp_path / "cache", at=135.0, stored=_stored, source=url)
            window = subtitles._windows[next(reversed(subtitles._windows))][-1]
            await asyncio.wait({window.task}, timeout=10)
            return first, window
        finally:
            for task in list(subtitles._window_tasks):
                task.cancel()
            server.close()

    first, window = _run(run())
    assert window.done and not window.failed
    assert not window.cut, "before: cut, as if the download ended there"
    assert _edge(first) is None, "before: NOTE clearstream-edge"
    assert b"Line at 135.5" in first
    assert 120 < window.end < 180, f"the window ends where its read got to ({window.end}), so an ask past it reads again"
    assert all(b <= window.end + 0.01 for _a, b in _covers(first)), "no cover claims past what was read"
