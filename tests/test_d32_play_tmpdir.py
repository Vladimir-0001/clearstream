"""Day 32 (docs/KNOWN-FLAKES.md, `test_fuzz_ci[qbit-answers]`): ``play.main`` puts a long or disk-backed TMPDIR on a
short /dev/shm folder for the browser's profile, and gave it back never. A test that ran it in-process left its pytest
worker's TMPDIR there, and the fuzzer's mkdtemp on the same worker found "database or disk is full (free MiB: 0)" in CI's
64 MB /dev/shm (five runs on 2026-12-05; the harness's own diagnostic named the folder)."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

# play is the kit's module: test_sandbox_d13 puts scripts/sandbox on the path and imports it
try:
    from tests.test_sandbox_d13 import _main, no_launch, play  # noqa: F401 - no_launch: the fixture, main up to the browser
except ImportError:  # public export: private test tooling, see private_only.txt
    _main = no_launch = play = None


@pytest.mark.usefixtures("no_launch")
def test_a_run_gives_the_temp_folder_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    long = tmp_path / ("x" * 70)  # over the 60 bytes a profile socket can take: the short folder is used
    long.mkdir()
    monkeypatch.setenv("TMPDIR", str(long))
    monkeypatch.setattr(tempfile, "tempdir", None)
    inside: list[str] = []
    stub = play.launch_and_watch
    monkeypatch.setattr(play, "launch_and_watch", lambda *a: inside.append(os.environ["TMPDIR"]) or stub(*a))
    assert _main(tmp_path) == 0
    assert inside and Path(inside[0]).name.startswith("sbx-play-"), "the browser's profile is on the short folder"
    assert os.environ["TMPDIR"] == str(long), "and after the run the temp folder is the caller's again"
    assert tempfile.tempdir is None and tempfile.gettempdir() == str(long)
    assert not Path(inside[0]).exists()
