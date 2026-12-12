"""Day 37: Clean up fails closed (the g519a incident, 12-09 19:02Z: a draft test left the helper's SHM at its default
and emptied a live gate sandbox in the real /dev/shm; docs/SELF-HEALING.md "Clean up fails closed").

Every test here stubs rmtree, unlink and docker so that even a broken guard removes nothing: a removal attempt
raises instead. Run in the py3.12 container only (memory: helper tests touch real /dev/shm).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from tests.test_d30_host_helper import Clock, FakeRunner, helper
from tests.test_d31_self_heal import DiskRunner, _aged, _made


class _Removed(AssertionError):
    pass


@pytest.fixture
def no_removal(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """rmtree, unlink and `docker rmi`/prune all raise (not OSError, so Clean up can't swallow them)."""
    tried: list[str] = []

    def refuse(path: Any, *a: Any, **k: Any) -> None:
        tried.append(str(path))
        raise _Removed(f"Clean up tried to remove {path}")

    monkeypatch.setattr(helper.shutil, "rmtree", refuse)
    monkeypatch.setattr(Path, "unlink", refuse)
    monkeypatch.setattr(helper, "remove_folder_at", lambda fd, name, **kw: refuse(Path(os.readlink(f"/proc/self/fd/{fd}"),
                                                                                 name)))
    return tried


def _host(tmp_path: Path, runner: Any, clock: Clock) -> Any:
    return helper.Host(runner, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)


def test_a_test_that_forgets_to_redirect_the_folders_is_refused(tmp_path: Path, no_removal: list[str]) -> None:
    """The incident itself: plain FakeRunner (no containers, a 2027 clock: everything looks stale and orphaned), SHM
    and SBX_ROOT left at /dev/shm. Before, this cleaned the host's /dev/shm; now it removes nothing and says why."""
    assert Path("/dev/shm") == helper.SHM and helper.SBX_ROOT.parent == helper.SHM  # the module's defaults
    runner = FakeRunner()
    ok, why = _host(tmp_path, runner, Clock()).clean_up()
    assert not ok and why.startswith("not cleaning up: a test left /dev/shm outside its own folder"), why
    assert no_removal == []
    assert not [c for c in runner.calls if c[:2] in (["docker", "rmi"], ["docker", "builder"])]  # no image, no cache


@pytest.mark.parametrize("case", ["root", "relative", "empty", "link", "not a child", "outside any test folder"])
def test_a_hostile_or_empty_folder_is_refused_and_nothing_goes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                               no_removal: list[str], case: str) -> None:
    clock = Clock()
    shm = tmp_path / "shm"
    stale = _made(shm / "clearstream-promises-old")
    _aged(stale, 30, clock)
    outside = None
    if case == "root":
        roots = (Path("/"), Path("/") / "clearstream-sbx-1000")
    elif case == "relative":
        roots = (Path("shm"), Path("shm/clearstream-sbx-1000"))
    elif case == "empty":
        roots = (Path(), Path("clearstream-sbx-1000"))
    elif case == "link":
        link = tmp_path / "shm-link"
        link.symlink_to(shm)
        roots = (link, link / "clearstream-sbx-1000")
    elif case == "not a child":
        roots = (shm, tmp_path / "elsewhere" / "clearstream-sbx-1000")
    else:  # a real folder outside every pytest temp folder, made here and removed by its exact path below
        outside = Path(f"/var/tmp/clearstream-guard-test-{os.getpid()}")
        outside.mkdir(parents=True)
        _aged(_made(outside / "clearstream-promises-old"), 30, clock)
        roots = (outside, outside / "clearstream-sbx-1000")
    monkeypatch.setattr(helper, "SHM", roots[0])
    monkeypatch.setattr(helper, "SBX_ROOT", roots[1])
    monkeypatch.setattr(helper, "KEEP_IMAGES", tmp_path / "keep-images.txt")
    monkeypatch.setattr(helper, "KEEP_DIR", tmp_path / "keep-images.d")
    try:
        assert helper.clean_roots_refusal() is not None
        ok, why = _host(tmp_path, DiskRunner(), clock).clean_up()
        assert not ok and why.startswith("not cleaning up:"), why
        assert no_removal == []
        assert stale.exists() and (outside is None or (outside / "clearstream-promises-old").exists())
    finally:
        if outside is not None:
            monkeypatch.undo()  # the real rmtree back, for this one exact folder the test made
            shutil.rmtree(outside)


def test_redirected_folders_still_clean_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard costs nothing where the folders are a test's own (or production's real ones)."""
    clock = Clock()
    shm = tmp_path / "shm"
    (shm / "clearstream-sbx-1000").mkdir(parents=True)
    monkeypatch.setattr(helper, "SHM", shm)
    monkeypatch.setattr(helper, "SBX_ROOT", shm / "clearstream-sbx-1000")
    monkeypatch.setattr(helper, "KEEP_IMAGES", tmp_path / "keep-images.txt")
    monkeypatch.setattr(helper, "KEEP_DIR", tmp_path / "keep-images.d")
    stale = _made(shm / "clearstream-promises-old")
    _aged(stale, 30, clock)
    host = _host(tmp_path, DiskRunner(), clock)
    monkeypatch.setattr(host, "_busy_paths", lambda: [])
    assert helper.clean_roots_refusal() is None
    ok, why = host.clean_up()
    assert ok and not stale.exists(), why


def test_an_entry_counts_only_directly_in_a_root_by_its_real_folder(tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    shm = tmp_path / "shm"
    (shm / "clearstream-sbx-1000" / "g1").mkdir(parents=True)
    (tmp_path / "other").mkdir()
    (shm / "via-link").symlink_to(tmp_path / "other")
    monkeypatch.setattr(helper, "SHM", shm)
    monkeypatch.setattr(helper, "SBX_ROOT", shm / "clearstream-sbx-1000")
    assert helper.entry_in_clean_roots(shm / "clearstream-promises-x")
    assert helper.entry_in_clean_roots(shm / "clearstream-sbx-1000" / "g1")
    assert not helper.entry_in_clean_roots(shm / "clearstream-sbx-1000" / "g1" / "data")  # one level only
    assert not helper.entry_in_clean_roots(shm / "via-link" / "x")  # a link in between: its real folder is elsewhere
    assert not helper.entry_in_clean_roots(shm / "..")
    assert not helper.entry_in_clean_roots(tmp_path / "other" / "x")
