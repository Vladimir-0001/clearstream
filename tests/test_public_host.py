"""The public host (docs/PUBLIC-HOST.md): the uptime check says a problem once, and the web server keeps its promises."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
WATCH = ROOT / "scripts" / "demo" / "watch.sh"
FRONT = ROOT / "deployment" / "demo" / "host" / "front.conf"

# Answers like the site while the file "up" exists; the address that tells whether this PC is online, while "online" does.
CURL = """#!/bin/bash
for url; do :; done
case "$url" in
  http://online.test/) [[ -e online ]] ;;
  *) [[ -e up ]] && echo '</html>' ;;
esac
"""


class Host:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        tools = folder / "tools"
        tools.mkdir()
        for name, text in {"curl": CURL, "t3": "#!/bin/bash\ncat >> told\n"}.items():
            (tools / name).write_text(text)
            (tools / name).chmod(0o755)
        (folder / "watch.env").write_text("DOMAIN=site.test\nTHREAD=somebody\nDOORS=site\n")
        self.env = {
            "PATH": f"{tools}:{os.environ['PATH']}",
            "HOME": str(folder),
            "T3": str(tools / "t3"),
            "DEMO_CONF": str(folder),
            "DEMO_SHARE": str(folder),
            "DEMO_WATCH_ONLINE": "http://online.test/",
        }
        self.have("up", "online")

    def have(self, *names: str) -> None:
        for name in ("up", "online"):
            (self.folder / name).unlink(missing_ok=True)
        for name in names:
            (self.folder / name).touch()

    def check(self) -> list[str]:
        """One check; every message sent so far."""
        command = ["bash", str(WATCH), "check"]
        subprocess.run(command, cwd=self.folder, env=self.env, check=True, capture_output=True)  # noqa: S603
        told = self.folder / "told"
        return told.read_text().splitlines() if told.exists() else []


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


def test_a_problem_is_told_once_after_two_misses_and_so_is_the_recovery(host: Host) -> None:
    assert host.check() == []
    host.have("online")
    assert host.check() == [], "one miss can be a hiccup"
    told = host.check()
    assert len(told) == 1 and "https://site.test/ doesn't answer" in told[0]
    assert "demo.site.test" not in told[0], "the demo isn't watched before it is open"
    assert host.check() == told, "the same problem is told once"
    host.have("up", "online")
    told = host.check()
    assert len(told) == 2 and "fine again" in told[1]
    assert host.check() == told


def test_a_pc_that_is_offline_blames_nobody(host: Host) -> None:
    host.have()
    assert [host.check() for _ in range(3)] == [[], [], []]


def test_the_front_writes_no_visitor_down_and_shows_a_page_only_through_an_open_door() -> None:
    front = FRONT.read_text()
    assert "access_log off;" in front
    assert "/srv/static-demo-doors/" in front
    assert {line.split()[1] for line in front.splitlines() if line.strip().startswith("proxy_pass ")} == {
        "http://127.0.0.1:8080;"
    }, "the demo's door is only reached on the host itself"
