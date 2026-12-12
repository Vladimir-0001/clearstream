"""Day 37 follow-ups to #510 (the desk's r2 review; docs/GET-AND-PLAY.md "Day 37", docs/SECURITY.md "Day 37 narrowing").

1. Reverted in round 2 (the desk's review of #512, MAJOR): r1 let another account's greedy warm "at rest" in its own
   ``.cs-warm`` folder take no name in the save path; during its adoption's ``setLocation`` window that let two copies
   land in one folder. Every listed name counts again (a rare 409 is the safe side). Round 3 (the desk's review of r2,
   MUST): r2's tests used untagged rows; a real warm is tagged ``cs-warm`` and in no list (``hidden_tag``), so it
   counted nowhere; r3 counted every warm. Round 4 (the desk's security review of r3, Major 1): a warm at rest in its
   own ``.cs-warm`` folder counts for no one again (a 409 over it told what another account had open); an adoption
   moving or moved into the save path still counts, and one whose move is sent but not started is in the placement
   record (``torrents.placed``; test_d37_r4_placement.py).
2. ``guard_metadata`` now refuses a member magnet whose files, once named, include a ``.fuse_hidden<hex>`` look-alike
   (the doc said so; the code only ran ``shares_files``).
3. Nested look-alikes (a dropped format character) and a v2-only file tree's deeper elements are refused on upload.
4. Pre-existing: a source's .torrent (``_files_hit``, the disk only) named like a listed download with no files yet was
   added beside it; qBittorrent's list now refuses it.
"""

from __future__ import annotations

import pytest

from app.routers import torrents
from tests.conftest import bencode
from tests.test_d18_security import MEMBERS, _magnet, pack  # noqa: F401 - pack: a fixture
from tests.test_d19_security import _upload
from tests.test_d28_taken_name import (  # noqa: F401 - home: a fixture
    _redirect,
    _spy_deletes,
    _torrent_press,
    _until,
    home,
)
from tests.test_watch_member_view import _put

NAME = "Some.Film.2024.1080p.WEB-DL-GRP"


# ---- 1. another account's adopted warm takes its name; one at rest doesn't (round 4)


def _warm_row(fake_qbit, digest: str, name: str, state: str = "stoppedDL", where: str = "/downloads/.cs-warm/7") -> None:
    """Another account's warm as qBittorrent lists it: tagged ``cs-warm`` (round 3: r2's rows weren't, so they were
    listed; a real warm is hidden from ``torrents()``)."""
    _put(fake_qbit, digest, name, state=state)
    fake_qbit.torrents[digest].update(save_path=where, content_path=f"{where}/{name}", tags="cs-warm")


def test_a_press_named_like_another_accounts_warm_whose_move_is_outstanding_is_refused(pack, fake_qbit) -> None:  # noqa: F811
    """Was 201 on #512 r1: a warm whose adoption already passed its check and sent ``setLocation`` still reads at
    rest in ``.cs-warm/7/`` until qBittorrent starts the move. The press landed in the save path, the warm's move
    landed on it, and qBittorrent takes same-named files as its own: a later delete with files removes the other
    copy's data (day 28). Round 4: the adoption placed it under the placement lock and recorded it before its
    ``setLocation`` (``torrents.placed``), so its name is taken until a list shows the move."""
    _warm_row(fake_qbit, "e" * 40, NAME)
    torrents.placed(pack["state"], "e" * 40, {NAME})
    r = _magnet(pack["member"], MEMBERS, NAME)
    assert r.status_code == 409, r.text


def test_a_press_named_like_another_accounts_warm_at_rest_is_added(pack, fake_qbit) -> None:  # noqa: F811
    """Was 409 on #512 r3 (the desk's security review, Major 1): the warm rests in its own ``.cs-warm/7`` folder, so
    the press shares no folder with it, and the 409 told a member what another account had open (SECURITY.md rule
    10). Its adoption, if it comes, checks the press's name under the placement lock and is refused then."""
    _warm_row(fake_qbit, "e" * 40, NAME)
    r = _magnet(pack["member"], MEMBERS, NAME)
    assert r.status_code == 201, r.text


def test_a_press_named_like_a_warm_being_moved_is_refused(pack, fake_qbit) -> None:  # noqa: F811
    _warm_row(fake_qbit, "e" * 40, NAME, state="moving")
    assert _magnet(pack["member"], MEMBERS, NAME).status_code == 409


def test_a_press_named_like_a_warm_moved_but_not_yet_untagged_is_refused(pack, fake_qbit) -> None:  # noqa: F811
    """Round 3: the adoption's row stays tagged until its move is done and its limits set; it reads in the save path
    itself then, and r2 (which read ``torrents()`` alone) never saw it."""
    _warm_row(fake_qbit, "e" * 40, NAME, state="stalledDL", where="/downloads")
    assert _magnet(pack["member"], MEMBERS, NAME).status_code == 409


def test_a_press_named_like_a_moving_warm_in_a_folder_of_another_name_is_refused(pack, fake_qbit) -> None:  # noqa: F811
    """Its top folder, not ``.cs-warm``, is the name its move takes (round 4: moving; at rest it counts for no one)."""
    _put(fake_qbit, "e" * 40, "Other.Name", state="moving")
    fake_qbit.torrents["e" * 40].update(save_path="/downloads/.cs-warm/7", content_path=f"/downloads/.cs-warm/7/{NAME}",
                                        tags="cs-warm")
    assert _magnet(pack["member"], MEMBERS, NAME).status_code == 409


def test_guard_an_ordinary_download_of_that_name_still_refuses(pack, fake_qbit) -> None:  # noqa: F811
    _put(fake_qbit, "e" * 40, NAME)
    assert _magnet(pack["member"], MEMBERS, NAME).status_code == 409


# ---- 2. guard_metadata refuses a .fuse_hidden look-alike once the files are named


@pytest.mark.parametrize("element", [".fuse_hidden00ab", ".fuse_hidden\u200e00ab"])
def test_a_member_magnet_whose_metadata_names_a_fuse_hidden_file_is_removed(home, fake_qbit, monkeypatch,  # noqa: F811
                                                                            element) -> None:
    """Was kept: ``shares_files`` found nothing on disk there. Removed with its files kept, as any refused one."""
    rowan, state, listing = home["member"], home["state"], home["listing"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    deleted = _spy_deletes(state, monkeypatch)
    digest = "4" * 40
    r = _torrent_press(rowan, home["answer"], _redirect(f"magnet:?xt=urn:btih:{digest}"))
    assert (r.status_code, r.json()["joined"]) == (201, False)
    _put(fake_qbit, digest, digest, state="metaDL")
    fake_qbit.torrents[digest].update(name="Own.Pack", content_path="/downloads/Own.Pack", state="downloading")
    listing[digest] = [{"name": "Own.Pack/e01.mkv", "progress": 0.0}, {"name": f"Own.Pack/{element}", "progress": 0.0}]
    assert _until(lambda: digest not in fake_qbit.torrents), "removed (was kept)"
    assert deleted == [([digest], False)], "files kept"


def test_guard_a_member_magnet_with_ordinary_files_is_kept(home, fake_qbit, monkeypatch) -> None:  # noqa: F811
    rowan, state, listing = home["member"], home["state"], home["listing"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    deleted = _spy_deletes(state, monkeypatch)
    digest = "5" * 40
    before = set(torrents._guarding)
    assert _torrent_press(rowan, home["answer"], _redirect(f"magnet:?xt=urn:btih:{digest}")).status_code == 201
    guard = torrents._guarding - before
    _put(fake_qbit, digest, digest, state="metaDL")
    fake_qbit.torrents[digest].update(name="Own.Pack", content_path="/downloads/Own.Pack", state="downloading")
    listing[digest] = [{"name": "Own.Pack/e01.mkv", "progress": 0.0}, {"name": "Own.Pack/.nfo", "progress": 0.0}]
    assert _until(lambda: all(t.done() for t in guard), 30), "the metadata check finished"
    assert digest in fake_qbit.torrents and deleted == []


# ---- 3. nested look-alikes and v2-only trees on upload


def _post(client, blob: bytes):
    return client.post("/api/torrents/file", files={"file": ("x.torrent", blob, "application/x-bittorrent")},
                       data={"attest_rights": "true"})


def _nested(element: str) -> bytes:
    return bencode({"announce": "http://127.0.0.1:9/announce", "info": {
        "name": "Harmless", "piece length": 262144, "pieces": b"\1" * 20,
        "files": [{"length": 4096, "path": ["Season 01", element, "E01.mkv"]}]}})


def test_an_upload_with_a_deeply_nested_look_alike_element_is_refused(pack) -> None:  # noqa: F811
    """Was 201: r2 compared a nested element as given, and libtorrent drops U+200E. (One level down, the layout
    without a root folder made it a top-level name, which ``_written_names`` already read that way.)"""
    assert _post(pack["member"], _nested(".fuse_hidden\u200e00ab")).status_code == 409


def test_guard_an_upload_with_ordinary_nested_names_is_added(pack) -> None:  # noqa: F811
    assert _post(pack["member"], _nested("Subs")).status_code == 201
    assert _upload(pack["member"], "Harmless2", top="Extras").status_code == 201


def _v2(tree: dict) -> bytes:
    return bencode({"announce": "http://127.0.0.1:9/announce", "info": {
        "name": "V2.Pack", "meta version": 2, "piece length": 16384, "file tree": tree}})


def test_a_v2_only_upload_with_a_deep_fuse_hidden_element_is_refused(pack) -> None:  # noqa: F811
    """Was 201: only a v2-only tree's top-level names were read."""
    leaf = {b"": {b"length": 1024, b"pieces root": b"\1" * 32}}
    blob = _v2({b"V2.Pack": {b"Season 01": {b".fuse_hidden00ab": leaf, b"e01.mkv": leaf}}})
    r = _post(pack["member"], blob)
    assert r.status_code == 409, r.text


def test_guard_a_v2_only_upload_with_ordinary_names_is_added(pack) -> None:  # noqa: F811
    leaf = {b"": {b"length": 1024, b"pieces root": b"\1" * 32}}
    blob = _v2({b"V2.Pack": {b"Season 01": {b"e01.mkv": leaf}}})
    r = _post(pack["member"], blob)
    assert r.status_code == 201, r.text


# ---- 4. a source's .torrent named like a listed download with no files yet


def _one_file(name: str) -> bytes:
    return bencode({"announce": "https://tracker.example/announce", "info": {
        "name": name, "piece length": 16384, "pieces": b"\0" * 20,
        "files": [{"length": 1024, "path": ["e01.mkv"]}]}})


@pytest.mark.parametrize("who", ["admin", "member"])
def test_a_source_torrent_named_like_a_listed_download_without_files_is_refused(home, fake_qbit, who) -> None:  # noqa: F811
    """Was 201 (the file-by-file check reads only the disk): the listed download owns the name."""
    import httpx

    _put(fake_qbit, "e" * 40, "Waiting.Pack.S01-GRP")  # listed, no folder or file yet
    r = _torrent_press(home[who], home["answer"], httpx.Response(200, content=_one_file("Waiting.Pack.S01-GRP")))
    assert r.status_code == 409, r.text


def test_guard_a_source_torrent_with_a_free_name_is_added(home, fake_qbit) -> None:  # noqa: F811
    import httpx

    r = _torrent_press(home["member"], home["answer"], httpx.Response(200, content=_one_file("Free.Pack.S01-GRP")))
    assert r.status_code == 201, r.text
