"""Day 29, owner P0 (docs/GET-AND-PLAY.md "Day 29: the next episode, without stopping").

"you should never have to stop watching and find another copy just because an episode pack has one corrupted file."
The owner's Brannock S1 E2 was not a damaged download: Get & play had cut the season pack down to E1, the pack read 100%,
and E2's file sat in the folder as long as the episode with 1 MB written (the piece it shares with E1's end). The
library counted it (``unfinished_local`` looked at unfinished downloads only), ``/display`` said the next episode was
"ready", and Next played 7 s of it. A pack cut down that way (``watch.parked``: 100%, ``size`` < ``total_size``) now
holds its other files out of the library as an unfinished download does; its finished files stay (``finished_files``).
"""

from __future__ import annotations

from typing import Any

import pytest

from app import display
from app.qbit import QbitError
from tests.test_episodes_library import CH_DIR, CH_FILES, KESTRELYN, _local, _media, net  # noqa: F401 - fixture

pytestmark = pytest.mark.usefixtures("fresh_playback")
EPISODE_BYTES = 300_000_000


@pytest.fixture
def named_afresh():
    """display.describe keeps its answers per (media id, path) for 10 minutes, across tests (as tests/test_d14_server)."""
    display._cache.clear()
    yield
    display._cache.clear()


def _pack(client: Any, fake_qbit: Any, monkeypatch: pytest.MonkeyPatch, wanted: int | None = 1,
          files_fail: bool = False) -> None:
    """qBittorrent lists the Kestrelyn folder as one season pack at 100%: cut down to E0``wanted`` (the others not
    asked, E02 with the piece it shares with E01 written), or whole (``wanted`` None)."""
    state = client.app.state.cs
    save = state.settings.qbit_save_path
    digest = "29" * 20
    picked = [1] if wanted is None else [wanted]
    whole = wanted is None
    fake_qbit.torrents[digest] = {
        # its name matches the show, as a real pack's does: the full availability answer takes its files by folder
        "hash": digest, "name": "Kestrelyn.S01.1080p.BluRay.x264-QFX", "progress": 1.0, "state": "stalledUP",
        "save_path": f"{save}/Kestrelyn",
        "content_path": f"{save}/{CH_DIR}", "size": EPISODE_BYTES * (3 if whole else len(picked)),
        "total_size": EPISODE_BYTES * 3}

    async def files(info_hash: str) -> list[dict[str, Any]]:  # qbit.QbitClient.files's signature
        if files_fail:
            raise QbitError("qBittorrent didn't answer")
        return [{"name": f"Season 1/{name}", "size": EPISODE_BYTES,
                 "progress": 1.0 if whole or n in picked else 0.003 if n == 2 else 0.0,
                 "priority": 1 if whole or n in picked else 0}
                for n, name in enumerate(CH_FILES, 1)]

    monkeypatch.setattr(state.qbit, "files", files)
    state.qbit._read_cache.clear()  # qBittorrent's reads are shared for a second


def _display(client: Any, media_id: int) -> dict[str, Any]:
    return client.get(f"/api/media/{media_id}/display").json()


def test_an_episode_a_pack_was_cut_down_away_from_is_missing_not_ready(net, named_afresh, fake_qbit,  # noqa: F811
                                                                       monkeypatch) -> None:
    client = net.client
    ids = _media(client)
    _pack(client, fake_qbit, monkeypatch)
    body = _display(client, ids[CH_FILES[0]])
    coming = body["next_status"]
    assert (coming["state"], coming["season"], coming["episode"], coming["media_id"]) == ("missing", 1, 2, None), (
        "before: 'ready' with E02's empty file, so Next played 7 s of it")
    assert body["next"] is None, "no file of the show after E01 is on the NAS"
    local = [m["media"]["rel_path"].rsplit("/", 1)[-1] for m in _local(client, KESTRELYN)]
    assert local == [CH_FILES[0]], "the title page offers Get & play for E02 and E03, not their empty files"
    [card] = client.get("/api/library", params={"q": "Kestrelyn"}).json()["items"]
    assert card["downloading"] == [], "nor are they 'downloading': nothing is fetching them"


def test_a_show_the_catalog_doesn_t_know_says_its_unfetched_episode_is_missing(net, named_afresh, fake_qbit,  # noqa: F811
                                                                              media_root, monkeypatch) -> None:
    """Its next episode comes from its files: E02's empty one is named, as missing (words alone in the player), and
    E03 on the NAS is never played in its place."""
    client = net.client
    state = client.app.state.cs
    names = [f"Sandbox Show S01E0{n}.mkv" for n in (1, 2, 3)]
    for name in names:
        path = media_root / "Sandbox Show" / "Season 01" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    state.indexer.scan()
    ids = _media(client)
    save = state.settings.qbit_save_path
    fake_qbit.torrents["29" * 20] = {
        "hash": "29" * 20, "name": "Season 01", "progress": 1.0, "state": "stalledUP", "save_path": f"{save}/Sandbox Show",
        "content_path": f"{save}/Sandbox Show/Season 01", "size": EPISODE_BYTES * 2, "total_size": EPISODE_BYTES * 3}

    async def files(info_hash: str) -> list[dict[str, Any]]:  # qbit.QbitClient.files's signature
        return [{"name": f"Season 01/{name}", "size": EPISODE_BYTES, "progress": 0.0 if n == 2 else 1.0,
                 "priority": 0 if n == 2 else 1} for n, name in enumerate(names, 1)]

    monkeypatch.setattr(state.qbit, "files", files)
    state.qbit._read_cache.clear()
    body = _display(client, ids[names[0]])
    assert (body["next_status"]["state"], body["next_status"]["episode"]) == ("missing", 2)
    assert body["next"]["episode"] == 3, "next is still the next file on the NAS (day 8); the player reads the status"


def test_a_whole_finished_pack_is_still_the_library(net, named_afresh, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Guard: a pack every file of which was asked (``size`` == ``total_size``) is as before."""
    client = net.client
    ids = _media(client)
    _pack(client, fake_qbit, monkeypatch, wanted=None)
    coming = _display(client, ids[CH_FILES[0]])["next_status"]
    assert (coming["state"], coming["media_id"]) == ("ready", ids[CH_FILES[1]])
    assert len(_local(client, KESTRELYN)) == 3


def test_a_cut_down_pack_whose_file_list_doesn_t_come_keeps_its_files(net, named_afresh, fake_qbit,  # noqa: F811
                                                                     monkeypatch) -> None:
    """Guard: qBittorrent not answering its file list never takes a finished episode out of the library (as before)."""
    client = net.client
    ids = _media(client)
    _pack(client, fake_qbit, monkeypatch, files_fail=True)
    assert len(_local(client, KESTRELYN)) == 3
    assert _display(client, ids[CH_FILES[0]])["next_status"]["state"] == "ready"


def test_the_episode_after_one_the_pack_did_fetch_is_still_next(net, named_afresh, fake_qbit,  # noqa: F811
                                                                monkeypatch) -> None:
    """Guard: E02 fetched, E03 not: E01's next is E02, ready; E02's next is E03, missing."""
    client = net.client
    ids = _media(client)
    state = client.app.state.cs
    _pack(client, fake_qbit, monkeypatch, wanted=2)
    fake_qbit.torrents["29" * 20]["size"] = EPISODE_BYTES * 2

    async def files(info_hash: str) -> list[dict[str, Any]]:  # qbit.QbitClient.files's signature
        return [{"name": f"Season 1/{name}", "size": EPISODE_BYTES, "progress": 0.0 if n == 3 else 1.0,
                 "priority": 0 if n == 3 else 1} for n, name in enumerate(CH_FILES, 1)]

    monkeypatch.setattr(state.qbit, "files", files)
    first = _display(client, ids[CH_FILES[0]])["next_status"]
    assert (first["state"], first["episode"], first["media_id"]) == ("ready", 2, ids[CH_FILES[1]])
    second = _display(client, ids[CH_FILES[1]])["next_status"]
    assert (second["state"], second["episode"]) == ("missing", 3)
