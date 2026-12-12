"""Day 37, the 409 team: an empty folder left by a deleted download never blocks a press.

Today's re-measure (2026-12-09 08:45Z) pressed a pack episode whose top copy was refused with 409 "Files with these
names are already in the downloads folder"; Play fell to a slow 720p copy and was ready at 29.9 s instead of ~6 s. In
the way: an EMPTY folder at the copy's name (no file at any depth), left at 2026-12-08 23:28:07Z by the baseline's
cancel of the same copy. The downloads disk is NTFS through FUSE (ntfs-3g, ``fuseblk``): a file deleted while it is
still open (Play's reader, the encoder) is renamed to ``.fuse_hidden<hex>`` in the same folder until it is closed, so
the engine's delete failed its last step (``torrent_delete_failed_alert error="Directory not empty"``, 08:34:37 and
08:41:06 today, each leaving one empty folder). Family cancels leave them too (one from 2026-12-06).

``_names_land`` counted any existing name as taken. Now a real folder holding nothing qBittorrent could take as a
torrent's own (only folders, and FUSE's hidden copies of already-deleted files) is not in the way. Anything else
there still refuses: a file, a symlink, a folder that is itself a symlink, anything it can't read.
"""

from __future__ import annotations

import os
import socket

import pytest

from app.routers import torrents
from tests.test_d18_security import EPISODES, MEMBERS, REFUSED, _magnet, pack  # noqa: F401 - pack: a fixture
from tests.test_d18_security import PACK as ADMIN_PACK
from tests.test_d19_security import _upload
from tests.test_d28_taken_name import _magnet_press, _removed_keeping_files, home  # noqa: F401 - home: a fixture
from tests.test_watch_member_view import _put

PACK = "Some.Show.S01.1080p.WEB-DL-GRP"  # the copy's folder (a season pack)
DIGEST = "c8" * 20


def _press_cancel_leave_empty(home, fake_qbit, media_root):  # noqa: F811
    """The same copy pressed, then cancelled with its files while they were still read: its folder stays, empty."""
    magnet = f"magnet:?xt=urn:btih:{DIGEST}&dn={PACK}"
    assert _magnet_press(home["member"], magnet).status_code == 201
    (media_root / PACK).mkdir()
    _removed_keeping_files(fake_qbit, DIGEST)  # out of qBittorrent and the engine; only the empty folder is left
    return magnet


@pytest.mark.parametrize("who", ["member", "admin"])
def test_an_empty_folder_left_by_a_cancel_never_refuses_the_same_copy(home, fake_qbit, media_root, who) -> None:  # noqa: F811
    """Was 409 (the press fell to a worse copy): the folder exists, so ``_names_land`` said taken."""
    magnet = _press_cancel_leave_empty(home, fake_qbit, media_root)
    added = len(fake_qbit.added)
    again = _magnet_press(home[who], magnet)
    assert (again.status_code, again.json().get("joined")) == (201, False), f"was 409: {again.text}"
    assert len(fake_qbit.added) == added + 1


def test_empty_subfolders_and_fuse_hidden_copies_are_not_in_the_way(home, fake_qbit, media_root) -> None:  # noqa: F811
    """A pack's empty "Season 01/" and a deleted-while-open file's ``.fuse_hidden<hex>`` (gone when its reader closes):
    nothing a torrent's file could land on."""
    magnet = _press_cancel_leave_empty(home, fake_qbit, media_root)
    (media_root / PACK / "Season 01" / "Extras").mkdir(parents=True)
    (media_root / PACK / "Season 01" / ".fuse_hidden000012ab00000003").write_bytes(b"\0" * 64)
    again = _magnet_press(home["member"], magnet)
    assert again.status_code == 201, f"was 409: {again.text}"


@pytest.mark.parametrize("what", ["file", "deep file", "symlink", "dangling symlink", "symlinked folder",
                                  "folder link inside", "hidden-like name", "fuse_hidden symlink", "fuse_hidden fifo",
                                  "fuse_hidden socket"])
def test_a_folder_holding_anything_else_still_refuses(home, fake_qbit, media_root, tmp_path, monkeypatch,  # noqa: F811
                                                      what) -> None:
    """Guard (PT-1/60/62, day 28): only a provably empty tree passes; a file anywhere, any symlink, a folder that is a
    link, a dot-file that isn't FUSE's hidden-copy name, or a ``.fuse_hidden`` name that is a symlink: refused as
    before."""
    magnet = _press_cancel_leave_empty(home, fake_qbit, media_root)
    folder = media_root / PACK
    outside = tmp_path / "outside"
    outside.mkdir()
    if what == "file":
        (folder / f"{PACK}.E01.mkv").write_bytes(b"\0" * 64)
    elif what == "deep file":
        (folder / "Season 01").mkdir()
        (folder / "Season 01" / "e01.mkv").write_bytes(b"\0" * 64)
    elif what == "symlink":
        os.symlink(outside, folder / "e01.mkv")
    elif what == "dangling symlink":
        os.symlink(tmp_path / "nothing", folder / "e01.mkv")
    elif what == "symlinked folder":
        folder.rmdir()
        os.symlink(outside, folder)  # empty where it points, but a link: never followed
    elif what == "folder link inside":
        os.symlink(outside, folder / "Season 01")
    elif what == "hidden-like name":
        (folder / ".fuse_hidden_notes").write_bytes(b"\0" * 64)
    elif what == "fuse_hidden symlink":
        os.symlink(outside / "film.mkv", folder / ".fuse_hidden0000beef")
    elif what == "fuse_hidden fifo":  # round 2 (the desk's minor): only a regular file is FUSE's hidden copy
        os.mkfifo(folder / ".fuse_hidden0000beef")
    elif what == "fuse_hidden socket":
        monkeypatch.chdir(folder)  # (relative: a socket path is at most 107 bytes)
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(".fuse_hidden0000beef")
    again = _magnet_press(home["member"], magnet)
    assert (again.status_code, again.json().get("detail")) == (409, REFUSED), f"was {again.status_code}"


def test_an_empty_folder_another_download_still_holds_is_refused(home, fake_qbit, media_root) -> None:  # noqa: F811
    """Guard (PT-60): another download still waiting for its details owns that folder though nothing is in it yet:
    qBittorrent's list (``_taken_by_others``) still refuses the press."""
    magnet = _press_cancel_leave_empty(home, fake_qbit, media_root)
    _put(fake_qbit, "e" * 40, PACK)  # someone's copy of that name, listed, no files yet
    again = _magnet_press(home["member"], magnet)
    assert (again.status_code, again.json().get("detail")) == (409, REFUSED)


def test_a_folder_too_big_to_read_is_never_vacant(home, media_root, monkeypatch) -> None:  # noqa: F811
    """A tree of more than VACANT_WALK entries is not read to the end: not provably empty, so taken."""
    monkeypatch.setattr(torrents, "VACANT_WALK", 3)
    for i in range(5):
        (media_root / PACK / str(i)).mkdir(parents=True)
    assert torrents._names_land(home["state"], {PACK}, vacant_ok=True)
    monkeypatch.setattr(torrents, "VACANT_WALK", 10)
    assert not torrents._names_land(home["state"], {PACK}, vacant_ok=True)
    assert torrents._names_land(home["state"], {PACK}), "only a caller that read qBittorrent's list passes it over"


# ---- round 2 (the desk's security review of r1): every member add path reads qBittorrent's list first


def _emptied(pack, media_root):  # noqa: F811
    """The administrator's pack still listed in qBittorrent, its episode files gone: only its folder is left."""
    for rel in EPISODES:
        (media_root / rel).unlink()
    assert not any((media_root / ADMIN_PACK).iterdir())


def test_r2_a_member_upload_over_a_listed_downloads_empty_folder_is_refused(pack, fake_qbit, media_root) -> None:  # noqa: F811
    """The desk's probe (MAJOR): r1 answered 201 and the torrent reached qBittorrent, so the member's delete with files
    could remove the administrator's (PT-1/PT-60). The upload path never read qBittorrent's list."""
    _emptied(pack, media_root)
    added = len(fake_qbit.added)
    r = _upload(pack["member"], ADMIN_PACK)
    assert (r.status_code, r.json().get("detail")) == (409, REFUSED), "was 201 on r1"
    assert len(fake_qbit.added) == added


def test_r2_a_member_upload_named_like_a_listed_download_with_no_folder_is_refused(pack, fake_qbit, media_root) -> None:  # noqa: F811
    """The older gap the desk named (base too): a listed download with no folder yet (magnet, no metadata) owns the
    name, as the magnet path already said."""
    _put(fake_qbit, "e" * 40, "Another.Pack.S02.1080p-GRP")
    r = _upload(pack["member"], "Another.Pack.S02.1080p-GRP")
    assert (r.status_code, r.json().get("detail")) == (409, REFUSED), "was 201 on the base and r1"


def test_r2_a_member_upload_over_an_unlisted_empty_folder_heals(pack, fake_qbit, media_root) -> None:  # noqa: F811
    """The day's heal holds for uploads: an empty leftover folder nobody's download lists is not in the way."""
    (media_root / "Left.Over.S01.1080p-GRP" / "Season 01").mkdir(parents=True)
    added = len(fake_qbit.added)
    assert _upload(pack["member"], "Left.Over.S01.1080p-GRP").status_code == 201
    assert len(fake_qbit.added) == added + 1


def test_r2_an_empty_folder_counts_as_taken_when_qbittorrents_list_cant_be_read(
        pack, fake_qbit, media_root, monkeypatch) -> None:  # noqa: F811
    """Fails closed: without the list, nothing proves no download owns the folder."""
    (media_root / "Left.Over.S01.1080p-GRP").mkdir()

    async def unknown(state, info_hash):
        return None

    monkeypatch.setattr(torrents, "_taken_by_others", unknown)
    assert _upload(pack["member"], "Left.Over.S01.1080p-GRP").status_code == 409


@pytest.mark.parametrize("where", ["name", "nested file", "magnet dn"])
def test_r2_a_torrent_naming_a_fuse_hidden_element_is_refused(pack, fake_qbit, media_root, where) -> None:  # noqa: F811
    """The desk's minor: a torrent-written ``.fuse_hidden<hex>`` left in a folder would make it read as an empty
    leftover, and a later torrent naming that path would take the file as its own. Such names are never added."""
    rowan = pack["member"]
    if where == "name":
        r = _upload(rowan, ".fuse_hidden00000001")
    elif where == "nested file":
        r = _upload(rowan, "Harmless", top=".fuse_hidden0000beef")
    else:
        r = _magnet(rowan, MEMBERS, ".fuse_hidden00000001")
    assert r.status_code == 409, r.text
