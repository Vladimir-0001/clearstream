"""Day 22 (docs/PLAY-NOW.md "Day 22: Get & play, measured"): each Get & play logs its download's stages once.

Production's logs said when Play added a copy and when the player asked for it, but nothing in between: whether the
seconds went to the file details, to the first bytes or to the opening, so the engine verdict had to be estimated.
Now ``watch.note_play_stages`` logs one "get and play stages" line per add, from the wait's own availability asks."""

from __future__ import annotations

import logging
import time

import pytest

from app import watch
from tests.playnow_qbit import TimedQbit
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture

AVAIL = "/api/entertainment/availability/movie/tt1375666"


@pytest.fixture
def fake_qbit() -> TimedQbit:
    return TimedQbit()


def _stages(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "get and play stages"]


def _play(net) -> str:  # noqa: F811
    release = net.client.get(URL, params={"wait": 5}).json()["choices"][0]["release"]
    res = net.client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True})
    assert res.status_code == 201
    return res.json()["info_hash"]


def _ask(net, digest: str) -> dict:  # noqa: F811
    avail = net.client.get(AVAIL, params={"hashes": digest}).json()
    return next((d for d in avail["downloads"] if d["hash"] == digest), {})


def test_a_get_and_play_logs_its_file_details_first_bytes_and_end_once(net, fake_qbit, caplog) -> None:  # noqa: F811
    caplog.set_level(logging.INFO, logger="app.watch")
    digest = _play(net)
    deadline = time.monotonic() + 5
    while _ask(net, digest).get("phase") in {None, "preparing"} and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _stages(caplog), "nothing logged while the opening is still coming"
    fake_qbit.torrents[digest].update(progress=0.02)
    time.sleep(1.1)  # qBittorrent reads are shared for a second
    _ask(net, digest)
    fake_qbit.torrents[digest].update(progress=1.0, state="uploading")
    time.sleep(1.1)
    _ask(net, digest)
    _ask(net, digest)
    [line] = _stages(caplog)
    assert (line.hash, line.outcome) == (digest, "finished")
    assert 0 <= line.details_s <= line.bytes_s <= line.asked_s < 10
    assert not {"title", "release", "username"} & set(vars(line)), "the line names no title, release or account"


def test_a_dead_copy_is_logged_dead_and_a_join_or_an_unasked_add_is_never_timed(
        net, fake_qbit, caplog, monkeypatch) -> None:  # noqa: F811
    caplog.set_level(logging.INFO, logger="app.watch")
    fake_qbit.tracker_meta = 1e9  # file details never come
    monkeypatch.setattr(watch, "dead_start", lambda raw, now=None: raw.get("state") == "metaDL")
    digest = _play(net)
    time.sleep(0.2)
    assert _ask(net, digest)["phase"] == "error"
    [line] = _stages(caplog)
    assert (line.outcome, getattr(line, "details_s", None)) == ("dead", None)
    # Play again on the same copy joins it: not a new add, so not timed again.
    caplog.clear()
    assert _play(net) == digest
    assert digest not in watch._play_stages(net.client.app.state.cs)
    # An add nobody's wait asks about (a chooser Download) leaves no line when it expires.
    stages = watch._play_stages(net.client.app.state.cs)
    watch.note_play_add(net.client.app.state.cs, "cd" * 20)
    stages["cd" * 20]["added"] -= watch.PLAY_STAGES_SECONDS + 1
    watch.note_play_stages(net.client.app.state.cs, [])
    assert "cd" * 20 not in stages and not _stages(caplog)


def test_the_ready_opening_ends_the_line_with_what_the_stream_needed(caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.watch")

    class State:
        pass

    state, digest = State(), "ef" * 20
    watch.note_play_add(state, digest.upper())
    row = {"hash": digest, "phase": "downloading", "progress": 0.0, "dlspeed": 0, "stream": None}
    watch.note_play_stages(state, [row])
    watch.note_play_stages(state, [row | {"progress": 0.01, "stream": {"fraction": 0.3, "need_bytes": 9_000_000}}])
    assert not _stages(caplog)
    watch.note_play_stages(state, [row | {"progress": 0.02, "dlspeed": 3_100_000,
                                          "stream": {"ready": True, "fraction": 1.0, "need_bytes": 9_000_000}}])
    [line] = _stages(caplog)
    assert (line.outcome, line.need_bytes, line.speed) == ("ready", 9_000_000, 3_100_000)
    assert line.details_s <= line.bytes_s <= line.asked_s
    watch.note_play_stages(state, [row | {"stream": {"ready": True}}])
    assert len(_stages(caplog)) == 1, "logged once"
