"""Round-5 security review (docs/SECURITY.md, "Round 5"): what a member learns of other people's downloads, the
resume route's answers, and how much disk a title page's warm-up may read."""

from __future__ import annotations

import asyncio
import time

from app import warmup
from app.entertainment import Title
from app.routers.torrents import opaque_id
from app.watch import member_view
from tests.test_accounts import create, member

RELEASE = "Some.Film.2021.1080p.WEB-DL.x264-GRP"
THEIRS = "d" * 40


def _downloading(fake_qbit, digest: str = THEIRS, name: str = RELEASE, progress: float = 0.4) -> None:
    fake_qbit.torrents[digest] = {"hash": digest, "name": name, "state": "downloading", "progress": progress,
                                  "size": 2**30, "num_seeds": 5, "dlspeed": 1000, "added_on": int(time.time()),
                                  "save_path": "/downloads", "content_path": f"/downloads/{name}"}


def test_a_members_media_list_leaves_out_files_still_downloading(authed, media_root, fake_qbit):
    folder = media_root / RELEASE
    folder.mkdir()
    (folder / f"{RELEASE}.mkv").write_bytes(b"\x1a\x45\xdf\xa3" + b"\0" * 2000)
    state = authed.app.state.cs
    state.indexer.scan()
    _downloading(fake_qbit)
    create(authed)
    rowan = member(authed)

    def paths(client, **params):
        body = client.get("/api/media", params={"page_size": 100, **params}).json()
        return {i["rel_path"] for i in body["items"]}, body["total"]

    mine, total = paths(rowan)
    assert not any(RELEASE in p for p in mine), "someone's download in progress, with its release path"
    assert total == len(mine) and "Films/Sita Sings the Blues/Sita.Sings.the.Blues.mp4" in mine
    assert paths(rowan, q="WEB-DL")[1] == 0, "not found by searching for it either"
    admin, _ = paths(authed)
    assert f"{RELEASE}/{RELEASE}.mkv" in admin, "the administrator still sees everything"
    # Finished: it is a library file like any other.
    fake_qbit.torrents[THEIRS].update(progress=1.0, state="uploading")
    state.qbit._read_cache.clear()  # type: ignore[attr-defined]  # its one-second read cache
    assert f"{RELEASE}/{RELEASE}.mkv" in paths(rowan)[0]


def _title() -> Title:
    return Title(id="tt8100006", kind="series", title="Crown of Embers", year="2011–2019")


def _media(media_id: int, rel: str) -> dict:
    return {"id": media_id, "title": rel.rsplit("/", 1)[-1], "rel_path": rel, "kind": "video", "mime": "video/x-matroska",
            "size": 1, "mtime": 1.0, "has_poster": False, "browser_playable": False}


def test_a_members_stream_names_the_files_by_the_catalog_not_the_release_path():
    pack = "Crown.of.Embers.S02.1080p.BluRay.x264-GRP"
    current = _media(7, f"{pack}/Crown.of.Embers.S02E03.mkv")
    stream = {"media": current, "ready": True, "fraction": 0.1,
              "episodes": [{"season": 2, "episode": 1, "media": _media(5, f"{pack}/Crown.of.Embers.S02E01.mkv"),
                            "ready": True},
                           {"season": 2, "episode": 2, "ready": False},
                           {"season": 2, "episode": 3, "media": current, "ready": True}]}
    d = {"hash": THEIRS, "name": pack, "seeds": 9, "added_by": "admin", "season": 2, "seasons": [2], "episodes": [],
         "stream": stream}
    member_view(d, _title(), "rowan", set(), [])
    text = repr(d)
    assert "BluRay" not in text and "S02E0" not in text and pack not in text
    assert d["stream"]["media"]["rel_path"] == d["stream"]["media"]["title"] == "Crown of Embers · S2 · E3"
    names = [e.get("media", {}).get("title") for e in d["stream"]["episodes"]]
    assert names == ["Crown of Embers · S2 · E1", None, "Crown of Embers · S2 · E3"]
    assert d["stream"]["media"]["id"] == 7 and d["stream"]["episodes"][0]["media"]["id"] == 5  # Play still works
    assert current["rel_path"].endswith("S02E03.mkv"), "the shared dict is copied, not changed under others"


def test_resume_answers_the_same_404_for_absent_and_not_yours(authed, fake_qbit):
    create(authed)
    rowan = member(authed)
    digest = "e" * 40
    fake_qbit.torrents[digest] = {"hash": digest, "name": "x", "state": "uploading", "progress": 1.0,
                                  "save_path": "/downloads", "content_path": "/downloads/x"}
    finished_not_yours = rowan.post(f"/api/torrents/{digest}/resume")
    absent = rowan.post(f"/api/torrents/{'f' * 40}/resume")
    absent_opaque = rowan.post(f"/api/torrents/{opaque_id('f' * 40)}/resume")
    finished_opaque = rowan.post(f"/api/torrents/{opaque_id(digest)}/resume")
    answers = {(r.status_code, r.json()["detail"]) for r in (finished_not_yours, absent, absent_opaque, finished_opaque)}
    assert len(answers) == 1 and next(iter(answers))[0] == 404, answers


def test_warm_reads_a_file_once_per_ttl_whatever_the_resume_point(tmp_path, monkeypatch):
    reads = []
    monkeypatch.setattr(warmup, "_read_ends", lambda path, fraction=0.0: reads.append((path.name, fraction)))
    monkeypatch.setattr(warmup, "_warmed", {})
    film = tmp_path / "film.mkv"
    film.write_bytes(b"\0" * 64)

    async def run():
        for i in range(20):  # a resume point per request: was one 36 MB read each
            await warmup.warm_file(film, 0.1 + i * 0.01)
        await warmup.warm_file(film)

    asyncio.run(run())
    assert reads == [("film.mkv", 0.1)]


def test_warm_drops_requests_while_others_wait_their_turn(tmp_path, monkeypatch):
    started, release = [], asyncio.Event()

    async def slow_run(func, path, *args):
        started.append(path.name)
        await release.wait()

    monkeypatch.setattr(warmup.jobs, "run", slow_run)
    monkeypatch.setattr(warmup, "_warmed", {})
    files = []
    for i in range(10):
        f = tmp_path / f"f{i}.mkv"
        f.write_bytes(b"\0")
        files.append(f)

    async def run():
        tasks = [asyncio.create_task(warmup.warm_file(f)) for f in files]
        await asyncio.sleep(0.05)
        release.set()
        await asyncio.gather(*tasks)

    asyncio.run(run())
    # One reads while WARM_QUEUE wait; the rest of a sweep over media ids is dropped (and may be warmed later).
    assert len(started) == 1 + warmup.WARM_QUEUE < len(files)
    assert str(files[-1]) not in warmup._warmed, "a dropped warm is not remembered as done"
