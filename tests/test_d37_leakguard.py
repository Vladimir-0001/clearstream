"""Day 37 flake team: the leaked-transport guard (tests/leakguard.py; docs/CI.md "Day 37: the leaked-transport guard").

Each case runs a small inner pytest, so the leak and the unraisable it causes stay out of this worker."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

NAS = Path(__file__).resolve().parents[1]

# The shape of CI 5368's [dropped]: one test leaves a subprocess transport open when its loop closes; the next test's
# setup frees it (gc) and gets the unraisable "Event loop is closed". Here the child still runs when the loop closes
# (a child that has exited is not enough on 3.12: there wait() also waits for its pipes, and the transport closes). The
# child watcher's thread holds the transport until the child exits (1 s); the next test waits that out, then frees it.
LEAKY = '''
import asyncio
import gc
import time

import pytest

keep = []


def test_leaks():
    async def go():
        keep.append(await asyncio.create_subprocess_exec("sleep", "1", stdout=asyncio.subprocess.PIPE))
    asyncio.run(go())


@pytest.fixture
def frees_it():
    time.sleep(2)  # the child (sleep 1) exits and the watcher lets go of its transport
    keep.clear()
    gc.collect()


def test_next(frees_it):
    pass
'''
CLEAN = '''
import asyncio


def test_clean():
    async def go():
        proc = await asyncio.create_subprocess_exec("true", stdout=asyncio.subprocess.PIPE)
        await proc.communicate()
    asyncio.run(go())
'''
GUARD = '''
import pytest

from tests import leakguard

leakguard.install()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item):
    yield
    leakguard.report(item.nodeid)
'''


def inner(tmp_path: Path, source: str, *, guard: bool,
          artifact: Path | None = None) -> tuple[subprocess.CompletedProcess[str], Path]:
    (tmp_path / "pytest.ini").write_text("[pytest]\nfilterwarnings =\n    error::pytest.PytestUnraisableExceptionWarning\n")
    (tmp_path / "test_inner.py").write_text(source)
    if guard:
        (tmp_path / "conftest.py").write_text(GUARD)
    artifact = artifact or tmp_path / "leaked-transports.txt"
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(NAS), "CS_LEAKED_TRANSPORTS": str(artifact)}
    run = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "no:xdist", "-q",  # noqa: S603
                          "test_inner.py"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    return run, artifact


def test_without_the_guard_the_next_test_fails_at_setup(tmp_path: Path) -> None:
    # Before: the [dropped] failure, reproduced. The leaker passes; the innocent next test errors.
    run, artifact = inner(tmp_path, LEAKY, guard=False)
    out = run.stdout + run.stderr
    assert run.returncode != 0, out
    assert "1 passed" in out and "1 error" in out, out
    # Read why (the lead): the error is the leak's, not a setup gap. It is the unraisable at the innocent test's setup,
    # raised by the transport's __del__ closing its pipe through the closed loop: CI 5368's chain.
    assert "ERROR at setup of test_next" in out, out
    assert "PytestUnraisableExceptionWarning" in out and "BaseSubprocessTransport.__del__" in out, out
    assert "proto.pipe.close()" in out and "RuntimeError: Event loop is closed" in out, out
    assert not artifact.exists()


def test_a_leak_is_named_and_closed_and_the_next_test_passes(tmp_path: Path) -> None:
    run, artifact = inner(tmp_path, LEAKY, guard=True)
    out = run.stdout + run.stderr
    assert run.returncode == 0, out  # not failed (the lead, day 37): named, not yet a failure
    assert "Event loop is closed" not in out, out
    assert "2 passed" in out, out
    lines = artifact.read_text().splitlines()
    assert len(lines) == 1, lines
    assert lines[0].startswith("LEAKED-TRANSPORT test_inner.py::test_leaks pid="), lines
    assert lines[0].endswith(" cmd=sleep 1"), lines
    assert lines[0] in out  # on stderr too, for a local run


def test_a_clean_test_gives_no_line(tmp_path: Path) -> None:
    run, artifact = inner(tmp_path, CLEAN, guard=True)
    out = run.stdout + run.stderr
    assert run.returncode == 0, out
    assert "LEAKED-TRANSPORT" not in out, out
    assert not artifact.exists()


def test_the_suite_installs_the_guard() -> None:
    # The root conftest wires it: every test in the suite is checked, and CI's run.sh names the artifact.
    import asyncio.base_subprocess as base_subprocess

    from tests import leakguard
    assert base_subprocess.BaseSubprocessTransport.__init__ is leakguard._tracked_init
    assert 'CS_LEAKED_TRANSPORTS="$out/leaked-transports.txt"' in (NAS / "scripts/ci/run.sh").read_text()


def test_an_unwritable_leak_file_never_fails_the_test(tmp_path: Path) -> None:
    # #546 review: the record is a copy; a folder that's gone (or a full disk) must not turn a leak into a failure.
    run, artifact = inner(tmp_path, LEAKY, guard=True, artifact=tmp_path / "gone" / "leaked-transports.txt")
    out = run.stdout + run.stderr
    assert run.returncode == 0 and "2 passed" in out, out
    assert "LEAKED-TRANSPORT test_inner.py::test_leaks pid=" in out, out
    assert not artifact.exists()


def test_the_flake_reruns_leave_the_printed_leak_file_alone() -> None:
    # #546 review: the leak lines are printed before flakes.py reruns the failures; the reruns must not add lines
    # that nothing prints (docs/CI.md: reruns aren't covered).
    run_sh = (NAS / "scripts/ci/run.sh").read_text()
    assert 'env -u CS_LEAKED_TRANSPORTS "$venv/bin/python" scripts/ci/flakes.py' in run_sh
    assert run_sh.index("Leaked transports (") < run_sh.index("scripts/ci/flakes.py \"$out/junit.xml\"")
