"""Day 30: promises.sh --reuse cites a kept gate with exactly the same inputs instead of running it again
(docs/SANDBOX.md "Day 30: reusing a kept gate")."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "sandbox"))
try:
    import gateledger
except ImportError:  # public export: private test tooling, see private_only.txt
    gateledger = None
try:
    import promises
except ImportError:  # public export: private test tooling, see private_only.txt
    promises = None

IMAGE_IDS = {"clearstream-nas:release-a": "sha256:" + "a" * 64, "clearstream-nas:release-b": "sha256:" + "b" * 64,
             "clearstream-engine:r11": "sha256:" + "e" * 64}


def _args(**over: Any) -> argparse.Namespace:
    a = argparse.Namespace(image="clearstream-nas:release-a", only=[1, 2, 3, 6], engines=("chrome", "webkit"), repeat=1,
                           slow_catalog=None, p2_hero=False, deadline_engine=False, env=[], isolated_source=True,
                           search="The Matrix", search_id="tt0133093", calm=6.0, calm_max=900.0,
                           out="/dev/shm/x", name="promises", keep_evidence=None, wait_slot=1800.0, json=None)
    for k, v in over.items():
        setattr(a, k, v)
    return a


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(gateledger.LEDGER_ENV, str(tmp_path / "ledger"))
    monkeypatch.setattr(gateledger, "image_id", lambda ref: IMAGE_IDS.get(ref or ""))
    return tmp_path / "ledger"


def test_the_key_ignores_where_a_gate_runs_and_names_what_it_checks(ledger: Path) -> None:
    env = {"SBX_MAX": "2", "SBX_BROWSER_MAX": "2", "PATH": "/bin"}
    base = gateledger.gate_key(_args(), env)
    assert base is not None and base["image"] == IMAGE_IDS["clearstream-nas:release-a"]
    # Where the logs go, the sandbox's name, the slot wait and the slot counts don't change what is checked.
    same = gateledger.gate_key(_args(out="/dev/shm/y", name="relgate", wait_slot=0.0, keep_evidence=Path("/e")),
                               {**env, "SBX_MAX": "3"})
    assert gateledger.key_hash(same) == gateledger.key_hash(base)
    for change in ({"image": "clearstream-nas:release-b"}, {"only": [1, 2]},
                   {"env": [("CLEARSTREAM_RACE", "true")]}, {"slow_catalog": 25.0}, {"calm": 5.0}):
        other = gateledger.gate_key(_args(**change), env)
        assert gateledger.key_hash(other) != gateledger.key_hash(base), change
    other = gateledger.gate_key(_args(), {**env, "SBX_SWARM_LINE": "1000"})
    assert gateledger.key_hash(other) != gateledger.key_hash(base)


def test_an_engine_built_from_the_checkout_or_an_unknown_image_is_never_reused(ledger: Path) -> None:
    assert gateledger.gate_key(_args(deadline_engine=True), {}) is None
    named = gateledger.gate_key(_args(deadline_engine=True), {"SBX_ENGINE_IMAGE": "clearstream-engine:r11"})
    assert named is not None and named["engine"] == IMAGE_IDS["clearstream-engine:r11"]
    assert gateledger.gate_key(_args(image="clearstream-nas:gone"), {}) is None


def test_a_kit_file_change_changes_the_kit_hash(tmp_path: Path) -> None:
    kit = tmp_path / "repo" / "scripts" / "sandbox"
    kit.mkdir(parents=True)
    (kit / "play.py").write_text("one\n")
    (kit / "__pycache__").mkdir()
    (kit / "__pycache__" / "play.cpython-312.pyc").write_bytes(b"cache")
    before = gateledger.kit_hash(kit, tmp_path / "repo")
    (kit / "__pycache__" / "play.cpython-312.pyc").write_bytes(b"other cache")
    assert gateledger.kit_hash(kit, tmp_path / "repo") == before
    (kit / "play.py").write_text("two\n")
    assert gateledger.kit_hash(kit, tmp_path / "repo") != before


def test_only_an_exact_kept_row_is_returned(ledger: Path) -> None:
    key = gateledger.gate_key(_args(), {})
    assert key is not None
    assert gateledger.lookup(key) is None
    f = gateledger.record(key, image="clearstream-nas:release-a", line="promises: 4 kept (1,2,3,6)", results=["PASS"],
                          out="/dev/shm/x")
    assert gateledger.lookup(key)["line"] == "promises: 4 kept (1,2,3,6)"
    row = json.loads(f.read_text())
    f.write_text(json.dumps({**row, "key": {**key, "kit": "edited"}}))   # a hand-edited row is never trusted
    assert gateledger.lookup(key) is None
    f.write_text(json.dumps({**row, "rc": 3}))
    assert gateledger.lookup(key) is None


def _gate(results: list[promises.Result]) -> Any:
    class Gate:
        def __init__(self) -> None:
            self.results = results
        def up(self) -> None: ...
        def run(self, which: list[int]) -> None: ...
        def down(self) -> None: ...
    return Gate()


def test_a_gate_that_kept_everything_is_recorded_and_reused_without_running(ledger: Path,
                                                                            capsys: pytest.CaptureFixture) -> None:
    a = _args(json=None, keep_evidence=None, reuse=True)
    a.ledger_key = gateledger.gate_key(a, {})
    assert promises.reused(a) is None   # nothing kept yet: the gate runs
    kept = [promises.Result(1, True, "longest stop 0.0 s", label="chrome"), promises.Result(2, True, "8.3 s")]
    assert promises.gated(a, _gate(kept), 0.0, {}) == 0
    capsys.readouterr()
    assert promises.reused(a) == 0
    out = capsys.readouterr().out
    assert "REUSED, no new run" in out and "PASS  1 drop/chrome: longest stop 0.0 s" in out
    assert out.rstrip().endswith("(reused)")


def test_a_broken_or_inconclusive_gate_is_never_recorded(ledger: Path) -> None:
    for results in ([promises.Result(1, False, "stop 4 s")], [promises.Result(2, None, "", inconclusive=True),
                                                              promises.Result(1, True, "ok")]):
        a = _args(json=None, keep_evidence=None, reuse=True)
        a.ledger_key = gateledger.gate_key(a, {})
        assert promises.gated(a, _gate(results), 0.0, {}) != 0
        assert promises.reused(a) is None


def test_reuse_needs_the_flag_and_a_nameable_input(ledger: Path, monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture) -> None:
    a = _args(json=None, keep_evidence=None, reuse=True)
    a.ledger_key = None
    assert promises.reused(a) is None
    assert "can't be named exactly" in capsys.readouterr().out
