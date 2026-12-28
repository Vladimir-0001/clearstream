"""Day 28 round 3, the lazy race (docs/GET-AND-PLAY.md "Round 3: the lazy race"; app/race.py ``_slow``): the lead's
decision that the race costs a healthy press nothing. The partners are chosen at the press but added only once the
press's own copy looks slow (no first MiB by LAZY_BYTES_AT, a rate under the floor or the bitrate's margin by
LAZY_RATE_AT, an error, a held opening); until then that copy plays the moment its opening is in. The fake swarm is
tests/test_d27_race.py's, the race's seconds scaled down; here the lazy rule's are too. Nothing is downloaded."""

from __future__ import annotations

import logging
import time
from typing import Any

import pytest

from app import race
from tests.test_d27_race import (  # noqa: F401 - _quick (autouse) and fake_qbit: the day-27 race's fixtures
    MB,
    NEED,
    _ask,
    _hash,
    _member,
    _press,
    _quick,
    _releases,
    _until,
    fake_qbit,
)
from tests.test_local_index import net  # noqa: F401 - the local-index fixture

BYTES_AT, RATE_AT = 1.5, 3.0  # LAZY_BYTES_AT and LAZY_RATE_AT here (8 s and 12 s in production)


@pytest.fixture(autouse=True)
def _lazy(monkeypatch, _quick) -> None:  # noqa: F811
    """The real lazy rule, its seconds scaled as the race's are (``_quick`` makes the day-27 tests' race eager)."""
    for name, value in {"LAZY_BYTES_AT": BYTES_AT, "LAZY_BYTES": 1 << 20, "LAZY_RATE_AT": RATE_AT,
                        "LAZY_RATE_FLOOR": 512 * 1024, "LAZY_MARGIN": 2.0}.items():
        monkeypatch.setattr(race, name, value, raising=False)


def _start(client, fake_qbit, speeds: dict[str, tuple[float, int]]) -> tuple[str, dict[str, str]]:  # noqa: F811
    releases = _releases(client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    for tier, (speed, peers) in speeds.items():
        fake_qbit.speed[by_tier[tier]], fake_qbit.peers[by_tier[tier]] = speed, peers
    own = _press(client, fake_qbit, releases[0])
    assert own == by_tier["1080"]
    return own, by_tier


def _asks_for(client, own: str, seconds: float) -> None:
    """The page's wait, asking as Play does, for ``seconds``."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        _ask(client, own)


def _offered(client, own: str) -> dict[str, Any] | None:
    row = {d["hash"]: d for d in _ask(client, own)["downloads"]}.get(own)
    return row if (row or {}).get("stream") and row["stream"]["ready"] else None


def test_a_healthy_press_starts_no_partner_and_plays_at_its_opening(net, fake_qbit) -> None:  # noqa: F811
    """The lead's target: a healthy press pays nothing for the race. The press's own copy fetches its opening at
    8 MB/s from one peer. Before: two partners were added at the press, and the one-peer copy was held back as "not
    sustainable" for the rate window and grace. Now no partner is added and the copy plays on the first ask that sees
    its opening."""
    own, _tier = _start(net.client, fake_qbit, {"1080": (8 * MB, 1), "720": (3 * MB, 3), "2160": (3 * MB, 3)})
    seen: list[dict[str, Any]] = []

    def offered() -> dict[str, Any] | None:
        row = {d["hash"]: d for d in _ask(net.client, own)["downloads"]}.get(own)
        if row:
            seen.append(row)
        return row if (row or {}).get("stream") and row["stream"]["ready"] else None

    row = _until(offered)
    assert row and row["stream"]["media"]["rel_path"].endswith(f"{own}.mkv")
    assert not any(r["progress"] * 2 * 2**30 >= NEED and not r["stream"] for r in seen), \
        "never held back once its opening was in"
    assert len(fake_qbit.added_links) == 1, "no partner added for a healthy press"


def test_a_dead_first_copy_wakes_the_race_after_lazy_bytes_at(net, fake_qbit, caplog) -> None:  # noqa: F811
    """The press's own copy gets nothing (nobody sharing it). For LAZY_BYTES_AT nothing else is added; then its two
    partners start, and the 720p copy, steady, wins. Before: the partners were added at the press."""
    caplog.set_level(logging.INFO, logger="app.race")
    # The December 26 flake (docs/CI.md, CI 6218): the rule's clock starts at the press, inside ``_start``, so the window is
    # anchored there. Before: it began after ``_start`` returned, and on a loaded runner (CI 6218, 1202 s) an ask
    # ending 1.67 s after the press saw the partners the rule had rightly added at 1.5 s.
    t0 = time.monotonic()  # at or before the press
    own, tier = _start(net.client, fake_qbit, {"1080": (0.0, 0), "720": (3 * MB, 3), "2160": (0.2 * MB, 3)})
    while time.monotonic() < t0 + BYTES_AT - 0.5:
        _ask(net.client, own)
        added, seen_at = len(fake_qbit.added_links), time.monotonic()
        if seen_at < t0 + BYTES_AT:  # seen before LAZY_BYTES_AT after the press: no wake can have happened yet
            assert added == 1, "nothing but the press's own copy before LAZY_BYTES_AT"
    assert _until(lambda: len(fake_qbit.added_links) == 3, then=lambda: _ask(net.client, own)), "then the partners"
    woke = [r for r in caplog.records if r.getMessage() == "race woken"]
    assert woke and woke[0].why == "no bytes"
    assert woke[0].after_s >= BYTES_AT, "not before LAZY_BYTES_AT, by the engine's own clock"
    row = _until(lambda: _offered(net.client, own))
    assert row and row["stream"]["media"]["rel_path"].endswith(f"{tier['720']}.mkv"), "the steady partner wins"


def test_a_slow_first_copy_wakes_the_race_at_lazy_rate_at(net, fake_qbit, caplog, monkeypatch) -> None:  # noqa: F811
    """The press's own copy has its first bytes but crawls (0.2 MB/s, under the 512 KiB/s floor). The partners
    start once its rate is known at LAZY_RATE_AT, and a faster copy wins. Before: they were added at the press."""
    caplog.set_level(logging.INFO, logger="app.race")
    monkeypatch.setattr(race, "LAZY_BYTES", 64 * 1024)  # its first bytes are in by LAZY_BYTES_AT
    own, tier = _start(net.client, fake_qbit, {"1080": (0.2 * MB, 3), "720": (3 * MB, 3), "2160": (0.1 * MB, 3)})
    _asks_for(net.client, own, BYTES_AT)
    assert len(fake_qbit.added_links) == 1, "a copy with its first bytes isn't raced before its rate is known"
    assert _until(lambda: len(fake_qbit.added_links) == 3, then=lambda: _ask(net.client, own))
    woke = [r for r in caplog.records if r.getMessage() == "race woken"]
    assert woke and woke[0].why == "slow"
    assert round(woke[0].after_s * 1000) >= round(RATE_AT * 1000) - 100, "not before LAZY_RATE_AT"
    row = _until(lambda: _offered(net.client, own))
    assert row and row["stream"]["media"]["rel_path"].endswith(f"{tier['720']}.mkv")


def test_the_lazy_rule() -> None:
    """``_slow``'s cases: never once the opening is in; at once on an error or a held opening; no first MiB by
    LAZY_BYTES_AT; a rate under max(the floor, the margin x the film's bitrate) by LAZY_RATE_AT."""
    def copy(got: list[tuple[float, float]], **kw: Any) -> race.Copy:
        c = race.Copy("aa" * 20, partner=False, **kw)
        c.samples.extend(got)
        return c

    r = race.Race("a", "movie", "tt1", "aa" * 20)
    r.pressed_at = 100.0
    early, late = 100.0 + race.LAZY_BYTES_AT - 1, 100.0 + race.LAZY_RATE_AT + 1
    span = [(late - race.RATE_WINDOW + 1, 40e6), (late, 40e6 + 4e6 * (race.RATE_WINDOW - 1))]  # 4 MB/s, 40 MB in
    assert race._slow(r, copy([], ready_at=101.0), late) is None, "its opening is in: never"
    assert race._slow(r, copy([], error=True), 100.5) == "error"
    held = copy([])
    held.row = {"stream": {"held": True}}
    assert race._slow(r, held, 100.5) == "held"
    assert race._slow(r, copy([(early, 0.0)]), early) is None, "too soon"
    assert race._slow(r, copy([(early + 1, 1000.0)]), early + 1) == "no bytes"
    assert race._slow(r, copy(span), late) is None, "4 MB/s: fine"
    assert race._slow(r, copy(span, bitrate=3e6), late) == "slow", "under 2 x a 3 MB/s film (a remux)"
    crawl = [(late - race.RATE_WINDOW + 1, 2e6), (late, 2e6 + 2e5 * (race.RATE_WINDOW - 1))]
    assert race._slow(r, copy(crawl), late) == "slow", "200 KB/s: under the floor"


def test_guard_b_never_wakes_or_feeds_a_s_lazy_race(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Rule 9, member A/B, caps of 1. A's healthy press arms a race; B presses Play on the same title and asks as
    its page does. B's asks never wake A's race (they don't observe it), A's race adds nothing, and each press is one
    add."""
    monkeypatch.setattr(race, "RACES_KEPT", 1)
    monkeypatch.setattr(race, "PENDING_KEPT", 1)
    a, b = _member(net, "member-a"), _member(net, "member-b")
    releases = _releases(a)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    for t in by_tier.values():
        fake_qbit.speed[t], fake_qbit.peers[t] = 0.0, 0  # nobody shares A's copy: A's own asks would wake its race
    fake_qbit.speed[by_tier["720"]], fake_qbit.peers[by_tier["720"]] = 8 * MB, 3  # B's copy is healthy
    own = _press(a, fake_qbit, releases[0])
    _ask(a, own)
    other = next(r for r in _releases(b) if r["tier"] == "720")
    mine = _press(b, fake_qbit, other)
    _asks_for(b, mine, BYTES_AT + 0.5)  # past LAZY_BYTES_AT, B's own wait only
    a_race = next(r for r in net.client.app.state.cs._races.values() if r.account == "member-a")
    assert getattr(a_race, "woke", None) is None, "B's asks never wake A's race"
    assert len(fake_qbit.added_links) == 2, "A's press and B's press, nothing of A's race"
