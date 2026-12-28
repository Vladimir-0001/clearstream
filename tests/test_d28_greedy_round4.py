"""Day 28, round 4 (GET-AND-PLAY.md "Round 4"), from the greedy re-measure (getplay-d28-greedy/REPORT.md, "Against
the targets"):

1. A season pack's episode is warmed: on its own file, chosen by the press's own rule (``watch.episode_file``), named
   to the engine once it has the pack's file list; the press adopts it and selects that same file.
2. A weak warm (its dwell had, its opening under WEAK_BYTES) is a slow copy already: its own press's answer reads it
   ``held`` at once, so Play starts the next copy at the press. Nobody else's answer does.
3. The adoption's log line says what the warm brought.

The engine is tests/engine_double.py's contract-checked ``OpeningDouble``. Nothing is downloaded."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app import greedy, partial, watch
from app.main import build_state, create_app
from opening_engine.handover import info_hash
from tests.engine_double import TOKEN, OpeningDouble
from tests.engine_swarm import bencode
from tests.helpers import wait_until
from tests.test_accounts import create, member
from tests.test_d27_getplay_speed import _mp4
from tests.test_d27_greedy import GreedyQbit, _press, fake_qbit  # noqa: F401
from tests.test_d28_greedy_engine import _fresh, _layer, _settle
from tests.test_episodes_library import KESTRELYN
from tests.test_episodes_library import net as episodes_net  # noqa: F401 - the shows' fixture

MiB = 1024 * 1024
PIECE = MiB
KEY = ("series", KESTRELYN, 1, 4)  # the library has E01-E03 (tests/test_episodes_library.py): E04 is fetched


def _torrent(name: str, files: list[tuple[str, int]]) -> tuple[bytes, str]:
    """A .torrent (bytes) of these files and its info hash; the piece hashes are made up (nothing is downloaded)."""
    total = sum(size for _p, size in files)
    pieces = b"".join(hashlib.sha1(b"%d" % i, usedforsecurity=False).digest() for i in range(-(-total // PIECE)))
    info: dict[str, Any] = {"name": name, "piece length": PIECE, "pieces": pieces}
    if len(files) == 1:
        info["length"] = files[0][1]
    else:
        info["files"] = [{"length": size, "path": path.split("/")} for path, size in files]
    raw = bencode(info)
    return b"d4:info" + raw + b"e", info_hash(raw)


PACK = [(f"Kestrelyn.S01E0{n}.1080p.WEB-DL.x264-GRP.mkv", 6 * MiB) for n in range(1, 6)]


def _pack_release(digest: str, *, marked: bool = True) -> dict[str, Any]:
    magnet = f"magnet:?xt=urn:btih:{digest}&dn=Kestrelyn.S01.1080p.WEB-DL.x264-GRP"
    return {"title": "Kestrelyn.S01.1080p.WEB-DL.x264-GRP", "provider": "catalog_local_index", "torrent_url": None,
            "magnet_url": watch.mark_episode(magnet, 1, 4) if marked else magnet, "tier": "1080", "seeders": 50,
            "availability": {"level": "good"}, "play_rank": 0, "pack": {"season": 1, "size_bytes": 30 * MiB}}


def _found(release: dict[str, Any]) -> dict[str, Any]:
    return {"complete": True, "choices": [{"recommended": True, "release": release, "alternates": []}]}


@pytest.fixture
def opening() -> OpeningDouble:
    return OpeningDouble()


@pytest.fixture
def make_client(fake_qbit: GreedyQbit, upstream: Any,  # noqa: F811
                opening: OpeningDouble) -> Iterator[Callable[[Any], TestClient]]:
    clients: list[TestClient] = []

    def factory(s: Any) -> TestClient:
        on = s.model_copy(update={"deadline_engine": True, "deadline_engine_token": SecretStr(TOKEN), "greedy": True})
        state = build_state(on, qbit_transport=httpx.MockTransport(fake_qbit.handler),
                            http_transport=httpx.MockTransport(upstream.handler),
                            engine_transport=httpx.MockTransport(opening.handler))
        client = TestClient(create_app(state=state, start_background=False))
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


def _tend(client: Any) -> None:
    layer = _layer(client)
    _fresh(client)
    client.portal.call(layer.tend)
    _settle(layer)


def _offer(client: Any, release: dict[str, Any], key: tuple[Any, ...] = KEY, account: str = "admin") -> None:
    layer = _layer(client)
    client.portal.call(client.app.state.cs.qbit.takes_warms)  # (the engine's health read: warm_file "pick")

    async def offer() -> None:
        layer.offer(account, key, _found(release))

    client.portal.call(offer)
    _settle(layer)


# ------------------------------------------------------------------ 1. a season pack's episode


def test_eligible_takes_a_pack_s_marked_episode_only_when_the_engine_names_warm_files() -> None:
    """Before: a pack was never eligible. Now: a pack choice whose link asks for one episode is, when the engine takes
    pick warms; never an unmarked pack (the whole season), and never without the engine's ``warm_file``."""
    release = _pack_release("ab" * 20)
    assert greedy.eligible(_found(release), packs=True) is release
    assert greedy.eligible(_found(release), packs=False) is None, "an engine without warm_file: no pack warm"
    assert greedy.eligible(_found(_pack_release("ab" * 20, marked=False)), packs=True) is None, "no episode asked"


def test_a_season_pack_s_episode_is_warmed_on_its_file_and_the_press_selects_that_same_file(
        episodes_net, fake_qbit, opening) -> None:  # noqa: F811
    """The re-measure's biggest gap (11 of 11 episode presses had a pack as the top copy). The sheet's Play lookup of
    S01E04 warms the pack as a ``pick`` warm (it fetches nothing yet); once the engine has the pack's file list the
    layer names E04's file (the press's own ``episode_file``); the press adopts it, and its own selection
    (``select_pack_files``) finds that same file the only one wanted, with nothing to change."""
    client = episodes_net.client
    layer = _layer(client)
    torrent, digest = _torrent("Kestrelyn.S01.1080p.WEB-DL.x264-GRP", PACK)
    opening.seed(torrent)
    release = _pack_release(digest)
    _offer(client, release)
    assert digest in opening.warms, f"before: a pack was never warmed ({fake_qbit.actions()['add']} qBittorrent adds)"
    add = next(b for p, b, _a in opening.calls if p == "add")
    assert add["clearstream_warm_file"] == "pick" and opening.warms[digest].file is None
    _tend(client)
    files = opening.files[digest]
    e04 = watch.episode_file(files, 1, 4)
    assert e04 is not None and opening.warms[digest].file == e04["index"] == layer._warms["admin"].file, \
        "the warm's file is the one the press's rule picks"
    pressed = _press(client, release)
    assert pressed["joined"] is False and pressed["info_hash"].lower() == digest
    assert digest not in opening.warms, "adopted"
    wanted = {f["index"] for f in opening.files[digest] if f["priority"]}
    assert wanted == {e04["index"]}, "adopted with only E04's file wanted"
    _fresh(client)
    resp = client.get(f"/api/entertainment/availability/series/{KESTRELYN}", params={"hashes": digest, "plan": "true"})
    assert resp.status_code == 200, resp.text
    assert {f["index"] for f in opening.files[digest] if f["priority"]} == {e04["index"]}, \
        "the press's own selection is the same file: nothing else wanted"
    changed = [b for p, b, _a in opening.calls if p == "filePrio" and b.get("id")]
    assert not changed, f"the press's selection had nothing to change: {changed}"


def test_guard_without_the_engine_s_warm_file_a_pack_is_not_warmed(episodes_net, fake_qbit, opening) -> None:  # noqa: F811
    """Guard (passes before too): an engine from before round 4 (no ``warm_file``) would warm the largest file, the
    wrong episode: no pack warm then, in the engine or in qBittorrent."""
    client = episodes_net.client
    opening.warm_file = None
    torrent, digest = _torrent("Kestrelyn.S01.1080p.WEB-DL.x264-GRP", PACK)
    opening.seed(torrent)
    _offer(client, _pack_release(digest))
    assert not opening.warms and fake_qbit.actions()["add"] == 0


def test_guard_an_episode_already_in_the_library_is_never_warmed(episodes_net) -> None:  # noqa: F811
    """Guard (round 3's rule, for episodes): S01E02 is in the library, S01E04 isn't."""
    from app.routers.entertainment import _in_library

    client = episodes_net.client
    state = client.app.state.cs
    title = client.portal.call(lambda: state.entertainment.detail("series", KESTRELYN, account="admin"))
    assert client.portal.call(_in_library, state, title, 1, 2, "admin") is True
    assert client.portal.call(_in_library, state, title, 1, 4, "admin") is False


# ------------------------------------------------------------------ 2 and 3: a weak warm, the adoption's line


def _film_warm(client: Any, opening: OpeningDouble, share: float) -> tuple[str, dict[str, Any]]:
    """A film's warm in the engine with ``share`` of its pieces in; returns its hash and release."""
    torrent, digest = _torrent("Weak.Film.2024.1080p.WEB-DL.x264-GRP", [("Weak.Film.2024.1080p.mkv", 16 * MiB)])
    opening.seed(torrent)
    release = {"title": "Weak.Film.2024.1080p.WEB-DL.x264-GRP", "provider": "catalog_local_index",
               "torrent_url": None, "magnet_url": f"magnet:?xt=urn:btih:{digest}&dn=Weak.Film", "tier": "1080",
               "seeders": 9, "availability": {"level": "good"}, "play_rank": 0}
    _offer(client, release, key=("movie", "tt0000777", None, None))
    assert digest in opening.warms
    if share:
        opening.advance(digest, share)
    return digest, release


def _held(client: Any, tmp_path: Any, digest: str, username: str) -> bool:
    """The real ``partial.opening`` of the copy's file, as ``username``'s availability answer asks it."""
    path = tmp_path / f"{digest[:8]}.mp4"
    _mp4(path, 16 * MiB)
    state = client.app.state.cs
    gate = partial.gate_for(state)
    gate.warm = lambda pf: None
    pf = partial.PartialFile(digest, 0, path, 16 * MiB, 0, PIECE)
    gate.pieces._cache.clear()
    return bool(client.portal.call(lambda: partial.opening(state, pf, 30.0, username=username))["held"])


def test_a_weak_warm_is_held_in_its_own_press_s_answer_and_nobody_else_s(
        episodes_net, fake_qbit, opening, monkeypatch, tmp_path) -> None:  # noqa: F811
    """The re-measure's weak top copies (0-1.8 MiB after a 30 s dwell): the press adopted them and Play waited 30-45 s
    before starting another copy. Now the adopter's answer reads the copy held at once (Play starts the next copy at
    the press), and only theirs: B's look at the same copy reads the copy's own state (member A/B, one entry per
    account). Before: held only after 30 s of no growth seen from the press."""
    monkeypatch.setattr(greedy, "WEAK_AFTER", 0.0, raising=False)  # (the dwell, without waiting it here)
    client = episodes_net.client
    create(client, "kid")
    kid = member(client, "kid")
    digest, release = _film_warm(client, opening, share=0.0)
    pressed = _press(client, release)
    assert pressed["info_hash"].lower() == digest
    assert _held(client, tmp_path, digest, "admin") is True, "the adopter's press: a slow copy at once"
    assert _held(client, tmp_path, digest, "kid") is False, "anyone else: the copy's own state"
    assert _held(kid, tmp_path, digest, "kid") is False


def test_guard_a_warm_with_its_opening_in_is_never_called_weak(episodes_net, fake_qbit, opening,  # noqa: F811
                                                              monkeypatch, tmp_path) -> None:
    """Guard: half the film in (8 MiB): not weak, not held."""
    monkeypatch.setattr(greedy, "WEAK_AFTER", 0.0, raising=False)
    client = episodes_net.client
    digest, release = _film_warm(client, opening, share=0.5)
    _press(client, release)
    assert _held(client, tmp_path, digest, "admin") is False


def test_the_adoption_s_line_says_what_the_warm_brought(episodes_net, fake_qbit, opening, caplog) -> None:  # noqa: F811
    """The re-measure team's wish: bytes warmed at adoption, in the app's own line (before: only its age)."""
    client = episodes_net.client
    digest, release = _film_warm(client, opening, share=0.25)
    with caplog.at_level(logging.INFO, logger="clearstream.greedy"):
        _press(client, release)
    line = next(r for r in caplog.records if r.getMessage() == "greedy warm adopted")
    assert line.head_bytes == 4 * MiB and line.disk_bytes == 4 * MiB and line.weak is False, vars(line)
    assert wait_until(lambda: digest not in opening.warms, 5)
