"""Day 31: the watchdog's second round (deployment/host-helper/clearstream_helper.py, rules.json; docs/SELF-HEALING.md
"outside-access-slow" and "Disk, tier 2").

Fakes for the host side, as tests/test_d30_host_helper.py (its FakeRunner, Clock and the helper module are reused).
The first-MB probe's own test runs against an HTTP server on 127.0.0.1: no request leaves this machine.
"""

from __future__ import annotations

import http.server
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.test_d30_host_helper import HELPER_PATH, Clock, FakeRunner, helper

RULES = helper.load_rules(HELPER_PATH.with_name("rules.json"))
SLOW = next(r for r in RULES if r["name"] == "outside-access-slow")
IDLE = "cloudflared_tunnel_ha_connections 4\ncloudflared_tunnel_concurrent_requests_per_tunnel 0\n"
BUSY = "cloudflared_tunnel_ha_connections 4\ncloudflared_tunnel_concurrent_requests_per_tunnel 2\n"


class DoorRunner(FakeRunner):
    def __init__(self) -> None:
        super().__init__()
        self.metrics = IDLE
        self.public: float | None = 0.8  # 2026-12-04's calibration: 0.73-0.95 s
        self.tailnet: float | None = 0.013
        self.probed: list[str] = []
        self.total = 1000  # cloudflared_tunnel_total_requests: the probe's own 3 per public probe, plus outsiders'
        self.outside_per_check = 0

    def first_mb(self, base: str) -> float | None:
        self.probed.append(base)
        if base == helper.PUBLIC_URL:
            self.total += len(helper.PROBE_PATHS)
        return self.public if base == helper.PUBLIC_URL else self.tailnet

    def get(self, url: str, timeout: float = 2.0) -> str | None:
        metrics = super().get(url, timeout)
        if metrics is None:
            return None
        self.total += self.outside_per_check
        return f"{metrics}cloudflared_tunnel_total_requests {self.total}\n"


def _app_db(path: Path, watching: int, now: float) -> Path:
    import sqlite3
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE user_playback(username TEXT, media_id INT, position REAL, duration REAL, "
                   "updated_at REAL)")
        db.executemany("INSERT INTO user_playback VALUES(?, 1, 10, 100, ?)",
                       [(f"account-{i}", now - 5) for i in range(watching)] + [("earlier", now - 3600)])
    return path


@pytest.fixture
def doors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, clock: Clock) -> None:
    monkeypatch.setattr(helper, "PUBLIC_URL", "https://public.example")
    monkeypatch.setattr(helper, "TAILNET_URL", "https://tailnet.example:8451")
    monkeypatch.setattr(helper, "APP_DB", str(_app_db(tmp_path / "app.sqlite3", 0, clock.now)))


@pytest.fixture
def runner() -> DoorRunner:
    return DoorRunner()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def host(tmp_path: Path, runner: DoorRunner, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(helper, "QBIT_WATCHDOG_STATE", tmp_path / "qbit-watchdog")
    return helper.Host(runner, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)


def checks(host: Any, clock: Clock, minutes: int, rule: dict[str, Any] = SLOW) -> list[str]:
    out = []
    for _ in range(minutes):
        out.append(helper.watchdog(host, [rule])[rule["name"]])
        clock.tick(60)
    return out


# ----- the probe itself


@pytest.fixture
def door() -> Iterator[tuple[str, dict[str, Any]]]:
    behaviour: dict[str, Any] = {"status": 200, "delay": 0.0, "size": 400 * 1024}

    class Static(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            behaviour.setdefault("paths", []).append(self.path)
            behaviour.setdefault("headers", []).append(dict(self.headers))
            time.sleep(behaviour["delay"])
            body = b"x" * behaviour["size"]
            self.send_response(behaviour["status"])
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Static)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", behaviour
    server.shutdown()


def test_first_mb_times_a_mb_of_the_apps_own_static_files_uncached_and_uncompressed(door: Any) -> None:
    url, seen = door
    took = helper.first_mb(url)
    assert took is not None and 0 < took < 5
    assert [p.split("?")[0] for p in seen["paths"]] == list(helper.PROBE_PATHS)  # 3 x 400 KB: past 1 MB on the third
    tags = {p.split("first-mb=")[1] for p in seen["paths"]}
    assert len(tags) == 1 and len(next(iter(tags))) == 12  # one fresh tag per probe: no cache answers
    assert all(h.get("Accept-Encoding") == "identity" for h in seen["headers"])


def test_first_mb_is_none_when_the_door_refuses_or_is_too_slow(door: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    url, behaviour = door
    behaviour["status"] = 502
    assert helper.first_mb(url) is None
    behaviour.update(status=200, delay=3.0)
    assert helper.first_mb(url, timeout=1.0) is None  # the timing lint: a whole second of room, a door three times slower


# ----- rule "outside-access-slow"


def test_a_healthy_tunnel_is_never_restarted(doors: None, host: Any, runner: DoorRunner, clock: Clock) -> None:
    assert set(checks(host, clock, 60)) == {"ok"}
    assert runner.changes() == []


def test_the_doors_are_probed_once_per_5_minutes_however_often_the_rule_runs(doors: None, host: Any,
                                                                          runner: DoorRunner, clock: Clock) -> None:
    checks(host, clock, 30)
    assert len(runner.probed) == 2 * 6  # both doors, every 5 min, over 30 one-minute runs


def test_a_slow_tunnel_with_a_fast_tailnet_is_restarted_after_15_min_while_idle(doors: None, host: Any,
                                                                             runner: DoorRunner, clock: Clock) -> None:
    runner.public = 2.6  # 12-03's worst segment: 2.3 s
    seen = checks(host, clock, 20)
    assert seen.index("acted") >= 15 and seen.count("acted") == 1
    assert runner.changes() == [["systemctl", "--user", "restart", "clearstream-cloudflare.service"]]
    e = host.store.events()[-1]
    assert e["rule"] == "outside-access-slow" and e["why"].startswith("it was slow for 1")
    assert any(t == "Clearstream: outside access sped up" for t, _ in runner.notes)


def test_one_fast_probe_in_the_window_resets_the_count(doors: None, host: Any, runner: DoorRunner,
                                                       clock: Clock) -> None:
    runner.public = 2.6
    checks(host, clock, 12)
    runner.public = 0.9
    checks(host, clock, 5)  # one probe came back fast
    runner.public = 2.6
    assert "acted" not in checks(host, clock, 12)  # counting from zero again
    assert runner.changes() == []


def test_a_slow_home_line_is_not_the_tunnels_fault(doors: None, host: Any, runner: DoorRunner, clock: Clock) -> None:
    runner.public, runner.tailnet = 2.6, 0.9  # the tailnet door slow too: the line, not cloudflared
    assert set(checks(host, clock, 40)) == {"ok"}
    assert runner.changes() == []


def test_a_slow_tunnel_someone_is_using_is_left_alone_until_idle(doors: None, host: Any, runner: DoorRunner,
                                                                 clock: Clock) -> None:
    runner.public, runner.metrics = 2.6, BUSY  # slow still works: never cut a viewer off it
    assert checks(host, clock, 30)[-5:] == ["waiting:tunnel_idle"] * 5
    assert runner.changes() == []
    runner.metrics = IDLE
    assert checks(host, clock, 1) == ["acted"]


def test_a_public_door_that_times_out_counts_as_slow(doors: None, host: Any, runner: DoorRunner,
                                                     clock: Clock) -> None:
    runner.public = None  # no MB in 15 s, while connected (the 0-connection rule is another)
    assert "acted" in checks(host, clock, 20)


def test_without_its_doors_configured_the_rule_measures_nothing(host: Any, runner: DoorRunner, clock: Clock) -> None:
    runner.public = 9.9
    assert set(checks(host, clock, 30)) == {"ok"}
    assert runner.probed == [] and runner.changes() == []


def test_it_restarts_at_most_once_per_4_hours(doors: None, host: Any, runner: DoorRunner, clock: Clock) -> None:
    runner.public = 2.6  # a restart doesn't help: it stays slow
    seen = checks(host, clock, 60 * 5)
    assert seen.count("acted") == 2 and "cooldown" in seen  # at ~16 min and ~4 h 16 min


def test_s4_still_slow_after_a_restart_is_said_once(doors: None, host: Any, runner: DoorRunner, clock: Clock) -> None:
    """#382 review S4. Fails before: a 4 h cool-down with 1 an hour always answered "cooldown" before "capped", so the
    "still slow" alert could never be sent."""
    runner.public = 2.6
    checks(host, clock, 60 * 3)  # restarted at ~16 min, still slow for the rest of the 3 hours
    still = [t for t, _ in runner.notes if t == SLOW["gave_up_title"]]
    assert len(still) == 1 and len(runner.changes()) == 1


def test_s3_any_outside_request_in_the_span_keeps_the_tunnel_running(doors: None, host: Any, runner: DoorRunner,
                                                                    clock: Clock) -> None:
    """#382 review S3. Fails before: the gauge read 0 between someone's HLS segments and the tunnel was restarted."""
    runner.public, runner.outside_per_check = 2.6, 2  # someone away from home, between segments at each look
    seen = checks(host, clock, 40)
    assert "acted" not in seen and seen[-1] == "waiting:tunnel_quiet"
    runner.outside_per_check = 0  # they stopped: quiet for a whole span, then it acts
    assert "acted" in checks(host, clock, 20)


def test_s3_someone_watching_keeps_the_tunnel_running(doors: None, host: Any, runner: DoorRunner, clock: Clock,
                                                      tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner.public = 2.6
    monkeypatch.setattr(helper, "APP_DB", str(_app_db(tmp_path / "watching.sqlite3", 1, clock.now + 3600)))
    assert checks(host, clock, 30)[-1] == "waiting:nobody_watching"
    monkeypatch.setattr(helper, "APP_DB", "")  # not set up: never known to be 0, so never acts
    assert checks(host, clock, 5)[-1] == "waiting:nobody_watching"
    assert runner.changes() == []


# ----- disk tier 2: "Clean up"

DAY = 86400.0


class DiskRunner(DoorRunner):
    """Docker as it answers (#382 review B1: the fixture fed several df rows per image, which Docker never does):
    `docker system df -v` gives ONE row per image, with one of its tags; `docker image ls` gives every tag."""

    def __init__(self) -> None:
        super().__init__()
        self.containers_all: list[str] = []
        self.images: list[dict[str, Any]] = []  # {"ID", "tags": ["repo:tag", ...], "CreatedAt", "Containers", ...}
        self.ps_rc = self.ls_rc = 0
        self.container_images: dict[str, str] = {}  # day 37 M2: container id -> the image id it uses
        self.retag: dict[str, str] = {}  # day 37 M2: tag -> the image id it names now, when moved since the plan

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        import json
        if argv[:4] == ["docker", "ps", "-a", "-q"]:
            self.calls.append(list(argv))
            return self.ps_rc, "\n".join(self.container_images)
        if argv[:4] == ["docker", "inspect", "--format", "{{.Image}}"]:
            self.calls.append(list(argv))
            return 0, "\n".join(self.container_images[i] for i in argv[4:])
        if argv[:3] == ["docker", "image", "inspect"]:
            self.calls.append(list(argv))
            tag = argv[-1]
            if tag in self.retag:
                return 0, self.retag[tag] + "\n"
            found = next((i["ID"] for i in self.images if tag in i["tags"]), None)
            return (0, found + "\n") if found else (1, "Error: No such image: " + tag)
        if argv[:3] == ["docker", "ps", "-a"]:
            self.calls.append(list(argv))
            return (self.ps_rc, "\n".join(self.containers_all)) if not self.ps_rc else (self.ps_rc, "TimeoutExpired")
        if argv[:4] == ["docker", "system", "df", "-v"] and "{{json .BuildCache}}" not in argv:
            self.calls.append(list(argv))
            rows = [{"Repository": i["tags"][0].split(":")[0], "Tag": i["tags"][0].split(":")[1], "ID": i["ID"],
                     "CreatedAt": i["CreatedAt"], "Containers": i["Containers"], "UniqueSize": i["UniqueSize"]}
                    for i in self.images]
            return 0, json.dumps(rows)
        if argv[:3] == ["docker", "image", "ls"]:
            self.calls.append(list(argv))
            lines = [f"{i['ID']}|{t.split(':')[0]}|{t.split(':')[1]}|{i['CreatedAt']}" for i in self.images
                     for t in i["tags"]]
            return (self.ls_rc, "\n".join(lines)) if not self.ls_rc else (self.ls_rc, "error")
        if argv[:2] == ["docker", "rmi"]:
            self.calls.append(list(argv))
            for i in self.images:
                if argv[2] in i["tags"]:
                    i["tags"].remove(argv[2])
            self.images = [i for i in self.images if i["tags"]]
            return 0, ""
        return super().run(argv, timeout)


def _image(tags: str | list[str], iid: str, days: float, clock: Clock, *, used: int = 0,
           unique: str = "100MB") -> dict[str, Any]:
    created = time.strftime("%Y-%m-%d %H:%M:%S +0000 UTC", time.gmtime(clock.now - days * DAY))
    names = [tags] if isinstance(tags, str) else tags
    return {"ID": "sha256:" + iid * 64, "tags": [n if ":" in n else f"clearstream-nas:{n}" for n in names],
            "CreatedAt": created, "Containers": str(used), "UniqueSize": unique}


def _aged(path: Path, days: float, clock: Clock) -> None:
    for p in [path, *path.rglob("*")] if path.is_dir() else [path]:
        import os
        os.utime(p, (clock.now - days * DAY, clock.now - days * DAY), follow_symlinks=False)


@pytest.fixture
def disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock) -> Any:
    shm = tmp_path / "shm"
    (shm / "clearstream-sbx-1000").mkdir(parents=True)
    monkeypatch.setattr(helper, "SHM", shm)
    monkeypatch.setattr(helper, "SBX_ROOT", shm / "clearstream-sbx-1000")
    monkeypatch.setattr(helper, "KEEP_IMAGES", tmp_path / "keep-images.txt")
    monkeypatch.setattr(helper, "KEEP_DIR", tmp_path / "keep-images.d")
    runner = DiskRunner()
    host = helper.Host(runner, helper.Store(tmp_path / "state"), clock=clock.wall, monotonic=clock.monotonic)
    monkeypatch.setattr(host, "_busy_paths", lambda: [])
    return shm, runner, host


def _made(path: Path, size: int = 1000, folder: bool = True, marked: bool = True) -> Path:
    """A folder as its creator leaves it (day 37: with helper.CLEAN_MARKER unless ``marked`` is False), or a file."""
    if folder:
        path.mkdir(parents=True)
        (path / "evidence.txt").write_bytes(b"x" * size)
        if marked:
            (path / helper.CLEAN_MARKER).write_text(helper.marker_text(os.stat(path)))
    else:
        path.write_bytes(b"x" * size)
    return path


def test_only_stale_folders_of_the_fixed_kinds_are_planned(disk: Any, clock: Clock, tmp_path: Path) -> None:
    shm, runner, host = disk
    old_gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(old_gate, 3, clock)
    fresh_gate = _made(shm / "clearstream-promises-20261201T020202")
    _aged(fresh_gate, 3, clock)
    (fresh_gate / "new.txt").write_text("written an hour ago")  # one fresh file: the whole folder is kept
    _aged(fresh_gate / "new.txt", 1 / 24, clock)
    browser = _made(shm / "cs-sheet-browser-AbCdEf")
    _aged(browser, 5, clock)
    pytest_out = _made(shm / "t3-xyz-pytest.txt", folder=False)  # day 37: a loose file carries no marker: never
    _aged(pytest_out, 4, clock)
    other = _made(shm / "release-123456")  # not a kind Clean up knows: never, however old
    _aged(other, 30, clock)
    target = _made(tmp_path / "elsewhere")
    (shm / "clearstream-promises-link").symlink_to(target)  # a planted link: never followed or removed
    gone = _made(shm / "clearstream-sbx-1000" / "oldbox")  # its containers are gone
    _aged(gone, 3, clock)
    live = _made(shm / "clearstream-sbx-1000" / "livebox")
    _aged(live, 3, clock)
    runner.containers_all = ["clearstream-sbx-livebox-qbit", "clearstream-app"]
    planned = sorted(p.name for p, _ in host._stale_folders())
    assert planned == ["clearstream-promises-20261201T010101", "cs-sheet-browser-AbCdEf", "oldbox"]


def test_a_folder_a_process_sits_in_is_left_alone(disk: Any, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    shm, _, host = disk
    gate = _made(shm / "clearstream-promises-20261201T010101")
    _aged(gate, 3, clock)
    monkeypatch.setattr(host, "_busy_paths", lambda: [str((gate / "p1-chrome").resolve())])
    assert host._stale_folders() == []


def test_image_tags_keep_the_last_3_rollbacks_what_runs_what_is_new_and_releases(disk: Any, clock: Clock,
                                                                                 tmp_path: Path) -> None:
    _, runner, host = disk
    (tmp_path / "keep-images.txt").write_text("clearstream-nas:pinned\n")
    runner.images = [  # five rollbacks, 1 the oldest by the time in its tag, 5 the newest
        *(_image(f"before-sha{n}-2026120{n}T000000Z", n, 10 - int(n), clock) for n in "12345"),
        _image("in-use", "6", 9, clock, used=1),
        _image("release-abc1234-l", "7", 5, clock),  # a release tag under 14 days: kept by its age
        _image("team-old", "8", 5, clock, unique="1.5GB"),
        _image("team-new", "9", 1, clock),
        _image("pinned", "a", 9, clock),
        _image("clearstream-engine:local", "b", 9, clock),
        _image("postgres:someone-elses", "c", 9, clock),
    ]
    planned = {tuple(tags): size for tags, size in host._stale_images()}
    assert sorted(planned) == [("clearstream-nas:before-sha1-20261201T000000Z",),
                               ("clearstream-nas:before-sha2-20261202T000000Z",), ("clearstream-nas:team-old",)]
    assert planned[("clearstream-nas:team-old",)] == int(1.5e9)


def test_b1_an_image_is_kept_or_goes_whole_by_all_its_tags(disk: Any, clock: Clock) -> None:
    """#382 review B1: `df -v` shows one row per image with ONE tag. Fails before: the second tag was invisible, so
    a press untagged release-6d244b6 (counting its bytes as freed) and the next removed release-6d244b6-l."""
    _, runner, host = disk
    runner.images = [
        _image(["release-0ld1234", "release-0ld1234-l"], "1", 20, clock, unique="600MB"),  # past 14 days
        _image(["team-a", "team-a-fresh-alias"], "2", 9, clock),  # one tag young enough? no: the image's age counts
        _image(["old-gate-l", "clearstream-engine:shared"], "3", 20, clock),
    ]
    plan = {tuple(sorted(t)): s for t, s in host._stale_images()}
    assert plan[("clearstream-nas:release-0ld1234", "clearstream-nas:release-0ld1234-l")] == 600 * 10**6  # once
    (helper.KEEP_IMAGES).write_text("# the teams' test images\nclearstream-nas:release-0ld1234  # pinned\n")
    helper.KEEP_DIR.mkdir()
    (helper.KEEP_DIR / "open-prs.txt").write_text("clearstream-nas:old-gate-l\n")  # the desk's: an open PR's gate
    plan = {tuple(sorted(t)) for t, _ in host._stale_images()}
    assert plan == {("clearstream-nas:team-a", "clearstream-nas:team-a-fresh-alias")}  # one kept tag keeps it all
    host.clean_up()
    remaining = {t for i in runner.images for t in i["tags"]}
    assert "clearstream-nas:release-0ld1234-l" in remaining and "clearstream-nas:old-gate-l" in remaining
    assert "clearstream-nas:team-a" not in remaining and "clearstream-nas:team-a-fresh-alias" not in remaining


def test_b1_a_bare_tag_in_the_keep_file_keeps_it_and_unreadable_docker_plans_no_image(disk: Any, clock: Clock) -> None:
    _, runner, host = disk
    runner.images = [_image("pdl-688d265-643902c8", "1", 20, clock)]
    helper.KEEP_IMAGES.write_text("pdl-688d265-643902c8\n")
    assert host._stale_images() == []
    helper.KEEP_IMAGES.write_text("")
    runner.ls_rc = 1
    assert host._stale_images() == []  # can't list the tags: keep every image


def test_sf1_an_unreadable_keep_list_keeps_every_image_and_the_floor_needs_no_file(disk: Any, clock: Clock) -> None:
    """#382 re-review SF1. Fails before: an unreadable keep file or folder was skipped, so its images were planned,
    and with no keep file at all release-6d244b6 went after 14 days."""
    import os

    _, runner, host = disk
    runner.images = [_image(["release-6d244b6", "release-6d244b6-l"], "1", 20, clock),
                     _image("pdl-688d265-643902c8", "2", 20, clock), _image("release-1234567-l", "3", 20, clock),
                     _image("team-old", "4", 9, clock)]
    assert {tuple(t) for t, _ in host._stale_images()} == {("clearstream-nas:release-1234567-l",),
                                                          ("clearstream-nas:team-old",)}  # no file: the floor
    helper.KEEP_DIR.mkdir()
    (helper.KEEP_DIR / "open-prs.txt").write_text("clearstream-nas:release-1234567-l\n")
    assert {tuple(t) for t, _ in host._stale_images()} == {("clearstream-nas:team-old",)}
    if os.geteuid() == 0:
        pytest.skip("root reads a mode-000 file")
    (helper.KEEP_DIR / "open-prs.txt").chmod(0)
    assert host._stale_images() == []  # an unreadable list: keep every image
    (helper.KEEP_DIR / "open-prs.txt").chmod(0o600)
    helper.KEEP_DIR.chmod(0)
    try:
        assert host._stale_images() == []  # an unreadable folder: the same
    finally:
        helper.KEEP_DIR.chmod(0o700)
    helper.KEEP_IMAGES.write_text("x\n")
    helper.KEEP_IMAGES.chmod(0)
    assert host._stale_images() == []


def test_sf2_rollbacks_sort_by_the_time_in_the_tag_and_a_hand_made_name_is_kept(disk: Any, clock: Clock) -> None:
    """#382 re-review SF2. Fails before: the sort key was the tag's last 16 characters, so "before-transfer-
    20261029T2016" ("r-20261029T2016") outranked 20261203…Z and took a newest-3 slot; rollback-* wasn't covered."""
    _, runner, host = disk
    runner.images = [
        *(_image(f"before-sha{n}-2026120{n}T000000Z", n, 10 - int(n), clock) for n in "345"),
        _image("before-transfer-20261029T2016", "6", 30, clock),  # old, a short time: sorts by its date
        _image("before-player-tidy", "7", 30, clock),  # no readable time: kept
        _image("rollback-20261101T0101", "8", 30, clock),  # old rollback-*: past the newest 3
    ]
    planned = {tuple(t) for t, _ in host._stale_images()}
    assert planned == {("clearstream-nas:before-transfer-20261029T2016",), ("clearstream-nas:rollback-20261101T0101",)}


def test_s1_sandbox_folders_are_kept_when_docker_cant_list_containers(disk: Any, clock: Clock) -> None:
    """#382 review S1. Fails before: the exit code was ignored, so every sandbox folder counted as abandoned."""
    shm, runner, host = disk
    parked = _made(shm / "clearstream-sbx-1000" / "parkedbox")
    _aged(parked, 3, clock)
    runner.containers_all, runner.ps_rc = ["clearstream-sbx-parkedbox-qbit"], 125
    assert host._stale_folders() == []
    runner.ps_rc = 0
    assert host._stale_folders() == []  # its container is listed: in use


def test_s2_a_failing_dry_run_never_blanks_the_health_page(disk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """#382 review S2. Fails before: the dry run's error failed the whole status (every Fix it button gone)."""
    _, _, host = disk

    def vanished() -> Any:
        raise FileNotFoundError("a folder went mid-walk")

    monkeypatch.setattr(host, "cleanup_summary", vanished)
    snap = host.snapshot(fresh=True)
    assert snap["cleanup"] is None and snap["containers"]["clearstream-app"]["status"] == "running"
    from app import hosthealth
    rows = hosthealth.parts({**snap, "disk": {"free": 60 * 1024**3, "total": 200 * 1024**3, "build_cache": 0}},
                            {"connection_status": "connected"}, None, [], 0)
    storage = next(r for r in rows if r["id"] == "storage")
    assert storage["fix"] is None and "can’t work out" in storage["words"]
    assert next(r for r in rows if r["id"] == "app")["fix"] == "restart-app"  # the rest of the page as it was


def test_clean_up_removes_the_plan_by_tag_never_forced_and_reports_what_it_freed(disk: Any, clock: Clock) -> None:
    shm, runner, host = disk
    gate = _made(shm / "clearstream-promises-20261201T010101", size=2_000_000)
    _aged(gate, 3, clock)
    keep = _made(shm / "clearstream-beta")  # beta's live data: not a kind Clean up knows
    _aged(keep, 9, clock)
    runner.images = [_image("team-old", "8", 5, clock, unique="1GB")]
    summary = host.cleanup_summary()
    assert summary["images"] == 1
    assert summary["folders"] == 1 and summary["images"] == 1 and summary["bytes"] >= 2_000_000 + 10**9
    h = helper.Helper(host, "t" * 43, background=False)
    import json
    import os
    answer = h.handle(json.dumps({"token": "t" * 43, "action": "clean-up"}).encode(), os.getuid())
    assert answer["ok"] is True and answer["why"].startswith("freed about")
    assert not gate.exists() and keep.exists()
    assert ["docker", "rmi", "clearstream-nas:team-old"] in runner.calls
    assert not [c for c in runner.calls if c[:2] == ["docker", "rmi"] and ("-f" in c or "--force" in c)]
    assert ["docker", "builder", "prune", "--force", "--filter", "until=48h"] in runner.calls


def test_the_storage_row_offers_clean_up_with_what_it_would_free() -> None:
    from app import hosthealth

    def storage(snap: dict[str, Any]) -> dict[str, Any]:
        return next(p for p in hosthealth.parts(snap, {"connection_status": "connected"}, None, [], 0)
                    if p["id"] == "storage")

    base = {"containers": {}, "disk": {"free": 60 * 1024**3, "total": 200 * 1024**3, "build_cache": 2 * 1024**3}}
    row = storage({**base, "cleanup": {"bytes": int(4.2 * 1024**3)}})
    assert (row["fix"], row["frees"]) == ("clean-up", int(4.2 * 1024**3))  # "Can free 4.2 GB · Clean up"
    assert storage({**base, "cleanup": {"bytes": 300 * 1024**2}})["fix"] is None  # under 1 GB: nothing worth a press
    assert storage(base)["fix"] == "prune-build-cache"  # a helper from before the dry run: as before


def test_clean_up_is_a_persons_press_never_a_watchdog_rule() -> None:
    rule = {**next(r for r in RULES if r["name"] == "docker-disk"), "action": "clean-up"}
    assert helper.rule_errors([rule])
