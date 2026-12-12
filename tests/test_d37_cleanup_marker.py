"""Day 37 (the lead, after the g519a incident): Clean up removes only folders their creator marked as its own
(helper.CLEAN_MARKER), never by a name alone; never one with a live lock or an open handle in it; never one younger
than its age floor (docs/SELF-HEALING.md "Clean up removes only marked folders").

Every folder here is in the test's own tmp_path (the ``disk`` fixture redirects SHM, SBX_ROOT and the keep files, and
clean_roots_refusal refuses anything else under pytest). Run in the py3.12 container only.
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
from typing import Any

import pytest

from tests.test_d30_host_helper import HELPER_PATH, Clock, helper
from tests.test_d31_self_heal import DiskRunner, _aged, _made

ROOT = HELPER_PATH.parents[2]


@pytest.fixture
def disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    shm = tmp_path / "shm"
    (shm / "clearstream-sbx-1000").mkdir(parents=True)
    monkeypatch.setattr(helper, "SHM", shm)
    monkeypatch.setattr(helper, "SBX_ROOT", shm / "clearstream-sbx-1000")
    monkeypatch.setattr(helper, "KEEP_IMAGES", tmp_path / "keep-images.txt")
    monkeypatch.setattr(helper, "KEEP_DIR", tmp_path / "keep-images.d")
    assert helper.clean_roots_refusal() is None
    clock = Clock()
    host = helper.Host(DiskRunner(), helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)
    return shm, host, clock


def _planned(host: Any) -> list[str]:
    return sorted(p.name for p, _ in host._stale_folders())


def test_a_look_alike_without_the_marker_is_kept(disk: Any) -> None:
    """Fails before: a stale folder of a known name was removed whoever made it (a gate sandbox's, a team's scratch)."""
    shm, host, clock = disk
    for path in (shm / "clearstream-promises-20261201T010101", shm / "cs-sheet-browser-AbCdEf",
                 shm / "clearstream-sbx-1000" / "g519a"):
        _aged(_made(path, marked=False), 30, clock)
    assert _planned(host) == []
    ok, why = host.clean_up()
    assert ok and why.startswith("freed about 0.0 GB: 0 old test folders"), why
    assert all(p.exists() for p in (shm / "clearstream-promises-20261201T010101", shm / "cs-sheet-browser-AbCdEf",
                                    shm / "clearstream-sbx-1000" / "g519a"))


def test_a_marked_folder_is_removed(disk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    box = _made(shm / "clearstream-sbx-1000" / "oldbox")
    _aged(gate, 3, clock)
    _aged(box, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)  # this process's own handles on tmp_path aren't the point here
    assert _planned(host) == ["clearstream-promises-20261201T010101", "oldbox"]
    ok, why = host.clean_up()
    assert ok and not gate.exists() and not box.exists(), why


@pytest.mark.parametrize("how", ["flock", "posix"])
def test_a_marked_folder_with_a_live_lock_is_kept(disk: Any, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """Fails before: nothing looked at locks. Busy paths are switched off here, so only the lock can keep it."""
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(gate, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    fd = os.open(gate / "evidence.txt", os.O_RDWR)
    try:
        if how == "flock":
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert _planned(host) == []
        host.clean_up()
        assert (gate / "evidence.txt").exists()
    finally:
        os.close(fd)
    assert _planned(host) == ["clearstream-promises-20261201T010101"]  # the lock gone: the folder may go


def test_a_marked_folder_with_an_open_handle_is_kept(disk: Any) -> None:
    """Fails before: only working folders counted. The real /proc read: this process holds a file in it open."""
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(gate, 3, clock)
    with open(gate / "evidence.txt", "rb"):
        assert _planned(host) == []
        host.clean_up()
        assert gate.exists()


def test_the_age_floor_holds_for_a_marked_folder(disk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(gate, 1.5, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    assert _planned(host) == []
    _aged(gate, helper.STALE_DAYS + 0.1, clock)
    assert _planned(host) == ["clearstream-promises-20261201T010101"]


@pytest.mark.parametrize("marker", ["link", "folder", "fifo"])
def test_only_a_regular_marker_file_counts(disk: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                          marker: str) -> None:
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101", marked=False)
    mark = gate / helper.CLEAN_MARKER
    if marker == "link":
        (tmp_path / "real-marker").write_text("")
        mark.symlink_to(tmp_path / "real-marker")
    elif marker == "folder":
        mark.mkdir()
    else:
        os.mkfifo(mark)
    _aged(gate, 30, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    assert _planned(host) == []


def test_a_loose_file_is_never_removed(disk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: *pytest*.txt and *-node*.txt in /dev/shm went by name. A file can carry no marker."""
    shm, host, clock = disk
    files = [_made(shm / name, folder=False) for name in ("t3-xyz-pytest.txt", "team-node-out.txt")]
    for f in files:
        _aged(f, 30, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    assert _planned(host) == []
    host.clean_up()
    assert all(f.exists() for f in files)


def test_unreadable_locks_mean_no_folder_goes(disk: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(gate, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    monkeypatch.setattr(helper, "LOCKS_FILE", str(tmp_path / "no-such-locks"))
    assert host._locked_inodes() is None
    assert _planned(host) == []
    host.clean_up()
    assert gate.exists()


def test_the_locks_list_is_read_held_locks_only(disk: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, host, _ = disk
    locks = tmp_path / "locks"
    locks.write_text("1: FLOCK  ADVISORY  WRITE 4242 00:2f:123456 0 EOF\n"
                     "1: -> FLOCK  ADVISORY  WRITE 4343 00:2f:777 0 EOF\n"
                     "2: POSIX  ADVISORY  READ 99 fd:01:42 0 EOF\n"
                     "3: OFDLCK ADVISORY  WRITE -1 103:02:9 0 EOF\n")
    monkeypatch.setattr(helper, "LOCKS_FILE", str(locks))
    assert host._locked_inodes() == {(0, 0x2F, 123456), (0xFD, 1, 42), (0x103, 2, 9)}


def test_the_creators_write_the_marker() -> None:
    """The three makers of the folders Clean up looks at mark them: the sandbox kit (each data folder), the gate's
    default evidence folder (never a given --out) and the test browser's profile."""
    sandbox = (ROOT / "scripts/sandbox/sandbox.sh").read_text()
    # written first, before anything else goes in (the lead): right after the folder, before its subfolders; naming
    # the folder (m2) and renamed in whole
    write = """stat -c '%d:%i' "$dir" > "$dir/.clearstream-cleanable.new"\n"""
    made, mark = sandbox.index('install -d -m 700 "$dir"\n'), sandbox.index(write)
    assert made < mark < sandbox.index('"$dir/config"') and mark < sandbox.index('"$dir/catalog"')
    assert 'mv -fT "$dir/.clearstream-cleanable.new" "$dir/.clearstream-cleanable"' in sandbox
    promises = (ROOT / "scripts/sandbox/promises.py").read_text()
    assert "chosen = not a.out" in promises and 'write_text(f"{made.st_dev}:{made.st_ino}")' in promises
    assert 'os.replace(Path(a.out) / ".clearstream-cleanable.new", Path(a.out) / ".clearstream-cleanable")' in promises
    browser = (ROOT / "tests/sheet_browser.js").read_text()
    assert "`${made.dev}:${made.ino}`" in browser and "path.join(profile, '.clearstream-cleanable')" in browser
    assert helper.CLEAN_MARKER == ".clearstream-cleanable"


@pytest.mark.parametrize("path_check", ["on", "bypassed"])
def test_a_root_swapped_for_a_link_after_the_plan_removes_nothing(disk: Any, monkeypatch: pytest.MonkeyPatch,
                                                                 tmp_path: Path, path_check: str) -> None:
    """#545 review Minor 1. Fails before: SBX_ROOT moved aside and replaced by a link to it after the plan; the entry
    check resolved both sides through the link, so it held, and rmtree went through the link. Now neither the path
    check nor (with it bypassed) the removal, which opens the root with O_NOFOLLOW and compares it, goes through."""
    shm, host, clock = disk
    box = _made(shm / "clearstream-sbx-1000" / "oldbox")
    _aged(box, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    real_plan = host._stale_plan
    moved = tmp_path / "moved-root"

    def plan() -> Any:
        planned = real_plan()
        assert [p.name for p, *_ in planned] == ["oldbox"]
        (shm / "clearstream-sbx-1000").rename(moved)
        (shm / "clearstream-sbx-1000").symlink_to(moved)
        return planned

    monkeypatch.setattr(host, "_stale_plan", plan)
    if path_check == "bypassed":
        monkeypatch.setattr(helper, "entry_in_clean_roots", lambda path: True)
    host.clean_up()
    assert (moved / "oldbox" / "evidence.txt").exists()


def test_removal_never_follows_a_link_inside_the_folder(disk: Any, monkeypatch: pytest.MonkeyPatch,
                                                         tmp_path: Path) -> None:
    shm, host, clock = disk
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    (theirs / "keep.txt").write_text("not Clean up's")
    gate = _made(shm / "clearstream-promises-20261201T010101")
    (gate / "sub").mkdir()
    (gate / "sub" / "to-theirs").symlink_to(theirs)
    _aged(gate, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    ok, why = host.clean_up()
    assert ok and not gate.exists() and (theirs / "keep.txt").exists(), why


def test_a_test_that_hands_clean_up_the_real_docker_is_refused(disk: Any, monkeypatch: pytest.MonkeyPatch,
                                                               tmp_path: Path) -> None:
    """#545 review Minor 3: folders redirected but Host built with the real Runner: no docker rmi or prune runs."""
    shm, _, clock = disk
    calls: list[list[str]] = []
    monkeypatch.setattr(helper.subprocess, "run", lambda argv, *a, **k: calls.append(argv))
    gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(gate, 3, clock)
    host = helper.Host(helper.Runner(), helper.Store(tmp_path / "state2"), clock=clock.wall,
                       monotonic=clock.monotonic)
    ok, why = host.clean_up()
    assert not ok and why == "not cleaning up: a test gave it the real Docker", why
    assert calls == [] and gate.exists()


def test_pytest_counts_as_a_test_without_its_env_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    """#545 review Minor 2: collection, a subprocess with a clean env, an ad-hoc script that imports pytest."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert helper.under_test()
    assert helper.clean_roots_refusal() is not None  # the module's defaults, /dev/shm: refused even so


def test_the_plan_command_lists_only_marked_folders_and_changes_nothing(disk: Any,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """`clearstream_helper.py clean-up-plan`: the desk's production check before lifting its hold."""
    shm, host, clock = disk
    marked = _made(shm / "clearstream-promises-20261201T010101")
    plain = _made(shm / "clearstream-promises-20261201T020202", marked=False)
    for path in (marked, plain):
        _aged(path, 3, clock)
    monkeypatch.setattr(helper.Host, "_busy_paths", lambda self: [])
    found = helper.clean_up_plan(host)
    assert [(f["path"], f["marked"]) for f in found["folders"]] == [(str(marked), True)]
    assert not [c for c in host.runner.calls if c[:2] in (["docker", "rmi"], ["docker", "builder"])]
    assert marked.exists() and plain.exists()
    assert found["refused_commands"] == []  # the plan asked Docker for reads only


# ------------------------------------------------------------------ the desk's marker review (8c615f2d): M1, m1-m4, nits
def _other_device(monkeypatch: pytest.MonkeyPatch, call: str, target: Path) -> None:
    """os.<call> reports ``target`` on another device, as a mount point inside the folder would read."""
    real = getattr(os, call)
    ino = os.lstat(target).st_ino

    def fake(*a: Any, **k: Any) -> os.stat_result:
        st = real(*a, **k)
        if st.st_ino != ino:
            return st
        fields = list(st[:10])
        fields[2] = st.st_dev + 1  # st_dev
        return os.stat_result(fields)

    monkeypatch.setattr(os, call, fake)


def test_m1_a_folder_with_a_mount_inside_is_never_planned(disk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: _walk never compared devices, so a bind or FUSE mount inside a marked folder was walked into."""
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    (gate / "mounted").mkdir()
    _aged(gate, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    _other_device(monkeypatch, "lstat", gate / "mounted")
    assert _planned(host) == []


def test_m1_removal_stops_at_another_device(disk: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails before: remove_folder_at removed through a mount inside the folder (the desk reproduced it)."""
    shm, _, _ = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    (gate / "mounted").mkdir()
    (gate / "mounted" / "theirs.txt").write_text("on another drive")
    _other_device(monkeypatch, "fstat", gate / "mounted")
    parent = os.open(shm, helper.DIR_NOFOLLOW)
    try:
        with pytest.raises(OSError) as raised:
            helper.remove_folder_at(parent, gate.name)
    finally:
        os.close(parent)
    assert raised.value.errno == helper.errno.EXDEV
    assert (gate / "mounted" / "theirs.txt").exists()


def test_m1_a_real_bind_mount_inside_is_kept(disk: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The kernel's own mount, where the test may mount (root with CAP_SYS_ADMIN); skipped elsewhere. #547 review M1:
    the bind is from the SAME filesystem (both under tmp_path), so st_dev can't tell it; only the mount table can."""
    import shutil
    import subprocess

    shm, host, clock = disk
    theirs = tmp_path / "theirs-drive"
    theirs.mkdir()
    (theirs / "film.mkv").write_text("not Clean up's")
    gate = _made(shm / "clearstream-promises-20261201T010101")
    (gate / "mounted").mkdir()
    mount, umount = shutil.which("mount"), shutil.which("umount")
    if not (mount and umount) or subprocess.run(  # noqa: S603 - the test's own folders
            [mount, "--bind", str(theirs), str(gate / "mounted")], capture_output=True, check=False).returncode != 0:
        pytest.skip("mounts aren't allowed here")
    try:
        _aged(gate, 3, clock)
        monkeypatch.setattr(host, "_busy_paths", list)
        assert _planned(host) == []
        host.clean_up()
        assert (theirs / "film.mkv").exists()
    finally:
        subprocess.run([umount, str(gate / "mounted")], check=False)  # noqa: S603


@pytest.mark.parametrize("swap", ["another folder", "marker gone"])
def test_m1_a_folder_swapped_after_the_last_check_is_kept(disk: Any, monkeypatch: pytest.MonkeyPatch,
                                                          swap: str) -> None:
    """Desk's m1. Fails before: the dev/inode check used lstat, the open after it wasn't tied to it, and a folder
    swapped in between (or one whose marker went) was removed. Now the opened folder itself is compared."""
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(gate, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    real_remove = helper.remove_folder_at

    def swapped(fd: int, name: str, **kw: Any) -> None:
        if swap == "another folder":
            (shm / name).rename(shm / "moved-aside")
            _made(shm / name)  # marked, but not the folder that was checked
        else:
            (shm / name / helper.CLEAN_MARKER).unlink()
        real_remove(fd, name, **kw)

    monkeypatch.setattr(helper, "remove_folder_at", swapped)
    ok, why = host.clean_up()
    assert (gate / "evidence.txt").exists(), why  # the swapped-in folder, or the one whose marker went
    assert why.startswith("freed about 0.0 GB: 0 old test folders"), why  # removed ones, not the plan's count


def test_m2_a_hard_linked_marker_does_not_count(disk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Desk's m2 (cp -al of a marked folder): a marker with a second name is not the creator's own."""
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    copy = shm / "clearstream-promises-20261201T020202"
    copy.mkdir()
    os.link(gate / helper.CLEAN_MARKER, copy / helper.CLEAN_MARKER)
    for path in (gate, copy):
        _aged(path, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    assert _planned(host) == []


def test_m3_an_unreadable_folder_inside_keeps_the_whole_folder(disk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Desk's m3. Fails before: os.walk skipped an unreadable subfolder, so the folder was planned and half removed.
    (The test runs as root, where a 0700 folder reads anyway, so the read error is made.)"""
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    (gate / "private").mkdir()
    _aged(gate, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    real = os.scandir

    def scandir(path: Any = ".") -> Any:
        if isinstance(path, str | Path) and Path(path) == gate / "private":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert _planned(host) == []


def test_m4_a_very_deep_folder_is_kept_and_never_recurses(disk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Desk's m4. Fails before: removal recursed once per level (RecursionError on a very deep tree)."""
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    deep = gate
    for _ in range(helper.MAX_DEPTH + 2):
        deep = deep / "d"
    deep.mkdir(parents=True)
    _aged(gate, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    assert _planned(host) == []
    parent = os.open(shm, helper.DIR_NOFOLLOW)
    try:
        with pytest.raises(OSError) as raised:
            helper.remove_folder_at(parent, gate.name)
    finally:
        os.close(parent)
    assert raised.value.errno == helper.errno.ELOOP
    assert deep.exists()


def test_removal_is_iterative_and_complete_under_the_depth_cap(disk: Any) -> None:
    shm, _, _ = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    deep = gate
    for i in range(helper.MAX_DEPTH - 2):
        deep = deep / f"d{i}"
    deep.mkdir(parents=True)
    (deep / "leaf.txt").write_text("x")
    (gate / "a-link").symlink_to(gate / "evidence.txt")
    st = os.lstat(gate)
    parent = os.open(shm, helper.DIR_NOFOLLOW)
    try:
        helper.remove_folder_at(parent, gate.name, expect=(st.st_dev, st.st_ino))
    finally:
        os.close(parent)
    assert not gate.exists()


def test_the_plan_commands_stdout_is_json_with_a_connector_action_loaded(disk: Any, tmp_path: Path,
                                                                         monkeypatch: pytest.MonkeyPatch,
                                                                         capsys: pytest.CaptureFixture[str]) -> None:
    """Marker review nits: "connector actions: ..." went to stdout and broke the plan's JSON; "marked" is Clean up's
    own check; the plan says a press also prunes build cache."""
    import json

    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(gate, 3, clock)
    monkeypatch.setattr(helper.Host, "_busy_paths", lambda self: [])
    monkeypatch.setattr(helper, "load_connector_actions", lambda: ["connector-x"])

    class Built(helper.Host):
        def __init__(self) -> None:
            super().__init__(DiskRunner(), helper.Store(tmp_path / "state3"), clock=clock.wall,
                             monotonic=clock.monotonic)

    monkeypatch.setattr(helper, "Host", Built)
    assert helper.main(["clean-up-plan"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert [(f["path"], f["marked"]) for f in plan["folders"]] == [(str(gate), True)]
    assert plan["build_cache"] is True and gate.exists()


def test_the_plan_and_the_result_list_what_is_left_alone_and_why(disk: Any, monkeypatch: pytest.MonkeyPatch,
                                                                 tmp_path: Path) -> None:
    """The lead: every entry of Clean up's kinds by name that it never removes, with why, so a production dry run shows
    exactly what is there. A paused gate sandbox (no container between runs) is listed too, never removed."""
    shm, host, clock = disk
    plain = _made(shm / "clearstream-promises-20261201T010101", marked=False)
    paused = _made(shm / "clearstream-sbx-1000" / "g519a", marked=False)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (shm / "cs-sheet-browser-AbCdEf").symlink_to(elsewhere)
    ours = _made(shm / "clearstream-promises-20261201T020202")
    for path in (plain, paused, ours):
        _aged(path, 3, clock)
    monkeypatch.setattr(helper.Host, "_busy_paths", lambda self: [])
    plan = helper.clean_up_plan(host)
    assert sorted((e["path"], e["why"]) for e in plan["left_alone"]) == sorted([
        (str(plain), "not marked"), (str(paused), "not marked"), (str(shm / "cs-sheet-browser-AbCdEf"), "a link")])
    assert [f["path"] for f in plan["folders"]] == [str(ours)]
    ok, why = host.clean_up()
    assert ok and why.startswith("freed about 0.0 GB: 1 old test folders"), why
    assert why.endswith("; 3 left alone (not Clean up's)"), why
    assert plain.exists() and paused.exists() and elsewhere.exists() and not ours.exists()


@pytest.mark.parametrize("how", ["copied (cp -a)", "another folder's", "empty"])
def test_m2_a_marker_naming_another_folder_does_not_count(disk: Any, monkeypatch: pytest.MonkeyPatch,
                                                          how: str) -> None:
    """The lead (m2): the marker names its own folder ("<st_dev>:<st_ino>"). Fails before: a copy of a marked folder
    (cp -a, rsync -a) carried a marker that counted."""
    import shutil

    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    other = shm / "clearstream-promises-20261201T020202"
    if how == "copied (cp -a)":
        shutil.copytree(gate, other, symlinks=True)
    else:
        _made(other, marked=False)
        (other / helper.CLEAN_MARKER).write_text(helper.marker_text(os.stat(gate)) if how == "another folder's" else "")
    for path in (gate, other):
        _aged(path, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    assert _planned(host) == ["clearstream-promises-20261201T010101"]  # the original only


def test_the_promises_gate_writes_a_marker_that_counts(tmp_path: Path) -> None:
    """The creators' marker is what the helper accepts: the same text from the folder's own device and inode."""
    folder = tmp_path / "clearstream-promises-20261201T010101"
    folder.mkdir()
    made = os.stat(folder)
    (folder / helper.CLEAN_MARKER).write_text(f"{made.st_dev}:{made.st_ino}")  # as promises.py writes it
    assert helper.Host._marked(folder, os.lstat(folder))


# ------------------------------------------------------------------ #547 round 3 (the desk's review 41fab3ce)
def _mounts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *points: Path | str) -> Path:
    """A fake /proc/self/mountinfo with ``points`` as mount points (escaped as the kernel does), after "/" and /proc."""
    def esc(p: Path | str) -> str:
        return str(p).replace("\\", "\\134").replace(" ", "\\040").replace("\t", "\\011")

    lines = ["22 1 8:2 / / rw,relatime shared:1 - ext4 /dev/sda2 rw", "23 22 0:5 / /proc rw - proc proc rw"]
    lines += [f"{40 + i} 22 8:2 /theirs {esc(p)} rw,relatime shared:1 - ext4 /dev/sda2 rw" for i, p in enumerate(points)]
    table = tmp_path / "mountinfo"
    table.write_text("\n".join(lines) + "\n")
    monkeypatch.setattr(helper, "MOUNTINFO", str(table))
    return table


def test_r3_the_mount_table_is_read_with_its_escapes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _mounts(monkeypatch, tmp_path, "/dev/shm/a gate/my drive", "/mnt/tab\there")
    assert helper.mount_points() == ["/", "/proc", "/dev/shm/a gate/my drive", "/mnt/tab\there"]
    assert helper.mounted_inside("/dev/shm/a gate", helper.mount_points())
    assert not helper.mounted_inside("/dev/shm/a", helper.mount_points())  # a name that only starts the same
    monkeypatch.setattr(helper, "MOUNTINFO", str(tmp_path / "missing"))
    assert helper.mount_points() is None


@pytest.mark.parametrize("where", ["inside", "the folder itself", "deep inside, with a space"])
def test_r3_m1_a_mount_from_the_same_filesystem_is_kept(disk: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                         where: str) -> None:
    """#547 review M1, without privileges. Fails before: a bind mount from the same filesystem has the same st_dev, so
    the device check walked into it and Clean up removed what it showed (another drive's films)."""
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    (gate / "a b" / "mounted").mkdir(parents=True)
    (gate / "a b" / "mounted" / "film.mkv").write_text("not Clean up's")
    sibling = _made(shm / "clearstream-promises-20261201T0101012")  # its name starts with the gate's: not inside
    _aged(gate, 3, clock)
    _aged(sibling, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    point = {"inside": gate / "a b", "the folder itself": gate, "deep inside, with a space": gate / "a b" / "mounted"}
    _mounts(monkeypatch, tmp_path, point[where])
    assert _planned(host) == [sibling.name]
    host.clean_up()
    assert (gate / "a b" / "mounted" / "film.mkv").exists() and not sibling.exists()


def test_r3_an_unreadable_mount_table_means_no_folder_goes(disk: Any, monkeypatch: pytest.MonkeyPatch,
                                                            tmp_path: Path) -> None:
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(gate, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    monkeypatch.setattr(helper, "MOUNTINFO", str(tmp_path / "missing"))
    assert _planned(host) == []
    host.clean_up()
    assert gate.exists()


def test_r3_a_mount_made_after_the_plan_is_seen_before_the_removal(disk: Any, monkeypatch: pytest.MonkeyPatch,
                                                                    tmp_path: Path) -> None:
    """The table is read again for each folder, the moment before it goes."""
    shm, host, clock = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    (gate / "mounted").mkdir()
    _aged(gate, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", list)
    _mounts(monkeypatch, tmp_path)
    planned = host._stale_plan()
    assert [p.name for p, *_ in planned] == [gate.name]
    _mounts(monkeypatch, tmp_path, gate / "mounted")
    monkeypatch.setattr(host, "_stale_plan", lambda: planned)
    host.clean_up()
    assert gate.exists()


class _MarkerFirstScan:
    """os.scandir with the marker listed last (removal pops from the end, so it would be the first to go)."""

    def __init__(self, real: Any, target: Any) -> None:
        with real(target) as found:
            self.entries = sorted(found, key=lambda e: e.name == helper.CLEAN_MARKER)

    def __enter__(self) -> list[Any]:
        return self.entries

    def __exit__(self, *_: Any) -> None:
        return None

    def __iter__(self) -> Any:
        return iter(self.entries)


def test_r3_a_removal_that_stops_part_way_keeps_the_marker(disk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """#547 review nit 2. Fails before: the marker could go first, and a removal stopped part-way left a folder that
    then read "not marked" (left alone for good, a hand tidy's job)."""
    shm, _, _ = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    (gate / "mounted").mkdir()
    (gate / "mounted" / "theirs.txt").write_text("on another drive")
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda target: _MarkerFirstScan(real, target))
    _other_device(monkeypatch, "fstat", gate / "mounted")
    parent = os.open(shm, helper.DIR_NOFOLLOW)
    try:
        with pytest.raises(OSError):
            helper.remove_folder_at(parent, gate.name)
    finally:
        os.close(parent)
    assert (gate / helper.CLEAN_MARKER).exists() and (gate / "mounted" / "theirs.txt").exists()


def test_r3_the_plan_commands_stdout_is_json_with_log_lines_and_on_an_error(disk: Any, tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch,
                                                                            capsys: pytest.CaptureFixture[str]) -> None:
    """#547 review nit 1. Fails before: a log line during the plan went to stdout, and an error printed a traceback
    with no JSON at all."""
    import json

    class Built(helper.Host):
        def __init__(self) -> None:
            super().__init__(DiskRunner(), helper.Store(tmp_path / "state4"))

    monkeypatch.setattr(helper, "Host", Built)
    monkeypatch.setattr(helper, "load_connector_actions", list)  # main() would merge the real file into ACTIONS

    def chatty(host: Any) -> dict[str, Any]:
        helper.log("clean-up: a line for the journal")
        return {"folders": []}

    monkeypatch.setattr(helper, "clean_up_plan", chatty)
    assert helper.main(["clean-up-plan"]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == {"folders": []} and "a line for the journal" in out.err

    def broken(host: Any) -> dict[str, Any]:
        raise PermissionError("no /proc/locks")

    monkeypatch.setattr(helper, "clean_up_plan", broken)
    assert helper.main(["clean-up-plan"]) == 1
    out = capsys.readouterr()
    assert json.loads(out.out) == {"error": "PermissionError"} and "no /proc/locks" in out.err


def test_r3_a_plan_run_logs_to_stderr_from_the_start(monkeypatch: pytest.MonkeyPatch,
                                                     capsys: pytest.CaptureFixture[str]) -> None:
    """An import-time log line (before main's redirect) goes to stderr when the command is clean-up-plan."""
    monkeypatch.setattr(helper, "_PLAN_RUN", True)
    helper.log("connector actions: x")
    out = capsys.readouterr()
    assert out.out == "" and "connector actions: x" in out.err


def _remove(shm: Path, name: str) -> OSError:
    parent = os.open(shm, helper.DIR_NOFOLLOW)
    try:
        with pytest.raises(OSError) as raised:
            helper.remove_folder_at(parent, name)
    finally:
        os.close(parent)
    return raised.value


def test_r3_lead_a_folder_on_another_mount_id_stops_the_removal(disk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The lead (#547 round 3): during the walk, each folder opened is compared by mount id with the top folder's, so
    a same-filesystem bind mount the mount table missed (made after it was read) still stops it."""
    shm, _, _ = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    (gate / "mounted").mkdir()
    (gate / "mounted" / "theirs.txt").write_text("on another drive")
    ino, real = os.lstat(gate / "mounted").st_ino, helper.mnt_id
    monkeypatch.setattr(helper, "mnt_id", lambda fd: 999 if os.fstat(fd).st_ino == ino else real(fd))
    assert _remove(shm, gate.name).errno == helper.errno.EXDEV
    assert (gate / "mounted" / "theirs.txt").exists()


def test_r3_lead_a_file_that_is_a_mount_point_stops_the_removal(disk: Any, monkeypatch: pytest.MonkeyPatch,
                                                                tmp_path: Path) -> None:
    shm, _, _ = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    (gate / "film.mkv").write_text("a file bind-mounted from another place")
    _mounts(monkeypatch, tmp_path, os.path.realpath(gate / "film.mkv"))
    assert _remove(shm, gate.name).errno == helper.errno.EXDEV
    assert (gate / "film.mkv").exists() and (gate / helper.CLEAN_MARKER).exists()


@pytest.mark.parametrize("unreadable", ["mount id", "mount table"])
def test_r3_lead_an_unreadable_mount_id_or_table_removes_nothing(disk: Any, monkeypatch: pytest.MonkeyPatch,
                                                                 tmp_path: Path, unreadable: str) -> None:
    shm, _, _ = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    monkeypatch.setattr(helper, "FDINFO" if unreadable == "mount id" else "MOUNTINFO", str(tmp_path / "missing"))
    assert _remove(shm, gate.name).errno == helper.errno.EPERM
    assert (gate / "evidence.txt").exists()


def test_r3_the_mount_id_is_read(tmp_path: Path) -> None:
    fd = os.open(tmp_path, helper.DIR_NOFOLLOW)
    try:
        assert isinstance(helper.mnt_id(fd), int)
    finally:
        os.close(fd)


def test_r3_lead_a_real_bind_mount_made_after_the_table_read_stops_the_removal(disk: Any, tmp_path: Path,
                                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """The kernel's own same-filesystem bind mount, with the mount table blinded (as if the mount came after it was
    read): only the walk's mount-id check can stop it. Runs where the test may mount (the py3.12 container with
    --cap-add SYS_ADMIN --security-opt apparmor=unconfined); skipped elsewhere."""
    import shutil
    import subprocess

    shm, _, _ = disk
    theirs = tmp_path / "theirs-drive"
    theirs.mkdir()
    (theirs / "film.mkv").write_text("not Clean up's")
    gate = _made(shm / "clearstream-promises-20261201T010101")
    (gate / "mounted").mkdir()
    mount, umount = shutil.which("mount"), shutil.which("umount")
    if not (mount and umount) or subprocess.run(  # noqa: S603 - the test's own folders
            [mount, "--bind", str(theirs), str(gate / "mounted")], capture_output=True, check=False).returncode != 0:
        pytest.skip("mounts aren't allowed here")
    try:
        assert os.stat(gate / "mounted").st_dev == os.stat(gate).st_dev  # the same filesystem: st_dev can't tell
        # raising=False: on a helper without mount_points the old removal runs, so the fail-before is behavioural
        monkeypatch.setattr(helper, "mount_points", lambda: ["/"], raising=False)
        assert _remove(shm, gate.name).errno == helper.errno.EXDEV
        assert (theirs / "film.mkv").exists()
    finally:
        subprocess.run([umount, str(gate / "mounted")], check=False)  # noqa: S603
