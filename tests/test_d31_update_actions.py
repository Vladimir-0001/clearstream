"""The host helper's update actions and the Settings notes' signal (day 31; deployment/host-helper/update_actions.py,
docs/SECURITY.md "Day 31: the update actions").

The lead's conditions (2026-12-04), each pinned here: gated on CLEARSTREAM_COMPOSE_FILE (``not_configured`` on
production); a fixed argv with no request words and no VPN-stack name; counted against the restart caps; never a
watchdog rule's action; one at a time; a phone alert per press; the notes' rules alert-only with a 6 h cool-down and 1
an hour. The contract part loads #377/#382's clearstream_helper.py and joins this module to it; it skips until that
file is on this branch.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "deployment/host-helper/clearstream_helper.py"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ua = _load("update_actions", ROOT / "deployment/host-helper/update_actions.py")


class Runner:
    """The host, scripted, with the helper Runner's signature."""

    def __init__(self, answer: dict[str, Any] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.answer = answer if answer is not None else {"ok": True, "words": "Updated Static from a to b."}
        self.notes: list[tuple[str, str]] = []

    def run(self, argv: list[str], timeout: float = 60.0) -> tuple[int, str]:
        self.calls.append(list(argv))
        return (0 if self.answer.get("ok") else 1), "Building…\n" + json.dumps(self.answer) + "\n"

    def notify(self, title: str, text: str) -> None:
        self.notes.append((title, text))


@pytest.fixture
def configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CLEARSTREAM_COMPOSE_FILE", "/srv/clearstream/docker-compose.yml")
    monkeypatch.setenv("CLEARSTREAM_SAFE_UPDATE", "1")
    monkeypatch.setenv("CLEARSTREAM_UPDATE_STATE", str(tmp_path / "updates"))
    return tmp_path / "updates"


def test_s4_connectors_alone_never_switch_on_update_now(configured: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#404 review S4 (lead decision). Failed on ad4230d: CLEARSTREAM_COMPOSE_FILE alone (the connectors' switch)
    switched the update actions on too."""
    monkeypatch.delenv("CLEARSTREAM_SAFE_UPDATE")
    runner = Runner()
    assert ua.run("update-app", runner) == (False, ua.NOT_CONFIGURED)
    assert ua.read("update-check", runner)["error"] == "not_configured"
    monkeypatch.setenv("CLEARSTREAM_SAFE_UPDATE", "yes")  # only "1" counts
    assert ua.run("undo-update", runner) == (False, ua.NOT_CONFIGURED)
    assert runner.calls == []


def test_s6_every_compose_file_reaches_the_command(configured: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_COMPOSE_FILE", "/srv/c/docker-compose.yml:/srv/c/docker-compose.gpu.yml")
    assert ua.argv("update-app")[5:9] == ["--compose", "/srv/c/docker-compose.yml",
                                          "--compose", "/srv/c/docker-compose.gpu.yml"]


def test_production_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLEARSTREAM_COMPOSE_FILE", raising=False)
    runner = Runner()
    assert ua.run("update-app", runner) == (False, ua.NOT_CONFIGURED)
    assert ua.answer("undo-update", runner)["error"] == "not_configured"
    assert ua.read("update-check", runner) == {"configured": False, "error": "not_configured"}
    assert runner.calls == []


def test_each_action_is_one_fixed_command(configured: Path) -> None:
    runner = Runner()
    assert ua.run("update-app", runner) == (True, "Updated Static from a to b.")
    assert ua.run("undo-update", Runner({"ok": False, "words": "went back by itself"})) == (False,
                                                                                            "went back by itself")
    assert runner.calls == [[sys.executable, "-I", str(ROOT / "deployment/safe-update.py"), "update", "--json", "--compose",
                             "/srv/clearstream/docker-compose.yml", "--state", str(configured), "--yes"]]
    assert ua.run("restart-vpn", runner) == (False, "not an action")


def test_pt103_every_command_runs_python_isolated(configured: Path) -> None:
    """PT-103 (cycle 33): ``-I`` before the script, so PYTHONPATH/PYTHONSTARTUP, user site-packages and a planted module
    beside safe-update.py can't run code inside an update the helper starts."""
    for action in ("update-app", "undo-update", "update-check"):
        cmd = ua.argv(action)
        assert cmd[:3] == [sys.executable, "-I", str(ROOT / "deployment/safe-update.py")], cmd


def test_a_compose_path_cant_smuggle_in_the_vpn_stack(configured: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLEARSTREAM_COMPOSE_FILE", "/srv/gluetun/docker-compose.yml")
    runner = Runner()
    ok, why = ua.run("update-app", runner)
    assert not ok and "VPN stack" in why and runner.calls == []


def test_the_check_reads_at_once_and_says_who_is_watching(configured: Path, tmp_path: Path,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "clearstream.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE user_playback (username TEXT, media_id INT, updated_at REAL)")
    conn.executemany("INSERT INTO user_playback VALUES (?, 1, ?)", [("a", time.time()), ("b", time.time() - 5),
                                                                    ("c", time.time() - 3600)])
    conn.commit()
    conn.close()
    monkeypatch.setenv("CLEARSTREAM_HELPER_APP_DB", str(db))
    configured.mkdir()
    (configured / "check.json").write_text(json.dumps({"at": time.time(), "update": True, "behind": 2,
                                                       "current": "1111111", "available": "2222222"}))
    (configured / "last.json").write_text(json.dumps({"at": 1, "action": "update", "outcome": "updated",
                                                      "rollback_tag": "clearstream-nas:rollback-x",
                                                      "snapshot_at": 1.0, "words": "Updated."}))
    runner = Runner()
    snap = ua.read("update-check", runner, background=False)
    assert snap["update"] and snap["behind"] == 2 and snap["undo"] and snap["undo_snapshot_at"] == 1.0
    assert snap["watching"] == 2  # a count only, never who
    assert runner.calls == []  # a fresh check is reused: nothing ran
    (configured / "check.json").write_text(json.dumps({"at": time.time() - ua.CHECK_FRESH - 1}))
    ua.read("update-check", runner, background=False)
    assert [c[3] for c in runner.calls] == ["check"]


def test_notes_come_from_the_apps_file_and_the_data_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "clearstream.sqlite3"
    now = time.time()

    class Disk:
        f_bavail, f_frsize = 10 * 1024**2, 4096  # 40 GB free (a CI tmpfs has under the 1 GB floor)

    monkeypatch.setattr(ua.os, "statvfs", lambda path: Disk())
    (tmp_path / ua.NOTES_FILE).write_text(json.dumps({"at": now, "notes": [{"kind": "key_dead", "words": "x"},
                                                                          {"kind": "made_up"}]}))
    assert ua.notes(str(db), now=now) == {"key_dead"}
    assert ua.notes(str(db), now=now + ua.NOTES_FRESH + 1) is None  # a stale file says nothing

    class Full:
        f_bavail, f_frsize = 10, 4096

    monkeypatch.setattr(ua.os, "statvfs", lambda path: Full())
    # the app can't write on a full data disk: the helper measures it itself
    assert ua.notes(str(db), now=now + ua.NOTES_FRESH + 1) == {"data_disk_low"}
    assert ua.notes("") is None


def test_the_notes_rules_only_alert_every_6_hours_without_names() -> None:
    assert {r["when"][0]["kind"] for r in ua.NOTE_RULES} == set(ua.KINDS)
    for rule in ua.NOTE_RULES:
        assert rule["action"] == "alert" and rule["cooldown"] == 21600 and rule["per_hour"] == 1
        for key in ("title", "alert"):
            assert len(rule[key]) < 300 and "{" not in rule[key]


# ----- the contract: joined to #377/#382's helper


@pytest.fixture
def helper(monkeypatch: pytest.MonkeyPatch) -> Any:
    if not HELPER.exists():
        pytest.skip("#377/#382's clearstream_helper.py isn't on this branch yet")
    module = _load(f"clearstream_helper_{os.getpid()}", HELPER)  # a copy of its own: join changes its tables
    monkeypatch.setenv("CLEARSTREAM_COMPOSE_FILE", "/srv/clearstream/docker-compose.yml")
    monkeypatch.setenv("CLEARSTREAM_SAFE_UPDATE", "1")  # the helper's unit opted in when it started (S4)
    assert ua.join(module) == ["update-app", "undo-update", "update-check"]
    return module


def _ask(h: Any, action: str) -> dict[str, Any]:
    return h.handle(json.dumps({"token": "t" * 43, "action": action}).encode(), os.getuid())  # type: ignore[no-any-return]


def test_joined_production_answers_not_configured_and_spends_no_cap(helper: Any, tmp_path: Path,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLEARSTREAM_COMPOSE_FILE", raising=False)
    runner = Runner()
    host = helper.Host(runner, helper.Store(tmp_path / "state"))
    h = helper.Helper(host, "t" * 43, background=False)
    assert _ask(h, "update-app")["error"] == "not_configured"
    assert _ask(h, "update-check") == {"ok": True, "snapshot": {"configured": False, "error": "not_configured"}}
    assert runner.calls == [] and runner.notes == []


def test_joined_a_press_runs_once_alerts_and_counts_against_the_caps(helper: Any, configured: Path, tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    runner = Runner()
    host = helper.Host(runner, helper.Store(tmp_path / "state"))
    h = helper.Helper(host, "t" * 43, background=False)
    first = _ask(h, "update-app")
    assert first["ok"] and first["accepted"] and "job" in first
    assert [c[3] for c in runner.calls] == ["update"]
    assert runner.notes and "updated Static" in runner.notes[0][0]  # the owner hears of every press
    again = _ask(h, "update-app")
    assert again["error"] == "limited"  # the helper's cool-down: not twice in a row
    assert [c[3] for c in runner.calls] == ["update"]


def test_s4_joined_without_the_opt_in_a_press_is_an_unknown_action(tmp_path: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    if not HELPER.exists():
        pytest.skip("#377/#382's clearstream_helper.py isn't on this branch yet")
    monkeypatch.setenv("CLEARSTREAM_COMPOSE_FILE", "/srv/clearstream/docker-compose.yml")  # connectors on
    monkeypatch.delenv("CLEARSTREAM_SAFE_UPDATE", raising=False)
    module = _load(f"clearstream_helper_s4_{os.getpid()}", HELPER)
    assert ua.join(module) == ["update-check"]
    runner = Runner()
    h = module.Helper(module.Host(runner, module.Store(tmp_path / "state")), "t" * 43, background=False)
    assert _ask(h, "update-app")["error"] == "unknown action"
    assert runner.calls == [] and runner.notes == []


def test_joined_no_watchdog_rule_may_name_them_and_the_notes_rules_load(helper: Any) -> None:
    for action in ua.ACTIONS:
        bad = dict(ua.NOTE_RULES[0], name="sneaky", action=action)
        assert any("action must be one of" in e for e in helper.rule_errors([bad]))
    assert helper.rule_errors(ua.NOTE_RULES) == []
    assert "app_note" in helper.SIGNALS
