"""install.sh, the one command that sets Static up on an empty computer.

It runs here against stand-ins only: PATH holds nothing but the tools linked below, so the real docker, sudo, curl and
git can't be reached from a test. What a real machine does with it is in docs/NEWCOMER-TEST.md.
"""

from __future__ import annotations

import ctypes
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

INSTALL = Path(__file__).resolve().parents[1] / "install.sh"
TOKEN = "one-time-secret-0123456789"
QUIET = ["CLEARSTREAM_SETUP_LINK_IN_LOG=false"]  # the one setting every new install gets
REAL = ("sh", "cat", "sed", "awk", "grep", "head", "tail", "tr", "wc", "cut", "dirname", "ls", "mktemp", "rm", "sleep",
        "env", "chmod", "mkdir", "cp", "touch", "tee", "rmdir", "test", "mv", "cmp", "timeout", "date")

DOCKER = r"""#!/bin/sh
echo "docker $*" >>"$FAKE/calls"
if [ -e "$FAKE/denied" ] && [ -z "$VIA_SUDO" ] && [ "$1 $2" != "compose version" ]; then
  echo "permission denied while trying to connect to the docker API" >&2; exit 1
fi
case "$*" in
  "compose version --short") cat "$FAKE/compose" 2>/dev/null || exit 1 ;;
  "version "*) [ ! -e "$FAKE/stopped" ] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }; echo 29.0.0 ;;
  "ps -aq "*|"ps -q "*) if [ -e "$FAKE/files" ]; then echo c1; fi ;;
  *config_files*) cat "$FAKE/files" ;;
  *State.Health*) cat "$FAKE/health" ;;
  "info "*) cat "$FAKE/kind" 2>/dev/null || echo "Ubuntu 24.04 [name=seccomp]" ;;
  "compose -p clearstream down") rm -f "$FAKE/files" ;;
  "compose up "*)
    echo "building"; echo "Create your account: /#/setup?token=$TOKEN"
    [ ! -e "$FAKE/broken" ] || { echo "no space left on device"; exit 1; }
    files=$PWD/docker-compose.yml
    if [ -e .env ] && grep -q docker-compose.drive.yml .env; then files=$files,$PWD/docker-compose.drive.yml; fi
    printf '%s' "$files" >"$FAKE/files" ;;
  "compose port app 8000")
    bind=127.0.0.1 port=8000
    if [ -e .env ]; then . ./.env; bind=${CLEARSTREAM_BIND:-$bind} port=${CLEARSTREAM_PORT:-$port}; fi
    echo "$bind:$port" ;;
  "compose logs "*) echo "Paste this token: $TOKEN"; echo "the database is locked" ;;
  *"test -f /config/bootstrap-token") [ -e "$FAKE/token" ] ;;
  *"python -m app.cli setup-link") cat "$FAKE/token" ;;
  *"python -c"*) cat >"$FAKE/password"; rm "$FAKE/token"; echo admin ;;
  *) echo "unexpected: $*" >&2; exit 9 ;;
esac
"""
SUDO = """#!/bin/sh
echo "sudo $*" >>"$FAKE/calls"
[ "$1" != -v ] || [ ! -e "$FAKE/no-password" ] || { echo "a password is required"; exit 1; }
case $1 in -v|-n) [ ! -e "$FAKE/no-sudo" ]; exit ;; esac
VIA_SUDO=1 exec "$@"
"""
GIT = """#!/bin/sh
echo "git $*" >>"$FAKE/calls"
for folder; do :; done
mkdir -p "$folder/app" && cp "$FAKE/docker-compose.yml" "$FAKE/install.sh" "$folder/" && touch "$folder/app/main.py"
"""
CURL = """#!/bin/sh
echo "curl $*" >>"$FAKE/calls"
for file; do :; done
echo 'cp "$FAKE/docker" "$FAKE/bin/docker"; echo 2.40.0 >"$FAKE/compose"' >"$file"
"""

# systemd, for mount units only. A drive is the folder $FAKE/drive, and a connected one is a link to it.
SYSTEMCTL = r"""#!/bin/sh
echo "systemctl $*" >>"$FAKE/calls"
units=$STATIC_ROOT/etc/systemd/system
case $1 in
  show) for unit; do :; done; if grep -sqxF "$unit" "$FAKE/fstab"; then echo /run/systemd/generator/some.mount; fi; exit ;;
  daemon-reload) exit ;;
  enable) shift; for unit; do echo "$unit" >>"$FAKE/enabled"; done; exit ;;
  disable) for unit; do case $unit in static-*) [ -e "$units/$unit" ] || exit 1 ;; esac; done  # one missing: none is
    for unit; do [ ! -e "$FAKE/enabled" ] || sed -i "/^$unit\$/d" "$FAKE/enabled"; done ;;
  is-active)
    case "$*" in *static-drives@*) if [ -s "$FAKE/asking" ]; then sed -i 1d "$FAKE/asking"; exit 0; else exit 3; fi ;; esac
    [ ! -e "$FAKE/socket-closed" ]; exit ;;
  start|restart) [ ! -e "$FAKE/wont-start" ] || exit 1 ;;
esac
for unit; do
  case $unit in *.mount) ;; *) continue ;; esac
  where=$(sed -n 's/^Where=//p' "$units/$unit") type=$(sed -n 's/^Type=//p' "$units/$unit")
  case $1 in
    disable) if [ -L "$where" ]; then rm "$where"; mkdir "$where"; fi ;;
    *) if [ "$type" = none ]; then mkdir -p "$where"; elif [ ! -L "$where" ]; then /bin/ln -s "$FAKE/drive" "$where"; fi ;;
  esac
done
"""
DISK = ('NAME="{name}" KNAME="{name}" PKNAME="{on}" TYPE="{type}" FSTYPE="{fs}" LABEL="{label}" UUID="{uuid}" SIZE="{size}"'
        ' FSAVAIL="{free}" PARTTYPE="{part}" RO="0" MOUNTPOINTS="{at}"')


def disk(name: str, fs: str = "", label: str = "", **more: str) -> str:
    """One line of lsblk. A partition's ID is made from its name unless it is given."""
    on = f"/dev/{name.rstrip('0123456789')}" if name[-1].isdigit() else ""
    known = {"on": on, "type": "part" if on else "disk", "uuid": f"id-{name}" if fs else "", "size": "2000398934016",
             "free": "", "part": "", "at": ""}
    return DISK.format(**{**known, "name": f"/dev/{name}", "fs": fs, "label": label, **more})


SYSTEM = (disk("sda"), disk("sda1", "vfat", part="c12a7328-f81f-11d2-ba4b-00a0c93ec93b", size="512000000"),
          disk("sda2", "ext4", at="/"))


class Computer:
    def __init__(self, root: Path) -> None:
        self.root, self.home, self.bin = root, root / "home", root / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        # Never run from the repository: there it would set up the repository itself.
        self.script = shutil.copy(INSTALL, root)
        for tool in REAL:
            (self.bin / tool).symlink_to(shutil.which(tool))
        # Not this computer's own kernel and free space: a test runner can be Linux inside Windows, or nearly full.
        self.kernel("6.8.0-60-generic")
        self.room(everywhere=500)
        self.tool("docker", DOCKER)
        self.tool("sudo", SUDO)
        self.tool("git", GIT)
        self.tool("curl", CURL)
        self.tool("ss", '#!/bin/sh\nfor want; do :; done\ngrep -s "${want##*:}" "$FAKE/ports" || true\n')
        self.tool("ip", '#!/bin/sh\ncase "$*" in *route*) echo "1.1.1.1 via 192.168.1.1 dev eth0 src $(cat "$FAKE/ip") uid 0" ;;'
                        '\n*) echo "2: eth0 inet $(cat "$FAKE/ip")/24 scope global eth0" ;; esac\n')
        self.user(1000)
        self.put("docker", DOCKER).chmod(0o755)
        self.put("compose", "2.40.0\n")
        self.put("health", "healthy\n")
        self.put("token", TOKEN)
        self.put("ip", "192.168.1.21")
        self.put("sys_vendor", "ASUS\n")
        self.put("docker-compose.yml", "name: clearstream\n")

    def tool(self, name: str, text: str) -> None:
        (self.bin / name).unlink(missing_ok=True)  # it can be a link to the real one, and CI is root
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def put(self, name: str, text: str = "") -> Path:
        (self.root / name).write_text(text)
        return self.root / name

    def user(self, number: int) -> None:
        self.tool("id", f'#!/bin/sh\ncase $1 in -un) echo sam ;; *) echo {number} ;; esac\n')

    def kernel(self, release: str) -> None:
        self.tool("uname", f'#!/bin/sh\ncase $1 in -r) echo {release} ;; *) echo Linux ;; esac\n')

    def room(self, everywhere: int, drive: int | None = None) -> None:
        """Free space in GB."""
        there = everywhere if drive is None else drive
        self.tool("df", f'#!/bin/sh\ncase "$*" in *static-real*) room={there} ;; *) room={everywhere} ;; esac\n'
                        'case "$1" in -Pm) unit=1024 ;; *) unit=1048576 ;; esac\n'
                        'printf "Filesystem\\nx 1 1 %s\\n" "$((room * unit + 1))"\n')

    def checkout(self) -> Path:
        folder = self.home / "clearstream"
        (folder / "app").mkdir(parents=True)
        (folder / "app/main.py").touch()
        (folder / "docker-compose.yml").write_text("name: clearstream\n")
        shutil.copy(INSTALL, folder)
        return folder

    def drives(self, *lines: str) -> Path:
        """Gives it systemd and these drives. Returns the folder that stands for the drive that gets connected."""
        self.tool("lsblk", '#!/bin/sh\ncat "$FAKE/lsblk"\n')
        self.tool("findmnt", '#!/bin/sh\nfor dev; do :; done\nsed -n "s|^$dev ||p" "$FAKE/mounts" | grep .\n')
        self.tool("systemctl", SYSTEMCTL)
        self.tool("systemd-escape", r"""#!/bin/sh
printf '%s%s\n' "$(printf '%s' "$3" | sed 's|^/||; s|/$||; s/-/\\x2d/g; s/ /\\x20/g; s|/|-|g')" ".${2#--suffix=}"
""")
        self.tool("setpriv", '#!/bin/sh\necho "in $(pwd): setpriv $*" >>"$FAKE/calls"\nshift 3\nexec "$@"\n')
        self.tool("chown", "#!/bin/sh\n")
        self.tool("umount", '#!/bin/sh\n[ ! -e "$FAKE/busy" ]\n')
        self.tool("modinfo", "#!/bin/sh\nexit 1\n")
        for folder in ("srv", "proc", "run/systemd/system", "etc/systemd/system", "drive"):
            (self.root / folder).mkdir(parents=True)
        self.put("proc/filesystems", "nodev\tproc\n\text4\n\tntfs3\n")
        self.put("mounts")
        self.put("lsblk", "\n".join((*SYSTEM, *lines)) + "\n")
        return self.root / "drive"

    @property
    def units(self) -> dict[str, str]:
        """The mount units by the folder they make, without the test's own folder in front."""
        found = {}
        for file in (self.root / "etc/systemd/system").iterdir():
            text = file.read_text().replace(str(self.root), "")
            if "Where=" not in text:  # the set-up page's helper
                continue
            found[text.split("Where=")[1].split("\n")[0]] = text
        return found

    @property
    def helper(self) -> list[str]:
        """What the set-up page's helper has on this computer."""
        there = [*(self.root / "etc/systemd/system").glob("static-drives*"), *(self.root / "srv").glob("static-helper"),
                 *(self.root / "usr/local/lib/static").glob("*")]
        return sorted(each.name for each in there)

    def ask(self, line: str) -> tuple[int, list[str]]:
        """One question to the installed helper, as systemd starts it for the app."""
        me = (self.bin / "id").read_text()
        self.user(0)
        done = subprocess.run(["/bin/sh", self.root / "usr/local/lib/static/drives.sh", "--drive-helper", "1000", "1000"],  # noqa: S603
                              cwd="/", env=self.env(), text=True, input=line, stdout=subprocess.PIPE, timeout=60, check=False)
        self.tool("id", me)
        return done.returncode, done.stdout.splitlines()

    def end(self) -> int:
        """What static-drives-off.service runs."""
        me, copy = (self.bin / "id").read_text(), self.root / "usr/local/lib/static/drives.sh"
        self.user(0)
        done = subprocess.run(["/bin/sh", copy if copy.exists() else self.script, "--drive-helper-off"], cwd="/",  # noqa: S603
                              env=self.env(), stdout=subprocess.PIPE, timeout=60, check=False)
        self.tool("id", me)
        return done.returncode

    @property
    def calls(self) -> str:
        path = self.root / "calls"
        return path.read_text() if path.exists() else ""

    @property
    def settings(self) -> Path:
        return self.home / "clearstream/.env"

    def env(self, **more: str) -> dict[str, str]:
        return {"HOME": str(self.home), "PATH": str(self.bin), "FAKE": str(self.root), "TOKEN": TOKEN, "LANG": "C.UTF-8",
                "TMPDIR": str(self.root), "STATIC_DMI": str(self.root), "STATIC_ROOT": str(self.root), **more}

    def run(self, *flags: str, **more: str) -> subprocess.CompletedProcess[str]:
        """As a script or an AI agent runs it: no terminal."""
        return subprocess.run(["/bin/sh", self.script, *flags], cwd=self.home, env=self.env(**more), text=True,  # noqa: S603
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120, check=False)

    def at_terminal(self, *flags: str, answers: dict[str, str] | None = None, deadline: float = 120,
                    **more: str) -> tuple[int, str]:
        """As a person runs it: each question gets its answer once it is on the screen. The whole run has one deadline
        (as `run` has): a script that keeps printing, or a child of it that holds the terminal open, can't keep the
        test going, and the failure shows the last lines it printed."""
        waiting, said = dict(answers or {}), ""
        ours, theirs = pty.openpty()
        child = subprocess.Popen(["/bin/sh", self.script, *flags], cwd=self.home, env=self.env(**more),  # noqa: S603
                                 stdin=theirs, stdout=theirs, stderr=theirs, start_new_session=True)
        os.close(theirs)
        ends = time.monotonic() + deadline

        def stop(why: str) -> None:
            os.killpg(child.pid, signal.SIGKILL)  # its own session: the script and every child it left running
            last = "\n".join(said.splitlines()[-20:])
            pytest.fail(f"{why} after {deadline:g} s. The last lines it printed:\n{last}")

        try:
            while True:
                left = ends - time.monotonic()
                if left <= 0:
                    stop("it never finished")
                if not select.select([ours], [], [], min(60, left))[0]:
                    stop("it never finished" if ends <= time.monotonic() else "it stopped answering")
                try:
                    part = os.read(ours, 4096)
                except OSError:  # Linux's way to say the other side closed
                    break
                if not part:
                    break
                said += part.decode(errors="replace").replace("\r\n", "\n")
                for question in [q for q in waiting if q in said]:
                    os.write(ours, f"{waiting.pop(question)}\n".encode())
        finally:
            code = child.wait(60)
            os.close(ours)
        assert not waiting, f"never asked {list(waiting)}: {said}"
        return code, said


@pytest.fixture
def computer(tmp_path: Path) -> Computer:
    return Computer(tmp_path)


def test_a_script_that_never_finishes_fails_with_what_it_said(computer: Computer) -> None:
    """The desk's hang (batch 4dfa7c85): each read was bounded, the run was not, so a script that printed a dot every
    few seconds held an xdist worker with no end. The script here starts a child that keeps printing and then waits
    for it, the way install.sh's dots can when their stop is lost."""
    Path(computer.script).write_text('echo "Installing Docker"\n( while :; do printf .; sleep 0.1; done ) & wait\n')
    with pytest.raises(pytest.fail.Exception, match=r"(?s)never finished after 2 s.*Installing Docker\n\.\.\."):
        computer.at_terminal(deadline=2)


def test_without_a_terminal_or_yes_it_only_says_what_it_would_do(computer: Computer) -> None:
    (computer.bin / "docker").unlink()
    done = computer.run()
    assert done.returncode == 2
    assert "Docker's own script from https://get.docker.com and runs it as administrator" in done.stdout
    assert "you can install Docker yourself first" in done.stdout
    assert "Nothing is opened to the internet." in done.stdout
    assert done.stdout.rstrip().endswith("Nothing was changed. Add --yes to go ahead.")
    assert computer.calls == "" and not (computer.home / "clearstream").exists()


def test_dry_run_changes_nothing(computer: Computer) -> None:
    done = computer.run("--dry-run", "--yes")
    assert done.returncode == 0 and "Nothing was changed (--dry-run)." in done.stdout
    assert "up -d" not in computer.calls and "git" not in computer.calls and not (computer.home / "clearstream").exists()


def test_an_empty_computer_with_yes(computer: Computer) -> None:
    (computer.bin / "docker").unlink()
    done = computer.run("--yes")
    assert done.returncode == 0, done.stdout
    assert "Installing Docker done." in done.stdout and "Static is running at http://localhost:8000" in done.stdout
    # Through sudo, and never by giving the account full control of the computer.
    assert "sudo docker compose up -d --build" in computer.calls and "usermod" not in computer.calls
    assert computer.settings.read_text().splitlines()[1:] == QUIET  # nothing else differs from the defaults


def test_the_token_never_reaches_a_script_or_an_agent(computer: Computer) -> None:
    done = computer.run("--yes")
    assert done.returncode == 0 and TOKEN not in done.stdout
    assert "install.sh --setup-link" in done.stdout
    link = computer.run("--setup-link")
    assert link.returncode == 1 and TOKEN not in link.stdout and "only shown in a terminal" in link.stdout


@pytest.mark.parametrize("trouble", ["broken", "never ready"])
def test_a_failure_shows_the_log_without_the_token(computer: Computer, trouble: str) -> None:
    if trouble == "broken":
        computer.put("broken")
    else:
        computer.put("health", "starting\n")
        (computer.bin / "sleep").unlink()
        computer.tool("sleep", "#!/bin/sh\n")
    done = computer.run("--yes")
    assert done.returncode == 1 and TOKEN not in done.stdout
    assert ("no space left on device" if trouble == "broken" else "the database is locked") in done.stdout


def test_a_person_answers_two_questions_and_gets_one_ready_link(computer: Computer) -> None:
    code, said = computer.at_terminal(answers={"Home network? [y/N]": "", "Go ahead? [Y/n]": ""})
    assert code == 0, said
    assert f"http://localhost:8000/#/setup?token={TOKEN}" in said and "192.168.1.21" not in said
    assert "works once and for one hour" in said and computer.settings.read_text().splitlines()[1:] == QUIET


def test_a_link_that_cant_be_made_says_what_to_run(computer: Computer) -> None:
    computer.put("token", "")
    code, said = computer.at_terminal(answers={"Home network? [y/N]": "", "Go ahead? [Y/n]": ""})
    assert code == 1 and "couldn't make a set-up link" in said and "install.sh --setup-link" in said and "token=" not in said


def test_a_drive_name_with_nothing_in_it_is_refused(computer: Computer) -> None:
    for name in ("", " / ", "ü"):
        done = computer.run("--yes", "--drive", name)
        assert done.returncode == 2 and "--list-drives shows them" in done.stdout, name
    assert "up -d" not in computer.calls and not computer.settings.exists()


def test_yes_to_the_home_network(computer: Computer) -> None:
    code, said = computer.at_terminal(answers={"Home network? [y/N]": "y", "Go ahead? [Y/n]": "y"})
    assert code == 0, said
    assert "isn't encrypted" in said and f"http://192.168.1.21:8000/#/setup?token={TOKEN}" in said
    assert "CLEARSTREAM_BIND=0.0.0.0\n" in computer.settings.read_text()
    assert computer.settings.stat().st_mode & 0o077 == 0


def test_no_means_nothing_changes(computer: Computer) -> None:
    code, said = computer.at_terminal(answers={"Home network? [y/N]": "", "Go ahead? [Y/n]": "n"})
    assert code == 1 and "Nothing was changed." in said
    assert not (computer.home / "clearstream").exists() and "up -d" not in computer.calls


@pytest.mark.parametrize(("address", "vendor"), [("203.0.113.9", "ASUS"), ("192.168.1.18", "Amazon EC2"), ("192.168.1.18", "Hetzner")])
def test_a_rented_server_is_never_opened(computer: Computer, address: str, vendor: str) -> None:
    computer.put("ip", address)
    computer.put("sys_vendor", vendor)
    refused = computer.run("--yes", "--home-network")
    assert refused.returncode == 1 and "directly on the internet" in refused.stdout and "up -d" not in computer.calls
    code, said = computer.at_terminal(answers={"Go ahead? [Y/n]": ""}, SSH_CONNECTION=f"198.51.100.7 5000 {address} 22")
    assert code == 0 and "Home network?" not in said and computer.settings.read_text().splitlines()[1:] == QUIET
    assert f"ssh -L 8000:localhost:8000 sam@{address}" in said


def test_an_existing_env_file_is_never_touched(computer: Computer) -> None:
    computer.checkout()
    computer.settings.write_text("PUID=1234\n# mine\n")
    done = computer.run("--yes", "--home-network")
    assert done.returncode == 0, done.stdout
    assert computer.settings.read_text() == "PUID=1234\n# mine\n"
    assert "add this line" in done.stdout and "CLEARSTREAM_BIND=0.0.0.0" in done.stdout
    code, said = computer.at_terminal(answers={"Go ahead? [Y/n]": ""})
    assert code == 0 and "Home network?" not in said


def test_a_second_run_starts_the_same_install(computer: Computer) -> None:
    volumes = computer.home / "clearstream/volumes"
    assert computer.run("--yes").returncode == 0
    volumes.mkdir()
    (volumes / "film.mkv").write_text("mine")
    (computer.root / "token").unlink()  # the account was made meanwhile
    again = computer.run("--yes")
    assert again.returncode == 0, again.stdout
    assert "The account already exists. Sign in there." in again.stdout
    assert computer.calls.count("git clone") == 1 and (volumes / "film.mkv").read_text() == "mine"


@pytest.mark.parametrize("files", ["/srv/static/compose.yml", "", "{here}/docker-compose.yml,/etc/owner.yml"])
def test_another_static_on_this_computer_is_left_alone(computer: Computer, files: str) -> None:
    here = computer.checkout()
    computer.put("files", files.format(here=here))
    done = computer.run("--yes")
    assert done.returncode == 1 and "Another Static is already set up on this computer" in done.stdout
    assert "up -d" not in computer.calls


def test_another_static_is_found_before_a_drive_is_touched(computer: Computer) -> None:
    """Without the docker group it can only be asked for once sudo is open."""
    computer.put("files", "/srv/static/docker-compose.yml")
    computer.put("denied")
    computer.drives(*FILMS)
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 1 and "Another Static is already set up on this computer" in done.stdout
    assert computer.units == {} and "umount" not in computer.calls and "git clone" not in computer.calls


def test_a_folder_that_is_not_static_is_left_alone(computer: Computer) -> None:
    (computer.home / "clearstream").mkdir()
    (computer.home / "clearstream/notes.txt").write_text("mine")
    done = computer.run("--yes")
    assert done.returncode == 1 and "already exists and isn't Static" in done.stdout and "git" not in computer.calls


def test_busy_ports_and_another_user_number(computer: Computer) -> None:
    computer.user(1001)
    computer.put("ports", "8000\n8001\n")
    done = computer.run("--yes")
    assert done.returncode == 0, done.stdout
    assert computer.settings.read_text().splitlines()[1:] == [
        *QUIET, "PUID=1001", "PGID=1001", "CLEARSTREAM_PORT=8010", "CLEARSTREAM_LAN_PORT=8011"]
    assert "Static is running at http://localhost:8010" in done.stdout


def test_docker_this_account_may_not_use_goes_through_sudo(computer: Computer) -> None:
    computer.put("denied")
    done = computer.run("--yes")
    assert done.returncode == 0, done.stdout
    assert "run Docker with sudo" in done.stdout and "sudo docker compose stop" in done.stdout
    computer.put("no-sudo")
    refused = computer.run("--yes")
    assert refused.returncode == 1 and "Run it in a terminal. Nothing was changed." in refused.stdout


def test_a_cloud_account_without_a_password_is_not_asked_for_one(computer: Computer) -> None:
    # Ubuntu's cloud image: sudo runs anything unasked, yet `sudo -v` wants a password that account never had.
    computer.put("denied")
    computer.put("no-password")
    code, said = computer.at_terminal("--this-computer-only", answers={"Go ahead?": "y"})
    assert code == 0, said
    assert "a password is required" not in said and "sudo docker compose up -d --build" in computer.calls


def test_docker_too_old_or_stopped_says_what_to_do(computer: Computer) -> None:
    computer.put("compose", "v2.20.3\n")
    assert "needs Docker Compose 2.24 or newer, and this computer has v2.20.3" in computer.run("--yes").stdout
    computer.put("compose", "5.0.1\n")
    computer.put("stopped")
    stopped = computer.run("--yes")
    assert stopped.returncode == 1 and "sudo systemctl start docker" in stopped.stdout and "up -d" not in computer.calls


def test_an_agent_makes_the_account_from_a_private_file(computer: Computer) -> None:
    secret = computer.put("secret", "movie night 1234\r\nsecond line\n")
    secret.chmod(0o644)
    assert "chmod 600" in computer.run("--yes", "--account-password-file", str(secret)).stdout
    secret.chmod(0o600)
    done = computer.run("--yes", "--account-password-file", str(secret))
    assert done.returncode == 0, done.stdout
    assert "User name: admin" in done.stdout and "movie night" not in done.stdout + computer.calls
    assert (computer.root / "password").read_text() == "movie night 1234"
    secret.write_text("short\n")
    assert "12 characters or more" in computer.run("--yes", "--account-password-file", str(secret)).stdout


def test_sudo_and_unknown_options_are_refused(computer: Computer) -> None:
    computer.user(0)
    assert "Run this without sudo" in computer.run("--yes", SUDO_UID="1000").stdout
    server = computer.run("--yes")  # a rented server's root account
    assert server.returncode == 0 and "run Static as account number 1000, not as root" in server.stdout
    (computer.home / "clearstream/.env").write_text("PUID=1234\n")
    assert "account number 1000" not in computer.run("--yes").stdout
    unknown = computer.run("--everything")
    assert unknown.returncode == 2 and "Unknown option --everything" in unknown.stdout


def test_half_a_download_does_nothing(computer: Computer) -> None:
    text = INSTALL.read_text()
    assert text.rstrip().endswith('main "$@"')
    for tenths in (3, 6, 9):  # a cut between two functions ends without an error; what counts is that nothing ran
        half = computer.put("half.sh", text[: len(text) * tenths // 10].rsplit("\n", 1)[0])
        subprocess.run(["/bin/sh", str(half), "--yes"], cwd=computer.home, env=computer.env(), text=True,  # noqa: S603
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=False)
        assert computer.calls == "" and not list(computer.home.iterdir())


FILMS = (disk("sdb"), disk("sdb1", "ext4", "Films"))
PICK = {"Number? [1]": "2", "Home network? [y/N]": "", "Go ahead? [Y/n]": ""}


def test_a_person_picks_a_drive_by_number(computer: Computer) -> None:
    drive = computer.drives(*FILMS)
    (drive / "Movies").mkdir()
    code, said = computer.at_terminal(answers=PICK)
    assert code == 0, said
    assert "1  This computer's own disk:" in said and "2  Films: 2.0 TB in all" in said
    assert "keep films on the drive Films, in a folder called Static, and never change anything else on it" in said
    assert sorted(each.name for each in drive.iterdir()) == ["Movies", "Static"]
    assert "COMPOSE_FILE=docker-compose.yml:docker-compose.drive.yml\nSTATIC_DRIVE=Films\nSTATIC_DRIVE_ID=id-sdb1\n" \
        in computer.settings.read_text()
    units = computer.units
    assert set(units) == {"/srv/static-real/Films", "/srv/static-real/Films.ro", "/srv/static-drives/Films", "/srv/static-saves/Static"}
    assert "What=/dev/disk/by-uuid/id-sdb1\n" in units["/srv/static-real/Films"]
    # The app only gets the read-only view, and a missing drive never holds up a start.
    # A running container only hears of the first step of a read-only mount, so the app's view starts from one that is
    # read-only already. Without that it could write to every film once the drive had been unplugged and plugged back in.
    for view, source in (("/srv/static-real/Films.ro", "/srv/static-real/Films"),
                         ("/srv/static-drives/Films", "/srv/static-real/Films.ro")):
        assert "Options=bind,ro,nosuid,nodev,noexec,nofail\n" in units[view]
        assert re.search(rf"^What=\S*{re.escape(source)}$", units[view], re.M)
    assert all("nosuid,nodev,noexec,nofail\n" in unit for unit in units.values())
    assert (computer.root / "srv/static-real").stat().st_mode & 0o777 == 0o700


def test_enter_keeps_films_on_the_computers_own_disk(computer: Computer) -> None:
    computer.drives(*FILMS)
    code, said = computer.at_terminal(answers={**PICK, "Number? [1]": ""})
    assert code == 0, said
    assert "keep films on this computer's own disk" in said and computer.units == {} and computer.settings.read_text().splitlines()[1:] == QUIET


def test_a_number_that_is_not_there_is_asked_again(computer: Computer) -> None:
    computer.drives(*FILMS)
    code, said = computer.at_terminal(answers={"Number? [1]": "7", "Type a number from 1 to 2.": "2", "Home network? [y/N]": "",
                                               "Go ahead? [Y/n]": "n"})
    assert code == 1 and "Nothing was changed." in said and computer.units == {}


def test_a_script_names_the_drive_and_a_second_run_leaves_it_alone(computer: Computer) -> None:
    computer.drives(*FILMS)
    plan = computer.run()
    assert plan.returncode == 2 and "(or on another drive, with --drive NAME: Films)" in plan.stdout
    assert computer.units == {}
    assert computer.run("--yes", "--drive", "Films").returncode == 0
    (computer.root / "calls").unlink()
    (computer.root / "lsblk").write_text("\n".join(SYSTEM))  # unplugged since
    again = computer.run("--yes")
    assert again.returncode == 0 and "keep films on the drive Films, as before" in again.stdout, again.stdout
    assert "systemctl" not in computer.calls and len(computer.units) == 4
    other = computer.run("--yes", "--drive", "none")
    assert other.returncode == 1 and "already keeps its films on the drive Films" in other.stdout


def test_a_reinstalled_system_gets_its_drive_back(computer: Computer) -> None:
    computer.drives(*FILMS)
    computer.checkout()
    computer.settings.write_text("COMPOSE_FILE=docker-compose.yml:docker-compose.drive.yml\nSTATIC_DRIVE=Films\nSTATIC_DRIVE_ID=id-sdb1\n")
    assert computer.run("--yes").returncode == 0 and len(computer.units) == 4
    assert computer.run("--uninstall", "--yes").returncode == 0
    computer.put("lsblk", "\n".join(SYSTEM))
    gone = computer.run("--yes")
    assert gone.returncode == 1 and "Is it plugged in and switched on?" in gone.stdout


TWINS = (*FILMS, disk("sdc"), disk("sdc1", "ext4", "Films"))  # two drives, one name


def _uninstalled(computer: Computer) -> None:
    """Static kept its films on sdb1, called Films, and is uninstalled now."""
    computer.drives(*FILMS)
    assert computer.run("--yes", "--drive", "Films").returncode == 0
    assert computer.run("--uninstall", "--yes").returncode == 0 and computer.units == {}


@pytest.mark.parametrize("lines", [TWINS, (*TWINS[2:], *TWINS[:2])])
def test_of_two_drives_with_one_name_only_the_right_one_comes_back(computer: Computer, lines: tuple[str, ...]) -> None:
    _uninstalled(computer)
    computer.put("lsblk", "\n".join((*SYSTEM, *lines)) + "\n")
    settings = computer.settings.read_bytes()
    done = computer.run("--yes")
    assert done.returncode == 0, done.stdout
    assert "What=/dev/disk/by-uuid/id-sdb1\n" in computer.units["/srv/static-real/Films"]
    assert not any("id-sdc1" in unit for unit in computer.units.values()) and computer.settings.read_bytes() == settings


def test_another_drive_with_the_same_name_is_never_taken_for_it(computer: Computer) -> None:
    _uninstalled(computer)
    computer.put("lsblk", "\n".join((*SYSTEM, *TWINS[2:])) + "\n")  # only the other one is plugged in
    (computer.root / "calls").unlink()
    for flags in (("--yes",), ("--yes", "--drive", "Films")):
        done = computer.run(*flags)
        assert done.returncode == 1 and "Is it plugged in and switched on? Another drive with that name is" in done.stdout, done.stdout
        assert computer.units == {} and "compose up" not in computer.calls and "umount" not in computer.calls


def test_a_drive_with_a_new_name_is_still_the_same_drive(computer: Computer) -> None:
    _uninstalled(computer)
    computer.put("lsblk", "\n".join((*SYSTEM, disk("sdb"), disk("sdb1", "ext4", "Cinema"))) + "\n")
    done = computer.run("--yes")
    assert done.returncode == 0, done.stdout
    assert "What=/dev/disk/by-uuid/id-sdb1\n" in computer.units["/srv/static-real/Films"]  # where the app looks


def test_a_drive_that_came_back_as_a_copy_says_so(computer: Computer) -> None:
    _uninstalled(computer)
    computer.put("lsblk", "\n".join((*SYSTEM, *FILMS, disk("sdc"), disk("sdc1", "ext4", "Copy", uuid="id-sdb1"))) + "\n")
    done = computer.run("--yes")
    assert done.returncode == 1 and "can't use the drive Films: another drive here has the same ID" in done.stdout, done.stdout
    assert computer.units == {}


def test_settings_with_only_a_name_need_a_persons_word(computer: Computer) -> None:
    computer.drives(*FILMS)
    computer.checkout()
    computer.settings.write_text("COMPOSE_FILE=docker-compose.yml:docker-compose.drive.yml\nSTATIC_DRIVE=Films")
    done = computer.run("--yes")
    assert done.returncode == 1 and "run this again with --drive Films" in done.stdout and computer.units == {}, done.stdout
    assert computer.run("--yes", "--drive", "Films").returncode == 0 and len(computer.units) == 4
    assert computer.settings.read_text().endswith("\nSTATIC_DRIVE=Films\nSTATIC_DRIVE_ID=id-sdb1\n")  # known from now on


@pytest.mark.parametrize("line", ["STATIC_DRIVE=../Films\nSTATIC_DRIVE_ID=id-sdb1", "STATIC_DRIVE=Films\nSTATIC_DRIVE_ID=../x"])
def test_a_strange_drive_in_the_settings_never_reaches_roots_files(computer: Computer, line: str) -> None:
    computer.drives(*FILMS)
    (computer.checkout() / ".env").write_text(f"COMPOSE_FILE=docker-compose.yml:docker-compose.drive.yml\n{line}\n")
    done = computer.run("--yes")
    assert done.returncode == 1 and "Nothing was changed." in done.stdout and computer.units == {}, done.stdout


def test_a_nearly_full_computer_is_told_before_anything_happens(computer: Computer) -> None:
    computer.room(everywhere=2)
    done = computer.run("--yes")
    assert done.returncode == 1 and "Static needs about 4 GB free" in done.stdout and "has 2 GB" in done.stdout, done.stdout
    assert "compose up" not in computer.calls


def test_linux_inside_windows_is_told_why_it_gets_no_drives(computer: Computer) -> None:
    computer.drives(*FILMS)
    computer.kernel("5.15.167.4-microsoft-standard-WSL2")
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 1 and "this works on Linux itself, not inside Windows" in done.stdout and computer.units == {}


REFUSED = [
    (disk("sdb1", "ntfs", "Win", uuid="A1", part="de94bba4-06d1-4d40-a16a-bfd50179d6ac"), None),
    (disk("sdb1", "swap"), None),
    (disk("sdb1", "vfat", "BOOT", at="/boot/efi"), None),
    (disk("sdb1", "ext4", "Homes", at="/home"), None),
    (disk("sdb1", "crypto_LUKS", "Safe"), "locked with encryption"),
    (disk("sdb1", "linux_raid_member", "nas:0"), "one part of a set of drives"),
    (disk("sdb1", "zfs_member", "tank"), "one part of a set of drives"),
    (disk("sdb1", "LVM2_member"), "one part of a set of drives"),
    (disk("sdb1", "vfat", "CAMERA"), "cannot hold a film larger than 4 GB"),
    (disk("sdb1", "apfs"), "Mac format"),
    (disk("sdb1", "exfat", "Stick"), "cannot read its format (exfat) yet"),
    (disk("sdb1", "ext4", "Tiny", size="2000000000"), "too small"),
    (disk("sdb1"), "Static never formats a drive"),
    (disk("sdb1", "ext4", "Root", uuid="id-sda2"), "same ID"),
    (disk("sdb1", "ext4", "Odd", uuid="../../etc"), "it has no ID"),
]


@pytest.mark.parametrize(("line", "why"), REFUSED, ids=[str(number) for number in range(len(REFUSED))])
def test_drives_it_never_offers(computer: Computer, line: str, why: str | None) -> None:
    computer.drives(disk("sdb"), line)
    listed = computer.run("--list-drives")
    assert listed.returncode == 0, listed.stdout
    offered, _, left_out = listed.stdout.partition("Not offered:")
    assert "/dev/sdb" not in offered
    assert why in left_out if why else "/dev/sdb" not in left_out
    assert "drives a computer starts from" in left_out
    assert computer.units == {}


def test_two_drives_with_one_name_are_both_refused(computer: Computer) -> None:
    computer.drives(*FILMS, disk("sdc"), disk("sdc1", "ext4", "Films"))
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 1 and "another drive here has the same name" in done.stdout and computer.units == {}


def test_a_disk_under_the_running_system_is_never_offered(computer: Computer) -> None:
    # An encrypted system: the disk, the locked part, the volume group and the root volume are four devices.
    computer.drives(disk("sdb"), disk("sdb1", "crypto_LUKS", "Safe"),
                    disk("dm-0", "LVM2_member", on="/dev/sdb1", type="crypt"),
                    disk("dm-1", "ext4", "system", on="/dev/dm-0", type="lvm", at=r"/var\x0a/snap"))
    listed = computer.run("--list-drives").stdout
    assert "/dev/" not in listed


def test_a_strange_name_becomes_a_plain_folder_name(computer: Computer) -> None:
    computer.drives(disk("sdb1", "ext4", r"..\x2f\x24(rm) Séb's films\x22"))
    assert "rm-S-b-s-films:" in computer.run("--list-drives").stdout
    assert computer.run("--yes", "--drive", "rm) Séb's films").returncode == 0
    assert "/srv/static-drives/rm-S-b-s-films" in computer.units


def test_a_windows_drive_uses_ntfs_3g_when_it_is_there(computer: Computer) -> None:
    # ntfs3 refuses a drive that was pulled out while in use; ntfs-3g opens it again.
    computer.tool("mount.ntfs-3g", "#!/bin/sh\nexit 0\n")
    computer.drives(disk("sdb1", "ntfs", "My Passport", uuid="01D8AB"))
    assert computer.run("--yes", "--drive", "My Passport").returncode == 0
    assert "Type=ntfs-3g\n" in computer.units["/srv/static-real/My-Passport"]


def test_a_windows_drive_is_opened_for_the_account_static_runs_as(computer: Computer) -> None:
    computer.user(1001)
    computer.drives(disk("sdb1", "ntfs", "My Passport", uuid="01D8AB"))
    assert computer.run("--yes", "--drive", "My Passport").returncode == 0
    real = computer.units["/srv/static-real/My-Passport"]
    assert "Type=ntfs3\nOptions=uid=1001,gid=1001,umask=027,nosuid" in real
    # Asked from inside the drive: only root can walk the path that leads to it.
    asked = [line for line in computer.calls.splitlines() if line.startswith("in ")]
    assert asked and all("My-Passport: setpriv --reuid=1001 --regid=1001 --clear-groups" in line for line in asked)
    assert not any("static-real" in line.partition(": setpriv")[2] for line in asked)
    # A real NTFS drive said no to account 1001 for a folder root had made.
    assert any("mkdir -m 755 Static" in line for line in asked)


def test_root_never_follows_a_link_put_in_place_of_the_static_folder(computer: Computer) -> None:
    # The account that owns the drive can swap the folder at any moment: root makes it only where that account can't write.
    drive = computer.drives(*FILMS)
    computer.tool("chown", '#!/bin/sh\necho "chown $*" >>"$FAKE/calls"\n')
    assert computer.run("--yes", "--drive", "Films").returncode == 0
    assert (drive / "Static").is_dir()
    assert not [line for line in computer.calls.splitlines()
                if line.startswith(("sudo mkdir", "sudo chown", "sudo chmod")) and "Films/Static" in line]
    saves = computer.units["/srv/static-saves/Static"].split("[Mount]")[0]
    assert "\nConditionPathIsSymbolicLink=!/srv/static-real/Films/Static\n" in saves  # a link that comes later isn't mounted
    assert "Options=rw,errors=remount-ro,nosuid" in computer.units["/srv/static-real/Films"]


def test_root_makes_the_folder_on_a_drive_only_root_may_write(computer: Computer) -> None:
    drive = computer.drives(*FILMS)
    computer.tool("chown", '#!/bin/sh\necho "chown $*" >>"$FAKE/calls"\n')
    computer.tool("setpriv", '#!/bin/sh\ncase "$*" in *mkdir*) exit 1 ;; esac\nshift 3\nexec "$@"\n')
    assert computer.run("--yes", "--drive", "Films").returncode == 0
    assert (drive / "Static").stat().st_mode & 0o777 == 0o755
    changed = [line.split(" /")[0] for line in computer.calls.splitlines()
               if line.startswith(("sudo mkdir", "sudo chown", "sudo chmod")) and "Films/Static" in line]
    assert changed == ["sudo mkdir -m 755", "sudo chown -h 1000:1000"]


def test_only_statics_group_reaches_the_drive(computer: Computer) -> None:
    computer.drives(*FILMS)
    computer.tool("chown", '#!/bin/sh\necho "chown $*" >>"$FAKE/calls"\n')
    assert computer.run("--yes", "--drive", "Films").returncode == 0
    for folder in ("static-drives", "static-saves"):
        assert (computer.root / "srv" / folder).stat().st_mode & 0o777 == 0o750
    assert "chown 0:1000 " in computer.calls


def test_an_account_that_is_not_a_number_never_reaches_roots_files(computer: Computer) -> None:
    computer.drives(*FILMS)
    (computer.checkout() / ".env").write_text("PUID=1000,suid\nPGID=1000\nSTATIC_DRIVE=Films\n"
                                                "COMPOSE_FILE=docker-compose.yml:docker-compose.drive.yml\n")
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 1 and "have to be plain numbers" in done.stdout, done.stdout
    assert computer.units == {} and "compose up" not in computer.calls


def test_settings_that_only_half_name_the_drive_are_not_passed_over(computer: Computer) -> None:
    computer.drives(*FILMS)
    (computer.checkout() / ".env").write_text("STATIC_DRIVE=Films\n")
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 1 and "COMPOSE_FILE=docker-compose.yml:docker-compose.drive.yml" in done.stdout, done.stdout
    assert computer.units == {} and "compose up" not in computer.calls


def test_naming_the_drive_chosen_on_the_set_up_page_again_changes_nothing(computer: Computer) -> None:
    """That drive is in the app's own note, not in .env, which is right for it and not a half-written setting."""
    computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0 and computer.ask("use id-sdb1\n")[0] == 0
    env = computer.home / "clearstream/.env"
    before = env.read_text()
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 0 and "keep films on the drive Films, as before" in done.stdout, done.stdout
    assert env.read_text() == before and len(computer.units) == 4


def test_settings_kept_somewhere_that_is_away_are_not_passed_over(computer: Computer) -> None:
    computer.drives(*FILMS)
    (computer.checkout() / ".env").symlink_to(computer.root / "gone")
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 1 and "already keeps its films on this computer's own disk" in done.stdout, done.stdout
    assert computer.units == {} and "compose up" not in computer.calls


def test_a_name_with_a_line_break_never_reaches_roots_files(computer: Computer, tmp_path: Path) -> None:
    computer.drives(disk("sdb1", "ext4", "Films", uuid="id\nExecStart=x"))
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 1 and computer.units == {}, done.stdout
    # The list of drives turned that one away. The last check before a file of root's is written does so by itself too.
    script = INSTALL.read_text(encoding="utf-8")
    code = script[script.index("NEWLINE='"):script.index("connect_drive() {")]
    units = tmp_path / "root-units"
    units.mkdir()
    for place, wrote in (("/srv/a", True), ("/srv/a\nExecStart=x", False)):
        out = subprocess.run(  # noqa: S603 - this repository's own script
            ["sh", "-c", 'die() { echo "$1"; exit 1; }; unit_for() { echo u; }; as_root() { "$@" >/dev/null; echo wrote; }\n'  # noqa: S607
             + code + 'mount_unit "$1" /dev/x ext4 rw a b', "sh", place],
            env={"PATH": os.environ["PATH"], "UNITS": str(units), "OURS": "# ours", "DRIVE": "Films"},
            capture_output=True, text=True, check=False)
        assert ("wrote" in out.stdout) is wrote and ("line break" in out.stdout) is not wrote, out
        if wrote:
            (units / "u").unlink()
    assert list(units.iterdir()) == []


def test_a_very_long_name_is_cut(computer: Computer) -> None:
    # btrfs allows 255 characters.
    computer.drives(disk("sdb1", "btrfs", "a" * 63 + "-" + "b" * 100))
    assert f"  {'a' * 63}:" in computer.run("--list-drives").stdout


def _in_fstab(computer: Computer, drive: Path) -> None:
    """The system connects sdb1 by itself."""
    place = computer.root / "mnt-films"
    place.symlink_to(drive)
    computer.put("mounts", f"/dev/sdb1 / {place}\n")
    computer.put("fstab", str(place)[1:].replace("-", r"\x2d").replace("/", "-") + ".mount\n")


def test_a_drive_the_system_connects_is_used_where_it_is(computer: Computer) -> None:
    drive = computer.drives(disk("sdb1", "ext4", "Films", at="/mnt/films"))
    _in_fstab(computer, drive)
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 0 and "where your system already connects it" in done.stdout, done.stdout
    assert set(computer.units) == {"/srv/static-real/Films.ro", "/srv/static-drives/Films", "/srv/static-saves/Static"}
    assert "What=/mnt-films\n" in computer.units["/srv/static-real/Films.ro"]


def test_a_drive_opened_on_the_desktop_is_closed_first_or_left_when_busy(computer: Computer) -> None:
    computer.drives(*FILMS)
    computer.put("mounts", "/dev/sdb1 / /media/sam/Films\n")
    computer.put("busy")
    done = computer.run("--yes", "--drive", "Films")
    assert "unmount it from the desktop first: it goes away at /media/sam/Films" in done.stdout
    assert done.returncode == 1 and "is in use at /media/sam/Films" in done.stdout and computer.units == {}
    (computer.root / "busy").unlink()
    assert computer.run("--yes", "--drive", "Films").returncode == 0


@pytest.mark.parametrize("trouble", ["wont-start", "windows", "link", "taken", "full"])
def test_a_drive_that_does_not_fit_leaves_nothing_behind(computer: Computer, trouble: str) -> None:
    drive = computer.drives(disk("sdb1", "ntfs", "Films"))
    words = {"wont-start": "Windows may have left it half open", "windows": "has a Windows or Linux system on it",
             "link": "is a link to somewhere else", "taken": "already has something called Static", "full": "The drive Films is full."}
    if trouble == "wont-start":
        computer.put("wont-start")
    elif trouble == "windows":
        (drive / "Windows/System32").mkdir(parents=True)
    elif trouble == "link":
        (drive / "Static").symlink_to("/etc")
    elif trouble == "taken":
        (drive / "Static").write_text("mine")
    else:
        computer.room(everywhere=95, drive=0)
    before = sorted(drive.rglob("*"))
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 1 and words[trouble] in done.stdout, done.stdout
    assert computer.units == {} and list((computer.root / "srv").iterdir()) == []
    assert sorted(drive.rglob("*")) == before and "compose up" not in computer.calls


def test_a_nearly_full_drive_of_films_is_taken_with_a_word(computer: Computer) -> None:
    """#86: the first stranger's drive had films on it and 2 GB free, and was refused after "Go ahead"."""
    computer.drives(*FILMS)
    computer.room(everywhere=95, drive=2)
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 0 and "The drive Films is nearly full. The films on it will play" in done.stdout, done.stdout
    computer.room(everywhere=95, drive=40)
    again = computer.run("--yes")
    assert again.returncode == 0 and "nearly full" not in again.stdout, again.stdout


def test_a_unit_that_is_not_ours_is_left_alone(computer: Computer) -> None:
    computer.drives(*FILMS)
    name = str(computer.root / "srv/static-saves/Static")[1:].replace("-", r"\x2d").replace("/", "-") + ".mount"
    theirs = computer.put(f"etc/systemd/system/{name}", "[Mount]\nWhere=/srv/static-saves/Static\n")
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 1 and "isn't Static's" in done.stdout
    assert list(computer.units) == ["/srv/static-saves/Static"] and theirs.read_text().startswith("[Mount]")


def test_uninstall_keeps_the_films_and_the_settings(computer: Computer) -> None:
    drive = computer.drives(*FILMS)
    assert computer.run("--yes", "--drive", "Films").returncode == 0
    (drive / "Static/film.mkv").write_text("film")
    plan = computer.run("--uninstall")
    assert plan.returncode == 2 and len(computer.units) == 4 and "every film on the drive Films" in plan.stdout
    done = computer.run("--uninstall", "--yes")
    assert done.returncode == 0, done.stdout
    assert "docker compose -p clearstream down\n" in computer.calls  # never -v
    assert computer.units == {} and list((computer.root / "srv").iterdir()) == []
    assert (drive / "Static/film.mkv").read_text() == "film" and computer.settings.exists()
    assert computer.run("--yes").returncode == 0 and len(computer.units) == 4  # and back again


@pytest.mark.parametrize(("kind", "why"), [("Docker Desktop []", "Docker Desktop can't reach"), ("Debian [name=rootless]", "without root")])
def test_a_docker_that_cannot_see_new_drives_says_so(computer: Computer, kind: str, why: str) -> None:
    computer.drives(*FILMS)
    computer.put("kind", kind)
    done = computer.run("--yes", "--drive", "Films")
    assert done.returncode == 1 and why in done.stdout and computer.units == {}
    assert computer.run("--yes").returncode == 0  # its own disk still works


HELPER = ["drives.sh", "static-drives-off.service", "static-drives-off.timer", "static-drives.socket", "static-drives@.service",
          "static-helper"]


def test_the_set_up_page_gets_a_helper_when_no_drive_was_chosen(computer: Computer) -> None:
    computer.drives(*FILMS)
    plan = computer.run()
    assert "lets the set-up page list this computer's drives" in plan.stdout and computer.helper == []
    done = computer.run("--yes")
    assert done.returncode == 0, done.stdout
    assert computer.helper == HELPER and computer.units == {}, "no drive is touched before somebody chooses one"
    assert "COMPOSE_FILE=docker-compose.yml:docker-compose.picker.yml\n" in computer.settings.read_text()
    units = computer.root / "etc/systemd/system"
    socket, service = ((units / f"static-drives{kind}").read_text() for kind in (".socket", "@.service"))
    assert "SocketMode=0600\n" in socket and "ListenStream=" in socket and "MaxConnections=1\n" in socket
    assert "/drives.sh --drive-helper 1000 1000\n" in service and "NoNewPrivileges=yes\n" in service
    copy = computer.root / "usr/local/lib/static/drives.sh"
    assert copy.read_bytes() == INSTALL.read_bytes() and copy.stat().st_mode & 0o777 == 0o644
    for each in ("static-drives", "static-saves"):
        assert (computer.root / "srv" / each).stat().st_mode & 0o777 == 0o750, "other accounts stay out of the films"
    # Before the containers start: they hold on to these folders, and Docker would make a missing one its own way.
    assert computer.calls.index("static-helper") < computer.calls.index("compose up")
    # It isn't there for good, and never runs without its end being set.
    timer, off = ((units / f"static-drives-off{kind}").read_text() for kind in (".timer", ".service"))
    assert "OnActiveSec=1d\nPersistent=true\n" in timer and "/drives.sh --drive-helper-off\n" in off
    left = datetime.strptime(deadline(computer), "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
    assert timedelta(hours=23, minutes=50) < left <= timedelta(hours=24)
    assert "enable static-drives-off.timer static-drives.socket" in computer.calls
    assert computer.calls.index("restart static-drives-off.timer") < computer.calls.index("restart static-drives.socket")


def deadline(computer: Computer) -> str:
    text = (computer.root / "etc/systemd/system/static-drives-off.timer").read_text()
    return text.split("OnCalendar=")[1].split("\n")[0]


@pytest.mark.parametrize("why", ["none", "chosen", "no sudo", "no systemd"])
def test_no_helper_when_it_is_not_wanted_or_not_possible(computer: Computer, why: str) -> None:
    if why != "no systemd":
        computer.drives(*FILMS)
    if why == "no sudo":
        computer.put("no-sudo")
    done = computer.run("--yes", *{"none": ["--drive", "none"], "chosen": ["--drive", "Films"]}.get(why, []))
    assert done.returncode == 0, done.stdout
    assert computer.helper == [] and "docker-compose.picker.yml" not in computer.settings.read_text()


def test_the_helper_lists_and_connects_one_drive_once(computer: Computer) -> None:
    drive = computer.drives(*FILMS, disk("sdc"), disk("sdc1", "ext4", "More"), disk("sdd"), disk("sdd1", "crypto_LUKS", "Safe"))
    (drive / "Movies").mkdir()
    assert computer.run("--yes").returncode == 0
    (computer.root / "calls").unlink()
    code, rows = computer.ask("list\n")
    assert code == 0 and rows[-1] == "end"
    assert [row for row in rows if row.startswith("ok|")] == [
        "ok|Films|id-sdb1|ext4|2000398934016|", "ok|More|id-sdc1|ext4|2000398934016|"]
    assert any(row.startswith("no|") and row.endswith("|it is locked with encryption") for row in rows), rows
    assert computer.units == {} and not any("sda" in row for row in rows)
    assert computer.ask("use id-sdb1\n") == (0, ["in|Films", "end"])
    assert set(computer.units) == {"/srv/static-real/Films", "/srv/static-real/Films.ro", "/srv/static-drives/Films", "/srv/static-saves/Static"}
    assert sorted(each.name for each in drive.iterdir()) == ["Movies", "Static"]
    assert computer.ask("list\n") == (0, ["in|Films", "end"])
    assert computer.ask("use id-sdb1\n") == (0, ["in|Films", "end"]), "asked twice: the same answer"
    code, rows = computer.ask("use id-sdc1\n")
    assert code == 1 and rows == ["sorry|Static already keeps films on the drive Films, and can't move them yet."]
    # The ID decides, not the name: this is another drive that is called Films too.
    computer.put("lsblk", "\n".join((*SYSTEM, disk("sde"), disk("sde1", "ext4", "Films"))) + "\n")
    code, rows = computer.ask("use id-sde1\n")
    assert code == 1 and rows == ["sorry|Static already keeps films on the drive Films, and can't move them yet."]
    assert len(computer.units) == 4 and "docker" not in computer.calls


def test_the_helper_does_not_wait_for_somebody_who_says_nothing(computer: Computer) -> None:
    computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0
    (computer.bin / "timeout").unlink()  # a link to the real one
    computer.tool("timeout", '#!/bin/sh\necho "$*" >>"$FAKE/calls"\nexit 124\n')
    assert computer.ask("list\n") == (2, []) and "5 head -n 1" in computer.calls


def test_a_later_run_opens_a_closed_helper_again(computer: Computer) -> None:
    computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0
    (computer.root / "calls").unlink()
    assert computer.run("--yes").returncode == 0 and "sudo" not in computer.calls
    computer.put("socket-closed")  # as systemd leaves it after too many requests
    assert computer.run("--yes").returncode == 0 and "systemctl restart static-drives.socket" in computer.calls


@pytest.mark.parametrize("line", ["", "\n", "LIST\n", "list \n", "use\n", "use \n", "use ../../etc\n", "use id-sdb1 --uninstall\n",
                                  "use id-sdb1|x\n", "use $(id)\n", "use " + "a" * 65 + "\n", "--uninstall\n", "use Films;\n"])
def test_the_helper_answers_nothing_else(computer: Computer, line: str) -> None:
    computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0
    code, words = computer.ask("list\n")
    assert code == 0 and words[-1] == "end", "there is a helper, and it does answer what it may"
    assert computer.ask(line) == (2, []) and computer.units == {}


@pytest.mark.parametrize("wanted", ["id-sda2", "id-sda1", "id-sdd1", "id-sdz1", "Films"])
def test_the_helper_refuses_every_drive_it_does_not_offer(computer: Computer, wanted: str) -> None:
    computer.drives(*FILMS, disk("sdd"), disk("sdd1", "crypto_LUKS", "Safe"))
    assert computer.run("--yes").returncode == 0
    code, rows = computer.ask(f"use {wanted}\n")
    assert code == 1 and len(rows) == 1 and rows[0].startswith("sorry|That drive isn't here any more") and computer.units == {}


def test_a_drive_the_helper_cannot_use_leaves_nothing_behind(computer: Computer) -> None:
    drive = computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0
    (drive / "Static").write_text("mine")
    code, rows = computer.ask("use id-sdb1\n")
    assert code == 1 and len(rows) == 1 and "already has something called Static" in rows[0] and "run this again" not in rows[0]
    assert computer.units == {} and (drive / "Static").read_text() == "mine"
    # The running containers hold on to these two; new ones in their place would stay empty for them.
    assert {"static-drives", "static-saves"} <= {each.name for each in (computer.root / "srv").iterdir()}


def test_the_helper_only_works_for_root(computer: Computer) -> None:
    done = computer.run("--drive-helper", "1000", "1000")
    assert done.returncode == 2 and "Unknown option --drive-helper" in done.stdout


def test_a_later_run_keeps_the_drive_chosen_on_the_page(computer: Computer) -> None:
    computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0
    assert computer.ask("use id-sdb1\n")[0] == 0
    (computer.root / "calls").unlink()
    again = computer.run("--yes")
    assert again.returncode == 0 and "keep films on the drive Films, as before" in again.stdout, again.stdout
    assert "sudo" not in computer.calls and len(computer.units) == 4, "nothing is left to do as root"
    other = computer.run("--yes", "--drive", "none")
    assert other.returncode == 1 and "already keeps its films on the drive Films" in other.stdout


def test_uninstall_takes_the_helper_too_and_keeps_the_films(computer: Computer) -> None:
    drive = computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0
    assert computer.ask("use id-sdb1\n")[0] == 0
    (drive / "Static/film.mkv").write_text("film")
    note = computer.home / "clearstream/volumes/config/clearstream/films-drive"  # as the app keeps it
    note.parent.mkdir(parents=True)
    note.write_text("Films\n")
    plan = computer.run("--uninstall")
    assert "take away the set-up page's drive list" in plan.stdout and "Films" in plan.stdout and computer.helper == HELPER
    done = computer.run("--uninstall", "--yes")
    assert done.returncode == 0, done.stdout
    assert computer.helper == [] and computer.units == {} and list((computer.root / "srv").iterdir()) == []
    ended = computer.calls.index("systemctl stop static-drives@*.service")
    assert ended < computer.calls.rindex("systemctl disable --now "), "no request can connect it again meanwhile"
    assert (drive / "Static/film.mkv").read_text() == "film"
    back = computer.run("--yes")
    assert back.returncode == 0, back.stdout
    assert computer.helper == ["static-helper"] and len(computer.units) == 4, "the same drive again; nobody has to choose"


@pytest.mark.parametrize("lines", [TWINS, (*TWINS[2:], *TWINS[:2])])
@pytest.mark.parametrize("by_system", [False, True])
def test_the_drive_chosen_on_the_page_comes_back_by_its_id(computer: Computer, lines: tuple[str, ...], by_system: bool) -> None:
    """The app's note is only a name. Which drive has it comes from root's own files, even while it's unplugged."""
    drive = computer.drives(*FILMS)
    if by_system:
        _in_fstab(computer, drive)
    assert computer.run("--yes").returncode == 0
    assert computer.ask("use id-sdb1\n")[0] == 0
    note = computer.home / "clearstream/volumes/config/clearstream/films-drive"
    note.parent.mkdir(parents=True)
    note.write_text("Films\n")
    before = computer.settings.read_text()
    computer.put("lsblk", "\n".join((*SYSTEM, *TWINS[2:])) + "\n")  # only the other one is plugged in
    assert "id-sdb1" not in computer.run("--uninstall").stdout and computer.settings.read_text() == before
    assert computer.run("--uninstall", "--yes").returncode == 0 and computer.units == {}
    assert computer.settings.read_text() == before + "STATIC_DRIVE_ID=id-sdb1\n"
    wrong = computer.run("--yes")
    assert wrong.returncode == 1 and "Another drive with that name is, but it's not the same one" in wrong.stdout, wrong.stdout
    assert computer.units == {}
    computer.put("lsblk", "\n".join((*SYSTEM, *lines)) + "\n")
    back = computer.run("--yes")
    assert back.returncode == 0, back.stdout
    assert all(r"dev-disk-by\x2duuid-id\x2dsdb1.device" in unit for unit in computer.units.values()), computer.units
    assert len(computer.units) == (3 if by_system else 4)
    assert computer.settings.read_text() == before + "STATIC_DRIVE_ID=id-sdb1\n"


def _no_helper_was_made(computer: Computer) -> None:
    calls = computer.calls
    assert computer.helper == [] and "picker" not in calls and "static-drives" not in calls
    assert "picker" not in computer.settings.read_text()


def test_an_update_of_an_install_with_a_drive_never_makes_a_helper(computer: Computer) -> None:
    computer.drives(*FILMS)
    assert computer.run("--yes", "--drive", "Films").returncode == 0
    settings, units = computer.settings.read_bytes(), computer.units
    (computer.root / "calls").unlink()
    done = computer.run("--yes")
    assert done.returncode == 0, done.stdout
    _no_helper_was_made(computer)
    assert computer.settings.read_bytes() == settings and computer.units == units


def test_an_update_of_an_install_without_a_drive_never_makes_a_helper(computer: Computer) -> None:
    """Settings from before there was a choice of drives, on a computer with drives to offer."""
    computer.drives(*FILMS)
    settings = b"PUID=1000\nPGID=1000\n"
    (computer.checkout() / ".env").write_bytes(settings)
    done = computer.run("--yes")
    assert done.returncode == 0, done.stdout
    _no_helper_was_made(computer)
    assert computer.settings.read_bytes() == settings and computer.units == {}


def test_a_helper_that_fails_still_says_so(computer: Computer) -> None:
    computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0
    computer.tool("awk", "#!/bin/sh\nexit 1\n")
    code, words = computer.ask("list\n")
    assert code != 0 and words == ["sorry|Something went wrong on this computer. Try again."]


END = "systemctl start --no-block static-drives-off.service"


def test_the_helper_ends_itself_once_a_drive_is_connected(computer: Computer) -> None:
    computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0
    assert computer.ask("list\n")[0] == 0 and computer.ask("use id-nothing\n")[0] == 1
    assert END not in computer.calls, "nothing is connected yet"
    assert computer.ask("use id-sdb1\n") == (0, ["in|Films", "end"])
    assert computer.calls.count(END) == 1
    assert computer.ask("list\n") == (0, ["in|Films", "end"]) and computer.calls.count(END) == 2, "a first try that failed"
    computer.put("asking", "one\ntwo\n")  # it is still answering, for two seconds
    assert computer.end() == 0
    assert computer.helper == ["static-helper"], "the containers hold on to this folder"
    assert len(computer.units) == 4 and (computer.root / "srv/static-drives/Films").is_dir(), "the drive stays connected"
    asked = computer.calls.split("systemctl disable --now static-drives.socket")[1]
    assert asked.count("systemctl is-active --quiet static-drives@*.service") == 3
    assert asked.index("is-active") < asked.index("systemctl stop static-drives@*.service")
    (computer.root / "calls").unlink()
    again = computer.run("--yes")
    assert again.returncode == 0 and "keep films on the drive Films, as before" in again.stdout, again.stdout
    assert "sudo" not in computer.calls and computer.helper == ["static-helper"]
    assert computer.end() == 0, "a second time does nothing"
    done = computer.run("--uninstall", "--yes")
    assert done.returncode == 0 and computer.units == {} and list((computer.root / "srv").iterdir()) == [], done.stdout


def test_a_helper_whose_day_is_over_only_comes_back_when_asked_for(computer: Computer) -> None:
    computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0
    first = deadline(computer)
    copy = computer.root / "usr/local/lib/static/drives.sh"
    timer = computer.root / "etc/systemd/system/static-drives-off.timer"
    timer.write_text(timer.read_text().replace(first, "2026-01-02 03:04:05 UTC"))
    copy.write_text("an older copy")
    assert computer.run("--yes").returncode == 0
    assert copy.read_bytes() == INSTALL.read_bytes() and deadline(computer) == "2026-01-02 03:04:05 UTC", "newer, but not longer"
    assert computer.end() == 0 and computer.helper == ["static-helper"] and computer.units == {}
    (computer.root / "calls").unlink()
    plan = computer.run("--dry-run")
    assert "small system service" not in plan.stdout, plan.stdout
    assert computer.run("--yes").returncode == 0
    assert computer.helper == ["static-helper"] and "sudo" not in computer.calls

    only = computer.run("--offer-drives", "--dry-run")
    assert only.returncode == 0 and "Nothing was changed" in only.stdout and computer.helper == ["static-helper"]
    back = computer.run("--offer-drives")
    assert back.returncode == 0 and "Run setup again" in back.stdout, back.stdout
    assert computer.helper == HELPER and deadline(computer) >= first and "compose" not in computer.calls.split("sudo")[-1]
    timer.write_text(timer.read_text().replace(deadline(computer), "2026-01-02 03:04:05 UTC"))
    assert computer.run("--offer-drives").returncode == 0 and deadline(computer) >= first, "a new day when asked for again"
    assert computer.ask("use id-sdb1\n") == (0, ["in|Films", "end"])
    late = computer.run("--offer-drives")
    assert late.returncode == 1 and "already keeps its films on the drive Films" in late.stdout


def test_the_drives_are_offered_again_only_where_the_page_can_ask(computer: Computer) -> None:
    computer.drives(*FILMS)
    nothing = computer.run("--offer-drives")
    assert nothing.returncode == 1 and "There is no Static in" in nothing.stdout
    assert computer.run("--yes", "--drive", "none").returncode == 0
    left_out = computer.run("--offer-drives")
    assert left_out.returncode == 1 and computer.helper == [], left_out.stdout
    line = "COMPOSE_FILE=docker-compose.yml:docker-compose.picker.yml"
    assert f"  {line}\n" in left_out.stdout
    with computer.settings.open("a") as settings:
        settings.write(line + "\n")
    early = computer.run("--offer-drives")
    assert early.returncode == 1 and "isn't set up on this computer now" in early.stdout and computer.helper == []
    assert computer.run("--yes").returncode == 0 and computer.helper == HELPER, "the line, then install.sh, as it says"


def test_uninstall_after_the_day_is_over_leaves_nothing(computer: Computer) -> None:
    computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0 and computer.end() == 0
    done = computer.run("--uninstall", "--yes")
    assert done.returncode == 0 and list((computer.root / "srv").iterdir()) == [] and computer.helper == [], done.stdout


def test_a_helper_without_its_timer_is_still_taken_away(computer: Computer) -> None:
    """systemd turns none of several units off when one of them is missing: the list would go on answering."""
    computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0
    enabled = computer.root / "enabled"
    assert set(enabled.read_text().split()) == {"static-drives.socket", "static-drives-off.timer"}
    (computer.root / "etc/systemd/system/static-drives-off.timer").unlink()
    assert computer.run("--uninstall", "--yes").returncode == 0
    assert "static-drives.socket" not in enabled.read_text() and computer.helper == []


def test_only_root_ends_the_helper(computer: Computer) -> None:
    computer.drives(*FILMS)
    assert computer.run("--yes").returncode == 0
    done = computer.run("--drive-helper-off")
    assert done.returncode == 2 and "Unknown option --drive-helper-off" in done.stdout and computer.helper == HELPER
    computer.user(0)
    assert computer.run("--drive-helper-off", "--yes").returncode == 2 and computer.helper == HELPER


def test_a_service_that_is_not_ours_is_left_alone(computer: Computer) -> None:
    computer.drives(*FILMS)
    theirs = computer.put("etc/systemd/system/static-drives.socket", "[Socket]\n")
    done = computer.run("--yes")
    assert done.returncode == 1 and "isn't Static's" in done.stdout and theirs.read_text() == "[Socket]\n"
    assert computer.run("--uninstall", "--yes").returncode in (0, 1) and theirs.read_text() == "[Socket]\n"


# The dots while a step runs. Each test runs install.sh's own functions, with everything but its last line, at a terminal.
SHELLS = [each for each in ("dash", "bash") if shutil.which(each)]
TRAPS = """
disconnect_drives() { echo "DISCONNECTED"; }
UNDO=true DOTS= LOG=
trap tidy EXIT; trap 'exit 130' INT; trap 'exit 143' TERM
"""
TRACEME, CONT, DETACH, OPTIONS, NEW_CHILD, FORKS, VFORK, ANY_CHILD = 0, 7, 17, 0x4200, 0x4201, 2 | 4 | 8, 2, 0x40000000


def steps(shell: str, tmp: Path, body: str, limit: float = 20, *, hold: bool = False) -> tuple[bool, str]:
    """Run BODY after the installer's functions: did it end by itself, and what was on the screen?

    With hold, each new child waits at its first instruction until a signal is on its way to it or its parent waits for it.
    That is the order a busy computer gives now and then.
    """
    text = INSTALL.read_text().rstrip("\n").rsplit("\n", 1)
    assert text[1].startswith("main ")
    libc = ctypes.CDLL(None, use_errno=True)
    libc.ptrace.argtypes = [ctypes.c_long] * 4
    ours, theirs = pty.openpty()
    pid = os.fork()
    if pid == 0:
        try:
            os.setsid()
            for number in (0, 1, 2):
                os.dup2(theirs, number)
            if hold:
                libc.ptrace(TRACEME, 0, 0, 0)
            os.execvpe(shell, [shell, "-c", text[0] + TRAPS + body], {**os.environ, "TMPDIR": str(tmp)})  # noqa: S606
        finally:
            os._exit(126)
    os.close(theirs)
    if hold:
        os.waitpid(pid, 0)
        assert libc.ptrace(OPTIONS, pid, 0, FORKS) == 0, "this computer doesn't let a test hold a process"
        libc.ptrace(CONT, pid, 0, 0)

    def state(who: int) -> dict[str, str]:
        return dict(line.split(":\t", 1) for line in Path(f"/proc/{who}/status").read_text().splitlines() if ":\t" in line)

    held: dict[int, bool] = {}  # each new child, and whether its parent stands still until it goes on (vfork)
    said, ended, until = b"", False, time.monotonic() + limit
    try:
        while time.monotonic() < until:
            if select.select([ours], [], [], 0.002)[0]:
                try:
                    said += os.read(ours, 4096)
                except OSError:  # Linux's way to say nobody has the terminal open any more
                    ended = True
                    break
            if pid:
                done, status = os.waitpid(pid, os.WNOHANG)
                if done and os.WIFSTOPPED(status):
                    if status >> 16:
                        child = ctypes.c_ulong()
                        libc.ptrace(NEW_CHILD, pid, 0, ctypes.addressof(child))
                        held[child.value] = status >> 16 == VFORK
                    libc.ptrace(CONT, pid, 0, 0 if status >> 16 or os.WSTOPSIG(status) == signal.SIGTRAP else os.WSTOPSIG(status))
                elif done:
                    pid = 0
            for child, needed in list(held.items()):
                done, status = os.waitpid(child, os.WNOHANG | ANY_CHILD)
                if done and not os.WIFSTOPPED(status):  # KILL ends it even while it is held
                    del held[child]
                    continue
                now = state(child)
                coming = int(now["ShdPnd"], 16) | int(now["SigPnd"], 16)
                needed = needed or not pid or bool(coming & 1 << signal.SIGTERM - 1) or state(pid)["State"].startswith("S")
                # A KILL can come in just before it is let go: then the next round sees its end
                if now["State"].startswith("t") and needed and libc.ptrace(DETACH, child, 0, 0) == 0:
                    del held[child]
    finally:
        if pid:
            os.killpg(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        os.close(ours)
    return ended, said.decode(errors="replace").replace("\r\n", "\n")


@pytest.mark.parametrize("shell", SHELLS)
def test_the_dots_stop_when_a_step_ends_at_once(shell: str, tmp_path: Path) -> None:
    """A step that ended before the dots had started left the installer waiting for them for ever (dash), or disconnected
    the drives in the middle of an install (bash)."""
    ended, said = steps(shell, tmp_path, 'quietly "Starting Static" true; UNDO=false; echo "next"', hold=True)
    assert ended, f"it never came back: {said}"
    assert said == "Starting Static done.\nnext\n"


@pytest.mark.parametrize("shell", SHELLS)
def test_two_hundred_instant_steps(shell: str, tmp_path: Path) -> None:
    ended, said = steps(shell, tmp_path, 'n=0; while [ $n -lt 200 ]; do quietly "Step" true; n=$((n + 1)); done; UNDO=false', 60)
    assert ended and said == "Step done.\n" * 200


@pytest.mark.parametrize("shell", SHELLS)
def test_a_step_that_fails_at_once_says_why(shell: str, tmp_path: Path) -> None:
    fails = 'no() { echo "no such package"; return 1; }; quietly "Installing Git" no; echo "next"'
    ended, said = steps(shell, tmp_path, f"UNDO=false; {fails}", hold=True)
    log = next(tmp_path.iterdir())
    assert ended and said == ("Installing Git\n\nThat did not work. The last lines were:\nno such package\n"
                              f"\nAll of it is in {log}\n")


@pytest.mark.parametrize("shell", SHELLS)
def test_the_dots_stop_with_the_installer(shell: str, tmp_path: Path) -> None:
    """Ctrl-C while --uninstall stops Static: the dots don't hear it, and nobody is left to stop them."""
    ended, said = steps(shell, tmp_path, """sleep() { command sleep 0.02; }
( quietly "Stopping Static" sh -c "sleep 0.5; kill -9 $$ \\$PPID" )""", 10)
    assert ended, f"still going: {said[:80]}"
    assert said.startswith("Stopping Static.")


@pytest.mark.parametrize("shell", SHELLS)
def test_only_the_installer_itself_cleans_up(shell: str, tmp_path: Path) -> None:
    ended, said = steps(shell, tmp_path, """OWED=true LOG=$(mktemp)
( tidy ); echo "$(tidy)$(helper_ends)"; ( helper_ends )
[ -e "$LOG" ] && echo "log kept"
trap helper_ends EXIT""")
    assert ended and said == "\nlog kept\nDISCONNECTED\nsorry|Something went wrong on this computer. Try again.\n"
