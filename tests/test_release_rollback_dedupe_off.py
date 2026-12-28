"""Every release rollback turns auto_dedupe off before the old image starts (lead, 2026-12-26; docs/SERVER-MOVE.md Q9).

Why: an image older than the kept-copies guard (_kept_by_person in app/caretaker.py) would let auto_dedupe set aside
a second copy someone asked to keep. So the rollback, automatic (rc 9) or by hand (``release-on-host.sh rollback``),
stops the app, remembers auto_dedupe, turns it off, starts the old image and checks the old app reads it off; the next
release puts the remembered value back once its new app (with the guard) is ready.

These tests run scripts/move/release-on-host.sh against a fake ``docker``. The DB is a real SQLite file; every
``docker exec -i`` / ``docker run -i`` script runs in local python3 from a stub app folder for the live image (the old
app has no guard, the new one has), so the old app's own ``caretaker.config()`` is what reads the value back.
"""

import hashlib
import json
import os
import sqlite3
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts" / "move" / "release-on-host.sh"
REMOTE = ROOT / "scripts" / "move" / "remote-release.sh"
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
SHA = "c" * 40
INSPECT = "fake image inspect"
KEY = "caretaker:config"

FAKE_DOCKER = r"""#!/bin/bash
# Fake docker: state in $FAKE (live, tagged, events); the app folder for an image is $FAKE/srv-<old|new>.
F=$FAKE; cur() { cat "$F/live"; }
srv() { if [[ $1 == "$NEW_IMAGE" ]]; then echo "$F/srv-new"; else echo "$F/srv-old"; fi; }
py() {  # py IMAGE ARGS...: the image's python, run from its app folder
  local img=$1 d; d=$(srv "$1"); shift
  [[ $2 == off || $2 == restore || $2 == reads ]] && echo "$img $2 $(cur | cut -c8-10)" >> "$F/events"
  cd "$d" && python3 "$@"
}
case $1 in
images) echo "$NEW_IMAGE";;
image) shift; [[ $1 == inspect ]] || exit 1; shift
  [[ -f "$F/old-gone" && $1 == sha256:a* ]] && exit 1
  if [[ $2 == '{{.Id}}' ]]; then cat "$F/tagged"; else echo "$FAKE_INSPECT"; fi;;
inspect) case $3 in
  '{{.Image}}') cur;;
  '{{.State.Status}} {{.State.Health.Status}}') echo "running healthy";;
  '{{.State.StartedAt}}') echo "2026-01-01T00:00:00Z";;
  '{{.State.Health.Status}}') echo healthy;;
  '{{.Image}} {{.State.Health.Status}}') echo "$(cur) healthy";;
  '{{.Config.User}}') echo 1000:1000;;
  *) exit 1;; esac;;
tag) [[ -f "$F/tag-fails" && $3 == "$LIVE" && $2 == sha256:a* ]] && exit 1
  [[ $3 == "$LIVE" ]] && echo "$2" > "$F/tagged"; exit 0;;
info) echo "$F";;
compose) for a in "$@"; do
    [[ $a == up ]] && { cp "$F/tagged" "$F/live"; echo "up $(cut -c8-10 "$F/live")" >> "$F/events"; }
    [[ $a == stop ]] && echo stop >> "$F/events"; done; exit 0;;
run) [[ -f "$F/run-fails" ]] && { echo "docker: run refused" >&2; exit 125; }
  [[ -f "$F/run-hangs" ]] && exec sleep 60
  # the app's /data is 0700 for its own user (compose user: PUID), not the image's: without it, no DB (drill 12-26)
  [[ " $* " == *" --user 1000:1000 "* ]] || { echo "sqlite3.OperationalError: unable to open database file" >&2; exit 1; }
  shift; img=""; while [[ $# -gt 0 && $1 != - ]]; do [[ $1 == sha256:* ]] && img=$1; shift; done
  echo "run $img" >> "$F/events"; py "$img" "$@";;
exec) if [[ $2 == -i ]]; then shift 3; py "$(cur)" "${@:2}"
  elif [[ $3 == grep ]]; then cd "$(srv "$(cur)")" && "${@:3}"
  else echo 200; fi;;
logs) :;;
rm) echo "rm $*" >> "$F/rm";;
*) exit 1;;
esac
"""

CARETAKER = '''import json
CONFIG_KEY = "caretaker:config"
DEFAULTS = {"auto_dedupe": True, "interval_hours": 6}


def config(db):
    raw = db.get_setting(CONFIG_KEY)
    try:
        stored = json.loads(raw) if raw else {}
    except ValueError:
        stored = {}
    return {**DEFAULTS, **(stored if isinstance(stored, dict) else {})}
'''
GUARD = '''

def _kept_by_person(db, item):
    return False
'''


def _setup(tmp_path: Path, cfg: dict | None, *, postdeploy_fails: bool = False, new_has_guard: bool = True):
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "live").write_text(OLD + "\n")
    (fake / "tagged").write_text(OLD + "\n")
    for name, code in (("srv-old", CARETAKER), ("srv-new", CARETAKER + (GUARD if new_has_guard else ""))):
        (fake / name / "app").mkdir(parents=True)
        (fake / name / "app" / "__init__.py").write_text("")
        (fake / name / "app" / "caretaker.py").write_text(code)
    db = tmp_path / "data" / "clearstream.sqlite3"
    db.parent.mkdir()
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        c.execute("INSERT INTO settings VALUES ('other', 'x')")
        if cfg is not None:
            c.execute("INSERT INTO settings VALUES (?, ?)", (KEY, json.dumps(cfg)))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    run = tmp_path / "state" / "20261226000000-ccccccc"
    run.mkdir(parents=True)
    # The release's postdeploy-check carries --revision; the rollback's does not (shown, not judged).
    fail = "1 if '--revision' in sys.argv else 0" if postdeploy_fails else "0"
    (run / "postdeploy-check.py").write_text(f"import sys\nsys.exit({fail})\n")
    fp = hashlib.sha256((INSPECT + "\n").encode()).hexdigest()
    (run / "params").write_text("\n".join([
        f"FP={fp}", f"SHA={SHA}", "LIVE_TAG=clearstream-nas:live", "SERVICE=app", "CONTAINER=clearstream",
        f"PROJECT_DIR={tmp_path}", f"COMPOSE_FILES={tmp_path}/compose.yml", "WATCH_MIN=1", "WATCH_EVERY=0",
        "READY_SECS=5", "MIN_UPTIME=0", "MIN_FREE_GIB=0", f"DB_IN_CONTAINER={db}",
        f"BACKUP_DIR_IN_CONTAINER={tmp_path}/backups", "ROUTE_WORDS=api"]) + "\n")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE": str(fake), "NEW_IMAGE": NEW,
           "FAKE_INSPECT": INSPECT, "LIVE": "clearstream-nas:live"}
    return run, env, db


def _run(run: Path, env: dict, mode: str = "run", target: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(RUNNER), mode, str(target or run)], env=env, capture_output=True,  # noqa: S603, S607
                          text=True, timeout=120)


def _cfg(db: Path) -> dict:
    with sqlite3.connect(db) as c:
        row = c.execute("SELECT value FROM settings WHERE key = ?", (KEY,)).fetchone()
    return json.loads(row[0]) if row else {}


def _events(run: Path) -> list[str]:
    return (run.parents[1] / "fake" / "events").read_text().splitlines()


def _next_release(tmp_path: Path, env: dict) -> Path:
    """A second run folder in the same state dir, releasing the same new image again after the rollback."""
    first = tmp_path / "state" / "20261226000000-ccccccc"
    run = tmp_path / "state" / "20261226010000-ccccccc"
    run.mkdir()
    (run / "params").write_text((first / "params").read_text())
    (run / "postdeploy-check.py").write_text("import sys\nsys.exit(0)\n")
    return run


def test_the_automatic_rollback_turns_auto_dedupe_off_before_the_old_image_starts(tmp_path):
    run, env, db = _setup(tmp_path, {"auto_dedupe": True, "interval_hours": 3}, postdeploy_fails=True)
    r = _run(run, env)
    assert r.returncode == 9, r.stdout + r.stderr
    assert (run / "phase").read_text().strip() == "rolled-back"
    assert _cfg(db) == {"auto_dedupe": False, "interval_hours": 3}, "off, the rest untouched"
    # Stop, write off in a throwaway container of the OLD image while stopped, only then start it, then read back.
    assert _events(run) == ["up bbb", "stop", f"run {OLD}", f"{OLD} off bbb", "up aaa", f"{OLD} reads aaa"], _events(run)
    assert (run.parent / "auto-dedupe-restore").read_text().strip() == "true"
    result = (run / "result").read_text()
    assert "live is the old image again" in result
    assert ("auto_dedupe off (was true, set while the app was stopped; the old app reads off (the app's own config()))"
            in result), result


def test_absent_means_on_and_is_remembered_as_absent(tmp_path):
    run, env, db = _setup(tmp_path, None, postdeploy_fails=True)
    assert _run(run, env).returncode == 9
    assert _cfg(db) == {"auto_dedupe": False}
    assert (run.parent / "auto-dedupe-restore").read_text().strip() == "absent"
    assert "auto_dedupe off (was absent" in (run / "result").read_text()


def test_when_the_stopped_write_fails_the_old_app_gets_it_before_anything_else(tmp_path):
    run, env, db = _setup(tmp_path, {"auto_dedupe": True}, postdeploy_fails=True)
    (tmp_path / "fake" / "run-fails").write_text("")
    assert _run(run, env).returncode == 9
    assert _cfg(db) == {"auto_dedupe": False}
    ev = _events(run)
    assert ev[-2:] == [f"{OLD} off aaa", f"{OLD} reads aaa"], ev
    assert "set late; the old app reads off" in (run / "result").read_text()


def test_the_next_release_puts_the_remembered_value_back_once_its_app_is_ready(tmp_path):
    run, env, db = _setup(tmp_path, {"auto_dedupe": True}, postdeploy_fails=True)
    assert _run(run, env).returncode == 9
    again = _next_release(tmp_path, env)
    r = _run(again, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _cfg(db) == {"auto_dedupe": True}
    assert _events(again)[-1] == f"{NEW} restore bbb", "after the new app is up"
    assert not (again.parent / "auto-dedupe-restore").exists()
    assert (again / "auto-dedupe-restored").read_text().strip() == "true"
    assert "auto_dedupe restored true" in (again / "result").read_text()


def test_a_remembered_absent_goes_back_to_absent(tmp_path):
    run, env, db = _setup(tmp_path, None, postdeploy_fails=True)
    assert _run(run, env).returncode == 9
    assert _run(_next_release(tmp_path, env), env).returncode == 0
    assert _cfg(db) == {}


def test_a_value_someone_set_after_the_rollback_is_kept(tmp_path):
    run, env, db = _setup(tmp_path, {"auto_dedupe": True}, postdeploy_fails=True)
    assert _run(run, env).returncode == 9
    with sqlite3.connect(db) as c:  # someone turned it on again by hand, knowingly
        c.execute("UPDATE settings SET value = ? WHERE key = ?", (json.dumps({"auto_dedupe": True, "x": 1}), KEY))
    again = _next_release(tmp_path, env)
    assert _run(again, env).returncode == 0
    assert _cfg(db) == {"auto_dedupe": True, "x": 1}
    assert "kept true: changed by someone since the rollback" in (again / "result").read_text()


def test_a_new_app_without_the_guard_leaves_it_off(tmp_path):
    run, env, db = _setup(tmp_path, {"auto_dedupe": True}, postdeploy_fails=True, new_has_guard=False)
    assert _run(run, env).returncode == 9
    again = _next_release(tmp_path, env)
    assert _run(again, env).returncode == 0
    assert _cfg(db) == {"auto_dedupe": False}
    assert (again.parent / "auto-dedupe-restore").read_text().strip() == "true", "still remembered"
    assert "has no kept-copies guard" in (again / "result").read_text()


def test_a_second_rollback_keeps_the_first_remembered_value(tmp_path):
    run, env, db = _setup(tmp_path, {"auto_dedupe": True}, postdeploy_fails=True, new_has_guard=False)
    assert _run(run, env).returncode == 9
    again = _next_release(tmp_path, env)
    (again / "postdeploy-check.py").write_text("import sys\nsys.exit(1 if '--revision' in sys.argv else 0)\n")
    assert _run(again, env).returncode == 9
    assert (again.parent / "auto-dedupe-restore").read_text().strip() == "true", "our own false never overwrites it"


def test_a_rollback_by_hand_after_a_release_does_the_same(tmp_path):
    run, env, db = _setup(tmp_path, {"auto_dedupe": True})
    assert _run(run, env).returncode == 0
    assert _cfg(db) == {"auto_dedupe": True}, "a clean release leaves it alone"
    r = _run(run, env, "rollback")
    assert r.returncode == 9, r.stdout + r.stderr
    assert (run / "phase").read_text().strip() == "rolled-back"
    assert _cfg(db) == {"auto_dedupe": False}
    assert _events(run)[-5:] == ["stop", f"run {OLD}", f"{OLD} off bbb", "up aaa", f"{OLD} reads aaa"], _events(run)
    assert "rolled back by hand" in (run / "result").read_text()
    assert "the old app reads off" in (run / "result").read_text()
    # And forward again restores it.
    assert _run(_next_release(tmp_path, env), env).returncode == 0
    assert _cfg(db) == {"auto_dedupe": True}


def test_a_rollback_by_hand_refuses_a_run_that_did_not_release_or_was_superseded(tmp_path):
    run, env, db = _setup(tmp_path, {"auto_dedupe": True}, postdeploy_fails=True)
    assert _run(run, env).returncode == 9
    r = _run(run, env, "rollback")
    assert r.returncode == 1 and "not released" in r.stderr
    (tmp_path / "b").mkdir()
    run2, env2, db2 = _setup(tmp_path / "b", {"auto_dedupe": True})
    assert _run(run2, env2).returncode == 0
    (tmp_path / "b" / "fake" / "live").write_text("sha256:" + "d" * 64 + "\n")  # a later release moved it on
    r = _run(run2, env2, "rollback")
    assert r.returncode == 1 and "not this run's image" in r.stderr
    assert _cfg(db2) == {"auto_dedupe": True}


def test_a_failed_tag_ends_rc_8_with_the_new_app_still_running(tmp_path):
    run, env, db = _setup(tmp_path, {"auto_dedupe": True}, postdeploy_fails=True)
    (tmp_path / "fake" / "tag-fails").write_text("")
    r = _run(run, env)
    assert r.returncode == 8, r.stdout + r.stderr
    assert _events(run) == ["up bbb"], "never stopped: the new app keeps the family watching"
    assert (tmp_path / "fake" / "live").read_text().strip() == NEW
    assert _cfg(db) == {"auto_dedupe": True}


def test_a_rollback_by_hand_refuses_an_old_image_that_is_gone_before_touching_anything(tmp_path):
    run, env, db = _setup(tmp_path, {"auto_dedupe": True})
    assert _run(run, env).returncode == 0
    (tmp_path / "fake" / "old-gone").write_text("")
    r = _run(run, env, "rollback")
    assert r.returncode == 1 and "not on this box" in r.stderr, r.stdout + r.stderr
    assert "stop" not in _events(run) and (tmp_path / "fake" / "live").read_text().strip() == NEW
    assert (run / "phase").read_text().strip() == "released"
    assert _cfg(db) == {"auto_dedupe": True}


def test_a_hung_stopped_write_times_out_and_the_old_app_still_comes_up_reading_off(tmp_path):
    run, env, db = _setup(tmp_path, {"auto_dedupe": True}, postdeploy_fails=True)
    (tmp_path / "fake" / "run-hangs").write_text("")
    r = _run(run, {**env, "DEDUPE_SECS": "2"})
    assert r.returncode == 9, r.stdout + r.stderr
    assert _events(run)[-3:] == ["up aaa", f"{OLD} off aaa", f"{OLD} reads aaa"], _events(run)
    assert _cfg(db) == {"auto_dedupe": False}
    assert "set late; the old app reads off" in (run / "result").read_text()
    assert "clearstream-dedupe-off" in (tmp_path / "fake" / "rm").read_text(), "the timed-out container is removed"


def test_recover_treats_a_death_mid_rollback_as_midway():
    text = RUNNER.read_text()
    assert 'MIDWAY=" tagging tagged up verified watching rolling-back "' in text
    body = text[text.index("rollback() {"):text.index("case $cmd in")]
    # A kill between the tag and the stop is still midway: the phase is written before either, recover re-runs both.
    assert body.index("phase rolling-back") < body.index('docker tag "$OLD"') < body.index("  dedupe_off")
    assert all(f"dedupe_py docker {k}" in text for k in ("run", "exec")) and 'timeout -k 5 "$DEDUPE_SECS" "$@"' in text
    assert "|rolling-back) echo" in REMOTE.read_text()


def test_remote_release_has_a_rollback_by_hand():
    text = REMOTE.read_text()
    block = text[text.index("--rollback) run="):text.index("--image)")]
    assert "release-on-host.sh rollback" in block and 'follow "$run" rollback' in block
    assert "== released ]]" in block, "only a run that released"
    follow = text[text.index("follow() {"):text.index("route_words() {")]
    assert '[[ -z "$again" ]] && return 0' in follow, "released is not final while rolling back"
