"""Day 19, security team: pentest cycle 19, PT-61, PT-62 and PT-63's media part (docs/SECURITY.md "Day 19: security").

PT-61: ``validate_magnet`` recorded a magnet's hash as typed (lower-case base32, or "1220..." when a btmh came first),
while qBittorrent keys the download by its v1 hash in hex: the metadata check watched a hash qBittorrent never lists
(a base32 magnet whose metadata named the administrator's pack folder stayed there, writing), and Get & play's copy
got a hash the page, topPrio and cancel can't use. Now the hash is qBittorrent's own id; a v2-only magnet is refused.

PT-62: ``_names_land`` compared names as given, but libtorrent drops some characters from a path element (U+200E,
U+200F, U+202A-E on production's libtorrent 1.2.20; also U+200B, U+FEFF on 2.x) and writes control characters and
invalid UTF-8 as "_": a .torrent named "<pack folder>" + U+200E was added and landed in the pack's folder.

PT-63 (media part): two downloads may list the same file; only the one added first owns it, so a crafted download that
lands anyway (PT-62, or after a restart dropped its metadata check) opens nothing.
"""

from __future__ import annotations

import re
import time
from typing import Any

import pytest

from app.qbit import QbitRequestError
from app.routers import torrents
from app.torrentfile import InvalidTorrentError, validate_magnet
from tests import test_d18_security
from tests.conftest import bencode
from tests.helpers import admin_search
from tests.test_accounts import create, member
from tests.test_d18_security import ADMINS, EPISODES, MEMBERS, PACK, REFUSED, SHUT, _fresh, _reach, _spy_deletes, _until
from tests.test_watch_member_view import _put

pack = test_d18_security.pack  # the shared fixture: the administrator's pack, episode 1 done, 2 at 40 %, 3 at 0 %

# One hash in both of a btih's spellings, as libtorrent 2.1.3 reads them (the pentest's lt_names.out).
HEX = "11f6ad8ec52a2984abaafd7c3b516503785c2072"
B32 = "ch3k3dwffiuyjk5k7v6dwulfan4fyids"
BTMH = "1220" + "a1fce4363854ff888cff4b8e7875d600c2682390" + "0" * 24
CLIENT_HASH = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")  # app.js: what Get & play tracks, else "couldn't start"


# ----- PT-61: the hash is qBittorrent's own id

def test_pt61_a_magnet_is_recorded_by_the_hash_qbittorrent_lists() -> None:
    for uri in (f"magnet:?xt=urn:btih:{B32}", f"magnet:?xt=urn:btih:{B32.upper()}&dn=x",
                f"magnet:?xt=urn:btmh:{BTMH}&xt=urn:btih:{B32}", f"magnet:?xt=urn:btmh:{BTMH}&xt=urn:btih:{HEX}",
                f"magnet:?xt=urn:btih:{B32}&xt=urn:btih:{HEX.upper()}"):  # the same hash spelt twice: one hash
        assert validate_magnet(uri).info_hash == HEX, uri  # was "ch3k3..." or "1220a1fc..."
    assert validate_magnet(f"magnet:?xt=urn:btih:{HEX}&dn=Some+Film").info_hash == HEX, "hex: unchanged"
    with pytest.raises(InvalidTorrentError, match="v2"):
        validate_magnet(f"magnet:?xt=urn:btmh:{BTMH}&dn=v2.only")  # production's qBittorrent: "Fails."
    with pytest.raises(InvalidTorrentError, match="more than one"):
        validate_magnet(f"magnet:?xt=urn:btih:{B32}&xt=urn:btih:{'7' * 40}")


@pytest.mark.parametrize("xt", [f"urn:btih:{B32}", f"urn:btmh:{BTMH}&xt=urn:btih:{B32}"], ids=["base32", "btmh-first"])
def test_pt61_the_metadata_check_watches_a_base32_or_btmh_first_magnet(pack, fake_qbit, monkeypatch, xt) -> None:
    """The pentest's t1: a member's magnet named by its metadata only, which names the administrator's pack folder.
    Was: kept in the pack's folder, still writing at 24 s, no audit row (the hex control was removed within 8 s)."""
    rowan, state = pack["member"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    deleted = _spy_deletes(state, monkeypatch)
    r = rowan.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt={xt}", "attest_rights": True})
    assert (r.status_code, r.json()["info_hash"]) == (201, HEX)
    _put(fake_qbit, HEX, HEX, state="metaDL")  # qBittorrent lists it by the v1 hex hash
    pack["listing"][HEX] = []
    fake_qbit.torrents[HEX].update(name=PACK, content_path=f"/downloads/{PACK}", state="downloading")
    pack["listing"][HEX] = [{"name": f"{PACK}/zz-pad.nfo", "progress": 0.0}]
    assert _until(lambda: HEX not in fake_qbit.torrents), "removed (was: never found by the guard)"
    assert deleted == [([HEX], False)]

    def refused() -> list[tuple]:  # written just after the removal (the Jetson reads it a moment later)
        with state.db.connect() as conn:
            return [tuple(r) for r in conn.execute("SELECT username, target FROM audit WHERE action = 'refuse-magnet'")]

    assert _until(lambda: refused() == [("rowan", HEX)]), refused()
    with state.db.connect() as conn:
        assert conn.execute("SELECT info_hash FROM submissions WHERE username = 'rowan'").fetchone()[0] == HEX


def test_pt61_a_v2_only_magnet_is_refused_before_qbittorrent(pack, fake_qbit) -> None:
    added = len(fake_qbit.added)
    for client in (pack["member"], pack["admin"]):  # validate_magnet has no account: refused for both
        r = client.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btmh:{BTMH}&dn=Unique.v2.Only",
                                                      "attest_rights": True})
        assert r.status_code == 422, "was 201 for the member (qBittorrent 5.1.0 then answers Fails.)"
    assert len(fake_qbit.added) == added


def test_pt61_get_and_play_of_a_base32_search_result_follows_qbittorrents_hash(pack, fake_qbit, monkeypatch) -> None:
    """Regression for the family's path with a base32 magnet (a catalog's or an index's): Get & play answers the hash
    qBittorrent lists, so the page tracks the copy (it dropped a non-hex one as "couldn't start"), topPrio moves it,
    the metadata check keeps it, a second press joins it (was: added again, which qBittorrent refuses) and its own
    account may cancel it (Play's race cleanup)."""
    rowan, admin, state = pack["member"], pack["admin"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.02)
    film = "Family.Film.B32.2024.1080p.WEB-DL-GRP"
    body = {"id": "catalog_b32", "name": "Family list", "magnets": [f"magnet:?xt=urn:btih:{B32}&dn={film}"]}
    assert admin.put("/api/catalogs", json=body).status_code == 204
    found = admin_search(rowan, {"provider": "catalog_b32", "q": "Family"})
    moved: list[list[str]] = []
    top = state.qbit.top_priority

    async def spy(hashes: list[str]) -> None:
        moved.append(hashes)
        await top(hashes)

    monkeypatch.setattr(state.qbit, "top_priority", spy)
    before, added = set(torrents._guarding), len(fake_qbit.added)
    play = {"provider": "catalog_b32", "magnet_url": found[0]["magnet_url"], "title": "x", "attest_rights": True}
    r = rowan.post("/api/torrents/from-result", json=play)
    assert (r.status_code, r.json()["info_hash"], r.json()["joined"]) == (201, HEX, False)
    assert CLIENT_HASH.match(r.json()["info_hash"]), "the page tracks it"
    assert moved == [[HEX]] and len(fake_qbit.added) == added + 1
    guard = torrents._guarding - before
    _put(fake_qbit, HEX, film)
    pack["listing"][HEX] = [{"name": f"{film}/{film}.mkv", "progress": 0.1}]
    assert _until(lambda: all(t.done() for t in guard), 30), "the metadata check finished"
    assert HEX in fake_qbit.torrents, "kept: a folder of its own"
    _fresh(state)
    again = rowan.post("/api/torrents/from-result", json=play)
    assert (again.status_code, again.json()["joined"]) == (201, True), "joined, not added again"
    assert len(fake_qbit.added) == added + 1
    assert rowan.post(f"/api/torrents/{HEX}/cancel").status_code == 204, "its own copy: Play's race may cancel it"


# ----- PT-62: names compared the way libtorrent writes them

def _upload(client, name: bytes | str, *, top: bytes | str | None = None, utf8: bytes | str | None = None):
    def enc(v: bytes | str | None) -> bytes | None:
        return v.encode() if isinstance(v, str) else v

    info: dict[str, Any] = {"name": enc(name), "piece length": 262144, "pieces": b"\1" * 20}
    info["files"] = [{"length": 4096, "path": [enc(top), b"E01.mkv"] if top is not None else [b"E01.mkv"]}]
    if utf8 is not None:
        info["name.utf-8"] = enc(utf8)
    blob = bencode({"announce": "http://127.0.0.1:9/announce", "info": info})
    return client.post("/api/torrents/file", files={"file": ("x.torrent", blob, "application/x-bittorrent")},
                       data={"attest_rights": "true"})


def test_pt62_a_torrent_named_like_a_pack_but_for_a_dropped_mark_is_refused(pack, fake_qbit, media_root) -> None:
    rowan = pack["member"]
    added = len(fake_qbit.added)
    head, tail = PACK[:10], PACK[10:]
    for name in (PACK + "\u200e",  # the pentest's t2: 201, then 200 on episodes 2 and 3
                 head + "\u200f" + tail, PACK + "\u202e", "\u202a" + PACK,  # libtorrent 1.2.20 drops these
                 PACK + "\u200b", PACK + "\ufeff",  # libtorrent 2.x drops these too
                 PACK + "\u2066", PACK + "\u00ad"):  # other format characters: a later libtorrent may drop them
        r = _upload(rowan, name)
        assert (r.status_code, r.json()["detail"]) == (409, REFUSED), repr(name)
    assert _upload(rowan, "Harmless", top=PACK + "\u200e").status_code == 409, "a file's first folder (no root)"
    assert _upload(rowan, "Harmless", utf8=PACK + "\u200f").status_code == 409, "name.utf-8, which libtorrent prefers"
    # A control character becomes "_": a folder already named that way is landed on. (Day 37: with a file in it; an
    # empty folder is nothing to land on, tests/test_d37_empty_leftover.py.)
    (media_root / f"{head}_{tail}").mkdir()
    (media_root / f"{head}_{tail}" / "e01.mp4").write_bytes(b"\0")
    assert _upload(rowan, f"{head}\x01{tail}").status_code == 409
    # Invalid UTF-8 becomes "_" too, but how many can't be told from the decoded name: refused.
    assert _upload(rowan, PACK.encode()[:10] + b"\xe2\x80" + PACK.encode()[10:]).status_code == 409
    # The name as given too long for the disk (OSError) while the one libtorrent writes fits: still checked.
    long = "L" * 250
    (media_root / long).mkdir()
    (media_root / long / "e01.mp4").write_bytes(b"\0")
    assert _upload(rowan, long + "\u200e" * 3).status_code == 409, "was 201: the OSError skipped every variant"
    assert len(fake_qbit.added) == added, "nothing reached qBittorrent"


def test_pt62_a_name_with_a_mark_that_lands_nowhere_taken_is_still_added(pack, fake_qbit) -> None:
    """Refused for where it lands, never for holding such a character: a title with a bidi mark of its own adds."""
    rowan = pack["member"]
    for name in ("\u05e1\u05e8\u05d8 \u200f2024", "New.Show\u200b.S01", "Other\x01Name"):
        assert _upload(rowan, name).status_code == 201, repr(name)
    assert _upload(rowan, "\u200e\u200f").status_code == 409, "nothing left once libtorrent drops them: refused"


def test_pt62_a_members_magnet_named_like_a_pack_but_for_a_dropped_mark_is_refused(pack, fake_qbit) -> None:
    rowan = pack["member"]
    added = len(fake_qbit.added)
    for dn in (f"{PACK}%E2%80%8E", f"{PACK[:10]}%E2%80%8F{PACK[10:]}", f"{PACK}%EF%BB%BF", f"{PACK}%E2%81%A6"):
        r = rowan.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{MEMBERS}&dn={dn}",
                                                       "attest_rights": True})
        assert (r.status_code, r.json()["detail"]) == (409, REFUSED), dn
    assert len(fake_qbit.added) == added
    ok = rowan.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{MEMBERS}&dn=Unique.Film%E2%80%8E",
                                                    "attest_rights": True})
    assert ok.status_code == 201


# ----- PT-63 (media part): only the download added first owns a file two of them list

def _crafted(pack, fake_qbit, digest: str, *, client=None) -> None:
    """A download that landed in the pack's folder anyway and copies the pack's own file names (PT-62's state, or a
    restart's: the pentest's t2/t3), added a minute after the pack."""
    assert (client or pack["member"]).post(
        "/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{digest}", "attest_rights": True}).status_code == 201
    now = int(time.time())
    fake_qbit.torrents[ADMINS]["added_on"] = now - 600
    _put(fake_qbit, digest, PACK)
    fake_qbit.torrents[digest].update(progress=0.0, added_on=now - 540)
    pack["listing"][digest] = [{"name": rel, "progress": 0.0} for rel in EPISODES]


def test_pt63_a_later_download_listing_the_packs_files_opens_nothing(pack, fake_qbit) -> None:
    rowan, state, (e1, e2, e3) = pack["member"], pack["state"], pack["ids"]
    _crafted(pack, fake_qbit, MEMBERS)
    _fresh(state)
    assert _reach(rowan, e2) == SHUT, "was 200/200/206/200: its file list names the episode"
    assert _reach(rowan, e3) == SHUT
    assert rowan.put(f"/api/playback/{e2}", json={"position": 30, "duration": 100}).status_code == 404, "was 204"
    assert rowan.get(f"/api/media/{e1}").status_code == 200, "a finished episode is a library file, as before"
    seen = _reach(pack["admin"], e2)
    assert (seen["media"], seen["stream"], seen["display"]) == (200, 206, 200), "the administrator's pack: theirs"
    # After the member cancels, still nothing (no point was saved to keep it open).
    assert rowan.post(f"/api/torrents/{MEMBERS}/cancel").status_code == 204
    fake_qbit.torrents.pop(MEMBERS, None)
    _fresh(state)
    assert _reach(rowan, e2) == SHUT
    with state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_playback WHERE username = 'rowan'").fetchone()[0] == 0


def test_pt63_a_members_own_pack_still_plays_resumes_and_hands_off_beside_a_later_copy(pack, fake_qbit) -> None:
    """Regression for the family's path: a member who joined the pack (Get & play of it) keeps playing, resuming and
    handing off while another account's later download lists the same files; that account gets nothing."""
    rowan, admin, state, (_e1, e2, _e3) = pack["member"], pack["admin"], pack["state"], pack["ids"]
    joined = rowan.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{ADMINS}&dn={PACK}",
                                                        "attest_rights": True})
    assert (joined.status_code, joined.json()["joined"]) == (201, True)
    create(admin, "sister")
    other = member(admin, "sister")
    _crafted(pack, fake_qbit, MEMBERS, client=other)
    _fresh(state)
    assert rowan.get(f"/api/media/{e2}/stream", headers={"Range": "bytes=0-3"}).status_code == 206
    assert rowan.put(f"/api/playback/{e2}", json={"position": 600, "duration": 2400}).status_code == 204
    laptop = member(admin)  # the same account on another screen
    assert laptop.get(f"/api/playback/{e2}").json()["position"] == 600
    assert laptop.get(f"/api/media/{e2}/stream", headers={"Range": "bytes=0-3"}).status_code == 206
    assert _reach(other, e2) == SHUT, "the later download's account: nothing"


def test_pt63_an_earlier_download_qbittorrent_cant_list_leaves_the_file_nobodys(pack, fake_qbit) -> None:
    """Fail closed: the first-added download may own the file, but qBittorrent can't say, so the later one that lists
    it doesn't get it either (was: the later one's account got it)."""
    rowan, state, (_e1, e2, _e3) = pack["member"], pack["state"], pack["ids"]
    _crafted(pack, fake_qbit, MEMBERS)
    del pack["listing"][ADMINS]  # qBittorrent: 404 for its file list
    _fresh(state)
    assert rowan.get(f"/api/media/{e2}").status_code == 404


def test_pt63_a_list_qbittorrent_cant_give_still_counts_for_a_download_alone(pack, fake_qbit, monkeypatch) -> None:
    rowan, state, (_e1, e2, _e3) = pack["member"], pack["state"], pack["ids"]
    _crafted(pack, fake_qbit, MEMBERS)
    del fake_qbit.torrents[ADMINS]

    async def unlisted(info_hash: str) -> list[dict[str, Any]]:
        raise QbitRequestError("qBittorrent returned HTTP 500")

    monkeypatch.setattr(state.qbit, "files", unlisted)
    _fresh(state)
    assert rowan.get(f"/api/media/{e2}").status_code == 200, "alone in its folder: as day 18"
