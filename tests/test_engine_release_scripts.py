"""The engine release runner (scripts/move/engine-on-host.sh, docs/OPENING-ENGINE.md "Releasing a new engine").

The first production run was refused safely: "0 compose lines name a clearstream-engine image". Production's line
carries a trailing ``# comment`` and the image-line pattern did not allow one. These tests run the runner against a
fake ``docker`` on PATH (a compose file in tmp, an old and a new engine image, a probe that answers with counts) and
check that the line is found with its comment, that a release and a rollback swap only the ref and keep the comment,
and that a count with no number rolls back instead of ending the runner midway (set -u in an arithmetic test).
"""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts" / "move" / "engine-on-host.sh"
SENDER = ROOT / "scripts" / "move" / "engine-release.sh"
OLD_TAG = "clearstream-engine:dfa9559e6662"
NEW_TAG = "clearstream-engine:193b70247774"
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64
INSPECT = "fake engine image inspect"

# State in $FAKE: live (the running image id), ups (one line per compose up), post.json (the new engine's count).
FAKE_DOCKER = r"""#!/bin/bash
F=$FAKE; cur() { cat "$F/live"; }
id_of() { case $1 in "$OLD_TAG"|before-*|clearstream-engine:before-*) echo "$OLD";; "$NEW_TAG") echo "$NEW";; *) return 1;; esac; }
named() { local f; for f in $(tr ':' ' ' <<< "$COMPOSE_FILES"); do
  sed -E 's/[[:space:]]+#.*$//' "$f" | grep -oE '^[[:space:]]*image:[[:space:]]*["'"'"']?clearstream-engine:[0-9a-f]{12}' |
    grep -oE 'clearstream-engine:[0-9a-f]{12}'; done | tail -n 1; }
case $1 in
image) [[ $2 == inspect ]] || exit 1
  if [[ $4 == '{{.Id}}' ]]; then id_of "$5"; else echo "$FAKE_INSPECT"; fi;;
inspect) case $3 in
  '{{.Image}}') cur;;
  *'{{.State.Status}}'*) echo "running healthy $(cur)";;
  *'{{.RestartCount}}'*'{{.Image}}'*|'{{.Image}} '*) echo "$(cur) healthy 0";;
  '{{.RestartCount}}') echo 0;;
  '{{.Name}} {{.State.StartedAt}}') echo "/gluetun 2026-01-01T00:00:00Z";;
  *'.State.Health'*) echo healthy;;
  *) exit 1;; esac;;
tag) exit 0;;
info) echo "$F";;
compose) for a in "$@"; do
    case $a in
      up) id_of "$(named)" > "$F/live"; echo up >> "$F/ups";;
      ps) echo sib1;;
      json) printf '{"services": {"opening-engine": {"image": "%s", "container_name": "clearstream-engine"}}}\n' "$(named)";;
    esac
  done; exit 0;;
exec) cat > /dev/null
  if [[ "$(cur)" == "$NEW" && -f "$F/post.1.json" ]]; then  # a sequence: count n answers post.n.json, the last one after
    n=$(( $(cat "$F/n" 2>/dev/null || echo 0) + 1 )); [[ -f "$F/post.$n.json" ]] || n=$((n - 1)); echo "$n" > "$F/n"
    cat "$F/post.$n.json"
  elif [[ "$(cur)" == "$NEW" && -f "$F/post.json" ]]; then cat "$F/post.json"; else cat "$F/pre.json"; fi;;
logs) echo "x opening_engine.engine: API on /run/engine/api.sock"; echo "x opening_engine.engine: torrents on /data"
  echo "x opening_engine.restart: restart: 0123abcd resume (complete)"
  [[ -f "$F/extra.log" ]] && cat "$F/extra.log"; exit 0;;
*) exit 1;;
esac
"""

COUNT = {"keys": 1, "torrents": 1, "rows": 1, "parked": 0, "vpn": "up", "checking": 0, "busy": 1,
         "done": {"0123abcd4567": 1000}}

# The service as production writes it: the image line carries a trailing comment (invented text here).
PROD_SHAPE = """services:
  opening-engine:
    # The download engine; a release edits only the tag below.
    image: {ref}{tail}
    container_name: clearstream-engine
    restart: unless-stopped
"""


def _setup(tmp_path: Path, tail: str, post: dict | None = None, ref: str = OLD_TAG) -> tuple[Path, dict, Path]:
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "live").write_text(OLD + "\n")
    (fake / "pre.json").write_text(json.dumps(COUNT) + "\n")
    if post is not None:
        (fake / "post.json").write_text(json.dumps(post) + "\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    compose = tmp_path / "compose.yml"
    compose.write_text(PROD_SHAPE.format(ref=ref, tail=tail))
    run = tmp_path / "state" / "20261226070000-193b70247774"
    run.mkdir(parents=True)
    fp = hashlib.sha256((INSPECT + "\n").encode()).hexdigest()
    (run / "params").write_text("\n".join([
        f"FP={fp}", f"TAG={NEW_TAG}", f"PROJECT_DIR={tmp_path}", f"COMPOSE_FILES={compose}",
        "ENGINE_READY_SECS=5", "ENGINE_SETTLE_SECS=2", "ENGINE_WATCH_MIN=1", "ENGINE_WATCH_EVERY=0", "MIN_FREE_GIB=0",
        f"PY={os.environ.get('PYTHON', 'python3')}"]) + "\n")
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE": str(fake), "OLD": OLD, "NEW": NEW,
           "OLD_TAG": OLD_TAG, "NEW_TAG": NEW_TAG, "FAKE_INSPECT": INSPECT, "COMPOSE_FILES": str(compose)}
    return run, env, compose


def _run(run: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(RUNNER), "run", str(run)], env=env, capture_output=True,  # noqa: S603, S607
                          text=True, timeout=120)


TAILS = {
    "no comment": "",
    "production's shape: a trailing comment": "  # gated 12-25, see docs/OPENING-ENGINE.md",
    "a comment that names another engine tag": "  # rollback: clearstream-engine:0123456789ab",
    "a tab before the comment": "\t# engine",
}


@pytest.mark.parametrize("tail", TAILS.values(), ids=TAILS.keys())
def test_a_release_finds_the_line_and_swaps_only_the_ref_keeping_its_comment(tmp_path, tail):
    run, env, compose = _setup(tmp_path, tail)
    before = compose.read_text().splitlines()
    inode = compose.stat().st_ino
    r = _run(run, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (run / "phase").read_text().strip() == "released"
    after = compose.read_text().splitlines()
    changed = [i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b]
    assert changed == [3], "only the image line"
    assert after[3] == f"    image: {NEW_TAG}{tail}", "the comment is kept as it was"
    assert compose.stat().st_ino == inode, "written in place"
    assert (tmp_path / "fake" / "ups").read_text().count("up") == 1


def test_a_quoted_ref_with_a_comment_is_found_too(tmp_path):
    run, env, compose = _setup(tmp_path, '"  # quoted', ref=f'"{OLD_TAG}')
    r = _run(run, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert compose.read_text().splitlines()[3] == f'    image: "{NEW_TAG}"  # quoted'


def test_a_commented_out_image_line_is_not_a_second_line(tmp_path):
    run, env, compose = _setup(tmp_path, "  # current")
    compose.write_text(compose.read_text().replace("    # The download", f"    # image: {OLD_TAG}\n    # The download"))
    r = _run(run, env)
    assert r.returncode == 0, r.stdout + r.stderr


def test_two_image_lines_are_still_refused_before_anything_changes(tmp_path):
    run, env, compose = _setup(tmp_path, "  # one")
    compose.write_text(compose.read_text() + f"  other-engine:\n    image: {OLD_TAG}  # two\n")
    text = compose.read_text()
    r = _run(run, env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "refused: 2 compose lines name a clearstream-engine image" in (run / "result").read_text()
    assert compose.read_text() == text
    assert not (tmp_path / "fake" / "ups").exists(), "nothing recreated"


def test_a_count_without_a_number_rolls_back_and_puts_the_line_back_with_its_comment(tmp_path):
    """Desk nit (a): before, a "None" in (( )) under set -u ended the runner at phase ready, the box left on the new
    engine with nobody rolling back. Now any count that is not a number rolls back."""
    tail = "  # gated 12-25"
    run, env, compose = _setup(tmp_path, tail, post={**COUNT, "parked": None})
    text = compose.read_text()
    r = _run(run, env)
    assert r.returncode == 9, r.stdout + r.stderr
    assert (run / "phase").read_text().strip() == "rolled-back"
    assert "no parked count to compare" in (run / "result").read_text()
    assert compose.read_text() == text, "the old line, comment and all"
    assert (tmp_path / "fake" / "live").read_text().strip() == OLD
    assert (tmp_path / "fake" / "ups").read_text().count("up") == 2, "release + rollback"


BIG = "89abcdef0123"
TWO = {**COUNT, "torrents": 2, "rows": 2, "done": {"0123abcd4567": 1000, BIG: 6_076_300_000}}


def _recheck(tmp_path: Path, checking_answers: int, recheck_secs: int) -> tuple[subprocess.CompletedProcess, Path]:
    """The 12-26 07:28 release's shape: one ~6 GB torrent re-verifies after the restart. The first answers of the new
    engine show it checking with only part of its bytes counted, then whole again with nothing downloaded."""
    run, env, _ = _setup(tmp_path, "")
    fake = tmp_path / "fake"
    (fake / "pre.json").write_text(json.dumps(TWO) + "\n")
    halfway = {**TWO, "checking": 1, "chk": [BIG], "busy": 2, "done": {**TWO["done"], BIG: 900_000_000}}
    for n in range(1, checking_answers + 1):
        (fake / f"post.{n}.json").write_text(json.dumps(halfway) + "\n")
    (fake / f"post.{checking_answers + 1}.json").write_text(json.dumps({**TWO, "chk": []}) + "\n")
    params = run / "params"
    params.write_text(params.read_text().replace("ENGINE_SETTLE_SECS=2", "ENGINE_SETTLE_SECS=0")
                      + f"ENGINE_RECHECK_SECS={recheck_secs}\n")
    return _run(run, env), run


def test_a_recheck_is_not_reported_as_lost_bytes_and_the_final_count_waits_for_it(tmp_path):
    """Lead 12-26: after both production restarts one ~6 GB torrent was "checking" for 60-90 s, and the runner reported
    "verified bytes lost: 6076.3 MB" although everything was back by watch 1. Its bytes count once its check is done."""
    r, run = _recheck(tmp_path, checking_answers=3, recheck_secs=60)  # ready, settle, watch 1: checking; then whole
    assert r.returncode == 0, r.stdout + r.stderr
    assert (run / "phase").read_text().strip() == "released"
    assert "verified bytes lost by the restart: 0.0 MB" in r.stdout
    assert "still re-verifying: 1 (6076.3 MB before the stop, not counted yet)" in r.stdout
    assert "verified bytes lost by the restart, rechecks done: 0.0 MB; torrents gone: 0" in r.stdout
    assert "6076.3 MB; torrents" not in r.stdout, "the re-verifying bytes are not reported as lost"


def test_a_recheck_that_outlasts_the_wait_is_named_not_counted(tmp_path):
    r, _ = _recheck(tmp_path, checking_answers=99, recheck_secs=0)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rechecks done: 0.0 MB" in r.stdout
    assert "NOTE: 1 torrent(s) still re-verifying after 0s more; their bytes are not counted" in r.stdout


def test_no_recheck_means_no_second_count(tmp_path):
    run, env, _ = _setup(tmp_path, "")
    r = _run(run, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "verified bytes lost by the restart: 0.0 MB; torrents gone: 0; downloaded meanwhile: 0.0 MB\n" in r.stdout
    assert "rechecks done" not in r.stdout


def test_a_rejected_resume_is_noted_with_its_key_and_libtorrent_error_only(tmp_path):
    """libtorrent rehashes from zero when it rejects a resume file (probed on 2.0.11: a wanted file missing or shorter
    than the resume says, "mismatching file size"). The runner names the key prefix and the error, never a title."""
    run, env, _ = _setup(tmp_path, "")
    (tmp_path / "fake" / "extra.log").write_text(
        'x opening_engine.engine: libtorrent 89abcdef: fastresume_rejected_alert error="mismatching file size"\n')
    r = _run(run, env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert 'NOTE: libtorrent rejected resume data, rehashing from zero: 89abcdef error="mismatching file size"' in r.stdout


def test_the_rollback_fallback_leaves_no_file_beside_the_compose_file():
    """Desk nit (b): the fallback writes the backup over the file; no $f.restore left in the compose folder."""
    text = RUNNER.read_text()
    rollback = text[text.index("rollback() {"):text.index("\ncase $cmd in")]
    assert ".restore" not in rollback
    assert 'cat "$RUN/compose.bak" > "$f"' in rollback


def test_a_runner_that_may_not_have_started_is_not_told_it_goes_on():
    """Desk nit (c): after a failed setsid the phone text must not claim the run finishes on the box by itself."""
    text = SENDER.read_text()
    start = text[text.index('rs "setsid -f bash $(q "$RUN")/engine-on-host.sh run'):]
    branch = start[:start.index("\necho ")]
    assert "NOSTART=1 outcome 4" in branch
    outcome = text[text.index("outcome() {"):text.index("\ncase ${1:-} in")]
    assert re.search(r'NOSTART:-}" == 1 ]]; then\s+phone "[^"]+" "Could not confirm the runner', outcome)


def test_the_follow_deadline_covers_the_probe_timeouts():
    """Desk nit (d): every count that can hang 30 s past a bounded wait is inside FOLLOW_DEADLINE."""
    text = SENDER.read_text()
    m = re.search(r"^FOLLOW_DEADLINE=\$\{FOLLOW_DEADLINE:-(.*?)\}\n", text, re.M | re.S)
    assert m, "FOLLOW_DEADLINE line"
    env = {k: v for k, v in os.environ.items() if not k.startswith("ENGINE_")}
    got = subprocess.run(["bash", "-c", f"echo {m.group(1)}"], env=env, capture_output=True, text=True,  # noqa: S603, S607
                         timeout=10, check=True).stdout.strip()
    waits = 2 * 120 + 90 + 3 * 60 + 600 + 600  # ... the recheck wait, the recreates
    probes = (2 + 2 + 1 + 3 + 1) * 30  # two before the stop, both ready waits, the settle, three watch minutes, recheck
    assert int(got) >= waits + probes


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
