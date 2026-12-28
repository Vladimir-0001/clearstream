"""tests/same_bytes.py, the big-file compare (owner bug #84): a red on a few MiB fails in a line and in seconds, at any
pytest verbosity, instead of a byte diff that hung a suite for over an hour on 24 Dec."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import same_bytes as same_bytes_module
from tests.same_bytes import CHUNK, differing, same_bytes

NAS = Path(__file__).resolve().parents[1]
MiB = 1024 * 1024


def _seed(size: int = 6 * MiB) -> bytes:
    return bytes((i * 7 + i // 251) % 256 for i in range(size))


def test_the_same_bytes_pass_from_files_and_bytes(tmp_path: Path) -> None:
    data = _seed(3 * MiB + 5)
    (tmp_path / "a").write_bytes(data)
    (tmp_path / "b").write_bytes(data)
    same_bytes(tmp_path / "a", tmp_path / "b")
    same_bytes(tmp_path / "a", data)
    same_bytes(bytearray(data), tmp_path / "b")
    same_bytes(b"", b"")


def test_a_difference_names_its_ranges_in_one_short_line(tmp_path: Path) -> None:
    data = _seed()
    bad = bytearray(data)
    bad[CHUNK + 3] ^= 1  # one byte in the second chunk
    bad[3 * MiB:3 * MiB + 2 * CHUNK] = bytes(2 * CHUNK)  # two zeroed chunks, merged into one range
    (tmp_path / "got").write_bytes(bad)
    with pytest.raises(AssertionError) as caught:
        same_bytes(tmp_path / "got", data, "the finished file")
    message = str(caught.value)
    assert message.startswith("the finished file: bytes differ: got 6291456 B sha256 ")
    assert message.endswith(f"differing byte ranges {CHUNK}-{2 * CHUNK}, {3 * MiB}-{3 * MiB + 2 * CHUNK}")
    assert len(message) < 300 and "\n" not in message


def test_a_short_file_and_many_ranges_stay_short() -> None:
    data = _seed(2 * MiB)
    assert differing(data[:MiB], data) == [(MiB, 2 * MiB)], "the missing tail is one range"
    every_other = bytearray(data)
    for at in range(0, len(data), 2 * CHUNK):
        every_other[at] ^= 1
    with pytest.raises(AssertionError) as caught:
        same_bytes(every_other, data)
    assert str(caught.value).endswith("(+8 more)") and len(str(caught.value)) < 400


def test_within_waits_for_a_file_still_being_written_and_fails_a_wrong_one(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Owner bug #84: under CI load libtorrent 2.0 called the file done a moment before its last block was on disk,
    and an exact compare at that instant went red on bytes that were right a second later. ``within=`` looks again
    every second, at most that long, and passes only on the exact bytes; a file still wrong then fails, naming the
    ranges first seen and those still differing. The clock is faked: the "writer" lands during the second wait."""
    data = _seed(MiB)
    late, wrong = tmp_path / "late", tmp_path / "wrong"
    late.write_bytes(data[:CHUNK] + bytes(CHUNK) + data[2 * CHUNK:])
    wrong.write_bytes(b"\x01" * CHUNK + data[CHUNK:])  # written, but wrong: not zeros
    now = [0.0]
    waited: list[float] = []

    def sleep(seconds: float) -> None:
        waited.append(seconds)
        now[0] += seconds
        if len(waited) == 2:
            late.write_bytes(data)  # the writer lands its last block during the second look

    monkeypatch.setattr(same_bytes_module, "time", SimpleNamespace(sleep=sleep, monotonic=lambda: now[0]))
    same_bytes(late, data, "late", within=5.0)
    assert capsys.readouterr().out == "late: the bytes settled 2.0 s after done\n"
    assert waited == [1.0, 1.0]
    with pytest.raises(AssertionError) as caught:
        same_bytes(wrong, data, "wrong", within=5.0)
    assert str(caught.value).endswith(f"ranges 0-{CHUNK}; 5.0 s later: still differing at 0-{CHUNK}")
    assert capsys.readouterr().out == "wrong: the bytes still differ 5.0 s after done\n"
    assert waited == [1.0] * 7, "five looks after the first, a second apart, then the red"
    with pytest.raises(AssertionError) as caught:
        same_bytes(bytes(wrong.read_bytes()), data, within=5.0)  # bytes can't change: no wait, no second look
    assert "later" not in str(caught.value) and len(waited) == 7


def test_a_red_6_mib_compare_fails_fast_at_any_verbosity(tmp_path: Path) -> None:
    """The 24 Dec hang, as a regression: ``-vv`` asks pytest for its full diff of the compared values, which on two
    6 MiB ``bytes`` never finishes. ``same_bytes`` leaves pytest nothing that size to explain, and with both sides
    passed as paths no frame holds the content either (``-l`` at ``-vv`` prints a test's locals whole)."""
    (tmp_path / "test_red.py").write_text(
        "from tests.same_bytes import same_bytes\n\n\n"
        "def _write(tmp_path):\n"
        "    seed = bytes((i * 7 + i // 251) % 256 for i in range(6 * 1024 * 1024))\n"
        "    (tmp_path / 'seed').write_bytes(seed)\n"
        "    (tmp_path / 'got').write_bytes(seed[:4096] + bytes(64 * 1024) + seed[4096 + 64 * 1024:])\n\n\n"
        "def test_red(tmp_path):\n"
        "    _write(tmp_path)\n"
        "    same_bytes(tmp_path / 'got', tmp_path / 'seed')\n")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(NAS), os.environ.get("PYTHONPATH")]))}
    for verbosity in ("-q", "-vv", "-vvv"):
        started = time.monotonic()
        done = subprocess.run(  # noqa: S603 - this interpreter, fixed arguments
            [sys.executable, "-m", "pytest", verbosity, "-l", "-p", "no:cacheprovider", "test_red.py"],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
        took = time.monotonic() - started
        assert done.returncode == 1, done.stdout[-2000:]
        assert "bytes differ: got 6291456 B" in done.stdout and "differing byte ranges 0-131072" in done.stdout
        assert took < 60 and len(done.stdout) < 20_000, (verbosity, took, len(done.stdout))


def test_the_ranges_come_from_the_read_that_saw_the_difference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#84's two CI-load reds (24 Dec) said "differing byte ranges" and named none: the digests were read first, the
    writer landed its last block, and a second pass for the ranges found the file already right. Here the writer
    lands right after the first full read of the file; the red must still name the range it saw, as zeros."""
    data = _seed(MiB)
    late = tmp_path / "late"
    late.write_bytes(data[:3 * CHUNK] + bytes(CHUNK) + data[4 * CHUNK:])
    real = same_bytes_module._chunks

    def chunks(side):
        yield from real(side)
        if side == late:
            late.write_bytes(data)  # the last block lands as soon as the compare has read the file once

    monkeypatch.setattr(same_bytes_module, "_chunks", chunks)
    with pytest.raises(AssertionError) as caught:
        same_bytes(late, data, "late")
    assert str(caught.value).endswith(f"differing byte ranges {3 * CHUNK}-{4 * CHUNK} (got reads zeros there)")
