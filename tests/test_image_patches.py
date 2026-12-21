"""Image patch cadence (docs/SECURITY.md "Image patch cadence", security team 2026-12-15).

The Dockerfile's apt layer re-runs whenever Debian publishes a new bookworm-security index and upgrades the base;
scripts/image-patches.sh reports what an image is missing; the nightly tells it; a weekly workflow rebuilds the layer.
Nothing here runs docker: image-patches.sh meets a fake ``docker`` on PATH.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

try:
    from tests import kit_tools
except ImportError:  # public export: private test tooling, see private_only.txt
    kit_tools = None

NAS = Path(__file__).resolve().parent.parent
SCRIPT = NAS / "scripts" / "image-patches.sh"


def _dockerfile() -> str:
    return (NAS / "Dockerfile").read_text()


def test_apt_layer_follows_debian_security_and_upgrades():
    text = _dockerfile()
    add = text.index("ADD https://deb.debian.org/debian-security/dists/bookworm-security/InRelease ")
    run = text.index("RUN apt-get update", add)
    layer = text[run : text.index("\nRUN ", run + 1)]
    # The ADD sits right before the apt RUN (its checksum is the cache key), and the RUN upgrades before ffmpeg.
    assert "\nRUN " not in text[add:run]
    assert layer.index("apt-get upgrade -y") < layer.index("apt-get install -y --no-install-recommends ffmpeg")
    assert "rm -rf /var/lib/apt/lists/*" in layer


def test_weekly_workflow_uses_the_dockerfile_base_and_never_runs_on_push():
    wf = kit_tools.workspace_file(".github/workflows/image-patches.yml").read_text()
    base = re.search(r"^ARG PYTHON_IMAGE=(\S+)$", _dockerfile(), re.M).group(1)
    assert re.search(r"^\s+image: (\S+)$", wf, re.M).group(1) == base
    on = wf[wf.index("\non:") : wf.index("\njobs:")]
    assert "cron:" in on and "workflow_dispatch" in on
    assert "push" not in on and "pull_request" not in on
    # The same commands as the Dockerfile's layer.
    assert "apt-get upgrade -y --no-install-recommends" in wf and "--no-install-recommends -qq ffmpeg" in wf


def _fake_docker(tmp_path: Path, output: str, rc: int = 0) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "out.txt").write_text(output)
    fake = bin_dir / "docker"
    fake.write_text(f'#!/bin/sh\necho "$@" > "{tmp_path}/args.txt"\ncat "{tmp_path}/out.txt"\nexit {rc}\n')
    fake.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}


def _run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["bash", str(SCRIPT), "clearstream-nas:release-x"],  # noqa: S607
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )


def test_reports_nothing_pending(tmp_path):
    env = _fake_docker(tmp_path, "ffmpeg 7:5.1.9-0+deb12u1 7:5.1.9-0+deb12u1\n")
    r = _run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == (
        "image-patches: clearstream-nas:release-x ffmpeg 7:5.1.9-0+deb12u1 (latest), 0 security updates pending"
    )
    args = (tmp_path / "args.txt").read_text()
    # A throwaway container: removed after, never pulled, no mounts or env files.
    assert args.startswith("run --rm --pull never --user 0 ")
    assert " -v " not in args and "--env-file" not in args and "--volume" not in args


def test_reports_pending_updates_and_a_newer_ffmpeg(tmp_path):
    names = [f"lib{i}" for i in range(10)]
    out = "ffmpeg 7:5.1.8 7:5.1.9-0+deb12u1\n" + "".join(f"pending {n}\n" for n in names)
    r = _run(_fake_docker(tmp_path, out))
    assert r.returncode == 1
    line = r.stdout.strip()
    assert "ffmpeg 7:5.1.8 (Debian has 7:5.1.9-0+deb12u1), 10 security updates pending (lib0 " in line
    assert line.endswith("lib7 ...)")


@pytest.mark.parametrize(
    ("output", "rc"),
    [("error apt-get update failed\n", 0), ("", 0), ("Unable to find image\n", 125)],
)
def test_a_check_that_cannot_run_says_so(tmp_path, output, rc):
    r = _run(_fake_docker(tmp_path, output, rc))
    assert r.returncode == 2
    assert "check failed" in r.stdout


def test_nightly_tells_pending_updates_and_never_fails_on_them():
    text = (NAS / "scripts" / "beta" / "nightly.sh").read_text()
    assert 'if [[ -f "$HERE/../image-patches.sh" ]]; then' in text
    assert 'patches=$(bash "$HERE/../image-patches.sh" "$image" | tail -1) || true' in text
    assert text.count("${result}${patches}") == 2
