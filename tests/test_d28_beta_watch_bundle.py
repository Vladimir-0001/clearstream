"""Nightly's real watch and helper run from one candidate export, without any live service access."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

NAS = Path(__file__).resolve().parents[1]
SHA = "3b21569" + "0" * 33
IMAGE_ID = "sha256:" + "a" * 64


def _exe(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


GIT = r'''import json, os, sys, tarfile
from pathlib import Path
a = sys.argv[1:]
if a[0].startswith("--git-dir="):
    a.pop(0)
if a[0] == "rev-parse":
    if os.environ.get("SOURCE_FAIL"):
        sys.exit(2)
    print(os.environ["FAKE_SHA"])
elif a[0] == "log":
    print("2026-11-29T00:00:00Z synthetic candidate")
elif a[0] == "archive":
    assert a[1] == os.environ["FAKE_SHA"], a
    with open(os.environ["CALLS"], "a") as f:
        f.write(json.dumps(a) + "\n")
    root = Path(os.environ["FAKE_TREE"])
    paths = a[2:]
    if not paths or any(not (root / p).is_file() for p in paths):
        sys.exit(128)
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        for p in paths:
            tar.add(root / p, arcname=p)
else:
    sys.exit(2)
'''

DOCKER = r'''import datetime, json, os, sys
from pathlib import Path
a = sys.argv[1:]
now = datetime.datetime.now(datetime.timezone.utc)
def stamp(t):
    return t.isoformat().replace("+00:00", "Z")
with open(os.environ["CALLS"], "a") as f:
    f.write(json.dumps(["docker", *a]) + "\n")
if a[:2] == ["image", "inspect"]:
    if "org.opencontainers.image.revision" in " ".join(a):
        if os.environ.get("MISSING_PRIOR_META"):
            sys.exit(1)
        print(os.environ.get("PRIOR_REVISION", "1" * 40))
    else:
        print(os.environ["FAKE_IMAGE_ID"])
elif a[0] == "inspect":
    if os.environ.get("OBSERVED_UNKNOWN"):
        sys.exit(1)
    fmt = a[a.index("-f") + 1]
    if ".Config.Image" in fmt:
        p = Path(os.environ["OBSERVED_IMAGE_FILE"])
        ref = p.read_text().strip() if p.exists() else os.environ["PRIOR_REF"]
        image = os.environ["FAKE_IMAGE_ID"] if p.exists() else "sha256:" + "b" * 64
        print(image, ref) if fmt.startswith("{{.Image}}") else print(ref, image)
    elif ".State.Running" in fmt:
        print("true", stamp(now - datetime.timedelta(seconds=10)), "0001-01-01T00:00:00Z")
    elif ".State.StartedAt" in fmt:
        print(stamp(now - datetime.timedelta(seconds=10)))
    else:
        print("healthy restarts=0" if "RestartCount" in fmt else "healthy")
elif a[0] == "logs":
    if os.environ.get("LOGS_FAIL"):
        sys.exit(125)
    print(stamp(now), json.dumps({"logger": "clearstream.access", "path": "/", "status": 200}))
else:
    sys.exit(2)
'''


@pytest.fixture
def nightly(tmp_path):
    here = tmp_path / "runner"
    here.mkdir()
    for name in ("nightly.sh", "ledger.py"):
        shutil.copyfile(NAS / "scripts/beta" / name, here / name)
    _exe(here / "beta.sh", '#!/bin/bash\necho "beta $*" >> "$CALLS"\n'
         '[[ $1 == deploy ]] && echo "$2" > "$OBSERVED_IMAGE_FILE"\nexit "${DEPLOY_RC:-0}"\n')
    _exe(here / "prune.py", "# test-only prune: never invoke real Docker\n")
    tree = tmp_path / "candidate"
    scripts = tree / "clearstream-nas/scripts"
    scripts.mkdir(parents=True)
    for name in ("deploy-watch.sh", "family_requests.py"):
        shutil.copyfile(NAS / "scripts" / name, scripts / name)
    bin_ = tmp_path / "bin"
    _exe(bin_ / "git", f"#!{sys.executable}\n" + GIT)
    _exe(bin_ / "docker", f"#!{sys.executable}\n" + DOCKER)
    # Preserve the production watch's 570-second argument, but do not actually wait in this fake-only unit test.
    _exe(bin_ / "sleep", '#!/bin/bash\necho "sleep $*" >> "$CALLS"\n')
    conf = tmp_path / ".config/clearstream-beta"
    conf.mkdir(parents=True)
    (conf / ".env").write_text("BETA_IMAGE=clearstream-nas:beta-1111111\n")
    state = tmp_path / "state"
    (state / "builds").mkdir(parents=True)
    entry = state / "builds" / f"{SHA[:7]}.json"
    entry.write_text(json.dumps({"sha": SHA, "ci": "pass", "gate": "pass", "image_id": IMAGE_ID}))
    history = state / "builds/5668694.json"
    history.write_text('{"ci":"fail","gate":"fail"}\n')
    calls = tmp_path / "calls"

    def run(*, watcher=None, missing=None, no_watch=False, previous_ref="clearstream-nas:beta-1111111", **extra):
        (conf / ".env").write_text(f"BETA_IMAGE={previous_ref}\n")
        if watcher is not None:
            (scripts / "deploy-watch.sh").write_text(watcher)
        if missing:
            (scripts / missing).unlink()
        env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "HOME": str(tmp_path),
               "BETA_STATE": str(state), "BETA_WORK": str(tmp_path / "work"),
               "BETA_GIT_DIR": str(tmp_path / "no.git"), "FAKE_SHA": SHA, "FAKE_TREE": str(tree),
               "FAKE_IMAGE_ID": IMAGE_ID, "CALLS": str(calls), "PRIOR_REF": previous_ref,
               "OBSERVED_IMAGE_FILE": str(tmp_path / "observed"), **extra}
        args = ["bash", str(here / "nightly.sh"), "--sha", SHA, "--no-phone"]
        if no_watch:
            args.append("--no-watch")
        result = subprocess.run(args, env=env, capture_output=True, text=True, check=False, timeout=30)  # noqa: S603
        assert history.read_text() == '{"ci":"fail","gate":"fail"}\n'
        return result, json.loads(entry.read_text()), calls.read_text()

    return run


def test_real_watch_exports_its_helper_from_the_exact_candidate_and_reports_counts(nightly):
    result, ledger, calls = nightly()
    assert result.returncode == 0, result.stdout + result.stderr
    archive = next(json.loads(line) for line in calls.splitlines() if line.startswith('["archive"'))
    assert archive == ["archive", SHA, "clearstream-nas/scripts/deploy-watch.sh",
                       "clearstream-nas/scripts/family_requests.py"]
    assert "sleep 570" in calls and "beta deploy clearstream-nas:beta-3b21569" in calls
    assert "tracebacks 0" in result.stdout and "5xx 0 (0 on /) 429 0" in result.stdout
    assert ledger["ci"] == "pass" and ledger["gate"] == "pass" and ledger["image_id"] == IMAGE_ID
    assert ledger["deployed_at"] > 0 and ledger["watch"] == "pass"
    assert "beta-ci" not in calls  # the canonical immutable-image cache reused the existing passed gates


@pytest.mark.parametrize("missing", ["deploy-watch.sh", "family_requests.py"])
def test_missing_watch_or_helper_keeps_deployment_evidence_but_fails_the_nightly(nightly, missing):
    result, ledger, _ = nightly(missing=missing)
    assert result.returncode != 0 and ledger["watch"] == "error"
    assert "postdeploy watch unconfirmed" in result.stdout
    assert ledger["deployed_at"] > 0 and ledger["gate"] == "pass"
    assert "(gate passed)" not in result.stdout


@pytest.mark.parametrize("watcher", [
    '#!/bin/bash\necho "tracebacks 0"\necho "5xx 0 (0 on /) 429 0"\nexit 3\n',
    '#!/bin/bash\necho "tracebacks 0"\nexit 0\n',
])
def test_failed_watch_or_incomplete_summary_cannot_become_a_clean_result(nightly, watcher):
    result, ledger, _ = nightly(watcher=watcher)
    assert result.returncode != 0 and ledger["watch"] == "error"
    assert ledger["gate"] == "pass" and ledger["deployed_at"] > 0
    assert Path(ledger["watch_log"]).is_file() and ledger["watch_summary"]
    assert "(gate passed)" not in result.stdout


def test_real_watch_unknown_log_window_propagates_instead_of_reporting_clean_counts(nightly):
    result, ledger, _ = nightly(LOGS_FAIL="1")
    assert result.returncode != 0 and ledger["watch"] == "error"
    assert "UNKNOWN" in result.stdout and "exit 3" in ledger["watch_summary"]


def test_explicit_manual_no_watch_option_retains_its_existing_skip_semantics(nightly):
    result, ledger, _ = nightly(no_watch=True, missing="family_requests.py")
    assert result.returncode == 0 and "watch skipped" in result.stdout
    assert "watch" not in ledger and ledger["gate"] == "pass"


def test_canonical_prior_image_metadata_records_its_real_commit_replacement(nightly):
    result, ledger, _ = nightly()
    assert result.returncode == 0 and ledger["previous_bookkeeping"] == "recorded"
    assert ledger["previous_sha"] == "1" * 40
    previous = Path(ledger["watch_log"]).parents[1] / "builds/1111111.json"
    assert json.loads(previous.read_text())["replaced_at"] > 0


@pytest.mark.parametrize("extra", [
    {"previous_ref": "clearstream-nas:beta-a717a0e-rc2"},
    {"PRIOR_REVISION": "legacy+rc2"},
    {"PRIOR_REVISION": "2" * 40},
    {"MISSING_PRIOR_META": "1"},
])
def test_legacy_or_unresolved_prior_image_is_explicitly_skipped_without_fabricating_history(nightly, extra):
    result, ledger, _ = nightly(**extra)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "prior-image bookkeeping skipped" in result.stdout
    assert ledger["previous_bookkeeping"] == "skipped" and not ledger["previous_sha"]
    assert ledger["ci"] == "pass" and ledger["gate"] == "pass" and ledger["deployed_at"] > 0
    builds = Path(ledger["watch_log"]).parents[1] / "builds"
    assert sorted(p.name for p in builds.iterdir()) == ["3b21569.json", "5668694.json"]


def test_failure_after_a_partial_switch_reports_the_observed_new_image(nightly):
    result, ledger, _ = nightly(DEPLOY_RC="7")
    assert result.returncode == 7 and "during beta switch" in result.stdout
    assert "beta observed on clearstream-nas:beta-3b21569" in result.stdout
    assert "beta stays on" not in result.stdout and "deployed_at" not in ledger


def test_failure_before_a_switch_reports_the_observed_prior_image(nightly):
    result, ledger, _ = nightly(SOURCE_FAIL="1")
    assert result.returncode != 0 and "before beta switch" in result.stdout
    assert "beta observed on clearstream-nas:beta-1111111" in result.stdout and "deployed_at" not in ledger


def test_failed_watch_with_unreadable_current_image_reports_unknown(nightly):
    result, ledger, _ = nightly(watcher="#!/bin/bash\nexit 3\n", OBSERVED_UNKNOWN="1")
    assert result.returncode != 0 and ledger["watch"] == "error"
    assert "beta current image UNKNOWN" in result.stdout and "beta stays on" not in result.stdout
