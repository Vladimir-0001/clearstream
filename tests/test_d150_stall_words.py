"""#150 B (docs/STREAMING.md "A stalled download says so"): playback-info says why a download stalled.

Bugfinder #150's drills found Static silent while a download stalled: the engine restarted (drill B1) and the limit
line went blank, the swarm left (drill D) and the edge said only "Waiting for the download". ``_download_motion`` now
adds ``stall``: "engine" (the engine is away or restarting: app/engine.py's stand-in rows, or it is checking its files
again), "peers" (stalled with nobody connected to share it) or "disk_full" (with ``stopped``, #89). A stop (stoppedDL)
says nothing: it may be the household's own pause. The player's words are tested in tests/d22_edge.cjs (E7-E9)."""
from __future__ import annotations

from types import SimpleNamespace

from app import partial
from app.routers.media import _download_motion, _stall

KEY = "a1" * 20


def _motion(**row: object) -> dict[str, object]:
    state = SimpleNamespace(db=None)
    return _download_motion(state, SimpleNamespace(info_hash=KEY), [partial.HAVE], [{"hash": KEY, "dlspeed": 0, **row}])


def test_a_download_moving_or_stalled_with_peers_says_nothing_new() -> None:
    assert "stall" not in _motion(state="downloading", dlspeed=900000, num_seeds=3)
    assert "stall" not in _motion(state="stalledDL", num_seeds=0, num_leechs=1), "a peer is connected: it may move"


def test_stalled_with_nobody_sharing_it_says_peers() -> None:
    assert _motion(state="stalledDL", num_seeds=0, num_leechs=0)["stall"] == "peers"
    assert _motion(state="stalledDL")["stall"] == "peers", "no counts read as none connected"


def test_an_engine_away_or_checking_its_files_says_engine() -> None:
    assert _motion(state="downloading", engine_away=True)["stall"] == "engine", "app/engine.py's stand-in row"
    for state in ("checkingDL", "checkingResumeData", "moving"):
        assert _motion(state=state, num_seeds=4)["stall"] == "engine", state


def test_a_stop_and_an_unlisted_copy_say_nothing() -> None:
    assert "stall" not in _motion(state="stoppedDL"), "the household's pause is not a stall"
    assert _stall(None) is None
    state = SimpleNamespace(db=None)
    assert "stall" not in _download_motion(state, SimpleNamespace(info_hash=KEY), [partial.HAVE], None)
