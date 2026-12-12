"""Day 38: a sheet warm that yields says what it yielded to (the lead's #517 (c), log only).

Before, every yield logged "greedy warm yielded to active playback", even when the warm only stepped aside for
another household download that was pulling bytes. The rule for who a warm yields to is unchanged here (changing it
is speed tuning, paused); only the log names the reason: ``playback``, ``opening deadline`` or ``other download``.

Timing-lint clean: no sub-1s sleeps, no sub-1s timeouts, no float wall-clock assertions.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from app import greedy
from tests.helpers import wait_until
from tests.test_d27_greedy import PLAY, URL, _fresh, _on, _tend, fake_qbit, film  # noqa: F401
from tests.test_d28_greedy_engine import _settle


def _download(state: str = "downloading", **extra: Any) -> dict[str, Any]:
    return {"hash": "dd" * 20, "name": "Household.Film.mkv", "state": state, "progress": 0.3, "dlspeed": 0,
            "save_path": "/downloads", "tags": "", **extra}


def _yields(caplog: pytest.LogCaptureFixture) -> list[tuple[str, Any]]:
    return [(r.getMessage(), getattr(r, "yielded_to", None)) for r in caplog.records
            if r.name == "clearstream.greedy" and "yield" in r.getMessage()]


def test_busy_reason_names_what_a_warm_yields_to_and_keeps_the_rule() -> None:
    """An opening press waiting on deadlines wins over a plain download; the busy rule itself is unchanged."""
    other = _download(dlspeed=512 * 1024)
    opening = {**_download("stalledDL", engine="opening", deadlines=7), "hash": "ee" * 20}
    assert greedy._busy_reason([other]) == "other download"
    assert greedy._busy_reason([opening]) == "opening deadline"
    assert greedy._busy_reason([other, opening]) == "opening deadline"
    assert greedy._busy_reason([_download()]) is None
    assert greedy._busy_reason([_download("pausedDL", dlspeed=512 * 1024)]) is None
    for rows in ([other], [opening], [other, opening], [_download()]):
        assert greedy._downloads_busy(rows) is (greedy._busy_reason(rows) is not None)


def test_a_sheet_warm_that_yields_to_a_download_does_not_say_playback(
    film, fake_qbit, caplog: pytest.LogCaptureFixture,  # noqa: F811
) -> None:
    client = film.client
    layer = _on(client)
    caplog.set_level(logging.INFO, logger="clearstream.greedy")

    # A new sheet warm while another household download pulls bytes
    fake_qbit.torrents["dd" * 20] = _download(dlspeed=512 * 1024)
    _fresh(client)
    client.get(URL, params=PLAY)
    _settle(layer)
    assert not layer._warms and fake_qbit.warms() == []
    assert _yields(caplog) == [("greedy warm yielded", "other download")], caplog.text

    # A running sheet warm, then an opening press with deadlines: tend stops it and says why
    del fake_qbit.torrents["dd" * 20]
    caplog.clear()
    _fresh(client)
    client.get(URL, params=PLAY)
    assert wait_until(lambda: "admin" in layer._warms and len(fake_qbit.warms()) == 1, 5)
    _settle(layer)
    fake_qbit.torrents["ee" * 20] = {**_download("stalledDL", engine="opening", deadlines=7), "hash": "ee" * 20}
    _tend(client)
    assert not layer._warms and fake_qbit.warms() == []
    assert ("greedy warm stopped, yielded", "opening deadline") in _yields(caplog), caplog.text
    assert not any("playback" in m for m, _ in _yields(caplog)), caplog.text
