"""The safe update for a stranger's install (day 31; docs/OPERATIONS.md "Updating safely", deployment/safe-update.py).

A fake Docker and git (``World``) answer exactly the commands the script runs, so each test pins behaviour: a good
update stays; a broken image (health never green, a failed smoke check, a traceback, a library that shrinks) rolls back
by itself; a schema-changing failure restores the snapshot; the library count is unchanged; gluetun, qBittorrent and
Bitmagnet are never named in any command; refusals (a dirty checkout, a diverged one, a full disk, a failed build)
change nothing. The lead's conditions for the helper actions (SECURITY.md "Day 31: the update actions") are pinned here
and in test_d31_update_actions.py.
"""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP_IMAGE = "clearstream-nas:local"
OLD, NEW = "sha256:" + "a" * 64, "sha256:" + "b" * 64
OLD_REV, NEW_REV = "1" * 40, "2" * 40
GB = 1024**3
SCHEMA_1, SCHEMA_2 = "1" * 16, "2" * 16


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


su = _load("safe_update", ROOT / "deployment/safe-update.py")


class World(su.Runner):
    """The host as the script sees it: images and tags, the app container, the checkout, the database."""

    def __init__(self, *, builds: bool = True) -> None:
        self.now = 1_796_000_000.0
        self.builds = builds
        self.images: dict[str, dict[str, Any]] = {OLD: {"health": "healthy", "signin": True, "size": GB}}
        self.tags = {APP_IMAGE: OLD}
        self.container: dict[str, Any] = {"id": "c1", "image": OLD, "running": True, "started": self.now - 86400}
        self.containers = 1
        self.git = {"head": OLD_REV, "upstream": NEW_REV, "dirty": "", "branch": "main", "ahead": 0, "behind": 3}
        self.db: dict[str, Any] = {"schema": SCHEMA_1, "library": 389}
        self.snapshots: dict[str, dict[str, Any]] = {}
        self.next_image: dict[str, Any] = {"health": "healthy", "signin": True, "size": GB}
        self.build_rc: tuple[int, str] = (0, "")
        self.free_bytes = 100 * GB
        self.watching = 0
        self.calls: list[list[str]] = []
        self.interactive_answer: bool | None = None
        self.compose_files_seen: list[list[str]] = []
        self.preflight: tuple[int, str] = (0, "")
        self.made_from: str | None = None  # the running app's com.docker.compose.project.config_files label
        self.pruned: list[list[str]] = []
        self.build_id = NEW  # the id the next build or pull makes
        self.kill_at_up = False
        self.kill_at_build = False
        self.has_init = False  # day 32: the compose's init step (#409 B1)
        self.init_runs: list[str] = []  # the image tag each init run used

    # ----- the Runner
    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        assert seconds >= 1.0  # the timing lint's rule, for the script too
        self.now += seconds

    def free(self, path: str) -> int | None:
        return self.free_bytes

    def interactive(self) -> bool:
        return self.interactive_answer is not None

    def ask(self, question: str) -> bool:
        return bool(self.interactive_answer)

    def run(self, argv: list[str], timeout: float) -> tuple[int, str]:
        assert timeout > 0
        self.calls.append(list(argv))
        for word in argv:
            for forbidden in ("gluetun", "qbittorrent", "bitmagnet"):
                assert forbidden not in word.lower(), argv
        if argv[:2] == ["docker", "compose"]:
            assert argv[2] == "--project-directory"
            rest, files = argv[4:], []
            while rest[:1] == ["-f"]:
                files.append(rest[1])
                rest = rest[2:]
            self.compose_files_seen.append(files)
            return self.compose(rest)
        if argv[0] == "git":
            return self.git_cmd(argv[3:])
        if argv[0] == "docker":
            return self.docker(argv[1:])
        if argv[:2] == ["bash", str(ROOT / "deployment/app-update.sh")]:
            assert argv[2] == "--check-install"  # the pre-flight without the owner's own mapping (NEWCOMER-TEST 5)
            return self.preflight
        if str(ROOT / "deployment/prune-images.py") in argv:
            self.pruned.append(argv[2:])
            return 0, ""
        raise AssertionError(argv)

    # ----- docker compose
    def compose(self, args: list[str]) -> tuple[int, str]:
        if args[:1] == ["config"]:
            app: dict[str, Any] = {"image": APP_IMAGE, "environment": {}}
            if self.builds:
                app["build"] = {"context": "."}
            services = {"app": app, "gluetun": {"image": "qmcgaw/gluetun"}}
            if self.has_init:
                services["init"] = {"image": APP_IMAGE}
            return 0, json.dumps({"services": services})
        if args == ["ps", "-a", "-q", "app"]:
            return 0, self.container["id"] + "\n"
        if args[:1] == ["build"]:
            assert args == ["build", "app"]
            if self.build_rc[0]:
                return self.build_rc
            self.images[self.build_id] = dict(self.next_image)
            self.tags[APP_IMAGE] = self.build_id
            if self.kill_at_build:
                raise KeyboardInterrupt  # killed as the build ends: the live tag already moved, nothing checked it
            return 0, ""
        if args[:1] == ["pull"]:
            assert args == ["pull", "app"]
            self.images[self.build_id] = dict(self.next_image)
            self.tags[APP_IMAGE] = self.build_id
            return 0, ""
        if args[:1] == ["up"]:
            assert args[:4] == ["up", "-d", "--no-deps", "--no-build"] and args[-1] == "app"
            assert args[4:-1] == ([] if self.builds else ["--pull", "never"])
            image = self.tags[APP_IMAGE]
            self.containers += 1
            self.container = {"id": f"c{self.containers}", "image": image, "running": True, "started": self.now}
            if self.kill_at_up:
                raise KeyboardInterrupt  # the run is killed right after the recreate (a reboot, a Ctrl-C)
            if self.images[image].get("migrate"):
                self.db["schema"] = self.images[image]["migrate"]
            return 0, ""
        if args[:1] == ["stop"]:
            assert args == ["stop", "app"]
            self.container["running"] = False
            return 0, ""
        if args == ["run", "--rm", "--no-deps", "-T", "init"]:
            assert self.has_init
            self.init_runs.append(self.tags[APP_IMAGE])
            return 0, ""
        if args[:1] == ["run"]:
            assert args[:7] == ["run", "--rm", "--no-deps", "-T", "--entrypoint", "python", "app"]
            assert args[7] == "-c" and args[8] == su.RESTORE_SCRIPT
            assert not self.container["running"], "the database is restored only with the app stopped"
            assert args[10:] == [hashlib.sha256(args[9].encode()).hexdigest()]
            snap = self.snapshots[args[9]]
            if snap["schema"] == self.db["schema"]:
                return 0, json.dumps({"restored": False, "schema": self.db["schema"]})
            self.db = dict(snap)
            return 0, json.dumps({"restored": True, "schema": self.db["schema"]})
        raise AssertionError(args)

    # ----- docker
    def resolve(self, ref: str) -> str | None:
        return ref if ref in self.images else self.tags.get(ref)

    def docker(self, args: list[str]) -> tuple[int, str]:
        if args[:2] == ["container", "inspect"]:
            c = self.container
            assert args[2] == c["id"]
            props = self.images[c["image"]]
            health = props["health"] if c["running"] else None
            started = datetime.datetime.fromtimestamp(c["started"], datetime.timezone.utc)
            labels = {"com.docker.compose.project.config_files": self.made_from} if self.made_from else {}
            return 0, json.dumps([{"Image": c["image"], "Mounts": [{"Destination": "/data", "Source": "/srv/data"}],
                                   "Config": {"Labels": labels},
                                   "State": {"Running": c["running"], "Restarting": False, "ExitCode": 0,
                                             "Health": {"Status": health}, "StartedAt": started.isoformat()}}])
        if args[:2] == ["image", "inspect"]:
            image = self.resolve(args[2])
            if image is None:
                return 1, "No such image"
            return 0, json.dumps([{"Id": image, "Size": self.images[image]["size"],
                                   "Config": {"Labels": {"org.opencontainers.image.title": "Clearstream NAS"}}}])
        if args[:1] == ["tag"]:
            image = self.resolve(args[1])
            assert image, args
            self.tags[args[2]] = image
            return 0, ""
        if args[:1] == ["info"]:
            return 0, "/var/lib/docker\n"
        if args[:3] == ["images", "--format", "{{.Tag}}"]:
            repo = args[3]
            return 0, "".join(f"{ref.rpartition(':')[2]}\n" for ref in self.tags if ref.startswith(repo + ":"))
        if args[:1] == ["logs"]:
            assert args[1:3] == ["--tail", "3000"]  # never --since (docs/OPERATIONS.md "Day 25")
            assert args[3] == self.container["id"]
            kind = self.images[self.container["image"]].get("traceback")
            line = json.dumps({"level": "ERROR", "logger": "app.watch", "msg": kind if isinstance(kind, str) else
                               "boom", "exc": "Traceback (most recent call last):\n  File \"x\"\nKeyError: 3"})
            return 0, "started\n" + (line + "\n" if kind else "")
        if args[:1] == ["exec"]:
            assert args[1] == self.container["id"] and self.container["running"]
            script = args[4]
            if script == su.PROBE:
                props = self.images[self.container["image"]]
                ok = props["health"] == "healthy"
                return 0, json.dumps({"healthz": 200 if ok else 0, "signin": ok and props["signin"], "session": 200,
                                      "library": self.db["library"] - props.get("hides", 0),
                                      "schema": self.db["schema"], "watching": self.watching, "db_bytes": 1000})
            if script == su.SNAPSHOT_SCRIPT:
                name, action = args[5:7]
                digest = hashlib.sha256(name.encode()).hexdigest()
                if action == "rotate":
                    assert args[7] == digest and name in self.snapshots
                    keep, needed = int(args[8]), set(args[9:])
                    for old in sorted(s for s in self.snapshots if s not in needed)[:-keep]:
                        del self.snapshots[old]
                    return 0, json.dumps({"rotated": True})
                assert action == "publish"
                self.snapshots[name] = dict(self.db)
                return 0, json.dumps({"snapshot": name, "schema": self.db["schema"], "bytes": 8192,
                                      "sha256": digest})
        raise AssertionError(args)

    # ----- git
    def git_cmd(self, args: list[str]) -> tuple[int, str]:
        g = self.git
        if args == ["symbolic-ref", "-q", "--short", "HEAD"]:
            return (0, g["branch"] + "\n") if g["branch"] else (1, "")
        if args == ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"]:
            return 0, "origin/main\n"
        if args == ["status", "--porcelain", "--untracked-files=no"]:
            return 0, g["dirty"]
        if args == ["fetch", "--quiet"]:
            return 0, ""
        if args == ["rev-list", "--left-right", "--count", "HEAD...@{u}"]:
            return 0, f"{g['ahead']}\t{g['behind'] if g['head'] != g['upstream'] else 0}\n"
        if args == ["rev-parse", "HEAD"]:
            return 0, g["head"] + "\n"
        if args == ["rev-parse", "@{u}"]:
            return 0, g["upstream"] + "\n"
        if args == ["merge", "--ff-only", "--quiet", "@{u}"]:
            g["head"] = g["upstream"]
            return 0, ""
        if args[:2] == ["reset", "--keep"]:
            g["head"] = args[2]
            return 0, ""
        raise AssertionError(args)

    # ----- what tests read
    def ran(self, *words: str) -> list[list[str]]:
        return [c for c in self.calls if all(w in c for w in words)]


@pytest.fixture
def install(tmp_path: Path) -> Any:
    def make(world: World) -> Any:
        compose = tmp_path / "docker-compose.yml"
        compose.write_text("services: {}\n")
        return su.Install(compose, tmp_path, tmp_path / "state", world)
    return make


def _vpn_stack_untouched(world: World) -> None:
    for call in world.calls:
        if call[:2] == ["docker", "compose"]:
            verb = call[6]
            assert verb in ("config", "ps", "build", "pull", "up", "stop", "run"), call
            if verb in ("up", "stop", "build", "pull"):
                assert call[-1] == "app", call  # the app service alone
            if verb in ("up", "run"):
                assert "--no-deps" in call, call  # never starts or recreates what the app depends on
        assert call[:2] not in (["docker", "restart"], ["docker", "rm"], ["docker", "stop"]), call


# ----- a good update stays


def test_a_good_update_stays_keeps_a_rollback_tag_and_the_library(install: Any) -> None:
    world = World()
    rec = install(world).update(yes=True)
    assert rec["outcome"] == "updated" and rec["ok"]
    assert world.container["image"] == NEW and world.tags[APP_IMAGE] == NEW
    rollback = rec["rollback_tag"]
    assert rollback.startswith("clearstream-nas:rollback-") and rollback.endswith("-" + OLD_REV[:7])
    assert world.tags[rollback] == OLD
    assert world.git["head"] == NEW_REV
    assert rec["library"] == 389 == world.db["library"]
    assert len(world.snapshots) == 1 and not world.ran("run", "--rm")  # a snapshot taken, nothing restored
    assert world.ran("--rollbacks", "2")  # two rollback tags kept (prune-images.py)
    assert "Undo last update" in rec["words"]
    _vpn_stack_untouched(world)


def test_the_smoke_check_waits_out_the_first_minute(install: Any) -> None:
    world = World()
    start = world.now
    install(world).update(yes=True)
    assert world.now - start >= su.SMOKE_WINDOW  # the log was read through the new container's first minute
    assert len(world.ran("logs")) >= 2


# ----- a broken image rolls back by itself


@pytest.mark.parametrize(("broken", "why"), [
    ({"health": "starting"}, "wasn't healthy within 180 s"),
    ({"health": "unhealthy"}, "unhealthy"),
    ({"signin": False}, "sign-in page"),
    ({"traceback": True}, "Traceback"),
    ({"hides": 1}, "library count dropped from 389 to 388"),
])
def test_a_broken_image_rolls_back_by_itself(install: Any, broken: dict[str, Any], why: str) -> None:
    world = World()
    world.next_image.update(broken)
    rec = install(world).update(yes=True)
    assert rec["outcome"] == "rolled_back" and not rec["ok"]
    assert why in rec["why"]
    assert world.container["image"] == OLD and world.container["running"]
    assert world.tags[APP_IMAGE] == OLD  # a later plain `docker compose up -d` starts the old version too
    assert world.git["head"] == OLD_REV  # and the checkout matches what runs
    assert world.db == {"schema": SCHEMA_1, "library": 389}  # the library count unchanged
    assert not rec["restored"] and "lost" not in rec["words"]  # the schema didn't change: no snapshot restored
    assert "went back to the version it had before, by itself" in rec["words"]
    assert world.ran("--rollbacks", "2")  # a failed try's tag counts against the two kept too (the Jetson run)
    _vpn_stack_untouched(world)


def test_an_error_the_version_before_logged_too_doesnt_roll_back(install: Any) -> None:
    """Guard (found on the Jetson, 2026-12-04): with qBittorrent away, every version logs "forced-copy sweep failed"
    with a traceback at start. Only an error the old version didn't log fails the check."""
    world = World()
    world.images[OLD]["traceback"] = "forced-copy sweep failed"
    world.next_image["traceback"] = "forced-copy sweep failed"
    assert install(world).update(yes=True)["outcome"] == "updated"
    world2 = World()
    world2.images[OLD]["traceback"] = "forced-copy sweep failed"
    world2.next_image["traceback"] = "catalog warm failed"
    rec = install(world2).update(yes=True)
    assert rec["outcome"] == "rolled_back" and "app.watch: catalog warm failed" in rec["why"]


def test_errors_are_known_by_kind_not_by_their_varying_words() -> None:
    log = "\n".join([
        json.dumps({"ts": "1", "logger": "app.watch", "msg": "forced-copy sweep failed", "exc": "Traceback (most "
                    "recent call last):\n  File \"/srv/app/watch.py\", line 1856\nQbitUnavailable: x"}),
        json.dumps({"ts": "2", "logger": "app.watch", "msg": "forced-copy sweep failed", "exc": "Traceback (most "
                    "recent call last):\n  File \"/srv/app/watch.py\", line 1857\nQbitUnavailable: y"}),
        "Traceback (most recent call last):", '  File "/srv/app/serve.py", line 3', "OSError: [Errno 28] No space",
        "INFO: fine"])
    assert su.errors_in(log) == {"app.watch: forced-copy sweep failed", "OSError"}


def test_a_schema_changing_update_that_fails_restores_the_snapshot_and_says_so(install: Any) -> None:
    world = World()
    world.next_image.update(migrate=SCHEMA_2, signin=False)
    rec = install(world).update(yes=True)
    assert rec["outcome"] == "rolled_back" and rec["restored"]
    assert world.db == {"schema": SCHEMA_1, "library": 389}
    assert world.container["image"] == OLD
    assert "changed the database" in rec["words"] and "lost" in rec["words"]
    _vpn_stack_untouched(world)


def test_a_way_back_that_fails_too_says_so_plainly(install: Any) -> None:
    world = World()
    world.next_image.update(signin=False)
    world.images[OLD]["signin"] = False  # the old version doesn't come back either
    rec = install(world).update(yes=True)
    assert rec["outcome"] == "rollback_failed" and not rec["ok"]
    assert "going back failed too" in rec["words"] and "docker compose" in rec["words"]
    assert not world.ran("--rollbacks", "2")  # nothing is pruned while the way back is in doubt


# ----- refusals change nothing


def _nothing_changed(world: World) -> None:
    assert world.container == {"id": "c1", "image": OLD, "running": True, "started": world.container["started"]}
    assert world.tags[APP_IMAGE] == OLD and world.git["head"] == OLD_REV
    assert not world.ran("up") and not world.ran("stop") and not world.snapshots


@pytest.mark.parametrize(("change", "words"), [
    ({"dirty": " M app/main.py\n"}, "local changes to 1 tracked file"),
    ({"ahead": 2}, "2 commit(s) of its own"),
    ({"branch": ""}, "isn't on a branch"),
])
def test_a_checkout_that_cant_fast_forward_is_refused(install: Any, change: dict[str, Any], words: str) -> None:
    world = World()
    world.git.update(change)
    rec_or_exc = pytest.raises(su.Refused, install(world).update, yes=True)
    assert words in str(rec_or_exc.value) and "Nothing was changed" in str(rec_or_exc.value)
    _nothing_changed(world)
    assert not world.ran("tag") and not world.ran("build", "app")


def test_a_disk_below_the_floor_is_refused(install: Any) -> None:
    world = World()
    world.free_bytes = 5 * GB  # the 5 GB floor plus the 1 GB image doesn't fit
    with pytest.raises(su.Refused, match=r"Docker disk has 5\.0 GB free; an update needs 6\.0 GB"):
        install(world).update(yes=True)
    _nothing_changed(world)
    assert not world.ran("tag") and not world.ran("build", "app")


def test_the_floor_is_the_installs_own(install: Any, tmp_path: Path) -> None:
    world = World()
    (tmp_path / ".env").write_text("CLEARSTREAM_MIN_FREE_BYTES=1073741824\n")
    world.free_bytes = 3 * GB  # 1 GB floor + 1 GB image: room
    assert install(world).update(yes=True)["outcome"] == "updated"


def test_a_failed_build_never_touches_the_running_app(install: Any) -> None:
    world = World()
    world.build_rc = (1, "ERROR: failed to solve")
    with pytest.raises(su.Refused, match="The running app was never touched"):
        install(world).update(yes=True)
    _nothing_changed(world)


def test_a_hung_build_is_stopped_and_said(install: Any) -> None:
    world = World()
    world.build_rc = (124, "timed out after 1800 s and was stopped")
    with pytest.raises(su.Refused, match="timed out after 1800 s"):
        install(world).update(yes=True)
    _nothing_changed(world)


def test_the_runner_stops_a_hung_command_and_its_children() -> None:
    rc, out = su.Runner().run(["sh", "-c", "sleep 30 & sleep 30"], timeout=1)
    assert rc == 124 and "timed out after 1 s" in out


def test_the_runner_never_names_the_vpn_stack() -> None:
    for argv in (["docker", "restart", "clearstream-gluetun"], ["docker", "stop", "clearstream-qbittorrent"],
                 ["docker", "compose", "up", "-d", "bitmagnet"]):
        with pytest.raises(SystemExit, match="refusing"):
            su.Runner().run(argv, timeout=5)


def test_one_update_at_a_time(install: Any) -> None:
    world = World()
    inst = install(world)
    with inst.lock(), pytest.raises(su.Refused, match="Another update or undo is running"):
        install(world).update(yes=True)


def test_up_to_date_changes_nothing(install: Any) -> None:
    world = World()
    world.git["upstream"] = OLD_REV
    rec = install(world).update(yes=True)
    assert rec["outcome"] == "current" and "up to date" in rec["words"]
    _nothing_changed(world)


def test_watching_warns_but_never_blocks(install: Any, capsys: Any) -> None:
    world = World()
    world.watching = 2
    assert install(world).update(yes=True)["outcome"] == "updated"
    assert "2 people are watching right now" in capsys.readouterr().out


def test_without_yes_or_a_terminal_nothing_changes(install: Any) -> None:
    world = World()
    with pytest.raises(su.Refused, match="Not confirmed"):
        install(world).update(yes=False)
    _nothing_changed(world)


# ----- undo


def test_undo_goes_back_and_restores_the_database_only_if_the_schema_changed(install: Any) -> None:
    world = World()
    world.next_image.update(migrate=SCHEMA_2)
    assert install(world).update(yes=True)["outcome"] == "updated"
    assert world.db["schema"] == SCHEMA_2
    world.now += 3600
    rec = install(world).undo(yes=True)
    assert rec["outcome"] == "undone" and rec["ok"]
    assert world.container["image"] == OLD and world.tags[APP_IMAGE] == OLD and world.git["head"] == OLD_REV
    assert world.db["schema"] == SCHEMA_1 and rec["restored"] and "anything saved since then was lost" in rec["words"]
    # the version left is kept, so the undo can itself be undone
    assert world.tags[rec["rollback_tag"]] == NEW
    _vpn_stack_untouched(world)


def test_undo_without_a_schema_change_keeps_the_database(install: Any) -> None:
    world = World()
    install(world).update(yes=True)
    world.db["library"] = 390  # a download finished after the update
    rec = install(world).undo(yes=True)
    assert rec["outcome"] == "undone" and not rec["restored"] and world.db["library"] == 390
    assert "lost" not in rec["words"]


def test_an_undo_that_fails_goes_forward_again_by_itself(install: Any) -> None:
    world = World()
    install(world).update(yes=True)
    world.images[OLD]["health"] = "unhealthy"  # the old version no longer starts here
    rec = install(world).undo(yes=True)
    assert rec["outcome"] == "rolled_back"
    assert world.container["image"] == NEW and world.tags[APP_IMAGE] == NEW and world.git["head"] == NEW_REV


# ----- #404 review: S1-S3, S5-S7, N3 (each failed on ad4230d)


def test_s1_a_run_killed_part_way_leaves_undo_on_that_run_not_the_one_before(install: Any) -> None:
    """Failed on ad4230d: last.json still held the update before, so undo would have gone back to OLD, two versions
    back, while the killed run's version was half-started."""
    world = World()
    install(world).update(yes=True)  # OLD -> NEW, its rollback tag names OLD
    third = "sha256:" + "c" * 64
    world.git["upstream"], world.build_id, world.kill_at_up = "3" * 40, third, True
    with pytest.raises(KeyboardInterrupt):
        install(world).update(yes=True)
    inst = install(world)
    last = inst.read("last.json")
    assert last["outcome"] == "in_progress" and "didn't finish" in inst.status()["last"]["words"]
    assert inst.undo_target()["image"] == NEW  # the version this run left, not OLD
    assert last["previous"]["outcome"] == "updated"


def test_s2_the_database_is_never_restored_under_a_running_app(install: Any) -> None:
    world = World()
    with pytest.raises(su.Failed, match="still running"):
        install(world).restore("clearstream.sqlite3.before-update-20261204T000000Z")
    assert not world.ran("run", "--rm")


def test_s3_a_check_waits_its_turn_too(install: Any) -> None:
    world = World()
    with install(world).lock(), pytest.raises(su.Refused, match="Another update or undo is running"):
        install(world).check()
    assert not world.ran("fetch", "--quiet")


@pytest.mark.parametrize(("setup", "words"), [
    (lambda w, compose: setattr(w, "made_from", "/home/user/.config/clearstream/docker-compose.yml"),
     "started from another Compose file"),
    (lambda w, compose: w.tags.__setitem__("clearstream-nas:before-87dbe98-20261204T085640Z", OLD), "promote.sh"),
    (lambda w, compose: setattr(w, "preflight", (1, "Refusing app update: GPU devices ['/dev/nvidia0'] are missing "
                                                    "(NVIDIA driver not loaded).")), "GPU devices"),
])
def test_s5_the_owners_host_is_refused(install: Any, tmp_path: Path, setup: Any, words: str) -> None:
    """Lead decision: never over production's live tag (the Nov 4 regression). Failed on ad4230d: none was checked."""
    world = World()
    setup(world, tmp_path / "docker-compose.yml")
    with pytest.raises(su.Refused, match=words):
        install(world).update(yes=True)
    _nothing_changed(world)
    assert not world.ran("tag")


def _app_update(mode: str, tmp_path: Path, services: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    """The real app-update.sh on a Compose file that resolves to ``services`` (``docker`` stubbed on PATH)."""
    (tmp_path / "config.json").write_text(json.dumps({"services": services}))
    fake = tmp_path / "bin" / "docker"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\ncat '{tmp_path}/config.json'\n")
    fake.chmod(0o755)
    compose = tmp_path / "docker-compose.yml"
    compose.write_text("services: {}\n")
    script = str(ROOT / "deployment/app-update.sh")
    return subprocess.run(["bash", script, mode, str(compose), str(tmp_path)],  # noqa: S603, S607
                          capture_output=True, text=True, timeout=60, check=False,
                          env={"PATH": f"{fake.parent}:/usr/bin:/bin", "HOME": str(tmp_path)})


def test_the_preflight_lets_a_strangers_install_through_and_the_owners_check_still_refuses_it(tmp_path: Path) -> None:
    """The newcomer test (2026-12-24, finding 5): the documented updater refused every install but the owner's, for a
    mapping only the owner's server has. The two-argument path (promote.sh's) keeps that check."""
    for mode, rc in (("--check-install", 0), ("--check", 1)):
        (tmp_path / mode).mkdir()
        done = _app_update(mode, tmp_path / mode, {"app": {"image": "static"}})
        assert done.returncode == rc, (mode, done.stdout, done.stderr)
        assert ("Rackett host mapping" in done.stderr) is (rc == 1)


def test_the_strangers_preflight_still_refuses_a_missing_gpu(tmp_path: Path) -> None:
    done = _app_update("--check-install", tmp_path, {"app": {"devices": ["/dev/nvidia-not-here:/dev/nvidia0"]}})
    assert done.returncode == 1 and "GPU devices" in done.stderr


def test_a_user_who_may_not_use_docker_is_told_what_to_type(install: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The newcomer test: the raw daemon error was the whole answer."""
    world = World()
    monkeypatch.setattr(world, "docker", lambda args: (1, "permission denied while trying to connect to the docker API "
                                                          "at unix:///var/run/docker.sock"))
    monkeypatch.setattr(world, "compose", lambda args: world.docker(args))
    with pytest.raises(su.Failed, match=r"usermod -aG docker .*as powerful as root.*again with sudo in front of it"):
        install(world).update(yes=True)


def test_s5_a_strangers_install_started_from_its_own_compose_file_updates(install: Any, tmp_path: Path) -> None:
    """Guard: the label naming this very Compose file is a stranger's normal case (the Jetson install)."""
    world = World()
    world.made_from = str((tmp_path / "docker-compose.yml").resolve())
    assert install(world).update(yes=True)["outcome"] == "updated"


def test_s6_every_compose_file_and_the_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = World()
    files = [tmp_path / "docker-compose.yml", tmp_path / "docker-compose.gpu.yml"]
    for f in files:
        f.write_text("services: {}\n")
    su.Install(files, tmp_path, tmp_path / "state", world).update(yes=True)
    assert world.compose_files_seen and all(seen == [str(f) for f in files] for seen in world.compose_files_seen)
    monkeypatch.setenv("CLEARSTREAM_COMPOSE_FILE", "/a/docker-compose.yml:/a/extra.yml")
    assert su.default_compose() == ["/a/docker-compose.yml", "/a/extra.yml"]
    monkeypatch.delenv("CLEARSTREAM_COMPOSE_FILE")
    (tmp_path / "deployment").mkdir()
    monkeypatch.setattr(su, "HERE", tmp_path / "deployment")
    (tmp_path / "docker-compose.override.yml").write_text("services: {}\n")
    assert su.default_compose() == [str(tmp_path / "docker-compose.yml"), str(tmp_path / "docker-compose.override.yml")]


def test_s7_failed_undos_keep_what_the_next_undo_needs(install: Any) -> None:
    """Failed on ad4230d: two failed undos made two newer copies, and the keep-2 rule removed the update's own."""
    world = World()
    rec = install(world).update(yes=True)
    world.images[OLD]["health"] = "unhealthy"  # the old version won't start here for now
    for _ in range(2):
        world.now += 600
        assert install(world).undo(yes=True)["outcome"] == "rolled_back"
    assert rec["snapshot"] in world.snapshots
    assert world.pruned[-1][-2:] == ["--protect", rec["rollback_tag"]]
    world.images[OLD]["health"] = "healthy"
    assert install(world).undo(yes=True)["outcome"] == "undone" and world.container["image"] == OLD


def test_n3_a_stopped_app_is_refused_in_plain_words(install: Any) -> None:
    world = World()
    world.container["running"] = False
    with pytest.raises(su.Refused, match=r"app is stopped .*docker compose up -d app"):
        install(world).update(yes=True)
    assert not world.ran("tag") and not world.ran("up") and not world.ran("build", "app")


# ----- #404 re-check items 2 and 3 (each failed on 5a3285b8)


def test_item3_a_run_killed_mid_build_leaves_a_record_and_undo_puts_the_tag_back(install: Any) -> None:
    """Failed on 5a3285b8: in_progress was written only before the recreate, so a kill as the build ended left no
    record (undo: "no update to undo") and the live tag on the unchecked build, which a plain `up -d` would start."""
    world = World()
    world.kill_at_build = True
    with pytest.raises(KeyboardInterrupt):
        install(world).update(yes=True)
    assert world.tags[APP_IMAGE] == NEW and world.container["image"] == OLD  # the live tag moved, the app didn't
    last = install(world).read("last.json")
    assert last["outcome"] == "in_progress" and world.tags[last["rollback_tag"]] == OLD
    rec = install(world).undo(yes=True)
    assert "put the image tag and the checkout back" in rec["words"]
    assert world.tags[APP_IMAGE] == OLD and world.git["head"] == OLD_REV and not world.ran("up")
    assert install(world).read("last.json")["outcome"] == "repaired"


def test_item3_a_refused_or_current_run_leaves_the_record_before_it(install: Any) -> None:
    world = World()
    install(world).update(yes=True)
    before = install(world).read("last.json")
    world.git["dirty"] = " M app/x.py\n"
    with pytest.raises(su.Refused):
        install(world).update(yes=True)
    assert install(world).read("last.json") == before  # this run's in_progress record went again


def test_item2_a_check_on_the_owners_host_says_so_and_fetches_nothing(install: Any, tmp_path: Path) -> None:
    """Failed on 5a3285b8: a check there fetched and could say "An update is ready" on production."""
    world = World()
    world.tags["clearstream-nas:before-87dbe98-20261204T085640Z"] = OLD
    with pytest.raises(su.Refused, match="managed by hand"):
        install(world).check()
    rec = json.loads((tmp_path / "state" / "check.json").read_text())
    assert rec["managed"] and not rec["update"] and "managed by hand" in rec["words"]
    assert not world.ran("fetch", "--quiet") and not world.ran("pull", "app")


def test_nothing_to_undo_is_refused(install: Any) -> None:
    with pytest.raises(su.Refused, match="no update to undo"):
        install(World()).undo(yes=True)


# ----- an install that pulls its image


def test_an_image_install_pulls_and_rolls_back_the_same_way(install: Any) -> None:
    world = World(builds=False)
    world.next_image.update(health="starting")
    rec = install(world).update(yes=True)
    assert rec["outcome"] == "rolled_back" and world.container["image"] == OLD and world.tags[APP_IMAGE] == OLD
    assert world.ran("pull", "app") and not world.ran("build", "app") and not world.ran("git", "merge")
    _vpn_stack_untouched(world)


# ----- check, status and the terminal entry


def test_check_says_what_is_waiting_and_who_is_watching(install: Any) -> None:
    world = World()
    world.watching = 1
    rec = install(world).check()
    assert rec["update"] and rec["behind"] == 3 and rec["watching"] == 1 and not rec["undo"]
    assert "3 new change(s)" in rec["words"]
    _nothing_changed(world)


def test_an_image_installs_check_leaves_the_tag_on_the_running_version(install: Any) -> None:
    """A check pulls; a plain `docker compose up -d` afterwards must still start the checked, running version."""
    world = World(builds=False)
    rec = install(world).check()
    assert rec["update"] and world.ran("pull", "app")
    assert world.tags[APP_IMAGE] == OLD and world.container["image"] == OLD and not world.ran("up")


def test_app_update_sh_routes_the_verbs_and_keeps_the_owners_form(tmp_path: Path) -> None:
    script = str(ROOT / "deployment/app-update.sh")
    out = subprocess.run(["bash", script, "status", "--state", str(tmp_path)],  # noqa: S603, S607
                         capture_output=True, text=True, timeout=60, check=False)
    assert out.returncode == 0 and "No update has run here yet." in out.stdout
    usage = subprocess.run(["bash", script], capture_output=True, text=True, timeout=60, check=False)  # noqa: S603, S607
    assert usage.returncode == 2 and "REVIEWED_COMPOSE_FILE LIVE_PROJECT_DIRECTORY" in usage.stderr


# ----- the scripts that run inside the containers, on a real SQLite database


def _script(script: str, data: Path, *args: str) -> dict[str, Any]:
    out = subprocess.run([sys.executable, "-c", script, *args], capture_output=True, text=True, timeout=60,  # noqa: S603
                         check=True, env={"CLEARSTREAM_DATA_DIR": str(data), "PORT": "9", "PATH": "/usr/bin:/bin"})
    return json.loads(out.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]


def _publish_and_rotate(data: Path, name: str, *needed: str) -> dict[str, Any]:
    receipt = _script(su.SNAPSHOT_SCRIPT, data, name, "publish")
    assert receipt["snapshot"] == name and receipt["sha256"] == hashlib.sha256((data / name).read_bytes()).hexdigest()
    assert _script(su.SNAPSHOT_SCRIPT, data, name, "rotate", receipt["sha256"], "2", *needed)["rotated"]
    return receipt


def test_snapshots_are_one_0600_file_each_two_kept_and_restored_only_on_a_schema_change(tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "clearstream.sqlite3")
    db.execute("PRAGMA journal_mode=WAL")  # as the app runs it (app/db.py)
    db.execute("CREATE TABLE media (id INTEGER PRIMARY KEY, path TEXT)")
    db.execute("CREATE TABLE user_playback (username TEXT, media_id INT, updated_at REAL)")
    db.executemany("INSERT INTO media(path) VALUES (?)", [("a",), ("b",), ("c",)])
    db.commit()
    names = [f"clearstream.sqlite3.before-update-2026120{d}T000000Z" for d in (1, 2, 3)]
    for name in names:
        got = _publish_and_rotate(tmp_path, name)
        assert got["snapshot"] == name and (tmp_path / name).stat().st_mode & 0o777 == 0o600
    left = sorted(p.name for p in tmp_path.iterdir() if "before-update" in p.name)
    assert left == names[1:]  # the newest two, and no -wal/-shm file beside any of them (found on the Jetson)
    probe = _script(su.PROBE, tmp_path)
    assert probe["library"] == 3 and probe["healthz"] == 0 and probe["schema"] == got["schema"]
    assert _script(su.RESTORE_SCRIPT, tmp_path, names[2]) == {"restored": False, "schema": got["schema"]}
    db.execute("CREATE TABLE added_by_the_new_version (x)")  # a migration...
    db.execute("DELETE FROM media WHERE path = 'c'")  # ...and a row the new version lost
    db.commit()
    db.close()
    back = _script(su.RESTORE_SCRIPT, tmp_path, names[2])
    assert back == {"restored": True, "schema": got["schema"]}
    assert _script(su.PROBE, tmp_path)["library"] == 3


# ----- prune-images.py keeps two rollback tags


def test_prune_keeps_the_two_newest_rollback_tags_and_never_a_before_tag() -> None:
    prune = _load("prune_images_rb", ROOT / "deployment/prune-images.py")
    tags = ["rollback-20261201T000000Z-aaaaaaa", "rollback-20261203T000000Z-ccccccc",
            "rollback-20261202T000000Z-bbbbbbb", "rollback-20261130T000000Z-9999999", "before-abc-20261101T000000Z",
            "rollback-20261129T000000Z-8888888", "rollback-20261128T000000Z-7777777"]
    ids = {t: f"sha256:{i}" for i, t in enumerate(tags)}
    ids["rollback-20261128T000000Z-7777777"] = "sha256:live"  # the running image, which has its own name too
    removed: list[str] = []

    def run(args: Any) -> str:
        args = list(args)
        if args[:2] == ["ps", "-aq"]:
            return "c1\nc2\n"
        if args[0] == "inspect":  # a stopped container still uses 8888888's image (its only name); c2 runs "live"
            return ids["rollback-20261129T000000Z-8888888"] + "\nsha256:live\n"
        if args[:2] == ["images", "--no-trunc"]:
            rows = [f"clearstream-nas\t{t}\t{ids[t]}" for t in tags] + ["someone/else\trollback-20261101T000000Z-"
                                                                        "1234567\tsha256:x",
                                                                        "clearstream-nas\tlocal\tsha256:live"]
            return "\n".join(rows) + "\n"
        if args[:2] == ["image", "inspect"]:
            return json.dumps([{"Id": i, "Config": {"Labels": {"org.opencontainers.image.title":
                                                               "Clearstream NAS" if i != "sha256:x" else "Other"}}}
                               for i in args[2:]])
        if args[0] == "images":
            return ""
        if args[0] == "rmi":
            removed.append(args[1])
            return ""
        raise AssertionError(args)
    assert prune.main(["--rollbacks", "2"], run=run) == 0
    assert removed == ["clearstream-nas:rollback-20261128T000000Z-7777777",  # a second name of the running image
                       "clearstream-nas:rollback-20261130T000000Z-9999999",
                       "clearstream-nas:rollback-20261201T000000Z-aaaaaaa"]
    removed.clear()
    assert prune.main([], run=run) == 0 and removed == []  # production's call touches no tag


# ----- day 32 (#409 B1): the init step's files before the app


def test_an_update_runs_the_init_step_from_the_new_image_before_recreating_the_app(install: Any) -> None:
    world = World()
    world.has_init = True
    rec = install(world).update(yes=True)
    assert rec["outcome"] == "updated" and rec["ok"]
    assert world.init_runs == [NEW], "once, from the image about to run, so its qBittorrent password file exists"
    verbs = [c[6:] for c in world.calls if c[:2] == ["docker", "compose"] and c[6] in ("run", "up")]
    assert verbs.index(["run", "--rm", "--no-deps", "-T", "init"]) < next(
        i for i, v in enumerate(verbs) if v[0] == "up"), verbs
    _vpn_stack_untouched(world)


class ChangeOver(World):
    """A day-31 install: its Compose file gains the init step only when the update's fast-forward lands."""

    def git_cmd(self, args: list[str]) -> tuple[int, str]:
        if args == ["merge", "--ff-only", "--quiet", "@{u}"]:
            self.has_init = True
        return super().git_cmd(args)


def test_the_update_that_brings_the_init_step_runs_it(install: Any) -> None:
    """#409 re-check S1: the Compose file was read (and kept) before the fast-forward, so the first update from an
    install made before #409 skipped init. Fail-before: init_runs == []."""
    world = ChangeOver()
    rec = install(world).update(yes=True)
    assert rec["outcome"] == "updated" and rec["ok"]
    assert world.init_runs == [NEW]


def test_an_update_of_a_compose_without_an_init_step_never_asks_for_one(install: Any) -> None:
    world = World()
    rec = install(world).update(yes=True)
    assert rec["ok"] and world.init_runs == []


# Real rollback rehearsals. No service, Docker volume, or installed database is involved.
LIVE = "clearstream.sqlite3"
COPIES = [f"{LIVE}.before-update-2026120{n}T000000Z" for n in range(1, 5)]


def _family(path: Path) -> sqlite3.Connection:
    from app.db import SCHEMA

    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    db.executescript("""
        INSERT INTO users VALUES ('one', 'fake-a'), ('two', 'fake-b');
        INSERT INTO media(id, root_index, rel_path, title, kind, mime, size, mtime, indexed_at)
        VALUES (7,0,'a.mp4','A','movie','video/mp4',123,1,2), (8,0,'b.mp4','B','movie','video/mp4',456,2,3);
        INSERT INTO user_playback(username, media_id, position, duration, updated_at)
        VALUES ('one',7,53.75,300,10), ('two',7,101,300,11), ('two',8,77,250,12);
    """)
    return db


def _damage(path: Path) -> None:
    # Break a b-tree outside sqlite_master. A schema fingerprint still succeeds.
    with closing(sqlite3.connect(path)) as db:
        page = db.execute("SELECT rootpage FROM sqlite_master WHERE name='sessions'").fetchone()[0]
        size = db.execute("PRAGMA page_size").fetchone()[0]
    with path.open("r+b") as f:
        f.seek((page - 1) * size)
        f.write(b"\x00")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] > 0


@pytest.mark.parametrize("bad", ["missing", "zero", "empty", "unrelated", "corrupt"])
def test_bad_source_never_publishes_or_prunes(tmp_path: Path, bad: str) -> None:
    live = tmp_path / LIVE
    _family(live).close()
    for name in COPIES[:2]:
        _script(su.SNAPSHOT_SCRIPT, tmp_path, name, "2")
    if bad == "corrupt":
        _damage(live)
    else:
        live.unlink()
        if bad != "missing":
            with closing(sqlite3.connect(live)) as db:
                if bad == "empty":
                    db.execute("VACUUM")
                if bad == "unrelated":
                    db.execute("CREATE TABLE unrelated (id)")
    def files() -> dict[str, bytes]:
        # A read-only WAL connection can leave the live shared-memory index and empty WAL behind.
        return {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.name not in (LIVE + "-shm", LIVE + "-wal")}

    previous = files()
    with pytest.raises(subprocess.CalledProcessError):
        _script(su.SNAPSHOT_SCRIPT, tmp_path, COPIES[2], "2")
    assert files() == previous


@pytest.mark.parametrize("bad", ["missing", "zero", "corrupt", "truncated", "sidecar"])
def test_bad_legacy_copy_cannot_replace_live(tmp_path: Path, bad: str) -> None:
    live, snap = tmp_path / LIVE, tmp_path / COPIES[0]
    with closing(_family(live)) as db:
        _script(su.SNAPSHOT_SCRIPT, tmp_path, snap.name, "2")
        db.executescript("CREATE TABLE migrated(x); UPDATE user_playback SET position = 120;")
    if bad == "corrupt":
        _damage(snap)
    elif bad == "zero":
        snap.write_bytes(b"")
    elif bad == "missing":
        snap.unlink()
    elif bad == "sidecar":
        (tmp_path / (snap.name + "-wal")).write_bytes(b"incomplete")
    else:
        snap.write_bytes(snap.read_bytes()[:-4096])
    original = live.read_bytes()
    with pytest.raises(subprocess.CalledProcessError):
        _script(su.RESTORE_SCRIPT, tmp_path, snap.name)
    assert live.read_bytes() == original


def test_offline_restore_rehearsal_from_open_wal(tmp_path: Path) -> None:
    live, snap = tmp_path / LIVE, tmp_path / COPIES[0]
    with closing(_family(live)) as db:
        got = _script(su.SNAPSHOT_SCRIPT, tmp_path, snap.name, "2")
        assert got["sha256"] == hashlib.sha256(snap.read_bytes()).hexdigest()
        assert got["bytes"] == snap.stat().st_size
        db.executescript("CREATE TABLE migrated(x); DELETE FROM users; DELETE FROM media; DELETE FROM user_playback;")
    back = _script(su.RESTORE_SCRIPT, tmp_path, snap.name, got["sha256"])
    assert back == {"restored": True, "schema": got["schema"]}
    with closing(sqlite3.connect(live)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("SELECT * FROM users ORDER BY username").fetchall() == [("one", "fake-a"), ("two", "fake-b")]
        assert db.execute("SELECT id, rel_path FROM media ORDER BY id").fetchall() == [(7, "a.mp4"), (8, "b.mp4")]
        assert db.execute("SELECT username, media_id, position FROM user_playback ORDER BY 1,2").fetchall() == [
            ("one", 7, 53.75), ("two", 7, 101), ("two", 8, 77)]


@pytest.mark.parametrize("fault", ["missing_rows", "disk_full", "interrupted", "timeout", "sync"])
def test_backup_fault_preserves_previous_generations(tmp_path: Path, fault: str) -> None:
    with closing(_family(tmp_path / LIVE)) as db:
        for name in COPIES[:2]:
            _script(su.SNAPSHOT_SCRIPT, tmp_path, name, "2")
        previous = {name: (tmp_path / name).read_bytes() for name in COPIES[:2]}
        db.executescript("UPDATE user_playback SET position = 121;")
        # Inject at the actual SQLite backup boundary. A "successful" copy can still be
        # structurally valid and have the right schema but lack an account's Continue rows.
        injection = """
import os, sqlite3, sys
fault = sys.argv.pop()
original = sqlite3.connect
class Fault(sqlite3.Connection):
    def backup(self, dst, **kwargs):
        if fault == "disk_full":
            dst.execute("PRAGMA max_page_count = 2")
        if fault == "timeout":
            global deadline
            deadline = 0
        super().backup(dst, **kwargs)
        if fault == "missing_rows":
            dst.execute("DELETE FROM user_playback WHERE username = 'one'")
            dst.commit()
        if fault == "interrupted":
            os._exit(137)
def fail_sync(fd):
    raise OSError(28, "no space left")
if fault == "sync":
    os.fsync = fail_sync
sqlite3.connect = lambda *a, **kw: original(*a, factory=Fault, **kw)
"""
        with pytest.raises(subprocess.CalledProcessError) as err:
            _script(injection + su.SNAPSHOT_SCRIPT, tmp_path, COPIES[2], "2", fault)
        if fault == "disk_full":
            assert "database or disk is full" in err.value.stderr
        if fault == "interrupted":
            assert err.value.returncode == 137
        if fault == "timeout":
            assert "TimeoutError" in err.value.stderr
        assert not (tmp_path / COPIES[2]).exists()
        assert {name: (tmp_path / name).read_bytes() for name in previous} == previous
        if fault != "interrupted":
            assert not any(p.name.endswith(".part") for p in tmp_path.iterdir())
        else:
            # A hard kill can leave private staging files. A retry never reuses them.
            assert _publish_and_rotate(tmp_path, COPIES[2], COPIES[0])["snapshot"] == COPIES[2]
            assert (tmp_path / COPIES[0]).read_bytes() == previous[COPIES[0]]


def test_hold_collision_and_clock_rollback(tmp_path: Path) -> None:
    with closing(_family(tmp_path / LIVE)) as db:
        for name in COPIES[1:]:
            _script(su.SNAPSHOT_SCRIPT, tmp_path, name, "0")
        held = {name: (tmp_path / name).read_bytes() for name in COPIES[1:]}
        db.executescript("DELETE FROM user_playback;")
        with pytest.raises(subprocess.CalledProcessError):
            _script(su.SNAPSHOT_SCRIPT, tmp_path, COPIES[1], "0")
        assert all((tmp_path / name).read_bytes() == content for name, content in held.items())
        _publish_and_rotate(tmp_path, COPIES[0], COPIES[1])
        assert sorted(p.name for p in tmp_path.iterdir() if "before-update" in p.name) == [*COPIES[:2], COPIES[3]]


def test_changed_but_well_formed_snapshot_refused_before_restore(tmp_path: Path) -> None:
    live, snap = tmp_path / LIVE, tmp_path / COPIES[0]
    with closing(_family(live)) as db:
        got = _script(su.SNAPSHOT_SCRIPT, tmp_path, snap.name, "2")
        db.executescript("CREATE TABLE migrated(x);")
    with closing(sqlite3.connect(snap)) as copy:
        copy.executescript("UPDATE user_playback SET position = 0;")
        assert copy.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    original = live.read_bytes()
    with pytest.raises(subprocess.CalledProcessError):
        _script(su.RESTORE_SCRIPT, tmp_path, snap.name, got["sha256"])
    assert live.read_bytes() == original


@pytest.mark.parametrize("failure", ["error", "timeout", "no_answer", "wrong_name", "bad_size", "no_digest", "wrong_schema"])
def test_no_switch_without_verified_receipt(install: Any, failure: str) -> None:
    class BadAnswer(World):
        def docker(self, args: list[str]) -> tuple[int, str]:
            if su.SNAPSHOT_SCRIPT not in args:
                return super().docker(args)
            if failure in ("error", "timeout"):
                return (124 if failure == "timeout" else 1), "private row or path"
            if failure == "no_answer":
                return 0, "{}"
            result: dict[str, Any] = {"snapshot": args[5], "schema": SCHEMA_1, "bytes": 8192, "sha256": "a" * 64}
            result.update({"wrong_name": {"snapshot": COPIES[0]}, "bad_size": {"bytes": 0},
                           "no_digest": {"sha256": None}, "wrong_schema": {"schema": SCHEMA_2}}[failure])
            return 0, json.dumps(result)

    world = BadAnswer()
    inst = install(world)
    previous = {"outcome": "updated", "snapshot": COPIES[0], "rollback_tag": "previous"}
    inst.write("last.json", previous)
    with pytest.raises(su.Refused, match="stopped before restarting") as exc:
        inst.update(yes=True)
    assert "private" not in str(exc.value) and "disk" in str(exc.value)
    assert inst.read("last.json") == previous
    _nothing_changed(world)


def test_no_restore_success_on_bad_or_missing_response(install: Any) -> None:
    class BadRestore(World):
        def compose(self, args: list[str]) -> tuple[int, str]:
            if su.RESTORE_SCRIPT in args:
                return 0, json.dumps({"restored": "false", "schema": SCHEMA_1})
            return super().compose(args)

    world = BadRestore()
    world.next_image.update(migrate=SCHEMA_2, signin=False)
    rec = install(world).update(yes=True)
    assert rec["outcome"] == "rollback_failed" and not rec["restored"]
    assert "could not confirm the restore" in rec["words"]
    assert not world.container["running"] and not world.pruned


def test_legacy_undo_passes_no_digest(install: Any) -> None:
    class Legacy(World):
        def compose(self, args: list[str]) -> tuple[int, str]:
            if su.RESTORE_SCRIPT in args:
                assert args[9:] == [name]
                return 0, json.dumps({"restored": False, "schema": SCHEMA_1})
            return super().compose(args)

    world = Legacy()
    inst = install(world)
    rec = inst.update(yes=True)
    name = rec["snapshot"]
    del rec["snapshot_sha256"]
    inst.write("last.json", rec)
    world.now += 60
    assert inst.undo(yes=True)["outcome"] == "undone"
    assert world.ran(su.RESTORE_SCRIPT)


def test_restore_uses_only_verified_pages_during_concurrent_edit(tmp_path: Path) -> None:
    live, snap = tmp_path / LIVE, tmp_path / COPIES[0]
    with closing(_family(live)) as db:
        db.executescript("""
            CREATE TABLE padding(x);
            WITH RECURSIVE seq(n) AS (VALUES(0) UNION ALL SELECT n+1 FROM seq WHERE n < 6000)
            INSERT INTO padding SELECT zeroblob(3000) FROM seq;
            UPDATE user_playback SET position=612.75 WHERE username='one';
        """)
        receipt = _script(su.SNAPSHOT_SCRIPT, tmp_path, snap.name, "2")
        db.executescript("CREATE TABLE migrated(x); UPDATE user_playback SET position=999;")
    # Over 6,000 pages. Edit the public copy after verification but before SQLite fetches uncached pages.
    injection = """
import sqlite3
original = sqlite3.connect
class Race(sqlite3.Connection):
    def backup(self, dst, **kw):
        self.execute("PRAGMA cache_size=256")
        assert self.execute("PRAGMA page_count").fetchone()[0] > 6000
        edit = original(snap)
        edit.executescript("UPDATE user_playback SET position=111;")
        edit.close()
        super().backup(dst, **kw)
sqlite3.connect = lambda *a, **kw: original(*a, factory=Race, **kw)
"""
    assert _script(injection + su.RESTORE_SCRIPT, tmp_path, snap.name, receipt["sha256"])["restored"]
    assert hashlib.sha256(snap.read_bytes()).hexdigest() != receipt["sha256"]
    with closing(sqlite3.connect(live)) as restored:
        assert restored.execute("SELECT position FROM user_playback ORDER BY username, media_id").fetchall() == [
            (612.75,), (101.0,), (77.0,)]


@pytest.mark.parametrize("phase", ["after_file_sync", "after_directory_sync", "schema_change", "before_rotation"])
def test_prior_generations_survive_failed_publication(tmp_path: Path, phase: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(su, "legal_hold", lambda: False)
    with closing(_family(tmp_path / LIVE)) as db:
        for name in COPIES[:2]:
            receipt = _script(su.SNAPSHOT_SCRIPT, tmp_path, name, "2")
        if phase == "schema_change":
            db.execute("CREATE TABLE changed_since_probe(x)")
        else:
            (tmp_path / COPIES[1]).write_bytes(b"damaged")
    previous = {name: (tmp_path / name).read_bytes() for name in COPIES[:2]}

    class RealCopies(World):
        def docker(self, args: list[str]) -> tuple[int, str]:
            assert su.SNAPSHOT_SCRIPT in args
            injection = """
import os, stat
sync = os.fsync
def fault(fd):
    sync(fd)
    if stat.S_ISREG(os.fstat(fd).st_mode):
        os.truncate(part,4096)
os.fsync = fault
"""
            if phase == "after_directory_sync":
                injection = injection.replace("S_ISREG", "S_ISDIR").replace("truncate(part", "truncate(snap")
            if phase == "before_rotation" and args[6] == "rotate":
                (tmp_path / COPIES[2]).write_bytes(b"changed after acceptance")
            script = (injection if phase.startswith("after_") else "") + su.SNAPSHOT_SCRIPT
            try:
                return 0, json.dumps(_script(script, tmp_path, *args[5:]))
            except subprocess.CalledProcessError as exc:
                return exc.returncode, exc.stderr

    world = RealCopies()
    inst = su.Install(tmp_path / "compose.yml", tmp_path, tmp_path / "state", world)
    with pytest.raises(su.Failed):
        inst.snapshot("c1", 1796256000, {"schema": receipt["schema"]})
    assert bool(world.ran("rotate")) == (phase == "before_rotation")
    assert {name: (tmp_path / name).read_bytes() for name in previous} == previous


def test_detached_legacy_wal_cannot_replace_live(tmp_path: Path) -> None:
    live, snap = tmp_path / LIVE, tmp_path / COPIES[0]
    with closing(_family(live)) as db:
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.executescript("UPDATE user_playback SET position=612.75 WHERE username='one';")
        snap.write_bytes(live.read_bytes())
        assert snap.read_bytes()[18:20] == b"\x02\x02"
        db.executescript("CREATE TABLE migrated(x); UPDATE user_playback SET position=999;")
    previous = live.read_bytes()
    with pytest.raises(subprocess.CalledProcessError):
        _script(su.RESTORE_SCRIPT, tmp_path, snap.name)
    assert live.read_bytes() == previous


@pytest.mark.parametrize("invalid", [None, "", False, "ab", 42, ["bad"]])
def test_present_invalid_digest_cannot_use_legacy_restore(install: Any, invalid: Any) -> None:
    world = World()
    inst = install(world)
    entry = inst.update(yes=True)
    entry["snapshot_sha256"] = invalid
    inst.write("last.json", entry)
    previous = inst.path("last.json").read_bytes()
    world.now += 60
    with pytest.raises(su.Refused, match="checksum"):
        inst.undo(yes=True)
    assert not world.ran("stop") and not world.ran(su.RESTORE_SCRIPT)
    assert inst.path("last.json").read_bytes() == previous


def test_legal_hold_never_authorizes_rotation(install: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(su, "legal_hold", lambda: True)
    world = World()
    world.snapshots = {name: dict(world.db) for name in COPIES}
    assert install(world).update(yes=True)["ok"]
    assert world.ran("publish") and not world.ran("rotate")
    assert set(COPIES) < set(world.snapshots)
