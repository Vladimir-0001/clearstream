"""Day 29, the copy-rank team (docs/GET-AND-PLAY.md "Day 29: the lighter healthy copy"). The owner: Riptide "picks
bigger files with less seeders sometimes". A heavy lead gives way to a light HD copy (``releases._lighter``), and each
press logs the copies it was chosen from (``watch.note_play_candidates``)."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from app import watch
from app.releases import group
from tests.helpers import wait_until
from tests.playnow_qbit import TimedQbit
from tests.test_local_index import URL, net  # noqa: F401 - the local-index fixture


@pytest.fixture
def fake_qbit() -> TimedQbit:
    return TimedQbit()


def _rel(name: str, tier: str, gb: float, seeders: int, **extra: Any) -> dict[str, Any]:
    return {"title": name, "tier": tier, "size_bytes": int(gb * 2**30), "seeders": seeders, "languages": [],
            "english": True, "kind": "movie", **extra}


def _recommended(choices: list[dict[str, Any]]) -> str:
    return next(c["release"]["title"] for c in choices if c.get("recommended"))


HEAVY = _rel("a 1080p heavy", "1080", 17.03, 9)  # the measures' 17 GB 1080p with 9 seeders: 75-256 s to ready


def test_a_heavy_lead_gives_way_to_a_light_hd_copy() -> None:
    assert _recommended(group([HEAVY, _rel("b 720p", "720", 1.4, 12)], runtime="150 min")) == "b 720p"
    # The catalog's runtime unknown: the films' median (103 min) stands in.
    assert _recommended(group([HEAVY, _rel("b 720p", "720", 1.4, 12)], runtime="")) == "b 720p"
    # The best shared light copy leads; the heavy one stays listed.
    choices = group([HEAVY, _rel("b 720p", "720", 1.4, 12), _rel("c 720p", "720", 1.6, 18)], runtime="150 min")
    assert _recommended(choices) == "c 720p"
    assert "a 1080p heavy" in [r["title"] for c in choices for r in (c["release"], *c["alternates"])]


def test_a_heavy_lead_keeps_its_place_without_a_good_light_copy() -> None:
    """Guard: only HD, starting without converting, half the bitrate at most, and as well shared (5 to 20)."""
    light = {"runtime": "150 min"}
    assert _recommended(group([HEAVY, _rel("b 720p", "720", 1.4, 8)], **light)) == "a 1080p heavy"  # fewer seeders
    assert _recommended(group([HEAVY, _rel("b sd", "sd", 0.7, 300)], **light)) == "a 1080p heavy"
    assert _recommended(group([HEAVY, _rel("b unknown", "unknown", 0.7, 300)], **light)) == "a 1080p heavy"
    assert _recommended(group([HEAVY, _rel("b cam", "cam", 0.7, 300)], **light)) == "a 1080p heavy"
    assert _recommended(group([HEAVY, _rel("b 2160p", "2160", 4.3, 38)], **light)) == "a 1080p heavy"
    # (15 seeders below: under the day-27 rule's 20, so only this rule could move them.)
    converted = _rel("b 720p", "720", 1.4, 15, compat={"level": "external"})
    assert _recommended(group([HEAVY, converted], **light)) == "a 1080p heavy"
    # Heavy too (above 4.5 Mbit/s), or more than half the lead's bitrate.
    assert _recommended(group([HEAVY, _rel("b 720p", "720", 5.5, 15)], **light)) == "a 1080p heavy"
    big = _rel("a 1080p", "1080", 6.0, 9)  # 5.7 Mbit/s over 150 min
    assert _recommended(group([big, _rel("b 720p", "720", 3.2, 15)], **light)) == "a 1080p"
    # Not heavy: 4 GB over 128 min is 4.47 Mbit/s.
    assert _recommended(group([_rel("a 1080p", "1080", 4.0, 9), _rel("b 720p", "720", 1, 15)],
                              runtime="128 min")) == "a 1080p"
    # A season pack or several episodes in one file: no bitrate to judge.
    pack = _rel("a 1080p pack", "1080", 17.03, 9, kind="multi")
    assert _recommended(group([pack, _rel("b 720p", "720", 1.4, 12, kind="multi")], **light)) == "a 1080p pack"



def test_the_two_rules_never_take_a_heavy_1080p_down_to_sd() -> None:
    """Review (merge desk, day 29): the lighter rule swapped to the 720p, then the seeders rule counted "one tier
    lower" from that 720p and took the SD copy. Fails before (``c sd``)."""
    choices = group([_rel("a 1080p", "1080", 8, 6), _rel("b 720p", "720", 1.2, 6), _rel("c sd", "sd", 0.7, 40)],
                    runtime="110 min")
    assert _recommended(choices) == "b 720p"


def test_a_tiny_copy_with_many_seeders_is_no_lighter_copy() -> None:
    """Review: a 0.15 GB "720p" film (0.2 Mbit/s) is a fake or a cut rip, however many seeders it shows; a real
    small 720p (0.8 GB, 1 Mbit/s) still wins. Fails before (``b fake``)."""
    lead = _rel("a 1080p", "1080", 8, 200)
    assert _recommended(group([lead, _rel("b fake", "720", 0.15, 500)], runtime="110 min")) == "a 1080p"
    assert _recommended(group([lead, _rel("b small", "720", 0.8, 500)], runtime="110 min")) == "b small"


def test_the_candidates_line_never_fails_the_press() -> None:
    """Review: it runs inside the add, before its priority and audit row; whatever it meets, it returns."""
    class Finder:
        @property
        def _cache(self) -> dict[Any, Any]:
            raise RuntimeError("a lookup half torn down")

    class State:
        releases = Finder()

    state = State()
    watch.note_play_add(state, "cd" * 20)
    watch.note_play_candidates(state, "a", "cd" * 20, {"title": "x"})
    assert "candidates" not in watch._play_stages(state)["cd" * 20]

# ------------------------------------------------------------------ the press's candidates, logged


def test_a_get_and_play_logs_the_copies_it_was_chosen_from(net, fake_qbit, caplog) -> None:  # noqa: F811
    caplog.set_level(logging.INFO, logger="app.watch")
    found = net.client.get(URL, params={"wait": 5}).json()
    listed = [r for c in found["choices"] for r in (c["release"], *c["alternates"])]
    release = min(listed, key=lambda r: r["play_rank"])
    res = net.client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True, "play": True})
    assert res.status_code == 201
    digest = res.json()["info_hash"]
    entry = watch._play_stages(net.client.app.state.cs)[digest]
    assert entry["chosen_rank"] == 0
    first = entry["candidates"][0]
    assert first["h"] == digest[:8] and first["tier"] == release["tier"] and first["seeders"] == release["seeders"]
    assert 1 <= len(entry["candidates"]) <= watch.PLAY_CANDIDATES
    # Its stages line carries them, and still names no title.
    avail = "/api/entertainment/availability/movie/tt1375666"
    def lines() -> list[logging.LogRecord]:
        net.client.get(avail, params={"hashes": digest})
        return [r for r in caplog.records if r.getMessage() == "get and play stages"]

    assert wait_until(lambda: lines() is not None and digest in fake_qbit.torrents), "magnets are added asynchronously"
    fake_qbit.torrents[digest].update(progress=1.0, state="uploading")
    [line] = wait_until(lines)  # qBittorrent reads are shared for a second
    assert line.candidates == entry["candidates"] and line.chosen_rank == 0
    assert release["title"] not in repr(vars(line))


class _Search:
    def __init__(self, found: dict[str, Any]) -> None:
        self.found = found

    def snapshot(self) -> dict[str, Any]:
        return self.found


def test_a_press_reads_only_its_own_accounts_lookup() -> None:
    """Rule 9: B's press of a copy only A looked up logs no candidates from A's lookup."""
    a_found = {"choices": group([_rel("x", "1080", 2, 30, provider="p", magnet_url="magnet:?xt=urn:btih:" + "ab" * 20,
                                      availability={"level": "fast"})])}

    class Finder:
        def __init__(self) -> None:
            self._inflight: dict[tuple[Any, ...], _Search] = {}
            self._cache = {("a", "movie", "tt1", None, None): _Search(a_found)}

    class State:
        def __init__(self) -> None:
            self.releases = Finder()

    state = State()
    body = {"provider": "p", "title": "x", "torrent_url": None, "magnet_url": "magnet:?xt=urn:btih:" + "ab" * 20}
    watch.note_play_add(state, "ab" * 20)
    watch.note_play_candidates(state, "b", "ab" * 20, body)
    assert "candidates" not in watch._play_stages(state)["ab" * 20]
    watch.note_play_candidates(state, "a", "ab" * 20, body)
    assert watch._play_stages(state)["ab" * 20]["candidates"] == [{"h": "abababab", "tier": "1080", "gb": 2.0,
                                                                   "seeders": 30}]
