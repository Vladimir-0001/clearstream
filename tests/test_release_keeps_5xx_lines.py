"""The remote release runner keeps the lines that made it roll back (bugfinder #169, docs/SERVER-MOVE.md Q9).

Before: the first remote release rolled back on one 5xx after 9 good minutes, and the line died with the container:
the watch only counted 5xx, and the rollback's recreate took the new app's log with it.

These tests run scripts/move/release-on-host.sh against a fake ``docker`` on PATH that serves a fake container log:
the old app's log until the first ``compose up``, then the new app's.
"""

import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts" / "move" / "release-on-host.sh"
REMOTE = ROOT / "scripts" / "move" / "remote-release.sh"
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
SHA = "c" * 40
INSPECT = "fake image inspect"

FAKE_DOCKER = r"""#!/bin/bash
# Fake docker for the release runner: state in $FAKE (live, tagged, ups, log.old, log.new).
F=$FAKE; cur() { cat "$F/live"; }
case $1 in
images) echo "$NEW_IMAGE";;
image) shift; [[ $1 == inspect ]] || exit 1; shift
  if [[ $2 == '{{.Id}}' ]]; then cat "$F/tagged"; else echo "$FAKE_INSPECT"; fi;;
inspect) case $3 in
  '{{.Image}}') cur;;
  '{{.State.Status}} {{.State.Health.Status}}') echo "running healthy";;
  '{{.State.StartedAt}}') echo "2026-01-01T00:00:00Z";;
  '{{.State.Health.Status}}') echo healthy;;
  '{{.Image}} {{.State.Health.Status}}') echo "$(cur) healthy";;
  *) exit 1;; esac;;
tag) [[ $3 == "$LIVE" ]] && echo "$2" > "$F/tagged"; exit 0;;
info) echo "$F";;
compose) for a in "$@"; do [[ $a == up ]] && { cp "$F/tagged" "$F/live"; echo up >> "$F/ups"; }; done; exit 0;;
exec) if [[ $2 == -i ]]; then cat > /dev/null; echo "ok 1234"; else echo 200; fi;;
logs) if [[ -s "$F/ups" ]]; then cat "$F/log.new"; else cat "$F/log.old"; fi;;
*) exit 1;;
esac
"""


def _line(**kw) -> str:
    return json.dumps({"ts": "2026-12-25T23:39:00+00:00", "level": "INFO", "logger": "clearstream.access", **kw})


def _req(path: str, status: int, refusal: str | None = None, retry_after: object = 5) -> str:
    extra = {"refusal": refusal, "retry_after": retry_after} if refusal else {}
    return _line(msg="request", method="GET", path=path, status=status, duration_ms=3, client="192.168.1.19", **extra)


def _pending(session: str, n: int = 1, retry_after: object = "1", first: int = 0) -> list[str]:
    """The app's own "not ready yet, ask again in a second" (the one live 5xx pattern of Dec 22-25)."""
    return [_req(f"/api/media/hls/{session}/init{i}.mp4", 503, "TranscodePending", retry_after) for i in range(first, first + n)]


def _ok(session: str) -> str:
    return _req(f"/api/media/hls/{session}/seg3.m4s", 200)


def _err(level: str, logger: str, msg: str) -> str:
    return _line(level=level, logger=logger, msg=msg)


OLD_LOG = [
    _req("/api/media/81269/credits", 200),
    _req("/api/media/81269/stream", 503, refusal="busy"),
    _req("/api/media/81270/stream", 503, refusal="busy"),
    _req("/api/users/someperson/avatar", 500),
    _err("ERROR", "clearstream.vod", "Ambiguous native VOD copy index"),
    _err("WARNING", "clearstream.warmup", "slow probe"),
]


def _setup(tmp_path: Path, new_log: list[str], runs_before: int = 0) -> tuple[Path, dict]:
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "live").write_text(OLD + "\n")
    (fake / "tagged").write_text(OLD + "\n")
    (fake / "log.old").write_text("\n".join(OLD_LOG) + "\n")
    (fake / "log.new").write_text("\n".join(new_log) + "\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    state = tmp_path / "state"
    for i in range(runs_before):
        old_run = state / f"2026122{i}000000-old"
        old_run.mkdir(parents=True)
        for name in ("5xx.lines", "new-errors.lines", "container-before-60m.log", "container-since-t0.log", "log",
                     "result"):
            (old_run / name).write_text("x\n")
        (old_run / "phase").write_text("released\n")
    run = state / "20261226000000-ccccccc"
    run.mkdir(parents=True)
    (run / "postdeploy-check.py").write_text("import sys\nsys.exit(0)\n")
    fp = hashlib.sha256((INSPECT + "\n").encode()).hexdigest()
    words = "api media stream credits users avatar playback hls"
    (run / "params").write_text("\n".join([
        f"FP={fp}", f"SHA={SHA}", "LIVE_TAG=clearstream-nas:live", "SERVICE=app", "CONTAINER=clearstream",
        f"PROJECT_DIR={tmp_path}", f"COMPOSE_FILES={tmp_path}/compose.yml", "WATCH_MIN=2", "WATCH_EVERY=0",
        "READY_SECS=5", "MIN_UPTIME=0", "MIN_FREE_GIB=0", f"ROUTE_WORDS='{words}'"]) + "\n")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE": str(fake), "NEW_IMAGE": NEW,
           "FAKE_INSPECT": INSPECT, "LIVE": "clearstream-nas:live"}
    return run, env


def _run(run: Path, env: dict, *mode: str) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(RUNNER), *(mode or ("run",)), str(run)], env=env, capture_output=True,  # noqa: S603, S607
                          text=True, timeout=120)


def _private(path: Path) -> bool:
    return path.is_file() and stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_5xx_rollback_keeps_the_line_and_both_container_logs(tmp_path):
    new = [_req("/api/media/81300/credits", 200),
           _req("/api/media/81301/stream", 500),
           _err("ERROR", "clearstream.player", "Playback crashed: /media/x/Some Title (2020)/film.mkv")]
    run, env = _setup(tmp_path, new)
    r = _run(run, env)
    log = r.stdout
    assert r.returncode == 9, log + r.stderr
    assert (run / "phase").read_text().strip() == "rolled-back"
    assert "new 5xx since the release: 1" in (run / "result").read_text()
    # The line itself, kept as found and again from the log saved before the rollback's recreate.
    kept = (run / "5xx.lines").read_text().splitlines()
    assert [json.loads(x)["path"] for x in kept] == ["/api/media/81301/stream"]
    errors = [json.loads(x)["msg"] for x in (run / "new-errors.lines").read_text().splitlines()]
    assert errors == ["Playback crashed: /media/x/Some Title (2020)/film.mkv"], "new ERROR kept; the old ones are not"
    for name in ("5xx.lines", "new-errors.lines", "container-before-60m.log", "container-since-t0.log"):
        assert _private(run / name), name
    assert "/api/users/someperson/avatar" in (run / "container-before-60m.log").read_text(), "the old app's hour"
    assert "/api/media/81301/stream" in (run / "container-since-t0.log").read_text(), "the new app's log since T0"
    # The hour before, split by path pattern and refusal, printed next to the watch counts (information only).
    assert ("pre 60m 5xx: 3 (503 GET /api/media/{n}/stream refusal=busy x2; 500 GET /api/users/{…}/avatar x1)"
            in log), log
    assert "watch 1/2: 5xx=1 new_error_messages=1 pending_503=0 | pre 60m 5xx: 3" in log, log
    assert (tmp_path / "fake" / "ups").read_text().count("up") == 2, "release + rollback"
    # What remote-release.sh prints: patterns and the fixed part of the message only.
    shown = _run(run, env, "lines").stdout
    assert "500 GET /api/media/{n}/stream" in shown, shown
    assert "ERROR clearstream.player: Playback crashed" in shown, shown
    for private in ("81301", "Some Title", "film.mkv", "someperson"):
        assert private not in shown, private


def test_a_clean_release_keeps_new_warnings_and_old_5xx_do_not_roll_it_back(tmp_path):
    new = [_req("/api/media/81300/credits", 200),
           _err("WARNING", "clearstream.warmup", "slow probe"),  # seen in the 24 h before: not new
           _err("WARNING", "clearstream.catalog", "late source")]
    run, env = _setup(tmp_path, new)
    r = _run(run, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (run / "phase").read_text().strip() == "released"
    assert (run / "5xx.lines").read_text() == ""
    assert [json.loads(x)["msg"] for x in (run / "new-errors.lines").read_text().splitlines()] == ["late source"]
    assert "pre 60m 5xx: 3" in r.stdout
    assert not (run / "container-since-t0.log").exists(), "no rollback, no second recreate"
    assert _private(run / "container-before-60m.log")


def test_only_the_newest_five_runs_keep_their_logs_and_only_the_runners_files_go(tmp_path):
    run, env = _setup(tmp_path, [_req("/api/media/81300/credits", 200)], runs_before=6)
    assert _run(run, env).returncode == 0
    olds = sorted(d for d in run.parent.iterdir() if d.is_dir() and d != run)
    for d in olds[:2]:  # the two oldest of seven runs
        assert sorted(p.name for p in d.iterdir()) == ["log", "phase", "result"], d.name
    for d in olds[2:]:
        assert (d / "container-since-t0.log").exists() and (d / "5xx.lines").exists(), d.name


def test_remote_release_prints_the_kept_lines_in_its_result():
    text = REMOTE.read_text()
    outcome = text[text.index("outcome() {"):text.index("\ncase ${1:-} in")]
    assert "release-on-host.sh lines" in outcome
    assert "ROUTE_WORDS=" in text and "route_words()" in text


# The pending-503 rule (lead, 2026-12-26): a 503 with refusal TranscodePending AND a retry_after rolls back only past 10
# in the watch, or at 5 in a row for one session with no 200 after them. Every other 5xx rolls back on the first.


def _result(run: Path) -> str:
    return (run / "result").read_text()


def test_pending_503s_that_clear_do_not_roll_back_and_are_counted(tmp_path):
    new = [*_pending("s1", 4), _ok("s1"), *_pending("s1", 4, first=4), _ok("s1"), *_pending("s2", 2)]  # 10, runs of 4, 4, 2
    run, env = _setup(tmp_path, new)
    r = _run(run, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "watch 1/2: 5xx=10 new_error_messages=0 pending_503=10" in r.stdout, r.stdout
    assert "503 GET /api/media/hls/{…}/{…} refusal=TranscodePending x10" in r.stdout, r.stdout
    assert len((run / "5xx.lines").read_text().splitlines()) == 10, "still kept, line by line"


def test_more_than_ten_pending_503s_roll_back(tmp_path):
    new = [line for s in ("s1", "s2", "s3") for line in (*_pending(s, 4), _ok(s))]  # 12, every run cleared
    run, env = _setup(tmp_path, new)
    r = _run(run, env)
    assert r.returncode == 9, r.stdout + r.stderr
    assert "pending 503s (TranscodePending): 12 in the watch, more than 10" in _result(run)


def test_five_in_a_row_for_one_session_with_no_200_after_roll_back(tmp_path):
    new = [*_pending("s1", 3), _ok("s2"), *_pending("s1", 2)]  # another session's 200 does not clear s1
    run, env = _setup(tmp_path, new)
    r = _run(run, env)
    assert r.returncode == 9, r.stdout + r.stderr
    assert "one session got 5 pending 503s (TranscodePending) in a row with no 200 after them" in _result(run)


def test_a_500_hidden_among_pending_503s_rolls_back(tmp_path):
    new = [*_pending("s1", 2), _req("/api/media/hls/s1/seg2.m4s", 500), *_pending("s1", 2), _ok("s1")]
    run, env = _setup(tmp_path, new)
    r = _run(run, env)
    assert r.returncode == 9, r.stdout + r.stderr
    assert "new 5xx since the release: 5 (not a pending 503: 500 GET /api/media/hls/{…}/{…})" in _result(run)


@pytest.mark.parametrize("line", [
    _req("/api/media/hls/s1/init0.mp4", 503, "TranscodePending", "-"),  # no Retry-After
    _req("/api/media/hls/s1/init0.mp4", 503, "-", "1"),  # no refusal recorded
    _req("/api/media/hls/s1/init0.mp4", 503, "StartLimited", "1"),  # another refusal
    _req("/api/media/hls/s1/init0.mp4", 503),  # neither field
], ids=["no-retry-after", "no-refusal", "other-refusal", "neither"])
def test_a_503_without_both_fields_rolls_back_on_the_first(tmp_path, line):
    run, env = _setup(tmp_path, [line, _ok("s1")])
    r = _run(run, env)
    assert r.returncode == 9, r.stdout + r.stderr
    assert "new 5xx since the release: 1 (not a pending 503: 503 GET" in _result(run)
