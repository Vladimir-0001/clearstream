"""Day 37 round 4 (the desk's security review of #512 r3; docs/GET-AND-PLAY.md "Day 37", round 4), with the opening
engine (tests/engine_double.py) and greedy warms: a warm at rest counts for no one (Major 1), an engine adoption checks
and places under the placement lock (``torrents.placing``, ``torrents.placed``), and an engine answer that isn't JSON
fails open (m4). The lock, the record and the race: test_d37_r4_placement.py."""

from __future__ import annotations

from typing import Any

import httpx

from app.routers import torrents
from opening_engine import lease
from tests.helpers import wait_until
from tests.test_d27_greedy import PLAY, URL, _top, film  # noqa: F401 - film: a fixture
from tests.test_d28_greedy_engine import _fresh, _layer, fake_qbit, make_client, opening  # noqa: F401 - fixtures
from tests.test_watch_member_view import _put

# ---- the opening engine's warms (tests/engine_double.py)


def _engine_warm(client: Any, engine: Any, name: str | None = None) -> tuple[dict[str, Any], str]:
    """The opened sheet's lookup warms the top copy in the engine (a magnet: no metadata). ``name``: its magnet's dn,
    the name its files will take (the fixture's magnets carry none)."""
    layer = _layer(client)
    release = _top(client)
    digest = release["magnet_url"].lower().split("btih:")[1][:40]
    client.get(URL, params=PLAY)
    assert wait_until(lambda: digest in engine.warms, 5)
    # (greedy records its warm just after the engine's add answers: wait for that too, or the name below misses it)
    assert wait_until(lambda: any(w.info_hash == digest for w in layer._warms.values()), 5)
    if name:
        for warm in layer._warms.values():
            if warm.info_hash == digest and warm.release is not None:
                warm.release = {**warm.release, "magnet_url": f"{warm.release['magnet_url']}&dn={name}"}
        assert any("&dn=" in str((w.release or {}).get("magnet_url")) for w in layer._warms.values())
    return release, digest


def _post_press(client: Any, release: dict[str, Any]) -> Any:
    return client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "torrent_url": release.get("torrent_url"),
        "magnet_url": release.get("magnet_url"), "title": release["title"], "attest_rights": True})


def _named(engine: Any, digest: str, name: str) -> None:
    """(The fail-before on #512 r3: its double's warm endpoint named warms, ``Engine.warm_names``, from ``names``;
    round 4's has neither.)"""
    if hasattr(engine, "names"):
        engine.names[digest] = name


def _resting_engine_warm(engine: Any, digest: str, name: str) -> None:
    """Another warm of another copy, at rest in its own ``.cs-warm`` folder (in no list)."""
    warm = lease.ask("600", "1048576", engine.clock())
    engine._add(digest, None, {"savepath": "/downloads/.cs-warm/9", "category": "clearstream"}, warm)
    _named(engine, digest, name)


def _adopted(engine: Any) -> list[str]:
    return [b["hash"] for p, b, _a in engine.calls if p == "adopt"]


def test_an_engine_warm_is_adopted_beside_another_engine_warm_at_rest(film, fake_qbit, opening) -> None:  # noqa: F811
    """Was refused on #512 r3 (the app read the engine's warms, ``warm_names``, at rest too): the other warm's files
    are in ``.cs-warm/9``, a folder of their own, and it is moved only by its own adoption, which takes the placement
    lock and checks this one's name then. Now adopted."""
    client = film.client
    release, digest = _engine_warm(client, opening, fake_qbit.name)
    _named(opening, digest, fake_qbit.name)
    _resting_engine_warm(opening, "e" * 40, fake_qbit.name)
    r = _post_press(client, release)
    assert r.status_code == 201, r.text
    assert _adopted(opening) == [digest]
    assert "e" * 40 in opening.warms, "the other warm is untouched"


def test_an_engine_warm_is_never_adopted_onto_a_listed_download_of_its_name(film, fake_qbit, opening) -> None:  # noqa: F811
    """The engine's adoption asks the check qBittorrent's does (``greedy._taken``), by its magnet's dn before its
    metadata: a listed download whose files are not written yet owns its name. A guard: refused on #512 r3 too, which
    named the warm through the engine's ``names`` (``_named``; round 5: before, this test left that out, so on r3 the
    warm had no name and was adopted, a plumbing failure, not r3's: the desk's review of r4)."""
    client = film.client
    release, digest = _engine_warm(client, opening, fake_qbit.name)
    _named(opening, digest, fake_qbit.name)
    _put(fake_qbit, "e" * 40, fake_qbit.name)
    _fresh(client)
    _post_press(client, release)
    assert _adopted(opening) == [] and digest not in opening.warms


def test_an_engine_warm_is_never_adopted_onto_a_copy_placed_moments_ago(film, fake_qbit, opening) -> None:  # noqa: F811
    """Another copy of the name was placed a moment ago (an add qBittorrent doesn't list yet, another adoption whose
    move hasn't shown): the placement record names it, so this warm isn't moved into the same folder."""
    client = film.client
    release, digest = _engine_warm(client, opening, fake_qbit.name)
    torrents.placed(client.app.state.cs, "e" * 40, {fake_qbit.name})
    _post_press(client, release)
    assert _adopted(opening) == []


def test_an_engine_answer_that_is_not_json_fails_open(film, fake_qbit, opening, monkeypatch) -> None:  # noqa: F811
    """m4: was a 500 (``ValueError`` from the JSON decode escaped ``greedy._engine``, which caught only time-outs). Now
    the engine is as one that didn't answer: no adoption, and the press adds afresh."""
    client = film.client
    release, digest = _engine_warm(client, opening, fake_qbit.name)
    route = opening._route

    def garbled(method: str, path: str, body: dict[str, Any], files: list[bytes]) -> httpx.Response:
        if path in ("/api/v2/torrents/files", "/api/v2/clearstream/adopt"):
            return httpx.Response(200, text="<html>a proxy's error page</html>")
        return route(method, path, body, files)

    monkeypatch.setattr(opening, "_route", garbled)
    _fresh(client)
    r = _post_press(client, release)
    assert r.status_code != 500, r.text
    assert r.status_code == 201, r.text


def test_a_press_named_like_the_pressers_own_warm_of_another_copy_is_added(film, fake_qbit, opening) -> None:  # noqa: F811
    """Was 409 on #512 r3: the presser's own warm (another hash, the same name, at rest in ``.cs-warm``) took the name
    from the presser's own paste. Now added."""
    client = film.client
    _layer(client)
    release = _top(client)
    digest = release["magnet_url"].lower().split("btih:")[1][:40]
    client.get(URL, params=PLAY)
    assert wait_until(lambda: digest in opening.warms, 5)
    _named(opening, digest, fake_qbit.name)
    # Play on another copy of the same name (a press of a result: its name is checked for every account)
    other = {**release, "magnet_url": f"magnet:?xt=urn:btih:{'cd' * 20}&dn={fake_qbit.name}", "torrent_url": None,
             "title": "Another copy"}
    r = _post_press(client, other)
    assert r.status_code == 201, r.text
    assert digest in opening.warms, "the presser's own warm is untouched (its lease ends it)"
