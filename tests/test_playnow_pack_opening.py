"""An episode out of a season pack needs the same opening as a single file (round 5b, docs/PLAY-NOW.md).

Round 5's streaming threshold (``partial.opening``) lowers the opening from 24 MB to about 15 s of the film once a
warm-up probe has read the header, and only while the download keeps up. ``watch.file_stream``, which streams one
episode of a pack, read the plain readiness without the download speed or the probe, so every pack episode still
waited for 24 MB (at production's median 3.1 MB/s, about 5 s more for a 1080p episode)."""

from __future__ import annotations

import time

from app import partial
from tests.test_local_index import net  # noqa: F401 - the local-index fixture
from tests.test_watch_pack_episode import (  # noqa: F401 - the show fixture
    AVAILABILITY,
    PACK,
    RELEASES,
    _files,
    _fresh,
    _pack_choice,
    _torrent,
    fake_qbit,
    show,
)


def test_a_pack_episode_streams_with_the_lowered_opening_and_says_how_much_it_needs(
        show, fake_qbit, media_root, monkeypatch) -> None:  # noqa: F811
    asked: list[float | None] = []

    async def opening(state, pf, speed=None, *, focus=False, username=None, peers=None, seeds=None, carried=None):
        asked.append(speed)
        return {"ready": True, "head_fraction": 0.004, "head_bytes": 9 * 2**20, "need_bytes": 9 * 2**20,
                "index_ready": True, "probe_ready": True}

    monkeypatch.setattr(partial, "opening", opening)
    client = show.client
    release = _pack_choice(client.get(RELEASES, params={"season": 2, "episode": 3, "wait": 5}).json())
    digest = release["key"]
    client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "attest_rights": True})
    _torrent(fake_qbit, digest, state="downloading", added=time.time())
    fake_qbit.torrents[digest]["dlspeed"] = 3_100_000
    fake_qbit.files[digest] = _files(["Crown.of.Embers.S02E01.mkv", "Crown.of.Embers.S02E03.mkv"])
    (media_root / PACK).mkdir()
    (media_root / PACK / "Crown.of.Embers.S02E03.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 2996)
    _fresh(client)
    row = client.get(AVAILABILITY, params={"hashes": digest}).json()["downloads"][0]
    assert row["episodes"] == [3] and row["stream"]["media"]["rel_path"].endswith("S02E03.mkv")
    assert asked and asked[-1] == 3_100_000  # asked with the torrent's speed, like a single file
    assert row["stream"]["ready"] is True and row["stream"]["need_bytes"] == 9 * 2**20
