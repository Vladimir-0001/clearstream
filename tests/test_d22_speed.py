"""Day 22, speed budgets item 3 (docs/FRONTEND-PERFORMANCE.md "Day 22: speed budgets"): ``GET /api/playback`` went
from 9 to 26-37 ms with day 16's next-episode cards, because a read asked qBittorrent and then, only after its answer,
named each card from the catalog. The names now start while qBittorrent answers; the answer is the same."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import display
from tests.test_d14_server import named_afresh  # noqa: F401 - shared fixture
from tests.test_d16_upnext import EPISODE, _cards, _next_up, _show, _watch

pytestmark = pytest.mark.usefixtures("fresh_playback")
QBIT_SECONDS = 0.2


def _slow_qbit(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """qBittorrent's list takes QBIT_SECONDS; ``events`` records in order each describe's start and each answer."""
    state = client.app.state.cs
    seen: dict[str, Any] = {"events": [], "asks": 0}
    request, describe = state.qbit._request, display.describe

    async def slow(method: str, path: str, *args: Any, **kwargs: Any) -> Any:
        if path == "/api/v2/torrents/info":
            seen["asks"] += 1
            await asyncio.sleep(QBIT_SECONDS)
            seen["events"].append("qbittorrent answered")
        return await request(method, path, *args, **kwargs)

    async def counted(*args: Any, **kwargs: Any) -> dict[str, Any]:
        seen["events"].append("describe")
        return await describe(*args, **kwargs)

    monkeypatch.setattr(state.qbit, "_request", slow)
    monkeypatch.setattr(display, "describe", counted)
    return seen


def _shape(cards: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [(c["media"]["id"], c["position"], c["display"].get("subtitle"), (c.get("up_next") or {}).get("words"),
             c.get("saved_from") is not None) for c in cards]


def test_continue_watching_names_its_cards_while_qbittorrent_answers(
        authed: TestClient, media_root: Any, named_afresh: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    ids = _show(authed, media_root)
    _watch(authed, ids["S01E02"], 600, 90)  # an old point of the show, left behind
    _watch(authed, ids["S02E02"], EPISODE, 60)
    _watch(authed, ids["S02E03"], EPISODE - 0.5, 5)  # the owner's day-16 case: S2 E3 finished, S2 E4 is next
    expected = _shape(_cards(authed))
    assert expected == [(ids["S02E04"], 0, "S2 E4", "Next: S2 E4", False)]
    upcoming = _next_up(authed)

    display._cache.clear()  # a read after display.CACHE_SECONDS: the names are looked up again
    authed.app.state.cs.qbit._read_cache.clear()
    authed.app.state.cs._finished_media = {}  # past the PT-13 check's 5-minute memory: qBittorrent is asked
    seen = _slow_qbit(authed, monkeypatch)
    assert _shape(_cards(authed)) == expected, "the same cards"
    assert seen["asks"] == 1
    # Before day 22: ["qbittorrent answered", "describe", …] (the read waited for qBittorrent, then named the cards).
    assert seen["events"][0] == "describe" and "qbittorrent answered" in seen["events"], seen["events"]
    assert _next_up(authed) == upcoming


def test_a_download_s_edge_still_lists_after_the_overlap(
        authed: TestClient, media_root: Any, named_afresh: Any, fake_qbit: Any,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The rows qBittorrent's answer changes (a point at a download's edge is no finish) are still decided by it: the
    early names only fill the cache. S2 E3 stopped at 96.7 % while its file downloads: S2 E3 is listed, not S2 E4."""
    from tests.test_d14_server import _downloading

    ids = _show(authed, media_root)
    _watch(authed, ids["S02E03"], EPISODE * 0.967, 5)
    assert _shape(_cards(authed)) == [(ids["S02E04"], 0, "S2 E4", "Next: S2 E4", False)]
    display._cache.clear()
    authed.app.state.cs._finished_media = {}
    _downloading(authed, fake_qbit, "Binge Show/Season 02/Binge Show S02E03.mkv", 0.5)
    seen = _slow_qbit(authed, monkeypatch)
    assert [(c["media"]["id"], c.get("up_next")) for c in _cards(authed)] == [(ids["S02E03"], None)]
    assert seen["asks"] == 1 and seen["events"][0] == "describe", seen["events"]
