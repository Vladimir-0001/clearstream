"""The public sources get PUBLIC_SECONDS in all (round 5b, docs/PLAY-NOW.md).

QA found "More versions" spinning for 90 s: each indexer is asked its queries one after another, and each may take
QUERY_TIMEOUT (30 s) before it fails (1337x behind FlareSolverr). The same wait held a thin answer's "complete", which
Play's lookup waits on for up to 25 s. Every public top-up is now cut off after PUBLIC_SECONDS; the sources cut off
are reported, and "More versions" stays offered."""

from __future__ import annotations

import time

from app import watch
from tests.test_local_index import PUBLIC, THIN, URL, _titles, net  # noqa: F401 - the local-index fixture


def _until_complete(net, params: dict, limit: float = 15.0) -> tuple[dict, float]:  # noqa: F811
    started = time.monotonic()
    data = net.client.get(URL, params={**params, "wait": 1.5}).json()
    while not data["complete"] and time.monotonic() - started < limit:
        data = net.client.get(URL, params={"wait": 4}).json()  # the chooser's polls
    return data, time.monotonic() - started


def test_a_thin_answer_completes_at_the_deadline_not_when_the_slow_source_gives_up(net, monkeypatch) -> None:  # noqa: F811
    net.local, net.public_delay = list(THIN), 6.0  # a public source that answers after 6 s
    monkeypatch.setattr(watch, "PUBLIC_SECONDS", 1.5)
    data, took = _until_complete(net, {})
    assert data["complete"] is True and took < 4.0  # not the source's 6 s
    assert _titles(data) == {THIN[0][0]}  # the local answer stands
    assert data["more"] == "available"  # "More versions" asks the cut-off source again
    assert any(e["message"].startswith("No answer within") for e in data["errors"])  # said, like a timeout
    assert any(q["error"] and q["error"].startswith("No answer within") for q in data["queries"])


def test_more_versions_is_cut_off_at_the_deadline_too(net, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(watch, "PUBLIC_SECONDS", 1.5)
    net.client.get(URL, params={"wait": 5})  # a good local answer: the public sources were skipped
    net.public_delay = 6.0
    data, took = _until_complete(net, {"more": "true"})
    assert data["complete"] is True and took < 4.0
    assert PUBLIC[0] not in _titles(data) and data["more"] == "available"


def test_a_source_that_answers_in_time_is_waited_for(net, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(watch, "PUBLIC_SECONDS", 4.0)
    net.local, net.public_delay = list(THIN), 1.0
    data, took = _until_complete(net, {})
    assert data["complete"] is True and PUBLIC[0] in _titles(data) and data["more"] is None
    assert data["errors"] == [] and took >= 0.9


def test_before_the_deadline_the_answer_waited_for_the_slow_source(net, monkeypatch) -> None:  # noqa: F811
    """The round-5 behaviour, for the before/after numbers: no deadline but the per-query timeout."""
    monkeypatch.setattr(watch, "PUBLIC_SECONDS", 3600.0)
    net.local, net.public_delay = list(THIN), 6.0
    data, took = _until_complete(net, {})
    assert data["complete"] is True and took >= 5.9 and PUBLIC[0] in _titles(data)
