"""Day 31, the headless week (docs/OPERATIONS.md "What Clearstream looks after by itself"): what an install left alone
for weeks looks after by itself, one test per rule. The inventory and the Jetson soak behind each rule are in
docs/HEADLESS.md.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import connectors, diskguard, subfinder, watch
from app.db import Database
from app.routers import torrents
from tests.conftest import login
from tests.test_d27_getplay_speed import fake_qbit  # noqa: F401 - fixture
from tests.test_d27_shared_back import _members, _press
from tests.test_local_index import net  # noqa: F401 - the local-index fixture
from tests.test_watch_pack_episode import _fresh, show  # noqa: F401 - fixture

ROOT = Path(__file__).resolve().parents[1]
GB = 1024**3


# ----- 1. every container's log has a size cap


@pytest.mark.parametrize("compose", ["docker-compose.yml", "deployment/beta/docker-compose.yml"])
def test_every_service_caps_its_log(compose: str) -> None:
    """gluetun had no `logging:`, so Docker kept its log forever (about 12 lines per failed health check and restart:
    315 restarts on 11-29, 2,055 on 11-19). Failed before for gluetun."""
    text = (ROOT / compose).read_text()
    anchor = re.search(r"^x-logging: &(\w+)\n((?:[ #].*\n)+)", text, re.M)
    capped = anchor is not None and "max-size:" in anchor.group(2) and "max-file:" in anchor.group(2)
    body = re.search(r"^services:\n((?:(?:  .*)?\n)+)", text, re.M).group(1)
    blocks = re.split(r"^  (?=[a-z][\w-]*:\n)", body, flags=re.M)[1:]  # one per service (CI has no yaml module)
    uncapped = [b.split(":")[0] for b in blocks
                if not (f"logging: *{anchor.group(1)}" in b and capped if anchor else False)
                and not ("max-size:" in b and "max-file:" in b)]
    assert blocks and uncapped == []


# ----- 2. the qBittorrent watchdog works with any VPN provider


def _watchdog(tmp_path: Path, egress: str) -> tuple[str, list[str]]:
    """qbit-watchdog.sh against a fake ``docker``: qBittorrent has 0 DHT nodes and no connection, on a VPN that isn't
    Mullvad (am.i.mullvad.net would answer {"mullvad_exit_ip": false}); ``egress`` is curl's status code from inside
    qBittorrent's namespace. Three checks, so the ordinary rule (CHECKS_NEEDED) is what acts."""
    bin_dir, log = tmp_path / "bin", tmp_path / "docker.log"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "docker"
    fake.write_text(f"""#!/usr/bin/env bash
echo "$*" >> {log}
case "$1 $2" in
  "inspect -f") echo true ;;
  "exec -i") echo '{json.dumps({"conn": "firewalled", "dht": 0, "wanting": 1})}' ;;
  "exec clearstream-gluetun") echo 7 ;;
  "exec clearstream-qbittorrent")
    case "$*" in *mullvad*) echo '{{"mullvad_exit_ip": false}}' ;; *) echo {egress} ;; esac ;;
esac
""")
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "STATE_DIR": str(tmp_path / "state"),
           "NODE": "/bin/true", "CHECKS_NEEDED": "3"}
    script = ROOT / "deployment/qbit-watchdog/qbit-watchdog.sh"
    out = ""
    for _ in range(3):
        out += subprocess.run([shutil.which("bash") or "/bin/bash", str(script)], env=env,  # noqa: S603
                              capture_output=True, text=True, timeout=30, check=True).stdout
    return out, [line for line in log.read_text().splitlines() if line.startswith("restart")]


def test_a_wedged_qbittorrent_is_restarted_on_any_vpn_provider(tmp_path: Path) -> None:
    """Failed before: the check asked am.i.mullvad.net, so on any other provider it never restarted."""
    out, restarts = _watchdog(tmp_path, "200")
    assert restarts == ["restart clearstream-qbittorrent"], out


def test_no_restart_while_the_vpn_itself_is_down(tmp_path: Path) -> None:
    """Guard: no way out through the VPN means Gluetun's fault, not qBittorrent's: the watchdog waits."""
    out, restarts = _watchdog(tmp_path, "000")
    assert restarts == [], out
    assert "no way out through the VPN" in out


def _stale_namespace(tmp_path: Path, gluetun_started: str, gluetun_health: str) -> tuple[str, list[str]]:
    """The WebUI doesn't answer (the probe fails); qBittorrent started at 10:00, Gluetun at ``gluetun_started``."""
    bin_dir, log = tmp_path / "bin", tmp_path / "docker.log"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "docker"
    fake.write_text(f"""#!/usr/bin/env bash
echo "$*" >> {log}
case "$*" in
  "inspect -f {{{{.State.Running}}}}"*) echo true ;;
  *".State.StartedAt"*clearstream-gluetun) echo {gluetun_started} ;;
  *".State.StartedAt"*clearstream-qbittorrent) echo 2026-12-04T10:00:00.1Z ;;
  *".State.Health"*clearstream-gluetun) echo {gluetun_health} ;;
  "exec -i"*) exit 1 ;;
esac
""")
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "STATE_DIR": str(tmp_path / "state"),
           "NODE": "/bin/true"}
    script = ROOT / "deployment/qbit-watchdog/qbit-watchdog.sh"
    out = subprocess.run([shutil.which("bash") or "/bin/bash", str(script)], env=env,  # noqa: S603
                         capture_output=True, text=True, timeout=30, check=True).stdout
    return out, [line for line in log.read_text().splitlines() if line.startswith("restart")]


def test_qbittorrent_left_in_a_restarted_gluetuns_old_network_is_restarted(tmp_path: Path) -> None:
    """The soak's vpn-drop: Gluetun's container restarted, qBittorrent kept the dead namespace for 15 min, and nothing
    healed it (failed before: "leaving it to its own health check", and nothing acts on that health)."""
    out, restarts = _stale_namespace(tmp_path, "2026-12-04T10:30:00.2Z", "healthy")
    assert restarts == ["restart clearstream-qbittorrent"], out


@pytest.mark.parametrize(("started", "health"), [("2026-12-04T09:00:00.2Z", "healthy"),  # Gluetun older: not this
                                                 ("2026-12-04T10:30:00.2Z", "starting")])  # Gluetun not up yet: wait
def test_no_restart_unless_gluetun_restarted_after_it_and_is_healthy(tmp_path: Path, started: str, health: str) -> None:
    """Guard: a WebUI that doesn't answer for another reason is still left to its own health check."""
    out, restarts = _stale_namespace(tmp_path, started, health)
    assert restarts == [], out


def _flapping(tmp_path: Path, runs: int, restart_ok: bool = True) -> tuple[list[str], list[str], Path]:
    """The stale-namespace case again and again (Gluetun flapping): returns the restarts, the alerts (node's
    arguments, one line each) and the state folder."""
    bin_dir, log, alerts = tmp_path / "bin", tmp_path / "docker.log", tmp_path / "alerts.log"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(f"""#!/usr/bin/env bash
echo "$*" >> {log}
case "$*" in
  "inspect -f {{{{.State.Running}}}}"*) echo true ;;
  *".State.StartedAt"*clearstream-gluetun) echo 2026-12-04T10:30:00.2Z ;;
  *".State.StartedAt"*clearstream-qbittorrent) echo 2026-12-04T10:00:00.1Z ;;
  *".State.Health"*clearstream-gluetun) echo healthy ;;
  "exec -i"*) exit 1 ;;
  restart*) {"exit 0" if restart_ok else "echo 'Error: cannot join network of a non running container' >&2; exit 1"} ;;
esac
""")
    (bin_dir / "docker").chmod(0o755)
    node = bin_dir / "node"
    node.write_text(f'#!/usr/bin/env bash\necho "$*" >> {alerts}\n')
    node.chmod(0o755)
    state = tmp_path / "state"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "STATE_DIR": str(state), "NODE": str(node),
           "TUNNEL_COOLDOWN": "0"}
    script = ROOT / "deployment/qbit-watchdog/qbit-watchdog.sh"
    for _ in range(runs):
        subprocess.run([shutil.which("bash") or "/bin/bash", str(script)], env=env,  # noqa: S603
                       capture_output=True, text=True, timeout=30, check=True)
    restarts = [line for line in log.read_text().splitlines() if line.startswith("restart")]
    return restarts, alerts.read_text().splitlines() if alerts.exists() else [], state / "qbit-watchdog"


def test_restarts_stop_at_six_a_day_with_one_urgent_alert(tmp_path: Path) -> None:
    """#390 review S1: a VPN flapping all day restarted qBittorrent (and alerted) every time."""
    restarts, alerts, _ = _flapping(tmp_path, 10)
    assert len(restarts) == 6
    urgent = [a for a in alerts if "--priority 1" in a]
    assert len(urgent) == 1 and "keeps losing the network" in urgent[0]
    assert len(alerts) == 7  # six "restarted", one "stopped there"


def test_a_failed_restart_says_qbittorrent_needs_recreating_and_spends_no_cooldown(tmp_path: Path) -> None:
    """#390 review S2: `docker restart` fails (Gluetun recreated): no last-restart, one urgent "needs recreating"
    alert (not every run), and the script still exits 0 (before: last-restart written first, set -e, silence)."""
    restarts, alerts, state = _flapping(tmp_path, 3, restart_ok=False)
    assert len(restarts) == 3  # it tries again each run: a restart that fails costs nothing
    assert not (state / "last-restart").exists()
    assert len(alerts) == 1 and "--priority 1" in alerts[0] and "needs recreating" in alerts[0]


# ----- 3. old untagged images go after an update


def _prune_module() -> Any:
    spec = importlib.util.spec_from_file_location("prune_images", ROOT / "deployment/prune-images.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _image(i: str, title: str, created: str, tags: list[str] | None = None) -> dict[str, Any]:
    return {"Id": f"sha256:{i}", "Created": created, "RepoTags": tags or [],
            "Config": {"Labels": {"org.opencontainers.image.title": title}}}


def _docker(images: list[dict[str, Any]], used: list[str], removed: list[str]) -> Any:
    def run(args: Any) -> str:
        args = list(args)
        if args[:2] == ["ps", "-aq"]:
            return "c1\nc2\n"
        if args[0] == "inspect":
            return "".join(f"sha256:{u}\n" for u in used)
        if args[0] == "images":
            return "".join(f"{i['Id']}\n" for i in images if not i["RepoTags"])
        if args[:2] == ["image", "inspect"]:
            return json.dumps([i for i in images if i["Id"] in args[2:]])
        if args[0] == "rmi":
            removed.append(args[1])
            return ""
        raise AssertionError(args)
    return run


def test_old_untagged_images_go_keeping_two_rollbacks_and_every_image_in_use() -> None:
    prune = _prune_module()
    app, engine = "Clearstream NAS", "Clearstream opening engine"
    images = [_image("a1", app, "2026-12-01"), _image("a2", app, "2026-12-02"), _image("a3", app, "2026-12-03"),
              _image("a4", app, "2026-11-20"), _image("a5", app, "2026-11-10"),  # a5: a stopped container uses it
              _image("e1", engine, "2026-11-01"), _image("e2", engine, "2026-12-01"), _image("e3", engine, "2026-12-02"),
              _image("x1", "Someone else's app", "2026-01-01"),
              _image("t1", app, "2026-10-01", tags=["clearstream-nas:before-abc"])]
    removed: list[str] = []
    assert prune.main([], run=_docker(images, used=["a3", "a5"], removed=removed)) == 0
    assert removed == ["sha256:e1", "sha256:a4"]  # oldest first; never a tagged, in-use, newest-2 or foreign image


def test_unreadable_docker_lists_remove_nothing() -> None:
    prune = _prune_module()
    removed: list[str] = []

    def broken(args: Any) -> str:
        if next(iter(args)) == "rmi":
            removed.append("x")
        raise subprocess.CalledProcessError(1, "docker")
    assert prune.main([], run=broken) == 0
    assert removed == []


# ----- 4. the downloads disk never fills to its last byte


class GuardQbit:
    """qBittorrent's torrents/pause/resume, with the real client's signatures."""

    def __init__(self, torrents: list[dict[str, Any]]) -> None:
        self.list = torrents
        self.paused: list[list[str]] = []
        self.resumed: list[list[str]] = []
        self.forced: list[list[str]] = []
        self.away = False
        self.their_free: int | None = None  # qBittorrent's own free_space_on_disk (None: it doesn't say)

    async def torrents(self, category: str | None = None) -> list[dict[str, Any]]:
        if self.away:
            raise RuntimeError("qBittorrent away")
        return [dict(t) for t in self.list]

    async def pause(self, hashes: list[str]) -> None:
        self.paused.append(sorted(hashes))
        for t in self.list:
            if t["hash"] in hashes:
                t["state"] = "stoppedDL"

    async def resume(self, hashes: list[str]) -> None:
        self.resumed.append(sorted(hashes))

    async def force_start(self, hashes: list[str], value: bool = True) -> None:
        self.forced.append(sorted(hashes))

    async def free_space(self) -> int | None:
        return self.their_free


def _guard_state(tmp_path: Path, qbit: Any) -> Any:
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    return SimpleNamespace(settings=SimpleNamespace(min_free_bytes=5 * GB, downloads_dir=tmp_path), db=db, qbit=qbit)


def _free(monkeypatch: pytest.MonkeyPatch, box: list[Any]) -> None:
    def usage(_path: Any) -> Any:
        if isinstance(box[0], Exception):
            raise box[0]
        return SimpleNamespace(total=100 * GB, used=100 * GB - box[0], free=box[0])
    monkeypatch.setattr(diskguard.shutil, "disk_usage", usage)


def _torrents() -> list[dict[str, Any]]:
    return [{"hash": "aa", "state": "downloading", "progress": 0.4},
            {"hash": "bb", "state": "stalledDL", "progress": 0.1},
            {"hash": "cc", "state": "stoppedDL", "progress": 0.2},  # the family paused it: stays theirs
            {"hash": "dd", "state": "uploading", "progress": 1.0},  # seeding: never touched
            {"hash": "ee", "state": "error", "progress": 0.7}]  # errored before the disk filled: not the guard's (S4)


@pytest.mark.anyio
async def test_under_the_floor_downloads_pause_and_only_those_resume_with_room(anyio_backend: str, tmp_path: Path,
                                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """Failed before (no guard): a download bigger than the free space filled the disk."""
    qbit, free = GuardQbit(_torrents()), [40 * GB]
    _free(monkeypatch, free)
    state = _guard_state(tmp_path, qbit)
    guard = diskguard.DiskGuard(state)
    assert await guard.check() == "ok" and qbit.paused == [] and guard.note() is None
    free[0] = 4 * GB
    assert await guard.check() == "low"
    assert qbit.paused == [["aa", "bb"]]
    assert guard.paused == {"aa", "bb"}
    assert "downloads are paused" in guard.note() and "4.0 GB free" in guard.note()
    assert "GB free)" not in guard.note(admin=False)  # members see storage coarse (SECURITY.md, day 30)
    # Someone presses Resume while the disk is still low: paused again at the next minute.
    qbit.list[0]["state"] = "downloading"
    await guard.check()
    assert qbit.paused[-1] == ["aa"]
    # Just above the floor isn't enough (no pause/resume every minute) ...
    free[0] = 5 * GB + GB
    assert await guard.check() == "low" and qbit.resumed == []
    # ... the floor plus the margin is: exactly what the guard paused starts again.
    free[0] = 5 * GB + diskguard.RESUME_MARGIN
    assert await guard.check() == "ok"
    assert qbit.resumed == [["aa", "bb"]]
    assert guard.paused == set() and guard.note() is None


@pytest.mark.anyio
async def test_a_restart_remembers_what_the_guard_paused(anyio_backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    qbit, free = GuardQbit(_torrents()), [1 * GB]
    _free(monkeypatch, free)
    state = _guard_state(tmp_path, qbit)
    await diskguard.DiskGuard(state).check()
    again = diskguard.DiskGuard(state)  # the app restarted
    assert again.paused == {"aa", "bb"} and again.low
    free[0] = 50 * GB
    await again.check()
    assert qbit.resumed == [["aa", "bb"]]


@pytest.mark.anyio
async def test_cant_tell_changes_nothing(anyio_backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail closed: an unreadable disk or a qBittorrent that doesn't answer pauses and resumes nothing."""
    qbit, free = GuardQbit(_torrents()), [OSError("stale mount")]
    _free(monkeypatch, free)
    guard = diskguard.DiskGuard(_guard_state(tmp_path, qbit))
    assert await guard.check() == "cant_tell" and qbit.paused == []
    free[0], qbit.away = 1 * GB, True
    assert await guard.check() == "cant_tell" and qbit.paused == [] and guard.paused == set()


@pytest.mark.anyio
async def test_a_copy_someone_is_playing_is_never_paused(anyio_backend: str, tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """#390 review S3: under the floor, Play's copies keep going: force-started ones (forcedDL, or force_start on a
    queued one), cs-forced ones, the copy a Play waits for, a race's copies and one a player opened. Only "zz", an
    ordinary download, is paused. Failed on 407abee0: forced copies were paused and resumed every minute."""
    torrents = [{"hash": "f1", "state": "forcedDL", "progress": 0.1},
                {"hash": "f2", "state": "downloading", "progress": 0.1, "force_start": True},
                {"hash": "t1", "state": "downloading", "progress": 0.1, "tags": "soak, cs-forced"},
                {"hash": "pp", "state": "downloading", "progress": 0.1},  # a Play waits for it
                {"hash": "rr", "state": "stalledDL", "progress": 0.1},  # a race partner
                {"hash": "hh", "state": "downloading", "progress": 0.1},  # the race's press copy
                {"hash": "oo", "state": "downloading", "progress": 0.1},  # a player opened it
                {"hash": "zz", "state": "downloading", "progress": 0.1}]
    qbit, free = GuardQbit(torrents), [1 * GB]
    _free(monkeypatch, free)
    state = _guard_state(tmp_path, qbit)
    state._play_stages = {"PP": {"forced": True}}
    state._races = {"k": SimpleNamespace(copies={"rr": None}, handle="hh")}
    state._partial_gate = SimpleNamespace(openings={"oo": {}})
    guard = diskguard.DiskGuard(state)
    for _ in range(3):
        await guard.check()
    assert qbit.paused == [["zz"]] and guard.paused == {"zz"}  # once: paused, it no longer fetches


@pytest.mark.anyio
async def test_only_downloads_the_full_disk_stopped_are_counted(anyio_backend: str, tmp_path: Path,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """#390 review S4: "ee" was fetching at the last look near the floor and the full disk stopped it: resumed with
    the rest. "ff" had stopped on an error of its own before: left alone (failed on 407abee0: every error counted)."""
    torrents = [{"hash": "aa", "state": "downloading", "progress": 0.4},
                {"hash": "ee", "state": "downloading", "progress": 0.7},
                {"hash": "ff", "state": "error", "progress": 0.2}]
    qbit, free = GuardQbit(torrents), [7 * GB]  # near the floor (5 GB): what fetches is noted
    _free(monkeypatch, free)
    guard = diskguard.DiskGuard(_guard_state(tmp_path, qbit))
    assert await guard.check() == "ok" and qbit.paused == []
    qbit.list[1]["state"] = "error"  # the disk filled before the next look
    free[0] = 0
    assert await guard.check() == "low"
    assert guard.paused == {"aa"} and guard.full == {"ee"}
    free[0] = 50 * GB
    await guard.check()
    assert qbit.resumed == [["aa", "ee"]]


def test_a_download_the_full_disk_stopped_shows_on_the_status_page(authed, client, fake_qbit,  # noqa: F811
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """The soak's download-fills-disk: qBittorrent sat in `error` on a full disk for 20 min while Settings said
    nothing (status "ok" 41 of 41). With the guard, the status's storage_note says so in plain words, and the
    download the disk stopped is resumed with the rest once there's room."""
    state = client.app.state.cs
    monkeypatch.setattr(state.settings, "min_free_bytes", 5 * GB)  # the tests' settings keep no floor (0)
    floor = int(state.settings.min_free_bytes)
    digest = "ab" * 20
    fake_qbit.torrents[digest] = {"hash": digest, "name": "x", "state": "downloading", "progress": 0.4,
                                  "size": 10, "save_path": "/downloads", "category": "", "tags": ""}
    free = [floor + 3 * GB]  # near the floor: the guard notes what fetches
    _free(monkeypatch, free)
    guard = diskguard.service(state)
    client.portal.call(guard.check)
    assert authed.get("/api/system/status").json()["storage_note"] is None
    fake_qbit.torrents[digest]["state"] = "error"  # the disk filled before the next look (a minute later:
    state.qbit._read_cache.clear()  # past the client's 1 s shared read)
    free[0] = 0
    assert client.portal.call(guard.check) == "low", (guard.cant_tell, guard.free)
    status = authed.get("/api/system/status").json()
    note = status["storage_note"]
    assert note and "downloads disk is nearly full" in note and "0.0 GB free" in note
    assert status["downloads_stopped"] == "1 download stopped: disk full"  # the header's line (app.js)
    assert status["qbittorrent"] == "ok"  # it answers: no 10 s polling for a download stuck for days
    assert digest in guard.full


@pytest.mark.anyio
async def test_a_disk_that_fills_between_two_looks_resumes_what_it_stopped(anyio_backend: str, tmp_path: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """#390 re-review: plenty free at one look, full at the next (a fast download): the download the disk stopped
    (qBittorrent's `error`) is resumed once there's room, though the guard never paused it. Failed on 71010fe6: only
    a look near the floor noted what fetched, so it stayed in `error` for good."""
    qbit, free = GuardQbit([{"hash": "aa", "state": "downloading", "progress": 0.4}]), [40 * GB]
    _free(monkeypatch, free)
    guard = diskguard.DiskGuard(_guard_state(tmp_path, qbit))
    assert await guard.check() == "ok"
    qbit.list[0]["state"] = "error"
    free[0] = 0
    assert await guard.check() == "low"
    assert guard.stopped() == "1 download stopped: disk full"
    assert guard.stopped(admin=False) == "Downloads stopped: disk full"
    free[0] = 50 * GB
    assert await guard.check() == "ok"
    assert qbit.resumed == [["aa"]] and guard.stopped() is None


@pytest.mark.anyio
async def test_qbittorrents_own_full_disk_counts_and_is_logged(anyio_backend: str, tmp_path: Path,
                                                              monkeypatch: pytest.MonkeyPatch,
                                                              caplog: pytest.LogCaptureFixture) -> None:
    """#390 re-review: qBittorrent's save path on another volume. The app's folder has room, qBittorrent's disk
    doesn't (its free_space_on_disk, asked after a new error): low, logged, downloads paused. Failed on 71010fe6."""
    torrents = [{"hash": "aa", "state": "downloading", "progress": 0.4},
                {"hash": "bb", "state": "downloading", "progress": 0.2}]
    qbit, free = GuardQbit(torrents), [40 * GB]
    _free(monkeypatch, free)
    guard = diskguard.DiskGuard(_guard_state(tmp_path, qbit))
    await guard.check()
    qbit.list[1]["state"], qbit.their_free = "error", 100 * 1024**2
    with caplog.at_level("WARNING", logger="app.diskguard"):
        assert await guard.check() == "low"
    assert qbit.paused == [["aa"]] and guard.full == {"bb"}
    assert any("qBittorrent reports its downloads disk nearly full" in r.message for r in caplog.records)


@pytest.mark.anyio
async def test_s5_a_play_copy_the_full_disk_stopped_is_force_started_again(anyio_backend: str, tmp_path: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """#390 re-review S5: a force-started Play copy stopped by the full disk is resumed and force-started again with
    room (failed on 71010fe6: forced copies were never noted, so it stayed stopped)."""
    qbit, free = GuardQbit([{"hash": "pf", "state": "forcedDL", "progress": 0.3, "force_start": True}]), [40 * GB]
    _free(monkeypatch, free)
    guard = diskguard.DiskGuard(_guard_state(tmp_path, qbit))
    await guard.check()
    qbit.list[0]["state"] = "error"
    free[0] = 0
    await guard.check()
    assert qbit.paused == []  # never paused: a Play copy
    free[0] = 50 * GB
    await guard.check()
    assert qbit.resumed == [["pf"]] and qbit.forced == [["pf"]]


@pytest.mark.anyio
async def test_an_error_of_its_own_is_the_administrators_line_only(anyio_backend: str, tmp_path: Path,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """A download stopped on its own error with room on the disk: never resumed by the guard; the administrator's
    header says so, a member's says nothing (another account's download is theirs)."""
    qbit, free = GuardQbit([{"hash": "ee", "state": "missingFiles", "progress": 0.5}]), [40 * GB]
    _free(monkeypatch, free)
    guard = diskguard.DiskGuard(_guard_state(tmp_path, qbit))
    assert await guard.check() == "ok"
    assert guard.stopped() == "1 download stopped on an error" and guard.stopped(admin=False) is None
    assert qbit.resumed == []


def test_the_kept_copy_sweep_never_deletes_what_the_guard_paused(show, fake_qbit, media_root) -> None:  # noqa: F811
    """A kept copy paused by the guard (not by the family) sits paused with nothing since: the 30-minute sweep would
    have deleted it unplayed (see test_d29's guard for the family's own pause, still swept)."""
    a, _ = _members(show)
    digest, _ = _press(a, fake_qbit, media_root)
    assert a.post(f"/api/torrents/{digest}/keep").status_code == 204
    state = show.client.app.state.cs
    at = time.time() - torrents.KEEP_SECONDS - 60
    with state.db.connect() as conn:
        conn.execute("UPDATE audit SET created_at=? WHERE action=?", (at, torrents.KEPT))
        conn.execute("UPDATE submissions SET created_at=? WHERE info_hash=?", (at - 60, digest))
    fake_qbit.torrents[digest].update(state="stoppedDL", last_activity=int(at))
    diskguard.service(state).paused.add(digest)
    _fresh(a)
    assert show.client.portal.call(watch.sweep_kept, state) == []
    assert digest in fake_qbit.torrents


# ----- 5. a key that stopped working says so


def test_a_refused_key_is_named_until_it_works_again(tmp_path: Path) -> None:
    store = connectors.Store(tmp_path / "connectors.json")
    db = Database(tmp_path / "db.sqlite3")
    db.initialize()
    state = SimpleNamespace(_connectors=store, db=db)
    assert connectors.keys_note(state) is None
    connectors.refused(store, "tmdb")
    assert connectors.keys_note(state) == "Your TMDB key stopped working. Update it in Settings → Connectors."
    assert store.tested["tmdb"]["error"] == "rejected"  # its Connectors card says "The service refused this key"
    subfinder.pause(db, subfinder.ProviderError(401, "refused"))
    assert connectors.keys_note(state) == ("Your TMDB and OpenSubtitles keys stopped working. Update them in "
                                           "Settings → Connectors.")
    connectors.accepted(store, "tmdb")
    assert connectors.keys_note(state) == "Your OpenSubtitles key stopped working. Update it in Settings → Connectors."


def test_status_tells_the_administrator_only(authed, client) -> None:
    state = client.app.state.cs
    connectors.refused(connectors.of(state), "fanarttv")
    assert "Fanart.tv" in authed.get("/api/system/status").json()["keys_note"]
    login(client)  # the same client, still the administrator: the field is the admin's
    # safe updates (day 31): the key note joins the storage line the page shows (app.js reads storage_note only)
    assert "Fanart.tv" in client.get("/api/system/status").json()["storage_note"]


# ----- #399 review (the desk's carrier of #390): a Play copy that ended, a later pause, a disk that freed itself


@pytest.mark.anyio
async def test_399_b1_a_play_copy_whose_play_ended_is_never_reforced(anyio_backend: str, tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """The reviewer's probe: a Play copy the full disk stopped, whose Play then ended (Back, or sweep_forced's
    force_now(False) dropping cs-forced): with room it resumes in the queue, never force-started again (failed on
    7266413f: re-forced without the tag, so nothing ever un-forced it and the guard never paused it again)."""
    qbit, free = GuardQbit([{"hash": "pf", "state": "forcedDL", "progress": 0.3, "force_start": True,
                             "tags": "cs-forced"}]), [40 * GB]
    _free(monkeypatch, free)
    guard = diskguard.DiskGuard(_guard_state(tmp_path, qbit))
    await guard.check()
    qbit.list[0]["state"] = "error"
    free[0] = 0
    await guard.check()
    assert guard.forced == {"pf"}
    qbit.list[0].update(force_start=False, tags="")  # the Play ended: force start off, the tag gone
    free[0] = 50 * GB
    await guard.check()
    assert qbit.resumed == [["pf"]] and qbit.forced == []


@pytest.mark.anyio
async def test_399_s1_a_pause_after_the_error_wins(anyio_backend: str, tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy the full disk stopped, then paused by someone (a person's Pause, the race putting it to sleep or
    switching away): with room the guard leaves it paused (failed on 7266413f: qBittorrent still showed `error`, so the
    guard resumed it)."""
    torrents = [{"hash": "aa", "state": "downloading", "progress": 0.4},
                {"hash": "bb", "state": "downloading", "progress": 0.4}]
    qbit, free = GuardQbit(torrents), [40 * GB]
    _free(monkeypatch, free)
    state = _guard_state(tmp_path, qbit)
    guard = diskguard.service(state)
    await guard.check()
    for t in qbit.list:
        t["state"] = "error"
    free[0] = 0
    await guard.check()
    assert guard.full == {"aa", "bb"}
    getattr(guard, "released", lambda h: None)("AA")  # the race's sleep or switch-away (absent before #399: a no-op)
    getattr(guard, "released", lambda h: None)("bb")  # the Pause route's own call
    free[0] = 50 * GB
    await guard.check()
    assert qbit.resumed == []


@pytest.mark.anyio
async def test_399_a_play_copy_let_go_while_the_disk_was_full_is_resumed_in_the_queue(
        anyio_backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk's re-check of #399 (B1): Back with /keep, or the race keeping its winner downloading, lets go of a Play
    copy the full disk stopped. Day 29's "leaving the wait keeps downloading": when room returns it's resumed, in the
    queue (never force-started again). Failed on 6cd1ea72: play_released dropped it from the guard, so it sat in
    `error` for good."""
    qbit, free = GuardQbit([{"hash": "pf", "state": "forcedDL", "progress": 0.3, "force_start": True,
                             "tags": "cs-forced"}]), [40 * GB]
    _free(monkeypatch, free)
    state = _guard_state(tmp_path, qbit)
    guard = diskguard.service(state)
    await guard.check()
    qbit.list[0]["state"] = "error"
    free[0] = 0
    await guard.check()
    assert guard.full == {"pf"}
    state._play_stages = {}
    watch.play_released(state, "PF")  # Back with data, or the race's kept winner
    qbit.list[0].update(force_start=False, tags="")  # sweep_forced's force_now(False): off, untagged
    free[0] = 50 * GB
    await guard.check()
    assert qbit.resumed == [["pf"]] and qbit.forced == []


@pytest.mark.anyio
async def test_399_n1_a_disk_that_freed_itself_within_minutes_still_counts(anyio_backend: str, tmp_path: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """The disk was low at one look and had room at the next, and a Play copy (never paused) errored in between:
    a low reading this recent makes it the disk's, so it's resumed and force-started again, never left as "stopped on
    an error" (failed on 7266413f)."""
    qbit, free = GuardQbit([{"hash": "pf", "state": "forcedDL", "progress": 0.3, "force_start": True}]), [40 * GB]
    _free(monkeypatch, free)
    guard = diskguard.DiskGuard(_guard_state(tmp_path, qbit))
    await guard.check()
    free[0] = 0
    assert await guard.check() == "low"  # it was still fetching: Play's, never paused
    qbit.list[0]["state"] = "error"
    free[0] = 50 * GB  # freed before the next look
    await guard.check()
    assert qbit.resumed == [["pf"]] and qbit.forced == [["pf"]]
    assert guard.stopped() is None
