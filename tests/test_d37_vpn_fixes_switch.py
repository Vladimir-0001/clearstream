"""Day 37, the lead's one switch (docs/SELF-HEALING.md "Day 37: one switch"): install.sh asks one plain question on a
first install, recommended yes, and yes writes CLEARSTREAM_HELPER_VPN_FIXES=1 into helper.env. An update never asks
(production keeps the switch unset), --vpn-fixes=yes|no turns it on or off later, and other helper.env lines stay.

install.sh runs for real in a throwaway HOME, with stand-ins for `id` (a docker-group account), `systemctl` (whose
restart makes the helper's socket) and `sleep`. The py3.12 container only, like the other helper tests."""
from __future__ import annotations

import os
import pty
import select
import stat
import subprocess
from pathlib import Path

import pytest

INSTALL_SH = Path(__file__).resolve().parents[1] / "deployment" / "host-helper" / "install.sh"
QUESTION = "When downloads or the VPN get stuck, may Clearstream restart them for you? (recommended) [Y/n] "

SYSTEMCTL = """#!/usr/bin/env python3
import os, socket, sys
args = sys.argv[1:]
if "restart" in args:
    run = os.path.expanduser("~/.local/state/clearstream/helper-run")
    os.makedirs(run, exist_ok=True)
    os.chdir(run)  # a relative name: a pytest tmp path is too long for AF_UNIX
    if not os.path.exists("helper.sock"):
        socket.socket(socket.AF_UNIX).bind("helper.sock")
if "is-active" in args and "--quiet" not in args:
    print("active")
"""


@pytest.fixture
def home(tmp_path: Path) -> Path:
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    # #554 r3 (the lead): `docker` is a stand-in too, so the production check never reads a real engine (a host or CI
    # with a docker socket and before-* tags would turn every first install into production)
    for name, body in {"id": '#!/bin/sh\ncase "$1" in -u) echo 1000 ;; -nG) echo "people docker" ;; esac\n',
                       "sleep": "#!/bin/sh\nexit 0\n", "systemctl": SYSTEMCTL, "docker": "#!/bin/sh\nexit 0\n"}.items():
        (bin_ / name).write_text(body)
        (bin_ / name).chmod(0o755)
    (tmp_path / "home" / ".config" / "systemd" / "user").mkdir(parents=True)
    return tmp_path


def _env(home: Path, **extra: str) -> dict[str, str]:
    return {"HOME": str(home / "home"), "PATH": f"{home / 'bin'}:{os.environ['PATH']}", "LANG": "C.UTF-8", **extra}


def _conf(home: Path) -> Path:
    return home / "home" / ".config" / "clearstream" / "host-helper"


def run(home: Path, *args: str) -> str:
    """install.sh with no terminal (an agent's or a script's run)."""
    p = subprocess.run(["bash", str(INSTALL_SH), *args], env=_env(home), stdin=subprocess.DEVNULL,  # noqa: S603, S607
                       capture_output=True, text=True, timeout=120, check=False)
    assert p.returncode == 0, p.stdout + p.stderr
    return p.stdout


def run_in_terminal(home: Path, answer: str | None, *args: str, **extra: str) -> str:
    """install.sh in a terminal; ``answer`` is typed once the question shows (None: nothing is typed, and the
    question must never show). ``extra``: more environment (CI=...)."""
    main, side = pty.openpty()
    p = subprocess.Popen(["bash", str(INSTALL_SH), *args], env=_env(home, **extra), stdin=side,  # noqa: S603, S607
                         stdout=side, stderr=side)
    os.close(side)
    out, typed = b"", False
    while True:
        ready, _, _ = select.select([main], [], [], 60)
        if not ready:
            p.kill()
            raise AssertionError(f"install.sh stalled: {out.decode(errors='replace')}")
        try:
            chunk = os.read(main, 4096)
        except OSError:  # the other side closed: install.sh is done
            break
        if not chunk:
            break
        out += chunk
        if answer is not None and not typed and QUESTION.encode() in out:
            os.write(main, answer.encode() + b"\n")
            typed = True
    os.close(main)
    assert p.wait(timeout=60) == 0, out.decode(errors="replace")
    return out.decode(errors="replace")


def _switch(home: Path) -> str | None:
    env = _conf(home) / "helper.env"
    return env.read_text() if env.exists() else None


def test_a_first_install_in_a_terminal_asks_once_and_yes_is_the_default(home: Path) -> None:
    out = run_in_terminal(home, "")
    assert out.count(QUESTION) == 1
    assert _switch(home) == "CLEARSTREAM_HELPER_VPN_FIXES=1\n"
    assert stat.S_IMODE((_conf(home) / "helper.env").stat().st_mode) == 0o600
    assert "automatic VPN fixes on" in out


@pytest.mark.parametrize("answer", ["n", "no", "N"])
def test_no_leaves_the_fixes_off(home: Path, answer: str) -> None:
    out = run_in_terminal(home, answer)
    assert _switch(home) is None
    assert "automatic VPN fixes off" in out


def test_without_a_terminal_it_never_asks_and_says_how_to_turn_them_on(home: Path) -> None:
    out = run(home)
    assert QUESTION not in out and _switch(home) is None
    # round 2: the full path, so it works from any folder
    assert f"to turn them on: {INSTALL_SH} --vpn-fixes=yes" in out


def test_an_update_never_asks_and_keeps_production_unset(home: Path) -> None:
    """Production: the helper is installed and helper.env is absent. An update, even in a terminal, leaves it so."""
    run(home)
    out = run_in_terminal(home, None)
    assert QUESTION not in out and _switch(home) is None


def test_an_update_keeps_a_switch_that_is_on(home: Path) -> None:
    run(home, "--vpn-fixes=yes")
    out = run_in_terminal(home, None)
    assert QUESTION not in out and _switch(home) == "CLEARSTREAM_HELPER_VPN_FIXES=1\n"
    assert "automatic VPN fixes kept on" in out


def test_yes_and_no_later_keep_the_other_settings(home: Path) -> None:
    """The soak's helper.env names its Docker engine: turning the switch on and off never loses that line."""
    run(home)
    env = _conf(home) / "helper.env"
    env.write_text("DOCKER_HOST=unix:///soak/run/docker.sock\n")
    run(home, "--vpn-fixes=yes")
    assert env.read_text() == "DOCKER_HOST=unix:///soak/run/docker.sock\nCLEARSTREAM_HELPER_VPN_FIXES=1\n"
    run(home, "--vpn-fixes=yes")  # twice: still one line
    assert env.read_text().count("CLEARSTREAM_HELPER_VPN_FIXES") == 1
    run(home, "--vpn-fixes=no")
    assert env.read_text() == "DOCKER_HOST=unix:///soak/run/docker.sock\n"


def test_no_on_a_file_with_only_the_switch_removes_the_file(home: Path) -> None:
    run(home, "--vpn-fixes=yes")
    run(home, "--vpn-fixes=no")
    assert _switch(home) is None


def test_check_changes_nothing(home: Path) -> None:
    out = run(home, "--check", "--vpn-fixes=yes")
    assert "would turn the automatic VPN fixes on" in out
    assert not _conf(home).exists()


def test_an_unknown_option_stops_before_anything_is_installed(home: Path) -> None:
    p = subprocess.run(["bash", str(INSTALL_SH), "--vpn-fixes=maybe"], env=_env(home),  # noqa: S603, S607
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False)
    assert p.returncode == 2 and "unknown option" in p.stdout
    assert not _conf(home).exists()


def test_the_helper_reads_the_switch_install_sh_writes(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The line install.sh writes is exactly what the helper's vpn_fixes_on() reads."""
    import importlib.util

    run(home, "--vpn-fixes=yes")
    key, _, value = _switch(home).strip().partition("=")
    spec = importlib.util.spec_from_file_location("helper_switch", INSTALL_SH.parent / "clearstream_helper.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    assert key == helper.VPN_FIXES_ENV
    monkeypatch.setenv(key, value)
    assert helper.vpn_fixes_on()


# --- #554 round 2 (the desk's notes, docs/days/day37-554-review.md) ---------------------------------------------------

def _leave(home: Path, what: str) -> None:
    """One trace of an earlier install, as uninstall.sh or a half-done install leaves it."""
    h = home / "home" / ".config"
    path = {"folder": h / "clearstream" / "host-helper", "helper.env": h / "clearstream" / "host-helper" / "helper.env",
            "doors.env": h / "clearstream" / "host-helper" / "doors.env",
            "keep-images": h / "clearstream" / "host-helper" / "keep-images.txt",
            "token": h / "clearstream" / "secrets" / "helper-token",
            "helper unit": h / "systemd" / "user" / "clearstream-helper.service",
            "watchdog unit": h / "systemd" / "user" / "clearstream-watchdog.service",
            "timer": h / "systemd" / "user" / "clearstream-watchdog.timer"}[what]
    if what == "folder":
        path.mkdir(parents=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("DOCKER_HOST=unix:///x.sock\n" if what == "helper.env" else "x\n")


@pytest.mark.parametrize("what", ["folder", "helper.env", "doors.env", "keep-images", "token", "helper unit",
                                  "watchdog unit", "timer"])
def test_r2_any_trace_of_an_earlier_install_is_an_update_and_enter_turns_nothing_on(home: Path, what: str) -> None:
    """Review 1: a reinstall after uninstall.sh (which keeps helper.env, doors.env and the token) is no first install.
    Pressing Enter there must not turn the fixes on, so it never asks."""
    _leave(home, what)
    out = run_in_terminal(home, None)
    assert QUESTION not in out
    switch = _switch(home)
    assert switch is None or "CLEARSTREAM_HELPER_VPN_FIXES" not in switch


def test_r2_check_says_it_would_ask_exactly_when_a_real_run_asks(home: Path) -> None:
    assert "would ask: " + QUESTION.strip() in run_in_terminal(home, None, "--check")
    assert not _conf(home).exists()
    _leave(home, "token")
    assert "would ask" not in run_in_terminal(home, None, "--check")


@pytest.mark.parametrize("marker", ["label", "tag"])
def test_r2_production_markers_never_ask(home: Path, marker: str) -> None:
    """Production (a Compose project from ~/.config/clearstream, or promote.sh's before-* tags) is never asked, even
    on what looks like a first install; only an explicit --vpn-fixes changes it."""
    conf = home / "home" / ".config" / "clearstream" / "docker-compose.yml"
    body = (f'case "$*" in "ps "*) echo "{conf}" ;; esac\n' if marker == "label"
            else 'case "$*" in "image "*) echo latest; echo before-20261209 ;; esac\n')
    (home / "bin" / "docker").write_text("#!/bin/sh\n" + body)
    (home / "bin" / "docker").chmod(0o755)
    out = run_in_terminal(home, None)
    assert QUESTION not in out and _switch(home) is None
    assert "would ask" not in run_in_terminal(home, None, "--check")
    run(home, "--vpn-fixes=yes")
    assert _switch(home) == "CLEARSTREAM_HELPER_VPN_FIXES=1\n"


def test_r2_a_piped_output_never_asks(home: Path) -> None:
    """Review 2: `install.sh | tee log` has a terminal for stdin but not stdout: no question hidden in a pipe."""
    main, side = pty.openpty()
    p = subprocess.run(["bash", str(INSTALL_SH)], env=_env(home), stdin=side,  # noqa: S603, S607
                       capture_output=True, text=True, timeout=120, check=False)
    os.close(side)
    os.close(main)
    assert p.returncode == 0, p.stdout + p.stderr
    assert QUESTION not in p.stdout and _switch(home) is None


def test_r2_ci_never_asks(home: Path) -> None:
    out = run_in_terminal(home, None, CI="true")
    assert QUESTION not in out and _switch(home) is None


@pytest.mark.parametrize("line", ["  CLEARSTREAM_HELPER_VPN_FIXES=1", "\tCLEARSTREAM_HELPER_VPN_FIXES = 1",
                                  'CLEARSTREAM_HELPER_VPN_FIXES="1"', "CLEARSTREAM_HELPER_VPN_FIXES=1   "])
def test_r2_no_removes_every_spelling_of_the_line_and_an_update_reports_it_on(home: Path, line: str) -> None:
    """Review 3: the lines systemd reads as the switch (leading spaces, spaces round =, quotes, trailing spaces)."""
    run(home)
    env = _conf(home) / "helper.env"
    env.write_text(f"DOCKER_HOST=unix:///soak.sock\n{line}\n")
    assert "automatic VPN fixes kept on" in run(home)
    run(home, "--vpn-fixes=no")
    assert env.read_text() == "DOCKER_HOST=unix:///soak.sock\n"
    assert "automatic VPN fixes are off" in run(home)


def test_r2_the_switch_keeps_helper_envs_mode(home: Path) -> None:
    run(home)
    env = _conf(home) / "helper.env"
    env.write_text("DOCKER_HOST=unix:///soak.sock\n")
    env.chmod(0o640)
    run(home, "--vpn-fixes=yes")
    assert stat.S_IMODE(env.stat().st_mode) == 0o640
    run(home, "--vpn-fixes=no")
    assert stat.S_IMODE(env.stat().st_mode) == 0o640


@pytest.mark.parametrize("check", [False, True])
def test_r3_a_linked_helper_env_is_refused_before_anything_is_installed(home: Path, check: bool) -> None:
    """#554 r3 (the lead). Fails before: the helper, rules and units were copied first and the link refused last, so a
    refused run left a half-applied install; and --check said it "would turn" the fixes on."""
    run(home)
    real = home / "elsewhere.env"
    real.write_text("DOCKER_HOST=unix:///soak.sock\n")
    (_conf(home) / "helper.env").symlink_to(real)
    copied = _conf(home) / "clearstream_helper.py"
    unit = home / "home" / ".config" / "systemd" / "user" / "clearstream-helper.service"
    copied.unlink()
    unit.unlink()
    args = ["--check", "--vpn-fixes=yes"] if check else ["--vpn-fixes=yes"]
    p = subprocess.run(["bash", str(INSTALL_SH), *args], env=_env(home),  # noqa: S603, S607
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120, check=False)
    assert p.returncode == 1 and "is a link: nothing changed" in p.stdout, p.stdout
    assert not copied.exists() and not unit.exists()
    assert real.read_text() == "DOCKER_HOST=unix:///soak.sock\n"
    assert (_conf(home) / "helper.env").is_symlink()


def test_stuck_downloads_with_the_fixes_off_say_how_to_turn_them_on() -> None:
    """The qBittorrent case (SELF-HEALING "Still open" 5): downloads lost the network, the helper has the fixes off.
    No button; the row says it calmly and names the one switch."""
    from app import hosthealth

    snap = {"containers": {"clearstream-gluetun": {"status": "running", "health": "healthy"},
                           "clearstream-qbittorrent": {"status": "running", "health": "healthy"}},
            "disk": {"free": 60 * 1024**3, "total": 200 * 1024**3, "build_cache": 0},
            "fixes_off": ["restart-engine", "restart-downloads", "restart-vpn", "apply-vpn"]}
    rows = {r["id"]: r for r in hosthealth.parts(snap, {"connection_status": "disconnected", "dht_nodes": 0}, None,
                                                 [], 0)}
    row = rows["downloads"]
    assert row["fix"] is None
    assert row["words"] == "Downloads have lost the network." + hosthealth.FIX_OFF
    assert "install.sh --vpn-fixes=yes" in row["words"]
