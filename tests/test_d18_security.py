"""Day 18, security team: pentest cycle 18, PT-60 (docs/SECURITY.md "Day 18: pentest cycle 18").

A member pasted a magnet whose name (``dn=``, before its metadata) was another account's season-pack folder still
downloading. It was added (201, ``joined: false``; the .torrent upload of the same name was already refused with 409),
qBittorrent showed it in that folder, and the per-id media check counted it as a "holder" of every episode still
coming there: episodes 2 and 3 answered 200 to the member (the file, an HLS session, a byte range of a file with
nothing on disk, its display), and a resume point saved on episode 2 kept it open after the member cancelled.

Now: (a) a member's magnet whose name lands on something in the downloads folder or on another download is refused
with the upload's 409, and once its metadata names its files ``guard_metadata`` removes one that lands on someone
else's (files kept); (b) a download opens a file to its account only when qBittorrent's file list for it names the
file, never by its folder alone; (c) so no resume point can be saved through such a download, and none keeps it open.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from app.qbit import QbitRequestError
from app.routers import torrents
from tests.conftest import bencode
from tests.helpers import admin_search
from tests.test_accounts import create, member
from tests.test_watch_member_view import _put

PACK = "Sandbox.Seeded.Show.S01.1080p.WEB-DL.x264-SBX"  # the administrator's pack, as in the pentest
ADMINS, MEMBERS = "a" * 40, "b" * 40
EPISODES = [f"{PACK}/Sandbox.Seeded.Show.S01E0{n}.1080p.WEB-DL.x264-SBX.mp4" for n in (1, 2, 3)]
REFUSED = "Files with these names are already in the downloads folder. Only an administrator can add a torrent over them."


@pytest.fixture
def pack(authed, media_root, fake_qbit, monkeypatch) -> dict[str, Any]:
    """The administrator's pack, episode 1 done, 2 at 40 %, 3 at 0 %; a member signed in; qBittorrent's per-download
    file lists in ``listing`` (a magnet without metadata lists none)."""
    create(authed)
    rowan = member(authed)
    magnet = f"magnet:?xt=urn:btih:{ADMINS}&dn={PACK}"
    assert authed.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).status_code == 201
    (media_root / PACK).mkdir()
    for rel in EPISODES:
        (media_root / rel).write_bytes(b"\0\0\0\x18ftypmp42" + b"\0" * 2048)
    _put(fake_qbit, ADMINS, PACK)
    listing: dict[str, list[dict[str, Any]]] = {
        ADMINS: [{"name": rel, "progress": p} for rel, p in zip(EPISODES, (1.0, 0.4, 0.0), strict=True)]}
    state = authed.app.state.cs

    async def files(info_hash: str) -> list[dict[str, Any]]:
        if info_hash not in listing:
            raise QbitRequestError("endpoint not found: /api/v2/torrents/files")  # qBittorrent: 404 for no such hash
        return listing[info_hash]

    monkeypatch.setattr(state.qbit, "files", files)
    state.indexer.scan()
    with state.db.connect() as conn:
        ids = [int(conn.execute("SELECT id FROM media WHERE rel_path = ?", (rel,)).fetchone()[0]) for rel in EPISODES]
    return {"member": rowan, "admin": authed, "ids": ids, "listing": listing, "state": state}


def _fresh(state) -> None:
    state.qbit._read_cache.clear()
    state.__dict__.pop("_files_cache", None)
    state.__dict__.pop("_finished_cache", None)
    state.__dict__.pop("_finished_media", None)


def _reach(client, media_id: int) -> dict[str, int]:
    hls = client.get(f"/api/media/{media_id}/hls", params={"start": 0})
    if hls.status_code == 200:
        client.delete(f"/api/media/hls/{hls.json()['session']}")
    return {"media": client.get(f"/api/media/{media_id}").status_code, "hls": hls.status_code,
            "stream": client.get(f"/api/media/{media_id}/stream", headers={"Range": "bytes=0-1023"}).status_code,
            "display": client.get(f"/api/media/{media_id}/display").status_code}


SHUT = {"media": 404, "hls": 404, "stream": 404, "display": 404}


def _magnet(client, digest: str, *names: str):
    dn = "".join(f"&dn={n}" for n in names)
    return client.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{digest}{dn}", "attest_rights": True})


def test_pt60_a_members_magnet_named_like_someone_elses_pack_is_refused_as_the_upload_is(pack, fake_qbit, media_root) -> None:
    rowan, state = pack["member"], pack["state"]
    added = len(fake_qbit.added)
    r = _magnet(rowan, MEMBERS, PACK)
    assert (r.status_code, r.json()["detail"]) == (409, REFUSED), "was 201 joined:false"
    # "+" may be a space, and a name with "/" can't be told apart: all refused. (A second dn is no longer a way in: day 32
    # qBittorrent is sent a rebuilt magnet with the first dn only, so only that one is a name; tests/test_d32_cycle32_pentest.)
    (media_root / "Some Show S01").mkdir()
    (media_root / "Some Show S01" / "e01.mp4").write_bytes(b"\0")  # day 37: an empty folder is nothing to land on
    for names in (("Some+Show+S01",), ("Some%20Show%20S01",), (f"{PACK}%2Fx.mp4",), ("..",)):
        assert _magnet(rowan, MEMBERS, *names).status_code == 409, names
    # Another download that has no folder yet (a magnet still fetching its metadata) is a name taken too.
    _put(fake_qbit, "e" * 40, "Not.On.Disk.Yet", state="metaDL")
    _fresh(state)
    assert _magnet(rowan, MEMBERS, "Not.On.Disk.Yet").status_code == 409
    assert len(fake_qbit.added) == added, "nothing reached qBittorrent"
    with state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM submissions WHERE username = 'rowan'").fetchone()[0] == 0
    assert _reach(rowan, pack["ids"][1]) == SHUT
    # The .torrent upload of the pentest's file variant: still 409, as before.
    info = {"name": PACK, "piece length": 262144, "pieces": b"\1" * 20, "files": [{"length": 4096, "path": ["zz-pad.nfo"]}]}
    blob = bencode({"announce": "http://127.0.0.1:9/announce", "info": info})
    up = rowan.post("/api/torrents/file", files={"file": ("pad.torrent", blob, "application/x-bittorrent")},
                      data={"attest_rights": "true"})
    assert (up.status_code, up.json()["detail"]) == (409, REFUSED)


def test_pt60_a_download_in_the_same_folder_opens_nothing_it_doesnt_hold(pack, fake_qbit) -> None:
    """The pentest's state, however it is reached (a magnet added before the fix, one with no dn whose metadata names
    the folder, a restart that dropped the guard): the member's own download sits in the pack's folder."""
    rowan, state, (e1, e2, e3) = pack["member"], pack["state"], pack["ids"]
    assert _magnet(rowan, MEMBERS).status_code == 201  # no dn: nothing to refuse until its metadata
    _put(fake_qbit, MEMBERS, PACK, state="metaDL")
    fake_qbit.torrents[MEMBERS]["progress"] = 0.0
    pack["listing"][MEMBERS] = []  # no metadata yet: it holds no file
    _fresh(state)
    assert _reach(rowan, e2) == SHUT, "was 200 on every route"
    assert _reach(rowan, e3) == SHUT, "was 200, and 206 for a byte range of a file with nothing on disk"
    assert rowan.put(f"/api/playback/{e2}", json={"position": 30, "duration": 100}).status_code == 404, "was 204"
    assert rowan.get(f"/api/media/{e1}").status_code == 200, "a finished episode is a library file, as before"
    # Its metadata names a file of its own in that folder: that file is the member's, the pack's episodes still aren't.
    pack["listing"][MEMBERS] = [{"name": f"{PACK}/zz-pad.nfo", "progress": 0.0}]
    fake_qbit.torrents[MEMBERS]["state"] = "stalledDL"
    _fresh(state)
    assert _reach(rowan, e2) == SHUT and _reach(rowan, e3) == SHUT
    # The member cancels their own add: still nothing open, and no resume point was kept to open it later.
    assert rowan.post(f"/api/torrents/{MEMBERS}/cancel").status_code == 204
    fake_qbit.torrents.pop(MEMBERS, None)
    _fresh(state)
    assert _reach(rowan, e2) == SHUT
    with state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_playback WHERE username = 'rowan'").fetchone()[0] == 0
    # The administrator sees everything throughout.
    seen = _reach(pack["admin"], e2)
    assert seen | {"hls": None} == {"media": 200, "hls": None, "stream": 206, "display": 200}
    assert seen["hls"] != 404, "past the check (the stand-in file has no video for ffprobe)"


def test_pt60_a_list_qbittorrent_cant_give_counts_only_for_a_download_alone_in_its_folder(pack, fake_qbit,
                                                                                          monkeypatch) -> None:
    rowan, state, (_e1, e2, _e3) = pack["member"], pack["state"], pack["ids"]
    assert _magnet(rowan, MEMBERS).status_code == 201
    _put(fake_qbit, MEMBERS, PACK)

    async def unlisted(info_hash: str) -> list[dict[str, Any]]:
        raise QbitRequestError("qBittorrent returned HTTP 500")

    monkeypatch.setattr(state.qbit, "files", unlisted)
    _fresh(state)
    assert rowan.get(f"/api/media/{e2}").status_code == 404, "two downloads share the folder: not the member's"
    del fake_qbit.torrents[ADMINS]  # alone in its folder: as before the fix (nothing else can be holding it)
    _fresh(state)
    assert rowan.get(f"/api/media/{e2}").status_code == 200


def _asked(state, monkeypatch) -> list[str]:
    """Record every download whose file list is asked for (the metadata check asks once it is listed)."""
    asked: list[str] = []
    files = state.qbit.files

    async def spy(info_hash: str) -> list[dict[str, Any]]:
        asked.append(info_hash)
        return await files(info_hash)

    monkeypatch.setattr(state.qbit, "files", spy)
    return asked


def _until(check, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_pt60_once_its_metadata_lands_it_on_someone_elses_files_a_members_magnet_is_removed(pack, fake_qbit,
                                                                                             monkeypatch) -> None:
    rowan, state = pack["member"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    deleted: list[tuple[list[str], bool]] = []
    delete = state.qbit.delete

    async def spy(hashes: list[str], *, delete_files: bool) -> None:
        deleted.append((hashes, delete_files))
        await delete(hashes, delete_files=delete_files)

    monkeypatch.setattr(state.qbit, "delete", spy)
    assert _magnet(rowan, MEMBERS, "Innocent.Name").status_code == 201
    _put(fake_qbit, MEMBERS, "Innocent.Name", state="metaDL")  # listed a moment after the add, no metadata yet
    pack["listing"][MEMBERS] = []
    time.sleep(0.2)
    assert MEMBERS in fake_qbit.torrents, "kept while it has no metadata"
    # Its metadata arrives: its real name is the pack's folder.
    fake_qbit.torrents[MEMBERS].update(name=PACK, content_path=f"/downloads/{PACK}", state="downloading")
    pack["listing"][MEMBERS] = [{"name": f"{PACK}/zz-pad.nfo", "progress": 0.0}]
    assert _until(lambda: MEMBERS not in fake_qbit.torrents), "removed"
    assert deleted == [([MEMBERS], False)], "its files kept: they are the pack's folder"
    assert ADMINS in fake_qbit.torrents

    def refused() -> list[tuple]:  # written just after the removal: a slower CI host (the Jetson) reads it a moment later
        with state.db.connect() as conn:
            return [tuple(r) for r in conn.execute(
                "SELECT username, target, detail FROM audit WHERE action = 'refuse-magnet'")]

    assert _until(lambda: refused() == [("rowan", MEMBERS, REFUSED)]), refused()


def test_a_members_own_magnet_pack_still_plays_resumes_and_hands_off(pack, fake_qbit, media_root, monkeypatch) -> None:
    """Regression for the family's path (Get & play, resume, hand-off) on a member's own pack: their files are in
    their download's file list, so they open; the metadata check keeps a download in a folder of its own."""
    rowan, state = pack["member"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    asked = _asked(state, monkeypatch)
    own, digest = "Their.Show.S02.1080p.WEB-DL-GRP", "c" * 40
    before = set(torrents._guarding)
    assert _magnet(rowan, digest, own).status_code == 201
    guard = torrents._guarding - before
    (media_root / own).mkdir()
    rels = [f"{own}/Their.Show.S02E0{n}.mkv" for n in (1, 2)]
    for rel in rels:
        (media_root / rel).write_bytes(b"\x1a\x45\xdf\xa3" + b"\0" * 2048)
    fake_qbit.torrents[digest] = {**{"hash": digest, "name": own, "state": "downloading", "progress": 0.3,
                                     "size": 2**30, "num_seeds": 9, "dlspeed": 5000, "added_on": int(time.time()) - 60,
                                     "save_path": "/downloads", "content_path": f"/downloads/{own}"}}
    pack["listing"][digest] = [{"name": rels[0], "progress": 0.6}, {"name": rels[1], "progress": 0.0}]
    state.indexer.scan()
    with state.db.connect() as conn:
        e1, e2 = (int(conn.execute("SELECT id FROM media WHERE rel_path = ?", (r,)).fetchone()[0]) for r in rels)
    _fresh(state)
    assert rowan.get(f"/api/media/{e1}/stream", headers={"Range": "bytes=0-3"}).status_code == 206
    assert rowan.get(f"/api/media/{e2}").status_code == 200
    assert rowan.put(f"/api/playback/{e1}", json={"position": 600, "duration": 2400}).status_code == 204
    laptop = member(pack["admin"])  # the same account on another screen
    assert laptop.get(f"/api/playback/{e1}").json()["position"] == 600
    assert laptop.get(f"/api/media/{e1}/stream", headers={"Range": "bytes=0-3"}).status_code == 206
    # The metadata check ran (it asked for the file list and finished, however loaded the host), and kept a download
    # in a folder of its own.
    assert _until(lambda: all(t.done() for t in guard), 30), "the metadata check finished"
    assert digest in asked, "it read the file list"
    assert digest in fake_qbit.torrents
    with state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit WHERE action = 'refuse-magnet'").fetchone()[0] == 0
    # The administrator may still add over anything (as with an upload).
    assert _magnet(pack["admin"], "f" * 40, PACK).status_code == 201


# ----- Day-18 review fixes (docs/SECURITY.md "Day 18: review fixes")

FILM = "Family.Film.2024.1080p.WEB-DL-GRP"
FILMS = "d" * 40


def _catalog(admin) -> None:
    body = {"id": "catalog_fam", "name": "Family list", "magnets": [f"magnet:?xt=urn:btih:{FILMS}&dn={FILM}"]}
    assert admin.put("/api/catalogs", json=body).status_code == 204


def _from_result(client, magnet: str):
    return client.post("/api/torrents/from-result",
                       json={"provider": "catalog_fam", "magnet_url": magnet, "title": "x", "attest_rights": True})


def _spy_deletes(state, monkeypatch) -> list[tuple[list[str], bool]]:
    deleted: list[tuple[list[str], bool]] = []
    delete = state.qbit.delete

    async def spy(hashes: list[str], *, delete_files: bool) -> None:
        deleted.append((hashes, delete_files))
        await delete(hashes, delete_files=delete_files)

    monkeypatch.setattr(state.qbit, "delete", spy)
    return deleted


def test_review_a_members_from_result_magnet_is_checked_as_a_pasted_one(pack, fake_qbit, monkeypatch) -> None:
    """Review finding 1: ``/from-result`` takes the magnet the client sends. A member's crafted one named like the
    administrator's pack (or named by its metadata only) was added unchecked: qBittorrent would check, then write the
    member's pieces over the pack's files, the overwrite PT-1's upload refusal exists to stop."""
    rowan, admin, state = pack["member"], pack["admin"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    deleted = _spy_deletes(state, monkeypatch)
    _catalog(admin)
    added = len(fake_qbit.added)
    r = _from_result(rowan, f"magnet:?xt=urn:btih:{MEMBERS}&dn={PACK}")
    assert (r.status_code, r.json()["detail"]) == (409, REFUSED), "was 201 joined:false"
    assert _from_result(rowan, f"magnet:?xt=urn:btih:{MEMBERS}&tr=udp%3A%2F%2Fx%3A1#&dn={PACK}").status_code == 409
    assert len(fake_qbit.added) == added, "nothing reached qBittorrent"
    # Named by its metadata only: added, then removed (files kept) once its metadata lands it in the pack's folder.
    assert _from_result(rowan, f"magnet:?xt=urn:btih:{MEMBERS}").status_code == 201
    _put(fake_qbit, MEMBERS, MEMBERS, state="metaDL")
    pack["listing"][MEMBERS] = []
    fake_qbit.torrents[MEMBERS].update(name=PACK, content_path=f"/downloads/{PACK}", state="downloading")
    pack["listing"][MEMBERS] = [{"name": f"{PACK}/zz-pad.nfo", "progress": 0.0}]
    assert _until(lambda: MEMBERS not in fake_qbit.torrents), "removed"
    assert deleted == [([MEMBERS], False)]

    def refused_by() -> list[str]:  # written just after the removal (the Jetson reads it a moment later)
        with state.db.connect() as conn:
            return [r[0] for r in conn.execute("SELECT username FROM audit WHERE action = 'refuse-magnet'")]

    assert _until(lambda: refused_by()[:1] == ["rowan"]), refused_by()
    # Day 28 (tests/test_d28_taken_name.py): the administrator's from-result is refused by name too; their override
    # is their paste and upload (unchecked, as before).
    assert _from_result(admin, f"magnet:?xt=urn:btih:{'9' * 40}&dn={PACK}").status_code == 409
    assert _magnet(admin, "9" * 40, PACK).status_code == 201


def test_review_get_and_play_from_a_search_result_is_unchanged_for_a_member(pack, fake_qbit, monkeypatch) -> None:
    """Regression for the family's path: a member's Get & play of a search result's magnet starts it (201, at the
    front, recorded as theirs) and the metadata check keeps it in a folder of its own; Get & play of something already
    downloading (the administrator's pack, same name) joins it, never refused."""
    rowan, admin, state = pack["member"], pack["admin"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    asked = _asked(state, monkeypatch)
    _catalog(admin)
    found = admin_search(rowan, {"provider": "catalog_fam", "q": "Family"})
    magnet = found[0]["magnet_url"]
    before, added = set(torrents._guarding), len(fake_qbit.added)
    r = _from_result(rowan, magnet)
    assert (r.status_code, r.json()["joined"], r.json()["info_hash"]) == (201, False, FILMS)
    guard = torrents._guarding - before
    assert len(fake_qbit.added) == added + 1
    _put(fake_qbit, FILMS, FILM)
    pack["listing"][FILMS] = [{"name": f"{FILM}/{FILM}.mkv", "progress": 0.1}]
    assert _until(lambda: all(t.done() for t in guard), 30), "the metadata check finished"
    assert FILMS in asked and FILMS in fake_qbit.torrents, "kept: a folder of its own"
    with state.db.connect() as conn:
        assert conn.execute("SELECT kind FROM submissions WHERE username = 'rowan' AND lower(info_hash) = ?",
                            (FILMS,)).fetchone()[0] == "provider-magnet"
        assert conn.execute("SELECT COUNT(*) FROM audit WHERE action = 'refuse-magnet'").fetchone()[0] == 0
    joined = _from_result(rowan, f"magnet:?xt=urn:btih:{ADMINS}&dn={PACK}")
    assert (joined.status_code, joined.json()["joined"]) == (201, True), "joined, not refused by its name"
    assert len(fake_qbit.added) == added + 1


def test_review_a_dn_or_xt_after_a_hash_sign_is_read_as_qbittorrent_reads_it(pack, fake_qbit) -> None:
    """Review finding 2: libtorrent splits everything after "?" on "&" and knows no fragment, while ``urlsplit``'s
    query stops at "#": a ``dn`` hidden after one skipped the name check, and a second ``xt`` there (or in capitals)
    would be the hash qBittorrent adds (it keeps the last) while the first was checked and recorded."""
    from app.torrentfile import InvalidTorrentError, validate_magnet

    rowan = pack["member"]
    hidden = f"magnet:?xt=urn:btih:{MEMBERS}&tr=udp%3A%2F%2Fx%3A1#&dn={PACK}"
    assert validate_magnet(hidden).name == PACK
    added = len(fake_qbit.added)
    r = rowan.post("/api/torrents/magnet", json={"magnet": hidden, "attest_rights": True})
    assert (r.status_code, r.json()["detail"]) == (409, REFUSED), "was 201: no name seen"
    for spoof in (f"magnet:?xt=urn:btih:{MEMBERS}&tr=udp%3A%2F%2Fx%3A1#&xt=urn:btih:{'7' * 40}",
                  f"magnet:?xt=urn:btih:{MEMBERS}&XT=URN:BTIH:{'7' * 40}"):
        with pytest.raises(InvalidTorrentError):
            validate_magnet(spoof)
        assert rowan.post("/api/torrents/magnet", json={"magnet": spoof, "attest_rights": True}).status_code == 422
    assert len(fake_qbit.added) == added
    # Ordinary magnets read as before: a hybrid (v1 + v2) one, the same hash twice, a "+" in the name.
    hybrid = f"magnet:?xt=urn:btih:{FILMS}&xt=urn:btmh:1220{'e' * 64}&dn=Some+Film"
    assert validate_magnet(hybrid) == validate_magnet(f"magnet:?xt=urn:btih:{FILMS}&dn=Some%20Film&xt=urn:btih:{FILMS}")
    assert validate_magnet(hybrid).name == "Some Film" and validate_magnet(hybrid).info_hash == FILMS


def test_review_the_metadata_check_reads_a_subfolder_layouts_first_folder(pack, fake_qbit, monkeypatch) -> None:
    """Review finding 3: with "Create subfolder" (or a single file in a folder) the content path is "<folder>/<file>";
    the check compared its last part with each file's first folder, never matched, and waited 30 minutes unchecked."""
    rowan, state = pack["member"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    deleted = _spy_deletes(state, monkeypatch)
    assert _magnet(rowan, MEMBERS).status_code == 201
    _put(fake_qbit, MEMBERS, MEMBERS, state="metaDL")
    pack["listing"][MEMBERS] = []
    fake_qbit.torrents[MEMBERS].update(name="zz-pad", content_path=f"/downloads/{PACK}/zz-pad.mkv", state="downloading")
    pack["listing"][MEMBERS] = [{"name": f"{PACK}/zz-pad.mkv", "progress": 0.0}]
    assert _until(lambda: MEMBERS not in fake_qbit.torrents), "removed (was: kept, never checked)"
    assert deleted == [([MEMBERS], False)]
