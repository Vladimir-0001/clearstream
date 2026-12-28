"""The test iPhone's three safety refusals (docs/IPHONE-APP.md "Safety checks"), proved without a phone.

1. No input unless, after a launch with a fresh random nonce, a page of this sandbox posted that nonce back (the
   sandbox's page reporter, sbx_reporter.py), and, before each input, the same Static process's page posted it again in
   the last 5 s, visible, from the one browser that answered the launch. Signed in or out alike.
2. Both tools take the lab lock (``iphone-control.py`` itself, not only its ``iphone`` wrapper, and ``iphone-inspect.sh``).
3. Only the pinned phone is driven; the pin file is outside Git and no output carries the phone's identifier.

pymobiledevice3, requests and Pillow are stubbed: these tests reach no USB and no network.
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import importlib.util
import json
import logging
import math
import os
import re
import stat
import subprocess
import sys
import time
import types
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

KIT = Path(__file__).resolve().parents[1] / "scripts" / "sandbox"
SCRIPT = KIT / "iphone-control.py"
SERIAL = "00008110-00TESTPHONE0001"  # not a real phone's
OTHER = "00008110-00OTHERPHONE002"
CLIENT = "192.0.2.10"  # TEST-NET-1
UA = "1a2b3c4d"  # a beat's browser: 8 hex of its User-Agent's hash
OTHER_UA = "9f8e7d6c"


class Clock:
    """The script's wall clock (its ``time`` module) and the time on every beat these tests write: still until a test
    moves it, so a slow, loaded machine never ages a beat between two lines of a test. Like the reporter, :func:`beat`
    rounds to the millisecond, so a beat written now may carry a time up to 0.5 ms after the guard's ``now``."""

    def __init__(self):
        # 0.6 ms past a whole millisecond: every beat :func:`beat` writes at ``now`` rounds to 0.4 ms after it, so each
        # test meets the reporter's rounding case, not only the runs that happen to land there.
        self.now = math.floor(time.time() * 1000) / 1000 + 0.0006

    def time(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds

    def __getattr__(self, name):
        return getattr(time, name)


CLOCK = None  # the running test's Clock (set by the ``ctl`` fixture)


def _stub(name: str) -> types.ModuleType:
    module = types.ModuleType(name)
    module.__getattr__ = lambda attr: type(attr, (), {})  # any name imported from it is a plain class
    return module


@pytest.fixture
def ctl(tmp_path, monkeypatch):
    """The script loaded with HOME in the test's folder (so its lab, lock and scratch are the test's own), on a
    :class:`Clock` shared with the beats."""
    global CLOCK
    monkeypatch.setenv("HOME", str(tmp_path))
    names = set(re.findall(r"^from (pymobiledevice3[\w.]*) import", SCRIPT.read_text(), re.M))
    for name in sorted(names):
        parts = name.split(".")
        for i in range(1, len(parts) + 1):
            monkeypatch.setitem(sys.modules, ".".join(parts[:i]), _stub(".".join(parts[:i])))
    for name in ("requests", "PIL", "PIL.Image"):
        monkeypatch.setitem(sys.modules, name, _stub(name))
    sys.modules["PIL"].Image = sys.modules["PIL.Image"]
    spec = importlib.util.spec_from_file_location("iphone_control_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    real_sleep = asyncio.sleep

    async def no_wait(_seconds):
        await real_sleep(0)

    monkeypatch.setattr(mod.asyncio, "sleep", no_wait)
    CLOCK = Clock()
    monkeypatch.setattr(mod, "time", CLOCK)
    # A real run ends its process, which drops the lock; here each drive() closes what its run took.
    mod.held, real_hold = [], mod.hold

    def hold(*args, **kwargs):
        fd = real_hold(*args, **kwargs)
        mod.held.append(fd)
        return fd

    monkeypatch.setattr(mod, "hold", hold)
    assert tmp_path / ".local/share/static-iphone" == mod.LAB
    yield mod
    release(mod)
    CLOCK = None


def release(mod):
    for fd in mod.held:
        with contextlib.suppress(OSError):
            os.close(fd)
    mod.held.clear()


def drive(mod, command, *values):
    """One `iphone COMMAND ...` run, as its own process would be (the lock goes with it)."""
    try:
        return asyncio.run(mod.run(SimpleNamespace(command=command, values=list(values))))
    finally:
        release(mod)


def row(**overrides):
    base = {"ts": datetime.now(timezone.utc).isoformat(), "level": "INFO", "logger": "clearstream.access",
            "msg": "request", "request_id": "r1", "method": "GET", "route": "/api/auth/session", "status": 200,
            "duration_ms": 3, "client": CLIENT, "signed_in": True}
    return {**base, **overrides}


@pytest.fixture
def box(tmp_path):
    """A disposable sandbox as sandbox.sh makes it: fresh DB, fake media and releases, no real downloader."""
    root = tmp_path / "<private checkout>"
    (root / "data/logs").mkdir(parents=True)
    (root / "sandbox.json").write_text(json.dumps({"name": "sbx-test", "db": "fresh", "media": "fake",
                                                   "releases": "fake", "real_qbit": False}))
    (root / "data/logs/app.log").write_text("plain start-up line\n")
    (root / "reporter").mkdir(mode=0o700)
    return root


def nonce(root):
    path = root / "reporter/nonce"
    return path.read_text().strip() if path.exists() else ""


def beat(root, age=0.0, **overrides):
    """One line the sandbox's reporter writes for a page beat, with the nonce current now unless overridden."""
    base = {"t": round((CLOCK or time).time() - age, 3), "n": nonce(root), "p": "0123456789abcdef", "s": 0, "v": True, "ua": UA,
            "iphone": True}
    return {**base, **overrides}


def beats(root, *rows):
    with (root / "reporter/beats.log").open("a") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def log(root, *rows):
    with (root / "data/logs/app.log").open("a") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


class Apps:
    """ProcessControl's three calls. Each launch is a new process unless it resumes; the page it loads (or the one it
    keeps) posts one beat per entry of ``on_launch`` (overrides of :func:`beat`) to the sandbox's reporter."""

    def __init__(self, root, on_launch=(), pid=0):
        self.root, self.on_launch, self.pid, self.next = root, list(on_launch), pid, 100

    async def process_identifier_for_bundle_identifier(self, _bundle):
        return self.pid

    async def kill(self, _pid):
        self.pid = 0

    async def launch(self, _bundle, kill_existing=False):
        if not self.pid:
            self.next += 1
            self.pid = self.next
        beats(self.root, *[beat(self.root, **o) for o in self.on_launch])
        return self.pid


def refused(fn, *args):
    with pytest.raises(SystemExit) as caught:
        asyncio.run(fn(*args)) if asyncio.iscoroutinefunction(fn) else fn(*args)
    return str(caught.value.code)


# ----- 2. the lab lock

def test_the_lock_refuses_a_second_driver_and_accepts_the_wrappers_inherited_hold(ctl, tmp_path):
    lab = tmp_path / "lab"
    first = ctl.hold(lab, inherited=-1)
    try:
        assert "Another team is driving the iPhone" in refused(ctl.hold, lab, -1)
    finally:
        os.close(first)
    # The `iphone` wrapper's own open of the lock file, handed down on a descriptor: already held, so accepted.
    wrapper = os.open(lab / "control.lock", os.O_RDWR)
    try:
        fcntl.flock(wrapper, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert ctl.hold(lab, inherited=wrapper) == wrapper
        # Another open of the same file is not the wrapper's hold: refused while the wrapper drives.
        assert "Another team" in refused(ctl.hold, lab, -1)
    finally:
        os.close(wrapper)
    assert stat.S_IMODE((lab / "control.lock").stat().st_mode) == 0o600


def test_run_takes_the_lock_before_it_looks_for_a_phone(ctl, monkeypatch):
    ctl.LAB.mkdir(parents=True)
    held = os.open(ctl.LAB / "control.lock", os.O_RDWR | os.O_CREAT, 0o600)  # another team's run
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    looked = []

    async def devices():
        looked.append(1)
        return []

    monkeypatch.setattr(ctl, "list_devices", devices)
    try:
        assert "Another team" in refused(drive, ctl, "status")
    finally:
        os.close(held)
    assert not looked


def _inspect(tmp_path, *args, path=None):
    env = {"PATH": f"{path}:{os.environ['PATH']}" if path else os.environ["PATH"], "HOME": str(tmp_path),
           "SBX_DRY_RUN": "1", "IWDP_BIN": "/nonexistent"}
    return subprocess.run(["bash", str(KIT / "iphone-inspect.sh"), *args], env=env, capture_output=True,  # noqa: S603,S607
                          text=True, timeout=30)


def test_iphone_inspect_takes_the_same_lock(tmp_path):
    lab = tmp_path / ".local/share/static-iphone"
    lab.mkdir(parents=True)
    fd = os.open(lab / "control.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r = _inspect(tmp_path, "status")
        assert r.returncode == 1 and "another team is driving an iPhone" in r.stderr, r.stderr
        assert "phones:" not in r.stdout
    finally:
        os.close(fd)
    # A stand-in idevice_id that lists no phone: the test never asks a real phone anything.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "idevice_id").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "idevice_id").chmod(0o755)
    r = _inspect(tmp_path, "status", path=bin_dir)
    assert r.returncode == 0 and "phones: none plugged in" in r.stdout, (r.stdout, r.stderr)


def test_iphone_inspect_start_is_gone_with_or_without_the_lock(tmp_path):
    # #824: the Safari proxy exposed every open tab (any site, not only Static) for as long as it ran; a sandbox check
    # at launch can't bound that, so `start` refuses outright and points at `iphone inspect SANDBOX`.
    r = _inspect(tmp_path, "start")
    assert r.returncode == 1 and "start was removed" in r.stderr and "iphone inspect SANDBOX" in r.stderr, r.stderr
    assert "exec " not in r.stderr


# ----- 3. the pinned phone

def test_an_unpinned_or_different_phone_is_refused_and_no_output_names_it(ctl, tmp_path, capsys):
    lab = tmp_path / "lab"
    lab.mkdir()
    messages = [refused(ctl.pinned, [SERIAL], lab)]
    assert "No pinned test iPhone" in messages[-1]
    (lab / "udid").write_text("\n")
    messages.append(refused(ctl.pinned, [SERIAL], lab))
    assert "No pinned test iPhone" in messages[-1]
    (lab / "udid").write_text(SERIAL + "\n")
    messages.append(refused(ctl.pinned, [OTHER], lab))
    assert "not the pinned test iPhone" in messages[-1]
    messages.append(refused(ctl.pinned, [SERIAL, OTHER], lab))
    assert "Attach just the dedicated test iPhone" in messages[-1]
    messages.append(refused(ctl.pinned, [], lab))
    assert ctl.pinned([SERIAL], lab) == SERIAL
    shown = "".join(messages) + "".join(capsys.readouterr())
    assert SERIAL[:8] not in shown and OTHER[:8] not in shown and "TESTPHONE" not in shown


def test_pin_writes_once_privately_and_never_prints_the_id(ctl, tmp_path, capsys):
    lab = tmp_path / "lab"
    assert "Attach only" in refused(ctl.pin, [SERIAL, OTHER], lab)
    assert "Attach only" in refused(ctl.pin, [], lab)
    ctl.pin([SERIAL], lab)
    assert (lab / "udid").read_text().strip() == SERIAL
    assert stat.S_IMODE((lab / "udid").stat().st_mode) == 0o600
    assert "already pinned" in refused(ctl.pin, [OTHER], lab)
    assert (lab / "udid").read_text().strip() == SERIAL, "a second pin never replaces the first"
    out = "".join(capsys.readouterr())
    assert "Pinned the attached phone" in out and "TESTPHONE" not in out and "OTHERPHONE" not in out


def test_run_refuses_an_unpinned_phone_before_connecting(ctl, monkeypatch):
    connected = []

    async def devices():
        return [SimpleNamespace(serial=OTHER, is_usb=True)]

    monkeypatch.setattr(ctl, "list_devices", devices)
    monkeypatch.setattr(ctl, "create_using_usbmux", lambda **kw: connected.append(kw))
    assert "No pinned test iPhone" in refused(drive, ctl, "status")
    ctl.LAB.mkdir(parents=True, exist_ok=True)
    (ctl.LAB / "udid").write_text(SERIAL + "\n")
    assert "not the pinned test iPhone" in refused(drive, ctl, "status")
    assert not connected


def test_iphone_inspect_status_never_prints_a_phone_id(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "idevice_id").write_text(f"#!/bin/sh\necho {SERIAL}\necho {OTHER}\n")
    (bin_dir / "idevicepair").write_text("#!/bin/sh\nexit 0\n")
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    lab = tmp_path / ".local/share/static-iphone"
    lab.mkdir(parents=True)
    (lab / "udid").write_text(SERIAL + "\n")
    r = _inspect(tmp_path, "status", path=bin_dir)
    assert r.returncode == 0, r.stderr
    assert "phone (the pinned test iPhone): trusts this computer" in r.stdout
    assert "phone (a phone): trusts this computer" in r.stdout
    for text in (r.stdout, r.stderr):
        assert SERIAL[:8] not in text and "TESTPHONE" not in text and "OTHERPHONE" not in text


# ----- 1. a confirmed sandbox page before every input

@pytest.mark.parametrize("bad", [
    None,  # no page of this sandbox loaded (the app is on another server)
    {"n": "f" * 32},  # a page loaded before this launch (an old nonce)
    {"v": False},  # hidden
    {"age": 60},  # a line from before this launch
    {"t": "soon"},
    {"ua": None},
    {"v": 1},
])
def test_a_launch_without_a_beat_with_its_own_nonce_is_refused(ctl, box, tmp_path, bad):
    beats(box, beat(box, n="e" * 32))  # an older page's beat never counts
    apps = Apps(box, [bad] if bad else [])
    lab = tmp_path / "lab"
    assert "No beat from a new sandbox page" in refused(ctl.confirm, apps, box, "restart", lab)
    assert not (lab / "confirmed.json").exists()
    assert "use restart SANDBOX" in refused(ctl.confirm, Apps(box, [], pid=7), box, "open", lab)


def test_each_launch_writes_a_new_private_nonce_and_needs_the_reporter(ctl, box, tmp_path):
    first = ctl.arm(box)
    second = ctl.arm(box)
    assert re.fullmatch(r"[0-9a-f]{32}", first) and first != second and nonce(box) == second
    assert stat.S_IMODE((box / "reporter/nonce").stat().st_mode) == 0o600
    assert not (box / "reporter/nonce.new").exists()
    (box / "reporter/nonce").unlink()
    (box / "reporter").rmdir()  # a sandbox brought up with an older kit
    apps = Apps(box, [{}])
    assert "no page reporter" in refused(ctl.confirm, apps, box, "restart", tmp_path / "lab")
    assert apps.next == 100, "never launched"


def test_another_browser_during_the_launch_is_refused(ctl, box, tmp_path):
    apps = Apps(box, [{}, {"ua": OTHER_UA, "p": "fedcba9876543210"}])
    assert "Another browser" in refused(ctl.confirm, apps, box, "restart", tmp_path / "lab")
    assert not (tmp_path / "lab/confirmed.json").exists()


def test_a_launch_that_only_a_desktop_tab_answers_is_refused(ctl, box, tmp_path):
    """Desk #848 R1: the phone shows production and never beats, while a desktop tab on this sandbox reloads and
    carries the new nonce. That is not the phone, so nothing is confirmed and no input can follow."""
    lab = tmp_path / "lab"
    desktop = {"ua": OTHER_UA, "iphone": False}
    message = refused(ctl.confirm, Apps(box, [desktop]), box, "restart", lab)
    assert "not an iPhone" in message and not (lab / "confirmed.json").exists()
    # The phone and a desktop tab both on the nonce: still two browsers.
    assert "Another browser" in refused(ctl.confirm, Apps(box, [desktop, {}]), box, "restart", lab)
    assert not (lab / "confirmed.json").exists()


def test_a_confirmed_launch_records_the_process_nonce_and_browser_signed_in_or_out(ctl, box, tmp_path):
    lab = tmp_path / "lab"
    lab.mkdir()
    (lab / "confirmed.json").write_text(json.dumps({"pid": 1, "sandbox": "old", "nonce": "x", "ua": "y"}))
    # A beat carries no account: a signed-out start page confirms like a signed-in one, with no app.log line at all.
    asyncio.run(ctl.confirm(Apps(box, [{"v": False}, {}]), box, "restart", lab))
    state = json.loads((lab / "confirmed.json").read_text())
    assert state["pid"] == 101 and state["sandbox"] == str(box)
    assert state["nonce"] == nonce(box) and state["ua"] == UA and state["page"] == "0123456789abcdef"
    assert stat.S_IMODE((lab / "confirmed.json").stat().st_mode) == 0o600
    assert (box / "data/logs/app.log").read_text() == "plain start-up line\n"


def test_a_failed_launch_check_forgets_the_last_confirmation(ctl, box, tmp_path):
    lab = tmp_path / "lab"
    asyncio.run(ctl.confirm(Apps(box, [{}]), box, "restart", lab))
    assert (lab / "confirmed.json").exists()
    refused(ctl.confirm, Apps(box, []), box, "restart", lab)
    assert not (lab / "confirmed.json").exists()


def test_input_is_allowed_only_while_the_confirmed_page_beats_visibly(ctl, box):
    now, n = time.time(), "a" * 32
    state = {"pid": 101, "sandbox": str(box), "nonce": n, "ua": UA}

    def at(age, **kw):
        return {"t": now - age, "n": n, "p": "0123456789abcdef", "s": 0, "v": True, "ua": UA, **kw}

    ok = [at(3), at(1)]
    assert ctl.live(state, box, 101, ok, now)
    assert not ctl.live(None, box, 101, ok, now), "never confirmed"
    assert not ctl.live(state, box.parent / "other", 101, ok, now), "confirmed on another sandbox"
    assert not ctl.live(state, box, 102, ok, now), "Static relaunched since (maybe on another server)"
    assert not ctl.live(state, box, 0, ok, now), "Static not running"
    assert not ctl.live({**state, "nonce": ""}, box, 101, ok, now)
    assert not ctl.live({**state, "ua": None}, box, 101, ok, now)
    assert not ctl.live(state, box, 101, [], now), "no beat at all"
    assert not ctl.live(state, box, 101, [at(6)], now), "the page stopped beating (closed, or Static left)"
    assert not ctl.live(state, box, 101, [at(1, n="b" * 32)], now), "another launch's page"
    assert not ctl.live(state, box, 101, [*ok, at(0.5, v=False)], now), "Static in the background"
    assert ctl.live(state, box, 101, [at(2, v=False), at(0.5)], now), "back in front"
    assert not ctl.live(state, box, 101, [*ok, at(2, ua=OTHER_UA)], now), "another browser has this nonce"
    assert ctl.live(state, box, 101, [at(4, p="1111111111111111"), at(1)], now), "the same browser reloaded"
    assert not ctl.live(state, box, 101, [at(-30)], now), "a beat from the future"
    assert not ctl.live(state, box, 101, [at(1, t="soon"), at(1, v="yes"), at(1, ua=7)], now), "malformed lines"


def test_return_needs_the_confirmed_process_and_browser_but_no_fresh_beat(ctl, box):
    n = "a" * 32
    state = {"pid": 101, "sandbox": str(box), "nonce": n, "ua": UA}
    old = {"t": time.time() - 600, "n": n, "p": "0123456789abcdef", "s": 0, "v": False, "ua": UA}
    assert ctl.resumable(state, box, 101, [old])
    assert not ctl.resumable(state, box, 102, [old])
    assert not ctl.resumable(state, box.parent / "other", 101, [old])
    assert not ctl.resumable(state, box, 101, [])
    assert not ctl.resumable(state, box, 101, [{**old, "n": "b" * 32}])
    assert not ctl.resumable(state, box, 101, [old, {**old, "ua": OTHER_UA}]), "another browser took this nonce"


def test_beats_read_the_rotated_log_too(ctl, box):
    (box / "reporter/beats.log.1").write_text(json.dumps(beat(box, s=1)) + "\n")
    beats(box, beat(box, s=2))
    with (box / "reporter/beats.log").open("a") as f:
        f.write('{"torn": ')
    assert [r["s"] for r in ctl.beats(box)] == [1, 2]
    assert ctl.beats(box.parent / "nothing") == []


def test_tail_reads_only_whole_json_lines(ctl, box):
    log(box, row(request_id="a"))
    with (box / "data/logs/app.log").open("a") as f:
        f.write('{"torn": ')
    assert [r["request_id"] for r in ctl.tail(box / "data/logs/app.log")] == ["a"]
    assert ctl.tail(box / "nope.log") == []
    log(box, *[row(request_id=f"r{i}") for i in range(40)])
    small = ctl.tail(box / "data/logs/app.log", size=2000)
    assert small and all("request_id" in r for r in small) and small[-1]["request_id"] == "r39"


def test_input_and_capture_commands_name_a_scratch_sandbox_first(ctl, tmp_path):
    for command in ("tap", "open", "restart", "return", "background", "rotate", "swipe", "type", "shot", "video",
                    "inspect"):
        assert "Name the sandbox first" in refused(drive, ctl, command)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    assert "private scratch sandbox" in refused(drive, ctl, "tap", str(outside))


class Ctx:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *exc):
        return False


def _phone(ctl, monkeypatch, apps, gestures):
    ctl.LAB.mkdir(parents=True, exist_ok=True)
    (ctl.LAB / "udid").write_text(SERIAL + "\n")
    phone = SimpleNamespace(product_version="18.4.1", paired=True)
    web = SimpleNamespace(active=lambda: True)

    async def flush_input(_s):
        return None

    web.flush_input = flush_input

    async def devices():
        return [SimpleNamespace(serial=SERIAL, is_usb=True)]

    async def connect(**_kw):
        return Ctx(phone)

    async def nothing(*_a, **_kw):
        return None

    async def portrait(_rsd):
        return "rot0"

    async def touch(_rsd, rotation, command, coords):
        gestures.append((command, tuple(coords)))

    @asynccontextmanager
    async def usb(_serial):
        yield object()

    (Path.home() / "<private checkout>").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ctl, "list_devices", devices)
    monkeypatch.setattr(ctl, "create_using_usbmux", connect)
    monkeypatch.setattr(ctl, "prepare", nothing)
    monkeypatch.setattr(ctl, "usb", usb)
    monkeypatch.setattr(ctl, "orientation", portrait)
    monkeypatch.setattr(ctl, "gesture", touch)
    monkeypatch.setattr(ctl, "DvtProvider", lambda _rsd: Ctx(object()))
    monkeypatch.setattr(ctl, "ProcessControl", lambda _dvt: Ctx(apps))
    monkeypatch.setattr(ctl, "StaticInspector", lambda _phone: Ctx(web))
    monkeypatch.setattr(ctl, "Screenshot", lambda _dvt: Ctx(object()))
    return phone, web


def test_a_tap_without_a_confirmed_sandbox_page_never_reaches_the_phone(ctl, box, monkeypatch):
    gestures = []
    apps = Apps(box, [{}], pid=55)  # Static already running: nobody confirmed which server it uses
    _phone(ctl, monkeypatch, apps, gestures)
    tap = (str(box), "rot0", "0.5", "0.5")
    assert "No confirmed sandbox session just now" in refused(drive, ctl, "tap", *tap)
    assert "No confirmed sandbox session just now" in refused(drive, ctl, "return", str(box))
    assert gestures == []
    # The way in: restart on the sandbox, whose new page posts back the nonce that restart wrote.
    drive(ctl, "restart", str(box))
    drive(ctl, "tap", *tap)
    assert gestures == [("tap", (0.5, 0.5))]
    # The page goes quiet (Static in the background, or closed): no tap, but `return` may bring it back.
    ctl.time.advance(600)
    assert "No confirmed sandbox session just now (stale)" in refused(drive, ctl, "tap", *tap)
    drive(ctl, "return", str(box))
    # Another browser loads this sandbox's page with the same nonce while ours beats again: neither a tap nor a return.
    beats(box, beat(box), beat(box, ua=OTHER_UA))
    assert "No confirmed sandbox session just now (other_browser)" in refused(drive, ctl, "tap", *tap)
    assert "No confirmed sandbox session just now (other_browser)" in refused(drive, ctl, "return", str(box))
    drive(ctl, "restart", str(box))  # a new nonce: the other browser's old page no longer counts
    drive(ctl, "tap", *tap)
    assert len(gestures) == 2
    # Static relaunched outside this tool (it may now use another server): refused again.
    apps.pid = 999
    assert "No confirmed sandbox session just now" in refused(drive, ctl, "tap", *tap)
    assert len(gestures) == 2


def test_the_journey_rechecks_before_each_input(ctl, box, monkeypatch):
    gestures, typed = [], []
    apps = Apps(box, [{}])
    phone, web = _phone(ctl, monkeypatch, apps, gestures)

    async def touch(_rsd, _rotation, command, coords):
        gestures.append((command, tuple(coords)))
        if len(gestures) == 2:  # after step 03's tap the page stops beating for 40 s
            ctl.time.advance(40)

    async def enter(*args):
        typed.append(args[-1])

    async def build(_phone):
        return "1.0 (13)"

    async def capture(_screen, _web, _out, _name):
        return 1290, 2796, 0

    monkeypatch.setattr(ctl, "gesture", touch)
    monkeypatch.setattr(ctl, "enter", enter)
    monkeypatch.setattr(ctl, "app_build", build)
    monkeypatch.setattr(ctl, "server", lambda _code, _candidates: {"commit": "test"})
    monkeypatch.setattr(ctl, "shot", capture)
    out = Path.home() / "<private checkout>"
    out.mkdir(parents=True)
    message = refused(ctl.journey, phone, object(), apps, web, object(), out, [str(box)])
    assert "No confirmed sandbox session just now" in message
    assert len(gestures) == 2 and typed == [], "nothing typed once the sandbox went quiet"
    receipt = json.loads((out / "receipt.json").read_text())
    assert receipt["steps"] == ["01-open", "02-library", "03-keyboard"]


class RealClock(Clock):
    """The real wall clock, moved on by ``advance``: a loaded machine can age the beats between inputs."""

    def __init__(self):
        self.now = 0.0

    def time(self):
        return time.time() + self.now


@pytest.mark.parametrize("clock", ["still", "real"])
@pytest.mark.parametrize("quiet_after", range(6))
def test_no_input_reaches_the_phone_once_the_sandbox_goes_quiet(ctl, box, monkeypatch, clock, quiet_after):
    """The journey's portrait inputs (taps at 02 and 03, the search text, taps at 04, 05 and 06), with the page going
    quiet for 40 s after any one of them. On the still clock exactly the inputs before it go through. On the real
    clock a slow machine may refuse sooner (its one launch beat ages too), but never sends one input later."""
    global CLOCK
    if clock == "real":
        CLOCK = RealClock()
        monkeypatch.setattr(ctl, "time", CLOCK)
    inputs = []
    apps = Apps(box, [{}])
    phone, web = _phone(ctl, monkeypatch, apps, [])

    def sent(kind):
        inputs.append(kind)
        if len(inputs) == quiet_after:
            ctl.time.advance(40)

    async def touch(_rsd, _rotation, command, _coords):
        sent(command)

    async def enter(*_args):
        sent("type")

    async def build(_phone):
        return "1.0 (13)"

    async def capture(_screen, _web, _out, _name):
        return 1290, 2796, 0

    monkeypatch.setattr(ctl, "gesture", touch)
    monkeypatch.setattr(ctl, "enter", enter)
    monkeypatch.setattr(ctl, "app_build", build)
    monkeypatch.setattr(ctl, "server", lambda _code, _candidates: {"commit": "test"})
    monkeypatch.setattr(ctl, "shot", capture)
    if quiet_after == 0:  # quiet straight after the launch's one beat: not even the first tap
        real_launch = apps.launch

        async def launch(*args, **kwargs):
            pid = await real_launch(*args, **kwargs)
            ctl.time.advance(40)
            return pid

        apps.launch = launch
    out = Path.home() / "<private checkout>"
    out.mkdir(parents=True)
    message = refused(ctl.journey, phone, object(), apps, web, object(), out, [str(box)])
    assert "No confirmed sandbox session just now (stale)" in message
    order = ["tap", "tap", "type", "tap", "tap", "tap"]
    if clock == "still":
        assert inputs == order[:quiet_after]
    else:
        assert len(inputs) <= quiet_after and inputs == order[:len(inputs)], "an input after the sandbox went quiet"


def test_a_capture_without_a_confirmed_sandbox_page_records_nothing(ctl, box, monkeypatch):
    """A shot, video or Web Inspector read of Static on production could hold a real person's data."""
    gestures, captured = [], []
    apps = Apps(box, [{}], pid=55)  # Static already running: nobody confirmed which server it uses
    _phone(ctl, monkeypatch, apps, gestures)

    async def capture(_screen, _web, _out, name):
        captured.append(name)
        return 1290, 2796, 0

    async def inspect(_web):
        captured.append("inspect")

    monkeypatch.setattr(ctl, "shot", capture)
    monkeypatch.setattr(ctl, "inspect_web", inspect)
    for command in ("shot", "video", "inspect"):
        assert "No confirmed sandbox session just now" in refused(drive, ctl, command, str(box))
    assert captured == []
    drive(ctl, "restart", str(box))
    drive(ctl, "shot", str(box))
    drive(ctl, "inspect", str(box))
    assert captured == ["static", "inspect"]
    apps.pid = 999  # relaunched outside this tool: refused again
    assert "No confirmed sandbox session just now" in refused(drive, ctl, "shot", str(box))
    assert captured == ["static", "inspect"] and gestures == []


def test_a_video_rechecks_before_every_frame(ctl, tmp_path, monkeypatch):
    frames, checks = [], []

    async def capture(_screen, _web, _out, name):
        frames.append(name)

    async def check():
        checks.append(len(frames))
        if len(frames) == 3:  # the app stops talking to the sandbox after the third frame
            sys.exit("No confirmed sandbox session just now.")

    monkeypatch.setattr(ctl, "shot", capture)
    assert "No confirmed sandbox session" in refused(ctl.video, object(), object(), tmp_path, check)
    assert frames == ["frame00", "frame01", "frame02"] and checks == [0, 1, 2, 3]


# ----- 4. output for scripts (docs/IPHONE-APP.md "Output for scripts")

@pytest.fixture
def main(ctl, capsys):
    """``iphone-control.py ARGS``: (exit code, the JSON object on stdout or None, stderr). main() sets the umask and
    turns logging off for its own process; this puts both back for the next test."""
    def call(*argv):
        mask = os.umask(0o022)
        os.umask(mask)
        try:
            ctl.main(list(argv))
            code = 0
        except SystemExit as exc:
            code = exc.code
        finally:
            os.umask(mask)
            logging.disable(logging.NOTSET)
            release(ctl)
        out, err = capsys.readouterr()
        lines = out.splitlines()
        if "--json" in argv:
            assert len(lines) == 1, "stdout carries exactly one JSON object"
            return code, json.loads(lines[0]), err
        return code, None, err + out

    return call


def test_each_kind_of_stop_has_its_exit_code_and_json_names_it(ctl, main, monkeypatch):
    for kind, number in ctl.CODES.items():
        if kind == "ok":
            continue

        async def failing(_args, kind=kind):
            print("a line for people")
            ctl.RESULT["orientation"] = "rot0"
            ctl.stop(f"stopped: {kind}", kind, f"why-{kind}")

        monkeypatch.setattr(ctl, "run", failing)
        code, found, err = main("--json", "tap", "x")
        assert code == number
        assert found == {"ok": False, "cmd": "tap", "code": kind, "error": f"stopped: {kind}",
                         "reason": f"why-{kind}", "orientation": "rot0"}
        assert "a line for people" in err and f"stopped: {kind}" in err
        code, found, err = main("tap", "x")  # without --json: the same exit code, nothing on stdout
        assert code == number and found is None and f"stopped: {kind}" in err and "{" not in err


def test_a_usage_error_or_a_usb_failure_is_exit_1_not_refused(ctl, main, monkeypatch):
    code, found, _ = main("bogus", "--json")
    assert code == 1 and found["code"] == "error" and found["reason"] == "usage" and found["cmd"] is None

    async def broken(_args):
        raise RuntimeError("device 00008110-00TESTPHONE0001 went away")

    monkeypatch.setattr(ctl, "run", broken)
    code, found, err = main("--json", "status")
    assert code == 1 and found["reason"] == "usb" and "RuntimeError" in found["error"]
    assert SERIAL not in found["error"] and SERIAL not in err, "the USB error's text (identifiers) is never shown"

    async def slow(_args):
        raise asyncio.TimeoutError

    monkeypatch.setattr(ctl, "run", slow)
    assert main("--json", "status")[1]["reason"] == "timeout"

    async def plain(_args):
        sys.exit("an old-style refusal")

    monkeypatch.setattr(ctl, "run", plain)
    code, found, _ = main("--json", "shot", "x")
    assert code == 1 and found["code"] == "error" and found["error"] == "an old-style refusal"


def test_success_prints_one_object_with_what_the_command_found(ctl, main, monkeypatch):
    async def fine(_args):
        print("Display rot0")
        ctl.RESULT.update(orientation="rot0", ok="never overrides the fixed keys")

    monkeypatch.setattr(ctl, "run", fine)
    code, found, err = main("--json", "status")
    assert code == 0 and found == {"ok": True, "cmd": "status", "code": "ok", "error": None, "reason": None,
                                   "orientation": "rot0"}
    assert "Display rot0" in err
    code, found, err = main("status")
    assert code == 0 and "Display rot0" in err


def test_the_guard_says_why_it_refused(ctl, box, main, monkeypatch):
    gestures = []
    apps = Apps(box, [{}], pid=55)
    _phone(ctl, monkeypatch, apps, gestures)
    tap = ("tap", str(box), "rot0", "0.5", "0.5")
    code, found, _ = main("--json", *tap)
    assert (code, found["code"], found["reason"]) == (2, "refused", "unconfirmed")
    assert main("--json", "restart", str(box))[0] == 0
    assert main("--json", *tap)[0] == 0 and len(gestures) == 1
    ctl.time.advance(600)
    assert main("--json", *tap)[1]["reason"] == "stale"
    beats(box, beat(box))
    assert main("--json", *tap)[0] == 0 and len(gestures) == 2
    apps.pid = 999
    assert main("--json", *tap)[1]["reason"] == "relaunched"
    assert len(gestures) == 2


def test_verdict_reasons(ctl, box):
    state = {"pid": 101, "sandbox": str(box), "nonce": "a" * 32, "ua": UA}
    now = time.time()
    fresh = {"t": now - 1, "n": "a" * 32, "p": "0123456789abcdef", "s": 0, "v": True, "ua": UA}
    assert ctl.verdict(None, box, 101, [fresh], now) == "unconfirmed"
    assert ctl.verdict({**state, "sandbox": str(box.parent)}, box, 101, [fresh], now) == "unconfirmed"
    assert ctl.verdict(state, box, 0, [fresh], now) == "not_running"
    assert ctl.verdict(state, box, 102, [fresh], now) == "relaunched"
    assert ctl.verdict(state, box, 101, [{**fresh, "t": now - 60}], now) == "stale"
    assert ctl.verdict(state, box, 101, [fresh, {**fresh, "ua": OTHER_UA}], now) == "other_browser"
    assert ctl.verdict(state, box, 101, [fresh, {**fresh, "t": now - 0.5, "v": False}], now) == "hidden"
    assert ctl.verdict(state, box, 101, [fresh], now) is None
    assert ctl.resume_verdict(state, box, 101, []) == "stale"
    assert ctl.resume_verdict(state, box, 101, [{**fresh, "t": now - 600, "v": False}]) is None


def test_a_beat_stamped_just_after_now_still_counts(ctl, box):
    """The reporter rounds a beat's time to the millisecond, so the guard can read a beat dated up to 0.5 ms after its
    own ``now``. Such a beat proves the page is fresh, and it always counts against input: another browser's, or a
    hidden one. A fast run once let a tap through beside another browser's beat dated 0.4 ms ahead."""
    state = {"pid": 101, "sandbox": str(box), "nonce": "a" * 32, "ua": UA}
    now = 1_766_000_000.0
    ahead = {"t": now + 0.0004, "n": "a" * 32, "p": "0123456789abcdef", "s": 0, "v": True, "ua": UA}
    fresh = {**ahead, "t": now - 1}
    assert ctl.verdict(state, box, 101, [ahead], now) is None, "the only beat, just written"
    assert ctl.verdict(state, box, 101, [fresh, {**ahead, "ua": OTHER_UA}], now) == "other_browser"
    assert ctl.verdict(state, box, 101, [{**ahead, "ua": OTHER_UA}], now) == "other_browser"
    assert ctl.verdict(state, box, 101, [fresh, {**ahead, "v": False}], now) == "hidden"
    assert ctl.verdict(state, box, 101, [{**ahead, "t": now + 2}], now) == "stale", "a clock ahead proves nothing"
    assert ctl.verdict(state, box, 101, [fresh, {**ahead, "t": now + 2, "ua": OTHER_UA}], now) == "other_browser"
    assert ctl.verdict(state, box, 101, [fresh, {**ahead, "t": now + 2, "v": False}], now) == "hidden"
    # The wall clock stepped back 2 s (an NTP step after a hard reset), then the page went to the background.
    assert ctl.verdict(state, box, 101, [{**fresh, "t": now - 0.5, "v": False}, {**ahead, "t": now + 2}], now) == "hidden"


def test_session_state_reads_the_beats_and_changes_nothing(ctl, box):
    assert ctl.session_state(box, 101) == {"session": "unconfirmed", "beatAge": None, "nonceMatch": False,
                                           "visible": None}
    ctl.remember(ctl.LAB, {"pid": 101, "sandbox": str(box), "nonce": "a" * 32, "ua": UA})
    now = time.time()
    mine = {"t": now - 2.04, "n": "a" * 32, "p": "0123456789abcdef", "s": 0, "v": False, "ua": UA}
    beats(box, mine)
    before = sorted((p.name, p.stat().st_mtime_ns) for p in (box / "reporter").iterdir())
    assert ctl.session_state(box, 101, now=now) == {"session": "hidden", "beatAge": 2.0, "nonceMatch": True,
                                                    "visible": False}
    beats(box, {**mine, "t": now - 1, "n": "b" * 32})  # a page from another launch beat last
    assert ctl.session_state(box, 101, now=now)["nonceMatch"] is False
    assert ctl.session_state(box, 0, now=now)["session"] == "not_running"
    assert (box / "reporter/nonce").exists() is False, "state never arms a nonce"
    assert sorted(p.name for p in (box / "reporter").iterdir()) == [n for n, _ in before]


def test_state_reads_the_phone_without_any_input(ctl, box, main, monkeypatch):
    gestures, screens = [], [(False, "rot90")]
    apps = Apps(box, [{}], pid=0)
    _, web = _phone(ctl, monkeypatch, apps, gestures)
    launches = []
    real_launch = apps.launch

    async def launch(*args, **kwargs):
        launches.append(args)
        return await real_launch(*args, **kwargs)

    async def read_screen(_rsd):
        value = screens[0]
        if isinstance(value, Exception):
            raise value
        return value

    async def no_orientation(_rsd):
        raise AssertionError("state reports a locked phone; it never refuses on the orientation check")

    async def portrait(_rsd):
        return "rot0"

    monkeypatch.setattr(ctl, "screen", read_screen)
    monkeypatch.setattr(ctl, "orientation", no_orientation)
    code, found, _ = main("--json", "state", str(box))
    assert code == 0 and found["foreground"] == "static" and found["orientation"] == "rot90"
    assert found["locked"] is False and found["pid"] is None and found["sandbox"] == box.name
    assert found["session"] == "unconfirmed" and found["beatAge"] is None and "evidence" not in found
    apps.launch = launch
    monkeypatch.setattr(ctl, "orientation", portrait)
    restarted = main("--json", "restart", str(box))
    assert restarted[0] == 0, restarted
    monkeypatch.setattr(ctl, "orientation", no_orientation)
    found = main("--json", "state", str(box))[1]
    assert found["session"] == "ok" and found["nonceMatch"] is True and found["visible"] is True
    assert 0 <= found["beatAge"] < 5 and found["pid"] == apps.pid
    screens[0] = (True, None)  # locked: reported, not refused
    web.active = lambda: False  # another app in front: never named
    code, found, _ = main("--json", "state")
    assert code == 0 and found["locked"] is True and found["foreground"] == "other" and "session" not in found
    assert "com." not in json.dumps(found)
    screens[0] = OSError("screen service")
    code, found, _ = main("--json", "state", str(box))
    assert code == 0 and found["locked"] is None and found["orientation"] is None
    assert main("--json", "state", str(box), str(box))[1]["reason"] == "usage"
    assert gestures == [] and len(launches) == 1, "only the restart launched; state sent nothing"


def test_the_wrapper_answers_busy_with_exit_3_and_json(tmp_path):
    lab = tmp_path / ".local/share/static-iphone"
    lab.mkdir(parents=True)
    fd = os.open(lab / "control.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    try:
        done = subprocess.run(["bash", str(KIT / "iphone"), "--json", "state"], env=env, capture_output=True,  # noqa: S603,S607
                              text=True, timeout=30)
    finally:
        os.close(fd)
    assert done.returncode == 3 and "Another team" in done.stderr
    assert json.loads(done.stdout) == {"ok": False, "cmd": None, "code": "busy",
                                       "error": "Another team is driving the iPhone. Try later.", "reason": "busy"}
    done = subprocess.run(["bash", str(KIT / "iphone"), "state", "--json"], env=env, capture_output=True,  # noqa: S603,S607
                          text=True, timeout=30)
    assert done.returncode == 1 and json.loads(done.stdout)["reason"] == "no_setup"
